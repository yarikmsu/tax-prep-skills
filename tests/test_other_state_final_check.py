"""New York with the City, North Carolina, Washington and Florida at the last check of a return.

The good returns are made by the engine's own functions from the published 2025 figures in the fixtures. Each bad one changes one thing.
"""
import copy

import pytest

from agents.lib import return_builder as RB
from agents.lib.tax_computations import (
    compute_city_and_yonkers_total,
    compute_nc_d400,
    compute_ny_agi,
    compute_ny_settlement,
    compute_ny_state_tax_total,
    compute_ny_tax,
    compute_nyc_resident_tax,
)
from agents.lib.tax_law_fetcher import create_state_template
from tests import test_ny_it203 as part_year
from tests import test_wa_state as wa
from tests.ny_fixtures import _NY_2025_TAX_TABLE, ny_it203_cache
from tests.test_final_checks import make, published
from tests.test_nc_pipeline import _inputs
from tests.test_nc_pipeline import cfg as nc_law

AGI = 110000  # the interest of `make`
CITY = {"nyc_resident": True, "nyc_resident_full_year": True, "nyc_resident_spouses": 2}


def ny_law():
    law = ny_it203_cache()
    city = copy.deepcopy(_NY_2025_TAX_TABLE) | {"table_bases": []}
    city["row_segments"][:2] = [{"over": 0, "not_over": 18, "row_width": 18}, {"over": 18, "not_over": 25, "row_width": 7}]
    law["nyc_tax"] |= {"tax_table": city, "household_credit": copy.deepcopy(law["credits"]["household"])}
    return law


def new_york(agi=AGI, *, city=False, paid=0):
    """Form IT-201 of a joint couple with the standard deduction, put together as Step 10 says."""
    law = ny_law()
    income = compute_ny_agi(agi, filing_status="mfj", limits=law["subtractions"])
    deduction = law["standard_deduction"]["mfj"]
    taxable = max(0.0, income["nyagi"] - deduction)
    tax = compute_ny_tax(taxable, income["nyagi"], "mfj", law["brackets"], law["bracket_schedule_by_status"], law["tax_table_benefit_recapture"], law["tax_table"])
    state = compute_ny_state_tax_total(tax["tax"], 0, 0, 0, 0)
    own = compute_nyc_resident_tax(taxable, "mfj", law["nyc_tax"]["brackets"], law["bracket_schedule_by_status"], law["nyc_tax"]["tax_table"]) if city else None
    local = compute_city_and_yonkers_total(nyc_resident_tax=own["tax"] if own else None, nyc_resident=city, yonkers_resident=False, yonkers_nonresident_earnings=False)
    total = state["line_46_total_state_tax"] + local["line_58_total_city_and_yonkers"]
    end = compute_ny_settlement(total, state_withholding=paid)
    block = {"nyc_taxable_income": taxable, "charitable_gifts_trust_addback": 0, "line_47a_nyc_resident_tax": own["tax"], "line_47a_nyc_resident_tax_method": own["method"],
             **{name: local[name] for name in ("line_49_after_household_credit", "line_52_city_tax_before_credits", "line_54_after_city_credits", "line_54e_total_mctmt")}} if own else {}
    lines = {name: income["lines"][name] for name in income["lines"]}
    return {"ny_filing_status": "mfj", "line_19_federal_agi": agi, "additions": {name: lines[name] for name in lines if 20 <= int(name.split("_")[1]) <= 24},
            "subtractions": {name: lines[name] for name in lines if 25 <= int(name.split("_")[1]) <= 32}, "line_33_nyagi": income["nyagi"], "line_34_deduction": deduction,
            "deduction_regime": "standard", "line_36_dependent_exemptions": 0, "line_37_taxable_income": taxable, "line_38_taxable_income": taxable,
            "line_39_ny_tax": tax["tax"], "line_46_total_state_tax": state["line_46_total_state_tax"], "nyc": block,
            "line_58_total_city_and_yonkers": local["line_58_total_city_and_yonkers"], "line_59_sales_or_use_tax": 0, "line_60_total_taxes": total,
            "refundable_credits_and_payments": {"line_72_state_withholding": paid}, "line_76_total_payments": end["total_payments"], **{name: end["lines"][name] for name in (
                "line_77_overpaid", "line_78_refund", "line_79_applied_forward", "line_80_amount_owed", "line_81_estimated_tax_penalty", "line_82_other_penalties")}}


