"""Assemble the Reachout user guide from chapters.json and print it to PDF with Chromium.

Two passes: pass 1 prints with invisible @@id@@ markers in every heading; locate_pages.py (pypdf) finds the page of
each marker; pass 2 prints the same layout with the real page numbers in the contents list (markers removed: they
are absolutely positioned, so removing them does not move anything).

usage: python -I build_guide.py <guide_dir> <out.pdf> <python_with_pypdf>
"""

import html as htmllib
import json
import re
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

GUIDE = Path(sys.argv[1])
OUT = Path(sys.argv[2])
PYPDF_PY = sys.argv[3]
LOCATE = GUIDE / "locate_pages.py"

CSS = r"""
@page { size: A4; margin: 15mm 15mm 17mm 15mm; }
* { box-sizing: border-box; }
html { font-family: "Segoe UI", "Nirmala UI", Arial, sans-serif; font-size: 9.6pt; line-height: 1.42; color: #1d2330;
  -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { margin: 0; counter-reset: chap; }
a { color: #1a5fb4; text-decoration: none; }
h2 { font-size: 20pt; line-height: 1.2; color: #12417f; margin: 0 0 12pt; padding-bottom: 5pt;
  border-bottom: 2.5px solid #1a5fb4; position: relative; }
section.numbered { counter-increment: chap; }
section.numbered > h2::before { content: counter(chap) ".  "; color: #1a5fb4; }
h3 { font-size: 13pt; color: #12417f; margin: 14pt 0 5pt; break-after: avoid; position: relative; }
h4 { font-size: 11pt; color: #233; margin: 12pt 0 4pt; break-after: avoid; position: relative; }
p { margin: 0 0 7pt; orphans: 3; widows: 3; }
ul, ol { margin: 0 0 8pt; padding-left: 20pt; }
li { margin: 2pt 0; orphans: 2; widows: 2; }
section.chapter { break-before: page; }
.mk { position: absolute; left: 0; top: 0; font-size: 2px; line-height: 1; color: #ffffff; white-space: nowrap; }
ol.steps { counter-reset: step; list-style: none; padding-left: 0; }
ol.steps > li { counter-increment: step; position: relative; padding: 3pt 0 3pt 30pt; margin: 3pt 0; }
ol.steps > li::before { content: counter(step); position: absolute; left: 0; top: 2pt; width: 20pt; height: 20pt;
  border-radius: 50%; background: #1a5fb4; color: #fff; font-weight: 700; font-size: 9.5pt; text-align: center;
  line-height: 20pt; }
.callout { margin: 9pt 0; padding: 7pt 10pt 7pt 12pt; border-left: 4px solid; border-radius: 4px; break-inside: avoid; }
.callout p:last-child { margin-bottom: 0; }
.callout.tip { background: #eef6ee; border-color: #1a7f37; }
.callout.note { background: #eef3fb; border-color: #1a5fb4; }
.callout.warn { background: #fff7e6; border-color: #b7791f; }
.callout.stop { background: #fdecec; border-color: #c62828; }
figure.shot { margin: 10pt 0 12pt; text-align: center; break-inside: avoid; }
figure.shot img { max-width: 90%; max-height: 150mm; border: 1px solid #cfd6e2; border-radius: 6px; }
figure.shot.small img { max-width: 66%; }
figcaption { font-size: 8.6pt; color: #5b6475; margin-top: 4pt; text-align: center; }
table.ref { width: 100%; border-collapse: collapse; margin: 6pt 0 10pt; font-size: 8.8pt; }
table.ref th { background: #e9eef6; text-align: left; font-weight: 600; }
table.ref th, table.ref td { border: 1px solid #d5dbe5; padding: 4pt 6pt; vertical-align: top; }
table.ref tr { break-inside: avoid; }
table.ref .ui, table.ref .status { display: inline; white-space: normal; -webkit-box-decoration-break: clone;
  box-decoration-break: clone; }
table.ref code { overflow-wrap: break-word; }
thead { display: table-header-group; }
.ui { display: inline-block; padding: 0 4pt; border: 1px solid #b9c3d3; border-radius: 4px; background: #f4f6fa;
  font-weight: 600; font-size: 0.93em; line-height: 1.35; white-space: nowrap; }
.status { display: inline-block; padding: 0 5pt; border-radius: 9pt; background: #edf0f5; font-size: 0.92em;
  font-style: italic; white-space: nowrap; }
code { font-family: Consolas, "Cascadia Mono", monospace; font-size: 0.9em; background: #f2f4f8; padding: 0 2pt;
  border-radius: 3px; overflow-wrap: anywhere; }
pre.cmd { font-family: Consolas, "Cascadia Mono", monospace; font-size: 8.6pt; background: #1f2633; color: #e8edf5;
  padding: 7pt 9pt; border-radius: 5px; white-space: pre-wrap; word-break: break-all; break-inside: avoid; }
kbd { font-family: inherit; border: 1px solid #b9c3d3; border-bottom-width: 2px; border-radius: 3px; padding: 0 3pt;
  font-size: 0.9em; }
/* cover */
.cover { height: 262mm; display: flex; flex-direction: column; break-after: page; }
.cover .band { background: #12417f; color: #fff; padding: 26mm 14mm 14mm; border-radius: 0 0 10px 10px; }
.cover h1 { font-size: 36pt; margin: 0 0 4pt; letter-spacing: 0.5pt; }
.cover .sub { font-size: 14pt; opacity: 0.92; margin: 0; }
.cover .meta { margin: 12mm 14mm 6mm; font-size: 10.5pt; color: #39445a; }
.cover .meta p { margin: 0 0 3pt; }
.cover .pic { margin: 2mm 14mm 0; text-align: center; }
.cover .pic img { width: 100%; max-height: 120mm; object-fit: contain; border: 1px solid #cfd6e2; border-radius: 8px; }
.cover .foot { margin-top: auto; padding: 0 14mm; font-size: 8.8pt; color: #6b7487; }
/* contents */
.toc { break-after: page; }
.toc h2::before { content: none !important; }
.toc ol { list-style: none; padding: 0; margin: 0; }
.toc li { margin: 0; }
.toc .l2 { font-weight: 700; font-size: 11pt; margin-top: 8pt; }
.toc .l3 { padding-left: 16pt; font-size: 9.6pt; }
.toc a { display: flex; color: #1d2330; }
.toc a .t { flex: 0 1 auto; }
.toc a .dots { flex: 1 1 auto; border-bottom: 1px dotted #9aa4b2; margin: 0 4pt 3.5pt; }
.toc a .pg { flex: 0 0 auto; min-width: 16pt; text-align: right; }
/* flow diagram */
.flow { margin: 8pt 0 12pt; text-align: center; break-inside: avoid; }
.flow svg { width: 100%; height: auto; }
/* cheat sheet */
.cheat h3 { margin-top: 10pt; }
.cheat .cols { display: grid; grid-template-columns: 1fr 1fr; gap: 8pt 14pt; }
.cheat table.ref { font-size: 8.6pt; margin-bottom: 6pt; }
.cheat p, .cheat li { font-size: 9.3pt; }
"""

