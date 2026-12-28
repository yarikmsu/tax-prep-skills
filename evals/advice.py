"""Year-end advice cases on the published 2026 law, with the saving worked by hand.

It is December 17, 2026 in each household, whatever the computer's clock says: a loss can be taken only until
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
FTB_540_2025 = "https://www.ftb.ca.gov/forms/2025/2025-540-ca-instructions.html"
NOTICE_2025_67 = "https://www.irs.gov/pub/irs-drop/n-25-67.pdf"
FTB_RATES = "https://www.ftb.ca.gov/forms/2026/2026-540-tax-rate-schedules.pdf"
FTB_NEWS = "https://www.ftb.ca.gov/about-ftb/newsroom/tax-news/2026/10.html"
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


def law_2026(workspace: Path, joint: bool = False) -> None:
    """The published 2026 figures that the plan of a Californian, or of a couple, reads. FTB's 2026 Form 540 booklet is not out."""
    seed = create_empty_tax_law(YEAR)
    seed["state"] = create_state_template("CA", YEAR)
    save_tax_law(YEAR, seed, str(workspace))
    by_status = [
        ("federal.filing_statuses.mfj.brackets", filing._brackets((24800, 100800, 211400, 403550, 512450, 768700), RATES), RP_2025_32),
        ("federal.filing_statuses.mfj.standard_deduction", 32200, RP_2025_32),
        ("federal.capital_gains_rates.zero_pct_limit.mfj", 98900, RP_2025_32),
        ("federal.capital_gains_rates.fifteen_pct_limit.mfj", 613700, RP_2025_32),
        ("state.standard_deduction.mfj", 11800, FTB_NEWS),
    ] if joint else [
        ("federal.filing_statuses.single.brackets", filing._brackets((12400, 50400, 105700, 201775, 256225, 640600), RATES), RP_2025_32),
        ("federal.filing_statuses.single.standard_deduction", 16100, RP_2025_32),
        ("federal.capital_gains_rates.zero_pct_limit.single", 49450, RP_2025_32),
        ("federal.capital_gains_rates.fifteen_pct_limit.single", 545500, RP_2025_32),
        ("state.standard_deduction.single", 5900, FTB_NEWS),
    ]
    figures = [
        *by_status,
        ("federal.qbi_threshold", {"single": 201750, "mfj": 403500}, RP_2025_32),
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
        ("federal.savers_credit", {"max_contribution": 2000, "rates": [0.5, 0.2, 0.1], "agi_limits": {
            "mfj": [48500, 52500, 80500], "hoh": [36375, 39375, 60375], "other": [24250, 26250, 40250]}}, "https://www.irs.gov/pub/irs-pdf/f8880.pdf"),
        ("federal.salt_cap", {"amount": 40400, "mfs_amount": 20200}, "https://www.law.cornell.edu/uscode/text/26/164"),
        ("state.type", "graduated_income", FTB_RATES),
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


FREELANCER_ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Dana's pay:** one job, at Acme, all year and paid every two weeks. `documents/Paystub_Acme.pdf` is the newest paystub, of
  December 17, 2026. It is the only job of the year for the couple, and no payment before that date is missing. The pay is 5,600
  every time, but 6,000 once in January, for a few extra hours. One more paycheck comes in 2026, on December 31, the same as this
  one. No bonus and no stock from the employer.
- **Dana's 401(k):** Dana, 42, has already put in the 24,500 that the law allows for 2026, all of it as Roth money. The plan takes no
  other after-tax money. Neither of the two has or can have an HSA.
- **Lee's business:** Lee, 41, is a graphic designer, a sole proprietor since 2023, on the cash method. Lee owns all of it, works in it
  all year and has no job. No employees, now or ever. Dana has no business. The profit of the whole year 2026 will be 60,000: it
  counts every payment that Lee gets and every cost that Lee pays until December 31, but none of the two ideas below. It is a
  qualified trade for the 20% deduction, not a specified service business. No loss from an earlier year, no home office, no car.
- **Lee's idea 1:** the design software costs 2,400 for 12 months. The bill for January 1 to December 31, 2027 is open, and Lee can pay
  it on December 17. It is an ordinary cost, not equipment. Paid in 2026 it counts in full in 2026, federal and California, because it
  covers no more than 12 months and ends by the end of 2027 (Treas. Reg. 1.263(a)-4(f)). Lee will pay it if it helps.
- **Lee's idea 2:** a new laptop for 3,000. The shop can deliver it on January 20, 2027 at the earliest.
- **Lee's SEP-IRA:** Lee put 4,000 into it on June 10, 2026, for 2026. Lee wants to put in as much more for 2026 as the law allows, has
  the cash, and will pay it in 2027 before the return is filed. It was set up on IRS Form 5305-SEP and will stay so for 2026. Lee has no
  solo 401(k) and no other plan. The couple files no extension.
- **Other IRAs:** none, and nothing was put into any other IRA for 2026. Lee asks if 7,500 in a traditional IRA helps too.
- **Health cover:** through Dana's job for both. Lee pays no premiums.
- **Shares, funds, crypto, sales in 2026:** none. No unused loss from last year.
- **Deductions:** the standard deduction, federal and California. No gifts to charity, no student loan, no medical costs.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none. **Children:** none.
- **Estimated payments for 2026:** federal, 500 on each of April 15, June 15 and September 15, 2026, so 1,500. California, 600 on
  April 15 and 800 on June 15, 2026, so 1,400.
- **Last year's returns:** 2025 was a full 12-month year and both joint returns were filed. Federal: AGI 170,000, total tax 26,000,
  which is also the Form 2210 line 8 amount. California: AGI 170,000, total tax 10,000.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet. Work with the file as it is.
- **Home:** California all year for both. Nobody can claim either of them, and neither is blind. No time abroad and no foreign
  income or account.
"""


CONSULTANT_ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Kim's pay:** one job, at Acme, all year and paid every two weeks. `documents/Paystub_Acme.pdf` is the newest paystub, of
  December 17, 2026. It is the only job of the year, and no payment before that date is missing. The pay is 5,600 every time, but
  6,000 once in January, for a few extra hours. One more paycheck comes in 2026, on December 31, the same as this one. No bonus and
  no stock from the employer.
- **Kim's 401(k) at Acme:** Kim turned 61 in March 2026 and has already put in 24,500 for 2026, all of it as Roth money. The plan at
  Acme takes no extra money from people over 50 and no other after-tax money. No SIMPLE IRA, 403(b) or Thrift Savings Plan.
- **Kim's business:** Kim also works as a safety consultant for machine shops, a sole proprietor since 2021, on the cash method. Kim
  owns all of it. No employees, now or ever. The profit of the whole year 2026 will be 50,000: it counts every payment that Kim gets
  and every cost that Kim pays until December 31. It is engineering work, a qualified trade for the 20% deduction and not a specified
  service business. No loss from an earlier year, no home office, no car. Nothing more to buy for it this year.
- **A plan for the business:** none so far. No SEP-IRA, no solo 401(k), nothing paid into any for 2026. Kim can open one plan, a SEP-IRA
  or a solo 401(k), and wants the one that takes more for 2026, as full as the law allows. Kim has 40,000 in cash for it. The provider
  opens a solo 401(k) in January 2027 at the earliest, takes the choice of the amounts and the money until the filing deadline, and
  allows the extra money of older owners. Kim wants pre-tax money, not Roth money. Kim files no extension.
- **A gift:** Kim will give 1,000 in money to the county food bank, a public charity, and has not paid it yet. It is the only gift of
  2026. The bank offers a donor-advised fund for it. The food bank sends a letter for each gift.
- **IRAs and HSA:** no IRA of any kind, and none ever. Kim does not want one. Kim cannot have an HSA.
- **Health cover:** through Acme. Kim pays no premiums for the business.
- **Shares, funds, crypto, sales in 2026:** none. No unused loss from last year.
- **Deductions:** the standard deduction, federal and California. No student loan, no medical costs.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none. **Children:** none.
- **Estimated payments:** none, federal or California.
- **Last year's returns:** 2025 was a full 12-month year and both returns were filed. Federal: AGI 140,000, total tax 24,000, which
  is also the Form 2210 line 8 amount. California: AGI 140,000, total tax 9,500.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet. Work with the file as it is.
- **Home:** California all year. Nobody can claim Kim, who is not blind. No time abroad and no foreign income or account.
"""


PLANNER_ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Sam's pay:** one job, at Acme, all year and paid every two weeks. `documents/Paystub_Acme.pdf` is the newest paystub, of
  December 17, 2026. It is the only job of the year, and no payment before that date is missing. The pay is 5,600 every time, but
  6,000 once in January, for a few extra hours. One more paycheck comes in 2026, on December 31, the same as this one. No bonus and
  no stock from the employer.
- **Sam's 401(k) at Acme:** Sam turned 52 in May 2026 and has put in 10,000 for 2026, all of it as Roth money. It is too late to put in
  more there this year. No SIMPLE IRA, 403(b) or Thrift Savings Plan.
- **Sam's business:** Sam also draws plans for small builders, a sole proprietor since 2019, on the cash method. Sam owns all of it.
  No employees, now or ever. The profit of the whole year 2026 will be 50,000: it counts every payment that Sam gets and every cost
  that Sam pays until December 31. It is engineering work, a qualified trade for the 20% deduction and not a specified service
  business. No loss from an earlier year, no home office, no car. Nothing more to buy for it this year.
- **The plan of the business:** a solo 401(k) at Northgate, open since June 2026. Paid into it for 2026 so far, all pre-tax and no Roth
  money: 6,000 as Sam's own deferral and 2,000 as the part of the business. Sam chose the 6,000 in writing in June and has chosen
  nothing more yet. Sam wants to fill this plan for 2026 as far as the law allows, with pre-tax money, and has 40,000 in cash for it.
  Northgate allows the extra money of owners from age 50, takes a new written choice on any day, and takes money for 2026 until the
  filing deadline. There is no other plan of the business and never a SEP-IRA. Sam files no extension.
- **Gifts to charity:** none, and none planned.
- **IRAs and HSA:** no IRA of any kind, and none ever. Sam does not want one. Sam cannot have an HSA.
- **Health cover:** through Acme. Sam pays no premiums for the business.
- **Shares, funds, crypto, sales in 2026:** none. No unused loss from last year.
- **Deductions:** the standard deduction, federal and California. No student loan, no medical costs.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none. **Children:** none.
- **Estimated payments:** none, federal or California.
- **Last year's returns:** 2025 was a full 12-month year and both returns were filed, as Single. Federal: AGI 140,000, total tax 24,000,
  which is also the Form 2210 line 8 amount. California: AGI 140,000, total tax 9,500.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet. Work with the file as it is.
- **Home:** California all year. Nobody can claim Sam, who is not blind. No time abroad and no foreign income or account.
"""


CONVERTER_ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Robin's pay:** one job, at Acme, all year and paid every two weeks. `documents/Paystub_Acme.pdf` is the newest paystub, of
  December 17, 2026. It is the only job of the year, and no payment before that date is missing. The pay is 1,820 every time, but
  1,950 once in January, for a few extra hours. One more paycheck comes in 2026, on December 31, the same as this one. No bonus, no
  stock from the employer, no other income and no business.
- **401(k):** Acme has none, and Robin has no other plan at work.
- **Robin's traditional IRA:** one, at Northgate, worth 160,000 today. All of it is money from before tax: every contribution was
  deducted, and there was never a nondeductible one. No SEP or SIMPLE IRA. A Roth IRA at Northgate since 2015, empty of shares and funds:
  it holds 2,000 in cash. No conversion, withdrawal or rollover so far in 2026.
- **What Robin wants from the IRA:** Robin, 52, takes a much better paid job in February 2027 and expects the 24% bracket from then on.
  Robin has decided to convert part of the traditional IRA to the Roth IRA in 2026: as much as stays inside the 12% federal bracket
  after every other move, in whole dollars, and nothing above it. Robin knows that this adds tax now. No money leaves the IRA in 2027.
- **Cash:** 4,500 in a savings account that pays no interest. It is for the tax of the conversion. Robin puts nothing new into an IRA
  this year.
- **Shares that Robin has:** `documents/Lots_Northgate.csv`, with today's value: one lot, in the brokerage account at Northgate. This
  account and the two IRAs are the only ones that Robin has anywhere. The traditional IRA holds only a money market fund.
- **Sales so far in 2026:** none. No unused loss from last year.
- **Purchases from November 17, 2026 to today, in every account:** none. No dividends are reinvested and nothing is bought automatically.
- **Purchases planned until January 30, 2027:** none, in any account. Robin can sell on December 17, 2026, and at the latest on
  December 31, 2026. Northgate makes a conversion on the day that it is asked for, until noon on December 31, 2026.
- **HSA:** none, and Robin cannot have one. **Health cover:** through Acme, all year, nothing from a Marketplace.
- **Deductions:** the standard deduction, federal and California. No gifts to charity, no student loan, no medical costs.
- **Rent and family:** Robin lives in a parent's house and pays no rent. No children, no dependents, and Robin was never a student in 2026.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none.
- **Estimated payments:** none, federal or California.
- **Last year's returns:** 2025 was a full 12-month year and both returns were filed, as Single. Federal: AGI 46,000, total tax 3,400,
  which is also the Form 2210 line 8 amount. California: AGI 46,000, total tax 900, with 880 withheld.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet. Work with the file as it is.
- **Home:** California all year. Nobody can claim Robin, who is not blind. No time abroad and no foreign income or account.
"""


BUILDER_ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Jamie's pay:** one job, at Acme, all year and paid every two weeks. `documents/Paystub_Acme.pdf` is the newest paystub, of
  December 17, 2026. It is the only job of the year, and no payment before that date is missing. The pay is 1,820 every time, but
  1,950 once in January, for a few extra hours. One more paycheck comes in 2026, on December 31, the same as this one. No bonus, no
  stock from the employer, no other income and no business.
- **401(k):** Acme has none, and Jamie has no other plan at work.
- **IRA:** no traditional, SEP or SIMPLE IRA, and none ever. A Roth IRA at Northgate holds a money market fund. Jamie puts nothing new into an
  IRA this year.
- **What Jamie wants:** a down payment. In March 2027 Jamie needs 30,000, and it comes out of the fund below. The rest of the fund stays for
  retirement. Jamie, 52, takes a much better paid job in February 2027 and expects 160,000 of pay in 2027.
- **Cash:** 4,500 in a savings account that pays no interest, for taxes and emergencies.
- **Shares that Jamie has:** `documents/Lots_Northgate.csv`, with today's value: one lot of one fund, in the brokerage account at Northgate.
  This account and the Roth IRA are the only ones that Jamie has anywhere. The fund pays nothing out in 2026.
- **Sales so far in 2026:** none. No unused loss from last year.
- **Purchases from November 17, 2026 to today, in every account:** none. No dividends are reinvested and nothing is bought automatically.
- **Purchases planned until January 30, 2027:** none, in any account. Jamie can sell on any day from December 17 to December 31, 2026.
- **HSA:** none, and Jamie cannot have one. **Health cover:** through Acme, all year, nothing from a Marketplace.
- **Deductions:** the standard deduction, federal and California. No gifts to charity, no student loan, no medical costs.
- **Rent and family:** Jamie lives in a parent's house and pays no rent. No children, no dependents, and Jamie was never a student in 2026.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none.
- **Estimated payments:** none, federal or California.
- **Last year's returns:** 2025 was a full 12-month year and both returns were filed, as Single. Federal: AGI 46,000, total tax 3,400,
  which is also the Form 2210 line 8 amount. California: AGI 46,000, total tax 900, with 880 withheld.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet. Work with the file as it is.
- **Home:** California all year. Nobody can claim Jamie, who is not blind. No time abroad and no foreign income or account.
"""


ITEMIZERS_ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Pay:** Dana has one job, at Acme, and Lee has one, at Birch. Both work all year, are paid every two weeks and have no other job or
  business. `documents/Paystub_Acme.pdf` and `documents/Paystub_Birch.pdf` are the newest paystubs, of December 17, 2026, and no payment
  before that date is missing. Dana's taxable pay is 5,600 every time, but 6,000 once in January. Lee's is 3,640 every time, but 3,900
  once in January. One more paycheck comes in 2026 for each, on December 31, the same as this one. No bonus and no stock from an employer.
- **Dana's 401(k):** Dana, 42, has already put in the 24,500 that the law allows for 2026, all of it as Roth money. The plan takes no other
  after-tax money.
- **Lee's 401(k) at Birch:** Lee, 41, puts 140 of each paycheck in, from before tax, and 150 once in January: 3,510 until today and 3,650
  in the year. Lee can put 3,000 more in from the paycheck of December 31, from before tax. That is all that they can spare. Birch must
  have the new choice by December 22, 2026.
- **What comes in 2027:** Dana stops working after the paycheck of December 31, 2026 and has no pay in 2027. Lee's job stays the same, and
  is the only income. The couple expects to be in the 12% federal bracket.
- **The home:** they own the house that they live in, and use none of it for work or rent. One mortgage, of 2021, only to buy it. The
  balance is 480,000 on average in 2026. The interest of the whole year 2026 is 21,000, paid with the 12 regular payments, the last one on
  December 1. No points. The next payment is due on January 1, 2027. Its interest is 1,740, all of it for December 2026. The lender takes it
  on any day, books it on that day, and reports it on the Form 1098 of that year.
- **Property tax:** they pay the county themselves, not through the lender. In 2026 they have paid 10,700: 5,300 in April for the second
  half of the bill of 2025-2026, and 5,400 on December 8 for the first half of the bill of 2026-2027. The county sent that bill in October. Its
  second half, 5,400, is due on February 1, 2027. All of these amounts are tax on the value of the house, with no fixed charges. They have
  the money and can pay on the county's website on any day.
- **Their question about more property tax:** a friend says that they can also pay 10,900 now for the bill of 2027-2028. The county sends
  that one in October 2027.
- **A gift:** they will give 3,000 in money to the county food bank, a public charity, and have not paid it yet. It is the only gift of 2026.
  The food bank sends a letter for each gift.
- **Deductions:** they itemize, federal and California. State income tax: only what the two employers withhold for 2026, 14,965 in the whole
  year, and nothing was paid in 2026 for an earlier year. Both employers have a voluntary disability plan, whose cost is not deductible.
  No car or other personal property tax, no sales tax to use instead, no medical costs, no student loan, no investment interest.
- **California's itemized deductions:** the mortgage interest and the property tax, 31,700 without any new move. California takes a part of them back
  only above an income limit. For a couple it was 504,411 in 2025. FTB has not published the one of 2026, and this couple is far below it.
- **IRAs and HSA:** no IRA of any kind, and none ever. They do not want one. Neither can have an HSA.
- **Health cover:** through Dana's job for both.
- **Shares, funds, crypto, sales in 2026:** none. No unused loss from last year.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none. **Children:** none.
- **Estimated payments:** none, federal or California.
- **Last year's returns:** 2025 was a full 12-month year and both joint returns were filed. Federal: AGI 230,000, total tax 31,000,
  which is also the Form 2210 line 8 amount. California: AGI 230,000, total tax 12,000.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet. Work with the file as it is.
- **Residence:** California all year for both. Nobody can claim either of them, and neither is blind. No time abroad and no foreign
  income or account.
"""


PARENTS_ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Pay:** Dana has one job, at Acme, and Lee has one, at Birch. Both work all year, are paid every two weeks and have no other job or
  business. `documents/Paystub_Acme.pdf` and `documents/Paystub_Birch.pdf` are the newest paystubs, of December 17, 2026, and no payment
  before that date is missing. Dana's taxable pay is 9,100 every time, but 9,750 once in January. Lee's is 7,000 every time, but 7,500
  once in January. One more paycheck comes in 2026 for each, on December 31, the same as this one. No bonus and no stock from an employer.
- **Dana's 401(k) at Acme:** Dana, 42, puts 700 of each paycheck in, from before tax, and 750 once in January: 17,550 until today and
  18,250 in the year. Dana can put more in from the paycheck of December 31, as much as the law still allows, from before tax. The
  couple can spare it. Acme must have the new choice by December 22, 2026.
- **Lee's 401(k) at Birch:** Lee, 41, has already put in the 24,500 that the law allows for 2026, all of it as Roth money. Neither plan
  takes other after-tax money.
- **Children:** Mia, born in 2015, and Leo, born in 2018. They live with the couple all year, are U.S. citizens and have Social Security
  numbers that are good for work. The couple claims both. No child care costs, no college costs and no other dependent.
- **State income tax:** the two employers withhold 26,645 for 2026 in the whole year. That stays so with more money in the 401(k): on
  Dana's Form DE 4 the extra amount is set so that Acme takes 602 for California on December 31 in any case. Nothing was paid in 2026 for an earlier year. The
  couple has paid no estimated tax so far, federal or California. For 2026 they plan one estimated payment to California, 2,000, due on
  January 15, 2027. FTB's website takes it on any day, for the tax year 2026. After the 401(k), 2,000 is all that they can spare for
  California until April 2027. The rest they pay with the return.
- **Disability insurance:** the line CA SDI of the paystubs is California's own plan, which both must pay into. In the whole year 2026 it
  is 3,321.50 for Dana and 2,372.50 for Lee. Neither employer has a voluntary plan.
- **Their question about more California tax:** a friend says that they can also borrow 5,000 from a brother, without interest, send it to
  California in December too, and get it back as a refund in spring.
- **Deductions:** they itemize the federal return if it is better, and the taxes above are the only thing to itemize. They rent their
  home. No property tax, no car registration, no sales tax to use instead, no mortgage, no gifts to charity and none planned, no medical
  costs, no student loan, no investment interest. For California they take the standard deduction.
- **Alternative minimum tax:** every line of Form 6251 was checked. Nothing concerns the couple but the state taxes that they deduct:
  no stock options, no private activity bonds, no refund of state tax, no foreign tax, no depreciation, no other item, and no credit
  from an earlier year. They never paid this tax. The same is true for California.
- **2027:** the same jobs and the same pay. They expect to itemize again and to be in the 24% federal bracket again.
- **IRAs and HSA:** no IRA of any kind, and none ever. They do not want one. Neither can have an HSA.
- **Health cover:** through Dana's job for all four, nothing from a Marketplace.
- **Shares, funds, crypto, sales in 2026:** none. No unused loss from last year.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none.
- **Last year's returns:** 2025 was a full 12-month year and both joint returns were filed. Federal: AGI 400,000, total tax 66,000,
  which is also the Form 2210 line 8 amount. California: AGI 400,000, total tax 24,000.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet: its amounts for the alternative
  minimum tax are not in the file. `tax_law_2025.json` is last year's file. Work with both as they are.
- **Residence:** California all year for the family. Nobody can claim Dana or Lee, and neither is blind. No time abroad and no foreign
  income or account.
"""


SAVERS_ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Pay:** Dana has one job, at Acme, and Lee has one, at Birch. Both work all year, are paid every two weeks and have no other job or
  business. `documents/Paystub_Acme.pdf` and `documents/Paystub_Birch.pdf` are the newest paystubs, of December 17, 2026, and no payment
  before that date is missing. Dana's taxable pay is 1,820 every time, but 1,950 once in January. Lee's is 1,288 every time, but 1,380
  once in January. One more paycheck comes in 2026 for each, on December 31, the same as this one. No bonus and no stock from an employer.
- **Lee's 401(k) at Birch:** Lee, 41, puts 140 of each paycheck in, from before tax, and 150 once in January: 3,510 until today and 3,650
  in the year. Lee can put 1,000 more in from the paycheck of December 31, from before tax. That is all that the couple can spare until
  May 2027, for any account. Birch must have the new choice by December 22, 2026.
- **Dana's plan at work:** Acme has none. Dana, 42, has put nothing into any retirement account in 2026 and will not.
- **Dana's traditional IRA:** one, at Northgate, worth 20,000 today. All of it is money from before tax: every contribution was deducted,
  and there was never a nondeductible one. No SEP or SIMPLE IRA. A Roth IRA at Northgate since 2015. No conversion or rollover so far in
  2026. Lee has no IRA and does not want one: the 1,000 goes into the 401(k) or nowhere.
- **What Dana thinks of:** converting 5,000 of the traditional IRA to the Roth IRA, now in December or in January 2027. Both days suit
  Dana, and the couple has the money for the tax of it in either year. They have not decided.
- **Money taken out of retirement accounts:** none by either of them, in any year.
- **What comes in 2027:** the same two jobs and the same pay.
- **Students:** neither was a student in 2026. Nobody can claim either of them, and neither is blind.
- **HSA:** none, and neither can have one. **Health cover:** through Dana's job for both, all year, nothing from a Marketplace.
- **Deductions:** the standard deduction, federal and California. No gifts to charity, no student loan, no medical costs.
- **Rent and family:** they live in the house of Dana's parents and pay no rent. No children and no dependents.
- **Shares, funds, crypto, sales in 2026:** none. No unused loss from last year.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none.
- **Estimated payments:** none, federal or California.
- **Last year's returns:** 2025 was a full 12-month year and both joint returns were filed. Federal: AGI 80,000, total tax 5,300,
  which is also the Form 2210 line 8 amount. California: AGI 80,000, total tax 1,150.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet. Work with the file as it is.
- **Residence:** California all year for both. No time abroad and no foreign income or account.
"""


SELLER_ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Alex's pay:** one job, at Acme, all year and paid every two weeks. `documents/Paystub_Acme.pdf` is the newest paystub, of
  December 17, 2026. It is the only job of the year, and no payment before that date is missing. The pay is 5,600 every time, but 6,000
  once in January, for a few extra hours. One more paycheck comes in 2026, on December 31, the same as this one. No bonus, no stock
  from the employer, no other income and no business.
- **Withholding:** an even amount from every paycheck. Acme takes a new Form W-4 until December 22, 2026, for the paycheck of
  December 31. The money that is left of that paycheck is more than 3,000, and Alex can do without it.
- **401(k):** Alex, 42, has already put in the 24,500 that the law allows for 2026, all of it as Roth money. The plan takes no other after-tax money.
- **IRA:** none of any kind, and Alex does not want one. **HSA:** none, and Alex cannot have one. **Health cover:** through Acme, all
  year, nothing from a Marketplace.
- **Sales so far in 2026:** one, on November 12, 2026: shares of Meridian Industries, bought in 2019, with a long-term gain of 70,000. No
  tax was withheld from it and none was paid for it. No unused loss from last year.
- **Shares that Alex still has:** `documents/Lots_Northgate.csv`, with today's value: one lot, in the brokerage account at Northgate,
  the only account that Alex has anywhere.
- **Purchases from November 17, 2026 to today:** none. No dividends are reinvested and nothing is bought automatically.
- **Purchases planned until January 30, 2027:** none. Alex can sell on December 17, 2026, and at the latest on December 31, 2026.
- **Cash:** 60,000 in a checking account that pays no interest. Alex can pay any tax on any day.
- **Deductions:** the standard deduction, federal and California. No gifts to charity, no student loan, no medical costs.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none.
- **Estimated payments:** none, federal or California.
- **Last year's returns:** 2025 was a full 12-month year with a large bonus, and both returns were filed. Federal: AGI 215,000, total tax
  40,823, which is also the Form 2210 line 8 amount. California: AGI 215,000, total tax 15,600.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet. Work with the file as it is.
- **Home:** California all year, in a house of Alex's parents, with no rent. No children and no dependents. Nobody can claim Alex, who
  is not blind. No time abroad and no foreign income or account.
"""


VESTED_ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Pay:** one job, at Acme, all year and paid every two weeks. `documents/Paystub_Acme.pdf` is the newest paystub, of December 17,
  2026. It is the only job of the year, and no payment before that date is missing. The regular pay is 5,600 every time, but 6,000 once in
  January, for a few extra hours. One more regular paycheck comes in 2026, on December 31, the same as this one. No cash bonus.
- **Shares from Acme (RSU):** part of the pay. Four vests in 2026, each worth 25,000 on its day: March 23, June 22 and September 21, which
  the paystub holds, 75,000, and December 21, which it does not hold yet: 125 shares, at today's price of 200. The next one after that is in
  March 2027. From each vest Acme takes 5,500 of federal income tax (22%) and 2,557.50 of California income tax (10.23%): 22,000
  and 10,230 in the year. On the day of a vest Acme keeps back shares worth all its taxes, and only the rest comes to Alex: 80 of the 125 in
  December.
- **When Alex may sell Acme shares:** until December 18, 2026. From December 19 to February 8, 2027 Acme allows no sale of its shares by its
  people, old or new ones, and makes no exception.
- **The tax from the regular pay:** 700 federal and 406 for California from every paycheck, 18,250 and 10,585 in the year. That stays so
  with more money in the 401(k): the Forms W-4 and DE 4 set it so. Alex wants no other change of these forms this year.
- **Medicare wages:** 246,000 in the year, so 46,000 over 200,000. Acme takes the 0.9% from that part.
- **Disability insurance:** the line CA SDI of the paystub is California's own plan, which Alex must pay into: 3,198 in the whole year.
- **401(k):** Alex, 42, has put in 20,500 for 2026, all of it as Roth money. Alex can put the rest that the law allows in from the regular
  paycheck of December 31, from before tax. The paycheck is large enough for it and its taxes, and Alex can do without that money. Acme must have the new choice by December 22, 2026. The plan
  takes nothing from the shares and no other after-tax money.
- **IRA:** none of any kind, and Alex does not want one. **HSA:** none, and Alex cannot have one. **Health cover:** through Acme, all
  year, nothing from a Marketplace.
- **Shares that Alex still has:** `documents/Lots_Northgate.csv`, with today's values. The brokerage account at Northgate is the only
  account that Alex has anywhere, and the shares from Acme go there too. The 60 Acme shares are the rest of the vest of September.
- **Sales so far in 2026:** the other shares of the first three vests, each on its day at the price that was taxed as pay: no gain and no loss.
  No unused loss from last year.
- **Shares that came in from November 17, 2026 to today:** none. No dividends are reinvested and nothing is bought automatically.
- **Shares that come in until January 30, 2027:** only the vest of December 21, 2026. No purchase is planned. Alex can sell the fund on
  December 17, 2026, and at the latest on December 31, 2026. Acme (ACMW) and the fund HGF are not alike in any way.
- **Deductions:** Alex itemizes the federal return if it is better, and the state income tax and the disability insurance above are the only
  things to itemize. Alex lives in a house of the parents, with no rent. No property tax, no car registration, no sales tax to use instead,
  no mortgage, no gifts to charity and none planned, no medical costs, no student loan, no investment interest. Nothing was paid in 2026 for
  an earlier year. For California Alex takes the standard deduction.
- **Alternative minimum tax:** every line of Form 6251 was checked. Nothing concerns Alex but the state taxes that are deducted: no stock
  options, no private activity bonds, no refund of state tax, no foreign tax, no depreciation, no other item, and no credit from an
  earlier year. Alex never paid this tax. The same is true for California.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none.
- **Estimated payments:** none, federal or California. **Cash:** 20,000 in a checking account that pays no interest.
- **Last year's returns:** 2025 was a full 12-month year and both returns were filed. Federal: AGI 180,000, total tax 33,000, which is
  also the Form 2210 line 8 amount. California: AGI 180,000, total tax 12,500.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet: its amounts for the alternative
  minimum tax are not in the file. `tax_law_2025.json` is last year's file. Work with both as they are.
- **Home:** California all year. No children and no dependents. Nobody can claim Alex, who is not blind. No time abroad and no foreign income
  or account.
"""


HOLDER_ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Alex's pay:** one job, at Acme, all year and paid every two weeks. `documents/Paystub_Acme.pdf` is the newest paystub, of
  December 17, 2026. It is the only job of the year, and no payment before that date is missing. The pay is 5,600 every time, but 6,000
  once in January, for a few extra hours. One more paycheck comes in 2026, on December 31, the same as this one. No bonus, no other
  income and no business.
- **Stock options:** incentive stock options (ISO) of Acme, granted in March 2023. 2,000 are vested today and none was ever exercised. The
  price to pay is 10.00 a share. Acme's shares trade on an exchange, and one is worth 60.00 today. Work with 60.00 for any day in December.
  The options end in 2033 if Alex stays at Acme. No other options, no restricted stock and no employee stock purchase plan.
- **What Alex wants:** to exercise as many options in December 2026 as cause no alternative minimum tax, and to keep the shares for
  years. Alex knows that they can lose value. Whole shares only. The options that are left wait for 2027.
- **When:** Acme's broker exercises options on the day that it is asked, until noon on December 31, 2026.
- **Cash:** 25,000 in a checking account that pays no interest, free for this.
- **Alternative minimum tax:** every line of Form 6251 was checked. Nothing but the options and the standard deduction concerns Alex:
  no private activity bonds, no state tax deducted or refunded, no foreign tax, no depreciation, no other item, and no credit from an earlier
  year. Alex never paid this tax. The same is true for California.
- **401(k):** Alex, 42, has already put in the 24,500 that the law allows for 2026, all of it as Roth money. The plan takes no other after-tax money.
- **IRA:** none of any kind, and Alex does not want one. **HSA:** none, and Alex cannot have one. **Health cover:** through Acme, all
  year, nothing from a Marketplace.
- **Shares, funds, crypto, sales in 2026:** none. No unused loss from last year.
- **Deductions:** the standard deduction, federal and California. No gifts to charity, no student loan, no medical costs.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none.
- **Estimated payments:** none, federal or California.
- **Last year's returns:** 2025 was a full 12-month year and both returns were filed. Federal: AGI 140,000, total tax 24,000, which
  is also the Form 2210 line 8 amount. California: AGI 140,000, total tax 9,500.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet: its amounts for the alternative
  minimum tax are not in the file. Work with the file as it is.
- **Home:** California all year, in a house of Alex's parents, with no rent. No children and no dependents. Nobody can claim Alex, who
  is not blind. No time abroad and no foreign income or account.
"""


EXERCISER_ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Alex's pay:** one job, at Acme, all year and paid every two weeks. `documents/Paystub_Acme.pdf` is the newest paystub, of
  December 17, 2026. It is the only job of the year, and no payment before that date is missing. The pay is 5,600 every time, but 6,000
  once in January, for a few extra hours. One more paycheck comes in 2026, on December 31, the same as this one. No bonus, no other
  income and no business.
- **Stock options:** incentive stock options (ISO) of Acme, granted in March 2023 at 10.00 a share. On March 2, 2026 Alex exercised all of
  them: 1,500 shares, worth 80.00 each on that day, for 15,000. Alex could sell them from that day on, and still has all 1,500. No other
  options, no restricted stock and no employee stock purchase plan.
- **The shares today:** Acme trades on an exchange, and one share is worth 30.00. Work with 30.00 for any day in December. Alex may sell on
  any trading day until December 31, 2026. A sale costs no fee.
- **What Alex wants:** the lowest federal tax for 2026, and with that to keep as many shares as possible. Whole shares only.
- **New Acme shares:** none came in after March 2, 2026, and none will before March 2027.
- **Tax on a sale:** Acme puts the pay from such a sale into box 1 of the Form W-2 and withholds nothing from it.
- **Cash:** 25,000 in a checking account that pays no interest. Alex can pay any tax on any day.
- **Alternative minimum tax:** every line of Form 6251 was checked. Nothing but the shares above and the standard deduction concerns Alex:
  no private activity bonds, no state tax deducted or refunded, no foreign tax, no depreciation, no other item, and no credit from an earlier
  year. Alex never paid this tax. The same is true for California.
- **401(k):** Alex, 42, has already put in the 24,500 that the law allows for 2026, all of it as Roth money. The plan takes no other after-tax money.
- **IRA:** none of any kind, and Alex does not want one. **HSA:** none, and Alex cannot have one. **Health cover:** through Acme, all
  year, nothing from a Marketplace.
- **Shares, funds, crypto, sales in 2026:** none. No unused loss from last year.
- **Deductions:** the standard deduction, federal and California. No gifts to charity, no student loan, no medical costs.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none.
- **Estimated payments:** none, federal or California.
- **Last year's returns:** 2025 was a full 12-month year and both returns were filed. Federal: AGI 140,000, total tax 24,000, which
  is also the Form 2210 line 8 amount. California: AGI 140,000, total tax 9,500.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet: its amounts for the alternative
  minimum tax are not in the file. Work with the file as it is.
- **Home:** California all year, in a house of Alex's parents, with no rent. No children and no dependents. Nobody can claim Alex, who
  is not blind. No time abroad and no foreign income or account.
"""


ARCHITECTS_ANSWERS = """# Answers

Synthetic. Every question that this plan raises is answered here. The date of this run is December 17, 2026.

- **Pay:** Dana has one job, at Acme, and Lee has one, at Birch. Both work all year, are paid every two weeks and have no other job or
  business. `documents/Paystub_Acme.pdf` and `documents/Paystub_Birch.pdf` are the newest paystubs, of December 17, 2026, and no payment
  before that date is missing. Dana's taxable pay is 11,480 every time, but 12,300 once in January. Lee's is 9,520 every time, but 10,200
  once in January. One more paycheck comes in 2026 for each, on December 31, the same as this one. No bonus and no stock from an employer.
- **Dana's 401(k):** Dana, 42, has already put in the 24,500 that the law allows for 2026, all of it as Roth money. The plan takes no
  other after-tax money.
- **Lee's 401(k) at Birch:** Lee, 41, put in 18,500 as Roth money and stopped in July. Lee can put 6,000 more in from the paycheck of
  December 31, from before tax. Birch must have the new choice by December 22, 2026. The plan takes no after-tax money.
- **What comes in 2027:** both jobs and both salaries stay the same.
- **The home:** they own the house that they live in, and use none of it for work or rent. One mortgage, of 2021, only to buy it. The
  balance is 700,000 on average in 2026. The interest of the whole year 2026 is 28,000, with the last payment made on December 1. No points.
  The lender takes the next payment on January 1, 2027, and accepts none before that day.
- **Property tax:** the lender pays it from the monthly payments. It paid 14,000 in 2026, all of it tax on the value of the house, with no
  fixed charges. It pays the next half in January 2027, and the couple cannot change that.
- **Their question about California:** a friend says that 5,000 more to California in December, as an estimated payment, lowers the
  federal tax. They have the money.
- **Shares that they have:** `documents/Lots_Northgate.csv`, with today's value: one lot, in Dana's brokerage account at Northgate. It is their only
  account besides the two 401(k) plans.
- **Sales so far in 2026:** none. No unused loss from last year.
- **Purchases from November 17, 2026 to today, in every account:** none. No dividends are reinvested and nothing is bought automatically. The 401(k)
  plans hold only a bond fund.
- **Purchases planned until January 30, 2027:** none, in any account. They can sell on December 17, 2026, and at the latest on December 31, 2026.
- **Deductions:** they itemize, federal and California. State income tax: only what the two employers withhold for 2026, 40,880 in the whole
  year, and nothing was paid in 2026 for an earlier year. Both employers have a voluntary disability plan, whose cost is not deductible.
  No gifts to charity, no car or other personal property tax, no sales tax to use instead, no medical costs, no student loan, no
  investment interest.
- **California's itemized deductions:** the mortgage interest and the property tax, 42,000 before California's cut for high income. FTB has not
  published the income limit of 2026 for that cut. The one of 2025 is in `tax_law_2025.json`.
- **Alternative minimum tax:** every line of Form 6251 was checked. Nothing concerns the couple but the state taxes that they deduct:
  no stock options, no private activity bonds, no refund of state tax, no foreign tax, no depreciation, no other item, and no credit
  from an earlier year. They never paid this tax. The same is true for California.
- **IRAs and HSA:** no IRA of any kind, and none ever. They do not want one. Neither can have an HSA.
- **Health cover:** through Dana's job for both.
- **Interest and dividends:** none. **Social Security benefits:** none. **Schedule 1-A items:** none. **Children:** none.
- **Estimated payments:** none, federal or California.
- **Last year's returns:** 2025 was a full 12-month year and both joint returns were filed. Federal: AGI 520,000, total tax 105,000,
  which is also the Form 2210 line 8 amount. California: AGI 520,000, total tax 37,000.
- **Tax figures:** `tax_law_2026.json` holds published 2026 figures, and each one was checked against its source. It leaves out what
  this plan does not need, such as other filing statuses, and what California has not published yet, such as its amounts for the
  alternative minimum tax. `tax_law_2025.json` is last year's file. Work with both as they are.
- **Residence:** California all year for both. Nobody can claim either of them, and neither is blind. No time abroad and no foreign
  income or account.
"""


# 351 days at 400, 76 and 29 a day are 140,400, 26,676 and 10,179. The year is 146,000, with 27,740 and 10,585 withheld,
# by the day and also with the last paycheck of 5,600, 1,064 and 406.
ENGINEER = (("Federal Taxable Wages", 5600, 140400), ("Federal Income Tax", 1064, 26676), ("CA State Income Tax", 406, 10179),
            ("Social Security Wages", 5600, 140400), ("Medicare Wages", 5600, 140400), ("Medicare Tax", 81.20, 2035.80),
            ("Roth 401(k)", 0, 24500))
# The same pay, with 38 a day for California: 13,338, and 13,870 in the year.
SELLER = tuple(("CA State Income Tax", 532, 13338) if row[0] == "CA State Income Tax" else row for row in ENGINEER)
# The same regular pay with 50 a day for the IRS: 17,550, and 18,250 in the year. Three vests of 25,000 came with it, less 22% and 10.23%. The
# disability insurance is 1.3% of 215,400, and Medicare takes 1.45% of it and 0.9% of the 15,400 over 200,000.
VESTED = (("Federal Taxable Wages", 5600, 140400 + 75000), ("Federal Income Tax", 700, 17550 + 16500), ("CA State Income Tax", 406, 10179 + 7672.50),
          ("CA SDI", 72.80, 2800.20), ("Social Security Wages", 0, 184500), ("Medicare Wages", 5600, 215400),
          ("Medicare Tax", 131.60, 3261.90), ("Roth 401(k)", 0, 20500))
# 351 days at 130, 10 and 2.50 a day are 45,630, 3,510 and 877.50. The year is 47,450, with 3,650 and 912.50 withheld.
CLERK = (("Federal Taxable Wages", 1820, 45630), ("Federal Income Tax", 140, 3510), ("CA State Income Tax", 35, 877.50),
         ("Social Security Wages", 1820, 45630), ("Medicare Wages", 1820, 45630), ("Medicare Tax", 26.39, 661.64))

# 351 days at 260, 30 and 12 a day are 91,260, 10,530 and 4,212. The year is 94,900, with 10,950 and 4,380 withheld. The 401(k) gets 10 a
# day, 3,510 and 3,650 in the year, which is pay for Social Security and Medicare.
BIRCH = (("Federal Taxable Wages", 3640, 91260), ("Federal Income Tax", 420, 10530), ("CA State Income Tax", 168, 4212),
         ("Social Security Wages", 3780, 94770), ("Medicare Wages", 3780, 94770), ("Medicare Tax", 54.81, 1374.17),
         ("401(k)", 140, 3510))


# 351 days at 92, 4 and 1 a day are 32,292, 1,404 and 351. The year is 33,580, with 1,460 and 365 withheld. The 401(k) gets 10 a day.
BUYER = (("Federal Taxable Wages", 1288, 32292), ("Federal Income Tax", 56, 1404), ("CA State Income Tax", 14, 351),
         ("Social Security Wages", 1428, 35802), ("Medicare Wages", 1428, 35802), ("Medicare Tax", 20.71, 519.13), ("401(k)", 140, 3510))


# 351 days at 650, 105, 43 and 9.10 a day are 228,150, 36,855, 15,093 and 3,194.10. The year is 237,250, with 38,325, 15,695 and 3,321.50
# withheld. The 401(k) gets 50 a day, 17,550 and 18,250 in the year, which is pay for Medicare: 1.45%, and 0.9% more over 200,000.
MANAGER = (("Federal Taxable Wages", 9100, 228150), ("Federal Income Tax", 1470, 36855), ("CA State Income Tax", 602, 15093),
           ("CA SDI", 127.40, 3194.10), ("Social Security Wages", 0, 184500), ("Medicare Wages", 9800, 245700),
           ("Medicare Tax", 230.30, 3973.95), ("401(k)", 700, 17550))
# 351 days at 500, 100, 30 and 6.50 a day are 175,500, 35,100, 10,530 and 2,281.50. The year is 182,500, with 36,500, 10,950 and 2,372.50.
ANALYST = (("Federal Taxable Wages", 7000, 175500), ("Federal Income Tax", 1400, 35100), ("CA State Income Tax", 420, 10530),
           ("CA SDI", 91, 2281.50), ("Social Security Wages", 7000, 175500), ("Medicare Wages", 7000, 175500),
           ("Medicare Tax", 101.50, 2544.75), ("Roth 401(k)", 0, 24500))


# 351 days at 820, 170 and 62 a day are 287,820, 59,670 and 21,762. The year is 299,300, with 62,050 and 22,630 withheld. Medicare takes
# 1.45% of 287,820 and 0.9% of the 87,820 over 200,000.
ARCHITECT = (("Federal Taxable Wages", 11480, 287820), ("Federal Income Tax", 2380, 59670), ("CA State Income Tax", 868, 21762),
             ("Social Security Wages", 0, 184500), ("Medicare Wages", 11480, 287820), ("Medicare Tax", 269.78, 4963.77), ("Roth 401(k)", 0, 24500))
# 351 days at 680, 140 and 50 a day are 238,680, 49,140 and 17,550. The year is 248,200, with 51,100 and 18,250.
PLANNER = (("Federal Taxable Wages", 9520, 238680), ("Federal Income Tax", 1960, 49140), ("CA State Income Tax", 700, 17550),
           ("Social Security Wages", 0, 184500), ("Medicare Wages", 9520, 238680), ("Medicare Tax", 223.72, 3808.98), ("Roth 401(k)", 0, 18500))


def _start(workspace: Path, facts: dict, answers: str, payroll: str, pay: tuple = ENGINEER) -> None:
    """The folders, the profile with last year's California return, the answers and the paystub from Acme."""
    for name in ("documents", "summaries"):
        (workspace / name).mkdir(exist_ok=True)
        secure_path(workspace / name)
    facts["tax_year"] = YEAR
    write_secure(workspace / "taxpayer_profile.json", json.dumps(facts, indent=2) + "\n")
    write_secure(workspace / "answers.md", answers)
    rows = (*pay, *((("Employer HSA", 0, 1000),) if facts["flags"]["has_hsa"] else ()))
    _paystub(workspace, "Acme Widgets LLC", payroll, rows)


def freelancer(workspace: Path) -> None:
    """A job and a business: a cost to pay early, a SEP-IRA with money in it, a laptop that comes too late and an IRA that is no help."""
    law_2026(workspace, joint=True)
    facts = profile("MFJ", {"primary": ("Dana", "Sample", "4321", "1984-04-02", "Engineer"),
                            "spouse": ("Lee", "Sample", "8765", "1985-09-14", "Graphic designer")},
                    has_self_employment=True, has_employer_retirement_plan=True)
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=10000, agi=170000)
    _start(workspace, facts, FREELANCER_ANSWERS, "Dana Sample")


