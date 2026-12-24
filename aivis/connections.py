"""What the user can connect, which models each connection offers, and saving the choice in config.yaml.

A connection is a way to reach AI engines: a subscription the user is signed in to on this computer (Claude Code,
Codex) or an API key (OpenRouter, OpenAI, Anthropic, Gemini, Perplexity, Mistral). Any one is enough."""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional

import yaml

from .config import DEFAULT_KEY_ENV, Config, ProviderConfig, config_from_dict
from .secrets import get_secret, secret_source

# type -> name, how it is paid for, the SDK it needs (module, extra), default engines, default analyst model
CONNECTIONS: dict[str, dict[str, Any]] = {
    "claude_code": {"name": "Claude subscription (Claude Code)", "kind": "plan", "models": ["sonnet"], "analyst": "sonnet"},
    "codex": {"name": "ChatGPT subscription (Codex)", "kind": "plan", "models": ["gpt-6.2-sol"], "analyst": "gpt-6-sol"},
    "openrouter": {"name": "OpenRouter", "kind": "key", "sdk": ("openai", None), "analyst": "anthropic/claude-sonnet-5.5",
                   "models": ["openai/gpt-6.2-sol", "anthropic/claude-sonnet-5.5", "google/gemini-3.8-flash", "perplexity/sonar-pro"]},
    "anthropic": {"name": "Anthropic API", "kind": "key", "sdk": ("anthropic", "anthropic"),
                  "models": ["claude-sonnet-5-5"], "analyst": "claude-sonnet-5-5"},
    "openai": {"name": "OpenAI API", "kind": "key", "sdk": ("openai", None), "models": ["gpt-6.2-sol"], "analyst": "gpt-6-luna"},
    "gemini": {"name": "Google Gemini API", "kind": "key", "sdk": ("google.genai", "gemini"),
               "models": ["gemini-3.8-flash"], "analyst": "gemini-3.8-flash"},
    "mistral": {"name": "Mistral API", "kind": "key", "sdk": ("mistralai", "mistral"),
                "models": ["mistral-medium-latest"], "analyst": "mistral-medium-latest"},
    "perplexity": {"name": "Perplexity API", "kind": "key", "sdk": ("perplexity", "perplexity"),
                   "models": ["sonar-pro"], "analyst": None},          # always searches, so it cannot be the analyst
}
_MODEL_ID = re.compile(r"^[A-Za-z0-9~][\w.:/@+~-]{0,120}$")
_NOT_CHAT = re.compile(r"audio|image|realtime|tts|transcribe|embed|instruct|moderation|whisper|dall|sora|search-(preview|api)|codex|ocr|"
                       r"live|robotics|computer|veo|imagen|lyria|aqa|voxtral|guard", re.I)


def _installed(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def is_plan(type_name: str) -> bool:
    return CONNECTIONS.get(type_name, {}).get("kind") == "plan"


def status(type_name: str, fresh: bool = False) -> dict[str, Any]:
    """Whether a connection can be used now, and what to do if not. Never contains a key."""
    c = CONNECTIONS[type_name]
    out: dict[str, Any] = {"id": type_name, "name": c["name"], "kind": c["kind"],
                           "paid_by": "your plan's usage limits, no extra cost" if c["kind"] == "plan" else "your API credit"}
    if c["kind"] == "plan":
        from .providers.cli_provider import app_status
        st = app_status(type_name, fresh)
        out.update(st)
        if st["ready"]:
            out["note"] = "Signed in according to the app; check_engines (aivis check) proves it with a live call."
        return out
    env = DEFAULT_KEY_ENV[type_name]
    module, extra = c["sdk"]
    if not get_secret(env):
        return {**out, "ready": False, "reason": "No key stored.", "fix": f"In a terminal: aivis keys set {env}"}
    if not _installed(module):
        return {**out, "ready": False, "reason": f"The {module} package is not installed.",
                "fix": f'In a terminal: pip install "aivis[{extra}]"  (with pipx: pipx inject aivis {module.replace("google.", "google-")})'}
    if type_name == "openrouter" and fresh:          # its model list is public, so only this shows an expired key
        try:
            _get("https://openrouter.ai/api/v1/key", {"Authorization": f"Bearer {get_secret(env)}"})
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return {**out, "ready": False, "reason": "OpenRouter refused the key: it has expired or was deleted.",
                        "fix": f"Create a new one at openrouter.ai/settings/keys, then: aivis keys set {env}"}
        except Exception:                            # offline: unknown, not broken
            pass
    return {**out, "ready": True, "key": secret_source(env)}


def all_status(fresh: bool = False) -> list[dict[str, Any]]:
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(lambda t: status(t, fresh), CONNECTIONS))


