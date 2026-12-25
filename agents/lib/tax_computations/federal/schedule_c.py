"""Settlement of reviewed Schedule C and Schedule SE figures on Form 1040."""

from typing import Iterable

from agents.lib.tax_computations import _shared
from agents.lib.tax_computations._shared import _normalize_filing_status
from agents.lib.tax_computations.federal import business_deductions

FORM_8959 = "form_8959_additional_medicare"


def _amount(value, what: str, allow_negative: bool = False) -> float:
    """The shared reader with the value left out of its message: a name typed into an
    amount line would print in every gate that reports the refusal. An integer too
    large for a float is refused the same way."""
    try:
        return _shared._amount(value, what, allow_negative=allow_negative)
    except (ValueError, OverflowError):
        sign = "signed" if allow_negative else "nonnegative"
        raise ValueError(f"{what} must be a finite {sign} amount") from None


def has_business_activity(section: dict) -> bool:
    """Recognize a populated Schedule C even when the business breaks even.

    Every amount line counts: one left out here lets a sheet holding only that
    line pass as blank, and its profit or loss is then priced at zero."""
    return any(section.get(field) for field in (
        "line_1_gross_receipts", "line_2_returns_allowances", "line_4_cost_of_goods_sold",
        "line_6_other_income", "line_7_gross_income", "other_expenses_detail", "line_27a_other_expenses",
        "line_28_total_expenses", "line_29_tentative_profit", "line_30_home_office",
        "line_31_net", "line_31_net_profit", "line_31_net_loss", "se_tax", "activities"))


# Use category names across years. A reviewed allowable amount already reflects
# any deduction limits, never a guessed rate applied to the raw payment.
_EXPENSES = frozenset("""
advertising vehicle commissions contract_labor depletion benefits insurance
mortgage_interest other_interest professional office pension equipment_rent
property_rent repairs supplies taxes travel meals utilities wages other
""".split())


def _reviewed_amount(item, sources, used, owner, activity, kind):
    from decimal import Decimal, ROUND_HALF_UP
    from .source_reconciliation import _cents, _opaque_id, row_activity

    if not isinstance(item, dict) or item.get("reviewed") is not True:
        raise ValueError("Schedule C expenses and separate worksheets require review")
    record = sources.get(item.get("doc_id"))
    reference = item.get("reference")
    recorded = (record.business_costs or {}).get(reference) if record and _opaque_id(reference) else None
    if (not record or not record.source_sha256 or record.source_sha256 != item.get("sha256")
            or record.person != owner or not isinstance(recorded, dict) or row_activity(record, recorded) != activity):
        raise ValueError("Schedule C expense needs current evidence for this owner and activity")
    key = (record.source_sha256, reference)
    if key in used:
        raise ValueError("Schedule C expense or worksheet counted twice")
    used.add(key)
    allowed = _cents(item.get("allowed"))
    if recorded.get("category") != (kind if kind != "expense" else item.get("category")):
        raise ValueError("Schedule C evidence must identify the expense category and source row")
    if kind in {"home_office", "depreciation"}:
        if allowed != _cents(recorded.get("amount")):
            raise ValueError("Schedule C worksheet allowance differs from its source")
        if item.get("worksheet") != kind:
            raise ValueError("Schedule C requires separate home-office and depreciation worksheets")
        return allowed
    if item.get("category") not in _EXPENSES:
        raise ValueError("Schedule C expense category is missing or unsupported")
    paid = _cents(item.get("paid"))
    if paid != _cents(recorded.get("amount")):
        raise ValueError("Schedule C payment differs from its ledger evidence")
    share = _amount(item.get("business_use"), "Schedule C business use")
    if allowed != _cents(recorded.get("allowed")) or share != _amount(
            recorded.get("business_use"), "reviewed Schedule C business use"):
        raise ValueError("Schedule C share or allowance differs from its source review")
    if not 0 <= share <= 1 or allowed > (Decimal(paid) * Decimal(str(share))).quantize(
            Decimal(1), rounding=ROUND_HALF_UP):
        raise ValueError("Schedule C deduction exceeds the reviewed business-use share")
    return allowed


# What each page of a return with several trades prints beside its amounts.
_TRADE_IDENTITY = ("business", "naics_code", "accounting_method")


