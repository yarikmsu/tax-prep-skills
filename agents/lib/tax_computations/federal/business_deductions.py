"""Source-backed Schedule 1 deductions allocated to Schedule C activities."""
import math

from agents.lib.tax_computations._shared import _amount, qbi_status_key

W2_DEFERRAL = "w2_elective_deferrals"
# IRC 404(a)(3) and 404(h)(1): 25% of pay, which for an owner is earnings less
# half the SE tax and the deduction itself, so 25/125 of the earnings before it.
# Unindexed. On a return it only refuses; a plan caps a SEP-IRA with it.
EMPLOYER_SHARE = 0.25 / 1.25


def normal_deferral(deferral: float, extra: float, elective: float) -> float:
    """The part of an owner's deferrals that counts as normal. Money called extra is normal until the yearly limit is full."""
    return max(deferral, min(elective, deferral + extra))


def owner_plan_room(earned: float, deferral: float, employer: float) -> "dict[str, float]":
    """What the profit alone allows for each part of a one-owner plan (Pub. 560, steps 7, 12 and 16 to 18).

    `earned` is the profit less its half of the SE tax. A SEP-IRA is an `employer` part. The yearly limits are the caller's."""
    room = {"deferral": earned, "employer": min(math.floor(earned * EMPLOYER_SHARE * 100) / 100, (earned - deferral) / 2),
            "catch_up": earned - deferral - employer}
    return {part: max(0.0, most) for part, most in room.items()}
PRE_TAX, ROTH = "solo_401k_deferrals", "solo_401k_roth_deferrals"
PLAN_BOXES = {PRE_TAX, ROTH, "solo_401k_employer", "sep_employer", "plan_deduction_reviewed"}


def money(value, label):
    """A nonnegative amount in cents; the refusal never repeats what was typed."""
    try:
        amount = _amount(value, label)
    except (ValueError, OverflowError):
        raise ValueError(f"{label} must be a finite nonnegative amount") from None
    if round(amount, 2) != amount:
        raise ValueError(f"{label} must be in cents")
    return amount


