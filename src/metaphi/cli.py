from __future__ import annotations

import argparse
import contextlib
import datetime
import getpass
import json
import os
import re
import shlex
import shutil
import signal
import sys
import tempfile
import time
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import IO, Any

import httpx

from metaphi import __version__, accounts, agents, config, errors, palette, skill, update

FAILED, AUTH, LATER, UPGRADE, NEEDS_PERSON = 1, 3, 4, 5, 6
# kennet codeval: an owner or admin must open CodeVal for the organization; the owner says yes to Harwell
PERSON_MUST_ACT = frozenset(["codeval_not_open", "harwell_consent"])


def status(error: errors.MetaphiError) -> int:
    if error.code == "upgrade_required":
        return UPGRADE
    if error.code in errors.QUOTA:
        return FAILED
    if error.type in errors.AUTH_TYPES:
        return AUTH
    if error.code in PERSON_MUST_ACT:
        return NEEDS_PERSON
    return LATER if error.retryable or error.type == "rate_limit_error" else FAILED


def _read_key() -> str:
    if sys.stdin is not None and not sys.stdin.isatty():
        return sys.stdin.readline().strip()
    return getpass.getpass("Organization key (mai_sk_...): ").strip()


def _out(a: argparse.Namespace, result: dict, *lines: str) -> None:
    print(json.dumps(result, indent=2) if getattr(a, "json", False) else "\n".join(x for x in lines if x))


def _progress(a: argparse.Namespace):
    return (lambda s: print(s, file=sys.stderr)) if getattr(a, "json", False) else print


def _invitation_line(i: dict) -> str:
    return (
        f"{i.get('org_name') or i['org']} has invited you to join it"
        + (f" as {i['role']}" if i.get("role") else "")
        + (f", until {_when(i['expires'])}" if i.get("expires") else "")
        + "."
        + (f" ({i['id']})" if i.get("id") else "")
    )


CODEVAL_SCOPE = "kennet:codeval:write"
TWIN_SCOPE = "kennet:twin"


def _signed_in(a: argparse.Namespace, got: dict, joined: dict | None = None) -> None:
    cfg = config.load()
    said = f"You joined {joined['org']}" + (f" as {joined['role']}." if joined.get("role") else ".") if joined else ""
    if cfg.get("test_api_key") and CODEVAL_SCOPE in (got.get("scopes") or []) and TWIN_SCOPE not in got["scopes"]:
        _out(
            a,
            {
                "email": got.get("email"),
                "org": got.get("org"),
                "keys": True,
                **({"joined": joined} if joined else {}),
                "next_step": "kennet codeval <path>",
            },
            said,
            f"Signed in as {got.get('email')}.",
            f"Ready for {got.get('org')}: its keys are saved on this machine.",
            "Next: kennet codeval <path>",
        )
        return
    if cfg.get("test_api_key"):
        _out(
            a,
            {
                "email": got.get("email"),
                "org": got.get("org"),
                "keys": True,
                **({"joined": joined} if joined else {}),
                "next_step": "kennet twin <file> --test",
            },
            said,
            f"Signed in as {got.get('email')}.",
            f"Ready for {got.get('org')}: its live key and test key are saved on this machine.",
            "Next: kennet twin <file>   (--test for a free test run)",
            ""
            if agents.skill_installed()
            else "Working through a coding agent? `kennet agents install` teaches it this CLI.",
        )
        return
    why = got.get("no_api_key") or "the server sent none"
    e = accounts.no_key({**got, "no_api_key": why}, again=False, fresh=accounts.invited(got))
    reason = e.context.get("reason")
    if not a.json:
        lines = [said, f"Signed in as {got.get('email')}."]
        if reason not in ("invitation_pending", "removed"):
            lines += [
                f"No key was saved: {why}.",
                "`kennet login` saves the keys once that changes, with no second sign-in.",
            ]
        print("\n".join(x for x in lines if x))
    e.context = {
        "email": got.get("email"),
        "org": got.get("org"),
        "keys": False,
        **e.context,
        **({"joined": joined} if joined else {}),
    }
    raise e


def cmd_login(a: argparse.Namespace) -> None:
    key = _read_key() if a.with_api_key else None
    if a.with_api_key:
        if not key or not key.startswith(config.KEY_PREFIX):
            raise accounts.Error(f"that is not an organization key ({config.KEY_PREFIX}...)")
        cfg = config.load()
        cfg["api_key"] = key
        cfg.pop("api_key_from", None)
        config.save(cfg)
        _out(a, {"keys": True}, "key saved on this machine")
        return
    if a.wait is not None:
        return _login_wait(a)
    if not config.load().get("step_up") and (got := accounts.pickup()) is not None:
        _signed_in(a, got)
        return
    _signed_in(
        a, accounts.login(say=_progress(a), wait_s=None if _interactive() else 100.0, device=True if a.device else None)
    )


def _login_wait(a: argparse.Namespace) -> None:
    """`kennet login --wait N`: finish the device sign-in a command started (or start one), waiting up to N seconds.
    Exit 4 while it is still waiting, 3 when it was denied or expired."""
    if a.wait < 0:
        raise errors.MetaphiError("--wait takes seconds, 0 or more", code="bad_wait")
    started = accounts.pending()
    if started is None:
        started = accounts.device_start()
        config.save({**config.load(), accounts.PENDING: started})
        _progress(a)(f"To sign in, open {started['url']} and enter the code {started['user_code']}")
    try:
        got = accounts.device_poll(started, a.wait, now=True)
    except accounts.Error:
        accounts._forget_pending()
        raise
    if got is None:
        e = errors.MetaphiError(
            f"still waiting for the approval at {started['url']} (code {started['user_code']})",
            code="sign_in_pending",
            retryable=True,
            next_step=f"kennet login --wait {a.wait:g} --json",
        )
        e.context = {"sign_in": accounts.shown(started)}
        raise e
    accounts._forget_pending()
    cfg = config.load()
    then = started.get("then") or "kennet whoami"
    _out(
        a,
        {
            "email": got.get("email"),
            "org": cfg.get("org") or got.get("org"),
            "org_name": got.get("org_name"),
            "scopes": cfg.get("scopes") or got.get("scopes") or [],
            "next_step": then,
        },
        f"Signed in as {got.get('email')}.",
        f"Next: {then}",
    )


def cmd_mnda(a: argparse.Namespace) -> None:
    sign = a.verb == "sign"
    got = accounts.mnda(sign=sign)
    status, url = got["status"], got.get("url")
    if sign and status == "pending" and url and not a.json and not a.no_browser and _interactive():
        accounts.webbrowser.open(url)
    got["next_step"] = "kennet mnda sign" if status == "none" else None
    lines = {
        "signed": [
            f"The mutual NDA between {got['org']} and Metaphi AI is signed"
            + (f" ({got['signed_at'][:10]})." if got.get("signed_at") else ".")
        ],
        "pending": [
            f"The mutual NDA with Metaphi AI is ready to sign: {url}",
            "It is signed in the browser (DocuSign); Metaphi AI countersigns.",
        ],
        "none": [f"{got['org']} has no mutual NDA with Metaphi AI.", "Next: kennet mnda sign"],
    }[status]
    _out(a, got, *lines)


def cmd_logout(a: argparse.Namespace) -> None:
    accounts.logout()
    print("Signed out.")


def _hint(key: str | None) -> str | None:
    return f"…{key[-4:]}" if key else None


def _key_status(key: str | None, source: str) -> tuple[dict | None, errors.MetaphiError | None]:
    if not key:
        return None, None
    from metaphi.twin import check

    e = check(key)
    if e is not None and e.code in errors.NO_ACCESS and check(key, "/codeval/access") is None:
        e = None
    return {"source": source, "hint": _hint(key), "status": "ok" if e is None else e.code or "error"}, e


def _invitations(cfg: dict, orgs: list) -> list[dict]:
    try:
        return accounts.invitations()
    except config.Error:
        held = accounts.invited(cfg)
        return [held] if held and not accounts.expired(held) and not orgs else []


