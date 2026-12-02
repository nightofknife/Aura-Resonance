#include "combat_action.hpp"
#include "il2cpp.hpp"

#include <algorithm>
#include <limits>

namespace bridge {
namespace {
using Json = nlohmann::json;
// Enum values from the qualified client profile.
constexpr int fight_phase = 4;
constexpr int in_hand = 1;
constexpr int leader_card_index = 99;

Obj manager(Obj bus, const char *name) {
  bool allow_missing = true;
  return il.call(bus, "GetManager", {il.string(name), &allow_missing});
}

bool live_widget(Obj widget) {
  return il.alive(widget) &&
         il.scalar<bool>(il.call(il.call(widget, "get_gameObject"), "get_activeInHierarchy"));
}

Obj battle_ui(Obj bus) {
  auto ui_manager = manager(bus, "BattleUIManager");
  return ui_manager ? il.get<Obj>(ui_manager, "battleUI") : nullptr;
}

bool interactable(Obj button) {
  return live_widget(button) && il.scalar<bool>(il.call(button, "IsInteractable"));
}

void read_draw_order(Obj cards, Json &draw) {
  draw["order_status"] = "unavailable";
  const int count = draw.at("count").get<int>();
  if (count == 0) {
    draw["order"] = Json::array();
    draw["order_status"] = "verified";
    return;
  }
  if (!cards || count < 0 || count > 512 || !draw.contains("next_card"))
    return;

  auto deck = il.get<Obj>(cards, "deck"); // R.LinkHead<Battle.CardProperty>
  if (!deck || il.get<int>(deck, "count") != count)
    return;
  auto first = il.get<Obj>(deck, "first");
  auto last = il.get<Obj>(deck, "last");
  auto next = il.call(cards, "GetNextCard");
  if (!first || !last || !next ||
      il.get<int>(next, "cardUniqueId") != draw.at("next_card").at("instance_id"))
    return;

  draw["order_status"] = "unverified";
  const bool forward = il.get<Obj>(first, "item") == next;
  const bool backward = il.get<Obj>(last, "item") == next;
  if ((!forward && !backward) || (count > 1 && forward && backward))
    return;

  auto node = forward ? first : last;
  const auto step = forward ? "next" : "pre";
  auto order = Json::array();
  for (int i = 0; i < count; ++i) {
    auto property = node ? il.get<Obj>(node, "item") : nullptr;
    if (!property)
      return;
    auto card = il.call(property, "get_fakeCard");
    if (!card)
      card = il.call(property, "get_card");
    auto config = card ? il.get<Obj>(card, "ca") : nullptr;
    if (!config)
      return;
    Json row{{"instance_id", il.get<int>(property, "cardUniqueId")}, {"card_id", il.get<int>(config, "id")}};
    auto skill = il.get<Obj>(card, "skillCA");
    if (skill)
      row["skill_id"] = il.get<int>(skill, "id");
    order.push_back(std::move(row));
    node = il.get<Obj>(node, step);
  }
  if (node || order.front().at("card_id") != draw.at("next_card").at("card_id"))
    return;
  draw["order"] = std::move(order);
  draw["order_status"] = "verified";
}

int targeting_mask(Obj card, const std::string &color) {
  const auto side = [&](const char *value) {
    return il.scalar<int>(il.call(card, "GetTargetMask", {il.string(value)}));
  };
  if (color == "AttackTest")
    return side("Enemy");
  if (color == "HealTest")
    return side("Ally");
  if (color == "HealAndAttackTest")
    return side("Ally") | side("Enemy");
  return il.scalar<int>(il.call(card, "GetTargetMask"));
}

void read_strategy_card(Obj property, Json &row) {
  if (!property)
    return;
  auto card = il.call(property, "get_fakeCard");
  if (!card)
    card = il.call(property, "get_card");
  if (card)
    row["target_mask"] = targeting_mask(card, row.value("target_color", "Normal"));
}

Obj find_target(Obj bus, int mask, const std::string &instance_id) {
  auto units = manager(bus, "UnitManager");
  if (!units || !mask)
    return nullptr;
  auto groups = il.call(units, "GetUnitListByHitMask", {&mask});
  if (!groups)
    return nullptr;
  const int sides = il.scalar<int>(il.call(groups, "get_Count"));
  for (int side = 0; side < sides; ++side) {
    auto group = il.call(groups, "get_Item", {&side});
    if (!group)
      continue;
    const int count = il.scalar<int>(il.call(group, "get_Count"));
    for (int i = 0; i < count; ++i) {
      auto unit = il.call(group, "get_Item", {&i});
      if (unit && il.get<bool>(unit, "isAlive") &&
          il.utf8(il.call(unit, "get_uniqueId")) == instance_id)
        return unit;
    }
  }
  return nullptr;
}

void submit(Method method, Obj receiver, std::initializer_list<void *> arguments = {}) {
  try {
    il.invoke(method, receiver, arguments);
  } catch (const Error &error) {
    throw Error("combat_action_outcome_unknown", error.what());
  }
}
} // namespace

void read_combat_controls(nlohmann::json &snapshot, bool include_piles, bool strategy) {
  auto bus = il.static_object(il.klass("", "CBus"), "_instance");
  auto ui = bus ? battle_ui(bus) : nullptr;
  auto button = ui ? il.get<Obj>(ui, "_btnDiscardAllHandCards") : nullptr;
  const bool visible = live_widget(button);
  const bool clickable = visible && il.scalar<bool>(il.call(button, "IsInteractable"));
  auto &discard = snapshot.at("discard_pile");
  discard["button"] = {{"visible", visible}, {"interactable", clickable}};
  const bool confirmation_open = snapshot.value("panel", "") == "UI/Battle/GroupDiscardTip";
  discard["confirmation_open"] = confirmation_open;
  discard["can_activate"] = !confirmation_open && clickable && discard.value("ready", false) &&
      snapshot.value("phase", "") == "Fight" && !snapshot.value("native_auto", true) && !snapshot.at("hand").empty();
  auto controller = bus ? manager(bus, "BattleControlManager") : nullptr;
  auto team = controller ? il.get<Obj>(controller, "currentPlayerTeamData") : nullptr;
  auto battle_data = team ? il.get<Obj>(team, "battleData") : nullptr;
  auto result = battle_data ? il.call(battle_data, "get_BattleResult") : nullptr;
  auto order = result ? il.get<Obj>(result, "cardOrder") : nullptr;
  if (order) {
    const int count = il.scalar<int>(il.call(order, "get_Count"));
    snapshot["recorded_card_count"] = count;
    auto recent = Json::array();
    const int depth = strategy ? 8 : 1;
    for (int index = (std::max)(0, count - depth); index < count; ++index) {
      auto entry = il.call(order, "get_Item", {&index});
      if (!entry)
        continue;
      Json row{{"card_id", il.get<int>(entry, "cardId")}, {"owner_id", il.get<int>(entry, "ownerId")},
               {"is_captain", il.get<bool>(entry, "hasLeaderCardSign")}};
      if (index == count - 1)
        snapshot["last_recorded_card"] = row;
      if (strategy) {
        row["sequence"] = index + 1;
        row["has_captain_card_sign"] = row.at("is_captain");
        recent.push_back(std::move(row));
      }
    }
    if (strategy)
      snapshot["recent_card_records"] = std::move(recent);
  }
  auto cards = team && (include_piles || strategy) ? il.get<Obj>(team, "cardSystem") : nullptr;
  if (strategy && cards) {
    for (auto &row : snapshot.at("hand")) {
      int index = row.at("hand_index").get<int>();
      read_strategy_card(il.call(cards, "GetCardPropertyByHandIndex", {&index}), row);
    }
    auto &captain = snapshot.at("captain");
    if (captain.contains("card"))
      read_strategy_card(il.get<Obj>(cards, "leaderCard"), captain.at("card"));
  }
  if (include_piles) {
    read_draw_order(cards, snapshot.at("draw_pile"));
  }
}

nlohmann::json execute_combat_action(const nlohmann::json &args) {
  const auto command = args.at("command").get<std::string>();
  if (command != "play_card" && command != "captain" && command != "discard_hand")
    throw Error("combat_action_invalid", "Unknown combat action");
  const auto target_id = args.value("target_instance_id", std::string{});
  if (target_id.size() > 128 || (command == "discard_hand" && !target_id.empty()))
    throw Error("combat_action_invalid", "Invalid combat target instance");

  Json result{{"schema", "resonance_pc.combat_action.v1"}, {"status", "blocked"},
              {"command", command}, {"input_sent", false}};
  const auto blocked = [&](const char *reason) {
    result["reason"] = reason;
    return result;
  };
  auto bus = il.static_object(il.klass("", "CBus"), "_instance");
  if (!bus || il.get<bool>(bus, "IsClearing") || il.get<bool>(bus, "IsDestroying"))
    return blocked("battle_unavailable");
  auto controller = manager(bus, "BattleControlManager");
  if (!controller || il.get<int>(controller, "currentState") != fight_phase ||
      il.scalar<bool>(il.call(controller, "get_isUseCardAI")))
    return blocked("manual_battle_unavailable");
  auto team = il.get<Obj>(controller, "currentPlayerTeamData");
  if (!team)
    return blocked("battle_team_unavailable");
  const auto battle_id = il.scalar<int>(il.call(team, "GetHashCode"));
  if (args.contains("battle_id") && args.at("battle_id") != battle_id)
    return blocked("battle_changed");
  result["battle_id"] = battle_id;
  result["battle_frame"] = il.scalar<int>(il.call(controller, "GetBattleFrame"));

  auto cards = il.get<Obj>(team, "cardSystem");
  auto ui = battle_ui(bus);
  if (!cards || !ui)
    return blocked("battle_controls_unavailable");

  if (command == "discard_hand") {
    if (il.scalar<int>(il.call(cards, "GetHandCardNum")) == 0)
      return blocked("discard_hand_empty");
    if (!il.scalar<bool>(il.call(team, "IsDiscardBtnReady")))
      return blocked("discard_not_ready");
    auto button = il.get<Obj>(ui, "_btnDiscardAllHandCards");
    if (!interactable(button))
      return blocked("discard_button_unavailable");
    submit(il.method(ui, "BtnDiscardClick", 0, true), ui);
  } else {
    const bool is_captain = command == "captain";
    Obj property{};
    int index = leader_card_index;
    if (is_captain) {
      property = il.get<Obj>(cards, "leaderCard");
      if (!property || !il.scalar<bool>(il.call(cards, "get_isLeaderCardEnable")) ||
          il.call(cards, "GetCardPropertyByHandIndex", {&index}) != property)
        return blocked("captain_not_ready");
      auto widget = il.get<Obj>(ui, "_leaderCard");
      auto button = live_widget(widget) ? il.get<Obj>(widget, "_btnSkill") : nullptr;
      if (!interactable(button))
        return blocked("captain_button_unavailable");
    } else {
      const auto &requested = args.at("hand_instance_id");
      if (!requested.is_number_integer() || requested <= 0 || requested > std::numeric_limits<int>::max())
        throw Error("combat_action_invalid", "Expected a positive hand instance ID");
      int instance_id = requested.get<int>();
      result["hand_instance_id"] = instance_id;
      index = il.scalar<int>(il.call(cards, "GetHandCardIndexByHandCardUniqueId", {&instance_id}));
      const int count = il.scalar<int>(il.call(cards, "GetHandCardNum"));
      if (index < 0 || index >= count)
        return blocked("hand_instance_missing");
      property = il.call(cards, "GetCardPropertyByHandIndex", {&index});
      if (!property || il.get<int>(property, "cardUniqueId") != instance_id ||
          il.get<int>(property, "state") != in_hand)
        return blocked("hand_instance_missing");
      auto node = il.call(ui, "GetHandCardNodeByHandUniqueIndex", {&instance_id});
      auto widget = node ? il.get<Obj>(node, "item") : nullptr;
      if (!live_widget(widget) || il.get<bool>(widget, "_isCooldown") ||
          il.scalar<bool>(il.call(ui, "IsBanCardView", {widget})))
        return blocked("card_control_unavailable");
    }
    auto card = il.call(property, "get_fakeCard");
    if (!card)
      card = il.call(property, "get_card");
    auto owner = card ? il.get<Obj>(card, "owner") : nullptr;
    if (!owner || !il.get<bool>(owner, "isAlive") || !il.scalar<bool>(il.call(property, "IsEnoughCost")))
      return blocked("card_not_ready");
    if (is_captain && args.contains("captain_owner_id")) {
      auto owner_config = il.get<Obj>(owner, "ca");
      if (!owner_config || il.get<int>(owner_config, "id") != args.at("captain_owner_id"))
        return blocked("captain_owner_changed");
    }

    auto config = il.get<Obj>(card, "ca");
    if (!config)
      return blocked("card_targeting_unavailable");
    auto color = il.utf8(il.get<Obj>(config, "targetColor"));
    if (color.empty())
      color = "Normal";
    const bool requires_target = il.get<bool>(config, "isUseSingleTarget") || color != "Normal";
    if (requires_target && target_id.empty())
      return blocked("card_requires_target");
    auto target = target_id.empty() ? nullptr : find_target(bus, targeting_mask(card, color), target_id);
    if (!target_id.empty() && !target)
      return blocked("card_target_unavailable");
    auto point = target ? il.call(target, "GetHitPoint") : nullptr;
    int64_t x = point ? il.get<int64_t>(point, "x_SN") : 0;
    int64_t z = point ? il.get<int64_t>(point, "z_SN") : 0;
    auto unique_id = target ? il.call(target, "get_uniqueId") : il.string("");
    if (is_captain) {
      // CardAIActionUseCard queues the same operation as the battle UI. Index 99 resolves the leader card.
      bool refresh_cards = false;
      int team_card_index = -1;
      result["card_id"] = il.get<int>(config, "id");
      submit(il.method(team, "AddOperation", 6, true), team,
             {&index, &x, &z, unique_id, &refresh_cards, &team_card_index});
    } else {
      submit(il.method(team, "UseCard", 5, true), team, {&index, target, &x, &z, unique_id});
    }
  }
  result["status"] = "submitted";
  result["input_sent"] = true;
  return result;
}
} // namespace bridge
