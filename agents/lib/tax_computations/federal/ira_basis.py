"""Individual IRA basis worksheets, source allocations and legacy migration.

No household pro-rata pool exists. Raw reviewed inputs are retained so the
completion gate can reproduce both worksheets, and the intake gate can bind
all IRA distributions to their own recipient's source records.
"""
from __future__ import annotations

import calendar
import copy
import datetime
import math
import re
from collections import Counter

import agents.lib  # noqa: F401 — enforce the workspace interpreter on direct execution
from agents.lib.secure_fs import redact

SCHEMA = "individual-8606/v1"
OWNERS = {"primary", "spouse"}
IRA_KINDS = {"traditional_ira", "sep_ira", "simple_ira"}
RETIREMENT_KINDS = IRA_KINDS | {"pension", "roth_ira", "inherited_ira"}
STATUSES = {"Single", "MFJ", "MFS", "HOH", "HoH", "QSS"}
STATUS_HELP = "write filing_status in taxpayer_profile.json as Single, MFJ, MFS, HoH or QSS"
EXCLUSIONS = {"qcd", "rollover", "hsa_funding", "returned_contribution", "recharacterization"}


def amount(value, where):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0):
        raise ValueError(f"{where} must be finite, numeric and non-negative")
    return float(value)


def opening_basis(profile):
    """Resolve individual opening balances without assigning a joint scalar."""
    if not isinstance(profile, dict):
        raise ValueError("Individual IRA profile must be an object")
    status = profile.get("filing_status")
    if status not in STATUSES:
        raise ValueError(f"IRA basis needs a canonical filing status: {STATUS_HELP}")
    prior = profile.get("prior_year") or {}
    if not isinstance(prior, dict):
        raise ValueError("prior_year must be an object")
    if prior.get("ira_basis_unresolved"):
        raise ValueError("IRA basis ownership is unresolved; confirm the prior individual worksheets")
    raw = prior.get("ira_basis_by_taxpayer", {})
    if not isinstance(raw, dict) or set(raw) - OWNERS:
        raise ValueError("ira_basis_by_taxpayer must contain only primary/spouse")
    balances = {owner: amount(raw.get(owner, 0), "individual opening IRA basis") for owner in OWNERS}
    legacy = amount(prior.get("ira_basis", 0), "legacy IRA basis")
    if legacy:
        owner = prior.get("ira_basis_owner")
        if owner is None and status != "MFJ":
            owner = "primary"  # one individual files this return, including MFS
        if owner not in OWNERS or (status != "MFJ" and owner != "primary"):
            raise ValueError("Legacy joint IRA basis requires confirmed ira_basis_owner primary/spouse")
        if owner in raw and balances[owner] != legacy:
            raise ValueError("Legacy IRA basis conflicts with the individual opening balance")
        balances[owner] = legacy
    if status != "MFJ" and balances["spouse"]:
        raise ValueError("Spouse IRA basis belongs on the spouse's separate return")
    return balances


def qcd_problem(paid_on, person, profile, year):
    """Why a payment to a charity cannot stay out of income: the owner of the IRA was 70 and a half on that day (IRC 408(d)(8)(B)). It has no other age."""
    try:
        paid = datetime.date.fromisoformat(paid_on)
    except (TypeError, ValueError):
        return "a qcd needs paid_on, the date of the first payment to the charity, such as 2025-09-01"
    if type(year) is int and paid.year != year:
        return f"paid_on of a qcd must be a date in {year}"
    try:
        born = datetime.date.fromisoformat(((profile or {}).get(person) or {}).get("dob"))
    except (AttributeError, TypeError, ValueError):
        return f"a qcd counts only from the age of 70 and a half. Record {person if person in OWNERS else 'primary or spouse'}.dob in the profile, and whose payment it is"
    month = born.month + 6
    then, month = born.year + 70 + (month > 12), (month - 1) % 12 + 1
    if paid < datetime.date(then, month, min(born.day, calendar.monthrange(then, month)[1])):
        return "its owner was not 70 and a half on the day of the payment, so it is no qcd. Record the taxable amount without it"
    return ""


