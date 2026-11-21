#!/usr/bin/env python3
"""What each game client sends to and receives from a race server, per second, from packet headers only
(tcpdump with a short snap length; nothing but these totals is kept).

    traffic_sample.py <game port> [seconds] [--out file]      (root; e.g. 9600 for RAC1)

Prints one line per client address with UDP and TCP bytes per second each way (IP and UDP/TCP headers
included) and packets per second, then the totals. Clients that only ping the server's lobby port
(well under 100 B/s) are summed into one line.
"""
import argparse
import collections
import re
import subprocess
import sys
import time


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('port', type=int)
    p.add_argument('seconds', type=int, nargs='?', default=120)
    p.add_argument('--iface', default='eth0')
    p.add_argument('--out')
    a = p.parse_args()
    cmd = ['timeout', str(a.seconds), 'tcpdump', '-i', a.iface, '-nn', '-q', '-s', '80', 'port %d' % a.port]
    started = time.time()
    lines = subprocess.run(cmd, capture_output=True, text=True).stdout.splitlines()
    secs = max(1.0, time.time() - started)
    bytes_, pkts = collections.Counter(), collections.Counter()
    pat = re.compile(r'IP ([\d.]+)\.(\d+) > ([\d.]+)\.(\d+): (UDP|tcp), length (\d+)')
    for line in lines:
        m = pat.search(line)
        if not m:
            continue
        sip, sport, dip, dport, proto, length = m.groups()
        size = int(length) + (28 if proto == 'UDP' else 40)
        up = int(dport) == a.port
        key = (sip if up else dip, proto.upper(), 'up' if up else 'down')
        bytes_[key] += size
        pkts[key] += 1
    clients = sorted({k[0] for k in bytes_})
    out = ['%s UTC, port %d, %.0f s' % (time.strftime('%Y-%m-%d %H:%M', time.gmtime(started)), a.port, secs),
           'client           up B/s  up pkt/s  down B/s  down pkt/s  (UDP+TCP)']
    idle = [0.0, 0.0, 0]
    tot = [0.0, 0.0]
    for c in clients:
        up = sum(v for k, v in bytes_.items() if k[0] == c and k[2] == 'up') / secs
        down = sum(v for k, v in bytes_.items() if k[0] == c and k[2] == 'down') / secs
        upp = sum(v for k, v in pkts.items() if k[0] == c and k[2] == 'up') / secs
        downp = sum(v for k, v in pkts.items() if k[0] == c and k[2] == 'down') / secs
        tot[0] += up
        tot[1] += down
        if up + down < 100:
            idle[0] += up
            idle[1] += down
            idle[2] += 1
            continue
        out.append('%-15s %8.0f %9.1f %9.0f %11.1f' % (c, up, upp, down, downp))
    out.append('%d lobby pings: %.0f up, %.0f down' % (idle[2], idle[0], idle[1]))
    out.append('total: %.0f B/s up, %.0f B/s down' % tuple(tot))
    text = '\n'.join(out) + '\n'
    if a.out:
        with open(a.out, 'w') as f:
            f.write(text)
    sys.stdout.write(text)


if __name__ == '__main__':
    main()
