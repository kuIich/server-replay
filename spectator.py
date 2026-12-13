#!/usr/bin/env python3
"""RAC spectator: lets people watch the sessions of an ACSM installation in their own game, without joining
the race servers, and keeps recordings of the sessions you choose. One program for all servers of the
installation; Linux; standard library only.

    sudo python3 spectator.py            (from a folder inside the ACSM folder; or --acsm <ACSM folder>)

For every server of the installation it can run a recorder (recorder.py: the drivers' car updates read
passively off the network, sessions and drivers from ACSM's own race-control feed) and a mirror (mirror.py: a
server the viewers' games join, which plays them what the recorder is writing, a few seconds behind). Nothing
is sent to the race servers and nothing in ACSM has to be set.

Per server, on the settings page (http://<host>:<base+99>/admin) or in data/settings.json:
  spectate   run the mirror, so people can watch
  record     keep the recordings of the chosen session types (practice, qualifying, race) when they end, and
             hand each to the `on_recorded` command if one is set. Other recordings are working files: they
             go a few hours after their session.
A server with neither switched on is left alone entirely.

The ACSM folder is the one with `servers/SERVER_00/...` (multiserver) or with `assetto/` and `config.yml`
(single server); it is looked for upwards from this file. Server n (from 1) gets game port <base>+n-1 (TCP
and UDP) and HTTP port <base>+80+n-1; the status page with the join links is on <base>+99. The base is 9700.

Needs to read network packets, so it must run as root (or with CAP_NET_RAW), in the network namespace the
race servers are in (that is where ACSM's feed answers on 127.0.0.1).

Fixed settings: spectator.ini next to this file (see spectator.ini.example), all optional; command line
options win. Working files: data/ next to this file.
"""
import argparse
import asyncio
import base64
import collections
import configparser
import glob
import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
import shutil
import signal
import sys
import time
import types
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import journal as journal_mod  # noqa: E402
import mirror as mirror_mod  # noqa: E402
import recorder as recorder_mod  # noqa: E402
import relay  # noqa: E402

log = logging.getLogger('spectator')
VERSION = 'dev'
try:
    with open(os.path.join(HERE, 'VERSION'), encoding='utf8') as _f:
        VERSION = _f.read().strip() or VERSION
except OSError:
    pass

SESSIONS = ('PRACTICE', 'QUALIFY', 'RACE')
SESSION_WORDS = {'PRACTICE': 'Practice', 'QUALIFY': 'Qualifying', 'RACE': 'Race'}
RECORDED_MARK = 'recorded'          # a file in a journal folder: this recording is kept
WORKING_MARK = 'not-recorded'       # a file in a journal folder: it was only for the mirror
DEFAULTS = dict(spectate=True, record=False, sessions=list(SESSIONS))


def server_dirs(root):
    """The server folders of an ACSM folder: each has config.yml and assetto/cfg/server_cfg.ini."""
    def is_server(d):
        return os.path.isfile(os.path.join(d, 'config.yml')) and \
            os.path.isfile(os.path.join(d, 'assetto', 'cfg', 'server_cfg.ini'))
    many = sorted(d for d in glob.glob(os.path.join(root, 'servers', 'SERVER_*')) if is_server(d))
    return many or ([root] if is_server(root) else [])


def find_acsm(start):
    """The nearest folder at or above `start` that holds ACSM servers, or None."""
    d = os.path.abspath(start)
    while True:
        if server_dirs(d):
            return d
        up = os.path.dirname(d)
        if up == d:
            return None
        d = up


def server_cfg(server_dir):
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.read(os.path.join(server_dir, 'assetto', 'cfg', 'server_cfg.ini'), encoding='utf8')
    return cp['SERVER'] if cp.has_section('SERVER') else {}


def server_key(server_dir, root):
    """The name a server has in spectator.ini and settings.json: its folder (SERVER_00), or `server` for a
    single-server installation."""
    return 'server' if os.path.abspath(server_dir) == os.path.abspath(root) else os.path.basename(server_dir)


def pretty(ident):
    """A content folder name as words: ks_laguna_seca -> Laguna Seca."""
    words = re.sub(r'[_\-]+', ' ', re.sub(r'^ks_', '', ident or '')).split()
    return ' '.join(w if w != w.lower() or w[:1].isdigit() else w.capitalize() for w in words)


def split_name(name):
    """(group, title) of a server name for the servers page. ACSM names are often
    "[RAC1] Race - https://club.example - Pacers at Tremblant": the part in brackets and links are dropped, the
    first part is the group, the rest the title. A plain name is all title."""
    parts = [p.strip() for p in re.sub(r'\s*-?\s*https?://\S+\s*-?\s*', ' - ', name or '').split(' - ')]
    parts = [p for p in parts if p]
    if not parts:
        return '', name or ''
    first = re.sub(r'^\[[^\]]*\]\s*', '', parts[0])
    if len(parts) == 1:
        return '', first or parts[0]
    return first, ' - '.join(parts[1:])


def content_dir(server_dir, opts):
    """The folder with the cars a server was given (cars/<car>/skins/<skin>/preview.jpg), or None. ACSM in
    Docker links a server's content to a path inside the container; then the usual places outside are tried."""
    acsm = opts.acsm or server_dir
    for d in (getattr(opts, 'content', None), os.path.join(server_dir, 'assetto', 'content'),
              os.path.join(acsm, 'assetto', 'content'), os.path.join(os.path.dirname(acsm), 'assetto', 'content')):
        if d and os.path.isdir(os.path.join(d, 'cars')):
            return os.path.realpath(d)
    return None


def acsm_logo(server_dir):
    """The logo ACSM's own pages of this server show: the picture its custom CSS gives the navigation bar's
    brand (Server Options, Custom CSS: `.navbar-brand { background-image: url(https://...) }`), or None."""
    try:
        with open(os.path.join(server_dir, 'store.json', 'server_options.json'), encoding='utf8') as f:
            css = json.load(f).get('CustomCSS') or ''
    except (OSError, ValueError, AttributeError):
        return None
    m = re.search(r'\.navbar-brand\s*\{[^}]*?background(?:-image)?\s*:[^;}]*?url\(\s*["\']?(https?://[^"\')\s]+)',
                  css)
    return m.group(1) if m else None


def default_iface():
    """The interface of the default route (the one the drivers' packets arrive on)."""
    try:
        with open('/proc/net/route') as f:
            for line in f.readlines()[1:]:
                w = line.split()
                if len(w) > 2 and w[1] == '00000000':
                    return w[0]
    except OSError:
        pass
    return 'eth0'


def clean_settings(raw):
    """One server's settings from whatever was stored or posted."""
    raw = raw if isinstance(raw, dict) else {}
    sessions = [s for s in SESSIONS if s in (raw.get('sessions') if isinstance(raw.get('sessions'), list)
                                             else DEFAULTS['sessions'])]
    return dict(spectate=bool(raw.get('spectate', DEFAULTS['spectate'])),
                record=bool(raw.get('record', DEFAULTS['record'])), sessions=sessions)


