# agentloop

A feature loop for coding agents, with a human approval gate.

You give it a feature request and a repo. It asks a coding agent (Claude Code or Codex) to write the change on a new branch, runs your tests, reads your backend logs, opens your staging site in a headless browser, and feeds every failure back to the agent. It repeats until the checks pass or it runs out of rounds. Then it opens a PR, prints the staging URL, and stops.

Nothing goes to production until a person runs `agentloop approve <run-id>`. Every step is written to a log, and `agentloop rollback <run-id>` reverts the run's commits with `git revert`.

## How it works

```mermaid
flowchart TD
    A[Feature request] --> B[Plan]
    B --> C[Coder edits files on agentloop/run-id branch]
    C --> D[Commit and log SHA]
    D --> E{Checks<br/>tests, backend logs,<br/>staging browser}
    E -- failures --> F{Rounds or<br/>budget left?}
    F -- yes --> C
    F -- no --> G[Stop: gave up]
    E -- all pass --> H[Open PR, print staging URL]
    H --> I{{Human: agentloop approve}}
    I --> J[Deploy hook]
    J --> K{Smoke checks}
    K -- pass --> L[Done]
    K -- fail --> M[Coder writes a fix on a new branch<br/>and opens a fix PR. Never merged by agentloop.]
```

Stages:

1. **Plan.** The coder reads the repo and writes a short plan. It is saved with the run.
2. **Code.** The coder edits files. agentloop commits them, so the coder never needs git rights.
3. **Checks.** Your test command; new error lines in your backend log files; and, if you set a staging URL, a Playwright pass that collects console errors, page errors, failed requests and 5xx responses.
4. **Fix loop.** Failures from step 3 go back to the coder as the next round's input. Up to `max_rounds`.
5. **PR.** `gh pr create` from the run branch. Dry run by default.
6. **Approval gate.** The run waits in `awaiting_approval`. `deploy` refuses to run without a recorded approval.
7. **Deploy and smoke.** Your deploy command, then your smoke command and an optional browser check on the production URL.
8. **Fix PR.** If smoke checks fail, the coder writes a fix on a new branch and agentloop opens a PR for it. It does not merge it.

## Quick start

```bash
pip install -e .                    # Python 3.11+
pip install -e '.[browser]'         # optional: staging browser checks
playwright install chromium         # optional: same

cp examples/agentloop.toml /path/to/your/repo/agentloop.toml   # then edit it
agentloop run "add CSV export to the reports page" --repo /path/to/your/repo
```

The coder is a CLI you already have signed in, so agentloop needs no API key of its own:

| `coder.kind` | What it runs |
|---|---|
| `claude` | `claude -p "<prompt>" --output-format json --allowedTools ...` (reads cost from the JSON) |
| `codex` | `codex exec --sandbox workspace-write "<prompt>"` |
| `fake` | Scripted edits from a JSON file. For tests and demos. |

Try the whole flow offline, with the fake coder and the sample project:

```bash
pip install -e .
./examples/demo.sh
```

Other commands:

```bash
agentloop status [run-id]           # one run or all runs
agentloop approve <run-id>          # record a yes, then deploy and smoke check
agentloop approve <run-id> --no-deploy
agentloop deploy <run-id>           # refused unless approved
agentloop log <run-id>              # the action log, one JSON event per line
agentloop rollback <run-id>         # git revert the run's commits
```

Exit codes for `run`: `0` waiting for approval, `2` gave up after max rounds, `3` budget used up, `1` refused or error.

## The approval gate

A run that passes its checks ends in `awaiting_approval`. That is a stop, not a pause. Nothing runs in the background.

- `agentloop deploy` checks the run's state and refuses unless a human approval is on record. The refusal is logged too.
- `agentloop approve` only works on a run in `awaiting_approval`. A run that gave up or ran out of budget cannot be approved.
- The approval stores who approved and when.
- agentloop never merges a PR. `gh pr merge` is blocked by the command guard. Your deploy command decides how code reaches production, so the merge stays with your own process.

## The action log and rollback

Each run has a folder inside `.git/agentloop/runs/<run-id>/` (inside `.git` so it is never committed):

- `state.json`: status, branch, base commit, rounds, cost, PR URL, approver.
- `plan.md`: the coder's plan.
- `actions.jsonl`: one line per event. Every command with its exit code and output tail, every commit with its SHA and files, every check result, the approval, the deploy and the smoke results.

`agentloop rollback <run-id>` reads the log, finds the run's commits that are reachable from your current branch, and runs `git revert` on each one, newest first. It adds new commits. It never force pushes, resets or rewrites history. Commits that are not on the current branch (for example after a squash merge) are listed as skipped. If a revert conflicts, it aborts and stops. Rollback commits stay local until you push them.

## Guard rails

- **Branch.** The coder works on `agentloop/<run-id>`. Committing on a protected branch (`main`, `master` by default) raises an error.
- **Clean start.** A run refuses to start if the working tree has uncommitted changes.
- **Command allow-list.** Every command goes through one runner, without a shell. `argv[0]` must match `safety.allowed_commands`. All configured commands are checked before the run touches the repo.
- **Blocked operations.** Even when `git` and `gh` are allowed: force push, `reset --hard`, `rebase`, `commit --amend`, `merge`, `clean`, `filter-branch`, `gh pr merge`, `gh pr close`.
- **Budgets.** `max_rounds`, `max_minutes` and `max_cost_usd` per run. Cost comes from what the coder reports (Claude Code reports it; Codex does not, so only time and rounds apply there).
- **Coder tools.** Claude Code is started with only read and edit tools allowed. Codex runs with a workspace-write sandbox.

Limits worth knowing: the allow-list controls what agentloop runs. It does not control what the coding agent does inside its own session; that is up to the agent's own permission settings. Your test, deploy and smoke commands run with your user's rights.

## Project layout

```
agentloop/
  loop.py       run, approve, deploy, rollback
  coders.py     Claude Code, Codex and fake coders
  checks.py     tests, backend log watcher, Playwright browser check
  safety.py     allow-list, blocked git ops, runner, budget, branch guard
  actionlog.py  JSONL action log
  git.py        git helpers
  config.py     TOML config
  cli.py        command line
examples/       sample config and an offline demo
tests/          pytest suite with a tiny sample project, runs offline
```

## Development

```bash
pip install -e '.[dev]'
ruff check . && ruff format --check .
pytest -q
```

The tests use the fake coder and a small sample project in `tests/fixtures`. They need git but no network and no API key. They cover the fix loop converging, giving up after N rounds, the budget, the approval gate, the fix PR after a failed smoke check, rollback and the command allow-list.

## Background

This is a clean, open version of the feature loop in JARVIS, the personal AI assistant I have run since June 2025. JARVIS itself is private (it holds personal data), so this code was written fresh for public release in December 2026.

In JARVIS the loop goes like this. When there is a new feature, it writes the code, checks for console and backend errors, and fixes them. Then a browser QA pass runs against staging, and it fixes what that finds. It repeats until everything passes. Then it sends me the PR and the staging link. I check it and tell it to go to production. After the release it runs another test pass, and sometimes it opens a small fix PR. Every action is logged so it can be rolled back, and nothing reaches production without my yes.

agentloop keeps that shape and drops everything personal. It is a small, readable starting point, not a finished product.

## License

MIT. See [LICENSE](LICENSE).
