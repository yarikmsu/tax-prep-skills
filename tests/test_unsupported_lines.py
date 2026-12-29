"""Four typed lines raise a refund and no document proves them: 10, 13c, 25c and 27. An outside review filed all four with no support."""
import sys

import pytest

from agents.lib import material_evidence, receipt
from agents.lib.return_builder import Blocked, _check_line_13c
from evals import ca_filing_2025 as release

EIC, ADJUSTMENTS, WITHHOLDING = "input.earned_income_credit", "input.adjustments", "input.other_withholding"
LOSS, EARNED, CA_LESS = "input.other_income_loss", "input.earned_income", "input.ca_other_subtractions"
ITEMS = {EIC, ADJUSTMENTS, WITHHOLDING, LOSS, EARNED, CA_LESS}


class _W2:
    skipped, form_type = None, "W-2"

    def __init__(self, box_5, box_6=None):
        self.key_boxes = (("medicare_wages", box_5),) + ((("medicare_tax_withheld", box_6),) if box_6 is not None else ())


def _asked(form, ledger=(), **sections):
    result = {"meta": {"tax_year": 2025, "filing_status": "Single"}, "form_1040": form, **sections}
    law = {"tax_year": 2025, "federal": {"additional_medicare_tax": {"rate": .009}}}
    return ITEMS & set(material_evidence._required_filing_inputs(result, {"filing_status": "Single"}, law, ledger=list(ledger)))


def _business(remaining):
    return {"schedule_se": {"computed_tax_year": 2025, "inputs": {"remaining_adjustments": remaining}}}


