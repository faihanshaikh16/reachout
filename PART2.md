# Reachout email update - Part 2 (planned for the week of 2026-11-27)

Part 1 (deployed 2026-11-20) added 1-15 mailboxes, the 14-day warm-up, and Gemini + ChatGPT taking turns. Part 2
finishes the email side. **Start it only when the user says go.** Mailbox 1 starts sending outreach emails on
2026-12-04, so Part 2 should be live before then.

> **Update 2026-11-20 (night):** the user stays on Zoho's free plan, which has **no IMAP**, until there is a paying
> client. Rows 3 and 4 below (automatic bounce and reply reading) only work for a mailbox with inbox reading on.
> For the free version, build manual **"Email bounced"** and **"Replied"** buttons on the lead card instead, with the
> same effects (no more email after a bounce, lead to WhatsApp; Replied stops the follow-up). Rows 1-2 are unchanged.

## What Part 2 adds (plain words)

| # | Feature | What the user sees |
|---|---|---|
| 1 | **Better email drafts** | Shorter, more personal emails with a natural subject line. No spammy words. Each mailbox signs with its own name. Greetings and sign-offs vary, so the mailboxes don't send identical text. |
| 2 | **Mailbox chosen at draft time** | The email card shows "From: Name <address>" before you approve it, so you approve exactly who it comes from. Follow-ups come from the same mailbox, in the same thread. |
| 3 | **Bounce watcher** | An address that bounces gets an "email bounced" chip. It never gets another email; the lead moves to WhatsApp if it has a phone, otherwise it is skipped. A mailbox with too many bounces pauses itself. |
| 4 | **Replies read automatically** | Reachout notices replies in every mailbox. It marks the lead "Replied" (so no follow-up goes out) and shows the first lines on the lead card. A "stop" reply puts the lead on Do-Not-Contact. You still answer from the mailbox itself. |

**Not in Part 2:** the email address checker (dropped: the user imports only verified addresses), open/click
tracking, answering replies from inside Reachout, Outlook / Microsoft 365 mailboxes.

## Estimate

| | Time | Lead model | Sonnet | Haiku | Total tokens |
|---|---|---|---|---|---|
| Part 2 | ~1.5 h | ~0.5-0.9 M | ~1.2-1.7 M | ~0.1-0.2 M | ~2-3 M |

With the same 5-lens adversarial review as Part 1, add about 3-4 M Sonnet tokens. In Part 1 the review found 15
real problems, so it is worth it for the sending code.

## Rules that must still hold (HANDOFF.md section 5)

- Nothing is sent without the user's Approve. An automatic change to an approved message moves it back to draft.
- No double sends (`store.claim_for_send`), and unclear results are never resent.
- (11) Warm-up mail only goes to mailbox rows. (12) An address that bounced never gets another email.
  (13) Reading replies only ever **stops** sending, never starts it.
- Reachout reads mailboxes; it never deletes or moves real (non-warm-up) mail and never marks it read.

## Technical design (for the agent who builds it)

