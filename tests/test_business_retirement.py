"""Synthetic employer, solo and SEP plan worksheets through the Schedule SE builder."""

import hashlib

import pytest

from agents.lib.tie_out import LedgerRecord
from tests.test_return_builder import RB, _schedule_c_lines, _schedule_c_workspace


def _source(doc, owner, **boxes):
    return LedgerRecord(doc, f"documents/{doc}.pdf", "W-2" if "wages" in boxes else "statement",
                        "synthetic", owner, tuple(boxes.items()), None,
                        source_sha256=hashlib.sha256(doc.encode()).hexdigest(),
                        source_form={"tax_year": 2026})


@pytest.fixture
def household(tmp_path):
    ws = _schedule_c_workspace(tmp_path)
    result, profile, _, law, _ = RB.load(ws)
    law["tax_year"] = 2026
    # Invented limits so each spouse can independently reach the same ceiling.
    law["federal"]["retirement_401k"] = {"elective_deferral": 10000, "total_annual_limit": 20000}
    result["schedule_c"].update(_schedule_c_lines(48000))
    result["schedule_c"]["activities"].append(
        dict(activity_id="b", person="spouse", line_31_net=8000, se_treatment="regular"))
    inputs = result["schedule_se"]["inputs"]
    inputs["by_owner"]["primary"]["ss_wages"] = 50000
    inputs["by_owner"]["spouse"] = dict(confirmed=True, ss_wages=30000, other_net_profit=0)
    records = [_source("work", "primary", wages=42000, ss_wages=50000, w2_elective_deferrals=8000),
               _source("job", "spouse", wages=20000, ss_wages=30000, w2_elective_deferrals=10000),
               _source("solo", "primary", solo_401k_deferrals=2000, solo_401k_roth_deferrals=0, solo_401k_employer=500),
               _source("solo-review", "primary", plan_deduction_reviewed=2500),
               _source("sep", "spouse", sep_employer=800),
               _source("sep-review", "spouse", plan_deduction_reviewed=800)]
    plans = [dict(person="primary", kind="w2", source="work", plan_id="job", reviewed=True),
             dict(person="spouse", kind="w2", source="job", plan_id="job", reviewed=True),
             dict(person="primary", kind="solo_401k", source="solo", plan_id="solo", reviewed=True,
                  worksheet="solo-review", allocations={"business-a": 2500}),
             dict(person="spouse", kind="sep", source="sep", plan_id="sep", reviewed=True,
                  worksheet="sep-review", allocations={"b": 800})]
    inputs.update(remaining_adjustments=3500,
                  retirement=dict(confirmed=True, other_adjustments=200, plans=plans))

    def build():
        return RB.schedule_c.schedule_se_workpaper(result, profile, records, law, require_other_taxes=True)

    return build, records, plans, inputs


def test_owner_limits_and_trade_deductions(household):
    build, _, _, _ = household
    paper = build()
    assert paper["elective_deferrals_by_owner"] == {"primary": 10000, "spouse": 10000}
    assert paper["retirement_by_trade"] == {"business-a": 2500, "b": 800}
    assert paper["schedule_1_line_16_retirement"] == 3300
    assert paper["line_10_adjustments"] == 3500 + 2825.91 + 565.18


@pytest.mark.parametrize("defect", ["duplicate", "duplicate_source", "doubled", "swapped", "allocation",
                                     "missing", "over", "unreviewed", "omitted", "payroll", "nonfinite"])
def test_unreconciled_plans_refuse(household, defect):
    build, records, plans, inputs = household
    if defect == "duplicate":
        plans.append(plans[-1])
    elif defect == "duplicate_source":
        plans.append(dict(plans[-1], plan_id="another"))
    elif defect == "doubled":
        inputs["remaining_adjustments"] += 3300
    elif defect == "swapped":
        plans[-1]["allocations"] = {"business-a": 800}
    elif defect == "allocation":
        plans[-1]["allocations"] = {"b": 799}
    elif defect == "missing":
        records.pop()
    elif defect == "over":
        records[0] = _source("work", "primary", wages=42000, ss_wages=50000, w2_elective_deferrals=8001)
    elif defect == "unreviewed":
        plans[-1]["reviewed"] = False
    elif defect == "omitted":
        del inputs["retirement"]
    elif defect == "payroll":
        plans[0]["allocations"] = {"business-a": 8000}
    else:
        plans[-1]["allocations"] = {"b": float("nan")}
    with pytest.raises(ValueError):
        build()


def test_adjustments_without_a_plan_must_be_named_as_other(household):
    # A SEP left inside the total would never reach the QBI base.
    build, records, _, inputs = household
    del records[2:]
    inputs["retirement"] = dict(confirmed=True, plans=[])
    with pytest.raises(ValueError, match="excluding lines 15 and 16"):
        build()
    inputs["retirement"]["other_adjustments"] = 200
    with pytest.raises(ValueError, match="retirement.other_adjustments must equal remaining_adjustments"):
        build()
    inputs["retirement"]["other_adjustments"] = 3500
    inputs["health"]["other_adjustments"] = 3500
    assert "retirement_by_trade" not in build()
    inputs["health"]["other_adjustments"] = 0
    inputs.update(remaining_adjustments=0, retirement=dict(confirmed=True, plans=[]))
    assert build()["line_10_adjustments"] == 3391.09


