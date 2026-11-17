#!/usr/bin/env python3
"""Packs a journal for the PC session's calibration work, without personal data.

    calibration_bundle.py <journal folder> <out.zip>

Includes session.json, samples.bin, detail.bin (if any), events.jsonl without Steam IDs, and the
websocket's car updates (from raw.jsonl, when the recorder ran with --dump) as
websocket-car-updates.jsonl. Chat and every other raw message are left out.
"""
import io
import json
import os
import sys
import zipfile


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    j, out = sys.argv[1], sys.argv[2]
    ev = io.StringIO()
    with open(os.path.join(j, 'events.jsonl'), encoding='utf8') as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            e.pop('guid', None)
            ev.write(json.dumps(e) + '\n')
    ws = io.StringIO()
    raw = os.path.join(j, 'raw.jsonl')
    if os.path.isfile(raw):
        with open(raw, encoding='utf8') as f:
            for line in f:
                t, _, body = line.partition(' ')
                try:
                    m = json.loads(body)
                except ValueError:
                    continue
                if m.get('EventType') == 53:
                    ws.write(json.dumps(dict(t=float(t), **m['Message'])) + '\n')
    tmp = out + '.tmp'
    with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as z:
        for name in ('session.json', 'samples.bin', 'detail.bin'):
            p = os.path.join(j, name)
            if os.path.isfile(p):
                z.write(p, 'journal/' + name)
        z.writestr('journal/events.jsonl', ev.getvalue())
        if ws.tell():
            z.writestr('journal/websocket-car-updates.jsonl', ws.getvalue())
    os.chmod(tmp, 0o644)
    os.replace(tmp, out)
    print('%s: %.1f MB' % (out, os.path.getsize(out) / 1e6))


if __name__ == '__main__':
    main()
