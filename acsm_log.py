"""ACSM's session log: the lines that carry per-car data the race-control websocket does not send.

Each server instance writes <server dir>/assetto/logs/session/output_<UTC start>.log (a new file every time
acServer starts; latest.log points at it). Lines look like
    time="2026-11-27T05:47:56Z" level=info msg="CarID: 0 just completed lap: 2m12.949s (3 cuts) (splits: [61174 31896 39879])"
and carry whole-second UTC times. The ones read here, as journal events (see journal.py):

    CarID: N just completed split index: I with time <duration> (C cuts)        -> split
        C counts the cuts so far in this lap. There is no split line for the last split: the lap line has it.
    CarID: N just completed lap: <duration> (C cuts) (splits: [ms ms ms])      -> lap_log
        The websocket's laps have no cuts (recorder.py); this line does.
    <driver> reported damage: front bumper F, rear bumper R, left skirt L, right skirt Ri, unknown U  -> damage
        By driver name, not car: the recorder looks the name up among the connected cars. Each zone holds
        the hardest hit so far (km/h, as the CSP probe write-up of 27 Nov 2026 has it); U is the largest of
        the four.
    Car: CarID: N, Name: .., GUID: .., Model: .. changed tyres to: <short name>  -> tyres
    Car: N reported pit status change: true|false                             -> pit
    Received Push To Pass for CarID: N. Has L Push to Pass left (Active: A)   -> p2p (L 65535 = no limit)

Standard library only.
"""
import calendar
import glob
import os
import re

LINE = re.compile(r'time="(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.\d+)?Z?" level=\w+ msg=(?:"((?:[^"\\]|\\.)*)"|(\S+))')
DURATION = re.compile(r'(?:(\d+)h)?(?:(\d+)m(?!s))?(?:(\d+(?:\.\d+)?)s)?(?:(\d+(?:\.\d+)?)ms)?$')

SPLIT = re.compile(r'CarID: (\d+) just completed split index: (\d+) with time (\S+) \((\d+) cuts\)$')
LAP = re.compile(r'CarID: (\d+) just completed lap: (\S+) \((\d+) cuts\) \(splits: \[([\d ]*)\]\)$')
DAMAGE = re.compile(r'(.+) reported damage: front bumper ([\d.]+), rear bumper ([\d.]+), left skirt ([\d.]+), '
                    r'right skirt ([\d.]+), unknown ([\d.]+)$')
TYRES = re.compile(r'Car: CarID: (\d+), Name: .*, Model: \S+ changed tyres to: (.+)$')
PIT = re.compile(r'Car: (\d+) reported pit status change: (true|false)$')
P2P = re.compile(r'Received Push To Pass for CarID: (\d+)\. Has (\d+) Push to Pass left \(Active: (\d+)\)$')


def duration_ms(s):
    """Go duration text ('44.736s', '1m1.174s', '1h2m3s', '850ms', '0s') -> milliseconds, or None."""
    m = DURATION.match(s or '')
    if not s or not m or not any(m.groups()):
        return None
    h, mi, sec, ms = m.groups()
    return int(round(((int(h or 0) * 60 + int(mi or 0)) * 60 + float(sec or 0)) * 1000 + float(ms or 0)))


def parse(line):
    """One log line -> event dict {t, type, car, ...}, or None for lines of no interest. A damage event has
    "driver" and car None: the caller resolves the name."""
    if isinstance(line, bytes):
        line = line.decode('utf8', 'replace')
    m = LINE.match(line.strip())
    if not m:
        return None
    t = calendar.timegm(tuple(int(x) for x in m.groups()[:6]))
    msg = m.group(7)
    msg = re.sub(r'\\(.)', r'\1', msg) if msg is not None else m.group(8)
    x = SPLIT.match(msg)
    if x:
        ms = duration_ms(x.group(3))
        return None if ms is None else dict(t=t, type='split', car=int(x.group(1)), index=int(x.group(2)),
                                            split_ms=ms, cuts=int(x.group(4)))
    x = LAP.match(msg)
    if x:
        ms = duration_ms(x.group(2))
        return None if ms is None else dict(t=t, type='lap_log', car=int(x.group(1)), lap_ms=ms,
                                            cuts=int(x.group(3)), splits_ms=[int(s) for s in x.group(4).split()])
    x = DAMAGE.match(msg)
    if x:
        return dict(t=t, type='damage', car=None, driver=x.group(1),
                    zones=[round(float(v), 3) for v in x.groups()[1:]])
    x = TYRES.match(msg)
    if x:
        return dict(t=t, type='tyres', car=int(x.group(1)), compound=x.group(2))
    x = PIT.match(msg)
    if x:
        return dict(t=t, type='pit', car=int(x.group(1)), in_pit=x.group(2) == 'true')
    x = P2P.match(msg)
    if x:
        return dict(t=t, type='p2p', car=int(x.group(1)), left=int(x.group(2)), active=x.group(3) != '0')
    return None


def current_log(folder):
    """The newest output_*.log in the folder (their names sort by start time), or None."""
    files = sorted(glob.glob(os.path.join(folder, 'output_*.log')))
    return files[-1] if files else None


class LogTail:
    """Follows the newest log file in a folder: read() returns the complete lines added since the last call.
    Starts at the end of the file that is current when it is created (what came before belongs to sessions
    already recorded); a file that appears later, when acServer restarts, is read from its start, after what
    was left of the old one."""

    def __init__(self, folder):
        self.folder = folder
        self.path, self.file, self.buf = None, None, b''
        path = current_log(folder)
        if path:
            self._open(path, at_end=True)

    def _open(self, path, at_end):
        try:
            f = open(path, 'rb')
        except OSError:
            return False
        if self.file:
            self.file.close()
        if at_end:
            f.seek(0, os.SEEK_END)
        self.path, self.file, self.buf = path, f, b''
        return True

    def _drain(self):
        if not self.file:
            return []
        try:
            if os.path.getsize(self.path) < self.file.tell():     # rewritten from scratch
                self.file.seek(0)
                self.buf = b''
            chunk = self.file.read()
        except OSError:
            return []
        if not chunk:
            return []
        self.buf += chunk
        *lines, self.buf = self.buf.split(b'\n')
        return lines

    def read(self):
        lines = self._drain()
        newest = current_log(self.folder)
        if newest and newest != self.path:
            if self.buf.strip():                                # the old file's last line had no newline
                lines.append(self.buf)
            if self._open(newest, at_end=False):
                lines += self._drain()
        return [ln.decode('utf8', 'replace').rstrip('\r') for ln in lines if ln.strip()]

    def close(self):
        if self.file:
            self.file.close()
            self.file = None
