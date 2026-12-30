# Multi-user Orca Pod: design

Status: **steps 1, 4a and 5 done** (journal + project id; overview, setup wizard, settings, cross-platform;
GitHub PR workflow and user bar). Sharing the board itself (steps 2, 3, 4b) is next.

## Goals

- Each person runs their own Orca Pod (UI + worker) on their own machine, using their own Claude login or API key.
- Boards are synced: everyone sees the same tasks, status, history, scope, branches and commits.
- Nobody can start, retry or answer tasks on someone else's agent.
- Board traffic stays inside the tailnet (Tailscale, peer to peer). Code lives on GitHub (private repos), where each
  person pushes, opens PRs and merges with their own account. No credentials are ever sent to another machine.
- Hosting is built into Orca Pod: any member can host a project, and hosting can move between members without
  losing state.

## User experience

`orcapod` (or `orcapod start`) opens the project overview, also reached by clicking **Orca Pod** on any board. It has
a first-run setup wizard (name → tool checks with per-OS install commands → defaults) and a Settings dialog.
Statuses (built: running offline, paused, folder missing; the online ones come with sync):

| Shown as                 | Meaning                                                              |
|--------------------------|----------------------------------------------------------------------|
| online · hosted by you   | you are the host; others can join                                   |
| online · hosted by Sam   | another member hosts it; join as a client                           |
| offline · local          | running only on this machine, no sync                               |
| paused                   | on disk here, not running                                            |
| host offline             | last host is gone; *Take over hosting* resumes from your last synced state |

Starting a paused or new project asks: **Host online** (others on the tailnet can join) or **Run offline**
(local only). An offline project can go online later: same project id, same journal.

### Joining with a 6-digit code

1. Host opens **Share** on a hosted board: Orca Pod shows a 6-digit code, valid for 10 minutes.
2. Joiner clicks **Join board** and types the code. Their Orca Pod asks each online peer in `tailscale status --json`
   (`GET /api/join?code=…` on the Orca Pod port) whether it has a pending invite with that code.
3. The matching host shows "Sam (sam@…) wants to join Simply Lawnbowls · Allow / Deny".
4. On Allow, the joiner's Orca Pod copies the journal and clones the project repo over the tailnet into their
   projects folder, registers the project under the same id and starts it as a client.

The code only finds the board and asks for consent: the security boundary is the tailnet plus the host's
approval. Wrong guesses are rate-limited (5 per peer per code, then the code is void).

Getting onto the same tailnet (one time): the wizard links to Tailscale sign-in; the host either invites the
joiner to their tailnet (Tailscale admin → Invite users) or shares just their machine with the joiner's
Tailscale account (node sharing), which works across tailnets.

### Including Tailscale

- **Now**: the wizard and `orcapod doctor` detect Tailscale and show the install command for the OS
  (winget / Mac App Store / install script) and `tailscale up`.
- **Planned (packaging step)**: bundle a small helper built on Tailscale's `tsnet` library, so Orca Pod runs its own
  Tailscale node in user space: no system install, no admin rights, its own node name (`orca-pod-<user>`). Signing in
  is still one browser link. Orca Pod talks to the helper on localhost; the system Tailscale is used if present.

### Portability and download

- **Now**: pure Python standard library; runs on Windows, macOS and Linux (`pipx install`, or `python -m orch`).
  Platform config folders, file locking (`fcntl` / `msvcrt`), `claude.exe`/`.cmd` resolution, opening folders and
  UTF-8 on Windows are handled.
- ✅ **Distribution and updates**: GitHub Releases built by Actions from version tags; one-line per-user installers
  (`install.sh`, `install.ps1`); in-app updater with SHA256 check, versioned installs, restart and rollback.
- **Later**: bundle the tsnet helper in releases, and optionally one-file executables (PyInstaller) so Python is
  not needed.

Projects are found two ways: a local registry (`~/.config/orca-pod/projects.json`, project id → path) and the tailnet
(Orca Pod asks each peer in `tailscale status --json` for `GET /api/hello` on the Orca Pod port).

## Model

- **Project id**: a UUID in `.board/project.json`, created once and copied to every member. Two boards are the
  same project only if their ids match.
- **Journal**: `.board/journal.jsonl`, append-only, one event per change:
  `{seq, id, term, ts, by, node, op, task?, data?}`. Ops: `task.create`, `task.update` (changed fields only),
  `task.delete`, `scope.set`, `settings.set`. Task files, `scope.md` and `settings.json` are views rebuilt from it.
  History, audit and sync all come from this one log.
