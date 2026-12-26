"""A return that owes the alternative minimum tax and never worked Form 6251 is not finished.

The household files as head of household for 2025: AGI 268,133, itemized 64,310 with 39,673 of state and property tax, 8,788 of
qualified dividends. Worked by hand, and the same as PolicyEngine US 2.276.19:
  line 15    203,823; regular tax 39,234.60
  AMT income 203,823 + 39,673 = 243,496; less the 88,100 exemption = 155,396
  AMT        26% x (155,396 - 8,788) + 15% x 8,788 = 39,436.28; less 39,234.60 = 201.68
"""
import copy

import pytest

from agents.lib import return_builder as RB
from tests.test_return_builder import _law, _workspace

TOP = [{"min": 0, "rate": 0.10}, {"min": 250500, "rate": 0.35}, {"min": 626350, "rate": 0.37}]  # of the head-of-household bands
LAW = {"federal": {
    "filing_statuses": {"single": {"brackets": TOP}, "hoh": {"brackets": TOP}},
    "amt": {"exemption": {"single": 88100, "mfj": 137000, "mfs": 68500}, "phaseout_start": {"single": 626350, "mfj": 1252700, "mfs": 626350},
            "rate_28_breakpoint": 239100, "phaseout_rate": None},
    "capital_gains_rates": {"zero_pct_limit": {"single": 48350, "mfj": 96700, "mfs": 48350, "hoh": 64750},
                            "fifteen_pct_limit": {"single": 533400, "mfj": 600050, "mfs": 300000, "hoh": 566700}}}}
LINES = {"line_3a_qualified_dividends": 8788.0, "line_11_agi": 268133.0, "line_12_standard_deduction": 64310.0,
         "line_14_total_deductions": 64310.0, "line_15_taxable_income": 203823.0, "line_16_tax": 39234.60, RB.AMT_FIELD: 0.0}
EMPTY = {"iso_bargain_element": 0, "amti": 0, "amt": 0}


def _check(form=EMPTY, law=LAW, status="HoH", itemized=True, lines=LINES, nets=(43147, 0), salt=39673, senior=0, elsewhere=False, **more):
    result = {"schedule_1a": {"senior": {"allowed": senior}}, "form_1040": {"line_13b_schedule_1a_deductions": senior}, "schedule_a": {"use_itemized": itemized, "salt_deductible": salt}, "schedule_d": {
        "part_i_short_term": {"line_7_net_short_term": nets[0]}, "part_ii_long_term": {"line_15_net_long_term": nets[1]}}}
    if form is not None:
        result["form_6251"] = form
    for section, values in more.items():
        result[section] = {**result.get(section, {}), **values}
    RB._check_the_amt_was_worked(result, lines, law, status, 2025, worked_elsewhere=elsewhere)


@pytest.mark.parametrize("form", [EMPTY, None, {"amt": 0}], ids=["the template's zeros", "no form", "a typed zero"])
def test_a_missing_minimum_tax_is_refused(form):
    with pytest.raises(RB.Blocked, match="about 202 of it.*Step 6.5"):
        _check(form)


@pytest.mark.parametrize("form", [{"amti": 243496, "amt": 201.68}, {"amti": 243499, "tmt": 39437, "amt": 202},
                                  {"amti": 243496, "exemption_allowed": 88100, "tmt": 39436.28, "amt": 201.68}], ids=str)
def test_a_worked_form_passes(form):
    _check(form, lines={**LINES, RB.AMT_FIELD: form["amt"]})


@pytest.mark.parametrize("form, difference", [
    ({"amti": 233496, "tmt": 36836.28, "amt": 0}, "10,000.00 less"), ({"amti": 253496, "tmt": 42036.28, "amt": 2801.68}, "10,000.00 more"),
    ({"amti": 80000, "exemption_allowed": 88100, "tmt": 0, "amt": 0}, "163,496.00 less")], ids=str)
