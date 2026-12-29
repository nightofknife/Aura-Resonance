cmake_minimum_required(VERSION 3.24)
project(resonance_input_bridge VERSION 0.1.0 LANGUAGES C CXX)
if(NOT WIN32 OR NOT CMAKE_SIZEOF_VOID_P EQUAL 8)
  message(FATAL_ERROR "The bridge requires Windows x64")
endif()
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
# The host loads into the game process, outside Aura's packaged DLL search path.
if(MSVC)
  set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
endif()
include(FetchContent)
FetchContent_Declare(minhook GIT_REPOSITORY https://github.com/TsudaKageyu/minhook.git GIT_TAG v1.3.4 GIT_SHALLOW TRUE)
FetchContent_Declare(json GIT_REPOSITORY https://github.com/nlohmann/json.git GIT_TAG v3.11.3 GIT_SHALLOW TRUE)
FetchContent_MakeAvailable(minhook json)
include(trust/profiles.cmake)
add_library(resonance_bridge_bootstrap SHARED
  host/host.cpp host/lifecycle.cpp host/unity_hooks.cpp host/il2cpp.cpp)
add_library(resonance_bridge_host SHARED
  host/payload.cpp host/runtime.cpp host/il2cpp.cpp host/frame_stream.cpp
  host/deep_dive_board.cpp host/combat_action.cpp host/prison_scripts.cpp)
foreach(target IN ITEMS resonance_bridge_bootstrap resonance_bridge_host)
  set_target_properties(${target} PROPERTIES PREFIX "")
  target_link_libraries(${target} PRIVATE nlohmann_json::nlohmann_json)
  target_compile_definitions(${target} PRIVATE WIN32_LEAN_AND_MEAN NOMINMAX UNICODE _UNICODE)
endforeach()
target_link_libraries(resonance_bridge_bootstrap PRIVATE minhook bcrypt advapi32)
target_include_directories(resonance_bridge_bootstrap PRIVATE "${minhook_SOURCE_DIR}/src/hde")
add_executable(resonance_bridge_loader loader/main.cpp)
target_link_libraries(resonance_bridge_loader PRIVATE advapi32)
target_compile_definitions(resonance_bridge_loader PRIVATE WIN32_LEAN_AND_MEAN NOMINMAX UNICODE _UNICODE)
foreach(target IN ITEMS resonance_bridge_loader resonance_bridge_bootstrap)
  target_sources(${target} PRIVATE trust/file.cpp)
  target_include_directories(${target} PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/trust" "${CMAKE_CURRENT_BINARY_DIR}/trust"
                                        "${CMAKE_CURRENT_BINARY_DIR}/trust/$<CONFIG>")
  target_link_libraries(${target} PRIVATE bcrypt pathcch)
  if(MINGW)
    # The file identity check uses FileIdInfo, declared for Windows 8 and later.
    target_compile_definitions(${target} PRIVATE _WIN32_WINNT=0x0602)
  endif()
endforeach()

# Each consumer embeds the digest of the exact dependency it ships with, including on incremental builds.
function(pin_bridge_component consumer component symbol)
  set(header "${CMAKE_CURRENT_BINARY_DIR}/trust/$<CONFIG>/${symbol}.hpp")
  add_custom_command(OUTPUT "${header}"
    COMMAND "${CMAKE_COMMAND}" "-DINPUT=$<TARGET_FILE:${component}>" "-DOUTPUT=${header}" "-DSYMBOL=${symbol}"
            -P "${CMAKE_CURRENT_SOURCE_DIR}/trust/pin.cmake"
    DEPENDS ${component} "${CMAKE_CURRENT_SOURCE_DIR}/trust/pin.cmake" VERBATIM)
  target_sources(${consumer} PRIVATE "${header}")
endfunction()
pin_bridge_component(resonance_bridge_loader resonance_bridge_bootstrap trusted_bootstrap_hash)
pin_bridge_component(resonance_bridge_loader resonance_bridge_host trusted_host_hash)
add_dependencies(resonance_bridge_loader resonance_bridge_bootstrap)
if(MINGW)
  foreach(target IN ITEMS resonance_bridge_bootstrap resonance_bridge_host resonance_bridge_loader)
    # Strip release binaries at link time, before generating the loader's DLL hashes.
    target_link_options(${target} PRIVATE -static-libgcc -static-libstdc++ $<$<CONFIG:Release>:-s>)
  endforeach()
  target_link_options(resonance_bridge_loader PRIVATE -municode)
endif()
add_custom_command(TARGET resonance_bridge_bootstrap POST_BUILD COMMAND ${CMAKE_COMMAND} -E copy_directory "${CMAKE_CURRENT_SOURCE_DIR}/profiles" "$<TARGET_FILE_DIR:resonance_bridge_bootstrap>/profiles")
install(TARGETS resonance_bridge_bootstrap resonance_bridge_host resonance_bridge_loader RUNTIME DESTINATION . COMPONENT Runtime LIBRARY DESTINATION . COMPONENT Runtime)
install(DIRECTORY profiles DESTINATION . COMPONENT Runtime)