- **Host = sequencer**: the host gives every event its `seq`, so all members apply events in the same order.
  Clients send proposed changes to the host and apply events only as the host confirms them. `term` counts host
  changes (0 = never hosted / local).
- **Claims**: moving a task backlog → ready claims it (`claimed_by`, `claimed_node`). The host accepts the
  first claim and rejects later ones. Only the claimer's worker runs it. The claim lasts while the claimer's
  Orca Pod renews it (heartbeat); when it stops, the card shows "<name> offline" and the task stays claimed until the
  claimer returns or someone explicitly takes it over (recorded in history).

## Permissions

| Action                                            | Who                                               |
|---------------------------------------------------|---------------------------------------------------|
| Create/edit backlog tasks, plan                   | anyone (planner runs on the requester's subscription) |
| Backlog → ready (claim)                           | anyone, if unclaimed                              |
| Start / retry / cancel / answer agent questions   | claimer only                                      |
| Release claim                                     | claimer, or anyone after the claimer is offline for a set time (logged) |
| Approve / reject in review                        | anyone except the claimer                         |
| Edit scope                                        | anyone; host rejects edits based on an old version |
| View board, history, live logs, branches          | everyone                                          |

Identity comes from Tailscale: the host looks up each connection's tailnet user (`tailscale whois` / LocalAPI),
so `by` cannot be forged and there are no tokens. Tailnet ACLs decide who can reach the Orca Pod port. Until then,
`by` is `$ORCH_USER`, git `user.name` or the OS login, and the server ignores any `by` sent in a request.

## Host handoff and resync

1. Every client keeps a full copy of the journal and fetches task branches as soon as they are pushed, so any
   client can take over.
2. Host A goes offline. Clients show "host offline": viewing and running already-claimed tasks continue; new
   claims and edits queue locally.
3. B clicks *Take over hosting*: B becomes host with `term + 1`, starting from B's last confirmed `seq`, and
   serves the git repo. C (and anyone else) finds B on the tailnet by project id and joins.
4. A comes back, sees a host with a higher term and becomes a client. A sends its events after the last `seq`
   it shares with B as new proposals: accepted ones get new seqs; conflicting ones (e.g. a claim B's side already
   granted) are rejected and listed in a "sync conflicts" notice. A's local journal is replaced by the host's,
   with the old tail saved to `journal.<term>.bak`. A pushes any task branches B lacks.
5. Two hosts at once (network split): the higher term wins; on a tie, the longer journal. The other host steps down
   and resyncs as in step 4.
6. Tasks created offline get provisional ids (`L-<node>-n`) and are renumbered by the host on sync, with deps
   rewritten.

Losses are limited to events that never reached any client before the host vanished; those come back when that
host rejoins (step 4).

## Git

Decided: **GitHub holds the code, Tailscale carries the board.** (Built: sign-in via `gh`, publish/clone,
per-task PRs, squash merge with cleanup and pull, conflict hand-back to the agent; see README.)

- Every member clones the project from GitHub; joining a board clones its repo with the joiner's own account.
- Agents work in local worktrees; Orca Pod commits their work to `task/T-nnn` and the claimer opens the PR.
  Review = PR review; merging stays a human click, and GitHub repo permissions decide who may merge.
- Because the repo is always online, host handoff never strands branches on a laptop, and the
  "git over the tailnet" step is dropped.
- A task whose deps are done starts from main after their PRs are merged.
- Later: artifacts move from `.board/artifacts/` into the task branch, so git carries them.

## Agents and costs

- Workers only run tasks claimed by their own user.
- Planner, advisor and answer drafts run on the machine of whoever asked. Auto-triage only looks at your own tasks.
- Each run's `total_cost_usd` and token usage from `claude` is recorded on the task under the claimer.
- Live logs stream from the claimer's machine to viewers on request; the summary syncs through the journal.

## Steps

1. ✅ Journal + project id + `by` on every change + task history in the UI (`/api/journal`, `/api/tasks/T/history`).
2. Sync protocol: host mode (sequencer, `/api/propose`, long-poll `/api/journal`), client mode, offline queue.
3. Claims + heartbeats + per-user workers + permission checks; Tailscale identity.
4. ✅ (a) Overview (`orcapod start`), setup wizard, settings, project registry, offline/host prompt, cross-platform.
   (b) Tailnet discovery, join by code, host online, take-over and resync.
5. ✅ GitHub: connect, publish/clone, PR per task with status on cards, merge + pull, conflicts. (Replaces git over
   the tailnet.) ✅ Online user bar (local presence + past contributors; remote members appear with sync).
6. Packaging: per-OS downloads with the tsnet helper.
7. UI: claimer on cards, locked controls on others' tasks, sync-conflict notices, cost per user.
