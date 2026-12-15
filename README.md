# Topstone — Hearthstone Deck Tracker that tells you *what can happen next*

<p align="center">
  <img src="assets/topstone_logo.png" alt="Topstone" width="140" />
</p>

<p align="center">
  <b>Free · Open Source (GPL-3.0) · No Overwolf · No ads · No account · 15 languages</b><br/>
  <a href="https://github.com/berkaymhc/Topstone">📦 Source Code</a> ·
  <a href="https://github.com/berkaymhc/Topstone-Releases/discussions">💬 Community</a>
</p>

> ### ⬇️ Download v1.4.11 for Windows
> - **[Topstone-Setup-v1.4.11.exe](https://github.com/berkaymhc/Topstone-Releases/releases/latest)** — 1-click installer (recommended)
> - **[Topstone-v1.4.11-win64-portable.zip](https://github.com/berkaymhc/Topstone-Releases/releases/latest)** — portable, no install
>
> Topstone updates itself; every update is checked against `SHA256SUMS.txt` before it is installed.
> **Code signing:** Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/). *(Until code signing is active on releases, Windows SmartScreen may show "Windows protected your PC" → click **More info → Run anyway**.)*

![Topstone in game: opponent panel on the left, deck tracker on the right](assets/screenshots/in-game-hud.jpg)

---

## ✨ Why Topstone

- 🆓 **No paywall** — mulligan guide, matchup stats, community meta, replays and craft advisor are all free and unlimited. No premium tier, no weekly limits.
- 🪶 **Standalone & ad-free** — one small Windows app. No Overwolf, no in-game ads, no login.
- 🛡️ **Passive and safe** — reads only Hearthstone's own log files. Never reads game memory, never injects code, never changes game files, and has no plugin system that could run third-party code.
- 🎯 **Pools with real odds** — hover a card to see exactly what it can give you *in this game*: Discover choices, resurrect pools, spells you've cast, minions that died, cards you discarded, cards your opponent played.
- 🧠 **Knows the tricky cards** — cards put on the bottom of your deck, cards your opponent hides in your deck (King Llane), created cards and their draw odds, Shatter, Assemble, C'Thun, Starship, Herald, Corpses…
- 🌍 **Free community meta** — live Standard & Wild tier lists from anonymous community games, deck codes in one click, missing-dust filter.
- 🔄 **Always up to date** — new cards, balance patches and refreshed card pictures sync automatically.

---

## 🎮 Features

### Mulligan guide — free and unlimited
Every opening hand shows **Kept %** and **Impact** badges for each card, adjusted to your opponent's class and whether you're on the coin. No weekly limits, no subscription.

### Discover & Choose One advisor
Every Discover / Choose One / Assemble choice gets a score and a label (**Best pick**, Alternative, Low priority) based on your deck, your mana and the matchup. Hover a choice to see what it can draw from your deck — hold **CTRL** to lock the list and preview each card.

![Discover advisor with Best Pick score and draw pool](assets/screenshots/discover-advisor.jpg)

### Hover any card for its pool
- **Spells you've cast** — Rewind, Zul'jin, Jace, Rommath, Dawngrasp, Galactic Projection Orb…
- **Minions that died** — resurrect, Deathrattle and Reborn pools, Tomb Lurker, Raza, Charity…
- **Cards you played or discarded** — Shudderwock, Archimonde, Ra-den, Tess, Cho'gall, Soulwarden…
- **Your opponent's cards** — Mixtape · **Random card in your hand** — what an effect can hit.

### Deck tracker
- Live draw odds for every card, including **created cards** shuffled into your deck.
- **Bottom-of-deck** cards (e.g. Waveshaping) marked ⤓ and left out of your next-draw odds.
- **Opponent cards hidden in your deck** (King Llane, Weasel Tunneler, Excavated Evil) listed with odds.
- **Counters that appear only when your deck cares**: Corpses, spells cast, minions died, Herald, armor, healing, C'Thun, Rafaam, Starship.
- Deck winrates that survive renames · Duos & Tavern Brawl support.

### Opponent tracking
- Played cards, **created cards in hand** (turn + creator), The Coin, burned cards.
- **Secret helper** that rules out Secrets as you play · **Shatter** auto-reveal · next-turn threat alerts.
- **Rematch notes** — your record vs a player and your own private notes, stored only on your PC.

### Web portal (opens from the tray)
- **Replays** of your last 100 games, shareable with all names removed.
- **Stats** — winrate, streaks, Going First vs Coin, class matchups, rivals, games played while Topstone was closed.
- **Live Meta**, **Collection & craft advisor**, **pack advisor**.
- **OBS Studio** — transparent stream overlays, 5 themes, one-click Browser Source URL.

---

## 🚀 Quick start
1. Download and run **`Topstone-Setup-v1.4.11.exe`** from [Releases](https://github.com/berkaymhc/Topstone-Releases/releases/latest).
2. Your Hearthstone folder, `log.config` and language are set up automatically.
3. Start Hearthstone — Settings, Stats, Replays, OBS and updates are in the tray icon and the HUD header.

## 🔐 Code Signing & Source Code
- **Source code:** [berkaymhc/Topstone](https://github.com/berkaymhc/Topstone) (licensed under GPL-3.0).
- **Code signing policy:** Free code signing provided by [SignPath.io](https://signpath.io/), certificate by [SignPath Foundation](https://signpath.org/). Release artifacts are built from public source via GitHub Actions and published with `SHA256SUMS.txt`.

## 🔒 Privacy
Topstone shares **anonymous** match summaries (classes, deck list, win/loss, turn count) to build the community meta. It never sends BattleTags, player names, account IDs or file paths. You can turn it off at any time in Settings or `/stats`. Your history, replays, collection and notes stay on your PC. Full privacy details: [Privacy & Telemetry Policy](https://github.com/berkaymhc/Topstone#-privacy--telemetry).

## 💬 Community, feedback & bugs
- 🗨️ **[Discussions](https://github.com/berkaymhc/Topstone-Releases/discussions)** — questions, ideas, screenshots (English or Turkish)
- 🐞 **[Issues](https://github.com/berkaymhc/Topstone-Releases/issues)** — bug reports, or **Report / Feedback** inside `/stats`

---

### 🇹🇷 Türkçe
Topstone ücretsiz, reklamsız ve Overwolf gerektirmeyen bir Hearthstone deste takipçisidir. Tamamen Türkçe arayüzü vardır ve oyunun dili otomatik algılanır. Mulligan rehberi sınırsız ve ücretsiz. Kartın üzerine gelince o oyunda neler verebileceğini ihtimalleriyle gösterir (Rewind, diriltme havuzları, Discover önerileri). Rakibin destene sakladığı kartları ve destenin altına giden kartları da takip eder. Kurulum için yukarıdaki **Setup** dosyasını indirip çalıştırman yeterli. Soru, öneri ve sohbet için: **[Discussions](https://github.com/berkaymhc/Topstone-Releases/discussions)**.

---

*Hearthstone® is a registered trademark of Blizzard Entertainment, Inc. Topstone is an independent fan project and is not affiliated with or endorsed by Blizzard.*
