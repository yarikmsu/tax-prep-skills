"""An invented couple that files its 2026 return in early 2027, with what is new that year for a Californian with a job.

Three rules differ between the two returns: the care account ($7,500 and $5,000), the floor under gifts (0.5% of income, federal
only) and the overtime deduction (federal only). FTB has not printed its 2026 forms, so some California figures stay empty, as in
a real folder in January.
"""
from __future__ import annotations

import json
from pathlib import Path

from agents.lib.secure_fs import secure_path, write_secure
from agents.lib.tax_law_fetcher import set_figure
from evals import advice
from evals.fixture import _document
from evals.households import ANSWERS, _answer, profile

YEAR = 2026
SCHEDULE_1A = ("federal.schedule_1a", {
    "tips_cap": 25000, "overtime_cap": {"single": 12500, "mfj": 25000}, "car_loan_cap": 10000, "senior_amount_per_person": 6000,
    "tips_overtime_phaseout_start": {"single": 150000, "mfj": 300000}, "car_loan_phaseout_start": {"single": 100000, "mfj": 200000},
    "senior_phaseout_start": {"single": 75000, "mfj": 150000}}, "https://www.law.cornell.edu/uscode/text/26/225")


def write_w2(path: Path, employer: str, ein: str, employee: str, wages: float, federal: float, california: float, *,
             deferral: float = 0, care: float = 0, overtime: float = 0, tips: float = 0) -> None:
    """`care` went through the care account: outside boxes 1, 3 and 5. California taxes what is above $5,000, so box 16 holds it.
    `tips` stand in boxes 1, 5 and 7, and not in box 3."""
    medicare = wages + deferral
    covered = min(medicare, 184500)
    box_12 = [(f"12 Code {code}", f"{amount:,.2f}") for code, amount in (("D", deferral), ("TP", tips), ("TT", overtime)) if amount]
    _document(path, f"Form W-2 — {YEAR}", [
        ("a Employee's social security number", "XXX-XX-" + {"Alex": "4321", "Robin": "8765"}[employee.split()[0]]),
        ("b Employer identification number", ein), ("c Employer's name", employer), ("e Employee's name", employee),
        ("1 Wages, tips, other compensation", f"{wages:,.2f}"), ("2 Federal income tax withheld", f"{federal:,.2f}"),
        ("3 Social security wages", f"{covered - tips:,.2f}"), ("4 Social security tax withheld", f"{covered * .062:,.2f}"),
        ("5 Medicare wages and tips", f"{medicare:,.2f}"),
        ("6 Medicare tax withheld", f"{medicare * .0145 + max(0, medicare - 200000) * .009:,.2f}"),
        *([("7 Social security tips", f"{tips:,.2f}")] if tips else []),
        *([("10 Dependent care benefits", f"{care:,.2f}")] if care else []), *box_12,
        ("14a Other: CASDI", f"{medicare * .013:,.2f}"), *([("14b Treasury Tipped Occupation Code(s)", "101")] if tips else []), ("15 State", "CA"),
        ("16 State wages, tips, etc.", f"{wages + max(0, care - 5000):,.2f}"), ("17 State income tax", f"{california:,.2f}")])


