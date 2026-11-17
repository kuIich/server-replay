--[[
  RAC replay detail: a CSP online script. The race server hands it to every driver's game; it sends
  detail about the driver's OWN car to the league server, so that replays made on the server can show
  more than the game protocol carries: where each wheel really is (suspension movement, camber, toe),
  analog pedals, the full steering angle, damage, tyre dirt.

  Drivers choose what is sent in the chat app's extras menu (lightbulb icon) > "Replay detail":
    Full (default) / No pedals / Off. The choice is kept on the driver's PC.
  With "Off" the script sends nothing at all.

  Server setup, in the event's CSP extra options (ACSM):
  - the event must set "Required Minimum CSP Version" (2144 or later; the club uses 2651), or CSP
    never runs [SCRIPT_...] sections at all;
  - the section header is written literally as [SCRIPT_...]: CSP numbers the sections itself.

    [SCRIPT_...]
    SCRIPT = 'https://<your server>/replay-detail/rac_replay_detail.lua'
    UPLOAD_URL = 'https://<your server>/replay-detail/<label>'   ; empty or missing: the script does nothing
    SAMPLE_MS = 60                                               ; time between samples
    BATCH_S = 3                                                  ; seconds between uploads

  The same keys in a separate [RAC_REPLAY_DETAIL] section are read when the script's own section
  has no UPLOAD_URL.

  What is uploaded: an HTTP POST with a binary body, described in detail.py (format version 3).
  Written against the definitions in extension/internal/lua-sdk/ac_online_script/lib.lua (CSP 0.3.2).
]]

local LEVEL_OFF, LEVEL_NO_PEDALS, LEVEL_FULL = 0, 1, 2
local FORMAT_VERSION = 3
local SAMPLE_SIZE = 102
local MAX_PENDING = 600          -- samples kept while an upload is slow; older ones are dropped
local FAILURES_BEFORE_PAUSE = 3
local PAUSE_AFTER_FAILURES_S = 60
local IDLE_SAMPLE_MS = 2000      -- a parked car is sampled this often instead of every SAMPLE_MS

-- Set only by the offline test app (apps/lua/RacDetailTest), which keeps uploads in a file instead.
-- Read without touching _G, which an online script's sandbox may not have (that would stop the script here).
local function optionalGlobal(name)
  local ok, value = pcall(function() return getfenv and getfenv(1)[name] end)
  if ok and value ~= nil then return value end
  ok, value = pcall(load or loadstring, 'return ' .. name)
  if ok and type(value) == 'function' then
    ok, value = pcall(value)
    if ok then return value end
  end
  return nil
end
local test = optionalGlobal('RAC_REPLAY_DETAIL_TEST')

local settings = ac.storage({ racReplayDetailLevel = LEVEL_FULL })

-- Settings come from the script's own [SCRIPT_...] section (CSP: "any other parameters set in this
-- section can be accessed by the script"); a separate [RAC_REPLAY_DETAIL] section is the fallback.
local config = { UPLOAD_URL = '', SAMPLE_MS = 60, BATCH_S = 3 }
local configSource = 'none'
do
  local ok, own = pcall(ac.configValues, { UPLOAD_URL = '', SAMPLE_MS = 60, BATCH_S = 3 })
  if ok and type(own) == 'table' and tostring(own.UPLOAD_URL or '') ~= '' then
    config, configSource = own, 'script section ' .. tostring(optionalGlobal('__cfgSection__') or '')
  else
    local ok2, extras = pcall(ac.INIConfig.onlineExtras)
    if ok2 and extras then
      local mapped = extras:mapSection('RAC_REPLAY_DETAIL', { UPLOAD_URL = '', SAMPLE_MS = 60, BATCH_S = 3 })
      if tostring(mapped.UPLOAD_URL or '') ~= '' then config, configSource = mapped, '[RAC_REPLAY_DETAIL]' end
    end
    if configSource == 'none' then
      ac.warn('RAC replay detail: no UPLOAD_URL (configValues ok=' .. tostring(ok) .. ', onlineExtras ok=' .. tostring(ok2)
        .. ', extras=' .. tostring(extras ~= nil) .. ')')
    end
  end
end
local uploadUrl = test and 'test' or tostring(config.UPLOAD_URL or '')
ac.log('RAC replay detail: loaded; upload URL ' .. (uploadUrl ~= '' and uploadUrl or '(none)') .. ' from ' .. configSource)
local sampleMs = math.max(20, tonumber(config.SAMPLE_MS) or 60)
local batchSeconds = math.max(1, tonumber(config.BATCH_S) or 3)

local sim = ac.getSim()
local car = ac.getCar(0)

local floor, char, unpack = math.floor, string.char, unpack or table.unpack

