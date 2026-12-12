#!/usr/bin/env python3
"""Records one ACSM server instance into replay journals (see journal.py, rac-replay-journal/1).

    recorder.py --server-dir /root/DockerAC/servermanager/servers/SERVER_04 --label RAC5
                [--journals /var/lib/server-replay/journals] [--dump] [--publish <command>]

Two feeds:
- ACSM's race-control websocket (ws://127.0.0.1:<port>/api/race-control, no login from localhost;
  the port is http.hostname in the instance's config.yml): sessions, drivers, laps. Its car updates
  come at most 5 times a second (ACSM's limit), so they are used for samples only without --capture.
- --capture <iface>: the game clients' own car-update packets, read passively off the network
  (UDP to the instance's UDP_PORT, packet 0x46, 30 a second, with the sender's timestamp). Nothing
  is sent and ACSM is not involved. A packet belongs to the car whose slot its sender announced
  (packet 0x4E) or, if that was missed, whose websocket position it matches.

One journal folder per session: <journals>/<label>/<UTC start>_<track>_<session>/. When a session
ends, a journal without samples is deleted; otherwise --publish is run with the folder and label.
--dump also writes every raw message to raw.jsonl in the journal folder (large: for calibration).

Laps: this ACSM sends no lap-completed message (73) on the websocket. Each full state (200) holds
every driver's NumLaps / LastLap (ns) / LastLapCompletedTime per car model; a lap is written when
NumLaps goes up. ACSM sends a penalty-status message (112) at each lap, which triggers a fetch of a
fresh full state over a second short connection.

--detail-port N: HTTP endpoint on 127.0.0.1:N for own-car detail uploads from the CSP script
(client/rac_replay_detail.lua). Apache proxies the public URL to it. An upload is stored in the
running session's journal (detail.bin) only when its car slot is connected from the sending address
(CF-Connecting-IP, set by Cloudflare) as seen in the captured game traffic, or, for a driver whose web
traffic goes over IPv6 while the game uses IPv4, when the upload's last car position (in its header,
see detail.py) is within 2 m of a position captured for that car in the last 20 s.

The same port answers two GETs for a viewer's Replay Scrubber (its "From the server" clip source,
apps/lua/RacingSuite/ReplayScrubber/serverclip.lua): GET /info (JSON: label, udp_port, track, layout,
session, recording, cars, connected) and GET /live?seconds=N (10..300), the last N seconds of the running
session as an .acreplay built from the journal on disk (build_live: every entry-list slot in slot order,
60 ms frames, generic wheels, no CSP section), with headers X-Replay-End-Age-Ms (age of the last frame
when the response was made), X-Replay-Frames and X-Replay-Interval-Ms. 503 when no session is being
recorded or the window has no samples, 429 while another window is being built. The viewer finds the
right recorder through client/servers.json (the labels) and each label's /info (UDP port and track).
The build runs in a worker thread (numpy) and takes well under a second for a minute of a full grid.

Without --capture there is no sender timestamp: client_ts is 0 and samples carry the receive time.

ACSM's session log (<server dir>/assetto/logs/session/, see acsm_log.py) is read every 3 s and when a
session closes: splits, laps with their cuts, damage, tyre changes, pit in/out and push-to-pass go into
the journal as events, with the log's whole-second times. Lines written while the recorder was stopped
are not picked up.
"""
import argparse
import collections
import asyncio
import calendar
import configparser
import ctypes
import json
import logging
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time

try:
    import websockets
except ImportError:                 # not installed (the spectator package): the small client that comes along
    import miniws as websockets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import urllib.parse  # noqa: E402
from journal import RECORD, JournalWriter, read_journal, weather_time_mult  # noqa: E402
import detail  # noqa: E402
import acsm_log  # noqa: E402

log = logging.getLogger('recorder')

# ACSM / AC UDP plugin event numbers
EV_NEW_SESSION, EV_CONNECT, EV_DISCONNECT, EV_CAR_UPDATE, EV_END_SESSION = 50, 51, 52, 53, 55
EV_SESSION_INFO, EV_LAP, EV_RACE_CONTROL, EV_PENALTY_STATUS = 59, 73, 200, 112
SESSION_NAMES = {0: 'BOOKING', 1: 'PRACTICE', 2: 'QUALIFY', 3: 'RACE'}

# Client -> server car update, as on the wire (checked against live traffic 2026-11-16, CSP 0.3.2):
# id 0x46, sequence, sender timestamp ms, position, rotation (yaw, pitch, roll), velocity,
# tyre angular speed x4, steering byte, front wheel angle byte, rpm, gear (0 R, 1 N, 2 first),
# status flags, performance delta, throttle; then f32 track position (62 bytes in all).
CAR_UPDATE = struct.Struct('<BBI3f3f3f4BBBHBIhB')
PKT_CAR_UPDATE, PKT_UDP_HELLO = 0x46, 0x4E


def game_udp_port(server_dir):
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.read(os.path.join(server_dir, 'assetto', 'cfg', 'server_cfg.ini'), encoding='utf8')
    return cp.getint('SERVER', 'UDP_PORT')


