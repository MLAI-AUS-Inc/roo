# Proactive Roo task worker

This is the host controller for Roo's isolated Hermes task runtime. It is a
separate process from Public Roo and Admin Roo, it is disabled by default, and
nothing in `roo/main.py` imports it. The control plane lives in
`mlai-backend/agent_runtime`.

## How a task runs

```mermaid
flowchart LR
  Backend[Backend: grants, tasks, leases, budgets] -->|claim with worker key| Controller[Host controller]
  Controller --> Sandbox[One fresh Hermes container per task attempt]
  Sandbox -->|task credentials only| Broker[Fixed broker: task tools and model]
  Broker --> Backend
  Sandbox --> Files[Bounded task files]
  Files --> Controller
  Controller -->|result and files| Backend
```

The controller holds a dedicated claim key. The container receives only two
short-lived, task-bound credentials: one for MLAI tools and one for model calls.
The backend holds upstream model credentials and rechecks grant generation,
lease and budget on every call. Public Roo, the worker and Admin Roo have
separate authority.

## Controls and boundaries

- The backend owns schedules, consent, cancellation, revocation, action review,
  model budgets and private results.
- Hermes runs through the pinned ACP adapter. Its built-in scheduler, gateway
  and persistent memory are not started and are not the source of authority.
- Task containers use a read-only root, no capabilities or Docker socket,
  bounded CPU/memory/processes, enforced XFS byte/inode quotas, and internal
  networks. One controller and one running task are supported per dedicated VM.
- File edits are allowed under the task workspace only. Other permission
  prompts are denied; a blocked command produces display-only review details.
- Public-web access is a separate grant and operator flag with an approved-host
  HTTPS proxy. It has no member browser cookies.
- Nothing here reads Slack, posts to Slack or admits Slack events. How a
  community request becomes a task is a later, separately reviewed step.

## Running and validation

Use the dedicated environment in `.env.hermes.example`; never load the existing
Public/Admin Roo environment into the controller. Image build, proxy, storage,
firewall and systemd instructions are in
[`../../hermes/OPERATIONS.md`](../../hermes/OPERATIONS.md).

`python -m roo.proactive.worker --check` validates the configured host boundary
without claiming work. `--once` claims at most one task. Normal operation polls
the backend and keeps a live lease; cancellation or lease loss stops and removes
the container before output is inspected. Artifacts are immutable bounded
snapshots from `/workspace/artifacts`; symlinks, traversal and credential-bearing
outputs are rejected.

Completion callbacks are idempotent. A lost acknowledgement is retried with the
same body. An unresolved result stops the worker and retains a host-only
`completion-pending.json` receipt. `--reconcile` retries that receipt without
rerunning Hermes. Persistent rejection keeps the receipt for operator review.

Offline tests cover the controller, ACP protocol, public web proxy, storage
helper and packaging. [`../../hermes/lab`](../../hermes/lab/README.md) runs
scripted tasks end to end on a throwaway machine, against a stand-in backend or
against the backend's own code on a throwaway database. No deployed service,
real model request, Slack send or production credential is involved in any of
them.
