"""Runs every test in this folder, each in its own Python process.

    python tests/run_all.py          (Windows and Linux)

Needs what requirements.txt lists. The two tests that run the CSP script in LuaJIT (test_client.py,
test_test_app.py) also need lupa; without it they are reported as skipped. Exits 1 if any test fails.
What none of these can check: how the game and CSP show a replay. That stays a test in game, on an old
(0.2.11) and a current CSP.
"""
import importlib.util
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
NEEDS_LUPA = ('test_client.py', 'test_test_app.py')


def main():
    lupa = importlib.util.find_spec('lupa') is not None
    failed, skipped = [], []
    for name in sorted(f for f in os.listdir(HERE) if f.startswith('test_') and f.endswith('.py')):
        if name in NEEDS_LUPA and not lupa:
            skipped.append(name)
            print('%-22s skipped (needs lupa)' % name)
            continue
        t = time.time()
        r = subprocess.run([sys.executable, os.path.join(HERE, name)], capture_output=True, text=True)
        ok = r.returncode == 0
        print('%-22s %s  %.1f s' % (name, 'ok' if ok else 'FAILED', time.time() - t))
        if not ok:
            failed.append(name)
            print('\n'.join('    ' + x for x in (r.stdout + r.stderr).strip().splitlines()[-25:]))
    print('%d failed, %d skipped' % (len(failed), len(skipped)) if failed or skipped else 'all passed')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
