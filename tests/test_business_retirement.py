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
               _source("solo", "primary", solo_401k_deferrals=2000, solo_401k_employer=500),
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


def test_w2_without_box_one_still_requires_deferral_review(household):
    build, records, _, _ = household
    records.append(_source("additional", "primary", ss_wages=0))
    with pytest.raises(ValueError, match="elective deferrals"):
        build()
