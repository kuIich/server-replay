"""Runs client/rac_replay_detail.lua in LuaJIT against a stand-in for CSP's API and checks what it uploads.

    python tests/test_client.py          (needs numpy and lupa)
"""
import os
import sys
import tempfile

PROJECT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, PROJECT)
from lupa.luajit21 import LuaRuntime
import detail

SRC = open(os.path.join(PROJECT, 'client', 'rac_replay_detail.lua'), encoding='utf8').read()

MOCK = b'''
  store = {}
  sim = { isOnlineRace = true, isReplayActive = false, currentSessionTime = 0, currentSessionIndex = 2, time = 0 }
  local function v(x, y, z) return { x = x, y = y, z = z } end
  local c, s = math.cos(0.5), math.sin(0.5)
  local side, up, look = v(c, 0, s), v(0, 1, 0), v(-s, 0, c)          -- a car turned by 0.5 rad
  local origin = v(100, 5, -200)
  local function at(a, b, d) return v(origin.x + a * side.x + b * up.x + d * look.x, origin.y + a * side.y + b * up.y + d * look.y, origin.z + a * side.z + b * up.z + d * look.z) end
  local function wheel(i, a, b, d, toe)
    local n = math.sqrt(1 + toe * toe)
    return { position = at(a, b, d), look = v((look.x + toe * side.x) / n, 0, (look.z + toe * side.z) / n), up = up,
             angularSpeed = 100 + i, tyreDirty = 0.1 * i,
             load = i == 3 and 99999 or 2000 + 100 * i, ndSlip = i == 3 and 0 / 0 or 0.25 * (i + 1), slipRatio = -0.0123 * (i + 1) }
  end
  car = { steer = -123.44, gas = 1, brake = 0.5, clutch = 0.25, handbrake = 0, speedMs = 40, sessionID = 7,
          fuel = 20, maxFuel = 80, dirt = 0.2, headlightsActive = true, hornActive = false, isInPitlane = true,
          transform = { position = origin, side = side, up = up, look = look },
          wheels = { [0] = wheel(0, 0.7, -0.1, 1.3, 0), wheel(1, -0.7, -0.11, 1.3, 0.1), wheel(2, 0.72, -0.05, -1.2, 0), wheel(3, -0.72, -0.06, -1.2, 0) },
          damage = { [0] = 0, 10, 20, 300, 0 / 0 } }
  ac = { getSim = function() return sim end, getCar = function() return car end,
         storage = function(defaults) for k, v in pairs(defaults) do if store[k] == nil then store[k] = v end end return store end,
         INIConfig = { onlineExtras = function() return { mapSection = function(self, name, d) d.UPLOAD_URL = cfgUrl return d end } end } }
  extra = {}
  ui = { Icons = { Settings = 'SETTINGS' }, OnlineExtraFlags = { None = 0 }, clicked = nil,
         registerOnlineExtra = function(icon, title, avail, draw, close, flags) extra.draw, extra.close, extra.title = draw, close, title end,
         textWrapped = function() end, text = function(t) ui.lastText = t end, offsetCursorY = function() end,
         radioButton = function(label, checked) return ui.clicked ~= nil and label:find(ui.clicked, 1, true) == 1 end }
  web = { post = function(url, headers, body, cb) py_post(url, headers, body, cb) end,
          get = function(url, cb) gets = (gets or 0) + 1; cb(nil, { status = 405 }) end }
  logs = {}
  ac.log = function(...) logs[#logs + 1] = table.concat({...}, ' ') end
  ac.warn = ac.log
  script = {}
'''


def make(level=None, url='https://example.invalid/detail'):
    lua = LuaRuntime(unpack_returned_tuples=True, encoding=None)
    posts = []
    lua.globals().py_post = lambda url_, headers, body, cb: posts.append([url_, bytes(body), cb, False])
    lua.globals().cfgUrl = url.encode()
    lua.execute(MOCK)
    if level is not None:
        lua.execute(b'store.racReplayDetailLevel = %d' % level)
    lua.execute(SRC.encode('utf8'))
    return lua, posts


