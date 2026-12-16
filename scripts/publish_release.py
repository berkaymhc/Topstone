import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

from src.utils.updater import APP_VERSION, CHECKSUMS_ASSET, DEFAULT_GITHUB_REPO


def run(cmd, cwd=None):
    print(">", " ".join(cmd))
    res = subprocess.run(cmd, cwd=cwd)
    if res.returncode != 0:
        sys.exit(res.returncode)


def find_gh() -> str:
    for cand in (shutil.which("gh"), r"C:\Program Files\GitHub CLI\gh.exe"):
        if cand and os.path.exists(cand):
            return cand
    raise RuntimeError("GitHub CLI (gh) not found.")


def main():
    parser = argparse.ArgumentParser(description="Build Topstone and publish binaries to the public Releases repo (without exposing source code).")
    parser.add_argument("--repo", default=DEFAULT_GITHUB_REPO, help="Target releases repository (default: berkaymhc/Topstone-Releases)")
    parser.add_argument("--skip-build", action="store_true", help="Skip running scripts/build_exe.py")
    parser.add_argument("--notes-file", default="", help="Optional markdown release notes file")
    parser.add_argument("--draft", action="store_true", help="Publish as draft release")
    args = parser.parse_args()

    if not args.skip_build:
        run([sys.executable, os.path.join(ROOT_DIR, "scripts", "build_exe.py")], cwd=ROOT_DIR)

    tag = f"v{APP_VERSION}"
    setup_exe = os.path.join(ROOT_DIR, "dist", f"Topstone-Setup-{tag}.exe")
    portable_zip = os.path.join(ROOT_DIR, "dist", f"Topstone-{tag}-win64-portable.zip")
    for p in (setup_exe, portable_zip):
        if not os.path.exists(p):
            raise FileNotFoundError(f"Expected build output missing: {p}")

    # SHA-256 checksums: the in-app updater refuses to run any asset that is not listed here.
    sums_path = os.path.join(ROOT_DIR, "dist", CHECKSUMS_ASSET)
    with open(sums_path, "w", encoding="utf-8", newline="\n") as sf:
        for p in (setup_exe, portable_zip):
            h = hashlib.sha256()
            with open(p, "rb") as bf:
                for chunk in iter(lambda: bf.read(1024 * 1024), b""):
                    h.update(chunk)
            sf.write(f"{h.hexdigest()}  {os.path.basename(p)}\n")
            print(f"[SHA256] {h.hexdigest()}  {os.path.basename(p)}")

    gh = find_gh()

    # Sync public README/LICENSE/data/meta_archetypes.json & assets to releases repo (no source code!)
    with tempfile.TemporaryDirectory() as td:
        run(["git", "clone", "--depth", "1", f"https://github.com/{args.repo}.git", td])
        os.makedirs(os.path.join(td, "data"), exist_ok=True)
        os.makedirs(os.path.join(td, "assets"), exist_ok=True)
        for rel_src, rel_dst in (
            ("README.md", "README.md"),
            ("LICENSE", "LICENSE"),
            ("data/meta_archetypes.json", "data/meta_archetypes.json"),
            ("assets/topstone_logo.png", "assets/topstone_logo.png"),
        ):
            src = os.path.join(ROOT_DIR, *rel_src.split("/"))
            dst = os.path.join(td, *rel_dst.split("/"))
            if os.path.exists(src):
                shutil.copy2(src, dst)
        screenshots_src = os.path.join(ROOT_DIR, "assets", "screenshots")
        if os.path.isdir(screenshots_src):
            screenshots_dst = os.path.join(td, "assets", "screenshots")
            os.makedirs(screenshots_dst, exist_ok=True)
            for fn in os.listdir(screenshots_src):
                if fn.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                    shutil.copy2(os.path.join(screenshots_src, fn), os.path.join(screenshots_dst, fn))
        status = subprocess.check_output(["git", "status", "--porcelain"], cwd=td).decode("utf-8").strip()
        if status:
            run(["git", "add", "README.md", "LICENSE", "data/", "assets/"], cwd=td)
            run(["git", "commit", "-m", f"chore(release): sync README, license, meta archetypes and assets for {tag}"], cwd=td)
            run(["git", "push", "origin", "main"], cwd=td)

    rel_cmd = [gh, "release", "create", tag, setup_exe, portable_zip, sums_path, "--repo", args.repo, "--title", f"Topstone {tag}"]
    if args.notes_file and os.path.exists(args.notes_file):
        rel_cmd += ["--notes-file", args.notes_file]
    else:
        rel_cmd += ["--generate-notes"]
    if args.draft:
        rel_cmd += ["--draft"]

    run(rel_cmd, cwd=ROOT_DIR)
    print(f"Published {tag} to https://github.com/{args.repo}/releases/tag/{tag}")


if __name__ == "__main__":
    main()