def _text(value, where):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} must be a non-empty evidence identifier")
    return value


def compute_individual_8606(inputs, profile, *, archived=False):
    """Compute independent regular Part I/II worksheets and derive 1040 routing.

    `inputs.by_taxpayer` contains ONLY owners on this return. Each owner affirms
    a complete Dec 31 traditional/SEP/SIMPLE account list and the regular
    worksheet's scope, supplies individual contributions, outstanding IRA-to-IRA
    rollovers, and allocates each 1099-R to line 7, conversion, or a reviewed
    exclusion. Special worksheets, inherited IRAs and Roth distributions remain
    outside this wrapper's scope. Exclusion tax treatment is explicitly reviewed,
    never inferred from a 1099-R's often-unknown taxable box.
    `archived`: a filed return is read for its basis, and an old one has no `paid_on`.
    """
    from agents.lib.tax_computations import compute_form_8606

    if not isinstance(profile, dict):
        raise ValueError("Individual IRA profile must be an object")
    if not isinstance(inputs, dict) or set(inputs) != {"tax_year", "by_taxpayer"}:
        raise ValueError("Individual IRA inputs need tax_year and by_taxpayer")
    year = inputs["tax_year"]
    if isinstance(year, bool) or not isinstance(year, int) or not 1900 <= year <= 9999:
        raise ValueError("Individual IRA tax_year must be an integer year")
    if isinstance(profile.get("tax_year"), bool) or profile.get("tax_year") != year:
        raise ValueError("IRA worksheet year differs from the profile")
    basis = opening_basis(profile)
    status = profile["filing_status"]
    people = inputs["by_taxpayer"]
    allowed = OWNERS if status == "MFJ" else {"primary"}
    if not isinstance(people, dict) or not people or set(people) - allowed:
        raise ValueError("Individual IRA worksheets need eligible primary/spouse owners")
    if any(basis[owner] and owner not in people for owner in allowed):
        raise ValueError("An individual opening IRA basis has no worksheet")
    by_taxpayer = {}
    seen_accounts, seen_docs = set(), set()
    total_gross = total_taxable = 0.0
    for owner, raw in people.items():
        required = {"regular_worksheet_confirmed", "accounts_complete", "accounts", "distributions",
                    "nondeductible_contrib_current", "contrib_made_by_deadline", "outstanding_rollovers"}
        if not isinstance(raw, dict) or set(raw) != required:
            raise ValueError("Individual IRA worksheet fields must match the reviewed input contract")
        if raw["regular_worksheet_confirmed"] is not True or raw["accounts_complete"] is not True:
            raise ValueError("Confirm regular Form 8606 scope and all of this owner's IRA balances")
        accounts = raw["accounts"]
        if not isinstance(accounts, list):
            raise ValueError("IRA accounts must be a list (empty is an explicit zero balance)")
        value = amount(raw["outstanding_rollovers"], "outstanding IRA-to-IRA rollovers")
        for account in accounts:
            if not isinstance(account, dict) or set(account) != {"account_id", "person", "kind", "year_end_value"}:
                raise ValueError("IRA account needs account_id, person, kind and year_end_value")
            account_id = _text(account["account_id"], "IRA account_id")
            if account_id in seen_accounts:
                raise ValueError("Duplicate IRA account evidence; never count one balance twice")
            seen_accounts.add(account_id)
            if account["person"] != owner or account["kind"] not in IRA_KINDS:
                raise ValueError("Aggregate only this individual's traditional/SEP/SIMPLE IRAs")
            value += amount(account["year_end_value"], "IRA year-end value")
        distributions = raw["distributions"]
        if not isinstance(distributions, list):
            raise ValueError("IRA distributions must be a list")
        ordinary = converted = excluded = excluded_taxable = 0.0
        for row in distributions:
            fields = {"doc_id", "ordinary", "converted", "excluded", "excluded_taxable", "exclusion_reason"}
            if not isinstance(row, dict) or set(row) - ({"paid_on", "paid_to_charity", "earlier_deductions"} if row.get("exclusion_reason") == "qcd" else set()) != fields:
                raise ValueError("IRA source allocation fields must match the distribution contract")
            doc_id = _text(row["doc_id"], "IRA doc_id")
            if doc_id in seen_docs:
                raise ValueError("Duplicate IRA source allocation; a document has one recipient")
            seen_docs.add(doc_id)
            ordinary += amount(row["ordinary"], "ordinary IRA distributions")
            converted += amount(row["converted"], "IRA conversions")
            ex = amount(row["excluded"], "excluded IRA gross")
            tx = amount(row["excluded_taxable"], "excluded IRA taxable amount")
            if tx > ex:
                raise ValueError("Excluded IRA taxable amount exceeds its gross")
            if ex and row["exclusion_reason"] not in EXCLUSIONS:
                raise ValueError("Excluded IRA distribution needs a reviewed supported reason")
            if ex and not archived and row["exclusion_reason"] == "qcd" and (problem := qcd_problem(row.get("paid_on"), owner, profile, year)):
                raise ValueError(f"IRA distributions: {problem}")
            if not ex and (tx or row["exclusion_reason"] is not None):
                raise ValueError("An empty IRA exclusion must have null reason and zero taxable amount")
            if row["exclusion_reason"] == "qcd" and (problem := _charity_amounts_problem(row, ex + row["ordinary"])):
                raise ValueError(f"IRA distributions: {problem}")
            if tx and row["exclusion_reason"] != "returned_contribution":
                raise ValueError("Only reviewed returned-contribution earnings may be taxable in exclusions")
            excluded += ex
            excluded_taxable += tx
        computed = compute_form_8606(
            amount(raw["nondeductible_contrib_current"], "nondeductible IRA contributions"),
            basis[owner], value, ordinary, converted,
            amount(raw["contrib_made_by_deadline"], "following-year IRA contributions"))
        computed.update(line_4_following_year_contributions=round(raw["contrib_made_by_deadline"], 2),
                        line_16_converted=computed["line_8_converted"],
                        line_17_nontaxable_conversion=computed["line_11_nontaxable_conversion"])
        gross = round(amount(ordinary + converted + excluded, "IRA gross total"), 2)
        taxable = round(computed["taxable_to_1040"] + excluded_taxable, 2)
        by_taxpayer[owner] = {"inputs": copy.deepcopy(raw), **computed,
                              "gross_to_1040": gross, "total_taxable_to_1040": taxable}
        total_gross += gross
        total_taxable += taxable
    return {"schema": SCHEMA, "tax_year": year, "filing_status": status,
            "inputs": copy.deepcopy(inputs), "by_taxpayer": by_taxpayer,
            "gross_to_1040": round(amount(total_gross, "household IRA gross"), 2),
            "taxable_to_1040": round(amount(total_taxable, "household IRA taxable total"), 2)}


