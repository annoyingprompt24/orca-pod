<p align="center"><img src="orch/static/logo.svg" width="88" alt="Orca Pod logo"></p>
<h1 align="center">Orca Pod</h1>
<p align="center">A collaborative kanban where a pod of <a href="https://claude.com/claude-code">Claude Code</a> agents does the work.</p>

One planner agent breaks a goal into tasks, and worker agents (`claude -p` subprocesses) run them in parallel,
each on its own git branch. A local web board shows progress, and it is where a person approves the work, opens
pull requests and merges. Pure Python standard library, no dependencies. MIT licensed.

Works on Windows, macOS and Linux. Requirements: Python 3.10+, [Claude Code](https://claude.com/claude-code)
(`claude`) logged in with your subscription or an API key, and `git` (optional, enables parallel work).
Tailscale is only needed to share boards with other people (coming; see [docs/multi-user.md](docs/multi-user.md)).

## Install and start

Install [Claude Code](https://claude.com/claude-code) and Python 3.10+, then:

    # macOS / Linux
    curl -fsSL https://raw.githubusercontent.com/annoyingprompt24/orca-pod/main/install.sh | sh
    # Windows (PowerShell)
    irm https://raw.githubusercontent.com/annoyingprompt24/orca-pod/main/install.ps1 | iex

    orcapod                # opens the project overview in your browser

The installer needs no admin rights: it puts the latest release in a per-user folder (`~/.local/share/orca-pod/app`,
`~/Library/Application Support/orca-pod/app` or `%LOCALAPPDATA%\orca-pod\app`) and adds an `orcapod` command (and the short alias `orch`).
Other ways: `pipx install git+https://github.com/annoyingprompt24/orca-pod`, or run `python -m orch` from a clone.

On the first start a setup wizard asks your name,
checks Claude Code, git and Tailscale (with the install command for your OS for anything missing), and sets
defaults. `orcapod doctor` runs the same checks in a terminal.

## Updates

Orca Pod checks GitHub for a new release once a day (turn it off in Settings). When there is one, the overview shows a
banner with **What's new** (the release notes) and **Update now**, which downloads the release, checks its SHA256,
installs it next to the current version, and restarts Orca Pod on the same port; the page reconnects by itself and
running projects start again. If agents are running you are asked first, since they are stopped and their tasks
re-run after the restart. **Settings → Roll back** returns to the previous version (the last three are kept).
Boards and settings are untouched by updates; older boards are upgraded automatically when opened.

From a terminal: `orcapod version` (check), `orcapod update` (install; takes effect on the next start).
Copies installed with pip/pipx or run from a git clone are told when a new version exists and how to upgrade
(`pipx upgrade orca-pod` / `git pull`) instead of updating themselves. For a private repo, connect GitHub first:
the check and download then use your GitHub sign-in.

## Publishing a release (maintainers)

1. Bump `__version__` in `orch/__init__.py`, commit, then tag and push: `git tag v0.4.0 && git push origin v0.4.0`.
2. `.github/workflows/release.yml` checks the tag matches the version, runs a smoke test, builds
   `orca-pod-<version>.zip` (the `orch/` package, `launcher.py`, README, LICENSE, docs) plus `SHA256SUMS`, and publishes the GitHub
   release with generated notes. Edit the release text on GitHub to change what **What's new** shows.

## Project overview

The overview (`http://127.0.0.1:8765/`, also reached by clicking **Orca Pod** on any board) lists every project
on this computer: **Running · offline (local)**, **Paused** (on disk, not running) or **Folder missing**. From there:

- **New project**: name, folder (default *Documents/Orca Pod Projects*), an optional first scope, and a git repo
  with an initial commit so agents can work in parallel. It starts and opens the board.
- **Add existing folder**: any folder; a board is created in `.board/` if it has none.
- **Start…** asks how to run it: *Offline (local)* now, *Online, hosted by me* once sharing lands.
- **Join board** (6-digit code from the host) and online hosting arrive with board sharing.
- **Settings**: your name, where new projects go, agents per project, whether agents start automatically, and
  the tool checks.

Projects that were running when Orca Pod closed start again next time. Settings and the project list live in
`~/.config/orca-pod` (Linux), `~/Library/Application Support/orca-pod` (macOS) or `%APPDATA%\orca-pod` (Windows);
set `ORCH_HOME` to use another folder.

To start one project straight from a terminal (no browser): `orcapod -C /path/to/project serve --run`.

Then, in the board:

1. **Scope** – write the shared brief (goals, constraints, conventions). Every agent receives it.
2. **Plan with agent** – enter a goal; the planner adds tasks to **backlog**.
3. Review the cards, edit as needed, drag the ones you approve to **ready**.
4. Workers run ready tasks whose dependencies are done. Watch the **Output** pane under the board.
5. Finished tasks land in **review**. Open a card, read the summary and log, then **Approve** (-> done)
   or **Reject** (-> ready, the agent tries again with a note that earlier work may exist).

Workers are paused unless you pass `--run` or click **Start workers**. The **Advisor** button opens a chat panel
(see below), and the strip under the header lists what currently needs your attention.

## Journal, history and project id

Every change to the board (task created, field changed, deleted; scope or settings edited) is appended to
`.board/journal.jsonl` with who made it (`by`) and when. The task files, `scope.md` and `settings.json` are rebuilt
from the journal, and each task dialog shows its **History**. `by` is your name (`$ORCH_USER`, else git
`user.name`, else your login), `agent:<you>` for your workers, `planner` or `advisor`.
`.board/project.json` holds the project's id, which stays the same on every machine that shares the board.
Boards made before the journal are imported automatically on first start. Task ids are never reused.
See [docs/multi-user.md](docs/multi-user.md) for the plan to share boards between people over Tailscale.

## Statuses

| Status    | Meaning                                                                    |
|-----------|----------------------------------------------------------------------------|
| `backlog` | Proposed (usually by the planner). Not run until a human moves it to ready. |
| `ready`   | Approved. Runs as soon as every task in `deps` is `done` and a slot is free. |
| `running` | An agent is working on it.                                                 |
| `blocked` | The agent stopped to ask a question (`question`). Answer it and the task returns to `ready`. |
| `review`  | Agent finished; waiting for human approval. Does **not** unblock dependents. |
| `done`    | Approved. Unblocks dependents. (`--auto-approve` skips `review`.)           |
| `failed`  | The agent errored. `error` has the reason. Drag back to `ready` to retry.   |

Any status can be changed by dragging a card or via the API.

## Task format

Tasks are JSON files at `.board/tasks/T-nnn.json` in the target project:

```json
{
  "id": "T-002",
  "title": "Implement login endpoint",
  "description": "What to do and the acceptance criteria.",
  "status": "backlog",
  "deps": ["T-001"],
  "inputs": ["docs/auth-spec.md", "Use bcrypt for hashing"],
  "outputs": ["src/auth.py", "notes on the token format"],
  "summary": "",
  "error": "",
  "branch": "",
  "attempts": 0,
  "question": "",
  "draft": "",
  "qa": [],
  "auto_advance": null,
  "flag": "",
  "created": 1767000000.0,
  "updated": 1767000000.0
}
```

| Field                | Notes                                                                                          |
|----------------------|------------------------------------------------------------------------------------------------|
| `id`                 | `T-` plus digits. Assigned by the store; never edit.                                           |
| `title`, `description` | Write the description as a self-contained brief: the agent sees only the scope, this task and its upstream tasks. |
| `deps`               | Task ids that must be `done` first. Their `summary` and artifact paths are given to the agent. |
| `inputs`             | Free text: files to read, facts, decisions. Included verbatim in the prompt.                   |
| `outputs`            | What the task must produce. Included in the prompt as required outputs.                        |
| `summary`            | Set by the system from the agent's final message.                                              |
| `error`, `branch`, `attempts` | Set by the system (failure reason, `task/T-nnn` branch, number of runs).              |
| `auto_advance`       | `null` follow the board setting, `true` go straight to `done` when finished, `false` wait in `review`. |
| `flag`               | Set by the issue monitor to the issue it already raised (e.g. `failed#2`); don't edit.         |
| `question`, `draft`, `qa` | Worker question while `blocked`, the advisor's suggested answer, and the answered Q&A pairs. Answers are passed to the agent as clarifications on its next run. |

Good tasks are small (one focused session), have clear acceptance criteria, and name their inputs and outputs
so later tasks can build on them.

## How agents share context

Everything lives under `.board/` in the project:

    .board/
      scope.md             shared brief, injected into every agent's prompt
      tasks/T-nnn.json     task records (above)
      artifacts/T-nnn/     files a task produces for others (notes, specs, data)
      logs/T-nnn.log       condensed per-task agent log (appended across attempts)
      events.log           global activity feed shown in the Output pane
      advisor.jsonl        advisor chat history (including issue alerts)
      settings.json        board settings: auto_advance, auto_triage
      worktrees/T-nnn/     per-task git worktrees (git-ignored)

A worker's prompt contains: the scope, its task, its inputs/outputs, and for each dependency the summary plus
a list of that task's artifact files. Workers are told to write anything other agents may need into
`.board/artifacts/<its id>/`, make code changes in their working directory, and finish with a short summary.

If the project is a git repo with at least one commit, each task runs in its own worktree on branch
`task/T-nnn` (so parallel tasks do not collide) and the concurrency limit (`-j`, default 2) applies.
Otherwise tasks share the project folder and run one at a time; the header then shows a **Make initial commit**
button. It lists the files first (and warns about likely secrets such as `.env` or keys), then runs `git init`
if needed, `git add -A` and `git commit`. The board's own `.board/` folder is excluded through
`.git/info/exclude`, so your `.gitignore` is not modified. Parallelism switches on immediately, no restart.
The button refuses while an agent is running, since agents edit the shared folder until a commit exists. When an agent
finishes, Orca Pod commits whatever it left uncommitted to the task's branch (`T-nnn: <title>`, with the summary).
Plain **Approve** does not merge; use the GitHub pull request flow below, or merge the branch yourself.

## GitHub: publish, pull requests, merge

GitHub is optional and goes through the GitHub CLI (`gh`), which keeps your token in the OS credential store;
Orca Pod never stores it. **Connect GitHub** (overview header, Settings or the setup wizard) shows a one-time code,
opens github.com/login/device, and waits for you to approve. Pushes, pull requests and merges are then made under
your own account. Your global git config is not changed (Orca Pod passes gh as a one-off credential helper).

- **Clone** a repo when creating a project (*Or clone from GitHub*), or **Publish** an existing project from the
  board's **GitHub** button (creates a private repo by default and pushes main). The same dialog shows how main
  compares to GitHub and has **Fetch** and **Pull** (fast-forward only; it never makes a merge commit for you).
- In a finished task's dialog: **Push and open pull request** commits leftover changes, pushes `task/T-nnn` and
  opens a draft PR with the description and agent summary. The card then shows `PR #n` with draft, checks
  (passing / failing / pending), review state or conflicts; status refreshes every minute and with **Refresh**.
- **Approve and merge** marks the PR ready if needed, squash-merges it on GitHub, removes the task's worktree and
  branches, pulls main, and moves the task to done, so dependent tasks start from the merged code. A PR merged on
  GitHub directly also moves its task to done.
- **Update from main** merges the latest main into the task branch. If that conflicts (or the PR shows
  conflicts), **Send conflicts to agent** returns the task to ready with instructions to merge and resolve in its
  worktree; when it finishes, merge again.

## Who is online

The avatars next to the project name show who is on the board: green online, amber idle (tab in the background
or not seen for a while), grey offline (people who changed the board before, from the journal). Hover for name,
GitHub account, machine, agents running and when they were last seen. Today that is you; once boards are shared
(docs/multi-user.md) everyone connected to the host appears here.

## Auto-advance

When an agent finishes, the task goes to `review` and waits for you, or, with **auto-advance**, straight to `done`
so its dependents can start. Set it board-wide with the **Auto-advance** checkbox in the header (saved in
`.board/settings.json`; `serve --auto-approve` turns it on at startup), or per task in the task dialog under
*When finished* (follow the board setting / auto-advance / require approval). A task's own setting wins.
Moving a card out of `backlog` into `ready` is always your decision.

## Orbs and issue flags

Small glowing orbs in the corner of a card show what is happening (legend in the Output bar):

| Orb      | Meaning                                                                                              |
|----------|------------------------------------------------------------------------------------------------------|
| green    | running                                                                                              |
| orange   | next up: ready, all dependencies done, and a worker slot is free (shows even while workers are paused) |
| red      | issue: the task `failed`; or it is `running` with no output for 15 minutes (stalled); or it has been attempted 3+ times and is still not done |

A task waiting on a failed dependency has no orb of its own; the failed one does, and the attention strip lists it.
Blocked tasks (waiting for your answer) keep their amber border and are handled through the question flow below.

**Red flags the advisor.** A background monitor checks every 5 seconds. For each *new* issue it records a `flag` on
the task, posts an alert in the advisor chat, and has the advisor read the task's error and log tail, say what most
likely went wrong, and propose fixes as buttons (retry, add a prerequisite task, clarify the scope). Each issue is
flagged once (a second failed attempt counts as new), and the flag clears when the problem goes away. The
Advisor button shows a red dot for alerts you have not opened. When the server starts on an existing board, issues
that already exist are marked but not investigated, so you do not get a burst of model calls. To switch the
automatic investigation off, set `"auto_triage": false` in `.board/settings.json` (orbs and alerts still appear).

## Advisor and worker questions

**Worker questions.** Workers are told to stop and end with `QUESTION: <question>` only when they need a decision
or fact only a human can give. The task moves to `blocked`, and the advisor drafts an answer from the scope,
the other tasks and the project files. Open the card, edit the draft (or write your own), and press
**Send answer**; the task goes back to `ready` and the agent re-runs with your answer as a clarification.

**Advisor chat.** The advisor knows the scope, every task, and recent activity, and can read project files. Ask it
about status ("Brief me"), risks, or what to do next. It is read-only: when it suggests a change (add a task,
change a status, append to the scope, answer a blocked task) the suggestion shows up as a button, and nothing
changes until you click it. Task summaries and logs are written by other agents, so the advisor treats them as data.

**Attention strip.** Computed without a model call: blocked questions, tasks awaiting review, failures, ready
tasks stuck behind unfinished upstream work, paused workers, and a backlog that needs approval.

## Archiving the board to GitHub

**Archive to GitHub** (header) backs up the board, not your project code, so tasks, scope, logs, artifacts and
advisor chat are available from anywhere. `.board/` becomes its own git repo, separate from the project's history
(which already excludes it). The first click asks for a repo name and visibility and creates the repo with
`gh repo create` (private by default; `gh` must be logged in with the `repo` scope). Later clicks commit whatever
changed and push. `.board/worktrees/` is never included.

The dialog lists the files and warns about likely secrets (`.env`, keys, anything named `secret`/`credentials`).
Agent logs and artifacts can contain sensitive text, so keep the repo private unless you have checked. Files over
50 MB are refused (GitHub's hard limit is 100 MB).

To use the board on another machine: `git clone <repo-url> <project>/.board`, then
`orcapod -C <project> serve`. Task branches (`task/T-nnn`) belong to the project repo and are not part of the archive;
push those with normal git if you want them in the cloud too.

## CLI

    orcapod [start] [--port N] [--no-browser]       project overview (default command)
    orcapod doctor                                  check Claude Code, git and Tailscale
    orcapod version | orcapod update                check for / install a new release
    orcapod -C <project> init                       create .board/
    orcapod -C <project> plan "goal" [--ready]      planner fills the backlog (--ready skips approval)
    orcapod -C <project> add "title" -d "description"  add a task by hand (lands in backlog)
    orcapod -C <project> list                       print tasks
    orcapod -C <project> archive [--repo NAME] [--public] [-y]   commit the board and push it to GitHub
    orcapod -C <project> serve [--port 8765] [-j 2] [--run] [--auto-approve]   start one project

`-C` defaults to the current directory. If the port is taken the server uses the next free one and prints the URL.
`serve` adds the project to the overview list.

## HTTP API (for scripts and agents)

The server listens on `127.0.0.1` only. Bodies and responses are JSON. Project endpoints below are under
`/p/<project-id>` (the id is in `.board/project.json` and in the board's URL), e.g. `/p/<id>/api/state`.
Requests that change something must send `Content-Type: application/json`; requests from other websites
(another `Origin` or `Host`) are refused, so pages open in your browser cannot drive your agents.

App endpoints: `GET /api/app/overview`, `GET /api/app/checks`, `GET /api/app/github`,
`POST /api/app/github/login|cancel|logout`, `GET /api/app/update[?force=1]`,
`POST /api/app/update/apply|rollback` `{force?}`, `POST /api/app/settings`,
`POST /api/app/projects` `{name, parent?, git?, scope?, start?}`, `POST /api/app/projects/add` `{path}`,
`POST /api/app/projects/<id>/start|stop|forget|open`.

| Method & path                   | Body / query                                              | Effect                          |
|---------------------------------|-----------------------------------------------------------|---------------------------------|
| `GET /api/state`                | –                                                         | scope, tasks, runner, planner state, `orbs` (`{id: {color, why}}`), `settings`, `attention` |
| `POST /api/tasks`               | `{title, description?, deps?, inputs?, outputs?, status?}` | create a task                   |
| `PATCH /api/tasks/T-nnn`        | any task fields except `id`/`created`                     | update (e.g. `{"status":"ready"}`) |
| `DELETE /api/tasks/T-nnn`       | –                                                         | delete; removes it from others' `deps` |
| `GET /api/tasks/T-nnn/log`      | –                                                         | `{log}`                         |
| `GET /api/tasks/T-nnn/history`  | –                                                         | `{history}`: journal events for the task |
| `GET /api/journal?after=<seq>`  | –                                                         | `{events}` with `seq` > after   |
| `GET /api/project`              | –                                                         | project id and name, local user and host |
| `GET /api/events?after=<bytes>` | –                                                         | `{lines, next}` – poll with `next` |
| `POST /api/scope`               | `{scope}`                                                 | replace `scope.md`              |
| `POST /api/plan`                | `{goal}`                                                  | run the planner (async, 202)    |
| `POST /api/runner`              | `{enabled: bool}`                                         | start/pause workers             |
| `POST /api/settings`            | `{auto_advance?, auto_triage?}` (booleans)                | change board settings           |
| `GET /api/advisor`              | –                                                         | `{messages, busy, error}`       |
| `POST /api/advisor`             | `{text}`                                                  | ask the advisor (async, 202)    |
| `POST /api/advisor/apply`       | `{action}` from a message's `actions`                     | apply a proposed change         |
| `POST /api/tasks/T-nnn/answer`  | `{answer}`                                                | answer a blocked task -> ready  |
| `POST /api/tasks/T-nnn/draft`   | –                                                         | ask the advisor to draft an answer (async) |
| `GET /api/archive`              | –                                                         | files, warnings and remote for the next archive |
| `POST /api/archive`             | `{repo?, visibility?}` (`private`/`public`)               | commit the board and push (creates the repo on first use) |
| `GET /api/git`                  | –                                                         | files an initial commit would include |
| `POST /api/git/init`            | –                                                         | init + initial commit, enable worktrees |
| `POST /api/open`                | `{task?}`                                                 | open project or task folder     |
| `GET /api/state?client=<id>&idle=0\|1` | –                                               | as above; also records the viewer for `members` |
| `GET /api/github`               | –                                                         | `{account, repo}`: sign-in and repo / ahead / behind |
| `POST /api/github/publish`      | `{name?, visibility?}`                                    | create the GitHub repo and push |
| `POST /api/github/fetch`, `/pull` | –                                                       | fetch; fast-forward main        |
| `POST /api/tasks/T-nnn/pr`      | –                                                         | commit, push, open draft PR (or refresh an open one) |
| `POST /api/tasks/T-nnn/pr/refresh`, `/pr/ready` | –                                         | update PR status; mark ready for review |
| `POST /api/tasks/T-nnn/merge`   | –                                                         | squash-merge, clean up, pull, -> done |
| `POST /api/tasks/T-nnn/resolve` | –                                                         | merge main into the branch, or send conflicts to the agent |

Prefer the API or CLI over editing `tasks/*.json` or `scope.md` by hand. Reading them is always safe. Hand edits
are picked up the next time Orca Pod starts (journaled as `<you> (file edit)`); a running server may overwrite them first.

Example – add a task and approve it:

    P=localhost:8765/p/$(python -c "import json;print(json.load(open('.board/project.json'))['id'])")
    curl -X POST $P/api/tasks -H 'Content-Type: application/json' -d '{"title":"Add tests","description":"Cover auth.py"}'
    curl -X PATCH $P/api/tasks/T-003 -H 'Content-Type: application/json' -d '{"status":"ready"}'

## Restarts and shutdown

State is all in files, so restarting loses nothing except the run in progress. On startup tasks left in
`running` go back to `ready`; on the next run the agent is told partial work may exist and to continue from it.
Ctrl-C / SIGTERM stops agents cleanly and returns their tasks to `ready`. A planner run interrupted mid-way
writes nothing; plan again.

## Using it from VS Code

Run `orcapod -C <project> serve --run` (or a VS Code task with `${workspaceFolder}`), then open
*Simple Browser: Show* with the printed URL to keep the board beside your code. Task branches and
worktrees appear in the Source Control view.

## Safety notes

- Workers run headless with tools `Read Edit Write Glob Grep Bash` and `--permission-mode acceptEdits`.
  `Bash` is broad; tighten `WORKER_TOOLS` in `orch/runner.py` if you need to.
- The planner and advisor are read-only (`Read Glob Grep`, plan permission mode).
- The server binds to localhost and has no authentication; do not expose the port.
- Nothing is pushed or merged automatically: pushes, PRs and merges happen only when you click them.

## Layout of this repo

The Python package is still called `orch` (the original working name), so `python -m orch` works from a clone.

    orch/store.py      journal, file-backed task views and event feed
    orch/runner.py     planner, worker loop, claude subprocess handling
    orch/advisor.py    advisor chat, worker-question drafts, attention nudges
    orch/archive.py    board backup to a GitHub repo
    orch/app.py        projects on this machine; starts/stops each one's workers and advisor
    orch/config.py     per-user settings and project list (platform config folder)
    orch/checks.py     setup checks for Claude Code, git, GitHub, Tailscale, Python
    orch/github.py     GitHub via gh: sign-in, publish/clone, fetch/pull, PRs, merge, conflicts
    orch/updater.py    release check, verified download, versioned install, rollback, restart
    launcher.py        stable entry point for installed copies (runs the version named in app/current)
    install.sh/.ps1    per-user installers;  .github/workflows/release.yml builds releases from version tags
    orch/server.py     HTTP API and static page server (overview at /, boards at /p/<id>/)
    orch/cli.py        command line entry point
    orch/static/       home.html (overview, setup wizard, settings) and index.html (kanban board)

## License

MIT. See [LICENSE](LICENSE).
