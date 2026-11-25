-- Wireshark dissector for the FIITMeteo binary protocol
-- Install: copy this file to the Wireshark plugins folder
--   (Help -> About Wireshark -> Folders -> Personal Lua Plugins) and restart Wireshark
--   or reload with Ctrl+Shift+L. Filter: fiitmeteo
-- UDP port can be changed in Edit -> Preferences -> Protocols -> FIITMETEO

local fm = Proto("fiitmeteo", "FIITMeteo IoT Protocol")

local TYPE_NAMES = {
    [0] = "REGISTER", [1] = "REG_ACK", [2] = "DATA", [3] = "ACK",
    [4] = "RETRANSMIT_REQ", [5] = "REJECT", [6] = "KEEPALIVE", [7] = "KEEPALIVE_ACK",
}
local SENSOR_TYPES = { [0] = "ThermoNode", [1] = "WindSense", [2] = "RainDetect", [3] = "AirQuality" }
local SENSOR_PREFIX = { [0] = "T", [1] = "W", [2] = "R", [3] = "A" }
local REASONS = { [1] = "INVALID_TOKEN", [2] = "DUPLICATE_ID", [3] = "TYPE_MISMATCH" }

-- Same table as SENSOR_FIELDS in helpful/protocol.py: name, min, max, scale, bits
local SENSOR_FIELDS = {
    [0] = { {"temperature", -50, 60, 10, 11}, {"humidity", 0, 100, 10, 10},
            {"dew_point", -50, 60, 10, 11}, {"pressure", 800, 1100, 100, 15} },
    [1] = { {"wind_speed", 0, 50, 10, 9}, {"wind_gust", 0, 70, 10, 10},
            {"wind_direction", 0, 359, 1, 9}, {"turbulence", 0, 1, 10, 4} },
    [2] = { {"rainfall", 0, 500, 10, 13}, {"soil_moisture", 0, 100, 10, 10},
            {"flood_risk", 0, 3, 1, 2}, {"rain_duration", 0, 60, 1, 6} },
    [3] = { {"co2", 300, 5000, 1, 13}, {"ozone", 0, 500, 10, 13},
            {"air_quality_index", 0, 500, 1, 9} },
}
local PAYLOAD_LEN = { [0] = 6, [1] = 4, [2] = 4, [3] = 5 }
local FLOOD_RISK = { [0] = "none", [1] = "low", [2] = "medium", [3] = "high" }

-- Header fields
local f_type     = ProtoField.uint8("fiitmeteo.type", "Message type", base.DEC, TYPE_NAMES, 0xF0)
local f_flags    = ProtoField.uint8("fiitmeteo.flags", "Flags", base.HEX, nil, 0x0F)
local f_stype_fl = ProtoField.uint8("fiitmeteo.flags.sensor_type", "Sensor type", base.DEC, SENSOR_TYPES, 0x0C)
local f_retx     = ProtoField.bool("fiitmeteo.flags.retx", "Retransmission", 8, nil, 0x02)
local f_custom   = ProtoField.bool("fiitmeteo.flags.custom", "Custom (user) data", 8, nil, 0x01)
local f_reason   = ProtoField.uint8("fiitmeteo.reason", "Reject reason", base.DEC, REASONS, 0x0F)
local f_seq      = ProtoField.uint8("fiitmeteo.seq", "Sequence number", base.DEC)
local f_ack_for  = ProtoField.uint8("fiitmeteo.ack_for", "Ack for seq", base.DEC)
local f_token    = ProtoField.uint16("fiitmeteo.token", "Token", base.HEX)
local f_sensor   = ProtoField.uint16("fiitmeteo.sensor", "Sensor", base.HEX)
local f_s_type   = ProtoField.uint16("fiitmeteo.sensor.type", "Sensor type", base.DEC, SENSOR_TYPES, 0xC000)
local f_s_num    = ProtoField.uint16("fiitmeteo.sensor.num", "Sensor number", base.DEC, nil, 0x3FFF)
local f_s_id     = ProtoField.string("fiitmeteo.sensor_id", "Sensor ID")
local f_payload  = ProtoField.bytes("fiitmeteo.payload", "Payload")
local f_crc      = ProtoField.uint16("fiitmeteo.crc", "CRC-16", base.HEX)
local f_crc_ok   = ProtoField.bool("fiitmeteo.crc_ok", "CRC valid")

