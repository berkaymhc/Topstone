import base64
from typing import Dict, List, Tuple, Any

FORMAT_WILD = 1
FORMAT_STANDARD = 2
FORMAT_CLASSIC = 3
FORMAT_TWIST = 4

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