def retirement(inputs, activities, calculated, ledger, law, year, owners):
    """Reconcile reviewed Pub. 560 worksheets, not a substitute for a plan calculation."""
    sources = {}
    payroll = {}
    for record in ledger:
        if record.skipped is not None:
            continue
        boxes = dict(record.key_boxes)
        if PLAN_BOXES.intersection(boxes):
            sources[record.doc_id] = record
        if W2_DEFERRAL in boxes:
            payroll[record.doc_id] = record
    review = inputs.get("retirement")
    if review is None and not sources and not inputs["remaining_adjustments"]:
        return {}
    if not isinstance(review, dict) or review.get("confirmed") is not True:
        raise ValueError("Review Schedule 1 line 16 and separate other adjustments")
    plans = review.get("plans")
    if not isinstance(plans, list):
        raise ValueError("Record each reviewed retirement plan")
    # A plan deduction left in the total would never reach the QBI base, so a
    # total above zero always says how much of it is unrelated.
    residual = money(review.get("other_adjustments", None if inputs["remaining_adjustments"] or plans else 0),
                     "adjustments excluding lines 15 and 16")
    if not plans and not sources:
        if residual == inputs["remaining_adjustments"]:
            return {}
        raise ValueError("With no retirement plan, retirement.other_adjustments must equal remaining_adjustments, "
                         "the Schedule 1 adjustments without line 15. Correct it, or record the plan")
    from agents.lib.tie_out import _is_w2
    for row in ledger:
        if row.skipped is None and _is_w2(row.form_type, dict(row.key_boxes)) and row.doc_id not in payroll:
            raise ValueError("Confirm elective deferrals, including zero, on each W-2")
    if not plans or law.get("tax_year") != year:
        raise ValueError("Review retirement contributions and covered-year limits")
    limits = (law.get("federal") or {}).get("retirement_401k") or {}
    elective = money(limits.get("elective_deferral"), "elective deferral limit")
    annual = money(limits.get("total_annual_limit"), "annual additions limit")
    if not 0 < elective <= annual:
        raise ValueError("Check the covered-year contribution limits")
    trades = {row["activity_id"]: row for row in activities}
    by_trade: dict[str, float] = {}
    by_owner: dict[str, float] = {}
    employer: dict[str, float] = {}
    additions: dict[str, float] = {}
    deferrals: dict[str, float] = {}
    solo_deferrers = set()
    seen_plans = set()
    seen_sources = set()

    def take(collection, doc, owner):
        record = collection.pop(doc, None) if isinstance(doc, str) else None
        if (record is None or record.person != owner or not record.source_sha256
                or record.source_sha256 in seen_sources
                or (record.source_form or {}).get("tax_year") != year):
            raise ValueError("Missing, duplicate, wrong-year or wrong-owner retirement evidence")
        seen_sources.add(record.source_sha256)
        return dict(record.key_boxes)

    for plan in plans:
        if not isinstance(plan, dict) or plan.get("reviewed") is not True:
            raise ValueError("Review each plan and its contribution limits")
        person = plan.get("person")
        name = plan.get("plan_id")
        if (person not in owners or not isinstance(name, str)
                or not name.strip() or name != name.strip() or (person, name) in seen_plans):
            raise ValueError("Each retirement plan requires a unique owner and plan ID")
        seen_plans.add((person, name))
        kind = plan.get("kind")
        if kind == "w2":
            boxes = take(payroll, plan.get("source"), person)
            deferred = money(boxes.get(W2_DEFERRAL), "W-2 elective deferrals")
            if plan.get("allocations") or plan.get("worksheet"):
                raise ValueError("W-2 deferrals cannot be deducted on Schedule 1")
        else:
            if kind not in ("solo_401k", "sep"):
                raise ValueError("Only SEP and solo 401(k) deductions are supported here. Prepare a return "
                                 "with a SIMPLE or another self-employed plan in tax software")
            if person not in calculated:
                raise ValueError("Review the self-employed plan type and owner")
            boxes = take(sources, plan.get("source"), person)
            worksheet = take(sources, plan.get("worksheet"), person)
            allowed = {"sep_employer"} if kind == "sep" else {PRE_TAX, ROTH, "solo_401k_employer"}
            if (not allowed.intersection(boxes) or PLAN_BOXES.intersection(boxes) - allowed
                    or PLAN_BOXES.intersection(worksheet) != {"plan_deduction_reviewed"}):
                raise ValueError("Plan statement and deduction worksheet must match the plan type")
            if PRE_TAX in boxes and ROTH not in boxes:
                raise ValueError("Say how much of the solo deferral is Roth, including zero: it is not deductible")
            pre_tax, roth = (money(boxes.get(box, 0), "solo deferral") for box in (PRE_TAX, ROTH))
            deferred = round(pre_tax + roth, 2)
            paid = round(deferred + money(boxes.get(kind + "_employer", 0), "employer contribution"), 2)
            deductible = money(worksheet.get("plan_deduction_reviewed"), "reviewed plan deduction")
            additions[person] = round(additions.get(person, 0) + paid, 2)
            if deductible > round(paid - roth, 2) or additions[person] > annual:
                raise ValueError("Review plan deduction, annual additions and employer aggregation")
            allocations = plan.get("allocations")
            if not isinstance(allocations, dict) or not allocations:
                raise ValueError("Allocate the reviewed deduction by trade")
            allocated = 0.0
            for key, value in allocations.items():
                trade = trades.get(key)
                if not trade or trade["person"] != person or trade["se_treatment"] != "regular":
                    raise ValueError("Retirement deduction requires the owner's regular trade")
                amount = money(value, "retirement allocation")
                by_trade[key] = round(by_trade.get(key, 0) + amount, 2)
                if by_trade[key] > max(0, trade["line_31_net"]):
                    raise ValueError("Retirement allocation exceeds the trade profit")
                allocated += amount
            if round(allocated, 2) != deductible:
                raise ValueError("Retirement allocations disagree with reviewed deduction")
            by_owner[person] = round(by_owner.get(person, 0) + deductible, 2)
            owner = calculated[person]
            # IRC 401(c)(2): only the sponsoring business counts. A partnership is
            # another employer, with its own part of half the SE tax.
            profit, other = owner["schedule_c_net_subject_to_se"], max(0, owner["other_net_profit"])
            share = profit / (profit + other) if profit > 0 else 0
            earnings = max(0, round(profit - owner["line_13_deductible_half"] * share, 2))
            if by_owner[person] > earnings:
                raise ValueError("Retirement deduction exceeds owner earnings")
            employer[person] = round(employer.get(person, 0) + max(0, deductible - pre_tax), 2)
            # A dollar for a worksheet kept in whole dollars.
            if employer[person] > round(earnings * EMPLOYER_SHARE + 1, 2):
                raise ValueError("Employer contributions exceed the 25% limit (20% of net self-employment "
                                 "earnings after half the SE tax). Correct the Pub. 560 worksheet")
            if deferred:
                solo_deferrers.add(person)
        deferrals[person] = round(deferrals.get(person, 0) + deferred, 2)
    # Without a solo deferral, a job's own catch-up is not this deduction's concern.
    if any(deferrals[person] > elective for person in solo_deferrers):
        raise ValueError("Combined elective deferrals exceed the ordinary owner limit; review separately")
    total = round(sum(by_trade.values()), 2)
    if sources or payroll or round(total + residual, 2) != inputs["remaining_adjustments"]:
        raise ValueError("Reconcile all plan statements, W-2 deferrals and Schedule 1 line 16 exactly once")
    return {"schedule_1_line_16_retirement": total, "retirement_by_trade": by_trade,
            "elective_deferrals_by_owner": deferrals}


