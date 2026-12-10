"""Rate-limited error reporting for places that must not crash (watchers, listeners, parsers).

Lots of code used `except Exception: pass`, which made real bugs invisible. log_exception()
prints the traceback once, then at most once per minute for the same location, so logs stay
readable while problems are still visible in the console / topstone_doctor.log.
"""
import threading
import time
import traceback

_seen = {}
_lock = threading.Lock()


def log_exception(tag: str, exc: BaseException = None, interval: float = 60.0) -> None:
    try:
        key = tag + ":" + (type(exc).__name__ if exc else "")
        now = time.monotonic()
        with _lock:
            last, count = _seen.get(key, (0.0, 0))
            count += 1
            if now - last < interval and last:
                _seen[key] = (last, count)
                return
            _seen[key] = (now, 0)
        suffix = f" (+{count - 1} similar)" if count > 1 else ""
        print(f"[Error] {tag}{suffix}: {exc!r}")
        tb = ""
        if exc is not None:
            traceback.print_exception(type(exc), exc, exc.__traceback__, limit=6)
            tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__, limit=6))
        _write_file(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {tag}{suffix}: {exc!r}\n{tb}")
    except Exception:
        pass


_MAX_FILE_BYTES = 512 * 1024


def _write_file(text: str) -> None:
    """The windowed (frozen) build has no console, so errors are also kept in data/errors.log."""
    try:
        import os
        from src.utils.paths import get_writable_data_path
        path = get_writable_data_path("errors.log", seed_from_bundle=False)
        with _lock:
            if os.path.exists(path) and os.path.getsize(path) > _MAX_FILE_BYTES:
                os.replace(path, path + ".1")
            with open(path, "a", encoding="utf-8") as f:
                f.write(text)
    except Exception:
        pass