def validate_individual_8606(result, profile, *, archived=False):
    """Reproduce all owner worksheets and bind their totals to IRA-only lines."""
    section = result.get("form_8606") or {}
    if not isinstance(section, dict):
        raise ValueError("Form 8606 must be an object")
    if section.get("schema") not in (None, SCHEMA):
        raise ValueError("Unknown individual IRA worksheet schema")
    if section.get("schema") != SCHEMA:
        basis = opening_basis(profile)  # unresolved legacy ownership must not bypass the gate
        flags = profile.get("flags", {})
        if flags is None:
            flags = {}
        if not isinstance(flags, dict):
            raise ValueError("IRA screening flags must be an object")
        for flag in ("has_roth_conversion", "has_backdoor_roth"):
            if flags.get(flag) is not None and not isinstance(flags[flag], bool):
                raise ValueError("IRA conversion screening flags must be boolean")
        if profile.get("filing_status") == "MFJ" and (
                any(basis.values()) or flags.get("has_roth_conversion") is True
                or flags.get("has_backdoor_roth") is True or any(
                    section.get(k) for k in ("basis_remaining", "taxable_to_1040", "line_8_converted"))):
            raise ValueError("A legacy joint IRA basis/conversion requires individual worksheets; never assign its basis by guess")
        if ((profile.get("prior_year") or {}).get("ira_basis_by_taxpayer")
                and any(opening_basis(profile).values())):
            raise ValueError("Individual opening IRA basis requires individual Form 8606 worksheets")
        return
    expected = compute_individual_8606(section.get("inputs"), profile, archived=archived)
    for key, value in expected.items():
        if section.get(key) != value:
            raise ValueError("Form 8606 differs from its individual reviewed inputs")
    meta = result.get("meta") or {}
    if meta.get("tax_year") != expected["tax_year"] or meta.get("filing_status") != expected["filing_status"]:
        raise ValueError("IRA worksheet year/status differs from the return")
    form = result.get("form_1040") or {}
    for line, key in (("line_4a_ira_distributions", "gross_to_1040"),
                      ("line_4b_taxable_ira", "taxable_to_1040")):
        # Form 1040 has nothing on line 4a when all of the payment is taxable.
        blank = line == "line_4a_ira_distributions" and form.get(line) == 0 and expected["gross_to_1040"] == expected["taxable_to_1040"]
        if not blank and abs(amount(form.get(line), line) - expected[key]) > 0.01:
            raise ValueError("1040 IRA line differs from the sum of individual IRA worksheets")