PREMIUM = "se_health_premiums"
COORDINATED = "pub_974_eligible_premiums"
HEALTH_BOXES = {PREMIUM, COORDINATED}
# Years whose final Form 7206 has the line 1-14 arithmetic below.
_FORM_7206_YEARS = (2025, 2026)


def _monthly(row):
    """Ordered January through December. Eligibility for any part excludes the month."""
    months = row.get("months")
    if not isinstance(months, list) or len(months) != 12:
        raise ValueError("Form 7206 needs twelve months of premiums and eligibility")
    paid = eligible = 0.0
    for number, month in enumerate(months, 1):
        if (not isinstance(month, dict) or type(month.get("month")) is not int
                or month["month"] != number):
            raise ValueError("Form 7206 months must run from January through December")
        flags = [month.get(k) for k in ("own_employer", "spouse_employer", "other_family_employer")]
        if any(type(flag) is not bool for flag in flags):
            raise ValueError("Confirm monthly subsidized coverage eligibility for the family")
        amount = money(month.get("premium"), "monthly health premium")
        paid += amount
        if not any(flags):
            eligible += amount
    return round(paid, 2), round(eligible, 2)


def health(result, profile, ledger, settled):
    """Form 7206 for regular Schedule C trades and ordinary medical coverage."""
    from agents.lib.capabilities import CapabilityError, _form_8962_required
    from agents.lib.tie_out import is_form_1095a

    inputs = settled["inputs"]
    review = inputs.get("health")
    sources = {r.doc_id: r for r in ledger if r.skipped is None and HEALTH_BOXES.intersection(dict(r.key_boxes))}
    remaining = round(inputs["remaining_adjustments"] - settled.get("schedule_1_line_16_retirement", 0), 2)
    if review is None and not sources and remaining == 0:
        return {}
    if not isinstance(review, dict) or review.get("confirmed") is not True:
        raise ValueError("Confirm the Schedule 1 line 17 health insurance review")
    policies = review.get("policies")
    if not isinstance(policies, list):
        raise ValueError("Review self-employed health policies")
    other = money(review.get("other_adjustments", None if remaining or policies else 0),
                  "remaining adjustments apart from lines 15–17")
    if not policies and not sources:
        if other != remaining:
            raise ValueError("Adjustments beyond lines 15 and 16 include a premium with no policy recorded")
        return {}
    flags = profile.get("flags") or {}
    year = settled["computed_tax_year"]
    separate = ("Review Form 7206 separately outside regular Schedule C coverage for "
                f"{_FORM_7206_YEARS[0]} to {_FORM_7206_YEARS[-1]}. Prepare this return in tax software")
    # Living abroad excludes nothing by itself: line 12 is Form 2555's exclusion.
    if (year not in _FORM_7206_YEARS or review.get("regular_schedule_c_only") is not True
            or flags.get("claims_foreign_earned_income_exclusion") or result.get("form_2555")):
        raise ValueError(separate)
    trades = {t["activity_id"]: t for t in result["schedule_c"]["activities"]}
    paid: dict[str, float] = {}
    deductions: dict[str, float] = {}
    eligible: dict[str, float] = {}
    medical = money(review.get("other_medical"), "Schedule A medical costs excluding reviewed policies")
    seen = set()

    def read(doc, person, field):
        record = sources.pop(doc, None) if isinstance(doc, str) else None
        if (record is None or record.person != person or not record.source_sha256
                or record.source_sha256 in seen or (record.source_form or {}).get("tax_year") != year
                or HEALTH_BOXES.intersection(dict(record.key_boxes)) != {field}):
            raise ValueError("Missing, duplicate or mismatched Form 7206 source")
        seen.add(record.source_sha256)
        return money(dict(record.key_boxes)[field], field)

    # Publication 974 joins the two only where there is a credit: a Marketplace
    # plan at full price, with both credit questions answered no, is ordinary.
    ptc = result.get("form_8962") or {}
    try:
        credit = (_form_8962_required({**flags, "has_marketplace_insurance": True})
                  or ptc.get("line_24_total_ptc") is not None)
    except CapabilityError:
        raise ValueError("Answer both premium tax credit questions in the profile true or false") from None
    coordinated = set()
    for row in policies:
        key = row.get("activity_id") if isinstance(row, dict) else None
        trade = trades.get(key) if isinstance(key, str) else None
        if not trade or row.get("established_under_trade") is not True:
            raise ValueError("Confirm each insurance policy is established under its trade")
        person = trade["person"]
        owner = settled["by_owner"][person]
        if owner["other_net_profit"] or owner["approved_form_4361"]:
            raise ValueError(separate)
        if type(row.get("marketplace")) is not bool:
            raise ValueError("Say whether each policy was bought through the Marketplace")
        source = row.get("source")
        if not row["marketplace"] and isinstance(source, str) and source in sources and is_form_1095a(sources[source]):
            raise ValueError("A policy on a Form 1095-A was bought through the Marketplace")
        gross, allowed = _monthly(row)
        if gross != read(row.get("source"), person, PREMIUM):
            raise ValueError("Monthly premiums disagree with the insurance statement")
        if credit and row["marketplace"]:
            if (row.get("coordination_reviewed") is not True or not ptc
                    or ptc.get("line_24_total_ptc") is None or row.get("reviewed_8962") != ptc):
                raise ValueError("Review Publication 974 coordination with the current Form 8962")
            adjusted = read(row.get("worksheet"), person, COORDINATED)
            if adjusted > allowed:
                raise ValueError("Coordinated premiums exceed monthly eligible premiums")
            allowed = adjusted
            coordinated.add(key)
        paid[key] = round(paid.get(key, 0) + gross, 2)
        eligible[key] = round(eligible.get(key, 0) + allowed, 2)
    if sources:
        raise ValueError("Reconcile every Form 7206 premium and coordination record")
    forms = []
    for key, premiums in eligible.items():
        person = trades[key]["person"]
        profit = max(0, trades[key]["line_31_net"])
        profits = sum(max(0, t["line_31_net"]) for t in trades.values() if t["person"] == person)
        half = settled["by_owner"][person]["line_13_deductible_half"]
        share = round(half * profit / profits, 2) if profits else 0.0
        retirement_amount = settled.get("retirement_by_trade", {}).get(key, 0)
        limit = max(0, round(profit - share - retirement_amount, 2))
        deductions[key] = min(limit, premiums)
        forms.append({"activity_id": key, "person": person, "line_1_premiums": premiums,
                      "line_4_profit": profit, "line_5_profits": round(profits, 2),
                      "line_7_half_se": share, "line_9_retirement": retirement_amount,
                      "line_13_limit": limit, "line_14_deduction": deductions[key]})
    total = round(sum(deductions.values()), 2)
    if round(total + other, 2) != remaining:
        raise ValueError("Schedule 1 line 17 must equal the allowable Form 7206 deduction")
    remainder = review.get("schedule_a_by_trade", {})
    if not isinstance(remainder, dict) or set(remainder) - set(paid):
        raise ValueError("Match Schedule A health costs to reviewed trades")
    for key, value in remainder.items():
        residual = money(value, "Schedule A residual premium")
        if residual > round(paid[key] - deductions[key], 2) or (key in coordinated and residual):
            raise ValueError("Review Schedule A premiums already deducted or coordinated with Form 8962")
        medical = round(medical + residual, 2)
    # California itemizes by its own election, often beside a federal standard deduction.
    for name in ("schedule_a", "schedule_ca_itemized"):
        schedule = result.get(name) or {}
        recorded = money(schedule.get("medical_expenses") or 0, "itemized medical expenses")
        given = money((schedule.get("inputs") or {}).get("medical_expenses", recorded) or 0, "itemized medical input")
        # A return on the standard deduction can leave its medical costs out.
        unused = not recorded and schedule.get("use_itemized") is not True
        if (max(recorded, given, money(schedule.get("medical_deductible") or 0, "medical deduction")) > medical
                or not unused and not recorded == given == medical):
            raise ValueError(f"Reconcile {name}.medical_expenses with the reviewed medical costs, without the premiums "
                             "Form 7206 deducts")
    return {"schedule_1_line_17_health": total, "health_by_trade": deductions, "forms_7206": forms}


