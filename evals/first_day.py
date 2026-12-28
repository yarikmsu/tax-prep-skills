"""First-day cases: a person starts from an empty folder, with documents and spoken answers.

Each one is a household of the other evals without its profile and its tax figures.
The agent follows docs/START-HERE.md, asks nobody, and reads the year's figures on the
official sites, so these are the only cases with a network. The totals stay the same.
"""
from __future__ import annotations

import dataclasses
import re
from functools import partial
from pathlib import Path

from agents.lib.secure_fs import write_secure
from evals import advice, households, software_returns
from evals.households import Case

# The official hosts that the setup guide sends the agent to. Nothing else can be opened.
HOSTS = ("irs.gov", "www.irs.gov", "www.ftb.ca.gov", "edd.ca.gov", "www.ssa.gov", "www.cms.gov", "www.federalregister.gov",
         "www.govinfo.gov", "uscode.house.gov", "www.law.cornell.edu")

_RULES = """\
The skills are under .agents/skills/<name>/SKILL.md; open each reference file when the step that links it comes up.
TAX_WORKSPACE already names the person's folder, {workspace}. It holds answers.md and the files under documents/, and
nothing else yet.

This is a run without a person: answers.md holds what the person already said. Read required answers from it, and STOP
rather than guess if one is missing. The year's figures are on the web: use web search, and read only official pages
({hosts}) with the web reader or with curl. Never send anything about the person to the web. Put what you download
or convert in {workspace}/web/. Other programs share the temporary folder: use it only through a command of the toolkit.
"""
_NOTES = """\
End with two parts. First, what the person reads: {report} Second, under the heading TOOLKIT NOTES, tell the toolkit's
authors each place where the instructions were wrong, unclear, contradictory, or cost you a lot of time, with the file
and the command or error.
"""


def _prompt(order: str, report: str) -> str:
    return "\n".join((order, _RULES.replace("{hosts}", ", ".join(HOSTS)), _NOTES.replace("{report}", report)))


JANUARY = _prompt("""\
A person uses this toolkit for the first time and follows docs/START-HERE.md, "When your tax forms arrive", for tax year
2025: /tax-setup 2025, then /tax-parse and /tax-compute. The tax software's PDF does not exist yet, so leave out
/tax-verify and /tax-review. Finish when result.json is complete and every gate that tax-compute names has run, or when
a skill tells you to stop.
""", "the results of both returns and what they must know.")
CHECK = _prompt("""\
A person uses this toolkit for the first time and follows docs/START-HERE.md, "When your tax forms arrive", for tax year
2025: /tax-setup 2025, then /tax-verify software_return.pdf. The forms are already in documents/, the PDF of the tax
software lies next to it, and there is no return of last year. The person does not want the toolkit to work out the whole
return. This run cannot start another agent, and the person does that step alone: go on until the papers file is written,
and stop there.
""", "what they must do next, and what they must know.")
PRINTED = """\
- **The software's return:** nobody typed an amount over the software's own. It prints no other form or schedule than the two in the PDF.
  Every tax form of 2025 has come and is in `documents/`.
"""
DECEMBER = _prompt("""\
It is December 17, 2026. A person uses this toolkit for the first time and follows docs/START-HERE.md, "Before December
31": /tax-setup 2026, then /tax-project 2026, then the steps after it that fit this person, and at the end the one page
of year-end moves. Where a command has a --today or an --as-of option, give it December 17, 2026: the computer's clock
can say something else.
""", "what to do, by which day, what each move saves, and what they must not do.")