def run(lua, seconds, posts=None, answer=None, fps=90, t0=0.0):
    update = lua.globals().script.update
    sim = lua.globals().sim
    for k in range(int(seconds * fps)):
        sim.currentSessionTime = (t0 + k / fps) * 1000.0
        update(1.0 / fps)
        if answer:
            for p in posts:
                if not p[3]:
                    p[3] = True
                    if answer == 'ok':
                        p[2](None, lua.table_from({b'status': 200}))
                    else:
                        p[2](b'timeout', None)


def count(posts):
    return sum(detail.parse_upload(p[1])[0]['count'] for p in posts)


# 1. full level, 10 s
lua, posts = make()
run(lua, 10.0, posts, 'ok')
size = sum(len(p[1]) for p in posts)
h, s = detail.parse_upload(posts[1][1])
ts = [x['t_ms'] for p in posts for x in detail.parse_upload(p[1])[1]]
gaps = [b - a for a, b in zip(ts, ts[1:])]
print('full, 10 s: %d uploads, %d samples, spacing %d-%d ms, %.0f bytes/s' % (len(posts), len(ts), min(gaps), max(gaps), size / 10))
print(' header', h)
print(' sample', s[0])
assert h['car'] == 7 and h['level'] == 2 and h['session'] == 2
assert abs(s[0]['steer_deg'] + 123.4) < 0.06 and (s[0]['gas'], s[0]['brake'], s[0]['clutch']) == (255, 128, 64)
assert s[0]['damage_kmh'] == [0, 10, 20, 255, 0]
import numpy as np
assert np.allclose(s[0]['wheel_offset_m'], [[0.7, -0.1, 1.3], [-0.7, -0.11, 1.3], [0.72, -0.05, -1.2], [-0.72, -0.06, -1.2]], atol=0.0006), s[0]['wheel_offset_m']
assert np.allclose(s[0]['hub'], [[0, 0, 0], [0.1 / (1.01 ** 0.5), 0, 0], [0, 0, 0], [0, 0, 0]], atol=1e-4), s[0]['hub']
assert np.allclose(h['last_position'], (100, 5, -200), atol=0.001), h
assert s[0]['wheel_rad_s'][2] == 102.0 and abs(s[0]['fuel'] - 0.25) < 0.01
assert s[0]['headlights'] and not s[0]['horn'] and s[0]['in_pit_lane'] and s[0]['body_dirt'] == 51
assert h['version'] == 3 and len(posts[1][1]) == 28 + 102 * h['count']
assert s[0]['tyre_load_n'] == [2000, 2100, 2200, 65535] and s[0]['nd_slip'] == [0.25, 0.5, 0.75, 0.0], s[0]
assert np.allclose(s[0]['slip_ratio'], [-0.0123, -0.0246, -0.0369, -0.0492], atol=1e-4)

# 2. no pedals
lua, posts = make(level=1)
run(lua, 7.0, posts, 'ok')
h, s = detail.parse_upload(posts[0][1])
pedals = {(x['gas'], x['brake'], x['clutch'], x['handbrake']) for x in s}
print('no pedals: level %d, pedal bytes %s, wheels still there %s' % (h['level'], pedals, s[0]['wheel_offset_m'][0]))
assert h['level'] == 1 and pedals == {(0, 0, 0, 0)} and s[0]['wheel_offset_m'][0][0] > 0

# 3. off
lua, posts = make(level=0)
run(lua, 10.0, posts, 'ok')
print('off: %d uploads' % len(posts))
assert not posts

# 4. nothing stored yet means full
lua, posts = make()
assert lua.globals().store.racReplayDetailLevel == 2
print('default level', lua.globals().store.racReplayDetailLevel)