# Income a rebuild takes from somewhere else, and where it has to be recorded.
_INCOME_LINES = {
    "line_1_gross_receipts": "Schedule C line 1 is above the ledger's receipts. Ledger a receipts book that holds "
                             "every payment, cash included, then run the builder again",
    "line_6_other_income": "Schedule C line 6 is above the reviewed other income. Record it in "
                           "expense_review.other_income, then run the builder again"}


def _keep_typed_income(before, after):
    """Refuse a typed income line above the rebuilt one: the rebuild would drop it.

    `built_income` is the builder's own earlier figure. A line that still equals it
    was not typed, and follows a corrected source or a removed trade."""
    from .source_reconciliation import _cents

    built = before.get("built_income") or {}
    for line, message in _INCOME_LINES.items():
        recorded = before.get(line) or 0
        if recorded != built.get(line) and _cents(recorded) > _cents(after[line]):
            raise ValueError(message)
    return {**after, "built_income": {line: after[line] for line in _INCOME_LINES}}


def activity_workpaper(section: dict, ledger: Iterable, year: int) -> dict:
    """Rebuild per-trade Schedule C lines from ledger receipts and reviewed expenses."""
    from collections import Counter
    from .source_reconciliation import BUSINESS_GROSS, _cents, _opaque_id, row_activity

    if type(year) is not int:
        raise ValueError("Schedule C requires a covered tax year")
    activities = section.get("activities")
    if not isinstance(activities, list) or not activities:
        raise ValueError("Schedule C needs reviewed activities")
    sources = {r.doc_id: r for r in ledger if r.skipped is None}
    books = any(r.business_receipts for r in sources.values())
    receipts: Counter = Counter()
    for record in sources.values():
        boxes = dict(record.key_boxes)
        gross = _cents(boxes.get(BUSINESS_GROSS, 0))
        # A personal Form 1099-K can record a business part of 0.
        if not (record.business_activity_id or record.business_costs or record.business_receipts or gross):
            continue
        amounts = [(row_activity(record, row), _cents(row["amount"])) for row in record.business_receipts or []]
        amounts += [(row_activity(record, cost), 0) for cost in (record.business_costs or {}).values()]
        # With books, their rows hold every receipt, and a form that paid two trades names neither.
        if not books and gross:
            amounts.append((record.business_activity_id, gross))
        elif record.business_activity_id:
            amounts.append((record.business_activity_id, 0))
        if (not record.source_sha256 or not all(_opaque_id(activity) for activity, _ in amounts)
                or (record.source_form or {}).get("tax_year") != year):
            raise ValueError("Schedule C sources require a current digest, covered year and activity reference")
        for trade, cents in amounts:
            receipts[record.person, trade] += cents

    used: set[tuple] = set()
    rows: list[dict] = []
    others: list[dict] = []
    totals: Counter = Counter()
    for activity in activities:
        if not isinstance(activity, dict):
            raise ValueError("Schedule C requires an activity object")
        owner, trade = activity.get("person"), activity.get("activity_id")
        if len(activities) > 1 and not all(activity.get(field) for field in _TRADE_IDENTITY):
            raise ValueError("With several trades, record each activity's own " + ", ".join(_TRADE_IDENTITY)
                             + ", ein and started_this_year")
        review = activity.get("expense_review")
        if (not isinstance(review, dict) or review.get("reviewed") is not True
                or review.get("qualified_joint_venture") is not False or review.get("participants") != [owner]):
            raise ValueError("Review Schedule C participation. Joint ventures and shared activities need separate review")
        if (owner, trade) not in receipts:
            raise ValueError("Schedule C activity needs its own source records")
        gross = receipts.pop((owner, trade))
        categories: Counter = Counter()
        detail: list[dict] = []
        expenses = review.get("expenses")
        if not isinstance(expenses, list):
            raise ValueError("Confirm Schedule C expense categories, including an empty list")
        for item in expenses:
            amount = _reviewed_amount(item, sources, used, owner, trade, "expense")
            categories[item["category"]] += amount
            if item["category"] == "other" and amount:
                cost = sources[item["doc_id"]].business_costs[item["reference"]]
                detail.append({"description": cost.get("description") or item["reference"], "amount": amount / 100})
        worksheets = {}
        for name in ("depreciation", "home_office"):
            if name not in review:
                raise ValueError("Confirm both Schedule C worksheets, using null when inapplicable")
            sheet = review[name]
            worksheets[name] = 0 if sheet is None else _reviewed_amount(sheet, sources, used, owner, trade, name)
        categories["depreciation"] = worksheets["depreciation"]
        returns, goods, other = (_cents(review.get(field)) for field in ("returns", "cost_of_goods", "other_income"))
        income = gross - returns - goods + other
        expenses_total = sum(categories.values())
        profit = income - expenses_total
        home = worksheets["home_office"]
        # Form 8829 line 14 (casualty losses, mortgage interest and real estate
        # taxes) is allowed without profit; lines 27 and 33 only up to it.
        sheet = review["home_office"]
        without_profit = _cents((sources[sheet["doc_id"]].business_costs[sheet["reference"]]
                                 if sheet else {}).get("form_8829_line_14", 0))
        if home > max(profit, without_profit):
            raise ValueError("Review the Schedule C home-office income limit. For actual expenses record "
                             "form_8829_line_14 with the worksheet; the simplified method has none")
        lines = dict(line_1_gross_receipts=gross, line_2_returns_allowances=returns,
                     line_4_cost_of_goods_sold=goods, line_6_other_income=other, line_7_gross_income=income,
                     line_27a_other_expenses=categories["other"], line_28_total_expenses=expenses_total,
                     line_29_tentative_profit=profit,
                     line_30_home_office=home, line_31_net=profit - home)
        totals.update(lines)
        others += detail
        built = _keep_typed_income(activity, {key: value / 100 for key, value in lines.items()})
        rows.append({**activity, **built, "other_expenses_detail": detail,
                     "expense_categories": {key: value / 100 for key, value in categories.items()}})
    if any((r.source_sha256, ref) not in used for r in sources.values() for ref in (r.business_costs or {})):
        raise ValueError("Review every recorded Schedule C cost, including disallowed expenses")
    if receipts:
        raise ValueError("Unassigned Schedule C source. Review its owner and activity")
    built = _keep_typed_income(section, {key: value / 100 for key, value in totals.items()})
    return {**section, **built, "activities": rows, "other_expenses_detail": others}


