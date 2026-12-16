"""The configuration: config.json under `home()`, and the credentials beside it. The credentials (the organization's
keys, the sign-in's access and refresh tokens: `CREDENTIALS`) go to the OS keyring (the Secret Service on Linux, the
Windows Credential Manager; the macOS Keychain on request) when one answers without asking anyone, else into
config.json at 0600 with the rest; config.json then says `"store": "keyring"` and holds no credential. `load` gives
both as one dict and `save` splits them, so no caller knows where a credential lives.

The keyring is never allowed to ask a person: an agent driving kennet cannot answer. So macOS keeps the file by default
(the Keychain asks before a program it does not recognise, a kennet updated since, reads an item), and on Linux a
locked collection, or a stdin that is no terminal, means the file; the collection is asked whether it is locked,
never unlocked. `METAPHI_CREDENTIALS_STORE` (`file` | `keyring`) decides it outright, and `file` never touches the
keyring; a `METAPHI_HOME` of its own (a test, a second profile) keeps its own file.

Every change is made under one lock on the directory (`locked`, `edit`), so two kennet processes never lose each
other's writes, and a sign-in is refreshed by one of them at a time."""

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


CREDENTIALS = ("api_key", "test_api_key", "access_token", "refresh_token")
SERVICE = "kennet"
FILE, KEYRING = "file", "keyring"
_held: dict[str, str] | None = None  # what the keyring gave this process, until the next lock or write
_usable: bool | None = None
_warned_keyring = False


def _chosen() -> str:
    return os.environ.get("METAPHI_CREDENTIALS_STORE", "").strip().lower()


def _linux() -> bool:
    return sys.platform.startswith("linux")


def _locked_collection() -> bool:
    """Whether the Secret Service's collection is locked, asked without unlocking it (which would open a dialog)."""
    if not _linux():
        return False
    try:
        import secretstorage

        with contextlib.closing(secretstorage.dbus_init()) as bus:
            return secretstorage.get_default_collection(bus).is_locked()
    except Exception:  # noqa: BLE001 - no session bus, no Secret Service: nothing to read without asking
        return True


def _probe() -> bool:
    try:
        import keyring
        from keyring.backends import fail

        backend = keyring.get_keyring()
        if isinstance(backend, fail.Keyring) or getattr(backend, "priority", 0) <= 0 or _locked_collection():
            return False
        name, value = f"probe-{os.getpid()}", secrets.token_hex(8)
        keyring.set_password(SERVICE, name, value)
        try:
            return keyring.get_password(SERVICE, name) == value
        finally:
            keyring.delete_password(SERVICE, name)
    except Exception:  # noqa: BLE001 - no backend, an absent Secret Service, a sandbox: the file it is
        return False


def store() -> str:
    """Where credentials written now go: `KEYRING` or `FILE`."""
    global _usable
    chosen = _chosen()
    if chosen == FILE:
        return FILE
    tty = getattr(sys.stdin, "isatty", lambda: False)()
    if chosen != KEYRING and (os.environ.get("METAPHI_HOME") or sys.platform == "darwin" or (_linux() and not tty)):
        return FILE
    if _usable is None:
        _usable = _probe()
    return KEYRING if _usable else FILE


def _entry(name: str) -> str:
    return f"{accounts_url()} {name}"


def _from_keyring() -> dict[str, str]:
    global _held, _warned_keyring
    if _held is None:
        try:
            if _chosen() == FILE or _locked_collection():
                raise PermissionError("locked, or METAPHI_CREDENTIALS_STORE=file")
            import keyring

            _held = {k: v for k in CREDENTIALS if (v := keyring.get_password(SERVICE, _entry(k)))}
        except Exception as e:  # noqa: BLE001 - read as signed out, and said once: never a dialog, never a crash
            if not _warned_keyring:
                _warned_keyring = True
                print(f"kennet: warning: the keyring did not give the saved sign-in ({e}); signed out", file=sys.stderr)
            return {}
    return _held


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
    """config.json with the credentials wherever they live. Credentials still in the file where a keyring now answers
    move there, once."""
    cfg = _read_file()
    if cfg.pop("store", None) == KEYRING:
        return {**cfg, **_from_keyring()}
    if any(k in cfg for k in CREDENTIALS) and _chosen() != FILE and store() == KEYRING:
        save(cfg)
    return cfg


_thread_lock = threading.RLock()
_depth = 0


@contextlib.contextmanager
def locked() -> Iterator[None]:
    """The directory's lock, held across processes (flock) and threads; re-entrant within one."""
    global _depth, _held
    with _thread_lock:
        fd = None
        if _depth == 0:
            fd = os.open(_dir() / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
            with contextlib.suppress(ImportError):  # Windows: no flock; one process at a time is the user's
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX)
            _held = None  # what another process wrote is read again
        _depth += 1
        try:
            yield
        finally:
            _depth -= 1
            if fd is not None:
                os.close(fd)


@contextlib.contextmanager
def edit() -> Iterator[dict[str, Any]]:
    """Read, change and write the configuration as one step under the lock."""
    with locked():
        cfg = load()
        yield cfg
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
    """Write the configuration, its credentials to the keyring when one answers (`store`), else into the file."""
    global _held
    cfg = {k: v for k, v in cfg.items() if k != "store"}
    held = {k: str(cfg.pop(k)) for k in CREDENTIALS if cfg.get(k)}
    for k in CREDENTIALS:
        cfg.pop(k, None)
    with locked():
        if store() == KEYRING:
            try:
                _put(held)
                cfg["store"], _held = KEYRING, held
            except Exception:  # noqa: BLE001 - a keyring that refuses the write: the file, as on a machine with none
                cfg.update(held)
        else:
            cfg.update(held)
        _write_file(cfg)


def api_key(flag: str | None = None, test: bool = False) -> str | None:
    return flag or os.environ.get("METAPHI_API_KEY") or load().get("test_api_key" if test else "api_key")
