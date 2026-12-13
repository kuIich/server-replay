"""Exercise the publisher through Server.start_mirror and a real TLS and game connection."""
import asyncio
import configparser
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import relay
import spectator
from test_spectator import join, Udp


async def until(condition):
    async def poll():
        while not condition():
            await asyncio.sleep(0.025)
    await asyncio.wait_for(poll(), 6)


def game_port():
    for _ in range(50):
        with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp, socket.socket() as http:
            tcp.bind(('127.0.0.1', 0))
            port = tcp.getsockname()[1]
            if port < 65455:
                try:
                    udp.bind(('127.0.0.1', port))
                    http.bind(('127.0.0.1', port+80))
                    return port
                except OSError:
                    pass
    raise RuntimeError('no free port pair')


async def check(folder, cert, key):
    active = set()
    loop = asyncio.get_running_loop()
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    config = SimpleNamespace(bind='127.0.0.1', base=game_port(), token='a'*40, folder=folder)
    connections = []
    async def accept(reader, writer):
        connections.append(writer)
        await relay.accept(reader, writer, config, active)
    service = await asyncio.start_server(accept, config.bind, 0, ssl=tls)
    port = service.sockets[0].getsockname()[1]
    ini = configparser.ConfigParser()
    assert relay.publisher_options(ini) is None
    ini['relay'] = dict(enabled='yes', host=config.bind, public_host='watch.example', port=str(port),
                        token=config.token, ca_file=str(cert))
    target = relay.publisher_options(ini)
    opts = SimpleNamespace(acsm=folder, ini=ini, port_base=config.base, journals=folder, data=folder,
                           bind=config.bind, relay=target, max_viewers=3, admin_password='test', delay=0.15)
    sp = spectator.Spectator(opts)
    s = spectator.Server(0, folder, opts, None)
    sp.servers = [s]
    s.http_port = 0
    s.info = dict(clients=1, maxclients=2, session=0, sessiontypes=[3])
    def status():
        return sp.status('race.example')['servers'][0]
    j = spectator.DirectJournal(s, os.path.join(s.journals, '20261201-120000_test_RACE'), 'track', '',
                                [dict(id=0, model='car_a', skin='red')], start_unix=time.time()-20)
    j.event(time.time()-5, 'connect', 0, driver='Alice')
    j.event(time.time()-3, 'lap', 0, lap_ms=60000)
    j.flush()
    async with service:
        reader, writer = await asyncio.open_connection(config.bind, port, ssl=target.tls)
        writer.write(relay.frame(b'H', dict(protocol=1, index=0, token='wrong')))
        assert await asyncio.wait_for(reader.read(), 2) == b''
        assert not active
        writer.close()
        # Before the token is checked, the relay reads no more than a hello's worth.
        reader, writer = await asyncio.open_connection(config.bind, port, ssl=target.tls)
        writer.write(relay.HEADER.pack(b'H', relay.MAX_HELLO + 1) + bytes(relay.MAX_HELLO + 1))
        assert await asyncio.wait_for(reader.read(), 2) == b''
        writer.close()
        await s.start_mirror()
        try:
            await until(lambda: status()['live'])
            assert status()['card']['watch'].endswith('ip=watch.example&httpPort=%d' % (config.base+80))
            reader, writer = await asyncio.open_connection(config.bind, config.base+80)
            writer.write(b'GET /INFO HTTP/1.0\r\n\r\n')
            info = json.loads((await reader.read()).split(b'\r\n\r\n')[1])
            assert info['clients'] == 1 and info['track'].endswith('track')
            writer.close()
            reader, writer, packet = await join(config.base)
            assert (await packet())[0] == 0x3e
            udp, protocol = await loop.create_datagram_endpoint(Udp, remote_addr=(config.bind, config.base))
            try:
                udp.sendto(bytes([0x4e, 0]))
                await until(lambda: protocol.got)
                udp.sendto(b'\x46' + bytes(61))
                await until(lambda: status()['viewers'] == 1)
                await until(lambda: any(p[0] == 0x57 for p in protocol.got))
                def positions():
                    return [p for p in protocol.got if p[0] == 0x46]
                j.sample(time.time(), 0, (1,2,3), (0,0,0), (30,0,0), 6000, 3)
                await asyncio.sleep(0.06)
                assert not positions(), 'configured delay was bypassed'
                await until(positions)
                assert len(positions()) == 1 and positions()[0][1] == 1
                # A second game joins on the same IP and receives the same single input sample.
                _, second_writer, second_packet = await join(config.base, 'Second')
                assert (await second_packet())[0] == 0x3e
                second_udp, second = await loop.create_datagram_endpoint(Udp, remote_addr=(config.bind, config.base))
                try:
                    second_udp.sendto(bytes([0x4e, 0]))
                    await until(lambda: second.got)
                    second_udp.sendto(b'\x46' + bytes(61))
                    await until(lambda: any(p[0] == 0x57 for p in second.got))
                    await until(lambda: status()['viewers'] == 2)
                    j.sample(time.time(), 0, (7,8,9), (0,0,0), (30,0,0), 6600, 4)
                    await until(lambda: len(positions()) == 2 and any(p[0] == 0x46 for p in second.got))
                    other = next(p for p in second.got if p[0] == 0x46)
                    assert positions()[-1][9:] == other[9:]
                finally:
                    second_udp.close()
                    second_writer.close()
                await until(lambda: status()['viewers'] == 1)
                # The race server stops answering /INFO: like a local mirror, the relay refuses new viewers and
                # keeps the one watching, which goes on getting the session.
                generation = s.mirror.generation
                s.mirror.server_down = True
                await asyncio.sleep(0.5)
                _, refused_writer, refused = await join(config.base, 'Late')
                assert (await asyncio.wait_for(refused(), 3))[0] == 0x6F, 'joined while the race server was down'
                refused_writer.close()
                assert s.mirror.generation == generation and status()['viewers'] == 1
                seen = len(positions())
                j.sample(time.time(), 0, (4,5,6), (0,0,0), (30,0,0), 6200, 3)
                await until(lambda: len(positions()) > seen)
                s.mirror.server_down = False
                await until(lambda: status()['live'])
                j.event(time.time(), 'disconnect', 0)
                while (await asyncio.wait_for(packet(), 3))[0] != 0x4d:
                    pass
                connections[-1].close()
                await until(lambda: not status()['live'])
                assert status()['viewers'] == 0 and status()['card']['watch'] is None
                await until(lambda: status()['live'])
                assert len(connections) >= 3 and status()['drivers'] == 0
            finally:
                udp.close()
                writer.close()
        finally:
            await s.stop_mirror()
            j.close()
        await until(lambda: not active)


if __name__ == '__main__':
    openssl = shutil.which('openssl') or os.environ.get('OPENSSL')
    if not openssl:
        print('OpenSSL required to generate a temporary relay test certificate')
        sys.exit(0)
    with tempfile.TemporaryDirectory() as tmp:
        cert, key = Path(tmp)/'test.crt', Path(tmp)/'test.key'
        subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=localhost', '-addext', 'subjectAltName=IP:127.0.0.1',
                        '-keyout', str(key), '-out', str(cert)], check=True, stderr=subprocess.PIPE)
        asyncio.run(asyncio.wait_for(check(tmp, cert, key), 24))
        print('TLS, auth, session snapshot, delay, UDP, events, viewer counts and reconnection passed')
