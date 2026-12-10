"""Topstone community monitor for Reddit (read-only).

Follows our own posts and r/hearthstone threads about deck trackers, and writes a Markdown report
of NEW comments/posts since the last run, grouped as bug reports / feature requests / questions &
concerns / other. It never posts or votes.

Reddit blocks anonymous JSON/RSS access, so this uses Reddit's official free API with an
app-only OAuth token (read-only). One-time setup:
  1. https://www.reddit.com/prefs/apps -> "create another app..." -> type "script",
     redirect uri http://localhost:8080 (unused).
  2. Create scripts/.reddit_monitor.json (gitignored):
       {"client_id": "...", "client_secret": "...", "reddit_username": "your_reddit_name",
        "watch_posts": ["1yfydho"]}
Run:  python scripts/reddit_monitor.py            (report -> community/reddit/YYYY-MM-DD_HHMM.md)
      python scripts/reddit_monitor.py --all      (ignore "already seen", report everything)

No API app? (Reddit may answer "Max clients have been reached" / require approval.)
  Open the post in your browser with ".json" at the end, e.g.
    https://www.reddit.com/r/hearthstone/comments/1yfydho.json?limit=500
  save the page (Ctrl+S) and run:
      python scripts/reddit_monitor.py --from-file path/to/1yfydho.json [more files...]
"""
import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from src.utils.atomic_io import atomic_write_json, load_json_safe  # noqa: E402

CONFIG_PATH = os.path.join(ROOT, "scripts", ".reddit_monitor.json")
STATE_PATH = os.path.join(ROOT, "scripts", ".reddit_monitor_state.json")
REPORT_DIR = os.path.join(ROOT, "community", "reddit")

DEFAULT_SUBREDDIT = "hearthstone"
DEFAULT_QUERIES = [
    "topstone",
    '"deck tracker"',
    "tracker overlay",
    "HDT OR \"hearthstone deck tracker\"",
    "firestone tracker",
]

CATEGORIES = [
    ("bug", "🐛 Bug reports", r"\b(bug|crash(es|ed|ing)?|broken|doesn'?t work|not working|error|freez\w*|stuck|wrong count|desync|glitch)\b"),
    ("feature", "💡 Feature requests", r"\b(feature|would be (nice|great|cool)|please add|can you add|could you add|wish|request|support for|it would help|add an? option|missing)\b"),
    ("concern", "⚠️ Concerns (ToS / safety / platform)", r"\b(tos|terms of service|ban(ned)?|safe|virus|malware|smartscreen|antivirus|trust|open source|source code|mac(os)?|linux|steam deck|privacy|telemetry)\b"),
    ("question", "❓ Questions", r"\?"),
]


def classify(text: str) -> str:
    low = (text or "").lower()
    for key, _title, pattern in CATEGORIES:
        if re.search(pattern, low):
            return key
    return "other"


class RedditClient:
    API = "https://oauth.reddit.com"

    def __init__(self, client_id: str, client_secret: str, username: str):
        self.client_id = client_id
        self.client_secret = client_secret
        # Reddit API rules require a descriptive UA with the developer's reddit username.
        self.user_agent = f"windows:topstone-community-monitor:v0.1 (by /u/{username or 'unknown'})"
        self._token: Optional[str] = None
        self._token_exp = 0.0

    def _auth(self) -> str:
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        req = urllib.request.Request(
            "https://www.reddit.com/api/v1/access_token",
            data=urllib.parse.urlencode({"grant_type": "client_credentials"}).encode(),
            headers={"Authorization": f"Basic {basic}", "User-Agent": self.user_agent},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if "access_token" not in data:
            raise RuntimeError(f"Reddit auth failed: {data}")
        self._token = data["access_token"]
        self._token_exp = time.time() + float(data.get("expires_in", 3600))
        return self._token

    def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        url = f"{self.API}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={
            "Authorization": f"Bearer {self._auth()}",
            "User-Agent": self.user_agent,
        })
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))


def flatten_comments(children: Iterable[Dict[str, Any]], depth: int = 0) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for ch in children or []:
        if ch.get("kind") != "t1":
            continue  # "more" stubs are skipped (fine for normal-sized threads)
        d = ch.get("data") or {}
        out.append({
            "id": d.get("name") or d.get("id"),
            "author": d.get("author") or "[deleted]",
            "body": d.get("body") or "",
            "score": d.get("score", 0),
            "created": d.get("created_utc", 0),
            "permalink": "https://www.reddit.com" + (d.get("permalink") or ""),
            "depth": depth,
        })
        replies = d.get("replies")
        if isinstance(replies, dict):
            out.extend(flatten_comments((replies.get("data") or {}).get("children"), depth + 1))
    return out


def post_summary(d: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": d.get("name"),
        "title": d.get("title") or "",
        "author": d.get("author") or "[deleted]",
        "body": d.get("selftext") or "",
        "score": d.get("score", 0),
        "num_comments": d.get("num_comments", 0),
        "created": d.get("created_utc", 0),
        "permalink": "https://www.reddit.com" + (d.get("permalink") or ""),
    }


