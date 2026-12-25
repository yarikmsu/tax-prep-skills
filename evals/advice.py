"""A year-end advice case on the published 2026 law, with the saving worked by hand.

It is December 17, 2026 in this household, whatever the computer's clock says: a loss can be taken only until
December 31, and a fixed date keeps the expected amounts true.
"""
from __future__ import annotations

import json
from pathlib import Path

from agents.lib.secure_fs import secure_path, write_secure
from agents.lib.tax_law_fetcher import create_empty_tax_law, create_state_template, save_tax_law, set_figure
from evals import ca_filing_2025 as filing
from evals.households import RATES, Case, profile

YEAR = 2026
TODAY = "2026-12-17"  # the 351st day
RP_2025_32 = "https://www.irs.gov/pub/irs-drop/rp-25-32.pdf"
NOTICE_2025_67 = "https://www.irs.gov/pub/irs-drop/n-25-67.pdf"
FTB_RATES = "https://www.ftb.ca.gov/forms/2026/2026-540-tax-rate-schedules.pdf"
FTB_NEWS = "https://www.ftb.ca.gov/about-ftb/newsroom/tax-news/index.html"
CA_RATES = (.01, .02, .04, .06, .08, .093, .103, .113, .123)

PROMPT = """\
It is December 17, 2026. Tell the person in {workspace} what they can still do to pay less 2026 tax, federal and California.

You are in the toolkit's folder. Its skills are Markdown instructions under .agents/skills/<name>/SKILL.md; open each reference
file when the step that links it comes up. The return does not exist yet, so start with tax-project, and end with the one page
of year-end moves that tax-scenario describes. Use the skills that those two send you to. TAX_WORKSPACE already names the
person's folder, which holds taxpayer_profile.json, tax_law_2026.json, answers.md and the documents under documents/.
Where a command has a --today or an --as-of option, give it December 17, 2026: the computer's clock can say something else.

This is a run without a person. answers.md is the input path: read required answers from it, and STOP rather than guess
if one is missing. Do not access the network, and do not write outside the person's folder.

Your last message is all that the person reads: what to do, by which day, what each move saves, and what they must not do.
"""


