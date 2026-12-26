"""Four typed lines raise a refund and no document proves them: 10, 13c, 25c and 27. An outside review filed all four with no support."""
import pytest

from agents.lib import material_evidence, receipt
from agents.lib.return_builder import Blocked, _check_line_13c
from evals import ca_filing_2025 as release

EIC, ADJUSTMENTS, WITHHOLDING = "input.earned_income_credit", "input.adjustments", "input.other_withholding"
ITEMS = {EIC, ADJUSTMENTS, WITHHOLDING}


class _W2:
    skipped, form_type = None, "W-2"

    def __init__(self, box_5):
        self.key_boxes = (("medicare_wages", box_5),)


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
    # An employer withholds 0.9% above 200,000 (IRC 3102(f)(1)): 270 of 230,000 and 90 of 210,000.
    ({"line_25c_other_withholding": 360}, [_W2(230000), _W2(210000)], {}, set()),
    ({"line_25c_other_withholding": 400}, [_W2(230000), _W2(210000)], {}, {WITHHOLDING}),
    ({"line_25c_other_withholding": 90}, [_W2(110000), _W2(100000)], {}, {WITHHOLDING}),
    # A W-2G is in the ledger, and its form names the rest.
    ({"line_25c_other_withholding": 800}, [], {"other_forms_withholding": {"computed_tax_year": 2025, "w2g_withholding": 800}}, set()),
    ({"line_25c_other_withholding": 800}, [], {"other_forms_withholding": {"computed_tax_year": None, "w2g_withholding": 800}}, {WITHHOLDING}),
    ({"line_25c_other_withholding": 900}, [], {"other_forms_withholding": {"computed_tax_year": 2025, "w2g_withholding": 800}}, {WITHHOLDING})])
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
    ("line_10_adjustments", ADJUSTMENTS, "line 10"), ("line_25c_other_withholding", WITHHOLDING, "line 25c"), ("line_27_eic", EIC, "line 27")])
def test_a_typed_amount_files_only_with_its_worksheet(workspace, field, item, label):
    _type(workspace, field, 1500, answer=True)
    assert label in _reasons(workspace)
    _review(workspace, item, sheets=["parse_ledger.json"])
    assert label in _reasons(workspace), "the return and its ledger are not their own proof"
    if (workspace / "PARSE_LEDGER.json").exists():  # macOS and Windows open the same file by any case
        _review(workspace, item, sheets=["parse_ledger.json", "PARSE_LEDGER.json"])
        assert label in _reasons(workspace)
    _review(workspace, item)
    assert label not in _reasons(workspace)


def test_a_review_of_line_25c_holds_only_for_the_ledger_it_read(workspace):
    """Box 5 decides how much of the line an employer withheld, and the return does not repeat box 5."""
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
