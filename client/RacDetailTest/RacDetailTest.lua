--[[
  Test wrapper for server-replay/client/rac_replay_detail.lua.

  The real thing is an online script handed out by the race server. This app runs the very same file
  locally and keeps what it would upload in a file, so the data can be compared with the replay the
  game saves of the same drive. It also writes a text log of raw values once a second, to settle any
  question about axes and reference points from a single drive.

  Output: Documents/Assetto Corsa/rac_detail_test/detail_<UTC time>.bin and raw_<UTC time>.csv
]]

local ffi = require('ffi')

local sim = ac.getSim()
local car = ac.getCar(0)

local outDir = ac.getFolder(ac.FolderID.ACDocuments) .. '\\rac_detail_test'
local stamp = os.date('!%Y%m%d-%H%M%S')
local detailPath = outDir .. '\\detail_' .. stamp .. '.bin'
local rawPath = outDir .. '\\raw_' .. stamp .. '.csv'
local scriptPath = ac.getFolder(ac.FolderID.Root) .. '\\server-replay\\client\\rac_replay_detail.lua'

local status = { uploads = 0, bytes = 0, error = nil }
local f64, u32 = ffi.new('double[1]'), ffi.new('uint32_t[1]')

io.createDir(outDir)

-- detail.bin record: f64 unix time received, u32 length, upload bytes (see server-replay/detail.py)
RAC_REPLAY_DETAIL_TEST = {
  upload = function(body)
    local file, err = io.open(detailPath, 'ab')
    if not file then error('cannot write ' .. detailPath .. ': ' .. tostring(err)) end
    f64[0], u32[0] = os.time(), #body
    file:write(ffi.string(f64, 8), ffi.string(u32, 4), body)
    file:close()
    status.uploads = status.uploads + 1
    status.bytes = status.bytes + #body
  end
}

local chunk, loadError = loadfile(scriptPath)
local detailUpdate = nil
if chunk then
  local ok, err = pcall(chunk)
  if ok then
    detailUpdate = script.update
  else
    status.error = 'Script failed to start: ' .. tostring(err)
  end
else
  status.error = 'Cannot load ' .. scriptPath .. ': ' .. tostring(loadError)
end

local function v3(v) return string.format('%.4f,%.4f,%.4f', v.x, v.y, v.z) end

local rawHeader = 'unix,simTime,sessionTime,online,'
  .. 'carPos.x,carPos.y,carPos.z,phys.x,phys.y,phys.z,physSide.x,physSide.y,physSide.z,physUp.x,physUp.y,physUp.z,'
  .. 'physLook.x,physLook.y,physLook.z,carSide.x,carSide.y,carSide.z,carUp.x,carUp.y,carUp.z,carLook.x,carLook.y,carLook.z,'
  .. 'gfxOffset.x,gfxOffset.y,gfxOffset.z,'
  .. 'w0.x,w0.y,w0.z,w1.x,w1.y,w1.z,w2.x,w2.y,w2.z,w3.x,w3.y,w3.z,'
  .. 'w0look.x,w0look.y,w0look.z,w0up.x,w0up.y,w0up.z,w0out.x,w0out.y,w0out.z,'
  .. 'travel0,travel1,travel2,travel3,camber0,camber1,camber2,camber3,toe0,toe1,'
  .. 'steer,gas,brake,clutch,handbrake,fuel,maxFuel,speedMs,'
  .. 'damage0,damage1,damage2,damage3,damage4,dirt0,dirt1,dirt2,dirt3,bodyDirt,headlights,'
  .. 'load0,load1,load2,load3,ndSlip0,ndSlip1,ndSlip2,ndSlip3,slipRatio0,slipRatio1,slipRatio2,slipRatio3\n'
local rawTimer = 0
local rawStarted = false

