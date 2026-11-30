"""Checks the recorder's live window for viewers: GET /info and GET /live?seconds=N on the detail port, and
recorder.build_live behind them (what the Replay Scrubber's "From the server" clip source downloads).

    python tests/test_live.py          (needs numpy and websockets, as recorder.py does)

A journal with three entry-list slots is written as the recorder would (two cars driving straight lines at 30 Hz,
one slot empty), then the last seconds are asked for the way the Replay Scrubber does. The answer must be an
.acreplay with every slot in slot order, 60 ms frames, the cars where the samples put them, the empty slot hidden,
and the age header right.
"""
import asyncio
import gc
import http.client
import json
import os
import shutil
import sys
import tempfile
import time
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import numpy as np      # noqa: E402
import acreplay as ar   # noqa: E402
import journal          # noqa: E402
import recorder         # noqa: E402

HZ, SECONDS = 30, 20.0
SPEED = {0: 20.0, 1: 25.0}      # slot -> m/s along x; slot 2 is never driven
DT = recorder.LIVE_INTERVAL_MS / 1000.0


def make_journal(folder):
    t0 = time.time() - SECONDS
    cars = [dict(id=0, model='car_a', skin='s0'), dict(id=1, model='car_b', skin='s1'), dict(id=2, model='car_a', skin='s2')]
    w = journal.JournalWriter(folder, 'track_x', 'layout_y', cars, session='RACE', is_race=True, start_unix=t0)
    w.event(t0, 'connect', 0, driver='Alice')
    w.event(t0, 'connect', 1, driver='Bob')
    for i in range(int(SECONDS * HZ)):
        t = t0 + i / HZ
        for car, v in SPEED.items():
            w.sample(t, car, (v * (t - t0), 10.0, 5.0 * car), (0.0, 0.0, 0.0), (v, 0.0, 0.0), 5000, 3, steer=127,
                     gas=200, status=0, client_ts=int((t - t0) * 1000))
    w.flush()
    return w, t0


