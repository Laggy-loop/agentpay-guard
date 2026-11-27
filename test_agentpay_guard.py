"""Tests for AgentPay Guard — run with: python3 test_agentpay_guard.py
(stdlib only, no pytest needed)"""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from agentpay_guard import (  # noqa: E402
    GuardContext, Invoice, append_decision_log, build_intents_quote_request,
    check_invoice, check_one, effective_cap, load_caps, load_history,
    load_invoices_csv, load_suppliers,
)


def test_within_cap_approved():
    inv = Invoice("Supplier", "INV-1", 400.0)
    d = check_invoice(inv, 500.0)
    assert d.approved is True
    assert len(d.tranches) == 1
    assert d.tranches[0]["amount_usd"] == 400.0


def test_exactly_at_cap_approved():
    inv = Invoice("Supplier", "INV-2", 500.0)
    assert check_invoice(inv, 500.0).approved is True


def test_over_cap_split_into_tranches():
    inv = Invoice("Supplier", "INV-3", 1250.0)
    d = check_invoice(inv, 500.0)
    assert d.approved is False
    assert len(d.tranches) == 3
    assert [t["amount_usd"] for t in d.tranches] == [500.0, 500.0, 250.0]
    assert all(t["status"] == "pending_human_approval" for t in d.tranches)


def test_non_positive_amount_rejected():
    inv = Invoice("Supplier", "INV-4", 0.0)
    assert check_invoice(inv, 500.0).approved is False


def test_quote_request_carries_guard_decision():
    inv = Invoice("Supplier", "INV-5", 400.0)
    d = check_invoice(inv, 500.0)
    q = build_intents_quote_request(inv, d)
    assert q["request"]["amount_in_usd"] == 400.0
    assert q["guard"]["approved"] is True
    assert q["guard"]["cap_usd"] == 500.0
    assert "DEMO ONLY" in q["safety_note"]


def test_supplier_cap_overrides_default():
    inv = Invoice("Acme Supplies Ltd.", "INV-6", 1250.0)
    d = check_invoice(inv, 500.0, caps={"Acme Supplies Ltd.": 1000.0})
    assert d.cap_usd == 1000.0
    assert d.cap_source == "supplier:Acme Supplies Ltd."
    assert [t["amount_usd"] for t in d.tranches] == [1000.0, 250.0]


def test_unknown_supplier_falls_back_to_default():
    inv = Invoice("Nobody Ltd.", "INV-7", 600.0)
    d = check_invoice(inv, 500.0, caps={"Acme Supplies Ltd.": 1000.0})
    assert d.cap_usd == 500.0
    assert d.cap_source == "default"
    assert len(d.tranches) == 2


def test_effective_cap_and_bad_caps_file():
    assert effective_cap("Acme", 500.0, {"Acme": 1000.0}) == (1000.0, "supplier:Acme")
    assert effective_cap("Other", 500.0, {"Acme": 1000.0}) == (500.0, "default")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump({"Bad Supplier": -5}, fh)
        bad = fh.name
    try:
        load_caps(bad)
        raise AssertionError("negative cap should raise ValueError")
    except ValueError:
        pass


def test_csv_loading_and_decision_log():
    here = Path(__file__).parent
    invoices = load_invoices_csv(here / "sample_invoices.csv")
    assert len(invoices) == 3
    assert invoices[0].supplier == "Acme Supplies Ltd."
    assert invoices[0].items == ["PLA filament 10kg", "Nozzles x5"]
    caps = load_caps(here / "caps.json")
    decisions = [check_invoice(inv, 500.0, caps) for inv in invoices]
    assert decisions[0].tranches[0]["amount_usd"] == 1000.0
    assert decisions[1].approved is True
    assert decisions[2].approved is True  # exactly at the $500 cap
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as fh:
        log = fh.name
    append_decision_log(log, invoices[0], decisions[0])
    entry = json.loads(Path(log).read_text(encoding="utf-8").strip())
    assert entry["invoice_id"] == "INV-2026-114"
    assert entry["cap_usd"] == 1000.0
    assert entry["approved"] is False


