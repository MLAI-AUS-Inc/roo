# Community Roo humour trial

From `roo-standalone`, run `python3 -B ../tests/evals/community/replay.py`.
This exercises the historical writer and editor request construction, entry checks
and final recheck with recorded responses. No credentials or network required.
The file contains synthetic conversations only. The application never reads it.
The live room path now decides and writes in a single call. Its offline tests
are in [test_participation.py](../../community/test_participation.py).

We used two independent model reviewers on 16 separate development conversations
to compare two prompts with the candidates in random order. The leaner prompt won
102 to 82 out of 128 available points, including appropriate silence. We used their
feedback to revise the style guidance. A single cautious writer produced only
two lines on the next 16 cases, so we separated writing from editing.

For the final run we reused those 16 setups and added eight unseen ones (17–24).
The writer proposed 18 lines. A separate editor kept nine, one on an unseen setup.
Two more model reviewers both liked six of those nine and disagreed on the rest.
This small, deliberately playful sample measures neither human response nor
typical channel traffic. No weights were updated. No live provider was tested.

Each scene starts with a fresh room and an intentionally permissive tone label.
Three cases are blocked before inference and three more get silence from the writer.
Nine draft lines are vetoed by the editor and nine survive. Compare the original recordings after any
policy change. A prompt or request mismatch fails the replay and requires fresh
evaluation before replacing the recordings. Do not copy punchlines into the prompt.

## Later conversation trials

From `roo-standalone` run the following checks with synthetic inputs only.

```sh
python -B ../tests/evals/community/week.py
python -B ../tests/evals/community/long_room.py ../tests/evals/community/long-decisions.json
python -B ../tests/evals/community/replay.py --held-out
python -B ../tests/evals/community/conversations.py ../tests/evals/community/cloud-decisions.json
```

The week loads 10,087 turns with 128 human identities and samples 77 decisions
plus seven duplicate deliveries. Its scripted judge checks what evidence a
model would receive. It cannot assess real timing or social judgement.

The 20-case long room uses a real temporary room index and 10,000 invented
turns. It tests multiple projects, partial corrections, exact speakers, a
deleted decision, unanswered questions and indirect invitations. The first
development model pass missed the unchanged time, the reason for moving
and a personal commitment. The recorded Codex Cloud pass used the revised
selection. Run without the file to emit a fresh batch. With the file,
the replay verifies the new packet hash, selected sources, decisions and
answer validation. The original cloud hash is preserved alongside the new
offline digest. The recorded responses predate the single-call prompt. Actual
Slack tag routing, provider rechecks and delivery have separate offline
integration tests in `tests/roo/test_room_integration.py`.

The 16 cases in `conversations.py` used two independent model passes, including
one in Codex Cloud. Both chose the same decision types and source numbers.
Without an argument the command generates the requests. The two recorded
response files exercise validation without contacting a model. Historical
joke decisions without a finished line are rejected by the current validator.

A separate writer in Codex Cloud tried twelve new synthetic conversations.
Nine drafts reached an independent editor, which kept seven. All three
ordinary or sensitive cases got silence. The distress case now also has
a pre-model veto. These batched trials used the prompts with invented turns.
They measure neither provider latency nor member preferences.

The local review page exports `roo-judgements.jsonl`. Run
`python -B ../tests/evals/community/ratings.py roo-judgements.jsonl` to inspect
aggregate counts for either set of examples. The importer rejects unknown or
altered examples. A reviewer can save the resulting JSON as the optional
style profile. No reviewed text, personal history or verdict is a runtime
instruction. No model weights change.
