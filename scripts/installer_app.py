import json
import os
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk, messagebox
import zipfile

APP_NAME = "Topstone"
APP_VERSION = "1.3.3"
APP_PUBLISHER = "Topstone"


def _resource_dir() -> str:
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _default_install_dir() -> str:
    local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(local_app, "Programs", APP_NAME)


def _create_shortcut(lnk_path: str, target_exe: str, work_dir: str, icon_path: str, description: str) -> None:
    os.makedirs(os.path.dirname(lnk_path), exist_ok=True)
    ps_script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{lnk_path.replace(chr(39), chr(39)*2)}'); "
        f"$s.TargetPath = '{target_exe.replace(chr(39), chr(39)*2)}'; "
        f"$s.WorkingDirectory = '{work_dir.replace(chr(39), chr(39)*2)}'; "
        f"$s.IconLocation = '{icon_path.replace(chr(39), chr(39)*2)}'; "
        f"$s.Description = '{description.replace(chr(39), chr(39)*2)}'; "
        "$s.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        creationflags=0x08000000,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def _register_uninstaller(install_dir: str, exe_path: str, icon_path: str) -> None:
    uninstall_cmd = os.path.join(install_dir, "uninstall.cmd")
    desktop_lnk = os.path.join(os.path.expanduser("~"), "Desktop", f"{APP_NAME}.lnk")
    start_lnk = os.path.join(
        os.environ.get("APPDATA") or os.path.expanduser("~"),
        "Microsoft", "Windows", "Start Menu", "Programs", f"{APP_NAME}.lnk"
    )
    with open(uninstall_cmd, "w", encoding="utf-8") as f:
        f.write(
            "@echo off\n"
            "taskkill /F /IM Topstone.exe >nul 2>&1\n"
            "timeout /t 1 /nobreak >nul\n"
            f'del /Q "{desktop_lnk}" >nul 2>&1\n'
            f'del /Q "{start_lnk}" >nul 2>&1\n'
            f'reg delete "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{APP_NAME}" /f >nul 2>&1\n'
            f'start "" /b cmd /c "timeout /t 2 /nobreak >nul & rmdir /S /Q ""{install_dir}"""\n'
        )
    try:
        import winreg
        key_path = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_NAME}"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as k:
            winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, f"{APP_NAME} - Hearthstone Deck Tracker")
            winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, APP_VERSION)
            winreg.SetValueEx(k, "Publisher", 0, winreg.REG_SZ, APP_PUBLISHER)
            winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, install_dir)
            winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ, icon_path)
            winreg.SetValueEx(k, "UninstallString", 0, winreg.REG_SZ, f'cmd /c "{uninstall_cmd}"')
            winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
    except Exception:
        pass