local function level()
  local v = tonumber(settings.racReplayDetailLevel) or LEVEL_FULL
  if v ~= LEVEL_OFF and v ~= LEVEL_NO_PEDALS then v = LEVEL_FULL end
  return v
end

---Whole number within [lo, hi]; NaN becomes 0.
local function whole(v, lo, hi)
  if v ~= v then return 0 end
  v = floor(v + 0.5)
  if v < lo then return lo end
  if v > hi then return hi end
  return v
end

local function u8(v) return whole(v, 0, 255) end

-- Samples are put together byte by byte in this array.
local buf, bufSize = {}, 0

local function put8(v)
  bufSize = bufSize + 1
  buf[bufSize] = whole(v, 0, 255)
end

---Signed 16-bit value, low byte first.
local function put16(v)
  v = whole(v, -32768, 32767)
  if v < 0 then v = v + 65536 end
  buf[bufSize + 1] = v % 256
  buf[bufSize + 2] = floor(v / 256)
  bufSize = bufSize + 2
end

---Unsigned 16-bit value, low byte first.
local function putU16(v)
  v = whole(v, 0, 65535)
  buf[bufSize + 1] = v % 256
  buf[bufSize + 2] = floor(v / 256)
  bufSize = bufSize + 2
end

---Signed 32-bit value, low byte first.
local function put32(v)
  v = whole(v, -2147483648, 2147483647)
  if v < 0 then v = v + 4294967296 end
  for i = 1, 4 do
    buf[bufSize + i] = v % 256
    v = floor(v / 256)
  end
  bufSize = bufSize + 4
end

local function dot(a, b) return a.x * b.x + a.y * b.y + a.z * b.z end

-- Position of the car's physics body at the newest sample, in mm: lets the server check that the
-- wheels it gets and the positions it recorded itself belong to the same moment and the same point.
local originX, originY, originZ = 0, 0, 0

---One sample of the driver's own car, SAMPLE_SIZE bytes. Wheel data is given in the car's own axes
---(side, up, forward of its physics body), so it does not depend on where the car is.
local function encodeSample(timeMs, withPedals)
  local body = car.transform
  local origin, side, up, look = body.position, body.side, body.up, body.look
  originX, originY, originZ = origin.x * 1000, origin.y * 1000, origin.z * 1000
  bufSize = 0
  put32(timeMs)
  put16(car.steer * 10)
  if withPedals then
    put8(car.gas * 255) put8(car.brake * 255) put8(car.clutch * 255) put8(car.handbrake * 255)
  else
    put8(0) put8(0) put8(0) put8(0)
  end
  for i = 0, 3 do                                       -- wheel centres, mm
    local p = car.wheels[i].position
    local dx, dy, dz = p.x - origin.x, p.y - origin.y, p.z - origin.z
    put16((dx * side.x + dy * side.y + dz * side.z) * 1000)
    put16((dx * up.x + dy * up.y + dz * up.z) * 1000)
    put16((dx * look.x + dy * look.y + dz * look.z) * 1000)
  end
  for i = 0, 3 do                                       -- which way each wheel hub points
    local w = car.wheels[i]
    put16(dot(w.look, side) * 32767)
    put16(dot(w.look, up) * 32767)
    put16(dot(w.up, side) * 32767)
  end
  for i = 0, 3 do put16(car.wheels[i].angularSpeed * 10) end
  -- tyreDirty runs 0..20 in the game (not 0..1 as the SDK says); the replay keeps it as value * 12.75
  for i = 0, 3 do put8(car.wheels[i].tyreDirty * 12.75) end
  local damage = car.damage
  for i = 0, 4 do put8(damage[i]) end
  put8(car.maxFuel > 0 and car.fuel / car.maxFuel * 255 or 0)
  put8(car.dirt * 255)
  put8((car.headlightsActive and 1 or 0) + (car.hornActive and 2 or 0) + (car.isInPitlane and 4 or 0))
  -- tyre load and slip: the replay plays tyre scrub and squeal from these
  for i = 0, 3 do putU16(car.wheels[i].load) end
  for i = 0, 3 do putU16(car.wheels[i].ndSlip * 1000) end
  for i = 0, 3 do put16(car.wheels[i].slipRatio * 10000) end
  return char(unpack(buf, 1, SAMPLE_SIZE))
end

local function encodeHeader(detailLevel, count)
  bufSize = 0
  put8(FORMAT_VERSION) put8(detailLevel) put8(car.sessionID) put8(SAMPLE_SIZE)
  put8(sim.currentSessionIndex) put8(0) put8(0) put8(0)
  put16(count) put16(0)
  put32(originX) put32(originY) put32(originZ)
  return 'RACD' .. char(unpack(buf, 1, 24))
end

---The clock samples are stamped with: the session clock all clients share when online.
local function clock()
  if sim.isOnlineRace then return sim.currentSessionTime end
  return sim.time
