import base64
import re
import json
import mimetypes
import os
import platform
import time
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

from src.utils.paths import get_config_path, get_writable_data_path
from src.utils.updater import APP_VERSION, DEFAULT_GITHUB_REPO
from src.utils.atomic_io import atomic_write_json

# Optional public relay endpoint (e.g., Cloudflare Worker forwarding to private Discord/GitHub).
# Leave empty until deployed; users/devs can also override via config.json -> feedback.webhook_url
# or environment variable TOPSTONE_FEEDBACK_WEBHOOK.
DEFAULT_FEEDBACK_WEBHOOK_URL = ""

ALLOWED_CATEGORIES = {
    "bug": ("Bug Report", "bug", 0xEF4444),
    "feature": ("Feature Request", "enhancement", 0x38BDF8),
    "missing": ("Missing Card", "bug", 0xF59E0B),
    "other": ("General Feedback", "question", 0xA855F7),
}

MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB


def _encode_multipart(fields: Dict[str, str], files: List[Dict[str, Any]]) -> tuple[bytes, str]:
    boundary = f"----TopstoneBoundary{uuid.uuid4().hex}"
    chunks: List[bytes] = []
    for k, v in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        chunks.append(str(v).encode("utf-8"))
        chunks.append(b"\r\n")

    for fitem in files:
        fname = fitem.get("filename") or "screenshot.png"
        field_name = fitem.get("field") or "file"
        ctype = fitem.get("content_type") or mimetypes.guess_type(fname)[0] or "application/octet-stream"
        data = fitem.get("data") or b""
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{fname}"\r\n'.encode("utf-8")
        )
        chunks.append(f"Content-Type: {ctype}\r\n\r\n".encode("utf-8"))
        chunks.append(data)
        chunks.append(b"\r\n")

    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class FeedbackManager:
    """
    Hybrid in-app Bug Report / Feature Request / Feedback manager.
    1) Direct delivery to Cloudflare Worker or Discord Webhook (text + image attachment, no user login).
    2) Zero-setup fallback: builds a pre-filled GitHub Issue URL on Topstone-Releases with diagnostics.
    3) Saves local report history (without ever collecting BattleTags or personal file paths).
    """

    def __init__(self, history_file: Optional[str] = None, config_path: Optional[str] = None):
        self.history_file = history_file or get_writable_data_path("feedback_history.json", seed_from_bundle=False)
        self.attach_dir = os.path.join(os.path.dirname(self.history_file), "feedback_attachments")
        self.config_path = config_path or get_config_path()
        os.makedirs(os.path.dirname(self.history_file), exist_ok=True)
        os.makedirs(self.attach_dir, exist_ok=True)

    def _get_webhook_url(self) -> str:
        env_url = (os.environ.get("TOPSTONE_FEEDBACK_WEBHOOK") or "").strip()
        if env_url:
            return env_url
        try:
            from src.utils.config_store import read_config
            fb = read_config(self.config_path).get("feedback", {})
            if isinstance(fb, dict) and fb.get("webhook_url"):
                return str(fb["webhook_url"]).strip()
        except Exception:
            pass
        return DEFAULT_FEEDBACK_WEBHOOK_URL.strip()

    def get_system_diagnostics(self, game_state=None) -> Dict[str, Any]:
        """Collects strictly anonymous technical diagnostics (zero BattleTags or file paths)."""
        locale = "enUS"
        try:
            from src.utils.i18n import get_locale
            locale = get_locale() or "enUS"
        except Exception:
            pass
        diag: Dict[str, Any] = {
            "app_version": f"v{APP_VERSION}",
            "os": f"{platform.system()} {platform.release()}",
            "locale": locale,
        }
        if game_state is not None:
            diag["game_status"] = str(getattr(game_state, "game_status", "") or "IDLE")
            diag["game_format"] = str(getattr(game_state, "game_format", "") or "STANDARD")
            diag["game_mode"] = str(getattr(game_state, "game_mode", "") or "")
        return diag

    def get_status(self) -> Dict[str, Any]:
        webhook = self._get_webhook_url()
        hist = self.list_history()
        return {
            "direct_enabled": bool(webhook),
            "github_repo": DEFAULT_GITHUB_REPO,
            "submitted_count": len(hist),
            "recent": hist[:10],
        }

    def list_history(self) -> List[Dict[str, Any]]:
        if not os.path.exists(self.history_file):
            return []
        try:
            with open(self.history_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _append_history(self, entry: Dict[str, Any]) -> None:
        hist = self.list_history()
        hist.insert(0, entry)
        hist = hist[:50]
        try:
            atomic_write_json(self.history_file, hist, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _decode_image(self, image_b64: str, image_name: str) -> tuple[Optional[bytes], str, str]:
        if not image_b64:
            return None, "", ""
        raw_b64 = image_b64.strip()
        ctype = "image/png"
        if raw_b64.startswith("data:") and "," in raw_b64:
            header, raw_b64 = raw_b64.split(",", 1)
            if ";" in header:
                ctype = header[5:].split(";", 1)[0] or "image/png"
        try:
            img_bytes = base64.b64decode(raw_b64, validate=True)
        except Exception:
            raise ValueError("Invalid screenshot image encoding.")
        if len(img_bytes) > MAX_IMAGE_BYTES:
            raise ValueError("Screenshot is too large (max 5 MB).")
        # Trust the file's magic bytes, never the client-supplied name/MIME type.
        if img_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            ext, ctype = ".png", "image/png"
        elif img_bytes.startswith(b"\xff\xd8\xff"):
            ext, ctype = ".jpg", "image/jpeg"
        elif img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP":
            ext, ctype = ".webp", "image/webp"
        elif img_bytes[:6] in (b"GIF87a", b"GIF89a"):
            ext, ctype = ".gif", "image/gif"
        else:
            raise ValueError("Screenshot must be a PNG, JPEG, WEBP or GIF image.")
        stem = os.path.splitext(os.path.basename((image_name or "").replace("\\", "/")))[0]
        stem = re.sub(r"[^A-Za-z0-9_-]", "_", stem)[:40] or "screenshot"
        safe_name = stem + ext
        return img_bytes, safe_name, ctype

    def _build_github_issue_url(
        self,
        category: str,
        title: str,
        description: str,
        contact: str,
        diagnostics: Optional[Dict[str, Any]],
        has_image: bool,
    ) -> str:
        cat_label, gh_label, _ = ALLOWED_CATEGORIES.get(category, ALLOWED_CATEGORIES["bug"])
        body_lines = [
            f"### Category\n{cat_label}",
            f"\n### Description\n{description}",
        ]
        if contact:
            body_lines.append(f"\n### Contact\n{contact}")
        if has_image:
            body_lines.append(
                "\n### Screenshot\n*(Paste or drag your screenshot here — `Ctrl+V` works directly in GitHub!)*"
            )
        if diagnostics:
            diag_lines = "\n".join(f"- **{k}:** `{v}`" for k, v in diagnostics.items() if v)
            body_lines.append(f"\n### Diagnostics (Anonymous)\n{diag_lines}")

        params = urllib.parse.urlencode({
            "title": f"[{cat_label.split('/')[0].strip()}] {title}",
            "labels": gh_label,
            "body": "\n".join(body_lines),
        })
        return f"https://github.com/{DEFAULT_GITHUB_REPO}/issues/new?{params}"

    def _send_to_webhook(
        self,
        webhook_url: str,
        category: str,
        title: str,
        description: str,
        contact: str,
        diagnostics: Optional[Dict[str, Any]],
        img_bytes: Optional[bytes],
        img_name: str,
        img_ctype: str,
    ) -> None:
        cat_label, _, color_int = ALLOWED_CATEGORIES.get(category, ALLOWED_CATEGORIES["bug"])
        is_discord = "discord.com/api/webhooks" in webhook_url or "discordapp.com/api/webhooks" in webhook_url

        if is_discord:
            fields_list = [{"name": "Category", "value": cat_label, "inline": True}]
            if contact:
                fields_list.append({"name": "Contact", "value": contact[:120], "inline": True})
            if diagnostics:
                diag_txt = " | ".join(f"{k}: {v}" for k, v in diagnostics.items() if v)
                fields_list.append({"name": "System Info", "value": diag_txt[:500], "inline": False})
            embed: Dict[str, Any] = {
                "title": f"Topstone Report: {title[:200]}",
                "description": description[:3500],
                "color": color_int,
                "fields": fields_list,
                "footer": {"text": f"Topstone v{APP_VERSION}"},
            }
            if img_bytes and img_name:
                embed["image"] = {"url": f"attachment://{img_name}"}
            payload_json = json.dumps({"username": "Topstone Reports", "embeds": [embed]}, ensure_ascii=False)
            if img_bytes:
                body, ctype = _encode_multipart(
                    {"payload_json": payload_json},
                    [{"field": "files[0]", "filename": img_name, "content_type": img_ctype, "data": img_bytes}],
                )
            else:
                body = payload_json.encode("utf-8")
                ctype = "application/json; charset=utf-8"
        else:
            # Generic / Cloudflare Worker multipart or JSON endpoint
            meta_json = json.dumps({
                "category": category,
                "category_label": cat_label,
                "title": title,
                "description": description,
                "contact": contact,
                "diagnostics": diagnostics or {},
                "app_version": APP_VERSION,
            }, ensure_ascii=False)
            if img_bytes:
                body, ctype = _encode_multipart(
                    {"payload": meta_json},
                    [{"field": "screenshot", "filename": img_name, "content_type": img_ctype, "data": img_bytes}],
                )
            else:
                body = meta_json.encode("utf-8")
                ctype = "application/json; charset=utf-8"

        req = urllib.request.Request(
            webhook_url,
            data=body,
            headers={
                "Content-Type": ctype,
                "User-Agent": f"Topstone-Tracker/{APP_VERSION}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"Webhook returned HTTP {resp.status}")

    def submit_report(
        self,
        category: str,
        title: str,
        description: str,
        contact: str = "",
        include_diagnostics: bool = True,
        image_b64: str = "",
        image_name: str = "",
        game_state=None,
    ) -> Dict[str, Any]:
        cat = str(category or "bug").strip().lower()
        if cat not in ALLOWED_CATEGORIES:
            cat = "bug"
        clean_title = str(title or "").strip()[:160]
        clean_desc = str(description or "").strip()[:4000]
        clean_contact = str(contact or "").strip()[:120]

        if len(clean_title) < 3:
            raise ValueError("Please enter a short title (at least 3 characters).")
        if len(clean_desc) < 5:
            raise ValueError("Please describe the issue or request (at least 5 characters).")

        img_bytes, safe_img_name, img_ctype = self._decode_image(image_b64, image_name)
        report_id = f"rep_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        saved_img_path = ""
        if img_bytes and safe_img_name:
            saved_img_path = os.path.join(self.attach_dir, f"{report_id}_{safe_img_name}")
            try:
                with open(saved_img_path, "wb") as f:
                    f.write(img_bytes)
            except Exception:
                saved_img_path = ""

        diag = self.get_system_diagnostics(game_state) if include_diagnostics else None
        gh_url = self._build_github_issue_url(
            cat, clean_title, clean_desc, clean_contact, diag, has_image=bool(img_bytes)
        )

        webhook_url = self._get_webhook_url()
        delivery_mode = "github_fallback"
        delivery_error = ""
        if webhook_url:
            try:
                self._send_to_webhook(
                    webhook_url,
                    cat,
                    clean_title,
                    clean_desc,
                    clean_contact,
                    diag,
                    img_bytes,
                    safe_img_name,
                    img_ctype,
                )
                delivery_mode = "direct"
            except Exception as e:
                delivery_error = str(e)
                delivery_mode = "github_fallback"

        record = {
            "id": report_id,
            "timestamp": int(time.time()),
            "category": cat,
            "title": clean_title,
            "description": clean_desc[:300],
            "has_image": bool(img_bytes),
            "delivery_mode": delivery_mode,
        }
        self._append_history(record)

        return {
            "ok": True,
            "report_id": report_id,
            "delivery_mode": delivery_mode,
            "delivery_error": delivery_error,
            "github_issue_url": gh_url,
            "saved_screenshot": bool(saved_img_path),
            "diagnostics": diag or {},
        }