def test_a_form_from_before_the_return_changed_is_refused(form, difference):
    """Each agrees with itself, so its own `amt` looks right. The taxes of this return add up to an income of 243,496."""
    with pytest.raises(RB.Blocked, match=f"{difference}.*243,496.00.*Step 6.5"):
        _check(form, lines={**LINES, RB.AMT_FIELD: form["amt"]})


@pytest.mark.parametrize("form", [{"amt": 201.68}, {"amt": 0, "tmt": 39000}], ids=str)
def test_a_form_without_its_income_is_refused(form):
    with pytest.raises(RB.Blocked, match="its tax and no `amti`"):
        _check(form)


def test_a_difference_that_the_form_explains_passes():
    """Lines 2g and 2k are on no other form of the return: interest of 2,000 and shares of an earlier option, 12,000 less gain."""
    known = {"private_activity_bond_interest": 2000, "other_adjustments": -12000}
    _check({"amti": 233496, "tmt": 36836.28, "amt": 0, **known})
    with pytest.raises(RB.Blocked, match="10,000.00 more"):
        _check({"amti": 243496, "tmt": 39436.28, "amt": 201.68, **known}, lines={**LINES, RB.AMT_FIELD: 201.68})
    # Written with nothing worked, they count too: 26% of the 10,000 is far more than the 201.68.
    _check({**EMPTY, **known})
    with pytest.raises(RB.Blocked, match="about 722 of it"):
        _check({**EMPTY, "private_activity_bond_interest": 2000})


def test_an_earlier_options_gain_is_lower_for_this_tax_too():
    """Shares of an earlier option sold: line 2k takes 50,000 off the income and off the 100,000 of gain, so 50,000 is left at 15%.
    Income 248,496 - 88,100 = 160,396; 26% x (160,396 - 58,788) + 15% x 58,788 = 35,236.28; less 30,400.90 = 4,835.38."""
    form = {**EMPTY, "iso_bargain_element": 55000, "long_term_gain_adjustment": -50000}
    with pytest.raises(RB.Blocked, match="about 4,835 of it"):
        _check(form, nets=(0, 100000), lines={**LINES, "line_16_tax": 30400.90})
    _check({"amti": 193496, "tmt": 20000, "amt": 0, "long_term_gain_adjustment": -50000}, nets=(0, 100000))
    # 50,000 of depreciation is no gain: the 100,000 stays at 15%, 29,736.28 in all, and no tax is due.
    _check({**EMPTY, "iso_bargain_element": 55000, "other_adjustments": -50000}, nets=(0, 100000), lines={**LINES, "line_16_tax": 30400.90})


def test_without_the_years_figures_a_worked_form_is_trusted():
    law = copy.deepcopy(LAW)
    law["federal"]["amt"]["exemption"] = None
    _check({"amti": 243496, "tmt": 39436.28, "amt": 201.68}, law=law, lines={**LINES, RB.AMT_FIELD: 201.68})


def test_a_form_copied_in_part_does_not_pass():
    with pytest.raises(RB.Blocked, match="about 202 of it"):
        _check({"amti": 243496, "exemption_allowed": 88100, "amt": 0})
    with pytest.raises(RB.Blocked, match=r"39,436.28.*39,234.60, so `amt` must be 201.68, and it reads 0.00"):
        _check({"amti": 243496, "tmt": 39436.28, "amt": 0})
    with pytest.raises(RB.Blocked, match="line 10 is 38,934.60"):  # Form 6251 line 10 is after the foreign tax credit
        _check({"amti": 243496, "tmt": 39000, "amt": 0}, form_1040={"schedule_3_line_1_foreign_tax_credit": 300})


@pytest.mark.parametrize("amt", [20.17, 2016.8, 199])
def test_an_amount_that_its_own_form_contradicts_is_refused(amt):
    with pytest.raises(RB.Blocked, match="must be 201.68"):
        _check({"tmt": 39436.28, "amt": amt}, lines={**LINES, RB.AMT_FIELD: amt})
    _check({"amti": 243496, "tmt": 39437, "amt": 201}, lines={**LINES, RB.AMT_FIELD: 201})  # whole dollars


