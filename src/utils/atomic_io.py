"""
Crash-safe file helpers.

Writing user data with open(path, "w") truncates the file first; a crash, power loss or a
second writer during the write leaves a half-written file. The old loaders then treated the
corrupt file as "no data" and the next save permanently replaced the user's history with an
empty dataset. These helpers write to a temp file, fsync it and atomically swap it in, keep the
previous good copy as <file>.bak, and never let a corrupt file be silently overwritten.
"""
import json
import os
import shutil
import tempfile
import threading
import time
from typing import Any, Callable, Optional

_dir_locks: dict = {}
_dir_locks_guard = threading.Lock()


def _lock_for(path: str) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(path))
    with _dir_locks_guard:
        lk = _dir_locks.get(key)
        if lk is None:
            lk = _dir_locks[key] = threading.RLock()
        return lk


def file_lock(path: str) -> threading.RLock:
    """Per-file in-process lock (use for read-modify-write sequences)."""
    return _lock_for(path)


def _replace_with_retry(src: str, dst: str, attempts: int = 20) -> None:
    # On Windows, antivirus/indexers can briefly lock the destination file.
    last: Optional[BaseException] = None
    for i in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError as e:
            last = e
            time.sleep(0.05 * (i + 1) if i < 5 else 0.3)
    if last:
        raise last


def atomic_write_bytes(path: str, data: bytes, keep_backup: bool = False) -> None:
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    with _lock_for(path):
        fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            if keep_backup and os.path.exists(path) and os.path.getsize(path) > 0:
                # Copy (not move): the live file must never disappear, readers poll it.
                try:
                    shutil.copyfile(path, path + ".bak")
                except OSError:
                    pass
            _replace_with_retry(tmp, path)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise


def atomic_write_text(path: str, text: str, encoding: str = "utf-8", keep_backup: bool = False) -> None:
    atomic_write_bytes(path, text.encode(encoding), keep_backup=keep_backup)


def atomic_write_json(path: str, data: Any, keep_backup: bool = False, **dump_kwargs: Any) -> None:
    dump_kwargs.setdefault("ensure_ascii", False)
    # Serialize fully before touching the disk, so a serialization error never truncates anything.
    text = json.dumps(data, **dump_kwargs)
    atomic_write_text(path, text, keep_backup=keep_backup)


def _quarantine(path: str) -> Optional[str]:
    """Moves a corrupt file aside so it is never overwritten (user/devs can still recover it)."""
    try:
        dst = f"{path}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"
        os.replace(path, dst)
        print(f"[atomic_io] Corrupt file moved aside: {dst}")
        return dst
    except OSError:
        return None


def load_json_safe(
    path: str,
    default_factory: Callable[[], Any],
    expected_type: Optional[type] = dict,
) -> Any:
    """
    Loads JSON; if the file is corrupt, falls back to <file>.bak and quarantines the corrupt file
    instead of returning an empty default that would later overwrite the user's data.
    """
    with _lock_for(path):
        for candidate in (path, path + ".bak"):
            if not os.path.exists(candidate):
                continue
            try:
                with open(candidate, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if expected_type is None or isinstance(data, expected_type):
                    if candidate != path:
                        print(f"[atomic_io] Restored {os.path.basename(path)} from backup")
                    return data
                raise ValueError("unexpected JSON type")
            except Exception:
                if candidate == path:
                    _quarantine(path)
        return default_factory()
