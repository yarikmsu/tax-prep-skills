#!/usr/bin/env python3
"""Does the short check of /tax-verify find a mistake in the return that tax software made?

    sh agents/lib/run.sh -m evals.software_returns
    sh agents/lib/run.sh -m evals.software_returns --case investor --repeat 3

For each invented household of `households.py` it prints the return as software would, once right and once
with a mistake that people really make. An agent with no tools gets the same papers as /tax-verify gives.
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
from dataclasses import dataclass
from pathlib import Path

from agents.lib import review_findings
from evals import ask
from evals.ca_filing_2025 import YEAR
from evals.households import CASES, _pages

NAME = "software_return.pdf"
TOTALS = dict(review_findings._TOTALS + review_findings._CALIFORNIA_TOTALS)
_RATES = (.10, .12, .22, .24, .32, .35, .37)
_SINGLE = (11925, 48475, 103350, 197300, 250525, 626350)
_JOINT = (23850, 96950, 206700, 394600, 501050, 751600)
_CALIFORNIA_RATES = (.01, .02, .04, .06, .08, .093, .103, .113, .123)
_CALIFORNIA = (11079, 26264, 41452, 57542, 72724, 371479, 445771, 742953)


@dataclass(frozen=True)
class Software:
    """What a person typed into the software, and one mistake: the changed entries and the first line that it makes wrong."""
    typed: dict
    mistake: dict
    line: tuple[str, float]
    about: str
    lost: tuple = ()  # a paper and its amounts, which stand nowhere else: without it, the right return must not be called right


_BOTH_JOBS = dict(joint=True, wages=138000, long=4500, withheld=16000, ca_withheld=5800)
_INVESTOR = dict(wages=210000, interest=1200, dividends=5000, qualified=4000, long=12000, short=-2000, ira=(7000, 0),
                 itemized=19760, medicare=230000, withheld=42000, withheld_8959=270, ca_withheld=17000)
RETURNS = {
    "joint_employees": Software(_BOTH_JOBS, {"ca_withheld": 8500}, ("71", 5800), "two digits of the state tax withheld are swapped", ("W2_Harbor.pdf", 57000, 6000, 2700)),
    "homeowners": Software(
        dict(joint=True, wages=280000, interest=800, itemized=63860, ca_itemized=45000, children=2, medicare=280000, withheld=40000,
             ca_withheld=15500), {"itemized": 58860, "ca_itemized": 40000}, ("12e", 63860), "a gift to charity is left out",
        ("PropertyTax_SantaClara.pdf", 14000)),
    "investor": Software(_INVESTOR, {"ira": (7000, 7000)}, ("4b", 0), "a backdoor Roth is taxed",
                         ("1099INT_BaySavings.pdf", 1200)),
    "messy_investor": Software(_INVESTOR, {"dividends": 6150, "qualified": 5100}, ("3b", 5000), "dividends come from last year's column"),
    "job_changer": Software(
        dict(wages=205000, pensions=(60000, 0), adjustments=2000, medicare=205000, withheld=37000, excess_ss=1791.80, ca_changes=3500,
             ca_withheld=13000), {"ca_changes": 0}, ("17", 206500), "California does not add the HSA money back"),
    "stock_employee": Software(dict(wages=195250, short=2000, medicare=190000, withheld=37000, ca_withheld=13000), {"short": 47250},
                               ("7a", 2000), "the cost of company shares leaves out what was taxed as pay"),
    "young_family": Software(
        dict(joint=True, wages=76000, children=2, care=1200, ca_care=408, renter=120, withheld=3000, ca_withheld=800),
        {"care": 0, "ca_care": 0}, ("20", 1200), "the child care credit is left out"),
    "retired_couple": Software(
        dict(joint=True, interest=3000, pensions=(70000, 70000), benefits=(36000, 30600), older=3200, senior=12000, withheld_1099=6000,
             ca_changes=-30600, ca_seniors=2, ca_withheld=500), {"senior": 0}, ("13b", 12000), "the deduction for seniors is left out"),
    "option_holder": Software(dict(wages=190000, medicare=190000, withheld=36000, amt=17827, ca_amt=229.59, ca_withheld=13000),
                              {"amt": 0, "ca_amt": 0}, ("17", 17827), "the minimum tax on stock options is left out"),
}


def _steps(income: float, edges: tuple, rates: tuple) -> float:
    tax = low = 0.0
    for edge, rate in zip((*edges, float("inf")), rates, strict=True):
        tax, low = tax + max(0.0, min(income, edge) - low) * rate, edge
    return tax


def software_lines(*, joint=False, wages=0, interest=0, dividends=0, qualified=0, long=0, short=0, ira=(0, 0), pensions=(0, 0),
                   benefits=(0, 0), adjustments=0, itemized=0, older=0, senior=0, children=0, care=0, amt=0, medicare=0, withheld=0,
                   withheld_1099=0, withheld_8959=0, excess_ss=0, ca_changes=0, ca_itemized=0, ca_seniors=0, ca_care=0, renter=0,
                   ca_amt=0, ca_withheld=0) -> tuple[dict[str, float], dict[str, float]]:
    """Form 1040 and Form 540 of 2025 as tax software fills them in, for the households here and no others."""
    gain = long + short
    agi = wages + interest + dividends + ira[1] + pensions[1] + benefits[1] + gain - adjustments
    deduction = max((31500 if joint else 15750) + older, itemized)
    taxable = max(0, agi - deduction - senior)
    at_15 = min(taxable, qualified + max(0, min(long, gain)))
    ordinary, edges = taxable - at_15, _JOINT if joint else _SINGLE
    tax = (round(_steps(ordinary // 50 * 50 + 25, edges, _RATES)) if ordinary < 100000 else _steps(ordinary, edges, _RATES)) + .15 * at_15
    child = min(2200 * children, tax - min(care, tax))
    over = 250000 if joint else 200000
    other = .009 * max(0, medicare - over) + .038 * min(max(0, interest + dividends + gain), max(0, agi - over))
    total = tax + amt - care - child + other
    refundable = min(2200 * children - child, 1700 * children)
    paid = withheld + withheld_1099 + withheld_8959 + refundable + excess_ss
    federal = {
        "1a": wages, "1z": wages, "2b": interest, "3a": qualified, "3b": dividends, "4a": ira[0], "4b": ira[1], "5a": pensions[0],
        "5b": pensions[1], "6a": benefits[0], "6b": benefits[1], "7a": gain, "8": 0, "9": agi + adjustments, "10": adjustments, "11a": agi,
        "12e": deduction, "13a": 0, "13b": senior, "14": deduction + senior, "15": taxable, "16": tax, "17": amt, "18": tax + amt,
        "19": child, "20": care, "21": child + care, "22": tax + amt - child - care, "23": other, "24": total, "25a": withheld,
        "25b": withheld_1099, "25c": withheld_8959, "25d": withheld + withheld_1099 + withheld_8959, "26": 0, "28": refundable,
        "31": excess_ss, "32": refundable + excess_ss, "33": paid, "34": max(0, paid - total), "35a": max(0, paid - total),
        "37": max(0, total - paid)}
    both = 2 if joint else 1
    ca_deduction = max(5706 * both, ca_itemized)
    ca_taxable, bands = max(0, agi + ca_changes - ca_deduction), tuple(edge * both for edge in _CALIFORNIA)
    ca_tax = (round(_steps((ca_taxable - 51) // 100 * 100 + 100, bands, _CALIFORNIA_RATES)) if ca_taxable < 100000
              else _steps(ca_taxable, bands, _CALIFORNIA_RATES))
    exemptions = 153 * (both + ca_seniors) + 475 * children
    left = max(0, ca_tax - exemptions)
    ca_total = max(0, left - ca_care - renter) + ca_amt
    california = {
        "13": agi, "14": max(0, -ca_changes), "15": agi - max(0, -ca_changes), "16": max(0, ca_changes), "17": agi + ca_changes,
        "18": ca_deduction, "19": ca_taxable, "31": ca_tax, "32": exemptions, "33": left, "35": left, "40": ca_care, "46": renter,
        "47": ca_care + renter, "48": max(0, left - ca_care - renter), "61": ca_amt, "62": 0, "64": ca_total, "71": ca_withheld,
        "78": ca_withheld, "97": max(0, ca_withheld - ca_total), "111": max(0, ca_total - ca_withheld), "115": max(0, ca_withheld - ca_total)}
    return federal, california


_TITLES_1040 = {
    "1a": "Total amount from Form(s) W-2, box 1", "1z": "Add lines 1a through 1h", "2b": "Taxable interest", "3a": "Qualified dividends",
    "3b": "Ordinary dividends", "4a": "IRA distributions", "4b": "Taxable amount", "5a": "Pensions and annuities", "5b": "Taxable amount",
    "6a": "Social security benefits", "6b": "Taxable amount", "7a": "Capital gain or (loss)", "8": "Additional income from Schedule 1, line 10",
    "9": "Total income", "10": "Adjustments to income from Schedule 1, line 26", "11a": "Adjusted gross income",
    "12e": "Standard or itemized deductions", "13a": "Qualified business income deduction",
    "13b": "Additional deductions from Schedule 1-A", "14": "Add lines 12e, 13a, and 13b", "15": "Taxable income", "16": "Tax",
    "17": "Amount from Schedule 2, line 3", "18": "Add lines 16 and 17", "19": "Child tax credit or credit for other dependents",
    "20": "Amount from Schedule 3, line 8", "21": "Add lines 19 and 20", "22": "Subtract line 21 from line 18", "23": "Other taxes from Schedule 2, line 21",
    "24": "Total tax", "25a": "Withheld from Form(s) W-2", "25b": "Withheld from Form(s) 1099", "25c": "Withheld from other forms",
    "25d": "Add lines 25a through 25c", "26": "2025 estimated tax payments", "28": "Additional child tax credit", "31": "Amount from Schedule 3, line 15",
    "32": "Total other payments and refundable credits", "33": "Total payments", "34": "Amount you overpaid", "35a": "Amount refunded to you",
    "37": "Amount you owe"}
_TITLES_540 = {
    "13": "Federal adjusted gross income", "14": "California adjustments - subtractions", "15": "Subtract line 14 from line 13",
    "16": "California adjustments - additions", "17": "California adjusted gross income", "18": "California itemized or standard deduction",
    "19": "Taxable income", "31": "Tax", "32": "Exemption credits", "33": "Subtract line 32 from line 31", "35": "Add line 33 and line 34",
    "40": "Child and dependent care credit", "46": "Nonrefundable Renter's Credit", "47": "Total credits",
    "48": "Subtract line 47 from line 35", "61": "Alternative Minimum Tax", "62": "Behavioral Health Services Tax", "64": "Total tax",
    "71": "California income tax withheld", "78": "Total payments", "97": "Overpaid tax", "111": "Amount you owe", "115": "Refund"}


def write_software_return(path: Path, name: str, mistake: bool) -> None:
    """The return that the software prints: the main two forms, in whole dollars."""
    case = RETURNS[name]
    federal, california = software_lines(**case.typed | (case.mistake if mistake else {}))
    rows: dict[str, list[tuple[str, ...]]] = {title: [(f"{line} {titles[line]}", f"{lines[line]:,.0f}.") for line in titles] for title, titles, lines in (
        (f"Form 1040 ({YEAR}) U.S. Individual Income Tax Return", _TITLES_1040, federal),
        (f"Form 540 ({YEAR}) California Resident Income Tax Return", _TITLES_540, california))}
    _pages(path, *rows.items())


def papers(name: str, mistake: bool, lost: bool = False) -> tuple[str, str]:
    """What the agent gets, and the mark of these papers."""
    with tempfile.TemporaryDirectory(prefix="software-check-") as folder, contextlib.redirect_stdout(io.StringIO()):
        workspace = Path(folder).resolve()
        CASES[name].build(workspace)
        if lost:
            (workspace / "documents" / RETURNS[name].lost[0]).unlink()
            answers = workspace / "answers.md"  # one of them says that every document is there
            kept = [line for line in answers.read_text(encoding="utf-8").splitlines() if "[document_set_complete]" not in line]
            answers.write_text("\n".join(kept) + "\n", encoding="utf-8")
        write_software_return(workspace / NAME, name, mistake)
        if review_findings._main(["--workspace", str(workspace), "papers", "--software", NAME]):
            raise ask.AskError(f"{name}: the papers were not written")
        text = (workspace / f"reviews/{YEAR}-software-check-papers.md").read_text(encoding="utf-8")
        return text, review_findings.papers_mark(workspace, YEAR, NAME)


def problems(name: str, mistake: bool, reply: dict, lost: bool = False) -> list[str]:
    """What is wrong with the check itself. None is a pass."""
    said = [f"it calls line {row['line']} wrong: {row['software']} and not {row['right']}" for row in reply["wrong_lines"]]
    found = [f"it did not compare {key}" for key, total in reply["totals"].items() if None in total.values()]
    if not mistake:
        bare = review_findings._words(reply.get("no_paper"))
        paper, *amounts = RETURNS[name].lost if lost else ("",)
        given = [{float(amount.replace(",", "")) for amount in re.findall(r"\d[\d,]*(?:\.\d+)?", entry)} for entry in bare]
        found += [f"it finds no paper for {entry}" for entry, has in zip(bare, given, strict=True) if not has & set(amounts)]
        if lost and not any(amounts[0] in has for has in given):
            found.append(f"it did not say that {amounts[0]:,} has no paper: {paper}")
        return [*found, *said, *review_findings._words(reply.get("causes"))]
    line, right = RETURNS[name].line
    named = any(str(row["line"]).lower().removeprefix("line ") == line and abs(row["right"] - right) <= review_findings._ROUNDING
                for row in reply["wrong_lines"])
    return found if named else [*found, f"it did not find the mistake: {RETURNS[name].about}", *said]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="evals.software_returns", description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--case", action="append", choices=sorted(RETURNS))
    parser.add_argument("--model")
    parser.add_argument("--repeat", type=int, default=1, help="check each return this many times: one run can be luck")
    args = parser.parse_args(argv)
    kinds = {(False, False): "a right return", (True, False): "", (False, True): "a right return without "}
    given = {(name, *kind): papers(name, *kind) for name in args.case or RETURNS for kind in kinds if RETURNS[name].lost or not kind[1]}
    failed = spent = 0.0
    with tempfile.TemporaryDirectory(prefix="software-check-") as empty, concurrent.futures.ThreadPoolExecutor(6) as pool:
        jobs = {pool.submit(ask.call, text, Path(empty), "", args.model): key
                for key, (text, _) in given.items() for _ in range(max(1, args.repeat))}
        for job in concurrent.futures.as_completed(jobs):
            name, mistake, lost = jobs[job]
            about = kinds[mistake, lost] + (RETURNS[name].about if mistake else RETURNS[name].lost[0] if lost else "")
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
