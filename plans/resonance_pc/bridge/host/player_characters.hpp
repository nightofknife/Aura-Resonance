#pragma once
#include <nlohmann/json.hpp>

namespace bridge {
nlohmann::json read_player_characters();

// UICharacterList uses ServerData.roles, the unit's configured name, and
// awake_lv for the five lit stars. The data is already bound on the main page.
inline constexpr auto player_characters_script = R"lua(
local panel = UIManager and UIManager:GetCurrentPanelURL()
local out = {schema='resonance_pc.player_characters.v1', status='waiting', panel_url=panel or ''}
local server = PlayerData and PlayerData.ServerData
if (panel ~= 'UI/MainUI/MainUI' and panel ~= 'UI/CityMap/CityMap')
    or not server or not server.user_info or PlayerData.visitMode or type(server.roles) ~= 'table' then
    return Json.encode(out)
end
local rows = {}
for key, role in pairs(server.roles) do
    local id = tonumber(role.id)
    local stars = tonumber(role.awake_lv)
    if not id or id ~= tonumber(key) or id <= 0 or id > 2147483647 or id % 1 ~= 0
        or not stars or stars < 0 or stars > 5 or stars % 1 ~= 0 then
        out.reason = 'invalid_role'
        return Json.encode(out)
    end
    local unit = PlayerData:GetFactoryData(tostring(role.id))
    if not unit or type(unit.name) ~= 'string' or unit.name == '' then
        out.reason = 'missing_unit'
        return Json.encode(out)
    end
    rows[#rows+1] = {id=id, name=unit.name, stars=stars}
end
if #rows == 0 then return Json.encode(out) end
table.sort(rows, function(a, b) return a.id < b.id end)
out.status, out.rows, out.size = 'ready', rows, #rows
return Json.encode(out)
)lua";
} // namespace bridge
