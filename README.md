# Topstone — Hearthstone Deck Tracker that tells you *what can happen next*

<p align="center">
  <img src="assets/topstone_logo.png" alt="Topstone" width="140" />
</p>

<p align="center">
  <a href="https://github.com/berkaymhc/Topstone-Releases/releases/latest"><b>⬇️ Download for Windows (v1.4.11)</b></a> ·
  <a href="#-why-topstone">Why Topstone</a> ·
  <a href="#-features">Features</a> ·
  <a href="#-privacy--telemetry">Privacy</a> ·
  <a href="https://github.com/berkaymhc/Topstone-Releases/discussions">💬 Community</a>
</p>

Topstone is a free, open-source Hearthstone companion for Windows. It is a **single lightweight app — no Overwolf, no ads, no account** — that reads only the official Hearthstone log files. Beyond counting your deck, it answers the questions you actually ask mid-game: *Which card should I Discover? What can Rewind give me right now? Is King Llane in my deck? Did Waveshaping put that card at the bottom?*

![Topstone in game: opponent panel on the left, deck tracker on the right](assets/screenshots/in-game-hud.jpg)

---

## ✨ Why Topstone

| | |
|---|---|
| 🪶 **Standalone & ad-free** | One small Windows app. No Overwolf, no in-game ads, no login. Hides itself in the Collection, Shop and other menus. |
| 🛡️ **Passive by design** | Reads only Blizzard's local log files (`Power.log`, `Decks.log`, `LoadingScreen.log`). Never reads game memory, never injects code, never changes game files — and it has no plugin system that could run third-party code. |
| 🆓 **No paywall** | Mulligan guide, matchup stats, community meta, replays and the craft advisor are all free and unlimited — no premium tier, no weekly limits. |
| 🎯 **Pools with real odds** | Hover a card and see exactly what it can produce *in this game*, with probabilities — Discover choices, resurrect pools, spells you've cast, minions that died, cards you discarded, cards your opponent played. |
| 🧠 **Knows the tricky cards** | Cards put on the bottom of your deck, cards your opponent hides in your deck, created cards and their draw odds, Shatter halves, Assemble, C'Thun pieces, Starship, Herald, Corpses and more. |
| 🌍 **Community meta, not a paywall** | Live Standard & Wild tier lists from anonymous community games, similar lists merged into one archetype, filters for period, class, games, winrate and missing dust — all free. |
| 🔄 **Always current** | New cards, balance patches and updated card pictures sync automatically; app updates are verified with SHA-256 checksums before install. |
| 🗣️ **15 languages** | All Hearthstone client languages, detected automatically — including a complete Turkish translation. |

---

## 🎮 Features

### Mulligan guide — free and unlimited
Every opening hand shows **Kept %** and **Impact** badges for each card, adjusted to your opponent's class and whether you're on the coin, plus a full mulligan overview for your deck. No weekly limits, no subscription.

### Discover & Choose One advisor
Every Discover / Choose One / Assemble choice gets a score and a label (**Best pick**, Alternative, Low priority) based on your deck, your mana this turn and the matchup. Hover a choice to see which cards in your deck it can draw, with odds — hold **CTRL** to lock the list and preview each card.

![Discover advisor with Best Pick score and draw pool](assets/screenshots/discover-advisor.jpg)

### Game-history pools (hover any card)
Topstone remembers what happened this game, so cards that depend on it show their real pool:

- **Spells you've cast** — Rewind, Zul'jin, Jace, Rommath, Magister Dawngrasp, Galactic Projection Orb, Grey Sage Parrot, Archmage Vargoth… (Discover odds, per-school / per-cost odds, "this turn" filters)
- **Minions that died** — resurrect, Deathrattle and Reborn pools, Tomb Lurker, Body Wrapper, Raza, Charity, Revenge of the Wild…
- **Cards you played / discarded** — Shudderwock, Archimonde, Ra-den, Velen, Tess, Return Policy, Cho'gall, Soulwarden, Cruel Dinomancer…
- **Your opponent's cards** — Mixtape and friends.
- **Random card in your hand** — which of your hand cards an effect can hit.

### Deck tracker that keeps up
- Live draw probability for every card, counting **created cards** shuffled into your deck.
- **Bottom-of-deck tracking**: cards put on the bottom (e.g. Waveshaping) are marked ⤓ and excluded from your next-draw odds.
- **Cards your opponent hides in your deck** (King Llane, Weasel Tunneler, Excavated Evil) appear in your list with their draw odds.
- In-hand **tutor glow** and deck-synergy highlights for the current set.
- **Counter pack** that only appears when your deck cares: Corpses, spells cast, friendly minions died, Herald, armor gained, healing — plus C'Thun, Rafaam, Starship and Companion counters.
- Persistent deck winrates that survive deck renames, Duos & Tavern Brawl support.

### Opponent tracking
- Played cards, revealed and **created cards in hand** (with the turn they arrived and who created them), The Coin, overdrawn/burned cards.
- **Secret helper**: remaining possible Secrets, ruled out automatically as you act.
- **Shatter** halves auto-revealed, Quest rewards, next-turn threat alerts (AOE, burst, removal).
- **Rematch notes**: your record against a player and your own private scout notes — stored only on your PC.

