"""Lines 19, 23 and 28 of Form 1040 are typed by hand. The last check works out what the documents say they must hold."""
import json
from pathlib import Path

import pytest

from agents.lib import return_builder
from agents.lib.tax_computations import compare_typed_lines
from tests.test_ca_540_builder import workspace

REPO = Path(__file__).resolve().parents[1]
# The figures of 2025: Rev. Proc. 2024-40 section 2.05 as raised by P.L. 119-21 (2,200 a child, 1,700 refundable), IRC 24(b), 1411(b), 3101(b)(2).
LAW = {"federal": {
    "child_tax_credit": {"amount_per_child": 2200, "phase_out_start": {"single": 200000, "mfj": 400000}, "refundable_limit": 1700},
    "additional_medicare_tax": {"rate": .009, "threshold": {"single": 200000, "mfj": 250000, "mfs": 125000}},
    "niit": {"rate": .038, "threshold": {"single": 200000, "mfj": 250000, "mfs": 125000}}}}
CHILD, TEEN, UNSURE = {"ctc_eligible": True}, {"ctc_eligible": False}, {"first_name": "Casey"}


def _found(lines, dependents=(), wages=0, status="MFJ", year=2025, flags=None, **taxes):
    form = {"line_1z_total_wages": 150000, "line_11_agi": 150000, "line_18_tax_plus_schedule2": 20000} | lines
    profile = {"dependents": list(dependents), "flags": flags or {}}
    return compare_typed_lines(form, profile, LAW, status, year, medicare_wages=wages, **taxes)


@pytest.mark.parametrize("lines, dependents, word", [
    ({"line_19_ctc": 4400}, [CHILD, CHILD], ""),
    ({"line_19_ctc": 4399.6}, [CHILD, CHILD], ""),
    ({"line_19_ctc": 0}, [CHILD, CHILD], "4,400"),
    ({"line_19_ctc": 2200}, [CHILD, CHILD], "4,400"),
    ({"line_19_ctc": 6600}, [CHILD, CHILD], "4,400"),
    ({"line_19_ctc": 2700}, [CHILD, TEEN], ""),
    ({"line_19_ctc": 2200}, [CHILD, TEEN], ""),  # the 500 also needs a citizen or resident, which the profile does not say
    ({"line_19_ctc": 2800}, [CHILD, TEEN], "2,700"),
    ({"line_19_ctc": 2200}, [TEEN], "ctc_eligible"),
    ({"line_19_ctc": 2200}, [], "ctc_eligible"),
    ({"line_19_ctc": 2200}, [UNSURE], ""), ({"line_19_ctc": 0}, [UNSURE], ""),
    ({"line_19_ctc": 0}, [{"ctc_eligible": True, "_template_placeholder": True}], ""),
    # 410,400 is 10,400 over the limit: 11 steps of 50.
    ({"line_19_ctc": 3850, "line_11_agi": 410400}, [CHILD, CHILD], ""),
    ({"line_19_ctc": 4400, "line_11_agi": 410400}, [CHILD, CHILD], "3,850"),
    # The tax is smaller than the credit, and other credits can come first.
    ({"line_19_ctc": 1500, "line_18_tax_plus_schedule2": 1500, "line_28_refundable_actc": 2900}, [CHILD, CHILD], ""),
    ({"line_19_ctc": 1000, "line_18_tax_plus_schedule2": 1500, "line_20_schedule3_line8": 500, "line_28_refundable_actc": 3400}, [CHILD, CHILD], ""),
    ({"line_19_ctc": 900, "line_18_tax_plus_schedule2": 1500, "line_20_schedule3_line8": 500, "line_28_refundable_actc": 3400}, [CHILD, CHILD], "Line 19"),
    ({"line_19_ctc": 1500, "line_18_tax_plus_schedule2": 1500}, [CHILD, CHILD], "line 28"),
    ({"line_19_ctc": 0, "line_18_tax_plus_schedule2": 0, "line_28_refundable_actc": 3400}, [CHILD, CHILD], ""),
    ({"line_19_ctc": 0, "line_18_tax_plus_schedule2": 0, "line_28_refundable_actc": 4400}, [CHILD, CHILD], "3,400"),
    ({"line_19_ctc": 4400, "line_28_refundable_actc": 1700}, [CHILD, CHILD], "4,400"),
    # 15% of the earned income over 2,500.
    ({"line_19_ctc": 0, "line_18_tax_plus_schedule2": 0, "line_1z_total_wages": 12500, "line_28_refundable_actc": 1500}, [CHILD, CHILD], ""),
])
def test_the_credit_for_children_agrees_with_the_profile(lines, dependents, word):
    stops, _ = _found(lines, dependents)
    assert bool(stops) is bool(word), stops
    assert word in " ".join(stops)


def test_the_credit_that_the_toolkit_cannot_be_sure_of_does_not_stop():
    abroad = _found({"line_19_ctc": 2200, "line_11_agi": 350000}, [CHILD, CHILD], flags={"lives_abroad": True})
    assert abroad == ([], []), "income left out of the return lowers the credit"
    refund = {"line_19_ctc": 0, "line_18_tax_plus_schedule2": 0}
    assert _found(refund, [CHILD], year=2025)[0] and not _found(refund, [CHILD], year=2026)[0], "Schedule 3-A of 2026 can lower the refund"


@pytest.mark.parametrize("status, wages, agi, line_23, due", [
    ("Single", 230000, 230000, 270, 0), ("Single", 230000, 230000, 0, 270), ("Single", 200000, 200000, 0, 0),
    ("MFJ", 280000, 280000, 0, 270), ("MFS", 135000, 135000, 0, 90), ("QSS", 230000, 230000, 0, 270), ("HoH", 230000, 230000, 0, 270)])
