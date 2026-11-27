"""config.yaml: which model plays each role, where calls are cached, and local paths.

    env_file: .env                 # API keys live here or in the environment, never in config.yaml
    realism_dir: ../paper-builder-data/realism-cs   # optional: raw real-paper texts (not in git)
    cache_dir: runs/cache          # every model call is cached by a hash of its input, so a stopped build resumes
    allow_same_model: false        # true allows the verifier to be the writer's model; outputs then say so
    roles:
      writer:   {provider: fake}
      verifier: {provider: openai, base_url: "http://127.0.0.1:4199/v1", model: claude-haiku-5-5}
      reader:   {provider: anthropic, model: claude-haiku-5-5, api_key_env: ANTHROPIC_API_KEY}

Providers:
- openai: any OpenAI-compatible endpoint (our Claude gateway, LiteLLM, vLLM). base_url is required; the key is read
  from api_key_env if given (many local gateways need none).
- anthropic: the Anthropic API with a key (api_key_env, default ANTHROPIC_API_KEY). Lets anyone run Haiku without
  our gateway.
- fake: no model; tests and the fake writer.
Optional per role: price {input, output} in $ per 1M tokens (else the call log says cost unknown), effort
(anthropic: low | medium | high), max_tokens (default 4096), timeout in seconds (default 300), max_parallel (default 4).

Rule: the verifier must not be the writer's model (the check would agree with its own mistakes). allow_same_model:
true overrides it, and then every affected output and report.html says SAME_MODEL_NOTE.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

CONFIG = Path("config.yaml")   # looked up in the folder the command runs from
ROLES = ("writer", "verifier", "reader")
PROVIDERS = ("openai", "anthropic", "fake")
ROLE_KEYS = ("provider", "model", "base_url", "api_key_env", "price", "effort", "max_tokens", "timeout",
             "max_parallel")
SAME_MODEL_NOTE = "verifier is the same model as writer"


class ConfigError(ValueError):
    """A config.yaml problem, in plain words with a fix."""


@dataclass(frozen=True)
class Role:
    name: str
    provider: str
    model: str
    base_url: str | None = None
    api_key_env: str | None = None
    price: dict[str, float] | None = None
    effort: str | None = None
    max_tokens: int = 4096
    timeout: int = 300
    max_parallel: int = 4

    @property
    def identity(self) -> str:
        """What 'the same model' means: the model id, ignoring the route (gateway or API)."""
        return self.model.strip().lower().removeprefix("claude:").removeprefix("anthropic/")


@dataclass
class Settings:
    roles: dict[str, Role]
    cache_dir: Path
    env_path: Path
    allow_same_model: bool = False
    notes: list[str] = field(default_factory=list)
    realism_dir: Path | None = None     # raw real-paper texts for the realism check (outside git)

    def role(self, name: str) -> Role:
        if name not in self.roles:
            raise ConfigError(f'config.yaml has no role "{name}"; add it under roles: (roles: {", ".join(ROLES)})')
        return self.roles[name]

    def key(self, role: Role) -> str | None:
        """The API key for a role: from the environment, else from env_file. Never logged."""
        if role.provider == "fake":
            return None
        var = role.api_key_env or ("ANTHROPIC_API_KEY" if role.provider == "anthropic" else None)
        if var is None:
            return None
        if os.environ.get(var):
            return os.environ[var]
        if self.env_path.is_file():
            for line in self.env_path.read_text(encoding="utf-8").splitlines():
                if line.strip().startswith(f"{var}="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
        raise ConfigError(f"the {role.name} needs the key {var}, which is neither in the environment nor in "
                          f"{self.env_path}; export {var}=... or add it to that file")


def load(path: str | Path = CONFIG) -> dict[str, Any]:
    p = Path(path)
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.is_file() else {}


def env_file(path: str | Path = CONFIG) -> Path:
    """The .env file holding API keys such as OPENALEX_API_KEY: config.yaml's env_file, else .env beside it."""
    return Path(path).resolve().parent / load(path).get("env_file", ".env")


def _role(name: str, raw: Any) -> Role:
    where = f"config.yaml › roles › {name}"
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: should be a set of keys, e.g. {{provider: anthropic, model: claude-haiku-5-5}}")
    bad = [k for k in raw if k not in ROLE_KEYS]
    if bad:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(bad)}; keys: {', '.join(ROLE_KEYS)}")
    provider = raw.get("provider")
    if provider not in PROVIDERS:
        raise ConfigError(f"{where}: provider should be one of {', '.join(PROVIDERS)}, got {provider!r}")
    model = str(raw.get("model") or ("fake" if provider == "fake" else ""))
    if not model:
        raise ConfigError(f"{where}: model is missing, e.g. model: claude-haiku-5-5")
    if provider == "openai" and not raw.get("base_url"):
        raise ConfigError(f"{where}: an openai provider needs base_url, e.g. http://127.0.0.1:4199/v1")
    price = raw.get("price")
    if price is not None and (not isinstance(price, dict) or set(price) != {"input", "output"}):
        raise ConfigError(f"{where}: price should be {{input: $ per 1M tokens, output: $ per 1M tokens}}")
    if raw.get("effort") is not None and raw["effort"] not in ("low", "medium", "high"):
        raise ConfigError(f"{where}: effort should be low, medium or high")
    return Role(name, provider, model, raw.get("base_url"), raw.get("api_key_env"), price, raw.get("effort"),
                int(raw.get("max_tokens", 4096)), int(raw.get("timeout", 300)), int(raw.get("max_parallel", 4)))


def settings(raw: dict[str, Any], base: Path = Path(".")) -> Settings:
    """Settings from a parsed config.yaml. Raises ConfigError (plain words, with a fix)."""
    unknown = [k for k in raw if k not in ("env_file", "cache_dir", "allow_same_model", "roles",
                                       "realism_dir")]
    if unknown:
        raise ConfigError(f"config.yaml: unknown key(s) {', '.join(unknown)}; keys: env_file, cache_dir, "
                          "allow_same_model, roles, realism_dir")
    roles_raw = raw.get("roles") or {}
    if not isinstance(roles_raw, dict):
        raise ConfigError("config.yaml › roles: should list writer, verifier and reader")
    for name in roles_raw:
        if name not in ROLES:
            raise ConfigError(f'config.yaml › roles: "{name}" is not a role; roles: {", ".join(ROLES)}')
    roles = {n: _role(n, r) for n, r in roles_raw.items()}
    allow = raw.get("allow_same_model", False)
    if not isinstance(allow, bool):
        raise ConfigError("config.yaml › allow_same_model: should be true or false")
    s = Settings(roles, base / raw.get("cache_dir", "runs/cache"), base / raw.get("env_file", ".env"), allow)
    if raw.get("realism_dir"):
        s.realism_dir = base / str(raw["realism_dir"])
    w, v = roles.get("writer"), roles.get("verifier")
    if w and v and w.provider != "fake" and w.identity == v.identity:
        if not allow:
            raise ConfigError(f"the writer and the verifier are the same model ({w.model}); a verifier that is the "
                              "writer agrees with its own mistakes. Pick another verifier model, or set "
                              "allow_same_model: true (every output will then say so)")
        s.notes.append(SAME_MODEL_NOTE)
    return s


def read(path: str | Path = CONFIG) -> Settings:
    p = Path(path)
    if not p.is_file():
        raise ConfigError(f"{p} not found; copy config.example.yaml to {p.name} and edit it")
    return settings(load(p), p.resolve().parent)
