"""Reads the few numbers a replay needs from an Assetto Corsa car: its data.acd, or its data/ folder.

When a car has both, the game uses data.acd (checked: a car whose two copies differ was drawn with the
archive's wheelbase and wing count), so this does too. No dependencies.
"""
import os
import struct


def _i32(v):
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


def _tdiv(a, b):
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def acd_key(folder):
    """The archive's key, made from the car's folder name (the scheme open-source readers share)."""
    c = [ord(ch) for ch in folder.lower()]
    n = len(c)
    k1 = 0
    for i in range(n):
        k1 = _i32(k1 + c[i])
    k2 = 0
    for i in range(0, n - 1, 2):
        k2 = _i32(_i32(k2 * c[i]) - c[i + 1])
    k3 = 0
    for i in range(1, n - 3, 3):
        k3 = _i32(k3 * c[i])
        k3 = _tdiv(k3, c[i + 1] + 27)
        k3 = _i32(k3 - 27 - c[i - 1])
    k4 = 0x1683
    for i in range(1, n):
        k4 = _i32(k4 - c[i])
    k5 = 66
    for i in range(1, n - 4, 4):
        k5 = _i32(_i32(_i32(k5 * (c[i] + 15)) * (c[i - 1] + 15)) + 22)
    k6 = 101
    for i in range(0, n - 2, 2):
        k6 = _i32(k6 - c[i])
    k7 = 171
    for i in range(0, n - 2, 2):
        k7 = k7 % c[i]
    k8 = 171
    for i in range(0, n - 1):
        k8 = _i32(_tdiv(k8, c[i]) + c[i + 1])
    return '-'.join(str(k & 0xFF) for k in (k1, k2, k3, k4, k5, k6, k7, k8))


def read_acd(path, folder=None):
    """Returns {lowercase file name: bytes}. `folder` is the car's folder name if `path` is elsewhere."""
    folder = folder or os.path.basename(os.path.dirname(os.path.abspath(path)))
    key = acd_key(folder).encode('ascii')
    with open(path, 'rb') as f:
        buf = f.read()
    out = {}
    o = 8 if len(buf) >= 8 and struct.unpack_from('<i', buf, 0)[0] == -1111 else 0
    while o + 4 <= len(buf):
        n = struct.unpack_from('<i', buf, o)[0]
        o += 4
        if n <= 0 or o + n + 4 > len(buf):
            raise ValueError('not a readable data.acd: ' + path)
        name = buf[o:o + n].decode('latin1')
        o += n
        ln = struct.unpack_from('<i', buf, o)[0]
        o += 4
        if ln < 0 or o + ln * 4 > len(buf):
            raise ValueError('data.acd entry runs past the end: ' + name)
        raw = buf[o:o + ln * 4:4]
        out[name.lower()] = bytes((raw[i] - key[i % len(key)]) & 0xFF for i in range(ln))
        o += ln * 4
    return out


def parse_ini(text):
    out, section = {}, {}
    for line in text.splitlines():
        for marker in (';', '//'):
            i = line.find(marker)
            if i >= 0:
                line = line[:i]
        line = line.strip()
        if line.startswith('[') and line.endswith(']'):
            section = out.setdefault(line[1:-1].strip().upper(), {})
        elif '=' in line:
            k, v = line.split('=', 1)
            section[k.strip().upper()] = v.strip()
    return out


def car_files(car_dir):
    """Returns a function name -> bytes or None for the car in `car_dir`."""
    acd_path = os.path.join(car_dir, 'data.acd')
    if os.path.isfile(acd_path):
        files = read_acd(acd_path, os.path.basename(os.path.normpath(car_dir)))
        return lambda name: files.get(name.lower())

    def from_folder(name):
        p = os.path.join(car_dir, 'data', name)
        if not os.path.isfile(p):
            return None
        with open(p, 'rb') as f:
            return f.read()
    return from_folder


def _num(ini, section, key, default=None):
    try:
        return float(ini[section][key].split(',')[0])
    except (KeyError, ValueError):
        if default is None:
            raise KeyError('%s.%s' % (section, key))
        return default


def car_geometry(cars_dir, model):
    """What the replay writer needs to draw a car, or None when the car's data cannot be read.

    wheels: FL, FR, RL, RR centres in the body frame (x to the car's left, y up, z forward), relative to
        the point the game reports as the car's position. x and z match real replays within 1 mm. y is
        the design value (BASEY); real cars sit up to 5 cm off it, depending on setup.
    radius: front, rear tyre radius. steer_ratio: steering wheel degrees per front wheel degree.
    wings: number of WING sections in aero.ini, which is the per-frame wing count the game writes.
    """
    try:
        get = car_files(os.path.join(cars_dir, model))
        raw = get('suspensions.ini')
        if raw is None:
            return None
        s = parse_ini(raw.decode('latin1'))
        wb = _num(s, 'BASIC', 'WHEELBASE')
        cg = _num(s, 'BASIC', 'CG_LOCATION')
        fx, fy, fz = _num(s, 'FRONT', 'TRACK') / 2, _num(s, 'FRONT', 'BASEY'), wb * (1 - cg)
        rx, ry, rz = _num(s, 'REAR', 'TRACK') / 2, _num(s, 'REAR', 'BASEY'), -wb * cg
        g = dict(wheels=[(fx, fy, fz), (-fx, fy, fz), (rx, ry, rz), (-rx, ry, rz)],
                 radius=(0.32, 0.32), steer_ratio=16.0, wings=0)
        raw = get('tyres.ini')
        if raw:
            t = parse_ini(raw.decode('latin1'))
            g['radius'] = (_num(t, 'FRONT', 'RADIUS', 0.32), _num(t, 'REAR', 'RADIUS', 0.32))
        raw = get('car.ini')
        if raw:
            c = parse_ini(raw.decode('latin1'))
            g['steer_ratio'] = abs(_num(c, 'CONTROLS', 'STEER_RATIO', 16.0)) or 16.0
        raw = get('aero.ini')
        if raw:
            g['wings'] = len([k for k in parse_ini(raw.decode('latin1')) if k.startswith('WING_')])
        return g
    except (OSError, ValueError, KeyError):
        return None


if __name__ == '__main__':
    import sys
    print(car_geometry(sys.argv[1], sys.argv[2]))