def perform_install(
    install_dir: str,
    create_desktop: bool = True,
    launch_after: bool = True,
    on_progress=None,
) -> str:
    def report(pct: int, msg: str):
        if on_progress:
            on_progress(pct, msg)

    report(5, "Preparing installation...")
    subprocess.run(
        ["taskkill", "/F", "/IM", "Topstone.exe"],
        creationflags=0x08000000,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )

    res_dir = _resource_dir()
    payload_zip = os.path.join(res_dir, "Topstone_payload.zip")
    if not os.path.exists(payload_zip):
        raise FileNotFoundError(f"Installer payload not found: {payload_zip}")

    report(15, "Extracting Topstone files...")
    os.makedirs(install_dir, exist_ok=True)
    with zipfile.ZipFile(payload_zip, "r") as zf:
        members = zf.infolist()
        total = max(1, len(members))
        for idx, member in enumerate(members):
            zf.extract(member, install_dir)
            if idx % 20 == 0 or idx == total - 1:
                pct = 15 + int((idx + 1) * 60 / total)
                report(pct, f"Extracting files... ({idx + 1}/{total})")

    report(80, "Detecting Hearthstone & configuring log.config...")
    sys.path.insert(0, res_dir)
    from src.utils.paths import (
        detect_hearthstone_game_path,
        detect_hearthstone_logs_path,
        ensure_hearthstone_log_config,
    )

    ensure_hearthstone_log_config()
    hs_game = detect_hearthstone_game_path()
    hs_logs = detect_hearthstone_logs_path(hs_game)

    user_data_dir = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), APP_NAME)
    os.makedirs(user_data_dir, exist_ok=True)
    user_cfg_path = os.path.join(user_data_dir, "config.json")
    if not os.path.exists(user_cfg_path):
        ex_cfg_path = os.path.join(install_dir, "_internal", "config.example.json")
        if not os.path.exists(ex_cfg_path):
            ex_cfg_path = os.path.join(install_dir, "config.example.json")
        cfg = {}
        if os.path.exists(ex_cfg_path):
            try:
                with open(ex_cfg_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
            except Exception:
                cfg = {}
        cfg["game_path"] = hs_game
        cfg["logs_path"] = hs_logs
        cfg.setdefault("locale", "enUS")
        cfg.setdefault("card_cache_path", "data/cards_all.json")
        with open(user_cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)

    report(90, "Creating shortcuts & uninstaller...")
    exe_path = os.path.join(install_dir, "Topstone.exe")
    icon_path = os.path.join(install_dir, "_internal", "assets", "topstone.ico")
    if not os.path.exists(icon_path):
        icon_path = exe_path

    start_lnk = os.path.join(
        os.environ.get("APPDATA") or os.path.expanduser("~"),
        "Microsoft", "Windows", "Start Menu", "Programs", f"{APP_NAME}.lnk"
    )
    _create_shortcut(start_lnk, exe_path, install_dir, icon_path, "Topstone Hearthstone Deck Tracker")

    if create_desktop:
        desktop_lnk = os.path.join(os.path.expanduser("~"), "Desktop", f"{APP_NAME}.lnk")
        _create_shortcut(desktop_lnk, exe_path, install_dir, icon_path, "Topstone Hearthstone Deck Tracker")

    _register_uninstaller(install_dir, exe_path, icon_path)
    report(100, "Installation complete!")

    if launch_after and os.path.exists(exe_path):
        subprocess.Popen([exe_path], cwd=install_dir, close_fds=True)

    return exe_path


class InstallerGUI:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title(f"{APP_NAME} Installer v{APP_VERSION}")
        self.root.geometry("460x310")
        self.root.resizable(False, False)
        self.root.configure(bg="#0a0f1a")

        ico = os.path.join(_resource_dir(), "assets", "topstone.ico")
        if os.path.exists(ico):
            try:
                self.root.iconbitmap(ico)
            except Exception:
                pass

        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TProgressbar", thickness=14, troughcolor="#1e293b", background="#0284c7", bordercolor="#334155")

        header = tk.Label(
            self.root,
            text=f"◆ TOPSTONE SETUP  v{APP_VERSION}",
            font=("Segoe UI", 14, "bold"),
            fg="#38bdf8",
            bg="#0a0f1a",
        )
        header.pack(pady=(18, 4))

        sub = tk.Label(
            self.root,
            text="Next-Gen Hearthstone Deck Tracker • Zero Bloat, Zero Overwolf",
            font=("Segoe UI", 9),
            fg="#94a3b8",
            bg="#0a0f1a",
        )
        sub.pack(pady=(0, 14))

        dir_frame = tk.Frame(self.root, bg="#0a0f1a")
        dir_frame.pack(fill="x", padx=28, pady=(0, 8))
        tk.Label(dir_frame, text="Install Folder:", font=("Segoe UI", 9, "bold"), fg="#cbd5e1", bg="#0a0f1a").pack(anchor="w")
        self.dir_var = tk.StringVar(value=_default_install_dir())
        dir_entry = tk.Entry(dir_frame, textvariable=self.dir_var, font=("Segoe UI", 9), bg="#1e293b", fg="#f8fafc", insertbackground="#f8fafc", relief="flat")
        dir_entry.pack(fill="x", ipady=5, pady=(4, 0))

        self.desktop_var = tk.BooleanVar(value=True)
        cb_desk = tk.Checkbutton(
            self.root,
            text="Create Desktop shortcut & auto-configure Hearthstone logs",
            variable=self.desktop_var,
            font=("Segoe UI", 9),
            fg="#e2e8f0",
            bg="#0a0f1a",
            selectcolor="#1e293b",
            activebackground="#0a0f1a",
            activeforeground="#e2e8f0",
        )
        cb_desk.pack(anchor="w", padx=26, pady=(4, 10))

        self.status_var = tk.StringVar(value="Ready to install in 1 click (no admin required).")
        tk.Label(self.root, textvariable=self.status_var, font=("Segoe UI", 9), fg="#93c5fd", bg="#0a0f1a").pack(anchor="w", padx=28)

        self.pbar = ttk.Progressbar(self.root, orient="horizontal", mode="determinate", maximum=100)
        self.pbar.pack(fill="x", padx=28, pady=(6, 16))

        self.btn_install = tk.Button(
            self.root,
            text="Install & Launch Topstone",
            font=("Segoe UI", 11, "bold"),
            bg="#0284c7",
            fg="#ffffff",
            activebackground="#0369a1",
            activeforeground="#ffffff",
            relief="flat",
            cursor="hand2",
            command=self._start_install,
        )
        self.btn_install.pack(fill="x", padx=28, ipady=7)

    def _start_install(self):
        self.btn_install.config(state="disabled", text="Installing...")
        target_dir = self.dir_var.get().strip() or _default_install_dir()
        create_desk = self.desktop_var.get()

        def _on_prog(pct, msg):
            self.root.after(0, lambda: (self.pbar.configure(value=pct), self.status_var.set(msg)))

        def _worker():
            try:
                perform_install(target_dir, create_desktop=create_desk, launch_after=True, on_progress=_on_prog)
                self.root.after(600, self.root.destroy)
            except Exception as ex:
                self.root.after(0, lambda: (
                    messagebox.showerror("Installation Error", str(ex)),
                    self.btn_install.config(state="normal", text="Install & Launch Topstone"),
                ))

        threading.Thread(target=_worker, daemon=True).start()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    silent = any(arg.lower() in ("/s", "--silent", "-s") for arg in sys.argv[1:])
    if silent:
        perform_install(_default_install_dir(), create_desktop=True, launch_after=True)
    else:
        InstallerGUI().run()
