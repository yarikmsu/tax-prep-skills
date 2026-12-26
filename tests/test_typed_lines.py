"""Lines 19, 23 and 28 of Form 1040 are typed by hand. The last check works out what the documents say they must hold."""
import json
from pathlib import Path

import pytest

from agents.lib import return_builder
from agents.lib.tax_computations import compare_typed_lines
from agents.lib.tie_out import load_ledger
from tests.test_ca_540_builder import workspace

REPO = Path(__file__).resolve().parents[1]
# The figures of 2025: Rev. Proc. 2024-40 section 2.05 as raised by P.L. 119-21 (2,200 a child, 1,700 refundable), IRC 24(b), 1411(b), 3101(b)(2).
LAW = {"federal": {
    "child_tax_credit": {"amount_per_child": 2200, "phase_out_start": {"single": 200000, "mfj": 400000}, "refundable_limit": 1700},
    "additional_medicare_tax": {"rate": .009, "threshold": {"single": 200000, "mfj": 250000, "mfs": 125000}},
    "niit": {"rate": .038, "threshold": {"single": 200000, "mfj": 250000, "mfs": 125000}}}}
CHILD, TEEN, UNSURE = {"ctc_eligible": True}, {"ctc_eligible": False}, {"first_name": "Casey"}


NO_TAX = {"line_19_ctc": 0, "line_18_tax_plus_schedule2": 0}


def _found(lines, dependents=(), wages=0, status="MFJ", year=2025, flags=None, home=None, **taxes):
    form = {"line_1z_total_wages": 150000, "line_11_agi": 150000, "line_18_tax_plus_schedule2": 20000} | lines
    profile = {"dependents": list(dependents), "flags": flags or {}, **(home or {})}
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
    ({"line_19_ctc": 4400, "line_18_tax_plus_schedule2": 1500}, [CHILD, CHILD], "1,500"),  # the whole credit, and its refund is lost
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
    assert _found(NO_TAX, [CHILD], year=2025)[0] and not _found(NO_TAX, [CHILD], year=2026)[0], "Schedule 3-A of 2026 can lower the refund"


@pytest.mark.parametrize("status, right", [("MFJ", 2200), ("QSS", 0), ("Single", 0), ("HoH", 0), ("MFS", 0)])
def test_only_a_joint_return_has_the_higher_income_limit(status, right):
    """Schedule 8812 line 9: 400,000 for a joint return and 200,000 for all others. 45 steps of 50 take the whole 2,200."""
    lines = {"line_11_agi": 245000, "line_1z_total_wages": 245000}
    assert _found(lines | {"line_19_ctc": right}, [CHILD], status=status)[0] == []
    assert _found(lines | {"line_19_ctc": 2200 - right}, [CHILD], status=status)[0]


def test_the_refund_is_not_above_15_percent_of_the_earned_income():
    """Schedule 8812 lines 19, 20 and 27: 15% of 3,500 less 2,500 is 150."""
    lines = NO_TAX | {"line_1z_total_wages": 3500, "line_11_agi": 3500}
    assert _found(lines | {"line_28_refundable_actc": 150}, [CHILD])[0] == []
    [stop] = _found(lines | {"line_28_refundable_actc": 1500}, [CHILD])[0]
    assert "150.00" in stop and "schedule_8812_line_18a_earned_income" in stop
    assert _found(lines | {"line_28_refundable_actc": 1500, "schedule_8812_line_18a_earned_income": 12500}, [CHILD])[0] == [], "combat pay"
    assert _found(lines | {"line_28_refundable_actc": 1500}, [CHILD], business_income=9000)[0] == []
    known = {"schedule_8812_line_18a_earned_income": 12500}
    assert "1,500.00" in _found(lines | known, [CHILD], business_income=-9000)[0][0], "the recorded amount answers for the business too"
    for home, stopped in (({"residency": {"domicile_state": "PR"}}, False), ({"address": {"state": "PR"}}, False), ({"address": {"state": "GU"}}, True), ({}, True)):
        stops, notes = _found(lines | {"line_28_refundable_actc": 1500}, [CHILD], flags={"bona_fide_territory_resident": True}, home=home)
        assert bool(stops) is stopped and (stopped or "Puerto Rico" in notes[0]), "Part II-B is for Puerto Rico, not for the other territories"
    for wrong in (float("nan"), float("inf"), True, "3500", -1):
        with pytest.raises(ValueError, match="schedule_8812_line_18a"):
            _found(lines | {"schedule_8812_line_18a_earned_income": wrong}, [CHILD])
    stops, notes = _found(lines | {"line_28_refundable_actc": 1500}, [CHILD] * 3)
    assert not stops and "earned income" in notes[0]


