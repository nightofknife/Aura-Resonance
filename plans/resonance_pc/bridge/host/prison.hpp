#pragma once
#include <nlohmann/json.hpp>
#include <string>

namespace bridge {
nlohmann::json read_prison_snapshot(const nlohmann::json &args);

nlohmann::json execute_prison_action(const nlohmann::json &args);
extern const std::string prison_snapshot_script;
extern const std::string prison_action_script;
} // namespace bridge