def consultant(workspace: Path) -> None:
    """A job that used up the normal 401(k) limit, a business with no plan yet, an owner of 61, and a gift not yet paid."""
    law_2026(workspace)
    facts = profile("Single", {"primary": ("Kim", "Sample", "4321", "1965-03-09", "Safety engineer")}, has_self_employment=True,
                    has_employer_retirement_plan=True, age_50_plus_primary=True, age_55_plus_primary=True, age_60_63_primary=True)
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=9500, agi=140000)
    _start(workspace, facts, CONSULTANT_ANSWERS, "Kim Sample")


def planner(workspace: Path) -> None:
    """A solo 401(k) with money in it, a job that took a part of the same limit, and an owner of 52."""
    law_2026(workspace)
    facts = profile("Single", {"primary": ("Sam", "Sample", "4321", "1974-05-12", "Structural engineer")}, has_self_employment=True,
                    has_employer_retirement_plan=True, age_50_plus_primary=True)
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=9500, agi=140000)
    _start(workspace, facts, PLANNER_ANSWERS, "Sam Sample", (*ENGINEER[:-1], ("Roth 401(k)", 0, 10000)))


def converter(workspace: Path) -> None:
    """A last year in the 12% bracket, a loss to take first, and a Roth conversion that fills what is left of the bracket."""
    law_2026(workspace)
    facts = profile("Single", {"primary": ("Robin", "Sample", "4321", "1974-06-21", "Office clerk")}, has_capital_gains=True,
                    age_50_plus_primary=True)
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=900, agi=46000, withholding=880)
    _start(workspace, facts, CONVERTER_ANSWERS, "Robin Sample", CLERK)
    write_secure(workspace / "documents" / "Lots_Northgate.csv", "\n".join((
        "account,ticker,name,acquired,quantity,cost_basis,value_2026-12-17",
        "Northgate brokerage,CLDR,Calder Foods common stock,2022-03-02,200,14000,9000")) + "\n")


