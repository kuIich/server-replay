"""build_spectator.py [version]: packs the spectator package into dist/rac-spectator-<version>.zip (a folder
rac-spectator/ to unpack inside an ACSM folder). The version defaults to `git describe`."""
import os
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE = ['spectator.py', 'mirror.py', 'recorder.py', 'journal.py', 'acsm_log.py', 'detail.py', 'miniws.py', 'relay.py']
EXTRA = ['README.md', 'install.sh', 'docker-compose.yml', 'spectator.ini.example']


def main():
    version = sys.argv[1] if len(sys.argv) > 1 else subprocess.run(
        ['git', 'describe', '--always', '--dirty=+changes'], cwd=ROOT, capture_output=True, text=True).stdout.strip() \
        or 'dev'
    os.makedirs(os.path.join(ROOT, 'dist'), exist_ok=True)
    out = os.path.join(ROOT, 'dist', 'rac-spectator-%s.zip' % version.replace('+', '-'))
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        def add(name, data, mode):
            info = zipfile.ZipInfo('rac-spectator/' + name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100000 | mode) << 16
            z.writestr(info, data.replace(b'\r\n', b'\n'))
        for name in CODE:
            with open(os.path.join(ROOT, name), 'rb') as f:
                add(name, f.read(), 0o755 if name == 'spectator.py' else 0o644)
        for name in EXTRA:
            with open(os.path.join(ROOT, 'package', name), 'rb') as f:
                add(name, f.read(), 0o755 if name.endswith('.sh') else 0o644)
        add('VERSION', (version + '\n').encode(), 0o644)
    print(out)


if __name__ == '__main__':
    main()