def schedule_c_net(result: dict, profile: dict) -> float | None:
    """The Schedule 1 line 3 input, or None when Schedule C is inapplicable."""
    if not isinstance(result.get("form_1040"), dict):
        return None
    section = result.get("schedule_c")
    if section is not None and not isinstance(section, dict):
        raise ValueError("schedule_c must be an object")
    section = section or {}
    if not has_business_activity(section) and (profile.get("flags") or {}).get("has_self_employment") is not True:
        return None
    return tied_line_31(section)


def tied_line_31(section: dict) -> float:
    """Line 31 from the form's own arithmetic. The tie-out reaches line 1, so a
    typed line 31 of 0 beside a $40,000 line 1 passed every gate with no
    Schedule 1 income and no SE tax: AA129's symptom, through another line."""
    def line(field, *, signed=False, absent_zero=False):
        value = section.get(field)
        if value is None and absent_zero:
            return 0.0
        return _amount(value, f"Schedule C {field}", allow_negative=signed)

    gross = round(line("line_1_gross_receipts") - line("line_2_returns_allowances", absent_zero=True)
                  - line("line_4_cost_of_goods_sold", absent_zero=True)
                  + line("line_6_other_income", absent_zero=True), 2)
    line_7 = round(line("line_7_gross_income", signed=True), 2)
    if line_7 != gross:
        raise ValueError("Schedule C line 7 must equal line 1 less lines 2 and 4 plus line 6")
    line_29 = round(line_7 - line("line_28_total_expenses"), 2)
    if section.get("line_29_tentative_profit") is not None and round(
            line("line_29_tentative_profit", signed=True), 2) != line_29:
        raise ValueError("Schedule C line 29 must equal line 7 less line 28")
    net = round(line("line_31_net", signed=True), 2)
    if net != round(line_29 - line("line_30_home_office", absent_zero=True), 2):
        raise ValueError("Schedule C line 31 must equal line 29 less line 30")
    return net


