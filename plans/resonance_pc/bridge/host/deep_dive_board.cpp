#include "deep_dive_board.hpp"
#include "bstower.hpp"
#include "bstower_input.hpp"
#include "combat_action.hpp"
#include "combat_snapshot.hpp"
#include "deep_dive_cleanup.hpp"
#include "deep_dive_event_choices.hpp"
#include "deep_dive_event_trace.hpp"
#include "deep_dive_formation.hpp"
#include "deep_dive_interval.hpp"
#include "deep_dive_opening.hpp"
#include "deep_dive_screen.hpp"
#include "deep_dive_shop.hpp"
#include "il2cpp.hpp"
#include "island_layout.hpp"
#include "island_shop.hpp"
#include "player_characters.hpp"
#include "prison.hpp"
#include "recruit_history.hpp"
#include "warehouse_inventory.hpp"
#include "witches.hpp"
#include "witches_battle.hpp"
#include "witches_events.hpp"
#include "witches_map.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <iterator>
#include <limits>
#include <optional>
#include <string_view>
#include <vector>

namespace bridge {
namespace {
using Json = nlohmann::json;
using LuaState = void;
constexpr int registry = -1001000;
constexpr int lua_nil = 0, lua_boolean = 1, lua_string = 4, lua_table = 5, lua_function = 6, lua_userdata = 7;
constexpr int face_count = 6;

struct LuaApi {
  const double *(*version)(LuaState *){};
  int (*top)(LuaState *){};
  void (*set_top)(LuaState *, int){};
  int (*check_stack)(LuaState *, int){};
  int (*type)(LuaState *, int){};
  const char *(*push_string)(LuaState *, const char *){};
  void (*push_integer)(LuaState *, int64_t){};
  void (*push_nil)(LuaState *){};
  void (*push_value)(LuaState *, int){};
  int (*raw_get)(LuaState *, int){};
  void (*raw_set)(LuaState *, int){};
  void (*create_table)(LuaState *, int, int){};
  int (*raw_get_index)(LuaState *, int, int64_t){};
  size_t (*raw_length)(LuaState *, int){};
  int (*next)(LuaState *, int){};
  int64_t (*integer)(LuaState *, int, int *){};
  double (*decimal)(LuaState *, int, int *){};
  int (*boolean)(LuaState *, int){};
  const char *(*string)(LuaState *, int, size_t *){};
  int (*load_string)(LuaState *, const char *){};
  int (*protected_call)(LuaState *, int, int, int, intptr_t, int (*)(LuaState *, int, intptr_t)){};

  LuaApi() {
    const auto module = GetModuleHandleW(L"xlua.dll");
    if (!module)
      throw Error("deep_dive_board_unsupported", "XLua is not loaded");
#define LUA(member, name)                                                                       \
    member = reinterpret_cast<decltype(member)>(GetProcAddress(module, "lua_" name));             \
    if (!member)                                                                                \
      throw Error("deep_dive_board_unsupported", "Missing Lua API " name)
    LUA(version, "version");
    LUA(top, "gettop");
    LUA(set_top, "settop");
    LUA(check_stack, "checkstack");
    LUA(type, "type");
    LUA(push_string, "pushstring");
    LUA(push_integer, "pushinteger");
    LUA(push_nil, "pushnil");
    LUA(push_value, "pushvalue");
    LUA(raw_get, "rawget");
    LUA(raw_set, "rawset");
    LUA(create_table, "createtable");
    LUA(raw_get_index, "rawgeti");
    LUA(raw_length, "rawlen");
    LUA(next, "next");
    LUA(integer, "tointegerx");
    LUA(decimal, "tonumberx");
    LUA(boolean, "toboolean");
    LUA(string, "tolstring");
    LUA(protected_call, "pcallk");
#undef LUA
    load_string = reinterpret_cast<decltype(load_string)>(GetProcAddress(module, "luaL_loadstring"));
    if (!load_string)
      throw Error("deep_dive_board_unsupported", "Missing Lua API luaL_loadstring");
    const auto abi = version(nullptr);
    if (!abi || *abi != 503.0)
      throw Error("deep_dive_board_unsupported", "Expected the Lua 5.3 ABI");
  }
};

const LuaApi &lua_api() {
  static const LuaApi api;
  return api;
}

// All indexes used below are absolute, except the Lua registry pseudo-index.
// Board fields use raw reads and action limits use the client's own getters.
struct ScriptCacheKeys {
  const char *reader;
  const char *source;
};

struct LuaView {
  const LuaApi &api;
  LuaState *state;
  int original_top;

  LuaView(const LuaApi &api, LuaState *state)
      : api(api), state(state), original_top(api.top(state)) {
    if (!api.check_stack(state, 24))
      throw Error("deep_dive_board_read_failed", "Lua stack capacity unavailable");
  }
  ~LuaView() { api.set_top(state, original_top); }

