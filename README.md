# Reachout

> **About this repo.** Reachout runs next to two sibling packages that are not in this repo: `sitecheck`
> (website health check) and `mapsscraper` (Google Maps lookups). `pytest.ini` and `run.py` expect them at
> `../sitecheck` and `../../src`, i.e. this folder sits at `tools/reachout` inside that layout. All user data
> (database, settings, keys, WhatsApp login) lives in `%LOCALAPPDATA%\Reachout` and is never part of the code.

A small local web app for the website-care outreach pilot. It replaces the "auto reachout tool" Excel workbook:
import sitecheck findings, let Gemini draft a short message per lead, approve each one, and let the app send them in
the background by WhatsApp Web or email, with a real check that each message went out.

Internal tool, never packaged. The ready-to-use copy is `C:\Reachout` (own Python environment `C:\Reachout\.venv`,
Desktop icon **Reachout**); the development copy in `C:\build\work\wt-sitecheck\tools\reachout` runs on
`C:\build\venv-sitecheck`. Both use the same data: everything Reachout stores (database, settings incl. your Gemini
key and SMTP password, the WhatsApp login) lives in `%LOCALAPPDATA%\Reachout`.

## Start
Double-click the **Reachout** icon on the Desktop (or `run_reachout.bat`). It opens `http://127.0.0.1:8765` in your
browser (if Reachout is already running it just opens the page). Close the black window titled "Reachout - close this
window to stop Reachout" to stop it.

Optional: `install_autostart.bat` starts it in the background at every Windows login (`uninstall_autostart.bat`
removes that). It only sends inside the send window and only while **Start sending** is on, and keeps the laptop and
screen awake only during the window.

## First-time setup (Settings tab)
1. **You**: your name, business, city, street address, phone, email, website. These go into every message.
2. **Testing**: your own WhatsApp number and email. Keep **Test mode** on until the self-tests pass.
3. **Gemini**: a new API key (replace the one that was in the old workbook) and the model (default
   `gemini-3.5-flash-lite`). Without a key the app uses fixed wording built from sitecheck's texts.
   Optional: a ChatGPT key from platform.openai.com in Settings > AI (keep **Take turns** selected to use both).
4. **Email (SMTP)**: the outreach mailbox on your separate domain (host, port 465 SSL or 587 STARTTLS, user,
   app password, from address).
5. **Send** tab: **Open WhatsApp window**, then on your phone WhatsApp > Linked devices > Link a device and scan the
   QR code. Then **WhatsApp self-test to my number** and **Send a test email to me**, and/or **Add a test lead** and
   take it through draft > approve > send. When that works, switch Test mode off.

## Daily routine
1. Scrape a targeting with MapsScraper and export it (.xlsx). Do not edit or copy the file.
2. **Leads & review**: paste the export file's path, **Import**. Every row becomes a lead with its address, PIN code,
   rating, reviews, opening hours and social links; the box under the toolbar says where each row went and why
   (importing the same file again changes nothing; an overlapping export updates the same places by Google place id).
   - No website (or only a Facebook / Instagram page): **Ready to draft** with the *no-website message* (offers a
     free sample of a simple website, uses the Google rating).
   - A real website: **Needs scan**. Click **Export leads that need a scan**, run the shown `run_sitecheck.bat scan`
     command, import the folder it makes. Leads with a real problem become ready with the *website-problem message*.
   - Skipped, with the reason shown: no phone or email, permanently closed, same phone number as another branch
     (one message per number), same brand website as another branch (franchise), no real problems found.
     **Un-skip** brings any of them back.
   - The old `.xlsm` and sitecheck folders import the same way; already-messaged contacts are never messaged again.
3. Narrow the list with the boxes under the stage buttons (import, kind of message, PIN code, minimum reviews, most
   reviews first), then **Draft all ready** or draft lead by lead. Website leads get their draft in the website's
   language (English site: English; Marathi site: Marathi + English; Hindi site: Hindi + English); no-website leads
   in English. You can change the language per lead.
4. Read every draft, edit if needed, **Approve**. Nothing is sent without your approval.
5. **Send** tab: **Start sending**. Approved messages go out during the window (default Mon-Sat 10:00-18:30 IST), up
   to the daily caps (WhatsApp 50, email 25), spread evenly over the rest of the day.
6. When someone answers, open their lead and click Replied / Interested / Not interested / Said stop. "Said stop"
   puts them on the Do-Not-Contact list. Messages that got an Interested reply become examples for new drafts.
   For a website lead that replied or is interested, **Make one-page report** writes its report (HTML + PDF, fixed
   wording, no AI) into its scan folder; reports are never made in bulk.
7. **Follow-ups** tab: one follow-up per lead once it is due (WhatsApp after 3 days, email after 5); draft, review,
   approve as usual. The table there shows which message angle gets replies (small numbers say little).

Any lead with a website but no sitecheck findings: **Export leads that need a scan** writes a CSV and shows the
sitecheck command (`scan` only: no reports); import the result folder afterwards.

**Replies on WhatsApp** are read for you: Reachout looks at the last message in each WhatsApp chat list every 30 minutes
during the send window (or when you click **Check replies now** on the Send tab). It never opens a chat, so the other
person does not see blue ticks. A new reply moves the lead to **New replies** on the Leads tab, with an AI suggestion
(Interested / Not interested / Stop) that you accept or change. A clear "stop" goes straight to Do-Not-Contact.
Email replies are still marked by hand.

## Safety rules built in
- A message counts as sent only when WhatsApp shows the sent bubble with a tick (or the mail server accepted it).
- Every message is claimed in the database before it goes out; one first message and one follow-up per lead, ever.
  If the app stops mid-send, the message shows **Check manually** and is never resent automatically.
- WhatsApp pauses itself on the QR / login screen, a block or limit screen, or 3 problems in a row; email pauses on a
  login error. Fix the cause, then **Resume** on the Send tab.
- The guard rejects drafts with links, phone numbers, fear words, Google-ranking claims or claims not backed by the
  lead's findings; then the fixed template is used. Findings that need a manual check are never put in messages.
- WhatsApp's terms do not allow bulk automated messaging, and WhatsApp limits messages to people who have not
  replied. Expect risk to the number at high volume; a separate WhatsApp Business number is safer.

## When WhatsApp Web changes
All selectors and screen texts are at the top of `reachout/whatsapp.py` (`SEL`, `TEXTS`). The self-test result shows
which selectors matched.

## Email: mailboxes and warm-up
- Email goes out from one or more mailboxes. Mailbox 1 is your old SMTP setting. Add more on the **Send** tab (up to 15).
- A new mailbox does not send outreach at once. For its first 14 days it only warms up: the app sends friendly
  test mails between your mailboxes and your Gmail partner, so the mail providers learn that it is real.
- Then the daily limit grows: 5 a day in week 3, 10 in week 4, 15 in week 5, then +5 a week up to 30.
- Warm-up mail runs only inside the send window, and only while **Start sending** is on.
- Every 15 minutes the app checks each mailbox: it moves warm-up mail out of spam, marks it read and sometimes
  replies. Your real mail is never touched.
- The Send tab shows each mailbox's day, today's limits, the spam rate of the last 7 days and the inbox check.
- With only one mailbox and no partner, nothing is warmed up. Add a Gmail partner (app password) first.
- If a mailbox's login fails, or 3 sends fail in a row, only that mailbox pauses. Fix it, then **Resume**.
- Each email uses the mailbox with room left and the fewest sent today. Follow-ups use the first email's mailbox.

## Tests
`C:\build\venv-sitecheck\Scripts\python.exe -m pytest` from `tools\reachout` (fast, no network).
