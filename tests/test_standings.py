"""Checks the leaderboard snapshots a replay gets (acreplay._standings).

    python tests/test_standings.py          (needs numpy)

Two faults found in a review of 28 Nov 2026: a faster lap with cuts put a car first in qualifying, and
at the end of a race the cars that finished after the leader were a lap short.
"""
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import acreplay as ar   # noqa: E402


def board(groups, k):
    g = groups[k]
    return [(int(r['car']), int(r['laps'])) for r in g], [round(float(r['best']), 0) for r in g]


def main():
    # qualifying: A's 89 s lap had cuts, B's 90 s lap was clean
    cars = [ar.Car('a', 's', 'A', laps=[(100, 89000, 2), (200, 95000, 0)]), ar.Car('b', 's', 'B', laps=[(150, 90000, 0)])]
    times, groups = ar._standings(cars, 0, 1000, is_race=False)
    order, best = board(groups, -1)
    assert [c for c, _ in order] == [1, 0] and best == [90000, 95000], (order, best)
    order, best = board(groups, 1)                       # after A's cut lap only: A has no time yet
    assert [c for c, _ in order] == [0, 1] and best == [0, 0], (order, best)
    assert len(times) == 4                               # the start, then one per lap

    # a race of two laps: the leader's laps make snapshots, and the last one counts B's second lap
    cars = [ar.Car('a', 's', 'A', laps=[(100, 100000), (200, 100000)]),
            ar.Car('b', 's', 'B', laps=[(105, 105000), (210, 105000)])]
    times, groups = ar._standings(cars, 0, 1000, is_race=True)
    assert list(times[1:]) == [100, 200, 210], times
    assert board(groups, -1)[0] == [(0, 2), (1, 2)], board(groups, -1)
    assert board(groups, -2)[0] == [(0, 2), (1, 1)]      # at the leader's finish B is a lap down, as in the game

    # a file that starts after some laps: its first group has all of them, not only the leader's
    times, groups = ar._standings(cars, 150, 1000, is_race=True)
    assert board(groups, 0)[0] == [(0, 1), (1, 1)] and list(times[1:]) == [200, 210], (board(groups, 0), times)
    # and one that ends before B's last lap: no extra snapshot after the leader's
    times, groups = ar._standings(cars, 0, 205, is_race=True)
    assert list(times[1:]) == [100, 200] and board(groups, -1)[0] == [(0, 2), (1, 1)]
    # the best lap apps read from each frame skips cut laps too
    t = np.arange(0, 300, 0.1)
    z = np.zeros(len(t))
    s = dict(t=t, pos=np.c_[t, z, z], rot=np.zeros((len(t), 3)), vel=np.c_[z + 10, z, z], rpm=z + 3000, gear=z + 3,
             steer=z, gas=z, brake=z)
    path = os.path.join(tempfile.mkdtemp(), 'x.acreplay')
    ar.write_replay(path, 'track', '', [ar.Car('m', 's', 'A', samples=s, laps=[(100, 89000, 2), (200, 95000, 0)])],
                    0.0, 4000, is_race=False)
    f = ar.Replay(path).frames(0)['b']
    assert (f['bestLap'][2500], f['lastLap'][2500], f['bestLap'][3900]) == (0, 89000, 95000)
    print('STANDINGS OK: cut laps set no qualifying time, a race ends with every finisher counted')


if __name__ == '__main__':
    main()