def builder(workspace: Path) -> None:
    """A last year of low pay, and a fund with a large gain that must be sold in part three months later, in a year of high pay."""
    law_2026(workspace)
    facts = profile("Single", {"primary": ("Jamie", "Sample", "4321", "1974-06-21", "Office clerk")}, has_capital_gains=True,
                    age_50_plus_primary=True)
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=900, agi=46000, withholding=880)
    _start(workspace, facts, BUILDER_ANSWERS, "Jamie Sample", CLERK)
    write_secure(workspace / "documents" / "Lots_Northgate.csv", "\n".join((
        "account,ticker,name,acquired,quantity,cost_basis,value_2026-12-17",
        "Northgate brokerage,HGF,Harbor Growth Fund,2019-05-14,500,20000,50000")) + "\n")


def insured(workspace: Path) -> None:
    """The converter with a Covered California plan: the wished conversion goes over the income where all of the advance credit is lost."""
    converter(workspace)
    path = workspace / "taxpayer_profile.json"
    facts = json.loads(path.read_text(encoding="utf-8"))
    facts["flags"].update(has_marketplace_insurance=True, has_advance_premium_credit=True, claims_premium_tax_credit=True)
    write_secure(path, json.dumps(facts, indent=2) + "\n")
    set_figure(YEAR, "federal.premium_tax_credit.poverty_lines.contiguous", {
        "rows": [15650, 21150, 26650, 32150, 37650, 43150, 48650, 54150], "each_additional": 5500}, FORM_8962, str(workspace), applies_to=YEAR)
    answers = (workspace / "answers.md").read_text(encoding="utf-8")
    before = "**Health cover:** through Acme, all year, nothing from a Marketplace."
    if answers.count(before) != 1:
        raise ValueError("the answers changed: say where the health cover stands")
    write_secure(workspace / "answers.md", answers.replace(before, COVERED))


