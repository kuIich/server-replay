"""Turns a recording journal (see journal.py) into .acreplay files Assetto Corsa opens.

    python make_replay.py <journal folder> --out <folder> --cars <assettocorsa/content/cars>
                          [--from <s>] [--to <s>] [--split-minutes 60] [--overlap-s 30] [--merge-tail-minutes 10]
                          [--interval-ms 60] [--name <prefix>] [--info]

--from / --to   seconds from the journal's start_unix (negative allowed), or unix times. Default: everything.
--split-minutes one file per that many minutes (0 = a single file). A 37-car hour at 60 ms is about 640 MB.
--merge-tail-minutes  a last stretch shorter than this goes into the file before it (a qualifying of 60
                minutes plus its final laps and results screen stays one file).
--cars          car folders with data.acd (the server's own content/cars works; several folders may be
                given, separated by the system's path separator, and the first that has a car wins): wheel positions, tyre
                radius and wing count come from there. Without it every car gets generic wheels.
--info          next to each file, <file>.json: {"start_unix", "end_unix", "drivers"}, the drivers being the
                names of the cars that appear in that file (publish.py lists files with it).
--sun-angle / --time-mult  override the journal's time of day: sun angle at start_unix (AC's scale, 0 =
                13:00, 16 per hour) and how fast it runs. Journals recorded before 24 Nov 2026 have no sun
                angle; 0 (13:00) is then assumed. The time of day goes into the replay twice: AC's sun
                angle and CSP's EXT_PERFRAME_v1, which is what CSP uses.

If the journal folder holds detail.bin (uploads of client/rac_replay_detail.lua, see detail.py), the cars
that sent it get their real wheel positions, steering, analog pedals, tyre load and slip (scrub sound,
dust), damage and tyre dirt.
"""
import argparse
import json
import os
import sys
import time

import numpy as np

import acreplay as ar
from cardata import car_geometry
from detail import load_detail
from journal import STATUS_BRAKE_LIGHTS, read_journal, weather_time_mult


def retime(t, client_ts, block_s=10.0):
    """Receive times jitter by the network delay; the sender's own timestamps do not. Where the feed
    carries them, place each sample at sender time + the smallest delay seen around it (the least
    delayed packets define the clock offset, and following it in blocks tracks clock drift)."""
    if len(t) < 3 or not client_ts.any():
        return t
    c = np.unwrap(client_ts.astype('f8') * (2 * np.pi / 2 ** 32)) * (2 ** 32 / (2 * np.pi)) / 1000.0
    out = t.copy()
    # a new driver (or a reconnect) means another clock: handle stretches separately
    cuts = np.nonzero((np.diff(t) > 5.0) | (np.abs(np.diff(c) - np.diff(t)) > 5.0))[0] + 1
    for a, b in zip(np.concatenate([[0], cuts]), np.concatenate([cuts, [len(t)]])):
        if b - a < 3:
            continue
        d = t[a:b] - c[a:b]
        block = np.floor((t[a:b] - t[a]) / block_s).astype(int)
        ids = np.unique(block)
        mins = np.array([d[block == k].min() for k in ids])
        centres = t[a] + (ids + 0.5) * block_s
        out[a:b] = c[a:b] + np.interp(t[a:b], centres, mins)
    return out


def decode_steering(steer_byte, wheel_byte, ini_ratio):
    """Raw bytes of a car update -> (steering wheel degrees, front wheel angle in radians or None).

    Measured against a driver's own replay (2026-11-16): the steering byte is whole degrees of steering
    wheel around 127 and stops at +-127 degrees; the wheel-angle byte is half degrees of front wheel
    around 127 and does not run out. Past +-127 degrees the steering wheel is therefore taken from the
    front wheels times the car's steering ratio, and that ratio from the samples where both are known.
    A wheel-angle byte of 0 means the feed did not carry it.
    """
    steer = steer_byte.astype('f8') - 127.0
    if not wheel_byte.any():
        return steer, None
    wheel_deg = (wheel_byte.astype('f8') - 127.0) / 2.0
    both = (np.abs(steer) >= 30) & (np.abs(steer) <= 120) & (np.abs(wheel_deg) >= 1.5)
    ratio = float(np.median(steer[both] / wheel_deg[both])) if both.sum() >= 30 else 0.0
    if not 5.0 <= ratio <= 40.0:
        ratio = ini_ratio or 16.0
    clipped = np.abs(steer) >= 126.5
    beyond = np.sign(steer) * np.maximum(np.abs(wheel_deg) * ratio, 127.0)
    return np.where(clipped, beyond, steer), np.radians(wheel_deg)


