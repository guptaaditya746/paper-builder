"""config.yaml roles and the model layer: same-model rule, keys, cache, call log, rejected answers, providers."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from paperbuilder import config, llm

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = {"type": "object", "required": ["verdict"], "additionalProperties": False,
          "properties": {"verdict": {"enum": ["yes", "no"]}}}


def settings(tmp_path, **roles):
    raw = {"cache_dir": str(tmp_path / "cache"), "roles": roles or {
        "writer": {"provider": "fake"}, "verifier": {"provider": "fake", "model": "judge"}}}
    return config.settings(raw, tmp_path)


def test_example_config_parses():
    s = config.read(ROOT / "config.example.yaml")
    assert s.role("verifier").provider == "openai" and s.role("reader").provider == "anthropic"
    assert s.notes == []


def test_writer_and_verifier_must_differ_unless_allowed(tmp_path):
    same = {"writer": {"provider": "openai", "base_url": "http://x/v1", "model": "claude-haiku-5-5"},
            "verifier": {"provider": "anthropic", "model": "Claude-Haiku-5-5"}}
    with pytest.raises(config.ConfigError, match="the writer and the verifier are the same model"):
        config.settings({"roles": same}, tmp_path)
    s = config.settings({"roles": same, "allow_same_model": True}, tmp_path)
    assert s.notes == [config.SAME_MODEL_NOTE] == ["verifier is the same model as writer"]


def test_same_model_note_is_in_every_call_log_line(tmp_path):
    raw = {"cache_dir": str(tmp_path / "c"), "allow_same_model": True,
           "roles": {"writer": {"provider": "fake", "model": "m"}, "verifier": {"provider": "fake", "model": "m"}}}
    s = config.settings(raw, tmp_path)
    # a fake writer is never 'the same model'; make the writer real-looking to trigger the rule
    s = config.settings(raw | {"roles": {"writer": {"provider": "openai", "base_url": "http://x/v1", "model": "m"},
                                         "verifier": {"provider": "fake", "model": "m"}}}, tmp_path)
    c = llm.Caller(s, tmp_path / "run", fake=lambda r, sy, u: '{"verdict": "yes"}')
    c("verifier", "verify:P1", "sys", "user", SCHEMA)
    assert llm.calls(tmp_path / "run")[0]["notes"] == ["verifier is the same model as writer"]


@pytest.mark.parametrize("roles,words", [
    ({"verifier": {"provider": "gpt"}}, "provider should be one of"),
    ({"verifier": {"provider": "openai", "model": "m"}}, "needs base_url"),
    ({"verifier": {"provider": "anthropic"}}, "model is missing"),
    ({"verifier": {"provider": "anthropic", "model": "m", "temperature": 0}}, "unknown key(s) temperature"),
    ({"judge": {"provider": "fake"}}, '"judge" is not a role'),
])
def test_config_errors_are_plain(tmp_path, roles, words):
    with pytest.raises(config.ConfigError, match=words.replace("(", r"\(").replace(")", r"\)")):
        config.settings({"roles": roles}, tmp_path)


def test_key_from_env_file_and_missing_key(tmp_path, monkeypatch):
    monkeypatch.delenv("MY_KEY", raising=False)
    s = config.settings({"roles": {"reader": {"provider": "anthropic", "model": "m", "api_key_env": "MY_KEY"}}},
                        tmp_path)
    with pytest.raises(config.ConfigError, match="needs the key MY_KEY"):
        s.key(s.role("reader"))
    (tmp_path / ".env").write_text("MY_KEY=abc\n")
    assert s.key(s.role("reader")) == "abc"


def test_cache_and_log(tmp_path):
    seen = []
    c = llm.Caller(settings(tmp_path), tmp_path / "run",
                   fake=lambda r, sy, u: seen.append(u) or '```json\n{"verdict": "no"}\n```')
    assert c("verifier", "s1", "sys", "u", SCHEMA) == {"verdict": "no"}
    assert c("verifier", "s1", "sys", "u", SCHEMA) == {"verdict": "no"}          # from the cache
    assert len(seen) == 1
    log = llm.calls(tmp_path / "run")
    assert [x["cached"] for x in log] == [False, True] and log[0]["outcome"] == "ok" and log[0]["cost_usd"] == 0.0
    assert "u" not in json.dumps(log[0]["step"])


def test_rejected_answer_is_asked_again_then_given_up(tmp_path):
    replies = iter(['{"verdict": "maybe"}', '{"verdict": "yes"}'])
    prompts = []
    c = llm.Caller(settings(tmp_path), tmp_path / "run", fake=lambda r, sy, u: prompts.append(u) or next(replies))
    assert c("verifier", "s", "sys", "q", SCHEMA) == {"verdict": "yes"}
    assert "rejected" in prompts[1] and "'maybe' is not one of" in prompts[1]
    c2 = llm.Caller(settings(tmp_path), tmp_path / "run2", fake=lambda r, sy, u: "no json here")
    assert c2("verifier", "s", "sys", "other", SCHEMA) is None
    rec = llm.calls(tmp_path / "run2")[0]
    assert rec["outcome"] == "rejected" and rec["attempts"] == 3


def test_check_function_adds_rules(tmp_path):
    c = llm.Caller(settings(tmp_path), tmp_path / "run", fake=lambda r, sy, u: '{"verdict": "no"}')
    out = c("verifier", "s", "sys", "q", SCHEMA, check=lambda o: "must be yes" if o["verdict"] != "yes" else None)
    assert out is None


def test_anthropic_provider_reads_text_usage_and_refusal(tmp_path, monkeypatch):
    s = config.settings({"cache_dir": str(tmp_path / "c"), "roles": {
        "reader": {"provider": "anthropic", "model": "claude-haiku-5-5", "price": {"input": 0.1, "output": 0.5},
                   "effort": "low"}}}, tmp_path)
    sent = {}

    def create(**kw):
        sent.update(kw)
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text='{"verdict":"yes"}')],
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=200))
    c = llm.Caller(s, tmp_path / "run")
    monkeypatch.setattr(c, "_client", lambda role: SimpleNamespace(messages=SimpleNamespace(create=create)))
    assert c("reader", "read:P1", "sys", "u", SCHEMA) == {"verdict": "yes"}
    assert sent["output_config"] == {"effort": "low"} and "temperature" not in sent
    assert llm.calls(tmp_path / "run")[0]["cost_usd"] == pytest.approx((1000 * 0.1 + 200 * 0.5) / 1e6)

    def refuse(**kw):
        return SimpleNamespace(stop_reason="refusal", content=[], usage=SimpleNamespace(input_tokens=1, output_tokens=0))
    monkeypatch.setattr(c, "_client", lambda role: SimpleNamespace(messages=SimpleNamespace(create=refuse)))
    with pytest.raises(llm.LLMError, match="refused"):
        c("reader", "read:P1", "sys", "another", SCHEMA)


def test_unreachable_gateway_names_role_and_endpoint(tmp_path):
    s = config.settings({"cache_dir": str(tmp_path / "c"), "roles": {
        "verifier": {"provider": "openai", "base_url": "http://127.0.0.1:9/v1", "model": "claude-haiku-5-5",
                     "timeout": 2}}}, tmp_path)
    with pytest.raises(llm.LLMError, match=r"the verifier \(claude-haiku-5-5\) at http://127.0.0.1:9/v1 did not answer"):
        llm.Caller(s, tmp_path / "run")("verifier", "s", "sys", "u", SCHEMA)


def test_pmap_keeps_order():
    assert llm.pmap(lambda x: x * 2, range(10), workers=4) == list(range(0, 20, 2))
