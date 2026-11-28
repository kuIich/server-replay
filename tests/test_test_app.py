"""Dry run of the offline test app (client/RacDetailTest) in LuaJIT with a stand-in for the game's API:
does it load the real script from <AC folder>/server-replay/client, write a detail.bin the converter can
read, and a raw csv? Here the AC folder is a temporary one holding a copy of client/, and the app's
Windows paths (backslashes) are turned into ones this system
opens, so the test runs from any checkout, on Windows and Linux.

    python tests/test_test_app.py        (needs numpy and lupa)
"""
import os
import shutil
import sys
import tempfile

PROJECT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
ROOT = tempfile.mkdtemp()
shutil.copytree(os.path.join(PROJECT, 'client'), os.path.join(ROOT, 'server-replay', 'client'))
sys.path.insert(0, PROJECT)
from lupa.luajit21 import LuaRuntime
import detail

docs = tempfile.mkdtemp()
lua = LuaRuntime(unpack_returned_tuples=True, encoding=None)
g = lua.globals()
g.DOCS = docs.encode()
g.ROOT = ROOT.encode()
g.py_mkdir = lambda p: os.makedirs(p.decode().replace('\\', '/'), exist_ok=True)
lua.execute(b'''
  local function here(p) return (p:gsub('\\\\', '/')) end      -- the app writes Windows paths
  local open, load = io.open, loadfile
  io.open = function(p, ...) return open(here(p), ...) end
  loadfile = function(p, ...) return load(here(p), ...) end
  store = {}
  sim = { isOnlineRace = true, isReplayActive = false, currentSessionTime = 0, currentSessionIndex = 1, time = 0 }
  local function v(x, y, z) return { x = x, y = y, z = z } end
  car = { steer = 10, gas = 0.5, brake = 0, clutch = 0, handbrake = 0, speedMs = 30, sessionID = 0, fuel = 30, maxFuel = 60,
          dirt = 0.1, headlightsActive = false, hornActive = false, isInPitlane = false,
          position = v(0, 0, 0), side = v(1, 0, 0), up = v(0, 1, 0), look = v(0, 0, 1), graphicsOffset = v(0, -0.3, 0.2),
          transform = { position = v(0, 0.3, -0.2), side = v(1, 0, 0), up = v(0, 1, 0), look = v(0, 0, 1) },
          wheels = {}, damage = { [0] = 0, 0, 0, 0, 0 } }
  for i = 0, 3 do
    car.wheels[i] = { position = v(i % 2 == 0 and 0.7 or -0.7, 0.3, i < 2 and 1.1 or -1.5), look = v(0, 0, 1), up = v(0, 1, 0),
      outside = v(i % 2 == 0 and 1 or -1, 0, 0), angularSpeed = 90, tyreDirty = 0, suspensionTravel = 0.05, camber = -1, toeIn = 0, load = 2500, ndSlip = 0.3, slipRatio = 0.01 }
  end
  ac = { getSim = function() return sim end, getCar = function() return car end,
         FolderID = { ACDocuments = 31, Root = 4 },
         getFolder = function(id) return id == 31 and DOCS or ROOT end,
         storage = function(defaults) for k, val in pairs(defaults) do if store[k] == nil then store[k] = val end end return store end,
         INIConfig = { onlineExtras = function() return setmetatable({ mapSection = function(self, name, d) return d end }, { __tostring = function() return '[SCRIPT_REPLAY_DETAIL] SCRIPT = x' end }) end } }
  io.createDir = function(p) py_mkdir(p) end
  ui = { text = function(t) shown = (shown or '') .. t .. '|' end, textWrapped = function(t) shown = (shown or '') .. t .. '|' end }
  web = { post = function() error('web.post must not be used by the test app') end }
  ac.log = function() end; ac.warn = ac.log
  script = {}
''')
lua.execute(open(os.path.join(PROJECT, 'client', 'RacDetailTest', 'RacDetailTest.lua'), encoding='utf8').read().encode('utf8'))
update = g.script.update
for k in range(90 * 12):
    t = k / 90.0
    g.sim.currentSessionTime = 100000 + t * 1000
    g.sim.time = 5000 + t * 1000
    g.car.transform.position.z = -0.2 + 30 * t          # the car drives straight on
    for i in range(4):
        g.car.wheels[i].position.z = (1.1 if i < 2 else -1.5) + 30 * t
    update(1 / 90.0)
g.script.windowMain(0.01)
print('window:', g.shown.decode())
out = os.path.join(docs, 'rac_detail_test')
files = sorted(os.listdir(out))
print('files:', files, [os.path.getsize(os.path.join(out, f)) for f in files])
d = detail.load_detail(os.path.join(out, [f for f in files if f.endswith('.bin')][0]))
c = d[0]
print('samples', len(c['t_ms']), 'wheel offsets of first sample:\n', c['offset'][0], '\nlast anchor', c['anchor_pos'][-1], 'received', c['anchor_received'][-1])
assert len(c['t_ms']) > 120 and abs(c['offset'][0][0][0] - 0.7) < 1e-3 and abs(c['offset'][0][2][2] + 1.3) < 1e-3
raw = open(os.path.join(out, [f for f in files if f.endswith('.csv')][0])).read().splitlines()
print('raw log: %d lines, %d columns in header, %d in a row' % (len(raw), len(raw[0].split(',')), len(raw[1].split(','))))
assert len(raw) >= 10 and len(raw[0].split(',')) == len(raw[1].split(','))
ex = [f for f in files if f.startswith('online_extras')]
print('extras file:', ex, open(os.path.join(out, ex[0])).read().strip() if ex else None, '| window:', g.shown.decode().split('|')[2])
assert ex and 'present' in g.shown.decode()
shutil.rmtree(docs)
shutil.rmtree(ROOT)
print('APP DRY RUN OK')
