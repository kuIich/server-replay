"""Checks which own-car detail uploads the recorder accepts (Recorder.accept_detail), without a server.

    python tests/test_recorder.py          (needs websockets, as recorder.py does)

The case from 21 Nov 2026: a driver's uploads come from another address than the game (IPv6 through
Cloudflare), so they are matched by position; at 19:44 some of them failed that check while the driver
was racing and the script paused for a minute. Once an address has matched a car it is remembered.
"""
import os
import sys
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


if __name__ == '__main__':
    main()
