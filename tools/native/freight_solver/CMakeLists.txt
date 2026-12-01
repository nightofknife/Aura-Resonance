cmake_minimum_required(VERSION 3.20)
project(aura_freight_solver LANGUAGES CXX)

add_library(aura_freight_solver SHARED search.cpp)
target_compile_features(aura_freight_solver PRIVATE cxx_std_17)
set_property(TARGET aura_freight_solver PROPERTY MSVC_RUNTIME_LIBRARY "MultiThreaded")
install(TARGETS aura_freight_solver RUNTIME DESTINATION "." LIBRARY DESTINATION ".")