  int top() const { return api.top(state); }
  int type(int index) const { return api.type(state, index); }
  void restore(int index) const { api.set_top(state, index); }
  int field(int parent, const char *key) const {
    api.push_string(state, key);
    api.raw_get(state, parent);
    return top();
  }
  // Only cache the compiled chunk, never a session or a snapshot. Registry
  // entries are local to this Lua state. A bridge reload can supply new code
  // to an existing state, so compare the actual source before reusing it.
  int load_script(const char *script, ScriptCacheKeys keys) const {
    if (!keys.reader || !keys.source)
      return api.load_string(state, script);
    const int base = top();
    const auto cached = field(registry, keys.source);
    size_t length{};
    const auto raw = type(cached) == lua_string ? api.string(state, cached, &length) : nullptr;
    const bool matches = raw && std::string_view(raw, length) == script;
    restore(base);
    if (matches && type(field(registry, keys.reader)) == lua_function)
      return 0;
    restore(base);
    if (const int error = api.load_string(state, script); error != 0)
      return error;
    const auto reader = top();
    api.push_string(state, keys.reader);
    api.push_value(state, reader);
    api.raw_set(state, registry);
    api.push_string(state, keys.source);
    api.push_string(state, script);
    api.raw_set(state, registry);
    return 0;
  }
  int at(int parent, int index) const {
    api.raw_get_index(state, parent, index);
    return top();
  }
  bool array(int index, int length) const {
    return type(index) == lua_table && api.raw_length(state, index) == size_t(length);
  }
  std::optional<int> number(int index) const {
    int numeric{};
    const auto value = api.integer(state, index, &numeric);
    if (!numeric || value < 0 || value > std::numeric_limits<int>::max())
      return std::nullopt;
    return int(value);
  }
  std::optional<int> number(int parent, const char *key) const {
    const auto index = field(parent, key);
    const auto value = number(index);
    restore(index - 1);
    return value;
  }
  std::optional<double> amount(int parent, const char *key) const {
    const auto index = field(parent, key);
    int numeric{};
    const auto value = api.decimal(state, index, &numeric);
    restore(index - 1);
    if (!numeric || !std::isfinite(value) || value < 0)
      return std::nullopt;
    return value;
  }
  std::optional<int> quota(int model, const char *getter, int argument = 0) const {
    const auto stack = top();
    const auto function = field(model, getter);
    std::optional<int> result;
    if (type(function) == lua_function) {
      if (argument)
        api.push_value(state, argument);
      if (api.protected_call(state, argument ? 1 : 0, 1, 0, 0, nullptr) == 0)
        result = number(top());
    }
    restore(stack);
    return result;
  }
  bool flag(int parent, const char *key, bool fallback = false) const {
    const auto index = field(parent, key);
    const auto value = type(index) == lua_boolean ? api.boolean(state, index) != 0 : fallback;
    restore(index - 1);
    return value;
  }
  std::string text(int parent, const char *key) const {
    const auto index = field(parent, key);
    size_t length{};
    const auto raw = type(index) == lua_string ? api.string(state, index, &length) : nullptr;
    const auto result = raw && length <= 120 ? std::string(raw, length) : std::string{};
    restore(index - 1);
    return result;
  }
};

[[noreturn]] void invalid_board(const char *reason) {
  throw Error("deep_dive_board_inconsistent", reason);
}

LuaState *current_lua_state() {
  const auto bus = il.static_object(il.klass("", "CBus"), "_instance");
  if (!bus || il.get<bool>(bus, "IsClearing") || il.get<bool>(bus, "IsDestroying"))
    return nullptr;
  const auto env = il.get<Obj>(bus, "luaEnv");
  if (!env || !il.derives(env, il.klass("XLua", "LuaEnv")) || il.get<bool>(env, "disposed"))
    return nullptr;
  return il.get<LuaState *>(env, "rawL");
}

const char *node_kind(int type_id) {
  switch (type_id) {
  case 12601540: return "battle";
  case 12601541: return "boss_battle";
  case 12601542: return "elite_battle";
  case 12601614: return "shop";
  case 12601615: return "healing";
  case 12601616: return "adventure";
  case 12601617: return "reward";
  case 12601699: return "special_shop";
  default: return "unknown";
  }
}

int cached_record(const LuaView &lua, int cache, int factory, int id) {
  if (lua.type(cache) != lua_table)
    return 0;
  const auto record = lua.at(cache, id);
  if (lua.type(record) == lua_nil && factory && lua.type(factory) == lua_table) {
    lua.restore(record - 1);
    return lua.at(factory, id);
  }
  return record;
}

void read_actor(const LuaView &lua, int model, const char *field, const char *kind,
                int size, Json &objects, bool required = false) {
  const auto index = lua.field(model, field);
  if (lua.type(index) == lua_table) {
    const auto face = lua.number(index, "face").value_or(0);
    const auto row = lua.number(index, "x").value_or(0);
    const auto col = lua.number(index, "y").value_or(0);
    if (face < 1 || face > face_count || row < 1 || row > size || col < 1 || col > size)
      invalid_board("Actor location is outside the board");
    objects.push_back({{"type", kind}, {"face", face}, {"row", row}, {"col", col}});
  } else if (required || lua.type(index) != lua_nil) {
    invalid_board("Board actor is unavailable");
  }
  lua.restore(index - 1);
}

void read_items(const LuaView &lua, int cell, int face, int row, int col,
                int inspiration, Json &objects) {
  const auto items = lua.field(cell, "item");
  if (lua.type(items) == lua_table) {
    lua.api.push_nil(lua.state);
    for (int count = 0; lua.api.next(lua.state, items); ++count) {
      const auto item = lua.top();
      if (count >= 32 || lua.type(item) != lua_table)
        invalid_board("Unexpected board item table");
      const int id = lua.number(item, "id").value_or(0);
      const int quantity = lua.number(item, "num").value_or(0);
      if (!id || !quantity)
        invalid_board("Missing board item ID or quantity");
      objects.push_back({{"type", id == inspiration ? "inspiration" : "item"},
                         {"face", face}, {"row", row}, {"col", col},
                         {"item_id", id}, {"quantity", quantity}});
      lua.restore(item - 1); // Keep the key for lua_next.
    }
  } else if (lua.type(items) != lua_nil) {
    invalid_board("Unexpected board item field");
  }
  lua.restore(items - 1);
}
std::optional<int> read_item_attr(const LuaView &lua, int model, const char *name) {
  const auto stack = lua.top();
  const auto manager = lua.field(model, "itemAttrManager");
  const auto globals = lua.at(registry, 2);
  const auto kinds = lua.type(globals) == lua_table ? lua.field(globals, "Enum_RogueItemOrderType") : 0;
  const auto key = kinds && lua.type(kinds) == lua_table ? lua.field(kinds, name) : 0;
  const auto value = key && lua.type(key) != lua_nil && lua.type(manager) == lua_table
                         ? lua.quota(manager, "GetAttr", key) : std::nullopt;
  lua.restore(stack);
  return value;
}

Json read_turn(const LuaView &lua, int model) {
  const auto config = lua.field(model, "cfg");
  const auto plane = lua.type(config) == lua_table ? lua.number(config, "faceIndex") : std::nullopt;
  const auto base_distance = plane ? lua.number(config, "initialDistance") : std::nullopt;
  const auto inspiration_total = plane ? lua.number(config, "specialNum") : std::nullopt;
  lua.restore(config - 1);
  if (!plane || *plane < 1)
    throw Error("deep_dive_turn_unavailable", "Deep Dive plane index is unavailable");
  const auto rounds_used = lua.number(model, "stepNum");
  const auto moves = lua.number(model, "curMoveNum");
  const auto rotations = lua.number(model, "curRotNum");
  // These mirror RefreshStepNum and RefreshPlayerStep, including client bonuses.
  const auto total_rounds = lua.quota(model, "GetMaxRoundNum");
  const auto total_moves = lua.quota(model, "GetMaxStepNum");
  const auto total_rotations = lua.quota(model, "GetMaxRotNum");
  if (!rounds_used || !total_rounds || !moves || !rotations || !total_moves || !total_rotations)
    throw Error("deep_dive_turn_unavailable", "Deep Dive turn counters are unavailable");
  Json turn = {{"schema", "resonance_pc.deep_dive_turn.v1"},
          {"plane_index", *plane},
          {"rounds_remaining", std::max(*total_rounds - *rounds_used, 0)},
          {"rounds_used", *rounds_used}, {"rounds_total", *total_rounds},
          {"moves_used", *moves}, {"moves_total", *total_moves},
          {"moves_left", std::max(*total_moves - *moves, 0)},
          {"rotations_used", *rotations}, {"rotations_total", *total_rotations},
          {"rotations_left", std::max(*total_rotations - *rotations, 0)}};
  // ShowSpecialInfo excludes the player's current cell when counting remaining inspiration.
  if (inspiration_total) {
    const auto inspiration_left = lua.quota(model, "GetCurSpecialNum");
    if (inspiration_left && *inspiration_left <= *inspiration_total) {
      turn["collected_count"] = *inspiration_total - *inspiration_left;
      turn["inspiration_total"] = *inspiration_total;
    }
  }
  const auto bonus_distance = read_item_attr(lua, model, "StepDistanceItem");
  if (base_distance && *base_distance > 0 && bonus_distance
      && *bonus_distance <= std::numeric_limits<int>::max() - *base_distance) {
    turn["base_move_distance"] = *base_distance;
    turn["move_distance"] = *base_distance + *bonus_distance;
  }
  if (const auto base = lua.number(model, "maxMoveNum"))
    turn["base_moves"] = *base;
  if (const auto base = lua.number(model, "maxRotNum"))
    turn["base_rotations"] = *base;
  if (const auto reduction = read_item_attr(lua, model, "DecMonsterStepNum"))
    turn["boss_moves"] = *reduction == 0 ? 1 : 0;
  if (const auto reduction = read_item_attr(lua, model, "DecMonsterSpinNum"))
    turn["boss_rotations"] = *reduction == 0 ? 1 : 0;
  return turn;
}

// Call the installed client's UI handlers. The bridge supplies checked native
// coordinates and uses the same confirmation path as a player using the UI.
constexpr auto action_handler = R"lua(
local model, op, face, row, col, move_distance = ...
local prefix = 'UICubeRogueMain/'
local controller = package.loaded[prefix .. 'UICubeRoguewMainController']
local view = package.loaded[prefix .. 'UICubeRogueMainView']
local buttons = package.loaded[prefix .. 'UICubeRogueMainViewFunction']
if not controller or not view or not buttons then return 'waiting' end

local function visible(widget)
    if type(widget) == 'table' then widget = widget.self end
    return widget and not widget:IsNull() and widget.gameObject.activeInHierarchy
end
local function matches(cell)
    return cell and cell.face == face and cell.row == row and cell.col == col
end
local function press(name)
    buttons['CubeRogueMain_' .. name .. '_Click'](nil, nil)
end

if not visible(view.Group_ActionInformation) or not visible(view.Group_MoveTips.Group_PlayerMove)
    or visible(view.Group_MoveTips.Group_BossMove) then return 'waiting', 'player_controls_inactive' end
if visible(view.Group_EventOptions) or visible(view.Group_RestArea) or visible(view.Group_Enter) then
    return 'waiting', 'board_overlay_active'
end
-- needTriggerRoundEnd is only consulted by the client while needStartRound is
-- set. The round-start callback clears needStartRound and can leave it set.
if model.needStartRound or model.bossRotating or not controller.CanDealRotStuff() then
    return 'waiting', 'round_transition_or_animation'
end
local card = visible(view.Group_EventDetails)
local preview = visible(view.Group_ConfirmRot)
if op == 'confirm_move' then
    if not card or not visible(view.Group_EventDetails.Btn_Fight)
        or not controller.playerMoving or model.hasConfirmRot ~= true
        or not matches(model.curSelectCube) or not model.CanMoveToCube(face, row, col) then
        return 'waiting', 'move_confirmation_not_ready'
    end
    press('Group_EventDetails_Btn_Fight')
    return 'submitted'
end
if op == 'confirm_rotate' then
    if card or not preview or model.hasConfirmRot ~= false
        or not visible(view.Group_ConfirmRot.Group_Confirm.Btn_) then return 'waiting', 'rotation_confirmation_not_ready' end
    if model.rubikCube.GetRotateNextFace(model.roleCtrl.face, model.isHorizon, model.clockwise) ~= face then
        return 'preview_changed'
    end
    press('Group_ConfirmRot_Group_Confirm_Btn_')
    return model.hasConfirmRot and 'submitted' or 'waiting'
end
if card or preview or model.hasConfirmRot ~= true then return 'waiting', 'unconfirmed_selection' end
local move_button = 'Group_ActionInformation_Group_Move_Btn_'
local spin_button = 'Group_ActionInformation_Group_Spin_Btn_'
if op == 'normalize' then
    if controller.playerMoving then
        press(move_button)
        return controller.playerMoving and 'waiting' or 'mode_changed'
    elseif controller.playerRotating then
        press(spin_button)
        return controller.playerRotating and 'waiting' or 'mode_changed'
    end
    return 'ready'
end
local actor = model.roleCtrl
if op == 'prepare_move' then
    if not controller.playerMoving then
        press(move_button)
        return controller.playerMoving and 'mode_changed' or 'waiting', 'move_mode_not_open'
    end
    local target
    for _,cell in pairs(model.canMoveCubes or {}) do
        local distance = math.abs(cell.row - actor.x) + math.abs(cell.col - actor.y)
        if cell.face ~= actor.face or distance < 1 or distance > move_distance then
            return 'unsupported_move_options'
        end
        if matches(cell) then target = cell end
    end
    if not target or not model.CanMoveToCube(face, row, col) then return 'waiting', 'move_target_not_available' end
    local events = CS.UnityEngine.EventSystems
    local event_system = events.EventSystem.current
    if not event_system or event_system:IsNull() then return 'waiting' end
    local event = events.PointerEventData(event_system)
    -- The down handler clears the client's own drag marker. No mouse screen
    -- coordinates are used to select the target (the registered cell is passed in).
    controller.OnCubePointerDown(event, target)
    controller.OnCubePointerUp(event, target)
    return matches(model.curSelectCube) and 'move_selected' or 'waiting', 'native_move_selection_not_applied'
end
if not controller.playerRotating then
    press(spin_button)
    return controller.playerRotating and 'mode_changed' or 'waiting', 'rotation_mode_not_open'
end
local arrows = actor.rotBtns
if not arrows or arrows:IsNull() or not arrows.activeInHierarchy then return 'waiting', 'rotation_controls_inactive' end
for _, direction in ipairs({{'forward', 1, -1}, {'back', 1, 1}, {'left', -1, -1}, {'right', -1, 1}}) do
    local name, vertical, clockwise = direction[1], direction[2], direction[3]
    local button = arrows.transform:Find(name)
    if button and not button:IsNull() and button.gameObject.activeInHierarchy
        and model.rubikCube.GetRotateNextFace(actor.face, vertical == -1, clockwise) == face then
        controller.OnPlayerRotBtnClick(vertical, clockwise)
        return model.hasConfirmRot == false and 'rotation_previewed' or 'waiting', 'native_rotation_preview_not_applied'
    end
end
return 'waiting', 'rotation_direction_not_available'
)lua";

Json perform_action(LuaState *state, const Json &args) {
  const auto op = args.at("command").get<std::string>();
  const bool move = op == "prepare_move" || op == "confirm_move";
  const bool rotate = op == "prepare_rotate" || op == "confirm_rotate";
  const bool recover_vortex = op == "recover_missing_vortex";
  if (!move && !rotate && !recover_vortex && op != "normalize")
    throw Error("deep_dive_action_invalid", "Unknown Deep Dive action");
  const LuaView lua(lua_api(), state);
  const auto loaded = lua.field(registry, "_LOADED");
  const auto model = lua.type(loaded) == lua_table
                         ? lua.field(loaded, "UICubeRogueMain/UICubeRogueMainDataModel") : 0;
  const auto rubik = model && lua.type(model) == lua_table ? lua.field(model, "rubikCube") : 0;
  const int size = rubik && lua.type(rubik) == lua_table ? lua.number(rubik, "size").value_or(0) : 0;
  if (size < 3 || size > 5 || lua.type(lua.field(rubik, "obj")) != lua_userdata)
    throw Error("deep_dive_board_unavailable", "A loaded 3x3, 4x4 or 5x5 Deep Dive board is required");
  lua.restore(rubik);
  int move_distance = 0;
  if (move || rotate) {
    const auto map_id = lua.number(model, "mapID");
    const auto role = lua.field(model, "roleCtrl");
    const auto &origin = args.at("actor");
    const auto turn = read_turn(lua, model);
    const auto &expected = args.at("turn");
    move_distance = turn.value("move_distance", 0);
    if (move_distance < 1 || move_distance != args.value("move_distance", move_distance))
      throw Error("deep_dive_action_state_changed", "Deep Dive move distance is unavailable or changed before input");
    if (size != args.value("cube_size", size) ||
        !map_id || *map_id != args.at("map_id").get<int>() || lua.type(role) != lua_table ||
        lua.number(role, "face") != origin.at("face").get<int>() ||
        lua.number(role, "x") != origin.at("row").get<int>() ||
        lua.number(role, "y") != origin.at("col").get<int>())
      throw Error("deep_dive_action_state_changed", "The Deep Dive map or player changed before input");
    for (const char *key : {"plane_index", "rounds_remaining", "moves_used", "moves_total",
                           "rotations_used", "rotations_total"}) {
      if (turn.at(key) != expected.at(key))
        throw Error("deep_dive_action_state_changed", "Deep Dive turn changed before input");
    }
    if (turn.at(move ? "moves_left" : "rotations_left") == 0)
      throw Error("deep_dive_action_state_changed", "No remaining Deep Dive action quota");
    lua.restore(rubik);
  }
  const int face = args.value("face", 0);
  const int row = args.value("row", 0);
  const int col = args.value("col", 0);
  if (((move || rotate || recover_vortex) && (face < 1 || face > face_count)) ||
      ((move || recover_vortex) && (row < 1 || row > size || col < 1 || col > size)))
    throw Error("deep_dive_action_invalid", "Invalid native Deep Dive target");

  const auto handler = recover_vortex ? deep_dive_missing_vortex_script : action_handler;
  if (lua.api.load_string(lua.state, handler) != 0)
    throw Error("deep_dive_action_failed", "Could not load the Deep Dive UI handler");
  lua.api.push_value(lua.state, model);
  if (recover_vortex) {
    for (int value : {args.at("map_id").get<int>(), args.at("round").get<int>(), face, row, col,
                      args.at("move_request").get<int>(), args.at("event_request").get<int>(),
                      args.at("template_id").get<int>()})
      lua.api.push_integer(lua.state, value);
  } else {
    lua.api.push_string(lua.state, op.c_str());
    for (int value : {face, row, col, move_distance})
      lua.api.push_integer(lua.state, value);
  }
  if (lua.api.protected_call(lua.state, recover_vortex ? 9 : 6, 2, 0, 0, nullptr) != 0) {
    size_t length{};
    const auto details = lua.api.string(lua.state, lua.top(), &length);
    throw Error("deep_dive_action_failed", details ? std::string(details, std::min(size_t(240), length))
                                                  : "The Deep Dive UI handler failed");
  }
  size_t length{};
  const auto status = lua.api.string(lua.state, lua.top() - 1, &length);
  if (!status || length > 40)
    throw Error("deep_dive_action_failed", "Missing Deep Dive action result");
  Json result{{"status", std::string(status, length)}};
  if (result["status"] == "waiting") {
    if (const auto reason = lua.api.string(lua.state, lua.top(), &length); reason && length <= 60)
      result["waiting_reason"] = std::string(reason, length);
  }
  return result;
}

Json read_event_trace(LuaState *state, const std::string &mode) {
  const LuaView lua(lua_api(), state);
  if (lua.api.load_string(state, deep_dive_event_trace_script) != 0)
    return {{"status", "compile_failed"}};
  lua.api.push_string(state, mode.c_str());
  if (lua.api.protected_call(state, 1, 1, 0, 0, nullptr) != 0)
    return {{"status", "trace_failed"}};
  const int result = lua.top();
  if (lua.type(result) != lua_table)
    return {{"status", "invalid_trace"}};
  Json trace{{"status", lua.text(result, "status")}};
  if (trace["status"] != "active")
    return trace;

  for (auto key : {"map_id", "round", "moves", "rotations", "option_event_id", "option_state", "pending_rewards",
                   "rest_id", "vortex_recovery_request"})
    if (auto value = lua.number(result, key))
      trace[key] = *value;
  for (auto key : {"need_start_round", "need_trigger_round_end", "role_moving", "awaiting_reward_trigger",
                   "option_panel_visible", "option_controls_visible", "network_busy", "response_tracking",
                   "has_rest", "rest_visible"}) {
    const int value = lua.field(result, key);
    if (lua.type(value) == lua_boolean)
      trace[key] = lua.api.boolean(state, value) != 0;
    lua.restore(result);
  }
  if (auto url = lua.text(result, "panel_url"); !url.empty())
    trace["panel_url"] = std::move(url);
  if (auto outcome = lua.text(result, "vortex_recovery_outcome"); !outcome.empty())
    trace["vortex_recovery_outcome"] = std::move(outcome);
  for (auto key : {"player", "selected"}) {
    const int cell = lua.field(result, key);
    if (lua.type(cell) == lua_table) {
      Json position = Json::object();
      for (auto field : {"face", "row", "col", "template_id", "event_id"})
        if (auto value = lua.number(cell, field))
          position[field] = *value;
      for (auto field : {"has_template", "has_special_item"})
        position[field] = lua.flag(cell, field);
      trace[key] = std::move(position);
    }
    lua.restore(result);
  }
  const int records = lua.field(result, "records");
  trace["records"] = Json::array();
  if (lua.type(records) == lua_table) {
    const auto count = std::min<size_t>(lua.api.raw_length(state, records), 24);
    for (int i = 1; i <= int(count); ++i) {
      const int row = lua.at(records, i);
      if (lua.type(row) == lua_table) {
        Json record = Json::object();
        for (auto key : {"sequence", "request", "event_id", "level_id", "reply_rest_id"})
          if (auto value = lua.number(row, key))
            record[key] = *value;
        if (auto type_id = lua.number(row, "type_id"))
          record["node_type"] = node_kind(*type_id);
        for (auto key : {"stage", "protocol", "coord", "response_code"})
          if (auto value = lua.text(row, key); !value.empty())
            record[key] = std::move(value);
        const int rest_flag = lua.field(row, "reply_has_rest");
        if (lua.type(rest_flag) == lua_boolean)
          record["reply_has_rest"] = lua.api.boolean(state, rest_flag) != 0;
        trace["records"].push_back(std::move(record));
      }
      lua.restore(records);
    }
  }
  return trace;
}

Json perform_choice(LuaState *state, const Json &args) {
  const auto command = args.at("command").get<std::string>();
  const bool read = command == "read";
  const bool confirm_revive = command == "confirm_revive";
  if (!read && command != "select" && command != "confirm" && command != "discard" && !confirm_revive)
    throw Error("deep_dive_choice_invalid", "Unknown Deep Dive choice command");
  const auto kind = read ? std::string{} : args.at("kind").get<std::string>();
  const int revision = read ? 0 : args.at("revision").get<int>();
  const int subject = read ? 0 : args.at("subject_id").get<int>();
  const int index = read ? 0 : args.at("index").get<int>();
  const int id = read ? 0 : args.at("id").get<int>();
  int recovery_map_id = 0;
  if (const auto requested = args.find("recovery_map_id"); requested != args.end()) {
    if (!requested->is_number_integer() || *requested < 1 || *requested > std::numeric_limits<int>::max())
      throw Error("deep_dive_choice_invalid", "Invalid Deep Dive recovery map");
    recovery_map_id = requested->get<int>();
    if (!read && (kind != "cleanup" || command != "confirm" || subject != recovery_map_id))
      throw Error("deep_dive_choice_invalid", "Invalid Deep Dive recovery choice");
  }
  const bool service = kind == "rest_main" || kind == "rest_recruit" ||
                       kind == "rest_revive" || kind == "rest_intensify" ||
                       kind == "rest_awake" || kind == "rest_feedback" ||
                       kind == "shop" || kind == "shop_feedback" || kind == "opening";
  constexpr int service_limit = 1024;
  std::vector<int> revive_ids;
  if (confirm_revive) {
    const auto requested = args.find("role_ids");
    if (kind != "rest_revive" || requested == args.end() || !requested->is_array() ||
        requested->empty() || requested->size() > service_limit)
      throw Error("deep_dive_choice_invalid", "Invalid Deep Dive revive batch");
    for (const auto &role : *requested) {
      if (!role.is_number_integer() || role < 1 || role > std::numeric_limits<int>::max())
        throw Error("deep_dive_choice_invalid", "Invalid Deep Dive revive role");
      const int role_id = role.get<int>();
      if (std::find(revive_ids.begin(), revive_ids.end(), role_id) != revive_ids.end())
        throw Error("deep_dive_choice_invalid", "Duplicate Deep Dive revive role");
      revive_ids.push_back(role_id);
    }
    if (revive_ids.front() != id)
      throw Error("deep_dive_choice_invalid", "Deep Dive revive target must match the first role");
  }
  const bool allow_fill = args.value("formation_fill_enabled", true);
  std::string fixed_party;
  if (const auto requested = args.find("initial_party"); requested != args.end()) {
    if (!requested->is_array() || requested->size() != 5)
      throw Error("deep_dive_choice_invalid", "Invalid fixed Deep Dive party");
    for (const auto &role : *requested) {
      if (!role.is_number_integer() || role.get<int>() < 1)
        throw Error("deep_dive_choice_invalid", "Invalid fixed Deep Dive role");
      fixed_party += std::to_string(role.get<int>()) + ",";
    }
  }
  const bool selection = kind == "options" || kind == "cards";
  const bool direct_confirm = kind == "battle_defeat" || kind == "battle_victory" ||
                              kind == "battle_retry_confirm" ||
                              kind == "rest_shortage" || kind == "rest_finish" ||
                              kind == "formation_fill" || kind == "formation_start" ||
                              kind == "formation_leave" || kind == "formation_quit" ||
                              kind == "formation_finish" || kind == "cleanup" ||
                              kind == "item_feedback" || kind == "boss_entry" ||
                              kind == "event_end" || service;
  const bool supported = selection ? command != "discard" :
                         (kind == "replacement" && command == "discard") ||
                         (direct_confirm && command == "confirm") || confirm_revive;
  if (!read && (revision < 1 || subject < 1 || index < 1 ||
                index > (service || kind == "cards" ? service_limit : 4) || id < 1 ||
                !supported))
    throw Error("deep_dive_choice_invalid", "Invalid Deep Dive choice target");

  const LuaView lua(lua_api(), state);
  constexpr auto key = "AuraBridge.DeepDiveChoice.v1";
  const auto tracking = lua.field(registry, key);
  if (lua.type(tracking) != lua_table) {
    lua.restore(tracking - 1);
    lua.api.create_table(state, 0, 5);
    lua.api.push_string(state, key);
    lua.api.push_value(state, tracking);
    lua.api.raw_set(state, registry);
  }
  static const auto script = std::string(deep_dive_choice_prelude) + deep_dive_reward_choice_script +
                             deep_dive_formation_script + deep_dive_interval_script +
                              deep_dive_interval_subpage_script + deep_dive_shop_script +
                              deep_dive_opening_script + deep_dive_cleanup_script +
                             deep_dive_screen_script + deep_dive_event_choice_script;
  if (lua.api.load_string(state, script.c_str()) != 0)
    throw Error("deep_dive_choice_failed", "Could not load the Deep Dive choice handler");
  lua.api.push_value(state, tracking);
  const bool retry_continue = kind == "rest_main" && command == "confirm" && args.value("retry_continue", false);
  lua.api.push_string(state, retry_continue ? "retry_continue" : command.c_str());
  lua.api.push_integer(state, revision);
  lua.api.push_string(state, kind.c_str());
  for (const int value : {subject, index, id})
    lua.api.push_integer(state, value);
  lua.api.push_integer(state, allow_fill ? 1 : 0);
  lua.api.push_string(state, fixed_party.c_str());
  const bool include_screen = read && args.value("include_screen", false);
  lua.api.push_integer(state, include_screen ? 1 : 0);
  lua.api.push_integer(state, recovery_map_id);
  if (confirm_revive) {
    lua.api.create_table(state, int(revive_ids.size()), 0);
    const int roles = lua.top();
    int position = 1;
    for (const int role : revive_ids) {
      lua.api.push_integer(state, position++);
      lua.api.push_integer(state, role);
      lua.api.raw_set(state, roles);
    }
  } else {
    lua.api.push_nil(state);
  }
  if (lua.api.protected_call(state, 12, 1, 0, 0, nullptr) != 0) {
    size_t size{};
    const auto error = lua.api.string(state, lua.top(), &size);
    throw Error("deep_dive_choice_failed", error ? std::string(error, std::min(size_t(240), size))
                                                  : "The Deep Dive choice handler failed");
  }

  const auto result = lua.top();
  if (lua.type(result) != lua_table)
    throw Error("deep_dive_choice_failed", "Missing Deep Dive choice result");
  const auto status = lua.text(result, "status");
  if (!read)
    return {{"status", status}};
  Json snapshot = {{"schema", "resonance_pc.deep_dive_choice.v1"}, {"status", status},
                   {"kind", lua.text(result, "kind")}};
  for (const auto field : {"reason", "wait_reason", "roster_detail", "page", "outcome",
                           "scene", "event_type", "panel_url"})
    if (auto value = lua.text(result, field); !value.empty())
      snapshot[field] = std::move(value);
  const auto trace_mode = args.value("event_trace", std::string{});
  if (include_screen) {
    const bool player_turn = lua.flag(result, "player_turn");
    snapshot["player_turn"] = player_turn;
    const bool sample_round_end = trace_mode == "sample" && snapshot.value("scene", "") == "unknown" &&
                                  snapshot.value("panel_url", "") == "UI/CubeRogue/Main/CubeRogueMain";
    if (player_turn || sample_round_end) {
      const auto modules = lua.field(registry, "_LOADED");
      const auto model = lua.type(modules) == lua_table
                             ? lua.field(modules, "UICubeRogueMain/UICubeRogueMainDataModel") : 0;
      if (model && lua.type(model) == lua_table &&
          (player_turn || (lua.flag(model, "needStartRound") && lua.flag(model, "needTriggerRoundEnd")))) {
        if (const auto map = lua.number(model, "mapID"))
          snapshot["map_id"] = *map;
        try {
          snapshot["turn"] = read_turn(lua, model);
        } catch (const Error &error) {
          if (error.code != "deep_dive_turn_unavailable")
            throw;
        }
      }
      lua.restore(result);
    }
  }
  for (const auto field : {"selected_count", "available_count", "required_count", "bridge_available_count"})
    if (const auto value = lua.number(result, field))
      snapshot[field] = *value;
  if (lua.flag(result, "boss_encounter"))
    snapshot["boss_encounter"] = true;
  const auto observed_kind = snapshot.at("kind").get<std::string>();
  if (observed_kind == "shop") {
    if (const auto value = lua.amount(result, "balance"))
      snapshot["balance"] = *value;
  } else if (const auto value = lua.number(result, "balance")) {
    snapshot["balance"] = *value;
  }
  for (const auto field : {"party", "roster"}) {
    const auto list = lua.field(result, field);
    if (lua.type(list) == lua_table) {
      const auto count = lua.api.raw_length(state, list);
      if (count > service_limit)
        throw Error("deep_dive_choice_failed", "Invalid Deep Dive party or roster");
      snapshot[field] = Json::array();
      for (int position = 1; position <= int(count); ++position) {
        const auto member = lua.at(list, position);
        int is_number = 0;
        const auto value = lua.api.integer(state, member, &is_number);
        if (!is_number || value < 1)
          throw Error("deep_dive_choice_failed", "Invalid Deep Dive roster entry");
        snapshot[field].push_back(value);
        lua.restore(list);
      }
    }
    lua.restore(result);
  }
  if (trace_mode == "sample" || trace_mode == "stop")
    snapshot["event_trace"] = read_event_trace(state, trace_mode);
  const auto observed_subject = lua.number(result, "subject_id").value_or(0);
  if (status != "ready" && status != "submitted") {
    if (status == "waiting" && observed_subject > 0)
      snapshot["subject_id"] = observed_subject;
    return snapshot;
  }
  const auto observed_revision = lua.number(result, "revision").value_or(0);
  const int rows = lua.field(result, "rows");
  const auto count = lua.type(rows) == lua_table ? lua.api.raw_length(state, rows) : 0;
  const bool observed_service = observed_kind == "shop" || observed_kind == "opening" ||
                                observed_kind.rfind("rest_", 0) == 0;
  if (!observed_revision || !observed_subject || count == 0 ||
      count > (observed_service || observed_kind == "cards" ? size_t(service_limit) : 4))
    throw Error("deep_dive_choice_failed", "Invalid Deep Dive choice list");
  snapshot["revision"] = observed_revision;
  snapshot["subject_id"] = observed_subject;
  snapshot["rows"] = Json::array();
  for (int position = 1; position <= int(count); ++position) {
    const auto row = lua.at(rows, position);
    if (lua.type(row) != lua_table || lua.number(row, "index") != position)
      throw Error("deep_dive_choice_failed", "Invalid Deep Dive choice row");
    const auto option_id = lua.number(row, "id").value_or(0);
    if (!option_id)
      throw Error("deep_dive_choice_failed", "Missing Deep Dive choice ID");
    Json choice = {{"id", option_id}, {"index", position},
                   {"disabled", lua.flag(row, "disabled")}, {"selected", lua.flag(row, "selected")}};
    const auto recommended = lua.field(row, "recommended");
    if (lua.type(recommended) == lua_boolean)
      choice["recommended"] = bool(lua.api.boolean(lua.state, recommended));
    lua.restore(row);
    if (auto action = lua.text(row, "action"); !action.empty())
      choice["action"] = std::move(action);
    for (const auto field : {"level", "awake", "max_awake", "purchased"})
      if (const auto value = lua.number(row, field))
        choice[field] = *value;
    if (observed_kind == "shop") {
      if (const auto value = lua.amount(row, "price"))
        choice["price"] = *value;
    } else if (const auto value = lua.number(row, "price")) {
      choice["price"] = *value;
    }
    snapshot["rows"].push_back(std::move(choice));
    lua.restore(rows);
  }
  return snapshot;
}

// This fixed reader calls the same camera getter and face lookup as the UI.
// It projects the live selection controls in the Unity client viewport.
constexpr auto controls_reader = R"lua(
local model = ...
local actor, cube = model.roleCtrl, model.rubikCube
local controller = package.loaded['UICubeRogueMain/UICubeRoguewMainController']
local camera = controller.FindCamera()
local unity = CS.UnityEngine
local w, h = unity.Screen.width, unity.Screen.height
local result = { width = w, height = h, size = cube.size, face = actor.face, row = actor.x, col = actor.y,
                 moves = {}, rotations = {} }

local function point(transform)
    if not transform or transform:IsNull() or not transform.gameObject.activeInHierarchy then return end
    local p = camera:WorldToScreenPoint(transform.position)
    local x, y = math.floor(p.x + 0.5), math.floor(h - p.y + 0.5)
    if p.z <= 0 or x < 0 or x >= w or y < 0 or y >= h then return end
    return x, y
end

if model.hasConfirmRot == false then
    result.preview_face = cube.GetRotateNextFace(actor.face, model.isHorizon, model.clockwise)
    return result
end
local selected = model.curSelectCube
if selected then result.selected = selected end
for _, cell in ipairs(model.canMoveCubes or {}) do
    local x, y = point(cell.moveBtn)
    if x then
        result.moves[#result.moves + 1] = { face = cell.face, row = cell.row, col = cell.col, x = x, y = y }
    end
end
if actor.rotBtns and not actor.rotBtns:IsNull() and actor.rotBtns.activeInHierarchy then
    local buttons = actor.rotBtns.transform
    -- CubeRogueRoleCtrl assigns these exact arguments to the four children.
    for _, control in ipairs({{'forward', false, -1}, {'back', false, 1},
                              {'left', true, -1}, {'right', true, 1}}) do
        local name, horizontal, clockwise = control[1], control[2], control[3]
        local x, y = point(buttons:Find(name))
        if x then
            result.rotations[#result.rotations + 1] = { name = name, x = x, y = y,
                next_face = cube.GetRotateNextFace(actor.face, horizontal, clockwise) }
        end
    end
end
return result
)lua";

Json read_controls(const LuaView &lua, int model) {
  if (lua.api.load_string(lua.state, controls_reader) != 0)
    throw Error("deep_dive_controls_unavailable", "Could not load the Deep Dive controls reader");
  lua.api.push_value(lua.state, model);
  if (lua.api.protected_call(lua.state, 1, 1, 0, 0, nullptr) != 0) {
    size_t length{};
    const auto details = lua.api.string(lua.state, lua.top(), &length);
    throw Error("deep_dive_controls_unavailable",
                details ? std::string(details, std::min(size_t(240), length)) :
                          "Deep Dive controls are unavailable");
  }
  const int data = lua.top();
  const auto field = [&](int row, const char *name) {
    const auto value = lua.number(row, name);
    if (!value)
      throw Error("deep_dive_controls_unavailable", "Incomplete Deep Dive controls");
    return *value;
  };
  Json result = {{"schema", "resonance_pc.deep_dive_controls.v1"},
                 {"width", field(data, "width")}, {"height", field(data, "height")},
                 {"size", field(data, "size")},
                 {"player", {{"face", field(data, "face")}, {"row", field(data, "row")},
                             {"col", field(data, "col")}}},
                 {"turn", read_turn(lua, model)},
                 {"moves", Json::array()}, {"rotations", Json::array()}};
  if (lua.flag(model, "hasConfirmRot", true) == false) {
    result["preview_face"] = field(data, "preview_face");
    return result;
  }
  const int selected = lua.field(data, "selected");
  if (lua.type(selected) == lua_table)
    result["selected"] = {{"face", field(selected, "face")}, {"row", field(selected, "row")},
                          {"col", field(selected, "col")}};
  lua.restore(data);
  for (const auto key : {"moves", "rotations"}) {
    const int list = lua.field(data, key);
    if (lua.type(list) != lua_table || lua.api.raw_length(lua.state, list) > 32)
      throw Error("deep_dive_controls_unavailable", "Invalid Deep Dive control list");
    const auto count = lua.api.raw_length(lua.state, list);
    for (size_t i = 1; i <= count; ++i) {
      const int item = lua.at(list, int(i));
      Json row = {{"point", {field(item, "x"), field(item, "y")}}};
      if (std::string_view(key) == "moves") {
        row.update({{"face", field(item, "face")}, {"row", field(item, "row")},
                    {"col", field(item, "col")}});
      } else {
        row.update({{"name", lua.text(item, "name")}, {"next_face", field(item, "next_face")}});
      }
      result[key].push_back(std::move(row));
      lua.restore(list);
    }
    lua.restore(data);
  }
  return result;
}

Json read_snapshot(LuaState *state, bool turn_only = false, bool controls_only = false) {
  const LuaView lua(lua_api(), state);
  const auto modules = lua.field(registry, "_LOADED");
  const auto model = lua.type(modules) == lua_table
                         ? lua.field(modules, "UICubeRogueMain/UICubeRogueMainDataModel") : 0;
  const auto rubik = model && lua.type(model) == lua_table ? lua.field(model, "rubikCube") : 0;
  if (!rubik || lua.type(rubik) != lua_table || lua.type(lua.field(rubik, "obj")) != lua_userdata)
    throw Error("deep_dive_board_unavailable", "Open the Deep Dive board before reading a snapshot");
  lua.restore(rubik);
  if (turn_only)
    return read_turn(lua, model);
  if (lua.flag(model, "isRotating") || lua.flag(model, "isResetRoting") ||
      lua.flag(model, "playerMoving") || lua.flag(model, "bossRotating"))
    throw Error("deep_dive_board_busy", "The Deep Dive board is in transition");
  if (controls_only)
    return read_controls(lua, model);
  if (!lua.flag(model, "hasConfirmRot", true))
    throw Error("deep_dive_board_busy", "The Deep Dive board has a pending preview");
  const int size = lua.number(rubik, "size").value_or(0);
  // The client decodes single-digit row/column suffixes in its slot names.
  if (size < 1 || size > 9)
    invalid_board("Unsupported Deep Dive board size");
  const auto cells = lua.field(rubik, "cubeData");
  if (!lua.array(cells, face_count))
    invalid_board("Expected six Deep Dive faces");

  const auto config = lua.field(model, "allConfig");
  const int inspiration = lua.type(config) == lua_table ? lua.number(config, "specialItemId").value_or(0) : 0;
  const auto globals = lua.at(registry, 2);
  const int cache = lua.type(globals) == lua_table ? lua.field(globals, "_dataCache") : 0;
  const int events = cache && lua.type(cache) == lua_table ? lua.field(cache, "ActivityListFactory") : 0;
  const int tags = cache && lua.type(cache) == lua_table ? lua.field(cache, "TagFactory") : 0;
  Json board = {{"schema", "resonance_pc.deep_dive_board.v1"}, {"size", size}, {"coordinate_base", 1},
                {"faces", Json::array()}, {"objects", Json::array()}, {"node_types", Json::object()},
                {"turn", read_turn(lua, model)}};
  if (const auto map = lua.number(model, "mapID"))
    board["map_id"] = *map;
  auto &objects = board["objects"];
  read_actor(lua, model, "roleCtrl", "player", size, objects, true);
  read_actor(lua, model, "bossCtrl", "singularity", size, objects);

  for (int face = 1; face <= face_count; ++face) {
    const auto face_index = lua.at(cells, face);
    if (!lua.array(face_index, size))
      invalid_board("Incomplete Deep Dive face");
    Json rows = Json::array();
    for (int row = 1; row <= size; ++row) {
      const auto row_index = lua.at(face_index, row);
      if (!lua.array(row_index, size))
        invalid_board("Incomplete Deep Dive row");
      Json nodes = Json::array();
      for (int col = 1; col <= size; ++col) {
        const auto cell = lua.at(row_index, col);
        if (lua.type(cell) != lua_table)
          invalid_board("Missing Deep Dive node");
        const auto net = lua.field(cell, "netData");
        const auto event = lua.number(net);
        if (!event && lua.type(net) != lua_nil)
          invalid_board("Unexpected Deep Dive event template");
        const int event_id = event.value_or(0);
        Json node = {{"type", "empty"}};
        if (event_id) {
          const auto record = cache ? cached_record(lua, cache, events, event_id) : 0;
          const int kind = record && lua.type(record) == lua_table ? lua.number(record, "typeId").value_or(0) : 0;
          node = {{"type", node_kind(kind)}, {"event_template_id", event_id}};
          if (kind) {
            node["type_id"] = kind;
            const auto key = std::to_string(kind);
            if (!board["node_types"].contains(key)) {
              const auto tag = cached_record(lua, cache, tags, kind);
              const auto name = tag && lua.type(tag) == lua_table ? lua.text(tag, "eventTypeName") : std::string{};
              board["node_types"][key] = {{"type", node_kind(kind)}, {"name", name}};
            }
          }
        }
        lua.restore(cell);
        if (const auto id = lua.number(cell, "realId"))
          node["event_id"] = *id;
        read_items(lua, cell, face, row, col, inspiration, objects);
        nodes.push_back(std::move(node));
        lua.restore(row_index);
      }
      rows.push_back(std::move(nodes));
      lua.restore(face_index);
    }
    board["faces"].push_back({{"face", face}, {"rows", std::move(rows)}});
    lua.restore(face_index - 1);
  }
  // Leave room for the standard reply envelope within the 64 KiB bridge limit.
  if (board.dump().size() > 63 * 1024)
    throw Error("deep_dive_board_too_large", "The board snapshot exceeds the bridge message limit");
  return board;
}
} // namespace