def test_level1_unchanged_without_context():
    # No context -> exactly the old behaviour, with an empty flags list.
    inv = Invoice("Acme Supplies Ltd.", "INV-L2-0", 1250.0)
    d = check_invoice(inv, 500.0)
    assert d.approved is False
    assert [t["amount_usd"] for t in d.tranches] == [500.0, 500.0, 250.0]
    assert d.flags == []
    assert [c["check"] for c in d.checks] == ["cap"]


def test_duplicate_invoice_held():
    ctx = GuardContext(seen_invoice_ids={"Delta Parts:INV-1"})
    inv = Invoice("Delta Parts", "INV-1", 95.0)
    d = check_invoice(inv, 500.0, context=ctx)
    assert d.approved is False
    assert d.flags == ["duplicate_invoice"]
    assert d.tranches == []
    assert "duplicate" in d.reason


def test_denylisted_supplier_rejected():
    ctx = GuardContext(denylist={"Shady Trading Co."})
    inv = Invoice("Shady Trading Co.", "INV-9", 100.0)
    d = check_invoice(inv, 500.0, context=ctx)
    assert d.approved is False
    assert d.flags == ["denylisted_supplier"]
    assert d.tranches == []


def test_unknown_supplier_held_when_allowlist_set():
    ctx = GuardContext(allowlist={"Acme Supplies Ltd."})
    inv = Invoice("New Vendor LLC", "INV-8", 150.0)
    d = check_invoice(inv, 500.0, context=ctx)
    assert d.approved is False
    assert d.flags == ["new_supplier"]
    # Without an allowlist, the same invoice is not held for being new.
    ctx2 = GuardContext()
    assert check_invoice(inv, 500.0, context=ctx2).approved is True


def test_anomaly_flagged_when_over_2x_average():
    ctx = GuardContext(history={"Acme Supplies Ltd.": [200.0, 210.0, 190.0]})
    inv = Invoice("Acme Supplies Ltd.", "INV-7", 1250.0)
    d = check_invoice(inv, 500.0, context=ctx)
    assert d.approved is False
    assert d.flags == ["unusual_amount"]
    assert "200.00" in d.reason  # the supplier's average is in the reason


def test_no_anomaly_when_within_range():
    ctx = GuardContext(history={"Beta Med Co.": [380.0, 420.0]})
    inv = Invoice("Beta Med Co.", "INV-6", 400.0)
    d = check_invoice(inv, 500.0, context=ctx)
    assert d.approved is True
    assert d.flags == []


def test_budget_exceeded_held():
    ctx = GuardContext(budget_usd=1000.0, spent_usd=495.0)
    over = Invoice("Gamma Tools", "INV-5", 600.0)
    d = check_invoice(over, 500.0, context=ctx)
    assert d.approved is False
    assert d.flags == ["budget_exceeded"]
    fits = Invoice("Gamma Tools", "INV-4", 500.0)
    assert check_invoice(fits, 500.0, context=ctx).approved is True


def test_level2_csv_end_to_end():
    here = Path(__file__).parent
    invoices = load_invoices_csv(here / "sample_invoices_level2.csv")
    assert len(invoices) == 7
    allowlist, denylist = load_suppliers(here / "suppliers.json")
    history = load_history(here / "history.json")
    ctx = GuardContext(history=history, allowlist=allowlist,
                       denylist=denylist, budget_usd=1000.0)
    caps = load_caps(here / "caps.json")
    results = [check_one(inv, 500.0, caps, None, ctx) for inv in invoices]
    approved = [r["decision"]["approved"] for r in results]
    assert approved == [True, False, False, True, False, False, False]
    flags = [r["decision"]["flags"] for r in results]
    assert flags[0] == []
    assert flags[1] == ["unusual_amount"]
    assert flags[2] == ["denylisted_supplier"]
    assert flags[3] == []
    assert flags[4] == ["duplicate_invoice"]
    assert flags[5] == ["budget_exceeded"]
    assert flags[6] == ["new_supplier"]
    # The context learned: spent is only the approved amounts.
    assert ctx.spent_usd == 495.0
    # The Intents payload of a held invoice carries the flags.
    assert results[1]["intents_quote_request"]["guard"]["flags"] == [
        "unusual_amount"]


if __name__ == "__main__":
    tests = [fn for name, fn in list(globals().items()) if name.startswith("test_")]
    for fn in tests:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"All {len(tests)} tests passed.")