def cmd_whoami(a: argparse.Namespace) -> None:
    cfg = config.load()
    env = os.environ.get("METAPHI_API_KEY")
    key = env or cfg.get("api_key")
    if not cfg.get("token") and not key:
        raise accounts.need("not signed in; run `kennet login`", "not_signed_in", "kennet login")
    orgs, credit, left = [], {}, {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        asked = (
            pool.submit(_key_status, key, "METAPHI_API_KEY" if env else "saved"),
            pool.submit(_key_status, cfg.get("test_api_key"), "saved"),
        )
        if cfg.get("token"):
            orgs = accounts.orgs()
            with contextlib.suppress(config.Error):
                credit = {o["id"]: o for o in accounts.org_credits()}
            for o in orgs:
                with contextlib.suppress(config.Error):
                    left[o["id"]] = accounts.available(o["id"])
        (live, refused), (test, _) = asked[0].result(), asked[1].result()
    gone = refused is not None and refused.code in errors.KEY_GONE
    invitations = _invitations(cfg, orgs) if cfg.get("token") else []
    invitation = invitations[0] if invitations and (live is None or refused is not None) else None
    cfg = {k: v for k, v in cfg.items() if k != "invitation"}
    if invitation is not None:
        if gone:
            live, refused = None, None
    elif gone and cfg.get("token") and not env:
        refused.message = (
            "this machine's key was replaced by a sign-in elsewhere; run `kennet login`"
            if orgs
            else "this machine's key no longer works and you're not in an organization; run `kennet login` to see why"
        )
    got = {
        "email": cfg.get("email") if cfg.get("token") else None,
        "org": cfg.get("org") if cfg.get("token") else None,
        "organizations": [
            {
                "id": o["id"],
                "role": o.get("role"),
                "grants": o.get("grants") or [],
                **({"access": o["access"]} if o.get("access") else {}),
                **({k: left[o["id"]].get(k) for k in ("available_usd", "bound", "resets")} if o["id"] in left else {}),
                **(
                    {"credits_usd": credit[o["id"]]["credits_usd"], "can_buy": bool(credit[o["id"]].get("can_buy"))}
                    if o["id"] in credit
                    else {}
                ),
            }
            for o in orgs
        ],
        "key": live,
        "test_key": test,
        **({"invitations": invitations} if invitations else {}),
    }
    lines = [f"person: {got['email'] or 'not signed in (a saved key only)'}"]
    if got["org"] and got["org"] not in [o["id"] for o in got["organizations"]]:
        lines.append(f"org:    {got['org']}")
    for o in got["organizations"]:
        waits = o.get("access") == "pending"
        lines.append(
            f"org:    {o['id']} ({o['role']}) "
            + ("waits for Metaphi AI to approve it" if waits else f"holds {', '.join(o['grants']) or 'nothing yet'}")
        )
        if "bound" in o:
            lines.append(f"you:    {_left(o)}")
        if "credits_usd" in o:
            lines.append(f"balance: {_money(o['credits_usd'])}")
    lines += [f"invite: {_invitation_line(i)}" for i in invitations]
    said = {"ok": "works"}
    lines.append(
        f"key:    {live['hint']} ({live['source']}): {said.get(live['status'], live['status'])}"
        if live
        else "key:    none"
        + (
            ""
            if invitation or cfg.get("no_api_key_code") == "removed"
            else f" ({cfg.get('no_api_key') or 'run `kennet login`'})"
        )
    )
    if test:
        lines.append(f"test:   {test['hint']}: {said.get(test['status'], test['status'])}")
    if live and refused is None:
        _out(a, got, *lines)
        return
    if not a.json:
        print("\n".join(lines))
    error = refused or accounts.no_key(cfg, fresh=invitation)
    error.context = {**error.context, **got}
    raise error


def _left(o: dict) -> str:
    if o["available_usd"] is None:
        return "no limit"
    if o["bound"] == "balance":
        return f"{_money(o['available_usd'])} left (org balance)"
    day = datetime.date.fromisoformat(o["resets"])
    whose = "your" if o["bound"] == "limit" else "org"
    return f"{_money(o['available_usd'])} left ({whose} monthly limit, resets {day:%b} {day.day})"


def _seconds(said: str) -> float:
    try:
        got = float(said)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{said!r} is not a number of seconds") from None
    if got <= 0:
        raise argparse.ArgumentTypeError("a number of seconds above zero")
    return got


def cmd_twin(a: argparse.Namespace) -> None:
    from metaphi.twin import consistency_key, twin

    say = _progress(a)
    key = uuid.uuid4().hex

    def run() -> dict:
        return twin(
            Path(a.file),
            Path(a.output) if a.output else None,
            None,
            consistency_key(a.key, Path(a.key_file) if a.key_file else None),
            a.confidential,
            say=say,
            deadline_s=a.timeout,
            test=a.test,
            idempotency_key=key,
            detach=a.no_wait,
            out_dir=Path(a.out) if a.out else None,
        )

    try:
        try:
            got = run()
        except errors.BillingError as e:
            if e.code not in errors.CREDIT_EXHAUSTED or a.json or not _interactive() or not _refill(e):
                raise
            got = run()
    except errors.MetaphiError as e:
        if e.code in errors.QUOTA:
            e.next_step = _live(a)
            e.message = f"its free test run is used; run it live: {e.next_step}"
        raise
    if a.json:
        print(json.dumps(got, indent=2))


CODEVAL_WAIT = "kennet login --wait 300 --json"


def _codeval_line(a: argparse.Namespace, *more: str) -> str:
    """The command that goes on from where this one stopped: the same paths and command, with --json."""
    words = ["kennet", "codeval", *(a.paths or ["."]), "--json", *more]
    return shlex.join(words) + (f" -- {shlex.quote(a.run_command)}" if a.run_command else "")


def _codeval_signin(a: argparse.Namespace, say: Callable[[str], None], stream: IO[str]) -> None:
    """Make sure this machine holds keys with kennet:codeval:write; if not, sign in by device code. The keys a
    sign-in gives hold what the organization holds; without CodeVal they are refused after sign-in. At a terminal:
    open the browser (unless --no-browser), print the address and code, and wait. Anywhere else, or with --json:
    start the code (or reuse one still pending) and stop at once, exit 3, with what an agent relays and the command
    that waits for the approval."""
    from metaphi import codeval

    try:
        codeval.key_ready()
        return
    except accounts.Error as e:
        if e.code not in ("not_signed_in", "no_api_key", *errors.NO_ACCESS, *errors.KEY_GONE):
            raise
    except errors.MetaphiError as e:
        if e.code != "codeval_not_open":
            raise
        with contextlib.suppress(accounts.Error):  # opened since? the keys this sign-in holds now, with no browser
            accounts.pickup()
        codeval.key_ready()
        return
    if accounts.pickup() is not None:
        with contextlib.suppress(accounts.Error):
            codeval.key_ready()
            return
    if a.json or not _interactive():
        got, started = accounts.pending_login(0.0, _codeval_line(a))
        if got is None:
            sign_in = accounts.shown(started)
            e = accounts.need(
                f"sign in to send: open {sign_in['verification_uri']} and enter the code {sign_in['user_code']}",
                "sign_in_required",
                CODEVAL_WAIT,
            )
            e.context = {"sign_in": sign_in, "sends": codeval.DOCS}
            raise e
    elif not a.no_browser and not accounts.headless():
        # a browser on this machine: sign in there and come back here, with no code to type (RFC 8252)
        accounts.login(say=say, device=False)
        codeval.key_ready()
        return
    else:
        started = accounts.pending()
        if started is None:
            started = accounts.device_start()
            config.save({**config.load(), accounts.PENDING: started})
        say("")
        code = palette.paint(started["user_code"], "accent", stream, bold=True)
        say(f"To send, sign in at {started['url']} with code {code}")
        left = max(1, round((float(started["expires_at"]) - time.time()) / 60))
        if not a.no_browser and accounts.webbrowser.open(started["page"]):
            say(f"(opened in your browser; expires in {left} minutes)")
        else:
            say(f"(expires in {left} minutes)")
        say("Waiting for you to approve in the browser\u2026")
        try:
            got = accounts.device_poll(started)
        finally:
            accounts._forget_pending()
    if got is None:
        raise accounts.need(f"The code expired. {accounts.AGAIN}", "login_expired", _codeval_line(a))
    codeval.key_ready()


def _signed_line(stream: IO[str]) -> str:
    cfg = config.load()
    org = cfg.get("org") or "your organization"
    named = cfg.get("org_name")
    return palette.paint("\u2713", "ok", stream) + f" {cfg.get('email') or 'Signed in'} \u00b7 {named or org}"


_PATH = re.compile(r" \((/[^)]*)\)")


def _codeval_say(say: Callable[[str], None], stream: IO[str]) -> Callable[[str], None]:
    if not palette.on(stream):
        return say

    def styled(line: str) -> None:
        if line[:1].isspace():
            return say(palette.paint(line, "dim", stream))
        line = _PATH.sub(lambda m: " " + palette.paint(f"({m.group(1)})", "dim", stream), line)
        mark = {"\u2713": "ok", "\u2717": "no"}.get(line[:1])
        say(palette.paint(line[0], mark, stream) + line[1:] if mark else line)

    return styled


def _batch_line(name: str, nxt: dict[str, Any]) -> str:
    parts = [
        f"{n} {what}{'s' if n != 1 else ''}"
        for n, what in (
            (len(nxt["commits"]), "commit"),
            (len(nxt["mutants"]), "mutant"),
            (len(nxt["blobs"]), "file id"),
        )
        if n
    ]
    work = (["the latest commit"] if nxt["tip"] else []) + parts
    hours = codebase_hours(float(nxt["hours_left"]))
    return (
        f"{name}: batch {nxt['batch']}: building and testing "
        + (", ".join(work) or "nothing")
        + f" \u00b7 {hours} left"
    )


def codebase_hours(h: float) -> str:
    from metaphi.codebase_checks import about

    return about(h * 3600).removeprefix("about ")


# The one thing the owner is told of the outcome, accepted or declined alike: Metaphi AI follows up by email.
RECEIVED = "We have received your data profile. Please expect to hear back within 48 hours."


def _received(a: argparse.Namespace) -> str:
    return " as a test run." if a.test else ". " + RECEIVED


IN_USE = frozenset(["key_mismatch", "profile_mismatch", "superseded", "batch_answered"])


def _codeval_state(run: str, got: dict[str, Any]) -> dict[str, Any]:
    """A run's state from GET, in the terms a filing answers in."""
    if got.get("state") == "declined":
        return {"run": run, "decision": "decline"}
    return {"run": run, **({"done": True} if got.get("state") == "done" else {"next": got.get("next")})}


def _outlive_terminal() -> None:
    """Go on when the terminal closes: on hangup, output goes nowhere and the run finishes."""
    if not hasattr(signal, "SIGHUP"):
        return

    def hung(_signum: int, _frame: object) -> None:
        quiet = os.open(os.devnull, os.O_WRONLY)
        os.dup2(quiet, sys.stdout.fileno())
        os.dup2(quiet, sys.stderr.fileno())

    signal.signal(signal.SIGHUP, hung)


class Stopped(KeyboardInterrupt):
    """SIGINT or SIGTERM: the run ends what it is running and puts its containers and networks away first."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


@contextlib.contextmanager
def _stoppable():
    """SIGINT and SIGTERM stop the run: every command running ends, no unit after it starts, and the cleanup runs to
    its end (a second signal is ignored while it does)."""
    from metaphi import codebase_checks

    def stopped(signum: int, _frame: object) -> None:
        codebase_checks.STOP.set()
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, signal.SIG_IGN)
        raise Stopped(signum)

    codebase_checks.STOP.clear()
    before = {s: signal.signal(s, stopped) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)


def _given_key(given: str) -> str:
    """A repository as its run record is keyed: its URL, or its clone's absolute path."""
    from metaphi import codeval

    return given if codeval.is_url(given) else str(Path(given).expanduser().resolve())


def _clock() -> str:
    return time.strftime("%H:%M")


def _in_flight(home: Path) -> tuple[dict[str, Any], list[str]]:
    """Where a run in flight stands, from its own records on this machine: the row --json prints, and the lines."""
    from metaphi import codeval_runs

    job, st = codeval_runs.job(home), codeval_runs.status(home)
    name = job.get("name") or home.name
    row = {
        "name": name,
        "run": st.get("run"),
        "state": "measuring",
        "batch": st.get("batch"),
        "hours_left": st.get("hours_left"),
        "last": st.get("last"),
        "log": job.get("log"),
    }
    parts = [f"batch {st['batch']}"] if st.get("batch") else []
    if isinstance(st.get("hours_left"), (int, float)):
        parts.append(f"{codebase_hours(float(st['hours_left']))} of build and test time left")
    where = "in another terminal" if job.get("how") == "here" else "in the background"
    line = f"{name}: measuring {where}" + (f", {', '.join(parts)}" if parts else "")
    if st.get("last"):
        line += f"; last: {st['last']}"
    lines = [line + "."]
    if job.get("log"):
        lines.append(f"  Log: {job['log']}")
    lines.append(f"  Stop: {shlex.join(['kennet', 'codeval', 'stop', job.get('given') or '.'])}")
    return row, lines


def _codeval_stop(a: argparse.Namespace) -> int | None:
    """`kennet codeval stop [<path> ...]`: stop the runs measuring these repositories, and remove their jobs and
    whatever containers and networks they made."""
    from metaphi import codeval, codeval_runs, codeval_service

    say = _progress(a)
    keys = {_given_key(g) for g in codeval.repositories(a.paths or ["."])}
    stopped = []
    for home in codeval_runs.running():
        job = codeval_runs.job(home)
        if job.get("given") not in keys:
            continue
        name = job.get("name") or home.name
        say(f"Stopping {name}…")
        codeval_service.stop(home)
        say(f"Stopped {name}; its containers and networks are removed. `kennet codeval` goes on where it stopped.")
        stopped.append({"name": name, "state": "stopped"})
    if not stopped:
        say("Nothing is measuring " + " ".join(a.paths or ["."]) + ".")
    if a.json:
        print(json.dumps({"repos": stopped}, indent=2))
    return None


def cmd_codeval(a: argparse.Namespace) -> int | None:
    from metaphi import codeval, codeval_runs, codeval_view

    if a.stop:
        return _codeval_stop(a)
    codeval.test_key = a.test
    say = _progress(a)
    stream = sys.stderr if a.json else sys.stdout
    paths = codeval.repositories(a.paths or ["."])
    if not a.background:
        flying = {codeval_runs.job(h).get("given"): h for h in codeval_runs.running()}
        keys = [_given_key(g) for g in paths]
        if keys and all(k in flying for k in keys):  # in flight already: where each stands, and nothing more
            if _live_view(a, stream):
                codeval_view.watch([flying[k] for k in keys], stream)
                return None
            rows = []
            for k in keys:
                row, lines = _in_flight(flying[k])
                rows.append(row)
                for line in lines:
                    say(palette.paint(line, "dim", stream) if line[:1].isspace() else line)
            if a.json:
                print(json.dumps({"org": config.load().get("org"), "repos": rows}, indent=2))
            return None
    update.current_for(sys.argv[1:], say)
    say = codeval.say = _codeval_say(say, stream)
    codeval.stream = stream
    _codeval_signin(a, say, stream)
    say(_signed_line(stream))
    org = config.load().get("org") or "your organization"
    out: list[dict[str, Any]] = []
    watching: list[Path] = []
    _outlive_terminal()
    with _stoppable(), tempfile.TemporaryDirectory(prefix="kennet-clone-") as scratch:
        for local in codeval.opened(paths, Path(scratch), say):
            held = codeval_runs.hold(local.home)
            if held is None:
                if a.background:  # another process measures this clone: this job has nothing to do
                    continue
                row, lines = _in_flight(local.home)
                out.append(row)
                for line in lines:
                    say(line)
                continue
            try:
                _codeval_one(a, local, held, say, stream, org, out, watching)
            finally:
                held.close()
    if not out and not a.background:
        raise errors.MetaphiError("no repository to read: give full git clones or git URLs", code="no_repository")
    if a.json:
        print(json.dumps({"org": org, "repos": out}, indent=2))
    elif watching:
        codeval_view.watch(watching, stream)
    return None


def _live_view(a: argparse.Namespace, stream: IO[str]) -> bool:
    return not a.json and stream.isatty() and os.environ.get("TERM") != "dumb"


def _mainframe(a: argparse.Namespace, local: Any) -> str | None:
    """A COBOL codebase runs on Harwell, on the owner's yes: `not_approved` on a no, or None to go on. One that does
    not hold what it needs to run fails here, before anything is sent."""
    from metaphi import codeval

    held = codeval.mainframe(local.path)
    if held is None:
        return None
    if held["missing"]:
        raise errors.MetaphiError(f"{local.name}: {held['missing']}", code="codebase_not_eligible")
    if a.harwell:
        return None
    if a.json or not _interactive():
        raise errors.MetaphiError(codeval.HARWELL_ASK, code="harwell_consent", next_step=_codeval_line(a, "--harwell"))
    return None if input(codeval.HARWELL_ASK + " ").strip().lower() in ("y", "yes") else "not_approved"


def _codeval_one(
    a: argparse.Namespace,
    local: Any,
    held: IO[str],
    say: Callable[[str], None],
    stream: IO[str],
    org: str,
    out: list[dict[str, Any]],
    watching: list[Path],
) -> None:
    """One repository, under its clone's run lock: file or go on with its run; then measure it here (--wait, and the
    background job itself), or start the job that measures it in the background and return."""
    from metaphi import codeval, codeval_runs, codeval_service

    given = _given_key(local.given)
    codeval_runs.keep_job(local.home, given=given, name=local.name, pid=os.getpid())
    if not a.background:
        codeval_runs.keep_job(local.home, how="here", log=None)

    def afresh(local: codeval.Local, why: str) -> dict[str, Any] | None:
        """Measure afresh in place of a measurement this clone cannot go on with; None where the server allows no
        more restarts, and the measurement it holds goes on."""
        try:
            return codeval.restart(local, why)
        except errors.MetaphiError as e:
            if e.code != "restart_limit":
                raise
            say(
                f"{local.name}: Metaphi AI holds a measurement of it already, which goes on. "
                "You can close this terminal."
            )
            return None

    def filed(local: codeval.Local) -> dict[str, Any] | None:
        """File the profile; where another machine or clone holds the run, measure afresh instead."""
        try:
            got = codeval.send_filed(local)
        except errors.MetaphiError as e:
            if e.code not in IN_USE:
                raise
            return afresh(local, "in_use")
        codeval_runs.keep_run(local.home, run=got["run"], tip=local.tip, measure=got.get("measure"))
        codeval_runs.keep_status(local.home, last=f"profile sent at {_clock()}")
        return got

    try:
        kept = codeval_runs.run_state(local.home)
        got = None
        staged = codeval.pending_restart(local)
        if kept.get("restart") == "pending" and staged is None:
            codeval_runs.keep_run(local.home, restart=None)
        if a.restart or staged:
            got = codeval.restart(local, "asked" if a.restart else "pending", at="HEAD" if a.restart else staged)
        elif kept.get("run"):
            try:
                goes_on = codeval.resumed(local)
            except errors.MetaphiError as e:
                if e.code != "profile_gone":
                    raise
                got = afresh(local, e.code)
            else:
                if goes_on:
                    state = codeval.get_run(kept["run"])
                    if state.get("state") not in ("done", "declined"):
                        say(f"{local.name}: going on with {kept['run']}")
                    if state.get("measure") != kept.get("measure"):
                        # the server's live measure is not the one this clone filed for: file the kept profile
                        # again; the server answers the live measure when it is this profile's, else a refusal
                        got = filed(local)
                    else:
                        got = _codeval_state(kept["run"], state)
        if got is None:
            if (held_back := _mainframe(a, local)) is not None:
                out.append({"name": local.name, "state": held_back})
                return
            say(f"Reading {local.name}…")
            got = filed(local)
        if got is None:
            codeval_runs.keep_status(local.home, state="held")
            return
        run = got["run"]
        row = {"name": local.name, "run": run, "sent": str(local.home / "sent")}
        codeval_runs.keep_status(local.home, state="measuring", run=run, error=None)
        if isinstance(got.get("next"), dict) and not a.wait:
            held.close()  # the job takes the lock itself
            codeval_service.start(local.home, given, local.name, a.run_command, say, a.test)
            say(palette.paint("\u2713", "ok", stream) + f" Sent {local.name} ({run})" + _received(a))
            if _live_view(a, stream):
                watching.append(local.home)
            else:
                say("Measuring goes on in the background for a few hours; `kennet codeval` shows progress.")
            out.append({**row, "state": "measuring", "log": str(codeval_service.log(local.home))})
            return
        got, ended = _codeval_measure(a, local, got, row, say, afresh)
    except Stopped:
        if a.background and not (local.home / codeval_runs.STOPPING).exists():
            # the machine shuts down or the user logs out: the job goes on at the next start
            codeval_runs.keep_status(local.home, state="paused", last=f"paused at {_clock()}")
        else:
            codeval_runs.keep_status(local.home, state="stopped", last=f"stopped at {_clock()}")
            say(
                f"Stopped {local.name}; its containers and networks are removed. "
                "`kennet codeval` goes on where it stopped."
            )
        raise
    except BaseException as e:
        codeval_runs.keep_status(local.home, state="failed", error=str(e) or type(e).__name__)
        codeval_service.remove(local.home, own=bool(a.background))
        raise
    if got is None:
        state = "held"
    else:
        # a decline ends the run here and is said as any other end: the owner hears the outcome from Metaphi AI
        if got.get("decision") != "decline" and not got.get("done") and not ended:
            raise errors.APIError(
                "the service answered with neither instructions nor done", code="unavailable", retryable=True
            )
        say(palette.paint("\u2713", "ok", stream) + f" Sent {local.name} ({run})" + _received(a))
        state = "done" if got.get("done") or got.get("decision") == "decline" else "sent"
    codeval_runs.keep_status(local.home, state=state, last=f"{state} at {_clock()}")
    out.append({**row, "state": state})
    (local.home / codeval_runs.JOB).unlink(missing_ok=True)
    codeval_service.remove(local.home, own=bool(a.background))


_AWAKE: list[int] = []


def _codeval_measure(
    a: argparse.Namespace,
    local: Any,
    got: dict[str, Any],
    row: dict[str, Any],
    say: Callable[[str], None],
    afresh: Callable[[Any, str], dict[str, Any] | None],
) -> tuple[dict[str, Any] | None, bool]:
    """Measure batch by batch, here, until the server is done; answers its last word and whether the run ended on
    this machine's environment."""
    from metaphi import codeval, codeval_runs

    run = row["run"]
    bench, ended, restarted = None, False, False
    try:
        while isinstance(got.get("next"), dict):
            if not _AWAKE and codeval_runs.awake(os.getpid()):
                _AWAKE.append(os.getpid())
            bench = bench or codeval.Bench(local, a.run_command, say)
            nxt = got["next"]
            budget = max(float(codeval_runs.status(local.home).get("budget_h") or 0), float(nxt["hours_left"]))
            codeval_runs.keep_status(
                local.home,
                name=local.name,
                batch=nxt["batch"],
                hours_left=nxt["hours_left"],
                budget_h=budget,
                batch_at=time.time(),
                asked={
                    "tip": bool(nxt["tip"]),
                    "commits": list(nxt["commits"]),
                    "edits": [[m["file"], m["op"], m["nth"]] for m in nxt["mutants"]],
                },
            )
            say(_batch_line(local.name, nxt))
            results = codeval.measured(local, bench, nxt, say)
            try:
                got, _path = codeval.send_results(local, run, results)
            except errors.MetaphiError as e:
                if e.code not in IN_USE or restarted:
                    raise
                bench.close()
                bench, restarted = None, True
                if (got := afresh(local, "in_use")) is None:
                    break
                run = row["run"] = got["run"]
                codeval_runs.keep_status(local.home, run=run)
                continue
            codeval_runs.keep_status(local.home, last=f"batch {nxt['batch']} sent at {_clock()}")
            got.setdefault("run", run)
            if got.get("done") and codeval.too_slow(results):
                say(
                    f"{local.name}: the latest commit's build and tests took longer than the "
                    f"{float(nxt['run_minutes']):g}-minute limit, so Metaphi AI ended the run"
                )
            elif line := codeval.environment(local, results):
                say(line)
                ended = True
                break
    finally:
        if bench is not None:
            bench.close()
    return got, ended


def _live(a: argparse.Namespace) -> str:
    words = ["kennet", "twin", a.file]
    for flag, value in (("-o", a.output), ("--out", a.out), ("--key-file", a.key_file)):
        if value:
            words += [flag, value]
    for name in a.confidential or []:
        words += ["--confidential", name]
    if a.no_wait:
        words.append("--no-wait")
    if a.timeout:
        words += ["--timeout", f"{a.timeout:g}"]
    return shlex.join(words)


def _when(at: object) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at)) if isinstance(at, (int, float)) else "-"


