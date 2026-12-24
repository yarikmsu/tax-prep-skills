"""Source-backed Schedule 1 deductions allocated to Schedule C activities."""

from agents.lib.tax_computations._shared import _amount

W2_DEFERRAL = "w2_elective_deferrals"
# IRC 404(a)(3) and 404(h)(1): 25% of pay, which for an owner is earnings less
# half the SE tax and the deduction itself, so 25/125 of the earnings before it.
# Unindexed, and it only refuses: no amount on the return is computed from it.
_EMPLOYER_SHARE = 0.25 / 1.25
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
    if not plans and not sources and residual == inputs["remaining_adjustments"]:
        return {}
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
            if employer[person] > round(earnings * _EMPLOYER_SHARE + 1, 2):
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