MAX_DELAY_S = 300.0


def clean_delay(value, fallback=0.0):
    """Seconds viewers are held behind the race: 0 to MAX_DELAY_S."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return fallback
    return min(MAX_DELAY_S, max(0.0, v)) if v == v else fallback


class DirectJournal(journal_mod.JournalWriter):
    """A journal that also hands every event and sample to the server's mirror the moment it is written, so
    that viewers do not wait for the files."""

    def __init__(self, owner, *args, **kw):     # not `server`: the recorder passes a field of that name on
        super().__init__(*args, **kw)
        self.owner = owner

    def event(self, t, type, car, **fields):
        super().event(t, type, car, **fields)
        m = self.owner.mirror
        if m is not None:
            m.push_event(self.folder, dict(t=t, type=type, car=car, **fields))

    def sample(self, t, car, pos, rot, vel, rpm, gear, steer=127, gas=0, status=0, client_ts=0, wheel_angle=0,
               steer_deg=0.0):
        super().sample(t, car, pos, rot, vel, rpm, gear, steer=steer, gas=gas, status=status, client_ts=client_ts,
                       wheel_angle=wheel_angle, steer_deg=steer_deg)
        m = self.owner.mirror
        if m is not None:           # the same values, in the order of journal.RECORD
            m.push_sample(self.folder, (t, client_ts & 0xFFFFFFFF, car, gear & 0xFF, int(steer) & 0xFF,
                                        int(gas) & 0xFF, min(max(int(rpm), 0), 65535), wheel_angle & 0xFF, 0,
                                        status & 0xFFFFFFFF) + tuple(pos) + tuple(rot) + tuple(vel) + (steer_deg,))


class Recorder(recorder_mod.Recorder):
    """The recorder, with the choice of what is kept made here."""
    server = None

    def __init__(self, args):
        super().__init__(args)
        self.detail_redirected = collections.Counter()
        self.redirects_since_stats = collections.Counter()
        self.warned_session = {}

    def journal_class(self, *args, **kw):
        return DirectJournal(self.server, *args, **kw)

    def detail_recorders(self):
        yield self
        for other in self.server.siblings():
            if other.recorder is not None and other.recorder is not self:
                yield other.recorder

    def match_detail(self, ip, header):
        """An upload addressed to this server, or, when its driver is not here, to the server of this
        installation where that driver is. The address is set per event in ACSM (the event's CSP extra
        options, UPLOAD_URL), and an event made from another server's copy keeps that server's address: on
        6 Dec 2026 a whole race on RAC1 uploaded to RAC6 and all of it was refused."""
        for rec in self.detail_recorders():
            how = recorder_mod.Recorder.match_detail(rec, ip, header)
            if how is not None:
                self.detail_target = rec
                return how
        self.detail_target = self
        return None

    def store_detail(self, ip, header, how, body):
        target = getattr(self, 'detail_target', self)
        if target is self:
            return super().store_detail(ip, header, how, body)
        status = recorder_mod.Recorder.store_detail(target, ip, header, how, body)
        if target.journal is not None and status == 204:
            label = target.server.label
            session = (target.journal.folder, target.opened)
            if self.warned_session.get(label) != session:
                log.warning('%s: rerouted detail for car %s to %s. Check the event UPLOAD_URL.',
                            self.server.label, header.get('car'), label)
                self.warned_session[label] = session
            self.detail_redirected[label] += 1
            self.redirects_since_stats[label] += 1
        return status

    def log_detail_stats(self):
        super().log_detail_stats()
        if self.redirects_since_stats:
            log.info('%s: detail uploads rerouted in 5 min by destination: %s',
                     self.server.label, dict(self.redirects_since_stats))
            self.redirects_since_stats.clear()

    def session_recorded(self, j):
        s = self.server.settings
        kind = str(j.meta.get('session', '')).upper()
        if s['record'] and kind in s['sessions']:
            try:
                with open(os.path.join(j.folder, RECORDED_MARK), 'w') as f:
                    f.write('kept: recording of %s sessions is on for this server\n' % kind.lower())
            except OSError as e:
                log.warning('%s: cannot mark %s as kept: %s', self.server.label, j.folder, e)
            log.info('%s: recording kept: %s', self.server.label, os.path.basename(j.folder))
            super().session_recorded(j)
        else:
            try:
                with open(os.path.join(j.folder, WORKING_MARK), 'w') as f:
                    f.write('not kept: a working file of the mirror, removed a few hours after the session\n')
            except OSError:
                pass


class Server:
    """One race server of the installation: its settings, its recorder and its mirror."""

    def __init__(self, n, server_dir, opts, settings):
        self.n, self.dir, self.opts = n, server_dir, opts
        self.key = server_key(server_dir, opts.acsm)
        own = opts.ini[self.key] if opts.ini.has_section(self.key) else {}
        self.label = own.get('label') or 'server%d' % (n + 1)
        self.detail_port = int(own.get('detail_port') or 0)
        cfg = server_cfg(server_dir)
        self.name = cfg.get('NAME', self.label)
        self.http_port = int(cfg.get('HTTP_PORT', 0) or 0)
        self.port = opts.port_base + n
        self.mirror_http = opts.port_base + 80 + n
        self.journals = os.path.join(opts.journals, self.label)
        self.settings = clean_settings(settings)
        self.recorder = self.mirror = None
        self.rec_tasks, self.rec_servers = [], []
        self.mir_tasks, self.mir_servers = [], []
        self.error = None
        self.logo = own.get('logo') or None
        self.content = content_dir(server_dir, opts)
        self.info = None            # the race server's /INFO, asked every few seconds; None: it does not answer
        self.event_stamp = self.event_now = None
        self.siblings = lambda: ()  # the other servers of the installation (set by Spectator.start)

    # ---- what the servers page shows ----------------------------------------------------------------
    def car_image(self, model, skin):
        """The address on the status port of a picture of this car: the skin of the entry list, or the first
        skin that has a preview. None when the server was given no pictures of it."""
        if not self.content or not model or '/' in model or '\\' in model:
            return None
        skins = os.path.join(self.content, 'cars', model, 'skins')
        try:
            names = sorted(os.listdir(skins))
        except OSError:
            return None
        for name in ([skin] if skin in names else []) + names:
            if os.path.isfile(os.path.join(skins, name, 'preview.jpg')):
                return '/servers/car/%s/%s.jpg' % (urllib.parse.quote(model, safe=''), urllib.parse.quote(name, safe=''))
        return None

    def event(self):
        """What ACSM last set this server up for, from its files (read again when they change)."""
        cfg_dir = os.path.join(self.dir, 'assetto', 'cfg')
        files = [os.path.join(cfg_dir, 'server_cfg.ini'), os.path.join(cfg_dir, 'entry_list.ini'),
                 os.path.join(self.dir, 'store.json', 'server_options.json')]
        stamp = []
        for f in files:
            try:
                stamp.append(os.stat(f).st_mtime_ns)
            except OSError:
                stamp.append(0)
        if stamp == self.event_stamp:
            return self.event_now
        cfg = server_cfg(self.dir)
        name = cfg.get('NAME') or self.name
        group, title = split_name(name)
        entries = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            entries.read(files[1], encoding='utf8')
        except (configparser.Error, UnicodeDecodeError):
            pass
        skins = {}                  # car -> the skin of its first entry; cars in the order of the entry list
        for sec in entries.sections():
            model = entries[sec].get('MODEL')
            if model:
                skins.setdefault(model, entries[sec].get('SKIN') or '')
        models = list(skins) + [c for c in (cfg.get('CARS') or '').split(';') if c and c not in skins]
        cars = [dict(model=m, name=pretty(m), image=self.car_image(m, skins.get(m))) for m in models]
        try:
            slots = int(cfg.get('MAX_CLIENTS') or 0)
        except ValueError:
            slots = 0
        ev = dict(name=name, group=group, title=title, logo=self.logo or acsm_logo(self.dir),
                  track=pretty((cfg.get('TRACK') or '').rsplit('/', 1)[-1]), layout=pretty(cfg.get('CONFIG_TRACK')),
                  cars=cars, slots=slots, locked=bool(cfg.get('PASSWORD')))
        ev['sig'] = hashlib.sha256(json.dumps(ev, sort_keys=True).encode()).hexdigest()[:12]
        self.event_stamp, self.event_now = stamp, ev
        return ev

    def ask_info(self):
        """The race server's /INFO (runs in a thread)."""
        if not self.http_port:
            self.info = None
            return
        try:
            with urllib.request.urlopen('http://127.0.0.1:%d/INFO' % self.http_port, timeout=3) as r:
                info = json.loads(r.read().decode('utf8', 'replace'))
            self.info = info if isinstance(info, dict) else None
        except (OSError, ValueError):
            self.info = None

    # ---- recorder ---------------------------------------------------------------------------------
    async def start_recorder(self):
        if self.recorder is not None:
            return
        os.makedirs(self.journals, exist_ok=True)
        rec = Recorder(types.SimpleNamespace(
            server_dir=self.dir, label=self.label, journals=self.opts.journals, dump=False,
            detail_port=self.detail_port or None, capture=self.opts.interface, publish=self.opts.on_recorded))
        rec.server = self
        rec.start_capture(asyncio.get_running_loop())          # PermissionError: not root
        self.recorder = rec
        if self.detail_port:
            try:
                self.rec_servers.append(await asyncio.start_server(rec.detail_client, '127.0.0.1', self.detail_port,
                                                                   limit=8192))
            except OSError as e:
                log.warning('%s: detail port %d not opened: %s', self.label, self.detail_port, e)
        self.rec_tasks = [asyncio.ensure_future(rec.run()), asyncio.ensure_future(rec.housekeeping())]
        log.info('%s: recorder on (%s)', self.label, self.name)

    async def stop_recorder(self):
        rec, self.recorder = self.recorder, None
        if rec is None:
            return
        for t in self.rec_tasks:
            t.cancel()
        await asyncio.gather(*self.rec_tasks, return_exceptions=True)
        for srv in self.rec_servers:
            srv.close()
        self.rec_tasks, self.rec_servers = [], []
        if rec.capture is not None:
            try:
                asyncio.get_running_loop().remove_reader(rec.capture.fileno())
                rec.capture.close()
            except (OSError, ValueError):
                pass
        try:
            rec.close_session(finished=False)       # switched on again in the same session: it goes on
        except Exception:
            log.exception('%s: closing the recording', self.label)
        log.info('%s: recorder off', self.label)

    def flush(self):
        """Writes what the recorder still holds to the journal's files (the mirror asks before it reads them)."""
        j = self.recorder.journal if self.recorder is not None else None
        if j is not None:
            try:
                j.flush()
            except (OSError, ValueError):
                pass

    # ---- mirror -----------------------------------------------------------------------------------
    async def start_mirror(self):
        if self.mirror is not None:
            return
        os.makedirs(self.journals, exist_ok=True)
        o = self.opts
        args = types.SimpleNamespace(
            live=self.journals, journal=None, delay=o.delay, label=self.name[:40],
            info_url='http://127.0.0.1:%d/INFO' % self.http_port if self.http_port else None,
            port=self.port, http_port=self.mirror_http, bind=o.bind, max_viewers=o.max_viewers,
            start_at=0.0, session_as=None, direct=True, flush=self.flush)
        if getattr(o, 'relay', None):
            m = relay.Publisher(args, o.relay, self.n)
            self.mir_tasks = [asyncio.create_task(m.connect())]
            log.info('%s: publishing to %s', self.label, o.relay.host)
        else:
            m = mirror_mod.Mirror(args)
            self.mir_servers = list(await mirror_mod.listen(m))
            log.info('%s: mirror on, game port %d, HTTP port %d', self.label, self.port, self.mirror_http)
        self.mirror = m
        self.mir_tasks.append(asyncio.create_task(m.pump()))

    async def stop_mirror(self):
        m, self.mirror = self.mirror, None
        if m is None:
            return
        for t in self.mir_tasks:
            t.cancel()
        await asyncio.gather(*self.mir_tasks, return_exceptions=True)
        for v in list(m.viewers):
            v.close('the mirror was switched off')
        for srv in self.mir_servers:
            srv.close()
        if m.udp is not None:
            m.udp.close()
        if m.journal is not None:
            m.journal.close()
        self.mir_tasks, self.mir_servers = [], []
        log.info('%s: mirror off', self.label)

    async def apply(self):
        """Brings recorder and mirror in line with the settings."""
        s = self.settings
        self.error = None
        try:
            if s['spectate'] or s['record']:
                await self.start_recorder()
            else:
                await self.stop_recorder()
        except PermissionError:
            raise
        except (OSError, ValueError, KeyError) as e:
            self.error = 'cannot read its car updates: %s' % e
            log.error('%s (%s): %s', self.label, self.name, self.error)
        try:
            if s['spectate'] and self.error is None:
                await self.start_mirror()
            else:
                await self.stop_mirror()
        except OSError as e:
            self.error = 'port %d or %d is taken (%s)' % (self.port, self.mirror_http, e)
            log.error('%s (%s): %s; change port_base in spectator.ini', self.label, self.name, self.error)