def _line(t: dict) -> str:
    return f"{t['id']}  {t['status']:<9}  {_when(t.get('created'))}  {t.get('filename') or ''}".rstrip()


def cmd_twins_list(a: argparse.Namespace) -> None:
    from metaphi.twin import recent

    got = recent(a.limit, test=a.test)
    _out(a, {"data": got}, *([_line(t) for t in got] or ["no twins yet: kennet twin <file>"]))


def cmd_twins_get(a: argparse.Namespace) -> None:
    from metaphi.twin import ENDED, back, get

    t = get(a.id, test=a.test)
    error = t.get("error") if isinstance(t.get("error"), dict) else {}
    _out(
        a,
        t,
        _line(t),
        *([f"error: {error.get('message')} (code: {error.get('code')})"] if error else []),
        *([] if t["status"] in ENDED and t["status"] != "completed" else [f"Next: {back(a.id, a.test)}"]),
    )


def cmd_twins_wait(a: argparse.Namespace) -> None:
    from metaphi.twin import wait

    got = wait(
        a.id,
        Path(a.output) if a.output else None,
        say=_progress(a),
        deadline_s=a.timeout,
        test=a.test,
        out_dir=Path(a.out) if a.out else None,
    )
    if a.json:
        print(json.dumps(got, indent=2))


def _size(n: object) -> str:
    n = float(n) if isinstance(n, (int, float)) else 0.0
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.1f} MB" if n >= 1e5 else f"{n / 1e3:.1f} kB"


def _delivery_line(d: dict) -> str:
    return (
        f"{d['id']}  {d.get('delivered') or '-'}  {d['task_count']} tasks  {d['image_count']} images  "
        f"{_size(d.get('bytes'))}" + (f"  (newer: {d['newer']})" if d.get("newer") else "")
    )


