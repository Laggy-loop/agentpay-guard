# AgentPay Guard 🛡️

A policy layer that checks an AI agent's payments **before** they happen: spend caps, instalment splits, denylist and allowlist, duplicate detection, anomaly detection and monthly budgets.

Nothing is ever paid automatically. The agent prepares; a human approves.

> **Status: alpha demo / product test.** This is an early prototype built to test the product idea, not a production system. No wallet, no signature, no funds moved.

Built in Python (standard library only, no dependencies) around the NEAR "Build Beyond Boundaries" hackathon theme, November 2026.

## The idea (30 seconds)

Small suppliers send invoices. A human sets a spending cap (e.g. $500). AgentPay Guard reads the invoice, checks it against the cap, and builds a payment plan as a NEAR Intents quote request:

- **Under the cap** → one tranche, ready for human approval.
- **Over the cap** → split into cap-sized tranches, each pending human approval.

## Level 2 — five checks before the cap rule

Level 1 was one rule: *amount vs cap*. Level 2 runs five checks first, each recorded in the decision (`checks` + `flags`):

| Check | What it does | If it fails |
|---|---|---|
| **Denylist** | Supplier on the blocklist (`suppliers.json`) | Rejected outright |
| **Duplicate** | Same `supplier:invoice_id` seen before (in this run, or seeded from `--seen` log) | Held for human review |
| **Allowlist** | When an allowlist exists, a first payment to a new supplier | Held for human review |
| **Anomaly** | Amount over 2× the supplier's past average (`history.json`, needs ≥ 2 past invoices) | Held for human review |
| **Budget** | Invoice would push monthly approved spend over `--budget` | Held for human review |

The Level 2 demo file shows one row per check: Beta Med $400 approved; Acme $1,250 held as 6.25× its $200 average; Shady Trading Co. rejected (denylisted); Delta Parts $95 approved, then the same invoice again held as a duplicate; Gamma Tools $600 held — only $505 of the $1,000 monthly budget remained; New Vendor LLC held as a new supplier. Without any `--suppliers` / `--history` / `--budget` / `--seen` flag, the guard behaves exactly as Level 1.

## Run it

```bash
python3 agentpay_guard.py --demo            # sample $1,250 invoice, $500 cap
python3 agentpay_guard.py demo_invoice.json --cap 500
python3 agentpay_guard.py sample_invoices.csv --caps caps.json --log decisions.jsonl
python3 agentpay_guard.py sample_invoices_level2.csv --caps caps.json \
    --suppliers suppliers.json --history history.json --budget 1000
python3 test_agentpay_guard.py              # 17 tests, stdlib only, no deps
```

Sample output: the $1,250 invoice is split into 3 tranches ($500 + $500 + $250), all `pending_human_approval`, plus the Intents quote-request payload for the first tranche.

## Files

| File | What it is |
|---|---|
| `agentpay_guard.py` | Core logic: invoice parsing, cap check, Level 2 multi-check, Intents payload builder |
| `demo_invoice.json` | Sample supplier invoice ($1,250) |
| `sample_invoices.csv` + `caps.json` | 3-invoice end-to-end run; Acme's own $1,000 cap |
| `INTENTS.md` | What the Intents quote request is — and what a live integration would still need |
| `suppliers.json` + `history.json` | Level 2 data: allowlist/denylist + per-supplier past amounts |
| `sample_invoices_level2.csv` | 7-invoice Level 2 run — one row per check |
| `test_agentpay_guard.py` | 17 tests (9 Level 1 + 8 Level 2) |

## Honest limits

- The Intents payload here is a **request shape, not a live on-chain call** — no wallet, no signature, no solver integration yet. `INTENTS.md` documents the payload field by field and what a live integration would change.
- The guard is a decision layer, not a payment system: it never moves money and never should without a human approving each tranche.
