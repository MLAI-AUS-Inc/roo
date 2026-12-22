---
name: linear-meeting-actions
description: Draft or publish Linear updates, extract tasks, or size project issues
requires_auth: true
parameters:
  - action: One of extract, create, approve, reject, or size_project_issues. Defaults to create for transcript-to-Linear requests.
  - transcript: Pasted meeting transcript, notes, or summary text. If omitted, use the current Slack thread or bounded recent channel context and supported attached files.
  - project_hint: Optional Linear project name or slug mentioned by the user.
  - owner_hint: Optional Linear assignee name, email, or Slack mention.
  - team_hint: Optional Linear team name or key mentioned by the user.
  - confirm_create: Boolean flag used by Slack approval actions for uncertain items.
  - mode: For size_project_issues, missing_only (default) or replace_existing.
routing:
  use_when: >
    Create Linear tasks/updates from Slack context or files, or size/rescore a
    named project's tasks.
  avoid_when: >
    MLAI points tasks (mlai-points), Linear how-to questions, or tasks without a
    Linear destination.
  examples:
    - {text: "add a task to linear to fix the login bug", action: create}
    - {text: "draft a Linear project update from these notes"}
    - {text: "size all unsized tasks in Linear project Aaron AI", action: size_project_issues}
  negative_examples:
    - {text: "create a task called fix docs worth 5 points", instead: mlai-points}
actions:
  - name: create
    description: Create issues from the message, thread, or files.
    params:
      project_hint: {type: string, description: "Linear project name/slug if mentioned."}
      team_hint: {type: string, description: "Linear team name/key if mentioned."}
  - name: extract
    description: Preview action items without creating them.
    params:
      project_hint: {type: string}
      team_hint: {type: string}
  - name: approve
    description: Approve previewed uncertain items.
  - name: reject
    description: Reject previewed uncertain items.
  - name: size_project_issues
    description: Preview and confirm effort labels across one project.
    params:
      project_hint: {type: string, description: "Exact project name or slug."}
      mode: {type: string, enum: [missing_only, replace_existing], description: "Skip or rescore existing sizes."}
---

# Linear Meeting Actions Skill

This skill turns pasted Slack meeting transcripts, summaries, supported Slack files, PDFs, DOCX documents, and images into Linear issues. It reads Linear context first, extracts action items, maps each item to the right owner and project, creates high-confidence issues, and asks for Slack review when assignment or project confidence is uncertain.

## Capabilities

- Parse Slack message/thread text and supported attached files for concrete to-do items.
- For top-level commands such as "add this as a task", read a bounded slice of the preceding channel conversation on demand.
- Create a Linear issue directly from an explicit Slack command such as "create a to do item in Linear project X and assign to Y".
- Create explicit, high-confidence direct or bulk assignments in one step; keep preview-only, ambiguous, and discussion-derived follow-ups review-only.
- Draft a short project update in Slack. Publish to Linear when the request explicitly asks Roo to publish and the meeting supports a project health assessment.
- Compare notes with the matched project’s brief, last update and paged issue inventory, including older and closed work. Show changed progress, decisions and blockers in plain language.
- Download and parse `.pdf`, `.docx`, `.txt`, `.md`, `.csv`, `.png`, `.jpg`, `.jpeg`, `.webp`, and non-animated `.gif` files from the current Slack thread.
- Inspect Linear teams, users, active projects, project members, labels, and recent open issues.
- Treat the complete accessible team catalogue as an authorization boundary; the production Linear API key must use **All teams you have access to** so newly created teams are included automatically.
- Resolve an explicitly named destination against the full Linear project catalogue when it is absent from the active-project snapshot.
- Assign new issues to the best matching Linear user.
- Attach new issues to the best matching Linear project and team.
- Consolidate paraphrased action items that produce the same deliverable, preserve genuinely separate work, avoid likely duplicate open issues, and make retries idempotent from Slack source evidence.
- Use `gpt-6.3-astra` via the OpenAI Responses API for evidence extraction, direct requests, sizing and reconciliation across all projects, including retries. Read meeting images with the same model through the shared image reader.
- Select model reasoning effort from source length, source count, ambiguity, partial work, dependencies, artifacts, and conflicting context; never derive model effort from the XS/S/M/L/XL task label.
- Recover a timed-out meeting-note chunk at progressively smaller scope while keeping the overall extraction bounded and creating no partial Linear issues.
- For every resolved project, estimate remaining effort in bounded batches and apply exactly one compatible XS/S/M/L/XL label to each new non-terminal issue.
- Preview effort labels for every eligible active issue in one named project and apply them only after the requester confirms.
- Persist uncertain proposals as a requester-bound backend batch before showing compact Slack review controls, including Approve all and Reject all.
- Accept an untagged `approve all`/`reject all`-style reply only from the original requester inside Roo's still-active pending-review thread.

## Parameters