def test_login(type_name: str) -> dict[str, Any]:
    """One tiny live call on a subscription; the apps' own status can say "signed in" when the login was revoked."""
    from .config import RunConfig
    from .providers import build_provider
    if not is_plan(type_name):
        raise ValueError("Only subscriptions need this test.")
    model = {"claude_code": "haiku", "codex": "gpt-6-luna"}[type_name]
    try:
        build_provider(ProviderConfig(id=type_name, type=type_name, model=model), RunConfig()).ping()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)[:300]}


# -- models ----------------------------------------------------------------------------------------
def _get(url: str, headers: dict[str, str]) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "aivis", **headers})
    return json.load(urllib.request.urlopen(req, timeout=20))


_lists: dict[tuple[str, Optional[str]], tuple[float, list[dict[str, Any]]]] = {}


def list_models(type_name: str, query: str = "", limit: int = 40) -> list[dict[str, Any]]:
    """Models this connection can use, newest first where the provider says. `query` filters by id or name.
    Lists are kept for five minutes, so searching does not load them again."""
    env = DEFAULT_KEY_ENV.get(type_name)
    slot = (type_name, get_secret(env) if env else None)
    at, rows = _lists.get(slot, (0.0, []))
    if not rows or time.time() - at > 300:
        rows = _load_models(type_name)
        _lists[slot] = (time.time(), rows)
    q = query.lower().strip()
    if type_name == "claude_code" and _MODEL_ID.match(query) and query.startswith("claude-"):
        return [{"id": query, "name": f"{query} (exact model id)"}]
    return [r for r in rows if q in f"{r['id']} {r['name']}".lower()][:limit]


