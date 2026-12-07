"""AI provider order, resting, ChatGPT parsing and the Gemini -> ChatGPT switch (no network)."""

import io
import json
import urllib.error

import pytest

from reachout import store, writer
from tests.test_core import SENDER, _lead, conn, db_path  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    monkeypatch.setattr(writer, "_rest_until", {})
    monkeypatch.setattr(writer, "_rest_keys", {})
    monkeypatch.setattr(writer, "_turn", [0])
    monkeypatch.setattr(writer.time, "sleep", lambda s: None)


def cfg(gkey="g", okey="o", use="alternate", gmodel="g1", omodel="o1") -> dict:
    return {"sender": SENDER, "gemini": {"api_key": gkey, "model": gmodel},
            "openai": {"api_key": okey, "model": omodel}, "ai": {"use": use},
            "channels": {"whatsapp": True, "email": True, "prefer": "whatsapp"}}


def test_alternate_rotates_per_draft():
    first = writer.ai_order(cfg())
    second = writer.ai_order(cfg())
    assert first == [("gemini", "g1"), ("chatgpt", "o1")]
    assert second == [("chatgpt", "o1"), ("gemini", "g1")]
    assert writer.ai_order(cfg()) == first


def test_provider_first_modes_and_unknown_value():
    assert writer.ai_order(cfg(use="gemini_first"))[0][0] == "gemini"
    assert writer.ai_order(cfg(use="chatgpt_first")) == [("chatgpt", "o1"), ("gemini", "g1")]
    assert len(writer.ai_order(cfg(use="nonsense"))) == 2


def test_one_key_and_no_key():
    assert writer.ai_order(cfg(okey="")) == [("gemini", "g1")]
    assert writer.ai_order(cfg(gkey="")) == [("chatgpt", "o1")]
    assert writer.ai_order(cfg(gkey="", okey="")) == []
    assert writer.ai_order({"gemini": {"api_key": "k", "model": "m"}}) == [("gemini", "m")]


def test_comma_model_lists():
    order = writer.ai_order(cfg(use="gemini_first", gmodel="a, b", omodel="x,y"))
    assert order == [("gemini", "a"), ("gemini", "b"), ("chatgpt", "x"), ("chatgpt", "y")]
    assert writer.ai_order(cfg(use="gemini_first", gmodel="", okey="")) == [("gemini", "gemini-3.5-flash-lite")]


def test_resting_pair_is_skipped_for_15_minutes(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(writer.time, "time", lambda: now[0])
    writer.rest_pair(("gemini", "g1"))
    assert writer.ai_order(cfg(use="gemini_first")) == [("chatgpt", "o1")]
    now[0] += 14 * 60
    assert writer.ai_order(cfg(use="gemini_first")) == [("chatgpt", "o1")]
    now[0] += 2 * 60
    assert writer.ai_order(cfg(use="gemini_first"))[0] == ("gemini", "g1")
    writer.rest_pair(("gemini", "g1"))
    writer.rest_pair(("chatgpt", "o1"))
    assert writer.ai_order(cfg()) == []


GOOD = {"finding_code": "no_https_redirect", "short_name": "Sunrise",
        "core_en": "Parents see 'Not secure' when your site opens. Shall I send a free note?"}


def test_draft_switches_to_chatgpt_when_gemini_fails(conn, monkeypatch):
    lead_id = _lead(conn)

    def boom(*a, **k):
        raise writer.GeminiError("Gemini HTTP 429: busy", 429, "gemini")

    monkeypatch.setattr(writer, "call_gemini", boom)
    monkeypatch.setattr(writer, "call_openai", lambda *a, **k: GOOD)
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, cfg(use="gemini_first")))
    assert msg["source"] == "chatgpt" and msg["model"] == "o1" and "429" in msg["guard_notes"]
    assert writer.ai_order(cfg(use="gemini_first")) == [("chatgpt", "o1")]  # Gemini now rests


def test_draft_uses_template_when_everything_fails(conn, monkeypatch):
    lead_id = _lead(conn)

    def boom(*a, **k):
        raise writer.AiError("down")

    monkeypatch.setattr(writer, "call_gemini", boom)
    monkeypatch.setattr(writer, "call_openai", boom)
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, cfg()))
    assert msg["source"] == "template"
    msg2 = store.get_message(conn, writer.draft_first(conn, _lead(conn, phone_e164="+919850000009"),
                                                      cfg(gkey="", okey="")))
    assert "no AI key" in msg2["guard_notes"]


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _reply(content) -> FakeResponse:
    return FakeResponse(json.dumps({"choices": [{"message": {"content": content}}]}).encode())