def test_a_partnership_does_not_raise_the_sponsoring_trades_limit(household):
    # The wage limit leaves 145,000 beside 30,000 of pay. Half the SE tax is
    # (145,000 x 12.4% + 145,913 x 2.9%) / 2 = 11,105.74, and 8,000/158,000 of
    # it is the trade's 562.32: 20% of the rest is 1,487.54.
    build, records, plans, inputs = household
    inputs["by_owner"]["spouse"].update(ss_wages=30000, other_net_profit=150000)

    def sep(amount):
        records[-2:] = [_source("sep", "spouse", sep_employer=3000), _source("sep-review", "spouse", plan_deduction_reviewed=amount)]
        plans[-1]["allocations"] = {"b": amount}
        inputs["remaining_adjustments"] = 2500 + 200 + amount

    sep(1488)
    assert build()["retirement_by_trade"]["b"] == 1488
    sep(1489)
    with pytest.raises(ValueError, match="25% limit"):
        build()


def test_roth_solo_deferrals_share_the_limits_and_are_never_deducted(household):
    build, records, plans, inputs = household

    def solo(pre_tax, roth, employer, deduction):
        boxes = {"solo_401k_deferrals": pre_tax, "solo_401k_roth_deferrals": roth, "solo_401k_employer": employer}
        records[2:4] = [_source("solo", "primary", **{key: value for key, value in boxes.items() if value is not None}),
                        _source("solo-review", "primary", plan_deduction_reviewed=deduction)]
        plans[2]["allocations"] = {"business-a": deduction}
        inputs["remaining_adjustments"] = deduction + 800 + 200
        return build

    paper = solo(500, 1500, 7000, 7500)()
    assert paper["retirement_by_trade"]["business-a"] == 7500
    assert paper["elective_deferrals_by_owner"]["primary"] == 10000
    # The 8,000 at work leaves 2,000 for both kinds together.
    with pytest.raises(ValueError, match="elective deferrals exceed"):
        solo(500, 1501, 7000, 7500)()
    with pytest.raises(ValueError, match="Review plan deduction"):
        solo(0, 2000, 0, 2000)()
    # 20% of (40,000 less 2,825.91) is 7,434.82, whatever the Roth part.
    with pytest.raises(ValueError, match="25% limit"):
        solo(0, 2000, 9000, 7437)()
    with pytest.raises(ValueError, match="how much of the solo deferral is Roth"):
        solo(2000, None, 500, 2500)()


@pytest.mark.parametrize("amount,refused", [(1487, False), (1488, True)])
def test_an_employer_deduction_stops_at_the_statutory_share(household, amount, refused):
    # The spouse: 20% of (8,000 less 565.18) is 1,486.96, with a dollar for a
    # worksheet kept in whole dollars.
    build, records, plans, inputs = household
    records[-2:] = [_source("sep", "spouse", sep_employer=3000), _source("sep-review", "spouse", plan_deduction_reviewed=amount)]
    plans[-1]["allocations"] = {"b": amount}
    inputs["remaining_adjustments"] = 2500 + 200 + amount
    if refused:
        with pytest.raises(ValueError, match="25% limit"):
            build()
    else:
        assert build()["retirement_by_trade"]["b"] == amount


def test_a_solo_deferral_is_outside_the_employer_share(household):
    # The primary's 2,000 deferral is no employer contribution. 20% of
    # (40,000 less 2,825.91) is 7,434.82.
    build, records, plans, inputs = household
    records[2:4] = [_source("solo", "primary", solo_401k_deferrals=2000, solo_401k_roth_deferrals=0, solo_401k_employer=9000),
                    _source("solo-review", "primary", plan_deduction_reviewed=9434)]
    plans[2]["allocations"] = {"business-a": 9434}
    inputs["remaining_adjustments"] = 9434 + 800 + 200
    assert build()["retirement_by_trade"]["business-a"] == 9434
    records[3] = _source("solo-review", "primary", plan_deduction_reviewed=9437)
    plans[2]["allocations"] = {"business-a": 9437}
    inputs["remaining_adjustments"] += 3
    with pytest.raises(ValueError, match="25% limit"):
        build()


def test_a_catch_up_at_work_does_not_block_a_sep(household):
    # Only a solo 401(k) deferral shares the limit, and the spouse has none.
    build, records, _, _ = household
    records[1] = _source("job", "spouse", wages=20000, ss_wages=30000, w2_elective_deferrals=13000)
    assert build()["elective_deferrals_by_owner"]["spouse"] == 13000


def test_a_refused_amount_is_never_printed(household):
    build, _, _, inputs = household
    inputs["retirement"]["other_adjustments"] = "Jane Q Sample 4471"
    with pytest.raises(ValueError, match="excluding lines 15 and 16") as caught:
        build()
    assert "4471" not in str(caught.value)


def test_a_simple_plan_is_named_as_unsupported(household):
    build, _, plans, _ = household
    plans[-1]["kind"] = "simple"
    with pytest.raises(ValueError, match="SIMPLE"):
        build()


def test_w2_without_box_one_still_requires_deferral_review(household):
    build, records, _, _ = household
    records.append(_source("additional", "primary", ss_wages=0))
    with pytest.raises(ValueError, match="elective deferrals"):
        build()