def _schedule_c_owners(result: dict, net: float, owners: tuple[str, ...],
                       profile: dict) -> tuple[dict[str, float], set[str]]:
    rows = result["schedule_c"].get("activities")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Record each reviewed Schedule C activity with its owner, line 31 and SE treatment")
    total = 0.0
    taxable: dict[str, float] = {}
    exemptions: set[str] = set()
    activity_ids: set[str] = set()
    for index, row in enumerate(rows, 1):
        where = f"Schedule C activity #{index}"
        if not isinstance(row, dict) or row.get("person") not in owners:
            raise ValueError(f"{where} requires the owner on this return")
        activity_id = row.get("activity_id")
        if not isinstance(activity_id, str) or not activity_id or activity_id != activity_id.strip() or activity_id in activity_ids:
            raise ValueError(f"{where} needs a unique local reference to its reviewed business worksheet")
        activity_ids.add(activity_id)
        owner = row["person"]
        share = _amount(row.get("line_31_net"), f"{where} line 31", allow_negative=True)
        total += share
        taxable.setdefault(owner, 0.0)
        if row.get("se_treatment") == "regular":
            taxable[owner] += share
        elif (row.get("se_treatment") == "approved_form_4361" and row.get("approval_confirmed") is True
              and row.get("ministerial_services") is True
              and (profile.get("flags") or {}).get("has_form_4361_exemption") is True):
            # Form 4361 exempts only a minister's earnings from ministerial
            # services, and the approval is the taxpayer's to state in the
            # interview. Two result.json booleans exempted any business.
            exemptions.add(owner)
        else:
            raise ValueError(f"{where} requires regular SE treatment, or an approved Form 4361 for ministerial "
                             "services stated in the interview (has_form_4361_exemption)")
    if round(total, 2) != net:
        raise ValueError("The reviewed Schedule C activities must add up to Schedule C line 31")
    return taxable, exemptions


_OTHER_SE_WAGES = ("rrta_compensation", "line_8b_form_4137", "line_8c_form_8919")


def _covered_wage_floor(ledger: Iterable, owner: str) -> float:
    return sum(dict(record.key_boxes).get("ss_wages", 0) + dict(record.key_boxes).get("ss_tips", 0)
               for record in ledger if record.person == owner and record.skipped is None)


def _unowned_ss_wages(ledger: Iterable, owners: tuple[str, ...]) -> bool:
    """A W-2 recorded as joint belongs to no Schedule SE line 8a."""
    return any(record.skipped is None and record.person not in owners
               and {"ss_wages", "ss_tips"} & dict(record.key_boxes).keys() for record in ledger)


def _rates(tax_law: dict) -> dict[str, float]:
    federal = tax_law.get("federal")
    ss = federal.get("social_security") if isinstance(federal, dict) else None
    se = federal.get("se_tax") if isinstance(federal, dict) else None
    if not isinstance(ss, dict) or not isinstance(se, dict):
        raise ValueError("The covered-year Social Security and self-employment tax cache is required")
    base = _amount(ss.get("wage_base"), "cached federal.social_security.wage_base")
    ss_rate = 2 * _amount(ss.get("employee_rate"), "cached federal.social_security.employee_rate")
    combined = _amount(se.get("rate"), "cached federal.se_tax.rate")
    factor = _amount(se.get("net_earnings_factor"), "cached federal.se_tax.net_earnings_factor")
    if not (base > 0 and 0 < ss_rate < combined < 1 and 0 < factor < 1):
        raise ValueError("Check the covered-year Social Security and self-employment tax cache")
    return {"ss_wage_base": base, "ss_rate": ss_rate, "medicare_rate": combined - ss_rate,
            "deductible_factor": factor}


