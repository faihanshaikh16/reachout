Source of C:\Reachout\Reachout_User_Guide.pdf (built 2026-11-14).

chapters.json    the four chapters (HTML), written and fact-checked against the code by two agent workflows
build_guide.py   cover, contents, Quick start, Cheat sheet, styles; prints chapters.json to PDF (Chromium, 2 passes)
locate_pages.py  finds the page of every heading for the contents (needs pypdf)
guide_shots.py   re-takes the screenshots in shots\ from a demo instance (fictional data, nothing is sent)
overflow_check.py, contact_sheet.py, pdf_pages.py   layout checks (contact_sheet / pdf_pages need pypdfium2 + pillow)

Rebuild (absolute paths: build_guide.py fails with a relative guide folder; the <empty temp dir> must be a new folder,
never %LOCALAPPDATA%\Reachout, because guide_shots.py runs a throwaway demo instance in it):
  C:\build\venv-sitecheck\Scripts\python.exe -I C:\build\work\wt-sitecheck\tools\reachout\docs\guide\guide_shots.py <empty temp dir> C:\build\work\wt-sitecheck\tools\reachout\docs\guide\shots
  C:\build\venv-sitecheck\Scripts\python.exe -I C:\build\work\wt-sitecheck\tools\reachout\docs\guide\build_guide.py C:\build\work\wt-sitecheck\tools\reachout\docs\guide C:\Reachout\Reachout_User_Guide.pdf <python with pypdf>
When the app changes, update the affected passages in chapters.json first (labels must match reachout\static\app.js).