# 5. the settings entry
lua, posts = make()
g = lua.globals()
run(lua, 4.0, posts, 'ok')
before = len(posts)
g.ui.clicked = b'Off'; g.extra.draw(); g.ui.clicked = None; g.extra.close(False)
assert g.store.racReplayDetailLevel == 2, 'Cancel must not change the level'
g.ui.clicked = b'Off'; g.extra.draw(); g.ui.clicked = None; g.extra.close(True)
assert g.store.racReplayDetailLevel == 0
run(lua, 8.0, posts, 'ok', t0=4.0)
print('menu: %d uploads in 8 s after choosing Off' % (len(posts) - before))
assert len(posts) == before
g.ui.clicked = b'No pedals'; g.extra.draw(); g.ui.clicked = None; g.extra.close(True)
run(lua, 8.0, posts, 'ok', t0=12.0)
levels = {detail.parse_upload(p[1])[0]['level'] for p in posts[before:]}
print(' after choosing No pedals: %d uploads, levels %s' % (len(posts) - before, levels))
assert levels == {1}
g.ui.clicked = b'Full'; g.extra.draw(); g.ui.clicked = None; g.extra.close(True)
mark = len(posts)
run(lua, 8.0, posts, 'ok', t0=20.0)
for p in posts[mark:]:
    hh, ss = detail.parse_upload(p[1])
    assert (hh['level'] == 2) == any(x['gas'] for x in ss), 'pedal data must appear only in level 2 uploads'
print(' after choosing Full: levels %s' % [detail.parse_upload(p[1])[0]['level'] for p in posts[mark:]])

# 6. server keeps failing: three tries, then a minute of silence
lua, posts = make()
run(lua, 30.0, posts, 'fail')
n30 = len(posts)
run(lua, 50.0, posts, 'fail', t0=30.0)
print('failing server: %d uploads in the first 30 s, %d in the next 50 s' % (n30, len(posts) - n30))
assert n30 == 3 and len(posts) - n30 <= 3

# 7. server never answers: one request only, memory bounded
lua, posts = make()
run(lua, 120.0, posts, None)
print('server never answers, 120 s: %d request' % len(posts))
assert len(posts) == 1

# 8. parked, no URL, replay, offline
lua, posts = make(); lua.globals().car.speedMs = 0
run(lua, 20.0, posts, 'ok')
print('parked 20 s: %d samples' % count(posts))
assert 8 <= count(posts) <= 12
lua, posts = make(url=''); run(lua, 10.0, posts, 'ok'); assert not posts
lua, posts = make(); lua.globals().sim.isReplayActive = True; run(lua, 10.0, posts, 'ok'); assert not posts
lua, posts = make(); lua.globals().sim.isOnlineRace = False; run(lua, 10.0, posts, 'ok'); assert not posts
print('no URL / watching a replay / offline: nothing sent')

# 9. new session: the clock restarts, sampling continues
lua, posts = make()
run(lua, 6.0, posts, 'ok', t0=500.0)
a = count(posts)
run(lua, 6.0, posts, 'ok', t0=-20.0)
print('clock restart: %d samples before, %d after' % (a, count(posts) - a))
assert count(posts) - a > 80

# 10. server-side storage
tmp = tempfile.mkdtemp()
lua, posts = make(); run(lua, 7.0, posts, 'ok')
for i, p in enumerate(posts):
    detail.store_upload(tmp, 1000.0 + i, p[1])
with open(os.path.join(tmp, 'detail.bin'), 'ab') as f:
    f.write(b'\x00' * 7)
got = list(detail.read_stored(os.path.join(tmp, 'detail.bin')))
loaded = detail.load_detail(os.path.join(tmp, 'detail.bin'))
print('stored and read back: %d of %d uploads; cars %s, %d samples' % (len(got), len(posts), list(loaded), len(loaded[7]['t_ms'])))
assert len(got) == len(posts) and loaded[7]['offset'].shape[1:] == (4, 3)
for bad in (posts[0][1][:-3], b'XXXX' + posts[0][1][4:], posts[0][1] + b'\x00'):
    try:
        detail.parse_upload(bad)
        raise SystemExit('a damaged upload was accepted')
    except ValueError:
        pass
print('ALL OK')

