"""aivis: track how a brand ranks against competitors in AI search engines.

Library use::

    import aivis

    cfg = aivis.load_config("config.yaml")                 # or aivis.config_from_dict({...})
    run_id = aivis.run(cfg, providers=["or"], limit=3)     # keys come from env / *_FILE / keychain
    report = aivis.report(cfg, run_id)                     # same dict the dashboard uses
    print(report["ranking"][0])
"""
from __future__ import annotations

from typing import Any, Optional

__version__ = "3.4.0"

__all__ = ["load_config", "config_from_dict", "run", "report", "__version__"]


def load_config(path=None, env_path=None):
    from .config import load_config as _load
    return _load(path, env_path)


def config_from_dict(raw: dict[str, Any], base_dir: str = "."):
    from .config import config_from_dict as _from
    return _from(raw, base_dir)


def run(cfg, *, providers: Optional[list[str]] = None, limit: Optional[int] = None, repeats: Optional[int] = None,
        analysis: Optional[bool] = None, notes: Optional[str] = None, log=None) -> str:
    """Run every prompt against the selected engines and store the answers. Returns the run id."""
    from .runner import run_tracking
    return run_tracking(cfg, providers=providers, limit=limit, repeats=repeats, sentiment=analysis, notes=notes,
                        log=log or (lambda _line: None))


def report(cfg, run_id: Optional[str] = None, *, providers: Optional[list[str]] = None,
           topics: Optional[list[str]] = None, target: Optional[str] = None) -> dict[str, Any]:
    """Metrics for a run (default: the latest): ranking, gaps, sources, actions, usage, and
    `delta` against the previous run of the same brand."""
    from .reporting import metrics_with_delta
    from .store import Store
    store = Store(cfg.db_path)
    run_id = run_id or store.latest_run_id()
    run_row = store.get_run(run_id) if run_id else None
    if not run_row:
        raise LookupError("no such run")
    return metrics_with_delta(store, run_id, providers=providers, topics=topics, target=target)
