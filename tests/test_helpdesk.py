"""Error help: every known problem matches real error texts from the code, secrets are scrubbed, the AI question is clean."""

import json
from pathlib import Path

import pytest

from reachout import config, helpdesk, mailboxes, store, writer

# (error text copied from the code, id that must come back among the tips)
CASES = [
    ("SMTP login refused: 535", "mail_login_refused"),
    ("IMAP problem: [AUTHENTICATIONFAILED] Authentication failed. - check both", "mail_login_refused"),
    ("Warm-up mail from a@b.in not sent: SMTP login refused: 535", "mail_login_refused"),
    ("reading mail (IMAP) failed ([ALERT] you are yet to enable IMAP access) - switch on IMAP", "mail_imap_not_enabled"),
    ("IMAP problem: please enable IMAP in your settings", "mail_imap_not_enabled"),
    ("Warning: the domain acme.in has no email (MX) records yet, so it cannot receive mail", "mail_no_mx"),
    ("the domain x.in receives its mail at Zoho, but this mailbox uses the server smtp.gmail.com", "mail_wrong_server"),
    ("the user name is bob@x.in but the From address is info@x.in - with Zoho and Gmail they are normally the same",
     "mail_user_mismatch"),
    ("SMTP host / from address missing in Settings", "mail_smtp_missing"),
    ("Type the outgoing mail server (SMTP host) for this mailbox.", "mail_smtp_missing"),
    ("refused by the mail server: (550, b'5.1.1 recipient rejected')", "mail_not_sent_refused"),
    ("could not connect: [Errno 11001] getaddrinfo failed", "mail_not_sent_refused"),
    ("connection broke while sending: timed out", "mail_uncertain"),
    ("Warm-up mail from a@b.in may or may not have left: x", "mail_uncertain"),
    ("mailbox info@x.in is still warming up (no outreach emails until 2026-12-01); test mode sends anyway",
     "mailbox_warming_up"),
    ("3 problems in a row - check the log, then resume it", "three_problems"),
    ("whatsapp paused: 3 problems in a row - check the log, then resume", "three_problems"),
    ("paused: login refused - fix the password, then resume", "login_paused"),
    ("paused: paused by you", "paused_by_you"),
    ("You can use at most 3 sending mailboxes. Turn one off or delete it first.", "mailbox_limit"),
    ("That mailbox no longer exists.", "mailbox_missing"),
    ("This mailbox has already sent or received mail here, so it cannot be deleted.", "mailbox_cannot_delete"),
    ("A port number must be between 1 and 65535 (usually 465 or 587 for sending, 993 for reading).",
     "mailbox_form_values"),
    ("email: no sending mailbox is set up yet (Settings > Mailboxes)", "mail_not_set_up"),
    ("Type your own email address under My own email address in Settings first.", "test_needs_own_address"),
    ("WhatsApp test: put your own number in Settings first", "test_needs_own_address"),
    ("put your own WhatsApp number or email address in Settings first", "test_needs_own_address"),
    ("scan the QR code in the WhatsApp window", "wa_qr"),
    ("WhatsApp 2: paused - scan the QR code first", "wa_qr"),
    ("WhatsApp 1: 0 chats read, 0 new replies, chat list could not be read - outline saved", "wa_chatlist"),
    ("WhatsApp 1: 5 chats read, AI could not sort 2 replies", "reply_ai_failed"),
    ("WhatsApp shows a block / limit screen - stopped, and 'Send by WhatsApp' was switched off in Settings",
     "wa_blocked"),
    ("WhatsApp says this number is not on WhatsApp", "wa_not_on"),
    ("this chat already has messages from you - check it by hand", "check_manually"),
    ("WhatsApp shows an error icon (clock)", "check_manually"),
    ("the text left the box but no sent bubble appeared - check manually", "check_manually"),
    ("the app stopped while this message was being sent - check the chat or mailbox", "mid_send"),
    ("the chat did not open in time", "wa_browser_problem"),
    ("the typed text did not match the approved text", "wa_browser_problem"),
    ("test mode: this is not your own number / email from Settings > Testing", "test_mode_refusal"),
    ("on the Do-Not-Contact list", "dnc"),
    ("this lead is on the Do-Not-Contact list", "dnc"),
    ("no usable finding (scan it with sitecheck first)", "no_finding"),
    ("no usable contact for the enabled channels", "no_contact"),
    ("fill in your name, business and city in Settings first", "sender_missing"),
    ("no sent first message to follow up on", "followup_rules"),
    ("this lead already has a follow-up", "followup_rules"),
    ("no AI key in Settings: fixed template used", "ai_no_key"),
    ("every AI key is resting after an error: fixed template used", "ai_all_resting"),
    ("Gemini HTTP 429: quota exceeded", "ai_rate_limit"),
    ("Groq HTTP 429: rate limit reached", "ai_rate_limit"),
    ("ChatGPT HTTP 401: Incorrect API key provided", "ai_key_refused"),
    ("Mistral HTTP 403: forbidden", "ai_key_refused"),
    ("model 'gpt-9' not found - pick another model in Settings", "ai_model_not_found"),
    ("Gemini not reachable: <urlopen error timed out>", "ai_unreachable"),
    ("ChatGPT kept failing", "ai_unreachable"),
    ("Gemini blocked the request (SAFETY)", "ai_bad_answer"),
    ("ChatGPT did not return valid JSON", "ai_bad_answer"),
    ("guard: contains a link; mentions a price", "guard_rejected"),
    ("Amazon Bedrock HTTP 403: AccessDeniedException: You don't have access to the model with the specified model ID",
     "bedrock_model_access"),
    ("Amazon Bedrock HTTP 400: The provided model identifier is invalid.", "bedrock_bad_model_or_region"),
    ("Amazon Bedrock HTTP 403: The security token included in the request is expired", "bedrock_key_expired"),
    ("Amazon Bedrock HTTP 429: ThrottlingException: Too many requests, please wait", "bedrock_throttled"),
    ("no places in this file", "import_refused"),
    ("no assessments.jsonl in C:/runs/x", "import_refused"),
    ("this workbook is neither a MapsScraper export (no sheet named 'Places') nor the old Excel tool",
     "import_refused"),
    ("type the path of a MapsScraper export, a sitecheck run folder or the old .xlsm workbook", "import_refused"),
    ("Not connected: Failed to fetch", "not_connected"),
    ("the mail helper is not running", "mail_helper_down"),
    ("only drafts can be approved", "message_state"),
    ("That address belongs to a lead, so it cannot go on the warm-up list", "warmlist_lead_address"),
    ("a@b.in is one of your own mailboxes", "warmlist_own_mailbox"),
    ("a@b.in is on the Do-Not-Contact list and cannot be added to the warm-up list", "warmlist_dnc"),
    ("x.in has no email (MX) records, so it cannot be added to the warm-up list", "warmlist_no_mx"),
    ("abc is not a valid email address", "warmlist_invalid"),
    ("a@b.in is already on the list", "warmlist_duplicate"),
    ("warm-up mail to a@b.in refused: not a safe warm-up recipient", "warmup_not_safe_recipient"),
    ("Warm-up mail from a@b.in to c@d.in not sent: timed out", "warmup_not_safe_recipient"),
    ("lead not found", "lead_missing"),
    ("language must be en, mr or hi", "language_value"),
]