FLOW_SVG = """<div class="flow"><svg viewBox="0 0 700 232" xmlns="http://www.w3.org/2000/svg" role="img"
 aria-label="How leads flow: MapsScraper, sitecheck, Reachout drafts, you approve, Reachout sends, replies come back">
<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
<path d="M0,0 L10,5 L0,10 z" fill="#1a5fb4"/></marker>
<marker id="arrred" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
<path d="M0,0 L10,5 L0,10 z" fill="#c62828"/></marker></defs>
<g font-family="Segoe UI, Arial, sans-serif" text-anchor="middle">
<g><rect x="2" y="10" width="124" height="96" rx="10" fill="#eef3fb" stroke="#1a5fb4" stroke-width="1.5"/>
<text x="64" y="38" font-size="13" font-weight="700" fill="#12417f">1. MapsScraper</text>
<text x="64" y="60" font-size="11" fill="#1d2330">finds local</text><text x="64" y="76" font-size="11" fill="#1d2330">businesses</text>
<text x="64" y="92" font-size="11" fill="#1d2330">(name, phone, site)</text></g>
<g><rect x="146" y="10" width="124" height="96" rx="10" fill="#eef3fb" stroke="#1a5fb4" stroke-width="1.5"/>
<text x="208" y="38" font-size="13" font-weight="700" fill="#12417f">2. sitecheck</text>
<text x="208" y="60" font-size="11" fill="#1d2330">checks each website</text><text x="208" y="76" font-size="11" fill="#1d2330">from the outside,</text>
<text x="208" y="92" font-size="11" fill="#1d2330">1-page report</text></g>
<g><rect x="290" y="10" width="124" height="96" rx="10" fill="#e8f4ec" stroke="#1a7f37" stroke-width="1.5"/>
<text x="352" y="38" font-size="13" font-weight="700" fill="#14612a">3. Reachout</text>
<text x="352" y="60" font-size="11" fill="#1d2330">imports findings,</text><text x="352" y="76" font-size="11" fill="#1d2330">Gemini drafts one</text>
<text x="352" y="92" font-size="11" fill="#1d2330">message per lead</text></g>
<g><rect x="434" y="10" width="124" height="96" rx="10" fill="#fff7e6" stroke="#b7791f" stroke-width="1.5"/>
<text x="496" y="38" font-size="13" font-weight="700" fill="#7a4f0e">4. You approve</text>
<text x="496" y="60" font-size="11" fill="#1d2330">read, edit and</text><text x="496" y="76" font-size="11" fill="#1d2330">approve every</text>
<text x="496" y="92" font-size="11" fill="#1d2330">message</text></g>
<g><rect x="578" y="10" width="120" height="96" rx="10" fill="#e8f4ec" stroke="#1a7f37" stroke-width="1.5"/>
<text x="638" y="38" font-size="13" font-weight="700" fill="#14612a">5. Reachout</text>
<text x="638" y="54" font-size="13" font-weight="700" fill="#14612a">sends</text>
<text x="638" y="74" font-size="11" fill="#1d2330">WhatsApp / email,</text><text x="638" y="90" font-size="11" fill="#1d2330">checks it went out</text></g>
<line x1="126" y1="58" x2="144" y2="58" stroke="#1a5fb4" stroke-width="2" marker-end="url(#arr)"/>
<line x1="270" y1="58" x2="288" y2="58" stroke="#1a5fb4" stroke-width="2" marker-end="url(#arr)"/>
<line x1="414" y1="58" x2="432" y2="58" stroke="#1a5fb4" stroke-width="2" marker-end="url(#arr)"/>
<line x1="558" y1="58" x2="576" y2="58" stroke="#1a5fb4" stroke-width="2" marker-end="url(#arr)"/>
<path d="M638,106 L638,150" stroke="#1a5fb4" stroke-width="2" fill="none" marker-end="url(#arr)"/>
<rect x="150" y="152" width="548" height="74" rx="10" fill="#fdf0f0" stroke="#c62828" stroke-width="1.5"/>
<text x="424" y="178" font-size="13" font-weight="700" fill="#8e1c1c">6. Replies come to your phone / mailbox</text>
<text x="424" y="198" font-size="11" fill="#1d2330">You mark each one in Reachout: Replied, Interested, Not interested, Said stop.</text>
<text x="424" y="215" font-size="11" fill="#1d2330">No answer after a few days? Reachout offers one follow-up for you to approve.</text>
<path d="M352,152 L352,110" stroke="#c62828" stroke-width="1.5" fill="none" stroke-dasharray="5 4"
 marker-end="url(#arrred)"/>
<text x="344" y="128" font-size="10" fill="#8e1c1c" text-anchor="end">Interested replies teach</text>
<text x="344" y="141" font-size="10" fill="#8e1c1c" text-anchor="end">the next drafts</text>
</g></svg></div>"""