# 11. the offline test hook: uploads go to a function, the session clock is not needed
lua = LuaRuntime(unpack_returned_tuples=True, encoding=None)
kept = []
lua.globals().py_post = lambda *a: (_ for _ in ()).throw(RuntimeError('web.post used in test mode'))
lua.globals().cfgUrl = b''
lua.execute(MOCK)
lua.globals().py_keep = lambda body: kept.append(bytes(body))
lua.execute(b'sim.isOnlineRace = false; ui.registerOnlineExtra = nil; RAC_REPLAY_DETAIL_TEST = { upload = function(body) py_keep(body) end }')
lua.execute(SRC.encode('utf8'))
upd = lua.globals().script.update
for k in range(900):
    lua.globals().sim.time = 5000 + k * 1000.0 / 90
    upd(1 / 90)
n = sum(detail.parse_header(b)['count'] for b in kept)
print('test hook, offline, 10 s: %d uploads kept, %d samples, stats %d' % (len(kept), n, lua.eval(b'RAC_REPLAY_DETAIL_TEST.stats.batches')))
assert len(kept) == 3 and n > 120
print('ALL OK (v2)')

# 12. settings from the script's own [SCRIPT_...] section (ac.configValues), no GETs, log lines, menu title
lua = LuaRuntime(unpack_returned_tuples=True, encoding=None)
posts = []
lua.globals().py_post = lambda url_, headers, body, cb: posts.append([url_, bytes(body), cb, False])
lua.globals().cfgUrl = b''
lua.execute(MOCK)
lua.execute(b"__cfgSection__ = 'SCRIPT_REPLAY_DETAIL'; ac.configValues = function(d) d.UPLOAD_URL = 'https://own.section/up'; return d end")
lua.execute(SRC.encode('utf8'))
run(lua, 7.0, posts, 'ok')
logs = [lua.eval(b'logs')[i].decode() for i in range(1, len(lua.eval(b'logs')) + 1)]
title = lua.eval(b'extra.title')
print('own section: %d uploads to %s; GETs %s; menu title %r' % (len(posts), posts[0][0].decode(), lua.eval(b'gets'), title))
print('  log lines:', logs)
assert posts and posts[0][0] == b'https://own.section/up' and lua.eval(b'gets') is None
# CSP before 0.3.2 shows a {title, tooltip} table as "table: 0x..." in the menu: it must be a plain string
assert title == b'Replay detail', title
assert any('from script section SCRIPT_REPLAY_DETAIL' in l for l in logs) and any('menu entry registered' in l for l in logs)
assert any('first upload accepted' in l for l in logs) and any('running, level 2' in l for l in logs)
# 13. no URL anywhere: a warning says why
lua, posts = make(url='')
logs = [lua.eval(b'logs')[i].decode() for i in range(1, len(lua.eval(b'logs')) + 1)]
print('no URL: log', logs[:2]); assert any('no UPLOAD_URL' in l for l in logs) and not posts
print('ALL OK (v2.1)')

# 14. sandbox without _G (as an online script may run): the script must still start, register its menu and upload
lua = LuaRuntime(unpack_returned_tuples=True, encoding=None)
posts = []
lua.globals().py_post = lambda url_, headers, body, cb: posts.append([url_, bytes(body), cb, False])
lua.globals().cfgUrl = b'https://sandbox/up'
lua.execute(MOCK)
lua.globals().SRC = SRC.encode('utf8')
lua.execute(b"""
  local env = {}
  for k, v in pairs(_G) do if k ~= '_G' then env[k] = v end end
  env.script = script
  local chunk = assert(loadstring(SRC))
  setfenv(chunk, env)
  chunk()
  sandboxUpdate = env.script.update
  sandboxHasG = env._G ~= nil
""")
g = lua.globals()
for k in range(90 * 7):
    g.sim.currentSessionTime = k * 1000.0 / 90
    g.sandboxUpdate(1 / 90.0)
    for p_ in posts:
        if not p_[3]:
            p_[3] = True; p_[2](None, lua.table_from({b'status': 200}))
logs = [lua.eval(b'logs')[i].decode() for i in range(1, len(lua.eval(b'logs')) + 1)]
print('sandbox without _G (has _G: %s): %d uploads; logs %s' % (g.sandboxHasG, len(posts), logs[:3]))
assert not g.sandboxHasG and posts and any('menu entry registered' in l for l in logs)
print('ALL OK (v2.1 sandbox)')
