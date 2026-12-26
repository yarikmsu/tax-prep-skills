"""Reprice reviewed trades with invented brackets and limits."""

import json

import pytest

from agents.lib import parse_records, return_builder as RB
from agents.lib.tax_computations.federal.business_deductions import qbi
from tests.test_business_retirement import _source
from tests.test_return_builder import _workspace


def _inputs(*, year=2025, status="MFJ", agi=75000, loss=0, profits=(10000,), dividends=0, reit_loss=0, gain=0,
            sstb=False, wages=0, active=False, flags=None, review=None, extra=None, owner=None):
    law = {"tax_year": year, "federal": {"qbi_threshold": {"mfj": 100000, "single": 50000},
           "qbi_deduction_rate": .2, "qbi_phase_in_range": {"mfj": 50000, "other": 25000},
           "qbi_minimum": {"income_threshold": 1000, "amount": 400}}}
    activities = [dict(activity_id=str(i), line_31_net=profit, person="primary")
                  for i, profit in enumerate(profits)]
    trades = {row["activity_id"]: dict(person="primary", qualified=True, half_se_tax=0,
                                      w2_wages=wages, ubia=0, is_sstb=sstb) for row in activities}
    result = {"meta": {"tax_year": year}, "schedule_c": {"activities": activities},
              "qbi_inputs": dict(reviewed=True, ordinary_trades_only=True, trades=trades) | (review or {})} | (extra or {})
    owner = dict(line_13_deductible_half=0, other_net_profit=0, approved_form_4361=False) | (owner or {})
    records = [_source("div", "primary", ordinary_dividends=dividends, qbi_dividends=dividends)]
    profile = {"prior_year": {"qbi_loss_carryforward": loss, "reit_ptp_loss_carryforward": reit_loss},
               "flags": {"qbi_active_trade": active} | (flags or {})}
    return [result, profile, law, records, {"by_owner": {"primary": owner}} if profits else None,
            {"line_11_agi": agi}, status, gain]


def _case(**kwargs):
    return qbi(*_inputs(**kwargs))


def test_net_trades_and_prior_losses_before_reit_component():
    # ($10k - $6k - $1k) × 20% plus $200 on dividends.
    assert _case(profits=(10000, -6000), loss=1000, dividends=1000)["line_15_qbi_deduction"] == 800
    paper = _case(profits=(10000, -6000), loss=5000, dividends=1000)
    assert paper["line_16_qbi_loss_carryforward"] == -1000
    assert paper["line_15_qbi_deduction"] == 200


def test_reit_only_and_preferential_income_cap():
    assert _case(profits=(), dividends=1000)["line_15_qbi_deduction"] == 200
    assert _case(agi=5000, gain=4500)["line_15_qbi_deduction"] == 100
    # A trade that does not qualify leaves the dividends' part.
    review = {"no_qualified_business": True, "trades": {}}
    assert _case(dividends=1000, review=review)["line_15_qbi_deduction"] == 200
    assert _case(review=review) is None
    with pytest.raises(ValueError, match="Conflicting"):
        _case(review={"no_qualified_business": True})


@pytest.mark.parametrize("carried,deduction,left", [(0, 200, 0), (400, 120, 0), (1000, 0, 0), (1500, 0, -500)])
def test_a_prior_reit_loss_nets_the_dividends_only(carried, deduction, left):
    paper = _case(profits=(), dividends=1000, reit_loss=carried)
    assert (paper["line_15_qbi_deduction"], paper["line_17_reit_ptp_loss_carryforward"]) == (deduction, left)
    # 20% of the trade's 10,000 stays beside it.
    assert _case(dividends=1000, reit_loss=carried)["line_15_qbi_deduction"] == 2000 + deduction


def test_reit_dividends_ask_for_last_years_loss():
    with pytest.raises(ValueError, match="reit_ptp_loss_carryforward"):
        _case(profits=(), dividends=1000, reit_loss=None)
    assert _case(reit_loss=None)["line_15_qbi_deduction"] == 2000


@pytest.mark.parametrize("profit,agi,active,before,least,deduction", [
    (1500, 75000, True, 300, 400, 400), (5000, 75000, True, 1000, 400, 1000), (1500, 75000, False, 300, 0, 300),
    (999, 75000, True, 199.8, 0, 199.8), (1500, 500, True, 100, 400, 400)])
