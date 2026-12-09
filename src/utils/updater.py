import json
import os
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile
from typing import Any, Callable, Dict, Optional

APP_VERSION = "1.4.3"
DEFAULT_GITHUB_REPO = "berkaymhc/Topstone-Releases"


class AutoUpdater:
    """
    Topstone Auto-Updater.
    Checks GitHub Releases API in background and supports downloading/applying
    installer or portable ZIP updates cleanly on Windows.
    """
    def __init__(self, repo: str = DEFAULT_GITHUB_REPO, update_url: Optional[str] = None):
        self.repo = repo
        self.update_url = update_url or f"https://api.github.com/repos/{repo}/releases/latest"
        self.current_version = APP_VERSION
        self.latest_version: Optional[str] = None
        self.download_url: Optional[str] = None
        self.asset_name: Optional[str] = None
        self.release_notes: str = ""
        self.update_available = False

    def check_in_background(self, on_update_found: Optional[Callable[[Dict[str, Any]], None]] = None):
        """Checks for updates in a background thread so UI never blocks."""
        t = threading.Thread(target=self._check_sync, args=(on_update_found,), daemon=True)
        t.start()

    def _check_sync(self, on_update_found: Optional[Callable[[Dict[str, Any]], None]] = None):
        try:
            req = urllib.request.Request(
                self.update_url,
                headers={"User-Agent": f"Topstone-Tracker/{self.current_version}"}
            )
            with urllib.request.urlopen(req, timeout=5) as response:
                if response.status == 200:
                    data = json.loads(response.read().decode("utf-8"))
                    tag = data.get("tag_name", "").lstrip("v")
                    if tag and self._is_newer(tag, self.current_version):
                        self.update_available = True
                        self.latest_version = tag
                        self.release_notes = data.get("body", "")

                        assets = data.get("assets", [])
                        # Prefer Setup.exe, fallback to .exe or .zip
                        preferred = sorted(
                            [a for a in assets if a.get("name", "").lower().endswith((".exe", ".zip"))],
                            key=lambda a: (
                                0 if "setup" in a.get("name", "").lower() else (1 if a.get("name", "").lower().endswith(".exe") else 2)
                            ),
                        )
                        if preferred:
                            self.asset_name = preferred[0].get("name")
                            self.download_url = preferred[0].get("browser_download_url")

                        if on_update_found:
                            on_update_found({
                                "version": self.latest_version,
                                "notes": self.release_notes,
                                "url": self.download_url,
                                "asset_name": self.asset_name,
                            })
        except Exception:
            pass

    def download_and_apply(self, on_progress: Optional[Callable[[int], None]] = None) -> bool:
        """Downloads the latest update asset and launches silent installer or zip swap."""
        if not self.download_url:
            return False
        tmp_dir = os.path.join(tempfile.gettempdir(), "TopstoneUpdate")
        os.makedirs(tmp_dir, exist_ok=True)
        fname = self.asset_name or os.path.basename(self.download_url.split("?")[0]) or "TopstoneUpdate.exe"
        dest = os.path.join(tmp_dir, fname)

        req = urllib.request.Request(
            self.download_url,
            headers={"User-Agent": f"Topstone-Tracker/{self.current_version}"}
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            with open(dest, "wb") as f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
                    downloaded += len(chunk)
                    if on_progress and total > 0:
                        on_progress(min(100, int(downloaded * 100 / total)))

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
        return False

    def _is_newer(self, remote_ver: str, local_ver: str) -> bool:
        """Semantically compares version numbers (e.g., 1.1.0 > 1.0.0)."""
        try:
            r_parts = [int(x) for x in remote_ver.split(".") if x.isdigit()]
            l_parts = [int(x) for x in local_ver.split(".") if x.isdigit()]
            return r_parts > l_parts
        except Exception:
            return False