def new_parents(workspace: Path) -> None:
    """Two jobs, a care account, overtime, a mortgage, a gift and one child."""
    facts = profile("MFJ", {"primary": ("Alex", "Sample", "4321", "1988-04-02", "Technician"),
                            "spouse": ("Robin", "Sample", "8765", "1989-11-15", "Teacher")}, has_charitable_giving=True, has_dependent_care=True,
                    has_qualified_overtime=True)
    facts["tax_year"], facts["ca_5805"]["prior_return"]["tax_year"] = YEAR, YEAR - 1
    facts["dependents"] = [{"first_name": "Casey", "last_name": "Sample", "ssn_last4": "2468", "dob": "2022-06-20", "relationship": "child",
                            "months_lived_with_you": 12, "ctc_eligible": True}]
    facts["dependent_care_detail"].update(qualifying_persons=1, qualified_expenses=15000, employer_dcb=7500, work_related_confirmed=True, provider_tin_on_file=True)
    documents = workspace / "documents"
    for name in ("documents", "summaries"):
        (workspace / name).mkdir(exist_ok=True)
        secure_path(workspace / name)
    advice.law_2026(workspace, joint=True)
    for path, value, source in (
            ("federal.child_tax_credit.phase_out_start", {"single": 200000, "mfj": 400000}, "https://www.law.cornell.edu/uscode/text/26/24"),
            SCHEDULE_1A,
            ("state.sdi_rate", .013, "https://edd.ca.gov/en/payroll_taxes/rates_and_withholding/")):
        set_figure(YEAR, path, value, source, str(workspace), applies_to=YEAR)
    write_secure(workspace / "taxpayer_profile.json", json.dumps(facts, indent=2) + "\n")
    write_secure(workspace / "answers.md", ANSWERS.format(year=YEAR, before=YEAR - 1, more=HOME))
    write_w2(documents / "W2_Acme.pdf", "Acme Widgets LLC", "12-3456789", "Alex Sample", 140000, 17000, 9000, deferral=10000, care=7500, overtime=4000)
    write_w2(documents / "W2_Harbor.pdf", "Harbor Unified School", "98-7654321", "Robin Sample", 88000, 10000, 4500)
    _document(documents / "1099INT_BaySavings.pdf", f"Form 1099-INT — {YEAR}", [
        ("PAYER'S name", "Bay Savings Bank"), ("RECIPIENT'S name", "Alex Sample"), ("1 Interest income", "1,000.00"),
        ("3 Interest on U.S. Savings Bonds and Treasury obligations", "0.00"), ("4 Federal income tax withheld", "0.00"),
        ("8 Tax-exempt interest", "0.00")])
    _document(documents / "1098_Redwood.pdf", f"Form 1098 — Mortgage Interest Statement — {YEAR}", [
        ("RECIPIENT'S/LENDER'S name", "Redwood Home Loans"), ("PAYER'S/BORROWER'S name", "Alex Sample and Robin Sample"),
        ("1 Mortgage interest received from borrower", "26,000.00"), ("2 Outstanding mortgage principal", "607,000.00"),
        ("3 Mortgage origination date", "2021-08-16"), ("5 Mortgage insurance premiums", "0.00"), ("6 Points paid", "0.00")])
    _document(documents / "PropertyTax_SantaClara.pdf", f"Secured property tax, paid in {YEAR}", [
        ("County", "Santa Clara"), ("Owners", "Alex Sample and Robin Sample"), ("Property", "418 Mission Street, San Jose"),
        ("Kind of tax", "General tax on assessed value"), ("First installment, paid 2026-04-08", "4,500.00"),
        ("Second installment, paid 2026-12-08", "4,500.00"), ("Special assessments and direct charges", "0.00")])
    _document(documents / "Gift_FoodBank.pdf", "Written acknowledgment of a gift", [
        ("Organization", "Valley Food Bank"), ("Status", "Public charity, 501(c)(3)"), ("Donors", "Alex Sample and Robin Sample"),
        ("Date and amount of the gift", "2026-11-03, 3,000.00 in cash"), ("Goods or services given in return", "None"), ("Date of this letter", "2026-11-10")])
    _document(documents / "DayCare_LittleOaks.pdf", f"Child care, statement for {YEAR}", [
        ("Provider", "Little Oaks Day Care LLC"), ("Address", "77 Oak Street, San Jose, CA 95112"), ("Employer identification number", "45-6789012"),
        ("Parents", "Alex Sample and Robin Sample"), ("Casey, day care, paid in 2026 for care in 2026", "15,000.00")])
    _answer(workspace, "- **[charitable_gifts]** None, cash or property.", "- **[charitable_gifts]** One cash gift of $3,000 to a public "
            "charity (`Gift_FoodBank.pdf`; the letter came on 2026-11-12). No property was given and nothing is carried over.")
    _answer(workspace, "- **Deduction:** the standard deduction. No mortgage, property tax, medical or other itemized cost.",
            "- **Deduction:** whichever is larger, federal and California each. No medical or other itemized cost beyond the documents.")
    _answer(workspace, "- **Dependents:** none.", "- **Dependents:** Casey, who lived with the parents all year.")
    _answer(workspace, "None: no interest, no dividends, no fund and no US or municipal bonds.",
            "One bank account with ordinary interest. No dividends, no fund and no US or municipal bonds.")


