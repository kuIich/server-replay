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
    groups()
    short_files()


def groups():
    """Practice files of one server, track and layout are one collapsed group, wherever its newest file
    falls; races, qualifying and a lone practice file stand alone."""
    global WEB
    WEB = publish.WEB = tempfile.mkdtemp()
    session('RAC1', '20261116-1424_PRACTICE', 'PRACTICE', '2026-11-16 14:24',
            [('2026-11-20 10:00', 10), ('2026-11-20 11:00', 10)], ['A'],
            parts={0: dict(start_unix=utc('2026-11-20 10:00'), end_unix=utc('2026-11-20 11:00') + 30, drivers=['A']),
                   1: dict(start_unix=utc('2026-11-20 11:00'), end_unix=utc('2026-11-20 11:40'), drivers=['A', 'B'])})
    session('RAC1', '20261121-1934_RACE', 'RACE', '2026-11-21 19:34', [('2026-11-21 19:33', 10)], ['A', 'B'])
    session('RAC1', '20261121-2003_PRACTICE', 'PRACTICE', '2026-11-21 20:03',
            [('2026-11-21 20:03', 10)], ['C'],
            parts={0: dict(start_unix=utc('2026-11-21 20:03'), end_unix=utc('2026-11-21 21:00'), drivers=['C', 'B'])})
    session('RAC1', '20261122-1000_other_PRACTICE', 'PRACTICE', '2026-11-22 10:00', [('2026-11-22 10:00', 10)], ['D'])
    session('RAC6', '20261121-1000_PRACTICE', 'PRACTICE', '2026-11-21 10:00', [('2026-11-21 10:00', 10)], ['E'])
    for d in os.listdir(os.path.join(WEB, 'RAC1')):     # another track on the same server
        if 'other' in d:
            p = os.path.join(WEB, 'RAC1', d, 'info.json')
            info = json.load(open(p))
            json.dump(dict(info, track='other'), open(p, 'w'))

    got = [[(r[2]['rel'], r[3][-28:-15]) for r in g] for g in publish.index_groups()]
    want = [
        [('RAC1/20261122-1000_other_PRACTICE', '20261122-1000')],
        [('RAC1/20261121-2003_PRACTICE', '20261121-2003'),
         ('RAC1/20261116-1424_PRACTICE', '20261120-1100'),
         ('RAC1/20261116-1424_PRACTICE', '20261120-1000')],
        [('RAC1/20261121-1934_RACE', '20261121-1933')],
        [('RAC6/20261121-1000_PRACTICE', '20261121-1000')],
    ]
    assert got == want, got

    publish.build_index()
    page = open(os.path.join(WEB, 'index.html'), encoding='utf8').read()
    heads = re.findall(r'<tr class="head"><td>(.*?)</td><td>(.*?)</td><td>(.*?)</td><td>(.*?)</td><td>(.*?)</td>', page)
    assert heads == [('2026-11-20 &ndash; 2026-11-21', 'RAC1', 'PRACTICE (3 files)', 'track', 'A, B, C')], heads
    assert page.count('<tbody class="members">') == 1 and page.count('<tr><td>') == 6
    members = page.split('<tbody class="members">')[1].split('</tbody>')[0]
    assert members.count('<tr><td>') == 3 and 'RACE' not in members
    print('PUBLISH GROUPS OK: practice grouped by server and track across restarts, the rest stands alone')


