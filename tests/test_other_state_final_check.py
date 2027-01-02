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
    return {"ny_filing_status": "mfj", "line_19_federal_agi": agi, "additions": {"line_24_total_additions": income["lines"]["line_24_total_additions"]},
            "subtractions": {"line_32_total_subtractions": income["lines"]["line_32_total_subtractions"]}, "line_33_nyagi": income["nyagi"], "line_34_deduction": deduction,
            "deduction_regime": "standard", "line_36_dependent_exemptions": 0, "line_37_taxable_income": taxable, "line_38_taxable_income": taxable,
            "line_39_ny_tax": tax["tax"], "line_46_total_state_tax": state["line_46_total_state_tax"], "nyc": block,
            "line_58_total_city_and_yonkers": local["line_58_total_city_and_yonkers"], "line_59_sales_or_use_tax": 0, "line_60_total_taxes": total,
            "line_76_total_payments": end["total_payments"], **{name: end["lines"][name] for name in (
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
    ("line_33_nyagi", 90000, "lines 24 and 32"), ("line_38_taxable_income", 60000, "lines 33, 34 and 36"), ("line_39_ny_tax", 1000, "rates of the year"),
    ("line_46_total_state_tax", 0, "lines 39 to 45"), ("nyc.nyc_taxable_income", 40000, "line 38"), ("nyc.line_47a_nyc_resident_tax", 900, "City rates of the year"),
    ("nyc.line_49_after_household_credit", 0, "does not reach lines 49 and 52"), ("nyc.line_52_city_tax_before_credits", 0, "does not reach lines 49 and 52"),
    ("line_60_total_taxes", 4000, "lines 46, 58 and 59"), ("line_80_amount_owed", 0, "lines 60, 76, 81 and 82"), ("line_78_refund", 500, "lines 60, 76, 79, 81 and 82")])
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


def test_north_carolina_is_held_to_the_rate_of_the_year():
    with pytest.raises(RB.Blocked, match="line_15_nc_tax holds"):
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