class Spectator:
    def __init__(self, opts):
        self.opts = opts
        self.servers = []
        self.tasks = []
        self.settings_path = os.path.join(opts.data, 'settings.json')
        self.password = opts.admin_password or self.make_password()
        self.token = hashlib.sha256(('form:' + self.password + secrets.token_hex(8)).encode()).hexdigest()[:32]
        self.applying = None        # a lock, made in start() (inside the running loop)

    def make_password(self):
        path = os.path.join(self.opts.data, 'admin_password.txt')
        try:
            with open(path, encoding='utf8') as f:
                word = f.read().strip()
            if word:
                return word
        except OSError:
            pass
        word = secrets.token_urlsafe(9)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(word + '\n')
        return word

    def load_settings(self):
        """The servers' stored settings; a delay stored by the settings page replaces the one of spectator.ini."""
        try:
            with open(self.settings_path, encoding='utf8') as f:
                d = json.load(f)
        except (OSError, ValueError):
            return {}
        if not isinstance(d, dict):
            return {}
        if 'delay' in d:
            self.opts.delay = clean_delay(d['delay'], self.opts.delay)
        if 'servers_page' in d:
            self.opts.servers_page = bool(d['servers_page'])
        return d.get('servers', {}) if isinstance(d.get('servers'), dict) else {}

    def save_settings(self):
        tmp = self.settings_path + '.tmp'
        with open(tmp, 'w', encoding='utf8') as f:
            json.dump(dict(delay=self.opts.delay, servers_page=self.opts.servers_page, servers={s.key: s.settings for s in self.servers}), f, indent=1)
        os.replace(tmp, self.settings_path)

    async def start(self):
        o = self.opts
        self.applying = asyncio.Lock()
        stored = self.load_settings()
        for n, d in enumerate(server_dirs(o.acsm)):
            key = server_key(d, o.acsm)
            self.servers.append(Server(n, d, o, stored.get(key)))
        for s in self.servers:
            s.siblings = lambda s=s: [x for x in self.servers if x is not s]
        try:
            for s in self.servers:
                await s.apply()
        except PermissionError:
            raise SystemExit('Reading network packets was refused: run this as root (sudo), or give Python the '
                             'CAP_NET_RAW capability. In Docker the container needs cap_add: NET_RAW.')
        self.tasks += [asyncio.ensure_future(self.flusher()), asyncio.ensure_future(self.keeper()),
                       asyncio.ensure_future(self.watcher())]
        port = o.port_base + 99
        try:
            await asyncio.start_server(self.on_http, o.bind, port)
            log.info('status page with the join links: http://<this host>:%d/', port)
            log.info('settings page: http://<this host>:%d/admin  (any user name; password %s)', port,
                     'from spectator.ini' if o.admin_password else 'in ' + os.path.join(o.data, 'admin_password.txt'))
        except OSError as e:
            log.warning('no status and settings page: port %d is taken (%s)', port, e)

    async def flusher(self):
        """The recorder writes its files every 3 s by itself; viewers should not be that far behind."""
        while True:
            await asyncio.sleep(0.5)
            for s in self.servers:
                j = s.recorder.journal if s.recorder is not None else None
                if j is not None:
                    try:
                        j.flush()
                    except (OSError, ValueError):
                        pass

    async def watcher(self):
        """Asks every race server whether it runs and how many drivers it has, for the servers page."""
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.gather(*(loop.run_in_executor(None, s.ask_info) for s in self.servers),
                                 return_exceptions=True)
            await asyncio.sleep(10)

    async def keeper(self):
        """Tidies the recordings folder. A recording that was not kept (no `recorded` file) goes keep_hours
        after its session ended, or after a day when it has no end (the program was stopped during the
        session). A kept one goes after keep_days (0: never; whatever uses the recordings tidies them)."""
        while True:
            now = time.time()
            for s in self.servers:
                names = sorted(os.listdir(s.journals)) if os.path.isdir(s.journals) else []
                for name in names[:-1]:         # never the newest
                    folder = os.path.join(s.journals, name)
                    if not os.path.isfile(os.path.join(folder, 'session.json')):
                        continue
                    meta = mirror_mod.read_meta(folder) or {}
                    try:
                        age = now - max(os.stat(os.path.join(folder, f)).st_mtime for f in os.listdir(folder))
                    except (OSError, ValueError):
                        continue
                    if os.path.isfile(os.path.join(folder, RECORDED_MARK)):
                        limit = self.opts.keep_days * 86400.0 or None
                    elif os.path.isfile(os.path.join(folder, WORKING_MARK)):
                        limit = self.opts.keep_hours * 3600.0
                    elif self.opts.foreign_journals:
                        limit = None            # a folder shared with another tool: what we did not mark stays
                    else:                       # ours, without an end or from before the marks
                        limit = self.opts.keep_hours * 3600.0 if 'finished_unix' in meta else 86400.0
                    if limit is not None and age > limit:
                        shutil.rmtree(folder, ignore_errors=True)
                        log.info('%s: removed the old recording %s', s.label, name)
            await asyncio.sleep(600)

    async def stop(self):
        for t in self.tasks:
            t.cancel()
        for s in self.servers:
            await s.stop_mirror()
            await s.stop_recorder()

    # ---- web: status and settings -------------------------------------------------------------------
    async def on_http(self, reader, writer):
        try:
            head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)
            lines = head.decode('latin-1').split('\r\n')
            words = lines[0].split(' ')
            method, path = words[0], (words + ['/'])[1].split('?')[0]
            hdr = {}
            for line in lines[1:]:
                k, _, v = line.partition(':')
                hdr[k.strip().lower()] = v.strip()
            body = b''
            if method == 'POST':
                n = int(hdr.get('content-length') or 0)
                if not 0 <= n <= 16384:
                    raise ValueError('body too large')
                body = await asyncio.wait_for(reader.readexactly(n), 5)
            host = self.opts.public_host or hdr.get('host', '').rsplit(':', 1)[0] or 'this-host'
            host = ''.join(c for c in host if c.isalnum() or c in '.-[]:')
            status, kind, out, extra = await self.respond(method, path, hdr, body, host)
            if 'Cache-Control:' not in extra:
                extra += 'Cache-Control: no-store\r\n'
            writer.write(('HTTP/1.1 %s\r\nContent-Type: %s\r\nConnection: close\r\n'
                          'Content-Length: %d\r\n%s\r\n' % (status, kind, len(out), extra)).encode() + out)
            await writer.drain()
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, asyncio.LimitOverrunError, OSError, IndexError,
                ValueError):
            pass
        except Exception:
            log.exception('web request')
        finally:
            try:
                writer.close()
            except OSError:
                pass

    def allowed(self, hdr):
        auth = hdr.get('authorization', '')
        if not auth.lower().startswith('basic '):
            return False
        try:
            word = base64.b64decode(auth[6:]).decode('utf8', 'replace').split(':', 1)[1]
        except (ValueError, IndexError):
            return False
        return hmac.compare_digest(word.encode(), self.password.encode())

    async def respond(self, method, path, hdr, body, host):
        """(status line, content type, body bytes, extra header lines)."""
        text = 'text/html; charset=utf-8'
        if path == '/status.json' and method == 'GET':
            return '200 OK', 'application/json', json.dumps(self.status(host)).encode(), ''
        if path == '/' and method == 'GET':
            return '200 OK', text, self.page(host).encode('utf8'), ''
        if (path == '/servers' or path.startswith('/servers/')) and not self.opts.servers_page:
            return '404 Not Found', text, b'The servers page is switched off.', ''
        if path in ('/servers', '/servers/') and method == 'GET':
            return '200 OK', text, self.servers_page(host).encode('utf8'), ''
        if path == '/servers/status.json' and method == 'GET':
            return '200 OK', 'application/json', json.dumps(self.status(host)).encode(), ''
        if path.startswith('/servers/car/') and method == 'GET':
            picture = self.car_file(path[13:])
            if picture is not None:
                return '200 OK', 'image/jpeg', picture, 'Cache-Control: public, max-age=86400\r\n'
        if path == '/admin':
            if not self.allowed(hdr):
                await asyncio.sleep(1.0)        # slows down guessing
                return ('401 Unauthorized', text, b'The settings need the password.',
                        'WWW-Authenticate: Basic realm="RAC spectator settings", charset="UTF-8"\r\n')
            if method == 'POST':
                form = urllib.parse.parse_qs(body.decode('utf8', 'replace'))
                if form.get('token', [''])[0] != self.token:
                    return '403 Forbidden', text, b'This form is out of date. Open the settings page again.', ''
                await self.change(form)
                return '303 See Other', text, b'', 'Location: /admin?saved\r\n'
            if method == 'GET':
                return '200 OK', text, self.admin_page(host).encode('utf8'), ''
        return '404 Not Found', text, b'', ''

    async def change(self, form):
        async with self.applying:
            delay = clean_delay(form.get('delay', [''])[0], self.opts.delay)
            if delay != self.opts.delay:
                log.info('delay for viewers changed: %g s', delay)
                self.opts.delay = delay
                for s in self.servers:
                    if s.mirror is not None:
                        s.mirror.args.delay = delay     # at once: the picture holds or jumps by the difference
            page_on = bool(form.get('servers_page'))
            if page_on != self.opts.servers_page:
                log.info('servers page switched %s', 'on' if page_on else 'off')
                self.opts.servers_page = page_on
            for s in self.servers:
                new = clean_settings(dict(
                    spectate=bool(form.get('spectate_' + s.key)), record=bool(form.get('record_' + s.key)),
                    sessions=[k for k in SESSIONS if form.get('session_%s_%s' % (s.key, k))]))
                if new != s.settings:
                    log.info('%s: settings changed: %s', s.label, json.dumps(new))
                    s.settings = new
            self.save_settings()
            for s in self.servers:
                try:
                    await s.apply()
                except PermissionError as e:
                    s.error = 'reading network packets was refused: %s' % e

    def status(self, host):
        out = []
        target = getattr(self.opts, 'relay', None)
        watch_host = target.public if target else host
        for s in self.servers:
            m = s.mirror
            j = m.journal if m is not None else None
            error = s.error
            if isinstance(m, relay.Publisher) and m.acknowledged != m.generation:
                error = 'waiting for spectator relay'
            live = bool(j is not None and m.count and not m.server_down and error is None)
            meta = j.meta if j is not None else {}
            out.append(dict(
                key=s.key, label=s.label, name=s.name, game_port=s.port, http_port=s.mirror_http, error=error,
                spectate=s.settings['spectate'], record=s.settings['record'], sessions=s.settings['sessions'],
                live=live, track=meta.get('track') if live else None, layout=meta.get('layout') if live else None,
                session=meta.get('session') if live else None, drivers=len(m.drivers) if live else 0,
                viewers=m.remote_viewers if isinstance(m, relay.Publisher) else (len(m.viewers) if m else 0),
                join='acmanager://race/online/join?ip=%s&httpPort=%d' % (watch_host, s.mirror_http)))
            out[-1].update(event=s.event(), card=self.card(s, out[-1], host))
        return dict(version=VERSION, delay_s=self.opts.delay, servers=out)

    def car_file(self, rest):
        """The picture behind /servers/car/<car>/<skin>.jpg, or None."""
        parts = [urllib.parse.unquote(p) for p in rest.split('/')]
        if len(parts) != 2 or not parts[1].endswith('.jpg'):
            return None
        model, skin = parts[0], parts[1][:-4]
        if any(not p or p.startswith('.') or '/' in p or '\\' in p or '\0' in p for p in (model, skin)):
            return None
        for content in sorted({s.content for s in self.servers if s.content}):
            f = os.path.join(content, 'cars', model, 'skins', skin, 'preview.jpg')
            try:
                if os.path.isfile(f) and os.path.getsize(f) <= 8 << 20:
                    with open(f, 'rb') as fh:
                        return fh.read()
            except OSError:
                pass
        return None

    def card(self, s, st, host):
        """The changing parts of a server's card on the servers page: the page shows them, and its script
        puts them in again from /status.json every few seconds."""
        info, ev = s.info, s.event()
        online = info is not None
        kind = None
        if online:
            try:
                kind = {1: 'PRACTICE', 2: 'QUALIFY', 3: 'RACE'}.get(info['sessiontypes'][info['session']])
            except (KeyError, IndexError, TypeError):
                pass
        clients = int(info.get('clients') or 0) if online else 0
        slots = int(info.get('maxclients') or 0) if online else ev['slots']
        watch = st['join'] if st['spectate'] and st['live'] else None
        if not online:
            note = 'This server is not running right now.'
        elif watch:
            note = ''
        elif not st['spectate']:
            note = 'Spectating is switched off for this server.'
        elif st['error']:
            note = 'Spectating is not available right now.'
        else:
            note = 'Spectating opens when the session is under way.'
        return dict(
            sig=ev['sig'], online=online,
            chip=SESSION_WORDS.get(kind, 'Online') if online else 'Offline',
            state='off' if not online else 'race' if kind == 'RACE' else 'on',
            drivers='%d / %d' % (clients, slots) if slots else str(clients),
            viewers=st['viewers'], note=note, watch=watch,
            join='acmanager://race/online/join?ip=%s&httpPort=%d' % (host, s.http_port)
            if online and s.http_port else None)

    STYLE = ('<style>body{font:16px/1.5 system-ui,sans-serif;margin:2rem auto;max-width:64rem;padding:0 1rem;'
             'color:#222;background:#fff}td,th{padding:.45rem .8rem;text-align:left;border-bottom:1px solid #ddd;'
             'vertical-align:top}table{border-collapse:collapse;width:100%}.scroll{overflow-x:auto}small,.dim{color:#666}'
             'label{white-space:nowrap;margin-right:.8rem}button{font:inherit;padding:.4rem 1.2rem;margin-top:1rem}'
             '.ok{background:#e6f4e6;padding:.4rem .8rem}.bad{color:#b00020}'
             '@media(prefers-color-scheme:dark){body{color:#ddd;background:#181818}td,th{border-color:#444}'
             'a{color:#8cf}small,.dim{color:#999}.ok{background:#1f3a1f}.bad{color:#ff8a8a}}</style>')

    def head(self, title):
        return ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width='
                'device-width,initial-scale=1"><title>%s</title>%s<h1>%s</h1>' % (title, self.STYLE, title))

    def now_text(self, s):
        if s['error']:
            return '<span class="bad">not available: %s</span>' % html.escape(s['error'])
        if s['live']:
            return '%s on %s %s, %d driver%s' % (html.escape(SESSION_WORDS.get(s['session'], str(s['session']))),
                                                 html.escape(str(s['track'])), html.escape(s['layout'] or ''),
                                                 s['drivers'], '' if s['drivers'] == 1 else 's')
        return 'no session right now'

    PAGE_STYLE = """<style>
:root{--bg:#0b0e13;--card:#141a22;--line:#242d39;--text:#eef2f6;--dim:#93a0b0;--teal:#00b4c5;--mint:#aed9cc;
--green:#7fd18b;--blue:#009fe3;--red:#ff5a4d}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
background-image:radial-gradient(60rem 30rem at 85% -10rem,#11303a 0,transparent 70%)}
.wrap{max-width:82rem;margin:0 auto;padding:2.5rem 1rem 3rem}
header{display:flex;flex-wrap:wrap;gap:1rem 2.5rem;align-items:flex-end;margin-bottom:2rem}
.flag{width:3.2rem;height:2.6rem;transform:skewX(-12deg);flex:none;margin:0 .2rem .35rem .4rem;
background:conic-gradient(var(--blue) 25%,transparent 0 50%,var(--blue) 0 75%,transparent 0) 0 0/1.3rem 1.3rem}
h1{font-size:clamp(1.9rem,4.5vw,3rem);line-height:1;margin:0;font-style:italic;font-weight:800;
text-transform:uppercase;letter-spacing:-.01em;text-wrap:balance}
.brand{display:flex;align-items:flex-end;gap:.6rem}
.how{margin:0;color:var(--dim);max-width:44rem;font-size:.95rem;flex:1 1 22rem}
.how b{color:var(--text);font-weight:600}
.grid{display:grid;gap:1.25rem;grid-template-columns:repeat(auto-fill,minmax(min(100%,23rem),1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;overflow:hidden;display:flex;
flex-direction:column;transition:border-color .2s,transform .2s}
.card:hover{border-color:#3a4a5c;transform:translateY(-2px)}
.shot{position:relative;aspect-ratio:16/8.5;overflow:hidden;
background:linear-gradient(135deg,#1b2430,#10151c)}
.cars{position:absolute;inset:0 -9%;display:flex;gap:3px}
.car{flex:1 1 0;min-width:0;overflow:hidden;transform:skewX(-12deg);transition:flex-grow .35s ease}
.car img{width:100%;height:100%;object-fit:cover;display:block;transform:skewX(12deg) scale(1.2)}
.cars:hover .car:hover{flex-grow:2.2}
.cars.n1{inset:0}.cars.n1 .car{transform:none}.cars.n1 img{transform:none}
.shade{position:absolute;inset:0;pointer-events:none;
background:linear-gradient(180deg,rgba(8,11,15,.94) 0,rgba(8,11,15,.7) 20%,rgba(8,11,15,0) 48%,rgba(8,11,15,0) 66%,
rgba(20,26,34,.95) 100%)}
.logo{position:absolute;left:.9rem;top:.8rem;height:2rem;max-width:62%;object-fit:contain;object-position:left;
filter:drop-shadow(0 1px 6px rgba(0,0,0,.6))}
span.logo{height:auto;font-style:italic;font-weight:800;font-size:1.4rem;letter-spacing:.02em}
.chip{position:absolute;right:.8rem;top:.8rem;display:flex;align-items:center;gap:.45rem;padding:.2rem .7rem;
border-radius:99px;font-size:.78rem;font-weight:700;text-transform:uppercase;letter-spacing:.06em;
background:rgba(8,11,15,.72);border:1px solid rgba(255,255,255,.14);backdrop-filter:blur(6px)}
.chip::before{content:"";width:.5rem;height:.5rem;border-radius:50%;background:var(--green);
box-shadow:0 0 0 0 rgba(127,209,139,.6);animation:beat 2s infinite}
.chip.race{background:var(--red);border-color:var(--red);color:#fff}.chip.race::before{background:#fff}
.chip.off{color:var(--dim)}.chip.off::before{background:#5b6675;animation:none}
@keyframes beat{70%{box-shadow:0 0 0 .45rem rgba(127,209,139,0)}100%{box-shadow:0 0 0 0 rgba(127,209,139,0)}}
.more{position:absolute;right:.8rem;bottom:.6rem;font-size:.78rem;color:var(--text);
text-shadow:0 1px 4px #000;font-weight:600}
.body{padding:1rem 1.1rem 1.15rem;display:flex;flex-direction:column;gap:.5rem;flex:1}
.group{margin:0;font-size:.78rem;font-weight:700;letter-spacing:.09em;text-transform:uppercase;color:var(--teal)}
h2{margin:0;font-size:1.25rem;line-height:1.25;font-weight:700;text-wrap:balance}
.meta{margin:0;color:var(--dim);font-size:.9rem;display:flex;flex-wrap:wrap;gap:.15rem 1.1rem}
.meta b{color:var(--text);font-weight:600;font-variant-numeric:tabular-nums}
.actions{display:grid;grid-template-columns:1fr 1fr;gap:.6rem;margin-top:auto;padding-top:.6rem}
.btn{display:block;text-align:center;padding:.62rem .5rem;border-radius:9px;font-weight:700;text-decoration:none;
letter-spacing:.02em;border:1.5px solid var(--teal);transition:background .15s,color .15s,filter .15s}
.join{background:var(--teal);color:#04161a}.join:hover{filter:brightness(1.12)}
.watch{color:var(--mint);border-color:#3f6e6c}.watch:hover{background:rgba(0,180,197,.14);border-color:var(--teal)}
.btn:focus-visible{outline:2px solid #fff;outline-offset:2px}
.btn[aria-disabled=true]{background:none;color:#586473;border-color:var(--line);cursor:not-allowed;filter:none}
.note{margin:0;font-size:.8rem;color:var(--dim);min-height:1.2rem}
.card.down .cars{filter:grayscale(.85) brightness(.6)}
footer{margin-top:2.2rem;color:#5b6675;font-size:.8rem}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style>"""

    PAGE_SCRIPT = """<script>
function link(a,href){if(href){a.href=href;a.removeAttribute('aria-disabled')}
else{a.removeAttribute('href');a.setAttribute('aria-disabled','true')}}
async function tick(){try{
const d=await(await fetch('/servers/status.json',{cache:'no-store'})).json();
for(const s of d.servers){const el=document.querySelector('[data-key="'+s.key+'"]'),c=s.card;if(!el)continue;
if(el.dataset.sig!==c.sig){location.reload();return}
const q=n=>el.querySelector('[data-'+n+']');
el.classList.toggle('down',!c.online);q('chip').textContent=c.chip;q('chip').className='chip '+c.state;
q('drivers').textContent=c.drivers;q('viewers').textContent=c.viewers;q('note').textContent=c.note;
link(q('join'),c.join);link(q('watch'),c.watch)}}catch(e){}}
setInterval(tick,15000);
</script>"""

    def page(self, host):
        rows = []
        for s in self.status(host)['servers']:
            if not s['spectate']:
                continue
            link = '<a href="%s">Watch in Content Manager</a>' % html.escape(s['join'], quote=True) \
                if s['live'] else '&ndash;'
            rows.append('<tr><td>%s</td><td>%s</td><td>%s</td></tr>' % (html.escape(s['name']), self.now_text(s), link))
        table = ('<div class="scroll"><table><tr><th>Server</th><th>Now</th><th></th></tr>%s</table></div>'
                 % ''.join(rows)) if rows else '<p>Watching is switched off for every server.</p>'
        return self.head('Watch a race') + (
            '<p>Watch a running session in your own game%s, without taking a place on the '
            'race server. You need Assetto Corsa with Content Manager, and the track and cars of the session. Your '
            'car is yours alone: nobody sees it, and the race cars pass through it. When the session changes you '
            'are disconnected: use the link again.</p>%s%s'
            '<p><small>RAC spectator %s</small></p></html>' % (
                ', about %g seconds behind' % self.opts.delay if self.opts.delay >= 0.5 else ', live',
                table, '<p><a href="/servers">All servers, with pictures</a></p>' if self.opts.servers_page else '',
                html.escape(VERSION)))

    def servers_page(self, host):
        """The servers page, /servers: a card per server with Join and Spectate. Everything it loads is under
        /servers/, so that a web server or tunnel can pass on that one path and nothing else."""
        esc = html.escape
        cards = []
        for s in self.status(host)['servers']:
            ev, c = s['event'], s['card']
            shown = [car for car in ev['cars'] if car['image']][:3]
            rest = len(ev['cars']) - len(shown)
            pictures = ''.join('<div class="car"><img loading="lazy" src="%s" alt="%s" title="%s"></div>' % (
                esc(car['image'], quote=True), esc(car['name'], quote=True), esc(car['name'], quote=True))
                for car in shown)
            logo = '<img class="logo" src="%s" alt="%s">' % (esc(ev['logo'], quote=True), esc(s['label'], quote=True)) \
                if ev['logo'] else '<span class="logo">%s</span>' % esc(s['label'])
            more = '<span class="more">+%d more car%s</span>' % (rest, '' if rest == 1 else 's') \
                if rest > 0 and shown else ''
            if not shown and ev['cars']:
                more = '<span class="more">%s</span>' % esc(', '.join(car['name'] for car in ev['cars'][:3]) + (
                    ' +%d' % (len(ev['cars']) - 3) if len(ev['cars']) > 3 else ''))

            def button(kind, text, href):
                return '<a class="btn %s" data-%s %s>%s</a>' % (
                    kind, kind, 'href="%s"' % esc(href, quote=True) if href else 'aria-disabled="true"', text)
            track = ' &middot; '.join(esc(x) for x in (ev['track'], ev['layout']) if x)
            cards.append(
                '<article class="card%s" data-key="%s" data-sig="%s"><div class="shot">'
                '<div class="cars n%d">%s</div><div class="shade"></div>%s'
                '<span class="chip %s" data-chip>%s</span>%s</div><div class="body">'
                '<p class="group">%s</p><h2>%s</h2>'
                '<p class="meta"><span>%s%s</span><span><b data-drivers>%s</b> drivers</span>'
                '<span><b data-viewers>%d</b> watching</span></p>'
                '<div class="actions">%s%s</div><p class="note" data-note>%s</p></div></article>' % (
                    '' if c['online'] else ' down', esc(s['key'], quote=True), c['sig'], len(shown), pictures, logo,
                    c['state'], esc(c['chip']), more,
                    esc(' · '.join(x for x in (s['label'], ev['group']) if x)), esc(ev['title']),
                    track, ' &#128274;' if ev['locked'] else '', esc(c['drivers']), c['viewers'],
                    button('join', 'Join', c['join']), button('watch', 'Spectate', c['watch']), esc(c['note'])))
        title = esc(self.opts.page_title)
        return (
            '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,'
            'initial-scale=1"><meta name="color-scheme" content="dark"><title>%s</title>%s'
            '<div class="wrap"><header><div class="brand"><div class="flag"></div><h1>%s</h1></div>'
            '<p class="how"><b>Join</b> takes a place on the grid. <b>Spectate</b> opens the same session in your '
            'own game%s without taking a place: your car is yours alone and the race cars pass through it. '
            'Both open in Content Manager and need the track and cars of the session.</p></header>'
            '<main class="grid">%s</main><footer>RAC spectator %s</footer></div>%s</html>' % (
                title, self.PAGE_STYLE, title,
                ', about %g seconds behind,' % self.opts.delay if self.opts.delay >= 0.5 else ', live,',
                ''.join(cards) or '<p>No servers found.</p>', esc(VERSION), self.PAGE_SCRIPT))

    def admin_page(self, host):
        rows = []
        for s, st in zip(self.servers, self.status(host)['servers']):
            k = html.escape(s.key, quote=True)

            def box(name, on, text):
                return '<label><input type="checkbox" name="%s" value="1"%s> %s</label>' % (
                    name, ' checked' if on else '', text)
            sessions = ''.join(box('session_%s_%s' % (k, kind), kind in s.settings['sessions'], SESSION_WORDS[kind])
                               for kind in SESSIONS)
            rows.append(
                '<tr><td>%s<br><small>%s &middot; game port %d, HTTP port %d</small></td><td>%s</td><td>%s</td>'
                '<td>%s</td><td>%s<br><small>%d watching</small></td></tr>' % (
                    html.escape(s.name), html.escape(s.label), s.port, s.mirror_http,
                    box('spectate_' + k, s.settings['spectate'], 'Spectate'),
                    box('record_' + k, s.settings['record'], 'Record'), sessions, self.now_text(st), st['viewers']))
        hook = ('each is handed to <code>%s</code>' % html.escape(self.opts.on_recorded)) if self.opts.on_recorded \
            else 'they stay in <code>%s</code>' % html.escape(self.opts.journals)
        keep = 'for %g days' % self.opts.keep_days if self.opts.keep_days else 'until something else removes them'
        # Admin only, not on the public pages: uploads that came to one server's address for a driver on another
        # (the event's UPLOAD_URL names the wrong server).
        redirects = ['%s to %s (%d)' % (html.escape(s.label), html.escape(target), count)
                     for s in self.servers if s.recorder for target, count in s.recorder.detail_redirected.items()]
        rerouted = ('<p class="dim">Detail uploads rerouted since the recorder started: %s. Check the UPLOAD_URL '
                    'of those events.</p>' % ', '.join(redirects)) if redirects else ''
        return self.head('Spectator settings') + (
            '<form method="post" action="/admin"><input type="hidden" name="token" value="%s">'
            '<div class="scroll"><table><tr><th>Server</th><th>Watching</th><th>Recording</th>'
            '<th>Sessions to record</th><th>Now</th></tr>%s</table></div>'
            '<p><label>Delay for viewers: <input type="number" name="delay" min="0" max="%g" step="0.5" value="%g" '
            'style="width:5rem;font:inherit"> seconds</label><br><small>0 = live: every car update is passed on the '
            'moment it arrives. A delay keeps viewers that far behind, on all servers, for leagues that do not want '
            'drivers to be fed live information.</small></p>'
            '<p><label><input type="checkbox" name="servers_page" value="1"%s> Servers page</label> '
            '<a href="/servers">/servers</a><br><small>A card per server with Join and Spectate buttons, for '
            'people to find the servers. Off: the page and everything under /servers answer &ldquo;not '
            'found&rdquo;.</small></p><button type="submit">Save</button></form>'
            '<p><b>Spectate</b>: people can watch this server through its mirror (links on the '
            '<a href="/">status page</a>). Switching it off disconnects whoever is watching.</p>'
            '<p><b>Record</b>: recordings of the ticked session types are kept when the session ends (%s; kept %s). '
            'A change counts for the sessions that end after it. Other recordings are only working files for the '
            'mirror and go %g hours after their session.</p>'
            '<p class="dim">A server with neither ticked is left alone entirely. Settings are saved in '
            '<code>%s</code> and survive a restart.</p>%s<p><small>RAC spectator %s</small></p></html>' % (
                self.token, ''.join(rows), MAX_DELAY_S, self.opts.delay,
                ' checked' if self.opts.servers_page else '', hook, keep, self.opts.keep_hours,
                html.escape(self.settings_path), rerouted, html.escape(VERSION)))


