#!/usr/bin/env python3
"""Packs a journal for calibration work on another machine, with the drivers made anonymous.

    calibration_bundle.py <journal folder> <out.zip> [--keep-names]

What goes in:
- session.json, with the entry list's team names emptied;
- samples.bin and detail.bin (if any) as they are: car slots, positions, inputs, wheels; no names;
- events.jsonl with every driver name replaced by "Driver 1", "Driver 2", ... (the same name gets the same
  number in every event), team names emptied and Steam IDs (guid) dropped;
- the websocket's car updates (from raw.jsonl, when the recorder ran with --dump) as
  websocket-car-updates.jsonl, with only the fields in WS_FIELDS (no names, no ping).
Chat and every other raw message are left out. The car slots, models, skins, track, server name and
the times stay: anyone who was in that session can still tell who was who from them.

--keep-names keeps the driver and team names (for the club's own use only), Steam IDs are still dropped.
"""
import argparse
import io
import json
import os
import zipfile

WS_FIELDS = ('CarID', 'Pos', 'Rotation', 'Velocity', 'EngineRPM', 'Gear', 'SteerAngle', 'StatusBytes',
             'NormalisedSplinePos', 'IsInPits')


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('journal')
    p.add_argument('out')
    p.add_argument('--keep-names', action='store_true')
    args = p.parse_args()
    j, out = args.journal, args.out
    names = {}

    def anon(name):
        if args.keep_names or not name:
            return name
        return names.setdefault(name, 'Driver %d' % (len(names) + 1))

    with open(os.path.join(j, 'session.json'), encoding='utf8') as f:
        meta = json.load(f)
    if not args.keep_names:
        meta['cars'] = [dict(c, team='') for c in meta.get('cars', [])]
    ev = io.StringIO()
    with open(os.path.join(j, 'events.jsonl'), encoding='utf8') as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            e.pop('guid', None)
            if 'driver' in e:
                e['driver'] = anon(e['driver'])
            if 'team' in e and not args.keep_names:
                e['team'] = ''
            ev.write(json.dumps(e, ensure_ascii=False) + '\n')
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
                if m.get('EventType') == 53 and isinstance(m.get('Message'), dict):
                    keep = {k: m['Message'][k] for k in WS_FIELDS if k in m['Message']}
                    ws.write(json.dumps(dict(t=float(t), **keep)) + '\n')
    tmp = out + '.tmp'
    with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('journal/session.json', json.dumps(meta, indent=1, ensure_ascii=False))
        for name in ('samples.bin', 'detail.bin'):
            path = os.path.join(j, name)
            if os.path.isfile(path):
                z.write(path, 'journal/' + name)
        z.writestr('journal/events.jsonl', ev.getvalue())
        if ws.tell():
            z.writestr('journal/websocket-car-updates.jsonl', ws.getvalue())
    os.chmod(tmp, 0o644)
    os.replace(tmp, out)
    print('%s: %.1f MB, %s' % (out, os.path.getsize(out) / 1e6,
                               'names kept' if args.keep_names else '%d drivers made anonymous' % len(names)))


if __name__ == '__main__':
    main()
