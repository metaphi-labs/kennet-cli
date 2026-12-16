# kennet

The command line for Kennet, Metaphi AI's RL infrastructure: sign in, twin agent traces, pull task deliveries, follow
runs and run CodeVal.

## Install

```sh
curl -fsSL https://github.com/metaphi-labs/kennet-cli/releases/latest/download/install.sh | sh
```

macOS and Linux, x86_64 and arm64, no root; it needs `ssh-keygen` (OpenSSH), which both have. It checks that the latest
release's `checksums.txt` is signed by Metaphi AI's release key, that the binary matches it and that it starts, then
puts it in `~/.local/share/kennet/versions/<version>/` with `~/.local/bin/kennet` (or `$KENNET_INSTALL_DIR/kennet`) a
symlink to it. It says the line to add if that directory is not on your `PATH`, and at a terminal, asks before setting
Kennet up in the coding agents it finds (`kennet agents install`, below; the answer defaults to no). It never touches an
agent's configuration in CI or without a terminal to ask at, as in a container or a sandbox image;
`KENNET_SETUP_AGENTS=1` answers yes ahead of time, `0` no. Run it again to upgrade. The binary then keeps itself current
(below).

```sh
brew install metaphi-labs/tap/kennet    # Homebrew, macOS and Linux
pip install kennet                      # Python 3.10+, with the library
```