# The TY2025 forms, and the TY2026 drafts (Form 8995 of May 1, 2026 and Form
# 8995-A of May 26, 2026), which add a minimum deduction and renumber after it.
_QBI_YEARS = (2025, 2026)
_QBI_LINES = {
    ("8995", False): ("line_15_qbi_deduction", "line_16_qbi_loss_carryforward",
                      "line_17_reit_ptp_loss_carryforward"),
    ("8995", True): ("line_17_qbi_deduction", "line_18_qbi_loss_carryforward",
                     "line_19_reit_ptp_loss_carryforward"),
    ("8995-A", False): ("line_39_qbi_deduction", "schedule_c_line_6_qbi_loss_carryforward",
                        "line_40_reit_ptp_loss_carryforward"),
    ("8995-A", True): ("line_41_qbi_deduction", "schedule_c_line_6_qbi_loss_carryforward",
                       "line_42_reit_ptp_loss_carryforward")}


def qbi_deduction_line(section, year):
    """The line of a recorded Form 8995 or 8995-A that goes to Form 1040."""
    return _QBI_LINES["8995-A" if section.get("form") == "8995-A" else "8995", year >= 2026][0]


def _reit_dividends(result, ledger):
    total = 0.0
    for record in ledger:
        if record.skipped is not None:
            continue
        boxes = dict(record.key_boxes)
        dividend = money(boxes.get("qbi_dividends", 0), "eligible REIT dividends")
        if dividend > boxes.get("ordinary_dividends", 0):
            raise ValueError("Reconcile REIT dividends to each Form 1099-DIV")
        total += dividend
    total = round(total, 2)
    reported = (result.get("dividend_detail") or {}).get("total_sec_199a")
    if reported is not None and money(reported, "Section 199A dividends") != total:
        raise ValueError("Review eligible Section 199A dividends against the intake ledger")
    return total


