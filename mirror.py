#!/usr/bin/env python3
"""Mirror server: shows a recorded or running session to game clients as if it were the race server.

    python mirror.py --live <journals folder of one recorder> [--delay 5] [--info-url http://127.0.0.1:9081/INFO]
    python mirror.py <journal folder> [--from -30]
                     common: [--port 9700] [--http-port 9780] [--bind 0.0.0.0] [--label RAC1] [--max-viewers 30]

A viewer's game joins this server instead of the race server and watches from the pits. It takes no slot on
the race server and nothing it does reaches the race. Every viewer has a private view: the race server's
entry list plus one car, its own, which no other viewer sees, so viewers never count against each other.

--live follows the session a recorder is writing (the newest journal without finished_unix), `--delay`
seconds behind: the recorder writes its files in bursts up to 3 s apart, and what is not on disk cannot be
shown. A viewer who joins when no session is recorded is refused with a message. When the session ends the
viewers are told and disconnected; they join again for the next session (a game that is sent a new race
session is put on the grid, see below).

A journal folder instead plays that finished session: playback starts when the first viewer has loaded,
`--from` seconds from the session start (lights out for a race; negative = before it), and stops when the
last one leaves.

What a viewer's game receives is what a driver's game receives from the real server: the join handshake,
the car list, driver names, car updates at the recorded rate (packet 0x46, one per recorded sample), laps
with standings, connects and disconnects, tyre changes and the race start. The journal has no wheel speeds,
so the four wheel-speed bytes are worked out from the car's speed.

Car numbers. The game parks its own car in the pit box of its car number and has none beyond the track's
boxes ("REQUESTING SPAWN SET PIT POSITION:28 BUT ONLY 28", and the car falls from the origin). So a viewer
gets the number of the lowest entry-list slot that has had no driver in this session, and drives that slot's
car model; the slot itself is shown under the one extra number after the list, which is fine for a car that
is only drawn. With every slot taken, the viewer shares the last box. Each viewer therefore has its own
numbering, and every packet that names a car is written per viewer.

Learned from the game (CSP 0.3.2, 30 Nov 2026):
- The standings in a lap packet (0x49) need one row per car the game has loaded, whatever the count byte
  says: with fewer the game stops with "UDPPacket out of bounds".
- The game asks for the session now and then (0x4F, with the type it has). An answer (0x4A) starts the session
  anew in the game: back to the pit menu, and onto the grid in a race. So it is answered only when the type is
  wrong, and never sent at join: the handshake always says "the session is running" (a game that joins a race
  before its start is put on the grid too) and the real start time arrives with the race start packets (0x57).

Clocks: every sample is stamped with the time its sender measured (client_ts), moved to the mirror's clock by
an offset fitted per car while reading (the median of arrival time - client_ts over its last 10 s), so
network jitter in the recording does not reach the viewer. The offset includes each driver's own network
delay, which the journal does not hold: cars are late by their driver's ping (tens of ms) relative to what
the real server sends.

Standard library only. Protocol layouts follow AssettoServer's packet classes (github.com/compujuckel/
AssettoServer) and were checked with ac-spectator (github.com/mishan/assetto-ts) as a client.
"""
import argparse
import asyncio
import collections
import heapq
import json
import logging
import math
import os
import re
import statistics
import struct
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from journal import FORMAT, RECORD  # noqa: E402

log = logging.getLogger('mirror')

# packet ids (AC client protocol)
P_P2P, P_MANDATORY_PIT, P_HANDSHAKE, P_HANDSHAKE_OK, P_CAR_LIST_REQ, P_CAR_LIST = 0x0D, 0x0E, 0x3D, 0x3E, 0x3F, 0x40
P_UNSUPPORTED, P_CLEAN_EXIT, P_CHECKSUM, P_NO_SLOTS, P_POSITION, P_CHAT = 0x42, 0x43, 0x44, 0x45, 0x46, 0x47
P_LAP, P_SESSION, P_RACE_OVER, P_DISCONNECTED, P_UDP_HELLO, P_SESSION_REQ = 0x49, 0x4A, 0x4B, 0x4D, 0x4E, 0x4F
P_TYRES, P_WELCOME, P_RACE_START, P_SPLIT, P_CONNECTED, P_DRIVER_INFO = 0x50, 0x51, 0x57, 0x58, 0x5A, 0x5B
P_AUTH_FAILED, P_BOP, P_WEATHER, P_LOBBY, P_PONG, P_PING = 0x6F, 0x70, 0x78, 0xC8, 0xF8, 0xF9
PROTOCOL_VERSION = 202
SCAN_LAST = 8              # journals (by name) the live mirror considers when it looks for the newest

# The viewer's own car passes through the race cars: a CSP online script, handed to the game in the welcome
# message's extra options and fetched from the mirror's HTTP port, switches its collisions off. Car 0 is the
# local car in an online game. The same call AssettoServer's client script and its FastTravel plugin make.
# CSP runs a server's scripts only when the track name carries a minimum CSP version (track_options), and the
# section header must be written as [SCRIPT_...] (CSP numbers it; a name of our own was not run, 16 Nov 2026).
SCRIPTS_MIN_CSP = 2144
VIEWER_SCRIPT_PATH = '/rac-mirror-viewer.lua'
VIEWER_SCRIPT = """-- RAC mirror: the viewer's own car stays visible but passes through every other car.
local function apart()
  if physics and physics.disableCarCollisions then physics.disableCarCollisions(0, true) end
end
apart()
local wait = 0
function script.update(dt)
  wait = wait + dt
  if wait > 5 then wait = 0; apart() end      -- again now and then: after going to the pits or a new session
end
"""
VIEWER_OPTIONS = "[SCRIPT_...]\nSCRIPT = 'http://{ServerIP}:{ServerHTTPPort}%s'\n" % VIEWER_SCRIPT_PATH