def short_files():
    """Session files under MIN_PUBLISHED_SECONDS are not published; clips are; a session with nothing left
    leaves no folder behind."""
    assert publish.MIN_PUBLISHED_SECONDS == 120
    assert not publish.worth_publishing(dict(start_unix=0, end_unix=119.9), clip=False)
    assert publish.worth_publishing(dict(start_unix=0, end_unix=120), clip=False)
    assert publish.worth_publishing(dict(start_unix=0, end_unix=30), clip=True)
    assert publish.worth_publishing(None, clip=False) and publish.worth_publishing({}, clip=False)

    # publish() with a stand-in for make_replay that writes the files and their --info records
    def fake_run(spans):
        def run(cmd, **kw):
            out = cmd[cmd.index('--out') + 1]
            for k, (start, seconds) in enumerate(spans):
                name = '%s_%d.acreplay' % (cmd[cmd.index('--name') + 1], k)
                open(os.path.join(out, name), 'wb').write(b'replay')
                json.dump(dict(start_unix=start, end_unix=start + seconds, drivers=['A']),
                          open(os.path.join(out, name + '.json'), 'w'))
            return types.SimpleNamespace(returncode=0, stdout='', stderr='')
        return run

    publish.WORK = tempfile.mkdtemp()
    journal = os.path.join(tempfile.mkdtemp(), '20261124-1000_track_PRACTICE')
    os.makedirs(journal)
    json.dump(dict(track='track', session='PRACTICE', start_unix=utc('2026-11-24 10:00')),
              open(os.path.join(journal, 'session.json'), 'w'))
    open(os.path.join(journal, 'samples.bin'), 'wb').close()
    open(os.path.join(journal, 'events.jsonl'), 'w').close()
    out = os.path.join(WEB, 'RAC9', os.path.basename(journal))
    real_run = publish.subprocess.run
    try:
        publish.subprocess.run = fake_run([(utc('2026-11-24 10:00'), 60), (utc('2026-11-24 10:05'), 1800)])
        publish.publish(journal, 'RAC9', None, None)
        files = sorted(os.listdir(out))
        assert files == ['RAC9_PRACTICE_track_1.acreplay.zip', 'info.json'], files
        assert list(json.load(open(os.path.join(out, 'info.json')))['parts']) == ['RAC9_PRACTICE_track_1.acreplay.zip']
        publish.subprocess.run = fake_run([(utc('2026-11-24 10:00'), 90)])          # a re-run with only a short file
        publish.publish(journal, 'RAC9', None, None)
        assert not os.path.exists(out), os.listdir(out)
        publish.subprocess.run = fake_run([(utc('2026-11-24 10:00'), 45)])          # a clip is published however short
        publish.publish(journal, 'RAC9', 0, 45)
        assert [x for x in os.listdir(out) if x.endswith('.zip')] == ['RAC9_PRACTICE_track_clip_0.acreplay.zip']
    finally:
        publish.subprocess.run = real_run
    print('PUBLISH SHORT OK: under %d s not published, clips always, no empty folder left' % publish.MIN_PUBLISHED_SECONDS)

    # A republish that fails part way keeps what was published before.
    two = fake_run([(utc('2026-11-24 10:00'), 1800), (utc('2026-11-24 10:30'), 1800)])
    real_zip, real_json = publish.zipfile.ZipFile, publish.write_json
    try:
        publish.subprocess.run = two
        publish.publish(journal, 'RAC9', None, None)
        before = {f: open(os.path.join(out, f), 'rb').read() for f in os.listdir(out)}
        assert sorted(before) == ['RAC9_PRACTICE_track_0.acreplay.zip', 'RAC9_PRACTICE_track_1.acreplay.zip',
                                  'RAC9_PRACTICE_track_clip_0.acreplay.zip', 'info.json'], sorted(before)

        class FullDisk(real_zip):                   # the second file cannot be written
            def write(self, path, *a, **kw):
                if path.endswith('_1.acreplay'):
                    raise OSError(28, 'No space left on device')
                return super().write(path, *a, **kw)
        publish.zipfile.ZipFile = FullDisk
        try:
            publish.publish(journal, 'RAC9', None, None)
            raise AssertionError('the failure was not raised')
        except OSError:
            pass
        publish.zipfile.ZipFile = real_zip
        after = {f: open(os.path.join(out, f), 'rb').read() for f in os.listdir(out)}
        assert after == before, sorted(after)                       # nothing lost, no .tmp left behind

        def broken(path, value):                    # the metadata cannot be written
            raise OSError(28, 'No space left on device')
        publish.write_json = broken
        publish.subprocess.run = fake_run([(utc('2026-11-24 10:00'), 3600)])
        try:
            publish.publish(journal, 'RAC9', None, None)
            raise AssertionError('the failure was not raised')
        except OSError:
            pass
        publish.write_json = real_json
        files = sorted(os.listdir(out))
        assert files == ['RAC9_PRACTICE_track_0.acreplay.zip', 'RAC9_PRACTICE_track_clip_0.acreplay.zip',
                         'info.json'], files                        # the new file in place, the old info kept
        json.load(open(os.path.join(out, 'info.json')))

        # publish.json in the journal: how the last full publish went, for --unpublished
        meta = json.load(open(os.path.join(journal, 'session.json')))
        json.dump(dict(meta, finished_unix=1), open(os.path.join(journal, 'session.json'), 'w'))
        publish.JOURNALS = tempfile.mkdtemp()
        os.makedirs(os.path.join(publish.JOURNALS, 'RAC9'))
        moved = os.path.join(publish.JOURNALS, 'RAC9', os.path.basename(journal))
        os.rename(journal, moved)
        journal = moved
        assert [(l, w) for _, l, w in publish.unpublished()] == [('RAC9', 'never published')]
        publish.record_status(journal, 'RAC9', False, False, error='OSError: disk full')
        assert publish.unpublished()[0][2] == 'failed: OSError: disk full'
        publish.record_status(journal, 'RAC9', True, False, error='a clip is not recorded')
        publish.record_status(journal, 'RAC9', False, True, ['x.zip'])
        assert publish.unpublished() == []
    finally:
        publish.subprocess.run, publish.zipfile.ZipFile, publish.write_json = real_run, real_zip, real_json
    print('PUBLISH FAILURES OK: a failed zip or metadata write keeps the published files; publish.json records it')


if __name__ == '__main__':
    main()
