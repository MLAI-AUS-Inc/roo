# Community Roo conversation recall

[RoomRecall](../roo-standalone/roo/community/recall.py) is a synchronous, single-host
cache for verified conversation evidence. It does no network I/O. Use a worker
thread and a private directory shared by cooperating processes. The caller
must authenticate the source, verify membership, visibility and consent, and
recheck them before using evidence or delivering a reply. Pass no admin, DM,
private, external or unsupported shared-channel text into this public cache.

## Record and retrieve

- Use a stable workspace-qualified room such as `T123:C456`. Supply decimal
  source timestamps and trusted author IDs, roles and canonical source IDs.
  Bind mirrors to the original identity at ingress. A display name, copied
  link or a statement in conversation cannot establish identity or permission.
- `upsert` takes `ts`, `author`, `text` and optional `thread_ts`, `canonical_id`,
  `revision`, `role`, `source_url`. `upsert_many` accepts records in this form.
  The adapter owns URL verification. An optional HTTPS link is retained with
  its original source. Never construct an attributed link from message text.
- `recent` gives the latest prior turns in order. Its optional `author` filter
  checks the exact member ID, even if others quote or mention that ID. A
  first-person question can use two prior contributions from that person
  in the current thread, or the current channel for a top-level question.
  `search` ranks tokens by rarity and includes thread roots and up to three
  recent human amendments or decisions when available. Use `ranked=True`
  to choose the most important originals for limited provider checks.
  The model still sees surviving originals in chronological order.
  Pass `thread_ts` for focus. In search a new post anchored at its own timestamp
  asks about the channel. In recent reads the thread filter is always strict.
  All results precede `before_ts`, including any edits. Results are limited to
  16 records. Incomplete context warrants a clarification or silence.
- `summaries` extracts per-thread topics, contributor IDs, counts and source
  messages on demand. No summary text is separately persisted. Each source
  remains a quote. English change and decision cues guide ranking only. A
  disputed date needs independent verification. Unthreaded posts remain
  separate topics and can be retrieved together by keyword.
- `lookup` and `contains` let the caller recheck every selected timestamp and
  revision before delivery. They cannot detect a missed upstream event. A
  remote membership check and a current source read are still needed.

## Removal and storage

Only newer revisions from the same source, role, thread and author replace
text. An edit notice with a trusted revision can use `invalidate` to erase
the old text until an authorised re-read supplies that revision or a newer
one. Use `delete` for permanent tombstones. A deleted root also removes
retained descendants. `forget` purges
a member's contributions and retains a room-specific suppression digest.
`revoke` erases all room history and blocks capture and recall. A separate
verified grant must call `restore` with a fresh `since_ts`. Reinstating access
never recovers deleted history. Revocation cannot recall already returned
copies. Recheck before delivery.

By default each archive has at most 20,000 records including tombstones,
4,096 UTF-8 bytes of text per record and 30 days of retention. The adapter
can shorten this. Age eviction happens on the next access. Overflow drops
the oldest entries with up to 5% extra headroom. Files are private plaintext
on the host. A sibling advisory lock serialises updates. New arrivals append,
edits and erasures replace the archive atomically, and a restarted process
rebuilds the index. Up to four rooms stay indexed per instance. Damaged
files fail closed. Do not fall back to prior cached copies on read failure.

This is a development implementation. It has no distributed locking,
background purge for idle rooms, encrypted storage, global disk quota,
replication or reliable cross-host invalidation. An operational rollout
needs those controls and a process for consent, source gaps and revocation
during outages. Benchmark on realistic workloads before scaling.

## Offline checks

From `roo-standalone` with the repository's isolated development environment,
run `python -m unittest discover -s ../tests/community -p 'test_recall*.py'`.
The [tests](../tests/community/test_recall.py) create temporary archives with
invented speakers and 1,000 and 10,000 posts, including a changed decision.
They check cross-room isolation, late edits, retries, source rebinding,
concurrent writers, deletion, access loss, retention, restart and corruption.
These fixtures exercise retrieval and invalidation. They cannot establish
live model quality, delivery or provider access.

## Manual Slack history import

[backfill_page](../roo-standalone/roo/community/backfill.py) is an operator
function, with no scheduled job or model access. It requires an approved
public workspace and channel, room history enabled, and authorisation to read
that specific history. No message, tool call from a conversation or Slack
command starts an import. The example below uses synthetic identifiers.
Invoking this function with a configured Slack client makes live read requests.

```python
from roo.community.backfill import backfill_page

progress = backfill_page(settings, approved_room="T123:C456", since_ts="1800000000.000000")
```

- Choose a start time inside retention and the current grant. Each call
  processes up to 100 messages in one history or reply page. Repeat with
  the same arguments until `progress["done"]` is true. Pace calls within the
  installation’s API limits. `written` counts newly accepted changes.
- The checkpoint in the private archive directory stores scope, the frozen
  end time, cursors, queued root timestamps and cursor digests. It contains
  no message text. It advances after the archive commit. Retry a failed
  page with the same arguments. For an expired cursor, elapsed retention,
  changed window or 4,096-page limit, explicitly use `restart=True` and a
  narrower approved range. Restarting leaves all suppression and deletion
  records intact.
- The reader checks Roo's installation, public room membership before and
  after the page, and each contributor against a fresh member list capped
  at 32 pages of 200. It skips other apps, hidden posts, departed authors,
  mirrors and replies to roots outside the import. It only follows threads
  identified by an eligible root's reply count. Missing API access or
  incomplete pagination stops the page. A completed pass cannot prove that
  Slack exposed every historical post or prevent subsequent access changes.
- A room revocation blocks imports. After a separately authorised rejoin,
  an operator can call `restore_after_rejoin(settings, approved_room="T123:C456")`
  from the same module. The returned timestamp is the earliest permitted
  start. The old archive stays erased, and contributor opt-outs survive.
  The operator must also authorise any new historical import separately.

The [backfill tests](../tests/community/test_backfill.py) use a synthetic
client exposing only read methods. They cover page retries, member filtering,
concurrent changes, denied access, retention and restoration.