def carolina(agi=AGI):
    return compute_nc_d400(2025, "MFJ", agi, nc_law(), **(_inputs() | {"withholding": 0}))


SECTIONS = {"NY": "new_york_it201", "NC": "north_carolina_d400", "WA": "washington_ltcg_excise"}
LAWS = {"NY": ny_law, "NC": nc_law, "WA": wa.config, "FL": lambda: create_state_template("FL", 2025)}


def check(state, section=None, *, agi=AGI, gain=0, carried=0, flags=None, law=None, year=2025, profile=None, status="MFJ"):
    result = {"meta": {"tax_year": year, "filing_status": status}, "form_1040": {"line_11_agi": agi},
              "schedule_d": {"part_ii_long_term": {"line_14_prior_year_carryover": carried, "line_15_net_long_term": gain}}}
    if section is not None:
        result[SECTIONS[state]] = section
    RB.check_other_state(result, {"tax_year": year, "filing_status": status, "address": {"state": state}, "flags": flags or {}, **(profile or {})},
                         {"tax_year": year, "state": law or LAWS[state]()})


@pytest.mark.parametrize("state, section, flags", [
    ("NY", new_york(), {}), ("NY", new_york(city=True), CITY), ("NC", carolina(), {}), ("WA", None, {}), ("FL", None, {})],
    ids=["NY", "NYC", "NC", "WA without gains", "FL"])
def test_a_current_state_return_goes_into_the_package(tmp_path, state, section, flags):
    workspace = make(tmp_path, state=state, state_law=LAWS[state](), flags=flags, section={SECTIONS[state]: section} if section else None)
    done, said = published(workspace)
    assert done, said


@pytest.mark.parametrize("state, section, flags, why", [
    ("NY", None, {}, "Form IT-201 of this household is not computed"), ("NC", None, {}, "Form D-400 of this household is not computed"),
    ("NY", new_york(50000, city=True), CITY, "line_19_federal_agi holds 50,000.00"), ("NC", carolina(50000), {}, "line_6_federal_agi holds 50,000.00"),
], ids=["NY missing", "NC missing", "NYC stale", "NC stale"])
def test_a_missing_or_old_state_return_stops_the_package(tmp_path, state, section, flags, why):
    workspace = make(tmp_path, state=state, state_law=LAWS[state](), flags=flags, section={SECTIONS[state]: section} if section else None)
    done, said = published(workspace)
    assert not done and why in said, said


@pytest.mark.parametrize("line, amount, why", [
    ("additions.line_24_total_additions", 50000, "line_24_total_additions holds"), ("subtractions.line_32_total_subtractions", 900, "line_32_total_subtractions holds"),
    ("line_33_nyagi", 90000, "line_33_nyagi holds"), ("line_38_taxable_income", 60000, "line_38_taxable_income holds"), ("line_39_ny_tax", 1000, "rates of the year"),
    ("line_34_deduction", 8000, "line_37_taxable_income holds"), ("refundable_credits_and_payments.line_72_state_withholding", 6000, "line_76_total_payments holds"),
    ("line_76_total_payments", 2000, "line_76_total_payments holds"), ("line_58_total_city_and_yonkers", 9000, "lines 54 to 56|line_60_total_taxes holds"),
    ("line_46_total_state_tax", 0, "line_60_total_taxes holds"), ("nyc.nyc_taxable_income", 40000, "line 38"), ("nyc.line_47a_nyc_resident_tax", 900, "City rates of the year"),
    ("nyc.line_47a_nyc_resident_tax", 0, "City rates of the year"), ("nyc.line_49_after_household_credit", 0, "lines 49, 52 and 54 do not follow"),
    ("nyc.line_49_after_household_credit", 9000, "lines 49, 52 and 54 do not follow"), ("nyc.line_52_city_tax_before_credits", 0, "lines 49, 52 and 54 do not follow"),
    ("line_60_total_taxes", 4000, "line_60_total_taxes holds"), ("line_80_amount_owed", 0, "line_80_amount_owed holds"), ("line_78_refund", 500, "lines 60, 76, 79, 81 and 82")])
def test_a_new_york_line_from_before_a_change_is_named(line, amount, why):
    section = new_york(city=True)
    check("NY", section, flags=CITY)
    *block, name = line.split(".")
    (section[block[0]] if block else section)[name] = amount
    with pytest.raises(RB.Blocked, match=why):
        check("NY", section, flags=CITY)