fm.fields = { f_type, f_flags, f_stype_fl, f_retx, f_custom, f_reason, f_seq, f_ack_for, f_token,
              f_sensor, f_s_type, f_s_num, f_s_id, f_payload, f_crc, f_crc_ok }

-- One field for every measured value, e.g. fiitmeteo.temperature
local value_fields = {}
for code, fields in pairs(SENSOR_FIELDS) do
    for _, f in ipairs(fields) do
        local name = f[1]
        if value_fields[name] == nil then
            if f[4] == 1 then
                value_fields[name] = ProtoField.uint16("fiitmeteo." .. name, name, base.DEC)
            else
                value_fields[name] = ProtoField.double("fiitmeteo." .. name, name)
            end
            table.insert(fm.fields, value_fields[name])
        end
    end
end

local e_crc = ProtoExpert.new("fiitmeteo.crc.bad", "CRC mismatch (corrupted message)", expert.group.CHECKSUM, expert.severity.ERROR)
local e_len = ProtoExpert.new("fiitmeteo.len.bad", "Wrong message length", expert.group.MALFORMED, expert.severity.ERROR)
fm.experts = { e_crc, e_len }

fm.prefs.port = Pref.uint("UDP port", 9000, "UDP port of the FIITMeteo server")

-- Bit operations: older Wireshark (Lua 5.1/5.2) has "bit32"/"bit" libraries, Lua 5.3+ has native operators.
-- Native operators are loaded from a string, so the file can be parsed also by old Lua versions
local bxor, band, lshift
if bit32 then
    bxor, band, lshift = bit32.bxor, bit32.band, bit32.lshift
elseif bit then
    bxor, band, lshift = bit.bxor, bit.band, bit.lshift
elseif _VERSION >= "Lua 5.3" then
    bxor = load("return function(a, b) return a ~ b end")()
    band = load("return function(a, b) return a & b end")()
    lshift = load("return function(a, b) return a << b end")()
end

-- CRC-16/CCITT-FALSE, the same as helpful/crc.py
local function crc16(tvb, offset, length)
    if bxor == nil then return nil end
    local crc = 0xFFFF
    for i = offset, offset + length - 1 do
        crc = bxor(crc, lshift(tvb(i, 1):uint(), 8))
        for _ = 1, 8 do
            if band(crc, 0x8000) ~= 0 then
                crc = band(bxor(lshift(crc, 1), 0x1021), 0xFFFF)
            else
                crc = band(lshift(crc, 1), 0xFFFF)
            end
        end
    end
    return crc
end

local function sensor_id(value)
    local t = math.floor(value / 16384)
    local n = value % 16384
    return string.format("%s-%02d", SENSOR_PREFIX[t], n), t
end

-- Returns text for the Info column (" [BAD CRC]" or "")
local function add_crc(tree, tvb, crc_offset)
    local crc_item = tree:add(f_crc, tvb(crc_offset, 2))
    local computed = crc16(tvb, 0, crc_offset)
    if computed ~= nil then
        local ok = computed == tvb(crc_offset, 2):uint()
        tree:add(f_crc_ok, ok):set_generated()
        if not ok then
            crc_item:add_proto_expert_info(e_crc, string.format("CRC mismatch, computed 0x%04x", computed))
            return " [BAD CRC]"
        end
    end
    return ""
end

local function add_sensor(tree, tvb, offset)
    local id = sensor_id(tvb(offset, 2):uint())
    local st = tree:add(f_sensor, tvb(offset, 2))
    st:add(f_s_type, tvb(offset, 2))
    st:add(f_s_num, tvb(offset, 2))
    tree:add(f_s_id, tvb(offset, 2), id):set_generated()
    return id
end

