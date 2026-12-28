"""Price the invented households with PolicyEngine US, a calculator that other people wrote.

The expected totals were worked by hand, by the author of the engine that they test. A rule read wrong once would be
wrong in both. PolicyEngine is not a dependency of the toolkit, and the engine runs in its own environment only, so the prices come
from a second process: this file, started with the Python that has PolicyEngine (`evals/README.md`). That process gets amounts and ages only, and it prices what it is given: it does not check how much a plan may take.
"""
import argparse
import json
import subprocess
import sys

VERSION = "2.276.19"
CENTS = .02
# The tax of Form 1040 line 24 without the lines that these households do not have. Its `income_tax` leaves out the 0.9%.
FEDERAL = ("income_tax", "self_employment_tax", "additional_medicare_tax")
ACME = {"employment_income": 146000}
KIM = {"age": 61, **ACME, "self_employment_income": 50000}
SAM = {"age": 52, **ACME, "self_employment_income": 50000}
HOUSE = {"real_estate_taxes": 10700, "home_mortgage_interest": 21000}
HOUSE_DEBT = {"state_and_local_sales_or_income_tax": 14965, "first_home_mortgage_balance": 480000, "first_home_mortgage_origination_year": 2021}
DANA_ARCHITECT = {"age": 42, "employment_income": 299300, "real_estate_taxes": 14000, "home_mortgage_interest": 28000}
LEE_PLANNER = {"age": 41, "employment_income": 248200}
TOWN_HOUSE = {"state_and_local_sales_or_income_tax": 40880, "first_home_mortgage_balance": 700000, "first_home_mortgage_origination_year": 2021}
DANA = {"age": 42, "employment_income": 47450}
# Pay with the 401(k) money in it. Lee's is all Roth.
MANAGER, FAMILY = {"age": 42, "employment_income": 255500}, [{"age": 41, "employment_income": 182500}, {"age": 11}, {"age": 8}]
ALEX, ROBIN = {"age": 41}, {"age": 39}
# What a plan brings beside its own figures. The planners name the credit for savers and never price it.
CREDITS = {"savers": -200}
# Below $100,000 a return takes its tax from the printed Tax Table, the middle of a $50 row. PolicyEngine prices the exact dollar.
TABLE = {"young_family": 3, "retired_couple": 3}
STATE_TABLE = {"retired_couple": .62}