@pytest.mark.parametrize("agi, paid", [(0, 0), (-5000, 0), (9000, 200), (16050, 0), (30000, 5000), (64999, 0), (110000, 9000), (400000, 0), (1300000, 50000)])
def test_every_size_of_new_york_return_passes(agi, paid):
    section = new_york(agi, city=True, paid=paid)
    if agi <= 0:  # an income of 0 or a loss still has the standard deduction as its evidence
        assert section["line_34_deduction"]
    check("NY", section, agi=agi, flags=CITY)


def test_old_lines_that_agree_with_each_other_are_not_enough():
    """Only line 19 was brought up to date, or only the State part, or only line 47a."""
    with pytest.raises(RB.Blocked, match="line_24_total_additions holds 50,000.00"):
        check("NY", new_york(50000, city=True) | {"line_19_federal_agi": AGI}, flags=CITY)
    with pytest.raises(RB.Blocked, match="line_8 holds 50,000.00"):
        check("NC", carolina(50000) | {"line_6_federal_agi": AGI})
    old = new_york(16050, city=True)  # a City tax of 0 from a small income
    assert old["nyc"]["line_47a_nyc_resident_tax"] == 0
    new = new_york(AGI)
    with pytest.raises(RB.Blocked, match="nyc.nyc_taxable_income holds 0.00"):
        check("NY", new | {"nyc": old["nyc"]}, flags=CITY)
    high, right = new_york(AGI, city=True), new_york(96000, city=True)
    block = high["nyc"] | {name: right["nyc"][name] for name in ("nyc_taxable_income", "line_47a_nyc_resident_tax")}
    with pytest.raises(RB.Blocked, match="lines 49, 52 and 54 do not follow"):
        check("NY", right | {"nyc": block}, agi=96000, flags=CITY)


def test_the_deduction_and_the_credits_are_held_too():
    """Each of these returns adds up: the deduction is of another status, or the State tax is without a line."""
    with pytest.raises(RB.Blocked, match="not the New York standard deduction"):
        check("NY", new_york() | {"ny_filing_status": None}, status="HoH")
    section = new_york()
    for name in ("line_46_total_state_tax", "line_60_total_taxes", "line_80_amount_owed"):
        section[name] -= 500
    with pytest.raises(RB.Blocked, match="lines 39 to 45 give"):
        check("NY", section)
    check("NY", section | {"line_40_household_credit": 500})


def test_a_city_tax_for_somebody_outside_the_city_is_refused():
    with pytest.raises(RB.Blocked, match="nobody lived in the City"):
        check("NY", new_york(city=True))


def test_the_city_credit_table_is_asked_for_only_with_a_credit():
    law = ny_law()
    law["nyc_tax"]["household_credit"] = {"table": {"single": [], "mfj_hoh_qss": [], "mfs": []}}
    check("NY", new_york(city=True), flags=CITY, law=law)
    section = new_york(city=True)
    section["nyc"]["line_49_after_household_credit"] -= 30
    with pytest.raises(RB.Blocked, match="state.nyc_tax.household_credit.table is not in"):
        check("NY", section, flags=CITY, law=law)


def test_a_city_or_yonkers_tax_made_by_hand_is_left_to_the_tie_out():
    """One spouse lived in the City: the engine refuses that household, line 47a stays null and line 58 has the tax."""
    section = new_york(paid=0) | {"nyc": {"line_47a_nyc_resident_tax": None}}
    for name in ("line_58_total_city_and_yonkers", "line_60_total_taxes", "line_80_amount_owed"):
        section[name] += 1500
    check("NY", section, flags=CITY)


def test_somebody_who_moved_in_the_year_makes_that_return_elsewhere(capsys):
    for state in ("NY", "NC"):
        with pytest.raises(RB.Blocked, match="is not computed.*Where that step refuses this household"):
            check(state, flags={"moved_states_this_year": True})
        check(state, flags={"moved_states_this_year": True}, profile={"acknowledged_limitations": ["part_year_residency"]})
        assert f"nobody checked the part-year return of {state}" in capsys.readouterr().err
        check(state, flags={"moved_abroad_this_year": True}, profile={"acknowledged_limitations": ["move_abroad"]})
        with pytest.raises(RB.Blocked, match="for a full year, which taxes all of it"):
            check(state, {"NY": new_york, "NC": carolina}[state](), flags={"moved_states_this_year": True}, profile={"acknowledged_limitations": ["part_year_residency"]})
        with pytest.raises(RB.Blocked, match="is not computed"):  # the word of somebody who did not move says nothing
            check(state, profile={"acknowledged_limitations": ["part_year_residency"]})


