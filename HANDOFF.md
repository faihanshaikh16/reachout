# Reachout - handoff for the next agent

## Update 2026-12-05 (18) - E-commerce section Part 1 (Amazon sellers inside Reachout, Local/E-commerce switch)
- **Status: DEPLOYED 2026-12-05 16:20 IST (user's go)**: 17 files copied to `C:\Reachout` (3 new + 14 changed, list below), hashes equal, package diff empty, `__pycache__` deleted. Backups `backups\pre-ecom-20261205-1620-code.zip` + `pre-ecom-20261205-1620.db` (via `backup_to`). Running instance (PID 28012) = OLD code until restarted: one restart + Ctrl+F5 needed. Guide copied (old kept as `Reachout_User_Guide-pre-ecom-20261205-1620.pdf`). Two fixes made just before deploy: strict one-word phone match (`jobleads._phone_name_match`: a one-word brand accepts a Maps place only when the name equals the brand after dropping pvt/private/ltd/limited/llp/inc/co/company/india/official/store/the/brand) and tidier no-AI wording in `writer.finding_words`. Suite 1218 passed (dev). Plan: `C:\Users\Huzefa\.claude\plans\i-want-to-make-enchanted-magpie-of-6c72f760-0c00-47a3-b285-8c52219afa6b.md` ("Shared contract"). Part 2 (Flipkart / Meesho, Shopify / D2C) is not started.
- **Deploy files (when the user says go):** NEW `reachout/amazon_score.py`, `reachout/ecomleads.py`, `reachout/segment.py`; CHANGED `config.py`, `importers.py`, `jobleads.py`, `jobstats.py`, `learning.py`, `reports.py`, `sender.py`, `server.py`, `steer.py`, `store.py`, `writer.py`, `static/app.js`, `static/app.css`, `static/index.html`. Back up first: `backups\pre-ecom-<stamp>-code.zip` + `.db`. One restart (migrations run in `ensure_schema`), then Ctrl+F5.
- What:
  - **Segment (no new column).** `segment.py`: `ECOM_SOURCES = ('jobs','amazon','flipkart','meesho','shopify')`, `segment_of(source)` gives `ecom` or `local`, `lead_segment(lead)`, `SEGMENT_SQL` (same idea as `market.MARKET_SQL`), `segment_clause(segment)` for the `?segment=local|ecom|all` filter, `AMAZON_CODE = 'amazon_audit'`.
  - **Amazon sellers.** `amazon_score.py`: `load_h10` reads Helium 10 Black Box `.xlsx` and `.csv`; `score_brands` groups by brand and scores findings with codes `few_images`, `low_rating`, `few_reviews` (the value is the H10 sales-to-reviews ratio), `short_title`, `fbm`, `falling_sales`; `fit_band` (good fit = India + ₹1-25 L a month + score >= 2). `ecomleads.py`: table `ecom_candidates` (brand_key UNIQUE with marketplace, findings JSON, `maps_tried_at`, `monthly_revenue`, status new / website_needed / no_contact / ready / imported / not_fit / skipped); `ensure_schema`, `latest_h10_file`, `score_file`, `list_candidates`, `counts`, `process` (website, email, Maps; reuses `jobleads.find_website` / `find_email`), `mark_not_fit` / `undo_not_fit`, `import_ready` (DNC skip; creates leads `source='amazon'`, `pitch='amazon_audit'`, stage ready; `extra` holds findings + sample ASIN/title). `DEFAULT_SKIP = Pesco, iScale, Tynor` (also `config.ecom.skip_brands`, editable on the page).
  - **Maps phone fallback.** `jobleads.MapsRun` is shared by `job_candidates` and `ecom_candidates` (one daily cap, 25-s spacing from `maps_gap_seconds`). When Maps matches the name, `import_ready` copies `phone_e164`. A phone-only row gets reason `phone only (WhatsApp)`. `stage_for` for e-commerce: ready with an email or a phone.
  - **Messages.** `importers.pitch_for`: amazon gives `amazon_audit`; amazon, flipkart and meesho never need a scan. `writer`: `finding_words`, `amazon_prompt(mkt, channel)` (2-3 real findings in plain words + free 1-page audit; WhatsApp and email versions), `amazon_template` (no AI), `amazon_subject`. Guards: no invented numbers or tool names; the brand name is used, never the product title. Hiring brands get a WhatsApp version too. Channel: e-commerce = email first, WhatsApp if there is only a phone. Gmail/Yahoo-only rule applies to local only. US postal-address rule applies to the whole e-commerce segment.
  - **Learning.** `learning.py`, `steer.py`: lessons and learning_reviews get a `segment` column (old rows = `all`, meaning local). E-commerce drafts read e-commerce lessons only. `POST /api/learning` takes `segment` in the body.
  - **Listing mini-audit PDF.** `reports.make_report` writes the "Listing mini-audit" (HTML + PDF) for `amazon_audit` leads to `data_dir()\amazon_audits\`. `can_report` is true when audit rows exist. Only on click for interested or replied leads.
  - **Jobs runner.** `JobsRunner` modes `ecom_score` (file path) and `ecom_contacts` (ids).
  - **API.** `GET /api/ecom`, `POST /api/ecom/run`, `POST /api/ecom/bulk` (only the given ids), `POST /api/ecom/<id>/not_fit` and `/not_fit_undo`, `POST /api/ecom/skip_list`, `GET /api/ecom/overview`. `?segment=` on `/api/leads`, `/api/followups`, `/api/learning`; `GET /api/leads` rows carry `segment`.
  - **Page.** The tab "Hiring brands" is now "E-commerce" (still `data-tab="jobs"`, `#tab-jobs`), with sub-tabs Overview / Hiring brands / Amazon sellers (`reachout.ecom.sub.v1`; filters in `reachout.ecom.filters.v1`). Segment switch "All | Local businesses | E-commerce" on Dashboard, Leads, Follow-ups and Learning (`reachout.segment.v1`, default All, sent as `?segment=` except for All).
- Review fixes (6): `can_report` true for amazon audit rows; learning segment test added; finding_words review count read from `extra.reviews` (not the ratio); US postal rule covers the whole e-commerce segment; DNC skip on amazon import; `maps_gap_seconds` passed through.
- Rehearsal on a live-DB copy (`store.connect` / `backup_to` only, copy deleted afterwards): stages and messages unchanged (hash e3509048c512); 192 job leads now segment ecom; all lessons local; a second start changed nothing. Real H10 back-supports file: 67 brands, 12 good fit; with Maps off, 4 ready (Vissco, Leeford, FOVERA, KosmoCare).
- Known open:
  - Hiring brands spends Maps lookups on sites with no email.
  - `jobleads.import_ready` has no DNC check (draft refuses it).
  - Overview `contact_found` counts phones that did not match.
  - The "On skip list" label also covers too-small and overseas rows.
  - "Few reviews" chip shows the raw ratio.
  - Amazon and Hiring brands screens share the last-run text.

## Update 2026-12-05 (17) - Hiring brands: job source filter, scorecard, seen-by, Not a brand, search + bulk
- **Status: DEPLOYED 2026-12-05 10:48 IST (user's go)**: 7 files (jobleads, jobalerts, jobsources, server, jobstats NEW, static/app.js, static/app.css) copied to `C:\Reachout`, hashes equal, package diff empty, `__pycache__` deleted. Backups `backups\pre-jobsources-20261205-1048-code.zip` + `.db`. Running PID 40724 = OLD code until the user restarts. Guide 70 pages copied to `C:\Reachout\Reachout_User_Guide.pdf` (old one kept as `Reachout_User_Guide-pre-jobsources-20261205.pdf`). Needs ONE restart (migrations run in `ensure_schema`), then Ctrl+F5. Suite 1144 passed (dev). Plan: `C:\Users\Huzefa\.claude\plans\i-want-to-make-enchanted-magpie-of-6c72f760-0c00-47a3-b285-8c52219afa6b.md` ("Shared contract").
- Deploy files: `reachout/jobleads.py`, `reachout/jobalerts.py`, `reachout/jobsources.py`, `reachout/server.py`, `reachout/jobstats.py` (new), `static/app.js`, `static/app.css`.
- Rehearsal on a live-DB copy (`store.connect` only, copy deleted afterwards): 747 candidates (560 Adzuna, 187 alerts -> 134 Indeed, 53 LinkedIn), 747 sightings, 192 job leads got `source_key`, no message status changed, second start changed nothing (0.40 s first run, 0.03 s second).
- What:
  - DB: `job_candidates.found_platform` (linkedin / indeed / naukri / other; old alert rows get it from the job URL host) and `found_gmail` (old rows = "Not recorded"). New tables `job_sightings` (one row per company per source, so a company found by two sources keeps both) and `job_blocklist` (company key, previous status). New status `not_brand`, hidden from "All" like `off_topic`.
  - Source key: `jobleads.source_key(found_via, platform)` gives `adzuna | jooble | careerjet | linkedin | indeed | naukri | alert_other`; `jobleads.SOURCE_KEYS`, `source_group`/`sightings_for`/`mark_not_brand`/`undo_not_brand`/`set_aside_many`; `process(ids=)`; `backfill_lead_sources` (runs in `ensure_schema`, idempotent). `import_ready` writes `found_via`, `found_platform`, `source_key` into the lead's `extra`.
  - Behaviour: a duplicate company adds a sighting, not a row. A blocklisted company is skipped on the next run and counted as `not_brand`. `_read_one` records the platform and which Gmail each alert came from.
  - API: `GET /api/jobs` adds `source_key`, `source_group`, `seen_by`, `seen_list` per row and `counts_by_source`, `counts_by_country`, `gmails` (address -> count, '' = Not recorded). `GET /api/jobs/scorecard` (from `jobstats.py`, read-only SQL): per source `found`, `email_found`, `imported`, `sent` (lead has a sent message), `replied` (stage replied or interested). `POST /api/jobs/bulk {ids, action: set_aside | find_email | not_brand}` (ids 1..2^62; only the given ids). `POST /api/jobs/<id>/not_brand` and `/not_brand_undo`. `GET /api/leads` rows for jobs carry `job_source`.
  - Page: "Found by" chips (All / API jobs / Email alerts, then each source, Gmail drop-down under Email alerts only), Country, Posted 7/14/30 d, "Seen by 2+", search box; state kept in localStorage `reachout.jobs.filters.v1`. Source scorecard box (folded by default). "Seen by N" badge (tooltip lists sources). "Not a brand" button with Undo in the toast. Tick boxes + bulk bar (confirm first, acts on rows on screen only). Leads tab: "Job source" group in the advanced filter panel. Labels: `JOB_SOURCE_LABEL` / `JOB_SOURCE_KEYS` (old `JOB_SRC` website labels kept, `JOB_VIA` removed). Text set with `el`/`put`, never innerHTML.
- Review fixes applied: Gmail filter only under Email alerts; `skip()` leaves `not_brand` rows alone; bulk ids limited to 1..2^62; "Not a brand" / Undo show the server message when `changed` is 0.
- Known open (not fixed):
  - Scorecard "Sent" counts status `sent` only, so bounced messages drop out.
  - The website route still accepts a `not_brand` row.
  - The Adzuna summary line does not mention not-brand skips.
  - Chip focus is lost on redraw.
- User guide: `docs/guide/chapters.json` Hiring brands chapter updated for the new filters, scorecard, badge, Not a brand, tick boxes and Leads "Job source". PDF rebuilt in the dev `docs\guide` folder only (rebuilt PDF: `docsguideReachout_User_Guide.pdf`). No screenshots retaken.

## Update 2026-12-04 (16) - one Reachout at a time (about:blank pop-ups) + job alerts from up to 10 Gmails
- **Status: DEPLOYED 2026-12-04 14:27 to `C:\Reachout` (7 files: server.py, sender.py, jobalerts.py, config.py, help_guide.md, static/app.js, static/app.css). Running instance (started 12:41) is OLD code: needs one restart + Ctrl+F5.** Backup `%LOCALAPPDATA%\Reachout\backups\pre-singleinstance-gmails-20261204-1427-code.zip`. Suite 1121 passed (dev).
- Cause found 2026-12-04: "Start Reachout.bat" ran twice 1 s apart; `_port_in_use` is checked before binding, so both copies ran senders. The copy without the page held the WhatsApp Chrome profiles; the other copy's launches failed with "Opening in existing browser session" and Chrome popped up `about:blank` windows. 3 messages went `failed`, WhatsApp 1 auto-paused. No double sends (atomic claim).
- Fix:
  - `server.py`: `acquire_single_instance(data_dir())` (msvcrt/fcntl lock on `reachout.lock`, handle held in `_LOCK_HANDLE` for the process life) at the top of `main()`; a second start waits up to 10 s for the port, opens the page, returns 0. `ThreadingHTTPServer` is now created BEFORE the workers start (bind failure -> exit 1, no worker ran).
  - `sender.py`: `IN_USE_MARK`: a not-sent WhatsApp result with "Opening in existing browser session" puts the message back to `approved`, logs "<number label>: this WhatsApp login is already open in another Reachout or Chrome window - close the extra Reachout window" and does NOT count toward the 3-problems pause. (Status / self-test path not covered.)
- Job alerts, up to 10 Gmails (user decision 2026-12-04): Gmail #1 = `jobs.alerts` (unchanged; still the ONLY Gmail email replies read); extra slots `jobs.alerts_2` .. `jobs.alerts_10` = {on, imap_user, app_password}, app passwords in `config.SECRETS` (DPAPI, masked). `config.alert_accounts(jobs)` lists usable Gmails; `jobalerts.read_alerts` loops them via `_read_one` (one failing Gmail never stops the others; errors prefixed with the address; each password scrubbed; `ai_cap` shared per run; per-Gmail mail counts in the result text when >1). Shared per run: host/port, folder, days, senders. Page: "Extra Gmails (optional)" rows + "Add another Gmail" button. Addresses must contain "@" (now also Gmail #1). Tests `tests/test_single_instance.py`, `tests/test_jobalerts_multi.py`.
- Open: page not yet seen in a real browser; user to add extra Gmails (each needs 2-Step Verification + app password + IMAP on) and press Read job alerts.

## Update 2026-12-03 (15) - security check fixes: WhatsApp tick names, missed calls, spoofed email stop, local-network fetch, CSV quoting
- **Status: DEPLOYED 2026-12-03 10:36 to `C:\Reachout` (6 files: whatsapp.py, replies.py, emailreplies.py, jobleads.py, importers.py, server.py). Reachout was NOT running at deploy; it needs a (re)start to use the new code.**
- What:
  - `whatsapp.py` / `replies.py`: chat-list tick icons `wds-ic-read` / `wds-ic-delivered` are recognised (new `ChatRow.symbol_icons`; replies.py needs the new whatsapp.py); call rows (missed voice / video calls) are no longer read as replies.
  - Start-up `repair_false_replies` also moves back stored "replies" whose text is a call text ("Missed voice call" etc.), logged as an automatic reply.
  - `emailreplies.py`: replies matched only by From that come from Gmail Spam or fail Google's DMARC/SPF are suggest-only (no opt-out / DNC).
  - `jobleads.py`: the website fetch refuses local-network addresses.
  - `importers.py`: `needs_scan.csv` quotes formula-like names.
  - `server.py`: a bad Content-Length is rejected.
- Tests: 1105 pass (full dev suite).
- Rehearsal on an encrypted copy of the live DB (new dev code, only `store.init` + `server._startup_fixes`, no network, copy made with `backup_to`): live has 0 open WhatsApp "replied" leads with a call text or our own text, so nothing changed (messages approved 673 / check_manually 1 / draft 158 / not_on_wa 76 / rejected 124 / sent 375 identical; opted_out 1 identical). A synthetic "Missed voice call" reply planted in the copy was moved back (1 automatic reply logged), second start changed nothing. No message moved to approved/sending/sent; no lead opted out. Copy, key copy and settings copy deleted.
- Backups: `%LOCALAPPDATA%\Reachout\backups\pre-secfix-20261203-1036-code.zip` (the 6 previous live files) + `reachout-pre-secfix-20261203-1036.db`.
- Rollback: close Reachout, unzip `pre-secfix-20261203-1036-code.zip` over `C:\Reachout\tools\reachout\reachout\`, delete `__pycache__`, start again. The DB needs no rollback (no schema change).
- User steps: close Reachout fully, start it again, then press "Check replies now".
- Not done (user chose later): Apps Script junk-code limit, saving pauses across restarts, backups clean-up.
- No user-guide change (no labels changed).

## Update 2026-12-02 (14) - data locked down: encrypted database, encrypted secrets, Reply-To both inboxes
- **Status: DEPLOYED 2026-12-02 15:38 to `C:\Reachout`. The live DB is still plain until the user CLOSES the running Reachout (PID 22644 at deploy) and starts it again; the first start encrypts it (migration) and the backups. `sqlcipher3-wheels==0.5.7` installed in `C:\Reachout\.venv` (also in `tools\sitecheck\requirements.txt`, used by `setup.bat`).**
- User decisions 2026-12-02: Strong protection; no app PIN; Reply-To = sending mailbox + Gmail.
- What:
  - `vault.py`: Windows DPAPI via ctypes, CurrentUser scope, entropy `Reachout-vault-v1`; encrypted values are stored as `"dpapi:"` strings.
  - `config.py` `SECRETS`: AI `api_keys`, `smtp.password`, job keys (`jobs` adzuna / jooble / careerjet), `jobs.alerts.app_password`, `unsubscribe.key` / `test_token`, stored encrypted. The first load migrates plain values; an undecryptable value -> empty + warning (the blob is kept). `encrypt_settings_backups` runs at start.
  - `dbdriver.py` (sqlcipher3.dbapi2) + `store.py`: `db.key` = 32 random bytes, DPAPI-wrapped; keyed connect with the raw key; plain-file fallback. `encrypt_if_plain` at `store.init`: lock `db.migrate.lock`, WAL checkpoint, `sqlcipher_export`, verify (integrity, cipher_integrity, user_version, row counts), `os.replace`; failure keeps the plain file. `encrypt_backups` (daemon thread) encrypts `backups\` and removes stray `-wal` / `-shm`. Also `security_status`, `recovery_key` (base32, 13 groups of 4), `backup_to(dest)` for encrypted backups.
  - `recover.py` + `recover_key.bat` (in `tools\reachout`) + `run.py --recover`.
  - `DbKeyError` -> message + `logs\startup-error.txt` + exit 3.
  - `server.py`: `GET /api/security`, `POST /api/security/recovery_key` (body `{"confirm": "SHOW"}`), `POST /api/security/clear_exports` (deletes `exports\*.csv` only).
  - Settings "Security" box: status lines, "Show recovery key" (type SHOW), "Delete exported lead lists" (shown while plain files exist).
  - `mailer` Reply-To: `"<sending mailbox>, <Gmail>"` (deduped; warm-up Reply-To unchanged).
- **New rule for every helper, rehearsal and deploy: open the DB only through the app.** `store.connect` for `reachout.db`; `store._open_keyed(path, store.key_for(<data folder>))` for a file in `backups\`; `store.backup_to(dest)` to make a backup. Plain `sqlite3` cannot read it. Never call `store.connect` on a `backups\` path: it would create a stray `backups\db.key`. Deploy DB backups are made with `backup_to` from now on.
- Security review: multi-agent workflow (6 lenses, 3 skeptics each, 83 agents): 25 findings, 1 issue confirmed (plain lead data in `exports\` / `scans\`) -> Security box shows it in red + "Delete exported lead lists" button. `scans\` stays plain (`reports.py` re-reads it). 1075 tests pass.
- Rehearsal on a live-data copy: 18 tables / 2469 leads / 1407 messages identical by count + hash after migration; plain sqlite3 refused; 9/9 secrets protected; 18/18 backup DBs and 14/14 settings backups encrypted; stray backup `-wal` / `-shm` removed; search of the copy: 0 phones, 0 secret prefixes (only the user's own test_email and Gmail address appear in settings files, not as secrets); second start no change; page Security box 3 ticks + red exports line; 0 console / CSP errors; recovery drill (remove db.key -> exit 3 -> recover with the key -> works). Rehearsal copy deleted.
- Backups: `%LOCALAPPDATA%\Reachout\backups\pre-security-20261202-1538-code.zip` + `reachout-pre-security-20261202-1538.db` (plain at creation; the app encrypts it at the next start).
- Rollback (not yet rehearsed): restore the code zip. Old code cannot open the encrypted DB, so first make a plain copy with the NEW code: `store.backup_to(<new file>)` writes an encrypted copy; decrypt that copy to a plain file with `sqlcipher_export` (source opened with `store._open_keyed`), check it with plain sqlite3, then put it in place of `reachout.db` and remove the `-wal` / `-shm` files. Changes made after the copy are lost unless exported first. Do not delete `db.key` until the plain copy is in place.
- Known small things (not fixed): if `db.key` is missing but the DB is encrypted, start-up creates a new random `db.key` and then fails (recover moves it aside, harmless); sqlcipher prints "hmac check failed" on a wrong key (noise); key-read failures are only in the console / `startup-error.txt` under pythonw autostart; freed disk blocks of the old plain DB are not wiped (only Windows Device encryption covers that); `wa-profile*` (WhatsApp sessions) and `scans\` stay plain.
- User steps: close Reachout fully, start it again, open Settings > Security: three ticks; Show recovery key (type SHOW) -> write it on paper / phone; delete exported lead lists; turn on Windows Device encryption (Settings > Privacy & security > Device encryption), Windows PIN + auto-lock.
- Plan: `C:\Users\Huzefa\.claude\plans\email-reply-reading-where-peaceful-journal-of-ce4ce373-3b0a-46c7-b4af-ae2dac862550.md`
- User guide and help: the setup chapter has a new "Security: your data is locked" section; the Gmail reply-address text now says replies go to the sending mailbox AND the Gmail; `help_guide.md` has a Security paragraph (copied to the live package).

## Update 2026-12-02 (13) - email replies read automatically from one Gmail
- **Status: DEPLOYED 2026-12-02 11:18 to `C:\Reachout` (7 files: `config.py`, `mailer.py`, `sender.py`, `replies.py`, `server.py`, `static/app.js`, new `emailreplies.py`). Needs one restart (the running server, PID 17968 seen at deploy, is old code). Off until the user ticks it.**
- Why: free Zoho mailboxes have no IMAP, so replies had to be checked by logging in to each mailbox. User decision 2026-12-02: all replies go to ONE Gmail = the job-alerts Gmail (`jobs.alerts.imap_user` / `app_password`, typed once, shared with Hiring brands job alerts). The user picked this over paid Zoho IMAP and checking by hand.
- How:
  - `mailer.reply_address(settings)` -> Reply-To on outreach first / follow-up mails and Send test email (warm-up mails keep their own Reply-To; empty = unchanged). Setting `email_replies.on` (default False).
  - `emailreplies.py`: Reader thread 90 s after start, then every 30 min (any hour); `/api/email_replies/test`, `/api/email_replies/check`; `/api/status.email_replies {last_at,last_summary}`.
  - STRICTLY read-only: EXAMINE, BODY.PEEK; never STORE / COPY / MOVE / EXPUNGE / APPEND. Folders INBOX + [Gmail]/Spam, only mail since the earliest sent outreach email (max 14 days), newest 300 per folder.
  - Match: In-Reply-To / References = `messages.provider_ref`, else From = lead email with a sent email (newest wins; mail older than 1 day before our send is skipped). Own mailboxes / the reply Gmail = ignored. Bounces (multipart/report, mailer-daemon / postmaster) ignored (bounces stay manual: Email bounced button). Auto-Submitted / Precedence bulk -> noted only, stage + follow-up kept.
  - Table `email_reply_seen` (matched / own / auto / bounce recorded; unmatched not, so they can match later).
  - `replies.apply(channel, force_auto)`; `sent_bodies` / `prior_stage` / `_first_messages` channel-aware; WhatsApp unchanged; `classify_pending` covers email.
  - An email "stop" longer than 120 chars is only suggested, never applied. A stop adds email + phone + website host to DNC (existing dnc_keys behaviour; host = the lead's website, not the email domain).
- Page: Settings box "Email replies (one Gmail)" (tick box, Gmail address + app password = the job-alerts fields, IMAP steps, Test login, Check email replies now); lead card "Email reply, <date>: ..." / "Auto-reply by email"; a real reply stays visible next to "Unsubscribed".
- Tests: 1031 pass (new `tests/test_reply_to.py` 10, `test_emailreplies.py` 30, `test_server_email_replies.py` 6, `test_page_ui.py` +1). Built by Sonnet helpers A + B; fresh Sonnet review fixed 3 (check button showed [object Object]; real reply hidden when unsubscribed; long email starting "Stop ..." opted out).
- Rehearsal on a live-DB copy (2469 leads / 1406 messages): schema only, hashes unchanged, 2nd start no change; live settings -> Reply-To unchanged; fake IMAP 5 mails -> exactly leads 750 replied, 825 auto noted (stage kept), 824 opted out + DNC; 2nd run no change; IMAP commands only LOGIN / SELECT readonly / SEARCH / FETCH PEEK / LOGOUT; headless page 0 console/CSP errors.
- Backups: `%LOCALAPPDATA%\Reachout\backups\pre-emailreplies-20261202-1118-code.zip` + `reachout-pre-emailreplies-20261202-1118.db`. Rollback = restore the zip, restart.
- User steps: restart Reachout; pick the Gmail; 2-step verification on; app password (myaccount.google.com/apppasswords); Gmail Settings > Forwarding and POP/IMAP > Enable IMAP; Reachout Settings > Email replies: address + app password + tick + Save; Test login; Send test email to an own address, reply to it from another account -> it must land in the Gmail; press Check email replies now.
- Open: not yet tested against real Gmail; re-run mail-tester (Reply-To on gmail.com may cost a little); HTML-only replies may keep quoted text in the snippet; Message-ID match is case-sensitive (From fallback covers it).
- Plan: `C:\Users\Huzefa\.claude\plans\email-reply-reading-where-peaceful-journal-of-ce4ce373-3b0a-46c7-b4af-ae2dac862550.md`
- User guide: rebuilt to 66 pages with a new "Email replies (one Gmail)" section in the setup chapter; the sentences that said email replies must be checked by hand (daily routine, screens, FAQ) are fixed. Copied to `C:\Reachout\Reachout_User_Guide.pdf`; the previous guide is `%LOCALAPPDATA%\Reachout\backups\Reachout_User_Guide-pre-emailreplies-20261202.pdf`. No new screenshots.
- Also: `help_guide.md` has one bullet on email replies and the IMAP login hint (copied to the live package).

## Update 2026-12-01 (12) - Dashboard small fixes
- **Status: DEPLOYED 2026-12-01 (page-only: `static/app.js`). No restart needed for this file, Ctrl+F5 once. The running server is still the old one for the (10) server changes, so the user still restarts once for those.**
- Fixes:
  1. The Email lane's "no Outreach mailbox" note no longer says "From 4 Dec": it now reads "Switch a warmed-up mailbox: Send tab > Mailboxes > Edit > What it is for: Outreach." (docs/guide/chapters.json never quoted that sentence, so it needed no change.)
  2. "Drafts to approve": the WhatsApp (n) / Email (n) buttons count only drafts of kind "first" and open To do with that channel; a third button "Follow-ups (n)" (only when n > 0) opens the "Follow-ups to approve" pill, n = leads the pill itself lists (same FILTERS test). The big number is the total of both; the hint reads "first messages: WhatsApp 2 · Email 1 · follow-ups 3". This closes the open item in (10).
  3. WhatsApp lane with no enabled number (status.wa_accounts empty or all off): "Sent today" shows "-", no meter, and a `.lane-note.warn` "No WhatsApp number yet: add one on the Send tab (WhatsApp numbers > Add WhatsApp number)."
- Tests: tests/test_page_ui.py has 4 more asserts (new note text, "Follow-ups (", "No WhatsApp number yet", no "From 4 Dec"); full suite 984 passed. Headless on a scratch data folder (network blocked): 0 console errors / CSP violations; split counts WhatsApp 2 / Email 1 / follow-ups 1 (total 4), each button lands on the right Leads view; with the only number turned off the note shows and no "0 / 0".
- Backup: `%LOCALAPPDATA%\Reachout\backups\app.js-pre-dashfix-20261201`. Rollback = copy it over `static/app.js`, Ctrl+F5.
- Guide PDF not rebuilt: its Dashboard screenshot still shows the old "From 4 Dec" note.

## Update 2026-12-01 (11) - web addresses in the email's HTML copy are real https links
- **Status: DEPLOYED 2026-12-01 15:15 to `C:\Reachout` (1 file: unsubscribe.py). Needs one restart. Then Settings > Send test email to the Zoho inbox and click the website in the signature: it must open https://www.yaedigital.com (before: https://mail.zoho.in/zm/www.yaedigital.com).**
- Why: the signature's website (Settings > Sender > website = `www.yaedigital.com`, no scheme) was plain text in the HTML part; Zoho's web view auto-linked it as a relative href.
- What: `unsubscribe.to_html()` -> `_html_line()` finds `http(s)://...` and `www.label.label...` on the RAW line (then escapes each piece), shows the text as typed, href gets `https://` when no scheme. Not linked: anything preceded by a letter/digit/@/./_/-, an `@` in the host part (emails like www.john@gmail.com, user@host URLs), bare domains (Node.js, yaedigital.com). Trailing .,;:!?)]} stay outside (a `)` closing a `(` inside stays in). `,`/`;` glued to a next address splits them. Lines with no address are byte-identical to before. Plain-text part, add_line(), sender.py, mailer.py unchanged. Works for drafts already approved (applied at send time).
- Tests: tests/test_unsubscribe.py 85 pass (14 new link tests); full suite 984 pass (dev folder, which also holds the unfinished Dashboard/bounced/light-look build).
- Backup: `%LOCALAPPDATA%\Reachout\backups\unsubscribe-pre-weblinks-20261201.py`. Rollback = copy it back + restart.
- Note: emails with NO verified unsubscribe page are plain-text only (no HTML part), so there the mail app still auto-links on its own.

## Update 2026-12-01 (10) - Dashboard tab, Email bounced, per-lane Pause, yaedigital.com look (light)
- **Status: DEPLOYED 2026-12-01 15:07 to `C:\Reachout`. Needs one restart** (when nothing is mid-send); until then the old server runs.
- Files:
  - static: `app.js`, `app.css`, `index.html`, `fonts/plusjakarta.woff2`, `fonts/dmsans.woff2`
  - `server.py`: font whitelist; `POST /api/leads/<id>/email_bounced`; mailbox guard 2 bounces / 72 h by `sent_at`; `/api/status` `followup_days`; `/api/sender` `pause_whatsapp` / `pause_email` (in memory, never overwrites an automatic pause reason)
  - `sender.py:46` and `mailboxes.py:206`: `'bounced'` still counts toward today's limits
- User decisions:
  - Two lanes, one message each. This was the user's pick over "both on day 1" and "fill lanes by free space".
  - Light only, exactly the yaedigital.com look.
- Bounce rules:
  - Never DNC.
  - The stage changes only from contacted / followed_up with no later follow-up sent: ready if WhatsApp-able, else skipped "email bounced".
  - Undo keeps the stage.
- Review fixes (5):
  1. Email lane notes were not flattened (showed "[object HTMLParagraphElement]").
  2. leadChannel ignores bounced messages.
  3. pause_<ch> keeps automatic reasons.
  4. stage-replied stripe changed to signal; lane-list chip spacing; wrapping at 390 px.
  5. A stale comment.
- Tests and rehearsal:
  - Tests: 971 passed (tests/test_email_bounce.py 24, tests/test_page_ui.py updated).
  - Rehearsal on a live-DB copy: Dashboard numbers equal SQL (WhatsApp waiting 687/3, Email 88/1, follow-ups due 182, split 972/92/29/0); bounce/undo/guard OK; no other rows changed.
- User guide rebuilt: 65 pages (`C:\Reachout\Reachout_User_Guide.pdf`), with a Dashboard section, "Getting email going", the "Email bounced" button and the dashboard screenshot. Demo data only (`guide_shots.py` uses a throwaway folder, never `%LOCALAPPDATA%\Reachout`).
- Backups in `%LOCALAPPDATA%\Reachout\backups`:
  - `pre-dashboard-20261201-1507-code.zip`
  - `reachout-pre-dashboard-20261201-1507.db` (integrity ok, 2469 leads, 1224 messages)
  - `Reachout_User_Guide-pre-dashboard-20261201.pdf` (the guide before this update)
- Rollback: restore the package zip and restart.
- Live state seen 2026-12-01 15:10:
  - Between 14:12 and 14:34, all 3 mailboxes were switched to Outreach and their warm-up start moved from 2026-11-20 to 2026-11-15 (ramp day 17, so 5 a day each).
  - Email per day raised 9 → 15.
  - 3 first emails sent 14:33–14:50.
  - "Colab" unsubscribed with the email link at 15:06.
- Not in this update: `reachout/unsubscribe.py` in the DEV copy was changed at 15:05 by another session (URL-linkifying in `_keep_spaces` / `WEB_RE`). Its own entry (11) above records its deploy at 15:15; this entry does not touch that file.
- Open: "Drafts to approve" counts include follow-up drafts that the To do view does not list.
- Plan: `C:\Users\Huzefa\.claude\plans\make-the-reachout-tool-peppy-platypus-of-2fc2d2c8-2a7e-44fd-a934-63b1db225f85.md`

## Update 2026-12-01 (9) - UI refresh: YAE look, advanced Leads filters, animation

- **Status: DEPLOYED 2026-12-01 13:16 to `C:\Reachout` (page-only: app.js, app.css, index.html). No restart needed. The user presses Ctrl+F5 once to load the new page.**
- User decisions: the YAE Signal look; "advance filter option which is easy to use"; a slide-down filter panel.
- What changed on the Leads tab:
  - the importer box and the stage pills (with counts);
  - the search row with Filters, Sort by and Views;
  - the six filter groups (Reach by, Business, Google rating, Contact details, Message, Import & market), each choice showing its count;
  - chips with ✕, Clear all, and "Showing X of Y";
  - ready-made views and saved views (up to 10);
  - localStorage keys `reachout.leads.filters.v1` and `reachout.leads.views.v1`, with stale values pruned;
  - `narrowedLeads(skip)` now takes a key; `fillChannelBar` and `.chanbar` are removed;
  - animation gating (`state.fx` + `state.seenCards`), so the 5-second redraw never replays animations;
  - `prefers-reduced-motion` honoured.
- Reviewer's CSS fixes: `.fp-group` is a flex row, the two-column panel was removed, `.stagebar` wraps, and `.seg-btn` uses nowrap.
- Tests: 946 passed, including the new `tests/test_page_ui.py` (6). Headless smoke 92/92, with zero console/CSP errors.
- Backups: `%LOCALAPPDATA%\Reachout\backups\static-pre-uirefresh-20261201-1316\` plus `%LOCALAPPDATA%\Reachout\backups\Reachout_User_Guide-pre-uirefresh-20261201.pdf`. Rollback = copy the 3 page files back from the static backup and press Ctrl+F5.
- User guide rebuilt: 63 pages (`C:\Reachout\Reachout_User_Guide.pdf`). The Leads passages, the Filters panel, the import-box wording and the screenshots (`leads-toolbar.png`, new `leads-filters.png`) are updated. `guide_shots.py` now opens the Import leads box, clips from `details.importer` to `.searchrow`, matches the All pill with `button.stagepill`, and takes the filters shot. Scratch demo data only; the live app and the real data folder are not used.
- Import rule in the guide: a MapsScraper export (.xlsx / .xlsm / .csv) is imported directly. sitecheck's `leads.xlsx` and other workbooks are refused.
- Plan: `C:\Users\Huzefa\.claude\plans\make-the-reachout-tool-peppy-platypus-of-2fc2d2c8-2a7e-44fd-a934-63b1db225f85.md`

## Update 2026-11-30 (8) - WhatsApp tick icons (svg titles)

- **Status: DEPLOYED 2026-11-30 17:14 to `C:\Reachout` (2 files: whatsapp.py, replies.py). Needs one restart, then press "Check replies now": expect no "tick icons not recognised" line and Happy Hours' wrong auto note cleared.**
- What changed: the chat-list reader could not see WhatsApp's tick icons because the status icons are svg `<title>` elements (for example `ic-done-all`, `ic-done`, `ic-schedule`), not data-icon or aria-label. New tests in `tests/test_wa_tick_titles.py` (6; suite 939 pass).
- Evidence: the saved outline files showed the icon names only as svg titles; Happy Hours had a wrong "reply" that was really our own auto note.
- Rules: (1) outgoing by icon = inside the row's `last-msg-status`, any name from data-icon / aria-label / svg title (skipping `chat-msg-symbol`, names over 40 chars ignored) that matches check|done|tick|clock|schedule|pending|msg-time|status-time|access-time, or a whole name sent/delivered/read/seen/pending. Pin, mute, unread badge and media symbol never count. The old whole-row loop stays as a fallback. (2) The outline writer prints short icon-like titles verbatim as `[title "ic-done-all"]`; all other text stays `[text N chars]`. (3) If ticks are still not recognised the summary reads "tick icons not recognised (icons seen: ...) - outline saved", listing up to 8 names. (4) Self-heal: only when the row is outgoing by icon and the lead has a stored reply that matches our own message, the lead is not user-decided, channel is whatsapp and stage is contacted/followed_up/check_manually/replied: the stored reply is cleared, a replied stage goes back to its prior stage; log "earlier reply was our own message - cleared"; summary adds "N earlier replies were our own messages - cleared".
- WhatsApp 2 finding (only 18 chats read): almost certainly the real end of the list, not an early stop. WhatsApp 2 has only 25 first messages sent (2026-11-23 to 2026-11-27), the button path uses the same stop rule as the automatic one. To prove it, compare with the phone's WhatsApp 2 chat count.
- Backups in `%LOCALAPPDATA%\Reachout\backups`: `pre-tickfix-20261130-1714-code.zip` (live package), `reachout-pre-tickfix-20261130-1714.db` (integrity ok, 912 leads, 485 messages). No start-up migration in this change, so no rehearsal.
- Deploy checks: only whatsapp.py and replies.py differed; byte-compare equal after the copy; live-venv import ok.
- Hardening 17:32: tick names matched as whole tokens (ic-sticker / checklist / check-circle / timer do not count). Backup `pre-tickfix2-20261130-1732-code.zip`.

## Update 2026-11-30 (7) - "already imported" mark in the Scraper-results picker

- **Status: DEPLOYED 2026-11-30 16:26 to `C:\Reachout` (4 files: store.py, importers.py, scraper_exports.py, server.py). Needs the same one restart as the 14:15 reply-reader fix (until then the old server runs).** On first start the `imported_files` table is created and 2 names are backfilled (preschool_411001+13_2026-11-17.xlsx, preschool_nevada_2026-11-26.xlsx).
- What changed: new table `imported_files` (name, path, batch, at, source) plus a `store_meta` marker `imported_files_since` (set at the first init); the first init backfills names from the old import log lines (source "log"); `import_mapsscraper` records the file it imports; `scraper_exports.list_exports(imported_names, since)` marks files already imported; `server.py` passes the imported names and the since-time to it. Merge behaviour is unchanged.
- Backups in `%LOCALAPPDATA%\Reachout\backups`: `pre-importedmark-20261130-1625-code.zip` (live package), `reachout-pre-importedmark-20261130-1625.db` (integrity ok, 912 leads, 485 messages).
- Deploy checks: only those 4 files differed before the copy; byte-compare after the copy equal; live-venv import of server/store/importers/scraper_exports ok; migration rehearsal on a copy of the backup: table created, marker set, 2 names backfilled, second init changed nothing, leads 912 unchanged (copy deleted). Live DB init was not called.

## Update 2026-11-30 (6) - WhatsApp reply reader fix (auto-replies, own messages, clean-up)

- **Status: DEPLOYED 2026-11-30 14:15, needs one restart (until then the old server runs).** Backups in `%LOCALAPPDATA%\Reachout\backups`: `reachout-pre-replyfix-20261130-1414.db` (integrity ok, 912 leads, 485 messages), `settings-pre-replyfix-20261130-1414.json`, `package-pre-replyfix-20261130-1414\`, `Reachout_User_Guide-pre-replyfix-20261130-1414.pdf`.
- **Fresh review fixes (6).**
  1. `is_ours` no longer matches a short line of our body ("Thank you for your time", "Regards"): only the whole body or a 15+ character start counts (replay unchanged: 168).
  2. `auto_kind`: greeting-like texts with human words ("but we are not interested", "welcome to call us") are human; "reaching out" dropped; "Thanks for your message" only when <= 14 words and not "... and ...".
  3. A stop text is judged as stop before the auto patterns.
  4. A real stored reply (e.g. "Okay") is no longer moved back to follow-ups by a later automatic text.
  5. The clean-up turns off only AI-made lessons (`source != 'user'`).
  6. `steer.py` line endings (CRLF) restored; only the `auto_reply` exclusion differs.
- **Rehearsal (copy of live DB, sending off, keys blanked, sockets blocked, no wa-profile, headless page):** clean-up 168 own / 26 auto / 3 real kept, 3 follow-ups back to draft (none approved), 1 lesson off; 193 replied->contacted + 1 replied->followed_up; 249 sent messages, DNC and user-decided leads identical; second start changed nothing; page shows Auto-replies (26) and New replies (3), no console errors. Suite: 929 passed.
- **Live check pending:** after the restart press Check replies now and compare 2-3 chats with the phone.
- Plan: `C:\Users\Huzefa\.claude\plans\reachout-tool-not-wroking-temporal-crab-of-1ed53b9a-82a1-4721-9c4d-30ff7871f3d7.md`.
- What was wrong: 196 leads showed "Replied", but about 168 of those "replies" were our own messages. The reader did not know
  the WhatsApp tick labels ("Sent" / "Delivered"), and invisible direction marks around the preview text broke the text
  check. About 26 were automatic replies (WhatsApp Business greetings, away messages, Meta's "This business is now using a
  secure service from Meta" notice). Only 3 were real. The chat list was often read only partly (about 18 of about 280
  chats) when the WhatsApp window was minimised.
- User decisions:
  - Automatic replies are noted on the card, and the lead STAYS in its stage and in the follow-ups (not Replied).
  - "Check replies now" brings a minimised window up for the read and minimises it again. The 30-minute automatic check
    never pops a window up; when minimised it reads only the chats drawn at the top and says so.
  - A one-time clean-up runs at start-up; no lead is sent anything by it.
  - Live test after the user's restart: the helper presses **Check replies now**.
- What changed, per file:
  - `reachout/whatsapp.py`: `_clean` (strips invisible direction marks); outgoing detected by aria-label (Sent / Delivered /
    Read); `ChatRow.icons`; `ChatList.visibility`; `read_chat_list(restore=)` (brings the window up only for the read, then
    minimises it again if we restored it); polling waits; stop after 4 old rows.
  - `reachout/replies.py`: `is_ours` (our last message by tick label or by text match); `auto_kind` (greeting, away,
    system notice); `prior_stage`; `repair_false_replies` (the clean-up); apply "auto" (note, stage kept); new summary line.
  - `reachout/writer.py`: `auto_reply` guess (the AI can label a reply "automatic reply"; then the lead goes back out of
    Replied the same way).
  - `reachout/server.py`: `_startup_fixes` runs the clean-up at each start (changes nothing the second time). Follow-ups
    cancelled as "lead answered" for wrongly-replied leads come back as drafts, never approved. Lessons made after the wrong
    replies are turned OFF, not deleted.
  - `reachout/sender.py`: window restore only from the "Check replies now" button (never from the automatic check).
  - `reachout/steer.py`: a lead whose reply is an automatic reply (`auto_reply`) is not treated as a real Replied lead.
  - `reachout/static/app.js`: "Auto-replies" filter; the card shows "Auto-reply on WhatsApp, <time>: ..." and
    "Automatic reply (...) - this lead stays in the follow-ups. Press Replied if a person wrote it."
  - `reachout/helpdesk.py`: new KNOWN entries for "tick icons not recognised" and "window minimised - only the top".
  - Guide: `docs/guide/chapters.json` (reply passages, FAQ, troubleshooting rows), `reachout/help_guide.md`; guide PDF
    rebuilt (60 pages) and copied to C:\Reachout\Reachout_User_Guide.pdf.
- New summary line (Send tab, Replies): "WhatsApp 1: N chats read, X our message last, Y new replies, Z auto-replies,
  S said stop, A already marked[, window minimised - only the top N chats read][, tick icons not recognised - outline saved]".
- If the reader sees many of our own messages by text but no tick label, it saves
  `logs\wa-dom-...-chatlist-noticks.txt`; ask the user to send that file to the developer.
- After the clean-up about 190 leads are due for a follow-up again ("Draft all due follow-ups"). Approve only the ones wanted.
- Tests: full suite 920+ passed (run before this note; see the test log at deploy time).
- Backups: (to be filled at deploy).
- **Still open: live check on the real WhatsApp Web after the restart** (Check replies now, check the summary line and the
  card text, then the clean-up log line).

## Update 2026-11-30 (5) - WhatsApp / Email filter buttons

- **DEPLOYED 2026-11-30 about 12:22** to `C:\Reachout` (page-only: no restart; the user reloads the page with F5).
- What it does: four buttons at the start of the second filter row on the Leads tab: `WhatsApp + email (N)` (all),
  `WhatsApp (N)`, `Email (N)`, `No way to reach (N)` (shown only when N > 0 or active). N = cards that button would show
  now (stage button + import / kind of message / market / PIN / min. reviews / search). A lead's channel
  (`leadChannel`): the channel of its newest message (`messages[0]`); with no message yet, the channel Reachout would draft
  on (same rule as `writer.pick_channel`: jobs = email only; WhatsApp needs Settings on + phone + not `not_on_wa`; email
  needs Settings on + email + not `email_blocked`; order by `channels.prefer`); else none. `state.channel` is checked in
  `narrowedLeads()`, so the bulk bar (Draft selected / Draft all ready / Approve selected / Approve all shown) follows it;
  approve still covers only drafts on screen. The button row is refreshed in place from `renderCards` (Search keeps focus).
  Only hides cards; nothing sends or changes data.
- Files: `reachout/static/app.js` only (no CSS / Python change); `docs/guide/chapters.json` (Leads tab passage + one sentence
  in "Bulk bar above the cards"); guide PDF rebuilt, 59 pages, no new screenshots.
- Tests: full suite 858 passed, 0 failed. Headless smoke (fictional leads, throwaway data folder): buttons + counts, each
  filter's cards, Search focus and counts, ticks + chosen button survive the 5-s refresh, "Approve all shown" under Email
  counts only the 3 email drafts on screen, no console errors; deployed copy loaded and re-checked, no console errors.
- Backups in `%LOCALAPPDATA%\Reachout\backups`: `app.js-pre-channelfilter-20261130-1221`,
  `Reachout_User_Guide-pre-channelfilter-20261130-1221.pdf`.

## Update 2026-11-30 (4) - unsubscribe line shown as linked words (HTML copy)

- **DEPLOYED 2026-11-30 about 11:05** to `C:\Reachout` (Reachout was closed at deploy time). The user starts Reachout
  normally; if it is open, restart it once when nothing is mid-send.
- User decision (2026-11-28): a plain text link, not a button. The last line of every email now reads "Or unsubscribe with
  one click." and only those words are the link (the long address is hidden in Gmail / Outlook).
- What changed: ONLY when a verified unsubscribe link is added, the email becomes multipart/alternative. text/plain is
  exactly what went out before (approved body + "Or unsubscribe with one click: <full address>"); text/html is the same
  text escaped, line breaks as `<br>`, indents and runs of spaces as `&nbsp;`, no styles / images / tracking, ending
  `Or <a href="LINK">unsubscribe with one click</a>.`. Without a verified link the email is byte-identical to before
  (plain only). Same for follow-ups and the Settings test email. Warm-up mail, `messages.body` and the List-Unsubscribe /
  List-Unsubscribe-Post headers are unchanged.
- Files: `reachout/unsubscribe.py` (to_html, _keep_spaces), `reachout/mailer.py` (`html=` argument -> add_alternative),
  `reachout/sender.py` (`_send_email`, `_test_email` set extra["html"]), `tests/test_unsubscribe.py`,
  `docs/guide/chapters.json` ("Unsubscribe link (email)" passage; guide PDF rebuilt, 59 pages).
- Tests: full suite 0 failures. 2 independent reviews, findings fixed.
- Rehearsal on a copy of the live DB (secrets blanked, fake SMTP, sockets blocked): first email, follow-up and test email
  all multipart/alternative, plain part equal to approved body + line, html ends with the linked words and the same
  link, headers present and not RFC 2047-encoded, messages.body unchanged, lead got a "u..." code. With the link removed:
  one text/plain part, identical to what the deployed package produced. Rendered in headless Chromium: looks like a
  normal plain email, only the words linked, no outside requests. Smoke test of the deployed copy (port 8798, empty
  data folder): page loads, Settings shows "Unsubscribe link (email)", no console errors.
- Backups in `%LOCALAPPDATA%\Reachout\backups`: `reachout-pre-textlink-20261130-1059.db`,
  `settings-pre-textlink-20261130-1059.json`, `package-pre-textlink-20261130-1059\`,
  `Reachout_User_Guide-pre-textlink-20261130-1059.pdf`.
- The user's own test click of the link arrived 2026-11-28 17:53. User step: run mail-tester once more.

## Update 2026-11-28 (3) - email unsubscribe link (Google Apps Script page)

**Deployed to C:\Reachout on 2026-11-28 at 17:31 IST, together with the bulk buttons (Update 2026-11-28 (2)); needs one restart. Backups: reachout-pre-unsub-bulk-20261128-1728.db, settings-pre-unsub-bulk-20261128-1728.json, package-pre-unsub-bulk-20261128-1728, Reachout_User_Guide-pre-unsub-bulk-20261128-1728.pdf.**

- **Plan / contract:** `C:\Users\Huzefa\.claude\plans\reachout-unsubscribe-link-2026-11-28.md` (incl. "Planner revisions after the build"). Tests: about 845 pass, 0 fail (59 in `tests/test_unsubscribe.py`, 6 in `tests/test_unsubscribe_gs.py`).
- **What it does.** Every lead that gets an email gets a random code (`leads.unsub_token`, "u" + 24 hex, created at the first email, follow-ups reuse it). The sent email is the approved body plus one fixed line `Or unsubscribe with one click: <url>?u=<code>` and the headers `List-Unsubscribe` (https first, then mailto) and `List-Unsubscribe-Post`. The link opens a Google Apps Script page bound to the user's own Google Sheet (button "Unsubscribe me"; a plain GET records nothing). Reachout reads the Sheet's rows through `?key=` (Watcher thread, every 30 min, first check ~60 s after start, or the "Check unsubscribes now" button). Only random codes ever go to Google, never names or addresses. With no verified URL, emails go out exactly as before (byte-identical to the deployed mailer, proven with a fake smtplib).
- **User decisions.** The link goes to a Google Apps Script web page (Execute as Me, Who has access Anyone); the 18 already-approved emails stay approved and the link line is added at send time.
- **Planner decisions.** P1 `messages.body` keeps the approved text after a send, `messages.detail` says "sent by email (with unsubscribe link)"; the sent email = body + the fixed line. P2 codes start with a letter and use only letters and digits (accepted pattern stays `^[A-Za-z0-9_-]{8,64}$`). P3 setup steps (page + guide) mention Google's "Google hasn't verified this app" screen (Advanced > Go to ... (unsafe) > Allow). P4 one line: change the script later with Deploy > Manage deployments > edit > Version: New version > Deploy (same URL); never delete the deployment or the Sheet. C1 `/api/leads` never carries `unsub_token` and gains `unsubscribed_at` (ISO, "" if none, test code never counts). C2 an unsubscribe click always wins (opted_out, outcome_at, Do-Not-Contact, draft / approved rejected) but never erases an earlier real reply (reply fields only filled when empty); log says "<name>: unsubscribed with the email link (was interested)" when relevant. C3 `POST /api/unsubscribe/test` takes an optional `{"url"}`: validated like a Settings save, saved (clears `verified_url`) if different, then tested; reply has `saved`; a good test queues a Watcher check. C4 an unsubscribe that lands while the email is `sending` leaves the lead opted_out + Do-Not-Contact; the message is recorded as sent.
- **Files.** New: `reachout/unsubscribe.py`, `reachout/unsubscribe_gs.txt`, `tests/test_unsubscribe.py`, `tests/test_unsubscribe_gs.py`, `tests/unsub_gs_harness.js`. Changed: `config.py` (settings group), `store.py`, `mailer.py` (`unsubscribe_url=`), `sender.py`, `server.py`, `helpdesk.py` (key scrubbed, patterns), `help_guide.md` (5 how-to-fix bullets), `static/app.js` (Settings group, card note, lead-card line), `docs/guide/chapters.json` (h4 "Unsubscribe link (email)" in the setup chapter).
- **Data.** Column `leads.unsub_token`, unique partial index `leads_unsub_token`, table `unsub_events(code PRIMARY KEY, clicked_at, how, lead_id, applied_at)` (each code applied once). Migration rehearsed on a copy of the live DB: all old data identical; second start-up changes nothing.
- **Settings.** Group `unsubscribe`: `url`, `key` (generated, masked, scrubbed), `verified_url`, `every_min` (30), `test_token`. URL must start `https://script.google.com/macros/s/` and end `/exec` (else 400 "paste the Web app URL that ends in /exec"). The link is used only when `url` is set and `verified_url == url`. An unreadable settings.json makes `Settings.update` raise (nothing saved); a corrupt one is copied to `settings.bad` first.
- **Routes.** `GET /api/unsubscribe/script`, `POST /api/unsubscribe/test` (optional `{url}`), `POST /api/unsubscribe/check`; `GET /api/status` gains `unsubscribe` (9 keys).
- **Review findings fixed (5 reviewers + 5 skeptics).** S1 List-Unsubscribe was RFC 2047-encoded (now one plain line). S2 code-creation failure plus log failure could strand the message (now safe). G1 `@OnlyCurrentDoc` (access to this spreadsheet only). G2 script made outside the Sheet gives a clear "open it from the Sheet" message. G3 tab read / create under the lock, missing header repaired. G5 visitor wording. G4 skipped by design (Apps Script always answers 302; wording only). F1 URL with space / odd characters refused so the key cannot leak. F2 a corrupt / unreadable settings.json is never rewritten from defaults. F3 changed interval / first check after pasting a URL take effect soon. F4 non-JSON answers get accurate messages (not always "sign-in page"). D1 lead card says "Unsubscribed with the email link, <date>". D2 reply kept, earlier stage logged. D3 token never sent to the page. D4 = C4. U1 / U2 numbered setup steps incl. the wait for a check. U3 a failed Save keeps what was typed. U4 Test link uses the box text. Safety net added in rehearsal: `fetch()` scrubs the key from any lower-layer error text. **Dropped:** D5 (learning / reply stats count a click like "said stop" - existing behaviour, judgement call).
- **Rehearsal (copy of live DB, fake SMTP, fake Google, node, headless Chromium).** 188 checks all pass: migration 27, node page 5, fake Google 50, send 31, unsubscribe apply 27, page 48. No real mail, no network, port 8765 untouched.
- **User steps after deploy.** Restart Reachout when nothing is mid-send. Create a Google Sheet, Extensions > Apps Script, paste the script from Settings > Unsubscribe link ("Copy Google script"), Deploy > New deployment > Web app (Execute as Me, Anyone), allow access ("hasn't verified" screen: Advanced > Go to ... (unsafe) > Allow), paste the /exec URL, "Test link", then "Send a test email to me" and click the link.
- **Still open.** The first real Google set-up and a real click are the first live test. The script.google.com link may change spam scores: re-run mail-tester. Gmail's own one-click POST gets a 302 from Apps Script, so Gmail's Unsubscribe button may show an error (the body link always works); drop `List-Unsubscribe-Post` only if a real Gmail test shows trouble. A stale test-click line can stay visible after the URL is cleared (cosmetic).
- **Deploy.** Together with the bulk buttons: see the deploy checklist (scratchpad `deploy-checklist.md`). Do not copy only part.

## Update 2026-11-28 (2) - bulk Draft / Approve buttons

- **Status: Reviewed 2026-11-28; Deployed to C:\Reachout 2026-11-28 with the unsubscribe link (needs a restart).** Test count: 840 collected (15 new in `tests/test_server_bulk.py`); 838 passed, the 2 failures were `test_unsubscribe.py` / `test_unsubscribe_gs.py` (other session mid-edit, not ours).
- **Review fixes (app.js).** (1) The approve buttons now recompute the draft list at click time: an edit typed after the bar was drawn used to be approved as the old server text. (2) New `markDirty(id)` redraws the bar counts when a textarea gets an edit. (3) `renderCards` clears `state.dirty` because every textarea is rebuilt from server text there (typing in Search / a box drops an unsaved edit; the stale flag used to freeze refresh and wrongly leave the message out). (4) After a bulk approve the tick boxes are synced with the cleared selection.
- **Rehearsal (copy of live DB, no sender):** the 85 drafts of batch `jobs-2026-11-27` approved (approved messages 24 -> 109, approved leads 24 -> 109); the 3 other drafts stayed draft; second run approved 0; sent 237 before and after, 0 `sending`; bad bodies and 501 ids give 400; empty list changes nothing; `only_ready` queued 0 for a drafted and an approved lead, old `lead_ids` path still queues.
- **Smoke test (headless Playwright, port 8801, throwaway copy):** ticking 2 cards gives "Approve selected (2)", the pop-up and the toast "2 approved" appear; Search typing changes the counts and keeps focus; "Draft all ready" count follows the batch box (4 / 4 / 0); selection survives 6.5 s; a draft with an unsaved edit is left out (pop-up says so); no console errors. Leads screenshots were not re-taken.
- **Why.** The user approves every Reachout message one card at a time, which is slow with dozens of drafts per import. They asked for shortcut buttons: draft the selected leads, approve the selected drafts, and approve all drafts on screen.
- **User decisions (2026-11-28).** Approve all covers only the drafts on screen (current filters, at most 200), never hidden ones, and a pop-up shows the count first. "Draft selected" and "Draft all ready" both follow the narrowing boxes (import, kind of message, market, PIN code, min. reviews, search), not the stage buttons. "Draft all ready" moved from the top toolbar into the new bar above the cards.
- **Files.** `reachout/server.py` (`_approve` helper, new route, `only_ready` on draft); `static/app.js` (`shownLeads()` / `narrowedLeads()`, tick boxes, bulk bar); `static/app.css`; `tests/test_server_bulk.py` (new); guide chapter "Screen-by-screen reference", Leads tab section "Bulk bar above the cards".
- **Endpoint.** `POST /api/messages/approve_many` body `{"message_ids": [ints]}` -> `{ok, approved, skipped: [{id, reason}]}`. 400 if the body is not a list of ints or has more than 500 items. `POST /api/draft` accepts `only_ready: true`: only leads whose stage is `ready` right now are queued.
- **Invariants.** Bulk approve only takes ids the page showed and never approves hidden drafts. Nothing here sends, edits text or re-drafts an existing draft. Single approve and bulk approve share `_approve` (draft status only, Do-Not-Contact refused). `only_ready` never re-drafts a drafted or approved lead.
- **Deploy.** Copy the package over `C:\Reachout`, rebuild the guide PDF (see `docs/guide/README.txt`), restart Reachout once (new server route).

## Update 2026-11-28 - Hiring brands: Set aside button

- **Deployed to C:\Reachout 2026-11-28 (needs a restart); backups `backups\*-before-set-aside-2026-11-28.*`. 765 tests pass (757 + 8).**
- **Rehearsal 2026-11-28 (scratch copy of live DB):** 52 flagged (7 agency, 45 off-topic, 0 recruiter); set-aside skipped 52, unflagged jobs leads unchanged, whole-DB sent 233 before and after; un-skip gives `ready`.
- **Why.** 100 hiring-brand leads were imported before the agency / recruiter / off-topic filters existed. This gives a one-click way to set aside the ones today's filters would hold.
- **Files.** `store.skip_lead(conn, lead, reason, detail)` (reject open messages draft/approved/failed/not_on_wa + `set_stage` skipped + log; the per-lead "skip" action in `server.py` now calls it with the same strings);
  `jobleads.flagged_leads(conn)` and `jobleads.set_aside(conn, lead_ids)`; `server.py`; `static/app.js` (note box at the top of the Hiring brands tab); tests in `test_jobleads.py` and `test_jobs_wiring.py`; guide chapter "Hiring brands" (one paragraph).
- **Endpoint.** `GET /api/jobs` gains `set_aside: {count, items:[{lead_id, name, job_title, stage, why}]}`; `POST /api/jobs/set_aside` body `{"lead_ids": [ints]}` -> `{ok, skipped, ignored}` (400 if not a list of ints).
- **Invariants.** Never sends, approves or deletes. Only `source='jobs'` leads in stage needs_scan/ready/drafted/approved with no sending/sent/check_manually message. `set_aside` re-checks every id against the current rules (unflagged ids are ignored); an empty or missing list touches nothing.
  Skip reasons: "set aside: looks like an agency / a recruiter / job is not e-commerce work". Undo = Leads > Skipped > Un-skip (`importers.stage_for` puts a jobs lead with an email back to `ready`).
- **Deploy.** Copy the package over `C:\Reachout`, rebuild the guide PDF (see `docs/guide/README.txt`), restart Reachout once.

## Update 2026-11-27 (3) - Hiring brands round 2 (more job sources, filters)

- **Deployed to `C:\Reachout` on 2026-11-27; needs one restart (until then the old server runs). 757 tests pass. The dev copy is uncommitted.**
- **More job sources.** Every source goes through `jobleads.add_candidates(conn, rows, found_via)`. New column `job_candidates.found_via`
  (adzuna / jooble / careerjet / alerts), added by an ALTER migration in `ensure_schema`; old rows become 'adzuna' (checked on a copy of the live DB: 329 rows -> 'adzuna', second run changes nothing).
  - `reachout/jobsources.py`: Jooble (POST `https://jooble.org/api/{key}`; the user's key allows 100 calls/day, so `jooble_daily_cap` = 90),
    Careerjet v4 (GET `search.api.careerjet.net/v4/query`, basic auth with the API key; setting `careerjet_key`, old `careerjet_affid` still read; cap 200).
    Daily caps live in table `job_api_calls`. A call with no answer is retried once. `SourceRefused` is raised for 401, 403, 429 and quota answers.
  - `reachout/jobalerts.py`: reads LinkedIn / Indeed / Naukri job-alert emails from one Gmail. IMAP + app password, STRICTLY read-only
    (`select(readonly=True)`, `BODY.PEEK`, never STORE / COPY / MOVE / EXPUNGE). Plain parsers per sender layout; if they fail an AI fallback runs
    (prompt-injection-safe, output validated, `ai_cap` 40). Table `job_alert_seen` records mails already read. Country from the location, else from the job URL host.
    Settings in `jobs.alerts`. **The sender addresses are from memory and not yet confirmed against real alerts: check the first real alert mails.**
- **Email finder**: Shopify sites (detected by `cdn.shopify.com` etc.) also try the policy pages and `/pages/contact` (budget 8); other sites try `/privacy-policy` and `/privacy` (budget 7).
- **Filters in `add_candidates`**: agency filter (status `agency`; strong words only - digital, infotech, software, media, agency, marketing, creative, consulting;
  weak words like solutions / technologies removed after Wakefit Solutions was wrongly flagged); "HR" -> recruiter; job-title relevance filter (status `off_topic`;
  Amazon seller-side roles count, Amazon's own jobs do not). Off-topic rows are stored but hidden from "All"; Bring back restores them; a later relevant job upgrades an off-topic row to new.
- **Wiring**: `config.py` masks `jooble_key`, `careerjet_key`, `careerjet_affid`, `jobs.alerts.app_password` (+ `plural()` helper); `helpdesk.py` scrubs them before "Ask AI";
  `server.py` `JobsRunner` modes search (all configured sources; one failing does not stop the others; per-source status line), process, alerts; new `POST /api/jobs/alerts`;
  GET `/api/jobs` adds `sources` and `found_via`. Page: Settings groups Job sites / Job alerts (Gmail) / What to look for, "Read job alerts" button, usage line,
  found-via badge + "Found by" filter, Agency and Off-topic chips. New files `jobsources.py`, `jobalerts.py` (+ tests).
- **Rehearsal 2026-11-27**: 2 real Jooble calls -> 20 found, 19 off-topic, 1 agency; fixture alerts -> 9 jobs, 5 brands ready, each email domain matching its site;
  read-only IMAP confirmed; the 400 messages for alerts off / no password work. Fixed after it: agency weak words, off-topic rows stored, plural wording.
  Deploy smoke test (throwaway folder, port 8797, no keys): All hides the off-topic row, the Off-topic chip shows it, Bring back makes it new, no console errors.
- **Backups**: `backups
eachout-before-hiring-round2-2026-11-27.db` (integrity ok, 812 leads) and `settings-before-hiring-round2-2026-11-27.json`.
- **User guide**: chapter "Hiring brands" rewritten (job sites + where each key comes from, Gmail alerts + app password + IMAP, Read job alerts, Agency / Off-topic / Bring back, daily limits);
  `C:\Reachout\Reachout_User_Guide.pdf` rebuilt, 57 pages.
- **Still open, waiting on the user**: a Careerjet v4 API key (the partner-link code was refused with 401); Gmail alerts + app password; activating the Adzuna plan;
  the US postal address (Settings > Sender > Address); confirmation of the pitch service lines.

## Update 2026-11-27 (2) - Hiring brands

- **Deployed to `C:\Reachout` on 2026-11-27; needs one restart (until then the old server runs). 607 tests pass. The dev copy is uncommitted.**
- **Plan**: `C:\Users\Huzefa\.claude\plans\cuddly-swimming-puzzle-of-9b33e4da-03e7-492e-bdf3-a889974eca23.md`.
- **What it is**: new **Hiring brands** tab. Searches the Adzuna job API (free key from developer.adzuna.com: app id + app key
  in the tab's Search settings) for India + USA openings with keywords like shopify / ecommerce manager. Drops recruiters and
  duplicates. The user's outreach pitch: outsourced YAE Digital team instead of a hire.
- **Finding the website** (`jobleads.py`): a website already typed -> a domain guess from the name (max 8 candidates, parked /
  for-sale pages rejected, a title match needed except for the country's first TLD, trimmed names such as Bewakoof ->
  bewakoof.com) -> Google Maps lookup through `C:\MapsScraper` (`maps_lookup.py` + `maps_lookup_child.py`, run with
  MapsScraper's own `.venv`). Maps lookups: daily cap (default 40), at least 25 s apart (`jobs.maps_gap_seconds`), they share
  MapsScraper's own daily search count and run lock (so they report busy while its window is searching). A Google check, busy
  or paused state pauses Maps for that run and those companies stay `new`. Otherwise the row says "Needs a website address"
  (`website_needed`) with a box where the user types the site.
- **One safe email**: read from at most 5 site pages, robots.txt obeyed. Email domain must equal the website's, site live and
  not parked, MX record required, junk / placeholder addresses dropped. Order: business boxes and person names ->
  support / press -> hr / careers.
- **Import** ("Import ready ones"): leads with source `jobs`, pitch `hiring`, batch `jobs-YYYY-MM-DD`. No phone goes on the
  lead (the Maps phone is kept in `extra`).
- **Sending rules**: EMAIL ONLY, never WhatsApp. These leads are exempt from the Gmail / Yahoo-only option; other leads keep
  it. US leads are refused until Settings > Sender > Address (postal address, CAN-SPAM) is filled in. The user approves every
  draft. Pitch = AI core of 40-90 words (`HIRING_PROMPT` / `INTL_HIRING_PROMPT`, fallback `hiring_template`, subject "Your
  <role> opening"). One email follow-up via the existing button. Learning and steer keep the hiring pitch separate.
- **Files**: new `reachout/jobleads.py`, `maps_lookup.py`, `maps_lookup_child.py`, `tests/test_jobleads.py`,
  `tests/test_maps_lookup.py`, `tests/test_jobs_wiring.py`. Changed `config.py` (`jobs` group, key masked, env
  `ADZUNA_APP_KEY`), `importers.py`, `writer.py`, `steer.py`, `learning.py`, `sender.py`, `server.py` (`JobsRunner`,
  `/api/jobs*`), `static/index.html`, `static/app.js`. New table `job_candidates` (created by `jobleads.ensure_schema`).
- **Rehearsal** (throwaway folder): 8 seeded brands, 4 ready (Mamaearth, Brooklinen, Parachute Home, Glossier), each email's
  domain matching its site; the US gate refused drafts until an address was set; 3 drafts (1 IN, 2 US) passed all checks and
  the channel stayed email even with a phone added. Fixed after it: the for-sale bombas.co guess, the Maps gap, email order,
  trimmed-name guesses.
- **Backups**: `backups\reachout-before-hiring-brands-2026-11-27.db` (integrity ok, 812 leads, 344 messages) and
  `settings-before-hiring-brands-2026-11-27.json`.
- **User guide**: new chapter 5 "Hiring brands" in `docs\guide\chapters.json`; `C:\Reachout\Reachout_User_Guide.pdf` rebuilt,
  55 -> 57 pages. (Guide rebuild needs an ABSOLUTE guide dir argument for `build_guide.py`; delete the `guide.html` and
  `pass1.pdf` it leaves behind.)
- **Still open, waiting on the user**: an Adzuna key (none yet, so the live Adzuna search is untested); a real postal
  address for the US footer; confirmation of the service lines and the opening "an e-commerce and Shopify agency in Pune".
- **Known limits**: sites that block scripts (403) end as `site_down` or `website_needed`; many brands list no email on
  their site; Maps lookups use up MapsScraper's daily search count. The Maps lookup and Adzuna calls are untested live.

## Update 2026-11-27 - international wording + self-learning

- **Deployed to `C:\Reachout` on 2026-11-27; needs one restart (until then the old server runs). 534 tests pass. The dev copy is uncommitted.**
- **Plan**: `C:\Users\Huzefa\.claude\plans\i-want-the-reachout-cozy-sky-of-39901996-320a-4bc6-ae89-c196361b1bea.md`.
- **International wording**: a lead outside India gets no sender city, no "local", "in person", "nearby" or India
  wording in greeting, subject or text. India prompts are unchanged. Decided by `market.py` from `leads.country`.
- **New modules**:
  - `market.py`: `market`, `MARKET_SQL`, `place_for`.
  - `steer.py`: `pick_angle` (Thompson sampling), `pick_examples` (max 2 winners + at least 1 gold), `avoid_list`,
    `user_edits`, `lessons_for`, `core_final`, `mask`.
  - `learning.py`: `stats`, `evidence`, `review`, `due`, `summary`, `add_lesson`, `set_lesson_status`; `Learner`
    thread wakes every 600 s; review every `learning.every_days` = 7.
- **Data**: new column `leads.country`, backfilled at start (only rows with `''`). New message columns `ai_body`,
  `ai_subject`, `core_final`, `reject_reason`, `learn_note`. New tables `lessons` and `learning_reviews`.
- **Settings**: `sender.place_abroad` (default `''`); `learning {on, every_days}`. `learning` and `scraper` are now
  whitelisted in `save_settings`.
- **writer**: `INTL_SYSTEM_PROMPT` / `INTL_NO_SITE_PROMPT`, `prompt_for`, `RULE_11`, `market_problems`,
  `_intro(where)`, `assemble(market)`. Follow-ups use `place_for`; `strip_place_from_unsent` removes the place from unsent
  drafts. India prompts unchanged.
- **server**: `/api/learning`, `/api/learning/review`, `/api/lessons`, `/api/lessons/<id>/(on|off|delete)`. Reject stores
  `reject_reason` and `detail` 'rejected by you'; save stores `core_final`. `_startup_fixes` runs before the Sender
  (tries the Settings city AND "Pune").
- **Page**: Learning tab; market chip + filter; `place_abroad` field; reject prompt; "Learning used:" line on drafts.
- **Review fixes**: intl gold never falls back to the in-person example; `Learner.status` shows running as soon as a
  review is queued; a full gosom CSV with a spelled-out country reads US phones as US; learning masking uses
  `steer.mask`; startup strip also tries "Pune"; learn_note double "style:" prefix fixed; `user_edits` texts capped at
  600 characters; review prompt warns against conclusions from tiny numbers.
- **Rehearsal on a copy**: 41 Nevada drafts fixed (25 approved -> draft); 230 sent rows unchanged; countries IN 695 /
  US 64 / blank 53; a second start changed nothing. First India lesson: "Keep messages longer than 45 words as shorter
  lengths yielded no replies" (weak evidence).
- **Backups**: `backups\reachout-before-learning-2026-11-27.db` (integrity ok, 812 leads, 342 messages) and
  `settings-before-learning-2026-11-27.json`.
- **Judgement calls left**: the thin gate counts edits by `created_at`; international messages still go out in the IST
  send window; the signature postal address stays for US emails (CAN-SPAM).
- **Note at deploy**: Settings > City said "India" (changed 2026-11-27 10:44), so Indian drafts would say "in India".

## Update 2026-11-26 - WhatsApp replies read automatically (chat list only)

- **Plan**: `C:\Users\Huzefa\.claude\plans\auto-update-responces-from-tingly-lake-of-d07945a3-c212-4258-bf2f-0f33a87936ac.md`.
  Built dev-side, reviewed + rehearsed, then **deployed to `C:\Reachout` on 2026-11-26 (needs one restart; until then the old server runs)**. Dev copy is uncommitted.
- **What it does**: for each WhatsApp number that sent a first message and whose leads are still waiting, Reachout reads
  the **last message in the chat list** (no chat is opened). A reply moves the lead to **Replied**, shows the reply
  text on the card, and the AI suggests Interested / Not interested / Stop; the user accepts or changes it. A clear
  "stop" reply goes straight to Said stop + Do-Not-Contact.
- **User decisions**: Replied + AI suggestion. Chat list only, so no blue ticks go to the business and unread marks stay
  on the user's phone. Runs every 30 min during the send window, between sends, and **Check replies now** works any
  time Reachout is open.
- **Reading (`whatsapp.py`)**: `read_chat_list(stop_before, *, max_steps=80, today=None) -> ChatList(screen, rows, outline)`;
  `ChatRow(title, preview, time_text, outgoing, unread)`; `parse_row_time(text, today)` for en-US labels ("10:42 AM",
  "Yesterday", weekday names, dates). Selectors `SEL["chat_list"]` and `SEL["chat_rows"]`. **Not verified on the real
  WhatsApp Web site** (fake pages only). If 0 rows are read on a ready screen, an outline is saved to
  `logs\wa-dom-*-chatlist.txt`; fix the selectors from it.
- **Matching and applying (`replies.py`, new)**: `candidates` (leads still waiting + read-back date), `match` (phone
  digits in the title, else a unique saved name), `is_reply` (incoming, not our own text), `apply` (returns "new",
  "stop", "updated", "same" or "kept"), `classify_pending` (max 10 AI calls per check), `scan_number` (returns the
  summary text for the status line; a dict `screen, chats, new, stop, updated, already, ai_done, ai_errors, outline, text`).
  `match` tags each paired lead with `via` = "phone" or "name"; `apply(conn, lead, text, now, *, allow_stop=True)`.
- **Never overrides**: `apply` only touches contacted / followed_up / check_manually leads, or a scanner-made
  `replied` lead with no `outcome_at`. Interested, not interested and opted-out leads are left alone. The scanner never
  sets `outcome_at`, which marks the user's own decision.
- **AI (`writer.classify_reply`)**: `(our_text, reply_text) -> (guess, why)`; guess is interested / not_interested /
  stop / unclear; `why` is at most 80 chars. An AI error leaves the guess empty and it is retried on the next check.
- **New lead columns**: `reply_guess`, `reply_why`, `reply_channel` (added by `store.init` through the later-columns list; plain `ADD COLUMN`, no lead data changed).
- **Setting**: `replies {auto: true, every_min: 30}`.
- **Route / state**: `POST /api/replies/check` (409 when no WhatsApp number is on; otherwise queues the `check_replies` sender
  command). `GET /api/status` has `new_replies` (leads in `replied` with no `outcome_at`) and `replies`
  `{last_at, summary[], running, error}` (from `Sender.state["replies"]`; old servers lack it, so the page hides the block).
  Settings key `replies` is whitelisted in `POST /api/settings`.
- **Screen labels**:
  - Send tab: button "Check replies now" and a replies status line.
  - Settings tick box: "Check WhatsApp replies every 30 minutes during the send window".
  - Leads filter: "New replies"; top chip "N new replies".
  - Lead card: "Replied on WhatsApp, <time>:" and "AI thinks: ..." (the suggested button is highlighted).
- **Scheduling**: `Sender._auto_replies` (in `_tick`, only inside the send window, every `every_min`) scans each enabled,
  unpaused number whose window is ALREADY open and `ready` (never opens one). The button runs `_check_replies_now`: any time,
  opens windows as needed, skips numbers paused for QR / block. Both run on the sender thread, so a scan can never overlap a
  send. `_reply_result` applies the screen seen: `needs_login` -> that number paused (QR); `blocked` -> same effects as a
  blocked send (`_block_wa_settings`, the `_finish_wa` block code moved verbatim: WhatsApp switched off in Settings, number
  paused, channel paused) and **the remaining numbers are not scanned**; an exception on one number is logged and the next
  number still runs.
- **Review (fresh Sonnet, 2026-11-26)**: send safety OK (read-only JS, no click / type / goto except the base URL; `_finish_wa`
  refactor identical; AI calls happen with no DB connection open; replied leads are excluded from the send queue, due
  follow-ups and drafting; draft / approved messages are rejected). **3 defects fixed, 8 tests**: (1) stop regex was too loose
  ("stop by our shop" -> DNC): `stop` now needs to be the whole message or be followed by a stop-type word
  (`test_stop_regex_not_loose`, `test_stop_regex_clear_stops`); (2) a chat whose last message is OLDER than our first
  message (e.g. a `check_manually` lead that never got our text) counted as a reply: `is_reply` now compares the row's day with
  the first-message day (`test_is_reply_ignores_row_older_than_our_first_message`); (3) a chat matched only by saved name
  could put the wrong lead on DNC: it now only becomes Replied with guess `stop` / "looks like stop - check the chat"
  (`test_name_match_never_puts_lead_on_dnc`). Judgement calls left: a name match can still pick a different person with the
  same saved name (fixed only for stop); chat-list selectors / `data-icon` outgoing detection are untested on the real site;
  an own text typed by hand on the phone with a missed tick icon looks like a reply; Hindi stops ("band karo") are not auto-
  detected (the AI suggests them).
- **Tests**: 464 pass (456 before the review). **Backups**: `backups
eachout-before-wa-replies-2026-11-26.db` (748 leads, 291
  messages, integrity ok) + `backups\settings-before-wa-replies-2026-11-26.json`.
- **Rehearsal** on a copy of the live data (deleted; sending off, keys blanked, no `wa-profile`): migration added the 3 columns
  and changed no lead / message (only the old crash-recovery moved 1 message that was `sending` in the backup to
  `check_manually`); a fake chat list of 8 rows (3 replies incl. Hindi + Hinglish, 1 stop, 1 outgoing, 1 `interested` lead,
  1 group, 1 unknown number) -> exactly 3 `replied` with snippet + AI guess, their draft/approved follow-ups rejected, the stop
  lead `opted_out` + 3 DNC keys, others untouched; a second scan changed nothing. Dev server on port 8796: Send tab Replies
  block, "3 new replies" chip, Leads > New replies (3 cards, reply box + "AI thinks"), Settings tick box; 0 page errors
  (one favicon-type 404 console line).
- **Needs one restart** of Reachout (user does it when nothing is mid-send); the page works against the old server (block hidden).
- **User steps after deploy**: restart Reachout (when nothing is mid-send) -> Send tab -> **Check replies now** ->
  compare the summary with 2-3 chats on the phone -> Leads > **New replies** and accept or change each AI suggestion.
  If it reads 0 chats, send the `logs\wa-dom-*-chatlist.txt` file.

## Update 2026-11-23 (night) - several WhatsApp numbers

- Deployed to `C:\Reachout` (needs one restart; until then the old server runs), 386 tests pass (383 from the build +
  3 from the review). Plan: `C:\Users\Huzefa\.claude\plans\i-want-to-add-quirky-blum-of-85850b5c-d3b0-4f62-88c5-9be620a620ef.md`.
  Built by Sonnet helpers (data, sending, server + page), reviewed / fixed / rehearsed / deployed by a fresh Sonnet.
- **What**: WhatsApp sends from up to 10 numbers ("WhatsApp accounts"), each with its own login folder, daily limit,
  pause state and spacing; they take turns. User decision: a block / limit screen on one number stops ALL numbers.
- **Data**: table `wa_accounts` (`id, label, profile, enabled, daily_max, paused_reason, created_at`) + column
  `messages.wa_account_id` + index `messages_wa_account`. "WhatsApp 1" = login folder `wa-profile` (the user's existing
  login), `daily_max` = the old `caps.whatsapp` (30). New numbers use `wa-profile-<id>` (ids are never reused).
- **Module `wa_accounts.py`**: `list_all, get, add, update, set_state, delete, profile_dir, sent_today, room_today,
  total_cap, first_accounts, may_send, migrate(settings)`, `WaAccountError`, `MAX_ACCOUNTS = 10`. `migrate` runs at every
  start (`server.main`, next to the mailbox migration), acts only when the table is empty, backfills `wa_account_id = 1`
  on WhatsApp messages in `sent` / `check_manually` and nothing else.
- **Sender** (`Sender._tick_whatsapp`, a copy of `_tick_email`): ready numbers = on, not paused, room today, own
  next-due passed; the one that sent least today goes first; each sends the first waiting message it `may_send`; then its
  own next-due (even spread over the rest of the window, +-20 %, never under `min_gap_s.whatsapp`). `caps.whatsapp` is no
  longer read (the status chip shows the sum of the turned-on numbers). `_send_one(..., wa_acc)` stores `wa_account_id`
  right after `claim_for_send`; a first message that goes back to `approved` (or `failed`) loses it (nothing was sent), so
  another number can take it or a retry is not tied to the old one. The daily count includes `sending` /
  `check_manually` and survives restarts (counted from the database).
  - **Pauses live in the database** (`wa_accounts.paused_reason`): QR needed -> that number only (`SCAN_PAUSE`); 3
    problems in a row -> that number only (`FAILS_PAUSE`); block / limit -> that number paused **and**
    `channels.whatsapp` off **and** channel pause, the loop stops at once and nobody sends after a restart (invariant 6).
  - **Follow-up** goes only from the number that sent the lead's first message; if that number is off / paused it waits.
  - **Windows**: one `WhatsApp` object per number, at most `MAX_OPEN_WINDOWS = 3` open (least recently used closed
    first, never the one in use); windows of turned-off / deleted numbers are closed on the next tick.
  - **Shared Playwright driver** (`whatsapp._playwright()` / `shutdown()`): started lazily on the sender thread;
    `WhatsApp.close()` closes only its window; a failed launch calls `shutdown()` so the next attempt starts clean; on
    thread exit all windows close, then the driver stops. Selectors, `send`, `_prepare`, `_press_and_verify` untouched.
- **Exact pause texts** (also in `helpdesk.KNOWN`): `scan the QR code in this number's WhatsApp window`;
  `WhatsApp shows a block / limit screen on this number - all WhatsApp sending stopped`;
  `3 problems in a row - check the log, then resume it`; `paused by you`. Turned-off number + Open window / Self-test:
  `Turn this number on first.` (route -> 400; sender command only sets `last_test`; the two buttons are hidden).
- **Routes** (same Host / token / Origin checks): `POST /api/wa_accounts` (add: `label`, `daily_max`),
  `POST /api/wa_accounts/<id>/(open|test|pause|resume|enable|disable|save|delete)`; bad input -> readable 400.
  `/api/status` gains `wa_accounts` (row + `sent_today`, `followups_waiting`, `next_due`, window state, `is_original`)
  and `max_wa_accounts`; `caps.whatsapp` = `total_cap`. `/api/leads` messages carry `wa_account_label`. Old `/api/sender`
  `open_whatsapp` / `test_whatsapp` act on the first turned-on number.
- **Page**: Send tab "WhatsApp numbers" table (state, `sent today / per day`, follow-ups waiting, next send; Open window,
  Self-test, Pause / Resume, Edit (two `prompt()` boxes), Turn off / on, Delete except the original, Add WhatsApp number);
  top chip "WhatsApp numbers: N on"; chip "from WhatsApp 2" on sent messages; Settings no longer has "WhatsApp messages per
  day". If the running server is the old one (`wa_accounts` missing in `/api/status`) the old "WhatsApp Web window" block is drawn.
- **Review fixes** (2 defects, 3 tests): (1) Open window / Self-test on a turned-off number would open a window the next
  tick closed -> refused (server 400, sender no-op, buttons hidden); (2) a first message that ended `failed` kept its
  number, so a Retry stayed tied to it (waiting forever if that number was paused) -> `_finish` clears `wa_account_id`
  for `failed` too.
- **Backups made**: `%LOCALAPPDATA%\Reachout\backups\reachout-before-wa-numbers-2026-11-23.db` (1.7 MB, opens, integrity ok,
  747 leads / 291 messages) and `settings-before-wa-numbers-2026-11-23.json`.
- **Rehearsed** on a copy of the live data (deleted afterwards; sending off, SMTP passwords blanked, no `wa-profile`): the
  migration created exactly "WhatsApp 1" (`wa-profile`, 30/day) and set the id on 154 sent WhatsApp messages, nothing else;
  leads / messages identical before / after; a second start changed nothing. Page check on port 8796 (Send, Leads,
  Follow-ups, Settings): no page errors; "from WhatsApp 1" chip on 146 contacted cards; add a number, edit name + per day,
  turn off / on, pause / resume, delete all worked; with `wa_accounts` stripped from `/api/status` the old block drew
  with no errors. Simulated sending (fake window, copy only): a second number (10/day) and WhatsApp 1 (21 already sent
  today, limit 30) alternated 2nd, 1st, 2nd, 1st...; WhatsApp 1 stopped at 30, the second at 10; no lead got two first
  messages; every sent message carried its number; 18 messages stayed approved (no room left).
- **User steps**: restart Reachout (when nothing is mid-send) -> Send tab -> **Add WhatsApp number** -> **Open window** ->
  scan the QR code with that phone -> **Self-test** -> **Edit** to set messages per day (a brand-new SIM: start near 10).
- **NOT verified**: two real Chrome profiles on the real WhatsApp Web site at once (only fake pages / headless Chromium
  in `tests/test_whatsapp_page.py`); the sent check is still the one from the earlier update. Memory use with 3 open
  windows (~0.5 GB each) not measured.
- **Left out**: automatic slow start for new numbers (set the number by hand); user guide PDF pages for this screen;
  choosing by hand which number a lead gets; reading replies. Judgement calls left as built: spacing (`_wa_due`) is in
  memory, so after a restart every ready number may send once at once (same as before for one number); an unexpected
  exception after the claim still ends `check_manually` (as before).
- **Fix (same night)**: a new number was enabled and unpaused, so the sender grabbed its window while the user was still
  scanning the QR code, got `needs_login` and paused it with the scan text, which only Open window -> `ready` cleared.
  Now `wa_accounts.add` starts a new number paused with `wa_accounts.SCAN_PAUSE` (`sender.SCAN_PAUSE` is the same
  constant; `migrate`'s WhatsApp 1 and existing rows stay unpaused), and a `sent` Self-test clears a pause starting with
  "scan" (logs "... is linked and ready to send"; block / 3-problems / paused-by-you are never cleared). Toast, note
  under the table and help guide updated. 393 tests pass (was 386). Deployed, needs one restart.


## Update 2026-11-23 (evening) - gosom scraper exports + "Scraper results…" picker

- Deployed to `C:\Reachout` (needs one restart; until then the old server runs), 340 tests pass (+8 in
  `tests/test_scraper_import.py`). New setting group `scraper` {folder `C:\GosomKit\data`, url `http://127.0.0.1:8080`};
  no schema change. Import stays manual: nothing is imported, drafted or sent by itself.
- **Scraper** = the user's customised gosom Google Maps scraper (`C:\GosomKit`, local page :8080). Each finished job
  leaves `<uuid>.csv` (full "Download" file) and `<uuid>-leads.csv` (the "Leads" file, E.164 phones).
- `importers.py`: the full gosom CSV is now recognised (columns title + link + complete_address) and converted to the
  leads-file shape (`_full_row_to_leads_row`: phone -> E.164 with `normalize_phone(region=country)`, city / pincode /
  country from the `complete_address` JSON, heavy columns dropped). All CSV reading uses `csv` over
  `io.StringIO(newline="")` with a raised field size limit (review cells > 100k chars, quoted line breaks).
  `import_mapsscraper` split into read + `import_rows`; `import_path(conn, path, batch=None)`: explicit batch wins, else
  a `<uuid>[-leads].csv` in the scraper folder gets the job name from the scraper's `GET /api/v1/jobs`, else the stem.
  Header-only CSV -> "this file has no places (the scraper job found nothing)".
- `scraper_exports.py` (new): `fetch_jobs` (only 127.0.0.1/localhost, no proxy, 2 s, None when off), `list_exports`
  (finished `-leads.csv` files newest first; scraper off -> files unchanged for 2 min; same job name twice -> batch gets
  " (dd Mon HH:MM)"), `job_name_for`. Route `GET /api/scraper_exports` (normal token checks).
- `app.js`: "Scraper results…" select before the path box (loaded once per page load, "↻ Refresh list", after an
  import); choosing fills the path box, Import sends {path, batch}. The typed path now lives in `state.importPath`, so
  the 5-second refresh no longer wipes it (that, plus the full CSV being rejected, was the user's "import got
  cancelled"). Settings: group "Scraper", field "Scraper results folder".
- Dry run (throwaway data dir, port 8796): `Downloads\preschool in mumbai.csv` 112 leads (+91, pincodes), "Las vegas
  preschool" leads file 107 (+1 phones, 57 emails), header-only file -> clear error, no message drafted.
- The user guide PDF does not show the picker yet.

## Update 2026-11-23 (later) - "Send a warm-up mail now" button

- Deployed to `C:\Reachout` (needs one restart), 332 tests pass. Code only: no schema or settings change.
- User request: test warm-up without waiting for the schedule, and send warm-up mails on a click.
- Send tab > Warm-up list: button "Send a warm-up mail now" (`POST /api/warmup_now` -> worker command
  `"warmup_now"` -> `MailWorker._warmup_now`). One round = one warm-up mail from each enabled, unpaused mailbox,
  to an enabled warm-up-list contact or another usable mailbox (same choice rule as `_tick`).
- It ignores the send window, the sending switch and `warmup.manual` (the click is the user's decision). It keeps:
  the per-mailbox daily warm-up cap (`_room`), and `_send_warmup` unchanged, so the last-moment
  `is_safe_recipient` check still holds (invariant: never a lead, never Do-Not-Contact).
- It pushes an existing `next_due` to at least now + `MIN_GAP_S`. Result text goes to `_last_test`
  ("Warm-up now: ..."), shown under the Mailboxes table. The button stays disabled for 15 s after a click.
- Found the same day: the user's warm-up mails had stopped because `warmup.manual` was false in `settings.json`
  (saved 10:51, one minute after a restart; the only writer is the Send-tab tick box, whose whole label row is
  clickable). With it off and no inbox-reading mailbox there is no receiver at all. The user ticked it again at
  10:55. `Settings.update` writes defaults merged with the file, so any save after an update also writes new
  default keys.
- Rehearsed on a copy of the live data with `mailer.send_mail` faked: 3 mails per click, only to own mailboxes or
  the list, 24 in total before the day-4 cap (8 per mailbox) stopped it.

## Update 2026-11-23 - one-click follow-ups on the other channel, "Gmail / Yahoo-type only" email option

- Deployed to `C:\Reachout` (needs one restart), 324 tests pass. Backups made first:
  `backups\reachout-before-followups-2026-11-23.db` and `settings-before-followups-2026-11-23.json`.
- Plan:
  `C:\Users\Huzefa\.claude\plans\reachout-tool-how-i-drifting-wilkinson-of-b6a8a3fd-930a-427b-b718-9127976e0f68.md`.
- **Follow-ups tab**: button "Draft all due follow-ups (N)" (`POST /api/followups/draft_all`, `App.followups_draft_all`;
  the due query now lives in `App._due_followups`, each row carries `followup_channel` + `note`). New column "Follow-up
  by". A lead that cannot be drafted is skipped, not fatal. Drafts only: every follow-up still needs Approve.
- **Leads tab**: new filter "Follow-ups to approve" (leads with a `follow_up` message in status `draft`). `FILTERS` test
  functions now receive `(stage, lead)`.
- **Follow-up on the other channel** (`writer.followup_channel(conn, lead, first, settings) -> (channel, note)`): a lead
  whose first message went by WhatsApp gets its one follow-up by EMAIL when all of these hold: setting
  `channels.followup_other` (default on), `channels.email` on, `writer.email_usable(lead, settings)`, and
  `mailboxes.outreach_ready(conn, today, test_mode=...)` (an enabled, unpaused Outreach mailbox past warm-up). Otherwise
  it stays on WhatsApp and the note says why ("email not ready: no Outreach mailbox past warm-up", "business-domain
  address", "email is switched off in Settings", "email bounced"). The email is fixed English text (no AI, source
  `template`), never "Re:", says a WhatsApp message was sent a few days ago; a no-website variant offers "the free
  sample". Same-channel follow-up texts are unchanged; an email-first lead still gets its "Re:" email follow-up. Not
  built: email first -> WhatsApp follow-up (it would need the first-contact chat check).
- **New option `channels.email_personal_only`** (Settings > Channels: "Email only Gmail / Yahoo-type addresses (never
  business-domain addresses)", default off). `contacts.FREE_MAIL_DOMAINS` / `contacts.is_free_mail`.
  `writer.email_usable` (has an email, not bounced, allowed by the option; test leads are exempt) is used by
  `pick_channel`, `followup_channel`, the lead list (`email_blocked` -> the card shows "not emailed: business address")
  and `sender._finish_wa` (a not-on-WhatsApp lead with only a refused address is skipped with a reason). Send-time guard
  in `sender._send_one`: with the option on, an approved email to a business-domain address becomes `failed` with a
  plain reason before any claim; nothing is sent.
- **Settings form** (`static\app.js`): a tick box the running server did not send is not saved while it is left unticked
  (so a new page on a not-yet-restarted app cannot switch a default off).
- **User state on 2026-11-23**: 57 follow-ups due; all 3 mailboxes still have the role "Warm-up partner", so every
  follow-up stays on WhatsApp until one is set to Outreach and passes warm-up (2026-12-04). Rehearsed on a copy of the
  live data: with an Outreach mailbox ready and the option on, 17 of the 57 would go by email and 40 by WhatsApp (39 by
  email with the option off). Of 200 lead email addresses 58 are Gmail / Yahoo-type and 142 are business domains.
- **For Part 2**: `email_blocked` is also true for a bounced address, but the card text says "business address" - give
  bounces their own chip when the bounce handling is built. `leads.email_status = 'bounced'` is already respected by
  `email_usable` and `followup_channel`.

## Update 2026-11-20 (late night) - manual warm-up: warm-up list + mailboxes mailing each other

- Deployed to `C:\Reachout` (needs one restart), 295 tests pass. Backup: `backups\reachout-before-warmup-list-2026-11-20.db`.
- `warmup_contacts` table + `reachout/warmup_list.py` (`add`, `add_many`, `list_all`, `set_enabled`, `delete`,
  `is_safe_recipient`, `is_lead_address`, `is_dnc`). **No size limit** (user decision). Refused: invalid, duplicate,
  own mailbox, any lead address (leads.email or anywhere in leads.extra), Do-Not-Contact address or DNC website
  domain, a domain without MX. MX lookups run before any insert (no DB lock during DNS).
- Setting `warmup.manual` (default on): warm-up mail goes to other mailboxes (inbox reading on or off) and to enabled
  list addresses (about half to the list). Same window / sending switch / caps as before. `_send_warmup` re-checks
  `is_safe_recipient` right before every send. A list address the mail server rejects is switched off with a note.
  `warmup_mails.to_mb = 0` + `to_contact` / `to_email` for list mails. Replies are never sent to list addresses.
- Send tab: "Warm-up list" (paste many, search, 100 per page, on/off, sent in 7 days), the manual-mode switch, and
  "Warm-up mails today" (what the user should find, mark Not spam, open and answer ~1 in 3). Fix tips + guide updated.
- New invariant (replaces 11): warm-up mail only goes to the user's own mailboxes or the user's warm-up list, never
  to a lead or a Do-Not-Contact address/domain.

## Update 2026-11-20 (night) - free version: IMAP optional, 7 AI providers, error help

- Plan: `C:\Users\Huzefa\.claude\plans\reachout-tool-update-add-resilient-cook.md` (this section). Deployed to
  `C:\Reachout`, needs one restart. 255 tests pass. Backup first: `backups\reachout-before-free-version-2026-11-20.db`
  and `settings-before-free-version-2026-11-20.json`. Built by a workflow (Sonnet/Haiku helpers, 4-lens review with 3
  skeptics per finding, 8 confirmed + fixed); lead added: data-not-instructions rule in the help prompt, a scrub fix
  (URL paths were masked as keys) and an `ai_no_credits` tip.
- **User decision: no paid mail plan until there is a paying client.** Zoho free plan has no IMAP. New column
  `mailboxes.imap_enabled` (default 0; the first start after this update clears old `imap_status` errors). No IMAP
  connection when off; warm-up mail only goes TO a mailbox with inbox reading on and an ok check (so with only free
  Zoho mailboxes there are no warm-up mails, only the ramp). Gmail preset ticks inbox reading on.
- **AI providers** (`writer.PROVIDERS`): gemini, chatgpt (group `openai`), groq, openrouter, mistral, bedrock
  (Converse API with a Bedrock API key as bearer token, `bedrock.region`, model id URL-encoded), custom
  (OpenAI-compatible, https or localhost only). `call_chat`, `call_bedrock`, `ai_order` (alternate or
  `<provider>_first`), `call_ai(settings, ...)`, `ask_json`, `test_provider`, `AI_SOURCES`. Defaults: groq
  `openai/gpt-oss-20b`, openrouter `google/gemma-4-26b-a4b-it:free` (free list rotates), mistral
  `mistral-small-latest`, bedrock `amazon.nova-micro-v1:0` in `us-east-1`. Bedrock field names were not verified
  against a live call. Settings > Test AI keys (`POST /api/ai_test`).
- **Error help**: `helpdesk.py` (`KNOWN` ~52 fix tips, `tips_for`, `scrub`, `state_summary`, `ask_ai`) +
  `help_guide.md` (the guide given to the AI). "How to fix" link next to every error; "Ask AI how to fix this"
  (`POST /api/help`, one AI call per 5 s, secrets scrubbed, error text treated as data).
- User state at deploy: 3 Zoho mailboxes on yaemail.store (saadshaikh + contactus = outreach, faihan.ecommerce =
  warm-up partner, which does nothing without inbox reading); all on day 1 of the ramp, outreach from 2026-12-04.
  Gemini key works; **the ChatGPT key has no credits** (insufficient_quota), so Gemini writes everything.
- Part 2 (`PART2.md`) still waits for the user's go. Its bounce watcher and reply reading need IMAP: on the free
  plan offer manual "Bounced" / "Replied" buttons instead.

## Update 2026-11-20 (evening) - Part 1: mailboxes, warm-up, Gemini + ChatGPT

- Part 2 spec: `PART2.md` (here and in `C:\Reachout`). Mailbox form typing bug (cursor lost every 5 s poll) fixed
  2026-11-20: renderSend now redraws `sendTop` / `sendBottom` around `mbBox` instead of replacing the whole tab.
- 2026-11-20 later: the Test result now names the real cause (`mailwork.login_hint`: IMAP off vs wrong user/password)
  and warns when the domain has no MX records or receives mail at another provider (`mailwork.domain_hint`, dnspython).
  Warm-up mails only go to mailboxes whose last inbox check was ok (a dead inbox would bounce them). User's state:
  both mailboxes were set to "warmup_partner" by the user (so no outreach mailbox); yaemail.shop has no MX/SPF/DKIM
  (GoDaddy DNS) and its Zoho login fails; Mailbox 1 (yaemail.store) needs IMAP switched on in Zoho.
- Plan file: `C:\Users\Huzefa\.claude\plans\reachout-tool-update-add-resilient-cook.md`. Part 1 is done.
  **Part 2 waits for the user's go, planned for next week (~2026-11-27)**: better email drafts (rules, spam-word
  guard, shorter envelope, mailbox name in drafts, draft-time mailbox choice), bounce watcher, reply reading.
  The email address checker was dropped by the user (they import only verified addresses).
- Deployed to `C:\Reachout`; **needs one restart**. 128 tests pass (new: `tests/test_ai.py`, `test_mailboxes.py`,
  `test_mailwork.py`, `test_server_mailboxes.py`).
  Backup before deploy: `%LOCALAPPDATA%\Reachout\backups\reachout-before-mailboxes-2026-11-20.db` and
  `settings-before-mailboxes-2026-11-20.json`.
- **AI writers** (`writer.py`): `call_openai` (chat completions, `json_object`), `ai_order` / `rest_pair` / `call_ai`.
  Settings: `openai` = `{api_key, model "gpt-5-mini"}`; `ai.use` = `alternate` | `gemini_first` | `chatgpt_first`.
  Model fields take comma-separated lists. A (provider, model) pair rests 15 min after a 429; a 401/403 rests the
  whole provider. At most 3 AI calls per draft, then the template. `messages.source` = `gemini` | `chatgpt`.
  `OPENAI_API_KEY` env var overrides the setting. The key comes from platform.openai.com (pay per use).
- **Mailboxes** (`mailboxes.py`; tables `mailboxes` + `warmup_mails`; `messages.mailbox_id`;
  `leads.email_status` / `reply_snippet` / `reply_at` are for Part 2): 1-15 outreach mailboxes and up to 5
  warm-up partners. Presets: Zoho India, Gmail, Hostinger, custom.
  - Ramp `outreach_cap`: days 1-14 = 0; then 5 / 10 / 15 a day by week, +5 a week up to `daily_max` (30).
  - `warmup_cap` = min(`warmup_daily_max` 15, 2 x day).
  - On first start `settings.smtp` becomes Mailbox 1 (`migrate_from_settings`; `warmup_start` = the day of the
    first start, so its outreach starts 14 days later). `settings.smtp` is kept.
  - The Settings SMTP fieldset is gone: mailboxes live on the Send tab.
- **Sender** (`sender.py`): each email picks a mailbox at send time (`pick_for_send`: room left, fewest sent
  today). Follow-ups go from the first email's mailbox. Spacing per mailbox, +-20% jitter. `caps.email` = total of
  all mailboxes. A login refusal or 3 problems in a row pauses only that mailbox (`paused_reason` in the DB; Resume
  on the Send tab). A message sent back to approved loses its mailbox pin. Test mode ignores the warm-up cap
  (own address only).
- **Warm-up engine** (`mailwork.py`, `MailWorker` thread): warm-up mails only go between mailbox rows, and only
  inside the send window while sending is on. Texts come from `warmup_text.py` (no AI).
  Every 15 min an IMAP pass per mailbox finds our warm-up mails by Message-ID in INBOX and the junk folder: moves
  them out of spam (MOVE, else COPY + delete with UIDPLUS), marks them read, flags ~10%, replies to ~30% (max reply
  depth 2). Non-warm-up mail is never touched (Part 2 hook). `imap_status` per mailbox. 3 IMAP failures in a row
  back off 6 h.
- The Send tab shows each mailbox's day, caps, 7-day warm-up spam rate and inbox check. With one mailbox and no
  partner, no warm-up mails go out (ramp only) and the screen says to add a Gmail partner.
- **New invariants**: 11-13 in section 5.
- **How the build was done**: lead model + Sonnet/Haiku helpers; a 5-lens adversarial review confirmed 15 issues,
- Restart rehearsal passed (deployed code, copy of the live data, sending off): starts twice cleanly, Mailbox 1 =
  saadshaikh@yaemail.store day 1 of 14 (outreach from 2026-12-04), no lead/message changed, Send + Settings render
  with no JS errors, a Gemini draft was written through the new AI loop.
  all fixed (one fix that back-dated Mailbox 1 to skip warm-up was reverted on purpose).
- **User steps**: restart; paste the ChatGPT key (Settings > AI that writes the messages; keep "Take turns");
  set Mailbox 1's From name to match `saadshaikh@yaemail.store` and switch on IMAP in Zoho; add your Gmail as a
  warm-up partner (app password); add more mailboxes later (up to 15).

## Update 2026-11-20 (later) - Zoho outreach mailbox connected (settings only, no code change)

- `settings.json` `smtp`: host **`smtp.zoho.in`**, port 465, `ssl`, user = from = `saadshaikh@yaemail.store`, Zoho app
  password. `smtppro.zoho.in` refuses this mailbox ("554 5.7.8 Access Restricted") - do not switch back to it.
- Test email to the user's Gmail arrived with SPF / DKIM / DMARC all PASS but **in spam**: new `.store` domain with no
  sending history. The user was told to warm the mailbox up for 1-2 weeks before email outreach (start ~5 a day) and
  that the From name "Faihan" does not match the address `saadshaikh@`. WhatsApp stays the main channel.

## Update 2026-11-20 - full contact details + logo on the one-page report

Deployed to `C:\Reachout` (393 sitecheck + 58 Reachout tests pass). The app needs a **restart** to load it; reports
made before keep the old Contact box until "Make one-page report" is clicked again.

- **sitecheck** `SenderInfo` got three optional fields (empty by default): `role` (printed after the contact person),
  `address` (printed instead of the city), `logo` (path to `.svg` / `.png`, max 200 KB, embedded as a `data:` URI by
  `report._logo_data_uri`; missing / wrong file = no logo). `sitecheck.toml` accepts them (relative `logo` starts at
  the toml's folder). CSS `.sender img.logo` in `templates\report.html`.
- **Reachout** `reports._config` passes `sender.role`, `sender.address` and the logo `logo.svg` (else `logo.png`) from
  the data folder (`reports._logo`). Settings has a new field "Job title (one-page report)"; address / phone / email /
  website labels now say "(report + email signature)".
- **User data** (`%LOCALAPPDATA%\Reachout`): `logo.svg` = YAE wordmark (from the business card PDF) + tagline "You Are
  Everything"; `settings.json` `sender` now: business `YAE Digital`, role `Business Development Manager`, phone
  `+91 84529 04511`, email `faihan@yaedigital.com`, website `www.yaedigital.com`, address `299M 93 Avenue Mall,
  Solapur Road, Pune-411013` (the email had been typed into the address field). `name` stays `Faihan` on purpose: it
  is the name in every WhatsApp message. Backup: `backups\settings-before-report-details-2026-11-20.json`.
- Checked on a real scan's worst case (6 cards): still one A4 page.

## Update 2026-11-18 - direct MapsScraper import, no-website message, reports on demand

Deployed to `C:\Reachout` (identical to dev; 58 tests pass in the dev venv). The running app (port 8765) still had the
old code at deploy time: **it needs a restart** to load it. On start `store._add_later_columns` adds the lead columns
`address, pincode, rating, reviews, place_id, listing_status, pitch, dup_of, import_batch, scan_dir, extra` (rehearsed
on a copy of the live DB: no lead stage or message changed). Backup made first:
`%LOCALAPPDATA%\Reachout\backups\reachout-before-mapsscraper-import-2026-11-18.db` (641 leads, 144 messages).

- **Import the MapsScraper export file as it is** (`importers.import_mapsscraper`; `.xlsx` with a `Places` sheet, or a
  CSV with MapsScraper headers). One lead per row; every column kept (unknown ones in `extra` JSON); `About` sheet
  logged; `import_batch` = file stem (the UI filters by it). Matching: place id -> phone -> real-site host (never
  `facebook.com` etc.) -> name. Same phone / same brand site but another place -> new lead `skipped`,
  `skip_reason` "same number as X" / "shares website H with X", `dup_of` set (a skipped-for-a-system-reason twin does
  not block). Same name + same phone where one side has no place id = same place (older exports). Re-import of a
  known lead fills empty fields and re-stages it only if `_restageable` (never contacted, not skipped by the user,
  not a twin): this is how the old "no website" skipped leads come back - import their raw export again.
- **Two pitches** (`importers.pitch_for`): `website` (sitecheck finding, unchanged) and `no_website` (none / social /
  Google link / dead or invalid link, or sitecheck said unusable -> `pitch` column). `stage_for` order: permanently
  closed -> no phone or email -> no_website = ready -> Google-hosted = skipped -> findings as before. Landlines are
  still tried on WhatsApp as before (not skipped).
- **writer**: `NO_SITE_PROMPT` (rules 9-10 copied from `SYSTEM_PROMPT`), `listing_facts` (website situation, rating
  >= 4.0 with >= 5 reviews, social pages), `NO_SITE_GOLD`, `NO_SITE_ANGLES`, `no_site_template`; guard extra: numbers
  must be the lead's rating / review count; `finding_code = "no_website"`; examples only from the same pitch; email
  envelope without the "outside check" lines; no-website follow-up offers the sample (English only).
  `trim_address_tail` drops a trailing locality the `_AREAS` list does not know when the place's address names it.
- **Reports on demand** (`reachout/reports.py`, action `POST /api/leads/<id>/report`, button "Make one-page report"
  for replied / interested website leads): `write_reports` for that one site, `mode=none` (no AI), PDF, sender from
  Reachout settings when no `sitecheck.toml`. The export button's command is now `run_sitecheck.bat scan` (was
  `run --mode none`, which wrote a report for every lead). Note: reports never used Gemini (`mode none` is fixed
  text; sitecheck's optional AI wording is Claude). Gemini is only used for first-message drafts.
- **UI**: import summary box; filters (import, kind of message, PIN code, min reviews, most reviews first); rating /
  PIN / address / Google Maps / Facebook / Instagram line on each card; Un-skip on every skipped lead.
- **Not done**: the user guide PDF (`docs\guide`) still shows the old import and flow - update `chapters.json` and
  rebuild when the user wants it. No real sitecheck scan was run while building this.

State as of **2026-11-14, 16:45 IST** (older). Read section 0 first. The user is **live**: real messages go to real
businesses from this app, so treat every change to sending, drafting or the queue as production work.

## 0. Read first - the live situation

- The user's running Reachout (port 8765, started 14:22) still runs **old code**. Everything below marked "new" is in
  both copies on disk but only loads after a restart (close the black window "Reachout - close this window to stop
  Reachout", double-click the Desktop icon **Reachout**).
- **Sending is paused**: `sending_enabled` was set to `false` in `%LOCALAPPDATA%\Reachout\settings.json` at about 16:30
  by the previous agent, so that 38 approved messages greeting with the full Google Maps title could not go out.
  WhatsApp is also paused in memory ("3 problems in a row", since 15:50). The user turns sending back on with
  **Start sending** on the Send tab.
- **On the next start** `store.init` adds `leads.short_name` and runs `_shorten_existing_names` once: draft / approved
  first messages whose greeting used the full Maps title get the short name ("Hi KLAY - Magarpatta - Preschools and
  Daycare team" -> "Hi KLAY team") and go **back to drafts** (note "check and approve again"). Rehearsed on a copy of the
  real DB: 38 messages change, 42 stay approved. The user must re-approve those 38.
- **The WhatsApp sent check has not worked yet on real WhatsApp Web**: all 4 real sends and 3 self-tests ended
  `check_manually` ("the text left the box but no sent bubble appeared") because the old check looked for class names
  that no longer exist; the user confirmed each by hand. The check was **rewritten (new)** to find our own message by
  its text (`whatsapp._JS_FIND`) and read the status icons next to it. It passes on fake pages
  (`tests/test_whatsapp_page.py`) but is **unverified on the real site**. After the restart, ask the user to click
  **WhatsApp self-test to my number**: the result line should start `WhatsApp test to your number: sent`. If not, read
  the newest `%LOCALAPPDATA%\Reachout\logs\wa-dom-*.txt` (a text-free outline of the chat page saved on every failed
  check) and adjust `_JS_FIND` / `SEL`.
- Settings the user should confirm: the send window now includes **Sunday** (days 0-6; the default and the user's plan
  were Mon-Sat, and they were told Sunday is off), test mode is **off**, WhatsApp cap 20/day, email channel off (no
  outreach mailbox yet), Gemini key set but it should be **replaced** (it sat in the deleted Excel workbook).

## 1. What Reachout is

A small local web app (Python stdlib server + one vanilla-JS page, SQLite) for a website-care outreach pilot in
Pune. Flow: **MapsScraper** finds local businesses -> **sitecheck** checks each website from the outside (passive
only) and writes findings + a one-page report -> **Reachout** imports the findings, lets **Gemini** draft one short
first message per lead (WhatsApp or email), the user **approves every message**, and Reachout sends the approved
ones in the background during a daily window through a **WhatsApp Web window driven by Playwright** (or SMTP email).
It drafts one follow-up per lead and records the replies the user marks by hand. It replaced an Excel/VBA tool
(deleted) that marked messages SENT without checking. The user is not a programmer: plain language, short steps.

## 2. Where everything is

| What | Path |
|---|---|
| **Dev source (edit here)** | `C:\build\work\wt-sitecheck\tools\reachout\` - git worktree `C:\build\work\wt-sitecheck`, branch `sitecheck` (HEAD 2eaa757). `tools/reachout` is **untracked / uncommitted**. Commit only when the user asks. |
| **User's running copy** | `C:\Reachout\` - Desktop icon **Reachout** -> `Start Reachout.bat` -> `tools\reachout\run_reachout.bat` -> `C:\Reachout\.venv` (Python 3.14). Also `README.txt`, `setup.bat`, `Reachout.ico`, `Reachout_User_Guide.pdf`, and a copy of this file. |
| **User data** | `%LOCALAPPDATA%\Reachout\` - `reachout.db` (SQLCipher-encrypted SQLite, WAL since 2026-12-02 (14); key in `db.key`, wrapped by Windows DPAPI), `settings.json` (secrets stored encrypted as `"dpapi:"` values since (14)), `wa-profile\` (WhatsApp Web login - a credential), `exports\needs_scan.csv`, `scans\<timestamp>` (sitecheck runs), `logs\wa-dom-*.txt` (new). Shared by both copies; never delete. |
| sitecheck | dev `C:\build\work\wt-sitecheck\tools\sitecheck` (committed in 2eaa757; DESIGN.md is its contract); copy `C:\Reachout\tools\sitecheck`. Its `.py` files differ from dev only in line endings. Its `run_sitecheck.bat` differs on purpose (prefers `C:\Reachout\.venv`; dev hard-codes `C:\build\venv-sitecheck`) - never copy it over. `sitecheck.toml` (sender details on reports) does not exist yet. |
| MapsScraper code | dev `C:\build\work\wt-sitecheck\src\mapsscraper` (imported read-only); copy `C:\Reachout\src\mapsscraper`. The user's MapsScraper app is `C:\MapsScraper`. |
| Python | dev/tests: `C:\build\venv-sitecheck`; user copy: `C:\Reachout\.venv`. Base Python `C:\Python314` (a bare `python` on PATH is this base one, without the app's packages). |
| User guide | `C:\Reachout\Reachout_User_Guide.pdf` (68 pages, rebuilt 2026-12-02 15:42 with the "Security: your data is locked" section; before that 66 pages). Source + rebuild steps: `tools\reachout\docs\guide\` (`README.txt`, `chapters.json`, `build_guide.py`, screenshots). |
| Tests | `tools\reachout\tests\` - `test_core.py` + `test_whatsapp_page.py` (49 tests, no network; the page tests use headless Chromium and skip if none is installed). |
| Autostart | Not installed (no Task Scheduler task "Reachout"): Reachout runs only while its black window is open. |
| Agent memory | `C:\Users\Huzefa\.claude\projects\c--Scraper-tool\memory\` - `project-reachout.md`, `project-reachout-app-folder.md`, `feedback-lean-builds.md`, ... This file is newer than them; trust it and the database. |

## 3. Run, test, deploy

- **Tests**: from `C:\build\work\wt-sitecheck\tools\reachout` run `C:\build\venv-sitecheck\Scripts\python.exe -m pytest`
  (pytest.ini adds `.`, `../sitecheck`, `../../src` to the path). All 49 must pass.
- **Try the app without touching the user's data**: set `REACHOUT_DATA_DIR` to an empty temp folder, then from
  `tools\reachout` run `C:\build\venv-sitecheck\Scripts\python.exe -I run.py --background --port 8796`. Leave port
  **8765** (the user's instance) alone unless asked. An in-process server without `Sender.start()` cannot send anything
  (see `docs\guide\guide_shots.py`).
- **Reading the user's database**: the app writes to it all the time, and it is encrypted (since (14)). Open it only
  through the app's store functions: `store.connect` for `reachout.db`; `store._open_keyed(path, store.key_for(<data folder>))`
  for a copy in `backups\`; `store.backup_to(dest)` to make a copy. Plain `sqlite3` cannot read it, and never call
  `store.connect` on a `backups\` path (it would create a stray `backups\db.key`). Never write to the live DB while the
  app runs. Never print `settings.json` secrets.
- **Deploy to the user's copy**: copy `tools\reachout\reachout\` over `C:\Reachout\tools\reachout\reachout\` (Git Bash:
  `cp -r /c/build/work/wt-sitecheck/tools/reachout/reachout/. /c/Reachout/tools/reachout/reachout/`), delete
  `__pycache__`, confirm with `diff -rq`, then the user restarts Reachout. Static files only need a page reload.
  The four `tools\reachout\*.bat` files are identical in both copies (they prefer `..\..\.venv`, fall back to
  `C:\build\venv-sitecheck`).
- **Guide**: when labels or behaviour change, update `docs\guide\chapters.json` (labels must match `static\app.js`
  exactly) and rebuild per `docs\guide\README.txt`. `build_guide.py` needs a Python with **pypdf** for the page numbers:
  none of the lasting venvs has it - make a temp venv from `C:\Python314` and `pip install pypdf` (not in the
  wheelhouse). Check the layout with `overflow_check.py` (anything wider than the page shrinks every page).

## 4. Code map (`tools\reachout\reachout\`)

| Module | Job |
|---|---|
| `server.py` | `ThreadingHTTPServer` on 127.0.0.1, routes, Host / token / Origin checks; `App` (API; leads carry `display_name`; saving a first message stores the greeting's name as `short_name`); `Drafter` (background drafting, each lead queued once, skipped / answered leads left alone) |
| `sender.py` | background thread: send window, caps, even spacing, keep-awake, claims, pauses, test mode; owns the WhatsApp driver |
| `wa_accounts.py` | WhatsApp numbers (table `wa_accounts`, max 10): `list_all/get/add/update/set_state/delete`, `sent_today/room_today/total_cap`, `first_accounts/may_send` (follow-up stays on the first message's number), `migrate` (existing login -> "WhatsApp 1") |
| `replies.py` | reads WhatsApp replies from the chat list (no chat opened): `candidates`, `match`, `is_reply`, `apply`, `classify_pending`, `scan_number`; stop rule -> opted_out + DNC |
| `whatsapp.py` | Playwright WhatsApp Web driver: `read_chat_list` / `ChatRow` / `ChatList` / `parse_row_time` (chat list only); `SEL` / `TEXTS`, page scripts `_JS_FIND` (our bubble by text + its icons), `_JS_TICKS` (our earlier messages: preflight), `_JS_OUTLINE` (diagnostics); `save_outline()`, `diagnose()` |
| `writer.py` | Gemini call, system prompt (rules 9-10 on names), gold examples, `guard` + `CLAIM_RULES`, `assemble`, template, follow-ups; **names**: `short_business_name`, `clean_gemini_name`, `display_name`, `greeting_name`, `replace_listing`, `listing_leaks`, `rewrite_listing_name`, `generic_reference`, email / follow-up channel: `email_usable`, `followup_channel` |
| `importers.py` | MapsScraper export import (`import_mapsscraper`, twins, re-staging), sitecheck run import (findings, report links, skip reasons, fills a missing phone, `scan_dir`), old-workbook import, `website_kind` / `pitch_for` / `stage_for`, export for sitecheck |
| `reports.py` | one-page report for one replied / interested lead (`make_report`, no AI, PDF) |
| `store.py` | SQLite schema + migrations (`short_name` column + one-time greeting rewrite), `claim_for_send`, Do-Not-Contact, log |
| `config.py` | settings file + defaults, IST (fixed +05:30, no tzdata), send window |
| `language.py` | website language (en / mr / hi) from one guarded homepage fetch |
| `mailer.py`, `contacts.py` | SMTP; phone / email / host helpers (reuse MapsScraper normalisers); `is_free_mail` |
| `mailboxes.py` | outreach + warm-up mailboxes: presets, ramp caps, `migrate_from_settings`, `pick_for_send`, `outreach_ready` |
| `mailwork.py` | warm-up engine (`MailWorker` thread): warm-up sends, IMAP pass (spam out, replies), IMAP back-off |
| `vault.py` | Windows DPAPI wrapper (ctypes, CurrentUser, entropy `Reachout-vault-v1`): `protect` / `unprotect` for text, `protect_bytes` / `unprotect_bytes`, `is_protected` (`"dpapi:"` values); used for secrets and `db.key` |
| `dbdriver.py` | the SQLCipher driver (`sqlcipher3.dbapi2`) that `store.py` uses for every connection |
| `recover.py` | recovery: `recover(folder, text)` checks the typed recovery key against the DB and re-wraps `db.key`; run by `recover_key.bat` (`run.py --recover`) |
| `emailreplies.py` | reads the one Gmail for email replies (read-only IMAP: EXAMINE / BODY.PEEK): `Reader` thread every 30 min, matches replies to sent outreach (`provider_ref`, else From), skips own / bounce / auto mail, table `email_reply_seen` |
| `warmup_text.py` | fixed warm-up mail texts (no AI) |
| `market.py` | lead market from `leads.country` (`market`: india / intl), `MARKET_SQL` filters, `place_for` (city or `sender.place_abroad`) |
| `steer.py` | learning steering for new drafts: `pick_angle`, `pick_examples`, `avoid_list`, `user_edits`, `lessons_for`, `core_final`, `mask` |
| `learning.py` | weekly lessons + stats: `stats`, `evidence`, `review` (thin-data gate, one AI call), `due`, `summary`, lesson add / on / off / delete, `Learner` thread |
| `unsubscribe.py` + `unsubscribe_gs.txt` | email unsubscribe link: `token_for`, `link_for`, `add_line`, `script_text` (fills the Apps Script template), `fetch` (reads the Sheet via `?key=`, key never in errors), `apply_rows` (once per code), `Watcher` thread |
| `static\app.js` | the whole UI; data always via `textContent` |

## 5. Invariants - do not break

1. **Nothing is sent without the user's Approve.** Never add auto-approval. Automatic rewrites of approved text move
   the message back to draft (see the start-up migration).
2. **No double sends**: `store.claim_for_send` (approved -> sending, compare-and-set) + partial unique index
   `one_send_per_kind`. Any `sending` row at startup becomes `check_manually`. Unclear results are never resent.
3. **WhatsApp "sent" means seen**: after Enter, one more bubble holding our text must appear in the open chat (outside
   chat list, header, footer, dialogs) with no clock / error icon; a recognised tick is reported as the detail. First
   messages are refused if the chat already has our messages (`_rows()` or our tick icons).
4. **Test mode** sends only to test leads whose phone / email equal Settings > Testing.
5. **Window, caps, spacing** in `sender._tick`: gap = max(min gap, seconds left / (messages left + 1)).
6. **Block / limit screen** on any WhatsApp number -> that number paused in the database **and** `channels.whatsapp` switched
   off in settings **and** the channel paused, so no number sends afterwards (survives restarts). A QR-needed number or 3
   problems pause only that number (also in the database).
7. **Message content**: Gemini writes only the core from real findings; the guard rejects links, phone numbers, "!",
   fear words, SEO / ranking claims, claims not backed by a finding, and words from the Maps title the short name
   dropped (`listing_leaks`); one retry, then the fixed template. Manual-check findings are never used.
8. **Business names**: never the full Google Maps title. Gemini returns `short_name` (decided first in the schema);
   `clean_gemini_name` accepts it only as one run of the title's own words (not a former name after "erstwhile", not a
   place, not generic, in the title's main script); otherwise `short_business_name`; `""` means greet without a name
   ("Hi, I'm ..."). Stored in `leads.short_name`; follow-ups use the name the approved first message used
   (`greeting_name`, so the user's edits win). The area list `_AREAS` is Pune-specific: extend it for new areas.
9. **Passive only**: sitecheck rules (DESIGN.md); Reachout itself only fetches a homepage once for the language.
10. **Local security**: 127.0.0.1 only, Host check, per-launch token in `X-Reachout-Token`, Origin / Sec-Fetch-Site
    checks, strict CSP.
11. **Warm-up mail only goes to addresses in the `mailboxes` table** (our own mailboxes and partners).
12. **An address that bounced never gets another email.** Part 2 sets `leads.email_status`.
13. **Reading replies only ever stops sending**, never starts it.
14. **With "Email only Gmail / Yahoo-type addresses" on, no email goes to a business-domain address** (channel choice at
   draft time + the send-time guard; test leads are exempt).
15. **A follow-up goes from the WhatsApp number that sent the lead's first message** (if that number is off / paused it
    waits), and every sent WhatsApp message records its number (`messages.wa_account_id`).
16. **Reading replies never opens a chat, never types and never sends**; it only moves a lead out of the sending queue (Replied / Said stop) and never overrides an outcome the user set (`outcome_at`).
17. Learning only changes how NEW drafts are written. It never approves, sends, edits an approved or sent message, or
    changes a lead's stage. The guard always wins over a lesson.
18. A lead outside India never gets the sender's city, "local" or "in person" wording in the greeting, subject or
    message text (the postal address in an email signature is exempt).
19. **An unsubscribe click always wins** (`unsubscribe.apply_rows`): lead -> `opted_out` + Do-Not-Contact, draft / approved
    messages rejected, applied once per code (`unsub_events`), an earlier real reply is kept. The link line and headers
    are added only when `unsubscribe.verified_url == url`; `messages.body` keeps the approved text (the sent email = body
    + the fixed line, from `leads.unsub_token`); `unsub_token` never goes to the page; only random codes go to Google.

## 6. Data state (copy of the DB at about 16:40)

- 401 leads (398 from the old Excel workbooks, 3 test leads): 80 `approved`, 313 `skipped`, 6 `not_interested`
  (2 test), 1 `contacted`, 1 `interested` (a test lead), 0 `needs_scan` (scan `scans\20261114-1546` imported 15:47).
- Messages: 80 approved, 16 rejected, 8 sent (4 by the old Excel tool, unverified; 3 to the user's own test leads;
  1 real one at 15:49, confirmed by hand).
- Next for the user: restart -> re-approve the 38 shortened drafts -> WhatsApp self-test -> **Start sending**.
  Optional: `C:\Reachout\tools\sitecheck\sitecheck.toml` (copy `config.example.toml`, fill in `[sender]`).

## 7. User preferences

- Keep builds lean; for bigger work give a token + time estimate first. Experimental tool, low volume.
- Short progress updates with ETAs on long work; the user pauses explicitly.
- Laptop: lid open, charger in; never change power settings (Reachout keeps it awake only during the send window).
- Never message real businesses while testing (test mode / the user's own number only); website checks stay passive.
- Commit only when asked. Plain language, short numbered steps.

## 8. Known limits and open ideas

- The text-based WhatsApp check is unverified on the real site (section 0). Email-mailbox and channel pauses (other than block /
  limit) live in memory only, so a restart clears them; per-number WhatsApp pauses are now in the database and survive restarts.
- WhatsApp replies are read automatically from the chat list's last message only (see the 2026-11-26 update). Email
  replies are still marked by hand (Replied / Interested / Not interested / Said stop); IMAP was left out of the quick version.
- No lead deletion (Skip this lead / Un-skip instead). Secrets are plain text in settings.json and cannot be cleared
  from the UI.
- Edits, reject reasons and outcomes now feed new drafts via `steer.py` / `learning.py` when learning is on (Settings
  `learning.on`, Learning tab switch); with it off they are still recorded. Test leads are excluded.
- "What is working" is plain counts per angle, no statistics.
- `setup.bat` assumes Python 3.14 at `C:\Python314` and tries `C:\build\wheelhouse` before the internet.

## 9. Gotchas

- Always start Python with `-I` through `run.py` (it puts `tools\reachout`, `tools\sitecheck` and `src` on the path).
- selectolax 1.0: use `selectolax.lexbor.LexborHTMLParser` (the old `selectolax.parser` raises).
- The Windows console is cp1252: pass `-X utf8` when a script prints Marathi or other Unicode.
- Shell: PowerShell is the main one; Git Bash is at `C:\Program Files\Git\bin\bash.exe`.
- The page polls every 5 s: the status line and the Send tab always re-render; only the Leads list waits while the
  user is editing or has text selected (`editing()` in app.js).
- Playwright objects belong to the sender thread: send WhatsApp work through `Sender.commands`.
