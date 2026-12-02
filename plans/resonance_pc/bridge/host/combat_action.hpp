#pragma once

#include <nlohmann/json.hpp>

namespace bridge {
nlohmann::json execute_combat_action(const nlohmann::json &args);
nlohmann::json confirm_combat_discard(const nlohmann::json &args);
void read_combat_controls(nlohmann::json &snapshot, bool include_piles, bool strategy);
}
