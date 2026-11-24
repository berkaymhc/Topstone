from PIL import Image
import io
import asyncio
import re
import difflib
import winrt.windows.media.ocr as ocr
import winrt.windows.graphics.imaging as imaging
import winrt.windows.storage.streams as streams

im = Image.open('C:/Users/berka/.gemini/antigravity/brain/b009dde2-f2ac-4ebc-abd9-9c8ca6e4acf2/.user_uploaded/media_1795100337862_fa61e860.jpg')
w, h = im.size

sample_decks = [
    'Infinity Paladin', 'Quest Priest', 'Merithra Druid', 'Raza DH', 
    'Burn Mage', 'Pirate Warrior', 'Quest Mage', 'Zee Shaman', 
    'Thief', 'Custom Rogue', 'Custom Demon Hunter'
]

def normalize_text(s: str) -> str:
    tr_map = {'ı': 'i', 'i̇': 'i', 'ş': 's', 'ğ': 'g', 'ü': 'u', 'ö': 'o', 'ç': 'c'}
    s = s.lower()
    for k, v in tr_map.items():
        s = s.replace(k, v)
    return re.sub(r'[^a-z0-9]', '', s)

async def run_slot_tests():
    engine = ocr.OcrEngine.try_create_from_user_profile_languages()
    # 3 cols, 3 rows
    cols = [
        (0.190 * w, 0.315 * w),
        (0.315 * w, 0.440 * w),
        (0.440 * w, 0.565 * w)
    ]
    rows = [
        (0.200 * h, 0.365 * h),
        (0.365 * h, 0.540 * h),
        (0.540 * h, 0.720 * h)
    ]
    
    for r_idx, (y1, y2) in enumerate(rows):
        for c_idx, (x1, x2) in enumerate(cols):
            slot_crop = im.crop((int(x1), int(y1), int(x2), int(y2)))
            buf = io.BytesIO()
            slot_crop.save(buf, format="PNG")
            
            mem_stream = streams.InMemoryRandomAccessStream()
            writer = streams.DataWriter(mem_stream)
            writer.write_bytes(buf.getvalue())
            await writer.store_async()
            writer.detach_stream()
            mem_stream.seek(0)
            
            decoder = await imaging.BitmapDecoder.create_async(mem_stream)
            bitmap = await decoder.get_software_bitmap_async()
            result = await engine.recognize_async(bitmap)
            raw = " ".join([l.text for l in result.lines])
            
            norm_raw = normalize_text(raw)
            best_m = None
            best_r = 0.0
            for d in sample_decks:
                nd = normalize_text(d)
                ratio = difflib.SequenceMatcher(None, norm_raw, nd).ratio()
                if nd in norm_raw or norm_raw in nd:
                    ratio = max(ratio, 0.85)
                if ratio > best_r:
                    best_r = ratio
                    best_m = d
            print(f"Slot ({r_idx},{c_idx}): Raw='{raw}' -> Match='{best_m}' ({best_r:.2f})")

asyncio.run(run_slot_tests())
