"""A CodeVal run measured in the background, by the platform's own per-user service manager, as `brew services` does:
a launchd agent in ~/Library/LaunchAgents on macOS, a systemd user unit on Linux (with lingering on, so it outlives
the login and starts again at boot), and a detached process where neither is there. The job is the same command run
in the foreground (`kennet codeval <path> --wait`), so it goes on where it stopped after a reboot or a kill; it
removes itself when the run ends. Its output goes to `logs/background.log` in the clone's state folder.

Nothing here decides what is measured or sent: that is the command it runs."""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from metaphi import codebase_setup, codeval_runs

NAME = "ai.metaphi.kennet.codeval"
STOP_SECONDS = 300  # what a stop gives the run to put its containers and networks away before it is killed
LOG = "background.log"
# What the job keeps of this shell's environment: where the tools and the engine are, the proxy, and kennet's own
# settings; never a credential (the signed-in keys are on disk already).
CARRIED = frozenset(
    [
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_CONFIG",
        "CONTAINER_HOST",
        "CONTAINER_CONNECTION",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    ]
)
SECRET = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.IGNORECASE)


def name(home: Path) -> str:
    """The job's name: one per clone."""
    return f"{NAME}.{home.name}"


def log(home: Path) -> Path:
    return home / "logs" / LOG


def program() -> list[str]:
    """This kennet, as a job starts it: a binary install by its stable link, so an update carries over."""
    if getattr(sys, "frozen", False):
        from metaphi import update

        return [str(update.link_path() or sys.executable)]
    return [sys.executable, "-m", "metaphi"]


def command(home: Path, given: str, run_command: str | None, test: bool = False) -> list[str]:
    words = [*program(), "codeval", given, "--wait", "--background", str(home), *(["--test"] if test else [])]
    return words + (["--", run_command] if run_command else [])


def environment() -> dict[str, str]:
    return {
        k: v
        for k, v in os.environ.items()
        if k in CARRIED or (k.startswith(("METAPHI_", "KENNET_")) and not SECRET.search(k))
    }


def _quiet(argv: list[str], timeout: float = 60) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _ok(argv: list[str], timeout: float = 60) -> bool:
    got = _quiet(argv, timeout)
    return got is not None and got.returncode == 0


def _account_home() -> Path:
    """The account's own home, where launchd and systemd look for its jobs, whatever $HOME says."""
    import pwd

    return Path(pwd.getpwuid(os.getuid()).pw_dir)


# -- macOS: a launchd agent --------------------------------------------------------------------------------------------


def _domain() -> str:
    return f"gui/{os.getuid()}"


def plist_path(home: Path) -> Path:
    return _account_home() / "Library" / "LaunchAgents" / f"{name(home)}.plist"


def plist(home: Path, argv: list[str]) -> bytes:
    return plistlib.dumps(
        {
            "Label": name(home),
            "ProgramArguments": argv,
            "EnvironmentVariables": environment(),
            "WorkingDirectory": str(home),
            "RunAtLoad": True,  # at every login until the run ends: a reboot does not end it
            "ProcessType": "Standard",
            "ExitTimeOut": STOP_SECONDS,
            "StandardOutPath": str(log(home)),
            "StandardErrorPath": str(log(home)),
        }
    )


def _launchd(home: Path, argv: list[str]) -> bool:
    if sys.platform != "darwin" or not shutil.which("launchctl"):
        return False
    path = plist_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plist(home, argv))
    _ok(["launchctl", "bootout", f"{_domain()}/{name(home)}"])  # a job of this clone that ended without removal
    if _ok(["launchctl", "bootstrap", _domain(), str(path)]):
        return True
    path.unlink(missing_ok=True)
    return False


# -- Linux: a systemd user unit ----------------------------------------------------------------------------------------


def unit_path(home: Path) -> Path:
    return _account_home() / ".config" / "systemd" / "user" / f"{name(home)}.service"


def _escaped(word: str) -> str:
    """One word of a unit file, quoted as systemd reads it: no specifier (`%`) or variable (`$`) is expanded."""
    word = word.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f'"{word}"'


def unit(home: Path, argv: list[str], label: str) -> str:
    out = str(log(home)).replace("%", "%%")
    lines = [
        "[Unit]",
        f"Description=kennet codeval: measuring {label} for Metaphi AI".replace("%", "%%"),
        "",
        "[Service]",
        "Type=exec",
        "ExecStart=" + " ".join(_escaped(w) for w in argv),
        *(f"Environment={_escaped(f'{k}={v}')}" for k, v in sorted(environment().items())),
        f"WorkingDirectory={str(home).replace('%', '%%')}",
        f"StandardOutput=append:{out}",
        f"StandardError=append:{out}",
        "KillMode=mixed",  # a stop signals kennet, which puts its containers away; the rest is killed after
        f"TimeoutStopSec={STOP_SECONDS}",
        "Restart=no",
        "SuccessExitStatus=130 143",  # stopped by a signal, as kennet exits then: a stop, not a failure
        "",
        "[Install]",
        "WantedBy=default.target",  # with lingering on, at boot until the run ends
        "",
    ]
    return "\n".join(lines)


