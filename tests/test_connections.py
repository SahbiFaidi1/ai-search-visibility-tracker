"""Connections: subscriptions through Claude Code / Codex, direct keys, choosing models, and the local page."""
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
import yaml

from aivis import connections as con
from aivis import pricing
from aivis.config import ProviderConfig, RunConfig, config_from_dict, load_config
from aivis.mcp_server import Server
from aivis.providers import build_provider, cli_provider
from aivis.providers.base import ProviderError

EXAMPLE = (Path(con.__file__).parent / "examples" / "config.example.yaml").read_text()

CLAUDE = [
    {"type": "system", "subtype": "init", "tools": ["WebSearch"]},
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "WebSearch", "input": {"query": "best crm 2026"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "content":
        'Web search results for query: "best crm 2026"\n\nLinks: [{"title":"CRM \\"top\\" list","url":"https://g2.com/crm"},{"title":"Acme","url":"https://acme.com/"}]'}]}},
    {"type": "result", "subtype": "success", "is_error": False, "result": "Try [Acme](https://acme.com/).", "modelUsage": {"claude-x": {}},
     "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 7}},
]
CODEX = [
    {"type": "item.completed", "item": {"type": "agent_message", "text": "Let me check.", "phase": "commentary"}},
    {"type": "item.completed", "item": {"type": "web_search", "query": "a ...", "action": {"type": "search", "queries": ["a", "b"]},
                                        "results": [{"title": "Asana", "url": "https://asana.com/agencies"}]}},
    {"type": "item.completed", "item": {"type": "agent_message", "text": "**Asana** ([site](https://asana.com/agencies))", "phase": "final_answer"}},
    {"type": "turn.completed", "usage": {"input_tokens": 100, "output_tokens": 20}},
]


@pytest.fixture
def apps(monkeypatch):
    """Both apps signed in; records each command instead of running it."""
    calls, events = [], {"claude": CLAUDE, "codex": CODEX}
    monkeypatch.setattr(cli_provider, "app_status", lambda t, fresh=False: {"ready": True, "plan": "x"})
    monkeypatch.setattr(cli_provider, "find_app", lambda name: f"/bin/{name}")

    def run(cmd, **kw):
        calls.append((cmd, kw))
        return NS(stdout="\n".join(json.dumps(e) for e in events[Path(cmd[0]).name]), stderr="", returncode=0)
    monkeypatch.setattr(cli_provider.subprocess, "run", run)
    return NS(calls=calls, events=events)


@pytest.fixture(autouse=True)
def no_keys(monkeypatch, tmp_path):
    for n in ("OPENROUTER", "OPENAI", "ANTHROPIC", "GEMINI", "PERPLEXITY", "MISTRAL"):
        monkeypatch.delenv(f"{n}_API_KEY", raising=False)
    monkeypatch.setattr("aivis.secrets._from_keychain", lambda name: None)
    monkeypatch.setattr(pricing, "_prices", {"openai/gpt-x": [1.0, 10.0], "anthropic/claude-sonnet-5-5": [3.0, 15.0]})


def engine(type_, model="m", **kw):
    return build_provider(ProviderConfig(id=type_, type=type_, model=model, **kw), RunConfig(country="DE"))