def test_an_insurance_credit_repayment_counts_as_regular_tax():
    """Form 6251 line 10 adds Schedule 2 line 1z: 100 of it leaves 101.68, and 300 leaves none."""
    with pytest.raises(RB.Blocked, match="about 102 of it"):
        _check(lines={**LINES, RB.AMT_FIELD: 100.0})
    _check(lines={**LINES, RB.AMT_FIELD: 300.0})
    _check({"amti": 243496, "tmt": 39436.28, "amt": 101.68}, lines={**LINES, RB.AMT_FIELD: 201.68})


def test_a_foreign_tax_credit_comes_off_both_taxes():
    with pytest.raises(RB.Blocked, match="about 202 of it"):
        _check(form_1040={"schedule_3_line_1_foreign_tax_credit": 300})


def test_the_high_income_cut_is_not_made_for_this_tax():
    """26% of 500 is 130, and only an itemizer has the cut."""
    with pytest.raises(RB.Blocked, match="about 72 of it"):
        _check(schedule_a={"obbba_70111_reduction": 500})


def test_a_taxable_state_refund_comes_off():
    """Line 2b: 26% of 500 is 130, and 26% of 3,000 is more than the 201.68."""
    with pytest.raises(RB.Blocked, match="about 72 of it"):
        _check(form_1040={"taxable_state_refund": 500})
    _check(form_1040={"taxable_state_refund": 3000})


def test_foreign_tax_on_schedule_a_is_added_back():
    """Schedule A line 7 is line 5e and the foreign tax on line 6."""
    foreign = {"foreign_tax_paid_usd": 3000, "foreign_tax_paid_on_statements_usd": 3000}
    with pytest.raises(RB.Blocked, match="about 202 of it"):
        _check(salt=36673, form_1116_ftc={**foreign, "method": "deduction"})
    _check(salt=36673, form_1116_ftc={**foreign, "method": "simplified"})


@pytest.mark.parametrize("section, line", [("schedule_d", RB.LINE_18), ("schedule_d", RB.LINE_19), ("schedule_a", "form_4952_line_4g")])
def test_a_gain_with_a_special_rate_needs_tax_software(section, line):
    """The 39,436.28 is worked at 15%, 163.72 under this regular tax. 28% of 1,000 can close that, and of 500 cannot."""
    lines = {**LINES, "line_16_tax": 39600.0}
    _check(lines=lines, **{section: {line: 500}})
    with pytest.raises(RB.Blocked, match="tax software"):
        _check(lines=lines, **{section: {line: 1000}})
    _check({"amti": 243496, "exemption_allowed": 88100, "amt": 0, "tmt": 39500}, lines=lines, **{section: {line: 1000}})


def test_a_special_gain_inside_the_exemption_is_left_alone():
    """65,750 of income is under the 88,100, so there is no minimum tax at any rate."""
    lines = {**LINES, "line_3a_qualified_dividends": 0.0, "line_11_agi": 65750.0, "line_12_standard_deduction": 15750.0,
             "line_14_total_deductions": 15750.0, "line_15_taxable_income": 50000.0, "line_16_tax": 6000.0}
    _check(itemized=False, status="Single", nets=(0, 50000), lines=lines, schedule_d={RB.LINE_19: 50000})


def test_an_amount_that_cannot_be_read_stops_the_check():
    with pytest.raises(RB.ReturnBuilderError, match="iso_bargain_element"):
        _check({**EMPTY, "iso_bargain_element": "200000"})
    with pytest.raises(RB.Blocked, match="line 13b"):  # the senior part was never recorded
        _check(form_1040={"line_13b_schedule_1a_deductions": 6000})


def test_a_return_that_owes_none_passes():
    _check(status="Single", lines={**LINES, "line_16_tax": 41000})
    _check(status="QSS")  # the joint exemption: 26% of 97,708 and 15% of 8,788 are 26,722
    with pytest.raises(RB.Blocked, match="about 1,722 of it"):
        _check(status="QSS", lines={**LINES, "line_16_tax": 25000.0})