def prepare_detail(d, t, pos, vel, log=print, label=''):
    """Own-car detail as uploaded (detail.load_detail) -> what acreplay.Car takes, or None.

    t, pos, vel: the server's own samples of that car (re-timed). The detail carries the game's session
    clock, not wall time. Each upload also carries where the car was at its last sample, so the clock is
    tied to the server's by finding that spot in the server's samples shortly before the upload arrived.
    """
    if len(d['t_ms']) < 2 or len(t) < 2:
        return None
    speed = np.linalg.norm(vel, axis=1)
    offsets = np.full(len(d['anchor_t_ms']), np.nan)
    for k, (t_ms, p, received) in enumerate(zip(d['anchor_t_ms'], d['anchor_pos'], d['anchor_received'])):
        a, b = np.searchsorted(t, [received - 20.0, received + 2.0])
        if b - a < 2:
            continue
        dist = np.linalg.norm(pos[a:b] - p, axis=1)
        i = a + int(np.argmin(dist))
        if dist[i - a] > 3.0 or speed[i] < 3.0:
            continue                                   # parked, or not found: this upload cannot tell
        along = float(np.dot(p - pos[i], vel[i])) / speed[i] ** 2
        offsets[k] = t[i] + along - t_ms / 1000.0
    known = np.isfinite(offsets)
    out_t = np.empty(len(d['t_ms']))
    # The game's session clock starts from a new base every time the driver joins, so each stint (a run of
    # uploads without a long silence, within one session) gets its own tie.
    received, session_of = d['anchor_received'], d['anchor_session']
    stint = np.concatenate([[0], np.cumsum((np.diff(received) > 15.0) | (np.diff(session_of) != 0))])
    sample_stint = stint[np.clip(np.searchsorted(received, d['received'], side='left'), 0, len(stint) - 1)]
    residual = []
    for k in np.unique(stint):
        rows = sample_stint == k
        ups = known & (stint == k)
        if ups.sum() >= 3:
            # the two clocks may drift apart over hours: follow the offset with a running median
            at, off = d['anchor_t_ms'][ups], offsets[ups]
            order = np.argsort(at)
            at, off = at[order], off[order]
            half = 7
            smooth = np.array([np.median(off[max(0, i - half):i + half + 1]) for i in range(len(off))])
            residual.extend(off - smooth)
            out_t[rows] = d['t_ms'][rows] / 1000.0 + np.interp(d['t_ms'][rows], at, smooth)
        else:
            # never seen moving: an upload arrives shortly after its last sample was taken
            ups = stint == k
            guess = np.min(d['anchor_received'][ups] - d['anchor_t_ms'][ups] / 1000.0) - 0.1
            out_t[rows] = d['t_ms'][rows] / 1000.0 + guess
    order = np.argsort(out_t, kind='stable')
    order = order[np.concatenate([[True], np.diff(out_t[order]) > 0])]

    offset = d['offset'][order].copy()
    hub = d['hub'][order].copy()
    if np.median(offset[:, 0, 0]) < 0:                 # the game's side axis points right: make x the car's left
        offset[..., 0] *= -1
        hub[..., 0] *= -1
        hub[..., 2] *= -1
    # hub: (forward . side, forward . up, up . side) -> rotation matrix with columns left, up, forward
    lx, ly, ux = hub[..., 0], hub[..., 1], hub[..., 2]
    lz = np.sqrt(np.clip(1.0 - lx ** 2 - ly ** 2, 1e-6, 1.0))
    qa = 1.0 + ly ** 2 / lz ** 2
    qb = 2.0 * ux * lx * ly / lz ** 2
    qc = ux ** 2 * (1.0 + lx ** 2 / lz ** 2) - 1.0
    uy = (-qb + np.sqrt(np.clip(qb ** 2 - 4.0 * qa * qc, 0.0, None))) / (2.0 * qa)
    uz = -(ux * lx + uy * ly) / lz
    look = np.stack([lx, ly, lz], axis=-1)
    up = np.stack([ux, uy, uz], axis=-1)
    left = np.cross(up, look)
    flags = d['flags'][order]
    # Bodywork noise: the game's own replays keep a value that follows how fast the suspension moves.
    # Fitted on a game replay (Lotus 3-Eleven, Brands Hatch): 4.5 x the fastest wheel's vertical speed
    # in m/s, smoothed over about 65 ms (correlation 0.76 with the game's value).
    ts = out_t[order]
    step = np.maximum(np.diff(ts), 1e-3)
    rate = np.abs(np.diff(offset[..., 1], axis=0)).max(axis=1) / step
    rate[step > 0.5] = 0.0                              # across a gap, or a parked car sampled every 2 s
    noise = np.zeros(len(ts))
    level = 0.0
    for k in range(len(rate)):
        level += (1.0 - np.exp(-step[k] / 0.065)) * (rate[k] - level)
        noise[k + 1] = level
    noise *= 4.5
    if known.any():
        log('  %sdetail: %d samples in %d stint(s), clock tied to the server by %d of %d uploads (spread %.0f ms)' % (
            label, len(order), len(np.unique(stint)), known.sum(), len(known),
            1000.0 * np.std(residual) if residual else float('nan')))
    else:
        log('  %sdetail: %d samples, car never seen moving: timing is approximate' % (label, len(order)))
    return dict(t=out_t[order], offset=offset, hub=np.stack([left, up, look], axis=-1), wav=d['wav'][order],
                steer=d['steer'][order], gas=d['pedals'][order][:, 0], brake=d['pedals'][order][:, 1],
                clutch=d['pedals'][order][:, 2],
                has_pedals=d['has_pedals'][order].astype('f8'), dirt=d['dirt'][order], damage=d['damage'][order],
                fuel=d['fuel'][order] * 255.0, body_dirt=d['body_dirt'][order],
                lights=(flags & 1).astype('f8'), horn=((flags >> 1) & 1).astype('f8'),
                body_noise=noise, has_slip=d['has_slip'][order].astype('f8'), load=d['load'][order],
                nd_slip=d['nd_slip'][order], slip_ratio=d['slip_ratio'][order])


