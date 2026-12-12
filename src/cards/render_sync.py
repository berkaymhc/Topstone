"""Keeps cached card renders in step with the card data.

Card renders (the full card picture with cost/attack/health/text) are cached forever on disk.
After a balance patch the card JSON changes (it can arrive with a new app build or from the
background HearthstoneJSON refresh), so any render whose card changed must be thrown away.

We keep a small signature snapshot per locale. On every sync, cards whose signature changed get
their renders deleted in every locale folder. HearthstoneJSON sometimes publishes new renders a
little after the new data, so for RECHECK_DAYS we ask the server (HEAD Last-Modified) whether the
render of a changed card was republished after we downloaded it.
"""
import json
import os
import threading
import time
import zlib
from typing import Any, Dict, Iterable, List, Optional

from src.utils.atomic_io import atomic_write_json, load_json_safe
from src.utils.paths import get_data_dir

RECHECK_DAYS = 7
_SYNC_LOCK = threading.Lock()
# Bumped when the server check gets fixed, so it runs once more (v2: variant copies like CORE_X).
_VERIFIED_KEY = "verified_v2"


def default_render_dir() -> str:
    return os.path.join(get_data_dir(), "cache_images", "renders")


def card_signature(card: Dict[str, Any]) -> int:
    key = [card.get(k) for k in ("cost", "attack", "health", "durability", "armor", "text", "name")]
    return zlib.crc32(json.dumps(key, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def _render_dirs(render_dir: str) -> List[str]:
    dirs = [render_dir]
    try:
        for entry in os.scandir(render_dir):
            if entry.is_dir():
                dirs.append(entry.path)
    except OSError:
        pass
    return dirs


def _variants(cid: str) -> List[str]:
    """The image cache copies renders between CORE_/VAN_/WON_ ids and the base id
    (CardImageManager._get_candidate_ids): a stale picture survives in those copies."""
    base = cid
    for pfx in ("CORE_", "VAN_", "WON_"):
        if base.startswith(pfx):
            base = base[len(pfx):]
            break
    return list(dict.fromkeys([cid, base, "CORE_" + base, "VAN_" + base, "WON_" + base]))


def _delete_renders(card_ids: Iterable[str], render_dir: str, older_than: Optional[float] = None) -> int:
    removed = 0
    dirs = _render_dirs(render_dir)
    for cid in {v for c in card_ids for v in _variants(c)}:
        for d in dirs:
            path = os.path.join(d, f"{cid}.png")
            try:
                if older_than is not None and os.path.getmtime(path) >= older_than:
                    continue
                os.remove(path)
                removed += 1
            except OSError:
                pass
    return removed


RENDER_HOST = "art.hearthstonejson.com"
RENDER_HEAD_URL = "https://" + RENDER_HOST + "/v1/render/latest/{locale}/512x/{cid}.png"
_tls = threading.local()


def _server_last_modified(url: str):
    """(Last-Modified, Content-Length) via a HEAD request over a per-thread keep-alive connection (thousands of checks on first run)."""
    import http.client
    from email.utils import parsedate_to_datetime
    path = url.split(RENDER_HOST, 1)[1]
    for attempt in range(2):
        conn = getattr(_tls, "conn", None)
        if conn is None:
            conn = _tls.conn = http.client.HTTPSConnection(RENDER_HOST, timeout=10)
        try:
            conn.request("HEAD", path, headers={"User-Agent": "TopstoneTracker"})
            resp = conn.getresponse()
            resp.read()
            lm = resp.getheader("Last-Modified")
            size = resp.getheader("Content-Length")
            if resp.status != 200:
                return None
            return (parsedate_to_datetime(lm).timestamp() if lm else None,
                    int(size) if size and size.isdigit() else None)
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            _tls.conn = None
            if attempt:
                raise
    return None


_HEAD = [_server_last_modified]  # swapped out in tests


def verify_with_server(render_dir: str, only: Optional[Iterable[str]] = None, head=None, workers: int = 8):
    """Deletes cached renders the server republished after we downloaded them (optionally only
    for the given card ids). Returns (removed, completed); completed is False when most requests failed."""
    import concurrent.futures
    head = head or _HEAD[0]
    only_set = set(only) if only is not None else None
    jobs = []
    for d in _render_dirs(render_dir):
        loc = os.path.basename(d) if d != render_dir else "enUS"
        try:
            for entry in os.scandir(d):
                if entry.is_file() and entry.name.endswith(".png") and (only_set is None or entry.name[:-4] in only_set):
                    st = entry.stat()
                    jobs.append((entry.path, st.st_mtime, st.st_size, RENDER_HEAD_URL.format(locale=loc, cid=entry.name[:-4])))
        except OSError:
            pass
    if not jobs:
        return 0, True
    # Newest downloads first: renders fetched around a patch are the likely stale ones.
    jobs.sort(key=lambda j: -j[1])
    counts = {"removed": 0, "failed": 0}
    lock = threading.Lock()

    def _check(job):
        path, mtime, size, url = job
        try:
            res = head(url)
        except Exception:
            with lock:
                counts["failed"] += 1
            return
        lm, srv_size = res if isinstance(res, tuple) else (res, None)
        # Stale: republished after our download, or a different picture than the server's
        # (a copy made later carries a new mtime but the old bytes).
        if (lm and lm > mtime) or (srv_size and srv_size != size):
            cid = os.path.basename(path)[:-4]
            n = _delete_renders([cid], os.path.dirname(path))
            _forget_pixmaps(_variants(cid))
            with lock:
                counts["removed"] += n

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(_check, jobs))
    return counts["removed"], counts["failed"] <= len(jobs) // 2


def _forget_pixmaps(card_ids: Iterable[str]) -> None:
    try:
        from src.cards.image_cache import CardImageManager
        cim = CardImageManager._instance
        if cim is None:
            return
        with cim.lock:
            for cid in card_ids:
                cim._render_pixmaps.pop(cid, None)
    except Exception:
        pass


def sync_render_cache(cards_by_id: Dict[str, Dict[str, Any]], locale: str, cards_file_mtime: float = 0.0,
                      render_dir: Optional[str] = None, state_dir: Optional[str] = None,
                      now: Optional[float] = None) -> Dict[str, Any]:
    """Deletes stale renders. Returns {"changed": [...], "removed": n, "first_run": bool}."""
    with _SYNC_LOCK:
        return _sync(cards_by_id, locale, cards_file_mtime, render_dir, state_dir, now)


def _sync(cards_by_id, locale, cards_file_mtime, render_dir, state_dir, now) -> Dict[str, Any]:
    if not cards_by_id:
        return {"changed": [], "removed": 0, "first_run": False}
    render_dir = render_dir or default_render_dir()
    now = time.time() if now is None else now
    state_path = os.path.join(state_dir or get_data_dir(), f"card_render_sigs_{locale}.json")
    state = load_json_safe(state_path, dict)
    old_sigs = state.get("sigs") if isinstance(state.get("sigs"), dict) else None
    recheck = state.get("recheck") if isinstance(state.get("recheck"), dict) else {}

    new_sigs = {cid: card_signature(c) for cid, c in cards_by_id.items() if cid}
    removed = 0
    changed: List[str] = []
    first_run = old_sigs is None
    if first_run or not state.get(_VERIFIED_KEY):
        # No snapshot yet: we can't tell what changed, so ask the server (one HEAD per cached render)
        # which renders were republished after we downloaded them. Retried next run if offline.
        removed_now, ok = verify_with_server(render_dir)
        removed += removed_now
        state[_VERIFIED_KEY] = ok
    if not first_run:
        changed = [cid for cid, sig in new_sigs.items() if cid in old_sigs and old_sigs[cid] != sig]
        if changed:
            removed += _delete_renders(changed, render_dir)
            until = now + RECHECK_DAYS * 86400
            for cid in changed:
                recheck[cid] = until

    # A render fetched right after a patch may still be the old picture (the server publishes new
    # renders a bit later): for a week, ask the server whether it changed since we downloaded it.
    recheck = {cid: until for cid, until in recheck.items() if isinstance(until, (int, float)) and until > now}
    pending = [cid for cid in recheck if cid not in changed]
    if pending:
        removed += verify_with_server(render_dir, only=pending)[0]

    _forget_pixmaps({v for c in set(changed) | set(pending) for v in _variants(c)})
    atomic_write_json(state_path, {"sigs": new_sigs, "recheck": recheck, _VERIFIED_KEY: bool(state.get(_VERIFIED_KEY))},
                      separators=(",", ":"))
    return {"changed": changed, "removed": removed, "first_run": first_run}