def test_claude_code_answer_is_parsed_and_isolated(apps, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-not-be-used")
    a = engine("claude_code", "opus").query("best crm?")
    assert a.text.startswith("Try") and a.usage["queries"] == ["best crm 2026"] and a.usage["input_tokens"] == 15
    assert [(c.domain, c.kind) for c in a.citations] == [("acme.com", "cited"), ("g2.com", "retrieved"), ("acme.com", "retrieved")]
    assert "cost_usd" not in a.usage                                    # a subscription call costs no dollars
    cmd, kw = apps.calls[0]
    assert cmd[cmd.index("--model") + 1] == "opus" and cmd[cmd.index("--tools") + 1] == "WebSearch"
    assert cmd[cmd.index("--setting-sources") + 1] == "" and "--strict-mcp-config" in cmd and "DE" in cmd[-1]
    assert "best crm?" not in cmd and kw["input"] == "best crm?"        # prompts go through stdin, never as an argument
    assert not any("API_KEY" in k for k in kw["env"]) and Path(kw["cwd"]).name.startswith("aivis-")


def test_codex_answer_is_parsed_and_isolated(apps):
    a = engine("codex", "gpt-x").query("best pm tool?")
    assert a.text.startswith("**Asana**") and a.usage["queries"] == ["a", "b"]       # commentary is not the answer
    assert [c.kind for c in a.citations] == ["cited", "retrieved"]
    cmd, _ = apps.calls[0]
    off = [cmd[i + 1] for i, x in enumerate(cmd) if x == "--disable"]
    assert {"shell_tool", "apps", "plugins", "computer_use"} <= set(off) and "--ignore-user-config" in cmd
    assert "skills.include_instructions=false" in cmd and "read-only" in cmd
    engine("codex", "gpt-x").complete("judge this")
    assert "--search" not in apps.calls[1][0]


def test_app_login_and_limit_errors_are_final(apps):
    apps.events["claude"] = [{"type": "result", "is_error": True, "result": "Failed to authenticate. API Error: 401 token revoked"}]
    with pytest.raises(ProviderError, match="claude auth login"):
        engine("claude_code").query("x")
    apps.events["codex"] = [{"type": "turn.failed", "error": {"message": "You've hit your usage limit."}}]
    with pytest.raises(ProviderError, match="usage limit"):
        engine("codex").query("x")


@pytest.mark.parametrize("out,ready", [('{"loggedIn": true, "authMethod": "claude.ai", "subscriptionType": "max"}', True),
                                       ('{"loggedIn": true, "authMethod": "console"}', False), ('{"loggedIn": false}', False)])
def test_claude_status_needs_a_subscription(monkeypatch, out, ready):
    monkeypatch.setattr(cli_provider, "find_app", lambda n: "/bin/claude")
    monkeypatch.setattr(cli_provider, "_run_status", lambda cmd: out)
    assert cli_provider.app_status("claude_code", fresh=True)["ready"] is ready


def test_direct_keys_get_an_estimated_cost(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    p = engine("openai", "gpt-x")
    resp = NS(id="r", output_text="hi", output=[NS(type="web_search_call", action=NS(query="q", queries=None))],
              usage=NS(input_tokens=1_000_000, output_tokens=100_000))
    p.client = NS(responses=NS(create=lambda **k: resp))
    u = p.query("x").usage
    assert u["cost_usd"] == pytest.approx(1 + 1 + 0.01) and u["cost_estimated"] and p.label == "ChatGPT (gpt-x)"
    p.complete("x")
    assert p.last_cost() > 1
    assert pricing.price("anthropic", "claude-sonnet-5-5-20260901") == (3.0, 15.0)
    assert pricing.price("openai", "brand-new") == pricing.UNKNOWN            # unknown: assume expensive


def test_anthropic_continues_a_paused_search(monkeypatch):
    pytest.importorskip("anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    p = engine("anthropic", "claude-sonnet-5-5")
    text = lambda t: NS(type="text", text=t, citations=None)  # noqa: E731
    usage = NS(input_tokens=1, output_tokens=2, server_tool_use=NS(web_search_requests=1))
    replies = [NS(id="1", stop_reason="pause_turn", content=[text("a")], usage=usage),
               NS(id="2", stop_reason="end_turn", content=[text("b")], usage=usage)]
    seen = []
    p.client = NS(messages=NS(create=lambda **k: (seen.append(k), replies.pop(0))[1]))
    a = p.query("x")
    assert a.text == "ab" and a.usage["output_tokens"] == 4 and "max_uses" not in seen[0]["tools"][0]


def test_choice_is_written_and_the_rest_of_the_config_kept():
    out = con.with_choice(EXAMPLE, {"claude_code": ["opus", "sonnet"], "openrouter": ["x-ai/grok-4.7"]},
                          {"connection": "claude_code", "model": "sonnet"})
    cfg = config_from_dict(yaml.safe_load(out))
    assert [p.id for p in cfg.enabled_providers] == ["claude_code:opus", "claude_code:sonnet", "or:grok-4.7"]
    assert con.current_choice(cfg)["analyst"] == {"connection": "claude_code", "model": "sonnet"}
    before, after = yaml.safe_load(EXAMPLE), yaml.safe_load(out)
    assert {k: v for k, v in before.items() if k != "providers"} == {k: v for k, v in after.items() if k != "providers"}
    assert "# Source types: you, competitor" in out                         # comments elsewhere survive
    assert con.with_choice(out, **con.current_choice(cfg)) == out           # saving again changes nothing


@pytest.mark.parametrize("engines,analyst", [({}, None), ({"nope": ["x"]}, None), ({"codex": ["a b\nkey: 1"]}, None),
                                             ({"codex": ["x"]}, {"connection": "perplexity", "model": "sonar"})])
def test_bad_choices_are_refused(engines, analyst):
    with pytest.raises(ValueError):
        con.with_choice(EXAMPLE, engines, analyst)


def test_first_setup_uses_what_is_connected(monkeypatch, tmp_path):
    def ready(*ids):
        monkeypatch.setattr(con, "all_status", lambda fresh=False: [{"id": t, "ready": t in ids} for t in con.CONNECTIONS])
    path = tmp_path / "config.yaml"
    ready()
    with pytest.raises(ValueError, match="Nothing is connected"):
        con.starting_config(path)
    ready("claude_code")
    c = con.current_choice(config_from_dict(yaml.safe_load(con.starting_config(path))))
    assert c == {"engines": {"claude_code": ["sonnet"]}, "analyst": {"connection": "claude_code", "model": "sonnet"}}
    ready("claude_code", "codex")
    with pytest.raises(ValueError, match="Ask the user which"):             # two accounts: the user decides
        con.starting_config(path)
    con.save_choice(path, {"codex": ["gpt-6-luna"]})                        # chosen before there is a config
    c = con.current_choice(config_from_dict(yaml.safe_load(con.starting_config(path))))
    assert c["engines"] == {"codex": ["gpt-6-luna"]} and c["analyst"]["connection"] == "codex"


def tool(srv, name, **args):
    r = srv.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]
    return r["isError"], r["content"][0]["text"]


def test_mcp_choose_estimate_and_consent(monkeypatch, tmp_path, apps):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE)
    srv = Server(config_path=path)
    err, text = tool(srv, "choose_models", engines={"claude_code": ["opus"], "codex": ["gpt-x"]},
                     analyst={"connection": "claude_code", "model": "sonnet"})
    assert not err, text
    n = len(load_config(path).prompts)
    est = json.loads(tool(srv, "estimate_run")[1])
    assert (est["plan_calls"], est["paid_calls"], est["estimated_cost_usd"]) == (4 * n, 0, 0)
    err, text = tool(srv, "start_run", max_cost=5)                          # dollars are not consent to use the plan
    assert err and f"max_plan_calls={4 * n}" in text
    err, text = tool(srv, "start_run", limit=1, max_plan_calls=4)
    assert not err, text
    srv.job.thread.join(20)
    assert srv.job.status == "finished" and srv.job.done == 2
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    err, text = tool(srv, "start_run", limit=1, models=["openai:gpt-x"], max_plan_calls=99)
    assert err and "max_cost" in text                                       # and plan consent is not a dollar budget


def test_model_page_is_local_and_saves(monkeypatch, tmp_path, apps):
    from aivis.picker import make_server
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE)
    srv, url = make_server(path)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base, token = url.split("?t=")

    def call(where, headers=None, data=None):
        try:
            with urllib.request.urlopen(urllib.request.Request(base + where, headers=headers or {}, data=data), timeout=5) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()
    try:
        assert srv.server_address[0] == "127.0.0.1"
        assert call("")[0] == 403 and call("api/state")[0] == 403 and call("api/save", data=b"{}")[0] == 403
        assert call("api/state", {"X-Token": token, "Host": "evil.example"})[0] == 403
        status, html = call(f"?t={token}")
        assert status == 200 and "__NONCE__" not in html
        monkeypatch.setenv("OPENAI_API_KEY", "sk-very-secret-value")
        status, body = call("api/state", {"X-Token": token})
        assert status == 200 and "very-secret" not in body and len(json.loads(body)["connections"]) == len(con.CONNECTIONS)
        body = json.dumps({"engines": {"claude_code": ["haiku"]}, "analyst": None}).encode()
        assert call("api/save", {"X-Token": token}, body)[0] == 200
        assert [p.model for p in load_config(path).enabled_providers] == ["haiku"]
        assert call("api/save", {"X-Token": token}, b'{"engines": {}}')[0] == 400
    finally:
        srv.shutdown()
        srv.server_close()


