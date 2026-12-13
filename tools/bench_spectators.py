"""Linux loopback benchmark for RAC spectator, with JSON lines on stdout.

From the checkout or installed service directory:
  python3 tools/bench_spectators.py
  python3 tools/bench_spectators.py --installed-idle
  python3 tools/bench_spectators.py --individual-idle --seconds 60

Default: a separate mirror with 12 simulated drivers at 30 Hz. Installed-idle:
test joinable empty mirrors one at a time, releasing slots if occupancy changes.
CPU is one-core percent; output bytes are received TCP/UDP game payload.
"""
import argparse
import asyncio
import configparser
import contextlib
import json
import multiprocessing
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import types
import urllib.request

HOST = '127.0.0.1'


def usage(pid):
    proc = Path('/proc') / str(pid)
    stat = (proc / 'stat').read_text().rsplit(')', 1)[1].split()
    ticks = int(stat[11]) + int(stat[12])
    rss = int((proc / 'statm').read_text().split()[1]) * os.sysconf('SC_PAGE_SIZE')
    return time.monotonic(), ticks / os.sysconf('SC_CLK_TCK'), rss


class Watcher(asyncio.DatagramProtocol):
    def __init__(self):
        self.payload = self.udp_packets = self.positions = 0
        self.hello = asyncio.Event()
        self.ready = asyncio.Event()

    def connection_made(self, transport):
        self.udp = transport

    def datagram_received(self, data, addr):
        self.payload += len(data)
        self.udp_packets += 1
        kind = data[0]
        if kind == 0x4E:
            self.hello.set()
        elif kind == 0xF9:
            self.udp.sendto(bytes([0xF8]) + data[1:5] + struct.pack('<I', int(time.monotonic()*1000) & 0xffffffff))
        elif kind == 0x57:
            self.ready.set()
        elif kind == 0x46:
            self.positions += 1

    async def drain_tcp(self, reader):
        while data := await reader.read(65536):
            self.payload += len(data)

    async def send_updates(self):
        while True:
            self.udp.sendto(b'\x46' + bytes(61))
            await asyncio.sleep(1/30)

    async def join(self, stack, port, number):
        reader, writer = await asyncio.open_connection(HOST, port)
        stack.callback(writer.close)
        name = 'RAC perf test %d' % number
        hello = b'\x3d\xca\x00\x04test' + bytes([len(name)]) + name.encode('utf-32-le') + b'\x00\x00\x00\x00'
        writer.write(struct.pack('<H', len(hello)) + hello)
        length, = struct.unpack('<H', await reader.readexactly(2))
        if (await reader.readexactly(length))[0] != 0x3e:
            raise RuntimeError('mirror refused the viewer')
        writer.write(b'\x02\x00\x3f\x00')
        self.tcp = asyncio.create_task(self.drain_tcp(reader))
        stack.callback(self.tcp.cancel)
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: self, remote_addr=(HOST, port))
        stack.callback(transport.close)
        transport.sendto(b'\x4e\x00')
        await self.hello.wait()
        updates = asyncio.create_task(self.send_updates())
        stack.callback(updates.cancel)
        await self.ready.wait()


def servers():
    with urllib.request.urlopen('http://127.0.0.1:9799/status.json', timeout=4) as response:
        return json.load(response)['servers']


async def phase(pid, port, label, cars, watchers, duration, installed):
    clients = [Watcher() for _ in range(watchers)]
    def check(expected):
        row = next(r for r in servers() if r['game_port'] == port)
        if not row['live'] or row['drivers'] or row['viewers'] != expected:
            raise RuntimeError('session or occupancy changed')

    with contextlib.ExitStack() as stack:
        if installed:
            check(0)
        for i, client in enumerate(clients):
            await asyncio.wait_for(client.join(stack, port, i + 1), 5)
        await asyncio.sleep(2)
        if installed:
            check(watchers)
        counters = [(c.payload, c.positions, c.udp_packets) for c in clients]
        start, cpu0, rss0 = usage(pid)
        while (remain := start + duration - time.monotonic()) > 0:
            await asyncio.sleep(min(3, remain))
            if installed:
                check(watchers)
        end, cpu, rss = usage(pid)
        elapsed = end - start
        rates = []
        for c, (payload, positions, packets) in zip(clients, counters):
            if c.tcp.done() or c.udp_packets == packets or (cars and c.positions == positions):
                raise RuntimeError('viewer lost its stream')
            rates.append(dict(bytes_s=round((c.payload-payload)/elapsed, 2),
                              positions_s=round((c.positions-positions)/elapsed, 2)))
        print(json.dumps(dict(label=label, cars=cars, watchers=watchers, seconds=round(elapsed, 3),
              cpu_pct_core=round(100*(cpu-cpu0)/elapsed, 3), rss_mib=[round(v/2**20, 2) for v in (rss0, rss)],
              viewers=rates)), flush=True)
    await asyncio.sleep(0.5)


