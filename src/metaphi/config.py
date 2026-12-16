"""The configuration: config.json under `home()`, and the credentials (`CREDENTIALS`: the organization's keys, the
sign-in's access and refresh tokens) beside it. `load` gives both as one dict and `save` splits them, so no caller
knows where a credential lives.

Where they live is chosen once, when credentials are first written (a sign-in), and config.json records it as
`credentials_store`: `keyring`, the OS keyring, holding them; `file`, config.json itself at 0600. Every later process
reads and writes where it says, and stops with what to do when that store cannot be read; it never moves them. To
move them, sign out and in again: `METAPHI_CREDENTIALS_STORE` (`file` | `keyring` | `auto`, the default) is read only
then. `auto` is the keyring on a Linux terminal with an unlocked Secret Service and the file elsewhere: the macOS
Keychain asks a person before a kennet updated since (an unsigned binary) reads an item, and an agent cannot answer.
A keyring that could ask (a locked collection, which is checked and never unlocked; a backend that is not the Secret
Service on Linux; the Keychain with no one at the terminal) is never read.

Every read and change is made under one lock on the directory (`locked`, `edit`), so two kennet processes never lose
each other's writes, and a sign-in is refreshed by one of them at a time."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from metaphi import __version__

DEFAULT_ACCOUNTS = "https://app.metaphi.ai"
DEFAULT_API = "https://api.metaphi.ai/v1/kennet"
ALLOWED_DOMAIN = "metaphi.ai"
KEY_PREFIX = "mai_sk_"
USER_AGENT = f"kennet/{__version__}"
_LOOPBACK = ("localhost", "127.0.0.1", "::1")


class Error(Exception):
    pass


def _custom_hosts() -> bool:
    return os.environ.get("METAPHI_ALLOW_CUSTOM_HOST") == "1"


def check_url(url: str, what: str) -> str:
    if not isinstance(url, str):
        raise Error(f"{what} is not a URL: {url!r}")
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        raise Error(f"{what} is not a URL: {url!r}") from None
    if not host or parts.username or parts.password:
        raise Error(f"{what} is not a usable URL: {url!r}")
    if _custom_hosts():
        if parts.scheme == "https" or (parts.scheme == "http" and host in _LOOPBACK):
            return url
        raise Error(f"{what} must be https (or http on localhost): {url!r}")
    if parts.scheme != "https":
        raise Error(f"{what} must be https: {url!r}")
    if host != ALLOWED_DOMAIN and not host.endswith("." + ALLOWED_DOMAIN):
        raise Error(f"{what} is not on {ALLOWED_DOMAIN}: {url!r} (set METAPHI_ALLOW_CUSTOM_HOST=1 to allow it)")
    return url


_warned: set[str] = set()


def _endpoint(var: str, default: str) -> str:
    url = os.environ.get(var) or default
    check_url(url, var)
    if url != default and var not in _warned:
        _warned.add(var)
        print(f"kennet: warning: {var} points at {url}, not {default}", file=sys.stderr)
    return url


def accounts_url() -> str:
    return _endpoint("METAPHI_ACCOUNTS", DEFAULT_ACCOUNTS).rstrip("/")


def api_url() -> str:
    return _endpoint("METAPHI_API", DEFAULT_API).rstrip("/")


def home() -> Path:
    return Path(os.environ.get("METAPHI_HOME") or Path.home() / ".config" / "metaphi")


def path() -> Path:
    return home() / "config.json"


def _read_file() -> dict[str, Any]:
    p = path()
    try:
        text = p.read_text()
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise Error(f"cannot read {p}: {e.strerror or e}") from None
    try:
        cfg = json.loads(text)
    except ValueError:
        raise Error(f"{p} is not valid JSON; fix it or delete it and sign in again") from None
    if not isinstance(cfg, dict):
        raise Error(f"{p} does not hold a JSON object; fix it or delete it and sign in again")
    return cfg


CREDENTIALS = ("refresh_token", "access_token", "api_key", "test_api_key")  # the refresh token written first
SERVICE = "kennet"
FILE, KEYRING = "file", "keyring"
STORE = "credentials_store"  # in config.json: where the credentials live


def _tty() -> bool:
    return getattr(sys.stdin, "isatty", lambda: False)()


def _locked_collection() -> bool:
    """Whether the Secret Service's collection is locked, asked without unlocking it (which would open a dialog)."""
    try:
        import secretstorage

        with contextlib.closing(secretstorage.dbus_init()) as bus:
            return secretstorage.get_default_collection(bus).is_locked()
    except Exception:  # noqa: BLE001 - no session bus, no Secret Service: nothing to read without asking
        return True


def _unaskable() -> str | None:
    """Why the keyring cannot be used now without perhaps asking a person; None when it can."""
    try:
        import keyring

        backend = keyring.get_keyring()
    except Exception as e:  # noqa: BLE001 - no backend at all
        return str(e)
    every = getattr(backend, "backends", None) or [backend]
    if getattr(backend, "priority", 0) <= 0:
        return "there is no keyring"
    if sys.platform.startswith("linux"):
        if any(type(b).__module__ != "keyring.backends.SecretService" for b in every):
            return "the keyring is not the Secret Service"
        if _locked_collection():
            return "the keyring is locked"
    elif sys.platform == "darwin" and not _tty():
        return "the macOS Keychain may ask a person, and no one is at this terminal"
    return None