def welcome_with_options(text, options):
    """A welcome message carrying CSP extra options: 32 tabs, "$CSP0:", the options zlib-compressed in base64
    without its padding (as AssettoServer's CSPServerExtraOptionsParser writes it)."""
    import base64
    import zlib
    return text + '\t' * 32 + '$CSP0:' + base64.b64encode(zlib.compress(options.encode('utf8'))).decode().rstrip('=')
SESSION_TYPES = {'BOOKING': 0, 'PRACTICE': 1, 'QUALIFY': 2, 'RACE': 3}

# server -> client car update: id, car, sequence, timestamp (receiver's clock, ms), sender's ping, position,
# rotation, velocity, 4 wheel speed bytes, steering byte, wheel angle byte, rpm, gear, status, performance
# delta, throttle
POSITION_OUT = struct.Struct('<BBBIH3f3f3f4BBBHBIhB')
assert POSITION_OUT.size == 61
WHEEL_DIAMETER_M = 0.62
STINT_GAP_MS = 2000.0               # a jump of a car's clock offset by more than this is another game start
CLOCK_WINDOW = 300                  # samples (10 s) the offset is the median of
LOAD_TIMEOUT_S = 600.0              # a game that has joined but not loaded by then is dropped
PONG_TIMEOUT_S = 15.0


def s8(text):
    """u8 length + UTF-8 bytes."""
    b = (text or '').encode('utf8')[:255]
    return bytes([len(b)]) + b


def s32(text, big=False):
    """Length in characters (u8, or u16 when big) + UTF-32LE."""
    text = (text or '')[:65535 if big else 255]
    return struct.pack('<H' if big else '<B', len(text)) + text.encode('utf-32-le')


def read_s8(buf, pos):
    n = buf[pos]
    return buf[pos + 1:pos + 1 + n].decode('utf8', 'replace'), pos + 1 + n


def read_s32(buf, pos):
    n = buf[pos]
    return buf[pos + 1:pos + 1 + 4 * n].decode('utf-32-le', 'replace'), pos + 1 + 4 * n


def wheel_speed_byte(speed, reverse):
    """The wheel angular speed byte, as AssettoServer writes it for its own cars."""
    w = speed / (math.pi * WHEEL_DIAMETER_M) * 6.0
    v = round(math.log10(w + 1.0) * 20.0) * (-1 if reverse else 1)
    return int(min(154, max(-100, v)) + 100)


def read_meta(folder):
    try:
        with open(os.path.join(folder, 'session.json'), encoding='utf8') as f:
            meta = json.load(f)
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) and meta.get('format') == FORMAT else None


class CarClock:
    """One car's clock offset (arrival time - its own timestamp, ms), fitted as samples are read."""
    __slots__ = ('used', 'recent', 'n')

    def __init__(self):
        self.used, self.recent, self.n = None, collections.deque(maxlen=CLOCK_WINDOW), 0

    def measured(self, t, ts):
        """The unix time a sample was taken, from its arrival time and its sender's timestamp."""
        if not ts:
            return t
        off = t * 1000.0 - ts
        if self.used is None or abs(off - self.used) > STINT_GAP_MS:
            self.used, self.n = off, 0
            self.recent.clear()
        self.recent.append(off)
        self.n += 1
        if self.n % 15 == 0:
            self.used += (statistics.median(self.recent) - self.used) * 0.3
        return (ts + self.used) / 1000.0


class Journal:
    """A journal folder read as it is played: finished, or still being written by a recorder."""

    def __init__(self, folder, meta):
        self.folder, self.meta = folder, meta
        self.meta_mtime = self._mtime()
        self.start = float(meta.get('start_unix') or 0.0)
        self.slots = {int(c['id']): c for c in meta.get('cars') or [] if c.get('model')}
        self.samples = collections.deque()      # records read and not yet played
        self.events = []                        # heap of (t, order, event) read and not yet played
        self.order = 0
        self.had_driver = set()                 # slots with a connect event in what has been read
        self.last_t = 0.0                       # arrival time of the last sample read
        self.clocks = {}
        self._fs = self._fe = None
        self._ebuf = b''
        self._sbuf = b''

    def _mtime(self):
        try:
            return os.stat(os.path.join(self.folder, 'session.json')).st_mtime
        except OSError:
            return 0.0

    def refresh_meta(self):
        """Reads session.json again when it has changed (the recorder rewrites it: a slot's car, the end)."""
        m = self._mtime()
        if m != self.meta_mtime:
            meta = read_meta(self.folder)
            if meta:
                self.meta, self.meta_mtime = meta, m
                self.slots = {int(c['id']): c for c in meta.get('cars') or [] if c.get('model')}

    @property
    def finished(self):
        return 'finished_unix' in self.meta

    def _open(self):
        if self._fs is None:
            try:
                self._fs = open(os.path.join(self.folder, 'samples.bin'), 'rb')
            except OSError:
                pass
        if self._fe is None:
            try:
                self._fe = open(os.path.join(self.folder, 'events.jsonl'), 'rb')
            except OSError:
                pass

    def seek(self, t):
        """Leaves out the samples that arrived before t (they are sorted by arrival)."""
        self._open()
        if self._fs is None:
            return
        size = os.fstat(self._fs.fileno()).st_size // RECORD.size
        lo, hi = 0, size
        while lo < hi:
            mid = (lo + hi) // 2
            self._fs.seek(mid * RECORD.size)
            if struct.unpack('<d', self._fs.read(8))[0] < t:
                lo = mid + 1
            else:
                hi = mid
        self._fs.seek(lo * RECORD.size)

    def read(self, until=None, samples=True):
        """Reads what the files have that is new: all events, and (unless samples is False) samples up to
        arrival time `until` (all when None)."""
        self._open()
        if self._fe is not None:
            data = self._ebuf + self._fe.read()
            lines = data.split(b'\n')
            self._ebuf = lines.pop()            # a line the recorder has not finished writing
            for line in lines:
                try:
                    e = json.loads(line)
                    t = float(e['t'])
                except (ValueError, KeyError, TypeError):
                    continue
                self.add_event(e, t)
        if self._fs is not None and samples:
            while until is None or self.last_t <= until:
                data = self._sbuf + self._fs.read(64 * 1024)
                whole = len(data) - len(data) % RECORD.size
                self._sbuf = data[whole:]
                if not whole:
                    break
                for r in RECORD.iter_unpack(data[:whole]):
                    self.add_sample(r)

    def add_event(self, e, t):
        """Queues an event (a dict as in events.jsonl) for time t."""
        if e.get('type') == 'connect' and isinstance(e.get('car'), int):
            self.had_driver.add(e['car'])
        self.order += 1
        heapq.heappush(self.events, (t, self.order, e))

    def add_sample(self, r):
        """Queues a sample (a tuple in the order of journal.RECORD)."""
        clock = self.clocks.get(r[2])
        if clock is None:
            clock = self.clocks[r[2]] = CarClock()
        self.samples.append((r, clock.measured(r[0], r[1])))
        self.last_t = r[0]

    def close(self):
        for f in (self._fs, self._fe):
            if f is not None:
                f.close()
        self._fs = self._fe = None


