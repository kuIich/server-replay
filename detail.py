"""Own-car detail uploaded by client/rac_replay_detail.lua: the upload format (version 3; version 2
uploads are still accepted and read), how the server keeps it, and how make_replay.py reads it back.

One upload (the body of an HTTP POST), little endian:

    header, 28 bytes:
        4s  magic "RACD"
        u8  format version (3; 2 = the same without the tyre load and slip at the end of a sample)
        u8  level: 2 = full, 1 = no pedals (the four pedal bytes are 0 and mean nothing). 0 is never sent.
        u8  car: the driver's entry-list index, the same id the journal uses
        u8  sample size in bytes (102; version 2: 78)
        u8  session index (0-based, as the game counts practice / qualifying / race)
        3x  reserved
        u16 sample count
        2x  reserved
        i32*3 world position of the car's physics body at the LAST sample, mm
    samples, 102 bytes each:
        i32    t          ms on the game's session clock, shared by all clients (may be negative before
                          the start, restarts with each session)
        i16    steer      steering wheel angle, 0.1 degree
        u8     gas, brake, clutch, handbrake      0..255; clutch 255 = pedal fully pressed
        i16*12 wheel centres FL, FR, RL, RR: offset from the car's physics body along its side, up and
               forward axes, mm
        i16*12 wheel hubs FL, FR, RL, RR: (hub forward . car side), (hub forward . car up),
               (hub up . car side), each times 32767
        i16*4  wheel angular speed, 0.1 rad/s
        u8*4   tyre dirt on the replay's scale: the game's tyreDirty (0..20) x 12.75. Uploads made
               before 2026-11-16 15:00 UTC used x 255 and saturate; only test files have that.
        u8*5   damage zones, km/h of the hardest hit (capped at 255)
        u8     fuel, 0..255 of a full tank
        u8     dirt on the bodywork, 0..255
        u8     flags: 1 headlights, 2 horn, 4 in pit lane
      version 3 only (the replay needs these for tyre scrub and squeal sounds):
        u16*4  tyre load FL, FR, RL, RR, N
        u16*4  tyre slip (the game's ndSlip: 1 = at the limit of grip), x 1000
        i16*4  tyre slip ratio, x 10000

A parked car is sampled every 2 s only, so samples are not evenly spaced: always use t.

The data is self-reported by the driver's game. Check `car` against who is connected from the sending
address before trusting an upload, and never let it override positions or contacts.

Storage in a journal folder: detail.bin, a run of (f64 unix time received, u32 length, upload bytes).
Receiving and storing needs only the standard library; load_detail() needs numpy.
"""
import os
import struct

MAGIC = b'RACD'
VERSION = 3
HEADER = struct.Struct('<4sBBBBB3xH2x3i')
SAMPLE_V2 = struct.Struct('<ih4B12h12h4h4B5BBBB')
SAMPLE = struct.Struct('<ih4B12h12h4h4B5BBBB4H4H4h')
SAMPLES = {2: SAMPLE_V2, 3: SAMPLE}
STORED = struct.Struct('<dI')
assert HEADER.size == 28 and SAMPLE_V2.size == 78 and SAMPLE.size == 102

LEVEL_NO_PEDALS, LEVEL_FULL = 1, 2
MAX_UPLOAD_BYTES = 64 * 1024


def parse_header(body):
    """Validates an upload and returns its header as a dict. Raises ValueError for anything else."""
    if len(body) < HEADER.size or len(body) > MAX_UPLOAD_BYTES:
        raise ValueError('bad upload size %d' % len(body))
    magic, version, level, car, sample_size, session, count, x, y, z = HEADER.unpack_from(body, 0)
    if magic != MAGIC or version not in SAMPLES:
        raise ValueError('not a detail upload of a known version')
    if level not in (LEVEL_NO_PEDALS, LEVEL_FULL) or sample_size != SAMPLES[version].size:
        raise ValueError('bad level %d or sample size %d' % (level, sample_size))
    if len(body) != HEADER.size + count * sample_size:
        raise ValueError('%d samples do not fit %d bytes' % (count, len(body)))
    return dict(version=version, level=level, car=car, session=session, count=count,
                has_pedals=level == LEVEL_FULL, has_slip=version >= 3,
                last_position=(x / 1000.0, y / 1000.0, z / 1000.0))


def parse_upload(body):
    """Returns (header dict, list of sample dicts): for looking at uploads; the converter uses load_detail."""
    header = parse_header(body)
    samples = []
    for v in SAMPLES[header['version']].iter_unpack(body[HEADER.size:]):
        samples.append(dict(
            t_ms=v[0], steer_deg=v[1] / 10.0, gas=v[2], brake=v[3], clutch=v[4], handbrake=v[5],
            wheel_offset_m=[[c / 1000.0 for c in v[6 + 3 * w:9 + 3 * w]] for w in range(4)],
            hub=[[c / 32767.0 for c in v[18 + 3 * w:21 + 3 * w]] for w in range(4)],
            wheel_rad_s=[x / 10.0 for x in v[30:34]],
            tyre_dirt=list(v[34:38]), damage_kmh=list(v[38:43]),
            fuel=v[43] / 255.0, body_dirt=v[44], headlights=bool(v[45] & 1), horn=bool(v[45] & 2),
            in_pit_lane=bool(v[45] & 4)))
        if header['has_slip']:
            samples[-1].update(tyre_load_n=list(v[46:50]), nd_slip=[x / 1000.0 for x in v[50:54]],
                               slip_ratio=[x / 10000.0 for x in v[54:58]])
    return header, samples


