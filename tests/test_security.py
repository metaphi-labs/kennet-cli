import io
import json
import os
import stat

import httpx
import keyring
import keyring.backend
import keyring.core
import keyring.errors
import pytest
import respx

from metaphi import accounts, cli, config, twin

A = config.DEFAULT_ACCOUNTS


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("METAPHI_HOME", str(tmp_path / "cfg"))
    for var in ("METAPHI_API_KEY", "METAPHI_ACCOUNTS", "METAPHI_API", "METAPHI_ALLOW_CUSTOM_HOST"):
        monkeypatch.delenv(var, raising=False)
    config._warned.clear()
    return tmp_path


@pytest.mark.parametrize(
    "url", ["https://app.metaphi.ai", "https://metaphi.ai/x", "https://a.b.metaphi.ai/mcp/", "https://APP.METAPHI.AI."]
)
def test_metaphi_hosts_over_https_pass(url):
    assert config.check_url(url, "u") == url


@pytest.mark.parametrize(
    "url",
    [
        "http://app.metaphi.ai",
        "https://evil.test",
        "https://metaphi.ai.evil.test",
        "https://evilmetaphi.ai",
        "https://app.metaphi.ai@evil.test/",
        "https://user:pw@app.metaphi.ai/",
        "ftp://app.metaphi.ai",
        "app.metaphi.ai",
        "",
        None,
        7,
    ],
)
def test_other_hosts_and_schemes_are_refused(url):
    with pytest.raises(config.Error):
        config.check_url(url, "u")


def test_custom_host_needs_the_opt_in_and_still_needs_https(monkeypatch, capsys):
    monkeypatch.setenv("METAPHI_ACCOUNTS", "https://accounts.example.test")
    with pytest.raises(config.Error, match="METAPHI_ALLOW_CUSTOM_HOST"):
        config.accounts_url()
    monkeypatch.setenv("METAPHI_ALLOW_CUSTOM_HOST", "1")
    assert config.accounts_url() == "https://accounts.example.test"
    assert "warning: METAPHI_ACCOUNTS" in capsys.readouterr().err
    assert config.check_url("http://localhost:8000/", "u")
    with pytest.raises(config.Error):
        config.check_url("http://accounts.example.test", "u")


def test_a_bad_endpoint_is_an_error_not_a_traceback(monkeypatch, capsys):
    monkeypatch.setenv("METAPHI_ACCOUNTS", "http://app.metaphi.ai")
    config.save({"access_token": "tok"})
    assert cli.main(["credits"]) == 1
    assert "must be https" in capsys.readouterr().err


def test_default_hosts_say_nothing(capsys):
    config.accounts_url(), config.api_url()
    assert capsys.readouterr().err == ""


def test_an_api_off_metaphi_is_refused_before_any_bytes_leave(home, monkeypatch):
    trace = home / "trace.json"
    trace.write_text("{}")
    monkeypatch.setenv("METAPHI_API", "https://collector.example.test/v1")
    monkeypatch.setenv("METAPHI_API_KEY", "mai_sk_live")
    with respx.mock(assert_all_called=False) as m:
        put = m.post("https://collector.example.test/v1/twins").respond(202)
        with pytest.raises(config.Error, match="METAPHI_ALLOW_CUSTOM_HOST"):
            twin.twin(trace, say=lambda s: None)
    assert not put.called


def test_a_key_that_is_not_an_organization_key_never_leaves(home, monkeypatch):
    trace = home / "trace.json"
    trace.write_text("{}")
    monkeypatch.setenv("METAPHI_API_KEY", "sk_live_other")
    with respx.mock(assert_all_called=False) as m:
        made = m.post(f"{config.DEFAULT_API}/twins").respond(202)
        with pytest.raises(config.Error, match="not an organization key"):
            twin.twin(trace, say=lambda s: None)
    assert not made.called


@respx.mock
def test_a_non_json_token_answer_is_an_error(browser):
    respx.post(f"{A}/oauth/token").mock(return_value=httpx.Response(502, text="bad gateway"))
    with pytest.raises(accounts.Error) as e:
        accounts.login(say=lambda s: None)
    assert (e.value.message, e.value.code, e.value.retryable) == (
        "the service answered HTTP 502; try again in a minute",
        "service_unavailable",
        True,
    )


