import os

search_paths = [
    r"C:\Users\berka\AppData\Local\Blizzard\Hearthstone",
    r"C:\Users\berka\AppData\LocalLow\Blizzard\Hearthstone",
    r"C:\Users\berka\AppData\Roaming\Blizzard",
    r"d:\Hearthstone\Logs"
]

print("Searching for files with 'quest' in AppData and Hearthstone directories...")
for base in search_paths:
    if os.path.exists(base):
        for root, dirs, files in os.walk(base):
            for f in files:
                fpath = os.path.join(root, f)
                try:
                    sz = os.path.getsize(fpath)
                    if 0 < sz < 5000000:
                        with open(fpath, "r", encoding="utf-8", errors="ignore") as fp:
                            c = fp.read()
                            if "quest" in c.lower():
                                # check if it contains actual quest texts (e.g. Daily, Weekly, Play, Win)
                                if any(k in c.lower() for k in ["daily quest", "weekly quest", "questpool", "quest_"]):
                                    print(f"Candidate file: {fpath} (size={sz})")
                except Exception:
                    pass
print("Search complete.")
