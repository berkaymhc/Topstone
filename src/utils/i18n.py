import json
import os
import threading
from typing import Any, Dict, List, Optional

from src.utils.paths import detect_hearthstone_game_path, get_config_path, get_locales_dir

DEFAULT_LOCALE = "enUS"

# All 15 official Battle.net Text & Spoken Languages for Hearthstone
# Ordered consistently with Battle.net / Hearthstone GLOBAL_LANGUAGE_NATIVE_*
BATTLE_NET_LOCALES: List[Dict[str, str]] = [
    {"code": "enUS", "native_name": "English", "card_db_locale": "enUS", "ai_language": "English"},
    {"code": "enGB", "native_name": "English (UK)", "card_db_locale": "enUS", "ai_language": "English"},
    {"code": "deDE", "native_name": "Deutsch", "card_db_locale": "deDE", "ai_language": "German"},
    {"code": "esES", "native_name": "Español (España)", "card_db_locale": "esES", "ai_language": "Spanish"},
    {"code": "esMX", "native_name": "Español (Latinoamérica)", "card_db_locale": "esMX", "ai_language": "Latin American Spanish"},
    {"code": "frFR", "native_name": "Français", "card_db_locale": "frFR", "ai_language": "French"},
    {"code": "itIT", "native_name": "Italiano", "card_db_locale": "itIT", "ai_language": "Italian"},
    {"code": "jaJP", "native_name": "日本語", "card_db_locale": "jaJP", "ai_language": "Japanese"},
    {"code": "koKR", "native_name": "한국어", "card_db_locale": "koKR", "ai_language": "Korean"},
    {"code": "plPL", "native_name": "Polski", "card_db_locale": "plPL", "ai_language": "Polish"},
    {"code": "ptBR", "native_name": "Português (Brasil)", "card_db_locale": "ptBR", "ai_language": "Brazilian Portuguese"},
    {"code": "ruRU", "native_name": "Русский", "card_db_locale": "ruRU", "ai_language": "Russian"},
    {"code": "thTH", "native_name": "ภาษาไทย", "card_db_locale": "thTH", "ai_language": "Thai"},
    {"code": "trTR", "native_name": "Türkçe", "card_db_locale": "enUS", "ai_language": "Turkish"},
    {"code": "zhCN", "native_name": "中文（简体）", "card_db_locale": "zhCN", "ai_language": "Simplified Chinese"},
    {"code": "zhTW", "native_name": "繁體中文(台灣)", "card_db_locale": "zhTW", "ai_language": "Traditional Chinese"},
]

LOCALE_MAP: Dict[str, Dict[str, str]] = {item["code"]: item for item in BATTLE_NET_LOCALES}
_LOCALE_LOWER_MAP: Dict[str, str] = {item["code"].lower(): item["code"] for item in BATTLE_NET_LOCALES}

_lock = threading.RLock()
_active_locale: str = DEFAULT_LOCALE
_cache: Dict[str, Dict[str, str]] = {}


def _locales_dir() -> str:
    return get_locales_dir()


def normalize_locale(locale: Optional[str]) -> str:
    """Normalizes any locale code (case-insensitive) to a supported Battle.net locale."""
    if not locale:
        return DEFAULT_LOCALE
    cleaned = str(locale).strip().replace("-", "_")
    if cleaned in LOCALE_MAP:
        return cleaned
    lowered = cleaned.lower()
    if lowered in _LOCALE_LOWER_MAP:
        return _LOCALE_LOWER_MAP[lowered]
    if lowered in ("en", "english"):
        return "enUS"
    if lowered in ("tr", "turkish", "turkce", "türkçe"):
        return "trTR"
    return DEFAULT_LOCALE


def detect_hearthstone_locale(game_path: Optional[str] = None) -> str:
    """Detects the installed Hearthstone client's Strings/<locale> folder, defaulting to enUS."""
    candidates = []
    if game_path:
        candidates.append(game_path)
    candidates.extend([
        detect_hearthstone_game_path(),
        "d:/Hearthstone",
        "C:/Program Files (x86)/Hearthstone",
        "C:/Program Files/Hearthstone",
    ])
    for root in candidates:
        strings_dir = os.path.join(root, "Strings")
        if not os.path.isdir(strings_dir):
            continue
        try:
            for entry in os.listdir(strings_dir):
                if entry in LOCALE_MAP and os.path.isdir(os.path.join(strings_dir, entry)):
                    return entry
        except Exception:
            pass
    return DEFAULT_LOCALE


def _load_locale_dict(locale: str) -> Dict[str, str]:
    loc = normalize_locale(locale)
    with _lock:
        if loc in _cache:
            return _cache[loc]
        path = os.path.join(_locales_dir(), f"{loc}.json")
        data: Dict[str, str] = {}
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        data = {str(k): str(v) for k, v in loaded.items()}
            except Exception:
                data = {}
        _cache[loc] = data
        return data


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def set_locale(locale: Optional[str], game_path: Optional[str] = None) -> str:
    """Sets the active application locale (supports 'auto' or any Battle.net locale)."""
    global _active_locale
    if str(locale or "").strip().lower() == "auto":
        resolved = detect_hearthstone_locale(game_path)
    else:
        resolved = normalize_locale(locale)
    with _lock:
        _active_locale = resolved
        _load_locale_dict(DEFAULT_LOCALE)
        _load_locale_dict(resolved)
    return resolved


def get_locale() -> str:
    with _lock:
        return _active_locale


def get_card_db_locale(locale: Optional[str] = None) -> str:
    """Maps UI locale to HearthstoneJSON card database/render locale (enGB -> enUS)."""
    loc = normalize_locale(locale or get_locale())
    return LOCALE_MAP.get(loc, LOCALE_MAP[DEFAULT_LOCALE])["card_db_locale"]


def get_ai_language_name(locale: Optional[str] = None) -> str:
    loc = normalize_locale(locale or get_locale())
    return LOCALE_MAP.get(loc, LOCALE_MAP[DEFAULT_LOCALE])["ai_language"]


def get_locale_display_name(locale: Optional[str] = None) -> str:
    loc = normalize_locale(locale or get_locale())
    return LOCALE_MAP.get(loc, LOCALE_MAP[DEFAULT_LOCALE])["native_name"]


def load_locale_from_config(config_path: Optional[str] = None) -> str:
    """Loads locale setting from config.json (defaults to enUS) and activates it."""
    if not config_path:
        config_path = get_config_path()
    raw_loc = DEFAULT_LOCALE
    game_path = None
    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
                raw_loc = cfg.get("locale", DEFAULT_LOCALE)
                game_path = cfg.get("game_path")
        except Exception:
            pass
    return set_locale(raw_loc, game_path=game_path)


def get_all_translations(locale: Optional[str] = None) -> Dict[str, str]:
    """Returns merged enUS base + active locale translation dictionary."""
    loc = normalize_locale(locale or get_locale())
    base = dict(_load_locale_dict(DEFAULT_LOCALE))
    if loc != DEFAULT_LOCALE:
        base.update(_load_locale_dict(loc))
    return base


def t(key: str, _locale: Optional[str] = None, **kwargs: Any) -> str:
    """Translates a key using the active locale (or _locale override), falling back to enUS."""
    loc = normalize_locale(_locale or get_locale())
    loc_dict = _load_locale_dict(loc)
    text = loc_dict.get(key)
    if text is None and loc != DEFAULT_LOCALE:
        text = _load_locale_dict(DEFAULT_LOCALE).get(key)
    if text is None:
        return key
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text
