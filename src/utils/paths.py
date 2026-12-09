import json
import os
import shutil
import string
import sys
from typing import Any, Dict, List, Optional
from src.utils.atomic_io import atomic_write_text

DEFAULT_LOG_CONFIG_SECTIONS: Dict[str, List[str]] = {
    "Power": [
        "LogLevel=1",
        "FilePrinting=true",
        "ConsolePrinting=false",
        "ScreenPrinting=false",
        "Verbose=true",
    ],
    "Decks": [
        "LogLevel=1",
        "FilePrinting=true",
        "ConsolePrinting=false",
        "ScreenPrinting=false",
        "Verbose=false",
    ],
    "LoadingScreen": [
        "LogLevel=1",
        "FilePrinting=true",
        "ConsolePrinting=false",
        "ScreenPrinting=false",
        "Verbose=true",
    ],
    "Zone": [
        "LogLevel=1",
        "FilePrinting=true",
        "ConsolePrinting=false",
        "ScreenPrinting=false",
        "Verbose=true",
    ],
    "Arena": [
        "LogLevel=1",
        "FilePrinting=true",
        "ConsolePrinting=false",
        "ScreenPrinting=false",
        "Verbose=true",
    ],
}


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_resource_dir() -> str:
    """Returns read-only application bundle directory (PyInstaller _MEIPASS or repo root)."""
    if is_frozen():
        return os.path.abspath(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)))
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def get_user_data_dir() -> str:
    """Returns writable directory for config.json, card caches, stats, and logs."""
    if is_frozen():
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        if os.path.exists(os.path.join(exe_dir, "portable.txt")):
            return exe_dir
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        path = os.path.join(base, "Topstone")
        os.makedirs(path, exist_ok=True)
        return path
    return get_resource_dir()


def get_config_path() -> str:
    return os.path.join(get_user_data_dir(), "config.json")


def get_data_dir() -> str:
    d = os.path.join(get_user_data_dir(), "data")
    os.makedirs(d, exist_ok=True)
    return d


def get_asset_path(*parts: str) -> str:
    return os.path.join(get_resource_dir(), "assets", *parts)


def get_locales_dir() -> str:
    return os.path.join(get_resource_dir(), "locales")


def get_web_dir() -> str:
    return os.path.join(get_resource_dir(), "web")


def get_bundled_data_path(*parts: str) -> str:
    return os.path.join(get_resource_dir(), "data", *parts)


def get_writable_data_path(*parts: str, seed_from_bundle: bool = True) -> str:
    """Returns a writable path inside user data/data/, seeding from bundle if missing."""
    target = os.path.join(get_data_dir(), *parts)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    if seed_from_bundle and not os.path.exists(target):
        bundled = get_bundled_data_path(*parts)
        if os.path.exists(bundled) and os.path.abspath(bundled) != os.path.abspath(target):
            try:
                shutil.copyfile(bundled, target)
            except Exception:
                pass
    return target


def get_read_or_writable_data_path(*parts: str) -> str:
    """Prefers writable user data path if present, falling back to read-only bundled asset."""
    target = os.path.join(get_data_dir(), *parts)
    if os.path.exists(target):
        return target
    bundled = get_bundled_data_path(*parts)
    if os.path.exists(bundled):
        return bundled
    return target


def _is_valid_hs_dir(path: Optional[str]) -> bool:
    if not path or not os.path.isdir(path):
        return False
    return (
        os.path.exists(os.path.join(path, "Hearthstone.exe"))
        or os.path.isdir(os.path.join(path, "Logs"))
        or os.path.isdir(os.path.join(path, "Hearthstone_Data"))
    )


