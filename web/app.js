let eventSource = null;
let currentDecks = [];

function init() {
  connectSSE();
  fetchDecks();
  setupEventListeners();
}

function connectSSE() {
  const statusDot = document.getElementById("statusDot");
  const statusText = document.getElementById("statusText");

  if (eventSource) {
    eventSource.close();
  }

  eventSource = new EventSource("/api/events");

  eventSource.onopen = () => {
    statusDot.classList.add("active");
    statusText.textContent = "Bağlandı (Canlı)";
  };

  eventSource.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data);
      renderGameState(data);
    } catch (err) {
      console.error("Parse hatası:", err);
    }
  };

  eventSource.onerror = () => {
    statusDot.classList.remove("active");
    statusText.textContent = "Yeniden Bağlanıyor...";
    setTimeout(connectSSE, 3000);
  };
}

function fetchDecks() {
  fetch("/api/decks")
    .then(res => res.json())
    .then(decks => {
      currentDecks = decks;
      const select = document.getElementById("deckSelect");
      select.innerHTML = '<option value="">-- Deste Seçin (Decks.log) --</option>';
      decks.forEach((d, idx) => {
        const opt = document.createElement("option");
        opt.value = idx;
        opt.textContent = `${d.name} (${d.is_standard ? "Standard" : "Wild"})`;
        select.appendChild(opt);
      });
    })
    .catch(err => console.error("Deste getirme hatası:", err));
}

function setupEventListeners() {
  const select = document.getElementById("deckSelect");
  select.addEventListener("change", (e) => {
    const idx = e.target.value;
    if (idx !== "") {
      const selectedDeck = currentDecks[idx];
      fetch("/api/select_deck", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          deck_name: selectedDeck.name,
          deckstring: selectedDeck.deckstring
        })
      });
    }
  });

  const btnOverlay = document.getElementById("btnOverlay");
  if (btnOverlay) {
    btnOverlay.addEventListener("click", () => {
      window.open("/overlay.html", "HSDeckTrackerOverlay", "width=330,height=720,menubar=no,toolbar=no,location=no,status=no");
    });
  }
}

function renderGameState(state) {
  // Durum & Tur
  const matchStateBadge = document.getElementById("matchStateBadge");
  if (state.status === "IN_GAME") {
    matchStateBadge.textContent = `⚔️ Oyun Devam Ediyor (Tur ${state.turn || 1})`;
    matchStateBadge.style.color = "#10b981";
  } else if (state.status === "MATCH_OVER") {
    matchStateBadge.textContent = "🏁 Maç Tamamlandı";
    matchStateBadge.style.color = "#f59e0b";
  } else {
    matchStateBadge.textContent = "⚪ Oyun Bekleniyor";
    matchStateBadge.style.color = "#94a3b8";
  }

  // Oyuncu Paneli
  const player = state.player || {};
  document.getElementById("playerName").textContent = player.name || "Oyuncu";
  document.getElementById("playerDeckName").textContent = player.deck_name || "Deste";
  document.getElementById("playerRemaining").textContent = `${player.total_remaining || 0} Kart`;

  const playerListEl = document.getElementById("playerCardList");
  if (!player.cards || player.cards.length === 0) {
    playerListEl.innerHTML = '<div class="empty-state">Destede kalan kart yok veya deste seçilmedi.</div>';
  } else {
    playerListEl.innerHTML = player.cards.map(c => `
      <div class="card-item rarity-${c.rarity}">
        <div class="card-mana">${c.cost}</div>
        <div class="card-name" title="${c.name}">${c.name}</div>
        <div class="card-prob">%${c.probability}</div>
        <div class="card-count">x${c.count}</div>
      </div>
    `).join("");
  }

  // Rakip Paneli
  const opponent = state.opponent || {};
  document.getElementById("opponentName").textContent = opponent.name || "Rakip";
  document.getElementById("opponentHero").textContent = opponent.hero?.name || "Bilinmeyen Kahraman";
  document.getElementById("opponentHandCount").textContent = `${opponent.hand_size || 0} Kart Elde`;

  const oppListEl = document.getElementById("opponentCardList");
  if (!opponent.played_cards || opponent.played_cards.length === 0) {
    oppListEl.innerHTML = '<div class="empty-state">Henüz oynanan kart tespit edilmedi.</div>';
  } else {
    oppListEl.innerHTML = opponent.played_cards.map(c => `
      <div class="card-item rarity-${c.rarity}">
        <div class="card-mana">${c.cost}</div>
        <div class="card-name" title="${c.name}">${c.name}</div>
        <div class="card-count">x${c.count}</div>
      </div>
    `).join("");
  }
}

document.addEventListener("DOMContentLoaded", init);