def lingered(user: str) -> str:
    """What is said when lingering is turned on for `user`."""
    return (
        f"Turned on systemd linger for {user} so the measurement survives logout and reboot "
        "(loginctl disable-linger turns it off)."
    )


def _lingers(say: Callable[[str], None]) -> bool:
    """Whether this user's services outlive their logins and start at boot; turned on for this user when it is not
    (as rootless Docker and Podman do), which logind allows a user for themselves."""
    import getpass

    user = getpass.getuser()
    got = _quiet(["loginctl", "show-user", user, "--property=Linger", "--value"])
    if got is not None and got.stdout.strip() == "yes":
        return True
    if not _ok(["loginctl", "enable-linger", user]):
        return False
    say(lingered(user))
    return True


def _systemd(home: Path, argv: list[str], label: str, say: Callable[[str], None]) -> bool:
    if not sys.platform.startswith("linux") or not shutil.which("systemctl") or not shutil.which("loginctl"):
        return False
    if not _ok(["systemctl", "--user", "show-environment"]) or not _lingers(say):
        return False
    path, service = unit_path(home), f"{name(home)}.service"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(unit(home, argv, label))
    _ok(["systemctl", "--user", "daemon-reload"])
    _ok(["systemctl", "--user", "reset-failed", service])
    loaded = _quiet(["systemctl", "--user", "show", "--property=LoadState", "--value", service])
    if (
        loaded is not None
        and loaded.stdout.strip() == "loaded"
        and _ok(["systemctl", "--user", "enable", "--now", service], timeout=120)
    ):
        return True
    _ok(["systemctl", "--user", "disable", service])
    path.unlink(missing_ok=True)
    _ok(["systemctl", "--user", "daemon-reload"])
    return False


# -- anywhere else: a detached process ---------------------------------------------------------------------------------


def _process(home: Path, argv: list[str]) -> None:
    with log(home).open("ab") as out:
        subprocess.Popen(
            argv,
            cwd=home,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )


def start(
    home: Path, given: str, label: str, run_command: str | None, say: Callable[[str], None] = print, test: bool = False
) -> str:
    """Start the job that measures this clone; answers how it runs: launchd, systemd or process."""
    argv = command(home, given, run_command, test)
    log(home).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    (home / codeval_runs.STOPPING).unlink(missing_ok=True)
    codeval_runs.keep_job(home, given=given, name=label, log=str(log(home)), started=time.time(), pid=None)
    if _launchd(home, argv):
        how = "launchd"
    elif _systemd(home, argv, label, say):
        how = "systemd"
    else:
        _process(home, argv)
        how = "process"
    codeval_runs.keep_job(home, how=how)
    return how


def remove(home: Path, own: bool = False) -> None:
    """Take the clone's job off the service manager, so it never starts again. `own`: the job removing itself as its
    run ends, which launchd answers with SIGTERM: that is ignored, as the run is over."""
    path = plist_path(home)
    if sys.platform == "darwin" and path.exists():
        path.unlink(missing_ok=True)
        if own:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            subprocess.Popen(
                ["launchctl", "bootout", f"{_domain()}/{name(home)}"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        else:
            _ok(["launchctl", "bootout", f"{_domain()}/{name(home)}"], timeout=STOP_SECONDS + 60)
    path = unit_path(home)
    if sys.platform.startswith("linux") and path.exists():
        _ok(["systemctl", "--user", "disable", f"{name(home)}.service"])
        path.unlink(missing_ok=True)
        _ok(["systemctl", "--user", "daemon-reload"])
        _ok(["systemctl", "--user", "reset-failed", f"{name(home)}.service"])


def stop(home: Path) -> None:
    """Stop the run measuring this clone and remove its job: the run is signalled (SIGTERM), ends what it is running
    and puts its containers and networks away; whatever is left after it, or after a run killed outright, is removed by
    its label. The next `kennet codeval` goes on where it stopped."""
    job = codeval_runs.job(home)
    (home / codeval_runs.STOPPING).touch()
    pid = job.get("pid") if isinstance(job.get("pid"), int) else None
    if job.get("how") == "systemd" and unit_path(home).exists():
        _ok(["systemctl", "--user", "stop", f"{name(home)}.service"], timeout=STOP_SECONDS + 60)
    elif job.get("how") == "launchd" and plist_path(home).exists():
        _ok(["launchctl", "bootout", f"{_domain()}/{name(home)}"], timeout=STOP_SECONDS + 60)
    elif pid:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    ends = time.monotonic() + STOP_SECONDS
    while codeval_runs.in_flight(home) and time.monotonic() < ends:
        time.sleep(1)
    if codeval_runs.in_flight(home) and pid:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
        time.sleep(2)
    remove(home)
    if engine := codebase_setup.engine():
        codebase_setup.sweep(engine, home.name)
    codeval_runs.keep_status(home, state="stopped")
    (home / codeval_runs.JOB).unlink(missing_ok=True)


__all__ = ["command", "environment", "log", "name", "plist", "remove", "start", "stop", "unit"]