def first_store() -> str:
    """Where a sign-in's credentials go when none are kept yet: `METAPHI_CREDENTIALS_STORE`, or `auto`'s choice. A
    sign-in asks before it opens a session, so a keyring that cannot be read back stops it before any token exists."""
    chosen = os.environ.get("METAPHI_CREDENTIALS_STORE", "").strip().lower() or "auto"
    if chosen == FILE:
        return chosen
    if chosen == KEYRING:
        if why := _unaskable():
            raise Error(f"METAPHI_CREDENTIALS_STORE=keyring, but {why}; unlock it, or use file or auto")
        return chosen
    if chosen != "auto":
        raise Error(f"METAPHI_CREDENTIALS_STORE is {chosen!r}; use file, keyring or auto")
    return KEYRING if sys.platform.startswith("linux") and _tty() and _unaskable() is None else FILE


def _entry(name: str) -> str:
    return f"{accounts_url()} {name}"


def _from_keyring() -> dict[str, str]:
    why = _unaskable()
    try:
        if why is None:
            import keyring

            return {k: v for k in CREDENTIALS if (v := keyring.get_password(SERVICE, _entry(k)))}
    except Exception as e:  # noqa: BLE001 - a backend that refused: said, never read as signed out
        why = str(e) or type(e).__name__
    raise Error(
        f"kennet's sign-in is in the keyring, which cannot be read now ({why}); unlock it, or run kennet at a "
        f"terminal, and retry, or `kennet logout` there. With no keyring to come back to, delete {path()} and sign "
        "in with "
        "METAPHI_CREDENTIALS_STORE=file; the sign-in it held lapses on the server with its refresh token"
    )


def _put(held: dict[str, str]) -> None:
    import keyring
    from keyring.errors import PasswordDeleteError

    for k in CREDENTIALS:
        if held.get(k):
            keyring.set_password(SERVICE, _entry(k), held[k])
        else:
            with contextlib.suppress(PasswordDeleteError):
                keyring.delete_password(SERVICE, _entry(k))


def load() -> dict[str, Any]:
    """config.json with the credentials from where it says they live. A bearer from before sessions (`token`) is
    renamed the access token, in place."""
    cfg = _read_file()
    if "token" in cfg:
        with locked():
            cfg = _read_file()
            if "token" in cfg:
                cfg.setdefault("access_token", cfg.pop("token"))
                _write_file(cfg)
    if cfg.pop(STORE, None) == KEYRING:
        cfg.update(_from_keyring())
    return cfg


_lock = threading.RLock()  # one thread at a time holds the flock below
_fd: int | None = None
_local = threading.local()


def editing() -> bool:
    """Whether this thread is inside `edit()`, where nothing may call the network but a refresh."""
    return getattr(_local, "editing", False)


@contextlib.contextmanager
def locked() -> Iterator[None]:
    """The directory's lock, held across processes (flock) and threads; re-entrant within one thread."""
    global _fd
    with _lock:
        if _fd is not None:
            yield
            return
        try:
            _fd = os.open(_dir() / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as e:
            raise Error(
                f"cannot write {home()} ({e.strerror or e}); set METAPHI_HOME to a directory kennet may write"
            ) from None
        try:
            with contextlib.suppress(ImportError):  # Windows: no flock; the thread lock is all there is
                import fcntl

                fcntl.flock(_fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(_fd)
            _fd = None


@contextlib.contextmanager
def edit() -> Iterator[dict[str, Any]]:
    """Read, change and write the configuration as one step under the lock; nothing is written if the read failed."""
    with locked():
        cfg = load()
        was, _local.editing = editing(), True
        try:
            yield cfg
        finally:
            _local.editing = was
        save(cfg)


def _dir() -> Path:
    d = home()
    if not d.is_dir():
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    elif os.name == "posix" and d.stat().st_mode & 0o077:
        print(f"kennet: warning: {d} is readable by others; run `chmod 700 {d}`", file=sys.stderr)
    return d


def _write_file(cfg: dict[str, Any]) -> None:
    d = _dir()
    tmp = d / f".config.json.{secrets.token_hex(8)}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(cfg, indent=2) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path())
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def save(cfg: dict[str, Any]) -> None:
    """Write the configuration, its credentials where config.json says they live, or, with none kept yet, where
    `first_store` chooses. With no credential left, it names no store again."""
    cfg = {k: v for k, v in cfg.items() if k != STORE}
    held = {k: str(cfg.pop(k)) for k in CREDENTIALS if cfg.get(k)}
    for k in CREDENTIALS:
        cfg.pop(k, None)
    with locked():
        kept = _read_file()
        where = kept.get(STORE) or (FILE if any(k in kept for k in (*CREDENTIALS, "token")) else None)
        if where is None and held:
            where = first_store()
        if where == KEYRING:
            _put(held)
        else:
            cfg.update(held)
        if held:
            cfg[STORE] = where
        _write_file(cfg)


def api_key(flag: str | None = None, test: bool = False) -> str | None:
    return flag or os.environ.get("METAPHI_API_KEY") or load().get("test_api_key" if test else "api_key")