def tie_individual_8606(ledger, result):
    """Hard source coverage/recipient/gross check beyond household box totals."""
    section = result.get("form_8606") or {}
    if not isinstance(section, dict) or section.get("schema") != SCHEMA:
        if (result.get("meta") or {}).get("filing_status") == "MFJ" and any(
                record.skipped is None and record.retirement_kind in IRA_KINDS
                and dict(record.key_boxes).get("retirement_gross", 0) != 0 for record in ledger):
            raise ValueError("Joint IRA source distributions require individual worksheets before tie-out")
        return
    allocations = {}
    people = section.get("by_taxpayer")
    if not isinstance(people, dict):
        raise ValueError("Individual IRA worksheets are missing")
    for owner, worksheet in people.items():
        if owner not in OWNERS or not isinstance(worksheet, dict):
            raise ValueError("Invalid individual IRA worksheet")
        for row in (worksheet.get("inputs") or {}).get("distributions", []):
            if not isinstance(row, dict):
                raise ValueError("Invalid IRA source allocation")
            doc = row.get("doc_id")
            if not isinstance(doc, str) or doc in allocations:
                raise ValueError("Missing or duplicate IRA source allocation")
            allocations[doc] = (owner, sum(amount(row.get(k), "IRA source gross")
                                           for k in ("ordinary", "converted", "excluded")))
    covered = set()
    for record in ledger:
        boxes = dict(record.key_boxes)
        if record.skipped is not None or "retirement_gross" not in boxes:
            continue
        kind = record.retirement_kind
        if kind not in RETIREMENT_KINDS:
            raise ValueError("Classify each retirement source as IRA or pension before the IRA tie-out")
        if kind == "pension":
            continue
        if kind not in IRA_KINDS:
            raise ValueError("Inherited IRA and Roth-distribution ordering are outside the individual IRA worksheet scope")
        if record.person not in OWNERS:
            raise ValueError("An IRA cannot have joint ownership; confirm its individual recipient")
        allocation = allocations.get(record.doc_id)
        if allocation is None or allocation[0] != record.person:
            raise ValueError("IRA document missing from its own recipient's worksheet")
        if abs(allocation[1] - boxes["retirement_gross"]) > 0.01:
            raise ValueError("Individual IRA allocated gross differs from its source document")
        covered.add(record.doc_id)
    if covered != set(allocations):
        raise ValueError("IRA worksheet names a source with no eligible IRA distribution record")


