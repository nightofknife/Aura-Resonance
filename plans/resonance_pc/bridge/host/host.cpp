#include "il2cpp.hpp"
#include "lifecycle.hpp"
#include "unity_hooks.hpp"
#include "file.hpp"
#include <filesystem>
#include <sddl.h>
#include <thread>

namespace fs = std::filesystem;
namespace bridge {
namespace {
HMODULE self_module{};
std::atomic<unsigned> clients{0};
std::wstring module_path(HMODULE m) {
  std::wstring p(32768, L'\0');
  auto n = GetModuleFileNameW(m, p.data(), DWORD(p.size()));
  if (!n || n >= p.size())
    throw Error("module_path_invalid", "Cannot resolve module path");
  p.resize(n);
  return p;
}
} // namespace

namespace {
std::string startup_error;

DWORD integrity_level(HANDLE process) {
  HANDLE raw_token{};
  if (!OpenProcessToken(process, TOKEN_QUERY, &raw_token))
    throw Error("bridge_client_unverified", "Cannot verify bridge client integrity");
  trust::FileHandle token(raw_token);
  DWORD size{};
  GetTokenInformation(token.get(), TokenIntegrityLevel, nullptr, 0, &size);
  std::vector<unsigned char> data(size);
  if (!size || !GetTokenInformation(token.get(), TokenIntegrityLevel, data.data(), size, &size))
    throw Error("bridge_client_unverified", "Cannot verify bridge client integrity");
  auto sid = reinterpret_cast<TOKEN_MANDATORY_LABEL *>(data.data())->Label.Sid;
  return *GetSidSubAuthority(sid, *GetSidSubAuthorityCount(sid) - 1);
}

void verify_host_loader(ULONG pid) {
  trust::FileHandle caller(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid));
  const DWORD client_level = integrity_level(caller.get());
  const DWORD game_level = integrity_level(GetCurrentProcess());
  const bool elevated_to_standard =
      client_level == SECURITY_MANDATORY_HIGH_RID && game_level == SECURITY_MANDATORY_MEDIUM_RID;
  if (client_level != game_level && !elevated_to_standard)
    throw Error("bridge_client_unverified",
                "Bridge integrity levels must match unless the client is High and the game is Medium");
}

Json profile() {
  return Json::parse(trust::game_profile(module_path(nullptr), module_path(GetModuleHandleW(L"GameAssembly.dll")),
                                        module_path(GetModuleHandleW(L"UnityPlayer.dll"))));
}
PSECURITY_DESCRIPTOR pipe_security() {
  HANDLE token{};
  if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token))
    throw Error("pipe_acl_failed", "Cannot open process token");
  DWORD size{};
  GetTokenInformation(token, TokenUser, nullptr, 0, &size);
  std::vector<unsigned char> data(size);
  if (!GetTokenInformation(token, TokenUser, data.data(), size, &size)) {
    CloseHandle(token);
    throw Error("pipe_acl_failed", "Cannot read process identity");
  }
  CloseHandle(token);
  LPWSTR sid{};
  if (!ConvertSidToStringSidW(reinterpret_cast<TOKEN_USER *>(data.data())->User.Sid, &sid))
    throw Error("pipe_acl_failed", "Cannot encode identity");
  std::wstring sddl = L"D:P(A;;GA;;;" + std::wstring(sid) + L")";
  LocalFree(sid);
  PSECURITY_DESCRIPTOR sd{};
  if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl.c_str(), SDDL_REVISION_1, &sd,
                                                            nullptr))
    throw Error("pipe_acl_failed", "Cannot build pipe ACL");
  return sd;
}
bool read_line(HANDLE h, std::string &text) {
  char c{};
  DWORD n{};
  while (text.size() < 65536) {
    if (!ReadFile(h, &c, 1, &n, nullptr) || n != 1)
      return false;
    if (c == '\n')
      return true;
    text.push_back(c);
  }
  return false;
}
void serve(HANDLE pipe) {
  FILETIME created{}, exit{}, kernel{}, user{};
  GetProcessTimes(GetCurrentProcess(), &created, &exit, &kernel, &user);
  auto stamp = (uint64_t(created.dwHighDateTime) << 32) | created.dwLowDateTime;
  try {
    std::string line;
    if (read_line(pipe, line)) {
      auto q = Json::parse(line);
      Json r;
      try {
        ULONG client{};
        if (!GetNamedPipeClientProcessId(pipe, &client))
          throw Error("session_invalid", "Cannot identify pipe client");
        q["_client_pid"] = client;
        if (q.contains("process_created") && q.at("process_created") != std::to_string(stamp))
          throw Error("process_changed", "Target process creation identity changed");
        const auto op = q.value("op", "");
        if (op == "status" && !startup_error.empty()) {
          r = {{"status", "completed"},
               {"result", {{"state", "failed"}, {"error", startup_error},
                           {"bootstrap_abi", bootstrap_abi}, {"host_abi", host_abi},
                            {"host_state", "unloaded"}}}};
        } else if (!startup_error.empty()) {
          throw Error("bridge_failed", startup_error);
        } else {
          if (op == "prepare_host")
            verify_host_loader(client);
          r = bridge_request(q);
        }
      } catch (const Error &e) {
        r = {{"status", "rejected"}, {"error", {{"code", e.code}, {"message", e.what()}}}};
      } catch (const std::exception &e) {
        r = {{"status", "rejected"}, {"error", {{"code", "protocol_invalid"}, {"message", e.what()}}}};
      }
      r["version"] = 1;
      r["sequence"] = q.value("sequence", uint64_t(0));
      r["session"] = q.value("session", "");
      r["pid"] = GetCurrentProcessId();
      r["process_created"] = std::to_string(stamp);
      std::string data = r.dump() + "\n";
      size_t offset = 0;
      while (offset < data.size()) {
        DWORD n{};
        if (!WriteFile(pipe, data.data() + offset, DWORD(data.size() - offset), &n, nullptr) || !n)
          break;
        offset += n;
      }
    }
  } catch (const std::exception &e) {
    auto data = Json({{"version", 1},
                      {"pid", GetCurrentProcessId()},
                      {"process_created", std::to_string(stamp)},
                      {"status", "rejected"},
                      {"error", {{"code", "protocol_invalid"}, {"message", e.what()}}}})
                    .dump() +
                "\n";
    DWORD n{};
    WriteFile(pipe, data.data(), DWORD(data.size()), &n, nullptr);
  }
  DisconnectNamedPipe(pipe);
  CloseHandle(pipe);
  clients--;
}
DWORD WINAPI worker(void *) {
  try {
    auto directory = fs::path(module_path(self_module)).parent_path();
    configure_host_cache(directory.parent_path().parent_path(), profile());
    start_unity_hooks();
    // The server and its I/O threads belong to the process-lifetime bootstrap.
    // The idle timer keeps working even when the game stops presenting frames.
    std::thread([] {
      for (;;) {
        Sleep(100);
        maintain_host();
      }
    }).detach();
  } catch (const std::exception &e) {
    startup_error = e.what();
  }
  PSECURITY_DESCRIPTOR sd{};
  try {
    sd = pipe_security();
  } catch (...) {
    return 1;
  }
  SECURITY_ATTRIBUTES sa{sizeof(sa), sd, FALSE};
  auto name =
      std::wstring(LR"(\\.\pipe\resonance-input-bridge-)") + std::to_wstring(GetCurrentProcessId());
  for (;;) {
    HANDLE pipe = CreateNamedPipeW(name.c_str(), PIPE_ACCESS_DUPLEX,
                                   PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT |
                                       PIPE_REJECT_REMOTE_CLIENTS,
                                   8, 65536, 65536, 30000, &sa);
    if (pipe == INVALID_HANDLE_VALUE)
      break;
    if (!ConnectNamedPipe(pipe, nullptr) && GetLastError() != ERROR_PIPE_CONNECTED) {
      CloseHandle(pipe);
      continue;
    }
    if (clients.load() >= 8) {
      DisconnectNamedPipe(pipe);
      CloseHandle(pipe);
      continue;
    }
    clients++;
    std::thread(serve, pipe).detach();
  }
  LocalFree(sd);
  return 0;
}
} // namespace
} // namespace bridge
BOOL WINAPI DllMain(HINSTANCE module, DWORD reason, LPVOID) {
  if (reason == DLL_PROCESS_ATTACH) {
    bridge::self_module = module;
    DisableThreadLibraryCalls(module);
    HANDLE thread = CreateThread(nullptr, 0, bridge::worker, nullptr, 0, nullptr);
    if (thread)
      CloseHandle(thread);
  } else if (reason == DLL_PROCESS_DETACH) {
    bridge::process_exiting = true;
  }
  return TRUE;
}
