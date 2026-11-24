"""replay_fields_match.py <replay> <..._cars.csv> [--out report.txt]

Matches what the RacReplayFieldLogger test app logged in game (CSP's ac.getCar/ac.getSim values while the
replay was shown) against what is stored in the same replay file:

  1. for every logged field: which stored value it follows (linear fit and correlation), or that it is
     constant in replays;
  2. for every stored field still marked unknown in csp_replay_data.py: which logged field explains it.

The _sim.csv next to the cars file is matched against the per-frame conditions and session clock.
Own car (index 0) and the other cars are reported separately, because the game stores less for others.
"""
import argparse
import csv
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import csp_replay_data as cd  # noqa: E402

WHEELS = ('fl', 'fr', 'rl', 'rr')


def load_csv(path):
    with open(path, newline='') as f:
        rd = csv.reader(f)
        head = next(rd)
        rows = [r for r in rd if len(r) == len(head)]
    a = np.full((len(rows), len(head)), np.nan)
    for i, r in enumerate(rows):
        for j, v in enumerate(r):
            if v not in ('', 'nan'):
                try:
                    a[i, j] = float(v)
                except ValueError:
                    pass
    return head, a


def stored_features(res, car, frames):
    """{name: values at these frames} of everything the file holds for one car."""
    r = res['replay']
    c = r.cars[car]
    b = np.frombuffer(r.m, dtype=c['dtype'], count=c['frames'], offset=c['data'])['b'][frames]
    out = {}
    for name in b.dtype.names:
        v = b[name]
        if v.ndim == 1:
            out['base.' + name] = v.astype('f8')
        elif v.shape[1:] == (4,):
            for w in range(4):
                out['base.%s.%s' % (name, WHEELS[w])] = v[:, w].astype('f8')
        elif v.shape[1:] == (3,):
            for k, ax in enumerate('xyz'):
                out['base.%s.%s' % (name, ax)] = v[:, k].astype('f8')
        elif v.shape[1:] == (4, 3):
            for w in range(4):
                for k, ax in enumerate('xyz'):
                    out['base.%s.%s.%s' % (name, WHEELS[w], ax)] = v[:, w, k].astype('f8')
    out['base.speed'] = np.linalg.norm(b['vel'].astype('f8'), axis=1)
    for bit in range(16):
        out['base.status.bit%d' % bit] = ((b['status'] >> bit) & 1).astype('f8')
    pc = res['percar'].get(car)
    if pc is not None:
        rec = pc[frames]
        for w in range(4):
            for n in cd.WHEEL.names:
                out['percar.%s.%s' % (WHEELS[w], n)] = rec['wheels'][:, w][n].astype('f8')
        for n in cd.CARPART.names:
            v = rec['car'][n]
            if v.ndim == 1:
                out['percar.car.' + n] = v.astype('f8')
            else:
                for k in range(v.shape[1]):
                    out['percar.car.%s_%d' % (n, k)] = v[:, k].astype('f8')
        for k in (89, 96, 97):   # bit fields
            raw = rec.view('u1').reshape(len(rec), -1)[:, k]
            for bit in range(8):
                out['percar.byte%d.bit%d' % (k, bit)] = ((raw >> bit) & 1).astype('f8')
    for k, (key, data) in enumerate(res['streams']):
        if res['stream_car'].get(k) == car:
            s = np.frombuffer(data, 'u1').astype('f8')
            out['stream.dirt'] = s[np.clip(frames // 16, 0, len(s) - 1)]
    return out


def correlate(X, Y):
    """|corr| matrix between columns of X (n, p) and Y (n, q), NaN rows dropped per pair roughly."""
    def z(a):
        with np.errstate(invalid='ignore', divide='ignore'):
            a = a - np.nanmean(a, axis=0)
            s = np.nanstd(a, axis=0)
            s[s == 0] = np.nan
            return np.nan_to_num(a / s)
    return (z(X).T @ z(Y)) / X.shape[0]


def fit(x, y):
    m = np.isfinite(x) & np.isfinite(y)
    if m.sum() < 3 or np.std(x[m]) == 0:
        return None
    a, b = np.polyfit(x[m], y[m], 1)
    rms = np.sqrt(np.mean((a * x[m] + b - y[m]) ** 2))
    return a, b, rms, np.corrcoef(x[m], y[m])[0, 1]


def report(label, lua, stored, out):
    lnames = [n for n in lua if np.nanstd(lua[n]) > 0]
    const = [n for n in lua if not np.nanstd(lua[n]) > 0]
    snames = [n for n in stored if np.nanstd(stored[n]) > 0]
    if not lnames or not snames:
        out.append('%s: nothing varies' % label)
        return
    L = np.column_stack([lua[n] for n in lnames])
    S = np.column_stack([stored[n] for n in snames])
    C = correlate(S, L)
    out.append('=== %s: %d rows ===' % (label, L.shape[0]))
    out.append('-- logged field <- best stored value (y = a*x + b, r, rms)')
    for j, n in enumerate(lnames):
        order = np.argsort(-np.abs(C[:, j]))[:2]
        parts = []
        for i in order:
            f = fit(S[:, i], L[:, j])
            if f:
                tag = ' EXACT' if abs(f[3]) > 0.9999 else ''
                parts.append('%s (a=%.5g b=%.5g r=%.4f rms=%.3g)%s' % (snames[i], f[0], f[1], f[3], f[2], tag))
        out.append('  %-34s range %10.4g..%-10.4g <- %s' % (n, np.nanmin(lua[n]), np.nanmax(lua[n]), ' | '.join(parts)))
    out.append('-- constant in this replay: ' + ', '.join('%s=%g' % (n, np.nanmean(lua[n])) for n in const))
    out.append('-- stored fields not yet named <- best logged field')
    for i, n in enumerate(snames):
        if not n.startswith('percar.') and not n.startswith('stream.'):
            continue
        field = n.split('.')[-1]
        if not (field[:1] in 'fu' and field[1:3].isdigit() or field.startswith(('contact', 'bit'))):
            continue
        order = np.argsort(-np.abs(C[i, :]))[:3]
        out.append('  %-26s <- %s' % (n, ' | '.join('%s r=%.3f' % (lnames[j], C[i, j]) for j in order)))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('replay')
    p.add_argument('cars_csv')
    p.add_argument('--out')
    a = p.parse_args()
    res = cd.decode(a.replay)
    head, data = load_csv(a.cars_csv)
    col = {n: k for k, n in enumerate(head)}
    lines = []
    frame = data[:, col['frame']].astype(int)
    carcol = data[:, col['car']].astype(int)
    nframes = res['replay'].num_frames
    ok = (frame >= 0) & (frame < nframes)
    lines.append('%s: %d rows, frames %d..%d, cars %s; requested == shown on %.3f of rows' % (
        os.path.basename(a.cars_csv), len(data), frame.min(), frame.max(), sorted(set(carcol.tolist())),
        np.mean(data[:, col['frame']] == data[:, col['frame_requested']])))
    fields = [n for n in head if n not in ('frame_requested', 'frame', 'car')]
    groups = [('own car (0)', carcol == 0), ('other cars', carcol != 0)]
    for label, m in groups:
        m = m & ok
        if not m.any():
            continue
        lua = {n: data[m, col[n]] for n in fields}
        stored = {}
        parts = []
        for car in sorted(set(carcol[m].tolist())):
            mm = carcol[m] == car
            parts.append((mm, stored_features(res, car, frame[m][mm])))
        names = set.intersection(*(set(s) for _, s in parts))
        for n in names:
            v = np.full(m.sum(), np.nan)
            for mm, s in parts:
                v[mm] = s[n]
            stored[n] = v
        report(label, lua, stored, lines)
    sim_csv = a.cars_csv.replace('_cars.csv', '_sim.csv')
    if os.path.exists(sim_csv):
        sh, sd = load_csv(sim_csv)
        sc = {n: k for k, n in enumerate(sh)}
        fr = sd[:, sc['frame']].astype(int)
        okf = (fr >= 0) & (fr < nframes)
        fr, sd = fr[okf], sd[okf]
        stored = {}
        pf, rf = res['perframe'], res['raceframe']
        if pf is not None:
            for n in cd.PERFRAME.names:
                v = pf[n][fr]
                if v.ndim == 1:
                    stored['perframe.' + n] = v.astype('f8')
                else:
                    for k in range(v.shape[1]):
                        stored['perframe.%s_%d' % (n, k)] = v[:, k].astype('f8')
        if rf is not None:
            for n in ('msToStart', 'msToEnd', 'raceFlag', 'u9'):
                stored['raceframe.' + n] = rf[n][fr].astype('f8')
        lua = {n: sd[:, sc[n]] for n in sh if n not in ('frame_requested', 'frame')}
        report('sim', lua, stored, lines)
    text = '\n'.join(lines)
    print(text)
    if a.out:
        with open(a.out, 'w') as f:
            f.write(text + '\n')


if __name__ == '__main__':
    main()