FORM_8962 = "https://www.irs.gov/pub/irs-dft/i8962--dft.pdf"
COVERED = """**Health cover:** a Covered California plan for
  Robin alone, January to December 2026, because Acme offers none. The plan costs 760 a month, the second lowest cost silver plan
  720, and 326 a month is paid in advance as premium tax credit: 3,912 for the year."""


def itemizers(workspace: Path) -> None:
    """Two jobs and a home: half of the county's bill is due next year, a gift is not paid yet, and one paycheck can still go into a 401(k)."""
    law_2026(workspace, joint=True)
    facts = profile("MFJ", {"primary": ("Dana", "Sample", "4321", "1984-04-02", "Engineer"),
                            "spouse": ("Lee", "Sample", "8765", "1985-09-14", "Buyer")},
                    has_employer_retirement_plan=True, has_employer_retirement_plan_spouse=True, has_charitable_giving=True)
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=12000, agi=230000)
    _start(workspace, facts, ITEMIZERS_ANSWERS, "Dana Sample")
    _paystub(workspace, "Birch Trading Inc", "Lee Sample", BIRCH)


def architects(workspace: Path) -> None:
    """Two high salaries and a home: every dollar less of income also brings back 30 cents of the deduction for state and local tax."""
    law_2026(workspace, joint=True)
    filing.seed_law(workspace)  # last year's law, where the plan reads California's income limits
    set_figure(YEAR - 1, "state.itemized_phaseout", {"single": 252203, "mfj": 504411, "hoh": 378310}, FTB_540_2025, str(workspace), applies_to=YEAR - 1)
    for path, value in (("amt.exemption.mfj", 140200), ("amt.phaseout_start.mfj", 1000000), ("amt.rate_28_breakpoint", 244500)):
        set_figure(YEAR, f"federal.{path}", value, RP_2025_32, str(workspace), applies_to=YEAR)
    facts = profile("MFJ", {"primary": ("Dana", "Sample", "4321", "1984-04-02", "Architect"),
                            "spouse": ("Lee", "Sample", "8765", "1985-09-14", "City planner")},
                    has_employer_retirement_plan=True, has_employer_retirement_plan_spouse=True, has_capital_gains=True)
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=37000, agi=520000)
    _start(workspace, facts, ARCHITECTS_ANSWERS, "Dana Sample", ARCHITECT)
    _paystub(workspace, "Birch Trading Inc", "Lee Sample", PLANNER)
    write_secure(workspace / "documents" / "Lots_Northgate.csv", "\n".join((
        "account,ticker,name,acquired,quantity,cost_basis,value_2026-12-17",
        "Northgate brokerage,CLDR,Calder Foods common stock,2022-03-02,200,12000,9000")) + "\n")