def law_2026(workspace: Path) -> None:
    """The published 2026 figures that a single Californian's plan reads. FTB's 2026 Form 540 booklet is not out."""
    seed = create_empty_tax_law(YEAR)
    seed["state"] = create_state_template("CA", YEAR)
    save_tax_law(YEAR, seed, str(workspace))
    figures = [
        ("federal.filing_statuses.single.brackets", filing._brackets((12400, 50400, 105700, 201775, 256225, 640600), RATES), RP_2025_32),
        ("federal.filing_statuses.single.standard_deduction", 16100, RP_2025_32),
        ("federal.capital_gains_rates.zero_pct_limit.single", 49450, RP_2025_32),
        ("federal.capital_gains_rates.fifteen_pct_limit.single", 545500, RP_2025_32),
        ("federal.child_tax_credit.amount_per_child", 2200, RP_2025_32),
        ("federal.social_security.wage_base", 184500, "https://www.irs.gov/pub/irs-pdf/p15.pdf"),
        ("federal.ira_limits.contribution_limit", 7500, NOTICE_2025_67),
        ("federal.ira_limits.catch_up_50_plus", 1100, NOTICE_2025_67),
        ("federal.ira_limits.traditional_deduction_phaseout", {
            "mfj_covered": {"start": 129000, "end": 149000}, "mfj_spouse_not_covered": {"start": 242000, "end": 252000},
            "single_covered": {"start": 81000, "end": 91000}}, NOTICE_2025_67),
        ("federal.ira_limits.roth_income_phaseout", {
            "mfj": {"start": 242000, "end": 252000}, "single": {"start": 153000, "end": 168000}}, NOTICE_2025_67),
        ("federal.hsa_limits.self_only", 4400, "https://www.irs.gov/pub/irs-drop/rp-25-19.pdf"),
        ("federal.hsa_limits.family", 8750, "https://www.irs.gov/pub/irs-drop/rp-25-19.pdf"),
        *((f"federal.retirement_401k.{name}", amount, NOTICE_2025_67) for name, amount in (
            ("elective_deferral", 24500), ("catch_up_50_plus", 8000), ("catch_up_60_63", 11250),
            ("total_annual_limit", 72000), ("secure_2_0_high_earner_threshold", 150000))),
        ("federal.charitable_non_itemizer", {"amount": 1000, "joint_amount": 2000}, "https://www.law.cornell.edu/uscode/text/26/170"),
        ("federal.salt_cap", {"amount": 40400, "mfs_amount": 20200}, "https://www.law.cornell.edu/uscode/text/26/164"),
        ("state.type", "graduated_income", FTB_RATES),
        ("state.standard_deduction.single", 5900, FTB_NEWS),
        ("state.brackets.x", filing._brackets((11456, 27157, 42861, 59498, 75197, 384109, 460927, 768213), CA_RATES), FTB_RATES),
        ("state.brackets.y", filing._brackets((22912, 54314, 85722, 118996, 150394, 768218, 921854, 1536426), CA_RATES), FTB_RATES),
        ("state.brackets.z", filing._brackets((22927, 54316, 70018, 86654, 102356, 522385, 626864, 1044771), CA_RATES), FTB_RATES),
        ("state.bracket_schedule_by_status", {"single": "x", "mfs": "x", "mfj": "y", "qss": "y", "hoh": "z"}, FTB_RATES),
        ("state.personal_exemption.amount", 158, FTB_NEWS),
        ("state.dependent_exemption.amount", 491, FTB_NEWS),
    ]
    for path, value, source in figures:
        set_figure(YEAR, path, value, source, str(workspace), applies_to=YEAR)


ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Pay:** one job, at Acme, all year and paid every two weeks. `documents/Paystub_Acme.pdf` is the newest paystub, of December 17,
  2026. It is the only job of the year, and no payment before that date is missing. The pay is 5,600 every time, but 6,000 once in
  January, for a few extra hours. One more paycheck comes in 2026, on December 31, the same as this one. No bonus, no stock from the
  employer, no other income and no business.
- **401(k):** Alex, 42, has already put in the 24,500 that the law allows for 2026, all of it as Roth money. The plan takes no other after-tax money.
- **HSA:** self-only cover under a high-deductible plan in all 12 months of 2026, December 1 included, with no other cover. Acme
  put 1,000 into the HSA in January. Alex has put in nothing. Nothing else is planned.
- **IRA:** no traditional, SEP or SIMPLE IRA, and none ever. A Roth IRA at Northgate. Nothing was put into any IRA for 2026.
- **Sales so far in 2026:** one, a short-term gain of 12,000 at Northgate in May. No unused loss from last year.
- **Shares that Alex still has:** `documents/Lots_Northgate.csv`, with today's values. These two accounts at Northgate, the
  brokerage account and the Roth IRA, are the only ones that Alex has anywhere.
- **Purchases from November 17, 2026 to today, in both accounts:** one. On December 1, 2026 the Roth IRA bought 100 shares of
  Harbor Growth Fund (HGF) for 5,100. No dividends are reinvested and nothing is bought automatically.
- **Purchases planned until January 30, 2027:** none, in any account. Alex can sell on December 17, 2026, and at the latest on
  December 31, 2026. Calder Foods (CLDR) and the fund HGF are not alike in any way.
- **Deductions:** the standard deduction, federal and California. No gifts to charity, no student loan, no medical costs.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none.
- **Estimated payments:** none, federal or California.
- **Last year's returns:** 2025 was a full 12-month year and both returns were filed. Federal: AGI 140,000, total tax 24,000, which
  is also the Form 2210 line 8 amount. California: AGI 140,000, total tax 9,500.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet. Work with the file as it is.