function fm.dissector(tvb, pinfo, tree)
    local len = tvb:len()
    if len < 4 then return 0 end

    pinfo.cols.protocol = "FIITMETEO"
    local msg_type = math.floor(tvb(0, 1):uint() / 16)
    local flags = tvb(0, 1):uint() % 16
    local type_name = TYPE_NAMES[msg_type] or "UNKNOWN"

    local subtree = tree:add(fm, tvb(), "FIITMeteo Protocol, " .. type_name)
    subtree:add(f_type, tvb(0, 1))
    local info = type_name

    if msg_type == 2 then
        local fl = subtree:add(f_flags, tvb(0, 1))
        fl:add(f_stype_fl, tvb(0, 1))
        fl:add(f_retx, tvb(0, 1))
        fl:add(f_custom, tvb(0, 1))
    elseif msg_type == 5 then
        subtree:add(f_reason, tvb(0, 1))
    else
        subtree:add(f_flags, tvb(0, 1))
    end

    if msg_type == 0 or msg_type == 2 or msg_type == 6 then
        subtree:add(f_seq, tvb(1, 1))
        info = info .. " seq=" .. tvb(1, 1):uint()
    else
        subtree:add(f_ack_for, tvb(1, 1))
        info = info .. " ack_for=" .. tvb(1, 1):uint()
    end

    if msg_type == 0 then
        -- REGISTER: sensor (2) + crc (2)
        if len ~= 6 then subtree:add_proto_expert_info(e_len) else
            info = info .. " " .. add_sensor(subtree, tvb, 2)
            info = info .. add_crc(subtree, tvb, 4)
        end

    elseif msg_type == 1 then
        -- REG_ACK: sensor (2) + token (2)
        if len ~= 6 then subtree:add_proto_expert_info(e_len) else
            info = info .. " " .. add_sensor(subtree, tvb, 2)
            subtree:add(f_token, tvb(4, 2))
            info = info .. string.format(" token=0x%04x", tvb(4, 2):uint())
        end

    elseif msg_type == 2 then
        -- DATA: token (2) + payload (by sensor type) + crc (2)
        local stype = math.floor(flags / 4)
        local plen = PAYLOAD_LEN[stype]
        subtree:add(f_token, tvb(2, 2))
        info = info .. string.format(" token=0x%04x %s", tvb(2, 2):uint(), SENSOR_TYPES[stype])
        if flags % 4 >= 2 then info = info .. " RETX" end
        if flags % 2 == 1 then info = info .. " CUSTOM" end

        if len ~= 4 + plen + 2 then
            subtree:add_proto_expert_info(e_len)
        else
            local ptree = subtree:add(f_payload, tvb(4, plen))
            ptree:set_text(string.format("Payload: %s (%d B)", SENSOR_TYPES[stype], plen))
            local bitpos = 0
            for _, f in ipairs(SENSOR_FIELDS[stype]) do
                local name, mn, scale, bits = f[1], f[2], f[4], f[5]
                local raw = tvb(4, plen):bitfield(bitpos, bits)
                local byte_start = math.floor(bitpos / 8)
                local byte_end = math.floor((bitpos + bits - 1) / 8)
                local range = tvb(4 + byte_start, byte_end - byte_start + 1)
                local value = mn + raw / scale
                local item = ptree:add(value_fields[name], range, value)
                if name == "flood_risk" then
                    item:append_text(" (" .. FLOOD_RISK[raw] .. ")")
                end
                item:append_text(string.format("  [bits %d-%d, raw %d]", bitpos, bitpos + bits - 1, raw))
                bitpos = bitpos + bits
            end
            info = info .. add_crc(subtree, tvb, 4 + plen)
        end

    else
        -- ACK, RETRANSMIT_REQ, REJECT, KEEPALIVE, KEEPALIVE_ACK: 4 B
        if len ~= 4 then subtree:add_proto_expert_info(e_len) else
            if msg_type == 5 and flags == 2 then
                info = info .. " DUPLICATE_ID " .. add_sensor(subtree, tvb, 2)
            else
                subtree:add(f_token, tvb(2, 2))
                if msg_type == 5 then info = info .. " " .. (REASONS[flags] or "?") end
                info = info .. string.format(" token=0x%04x", tvb(2, 2):uint())
            end
        end
    end

    pinfo.cols.info = info
    return len
end

local current_port = fm.prefs.port
DissectorTable.get("udp.port"):add(current_port, fm)

function fm.prefs_changed()
    if current_port ~= fm.prefs.port then
        DissectorTable.get("udp.port"):remove(current_port, fm)
        current_port = fm.prefs.port
        DissectorTable.get("udp.port"):add(current_port, fm)
    end
end
