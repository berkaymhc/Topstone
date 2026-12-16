import json
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox
import zipfile

APP_NAME = "Topstone"
APP_VERSION = "1.4.12"
APP_PUBLISHER = "Topstone"


def _resource_dir() -> str:
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _default_install_dir() -> str:
    local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(local_app, "Programs", APP_NAME)


def _detect_hs_safe() -> str:
    try:
        res_dir = _resource_dir()
        if res_dir not in sys.path:
            sys.path.insert(0, res_dir)
        from src.utils.paths import detect_hearthstone_game_path
        p = detect_hearthstone_game_path()
        if p and os.path.exists(p):
            return p
    except Exception:
        pass
    return ""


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


def _is_auto_start_enabled() -> bool:
    try:
        res_dir = _resource_dir()
        if res_dir not in sys.path:
            sys.path.insert(0, res_dir)
        from src.utils.autostart import is_auto_launch_with_hs_enabled
        return is_auto_launch_with_hs_enabled()
    except Exception:
        return False


def _apply_auto_start(exe_path: str, enabled: bool) -> None:
    try:
        res_dir = _resource_dir()
        if res_dir not in sys.path:
            sys.path.insert(0, res_dir)
        from src.utils.autostart import set_auto_launch_with_hs
        set_auto_launch_with_hs(enabled, exe_path=exe_path)
    except Exception:
        pass


