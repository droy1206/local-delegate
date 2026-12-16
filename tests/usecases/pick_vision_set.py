# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""Pick a fixed vision test set (graded by eye from contact_sheet.jpg; captions are album names, not ground truth) from the photo pipeline's plan (run once; output is committed as vision_set.json).

Photos whose ORIGINAL file name was a human caption (captions.py) give a reference description;
original names starting with "Screenshot" give a known kind. Paths point at the current (moved) files.
"""
import csv, json, os, random, re, sys
sys.path.insert(0, r"C:\dev\file-organizer")
from captions import caption

IMG = {".jpg", ".jpeg", ".png", ".heic", ".webp"}
rows = list(csv.DictReader(open(r"C:\dev\file-organizer\photos-plan.tsv", encoding="utf-8-sig"), delimiter="\t"))
capt, shots = [], []
for r in rows:
    src, dst = r["src"], r["dst"]
    ext = os.path.splitext(dst)[1].lower()
    if ext not in IMG or not os.path.exists(dst):
        continue
    stem = os.path.splitext(os.path.basename(src))[0]
    if stem.lower().startswith("screenshot"):
        shots.append({"path": dst, "kind": "screenshot", "caption": None})
    else:
        c = caption(stem)
        if c and len(c.split()) >= 2:
            capt.append({"path": dst, "kind": "photo?", "caption": c})
SENSITIVE = re.compile(r"(?i)licen[cs]e|passport|id|card|bank|statement|account|login|password|tax|sin")
shots = [s for s in shots if not SENSITIVE.search(os.path.basename(s["path"]))]
random.seed(7)
seen, pc = set(), []
for c in random.sample(capt, len(capt)):          # one photo per original album/caption
    if c["caption"] not in seen:
        seen.add(c["caption"]); pc.append(c)
sel = pc[:9] + random.sample(shots, 5)
out = os.path.join(os.path.dirname(__file__), "vision_set.json")
json.dump(sel, open(out, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
print(f"{len(capt)} captioned, {len(shots)} screenshots -> {len(sel)} picked")
for s in sel:
    print(f"  {s['kind']:<10} {str(s['caption']):<35} {os.path.basename(s['path'])[:70]}")

from PIL import Image, ImageDraw, ImageOps
try:
    import pillow_heif; pillow_heif.register_heif_opener()
except ImportError:
    pass
W, H, cols = 360, 270, 5
sheet = Image.new("RGB", (W * cols, H * ((len(sel) + cols - 1) // cols)), "white")
for i, s in enumerate(sel):
    im = ImageOps.exif_transpose(Image.open(s["path"])).convert("RGB"); im.thumbnail((W - 6, H - 24))
    x, y = (i % cols) * W, (i // cols) * H
    sheet.paste(im, (x + 3, y + 22)); ImageDraw.Draw(sheet).text((x + 6, y + 4), f"#{i + 1}", fill="red")
sheet.save(os.path.join(os.path.dirname(__file__), "contact_sheet.jpg"), quality=80)
