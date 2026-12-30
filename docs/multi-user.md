# Multi-user orch: design

Status: **step 1 done** (journal + project id, this branch). Everything else is planned.

## Goals

- Each person runs their own orch (UI + worker) on their own machine, using their own Claude login or API key.
- Boards are synced: everyone sees the same tasks, status, history, scope, branches and commits.
- Nobody can start, retry or answer tasks on someone else's agent.
- All traffic stays inside the tailnet (Tailscale, peer to peer). No credentials are ever sent to another machine.
- Hosting is built into orch: any member can host a project, and hosting can move between members without
  losing state.

## User experience

`orch start` opens a launcher (local web page) listing projects:

| Shown as                 | Meaning                                                              |
|--------------------------|----------------------------------------------------------------------|
| online · hosted by you   | you are the host; others can join                                   |
| online · hosted by Sam   | another member hosts it; join as a client                           |
| offline · local          | running only on this machine, no sync                               |
| paused                   | on disk here, not running                                            |
| host offline             | last host is gone; *Take over hosting* resumes from your last synced state |

Starting a paused or new project asks: **Host online** (others on the tailnet can join) or **Run offline**
(local only). An offline project can go online later: same project id, same journal.

Projects are found two ways: a local registry (`~/.config/orch/projects.json`, project id → path) and the tailnet
(orch asks each peer in `tailscale status --json` for `GET /api/hello` on the orch port).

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
  orch renews it (heartbeat); when it stops, the card shows "<name> offline" and the task stays claimed until the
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
so `by` cannot be forged and there are no tokens. Tailnet ACLs decide who can reach the orch port. Until then,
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

- Each orch serves its project repo over the tailnet (`git http-backend`). The host's copy is the shared origin;
  clients push `task/T-nnn` branches to it and fetch eagerly.
- Agents work in local worktrees as today. Review = branch/PR review; merging to main stays a human action.
- A task whose deps are done starts from main (after their branches are merged) or from the dep branches.
- Artifacts move from `.board/artifacts/` into the task branch, so git carries them.

## Agents and costs

- Workers only run tasks claimed by their own user.
- Planner, advisor and answer drafts run on the machine of whoever asked. Auto-triage only looks at your own tasks.
- Each run's `total_cost_usd` and token usage from `claude` is recorded on the task under the claimer.
- Live logs stream from the claimer's machine to viewers on request; the summary syncs through the journal.

## Steps

1. ✅ Journal + project id + `by` on every change + task history in the UI (`/api/journal`, `/api/tasks/T/history`).
2. Sync protocol: host mode (sequencer, `/api/propose`, long-poll `/api/journal`), client mode, offline queue.
3. Claims + heartbeats + per-user workers + permission checks; Tailscale identity.
4. Launcher (`orch start`), project registry, tailnet discovery, host/offline prompt, take-over and resync.
5. Git over the tailnet, eager branch fetch, artifacts in branches.
6. UI: claimer on cards, online members, locked controls on others' tasks, sync-conflict notices, cost per user.
