import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile
from typing import Any, Callable, Dict, Optional

APP_VERSION = "1.4.12"
DEFAULT_GITHUB_REPO = "berkaymhc/Topstone-Releases"
CHECKSUMS_ASSET = "SHA256SUMS.txt"


class AutoUpdater:
    """
    Topstone Auto-Updater.
    Checks GitHub Releases API in background and supports downloading/applying
    installer or portable ZIP updates cleanly on Windows.

    Every downloaded asset is verified before it is executed:
      * size must match the size GitHub reports for the asset,
      * SHA-256 must match the entry in the release's SHA256SUMS.txt asset
        (published by scripts/publish_release.py). Releases without checksums are not auto-applied.
    """
    def __init__(self, repo: str = DEFAULT_GITHUB_REPO, update_url: Optional[str] = None):
        self.repo = repo
        self.update_url = update_url or f"https://api.github.com/repos/{repo}/releases/latest"
        self.current_version = APP_VERSION
        self.latest_version: Optional[str] = None
        self.download_url: Optional[str] = None
        self.asset_name: Optional[str] = None
        self.asset_size: int = 0
        self.checksums_url: Optional[str] = None
        self.release_page_url: Optional[str] = None
        self.release_notes: str = ""
        self.update_available = False
        self.last_error: str = ""
        self.last_check_ok: Optional[bool] = None  # None = never checked, False = check failed

    def check_in_background(self, on_update_found: Optional[Callable[[Dict[str, Any]], None]] = None):
        """Checks for updates in a background thread so UI never blocks."""
        t = threading.Thread(target=self._check_sync, args=(on_update_found,), daemon=True)
        t.start()

    def _check_sync(self, on_update_found: Optional[Callable[[Dict[str, Any]], None]] = None):
        try:
            req = urllib.request.Request(
                self.update_url,
                headers={"User-Agent": f"Topstone-Tracker/{self.current_version}", "Accept": "application/vnd.github+json"},
            )
            with urllib.request.urlopen(req, timeout=5) as response:
                if response.status != 200:
                    self.last_check_ok = False
                    return
                data = json.loads(response.read().decode("utf-8"))
            self.last_check_ok = True
            if data.get("draft") or data.get("prerelease"):
                return
            tag = str(data.get("tag_name", "")).lstrip("v")
            if not (tag and self._is_newer(tag, self.current_version)):
                return
            self.update_available = True
            self.latest_version = tag
            self.release_notes = data.get("body", "") or ""
            self.release_page_url = data.get("html_url") or f"https://github.com/{self.repo}/releases/latest"

            assets = data.get("assets", []) or []
            self.checksums_url = None
            for a in assets:
                if str(a.get("name", "")).lower() == CHECKSUMS_ASSET.lower():
                    self.checksums_url = a.get("browser_download_url")
            # Prefer Setup.exe, fallback to .exe or .zip
            preferred = sorted(
                [a for a in assets if str(a.get("name", "")).lower().endswith((".exe", ".zip"))],
                key=lambda a: (
                    0 if "setup" in a.get("name", "").lower() else (1 if a.get("name", "").lower().endswith(".exe") else 2)
                ),
            )
            if preferred:
                self.asset_name = preferred[0].get("name")
                self.download_url = preferred[0].get("browser_download_url")
                self.asset_size = int(preferred[0].get("size") or 0)

            if on_update_found:
                on_update_found({
                    "version": self.latest_version,
                    "notes": self.release_notes,
                    "url": self.download_url,
                    "asset_name": self.asset_name,
                    "verified": bool(self.checksums_url),
                })
        except Exception:
            self.last_check_ok = False

    def _fetch_expected_sha256(self) -> Optional[str]:
        if not self.checksums_url or not self.asset_name:
            return None
        req = urllib.request.Request(self.checksums_url, headers={"User-Agent": f"Topstone-Tracker/{self.current_version}"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            text = resp.read(256 * 1024).decode("utf-8", errors="replace")
        for line in text.splitlines():
            m = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
            if m and m.group(2).strip() == self.asset_name:
                return m.group(1).lower()
        return None

    def download_and_apply(self, on_progress: Optional[Callable[[int], None]] = None) -> bool:
        """Downloads the latest update asset, verifies it, then launches the silent installer or zip swap."""
        self.last_error = ""
        if not self.download_url:
            self.last_error = "no_asset"
            return False

        try:
            expected_sha = self._fetch_expected_sha256()
        except Exception:
            expected_sha = None
        if not expected_sha:
            # Without a checksum we cannot prove the file is the one we published: never run it.
            self.last_error = "no_checksum"
            return False

        tmp_dir = os.path.join(tempfile.gettempdir(), "TopstoneUpdate")
        os.makedirs(tmp_dir, exist_ok=True)
        fname = os.path.basename(self.asset_name or self.download_url.split("?")[0]) or "TopstoneUpdate.exe"
        fname = re.sub(r"[^A-Za-z0-9._-]", "_", fname)
        dest = os.path.join(tmp_dir, fname)
        part = dest + ".part"

        req = urllib.request.Request(
            self.download_url,
            headers={"User-Agent": f"Topstone-Tracker/{self.current_version}"}
        )
        sha = hashlib.sha256()
        downloaded = 0
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                total = int(resp.headers.get("Content-Length") or 0) or self.asset_size
                with open(part, "wb") as f:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        sha.update(chunk)
                        downloaded += len(chunk)
                        if on_progress and total > 0:
                            on_progress(min(100, int(downloaded * 100 / total)))
        except Exception:
            self._safe_remove(part)
            self.last_error = "download_failed"
            return False

        if (self.asset_size and downloaded != self.asset_size) or sha.hexdigest().lower() != expected_sha:
            self._safe_remove(part)
            self.last_error = "verification_failed"
            return False
        self._safe_remove(dest)
        os.replace(part, dest)

        if fname.lower().endswith(".exe"):
            cmd = [dest, "/S"]
            if getattr(sys, "frozen", False):
                current_dir = os.path.dirname(os.path.abspath(sys.executable))
                if current_dir and os.path.isdir(current_dir):
                    cmd.extend(["--dir", current_dir])
            subprocess.Popen(cmd, close_fds=True)
            return True

        if fname.lower().endswith(".zip") and getattr(sys, "frozen", False):
            extract_dir = os.path.join(tmp_dir, "extracted")
            # Start from an empty folder so files from an older update are never copied over.
            shutil.rmtree(extract_dir, ignore_errors=True)
            os.makedirs(extract_dir, exist_ok=True)
            with zipfile.ZipFile(dest, "r") as zf:
                zf.extractall(extract_dir)
            install_dir = os.path.dirname(os.path.abspath(sys.executable))
            exe_name = os.path.basename(sys.executable)
            bat_path = os.path.join(tmp_dir, "apply_update.cmd")
            with open(bat_path, "w", encoding="utf-8") as bf:
                bf.write(
                    "@echo off\n"
                    "timeout /t 2 /nobreak >nul\n"
                    f'xcopy /E /Y /I "{extract_dir}\\*" "{install_dir}\\" >nul\n'
                    f'start "" "{os.path.join(install_dir, exe_name)}"\n'
                    'del "%~f0"\n'
                )
            subprocess.Popen(["cmd", "/c", bat_path], creationflags=0x08000000, close_fds=True)
            return True
        self.last_error = "unsupported_asset"
        return False

    @staticmethod
    def _safe_remove(path: str) -> None:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass

    def _is_newer(self, remote_ver: str, local_ver: str) -> bool:
        """Semantically compares version numbers (e.g., 1.1.0 > 1.0.0)."""
        try:
            r_parts = [int(x) for x in remote_ver.split(".") if x.isdigit()]
            l_parts = [int(x) for x in local_ver.split(".") if x.isdigit()]
            return r_parts > l_parts
        except Exception:
            return False
