"""Load and validate config.yaml plus .env."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml
from dotenv import load_dotenv

from .models import Brand
from .secrets import get_secret, warn_if_insecure


# Environment variable holding each provider type's key.
DEFAULT_KEY_ENV = {
    "openrouter": "OPENROUTER_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "perplexity": "PERPLEXITY_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "claude_code": None,   # signed in with a subscription, no key
    "codex": None,
    "mock": None,
}


class ConfigError(Exception):
    pass


@dataclass
class Prompt:
    id: str
    text: str
    category: str = "discovery"   # discovery | comparison | branded | ...
    topic: str = "General"        # free-text grouping used in segments and reports
    tags: list[str] = field(default_factory=list)
    persona: str = ""             # who is asking, e.g. "first-time founder"
    intent: str = ""              # informational | commercial | navigational | transactional | ...
    market: str = ""              # market label for this prompt, e.g. "DE"
    breadth: str = ""             # wide (whole category) | segment (one filter) | niche (specific situation)
    language: str = ""            # ISO 639-1 language of the prompt, e.g. "fr"; default run.language

    @property
    def country(self) -> str:
        """The market as an ISO country code when it is one ("DE"); used to localise web search."""
        return self.market if len(self.market) == 2 and self.market.isalpha() else ""


@dataclass
class ProviderConfig:
    id: str
    type: str
    model: Optional[str] = None
    label: Optional[str] = None
    enabled: bool = True
    web_search: bool = True
    api_key_env: Optional[str] = None
    base_url: Optional[str] = None
    options: dict[str, Any] = field(default_factory=dict)  # anything else, passed to the adapter
    # Set only from Python code (library use). YAML `api_key:` is rejected on purpose.
    api_key_value: Optional[str] = field(default=None, repr=False)

    @property
    def api_key(self) -> Optional[str]:
        return self.api_key_value or get_secret(self.key_env_name)

    @property
    def secret_names(self) -> list[str]:
        """Every secret this engine needs."""
        return [self.key_env_name] if self.key_env_name else []

    @property
    def key_env_name(self) -> Optional[str]:
        return self.api_key_env or DEFAULT_KEY_ENV.get(self.type)


@dataclass
class RunConfig:
    repeats: int = 1
    concurrency: int = 6
    per_provider_concurrency: int = 2
    timeout_seconds: int = 120
    retries: int = 2
    system_prompt: Optional[str] = None
    country: Optional[str] = None     # ISO 3166-1 alpha-2, e.g. DE
    language: str = "en"              # ISO 639-1, e.g. de


@dataclass
class AnalysisConfig:
    """The LLM 'analyst' that reads every answer: sentiment, how each brand is described,
    and which other brands the engine recommended (competitor discovery)."""
    enabled: bool = True
    objections: bool = True
    fact_check: bool = True
    provider: Optional[str] = None
    sentiment: bool = True
    discover_brands: bool = True
    perception: bool = True


@dataclass
class Config:
    brand: Brand
    competitors: list[Brand]
    prompts: list[Prompt]
    providers: list[ProviderConfig]
    run: RunConfig
    analysis: AnalysisConfig
    db_path: Path
    source_categories: dict[str, str] = field(default_factory=dict)  # domain -> category override
    source_path: Optional[Path] = None
    dotenv_path: Optional[Path] = None
    raw: dict[str, Any] = field(default_factory=dict)
    ignored_providers: list[str] = field(default_factory=list)  # entries of engine types this version no longer has

    def required_secrets(self, include_disabled: bool = False) -> list[str]:
        """Names of the keys the enabled engines (and the analyst) need, in config order."""
        names: list[str] = []
        provs = self.providers if include_disabled else list(self.enabled_providers)
        analyst = self.provider(self.analysis.provider) if self.analysis.provider else None
        if analyst and analyst not in provs:
            provs.append(analyst)
        for p in provs:
            for n in p.secret_names:
                if n not in names:
                    names.append(n)
        return names

    @property
    def brands(self) -> list[Brand]:
        return [self.brand, *self.competitors]

    @property
    def enabled_providers(self) -> list[ProviderConfig]:
        """The engines a run asks. The analyst entry (no web search, named in analysis.provider) reads the
        answers and is not an engine itself, even when it is not marked `enabled: false`."""
        return [p for p in self.providers if p.enabled
                and not (p.id == self.analysis.provider and not p.web_search and p.type != "mock")]

    def provider(self, provider_id: str) -> Optional[ProviderConfig]:
        return next((p for p in self.providers if p.id == provider_id), None)

    # Backwards-compatible alias used by older code and tests.
    @property
    def sentiment(self) -> AnalysisConfig:
        return self.analysis


def _as_list(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    return [str(x) for x in v]


def _brand(d: Any, is_target: bool = False) -> Brand:
    if isinstance(d, str):
        return Brand(name=d, is_target=is_target)
    if not isinstance(d, dict) or not d.get("name"):
        raise ConfigError(f"Brand entries need a name: {d!r}")
    domains = _as_list(d.get("domains")) or _as_list(d.get("domain"))
    return Brand(
        name=str(d["name"]),
        aliases=_as_list(d.get("aliases")),
        domains=[re.sub(r"^https?://", "", x.lower()).removeprefix("www.").strip("/") for x in domains],
        is_target=is_target,
        description=str(d.get("description") or "").strip(),
        facts=[str(f).strip() for f in _as_list(d.get("facts")) if str(f).strip()][:20],
    )


BREADTHS = ("wide", "segment", "niche")
_BREADTH_ALIASES = {"broad": "wide", "category": "wide", "generic": "wide", "top": "wide", "mid": "segment",
                    "medium": "segment", "narrow": "niche", "specific": "niche", "long-tail": "niche", "longtail": "niche"}


def _breadth(v: Any) -> str:
    s = str(v or "").strip().lower()
    s = _BREADTH_ALIASES.get(s, s)
    if s and s not in BREADTHS:
        raise ConfigError(f"prompt breadth must be one of {', '.join(BREADTHS)} (got {v!r})")
    return s


def _prompts(items: Any) -> list[Prompt]:
    out: list[Prompt] = []
    if not items:
        raise ConfigError("config needs at least one prompt")
    for i, item in enumerate(items, start=1):
        if isinstance(item, str):
            out.append(Prompt(id=f"p{i:03d}", text=item.strip()))
        elif isinstance(item, dict) and item.get("text"):
            out.append(Prompt(
                id=str(item.get("id") or f"p{i:03d}"),
                text=str(item["text"]).strip(),
                category=str(item.get("category") or "discovery").lower(),
                topic=str(item.get("topic") or "General"),
                tags=_as_list(item.get("tags")),
                persona=str(item.get("persona") or "").strip(),
                intent=str(item.get("intent") or "").strip().lower(),
                market=str(item.get("market") or item.get("country") or "").strip().upper(),
                breadth=_breadth(item.get("breadth")),
                language=str(item.get("language") or "").strip().lower(),
            ))
        else:
            raise ConfigError(f"Prompt #{i} must be a string or have a text field")
    ids = [p.id for p in out]
    if len(set(ids)) != len(ids):
        raise ConfigError("Prompt ids must be unique")
    return out


_KNOWN_PROVIDER_KEYS = {"id", "type", "model", "models", "label", "enabled", "web_search", "api_key_env", "base_url"}
_FORBIDDEN_KEYS = {"api_key", "apikey", "key", "token", "secret", "password", "api_token"}


def _slug(model: str, qualified: bool = False) -> str:
    """Engine id part for a model: its last path segment, or author-model when that would collide."""
    base = model.lower() if qualified else model.split("/")[-1].lower()
    return re.sub(r"[^a-z0-9.\-]+", "-", base).strip("-")


def _providers(items: Any) -> list[ProviderConfig]:
    """Parse provider entries. An entry with `models: [...]` expands into one engine per model,
    so a single OpenRouter key can put dozens of models side by side."""
    if not items:
        raise ConfigError("config needs at least one provider")
    out: list[ProviderConfig] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("id") or not item.get("type"):
            raise ConfigError(f"Provider entries need id and type: {item!r}")
        leaked = _FORBIDDEN_KEYS & {str(k).lower() for k in item}
        if leaked:
            raise ConfigError(
                f"Provider '{item['id']}' has {sorted(leaked)} in config.yaml. Never put keys in the config file: "
                f"remove it, rotate that key, and store it with `aivis keys set` or an environment variable "
                f"(name it with api_key_env).")
        common = dict(
            type=str(item["type"]).lower(),
            enabled=bool(item.get("enabled", True)),
            web_search=bool(item.get("web_search", True)),
            api_key_env=item.get("api_key_env"),
            base_url=item.get("base_url"),
            options={k: v for k, v in item.items() if k not in _KNOWN_PROVIDER_KEYS},
        )
        models = item.get("models")
        if models:
            names = [str(m["model"] if isinstance(m, dict) else m) for m in models]
            short = [_slug(n) for n in names]
            for m, model in zip(models, names):
                if isinstance(m, dict):
                    if "model" not in m:
                        raise ConfigError(f"Provider '{item['id']}': each models entry needs a model")
                    bad = _FORBIDDEN_KEYS & {str(k).lower() for k in m}
                    if bad:
                        raise ConfigError(
                            f"Provider '{item['id']}' model '{model}' has {sorted(bad)} in config.yaml. Never put "
                            f"keys in the config file: remove it, rotate that key, and store it with `aivis keys set`.")
                    label, enabled = m.get("label"), bool(m.get("enabled", common["enabled"]))
                else:
                    label, enabled = None, common["enabled"]
                slug = _slug(model)
                if short.count(slug) > 1:  # e.g. two authors publishing a model with the same name
                    slug = _slug(model, qualified=True)
                out.append(ProviderConfig(id=f"{item['id']}:{slug}", model=model, label=label,
                                          **{**common, "enabled": enabled}))
        else:
            out.append(ProviderConfig(id=str(item["id"]), model=item.get("model"), label=item.get("label"), **common))
    ids = [p.id for p in out]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ConfigError(f"Duplicate provider ids: {sorted(dupes)}")
    return out


def _analysis(raw: dict[str, Any]) -> AnalysisConfig:
    # `sentiment:` is the v2 name for this section; still accepted.
    a = raw.get("analysis") or raw.get("sentiment") or {}
    return AnalysisConfig(
        enabled=bool(a.get("enabled", True)),
        provider=a.get("provider") or None,
        sentiment=bool(a.get("sentiment", True)),
        discover_brands=bool(a.get("discover_brands", True)),
        perception=bool(a.get("perception", True)),
        objections=bool(a.get("objections", True)),
        fact_check=bool(a.get("fact_check", True)),
    )


def default_config_path() -> Path:
    """$AIVIS_CONFIG, else ./config.yaml when it exists, else ~/.aivis/config.yaml. MCP clients start servers
    from an arbitrary folder, so a fixed home location keeps one setup for Claude and the terminal."""
    if os.environ.get("AIVIS_CONFIG"):
        return Path(os.environ["AIVIS_CONFIG"]).expanduser()
    here = Path("config.yaml")
    return here.resolve() if here.exists() else Path.home() / ".aivis" / "config.yaml"


def load_config(path: str | Path | None = None, env_path: str | Path | None = None) -> Config:
    """Load the config and the .env next to it. Without a path: $AIVIS_CONFIG, else ./config.yaml when it
    exists, else ~/.aivis/config.yaml (the location the MCP server and `aivis setup` use)."""
    path = Path(path).expanduser() if path else default_config_path()
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}. Ask Claude to set up tracking for your website, "
                          "or run `aivis setup example.com`.")
    dotenv_path = Path(env_path) if env_path else path.parent / ".env"
    if dotenv_path.exists():
        warn_if_insecure(dotenv_path)
    # interpolate=False: keys are literal; a password containing ${...} must not be expanded.
    load_dotenv(dotenv_path, interpolate=False)
    load_dotenv(interpolate=False)  # also the cwd .env, without overriding
    with path.open() as f:
        raw = yaml.safe_load(f) or {}
    cfg = config_from_dict(raw, base_dir=path.parent)
    cfg.source_path = path.resolve()
    cfg.dotenv_path = dotenv_path.resolve()
    return cfg


def config_from_dict(raw: dict[str, Any], base_dir: str | Path = ".") -> Config:
    """Build a Config from a plain dict (same shape as config.yaml). Handy for library use."""
    base_dir = Path(base_dir)
    brand = _brand(raw.get("brand"), is_target=True)
    competitors = [_brand(c) for c in (raw.get("competitors") or [])]
    names = [b.name.lower() for b in [brand, *competitors]]
    if len(set(names)) != len(names):
        raise ConfigError("Brand and competitor names must be unique")

    run_raw = raw.get("run") or {}
    run = RunConfig(
        repeats=max(1, int(run_raw.get("repeats", 1))),
        concurrency=max(1, int(run_raw.get("concurrency", 6))),
        per_provider_concurrency=max(1, int(run_raw.get("per_provider_concurrency", 2))),
        timeout_seconds=int(run_raw.get("timeout_seconds", 120)),
        retries=max(0, int(run_raw.get("retries", 2))),
        system_prompt=run_raw.get("system_prompt") or None,
        country=(str(run_raw["country"]).upper() if run_raw.get("country") else None),
        language=str(run_raw.get("language") or "en").lower(),
    )

    storage = raw.get("storage") or {}
    db_path = Path(os.environ.get("AIVIS_DB") or storage.get("db") or "data/aivis.db")
    if not db_path.is_absolute():
        db_path = (base_dir / db_path).resolve()

    src = raw.get("sources") or {}
    cats = {str(k).lower().removeprefix("www."): str(v).lower() for k, v in (src.get("categories") or {}).items()}  # keys may carry a path: sifted.eu/rankings

    every = _providers(raw.get("providers"))
    supported = [p for p in every if p.type in DEFAULT_KEY_ENV]
    if not supported:
        raise ConfigError("No supported engine in the config. Choose models with `aivis models`, or add an entry with a "
                          f"`type` ({', '.join(t for t in DEFAULT_KEY_ENV if t != 'mock')}) and `models: [...]`.")
    return Config(
        brand=brand,
        competitors=competitors,
        prompts=_prompts(raw.get("prompts")),
        providers=supported,
        ignored_providers=[f"{p.id} ({p.type})" for p in every if p.type not in DEFAULT_KEY_ENV and p.enabled],
        run=run,
        analysis=_analysis(raw),
        db_path=db_path,
        source_categories=cats,
        raw=raw,
    )