def test_a_business_moves_the_earned_income():
    """Wages of 20,000 and a loss of 15,000 leave 5,000 of earned income: 375, not 1,700."""
    lines = NO_TAX | {"line_1z_total_wages": 20000, "line_28_refundable_actc": 375}
    assert _found(lines, [CHILD])[0]
    assert _found(lines, [CHILD], business_income=-15000) == ([], [])
    assert _found(lines, [CHILD], business_income=200)[0]
    assert "1,125.00" in _found(NO_TAX | {"line_1z_total_wages": 0}, [CHILD], business_income=10000)[0][0]


@pytest.mark.parametrize("wages, refund, ok", [(40000, 0, False), (40000, 1700, True), (3500, 1700, False), (3500, 150, True)])
def test_a_result_that_no_line_names_asks_for_the_earned_income(wages, refund, ok):
    """A K-1 of an S corporation has no earned income, and one of a partnership can. Only a refund that the wages do not give asks for line 18a."""
    lines = NO_TAX | {"line_1z_total_wages": wages, "line_11_agi": wages, "line_28_refundable_actc": refund}
    stops, _ = _found(lines, [CHILD])
    assert bool(stops) is not ok and (ok or "schedule_8812_line_18a_earned_income" in stops[0])
    right = {"schedule_8812_line_18a_earned_income": 2500 + refund / .15}
    assert _found(lines | right, [CHILD])[0] == []


def test_other_credits_beside_the_child_credit_are_a_note():
    """An education credit of 500 comes first, so 1,000 is on line 19 and 3,400 on line 28. Some other credits come after."""
    lines = {"line_19_ctc": 1500, "line_18_tax_plus_schedule2": 1500, "line_20_schedule3_line8": 500, "line_28_refundable_actc": 2900}
    stops, notes = _found(lines, [CHILD, CHILD])
    assert not stops and "Credit Limit Worksheet" in notes[0]


def test_an_open_answer_about_a_child_is_a_note():
    assert "ctc_eligible" in _found({"line_19_ctc": 0}, [UNSURE])[1][0] and "ctc_eligible" in _found({"line_19_ctc": 2200}, [CHILD, UNSURE])[1][0]
    assert _found({"line_19_ctc": 0}, [TEEN]) == ([], [])


def test_the_foreign_income_exclusion_ends_the_refund():
    """IRC 24(d)(3). A person who came back this year has `lives_abroad` false."""
    flags = {"claims_foreign_earned_income_exclusion": True}
    assert _found(NO_TAX, [CHILD], flags=flags) == ([], [])
    assert "Form 2555" in _found(NO_TAX | {"line_28_refundable_actc": 1700}, [CHILD], flags=flags)[0][0]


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


