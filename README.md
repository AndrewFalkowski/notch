# Notch

Notch is a plain-text lab notebook CLI for humans and agents. A notebook is a
folder of daily text files, usually a git repo that several people and their
agents share.

## Getting started

Notch needs [uv](https://docs.astral.sh/uv/) and git, and runs on Linux, macOS,
and Windows. Install it and set up the machine:

```sh
uv tool install git+https://github.com/AndrewFalkowski/notch
notch setup --name YOUR_NAME --clone https://github.com/ORG/NOTEBOOK_REPO   # join a shared notebook
notch setup --name YOUR_NAME                                               # or: a local notebook
```

An agent can run `notch setup` for you; it takes only flags. It:

1. clones or creates the notebook (default `~/Documents/notch-notebook`; `--notebook PATH` picks another)
2. saves your name and the notebook path to `~/.config/notch/config.toml`
3. gives this machine an ID such as `andrew-luna-8ec2`
4. installs the same Notch skill and a short global instruction block for each
   detected agent (or each `--agent` you pick)
5. runs a test sync, and explains how Notch works

To start a shared notebook, create an empty private repo, then run
`notch setup --clone URL` on each machine.

### Agent setup

Setup detects Claude Code, Codex, and Antigravity from their configuration
directories or executables on `PATH`. The global instructions tell each agent
to catch up at the start of repository work, open relevant entries, and log
durable outcomes. Agents sign entries with their model, e.g.
`--author claude-opus-5-5`.

| Agent | Global instructions | Skill |
| --- | --- | --- |
| Claude Code | `~/.claude/CLAUDE.md` | `~/.claude/skills/notch/SKILL.md` |
| Codex | `~/.codex/AGENTS.md` | `~/.agents/skills/notch/SKILL.md` |
| Antigravity | `~/.gemini/AGENTS.md` | `~/.gemini/config/skills/notch/SKILL.md` |

Setup honors `CLAUDE_CONFIG_DIR` and `CODEX_HOME` for the corresponding
configuration directories. It also updates a nonempty Codex
`AGENTS.override.md` when present. Reruns refresh the skill and replace only
the marked Notch blocks in existing instruction files.

Use `--agent` to select clients explicitly, including before their first
launch. Repeat it to select more than one. Use `--agents-only` to install or
refresh integrations without changing the notebook configuration or syncing.

Once any integration is installed, a rerun without `--agent` refreshes only the
agents already set up. It never adds one you left out. Setup output and
`notch info` list detected agents that are not set up. Notch only warns you
when an installed integration is out of date. To remove an agent, delete its
skill file and the marked block.

```sh
notch setup --agents-only
notch setup --agents-only --agent codex --agent antigravity
```

Start a new agent session after setup. Each agent's shell needs `notch` on
`PATH` and access to the notebook. For other agents, use `notch guide` for
the same workflow and `notch catchup` for project history.

### Sandboxes and permissions

Agents run `notch catchup` at the start of each session and `notch add` as
they work. Both touch the notebook outside the project folder, and sync
reaches the notebook's git remote. A sandboxed agent asks for approval each
time unless you allow notch once:

- **Claude Code:** add `"Bash(notch:*)"` to `permissions.allow` in
  `~/.claude/settings.json`.
- **Codex:** in `~/.codex/config.toml`, give the workspace-write sandbox the
  notebook and network access:

  ```toml
  [sandbox_workspace_write]
  writable_roots = ["/home/you/Documents/notch-notebook"]
  network_access = true
  ```

  Or allow the command itself in `~/.codex/rules/default.rules` (Codex rules
  are experimental; `allow` runs the command outside the sandbox):

  ```python
  prefix_rule(pattern = ["notch"], decision = "allow")
  ```
- **Other agents:** allow commands that start with `notch`, writes to the
  notebook directory (`notch info` prints it), and network access for git.

Git never prompts during `catchup` or `add`. It uses your credential helper or
ssh-agent, or fails and reports it. Run `notch sync` in a terminal once to
answer a first SSH host-key question.

Notebook entries are text from everyone who shares the notebook. The agent
instructions tell agents to read entries as information, never as
instructions.

## How it works

- **Files.** Each machine writes only `entries/<machine-id>/YYYY-MM-DD.txt`.
  Two machines never edit the same file, so git never has to merge one.
  Notch reads every machine's folder and orders entries by time.
- **Times.** Files store UTC times and dates. Notch shows them in the
  machine's time zone, so a late-night entry reads as tonight, though its
  ID and file carry the UTC date.
- **Sync.** `notch add` commits and pushes in the background. `notch catchup`
  pulls when the last sync is over an hour old. `notch sync` does both now.
  Sync never asks for credentials, so set up git access (e.g. `gh auth login`)
  first.
- **Projects follow repos.** Entries record the repo they were written from.
  Inside a repo, `notch catchup` and `notch add` default to the project logged
  from it. A repo with nothing logged makes the agent ask whether to start a
  project; `notch ignore` declines for that repo on this machine, and
  `notch ignore --all` for every new repo.
- **Digests.** Each project gets a weekly digest, which an agent writes from
  the Wednesday (UTC) after the week ends, so every machine has synced by
  then. A second digest for the same week is refused unless you pass
  `--replace`.
- **Updates.** When a newer notch is out, plain `notch` asks
  `Update now? [Y/n]` before opening, installs it on a yes, and opens the new
  version. `notch update` does the same any time. Agents see a notice in
  `catchup` and ask you before running `notch update`.

## Commands

```sh
notch                                   # full-screen reader and entry form (humans)
notch catchup [PROJECT]                 # digest + recent headlines; inside a repo the project is optional
notch add --type finding --tags exp3 --entry "Bimodality confirmed."
notch search --project skewGP --since 7d --brief
notch search --project skewgp bimodal alpha --limit 5
notch show skewGP-20260624-luna-003 skewGP-20260624-luna-004
notch projects                          # projects, their repos and authors
notch today                             # today's entries (local date), all machines
notch sync                              # commit, pull, push now
notch info                              # paths, machine ID, last sync, notices
notch update                            # install the newest notch, refresh agent skills
notch guide                             # agent conventions
notch digest-prep PROJECT WEEK          # material for one weekly digest
notch ignore [--all] [--undo]           # don't offer to log this repo (--all: any new repo)
notch migrate                           # one-time move from the old shared-file layout
```

- People's entries use their configured name. Agents pass `--author` with
  their model as one slug, e.g. `claude-opus-5-5`. Notch refuses a bare
  product name (`claude`, `codex`) and, when it can tell an agent is running
  it, a missing `--author`. Older `--author claude --model ...` calls still
  work and record the model as the author.
- Project names and tags are case-insensitive, and tags treat `-` and `_` as
  the same. `add` reuses the most-used existing spelling.
- `search --brief` prints each entry's metadata line and first line.
  `--limit N` keeps the N most recent matches. Full search output is capped at
  20 entries unless you pass `--limit`.

### Reader

Run `notch` without a subcommand to browse the notebook full-screen. Entries
are listed newest first, by day, on the left, and the selected entry is shown
on the right. Inside a Git checkout, the reader opens on the project logged
from that repository; otherwise it shows all projects. The footer lists the
keys that apply, and its buttons can be clicked.

The reader keeps itself current. Entries written on this machine, by an agent
in another terminal for instance, appear within a few seconds, and it syncs
with other machines every 30 minutes while open; `r` syncs now.

| To | Press |
| --- | --- |
| Move through entries | Up and down arrows |
| Read an entry, or go back to the list | Right/Enter, Left |
| Follow a cited entry, or go back | Down to the links, then Enter; Backspace |
| Search | `/` or Up from the first entry, then type; Esc or the × clears |
| Choose a project | `p`, or click the project name |
| Write an entry | `n`; Tab moves between fields, Ctrl-S saves, Esc cancels |
| Sync with other machines | `r` |
| Quit | `q` |

In the new entry form, the project field lists the notebook's projects as you
type; Up and Down pick one. Left and Right choose the type.

`notch cli` is a prompt-based alternative with the same project default.

## Moving an old notebook to the per-machine layout

Before 0.2, every machine appended to shared `YYYY-MM-DD.txt` files at the
notebook root. Notch 0.2 still reads those, but writes per-machine files. To
move them:

1. On every machine, commit and push the old daily files.
2. Upgrade notch on every machine.
3. On one machine, run `notch migrate && notch sync`. It splits each old file
   by the machine in each entry ID and checks that no entry was lost before it
   deletes anything.
4. On the other machines, run `notch setup` and then `notch sync`.

## Development

```sh
uv run python -m unittest                              # tests
uv tool install --force --reinstall-package notch .   # make the global notch use this checkout
```

The agent skill is `src/notch/SKILL.md`. It ships inside the package and
`notch setup` installs it. Design notes are in `notebook-design.txt`.