def test_city_credits_are_named_and_not_refused(capsys):
    section = new_york(city=True)
    section["nyc"]["line_54_after_city_credits"] -= 700
    for name, sign in (("line_58_total_city_and_yonkers", -1), ("line_60_total_taxes", -1), ("line_80_amount_owed", -1)):
        section[name] += sign * 700
    check("NY", section, flags=CITY)
    assert "take 700.00 off the City tax" in capsys.readouterr().err


def test_a_part_year_new_york_return_is_held_to_the_same_income():
    """Someone who moved from the City to Florida in the year files Form IT-203."""
    person = part_year.profile(True) | {"tax_year": 2025}
    section, law = part_year.compute(city=True), {"tax_year": 2025, "state": ny_law()}
    result = {"meta": {"tax_year": 2025, "filing_status": "Single"}, "form_1040": {"line_11_agi": 100000}, "new_york_it203": section}
    RB.check_other_state(result, person, law)
    for change, why in (({"form_1040": {"line_11_agi": 120000}}, "federal_amount.line_19 holds 100,000.00"), ({"new_york_it203": {}}, "Form IT-203 of this household is not computed"),
                        ({"new_york_it203": section | {"computed_tax_year": 2024}}, "computed for 2024"),
                        ({"new_york_it203": section | {"line_38_tax": section["line_38_tax"] + 90}}, "line_(38_tax|40_after_household) holds"),
                        ({"new_york_it203": section | {"line_50_state_tax": 10}}, "line_50_state_tax holds"),
                        ({"new_york_it203": section | {"line_68_refund": 900}}, "line_68_refund holds"),
                        ({"meta": {"tax_year": 2025, "filing_status": "HoH"}}, "HoH|filing status"),
                        ({"new_york_it203": {}, "new_york_it201": new_york()}, "the return holds Form IT201")):
        with pytest.raises(RB.Blocked, match=why):
            RB.check_other_state(result | change, person, law)


def test_another_new_york_status_is_refused():
    with pytest.raises(RB.Blocked, match="another filing status"):
        check("NY", new_york() | {"ny_filing_status": "mfs"})


def test_a_year_that_the_toolkit_does_not_compute_points_to_the_software():
    for state in ("NY", "NC"):
        with pytest.raises(RB.Blocked, match="does not compute that form for 2026 yet.*tax-verify"):
            check(state, year=2026)


def test_the_figures_of_another_state_are_not_used():
    with pytest.raises(RB.Blocked, match="no figures for NC"):
        check("NC", carolina(), law=ny_law())


@pytest.mark.parametrize("line, amount, why", [
    ("line_11_deduction", 19125, "line_14_nc_taxable_income holds"), ("line_14_nc_taxable_income", 1000, "line_14_nc_taxable_income holds"), ("line_19", 10, "line_19 holds"),
    ("line_20a_withholding", 900, "line_23 holds"), ("line_26a_tax_due", 0, "line_26a_tax_due holds"), ("line_28_overpayment", 50, "line_28_overpayment holds"),
    ("line_27_amount_due", 10, "line_27_amount_due holds"), ("line_29", 40, "line_33 holds"),
    ("line_34_refund", 50, "line_34_refund holds")])
def test_a_north_carolina_line_from_before_a_change_is_named(line, amount, why):
    with pytest.raises(RB.Blocked, match=why):
        check("NC", carolina() | {line: amount})


def test_north_carolina_is_held_to_the_deduction_of_the_status():
    with pytest.raises(RB.Blocked, match="not the standard deduction of this filing status"):
        check("NC", carolina(), status="Single")
    for paid, left in ((9000, {}), (9000, {"applied_to_next_year": 300, "underpayment_interest": 12}), (100, {"penalties": 20, "interest": 5, "underpayment_interest": 12})):
        check("NC", compute_nc_d400(2025, "MFJ", AGI, nc_law(), **(_inputs() | {"withholding": paid} | left)))


