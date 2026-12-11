# Topstone — Next-Generation Hearthstone Deck Tracker & Live Meta Companion

![Topstone Banner](assets/topstone_logo.png)

Topstone is an open-source, **Memory-Injection-Free / Zero-Overwolf** Hearthstone companion powered purely by Blizzard's official local game logs (`Power.log`, `Decks.log`, `LoadingScreen.log`). It combines a **Direct-to-Game Transparent HUD**, **Interactive Match Replay Viewer**, **Personal Analytics & Meta Explorer**, **Collection & Arcane Dust Craft Advisor**, and **OBS Streamer Studio** in one lightweight Windows app.

> **Quick Install & Automatic Updates:** Download **`Topstone-Setup-v1.4.9.exe`** (1-Click Installer) or **`Topstone-v1.4.9-win64-portable.zip`** from [GitHub Releases](https://github.com/berkaymhc/Topstone-Releases/releases/latest) — no Python or third-party launcher required. New Hearthstone cards & balance patches (`HearthstoneJSON`), live meta archetypes (`GitHub Raw`), and app updates (`AutoUpdater`) sync automatically from inside the app.

---

## 🌟 Key Features

### 1. Direct-to-Game Transparent HUD
- **On-Screen Mulligan & Discover Assistant:** Displays live `Kept%` and `Impact` badges directly above opening-hand cards (including playable Hero Cards), a full `Deck mulligan overview` sidebar, and dynamic Discover / Choose One scoring with live **hover-to-deck synergy & draw-pool previews** + **`CTRL`-Lock Pool Inspection** (hold `CTRL` to inspect individual cards inside any draw/resurrect/deathrattle pool).
- **Interactive Opponent Secret Helper (`?` Badge):** Automatically tracks active opponent Secrets (filtering out Paladin Auras, Quests, Sigils, and Objectives), eliminates ruled-out secrets as you play, and lets you hover for full card art or click to manually cross out candidates.
- **Opponent Hand, Shatter & Quest Reward Tracking:**
  - **The Coin (`🪙`):** Tracks the opponent's Coin slot directly on their hand.
  - **Shatter Split & Re-Combine Tracking:** Tracks opponent Shattered halves, auto-reveals the sibling half when one half is played, and reveals the exact combined base card when two halves re-combine in hand.
  - **Quest Rewards & Deterministic Created Cards:** Automatically reveals Standard Quest rewards (including *Sol'etos, Cycle's Rebirth*) and deterministically generated cards with real card art, mana cost, and hover previews, while unknown generated cards show their creator's portrait.
  - **Pack Drop Rates HUD (Optional):** Clean, read-only official Blizzard pack drop probabilities (`Normal` / `Golden` / `Sig. Golden`) on the Open Packs screen (toggleable in Settings).
  - **Smart Auto-Hide & System Tray:** Automatically hides in Collection, Shop, and *Darkmoon Faire Treasures* (`LUCKY_DRAW`) screens, with full one-click control from the Windows System Tray.
- **5 Desktop Overlay Themes:** Switch live in Settings between `Midnight Slate`, `Parchment Gold`, `Emerald Dream`, `Crimson Blood`, and `Tournament Minimal`.
- **Next-Turn Opponent Threat Alerts (`OpponentThreatAdvisor`):** Predicts playable opponent AOE, removal, and burst threats for their upcoming mana turn based on live card costs, predicted archetype, and spent copies.

### 2. Match Replays, Personal Analytics, Meta & Collection Portal (Web UI)
Topstone automatically runs a local HTTP/SSE server (`http://127.0.0.1:5878`), accessible directly from the HUD or System Tray:
- **Interactive Turn-by-Turn Replay Viewer (`/replays`):** Automatically records your last 100 matches with full board/hand/hero/weapon/mana snapshots, `1x/2x/4x` playback, turn-jump scrubber, keyboard shortcuts, and JSON Import/Export for sharing.
- **Personal Stats, Rivals/Nemesis & Offline Match Backfill (`/stats`):** Overall winrate, current/best win streak, **Going First vs. The Coin** breakdown, 11-class Matchup Matrix, paginated Match History & Rivals/Nemesis table with **100% local Personal Scout Notes** (shown in-game on rematch), and automatic **Offline Match Backfill** that imports matches played while Topstone was closed.
- **Live Meta Explorer (`/stats`):** Standard & Wild tier lists synced from GitHub with one-click `🔄 Sync Meta`.
- **Collection & Arcane Dust Craft Advisor (`/stats` → `💎 Collection & Craft`):** Automatically infers owned cards from your Hearthstone decks (`Decks.log`) plus manual edits, and calculates exact missing cards and **Arcane Dust** craft cost for any Deckstring (`AAEBA...`) or meta archetype.

### 3. OBS Streamer Studio (`/obs` & `/obs-studio`)
- **Live OBS Studio Configurator (`/obs-studio`):** Configure single-panel (`deck` / `opponent`) or dual-panel (`both`) transparent overlays, 5 OBS themes, scale, compact mode, custom streamer badge, and auto-hide outside matches, then copy your OBS Browser Source URL with one click.

### 4. Multi-Language Support (15 Battle.net Locales), Mechanics & Privacy-First Telemetry
- **15 Battle.net Locales:** Full localization across `enUS` (default), `enGB`, `deDE`, `esES`, `esMX`, `frFR`, `itIT`, `jaJP`, `koKR`, `plPL`, `ptBR`, `ruRU`, `thTH`, `zhCN`, and `zhTW` with automatic client language detection.
- **Mechanic & Pool Counters:** C'Thun, Rafaam, Starship, Deathrattle/Resurrect/Reborn pools, live draw probabilities, and content-hashed (SHA-256) persistent deck winrates that survive deck renames.
- **Anonymous Community Telemetry:** Privacy-first anonymous deck/winrate summaries (never collects BattleTags or local file paths; on by default, toggle OFF anytime in Settings or `/stats`; see [Privacy](#-privacy--telemetry)).

---

## 🚀 Installation

### Option A — One-Click Windows Installer (Recommended)
1. Download **`Topstone-Setup-v1.4.9.exe`** from the [Releases](https://github.com/berkaymhc/Topstone-Releases/releases/latest) page and run it.
2. Launch **Topstone** from your Desktop or Start Menu — your Hearthstone path, `log.config`, and language are configured automatically.
3. Use the Windows **System Tray** icon to open Settings, Replays, Stats/Craft, OBS Studio, or check for 1-click in-app updates.

### Option B — Run from Source (Developers)
- **Requirements:** Windows 10/11, Python 3.10+
```powershell
pip install -r requirements.txt
cp config.example.json config.json
python main.py
```
To build your own Windows `.exe`, Portable ZIP, and Setup installer:
```powershell
python scripts/build_exe.py
```
Run the regression tests (standard library only):
```powershell
python -m unittest discover -s tests -v
```
Releases are published with `python scripts/publish_release.py`, which also uploads `SHA256SUMS.txt`; the in-app updater refuses to install any asset whose checksum is missing or does not match.

---

## 📁 Project Structure

```text
deck-tracker/
├── assets/                  # Application icon (.ico) and branding assets
├── locales/                 # 15 Battle.net locale i18n JSON dictionaries
├── scripts/                 # PyInstaller builder (build_exe.py) and 1-click GUI installer
├── src/
│   ├── cards/               # HearthstoneJSON card DB, render/tile image cache & deckstring parser
│   ├── engine/              # GameState, ReplayRecorder, StatsManager, CollectionManager, Synergy, ThreatAdvisor
│   ├── meta/                # MulliganAdvisor and ArchetypePredictor (Standard/Wild live sync)
│   ├── overlay/             # Transparent PySide6 Direct-HUD & Windows System Tray
│   ├── parsers/             # Power.log, Decks.log, LoadingScreen.log tailer & parsers
│   ├── server/              # Local HTTP/SSE server (/obs, /obs-studio, /replays, /stats & API)
│   └── utils/               # Single-instance guard, AutoUpdater, log.config & i18n helpers
├── web/                     # Live Web HUD, Replay Viewer, Analytics/Craft Portal & OBS Studio
├── config.example.json      # Configuration template
├── main.py                  # Application entry point
└── requirements.txt         # Python dependencies
```

---

## 🔒 Privacy & Telemetry

Topstone sends **anonymous match summaries** to a Cloudflare Worker to power the community Live Meta tier list. It is **on by default** and can be turned off at any time (Settings → *Share anonymous match summaries*, or the toggle in `/stats`). When it is off, nothing is sent.

**What is sent per finished Standard/Wild match:** game format and mode, your class, the opponent's class and detected archetype, the deck's card list and signature, win/loss, turn count, whether you had the coin, the app version, a random install ID generated on first launch (not tied to your Battle.net account), and a hash of the game seed used to avoid counting the same match twice.

**What is never sent:** BattleTags or player names, opponent names, account IDs, file paths, chat, screenshots or anything from your PC outside the match summary.

**On the server:** matches are kept for 60 days and only aggregated deck statistics are served publicly. Your IP address is used, in hashed form that changes daily, only to rate-limit abuse; it is not stored in plain form.

All other data (match history, replays, collection, notes) stays on your computer in `%LOCALAPPDATA%\Topstone`.

## 🛡️ Blizzard Terms of Service Compliance
Topstone strictly complies with Blizzard's third-party tool guidelines:
1. **Zero memory reading or DLL injection** — never touches Hearthstone's process memory.
2. **Never modifies game files.**
3. Reads only Blizzard's official local text logs (`Power.log`, `Decks.log`, `LoadingScreen.log`) written by the Hearthstone client.

---

## 📄 License
This project is licensed under the **GNU General Public License v3.0 (GPL-3.0)** — see the [LICENSE](LICENSE) file for details.
Hearthstone is a registered trademark of Blizzard Entertainment, Inc.
