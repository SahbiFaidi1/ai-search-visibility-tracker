"""Where API keys come from, and how to keep them out of logs.

Lookup order for a key named e.g. OPENROUTER_API_KEY:
  1. the environment variable itself            (shell, CI secrets, docker -e, .env loaded at start)
  2. a file named by OPENROUTER_API_KEY_FILE    (Docker / Kubernetes secrets)
  3. the OS keychain, service "aivis"           (macOS Keychain, Windows Credential Manager,
                                                 Secret Service on Linux; needs `pip install keyring`)

Keys are never written to config.yaml, the database, exports or logs. Values are never
returned by the dashboard API or printed by the CLI.
"""
from __future__ import annotations

import os
import re
import stat
import sys
from pathlib import Path
from typing import Iterable, Optional

SERVICE = "aivis"
# Keys saved by this process: name -> (where, value). Lets secret_source report the real store
# even though the value is also placed in os.environ for immediate use.
_SAVED: dict[str, tuple[str, str]] = {}
_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")

# Patterns that look like credentials, redacted even if we do not know the exact value.
_PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9_\-]{16,}"), "[redacted]"),
    (re.compile(r"AIza[0-9A-Za-z_\-]{20,}"), "[redacted]"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{12,}"), r"\1 [redacted]"),
    (re.compile(r"(?i)\b((?:api[_-]?key|access[_-]?token|token|password|secret)=)[^&\s\"']+"), r"\1[redacted]"),
]


def valid_name(name: str) -> bool:
    return bool(_NAME_RE.match(name or ""))


def _keyring():
    try:
        import keyring  # type: ignore
        from keyring.backends import fail  # type: ignore
        if isinstance(keyring.get_keyring(), fail.Keyring):
            return None
        return keyring
    except Exception:
        return None


def keychain_available() -> bool:
    return _keyring() is not None


def _from_file(name: str) -> Optional[str]:
    path = os.environ.get(f"{name}_FILE")
    if not path:
        return None
    try:
        return Path(path).read_text().strip() or None
    except OSError:
        return None


def _from_keychain(name: str) -> Optional[str]:
    kr = _keyring()
    if kr is None:
        return None
    try:
        return kr.get_password(SERVICE, name) or None
    except Exception:
        return None


def get_secret(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    return os.environ.get(name) or _from_file(name) or _from_keychain(name)


def secret_source(name: str, dotenv_path: Optional[Path] = None) -> Optional[str]:
    """Where a key would be read from: env, .env, file, keychain, or None. Never the value."""
    if os.environ.get(name):
        saved = _SAVED.get(name)
        if saved and saved[1] == os.environ[name]:
            return saved[0]
        if dotenv_path and dotenv_path.exists():
            from dotenv import dotenv_values
            if dotenv_values(dotenv_path, interpolate=False).get(name) == os.environ[name]:
                return ".env"
        return "env"
    if _from_file(name):
        return "file"
    if _from_keychain(name):
        return "keychain"
    return None


def shadowed_by_env(name: str, dotenv_path: Optional[Path] = None) -> bool:
    """True if a real environment variable (not .env, not saved by aivis) would override a saved key."""
    return secret_source(name, dotenv_path) == "env"


def set_secret(name: str, value: str, store: str = "auto", dotenv_path: Optional[Path] = None) -> str:
    """Save a key. store = keychain | dotenv | auto (keychain when available). Returns where it went.

    Saving to the keychain removes the same key from .env, because .env is loaded into the
    environment at start and would otherwise keep overriding the new value."""
    if not valid_name(name):
        raise ValueError(f"invalid key name {name!r}: use UPPER_CASE letters, digits and _")
    value = (value or "").strip()
    if not value or "\n" in value:
        raise ValueError("empty or multi-line value")
    if store == "auto":
        store = "keychain" if keychain_available() else "dotenv"
    if store == "keychain":
        kr = _keyring()
        if kr is None:
            raise RuntimeError("No OS keychain available. `pip install keyring`, or use --store dotenv.")
        kr.set_password(SERVICE, name, value)
        _remove_from_dotenv(dotenv_path or Path(".env"), name)
    elif store == "dotenv":
        _write_dotenv(dotenv_path or Path(".env"), name, value)
    else:
        raise ValueError("store must be keychain, dotenv or auto")
    os.environ[name] = value  # usable immediately in this process
    _SAVED[name] = ("keychain" if store == "keychain" else ".env", value)
    return store


def delete_secret(name: str, dotenv_path: Optional[Path] = None) -> list[str]:
    removed = []
    kr = _keyring()
    if kr is not None:
        try:
            if kr.get_password(SERVICE, name):
                kr.delete_password(SERVICE, name)
                removed.append("keychain")
        except Exception:
            pass
    if _remove_from_dotenv(dotenv_path or Path(".env"), name):
        removed.append(".env")
    os.environ.pop(name, None)
    _SAVED.pop(name, None)
    return removed


def _remove_from_dotenv(path: Path, name: str) -> bool:
    if not path.exists():
        return False
    lines = path.read_text().splitlines()
    kept = [l for l in lines if not re.match(rf"^\s*(export\s+)?{re.escape(name)}\s*=", l)]
    if len(kept) == len(lines):
        return False
    _atomic_write(path, "\n".join(kept) + "\n")
    return True


def _write_dotenv(path: Path, name: str, value: str) -> None:
    if re.search(r"[\s#\"'\\$`]", value):
        value = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    lines = path.read_text().splitlines() if path.exists() else []
    pat = re.compile(rf"^\s*(export\s+)?{re.escape(name)}\s*=")
    out, done = [], False
    for line in lines:
        if pat.match(line):
            if not done:
                out.append(f"{name}={value}")
                done = True
            continue
        out.append(line)
    if not done:
        out.append(f"{name}={value}")
    _atomic_write(path, "\n".join(out) + "\n")


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)
    secure_file(path)


def secure_file(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def insecure_permissions(path: Path) -> bool:
    """True if a secrets file is readable by group or others (POSIX only)."""
    if os.name != "posix" or not path.exists():
        return False
    return bool(path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO))


def warn_if_insecure(path: Path) -> None:
    if insecure_permissions(path):
        print(f"warning: {path} is readable by other users. Fix with:  chmod 600 {path}", file=sys.stderr)


# -- redaction -------------------------------------------------------------------------------

def known_values(names: Iterable[str]) -> list[str]:
    vals = []
    for n in names:
        v = get_secret(n)
        if v and len(v) >= 8:
            vals.append(v)
    return sorted(set(vals), key=len, reverse=True)


def redact(text: Optional[str], values: Iterable[str] = ()) -> Optional[str]:
    if not text:
        return text
    for v in values:
        if v:
            text = text.replace(v, "[redacted]")
    for pat, repl in _PATTERNS:
        text = pat.sub(repl, text)
    return text
