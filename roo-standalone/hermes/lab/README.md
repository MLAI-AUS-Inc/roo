# Hermes worker lab

One command that proves the task worker works end to end on a throwaway
machine, with nothing real attached:

```sh
cd roo-standalone
sudo PYTHON=.venv/bin/python hermes/lab/lab.sh
```

It builds the pinned Hermes image and the broker, starts a scripted stand-in
for the backend behind a throwaway certificate authority, runs two fixture
tasks through the real controller code as UID 10000, prints pass/fail lines
and removes everything it created. The first task finishes. The second has
every model call refused, and must be reported failed. It takes about a minute
once the base images are cached (the Hermes image is about 4.7 GB).

## What is real and what is scripted

| Part | In the lab |
| --- | --- |
| Controller: claim, heartbeat, launch, artifact collection, completion, cleanup | Real (`roo.proactive`, `roo.hermes`) |
| Task container: pinned Hermes 1.0.0, start-up shim, isolation flags | Real |
| Broker: nginx routes, TLS verification of the backend, header policy | Real, with the lab CA in place of public roots |
| Task networks: internal only, no direct internet | Real Docker networks |
| Backend: claim, lease, task tools (MCP), completion | Scripted (`fixture_backend.py`) |
| Model | Scripted: fetch a note with the task tool, write it to a file, finish |
| XFS project quota and nftables host checks | Stubbed, and listed in the output |

The scripted backend follows the same paths, credentials, status codes and
response fields as `mlai-backend/agent_runtime`. It does not prove the real
backend's database behaviour: leases, budgets, revocation and recovery. The
next section does.

## Against the real backend code

`real/run.sh` runs the same worker, container and broker against the backend's
own code and a throwaway PostgreSQL database. Only the model provider behind
the backend's model proxy is scripted.

```sh
cd roo-standalone
sudo BACKEND_DIR=/path/to/mlai-backend BACKEND_PYTHON=/path/to/backend-venv/bin/python \
     LAB_DATABASE_URL=postgresql://user:password@127.0.0.1:5432/throwaway \
     PYTHON=.venv/bin/python hermes/lab/real/run.sh
```

The database must be one you created for this, with the backend's migrations
already applied. The script does not create or migrate it, and the backend's
rules require the owner's approval before anyone applies migrations, a
throwaway database included. It refuses a database that holds any account
other than its own fixture owner (an `example.invalid` address), and it starts
the backend with a fixed lab environment, never a `.env` file. Drop the
database afterwards.

It runs five things in about three minutes and prints pass/fail lines:

1. One job from queue to stored file, with the task tool call recorded, model
   use settled and both task credentials revoked at the end.
2. The controller is killed mid-task. No other worker can take the task while
   its lease is live; once the lease lapses, a new run finishes it.
3. A provider that reports no usage, so the task runs out of token budget. The
   backend refuses the next model call and the task is recorded as failed.
4. The owner revokes the grant mid-task. The worker stops within one heartbeat
   and the task is cancelled.
5. Direct calls showing which credential opens which route, before and after
   revocation.

Still not covered: a real model, Slack or channel access, schedules,
approvals, and the two host checks below.

## When to run it

- Before changing the Hermes pin, the start-up shim, the runner or the broker.
- `real/run.sh` as well, before changing anything in the worker's contract
  with the backend, or the backend's `agent_runtime` task, lease, credential
  or model proxy code.
- On a new worker host, before the real acceptance checks in
  [`../OPERATIONS.md`](../OPERATIONS.md).

## Safety

Run it only on a machine you can throw away. It needs root (to drop to UID
10000 with Docker access), creates Docker networks named `roo-hermes-internal`
and `roo-hermes-web`, and publishes the stand-in backend on `127.0.0.1:8443`.
It uses a random lab-only worker key and never reads a Roo `.env` file. Do not
run it on a host with a live Hermes controller: the network names would clash.

Set `LAB_KEEP=1` to keep the journal and certificates for inspection, and
`LAB_PORT` to move the local port.