local function writeRaw()
  local file = io.open(rawPath, 'ab')
  if not file then return end
  if not rawStarted then
    file:write(rawHeader)
    rawStarted = true
  end
  local tr, w = car.transform, car.wheels
  file:write(string.format('%d,%.1f,%.1f,%d,', os.time(), sim.time, sim.currentSessionTime, sim.isOnlineRace and 1 or 0),
    v3(car.position), ',', v3(tr.position), ',', v3(tr.side), ',', v3(tr.up), ',', v3(tr.look), ',',
    v3(car.side), ',', v3(car.up), ',', v3(car.look), ',', v3(car.graphicsOffset), ',',
    v3(w[0].position), ',', v3(w[1].position), ',', v3(w[2].position), ',', v3(w[3].position), ',',
    v3(w[0].look), ',', v3(w[0].up), ',', v3(w[0].outside), ',',
    string.format('%.5f,%.5f,%.5f,%.5f,%.4f,%.4f,%.4f,%.4f,%.4f,%.4f,',
      w[0].suspensionTravel, w[1].suspensionTravel, w[2].suspensionTravel, w[3].suspensionTravel,
      w[0].camber, w[1].camber, w[2].camber, w[3].camber, w[0].toeIn, w[1].toeIn),
    string.format('%.2f,%.3f,%.3f,%.3f,%.3f,%.3f,%.3f,%.3f,', car.steer, car.gas, car.brake, car.clutch, car.handbrake,
      car.fuel, car.maxFuel, car.speedMs),
    string.format('%.2f,%.2f,%.2f,%.2f,%.2f,%.3f,%.3f,%.3f,%.3f,%.3f,%d,', car.damage[0], car.damage[1], car.damage[2],
      car.damage[3], car.damage[4], w[0].tyreDirty, w[1].tyreDirty, w[2].tyreDirty, w[3].tyreDirty,
      car.dirt, car.headlightsActive and 1 or 0),
    string.format('%.1f,%.1f,%.1f,%.1f,%.4f,%.4f,%.4f,%.4f,%.5f,%.5f,%.5f,%.5f\n', w[0].load, w[1].load, w[2].load, w[3].load,
      w[0].ndSlip, w[1].ndSlip, w[2].ndSlip, w[3].ndSlip, w[0].slipRatio, w[1].slipRatio, w[2].slipRatio, w[3].slipRatio))
  file:close()
end

-- Diagnostic: what CSP itself parsed from the server's extra options (the welcome message), saved once
-- 5 s into an online session. Shows whether [SCRIPT_REPLAY_DETAIL] reached CSP at all.
local extrasDumped, extrasTimer = false, 0
local function dumpOnlineExtras()
  local ok, extras = pcall(ac.INIConfig.onlineExtras)
  local text
  if not ok then
    text = '; ac.INIConfig.onlineExtras() failed: ' .. tostring(extras)
  elseif extras == nil then
    text = '; ac.INIConfig.onlineExtras() returned nil'
  else
    local ok2, s = pcall(tostring, extras)
    text = ok2 and s or ('; could not serialize: ' .. tostring(s))
  end
  local path = outDir .. '\\online_extras_' .. stamp .. '.ini'
  local file = io.open(path, 'wb')
  if file then
    file:write(text)
    file:close()
  end
  -- CSP removes [SCRIPT_...] sections from what scripts can see, so check the plain settings section.
  local found = text:find('RAC_REPLAY_DETAIL', 1, true) ~= nil
  ac.log('RAC detail test: online extras saved to ' .. path .. ' (' .. #text .. ' chars, RAC_REPLAY_DETAIL '
    .. (found and 'present' or 'NOT present') .. ')')
  status.extras = found and 'Server settings section: present' or 'Server settings section: NOT present'
end

function script.update(dt)
  if not extrasDumped and sim.isOnlineRace then
    extrasTimer = extrasTimer + dt
    if extrasTimer > 5 then
      extrasDumped = true
      pcall(dumpOnlineExtras)
    end
  end
  if detailUpdate then
    local ok, err = pcall(detailUpdate, dt)
    if not ok then
      status.error = 'Script error: ' .. tostring(err)
      detailUpdate = nil
    end
  end
  if not sim.isReplayActive then
    rawTimer = rawTimer + dt
    if rawTimer >= 1 then
      rawTimer = 0
      local ok, err = pcall(writeRaw)
      if not ok and not status.error then status.error = 'Raw log error: ' .. tostring(err) end
    end
  end
end

function script.windowMain(dt)
  if status.error then
    ui.textWrapped(status.error)
    return
  end
  ui.text(string.format('Recording: %d uploads, %.0f KB', status.uploads, status.bytes / 1024))
  ui.text(sim.isOnlineRace and 'Online: using the session clock' or 'Offline: using the game clock')
  if status.extras then ui.text(status.extras) end
  ui.textWrapped('File: ' .. detailPath)
  ui.textWrapped('Nothing is sent anywhere. Save your replay after the drive.')
end
