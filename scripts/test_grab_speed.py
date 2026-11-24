import time
from PIL import ImageGrab

t0 = time.time()
img = ImageGrab.grab(bbox=(100, 100, 400, 300))
t1 = time.time()
print(f"Grab time: {(t1 - t0)*1000:.1f}ms, size: {img.size}")