QUICK = """<section class="chapter" id="quick"><h2>Quick start</h2>
<p>The whole setup on one page. Each step is explained in detail in the chapters that follow. If Reachout is already set up for you, check your settings on the <span class="ui">Settings</span> tab and carry on from step 8.</p>
<ol class="steps">
<li><strong>Start Reachout.</strong> Double-click the <strong>Reachout</strong> icon on your Desktop (or
<code>Start Reachout.bat</code> in <code>C:\\Reachout</code>). Your browser opens Reachout at <code>http://127.0.0.1:8765</code>.
A small black window titled <em>Reachout - close this window to stop Reachout</em> waits in the taskbar: leave it
open, because closing it stops Reachout.</li>
<li><strong>Fill in Settings.</strong> On the <span class="ui">Settings</span> tab fill in <em>You</em> (your name, business,
city, address), <em>Testing</em> (your own WhatsApp number and email; leave
<span class="ui">Test mode: only send to my own number / email</span> ticked),
<em>Gemini</em> (your API key) and <em>Email (SMTP)</em> (your outreach mailbox). Click <span class="ui">Save settings</span>.</li>
<li><strong>Link WhatsApp.</strong> On the <span class="ui">Send</span> tab click <span class="ui">Open WhatsApp window (scan the QR code once)</span>.
On your phone open WhatsApp, go to <em>Linked devices</em>, tap <em>Link a device</em> and scan the QR code in the new window. When your chats appear there, click the button again: the Send tab then shows the state <span class="status">ready</span>.</li>
<li><strong>Run the self-tests.</strong> Click <span class="ui">WhatsApp self-test to my number</span> and
<span class="ui">Send a test email to me</span>, one at a time: the line under the buttons shows only the latest result, so read it before you start the next test.</li>
<li><strong>Try a test lead.</strong> Click <span class="ui">Add a test lead (my own contacts)</span>. On
<span class="ui">Leads &amp; review</span> (filter <span class="ui">To do</span>) click <span class="ui">Draft message</span> on it,
read the draft and click <span class="ui">Approve</span>.</li>
<li><strong>Start sending.</strong> On the <span class="ui">Send</span> tab click <span class="ui">Start sending</span>. Inside the
send window (Monday to Saturday, 10:00 to 18:30) the test message arrives on your own phone, and the card shows
<span class="status">sent</span>.</li>
<li><strong>Go live.</strong> On <span class="ui">Settings</span> untick <span class="ui">Test mode: only send to my own number / email</span>, set <span class="ui">WhatsApp messages per day</span> to about 10 to 15 for the first week, and click
<span class="ui">Save settings</span>.</li>
<li><strong>Every day:</strong> run sitecheck on new leads, then on <span class="ui">Leads &amp; review</span> paste the result
folder into the box and click <span class="ui">Import</span>, then <span class="ui">Draft all ready</span>. Read every draft,
edit it if needed and click <span class="ui">Approve</span>. Reachout sends the approved messages through the day.</li>
<li><strong>When someone answers:</strong> open their card and click <span class="ui">Replied</span>,
<span class="ui">Interested</span>, <span class="ui">Not interested</span> or <span class="ui">Said stop</span>.</li>
<li><strong>Follow-ups:</strong> on the <span class="ui">Follow-ups</span> tab click <span class="ui">Draft follow-up</span>
for each lead that is due, then approve it like any other message.</li>
</ol>
<div class="callout stop"><strong>Important:</strong> nothing is ever sent without your <span class="ui">Approve</span>.
Keep <span class="ui">Test mode: only send to my own number / email</span> ticked until the self-tests and the test lead have worked.</div>
</section>"""

