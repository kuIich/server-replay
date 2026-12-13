"""Remote viewer endpoint. One authenticated TLS stream per enabled mirror."""
import argparse
import asyncio
import configparser
import hmac
import json
import logging
import ssl
import struct
import tempfile
import time
from types import SimpleNamespace

import mirror
from journal import RECORD

log = logging.getLogger('relay')
HEADER = struct.Struct('!cI')
MAX_FRAME = 1024 * 1024
MAX_HELLO = 4096        # what an unauthenticated peer may make the relay buffer
KEEPALIVE = 1
TIMEOUT = 8


def frame(kind, value):
    data = value if isinstance(value, bytes) else json.dumps(value, separators=(',', ':')).encode()
    if len(data) > MAX_FRAME:
        raise ValueError('relay frame too large')
    return HEADER.pack(kind, len(data)) + data


async def receive(reader, limit=MAX_FRAME):
    kind, size = HEADER.unpack(await reader.readexactly(HEADER.size))
    if size > limit:
        raise ValueError('relay frame too large')
    data = await reader.readexactly(size)
    return kind, data if kind == b'P' else json.loads(data)


def publisher_options(ini):
    if not ini.has_section('relay') or not ini.getboolean('relay', 'enabled', fallback=False):
        return None
    section = ini['relay']
    host = section['host'].strip()
    public = section.get('public_host', host).strip()
    token = section['token'].strip()
    if not host or not public or len(token) < 32:
        raise ValueError('set relay host and a shared token of at least 32 characters')
    return SimpleNamespace(host=host, public=public, token=token,
        port=section.getint('port', 9899), tls=ssl.create_default_context(cafile=section.get('ca_file') or None))


class Publisher(mirror.Mirror):
    """Use normal journal discovery, event ordering and delay, with no local game listeners."""
    def __init__(self, args, target, index):
        super().__init__(args)
        self.target, self.index = target, index
        self.online = False
        self.acknowledged = None
        self.generation = 0
        self.pending = bytearray()
        self.changed = asyncio.Event()
        self.sample_sink = self.forward_sample

    def forward_sample(self, record, measured):
        if self.remote_viewers and len(self.pending) < MAX_FRAME:
            # Preserve the clock fitted on the origin. No second round of clock fitting.
            self.pending.extend(RECORD.pack(measured, 0, *record[2:]))
            self.changed.set()

    def apply_event(self, event, announce=True):
        super().apply_event(event, announce)
        if announce and self.online and event.get('type') in ('connect', 'disconnect', 'lap', 'tyres'):
            # Only send fields consumed by the mirror, never the recorder's private metadata.
            public = {k: event[k] for k in ('type', 'car', 'driver', 'nation', 'lap_ms', 'cuts', 'compound')
                      if k in event}
            if len(self.events) < 4096:
                self.events.append(public)
            self.changed.set()

    def snapshot(self):
        j = self.journal
        if not j or not self.count:
            return dict(generation=self.generation)
        meta = {k: j.meta[k] for k in ('session', 'track', 'layout', 'weather', 'ambient_c', 'road_c',
                                      'sun_angle', 'start_unix', 'server') if k in j.meta}
        meta['cars'] = [dict(id=i, model=c['model'], skin=c.get('skin', '')) for i, c in j.slots.items()]
        info = {k: self.info[k] for k in ('track', 'durations', 'sessiontypes', 'timed') if k in self.info}
        # down: the race server's /INFO does not answer. As on a local mirror, that refuses new viewers but keeps
        # the ones watching, so it is a field of the session and not a new session.
        return dict(generation=self.generation, now=self.journal_now(), delay=self.args.delay, meta=meta, info=info,
                    drivers=self.drivers, laps=self.laps, tyres=self.tyres, used=list(j.had_driver),
                    down=self.server_down)

    async def feedback(self, reader):
        while True:
            kind, report = await asyncio.wait_for(receive(reader), TIMEOUT)
            if kind != b'V':
                raise ValueError('invalid relay response')
            if report['generation'] == self.generation:
                self.acknowledged = self.generation
                self.remote_viewers = int(report['viewers'])

    async def publish(self, reader, writer):
        writer.write(frame(b'H', dict(protocol=1, index=self.index, port=self.args.port, token=self.target.token,
                                      label=self.args.label, limit=self.args.max_viewers)))
        kind, result = await asyncio.wait_for(receive(reader), TIMEOUT)
        if kind != b'A' or not result.get('ok'):
            raise ValueError('relay refused feed or ports unavailable')
        self.events = []
        self.online = True
        feedback = asyncio.create_task(self.feedback(reader))
        previous = None
        refresh = None
        next_ping = 0
        try:
            while True:
                if feedback.done():
                    feedback.result()
                self.changed.clear()
                j = self.journal
                identity = (j,)     # a tuple, so that no session differs from `previous` at the start
                metadata = (j.meta if j else None, self.info, self.args.delay, self.server_down)
                changed_session = previous != identity
                if changed_session:
                    self.generation += 1
                    self.acknowledged = None
                    self.remote_viewers = 0
                    previous = identity
                    self.pending.clear()
                if len(self.events) >= 4096:
                    raise ConnectionError('relay event queue full')
                if self.events and not changed_session and j:
                    writer.write(frame(b'E', self.events))
                self.events.clear()
                if changed_session or refresh != metadata:
                    writer.write(frame(b'S', self.snapshot()))
                    refresh = metadata
                if len(self.pending) >= MAX_FRAME:
                    raise ConnectionError('relay fell behind')
                if self.pending:
                    writer.write(frame(b'P', bytes(self.pending)))
                    self.pending.clear()
                if time.monotonic() >= next_ping:
                    writer.write(frame(b'K', {}))
                    next_ping = time.monotonic() + KEEPALIVE
                await asyncio.wait_for(writer.drain(), TIMEOUT)
                try:
                    await asyncio.wait_for(self.changed.wait(), 0.25)
                except asyncio.TimeoutError:
                    pass
        finally:
            self.online = False
            self.remote_viewers = 0
            self.acknowledged = None
            self.pending.clear()
            feedback.cancel()
            await asyncio.gather(feedback, return_exceptions=True)

    async def connect(self):
        while True:
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(
                    self.target.host, self.target.port, ssl=self.target.tls), TIMEOUT)
                try:
                    await self.publish(reader, writer)
                finally:
                    writer.close()
            except (OSError, EOFError, asyncio.TimeoutError, ValueError, KeyError, TypeError) as exc:
                log.warning('%s: relay unavailable (%s), retrying', self.args.label, exc)
            await asyncio.sleep(3)


