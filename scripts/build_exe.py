import argparse
import os
import shutil
import struct
import subprocess
import sys
import zipfile

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_DIR)

from src.utils.updater import APP_VERSION

CLEAN_SEED_FILES = [
    "cards_all.json",
    "meta_archetypes.json",
    "coin_icon.png",
]


def ensure_ico_from_png(png_path: str, ico_path: str) -> str:
    """Generates a multi-size Windows .ico directly from topstone_logo.png using PySide6 QImage."""
    if not os.path.exists(png_path):
        return ""
    from PySide6.QtCore import QBuffer, QIODevice, Qt
    from PySide6.QtGui import QImage

    src = QImage(png_path)
    if src.isNull():
        return ""

    sizes = [16, 32, 48, 64, 128, 256]
    png_blobs = []
    for sz in sizes:
        scaled = src.scaled(sz, sz, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        scaled.save(buf, "PNG")
        png_blobs.append((sz, bytes(buf.data())))
        buf.close()

    # Write Vista+ PNG-compressed ICO container
    header = struct.pack("<HHH", 0, 1, len(png_blobs))
    offset = 6 + 16 * len(png_blobs)
    entries = []
    data_chunks = []
    for sz, blob in png_blobs:
        dim = 0 if sz >= 256 else sz
        entries.append(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(blob), offset))
        data_chunks.append(blob)
        offset += len(blob)

    os.makedirs(os.path.dirname(ico_path), exist_ok=True)
    with open(ico_path, "wb") as f:
        f.write(header)
        for e in entries:
            f.write(e)
        for d in data_chunks:
            f.write(d)
    print(f"[Build] Generated icon: {ico_path}")
    return ico_path


def prepare_clean_data(staging_dir: str) -> str:
    """Stages only clean static data (no personal config/stats/logs/cache_images)."""
    if os.path.exists(staging_dir):
        shutil.rmtree(staging_dir)
    os.makedirs(staging_dir, exist_ok=True)
    src_data = os.path.join(BASE_DIR, "data")
    for fname in CLEAN_SEED_FILES:
        src = os.path.join(src_data, fname)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(staging_dir, fname))
            print(f"[Build] Staged clean seed: {fname}")
    return staging_dir


def zip_directory(src_dir: str, zip_path: str) -> None:
    os.makedirs(os.path.dirname(zip_path), exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for root, _, files in os.walk(src_dir):
            for fn in files:
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, src_dir)
                zf.write(full, rel)


def build(build_installer: bool = True):
    os.chdir(BASE_DIR)
    print(f"=== Building Topstone v{APP_VERSION} (Windows x64) ===")

    png_logo = os.path.join(BASE_DIR, "assets", "topstone_logo.png")
    ico_path = os.path.join(BASE_DIR, "assets", "topstone.ico")
    ensure_ico_from_png(png_logo, ico_path)

    staging_data = prepare_clean_data(os.path.join(BASE_DIR, "build", "staging_data"))

    staging_dist = os.path.join(BASE_DIR, "build", "staging_dist")
    shutil.rmtree(staging_dist, ignore_errors=True)
    os.makedirs(staging_dist, exist_ok=True)

    # 1. Build Main Topstone App (--onedir) into isolated staging_dist so open Explorer handles on dist/Topstone don't fail COLLECT
    app_cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconsole",
        "--noconfirm",
        f"--distpath={staging_dist}",
        "--name=Topstone",
        "--clean",
        "--onedir",
        "--exclude-module=tkinter",
        "--collect-submodules=src",
        f"--add-data={os.path.join(BASE_DIR, 'assets')};assets",
        f"--add-data={staging_data};data",
        f"--add-data={os.path.join(BASE_DIR, 'locales')};locales",
        f"--add-data={os.path.join(BASE_DIR, 'web')};web",
        f"--add-data={os.path.join(BASE_DIR, 'config.example.json')};.",
        os.path.join(BASE_DIR, "main.py"),
    ]
    if os.path.exists(ico_path):
        app_cmd.insert(5, f"--icon={ico_path}")

    print("[Build] Running PyInstaller for Topstone.exe...")
    subprocess.run(app_cmd, check=True)

    staged_app_dir = os.path.join(staging_dist, "Topstone")
    dist_app_dir = os.path.join(BASE_DIR, "dist", "Topstone")
    os.makedirs(dist_app_dir, exist_ok=True)
    try:
        for item in os.listdir(dist_app_dir):
            p = os.path.join(dist_app_dir, item)
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                try:
                    os.remove(p)
                except OSError:
                    pass
        shutil.copytree(staged_app_dir, dist_app_dir, dirs_exist_ok=True)
    except (PermissionError, shutil.Error, OSError):
        print("[Build] Note: dist/Topstone is currently running; packaging portable ZIP & Setup from fresh staging build.")
    portable_zip = os.path.join(BASE_DIR, "dist", f"Topstone-v{APP_VERSION}-win64-portable.zip")
    print(f"[Build] Packaging portable ZIP: {portable_zip}")
    zip_directory(staged_app_dir, portable_zip)

    if not build_installer:
        print("[Build] Done (--no-installer specified).")
        return

    # 2. Build One-Click Installer (Topstone-Setup-vX.Y.Z.exe)
    payload_zip = os.path.join(BASE_DIR, "build", "Topstone_payload.zip")
    shutil.copy2(portable_zip, payload_zip)

    setup_name = f"Topstone-Setup-v{APP_VERSION}"
    setup_cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconsole",
        "--noconfirm",
        f"--name={setup_name}",
        "--clean",
        "--onefile",
        "--exclude-module=PySide6",
        "--hidden-import=src.utils.paths",
        "--hidden-import=src.utils.autostart",
        f"--paths={BASE_DIR}",
        f"--add-data={payload_zip};.",
        f"--add-data={os.path.join(BASE_DIR, 'assets')};assets",
        os.path.join(BASE_DIR, "scripts", "installer_app.py"),
    ]
    if os.path.exists(ico_path):
        setup_cmd.insert(5, f"--icon={ico_path}")

    print(f"[Build] Running PyInstaller for {setup_name}.exe...")
    subprocess.run(setup_cmd, check=True)

    print("\n=== BUILD SUCCESSFUL ===")
    print(f"  1) Portable Folder : {os.path.join(dist_app_dir, 'Topstone.exe')}")
    print(f"  2) Portable ZIP    : {portable_zip}")
    print(f"  3) 1-Click Setup   : {os.path.join(BASE_DIR, 'dist', setup_name + '.exe')}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-installer", action="store_true", help="Skip building Topstone-Setup.exe")
    args = parser.parse_args()
    build(build_installer=not args.no_installer)