def options():
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(os.path.join(HERE, 'spectator.ini'), encoding='utf8')
    c = ini['spectator'] if ini.has_section('spectator') else {}
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--acsm', default=c.get('acsm_dir') or None, help='the ACSM folder (default: looked for upwards '
                   'from this file)')
    p.add_argument('--port-base', type=int, default=int(c.get('port_base', 9700)), help='first port (default 9700)')
    p.add_argument('--bind', default=c.get('bind', '0.0.0.0'), help='address to listen on (default: all)')
    p.add_argument('--delay', type=float, default=clean_delay(c.get('delay', 0)), help='seconds viewers are held '
                   'behind the race (default 0 = live); the settings page changes it, and what it stored wins')
    p.add_argument('--max-viewers', type=int, default=int(c.get('max_viewers', 30)), help='per server (default 30)')
    p.add_argument('--public-host', default=c.get('public_host') or None, help='the host name or address viewers '
                   'reach this machine by, for the join links (default: the one the status page was asked by)')
    p.add_argument('--interface', default=c.get('interface') or None, help='network interface the drivers arrive on '
                   '(default: the one of the default route)')
    p.add_argument('--keep-hours', type=float, default=float(c.get('keep_hours', 3)), help='how long the working '
                   'files of a session that is not recorded are kept (default 3)')
    p.add_argument('--keep-days', type=float, default=float(c.get('keep_days', 14)), help='how long recordings are '
                   'kept (default 14; 0: never removed here)')
    p.add_argument('--data', default=c.get('data_dir') or os.path.join(HERE, 'data'), help='working folder '
                   '(default: data/ next to this file)')
    p.add_argument('--list', action='store_true', help='show the servers found and their ports, then stop')
    o = p.parse_args()
    o.ini = ini
    o.relay = relay.publisher_options(ini)
    o.acsm = os.path.abspath(o.acsm) if o.acsm else find_acsm(HERE)
    o.interface = o.interface or default_iface()
    o.data = os.path.abspath(o.data)
    o.journals = os.path.abspath(c.get('journals_dir') or os.path.join(o.data, 'journals'))
    # recordings in a folder of another tool's choosing: that tool tidies it, we remove nothing we did not mark
    o.foreign_journals = bool(c.get('journals_dir'))
    o.on_recorded = c.get('on_recorded') or None
    o.admin_password = c.get('admin_password') or None
    o.page_title = c.get('page_title') or 'Race servers'
    o.servers_page = True           # the settings page switches it; what it stored wins
    o.content = c.get('content_dir') or None
    for extra in (c.get('python_path') or '').split(os.pathsep):
        if extra and extra not in sys.path:
            sys.path.append(extra)      # after our own folder: for the tools `on_recorded` belongs to
    return o