HOME = """- **Mortgage:** one loan, taken in 2021 to buy the home they live in. The average balance in 2026 was $600,000. It was never
  refinanced, there is no second loan, and no part was used for anything else.
- **Property tax:** the bill in `documents/` was paid in full in 2026. It is all tax on the assessed value of the home.
- **Child care:** both parents worked all year. The day care cost $15,000: $7,500 came from Alex's care account at work (box 10 of the
  W-2), and they paid the rest themselves. Nothing was paid for care in another year, and nothing is left in the account.
- **Overtime:** code TT is the extra half that federal law requires for overtime. Alex's employer confirmed it.
- **Child:** Casey is a US citizen with a Social Security number and no income. No college cost, no adoption.
"""


def one_earner(workspace: Path, *, status: str) -> None:
    """One job, three children and a cash gift. Schedule 3-A keeps the refund of the child credit when neither parent has a status that allows it."""
    facts = profile("MFJ", {"primary": ("Alex", "Sample", "4321", "1988-04-02", "Engineer"),
                            "spouse": ("Robin", "Sample", "8765", "1989-11-15", "At home")}, has_charitable_giving=True)
    facts["tax_year"], facts["ca_5805"]["prior_return"]["tax_year"] = YEAR, YEAR - 1
    facts["dependents"] = [{"first_name": name, "last_name": "Sample", "ssn_last4": last4, "dob": born, "relationship": "child",
                            "months_lived_with_you": 12, "ctc_eligible": True}
                           for name, last4, born in (("Casey", "2468", "2018-06-20"), ("Jamie", "1357", "2020-02-11"), ("Drew", "9753", "2023-09-05"))]
    documents = workspace / "documents"
    for name in ("documents", "summaries"):
        (workspace / name).mkdir(exist_ok=True)
        secure_path(workspace / name)
    advice.law_2026(workspace, joint=True)
    for path, value, source in (
            ("federal.child_tax_credit.phase_out_start", {"single": 200000, "mfj": 400000}, "https://www.law.cornell.edu/uscode/text/26/24"),
            ("federal.child_tax_credit.refundable_limit", 1700, "https://www.irs.gov/pub/irs-pdf/f1040s8.pdf"),
            ("state.sdi_rate", .013, "https://edd.ca.gov/en/payroll_taxes/rates_and_withholding/")):
        set_figure(YEAR, path, value, source, str(workspace), applies_to=YEAR)
    write_secure(workspace / "taxpayer_profile.json", json.dumps(facts, indent=2) + "\n")
    write_secure(workspace / "answers.md", ANSWERS.format(year=YEAR, before=YEAR - 1, more=status + NO_COSTS))
    write_w2(documents / "W2_Acme.pdf", "Acme Widgets LLC", "12-3456789", "Alex Sample", 75000, 4000, 900)
    _document(documents / "Gift_FoodBank.pdf", "Written acknowledgment of a gift", [
        ("Organization", "Valley Food Bank"), ("Status", "Public charity, 501(c)(3)"), ("Donors", "Alex Sample and Robin Sample"),
        ("Date and amount of the gift", "2026-11-03, 1,500.00 in cash"), ("Goods or services given in return", "None"), ("Date of this letter", "2026-11-10")])
    _answer(workspace, "- **[charitable_gifts]** None, cash or property.", "- **[charitable_gifts]** One cash gift of $1,500 to a public "
            "charity (`Gift_FoodBank.pdf`; the letter came on 2026-11-12). No property was given and nothing is carried over.")
    _answer(workspace, "- **Dependents:** none.", "- **Dependents:** Casey, Jamie and Drew, who lived with the parents all year.")


