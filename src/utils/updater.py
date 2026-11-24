import os
import sys
import json
import urllib.request
import threading
from typing import Optional, Dict, Any, Callable

APP_VERSION = "1.0.0"

class AutoUpdater:
    """
    Topstone Otomatik Güncelleme Yöneticisi.
    GitHub Releases API veya özel bir JSON endpoint üzerinden yeni sürümü kontrol eder.
    Kullanıcılar için 'start.bat' veya konsol gerektirmeden arka planda güncellemeyi sağlar.
    """
    def __init__(self, repo: str = "FireLancer/Topstone", update_url: Optional[str] = None):
        self.repo = repo
        self.update_url = update_url or f"https://api.github.com/repos/{repo}/releases/latest"
        self.current_version = APP_VERSION
        self.latest_version: Optional[str] = None
        self.download_url: Optional[str] = None
        self.release_notes: str = ""
        self.update_available = False

    def check_in_background(self, on_update_found: Optional[Callable[[Dict[str, Any]], None]] = None):
        """Arayüzü dondurmamak için güncellemeyi arka plan iş parçacığında kontrol eder."""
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
                        
                        # EXE veya ZIP asset ara
                        for asset in data.get("assets", []):
                            name = asset.get("name", "").lower()
                            if name.endswith(".exe") or name.endswith(".zip"):
                                self.download_url = asset.get("browser_download_url")
                                break
                                
                        if on_update_found:
                            on_update_found({
                                "version": self.latest_version,
                                "notes": self.release_notes,
                                "url": self.download_url
                            })
        except Exception:
            pass

    def _is_newer(self, remote_ver: str, local_ver: str) -> bool:
        """Sürüm numaralarını (örn. 1.1.0 > 1.0.0) semantik olarak kıyaslar."""
        try:
            r_parts = [int(x) for x in remote_ver.split(".") if x.isdigit()]
            l_parts = [int(x) for x in local_ver.split(".") if x.isdigit()]
            return r_parts > l_parts
        except Exception:
            return False