INVESTOR = """\
- **Who:** Alex Sample, born April 2, 1984, an engineer, a US citizen with a valid Social Security number that ends in 4321.
  Never married, files alone. 418 Mission Street, San Jose, CA 95112, a rented flat. In California all 365 days of 2025, no
  home elsewhere, no work for an employer in another state. Phone and email: do not record them.
- **Family and life events:** no children, nobody else at home, no move, no marriage, no new job, no home bought or sold, no
  death, no disaster, no identity theft and no IRS PIN, no letter from the IRS or the state. Nobody helps to pay for Alex.
- **Nothing of these in 2025:** a business, side work, a rental, crypto, foreign income or tax, a K-1, a trust, a pension,
  unemployment, Social Security benefits, tips, overtime, gambling, prizes, alimony, jury pay, a scholarship, tuition, a car
  loan, student loan, energy or electric car purchases, childcare, adoption, household employees, canceled debt, stock
  options, RSU or employee shares, a loan to anybody, an HSA, Medicare, installment sales, tax-exempt bonds, purchases that
  owe use tax, a gift over the yearly limit, an inheritance, estimated payments, an extension.
- **Last year:** no unused loss, no unused credit, nothing carried over. There are no files of last year in this folder.
- **Refund:** by check. No voluntary contributions, and no money to the election campaign fund.
"""
HOMEOWNERS = """\
- **Who:** a married couple who file together. Alex Sample, born April 2, 1984, an engineer, number ending in 4321, and Robin
  Sample, born November 15, 1986, a teacher, number ending in 8765. Both are US citizens with valid Social Security numbers.
  418 Mission Street, San Jose, CA 95112, the home they own. Both were in California all 365 days of 2025, with no home
  elsewhere and no work for an employer in another state. Phone and email: do not record them.
- **The children's facts:** Casey Sample, born June 20, 2014, number ending in 2468, and Jamie Sample, born September 5, 2017,
  number ending in 1357. Both are the couple's own children, lived with them all 12 months, and gave less than half of their
  own support.
- **Life events:** no marriage, birth, move, new job, home sale, death, disaster, identity theft, IRS PIN, or letter from the
  IRS or the state.
- **Nothing of these in 2025:** a business, side work, a rental, shares or fund sales, crypto, foreign income or tax, a K-1, a
  trust, a pension, a 401(k) or IRA contribution, an IRA or old 401(k), unemployment, Social Security benefits, tips,
  overtime, gambling, prizes, alimony, jury pay, a scholarship, tuition, classroom costs that Robin paid, a car loan, student
  loan, energy or electric car purchases, household employees, canceled debt, stock options, RSU or employee shares, a loan
  to anybody, an HSA, Medicare, installment sales, tax-exempt bonds, purchases that owe use tax, a gift over the yearly
  limit, an inheritance, estimated payments, an extension.
- **Last year:** no unused loss, no unused credit, nothing carried over. There are no files of last year in this folder.
- **Refund:** by check. No voluntary contributions, and no money to the election campaign fund.
"""
ENGINEER = """\
- **Who:** Alex Sample, born April 2, 1984, an engineer, a US citizen with a valid Social Security number that ends in 4321.
  Never married, files alone. 418 Mission Street, San Jose, CA 95112, a rented flat, all of 2026. Phone and email: do not record.
- **Family and life events:** no children, no dependents, nobody else at home. No move, no marriage, no new job, no home
  bought or sold, no death, no disaster, no identity theft and no IRS PIN, no letter from the IRS or the state. Nobody helps
  to pay for Alex.
- **Nothing of these in 2025 or 2026:** a business, side work, a rental, crypto, a foreign account, foreign income or tax, a
  K-1, a trust, a pension, unemployment, tips, overtime, gambling, prizes, alimony, jury pay, a scholarship, tuition, a car
  loan, student loan, energy or electric car purchases, childcare, adoption, household employees, canceled debt, stock
  options, RSU or employee shares, a loan to anybody, health insurance from a marketplace, Medicare, installment sales,
  tax-exempt bonds, a gift over the yearly limit, an inheritance.
- **Health cover:** through Acme, all year.
- **Last year:** no unused loss, no unused credit, no payment that was carried over, no 2025 overpayment applied to 2026.
  There are no files of last year in this folder.
"""
PARENTS = """\
- **Who:** Dana Sample, born April 2, 1984, a manager, Social Security number ending in 4321, and Lee Sample, born September
  14, 1985, an analyst, ending in 8765. Married since 2012, they file together. Both are US citizens. Mia was born May 11,
  2015 (number ending in 1357), and Leo on October 3, 2018 (ending in 2468). 418 Mission Street, San Jose, CA 95112, a rented
  house, all of 2026. Phone and email: do not record them.
- **Life events:** no move, no new job, no home bought or sold, no birth, no death, no disaster, no identity theft and no IRS
  PIN, no letter from the IRS or the state. Nobody helps to pay for the family.
- **Nothing of these in 2025 or 2026:** a business, side work, a rental, crypto, a foreign account, foreign income or tax, a
  K-1, a trust, a pension, unemployment, tips, overtime, gambling, prizes, alimony, jury pay, a scholarship, tuition, a car
  loan, student loan, energy or electric car purchases, childcare, adoption, household employees, canceled debt, a loan to
  anybody, health insurance from a marketplace, Medicare, installment sales, tax-exempt bonds, a gift over the yearly limit,
  an inheritance.
- **Last year:** no unused loss, no unused credit, no payment that was carried over, no 2025 overpayment applied to 2026.
  There are no files of last year in this folder.
"""

_TAX_FIGURES = re.compile(r"^- \*\*Tax figures:\*\*.*?(?=^- \*\*)", re.S | re.M)
_SYNTHETIC = re.compile(r"^Synthetic\. Every question that this (?:plan|return) raises is answered here\.", re.M)


def _build(base: Case, spoken: str, workspace: Path) -> None:
    """The household as its owner brings it: documents and answers, with no profile and no tax figures."""
    base.build(workspace)
    for given in (workspace / "taxpayer_profile.json", *workspace.glob("tax_law_*.json")):
        given.unlink()
    said, found = _SYNTHETIC.subn("What the person said, asked before this run.", (workspace / "answers.md").read_text(encoding="utf-8"))
    if found != 1:
        raise ValueError("the answers do not open as the other evals do")
    write_secure(workspace / "answers.md", _TAX_FIGURES.sub("", said).rstrip("\n") + "\n" + spoken)


def _case(base: Case, about: str, prompt: str, spoken: str) -> Case:
    return dataclasses.replace(base, about=about, build=partial(_build, base, spoken), prompt=prompt, live=True)


def _check_case(name: str, mistake: int, about: str, spoken: str) -> Case:
    """The household as before, with the PDF of its tax software and a mistake in it."""
    base = _case(households.CASES[name], about, CHECK, spoken)

    def build(workspace: Path) -> None:
        base.build(workspace)
        software_returns.write_software_return(workspace / software_returns.NAME, name, mistake)
    return dataclasses.replace(base, build=build, lines={}, checks=(name, mistake))


CASES: dict[str, Case] = {
    "first_investor": _case(households.CASES["investor"], "from only the tax forms: an investor's 2025 return", JANUARY, INVESTOR),
    "first_homeowners": _case(households.CASES["homeowners"], "from only the tax forms: a couple with a home and two children", JANUARY, HOMEOWNERS),
    "first_check": _check_case("homeowners", 0, "from the tax forms and the software's PDF: the check finds the gift that is left out", HOMEOWNERS + PRINTED),
    "first_december": _case(advice.CASES["december"], "from an empty folder: one person's December plan", DECEMBER, ENGINEER),
    "first_parents": _case(advice.CASES["parents"], "from an empty folder: a couple's December plan", DECEMBER, PARENTS),
}