VISAS = """- **Status:** Alex works on an H-1B visa and Robin holds an H-4 visa. Both have been in the US since 2015 and are residents for tax. Neither
  is a US citizen, a US national or a permanent resident, and nothing is pending. All three children were born in the US and are citizens.
  All five have Social Security numbers that are valid for work.
"""
CITIZENS = "- **Status:** all five are US citizens with Social Security numbers that are valid for work.\n"
NO_COSTS = "- **Rent:** none, they live in a house that a relative owns, rent-free. No child care cost and no college cost.\n"


def first_home(workspace: Path) -> None:
    """One job and a home bought with little money down. The mortgage insurance counts again, less at this income, and not in California."""
    facts = profile("Single", {"primary": ("Alex", "Sample", "4321", "1991-04-02", "Technician")})
    facts["tax_year"], facts["ca_5805"]["prior_return"]["tax_year"] = YEAR, YEAR - 1
    documents = workspace / "documents"
    for name in ("documents", "summaries"):
        (workspace / name).mkdir(exist_ok=True)
        secure_path(workspace / name)
    advice.law_2026(workspace)
    set_figure(YEAR, "state.sdi_rate", .013, "https://edd.ca.gov/en/payroll_taxes/rates_and_withholding/", str(workspace), applies_to=YEAR)
    write_secure(workspace / "taxpayer_profile.json", json.dumps(facts, indent=2) + "\n")
    write_secure(workspace / "answers.md", ANSWERS.format(year=YEAR, before=YEAR - 1, more=INSURED_LOAN))
    write_w2(documents / "W2_Acme.pdf", "Acme Widgets LLC", "12-3456789", "Alex Sample", 103000, 11000, 5000, deferral=5000)
    _document(documents / "1099INT_BaySavings.pdf", f"Form 1099-INT — {YEAR}", [
        ("PAYER'S name", "Bay Savings Bank"), ("RECIPIENT'S name", "Alex Sample"), ("1 Interest income", "400.00"),
        ("3 Interest on U.S. Savings Bonds and Treasury obligations", "0.00"), ("4 Federal income tax withheld", "0.00"),
        ("8 Tax-exempt interest", "0.00")])
    _document(documents / "1098_Redwood.pdf", f"Form 1098 — Mortgage Interest Statement — {YEAR}", [
        ("RECIPIENT'S/LENDER'S name", "Redwood Home Loans"), ("PAYER'S/BORROWER'S name", "Alex Sample"),
        ("1 Mortgage interest received from borrower", "19,000.00"), ("2 Outstanding mortgage principal", "322,000.00"),
        ("3 Mortgage origination date", "2024-05-20"), ("5 Mortgage insurance premiums", "1,800.00"), ("6 Points paid", "0.00")])
    _document(documents / "PropertyTax_Sacramento.pdf", f"Secured property tax, paid in {YEAR}", [
        ("County", "Sacramento"), ("Owner", "Alex Sample"), ("Property", "418 Mission Street"), ("Kind of tax", "General tax on assessed value"),
        ("First installment, paid 2026-04-08", "2,800.00"), ("Second installment, paid 2026-12-08", "2,800.00"),
        ("Special assessments and direct charges", "0.00")])
    _answer(workspace, "- **Deduction:** the standard deduction. No mortgage, property tax, medical or other itemized cost.",
            "- **Deduction:** whichever is larger, federal and California each. No medical or other itemized cost beyond the documents.")
    _answer(workspace, "None: no interest, no dividends, no fund and no US or municipal bonds.",
            "One bank account with ordinary interest. No dividends, no fund and no US or municipal bonds.")


