"""AgentPay Guard — alpha demo / product test (NEAR Intents payment guardrails).

Track: Real-World Money.
Idea: a small guard agent that reads a supplier invoice, checks the amount
against a human-set spending cap, and builds a payment plan as a NEAR
Intents quote request — WITHOUT moving any real money.

This is a demo / simulation skeleton: no wallet keys, no mainnet calls,
no real funds. The Intents payload is a structured quote request that a
real solver integration would submit; here it is built and printed so the
flow can be demoed end-to-end on testnet data.

Usage:
    python3 agentpay_guard.py --demo            # run the sample invoice
    python3 agentpay_guard.py invoice.json      # check your own invoice
    python3 agentpay_guard.py invoice.json --cap 500   # cap in USD
    python3 agentpay_guard.py invoices.csv --caps caps.json --log decisions.jsonl
    # Level 2 (multi-check agent):
    python3 agentpay_guard.py sample_invoices_level2.csv --caps caps.json \
        --suppliers suppliers.json --history history.json --budget 1000
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


@dataclass
class Invoice:
    supplier: str
    invoice_id: str
    amount_usd: float
    currency: str = "USD"
    due_days: int = 14
    items: list = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> "Invoice":
        return cls(
            supplier=str(data["supplier"]),
            invoice_id=str(data["invoice_id"]),
            amount_usd=float(data["amount_usd"]),
            currency=str(data.get("currency", "USD")),
            due_days=int(data.get("due_days", 14)),
            items=list(data.get("items", [])),
        )


@dataclass
class GuardDecision:
    approved: bool
    reason: str
    amount_usd: float
    cap_usd: float
    tranches: list = field(default_factory=list)
    cap_source: str = "default"  # "default" or "supplier:<name>"
    # Level 2 (multi-check agent): every check the guard ran, and the
    # soft flags it raised. Empty when no Level 2 context was given.
    checks: list = field(default_factory=list)
    flags: list = field(default_factory=list)


@dataclass
class GuardContext:
    """Level 2 context: everything the guard knows beyond the cap.

    All fields are optional — a check is skipped when its data is absent,
    so Level 1 behaviour is unchanged when no context is passed.
    """
    seen_invoice_ids: set = field(default_factory=set)  # "supplier:invoice_id"
    history: dict = field(default_factory=dict)  # supplier -> [past amounts]
    allowlist: set | None = None  # when set, unknown suppliers are held
    denylist: set = field(default_factory=set)  # always blocked
    budget_usd: float | None = None  # monthly budget cap
    spent_usd: float = 0.0  # approved spend so far this month


def load_suppliers(path: str | Path) -> tuple:
    """Load {"allowlist": [...], "denylist": [...]} from JSON.

    Either list may be absent. Returns (allowlist or None, denylist set).
    """
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    if not isinstance(raw, dict):
        raise ValueError("suppliers file must be a JSON object")
    allow = raw.get("allowlist")
    allowlist = {str(s) for s in allow} if allow is not None else None
    deny = raw.get("denylist") or []
    return allowlist, {str(s) for s in deny}


def load_history(path: str | Path) -> dict:
    """Load {supplier: [past invoice amounts]} from JSON.

    Only positive numbers are kept; a supplier needs at least 2 past
    amounts before the anomaly check uses it.
    """
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    if not isinstance(raw, dict):
        raise ValueError("history file must be a JSON object")
    history = {}
    for supplier, amounts in raw.items():
        clean = [float(a) for a in amounts if float(a) > 0]
        if clean:
            history[str(supplier)] = clean
    return history


def load_seen_from_log(path: str | Path) -> set:
    """Seed the duplicate check from a decisions.jsonl log.

    Returns {"supplier:invoice_id"} for every logged decision.
    """
    seen = set()
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("supplier") and entry.get("invoice_id"):
                seen.add(f"{entry['supplier']}:{entry['invoice_id']}")
    return seen


def load_caps(path: str | Path) -> dict:
    """Load per-supplier caps from JSON: {"Acme Supplies Ltd.": 1000, ...}.

    Unknown suppliers fall back to the default --cap. Caps must be
    positive numbers; a bad file raises ValueError with a plain message.
    """
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    if not isinstance(raw, dict):
        raise ValueError("caps file must be a JSON object {supplier: cap}")
    caps = {}
    for supplier, cap in raw.items():
        cap = float(cap)
        if cap <= 0:
            raise ValueError(f"cap for {supplier!r} must be positive")
        caps[str(supplier)] = cap
    return caps


def effective_cap(supplier: str, default_cap: float, caps: dict | None) -> tuple:
    """Return (cap, source) for a supplier, falling back to the default."""
    if caps and supplier in caps:
        return caps[supplier], f"supplier:{supplier}"
    return default_cap, "default"


def load_invoices_csv(path: str | Path) -> list:
    """Load invoices from CSV with header:
    supplier,invoice_id,amount_usd,currency,due_days,items
    items are ';'-separated. Blank lines are skipped."""
    invoices = []
    with open(path, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            if not row.get("supplier") or not row.get("invoice_id"):
                continue
            items = [i.strip() for i in (row.get("items") or "").split(";") if i.strip()]
            invoices.append(Invoice(
                supplier=row["supplier"].strip(),
                invoice_id=row["invoice_id"].strip(),
                amount_usd=float(row["amount_usd"]),
                currency=(row.get("currency") or "USD").strip(),
                due_days=int(row.get("due_days") or 14),
                items=items,
            ))
    if not invoices:
        raise ValueError("no invoices found in CSV")
    return invoices


def append_decision_log(path: str | Path, invoice: Invoice,
                        decision: GuardDecision) -> None:
    """Append one JSON line per guard decision (audit trail, no money)."""
    entry = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "supplier": invoice.supplier,
        "invoice_id": invoice.invoice_id,
        "amount_usd": invoice.amount_usd,
        "cap_usd": decision.cap_usd,
        "cap_source": decision.cap_source,
        "approved": decision.approved,
        "reason": decision.reason,
        "tranches": decision.tranches,
        "flags": decision.flags,
        "checks": decision.checks,
    }
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _hold(invoice: Invoice, cap_usd: float, cap_source: str,
          reason: str, checks: list, flags: list) -> GuardDecision:
    """A held invoice: nothing is payable until a human reviews it."""
    return GuardDecision(False, reason, invoice.amount_usd, cap_usd,
                         tranches=[], cap_source=cap_source,
                         checks=checks, flags=flags)


def check_invoice(invoice: Invoice, cap_usd: float,
                  caps: dict | None = None,
                  context: GuardContext | None = None) -> GuardDecision:
    """Guard decision: Level 2 multi-check, then the Level 1 cap rule.

    Level 2 runs first, only when a `context` is given (no context means
    exactly the old Level 1 behaviour). Checks, in order:
    1. denylist — a blocked supplier is rejected outright.
    2. duplicate — an invoice id already seen for this supplier is held.
    3. allowlist — when an allowlist exists, an unknown supplier is held
       (first payment to a new supplier needs human review).
    4. anomaly — amount over 2x the supplier's past average (needs >= 2
       past invoices) is held as unusually large.
    5. budget — an invoice that would push monthly spend over the budget
       is held.
    Then the Level 1 cap rule: within cap -> one tranche, ready for human
    approval; over cap -> split into cap-sized tranches, all pending human
    approval. Nothing is ever paid automatically.
    `caps` is an optional {supplier: cap} map; a supplier's own cap
    overrides the default `cap_usd` for that supplier only.
    """
    cap_usd, cap_source = effective_cap(invoice.supplier, cap_usd, caps)
    checks: list = []
    flags: list = []

    def record(name: str, passed: bool, detail: str) -> None:
        checks.append({"check": name, "passed": passed, "detail": detail})

    if invoice.amount_usd <= 0:
        record("positive_amount", False, "amount must be positive")
        return _hold(invoice, cap_usd, cap_source, "amount must be positive",
                     checks, flags)

    if context is not None:
        # 1. Denylist — hard block.
        if invoice.supplier in context.denylist:
            record("denylist", False,
                   f"supplier {invoice.supplier!r} is on the denylist")
            flags.append("denylisted_supplier")
            return _hold(invoice, cap_usd, cap_source,
                         f"supplier {invoice.supplier!r} is denylisted — "
                         f"rejected, human review required",
                         checks, flags)
        record("denylist", True, "supplier not denylisted")

        # 2. Duplicate invoice id for this supplier.
        key = f"{invoice.supplier}:{invoice.invoice_id}"
        if key in context.seen_invoice_ids:
            record("duplicate", False,
                   f"invoice {invoice.invoice_id!r} already seen for "
                   f"{invoice.supplier!r}")
            flags.append("duplicate_invoice")
            return _hold(invoice, cap_usd, cap_source,
                         f"duplicate invoice {invoice.invoice_id!r} for "
                         f"{invoice.supplier!r} — held for human review",
                         checks, flags)
        record("duplicate", True, "invoice id not seen before")

        # 3. Allowlist — unknown supplier is held, not rejected.
        if context.allowlist is not None:
            if invoice.supplier not in context.allowlist:
                record("allowlist", False,
                       f"supplier {invoice.supplier!r} is not on the "
                       f"allowlist (first payment needs human review)")
                flags.append("new_supplier")
                return _hold(invoice, cap_usd, cap_source,
                             f"new supplier {invoice.supplier!r} — first "
                             f"payment held for human review",
                             checks, flags)
            record("allowlist", True, "supplier is on the allowlist")

        # 4. Anomaly — amount vs this supplier's own history.
        past = context.history.get(invoice.supplier, [])
        if len(past) >= 2:
            avg = sum(past) / len(past)
            if invoice.amount_usd > 2 * avg:
                ratio = invoice.amount_usd / avg
                record("anomaly", False,
                       f"amount ${invoice.amount_usd:,.2f} is {ratio:.2f}x "
                       f"the supplier's average ${avg:,.2f} "
                       f"({len(past)} past invoices)")
                flags.append("unusual_amount")
                return _hold(invoice, cap_usd, cap_source,
                             f"unusually large for {invoice.supplier!r}: "
                             f"${invoice.amount_usd:,.2f} vs average "
                             f"${avg:,.2f} — held for human review",
                             checks, flags)
            record("anomaly", True,
                   f"amount ${invoice.amount_usd:,.2f} within 2x average "
                   f"${avg:,.2f}")
        else:
            record("anomaly", True,
                   "not enough history for an anomaly check "
                   f"({len(past)} past invoice(s))")

        # 5. Monthly budget — approved spend so far + this invoice.
        if context.budget_usd is not None:
            remaining = context.budget_usd - context.spent_usd
            if invoice.amount_usd > remaining:
                record("budget", False,
                       f"amount ${invoice.amount_usd:,.2f} exceeds "
                       f"remaining monthly budget ${remaining:,.2f} "
                       f"(budget ${context.budget_usd:,.2f}, spent "
                       f"${context.spent_usd:,.2f})")
                flags.append("budget_exceeded")
                return _hold(invoice, cap_usd, cap_source,
                             f"exceeds remaining monthly budget "
                             f"${remaining:,.2f} — held for human review",
                             checks, flags)
            record("budget", True,
                   f"${invoice.amount_usd:,.2f} fits remaining budget "
                   f"${remaining:,.2f}")

    # Level 1 cap rule (unchanged).
    record("cap", True, f"cap ${cap_usd:,.2f} ({cap_source})")
    if invoice.amount_usd <= cap_usd:
        return GuardDecision(
            True, "within human spending cap",
            invoice.amount_usd, cap_usd,
            tranches=[{"tranche": 1, "amount_usd": invoice.amount_usd,
                       "status": "ready_for_human_approval"}],
            cap_source=cap_source, checks=checks, flags=flags,
        )
    # Over cap: split into cap-sized tranches, all pending human approval.
    remaining = invoice.amount_usd
    tranches = []
    n = 1
    while remaining > 0:
        chunk = min(cap_usd, remaining)
        tranches.append({"tranche": n, "amount_usd": round(chunk, 2),
                         "status": "pending_human_approval"})
        remaining = round(remaining - chunk, 2)
        n += 1
    return GuardDecision(
        False,
        f"amount ${invoice.amount_usd:,.2f} exceeds cap ${cap_usd:,.2f} "
        f"— split into {len(tranches)} tranches, human approval required",
        invoice.amount_usd, cap_usd, tranches=tranches,
        cap_source=cap_source, checks=checks, flags=flags,
    )


def build_intents_quote_request(invoice: Invoice,
                                decision: GuardDecision) -> dict:
    """Build the NEAR Intents quote-request payload for the approved part.

    This is the *request* shape (asset in -> asset out, exact amount,
    deadline) — a solver would fill the quote. No signing, no submission.
    """
    first = decision.tranches[0] if decision.tranches else {"amount_usd": 0}
    return {
        "intent": "swap_and_pay",
        "request": {
            "asset_in": "USD",
            "asset_out": "NEAR",
            "amount_in_usd": first["amount_usd"],
            "payee": invoice.supplier,
            "reference": invoice.invoice_id,
            "deadline_days": invoice.due_days,
        },
        "guard": {
            "cap_usd": decision.cap_usd,
            "approved": decision.approved,
            "reason": decision.reason,
            "tranches_total": len(decision.tranches),
            "flags": decision.flags,
        },
        "safety_note": "DEMO ONLY — no wallet, no signature, no funds moved.",
    }


def run_demo(cap_usd: float = 500.0) -> dict:
    sample = {
        "supplier": "Acme Supplies Ltd.",
        "invoice_id": "INV-2026-114",
        "amount_usd": 1250.0,
        "currency": "USD",
        "due_days": 14,
        "items": ["PLA filament 10kg", "Nozzles x5"],
    }
    invoice = Invoice.from_dict(sample)
    decision = check_invoice(invoice, cap_usd)
    quote = build_intents_quote_request(invoice, decision)
    result = {
        "invoice": sample,
        "decision": {
            "approved": decision.approved,
            "reason": decision.reason,
            "tranches": decision.tranches,
        },
        "intents_quote_request": quote,
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return result


def check_one(invoice: Invoice, cap_usd: float,
              caps: dict | None, log_path: str | None,
              context: GuardContext | None = None) -> dict:
    decision = check_invoice(invoice, cap_usd, caps, context)
    quote = build_intents_quote_request(invoice, decision)
    if context is not None:
        # Learn from this invoice: it is now "seen", and approved spend
        # counts toward the monthly budget for the next invoice.
        context.seen_invoice_ids.add(f"{invoice.supplier}:{invoice.invoice_id}")
        if decision.approved:
            context.spent_usd = round(context.spent_usd + invoice.amount_usd, 2)
    if log_path:
        append_decision_log(log_path, invoice, decision)
    return {"supplier": invoice.supplier,
            "invoice_id": invoice.invoice_id,
            "decision": {"approved": decision.approved,
                         "reason": decision.reason,
                         "cap_usd": decision.cap_usd,
                         "cap_source": decision.cap_source,
                         "tranches": decision.tranches,
                         "flags": decision.flags,
                         "checks": decision.checks},
            "intents_quote_request": quote}


def build_context(args) -> GuardContext | None:
    """Build the Level 2 context from CLI flags; None if none given."""
    if not (args.suppliers or args.history or args.budget is not None
            or args.seen):
        return None
    allowlist, denylist = (None, set())
    if args.suppliers:
        allowlist, denylist = load_suppliers(args.suppliers)
    history = load_history(args.history) if args.history else {}
    seen = load_seen_from_log(args.seen) if args.seen else set()
    return GuardContext(seen_invoice_ids=seen, history=history,
                        allowlist=allowlist, denylist=denylist,
                        budget_usd=args.budget)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="AgentPay Guard demo")
    parser.add_argument("invoice", nargs="?",
                        help="invoice JSON file, or a CSV of invoices")
    parser.add_argument("--cap", type=float, default=500.0,
                        help="default human spending cap in USD (default 500)")
    parser.add_argument("--caps", help="JSON file of per-supplier caps")
    parser.add_argument("--log", help="append each decision to this .jsonl log")
    parser.add_argument("--demo", action="store_true",
                        help="run the built-in sample invoice")
    # Level 2 (multi-check agent) — each flag is optional; without any of
    # them the guard behaves exactly as Level 1.
    parser.add_argument("--suppliers",
                        help="JSON file {allowlist: [...], denylist: [...]}")
    parser.add_argument("--history",
                        help="JSON file {supplier: [past invoice amounts]}")
    parser.add_argument("--budget", type=float, default=None,
                        help="monthly budget in USD (Level 2)")
    parser.add_argument("--seen",
                        help=".jsonl decision log to seed duplicate detection")
    args = parser.parse_args(argv)

    if args.demo or not args.invoice:
        run_demo(args.cap)
        return 0

    caps = load_caps(args.caps) if args.caps else None
    context = build_context(args)
    if args.invoice.lower().endswith(".csv"):
        invoices = load_invoices_csv(args.invoice)
        results = [check_one(inv, args.cap, caps, args.log, context)
                   for inv in invoices]
        print(json.dumps({"invoices_checked": len(results), "results": results},
                         indent=2, ensure_ascii=False))
        return 0

    with open(args.invoice, encoding="utf-8") as fh:
        invoice = Invoice.from_dict(json.load(fh))
    print(json.dumps(check_one(invoice, args.cap, caps, args.log, context),
                     indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
