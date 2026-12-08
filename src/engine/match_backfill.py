import datetime
import glob
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from src.utils.paths import get_writable_data_path

RE_SESSION_DIR = re.compile(r"Hearthstone_(\d{4})_(\d{2})_(\d{2})_(\d{2})_(\d{2})_(\d{2})")
RE_LINE_TIME = re.compile(r"^[DIWE]\s+(\d{2}):(\d{2}):(\d{2})")
RE_GAME_SEED = re.compile(r"\btag=GAME_SEED\s+value=(\d+)\b")
RE_CREATE_GAME = re.compile(r"GameState\.DebugPrintPower\(\)\s*-\s*CREATE_GAME\b")


def _parse_session_start(session_dir_name: str) -> Optional[datetime.datetime]:
    m = RE_SESSION_DIR.search(session_dir_name or "")
    if not m:
        return None
    try:
        return datetime.datetime(
            int(m.group(1)),
            int(m.group(2)),
            int(m.group(3)),
            int(m.group(4)),
            int(m.group(5)),
            int(m.group(6)),
        )
    except Exception:
        return None


def _resolve_line_timestamp(
    line: str,
    session_dt: Optional[datetime.datetime],
    fallback_ts: float,
) -> float:
    m = RE_LINE_TIME.match(line or "")
    if not m or not session_dt:
        return fallback_ts
    try:
        hh, mm, ss = int(m.group(1)), int(m.group(2)), int(m.group(3))
        dt = session_dt.replace(hour=hh, minute=mm, second=ss, microsecond=0)
        # Handle midnight rollover during a late-night Hearthstone session
        if (session_dt - dt).total_seconds() > 3600:
            dt = dt + datetime.timedelta(days=1)
        return dt.timestamp()
    except Exception:
        return fallback_ts


def _split_completed_games(power_log_path: str) -> List[Dict[str, Any]]:
    """
    Fast single-pass scanner that splits a Power.log into completed match chunks
    and extracts GAME_SEED + start/end line timestamps without invoking PowerParser.
    """
    chunks: List[Dict[str, Any]] = []
    cur_lines: Optional[List[str]] = None
    cur_seed: str = ""
    cur_complete: bool = False
    cur_first_ts_line: str = ""
    cur_last_ts_line: str = ""

    def _flush():
        nonlocal cur_lines, cur_seed, cur_complete, cur_first_ts_line, cur_last_ts_line
        if cur_lines and cur_complete:
            chunks.append({
                "lines": cur_lines,
                "game_seed": cur_seed,
                "first_ts_line": cur_first_ts_line,
                "last_ts_line": cur_last_ts_line,
            })
        cur_lines = None
        cur_seed = ""
        cur_complete = False
        cur_first_ts_line = ""
        cur_last_ts_line = ""

    try:
        with open(power_log_path, "r", encoding="utf-8", errors="ignore") as f:
            for raw in f:
                line = raw.rstrip("\r\n")
                if "CREATE_GAME" in line and RE_CREATE_GAME.search(line):
                    _flush()
                    cur_lines = [line]
                    cur_first_ts_line = line
                    cur_last_ts_line = line
                    continue
                if cur_lines is None:
                    continue
                cur_lines.append(line)
                if not cur_complete and len(line) >= 10 and line[1:2] == " " and line[4:5] == ":":
                    cur_last_ts_line = line
                if not cur_seed and "GAME_SEED" in line:
                    m_s = RE_GAME_SEED.search(line)
                    if m_s:
                        cur_seed = m_s.group(1)
                if not cur_complete and (
                    "tag=STATE value=COMPLETE" in line
                    or "value=FINAL_GAMEOVER" in line
                ):
                    cur_complete = True
                    if len(line) >= 10 and line[1:2] == " " and line[4:5] == ":":
                        cur_last_ts_line = line
        _flush()
    except Exception as e:
        print(f"[Backfill] Failed reading {power_log_path}: {e}")
    return chunks


def _load_backfill_state(state_file: str) -> Dict[str, Any]:
    if os.path.exists(state_file):
        try:
            with open(state_file, "r", encoding="utf-8") as f:
                d = json.load(f)
                if isinstance(d, dict) and isinstance(d.get("files"), dict):
                    return d
        except Exception:
            pass
    return {"files": {}}


