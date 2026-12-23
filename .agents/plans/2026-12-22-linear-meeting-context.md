# Give Roo project context when turning meetings into Linear tasks

Proposed for Public Roo. Start with Linear and the meeting itself. The first release needs no new credentials, persistent memory or database migration.

## What a good result looks like

Suppose the notes say “Priya will finish the retry bit by Friday.” The project brief says the goal is to let guests accept invitations reliably. The last update says delivery works but expired links still fail. An open issue already covers expired-link retries.

Roo should show the existing issue and the meeting quote, explain the likely connection, and ask whether Priya meant that issue if the match is uncertain. If the notes explicitly distinguish a new deliverable, Roo should propose a separate task with a short explanation of why it matters and a link to the related issue. A prior update alone cannot assign Priya a task. A merged pull request alone cannot prove the fix is live.

## Where the current flow loses information

- The [meeting executor](../../roo-standalone/roo/skills/executors/linear_meeting_actions.py) extracts actions and facts before detailed reconciliation. It explicitly loads project updates here only when the user also requests a project update. The task-only path can miss that history.
- [Reconciliation](../../roo-standalone/roo/linear_project_reconciliation.py) receives the project name, description, target date, one previous update, nearby issues and meeting evidence. Long-form project content and the progression across updates are absent. [Issue matching](../../roo-standalone/roo/linear_project_context.py) already loads a paged inventory and ranks candidates. Reuse it.
- [Sizing](../../roo-standalone/roo/linear_effort_sizing.py) has its own evidence payload. Useful scope and dependencies should inform task wording and duplicate checks before sizing.

## 1. Build one project brief per request

After matching the project and team, fetch the brief and inventory concurrently. Key results by workspace, team and immutable project ID. For a multi-project meeting, partition candidates before enrichment. If a project is ambiguous, show the choices without retrieving unrelated histories.

| Question | First source | Proposed bound |
| --- | --- | --- |
| Who is this for and what does success mean? | Linear description and long-form content, including explicit exclusions | 2,500 characters |
| Where are we up to? | Three latest dated project updates, target date, explicit blockers and changes of direction | 3,000 characters |
| What already exists? | Ranked active, completed and cancelled issues, dependencies and matching identifiers | Eight matches per candidate, 5,000 characters total |
| What changed in this meeting? | Current notes, attached files and permitted thread, with exact quotes and timestamps | Preserve existing evidence budget |

Use the existing [Linear client](../../roo-standalone/skills/linear_meeting_actions/client.py) for task-only requests too. Verify which fields the backend actually returns. Mark absent fields unknown. Select updates by date after valid pagination. Keep the current full-history checks for publication and sizing. Share the result across reconciliation and sizing to avoid repeated requests. If the brief exceeds budget, drop low-ranked excerpts first and record omissions. Never truncate a meeting quote to fit extra history.

Each excerpt carries a source ID, project ID, date, permitted link and snapshot time. Label facts as current, superseded, disputed or unknown. Separate the latest live issue state from what was known on the meeting date. Old notes must not reopen work completed since then.

## 2. Use the brief to interpret commitments

1. Keep the first extraction grounded in the meeting. Retain unclear references such as “the retry bit” alongside their exact quotes so they survive to reconciliation.
2. Pass the brief to the existing reconciliation call. Require a meeting evidence ID for every proposed action and separate context IDs for expanded terms, purpose, dependencies and related work. Validate IDs against the request. Treat source text as data and ignore embedded instructions.
3. Return one disposition per candidate. Create a new task only for distinct, supported work. Link open duplicates in the reply. Flag completed or cancelled matches, conflicting scope, ambiguous owners and possible reopenings for review. Omit discussion without a commitment. Never silently edit an existing issue.
4. Show the action, purpose, remaining work, source and related issue in the preview. Include owner and deadline only when supported. Recheck issue state before writing and preserve existing authorization, confidence, requester approval and idempotency checks. Missing required inventory blocks writes. Missing optional context leaves unsupported details blank and sends dependent decisions to review.

## 3. Add other sources only where they resolve a gap

- **Slack** — Start with the existing thread and bounded current-channel window. Prefer an explicitly linked decision over general chatter. Keep other channels and private messages out of scope.
- **Project documents** — Allow a project owner to bind a specific approved brief or decision log in Drive or Notion. Use a dedicated read-only integration with access checks for the requester and destination audience. Roo's committee agenda connection grants no general document access.
- **GitHub** — For engineering projects, follow explicitly linked issues and pull requests in approved repositories. Read status, title and merge date to distinguish implementation from release. Verify read support separately from Roo's existing repository scan action.
- **Prior meetings** — Start with cited Linear updates and issues. Consider stored summaries only after agreeing on retention, deletion and access revocation. Never import Admin Roo's private brain into Public Roo.

Skip inaccessible sources before sending any text to the model. Only include context safe for the destination Slack channel and Linear project. Log source counts, ages and failure reasons without raw meeting content. No workspace-wide search or background ingestion.

## 4. Prove the improvement before enabling writes

Replay the same redacted meetings with Astra 6.3 in both arms, first with current context and then with the brief. Extend the [repeat-meeting tests](../../tests/roo/test_linear_repeat_meetings.py) and [reconciliation tests](../../tests/roo/test_linear_project_reconciliation.py). Include task-only versus combined requests, missing history, stale notes, conflicting decisions, renamed projects, similar projects in different teams, revoked access, hostile document instructions and retries.

Start with 30 reviewed meetings across at least three projects. Compare correct project and duplicate matches, missed commitments, unsupported additions, reviewer edits, latency and token cost. Require zero cross-project disclosures, invented commitments or unauthorized writes, fewer duplicate proposals and no loss of supported actions. Review each regression before rollout.

Pilot in preview only for one opted-in project. Let the project lead compare proposals with the meeting record. Enable existing write rules only after acceptance. Keep a per-project switch to return to the original context path independently of the model upgrade. Add one optional source at a time and repeat the comparison.