# Why the taxable amount of a Form 1099-R is not its box 2a. A direct rollover alone is no reason: into a Roth account the untaxed money is income.
TAXABLE_REASONS = {
    "rollover": "moved to an account of the same tax kind", "qcd": "paid from an IRA straight to a charity", "simplified_method": "part of each pension payment is own money",
    "after_tax_money": "own money that was taxed before", "qualified_roth": "a qualified distribution of a Roth account",
    "insurance_premiums": "health premiums of a retired public safety officer", "other": "another reason that its paper explains"}
ROLLOVER_DESTINATIONS = {"traditional_ira", "employer_plan_pre_tax", "roth_from_roth"}


_PREMIUMS_OF_ONE_PERSON = 3000.0  # IRC 402(l)(2), not indexed
_QCD_BEFORE_INDEXING = 100000.0  # IRC 408(d)(8)(A). Each year since 2024 has a larger one, in federal.qualified_charitable_distribution.annual_limit
# The accounts that a reason can belong to. A blank kind is asked for where the reason is a benefit of one kind.
_KINDS_OF_A_REASON = {"qcd": IRA_KINDS | {"roth_ira", "inherited_ira"}, "insurance_premiums": {"pension"}, "simplified_method": {"pension"},
                      "qualified_roth": {"roth_ira", "inherited_ira", "pension"}}


def _against_the_form(row, record):
    """Why a row cannot tax less than box 2a: the other boxes of the same form say that this amount is income. The payer of a direct rollover (code G) leaves
    in box 2a only what went into a Roth account, and one entry once turned 32,000 of it into nothing."""
    shown, facts = dict(record.key_boxes).get("retirement_taxable"), record.form_facts or {}
    if shown is None or row["taxable"] >= shown - 1 or row.get("payer_error") is True:
        return ""
    reason, codes, own = row["reason"], set(facts.get("distribution_code", "")), facts.get("own_money", 0)
    gross = dict(record.key_boxes).get("retirement_gross", 0)
    wrong = " If the form itself is wrong, ask the payer for a corrected one. Until it comes, `payer_error`: true in the row says so, and both PDFs name it"
    if codes & {"G", "H"}:
        return (f"box 7 is a direct rollover, and its box 2a is what went into a Roth account. That is income, and {reason} does not change it. "
                f"Delete the row, and the return takes box 2a.{wrong}")
    if reason in ("after_tax_money", "simplified_method") and own and abs(shown + own - gross) <= 1:
        return f"box 2a already leaves out the own money of box 5, so {reason} cannot take it off again. Delete the row.{wrong}"
    if reason == "qualified_roth" and codes and not codes & set("QTJBH"):
        return f"box 7 has no code of a Roth account, so the payment is not {reason}.{wrong}"
    if record.retirement_kind in (None, "pension") and not codes:
        return ("the record does not keep the code in box 7, which says if this was a direct rollover into a Roth account. Read the form again, write "
                '"Box 7 Distribution code" in `boxes` of the record, and build the ledger again')
    return ""


def _charity_amounts_problem(row, gross):
    given, earlier = row.get("paid_to_charity", gross), row.get("earlier_deductions", 0)
    if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0 for value in (given, earlier)) or given > gross + .01:
        return ("paid_to_charity is what went straight to the charity, from 0 to box 1, and earlier_deductions are the IRA deductions of earlier years, for the years since "
                "the age of 70 and a half, that have not made a qcd smaller yet")
    return ""


