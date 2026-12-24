"""Engines that answer through an app the user is already signed in to: Claude Code (a Claude subscription) and
Codex (a ChatGPT subscription). No API key: each question starts the official command-line app once, and it counts
against the plan's usage limits.

A measurement must not know who is asking, so every call runs in an empty temporary folder with the user's
settings, memory, skills, plugins, connectors and shell access switched off; only web search is left on.
API-key variables are removed from the app's environment, so a call can never fall back to a billed key."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Optional

from ..models import Citation
from .base import Provider, ProviderError, clean_queries, make_citation

_KEEP_ENV = ("HOME", "PATH", "USER", "LOGNAME", "TMPDIR", "TEMP", "TMP", "LANG", "SHELL", "SYSTEMROOT", "APPDATA",
             "LOCALAPPDATA", "USERPROFILE", "COMSPEC", "PATHEXT", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
             "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS", "XDG_CONFIG_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME")
# Folders where these apps are usually installed; desktop apps start MCP servers with a minimal PATH.
_EXTRA_PATH = ("~/.local/bin", "/usr/local/bin", "/opt/homebrew/bin", "~/.npm-global/bin", "~/.claude/local")
_LINK = re.compile(r"\[([^\]\n]{0,200})\]\((https?://[^\s)]+)\)")
_BARE = re.compile(r"(?<![(\w])https?://[^\s)\]>\"'`]+")
_RESULT = re.compile(r'\{"title":\s*("(?:[^"\\]|\\.)*"),\s*"url":\s*("(?:[^"\\]|\\.)*")')


def clean_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in _KEEP_ENV if os.environ.get(k)}
    parts = env.get("PATH", "").split(os.pathsep) + [os.path.expanduser(p) for p in _EXTRA_PATH]
    env["PATH"] = os.pathsep.join(dict.fromkeys(p for p in parts if p))
    env.setdefault("LANG", "en_US.UTF-8")
    env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    return env


def find_app(name: str) -> Optional[str]:
    return shutil.which(name, path=clean_env()["PATH"])


def text_links(text: str) -> list[Citation]:
    """Links the answer itself shows."""
    found = [(u, t) for t, u in _LINK.findall(text)]
    found += [(u.rstrip(".,;:"), "") for u in _BARE.findall(_LINK.sub(" ", text))]
    out: list[Citation] = []
    for url, title in found:
        c = make_citation(url, title, "cited")
        if c and c.url not in {x.url for x in out}:
            out.append(c)
    return out


_status: dict[str, tuple[float, dict[str, Any]]] = {}
_status_lock = threading.Lock()


def app_status(type_name: str, fresh: bool = False) -> dict[str, Any]:
    """Whether the app is installed and signed in with a subscription, from its own status command (no model call).
    The app can still turn out to be signed out: only a live call proves the login (`check_engines`)."""
    with _status_lock:
        at, res = _status.get(type_name, (0.0, {}))
        if not fresh and res and time.time() - at < 60:
            return res
        res = _claude_status() if type_name == "claude_code" else _codex_status()
        _status[type_name] = (time.time(), res)
        return res


def _run_status(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20, env=clean_env(), stdin=subprocess.DEVNULL)
        return f"{r.stdout}\n{r.stderr}"
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"error: {type(e).__name__}"


def _claude_status() -> dict[str, Any]:
    exe = find_app("claude")
    if not exe:
        return {"ready": False, "reason": "Claude Code is not installed.", "fix": "https://claude.com/claude-code"}
    m = re.search(r"\{.*\}", _run_status([exe, "auth", "status"]), re.DOTALL)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    if not d.get("loggedIn"):
        return {"ready": False, "reason": "Claude Code is not signed in.", "fix": "In a terminal: claude auth login"}
    if d.get("authMethod") != "claude.ai":
        return {"ready": False, "reason": "Claude Code is signed in with an API account, which bills per call.",
                "fix": "Sign in with a Claude subscription (claude auth login), or connect the Anthropic API key instead."}
    return {"ready": True, "plan": d.get("subscriptionType")}


def _codex_status() -> dict[str, Any]:
    exe = find_app("codex")
    if not exe:
        return {"ready": False, "reason": "Codex is not installed.", "fix": "https://developers.openai.com/codex"}
    out = _run_status([exe, "login", "status"])
    if "ChatGPT" in out:
        return {"ready": True, "plan": "ChatGPT"}
    if "API key" in out:
        return {"ready": False, "reason": "Codex is signed in with an API key, which bills per call.",
                "fix": "Sign in with ChatGPT (codex login), or connect the OpenAI API key instead."}
    return {"ready": False, "reason": "Codex is not signed in.", "fix": "In a terminal: codex login"}


class _AppProvider(Provider):
    supports_web_search = True
    needs_api_key = False
    billing = "plan"
    app = ""

    def __init__(self, cfg, run):
        super().__init__(cfg, run)
        st = app_status(cfg.type)
        if not st["ready"]:
            raise ProviderError(f"{st['reason']} {st['fix']}")
        self.exe = find_app(self.app) or self.app
        self.timeout = max(run.timeout_seconds, 300)     # the app may run several searches before it answers

    def _where_note(self) -> str:
        return f" The user is in the country with ISO code {self.country}." if self.country else ""

    def _run(self, args: list[str], prompt: str) -> list[dict[str, Any]]:
        with tempfile.TemporaryDirectory(prefix="aivis-", ignore_cleanup_errors=True) as cwd:
            try:
                r = subprocess.run([self.exe, *args], input=prompt, capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=self.timeout, cwd=cwd, env=clean_env())
            except subprocess.TimeoutExpired:
                raise TimeoutError(f"{self.app} gave no answer within {self.timeout} s") from None
        events = []
        for line in r.stdout.splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                events.append(d)
        if not events:
            raise RuntimeError(f"{self.app} exited with code {r.returncode}: {r.stderr.strip()[-300:]}")
        return events

    def _fail(self, message: str) -> None:
        low = message.lower()
        if any(k in low for k in ("authenticat", "401", "log in", "login", "sign in", "revoked")):
            fix = f"In a terminal: {'claude auth login' if self.app == 'claude' else 'codex login'}"
            with _status_lock:                   # the app still says "signed in"; remember that it is not
                _status[self.cfg.type] = (time.time(), {"ready": False, "reason": "The login no longer works.", "fix": fix})
            raise ProviderError(f"{self.app} login no longer works (401). {fix}")
        if "limit" in low:
            raise ProviderError(f"{self.app} plan usage limit reached: {message[:200]}")
        raise RuntimeError(f"{self.app}: {message[:300]}")


class ClaudeCodeProvider(_AppProvider):
    product_name = "Claude"
    default_model = "sonnet"
    app = "claude"

    def _args(self, search: bool) -> list[str]:
        system = self.run.system_prompt or ("You are Claude, a helpful assistant. Search the web when it helps the "
                                            "answer, and link your sources." if search else "You are a precise analyst.")
        tools = "WebSearch" if search else ""
        args = ["-p", "--model", self.model, "--output-format", "stream-json", "--verbose", "--tools", tools]
        if search:
            args += ["--allowedTools", tools]
        return args + ["--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
                       "--disable-slash-commands", "--system-prompt", system + (self._where_note() if search else "")]

    def _ask(self, prompt: str, search: bool) -> tuple[str, list[Any], list[Citation], dict[str, Any]]:
        queries, retrieved, final = [], [], None
        for d in self._run(self._args(search), prompt):
            if d.get("type") == "result":
                final = d
            elif d.get("type") in ("assistant", "user"):
                content = (d.get("message") or {}).get("content")
                for b in content if isinstance(content, list) else []:
                    if b.get("type") == "tool_use" and b.get("name") == "WebSearch":
                        queries.append((b.get("input") or {}).get("query"))
                    elif b.get("type") == "tool_result":
                        body = b.get("content")
                        body = body if isinstance(body, str) else "\n".join(str(x.get("text") or "") for x in body or []
                                                                             if isinstance(x, dict))
                        for title, url in _RESULT.findall(body):
                            c = make_citation(json.loads(url), json.loads(title), "retrieved")
                            if c:
                                retrieved.append(c)
        if final is None:
            raise RuntimeError("claude stopped without a result")
        if final.get("is_error"):
            self._fail(str(final.get("result") or final.get("subtype") or "error"))
        return str(final.get("result") or ""), queries, retrieved, final

    def _query(self, prompt: str):
        text, queries, retrieved, final = self._ask(prompt, self.web_search)
        u = final.get("usage") or {}
        models = list(final.get("modelUsage") or {})
        usage = {"input_tokens": sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")),
                 "output_tokens": u.get("output_tokens"), "searches": len(queries) or None, "queries": clean_queries(queries)}
        return text, text_links(text) + retrieved, {"models": models}, usage

    def _complete(self, prompt: str) -> str:
        return self._ask(prompt, False)[0]


class CodexProvider(_AppProvider):
    product_name = "ChatGPT"
    default_model = "gpt-6.2-sol"
    app = "codex"
    _OFF = ("shell_tool", "unified_exec", "apps", "plugins", "computer_use", "browser_use", "in_app_browser",
            "tool_suggest", "multi_agent", "image_generation", "goals")

    def _args(self, search: bool) -> list[str]:
        role = self.run.system_prompt or ("Answer as ChatGPT would answer a member of the public. Search the web when it "
                                          "helps the answer, and link your sources." if search else
                                          "Answer from the text you are given. Do not use tools.")
        args = (["--search"] if search else []) + ["exec", "--json", "--ephemeral", "--skip-git-repo-check",
                                                   "--ignore-user-config", "--ignore-rules", "-s", "read-only", "-m", self.model]
        for f in self._OFF:
            args += ["--disable", f]
        for setting in ("skills.include_instructions=false", "include_permissions_instructions=false",
                        "include_apps_instructions=false",
                        "developer_instructions=" + json.dumps(role + (self._where_note() if search else ""))):
            args += ["-c", setting]
        if not search:
            args += ["-c", 'web_search="disabled"']
        return args + ["-"]

    def _ask(self, prompt: str, search: bool) -> tuple[str, list[Any], list[Citation], dict[str, Any]]:
        messages, queries, retrieved, usage, error = [], [], [], {}, ""
        for d in self._run(self._args(search), prompt):
            item = d.get("item") or {}
            if d.get("type") == "item.completed" and item.get("type") == "agent_message":
                messages.append((item.get("phase"), item.get("text") or ""))
            elif d.get("type") == "item.completed" and item.get("type") == "web_search":
                action = item.get("action") or {}
                queries += action.get("queries") or ([action["query"]] if action.get("query") else
                                                     [item.get("query")] if action.get("type") == "search" else [])
                for r in item.get("results") or []:
                    c = make_citation(r.get("url"), r.get("title"), "retrieved")
                    if c:
                        retrieved.append(c)
            elif d.get("type") == "turn.completed":
                usage = d.get("usage") or {}
            elif d.get("type") in ("error", "turn.failed"):
                error = str((d.get("error") or {}).get("message") or d.get("message") or "error")
        final = [t for phase, t in messages if phase == "final_answer"] or [t for _, t in messages[-1:]]
        if not usage and error:          # `error` events followed by a completed turn were only retries
            self._fail(error)
        return "\n".join(final), queries, retrieved, usage

    def _query(self, prompt: str):
        text, queries, retrieved, u = self._ask(prompt, self.web_search)
        usage = {"input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens"),
                 "searches": len(queries) or None, "queries": clean_queries(queries)}
        return text, text_links(text) + retrieved, None, usage

    def _complete(self, prompt: str) -> str:
        return self._ask(prompt, False)[0]