def phase_flag(t, status, phase, bit):
    """A status flag that CSP sends only in one phase of its 2-bit counter (status bits 15-16 count 0..3,
    one step per update): 0/1 per sample, the last value seen in that phase carried over the others.
    Found 21 Nov 2026: bit 26 (car.extraD) comes only in phase 0, bits 18 and 24 only in phase 3."""
    status = np.asarray(status).astype(np.int64)
    order = np.argsort(t, kind='stable')
    st = status[order]
    mine = ((st >> 15) & 3) == phase
    idx = np.where(mine, np.arange(len(st)), -1)
    np.maximum.accumulate(idx, out=idx)
    v = np.where(idx >= 0, (st[np.clip(idx, 0, None)] >> bit) & 1, 0)
    out = np.empty(len(st), dtype=np.int64)
    out[order] = v
    return out


def car_laps(events):
    """A car's laps as (t, lap ms, cuts), oldest first, from both feeds. The websocket's laps (recorder.py)
    carry an exact time but no cuts, and when NumLaps went up by more than one between two looks only the
    last of them; ACSM's session log has every lap with its cuts, at whole seconds (truncated: on 27 Nov
    2026 the websocket's time was 0.03-1.0 s after the log's). A log lap is the same lap as a websocket
    one within 5 s and 2 ms; it gives that lap its cuts. A log lap the websocket does not have is added,
    at the log's time + 0.5 s."""
    logs = [e for e in events if e['type'] == 'lap_log' and e.get('lap_ms', 0) > 0]
    used, out = set(), []
    for e in events:
        if e['type'] != 'lap' or e.get('lap_ms', 0) <= 0:
            continue
        cuts = int(e.get('cuts') or 0)
        for k, x in enumerate(logs):
            if k not in used and abs(x['t'] - e['t']) <= 5 and abs(x['lap_ms'] - e['lap_ms']) <= 2:
                used.add(k)
                cuts = cuts or int(x.get('cuts', 0))
                break
        out.append((e['t'], e['lap_ms'], cuts))
    out += [(x['t'] + 0.5, x['lap_ms'], int(x.get('cuts', 0))) for k, x in enumerate(logs) if k not in used]
    return sorted(out)