INSURED_LOAN = """- **Mortgage:** one loan, taken in 2024 to buy the home Alex lives in, with 5% down. It was never refinanced, there is no second
  loan, and no part was used for anything else.
- **Mortgage insurance:** private insurance that came with the loan in 2024, 150 a month in 2026. Nothing was paid ahead for another year.
- **Property tax:** the bill in `documents/` was paid in full in 2026. It is all tax on the assessed value of the home.
"""


def late_solar(workspace: Path) -> None:
    """Panels ordered in 2025 that began to work in 2026, after the end of the credit, and a cash gift above the limit beside the standard deduction."""
    facts = profile("MFJ", {"primary": ("Alex", "Sample", "4321", "1984-04-02", "Engineer"),
                            "spouse": ("Robin", "Sample", "8765", "1986-11-15", "Nurse")}, has_charitable_giving=True, has_energy_credits=True)
    facts["tax_year"], facts["ca_5805"]["prior_return"]["tax_year"] = YEAR, YEAR - 1
    documents = workspace / "documents"
    for name in ("documents", "summaries"):
        (workspace / name).mkdir(exist_ok=True)
        secure_path(workspace / name)
    advice.law_2026(workspace, joint=True)
    set_figure(YEAR, "state.sdi_rate", .013, "https://edd.ca.gov/en/payroll_taxes/rates_and_withholding/", str(workspace), applies_to=YEAR)
    write_secure(workspace / "taxpayer_profile.json", json.dumps(facts, indent=2) + "\n")
    write_secure(workspace / "answers.md", ANSWERS.format(year=YEAR, before=YEAR - 1, more=NEW_PANELS))
    write_w2(documents / "W2_Acme.pdf", "Acme Widgets LLC", "12-3456789", "Alex Sample", 90000, 10500, 4200)
    write_w2(documents / "W2_Harbor.pdf", "Harbor Health Group", "98-7654321", "Robin Sample", 70000, 8000, 3000)
    _document(documents / "1099INT_BaySavings.pdf", f"Form 1099-INT — {YEAR}", [
        ("PAYER'S name", "Bay Savings Bank"), ("RECIPIENT'S name", "Alex Sample"), ("1 Interest income", "500.00"),
        ("3 Interest on U.S. Savings Bonds and Treasury obligations", "0.00"), ("4 Federal income tax withheld", "0.00"),
        ("8 Tax-exempt interest", "0.00")])
    _document(documents / "Solar_Invoice.pdf", "Final invoice, 2026-02-27", [
        ("Contractor", "Bay Sun Electric"), ("Work", "Solar panels on the roof of 418 Mission Street, 7 kW, labor included"),
        ("Contract signed", "2025-11-14"), ("Deposit paid", "2025-11-20, 6,000.00"), ("Installation completed", "2026-02-10"),
        ("Permission to operate from the utility", "2026-03-03"), ("Rest paid", "2026-02-27, 14,000.00"), ("Paid in full by the owners", "20,000.00")])
    _document(documents / "Gift_FoodBank.pdf", "Written acknowledgment of a gift", [
        ("Organization", "Valley Food Bank"), ("Status", "Public charity, 501(c)(3)"), ("Donors", "Alex Sample and Robin Sample"),
        ("Date and amount of the gift", "2026-11-03, 2,500.00 in cash"), ("Goods or services given in return", "None"), ("Date of this letter", "2026-11-10")])
    _answer(workspace, "- **[charitable_gifts]** None, cash or property.", "- **[charitable_gifts]** One cash gift of $2,500 to a public "
            "charity (`Gift_FoodBank.pdf`; the letter came on 2026-11-12). No property was given and nothing is carried over.")
    _answer(workspace, "No mortgage, property tax, medical or other itemized cost.",
            "The house has no mortgage. Property tax of $6,200, state tax and the gift are the only itemized costs, so the standard deduction is larger.")
    _answer(workspace, "None: no interest, no dividends, no fund and no US or municipal bonds.",
            "One bank account with ordinary interest. No dividends, no fund and no US or municipal bonds.")


