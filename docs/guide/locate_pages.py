"""Print {marker_id: page_number} for the invisible @@id@@ markers in a PDF (used to fill the contents page)."""

import json
import re
import sys

from pypdf import PdfReader

found: dict[str, int] = {}
for number, page in enumerate(PdfReader(sys.argv[1]).pages, start=1):
    for match in re.finditer(r"@@([A-Za-z0-9_-]+)@@", page.extract_text() or ""):
        found.setdefault(match.group(1), number)
print(json.dumps(found))
