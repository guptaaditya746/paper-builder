"""Model calls: one layer for every role and provider (config.py), with a cache and a call log.

    caller = Caller(settings, run_dir)
    out = caller(role, step, system, user, schema, check=None)   # -> the checked output dict, or None

- The model answers with one JSON object. Code parses it, validates it against `schema` (jsonschema), then runs
  `check(output) -> error text or None` for the caller's own rules. A rejected answer is asked again at most twice,
  with the error added to the request; then the call returns None and the log records `rejected`. Nothing is ever
  filled in with a default.
- Cache: every call is stored under cache_dir/<role>/<key>.json, key = sha256 of (provider, model, effort,
  max_tokens, system, user, schema). A repeated call is answered from the cache, so a stopped build resumes and
  same input + seed + cache = same output.
- Call log: run_dir/calls.jsonl, one line per call: time, role, step, provider, model, key, cached, outcome,
  attempts, tokens in/out, cost in $ (None = unknown: the role has no price), seconds, and the notes from config
  (e.g. "verifier is the same model as writer"). No prompt or answer text is logged; it is in the cache.
- A transport failure (no answer, timeout, 5xx, rate limit) is retried by the SDK; if it still fails the call
  raises LLMError, naming the role and the endpoint.
- Providers: anthropic (the official SDK), openai (any OpenAI-compatible endpoint, e.g. our Claude gateway), fake
  (a Python function, for tests).
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, TypeVar

import jsonschema

from paperbuilder import files
from paperbuilder.config import Role, Settings

T = TypeVar("T")
R = TypeVar("R")
MAX_REJECTS = 2


class LLMError(RuntimeError):
    """A model could not be reached, or refused; the message names the role and the endpoint."""


FakeModel = Callable[[str, str, str], str]       # (role, system, user) -> the reply text


def key_of(role: Role, system: str, user: str, schema: dict[str, Any]) -> str:
    blob = json.dumps([role.provider, role.model, role.effort, role.max_tokens, system, user, schema],
                      sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def parse_json(text: str) -> Any:
    """The one JSON object in a reply: the whole text, or the first {...} block (models sometimes wrap it)."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", t, re.S)
        if not m:
            raise
        return json.loads(m.group())


def validate(schema: dict[str, Any], obj: Any) -> str | None:
    errs = sorted(jsonschema.Draft202012Validator(schema).iter_errors(obj), key=lambda e: list(e.absolute_path))
    if not errs:
        return None
    return "; ".join(f"{'/'.join(map(str, e.absolute_path)) or '(top)'}: {e.message}" for e in errs[:5])


