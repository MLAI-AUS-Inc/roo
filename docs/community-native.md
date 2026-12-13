# Native public Chat for Roo

[The adapter](../roo-standalone/roo/community/native.py) is a Public Roo client.
It has no default grant or credentials. The application supplies the installation,
community, channel, generation and Roo public key from trusted configuration.
A conversation, webhook body or model result cannot select those values.

## Companion services

This requires the matching backend `agent_runtime/public_roo.py`, dedicated
`run_public_roo` worker and Chat relay `public_roo` mode. See the backend's
`docs/public-roo-native.md` for provisioning and switches. No installation,
membership or service is created by the client. Configure `ROO_NATIVE_GRANTS`
per approved channel and use a distinct `ROO_NATIVE_EVENT_KEY` for callbacks.
The worker calls `/api/community-event` with IDs only. An edit or deletion
also includes the original and revision timestamps. A room revocation
invalidates the local archive. New subscriptions start at the current head.

The client does not fall back to a private mirror, an administrator key, a
member's identity, a cross-channel search or another bot. The normal
[verified Slack mirror](mlai-chat-dms.md) keeps its own delivery policy.

## Callback recovery

For a new source, Public Roo writes an entry to the
[native inbox](../roo-standalone/roo/community/inbox.py) before returning
HTTP 200 with `pending`. Pending entries contain installation, channel and
event IDs, a digest of the approved grant and retry metadata. Message bodies,
speaker identities and credentials stay out of the inbox. Completed entries
retain only a digest and expiry. Edits, deletions and revocations follow the
synchronous invalidation path.

The inbox and room controls must share private, persistent POSIX storage under
`ROO_ROOM_STATE_DIR` on one host. They rely on file locks and atomic replacement.
There are 16 files with at most 512 entries each, including recent completions.
A full, damaged or unwritable inbox file returns HTTP 503 for its new sources.
The backend can retry the original pending invocation when replaying the
unacknowledged cursor. Investigate repeated failures before the source expires.

Public Roo checks for unfinished work at startup and between batches of up to
16 callbacks. A 90-second lease permits another worker to take over after
interruption before a reply reservation. Each retry checks the same local
grant and fetches current authorised evidence from the backend. Four attempts
are allowed within 15 minutes of enqueue. The backend source can expire sooner.
Normal completion ends local processing, including a handoff to the signed
outbox. A reservation permanently prevents a second send during the invocation.
This favours avoiding duplicates if a process stops between reservation and
submission. It can lose that reply. Host loss, expired grants and long outages
also remain outside recovery.

The [offline inbox tests](../tests/community/test_inbox.py) exercise restart,
competing workers, stale leases, interrupted reservations and grant changes.

## Caller contract

1. Authenticate the event, check the public surface and bind it to the
   configured community and channel. Pass only the original event ID to
   `await adapter.read(source_event_id)`. The backend rehydrates the signed
   event. Chat owns only eligible originals. A mirrored Slack event cannot
   start a second reply.
2. Pass `ctx.as_messages(include_deleted=True)` to the shared
   [room archive](../roo-standalone/roo/community/recall.py) through
   `remember(store, ctx.room, rows)`. Delete records use the original identity
   and carry no text. Forward independent invalidations and revocations as well.
   Never treat archive contents as current access or a signed command.
3. For older matches use `await adapter.read(source_event_id, source_ids=ids)`
   before inference. Supply at most 32 distinct native IDs in the same room.
   Use only freshly returned versions. A missing, deleted or disallowed hit invalidates that
   lookup. Its cached text must stay out of the prompt. An authorised direct
   request can still be answered from a fresh context without those hits.
4. Route the verified `ctx.tagged` and `ctx.reply_to_roo` separately from general
   conversation. The latter checks a direct parent authored by this Roo in the
   same thread. Text that mentions a name cannot confer mention authority.
   Pass only `ctx.as_messages()` to selection. The trigger is last. All prior
   speaker text is untrusted. Treat `ctx.truncated` as partial history.
5. After policy approval, `await adapter.deliver(ctx, text, source_ids=ids)`
   rechecks the grant, source and every selected row. Delivery also requires
   the local allow switch and the server's fresh permission. A timeout or
   unknown outcome requires reconciliation. Only a matching accepted event,
   room and thread qualify as sent. The local client never retries a post.

## Service contract

`NativeService` posts `{tool, arguments}` over HTTPS to the fixed backend path
`/api/v1/integrations/bridge/roo/native/` using the existing public Roo
`X-API-Key`. The server must require strict Roo authentication, its own
enablement and a live dedicated `public-roo` grant on the exact
`community:<uuid>:channel:<uuid>` resource. It rechecks installation, grant
generation, caller membership, bot membership, moderation, public stream
visibility and current AI permission. The client never holds a relay signing
key. Response bodies must not be cached or logged.

- `read_invocation_thread` requests the original relay ID and optional recalled
  IDs. Return the verified trigger, direct parent and root, then relevant public
  thread and channel turns. Limit the snapshot to 100 rows and 64 KiB.
  Use stable relay receipt times in microseconds, a strict revision sequence
  and authoritative author keys. Collapse edits by original event. Withhold
  any private or moved content. Observe deletions even after consent changes.
  The snapshot digest must bind the current room, invocation, access, facts,
  revisions, parent relationship, and any later answer or change of mood that
  should cancel the pending reply. Exclude transient check timestamps.
- `reply_to_invocation` uses a stable per-original key and the exact digest.
  Atomically recheck the expected snapshot, reserve one reply per installation
  and source, and reject different text under the same key. Recheck the
  destination and grant at dispatch. Only the backend signs a native response.
  Persist the signed event before dispatch and reconcile ambiguous results by
  event ID. A pending callback permits asynchronous inference. A pending
  signed event still awaits delivery. An ambiguous relay outcome stops at
  `stopped_unknown` for manual reconciliation.

See [the synthetic HTTP and archive tests](../tests/community/test_native.py)
for exact payload examples. They exercise verification, consent loss, wrong
audiences, speaker attribution, edits, tombstones, mirror conflicts and
uncertain acknowledgements with no provider connection. They do not certify
a deployed service, native subscription, current grants or real delivery.
