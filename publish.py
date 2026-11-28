#!/usr/bin/env python3
"""Turns a finished (or still growing) journal into zipped .acreplay files under the web root.

    publish.py <journal folder> <label> [--from <s>] [--to <s>]     convert, zip, publish, rebuild the index
    publish.py --prune                                             retention + rebuild the index
    publish.py --index                                             rebuild the index only
    publish.py --unpublished                                       finished journals not published (publish.json)

--from / --to as in make_replay.py (seconds from the session start, or unix times): a clip, published
next to the full session without replacing it.
"""
import argparse
import calendar
import fcntl
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from journal import RECORD  # noqa: E402

STATE = '/var/lib/server-replay'
WEB = os.environ.get('RAC_REPLAY_WEB', '/var/www/html/media/replays')
JOURNALS = os.environ.get('RAC_REPLAY_JOURNALS', STATE + '/journals')
WORK = STATE + '/work'
# replay-only car data first (never read by the race servers, so it cannot switch on checksums), then the servers own content
CARS = os.environ.get('RAC_REPLAY_CARS', STATE + '/cars:/root/DockerAC/assetto/content/cars')
KEEP_JOURNAL_DAYS = 14
MAX_PUBLISHED_BYTES = 20 * 1024 ** 3
MIN_PUBLISHED_SECONDS = 120     # shorter session files are not published (their journal is kept); clips always are


def worth_publishing(side, clip):
    """A replay file is published unless it is a session file (not a clip) known to span under
    MIN_PUBLISHED_SECONDS. `side` is make_replay's --info record for it, or None."""
    if clip or not side:
        return True
    start, end = side.get('start_unix'), side.get('end_unix')
    return start is None or end is None or end - start >= MIN_PUBLISHED_SECONDS


def drivers_of(journal):
    names = []
    try:
        with open(os.path.join(journal, 'events.jsonl'), encoding='utf8') as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get('type') == 'connect' and e.get('driver') and e['driver'] not in names:
                    names.append(e['driver'])
    except OSError:
        pass
    return names


