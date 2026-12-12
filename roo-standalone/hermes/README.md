# Isolated Hermes task image

This image is an ACP executable, not a second Slack bot. Existing Roo services
own events, identity, schedules, delivery and action approval. The controller
must launch a fresh container and state directory for every task attempt, keep
its own credentials outside the container, and destroy the container before
exporting artifacts. A new task never loads another member's Hermes session.

The upstream release is Hermes Agent `1.0.0`, commit
`2e0157dd930767521e3f9ed1a7f61a7b59a0576d`. The Dockerfile pins the verified
multiarch registry manifest. The standard image has a root s6 bootstrap; this
derived image deliberately uses its installed Python directly as UID 10000,
with an external init and pre-owned task mounts. No dashboard, setup wizard,
gateway, lazy installer, skill synchronization or native cron starts.

`acp_entry.py` closes four gaps in that exact release:

- `hermes acp` now attaches to a profile gateway daemon. A task container runs
  no daemon, so the shim starts the in-process ACP agent the release still
  ships and nothing else.
- `initialize` omits the HTTP MCP capability although `session/new` registers
  HTTP servers. The shim advertises it.
- The ACP adapter builds the agent with no iteration limit. The shim forwards
  the immutable task limit and disables persistent memory and background
  self-review. The coordinator supplies authorized memory as task input.
- The ACP adapter answers `end_turn` whether or not the turn succeeded. A
  model provider that refused every attempt, or a turn cut off at the
  iteration limit, looked the same as a finished task and its error text was
  stored as the result. The shim attaches Hermes' own verdict on the turn to
  the prompt response, and `HermesRunner` completes a task only on an explicit
  "completed". Anything else fails the task with `agent_failed`,
  `agent_max_turn_requests`, `agent_interrupted` or `agent_incomplete`.

The image revision, version, build cleanliness and the hash of every upstream
file the shim or task policy depends on must match before anything is patched.
Upgrades require re-reading those files, repinning and repeating the
[lab](lab/README.md). Provider proxy limits and the outer deadline remain the
enforced spending/execution boundaries: at the iteration limit this release
makes up to two further model calls to summarise.

The release asks before every file edit by default. `HermesRunner` selects its
`accept_edits` mode, which allows edits under the task workspace and temp
directory only. Any other edit still raises a permission request, which the
runner denies. The release also lists session MCP tools in an on-demand
catalogue that the model invokes through `tool_call`; tool results arrive
wrapped as untrusted data.

## Build and verify

From `roo-standalone`, authorized operators can build the image and perform the
offline import/provenance check:

```sh
docker compose -f ../infra/docker-compose.hermes.yml --profile hermes-image build hermes-image
docker compose -f ../infra/docker-compose.hermes.yml --profile hermes-image run --rm hermes-image
```

The check does not authenticate a provider or execute an agent task. The build
downloads the pinned public image; run it only in an authorized build
environment. `hermes/lab/lab.sh` runs the same check and then one scripted task
end to end against a stand-in backend.

The lifecycle launcher must use `--init --read-only --cap-drop ALL`,
`--security-opt no-new-privileges`, PID/CPU/memory limits, and an internal network
whose only approved outbound paths are the task broker/model proxy. It must
mount exactly the attempt's workspace at `/workspace`, state at `/state`, and
the generated `/state/config.yaml` read-only. Run the controller/file writer as
UID/GID 10000 so private mode-0600 configuration is readable by the task. Mount
bounded `/tmp` tmpfs; keep it executable until Chromium's actual pinned build
has been tested with a stricter setting. Never mount Docker/SSH agent sockets,
host home directories, backend source/config, or other task directories.

`HermesRunner` uses ACP v1 JSON lines: initialize, new session, edit-mode
selection, prompt, streaming updates, permission replies, and cancel. It rejects
unadvertised HTTP support, a missing workspace edit mode, unknown response IDs,
repeated permission IDs, wrong-session output and bounded output/deadline
violations. Only exact task-bound reviewed command fingerprints can receive
one-use approval. This is not a sandbox: ordinary tools can run without an ACP
approval callback, so filesystem/network policy and broker authorization remain
necessary.

Terminating a Docker CLI does not prove its container stopped. The controller
must stop/kill/remove the named task container in `finally`, including timeout,
disconnect, cancellation and normal completion. Then export only immutable
snapshots from `/workspace/artifacts`; the collector rejects symlinks, hardlinks,
special files, oversized trees and raw task credentials. Container/host volume
quotas are also required: output caps do not cap files written during execution.

## Browser and authentication

The pinned base includes headless Chromium/Playwright. The integrated model proxy
is text-only: navigation returns accessibility-tree text, and screenshot vision,
image analysis, browser vault, arbitrary CDP and generated browser execution
tools are excluded. Canvas-only/visual tasks are outside this first worker. `browser_enabled=True`
adds a pinned custom toolset of text/DOM browser tools; `browser.backend: off` disables Browser Use's
generated-code driver, not the browser toolset. Personal-profile reuse and
private-URL local fallback remain disabled. Browser traffic still needs an
enforced destination-aware egress path; environment proxy variables alone are
not enforcement. In the pinned source, `allow_private_urls: false` does not
block private destinations for a local browser; network enforcement is mandatory.
No authenticated browser profile or takeover service is part of this package.
A broker grant does not constrain a cookie's authority on its website.

Model access uses the task-scoped token for the fixed model proxy; the upstream
API key stays in the broker. Only the fixed task MCP server is supplied through
`session/new`. ACP and subprocess environment never receive Roo's backend,
Slack, administrative or deployment credentials. The broker must enforce task
expiry, cancellation, resource/action scope and usage budgets at every call.

## Verified sources

- [Pinned ACP server](https://github.com/NousResearch/hermes-agent/blob/2e0157dd930767521e3f9ed1a7f61a7b59a0576d/acp_adapter/server.py)
- [Pinned ACP session manager](https://github.com/NousResearch/hermes-agent/blob/2e0157dd930767521e3f9ed1a7f61a7b59a0576d/acp_adapter/session.py)
- [Pinned ACP entry point](https://github.com/NousResearch/hermes-agent/blob/2e0157dd930767521e3f9ed1a7f61a7b59a0576d/acp_adapter/entry.py)
- [Pinned edit approval policy](https://github.com/NousResearch/hermes-agent/blob/2e0157dd930767521e3f9ed1a7f61a7b59a0576d/acp_adapter/edit_approval.py)
- [ACP v1 session contract](https://agentclientprotocol.com/protocol/v1/session-setup)
- [ACP v1 permission contract](https://agentclientprotocol.com/protocol/v1/tool-calls)

## Deployment boundaries

The [operations guide](OPERATIONS.md) covers the internal-network backend proxy,
restricted public-web CONNECT proxy, root-owned XFS quota helper installation,
explicit controller contracts and required Linux acceptance checks. The default
feature flags remain off.