def _row_problem(row, record, gross, profile, year):
    """Why a row of retirement_support cannot stand for the taxable amount of its document."""
    taxable, reason = row.get("taxable"), row.get("reason")
    if isinstance(taxable, bool) or not isinstance(taxable, (int, float)) or not 0 <= taxable <= gross + .01:
        return f"taxable must be from 0 to box 1, {gross:,.2f}"
    if reason not in TAXABLE_REASONS:
        return f"reason must be one of {', '.join(TAXABLE_REASONS)}"
    kind, kinds = record.retirement_kind, _KINDS_OF_A_REASON.get(reason, RETIREMENT_KINDS)
    if taxable < gross and kind not in kinds and (kind or reason in ("qcd", "insurance_premiums")):
        return (f"{reason} belongs to a payment of {', '.join(sorted(kinds))}, and retirement_kind of the record is {kind or 'blank'}. "
                "Correct the kind if the form shows another one, or the reason")
    if taxable < gross and reason == "qcd" and (problem := qcd_problem(row.get("paid_on"), record.person, profile, year)):
        return problem
    if reason == "rollover" and row.get("destination") not in ROLLOVER_DESTINATIONS:
        return (f"a rollover needs its destination: {', '.join(sorted(ROLLOVER_DESTINATIONS))}. Untaxed money that goes into a Roth IRA or a Roth plan "
                "is taxable, so ask the person or the plan where it went")
    if not isinstance(row.get("source_ref"), str) or not row["source_ref"].strip():
        return "source_ref must name the paper that shows it"
    if row.get("payer_error") not in (None, False, True):
        return "payer_error is true, or it is left out"
    return _charity_amounts_problem(row, gross) if reason == "qcd" else _against_the_form(row, record)


PART_TO_CHARITY = ("a person has a qcd, an IRA deduction this year and more taxable money than the two explain. Write in the row of the qcd `paid_to_charity`, what went "
                    "straight to the charity, and `earlier_deductions`, the IRA deductions for earlier years since the age of 70 and a half that have not made a qcd smaller yet")


def _excluded_in_the_worksheets(result):
    """(owner, row) for each amount that a Form 8606 worksheet leaves out. A worksheet that is not in its form is refused by `tie_individual_8606`."""
    sheet = result.get("form_8606") or {}
    people = sheet.get("by_taxpayer") if isinstance(sheet, dict) and sheet.get("schema") == SCHEMA else None
    for owner, part in people.items() if isinstance(people, dict) else ():
        rows = (part.get("inputs") or {}).get("distributions") if isinstance(part, dict) else None
        yield from ((owner, row) for row in (rows if isinstance(rows, list) else ())
                    if isinstance(row, dict) and type(row.get("excluded")) in (int, float) and row["excluded"] > 0)