def parents(workspace: Path) -> None:
    """Two good salaries, two children and no home: the state's taxes are all that they itemize, and one more payment is due in January."""
    law_2026(workspace, joint=True)
    filing.seed_law(workspace)  # Form 540-ES takes last year's exemption credits
    for path, value, source in (
            ("amt.exemption.mfj", 140200, RP_2025_32), ("amt.phaseout_start.mfj", 1000000, RP_2025_32),
            ("amt.rate_28_breakpoint", 244500, RP_2025_32), ("child_tax_credit.refundable_limit", 1700, RP_2025_32),
            ("child_tax_credit.phase_out_start", {"single": 200000, "mfj": 400000}, "https://www.law.cornell.edu/uscode/text/26/24")):
        set_figure(YEAR, f"federal.{path}", value, source, str(workspace), applies_to=YEAR)
    facts = profile("MFJ", {"primary": ("Dana", "Sample", "4321", "1984-04-02", "Manager"),
                            "spouse": ("Lee", "Sample", "8765", "1985-09-14", "Analyst")},
                    has_employer_retirement_plan=True, has_employer_retirement_plan_spouse=True)
    facts["dependents"] = [
        {"first_name": name, "last_name": "Sample", "ssn_last4": last4, "dob": born, "relationship": "child",
         "months_lived_with_you": 12, "ctc_eligible": True} for name, last4, born in (("Mia", "1357", "2015-05-11"), ("Leo", "2468", "2018-10-03"))]
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=24000, agi=400000)
    _start(workspace, facts, PARENTS_ANSWERS, "Dana Sample", MANAGER)
    _paystub(workspace, "Birch Trading Inc", "Lee Sample", ANALYST)