def _register_uninstaller(install_dir: str, exe_path: str, icon_path: str) -> None:
    uninstall_cmd = os.path.join(install_dir, "uninstall.cmd")
    desktop_lnk = os.path.join(os.path.expanduser("~"), "Desktop", f"{APP_NAME}.lnk")
    start_lnk = os.path.join(
        os.environ.get("APPDATA") or os.path.expanduser("~"),
        "Microsoft", "Windows", "Start Menu", "Programs", f"{APP_NAME}.lnk",
    )
    with open(uninstall_cmd, "w", encoding="utf-8") as f:
        f.write(
            "@echo off\n"
            "echo Uninstalling Topstone...\n"
            "taskkill /F /IM Topstone.exe >nul 2>&1\n"
            "ping 127.0.0.1 -n 2 >nul\n"
            f'del /F /Q "{desktop_lnk}" >nul 2>&1\n'
            f'del /F /Q "{start_lnk}" >nul 2>&1\n'
            f'reg delete "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run" /v "{APP_NAME}" /f >nul 2>&1\n'
            f'reg delete "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{APP_NAME}" /f >nul 2>&1\n'
            f'del /F /Q "{exe_path}" >nul 2>&1\n'
            f'rmdir /S /Q "{os.path.join(install_dir, "_internal")}" >nul 2>&1\n'
            f'start "" /b cmd /c "ping 127.0.0.1 -n 3 >nul & del /F /Q "{uninstall_cmd}" >nul 2>&1 & rmdir "{install_dir}" >nul 2>&1"\n'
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
    auto_start_with_hs=None,
    on_progress=None,
) -> str:
    def report(pct: int, msg: str):
        if on_progress:
            on_progress(pct, msg)

    report(5, "Closing any running Topstone instance...")
    def _kill_topstone():
        subprocess.run(
            ["taskkill", "/F", "/T", "/IM", "Topstone.exe"],
            creationflags=0x08000000,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )

    _kill_topstone()

    # Wait for Windows kernel / AV to release file locks on Topstone.exe before extracting
    existing_exe = os.path.join(install_dir, "Topstone.exe")
    if os.path.exists(existing_exe):
        for attempt in range(32):
            try:
                with open(existing_exe, "r+b"):
                    break
            except PermissionError:
                if attempt in (6, 14):
                    _kill_topstone()
                time.sleep(0.25)
            except OSError:
                break
    else:
        time.sleep(0.4)

    # Remove any leftover .old files from a previous rename-aside update
    if os.path.isdir(install_dir):
        for root_d, _dirs, files in os.walk(install_dir):
            for fn in files:
                if fn.endswith(".old"):
                    try:
                        os.remove(os.path.join(root_d, fn))
                    except OSError:
                        pass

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
            dest_path = os.path.join(install_dir, member.filename)
            last_err = None
            for retry in range(12):
                try:
                    zf.extract(member, install_dir)
                    last_err = None
                    break
                except PermissionError as pe:
                    last_err = pe
                    if retry == 2:
                        _kill_topstone()
                    # Windows allows renaming a running/locked exe or dll out of the way
                    if retry >= 4 and not member.is_dir() and os.path.exists(dest_path):
                        old_path = f"{dest_path}.{int(time.time())}.old"
                        try:
                            os.replace(dest_path, old_path)
                            zf.extract(member, install_dir)
                            last_err = None
                            break
                        except OSError:
                            pass
                    time.sleep(0.25)
            if last_err is not None:
                raise last_err
            if idx % 20 == 0 or idx == total - 1:
                pct = 15 + int((idx + 1) * 60 / total)
                report(pct, f"Extracting files... ({idx + 1}/{total})")

    report(80, "Configuring Hearthstone logs...")
    if res_dir not in sys.path:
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

    report(92, "Creating shortcuts & uninstaller...")
    exe_path = os.path.join(install_dir, "Topstone.exe")
    icon_path = os.path.join(install_dir, "_internal", "assets", "topstone.ico")
    if not os.path.exists(icon_path):
        icon_path = exe_path

    start_lnk = os.path.join(
        os.environ.get("APPDATA") or os.path.expanduser("~"),
        "Microsoft", "Windows", "Start Menu", "Programs", f"{APP_NAME}.lnk",
    )
    _create_shortcut(start_lnk, exe_path, install_dir, icon_path, "Topstone Hearthstone Deck Tracker")

    if create_desktop:
        desktop_lnk = os.path.join(os.path.expanduser("~"), "Desktop", f"{APP_NAME}.lnk")
        _create_shortcut(desktop_lnk, exe_path, install_dir, icon_path, "Topstone Hearthstone Deck Tracker")

    if auto_start_with_hs is None:
        auto_start_active = _is_auto_start_enabled()
        if auto_start_active:
            _apply_auto_start(exe_path, True)
    else:
        auto_start_active = bool(auto_start_with_hs)
        _apply_auto_start(exe_path, auto_start_active)

    _register_uninstaller(install_dir, exe_path, icon_path)
    report(100, "Done! Launching Topstone...")

    if os.path.exists(exe_path):
        if launch_after:
            subprocess.Popen([exe_path], cwd=install_dir, close_fds=True)
        elif auto_start_active:
            # Start lightweight background Hearthstone watcher immediately (no reboot needed!)
            subprocess.Popen(
                [exe_path, "--wait-for-hearthstone"],
                cwd=install_dir,
                creationflags=0x08000000 | 0x00000008,
                close_fds=True,
            )

    return exe_path


