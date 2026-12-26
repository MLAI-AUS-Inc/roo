# Roo that reads the room

Roo answers when it is called. This page covers the other case: a message
nobody addressed to Roo. The aim is a Roo that speaks up only when it has
something worth saying or a joke that fits, and is silent the rest of the time.

**State: built and tested on fake data only.** `roo/ambient.py` is not called
from the Slack or MLAI Chat path, and no setting switches it on. No real
channel has seen it. A live-model run has not been done, so nothing is known
yet about how good Roo's judgement or jokes are.

## What decides

`roo/addressing.py` already answers "is this message addressed to Roo?". For a
message that is not, `roo.ambient.consider_message` decides whether Roo speaks
anyway. It returns a decision and posts nothing.

1. **Checks with no model.** The message is dropped if the channel is not on
   the allowlist or is not public, a bot wrote it, it is an edit, it opens by
   tagging someone else, it is in a thread Roo is not part of, it is under
   three words, or it arrives in quiet hours (10 pm to 7 am, Melbourne).
2. **The ledger.** Per channel: one unprompted reply an hour, five a day, at
   least three messages from people since Roo last spoke, a pause after "Roo,
   shush", tag-only channels, muted threads, and a day's back-off after three
   replies in a row that nobody reacted to or answered.
3. **The judge.** One model call that must answer through the
   `decide_contribution` tool: `stay_quiet`, `contribute` or `joke`, with a
   confidence, a reason, the exact text, and the known facts it used.
4. **Rules in code over the judge.** Roo speaks only if the call is valid and
   the confidence is at least 0.85 (0.92 for a joke), the draft is under 500
   characters and tags nobody, a `contribute` cites at least one fact from the
   list it was given, and the channel has not had its one joke today.

Anything else is silence, including a model error, a timeout, plain text
instead of a tool call, and a malformed call. Every number above is a field of
`AmbientLimits`.

Members' controls, as the sandbox applies them: "Roo, shush" in a thread mutes
that thread, and at the top of a channel pauses unprompted replies there for
four hours. A thumbs-down on an unprompted reply mutes its thread. Anyone can
say "Roo, only answer here when tagged". Only an admin can switch that back. A
tag is always answered, including in a tag-only channel or a muted thread.

## The sandbox

`tests/evals/ambient` holds an invented community (`community.yaml`: eight
members, six channels, nine known facts) and three scripted days of chat
(`transcripts/`, 148 messages). Every name, message, date and fact is made up.
Each message is labelled with what a good Roo should do and why.

```bash
# from the repository root, with Roo's Python environment active
python tests/evals/run_ambient_sandbox.py                      # scripted model
python tests/evals/run_ambient_sandbox.py --mode live          # Roo's real model
python tests/evals/run_ambient_sandbox.py --mode live --chat   # type as a member
```

Each run writes `roo-sandbox.html`, a page that reads like the chat with
Roo's would-be replies in place, the reason beside each silence, and a score
sheet. Nothing is posted anywhere in any mode. The sandbox has no Slack or
backend client; the only thing it can call is the model, and only in live mode.

- **Scripted mode** uses a stand-in model whose answers are written in the
  transcript, including deliberate misbehaviour. It is repeatable and free,
  runs in CI through `tests/roo/test_ambient.py`, and proves the rules,
  budgets, mutes and failure handling. It says nothing about judgement.
- **Live mode** uses the model provider configured for Roo. This is the run
  that shows whether Roo speaks at the right times and is funny. It calls an
  external model provider with the invented messages, so use a development
  key, never a production one. Replies to a tag are a stand-in written from
  the known facts; Roo's real skills are not run.
- **`--chat`** lets you type as any invented member in any invented channel
  and see what Roo would do. Write `@Roo` to tag it.

The score sheet counts: messages handled as expected, times Roo spoke when it
should have stayed quiet, jokes where a joke is never welcome, times it spoke
up when it should have, tags answered, unprompted replies, and model calls.
Token cost is not measured yet, because `roo.llm.chat_tools` does not return
usage.

## Not built

- Any wiring into `roo/main.py`, any setting, and any posting.
- A ledger that survives a restart. `AmbientLedger` is in memory.
- Shadow mode on a real channel, and a place to keep would-be replies.
- Waiting to give people the first go at answering a question.

Posting unprompted in a real channel is a new permission for Roo. It needs the
owner's decision for each channel before any code enables it.
