"""Checks of the spectator package's own parts: the packet filter built without tcpdump, the small WebSocket
client, finding the servers of an ACSM folder, and the mirror following a journal that is being written.
Standard library only (the mirror test joins as a game would, over local sockets)."""
import asyncio
import base64
import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile
import time
import types
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import journal  # noqa: E402
import miniws  # noqa: E402
import mirror  # noqa: E402

# `tcpdump -i eth0 -dd "udp dst port 9600"` on the race server (tcpdump 4.99, 30 Nov 2026)
TCPDUMP_9600 = [(0x28, 0, 0, 0x0000000c), (0x15, 0, 4, 0x000086dd), (0x30, 0, 0, 0x00000014),
                (0x15, 0, 11, 0x00000011), (0x28, 0, 0, 0x00000038), (0x15, 8, 9, 0x00002580),
                (0x15, 0, 8, 0x00000800), (0x30, 0, 0, 0x00000017), (0x15, 0, 6, 0x00000011),
                (0x28, 0, 0, 0x00000014), (0x45, 4, 0, 0x00001fff), (0xb1, 0, 0, 0x0000000e),
                (0x48, 0, 0, 0x00000010), (0x15, 0, 1, 0x00002580), (0x6, 0, 0, 0x00040000), (0x6, 0, 0, 0x00000000)]


def test_filter():
    try:
        import recorder
    except ImportError as e:        # fcntl-free, but needs a POSIX-only module somewhere: say so
        print('filter: skipped (%s)' % e)
        return
    assert recorder.udp_port_filter(9600) == TCPDUMP_9600
    assert recorder.udp_port_filter(9601) != TCPDUMP_9600
    print('filter: the built-in packet filter equals tcpdump\'s')

    # A driver's hello (0x4E + car id, 2 bytes) as it comes off the wire: Ethernet has padded the frame to 60
    # bytes. It names the car at once; the updates that follow are that car's, with no position matching.
    def frame_of(payload, sport, dport=9600, pad=True):
        udp_part = struct.pack('>HHHH', sport, dport, 8 + len(payload), 0) + payload
        ip = bytes([0x45, 0]) + struct.pack('>H', 20 + len(udp_part)) + bytes(5) + bytes([17]) + bytes(2) + \
            bytes([10, 0, 0, 7]) + bytes([10, 0, 0, 1])
        raw = bytes(12) + b'\x08\x00' + ip + udp_part
        return raw + bytes(max(0, 60 - len(raw))) if pad else raw

    class Wire:
        def __init__(self, frames):
            self.frames = list(frames)

        def recv(self, n):
            if not self.frames:
                raise BlockingIOError()
            return self.frames.pop(0)

    update = recorder.CAR_UPDATE.pack(0x46, 1, 5000, 10.0, 2.0, 3.0, 0.1, 0.0, 0.0, 20.0, 0.0, 0.0, 100, 100, 100, 100,
                                      127, 127, 3000, 3, 0, 0, 128) + struct.pack('<f', 0.5)
    rec = recorder.Recorder(types.SimpleNamespace(server_dir=None))
    rec.udp_port = 9600
    written = []
    rec.write_update = lambda t, car, v: written.append((car, v[3:6]))
    rec.schedule_refresh = lambda: None         # (asks ACSM who is where, for the driver without a hello)
    rec.capture = Wire([frame_of(bytes([0x4E, 7]), 4000), frame_of(update, 4000),
                        frame_of(update, 4001),                         # another driver, no hello seen: held
                        frame_of(bytes([0x4E, 9]), 4002, dport=9601),   # another server's port: not ours
                        frame_of(bytes([0x4E, 3, 0, 0]), 4003)])        # 4 bytes of payload: not a hello
    rec.on_packets()
    assert len(frame_of(bytes([0x4E, 7]), 4000)) == 60
    assert rec.addr_car == {('10.0.0.7', 4000): 7}, rec.addr_car
    assert written == [(7, (10.0, 2.0, 3.0))], written
    assert len(rec.pending[('10.0.0.7', 4001)]) == 1
    print('hello: a padded 2-byte hello names the car; its updates are written at once')

    # a server with no event loaded (waiting in booking) is not a session: no journal is made for it
    idle = recorder.Recorder(types.SimpleNamespace(server_dir=None, journals=tempfile.gettempdir(), label='none'))
    idle.open_session(dict(Track='', TrackConfig='', Type=0, Name='Booking'), '0001-01-01T00:00:00Z', None)
    assert idle.journal is None
    print('booking: a server with no track loaded gets no recording')