class Caller:
    def __init__(self, settings: Settings, run_dir: Path, fake: FakeModel | None = None, use_cache: bool = True):
        self.s, self.run_dir, self.fake, self.use_cache = settings, Path(run_dir), fake, use_cache
        self._lock = threading.Lock()
        self._clients: dict[str, Any] = {}

    # ---- providers
    def _client(self, role: Role) -> Any:
        with self._lock:
            if role.name not in self._clients:
                key = self.s.key(role)
                if role.provider == "anthropic":
                    import anthropic
                    kw = {"api_key": key, "timeout": float(role.timeout), "max_retries": 2}
                    if role.base_url:
                        kw["base_url"] = role.base_url
                    self._clients[role.name] = anthropic.Anthropic(**kw)
                elif role.provider == "openai":
                    import openai
                    self._clients[role.name] = openai.OpenAI(base_url=role.base_url, api_key=key or "none",
                                                             timeout=float(role.timeout), max_retries=2)
            return self._clients.get(role.name)

    def _send(self, role: Role, system: str, user: str) -> tuple[str, int | None, int | None]:
        """(reply text, input tokens, output tokens)."""
        if role.provider == "fake":
            if self.fake is None:
                raise LLMError(f"the {role.name} is a fake model but no fake function was given")
            return self.fake(role.name, system, user), None, None
        where = role.base_url or "the Anthropic API"
        if role.provider == "anthropic":
            kw: dict[str, Any] = {"model": role.model, "max_tokens": role.max_tokens, "system": system,
                                  "messages": [{"role": "user", "content": user}]}
            if role.effort:
                kw["output_config"] = {"effort": role.effort}
            try:
                r = self._client(role).messages.create(**kw)
            except Exception as e:      # the SDK is imported only here and in _client: importing it is slow
                import anthropic
                if isinstance(e, anthropic.AuthenticationError):
                    raise LLMError(f"the {role.name} ({role.model}) was refused by {where}: the API key is not "
                                   "accepted") from e
                if isinstance(e, anthropic.NotFoundError):
                    raise LLMError(f"the {role.name}: {where} does not know the model {role.model}") from e
                if isinstance(e, anthropic.APIError):
                    raise LLMError(f"the {role.name} ({role.model}) at {where} did not answer: {e}") from e
                raise
            if r.stop_reason == "refusal":
                raise LLMError(f"the {role.name} ({role.model}) refused the request")
            text = "".join(b.text for b in r.content if b.type == "text")
            return text, r.usage.input_tokens, r.usage.output_tokens
        import openai
        try:
            r = self._client(role).chat.completions.create(
                model=role.model, max_tokens=role.max_tokens,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
        except (openai.APIConnectionError, openai.APITimeoutError) as e:
            raise LLMError(f"the {role.name} ({role.model}) at {where} did not answer ({e}); is the gateway "
                           "running?") from e
        except openai.APIStatusError as e:
            raise LLMError(f"the {role.name} ({role.model}) at {where} answered with an error: {e}") from e
        u = getattr(r, "usage", None)
        return (r.choices[0].message.content or "", getattr(u, "prompt_tokens", None),
                getattr(u, "completion_tokens", None))

    # ---- one call
    def __call__(self, role_name: str, step: str, system: str, user: str, schema: dict[str, Any] | None,
                 check: Callable[[dict[str, Any]], str | None] | None = None) -> dict[str, Any] | None:
        """schema None: a plain-text answer, returned as {"text": ...} (the writer's paragraphs); check still runs."""
        role = self.s.role(role_name)
        key = key_of(role, system, user, schema)
        path = self.s.cache_dir / role.name / f"{key}.json"
        t0 = time.monotonic()
        if self.use_cache and path.is_file():
            hit = json.loads(path.read_text(encoding="utf-8"))
            self._log(role, step, key, True, hit["outcome"], hit["attempts"], 0, 0, 0.0, 0.0)
            return hit["output"]
        tin = tout = 0
        known = True
        prompt, output, outcome, attempts = user, None, "rejected", 0
        replies: list[dict[str, Any]] = []          # every raw reply, rejected ones too
        for attempts in range(1, MAX_REJECTS + 2):
            text, i, o = self._send(role, system, prompt)
            replies.append({"attempt": attempts, "text": text})
            known = known and i is not None and o is not None
            tin, tout = tin + (i or 0), tout + (o or 0)
            try:
                obj = {"text": text.strip()} if schema is None else parse_json(text)
                err = (validate(schema, obj) if schema is not None else None) or (check(obj) if check else None)
            except (json.JSONDecodeError, ValueError) as e:
                obj, err = None, f"the reply is not one JSON object ({e})"
            replies[-1]["rejected"] = err
            if err is None:
                output, outcome = obj, "ok"
                break
            prompt = (f"{user}\n\nYour previous answer was rejected: {err}\nAnswer again"
                      + (" with one JSON object that follows the output rules." if schema is not None else "."))
        cost = self._cost(role, tin, tout) if known else (0.0 if role.provider == "fake" else None)
        files.write_json(path, {"role": role.name, "model": role.model, "provider": role.provider, "step": step,
                                "system": system, "user": user, "schema": schema, "outcome": outcome,
                                "attempts": attempts, "output": output, "replies": replies,
                                "tokens": [tin, tout], "cost": cost})
        self._log(role, step, key, False, outcome, attempts, tin, tout, cost, time.monotonic() - t0)
        return output

    @staticmethod
    def _cost(role: Role, tin: int, tout: int) -> float | None:
        if role.price is None:
            return None
        return round((tin * role.price["input"] + tout * role.price["output"]) / 1e6, 6)

    def _log(self, role: Role, step: str, key: str, cached: bool, outcome: str, attempts: int, tin: int, tout: int,
             cost: float | None, secs: float) -> None:
        rec = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "role": role.name, "step": step,
               "provider": role.provider, "model": role.model, "key": key, "cached": cached, "outcome": outcome,
               "attempts": attempts, "tokens_in": tin, "tokens_out": tout, "cost_usd": cost,
               "seconds": round(secs, 3), "notes": list(self.s.notes)}
        self.run_dir.mkdir(parents=True, exist_ok=True)
        with self._lock, (self.run_dir / "calls.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def pmap(fn: Callable[[T], R], items: Iterable[T], workers: int = 4) -> list[R]:
    """fn over items, `workers` at a time, results in input order."""
    items = list(items)
    if workers <= 1 or len(items) <= 1:
        return [fn(x) for x in items]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(fn, items))


def calls(run_dir: Path) -> list[dict[str, Any]]:
    p = Path(run_dir) / "calls.jsonl"
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.is_file() else []