def schedule_se_workpaper(result: dict, profile: dict, ledger: Iterable, tax_law: dict,
                          *, require_other_taxes: bool) -> dict | None:
    ledger = tuple(ledger)
    net = schedule_c_net(result, profile)
    if net is None:
        if any((business_deductions.PLAN_BOXES | business_deductions.HEALTH_BOXES).intersection(dict(row.key_boxes))
               for row in ledger if row.skipped is None):
            raise ValueError("Self-employed plan or health contributions require a reviewed Schedule C. Skip a "
                             "partner's statement with that reason and keep its reviewed deduction in line 10")
        stale = result.get("schedule_se")
        if isinstance(stale, dict) and (stale.get("by_owner") or stale.get("schedule_2_line_4_se_tax")
                                        or stale.get("computed_tax_year") is not None):
            # A Schedule SE left behind after Schedule C was removed kept its
            # tax on line 23 and its form in the package, with every gate green.
            raise ValueError("Schedule SE remains without an active Schedule C; remove it or restore Schedule C")
        return None
    meta = result.get("meta") or {}
    year = meta.get("tax_year") or profile.get("tax_year")
    if type(year) is not int or profile.get("tax_year", year) != year:
        raise ValueError("Schedule C and Schedule SE need the covered tax year")
    status = _normalize_filing_status(meta.get("filing_status") or profile.get("filing_status"))
    if profile.get("filing_status") and _normalize_filing_status(profile["filing_status"]) != status:
        raise ValueError("Schedule SE ownership requires agreement on the filing status")
    owners = ("primary", "spouse") if status == "MFJ" else ("primary",)
    taxable, exemptions = _schedule_c_owners(result, net, owners, profile)
    workpaper = result.get("schedule_se")
    inputs = workpaper.get("inputs") if isinstance(workpaper, dict) else None
    if not isinstance(inputs, dict) or type(inputs.get("tax_year")) is not int or inputs["tax_year"] != year:
        raise ValueError("Review Schedule SE inputs for this tax year")
    settled = _settle(inputs, owners, taxable, exemptions, ledger, tax_law, year, net, require_other_taxes)
    settled.update(business_deductions.retirement(inputs, result["schedule_c"]["activities"],
                                                 settled["by_owner"], ledger, tax_law, year, owners))
    settled.update(business_deductions.health(result, profile, ledger, settled))
    return settled


def _settle(inputs, owners, taxable, exemptions, ledger, tax_law, year, net, require_other_taxes) -> dict:
    from agents.lib.tax_computations import compute_se_tax

    by_owner = inputs.get("by_owner")
    if not isinstance(by_owner, dict) or set(by_owner) - set(owners) or set(taxable) - set(by_owner):
        raise ValueError("Review Schedule SE wages and other SE earnings for each owner")
    if _unowned_ss_wages(ledger, owners):
        raise ValueError("Record the employee (primary or spouse) on each W-2 before Schedule SE line 8a")
    if inputs.get("adjustments_exclude_se_deduction") is not True:
        raise ValueError("Confirm remaining Schedule 1 adjustments excluding the Schedule SE deduction")
    adjustments = _amount(inputs.get("remaining_adjustments"), "remaining Schedule 1 adjustments")
    other_taxes = inputs.get("remaining_other_taxes")
    if other_taxes is None and not require_other_taxes:
        taxes = None
    else:
        if inputs.get("other_taxes_exclude_se_tax") is not True:
            raise ValueError("Confirm remaining Schedule 2 Part II taxes excluding Schedule SE")
        taxes = _amount(other_taxes, "remaining Schedule 2 Part II taxes")

    calculated = {}
    for owner in owners:
        if owner not in by_owner:
            continue
        item = by_owner[owner]
        if not isinstance(item, dict) or item.get("confirmed") is not True:
            raise ValueError(f"Confirm Schedule SE wages and additional earnings for the {owner}")
        wages = _amount(item.get("ss_wages"), f"{owner} Schedule SE line 8d")
        # Line 8d is W-2 boxes 3 and 7 plus RRTA, Form 4137 and Form 8919.
        # Only a lower bound let one spouse carry the household's box 3, which
        # used up the wage base and dropped that owner's SE tax.
        extra = sum(_amount(item.get(field, 0), f"{owner} Schedule SE {field}") for field in _OTHER_SE_WAGES)
        if wages != round(_covered_wage_floor(ledger, owner) + extra, 2):
            raise ValueError(f"{owner} Schedule SE line 8d must equal the parsed Social Security wages and "
                             "tips plus any listed RRTA, Form 4137 and Form 8919 amounts")
        supplemental = _amount(item.get("other_net_profit"), f"{owner} other Schedule SE profit or loss", allow_negative=True)
        business_net = taxable.get(owner, 0.0)
        net_subject = round(business_net + supplemental, 2)
        priced = compute_se_tax(net_subject, w2_ss_wages=wages, **(_rates(tax_law) if net_subject > 0 else {}))
        calculated[owner] = {
            "schedule_c_net_subject_to_se": round(business_net, 2),
            "other_net_profit": supplemental,
            "line_8d_social_security_wages": wages,
            "net_earnings": priced["se_earnings"],
            "line_12_se_tax": priced["se_tax"],
            "line_13_deductible_half": priced["deductible_half"],
            "approved_form_4361": owner in exemptions,
        }
    se_tax = round(sum(item["line_12_se_tax"] for item in calculated.values()), 2)
    deduction = round(sum(item["line_13_deductible_half"] for item in calculated.values()), 2)
    return {
        "inputs": inputs, "computed_tax_year": year, "by_owner": calculated,
        "schedule_1_line_3_business_income": net,
        "schedule_1_line_15_deductible_se_tax": deduction,
        "schedule_2_line_4_se_tax": se_tax,
        "line_10_adjustments": round(adjustments + deduction, 2),
        "line_23_other_taxes": round(taxes + se_tax, 2) if taxes is not None else None,
    }