- **action**: One of `extract`, `create`, `approve`, `reject`, or `size_project_issues`. Defaults to `create`.
- **transcript**: Pasted meeting transcript, notes, or summary text. If omitted, inspect the current Slack thread or bounded recent channel context and attached files.
- **project_hint**: Optional Linear project name or slug.
- **owner_hint**: Optional Linear assignee name, email, or Slack mention.
- **team_hint**: Optional Linear team name or key.
- **confirm_create**: Internal boolean used for Slack approval actions.
- **mode**: For project backfills, use `missing_only` by default or `replace_existing` only when the requester explicitly asks to rescore existing labels.

## Workflow

1. Build the source text from the current Slack thread or, for a top-level contextual reference, at most the configured recent channel window. Resolve speaker profiles, source-local timestamps, and the evidence permalink. Roo does not read other channels or proactively cache channel traffic.
2. Read Linear before writing:
   - Teams
   - Users
   - Active projects with descriptions/content, linked Slack channel, teams, and true members when the Linear schema supports them
   - Latest project update for each active project when available
   - Issue labels
   - Recent open issues for duplicate detection
   - The backend's required-team access check. If it reports incomplete access,
     stop before extraction or writes and explain that an admin must re-authorize
     Roo's read/write credential for all required teams.
3. For explicit direct issue commands, parse the command itself as the issue source, including project and assignee hints.
4. Otherwise, extract concrete action items into structured candidates with title, description, owner hint, project terms, due expression/date, explicit-commitment flag, evidence message timestamp, source label, and confidence.
5. Resolve each destination by project ID. Separate task-only requests by project before loading history. Ask for separate notes when a project update request covers multiple projects. Compare namespace-independent names so a source such as `Project Acquire` can match `[Studio] Project Acquire`; never let the update and its tasks silently diverge to different projects.
6. For projects opted into meeting context, read the project brief, three latest dated updates and relevant open and closed work even for task-only requests. Approved external excerpts can clarify scope. Only original meeting quotes can establish a commitment. Cite context separately, and keep history from supplying new assignments, dates or health. Preview projects require requester approval for tasks and only draft updates. Missing optional history also requires review. Reconcile extracted claims and commitments against the matched project's brief, prior update and paged issue inventory before drafting. Link tracked work and highlight at most one decision or blocker in the update. Publish only material changes with explicit intent and supported health. Keep a draft in Slack if health is unclear. A publication-only request leaves tasks alone.
7. If no concrete action item is found but the user asked to add the thread context to Linear, draft one contextual issue and require Slack approval before creation.
8. Match owners by explicit requester/self-reference and Slack mention/email first, then unique Linear name/email-prefix match, then display/name similarity.
9. Match projects by explicit project hint, exact full or namespace-independent name/slug, linked Slack channel, project description/content/update/recent issues, and true project membership as a tie-breaker. If an explicit name is not an exact active-snapshot match, resolve it against the full live project catalogue before extraction; use a unique exact/strong match and fail closed on ambiguity or absence.
10. Select only a team that is both attached to the resolved project and present in Roo's complete accessible-team catalogue. If the project team is absent, stop that item and report that Roo's Linear API key cannot access the team; never substitute the configured default team.
11. Resolve relative dates from the evidence message in the configured workspace timezone.
12. Suppress candidates that are already completed or cancelled. Consolidate candidates that share the same action family, object, owner, project, and outcome before effort sizing; do not merge distinct setup, evaluation, implementation, documentation, outreach, or scheduling deliverables merely because their wording overlaps.
    After validated project reconciliation identifies a new commitment, check exact issue titles and honor verified issue links. Broader word overlap only helps retrieve issues for comparison.
13. For each resolved project, read its bounded project updates, active work, terminal references, related issues, label registry, and labelled precedents. Estimate candidates in bounded groups of three with structured `gpt-6.3-astra` Responses API calls.
    For large reconciliations, validate smaller groups of actions against the same issue inventory and compare duplicates across the whole meeting. Summarize project evidence in groups, then combine those findings into one update. Every action group and the final status must validate before any write.
