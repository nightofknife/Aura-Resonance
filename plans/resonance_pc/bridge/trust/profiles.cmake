file(GLOB profile_files CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/profiles/*.json")
if(NOT profile_files)
  message(FATAL_ERROR "At least one supported game profile is required")
endif()
set(profile_entries "")
foreach(profile IN LISTS profile_files)
  set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${profile}")
  file(READ "${profile}" json_text)
  foreach(key IN ITEMS game_assembly_sha256 unity_player_sha256 metadata_sha256)
    string(JSON value GET "${json_text}" "${key}")
    string(LENGTH "${value}" length)
    if(NOT length EQUAL 64 OR NOT value MATCHES "^[0-9A-Fa-f]+$")
      message(FATAL_ERROR "Invalid ${key} in ${profile}")
    endif()
    string(TOUPPER "${value}" ${key})
  endforeach()
  string(APPEND profile_entries "{\"${game_assembly_sha256}\",\"${unity_player_sha256}\",\"${metadata_sha256}\",R\"profile(${json_text})profile\"},\n")
endforeach()
file(CONFIGURE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/trust/game_profiles.hpp" CONTENT
"#pragma once
namespace bridge::trust {
struct GameProfile { const char *assembly, *player, *metadata, *json; };
inline constexpr GameProfile approved_games[] = {
@profile_entries@};
}
" @ONLY)
