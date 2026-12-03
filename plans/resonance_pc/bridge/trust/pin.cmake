cmake_minimum_required(VERSION 3.24)
file(SHA256 "${INPUT}" digest)
string(TOUPPER "${digest}" digest)
get_filename_component(directory "${OUTPUT}" DIRECTORY)
file(MAKE_DIRECTORY "${directory}")
file(CONFIGURE OUTPUT "${OUTPUT}" CONTENT
"#pragma once
namespace bridge::trust { inline constexpr char @SYMBOL@[] = \"@digest@\"; }
" @ONLY)