def test_north_carolina_is_held_to_the_rate_of_the_year():
    with pytest.raises(RB.Blocked, match="line_17 holds"):
        check("NC", carolina() | {"line_15_nc_tax": 100.0})
    with pytest.raises(RB.Blocked, match="rate_tax_year"):
        check("NC", carolina(), law=nc_law() | {"rate_tax_year": 2024})


@pytest.mark.parametrize("gain, section, good", [
    (0, None, True), (277000, None, True), (279000, None, False), (-3000, None, True), (279000, {"computed_tax_year": 0}, False),
    (500000, wa.compute(500000, status="MFJ"), True), (500000, wa.compute(0, status="MFJ"), False), (0, wa.compute(0, status="MFJ") | {"computed_tax_year": 2024}, False)])
def test_washington_needs_its_return_only_above_the_deduction(gain, section, good):
    if good:
        check("WA", section, gain=gain)
    else:
        with pytest.raises(RB.Blocked, match="Washington|washington"):
            check("WA", section, gain=gain)


def test_washington_looks_at_old_losses_payments_and_missing_figures():
    with pytest.raises(RB.Blocked, match="over the deduction"):  # a loss from before 2022 took 50,000 off the federal gain
        check("WA", gain=250000, carried=-50000)
    for answer in ("extension_requested", "payment_made"):
        with pytest.raises(RB.Blocked, match="an extension or a payment"):
            check("WA", profile={"washington_inputs": {answer: True}})
    with pytest.raises(RB.Blocked, match="is not in"):
        check("WA", gain=10, law=create_state_template("WA", 2025))


def test_a_new_state_cannot_be_registered_without_this_check():
    from agents.lib.tax_computations.state.registry import STATE_SECTIONS
    computed = {row.code for row in STATE_SECTIONS if row.reviewed_years is not None}
    assert computed == {"CA", "NY", "NC", "WA"}, "give the new state a part in return_builder.check_other_state"


@pytest.mark.parametrize("claimed, deduction, good", [(True, 3100, True), (True, 8000, False), (False, 8000, True), (False, 3100, False), (None, 3100, True), (None, 8000, True)])
def test_a_student_whom_a_parent_can_claim_has_the_small_deduction(claimed, deduction, good):
    person, law = {"ca_exemptions": {"primary_can_be_claimed": claimed}}, ny_law()
    section = {"line_34_deduction": deduction, "deduction_regime": None}
    if good:
        RB._check_new_york_deduction(section, "new_york_it201", "line_34_deduction", person, law, "single")
    else:
        with pytest.raises(RB.Blocked, match="not the New York standard deduction"):
            RB._check_new_york_deduction(section, "new_york_it201", "line_34_deduction", person, law, "single")
    RB._check_new_york_deduction(section | {"line_34_deduction": 20000, "deduction_regime": "itemized"}, "new_york_it201", "line_34_deduction", person, law, "single")


@pytest.mark.parametrize("change", [{}, {"penalty": 20, "interest": 7}, {"use_tax": 30, "voluntary_contributions": 10},
                                    {"payments": {"state_withholding": 9000, "city_withholding": 900, "yonkers_withholding": 0, "estimates_and_extension": 100}, "applied_to_next_year": 200}])
@pytest.mark.parametrize("city", [True, False])
def test_each_kind_of_part_year_settlement_passes(change, city):
    person = part_year.profile(city) | {"tax_year": 2025}
    result = {"meta": {"tax_year": 2025, "filing_status": "Single"}, "form_1040": {"line_11_agi": 100000}, "new_york_it203": part_year.compute(city=city, **change)}
    RB.check_other_state(result, person, {"tax_year": 2025, "state": ny_law()})


def test_a_part_year_return_with_no_new_york_income_has_no_tax():
    person = part_year.profile(residence="nonresident") | {"tax_year": 2025}
    rows = [part_year.row(resident=0, ny=0)]
    section = part_year.compute(plan=person["state_filings"]["NY"], income_rows=rows)
    assert section["line_31_ny_source_agi"] == 0 and section["line_37_taxable_income"] > 0
    RB.check_other_state({"meta": {"tax_year": 2025, "filing_status": "Single"}, "form_1040": {"line_11_agi": 100000}, "new_york_it203": section},
                         person, {"tax_year": 2025, "state": ny_law()})