async def fixture(pipe, directory, cars):
    import mirror
    import spectator
    folder = os.path.join(directory, '20000101-000000_fixture')
    args = types.SimpleNamespace(live=directory, journal=None, direct=True, delay=0, label='fixture',
        port=0, http_port=0, max_viewers=8, info_url=None, session_as=None, bind=HOST)
    m = mirror.Mirror(args)
    writer = spectator.DirectJournal(types.SimpleNamespace(mirror=m), folder, 'test', '',
        [dict(id=i, model='car_a', skin='default') for i in range(cars+1)], start_unix=time.time()-60)
    try:
        for i in range(cars):
            writer.event(time.time(), 'connect', i, driver='Driver %d' % i)
        writer.flush()
        m.scan()
        server = await asyncio.start_server(m.on_tcp, HOST, 0)
        args.port = server.sockets[0].getsockname()[1]
        await asyncio.get_running_loop().create_datagram_endpoint(lambda: mirror.UdpSide(m), local_addr=(HOST, args.port))
        pump = asyncio.create_task(m.pump())
        pipe.send(args.port)
        frame, start = 0, time.monotonic()
        async with server:
            while not pipe.poll():
                stamp = time.time()
                for i in range(cars):
                    writer.sample(stamp, i, (frame, 0, i), (0, 0, 0), (30, 0, 0), 4500, 3, client_ts=frame*1000//30)
                frame += 1
                if frame % 90 == 0:
                    writer.flush()
                await asyncio.sleep(max(0, start + frame/30 - time.monotonic()))
        pump.cancel()
    finally:
        writer.close()


def child(pipe, directory, cars):
    asyncio.run(fixture(pipe, directory, cars))


async def individual(row, root, directory, duration):
    """Measure this configuration in a fresh process with private journals and ephemeral ports."""
    import spectator
    dirs = {spectator.server_key(d, root): d for d in spectator.server_dirs(root)}
    options = types.SimpleNamespace(acsm=root, ini=configparser.ConfigParser(), port_base=0,
        journals=directory, bind=HOST, interface=spectator.default_iface(), delay=0,
        max_viewers=1, on_recorded=None)
    s = spectator.Server(0, dirs[row['key']], options, row)
    s.label = row['label']
    s.journals = os.path.join(directory, s.label)
    s.mirror_http = 0
    async def status_poll():
        while True:
            await asyncio.to_thread(s.ask_info)
            await asyncio.sleep(10)
    async def flush():
        while True:
            s.flush()
            await asyncio.sleep(0.5)
    tasks = [asyncio.create_task(status_poll()), asyncio.create_task(flush())]
    try:
        await s.apply()
        if s.error:
            raise RuntimeError(s.error)
        await asyncio.sleep(5)
        start, _, rss0 = usage(os.getpid())
        cpu0 = time.process_time()
        await asyncio.sleep(duration)
        cpu = time.process_time() - cpu0
        end, _, rss = usage(os.getpid())
        print(json.dumps(dict(label=row['label'], mode='individual', enabled=row['spectate'],
              record=row['record'], seconds=round(end-start, 3), cpu_pct_core=round(100*cpu/(end-start), 3),
              rss_mib=[round(v/2**20, 2) for v in (rss0, rss)], recorder=bool(s.recorder),
              session=bool(s.mirror and s.mirror.journal and not s.mirror.server_down))), flush=True)
    finally:
        for task in tasks:
            task.cancel()
        await s.stop_mirror()
        await s.stop_recorder()


def individual_child(row, root, directory, duration):
    asyncio.run(individual(row, root, directory, duration))


async def per_server(args):
    import spectator
    root = spectator.find_acsm(os.getcwd())
    if not root:
        raise RuntimeError('run from the installed spectator directory inside ACSM')
    rows = servers()
    ctx = multiprocessing.get_context('fork')
    with tempfile.TemporaryDirectory(prefix='rac-individual-perf-') as directory:
        children = []
        try:
            if any(r['viewers'] or r['drivers'] for r in rows):
                raise RuntimeError('idle measurement requires empty servers')
            for row in rows:
                p = ctx.Process(target=individual_child,
                                args=(row, root, os.path.join(directory, row['key']), args.seconds))
                p.start()
                children.append(p)
            while any(p.is_alive() for p in children):
                await asyncio.sleep(2)
                if any(r['viewers'] or r['drivers'] for r in servers()):
                    raise RuntimeError('occupancy changed; discard this idle run')
            if any(p.exitcode for p in children):
                raise RuntimeError('a per-server measurement failed')
        finally:
            for p in children:
                if p.is_alive():
                    p.terminate()
                p.join()


async def main(args):
    sys.path.insert(0, os.getcwd())
    if args.individual_idle:
        await per_server(args)
        return
    if args.installed_idle:
        pid = int(subprocess.check_output(['systemctl', 'show', 'rac-spectator', '-p', 'MainPID', '--value']))
        for row in servers():
            if row['live'] and not (row['drivers'] or row['viewers']):
                try:
                    for n in (0, 1, 4, 0):
                        await phase(pid, row['game_port'], row['label'], 0, n, args.seconds, True)
                except (RuntimeError, OSError, asyncio.TimeoutError) as e:
                    print(json.dumps(dict(label=row['label'], skipped=str(e))), flush=True)
        return
    with tempfile.TemporaryDirectory(prefix='rac-perf-') as directory:
        ctx = multiprocessing.get_context('fork')
        parent, remote = ctx.Pipe()
        p = ctx.Process(target=child, args=(remote, directory, args.cars))
        p.start()
        remote.close()
        try:
            if not parent.poll(15):
                raise RuntimeError('fixture did not start')
            port = parent.recv()
            for n in (0, 1, 4, 8, 4, 1, 0):
                await phase(p.pid, port, 'isolated', args.cars, n, args.seconds, False)
        finally:
            if p.is_alive():
                parent.send('stop')
            p.join(3)
            if p.is_alive():
                p.terminate()
                p.join()
            parent.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--installed-idle', action='store_true')
    mode.add_argument('--individual-idle', action='store_true')
    parser.add_argument('--seconds', type=int, default=15, choices=range(5, 121), metavar='5..120')
    parser.add_argument('--cars', type=int, default=12, choices=range(1, 33), metavar='1..32')
    asyncio.run(main(parser.parse_args()))