def _separate_form(result, inputs, reason, year, limit):
    """The filer's own worked form, where no rule here computes this return's."""
    section = result.get("form_8995_qbi")
    # The builder marks its own form with the year it computed.
    if (inputs.get("separate_form_reviewed") is not True or not isinstance(section, dict)
            or section.get("computed_tax_year") is not None):
        raise ValueError(f"{reason}: work Form 8995 or 8995-A separately, record it in form_8995_qbi and confirm "
                         "qbi_inputs.separate_form_reviewed")
    line = qbi_deduction_line(section, year)
    if money(section.get(line), f"the separate form's {line}") > limit + 1:
        raise ValueError("The separate Form 8995 deduction is above its income limitation")
    return section


def _trade_incomes(activities, reviews, business):
    """Each trade's profit less its own share of half the SE tax, plan and health premiums."""
    if not isinstance(reviews, dict) or set(reviews) != {t["activity_id"] for t in activities}:
        raise ValueError("Match every Form 8995 trade to Schedule C")
    details = {}
    allocated: dict[str, float] = {}
    for trade in activities:
        key, person = trade["activity_id"], trade["person"]
        row = reviews[key]
        if not isinstance(row, dict) or row.get("person") != person or row.get("qualified") is not True:
            raise ValueError("Review each trade's QBI eligibility and ownership")
        half = money(row.get("half_se_tax"), "trade SE allocation")
        allocated[person] = round(allocated.get(person, 0) + half, 2)
        health_amount = business.get("health_by_trade", {}).get(key, 0)
        plan = business.get("retirement_by_trade", {}).get(key, 0)
        details[key] = dict(person=person, profit=trade["line_31_net"], half_se_tax=half, retirement=plan,
                            health=health_amount, net=round(trade["line_31_net"] - half - health_amount - plan, 2))
    for person, half in allocated.items():
        if half != business["by_owner"][person]["line_13_deductible_half"]:
            raise ValueError("QBI allocations disagree with the owner's deductible SE tax")
    return details