bool deep_dive_board_available() {
  try {
    lua_api();
    return true;
  } catch (const Error &) {
    return false;
  }
}

nlohmann::json read_combat_snapshot(bool include_piles, bool strategy, const Json &rule_card_ids) {
  if (!rule_card_ids.is_array() || rule_card_ids.size() > 128)
    throw Error("combat_rule_ids_invalid", "Expected at most 128 combat rule card IDs");
  for (const auto &id : rule_card_ids)
    if (!id.is_number_integer() || id <= 0 || id > 2147483647)
      throw Error("combat_rule_ids_invalid", "Invalid combat rule card ID");
  const auto rule_ids_json = rule_card_ids.dump();
  const auto state = current_lua_state();
  if (!state)
    return {{"schema", "resonance_pc.combat_snapshot.v1"}, {"status", "waiting"},
            {"wait_reason", "lua_state_unavailable"}};

  const LuaView lua(lua_api(), state);
  if (lua.load_script(combat_snapshot_script,
                      {"Aura.Resonance.CombatSnapshot.Reader", "Aura.Resonance.CombatSnapshot.Source"}) != 0)
    throw Error("combat_snapshot_failed", "Could not load the combat snapshot reader");

  lua.api.push_integer(state, include_piles ? 1 : 0);
  lua.api.push_integer(state, strategy ? 1 : 0);
  lua.api.push_string(state, rule_ids_json.c_str());
  const auto failed = lua.api.protected_call(state, 3, 1, 0, 0, nullptr) != 0;
  if (!failed && lua.type(lua.top()) == lua_nil)
    return {{"schema", "resonance_pc.combat_snapshot.v1"}, {"status", "waiting"},
            {"wait_reason", "lua_globals_unavailable"}};
  size_t length{};
  const auto encoded = lua.api.string(state, lua.top(), &length);
  if (failed || !encoded || length > 60 * 1024)
    throw Error("combat_snapshot_failed", failed && encoded ? std::string(encoded, std::min(length, size_t(240)))
                                                            : "Invalid combat snapshot payload");
  auto data = Json::parse(encoded, encoded + length);
  if (data.value("status", "") == "ready") {
    const auto normalize_array = [](Json &rows) {
      if (rows.is_object() && rows.empty())
        rows = Json::array();
      if (!rows.is_array())
        throw Error("combat_snapshot_failed", "Invalid combat entity list");
    };
    normalize_array(data.at("hand"));
    for (const auto key : {"allies", "enemies", "additional_allies"}) {
      if (key == std::string_view("additional_allies") && !strategy)
        continue;
      normalize_array(data.at(key));
      for (auto &unit : data.at(key))
        if (unit.contains("buffs"))
          normalize_array(unit.at("buffs"));
    }
    if (include_piles)
      for (const auto key : {"draw_pile", "discard_pile"})
        normalize_array(data.at(key).at("card_groups"));
    if (data.contains("card_rules"))
      for (auto &rule : data.at("card_rules"))
        for (const auto key : {"conditions", "actions", "linked_card_ids"})
          normalize_array(rule.at(key));
    read_combat_controls(data, include_piles, strategy);
    auto &draw = data.at("draw_pile");
    if (draw.contains("order") && data.dump().size() > 60 * 1024) {
      draw.erase("order");
      draw["order_status"] = "response_limit";
    }
  }
  return data;
}