CHEAT = """<section class="chapter cheat" id="cheatsheet"><h2>Cheat sheet</h2>
<div class="cols"><div>
<h3>Every day</h3>
<ol>
<li>Run sitecheck on the new leads.</li>
<li><span class="ui">Leads &amp; review</span>: paste the sitecheck folder, <span class="ui">Import</span>.</li>
<li><span class="ui">Draft all ready</span>; wait for the drafts.</li>
<li>Read each draft, edit, <span class="ui">Approve</span> (or <span class="ui">Reject</span> / <span class="ui">Re-draft</span>).
Not worth contacting? <span class="ui">Skip this lead</span> (undo with <span class="ui">Un-skip</span> under <span class="ui">Skipped</span>).</li>
<li>Leave <span class="ui">Start sending</span> on: messages go out through the send window.</li>
<li>Glance at the <span class="ui">Send</span> tab: any channel <span class="status">paused</span>?</li>
<li>Filter <span class="ui">To do</span>: answer any <span class="status">check manually</span>.</li>
<li>Mark answers: <span class="ui">Replied</span> / <span class="ui">Interested</span> / <span class="ui">Not interested</span> / <span class="ui">Said stop</span>.</li>
<li><span class="ui">Follow-ups</span> tab: <span class="ui">Draft follow-up</span> for leads that are due, then approve.</li>
</ol>
<h3>Message statuses</h3>
<table class="ref"><thead><tr><th>Status</th><th>What to do</th></tr></thead><tbody>
<tr><td><span class="status">draft</span></td><td>Read, edit, <span class="ui">Approve</span> or <span class="ui">Reject</span></td></tr>
<tr><td><span class="status">approved</span></td><td>Nothing: it goes out in the send window</td></tr>
<tr><td><span class="status">sending</span></td><td>Nothing: it is going out right now</td></tr>
<tr><td><span class="status">sent</span></td><td>Wait for an answer, then mark it</td></tr>
<tr><td><span class="status">failed</span></td><td>Not sent. <span class="ui">Try again</span> or <span class="ui">Reject</span></td></tr>
<tr><td><span class="status">check manually</span></td><td>Look at the chat / Sent folder, then <span class="ui">It was sent</span> or <span class="ui">It was NOT sent</span></td></tr>
<tr><td><span class="status">not on wa</span></td><td>Number is not on WhatsApp: <span class="ui">Draft an email instead</span> if there is an email</td></tr>
</tbody></table>
</div><div>
<h3>When a channel is paused</h3>
<table class="ref"><thead><tr><th>Reason shown</th><th>What to do</th></tr></thead><tbody>
<tr><td>scan the QR code in the WhatsApp window</td><td><span class="ui">Open WhatsApp window</span>, scan with your phone (Linked devices), then click it again (or <span class="ui">Resume</span>)</td></tr>
<tr><td>WhatsApp shows a block / limit screen</td><td>Stop. Look at the WhatsApp window and your phone first. Reachout has
also switched off <span class="ui">Send by WhatsApp</span> in Settings: tick it again only when it is safe, save, then
<span class="ui">Resume</span></td></tr>
<tr><td>3 problems in a row</td><td>Read the <em>Activity</em> log, fix the cause, click <span class="ui">Resume</span></td></tr>
<tr><td>SMTP login refused</td><td>Fix the mailbox settings, <span class="ui">Save settings</span>, <span class="ui">Resume</span></td></tr>
</tbody></table>
<h3>Defaults (change in Settings)</h3>
<table class="ref"><tbody>
<tr><td>Send window</td><td>Mon-Sat, 10:00-18:30 (IST)</td></tr>
<tr><td>WhatsApp per day / gap</td><td>50 / at least 120 seconds</td></tr>
<tr><td>Emails per day / gap</td><td>25 / at least 180 seconds</td></tr>
<tr><td>Follow-up after</td><td>3 days (WhatsApp), 5 days (email)</td></tr>
<tr><td>Test mode / sending</td><td>on / paused, until you change them</td></tr>
</tbody></table>
<h3>Where things are</h3>
<table class="ref"><tbody>
<tr><td>Start it</td><td>Desktop icon <strong>Reachout</strong> (page: <code>http://127.0.0.1:8765</code>)</td></tr>
<tr><td>Stop it</td><td>Close the black window <em>Reachout - close this window to stop Reachout</em></td></tr>
<tr><td>The app</td><td><code>C:\\Reachout</code> (guide, README.txt)</td></tr>
<tr><td>sitecheck</td><td><code>C:\\Reachout\\tools\\sitecheck</code></td></tr>
<tr><td>Your data</td><td><code>%LOCALAPPDATA%\\Reachout</code></td></tr>
<tr><td>Autostart on/off</td><td><code>install_autostart.bat</code> / <code>uninstall_autostart.bat</code> in <code>C:\\Reachout\\tools\\reachout</code></td></tr>
</tbody></table>
</div></div>
</section>"""