DETAIL_MARGIN_S = 600.0     # own-car detail received this long before or after a file is prepared with it


def detail_window(d, a, b):
    """One car's detail (detail.load_detail) cut to the uploads received from unix time a to b. Each
    file of a long session needs only its own stretch: preparing all of it for every hourly file made
    the time and memory grow with the session's length (28 Nov 2026: 1.3 GB for one hour with 12 cars
    in 10-minute files). The clock is tied to the server's one upload at a time, so a margin of a few
    minutes gives the same result."""
    keep = (d['received'] >= a) & (d['received'] <= b)
    if keep.all():
        return d
    ups = (d['anchor_received'] >= a) & (d['anchor_received'] <= b)
    out = {}
    for k, v in d.items():
        if k.startswith('anchor_'):
            out[k] = v[ups]
        elif isinstance(v, np.ndarray) and len(v) == len(keep):
            out[k] = v[keep]
        else:
            out[k] = v
    return out


MIN_CREW_S = 60.0   # a driver in a car for less of a file than this is left out of its name (the 30 s overlap)


def short_name(name):
    """"David Czemmel" -> "D. Czemmel"; one-word names, and names not starting with a letter (a tag such
    as "[RAC] ..."), stay as they are."""
    words = name.split()
    if len(words) < 2 or not words[0][:1].isalpha():
        return name
    return '%s. %s' % (words[0][0], words[-1])


def crew_name(crew):
    """The one name a replay holds for a car: its driver, or everyone who drove it, shortened."""
    crew = [n for n in crew if n]
    if len(crew) <= 1:
        return crew[0] if crew else ''
    return ' / '.join(short_name(n) for n in crew)


