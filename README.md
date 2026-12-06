# Topstone — Next-Generation Hearthstone Deck Tracker, Analytics & AI Coach

![Topstone Banner](assets/topstone_logo.png)

Topstone, Hearthstone için geliştirilmiş; bellek enjeksiyonu yapmayan (**Memory Injection Free / Zero-Overwolf**), Blizzard'ın resmi yerel logları (`Power.log`, `Decks.log`, `LoadingScreen.log`) üzerinden çalışan **Direct-to-Game Transparent HUD**, **Maç Replay İzleyici**, **İstatistik & Meta Portalı**, **Koleksiyon/Dust Danışmanı** ve **OBS Yayıncı Stüdyosu** platformudur.

> **Hızlı Kurulum & Otomatik Güncelleme:** Python veya ek araç kurmadan [GitHub Releases](https://github.com/berkaymhc/Topstone/releases/latest) sayfasından **`Topstone-Setup-v1.3.1.exe`** (Tek Tıkla Kurulum) veya **`Topstone-v1.3.1-win64-portable.zip`** indirip hemen oynayabilirsiniz. Yeni Hearthstone kartları (HearthstoneJSON), yeni meta desteleri (GitHub Raw) ve yeni uygulama sürümleri (`AutoUpdater`) doğrudan uygulama içinden otomatik güncellenir.

---

## 🌟 Öne Çıkan Özellikler

### 1. Doğrudan Oyun Ekranı Üzerinde HUD (In-Game Direct HUD)
- **Direct-on-Screen Mulligan & Discover Asistanı:** Mulligan ve Discover / Choose One kartlarının tam üzerinde anlık Kept%, Impact, tahta/mana durumu ve dinamik C'Thun (`X/4`) puanlaması.
- **Rakip El & Yaratılan Kart Takibi (Opponent Hand Badges):**
  - **The Coin (`🪙`):** Rakibin elindeki The Coin slotunu altın sikke ikonuyla takip eder.
  - **Oluşturulan Kart Kaynağı & Hover Bilgisi:** Bilinmeyen oluşturulan kartların üzerinde kaynağına ait minyatür portre (veya `🎁` rozeti) gösterir; `ENCHANTMENT` yaratıcıları otomatik ana karta çözümlenir ve üzerine gelindiğinde kart/tur/creator önizlemesi açılır.
  - **Otomatik Menü Gizleme:** Koleksiyon, Dükkan, Paket Açma ve *Darkmoon Faire Treasures* (`LUCKY_DRAW`) ekranlarında HUD otomatik gizlenir; Windows Sistem Tepsisi (System Tray) üzerinden tek tıkla kontrol edilir.
- **5 Özel Masaüstü Overlay Teması:** Ayarlar menüsünden anlık değiştirilebilen `Midnight Slate`, `Parchment Gold`, `Emerald Dream`, `Crimson Blood` ve `Tournament Minimal` temaları.
- **Canlı Rakip Tehdit / Alan Temizliği Uyarısı (`OpponentThreatAdvisor`):** Rakibin bir sonraki tur manasına (`next_mana`), arketip tahminine ve oynadığı kopyalara göre olası AOE / Removal / Burst kartlarını uyarır (`⚠️ Next (5M): Brawl...`).

### 2. Maç Replay İzleyici, Analitik, Meta & Koleksiyon Portalı (Web UI)
Topstone çalıştığı anda yerel Web sunucusu (`http://127.0.0.1:5878`) otomatik başlar ve Sistem Tepsisi / HUD üzerinden tek tıkla açılır:
- **İnteraktif Tur Tur Replay İzleyici (`/replays`):** Her maçı otomatik kaydeder (son 100 maç). Tahta/el/can/zırh/mana/silah kareleriyle `1x/2x/4x` oynatma, tur atlama (`M`, `T1`...), klavye kısayolları ve **JSON İçe/Dışa Aktarım (Paylaşım)** sunar.
- **Kişisel İstatistik & Matchup Matrisi (`/stats`):** Genel kazanma oranı, aktif/en iyi galibiyet serisi, **İlk Başlama vs The Coin** istatistikleri, 11 sınıfa karşı Matchup Matrisi ve doğrudan replay bağlantılı maç geçmişi.
- **Meta Tier Listesi (`/stats`):** `STANDARD` ve `WILD` meta arketiplerini kazanma oranı ve anahtar kart görselleriyle listeler.
- **Koleksiyon & Arcane Dust Craft Danışmanı (`/stats` → `💎 Collection & Craft`):** Mevcut destelerinizden (`Decks.log`) sahip olduğunuz kartları otomatik öğrenir, herhangi bir Deckstring (`AAEBA...`) veya Meta arketipi için eksik kartları ve tam **Arcane Dust** maliyetini hesaplar.

### 3. Twitch / Kick Yayıncıları İçin OBS Stüdyosu (`/obs` & `/obs-studio`)
- **Canlı OBS Stüdyosu (`/obs-studio`):** Tek panel (`deck` / `opponent`) veya çift panel (`both`), 5 şeffaf tema, ölçekleme, kompakt görünüm, özel yayıncı etiketi ve maç dışında otomatik gizleme ayarlarını canlı önizleme üzerinde oluşturup tek tıkla OBS Browser Source URL'si kopyalamanızı sağlar.

### 4. Çoklu Dil (15 Battle.net Dili), Sayaçlar & AI Koç
- **15 Tam Battle.net Dili Desteği:** İngilizce (`enUS` varsayılan, `enGB`), Türkçe/yerel deste uyumlu arayüz dahil `deDE`, `esES`, `esMX`, `frFR`, `itIT`, `jaJP`, `koKR`, `plPL`, `ptBR`, `ruRU`, `thTH`, `zhCN`, `zhTW` ve otomatik istemci dili algılama.
- **Mekanik & Havuz Sayaçları:** C'Thun, Rafaam, Starship, Deathrattle/Resurrect/Reborn havuzları, dinamik çekme yüzdeleri ve içerik imzalı (SHA-256) kalıcı deste istatistikleri.
- **Grandmaster AI Coach & İsteğe Bağlı Telemetri:** Opsiyonel OpenRouter AI koç desteği (`DeepSeek` / `GPT-4o`) ve varsayılanı kapalı, BattleTag/dosya yolu toplamayan anonim topluluk telemetrisi (`Opt-In`).

---

## 🚀 Kurulum

### Seçenek A — Tek Tıkla Windows Kurulumu (Önerilen)
1. [Releases](https://github.com/berkaymhc/Topstone/releases/latest) sayfasından **`Topstone-Setup-v1.3.1.exe`** dosyasını indirin ve çalıştırın.
2. Masaüstü/Başlat kısayolu ile **Topstone**'u açın — Hearthstone yolu, `log.config` ve dil otomatik yapılandırılır.
3. Uygulama arka planda açıkken Windows sağ alt köşedeki **Sistem Tepsisi** simgesinden Ayarlar, Replay, İstatistik/Craft ve OBS Stüdyosu ekranlarına ulaşabilirsiniz.

### Seçenek B — Kaynak Koddan Çalıştırma (Geliştiriciler)
- **Gereksinimler:** Windows 10/11, Python 3.10+
```powershell
pip install -r requirements.txt
cp config.example.json config.json
python main.py
```
Kendi Windows `.exe` / Setup paketinizi derlemek için:
```powershell
python scripts/build_exe.py
```

---

## 📁 Proje Mimarisi

```text
deck-tracker/
├── assets/                  # Uygulama ikonu (.ico) ve marka görselleri
├── locales/                 # 15 Battle.net dili için i18n JSON sözlükleri
├── scripts/                 # PyInstaller derleme (build_exe.py) ve tek tıkla kurulum sihirbazı
├── src/
│   ├── cards/               # HearthstoneJSON kart önbelleği, görsel cache & deckstring çözücü
│   ├── engine/              # GameState, ReplayRecorder, StatsManager, CollectionManager, ThreatAdvisor, Telemetry, AI
│   ├── meta/                # MulliganAdvisor ve ArchetypePredictor (Standard/Wild meta)
│   ├── overlay/             # Şeffaf masaüstü Direct-HUD (PySide6) & Sistem Tepsisi
│   ├── parsers/             # Power.log, Decks.log, LoadingScreen.log tailer & ayrıştırıcılar
│   ├── server/              # Yerel HTTP/SSE sunucusu (/obs, /obs-studio, /replays, /stats & API)
│   └── utils/               # Tek örnek (single-instance), AutoUpdater, log.config & i18n yardımcıları
├── web/                     # Canlı Web HUD, Replay İzleyici, Analitik/Craft Portalı ve OBS Stüdyosu
├── config.example.json      # Örnek yapılandırma şablonu
├── main.py                  # Ana uygulama giriş noktası
└── requirements.txt         # Python bağımlılıkları
```

---

## 🛡️ Blizzard Hizmet Şartları Uyumluluğu
Topstone, Blizzard'ın üçüncü taraf araç politikasına %100 uygundur:
1. Oyun belleğine (RAM/DLL injection) hiçbir şekilde dokunmaz.
2. Oyun dosyalarını değiştirmez.
3. Yalnızca Blizzard Hearthstone istemcisinin diske yazdığı resmi yerel metin loglarını (`Power.log`, `Decks.log`, `LoadingScreen.log`) okur.

---

## 📄 Lisans
Bu proje MIT lisansı altında sunulmaktadır.
Hearthstone, Blizzard Entertainment, Inc. şirketinin tescilli ticari markasıdır.
