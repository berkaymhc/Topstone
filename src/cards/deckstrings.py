import base64
from typing import Dict, List, Tuple, Any

FORMAT_WILD = 1
FORMAT_STANDARD = 2
FORMAT_CLASSIC = 3
FORMAT_TWIST = 4

FORMAT_BY_NAME = {
    "wild": FORMAT_WILD,
    "standard": FORMAT_STANDARD,
    "classic": FORMAT_CLASSIC,
    "twist": FORMAT_TWIST,
}

DEFAULT_HERO_DBFID = {
    "WARRIOR": 7,
    "HUNTER": 31,
    "DRUID": 274,
    "MAGE": 637,
    "PALADIN": 671,
    "PRIEST": 813,
    "WARLOCK": 893,
    "ROGUE": 930,
    "SHAMAN": 1066,
    "DEMONHUNTER": 56550,
    "DEATHKNIGHT": 78065,
}


def _write_varint(value: int) -> List[int]:
    val = int(value)
    out: List[int] = []
    while True:
        byte = val & 0x7F
        val >>= 7
        if val:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return out


def encode_deckstring(cards: Dict[int, int], hero_dbfid: int, fmt: int = FORMAT_STANDARD) -> str:
    """Encodes a {dbfId: count} card map into a Hearthstone Base64 deckstring."""
    singles: List[int] = []
    doubles: List[int] = []
    multi: List[Tuple[int, int]] = []
    for raw_dbf, raw_cnt in (cards or {}).items():
        dbf = int(raw_dbf)
        cnt = int(raw_cnt or 0)
        if dbf <= 0 or cnt <= 0:
            continue
        if cnt == 1:
            singles.append(dbf)
        elif cnt == 2:
            doubles.append(dbf)
        else:
            multi.append((dbf, cnt))

    singles.sort()
    doubles.sort()
    multi.sort(key=lambda x: x[0])

    buf: List[int] = [0, 1]
    buf.extend(_write_varint(fmt))
    buf.extend(_write_varint(1))
    buf.extend(_write_varint(hero_dbfid))

    buf.extend(_write_varint(len(singles)))
    for dbf in singles:
        buf.extend(_write_varint(dbf))

    buf.extend(_write_varint(len(doubles)))
    for dbf in doubles:
        buf.extend(_write_varint(dbf))

    buf.extend(_write_varint(len(multi)))
    for dbf, cnt in multi:
        buf.extend(_write_varint(dbf))
        buf.extend(_write_varint(cnt))

    return base64.b64encode(bytes(buf)).decode("ascii")

def _read_varint(stream: List[int]) -> int:
    res = 0
    shift = 0
    while stream:
        b = stream.pop(0)
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    return res

def parse_deckstring(deckstring: str) -> Dict[str, Any]:
    """
    Hearthstone Base64 deckstring formatını çözer.
    Dönen sözlük:
    - format: 2 (Standard), 1 (Wild) vb.
    - heroes: [hero_dbfid, ...]
    - cards: {dbfid: count}
    - sideboards: {owner_dbfid: {dbfid: count}}
    - total_cards: int
    """
    clean_str = deckstring.strip()
    raw = list(base64.b64decode(clean_str))
    
    _reserved = _read_varint(raw)
    version = _read_varint(raw)
    fmt = _read_varint(raw)
    
    # Heroes
    num_heroes = _read_varint(raw)
    heroes = [_read_varint(raw) for _ in range(num_heroes)]
    
    cards: Dict[int, int] = {}
    
    # 1-copy cards
    num_singles = _read_varint(raw)
    for _ in range(num_singles):
        cid = _read_varint(raw)
        cards[cid] = 1
        
    # 2-copy cards
    num_doubles = _read_varint(raw)
    for _ in range(num_doubles):
        cid = _read_varint(raw)
        cards[cid] = 2
        
    # n-copy cards
    num_n = _read_varint(raw)
    for _ in range(num_n):
        cid = _read_varint(raw)
        count = _read_varint(raw)
        cards[cid] = count
        
    # Sideboards (E.T.C., Zilliax vb.)
    sideboards: Dict[int, Dict[int, int]] = {}
    if raw:
        has_sideboard = _read_varint(raw)
        if has_sideboard and raw:
            num_sb = _read_varint(raw)
            for _ in range(num_sb):
                cid = _read_varint(raw)
                cnt = _read_varint(raw)
                owner = _read_varint(raw)
                if owner not in sideboards:
                    sideboards[owner] = {}
                sideboards[owner][cid] = cnt

    total_cards = sum(cards.values())
    
    return {
        "version": version,
        "format": fmt,
        "is_standard": fmt == FORMAT_STANDARD,
        "heroes": heroes,
        "cards": cards,
        "sideboards": sideboards,
        "total_cards": total_cards
    }