def session_time(info, server_dir):
    """Time-of-day fields for session.json, from ACSM's session message and the instance's server_cfg.ini.

    Each session opens at the server's SUN_ANGLE and the clock then runs at the weather string's
    "_mult=" (TIME_OF_DAY_MULT if the string has none): drivers' own replays of 21 Nov 2026 showed 13:00 at
    the opening of both the qualifying and the race (SUN_ANGLE 0, mult 1). start_unix is lights out for
    a race, which comes WaitTime seconds after the opening, so the sun angle stored for it is that much
    later. Returns {} when server_cfg.ini cannot be read."""
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cp.read(os.path.join(server_dir, 'assetto', 'cfg', 'server_cfg.ini'), encoding='utf8')
        sun = cp.getfloat('SERVER', 'SUN_ANGLE')
    except (OSError, configparser.Error, ValueError):
        return {}
    mult = weather_time_mult(info.get('WeatherGraphics', ''))
    if mult is None:
        try:
            mult = cp.getfloat('SERVER', 'TIME_OF_DAY_MULT')
        except (configparser.Error, ValueError):
            mult = 1.0
    wait = float(info.get('WaitTime') or 0) if info.get('Type') == 3 else 0.0
    out = dict(sun_angle=round(sun + wait * mult * 16.0 / 3600.0, 4), time_mult=mult, server_sun_angle=sun)
    for key, name in (('AmbientTemp', 'ambient_c'), ('RoadTemp', 'road_c')):
        if isinstance(info.get(key), (int, float)):
            out[name] = info[key]
    return out


def udp_port_filter(port):
    """The packet filter tcpdump compiles for "udp dst port <port>" on an Ethernet interface (IPv4 and
    IPv6), for where tcpdump is not installed. Checked against tcpdump's own output (tests/test_spectator.py)."""
    return [(0x28, 0, 0, 12), (0x15, 0, 4, 0x86dd), (0x30, 0, 0, 20), (0x15, 0, 11, 17), (0x28, 0, 0, 56),
            (0x15, 8, 9, port), (0x15, 0, 8, 0x800), (0x30, 0, 0, 23), (0x15, 0, 6, 17), (0x28, 0, 0, 20),
            (0x45, 4, 0, 0x1fff), (0xb1, 0, 0, 14), (0x48, 0, 0, 16), (0x15, 0, 1, port), (0x6, 0, 0, 0x40000),
            (0x6, 0, 0, 0)]


def open_capture(iface, port):
    """Raw socket that the kernel filters down to UDP packets for that port (filter from tcpdump, or the
    same filter built here when tcpdump is not installed)."""
    try:
        out = subprocess.run(['tcpdump', '-i', iface, '-dd', 'udp dst port %d' % port], capture_output=True,
                             text=True, check=True).stdout
        prog = [tuple(int(x, 0) for x in re.findall(r'0x[0-9a-f]+|\d+', line))
                for line in out.splitlines() if line.strip()]
    except (OSError, subprocess.CalledProcessError):
        prog = udp_port_filter(port)
    blob = b''.join(struct.pack('HBBI', *ins) for ins in prog)
    buf = ctypes.create_string_buffer(blob)
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(0x0003))
    s.setsockopt(socket.SOL_SOCKET, 26, struct.pack('HL', len(prog), ctypes.addressof(buf)))  # SO_ATTACH_FILTER
    s.bind((iface, 0))
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 << 20)
    s.setblocking(False)
    return s


def web_port(server_dir):
    with open(os.path.join(server_dir, 'config.yml'), encoding='utf8') as f:
        m = re.search(r'^http:\s*\n(?:[ \t]+.*\n)*?[ \t]+hostname:\s*\S*?:(\d+)', f.read(), re.M)
    if not m:
        raise SystemExit('no http.hostname port in %s/config.yml' % server_dir)
    return int(m.group(1))


def entry_list(server_dir):
    """Every slot of the instance's current entry list: {id: {model, skin, team}}."""
    cars = {}
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cp.read(os.path.join(server_dir, 'assetto', 'cfg', 'entry_list.ini'), encoding='utf8')
    except (OSError, configparser.Error) as e:
        log.warning('entry_list.ini unreadable: %s', e)
        return cars
    for sec in cp.sections():
        m = re.fullmatch(r'CAR_(\d+)', sec)
        if m:
            cars[int(m.group(1))] = dict(model=cp[sec].get('MODEL', ''), skin=cp[sec].get('SKIN', ''),
                                         team=cp[sec].get('TEAM', ''))
    return cars


def vec3(v):
    if isinstance(v, dict):
        return (float(v.get('X', 0.0)), float(v.get('Y', 0.0)), float(v.get('Z', 0.0)))
    if isinstance(v, (list, tuple)) and len(v) >= 3:
        return (float(v[0]), float(v[1]), float(v[2]))
    return (0.0, 0.0, 0.0)


def parse_time(s):
    """'2026-11-16T07:03:55.808061389Z' -> unix seconds (UTC assumed)."""
    m = re.match(r'(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(\.\d+)?', s or '')
    if not m:
        return None
    return calendar.timegm(tuple(int(x) for x in m.groups()[:6])) + float(m.group(7) or 0)


def safe(s):
    return re.sub(r'[^A-Za-z0-9._-]+', '-', s or '').strip('-') or 'x'