def _detect_hs_from_running_process() -> Optional[str]:
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        k32 = ctypes.windll.kernel32
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == wintypes.HANDLE(-1).value:
            return None
        try:
            pe = PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(pe))
            while ok:
                if pe.szExeFile.lower() == "hearthstone.exe":
                    h_proc = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pe.th32ProcessID)
                    if h_proc:
                        try:
                            buf = ctypes.create_unicode_buffer(512)
                            size = wintypes.DWORD(512)
                            if k32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(size)):
                                return os.path.dirname(buf.value)
                        finally:
                            k32.CloseHandle(h_proc)
                ok = k32.Process32NextW(snap, ctypes.byref(pe))
        finally:
            k32.CloseHandle(snap)
    except Exception:
        pass
    return None


def _detect_hs_from_registry() -> Optional[str]:
    if os.name != "nt":
        return None
    try:
        import winreg

        reg_paths = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\Hearthstone"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Hearthstone"),
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Hearthstone"),
        ]
        for hive, subkey in reg_paths:
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, "InstallLocation")
                    if _is_valid_hs_dir(val):
                        return val
            except OSError:
                continue
    except Exception:
        pass
    return None


def detect_hearthstone_game_path() -> str:
    """Finds the user's Hearthstone installation folder automatically on Windows."""
    # 1. Running process
    proc_dir = _detect_hs_from_running_process()
    if _is_valid_hs_dir(proc_dir):
        return proc_dir.replace("\\", "/")

    # 2. Windows Registry
    reg_dir = _detect_hs_from_registry()
    if _is_valid_hs_dir(reg_dir):
        return reg_dir.replace("\\", "/")

    # 3. Battle.net DefaultInstallPath
    bnet_cfg = os.path.expandvars(r"%APPDATA%\Battle.net\Battle.net.config")
    if os.path.exists(bnet_cfg):
        try:
            with open(bnet_cfg, "r", encoding="utf-8") as f:
                data = json.load(f)
            default_inst = data.get("Client", {}).get("Install", {}).get("DefaultInstallPath")
            if default_inst:
                cand = os.path.join(default_inst, "Hearthstone")
                if _is_valid_hs_dir(cand):
                    return cand.replace("\\", "/")
        except Exception:
            pass

    # 4. Common install paths across fixed drives
    rel_candidates = [
        os.path.join("Program Files (x86)", "Hearthstone"),
        os.path.join("Program Files", "Hearthstone"),
        "Hearthstone",
        os.path.join("Games", "Hearthstone"),
        os.path.join("Battle.net", "Hearthstone"),
    ]
    for drive in ("C", "D", "E", "F", *string.ascii_uppercase):
        root = f"{drive}:\\"
        if not os.path.exists(root):
            continue
        for rel in rel_candidates:
            cand = os.path.join(root, rel)
            if _is_valid_hs_dir(cand):
                return cand.replace("\\", "/")

    return "C:/Program Files (x86)/Hearthstone"


def detect_hearthstone_logs_path(game_path: Optional[str] = None) -> str:
    gp = game_path or detect_hearthstone_game_path()
    return os.path.join(gp, "Logs").replace("\\", "/")