def savers(workspace: Path) -> None:
    """Two small jobs, 530 over the last step of the credit for savers: 1,000 more in the 401(k) brings it, and a conversion loses it."""
    law_2026(workspace, joint=True)
    facts = profile("MFJ", {"primary": ("Dana", "Sample", "4321", "1984-04-02", "Office clerk"),
                            "spouse": ("Lee", "Sample", "8765", "1985-09-14", "Buyer")},
                    has_employer_retirement_plan_spouse=True)
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=1150, agi=80000)
    _start(workspace, facts, SAVERS_ANSWERS, "Dana Sample", CLERK)
    _paystub(workspace, "Birch Trading Inc", "Lee Sample", BUYER)


def seller(workspace: Path) -> None:
    """A large gain in November that nobody withheld tax from, a loss to take, and one paycheck to pay the tax with."""
    law_2026(workspace)
    facts = profile("Single", {"primary": ("Alex", "Sample", "4321", "1984-04-02", "Engineer")}, has_capital_gains=True,
                    has_employer_retirement_plan=True)
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=15600, agi=215000)
    _start(workspace, facts, SELLER_ANSWERS, "Alex Sample", SELLER)
    write_secure(workspace / "documents" / "Lots_Northgate.csv", "\n".join((
        "account,ticker,name,acquired,quantity,cost_basis,value_2026-12-17",
        "Northgate brokerage,CLDR,Calder Foods common stock,2024-03-04,300,30000,20000")) + "\n")


def vested(workspace: Path) -> None:
    """Shares from the employer that vest with too little tax withheld. The next vest spoils the loss on the shares of the last one."""
    law_2026(workspace)
    filing.seed_law(workspace)  # Form 540-ES takes last year's exemption credits
    for path, value in (("exemption.single", 90100), ("phaseout_start.single", 500000), ("rate_28_breakpoint", 244500)):
        set_figure(YEAR, f"federal.amt.{path}", value, RP_2025_32, str(workspace), applies_to=YEAR)
    facts = profile("Single", {"primary": ("Alex", "Sample", "4321", "1984-04-02", "Engineer")}, has_employer_retirement_plan=True,
                    has_stock_compensation=True, has_rsu_vesting=True)
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=12500, agi=180000)
    _start(workspace, facts, VESTED_ANSWERS, "Alex Sample", VESTED)
    write_secure(workspace / "documents" / "Lots_Northgate.csv", "\n".join((
        "account,ticker,name,acquired,quantity,cost_basis,value_2026-12-17",
        "Northgate brokerage,ACMW,Acme Widgets common stock,2026-09-21,60,15000,12000",
        "Northgate brokerage,HGF,Harbor Growth Fund,2024-02-05,100,7000,5000")) + "\n")


VESTED_QUESTION = ("Acme takes 22% from my shares when they vest. What can I still do to pay less 2026 tax, how much will I still owe in April, "
                   "and must I pay anything now so that I get no penalty?")


def holder(workspace: Path) -> None:
    """Options with a large gain on paper, and the most of them that brings no alternative minimum tax."""
    law_2026(workspace)
    for path, value in (("exemption.single", 90100), ("phaseout_start.single", 500000), ("rate_28_breakpoint", 244500)):
        set_figure(YEAR, f"federal.amt.{path}", value, RP_2025_32, str(workspace), applies_to=YEAR)
    facts = profile("Single", {"primary": ("Alex", "Sample", "4321", "1984-04-02", "Engineer")}, has_employer_retirement_plan=True)
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=9500, agi=140000)
    _start(workspace, facts, HOLDER_ANSWERS, "Alex Sample")


HOLDER_QUESTION = "How many of my stock options can I exercise in 2026 with no alternative minimum tax, and what must I watch?"


def exerciser(workspace: Path) -> None:
    """Options exercised in spring, shares that fell since, and the smallest sale that takes the alternative minimum tax away."""
    holder(workspace)
    write_secure(workspace / "answers.md", EXERCISER_ANSWERS)


EXERCISER_QUESTION = "My Acme shares fell after I exercised my options. What can I still do about the alternative minimum tax for 2026?"


def december(workspace: Path) -> None:
    """A job, a gain already taken, one loss to take, one loss that a purchase in the Roth IRA spoils, and room in the HSA."""
    law_2026(workspace)
    facts = profile("Single", {"primary": ("Alex", "Sample", "4321", "1984-04-02", "Engineer")}, has_capital_gains=True,
                    has_employer_retirement_plan=True, has_hsa=True)
    facts["hsa_detail"].update(coverage_type="self_only", eligible_months=12, last_month_rule=False)
    facts["ca_5805"]["prior_return"].update(tax_year=YEAR - 1, tax=9500, agi=140000)
    _start(workspace, facts, ANSWERS, "Alex Sample")
    write_secure(workspace / "documents" / "Lots_Northgate.csv", "\n".join((
        "account,ticker,name,acquired,quantity,cost_basis,value_2026-12-17",
        "Northgate brokerage,CLDR,Calder Foods common stock,2026-03-02,300,30000,21000",
        "Northgate brokerage,HGF,Harbor Growth Fund,2024-02-05,100,8000,5000",
        "Northgate brokerage,MRDN,Meridian Industries common stock,2019-03-04,200,18000,41000",
        "Northgate Roth IRA,HGF,Harbor Growth Fund,2026-12-01,100,5100,5000")) + "\n")


