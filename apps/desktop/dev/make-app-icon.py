# Rebuild the macOS app icon so macOS 26 (Tahoe) shows it full size instead of shrinking it onto a grey plate.
# Tahoe only leaves a legacy .icns alone when its artwork is an opaque squircle on Apple's grid
# (824 px shape with a 100 px margin on a 1024 canvas); the original glass tile was ~99 % opaque with a rounder corner.
# Usage: python3 dev/make-app-icon.py ../../assets/brand/hikari-app-icon-1024.png ../../assets/brand/hikari-app-icon-macos-1024.png
#        pnpm tauri icon ../../assets/brand/hikari-app-icon-macos-1024.png   (then keep only the files already in src-tauri/icons)
# Needs Pillow (pip install pillow).
import sys
from PIL import Image
src_path, out_path = sys.argv[1], sys.argv[2]
N, SS, C, R, EXP = 1024, 4, 512, 412, 5.0   # Apple macOS grid: 824 px squircle, 100 px margin
src = Image.open(src_path).convert("RGBA")
k = 1.03; size = round(N * k)
big = src.resize((size, size), Image.LANCZOS); off = (N - size) // 2
edge = src.getpixel((512, 120))
canvas = Image.new("RGBA", (N, N), edge[:3] + (255,))
canvas.alpha_composite(big, (off, off))
M = N * SS; m = Image.new("L", (M, M), 0); px = m.load(); r = R * SS; c = C * SS
for y in range(M):
    dy = abs((y + 0.5 - c) / r) ** EXP
    if dy > 1: continue
    w = int(r * (1 - dy) ** (1 / EXP))
    for x in range(c - w, c + w): px[x, y] = 255
mask = m.resize((N, N), Image.BOX)
rgb = canvas.convert("RGB")
out = Image.merge("RGBA", (*rgb.split(), mask)); out.save(out_path)
a = out.split()[3]
print("bbox", a.getbbox(), "edge", [a.getpixel((x, 512)) for x in (99, 100, 101, 102, 110)], "diag", next(t for t in range(512) if a.getpixel((t, t)) > 200))
