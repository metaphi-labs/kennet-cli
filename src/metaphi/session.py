"""Where the sign-in lives: the session `kennet login` is handed (an access token for accounts' API, good for an hour
and naming its session, and a refresh token that rotates on every use). The two tokens go to the OS keyring (the
Windows Credential Manager, the Secret Service on Linux; the macOS Keychain on request) when it answers, else to
config.json at 0600 beside the rest. What is not secret (the access token's end, and which store holds the tokens) is
kept in config.json under `session`, so every process reads the same place.

macOS keeps them in the file by default: the Keychain asks a person before a program it does not recognise reads an
item, and a kennet updated since it wrote one is such a program, while an agent driving kennet cannot answer.
The keyring is probed once a process with a write, a read and a delete of an entry of its own: a headless Linux with
no Secret Service, a CI runner or a container answers the probe and the file is used. `METAPHI_CREDENTIALS_STORE`
(`file` | `keyring`) decides it outright; a `METAPHI_HOME` of its own (a test, a second profile) keeps its tokens in its
own file, since the keyring is shared by every profile of the account."""

from __future__ import annotations

import contextlib
import os
import secrets
import sys
import time
from typing import Any

from metaphi import config

KEY = "session"
SERVICE = "kennet"
SECRETS = ("access_token", "refresh_token")
FILE, KEYRING = "file", "keyring"
REFRESH_WINDOW_S = 60.0  # an access token this close to its end is refreshed before it is sent

_usable: bool | None = None


class Unreadable(config.Error):
    """The keyring holds the sign-in and did not give it (locked, its daemon gone, access refused)."""


def _usable_keyring() -> bool:
    global _usable
    if _usable is None:
        _usable = _probe()
    return _usable


def _probe() -> bool:
    try:
        import keyring
        from keyring.backends import fail

        backend = keyring.get_keyring()
        if isinstance(backend, fail.Keyring) or getattr(backend, "priority", 0) <= 0:
            return False
        name, value = f"probe-{os.getpid()}", secrets.token_hex(8)
        keyring.set_password(SERVICE, name, value)
        try:
            return keyring.get_password(SERVICE, name) == value
        finally:
            keyring.delete_password(SERVICE, name)
    except Exception:  # noqa: BLE001 - no backend, a locked or absent Secret Service, a sandbox: the file it is
        return False


def _store() -> str:
    chosen = os.environ.get("METAPHI_CREDENTIALS_STORE", "").strip().lower()
    if chosen == FILE or (not chosen and (os.environ.get("METAPHI_HOME") or sys.platform == "darwin")):
        return FILE
    return KEYRING if _usable_keyring() else FILE


def _entry(secret: str) -> str:
    """One entry a token, named by the accounts deployment it is for (Windows takes 2560 bytes an entry)."""
    return f"{config.accounts_url()} {secret}"


def _put(pair: dict[str, Any]) -> None:
    import keyring
    from keyring.errors import PasswordDeleteError

    for k in SECRETS:
        if pair.get(k):
            keyring.set_password(SERVICE, _entry(k), str(pair[k]))
        else:
            with contextlib.suppress(PasswordDeleteError):
                keyring.delete_password(SERVICE, _entry(k))


def signed_in() -> bool:
    """Whether a session is kept here, read without the keyring."""
    return isinstance(config.load().get(KEY), dict)


def held() -> dict[str, Any] | None:
    """The session kept here (`access_token`, `refresh_token`, `expires_at`), or None. Raises `Unreadable` when the
    keyring holds it and cannot be read."""
    kept = config.load().get(KEY)
    if not isinstance(kept, dict):
        return None
    if kept.get("store") == KEYRING:
        try:
            import keyring

            kept = {**kept, **{k: keyring.get_password(SERVICE, _entry(k)) for k in SECRETS}}
        except Exception as e:
            raise Unreadable(f"the keyring did not give the sign-in ({type(e).__name__}); unlock it and retry") from e
    return kept if kept.get("access_token") else None


def keep(answer: dict[str, Any]) -> None:
    """Keep the session a token endpoint answered (`access_token`, `refresh_token`, `expires_in`)."""
    left = answer.get("expires_in")
    pair = {k: answer.get(k) for k in SECRETS}
    store = _store()
    if store == KEYRING:
        try:
            _put(pair)
        except Exception:  # noqa: BLE001 - a keyring that refuses the write: the file, as on a machine with none
            store = FILE
    kept = {
        "expires_at": time.time() + float(left) if left else None,
        "store": store,
        **(pair if store == FILE else {}),
    }
    config.save({**config.load(), KEY: kept})


def forget() -> None:
    """The session is gone from this machine: its record, and its keyring entries."""
    cfg = config.load()
    kept = cfg.pop(KEY, None)
    config.save(cfg)
    if isinstance(kept, dict) and kept.get("store") == KEYRING:
        with contextlib.suppress(Exception):  # a keyring that cannot be reached keeps a token that is revoked
            _put({})