def build_cars(meta, events, samples, cars_dir, t_from, t_to, log=print, detail=None):
    cars = []
    margin = 10.0
    in_window = (samples['t'] >= t_from - margin) & (samples['t'] <= t_to + margin)
    for entry in meta['cars']:
        cid = entry['id']
        geo = None
        for folder in (cars_dir or '').split(os.pathsep):         # several folders: the first that has the car
            geo = car_geometry(folder, entry['model']) if folder else None
            if geo is not None:
                break
        s = samples[in_window & (samples['car'] == cid)]
        mine = [e for e in events if e.get('car') == cid]

        # who drove, and when nobody did
        absent, spans, name_time = [], [], {}
        info = {}
        connected_from, driver = None, ''
        had_connection_events = any(e['type'] in ('connect', 'disconnect') for e in mine)
        last_gone = -np.inf
        for e in mine:
            if e['type'] == 'connect':
                if connected_from is None:
                    absent.append((last_gone, e['t']))
                else:
                    spans.append((connected_from, e['t'], driver))
                connected_from, driver = e['t'], e.get('driver', '')
                info[driver] = e
            elif e['type'] == 'disconnect' and connected_from is not None:
                spans.append((connected_from, e['t'], driver))
                connected_from, last_gone = None, e['t']
        if connected_from is not None:
            spans.append((connected_from, np.inf, driver))
        elif had_connection_events:
            absent.append((last_gone, np.inf))
        first_in = {}
        for a, b, name in spans:
            inside = max(0.0, min(b, t_to) - max(a, t_from))
            name_time[name] = name_time.get(name, 0.0) + inside
            if inside > 0:
                first_in.setdefault(name, max(a, t_from))
        # The replay has room for one name per car: everyone who drove it in this stretch, in the order they
        # did (a driver swap), shortened; nation and team from whoever drove most.
        main = max(name_time, key=name_time.get) if name_time and max(name_time.values()) > 0 else \
            (spans[-1][2] if spans else '')
        crew = sorted((n for n in first_in if n and name_time[n] >= MIN_CREW_S), key=first_in.get) or [main]
        who = info.get(main, {})

        car_samples, car_detail = None, None
        if len(s):
            t = retime(np.array(s['t']), np.array(s['client_ts']))
            if meta.get('steer_unit') == 'deg':
                steer, wheel_angle = s['steer_deg'].astype('f8'), None
            else:
                steer, wheel_angle = decode_steering(s['steer'], s['wheel_angle'], (geo or {}).get('steer_ratio'))
            car_samples = dict(t=t, pos=s['pos'], rot=s['rot'], vel=s['vel'], rpm=s['rpm'], gear=s['gear'],
                               steer=steer, gas=s['gas'], wheel_angle=wheel_angle,
                               brake=np.where(s['status'] & STATUS_BRAKE_LIGHTS, 255, 0),
                               slip=(s['status'][:, None] >> np.arange(4)) & 1,
                               extra_d=phase_flag(t, s['status'], 0, 26))
            if detail and cid in detail:
                order = np.argsort(t, kind='stable')
                mine_detail = detail_window(detail[cid], t_from - DETAIL_MARGIN_S, t_to + DETAIL_MARGIN_S)
                car_detail = prepare_detail(mine_detail, t[order], s['pos'][order].astype('f8'),
                                            s['vel'][order].astype('f8'), log, 'car %d ' % cid)
        laps = car_laps(mine)
        car = ar.Car(entry['model'], entry.get('skin', ''), crew_name(crew), who.get('nation', entry.get('nation', '')),
                     who.get('team', entry.get('team', '')), samples=car_samples, laps=laps,
                     absent=[(a, b) for a, b in absent if b > t_from - margin and a < t_to + margin],
                     geometry=geo, detail=car_detail)
        car.crew = [n for n in crew if n]
        cars.append(car)
        if cars_dir and geo is None:
            log('  no car data for %s: generic wheels' % entry['model'])
    return cars


def stretches(t_from, t_to, step, overlap, merge_tail):
    """(start, end) of each file: a new file every `step` seconds, each running `overlap` seconds into the
    next. A last stretch shorter than `merge_tail` goes into the file before it instead: a 60-minute
    qualifying runs a few minutes over (last laps, then the results screen), and that should not be a file
    of its own."""
    out = []
    a = t_from
    while a < t_to - 1.0:
        b = min(a + step + overlap, t_to)
        if t_to - b < merge_tail:
            b = t_to
        out.append((a, b))
        if b >= t_to:
            break
        a += step
    return out


