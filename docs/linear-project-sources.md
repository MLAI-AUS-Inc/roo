# Project context for Linear meeting tasks

Public Roo can use a short public brief or a decision log and linked engineering work during Linear meeting reconciliation. All additional sources are off by default. The [source reader](../roo-standalone/roo/linear_project_sources.py) makes no requests until an enabled project has a matching binding.

## Roll out one project at a time

Public Roo deployment accepts two repository variables. Each contains a comma-separated list of lowercase Linear project UUIDs. Leave a list empty to disable it.

- `LINEAR_MEETING_CONTEXT_PREVIEW_PROJECTS` includes the project brief, three recent dated reports and a bounded selection of open and closed issues. Even explicit bulk requests need the original requester to approve proposed tasks. Project updates stay in draft. Approval uses the existing backend batch and issue recheck.
- `LINEAR_MEETING_CONTEXT_PROJECTS` uses the same brief under the existing creation and publication rules. Preview takes precedence if a project appears in both lists.
- Remove a project from both lists and redeploy to restore the previous context inputs. GPT-6.3 Astra remains the model for all Linear inference. The retired `LINEAR_MEETING_ASTRA_PROJECTS` variable has no effect.

The executor separates projects before reconciliation. It shares each brief with effort sizing, keeps the original meeting quote and adds separately cited context to issue descriptions. The Slack preview shows project excerpts only in the linked project channel. Incomplete issue inventories block creation. If recent history is unavailable, proposed tasks require review and update requests stop. Direct single-issue commands and standalone sizing retain their own authorization and data paths.

Before promoting a preview, follow the [comparison plan](../.agents/plans/2026-12-22-linear-meeting-context.md). Use redacted, reviewed meetings to compare matched projects, duplicates, missed actions, unsupported additions, edits, cost and latency. The [offline tests](../tests/roo/test_linear_meeting_context.py) use synthetic meetings and a fake provider. They verify controls and cannot measure model quality.

## Configure one audience

Have the project owner review the source and approve its use by the named requester, everyone in the destination Slack channel and the Linear project and team. Use the immutable IDs from the signed Slack request and resolved Linear destination. Only public material is supported. Add one entry to Public Roo's `LINEAR_PROJECT_SOURCES_JSON` per requester and destination. This example uses fictional IDs.

```json
[
  {
    "workspace_id": "T1",
    "channel_id": "C1",
    "requester_slack_id": "U1",
    "team_id": "eng",
    "project_id": "invitations",
    "github_repos": ["example/invitations"]
  }
]
```

An exact match on all five IDs is required. A missing or duplicate match skips all optional reads. Invalid JSON or an invalid entry disables all bindings. Remove the entry and reload Public Roo to revoke access. Set the entire value to `[]` to disable all external sources independently of Linear context.

## Include a reviewed document

Add a `drive` or `notion` object to that entry with two string fields, `id` and `sha256`. Review the full extracted text before approving it. Compute the lowercase digest from the complete reviewed plain text with the following command. Repeat the review when the document changes. A changed digest suppresses that document.

```sh
python3 -c 'import hashlib, pathlib, sys; text = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8-sig"); print(hashlib.sha256(" ".join(text.split()).encode()).hexdigest())' reviewed.txt
```

- **Drive** supports a Google Docs document ID with an anonymous, direct plain-text export. Login screens, redirects, other file types and private documents are skipped. No Google credential is used.
- **Notion** requires the page UUID, a published page and a separate Public Roo secret named `LINEAR_PROJECT_NOTION_READ_TOKEN`. Create a read-content-only connection scoped to the approved page. Never use the committee connection or Admin Roo credentials. Review the top-level paragraphs, headings and bulleted or numbered items in page order. Concatenate each block's plain text runs, then join the blocks with newlines before computing the digest. Nested blocks, linked pages and other block types are excluded. Pages requiring a second page of results beyond 50 blocks are skipped.

Each document supplies at most 1,200 characters. Public access, approval and digest are checked per request. No reader caches document text.

## Include explicitly linked engineering work

Add public repository names to `github_repos` using `owner/repository`. Roo reads up to two distinct GitHub issue or pull request links present in the meeting material. It supplies at most 300 characters per item covering the title, state and merge information. It omits descriptions, comments and file contents. A merge leaves deployment unconfirmed. GitHub requests are anonymous.

All requests use fixed service hosts and skip redirects. Each source has a four-second budget and responses above 256,000 bytes are dropped. Failures omit the affected source. Logs report counts and failure types without meeting text. Test with [mocked responses](../tests/roo/test_linear_project_sources.py) before a preview rollout.
