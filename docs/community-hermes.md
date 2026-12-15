# Private Roo reviews with Hermes

The normal conversation path handles mentions, other messages and room history. No message on that path automatically starts Hermes. This optional worker answers an explicit request for longer, read-only work in one approved public Slack channel. It cannot send a result into chat.

## What the member sees

1. Link a personal Slack account with public-channel read permission and open **Connected agents** at `/api/v1/agent-runtime/connected/` on the configured MLAI API origin while signed in. Select one channel for seven days. Choose scheduling separately if the operator enables it.
2. In that channel, send **@Roo could you summarise this thread in the background?** or **@Roo run: compare the three proposed dates and cite the messages**. Other participants can see the request and brief acknowledgement. Only a new, durable queue receipt warrants a queued acknowledgement.
3. Open **Show or refresh reviews** to check progress, results, failures and cancel pending work. Revoking the grant stops all work for that channel. A lost acknowledgement means the submission may have succeeded, so check status before retrying. Changing or disconnecting the linked account requires fresh consent.
4. An opted-in owner can schedule one private review or repeat every 24 hours from the page. Stopping a schedule also cancels work already enqueued for it. Schedules do not enable ambient actions, public delivery or recurring instructions through Slack.

The current trigger is a direct signed Slack app mention. A verified MLAI Chat bridge can also supply it when the sender maps to a current personal Slack account. Native-only Chat, DMs, files, edits, private or externally shared channels, web research, and delivery to anyone else are outside this path. The model sees bounded pages of the selected public channel. A thread timestamp tells it where to begin. Access covers the channel, not solely that thread. Search filters one history page at a time. A partial result must disclose gaps.

## Deployment boundaries

For a production pilot set the Public Roo repository variable
`ROO_HERMES_ROLLOUT` to `TEAM:CHANNEL:BOT` using the exact Slack IDs.
It defaults to `off`. The channel must already be covered by the public
room grant in that workspace. After the pilot passes, a matching
`ROO_ROOM_ROLLOUT=TEAM:joined` permits an explicit list such as
`T1:C1,C2,C3:UBOT`. Use up to 100 distinct, comma-separated public channel
IDs without spaces. Keep the list aligned with the backend's
`AGENT_RUNTIME_SLACK_CHANNEL_IDS` and update both when Roo joins or leaves.
Each member grants access to one channel at a time. Roo checks its own live
membership before submitting a request and before posting an acknowledgement.
The backend checks the member's account and channel access independently.

Supply a separate 64-character lowercase
hex admission key via the `PROACTIVE_TASK_API_KEY` repository secret.
The deployment verifies each approved channel and a recent controller poll
at the fixed MLAI API origin before and after startup. It sends no task.
Use `off` and redeploy to clear the key from Public Roo without changing
ordinary conversations. Keep the worker credential only on the controller
and backend. A migration cannot accompany a task rollout.

All three switches start disabled. No worker starts from the Roo application. Each service has its own configuration and credentials.

| Service | Required setup |
| --- | --- |
| Public Roo | In `roo-standalone/.env.example`, configure `PROACTIVE_EVENT_BACKEND_ORIGIN` with the HTTPS API origin, `PROACTIVE_EVENT_TEAM_ID`, `PROACTIVE_EVENT_CHANNEL_IDS`, `PROACTIVE_TASK_BOT_USER_ID` and a dedicated `PROACTIVE_TASK_API_KEY` matching the backend admission key. Set `PROACTIVE_TASKS_ENABLED` only after verifying the other two services. |
| MLAI backend | Use the matching `docs/community-hermes.md` contract, private task route mount, personal Slack OAuth, model proxy and priced budget. The dedicated admission and worker keys must differ. Only the backend holds provider credentials. |
| Dedicated Linux controller | Start from `roo-standalone/.env.hermes.example`. Set the HTTPS origin, approved DNS hostname, unique worker key, pinned **derived** image digest, dedicated state directory and both internal proxy origins. Enable `ROO_HERMES_ENABLED` only in this isolated environment. |

Public Roo sends the workspace, resolved sender, channel, exact event key and instruction with thread anchor to the admission endpoint. It forwards no channel history or grants. Receipt URLs and server text are never copied into chat. Message copies cannot submit work. The backend resolves the human, revalidates live membership and records one task per event. An acknowledgement confirms only queue admission. A stopped worker can leave tasks queued.

### Worker isolation and acceptance

The controller sets `tools.tool_search.enabled` to `off`. The pinned worker
receives the broker's read schemas directly in its first model request. This
keeps the broker's channel search available while removing the extra tool
discovery step. For `gpt-5.4-mini`, the controller sets
`agent.reasoning_effort` to `none` for Chat Completions tool compatibility.
Check that a synthetic thread read calls
`mcp__mlai_task__read_thread` directly and passes its result to the model.
Use a fresh labelled thread and verify a matching read, model usage and
private answer before enabling a wider rollout.

The controller requires a dedicated, trusted Linux Docker host. Docker group membership conveys host authority. Keep it off Public Roo, Admin Roo and application hosts. Review the host firewall, bridge isolation, quota helper and sudo policy under `roo-standalone/hermes/` before provisioning. `docker-compose.hermes-infrastructure.yml` describes the broker only. The sandbox joins only the internal task network. The broker allows just the backend's two fixed task MCP and model routes. It publishes no host ports. The extra reserved bridge carries no task traffic.

Install `roo-standalone/roo/hermes/storage.py` as the root-owned
`/usr/local/lib/roo-hermes-storage/storage_check.py` alongside the quota helper.
Start the broker with Compose and wait for its health check before starting
the controller. At startup and before each poll, the controller requires a single
healthy broker on both internal bridges with no published ports and the same
backend hostname as the controller (HTTPS port 443). A failed check stops the
controller. Check the broker and restart the controller after recovery.

Build the image from `roo-standalone/hermes/Dockerfile` in a reviewed build environment with context `roo-standalone`. Verify and pin its immutable digest. The ACP adapter checks the pinned upstream provenance and source hashes. A version change needs fresh compatibility tests. The task has an empty isolated workspace, no previous sessions or learning, no shell, browser, file, scheduling or messaging tool, and no inherited provider or service secret. The controller returns only text. A lease heartbeat failure stops the sandbox.

From the dedicated host's isolated environment, `python -m roo.proactive.worker --check` validates host prerequisites without claiming work. A disabled status is not a successful preflight. Before service enablement, verify container isolation, quotas, model compatibility, current user reads, task cancellation and revocation with an authorised disposable test account. `--once` may claim work. The systemd example in `hermes/systemd/` does not restart after an ambiguous completion. Preserve restricted receipt files. After investigating, `--reconcile` retries only saved completion bodies. It never re-executes the task. If receipt reconciliation remains uncertain, keep processing stopped.

For rollback, stop new admission in Roo, stop schedules and revoke outstanding grants via Connected agents, then stop the controller and disable the backend mount. Previously stored records follow backend retention. Revocation blocks further access and does not erase earlier records.

The offline tests in `tests/community/test_hermes*.py` use synthetic transports, fake ACP children and host doubles. They do not establish a deployed worker, configured host, live account, current upstream image, database readiness, or successful real model completion.
