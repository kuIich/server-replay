"""Checks reading ACSM's session log (acsm_log.py) into journal events, without a server.

    python tests/test_acsm_log.py          (needs websockets and numpy, as recorder.py and make_replay.py do)

The lines are from the race servers' logs of 24-27 Nov 2026 (GUIDs replaced).
"""
import json
import os
import sys
import tempfile
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import acsm_log     # noqa: E402
import journal      # noqa: E402
import make_replay  # noqa: E402
import recorder     # noqa: E402

T = 1795758476      # 2026-11-27T05:47:56Z

LINES = [
    'time="2026-11-27T05:46:44Z" level=info msg="CarID: 0 just completed split index: 0 with time 1m1.174s (2 cuts)"',
    'time="2026-11-27T05:47:16Z" level=info msg="CarID: 0 just completed split index: 1 with time 31.896s (3 cuts)"',
    'time="2026-11-27T05:47:56Z" level=info msg="CarID: 0 just completed lap: 2m12.949s (3 cuts) (splits: [61174 31896 39879])"',
    'time="2026-11-27T05:47:03Z" level=info msg="William Bay reported damage: front bumper 0.000, rear bumper 0.000, '
    'left skirt 0.000, right skirt 14.501, unknown 14.501"',
    'time="2026-11-27T05:09:05Z" level=info msg="Car: CarID: 0, Name: William Bay, GUID: 7656119800000000, '
    'Model: imsa_rs_amc_pacer changed tyres to: BFG"',
    'time="2026-11-27T05:09:06Z" level=info msg="Car: 0 reported pit status change: true"',
    'time="2026-11-27T05:09:05Z" level=info msg="Received Push To Pass for CarID: 0. Has 65535 Push to Pass left (Active: 0)"',
]


def parsing():
    got = [acsm_log.parse(x) for x in LINES]
    assert got[0] == dict(t=T - 72, type='split', car=0, index=0, split_ms=61174, cuts=2), got[0]
    assert got[1]['split_ms'] == 31896 and got[1]['cuts'] == 3
    assert got[2] == dict(t=T, type='lap_log', car=0, lap_ms=132949, cuts=3, splits_ms=[61174, 31896, 39879]), got[2]
    assert got[3] == dict(t=T - 53, type='damage', car=None, driver='William Bay',
                          zones=[0.0, 0.0, 0.0, 14.501, 14.501]), got[3]
    assert got[4]['type'] == 'tyres' and got[4]['car'] == 0 and got[4]['compound'] == 'BFG'
    assert got[5]['type'] == 'pit' and got[5]['in_pit'] is True
    assert got[6]['type'] == 'p2p' and got[6]['left'] == 65535 and got[6]['active'] is False
    # names with quotes and non-ASCII letters; lines of no interest; durations
    odd = acsm_log.parse('time="2026-11-27T05:47:03Z" level=info msg="Ali Rıza \\"Ali\\" Tuncel reported damage: '
                         'front bumper 1.5, rear bumper 0, left skirt 0, right skirt 0, unknown 1.5"')
    assert odd['driver'] == 'Ali Rıza "Ali" Tuncel', odd
    assert acsm_log.parse('time="2026-11-27T05:47:03Z" level=info msg="Clearing session data for all cars"') is None
    assert acsm_log.parse('- content/cars/x/data.acd') is None and acsm_log.parse('') is None
    for text, ms in (('44.736s', 44736), ('6m54.087s', 414087), ('1h2m3s', 3723000), ('850ms', 850), ('0s', 0)):
        assert acsm_log.duration_ms(text) == ms, (text, acsm_log.duration_ms(text))
    assert acsm_log.duration_ms('') is None and acsm_log.duration_ms('soon') is None
    print('ACSM LOG PARSE OK: split, lap with cuts, damage, tyres, pit, push to pass')


def tail():
    d = tempfile.mkdtemp()
    old = os.path.join(d, 'output_2026-11-24_18-14-14.log')
    with open(old, 'w', encoding='utf8') as f:
        f.write('before the recorder started\n')
    t = acsm_log.LogTail(d)
    assert t.read() == []                                       # what was there already is not read
    with open(old, 'a', encoding='utf8') as f:
        f.write('one\ntwo, half')
    assert t.read() == ['one']                                  # an incomplete line waits
    with open(old, 'a', encoding='utf8') as f:
        f.write(' done\nthree')                                 # the server stops mid-line
    new = os.path.join(d, 'output_2026-11-27_00-43-22.log')     # acServer restarted: a new file
    with open(new, 'w', encoding='utf8') as f:
        f.write('new one\nnew two\n')
    assert t.read() == ['two, half done', 'three', 'new one', 'new two'], t.read
    assert t.read() == []
    t.close()
    later = acsm_log.LogTail(tempfile.mkdtemp())                # no log yet: the first file is read whole
    with open(os.path.join(later.folder, 'output_2026-11-28_10-00-00.log'), 'w', encoding='utf8') as f:
        f.write('first\n')
    assert later.read() == ['first']
    later.close()
    print('ACSM LOG TAIL OK: starts at the end, waits for whole lines, follows a new file')


def into_journal():
    server = tempfile.mkdtemp()
    logs = os.path.join(server, 'assetto', 'logs', 'session')
    os.makedirs(logs)
    path = os.path.join(logs, 'output_2026-11-27_00-43-22.log')
    open(path, 'w').close()
    rec = recorder.Recorder(types.SimpleNamespace(server_dir=server))
    folder = os.path.join(tempfile.mkdtemp(), 'j')
    rec.journal = journal.JournalWriter(folder, 'track', '', [dict(id=0, model='m', skin='s')], start_unix=T - 3600)
    rec.connected = {0: 'William Bay'}
    with open(path, 'a', encoding='utf8') as f:
        f.write('\n'.join(LINES + [LINES[3], LINES[4]]) + '\n')            # damage and tyres repeated
        f.write('time="2026-11-27T05:48:00Z" level=info msg="Someone Else reported damage: front bumper 1, '
                'rear bumper 0, left skirt 0, right skirt 0, unknown 1"\n')  # not connected: left out
    rec.close_session(finished=False)                                     # reads the log before closing
    events = [json.loads(x) for x in open(os.path.join(folder, 'events.jsonl'), encoding='utf8')]
    kinds = [e['type'] for e in events]
    assert kinds == ['split', 'split', 'lap_log', 'damage', 'tyres', 'pit', 'p2p'], kinds
    assert events[3]['car'] == 0 and events[3]['driver'] == 'William Bay'
    assert rec.log_events['damage of a driver not connected once'] == 1

    # the websocket's lap of the same lap gets its 3 cuts in the replay
    lap = dict(t=T + 0.6, type='lap', car=0, lap_ms=132948, cuts=0)
    laps = make_replay.car_laps
    assert laps(events + [lap]) == [(T + 0.6, 132948, 3)], laps(events + [lap])
    assert laps(events + [dict(lap, cuts=1)]) == [(T + 0.6, 132948, 1)]
    # a lap only the log has (the websocket missed it) is added at the log's time + 0.5 s
    assert laps(events) == [(T + 0.5, 132949, 3)]
    assert laps(events + [dict(lap, lap_ms=90896)]) == [(T + 0.5, 132949, 3), (T + 0.6, 90896, 0)]
    assert laps(events + [dict(lap, t=T + 30)]) == [(T + 0.5, 132949, 3), (T + 30, 132948, 0)]
    print('ACSM LOG JOURNAL OK: events written, repeats and unknown drivers left out, cuts and missed laps reach the laps')


if __name__ == '__main__':
    parsing()
    tail()
    into_journal()