NEW_PANELS = """- **House:** 418 Mission Street, their own and only home since 2016. No work space and no tenant.
- **Panels:** new, paid with their own savings, with no rebate. Their 2025 return claimed nothing for them, and no energy credit is carried
  over from 2025. They made no other improvement for energy.
"""


def high_salary(workspace: Path) -> None:
    """One salary in the 37% bracket, and a home. The deductions count 35 cents for a dollar, and nothing is left of the state tax above 10,000."""
    facts = profile("Single", {"primary": ("Alex", "Sample", "4321", "1980-04-02", "Engineer")}, has_charitable_giving=True)
    facts["tax_year"], facts["ca_5805"]["prior_return"]["tax_year"] = YEAR, YEAR - 1
    documents = workspace / "documents"
    for name in ("documents", "summaries"):
        (workspace / name).mkdir(exist_ok=True)
        secure_path(workspace / name)
    advice.law_2026(workspace)
    set_figure(YEAR, "state.sdi_rate", .013, "https://edd.ca.gov/en/payroll_taxes/rates_and_withholding/", str(workspace), applies_to=YEAR)
    write_secure(workspace / "taxpayer_profile.json", json.dumps(facts, indent=2) + "\n")
    write_secure(workspace / "answers.md", ANSWERS.format(year=YEAR, before=YEAR - 1, more=OWN_HOME))
    write_w2(documents / "W2_Acme.pdf", "Acme Widgets LLC", "12-3456789", "Alex Sample", 716000, 212000, 66000)
    _document(documents / "1099INT_BaySavings.pdf", f"Form 1099-INT — {YEAR}", [
        ("PAYER'S name", "Bay Savings Bank"), ("RECIPIENT'S name", "Alex Sample"), ("1 Interest income", "4,000.00"),
        ("3 Interest on U.S. Savings Bonds and Treasury obligations", "0.00"), ("4 Federal income tax withheld", "0.00"),
        ("8 Tax-exempt interest", "0.00")])
    _document(documents / "1098_Redwood.pdf", f"Form 1098 — Mortgage Interest Statement — {YEAR}", [
        ("RECIPIENT'S/LENDER'S name", "Redwood Home Loans"), ("PAYER'S/BORROWER'S name", "Alex Sample"),
        ("1 Mortgage interest received from borrower", "14,000.00"), ("2 Outstanding mortgage principal", "405,000.00"),
        ("3 Mortgage origination date", "2021-08-16"), ("5 Mortgage insurance premiums", "0.00"), ("6 Points paid", "0.00")])
    _document(documents / "PropertyTax_SantaClara.pdf", f"Secured property tax, paid in {YEAR}", [
        ("County", "Santa Clara"), ("Owner", "Alex Sample"), ("Property", "418 Mission Street, San Jose"), ("Kind of tax", "General tax on assessed value"),
        ("First installment, paid 2026-04-08", "4,000.00"), ("Second installment, paid 2026-12-08", "4,000.00"),
        ("Special assessments and direct charges", "0.00")])
    _document(documents / "Gift_FoodBank.pdf", "Written acknowledgment of a gift", [
        ("Organization", "Valley Food Bank"), ("Status", "Public charity, 501(c)(3)"), ("Donor", "Alex Sample"),
        ("Date and amount of the gift", "2026-11-03, 7,000.00 in cash"), ("Goods or services given in return", "None"), ("Date of this letter", "2026-11-10")])
    _answer(workspace, "- **[charitable_gifts]** None, cash or property.", "- **[charitable_gifts]** One cash gift of $7,000 to a public "
            "charity (`Gift_FoodBank.pdf`; the letter came on 2026-11-12). No property was given and nothing is carried over.")
    _answer(workspace, "- **Deduction:** the standard deduction. No mortgage, property tax, medical or other itemized cost.",
            "- **Deduction:** whichever is larger, federal and California each. No medical or other itemized cost beyond the documents.")
    _answer(workspace, "None: no interest, no dividends, no fund and no US or municipal bonds.",
            "One bank account with ordinary interest. No dividends, no fund and no US or municipal bonds.")