@pytest.mark.parametrize("form, ledger, sections, asked", [
    ({}, [], {}, set()),
    ({"line_27_eic": 500}, [], {}, {EIC}),
    ({"line_10_adjustments": 2500}, [], {}, {ADJUSTMENTS}),
    ({"line_10_adjustments": 706}, [], _business(0), set()),  # half of the self-employment tax, which the engine works out
    ({"line_10_adjustments": 2706}, [], _business(2000), {ADJUSTMENTS}),
    # The engine proves a plan (line 16) and health insurance (line 17) from their own documents. Only the rest is typed.
    ({"line_10_adjustments": 2906}, [], {"schedule_se": _business(2200)["schedule_se"] | {"schedule_1_line_16_retirement": 1000, "schedule_1_line_17_health": 1200}}, set()),
    ({"line_10_adjustments": 2906}, [], {"schedule_se": _business(2300)["schedule_se"] | {"schedule_1_line_16_retirement": 1000, "schedule_1_line_17_health": 1200}}, {ADJUSTMENTS}),
    ({"line_10_adjustments": 2500}, [], {"schedule_se": {"inputs": {"remaining_adjustments": None}}}, {ADJUSTMENTS}),  # the template
    ({"line_25c_other_withholding": 1500}, [], {}, {WITHHOLDING}),
    # Form 8959 Part V: box 6 above 1.45% of box 5. 230,000 and 210,000 give 3,335 and 3,045, so these two employers withheld 270 and 90.
    ({"line_25c_other_withholding": 360}, [_W2(230000, 3605), _W2(210000, 3135)], {}, set()),
    ({"line_25c_other_withholding": 400}, [_W2(230000, 3605), _W2(210000, 3135)], {}, {WITHHOLDING}),
    ({"line_25c_other_withholding": 360}, [_W2(230000, 3605), _W2(210000, 3045)], {}, {WITHHOLDING}),  # one employer withheld nothing more
    ({"line_25c_other_withholding": 270}, [_W2(230000)], {}, {WITHHOLDING}),  # box 6 was not read: what payroll should do is no proof
    ({"line_25c_other_withholding": 7583.2}, [_W2(230000, 10918.2)], {}, {WITHHOLDING}),  # box 4 copied into box 6
    ({"line_25c_other_withholding": 270}, [_W2(230000, 10918.2)], {}, set()),
    ({"line_25c_other_withholding": 4750}, [_W2(100000, 6200)], {}, {WITHHOLDING}),
    ({"line_25c_other_withholding": 90}, [_W2(110000, 1595), _W2(100000, 1450)], {}, {WITHHOLDING}),
    # A negative amount in line 8 is a loss or an exclusion. The engine works out a business and a rental from their own documents.
    ({"line_8_schedule1_other": -10000}, [], {}, {LOSS}),
    ({"line_8_schedule1_other": 10000}, [], {}, set()),
    ({"line_8_schedule1_other": -9000}, [], {"schedule_1_other_income": {"computed_tax_year": 2025, "remaining_income": 0}}, set()),
    ({"line_8_schedule1_other": 5000}, [], {"schedule_1_other_income": {"computed_tax_year": 2025, "remaining_income": -4000}}, {LOSS}),
    ({"line_8_schedule1_other": 5000}, [], {"schedule_1_government_benefits": {"computed_tax_year": 2025, "other_income": -4000}}, {LOSS}),
    ({"line_8_schedule1_other": 5000, "schedule_e_k1_income": -4000}, [], {}, {LOSS}),
    ({"line_8_schedule1_other": 12000, "schedule_e_k1_income": 12000}, [], {}, set()),
    ({"line_8_schedule1_other": 2000, "schedule_e_k1_income": 12000}, [], {}, {LOSS}),  # 10,000 of loss is netted inside
    ({"line_8_schedule1_other": 3000, "taxable_state_refund": 3000}, [], {}, set()),
    ({"line_8_schedule1_other": 2999, "taxable_state_refund": 3000.4}, [], {}, set()),  # whole dollars
    ({"line_8_schedule1_other": 1000, "taxable_state_refund": 3000}, [], {}, {LOSS}),
    # Line 28 is 15% of the earned income over 2,500: 150 of 3,500 and 1,500 of 12,500.
    ({"line_28_refundable_actc": 150, "line_1z_total_wages": 3500, "schedule_8812_line_18a_earned_income": 3500}, [], {}, set()),
    ({"line_28_refundable_actc": 150, "line_1z_total_wages": 3500, "schedule_8812_line_18a_earned_income": 12500}, [], {}, set()),
    ({"line_28_refundable_actc": 1500, "line_1z_total_wages": 3500, "schedule_8812_line_18a_earned_income": 12500}, [], {}, {EARNED}),
    ({"line_28_refundable_actc": 1500, "line_1z_total_wages": 3500, "schedule_8812_line_18a_earned_income": 12500}, [],
     {"schedule_c": {"line_31_net": 9500}, "schedule_se": {"schedule_1_line_15_deductible_se_tax": 500}}, set()),
    ({"line_28_refundable_actc": 1500, "line_1z_total_wages": 12500, "schedule_8812_line_18a_earned_income": 12500}, [],
     {"schedule_c": {"line_31_net": -9000}}, {EARNED}),
    # Half of the self-employment tax comes off: 12,500 gives 1,500, not 1,575.
    ({"line_28_refundable_actc": 1560, "line_1z_total_wages": 3500, "schedule_8812_line_18a_earned_income": 13000}, [],
     {"schedule_c": {"line_31_net": 9500}, "schedule_se": {"schedule_1_line_15_deductible_se_tax": 500}}, {EARNED}),
    ({"line_28_refundable_actc": 1500, "line_1z_total_wages": 3500, "schedule_8812_line_18a_earned_income": 3000}, [], {}, set()),  # it proves nothing more
    # A W-2G is in the ledger, and its form names the rest.
    ({"line_25c_other_withholding": 800}, [], {"other_forms_withholding": {"computed_tax_year": 2025, "w2g_withholding": 800}}, set()),
    ({"line_25c_other_withholding": 800}, [], {"other_forms_withholding": {"computed_tax_year": None, "w2g_withholding": 800}}, {WITHHOLDING}),
    ({"line_25c_other_withholding": 900}, [], {"other_forms_withholding": {"computed_tax_year": 2025, "w2g_withholding": 800}}, {WITHHOLDING}),
    # Schedule CA: a typed subtraction lowers the state's tax. A typed addition raises it.
    ({}, [], {"california_540": {"schedule_ca_adjustments": {"other_subtractions": 5000}}}, {CA_LESS}),
    ({}, [], {"california_540nr": {"schedule_ca_adjustments": {"other_subtractions": 5000}}}, {CA_LESS}),
    ({}, [], {"california_540": {"schedule_ca_adjustments": {"other_subtractions": 0, "other_additions": 5000}}}, set()),
    ({}, [], {"california_540": {"schedule_ca_adjustments": {"other_subtractions": 0, "taxable_social_security_subtraction": 5000}}}, set()),
    ({}, [], {"california_540": {}}, set())])
def test_an_amount_that_no_document_proves_asks_for_its_worksheet(form, ledger, sections, asked):
    assert _asked(form, ledger, **sections) == asked