def test_a_standard_deduction_is_added_back_too():
    """Option stock held past the year's end: 200,000 is far more than the exemption."""
    lines = {**LINES, "line_12_standard_deduction": 23625.0, "line_14_total_deductions": 23625.0, "line_16_tax": 52000.0}
    _check(itemized=False, lines=lines)
    # 268,133 + 200,000 - 88,100 = 380,033; 26% to 239,100, 28% of the other 132,145, 15% of 8,788
    with pytest.raises(RB.Blocked, match="Step 6.5") as said:
        _check({**EMPTY, "iso_bargain_element": 200000}, itemized=False, lines=lines)
    assert "about 48,485 of it" in str(said.value)


def test_the_senior_deduction_is_added_back():
    """The minimum tax is 39,436.28; 6,000 more income adds 26% of it, 1,560."""
    lines = {**LINES, "line_16_tax": 40000.0}
    _check(lines=lines)
    with pytest.raises(RB.Blocked, match="about 996 of it"):
        _check(lines=lines, senior=6000)


def test_long_term_gains_keep_their_lower_rate():
    """With 100,000 of the income at 15% the minimum tax is lower too, so a regular tax of 28,434 leaves none."""
    _check(nets=(0, 100000), lines={**LINES, "line_16_tax": 28440.0})
    with pytest.raises(RB.Blocked):
        _check(nets=(100000, 0), lines={**LINES, "line_16_tax": 28440.0})
    with pytest.raises(RB.Blocked):  # a short-term loss of 90,000 leaves 10,000 of gain
        _check(nets=(-90000, 100000), lines={**LINES, "line_16_tax": 28440.0})


def test_without_the_years_figures_an_itemizer_is_refused_and_others_are_not():
    for name in ("exemption", "phaseout_start", "rate_28_breakpoint"):
        law = copy.deepcopy(LAW)
        law["federal"]["amt"][name] = None
        with pytest.raises(RB.Blocked, match="federal.amt"):
            _check(law=law)
        with pytest.raises(RB.Blocked, match="federal.amt"):
            _check({**EMPTY, "iso_bargain_element": 5000}, law=law, itemized=False)
        _check(law=law, itemized=False)
        _check(law=law, salt=0)
        # Gains can take the exemption away with nothing to add back.
        with pytest.raises(RB.Blocked, match="federal.amt"):
            _check(law=law, itemized=False, status="Single", nets=(0, 1200000), lines={**LINES, "line_15_taxable_income": 1260000.0})


def test_the_final_check_asks_and_the_first_build_does_not(tmp_path, capsys):
    """The first build runs before Step 6.5. The option spread of 900,000 on 100,000 of wages owes the tax."""
    law = _law()
    law["federal"]["amt"] = LAW["federal"]["amt"]
    ws = _workspace(tmp_path, {"line_12_standard_deduction": 0}, records=[{"wages": 100000.0}], law=law,
                    extra={"form_6251": {**EMPTY, "iso_bargain_element": 900000}})
    assert RB._main(["--workspace", str(ws)]) == 0
    capsys.readouterr()
    assert RB._main(["--workspace", str(ws), "--check"]) == 2
    assert "minimum tax was not worked" in capsys.readouterr().err


def test_a_form_with_the_exemption_of_another_status_is_refused():
    """Line 5 is 88,100 for a head of household. The joint 137,000 leaves 26,722.28 of tax and no minimum tax, and the form agrees with itself."""
    with pytest.raises(RB.Blocked, match="137,000.00.*88,100.00"):
        _check({"amti": 243496, "exemption_allowed": 137000, "tmt": 26722.28, "amt": 0})
    # The exemption can cover all of the income, and then line 9 is 0.
    lines = {**LINES, "line_11_agi": 110000.0, "line_12_standard_deduction": 0.0, "line_14_total_deductions": 0.0, "line_15_taxable_income": 110000.0,
             "line_3a_qualified_dividends": 0.0, "line_16_tax": 1000.0}
    with pytest.raises(RB.Blocked, match="137,000.00.*88,100.00"):
        _check({"amti": 110000, "exemption_allowed": 137000, "tmt": 0, "amt": 0}, lines=lines, salt=0, nets=(0, 0))


