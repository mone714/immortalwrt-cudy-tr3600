-- The port page of the network wizard gives a WAN one device; its backend would
-- bridge two, and delete an interface the page does not send back. So the USB
-- card, which has an interface of its own (usbwan), is shown as a second device
-- of "wan" and taken out again before the backend sees what was saved.
local jsonc = require "luci.jsonc"
local util = require "luci.util"
local fs = require "nixio.fs"

local M = {}

local function list(value)
  return type(value) == "table" and value or {}
end

local function exists(device)
  return fs.access("/sys/class/net/" .. device)
end

local function ports()
  local state = util.ubus("tr3600.usb", "ports", {})
  if type(state) ~= "table" or type(state.cards) ~= "table" then
    return nil
  end
  state.usb = {}
  for _, device in ipairs(state.cards) do
    state.usb[device] = true
  end
  return state
end

-- What the backend answered, as the page should see it
function M.view(body)
  local answer = jsonc.parse(body)
  local result = type(answer) == "table" and answer.result
  local usb = type(result) == "table" and type(result.interfaces) == "table" and ports()
  if not usb then
    return body
  end
  local present = false
  for _, device in ipairs(list(result.devices)) do
    if usb.usb[device.name] then
      device.usb = true
      device.interfaceNames = { "USB 网卡" }
      present = present or device.name == usb.device
    end
  end
  local wan, own, rows = nil, nil, {}
  for _, row in ipairs(result.interfaces) do
    if row.name == "wan" then
      wan = row
    end
    if row.name ~= "usbwan" then
      rows[#rows+1] = row
    else
      own = row
    end
  end
  if wan and usb.managed then
    result.interfaces = rows
    if present and usb.enabled then
      wan.deviceNames = list(wan.deviceNames)
      table.insert(wan.deviceNames, usb.device)
    end
  elseif own and usb.managed and not usb.enabled then
    own.deviceNames = {}
  end
  return jsonc.stringify(answer)
end

-- What the page sent, as the backend should see it, and the rest of the work for
-- after it succeeded. Returns nil and a message if it must not be saved.
function M.save(body)
  local request = jsonc.parse(body)
  if type(request) ~= "table" or type(request.configs) ~= "table" then
    return body, function() end
  end
  local usb = ports()
  if not usb then
    return nil, "读取 USB 网卡状态失败，未保存，请重试。"
  end

  local chosen, sent, kept, elsewhere = nil, false, false, {}
  for _, row in ipairs(request.configs) do
    if row.name == "wan" then
      local wired = {}
      for _, device in ipairs(list(row.devices)) do
        kept = kept or device == usb.device
        if usb.usb[device] then
          chosen = chosen or device
        -- The page may be behind: a card that has just left is no wired port.
        elseif device ~= usb.device and exists(device) then
          wired[#wired+1] = device
        end
      end
      row.devices = wired
    -- Without a "wan" the page shows the card's interface as it is.
    elseif row.name == "usbwan" then
      sent = row
      for _, device in ipairs(list(row.devices)) do
        kept = true
        if usb.managed and usb.usb[device] and (device ~= usb.device or not usb.enabled) then
          chosen = chosen or device
        end
      end
    else
      for _, device in ipairs(list(row.devices)) do
        elsewhere[device] = true
      end
    end
  end
  if chosen and usb.foreign then
    return nil, "usbwan 已被其他配置使用，请在“网络 → 接口”中处理后再勾选 USB 网卡。"
  end
  local moved = elsewhere[usb.device]
  if usb.managed and not sent then
    sent = { name = "usbwan", proto = usb.proto, firewallType = "wan" }
    table.insert(request.configs, sent)
  end
  if usb.managed and #list(sent.devices) == 0 then
    sent.devices = usb.device ~= "" and not moved and { usb.device } or {}
  end
  -- The backend fails halfway when it takes the device of an interface that has
  -- none already, like a WAN whose port was given to the LAN.
  local uci = require("uci").cursor()
  local filled = false
  for _, row in ipairs(request.configs) do
    if #list(row.devices) == 0 and uci:get("network", row.name) == "interface" and not uci:get("network", row.name, "device") then
      uci:set("network", row.name, "device", "none")
      filled = true
    end
  end
  if filled then
    uci:commit("network")
  end

  -- A card plugged in after the page was read was not turned off by the user. One
  -- that has just left was, if the page still showed it.
  local seen, all = {}, type(request.seen) ~= "table"
  for _, device in ipairs(list(request.seen)) do
    seen[device] = true
  end
  request.seen = nil
  local off = usb.managed and usb.enabled and not chosen and not kept and
    (moved or seen[usb.device] or all and usb.usb[usb.device])

  local function choose(device)
    local done = util.ubus("tr3600.usb", "choose", { device = device })
    if type(done) ~= "table" or not done.ok then
      return "有线部分已保存，USB 网卡设置失败：" .. (type(done) == "table" and done.message or "请重试。")
    end
  end
  return jsonc.stringify(request), function()
    if chosen or off then
      local failed = choose(chosen or "")
      if failed or off then
        return failed
      end
    end
    -- The backend has undone what hotplug did for a card that appeared, or came
    -- back with another name, in the meantime.
    local now = ports()
    if all or not now or now.foreign or
        now.managed and not (now.enabled and now.follow and not exists(now.device)) then
      return nil
    end
    for _, device in ipairs(now.cards) do
      if not seen[device] and not elsewhere[device] then
        return choose(device)
      end
    end
  end
end

return M