def encode_upload(level, car, session, samples, last_position=(0.0, 0.0, 0.0)):
    """The inverse of parse_upload, for tests and for making detail out of a game replay.
    samples: tuples in SAMPLE's field order: 58 integers each, or 46 for a version 2 upload."""
    version = 2 if samples and len(samples[0]) == 46 else VERSION
    fmt = SAMPLES[version]
    head = HEADER.pack(MAGIC, version, level, car, fmt.size, session, len(samples),
                       *(int(round(c * 1000.0)) for c in last_position))
    return head + b''.join(fmt.pack(*s) for s in samples)


def store_upload(journal_folder, received_unix, body):
    """Validates an upload and appends it to the journal's detail.bin. Returns its header."""
    header = parse_header(body)
    with open(os.path.join(journal_folder, 'detail.bin'), 'ab') as f:
        f.write(STORED.pack(received_unix, len(body)) + body)
    return header


def read_stored(path):
    """Yields (received unix time, upload bytes) for every valid upload in a detail.bin file."""
    if not os.path.isfile(path):
        return
    with open(path, 'rb') as f:
        while True:
            head = f.read(STORED.size)
            if len(head) < STORED.size:
                return
            received, length = STORED.unpack(head)
            if length > MAX_UPLOAD_BYTES:
                return                          # not a length: the file is damaged from here on
            body = f.read(length)
            if len(body) < length:
                return                          # cut off by a crash
            try:
                parse_header(body)
            except ValueError:
                continue
            yield received, body


def load_detail(path):
    """Everything in a detail.bin, per car: {car id: dict of numpy arrays, one entry per sample}.

    t_ms, session, received (unix time the upload holding the sample arrived), has_pedals,
    steer (degrees), pedals (n, 4), offset (n, 4, 3) metres, hub (n, 4, 3), wav (n, 4) rad/s,
    dirt (n, 4), damage (n, 5), fuel (0..1), body_dirt, flags; has_slip and, where it is true,
    load (n, 4) N, nd_slip (n, 4), slip_ratio (n, 4) (zeros elsewhere); and per upload: anchor_t_ms,
    anchor_pos (n, 3), anchor_received: the car's world position at the upload's last sample.
    """
    import numpy as np
    v2 = [('t', '<i4'), ('steer', '<i2'), ('pedals', 'u1', (4,)), ('offset', '<i2', (4, 3)),
          ('hub', '<i2', (4, 3)), ('wav', '<i2', (4,)), ('dirt', 'u1', (4,)), ('damage', 'u1', (5,)),
          ('fuel', 'u1'), ('body_dirt', 'u1'), ('flags', 'u1')]
    dtype = np.dtype(v2 + [('load', '<u2', (4,)), ('nd_slip', '<u2', (4,)), ('slip_ratio', '<i2', (4,))])
    dtypes = {2: np.dtype(v2), 3: dtype}
    assert all(dtypes[v].itemsize == SAMPLES[v].size for v in SAMPLES)
    parts = {}
    for received, body in read_stored(path):
        h = parse_header(body)
        if h['count']:
            rows = np.frombuffer(body, dtype=dtypes[h['version']], offset=HEADER.size)
            if h['version'] == 2:                      # the same sample without tyre load and slip
                full = np.zeros(len(rows), dtype=dtype)
                for name in rows.dtype.names:
                    full[name] = rows[name]
                rows = full
            # The script (up to version 24 of 27 Nov 2026) keeps samples it has not sent yet when a new
            # session starts and sends them with the new session's first ones: the session clock goes back
            # within the upload. Only what comes after the last such step belongs to this upload's session.
            back = np.nonzero(np.diff(rows['t'].astype('i8')) < 0)[0]
            if len(back):
                rows = rows[back[-1] + 1:]
            parts.setdefault(h['car'], []).append((received, h, rows))
    out = {}
    for car, uploads in parts.items():
        a = np.concatenate([u[2] for u in uploads])
        counts = [len(u[2]) for u in uploads]
        out[car] = dict(
            t_ms=a['t'].astype('f8'), steer=a['steer'] / 10.0, pedals=a['pedals'].astype('f8'),
            offset=a['offset'] / 1000.0, hub=a['hub'] / 32767.0, wav=a['wav'] / 10.0,
            dirt=a['dirt'].astype('f8'), damage=a['damage'].astype('f8'), fuel=a['fuel'] / 255.0,
            body_dirt=a['body_dirt'].astype('f8'), flags=a['flags'],
            load=a['load'].astype('f8'), nd_slip=a['nd_slip'] / 1000.0, slip_ratio=a['slip_ratio'] / 10000.0,
            has_slip=np.repeat([u[1]['has_slip'] for u in uploads], counts),
            session=np.repeat([u[1]['session'] for u in uploads], counts),
            received=np.repeat([u[0] for u in uploads], counts),
            has_pedals=np.repeat([u[1]['has_pedals'] for u in uploads], counts),
            anchor_t_ms=np.array([float(u[2]['t'][-1]) for u in uploads]),
            anchor_pos=np.array([u[1]['last_position'] for u in uploads]),
            anchor_received=np.array([u[0] for u in uploads]),
            anchor_session=np.array([u[1]['session'] for u in uploads]))
    return out