class InstallerGUI:
    BG_DARK = "#080d18"
    BG_CARD = "#111a2e"
    BG_INPUT = "#18243d"
    BORDER = "#243554"
    ACCENT = "#0284c7"
    ACCENT_HOV = "#0369a1"
    GREEN = "#059669"
    GREEN_HOV = "#10b981"
    TEXT = "#f8fafc"
    MUTED = "#94a3b8"

    def __init__(self):
        self.root = tk.Tk()
        self.root.title(f"{APP_NAME} Setup v{APP_VERSION}")
        self.root.resizable(False, False)
        self.root.configure(bg=self.BG_DARK)

        ico = os.path.join(_resource_dir(), "assets", "topstone.ico")
        if os.path.exists(ico):
            try:
                self.root.iconbitmap(ico)
            except Exception:
                pass

        self.dir_var = tk.StringVar(value=_default_install_dir())
        self.desktop_var = tk.BooleanVar(value=True)
        self.launch_var = tk.BooleanVar(value=True)
        self.advanced_open = False
        self.is_upgrade = os.path.exists(os.path.join(self.dir_var.get(), "Topstone.exe"))
        self.autostart_var = tk.BooleanVar(value=True)
        self.hs_path = _detect_hs_safe()
        self._logo_img = None

        self._build_ui()
        self._center_window(500, 412)

    def _center_window(self, w: int, h: int):
        self.root.update_idletasks()
        h = max(h, self.root.winfo_reqheight() + 8)
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _load_logo(self):
        png = os.path.join(_resource_dir(), "assets", "topstone_logo.png")
        if not os.path.exists(png):
            return None
        try:
            img = tk.PhotoImage(file=png)
            w = max(1, img.width())
            factor = max(1, round(w / 54))
            if factor > 1:
                img = img.subsample(factor, factor)
            return img
        except Exception:
            return None

    def _build_ui(self):
        # Top Brand Banner
        hero = tk.Frame(self.root, bg=self.BG_CARD, highlightbackground=self.BORDER, highlightthickness=1)
        hero.pack(fill="x", padx=20, pady=(18, 12))

        hero_in = tk.Frame(hero, bg=self.BG_CARD)
        hero_in.pack(fill="x", padx=16, pady=14)

        self._logo_img = self._load_logo()
        if self._logo_img is not None:
            tk.Label(hero_in, image=self._logo_img, bg=self.BG_CARD).pack(side="left", padx=(0, 14))

        title_col = tk.Frame(hero_in, bg=self.BG_CARD)
        title_col.pack(side="left", fill="x", expand=True)

        row_t = tk.Frame(title_col, bg=self.BG_CARD)
        row_t.pack(anchor="w")
        tk.Label(
            row_t,
            text="TOPSTONE",
            font=("Segoe UI", 16, "bold"),
            fg=self.TEXT,
            bg=self.BG_CARD,
        ).pack(side="left")

        ver_bg = "#064e3b" if self.is_upgrade else "#0c4a6e"
        ver_fg = "#6ee7b7" if self.is_upgrade else "#7dd3fc"
        ver_txt = f"  v{APP_VERSION} • UPDATE  " if self.is_upgrade else f"  v{APP_VERSION}  "
        tk.Label(
            row_t,
            text=ver_txt,
            font=("Segoe UI", 8, "bold"),
            fg=ver_fg,
            bg=ver_bg,
        ).pack(side="left", padx=(8, 0), pady=(2, 0))

        tk.Label(
            title_col,
            text="Zero-Overwolf Hearthstone Deck Tracker & Live Meta Companion",
            font=("Segoe UI", 9),
            fg=self.MUTED,
            bg=self.BG_CARD,
        ).pack(anchor="w", pady=(3, 0))

        # Auto-Detected Environment & 1-Click Summary Card
        info_card = tk.Frame(self.root, bg=self.BG_CARD, highlightbackground=self.BORDER, highlightthickness=1)
        info_card.pack(fill="x", padx=20, pady=(0, 10))
        info_in = tk.Frame(info_card, bg=self.BG_CARD)
        info_in.pack(fill="x", padx=14, pady=10)

        hs_text = f"✓  Hearthstone detected: {self.hs_path}" if self.hs_path else "ℹ  Hearthstone path will auto-configure on first launch"
        hs_color = "#4ade80" if self.hs_path else "#fbbf24"
        tk.Label(info_in, text=hs_text, font=("Segoe UI", 9, "bold"), fg=hs_color, bg=self.BG_CARD).pack(anchor="w")

        bullets = [
            "✓  1-Click Install — no administrator rights required",
            "✓  Auto-configures Power.log, Decks.log & Desktop shortcut",
            "✓  Preserves your settings & match stats on updates" if self.is_upgrade else "✓  Auto-updates cards, live meta & app in the background",
        ]
        for b in bullets:
            tk.Label(info_in, text=b, font=("Segoe UI", 9), fg="#cbd5e1", bg=self.BG_CARD).pack(anchor="w", pady=(3, 0))

        # Optional Auto-Launch with Hearthstone toggle right on the main card
        tk.Checkbutton(
            info_in,
            text="🚀  Auto-start Topstone when Hearthstone launches (Optional)",
            variable=self.autostart_var,
            font=("Segoe UI", 9, "bold"),
            fg="#7dd3fc",
            bg=self.BG_CARD,
            selectcolor=self.BG_INPUT,
            activebackground=self.BG_CARD,
            activeforeground="#bae6fd",
            cursor="hand2",
        ).pack(anchor="w", pady=(7, 0))

        # Collapsible Custom Options Link
        self.btn_adv = tk.Button(
            self.root,
            text="⚙  Custom Install Options ▸",
            font=("Segoe UI", 9, "bold"),
            fg="#7dd3fc",
            bg=self.BG_DARK,
            activebackground=self.BG_DARK,
            activeforeground="#bae6fd",
            relief="flat",
            bd=0,
            cursor="hand2",
            command=self._toggle_advanced,
        )
        self.btn_adv.pack(anchor="w", padx=20, pady=(0, 4))

        # Hidden Advanced Options Panel
        self.adv_frame = tk.Frame(self.root, bg=self.BG_CARD, highlightbackground=self.BORDER, highlightthickness=1)
        adv_in = tk.Frame(self.adv_frame, bg=self.BG_CARD)
        adv_in.pack(fill="x", padx=12, pady=8)

        tk.Label(adv_in, text="Install Folder:", font=("Segoe UI", 9, "bold"), fg="#cbd5e1", bg=self.BG_CARD).pack(anchor="w")
        path_row = tk.Frame(adv_in, bg=self.BG_CARD)
        path_row.pack(fill="x", pady=(3, 6))

        self.dir_entry = tk.Entry(
            path_row,
            textvariable=self.dir_var,
            font=("Segoe UI", 9),
            bg=self.BG_INPUT,
            fg=self.TEXT,
            insertbackground=self.TEXT,
            relief="flat",
        )
        self.dir_entry.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 6))

        tk.Button(
            path_row,
            text="Browse...",
            font=("Segoe UI", 9, "bold"),
            fg=self.TEXT,
            bg="#1e293b",
            activebackground="#334155",
            activeforeground=self.TEXT,
            relief="flat",
            padx=10,
            pady=3,
            cursor="hand2",
            command=self._browse_folder,
        ).pack(side="right")

        opts_row = tk.Frame(adv_in, bg=self.BG_CARD)
        opts_row.pack(fill="x")
        for txt, var in (
            ("Create Desktop shortcut", self.desktop_var),
            ("Launch Topstone after install", self.launch_var),
        ):
            tk.Checkbutton(
                opts_row,
                text=txt,
                variable=var,
                font=("Segoe UI", 9),
                fg="#e2e8f0",
                bg=self.BG_CARD,
                selectcolor=self.BG_INPUT,
                activebackground=self.BG_CARD,
                activeforeground="#e2e8f0",
            ).pack(side="left", padx=(0, 14))

        # Progress Status + Custom Smooth Progress Bar
        prog_hdr = tk.Frame(self.root, bg=self.BG_DARK)
        prog_hdr.pack(fill="x", padx=20, pady=(4, 4))
        self.status_var = tk.StringVar(
            value="Ready to update cleanly in 1 click." if self.is_upgrade else "Ready to install in 1 click."
        )
        self.pct_var = tk.StringVar(value="")
        tk.Label(prog_hdr, textvariable=self.status_var, font=("Segoe UI", 9, "bold"), fg="#93c5fd", bg=self.BG_DARK).pack(side="left")
        tk.Label(prog_hdr, textvariable=self.pct_var, font=("Segoe UI", 9, "bold"), fg="#4ade80", bg=self.BG_DARK).pack(side="right")

        self.pbar_canvas = tk.Canvas(self.root, height=10, bg="#18243d", highlightthickness=0)
        self.pbar_canvas.pack(fill="x", padx=20, pady=(0, 14))
        self._pbar_fill = self.pbar_canvas.create_rectangle(0, 0, 0, 10, fill="#10b981" if self.is_upgrade else "#38bdf8", width=0)

        # Primary 1-Click CTA Button
        cta_bg = self.GREEN if self.is_upgrade else self.ACCENT
        cta_hov = self.GREEN_HOV if self.is_upgrade else self.ACCENT_HOV
        cta_txt = f"⬆  Update & Launch Topstone (v{APP_VERSION})" if self.is_upgrade else "⬇  Install & Launch Topstone"
        self.btn_install = tk.Button(
            self.root,
            text=cta_txt,
            font=("Segoe UI", 11, "bold"),
            bg=cta_bg,
            fg="#ffffff",
            activebackground=cta_hov,
            activeforeground="#ffffff",
            relief="flat",
            cursor="hand2",
            command=self._start_install,
        )
        self.btn_install.pack(fill="x", padx=20, pady=(0, 16), ipady=9)

    def _toggle_advanced(self):
        self.advanced_open = not self.advanced_open
        if self.advanced_open:
            self.btn_adv.config(text="⚙  Custom Install Options ▾")
            self.adv_frame.pack(fill="x", padx=20, pady=(0, 8), after=self.btn_adv)
            self._center_window(500, 524)
        else:
            self.btn_adv.config(text="⚙  Custom Install Options ▸")
            self.adv_frame.pack_forget()
            self._center_window(500, 412)

    def _browse_folder(self):
        chosen = filedialog.askdirectory(initialdir=self.dir_var.get() or _default_install_dir(), title="Select Topstone Install Folder")
        if chosen:
            chosen = os.path.normpath(chosen)
            # If user selects a non-empty general folder (e.g. Downloads/Desktop) without Topstone.exe,
            # place Topstone inside a clean subfolder so uninstall never mixes with personal files.
            if (
                os.path.basename(chosen).lower() != APP_NAME.lower()
                and os.path.isdir(chosen)
                and not os.path.exists(os.path.join(chosen, "Topstone.exe"))
                and any(True for _ in os.scandir(chosen))
            ):
                chosen = os.path.join(chosen, APP_NAME)
            self.dir_var.set(chosen)

    def _set_progress(self, pct: int, msg: str):
        pct_clamped = max(0, min(100, int(pct)))
        w = max(1, self.pbar_canvas.winfo_width())
        self.pbar_canvas.coords(self._pbar_fill, 0, 0, int(w * pct_clamped / 100.0), 10)
        self.status_var.set(msg)
        self.pct_var.set(f"{pct_clamped}%")

    def _start_install(self):
        self.btn_install.config(state="disabled", text="Installing Topstone...")
        self.btn_adv.config(state="disabled")
        target_dir = self.dir_var.get().strip() or _default_install_dir()
        create_desk = self.desktop_var.get()
        launch_after = self.launch_var.get()
        auto_start_hs = self.autostart_var.get()

        def _on_prog(pct, msg):
            self.root.after(0, lambda p=pct, m=msg: self._set_progress(p, m))

        def _worker():
            try:
                perform_install(
                    target_dir,
                    create_desktop=create_desk,
                    launch_after=launch_after,
                    auto_start_with_hs=auto_start_hs,
                    on_progress=_on_prog,
                )
                self.root.after(700, self.root.destroy)
            except Exception as ex:
                self.root.after(0, lambda: (
                    messagebox.showerror("Installation Error", str(ex)),
                    self.btn_install.config(state="normal", text="Retry Installation"),
                    self.btn_adv.config(state="normal"),
                ))

        threading.Thread(target=_worker, daemon=True).start()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    args = sys.argv[1:]
    silent = any(arg.lower() in ("/s", "--silent", "-s") for arg in args)
    custom_dir = ""
    for i, a in enumerate(args):
        if a.lower() in ("--dir", "-d") and i + 1 < len(args):
            custom_dir = args[i + 1].strip()
        elif a.lower().startswith("--dir="):
            custom_dir = a.split("=", 1)[1].strip()
    target_dir = custom_dir or _default_install_dir()
    if silent:
        # Silent mode is used by the auto-updater: don't re-create a desktop shortcut the user deleted.
        is_update = os.path.exists(os.path.join(target_dir, "Topstone.exe"))
        desktop_lnk = os.path.join(os.path.expanduser("~"), "Desktop", f"{APP_NAME}.lnk")
        perform_install(
            target_dir,
            create_desktop=(not is_update) or os.path.exists(desktop_lnk),
            launch_after=True,
        )
    else:
        gui = InstallerGUI()
        if custom_dir:
            gui.dir_var.set(custom_dir)
        gui.run()
