# NEAR Intents — what AgentPay Guard actually builds (and what it does not)

Status: **documented request shape, DEMO ONLY**. No wallet, no signature,
no solver call, no funds moved. This file is the Thursday (12 Nov) Intents
work, written so a reviewer can see exactly where the live integration plugs in.

## The flow

1. Guard reads an invoice (JSON or CSV) and checks it against the human cap
   — a default cap, or a per-supplier cap from `caps.json`.
2. Over-cap invoices split into cap-sized tranches, each
   `pending_human_approval`. Nothing is approved automatically.
3. For the first tranche, the guard builds a **quote request** — the shape a
   NEAR Intents solver expects as input — and prints it. A real integration
   would hand this object to a solver / the Intents API and wait for a quote
   back before any human approves anything.

## The quote-request payload (`build_intents_quote_request`)

```json
{
  "intent": "swap_and_pay",
  "request": {
    "asset_in": "USD",
    "asset_out": "NEAR",
    "amount_in_usd": 500.0,
    "payee": "Acme Supplies Ltd.",
    "reference": "INV-2026-114",
    "deadline_days": 14
  },
  "guard": {
    "cap_usd": 1000.0,
    "approved": false,
    "reason": "amount $1,250.00 exceeds cap $1,000.00 — split into 2 tranches, human approval required",
    "tranches_total": 2
  },
  "safety_note": "DEMO ONLY — no wallet, no signature, no funds moved."
}
```

Field notes:

| Field | Meaning |
|---|---|
| `intent: swap_and_pay` | What the agent wants done: convert and pay a supplier. |
| `asset_in / asset_out` | USD in, NEAR out — the solver quotes the conversion. |
| `amount_in_usd` | First tranche only — never the whole over-cap invoice at once. |
| `payee / reference` | Supplier name + invoice id, so the payment is traceable. |
| `deadline_days` | Invoice due window (from the invoice itself). |
| `guard` | The human cap, the decision, and how many tranches exist — the solver sees the guardrail, not just the amount. |

## What a live integration would change (not done here)

- Submit this object to a NEAR Intents solver endpoint and read back a
  signed quote (rate, expiry, solver address) instead of printing the request.
- Hold the quote until a human approves the tranche, then sign with a real
  wallet (testnet first). Today the code never touches a wallet at all.
- Record the solver's quote id in the decision log (`decisions.jsonl`).

## Demo evidence

```bash
python3 agentpay_guard.py --demo
python3 agentpay_guard.py sample_invoices.csv --caps caps.json --log decisions.jsonl
python3 agentpay_guard.py sample_invoices_level2.csv --caps caps.json \
    --suppliers suppliers.json --history history.json --budget 1000
python3 test_agentpay_guard.py   # 17 tests, stdlib only
```

The CSV run checks 3 sample invoices end to end: Acme $1,250 with its own
$1,000 cap splits into $1,000 + $250 (both pending approval), Beta Med $400
is approved in one tranche under the $500 default cap, and Gamma Tools
$500 is approved exactly at the cap.