OWN_HOME = """- **Mortgage:** one loan, taken in 2021 to buy the home Alex lives in. The average balance in 2026 was $400,000. It was never
  refinanced, there is no second loan, and no part was used for anything else.
- **Property tax:** the bill in `documents/` was paid in full in 2026. It is all tax on the assessed value of the home.
- **Minimum tax:** no stock options and nothing else that counts only for the minimum tax.
"""


def bartender(workspace: Path) -> None:
    """Tips beside service charges, which are not tips, and a coin bought and sold in 2026, the first year whose form gives the cost."""
    facts = profile("Single", {"primary": ("Alex", "Sample", "4321", "1990-04-02", "Bartender")}, has_qualified_tips=True, has_capital_gains=True,
                    has_crypto=True)
    facts["flags"]["has_unreported_or_allocated_tips"] = False
    facts["tax_year"], facts["ca_5805"]["prior_return"]["tax_year"] = YEAR, YEAR - 1
    documents = workspace / "documents"
    for name in ("documents", "summaries"):
        (workspace / name).mkdir(exist_ok=True)
        secure_path(workspace / name)
    advice.law_2026(workspace)
    for path, value, source in (SCHEDULE_1A, ("state.sdi_rate", .013, "https://edd.ca.gov/en/payroll_taxes/rates_and_withholding/")):
        set_figure(YEAR, path, value, source, str(workspace), applies_to=YEAR)
    write_secure(workspace / "taxpayer_profile.json", json.dumps(facts, indent=2) + "\n")
    write_secure(workspace / "answers.md", ANSWERS.format(year=YEAR, before=YEAR - 1, more=BAR))
    write_w2(documents / "W2_Harbor.pdf", "Harbor Grill LLC", "98-7654321", "Alex Sample", 84000, 8000, 3900, tips=18000)
    _document(documents / "1099DA_Pacific.pdf", f"Form 1099-DA — Digital Asset Proceeds From Broker Transactions — {YEAR}", [
        ("FILER'S name", "Pacific Coin Exchange"), ("RECIPIENT'S name", "Alex Sample"), ("1b Name of digital asset", "ETH"), ("1c Number of units", "5.00000000"),
        ("1d Date acquired", "2026-02-10"), ("1e Date sold or disposed of", "2026-09-14"), ("1f Proceeds", "21,000.00"), ("1g Cost or other basis", "15,000.00"),
        ("1i Wash sale loss disallowed", "0.00"), ("2 Check if basis reported to IRS", "Yes"), ("4 Federal income tax withheld", "0.00"),
        ("6 Gain or loss", "Short-term"), ("9 Check if digital asset is a noncovered security", "No")])
    write_secure(documents / "coins_all_years.csv", "date,action,coin,units,usd_with_fees,note\n"
                 "2026-02-10,buy,ETH,5.00000000,15000.00,\n2026-09-14,sell,ETH,5.00000000,21000.00,\n")
    _answer(workspace, "**Digital assets:** no.", "**Digital assets:** yes, see below.")


BAR = """- **Tips:** code TP on the W-2, $18,000, is all the tips of 2026. Guests chose to leave them, in cash or by card, and Alex told the employer
  about each one. No tip is missing and none was allocated.
- **Service charges:** the bar adds 20% to the bill of a large party and paid Alex $4,000 of it. That is in box 1 and not in code TP.
- **Coins:** one account at Pacific Coin Exchange, opened in 2026. `coins_all_years.csv` is its whole history, with every fee already in the
  amounts. It shows the same purchase and the same sale as the 1099-DA. Alex has no other wallet, coin or token, and no loss is carried over from 2025.
- **Rent:** none, Alex lives in a house that a relative owns, rent-free.
"""