def flow_differences(result: dict, workpaper: dict | None) -> list[str]:
    if workpaper is None:
        return []
    differences = []
    if result.get("schedule_se") != workpaper:
        differences.append("Schedule SE owner workpapers")
    if (result.get("schedule_c") or {}).get("se_tax") != workpaper["schedule_2_line_4_se_tax"]:
        differences.append("Schedule C summary and Schedule 2 line 4 SE tax")
    form = result.get("form_1040") or {}
    for field in ("line_10_adjustments", "line_23_other_taxes"):
        if form.get(field) != workpaper[field]:
            differences.append(f"Form 1040 {field}")
    return differences


def _owner_total(by_owner: dict, field: str) -> float:
    return round(sum(_amount(item.get(field, 0), f"Schedule SE {field}")
                     for item in by_owner.values() if isinstance(item, dict)), 2)


def _medicare_wages(form: dict, ledger: Iterable, by_owner: dict) -> float:
    """Use reviewed Form 8959 line 4 or derive it from the listed W-2 amounts."""
    wage_boxes = []
    for record in ledger:
        boxes = dict(record.key_boxes)
        if record.skipped is None and (record.form_type.casefold() == "w-2"
                                      or boxes.keys() & {"wages", "ss_wages", "medicare_wages"}):
            wage_boxes.append(boxes)
    w2_medicare = round(sum(boxes.get("medicare_wages", 0) for boxes in wage_boxes), 2)
    complete_w2 = bool(wage_boxes) and all("medicare_wages" in boxes for boxes in wage_boxes)
    # Box 5 is never below boxes 3 and 7 (Medicare wages have no base), so a
    # W-2 without box 5 still sets a floor; counting it as zero let a reviewed
    # line 4 drop the wages and raise line 11.
    unread_floor = round(sum(boxes.get("ss_wages", 0) + boxes.get("ss_tips", 0)
                             for boxes in wage_boxes if "medicare_wages" not in boxes), 2)
    tips = _amount(form.get("line_2_unreported_tips", 0), "Form 8959 line 2")
    other = _amount(form.get("line_3_form_8919_wages", 0), "Form 8959 line 3")
    # Form 4137 line 6 and Form 8919 line 6 include the Social Security
    # portions Schedule SE lines 8b and 8c already carry.
    if (tips < _owner_total(by_owner, "line_8b_form_4137")
            or other < _owner_total(by_owner, "line_8c_form_8919")):
        raise ValueError("Form 8959 lines 2 and 3 must include the Form 4137 and Form 8919 wages "
                         "listed on Schedule SE")
    known = round(w2_medicare + unread_floor + tips + other, 2)
    reviewed = form.get("line_4_total_medicare_wages")
    if reviewed is not None:
        wages = _amount(reviewed, "Form 8959 line 4")
        if wages < known or (complete_w2 and wages != known):
            raise ValueError("Form 8959 line 4 disagrees with the parsed Medicare wages and listed tip and wage forms")
        return wages
    if wage_boxes and not complete_w2:
        raise ValueError("Review Form 8959 line 4 using every W-2 Box 5 and any applicable tip or wage forms")
    if not wage_boxes:
        legacy = _amount(form.get("line_1_medicare_wages", 0), "Form 8959 line 1")
        return round(legacy + tips + other, 2)
    return known


def medicare_status_key(filing_status: str) -> str:
    return {"MFJ": "mfj", "MFS": "mfs"}.get(_normalize_filing_status(filing_status), "single")


