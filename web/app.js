let eventSource = null;
let currentDecks = [];
let i18nStrings = {};

function escHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function t(key, fallback, vars) {
  let text = i18nStrings[key] || fallback || key;
  if (vars) {
    for (const [k, v] of Object.entries(vars)) {
      text = text.split(`{${k}}`).join(String(v));
    }
  }
  return text;
}

function applyStaticTranslations() {
  document.querySelectorAll("[data-i18n]").forEach(el => {
    const key = el.getAttribute("data-i18n");
    if (i18nStrings[key]) el.textContent = i18nStrings[key];
  });
  document.querySelectorAll("[data-i18n-title]").forEach(el => {
    const key = el.getAttribute("data-i18n-title");
    if (i18nStrings[key]) el.setAttribute("title", i18nStrings[key]);
  });
}

function loadTranslations() {
  return fetch("/api/i18n")
    .then(res => res.json())
    .then(data => {
      if (data && data.strings) {
        i18nStrings = data.strings;
        document.documentElement.lang = (data.locale || "en").slice(0, 2);
        applyStaticTranslations();
      }
    })
    .catch(() => {});
}

function init() {
  loadTranslations().finally(() => {
    connectSSE();
    fetchDecks();
    setupEventListeners();
  });
}

function connectSSE() {
  const statusDot = document.getElementById("statusDot");
  const statusText = document.getElementById("statusText");

  if (eventSource) {
    eventSource.close();
  }

  eventSource = new EventSource("/api/events");

  eventSource.onopen = () => {
    if (statusDot) statusDot.classList.add("active");
    if (statusText) statusText.textContent = t("web.connected_live", "Connected (Live)");
  };

  eventSource.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data);
      renderGameState(data);
    } catch (err) {
      console.error("Parse error:", err);
    }
  };

  eventSource.onerror = () => {
    if (statusDot) statusDot.classList.remove("active");
    if (statusText) statusText.textContent = t("web.reconnecting", "Reconnecting...");
    setTimeout(connectSSE, 3000);
  };
}

function fetchDecks() {
  const select = document.getElementById("deckSelect");
  if (!select) return;
  fetch("/api/decks")
    .then(res => res.json())
    .then(decks => {
      currentDecks = decks;
      select.innerHTML = `<option value="">${escHtml(t("web.select_deck_opt", "-- Select Deck (Decks.log) --"))}</option>`;
      decks.forEach((d, idx) => {
        const opt = document.createElement("option");
        opt.value = idx;
        opt.textContent = `${d.name} (${d.is_standard ? "Standard" : "Wild"})`;
        select.appendChild(opt);
      });
    })
    .catch(err => console.error("Deck fetch error:", err));
}

function setupEventListeners() {
  const select = document.getElementById("deckSelect");
  if (select) {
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
  }

  const btnOverlay = document.getElementById("btnOverlay");
  if (btnOverlay) {
    btnOverlay.addEventListener("click", () => {
      window.open("/overlay.html", "TopstoneOverlay", "width=330,height=720,menubar=no,toolbar=no,location=no,status=no");
    });
  }
}

function renderGameState(state) {
  const matchStateBadge = document.getElementById("matchStateBadge");
  if (matchStateBadge) {
    if (state.status === "IN_GAME") {
      matchStateBadge.textContent = t("web.game_in_progress", "⚔️ Match In Progress (Turn {turn})", { turn: state.turn || 1 });
      matchStateBadge.style.color = "#10b981";
    } else if (state.status === "MATCH_OVER") {
      matchStateBadge.textContent = t("web.match_finished", "🏁 Match Finished");
      matchStateBadge.style.color = "#f59e0b";
    } else {
      matchStateBadge.textContent = t("web.waiting_game", "⚪ Waiting for Game");
      matchStateBadge.style.color = "#94a3b8";
    }
  }

  const player = state.player || {};
  const playerNameEl = document.getElementById("playerName");
  const playerDeckNameEl = document.getElementById("playerDeckName");
  const playerRemainingEl = document.getElementById("playerRemaining");
  if (playerNameEl) playerNameEl.textContent = player.name || t("web.player_default", "Player");
  if (playerDeckNameEl) playerDeckNameEl.textContent = player.deck_name || t("web.deck_default", "Deck");
  if (playerRemainingEl) playerRemainingEl.textContent = t("web.cards_remaining", "{count} Cards", { count: player.total_remaining || 0 });

  const playerListEl = document.getElementById("playerCardList");
  if (playerListEl) {
    if (!player.cards || player.cards.length === 0) {
      playerListEl.innerHTML = `<div class="empty-state">${escHtml(t("web.no_cards_remaining", "No cards remaining in deck or no deck selected."))}</div>`;
    } else {
      playerListEl.innerHTML = player.cards.map(c => `
        <div class="card-item rarity-${escHtml(c.rarity)}">
          <div class="card-mana">${escHtml(c.cost)}</div>
          <div class="card-name" title="${escHtml(c.name)}">${escHtml(c.name)}</div>
          <div class="card-prob">${escHtml(c.probability)}%</div>
          <div class="card-count">x${escHtml(c.count)}</div>
        </div>
      `).join("");
    }
  }

  const opponent = state.opponent || {};
  const oppNameEl = document.getElementById("opponentName");
  const oppHeroEl = document.getElementById("opponentHero");
  const oppHandEl = document.getElementById("opponentHandCount");
  if (oppNameEl) oppNameEl.textContent = opponent.name || t("opponent.title", "Opponent");
  if (oppHeroEl) oppHeroEl.textContent = opponent.hero?.name || t("web.unknown_hero", "Unknown Hero");
  if (oppHandEl) oppHandEl.textContent = t("web.cards_in_hand", "{count} in Hand", { count: opponent.hand_size || 0 });

  const oppListEl = document.getElementById("opponentCardList");
  if (oppListEl) {
    if (!opponent.played_cards || opponent.played_cards.length === 0) {
      oppListEl.innerHTML = `<div class="empty-state">${escHtml(t("web.no_opp_cards_yet", "No played cards detected yet."))}</div>`;
    } else {
      oppListEl.innerHTML = opponent.played_cards.map(c => `
        <div class="card-item rarity-${escHtml(c.rarity)}">
          <div class="card-mana">${escHtml(c.cost)}</div>
          <div class="card-name" title="${escHtml(c.name)}">${escHtml(c.name)}</div>
          <div class="card-count">x${escHtml(c.count)}</div>
        </div>
      `).join("");
    }
  }
}

document.addEventListener("DOMContentLoaded", init);