def cmd_delivery_list(a: argparse.Namespace) -> None:
    from metaphi import delivery

    got = delivery.held()
    _out(
        a,
        {"data": got},
        *([_delivery_line(d) for d in got] or ["your organization holds no deliveries yet"]),
        *([f"Next: kennet delivery show {got[0]['id']}"] if got else []),
    )


def _most(tasks: list, field: str) -> object:
    held = [t[field] for t in tasks if isinstance(t.get(field), (int, float))]
    return f"{max(held):g}" if held else "?"


def _tally(tasks: list, field: str) -> str:
    seen: dict[str, int] = {}
    for t in tasks:
        if t.get(field):
            seen[t[field]] = seen.get(t[field], 0) + 1
    return ", ".join(f"{k} {n}" for k, n in sorted(seen.items(), key=lambda kv: -kv[1]))


def _newest(versions: list[str]) -> str:
    return max(versions, key=lambda v: [int(x) for x in re.findall(r"\d+", v)])


def _needs(tasks: list) -> list[str]:
    docker = [t["docker"] for t in tasks if isinstance(t.get("docker"), dict)]
    said = []
    for part, name in (("engine", "Docker Engine"), ("compose", "Docker Compose")):
        least = [x[part] for x in docker if x.get(part)]
        if least:
            said.append(f"{name} {_newest(least)} or later")
    if any(t.get("network_mode") == "no-network" for t in tasks):
        said.append("Harbor's no-network mode, which pulls its own alpine and gogost/gost images")
    return [f"  needs     {'; '.join(said)}"] if said else []


def cmd_delivery_show(a: argparse.Namespace) -> None:
    from metaphi import delivery

    d = delivery.show(a.id)
    tasks = d["tasks"]
    kinds = "; ".join(x for x in (_tally(tasks, "category"), _tally(tasks, "difficulty")) if x)
    lines = [
        f"{d['id']}  delivered {d.get('delivered') or '-'}",
        f"  tasks     {d['task_count']}" + (f"  ({kinds})" if kinds else ""),
        f"  images    {d['image_count']}, each pinned by digest, in {d.get('registry') or '-'}"
        + (f"; {_size(d['image_bytes'])} to pull" if d.get("image_bytes") else "")
        + (f", for {', '.join(d['platforms'])}" if d.get("platforms") else ""),
        f"  download  {_size(d.get('bytes'))}",
        (
            f"  a run     up to {_most(tasks, 'cpus')} CPUs, {_most(tasks, 'memory_mb')} MB memory, "
            f"{_most(tasks, 'storage_mb')} MB disk; the agent up to {_most(tasks, 'agent_timeout_s')} s, "
            f"grading up to {_most(tasks, 'verifier_timeout_s')} s"
        ),
        *_needs(tasks),
        *([f"  newer     {d['newer']}  (kennet delivery diff {d['id']} {d['newer']})"] if d.get("newer") else []),
    ]
    if a.tasks:
        lines += [
            f"  {t['name']}  {t['tree'][7:19]}  {len(t['images'])} images  {_most([t], 'cpus')} CPUs  "
            f"{_most([t], 'memory_mb')} MB  {_most([t], 'agent_timeout_s')} s"
            for t in tasks
        ]
    _out(a, d, *lines, f"Next: kennet delivery pull {d['id']}")


def cmd_delivery_pull(a: argparse.Namespace) -> None:
    from metaphi import delivery

    got = delivery.pull(a.id, Path(a.to) if a.to else None, dry_run=a.dry_run, say=_progress(a))
    got["next_step"] = (
        f"kennet delivery pull {got['id']} --to {got['dir']}" if a.dry_run else f"kennet delivery verify {got['dir']}"
    )
    n = len(got["fetched"])
    said = (
        f"{got['id']} would fetch {n} of {got['tasks']} tasks into {got['dir']}; {got['unchanged']} are there already"
        if a.dry_run
        else f"{got['id']} is at {got['dir']}: {got['tasks']} tasks ({n} fetched, {got['unchanged']} already there), "
        f"{_size(got['bytes'])} downloaded"
    )
    _out(
        a,
        got,
        said,
        *([] if a.dry_run else [f"Lock: {got['lock']}"]),
        *([f"Newer: {got['newer']} is out  (kennet delivery diff {got['id']} {got['newer']})"] if got["newer"] else []),
        f"Next: {got['next_step']}",
    )


def cmd_delivery_verify(a: argparse.Namespace) -> int:
    from metaphi import delivery

    got = delivery.verify(Path(a.dir))
    lines = []
    for t in got["differ"]:
        lines.append(
            f"{t['state']:<8} {t['name']}"
            + (": a file's mode differs; its bytes are as delivered" if t["modes_only"] else "")
        )
        lines += [
            f"  {f['state']:<8} {f['path']}"
            + "".join(f"  {said} {f[k][:12]}" for k, said in (("delivered", "delivered"), ("here", "here")) if f.get(k))
            for f in t["files"]
        ]
    lines += [f"added    {name}  (not in the delivery)" for name in got["added"]]
    lines += [f"{got['sums']:<8} SHA256SUMS"] if got["sums"] != "as_delivered" else []
    lines.append(f"{got['id']}: {got['as_delivered']} of {got['tasks']} tasks as delivered")
    _out(a, got, *lines, *([f"Next: {got['next_step']}"] if got["next_step"] else []))
    return 0 if got["ok"] else FAILED


def _until(at: object) -> str:
    return time.strftime("%H:%M", time.localtime(at)) if isinstance(at, (int, float)) else "?"


def cmd_registry_login(a: argparse.Namespace) -> None:
    from metaphi import delivery

    got = delivery.registry_login(a.client)
    got["next_step"] = "kennet delivery list"
    _out(
        a,
        got,
        f"{got['client']} is signed in to {got['server']} until {_until(got['expires_at'])} (one hour).",
        f"Your images: {got['repository']}/<image>@sha256:...  as each delivery's lock names them",
        "Run this again when a pull is refused; nothing here is a stored key.",
    )


def cmd_registry_token(a: argparse.Namespace) -> None:
    from metaphi import delivery

    got = delivery.registry_token()
    _out(a, got, got["token"])


def cmd_delivery_diff(a: argparse.Namespace) -> None:
    from metaphi import delivery

    got = delivery.diff(a.a, a.b)
    lines = [f"added    {n}" for n in got["added"]] + [f"removed  {n}" for n in got["removed"]]
    for t in got["changed"]:
        what = (
            "grading changed: earlier scores on it do not carry over" if t["grading_changed"] else "grading unchanged"
        )
        lines.append(
            f"changed  {t['name']}  ({what}; {len(t['files'])} files"
            + (", images" if t["images_changed"] else "")
            + ")"
        )
    lines.append(
        f"{got['from']} -> {got['to']}: {len(got['added'])} added, {len(got['removed'])} removed, "
        f"{len(got['changed'])} changed ({len(got['grading_changed'])} in their grading), "
        f"{got['unchanged']} unchanged"
    )
    _out(a, got, *lines, f"Next: kennet delivery pull {got['to']}")


def _usd(value: str) -> float:
    try:
        usd = round(float(value), 2)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an amount: {value!r}") from None
    if not 1 <= usd <= 10000:
        raise argparse.ArgumentTypeError("an amount is between 1 and 10000 dollars")
    return usd


def _interactive() -> bool:
    return all(s is not None and s.isatty() for s in (sys.stdin, sys.stdout))


def _credit_url(e: errors.MetaphiError) -> str:
    try:
        return config.check_url(e.action_url, "the add-credit page")
    except config.Error:
        return f"{config.accounts_url()}/console?add=credit"


def _buy(o: dict, usd: float, open_browser: bool = True) -> None:
    got = accounts.buy(o["id"], usd, open_browser=open_browser)
    print(f"Paid. {o['id']}: balance {_money(got['credits_usd'])}")


def _top_up(o: dict) -> bool:
    while True:
        try:
            said = input("Add credit now? Amount in $ [100]: ").strip().lstrip("$").lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return False
        if said in ("n", "no"):
            return False
        try:
            usd = _usd("100" if said in ("", "y", "yes") else said)
        except argparse.ArgumentTypeError as e:
            print(e)
            continue
        _buy(o, usd)
        return True


def _refill(e: errors.MetaphiError) -> bool:
    try:
        o = accounts.credit_of(None)
    except Exception:  # noqa: BLE001
        return False
    if o["credits_usd"] > 0:
        return False
    if not o.get("can_buy"):
        e.advice = f"An owner or billing member of {o['id']} has to add credit: {_credit_url(e)}"
        return False
    print(f"{o['id']} is out of credit.")
    return _top_up(o)


APPROVAL = "Metaphi AI approves new organizations; you're emailed when it's done, then run `kennet login`"


def cmd_org_create(a: argparse.Namespace) -> None:
    made = accounts.create_org(a.name)
    ready = made.get("access") == "active"
    message = str(made.get("message") or (f"{made['id']} is made and you own it." if ready else APPROVAL))
    step = made.get("next_step", "kennet login" if ready else None)
    step = step if isinstance(step, str) and step else None
    got = accounts.pickup() if step == "kennet login" else None
    if got and str(got.get("api_key") or "").startswith(config.KEY_PREFIX):
        held = got.get("scopes") or []
        message = f"{made.get('name') or made['id']} is made and you own it; its keys are saved on this machine." + (
            " Metaphi AI approves the rest of what it asked for; you're emailed when it's done."
            if made.get("access") == "pending"
            else ""
        )
        step = "kennet codeval <path>" if CODEVAL_SCOPE in held and TWIN_SCOPE not in held else "kennet whoami"
    _out(
        a,
        {
            "id": made["id"],
            "name": made.get("name"),
            "role": made.get("role"),
            "access": made.get("access"),
            "message": message,
            "next_step": step,
        },
        message,
        f"Next: {step}" if step else "",
    )


def cmd_org_join(a: argparse.Namespace) -> None:
    joined = _stepped_up(a, lambda: accounts.join(a.org))
    got = accounts.pickup()
    if got is None:
        raise accounts.need(
            f"you joined {joined['org']}; your sign-in has ended, so its keys did not come",
            "not_signed_in",
            "kennet login",
        )
    _signed_in(a, got, joined)


def _my_org(a: argparse.Namespace) -> str:
    if a.org:
        return a.org
    theirs = accounts.orgs()
    if not theirs:
        raise accounts.need("you are in no organization", "no_organization", "kennet org create")
    return theirs[0]["id"]


def cmd_org_domain(a: argparse.Namespace) -> None:
    org = _my_org(a)
    verb = getattr(a, "domain_verb", None)
    if verb is None:
        got = accounts.domains(org)
        rows = [("DOMAIN", "STATUS", "PROVEN BY")] + [
            (d["domain"], d["status"], str(d.get("method") or "-")) for d in got
        ]
        _out(a, {"data": got}, *(_rows(rows) if got else ["no domains"]))
        return
    if verb == "add":
        got = _stepped_up(a, lambda: accounts.add_domain(org, a.domain))
        if got["status"] == "pending":
            _out(
                a,
                got,
                "Add this TXT record to your DNS:",
                f"  {got['record']}  {got['value']}",
                f"Next: kennet org domain verify {got['domain']}",
            )
        else:
            _out(a, got, f"{got['domain']} is yours already")
        return
    got = _stepped_up(a, lambda: accounts.verify_domain(org, a.domain))
    _out(a, got, f"{got['domain']} is verified: anyone who signs in at it now joins {org}")


