# Luma → Stripe → Xero reconciliation

Pulls Luma ticket sales and Stripe payments, merges them, and writes a
**reconciliation pack**:

1. **`<out>.xlsx`** — the audit trail, two tabs:
   - **Sales detail** — one row per Stripe charge, linked to its Luma sale and payout.
   - **Payout summary** — one row per Stripe payout = the lump sum that hits your bank.
2. **`<out>_cowork_brief.md`** — the Claude Cowork hand-off. One section per payout,
   pre-filled with the Xero **Create** fields (Who / What / Why / Event Name /
   Project Name / Tax Rate) and split lines that total to the exact bank deposit.

The pull is **payout-driven**: it starts from every payout that arrived in the
window and pulls every charge inside it, so each payout's lines tie to the cent
against the bank line.

## Quick look (no keys needed)

    pip install -r requirements.txt
    python luma_stripe_merge.py --mock --out sample_reconciliation.xlsx

## Real run

1. Copy `.env.example` to `.env` in this script directory. Set `LUMA_AUSTRALIAN_AI_API_KEY` for Australian AI, keep `LUMA_API_KEY` for MLAI history and supply the restricted read-only `STRIPE_API_KEY`. Keep these credentials out of Public Roo.
2. Pick the window
   - `python luma_stripe_merge.py --days 30 --out last30.xlsx`   (rolling last 30 days — the default)
   - `python luma_stripe_merge.py --since 2026-06-01 --until 2026-06-30 --out june.xlsx`
   - `python luma_stripe_merge.py --month 2026-06 --out june.xlsx`

## Event names → Xero
`cp event_map.example.json event_map.json` and map each Luma event name to the
exact Xero **Event Name** tracking option. Unmapped events show a `⚠ pick`
prompt in the brief so Cowork chooses the dropdown value manually. Edit the
account names (Ticket Sales / Stripe Fees / Luma Fees) at the top of
`luma_stripe_merge.py` to match your chart of accounts.

## How the match works
The script checks each key against the expected calendar ID and reads guests only for managed Luma events. Shared IDs use Australian AI first. Either key can run alone when a calendar is disconnected. A failed configured calendar stops the report so a partial read cannot appear complete.

For each charge, match the order ID in the Stripe description or a unique buyer email, amount and currency. Stripe’s event ID narrows the match when present. Ambiguous or conflicting evidence leaves the charge labelled `UNKNOWN (no Luma match)` for manual review. The payout total still includes it.

## Then reconcile in Xero
Booked as **gross income + fees**: each payout's bank line is split into ticket-income line(s) per event (gross) minus a Stripe-fee and a Luma-fee line, netting to the deposit. Cowork fills the Create form per the brief; **a human clicks OK to confirm.** Only Stripe/Luma deposits are touched — every other bank line is left alone. See [the reconciliation plan](../../.agents/plans/Luma-Stripe-Xero-Reconciliation-Plan.md).

## Notes
- Live API calls follow the Luma/Stripe REST docs; validate field names on the first real run.
- Money is per-currency; no cross-currency conversion. Read-only: never writes to Luma/Stripe/Xero.