end

local pending = {}
local pendingLevel = LEVEL_FULL
local lastSampleMs = -1e12
local sinceUpload = 0
local uploading = false
local failures = 0
local pausedFor = 0
local stats = { batches = 0, bytes = 0, lastError = nil }

local function dropPending()
  pending = {}
end

local function send(body, callback)
  if test then
    local ok, err = pcall(test.upload, body)
    callback(not ok and err or nil, { status = 200 })
  else
    web.post(uploadUrl, { ['Content-Type'] = 'application/octet-stream' }, body, callback)
  end
end

local function upload()
  local count = #pending
  if count == 0 or uploading then return end
  local body = encodeHeader(pendingLevel, count) .. table.concat(pending)
  dropPending()
  uploading = true
  send(body, function(err, response)
    uploading = false
    if err or not response or response.status >= 300 then
      failures = failures + 1
      stats.lastError = err and tostring(err) or ('HTTP ' .. tostring(response and response.status))
      if failures == 1 then ac.warn('RAC replay detail: upload failed: ' .. stats.lastError) end
      if failures >= FAILURES_BEFORE_PAUSE then
        failures = 0
        pausedFor = PAUSE_AFTER_FAILURES_S
        dropPending()
      end
    else
      failures = 0
      stats.lastError = nil
      if stats.batches == 0 then ac.log('RAC replay detail: first upload accepted (' .. #body .. ' bytes)') end
      stats.batches = stats.batches + 1
      stats.bytes = stats.bytes + #body
    end
  end)
end

local announced = false

function script.update(dt)
  if uploadUrl == '' or not car or not (sim.isOnlineRace or test) then return end
  local detailLevel = level()
  if not announced then
    announced = true
    ac.log('RAC replay detail: running, level ' .. detailLevel .. ', car ' .. tostring(car.sessionID))
  end
  if detailLevel == LEVEL_OFF then
    if #pending > 0 then dropPending() end
    return
  end
  if pausedFor > 0 then
    pausedFor = pausedFor - dt
    return
  end

  if not sim.isReplayActive then
    local now = clock()
    if now < lastSampleMs then lastSampleMs = -1e12 end                      -- a new session started
    if detailLevel ~= pendingLevel then
      upload()                                                               -- do not mix levels in a batch
      if #pending > 0 then dropPending() end
      pendingLevel = detailLevel
    end
    local due = car.speedMs < 0.05 and IDLE_SAMPLE_MS or sampleMs
    if now - lastSampleMs >= due then
      lastSampleMs = now
      if #pending >= MAX_PENDING then table.remove(pending, 1) end
      pending[#pending + 1] = encodeSample(now, detailLevel == LEVEL_FULL)
    end
  end

  sinceUpload = sinceUpload + dt
  if sinceUpload >= batchSeconds then
    sinceUpload = 0
    upload()
  end
end

if test then test.stats = stats end

-- Settings: an entry in the extras menu of the chat app.
local choice = nil

if ui.registerOnlineExtra then
  local menuOk, menuErr = pcall(ui.registerOnlineExtra,ui.Icons.Settings,
    'Replay detail',  -- a plain string: CSP 0.2.11 and 0.3.0 show a {title, tooltip} table as "table: 0x..."
    nil,
    function()
      choice = choice or level()
      ui.textWrapped('The league server records replays of the whole race. Your game can add detail about your own car.')
      ui.offsetCursorY(8)
      if ui.radioButton('Full: wheels and suspension, tyre slip, pedals, damage, tyre dirt', choice == LEVEL_FULL) then choice = LEVEL_FULL end
      if ui.radioButton('No pedals: wheels and suspension, tyre slip, damage, tyre dirt', choice == LEVEL_NO_PEDALS) then choice = LEVEL_NO_PEDALS end
      if ui.radioButton('Off: send nothing', choice == LEVEL_OFF) then choice = LEVEL_OFF end
      ui.offsetCursorY(8)
      ui.textWrapped('Car position, throttle and brake lights are part of the game itself and reach the server in any case.')
      ui.offsetCursorY(8)
      if uploadUrl == '' then
        ui.text('This server does not collect replay detail.')
      elseif stats.lastError then
        ui.text('Last upload failed: ' .. stats.lastError)
      else
        ui.text(string.format('Sent so far: %d uploads, %.0f KB', stats.batches, stats.bytes / 1024))
      end
      return false
    end,
    function(okClicked)
      if okClicked and choice then
        settings.racReplayDetailLevel = choice
      end
      choice = nil
    end,
    ui.OnlineExtraFlags.None)
  ac.log('RAC replay detail: menu entry ' .. (menuOk and 'registered' or ('failed: ' .. tostring(menuErr))))
else
  ac.warn('RAC replay detail: ui.registerOnlineExtra is not available')
end
