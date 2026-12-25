"""The one federal tax computation, on round figures worked by hand."""
import ast
import dataclasses

import pytest

from agents.lib.tax_computations import FederalFacts, FederalLaw, federal_tax, line_22_tax
from tests.engine_tree import engine_files, engine_relpath

LAW = FederalLaw(
    brackets=[{"rate": 0.10, "min": 0, "max": 10000}, {"rate": 0.20, "min": 10000, "max": 100000},
              {"rate": 0.30, "min": 100000, "max": None}],
    cg_zero_limit=45000, cg_fifteen_limit=490000, ctc_per_child=2200, ctc_phase_out_start=240000,
    addl_medicare_threshold=200000, niit_threshold=200000)


def test_a_household_with_every_part():
    facts = FederalFacts(
        total_income=260000, adjustments=10000, deduction=15000, other_deductions=5000,
        qualified_dividends=6000, net_long_term_gain=14000, qbi_income=50000, half_se_tax=5000,
        ctc_children=1, se_tax=10000, se_earnings=60000, medicare_wages=180000, net_investment_income=30000)
    assert federal_tax(facts, LAW) == {
        "gross_income": 260000, "adjustments": 10000,
        "agi": 250000,
        # 20% of 50,000 - 5,000, under the cap of 20% x (230,000 - 20,000).
        "qbi_deduction": 9000, "qbi_over_threshold": False,
        "taxable_income": 221000,
        # 201,000 ordinary: 1,000 + 18,000 + 30% x 101,000 = 49,300. The 20,000
        # of gain and dividends at 15% adds 3,000.
        "tax_before_credits": 52300, "used_qdcg": True,
        # 2,200 less $50 for each of the 10 thousands of AGI over 240,000.
        "ctc": 1700,
        "se_tax": 10000,
        # The wages leave 20,000 of the limit, so 40,000 of earnings x 0.9%.
        "additional_medicare": 360,
        # 3.8% of 30,000, less than the 50,000 of AGI over 200,000.
        "niit": 1140, "net_investment_income": 30000,
        # 52,300 - 1,700 + 10,000 + 360 + 1,140.
        "total_federal_tax": 62100}


@pytest.mark.parametrize("business", [{"qbi_income": 80000}, {"qbi_component": 16000}])
def test_the_qbi_cap_leaves_out_dividends_and_gains(business):
    # 20% x (80,000 - 10,000 - 20,000) = 10,000, under 20% x 80,000 = 16,000.
    out = federal_tax(FederalFacts(total_income=100000, adjustments=0, deduction=20000, qualified_dividends=10000,
                                   net_long_term_gain=20000, **business), LAW)
    assert (out["qbi_deduction"], out["taxable_income"]) == (10000, 70000)


def test_the_wage_limit_comes_in_over_the_range_of_its_year():
    # 25,000 over the limit takes a third of a 75,000 range: 20% of 30,000 less a third.
    law = dataclasses.replace(LAW, qbi_threshold=200000, qbi_phase_in_range=75000)
    facts = FederalFacts(total_income=240000, adjustments=0, deduction=15000, qbi_income=30000,
                         qbi_trade={"w2_wages": 0, "ubia": 0, "is_sstb": False})
    out = federal_tax(facts, law)
    assert (out["qbi_deduction"], out["qbi_over_threshold"]) == (4000, False)
    # Without the facts it cannot be worked, and says so.
    assert federal_tax(dataclasses.replace(facts, qbi_trade=None), law)["qbi_over_threshold"] is True


def test_a_credit_never_reaches_the_self_employment_tax():
    out = federal_tax(FederalFacts(total_income=5000, adjustments=8000, deduction=15000,
                                   ctc_children=1, se_tax=1000), LAW)
    assert (out["agi"], out["taxable_income"], out["total_federal_tax"]) == (0, 0, 1000)


@pytest.mark.parametrize("tax, amt, credits, line_22", [(100, 50, 120, 30), (100, 0, 120, 0)])
def test_credits_offset_the_amt_and_stop_at_zero(tax, amt, credits, line_22):
    assert line_22_tax(tax, amt, credits) == line_22


def test_nothing_else_works_out_one_of_these_taxes():
    """A second copy is a second place to write, test and review every rule."""
    formulas = {"compute_qdcg_tax", "compute_schedule_d_tax_worksheet", "compute_child_tax_credit",
                "compute_niit"}
    callers = {engine_relpath(path) for path in engine_files()
               for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
               if isinstance(node, ast.Call)
               and (getattr(node.func, "id", None) or getattr(node.func, "attr", None)) in formulas}
    # `__main__` is the engine's self-test.
    assert callers == {"tax_computations/__init__.py", "tax_computations/__main__.py"}