def read_meta(folder):
    try:
        with open(os.path.join(folder, 'session.json'), encoding='utf8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def journal_folder(base, stamp, suffix, start, estimated):
    """(folder, its session.json or {}) for a session starting at `start` (unix time; `estimated` when
    ACSM sent no start time). A journal that has finished (finished_unix, set when its session ended) is
    never reused: it may be queued for publishing. An unfinished one is resumed (the recorder was
    restarted during the session): the one with this start, or, when this start or that journal's is
    an estimate, one of the same track and session that started within two minutes. Otherwise a new
    folder: <stamp><suffix>, or <stamp><suffix>-2 and so on if that one has finished."""
    own = os.path.join(base, stamp + suffix)
    folder, n = own, 2
    while os.path.isdir(folder):
        meta = read_meta(folder)
        if 'finished_unix' not in meta:
            return folder, meta
        folder, n = '%s-%d' % (own, n), n + 1
    free = folder
    if os.path.isdir(base):
        for other in sorted(os.listdir(base)):
            if not re.fullmatch(r'\d{8}-\d{6}' + re.escape(suffix) + r'(-\d+)?', other):
                continue
            try:
                t0 = calendar.timegm(time.strptime(other[:15], '%Y%m%d-%H%M%S'))
            except ValueError:
                continue
            m = read_meta(os.path.join(base, other))
            # journals from before 28 Nov 2026 say neither: taken as unfinished, start estimated
            if abs(t0 - start) <= 120 and 'finished_unix' not in m and (estimated or m.get('start_estimated', True)):
                return os.path.join(base, other), m
    return free, {}


SUPERSEDED_S = 15     # a session announced again this soon after its journal was opened replaces that journal
LIVE_MIN_S, LIVE_MAX_S, LIVE_DEFAULT_S = 10.0, 300.0, 60.0
LIVE_LAG_S = 0.5                # the window ends this long ago, so its last frame has samples on both sides
LIVE_INTERVAL_MS = 60.0         # the game's own replay rate; what the Replay Scrubber's clips have


def cars_dir():
    """The car data folders the publisher uses (wheel geometry), or None for generic wheels."""
    try:
        import publish
        return publish.CARS
    except Exception:
        return None


def build_live(folder, t_from, t_to, cars=None):
    """The stretch [t_from, t_to] (unix seconds) of a running journal as .acreplay bytes, for a viewer's Replay
    Scrubber: every entry-list slot in slot order (the viewer's game matches them to its own car list by model and
    driver name), 60 ms frames, no standings or CSP section. Returns (bytes, time of the last frame, frames).
    Raises LookupError when the window has no samples. Needs numpy (make_replay); run it off the event loop."""
    import tempfile
    import acreplay as ar
    import make_replay
    meta, events, samples = read_journal(folder)
    if not len(samples) or not ((samples['t'] >= t_from) & (samples['t'] <= t_to)).any():
        raise LookupError('no car updates in the last %.0f s' % (t_to - t_from))
    cars_built = make_replay.build_cars(meta, events, samples, cars, t_from, t_to, log=lambda *a: None)
    dt = LIVE_INTERVAL_MS / 1000.0
    frames = int((t_to - t_from) / dt) + 1
    fd, path = tempfile.mkstemp(suffix='.acreplay')
    os.close(fd)
    try:
        ar.write_replay(path, meta['track'], meta.get('layout', ''), cars_built, t_from, frames, LIVE_INTERVAL_MS,
                        meta.get('weather', ''), 0.0, is_race=meta.get('is_race', True), standings=False, csp=False)
        with open(path, 'rb') as f:
            data = f.read()
    finally:
        for p in (path, path + '.part'):
            try:
                os.remove(p)
            except OSError:
                pass
    return data, t_from + (frames - 1) * dt, frames


class Recorder:
    journal_class = JournalWriter   # what a session's journal is made with (the spectator passes updates on)

    def __init__(self, args):
        self.args = args
        self.journal = None         # JournalWriter
        self.key = None             # identity of the session being recorded
        self.opened = None          # (time.time(), resumed) when the journal was opened
        self.connected = {}         # car id -> driver name
        self.known = {}             # car id -> last CarInfo seen (for names when a connect was missed)
        self.samples = 0
        self.raw = None
        self.stats_t, self.stats_n = time.time(), 0
        self.capture = None         # raw socket when --capture is on
        self.udp_port = None
        self.addr_car = {}          # (ip, port) of a game client -> car id
        self.addr_seen = {}         # (ip, port) -> (receive time, position) of its last update
        self.unmatched = 0
        self.laps_seen = {}         # (guid, model) -> NumLaps already accounted for
        self.laps_session = None    # session key the lap baseline belongs to
        self.refresh_due = None     # pending fresh-state fetch
        self.detail_ok = self.detail_rejected = 0
        self.car_track = collections.defaultdict(lambda: collections.deque(maxlen=700))  # car -> (t, pos)
        self.detail_paths = collections.Counter()   # how uploads were matched: 'address' / 'position' / 'remembered'
        # Upload address -> cars it has proven to drive: an upload often comes from another address than the
        # game (IPv6 through Cloudflare), so the first one is matched by position and the address is then
        # remembered until that car disconnects. Matching every upload by position failed now and then.
        self.upload_ip = collections.defaultdict(set)
        self.pending = collections.defaultdict(lambda: collections.deque(maxlen=1800))  # addr -> unmatched updates
        self.dropped_unmatched = 0                  # updates lost this session because no car was ever matched
        # ACSM's session log: splits, cuts, damage, tyres, pit (acsm_log.py)
        server_dir = getattr(args, 'server_dir', None)
        self.log_tail = acsm_log.LogTail(os.path.join(server_dir, 'assetto', 'logs', 'session')) if server_dir else None
        self.log_last = {}                          # (type, car) -> fields last written, for damage and tyres
        self.early_log = []                         # log events already read during a possible double start
        self.log_events = collections.Counter()     # written since the last stats line, by type
        self.live_lock = None                       # one live window (GET /live) is built at a time
        self.live_served = 0

    # ---- journal lifecycle -------------------------------------------------------------------
    def can_be_superseded(self):
        return (self.journal is not None and self.opened is not None and not self.opened[1]
                and time.time() - self.opened[0] < SUPERSEDED_S
                and float(self.journal.meta.get('start_unix') or 0) > self.opened[0] + 5)

    def open_session(self, info, start_time, drivers):
        track, layout = info.get('Track', ''), info.get('TrackConfig', '')
        if not track:
            # No event is loaded (a server waiting in booking sends a state with no track and the year 1 as
            # its start): there is no session to record. It used to make a folder "10101-000000_x_BOOKING".
            return
        name = SESSION_NAMES.get(info.get('Type'), info.get('Name') or 'SESSION')
        start = parse_time(start_time)
        estimated = start is None
        if estimated:               # no start time in this message: derive from the elapsed time
            start = time.time() - float(info.get('ElapsedMilliseconds') or 0) / 1000.0
            key = (track, layout, name, info.get('CurrentSessionIndex'), round(start / 60.0))
        else:
            key = (track, layout, name, start_time)
        # The same session again: the same key, or a start near this one's where one of the two is an
        # estimate. Two sessions with ACSM's own start times are never the same one.
        if self.journal is not None and key[:3] == self.key[:3] and (key == self.key or (
                (estimated or self.journal.meta.get('start_estimated')) and
                abs(start - self.journal.meta['start_unix']) < 90)):
            if drivers is not None:
                self.sync_drivers(drivers)
            return
        carried = [self.known[c] for c in self.connected if c in self.known]   # still driving in the next session
        if self.can_be_superseded() and key[:3] == self.key[:3]:
            # ACSM announced this session twice within moments: at a race start first with a start a couple of
            # minutes ahead (the journal's start lies after its opening), then with the real one. The first
            # journal is dropped, not finished: kept, it was a recording of a second or less, and its folder
            # (named after the later start) hid the real race from the mirror on 6 Dec 2026.
            j = self.journal
            # Leave unread lines for the replacement. Housekeeping may already have read some.
            self.close_session(finished=False, dropping=True)
            shutil.rmtree(j.folder, ignore_errors=True)
            log.info('%s announced again with another start within %d s: dropped %s', name, SUPERSEDED_S, j.folder)
        else:
            self.close_session(finished=True)
        stamp = time.strftime('%Y%m%d-%H%M%S', time.gmtime(start))
        suffix = '_%s_%s' % (safe(track + ('-' + layout if layout else '')), name)
        folder, old = journal_folder(os.path.join(self.args.journals, self.args.label), stamp, suffix, start, estimated)
        resumed = os.path.isfile(os.path.join(folder, 'samples.bin'))
        if resumed and estimated and not old.get('start_estimated', True):
            start, estimated = old['start_unix'], False     # keep the start ACSM gave before the restart
        slots = entry_list(self.args.server_dir)
        cars = [dict(id=i, model=c['model'], skin=c['skin'], team=c['team'], nation='') for i, c in sorted(slots.items())]
        self.journal = self.journal_class(folder, track, layout, cars, session=name, is_race=info.get('Type') == 3,
                                     start_unix=start, start_estimated=estimated,
                                     weather=info.get('WeatherGraphics', ''),
                                     server=info.get('ServerName', ''), label=self.args.label,
                                     feed='udp-capture' if self.capture else 'acsm-race-control', steer_unit='byte',
                                     opened_unix=time.time(),
                                     **session_time(info, self.args.server_dir))
        self.key, self.connected = key, {}
        self.opened = (time.time(), resumed)
        self.samples = os.path.getsize(os.path.join(folder, 'samples.bin')) // RECORD.size if resumed else 0
        if self.args.dump:
            self.raw = open(os.path.join(folder, 'raw.jsonl'), 'a', encoding='utf8')
        log.info('%s session %s on %s %s -> %s', 'resuming' if resumed else 'new', name, track, layout, folder)
        if resumed:                 # we were away: whoever was driving when we stopped may have left
            still = {}
            try:
                with open(os.path.join(folder, 'events.jsonl'), encoding='utf8') as f:
                    for line in f:
                        try:
                            e = json.loads(line)
                        except ValueError:
                            continue
                        if e.get('type') == 'connect':
                            still[e.get('car')] = e.get('driver', '')
                        elif e.get('type') == 'disconnect':
                            still.pop(e.get('car'), None)
            except OSError:
                pass
            self.connected = {c: d for c, d in still.items() if c is not None}
        if drivers is None:
            for info in carried:
                self.connect(time.time(), info)
        else:
            self.sync_drivers(drivers)
        for t, kind, car, fields in self.early_log:
            self.journal.event(t, kind, car, **fields)
        self.journal.flush()

    def close_session(self, finished, *, dropping=False):
        if not dropping:
            self.read_log()
            self.early_log.clear()
            self.log_last.clear()
        j, self.journal = self.journal, None
        if j is None:
            return
        if finished:
            now = time.time()
            for car in list(self.connected):
                j.event(now, 'disconnect', car)
            j.meta['finished_unix'] = now       # never appended to again (journal_folder)
            j.write_session()
        j.close()
        if self.raw:
            self.raw.close()
            self.raw = None
        self.connected = {}
        if not finished:
            return
        lost, self.dropped_unmatched = self.dropped_unmatched, 0
        if self.samples == 0 and lost:
            log.warning('session ended with no samples but %d car updates were never matched to a car: '
                        'journal kept in %s', lost, j.folder)
        elif self.samples == 0:
            shutil.rmtree(j.folder, ignore_errors=True)
            log.info('session ended with no samples: removed %s', j.folder)
        else:
            log.info('session ended: %d samples in %s', self.samples, j.folder)
            self.session_recorded(j)

    def session_recorded(self, j):
        """A session with samples has ended and its journal `j` is closed: run --publish on it. (The
        spectator package decides here whether the session is kept at all.)"""
        if self.args.publish:
            try:
                subprocess.Popen([self.args.publish, j.folder, self.args.label], stdin=subprocess.DEVNULL,
                                 start_new_session=True)
            except OSError as e:
                log.error('cannot run %s: %s', self.args.publish, e)

    # ---- drivers -----------------------------------------------------------------------------
    def ensure_car(self, car, info):
        """Entry lists can change under us: make sure session.json knows this slot's model/skin."""
        model, skin = info.get('CarModel', ''), info.get('CarSkin', '')
        if not model:
            return
        cars = self.journal.meta['cars']
        for c in cars:
            if c['id'] == car:
                if (c['model'], c['skin']) != (model, skin):
                    c['model'], c['skin'] = model, skin
                    self.journal.write_session()
                return
        cars.append(dict(id=car, model=model, skin=skin, team=info.get('TeamName', ''), nation=''))
        cars.sort(key=lambda c: c['id'])
        self.journal.write_session()

    def connect(self, t, info):
        car = info.get('CarID')
        if car is None or self.journal is None:
            return
        self.known[car] = info
        name = info.get('DriverName', '')
        if self.connected.get(car) == name:
            return
        self.ensure_car(car, info)
        self.journal.event(t, 'connect', car, driver=name, nation='', team=info.get('TeamName', ''),
                           guid=info.get('DriverGUID', ''))
        self.connected[car] = name
        log.info('connect car %s %s (%s)', car, name, info.get('CarModel', ''))

    def disconnect(self, t, car):
        self.car_track.pop(car, None)
        for cars in self.upload_ip.values():
            cars.discard(car)
        for addr in [a for a, c in self.addr_car.items() if c == car]:
            del self.addr_car[addr]
        if self.journal is not None and car in self.connected:
            self.journal.event(t, 'disconnect', car)
            log.info('disconnect car %s %s', car, self.connected.pop(car))

    def sync_drivers(self, drivers):
        now = time.time()
        present = {}
        for d in (drivers or {}).values():
            info = d.get('CarInfo') or {}
            if info.get('CarID') is not None:
                present[info['CarID']] = info
        for car in [c for c in self.connected if c not in present]:
            self.disconnect(now, car)
        for info in present.values():
            self.connect(now, info)

    # ---- messages ----------------------------------------------------------------------------
    def handle(self, raw):
        t = time.time()
        try:
            m = json.loads(raw)
        except ValueError:
            return
        if not isinstance(m, dict):
            return
        ev, msg = m.get('EventType'), m.get('Message')
        if self.raw and ev == EV_RACE_CONTROL:       # 100-400 KB each: keep only what laps need
            self.raw.write('%.4f %s\n' % (t, json.dumps(dict(EventType=200, laps=[
                dict(car=(d.get('CarInfo') or {}).get('CarID'), cars={k: [c.get('NumLaps'), c.get('LastLap')]
                     for k, c in (d.get('Cars') or {}).items()})
                for d in (((msg or {}).get('ConnectedDrivers') or {}).get('Drivers') or {}).values()]))))
        elif self.raw:
            self.raw.write('%.4f %s\n' % (t, raw if isinstance(raw, str) else raw.decode('utf8', 'replace')))
        if not isinstance(msg, dict):
            return
        if ev == EV_CAR_UPDATE:
            if self.capture is None:
                self.car_update(t, msg)
            else:
                self.match_by_position(t, msg)
        elif ev == EV_RACE_CONTROL:
            info = msg.get('SessionInfo') or {}
            interval = msg.get('CurrentRealtimePosInterval')
            if interval and interval > 70 and self.capture is None:
                log.warning('car updates every %s ms: too slow for a replay (set live_map.refresh_interval_ms)', interval)
            self.open_session(info, msg.get('SessionStartTime'), (msg.get('ConnectedDrivers') or {}).get('Drivers'))
            self.laps_from_state(msg)
            self.match_state_positions(msg)
        elif ev == EV_NEW_SESSION:
            self.open_session(msg, None, None)
        elif ev == EV_END_SESSION:
            self.close_session(finished=True)
            self.key = None
        elif ev == EV_CONNECT:
            self.connect(t, msg)
        elif ev == EV_DISCONNECT:
            self.disconnect(t, msg.get('CarID'))
        elif ev == EV_PENALTY_STATUS:
            self.schedule_refresh()
        elif ev == EV_LAP and self.journal is not None:
            self.journal.event(t, 'lap', msg.get('CarID'), lap_ms=int(msg.get('LapTime') or 0),
                               cuts=int(msg.get('Cuts') or 0))

    def car_update(self, t, msg):
        car = msg.get('CarID')
        if self.journal is None or car is None:
            return
        pos = vec3(msg.get('Pos'))
        if pos == (0.0, 0.0, 0.0) or max(abs(x) for x in pos) > 1e5:
            return                  # empty slot, or the junk frame after a driver change
        if car not in self.connected:   # connect message missed: do not lose the car
            self.connect(t, self.known.get(car) or dict(CarID=car, DriverName=''))
        status = msg.get('StatusBytes') or 0
        if not isinstance(status, int):
            status = 0
        self.journal.sample(t, car, pos, vec3(msg.get('Rotation')), vec3(msg.get('Velocity')),
                            msg.get('EngineRPM') or 0, int(msg.get('Gear') or 0),
                            steer=int(msg.get('SteerAngle', 127) or 0), gas=int(msg.get('Gas') or 0),
                            status=status)
        self.samples += 1
        self.stats_n += 1

    # ---- ACSM's session log ------------------------------------------------------------------
    def read_log(self):
        """Writes what is new in ACSM's session log and matters (acsm_log.py) as journal events. Damage
        lines name the driver: the car is the one connected under that name. Damage and tyre lines that
        repeat the car's last values are left out."""
        if self.log_tail is None:
            return
        try:
            lines = self.log_tail.read()
        except Exception as e:
            log.warning('session log unreadable: %s: %s', type(e).__name__, e)
            return
        provisional = self.can_be_superseded()
        if not provisional:
            self.early_log.clear()
        for line in lines:
            e = acsm_log.parse(line)
            if e is None or self.journal is None:
                continue
            if e['type'] == 'damage':
                cars = [c for c, d in self.connected.items() if d == e['driver']]
                if len(cars) != 1:
                    self.log_events['damage of a driver not connected once'] += 1
                    continue
                e['car'] = cars[0]
            if e['type'] in ('damage', 'tyres'):
                key, value = (e['type'], e['car']), e.get('zones', e.get('compound'))
                if self.log_last.get(key) == value:
                    continue
                self.log_last[key] = value
            t, kind, car = e.pop('t'), e.pop('type'), e.pop('car')
            self.journal.event(t, kind, car, **e)
            if provisional:
                self.early_log.append((t, kind, car, e))
            self.log_events[kind] += 1

    # ---- laps --------------------------------------------------------------------------------
    def laps_from_state(self, msg):
        if self.journal is None:
            return
        first = self.laps_session != self.key
        self.laps_session = self.key
        if first:
            self.laps_seen = {}
        for grp in ('ConnectedDrivers', 'DisconnectedDrivers'):
            for d in ((msg.get(grp) or {}).get('Drivers') or {}).values():
                info = d.get('CarInfo') or {}
                guid, car = info.get('DriverGUID', ''), info.get('CarID')
                for model, c in (d.get('Cars') or {}).items():
                    n, key = int(c.get('NumLaps') or 0), (guid, model)
                    before = self.laps_seen.get(key)
                    self.laps_seen[key] = n
                    if first or (before is None and grp == 'DisconnectedDrivers'):
                        continue        # baseline: laps from before we were watching
                    if n > (before or 0) and car is not None and c.get('LastLap'):
                        t = parse_time(c.get('LastLapCompletedTime')) or time.time()
                        lap_ms = int(c['LastLap'] // 1000000)
                        self.journal.event(t, 'lap', car, lap_ms=lap_ms, cuts=0, laps=n)
                        log.info('lap car %s %s: %d.%03d s (lap %d)', car, info.get('DriverName', ''),
                                 lap_ms // 1000, lap_ms % 1000, n)

    def schedule_refresh(self):
        if self.refresh_due is None or self.refresh_due.done():
            self.refresh_due = asyncio.get_running_loop().create_task(self.refresh_state())

    async def refresh_state(self):
        """A second, short connection: ACSM sends the full state on connect."""
        await asyncio.sleep(0.5)
        try:
            url = 'ws://127.0.0.1:%d/api/race-control' % web_port(self.args.server_dir)
            async with websockets.connect(url, max_size=None, ping_interval=None, open_timeout=5,
                                          close_timeout=0.5) as ws:
                for _ in range(20):
                    m = json.loads(await asyncio.wait_for(ws.recv(), 5))
                    if m.get('EventType') == EV_RACE_CONTROL:
                        self.laps_from_state(m.get('Message') or {})
                        self.match_state_positions(m.get('Message') or {})
                        return
        except Exception as e:
            log.warning('state refresh failed: %s: %s', type(e).__name__, e)

    # ---- own-car detail uploads ---------------------------------------------------------------
    async def detail_client(self, reader, writer):
        """One HTTP request on the detail port: POST = an own-car detail upload (accept_detail); GET /info and
        GET /live?seconds=N serve a viewer's Replay Scrubber (see live_window)."""
        status, body, extra = 400, b'', ''
        try:
            head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 10)
            lines = head.decode('latin-1').split('\r\n')
            words = lines[0].split(' ')
            method, target = words[0], words[1] if len(words) > 1 else '/'
            hdr = {}
            for line in lines[1:]:
                k, _, v = line.partition(':')
                hdr[k.strip().lower()] = v.strip()
            if method == 'GET':
                status, body, extra = await self.handle_get(target)
            elif method != 'POST':
                status = 405
            else:
                length = int(hdr.get('content-length') or -1)
                if length < 0 or length > detail.MAX_UPLOAD_BYTES:
                    status = 413
                else:
                    data = await asyncio.wait_for(reader.readexactly(length), 15)
                    ip = hdr.get('cf-connecting-ip') or hdr.get('x-forwarded-for', '').split(',')[0].strip() or \
                        writer.get_extra_info('peername')[0]
                    status = self.accept_detail(ip, data)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, asyncio.LimitOverrunError, ValueError, OSError):
            status = 400
        reason = {200: 'OK', 204: 'No Content', 400: 'Bad Request', 403: 'Forbidden', 404: 'Not Found',
                  405: 'Method Not Allowed', 413: 'Payload Too Large', 429: 'Too Many Requests', 500: 'Error',
                  503: 'Service Unavailable'}.get(status, 'Error')
        try:
            writer.write(('HTTP/1.1 %d %s\r\nContent-Length: %d\r\nConnection: close\r\nCache-Control: no-store\r\n%s\r\n'
                          % (status, reason, len(body), extra)).encode() + body)
            await writer.drain()
            writer.close()
        except OSError:
            pass

    # ---- live window for viewers ----------------------------------------------------------------
    async def handle_get(self, target):
        """(status, body, extra header lines) for a GET."""
        # Apache's <Location "/replay-detail/RAC1"> + ProxyPass ".../" forwards "/replay-detail/RAC1/info" as "//info",
        # which urlsplit would read as a host name: split the path and the query by hand.
        raw_path, _, raw_query = target.partition('?')
        query = urllib.parse.parse_qs(raw_query)
        path = '/' + raw_path.strip('/')
        if path == '/info':
            return 200, json.dumps(self.live_info()).encode(), 'Content-Type: application/json\r\n'
        if path == '/live':
            try:
                seconds = float((query.get('seconds') or [LIVE_DEFAULT_S])[0])
            except ValueError:
                return 400, b'seconds must be a number', ''
            return await self.live_window(min(LIVE_MAX_S, max(LIVE_MIN_S, seconds)))
        return 404, b'', ''

    def live_info(self):
        meta = self.journal.meta if self.journal is not None else {}
        return dict(label=getattr(self.args, 'label', None), udp_port=self.udp_port, recording=self.journal is not None,
                    track=meta.get('track'), layout=meta.get('layout'), session=meta.get('session'),
                    cars=len(meta.get('cars') or []), connected=len(self.connected), start_unix=meta.get('start_unix'),
                    live_max_s=LIVE_MAX_S)

    async def live_window(self, seconds):
        """The last `seconds` of the running session as an .acreplay (build_live), built off the event loop. One at a
        time: a second request while one builds gets 429."""
        if self.journal is None:
            return 503, b'no session is being recorded', ''
        if self.live_lock is None:
            self.live_lock = asyncio.Lock()
        if self.live_lock.locked():
            return 429, b'a window is being built', ''
        async with self.live_lock:
            self.journal.flush()
            t_to = time.time() - LIVE_LAG_S
            t_from = t_to - seconds
            try:
                data, t_end, frames = await asyncio.get_running_loop().run_in_executor(
                    None, build_live, self.journal.folder, t_from, t_to, cars_dir())
            except LookupError as e:
                return 503, str(e).encode(), ''
            except Exception as e:
                log.warning('live window failed: %s: %s', type(e).__name__, e)
                return 500, b'could not build the window', ''
        age_ms = int((time.time() - t_end) * 1000)
        self.live_served += 1
        extra = ('Content-Type: application/octet-stream\r\nX-Replay-End-Age-Ms: %d\r\nX-Replay-Frames: %d\r\n'
                 'X-Replay-Interval-Ms: %g\r\n' % (age_ms, frames, LIVE_INTERVAL_MS))
        return 200, data, extra

    def accept_detail(self, ip, body):
        try:
            header = detail.parse_header(body)
        except ValueError as e:
            self.detail_rejected += 1
            log.warning('detail upload from %s rejected: %s', ip, e)
            return 400
        how = self.match_detail(ip, header)
        if how is None:
            self.detail_rejected += 1
            if self.detail_rejected <= 20 or self.detail_rejected % 100 == 0:
                log.warning('detail upload for car %s from %s rejected: no match (game clients by server, '
                            'car=address: %s)', header.get('car'), ip,
                            {getattr(r.args, 'label', '?'): sorted(set('%s=%s' % (c, a[0]) for a, c in r.addr_car.items()))
                             for r in self.detail_recorders()})
            return 403
        return self.store_detail(ip, header, how, body)

    def detail_recorders(self):
        yield self

    def match_detail(self, ip, header):
        """How an upload is known to come from the driver of its car on this server ('address', 'remembered',
        'position'), or None."""
        car = header.get('car')
        how = 'address' if any(c == car and a[0] == ip for a, c in self.addr_car.items()) else None
        if how is None and car in self.upload_ip.get(ip, ()) and car in self.addr_car.values():
            how = 'remembered'
        last = header.get('last_position')
        if how is None and last and car in self.addr_car.values():
            now = time.time()
            near = [sum((a - b) ** 2 for a, b in zip(p, last)) ** 0.5
                    for t, p in self.car_track.get(car, ()) if now - t <= 20]
            if near and min(near) <= 2.0:
                how = 'position'
                self.upload_ip[ip].add(car)
        return how

    def store_detail(self, ip, header, how, body):
        car = header.get('car')
        if self.detail_paths[how] == 0:
            log.info('first detail upload for car %s from %s accepted (matched by %s)', car, ip, how)
        self.detail_paths[how] += 1
        if self.journal is not None:
            detail.store_upload(self.journal.folder, time.time(), body)
            self.detail_ok += 1
        return 204

    # ---- packet capture ----------------------------------------------------------------------
    def match_by_position(self, t, msg):
        """A websocket update names the car: a client whose slot we do not know yet and whose last
        packet was at that spot is that car (several cars in one pit lane are metres apart)."""
        car = msg.get('CarID')
        if car is None:
            return
        now_addr = [a for a, c in self.addr_car.items() if c == car]
        if now_addr and all(t - self.addr_seen.get(a, (0, None))[0] < 2.0 for a in now_addr):
            return                      # that car's current client is still sending
        pos = vec3(msg.get('Pos'))
        best = None
        for addr, (seen, p) in self.addr_seen.items():
            if addr in self.addr_car or t - seen > 1.0:
                continue
            d = sum((a - b) ** 2 for a, b in zip(pos, p)) ** 0.5
            if d < 1.5 and (best is None or d < best[0]):
                best = (d, addr)
        if best:
            self.assign(best[1], car, 'matched by position, %.2f m' % best[0])

    def on_packets(self):
        for _ in range(2000):
            try:
                d = self.capture.recv(2048)
            except (BlockingIOError, InterruptedError):
                return
            t = time.time()
            off = 18 if d[12:14] == b'\x81\x00' else 14
            if len(d) < off + 28 or d[off] >> 4 != 4 or d[off + 9] != 17:
                continue
            ihl = (d[off] & 15) * 4
            u = off + ihl
            sport, dport, ulen = struct.unpack_from('>HHH', d, u)
            if dport != self.udp_port:
                continue
            # The payload ends where the UDP length says, not at the end of the frame: Ethernet pads short
            # frames to 60 bytes, so the 2-byte hello (0x4E + car) arrived looking 18 bytes long and was
            # never recognised (not once in the logs up to 30 Nov 2026).
            data = d[u + 8:u + ulen] if ulen >= 8 else d[u + 8:]
            if not data:
                continue
            addr = (socket.inet_ntoa(d[off + 12:off + 16]), sport)
            if data[0] == PKT_CAR_UPDATE and len(data) >= CAR_UPDATE.size:
                v = CAR_UPDATE.unpack_from(data)
                pos = v[3:6]
                self.addr_seen[addr] = (t, pos)
                car = self.addr_car.get(addr)
                if car is None:
                    q = self.pending[addr]
                    if len(q) == q.maxlen:
                        self.unmatched += 1
                        self.dropped_unmatched += 1
                    q.append((t, v))
                    if len(q) % 60 == 1:        # about every 2 s: ask ACSM who is where
                        self.schedule_refresh()
                    continue
                self.write_update(t, car, v)
            elif data[0] == PKT_UDP_HELLO and len(data) == 2:
                if self.addr_car.get(addr) != data[1]:
                    self.assign(addr, data[1], 'announced')

    def write_update(self, t, car, v):
        pos = v[3:6]
        if self.journal is None or max(abs(x) for x in pos) > 1e5 or pos == (0.0, 0.0, 0.0):
            return
        if car not in self.connected:
            self.connect(t, self.known.get(car) or dict(CarID=car, DriverName=''))
        self.journal.sample(t, car, pos, v[6:9], v[9:12], v[18], v[19], steer=v[16], gas=v[22],
                            status=v[20], client_ts=v[2], wheel_angle=v[17])
        self.samples += 1
        self.stats_n += 1
        self.car_track[car].append((t, pos))

    def assign(self, addr, car, how):
        for a in [a for a, c in self.addr_car.items() if c == car and a != addr]:
            del self.addr_car[a]                # the slot has a new client
        self.addr_car[addr] = car
        held = self.pending.pop(addr, None)
        log.info('car %s is %s:%d (%s)%s', car, addr[0], addr[1], how,
                 ', %d held updates written' % len(held) if held else '')
        for t, v in held or ():
            self.write_update(t, car, v)

    def match_state_positions(self, msg):
        """Full state: ConnectedDrivers carry each car's last position. Unknown clients whose latest
        packet is within 3 m of one of them (and no other) are that car."""
        if not self.pending:
            return
        cars = {}
        for d in ((msg.get('ConnectedDrivers') or {}).get('Drivers') or {}).values():
            info = d.get('CarInfo') or {}
            if info.get('CarID') is not None and d.get('LastPos'):
                cars[info['CarID']] = vec3(d['LastPos'])
                self.known.setdefault(info['CarID'], info)
                if self.journal is not None and info['CarID'] not in self.connected:
                    self.connect(time.time(), info)
        for addr, q in list(self.pending.items()):
            if not q or addr in self.addr_car:
                continue
            pos = q[-1][1][3:6]
            near = [(sum((a - b) ** 2 for a, b in zip(pos, p)) ** 0.5, car) for car, p in cars.items()
                    if car not in self.addr_car.values()]
            near = sorted(x for x in near if x[0] <= 3.0)
            if len(near) == 1 or (len(near) > 1 and near[1][0] - near[0][0] > 2.0):
                self.assign(addr, near[0][1], 'matched to ACSM state, %.2f m' % near[0][0])

    def start_capture(self, loop):
        self.udp_port = game_udp_port(self.args.server_dir)
        self.capture = open_capture(self.args.capture, self.udp_port)
        loop.add_reader(self.capture.fileno(), self.on_packets)
        log.info('capturing car updates on %s, UDP port %d', self.args.capture, self.udp_port)

    # ---- main loop ---------------------------------------------------------------------------
    def log_detail_stats(self):
        if self.detail_ok or self.detail_rejected:
            log.info('detail uploads in 5 min: %d stored, %d rejected (matched so far: %s)', self.detail_ok,
                     self.detail_rejected, dict(self.detail_paths))
            self.detail_ok = self.detail_rejected = 0

    async def housekeeping(self):
        while True:
            await asyncio.sleep(3)
            self.read_log()
            if self.journal is not None:
                self.journal.flush()
                if self.raw:
                    self.raw.flush()
            now = time.time()
            for addr in [a for a, (seen, _) in self.addr_seen.items() if now - seen > 30]:
                del self.addr_seen[addr]
                self.addr_car.pop(addr, None)
                held = self.pending.pop(addr, None)
                if held:
                    self.dropped_unmatched += len(held)
                    self.unmatched += len(held)
            if now - self.stats_t >= 300 and self.log_events:
                log.info('session log events in 5 min: %s', dict(self.log_events))
                self.log_events.clear()
            if now - self.stats_t >= 300:
                self.log_detail_stats()
                if self.unmatched:
                    log.warning('%d car updates from clients whose car is not known yet were dropped', self.unmatched)
                    self.unmatched = 0
                if self.stats_n:
                    log.info('%d samples in 5 min, %d cars connected (%.1f updates/s per car)', self.stats_n,
                             len(self.connected), self.stats_n / (now - self.stats_t) / max(1, len(self.connected)))
                self.stats_t, self.stats_n = now, 0

    async def run(self):
        delay = 1
        while True:
            try:
                url = 'ws://127.0.0.1:%d/api/race-control' % web_port(self.args.server_dir)
                async with websockets.connect(url, max_size=None, ping_interval=None, close_timeout=0.5) as ws:
                    log.info('connected to %s', url)
                    delay = 1
                    async for raw in ws:
                        self.handle(raw)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # the server restarting, mostly
                log.warning('feed lost (%s: %s); retrying in %d s', type(e).__name__, e, delay)
            if self.journal is not None:
                self.journal.flush()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)


async def amain(args):
    rec = Recorder(args)
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    if args.capture:
        rec.start_capture(loop)
    if args.detail_port:
        await asyncio.start_server(rec.detail_client, '127.0.0.1', args.detail_port, limit=8192)
        log.info('detail uploads on 127.0.0.1:%d', args.detail_port)
    tasks = [asyncio.create_task(rec.run()), asyncio.create_task(rec.housekeeping())]
    await stop.wait()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    rec.close_session(finished=False)   # the session goes on: the next start resumes this journal
    log.info('stopped')


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--server-dir', required=True)
    p.add_argument('--label', required=True)
    p.add_argument('--journals', default='/var/lib/server-replay/journals')
    p.add_argument('--dump', action='store_true')
    p.add_argument('--detail-port', type=int, help='serve own-car detail uploads on 127.0.0.1:PORT')
    p.add_argument('--capture', metavar='IFACE', help='read car updates off this network interface (needs root)')
    p.add_argument('--publish', help='command run as: <command> <journal folder> <label> when a session ends')
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    asyncio.run(amain(args))


if __name__ == '__main__':
    main()