def test_expired_openrouter_key_and_dead_login_are_not_ready(monkeypatch, apps):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")

    def refuse(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 401, "expired", {}, None)
    monkeypatch.setattr("urllib.request.urlopen", refuse)
    s = con.status("openrouter", fresh=True)
    assert not s["ready"] and "expired" in s["reason"] and "keys set" in s["fix"]
    assert con.test_login("claude_code") == {"ok": True}
    apps.events["claude"] = [{"type": "result", "is_error": True, "result": "401 OAuth access token has been revoked"}]
    assert "claude auth login" in con.test_login("claude_code")["error"]
    assert cli_provider._status["claude_code"][1]["ready"] is False


def test_codex_model_list_is_loaded_once_and_searched(monkeypatch, apps):
    monkeypatch.setattr(con, "_lists", {})
    apps.events["codex"] = [{"models": [{"slug": "gpt-a", "display_name": "GPT A", "visibility": "list"},
                                        {"slug": "gpt-b", "visibility": "list"}, {"slug": "internal", "visibility": "hide"}]}]
    assert [m["id"] for m in con.list_models("codex")] == ["gpt-a", "gpt-b"]
    assert [m["id"] for m in con.list_models("codex", "B")] == ["gpt-b"] and len(apps.calls) == 1
    assert con.list_models("claude_code", "claude-opus-9")[0]["id"] == "claude-opus-9"