class Viewer:
    def __init__(self, mirror, reader, writer):
        self.mirror, self.reader, self.writer = mirror, reader, writer
        self.ip = writer.get_extra_info('peername')[0]
        self.name = '?'
        self.car = None             # its own car id = the slot whose pit box it stands in
        self.extra = None           # the id under which that slot's own car is shown to it
        self.udp = None             # (ip, port) once the game has said hello on UDP
        self.loaded = False         # its first car update has arrived
        self.offset = None          # mirror clock - viewer's game clock, ms (None until the first pong)
        self.ping = 0
        self.joined = time.monotonic()
        self.last_ping = self.last_pong = 0.0
        self.last_start = 0.0
        self.sent = 0
        self.closed = False

    def cid(self, slot):
        """The car id this viewer knows a race server slot by."""
        return self.extra if slot == self.car else slot

    def send(self, payload):
        if self.closed:
            return
        try:
            self.writer.write(struct.pack('<H', len(payload)) + payload)
        except (OSError, RuntimeError):
            self.close('TCP send failed')

    def send_udp(self, payload):
        if self.udp and not self.closed:
            self.mirror.udp.sendto(payload, self.udp)

    def close(self, why):
        if self.closed:
            return
        self.closed = True
        if self.car is not None:
            log.info('%s left (%s); %d car updates sent', self.name, why, self.sent)
        try:
            self.writer.close()
        except (OSError, RuntimeError):
            pass
        self.mirror.viewer_gone(self)


class UdpSide(asyncio.DatagramProtocol):
    def __init__(self, mirror):
        self.mirror = mirror

    def connection_made(self, transport):
        self.mirror.udp = transport

    def datagram_received(self, data, addr):
        try:
            self.mirror.on_udp(data, addr)
        except Exception:
            log.exception('UDP packet from %s:%d', *addr[:2])

    def error_received(self, exc):      # Windows reports a closed port on the other side here
        pass