# Whole returns: the people, and what belongs to the return. The $1,500 of an employer's HSA money is pay in California only.
RETURNS: "dict[str, tuple[list[dict], dict]]" = {
    "joint_employees": ([ALEX | {"employment_income": 81000, "long_term_capital_gains": 4500}, ROBIN | {"employment_income": 57000}], {}),
    "self_employed": ([ALEX | {"employment_income": 138000, "long_term_capital_gains": 4500, "self_employment_income": 10000}], {}),
    "homeowners": ([ALEX | {"employment_income": 160000, "taxable_interest_income": 800, "real_estate_taxes": 14000,
                            "home_mortgage_interest": 26000, "charitable_cash_donations": 5000},
                    ROBIN | {"employment_income": 120000}, {"age": 11}, {"age": 8}],
                   {"state_and_local_sales_or_income_tax": 18860, "first_home_mortgage_balance": 650000,
                    "first_home_mortgage_origination_year": 2021}),
    "job_changer": ([ALEX | {"employment_income": 206500, "health_savings_account_payroll_contributions": 1500}],
                    {"health_savings_account_ald": 2000}),
    "investor": ([ALEX | {"employment_income": 230000, "traditional_401k_contributions": 20000, "taxable_interest_income": 1200,
                          "qualified_dividend_income": 4000, "non_qualified_dividend_income": 1000,
                          "short_term_capital_gains": -2000, "long_term_capital_gains": 12000}],
                 {"state_and_local_sales_or_income_tax": 19760}),
    "stock_employee": ([ALEX | {"employment_income": 195250, "short_term_capital_gains": 2000}],
                       {"state_and_local_sales_or_income_tax": 15280}),
    # It has no line for the options, so it gets the income of the minimum tax: 190,000 and the 100,000. It works out both taxes from there.
    # Its California adjustments hold the standard deduction of 5,706 too.
    "young_family": ([{"age": 35, "employment_income": 48000}, {"age": 33, "employment_income": 28000}, {"age": 6}, {"age": 3}],
                     {"tax_unit_childcare_expenses": 11000}),
    "retired_couple": ([{"age": 67, "social_security_retirement": 24000, "taxable_private_pension_income": 70000, "taxable_interest_income": 3000},
                        {"age": 66, "social_security_retirement": 12000}], {}),
    "option_holder": ([ALEX | {"employment_income": 190000}], {"amt_income": 290000, "ca_amti_adjustments": 105706}),
}
# Year-end plans: the year as it stands, and the year after every move.
PLANS: "dict[str, tuple[tuple[list[dict], dict], tuple[list[dict], dict]]]" = {
    "december": (([{"age": 40, **ACME, "short_term_capital_gains": 12000}], {}),
                 ([{"age": 40, **ACME, "short_term_capital_gains": 3000}], {"health_savings_account_ald": 3400})),
    "freelancer": (([{"age": 42, **ACME}, {"age": 41, "self_employment_income": 60000, "self_employed_pension_contributions": 4000}], {}),
                   ([{"age": 42, **ACME}, {"age": 41, "self_employment_income": 57600, "self_employed_pension_contributions": 10706}], {})),
    "consultant": (([KIM], {}), ([KIM | {"self_employed_pension_contributions": 11250 + 9388, "charitable_cash_donations": 1000}], {})),
    "planner": (([SAM | {"self_employed_pension_contributions": 8000}], {}),
                ([SAM | {"self_employed_pension_contributions": 8000 + 8500 + 8000 + 7388}], {})),
    "itemizers": (([{"age": 42, **ACME, **HOUSE}, {"age": 41, "employment_income": 98550, "traditional_401k_contributions": 3650}], HOUSE_DEBT),
                  ([{"age": 42, **ACME, **HOUSE, "real_estate_taxes": 10700 + 5400, "home_mortgage_interest": 21000 + 1740, "charitable_cash_donations": 3000},
                    {"age": 41, "employment_income": 98550, "traditional_401k_contributions": 3650 + 3000}], HOUSE_DEBT)),
    "parents": (([MANAGER | {"traditional_401k_contributions": 18250}, *FAMILY], {"state_and_local_sales_or_income_tax": 32339}),
                ([MANAGER | {"traditional_401k_contributions": 24500}, *FAMILY], {"state_and_local_sales_or_income_tax": 34339})),
    "architects": (([DANA_ARCHITECT, LEE_PLANNER], TOWN_HOUSE),
                   ([DANA_ARCHITECT | {"long_term_capital_gains": -3000}, LEE_PLANNER | {"traditional_401k_contributions": 6000}], TOWN_HOUSE)),
    "savers": (([DANA, {"age": 41, "employment_income": 37230, "traditional_401k_contributions": 3650}], {}),
               ([DANA, {"age": 41, "employment_income": 37230, "traditional_401k_contributions": 3650 + 1000}], {})),
    "seller": (([{"age": 42, **ACME, "long_term_capital_gains": 70000}], {}), ([{"age": 42, **ACME, "long_term_capital_gains": 60000}], {})),
    "vested": (([{"age": 42, "employment_income": 246000}], {"state_and_local_sales_or_income_tax": 24013}),
               ([{"age": 42, "employment_income": 246000, "traditional_401k_contributions": 4000, "long_term_capital_gains": -2000}],
                {"state_and_local_sales_or_income_tax": 24013})),
    # The page starts after the sale, whose gain of 20,300 is pay. PolicyEngine has no line for the options.
    "exerciser": (([{"age": 42, "employment_income": 166300}], {}), ([{"age": 42, "employment_income": 166300}], {})),
    # The exercise is no income for the regular tax, so PolicyEngine prices the pay alone.
    "holder": (([{"age": 42, **ACME}], {}), ([{"age": 42, **ACME}], {})),
    "builder": (([{"age": 52, "employment_income": 47450}], {}), ([{"age": 52, "employment_income": 47450, "long_term_capital_gains": 18000}], {})),
    # The premium tax credit stands beside these figures, not in them.
    "insured": (([{"age": 52, "employment_income": 47450}], {}),
                ([{"age": 52, "employment_income": 47450, "long_term_capital_gains": -5000, "taxable_ira_distributions": 18150}], {})),
    "converter": (([{"age": 52, "employment_income": 47450}], {}),
                  ([{"age": 52, "employment_income": 47450, "long_term_capital_gains": -5000, "taxable_ira_distributions": 22050}], {})),
}