def test_openai_parses_good_json(monkeypatch):
    seen = {}

    def fake(request, timeout=0):
        seen["auth"] = request.get_header("Authorization")
        seen["body"] = json.loads(request.data)
        return _reply('{"core_en": "hi"}')

    monkeypatch.setattr(writer.urllib.request, "urlopen", fake)
    out = writer.call_openai("KEY", "gpt-x", "sys", "usr", {"properties": {"core_en": {}}, "required": ["core_en"]})
    assert out == {"core_en": "hi"} and seen["auth"] == "Bearer KEY"
    assert seen["body"]["response_format"] == {"type": "json_object"} and "core_en" in seen["body"]["messages"][1]["content"]


@pytest.mark.parametrize("content", ["not json", "", "[1, 2]"])
def test_openai_bad_replies_raise(monkeypatch, content):
    monkeypatch.setattr(writer.urllib.request, "urlopen", lambda *a, **k: _reply(content))
    with pytest.raises(writer.OpenAiError):
        writer.call_openai("K", "m", "s", "u")


def test_openai_retries_429_then_succeeds_and_reports_status(monkeypatch):
    calls = []

    def fake(request, timeout=0):
        calls.append(1)
        if len(calls) < 3:
            raise urllib.error.HTTPError("u", 429, "busy", {}, io.BytesIO(b"slow down"))
        return _reply('{"a": 1}')

    monkeypatch.setattr(writer.urllib.request, "urlopen", fake)
    assert writer.call_openai("K", "m", "s", "u") == {"a": 1} and len(calls) == 3

    def always(request, timeout=0):
        raise urllib.error.HTTPError("u", 401, "no", {}, io.BytesIO(b"bad key"))

    monkeypatch.setattr(writer.urllib.request, "urlopen", always)
    with pytest.raises(writer.OpenAiError) as info:
        writer.call_openai("K", "m", "s", "u")
    assert info.value.status == 401 and isinstance(info.value, writer.AiError)


# ------------------------------------------------------------------------------------------------ review fixes
def test_null_fields_never_become_the_text_none(conn, monkeypatch):
    lead_id = _lead(conn)
    monkeypatch.setattr(writer, "call_openai", lambda *a, **k: {"short_name": None, "finding_code": None,
                                                                "core_en": None, "subject": None})
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, cfg(gkey="", use="chatgpt_first")))
    assert msg["source"] == "template" and "None" not in msg["body"] and "None" not in (msg["subject"] or "")
    assert "core_en is empty" in msg["guard_notes"]


def test_a_corrected_key_ends_the_rest():
    writer.rest_pair(("chatgpt", "o1"), "old-key")
    assert writer.ai_order(cfg(gkey="", okey="old-key")) == []
    assert writer.ai_order(cfg(gkey="", okey="new-key")) == [("chatgpt", "o1")]


def test_refused_key_rests_every_model_and_missing_model_rests(conn, monkeypatch):
    def refuse(*a, **k):
        raise writer.OpenAiError("ChatGPT HTTP 401", 401, "chatgpt")

    monkeypatch.setattr(writer, "call_openai", refuse)
    writer.draft_first(conn, _lead(conn), cfg(gkey="", omodel="o1,o2"))
    assert writer.ai_order(cfg(gkey="", omodel="o1,o2")) == []
    writer._rest_until.clear()

    def missing(*a, **k):
        raise writer.OpenAiError("model not found", 404, "chatgpt")

    monkeypatch.setattr(writer, "call_openai", missing)
    writer.draft_first(conn, _lead(conn, phone_e164="+919850000008"), cfg(gkey=""))
    assert writer.ai_order(cfg(gkey="")) == []



# ------------------------------------------------------------------------------------------ more providers
ALL = {"gemini": {"api_key": "gk", "model": "g1"}, "openai": {"api_key": "ok", "model": "o1"},
       "groq": {"api_key": "qk", "model": "q1"}, "openrouter": {"api_key": "rk", "model": "r1"},
       "mistral": {"api_key": "mk", "model": "m1"}, "bedrock": {"api_key": "bk", "region": "us-east-1", "model": "b:0"},
       "custom": {"api_key": "ck", "name": "Acme", "base_url": "https://ai.example.com/v1", "model": "c1"},
       "ai": {"use": "alternate"}, "sender": SENDER,
       "channels": {"whatsapp": True, "email": True, "prefer": "whatsapp"}}


