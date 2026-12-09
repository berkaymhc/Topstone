"""
Single access point for config.json.

Before: the overlay, telemetry, i18n, AI brain, feedback and paths modules each opened
config.json themselves, several times per second, from different threads, and wrote it back
without any lock. A read that raced a write got a JSON error and fell back to defaults (overlay
flicker), and ensure_user_config() could even overwrite the user's settings with an empty file.
This module caches the parsed file by mtime, serializes writes, and never replaces the user's
settings because of a transient read failure.
"""
import copy
import json
import os
import threading
import time
from typing import Any, Callable, Dict, Optional

from src.utils.atomic_io import atomic_write_json, load_json_safe

_lock = threading.RLock()
_cache: Dict[str, Any] = {"path": None, "sig": None, "data": None}


def _config_path() -> str:
    from src.utils.paths import get_config_path
    return get_config_path()


def _stat_sig(path: str):
    st = os.stat(path)
    return (st.st_mtime_ns, st.st_size)


def config_exists(path: Optional[str] = None) -> bool:
    return os.path.exists(path or _config_path())


def read_config(path: Optional[str] = None) -> Dict[str, Any]:
    """Returns a private copy of config.json ({} if it does not exist yet)."""
    p = path or _config_path()
    with _lock:
        cached = _cache["data"] if _cache["path"] == p else None
        sig = None
        for attempt in range(3):
            try:
                sig = _stat_sig(p)
                break
            except FileNotFoundError:
                if attempt < 2:
                    time.sleep(0.03)  # some filesystems expose a short gap during replace
        if sig is None:
            return copy.deepcopy(cached) if cached is not None else {}
        if cached is not None and _cache["sig"] == sig:
            return copy.deepcopy(cached)

        data = None
        for attempt in range(2):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    data = loaded
                    break
            except Exception:
                pass
            time.sleep(0.03)
        if data is None:
            if cached is not None:
                return copy.deepcopy(cached)
            # Genuinely corrupt: quarantine it and use config.json.bak if available.
            data = load_json_safe(p, dict, expected_type=dict)
        try:
            sig = _stat_sig(p)
        except OSError:
            sig = None
        _cache.update(path=p, sig=sig, data=data)
        return copy.deepcopy(data)


def write_config(cfg: Dict[str, Any], path: Optional[str] = None) -> None:
    p = path or _config_path()
    with _lock:
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        atomic_write_json(p, cfg, keep_backup=True, indent=2, ensure_ascii=False)
        try:
            sig = _stat_sig(p)
        except OSError:
            sig = None
        _cache.update(path=p, sig=sig, data=copy.deepcopy(cfg))


def update_config(mutator: Callable[[Dict[str, Any]], Any], path: Optional[str] = None) -> Dict[str, Any]:
    """Atomic read-modify-write: concurrent updates from other threads are never lost."""
    with _lock:
        cfg = read_config(path)
        mutator(cfg)
        write_config(cfg, path)
        return cfg
