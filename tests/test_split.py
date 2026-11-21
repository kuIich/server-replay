"""Checks how make_replay splits a session into files (make_replay.stretches).

    python tests/test_split.py          (needs numpy, as make_replay.py does)

The case from 21 Nov 2026: a 60-minute qualifying ran 63.4 minutes (final laps within 107% of the best
lap, then 90 s of results screen) and came out as a 60-minute file plus a 2.7-minute one.
"""
import calendar
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from make_replay import stretches  # noqa: E402


def t(hms):
    return calendar.timegm(time.strptime('2026-11-21 ' + hms, '%Y-%m-%d %H:%M:%S'))


def hm(pairs):
    return [(time.strftime('%H:%M:%S', time.gmtime(a)), time.strftime('%H:%M:%S', time.gmtime(b))) for a, b in pairs]


def check(name, got, want):
    ok = hm(got) == want
    print('  %-44s %s%s' % (name, hm(got), '' if ok else '   <- expected %s' % want))
    assert ok, name


def main():
    hour, overlap, tail = 3600.0, 30.0, 600.0
    check('qualifying, 60 min + 3.4 min: one file', stretches(t('18:00:43'), t('19:03:26'), hour, overlap, tail),
          [('18:00:43', '19:03:26')])
    check('race of 30 min: one file', stretches(t('19:33:24'), t('20:03:21'), hour, overlap, tail),
          [('19:33:24', '20:03:21')])
    check('practice 10:06-18:00: hourly, last 53 min kept', stretches(t('10:06:35'), t('18:00:00'), hour, overlap, tail),
          [('10:06:35', '11:07:05'), ('11:06:35', '12:07:05'), ('12:06:35', '13:07:05'), ('13:06:35', '14:07:05'),
           ('14:06:35', '15:07:05'), ('15:06:35', '16:07:05'), ('16:06:35', '17:07:05'), ('17:06:35', '18:00:00')])
    check('3 h 5 min: the last 5 min go into hour 3', stretches(t('10:00:00'), t('13:05:00'), hour, overlap, tail),
          [('10:00:00', '11:00:30'), ('11:00:00', '12:00:30'), ('12:00:00', '13:05:00')])
    check('71 min: 11 min left over is a file of its own', stretches(t('10:00:00'), t('11:11:00'), hour, overlap, tail),
          [('10:00:00', '11:00:30'), ('11:00:00', '11:11:00')])
    check('no split (step = whole span)', stretches(t('10:00:00'), t('12:30:00'), t('12:30:00') - t('10:00:00'), overlap, tail),
          [('10:00:00', '12:30:00')])
    print('SPLIT OK: tails under 10 min join the file before them')


if __name__ == '__main__':
    main()