14. Estimate remaining work rather than original scope: XS is up to 15 minutes, S is up to 1 hour, M is up to 2 hours, L is up to 3 hours, and XL is up to 5 hours or has substantial uncertainty. Work over 5 hours is XL and should be split.
15. Start direct cleanup at `low`, ordinary extraction at `medium`, and contextual inference, project reconciliation, and effort sizing at `high`. Increase to `xhigh` when deterministic complexity signals warrant it.
16. Treat each extracted source chunk as one inference source; track total batch chunks separately so a long PDF does not artificially increase every chunk's reasoning effort.
17. Retry a structured parsing or workflow-contract failure at most once. For a missing effort-sizing structured response, lower reasoning effort and increase the output allowance so the model can emit the full schema; for other validation failures, use the next reasoning level.
18. When meeting-action inference times out or cannot verify a quote after its structured retry, keep that worker slot and retry only the failed chunk at a smaller paragraph/page-aligned scope. Cancel queued work when bounded recovery is exhausted. Finish extraction and deduplication before any issue write.
19. Discard duplicate or unrecognized optional evidence references without rejecting an otherwise valid effort assessment. Normalize its rationale to one sentence and, when duration-based, add the rubric's canonical time anchor if the model omitted one.
20. If an effort-sizing batch still fails its required candidate or rubric fields, retry its candidates individually and preserve successful assessments. Add the exact effort label and normalized one-sentence rationale to each new issue description and Slack preview. Never create an eligible project issue without exactly one valid effort label.
21. Send an idempotency fingerprint and preserve a Slack permalink in the Linear issue.
22. Outside the project preview and review gates, for an explicit create request over files or meeting notes, create each high-confidence, explicitly committed, fully resolved item after all extraction, deduplication, and sizing succeeds. An `extract`, `preview`, or otherwise non-committal request never writes issues.
    An “extract and assign” request prepares tasks with proposed owners for approval.
23. Persist every remaining review proposal in the backend before rendering controls. Show compact per-item Approve/Reject controls plus batch Approve all/Reject all controls; the batch remains usable across Roo restarts until its bounded expiry.
24. An untagged decision may continue only a same-requester, same-thread Roo session whose durable batch is awaiting approval, and only for an unambiguous whole-batch approval or rejection phrase. All new Linear requests, cross-user replies, and general channel chatter still require normal direct addressing and authorization gates.
25. Report created project updates, created issues, skipped duplicates, and unresolved items clearly. Keep the first Slack response compact; leave detailed evidence and effort rationale in Linear rather than repeating it for every item in Slack.
26. For `size_project_issues`, resolve exactly one active project, verify the requester maps to an authorized Linear user, page every issue and project update, and stop without writes if pagination, context, model output, or the five-label preflight is incomplete.
27. Exclude completed, cancelled, and duplicate work. In `missing_only`, skip issues carrying exactly one valid size label but correct issues carrying multiple size labels. In `replace_existing`, rescore all active issues.
28. Persist the complete preview in the backend. Apply only through requester-bound Slack confirmation; re-read each live issue, skip terminal races, reject stale project/team/content changes, preserve all unrelated labels, and make retries idempotent.

## Creation Rules

- Do not create an issue without a matched Linear team.
- Do not use a project team that is missing from Roo's accessible-team catalogue, and do not fall back to an unrelated default team when a project already declares its team.
- An explicit direct command that does not name an assignee or project is still a create request. Leave the issue unassigned and without a project, and place it on `LINEAR_DEFAULT_TEAM` or the only accessible team. Do not skip it as assignee or project unclear. If several teams remain and no default is configured, ask for the team and create nothing.
- A named assignee or project that is ambiguous or unmatched still fails closed.
- Do not auto-create a meeting-note or contextual item without a high-confidence assignee, project, accessible project team, complete extraction pass, and valid effort label when sizing is required. Omitted assignee and project on a direct command are intentional, not low-confidence guesses.
- A contextual command can auto-create only when its source contains an explicit assignment/commitment and the assignee, project, team, and due date are unambiguous.
- Do not auto-create contextual discussion-thread issues; always request Slack approval first. Explicit bulk create commands over attached notes may auto-create only candidates whose source records an explicit commitment.
- Honor an explicit fallback such as "if you can't find the right person or are unsure, assign them to Dr Sam" for otherwise unresolved action-item owners.
- Project updates require an explicit request to publish, a confident project match, material new facts and supported health. Repeated publication requests reuse the backend receipt. An approval checks current project work again before creating the issue.
- Never substitute a merely similar active project for an unresolved explicit destination. A full-catalogue lookup may use an inactive project only when the user's explicit title uniquely matches it.
- Never turn a Linear catalogue, permission, or required-team access failure into `not found`; distinguish an unavailable/incomplete connection from a genuine completed full-catalogue search.
- Apply the compatible `meeting-action` label if it already exists.
- In project sizing `review` or `required` mode, apply exactly one of `Extra Small (XS)`, `Small (S)`, `Medium (M)`, `Large (L)`, or `Extra Large (XL)`. Fail closed if sizing context, structured output, or the compatible label is unavailable.
- Project sizing `shadow` mode captures estimates without mutating issue labels or descriptions; `review` sends every candidate for approval; `required` may auto-create only a high-confidence, context-sufficient assessment.
- Never mutate existing issues during project sizing until the requester presses Apply. Preserve descriptions and every non-effort label.
- Issue descriptions must include the context, evidence snippet, source message permalink/identifiers when available, and a note that Roo generated the issue from Slack context.

## Response Style

Keep Slack responses concise. Lead with created Linear links, then list review-needed or skipped items.