def test_double_start():
    """6 Dec 2026: ACSM announced a race twice within a second, first with a start two minutes ahead. The
    first journal is dropped, and the mirror follows the journal opened last, whatever the names say."""
    import recorder
    tmp = tempfile.mkdtemp()
    try:
        server = os.path.join(tmp, 'server')
        os.makedirs(os.path.join(server, 'assetto', 'cfg'))
        open(os.path.join(server, 'assetto', 'cfg', 'entry_list.ini'), 'w').close()
        rec = recorder.Recorder(types.SimpleNamespace(server_dir=server, journals=tmp, label='RAC1', dump=False,
                                                     publish=None))
        info = dict(Track='goodwood_circuit', TrackConfig='dry', Type=3, Name='Race')
        ahead = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + 119))   # lights out "in 2 min"
        rec.open_session(info, ahead, None)
        first = rec.journal.folder
        logs = os.path.join(server, 'assetto', 'logs', 'session')
        os.makedirs(logs)
        path = os.path.join(logs, 'output_2026-12-06_19-03-22.log')
        with open(path, 'w') as f:
            f.write('time="2026-12-06T19:03:22Z" level=info msg="Car: 1 reported pit status change: true"\n')
        rec.read_log()  # a housekeeping tick between the announcements
        with open(path, 'a') as f:
            f.write('time="2026-12-06T19:03:23Z" level=info msg="Car: 1 reported pit status change: false"\n')
        rec.journal.sample(time.time(), 1, (1.0, 0.0, 0.0), (0, 0, 0), (0, 0, 0), 3000, 3)
        rec.samples = 1
        now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        with patch.object(time, 'time', return_value=rec.opened[0] + 14.999):
            rec.open_session(info, now, None)                            # still inside the drop window
        assert not os.path.isdir(first), 'the superseded journal is gone'
        assert os.path.basename(rec.journal.folder).startswith(now[:10].replace('-', '')), rec.journal.folder
        real = rec.journal.folder
        rec.read_log()
        rec.journal.flush()
        with open(os.path.join(real, 'events.jsonl'), encoding='utf8') as f:
            events = [json.loads(line) for line in f]
        assert [e['in_pit'] for e in events if e['type'] == 'pit'] == [True, False], events
        rec.log_tail.close()
        rec.journal.sample(time.time(), 1, (1.0, 0.0, 0.0), (0, 0, 0), (0, 0, 0), 3000, 3)
        rec.samples = 1
        # announced again soon after, but the open journal's start was not ahead: a new session (a restart), and
        # the open journal is finished, not dropped
        rec.open_session(info, ahead, None)
        assert os.path.isdir(real) and 'finished_unix' in mirror.read_meta(real)
        real = rec.journal.folder
        rec.journal.sample(time.time(), 1, (1.0, 0.0, 0.0), (0, 0, 0), (0, 0, 0), 3000, 3)
        rec.samples = 1
        # Same race, still a future start. Only the 15-second cutoff prevents a drop.
        assert rec.journal.meta['start_unix'] > rec.opened[0] + 5
        with patch.object(time, 'time', return_value=rec.opened[0] + 15):
            rec.open_session(info, now, None)
        assert os.path.isdir(real) and 'finished_unix' in mirror.read_meta(real)
        rec.close_session(finished=False)

        # the mirror: a finished journal whose name sorts last no longer hides the one being written
        base = os.path.join(tmp, 'mirror')
        def journal_at(name, opened, finished):
            j = journal.JournalWriter(os.path.join(base, name), 't', '', [], start_unix=opened, opened_unix=opened)
            if finished:
                j.meta['finished_unix'] = opened + 1
                j.write_session()
            j.close()
        now = time.time()
        journal_at('20261206-190522_t_RACE', now - 10, True)              # opened first, named later
        journal_at('20261206-190323_t_RACE', now - 9, False)
        args = types.SimpleNamespace(live=base, journal=None, delay=0.0, label='T', info_url=None, port=0, http_port=0,
                                     bind='127.0.0.1', max_viewers=4, start_at=0.0, session_as=None)
        m = mirror.Mirror(args)
        m.scan()
        assert m.journal is not None and m.journal.folder.endswith('190323_t_RACE'), m.journal
        m.journal.close()
        journal_at('20261206-193444_t_RACE', now - 1, True)                # the newest opened has ended: nothing
        m2 = mirror.Mirror(args)
        m2.scan()
        assert m2.journal is None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print('double start: the superseded journal is dropped; the mirror follows the journal opened last')


