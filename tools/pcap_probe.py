"""pcap_probe.py <pcap> <port> [raw.jsonl]: what arrives on the game port, and does the stock car-update layout fit."""
import collections, json, struct, sys

def packets(path):
    with open(path, 'rb') as f:
        gh = f.read(24)
        if len(gh) < 24: return
        magic = struct.unpack('<I', gh[:4])[0]
        ns = magic == 0xa1b23c4d
        link = struct.unpack('<I', gh[20:24])[0]
        while True:
            h = f.read(16)
            if len(h) < 16: return
            sec, frac, caplen, _ = struct.unpack('<IIII', h)
            d = f.read(caplen)
            if len(d) < caplen: return
            t = sec + frac / (1e9 if ns else 1e6)
            off = 14 if link == 1 else 16 if link == 113 else None
            if off is None: raise SystemExit('linktype %d' % link)
            if link == 1 and d[12:14] == b'\x81\x00': off = 18
            ip = d[off:]
            if len(ip) < 20 or ip[0] >> 4 != 4: continue
            ihl = (ip[0] & 15) * 4
            proto = ip[9]
            src, dst = ip[12:16], ip[16:20]
            if proto == 17 and len(ip) >= ihl + 8:
                sp, dp, ln = struct.unpack('>HHH', ip[ihl:ihl + 6])
                yield t, 'udp', '.'.join(map(str, src)), sp, '.'.join(map(str, dst)), dp, ip[ihl + 8:ihl + ln]
            elif proto == 6 and len(ip) >= ihl + 20:
                sp, dp = struct.unpack('>HH', ip[ihl:ihl + 4])
                doff = (ip[ihl + 12] >> 4) * 4
                yield t, 'tcp', '.'.join(map(str, src)), sp, '.'.join(map(str, dst)), dp, ip[ihl + doff:]

STOCK = struct.Struct('<BBI3f3f3f4BBBHBIhB')    # id, seq, ts, pos, rot, vel, tyre w x4, steer, wheel angle, rpm, gear, status, perf delta, gas
port = int(sys.argv[2])
inb = collections.Counter(); outb = collections.Counter(); first = {}; upd = collections.defaultdict(list)
tcp_in = []
for t, proto, src, sp, dst, dp, data in packets(sys.argv[1]):
    if proto == 'tcp':
        if dp == port and data and len(tcp_in) < 12: tcp_in.append((t, src, sp, data[:160]))
        continue
    if not data: continue
    if dp == port:
        k = (data[0], len(data)); inb[k] += 1; first.setdefault(('in',) + k, data)
        if data[0] == 0x46 and len(data) >= STOCK.size: upd[(src, sp)].append((t, data))
    elif sp == port:
        k = (data[0], len(data)); outb[k] += 1; first.setdefault(('out',) + k, data)
print('inbound UDP (id, length): count'); [print('  0x%02x len %3d: %d' % (k[0], k[1], n)) for k, n in inb.most_common(15)]
print('outbound UDP (id, length): count'); [print('  0x%02x len %3d: %d' % (k[0], k[1], n)) for k, n in outb.most_common(15)]
for k, d in list(first.items())[:14]:
    print(k[0], '0x%02x' % k[1], k[2], d[:96].hex())
for (src, sp), lst in upd.items():
    dur = lst[-1][0] - lst[0][0]
    print('client %s:%d: %d car updates over %.1f s = %.1f/s, lengths %s' % (src, sp, len(lst), dur, len(lst) / max(dur, 1e-9),
          dict(collections.Counter(len(d) for _, d in lst))))
    for i in (0, len(lst) // 3, len(lst) // 2, 2 * len(lst) // 3, len(lst) - 1):
        t, d = lst[i]
        v = STOCK.unpack_from(d)
        print('  t=%.3f seq=%3d ts=%d pos=(%.1f %.1f %.1f) rot=(%.3f %.3f %.3f) vel=(%.1f %.1f %.1f) tyre=%s steer=%d wa=%d rpm=%d gear=%d status=0x%x pd=%d gas=%d extra=%s' % (
            t, v[1], v[2], *v[3:12], v[12:16], v[16], v[17], v[18], v[19], v[20], v[21], v[22], d[STOCK.size:].hex()))
    ts = [STOCK.unpack_from(d)[2] for _, d in lst]
    dts = collections.Counter(b - a for a, b in zip(ts, ts[1:]))
    print('  sender timestamp steps (ms):', dts.most_common(6))
print('first inbound TCP payloads:')
for t, src, sp, d in tcp_in: print('  %.3f %s:%d %s' % (t, src, sp, d.hex()))
if len(sys.argv) > 3:
    n = 0
    for line in open(sys.argv[3], encoding='utf8'):
        t, _, raw = line.partition(' ')
        m = json.loads(raw)
        if m.get('EventType') == 53 and n < 4: print('websocket 53 at', t, raw.strip()[:600]); n += 1
        elif m.get('EventType') in (51, 73, 58) and n < 8: print('websocket', m['EventType'], raw.strip()[:400])