def _capture(monkeypatch, content='{"a": 1}', fail=()):
    seen = []

    def fake(request, timeout=0):
        body = json.loads(request.data)
        seen.append({"url": request.full_url, "headers": {k.lower(): v for k, v in request.header_items()},
                     "body": body})
        if len(seen) <= len(fail):
            raise urllib.error.HTTPError(request.full_url, fail[len(seen) - 1][0], "x", {},
                                         io.BytesIO(fail[len(seen) - 1][1].encode()))
        return _reply(content)

    monkeypatch.setattr(writer.urllib.request, "urlopen", fake)
    return seen


@pytest.mark.parametrize("provider,url,param", [
    ("groq", "https://api.groq.com/openai/v1/chat/completions", "max_tokens"),
    ("openrouter", "https://openrouter.ai/api/v1/chat/completions", "max_tokens"),
    ("mistral", "https://api.mistral.ai/v1/chat/completions", "max_tokens"),
    ("custom", "https://ai.example.com/v1/chat/completions", "max_tokens"),
    ("chatgpt", "https://api.openai.com/v1/chat/completions", "max_completion_tokens"),
])
def test_chat_providers_request_shape(monkeypatch, provider, url, param):
    seen = _capture(monkeypatch)
    assert writer.call_ai(ALL, provider, "mod", "sys", "usr", None) == {"a": 1}
    req = seen[0]
    key = {"groq": "qk", "openrouter": "rk", "mistral": "mk", "custom": "ck", "chatgpt": "ok"}[provider]
    assert req["url"] == url and req["headers"]["authorization"] == f"Bearer {key}"
    assert param in req["body"] and req["body"]["model"] == "mod"
    assert ({"max_tokens", "max_completion_tokens"} - {param}).isdisjoint(req["body"])
    assert ("http-referer" in req["headers"]) == (provider == "openrouter")
    if provider == "openrouter":
        assert req["headers"]["x-title"] == "Reachout" and req["headers"]["http-referer"] == "http://127.0.0.1"


def test_400_about_response_format_retries_without_it(monkeypatch):
    seen = _capture(monkeypatch, fail=[(400, "response_format is not supported")])
    assert writer.call_ai(ALL, "openrouter", "m", "s", "u", None) == {"a": 1}
    assert "response_format" in seen[0]["body"] and "response_format" not in seen[1]["body"] and len(seen) == 2


def test_404_message_names_service(monkeypatch):
    _capture(monkeypatch, fail=[(404, "nope")])
    with pytest.raises(writer.AiError) as info:
        writer.call_ai(ALL, "groq", "gone", "s", "u", None)
    assert "model 'gone' not found at Groq" in str(info.value) and info.value.status == 404


def test_bedrock_request_and_parsing(monkeypatch):
    seen = []

    def fake(request, timeout=0):
        seen.append(request)
        text = '```json\nnoise {"core_en": "hi"} \n```'
        return FakeResponse(json.dumps({"output": {"message": {"content": [{"text": text}]}},
                                        "stopReason": "end_turn"}).encode())

    monkeypatch.setattr(writer.urllib.request, "urlopen", fake)
    out = writer.call_ai(ALL, "bedrock", "amazon.nova-micro-v1:0", "SYS", "USR", {"properties": {"core_en": {}}})
    request = seen[0]
    assert out == {"core_en": "hi"}
    assert request.full_url == ("https://bedrock-runtime.us-east-1.amazonaws.com/model/"
                                "amazon.nova-micro-v1%3A0/converse")
    assert request.get_header("Authorization") == "Bearer bk"
    body = json.loads(request.data)
    assert body["system"] == [{"text": "SYS"}] and body["messages"][0]["role"] == "user"
    assert "core_en" in body["messages"][0]["content"][0]["text"] and body["inferenceConfig"]["maxTokens"] > 0


def test_lenient_reader_errors():
    assert writer.read_json_answer('```json\n{"a": 2}\n```', "X") == {"a": 2}
    for bad in ("", "no braces", "{broken", "[1]"):
        with pytest.raises(writer.AiError):
            writer.read_json_answer(bad, "X")