def check_bytes(data, t_end, frames, t0, tolerance_m=0.5):
    """The .acreplay bytes hold every slot, the driven cars on their lines, the empty slot hidden."""
    fd, path = tempfile.mkstemp(suffix='.acreplay')
    os.close(fd)
    with open(path, 'wb') as f:
        f.write(data)
    def inspect(r):     # a function of its own, so the memory-mapped arrays are gone before the map is closed
        assert [c['model'] for c in r.cars] == ['car_a', 'car_b', 'car_a'], r.cars
        assert [c['driver'] for c in r.cars] == ['Alice', 'Bob', ''], [c['driver'] for c in r.cars]
        assert r.interval_ms == recorder.LIVE_INTERVAL_MS and r.num_frames == frames, (r.interval_ms, r.num_frames, frames)
        assert not r.csp_off, 'a live window has no CSP section'
        T = t_end - (frames - 1 - np.arange(frames)) * DT
        for car, v in SPEED.items():
            b = r.frames(r.cars[car])['b']
            assert b['present'].all(), 'car %d hidden on %d frames' % (car, (~b['present'].astype(bool)).sum())
            err = np.abs(b['pos'][:, 0] - v * (T - t0))
            assert err.max() < tolerance_m, 'car %d is %.2f m off its line' % (car, err.max())
            assert abs(float(b['vel'][frames // 2][0]) - v) < 0.2, b['vel'][frames // 2]
            assert float(b['pos'][frames // 2][2]) == 5.0 * car
        assert not r.frames(r.cars[2])['b']['present'].any(), 'the empty slot must be hidden'

    r = ar.Replay(path)
    try:
        inspect(r)
    finally:
        del r               # the reader holds arrays over its memory map: drop everything, then the file can go
        gc.collect()
        os.remove(path)


def direct(folder, t0):
    now = time.time()
    t_to = now - recorder.LIVE_LAG_S
    data, t_end, frames = recorder.build_live(folder, t_to - 10.0, t_to)
    assert frames == int(10.0 / DT) + 1 and abs(t_end - (t_to - 10.0 + (frames - 1) * DT)) < 1e-6
    check_bytes(data, t_end, frames, t0)
    # a window from before the recording: no samples
    try:
        recorder.build_live(folder, t0 - 100, t0 - 50)
    except LookupError:
        pass
    else:
        raise AssertionError('a window without samples must raise LookupError')
    print('  build_live: %d frames, %.1f MB, every slot kept, lines within tolerance' % (frames, len(data) / 1e6))


async def over_http(rec, t0):
    server = await asyncio.start_server(rec.detail_client, '127.0.0.1', 0, limit=8192)
    port = server.sockets[0].getsockname()[1]
    loop = asyncio.get_running_loop()

    def get(path):
        c = http.client.HTTPConnection('127.0.0.1', port, timeout=120)
        c.request('GET', path)
        r = c.getresponse()
        body = r.read()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, body

    try:
        st, h, body = await loop.run_in_executor(None, get, '/info')
        assert st == 200 and h['content-type'] == 'application/json', (st, h)
        info = json.loads(body)
        assert info['label'] == 'T' and info['recording'] and info['cars'] == 3 and info['track'] == 'track_x' \
            and info['udp_port'] == 9600 and info['connected'] == 2, info

        asked = time.time()
        st, h, body = await loop.run_in_executor(None, get, '/live?seconds=10')
        got = time.time()
        assert st == 200, (st, body[:200])
        assert h['content-type'] == 'application/octet-stream' and h['cache-control'] == 'no-store', h
        age_ms, frames = int(h['x-replay-end-age-ms']), int(h['x-replay-frames'])
        assert float(h['x-replay-interval-ms']) == recorder.LIVE_INTERVAL_MS
        assert frames == int(10.0 / DT) + 1, frames
        assert recorder.LIVE_LAG_S * 1000 <= age_ms <= (got - asked + recorder.LIVE_LAG_S) * 1000 + 50, (age_ms, got - asked)
        # the viewer's rule: the last frame is `age` old at the time of the response
        check_bytes(body, got - age_ms / 1000.0, frames, t0, tolerance_m=25.0 * (got - asked) + 1.0)

        st, _, body = await loop.run_in_executor(None, get, '/live?seconds=1')     # clamped to the minimum
        assert st == 200 and int(_['x-replay-frames']) == int(recorder.LIVE_MIN_S / DT) + 1
        st, _, _ = await loop.run_in_executor(None, get, '/live?seconds=abc')
        assert st == 400, st
        st, _, _ = await loop.run_in_executor(None, get, '/nothing')
        assert st == 404, st
        st, _, body = await loop.run_in_executor(None, get, '//info')      # what Apache's ProxyPass forwards
        assert st == 200 and json.loads(body)['label'] == 'T', (st, body[:80])
        st, h2, _ = await loop.run_in_executor(None, get, '//live?seconds=10')
        assert st == 200 and int(h2['x-replay-frames']) == int(10.0 / DT) + 1, st
        st, _, body = await loop.run_in_executor(None, get, '/live?seconds=10&from=before')
        assert st == 200, st

        journal_was, rec.journal = rec.journal, None
        st, _, body = await loop.run_in_executor(None, get, '/live')
        assert st == 503 and b'no session' in body, (st, body)
        st, _, body = await loop.run_in_executor(None, get, '/info')
        assert st == 200 and json.loads(body)['recording'] is False
        rec.journal = journal_was
        print('  HTTP: /info, /live (age %d ms, %d frames), clamp, 400, 404, 503 as expected' % (age_ms, frames))
    finally:
        server.close()
        await server.wait_closed()


def main():
    folder = tempfile.mkdtemp(prefix='rac_live_')
    try:
        w, t0 = make_journal(folder)
        direct(folder, t0)
        rec = recorder.Recorder(types.SimpleNamespace(label='T'))
        rec.udp_port = 9600
        rec.journal = w
        rec.connected = {0: 'Alice', 1: 'Bob'}
        asyncio.run(over_http(rec, t0))
        assert rec.live_served == 4, rec.live_served
        w.close()
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    print('LIVE OK: the recorder serves the last seconds of a running session as a replay the Replay Scrubber can read')


if __name__ == '__main__':
    main()
