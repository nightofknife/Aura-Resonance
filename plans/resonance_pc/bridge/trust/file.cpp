#include "file.hpp"
#include "game_profiles.hpp"
#include <bcrypt.h>
#include <pathcch.h>
#include <array>
#include <cstring>
#include <stdexcept>
#include <utility>

namespace fs = std::filesystem;
namespace bridge::trust {
FileHandle::FileHandle(HANDLE handle) : handle_(handle) {
  if (!handle || handle == INVALID_HANDLE_VALUE)
    throw std::runtime_error("Cannot open bridge verification handle: " + std::to_string(GetLastError()));
}
FileHandle::~FileHandle() { if (handle_) CloseHandle(handle_); }
FileHandle::FileHandle(FileHandle &&other) noexcept : handle_(std::exchange(other.handle_, nullptr)) {}

namespace {
FileHandle read_file(const fs::path &path, DWORD flags = FILE_FLAG_SEQUENTIAL_SCAN) {
  return FileHandle(CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, flags, nullptr));
}
FileHandle open_library(const fs::path &path, const wchar_t *expected_name) {
  if (!path.is_absolute() || _wcsicmp(path.filename().c_str(), expected_name))
    throw std::runtime_error("Untrusted bridge DLL name or path");
  return read_file(path);
}
struct Sha256 {
  BCRYPT_ALG_HANDLE provider{};
  BCRYPT_HASH_HANDLE hash{};
  ~Sha256() {
    if (hash) BCryptDestroyHash(hash);
    if (provider) BCryptCloseAlgorithmProvider(provider, 0);
  }
};
std::string digest(HANDLE file) {
  Sha256 state;
  if (BCryptOpenAlgorithmProvider(&state.provider, BCRYPT_SHA256_ALGORITHM, nullptr, 0) < 0 ||
      BCryptCreateHash(state.provider, &state.hash, nullptr, 0, nullptr, 0, 0) < 0)
    throw std::runtime_error("Cannot initialize bridge SHA-256 verification");
  std::array<UCHAR, 65536> data;
  for (;;) {
    DWORD size{};
    if (!ReadFile(file, data.data(), static_cast<DWORD>(data.size()), &size, nullptr))
      throw std::runtime_error("Cannot read the complete file for bridge verification");
    if (!size) break;
    if (BCryptHashData(state.hash, data.data(), size, 0) < 0)
      throw std::runtime_error("Cannot hash bridge verification input");
  }
  std::array<UCHAR, 32> result{};
  if (BCryptFinishHash(state.hash, result.data(), static_cast<ULONG>(result.size()), 0) < 0)
    throw std::runtime_error("Cannot finalize bridge SHA-256 verification");
  constexpr char hex[] = "0123456789ABCDEF";
  std::string text;
  text.reserve(64);
  for (auto byte : result) { text.push_back(hex[byte >> 4]); text.push_back(hex[byte & 15]); }
  return text;
}
fs::path resolved_path(HANDLE file) {
  std::wstring name(32768, L'\0');
  DWORD length = GetFinalPathNameByHandleW(file, name.data(), static_cast<DWORD>(name.size()), FILE_NAME_NORMALIZED);
  if (!length || length >= name.size()) throw std::runtime_error("Cannot resolve the verified bridge file");
  name.resize(length);
  return name;
}
FILE_ID_INFO identity(HANDLE file) {
  FILE_ID_INFO info{};
  if (!GetFileInformationByHandleEx(file, FileIdInfo, &info, sizeof(info)))
    throw std::runtime_error("Cannot verify bridge file identity");
  return info;
}
} // namespace

std::string file_sha256(const fs::path &path) { return digest(read_file(path).get()); }

const char *game_profile(const fs::path &exe, const fs::path &assembly, const fs::path &player) {
  auto a = file_sha256(assembly), p = file_sha256(player);
  const auto metadata = exe.parent_path() / (exe.stem().wstring() + L"_Data") /
                        L"il2cpp_data" / L"Metadata" / L"global-metadata.dat";
  auto m = file_sha256(metadata);
  for (const auto &known : approved_games)
    if (a == known.assembly && p == known.player && m == known.metadata) return known.json;
  throw std::runtime_error("Target does not match a bundled Resonance game profile");
}

ApprovedLibrary::ApprovedLibrary(const fs::path &requested, const wchar_t *name, const char *expected)
    : file_(open_library(requested, name)), path_(resolved_path(file_.get())) {
  if (_wcsicmp(path_.filename().c_str(), name) || GetFileType(file_.get()) != FILE_TYPE_DISK)
    throw std::runtime_error("Untrusted bridge DLL name or path");
  auto dir = path_.parent_path();
  const wchar_t *after_root{};
  if (FAILED(PathCchSkipRoot(path_.c_str(), &after_root)))
    throw std::runtime_error("Cannot identify the bridge DLL volume");
  const auto root_length = static_cast<std::size_t>(after_root - path_.c_str());
  while (dir.native().size() > root_length) {
    parents_.emplace_back(CreateFileW(dir.c_str(), FILE_READ_ATTRIBUTES, FILE_SHARE_READ | FILE_SHARE_WRITE,
        nullptr, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, nullptr));
    FILE_ATTRIBUTE_TAG_INFO info{};
    if (!GetFileInformationByHandleEx(parents_.back().get(), FileAttributeTagInfo, &info, sizeof(info)) ||
        !(info.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) || (info.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT))
      throw std::runtime_error("Cannot pin the bridge DLL directory");
    dir = dir.parent_path();
  }
  auto final = read_file(path_, FILE_FLAG_OPEN_REPARSE_POINT);
  auto first_id = identity(file_.get()), final_id = identity(final.get());
  if (first_id.VolumeSerialNumber != final_id.VolumeSerialNumber ||
      std::memcmp(&first_id.FileId, &final_id.FileId, sizeof(first_id.FileId)) != 0 ||
      digest(file_.get()) != expected)
    throw std::runtime_error("Untrusted bridge DLL content");
}
} // namespace bridge::trust
