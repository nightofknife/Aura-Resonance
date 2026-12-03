#pragma once

#include <windows.h>
#include <filesystem>
#include <string>
#include <vector>

namespace bridge::trust {
class FileHandle {
public:
  explicit FileHandle(HANDLE handle);
  ~FileHandle();
  FileHandle(FileHandle &&other) noexcept;
  FileHandle(const FileHandle &) = delete;
  FileHandle &operator=(const FileHandle &) = delete;
  HANDLE get() const { return handle_; }
private:
  HANDLE handle_;
};

std::string file_sha256(const std::filesystem::path &path);
const char *game_profile(const std::filesystem::path &executable, const std::filesystem::path &game_assembly,
                         const std::filesystem::path &unity_player);

// Keep both the authenticated file and its resolved directory chain stable through the load.
class ApprovedLibrary {
public:
  ApprovedLibrary(const std::filesystem::path &requested, const wchar_t *name, const char *expected);
  const std::filesystem::path &path() const { return path_; }
private:
  FileHandle file_;
  std::filesystem::path path_;
  std::vector<FileHandle> parents_;
};
}