def test_upload_routing():
    """An upload sent to another server's address is stored with the server its driver is on."""
    try:
        import spectator
    except ImportError as e:
        print('upload routing: skipped (%s; the spectator runs on Linux)' % e)
        return
    import detail
    tmp = tempfile.mkdtemp()
    try:
        recs = {}
        servers = []
        for label in ('RAC1', 'RAC6'):
            r = spectator.Recorder(types.SimpleNamespace(server_dir=None, label=label))
            r.journal = types.SimpleNamespace(folder=os.path.join(tmp, label))
            os.makedirs(r.journal.folder)
            s = types.SimpleNamespace(label=label, recorder=r)
            r.server = s
            servers.append(s)
            recs[label] = r
        for s in servers:
            s.siblings = lambda s=s: [x for x in servers if x is not s]
        recs['RAC1'].addr_car[('81.2.3.4', 5000)] = 4          # the driver of car 4 is on RAC1
        body = detail.encode_upload(1, 4, 0, [])
        source = recs['RAC6']
        with patch.object(spectator.log, 'warning') as warning:
            assert source.accept_detail('81.2.3.4', body) == 204
            assert source.accept_detail('81.2.3.4', body) == 204
            assert warning.call_count == 1
            recs['RAC1'].opened = (time.time(), False)  # another event on the destination
            assert source.accept_detail('81.2.3.4', body) == 204
            assert warning.call_count == 2
        assert os.listdir(os.path.join(tmp, 'RAC1')) and not os.listdir(os.path.join(tmp, 'RAC6'))
        assert recs['RAC1'].detail_ok == 3 and source.detail_rejected == 0
        with patch.object(spectator.log, 'info') as stats:
            source.log_detail_stats()
            source.log_detail_stats()
            assert stats.call_count == 1 and stats.call_args.args[-1] == {'RAC1': 3}
        assert source.detail_redirected == {'RAC1': 3}
        with patch.object(spectator.recorder_mod.log, 'warning') as rejected:
            assert source.accept_detail('9.9.9.9', body) == 403
            assert rejected.call_args.args[-1] == {'RAC6': [], 'RAC1': ['4=81.2.3.4']}
        assert recs['RAC1'].accept_detail('81.2.3.4', body) == 204                 # the right address still works
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print('upload routing: an upload to the wrong server is stored with its driver\'s server')


def frame(opcode, payload, fin=True):
    head = bytes([(0x80 if fin else 0) | opcode])
    n = len(payload)
    if n < 126:
        head += bytes([n])
    elif n < 65536:
        head += bytes([126]) + struct.pack('>H', n)
    else:
        head += bytes([127]) + struct.pack('>Q', n)
    return head + payload