def strip_tags(text: str) -> str:
    return htmllib.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def prepare(chapter: dict, numbered: bool) -> tuple[str, list[tuple[int, str, str]]]:
    """Add ids + invisible markers to h2/h3; return (html, [(level, id, text)])."""
    cid = chapter["id"]
    heads: list[tuple[int, str, str]] = []
    html = chapter["html"].strip()
    # make sure the outer section has the right id and classes
    opening = re.search(r"<section([^>]*)>", html)
    own = re.search(r'class="([^"]*)"', opening.group(1)) if opening else None
    extra = [c for c in (own.group(1).split() if own else []) if c not in ("chapter", "numbered")]
    classes = " ".join(["chapter"] + (["numbered"] if numbered else []) + extra)
    html = re.sub(r"<section[^>]*>", f'<section class="{classes}" id="{cid}">', html, count=1)

    def h2(m: re.Match[str]) -> str:
        heads.append((2, f"ch-{cid}", strip_tags(m.group(2))))
        return f'<h2{m.group(1)}><span class="mk">@@ch-{cid}@@</span>{m.group(2)}</h2>'

    html = re.sub(r"<h2([^>]*)>(.*?)</h2>", h2, html, count=1, flags=re.S)
    counter = 0

    def h3(m: re.Match[str]) -> str:
        nonlocal counter
        counter += 1
        hid = f"{cid}-{counter}"
        heads.append((3, hid, strip_tags(m.group(2))))
        attrs = re.sub(r'\s*id="[^"]*"', "", m.group(1))
        return f'<h3 id="{hid}"{attrs}><span class="mk">@@{hid}@@</span>{m.group(2)}</h3>'

    html = re.sub(r"<h3([^>]*)>(.*?)</h3>", h3, html, flags=re.S)
    if "<!--FLOW-DIAGRAM-->" in html:
        html = html.replace("<!--FLOW-DIAGRAM-->", FLOW_SVG, 1)
    return html, heads