nlohmann::json confirm_combat_discard(const nlohmann::json &args) {
  const auto battle_id = args.at("battle_id").get<int>();
  Json result{{"schema", "resonance_pc.combat_action.v1"}, {"command", "confirm_discard"},
              {"status", "blocked"}, {"input_sent", false}};
  const auto state = current_lua_state();
  if (!state) {
    result["reason"] = "battle_unavailable";
    return result;
  }
  const LuaView lua(lua_api(), state);
  if (lua.api.load_string(state, combat_discard_confirm_script) != 0)
    throw Error("combat_action_invalid", "Could not load the discard confirmation handler");
  lua.api.push_integer(state, battle_id);
  const auto failed = lua.api.protected_call(state, 1, 1, 0, 0, nullptr) != 0;
  size_t length{};
  const auto raw = lua.api.string(state, lua.top(), &length);
  if (failed || !raw || length > 240)
    throw Error("combat_action_outcome_unknown", raw ? std::string(raw, std::min(length, size_t(240))) :
                                                    "Discard confirmation outcome is unavailable");
  const std::string outcome(raw, length);
  if (outcome == "submitted") {
    result["status"] = outcome;
    result["input_sent"] = true;
    result["battle_id"] = battle_id;
  } else {
    result["reason"] = outcome;
  }
  return result;
}