def _load_models(type_name: str) -> list[dict[str, Any]]:
    if type_name not in CONNECTIONS:
        raise ValueError(f"Unknown connection '{type_name}'. Known: {', '.join(CONNECTIONS)}")
    rows: list[dict[str, Any]] = []
    env = DEFAULT_KEY_ENV[type_name]
    key = get_secret(env) if env else None
    if env and type_name not in ("openrouter", "perplexity") and not key:
        raise ValueError(f"No key for {CONNECTIONS[type_name]['name']}. In a terminal: aivis keys set {env}")
    if type_name == "claude_code":
        # Claude Code has no command that lists models; these names always mean the newest model of each family.
        rows = [{"id": "opus", "name": "Claude Opus (newest)"}, {"id": "sonnet", "name": "Claude Sonnet (newest)"},
                {"id": "haiku", "name": "Claude Haiku (newest)"}]
    elif type_name == "codex":
        from .providers.cli_provider import clean_env, find_app
        exe = find_app("codex")
        if not exe:
            raise ValueError("Codex is not installed.")
        r = subprocess.run([exe, "debug", "models"], capture_output=True, text=True, timeout=30, env=clean_env(),
                           stdin=subprocess.DEVNULL)
        try:
            models = json.loads(r.stdout).get("models") or []
        except ValueError:
            raise ValueError("Codex did not return its model list. Update Codex and try again.") from None
        rows = [{"id": m["slug"], "name": m.get("display_name") or m["slug"]} for m in models if m.get("visibility") == "list"]
    elif type_name == "openrouter":
        from .pricing import openrouter_models
        per_m = lambda v: round(float(v) * 1e6, 2) if v not in (None, "") else None  # noqa: E731
        for m in sorted(openrouter_models(), key=lambda m: -(m.get("created") or 0)):
            p = m.get("pricing") or {}
            rows.append({"id": m.get("id"), "name": m.get("name"), "input_per_m": per_m(p.get("prompt")),
                         "output_per_m": per_m(p.get("completion")), "created": m.get("created")})
    elif type_name == "perplexity":
        rows = [{"id": m, "name": n} for m, n in (("sonar", "Sonar"), ("sonar-pro", "Sonar Pro"),
                                                  ("sonar-reasoning-pro", "Sonar Reasoning Pro"))]
    elif type_name == "anthropic":
        data = _get("https://api.anthropic.com/v1/models?limit=100", {"x-api-key": key or "", "anthropic-version": "2023-06-01"})
        rows = [{"id": m["id"], "name": m.get("display_name") or m["id"]} for m in data.get("data") or []]
    elif type_name == "gemini":
        data = _get("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200", {"x-goog-api-key": key or ""})
        rows = [{"id": m["name"].removeprefix("models/"), "name": m.get("displayName") or m["name"]}
                for m in data.get("models") or [] if "generateContent" in (m.get("supportedGenerationMethods") or [])]
        rows = [r for r in rows if r["id"].startswith("gemini") and not _NOT_CHAT.search(r["id"])]
        rows.reverse()
    else:
        url = {"openai": "https://api.openai.com/v1/models", "mistral": "https://api.mistral.ai/v1/models"}[type_name]
        data = _get(url, {"Authorization": f"Bearer {key}"}).get("data") or []
        rows = [{"id": m["id"], "name": m["id"]} for m in sorted(data, key=lambda m: -(m.get("created") or 0))
                if not _NOT_CHAT.search(m["id"]) and (type_name != "openai" or re.match(r"(gpt|o\d|chatgpt)", m["id"]))]
        rows = list({r["id"]: r for r in rows}.values())
    return rows


# -- the choice --------------------------------------------------------------------------------------
def usable(cfg: Config, engines_needed: bool = True) -> tuple[Config, list[str]]:
    """The config limited to what works now, and a note for each thing left out. No connection is required: chosen
    models that cannot be reached are skipped, and if the analyst cannot be reached another connection the user
    chose reads the answers. An account the user did not choose is never used.
    Re-analysing stored answers passes engines_needed=False: it only needs a working analyst."""
    def ok(p: Any) -> bool:
        return p.type not in CONNECTIONS or bool(p.api_key_value) or state[p.type]["ready"]
    judge = cfg.provider(cfg.analysis.provider) if cfg.analysis.provider else None
    used = [*cfg.enabled_providers, *([judge] if judge else [])]
    state = {t: status(t, fresh=True) for t in dict.fromkeys(p.type for p in used) if t in CONNECTIONS}
    notes = [f"{s['name']} is skipped: {s['reason']} {s['fix']}" for s in state.values() if not s["ready"]]
    working = [p for p in cfg.enabled_providers if ok(p)]
    if not engines_needed and judge and ok(judge):
        return cfg, []
    if not working:
        have = [s["name"] for s in all_status() if s["ready"] and s["id"] not in state]
        raise ValueError("None of the chosen models can be reached. " + (
            f"You also have connected: {', '.join(have)}. Choose models from there (choose_models, or `aivis models`). Or: "
            if have else "Connect any one account (`aivis connections` lists the options), or: ") + " ".join(notes))
    providers = [p if not p.enabled or ok(p) or p is judge else replace(p, enabled=False) for p in cfg.providers]
    analysis = cfg.analysis
    if judge and not ok(judge) and analysis.enabled:
        t = next((p.type for p in working if CONNECTIONS.get(p.type, {}).get("analyst")), None)
        if t:
            model = CONNECTIONS[t]["analyst"]
            providers = [p for p in providers if p is not judge]
            providers.append(ProviderConfig(id="analyst-fallback", type=t, model=model, web_search=False, enabled=False))
            analysis = replace(analysis, provider="analyst-fallback")
            notes.append(f"{CONNECTIONS[t]['name']} ({model}) reads the answers instead.")
        else:
            analysis = replace(analysis, enabled=False)
            notes.append("No connected model can read the answers, so there are no recommendation or sentiment results.")
    return replace(cfg, providers=providers, analysis=analysis), notes