class Mirror:
    def __init__(self, args):
        self.args = args
        self.live = bool(args.live)
        # Direct: a recorder in this process hands every event and sample over as it arrives (push_event,
        # push_sample), so nothing waits for a file to be written. The journal's files are then read only
        # once, when the journal is opened, for the state so far.
        self.direct = bool(getattr(args, 'direct', False))
        self.journal_key = None
        self.viewers = []
        self.sample_sink = None
        self.remote_viewers = 0
        self.udp = None
        self.boot = time.monotonic()
        self.journal = None
        self.count = 0
        self.session_type = 3
        self.total_laps = 0
        self.info = {}              # the race server's own /INFO, for the session's length (live)
        self.server_down = False    # live: that /INFO does not answer, so the newest journal is a leftover
        self.last_info = 0.0
        self.playing = False
        self.t0 = self.m0 = self.ms0 = 0.0
        self.last_scan = 0.0
        self.clear_state()
        if not self.live:
            meta = read_meta(args.journal)
            if meta is None:
                raise SystemExit('%s is not a %s journal' % (args.journal, FORMAT))
            self.open_journal(args.journal, meta)

    # ---- clocks ----------------------------------------------------------------------------------
    def now_ms(self):
        """The mirror's clock, ms. Starts high so a viewer's first packets are not near zero."""
        return int((time.monotonic() - self.boot) * 1000) + 100000

    def journal_now(self):
        """The journal time being shown now."""
        if self.live:
            return time.time() - self.args.delay
        if not self.playing:
            return self.t0
        return self.t0 + (time.monotonic() - self.m0)

    def to_ms(self, t):
        """A journal time on the mirror's clock."""
        if self.live:
            return self.now_ms() + (t - self.journal_now()) * 1000.0
        return self.ms0 + (t - self.t0) * 1000.0

    # ---- the session being shown --------------------------------------------------------------------
    def clear_state(self):
        self.drivers = {}           # slot -> (name, nation)
        self.laps = {}              # slot -> [laps, total ms, best ms]
        self.tyres = {}             # slot -> compound
        self.seq = collections.defaultdict(int)
        self.ended = False

    def open_journal(self, folder, meta):
        if self.journal is not None:
            self.journal.close()
        self.clear_state()
        j = self.journal = Journal(folder, meta)
        self.journal_key = os.path.normcase(os.path.abspath(folder))
        self.session_type = SESSION_TYPES.get(meta.get('session', 'RACE'), 3)
        if self.args.session_as:
            self.session_type = SESSION_TYPES[self.args.session_as.upper()]
        self.count = (max(j.slots) + 1) if j.slots else 0      # entry list slots: car ids 0..count-1
        if self.live:
            flush = getattr(self.args, 'flush', None)
            if flush is not None:
                flush()             # direct: what the recorder has not written yet must be in the files now
            j.read()                # everything so far is the state; what follows is played
            now = self.journal_now()
            self.apply_until(now, announce=False)
            while j.samples and j.samples[0][0][0] <= now:
                j.samples.popleft()
        else:
            self.t0 = j.start + self.args.start_at
            j.read(samples=False)   # all events
            self.total_laps = max(collections.Counter(
                e['car'] for _, _, e in j.events if e.get('type') == 'lap').values(), default=0)
            self.apply_until(self.t0, announce=False)
            j.seek(self.t0)
        log.info('showing %s: %s %s, %s, %d slots, %d drivers connected', os.path.basename(folder.rstrip('/\\')),
                 meta.get('track'), meta.get('layout', ''), meta.get('session'), self.count, len(self.drivers))

    def close_journal(self, why):
        log.info('%s', why)
        viewers, self.viewers = self.viewers, []
        for v in viewers:
            v.send(bytes([P_CHAT, v.car]) + s32('RAC mirror: %s. Join again to go on watching.' % why))
        asyncio.get_running_loop().call_later(2.0, lambda: [v.close(why) for v in viewers])
        if self.journal is not None:
            self.journal.close()
        self.journal = None
        self.count = 0
        self.clear_state()

    def scan(self):
        """Live: finds the journal the recorder is writing. A finished one is played to its end first."""
        base = self.args.live
        j = self.journal
        if j is not None:
            j.refresh_meta()
            if j.finished and not j.samples and not j.events and \
                    self.journal_now() > float(j.meta['finished_unix']) + 1.0:
                self.close_journal('the session has ended')
                j = None
        newest = None
        try:
            names = sorted(n for n in os.listdir(base) if re.match(r'\d{8}-\d{6}_', n))
        except OSError:
            names = []
        # Only the newest: an older journal without an end is a leftover. Newest by when the recorder opened it,
        # not by name: a name carries the session's announced start, which can lie ahead (on 6 Dec 2026 a
        # race announced at 19:05:22 and then at 19:03:23 left a finished "190522" journal that sorted after
        # the real race and hid it for the whole race). The last few names are enough to look at.
        found = []
        for name in names[-SCAN_LAST:]:
            meta = read_meta(os.path.join(base, name))
            if meta is not None:
                found.append((float(meta.get('opened_unix') or meta.get('start_unix') or 0), name, meta))
        if found:
            _, name, meta = max(found, key=lambda x: (x[0], x[1]))
            if 'finished_unix' not in meta:
                newest = (os.path.join(base, name), meta)
        if newest is None:
            return
        if j is None:
            self.open_journal(*newest)
            self.last_info = 0.0
        elif os.path.normpath(newest[0]) != os.path.normpath(j.folder) and not j.samples:
            self.close_journal('a new session has started')

    def track_options(self):
        """The prefix of the track name that carries CSP's minimum version and track flags ("csp/3465/../" or
        "csp/3465/../B/../"), as the race server sends it to its drivers: the viewer's game then loads the track
        as theirs does. The version is at least SCRIPTS_MIN_CSP, because CSP runs a server's scripts (the one
        that switches off the viewer car's collisions) only when a minimum version is set."""
        m = re.match(r'csp/(\d+)/\.\.((?:/\w+/\.\.)?)/', str(self.info.get('track') or ''))
        version, flags = (int(m.group(1)), m.group(2)) if m else (0, '')
        return 'csp/%d/..%s/' % (max(version, SCRIPTS_MIN_CSP), flags)

    def fetch_info(self):
        """The race server's /INFO, asked every 30 s: its session lengths, and whether it runs at all (a
        recorder whose server is stopped leaves its last journal without an end). Runs in a thread."""
        if not self.args.info_url:
            return
        try:
            with urllib.request.urlopen(self.args.info_url, timeout=3) as r:
                info = json.loads(r.read().decode('utf8', 'replace'))
            if not isinstance(info, dict):
                raise ValueError('not a JSON object')
            if self.server_down:
                log.info('the race server answers again')
            self.info, self.server_down = info, False
        except (OSError, ValueError) as e:
            if not self.server_down:
                log.info('the race server does not answer (%s): new viewers are refused until it does', e)
            self.server_down = True

    def length(self):
        """(laps, minutes) of the session, as the game is told."""
        if not self.live:
            return (self.total_laps, 0) if self.session_type == 3 and self.total_laps else (0, 60)
        try:
            n = self.info['sessiontypes'].index(self.session_type)
            d = int(self.info['durations'][n])
            if self.session_type == 3 and not self.info.get('timed'):
                return min(d, 65535), 0
            return 0, min(d, 65535)
        except (KeyError, ValueError, IndexError, TypeError):
            return (0, 60)

    def start_playback(self):
        """A finished journal: from the start point, when the first viewer has loaded."""
        self.open_journal(self.journal.folder, self.journal.meta)
        self.playing = True
        self.m0 = time.monotonic()
        self.ms0 = float(self.now_ms())
        log.info('playback starts %.0f s %s the session start', abs(self.args.start_at),
                 'before' if self.args.start_at < 0 else 'after')

    def _mine(self, folder):
        """Is `folder` the journal being shown? If not, look for the running journal again soon: the
        recorder has started another one."""
        if self.journal is not None and os.path.normcase(os.path.abspath(folder)) == self.journal_key:
            return True
        self.last_scan = min(self.last_scan, time.monotonic() - 0.8)
        return False

    def push_event(self, folder, e):
        """Direct mode: the recorder has just written this event to the journal in `folder`."""
        if self._mine(folder):
            try:
                self.journal.add_event(e, float(e['t']))
            except (KeyError, TypeError, ValueError):
                pass

    def push_sample(self, folder, r):
        """Direct mode: the recorder has just written this sample (journal.RECORD order)."""
        if self._mine(folder):
            self.journal.add_sample(r)

    def apply_until(self, t, announce=True):
        events = self.journal.events
        while events and events[0][0] <= t:
            self.apply_event(heapq.heappop(events)[2], announce)

    def apply_event(self, e, announce=True):
        slot = e.get('car')
        if not isinstance(slot, int) or not 0 <= slot < self.count:
            return
        kind = e.get('type')
        if kind == 'connect':
            self.drivers[slot] = (e.get('driver') or 'Driver %d' % slot, e.get('nation') or '')
            if announce:
                name, nation = self.drivers[slot]
                for v in self.watching():
                    v.send(bytes([P_CONNECTED, v.cid(slot)]) + s8(name) + s8(nation))
                    v.send(self.driver_info(v, [slot]))
        elif kind == 'disconnect':
            if self.drivers.pop(slot, None) and announce:
                for v in self.watching():
                    v.send(bytes([P_DISCONNECTED, v.cid(slot)]))
        elif kind == 'lap':
            row = self.laps.setdefault(slot, [0, 0, 0])
            ms = int(e.get('lap_ms') or 0)
            row[0] += 1
            row[1] += ms
            row[2] = ms if not row[2] else min(row[2], ms)
            if announce:
                for v in self.watching():
                    v.send(self.lap_packet(v, slot, ms, int(e.get('cuts') or 0)))
        elif kind == 'tyres':
            self.tyres[slot] = e.get('compound') or ''
            if announce:
                for v in self.watching():
                    v.send(bytes([P_TYRES, v.cid(slot)]) + s8(self.tyres[slot]))

    def watching(self):
        return [v for v in self.viewers if v.loaded]

    # ---- packets ----------------------------------------------------------------------------------
    def name(self):
        m = self.journal.meta if self.journal else {}
        return 'RAC mirror: ' + (m.get('server') or self.args.label or m.get('label') or 'recorded session')

    def free_slot(self):
        """The slot a new viewer stands in: the lowest that has had no driver, else the lowest that has none
        now, else the last."""
        for taken in (self.journal.had_driver | set(self.drivers), set(self.drivers)):
            free = [s for s in range(self.count) if s not in taken]
            if free:
                return free[0]
        return self.count - 1

    def slot_car(self, slot):
        slots = self.journal.slots
        c = slots.get(slot) or slots[min(slots)]        # a gap in the list looks like the first car
        return c['model'], c.get('skin') or ''

    def handshake_ok(self, viewer):
        m, a = self.journal.meta, self.args
        model, skin = self.slot_car(viewer.car)
        # Always "the session is running": see the notes at the top of this file.
        elapsed = max(1000, int((self.journal_now() - self.journal.start) * 1000))
        laps, minutes = self.length()
        out = bytes([P_HANDSHAKE_OK]) + s32(self.name()) + struct.pack('<HB', a.port, 30)
        out += s8(self.track_options() + m['track']) + s8(m.get('layout', '')) + s8(model) + s8(skin)
        out += struct.pack('<fh?BB??BfffBBii??hhh', float(m.get('sun_angle') or 0.0),
                           -1,              # tyres out: no limit, the viewer's own car is not racing
                           True, 1, 1, True, True,      # blankets, TC, ABS, stability, autoclutch
                           0,               # jump start: car is locked until the start
                           0.0, 0.0, 0.0,   # damage, fuel, tyre wear: off for the viewer's car
                           0, 0,            # forced mirror, contacts per km
                           180000, 90000,   # race over time, result screen time
                           False, True, 0, 0, 0)        # extra lap, gas penalty off, pit window, inverted grid
        out += bytes([viewer.car, 1, self.session_type]) + struct.pack('<HH', laps, minutes)
        out += s8(m.get('session', 'RACE').capitalize()) + bytes([0, self.session_type])
        out += struct.pack('<HH', minutes, laps)
        out += struct.pack('<fBq', 1.0, viewer.car, elapsed)
        out += bytes([0])                   # no files to checksum
        out += s8('')                       # legal tyres: any
        out += struct.pack('<ii', 0, 0)     # random seed, current time
        return out

    def entries(self, own, own_name=''):
        """(car id, model, skin, driver, nation) for every car a viewer standing in slot `own` knows, in car
        id order: the entry list with the viewer in its slot, then that slot's own car."""
        rows = []
        for slot in range(self.count):
            if slot == own:
                rows.append((slot,) + self.slot_car(slot) + (own_name, ''))
            else:
                rows.append((slot,) + self.slot_car(slot) + self.drivers.get(slot, ('', '')))
        return rows + [(self.count,) + self.slot_car(own) + self.drivers.get(own, ('', ''))]

    def car_list(self, viewer, offset):
        page = self.entries(viewer.car, viewer.name)[offset:offset + 10]
        out = bytes([P_CAR_LIST, offset & 0xFF, len(page)])
        for car, model, skin, driver, nation in page:
            out += bytes([car]) + s8(model) + s8(skin) + s8(driver) + s8('') + s8(nation)
            out += bytes([0]) + bytes(20)   # not a spectator slot; five damage zones
        return out

    def driver_info(self, viewer, slots):
        out = bytes([P_DRIVER_INFO, len(slots)])
        for slot in slots:
            out += bytes([viewer.cid(slot)]) + s32(self.drivers[slot][0])
        return out

    def lap_packet(self, viewer, slot, lap_ms, cuts):
        """A lap of `slot` (None: only the standings) with the standings: a row per car the game has."""
        race = self.session_type == 3
        rows = [(viewer.car, 0, 0)]
        for s in range(self.count):
            laps, total, best = self.laps.get(s, (0, 0, 0))
            rows.append((viewer.cid(s), total if race else best, laps))
        if race:
            rows.sort(key=lambda r: (-r[2], r[1], r[0]))
        else:
            rows.sort(key=lambda r: (r[1] == 0, r[1], r[0]))
        out = bytes([P_LAP, 0xFF if slot is None else viewer.cid(slot)])
        out += struct.pack('<IB', lap_ms & 0xFFFFFFFF, min(cuts, 255)) + bytes([len(rows)])
        for car, t, laps in rows:
            out += struct.pack('<BIHB', car, t & 0xFFFFFFFF, min(laps, 65535), 1 if laps else 0)
        return out + struct.pack('<f', 1.0)

    def session_packet(self, viewer):
        laps, minutes = self.length()
        start = int(self.to_ms(self.journal.start) - (viewer.offset or 0))
        out = bytes([P_SESSION]) + s8(self.journal.meta.get('session', 'RACE').capitalize())
        out += bytes([0, self.session_type]) + struct.pack('<HHf', minutes, laps, 1.0)
        out += bytes([c for c in range(self.count + 1) if c != viewer.car] + [viewer.car])   # grid, viewer last
        return out + struct.pack('<q', start)

    def race_start_packet(self, viewer):
        off = viewer.offset or 0
        start = int(self.to_ms(self.journal.start) - off)
        return struct.pack('<BiIH', P_RACE_START, max(-2 ** 31, min(2 ** 31 - 1, start)),
                           (self.now_ms() - off) & 0xFFFFFFFF, viewer.ping)

    def first_update(self, viewer):
        """What the server sends a game once it has loaded."""
        m = self.journal.meta
        text = ('RAC mirror: you are watching %s%s. Nobody sees your own car, it passes through the race cars, and '
                'nothing you do reaches the race.' % (
                    m.get('server') or 'a race',
                    (', about %g s behind' % self.args.delay if self.args.delay >= 0.5 else ', live') if self.live
                    else ' (recorded)'))
        viewer.send(bytes([P_WELCOME, 0]) + s32(welcome_with_options(text, VIEWER_OPTIONS), big=True))
        viewer.send(bytes([P_WEATHER, int(m.get('ambient_c') or 20) & 0xFF, int(m.get('road_c') or 25) & 0xFF])
                    + s32(m.get('weather') or '3_clear') + struct.pack('<hh', 0, 0))
        slots = sorted(self.drivers)
        for i in range(0, len(slots), 20):
            viewer.send(self.driver_info(viewer, slots[i:i + 20]))
        for slot in slots:
            car = viewer.cid(slot)
            viewer.send(bytes([P_MANDATORY_PIT, car, 0]))
            if self.tyres.get(slot):
                viewer.send(bytes([P_TYRES, car]) + s8(self.tyres[slot]))
            viewer.send(bytes([P_BOP, 1, car]) + struct.pack('<ff', 0.0, 0.0))
        viewer.send(self.lap_packet(viewer, None, 0, 0))

    # ---- TCP --------------------------------------------------------------------------------------
    async def on_tcp(self, reader, writer):
        viewer = Viewer(self, reader, writer)
        try:
            while not viewer.closed:
                head = await asyncio.wait_for(reader.readexactly(2), 30.0 if viewer.car is None else None)
                body = await reader.readexactly(struct.unpack('<H', head)[0])
                if body and self.on_tcp_packet(viewer, body) is False:
                    break
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, OSError):
            pass
        except Exception:
            log.exception('TCP packet from %s', viewer.name)
        try:
            await asyncio.wait_for(writer.drain(), 2)       # a refusal should reach the game before the close
        except (asyncio.TimeoutError, ConnectionError, OSError):
            pass
        viewer.close('connection closed')

    def refuse(self, viewer, why):
        log.info('%s refused: %s', viewer.name, why)
        viewer.send(bytes([P_AUTH_FAILED]) + s32(why))
        return False

    def on_tcp_packet(self, viewer, body):
        kind = body[0]
        if viewer.car is None:
            if kind != P_HANDSHAKE or len(body) < 8:
                return False
            version = struct.unpack_from('<H', body, 1)[0]
            guid, pos = read_s8(body, 3)
            viewer.name, pos = read_s32(body, pos)
            viewer.name = viewer.name.strip()[:25] or 'Viewer'
            log.info('%s (%s) joins from %s', viewer.name, guid[:20], viewer.ip)
            if version != PROTOCOL_VERSION:
                viewer.send(bytes([P_UNSUPPORTED]))
                return False
            if self.journal is None or not self.count or self.server_down:
                return self.refuse(viewer, 'No session is running on %s right now.' % (self.args.label or 'the server'))
            if self.count + 1 > 255:
                return self.refuse(viewer, 'This entry list is too long to add a viewer.')
            if len(self.viewers) >= self.args.max_viewers:
                return self.refuse(viewer, 'The mirror is full (%d viewers).' % self.args.max_viewers)
            viewer.car, viewer.extra = self.free_slot(), self.count
            self.viewers.append(viewer)
            viewer.send(self.handshake_ok(viewer))
            log.info('%s gets car %d (%s); %d viewers', viewer.name, viewer.car, self.slot_car(viewer.car)[0],
                     len(self.viewers))
        elif kind == P_CAR_LIST_REQ and self.journal is not None:
            viewer.send(self.car_list(viewer, body[1] if len(body) > 1 else 0))
        elif kind == P_CLEAN_EXIT:
            return False
        # checksums (0x44) are accepted as they are; laps, splits, chat and votes of the viewer's own car
        # are ignored: nobody else sees that car
        return True

    def viewer_gone(self, viewer):
        if viewer in self.viewers:
            self.viewers.remove(viewer)
        if not self.live and self.playing and not self.watching():
            log.info('no viewers left: playback stopped')
            self.playing = False
            self.open_journal(self.journal.folder, self.journal.meta)

    # ---- UDP --------------------------------------------------------------------------------------
    def on_udp(self, data, addr):
        if not data:
            return
        kind = data[0]
        addr = addr[:2]
        if kind == P_LOBBY:
            self.udp.sendto(struct.pack('<BH', P_LOBBY, self.args.http_port), addr)
            return
        viewer = next((v for v in self.viewers if v.udp == addr), None)
        if kind == P_UDP_HELLO:
            if viewer is None:      # the first game from that address that has not said hello yet
                viewer = next((v for v in self.viewers if v.udp is None and v.ip == addr[0]), None)
                if viewer is None:
                    return
                viewer.udp = addr
                viewer.last_pong = time.monotonic()
            self.udp.sendto(bytes([P_UDP_HELLO]), addr)
            return
        if viewer is None or self.journal is None:
            return
        if kind == P_POSITION:
            if not viewer.loaded:
                viewer.loaded = True
                log.info('%s has loaded', viewer.name)
                if not self.live and (not self.playing or self.ended):
                    self.start_playback()
                self.first_update(viewer)
                self.ping(viewer)
        elif kind == P_PONG and len(data) >= 9:
            sent, theirs = struct.unpack_from('<II', data, 1)
            now = self.now_ms()
            viewer.ping = min(65535, (now - sent) & 0xFFFFFFFF)
            first = viewer.offset is None
            viewer.offset = now - (viewer.ping // 2 + theirs)
            viewer.last_pong = time.monotonic()
            if first:               # only now can times be given on the viewer's clock
                viewer.send_udp(self.race_start_packet(viewer))
        elif kind == P_SESSION_REQ and viewer.offset is not None:
            # Answered only when the game has the wrong session type: see the notes at the top of this file.
            if len(data) < 2 or data[1] != self.session_type:
                viewer.send(self.session_packet(viewer))

    def ping(self, viewer):
        viewer.last_ping = time.monotonic()
        viewer.send_udp(struct.pack('<BIH', P_PING, self.now_ms() & 0xFFFFFFFF, viewer.ping))

    # ---- the pump ---------------------------------------------------------------------------------
    def tick(self):
        mono = time.monotonic()
        for v in list(self.viewers):
            if v.loaded:
                if mono - v.last_ping >= 1.0:
                    self.ping(v)
                if mono - v.last_pong > PONG_TIMEOUT_S:
                    v.close('no answer to pings for %.0f s' % PONG_TIMEOUT_S)
            elif mono - v.joined > LOAD_TIMEOUT_S:
                v.close('did not load in %.0f min' % (LOAD_TIMEOUT_S / 60))
        if self.live and mono - self.last_scan >= 1.0:
            self.last_scan = mono
            self.scan()
            if self.journal is not None and mono - self.last_info >= 30.0:
                self.last_info = mono
                asyncio.get_running_loop().run_in_executor(None, self.fetch_info)
        j = self.journal
        if j is None or (not self.live and (not self.playing or self.ended)):
            return
        now = self.journal_now()
        if not (self.live and self.direct):
            j.read(until=None if self.live else now + 1.0)
        self.apply_until(now)
        ready = [v for v in self.viewers if v.loaded and v.offset is not None]
        # the start: ten times a second until 5 s after it, then once a second, as the game expects
        early = now < j.start + 5.0
        for v in ready:
            if mono - v.last_start >= (0.1 if early else 1.0):
                v.last_start = mono
                v.send_udp(self.race_start_packet(v))
        samples = j.samples
        while samples and samples[0][0][0] <= now:
            r, measured = samples.popleft()
            slot = r[2]
            if self.sample_sink is not None:
                self.sample_sink(r, measured)
            if not ready or slot >= self.count:
                continue
            (_t, _ts, _car, gear, steer, gas, rpm, wheel_angle, _r, status, px, py, pz, rx, ry, rz, vx, vy, vz,
             _deg) = r
            seq = self.seq[slot] = (self.seq[slot] + 1) & 0xFF
            w = wheel_speed_byte(math.sqrt(vx * vx + vy * vy + vz * vz), gear == 0)
            packet = bytearray(POSITION_OUT.pack(P_POSITION, 0, seq, 0, 0, px, py, pz, rx, ry, rz, vx, vy, vz,
                                                 w, w, w, w, steer, wheel_angle or 127, rpm, gear, status, 0, gas))
            at_ms = self.to_ms(measured)
            for v in ready:         # the car id and the timestamp are the viewer's own
                packet[1] = v.cid(slot)
                struct.pack_into('<I', packet, 3, int(at_ms - v.offset) & 0xFFFFFFFF)
                v.send_udp(bytes(packet))
                v.sent += 1
        if not self.live and not samples and not j.events and now > j.last_t + 1.0:
            self.ended = True
            log.info('the recording has ended')
            for slot in list(self.drivers):
                for v in self.watching():
                    v.send(bytes([P_DISCONNECTED, v.cid(slot)]))
            self.drivers.clear()

    async def pump(self):
        while True:
            await asyncio.sleep(0.004 if self.viewers or self.remote_viewers else 0.25)
            try:
                self.tick()
            except Exception:
                log.exception('tick')
                await asyncio.sleep(1.0)

    # ---- HTTP (what Content Manager asks before joining) -------------------------------------------
    async def on_http(self, reader, writer):
        try:
            head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)
            target = head.split(b' ', 2)[1].decode('latin-1')
            path = target.split('?')[0]
            kind = b'application/json'
            if path.upper() == '/INFO':
                body = json.dumps(self.http_info())
            elif path.upper().startswith('/JSON'):
                body = json.dumps(self.http_entries())
            elif path == VIEWER_SCRIPT_PATH:
                body, kind = VIEWER_SCRIPT, b'text/x-lua'
            else:
                body = None
            if body is None:
                out = b'HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n'
            else:
                data = body.encode('utf8')
                out = (b'HTTP/1.1 200 OK\r\nContent-Type: ' + kind + b'\r\nAccess-Control-Allow-Origin: *\r\n'
                       b'Connection: close\r\nContent-Length: %d\r\n\r\n' % len(data)) + data
            writer.write(out)
            await writer.drain()
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, asyncio.LimitOverrunError, OSError, IndexError):
            pass
        except Exception:
            log.exception('HTTP request')
        finally:
            try:
                writer.close()
            except OSError:
                pass

    def http_info(self):
        a, j = self.args, self.journal
        base = dict(ip='', port=a.port, tport=a.port, cport=a.http_port, country=['na', 'na'], timestamp=0,
                    json=None, l=False, pickup=True, extra=False, pit=False, inverted=0, **{'pass': False})
        if j is None or not self.count or self.server_down:
            return dict(base, name=self.name() + ' (no session right now)', clients=0, maxclients=0, track='',
                        cars=[], timeofday=0, session=0, sessiontypes=[1], durations=[0], timeleft=0, timed=True)
        m = j.meta
        laps, minutes = self.length()
        track = self.track_options() + m['track'] + ('-' + m['layout'] if m.get('layout') else '')
        return dict(base, name=self.name(), clients=len(self.drivers), maxclients=self.count + 1, track=track,
                    cars=sorted({self.slot_car(s)[0] for s in range(self.count)}),
                    timeofday=int(m.get('sun_angle') or 0), session=0, sessiontypes=[self.session_type],
                    durations=[laps or minutes], timeleft=0, timed=not laps)

    def http_entries(self):
        if self.journal is None or not self.count or self.server_down:
            return dict(Cars=[], Features=[])
        own = self.free_slot()
        cars = []
        for car, model, skin, driver, nation in self.entries(own):
            cars.append(dict(Model=model, Skin=skin, DriverName=driver, DriverTeam='', DriverNation=nation,
                             IsConnected=car != own, IsRequestedGUID=car == own, IsEntryList=True))
        return dict(Cars=cars, Features=[])