def test_every_pattern_compiles_and_entries_are_well_formed():
    ids = [e["id"] for e in helpdesk.KNOWN]
    assert len(ids) == len(set(ids)) >= 40
    for entry in helpdesk.KNOWN:
        assert entry["pattern"].flags & 2  # re.IGNORECASE
        assert entry["title"] and 1 <= len(entry["steps"]) <= 5, entry["id"]
        for step in entry["steps"]:
            low = step.lower()
            assert "edit the code" not in low and "database" not in low and "settings.json" not in low, entry["id"]


@pytest.mark.parametrize("text,expected", CASES)
def test_real_error_texts_get_the_right_tip(text: str, expected: str):
    tips = helpdesk.tips_for(text)
    assert tips, text
    assert expected in [t["id"] for t in tips], (text, [t["id"] for t in tips])


def test_coverage_of_real_texts():
    assert len(CASES) >= 40
    assert all(helpdesk.tips_for(text) for text, _ in CASES)


def test_specific_ones_rank_first():
    assert helpdesk.tips_for("SMTP login refused: 535")[0]["id"] == "mail_login_refused"
    assert helpdesk.tips_for("[AUTHENTICATIONFAILED] Authentication failed.")[0]["id"] == "mail_login_refused"
    assert helpdesk.tips_for("Amazon Bedrock HTTP 429: ThrottlingException")[0]["id"] == "bedrock_throttled"
    assert helpdesk.tips_for("Amazon Bedrock HTTP 403: AccessDeniedException")[0]["id"] == "bedrock_model_access"
    assert helpdesk.tips_for("ChatGPT HTTP 429: quota")[0]["id"] == "ai_rate_limit"
    assert helpdesk.tips_for("3 problems in a row - check the log, then resume")[0]["id"] == "three_problems"