def publish(journal, label, t_from, t_to):
    journal = os.path.abspath(journal)
    with open(os.path.join(journal, 'session.json'), encoding='utf8') as f:
        meta = json.load(f)
    name = os.path.basename(journal)
    out = os.path.join(WEB, label, name)
    os.makedirs(out, exist_ok=True)
    os.makedirs(WORK, exist_ok=True)
    work = tempfile.mkdtemp(dir=WORK)
    clip = t_from is not None or t_to is not None
    # per file: {"start_unix", "end_unix", "drivers"} from make_replay --info; a full re-run replaces all but clips
    try:
        with open(os.path.join(out, 'info.json'), encoding='utf8') as f:
            parts = json.load(f).get('parts') or {}
    except (OSError, ValueError):
        parts = {}
    if not clip:
        parts = {k: v for k, v in parts.items() if '_clip_' in k}
    staged = []                     # (zip under its .tmp name, final name, make_replay --info record)
    try:
        cmd = ['nice', sys.executable, os.path.join(HERE, 'make_replay.py'), journal, '--out', work, '--cars', CARS,
               '--info',
               '--name', '%s_%s_%s%s' % (label, meta.get('session', 'SESSION'), meta['track'], '_clip' if clip else '')]
        if t_from is not None:
            cmd += ['--from', str(t_from)]
        if t_to is not None:
            cmd += ['--to', str(t_to)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        print(r.stdout, end='')
        if r.returncode:
            raise RuntimeError('make_replay failed: %s' % (r.stderr.strip() or r.stdout.strip()))
        # Every new file is zipped and checked under a .tmp name first; only then do they replace what was
        # published, so a failure on the way (a full disk) leaves the earlier files as they were.
        for f in sorted(os.listdir(work)):
            if not f.endswith('.acreplay'):
                continue
            try:
                with open(os.path.join(work, f + '.json'), encoding='utf8') as fh:
                    side = json.load(fh)
            except (OSError, ValueError):
                side = None
            if not worth_publishing(side, clip):
                print('not published %s: %.0f s, under %d s' % (f, side['end_unix'] - side['start_unix'],
                                                                 MIN_PUBLISHED_SECONDS))
                continue
            tmp = os.path.join(out, f + '.zip.tmp')
            staged.append((tmp, f + '.zip', side))
            with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
                z.write(os.path.join(work, f), f)
            with zipfile.ZipFile(tmp) as z:
                bad = z.testzip()
                if bad is not None or z.getinfo(f).file_size != os.path.getsize(os.path.join(work, f)):
                    raise RuntimeError('%s did not zip correctly' % f)
            os.chmod(tmp, 0o644)
            os.remove(os.path.join(work, f))
    except BaseException:
        for tmp, _, _ in staged:
            if os.path.exists(tmp):
                os.remove(tmp)
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    new = {name for _, name, _ in staged}
    for tmp, name, side in staged:
        os.replace(tmp, os.path.join(out, name))
        if side is not None:
            parts[name] = side
        print('published %s (%.1f MB)' % (os.path.join(out, name), os.path.getsize(os.path.join(out, name)) / 1e6))
    if not clip:                    # a re-run replaces the earlier full-session files
        for f in os.listdir(out):
            if f.endswith('.acreplay.zip') and '_clip_' not in f and f not in new:
                os.remove(os.path.join(out, f))
    if not any(x.endswith('.zip') for x in os.listdir(out)):
        shutil.rmtree(out, ignore_errors=True)      # nothing worth listing: leave no empty session behind
        return []
    n = os.path.getsize(os.path.join(journal, 'samples.bin')) // RECORD.size
    info = dict(label=label, server=meta.get('server', ''), track=meta['track'], layout=meta.get('layout', ''),
                session=meta.get('session', ''), start_unix=meta.get('start_unix'), drivers=drivers_of(journal),
                samples=n, published_unix=time.time(),
                parts={k: v for k, v in parts.items() if os.path.exists(os.path.join(out, k))})
    write_json(os.path.join(out, 'info.json'), info)
    os.chmod(out, 0o755)
    return sorted(new)


def write_json(path, value):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf8') as f:
        json.dump(value, f, indent=1)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def version():
    try:
        with open(os.path.join(HERE, 'VERSION'), encoding='utf8') as f:
            return f.read().strip()
    except OSError:
        return ''


def record_status(journal, label, clip, ok, files=(), error=''):
    """publish.json in the journal folder: how its last full publish went (clips are not recorded), so a
    failed one can be found (--unpublished) and run again before the journal is pruned."""
    if clip:
        return
    try:
        write_json(os.path.join(journal, 'publish.json'), dict(
            ok=ok, label=label, unix=time.time(), version=version(), files=list(files), error=error[-2000:]))
    except OSError as e:
        print('cannot write publish.json: %s' % e)


def unpublished():
    """Finished journals whose last publish failed or that were never published: (folder, label, why)."""
    found = []
    if not os.path.isdir(JOURNALS):
        return found
    for label in sorted(os.listdir(JOURNALS)):
        base = os.path.join(JOURNALS, label)
        for name in sorted(os.listdir(base)) if os.path.isdir(base) else ():
            p = os.path.join(base, name)
            try:
                with open(os.path.join(p, 'session.json'), encoding='utf8') as f:
                    meta = json.load(f)
            except (OSError, ValueError):
                continue
            if 'finished_unix' not in meta:
                continue                # still recording, or from before finished_unix existed
            try:
                with open(os.path.join(p, 'publish.json'), encoding='utf8') as f:
                    status = json.load(f)
            except (OSError, ValueError):
                status = None
            if status is None:
                found.append((p, label, 'never published'))
            elif not status.get('ok'):
                found.append((p, label, 'failed: %s' % status.get('error', '')[:200]))
    return found


def sessions():
    found = []
    if not os.path.isdir(WEB):
        return found
    for label in sorted(os.listdir(WEB)):
        d = os.path.join(WEB, label)
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            p = os.path.join(d, name)
            try:
                with open(os.path.join(p, 'info.json'), encoding='utf8') as f:
                    info = json.load(f)
            except (OSError, ValueError):
                continue
            files = sorted(x for x in os.listdir(p) if x.endswith('.zip'))
            size = sum(os.path.getsize(os.path.join(p, x)) for x in files)
            found.append(dict(info, path=p, rel='%s/%s' % (label, name), files=files, size=size))
    found.sort(key=lambda s: s.get('start_unix') or 0, reverse=True)
    return found


def file_start(name, session):
    """A replay file's start: from make_replay's name stamp (_YYYYMMDD-HHMMSS, UTC), else the session's."""
    m = re.search(r'_(\d{8}-\d{6})\.acreplay\.zip$', name)
    if m:
        return calendar.timegm(time.strptime(m.group(1), '%Y%m%d-%H%M%S'))
    return session.get('start_unix') or 0


def index_rows():
    """One row per replay file, newest first: (start, end or None, session, file name, part label, drivers).
    A file known to have nobody in it (an hour of an empty server) is left out."""
    rows = []
    for s in sessions():
        parts = s.get('parts') or {}
        full = sorted((x for x in s['files'] if '_clip_' not in x), key=lambda x: file_start(x, s))
        for x in s['files']:
            p = parts.get(x)
            if p is not None and not p.get('drivers'):
                continue
            if '_clip_' in x:
                part = 'clip'
            elif len(full) > 1:
                part = 'part %d of %d' % (full.index(x) + 1, len(full))
            else:
                part = ''
            drivers = p['drivers'] if p is not None else s.get('drivers', [])
            rows.append(((p or {}).get('start_unix') or file_start(x, s), (p or {}).get('end_unix'), s, x, part, drivers))
    rows.sort(key=lambda r: r[0], reverse=True)
    return rows


GROUPED_SESSIONS = ('PRACTICE', 'BOOKING')


def index_groups():
    """index_rows() gathered for the page, newest group first: the practice files of one server, track and
    layout form one group (a week's practice, however often the server restarted it); every other file
    stands alone."""
    groups, order = {}, []
    for r in index_rows():
        s = r[2]
        if (s.get('session') or '').upper() in GROUPED_SESSIONS:
            key = (s.get('label'), s.get('session'), s['track'], s.get('layout') or '')
        else:
            key = len(order)                        # stands alone
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(r)
    return [groups[k] for k in order]


def span_text(start, end):
    if end is None or time.gmtime(start)[:3] == time.gmtime(end)[:3]:
        return time.strftime('%Y-%m-%d %H:%M', time.gmtime(start)) + \
            (time.strftime('&ndash;%H:%M', time.gmtime(end)) if end else '') + ' UTC'
    return time.strftime('%Y-%m-%d', time.gmtime(start)) + time.strftime(' &ndash; %Y-%m-%d', time.gmtime(end))


def track_text(s):
    return s['track'] + (' / ' + s['layout'] if s.get('layout') else '')


def build_index():
    os.makedirs(WEB, exist_ok=True)
    bodies = []
    for group in index_groups():
        rows = []
        for start, end, s, x, part, drivers in group:
            link = '<a href="%s/%s">%s</a> (%.0f MB)' % (html.escape(s['rel']), html.escape(x), html.escape(x),
                                                        os.path.getsize(os.path.join(s['path'], x)) / 1e6)
            session = s.get('session', '') + (' (%s)' % part if part else '')
            rows.append('<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>' % (
                span_text(start, end), html.escape(s.get('label', '')), html.escape(session),
                html.escape(track_text(s)), html.escape(', '.join(drivers)), link))
        if len(group) == 1:
            bodies.append('<tbody>%s</tbody>' % rows[0])
            continue
        s = group[0][2]
        drivers = []
        for r in reversed(group):                   # in the order they first drove
            drivers += [d for d in r[5] if d not in drivers]
        size = sum(os.path.getsize(os.path.join(r[2]['path'], r[3])) for r in group)
        bodies.append(
            '<tbody class="head"><tr class="head"><td>%s</td><td>%s</td><td>%s (%d files)</td><td>%s</td><td>%s</td>'
            '<td><button type="button" aria-expanded="false">Show files</button> (%.0f MB)</td></tr></tbody>\n'
            '<tbody class="members">%s</tbody>' % (
                span_text(min(r[0] for r in group), max(r[1] or r[0] for r in group)),
                html.escape(s.get('label', '')), html.escape(s.get('session', '')), len(group),
                html.escape(track_text(s)), html.escape(', '.join(drivers)), size / 1e6, '\n'.join(rows)))
    page = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Server replays</title>
<style>body{font:15px/1.45 system-ui,sans-serif;margin:2rem;background:#16181c;color:#e6e6e6}
a{color:#7fb4ff}table{border-collapse:collapse;width:100%%}td,th{padding:.45rem .6rem;border-bottom:1px solid #333;
text-align:left;vertical-align:top}th{color:#aaa;font-weight:600}p{color:#aaa;max-width:60rem}
tr.head{background:#1f2329;cursor:pointer}tr.head td{font-weight:600}tr.head:hover{background:#262b33}
tbody.members tr td:first-child{padding-left:1.6rem}
button{display:none;font:inherit;color:#7fb4ff;background:none;border:1px solid #3a4250;border-radius:4px;
padding:.1rem .5rem;cursor:pointer}.js button{display:inline}.js tbody.members:not(.open){display:none}</style>
</head><body>
<script>document.documentElement.className = 'js'</script>
<h1>Server replays</h1>
<p>Recorded by the server. Unzip a file into <code>Documents\\Assetto Corsa\\replay</code> and open it from
Content Manager or the game. Newest first. Long sessions are split into one file per hour with a 30 s overlap;
a last stretch under 10 minutes stays with the hour before it (hours when nobody drove are not listed, nor
sessions shorter than 2 minutes). Practice files of the same server and track are grouped: open a group to
find your hour. Every car shows
what the server receives: position, rotation, speed, gear, rpm, steering, throttle and brake lights. Drivers
whose game sent replay detail (the "Replay detail" entry in the chat app's extras menu) also get their real
suspension and wheels, pedals, tyre slip and dust, damage and dirt.</p>
<table><thead><tr><th>Time</th><th>Server</th><th>Session</th><th>Track</th><th>Drivers</th><th>File</th></tr></thead>
%s
</table>%s
<script>
document.addEventListener('click', function (e) {
  var head = e.target.closest('tr.head');
  if (!head) return;
  var members = head.parentNode.nextElementSibling, button = head.querySelector('button');
  var open = members.classList.toggle('open');
  button.setAttribute('aria-expanded', open);
  button.textContent = open ? 'Hide files' : 'Show files';
});
</script></body></html>
""" % ('\n'.join(bodies), '' if bodies else '<p>No replays yet.</p>')
    tmp = os.path.join(WEB, 'index.html.tmp')
    with open(tmp, 'w', encoding='utf8') as f:
        f.write(page)
    os.chmod(tmp, 0o644)
    os.replace(tmp, os.path.join(WEB, 'index.html'))


def prune():
    cutoff = time.time() - KEEP_JOURNAL_DAYS * 86400
    for p, label, why in unpublished():
        print('WARNING: %s is not published (%s); retry: rac-replay-publish %s %s' % (p, why, p, label))
    if os.path.isdir(JOURNALS):
        for label in os.listdir(JOURNALS):
            for name in os.listdir(os.path.join(JOURNALS, label)):
                p = os.path.join(JOURNALS, label, name)
                newest = max([os.path.getmtime(os.path.join(p, x)) for x in os.listdir(p)] or [os.path.getmtime(p)])
                if newest < cutoff:
                    shutil.rmtree(p, ignore_errors=True)
                    print('removed old journal %s' % p)
    all_s = sessions()
    total = sum(s['size'] for s in all_s)
    for s in reversed(all_s):       # oldest first
        if total <= MAX_PUBLISHED_BYTES:
            break
        shutil.rmtree(s['path'], ignore_errors=True)
        total -= s['size']
        print('removed old replay %s (%.0f MB)' % (s['path'], s['size'] / 1e6))
    st = os.statvfs(STATE)
    used = 100.0 * (1 - st.f_bavail / st.f_blocks)
    if used >= 80:
        print('WARNING: disk %.0f%% full' % used)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('journal', nargs='?')
    p.add_argument('label', nargs='?')
    p.add_argument('--from', dest='t_from', type=float)
    p.add_argument('--to', dest='t_to', type=float)
    p.add_argument('--prune', action='store_true')
    p.add_argument('--index', action='store_true')
    p.add_argument('--unpublished', action='store_true', help='list finished journals not (successfully) published')
    args = p.parse_args()
    if args.unpublished:
        for folder, label, why in unpublished():
            print('%s %s  %s' % (label, folder, why))
        return
    os.makedirs(STATE, exist_ok=True)
    failed = None
    with open(os.path.join(STATE, 'publish.lock'), 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)        # one conversion at a time
        if args.prune:
            prune()
        elif not args.index:
            if not (args.journal and args.label):
                p.error('journal folder and label are required')
            clip = args.t_from is not None or args.t_to is not None
            try:
                files = publish(args.journal, args.label, args.t_from, args.t_to)
                record_status(args.journal, args.label, clip, True, files)
            except Exception as e:
                failed = '%s: %s' % (type(e).__name__, e)
                record_status(args.journal, args.label, clip, False, error=failed)
        build_index()
    if failed:
        sys.exit('publish failed, the files published before are kept: %s' % failed)


if __name__ == '__main__':
    main()