def default_choice(ready: list[str]) -> tuple[dict[str, list[str]], Optional[dict[str, str]]]:
    """Engines and analyst when there is nothing to choose between, or for the analyst alone."""
    if not ready:
        return {}, None
    types = [t for t in CONNECTIONS if t in ready]
    judge = next((t for t in CONNECTIONS if t in ready and CONNECTIONS[t]["analyst"]), None)
    return ({t: list(CONNECTIONS[t]["models"]) for t in types},
            {"connection": judge, "model": CONNECTIONS[judge]["analyst"]} if judge else None)


def check_choice(engines: dict[str, list[str]], analyst: Optional[dict[str, str]]) -> None:
    if not engines or not any(engines.values()):
        raise ValueError("Choose at least one model.")
    for t, models in [*engines.items(), *([(analyst["connection"], [analyst["model"]])] if analyst else [])]:
        if t not in CONNECTIONS:
            raise ValueError(f"Unknown connection '{t}'. Known: {', '.join(CONNECTIONS)}")
        if not isinstance(models, list):
            raise ValueError(f"{t}: give a list of model ids.")
        for m in models:
            if not isinstance(m, str) or not _MODEL_ID.match(m):
                raise ValueError(f"Not a model id: {m!r}")
    if analyst and not CONNECTIONS[analyst["connection"]]["analyst"]:
        raise ValueError(f"{CONNECTIONS[analyst['connection']]['name']} cannot be the analyst: it always searches the web.")


def current_choice(cfg: Config) -> dict[str, Any]:
    engines: dict[str, list[str]] = {}
    for p in cfg.enabled_providers:
        if p.type in CONNECTIONS:
            engines.setdefault(p.type, []).append(p.model or "")
    a = cfg.provider(cfg.analysis.provider) if cfg.analysis.provider else None
    return {"engines": engines, "analyst": {"connection": a.type, "model": a.model} if a and a.type in CONNECTIONS else None}


def _block(lines: list[str], key: str) -> Optional[tuple[int, int]]:
    """Line range of a top-level key, without the comments and blank lines that introduce the next one."""
    start = next((i for i, ln in enumerate(lines) if re.match(rf"^{key}\s*:", ln)), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^[A-Za-z_]", lines[i])), len(lines))
    while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].startswith("#")):
        end -= 1
    return start, end