async def listen(mirror):
    """Opens a mirror's ports; returns its TCP and HTTP servers. mirror.pump() then runs it."""
    args = mirror.args
    loop = asyncio.get_running_loop()
    await loop.create_datagram_endpoint(lambda: UdpSide(mirror), local_addr=(args.bind, args.port))
    try:
        tcp = await asyncio.start_server(mirror.on_tcp, args.bind, args.port)
        try:
            http = await asyncio.start_server(mirror.on_http, args.bind, args.http_port)
        except BaseException:
            tcp.close()
            raise
    except BaseException:
        mirror.udp.close()
        raise
    return tcp, http


async def amain(args):
    mirror = Mirror(args)
    tcp, http = await listen(mirror)
    log.info('game port %d (TCP and UDP), HTTP port %d, on %s; %s', args.port, args.http_port, args.bind,
             'following %s, %.0f s behind' % (args.live, args.delay) if args.live else 'playing ' + args.journal)
    async with tcp, http:
        await mirror.pump()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('journal', nargs='?', help='a finished journal folder to play (session.json, events.jsonl, '
                   'samples.bin)')
    p.add_argument('--live', metavar='FOLDER', help="follow the session being recorded: one recorder's journals "
                   'folder, such as /var/lib/server-replay/journals/RAC1')
    p.add_argument('--delay', type=float, default=5.0, help='live: seconds behind the race (default 5; the '
                   'recorder writes its files up to 3 s late)')
    p.add_argument('--info-url', help="live: the race server's own /INFO address, for the session length")
    p.add_argument('--label', help="the race server's name in messages, such as RAC1")
    p.add_argument('--port', type=int, default=9700, help='game port, TCP and UDP (default 9700)')
    p.add_argument('--http-port', type=int, default=9780, help='HTTP port for Content Manager (default 9780)')
    p.add_argument('--bind', default='0.0.0.0', help='address to listen on (default: all)')
    p.add_argument('--max-viewers', type=int, default=30)
    p.add_argument('--from', dest='start_at', type=float, default=-30.0,
                   help='a finished journal: where playback starts, seconds from the session start (default -30)')
    p.add_argument('--session-as', choices=['practice', 'qualify', 'race'],
                   help='tell the viewer another session type than the recorded one')
    args = p.parse_args()
    if bool(args.live) == bool(args.journal):
        p.error('give either a journal folder or --live <journals folder>')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s', datefmt='%H:%M:%S')
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
