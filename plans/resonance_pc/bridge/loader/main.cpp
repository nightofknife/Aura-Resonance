#include <windows.h>
#include "file.hpp"
#include "trusted_bootstrap_hash.hpp"
#include "trusted_host_hash.hpp"

#include <filesystem>
#include <iostream>
#include <string>
#include <tlhelp32.h>

namespace {
struct Handle {
  HANDLE value{};
  ~Handle() {
    if (value && value != INVALID_HANDLE_VALUE)
      CloseHandle(value);
  }
};
struct LoadMutex {
  Handle handle;
  bool acquired{};
  ~LoadMutex() {
    if (acquired)
      ReleaseMutex(handle.value);
  }
};
uintptr_t remote_module(DWORD pid, const wchar_t *name) {
  Handle snap{CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid)};
  MODULEENTRY32W e{sizeof(e)};
  if (Module32FirstW(snap.value, &e))
    do {
      if (_wcsicmp(e.szModule, name) == 0)
        return reinterpret_cast<uintptr_t>(e.modBaseAddr);
    } while (Module32NextW(snap.value, &e));
  return 0;
}
struct GameModules {
  std::filesystem::path assembly, player, bootstrap;
};
GameModules game_modules(DWORD pid) {
  GameModules modules;
  Handle snapshot{CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid)};
  MODULEENTRY32W entry{sizeof(entry)};
  if (!Module32FirstW(snapshot.value, &entry)) throw std::runtime_error("Cannot verify target game modules");
  do {
    if (!_wcsicmp(entry.szModule, L"GameAssembly.dll")) modules.assembly = entry.szExePath;
    else if (!_wcsicmp(entry.szModule, L"UnityPlayer.dll")) modules.player = entry.szExePath;
    else if (!_wcsicmp(entry.szModule, L"resonance_bridge_bootstrap.dll")) modules.bootstrap = entry.szExePath;
  } while (Module32NextW(snapshot.value, &entry));
  if (modules.assembly.empty() || modules.player.empty()) throw std::runtime_error("Target is not Resonance");
  return modules;
}
std::filesystem::path process_image(HANDLE process) {
  std::wstring path(32768, L'\0');
  DWORD length = static_cast<DWORD>(path.size());
  if (!QueryFullProcessImageNameW(process, 0, path.data(), &length))
    throw std::runtime_error("Cannot verify the target game image");
  path.resize(length);
  return path;
}
constexpr wchar_t bootstrap_name[] = L"resonance_bridge_bootstrap.dll";
constexpr wchar_t host_name[] = L"resonance_bridge_host.dll";
} // namespace
int wmain(int argc, wchar_t **argv) {
  try {
    if (argc == 3 && std::wstring(argv[1]) == L"--verify-bundle") {
      const auto root = std::filesystem::absolute(argv[2]);
      bridge::trust::ApprovedLibrary bootstrap(root / bootstrap_name, bootstrap_name, bridge::trust::trusted_bootstrap_hash);
      bridge::trust::ApprovedLibrary host(root / host_name, host_name, bridge::trust::trusted_host_hash);
      std::cout << "verified_project_bridge\n";
      return 0;
    }
    DWORD pid{};
    std::filesystem::path dll;
    for (int i = 1; i < argc; i++) {
      std::wstring a = argv[i];
      if (a == L"--pid" && i + 1 < argc)
        pid = std::stoul(argv[++i]);
      else if (a == L"--dll" && i + 1 < argc)
        dll = argv[++i];
      else
        throw std::runtime_error("Usage: resonance_bridge_loader --pid PID --dll ABSOLUTE_DLL");
    }
    if (!pid || dll.empty())
      throw std::runtime_error("PID and the staged project bootstrap are required");
    bridge::trust::ApprovedLibrary approved(dll, bootstrap_name, bridge::trust::trusted_bootstrap_hash);
    dll = approved.path();
    auto mutex_name = L"Local\\AuraResonanceBridgeLoad-" + std::to_wstring(pid);
    LoadMutex load_lock{{CreateMutexW(nullptr, FALSE, mutex_name.c_str())}};
    if (!load_lock.handle.value)
      throw std::runtime_error("Cannot create the per-game bridge load mutex");
    auto lock_status = WaitForSingleObject(load_lock.handle.value, 10000);
    load_lock.acquired = lock_status == WAIT_OBJECT_0 || lock_status == WAIT_ABANDONED;
    if (!load_lock.acquired)
      throw std::runtime_error("Another bridge loader did not finish");
    bridge::trust::FileHandle identity(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid));
    const auto modules = game_modules(pid);
    bridge::trust::game_profile(process_image(identity.get()), modules.assembly, modules.player);
    if (!modules.bootstrap.empty()) {
      bridge::trust::ApprovedLibrary present(modules.bootstrap, bootstrap_name, bridge::trust::trusted_bootstrap_hash);
      std::cout << "already_loaded\n";
      return 0;
    }
    if (_wcsicmp(dll.filename().c_str(), L"resonance_bridge_bootstrap.dll") == 0 &&
        remote_module(pid, L"resonance_bridge_host.dll"))
      throw std::runtime_error("Restart the game once to migrate from the legacy bridge");
    Handle process{OpenProcess(PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION |
                                   PROCESS_VM_OPERATION | PROCESS_VM_WRITE | PROCESS_VM_READ,
                               FALSE, pid)};
    if (!process.value)
      throw std::runtime_error("OpenProcess failed");
    BOOL wow{};
    if (!IsWow64Process(process.value, &wow) || wow)
      throw std::runtime_error("Target must be x64");
    auto path = dll.wstring();
    size_t bytes = (path.size() + 1) * sizeof(wchar_t);
    void *remote =
        VirtualAllocEx(process.value, nullptr, bytes, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
    if (!remote)
      throw std::runtime_error("VirtualAllocEx failed");
    if (!WriteProcessMemory(process.value, remote, path.c_str(), bytes, nullptr)) {
      VirtualFreeEx(process.value, remote, 0, MEM_RELEASE);
      throw std::runtime_error("WriteProcessMemory failed");
    }
    auto load = GetProcAddress(GetModuleHandleW(L"kernel32.dll"), "LoadLibraryW");
    MEMORY_BASIC_INFORMATION info{};
    VirtualQuery(reinterpret_cast<void *>(load), &info, sizeof(info));
    wchar_t owner[32768];
    GetModuleFileNameW(static_cast<HMODULE>(info.AllocationBase), owner, 32768);
    auto base = remote_module(pid, std::filesystem::path(owner).filename().c_str());
    if (!base) {
      VirtualFreeEx(process.value, remote, 0, MEM_RELEASE);
      throw std::runtime_error("Remote LoadLibrary owner module missing");
    }
    auto entry =
        reinterpret_cast<LPTHREAD_START_ROUTINE>(base + reinterpret_cast<uintptr_t>(load) -
                                                 reinterpret_cast<uintptr_t>(info.AllocationBase));
    Handle thread{CreateRemoteThread(process.value, nullptr, 0, entry, remote, 0, nullptr)};
    if (!thread.value) {
      VirtualFreeEx(process.value, remote, 0, MEM_RELEASE);
      throw std::runtime_error("CreateRemoteThread failed");
    }
    auto wait = WaitForSingleObject(thread.value, 15000);
    if (wait != WAIT_OBJECT_0)
      throw std::runtime_error("Loader completion unknown; buffer retained until process exit");
    VirtualFreeEx(process.value, remote, 0, MEM_RELEASE);
    if (!remote_module(pid, dll.filename().c_str()))
      throw std::runtime_error("LoadLibrary did not load bridge (check DLL dependencies)");
    std::cout << "loaded\n";
    return 0;
  } catch (const std::exception &e) {
    std::cerr << e.what() << " (Win32 " << GetLastError() << ")\n";
    return 1;
  }
}