async def ws_server(reader, writer):
    head = await reader.readuntil(b'\r\n\r\n')
    key = [l.split(b':', 1)[1].strip() for l in head.split(b'\r\n') if l.lower().startswith(b'sec-websocket-key')][0]
    accept = base64.b64encode(hashlib.sha1(key + b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest())
    writer.write(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                 b'Sec-WebSocket-Accept: ' + accept + b'\r\n\r\n')
    big = json.dumps(dict(EventType=200, pad='x' * 200000)).encode()
    writer.write(frame(1, b'{"a": 1}'))
    writer.write(frame(9, b'ping'))                                 # must be answered, not delivered
    writer.write(frame(1, big[:70000], fin=False) + frame(0, big[70000:]))     # fragmented, 64-bit-free length
    writer.write(frame(1, big))                                     # one frame over 65535 bytes
    writer.write(frame(2, b'\x00\x01'))
    await writer.drain()
    pong = await reader.readexactly(2 + 4 + 4)                      # masked pong with the ping's payload
    assert pong[0] == 0x8A and pong[1] == 0x84
    mask = pong[2:6]
    assert bytes(b ^ mask[i & 3] for i, b in enumerate(pong[6:])) == b'ping'
    writer.write(frame(8, struct.pack('>H', 1000)))
    await writer.drain()
    writer.close()


async def check_miniws():
    server = await asyncio.start_server(ws_server, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    got = []
    async with miniws.connect('ws://127.0.0.1:%d/api/race-control' % port, max_size=None, ping_interval=None) as ws:
        async for message in ws:
            got.append(message)
    server.close()
    assert got[0] == '{"a": 1}'
    assert len(got) == 4 and json.loads(got[1])['EventType'] == 200 and got[1] == got[2]
    assert got[3] == b'\x00\x01'
    try:
        async with miniws.connect('ws://127.0.0.1:%d/' % port, open_timeout=2):
            raise AssertionError('connected to a closed port')
    except (OSError, asyncio.TimeoutError):
        pass
    print('miniws: text, fragmented, large and binary messages; ping answered; close ends the loop')


def test_page():
    """The servers page: names, logo, car pictures and the buttons, from a made-up ACSM folder."""
    try:
        import spectator
    except ImportError as e:
        print('servers page: skipped (%s; the spectator runs on Linux)' % e)
        return
    assert spectator.split_name('[RAC1] Race - https://x.example - Pacers at Tremblant') == \
        ('Race', 'Pacers at Tremblant')
    assert spectator.split_name('[RAC6] Rally- https://x.example - Group-C and TA') == ('Rally', 'Group-C and TA')
    assert spectator.split_name('My server') == ('', 'My server')
    assert spectator.split_name('A - B - C') == ('A', 'B - C')
    assert spectator.pretty('ks_laguna_seca') == 'Laguna Seca' and spectator.pretty('mt-tremblant_69') == 'Mt Tremblant 69'
    assert spectator.pretty(None) == ''
    tmp = tempfile.mkdtemp()
    try:
        d = os.path.join(tmp, 'servers', 'SERVER_00')
        os.makedirs(os.path.join(d, 'assetto', 'cfg'))
        os.makedirs(os.path.join(d, 'store.json'))
        open(os.path.join(d, 'config.yml'), 'w').close()
        with open(os.path.join(d, 'assetto', 'cfg', 'server_cfg.ini'), 'w') as f:
            f.write('[SERVER]\nNAME=[S1] Cup - https://x.example - Round <1>\nHTTP_PORT=1\nMAX_CLIENTS=20\n'
                    'CARS=car_a;car_b;car_c\nTRACK=csp/3465/../ks_some_track\nCONFIG_TRACK=gp\nPASSWORD=\n')
        with open(os.path.join(d, 'assetto', 'cfg', 'entry_list.ini'), 'w') as f:
            f.write('[CAR_0]\nMODEL=car_b\nSKIN=two\n[CAR_1]\nMODEL=car_b\nSKIN=one\n[CAR_2]\nMODEL=car_a\nSKIN=gone\n')
        with open(os.path.join(d, 'store.json', 'server_options.json'), 'w') as f:
            json.dump(dict(CustomCSS='.navbar-brand {\r\n background-image: url(https://x.example/l.png) !important;}'), f)
        for car, skin in (('car_a', "#1 o'neil"), ('car_b', 'one'), ('car_b', 'two')):   # car_c: no pictures
            os.makedirs(os.path.join(tmp, 'assetto', 'content', 'cars', car, 'skins', skin))
            with open(os.path.join(tmp, 'assetto', 'content', 'cars', car, 'skins', skin, 'preview.jpg'), 'wb') as f:
                f.write(b'JPEG ' + skin.encode())
        import configparser
        opts = types.SimpleNamespace(acsm=tmp, ini=configparser.ConfigParser(), port_base=9700, journals=tmp,
                                     data=tmp, admin_password='x', public_host=None, delay=0.0, page_title='T & T',
                                     content=None, servers_page=True, on_recorded=None, keep_days=0, keep_hours=3)
        sp = spectator.Spectator(opts)
        s = spectator.Server(0, d, opts, None)
        sp.servers.append(s)
        ev = s.event()
        assert (ev['group'], ev['title'], ev['track'], ev['layout'], ev['slots']) == \
            ('Cup', 'Round <1>', 'Some Track', 'Gp', 20), ev
        assert ev['logo'] == 'https://x.example/l.png' and not ev['locked']
        assert [c['model'] for c in ev['cars']] == ['car_b', 'car_a', 'car_c']       # entry list order first
        assert ev['cars'][0]['image'] == '/servers/car/car_b/two.jpg'                         # the entry's skin
        assert ev['cars'][1]['image'] == '/servers/car/car_a/%231%20o%27neil.jpg'             # its skin is gone: the first
        assert ev['cars'][2]['image'] is None
        assert s.event() is ev                                                       # not read again
        assert sp.car_file('car_b/two.jpg') == b'JPEG two'
        assert sp.car_file('car_a/%231%20o%27neil.jpg') == b"JPEG #1 o'neil"
        for bad in ('car_b/..%2Ftwo.jpg', '..%2F..%2Fx/two.jpg', 'car_b/two.png', 'car_b', 'car_b/nope.jpg', '/two.jpg'):
            assert sp.car_file(bad) is None, bad
        async def ask(path):
            return await sp.respond('GET', path, {}, b'', 'h.example')
        assert 'Watch a race' in asyncio.run(ask('/'))[2].decode()                  # the status page stays
        s.recorder = spectator.Recorder(types.SimpleNamespace(server_dir=None, label=s.label))
        s.recorder.detail_redirected['RAC1'] = 3
        assert 'to RAC1 (3)' in sp.admin_page('h.example')                       # on the settings page only
        assert 'RAC1 (3)' not in asyncio.run(ask('/'))[2].decode()
        for p in ('/status.json', '/servers/status.json'):
            assert 'detail_redirected' not in json.loads(asyncio.run(ask(p))[2])['servers'][0], p
        assert 'class="card' in asyncio.run(ask('/servers'))[2].decode()
        assert json.loads(asyncio.run(ask('/servers/status.json'))[2])['servers'][0]['card']
        got = asyncio.run(ask('/servers/car/car_b/two.jpg'))
        assert got[0] == '200 OK' and got[2] == b'JPEG two' and 'max-age' in got[3]
        assert asyncio.run(ask('/car/car_b/two.jpg'))[0].startswith('404')
        opts.servers_page = False                   # switched off on the settings page
        for p in ('/servers', '/servers/status.json', '/servers/car/car_b/two.jpg'):
            assert asyncio.run(ask(p))[0].startswith('404'), p
        assert '/servers' not in asyncio.run(ask('/'))[2].decode()
        sp.save_settings()                          # kept over a restart
        opts.servers_page = True
        sp.load_settings()
        assert opts.servers_page is False
        opts.servers_page = True
        page = sp.servers_page('h.example')                   # the race server does not answer
        assert 'T &amp; T' in page and 'Round &lt;1&gt;' in page and 'https://x.example/l.png' in page
        assert page.count('aria-disabled="true"') == 2 and 'not running' in page and 'class="card down"' in page
        assert page.count('<div class="car">') == 2 and '+1 more car<' in page
        s.info = dict(clients=3, maxclients=20, session=1, sessiontypes=[1, 3])
        st = sp.status('h.example')['servers'][0]
        assert st['card']['join'] == 'acmanager://race/online/join?ip=h.example&httpPort=1'
        assert st['card']['watch'] is None and st['card']['chip'] == 'Race' and st['card']['drivers'] == '3 / 20'
        assert st['card']['state'] == 'race' and 'under way' in st['card']['note']
        json.dumps(st)
        time.sleep(0.01)
        with open(os.path.join(d, 'assetto', 'cfg', 'server_cfg.ini'), 'a') as f:
            f.write('\n')
        assert s.event() is not ev and s.event()['sig'] == ev['sig']                # read again; nothing changed
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print('servers page: names, logo from ACSM, car pictures, buttons')


def test_discovery():
    try:
        import spectator
    except ImportError as e:
        print('discovery: skipped (%s; the spectator runs on Linux)' % e)
        return
    tmp = tempfile.mkdtemp()
    try:
        def make(d, udp, name):
            os.makedirs(os.path.join(d, 'assetto', 'cfg'))
            with open(os.path.join(d, 'config.yml'), 'w') as f:
                f.write('http:\n  hostname: 127.0.0.1:1234\n')
            with open(os.path.join(d, 'assetto', 'cfg', 'server_cfg.ini'), 'w') as f:
                f.write('[SERVER]\nNAME=%s\nUDP_PORT=%d\nHTTP_PORT=%d\n' % (name, udp, udp - 500))
        multi = os.path.join(tmp, 'multi')
        for n in range(3):
            make(os.path.join(multi, 'servers', 'SERVER_%02d' % n), 9600 + n, 'S%d' % n)
        os.makedirs(os.path.join(multi, 'servers', 'SERVER_09'))                # no config: not a server
        single = os.path.join(tmp, 'single')
        make(single, 9600, 'only')
        inside = os.path.join(multi, 'plugins', 'rac-spectator')
        os.makedirs(inside)
        assert spectator.find_acsm(inside) == multi
        assert [os.path.basename(d) for d in spectator.server_dirs(multi)] == ['SERVER_00', 'SERVER_01', 'SERVER_02']
        assert spectator.server_dirs(single) == [single]
        assert spectator.find_acsm(os.path.join(single, 'assetto')) == single
        assert spectator.server_cfg(single)['NAME'] == 'only'
        assert spectator.find_acsm(tmp) is None
        # the journal the recorder is given: made with the fields the recorder passes (one is called `server`),
        # and it hands on what it writes, in the order of journal.RECORD
        got = []
        owner = types.SimpleNamespace(mirror=types.SimpleNamespace(
            push_event=lambda folder, e: got.append(e), push_sample=lambda folder, r: got.append(r)))
        j = spectator.DirectJournal(owner, os.path.join(tmp, 'j'), 'track', '', [dict(id=0, model='m', skin='s')],
                                    session='RACE', is_race=True, start_unix=1.0, server='Name', label='x')
        j.event(5.0, 'connect', 0, driver='A', nation='')
        j.sample(6.0, 0, (1.0, 2.0, 3.0), (0.1, 0.2, 0.3), (4.0, 5.0, 6.0), 3000, 3, steer=120, gas=200, status=16,
                 client_ts=777, wheel_angle=130)
        j.close()
        assert got[0] == dict(t=5.0, type='connect', car=0, driver='A', nation='')
        with open(os.path.join(tmp, 'j', 'samples.bin'), 'rb') as f:
            stored = journal.RECORD.unpack(f.read())
        assert len(got[1]) == len(stored) and all(abs(a - b) < 1e-6 for a, b in zip(got[1], stored)), (got[1], stored)
        assert spectator.clean_delay('2.5') == 2.5 and spectator.clean_delay('-1') == 0.0
        assert spectator.clean_delay('x', 3.0) == 3.0 and spectator.clean_delay('1e9') == spectator.MAX_DELAY_S
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print('discovery: multiserver and single-server ACSM folders found from a folder inside them')


# ---- the mirror, joined the way a game joins -------------------------------------------------------
def s8(t):
    b = t.encode()
    return bytes([len(b)]) + b


async def join(port, name='Tester'):
    reader, writer = await asyncio.open_connection('127.0.0.1', port)
    hello = bytes([0x3D]) + struct.pack('<H', 202) + s8('7656') + bytes([len(name)]) + name.encode('utf-32-le') + \
        s8('') + s8('') + s8('car_a') + s8('')
    writer.write(struct.pack('<H', len(hello)) + hello)

    async def packet():
        n = struct.unpack('<H', await reader.readexactly(2))[0]
        return await reader.readexactly(n)
    return reader, writer, packet


class Udp(asyncio.DatagramProtocol):
    def __init__(self):
        self.got = []

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        self.got.append(data)
        if data[0] == 0xF9:                                         # ping -> pong with our clock
            self.transport.sendto(struct.pack('<BII', 0xF8, struct.unpack_from('<I', data, 1)[0], 5000))


async def check_mirror():
    tmp = tempfile.mkdtemp()
    try:
        base = os.path.join(tmp, 'server1')
        now = time.time()
        folder = os.path.join(base, time.strftime('%Y%m%d-%H%M%S', time.gmtime(now)) + '_track_RACE')
        cars = [dict(id=i, model='car_a' if i < 2 else 'car_b', skin='s%d' % i, team='', nation='') for i in range(4)]
        w = journal.JournalWriter(folder, 'track', 'layout', cars, session='RACE', is_race=True, start_unix=now + 30)
        w.event(now - 5, 'connect', 0, driver='Alice', nation='')
        w.event(now - 5, 'connect', 2, driver='Bob', nation='')
        w.flush()
        args = types.SimpleNamespace(live=base, journal=None, delay=0.3, label='T', info_url=None, port=0, http_port=0,
                                     bind='127.0.0.1', max_viewers=1, start_at=0.0, session_as=None)
        m = mirror.Mirror(args)
        tcp = await asyncio.start_server(m.on_tcp, '127.0.0.1', 0)
        args.port = tcp.sockets[0].getsockname()[1]
        loop = asyncio.get_running_loop()
        await loop.create_datagram_endpoint(lambda: mirror.UdpSide(m), local_addr=('127.0.0.1', args.port))
        pump = asyncio.ensure_future(m.pump())
        await asyncio.sleep(1.5)                                    # the first scan finds the journal
        assert m.journal is not None and m.count == 4

        reader, writer, packet = await join(args.port)
        ok = await asyncio.wait_for(packet(), 3)
        assert ok[0] == 0x3E
        # the viewer stands in slot 1 (the lowest without a driver) and is told the session is running
        assert m.viewers[0].car == 1 and m.viewers[0].extra == 4
        writer.write(struct.pack('<HBB', 2, 0x3F, 0))
        cl = await asyncio.wait_for(packet(), 3)
        assert cl[0] == 0x40 and cl[2] == 5                         # four slots and the viewer's extra car
        udp_t, udp = await loop.create_datagram_endpoint(Udp, remote_addr=('127.0.0.1', args.port))
        udp_t.sendto(bytes([0x4E, 1]))
        await asyncio.sleep(0.2)
        assert udp.got and udp.got[0] == bytes([0x4E])
        udp_t.sendto(bytes([0x46]) + bytes(61))                     # its first car update: it has loaded
        seen = {}
        for _ in range(40):                                         # welcome, weather, drivers, ..., standings
            try:
                p = await asyncio.wait_for(packet(), 0.5)
            except asyncio.TimeoutError:
                break
            seen.setdefault(p[0], p)
        assert 0x51 in seen and 0x78 in seen and 0x5B in seen
        # the track name carries a minimum CSP version (else CSP runs no server script), and the welcome message
        # carries the script that switches off the viewer car's collisions
        n = ok[1]
        pos = 2 + 4 * n + 3
        track = ok[pos + 1:pos + 1 + ok[pos]].decode()
        assert track == 'csp/2144/../track', track
        welcome = seen[0x51][4:].decode('utf-32-le')
        assert '\t' * 32 + '$CSP0:' in welcome
        coded = welcome.split('$CSP0:')[1]
        import zlib
        options = zlib.decompress(base64.b64decode(coded + '=' * (-len(coded) % 4))).decode()
        assert options.startswith('[SCRIPT_...]\n') and "SCRIPT = 'http://{ServerIP}:{ServerHTTPPort}/rac-mirror-viewer.lua'" \
            in options, options
        assert 'physics.disableCarCollisions(0, true)' in mirror.VIEWER_SCRIPT
        m.info = dict(track='csp/3465/../B/../asrl_mid_ohio-mid_ohio_80s')     # copied from the race server's /INFO
        assert m.track_options() == 'csp/3465/../B/../'
        m.info = dict(track='csp/1937/../x')                                    # too old to run scripts: raised
        assert m.track_options() == 'csp/2144/../'
        m.info = {}
        lap = seen[0x49]
        assert lap[1] == 0xFF and lap[7] == 5, 'standings need a row per car the game has'
        assert len(lap) == 8 + 5 * 8 + 4
        assert 0x4A not in seen, 'a session packet at join would put the viewer on the grid'

        # the recorder writes on: two cars' updates, a new driver in the viewer's own slot, a lap
        t = time.time()
        for k in range(10):
            w.sample(t + k * 0.03, 0, (1.0 + k, 2.0, 3.0), (0.1, 0.0, 0.0), (10.0, 0.0, 0.0), 3000, 3, client_ts=1000 + k * 30)
            w.sample(t + k * 0.03, 1, (5.0, 2.0, 3.0), (0.1, 0.0, 0.0), (0.0, 0.0, 0.0), 900, 1, client_ts=7000 + k * 30)
        w.event(t, 'connect', 1, driver='Carol', nation='')
        w.event(t + 0.1, 'lap', 0, lap_ms=90000, cuts=0)
        w.flush()
        await asyncio.sleep(1.5)
        cars_seen = {d[1] for d in udp.got if d[0] == 0x46}
        assert cars_seen == {0, 4}, 'slot 1 (the viewer stands in it) is shown as car 4: %s' % cars_seen
        first = [d for d in udp.got if d[0] == 0x46 and d[1] == 0][0]
        assert len(first) == 61 and struct.unpack_from('<3f', first, 9)[0] == 1.0
        assert any(d[0] == 0x57 for d in udp.got), 'race start packets carry the start time'
        more = {}
        for _ in range(20):
            try:
                p = await asyncio.wait_for(packet(), 0.3)
            except asyncio.TimeoutError:
                break
            more.setdefault(p[0], p)
        assert more[0x5A][1] == 4 and b'Carol' in more[0x5A]         # the newcomer is car 4 to this viewer
        assert more[0x49][1] == 0 and struct.unpack_from('<I', more[0x49], 2)[0] == 90000

        # a second viewer is refused (max_viewers=1) with a reason
        # the script is served on the mirror's HTTP port
        http = await asyncio.start_server(m.on_http, '127.0.0.1', 0)
        hr, hw = await asyncio.open_connection('127.0.0.1', http.sockets[0].getsockname()[1])
        hw.write(b'GET /rac-mirror-viewer.lua HTTP/1.1\r\nHost: x\r\n\r\n')
        reply = await asyncio.wait_for(hr.read(), 3)
        assert reply.startswith(b'HTTP/1.1 200') and b'text/x-lua' in reply and b'disableCarCollisions' in reply
        http.close()
        r2, w2, packet2 = await join(args.port, 'Second')
        no = await asyncio.wait_for(packet2(), 3)
        assert no[0] == 0x6F and 'full' in no[2:].decode('utf-32-le')
        w2.close()

        # the session ends: the viewer is told and disconnected, the next join is refused
        w.meta['finished_unix'] = time.time()
        w.write_session()
        w.close()
        chat = None
        try:
            while True:
                p = await asyncio.wait_for(packet(), 6)
                if p[0] == 0x47:
                    chat = p
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
            pass
        assert chat is not None and 'ended' in chat[3:].decode('utf-32-le')
        r3, w3, packet3 = await join(args.port, 'Late')
        no = await asyncio.wait_for(packet3(), 3)
        assert no[0] == 0x6F and 'No session' in no[2:].decode('utf-32-le')
        w3.close()
        udp_t.close()
        pump.cancel()
        tcp.close()
        if m.journal is not None:
            m.journal.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print('mirror: join, own slot and extra car id, standings rows, live updates, refusals, session end')


class Handing(journal.JournalWriter):
    """As spectator.DirectJournal (which needs Linux to import): hands on what it writes."""
    mirror = None

    def event(self, t, type, car, **fields):
        super().event(t, type, car, **fields)
        self.mirror.push_event(self.folder, dict(t=t, type=type, car=car, **fields))

    def sample(self, t, car, pos, rot, vel, rpm, gear, **kw):
        super().sample(t, car, pos, rot, vel, rpm, gear, **kw)
        self.mirror.push_sample(self.folder, (t, kw.get('client_ts', 0), car, gear, 127, 0, rpm, 0, 0, 0)
                                + tuple(pos) + tuple(rot) + tuple(vel) + (0.0,))


async def check_direct():
    """Direct mode with no delay: updates reach the viewer at once, although the journal's files are not
    written yet, and nothing is sent twice once they are."""
    tmp = tempfile.mkdtemp()
    try:
        base = os.path.join(tmp, 'server1')
        now = time.time()
        folder = os.path.join(base, time.strftime('%Y%m%d-%H%M%S', time.gmtime(now)) + '_track_PRACTICE')
        cars = [dict(id=i, model='car_a', skin='s', team='', nation='') for i in range(3)]
        w = Handing(folder, 'track', '', cars, session='PRACTICE', is_race=False, start_unix=now - 60)
        flushed = []
        args = types.SimpleNamespace(live=base, journal=None, delay=0.0, label='T', info_url=None, port=0, http_port=0,
                                     bind='127.0.0.1', max_viewers=5, start_at=0.0, session_as=None, direct=True,
                                     flush=lambda: (flushed.append(1), w.flush()))
        m = mirror.Mirror(args)
        Handing.mirror = m
        w.event(now - 30, 'connect', 2, driver='Early', nation='')   # before the mirror knows the journal: not
        assert m.journal is None                                    # handed over, and not yet in the file either
        tcp = await asyncio.start_server(m.on_tcp, '127.0.0.1', 0)
        args.port = tcp.sockets[0].getsockname()[1]
        loop = asyncio.get_running_loop()
        await loop.create_datagram_endpoint(lambda: mirror.UdpSide(m), local_addr=('127.0.0.1', args.port))
        pump = asyncio.ensure_future(m.pump())
        await asyncio.sleep(1.5)
        assert m.journal is not None and flushed, 'the mirror asks for a flush before it reads the state'
        assert m.drivers == {2: ('Early', '')}, m.drivers

        reader, writer, packet = await join(args.port)
        assert (await asyncio.wait_for(packet(), 3))[0] == 0x3E
        assert m.viewers[0].car == 0
        udp_t, udp = await loop.create_datagram_endpoint(Udp, remote_addr=('127.0.0.1', args.port))
        udp_t.sendto(bytes([0x4E, 0]))
        await asyncio.sleep(0.1)
        udp_t.sendto(bytes([0x46]) + bytes(61))
        await asyncio.sleep(1.3)                                    # loaded, first pong answered
        assert m.viewers[0].offset is not None
        before = len([d for d in udp.got if d[0] == 0x46])
        t = time.time()
        for k in range(5):
            w.sample(t, 2, (float(k), 0.0, 0.0), (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), 2000, 3, client_ts=500 + k)
        w.event(t, 'connect', 1, driver='Now', nation='')
        await asyncio.sleep(0.15)                                   # no flush has happened since
        got = [d for d in udp.got if d[0] == 0x46][before:]
        assert len(got) == 5 and {d[1] for d in got} == {2}, len(got)
        assert m.drivers.get(1) == ('Now', '')
        assert os.path.getsize(os.path.join(folder, 'samples.bin')) == 0, 'still only in the recorder'
        w.flush()
        await asyncio.sleep(0.5)
        assert len([d for d in udp.got if d[0] == 0x46][before:]) == 5, 'the files are not read a second time'
        m.args.delay = 1.0                                          # a delay set on the settings page holds them back
        w.sample(time.time(), 2, (9.0, 0.0, 0.0), (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), 2000, 3, client_ts=900)
        await asyncio.sleep(0.4)
        assert len([d for d in udp.got if d[0] == 0x46][before:]) == 5
        await asyncio.sleep(1.0)
        assert len([d for d in udp.got if d[0] == 0x46][before:]) == 6
        udp_t.close()
        writer.close()
        pump.cancel()
        tcp.close()
        w.close()
        m.journal.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print('direct: updates passed on at once, state read after a flush, no doubles, delay holds them back')


def main():
    test_filter()
    asyncio.run(check_miniws())
    test_discovery()
    test_page()
    test_double_start()
    test_upload_routing()
    asyncio.run(check_mirror())
    asyncio.run(check_direct())
    print('ok')


if __name__ == '__main__':
    main()
