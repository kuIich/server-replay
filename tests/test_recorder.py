"""Checks which own-car detail uploads the recorder accepts (Recorder.accept_detail), without a server.

    python tests/test_recorder.py          (needs websockets, as recorder.py does)

The case from 21 Nov 2026: a driver's uploads come from another address than the game (IPv6 through
Cloudflare), so they are matched by position; at 19:44 some of them failed that check while the driver
was racing and the script paused for a minute. Once an address has matched a car it is remembered.
"""
import json
import os
import sys
import tempfile
import time
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import detail     # noqa: E402
import recorder   # noqa: E402

GAME = ('173.76.51.175', 55151)         # the game's UDP address of car 14
UPLOAD = '2600:4040:5cd1:9300::1'       # where its uploads come from


def upload(car, pos):
    return detail.encode_upload(detail.LEVEL_FULL, car, 1, [], last_position=pos)


def main():
    rec = recorder.Recorder(types.SimpleNamespace())
    rec.addr_car[GAME] = 14
    now = time.time()
    for k in range(30):
        rec.car_track[14].append((now - 1 + k / 30, (100.0 + k, 0.0, 50.0)))

    # 1. a car nobody drives from anywhere: rejected
    assert rec.accept_detail(UPLOAD, upload(7, (100.0, 0.0, 50.0))) == 403

    # 2. the first upload from the other address, at a spot the server just saw: accepted by position
    assert rec.accept_detail(UPLOAD, upload(14, (110.3, 0.0, 50.0))) == 204
    assert rec.detail_paths['position'] == 1

    # 3. later uploads whose position would not match (what happened at 19:44): accepted, address remembered
    assert rec.accept_detail(UPLOAD, upload(14, (500.0, 0.0, 50.0))) == 204
    assert rec.detail_paths['remembered'] == 1

    # 4. the remembered address does not let it upload for another car
    rec.addr_car[('1.2.3.4', 1)] = 20
    assert rec.accept_detail(UPLOAD, upload(20, (500.0, 0.0, 50.0))) == 403

    # 5. uploads from the game's own address need no position at all
    assert rec.accept_detail(GAME[0], upload(14, (9999.0, 0.0, 0.0))) == 204
    assert rec.detail_paths['address'] == 1

    # 6. after the car disconnects the address is forgotten: a new driver in that slot starts over
    rec.disconnect(now, 14)
    rec.addr_car[('5.6.7.8', 2)] = 14
    assert rec.accept_detail(UPLOAD, upload(14, (500.0, 0.0, 50.0))) == 403
    assert rec.upload_ip[UPLOAD] == set()
    print('RECORDER OK: position match remembered per address, forgotten on disconnect, not shared between cars')
    sessions()


def sessions():
    """Which journal a session goes to (Recorder.open_session, recorder.journal_folder). The worry: a race
    restarted within two minutes of its start must not be added to the first one's journal, which is
    already queued for publishing; a recorder restarted mid-session must go on in the same journal."""
    server = tempfile.mkdtemp()
    args = types.SimpleNamespace(server_dir=server, journals=tempfile.mkdtemp(), label='RAC5', dump=False,
                                 publish=None)
    race = dict(Track='track', TrackConfig='', Type=3)

    def recorder_with(start, info=race):
        rec = recorder.Recorder(args)
        rec.open_session(dict(info), start, {})
        return rec

    def drive(rec):
        rec.journal.sample(time.time(), 0, (1, 2, 3), (0, 0, 0), (0, 0, 0), 1000, 2)
        rec.samples += 1

    def meta(rec):
        return json.load(open(os.path.join(rec.journal.folder, 'session.json')))

    a = recorder_with('2026-11-24T18:20:00Z')
    drive(a)
    first = a.journal.folder
    a.open_session(dict(race), '2026-11-24T18:21:40Z', {})   # restarted 100 s later: a new session
    assert a.journal.folder != first, 'the restarted race went into the first race\'s journal'
    assert 'finished_unix' in json.load(open(os.path.join(first, 'session.json')))
    second = a.journal.folder
    drive(a)
    a.close_session(finished=False)                          # the recorder is restarted mid-session

    b = recorder_with('2026-11-24T18:21:40Z')                # ACSM's start: the same journal
    assert b.journal.folder == second and not meta(b)['start_estimated']
    b.close_session(finished=False)
    # no start time, worked out from the elapsed time: 30 s off ACSM's
    est = dict(race, ElapsedMilliseconds=(time.time() - recorder.parse_time('2026-11-24T18:22:10Z')) * 1000)
    c = recorder_with(None, est)
    assert c.journal.folder == second, (c.journal.folder, second)
    assert meta(c)['start_unix'] == recorder.parse_time('2026-11-24T18:21:40Z') and not meta(c)['start_estimated']
    drive(c)
    c.close_session(finished=True)
    d = recorder_with('2026-11-24T18:21:40Z')                # the same start once more: never the finished one
    assert d.journal.folder == second + '-2', d.journal.folder
    d.close_session(finished=False)
    e = recorder_with('2026-11-24T18:21:40Z')                # and a restart then resumes the -2 one
    assert e.journal.folder == second + '-2'
    e.close_session(finished=False)

    # an estimated journal is still joined by ACSM's start time within 90 s, in the running recorder
    f = recorder_with(None, dict(race, Track='other', ElapsedMilliseconds=0))
    folder = f.journal.folder
    f.open_session(dict(race, Track='other'), time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 40)), {})
    assert f.journal.folder == folder
    print('RECORDER SESSIONS OK: a restarted session gets its own journal, a restarted recorder resumes its own')
    detail_across_sessions()


def detail_across_sessions():
    """The script sends the samples it still holds from the session before with the new session's first
    ones (the clock goes back within the upload): those are not read as the new session's."""
    folder = tempfile.mkdtemp()

    def sample(t_ms):
        return (t_ms, 0) + (0,) * 4 + (0,) * 12 + (32767, 0, 0) * 4 + (0,) * 4 + (0,) * 4 + (0,) * 5 + (0, 0, 0) + \
            (0,) * 12

    old = [sample(3_600_000 + 60 * k) for k in range(20)]       # the end of a practice hour
    new = [sample(60 * k) for k in range(30)]                   # the next session's clock starts again
    detail.store_upload(folder, 100.0, detail.encode_upload(detail.LEVEL_FULL, 3, 1, old[:10]))
    detail.store_upload(folder, 103.0, detail.encode_upload(detail.LEVEL_FULL, 3, 2, old[10:] + new[:10]))
    detail.store_upload(folder, 106.0, detail.encode_upload(detail.LEVEL_FULL, 3, 2, new[10:]))
    d = detail.load_detail(os.path.join(folder, 'detail.bin'))[3]
    assert list(d['t_ms']) == [s[0] for s in old[:10] + new], list(d['t_ms'])
    assert list(d['session']) == [1] * 10 + [2] * 30 and list(d['anchor_t_ms']) == [3_600_540, 540, 1740]
    print('DETAIL SESSIONS OK: samples carried over into the next session\'s upload are left out')


if __name__ == '__main__':
    main()