def test_rotation_over_seven_providers_and_first():
    order = writer.ai_order(ALL)
    assert [p for p, _ in order] == ["gemini", "chatgpt", "groq", "openrouter", "mistral", "bedrock", "custom"]
    assert [p for p, _ in writer.ai_order(ALL)][0] == "chatgpt"  # advanced once
    assert writer.configured(ALL) == [p for p, _ in order]
    first = writer.ai_order({**ALL, "ai": {"use": "mistral_first"}})
    assert [p for p, _ in first] == ["mistral", "gemini", "chatgpt", "groq", "openrouter", "bedrock", "custom"]


def test_custom_needs_https_address_key_and_model():
    assert "custom" in writer.configured(ALL)
    for patch in ({"base_url": "http://evil.example.com/v1"}, {"base_url": ""}, {"model": ""}, {"api_key": ""}):
        assert "custom" not in writer.configured({**ALL, "custom": {**ALL["custom"], **patch}})
    assert "custom" in writer.configured({**ALL, "custom": {**ALL["custom"], "base_url": "http://localhost:1234/v1"}})
    assert "https://" in writer.custom_problem({**ALL, "custom": {**ALL["custom"], "base_url": "http://x.com"}})
    assert writer.provider_label(ALL, "custom") == "Acme"


def test_new_provider_rests_after_429_and_ask_json_falls_through(monkeypatch):
    settings = {**ALL, "ai": {"use": "groq_first"}}

    def fake_chat(base, key, model, system, user, schema=None, **kw):
        if kw["provider"] == "groq":
            raise writer.AiError("Groq HTTP 429: busy", 429, "groq")
        return {"ok": True}

    monkeypatch.setattr(writer, "call_chat", fake_chat)
    monkeypatch.setattr(writer, "call_gemini", lambda *a, **k: {"ok": True})
    data, provider = writer.ask_json(settings, "s", "u", None)
    assert data == {"ok": True} and provider != "groq"
    assert ("groq", "q1") not in writer.ai_order(settings)  # groq rests


def test_ask_json_raises_without_provider_and_test_provider(monkeypatch):
    with pytest.raises(writer.AiError):
        writer.ask_json({"sender": SENDER}, "s", "u", None)
    monkeypatch.setattr(writer, "call_chat", lambda *a, **k: {"ok": True})
    ok = writer.test_provider(ALL, "mistral")
    assert ok["ok"] is True and ok["provider"] == "mistral" and ok["model"] == "m1" and "Mistral" in ok["label"]

    def bad(*a, **k):
        raise writer.AiError("Mistral HTTP 401: bad key", 401, "mistral")

    monkeypatch.setattr(writer, "call_chat", bad)
    err = writer.test_provider(ALL, "mistral")
    assert err["ok"] is False and "401" in err["message"]
    assert writer.test_provider({"sender": SENDER}, "groq")["ok"] is False


def test_draft_attributes_source_to_new_provider(conn, monkeypatch):
    monkeypatch.setattr(writer, "call_chat", lambda *a, **k: GOOD)
    settings = {**ALL, "gemini": {"api_key": ""}, "openai": {"api_key": ""}, "bedrock": {"api_key": ""},
                "ai": {"use": "groq_first"}}
    msg = store.get_message(conn, writer.draft_first(conn, _lead(conn), settings))
    assert msg["source"] == "groq" and msg["model"] == "q1"


@pytest.mark.parametrize("url,ok", [
    ("https://ai.example.com/v1", True), ("http://localhost:11434/v1", True), ("http://127.0.0.1:8000", True),
    ("http://localhost.evil.com/v1", False), ("http://127.0.0.1.evil.com", False),
    ("http://localhost@evil.com", False), ("http://example.com", False), ("https://u:p@example.com", False)])
def test_custom_base_url_is_parsed_not_prefix_matched(url, ok):
    assert writer._custom_base_ok(url) is ok


def test_402_rests_whole_provider():
    s = {"groq": {"api_key": "gk123456", "model": "a,b"}}
    pairs = [("groq", "a"), ("groq", "b")]
    writer.note_failure(s, pairs, 0, writer.AiError("x", 402, "groq"))
    assert writer.ai_order(s) == []
