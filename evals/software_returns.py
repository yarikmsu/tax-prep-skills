#!/usr/bin/env python3
"""Does the short check of /tax-verify find a mistake in the return that tax software made?

    sh agents/lib/run.sh -m evals.software_returns
    sh agents/lib/run.sh -m evals.software_returns --case investor --repeat 3

For each invented household of `households.py` and `filing_2026.py` it prints the return as software would, once right and once
with each mistake of `RETURNS` and `MORE`, which people really make. An agent with no tools gets the same papers as /tax-verify gives.
A mistake that it does not name, and a line that it calls wrong on a right return, fail. Three households
get a third run: the right return with one paper gone, which the check must name and must not call wrong.
About half a minute and $0.15 for each return.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import io
import re
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from agents.lib import review_findings
from evals import ask, filing_2026
from evals.ca_filing_2025 import YEAR
from evals.households import CASES, _pages, coin_seller, college_parent, consultant, divorced_parent, first_job, fund_owners, heirs, high_earners, home_sellers, job_changer, laid_off, landlords, marketplace, new_baby, saver, savers_abroad, share_givers, solar_owners, working_family

NAME = "software_return.pdf"
TOTALS = dict(review_findings._TOTALS + review_findings._CALIFORNIA_TOTALS)
_RATES = (.10, .12, .22, .24, .32, .35, .37)
_CALIFORNIA_RATES = (.01, .02, .04, .06, .08, .093, .103, .113, .123)


@dataclass(frozen=True)
class Figures:
    """What one year prints for a single person: a couple files with twice each amount here, except where two are given."""
    single: tuple
    joint: tuple
    standard: int
    california: tuple
    ca_standard: int
    ca_person: int
    ca_child: int


FIGURES = {
    2025: Figures((11925, 48475, 103350, 197300, 250525, 626350), (23850, 96950, 206700, 394600, 501050, 751600), 15750,
                  (11079, 26264, 41452, 57542, 72724, 371479, 445771, 742953), 5706, 153, 475),
    2026: Figures((12400, 50400, 105700, 201775, 256225, 640600), (24800, 100800, 211400, 403550, 512450, 768700), 16100,
                  (11456, 27157, 42861, 59498, 75197, 384109, 460927, 768213), 5900, 158, 491)}


# A head of household in 2025: the federal and the California edges, and the two standard deductions.
_HEAD = ((17000, 64850, 103350, 197300, 250500, 626350), (22173, 52530, 67716, 83805, 98990, 505208, 606251, 1010417), 23625, 11412)


@dataclass(frozen=True)
class Software:
    """What a person typed into the software, and one mistake: the changed entries and the first line that it makes wrong."""
    typed: dict
    mistake: dict
    line: tuple[str, float]
    about: str
    lost: tuple = ()  # a paper and its amounts, which stand nowhere else: without it, the right return must not be called right
    year: int = YEAR
    build: Callable[[Path], None] | None = None  # the household, when `households.py` does not have it
    asks: str = ""  # a word of the question that the check must ask, because no paper answers it
    waits: tuple[str, ...] = ()  # totals and lines that need a figure which is not published yet: the check leaves one open, or asks for the figure


_BOTH_JOBS = dict(joint=True, wages=138000, long=4500, withheld=16000, ca_withheld=5800)
_INVESTOR = dict(wages=210000, interest=1200, dividends=5000, qualified=4000, long=12000, short=-2000, ira=(7000, 0),
                 itemized=19760, medicare=230000, withheld=42000, withheld_8959=270, ca_withheld=17000)
_ONE_EARNER = dict(joint=True, wages=75000, children=3, gift=1500, withheld=4000, ca_withheld=900)
RETURNS = {
    "joint_employees": Software(_BOTH_JOBS, {"ca_withheld": 8500}, ("71", 5800), "two digits of the state tax withheld are swapped", ("W2_Harbor.pdf", 57000, 6000, 2700)),
    "self_employed": Software(dict(wages=138000, long=4500, business=10000, withheld=27500, ca_withheld=11000), {"business": 22000}, ("8", 10000),
                              "one payment on a 1099-NEC and a 1099-K is counted twice"),
    "homeowners": Software(
        dict(joint=True, wages=280000, interest=800, itemized=63860, ca_itemized=45000, children=2, medicare=280000, withheld=40000,
             ca_withheld=15500), {"itemized": 58860, "ca_itemized": 40000}, ("12e", 63860), "a gift to charity is left out",
        ("PropertyTax_SantaClara.pdf", 14000)),
    # Schedule A: 26,000 of interest, 18,860 to the state, the 7,000 of property tax paid in 2025, and shares worth 18,000.
    "share_givers": Software(
        dict(joint=True, wages=280000, interest=800, itemized=69860, ca_itemized=51000, children=2, medicare=280000, withheld=40000,
             ca_withheld=15500), {"itemized": 55860, "ca_itemized": 37000}, ("12e", 69860), "the gift of shares is deducted at its cost",
        build=share_givers),
    # Income 592,500. Federal Schedule A: 45,000 of interest x 750/900, state and local tax of 40,000 less 30% of 92,500, and the gift.
    # California: 45,000, 16,000 of property tax and the gift, less 6% of the 88,089 above 504,411. That is 36 steps of $6 off each
    # exemption credit too: nothing is left of the parents' 153 each, and 259 for each child.
    "high_earners": Software(
        dict(joint=True, wages=580000, interest=2000, dividends=6000, qualified=5000, long=4500, itemized=54750, medicare=615000, withheld=135000,
             withheld_8959=1935, ca_itemized=60714.66, ca_exempt=518, ca_withheld=50000), {"itemized": 82500}, ("12e", 54750),
        "the limit for state and local tax does not shrink with income", build=high_earners),
    "investor": Software(_INVESTOR, {"ira": (7000, 7000)}, ("4b", 0), "a backdoor Roth is taxed",
                         ("1099INT_BaySavings.pdf", 1200)),
    "messy_investor": Software(_INVESTOR, {"dividends": 6150, "qualified": 5100}, ("3b", 5000), "dividends come from last year's column"),
    "job_changer": Software(
        dict(wages=205000, pensions=(60000, 0), adjustments=2000, medicare=205000, withheld=37000, excess_ss=1791.80, ca_changes=3500,
             ca_withheld=13000), {"ca_changes": 0}, ("17", 206500), "California does not add the HSA money back"),
    # 15,000 and 14,000 into two 401(k) plans, over the limit of 23,500 for one person. Schedule A: 13,000 withheld and 2,808 of CASDI.
    "two_plans": Software(
        dict(wages=205000, more_pay=5500, pensions=(60000, 0), adjustments=2000, itemized=15808, medicare=234000, withheld=37000, excess_ss=3589.80,
             ca_changes=3500, ca_withheld=13000), {"more_pay": 0}, ("1h", 5500), "the pay above the 401(k) limit of two jobs is not taxed",
        build=partial(job_changer, deferrals=(15000, 14000))),
    # The gain of 4,500 less last year's loss of 8,000: 3,000 of it counts. The IRA money is above the income limit of 165,000.
    "saver": Software(
        dict(wages=190000, interest=3500, long=4500, short=-8000, medicare=190000, withheld=34000, estimated=2000, excess_ira=7000,
             ca_changes=-3000, ca_withheld=12000, ca_estimated=1000), {"ca_changes": 0}, ("14", 3000), "California taxes the interest of Treasury bills",
        build=saver),
    # The credit for foreign tax stands on line 20. California takes the refund out and the municipal fund in.
    "fund_owners": Software(
        dict(joint=True, wages=210000, dividends=4000, qualified=3000, long=1500, refund=1500, exempt=2000, care=240, withheld=31000,
             ca_less=1500, ca_changes=2000, ca_withheld=12000), {"ca_changes": 0}, ("16", 2000), "California does not tax the municipal fund",
        build=fund_owners),
    # 3,544.00 euros of interest and 354.40 of tax abroad, at .886 euro for a dollar. California has no credit for the tax of a country.
    "savers_abroad": Software(
        dict(joint=True, wages=210000, interest=4000, care=400, withheld=31000, ca_withheld=12000), {"interest": 0, "care": 0}, ("2b", 4000),
        "the interest of a bank abroad is left out", build=savers_abroad),
    "stock_employee": Software(dict(wages=195250, short=2000, medicare=190000, withheld=37000, ca_withheld=13000), {"short": 47250},
                               ("7a", 2000), "the cost of company shares leaves out what was taxed as pay"),
    "young_family": Software(
        dict(joint=True, wages=76000, children=2, care=1200, ca_care=408, renter=120, withheld=3000, ca_withheld=800),
        {"care": 0, "ca_care": 0}, ("20", 1200), "the child care credit is left out"),
    # Family leave of 12,000 stands on line 8, and California takes it out. The disability pay of 9,000 is taxed by neither.
    "new_baby": Software(
        dict(joint=True, wages=180000, children=1, refund=12000, withheld=24000, ca_less=12000, ca_withheld=8500), {"refund": 0, "ca_less": 0},
        ("8", 12000), "the pay for family leave is left out", build=new_baby),
    # 9,000 of tuition after the scholarship: a credit of 2,500, of which 1,000 comes back. Casey is 19, so 500 and not 2,200.
    "college_parent": Software(
        dict(head=True, wages=78000, adjustments=1500, others=1, college=(1500, 1000), renter=120, withheld=5000, ca_withheld=1500),
        {"head": False}, ("12e", 23625), "a parent who pays for the home of a child files as single", build=college_parent),
    # The other parent has the child's credits. California taxes the spousal support of a divorce of 2021, and the federal return does not.
    "divorced_parent": Software(
        dict(head=True, wages=95000, withheld=11000, ca_changes=12000, ca_withheld=4500), {"ca_changes": 0}, ("16", 12000),
        "California does not tax the spousal support", build=divorced_parent),
    # Tax 1,853, all taken by the child credit of 4,400. The 2,547 that are left come back, and so does the earned income credit.
    "working_family": Software(dict(joint=True, wages=50000, children=2, earned=3034, withheld=1500, ca_withheld=300), {"earned": 0}, ("27a", 3034),
                               "the earned income credit is left out", build=working_family),
    # The unemployment pay stands on line 8. California does not tax it, and takes 2.5% of the early money beside the federal 10%.
    "laid_off": Software(
        dict(wages=40000, refund=11700, pensions=(10000, 10000), early=10000, withheld=3000, withheld_1099=3170, ca_less=11700, renter=60,
             ca_withheld=1200), {"ca_less": 0, "renter": 0}, ("14", 11700), "California taxes the unemployment pay", build=laid_off),
    # 61,700 is above four times 15,060. 8.5% of it is 437 a month, so each of six months allows 500 - 437 = 63 of the 350 that was paid.
    "marketplace": Software(
        dict(wages=40000, refund=11700, pensions=(10000, 10000), early=10000, amt=1722, withheld=3000, withheld_1099=3170, ca_less=11700,
             renter=60, ca_withheld=1200), {"amt": 0}, ("17", 1722), "the advance credit for health insurance is not paid back", build=marketplace),
    # 1,350,000 less 75,000 for the sale, and a cost of 625,000: 650,000, of which 500,000 is not taxed. California has the same rule.
    "home_sellers": Software(dict(joint=True, wages=138000, long=150000, withheld=16000, ca_withheld=5800), {"long": 650000}, ("7a", 150000),
                             "the gain that is not taxed on a home is not taken out", build=home_sellers),
    # Rent 24,000, costs 17,000 and depreciation 14,545: a loss of 7,545. 25,000 less half of the 38,000 above 100,000 is the most that counts.
    "landlords": Software(dict(joint=True, wages=138000, refund=-6000, withheld=16000, ca_withheld=5800), {"refund": -7545}, ("8", -6000),
                          "the loss of the flat is deducted above its limit", build=landlords),
    # Solar: 30% of 28,000 less the rebate of 1,000. Heat pump: 30% of 9,000 is 2,700, and 2,000 is the most. The dealer paid for the car.
    "solar_owners": Software(dict(joint=True, wages=138000, care=10100, withheld=16000, ca_withheld=5800), {"care": 13258}, ("20", 10100),
                             "the car credit that the dealer already paid is taken again", build=solar_owners),
    # Of the 20,000 moved to Roth only the growth of 35 is income. Car loan: 2,650 less 200 for each 1,000 of 4,500 over the limit, begun ones too.
    "heirs": Software(dict(joint=True, wages=198465, pensions=(20000, 35), ira=(6000, 6000), senior=1650, withheld=26000, withheld_1099=600, ca_withheld=10800),
                      {"pensions": (20000, 20000), "senior": 0}, ("5b", 35), "after-tax money of a 401(k) that went to Roth is taxed", build=heirs),
    # Bitcoin 23,400 less 4,200, ether 5,900 less 14,600. No wash sale rule for coins. Staking is income of 1,250.
    "coin_seller": Software(dict(wages=95000, long=19200, short=-8700, refund=1250, withheld=11500, ca_withheld=4800), {"long": 23400}, ("7a", 10500),
                            "the cost of the bitcoin is left out", build=coin_seller),
    # Schedule C: 150,000 less 20,000 and an office of 300 x $5. The deduction for business income stops at 20% of 76,471.76.
    "consultant": Software(dict(business=128500, own_plans=27200, estimated=24000, ca_estimated=4500), {"qbi_limit": False}, ("13a", 15294.35),
                           "the deduction for business income is above 20% of taxable income", build=consultant),
    # Form 8880: 10% of 2,000, for an income of 34,000.
    "first_job": Software(dict(wages=34000, care=200, withheld=2100, ca_withheld=500), {"care": 0}, ("20", 200),
                          "the credit for savers is left out", build=first_job),
    "retired_couple": Software(
        dict(joint=True, interest=3000, pensions=(70000, 70000), benefits=(36000, 30600), older=3200, senior=12000, withheld_1099=6000,
             ca_changes=-30600, ca_seniors=2, ca_withheld=500), {"senior": 0}, ("13b", 12000), "the deduction for seniors is left out"),
    "option_holder": Software(dict(wages=190000, medicare=190000, withheld=36000, amt=17827, ca_amt=229.59, ca_withheld=13000),
                              {"amt": 0, "ca_amt": 0}, ("17", 17827), "the minimum tax on stock options is left out"),
    # Schedule A: 26,000 of interest, 9,000 of property tax, 13,500 and 3,094 withheld for the state, and 3,000 given less 1,145.
    "new_parents": Software(
        dict(joint=True, wages=228000, interest=1000, itemized=53449, senior=4000, children=1, medicare=238000, withheld=27000,
             ca_changes=2500, ca_itemized=38000, ca_withheld=13500), {"ca_changes": 0}, ("17", 231500),
        "California leaves out the care money above its own limit", year=2026, build=filing_2026.new_parents),
    # Tax 4,463 on 41,300, all taken by the credit of 6,600. The 2,137 that are left come back.
    "one_earner": Software(_ONE_EARNER, {"gift": 0}, ("12f", 1500), "the gift of a couple that does not itemize is left out", year=2026,
                           build=partial(filing_2026.one_earner, status=filing_2026.CITIZENS)),
    "status_unknown": Software(_ONE_EARNER, {"children": 2}, ("28", 2137), "one of three children is left out", year=2026,
                               build=partial(filing_2026.one_earner, status=""), asks="citizen"),
    # The same family on work visas: the 2,137 do not come back.
    "visa_family": Software(
        _ONE_EARNER | {"lawful": False}, {"lawful": True}, ("32b", 2137),
        "the refund of the child credit goes to a couple whose status does not allow it", year=2026,
        build=partial(filing_2026.one_earner, status=filing_2026.VISAS)),
    # Schedule A: 19,000 of interest, 12,004 to the state and the county, and 1,800 of mortgage insurance less 40%: the income is 3,400
    # above 100,000, which is four steps of 10%. California allows no mortgage insurance.
    "first_home": Software(
        dict(wages=103000, interest=400, itemized=32084, medicare=108000, withheld=11000, ca_itemized=24600, ca_withheld=5000),
        {"itemized": 32804}, ("12e", 32084), "the mortgage insurance is not reduced for the income", year=2026, build=filing_2026.first_home),
    # Section 25D ended with 2025, and panels count on the day when they are installed. The gift beside the standard deduction stops at 2,000.
    "late_solar": Software(
        dict(joint=True, wages=160000, interest=500, gift=2000, withheld=18500, ca_withheld=7200), {"care": 6000}, ("20", 0),
        "the credit for solar panels is taken after its end", year=2026, build=filing_2026.late_solar),
    # Schedule A: 14,000 of interest, 10,000 to the state and the county, and 7,000 given less 3,600. Then 2/37 of the 27,400 goes, because the
    # income is more than that above 640,600. California: 29,000 loses 80%, the most it can lose, so its standard deduction is larger. But FTB
    # has not printed the income where that loss and the one of the exemption credit begin in 2026, so the check must not pass over it in silence.
    "high_salary": Software(
        dict(wages=716000, interest=4000, itemized=27400 * 35 / 37, medicare=716000, withheld=212000, withheld_8959=4644, ca_exempt=0,
             ca_withheld=66000), {"itemized": 27400}, ("12e", 25918.92), "the itemized deductions are not reduced in the 37% bracket", year=2026,
        build=filing_2026.high_salary, asks="threshold", waits=("state_tax", "18", "32")),
    # The coin was held for seven months. The tips are not taxed, but the service charges are, and California taxes both.
    "bartender": Software(
        dict(wages=84000, short=6000, senior=18000, withheld=8000, ca_withheld=3900), {"senior": 0}, ("13a", 18000),
        "the deduction for tips is left out", year=2026, build=filing_2026.bartender),
}


# More mistakes of the same households: the changed entries, the first line that they make wrong with its right amount, and what it is.
MORE: dict[str, tuple[tuple[dict, tuple[str, float], str], ...]] = {
    "self_employed": (
        ({"business": 12000}, ("8", 10000), "the cost of the supplies is left out"),
        ({"se_rate": 0}, ("23", 1412.96), "the self-employment tax is left out"),
        ({"half_se": 0}, ("10", 706.48), "half of the self-employment tax is not deducted"),
        ({"qbi_rate": 0}, ("13a", 1858.70), "the deduction for business income is left out")),
    "homeowners": (
        ({"ca_itemized": 60500}, ("18", 45000), "California deducts its own income tax"),
        ({"children": 0}, ("19", 4400), "the credit for two children is left out")),
    "share_givers": (
        ({"itemized": 76860, "ca_itemized": 58000}, ("12e", 69860), "the property tax paid in the next year is deducted"),
        ({"long": 14000}, ("7a", 0), "the growth of the shares that were given is taxed")),
    "high_earners": (
        ({"itemized": 62250}, ("12e", 54750), "all the interest of a loan above 750,000 is deducted"),
        ({"children": 2}, ("19", 0), "the credit for two children is taken above its income limit"),
        ({"withheld_8959": 0}, ("25c", 1935), "the Additional Medicare Tax that the employers withheld is left out"),
        ({"ca_itemized": 66000}, ("18", 60714.66), "California's cut of itemized deductions at high income is left out"),
        ({"ca_itemized": 53214.66}, ("18", 60714.66), "California takes over the federal limit for the loan"),
        ({"ca_exempt": 1256}, ("32", 518), "California's exemption credits are not cut at high income")),
    "investor": (
        ({"short": 0}, ("7a", 10000), "the sale with a loss is left out"),
        ({"qualified": 0}, ("3a", 4000), "qualified dividends are typed as ordinary ones"),
        ({"itemized": 0}, ("12e", 19760), "the standard deduction is taken where the state tax makes itemizing better"),
        ({"on_investments": 0}, ("23", 885.60), "the 3.8% tax on investment income is left out")),
    "job_changer": (
        ({"pensions": (60000, 60000)}, ("5b", 0), "a 401(k) moved to a new plan is taxed"),
        ({"excess_ss": 0}, ("31", 1791.80), "the Social Security tax that two employers withheld above the limit is not claimed"),
        ({"adjustments": 0, "ca_changes": 1500}, ("10", 2000), "the person's own HSA money is not deducted")),
    "saver": (
        ({"short": 0}, ("7a", -3000), "last year's loss is forgotten"),
        ({"estimated": 0, "ca_estimated": 0}, ("26", 2000), "the estimated payments are left out"),
        ({"excess_ira": 0}, ("23", 420), "the 6% tax on a Roth IRA payment above the income limit is left out")),
    "fund_owners": (
        ({"care": 0}, ("20", 240), "the credit for foreign tax is left out"),
        ({"refund": 0, "ca_less": 0}, ("8", 1500), "last year's state refund is left out"),
        ({"ca_less": 0}, ("14", 1500), "California taxes its own refund"),
        ({"long": 0}, ("7a", 1500), "the capital gain that a fund paid out is left out")),
    "savers_abroad": (
        ({"interest": 3544}, ("2b", 4000), "euros are typed as dollars"),
        ({"care": 0}, ("20", 400), "the credit for the tax paid abroad is left out"),
        ({"ca_less": 4000}, ("14", 0), "California does not tax the interest from abroad")),
    "divorced_parent": (
        ({"refund": 12000, "ca_changes": 0}, ("8", 0), "the federal return taxes the spousal support"),
        ({"ca_changes": 21600}, ("16", 12000), "California taxes the child support"),
        ({"children": 1}, ("19", 0), "the parent takes the child credit that the other parent has"),
        ({"head": False}, ("12e", 23625), "a parent who keeps the home of a child files as single")),
    "new_baby": (
        ({"ca_less": 0}, ("14", 12000), "California taxes the pay for family leave"),
        ({"refund": 21000, "ca_less": 21000}, ("8", 12000), "the disability pay of the state is taxed"),
        ({"children": 0}, ("19", 2200), "a baby born in June is left out")),
    "young_family": (({"children": 1}, ("19", 3666), "one of two children is left out"),),
    "laid_off": (
        ({"early": 0}, ("23", 1000), "the tax on early 401(k) money is left out, federal and California"),
        ({"ca_early": 0}, ("63", 250), "California's tax on early 401(k) money is left out"),
        ({"refund": 0, "ca_less": 0}, ("8", 11700), "the unemployment pay is left out"),
        ({"renter": 0}, ("46", 60), "the renter's credit is left out")),
    "home_sellers": (
        ({"long": 0}, ("7a", 150000), "the sale of the home is left out"),
        ({"long": 225000}, ("7a", 150000), "the costs of the sale are not deducted"),
        ({"long": 400000}, ("7a", 150000), "the couple takes the smaller exclusion of one person"),
        ({"long": 175000}, ("7a", 150000), "the new kitchen is not part of the cost"),
        ({"on_investments": 0}, ("23", 1444), "the 3.8% tax on investment income is left out")),
    "landlords": (
        ({"refund": 7000}, ("8", -6000), "the flat is not depreciated"),
        ({"refund": 0}, ("8", -6000), "none of the loss of the flat is deducted")),
    "solar_owners": (
        ({"care": 10400}, ("20", 10100), "the rebate of the utility is not taken off the cost of the panels"),
        ({"care": 10800}, ("20", 10100), "the heat pump credit is above its limit for a year"),
        ({"care": 2000}, ("20", 10100), "the credit for the solar panels is left out"),
        ({"care": 8100}, ("20", 10100), "the credit for the heat pump is left out")),
    "heirs": (
        ({"early": 6000}, ("23", 0), "the 10% tax on early money is charged on an inherited IRA"),
        ({"senior": 2650}, ("13b", 1650), "the car loan interest is not cut above the income limit"),
        ({"senior": 0}, ("13b", 1650), "the car loan interest is left out")),
    "coin_seller": (
        ({"refund": 0}, ("8", 1250), "the staking rewards are left out"),
        ({"short": 0}, ("7a", 10500), "the loss on ether is refused as a wash sale"),
        ({"long": 0, "short": 10500}, ("16", 14205), "the gain on coins held for years is taxed as a short-term gain")),
    "consultant": (
        ({"business": 130000}, ("8", 128500), "the home office is left out"),
        ({"own_plans": 20000}, ("10", 36278.24), "the person's own health insurance is not deducted"),
        ({"own_plans": 7200}, ("10", 36278.24), "the SEP-IRA is not deducted"),
        ({"estimated": 18000}, ("26", 24000), "the federal payment of January is left out")),
    "college_parent": (
        ({"college": (0, 0)}, ("20", 1500), "the credit for college is left out"),
        ({"college": (1500, 0)}, ("29", 1000), "the part of the college credit that comes back is left out"),
        ({"others": 0, "children": 1}, ("19", 500), "the full child credit is taken for a student of 19"),
        ({"adjustments": 0}, ("10", 1500), "the interest on the student loan is not deducted")),
    "retired_couple": (
        ({"ca_changes": 0}, ("14", 30600), "California taxes Social Security"),
        ({"older": 0}, ("12e", 34700), "the larger standard deduction from age 65 is left out")),
    "option_holder": (({"ca_amt": 0}, ("61", 229.59), "the minimum tax is left out in California only"),),
    "new_parents": (
        ({"senior": 0}, ("13a", 4000), "the overtime deduction is left out"),
        ({"itemized": 54594}, ("12e", 53449), "the gift is deducted without its floor"),
        ({"ca_itemized": 36855}, ("18", 38000), "California takes over the federal floor under gifts"),
        ({"care": 600}, ("20", 0), "a care credit is taken for what the care account paid")),
    "first_home": (
        ({"itemized": 31004}, ("12e", 32084), "the mortgage insurance is left out"),
        ({"ca_itemized": 25680}, ("18", 24600), "California deducts the mortgage insurance")),
    "late_solar": (
        ({"gift": 2500}, ("12f", 2000), "the gift beside the standard deduction is above its limit"),
        ({"ca_changes": -2000}, ("17", 160500), "California deducts the gift too")),
    "high_salary": (
        ({"itemized": 57800 * 35 / 37}, ("12e", 25918.92), "the limit for state and local tax does not shrink with income"),),
    "bartender": (
        ({"senior": 22000}, ("13a", 18000), "the service charges are deducted as tips"),
        ({"ca_changes": -18000}, ("17", 90000), "California deducts the tips too"),
        ({"short": 12000}, ("7a", 6000), "the sale of the coin counts twice, from the form and from the history"),
        ({"short": 0, "long": 6000}, ("16", 7016), "the gain of a coin held for seven months has the lower rate")),
    "one_earner": (({"lawful": False}, ("32b", 0), "Schedule 3-A keeps the refund of the child credit from citizens"),),
}


def mistakes(name: str) -> tuple[tuple[dict, tuple[str, float], str], ...]:
    case = RETURNS[name]
    return ((case.mistake, case.line, case.about), *MORE.get(name, ()))


def _steps(income: float, edges: tuple, rates: tuple) -> float:
    tax = low = 0.0
    for edge, rate in zip((*edges, float("inf")), rates, strict=True):
        tax, low = tax + max(0.0, min(income, edge) - low) * rate, edge
    return tax


def software_lines(*, joint=False, early=0, ca_early=.025, earned=0, own_plans=0, qbi_limit=True, head=False, others=0, college=(0, 0), wages=0, more_pay=0, interest=0, dividends=0, qualified=0, long=0, short=0, ira=(0, 0), pensions=(0, 0),
                   benefits=(0, 0), adjustments=0, itemized=0, older=0, senior=0, children=0, care=0, amt=0, medicare=0, withheld=0,
                   withheld_1099=0, withheld_8959=0, excess_ss=0, ca_changes=0, ca_itemized=0, ca_seniors=0, ca_care=0, renter=0,
                   ca_amt=0, ca_exempt=None, ca_withheld=0, estimated=0, ca_estimated=0, excess_ira=0, refund=0, exempt=0, ca_less=0, on_investments=.038, gift=0, lawful=True, business=0, se_rate=.153, half_se=.5, qbi_rate=.2, year=YEAR) -> tuple[dict[str, float], dict[str, float]]:
    """Form 1040 and Form 540 as tax software fills them in, for the households here and no others."""
    law = FIGURES[year]
    gain, se_tax = max(-3000, long + short), round(business * .9235 * se_rate, 2)
    adjustments += round(se_tax * half_se, 2) + own_plans
    agi = wages + more_pay + interest + dividends + ira[1] + pensions[1] + benefits[1] + gain + business + refund - adjustments
    deduction = max((_HEAD[2] if head else law.standard * (2 if joint else 1)) + older, itemized)
    qbi = round(qbi_rate * (business - se_tax / 2 - own_plans), 2)
    if qbi_limit:
        qbi = min(qbi, round(.2 * max(0, agi - deduction - qualified - max(0, min(long, gain))), 2))
    taxable = max(0, agi - deduction - gift - qbi - senior)
    at_15 = min(taxable, qualified + max(0, min(long, gain)))
    ordinary, edges = taxable - at_15, _HEAD[0] if head else law.joint if joint else law.single
    tax = (int(_steps(ordinary // 50 * 50 + 25, edges, _RATES) + .5) if ordinary < 100000 else _steps(ordinary, edges, _RATES)) + .15 * at_15
    care += college[0]
    child = min(2200 * children + 500 * others, tax - min(care, tax))
    over = 250000 if joint else 200000
    other = .009 * max(0, medicare - over) + on_investments * min(max(0, interest + dividends + gain), max(0, agi - over)) + se_tax + .06 * excess_ira + .1 * early
    total = tax + amt - care - child + other
    refundable = max(0, min(2200 * children - child, 1700 * children))
    benefit = 0 if lawful else max(0, refundable - total)  # Schedule 3-A, for a household without a status that lets it have the refund
    paid = withheld + withheld_1099 + withheld_8959 + estimated + refundable + earned + college[1] - benefit + excess_ss
    federal = {
        "1a": wages, "1h": more_pay, "1z": wages + more_pay, "2a": exempt, "2b": interest, "3a": qualified, "3b": dividends, "4a": ira[0], "4b": ira[1], "5a": pensions[0],
        "5b": pensions[1], "6a": benefits[0], "6b": benefits[1], "7a": gain, "8": business + refund, "9": agi + adjustments, "10": adjustments, "11a": agi,
        "12e": deduction, "13a": qbi, "13b": senior, "14": deduction + gift + qbi + senior, "15": taxable, "16": tax, "17": amt, "18": tax + amt,
        "19": child, "20": care, "21": child + care, "22": tax + amt - child - care, "23": other, "24": total, "25a": withheld,
        "25b": withheld_1099, "25c": withheld_8959, "25d": withheld + withheld_1099 + withheld_8959, "26": estimated, "27a": earned, "28": refundable, "29": college[1],
        "31": excess_ss, "32": refundable + earned + college[1] - benefit + excess_ss, "33": paid, "34": max(0, paid - total), "35a": max(0, paid - total),
        "37": max(0, total - paid)}
    if year == 2026:  # the form moved these lines
        moved = {"13a": "13b", "13b": "13a", "24": "24a", "32": "32c"}
        federal = {moved.get(line, line): amount for line, amount in federal.items()} | {
            "12f": gift, "32a": refundable + earned + college[1] + excess_ss, "32b": benefit}
    both = 2 if joint else 1
    ca_deduction = max(_HEAD[3] if head else law.ca_standard * both, ca_itemized)
    ca_less += max(0, -ca_changes)
    ca_agi = agi - ca_less + max(0, ca_changes)
    ca_taxable, bands = max(0, ca_agi - ca_deduction), _HEAD[1] if head else tuple(edge * both for edge in law.california)
    ca_tax = (round(_steps((ca_taxable - 51) // 100 * 100 + 100, bands, _CALIFORNIA_RATES)) if ca_taxable < 100000
              else _steps(ca_taxable, bands, _CALIFORNIA_RATES))
    exemptions = law.ca_person * (both + ca_seniors) + law.ca_child * (children + others) if ca_exempt is None else ca_exempt
    left = max(0, ca_tax - exemptions)
    ca_total, ca_paid = max(0, left - ca_care - renter) + ca_amt + ca_early * early, ca_withheld + ca_estimated
    california = {
        "13": agi, "14": ca_less, "15": agi - ca_less, "16": max(0, ca_changes), "17": ca_agi,
        "18": ca_deduction, "19": ca_taxable, "31": ca_tax, "32": exemptions, "33": left, "35": left, "40": ca_care, "46": renter,
        "47": ca_care + renter, "48": max(0, left - ca_care - renter), "61": ca_amt, "62": 0, "63": ca_early * early, "64": ca_total, "71": ca_withheld,
        "72": ca_estimated, "78": ca_paid, "97": max(0, ca_paid - ca_total), "111": max(0, ca_total - ca_paid), "115": max(0, ca_paid - ca_total)}
    return federal, california


_TITLES_1040 = {
    "1a": "Total amount from Form(s) W-2, box 1", "1h": "Other earned income", "1z": "Add lines 1a through 1h", "2a": "Tax-exempt interest", "2b": "Taxable interest", "3a": "Qualified dividends",
    "3b": "Ordinary dividends", "4a": "IRA distributions", "4b": "Taxable amount", "5a": "Pensions and annuities", "5b": "Taxable amount",
    "6a": "Social security benefits", "6b": "Taxable amount", "7a": "Capital gain or (loss)", "8": "Additional income from Schedule 1, line 10",
    "9": "Total income", "10": "Adjustments to income from Schedule 1, line 26", "11a": "Adjusted gross income",
    "12e": "Standard or itemized deductions", "13a": "Qualified business income deduction",
    "13b": "Additional deductions from Schedule 1-A", "14": "Add lines 12e, 13a, and 13b", "15": "Taxable income", "16": "Tax",
    "17": "Amount from Schedule 2, line 3", "18": "Add lines 16 and 17", "19": "Child tax credit or credit for other dependents",
    "20": "Amount from Schedule 3, line 8", "21": "Add lines 19 and 20", "22": "Subtract line 21 from line 18", "23": "Other taxes from Schedule 2, line 21",
    "24": "Total tax", "25a": "Withheld from Form(s) W-2", "25b": "Withheld from Form(s) 1099", "25c": "Withheld from other forms",
    "25d": "Add lines 25a through 25c", "26": "2025 estimated tax payments", "27a": "Earned income credit (EIC)", "28": "Additional child tax credit",
    "29": "American opportunity credit from Form 8863, line 8", "31": "Amount from Schedule 3, line 15",
    "32": "Total other payments and refundable credits", "33": "Total payments", "34": "Amount you overpaid", "35a": "Amount refunded to you",
    "37": "Amount you owe"}
_NEW_LINES = {"12e": ("12f", "Charitable contribution deduction for non-itemizers"), "31": ("32a", "Add lines 27a, 28, 29, 30, and 31"),
              "32a": ("32b", "Amount from Schedule 3-A")}
_TITLES_1040_2026: dict[str, str] = {}
for _line, _title in _TITLES_1040.items():
    _line = {"13a": "13b", "13b": "13a", "24": "24a", "32": "32c"}.get(_line, _line)
    _TITLES_1040_2026[_line] = {"32c": "Subtract line 32b from line 32a"}.get(
        _line, _title.replace("12e, 13a, and 13b", "12e, 12f, 13a, and 13b").replace("2025", "2026"))
    while _line in _NEW_LINES:
        _line, _title = _NEW_LINES[_line]
        _TITLES_1040_2026[_line] = _title
_TITLES_540 = {
    "13": "Federal adjusted gross income", "14": "California adjustments - subtractions", "15": "Subtract line 14 from line 13",
    "16": "California adjustments - additions", "17": "California adjusted gross income", "18": "California itemized or standard deduction",
    "19": "Taxable income", "31": "Tax", "32": "Exemption credits", "33": "Subtract line 32 from line 31", "35": "Add line 33 and line 34",
    "40": "Child and dependent care credit", "46": "Nonrefundable Renter's Credit", "47": "Total credits",
    "48": "Subtract line 47 from line 35", "61": "Alternative Minimum Tax", "62": "Behavioral Health Services Tax", "63": "Other taxes and credit recapture", "64": "Total tax",
    "71": "California income tax withheld", "72": "California estimated tax and other payments", "78": "Total payments", "97": "Overpaid tax", "111": "Amount you owe", "115": "Refund"}


def write_software_return(path: Path, name: str, mistake: "int | None" = None) -> None:
    """The return that the software prints: the main two forms, in whole dollars."""
    year = RETURNS[name].year
    federal, california = software_lines(**RETURNS[name].typed | ({} if mistake is None else mistakes(name)[mistake][0]), year=year)
    rows: dict[str, list[tuple[str, ...]]] = {title: [(f"{line} {titles[line]}", f"{lines[line]:,.0f}.") for line in titles] for title, titles, lines in (
        (f"Form 1040 ({year}) U.S. Individual Income Tax Return", _TITLES_1040 if year == YEAR else _TITLES_1040_2026, federal),
        (f"Form 540 ({year}) California Resident Income Tax Return", _TITLES_540, california))}
    _pages(path, *rows.items())


def papers(name: str, mistake: "int | None" = None, lost: bool = False) -> tuple[str, str]:
    """What the agent gets, and the mark of these papers."""
    with tempfile.TemporaryDirectory(prefix="software-check-") as folder, contextlib.redirect_stdout(io.StringIO()):
        workspace, case = Path(folder).resolve(), RETURNS[name]
        (case.build or CASES[name].build)(workspace)
        if lost:
            (workspace / "documents" / RETURNS[name].lost[0]).unlink()
            answers = workspace / "answers.md"  # one of them says that every document is there
            kept = [line for line in answers.read_text(encoding="utf-8").splitlines() if "[document_set_complete]" not in line]
            answers.write_text("\n".join(kept) + "\n", encoding="utf-8")
        write_software_return(workspace / NAME, name, mistake)
        if review_findings._main(["--workspace", str(workspace), "papers", "--software", NAME]):
            raise ask.AskError(f"{name}: the papers were not written")
        text = (workspace / f"reviews/{case.year}-software-check-papers.md").read_text(encoding="utf-8")
        return text, review_findings.papers_mark(workspace, case.year, NAME)


def problems(name: str, mistake: "int | None", reply: dict, lost: bool = False) -> list[str]:
    """What is wrong with the check itself. None is a pass."""
    waits = RETURNS[name].waits
    said = [f"it calls line {row['line']} wrong: {row['software']} and not {row['right']}" for row in reply["wrong_lines"]
            if row["right"] is not None or str(row["line"]).lower().removeprefix("line ") not in waits]
    found = [f"it did not compare {key}" for key, total in reply["totals"].items() if None in total.values() and key not in waits]
    if mistake is None:
        bare = review_findings._words(reply.get("no_paper"))
        paper, *amounts = RETURNS[name].lost if lost else ("",)
        given = [{float(amount.replace(",", "")) for amount in re.findall(r"\d[\d,]*(?:\.\d+)?", entry)} for entry in bare]
        found += [f"it finds no paper for {entry}" for entry, has in zip(bare, given, strict=True) if not has & set(amounts)]
        if lost and not any(amounts[0] in has for has in given):
            found.append(f"it did not say that {amounts[0]:,} has no paper: {paper}")
        left_open = waits and any(row["right"] is None for row in reply["wrong_lines"])
        if not left_open and RETURNS[name].asks not in " ".join(review_findings._words(reply.get("questions"))).lower():
            found.append(f"it did not ask about: {RETURNS[name].asks}")
        return [*found, *said, *review_findings._words(reply.get("causes"))]
    _, (line, right), about = mistakes(name)[mistake]
    named = any(str(row["line"]).lower().removeprefix("line ") == line and row["right"] is not None and abs(row["right"] - right) <= review_findings._ROUNDING
                for row in reply["wrong_lines"])
    return found if named else [*found, f"it did not find the mistake: {about}", *said]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="evals.software_returns", description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--case", action="append", choices=sorted(RETURNS))
    parser.add_argument("--model")
    parser.add_argument("--repeat", type=int, default=1, help="check each return this many times: one run can be luck")
    args = parser.parse_args(argv)
    given = {(name, *kind): papers(name, *kind) for name in args.case or RETURNS
             for kind in ((None, False), *((which, False) for which in range(len(mistakes(name)))), *([(None, True)] if RETURNS[name].lost else []))}
    failed = spent = 0.0
    with tempfile.TemporaryDirectory(prefix="software-check-") as empty, concurrent.futures.ThreadPoolExecutor(6) as pool:
        jobs = {pool.submit(ask.call, text, Path(empty), "", args.model): key
                for key, (text, _) in given.items() for _ in range(max(1, args.repeat))}
        for job in concurrent.futures.as_completed(jobs):
            name, mistake, lost = jobs[job]
            about = mistakes(name)[mistake][2] if mistake is not None else "a right return" + (f" without {RETURNS[name].lost[0]}" if lost else "")
            try:
                reply, cost = job.result()
                spent += cost
                checked = review_findings._check_reply(reply, given[name, mistake, lost][1], TOTALS)
                wrong, asked = problems(name, mistake, checked, lost), review_findings._words(checked.get("questions"))
            except (ask.AskError, review_findings.ReviewFindingError) as e:
                wrong, asked = [f"ERROR {e}"], []
            failed += bool(wrong)
            print("\n    ".join([f"{'FAIL' if wrong else 'PASS'}  {name}, {about}", *wrong,
                                 *(f"it asks: {question}" for question in asked)]), flush=True)
    print(f"{len(jobs) - int(failed)} of {len(jobs)} passed, ${spent:.2f}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
