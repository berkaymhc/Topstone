import argparse
import hashlib
import os
import shutil
import subprocess
import sys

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
    parser = argparse.ArgumentParser(description="Build Topstone and publish binaries to the public GitHub Releases page.")
    parser.add_argument("--repo", default=DEFAULT_GITHUB_REPO, help="Target GitHub repository (default: berkaymhc/Topstone)")
    parser.add_argument("--skip-build", action="store_true", help="Skip running scripts/build_exe.py")
    parser.add_argument("--notes-file", default="", help="Optional markdown release notes file (default: dist/release_notes_v<version>.md if present)")
    parser.add_argument("--allow-technical-notes", action="store_true", help="Allow technical details (log tags, card IDs, internal mechanics) in release notes")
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

    # Release notes: prefer --notes-file, then dist/release_notes_v<version>.md, else a generic template.
    # Keep undisclosed issues free of technical details (card names, log tags, exact root cause).
    notes_path = args.notes_file
    if not notes_path:
        candidate = os.path.join(ROOT_DIR, "dist", f"release_notes_{tag}.md")
        if os.path.exists(candidate):
            notes_path = candidate
    TECH_DETAIL_TERMS = ("power.log", "setaside", "hide_entity", "cardid", "card id", "start-of-game", "waveshaping", "dark gift")
    notes_body = None
    if notes_path and os.path.exists(notes_path):
        with open(notes_path, "r", encoding="utf-8") as nf:
            notes_body = nf.read()
        hits = [t for t in TECH_DETAIL_TERMS if t in notes_body.lower()]
        if hits and not args.allow_technical_notes:
            raise SystemExit(
                "Release notes contain technical details (" + ", ".join(hits) + "). "
                "Keep undisclosed details private or pass --allow-technical-notes."
            )
    else:
        template_path = os.path.join(ROOT_DIR, "scripts", "release_notes_template.md")
        template = ""
        if os.path.exists(template_path):
            with open(template_path, "r", encoding="utf-8") as tf:
                template = tf.read()
        notes_body = template.replace("{version}", tag)
        print(f"[notes] No release notes file found for {tag}; using generic template.")
    if notes_body is None:
        notes_body = f"## Topstone {tag}\n"

    rel_cmd = [gh, "release", "create", tag, setup_exe, portable_zip, sums_path, "--repo", args.repo, "--title", f"Topstone {tag}"]
    rel_cmd += ["--notes", notes_body]
    if args.draft:
        rel_cmd += ["--draft"]

    run(rel_cmd, cwd=ROOT_DIR)
    print(f"Published {tag} to https://github.com/{args.repo}/releases/tag/{tag}")


if __name__ == "__main__":
    main()