def _outside_the_rules(result, flags, inputs, activities, business, year):
    """Why this return's QBI is not only its Schedule C trades and REIT dividends, or None."""
    from agents.lib.yoy_diff import _section_present

    if year not in _QBI_YEARS:
        return f"A year other than {_QBI_YEARS[0]} and {_QBI_YEARS[1]}"
    if inputs.get("other_income_qualified") is not False and (
            _section_present(result, "schedule_e_rentals") or flags.get("has_k1_income")):
        return "A rental or a K-1, unless qbi_inputs.other_income_qualified is false"
    if not activities:
        return None
    if flags.get("claims_foreign_earned_income_exclusion") or _section_present(result, "form_2555"):
        return "Excluded foreign earned income"
    other_counts = inputs.get("other_income_qualified") is not False
    owners = {trade["person"] for trade in activities}
    for person, owner in business["by_owner"].items():
        # A spouse with no Schedule C can have a partnership whose income does not qualify.
        if (owner["other_net_profit"] and (person in owners or other_counts)
                or owner["approved_form_4361"] and person in owners):
            return "Other self-employment income or a Form 4361 exemption"
    reviews = inputs.get("trades")
    if isinstance(reviews, dict) and any(isinstance(row, dict) and row.get("qualified") is False for row in reviews.values()):
        return "A trade that is not a qualified business"
    if inputs.get("ordinary_trades_only") is not True:
        return "A trade that is not an ordinary Schedule C business"
    if flags.get("has_qualified_tips"):
        tips = (result.get("schedule_1a") or {}).get("se_tips_deducted")
        if money(tips, "schedule_1a.se_tips_deducted, 0 for an employee's tips"):
            return "Self-employed tips"
    return None


def qbi(result, profile, law, ledger, business, form, status, net_gain):
    """Derive Form 8995, or Form 8995-A for one trade, from settled return inputs.

    None where the return has no such form, and an empty form where the one
    recorded is this function's own, for income since corrected away."""
    from agents.lib.yoy_diff import _section_present

    inputs = result.get("qbi_inputs")
    inputs = inputs if isinstance(inputs, dict) else {}
    flags, prior = profile.get("flags") or {}, profile.get("prior_year") or {}
    recorded = result.get("form_8995_qbi") or {}
    claimed = bool(form.get("line_13a_qbi_deduction")) or _section_present(result, "form_8995_qbi")
    loss = money(prior.get("qbi_loss_carryforward", 0), "prior QBI loss")
    reit = _reit_dividends(result, ledger)
    if reit and prior.get("reit_ptp_loss_carryforward") is None:
        raise ValueError("Record prior_year.reit_ptp_loss_carryforward, last year's Form 8995 loss of REIT and PTP "
                         "income, 0 for none")
    reit_loss = money(prior.get("reit_ptp_loss_carryforward") or 0, "prior REIT and PTP loss")
    activities = result["schedule_c"]["activities"] if business else []
    if inputs.get("no_qualified_business") is True:
        if inputs.get("trades") or flags.get("qbi_active_trade"):
            raise ValueError("Conflicting qualified business attestations")
        activities = []
    year = (result.get("meta") or {}).get("tax_year") or profile.get("tax_year")
    reason = _outside_the_rules(result, flags, inputs, activities, business, year)
    if not (activities or reit or loss or reit_loss):
        if not claimed:
            return None
        if not reason:
            if recorded.get("computed_tax_year") is not None:
                return {}
            raise ValueError("Form 8995 and line 13a need supported income or loss carryovers")
    if inputs.get("reviewed") is not True:
        raise ValueError("Review each trade and Form 8995 inputs")
    if type(year) is not int or law.get("tax_year") != year:
        raise ValueError("Form 8995 needs the covered year's law")
    federal = law.get("federal") or {}
    column = qbi_status_key(status)
    threshold = money((federal.get("qbi_threshold") or {}).get(column), "QBI threshold")
    rate = _amount(federal.get("qbi_deduction_rate"), "QBI deduction rate")
    if not threshold or not 0 < rate <= 1:
        raise ValueError("Check the covered-year QBI rate and threshold")
    before = max(0.0, round(form["line_11_agi"] - sum(form.get(k, 0) or 0 for k in (
        "line_12_standard_deduction", "line_13b_schedule_1a_deductions",
        "line_13c_charitable_non_itemizer")), 2))
    minimum = federal.get("qbi_minimum") or {}
    active = year >= 2026 and flags.get("qbi_active_trade") is True
    floor = money(minimum.get("amount"), "federal.qbi_minimum, the section 70105 minimum deduction") if active else 0.0
    limit = max(rate * max(0.0, before - net_gain), floor)
    if reason:
        return _separate_form(result, inputs, reason, year, limit)
    details = _trade_incomes(activities, inputs.get("trades"), business) if activities else {}
    current = round(sum(t["net"] for t in details.values()), 2)
    options = {}
    if before > threshold and details:
        row = next(iter(inputs["trades"].values()))
        if len(details) > 1:
            return _separate_form(result, inputs, "Several trades above the threshold", year, limit)
        if type(row.get("is_sstb")) is not bool:
            raise ValueError("Confirm SSTB status for Form 8995-A")
        if row["is_sstb"] and (loss or current <= 0):
            return _separate_form(result, inputs, "A loss with a specified service trade above the threshold", year, limit)
        # With one trade, Schedule C (Form 8995-A) nets the prior loss before the wage limit.
        if current > loss:
            options = dict(w2_wages=money(row.get("w2_wages"), "trade W-2 wages"),
                           ubia=money(row.get("ubia"), "trade UBIA"), is_sstb=row["is_sstb"],
                           phase_in_range=(federal.get("qbi_phase_in_range") or {}).get("mfj" if column == "mfj" else "other"))
    return _qbi_workpaper(year, details, (current, loss, reit, reit_loss), (before, net_gain, threshold, rate), status,
                          options, minimum if active and details else None)


