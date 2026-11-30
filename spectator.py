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
import configparser
import fcntl
import glob
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import shutil
import signal
import sys
import time
import types
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import journal as journal_mod  # noqa: E402
import mirror as mirror_mod  # noqa: E402
import recorder as recorder_mod  # noqa: E402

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

    def journal_class(self, *args, **kw):
        return DirectJournal(self.server, *args, **kw)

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
        m = mirror_mod.Mirror(types.SimpleNamespace(
            live=self.journals, journal=None, delay=o.delay, label=self.name[:40],
            info_url='http://127.0.0.1:%d/INFO' % self.http_port if self.http_port else None,
            port=self.port, http_port=self.mirror_http, bind=o.bind, max_viewers=o.max_viewers,
            start_at=0.0, session_as=None, direct=True, flush=self.flush))
        self.mir_servers = list(await mirror_mod.listen(m))    # OSError: a port is taken
        self.mirror = m
        self.mir_tasks = [asyncio.ensure_future(m.pump())]
        log.info('%s: mirror on, game port %d, HTTP port %d', self.label, self.port, self.mirror_http)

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
        return d.get('servers', {}) if isinstance(d.get('servers'), dict) else {}

    def save_settings(self):
        tmp = self.settings_path + '.tmp'
        with open(tmp, 'w', encoding='utf8') as f:
            json.dump(dict(delay=self.opts.delay, servers={s.key: s.settings for s in self.servers}), f, indent=1)
        os.replace(tmp, self.settings_path)

    async def start(self):
        o = self.opts
        self.applying = asyncio.Lock()
        stored = self.load_settings()
        for n, d in enumerate(server_dirs(o.acsm)):
            key = server_key(d, o.acsm)
            self.servers.append(Server(n, d, o, stored.get(key)))
        try:
            for s in self.servers:
                await s.apply()
        except PermissionError:
            raise SystemExit('Reading network packets was refused: run this as root (sudo), or give Python the '
                             'CAP_NET_RAW capability. In Docker the container needs cap_add: NET_RAW.')
        self.tasks += [asyncio.ensure_future(self.flusher()), asyncio.ensure_future(self.keeper())]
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
            writer.write(('HTTP/1.1 %s\r\nContent-Type: %s\r\nCache-Control: no-store\r\nConnection: close\r\n'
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
        for s in self.servers:
            m = s.mirror
            j = m.journal if m is not None else None
            live = bool(j is not None and m.count and not m.server_down and s.error is None)
            meta = j.meta if j is not None else {}
            out.append(dict(
                key=s.key, label=s.label, name=s.name, game_port=s.port, http_port=s.mirror_http, error=s.error,
                spectate=s.settings['spectate'], record=s.settings['record'], sessions=s.settings['sessions'],
                live=live, track=meta.get('track') if live else None, layout=meta.get('layout') if live else None,
                session=meta.get('session') if live else None, drivers=len(m.drivers) if live else 0,
                viewers=len(m.viewers) if m is not None else 0,
                join='acmanager://race/online/join?ip=%s&httpPort=%d' % (host, s.mirror_http)))
        return dict(version=VERSION, delay_s=self.opts.delay, servers=out)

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
            'car stays in the pits; nobody sees it. When the session changes you are disconnected: use the link '
            'again.</p>%s<p><small>RAC spectator %s</small></p></html>' % (
                ', about %g seconds behind' % self.opts.delay if self.opts.delay >= 0.5 else ', live',
                table, html.escape(VERSION)))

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
        return self.head('Spectator settings') + (
            '<form method="post" action="/admin"><input type="hidden" name="token" value="%s">'
            '<div class="scroll"><table><tr><th>Server</th><th>Watching</th><th>Recording</th>'
            '<th>Sessions to record</th><th>Now</th></tr>%s</table></div>'
            '<p><label>Delay for viewers: <input type="number" name="delay" min="0" max="%g" step="0.5" value="%g" '
            'style="width:5rem;font:inherit"> seconds</label><br><small>0 = live: every car update is passed on the '
            'moment it arrives. A delay keeps viewers that far behind, on all servers, for leagues that do not want '
            'drivers to be fed live information.</small></p><button type="submit">Save</button></form>'
            '<p><b>Spectate</b>: people can watch this server through its mirror (links on the '
            '<a href="/">status page</a>). Switching it off disconnects whoever is watching.</p>'
            '<p><b>Record</b>: recordings of the ticked session types are kept when the session ends (%s; kept %s). '
            'A change counts for the sessions that end after it. Other recordings are only working files for the '
            'mirror and go %g hours after their session.</p>'
            '<p class="dim">A server with neither ticked is left alone entirely. Settings are saved in '
            '<code>%s</code> and survive a restart.</p><p><small>RAC spectator %s</small></p></html>' % (
                self.token, ''.join(rows), MAX_DELAY_S, self.opts.delay, hook, keep, self.opts.keep_hours,
                html.escape(self.settings_path), html.escape(VERSION)))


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
    o.acsm = os.path.abspath(o.acsm) if o.acsm else find_acsm(HERE)
    o.interface = o.interface or default_iface()
    o.data = os.path.abspath(o.data)
    o.journals = os.path.abspath(c.get('journals_dir') or os.path.join(o.data, 'journals'))
    # recordings in a folder of another tool's choosing: that tool tidies it, we remove nothing we did not mark
    o.foreign_journals = bool(c.get('journals_dir'))
    o.on_recorded = c.get('on_recorded') or None
    o.admin_password = c.get('admin_password') or None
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