def test_additional_medicare_tax_of_the_w2s_is_in_line_23(status, wages, agi, line_23, due):
    stops, _ = _found({"line_11_agi": agi, "line_23_other_taxes": line_23}, wages=wages, status=status)
    assert bool(stops) is bool(due), stops
    assert not due or f"{due:,.2f}" in stops[0] and "Form 8959" in stops[0]


INVESTOR = {"line_11_agi": 226200, "line_2b_taxable_interest": 1200, "line_3b_ordinary_dividends": 5000, "line_7_capital_gain": 10000}


@pytest.mark.parametrize("change, line_23, stops", [
    ({}, 615.60, False), ({}, 0, True), ({}, 600, True),
    ({"line_11_agi": 203000}, 114, False), ({"line_11_agi": 203000}, 100, True), ({"line_11_agi": 200000}, 0, False),
    ({"line_7_capital_gain": -3000}, 121.60, False), ({"line_7_capital_gain": -3000}, 100, True),
    ({"form_8960_line_12_net_investment_income": 15000}, 570, False), ({"form_8960_line_12_net_investment_income": 15000}, 500, True),
    ({"form_8960_line_12_net_investment_income": 0}, 0, False)])
def test_the_tax_on_investment_income_is_in_line_23(change, line_23, stops):
    found, _ = _found(INVESTOR | {"line_23_other_taxes": line_23} | change, status="Single")
    assert bool(found) is stops, found
    assert not stops or ("form_8960_line_12_net_investment_income" in found[0]) is ("form_8960_line_12_net_investment_income" not in change)


def test_a_surviving_spouse_has_the_joint_limit_of_form_8960_only():
    """IRC 1411(b) names a surviving spouse with a joint return. Form 8959 does not."""
    assert _found({"line_11_agi": 240000, "line_2b_taxable_interest": 5000}, status="QSS") == ([], [])


def test_a_separate_return_has_the_lower_limit_of_form_8960():
    lines = {"line_11_agi": 130000, "line_2b_taxable_interest": 10000}
    assert "190.00" in _found(lines, status="MFS")[0][0], "3.8% of the 5,000 over 125,000"
    assert _found(lines | {"line_23_other_taxes": 190}, status="MFS") == ([], [])


def test_every_known_tax_counts_once():
    lines = INVESTOR | {"line_23_other_taxes": 1000 + 270 + 615.60}
    known = {"se_tax": 1000, "computed_medicare_tax": 270}
    assert _found(lines, wages=225000, status="Single", **known) == ([], [])
    assert _found(lines | {"line_23_other_taxes": 1800}, wages=225000, status="Single", **known)[0]


def test_more_than_the_known_taxes_is_only_a_note():
    stops, notes = _found({"line_23_other_taxes": 450}, status="Single")
    assert not stops and "450.00" in notes[0] and "Form 5329" in notes[0]


def test_the_tax_withheld_on_high_pay_is_not_forgotten():
    """The employer withholds 0.9% of one person's pay over 200,000. Form 8959 puts it on line 25c."""
    high = {"line_11_agi": 230000, "line_23_other_taxes": 270}
    assert "line 25c" in _found(high, wages=230000, status="Single", highest_medicare_wages=230000)[1][0]
    assert _found(high | {"line_25c_other_withholding": 270}, wages=230000, status="Single", highest_medicare_wages=230000) == ([], [])


@pytest.mark.parametrize("path", ["child_tax_credit", "additional_medicare_tax", "niit"])
def test_a_missing_figure_is_named(path):
    law = {"federal": {key: block for key, block in LAW["federal"].items() if key != path}}
    with pytest.raises(ValueError, match=path):
        compare_typed_lines({"line_11_agi": 300000, "line_2b_taxable_interest": 1}, {"dependents": [CHILD]}, law, "Single", 2025, medicare_wages=300000)


def test_a_return_with_none_of_them_needs_no_figures():
    assert compare_typed_lines({"line_11_agi": 90000}, {}, {}, "Single", 2025, medicare_wages=0) == ([], [])


@pytest.mark.parametrize("box_5, dependents, line, amount, word", [
    (100000, [CHILD], "line_19_ctc", 2200, "child"), (230000, [], "line_23_other_taxes", 270, "Form 8959")])
def test_the_last_check_stops_and_the_right_figure_clears_it(tmp_path, capsys, box_5, dependents, line, amount, word):
    folder = workspace(tmp_path)

    def change(name, edit):
        data = json.loads((folder / name).read_text())
        edit(data)
        (folder / name).write_text(json.dumps(data))
    change("tax_law_2025.json", lambda law: law["federal"].update(LAW["federal"]))
    change("taxpayer_profile.json", lambda profile: profile.update(dependents=dependents))
    change("parse_ledger.json", lambda ledger: ledger["records"][0]["key_boxes"].update(medicare_wages=box_5))
    assert return_builder._main(["--workspace", str(folder)]) == 0, "the credit and the taxes come after the first build"
    capsys.readouterr()
    assert return_builder._main(["--workspace", str(folder), "--check"]) == 2
    assert word in capsys.readouterr().err
    change("result.json", lambda result: result["form_1040"].update({line: amount}))
    assert return_builder._main(["--workspace", str(folder)]) == 0
    assert return_builder._main(["--workspace", str(folder), "--check"]) == 0, capsys.readouterr().err


def test_the_template_and_the_guide_name_the_reviewed_amount():
    field = "form_8960_line_12_net_investment_income"
    form = json.loads((REPO / "agents/templates/result_template.json").read_text(encoding="utf-8"))["form_1040"]
    assert form[field] is None
    guide = (REPO / ".agents/skills/tax-compute/references/tax-and-credits.md").read_text(encoding="utf-8")
    assert field in guide