def _fmt_time(ts: float) -> str:
    return datetime.fromtimestamp(float(ts or 0), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _quote(text: str, limit: int = 400) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    if len(t) > limit:
        t = t[:limit].rstrip() + "…"
    return "> " + t


def build_report(watched: List[Dict[str, Any]], threads: List[Dict[str, Any]], generated_at: float) -> str:
    lines = [f"# Topstone — Reddit community report", "", f"_Generated {_fmt_time(generated_at)}_", ""]

    lines.append("## Our posts")
    if not watched:
        lines.append("_No watched posts configured._")
    for w in watched:
        p = w["post"]
        new = w["new_comments"]
        lines += ["", f"### [{p['title']}]({p['permalink']})",
                  f"⬆ {p['score']} · 💬 {p['num_comments']} comments · **{len(new)} new** since last run", ""]
        if not new:
            lines.append("_No new comments._")
            continue
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for c in new:
            groups.setdefault(classify(c["body"]), []).append(c)
        for key, title, _ in CATEGORIES + [("other", "💬 Other / praise", "")]:
            items = groups.get(key) or []
            if not items:
                continue
            lines += [f"**{title}** ({len(items)})", ""]
            for c in sorted(items, key=lambda x: -int(x.get("score") or 0)):
                lines.append(f"- u/{c['author']} · ⬆ {c['score']} · [link]({c['permalink']})")
                lines.append("  " + _quote(c["body"]))
            lines.append("")

    lines += ["", "## Other r/hearthstone threads about deck trackers (new since last run)", ""]
    if not threads:
        lines.append("_Nothing new._")
    for p in threads:
        lines.append(f"- [{p['title']}]({p['permalink']}) — u/{p['author']} · ⬆ {p['score']} · 💬 {p['num_comments']} · {classify(p['title'] + ' ' + p['body'])}")
        if p["body"]:
            lines.append("  " + _quote(p["body"], 250))
    lines.append("")
    return "\n".join(lines)


def _write_report(report: str) -> str:
    os.makedirs(REPORT_DIR, exist_ok=True)
    path = os.path.join(REPORT_DIR, datetime.now().strftime("%Y-%m-%d_%H%M") + ".md")
    with open(path, "w", encoding="utf-8") as f:  # report output, not user data
        f.write(report)
    return path


def run_from_files(files: List[str], report_all: bool = False) -> str:
    """Builds the report from post JSON pages saved in the browser (no API credentials needed)."""
    state = load_json_safe(STATE_PATH, lambda: {}, expected_type=dict) or {}
    seen = set(state.get("seen", []))
    watched_out = []
    for fp in files:
        with open(fp, encoding="utf-8-sig") as f:
            data = json.load(f)
        if not (isinstance(data, list) and len(data) >= 2):
            raise SystemExit(f"{fp}: not a Reddit post JSON (open the post URL ending in .json and save that).")
        post = post_summary(data[0]["data"]["children"][0]["data"])
        comments = flatten_comments(data[1]["data"]["children"])
        new = [c for c in comments if report_all or c["id"] not in seen]
        seen.update(c["id"] for c in comments)
        watched_out.append({"post": post, "new_comments": new})
    now = time.time()
    path = _write_report(build_report(watched_out, [], now))
    atomic_write_json(STATE_PATH, {"seen": sorted(seen)[-20000:], "last_run": int(now)}, indent=0)
    return path


def run(report_all: bool = False) -> str:
    cfg = load_json_safe(CONFIG_PATH, lambda: None, expected_type=dict)
    if not cfg or not cfg.get("client_id") or not cfg.get("client_secret"):
        raise SystemExit(f"Missing credentials. Create {CONFIG_PATH} (see the docstring at the top of this file).")
    state = load_json_safe(STATE_PATH, lambda: {}, expected_type=dict) or {}
    seen = set(state.get("seen", []))

    rc = RedditClient(cfg["client_id"], cfg["client_secret"], cfg.get("reddit_username", ""))
    sub = cfg.get("subreddit", DEFAULT_SUBREDDIT)

    watched_out = []
    for pid in cfg.get("watch_posts", []):
        pid = str(pid).replace("t3_", "")
        data = rc.get(f"/comments/{pid}", {"limit": 500, "sort": "new", "raw_json": 1})
        post = post_summary(data[0]["data"]["children"][0]["data"])
        comments = flatten_comments(data[1]["data"]["children"])
        new = [c for c in comments if report_all or c["id"] not in seen]
        seen.update(c["id"] for c in comments)
        watched_out.append({"post": post, "new_comments": new})

    threads: Dict[str, Dict[str, Any]] = {}
    own_ids = {f"t3_{str(p).replace('t3_', '')}" for p in cfg.get("watch_posts", [])}
    for q in cfg.get("queries", DEFAULT_QUERIES):
        res = rc.get(f"/r/{sub}/search", {"q": q, "restrict_sr": 1, "sort": "new", "t": "month", "limit": 25, "raw_json": 1})
        for ch in (res.get("data") or {}).get("children", []):
            p = post_summary(ch.get("data") or {})
            if p["id"] in own_ids or p["id"] in threads:
                continue
            if report_all or p["id"] not in seen:
                threads[p["id"]] = p
            seen.add(p["id"])

    now = time.time()
    path = _write_report(build_report(watched_out, sorted(threads.values(), key=lambda p: -p["created"]), now))
    atomic_write_json(STATE_PATH, {"seen": sorted(seen)[-20000:], "last_run": int(now)}, indent=0)
    return path


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all", action="store_true", help="report everything, not only new items")
    ap.add_argument("--from-file", nargs="+", metavar="JSON", help="post JSON pages saved from the browser (no API app needed)")
    args = ap.parse_args()
    print(run_from_files(args.from_file, args.all) if args.from_file else run(report_all=args.all))
