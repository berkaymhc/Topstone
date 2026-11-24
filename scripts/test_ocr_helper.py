import asyncio
import io
import re
import difflib
from PIL import Image, ImageGrab
import winrt.windows.media.ocr as ocr
import winrt.windows.graphics.imaging as imaging
import winrt.windows.storage.streams as streams

def normalize_text(s: str) -> str:
    tr_map = {'ı': 'i', 'i̇': 'i', 'ş': 's', 'ğ': 'g', 'ü': 'u', 'ö': 'o', 'ç': 'c'}
    s = s.lower()
    for k, v in tr_map.items():
        s = s.replace(k, v)
    return re.sub(r'[^a-z0-9]', '', s)

async def _ocr_image_async(pil_img: Image.Image, engine) -> str:
    buf = io.BytesIO()
    pil_img.save(buf, format="PNG")
    img_bytes = buf.getvalue()
    
    mem_stream = streams.InMemoryRandomAccessStream()
    writer = streams.DataWriter(mem_stream)
    writer.write_bytes(img_bytes)
    await writer.store_async()
    writer.detach_stream()
    mem_stream.seek(0)
    
    decoder = await imaging.BitmapDecoder.create_async(mem_stream)
    bitmap = await decoder.get_software_bitmap_async()
    result = await engine.recognize_async(bitmap)
    return " ".join([line.text for line in result.lines])

def read_deck_name_from_image(pil_img: Image.Image, available_decks: list) -> str:
    engine = ocr.OcrEngine.try_create_from_user_profile_languages()
    if not engine:
        return ""
    loop = asyncio.new_event_loop()
    raw_text = loop.run_until_complete(_ocr_image_async(pil_img, engine))
    loop.close()
    
    norm_text = normalize_text(raw_text)
    print(f"Raw OCR: '{raw_text}', Normalized: '{norm_text}'")
    
    best_match = None
    best_ratio = 0.0
    for d in available_decks:
        d_name = d if isinstance(d, str) else d.get("name", "")
        norm_d = normalize_text(d_name)
        ratio = difflib.SequenceMatcher(None, norm_text, norm_d).ratio()
        if norm_d in norm_text or norm_text in norm_d:
            ratio = max(ratio, 0.85)
        if ratio > best_ratio:
            best_ratio = ratio
            best_match = d_name
            
    print(f"Best match: {best_match} ({best_ratio:.2f})")
    if best_ratio >= 0.55:
        return best_match
    return ""

# Test with our saved crop
test_im = Image.open('d:/Hearthstone/deck-tracker/data/test_hero_area.png')
sample_decks = [
    'Infinity Paladin', 'Quest Priest', 'Merithra Druid', 'Raza DH', 
    'Burn Mage', 'Pirate Warrior', 'Quest Mage', 'Zee Shaman', 
    'Thief', 'Custom Rogue', 'Custom Demon Hunter'
]
res = read_deck_name_from_image(test_im, sample_decks)
print("FINAL RESULT:", res)