### Web portal (local, `http://127.0.0.1:5878`)
- **Replays** — your last 100 games turn by turn; share a replay as a link-free file with all names removed.
- **Stats** — winrate, streaks, Going First vs Coin, class matchup matrix, rivals and full history (including games played while Topstone was closed).
- **Live Meta** — community tier lists with archetype merging, deck codes in one click, missing-dust filter.
- **Collection & craft advisor** — exact missing cards and dust for any deck code or meta deck; **pack advisor** for which set to open.
- **OBS Studio** — transparent stream overlays with 5 themes and one-click Browser Source URL.

---

## 💬 Community
Questions, ideas and screenshots: **[GitHub Discussions](https://github.com/berkaymhc/Topstone-Releases/discussions)** (English or Turkish). Bugs: **[Issues](https://github.com/berkaymhc/Topstone-Releases/issues)**.

---

## 🚀 Installation

1. Download **`Topstone-Setup-v1.4.11.exe`** (installer) or **`Topstone-v1.4.11-win64-portable.zip`** from **[Releases](https://github.com/berkaymhc/Topstone-Releases/releases/latest)**.
2. Run it. Your Hearthstone folder, `log.config` and language are set up automatically.
3. Start Hearthstone. Settings, Stats, Replays, OBS and updates are in the tray icon and the HUD header.

> **Windows SmartScreen:** Topstone is not code-signed yet, so Windows may say *"Windows protected your PC"*. Click **More info → Run anyway**. Every release lists SHA-256 checksums in `SHA256SUMS.txt`.

### Run from source (developers)
Requirements: Windows 10/11, Python 3.10+
```powershell
pip install -r requirements.txt
cp config.example.json config.json
python main.py
```
Build the `.exe`, portable ZIP and installer: `python scripts/build_exe.py` ·
Tests (standard library only): `python -m unittest discover -s tests -v` ·
Publish: `python scripts/publish_release.py` (uploads `SHA256SUMS.txt`; the in-app updater refuses unverified files).

---

## 📁 Project Structure

```text
deck-tracker/
├── assets/                  # Icon, logo, README screenshots
├── locales/                 # 15 Battle.net locale dictionaries
├── scripts/                 # PyInstaller build, installer, release publisher
├── src/
│   ├── cards/               # Card database, image cache, render refresh after patches, deckstrings
│   ├── engine/              # GameState, card pools & synergy, stats, replays, telemetry, threats
│   ├── meta/                # Mulligan advisor, archetype predictor, live meta client
│   ├── overlay/             # PySide6 transparent HUD & system tray
│   ├── parsers/             # Power.log / Decks.log / LoadingScreen.log parsers & tailer
│   ├── server/              # Local HTTP/SSE server (/stats, /replays, /obs, API)
│   └── utils/               # Paths, updater, atomic saves, config, i18n, error log
├── web/                     # Stats/meta/craft portal, replay viewer, OBS pages
├── cloudflare-worker/       # Community telemetry & live meta backend (Cloudflare Worker + D1)
└── main.py                  # Entry point
```

---

## 🔒 Privacy & Telemetry

Topstone sends **anonymous match summaries** to a Cloudflare Worker to power the community Live Meta. It is **on by default** and can be turned off at any time (Settings → *Share anonymous match summaries*, or the toggle in `/stats`). When it is off, nothing is sent.

**Sent per finished Standard/Wild game:** format and mode, your class, the opponent's class and detected archetype, your deck list and signature, win/loss, turn count, whether you had the coin, app version, a random install ID (not tied to your Battle.net account) and a salted hash of the game seed (to avoid counting a game twice).

**Never sent:** BattleTags or player names, opponent names, account IDs, file paths, chat, screenshots or anything else from your PC.

**On the server:** games are kept for 60 days; only aggregated deck statistics are public. Your IP is used only in a daily-changing hashed form for rate limiting.

Everything else (history, replays, collection, notes) stays on your PC in `%LOCALAPPDATA%\Topstone`.

## 🛡️ Blizzard Terms of Service
1. No memory reading, no DLL injection — Topstone never touches the Hearthstone process.
2. Never modifies game files.
3. Reads only the official local text logs written by the Hearthstone client.

---

## 📄 License & Code Signing
GNU General Public License v3.0 (GPL-3.0) — see [LICENSE](LICENSE).
Hearthstone® is a registered trademark of Blizzard Entertainment, Inc. Topstone is an independent fan project and is not affiliated with or endorsed by Blizzard.

### Code Signing Policy
Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).
- **Committers & Reviewers:** [Berkay Muhcu](https://github.com/berkaymhc) (sole maintainer).
- **Privacy Policy:** Topstone collects only anonymous match statistics (toggleable in Settings, no BattleTags/account IDs/file paths); see the [Privacy & Telemetry](#-privacy--telemetry) section above.
- **Build Integrity:** Release binaries are built on GitHub-hosted `windows-latest` runners via [.github/workflows/release-build.yml](.github/workflows/release-build.yml).