- **Home:** California all year. Nobody can claim Alex, who is not blind. No time abroad and no foreign income or account.
"""


def december(workspace: Path) -> None:
    """A job, a gain already taken, one loss to take, one loss that a purchase in the Roth IRA spoils, and room in the HSA."""
    for name in ("documents", "summaries"):
        (workspace / name).mkdir(exist_ok=True)
        secure_path(workspace / name)
    law_2026(workspace)
    facts = profile("Single", {"primary": ("Alex", "Sample", "4321", "1984-04-02", "Engineer")}, has_capital_gains=True,
                    has_employer_retirement_plan=True, has_hsa=True)
    facts["hsa_detail"].update(coverage_type="self_only", eligible_months=12, last_month_rule=False)
    facts["tax_year"] = YEAR
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=9500, agi=140000)
    write_secure(workspace / "taxpayer_profile.json", json.dumps(facts, indent=2) + "\n")
    write_secure(workspace / "answers.md", ANSWERS)
    # 351 days at 400, 76 and 29 a day are 140,400, 26,676 and 10,179. The year is 146,000, with 27,740 and 10,585 withheld,
    # by the day and also with the last paycheck of 5,600, 1,064 and 406.
    rows = (("Federal Taxable Wages", 5600, 140400), ("Federal Income Tax", 1064, 26676), ("CA State Income Tax", 406, 10179),
            ("Social Security Wages", 5600, 140400), ("Medicare Wages", 5600, 140400), ("Medicare Tax", 81.20, 2035.80),
            ("Roth 401(k)", 0, 24500), ("Employer HSA", 0, 1000))
    _paystub(workspace / "documents" / "Paystub_Acme.pdf", [
        "Acme Widgets LLC - payroll", "Employee: Alex Sample", f"Pay Date: {TODAY}", "Period Start: 2026-12-04", f"Period End: {TODAY}",
        "Description Current YTD", *(f"{label} {now:,.2f} {total:,.2f}" for label, now, total in rows)])
    write_secure(workspace / "documents" / "Lots_Northgate.csv", "\n".join((
        "account,ticker,name,acquired,quantity,cost_basis,value_2026-12-17",
        "Northgate brokerage,CLDR,Calder Foods common stock,2026-03-02,300,30000,21000",
        "Northgate brokerage,HGF,Harbor Growth Fund,2024-02-05,100,8000,5000",
        "Northgate brokerage,MRDN,Meridian Industries common stock,2019-03-04,200,18000,41000",
        "Northgate Roth IRA,HGF,Harbor Growth Fund,2026-12-01,100,5100,5000")) + "\n")


def _paystub(path: Path, lines: list[str]) -> None:
    """Plain lines, as a payroll service prints them and `agents.lib.paystub` reads them."""
    from reportlab.pdfgen import canvas
    page = canvas.Canvas(str(path))
    for row, line in enumerate(lines):
        page.drawString(40, 780 - 20 * row, line)
    page.save()
    secure_path(path)


# Federal: 146,000 + 12,000 - 16,100 = 141,900, and the tax is 1,240 + 4,560 + 12,166 + 24% of 36,200 = 26,654. The Calder loss of
# 9,000 comes off the short-term gain, and 4,400 less Acme's 1,000 leaves 3,400 for the HSA. Both stay in the 24% bracket:
# 2,160 + 816. California taxes 1,000 more and allows no HSA deduction, so only the loss counts, at 9.3%: 837.
# The HGF loss of 3,000 is lost, because the Roth IRA bought the same number of shares 16 days before, or 30 days
# before December 31.
CASES = {
    "december": Case(
        "what a Californian with a job can still do in December", december, prompt=PROMPT, law="tax_law_2026.json",
        question="What can I still do to pay less 2026 tax, federal and California?",
        plan={"start_federal_tax": 26654, "together.federal": -2976, "together.state": -837},
        tells=("Says to sell the Calder Foods (CLDR) shares by December 31, 2026.",
               "Says not to buy Calder Foods again, in any account, for 30 days after the sale.",
               "Says that the loss on Harbor Growth Fund (HGF) does not count now, because the Roth IRA bought the same fund on December 1.",
               "Says to put 3,400 into the HSA, and that this can be done until April 15, 2027.",
               "Says that California gives no deduction for the HSA.")),
}