def _save_backfill_state(state_file: str, state: Dict[str, Any]) -> None:
    try:
        files = state.get("files", {})
        if len(files) > 80:
            # Keep most recent 80 file entries
            ordered = sorted(files.items(), key=lambda kv: float(kv[1].get("mtime", 0)), reverse=True)
            state["files"] = dict(ordered[:80])
        with open(state_file, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def backfill_offline_matches(
    logs_dir: str,
    card_db: Any,
    live_game_state: Any,
    max_sessions: int = 15,
    state_file: Optional[str] = None,
) -> Dict[str, int]:
    """
    Scans recent Hearthstone_*/Power.log sessions for completed matches that were played
    while Topstone was closed, and imports any missing ones into StatsManager & ReplayRecorder.
    Deduplicates strictly by GAME_SEED (plus timestamp fallback for legacy pre-seed records).
    """
    summary = {"scanned_files": 0, "imported": 0, "skipped_existing": 0}
    if not logs_dir or not os.path.isdir(logs_dir) or not live_game_state:
        return summary

    from src.engine.game_state import GameState
    from src.engine.replay_recorder import ReplayRecorder
    from src.parsers.power_parser import PowerParser

    sf = state_file or get_writable_data_path("backfill_state.json", seed_from_bundle=False)
    bf_state = _load_backfill_state(sf)
    files_meta: Dict[str, Any] = bf_state.setdefault("files", {})

    # Collect existing known GAME_SEEDs and timestamps from live stats + replays
    stats_mgr = getattr(live_game_state, "stats_mgr", None)
    live_replay = getattr(live_game_state, "replay_recorder", None)
    replays_dir = live_replay.replays_dir if live_replay else None

    existing_seeds: Set[str] = set()
    existing_timestamps: List[float] = []
    if stats_mgr and isinstance(getattr(stats_mgr, "stats", None), dict):
        for h in stats_mgr.stats.get("history", []) or []:
            s = str(h.get("game_seed") or "").strip()
            if s:
                existing_seeds.add(s)
            ts_val = float(h.get("timestamp", 0) or 0)
            if ts_val > 0:
                existing_timestamps.append(ts_val)

    existing_replay_seeds: Set[str] = set()
    if live_replay:
        try:
            for r in live_replay.list_replays(limit=250):
                rs = str(r.get("game_seed") or "").strip()
                if rs:
                    existing_replay_seeds.add(rs)
        except Exception:
            pass

    session_dirs = [
        d for d in glob.glob(os.path.join(logs_dir, "Hearthstone_*"))
        if os.path.isdir(d)
    ]
    # Take the newest max_sessions, then process oldest -> newest chronologically
    session_dirs.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    session_dirs = list(reversed(session_dirs[:max_sessions]))

    state_dirty = False
    for sdir in session_dirs:
        plog = os.path.join(sdir, "Power.log")
        if not os.path.exists(plog):
            continue
        try:
            fsize = os.path.getsize(plog)
            fmtime = os.path.getmtime(plog)
        except OSError:
            continue
        if fsize < 2048:
            continue

        prev_meta = files_meta.get(plog)
        if prev_meta and int(prev_meta.get("size", -1)) == fsize and abs(float(prev_meta.get("mtime", 0)) - fmtime) < 1.5:
            continue

        summary["scanned_files"] += 1
        session_dt = _parse_session_start(os.path.basename(sdir))
        chunks = _split_completed_games(plog)

        processed_seeds: Set[str] = set(prev_meta.get("processed_seeds", [])) if isinstance(prev_meta, dict) else set()
        for ch in chunks:
            seed = str(ch.get("game_seed") or "").strip()
            start_ts = _resolve_line_timestamp(ch["first_ts_line"], session_dt, fmtime)
            end_ts = _resolve_line_timestamp(ch["last_ts_line"], session_dt, fmtime)
            if end_ts < start_ts:
                end_ts = start_ts + 60.0
            dur_sec = max(10, int(end_ts - start_ts))
            eff_seed = seed or f"log_{int(start_ts)}_{int(end_ts)}"

            # Skip if already recorded by GAME_SEED / log fingerprint
            if eff_seed in existing_seeds or eff_seed in processed_seeds or eff_seed in existing_replay_seeds:
                summary["skipped_existing"] += 1
                continue

            # Skip matches already recorded live (which may not have had a log_ seed) within ±90 seconds
            if any(abs(end_ts - ets) <= 90.0 for ets in existing_timestamps):
                processed_seeds.add(eff_seed)
                summary["skipped_existing"] += 1
                continue

            # Replay this missing completed match inside an isolated GameState + PowerParser
            try:
                iso_state = GameState(card_db)
                iso_state._is_backfill = True
                iso_state.bulk_syncing = True
                iso_state._backfill_timestamp = end_ts
                iso_state._backfill_duration_sec = dur_sec
                if stats_mgr is not None:
                    iso_state.stats_mgr = stats_mgr
                if replays_dir:
                    iso_state.replay_recorder = ReplayRecorder(replays_dir=replays_dir)

                iso_parser = PowerParser(iso_state, card_db, logs_dir=logs_dir)
                for line in ch["lines"]:
                    iso_parser.parse_line(line)
                    if not iso_state.current_game_seed:
                        iso_state.current_game_seed = eff_seed

                if iso_parser.match_recorded:
                    summary["imported"] += 1
                    existing_seeds.add(eff_seed)
                    processed_seeds.add(eff_seed)
                    existing_timestamps.append(end_ts)
            except Exception as e:
                print(f"[Backfill] Error replaying offline match (seed={seed or 'none'}): {e}")

        files_meta[plog] = {
            "size": fsize,
            "mtime": fmtime,
            "processed_seeds": sorted(processed_seeds)[-120:],
        }
        state_dirty = True

    if state_dirty:
        _save_backfill_state(sf, bf_state)

    if summary["imported"] > 0:
        print(
            f"[Backfill] Imported {summary['imported']} offline match(es) played while Topstone was closed "
            f"(scanned {summary['scanned_files']} log file(s), skipped {summary['skipped_existing']} existing)."
        )
        try:
            live_game_state.notify()
        except Exception:
            pass
    else:
        print(
            f"[Backfill] Up to date (scanned {summary['scanned_files']} log file(s), "
            f"skipped {summary['skipped_existing']} existing match(es))."
        )
    return summary
