"""csp_handshake.py <pcap>: rebuild server->client TCP streams and decode any $CSP0: extra-options block."""
import base64, collections, re, struct, sys, zlib
streams = collections.defaultdict(dict)
with open(sys.argv[1], 'rb') as f:
    gh = f.read(24)
    while True:
        h = f.read(16)
        if len(h) < 16: break
        _, _, caplen, _ = struct.unpack('<IIII', h)
        d = f.read(caplen)
        off = 14
        ip = d[off:]
        if len(ip) < 20 or ip[9] != 6: continue
        ihl = (ip[0] & 15) * 4
        tcp = ip[ihl:]
        sp, dp, seq = struct.unpack('>HHI', tcp[:8])
        doff = (tcp[12] >> 4) * 4
        payload = tcp[doff:]
        if payload:
            dst = '%d.%d.%d.%d:%d' % (*ip[16:20], dp)
            streams[dst][seq] = payload
for dst, segs in streams.items():
    data = b''.join(segs[k] for k in sorted(segs))
    print('stream to', dst, len(data), 'bytes')
    # the AC handshake sends strings as UTF-32: turn every such run into 8-bit text first
    data = re.sub(rb'(?:[\x09\x0a\x0d -~]\x00\x00\x00){4,}', lambda m: m.group().decode('utf-32-le').encode(), data)
    for m in re.finditer(rb'\$CSP0:([A-Za-z0-9+/=_\-]+)', data):
        b = m.group(1)
        print('  $CSP0 block, %d chars' % len(b))
        raw = None
        for dec in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                raw = dec(b + b'=' * (-len(b) % 4)); break
            except Exception:
                pass
        if raw is None:
            print('  could not base64-decode'); continue
        for wbits in (15, -15, 31):
            try:
                txt = zlib.decompress(raw, wbits).decode('utf8', 'replace'); break
            except Exception:
                txt = None
        if txt is None:
            txt = raw.decode('utf8', 'replace')
        print('  ---- decoded ----')
        print(txt)
    if b'$CSP0' not in data:
        i = data.find(b'SCRIPT')
        print('  no $CSP0 block; "SCRIPT" at', i)