def with_choice(text: str, engines: dict[str, list[str]], analyst: Optional[dict[str, str]] = None) -> str:
    """The config text with its engines (and analyst) replaced. Entry ids and options such as search_engine are kept
    for connections that were already there, so trends continue. Everything outside `providers:` keeps its layout."""
    check_choice(engines, analyst)
    raw = yaml.safe_load(text) or {}
    judge_id = (raw.get("analysis") or {}).get("provider")
    old = [p for p in raw.get("providers") or [] if isinstance(p, dict)]
    judge = next((p for p in old if p.get("id") == judge_id and p.get("web_search") is False), None)
    entries: list[dict[str, Any]] = []
    for t, models in engines.items():
        if not models:
            continue
        prev = next((p for p in old if str(p.get("type")).lower() == t and p is not judge), {})
        keep = {k: v for k, v in prev.items() if k not in ("id", "type", "model", "models", "enabled", "label")}
        entries.append({"id": prev.get("id") or ("or" if t == "openrouter" else t), "type": t,
                        "models": list(dict.fromkeys(models)), **keep})
    if analyst:
        judge = {"id": "analyst", "type": analyst["connection"], "model": analyst["model"], "web_search": False, "enabled": False}
    if judge:
        entries.append({**judge, "enabled": False})
        judge_id = judge["id"]
    entries += [p for p in old if str(p.get("type")).lower() == "mock" and p is not judge]
    lines = text.splitlines()
    body = ["# Engines and the analyst, chosen with `aivis models` or from the chat (choose_models).",
            *yaml.safe_dump({"providers": entries}, sort_keys=False, allow_unicode=True, width=110).splitlines()]
    span = _block(lines, "providers")
    if span:
        start = span[0]
        if start and lines[start - 1] == body[0]:
            start -= 1
        lines[start:span[1]] = body
    else:
        lines += ["", *body]
    if judge_id:
        span = _block(lines, "analysis")
        if not span:
            lines += ["", "analysis:", f"  provider: {judge_id}"]
        else:
            row = next((i for i in range(span[0] + 1, span[1]) if re.match(r"^\s+provider\s*:", lines[i])), None)
            if row is not None:
                indent = lines[row][:len(lines[row]) - len(lines[row].lstrip())]
                lines[row] = f"{indent}provider: {judge_id}"
            elif lines[span[0]].rstrip() == "analysis:":
                lines.insert(span[0] + 1, f"  provider: {judge_id}")
    out = "\n".join(lines) + "\n"
    config_from_dict(yaml.safe_load(out))       # never save something that cannot be loaded
    return out


def pending_path(config_path: Path) -> Path:
    """Where a choice made before the first setup waits for setup_from_website."""
    return config_path.parent / "engines.json"


def save_choice(config_path: Path, engines: dict[str, list[str]], analyst: Optional[dict[str, str]] = None) -> dict[str, Any]:
    check_choice(engines, analyst)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    if not config_path.exists():
        pending_path(config_path).write_text(json.dumps({"engines": engines, "analyst": analyst}, indent=1))
        return {"saved": str(pending_path(config_path)), "note": "Used by the first setup (setup_from_website or aivis setup)."}
    text = with_choice(config_path.read_text(), engines, analyst)
    shutil.copy2(config_path, config_path.with_suffix(".yaml.bak"))
    config_path.write_text(text)
    return {"saved": str(config_path), "backup": str(config_path.with_suffix(".yaml.bak"))}


def starting_config(config_path: Path) -> str:
    """The packaged example config with the engines the user chose, or else what they have connected."""
    text = (Path(__file__).resolve().parent / "examples" / "config.example.yaml").read_text()
    try:
        d = json.loads(pending_path(config_path).read_text())
        engines, analyst = d["engines"], d.get("analyst")
    except (OSError, ValueError, KeyError):
        if config_path.exists():                       # a new setup over an old config keeps its engines
            return with_choice(text, **current_choice(config_from_dict(yaml.safe_load(config_path.read_text()))))
        engines, analyst = {}, None
    ready = [s["id"] for s in all_status() if s["ready"]]
    if not engines and len(ready) > 1:             # which account to use, and pay with, is the user's decision
        raise ValueError(f"Several accounts are connected: {', '.join(CONNECTIONS[t]['name'] for t in ready)}. Ask the user which "
                         "models to use, then save it with choose_models or `aivis models`.")
    if not engines or not analyst:
        d_engines, d_analyst = default_choice(ready)
        chosen = [t for t in engines if t in ready and CONNECTIONS[t]["analyst"]]
        if chosen:                                 # stay with the accounts the user picked
            d_analyst = {"connection": chosen[0], "model": CONNECTIONS[chosen[0]]["analyst"]}
        engines, analyst = engines or d_engines, analyst or d_analyst
    if not engines:
        raise ValueError("Nothing is connected yet. Sign in to Claude Code (claude auth login) or Codex (codex login), or "
                         "store any one API key in a terminal (aivis keys set NAME). `aivis connections` lists the options.")
    return with_choice(text, engines, analyst)