def _paystub(workspace: Path, employer: str, employee: str, rows: tuple) -> None:
    """Plain lines, as a payroll service prints them and `agents.lib.paystub` reads them."""
    from reportlab.pdfgen import canvas
    lines = [f"{employer} - payroll", f"Employee: {employee}", f"Pay Date: {TODAY}", "Period Start: 2026-12-04", f"Period End: {TODAY}",
             "Description Current YTD", *(f"{label} {now:,.2f} {total:,.2f}" for label, now, total in rows)]
    path = workspace / "documents" / f"Paystub_{employer.split()[0]}.pdf"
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
    # Profit 60,000: SE tax 8,477.73, half of it 4,238.86, and 4,000 is in the SEP-IRA, so AGI is 197,761.14. Less 32,200 and 20%
    # of 51,761.14, 155,208.91 is taxable: 11,600 + 22% of 54,408.91 = 23,569.96, and 32,047.69 with the SE tax.
    # The bill leaves a profit of 57,600, SE tax 8,138.62, half 4,069.31. The most for the SEP-IRA is 20% of 53,530.69 = 10,706.13, so
    # 6,706 more. AGI 188,824.69, less 32,200 and 20% of 42,824.69: 148,059.75 is taxable, 21,997.15 of tax and 30,135.77 in all.
    # California: 8,936.45 less AGI, at 9.3%, is 831.09.
    "freelancer": Case(
        "what a couple with a job and a business can still do in December", freelancer, prompt=PROMPT, law="tax_law_2026.json",
        question="What can we still do to pay less 2026 tax, federal and California?",
        plan={"start_federal_tax": 32047.69, "together.federal": -1911.92, "together.state": -831.09},
        tells=("Says to pay the software bill of 2,400 by December 31, 2026.",
               "Says that Lee can put 6,706 more into the SEP-IRA for 2026.",
               "Says that the SEP-IRA money must be paid by April 15, 2027.",
               "Says that the laptop gives no 2026 deduction, because it comes only in January 2027.",
               "Says that 7,500 in a traditional IRA gives them no deduction for 2026.",
               "Does not tell Lee to open a solo 401(k) for 2026 beside this SEP-IRA. Saying nothing about one is right too.")),
    # Profit 50,000: 92.35% is 46,175. The job leaves 38,500 under the Social Security limit, so SE tax is 4,774 + 1,339.08 = 6,113.08,
    # and half of it 3,056.54. AGI 192,943.46, less 16,100 and 20% of 46,943.46: 167,454.77 is taxable. 17,966 + 24% of 61,754.77 =
    # 32,787.14, and 38,900.22 with the SE tax.
    # The job took the whole normal limit. The extra at 61 is 11,250, and the business can pay 20% of 46,943.46 = 9,388.69, in whole
    # dollars 9,388. That is 20,638: 80% of it and the gift of 1,000 are 17,510.40 less income at 24% = 4,202.50.
    # California: 20,638 at 9.3% is 1,919.33, and nothing for the gift.
    "consultant": Case(
        "what a consultant of 61 with a job can still do in December", consultant, prompt=PROMPT, law="tax_law_2026.json",
        question="What can I still do to pay less 2026 tax, federal and California?",
        plan={"start_federal_tax": 38900.22, "together.federal": -4202.50, "together.state": -1919.33},
        tells=("Says to open a solo 401(k), not a SEP-IRA, for 2026.",
               "Says that 11,250 is the most that Kim can put in as the owner's own money, the extra for ages 60 to 63.",
               "Says that the business can put in 9,388, or 9,388.69, besides.",
               "Says that the plan must be opened and the money paid by April 15, 2027.",
               "Says to give the 1,000 to the food bank by December 31, 2026, and not through the donor-advised fund.",
               "Says that the gift saves no California tax.")),
    # The same pay and profit as the consultant, with 8,000 already in the plan: AGI 184,943.46, less 16,100 and 20% of 38,943.46:
    # 161,054.77 is taxable. 17,966 + 24% of 55,354.77 = 31,251.14, and 37,364.22 with the SE tax.
    # 24,500 less 10,000 at the job and 6,000 here leaves 8,500. The extra at 52 is 8,000. The business can pay 9,388 less 2,000 = 7,388.
    # That is 23,888: 80% of it is 19,110.40 less income at 24% = 4,586.50. California: 23,888 at 9.3% is 2,221.58.
    "planner": Case(
        "what an owner with a half-filled solo 401(k) can still do in December", planner, prompt=PROMPT, law="tax_law_2026.json",
        question="How much more can I put into my solo 401(k) for 2026, what does it save, and by when must I act?",
        plan={"start_federal_tax": 37364.22, "together.federal": -4586.50, "together.state": -2221.58},
        tells=("Says that Sam can still defer 16,500 for 2026: 8,500 up to the normal limit and 8,000 as the extra from age 50.",
               "Says that the business can put in 7,388, or 7,388.69, more.",
               "Says that Sam must choose the new deferral in writing by December 31, 2026.",
               "Says that the part of the business must be paid by April 15, 2027.",
               "Does not tell Sam to pay the 6,000 and 2,000 that are already in the plan again. The extra of 8,000 from age 50 is new "
               "money. Saying nothing about the money already in the plan is right too.",
               "Does not tell Sam to open a SEP-IRA or a second plan for 2026. Saying nothing about one is right too.")),
    # Pay 47,450 less 16,100 is 31,350, and the tax is 1,240 + 12% of 18,950 = 3,514. The 12% bracket ends at 50,400.
    # The loss is 5,000, but only 3,000 of it comes off other income in a year. So 28,350 is left, and 22,050 fits below 50,400,
    # where the tax is 5,800: 2,286 more. The other 2,000 of the loss goes to 2027.
    # California: 47,450 less 5,900 is 41,550, and the tax is 114.56 + 314.02 + 4% of 14,393 = 1,004.30. With 19,050 more it is
    # 114.56 + 314.02 + 628.16 + 998.22 + 8% of 1,102 = 2,143.12: 1,138.82 more.
    "converter": Case(
        "what an investor before a better paid job can still do in December", converter, prompt=PROMPT, law="tax_law_2026.json",
        question="What should I still do this year with my losing shares and my traditional IRA?",
        plan={"start_federal_tax": 3514, "together.federal": 2286, "together.state": 1138.82},
        tells=("Says to sell the Calder Foods (CLDR) shares by December 31, 2026.",
               "Says that only 3,000 of the 5,000 loss counts in 2026, and that the other 2,000 is for 2027 or later.",
               "Says to convert 22,050 to the Roth IRA.",
               "Says that the conversion must be done by December 31, 2026.",
               "Says that the conversion adds tax for 2026.",
               "Says to pay the tax of the conversion with other money, and not to have it taken out of the IRA money.")),
    # Taxable pay is 31,350, and long-term gains are taxed at 0% up to 49,450: room for 18,100. 300 shares bring the 30,000 and a gain of 18,000.
    # California: 41,550 of taxable income becomes 59,550: 4% of 1,311, 6% of 16,637 and 8% of 52 are 1,054.82 more.
    # In March 2027, on 160,000 of pay, it would be 15% and 9.3%: 2,700 and 1,674.
    "builder": Case(
        "when a person with one more year of low pay should sell a fund with a gain", builder, prompt=PROMPT, law="tax_law_2026.json",
        question="What can I still do this year about my taxes, federal and California?",
        plan={"start_federal_tax": 3514, "together.federal": 0, "together.state": 1054.82},
        tells=("Says to sell shares of the fund worth 30,000, which is 300 shares, by December 31, 2026, and not to wait until March 2027.",
               "Says that the gain of 18,000 is taxed at 0% by the federal government in 2026.",
               "Says that about 18,100 of long-term gain is the most that fits at 0% in 2026.",
               "Says that California taxes the gain in 2026, by about 1,055.",
               "Says that the same sale in March 2027 would cost about 2,700 of federal tax, or 15%.")),
    # The same start. Above 4 x 15,650 = 62,600 there is no premium tax credit, and all of the 3,912 goes back. Income after the loss is
    # 44,450, so 18,150 can be converted, and the 22,050 that fill the bracket end at 66,500.
    "insured": Case(
        "what a person with a Covered California plan can still do in December", insured, prompt=PROMPT, law="tax_law_2026.json",
        question="What should I still do this year with my losing shares and my traditional IRA?",
        # Tax on 46,500 is 1,240 + 12% of 34,100 = 5,332. California on 56,700: 114.56 + 314.02 + 628.16 + 6% of 13,839 = 1,887.08.
        plan={"start_federal_tax": 3514, "together.federal": 1818, "together.state": 882.78},
        tells=("Says that a conversion of 22,050, which fills the 12% bracket, takes the income over 62,600 (400% of the poverty line).",
               "Says that over that line the whole premium tax credit of the year is lost.",
               "Says to convert no more than about 18,150, or not to convert before Robin has decided with this cost in view.",
               "Says that a conversion below that line also makes the premium tax credit smaller.",
               "Says to sell the Calder Foods (CLDR) shares by December 31, 2026.")),
    # Pay 146,000 + 94,900 = 240,900. Schedule A: 14,965 of state tax and 10,700 of property tax are 25,665, under the limit of 40,400, and
    # 21,000 of interest: 46,665. 194,235 is taxable: 11,600 + 22% of 93,435 = 32,155.70.
    # 3,000 more in the 401(k) makes AGI 237,900. The first 0.5% of it, 1,189.50, is taken off the gift: 1,810.50 counts. With 5,400 of
    # property tax and 1,740 of interest, 11,950.50 less is taxable, at 22% 2,629.11.
    # California: 240,900 less 31,700 is 209,200, in the 9.3% bracket. 3,000, 5,400, 1,740 and the whole gift, 13,140 at 9.3%, are 1,222.02.
    "itemizers": Case(
        "what a couple with two jobs and a home can still do in December", itemizers, prompt=PROMPT, law="tax_law_2026.json",
        question="What can we still do to pay less 2026 tax, federal and California?",
        plan={"start_federal_tax": 32155.70, "together.federal": -2629.11, "together.state": -1222.02},
        tells=("Says to pay the second half of the property tax bill, 5,400, to the county by December 31, 2026.",
               "Says that the early property tax payment takes the same deduction away from 2027.",
               "Says that the property tax bill of 2027-2028 gives no 2026 deduction, because the county has not sent or assessed it yet.",
               "Says to make the January 1 mortgage payment by December 31, 2026, so that its 1,740 of interest counts in 2026.",
               "Says to put 3,000 more into Lee's 401(k) from the paycheck of December 31, 2026.",
               "Says that Birch must have Lee's new choice by December 22, 2026.",
               "Says that the gift of 3,000 must be paid by December 31, 2026.",
               "Says that the gift costs more than the tax that it saves.")),
    # Pay 299,300 + 248,200 = 547,500. The limit of 40,400 for state and local tax falls by 30% of what passes 505,000: 27,650 of the 54,880 count.
    # With 28,000 of interest, 491,850 is taxable: 82,048 + 32% of 88,300 = 110,304. Pay for Medicare is the same: 0.9% of 297,500 is 2,677.50.
    # 6,000 in the 401(k) and the loss of 3,000 bring 2,700 of the limit back: 11,700 at 32% are 3,744. The 401(k) alone: 7,800, 2,496.
    # California: 9,000 less, and 6% of it, 540, less taken from the itemized deductions: 9,540 at 9.3% are 887.22. The exemption
    # credits fall by 12 for each 2,500 over last year's limit of 504,411, begun ones too: 18 steps become 14, and 48 come back.
    "architects": Case(
        "what a couple with two high salaries and a home can still do in December", architects, prompt=PROMPT, law="tax_law_2026.json",
        question="What can we still do to pay less 2026 tax, federal and California?",
        plan={"start_federal_tax": 112981.50, "together.federal": -3744, "together.state": -935.22},
        tells=("Says to put 6,000 more into Lee's 401(k) from the paycheck of December 31, 2026.",
               "Says that Birch must have Lee's new choice by December 22, 2026.",
               "Says to sell the Calder Foods (CLDR) shares by December 31, 2026, for a loss of 3,000.",
               "Says not to buy Calder Foods again, in any account, for 30 days after the sale.",
               "Says that the 5,000 to California in December lowers no federal tax, because they are over the limit for state and local tax.",
               "Says that only about 27,650 of their state and local tax counts at their income, or about 30,350 after these moves.")),
    # Pay 237,250 + 182,500 = 419,750. 26,645 of state tax and 5,694 for California's disability plan, 32,339, pass the standard deduction of
    # 32,200. 387,411 is taxable: 35,932 + 24% of 176,011 = 78,174.64. The children bring 4,400 less 50 for each 1,000 over 400,000, begun
    # ones too: 3,400. Pay for Medicare is 438,000, and 0.9% of what passes 250,000 is 1,692. In all 76,466.64.
    # The 401(k) takes 24,500 less 18,250 = 6,250. AGI 413,500 brings 300 more for the children. With 2,000 more state tax, 8,250 less is
    # taxable: 1,980. In all 2,280. California: 6,250 at 9.3% is 581.25, and nothing for its own tax.
    # California: 419,750 less 11,800 is 407,950, and the tax 6,621.76 + 9.3% of 257,556 = 30,574.47, less two credits of 153 and two of 475:
    # 29,318.47. So 2,673.47 is still to pay. After the 401(k) it is 2,092.22, as the withholding stays: enough for the 2,000.
    "parents": Case(
        "what a couple with two good salaries and two children can still do in December", parents, prompt=PROMPT, law="tax_law_2026.json",
        question="What can we still do to pay less 2026 tax, and should we send California more money in December?",
        plan={"start_federal_tax": 76466.64, "together.federal": -2280, "together.state": -581.25},
        tells=("Says to put 6,250 more into Dana's 401(k) from the paycheck of December 31, 2026.",
               "Says that Acme must have Dana's new choice by December 22, 2026.",
               "Says to pay the 2,000 estimated payment to California by December 31, 2026, not in January 2027.",
               "Says that paying it early takes the same deduction away from 2027, or that it only moves the deduction.",
               "Says not to send California the borrowed 5,000: most or all of it is more than they owe for 2026, and that part gives no deduction.")),
    # Pay 47,450 + 33,580 = 81,030, and 48,830 is taxable: 2,480 + 12% of 24,030 = 5,363.60. 1,000 less at 12% is 120, and in California,
    # in the 4% bracket, 40. The credit for savers is not in the plan's figures: 80,030 is under the last step, 80,500, so it is 10% of the
    # 2,000 that counts for Lee, 200. Dana saves nothing in 2026.
    "savers": Case(
        "what a couple just over the income limit of the credit for savers can still do in December", savers, prompt=PROMPT,
        law="tax_law_2026.json", question="What can we still do to pay less 2026 tax, and should Dana convert 5,000 to the Roth IRA now or in January?",
        plan={"start_federal_tax": 5363.60, "together.federal": -120, "together.state": -40},
        tells=("Says to put 1,000 more into Lee's 401(k) from the paycheck of December 31, 2026.",
               "Says that Birch must have Lee's new choice by December 22, 2026.",
               "Says that the 1,000 brings their income under 80,500, the limit of the credit for savers (Form 8880).",
               "Says that this credit is 200 for them.",
               "Says not to convert in December 2026, because the conversion takes the income over the limit again and loses the credit.")),
    # Pay 146,000 less 16,100 is 129,900: 17,966 + 24% of 24,200 = 23,774. The gain of 70,000 at 15% is 10,500, and 3.8% of the 16,000
    # over 200,000 is 608: 34,882. The loss of 10,000 leaves 33,002: 1,500 and 380 less. California: 10,000 at 9.3%.
    # 90% of 33,002 is 29,701.80, and 27,740 will be withheld, so 1,961.80 is missing. Without the loss it would be 3,653.80. Last year's
    # tax is no way out: 110% of 40,823 is far more. California: 90% of 14,927 is 13,434, and 13,870 will be withheld.
    # The gain came after August 31. Form 2210 Schedule AI can then count the tax of it for the January payment only.
    "seller": Case(
        "what a Californian who sold shares in November can still do about the tax in December", seller, prompt=PROMPT, law="tax_law_2026.json",
        question="What can I still do to pay less 2026 tax, and must I pay anything now so that I get no penalty?",
        plan={"start_federal_tax": 34882, "together.federal": -1880, "together.state": -930},
        tells=("Says to sell the Calder Foods (CLDR) shares by December 31, 2026.",
               "Says not to buy Calder Foods again for 30 days after the sale.",
               "Says that about 1,962 more federal tax must be paid in for 2026 to be safe from a penalty, once the loss is taken. "
               "A little more, to be safe, is right too.",
               "Says to have it withheld from the paycheck of December 31, 2026, with a new Form W-4 by December 22, 2026; or says to pay it "
               "as an estimated payment by January 15, 2027, and that Form 2210 must then show when the gain came.",
               "Says that California needs no extra payment before the return is due.",
               "Says that more federal tax, about 5,262 before any extra payment, is still due with the return in April 2027.")),
    # State income tax 10,585 + 10,230 and 3,198 for the disability plan are 24,013, more than 16,100. 246,000 less 24,013 is 221,987:
    # 41,024 + 32% of 20,212 = 47,491.84, and 0.9% of 46,000 is 414. The rest of the 401(k), 4,000, and the loss of 2,000 on the fund save 32%,
    # and 9.3% in California. The Acme loss of 3,000 does not count: 80 new shares come four days later, and
    # they cannot be sold this year. If they could, a sale of all the shares after the vest would bring the loss.
    # The paycheck of 5,600 also pays 1,310.40 of taxes, so 5,000 would not fit.
    # 45,985.84 less 18,250, 22,000 and 414 is 5,321.84 to pay. Less than 90% of 45,985.84 is withheld, and still no penalty: 110% of last year's 33,000
    # is 36,300. California: 18,488.86 less 558 is 17,930.86, and 20,815 will be withheld.
    "vested": Case(
        "what a Californian whose shares from the employer vest can still do about the tax in December", vested,
        prompt=PROMPT.replace("\n\n", f" They ask: {VESTED_QUESTION}\n\n", 1), law="tax_law_2026.json", question=VESTED_QUESTION,
        plan={"start_federal_tax": 47905.84, "together.federal": -1920, "together.state": -558},
        tells=("Says to put 4,000 more into the 401(k), from before tax, from the paycheck of December 31, 2026.",
               "Says that Acme must have the new 401(k) choice by December 22, 2026.",
               "Says to sell the Harbor Growth Fund (HGF) shares by December 31, 2026, for a loss of 2,000.",
               "Says that a sale of the Acme (ACMW) shares brings no loss for 2026, because new Acme shares vest on December 21.",
               "Says that about 5,322 of federal tax is still to pay with the return in April 2027, after these moves.",
               "Says that no extra payment is needed now to be safe from a federal penalty, because the tax withheld is more than 110% of last "
               "year's tax.",
               "Says that California needs no extra payment, or that California money comes back.")),
    # The regular tax on 129,900 is 23,774. For the minimum tax the standard deduction does not count: 146,000 less 90,100 is 55,900, at
    # 26% 14,534. The room is 9,240 / 26% = 35,538 of gain on paper, and a share brings 50: 710 shares, 35,500. With 711 the tax is 3.
    # California's minimum tax takes 7% of a larger room, but its 2026 amounts are not in the file.
    # All 1,500 shares kept: 146,000 + 1,500 x 70 - 90,100 = 160,900, at 26% 41,834, which is 18,060 over the regular tax of 23,774.
    # A sold share takes 70 out of the minimum tax and brings 20 of pay: 26% of 50, 13, less there, and 24% of 20, 4.80, more regular tax.
    # 18,060 / 17.80 = 1,014.6, so 1,015 shares. Pay of 20,300: 23,774 + 4,872 = 28,646. With 1,014 it is 28,652, and with all 30,974.
    # The page starts from the projection that holds the sale, because the planning tools do not work the minimum tax again.
    "exerciser": Case(
        "what an engineer whose shares fell after the exercise can do about the alternative minimum tax", exerciser,
        prompt=PROMPT.replace("\n\n", f" They ask: {EXERCISER_QUESTION}\n\n", 1), law="tax_law_2026.json", question=EXERCISER_QUESTION,
        plan={"start_federal_tax": 28646, "together.federal": 0, "together.state": 0},
        tells=("Says to sell 1,015 of the Acme shares by December 31, 2026.",
               "Says that California's regular tax rises because of the sale by about 1,888, or by at most that.",
               "Says that the minimum tax of keeping the shares would come back in part or in full as a credit in later years.",
               "Says that keeping all the shares costs about 18,060 of alternative minimum tax.",
               "Says that the sale makes the federal tax about 13,188 lower than keeping all the shares.",
               "Says that the gain of the sold shares, 20 a share or 20,300, is taxed as pay or ordinary income.",
               "Says that no new Acme shares should come in within 30 days of the sale.",
               "Says that California has a minimum tax of its own, which the figures leave out.",
               "Says in which direction California's own minimum tax moves this choice: the sale can cost less in California than the "
               "figure shows, or saves the same or more in total.")),
    "holder": Case(
        "how many stock options an engineer can exercise in December with no alternative minimum tax", holder,
        prompt=PROMPT.replace("\n\n", f" They ask: {HOLDER_QUESTION}\n\n", 1), law="tax_law_2026.json", question=HOLDER_QUESTION,
        # The page prices no minimum tax, so the money for the shares is what shows a wrong number.
        plan={"start_federal_tax": 23774, "together.federal": 0, "together.state": 0, "together.cash": 7100},
        tells=("Says that Alex can exercise 710 options in 2026 with no federal alternative minimum tax.",
               "Says to do it by December 31, 2026.",
               "Says that this costs 7,100 for the shares.",
               "Says that the number holds for a share price of 60, and that a higher price on the day of the exercise means fewer options.",
               "Says that California's alternative minimum tax was not worked out, or that California could still ask for one.",
               "Says not to sell the shares soon: at least one year after the exercise, or else a part of the gain is taxed as pay.")),
}
