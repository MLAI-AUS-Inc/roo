# Hermes worker lab

One command that proves the task worker works end to end on a throwaway
machine, with nothing real attached:

```sh
cd roo-standalone
sudo PYTHON=.venv/bin/python hermes/lab/lab.sh
```

It builds the pinned Hermes image and the broker, starts a scripted stand-in
for the backend behind a throwaway certificate authority, runs one fixture task
through the real controller code as UID 10000, prints pass/fail lines and
removes everything it created. It takes about a minute once the base images
are cached (the Hermes image is about 4.7 GB).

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

The scripted backend follows the same paths, credentials and response fields
as `mlai-backend/agent_runtime`. It does not prove the real backend's database
behaviour: leases under contention, budgets, revocation and recovery need a
run against the real backend on a disposable database.

## When to run it

- Before changing the Hermes pin, the start-up shim, the runner or the broker.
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