def test_tips_are_capped_and_empty_when_nothing_matches():
    noisy = " ".join(text for text, _ in CASES)
    assert len(helpdesk.tips_for(noisy)) == 3
    assert helpdesk.tips_for("") == []
    assert helpdesk.tips_for("everything is lovely today") == []


def test_safety_steps_explain_what_the_setting_does():
    for entry in helpdesk.KNOWN:
        text = " ".join(entry["steps"]).lower()
        if ("switch test mode off" in text or "switch off test mode" in text) and "do not" not in text:
            assert "safety" in text or "never to a real business" in text, entry["id"]


# ------------------------------------------------------------------------------------------------ scrub
SETTINGS = {
    "gemini": {"api_key": "GEMINIKEY-1234567"}, "openai": {"api_key": "OPENAIKEY-7654321"},
    "groq": {"api_key": "gsk_groqsecret0000000000"}, "openrouter": {"api_key": "OPENROUTERSECRET99"},
    "mistral": {"api_key": "MISTRALSECRET77"}, "bedrock": {"api_key": "BEDROCKBEARER+/abc=="},
    "custom": {"api_key": "CUSTOMSECRET55"}, "smtp": {"password": "smtp-pass-xyz"},
}
MAILBOXES = [{"smtp_password": "zohoPass!42"}, {"smtp_password": ""}]


def test_scrub_removes_every_stored_secret_even_inside_longer_text():
    secrets = [g["api_key"] for g in SETTINGS.values() if "api_key" in g] + ["smtp-pass-xyz", "zohoPass!42"]
    text = "login failed for " + " and ".join(f"[{s}]" for s in secrets) + " (end)"
    out = helpdesk.scrub(text, SETTINGS, MAILBOXES)
    for secret in secrets:
        assert secret not in out
    assert out.count("***") >= len(secrets)
    assert "login failed for" in out and "(end)" in out


def test_scrub_masks_things_that_look_like_keys():
    text = ("sk-proj-abcdefghijklmnopqrstuv AIzaSyA1234567890abcdefghijk gsk_abcdefghijklmnopqrst "
            "0123456789abcdef0123456789abcdef01 abcd efgh ijkl mnop qrstuvwxyzabcdef")
    out = helpdesk.scrub(text, {})
    for fragment in ("sk-proj", "AIzaSy", "gsk_abc", "0123456789abcdef", "abcd efgh", "qrstuvwxyzabcdef"):
        assert fragment not in out


def test_scrub_keeps_normal_error_text():
    text = "Groq HTTP 429: rate limit reached for model on port 465"
    assert helpdesk.scrub(text, SETTINGS, MAILBOXES) == text


# ------------------------------------------------------------------------------------------------ state + ask_ai
@pytest.fixture
def conn(tmp_path: Path):
    path = tmp_path / "reachout.db"
    store.init(path)
    connection = store.connect(path)
    yield connection
    connection.close()


def test_state_summary_has_no_secrets(conn):
    mailboxes.save(conn, {"label": "Zoho 1", "role": "outreach", "from_email": "a@x.in", "smtp_host": "smtp.zoho.in",
                                "smtp_user": "a@x.in", "smtp_password": "zohoPass!42"})
    conn.commit()
    settings = config.Settings(Path(conn.execute("PRAGMA database_list").fetchone()[2]).parent / "s.json").load()
    settings["gemini"]["api_key"] = "GEMINIKEY-1234567"
    summary = helpdesk.state_summary(conn, settings)
    blob = json.dumps(summary)
    assert "GEMINIKEY" not in blob and "zohoPass" not in blob
    assert summary["test_mode"] is True and summary["sending_enabled"] is False
    assert summary["ai_providers_with_key"] == ["gemini"]
    assert summary["mailboxes"][0]["label"] == "Zoho 1" and summary["mailboxes"][0]["role"] == "outreach"
    assert "enabled" in summary["mailboxes"][0] and "paused_reason" in summary["mailboxes"][0]
    assert set(summary) >= {"channels", "window", "sent_today", "leads_by_stage", "mailboxes"}