def test_a_run_uses_what_works_and_only_what_was_chosen(monkeypatch, apps):
    ready = {"codex"}
    monkeypatch.setattr(con, "status", lambda t, fresh=False: {"id": t, "name": t, "ready": t in ready, "reason": "expired.", "fix": "fix it"})
    judge = {"connection": "openrouter", "model": "a/b"}
    cfg = config_from_dict(yaml.safe_load(con.with_choice(EXAMPLE, {"openrouter": ["x/y"], "codex": ["gpt-x"]}, judge)))
    got, notes = con.usable(cfg)
    assert [p.type for p in got.enabled_providers] == ["codex"]
    assert got.provider(got.analysis.provider).type == "codex" and "openrouter is skipped" in notes[0]
    only_or = config_from_dict(yaml.safe_load(con.with_choice(EXAMPLE, {"openrouter": ["x/y"]}, judge)))
    with pytest.raises(ValueError, match="also have connected: codex"):     # offered, never used unasked
        con.usable(only_or)
    ready.clear()
    ready.add("openrouter")
    assert con.usable(only_or) == (only_or, [])


def test_reanalysis_needs_an_analyst_not_the_engines(monkeypatch, apps):
    monkeypatch.setattr(con, "status", lambda t, fresh=False: {"id": t, "name": t, "ready": t == "codex", "reason": "r", "fix": "f"})
    cfg = config_from_dict(yaml.safe_load(con.with_choice(EXAMPLE, {"openrouter": ["x/y"]}, {"connection": "codex", "model": "gpt-x"})))
    assert con.usable(cfg, engines_needed=False) == (cfg, [])