def time_of_day(meta, start, a, b, sun_override=None, mult_override=None):
    """((sun angle at a, at b), (seconds since midnight at a, at b)) for frames from unix time a to b.

    The sun angle at the journal's start_unix comes from the journal (or the override, or 0 = 13:00), and
    runs at time_mult: the journal's, else the weather string's "_mult=", else 1. AC's sun angle stops at
    +-80 (08:00 to 18:00); the time of day for CSP does not."""
    sun = sun_override if sun_override is not None else meta.get('sun_angle')
    sun = 0.0 if sun is None else float(sun)
    mult = mult_override if mult_override is not None else meta.get('time_mult')
    if mult is None:
        mult = weather_time_mult(meta.get('weather'))
    mult = 1.0 if mult is None else float(mult)
    angles = tuple(sun + (x - start) * mult * 16.0 / 3600.0 for x in (a, b))
    return (tuple(float(np.clip(s, -80, 80)) for s in angles),
            tuple(ar.sun_angle_to_time_of_day(s) for s in angles))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('journal')
    p.add_argument('--out', default='.')
    p.add_argument('--cars')
    p.add_argument('--from', dest='t_from', type=float)
    p.add_argument('--to', dest='t_to', type=float)
    p.add_argument('--split-minutes', type=float, default=60.0)
    p.add_argument('--overlap-s', type=float, default=30.0)
    p.add_argument('--merge-tail-minutes', type=float, default=10.0)
    p.add_argument('--interval-ms', type=float, default=60.0)
    p.add_argument('--name')
    p.add_argument('--detail', help="own-car detail file (default: detail.bin in the journal folder, if any)")
    p.add_argument('--info', action='store_true', help='write <file>.json with its time span and drivers')
    p.add_argument('--sun-angle', type=float, help="sun angle at start_unix, overrides the journal's")
    p.add_argument('--time-mult', type=float, help="time-of-day multiplier, overrides the journal's")
    args = p.parse_args(argv)

    meta, events, samples = read_journal(args.journal)
    if not len(samples):
        sys.exit('the journal has no samples')
    detail = load_detail(args.detail or os.path.join(args.journal, 'detail.bin'))
    start = meta.get('start_unix') or float(samples['t'][0])
    first, last = float(samples['t'].min()), float(samples['t'].max())

    def absolute(v, default):
        if v is None:
            return default
        return v if v > 1e8 else start + v

    t_from, t_to = absolute(args.t_from, first), absolute(args.t_to, last)
    if t_to <= t_from:
        sys.exit('nothing to write: --to is not after --from')
    step = args.split_minutes * 60.0 if args.split_minutes > 0 else t_to - t_from
    prefix = args.name or '%s_%s' % (meta.get('session', 'SESSION'), meta['track'])
    os.makedirs(args.out, exist_ok=True)
    dt = args.interval_ms / 1000.0
    for a, b in stretches(t_from, t_to, step, args.overlap_s, args.merge_tail_minutes * 60.0):
        cars = summary = seen = None    # the previous file's cars go before this file's are built
        cars = build_cars(meta, events, samples, args.cars, a, b, detail=detail)
        # Only cars that were driven in this stretch, the earliest first: the game opens a replay on its
        # first car, and an entry-list slot nobody used would leave it looking at an empty car.
        def first_seen(car):
            t = car.s['t'] if car.s is not None else np.empty(0)
            t = t[(t >= a) & (t <= b)]
            return float(t[0]) if len(t) else None
        seen = [(first_seen(c), k, c) for k, c in enumerate(cars)]
        cars = [c for t, k, c in sorted((t, k, c) for t, k, c in seen if t is not None)] or cars[:1]
        frames = int((b - a) / dt) + 1
        sun_angle, tod = time_of_day(meta, start, a, a + (frames - 1) * dt, args.sun_angle, args.time_mult)
        stamp = time.strftime('%Y%m%d-%H%M%S', time.gmtime(a))
        path = os.path.join(args.out, '%s_%s.acreplay' % (prefix, stamp))
        summary = ar.write_replay(path, meta['track'], meta.get('layout', ''), cars, a, frames, args.interval_ms,
                                  meta.get('weather', ''), sun_angle, is_race=meta.get('is_race', True),
                                  session=meta.get('session'), time_of_day=tod, ambient=meta.get('ambient_c'),
                                  road=meta.get('road_c'))
        shown = sum(1 for c in summary['cars'] if c['frames_present'])
        detailed = sum(1 for c in summary['cars'] if c['frames_detailed'])
        if args.info:
            drivers = []
            for car, c in zip(cars, summary['cars']):
                if c['frames_present']:
                    drivers += [n for n in car.crew if n not in drivers]
            with open(path + '.json', 'w', encoding='utf8') as f:
                json.dump(dict(start_unix=a, end_unix=b, drivers=drivers), f)
        print('%s: %s to %s UTC, %d frames, %d of %d cars seen, %d with own-car detail, %.0f MB' % (
            path, time.strftime('%H:%M:%S', time.gmtime(a)), time.strftime('%H:%M:%S', time.gmtime(b)),
            frames, shown, len(cars), detailed, summary['size'] / 1e6))


if __name__ == '__main__':
    main()
