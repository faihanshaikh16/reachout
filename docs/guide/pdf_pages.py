"""Render selected PDF pages to PNG for a visual check: python pdf_pages.py <pdf> <out_dir> <first> <last> [scale]
Also prints the page count."""

import sys
from pathlib import Path

import pypdfium2 as pdfium

pdf = pdfium.PdfDocument(sys.argv[1])
out = Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
first, last = int(sys.argv[3]), int(sys.argv[4])
scale = float(sys.argv[5]) if len(sys.argv) > 5 else 1.0
print("pages:", len(pdf))
for number in range(first, min(last, len(pdf)) + 1):
    image = pdf[number - 1].render(scale=scale).to_pil()
    target = out / f"p{number:02d}.png"
    image.save(target)
    print(target.name, image.size)