def test_a_form_worked_at_a_wrong_rate_is_refused():
    """The income and the exemption are right. All of it at 26% is 40,402.96, and at 25% it is 38,849."""
    with pytest.raises(RB.Blocked, match="0.00.*201.68"):
        _check({"amti": 243496, "exemption_allowed": 88100, "tmt": 38849, "amt": 0})
    with pytest.raises(RB.Blocked, match="1,168.36.*201.68"):
        _check({"amti": 243496, "exemption_allowed": 88100, "tmt": 40402.96, "amt": 1168.36}, lines={**LINES, RB.AMT_FIELD: 1168.36})


@pytest.mark.parametrize("more", [{"schedule_d": {RB.LINE_19: 1000}}, {"elsewhere": True}, {"form_1116_ftc": {"method": "form_1116"}},
                                  {"form_1040": {"schedule_3_line_1_foreign_tax_credit": 300}, "form_1116_ftc": {"method": "form_1116"}}])
def test_a_form_of_tax_software_keeps_the_tax_that_is_not_worked_here(more):
    """Gains with a special rate, the worksheet for excluded foreign income, and a foreign tax credit with its own limit for this tax. The exemption is still the one of the year."""
    credit = more.get("form_1040", {}).get("schedule_3_line_1_foreign_tax_credit", 0)
    regular = 39234.60 - credit
    form = {"amti": 243496, "exemption_allowed": 88100, "tmt": regular + 100, "amt": 100}
    lines = {**LINES, RB.AMT_FIELD: 100.0}
    _check(form, lines=lines, **more)
    with pytest.raises(RB.Blocked, match="137,000.00.*88,100.00"):
        _check({**form, "exemption_allowed": 137000}, lines=lines, **more)
    with pytest.raises(RB.Blocked, match="`exemption_allowed` is 0.00.*88,100.00"):  # nothing else looks at its tax
        _check({**form, "exemption_allowed": 0}, lines=lines, **more)


@pytest.mark.parametrize("credit, most", [(0, 201.68), (300, 501.68)])
def test_a_foreign_tax_credit_never_raises_the_minimum_tax(credit, most):
    """Its own limit for this tax can leave none of it, so the most is the tax of 39,436.28 without it, less the regular tax after its credit."""
    more = {"form_1040": {"schedule_3_line_1_foreign_tax_credit": credit}, "form_1116_ftc": {"method": "form_1116"}}

    def check(amt):
        _check({"amti": 243496, "exemption_allowed": 88100, "tmt": 39234.60 - credit + amt, "amt": amt}, lines={**LINES, RB.AMT_FIELD: amt}, **more)
    check(most)
    check(50.0)
    with pytest.raises(RB.Blocked, match=f"at most {most}"):
        check(1168.36)


@pytest.mark.parametrize("abroad, rates, elsewhere", [(False, False, False), (True, False, True), (False, True, True)])
def test_the_final_check_knows_a_form_that_is_worked_elsewhere(tmp_path, monkeypatch, abroad, rates, elsewhere):
    """Blank Schedule D lines 18 and 19 beside a source that can hold such a gain count as a special rate, as for the evidence."""
    seen = []
    monkeypatch.setattr(RB, "_claims_form_2555", lambda _profile: abroad)
    monkeypatch.setattr("agents.lib.material_evidence._special_rates_apply", lambda *_: rates)
    monkeypatch.setattr(RB, "_check_the_amt_was_worked", lambda *_, worked_elsewhere: seen.append(worked_elsewhere))
    ws = _workspace(tmp_path, records=[{"wages": 100000.0}])
    assert RB._main(["--workspace", str(ws)]) == 0
    assert RB._main(["--workspace", str(ws), "--check"]) == 0 and seen == [elsewhere]