def _gift(claimed, year=2026, status="Single", itemizes=False, **section):
    result = {"meta": {"tax_year": year, "filing_status": status}, "form_1040": {"line_13c_charitable_non_itemizer": claimed},
              "schedule_a": {"use_itemized": itemizes}, "charitable_non_itemizer": section}
    law = {"tax_year": year, "federal": {"charitable_non_itemizer": {"amount": 1000, "joint_amount": 2000}}}
    _check_line_13c(result, status, law, year)


def test_the_gift_beside_the_standard_deduction_agrees_with_the_law_and_the_record():
    """IRC 170(p): from 2026, not beside itemized deductions, 1,000 or 2,000 on a joint return."""
    _gift(0, year=2025)
    _gift(400, raw=400)
    _gift(400.4, raw=400)
    _gift(2000, raw=5000, status="MFJ")
    for wrong in (dict(claimed=1000, year=2025, raw=1000), dict(claimed=400, itemizes=True, raw=400), dict(claimed=2000, raw=5000),
                  dict(claimed=400), dict(claimed=400, raw=300), dict(claimed=2000, raw=5000, status="QSS"), dict(claimed=400, raw="400")):
        with pytest.raises(Blocked, match="line_13c"):
            _gift(**wrong)


@pytest.fixture
def workspace(tmp_path):
    release.make_workspace(tmp_path)
    release.compute(tmp_path)
    return tmp_path


def _reasons(workspace):
    return " ".join(receipt.verify(workspace, for_filing=True).reasons)


def _type(workspace, field, amount, answer=None):
    result = release.read_json(workspace / "result.json")
    result["form_1040"][field] = amount
    release.write_json(workspace / "result.json", result)
    profile = release.read_json(workspace / "taxpayer_profile.json")
    profile["flags"]["may_qualify_for_eic"] = answer
    release.write_json(workspace / "taxpayer_profile.json", profile)
    release.run(workspace, "capabilities", "--json")
    release.run(workspace, "return_builder")


def _review(workspace, item, outcome="reviewed", sheets=("reviews/sheet.md", "parse_ledger.json")):
    release.record_deduction(workspace)
    (workspace / "reviews").mkdir(exist_ok=True)
    (workspace / "reviews/sheet.md").write_text("The worked sheet.", encoding="utf-8")
    inputs = ["result.json", "taxpayer_profile.json", release.LAW, *sheets]
    release.run(workspace, "material_evidence", "--id", item, "--label", "Worksheet", "--outcome", outcome,
                *(part for name in inputs for part in ("--input", name)))
    release.validate(workspace)


def test_a_gift_of_2025_stops_the_builder(workspace):
    result = release.read_json(workspace / "result.json")
    result["form_1040"]["line_13c_charitable_non_itemizer"] = 1000
    release.write_json(workspace / "result.json", result)
    release.run(workspace, "return_builder", expected=2)


@pytest.mark.parametrize("field, item, label", [
    ("line_10_adjustments", ADJUSTMENTS, "line 10"), ("line_8_schedule1_other", LOSS, "line 8"), ("line_25c_other_withholding", WITHHOLDING, "line 25c"), ("line_27_eic", EIC, "line 27")])
def test_a_typed_amount_files_only_with_its_worksheet(workspace, field, item, label):
    _type(workspace, field, -1500 if item == LOSS else 1500, answer=True)
    assert label in _reasons(workspace)
    _review(workspace, item, sheets=["parse_ledger.json"])
    assert label in _reasons(workspace), "the return and its ledger are not their own proof"
    if (workspace / "PARSE_LEDGER.json").exists():  # macOS and Windows open the same file by any case
        _review(workspace, item, sheets=["parse_ledger.json", "PARSE_LEDGER.json"])
        assert label in _reasons(workspace)
    _review(workspace, item)
    if item == ADJUSTMENTS:
        assert "schedule_1_support.rows has 0.00" in _reasons(workspace), "the sheet does not say which amount it shows"
        result = release.read_json(workspace / "result.json")
        result["schedule_1_support"] = {"rows": [{"line": "18", "amount": 1500, "source_ref": "reviews/sheet.md"}]}
        release.write_json(workspace / "result.json", result)
        _review(workspace, item)
    assert label not in _reasons(workspace)


def test_a_typed_california_subtraction_files_only_with_its_worksheet(workspace):
    """Two typed answers alone lowered the state's tax."""
    result, profile = (release.read_json(workspace / name) for name in ("result.json", "taxpayer_profile.json"))
    result["california_540"]["schedule_ca_adjustments"].update(other_subtractions=5000, other_adjustments_confirmed=True)
    profile["flags"]["ca_has_other_schedule_ca_adjustments"] = True
    profile["acknowledged_limitations"] = [*profile.get("acknowledged_limitations", []), "ca_other_schedule_ca"]
    release.write_json(workspace / "result.json", result)
    release.write_json(workspace / "taxpayer_profile.json", profile)
    release.run(workspace, "capabilities", "--json")
    release.run(workspace, "return_builder")
    assert "Schedule CA other subtractions" in _reasons(workspace)
    _review(workspace, CA_LESS)
    assert "Schedule CA other subtractions" not in _reasons(workspace)


