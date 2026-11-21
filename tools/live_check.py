"""Read-only check of a live journal: per car, server samples vs own-car detail uploads.
Runs on the server without being deployed:
    ssh root@server "cd /opt/server-replay && python3 - <journal folder>" < tools/live_check.py"""
import io
import sys
import contextlib
import numpy as np
sys.path.insert(0, '/opt/server-replay')
from journal import read_journal
from detail import load_detail
import make_replay as mr

folder = sys.argv[1]
meta, events, samples = read_journal(folder)
detail = load_detail(folder + '/detail.bin')
now = float(samples['t'].max())
print('journal %s: session %s, %d samples, %.1f min, %d cars uploading detail' % (
    folder.rsplit('/', 1)[-1], meta.get('session'), len(samples), (now - samples['t'].min()) / 60, len(detail)))

names = {}
connected = {}
for e in events:
    if e['type'] == 'connect':
        names[e['car']] = e.get('driver', '')
        connected.setdefault(e['car'], []).append([e['t'], None])
    elif e['type'] == 'disconnect' and connected.get(e['car']) and connected[e['car']][-1][1] is None:
        connected[e['car']][-1][1] = e['t']
laps = {}
for e in events:
    if e['type'] == 'lap':
        laps[e['car']] = laps.get(e['car'], 0) + 1

models = {c['id']: c['model'] for c in meta['cars']}
rows = []
for cid in sorted(set(np.unique(samples['car']).tolist()) | set(detail)):
    s = samples[samples['car'] == cid]
    on_s = sum((b if b is not None else now) - a for a, b in connected.get(cid, []))
    t = mr.retime(np.array(s['t']), np.array(s['client_ts'])) if len(s) else np.empty(0)
    speed = np.linalg.norm(s['vel'], axis=1) if len(s) else np.empty(0)
    moving_s = float(np.sum(np.diff(t)[(speed[1:] > 3) & (np.diff(t) < 1)])) if len(t) > 1 else 0.0
    line = '\ncar %d %s (%s): connected %.1f min, %d laps, server %d samples (%.1f/s while connected), moving %.1f min' % (
        cid, names.get(cid, '?'), models.get(cid, '?'), on_s / 60, laps.get(cid, 0), len(s),
        len(s) / on_s if on_s else 0, moving_s / 60)
    print(line)
    d = detail.get(cid)
    if d is None:
        print('  NO DETAIL UPLOADS')
        continue
    n = len(d['t_ms'])
    levels = sorted(set(np.where(d['has_pedals'], 'full', 'no pedals').tolist()))
    span = (d['received'].max() - d['received'].min()) / 60
    print('  detail: %d samples in %d uploads, level %s, tyre load/slip %s, received over %.1f min, last %.0f s ago' % (
        n, len(d['anchor_t_ms']), '/'.join(levels), 'yes' if d['has_slip'].all() else 'PARTLY' if d['has_slip'].any() else 'NO',
        span, now - d['received'].max()))
    # on-track sample rate: samples whose spacing is under 0.5 s
    dt_ms = np.diff(np.sort(d['t_ms']))
    fast = dt_ms[(dt_ms > 0) & (dt_ms < 500)]
    print('  sample spacing on track: median %.0f ms (%.1f/s), %d gaps over 1 s' % (
        np.median(fast) if len(fast) else float('nan'), 1000 / np.median(fast) if len(fast) else 0,
        int(np.sum(dt_ms > 1000))))
    # plausibility
    off = d['offset']
    print('  steer %.0f..%.0f deg | gas max %d brake max %d | wheel FL offset side %.3f up %.3f fwd %.3f m | '
          'RR side %.3f fwd %.3f m' % (d['steer'].min(), d['steer'].max(), d['pedals'][:, 0].max(), d['pedals'][:, 1].max(),
                                        np.median(off[:, 0, 0]), np.median(off[:, 0, 1]), np.median(off[:, 0, 2]),
                                        np.median(off[:, 3, 0]), np.median(off[:, 3, 2])))
    print('  wheel speed max %.0f rad/s | load median %.0f max %.0f N | ndSlip p99 %.2f max %.2f | slip ratio p1 %.2f p99 %.2f | '
          'fuel %.2f..%.2f | damage max %d | tyre dirt max %d | lights %s' % (
              np.abs(d['wav']).max(), np.median(d['load']), d['load'].max(), np.percentile(d['nd_slip'], 99), d['nd_slip'].max(),
              np.percentile(d['slip_ratio'], 1), np.percentile(d['slip_ratio'], 99), d['fuel'].min(), d['fuel'].max(),
              d['damage'].max(), d['dirt'].max(), 'on at times' if (d['flags'] & 1).any() else 'off'))
    # timing tie, as the converter does it
    if len(s) > 1:
        order = np.argsort(t, kind='stable')
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            out = mr.prepare_detail(d, t[order], s['pos'][order].astype('f8'), s['vel'][order].astype('f8'), print, '')
        print('  ' + buf.getvalue().strip())
        if out is not None:
            # wheel speed vs the server's speed: their ratio is 1 / tyre radius and should be steady
            ts, sp = t[order], speed[order]
            v = np.interp(out['t'], ts, sp)
            w = np.abs(out['wav']).mean(axis=1)
            m = v > 15
            if m.sum() > 50:
                r = v[m] / w[m]
                print('  rolling radius from wheel speed vs server speed: median %.3f m (p10 %.3f, p90 %.3f)' % (
                    np.median(r), np.percentile(r, 10), np.percentile(r, 90)))
            # detail coverage of the time the server saw the car moving
            mov = ts[(sp > 3)]
            if len(mov):
                idx = np.searchsorted(out['t'], mov)
                idx = np.clip(idx, 1, len(out['t']) - 1)
                near = np.minimum(np.abs(out['t'][idx] - mov), np.abs(out['t'][idx - 1] - mov))
                print('  moving server samples with detail within 0.3 s: %.1f%%' % (100 * np.mean(near < 0.3)))