Code: `C:\build\work\wt-sitecheck\tools\reachout\reachout\` (dev, uncommitted). Read `HANDOFF.md` (top section)
and the plan `C:\Users\Huzefa\.claude\plans\reachout-tool-update-add-resilient-cook.md` sections 3-5 first.

### A. Email drafts (`writer.py`)
- **Prompt rules for email only**, added to `SYSTEM_PROMPT` / `NO_SITE_PROMPT` when `CHANNEL == email`:
  - Subject: 2-6 words, sentence case, about the business. No "free", "offer", "urgent", "!", ALL CAPS, prices, or
    fake "Re:" / "Fwd:".
  - Core: 50-90 words. Open with what you noticed, then one reason it matters, then one yes/no question.
- **`guard()`**, `channel == "email"`:
  - Subject spam words: free, offer, discount, %, ₹ / $, guarantee, urgent, act now, limited, click, winner, ALL
    CAPS words.
  - Body spam phrases: click here, act now, 100%, risk-free, limited time, buy now, cheap, prices.
  - Core length 40-110 words.
  - The existing "one retry, then template" stays.
- **`assemble()` email branch:**
  - Order: greeting, the core first, then one "who I am" line using the **mailbox's `from_name`**.
  - The website pitch keeps one disclaimer sentence ("I only looked at what any visitor's browser shows - nothing
    was logged into or tested.").
  - Then sign-off, the signature (as today) and the opt-out line.
  - Random greeting from "Hi / Hello / Dear ... team" and sign-off from "Regards / Best regards / Thanks / Warm
    regards".
- Two new email gold examples, one website pitch and one no-website pitch. Tidy the template fallback subjects.
- **`draft_first`:**
  - For email, choose the mailbox now with `mailboxes.choose_for_draft(conn)`, a new function: the enabled,
    unpaused outreach mailbox with the fewest unsent assigned emails; ties go to the one whose outreach starts
    soonest.
  - Store `messages.mailbox_id` and use its `from_name`.
- **`draft_followup`:** same mailbox and thread as the first email, using that mailbox's name.
- **`pick_channel`:** email is not allowed when `leads.email_status == 'bounced'`.
- **"Redraft from another mailbox"** button: shown on waiting emails whose mailbox is paused or off. It calls
  `draft_first` excluding that mailbox, so the message goes back to draft.
- The sender already respects a pinned `mailbox_id`. Its send-time choice stays as the fallback for messages without
  one. One rule changes: in Part 1, `_finish` drops the pin when a message goes back to approved. For messages
  pinned at draft time, keep the pin, because the body names that mailbox's person. Add a flag or check `kind` /
  draft-time origin.

### B. Bounce watcher (`mailwork.py`)
- Hook: `MailWorker._handle_uid`, at the "Part 2 hook" comment (row is None = not a warm-up mail). Fetch the full
  message only for candidates: From MAILER-DAEMON / postmaster, or `Content-Type: multipart/report;
  report-type=delivery-status`.
- Parse `Final-Recipient`, `Action: failed`, `Status: 5.x.x` and the original `Message-ID` (from the
  `message/rfc822` / `text/rfc822-headers` part). Match it to `messages.provider_ref`. If nothing matches, use the
  recipient address against `leads.email`.
- **Hard bounce (5.x.x):**
  - The message status becomes `bounced` and `leads.email_status` becomes `'bounced'`.
  - The lead goes to `ready` if it has a phone (WhatsApp), otherwise to `skipped` with "email bounced".
  - **Do not** add it to Do-Not-Contact: `store.is_dnc` would block the lead's WhatsApp too.
- Soft bounce (4.x.x): log only.
- **Mailbox guard:** 2 or more hard bounces in 24 h, or more than 3% of its last 50 sends -> `set_state(paused_reason
  = "too many bounces - check the list, then resume")`.
- Do not mark bounce mail read or move it.

### C. Reply reading (`mailwork.py`)
- Same hook. A message is a reply when its `In-Reply-To` / `References` contains one of our `provider_ref` values,
  or its From is a lead's `email`. Exclude mail from our own mailbox addresses and warm-up mail.
- Auto-replies (`Auto-Submitted: auto-replied`, `X-Autoreply`, subject "Out of office" / "Automatic reply") are
  only logged.
- **Real reply:**
  - Set `leads.reply_at` and `reply_snippet`: the first 300 characters of the plain-text part, with the quoted
    original removed.
  - Set stage `replied`, but only from `contacted` / `followed_up` / `check_manually`. Never downgrade `interested`
    and similar stages.
  - Log it. `queue_rows` already holds back follow-ups for replied leads.
- A first line that starts with stop / unsubscribe / remove -> stage `opted_out` + `store.add_dnc`.
- Do not mark replies read: the user still reads them in the mailbox.

### D. Screen (`server.py`, `static/app.js`)
- Email cards: "From: Name <address>", a reply snippet box, and an "email bounced" chip.
- Leads filter: "Replied by email".
- The Mailboxes table already has a "bounces 7 days" column; feed it from `messages.status = 'bounced'`.

## How to build it (same way as Part 1)

1. The lead writes a short contract (this file + function names). Take a snapshot copy of the code for diffs.
2. Wave 2a, in parallel, files don't overlap:
   - **Sonnet E** - A (`writer.py`, `mailboxes.choose_for_draft`, the `sender._finish` pin rule,
     `tests/test_email_drafts.py`).
   - **Sonnet F** - B + C (`mailwork.py`, `tests/test_mailwork.py`). Use real-looking DSN samples: Zoho, Gmail and
     Postfix style.
3. Wave 2b:
   - **Sonnet G** - D (`server.py`, `app.js`).
   - **Haiku** - HANDOFF.md / README.md.
4. 5-lens adversarial review (send safety, bounce/reply parsing, drafts + guard, UI, data), then one fixer.
5. **Lead:**
   - Full tests, plus the typing test (`typing_check.py` in the session scratchpad).
   - The restart rehearsal on a copy of the live data with sending off.
   - A deploy to `C:\Reachout`, then the user restarts.

## Checks before calling it done
- All tests pass, including:
  - DSN parsing (3 styles)
  - bounce -> no more email, lead to WhatsApp
  - mailbox bounce pause
  - reply / auto-reply / "stop"
  - an `interested` lead is never downgraded
  - the email guard + envelope
  - the mailbox name in the draft
  - redraft from another mailbox
  - a follow-up from the same mailbox
- Restart rehearsal: starts twice cleanly on a copy of the live DB, with no unexpected stage or status change.
- Live test with the user's own addresses only:
  - A test-mode email to a test lead.
  - A reply from the user's Gmail -> the lead shows "Replied".
  - An email to a made-up address at the user's own domain -> "email bounced".

## User steps after Part 2
1. Restart Reachout.
2. Look at one new email draft: check the From line and the wording, then approve as usual.