def test_the_2026_form_takes_the_greater_of_the_minimum(profit, agi, active, before, least, deduction):
    paper = _case(year=2026, profits=(profit,), agi=agi, active=active)
    assert (paper["line_15_before_minimum"], paper["line_16_minimum_deduction"], paper["line_17_qbi_deduction"]) == (
        before, least, deduction)
    assert paper["line_18_qbi_loss_carryforward"] == paper["line_19_reit_ptp_loss_carryforward"] == 0
    # Form 8995-A for 2026 ends on lines 39 to 42.
    paper = _case(year=2026, profits=(1500,), agi=160000, active=active)
    assert paper["line_41_qbi_deduction"] == (400 if active else 0)


def test_the_minimum_starts_in_2026():
    case = _inputs(profits=(1500,), active=True)
    del case[2]["federal"]["qbi_minimum"]
    assert qbi(*case)["line_15_qbi_deduction"] == 300


def test_the_minimum_also_bounds_a_separate_form():
    review = {"separate_form_reviewed": True}
    form = {"form": "8995", "line_17_qbi_deduction": 400}
    case = dict(year=2026, agi=500, active=True, flags={"has_k1_income": True}, review=review, extra={"form_8995_qbi": form})
    assert _case(**case) == form
    with pytest.raises(ValueError, match="income limitation"):
        _case(**{**case, "active": False})


def test_inputs_must_be_reviewed():
    for profits, dividends in (((10000,), 0), ((), 1000)):
        with pytest.raises(ValueError, match="Review each trade"):
            _case(profits=profits, dividends=dividends, review={"reviewed": None})


def test_the_2026_minimum_must_be_fetched():
    case = _inputs(year=2026, active=True)
    case[2]["federal"]["qbi_minimum"] = {"income_threshold": 1000, "amount": None}
    with pytest.raises(ValueError, match="qbi_minimum"):
        qbi(*case)
    case = _inputs(year=2026, active=True)
    case[2]["federal"]["qbi_minimum"] = {"income_threshold": None, "amount": 400}
    with pytest.raises(ValueError, match="qbi_minimum"):
        qbi(*case)


def test_the_profile_can_hold_the_year():
    case = _inputs()
    case[0]["meta"]["tax_year"], case[1]["tax_year"] = None, 2025
    assert qbi(*case)["line_15_qbi_deduction"] == 2000
    case[2]["tax_year"] = 2026
    with pytest.raises(ValueError, match="covered year"):
        qbi(*case)
    case[1]["tax_year"] = case[2]["tax_year"] = None
    with pytest.raises(ValueError, match="covered year"):
        qbi(*case)


@pytest.mark.parametrize(("agi", "expected"), [(100000, 2000), (125000, 500), (150000, 0)])
def test_sstb_phase_in(agi, expected):
    # Halfway, 50% of income remains and the zero wage limit phases in by 50%.
    paper = _case(agi=agi, sstb=True)
    line = "line_15_qbi_deduction" if agi == 100000 else "line_39_qbi_deduction"
    assert paper[line] == expected


def test_one_trade_above_the_threshold_nets_its_losses():
    # No business income, so no deduction, and the loss carries.
    paper = _case(agi=300000, profits=(-3000,), dividends=1000)
    assert (paper["line_39_qbi_deduction"], paper["schedule_c_line_6_qbi_loss_carryforward"]) == (200, -3000)
    paper = _case(agi=300000, profits=(), loss=700, dividends=1000)
    assert (paper["line_39_qbi_deduction"], paper["schedule_c_line_6_qbi_loss_carryforward"]) == (200, -700)
    # 20% × (10,000 - 4,000), and above the range half of the 1,000 of wages.
    assert _case(agi=300000, loss=4000, wages=9000)["line_39_qbi_deduction"] == 1200
    assert _case(agi=300000, loss=4000, wages=1000)["line_39_qbi_deduction"] == 500
    paper = _case(agi=300000, loss=12000, wages=1000)
    assert paper["schedule_c_line_6_qbi_loss_carryforward"] == -2000
    # A plan nets it again when the business income moves.
    assert paper["schedule_c_prior_loss"] == -12000