nlohmann::json read_deep_dive_board(bool turn_only, bool controls_only) {
  auto state = current_lua_state();
  if (!state)
    throw Error("deep_dive_board_unavailable", "The game Lua state is unavailable");
  return read_snapshot(state, turn_only, controls_only);
}

nlohmann::json execute_deep_dive_action(const nlohmann::json &args) {
  const auto state = current_lua_state();
  if (!state)
    throw Error("deep_dive_board_unavailable", "The game Lua state is unavailable");
  return perform_action(state, args);
}

nlohmann::json execute_deep_dive_choice(const nlohmann::json &args) {
  const auto state = current_lua_state();
  if (state)
    return perform_choice(state, args);

  // The client can replace its Lua environment during battle exit.
  if (args.at("command") != "read")
    return {{"status", "waiting"}};

  Json snapshot = {{"schema", "resonance_pc.deep_dive_choice.v1"},
                   {"status", "waiting"},
                   {"kind", "none"},
                   {"wait_reason", "lua_state_unavailable"}};
  if (args.value("include_screen", false)) {
    snapshot["scene"] = "unknown";
    snapshot["player_turn"] = false;
  }
  return snapshot;
}
namespace {
Json execute_panel_script(const Json &args, const char *script, const char *registry_key,
                           const char *unavailable_code, const char *failed_code,
                           ScriptCacheKeys cache = {}) {
  auto state = current_lua_state();
  if (!state)
    throw Error(unavailable_code, "The game Lua state is unavailable");
  const LuaView lua(lua_api(), state);
  if (lua.load_script(script, cache) != 0)
    throw Error(failed_code, "Could not load the panel handler");
  const auto encoded = args.dump();
  lua.api.push_string(state, encoded.c_str());
  auto tracking = lua.field(registry, registry_key);
  if (lua.type(tracking) != lua_table) {
    lua.restore(tracking - 1);
    lua.api.create_table(state, 0, 5);
    tracking = lua.top();
    lua.api.push_string(state, registry_key);
    lua.api.push_value(state, tracking);
    lua.api.raw_set(state, registry);
  }
  const auto failed = lua.api.protected_call(state, 2, 1, 0, 0, nullptr) != 0;
  size_t length{};
  const auto raw = lua.api.string(state, lua.top(), &length);
  if (failed || !raw || length > 60 * 1024)
    throw Error(failed_code, failed && raw ? std::string(raw, std::min(length, size_t(240))) :
                                          "Invalid panel response");
  try {
    return Json::parse(raw, raw + length);
  } catch (const Json::parse_error &) {
    throw Error(failed_code, "Malformed panel response");
  }
}

bool island_integer_in_range(const Json &args, const char *key, int min, int max) {
  const auto &value = args.at(key);
  return value.is_number_integer() && value >= min && value <= max;
}

bool valid_island_instance(const std::string &instance) {
  return !instance.empty() && instance.size() <= 32 && instance.find_first_not_of("0123456789") == std::string::npos;
}
} // namespace