def limit_figures(parts: list[str], max_uses: int = 2) -> tuple[list[str], list[str]]:
    """Drop the 3rd and later use of the same screenshot (the review found some used three times)."""
    seen: dict[str, int] = {}
    dropped: list[str] = []

    def one(html: str) -> str:
        def repl(m: re.Match[str]) -> str:
            src = re.search(r'src="([^"]+)"', m.group(0))
            key = src.group(1) if src else ""
            seen[key] = seen.get(key, 0) + 1
            if key and seen[key] > max_uses:
                dropped.append(key)
                return ""
            return m.group(0)

        return re.sub(r"<figure\b.*?</figure>", repl, html, flags=re.S)

    return [one(p) for p in parts], dropped


def toc(heads: list[tuple[int, str, str]], pages: dict[str, int], numbers: dict[str, str]) -> str:
    items = []
    for level, hid, text in heads:
        page = str(pages.get(hid, "")) if pages else "000"
        label = f"{numbers[hid]}  {text}" if hid in numbers else text
        items.append(f'<li class="l{level}"><a href="#{hid if level == 3 else hid[3:]}"><span class="t">'
                     f"{htmllib.escape(label)}</span><span class=\"dots\"></span><span class=\"pg\">{page}</span></a></li>")
    return f'<section class="toc" id="contents"><h2>Contents</h2><ol>{"".join(items)}</ol></section>'