def cmd_org_request(a: argparse.Namespace) -> None:
    org = _my_org(a)
    if not a.scope:
        got = accounts.access_requests(org)
        rows = [("REQUEST", "STATUS", "ASKED", "SCOPES", "GRANTED", "WHY")] + [
            (
                r["id"],
                r["status"],
                _when(r.get("asked")),
                ",".join(r.get("scopes") or []),
                ",".join(r.get("granted") or []) or "-",
                str(r.get("decision_reason") or "-"),
            )
            for r in got
        ]
        _out(a, {"data": got}, *(_rows(rows) if got else ["no requests"]))
        return
    got = accounts.ask_access(org, a.scope, a.reason)
    _out(a, got, f"{org} asked for {', '.join(got.get('scopes') or a.scope)}; you are mailed when Metaphi AI decides")


def _stepped_up(a: argparse.Namespace, change):
    try:
        return change()
    except accounts.Error as e:
        if e.code != "step_up_required" or a.json or not _interactive():
            raise
        try:
            said = input(f"{e.message}\nSign in again now? [Y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            raise e from None
        if said not in ("", "y", "yes"):
            raise
        accounts.login()
        return change()


def _members(o: dict) -> tuple[list[dict], list[dict]]:
    held = o.get("members") or {}
    members = sorted(
        ({"email": m, "role": r} for m, r in held.items()),
        key=lambda m: (accounts.ROLES.index(m["role"]) if m["role"] in accounts.ROLES else 9, m["email"]),
    )
    invitations = [{k: i.get(k) for k in ("id", "email", "role", "expires")} for i in o.get("invitations") or []]
    return members, invitations


def _member_lines(members: list[dict], invitations: list[dict]) -> list[str]:
    width = max([len(m["email"]) for m in members + invitations] or [0])
    return [f"  {m['email']:<{width}}  {m['role']}" for m in members] + [
        f"  {i['email']:<{width}}  {i['role']}  invited, until {_when(i.get('expires'))}" for i in invitations
    ]


def cmd_org_members(a: argparse.Namespace) -> None:
    o = accounts.managed(a.org)
    members, invitations = _members(o)
    _out(
        a,
        {"org": o["id"], "role": o.get("role"), "members": members, "invitations": invitations},
        f"{o['id']} (you: {o.get('role')})",
        *_member_lines(members, invitations),
    )


def cmd_org_members_set(a: argparse.Namespace) -> None:
    o = accounts.managed(a.org)
    email = a.email.strip().lower()
    try:
        got = _stepped_up(a, lambda: accounts.set_member(o["id"], email, a.role))
    except accounts.Error as e:
        if getattr(e, "status", None) != 503:
            raise
        raise accounts.Error(
            f"the invitation to {email} could not be mailed; invite them on the keys page: "
            f"{config.accounts_url()}/keys",
            code="mail_unavailable",
        ) from None
    members, _ = _members(got)
    result = {"org": o["id"], "email": email, "role": a.role}
    invited = got.get("invited") if isinstance(got.get("invited"), dict) else {}
    if email in invited and email not in (got.get("members") or {}):
        _out(
            a,
            {**result, "status": "invited", "invitation": got.get("id"), "members": members},
            f"invitation mailed to {email}; they accept it signed in as that address",
        )
        return
    _out(a, {**result, "status": "member", "members": members}, f"{email} is {a.role} of {o['id']}")


def cmd_org_members_remove(a: argparse.Namespace) -> None:
    o = accounts.managed(a.org)
    email = a.email.strip().lower()
    got = _stepped_up(a, lambda: accounts.remove_member(o["id"], email))
    members, _ = _members(got)
    uninvited = "invited" in got
    _out(
        a,
        {"org": o["id"], "email": email, "status": "uninvited" if uninvited else "removed", "members": members},
        f"{email}'s invitation to {o['id']} is taken back" if uninvited else f"{email} is no longer in {o['id']}",
    )


KEY_NAME_MAX = 64


def _key_name(said: str) -> str:
    name = said.strip()
    if not 0 < len(name) <= KEY_NAME_MAX:
        raise argparse.ArgumentTypeError(f"a key is named, in at most {KEY_NAME_MAX} characters")
    return name


def _key(k: dict) -> dict:
    return {
        f: k.get(f)
        for f in (
            "id",
            "name",
            "hint",
            "scopes",
            "livemode",
            "owner",
            "created_by",
            "created",
            "last_used",
            "revoked",
            "revoked_by",
        )
    }


def _rows(rows: list[tuple]) -> list[str]:
    width = [max(len(r[i]) for r in rows) for i in range(len(rows[0]) - 1)]
    return ["  ".join(c.ljust(w) for c, w in zip(r, width)) + "  " + r[-1] for r in rows]


def _key_lines(held: list[dict]) -> list[str]:
    rows = [("NAME", "ID", "KEY", "MODE", "SCOPES", "CREATED", "LAST USED", "BY")] + [
        (
            k["name"],
            k["id"],
            k["hint"],
            "live" if k["livemode"] else "test",
            ",".join(k["scopes"] or []) or "-",
            _when(k["created"]),
            _when(k["last_used"]) if k["last_used"] else "never",
            ("terminal " if k["owner"] == "cli" else "")
            + str(k["created_by"] or "-")
            + (f"  revoked {_when(k['revoked'])}" if k["revoked"] else ""),
        )
        for k in held
    ]
    return _rows(rows)


def _org_keys(a: argparse.Namespace) -> tuple[dict, list[dict]]:
    o = accounts.managed(a.org, "keys")
    return o, [_key(k) for k in o.get("keys") or [] if isinstance(k, dict)]


def cmd_keys_list(a: argparse.Namespace) -> None:
    o, held = _org_keys(a)
    shown = held if a.all else [k for k in held if not k["revoked"]]
    _out(
        a,
        {"org": o["id"], "keys": shown},
        *(_key_lines(shown) if shown else [f"{o['id']} holds no {'' if a.all else 'live '}keys"]),
        "" if shown else "Next: kennet keys create <name>",
    )


def _no_keys_yet(o: dict) -> accounts.Error:
    if o.get("access") == "pending":
        return accounts.Error(
            f"{o['id']} waits for Metaphi AI to approve it; keys can be made once it is (you're emailed)",
            code="awaiting_approval",
        )
    return accounts.Error(f"{o['id']} holds no access a key could carry yet; ask Metaphi AI for it", code="no_access")


def _secret_goes(a: argparse.Namespace) -> str:
    if a.json:
        if a.show_secret:
            return "shown"
        e = accounts.Error(
            "--json never carries the key unless --show-secret says to; nothing was made",
            code="secret_destination_required",
        )
        e.next_step = f"kennet keys create {shlex.quote(a.name)} | gh secret set METAPHI_API_KEY"
        e.advice = "pipe it into your secret store, as the next step does, with no --json"
        raise e
    return "shown" if sys.stdout.isatty() else "piped"


def cmd_keys_create(a: argparse.Namespace) -> None:
    goes = _secret_goes(a)
    o, held = _org_keys(a)
    grants = list(o.get("grants") or [])
    if not grants:
        raise _no_keys_yet(o)
    scopes = sorted(set(a.scope)) if a.scope else grants
    if beyond := [x for x in scopes if x not in grants]:
        raise accounts.Error(
            f"{o['id']} does not hold {', '.join(beyond)}; it holds {', '.join(grants)}", code="scope_not_held"
        )
    if taken := next((k for k in held if k["name"] == a.name and not k["revoked"]), None):
        e = accounts.Error(f"{o['id']} has a live key named {a.name!r} already ({taken['id']})", code="name_taken")
        e.advice = f"pick another name, or revoke that one first: kennet keys revoke {taken['id']}"
        raise e
    try:
        made = _stepped_up(a, lambda: accounts.create_key(o["id"], a.name, scopes, a.test))
    except accounts.Error as e:
        if getattr(e, "status", None) != 409:
            raise
        e.code, e.next_step = "too_many_keys", "kennet keys list"
        e.advice = "revoke a key the organization no longer uses (kennet keys revoke <name>), then create this one"
        raise
    if not a.json:
        print(made["key"])
    got = {"org": o["id"], **_key(made)}
    said = (
        f"Created {'test' if a.test else 'live'} key {made.get('name') or a.name} ({made.get('id') or '?'}, "
        f"{made.get('hint') or '?'}) for {o['id']}: {', '.join(made.get('scopes') or scopes)}"
    )
    print(said, file=sys.stderr)
    if a.json:
        print(
            json.dumps({**got, "key": made["key"], "warning": "shown once: Metaphi AI keeps only its hash"}, indent=2)
        )
    print(
        "It is not shown again; Metaphi AI keeps only its hash." + (" Store it now." if goes == "shown" else ""),
        file=sys.stderr,
    )


def _target(held: list[dict], said: str) -> dict:
    by_id = next((k for k in held if k["id"] == said), None)
    named = [k for k in held if k["name"] == said and not k["revoked"] and k is not by_id]
    if by_id is not None and not named:
        return by_id
    if by_id is not None:
        e = accounts.Error(
            f"{said!r} is the id of {by_id['name']} and the name of {named[0]['id']}; name one by the other's id",
            code="ambiguous_key",
        )
        e.next_step = "kennet keys list"
        raise e
    if len(named) == 1:
        return named[0]
    if named:
        e = accounts.Error(
            f"{len(named)} live keys are named {said!r} ({', '.join(k['id'] for k in named)}); name one by its id",
            code="ambiguous_key",
        )
        e.next_step = f"kennet keys revoke {named[0]['id']}"
        raise e
    e = accounts.Error(f"no live key named or with the id {said!r}", code="no_key")
    e.next_step = "kennet keys list"
    raise e


def cmd_keys_revoke(a: argparse.Namespace) -> None:
    o, held = _org_keys(a)
    k = _target(held, a.key)
    what = f"{k['name']} ({k['id']}, {k['hint']})"
    if k["revoked"]:
        _out(
            a, {"org": o["id"], **k, "status": "already_revoked"}, f"{what} was revoked already, {_when(k['revoked'])}"
        )
        return
    if not a.yes:
        if a.json or not _interactive():
            e = accounts.Error(
                f"revoking {what} stops everything that uses it; confirm with --yes", code="confirmation_required"
            )
            e.next_step = shlex.join(
                ["kennet", "keys", "revoke", k["id"], "--yes"]
                + (["--org", a.org] if a.org else [])
                + (["--json"] if a.json else [])
            )
            raise e
        try:
            sure = input(f"Revoke {what} of {o['id']}? Anything using it stops working. [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            sure = ""
        if sure not in ("y", "yes"):
            print("Nothing revoked.")
            return
    gone = _key(_stepped_up(a, lambda: accounts.revoke_key(o["id"], k["id"])))
    _out(
        a,
        {"org": o["id"], **gone, "status": "revoked"},
        f"Revoked {what}: it stops working within a minute.",
        "That was a terminal's key: `kennet login` there hands it new ones." if k["owner"] == "cli" else "",
    )


def cmd_credits(a: argparse.Namespace) -> None:
    o = accounts.credit_of(a.org)
    out = o["credits_usd"] <= 0
    _out(
        a,
        {
            "org": o["id"],
            "credits_usd": o["credits_usd"],
            "can_buy": bool(o.get("can_buy")),
            **({"next_step": "kennet credits buy"} if out and o.get("can_buy") else {}),
        },
        f"{o['id']}: balance {_money(o['credits_usd'])}",
        *(
            [
                "Runs are refused until credit is added"
                + (": `kennet credits buy`." if o.get("can_buy") else "; ask an owner or billing member to add it.")
            ]
            if out
            else []
        ),
    )


def _spend_lines(got: dict) -> list[str]:
    lines = [f"{got.get('email') or 'you'}, {got['month']}: {_money(got.get('usd'))} spent"]
    lines += [
        f"  cap {c['product']} ({c['subject']}): {_money(c['spent'])} of {_money(c['usd'])}"
        + (f", {_money(c['authorized'])} held by running work" if c.get("authorized") else "")
        for c in got.get("caps") or []
    ]
    for title, head, rows in (
        (
            "Models",
            ("ROUTE", "MODEL", "CALLS", "SPENT"),
            [
                (m["route"], str(m.get("model") or "-"), str(m["calls"]), _money(m["usd"]))
                for m in got.get("models") or []
            ],
        ),
        (
            "Compute",
            ("SUPPLIER/DEVICE", "SANDBOXES", "SPENT"),
            [(c["route"].split("/", 1)[-1], str(c["sandboxes"]), _money(c["usd"])) for c in got.get("compute") or []],
        ),
        ("Runs", ("RUN", "SPENT"), [(r["job"], _money(r["usd"])) for r in got.get("runs") or []]),
    ):
        if rows:
            lines += ["", title, *_rows([head, *rows])]
    if got.get("unattributed_usd"):
        lines.append(f"Under no run: {_money(got['unattributed_usd'])}")
    return lines


def cmd_spend(a: argparse.Namespace) -> None:
    got = accounts.my_spend(a.month, a.org)
    _out(a, got, *_spend_lines(got))


def _month(said: str) -> str:
    said = said.strip()
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", said):
        raise argparse.ArgumentTypeError(f"{said!r} is not a month (YYYY-MM)")
    return said


def cmd_credits_buy(a: argparse.Namespace) -> None:
    o = accounts.credit_of(a.org)
    if not o.get("can_buy"):
        raise accounts.Error(f"only an owner or billing member of {o['id']} can buy its credit")
    _buy(o, a.amount, open_browser=not a.no_browser)


def _money(usd: object) -> str:
    if not isinstance(usd, (int, float)):
        return "-"
    return f"{'-' if usd < 0 else ''}${abs(usd):,.2f}"


def _played(a: argparse.Namespace) -> int:
    from metaphi import runs

    boards, plays = [], []
    for run_id in a.run_id:
        events, since = [], 0
        while True:
            got = runs.read(a.repo, run_id, since, a.trial, 0, a.test)
            events += got["data"]
            since = got["next_since"]
            if not got.get("has_more"):
                break
        boards.append(runs.Board(run_id))
        plays.append(runs.replay(events, a.speed))
    colour, drawn, began = not os.environ.get("NO_COLOR"), 0, time.monotonic()
    print("\x1b[?25l", end="", flush=True)
    try:
        while True:
            elapsed = time.monotonic() - began
            nows = []
            for board, play in zip(boards, plays):
                due, at = play(elapsed)
                for e in due:
                    board.add(e)
                nows.append(at)
            lines = runs.screen(boards, nows, shutil.get_terminal_size(), colour)
            print((f"\x1b[{drawn}F\x1b[J" if drawn else "") + "\n".join(lines), flush=True)
            drawn = len(lines)
            if all(b.done for b in boards):
                break
            time.sleep(0.1)
    finally:
        print("\x1b[?25h", end="", flush=True)
    return 0


def cmd_tail(a: argparse.Namespace) -> int:
    from metaphi import runs

    if a.speed:
        return _played(a)
    boards = [runs.Board(r) for r in a.run_id]
    sinces, heard = [a.since] * len(boards), time.monotonic()
    live = sys.stdout.isatty() and not a.plain and not a.json
    colour = live and not os.environ.get("NO_COLOR")
    drawn = 0
    if live:
        print("\x1b[?25l", end="", flush=True)
    try:
        while True:
            wait, news = (2 if live else runs.WAIT_S) if len(boards) == 1 else 0, False
            for i, board in enumerate(boards):
                got = runs.read(a.repo, board.run_id, sinces[i], a.trial, wait, a.test)
                sinces[i] = got["next_since"]
                for e in got["data"]:
                    board.add(e)
                    if a.json:
                        print(json.dumps(e), flush=True)
                    elif not live and (line := runs.plain(e)) is not None:
                        print(line if len(boards) == 1 else f"{board.run_id} {line}", flush=True)
                if got["data"]:
                    heard, news = time.monotonic(), True
            if len(boards) > 1 and not news:
                time.sleep(1)
            if live:
                size = shutil.get_terminal_size()
                lines = runs.screen(boards, time.time(), size, colour)
                print((f"\x1b[{drawn}F\x1b[J" if drawn else "") + "\n".join(lines), flush=True)
                drawn = len(lines)
            if all(b.done for b in boards) and time.monotonic() - heard >= runs.WAIT_S:
                break
    finally:
        if live:
            print("\x1b[?25h", end="", flush=True)
    return 0


def cmd_update(a: argparse.Namespace) -> None:
    got = update.now()
    if got["updated"]:
        said = f"kennet {got['latest']} is installed; it runs from the next command."
    elif got.get("next_step"):
        said = f"kennet {got['latest']} is out (you have {got['version']}). Upgrade: {got['next_step']}"
    else:
        said = f"kennet {got['version']} is the newest."
    _out(a, got, said)


_SAID = {
    "added": "MCP server added",
    "installed": "MCP server already added by kennet",
    "present": "a server named kennet was there already; left as it is",
}


def cmd_agents_install(a: argparse.Namespace) -> None:
    rows = agents.install(a.harness, a.project, a.force)
    lines = []
    for r in rows:
        h = agents.BY_NAME[r["harness"]]
        skill_said = {
            "written": f"skill at {r['skill']}",
            "kept": f"skill: {r['skill']} is not kennet's; left as it is (--force replaces it)",
        }.get(r["skill_state"]) or f"skill skipped: {r.get('skill_detail')}"
        mcp_said = _SAID.get(r["mcp"]) or f"MCP server skipped: {r['mcp_detail']}"
        lines.append(
            f"{h.title}: {skill_said}; {mcp_said}" + (f"; sign in: {r['sign_in']}" if r.get("sign_in") else "")
        )
    first = next(
        (r["sign_in"] for r in rows if r.get("sign_in") and r["sign_in"] == agents.BY_NAME[r["harness"]].sign_in), None
    )
    _out(a, {"harnesses": rows, "next_step": first}, *lines, "Start a new session in each for the skill to load.")


def cmd_agents_remove(a: argparse.Namespace) -> None:
    got = agents.remove(a.harness, a.project)
    _out(
        a,
        got,
        *(f"removed {x}" for x in got["removed"]),
        *(f"left {x['target']}: {x['why']}" for x in got["left"]),
        "" if got["removed"] or got["left"] else "nothing of kennet's there",
    )


def cmd_agents_list(a: argparse.Namespace) -> None:
    rows = agents.status(a.project)
    _out(
        a,
        {"harnesses": rows},
        *(
            f"{r['harness']:<9} {'here' if r['present'] else '-':<5}"
            + (f" skill {r['skill_state']:<8} mcp {r['mcp']}" if "skill" in r else "")
            for r in rows
        ),
    )


EXAMPLES = """\
examples:
  kennet login                       sign in; your organization's keys are saved on this machine
  kennet org create "Acme"           make your organization, if you are in none; Metaphi AI approves it
  kennet org join acme               accept the invitation an organization sent you; its keys come with it
  kennet org members                 its members and open invitations (owners and admins)
  kennet org members add bob@example.com --role admin    add a person; another domain gets an invitation link
  kennet keys list                   the organization's service keys (owners and admins)
  kennet keys create github-ci | gh secret set METAPHI_API_KEY    a key for CI, straight into its secret
  kennet keys revoke github-ci       stop it working; asks first at a terminal, --yes elsewhere
  kennet whoami                      who you are, your organization, its balance, the key in use
  kennet mnda                        your organization's mutual NDA with Metaphi AI; `kennet mnda sign` to sign one
  kennet twin trace.json --test      a free test twin, written to trace.twin.json
  kennet twin trace.json --no-wait   start a twin and return its id
  kennet twin trace.json --out twins/    write the twin into a directory
  kennet twins list                  your organization's twins, newest first
  kennet twins wait twin_...         come back for a twin: wait until it ends, write its file
  kennet codeval ./core <git-url>    measure git repositories here; send Metaphi AI typed measurements
  kennet delivery list               the task sets your organization holds
  kennet pull <name>@<version>       fetch one into ./<name>-<version>; again, only what differs
  kennet verify ./<name>-<version>   check it against its lock, offline
  kennet registry login              sign docker in to pull its images, for an hour

from an agent or a script (no terminal): add --json; stdout is then the result or the error object alone.
  kennet agents install              teach every coding agent here this CLI, and connect Kennet's MCP server
  kennet skill show                  the guide an agent follows, for this version
  kennet login --json                opens the browser and waits up to 100 s for the approval
  METAPHI_API_KEY=mai_sk_... kennet twin trace.json --json    no sign-in: a key from the console

exit status: 0 done, 1 failed, 2 usage, 3 sign-in or key needed, 4 try the same call later, 5 upgrade kennet,
  6 a person must decide (kennet codeval)
"""

CODEVAL_EPILOG = """\
  kennet codeval ./core                       measure ./core in the background; the server says what to build and test
  kennet codeval ./core -- 'make test'        the same, with the command that builds and tests it
  kennet codeval ./core                       again while it runs: where it stands (--json: the same as JSON)
  kennet codeval stop ./core                  stop it, and remove its containers and networks
  kennet codeval ./core --wait                measure in this terminal until the run ends, for CI and scripts
  kennet codeval ./core --json                from an agent: no prompt; sign-in stops at once with exit 3

After sign-in and the profile, the run goes on in the background: a launchd agent on macOS, a systemd user unit on
Linux, else a detached process. It outlives the terminal, sleep and a reboot, and removes itself when the run ends.
Its log and every body sent, exactly as sent, stay in the repository's state folder.

exit status: 0 done or measuring, 1 failed, 3 sign-in needed (relay sign_in.verification_uri and user_code, then run
next_step), 4 still waiting, 5 upgrade kennet, 6 an owner or admin must open CodeVal for the organization.
After sign-in nothing else asks: what cannot be measured here is sent with its reason, and the run finishes.
"""
CODEVAL_GONE = {
    "--yes": "nothing asks: the browser sign-in is the person's step",
    "--dry-run": "every body sent is kept, exactly as sent, in the folder the run names",
    "--detach": "it runs in the background already; --wait keeps it in this terminal",
    "--deep": "no model sets up the build: give the command after --",
    "--build": "give the command that builds and tests after --: kennet codeval <paths> -- '<command>'",
    "--worker": "it runs in this process",
}


def _json_flag(s: argparse.ArgumentParser) -> None:
    s.add_argument("--json", action="store_true", help="print the result as JSON on stdout")


def _harness_flags(v: argparse.ArgumentParser) -> None:
    v.add_argument(
        "--harness",
        action="append",
        choices=agents.NAMES,
        metavar="<name>",
        help="only this harness (repeatable): " + ", ".join(agents.NAMES) + "; default every one here",
    )
    v.add_argument(
        "--project",
        action="store_true",
        help="into this repository's files instead (.agents/skills, "
        ".mcp.json and each harness's own), to commit for a team",
    )
    _json_flag(v)


def _agents_install(v: argparse.ArgumentParser) -> None:
    _harness_flags(v)
    v.add_argument("--force", action="store_true", help="replace a skill file there that kennet did not write")
    v.set_defaults(fn=cmd_agents_install)


def _agents_remove(v: argparse.ArgumentParser) -> None:
    _harness_flags(v)
    v.set_defaults(fn=cmd_agents_remove)


class _Parser(argparse.ArgumentParser):
    """`kennet codeval <paths> -- <command>`: what follows `--` is the build-and-test command, one shell line. Flags
    and verbs codeval no longer has are named, with what to do instead."""

    def parse_args(self, args=None, namespace=None):  # type: ignore[override]
        said = list(sys.argv[1:] if args is None else args)
        command = None
        if said[:1] == ["codeval"]:
            if said[1:2] in (["send"], ["status"]) and not os.path.exists(said[1]):
                self.error(
                    f"`kennet codeval {said[1]}` is gone: run `kennet codeval <paths>` again; it goes on from "
                    "where it stopped and says where it stands"
                )
            if said[1:2] == ["stop"] and not os.path.exists("stop"):
                said = ["codeval", "--stop", *said[2:]]
            if "--" in said:
                at = said.index("--")
                said, rest = said[:at], said[at + 1 :]
                if not rest:
                    self.error("give the build-and-test command after --")
                command = rest[0] if len(rest) == 1 else shlex.join(rest)
            for word in said[1:]:
                flag = word.split("=", 1)[0]
                if flag in CODEVAL_GONE:
                    self.error(f"kennet codeval no longer takes {flag}: {CODEVAL_GONE[flag]}")
        got = super().parse_args(said, namespace)
        if said[:1] == ["codeval"]:
            got.run_command = command
        return got


def parser() -> argparse.ArgumentParser:
    p = _Parser(
        prog="kennet",
        description="Kennet, Metaphi AI's RL infrastructure, from the command line.",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=f"kennet {__version__}")
    sub = p.add_subparsers(dest="command", metavar="<command>")

    s = sub.add_parser(
        "login",
        help="sign in through the browser and save your organization's keys (or save a key "
        "you have with --with-api-key)",
    )
    s.add_argument(
        "--with-api-key",
        action="store_true",
        help="save an organization key on this machine instead of signing in; reads it from stdin",
    )
    s.add_argument(
        "--device",
        action="store_true",
        help="sign in with a code entered in a browser on any device (the default over SSH or with no display)",
    )
    s.add_argument(
        "--wait",
        type=float,
        metavar="<seconds>",
        help="finish the device sign-in a command started (or start one), waiting up to this long; exit 4 while "
        "it is still waiting",
    )
    _json_flag(s)
    s.set_defaults(fn=cmd_login)
    sub.add_parser("logout", help="sign out everywhere this sign-in is used, and revoke its keys").set_defaults(
        fn=cmd_logout
    )
    s = sub.add_parser("mnda", help="the mutual NDA between your organization and Metaphi AI: where it stands")
    _json_flag(s)
    s.set_defaults(fn=cmd_mnda, verb=None, no_browser=False)
    verbs = s.add_subparsers(dest="verb", metavar="<verb>")
    v = verbs.add_parser("sign", help="make it when there is none, and open it to sign in the browser")
    _json_flag(v)
    v.add_argument("--no-browser", action="store_true", help="print the link; open nothing")
    v.set_defaults(fn=cmd_mnda)
    s = sub.add_parser(
        "whoami",
        help="who the servers say you are: your organizations, their balance, and whether the key in use works",
    )
    _json_flag(s)
    s.set_defaults(fn=cmd_whoami)

    s = sub.add_parser(
        "org",
        help="your organization: make it, if you are in none, or join the one that invited you; manage its members",
    )
    s.set_defaults(fn=lambda a, s=s: s.print_help())
    verbs = s.add_subparsers(dest="verb", metavar="<verb>")
    v = verbs.add_parser(
        "create",
        help="make an organization and own it; Metaphi AI approves it for Kennet and "
        "mails you, then `kennet login` saves its keys",
    )
    v.add_argument("name", help='what it is called, e.g. "Acme Robotics"')
    _json_flag(v)
    v.set_defaults(fn=cmd_org_create)
    v = verbs.add_parser("join", help="accept the invitation an organization sent you, and save its keys")
    v.add_argument(
        "org", help="the organization that invited you (`kennet whoami` names it), or the invitation's id (inv_...)"
    )
    _json_flag(v)
    v.set_defaults(fn=cmd_org_join)
    v = verbs.add_parser(
        "request",
        help="ask Metaphi AI for more access (owners and admins); what it holds stays "
        "as it is, and you are mailed the decision",
    )
    v.add_argument("scope", nargs="*", help="what to ask for; with none, what you asked for so far")
    v.add_argument("--reason", help="what it is for")
    v.add_argument("--org", help="the organization, when you manage several")
    _json_flag(v)
    v.set_defaults(fn=cmd_org_request)
    d = verbs.add_parser(
        "domain", help="its domains; prove one with a DNS record and anyone who signs in at it joins (owners)"
    )
    d.add_argument("--org", help="the organization, when you manage several")
    _json_flag(d)
    d.set_defaults(fn=cmd_org_domain)
    dv = d.add_subparsers(dest="domain_verb", metavar="<verb>")
    for name, says in (
        ("add", "start claiming a domain and get the TXT record to add"),
        ("verify", "check the TXT record and finish the claim"),
    ):
        v = dv.add_parser(name, help=says)
        v.add_argument("domain")
        _json_flag(v)
    m = verbs.add_parser(
        "members", help="its members and open invitations; add, change or remove one (owners and admins)"
    )
    m.add_argument("--org", help="the organization, when you manage several")
    _json_flag(m)
    m.set_defaults(fn=cmd_org_members)
    members = m.add_subparsers(dest="members_verb", metavar="<verb>")
    v = members.add_parser(
        "add", help="add a person; an address off your organization's domains is sent an invitation link instead"
    )
    v.add_argument("email")
    v.add_argument("--role", choices=accounts.ROLES, default="member", help="default member")
    v.set_defaults(fn=cmd_org_members_set)
    r = members.add_parser("role", help="change a member's role (only an owner makes or changes an owner)")
    r.add_argument("email")
    r.add_argument("role", choices=accounts.ROLES)
    r.set_defaults(fn=cmd_org_members_set)
    d = members.add_parser("remove", help="take a member out, or take back an invitation; the keys they made stay")
    d.add_argument("email")
    d.set_defaults(fn=cmd_org_members_remove)
    for verb in (v, r, d):
        verb.add_argument("--org", help="the organization, when you manage several")
        _json_flag(verb)

    s = sub.add_parser(
        "keys", help="your organization's service keys, for CI and servers: list, create, revoke (owners and admins)"
    )
    s.set_defaults(fn=lambda a, s=s: s.print_help())
    verbs = s.add_subparsers(dest="verb", metavar="<verb>")
    v = verbs.add_parser("list", help="its live keys, newest first: name, id, the last four, scopes, last use")
    v.add_argument("--all", action="store_true", help="revoked keys too")
    v.set_defaults(fn=cmd_keys_list)
    c = verbs.add_parser(
        "create", help="make a service key and print it, once: alone on stdout, so it pipes into a secret store"
    )
    c.add_argument("name", type=_key_name, help="what it is for, e.g. github-ci")
    c.add_argument("--test", action="store_true", help="a test key (mai_sk_test_): free, capped, kept apart from live")
    c.add_argument(
        "--scope",
        action="append",
        metavar="SCOPE",
        help="a scope it holds; repeatable (default: all the organization holds)",
    )
    c.add_argument(
        "--show-secret", action="store_true", help="put the key in the --json answer (without it, --json makes nothing)"
    )
    c.set_defaults(fn=cmd_keys_create)
    r = verbs.add_parser("revoke", help="stop a key working, within a minute; its record stays")
    r.add_argument("key", metavar="<name|id>", help="a live key's name, or a key's id (key_...)")
    r.add_argument("-y", "--yes", action="store_true", help="revoke without asking; needed away from a terminal")
    r.set_defaults(fn=cmd_keys_revoke)
    for verb in (v, c, r):
        verb.add_argument("--org", help="the organization, when you manage several")
        _json_flag(verb)

    s = sub.add_parser(
        "spend",
        help="what you spent this month against your caps: models by model, sandboxes by "
        "supplier and GPU, and each run",
    )
    s.add_argument("--month", type=_month, help="a UTC month, YYYY-MM (default: this one)")
    s.add_argument("--org", help="your spend in this organization alone")
    _json_flag(s)
    s.set_defaults(fn=cmd_spend)

    s = sub.add_parser("credits", help="your organization's balance")
    s.add_argument("--org")
    _json_flag(s)
    s.set_defaults(fn=cmd_credits)
    credits = s.add_subparsers(dest="verb", metavar="<verb>")
    b = credits.add_parser("buy", help="add credit through Stripe Checkout (owners and billing members)")
    b.add_argument("--amount", type=_usd, default=100.0, help="dollars to add (default 100)")
    b.add_argument("--org")
    b.add_argument("--no-browser", action="store_true", help="print the link instead of opening it")
    b.set_defaults(fn=cmd_credits_buy)

    s = sub.add_parser("twin", help="twin a trace (JSON, JSON Lines or text)")
    s.add_argument("file")
    where = s.add_mutually_exclusive_group()
    where.add_argument("-o", "--output", help="where the twinned trace goes (default <name>.twin<ext> beside the file)")
    where.add_argument(
        "--out", metavar="DIR", help="the directory the twin goes in, as <name>.twin<ext>; made if missing"
    )
    key_from = s.add_mutually_exclusive_group()
    key_from.add_argument(
        "--key-file",
        metavar="PATH",
        help="a file holding the consistency key (64 hex characters): "
        "the same key gives a person the same stand-in in every trace. KENNET_CONSISTENCY_KEY is "
        "read when neither this nor --key is given",
    )
    key_from.add_argument(
        "--key", help="the consistency key itself; it shows in the process list, so prefer --key-file"
    )
    s.add_argument("--confidential", action="append", help="an organization to replace although public; repeatable")
    s.add_argument(
        "--test",
        action="store_true",
        help="run on the test key `kennet login` saved: free, small, kept apart from live twins",
    )
    s.add_argument(
        "--no-wait",
        action="store_true",
        help="start the twin and return its id; `kennet twins wait <id>` comes back for it",
    )
    _json_flag(s)
    s.add_argument(
        "--timeout", type=_seconds, help="seconds to wait for the twin (default METAPHI_TWIN_TIMEOUT, or 7200)"
    )
    s.set_defaults(fn=cmd_twin)

    s = sub.add_parser("twins", help="your organization's twins: list them, read one, come back for one")
    s.set_defaults(fn=lambda a, s=s: s.print_help())
    twins = s.add_subparsers(dest="verb", metavar="<verb>")
    v = twins.add_parser("list", help="the twins, newest first")
    v.add_argument("--limit", type=int, default=10, help="how many (default 10)")
    v.set_defaults(fn=cmd_twins_list)
    g = twins.add_parser("get", help="one twin as it stands now")
    g.add_argument("id")
    g.set_defaults(fn=cmd_twins_get)
    w = twins.add_parser("wait", help="wait until a twin ends and write its file")
    w.add_argument("id")
    where = w.add_mutually_exclusive_group()
    where.add_argument("-o", "--output", help="where the twinned trace goes (default <name>.twin<ext> here)")
    where.add_argument(
        "--out", metavar="DIR", help="the directory the twin goes in, as <name>.twin<ext>; made if missing"
    )
    w.add_argument("--timeout", type=_seconds, help="seconds to wait (default METAPHI_TWIN_TIMEOUT, or 7200)")
    w.set_defaults(fn=cmd_twins_wait)
    for verb in (v, g, w):
        verb.add_argument("--test", action="store_true", help="test twins: read with the saved test key")
        _json_flag(verb)

    s = sub.add_parser("delivery", help="the task sets your organization holds: list, show, pull, verify, diff")
    s.set_defaults(fn=lambda a, s=s: s.print_help())
    verbs = s.add_subparsers(dest="delivery_command", metavar="<command>")
    v = verbs.add_parser("list", help="the deliveries your organization holds, newest first")
    _json_flag(v)
    v.set_defaults(fn=cmd_delivery_list)
    v = verbs.add_parser("show", help="one delivery: its tasks, images and what a run of it asks")
    v.add_argument("id", metavar="<name@version>")
    v.add_argument("--tasks", action="store_true", help="a line for every task")
    _json_flag(v)
    v.set_defaults(fn=cmd_delivery_show)

    def _pull(v: argparse.ArgumentParser) -> None:
        v.add_argument("id", metavar="<name>[@<version>]", help="a name alone is its newest version")
        v.add_argument("--to", metavar="DIR", help="where it goes (default: ./<name>-<version>)")
        v.add_argument("--dry-run", action="store_true", help="say what would be fetched, and fetch nothing")
        _json_flag(v)
        v.set_defaults(fn=cmd_delivery_pull)

    def _verify(v: argparse.ArgumentParser) -> None:
        v.add_argument("dir", metavar="<dir>", help="a pulled delivery")
        _json_flag(v)
        v.set_defaults(fn=cmd_delivery_verify)

    _pull(verbs.add_parser("pull", help="fetch a delivery into a directory; again, it fetches only what differs"))
    _verify(verbs.add_parser("verify", help="check a pulled delivery against its lock: offline, exit 1 if it differs"))
    v = verbs.add_parser("diff", help="what changed between two versions, and whether a task's grading did")
    v.add_argument("a", metavar="<from>", help="a delivery (<name@version>) or a pulled directory")
    v.add_argument("b", metavar="<to>", help="a delivery (<name@version>) or a pulled directory")
    _json_flag(v)
    v.set_defaults(fn=cmd_delivery_diff)
    s = sub.add_parser(
        "registry",
        help="your organization's image repository: sign a container client in for an hour, or print the token",
    )
    s.set_defaults(fn=lambda a, s=s: s.print_help())
    verbs = s.add_subparsers(dest="registry_command", metavar="<command>")
    v = verbs.add_parser(
        "login", help="sign docker (or podman, nerdctl) in to pull your deliveries' images, for an hour"
    )
    v.add_argument(
        "--client", metavar="<name>", help="the client to sign in; default: the first of docker, podman, nerdctl found"
    )
    _json_flag(v)
    v.set_defaults(fn=cmd_registry_login)
    v = verbs.add_parser(
        "token",
        help="print the hour's token alone, for whatever else pulls your images "
        "(--json: with its server, repository, username and expiry)",
    )
    _json_flag(v)
    v.set_defaults(fn=cmd_registry_token)
    _pull(sub.add_parser("pull", help="the same as `delivery pull`"))
    _verify(sub.add_parser("verify", help="the same as `delivery verify`"))

    s = sub.add_parser(
        "codeval",
        usage="kennet codeval [<path-or-url> ...] [--wait] [--json] [--no-browser] [-- <build-and-test command>]\n"
        "       kennet codeval stop [<path-or-url> ...]",
        help="measure git repositories here and send Metaphi AI "
        "typed measurements: no source code, logs, file paths, author names or commit text",
        epilog=CODEVAL_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    s.add_argument("paths", nargs="*", metavar="<path-or-url>", help="git clones or URLs (default: this directory)")
    s.add_argument("--no-browser", action="store_true", help="at sign-in, print the address and code; open nothing")
    s.add_argument(
        "--restart",
        action="store_true",
        help="measure the latest commit afresh, replacing the measurement another machine or clone holds",
    )
    s.add_argument(
        "--wait",
        action="store_true",
        help="measure in this terminal until the run ends, for CI and scripts (default: in the background)",
    )
    s.add_argument(
        "--test",
        action="store_true",
        help="a trial run on the test key: any repository, public ones included, measured in full and not reviewed",
    )
    s.add_argument(
        "--harwell",
        action="store_true",
        help="for a COBOL codebase: run it on Harwell, Metaphi AI's mainframe toolchain, without asking",
    )
    s.add_argument("--stop", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--background", metavar="<state>", help=argparse.SUPPRESS)  # the job itself: its clone's state
    _json_flag(s)
    s.set_defaults(fn=cmd_codeval)

    s = sub.add_parser(
        "tail",
        help="follow a run live: each trial's timeline, the step it is on, and the last lines "
        "its sandboxes wrote; two or more runs side by side, a row per stage",
    )
    s.add_argument("repo", metavar="<owner/name>", help="the repository the runs were launched over")
    s.add_argument(
        "run_id",
        nargs="+",
        metavar="<run-id>",
        help="the run, as its launch named it; more than one "
        "sets them side by side: the sandbox, image, placement, agent, grading, use and cost of each",
    )
    s.add_argument(
        "--speed",
        type=float,
        default=0,
        metavar="<x>",
        help="play ended runs back from their events, this many times as fast, each from its own start",
    )
    s.add_argument("--trial", default="", metavar="<name>", help="one trial alone, by its Harbor name")
    s.add_argument("--since", type=int, default=0, metavar="<n>", help="start at this event (default: the first)")
    s.add_argument("--plain", action="store_true", help="a line per event, as in a pipe, never redrawn")
    s.add_argument("--test", action="store_true", help="read with the saved test key")
    _json_flag(s)
    s.set_defaults(fn=cmd_tail)

    s = sub.add_parser(
        "agents",
        help="Kennet in your coding agents: the skill and Kennet's MCP server, in each "
        "harness here (" + ", ".join(agents.NAMES) + ")",
    )
    s.set_defaults(fn=lambda a, s=s: s.print_help())
    verbs = s.add_subparsers(dest="verb", metavar="<verb>")
    _agents_install(
        verbs.add_parser("install", help="write the skill and register the server in each harness on this machine")
    )
    _agents_remove(verbs.add_parser("remove", help="take away what install added, and only that"))
    v = verbs.add_parser("list", help="each harness: here or not, the skill, the server")
    v.add_argument("--project", action="store_true", help="this repository's files")
    _json_flag(v)
    v.set_defaults(fn=cmd_agents_list)

    s = sub.add_parser("skill", help="the Kennet skill: the guide a coding agent follows")
    s.set_defaults(fn=lambda a, s=s: s.print_help())
    verbs = s.add_subparsers(dest="verb", metavar="<verb>")
    v = verbs.add_parser("show", help="print the guide an agent follows, for this version")
    v.add_argument(
        "guide",
        nargs="?",
        choices=sorted(skill.GUIDES),
        default="kennet",
        help="kennet (the whole CLI, the default) or partner (CodeVal and the mutual NDA)",
    )
    v.set_defaults(fn=lambda a: print(skill.GUIDES[a.guide], end=""))
    _agents_install(verbs.add_parser("install", help="the same as `agents install`"))
    _agents_remove(verbs.add_parser("remove", help="the same as `agents remove`"))

    s = sub.add_parser(
        "update",
        help="install the newest release now (the release binary), or print the command that upgrades this install",
    )
    _json_flag(s)
    s.set_defaults(fn=cmd_update)

    sub.add_parser("help", help="this help").set_defaults(fn=lambda a: p.print_help())
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.reconfigure(line_buffering=True)
    said = sys.argv[1:] if argv is None else argv
    if said == [update.WORKER]:
        return update.worker()
    if said == [update.PRUNE]:
        if update.install_method() == "binary":
            update.prune(update.running())
        return 0
    p = parser()
    a = p.parse_args(argv)
    update.hold()
    notifier = None if a.command in (None, "update") else update.Notifier(getattr(a, "json", False))
    try:
        return _run(p, a)
    finally:
        if notifier is not None:
            with contextlib.suppress(Exception):
                notifier.done()


def _run(p: argparse.ArgumentParser, a: argparse.Namespace) -> int:
    try:
        if a.command is None:
            p.print_help()
            print("\nNext: kennet twin <file>" if config.api_key() else "\nGet started: kennet login")
            return 0
        ended = a.fn(a)
        if isinstance(ended, int) and ended:
            return ended
    except config.Error as e:
        error = e if isinstance(e, errors.MetaphiError) else errors.MetaphiError(str(e))
        advice = getattr(error, "advice", None)
        if error.code in errors.CREDIT_EXHAUSTED:
            error.action_url = _credit_url(error)
            error.next_step = None if advice else "kennet credits buy"
        elif error.code in errors.KEY_GONE:
            error.next_step = "kennet login"
        if getattr(a, "json", False):
            print(json.dumps({"error": error.to_dict(), **error.context}, indent=2))
        print(f"error: {error}", file=sys.stderr)
        if error.code in errors.CREDIT_EXHAUSTED:
            print(
                advice or f"Add credit: {error.action_url}  or run: kennet credits buy --amount <amount>",
                file=sys.stderr,
            )
        elif error.next_step or advice:
            print(f"Next: {advice or error.next_step}", file=sys.stderr)
        elif error.retry_after_s is not None:
            print(f"Try again in {error.retry_after_s:.0f}s.", file=sys.stderr)
        return status(error)
    except KeyboardInterrupt as e:
        if getattr(a, "json", False):
            stopped = errors.MetaphiError("interrupted", code="interrupted")
            print(json.dumps({"error": stopped.to_dict()}, indent=2))
        return 128 + getattr(e, "signum", signal.SIGINT)
    except httpx.TransportError as e:
        return _said(a, network(e), "Next: check your connection, then run the same command again.")
    except Exception as e:  # noqa: BLE001
        error = _bug(e)
        return _said(
            a,
            error,
            f"This is a bug; please report it with `kennet --version` and the debug log: {error.context['debug_log']}",
        )
    return 0


NETWORK = {
    httpx.ConnectTimeout: "the connection timed out",
    httpx.ReadTimeout: "it stopped answering",
    httpx.WriteTimeout: "sending timed out",
    httpx.PoolTimeout: "too many connections at once",
    httpx.ConnectError: "no connection",
    httpx.RemoteProtocolError: "the connection dropped",
    httpx.ReadError: "the connection dropped",
    httpx.WriteError: "the connection dropped",
    httpx.ProxyError: "the proxy refused it",
}


def network(e: httpx.TransportError) -> errors.MetaphiError:
    try:
        host = e.request.url.host
    except RuntimeError:
        host = None
    reason = next((said for kind, said in NETWORK.items() if isinstance(e, kind)), None) or type(e).__name__
    return errors.APIError(f"can't reach {host or 'the service'}: {reason}", code="network", retryable=True)


def _bug(e: BaseException) -> errors.MetaphiError:
    path = config.home() / "debug.log"
    with contextlib.suppress(OSError):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(path, "a") as f:
            f.write(
                _redacted(
                    f"{time.strftime('%Y-%m-%dT%H:%M:%S')} kennet {__version__} "
                    f"{' '.join(_unsecret(sys.argv[1:]))}\n"
                    + "".join(traceback.format_exception(type(e), e, e.__traceback__))
                )
            )
    error = errors.MetaphiError(
        f"kennet stopped on something it did not expect ({type(e).__name__})", code="internal", type="api_error"
    )
    error.context = {"debug_log": str(path)}
    return error


SECRET_FLAGS = ("--key",)


def _unsecret(argv: list[str]) -> list[str]:
    out, hide = [], False
    for word in argv:
        flag = word.split("=", 1)[0]
        out.append("<redacted>" if hide else f"{flag}=<redacted>" if flag in SECRET_FLAGS and "=" in word else word)
        hide = word in SECRET_FLAGS
    return out


def _redacted(text: str) -> str:
    return re.sub(rf"{re.escape(config.KEY_PREFIX)}[A-Za-z0-9_\-]*", f"{config.KEY_PREFIX}<redacted>", text)


def _said(a: argparse.Namespace, error: errors.MetaphiError, then: str) -> int:
    if getattr(a, "json", False):
        print(json.dumps({"error": error.to_dict(), **error.context}, indent=2))
    print(f"error: {error}", file=sys.stderr)
    print(then, file=sys.stderr)
    return status(error)


if __name__ == "__main__":
    sys.exit(main())