def _qbi_workpaper(year, details, incomes, limits, status, options, minimum):
    from agents.lib.tax_computations import compute_qbi_deduction

    current, loss, reit, reit_loss = incomes
    before, net_gain, threshold, rate = limits
    net, net_reit = round(current - loss, 2), round(reit - reit_loss, 2)
    computed = compute_qbi_deduction(net, max(0.0, net_reit), rate=rate, taxable_income_before_qbi=before,
                                     net_capital_gain=net_gain, threshold=threshold, tax_year=year, filing_status=status,
                                     qbi_minimum=minimum, active_qualified_trade=minimum is not None, **options)
    if computed["over_threshold"] and options and not computed.get("form_8995a_applied"):
        raise ValueError("Form 8995-A is not resolved")
    if computed.get("qbi_minimum_note"):
        raise ValueError("Fetch federal.qbi_minimum, the section 70105 minimum deduction")
    form = "8995-A" if computed["over_threshold"] else "8995"
    deduction, loss_line, reit_line = _QBI_LINES[form, year >= 2026]
    capped = round(min(computed["qbi_component"] + computed["reit_component"], computed["income_cap"]), 2)
    paper = {"form": form, "computed_tax_year": year, "trades": details}
    if form == "8995":
        paper |= {"line_2_total_qbi": current, "line_3_prior_loss": -loss,
                  "line_5_qbi_component": computed["qbi_component"], "line_6_reit_dividends": reit,
                  "line_7_prior_reit_ptp_loss": -reit_loss, "line_9_reit_component": computed["reit_component"],
                  "line_11_before_qbi": before, "line_12_net_gain": net_gain, "line_14_limit": computed["income_cap"]}
    else:
        paper |= {"form_8995a": computed.get("form_8995a"), "schedule_c_prior_loss": -loss, "line_27_qbi_component": computed["qbi_component"],
                  "line_28_reit_dividends": reit, "line_29_prior_reit_ptp_loss": -reit_loss,
                  "line_31_reit_component": computed["reit_component"], "line_33_before_qbi": before,
                  "line_34_net_gain": net_gain, "line_36_limit": computed["income_cap"]}
    if year >= 2026:
        ordinary, least = (("line_15_before_minimum", "line_16_minimum_deduction") if form == "8995"
                           else ("line_39_before_minimum", "line_40_minimum_deduction"))
        paper |= {ordinary: capped, least: computed["qbi_minimum_amount"]}
    return paper | {deduction: computed["total_deduction"], loss_line: computed["loss_carryforward"],
                    reit_line: min(0.0, net_reit)}
