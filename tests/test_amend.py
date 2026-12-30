"""Tests for agents/lib/amend.py — 1040-X three-column engine (F3)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agents.lib import amend as AM  # noqa: E402


def _result(agi=100000, deductions=30000, qbi=0, taxable=70000, tax=12000,
            credits=2000, other=0, total_tax=10000, wh=9000, est=0,
            payments=None, overpayment=None, sched_1a=0):
    payments = wh + est if payments is None else payments
    overpayment = max(0, payments - total_tax) if overpayment is None else overpayment
    return {
        "meta": {"limitations": ["State: CA includes manual worksheets and capability gates."]},
        "form_1040": {
            "line_11_agi": agi,
            "line_12_standard_deduction": deductions,
            "line_13a_qbi_deduction": qbi,
            "line_13b_schedule_1a_deductions": sched_1a,
            "line_14_total_deductions": deductions + qbi + sched_1a,
            "line_15_taxable_income": taxable,
            "line_16_tax": tax,
            "line_21_total_credits": credits,
            "line_23_other_taxes": other,
            "line_24_total_tax": total_tax,
            "line_25d_total_withholding": wh,
            "line_26_estimated_payments": est,
            "line_33_total_payments": payments,
            "line_34_overpayment": overpayment,
        },
    }


def _of(year, **lines):
    result = _result(**lines)
    result["meta"]["tax_year"] = year
    return result


def test_three_column_rows_hand_computed():
    # Corrected 1099 adds $2,000 dividends: AGI 100k -> 102k, taxable
    # 70k -> 72k, tax 12k -> 12.44k, total tax 10k -> 10.44k.
    orig = _result()
    corr = _result(agi=102000, taxable=72000, tax=12440, total_tax=10440)
    cmp = AM.three_column(orig, corr)
    by_line = {r["line"]: r for r in cmp["rows"]}
    assert by_line["1"] == {"line": "1", "label": "Adjusted gross income",
                            "original": 100000.0, "change": 2000.0,
                            "corrected": 102000.0}
    assert by_line["11"]["change"] == 440.0


def test_charitable_non_itemizer_maps_to_1040x_line_4c():
    # Codex (PR #46): a §170(p) line-13c change must surface as 1040-X line 4c,
    # so the 1 − 2 − 4a − 4b − 4c = 5 arithmetic reconciles for the amendment.
    orig = _result()
    orig["form_1040"]["line_13c_charitable_non_itemizer"] = 0
    corr = _result(taxable=68000)
    corr["form_1040"]["line_13c_charitable_non_itemizer"] = 2000
    by_line = {r["line"]: r for r in AM.three_column(orig, corr)["rows"]}
    assert "4c" in by_line
    assert by_line["4c"]["change"] == 2000.0
    assert by_line["4c"]["corrected"] == 2000.0


def test_balance_mechanics_owed_after_original_refund():
    """Original: tax 10k, payments 11k -> 1k refund received.
    Corrected: tax 10.44k, payments unchanged 11k, paid nothing with
    original. Line 16 = 11k, line 17 = 1k, line 18 = 10k ->
    owed = 10,440 - 10,000 = 440."""
    orig = _result(payments=11000, overpayment=1000)
    corr = _result(agi=102000, taxable=72000, tax=12440, total_tax=10440,
                   payments=11000)
    cmp = AM.three_column(orig, corr)
    assert cmp["line_16_paid_with_original"] == 0.0
    assert cmp["line_17_total_payments"] == 11000.0
    assert cmp["line_18_original_overpayment"] == 1000.0
    assert cmp["line_19_net_payments"] == 10000.0
    assert cmp["amount_owed"] == 440.0
    assert cmp["refund"] == 0.0


def test_balance_mechanics_refund_with_paid_with_original():
    """Original balance-due return: tax 10k, payments 9k, taxpayer PAID
    the $1k with the return. Correction lowers tax to 9.5k. Line 16 =
    9k + 1k = 10k, line 17 = 0 -> refund = 10k - 9.5k = 500."""
    orig = _result(payments=9000)
    corr = _result(total_tax=9500, payments=9000)
    cmp = AM.three_column(orig, corr, paid_with_original=1000)
    assert cmp["line_16_paid_with_original"] == 1000.0
    assert cmp["line_17_total_payments"] == 10000.0
    assert cmp["refund"] == 500.0
    assert cmp["amount_owed"] == 0.0


def test_line_15_refundable_credits_derived():
    # payments 12k = wh 9k + est 0 + 3k refundable -> line 15 = 3k.
    orig = _result(payments=12000)
    corr = _result(payments=12500)
    by_line = {r["line"]: r for r in AM.three_column(orig, corr)["rows"]}
    assert by_line["15"]["original"] == 3000.0
    assert by_line["15"]["corrected"] == 3500.0


def test_uncomputed_side_rejected():
    good = _result()
    bad = _result()
    bad["meta"]["limitations"] = []
    with pytest.raises(AM.AmendError):
        AM.three_column(bad, good)
    with pytest.raises(AM.AmendError):
        AM.three_column(good, bad)


def test_paid_with_original_validation():
    for bad in (float("nan"), -1, True, "1000"):
        with pytest.raises(AM.AmendError):
            AM.three_column(_result(), _result(), paid_with_original=bad)


def test_ledger_changes_added_removed_changed():
    before = {"records": [
        {"file": "documents/w2.pdf", "payer": "Acme",
         "key_boxes": {"wages": 100000, "federal_withholding_w2": 9000}},
        {"file": "documents/old.pdf", "payer": "Gone Bank",
         "key_boxes": {"taxable_interest": 50}},
    ]}
    after = {"records": [
        {"file": "documents/w2.pdf", "payer": "Acme",
         "key_boxes": {"wages": 100000, "federal_withholding_w2": 9500}},
        {"file": "documents/div_corrected.pdf", "payer": "Broker X",
         "key_boxes": {"ordinary_dividends": 2000}},
    ]}
    bullets = AM.ledger_changes(before, after)
    joined = "\n".join(bullets)
    assert "ADDED document documents/div_corrected.pdf (Broker X)" in joined
    assert "REMOVED document documents/old.pdf (Gone Bank)" in joined
    assert "CHANGED documents/w2.pdf (Acme) federal_withholding_w2: 9000 → 9500" in joined
    assert "wages" not in joined.replace("wages: 100000", "")  # unchanged


def test_ledger_no_changes_points_to_answers():
    l = {"records": [{"file": "documents/a.pdf", "key_boxes": {"wages": 1}}]}
    bullets = AM.ledger_changes(l, l)
    assert any("answers.md" in b for b in bullets)


def test_a_legacy_path_spelling_is_not_an_amendment():
    original = {"file": r"documents\W2.pdf", "key_boxes": {"wages": 123}}
    current = {**original, "file": "documents/W2.pdf"}
    bullets = AM.ledger_changes({"records": [original]}, {"records": [current]})
    assert len(bullets) == 1 and bullets[0].startswith("No parse-ledger differences")


def test_source_aliases_are_refused_in_an_amendment_ledger():
    original = {"file": r"documents\W2.pdf", "key_boxes": {"wages": 123}}
    current = {**original, "file": "documents/W2.pdf"}
    with pytest.raises(AM.AmendError, match="as-filed ledger has a duplicate file"):
        AM.ledger_changes({"records": [original, current]}, {"records": [current]})


def test_render_markdown_shape():
    cmp = AM.three_column(_result(payments=11000, overpayment=1000),
                          _result(total_tax=10440, payments=11000))
    md = AM.render_markdown(cmp, ["ADDED document x.pdf"])
    assert "| 1 | Adjusted gross income |" in md
    assert "AMOUNT OWED" in md
    assert "Part II" in md
    assert "do not self-compute" in md


REPO = Path(__file__).resolve().parent.parent


def _write_workspace(tmp_path, orig, corr):
    as_filed = tmp_path / "archive" / "2025" / "as_filed"
    as_filed.mkdir(parents=True)
    (as_filed / "result.json").write_text(json.dumps(orig))
    (tmp_path / "result.json").write_text(json.dumps(corr))


def test_cli_end_to_end(tmp_path):
    _write_workspace(tmp_path, _of(2025, payments=11000), _of(2025, total_tax=10440, payments=11000))
    out = subprocess.run(
        [sys.executable, "-m", "agents.lib.amend", "--workspace",
         str(tmp_path), "--year", "2025", "--json"],
        capture_output=True, text=True, cwd=REPO)
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert data["comparison"]["amount_owed"] == 440.0
    assert any("Parse ledger missing" in b for b in data["part_ii_bullets"])


def test_cli_missing_snapshot_errors(tmp_path):
    (tmp_path / "result.json").write_text(json.dumps(_result()))
    out = subprocess.run(
        [sys.executable, "-m", "agents.lib.amend", "--workspace",
         str(tmp_path), "--year", "2025"],
        capture_output=True, text=True, cwd=REPO)
    assert out.returncode == 1
    assert "as-filed" in out.stderr


def test_line_2_is_deduction_only_no_qbi_double_count():
    """1040-X line 2 = 1040 line 12 (std/itemized) ONLY; QBI is line 4a.
    Mapping line 2 to line_14_total_deductions would double-count QBI and
    break 1−2−4a=5."""
    orig = _result(deductions=27700, qbi=5000, agi=100000, taxable=67300)
    corr = _result(deductions=27700, qbi=6000, agi=100000, taxable=66300)
    by_line = {r["line"]: r for r in AM.three_column(orig, corr)["rows"]}
    # Line 2 shows the deduction WITHOUT qbi; line 4a shows qbi.
    assert by_line["2"]["original"] == 27700.0
    assert by_line["4a"]["original"] == 5000.0
    assert by_line["4a"]["change"] == 1000.0
    # AGI(1) − deduction(2) − qbi(4a) reconciles to taxable(5).
    assert (by_line["1"]["corrected"] - by_line["2"]["corrected"]
            - by_line["4a"]["corrected"]) == by_line["5"]["corrected"]


def test_line_4b_schedule_1a_row():
    """Form 1040-X line 4b (added Dec 2025) carries the OBBBA Schedule 1-A
    deduction; the taxable-income arithmetic is 1 − 2 − 4a − 4b = 5."""
    orig = _result(deductions=27700, qbi=5000, sched_1a=0, agi=100000, taxable=67300)
    corr = _result(deductions=27700, qbi=5000, sched_1a=8000, agi=100000, taxable=59300)
    by_line = {r["line"]: r for r in AM.three_column(orig, corr)["rows"]}
    assert by_line["4b"]["original"] == 0.0
    assert by_line["4b"]["corrected"] == 8000.0
    assert by_line["4b"]["change"] == 8000.0
    assert (by_line["1"]["corrected"] - by_line["2"]["corrected"]
            - by_line["4a"]["corrected"] - by_line["4b"]["corrected"]
            == by_line["5"]["corrected"])


def test_a_changed_business_cost_is_named():
    from agents.lib.amend import ledger_changes

    def ledger(trade="a", **costs):
        return {"records": [{"file": "documents/books.csv", "payer": "Books", "key_boxes": {"self_employment_book_gross": 9000},
                             "business_activity_id": trade, "business_costs": costs}]}

    supplies = {"category": "supplies", "amount": 2000, "allowed": 2000, "business_use": 1}
    assert "No parse-ledger differences" in ledger_changes(ledger(s=supplies), ledger(s=supplies))[0]
    changed = ledger_changes(ledger(s=supplies), ledger(s={**supplies, "amount": 5000, "allowed": 5000}, new=supplies))
    assert changed == [
        "CHANGED documents/books.csv (Books) business cost new: allowed absent → 2000, amount absent → 2000, "
        "business_use absent → 1, category absent → supplies.",
        "CHANGED documents/books.csv (Books) business cost s: allowed 2000 → 5000, amount 2000 → 5000."]
    assert ledger_changes(ledger(s=supplies), ledger("b", s=supplies)) == [
        "CHANGED documents/books.csv (Books) trade: id a → b."]
    # One payment in a shared book moves to the other trade; nothing else changes.
    def shared(trade):
        book = ledger(trade=None)
        book["records"][0]["business_receipts"] = [
            {"payment_id": "1", "amount": 7000, "reported_by": [], "activity_id": "a"},
            {"payment_id": "2", "amount": 2000, "reported_by": [], "activity_id": trade}]
        return book
    assert ledger_changes(shared("a"), shared("b")) == [
        "CHANGED documents/books.csv (Books) receipts by trade: a 9000 → 7000, b absent → 2000."]
    assert "No parse-ledger differences" in ledger_changes(shared("b"), shared("b"))[0]
    # With one trade the book gross says it once.
    more = shared("a")
    more["records"][0]["business_receipts"][1]["amount"] = 3000
    more["records"][0]["key_boxes"]["self_employment_book_gross"] = 10000
    assert len(ledger_changes(shared("a"), more)) == 1


@pytest.mark.parametrize("side", ["as-filed", "corrected"])
@pytest.mark.parametrize("line", ["line_24_total_tax", "line_33_total_payments", "line_34_overpayment", "line_25d_total_withholding",
                                  "line_21_total_credits"])
@pytest.mark.parametrize("blank", ["absent", "null"])
def test_a_blank_total_is_not_a_zero(side, line, blank):
    """$10,440 of tax and $11,000 paid is $440 owed after a $1,000 refund. Without line 24 it read as a $10,000 refund."""
    pair = {"as-filed": _result(payments=11000), "corrected": _result(total_tax=10440, payments=11000)}
    assert AM.three_column(*pair.values())["amount_owed"] == 440.0
    form = pair[side]["form_1040"]
    if blank == "null":
        form[line] = None
    else:
        del form[line]
    with pytest.raises(AM.AmendError, match=f"{side} result.json has no figure for {line}"):
        AM.three_column(*pair.values())


@pytest.mark.parametrize("line", ["line_24_total_tax", "line_33_total_payments", "line_34_overpayment"])
def test_a_total_left_at_the_zero_of_the_template_is_found(line):
    corrected = _result(total_tax=10440, payments=11000)
    corrected["form_1040"][line] = 0
    with pytest.raises(AM.AmendError, match="corrected result.json: line 34 is not line 33 less line 24"):
        AM.three_column(_result(payments=11000), corrected)


def test_payments_left_at_zero_beside_withholding_are_found():
    with pytest.raises(AM.AmendError, match="line 33 is less than its own parts"):
        AM.three_column(_result(), _result(wh=9560, payments=0))


def test_whole_dollars_of_a_filed_copy_are_no_contradiction():
    # 10,999.50 - 10,440.40 = 559.10; the filed form rounds each line: 11,000, 10,440 and 559.
    rounded = _result(total_tax=10440, payments=11000, overpayment=559)
    assert AM.three_column(rounded, rounded)["refund"] == 1.0


@pytest.mark.parametrize("years", [(2024, 2025), (2025, 2026), (None, 2025), (2025, None)])
def test_both_returns_are_of_the_year_that_is_amended(tmp_path, capsys, years):
    _write_workspace(tmp_path, *(_of(year) for year in years))
    assert AM._main(["--workspace", str(tmp_path), "--year", "2025"]) == 1
    out = capsys.readouterr()
    assert "this amends TY2025" in out.err and not out.out


def test_a_changed_cost_of_a_sale_is_named():
    def ledger(basis, **more):
        return {"records": [{"file": "documents/broker.pdf", "payer": "Broker", "key_boxes": {"capital_proceeds": 8000},
                             "broker_sales": [{"sale_id": "lot", "proceeds": 8000, "reported_basis": basis}], **more}]}
    assert AM.ledger_changes(ledger(7000), ledger(5000)) == [
        "CHANGED documents/broker.pdf (Broker) broker_sales (reported_basis): compare the two records and write the old and the new figure here."]
    one_more = ledger(7000)
    one_more["records"][0]["broker_sales"].append({"sale_id": "second", "proceeds": 0, "reported_basis": 0})
    assert "broker_sales:" in AM.ledger_changes(ledger(7000), one_more)[0]
    # How a paper was read is no change of what it says, and an old snapshot has no `boxes`.
    read_again = ledger(7000, source_sha256="b" * 64, second_read={"amounts": {}}, boxes={"1d": 8000}, skipped=None)
    assert "No parse-ledger differences" in AM.ledger_changes(ledger(7000), read_again)[0]