OWN_FORM = {"form": "8995-A", "line_39_qbi_deduction": 700}


@pytest.mark.parametrize("reason,case", [
    ("Several trades", dict(agi=125000, profits=(10000, -3000))),
    ("specified service", dict(agi=125000, sstb=True, loss=10)),
    ("specified service", dict(agi=125000, sstb=True, profits=(-10,))),
    ("rental or a K-1", dict(flags={"has_k1_income": True})),
    ("rental or a K-1", dict(extra={"schedule_e_rentals": {"gross_rents": 100}}, profits=(), dividends=10)),
    ("rental or a K-1", dict(extra={"schedule_e_rentals": {"gross_rents": 100}, "form_8995_qbi": {"line_15_qbi_deduction": 700}},
                             profits=())),
    ("foreign earned income", dict(flags={"claims_foreign_earned_income_exclusion": True})),
    ("Form 4361", dict(owner={"other_net_profit": 5})), ("Form 4361", dict(owner={"approved_form_4361": True})),
    ("ordinary Schedule C", dict(review={"ordinary_trades_only": None})),
    ("Self-employed tips", dict(flags={"has_qualified_tips": True}, extra={"schedule_1a": {"se_tips_deducted": 5}})),
    ("A year other", dict(year=2027)),
    ("not a qualified business", dict(profits=(10000, 5000), review={"trades": {
        "0": dict(person="primary", qualified=True, half_se_tax=0), "1": dict(person="primary", qualified=False)}})),
])
def test_what_is_not_computed_takes_the_filers_own_form(reason, case):
    with pytest.raises(ValueError, match=reason):
        _case(**case)
    inputs = _inputs(**case)
    form = {**OWN_FORM, "line_41_qbi_deduction": 700}
    inputs[0]["form_8995_qbi"] = form
    with pytest.raises(ValueError, match="separate_form_reviewed"):
        qbi(*inputs)
    inputs[0]["qbi_inputs"]["separate_form_reviewed"] = True
    assert qbi(*inputs) == form
    form.update(line_39_qbi_deduction=60000, line_41_qbi_deduction=60000)
    with pytest.raises(ValueError, match="income limitation"):
        qbi(*inputs)


def test_other_income_that_carries_no_qbi_leaves_the_rules_in_place():
    review = {"other_income_qualified": False}
    assert _case(flags={"has_k1_income": True}, review=review)["line_15_qbi_deduction"] == 2000
    rental = {"schedule_e_rentals": {"gross_rents": 100}}
    assert _case(extra=rental, profits=()) is None
    assert _case(extra=rental, profits=(), dividends=1000, review=review)["line_15_qbi_deduction"] == 200
    # A spouse's wage tips are not the trade's.
    tips = {"has_qualified_tips": True}
    assert _case(flags=tips, extra={"schedule_1a": {"se_tips_deducted": 0}})["line_15_qbi_deduction"] == 2000
    with pytest.raises(ValueError, match="se_tips_deducted"):
        _case(flags=tips)
    assert _case(flags={"lives_abroad": True})["line_15_qbi_deduction"] == 2000


def test_the_builders_earlier_form_is_not_the_filers_own():
    # A K-1 added after the build: the old deduction must not stand in for its form.
    built = _case()
    case = dict(flags={"has_k1_income": True}, review={"separate_form_reviewed": True})
    with pytest.raises(ValueError, match="work Form 8995"):
        _case(**case, extra={"form_8995_qbi": built})
    del built["computed_tax_year"]
    assert _case(**case, extra={"form_8995_qbi": built}) == built


def test_a_spouses_partnership_that_does_not_qualify_leaves_the_trade_computed():
    inputs = _inputs(review={"other_income_qualified": False})
    inputs[4]["by_owner"]["spouse"] = dict(line_13_deductible_half=3500, other_net_profit=50000, approved_form_4361=False)
    assert qbi(*inputs)["line_15_qbi_deduction"] == 2000
    del inputs[0]["qbi_inputs"]["other_income_qualified"]
    with pytest.raises(ValueError, match="Other self-employment income"):
        qbi(*inputs)
    # An owner's half of the SE tax covers both sources, so their own form splits it.
    with pytest.raises(ValueError, match="Other self-employment income"):
        _case(review={"other_income_qualified": False}, owner={"other_net_profit": 5})
    with pytest.raises(ValueError, match="deductible SE tax"):
        _case(owner={"line_13_deductible_half": 5})