nlohmann::json read_recruit_history(const Json &args) {
  return execute_panel_script(args, recruit_history_script, "AuraResonance.RecruitHistory.v1",
                              "recruit_history_unavailable", "recruit_history_failed");
}

nlohmann::json read_player_characters() {
  return execute_panel_script(Json::object(), player_characters_script, "AuraResonance.Characters.v1",
                              "player_characters_unavailable", "player_characters_failed");
}

nlohmann::json read_prison_snapshot(const Json &args) {
  auto section = args.value("section", "summary");
  if (section != "summary" && section != "production" && section != "people" &&
      section != "supply" && section != "panel")
    throw Error("prison_snapshot_invalid", "Unrecognized reforming center section");
  return execute_panel_script({{"section", section}}, prison_snapshot_script.c_str(),
                              "AuraResonance.Prison.v1", "prison_snapshot_unavailable",
                              "prison_snapshot_failed");
}

nlohmann::json execute_prison_action(const Json &args) {
  auto key = args.value("request_id", "");
  if (key.size() != 32 || key.find_first_not_of("0123456789abcdef") != std::string::npos ||
      args.value("command", "").empty() || args.dump().size() > 4096)
    throw Error("prison_action_invalid", "Invalid reforming center UI request");
  return execute_panel_script(args, prison_action_script.c_str(), "AuraResonance.Prison.v1",
                              "prison_action_unavailable", "prison_action_failed");
}