def test_rent_and_other_income_need_the_reviewed_line():
    """A person with 50,000 of rent owes the tax on it, and the sum of the three lines does not hold it."""
    lines = {"line_11_agi": 300000, "line_2b_taxable_interest": 1000, "line_23_other_taxes": 38}
    assert _found(lines, status="Single") == ([], [])
    for less in ({}, {"line_2b_taxable_interest": 0, "line_23_other_taxes": 0}):
        [stop] = _found(lines | less, status="Single", more_investment_income=True)[0]
        assert "form_8960_line_12_net_investment_income" in stop
    reviewed = lines | {"form_8960_line_12_net_investment_income": 51000}
    assert "1,938.00" in _found(reviewed, status="Single", more_investment_income=True)[0][0]
    assert _found(reviewed | {"line_23_other_taxes": 1938}, status="Single", more_investment_income=True) == ([], [])
    assert _found(lines | {"line_11_agi": 190000, "line_23_other_taxes": 0}, status="Single", more_investment_income=True) == ([], [])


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
    def found(line_25c, proved, highest=230000):
        return _found(high | {"line_25c_other_withholding": line_25c}, wages=230000, status="Single", highest_medicare_wages=highest, proved_withholding=proved)
    assert "270.00" in found(0, 270)[0][0] and "line 25c" in found(0, 270)[0][0]
    assert found(270, 270) == found(500, 270) == found(269, 270) == ([], []), "more than box 6 shows asks for its own proof elsewhere"
    assert found(0, 0) == ([], []), "box 6 was read, and the employer withheld nothing more"
    assert "box 6" in found(0, None)[0][0] and found(270, None) == ([], [])
    assert found(0, 270, highest=190000) == ([], []), "below 200,000 the employer gives a mistake back"


@pytest.mark.parametrize("boxes, w2g, proved", [
    ([{"medicare_wages": 245000, "medicare_tax_withheld": 3957.5}], None, 405), ([{"medicare_wages": 245000, "medicare_tax_withheld": 3552.5}], None, 0),
    ([{"medicare_wages": 245000}], None, None), ([{"medicare_wages": 245000, "medicare_tax_withheld": 3957.5}, {"medicare_wages": 50000}], None, 405),
    ([{"medicare_wages": 245000, "medicare_tax_withheld": 3957.5}, {"medicare_wages": 50000, "medicare_tax_withheld": 700}], None, 380),  # one sum for both
    ([{"medicare_tax_withheld": 700}], None, 0),  # without box 5 nothing says how much of it is regular
    ([{"medicare_wages": 245000, "medicare_tax_withheld": 3957.5}], 800, 1205), ([], 800, 800)])
def test_box_6_is_the_proof_of_the_tax_withheld(boxes, w2g, proved):
    """Form 8959 Part V: all of box 6 less 1.45% of all of box 5. A W-2G is proved by its own document."""
    records = [type("Row", (), {"skipped": None, "key_boxes": tuple(row.items())}) for row in boxes]
    result = {"other_forms_withholding": {"computed_tax_year": 2025, "w2g_withholding": w2g}} if w2g else {}
    assert return_builder._proved_withholding(result, records) == proved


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
    change("parse_ledger.json", lambda ledger: ledger["records"][0]["key_boxes"].update(
        medicare_wages=box_5, medicare_tax_withheld=round(box_5 * .0145, 2)))
    assert return_builder._main(["--workspace", str(folder)]) == 0, "the credit and the taxes come after the first build"
    capsys.readouterr()
    assert return_builder._main(["--workspace", str(folder), "--check"]) == 2
    assert word in capsys.readouterr().err
    change("result.json", lambda result: result["form_1040"].update({line: amount}))
    assert return_builder._main(["--workspace", str(folder)]) == 0
    assert return_builder._main(["--workspace", str(folder), "--check"]) == 0, capsys.readouterr().err


def test_the_last_check_finds_the_payment_in_box_6(tmp_path, capsys):
    """230,000 x 1.45% is 3,335, so 3,605 holds 270 more. The tax on line 23 is right, and its payment is missing."""
    folder = workspace(tmp_path)
    for name, edit in (("tax_law_2025.json", lambda law: law["federal"].update(LAW["federal"])),
                       ("parse_ledger.json", lambda ledger: ledger["records"][0]["key_boxes"].update(medicare_wages=230000, medicare_tax_withheld=3605)),
                       ("result.json", lambda result: result["form_1040"].update(line_23_other_taxes=270))):
        data = json.loads((folder / name).read_text())
        edit(data)
        (folder / name).write_text(json.dumps(data))
    assert return_builder._main(["--workspace", str(folder)]) == 0
    capsys.readouterr()
    assert return_builder._main(["--workspace", str(folder), "--check"]) == 2
    assert "line 25c holds 0.00" in capsys.readouterr().err