def _limits_of_a_person(ledger, result, law):
    """What is over the yearly limit of one person: payments to charities, and the health premiums of a retired public safety officer."""
    rows = {row.get("doc_id"): row for row in (result.get("retirement_support") or {}).get("rows") or [] if isinstance(row, dict) and isinstance(row.get("doc_id"), str)}
    charity, premiums, problems = Counter(), Counter(), []
    given, less = Counter(), Counter()  # what went to charities, and the deductions that make it smaller
    open_part = set()
    joint = (result.get("meta") or {}).get("filing_status") == "MFJ"
    for record in ledger:
        row, boxes = rows.get(record.doc_id) or {}, dict(record.key_boxes)
        if record.skipped is not None or type(row.get("taxable")) not in (int, float):
            continue
        if row.get("reason") == "qcd":
            gross, who = boxes.get("retirement_gross", 0), record.person if joint else "primary"
            if _charity_amounts_problem(row, gross):
                continue  # `_row_problem` says it
            charity[who] += max(0, gross - row["taxable"])
            given[who] += row.get("paid_to_charity", gross)
            less[who] = max(less[who], row.get("earlier_deductions", 0))
            if "paid_to_charity" not in row:
                open_part.add(who)
        elif row.get("reason") == "insurance_premiums":  # box 2a can already leave out the person's own money
            if joint and record.person not in OWNERS:
                problems.append(f"{redact(record.doc_id)}: record whose pension it is, primary or spouse. The limit of insurance_premiums is that of one person")
            premiums[record.person if joint else "primary"] += max(0, boxes.get("retirement_taxable", boxes.get("retirement_gross", 0)) - row["taxable"])
    for owner, row in _excluded_in_the_worksheets(result):
        if row.get("exclusion_reason") == "qcd":
            gross = row["excluded"] + (row["ordinary"] if type(row.get("ordinary")) in (int, float) else 0)
            if _charity_amounts_problem(row, gross):
                continue  # the worksheets say it
            charity[owner] += row["excluded"]
            given[owner] += row.get("paid_to_charity", gross)
            less[owner] = max(less[owner], row.get("earlier_deductions", 0))
            if "paid_to_charity" not in row:
                open_part.add(owner)
    deducted = _ira_deductions(result)
    cached = (((law or {}).get("federal") or {}).get("qualified_charitable_distribution") or {}).get("annual_limit")
    limit = max(cached, _QCD_BEFORE_INDEXING) if type(cached) in (int, float) and math.isfinite(cached) else _QCD_BEFORE_INDEXING
    if joint and any(charity.values()) and any(row.get("person") not in OWNERS for row in deducted):
        problems.append("a person has a qcd, and an IRA deduction on Schedule 1 line 20 does not say whose it is. Write `person` in its row: the deduction of the owner of the qcd makes the qcd smaller")
    for who, amount in charity.items():
        this_year = sum(row["amount"] for row in deducted if not joint or row.get("person") == who)
        gift = min(given[who], limit)
        most = max(0, gift - this_year - less[who])  # the deductions come off what is left after the yearly limit (Pub. 590-B, Appendix D)
        if amount > most + 1 and (this_year + less[who] or amount > given[who] + 1):  # over the yearly limit alone has its own message below
            problems.append(f"a qcd leaves {amount:,.2f} out of income, and at most {most:,.2f} may stay out. Each IRA deduction for a year since the age of 70 and a half makes the qcd smaller "
                            "(IRC 408(d)(8)(A)), the one on line 20 of this year too. Raise taxable by it and keep the deduction, or take the deduction off line 20 and keep that payment on "
                            "Form 8606 as own money. What is left of the deductions counts against the qcd of a later year")
        elif this_year and who in open_part and amount + this_year < gift - 1 and not less[who]:
            problems.append(PART_TO_CHARITY)
    if any(amount > _PREMIUMS_OF_ONE_PERSON + 1 for amount in premiums.values()):
        problems.append(f"retirement_support.rows: insurance_premiums take off at most {_PREMIUMS_OF_ONE_PERSON:,.0f} for one person in a year, and never more than was paid. "
                        "Correct taxable. When box 2a is blank and the payment also has the person's own money in it, use the reason other and show both in the paper")
    if any(amount > limit + 1 for amount in charity.values()):
        problems.append(f"a qcd is over {limit:,.0f} for one person. " + ("The rest is taxable: correct taxable" if cached else
                        "The limit is indexed: fetch federal.qualified_charitable_distribution.annual_limit for the year with /tax-setup, and tax what is over it"))
    return problems


def _ira_deductions(result):
    return [row for row in (result.get("schedule_1_support") or {}).get("rows") or [] if isinstance(row, dict) and type(row.get("amount")) in (int, float)
            and row["amount"] > 0 and (number := re.search(r"\d+", str(row.get("line")))) and number[0] == "20"]


def _nobody_asked(row, reason):
    return (". Nobody recorded in earlier_deductions whether IRA deductions for earlier years, since the age of 70 and a half, make it smaller"
            if row.get(reason) == "qcd" and "earlier_deductions" not in row else "")