def ensure_hearthstone_log_config() -> bool:
    """
    Ensures %LOCALAPPDATA%/Blizzard/Hearthstone/log.config enables Power, Decks,
    LoadingScreen, Zone, and Arena logs without overwriting unrelated user settings.
    Existing sections are repaired too: a section that is present but disabled
    (e.g. FilePrinting=false or Verbose=false) used to be left alone, so the tracker
    silently received no data. Returns True if log.config was created or updated.
    """
    local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    hs_local_dir = os.path.join(local_app, "Blizzard", "Hearthstone")
    log_cfg_path = os.path.join(hs_local_dir, "log.config")
    enforced_keys = ("LogLevel", "FilePrinting", "Verbose")

    existing_text = ""
    if os.path.exists(log_cfg_path):
        try:
            with open(log_cfg_path, "r", encoding="utf-8", errors="ignore") as f:
                existing_text = f.read()
        except Exception:
            existing_text = ""

    required: Dict[str, Dict[str, str]] = {}
    for sec, lines in DEFAULT_LOG_CONFIG_SECTIONS.items():
        kv = {}
        for ln in lines:
            if "=" in ln:
                k, v = ln.split("=", 1)
                if k.strip() in enforced_keys:
                    kv[k.strip()] = v.strip()
        required[sec] = kv

    out_lines: List[str] = []
    seen_sections = set()
    seen_keys: Dict[str, set] = {}
    current = None
    changed = False

    def _flush_missing_keys(sec_name):
        nonlocal changed
        if sec_name in required:
            for k, v in required[sec_name].items():
                if k.lower() not in seen_keys.get(sec_name, set()):
                    out_lines.append(f"{k}={v}")
                    changed = True

    for raw in existing_text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if current is not None:
                # drop trailing blank lines of the previous section before appending keys
                trailing = []
                while out_lines and not out_lines[-1].strip():
                    trailing.append(out_lines.pop())
                _flush_missing_keys(current)
                out_lines.extend(trailing)
            current = stripped[1:-1].strip()
            seen_sections.add(current)
            seen_keys.setdefault(current, set())
            out_lines.append(raw)
            continue
        if current in required and "=" in stripped and not stripped.startswith((";", "#")):
            k, v = stripped.split("=", 1)
            key = k.strip()
            seen_keys[current].add(key.lower())
            want = next((wv for wk, wv in required[current].items() if wk.lower() == key.lower()), None)
            if want is not None and v.strip().lower() != want.lower():
                out_lines.append(f"{key}={want}")
                changed = True
                continue
        out_lines.append(raw)
    if current is not None:
        _flush_missing_keys(current)

    missing = [sec for sec in DEFAULT_LOG_CONFIG_SECTIONS if sec not in seen_sections]
    if missing:
        changed = True
        while out_lines and not out_lines[-1].strip():
            out_lines.pop()
        for sec in missing:
            if out_lines:
                out_lines.append("")
            out_lines.append(f"[{sec}]")
            out_lines.extend(DEFAULT_LOG_CONFIG_SECTIONS[sec])

    if not changed and existing_text:
        return False

    os.makedirs(hs_local_dir, exist_ok=True)
    try:
        atomic_write_text(log_cfg_path, "\n".join(out_lines) + "\n")
        return True
    except Exception:
        return False


def ensure_user_config() -> Dict[str, Any]:
    """Creates or repairs config.json in user data dir with auto-detected Hearthstone paths."""
    cfg_path = get_config_path()
    example_path = os.path.join(get_resource_dir(), "config.example.json")

    cfg: Dict[str, Any] = {}
    created = False
    if os.path.exists(cfg_path):
        # read_config never treats a transient read failure as "empty"; a truly corrupt file is
        # quarantined and config.json.bak restored, so the user's settings are not wiped here.
        from src.utils.config_store import read_config
        cfg = read_config(cfg_path)
    elif os.path.exists(example_path):
        try:
            with open(example_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            created = True
        except Exception:
            cfg = {}
    else:
        created = True

    changed = created
    cur_game = cfg.get("game_path", "")
    cur_logs = cfg.get("logs_path", "")

    if not _is_valid_hs_dir(cur_game):
        detected_game = detect_hearthstone_game_path()
        if detected_game != cur_game:
            cfg["game_path"] = detected_game
            changed = True
        cur_game = cfg["game_path"]

    if not cur_logs or (not os.path.isdir(cur_logs) and _is_valid_hs_dir(cur_game)):
        cfg["logs_path"] = detect_hearthstone_logs_path(cur_game)
        changed = True

    if "locale" not in cfg:
        cfg["locale"] = "enUS"
        changed = True
    if "card_cache_path" not in cfg:
        cfg["card_cache_path"] = "data/cards_all.json"
        changed = True

    ensure_hearthstone_log_config()

    if changed:
        try:
            from src.utils.config_store import write_config
            write_config(cfg, cfg_path)
        except Exception:
            pass

    return cfg