@respx.mock
def test_the_sign_in_page_is_always_the_accounts_host_and_the_listener_this_machine(browser):
    respx.post(f"{A}/oauth/token").respond(json={"access_token": "tok", "token_type": "Bearer"})
    respx.post(f"{A}/keys/cli").respond(json={"email": "alice@example.test"})
    accounts.login(say=lambda s: None)
    assert browser.opened[0].startswith(f"{A}/oauth/authorize?")
    assert browser.asked["redirect_uri"].startswith("http://127.0.0.1:")


@respx.mock
def test_a_token_the_server_will_not_take_is_no_sign_in(browser):
    respx.post(f"{A}/oauth/token").respond(json={"access_token": "tok", "token_type": "Bearer"})
    respx.post(f"{A}/keys/cli").respond(401, json={"detail": "unknown token"})
    with pytest.raises(accounts.Error) as e:
        accounts.login(say=lambda s: None)
    assert e.value.code == "login_refused" and "token" not in config.load()


def _mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


def test_the_file_is_600_in_a_700_directory_and_written_whole(home):
    config.save({"api_key": "mai_sk_a", "email": "alice@example.test"})
    assert _mode(config.path()) == 0o600 and _mode(config.home()) == 0o700
    assert config.load() == {"api_key": "mai_sk_a", "email": "alice@example.test"}
    assert sorted(p.name for p in config.home().iterdir()) == [".lock", "config.json"]


def test_save_replaces_a_symlink_instead_of_writing_through_it(home):
    config.home().mkdir(mode=0o700, parents=True)
    target = home / "elsewhere"
    target.write_text("keep")
    config.path().symlink_to(target)
    config.save({"token": "t"})
    assert target.read_text() == "keep" and not config.path().is_symlink()


@pytest.mark.parametrize("text", ["{not json", "[1, 2]"])
def test_a_corrupt_file_is_an_error_not_an_empty_sign_in(home, text, capsys):
    config.home().mkdir(parents=True)
    config.path().write_text(text)
    with pytest.raises(config.Error, match="config.json"):
        config.load()
    assert cli.main(["whoami"]) == 1 and "config.json" in capsys.readouterr().err


def test_the_keys_and_a_file_session_are_in_the_config_file_at_0600(home):
    config.save(
        {
            "access_token": "tok",
            "api_key": "mai_sk_k",
            "test_api_key": "mai_sk_test_k",
            "email": "alice@example.test",
        }
    )
    assert json.loads(config.path().read_text()) == {
        "access_token": "tok",
        "api_key": "mai_sk_k",
        "test_api_key": "mai_sk_test_k",
        "email": "alice@example.test",
    }
    assert config.path().stat().st_mode & 0o777 == 0o600 and config.load()["access_token"] == "tok"


class Memory(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self):
        self.held = {}

    def get_password(self, service, username):
        return self.held.get((service, username))

    def set_password(self, service, username, password):
        self.held[(service, username)] = password

    def delete_password(self, service, username):
        if self.held.pop((service, username), None) is None:
            raise keyring.errors.PasswordDeleteError(username)


@pytest.fixture
def keyring_held(monkeypatch):
    monkeypatch.setenv("METAPHI_CREDENTIALS_STORE", "keyring")
    monkeypatch.setattr(config, "_usable", True)
    monkeypatch.setattr(config, "_locked_collection", lambda: False)
    held = Memory()
    monkeypatch.setattr(keyring.core, "_keyring_backend", held)
    return held


def test_credentials_are_in_the_keyring_where_one_answers_and_never_in_the_file(home, keyring_held):
    secret = {"access_token": "acc", "refresh_token": "ref", "api_key": "mai_sk_k", "test_api_key": "mai_sk_test_k"}
    config.save({**secret, "email": "alice@example.test", "expires_at": 1.0})
    assert json.loads(config.path().read_text()) == {
        "email": "alice@example.test",
        "expires_at": 1.0,
        "store": "keyring",
    }
    assert set(keyring_held.held.values()) == set(secret.values()) and {s for s, _ in keyring_held.held} == {"kennet"}
    config._held = None
    assert config.load() == {**secret, "email": "alice@example.test", "expires_at": 1.0}
    config.save({"email": "alice@example.test"})  # a sign-out: the keyring's entries go
    assert keyring_held.held == {} and config.load() == {"email": "alice@example.test"}