def retirement_notes(ledger, result):
    """The payments that a row makes less taxable than the form says. A reader of the return sees each one with its reason."""
    rows = {row.get("doc_id"): row for row in (result.get("retirement_support") or {}).get("rows") or [] if isinstance(row, dict) and isinstance(row.get("doc_id"), str)}
    notes = [f"{redact(str(row.get('doc_id')))}: Form 8606 leaves an amount out of income. Reason: {TAXABLE_REASONS.get(row.get('exclusion_reason'), str(row.get('exclusion_reason')).replace('_', ' '))}" + _nobody_asked(row, "exclusion_reason")
             for _, row in _excluded_in_the_worksheets(result)]
    for record in ledger:
        if (record.skipped is None and re.fullmatch(r"\W*(?:form\W*)?w-?2\b.*", record.form_type, re.IGNORECASE | re.DOTALL)
                and (record.form_facts or {}).get("retirement_plan") is None and _ira_deductions(result)):
            notes.append(f"{redact(record.doc_id)}: the record of this Form W-2 does not say if box 13 is checked for a retirement plan, which can end the IRA deduction. Only the answer in the profile was used")
        row, boxes = rows.get(record.doc_id), dict(record.key_boxes)
        if row and record.skipped is None and type(row.get("taxable")) in (int, float) and row["taxable"] < boxes.get("retirement_taxable", boxes.get("retirement_gross", 0)):
            notes.append(f"{redact(record.doc_id)}: less is taxed than Form 1099-R shows. Reason: {TAXABLE_REASONS.get(row.get('reason'), 'none')}, see {redact(str(row.get('source_ref')))}"
                         + (". The person says that the form is wrong, and no corrected form was seen" if row.get("payer_error") is True else "")
                         + _nobody_asked(row, "reason"))
    return notes


def taxable_by_document(ledger, result, profile=None, law=None):
    """What lines 4b and 5b must come to, from each Form 1099-R, and what is still open. The amount is None when no document pays from a retirement account.

    Box 2a stands unless a row of `retirement_support` names the document, its own taxable amount and why, or the individual Form 8606 worksheets hold it."""
    sheet = result.get("form_8606") or {}
    by_sheet = isinstance(sheet, dict) and sheet.get("schema") == SCHEMA
    rows, problems = {}, _limits_of_a_person(ledger, result, law)
    year = (result.get("meta") or {}).get("tax_year") or (profile or {}).get("tax_year")
    for row in (result.get("retirement_support") or {}).get("rows") or []:
        doc = row.get("doc_id") if isinstance(row, dict) else None
        if not isinstance(doc, str) or doc in rows:
            problems.append("retirement_support.rows: each row needs its own doc_id of the ledger")
            continue
        rows[doc] = row
    expected, documents, from_sheet = 0.0, 0, False
    for record in ledger:
        boxes = dict(record.key_boxes)
        gross = boxes.get("retirement_gross", 0)
        if record.skipped is not None or not {"retirement_gross", "retirement_taxable"} & boxes.keys():
            continue
        documents += 1
        row = rows.pop(record.doc_id, None)
        if by_sheet and record.retirement_kind in IRA_KINDS:
            from_sheet = True
            if row:
                problems.append(f"retirement_support.rows: the Form 8606 worksheets already hold {redact(record.doc_id)}. Delete its row")
        elif row:
            if problem := _row_problem(row, record, gross, profile, year):
                problems.append(f"retirement_support.rows for {redact(record.doc_id)}: {problem}")
            else:
                expected += row["taxable"]
        elif "retirement_taxable" in boxes:
            expected += boxes["retirement_taxable"]
        elif gross:
            problems.append(f"{redact(record.doc_id)}: the record has no box 2a of this Form 1099-R. Record it when the form prints it, also 0.00. When the box is blank, work out the "
                            "taxable amount and write a row in retirement_support.rows: doc_id, taxable, reason and source_ref")
    problems += [f"retirement_support.rows names {redact(doc)}, and no active record of a retirement payment has that doc_id" for doc in rows]
    if not documents:
        return None, problems
    if from_sheet:
        expected += amount(sheet.get("taxable_to_1040"), "form_8606 taxable_to_1040")
    return round(expected, 2), problems