@pytest.mark.parametrize("boxes, line_4, stops, note", [
    ({"wages": 300000}, None, False, "box 5"), ({"wages": 300000}, 100000, False, "box 5"), ({"wages": 300000}, 300000, True, ""),
    ({"wages": 90000}, None, False, ""), ({"ss_wages": 130000, "ss_tips": 80000}, None, True, ""), ({"medicare_wages": 300000}, None, True, "")])
def test_pay_without_a_box_5_is_not_taken_as_nothing(tmp_path, capsys, boxes, line_4, stops, note):
    folder = workspace(tmp_path)
    ledger = json.loads((folder / "parse_ledger.json").read_text())
    ledger["records"][0]["key_boxes"] = {"wages": 100000, "state_withholding_ca": 5000} | boxes
    result = json.loads((folder / "result.json").read_text())
    if line_4:
        result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": line_4}
    pay, highest, unread = return_builder._medicare_pay(result, load_ledger(ledger))
    lines = {"line_11_agi": 190000}
    found, notes = compare_typed_lines(lines, {}, LAW, "Single", 2025, medicare_wages=pay, highest_medicare_wages=highest, unread_medicare_wages=unread)
    assert bool(found) is stops, found
    assert any("no box 5" in text for text in notes) is bool(note), notes


@pytest.mark.parametrize("section", [{"schedule_e_rentals": {"computed_tax_year": 2025}}, {"schedule_1_other_income": {"miscellaneous_other_income": 5}},
                                     {"form_1040": {"schedule_e_k1_income": 5}}])
def test_the_builder_finds_the_other_investment_income(section):
    assert return_builder._more_investment_income(section, {})
    template = json.loads((REPO / "agents/templates/result_template.json").read_text(encoding="utf-8"))
    assert not return_builder._more_investment_income(template, {"flags": {"has_k1_income": False}})
    assert return_builder._more_investment_income(template, {"flags": {"has_k1_income": True}}), "its rent and royalties have no field"


@pytest.mark.parametrize("section, computed, income", [
    ({}, None, 0), ({"schedule_c": {"line_31_net": -15000}}, None, -15000), ({"schedule_c": {"activities": [{}]}}, None, 0),
    ({}, {"schedule_1_line_3_business_income": 10000, "schedule_1_line_15_deductible_se_tax": 706.5, "inputs": {"by_owner": {}}}, 9293.5)])
def test_the_builder_finds_the_earned_income_of_a_business(section, computed, income):
    template = json.loads((REPO / "agents/templates/result_template.json").read_text(encoding="utf-8"))
    assert return_builder._business_earned_income(template | section, computed) == income


@pytest.mark.parametrize("line_4, message", [("300000", "line 4"), (True, "line 4"), (50000, "line 4")])
def test_a_line_4_that_cannot_be_right_stops_with_a_reason(tmp_path, capsys, line_4, message):
    folder = workspace(tmp_path)
    law = json.loads((folder / "tax_law_2025.json").read_text())
    law["federal"].update(LAW["federal"])
    (folder / "tax_law_2025.json").write_text(json.dumps(law))
    ledger = json.loads((folder / "parse_ledger.json").read_text())
    ledger["records"][0]["key_boxes"]["medicare_wages"] = 100000
    (folder / "parse_ledger.json").write_text(json.dumps(ledger))
    assert return_builder._main(["--workspace", str(folder)]) == 0
    result = json.loads((folder / "result.json").read_text())
    result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": line_4}
    (folder / "result.json").write_text(json.dumps(result))
    capsys.readouterr()
    assert return_builder._main(["--workspace", str(folder), "--check"]) == 2
    assert message in capsys.readouterr().err


def test_the_template_and_the_guide_name_the_reviewed_amount():
    field = "form_8960_line_12_net_investment_income"
    form = json.loads((REPO / "agents/templates/result_template.json").read_text(encoding="utf-8"))["form_1040"]
    assert form[field] is None
    guide = (REPO / ".agents/skills/tax-compute/references/tax-and-credits.md").read_text(encoding="utf-8")
    assert field in guide
