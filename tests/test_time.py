"""Time of day for server replays: what the recorder stores (recorder.session_time) and what the converter
makes of it (make_replay.time_of_day), against what drivers' own replays of 21 Nov 2026 showed.

    python tests/test_time.py          (needs numpy and websockets)
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import make_replay   # noqa: E402
import recorder      # noqa: E402
from journal import weather_time_mult   # noqa: E402

RACE_WEATHER = 'sol_01_clear_type=15_time=0_mult=1_start=1750496400'
PRACTICE_WEATHER = 'sol_01_clear_type=15_time=0_mult=0_start=1782896400'

assert weather_time_mult(RACE_WEATHER) == 1.0 and weather_time_mult(PRACTICE_WEATHER) == 0.0
assert weather_time_mult('x_mult=2.5_start=1') == 2.5 and weather_time_mult('3_clear') is None


def server(sun, mult=None):
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, 'assetto', 'cfg'))
    with open(os.path.join(d, 'assetto', 'cfg', 'server_cfg.ini'), 'w') as f:
        f.write('[SERVER]\nNAME=x\nSUN_ANGLE=%s\n%s' % (sun, '' if mult is None else 'TIME_OF_DAY_MULT=%s\n' % mult))
    return d


# the 21 Nov race: SUN_ANGLE 0, mult 1, 60 s from opening to lights out -> 13:01:00 at start_unix
race = recorder.session_time(dict(Type=3, WaitTime=60, WeatherGraphics=RACE_WEATHER, AmbientTemp=24, RoadTemp=30),
                             server(0, 0.1))
assert race == dict(sun_angle=0.2667, time_mult=1.0, server_sun_angle=0.0, ambient_c=24, road_c=30), race
# qualifying opens at start_unix
qual = recorder.session_time(dict(Type=2, WaitTime=60, WeatherGraphics=RACE_WEATHER), server(0))
assert qual['sun_angle'] == 0.0 and qual['time_mult'] == 1.0
# no WeatherFX string: TIME_OF_DAY_MULT
plain = recorder.session_time(dict(Type=1, WeatherGraphics='3_clear'), server(48, 2))
assert plain['sun_angle'] == 48.0 and plain['time_mult'] == 2.0
# no server_cfg.ini: nothing
assert recorder.session_time(dict(Type=1), tempfile.mkdtemp()) == {}

# converter: the race replay from 19:03:26 to 19:33:22 UTC, lights out at 19:04:26.87
start = 1795287866.87
meta = dict(sun_angle=race['sun_angle'], time_mult=race['time_mult'], weather=RACE_WEATHER)
(sa, sb), (ta, tb) = make_replay.time_of_day(meta, start, start - 60.5, start + 1735.0)
assert abs(ta - (13 * 3600 - 0.5)) < 0.01, ta              # 12:59:59.5, the session opened half a second later
assert abs(tb - (13 * 3600 + 60 + 1735)) < 0.01, tb       # 13:29:55
assert abs(sa - (-0.5 * 16 / 3600)) < 1e-4 and abs(sb - (1795 * 16 / 3600)) < 1e-4    # stored rounded to 4 places
# old journal without sun angle or mult: 13:00 at start_unix, mult from the weather string
(sa, sb), (ta, tb) = make_replay.time_of_day(dict(weather=PRACTICE_WEATHER), start, start, start + 3600)
assert ta == tb == 13 * 3600 and sa == sb == 0.0
# override, and AC's sun angle stops at 80 while CSP's time of day goes on
(sa, sb), (ta, tb) = make_replay.time_of_day(dict(weather=RACE_WEATHER), start, start, start + 7200, sun_override=64)
assert sb == 80.0 and abs(tb - 19 * 3600) < 0.01, (sb, tb)

# status flags sent in one phase of CSP's 2-bit counter are held until that phase comes again
import numpy as np   # noqa: E402
t = np.arange(12) * 0.033
phase = np.arange(12) % 4
status = (phase << 15) | np.where((phase == 0) & (np.arange(12) >= 4), 1 << 26, 0)
shuffled = np.random.default_rng(3).permutation(12)                   # samples arrive in any order
got = make_replay.phase_flag(t[shuffled], status[shuffled], 0, 26)
want = (np.arange(12) >= 4).astype(int)
assert (got == want[shuffled]).all(), got

print('TIME OK')