Or download the binary for your platform from the
[latest release](https://github.com/metaphi-labs/kennet-cli/releases/latest), and check `checksums.txt.sig`
(`ssh-keygen -Y verify -n kennet-release`, the key is in `install.sh`) and `checksums.txt`. A binary installed
this way does not update itself; use install.sh for updates.


### Staying current

`kennet --version` prints the version. Once a day `kennet` looks at the releases, on a thread that never holds a
command up, and when a newer one is out says so once, on stderr after the command's output, with the upgrade command
for how this copy was installed:

| Installed with | Upgrade |
| --- | --- |
| `install.sh` | nothing: it updates itself (below), or `kennet update` now |
| Homebrew | `brew upgrade metaphi-labs/tap/kennet` |
| `pip`, `pipx`, `uv tool` | `pip install -U kennet`, `pipx upgrade kennet`, `uv tool upgrade kennet` |
| a release binary put somewhere by hand | the install.sh line above |

The notice is never shown under `--json`, when stderr is not a terminal, in CI (`CI` set), or with
`KENNET_NO_UPDATE_NOTIFIER=1`, and at most once a day.

What install.sh installed updates itself in the background. The new version goes in a
directory of its own, only once its `checksums.txt` carries Metaphi AI's release signature, its archive matches,
and it answers `--version`; then the `kennet` symlink is flipped to it in one rename. A command already running
keeps running on its own version, and old versions are removed once nothing runs them (the last two are kept).
Downloads go to GitHub only. It never touches a Homebrew or pip install, is off in CI, and
`KENNET_DISABLE_AUTOUPDATE=1` turns it off for a pinned version. A failure says nothing on screen; it is a line in
`~/.config/metaphi/update.log`. `kennet update` looks and installs now, or prints the command for any other
install; when it cannot, it says why in one line with the next step (`update_unreachable` is worth a retry; a
signature or checksum refusal is not).

When the service no longer serves your version, every command fails with `upgrade_required` (exit 5), and
`next_step` is the upgrade command above.

## Quickstart (2 minutes)

```sh
kennet login                  # opens the browser to sign in; over SSH, prints a link and a code instead
kennet twin trace.json        # writes trace.twin.json
```

Working through a coding agent? `kennet agents install`, then ask it to twin the file: see
[Driving it from an agent](#driving-it-from-an-agent).

Without a display (over SSH, or Linux with no `DISPLAY`) or with `--device`, `kennet login` prints a link and a
code to enter in a browser on any device, and waits until you approve it there.

`kennet login` signs you in as yourself and hands this machine your organization's keys: a live key (`mai_sk_...`)
and a test key (`mai_sk_test_...`), never printed. The sign-in is a session: an access token good for an hour, renewed
as it ends by a refresh token that changes on every use. Where the keys and the session are kept is chosen at sign-in
and recorded in the config file (`~/.config/metaphi/config.json`, mode 600) as `credentials_store`: `file`, that file;
`keyring`, the OS keyring. `METAPHI_CREDENTIALS_STORE=file|keyring|auto` sets it (read only at sign-in); `auto`, the
default, is the keyring on a Linux terminal with an unlocked Secret Service and the file elsewhere, since the macOS
Keychain asks a person before an updated kennet reads it and an agent cannot answer. To move them, log out and in
again. A keyring that cannot be read without asking someone is never read: kennet stops and says what to do. Logging in
again replaces the keys; `kennet logout` ends the session and revokes them. If your organization has no twinning access yet, the sign-in still
works and says why no key was saved.

`kennet twin trace.json --test` runs on the test key. Test runs go through the same pipeline but cost nothing; files
can be at most 2 MiB and an organization gets one test run in all, so use it on a representative file. Test twins and
live twins never see each other.

## Driving it from an agent

```sh
kennet agents install         # once per machine: every coding agent here now knows this CLI and Kennet's tools
```

That puts two things in each harness it finds on the machine (by its command on the `PATH` or its config directory): the
`kennet` skill, where that harness reads skills, and Kennet's MCP server (`https://kennet.metaphi.ai/mcp/`, for
authoring tasks), the way that harness takes one. A person's own config goes through the harness's own `mcp add` where
it has one that does not stop to sign in, else its config file; `--project` writes this repository's files instead, to
commit for a team, at the root of the repository you are in (never your home directory).

| Harness | Skill (you / `--project`) | MCP server (you / `--project`) | Sign in |
| --- | --- | --- | --- |
| Claude Code | `~/.claude/skills` / `.claude/skills` | `claude mcp add --scope user` / `.mcp.json` | `claude mcp login kennet` |
| Codex | `~/.agents/skills` / `.agents/skills` | `~/.codex/config.toml` / `.codex/config.toml` | `codex mcp login kennet` |
| Gemini CLI | `~/.agents/skills` / `.agents/skills` | `gemini mcp add --scope user` / `.gemini/settings.json` | `/mcp auth kennet` |
| GitHub Copilot CLI | `~/.agents/skills` / `.agents/skills` | `copilot mcp add` / `.mcp.json` | `/mcp auth kennet` |
| Cursor | `~/.agents/skills` / `.agents/skills` | `~/.cursor/mcp.json` / `.cursor/mcp.json` | Cursor's MCP settings |
| opencode | `~/.agents/skills` / `.agents/skills` | `$XDG_CONFIG_HOME/opencode/opencode.json[c]` (or `$OPENCODE_CONFIG`) / `opencode.json[c]` | `opencode mcp auth kennet` |

A folder several harnesses read (`~/.agents/skills`, the [Agent Skills](https://agentskills.io) standard's, and
`.mcp.json`) is written once. `--harness <name>` (repeatable: `claude`, `codex`, `gemini`, `copilot`,
`cursor`, `opencode`) chooses harnesses instead of every one found. Running it again changes nothing. Nothing of
anyone else's is replaced: a skill file kennet did not write stays (`--force` replaces it), and a server named
`kennet` that kennet did not add stays as it is, and a config file that does not parse (or would not, with the
server added) is not written: the row says what to add to it by hand. `kennet agents remove` takes away exactly what
install added: a folder or file another installed harness still reads stays until that one is removed too, and a
file is deleted only when kennet made it. `kennet agents list` says, per harness, what is there. With `--json` each
harness is a row: `skill_state` (`written`, `kept`), `mcp` (`added`, `installed`, `present`, `skipped` with
`mcp_detail`) and `sign_in`; `next_step` is the first `sign_in` that is a command. When no harness got either
piece, it fails (exit 1, `nothing_installed`) with the rows beside the error.

Then ask the agent for what you want: "twin `trace.jsonl` before I send it to the vendor". The skill is a pointer:
it tells the agent to run `kennet skill show`, which prints the guide for the version installed, so the guide never
goes stale. Any other agent can be handed the output of `kennet skill show`. `kennet skill install` is the same as
`kennet agents install`, and `kennet skill remove` as `kennet agents remove`.

The CLI is made to be run by a coding agent (Claude Code and the like) as much as typed. Away from a terminal
nothing waits on a question, and every command takes `--json`: stdout is then the result, or the error object,
alone, and progress goes to stderr. An error that one command clears names it: `Next: <command>` on stderr,
`next_step` in the JSON.

```sh
kennet login --json           # opens the browser; the person approves; waits up to 100 s
kennet whoami --json          # asks the servers: email, organization, balance, and whether each key works
kennet twin trace.json --no-wait --json    # {"id", "status", "next_step": "kennet twins wait twin_..."}
kennet twins wait twin_... --json          # {"output", "id"} once it ends
kennet twins list --json      # the organization's twins, newest first
```

Whatever goes wrong ends in one line on stderr and a next step, never a traceback, and under `--json` in the error
object. A request that never got an answer is `network` (`retryable`, exit 4): `error: can't reach
app.metaphi.ai: the connection timed out`. Anything the CLI did not expect is `internal` (exit 1): one line,
and the path of the debug log (`~/.config/metaphi/debug.log`) to report it with, beside `kennet --version`.

A twin started is the service's, not the terminal's. Ctrl-C, a closed session or `--timeout` stop the waiting, never
the twin, and say how to come back: `kennet twins wait <id>` (add `--test` for a test twin), from any machine
holding the organization's key. `kennet twins get <id>` reads one twin's status; `kennet twins list --limit <n>` lists
more than the newest 10.

`kennet help`, or `--help` after any command, prints what it takes.

## Use it from your servers

A server or CI job has no browser: an owner or admin makes it a key of its own, with `kennet keys create <name>`
(below) or in the console, and hands it over as a secret.

```sh
export METAPHI_API_KEY=mai_sk_...
kennet twin trace.json -o out.json --json
```

`METAPHI_API_KEY` overrides whatever is saved. A key you already have can also be saved with
`kennet login --with-api-key`, which reads it from stdin (or prompts without echo), so it never lands in your shell
history or the process list.

One trace file in, one twinned file out, in the same format. `--json` prints `{"output", "id"}` on stdout, with
progress on stderr. Or from Python:

```python
from pathlib import Path
from metaphi.twin import twin

result = twin(Path("trace.json"), Path("out.json"), api_key="mai_sk_...")
result["output"]  # where the twinned trace was written
```

One key per environment (`prod`, `staging`) or per customer is a good default. Revoking one stops only that key.

### Twin options

| Flag | What it does |
| --- | --- |
| `-o, --output` | Where the twinned trace goes. Default: `<name>.twin<ext>` beside the input. |
| `--out <dir>` | The directory the twin goes in, as `<name>.twin<ext>`; made if missing. |
| `--key-file <path>` | A file holding the consistency key (64 hex characters). The same key gives a person the same stand-in in every trace, so a corpus stays consistent. `KENNET_CONSISTENCY_KEY` is read when no file is named. Default: a fresh key per trace. (`--key <64 hex>` takes it as an argument, where the process list shows it.) |
| `--confidential <org>` | Replaces an organization even though it is public, e.g. your customer. Repeatable. |
| `--test` | Runs on the test key `kennet login` saved: free, small, apart from live twins. |
| `--no-wait` | Starts the twin and returns its id; `kennet twins wait <id>` comes back for it. |
| `--timeout <seconds>` | How long to wait for the twin. The twin goes on past it. |

The organization key comes from `METAPHI_API_KEY`, then the saved key.

People, private organizations, accounts and secrets are always replaced, each with one consistent synthetic value of
the same kind, and the trace keeps its structure.

### Errors

Every error from the service carries a stable `code`. Switch on the code or the exception class, never on the
message. On a failure the CLI prints:

```
error: This organization's prepaid balance is used up; add credits to continue. Nothing was started. (code: out_of_credit, request: req_5f1c...)
```

With `--json`, stdout also gets the error object:
`{"error": {"type", "code", "message", "retryable", "next_step", "request_id"}}`, plus `run_id` when a run failed,
`action_url` when a page fixes it and `retry_after_s` when the service said how long to wait. `next_step` is the
command that clears the error, or `null` when none does. Quote the `request_id` to support.

The exit status says what kind of end it was:

| Exit | Meaning |
| --- | --- |
| 0 | Done. |
| 1 | Failed. |
| 2 | The command line was wrong. |
| 3 | A sign-in or a key is needed (`auth_error`). |
| 4 | The same call may work later: the service is unavailable, a limit is reached, or a wait ran out. |
| 5 | This version is too old for the service (`upgrade_required`); `next_step` upgrades it. |
| 6 | `kennet codeval` needs a person to act: a toolchain is missing, or no test command was found. |

A request that fails in transit or with a retryable error is sent again at most twice, within 5 seconds in all;
a longer `Retry-After` is handed back as `retry_after_s`, not waited out.

From Python, each error `type` raises its own class from `metaphi.errors`. All of them subclass `MetaphiError`:

```python
from pathlib import Path
from metaphi.errors import BillingError, MetaphiError, RateLimitError
from metaphi.twin import twin

try:
    twin(Path("trace.json"))
except BillingError:  # out_of_credit
    ...  # add credit: `kennet credits buy`
except RateLimitError as e:  # rate_limited_concurrent, rate_limited_daily
    ...  # e.retryable is True: try again when a run ends
except MetaphiError as e:
    print(e.code, e.request_id, e.retryable)
```

| Class | `type` | Codes, for example |
| --- | --- | --- |
| `BillingError` | `billing_error` | `out_of_credit` |
| `AuthError` | `auth_error` | `not_signed_in` |
| `RateLimitError` | `rate_limit_error` | `rate_limited_concurrent`, `rate_limited_daily` |
| `InvalidRequestError` | `invalid_request_error` | `invalid_key`, `upload_already_run`, `task_not_found` |
| `RunError` | `run_error` | `twin_unclean`, `not_text`, `too_large`, `session_failed`, `budget_exceeded` |
| `IdempotencyError` | `idempotency_error` | `idempotency_key_reused`, `idempotency_key_in_use` |
| `APIError` | `api_error` | `unavailable`, `balance_unavailable`, `run_unavailable` |

`retryable` says whether making the same call again later may succeed. For a failed run, it means uploading the same
trace again.

The CLI says a few errors itself, each with the command that clears it as `next_step`. They are `auth_error`s,
but for the last:

| Code | When | `next_step` |
| --- | --- | --- |
| `not_signed_in` | no sign-in on this machine, or the server has ended it | `kennet login` |
| `no_api_key` | signed in, but the sign-in was handed no key; the message says why, and `reason` which it is (below). Keys come with a sign-in, so `kennet login` saves them once the organization has access | `null` while your organization waits for approval, and from `login` itself; else `kennet login` |
| `not_manager` | `kennet org members` or `kennet keys` by a person in the organization who is not its owner or admin; the message says their role | `null` |
| `confirmation_required` | `kennet keys revoke` away from a terminal, or under `--json`, without `--yes` | the same command with `--yes` (a revoke by id) |
| `sign_in_required` | `kennet codeval` not signed in for CodeVal away from a terminal, or under `--json` (exit 3, with `sign_in`) | `kennet login --wait 300 --json` |
| `sign_in_pending` | `kennet login --wait` ran out before the person approved (exit 4) | the same command |
| `toolchain_missing`, `test_command_missing` | `kennet codeval` found no toolchain, or no build or test, for a repository (exit 6) | `null`; the same command with `-- <test command>` |
| `schema_refused` | a body `kennet codeval` was about to send is not on the schema; nothing was sent | `null` |
| `no_key`, `ambiguous_key` | `kennet keys revoke` names no live key, or a name several live keys share | `kennet keys list`; the revoke of one by id |
| `secret_destination_required` | `kennet keys create --json` without `--show-secret`: nothing is made | the pipe form |
| `name_taken`, `scope_not_held`, `too_many_keys` | `kennet keys create` with a name a live key holds, a scope the organization does not hold, or at its cap of live keys | `null`; `null`; `kennet keys list` |
| `test_runs_used` | `--test` once the organization's free test run is spent (exit 1) | the same `kennet twin <file>` and flags, live; `--key` is left out |
| `no_invitation` | `kennet org join` found no open invitation from that organization: it expired or was taken back | `null` |
| `invitation_for_another_address` | the invitation `kennet org join` names was sent to another address than the one signed in: `kennet logout`, then `kennet login` as that address | `null` |
| `unreachable` (`api_error`) | the service did not answer (`retryable`) | `null` |
| `service_unavailable` (`api_error`) | a gateway or proxy answered for Metaphi AI (an HTML 502, a captive portal): `the service answered HTTP <status>; try again in a minute` (`retryable`, exit 4, `retry_after_s` when sent) | `null` |
| `interrupted` | Ctrl-C or a signal stopped the command (exit 130; under `--json` the error object says so) | `null` |
| `network` (`api_error`) | no answer from a server at all: the message names the host and why (`retryable`, exit 4) | `null` |
| `internal` (`api_error`) | something the CLI did not expect; `debug_log` beside the error is the file to report it with | `null` |
| `login_expired`, `login_refused` | the sign-in code ran out, or was declined | `kennet login` |
| `upgrade_required` (`upgrade_error`) | the service no longer serves this version (exit 5) | the upgrade command for this install |
| `step_up_required` | a change to the organization's members or keys needs a sign-in more recent than this one | `kennet login` (signs in afresh) |
| `timed_out` (`api_error`) | the wait ended before the twin did; it goes on | `kennet twins wait <id>` |

Any other error the CLI says itself, such as a file that is not there, is a plain `MetaphiError` with `code` `None`.

## Task deliveries

The task sets your organization holds, each a versioned set of Harbor tasks with its images pinned by digest.

```sh
kennet delivery list                         # what you hold, newest first
kennet delivery show <name>@<version>         # tasks, images, download size, what a run asks; --tasks: a line a task
kennet pull <name>@<version>                  # into ./<name>-<version>; run again and it fetches only what differs
kennet pull <name> --to <dir> --dry-run       # the newest version; --to: elsewhere; --dry-run: say, fetch nothing
kennet verify ./<name>-<version>              # against its lock, offline; exit 1 if anything differs
kennet delivery diff <name>@<version> <name>@<newer>    # what changed, and whether a task's grading did
kennet delivery diff ./<name>-<version> <name>@<newer>  # either side can be a pulled directory
kennet registry login                        # sign docker in to your image repository, for an hour; no key is stored
kennet registry token                        # the token alone, for a pull secret or another client
```

`kennet pull` and `kennet verify` are `kennet delivery pull` and `kennet delivery verify`. `kennet registry login
--client <name>` signs in that container client rather than the first of docker, podman and nerdctl it finds.

A pulled delivery is `delivery.lock.json`, `SHA256SUMS` and `tasks/<task>/`. The lock names each task's tree hash
and its images by digest; `verify` needs that directory and nothing else. A version never changes: a fix is a new
version, shown as `newer` by `list`. You run the tasks with Harbor on your own machines.

## Follow a run

```sh
kennet tail acme/tasks <run-id>                  # each trial's timeline, redrawn as it runs
kennet tail acme/tasks <run-id> --trial <name>   # one trial alone
kennet tail acme/tasks <run-id> --plain          # a line per event, for a log; --json: an event a line
kennet tail acme/tasks <run-id> --since 120      # start at that event rather than the first
```

```
<run-id>  18:03  3 trials · 1 ended · 2 running

  my-task__a1b2c3  ░░░░░░░░░░░░░░░░░░░░░░▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓  grading 11:49
                   image cached 0:04 · sandbox 6:06
  my-task__d4e5f6  ░░░░░░░░░░░░░░░░░░░░░█▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓      ✓ reward 0.00
                   image cached 0:04 · sandbox 5:58

  ░ setting up   █ agent   ▓ grading

  a1b2c3 │ step 7/10  score 77.0  420 s
```

A row is a trial on the run's clock: setting its sandbox up (the image read from cache or built, the sandbox
made and its image loaded), the agent, then grading. Under the rows, the last lines its sandboxes wrote. It ends
once every trial has ended and the run is quiet; ^C ends it sooner. A run is your organization's to follow:
anyone else's reads as not there.

### Runs side by side

```sh
kennet tail acme/tasks <run-id> <run-id>                # the same task in two runs, built as it runs
kennet tail acme/tasks <run-id> <run-id> --speed 30     # ended runs played back, each from its own start
```

Two or more runs set side by side, their first trial each. Above, a tower per run standing on one ground: a slab
per stage (image, placing, ready, agent, grading), as tall as its time on a scale every tower shares, the stage
under way growing as the clock runs. Each run has a colour of its own, and its stages are shades of it; red marks a
failed stage, ⏱ an agent stopped at its time limit. Below, a row per stage and a column per run: the device and
size of the sandbox, the image (named, cached or built) and each stage's time, how often placing was retried, the
agent's steps, what the sandbox used (CPU and GPU as they ran, peak memory) and what the trial cost.

```
           run-1                                            run-2

device     A100-80GB                                        A100
           8 CPU · 32 GB                                    8 CPU · 32 GB
image      named 0:00                                       cached 0:01
placing    0:00                                             0:03
ready      0:06                                             0:02
agent      5:01 · 23 steps                                  5:06 · 18 steps
grading    2:20                                             0:03 ✗
cpu        ▆▆▆▆▆▆▆▆▆▆▆▆▆▆▆▆ 5.6/8
memory     peak 4.3/32 GB
gpu        ▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁ 0% · 0.0 GB
cost       $0.70 (model $0.30 · sandbox $0.40)              $0.49 (model $0.23 · sandbox $0.27)
total      7:43                                             5:44
```

## CodeVal

CodeVal is a tool that helps data owners to monetize their private code with a completely private, and local only assessment. It collects data and de identified logs that help Metaphi AI evaluate your data for commercial licensing for AI training

```sh
kennet codeval ./core ./billing
kennet codeval https://github.com/acme/core.git
kennet codeval ./core -- make test
```

One command. It reads each repository's history, sends the profile, then builds and tests exactly what Metaphi AI
asks for (the latest commit, some past commits, single-line edits at named places) in temporary copies on this
machine, in Docker or Podman when one is running, and sends the typed results, batch by batch, until Metaphi AI is
done. It finds the build and test from the repository's CI configuration and build files; when it cannot, give the
test command after `--`, as one shell line. Every run starts by saying:

```
CodeVal measures ./core here and sends Metaphi AI typed measurements: no source code, logs, file paths, author names or commit text. Public dependency names and standard build-file names are included. Exactly what: https://docs.metaphi.ai/kennet/data-licensing/codeval#data-collected
```

### What is sent

Every body is checked against a closed schema before it leaves; a field that is not on it, or a string that is
not a number, an id, a hash or a word from a fixed list, stops the run (`schema_refused`) and nothing is sent.
Names, paths, messages, commands, test names and logs never leave the machine. Where something must be told apart
from its neighbours (a command, a test, a commit subject, a file's content), it is sent as an HMAC under a key made
for that repository and kept on this machine (`key`, mode 0600), so Metaphi AI can see that two are the same but
not what they are.

The profile, sent once per repository:

| Field | What it holds |
| --- | --- |
| `tip`, `roots` | the git ids of the latest commit and of the root commits |
| `git` | counts of branches and submodules, whether LFS is used, the pack size; per tag, its commit's number, whether it is annotated or looks like a release, and for an annotated tag the tagger's time and zone |
| `licenses` | the licence families found, from a fixed list |
| `env` | which CI systems, Docker Compose, devcontainer and Dockerfiles are present, as counts and words from a fixed list of public service images, and which checks beyond tests the CI and build files run, from a fixed list (a race detector, sanitizers, Miri, Valgrind, a fuzz job, mutation testing, a model checker or prover) |
| `agents` | which coding-agent files are present (`AGENTS.md`, `CLAUDE.md`, `.cursorrules` and the like), yes or no |
| `deps`, `private_deps` | dependencies a lockfile resolved from a public registry, by ecosystem and name, and the Go modules a `go.mod` requires directly, by path, whoever hosts them (Go keeps no record of which are public); a count of the rest, which takes every scoped npm package and, when an index of your own is configured (`[[tool.poetry.source]]`, Poetry or pip config, `PIP_INDEX_URL`), every Python package with no source of its own |
| `authors` | per author a number, whether it is a bot, and a number standing for its email domain |
| `dirs` | per folder a number and its parent's number |
| `files` | per file a number, its folder's number, its extension and well-known name from fixed lists, its size, line, comment, indent and token counts, whether it is a CI file, counts of tests, mocks and imports, of call sites of locks, atomics and thread spawns and of outbound service clients constructed, whether it is a migration, a benchmark, a fuzz target or declares a boundary to another language, counts of property-based tests and of proof contracts, and an HMAC of its content |
| `stores` | per table, keyspace, queue, bucket or collection the code names: a number, its kind, whether the repository declares it, and the numbers of the files that write it and that read it; never its name |
| `commits` | per commit, the tip last: a number, its parents' numbers, author and committer numbers, the author's and committer's time and zone as git holds them (a `-0000` zone kept apart), whether it is signed, the lengths of its message, trailer keys and the coding tool a trailer names, whether it reverts or merges, and per changed file its number, status, lines added and deleted, and each hunk's start and length on both sides; the subject as an HMAC |

The results, one per batch:

| Field | What it holds |
| --- | --- |
| `machine` | OS, architecture, CPU count, memory, whether it ran in a container, and the image's digest |
| `toolchain` | each tool used, from a fixed list, with its version number |
| `commands` | whether the build and test came from CI, build files or you, each as an HMAC |
| `services` | how many Compose services were asked for, how many started, how long they took (as a bucket), how many were refused |
| `tip`, `commits` | per build and test run: the step it reached and the class it ended in from fixed lists, the kind of compile error and the compiler codes the shipped tables name (any other as `other`), the exit code, how long it took as a bucket, the sha256 of its log (the log stays here); per test run also counts of tests reported and passed and each test's outcome under the HMAC of its id; for the tip only, coverage per source file number, peak memory and the bytes installed. A tip that did not build or test sends only why, and the batch then runs and sends nothing else; a commit sends its runs or why it has none, never both |
| `blobs` | the git ids of the files Metaphi AI named by number: only source files of at least 1 KiB; an instruction naming any other is refused before anything runs |
| `rules` | the sha256 of the rule pack that read the logs |
| `took` | how long the batch took, as a bucket |

A duration is sent as the index of the last bound at or below it in the schema's list (`x-bounds-ms`: 0, then 100 ms
growing by 10% a step), never the duration itself.

Everything sent is kept, byte for byte, in the repository's state directory under `sent/`, each body under its own
name (`profile-1.json`, `results-1.json`, `results-2.json`, ...), never overwritten; the done line names the folder.

A run is bound to the profile it was filed with. Run again after the tip has moved and it goes on measuring the filed
tip, commits and file numbers, never a new profile. The profile and every Results body carry `key_id`, a keyed hash
of a fixed label under the repository's key. If the filed tip is rewritten away in this clone while the live
measurement is still this clone's, CodeVal sends a profile of the current tip with `restart` set and says in one line that it replaces the earlier measurements of the
repository. If another machine or clone is measuring the repository, it stops with exit 6 (`in_use`) and never
replaces that on its own: continue there, or run the same command with `--restart`. A restart replaces this clone's
record only once Metaphi AI takes it; refused (as past the most restarts a run takes), the clone stays as it was. Each clone keeps its own run
record; the key is one per repository on this machine. Only the tip's own history is sent, the tip last; other
branches are not.

A tip whose build or any test run ends in this machine's environment (the network, memory or disk, time, permissions)
is sent once, as that class, and CodeVal then stops with exit 6 (`environment`) naming what to fix; such an end is
never kept, so the next run measures the tip again. A tip whose build and tests take longer than the batch's minutes ends the run, and
CodeVal says so and finishes.

Why a build or test failed is read here, by rules shipped with this release. CodeVal turns on the toolchain's
structured output where the command names the tool (`go test -json`, cargo `--message-format=json`, pytest JUnit XML,
Jest `--json`, Bazel's build event file, and GCC 13+ SARIF for CMake and configure builds) and reads the reports
Surefire and Gradle write anyway. What those do not say is read from the log by the rule pack
(`metaphi/data/codeval_rules.json`): patterns and templates mapped to a fixed list of classes, environmental ends from
the exit code, signal, wall clock and memory limit, and tables of compiler codes, where an unknown code counts as
`other`. Only the step, class, kind and table codes leave the machine, and each Results body names the pack by its sha256 (`rules`). Metaphi AI
never sends rules; a new rule is a new release. No model is used.

### Signing in

CodeVal always signs in with a browser code; the keys it hands this machine hold what the organization holds, and
CodeVal needs `kennet:codeval:write` among them. When the organization has not opened CodeVal and the person is not
an owner or admin, it stops with exit 6 (`codeval_not_open`) and prints the step the sign-in service gave, word for
word (an owner or admin runs `kennet login` once); with no such step, `insufficient_scope`. At a terminal it opens the page
(`--no-browser` only prints it) and waits. Away from a terminal, or under `--json`, it starts the code and stops at
once with exit 3:

```json
{"error": {"type": "auth_error", "code": "sign_in_required", "next_step": "kennet login --wait 300 --json"},
 "sign_in": {"verification_uri": "https://app.metaphi.ai/device", "user_code": "WDJB-MJHT",
             "verification_uri_complete": "https://app.metaphi.ai/device?user_code=WDJB-MJHT", "expires_at": "..."},
 "sends": "https://docs.metaphi.ai/kennet/data-licensing/codeval#data-collected"}
```

An agent relays the link and code to the person word for word, then runs `kennet login --wait 300 --json`. That
waits for the approval and prints `{"email", "org", "org_name", "scopes", "next_step"}`, where `next_step` is the
same `kennet codeval` command; it exits 4 while still waiting. Running the command again reuses the code still
pending. A denied or expired code exits 3: `Nothing was sent. Run the same command for a new code.`

| Exit | Meaning | Next |
| --- | --- | --- |
| 0 | done | the run id is the reference |
| 3 | sign-in needed, denied or expired | relay the link and code; run `next_step` |
| 4 | still waiting for the sign-in, or the service asked to try later | run `next_step` again |
| 1 | failed | show the error |
| 5 | this version is too old for the service | upgrade |
| 6 | a person must act: no toolchain, or no test command found | ask them; rerun with `-- <test command>` |
| 6 | `codeval_not_open`: the organization has not opened CodeVal | relay the message word for word; an owner or admin runs `kennet login` once, then run the same command |

### Runs that take hours

After sign-in and the profile, the run goes on in the background, as a per-user job of
the platform's service manager: a launchd agent in `~/Library/LaunchAgents` on macOS, a systemd user unit on Linux
(lingering is turned on for the user so it outlives the login), else a detached process. The job is the same command
with `--wait`; it outlives the terminal, sleep and a reboot (launchd starts it again at login, systemd at boot), and
removes itself when the run ends. Its log is `logs/background.log` in the clone's state folder. At a terminal,
`kennet codeval` stays on a live view of the run until it ends: a bar of its work done, the most time it may still take
at the pace measured on this machine, and a line for each kind of work. Ctrl-C closes the view and the run goes on. Run `kennet codeval` again to bring the view
back; with `--json`, or with no terminal, it prints where the run stands and returns. It starts nothing. `kennet codeval
stop` stops it: what is running ends, and its containers and networks are removed. `--wait` keeps the whole run in
the foreground, for CI and scripts; Ctrl-C or SIGTERM stops it the same way.

Each finished commit and edit is kept in `checks.jsonl` as it finishes. If a run stops (stopped, killed, or a
detached process after a reboot), run the same command again: it asks Metaphi AI where the run stands, reads back what
finished, and runs nothing twice. The machine is kept awake while it runs (`caffeinate` on macOS, `systemd-inhibit` on
Linux).
The latest commit is built first, alone; the rest run side by side, sharing dependency caches, with the same image
and environment for the before and after of each commit. A run that looks unstable is run again alone, and both
attempts are kept.

Builds and tests run with a fixed set of environment variables (`PATH`, `HOME`, locale and the like), never your
keys or cloud credentials. Containers run with all but a few file-ownership capabilities dropped, no new privileges,
a process limit, CPU and memory limits, and a network of their own for the run. Services a repository declares in
Docker Compose start on that network; a service asking for privileged mode, the host's network or process
namespace, added capabilities, devices or a bind mount outside the repository is not started. Test commands see
`KENNET_TESTS`, `KENNET_JUNIT` (a directory for JUnit XML) and `KENNET_JOBS` (how many jobs to run at once).

`kennet mnda` shows your organization's mutual NDA with Metaphi AI, and `kennet mnda sign` makes one and opens it to
sign in the browser (`--no-browser` prints the link). `kennet agents install` gives coding agents the `kennet-partner` skill, the guide to CodeVal.

## Your organization

`kennet whoami` asks the servers who you are: each organization you are in, with your role and what it may do, what you
may spend now (`you:`: what is left under your monthly limit or the organization's balance, or no limit), the balance
when you may see it, and which key calls run on (the saved one, or `METAPHI_API_KEY`), by its last four characters. It
asks the service whether each key works, and exits 0 only when the one in use does.

Signing in gives you an organization of your own. `kennet whoami` lists the invitations other organizations have sent
you, and one is accepted with:

```sh
kennet org join acme          # or the invitation's id, inv_...; you join in the role it names, and its keys are saved
```

A team makes its own: `kennet org create "Acme Robotics"`. You own it. During the private beta Metaphi AI approves
each new organization; you are mailed when yours is, and `kennet login` then saves its keys, with no second sign-in.
`kennet whoami` says so while it waits.

A sign-in handed no key clears the keys and organization saved before it and keeps why, so `kennet whoami` says that
reason again rather than a refused key. When a saved key is refused, `kennet whoami` says why from what it may read
(a key replaced by a sign-in elsewhere), and changes no key; `kennet login` then says the rest.

A sign-in the server has ended is an error, not a name read back from a file.

Owners and admins manage the organization's members from here:

```sh
kennet org request kennet:delivery --reason "evals"  # ask for more; with no scope, what you asked for so far
kennet org domain add example.com                   # prints a TXT record; then `kennet org domain verify example.com`
kennet org members                              # members and open invitations, with each one's role
kennet org members add bob@example.com             # in as a member; --role owner|admin|billing|member
kennet org members role bob@example.com admin      # change a member's role
kennet org members remove bob@example.com          # take them out, or take back their invitation
```

An address on a domain your organization claims joins at once. Any other address is mailed an invitation, which
the person accepts signed in as that address, within a week. Only an owner makes, changes or removes an owner,
and the organization always keeps one. A change needs a recent sign-in: when yours is too old, `kennet` offers a
fresh one at a terminal and tries again; elsewhere it fails with `step_up_required` and `kennet login` signs in
afresh. `--org <id>` chooses the organization when you manage several.

And its service keys, the ones CI and servers call with (also on the console's keys page,
<https://app.metaphi.ai/console>):

```sh
kennet keys list                                # live keys: name, id, last four, scopes, last use; --all adds revoked
kennet keys create github-ci | gh secret set METAPHI_API_KEY   # all the org holds; --scope less, --test
kennet keys revoke github-ci                    # by name or id; asks first at a terminal, --yes elsewhere
```

`create` shows the key once: at a terminal with a warning, and down a pipe alone on stdout, so it goes straight
into a secret store (what it made and the warning are on stderr). `--json` carries it only with `--show-secret`;
without the flag it makes nothing (`secret_destination_required`).
Metaphi AI keeps only its hash. Like a change to members, it needs a recent sign-in.

## Credits

Each completed trace draws your organization's credit; a run that fails costs nothing. When the balance
reaches zero, new runs are refused until credit is added.

```sh
kennet credits                       # the balance (owners, admins and billing members)
kennet credits buy --amount 200      # pay through Stripe Checkout in the browser; waits until it lands
kennet credits buy --no-browser      # print the Checkout link instead of opening it
kennet spend                         # this month: models by model, sandboxes by supplier and GPU, each run
kennet spend --month 2026-10 --org acme    # another UTC month; your spend in one organization alone
```

Only owners and billing members can buy; a billing member sees the balance and buys credit, nothing else.

### Running out of credit

When `kennet twin` is refused with `out_of_credit` at a terminal, and you may buy for your organization, it offers to
add credit there and then, opens Stripe Checkout, and carries on with the same run once the payment lands:

```
$ kennet twin trace.json
acme is out of credit.
Add credit now? Amount in $ [100]:
Pay in the browser:
  https://checkout.stripe.com/c/pay/...
Paid. acme: balance $100.00
uploaded trace.json (48,112 bytes)
```

Enter takes $100; `n` or Ctrl-C declines. The run is retried once, under the Idempotency-Key of the first attempt, so
it can never start twice. If you may not buy, it names who can and where.

In CI, a pipe or with `--json` nothing is asked. The command exits 1 with the error and one more line on stderr:

```
Add credit: https://app.metaphi.ai/console?add=credit  or run: kennet credits buy --amount <amount>
```

With `--json` the error object carries the same two things: `action_url`, the page, and `next_step`,
`kennet credits buy`, which prints a Stripe Checkout link and waits until it is paid.

The library never prompts: `twin()` raises `BillingError`, whose `action_url` is the add-credit page when the service
sent one.

## Configuration

| Variable | Default |
| --- | --- |
| `METAPHI_API_KEY` | the key saved by `kennet login` (or `kennet login --with-api-key`) |
| `METAPHI_API` | `https://api.metaphi.ai/v1/kennet`, the Kennet API |
| `METAPHI_ACCOUNTS` | `https://app.metaphi.ai`, where you sign in and manage organizations and keys |
| `METAPHI_HOME` | `~/.config/metaphi` (directory mode 700, config file mode 600) |
| `METAPHI_TWIN_TIMEOUT` | `7200`: seconds `kennet twin` waits for its twin to end (`--timeout` per call) |
| `METAPHI_ALLOW_CUSTOM_HOST` | unset: the CLI talks only to `https://*.metaphi.ai`; `1` allows another https host |
| `KENNET_NO_UPDATE_NOTIFIER` | unset: `1` turns the daily new-release notice off |
| `KENNET_DISABLE_AUTOUPDATE` | unset: `1` stops the release binary from updating itself |

Sign out with `kennet logout`. It ends this sign-in everywhere it is used, revokes the keys `kennet login`
handed out, and clears the saved keys from this machine.
