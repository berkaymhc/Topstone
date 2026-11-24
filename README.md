# Topstone - Next-Generation Hearthstone Deck Tracker & AI Coach

![Topstone Banner](assets/topstone_logo.png)

Topstone, Hearthstone için geliştirilmiş yeni nesil, bellek enjeksiyonu yapmayan (Memory Injection Free - Log Based), doğrudan oyun ekranına duyarlı (Direct-to-Game Transparent HUD) profesyonel bir Deck Tracker ve Yapay Zeka Karar Destek Asistanıdır.

Blizzard'ın resmi log mekanizması (`Power.log`, `Decks.log`, `LoadingScreen.log`) üzerinden sıfır gecikmeyle (Zero Latency) çalışır.

---

## 🌟 Öne Çıkan Özellikler

### 1. Doğrudan Oyun Ekranı Üzerinde HUD (In-Game Direct HUD)
- **Direct-on-Screen Mulligan Asistanı:** Mulligan ekranında kartların tam tepesinde beliren Kept% (elde tutma) ve Mulligan Impact (kazanma etkisine katkı) rozetleri.
- **Akıllı Keşfet / Discover Asistanı:** Choose One ve Discover seçim ekranlarında (2, 3 veya 4 kart) beliren anlık sinerji ve kazanma oranı önerisi.
- **Rakip El Takibi (Opponent Hand Badges):**
  - **The Coin (🪙):** Rakibin elindeki The Coin slotunu altın sikke ikonuyla anında tanır.
  - **Açığa Çıkan Kartlar (Revealed/Created):** Rakibin elindeki bilinen kartları minyatür tile ve mana rozetiyle gösterir; üzerine gelindiğinde tam kart önizlemesi açılır.
  - **Tur ve Oluşturulma İndikatörleri:** Rakibin kartı hangi turda çektiğini veya keşfettiğini / oluşturduğunu (Mulligan `M`, Çekildiği tur `T1..T10`, Hediye `🎁`, Overdrawn `OD`) gösterir.
- **Dinamik Çekme Olasılığı:** Destedeki her kartın bir sonraki tur çekilme olasılığını anlık hesaplar ve yüzde olarak gösterir (`10%`, `20%` vb.).

### 2. Gelişmiş Özel Sayaçlar & Mekanik Takibi
- **C'Thun Sayacı:** Herald of C'Thun, C'Thun Ritual vb. kartlarla tetiklenen C'Thun yeteneklerini anlık sayar (`X/4`) ve detaylı tooltip ile hangi yeteneklerin tamamlandığını listeler.
- **Rafaam Sayacı:** Rafaam ve şemaları (schemes) canlı olarak takip edilir.
- **Starship (Yıldız Gemisi) Takibi:** Fırlatılan ve inşa edilen yıldız gemisi parçalarını takip eder.
- **Deathrattle & Canlandırma Havuzları:** N'Zoth veya benzeri diriltme kartları için ölen özel minyon havuzlarını takip eder.
- **Büyü Okulu & Sinerji Işıltıları:** Elinizde veya destenizde sinerji oluşturan kartları altın/mavi ışıltılarla vurgular.

### 3. İçerik Tabanlı Deste ve Kazanma Oranı Takibi (Content-Based Signature)
- Deste adı oyunda değiştirilse bile destenin benzersiz kart içeriği (MD5 Signature) sayesinde maç geçmişi ve kazanma oranları asla sıfırlanmaz veya kaybolmaz.
- Sınıf bazlı ve eşleşme bazlı (Matchup Winrates) detaylı istatistik kaydı.

### 4. Grandmaster AI Coach (OpenRouter Entegrasyonu)
- DeepSeek V3, DeepSeek R1 ve GPT-4o altyapısıyla tahta durumunu analiz edip o tur oynanabilecek en optimal hamle sırasını üretir.
- Canlı lethal hesaplaması ve adım adım oyun planı tavsiyesi sunar.

---

## 🚀 Kurulum ve Başlatma

### Gereksinimler
- Windows 10 / 11
- Python 3.10 veya üzeri
- Hearthstone (Standard / Wild formatları)

### Adım 1: Bağımlılıkları Yükleyin
```powershell
pip install -r requirements.txt
```

### Adım 2: Konfigürasyon
`config.example.json` dosyasını `config.json` olarak kopyalayabilir veya doğrudan programı çalıştırabilirsiniz (`main.py` otomatik oluşturur).
```powershell
cp config.example.json config.json
```
- Hearthstone kurulu olduğu dizin varsayılan olarak tespit edilir. Gerekirse `logs_path` yolunu `config.json` dosyasından güncelleyebilirsiniz.
- AI Karar Motorunu kullanmak isterseniz `config.json` içerisine veya `OPENROUTER_API_KEY` ortam değişkenine OpenRouter API anahtarınızı ekleyebilirsiniz.

### Adım 3: Çalıştırın
```powershell
python main.py
```
veya pratik başlatıcıyı kullanın:
```cmd
start.bat
```

---

## 📁 Proje Mimarisi

```
deck-tracker/
├── assets/                  # Logo, ikonlar ve grafik materyalleri
├── data/                    # Önbellek ve yerel veriler (git-ignored)
├── src/
│   ├── cards/               # Kart veritabanı (HearthstoneJSON) & Deckstrings çözücü
│   ├── engine/              # Oyun durumu, sayaçlar, sinerji, AI koç ve istatistik motoru
│   ├── meta/                # Mulligan istatistikleri ve arketip tahminleyicisi
│   ├── overlay/             # Doğrudan oyun ekranı Direct-HUD (PySide6)
│   ├── parsers/             # Power.log, Decks.log ve LoadingScreen.log tailer ve ayrıştırıcıları
│   └── utils/               # Güncelleme ve sistem yardımcıları
├── config.example.json      # Örnek yapılandırma şablonu
├── main.py                  # Ana giriş noktası
└── requirements.txt         # Python bağımlılıkları
```

---

## 🛡️ Blizzard Hizmet Şartları Uyumluluğu
Topstone, Blizzard'ın "üçüncü taraf araç politikası" (Third-Party Tool Guidelines) ilkelerine %100 uyar:
1. Oyun belleğine (memory/RAM injection) müdahale etmez.
2. Oyun dosyalarını değiştirmez veya paketleri modifiye etmez.
3. Yalnızca Blizzard Hearthstone istemcisinin diske yazdığı yerel metin loglarını (`Power.log` vb.) okur ve oyuncuya kağıt-kalemle yapılabilecek bilgileri görselleştirir.

---

## 📄 Lisans
Bu proje MIT lisansı altında sunulmaktadır.
Hearthstone, Blizzard Entertainment, Inc. şirketinin tescilli ticari markasıdır.