nlohmann::json read_warehouse_inventory(bool items, bool materials, bool equipment) {
  if (!items && !materials && !equipment)
    throw Error("warehouse_inventory_invalid", "No warehouse category selected");
  return execute_panel_script(Json{{"items", items}, {"materials", materials}, {"equipment", equipment}},
                              warehouse_inventory_script, "AuraResonance.Warehouse.v1",
                              "warehouse_inventory_unavailable", "warehouse_inventory_failed");
}

nlohmann::json execute_island_layout(const nlohmann::json &args) {
  const auto command = args.at("command").get<std::string>();
  const auto integer_in_range = [&args](const char *key, int min, int max) {
    return island_integer_in_range(args, key, min, max);
  };
  if (command == "status") {
    if (!integer_in_range("operation_id", 1, std::numeric_limits<int>::max()))
      throw Error("island_layout_invalid", "Invalid island operation ID");
  } else if (command == "place" || command == "store" || command == "arrange" ||
             command == "open_editor" || command == "close_editor") {
    const auto room = args.at("room_id").get<std::string>();
    if (room.empty() || room.size() > 64 ||
        (command != "open_editor" && !integer_in_range("revision", 1, std::numeric_limits<int>::max())))
      throw Error("island_layout_invalid", "Invalid island room or revision");
    if (command == "arrange") {
      const auto &placements = args.at("placements");
      if (!placements.is_array() || placements.size() > 128)
        throw Error("island_layout_invalid", "Invalid island placement list");
      for (const auto &placement : placements) {
        if (!island_integer_in_range(placement, "furniture_id", 1, std::numeric_limits<int>::max()) ||
            !island_integer_in_range(placement, "x", 0, 1023) || !island_integer_in_range(placement, "y", 0, 1023))
          throw Error("island_layout_invalid", "Invalid furniture ID or floor coordinate");
        if (placement.contains("instance_id") &&
            !valid_island_instance(placement.at("instance_id").get<std::string>()))
          throw Error("island_layout_invalid", "Invalid furniture instance ID");
        if (placement.contains("layer") &&
            (!island_integer_in_range(placement, "layer", 0, 2) || placement.contains("instance_id")))
          throw Error("island_layout_invalid", "Invalid stack layer");
      }
    }
    if (command == "place" &&
        (!integer_in_range("furniture_id", 1, std::numeric_limits<int>::max()) ||
         !integer_in_range("x", 0, 1023) || !integer_in_range("y", 0, 1023)))
      throw Error("island_layout_invalid", "Invalid furniture ID or floor coordinate");
    if (command == "store") {
      const auto instance = args.at("instance_id").get<std::string>();
      if (!valid_island_instance(instance))
        throw Error("island_layout_invalid", "Invalid furniture instance ID");
    }
  } else if (command != "inventory" && command != "summary") {
    throw Error("island_layout_invalid", "Unknown island layout command");
  }

  auto result = execute_panel_script(args, island_layout_script, "AuraResonance.IslandLayout.v1",
                                      "island_layout_unavailable", "island_layout_failed");
  for (const auto key : {"inventory", "islands", "placements", "placed", "moved", "stored", "skipped", "blocked_floor_cells"}) {
    if (result.contains(key) && result[key].is_object() && result[key].empty())
      result[key] = Json::array();
  }
  return result;
}