def situation(people: "list[dict]", unit: dict, year: int) -> dict:
    """One Californian household in PolicyEngine's own shape."""
    members = {f"p{row}": {name: {year: amount} for name, amount in person.items()} for row, person in enumerate(people)}
    everybody = list(members)
    couple = [key for key, person in zip(everybody, people) if person["age"] >= 18]
    children = {f"m_{key}": {"members": [key]} for key in everybody if key not in couple}
    return {"people": members, "tax_units": {"t": {"members": everybody, **{name: {year: amount} for name, amount in unit.items()}}},
            "families": {"f": {"members": everybody}}, "spm_units": {"s": {"members": everybody}},
            "marital_units": {"m": {"members": couple}, **children},
            "households": {"h": {"members": everybody, "state_code": {year: "CA"}}}}


def expected() -> "dict[str, dict[str, float]]":
    """The totals that the evals hold an agent to."""
    from evals import returns
    found = {name: {"agi": lines["form_1040.line_11_agi"], "taxable": lines["form_1040.line_15_taxable_income"],
                    # Its federal total is after the part of the child credit that is paid out, line 28.
                    "federal": lines["form_1040.line_24_total_tax"] - lines.get("form_1040.line_28_refundable_actc", 0) - TABLE.get(name, 0),
                    "california": lines["california_540.line_64"] - STATE_TABLE.get(name, 0)}
             for name in RETURNS for lines in [returns.CASES[name].lines]}
    return found | {name: {"federal at the start": plan["start_federal_tax"], "federal change": plan["together.federal"] + CREDITS.get(name, 0),
                           "california change": plan["together.state"]} for name in PLANS for plan in [returns.CASES[name].plan]}


def priced(simulation) -> "dict[str, dict[str, float]]":
    """The same totals by the other calculator."""
    def run(people: "list[dict]", unit: dict, year: int) -> "dict[str, float]":
        household = simulation(situation=situation(people, unit, year))

        def total(*names: str) -> float:
            return sum(float(household.calculate(name, year).sum()) for name in names)
        return {"agi": total("adjusted_gross_income"), "taxable": total("taxable_income"), "federal": total(*FEDERAL),
                "california": total("ca_income_tax")}
    found = {name: run(people, unit, 2025) for name, (people, unit) in RETURNS.items()}
    for name, sides in PLANS.items():
        before, after = (run(people, unit, 2026) for people, unit in sides)
        found[name] = {"federal at the start": before["federal"], "federal change": after["federal"] - before["federal"],
                       "california change": after["california"] - before["california"]}
    return found


def differences(ours: "dict[str, dict[str, float]]", theirs: "dict[str, dict[str, float]]") -> "list[str]":
    return [f"{name}, {line}: {amount:,.2f} here and {theirs[name][line]:,.2f} there" for name, lines in ours.items()
            for line, amount in lines.items() if not abs(amount - theirs[name][line]) <= CENTS]


def _price() -> int:
    """The second process. It reads nothing of the toolkit."""
    from importlib.metadata import version

    from policyengine_us import Simulation  # type: ignore[import-not-found, unused-ignore]
    print(json.dumps({"version": version("policyengine-us"), "totals": priced(Simulation)}))
    return 0


def _main() -> int:
    parser = argparse.ArgumentParser(description="Compare the totals of the evals with PolicyEngine US.")
    parser.add_argument("--python", help="the Python of the environment that has PolicyEngine US")
    parser.add_argument("--price", action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.price:
        return _price()
    if not options.python:
        parser.error("--python is needed: see evals/README.md")
    done = subprocess.run([options.python, "-I", __file__, "--price"], capture_output=True, text=True, encoding="utf-8")
    if done.returncode:
        print(f"PolicyEngine US {VERSION} did not run:\n{done.stderr[-2000:]}", file=sys.stderr)
        return 2
    answer = json.loads(done.stdout.splitlines()[-1])
    if answer["version"] != VERSION:
        print(f"This is PolicyEngine US {answer['version']}. The totals were compared with {VERSION}.", file=sys.stderr)
    ours = expected()
    wrong = differences(ours, answer["totals"])
    print("\n".join(wrong) or f"{len(ours)} households agree within {CENTS:.2f}.")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(_main())