@pytest.mark.parametrize("profit,least", [(10000, 0), (30000, 400)])
def test_a_service_trades_phased_out_income_does_not_earn_the_minimum(profit, least):
    # 95% through the range, 5% of the income is still QBI: 500, then 1,500.
    assert _case(year=2026, agi=147500, sstb=True, active=True, profits=(profit,))["line_40_minimum_deduction"] == least


@pytest.mark.parametrize("year,active,needed", [(2026, True, True), (2026, False, False), (2025, True, False)])
def test_the_minimum_needs_a_sourced_figure(year, active, needed):
    from agents.lib.tax_computations.federal.applicable_law import _federal_figures

    result, profile, law, *_ = _inputs(year=year, active=active, extra={"form_1040": {}, "form_8995_qbi": {"line_17_qbi_deduction": 400}})
    result["schedule_c"]["activities"] = []
    fields = _federal_figures(result, {**profile, "tax_year": year}, law, year, "mfj")
    assert ({"federal.qbi_minimum.amount", "federal.qbi_minimum.income_threshold"} <= fields) is needed


def test_both_forms_have_a_place_in_the_tax_software():
    from agents.lib.filing_package import _SOFTWARE_SECTIONS

    assert _SOFTWARE_SECTIONS["55"] == _SOFTWARE_SECTIONS["55A"]


def test_the_separate_route_never_replaces_a_computed_form():
    review = {"separate_form_reviewed": True}
    assert _case(review=review, extra={"form_8995_qbi": OWN_FORM})["line_15_qbi_deduction"] == 2000


def test_qss_uses_nonjoint_threshold_and_phase_range():
    # Synthetic nonjoint threshold 50k, range 25k. At 75k the SSTB is excluded.
    assert _case(status="QSS", sstb=True)["line_39_qbi_deduction"] == 0


def test_a_corrected_source_clears_the_builders_own_form(tmp_path):
    ws = _workspace(tmp_path, records=({"ordinary_dividends": 500},), extra={"qbi_inputs": {"reviewed": True, "trades": {}}})
    (ws / "taxpayer_profile.json").write_text(json.dumps(
        {"filing_status": "MFJ", "tax_year": 2026, "prior_year": {"reit_ptp_loss_carryforward": 0}}))
    law_path, ledger_path, path = (ws / name for name in ("tax_law_2026.json", "parse_ledger.json", "result.json"))
    law = json.loads(law_path.read_text())
    law["tax_year"] = 2026
    law["federal"].update(qbi_threshold={"mfj": 400000, "single": 200000}, qbi_deduction_rate=.2)
    law_path.write_text(json.dumps(law))
    record = json.loads(ledger_path.read_text())["records"][0]
    before = json.loads(path.read_text())

    def build(dividends, *flags):
        record["key_boxes"]["qbi_dividends"] = dividends
        parse_records.write_record(ws, record)
        parse_records.write_ledger(ws)
        code = RB._main(["--workspace", str(ws), *flags])
        return code, json.loads(path.read_text())

    code, built = build(100)
    assert code == 0 and built["form_1040"]["line_13a_qbi_deduction"] == 20
    assert built["form_8995_qbi"]["line_17_qbi_deduction"] == 20
    assert build(100, "--check")[0] == 0
    assert build(0, "--check")[0] == 2
    code, cleared = build(0)
    assert code == 0 and not cleared["form_8995_qbi"] and cleared["form_1040"]["line_13a_qbi_deduction"] == 0
    assert build(0, "--check")[0] == 0
    # A form left behind is refused even where line 13a is right.
    built["form_1040"] = cleared["form_1040"]
    path.write_text(json.dumps(built))
    assert build(0, "--check")[0] == 2
    # A typed form has no such mark, and stays for the filer to settle.
    before["form_8995_qbi"] = {"line_17_qbi_deduction": 20}
    path.write_text(json.dumps(before))
    assert build(0)[0] == 2