nlohmann::json execute_island_shop(const nlohmann::json &args) {
  const auto command = args.at("command").get<std::string>();
  if (command == "page" || command == "open" || command == "close") {
    // These commands need no shop or transaction arguments.
  } else if (command == "instances") {
    if (!island_integer_in_range(args, "furniture_id", 1, std::numeric_limits<int>::max()))
      throw Error("island_shop_invalid", "Invalid furniture configuration ID");
  } else {
    const auto id = args.at("request_id").get<std::string>();
    if (id.empty() || id.size() > 64 || id.find_first_not_of(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-") != std::string::npos)
      throw Error("island_shop_invalid", "Invalid island shop request ID");
    if (command != "status") {
      const auto phase = args.at("phase").get<std::string>();
      if (phase != "prepare" && phase != "commit")
        throw Error("island_shop_invalid", "Invalid island shop trade phase");
      if (command == "buy") {
        if (!island_integer_in_range(args, "commodity_id", 1, std::numeric_limits<int>::max()) ||
            !island_integer_in_range(args, "quantity", 1, std::numeric_limits<int>::max()) || args.contains("instance_id"))
          throw Error("island_shop_invalid", "Invalid commodity ID or purchase quantity");
        if (args.contains("expected_furniture_id") &&
            !island_integer_in_range(args, "expected_furniture_id", 1, std::numeric_limits<int>::max()))
          throw Error("island_shop_invalid", "Invalid expected furniture configuration ID");
      } else if (command == "sell") {
        if (!valid_island_instance(args.at("instance_id").get<std::string>()) ||
            args.contains("commodity_id") || args.contains("quantity"))
          throw Error("island_shop_invalid", "Invalid furniture instance ID");
      } else {
        throw Error("island_shop_invalid", "Unknown island shop command");
      }
    }
  }
  auto result = execute_panel_script(args, island_shop_script, "AuraResonance.IslandShop.v1",
                                      "island_shop_unavailable", "island_shop_failed");
  if (result.contains("instance_ids") && result["instance_ids"].is_object() && result["instance_ids"].empty())
    result["instance_ids"] = Json::array();
  return result;
}

namespace {
Json witches_preferences(const Json &args) {
  // Park 60600003. A preference ranks known choices; it cannot supply a new
  // target, callback name, price, or command to any game panel.
  static constexpr int books[] = {
      60200059, 60200064, 60200065, 60200092, 60200103, 60200105, 60200106, 60200107, 60200108,
      60200116, 60200119, 60200120, 60200121, 60200123, 60200125, 60200126, 60200127, 60200129,
      60200135, 60200136, 60200137, 60200140, 60200142, 60200143, 60200147, 60200148, 60200152,
      60200153, 60200154, 60200155, 60200160, 60200164, 60200165, 60200166, 60200173};
  Json result = {{"book_priority", Json::array()}, {"upgrade_priority", Json::array()},
                 {"blocked_books", Json::array()}, {"tea_priority", Json::array()},
                 {"flame_priority", Json::array()}, {"free_refresh", true}, {"upgrade_follow_books", true}};
  if (!args.contains("strategy")) return result;
  const auto &strategy = args.at("strategy");
  if (!strategy.is_object() || strategy.size() > result.size())
    throw Error("witches_invalid", "Invalid strategy");
  for (const auto &[key, value] : strategy.items()) {
    if (!result.contains(key))
      throw Error("witches_invalid", "Unsupported strategy field");
    if (result[key].is_boolean()) {
      if (!value.is_boolean()) throw Error("witches_invalid", "Invalid strategy switch");
      result[key] = value;
      continue;
    }
    const bool tea = key == "tea_priority", flame = key == "flame_priority";
    if (!value.is_array() || value.size() > (tea ? 11u : 35u))
      throw Error("witches_invalid", "Invalid strategy list");
    auto &ids = result[key];
    for (const auto &entry : value) {
      if (!entry.is_number_integer() || entry < 1 || entry > 99999999)
        throw Error("witches_invalid", "Invalid strategy ID");
      const auto item = entry.get<int>();
      const bool known = tea ? (item >= 12303136 && item <= 12303146)
                         : flame ? (item >= 60800045 && item <= 60800079)
                                 : std::binary_search(std::begin(books), std::end(books), item);
      if (!known || std::find(ids.begin(), ids.end(), entry) != ids.end())
        throw Error("witches_invalid", "Unknown or duplicate strategy ID");
      ids.push_back(item);
    }
  }
  return result;
}
} // namespace

Json execute_bstower(const Json &args, bool submit) {
  if (!args.is_object() || !args.contains("run_id") || !args.at("run_id").is_string())
    throw Error("bstower_invalid", "Missing run identity");
  const auto id = args.at("run_id").get<std::string>();
  if (id.size() != 32 || id.find_first_not_of("0123456789abcdef") != std::string::npos)
    throw Error("bstower_invalid", "Invalid run identity");
  Json request = {{"run_id", id}, {"commit", submit}};
  if (submit) {
    request["issued_ms"] = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
    const auto request_id = args.value("request_id", std::string{});
    const auto button = args.value("button", std::string{});
    if (request_id.size() != 32 || request_id.find_first_not_of("0123456789abcdef") != std::string::npos ||
        button.empty() || button.size() > 64 || !args.contains("token") || !args["token"].is_number_integer())
      throw Error("bstower_invalid", "Invalid tower action");
    request["request_id"] = request_id;
    request["button"] = button;
    request["token"] = args["token"];
    if (button == "start") {
      if (!args.contains("start_difficulty") || !args["start_difficulty"].is_number_integer() ||
          args["start_difficulty"] < 1 || args["start_difficulty"] > 4 ||
          !args.contains("clarity_reserve") || !args["clarity_reserve"].is_number_integer() ||
          args["clarity_reserve"] < 0 || args["clarity_reserve"] > 2147483647)
        throw Error("bstower_invalid", "Missing or invalid Winter Tower start options");
      request["start_difficulty"] = args["start_difficulty"];
      request["clarity_reserve"] = args["clarity_reserve"];
    }
  }
  for (auto key : {"include_map", "include_preview"}) {
    if (args.contains(key) && !args.at(key).is_boolean())
      throw Error("bstower_invalid", "Invalid snapshot option");
    request[key] = args.value(key, true);
  }
  static const auto script = std::string(bstower_prelude) + bstower_input + bstower_fields +
                             bstower_player + bstower_estimates + bstower_snapshot;
  auto result = execute_panel_script(request, script.c_str(), "AuraResonance.BSTower.v1",
                                     "bstower_unavailable", "bstower_failed",
                                     {"AuraResonance.BSTower.Reader", "AuraResonance.BSTower.Source"});
  if (result.contains("map") && result.at("map").contains("tiles")) {
    auto &tiles = result.at("map").at("tiles");
    if (tiles.is_object() && tiles.empty()) tiles = Json::array();
  }
  return result;
}

Json execute_witches(const Json &args, bool submit) {
  const auto id = args.value("run_id", std::string{});
  if (id.size() != 32 || id.find_first_not_of("0123456789abcdef") != std::string::npos)
    throw Error("witches_invalid", "Invalid run identity");
  // Only the action RPC can authorize a callback. No caller-supplied code or button paths.
  Json request = {{"run_id", id}, {"commit", submit}, {"include_map", !submit && args.value("include_map", false)}};
  request["strategy"] = witches_preferences(args);
  request["strategy_key"] = request.at("strategy").dump();
  if (submit) {
    for (auto key : {"kind", "action", "id", "index", "revision", "request_id"}) {
      if (!args.contains(key) || !args[key].is_primitive() || args[key].dump().size() > 100)
        throw Error("witches_invalid", "Missing or invalid action target");
      request[key] = args[key];
    }
    if (!request["index"].is_number_integer() || !request["revision"].is_number_integer() ||
        !request["request_id"].is_string() || request["request_id"].empty())
      throw Error("witches_invalid", "Invalid action version or request identity");
  }
  static const auto script = std::string(witches_prelude) + witches_map_script + witches_events_script +
                             witches_battle_script + witches_dispatch;
  auto result = execute_panel_script(request, script.c_str(), "AuraResonance.Witches.v1",
                                     "witches_unavailable", "witches_failed");
  for (auto key : {"rows", "book_ids", "wearing_ids", "placed_ids", "seals", "map", "route_ids",
                   "extra_moves", "rewards", "convoy_path", "book_layout", "preview_layout",
                   "book_candidates", "upgrade_candidates"}) {
    if (result.contains(key) && result[key].is_object() && result[key].empty())
      result[key] = Json::array();
  }
  if (result.contains("map")) {
    for (auto &cell : result["map"]) {
      if (cell.is_array()) {
        for (size_t edge = 6; edge < cell.size(); ++edge) {
          if (cell[edge].is_object() && cell[edge].empty()) cell[edge] = Json::array();
        }
      }
    }
  }
  return result;
}
} // namespace bridge