async def amain(o):
    sp = Spectator(o)
    await sp.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    await sp.stop()
    log.info('stopped')


def main():
    import fcntl

    o = options()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s', datefmt='%H:%M:%S')
    if not o.acsm or not server_dirs(o.acsm):
        raise SystemExit('No ACSM servers found%s. Put this folder inside the ACSM folder (the one with servers/ or '
                         'with assetto/ and config.yml), or give it with --acsm.' % (' in ' + o.acsm if o.acsm else ''))
    if o.list:
        print('ACSM folder: %s\ninterface: %s' % (o.acsm, o.interface))
        for n, d in enumerate(server_dirs(o.acsm)):
            cfg = server_cfg(d)
            key = server_key(d, o.acsm)
            label = (o.ini[key].get('label') if o.ini.has_section(key) else None) or 'server%d' % (n + 1)
            print('%-10s %-8s game port %d  HTTP port %d  (race server UDP %s)  %s' % (
                key, label, o.port_base + n, o.port_base + 80 + n, cfg.get('UDP_PORT', '?'), cfg.get('NAME', '')))
        print('status page and settings: port %d' % (o.port_base + 99))
        return
    os.makedirs(o.data, exist_ok=True)
    lock = open(os.path.join(o.data, 'lock'), 'w')
    waited = False
    while True:                     # one copy per installation, however often it is started
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if not waited:
                log.info('another copy is running here: waiting for it to stop')
                waited = True
            time.sleep(15)
    log.info('RAC spectator %s: ACSM folder %s, interface %s', VERSION, o.acsm, o.interface)
    asyncio.run(amain(o))


if __name__ == '__main__':
    main()