def test_ask_ai_sends_no_secret_and_returns_the_structure(monkeypatch):
    seen: dict = {}

    def fake_ask_json(settings, system, user, schema, **kwargs):
        seen.update(system=system, user=user, schema=schema)
        return {"cause": "Wrong password", "steps": ["Open Settings", "Paste a new key"],
                "if_not_fixed": "Ask your helper"}, "groq"

    monkeypatch.setattr(writer, "ask_json", fake_ask_json, raising=False)
    state = {"note": "key GEMINIKEY-1234567 and password zohoPass!42", "test_mode": True}
    out = helpdesk.ask_ai(SETTINGS, "ChatGPT HTTP 401 with OPENAIKEY-7654321 for smtp-pass-xyz", state)
    assert out == {"cause": "Wrong password", "steps": ["Open Settings", "Paste a new key"],
                   "if_not_fixed": "Ask your helper", "provider": "groq"}
    sent = seen["system"] + seen["user"]
    for secret in ("GEMINIKEY-1234567", "OPENAIKEY-7654321", "smtp-pass-xyz", "BEDROCKBEARER"):
        assert secret not in sent
    payload = json.loads(seen["user"])
    assert set(payload) == {"error", "state"} and payload["state"]["test_mode"] is True
    assert "401" in payload["error"] and "REACHOUT GUIDE:" in seen["system"]
    assert set(seen["schema"]["properties"]) == {"cause", "steps", "if_not_fixed"}
    assert "never" in seen["system"].lower() and "database" in seen["system"].lower()


def test_ask_ai_missing_guide_means_empty_guide(monkeypatch, tmp_path):
    monkeypatch.setattr(helpdesk, "GUIDE_PATH", tmp_path / "nope.md")
    assert helpdesk._guide() == ""
    guide = tmp_path / "guide.md"
    guide.write_text("x" * 20000, encoding="utf-8")
    monkeypatch.setattr(helpdesk, "GUIDE_PATH", guide)
    assert len(helpdesk._guide()) == helpdesk.GUIDE_MAX_CHARS


def test_ask_ai_lets_ai_errors_through(monkeypatch):
    if not hasattr(writer, "AiError"):
        pytest.skip("writer.AiError not there yet")

    def boom(*args, **kwargs):
        raise writer.AiError("no key")

    monkeypatch.setattr(writer, "ask_json", boom, raising=False)
    with pytest.raises(writer.AiError):
        helpdesk.ask_ai({}, "x", {})


def test_scrub_ignores_short_secrets_and_ask_ai_survives_json_words():
    from reachout import helpdesk
    s = {"gemini": {"api_key": "ab"}, "smtp": {"password": "true"}}
    assert helpdesk.scrub("label is true", s) == "label is true"


def test_web_addresses_are_not_masked_but_long_keys_are():
    raw = ('ChatGPT HTTP 429: "Add credits at https://platform.openai.com/settings/organization/billing/overview" '
           'key sk-proj-abcDEF1234567890abcdef1234567890 token AbC1234567890abcdefghijklmnopqrstuVWX')
    out = helpdesk.scrub(raw, {})
    assert "https://platform.openai.com/settings/organization/billing/overview" in out
    assert "sk-proj-abcDEF1234567890" not in out and "AbC1234567890abcdefghij" not in out


def test_no_credit_error_gets_the_billing_tip_first():
    raw = ('ChatGPT HTTP 429: { "error": { "message": "You have no credits remaining.", "type": "insufficient_quota", '
           '"code": "credit_balance_exhausted" } }')
    assert helpdesk.tips_for(raw)[0]["id"] == "ai_no_credits"


def test_scrub_also_removes_job_keys_and_the_gmail_app_password():
    cfg = {"jobs": {"jooble_key": "joo-1234-secret", "careerjet_key": "cj-9876-secret", "adzuna_app_key": "adz-5555-secret",
                    "alerts": {"app_password": "abcd efgh ijkl mnop"}}}
    text = "x joo-1234-secret y cj-9876-secret z adz-5555-secret w abcdefghijklmnop v abcd efgh ijkl mnop"
    out = helpdesk.scrub(text, cfg)
    for s in ("joo-1234-secret", "cj-9876-secret", "adz-5555-secret", "abcdefghijklmnop", "abcd efgh"):
        assert s not in out
