"""Contact sheets of a PDF: 12 page thumbnails per PNG (4 x 3), numbered, for a quick layout check.
usage: python contact_sheet.py <pdf> <out_dir> [per_sheet=12] [cols=4] [scale=0.42]"""

import sys
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageDraw

pdf = pdfium.PdfDocument(sys.argv[1])
out = Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
per = int(sys.argv[3]) if len(sys.argv) > 3 else 12
cols = int(sys.argv[4]) if len(sys.argv) > 4 else 4
scale = float(sys.argv[5]) if len(sys.argv) > 5 else 0.42
pages = [pdf[i].render(scale=scale).to_pil() for i in range(len(pdf))]
w, h = pages[0].size
rows = (per + cols - 1) // cols
for sheet_no, start in enumerate(range(0, len(pages), per), start=1):
    sheet = Image.new("RGB", (cols * (w + 10) + 10, rows * (h + 26) + 10), "#9aa4b2")
    draw = ImageDraw.Draw(sheet)
    for k, page in enumerate(pages[start:start + per]):
        x = 10 + (k % cols) * (w + 10)
        y = 10 + (k // cols) * (h + 26)
        sheet.paste(page, (x, y + 16))
        draw.text((x, y), f"p{start + k + 1}", fill="black")
    target = out / f"sheet{sheet_no:02d}.png"
    sheet.save(target)
    print(target.name, sheet.size)
print("pages:", len(pages))