class RemoteMirror(mirror.Mirror):
    generation = -1
    clock_offset = 0

    def journal_now(self):
        return time.monotonic() + self.clock_offset

    def scan(self):
        # The origin owns session discovery and the configured spectator delay.
        pass

    def restore(self, state):
        new = self.generation != state['generation']
        if new and self.journal:
            self.close_journal('Session changed at publisher')
        self.generation = state['generation']
        self.server_down = bool(state.get('down'))
        if 'meta' not in state:
            return
        meta = state['meta']
        self.info = state['info']
        if new or self.args.delay != state['delay']:
            self.clock_offset = state['now'] - time.monotonic()
            self.args.delay = state['delay']
        if new or not self.journal:
            self.open_journal(self.args.live, meta)
        else:
            self.journal.meta = meta
            self.journal.start = float(meta['start_unix'])
            self.journal.slots = {c['id']: c for c in meta['cars']}
            self.count = max(self.journal.slots, default=-1) + 1
        self.journal.had_driver = set(state['used'])
        self.drivers = {int(i): tuple(driver) for i, driver in state['drivers'].items()}
        self.laps = {int(i): row for i, row in state['laps'].items()}
        self.tyres = {int(i): name for i, name in state['tyres'].items()}

    async def consume(self, reader, writer):
        previous = None
        next_report = 0
        while True:
            kind, data = await asyncio.wait_for(receive(reader), TIMEOUT)
            if kind == b'S':
                self.restore(data)
            elif kind == b'E' and self.journal:
                for event in data:
                    if event['type'] == 'connect':
                        self.journal.had_driver.add(event['car'])
                    self.apply_event(event)
            elif kind == b'P' and self.journal:
                now = self.journal_now()
                for record in RECORD.iter_unpack(data):
                    self.journal.samples.append(((now,) + record[1:], record[0]))
            elif kind != b'K':
                raise ValueError('unexpected frame')
            status = (self.generation, len(self.viewers))
            if previous != status or time.monotonic() >= next_report:
                writer.write(frame(b'V', dict(generation=self.generation, viewers=len(self.viewers))))
                await asyncio.wait_for(writer.drain(), TIMEOUT)
                previous = status
                next_report = time.monotonic() + KEEPALIVE


async def accept(reader, writer, config, active):
    listeners = []
    remote = pump = None
    reserved = None
    try:
        kind, hello = await asyncio.wait_for(receive(reader, MAX_HELLO), TIMEOUT)
        if kind != b'H' or hello.get('protocol') != 1 or not hmac.compare_digest(
                hello['token'].encode(), config.token.encode()):
            return
        index = int(hello['index'])
        if not 0 <= index < 80 or index in active or hello.get('port') != config.base + index:
            writer.write(frame(b'A', dict(ok=False)))
            await writer.drain()
            return
        active.add(index)
        reserved = index
        port = config.base + index
        remote = RemoteMirror(SimpleNamespace(live=config.folder, journal=None, direct=True, delay=0,
            info_url=None, label=hello['label'], port=port, http_port=port+80, bind=config.bind,
            max_viewers=int(hello['limit']), session_as=None))
        listeners = await mirror.listen(remote)
        pump = asyncio.create_task(remote.pump())
        writer.write(frame(b'A', dict(ok=True)))
        await remote.consume(reader, writer)
    except (OSError, EOFError, asyncio.TimeoutError, ValueError, KeyError, TypeError, AttributeError, struct.error) as exc:
        log.warning('Relay connection closed: %s', exc)
    finally:
        writer.close()
        for listener in listeners:
            listener.close()
        if pump:
            pump.cancel()
        if remote:
            for viewer in list(remote.viewers):
                viewer.close('Publisher disconnected')
            if remote.udp:
                remote.udp.close()
            if remote.journal:
                remote.journal.close()
        if reserved is not None:
            active.remove(reserved)


async def serve(config):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(config.cert, config.key)
    active = set()
    server = await asyncio.start_server(lambda r, w: accept(r, w, config, active),
                                        config.bind, config.port, ssl=tls, ssl_handshake_timeout=TIMEOUT)
    async with server:
        await server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default='relay.ini')
    file = parser.parse_args().config
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(file, encoding='utf8')
    if 'relay' not in ini:
        parser.error('missing [relay] in ' + file)
    section = ini['relay']
    if len(section.get('token', '')) < 32:
        parser.error('set a shared token of at least 32 characters')
    with tempfile.TemporaryDirectory() as folder:
        config = SimpleNamespace(folder=folder, bind=section.get('bind', '0.0.0.0'),
            base=section.getint('port_base', 9700), port=section.getint('port', 9899),
            token=section['token'], cert=section['cert'], key=section['key'])
        try:
            asyncio.run(serve(config))
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
