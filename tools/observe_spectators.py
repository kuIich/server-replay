"""Read-only Linux sampler for rac-spectator. Prints one JSON record per window.

Run on the server: sudo python3 observe_spectators.py --seconds 60 --windows 5
Uses systemd, tcpdump and the public status endpoint. Counts outgoing IPv4
game traffic on the selected Ethernet interface, including TCP retransmissions.
"""
import argparse
import collections
import datetime
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import threading
import time
import urllib.request


def status(url):
    with urllib.request.urlopen(url, timeout=4) as response:
        return json.load(response)['servers']


def process_stats(pid):
    proc = Path('/proc') / str(pid)
    fields = (proc / 'stat').read_text().rsplit(')', 1)[1].split()
    rss = int((proc / 'statm').read_text().split()[1]) * os.sysconf('SC_PAGE_SIZE')
    return (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK'), rss


def packets(pipe, ports, counts, peers, bounds):
    header = pipe.read(24)
    magic = {b'\xd4\xc3\xb2\xa1': '<', b'\xa1\xb2\xc3\xd4': '>'}
    order = magic[header[:4]]
    if struct.unpack_from(order + 'I', header, 20)[0] != 1:
        raise ValueError('select an Ethernet interface')
    record = struct.Struct(order + 'IIII')
    while header := pipe.read(16):
        sec, us, cap, _ = record.unpack(header)
        data = pipe.read(cap)
        window = int((sec + us / 1e6 - bounds[0]) // bounds[1])
        if window < 0 or window >= len(counts):
            continue
        ip = 14
        if data[12:14] != b'\x08\x00' or len(data) < ip + 20:
            continue
        transport = ip + 4 * (data[ip] & 15)
        size = struct.unpack_from('!H', data, ip + 2)[0]
        port = struct.unpack_from('!H', data, transport)[0]
        if port not in ports:
            continue
        proto = data[ip + 9]
        header_len = 8 if proto == 17 else 4 * (data[transport + 12] >> 4)
        c = counts[window][port]
        c['packets'] += 1
        c['ip_bytes'] += size
        c['payload_bytes'] += size - (transport - ip) - header_len
        if proto == 17:
            key = (data[ip+16:ip+20], data[transport+2:transport+4])
            peer = peers[window][port][key]
            peer['udp_ip_bytes'] += size
            peer['udp_payload_bytes'] += size - (transport - ip) - 8
            if data[transport+8:transport+9] == b'\x46':
                peer['position_packets'] += 1


def sample(args, rows):
    ports = {s['game_port'] for s in rows}
    pid = int(subprocess.check_output(['systemctl', 'show', 'rac-spectator', '-p', 'MainPID', '--value']))
    filters = 'ip and (tcp or udp) and (' + ' or '.join('src port %d' % p for p in sorted(ports)) + ')'
    cmd = ['tcpdump', '-p', '-i', args.iface, '-Q', 'out', '-s', '128', '-U', '-w', '-', filters]
    counts = [collections.defaultdict(collections.Counter) for _ in range(args.windows)]
    peers = [collections.defaultdict(lambda: collections.defaultdict(collections.Counter)) for _ in counts]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as cap:
        try:
            startup = cap.stderr.readline().decode().strip()
            if 'listening on' not in startup:
                raise RuntimeError(startup)
            start = time.time()
            errors = []
            def capture():
                try:
                    packets(cap.stdout, ports, counts, peers, (start, args.seconds))
                except Exception as exc:
                    errors.append(exc)
            reader = threading.Thread(target=capture)
            reader.start()
            previous_time = time.monotonic()
            previous_cpu, previous_rss = process_stats(pid)
            results = []
            for i in range(args.windows):
                start_rows = rows
                occupancy = {s['label']: set() for s in rows}
                deadline = start + (i + 1) * args.seconds
                while True:
                    for s in rows:
                        occupancy[s['label']].add((s['drivers'], s['viewers'], s['live']))
                    if time.time() >= deadline:
                        break
                    time.sleep(min(2, max(0, deadline - time.time())))
                    rows = status(args.status)
                cpu, rss = process_stats(pid)
                now = time.monotonic()
                results.append(dict(utc=datetime.datetime.fromtimestamp(deadline - args.seconds,
                    datetime.timezone.utc).isoformat(), seconds=args.seconds, pid=pid,
                    cpu_pct_core=round(100 * (cpu - previous_cpu) / (now - previous_time), 3),
                    rss_mib=[round(x / 2**20, 2) for x in (previous_rss, rss)],
                    servers=[dict(label=s['label'], game_port=s['game_port'], enabled=s['spectate'],
                        states=sorted(occupancy[s['label']])) for s in start_rows]))
                previous_cpu, previous_rss, previous_time = cpu, rss, now
            time.sleep(1.2)  # allow the kernel capture buffer to deliver the final window
        finally:
            if cap.poll() is None:
                cap.send_signal(signal.SIGINT)
            cap.wait(timeout=5)
        reader.join()
        stats = cap.stderr.read().decode().strip()
        if errors or cap.returncode or '0 packets dropped by kernel' not in stats.splitlines():
            raise RuntimeError((errors, stats))
    for result, count, destinations in zip(results, counts, peers):
        for server in result['servers']:
            c = count[server['game_port']]
            server.update({k: c[k] for k in ('packets', 'ip_bytes', 'payload_bytes')})
            server['watcher_udp'] = [dict(p) for p in destinations[server['game_port']].values()
                                     if p['position_packets']]
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=int, default=60)
    parser.add_argument('--windows', type=int, default=1)
    parser.add_argument('--iface', default='eth0')
    parser.add_argument('--wait-hours', type=float, default=0,
                        help='observe enabled mirrors as drivers and viewers appear, up to this many hours')
    parser.add_argument('--status', default='http://127.0.0.1:9799/status.json')
    args = parser.parse_args()
    if min(args.seconds, args.windows) < 1 or args.wait_hours < 0:
        parser.error('windows and seconds must be positive, wait-hours must be nonnegative')
    expires = time.monotonic() + args.wait_hours * 3600
    measured = set()
    while True:
        try:
            rows = status(args.status)
            enabled = {s['label'] for s in rows if s['spectate']}
            active = {s['label'] for s in rows if s['live'] and s['drivers'] and s['viewers']}
            if not args.wait_hours or active - measured:
                for result in sample(args, rows):
                    print(json.dumps(result), flush=True)
                    for s in result['servers']:
                        if len(s['states']) == 1:
                            drivers, viewers, live = s['states'][0]
                            if live and drivers and viewers and len(s['watcher_udp']) == viewers:
                                measured.add(s['label'])
                if not args.wait_hours or (enabled and enabled <= measured):
                    return
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            if not args.wait_hours:
                raise
            print(json.dumps(dict(sample_error=str(exc))), flush=True)
        if time.monotonic() >= expires:
            print(json.dumps(dict(expired=True, measured=sorted(measured))), flush=True)
            return
        time.sleep(15)


if __name__ == '__main__':
    main()