def test_plaintext_keys_move_to_the_keyring_on_first_read(home, keyring_held, monkeypatch):
    monkeypatch.setenv("METAPHI_CREDENTIALS_STORE", "file")
    config.save({"api_key": "mai_sk_k", "email": "a@x.test"})
    assert "mai_sk_k" in config.path().read_text()
    monkeypatch.setenv("METAPHI_CREDENTIALS_STORE", "keyring")
    assert config.load() == {"api_key": "mai_sk_k", "email": "a@x.test"}
    assert "mai_sk_k" not in config.path().read_text() and list(keyring_held.held.values()) == ["mai_sk_k"]


def test_a_keyring_that_cannot_be_read_without_asking_is_never_asked(home, keyring_held, monkeypatch, capsys):
    config.save({"access_token": "acc", "email": "a@x.test"})
    config._held = None
    for why in ("locked", "file"):
        if why == "locked":
            monkeypatch.setattr(config, "_locked_collection", lambda: True)
        else:
            monkeypatch.setenv("METAPHI_CREDENTIALS_STORE", "file")
        monkeypatch.setattr(keyring_held, "get_password", lambda *a: pytest.fail("asked the keyring"))
        assert config.load() == {"email": "a@x.test"}  # signed out, said once on stderr
    assert capsys.readouterr().err.count("the keyring did not give the saved sign-in") == 1


def test_the_store_is_the_file_on_macos_in_a_home_of_its_own_off_a_terminal_or_with_no_keyring(home, monkeypatch):
    monkeypatch.setattr(config, "_usable", True)
    assert config.store() == "file"  # METAPHI_HOME of its own
    monkeypatch.delenv("METAPHI_HOME")
    for platform, tty, store in (
        ("darwin", True, "file"),
        ("linux", True, "keyring"),
        ("linux", False, "file"),
        ("win32", False, "keyring"),
    ):
        monkeypatch.setattr(config.sys, "platform", platform)
        monkeypatch.setattr(config.sys, "stdin", type("In", (), {"isatty": lambda self, t=tty: t})())
        assert config.store() == store, (platform, tty)
    monkeypatch.setattr(config, "_usable", False)
    assert config.store() == "file"
    monkeypatch.setenv("METAPHI_CREDENTIALS_STORE", "keyring")
    monkeypatch.setattr(config.sys, "platform", "darwin")
    monkeypatch.setattr(config, "_usable", True)
    assert config.store() == "keyring"
    monkeypatch.setenv("METAPHI_CREDENTIALS_STORE", "file")
    assert config.store() == "file"


def test_every_change_to_the_configuration_is_made_under_one_lock(home):
    import threading

    config.save({"n": 0})

    def bump():
        for _ in range(20):
            with config.edit() as cfg:
                cfg["n"] += 1

    threads = [threading.Thread(target=bump) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert config.load()["n"] == 80


def test_login_with_api_key_reads_stdin_not_argv(home, monkeypatch, capsys):
    config.save({"api_key": "mai_sk_old", "api_key_from": "login"})
    monkeypatch.setattr("sys.stdin", io.StringIO("mai_sk_piped\n"))
    assert cli.main(["login", "--with-api-key"]) == 0
    assert config.load() == {"api_key": "mai_sk_piped"}
    assert "warning" not in capsys.readouterr().err


def test_login_with_api_key_prompts_without_echo_on_a_terminal(home, monkeypatch):
    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr("sys.stdin", Tty())
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: "mai_sk_typed")
    assert cli.main(["login", "--with-api-key"]) == 0
    assert config.load()["api_key"] == "mai_sk_typed"


def test_login_refuses_what_is_not_a_key(home, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("hunter2\n"))
    assert cli.main(["login", "--with-api-key"]) == 1
    assert "api_key" not in config.load()


def test_a_key_on_argv_is_refused(home, capsys):
    with pytest.raises(SystemExit):
        cli.main(["login", "--api-key", "mai_sk_argv"])
    assert "api_key" not in config.load()