def document(body_parts: list[str], toc_html: str) -> str:
    cover = f"""<section class="cover">
<div class="band"><h1>Reachout</h1><p class="sub">User guide: import leads, draft with Gemini, approve,
send by WhatsApp and email, follow up</p></div>
<div class="meta"><p><strong>For:</strong> the person who runs the website-care outreach. No coding needed.</p>
<p><strong>Covers:</strong> Reachout 0.1 (November 2026), with sitecheck and MapsScraper for finding leads.</p>
<p><strong>Screenshots</strong> use made-up demo businesses and numbers.</p></div>
<div class="pic"><img src="shots/leads-overview.png" alt="The Leads &amp; review screen"></div>
<div class="foot">This guide lives next to the app in C:\\Reachout. Start Reachout with the Reachout icon on your Desktop.</div>
</section>"""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Reachout user guide</title>'
            f"<style>{CSS}</style></head><body>{cover}{toc_html}{''.join(body_parts)}</body></html>")


def render(html: str, pdf_path: Path) -> None:
    page_file = GUIDE / "guide.html"
    page_file.write_text(html, encoding="utf-8")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.goto(page_file.as_uri(), wait_until="load")
        page.wait_for_timeout(500)
        page.pdf(
            path=str(pdf_path), format="A4", print_background=True, prefer_css_page_size=True,
            display_header_footer=True, outline=True, tagged=True,
            header_template="<span></span>",
            footer_template=(
                '<div style="font-family:Segoe UI,Arial,sans-serif;font-size:7.5px;color:#7a8394;width:100%;'
                'padding:0 15mm;display:flex;justify-content:space-between;">'
                '<span>Reachout user guide</span><span><span class="pageNumber"></span> / '
                '<span class="totalPages"></span></span></div>'),
        )
        browser.close()


def main() -> None:
    chapters = json.loads((GUIDE / "chapters.json").read_text(encoding="utf-8"))
    parts: list[str] = []
    heads: list[tuple[int, str, str]] = []
    numbers: dict[str, str] = {}
    q_html, q_heads = prepare({"id": "quick", "html": QUICK}, numbered=False)
    parts.append(q_html)
    heads += q_heads
    for n, chapter in enumerate(chapters, start=1):
        c_html, c_heads = prepare(chapter, numbered=True)
        parts.append(c_html)
        numbers[c_heads[0][1]] = f"{n}."
        heads += c_heads
    s_html, s_heads = prepare({"id": "cheatsheet", "html": CHEAT}, numbered=False)
    parts.append(s_html)
    heads += [h for h in s_heads if h[0] == 2]
    parts, dropped = limit_figures(parts)
    if dropped:
        print("dropped repeated screenshots:", ", ".join(dropped))

    draft_pdf = GUIDE / "pass1.pdf"
    render(document(parts, toc(heads, {}, numbers)), draft_pdf)
    located = subprocess.run([PYPDF_PY, "-I", str(LOCATE), str(draft_pdf)], capture_output=True, text=True,
                             check=True)
    pages = json.loads(located.stdout)
    missing = [hid for _, hid, _ in heads if hid not in pages]
    final_parts = [re.sub(r'<span class="mk">@@[^@]+@@</span>', "", p) for p in parts]
    render(document(final_parts, toc(heads, pages, numbers)), OUT)
    print(json.dumps({"headings": len(heads), "missing_pages": missing, "pdf": str(OUT)}))


if __name__ == "__main__":
    main()