def test_a_review_of_the_earned_income_holds_only_for_the_ledger_it_read(workspace, monkeypatch):
    monkeypatch.setattr(material_evidence, "_typed_without_a_document", lambda *_: {EARNED})
    _review(workspace, EARNED, sheets=["reviews/sheet.md"])
    assert "parse ledger needs fresh review" in _reasons(workspace)
    _review(workspace, EARNED)
    assert "line 18a" not in _reasons(workspace)


def test_a_review_of_line_25c_holds_only_for_the_ledger_it_read(workspace):
    """Boxes 5 and 6 decide how much of the line an employer withheld, and the return does not repeat them."""
    _type(workspace, "line_25c_other_withholding", 1500)
    _review(workspace, WITHHOLDING, sheets=["reviews/sheet.md"])
    assert "parse ledger needs fresh review" in _reasons(workspace)
    _review(workspace, WITHHOLDING)
    assert "line 25c" not in _reasons(workspace)


def test_a_credit_that_the_profile_rules_out_is_refused(workspace):
    _type(workspace, "line_27_eic", 1500, answer=False)
    _review(workspace, EIC)
    assert "may_qualify_for_eic" in _reasons(workspace)
    _type(workspace, "line_27_eic", 1500, answer=True)
    _review(workspace, EIC, outcome="computed")
    assert "line 27" in _reasons(workspace), "nothing here computes it"


def test_the_last_check_says_that_it_left_a_note(workspace, monkeypatch, capsys):
    """The notes hold amounts, so the finalizer names the command that prints them and not the notes."""
    from agents.lib import finalize
    release.record_deduction(workspace)

    def gate(argv):
        print("NOTE: line 23 holds 1,234.00 more.", file=sys.stderr)
        return check(argv)
    [check] = [entry for entry, _flags in finalize.GATES if entry.__module__.endswith("return_builder")]
    gate.__module__ = check.__module__
    monkeypatch.setattr(finalize.return_builder, "_main", gate)
    monkeypatch.setattr(finalize, "GATES", tuple((gate if entry is check else entry, flags) for entry, flags in finalize.GATES))
    assert finalize._main(["--workspace", str(workspace)]) == 0
    said = capsys.readouterr()
    assert "return_builder --check" in said.out and "1,234" not in said.out + said.err


def test_the_typed_part_of_line_10_is_the_one_without_the_engine():
    """Half of the self-employment tax, and a business's plan and health insurance, have their own workpaper."""
    result = {"form_1040": {"line_10_adjustments": 2706}, **_business(2000)}
    assert material_evidence._typed_adjustments(result) == 2000
    result["schedule_se"] |= {"schedule_1_line_16_retirement": 1000, "schedule_1_line_17_health": 200}
    assert material_evidence._typed_adjustments(result) == 800
    assert material_evidence._typed_adjustments({"form_1040": {"line_10_adjustments": 2500}, "schedule_se": {"inputs": None}}) == 2500

    def problem(*rows):
        return material_evidence._typed_part_problem(ADJUSTMENTS, {**result, "schedule_1_support": {"rows": list(rows)}}, {"reviews/ira.md"})
    ira = {"line": "18", "amount": 800, "source_ref": "reviews/ira.md"}
    assert problem(ira) == ""
    assert "is 800.00, and schedule_1_support.rows has 1,506.00" in problem(ira, {**ira, "line": "13", "amount": 706})
    # The workpaper deducts line 15 for each owner, so a second one would pass with the right sum.
    for line in ("15", "15a"):
        assert "Record all self-employment earnings of each spouse" in problem({**ira, "line": line})
    assert problem(ira, {**ira, "line": "15", "amount": 0}) == ""
    assert problem({**ira, "line": "16"}) == "", "the plan of a partnership"
    result["schedule_se"]["inputs"]["remaining_adjustments"] = 2200
    assert problem({**ira, "line": "16", "amount": 1000}) == "", "a second plan of the same size"
    del result["schedule_se"]
    result["form_1040"]["line_10_adjustments"] = 1506
    assert problem(ira, {**ira, "line": "15", "amount": 706}) == "", "a partner without a Schedule C"
