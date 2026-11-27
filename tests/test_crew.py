"""Checks the driver name a replay file gives each car (make_replay.build_cars, crew_name).

    python tests/test_crew.py          (needs numpy, as make_replay.py does)

A replay holds one name per car. After a driver swap in a stint race (a game recording of 14 Nov 2026:
26 of 37 cars left for 18-160 s and came back with the other driver) that one name has to cover the crew.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import journal       # noqa: E402
import make_replay   # noqa: E402

T = 1795000000


def main():
    sn = make_replay.short_name
    assert sn('David Czemmel') == 'D. Czemmel'
    assert sn('Federico Juan Quintero Megias') == 'F. Megias'
    assert sn('Ali Rıza "Ali" Tuncel') == 'A. Tuncel'
    assert sn('MACHINA') == 'MACHINA' and sn('[RAC] Bob Jones') == '[RAC] Bob Jones' and sn('') == ''
    assert make_replay.crew_name(['Bob Jones']) == 'Bob Jones'
    assert make_replay.crew_name(['Ann Smith', 'Bob Jones']) == 'A. Smith / B. Jones'
    assert make_replay.crew_name([]) == ''

    folder = os.path.join(tempfile.mkdtemp(), 'j')
    w = journal.JournalWriter(folder, 'track', '', [dict(id=i, model='m', skin='s') for i in range(3)], start_unix=T)
    for t, kind, car, name in [
            (T, 'connect', 0, 'Ann Smith'), (T + 1800, 'disconnect', 0, ''), (T + 1840, 'connect', 0, 'Bob Jones'),
            (T, 'connect', 1, 'Cy Low'), (T + 600, 'disconnect', 1, ''), (T + 620, 'connect', 1, 'Cy Low'),  # rejoin
            (T, 'connect', 2, 'Dee Hart'), (T + 3000, 'disconnect', 2, ''),
            (T + 3010, 'connect', 2, 'Eve Moss'), (T + 3040, 'disconnect', 2, ''),   # 30 s: left out
            (T + 3050, 'connect', 2, 'Dee Hart')]:
        w.event(t, kind, car, **(dict(driver=name, nation='CZE' if name == 'Bob Jones' else '') if name else {}))
    w.sample(T + 1, 0, (0, 0, 0), (0, 0, 0), (0, 0, 0), 1000, 2)
    w.close()
    meta, events, samples = journal.read_journal(folder)

    def names(a, b):
        cars = make_replay.build_cars(meta, events, samples, None, T + a, T + b, log=lambda *x: None)
        return [(c.driver, c.crew, c.nation) for c in cars]

    assert names(0, 3700) == [('A. Smith / B. Jones', ['Ann Smith', 'Bob Jones'], 'CZE'),   # Bob drove most
                              ('Cy Low', ['Cy Low'], ''), ('Dee Hart', ['Dee Hart'], '')], names(0, 3700)
    assert names(0, 3600)[0][2] == ''                                     # Ann drove most: her nation
    assert names(1810, 3630)[0] == ('Bob Jones', ['Bob Jones'], 'CZE')     # the swap was before this file
    assert names(0, 1830)[0] == ('Ann Smith', ['Ann Smith'], '')
    assert names(1780, 3630)[0][0] == 'Bob Jones', names(1780, 3630)    # Ann's last 20 s: under a minute
    print('CREW OK: one name per car, a swap gives "A. Smith / B. Jones", short visits and rejoins left out')


if __name__ == '__main__':
    main()
