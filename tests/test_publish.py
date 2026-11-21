"""Checks the replay page (publish.build_index): one row per file, newest first by the file's own start.

    python tests/test_publish.py          (standard library only)

The case from 21 Nov 2026: a practice that started on 16 Nov ran until 21 Nov, and its hourly files sat
under 16 Nov on the page, below newer sessions.
"""
import calendar
import json
import os
import re
import sys
import tempfile
import time
import types

WEB = tempfile.mkdtemp()
os.environ['RAC_REPLAY_WEB'] = WEB
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.modules.setdefault('fcntl', types.ModuleType('fcntl'))   # publish.py locks with it on the server only
import publish  # noqa: E402


def utc(s):
    return calendar.timegm(time.strptime(s, '%Y-%m-%d %H:%M'))


def stamp(s):
    return time.strftime('%Y%m%d-%H%M%S', time.gmtime(utc(s)))


def session(label, folder, kind, start, files, drivers, parts=None):
    d = os.path.join(WEB, label, folder)
    os.makedirs(d)
    names = []
    for when, size in files:
        name = '%s_%s_track_%s.acreplay.zip' % (label, kind, stamp(when)) if not when.startswith('clip') else \
            '%s_%s_track_clip_%s.acreplay.zip' % (label, kind, stamp(when[5:]))
        with open(os.path.join(d, name), 'wb') as f:
            f.write(b'x' * size)
        names.append(name)
    info = dict(label=label, track='track', layout='', session=kind, start_unix=utc(start), drivers=drivers)
    if parts is not None:
        info['parts'] = {names[i]: p for i, p in parts.items()}
    with open(os.path.join(d, 'info.json'), 'w') as f:
        json.dump(info, f)
    return names


def main():
    # published before files carried their own drivers: shows the session's list
    session('RAC5', '20261116-1400_RACE', 'RACE', '2026-11-16 14:00', [('2026-11-16 14:00', 10)], ['Old'])
    # a practice from 16 Nov whose files are from 21 Nov; the 12:00 hour had nobody in it
    session('RAC1', '20261116-1424_PRACTICE', 'PRACTICE', '2026-11-16 14:24',
            [('2026-11-21 10:00', 10), ('2026-11-21 11:00', 10), ('2026-11-21 12:00', 10)], ['A', 'B', 'C'],
            parts={0: dict(start_unix=utc('2026-11-21 10:00'), end_unix=utc('2026-11-21 11:00') + 30, drivers=['A']),
                   1: dict(start_unix=utc('2026-11-21 11:00'), end_unix=utc('2026-11-21 12:00') + 30, drivers=['B', 'C']),
                   2: dict(start_unix=utc('2026-11-21 12:00'), end_unix=utc('2026-11-21 13:00'), drivers=[])})
    session('RAC1', '20261121-1800_QUALIFY', 'QUALIFY', '2026-11-21 18:00',
            [('2026-11-21 18:00', 10), ('2026-11-21 19:00', 10), ('clip 2026-11-21 18:30', 10)], ['A', 'B'],
            parts={0: dict(start_unix=utc('2026-11-21 18:00'), end_unix=utc('2026-11-21 19:00') + 30, drivers=['A', 'B']),
                   1: dict(start_unix=utc('2026-11-21 19:00'), end_unix=utc('2026-11-21 19:03'), drivers=['B'])})
    session('RAC1', '20261121-1934_RACE', 'RACE', '2026-11-21 19:34', [('2026-11-21 19:33', 10)], ['A', 'B'],
            parts={0: dict(start_unix=utc('2026-11-21 19:33'), end_unix=utc('2026-11-21 20:03') + 21, drivers=['A', 'B'])})

    publish.build_index()
    page = open(os.path.join(WEB, 'index.html'), encoding='utf8').read()
    rows = re.findall(r'<tr><td>(.*?)</td><td>(.*?)</td><td>(.*?)</td><td>.*?</td><td>(.*?)</td><td>', page)
    got = [(when, server, sess, drivers) for when, server, sess, drivers in rows]
    want = [
        ('2026-11-21 19:33&ndash;20:03 UTC', 'RAC1', 'RACE', 'A, B'),
        ('2026-11-21 19:00&ndash;19:03 UTC', 'RAC1', 'QUALIFY (part 2 of 2)', 'B'),
        ('2026-11-21 18:30 UTC', 'RAC1', 'QUALIFY (clip)', 'A, B'),               # no file details: start only
        ('2026-11-21 18:00&ndash;19:00 UTC', 'RAC1', 'QUALIFY (part 1 of 2)', 'A, B'),
        ('2026-11-21 11:00&ndash;12:00 UTC', 'RAC1', 'PRACTICE (part 2 of 3)', 'B, C'),
        ('2026-11-21 10:00&ndash;11:00 UTC', 'RAC1', 'PRACTICE (part 1 of 3)', 'A'),
        ('2026-11-16 14:00 UTC', 'RAC5', 'RACE', 'Old'),                          # published before: start only
    ]
    for g, w in zip(got, want):
        print('  ', g, '' if g == w else '  <- expected %s' % (w,))
    assert got == want, 'page rows differ'
    assert 'part 3 of 3' not in page, 'the empty hour is listed'
    print('PUBLISH INDEX OK: %d rows, newest first by file start, empty hour left out' % len(got))


if __name__ == '__main__':
    main()