def _medicare_for_se(result: dict, business: dict, ledger: Iterable, tax_law: dict,
                     filing_status: str) -> dict | None:
    from agents.lib.tax_computations import compute_additional_medicare

    earnings = round(sum(owner["net_earnings"] for owner in business["by_owner"].values()), 2)
    confirmed = business["inputs"].get("other_taxes_exclude_additional_medicare") is True
    existing = result.get(FORM_8959)
    if existing is not None and not isinstance(existing, dict):
        raise ValueError("Form 8959 must be an object")
    form = existing or {}
    if not earnings and not confirmed and not form.get("line_13_se_additional_tax"):
        return None
    by_owner = business["inputs"].get("by_owner") or {}
    wages = _medicare_wages(form, ledger, by_owner)
    federal = tax_law.get("federal") or {}
    law = federal.get("additional_medicare_tax") or {}
    thresholds = law.get("threshold") or {}
    key = medicare_status_key(filing_status)
    threshold = _amount(thresholds.get(key), "cached Additional Medicare Tax threshold")
    rate = _amount(law.get("rate"), "cached Additional Medicare Tax rate")
    if threshold <= 0 or not 0 < rate < 1:
        raise ValueError("Review the covered-year Additional Medicare Tax rate and threshold")
    if not confirmed and wages + earnings <= threshold and not form.get("line_13_se_additional_tax"):
        return None
    if not confirmed:
        raise ValueError("Confirm remaining Schedule 2 taxes excluding Form 8959 before computing Part II")
    remaining = max(0.0, round(threshold - wages, 2))
    part_i = compute_additional_medicare(wages, 0, threshold, 0, rate)
    part_ii = compute_additional_medicare(0, earnings, remaining, 0, rate)
    rrta = _amount(form.get("line_17_rrta_additional_tax", 0), "Form 8959 line 17")
    # Part III taxes RRTA compensation over the same threshold, apart from wages.
    rrta_floor = round(rate * max(0.0, _owner_total(by_owner, "rrta_compensation") - threshold), 2)
    if rrta < rrta_floor:
        raise ValueError("Form 8959 line_17_rrta_additional_tax must include the Additional Medicare Tax on the RRTA "
                         "compensation listed on Schedule SE")
    tips = _amount(form.get("line_2_unreported_tips", 0), "Form 8959 line 2")
    other_wages = _amount(form.get("line_3_form_8919_wages", 0), "Form 8959 line 3")
    return {**form, "computed_tax_year": business["computed_tax_year"],
            "line_1_medicare_wages": round(wages - tips - other_wages, 2),
            "line_4_total_medicare_wages": wages, "line_5_mfj_threshold": threshold,
            "line_7_additional_tax": part_i["additional_tax"],
            "line_8_se_income": earnings, "line_9_threshold": threshold,
            "line_10_medicare_wages": wages, "line_11_remaining_threshold": remaining,
            "line_12_taxable_se_income": part_ii["excess_over_threshold"],
            "line_13_se_additional_tax": part_ii["additional_tax"],
            "line_18_total_additional_tax": round(part_i["additional_tax"] + part_ii["additional_tax"] + rrta, 2)}


def business_tax_workpapers(result: dict, profile: dict, ledger: Iterable, tax_law: dict, *,
                            require_other_taxes: bool) -> tuple[dict | None, dict | None]:
    """Settle Schedule SE and include Form 8959 in the checked line 23 total."""
    business = schedule_se_workpaper(result, profile, ledger, tax_law,
                                    require_other_taxes=require_other_taxes)
    medicare = None
    if business is not None:
        status = _normalize_filing_status((result.get("meta") or {}).get("filing_status")
                                          or profile.get("filing_status"))
        medicare = _medicare_for_se(result, business, ledger, tax_law, status)
    stored = result.get(FORM_8959)
    if medicare is None and isinstance(stored, dict) and stored.get("computed_tax_year") is not None:
        # The Schedule SE guard's twin: a computed Form 8959 left behind kept
        # its Part II in the package after line 23 dropped it.
        raise ValueError("A computed Form 8959 remains that Schedule SE no longer supports; remove "
                         "its computed lines or restore the Schedule SE inputs")
    if business is None:
        return None, None
    other = business["line_23_other_taxes"]
    if medicare is not None and other is not None:
        business["line_23_other_taxes"] = round(other + medicare["line_18_total_additional_tax"], 2)
    return business, medicare


def medicare_differences(result: dict, medicare: dict | None) -> list[str]:
    if medicare is not None and result.get(FORM_8959) != medicare:
        return ["Form 8959 Part II and line 18 disagree with Schedule SE earnings and Medicare wages"]
    return []
