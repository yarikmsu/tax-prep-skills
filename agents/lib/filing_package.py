#!/usr/bin/env python3
"""Paper-filing workpaper, assembly order and checklist for /tax-generate.

NOT an e-file artifact: no MeF XML, no Form 8879 — the skill says so on
page 1 of the package.

Sequence numbers are STRUCTURAL facts printed in the top-right corner of
each official form ("Attachment Sequence No."). They are stable year to
year but not statutorily guaranteed — the skill instructs a spot-check
against the filing year's forms.
"""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from agents.lib.rollover import (  # noqa: E402
    RolloverError,
    projection_refusal,
)
from agents.lib import pdf_render, receipt  # noqa: E402
from agents.lib.tax_computations._shared import _normalize_filing_status  # noqa: E402
from agents.lib.tax_computations.federal.international import (  # noqa: E402
    check_form_8938_required,
    filing_8938_screen,
)
from agents.lib.tax_computations.federal.payments import reviewed_balance_due  # noqa: E402
from agents.lib.tax_computations.state.registry import (  # noqa: E402
    STATE_SECTIONS,
    reviewed_form_years,
)
from agents.lib.tax_computations.charitable import (  # noqa: E402
    form_1098c_attached, form_8283_required, household_appraisal_attached)
from agents.lib.projection import _section_computed  # noqa: E402
from agents.lib.tax_computations import qtp_student_rows  # noqa: E402
from agents.lib.yoy_diff import _section_present  # noqa: E402
from agents.lib.secure_fs import first_non_finite, redact  # noqa: E402
from agents.lib.workspace import (  # noqa: E402
    WorkspaceError,
    add_workspace_argument,
    resolve_under_workspace,
    resolve_workspace,
)


class FilingPackageError(Exception):
    """Raised when the filing package cannot safely be assembled."""


_SCHEDULE_1 = "Schedule 1 (Additional Income and Adjustments)"


# result.json section key → (display title, IRS Attachment Sequence No.).
# Ordered output sorts by sequence; Form 1040 itself is always first and
# carries no sequence number. State forms follow ALL federal attachments.
# Sequence numbers per the official 2024-cycle forms (top-right corner).
# Keys are ACTUAL result_template.json section keys. Schedules 1/2/3/SE/8812
# and Schedule B have no single same-named section — they are DERIVED from
# the computed fields that encode them (see _derived_schedules): omitting
# them made a Schedule C return unfilable as assembled (review P1).
_FEDERAL_SEQUENCE = {
    "form_2210": ("Form 2210 (Underpayment of Estimated Tax)", "06"),
    "schedule_a": ("Schedule A (Itemized Deductions)", "07"),
    "schedule_c": ("Schedule C (Profit or Loss From Business)", "09"),
    "schedule_d": ("Schedule D (Capital Gains and Losses)", "12"),
    "form_8949": ("Form 8949 (Sales and Other Dispositions)", "12A"),
    "form_1116_ftc": ("Form 1116 (Foreign Tax Credit)", "19"),
    "form_6251": ("Form 6251 (Alternative Minimum Tax)", "32"),
    "form_8606": ("Form 8606 (Nondeductible IRAs)", "48"),
    "form_8863": ("Form 8863 (Education Credits)", "50"),
    "form_8889_hsa": ("Form 8889 (Health Savings Accounts)", "52"),
    "form_8995_qbi": ("Form 8995 (QBI Deduction)", "55"),
    "form_8959_additional_medicare": ("Form 8959 (Additional Medicare Tax)", "71"),
    # TY2025 and TY2026 forms both print Attachment Sequence No. 73.
    "form_8962": ("Form 8962 (Premium Tax Credit)", "73"),
}

# From the state registry (W10): it listed California alone, so a New York
# return's package assembled no IT-201.
_STATE_SECTIONS = {key: title for s in STATE_SECTIONS
                   for key, title in s.package_forms}


def _refuse_uncomputed_states(result: dict) -> None:
    """A state form with data but no COMPUTED evidence is parse-stage
    withholding over template zeros: packaged, it prints $0 tax and suppresses
    the balance-due line, a confident under-statement. Present is not
    computed (`projection._section_computed`), so refuse, as the package does
    an uncomputed Form 1040."""
    from agents.lib.tax_computations.state.registry import selected_ny_return, selected_ca_return, ca_section_key
    try:
        selected_ny_return(result)
        ca_form = selected_ca_return(result)
        if ca_form == "540NR":
            section = ca_section_key(ca_form)
            nr = result.get(section)
            if (not isinstance(nr, dict) or type(nr.get("computed_tax_year")) is not int
                    or nr["computed_tax_year"] not in reviewed_form_years(section)
                    or nr["computed_tax_year"] != (result.get("meta") or {}).get("tax_year")
                    or nr.get("allocation_review_current") is not True):
                raise ValueError("selected Form540NR needs its computed return and current allocation review before packaging")
    except ValueError as exc:
        raise FilingPackageError(str(exc)) from None
    for s in STATE_SECTIONS:
        if not s.evidence_fields:
            continue
        if (any(_section_present(result, key) for key, _ in s.package_forms)
                and not _section_computed(result, s.section,
                                          s.evidence_fields)):
            raise FilingPackageError(
                f"result.json carries {s.section} data but no computed "
                f"{s.code} return (every one of {', '.join(s.evidence_fields)} "
                f"is zero or absent) — run /tax-compute's state step before "
                f"packaging, or remove the section if no {s.code} return is "
                f"filed")


def _seq_sort_key(seq: str):
    """'12A' sorts after '12' and before '13'."""
    digits = "".join(ch for ch in seq if ch.isdigit())
    suffix = "".join(ch for ch in seq if not ch.isdigit())
    if not digits:
        raise FilingPackageError(
            f"attachment sequence {seq!r} has no digits — fix the sequence "
            f"table (state/None entries must bypass the sort)")
    return (int(digits), suffix)


def _field_num(section: dict, field: str, what: str) -> float:
    """Numeric field read, repo-strict: absent/None → 0; bool/non-finite/
    non-numeric present values hard-error (a string '1200' silently
    coercing to 0 would drop checklist lines that money depends on)."""
    v = (section or {}).get(field)
    if v is None:
        return 0.0
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise FilingPackageError(f"{what} must be numeric, got {v!r}")
    f = float(v)
    if not math.isfinite(f):
        raise FilingPackageError(f"{what} must be finite, got {v!r}")
    return f


def _derived_schedules(result: dict, *, tax_law: dict | None = None) -> list:
    """Schedules derived from the computed fields that encode them, value-gated
    (not _section_present): a $0 line_19_ctc must not conjure a Schedule 8812.

    Each entry is (title, sequence, section_key). section_key is None for the
    reconstructed schedules that have NO same-named result section (Schedule
    1/2/3/B/SE/8812); Schedule 1 with a benefits workpaper and Schedule
    1-A have real result sections, so their keys are set and the package renders
    the per-provision worksheet detail rather than a bare assembly line."""
    f1040 = result.get("form_1040") or {}
    sch_c = result.get("schedule_c") or {}
    government = result.get("schedule_1_government_benefits")
    government_computed = isinstance(government, dict) and type(government.get("computed_tax_year")) is int
    if isinstance(government, dict) and not government_computed and (
            government.get("other_income") is not None or government.get("computed_tax_year") is not None
            or any(government.get(k) for k in ("unemployment_gross", "family_leave_gross", "total"))):
        raise FilingPackageError("Government-benefits workpaper needs its computed tax-year witness")
    government_income = government_computed and any(_field_num(government, k, "government benefits") != 0 for k in
        ("unemployment_gross", "family_leave_gross", "unemployment_repaid"))
    if government_computed and round(_field_num(government, "total", "government benefits total"), 2) != round(
            _field_num(f1040, "line_8_schedule1_other", "line_8"), 2):
        raise FilingPackageError("Government-benefits workpaper total must equal Form1040 line8")
    other_income = result.get("schedule_1_other_income")
    other_computed = isinstance(other_income, dict) and type(other_income.get("computed_tax_year")) is int
    if isinstance(other_income, dict) and not other_computed and (
            other_income.get("remaining_income") is not None or other_income.get("computed_tax_year") is not None
            or any(other_income.get(k) for k in ("miscellaneous_other_income", "gambling_winnings", "gambling_income", "gambling_business_gross", "total"))):
        raise FilingPackageError("Schedule1 other-income workpaper needs its computed tax-year witness")
    misc_income = other_computed and _field_num(other_income, "miscellaneous_other_income", "MISC other income") != 0
    gambling_income = other_computed and any(_field_num(other_income, k, "W-2G income") != 0 for k in
        ("gambling_winnings", "gambling_income", "gambling_business_gross"))
    qtp_income = other_computed and _field_num(other_income, "qtp_taxable_earnings_on_return", "taxable QTP earnings") != 0
    if other_computed:
        total = _field_num(other_income, "total", "non-benefit Schedule1 total")
        target = (government.get("other_income") if government_computed else
                  f1040.get("line_8_schedule1_other"))
        if round(total, 2) != round(_field_num({"target": target}, "target", "Schedule1 other-income settlement"), 2):
            raise FilingPackageError("Schedule1 other-income workpaper must equal its actual income component")
    out = []
    rental = result.get("schedule_e_rentals") or {}
    rental_active = type(rental.get("computed_tax_year")) is int
    if rental_active:
        if rental["computed_tax_year"] != 2025 or not rental.get("properties"):
            raise FilingPackageError("Residential rentals need the reviewed covered-year property workpapers")
        if rental.get("related_forms_review_current") is not True:
            raise FilingPackageError("Residential rentals need current QBI, NIIT, AMT and income-dependent worksheet review")
        if round(_field_num(rental, "total_schedule1", "rental settlement"), 2) != round(_field_num(f1040, "line_8_schedule1_other", "line8"), 2):
            raise FilingPackageError("Rental workpaper must settle to Form1040 line8")
        # TY2025 printed sequence numbers: ScheduleE13,4562=179,8582=858.
        out.append(("Schedule E (Residential Rental Real Estate)", "13", "schedule_e_rentals"))
        out.append(("Form 8582 passive-loss worksheet", "858", "schedule_e_rentals.federal"))
        for i, prop in enumerate(rental["properties"]):
            if any(a["source"]["placed_in_service"].startswith("2025-") for a in prop["assets"]):
                out.append((f"Form 4562 — {prop['property_id']}", "179", f"schedule_e_rentals.properties.{i}.form_4562"))
    elif any(rental.get(k) for k in ("gross_rents", "operating_expenses", "reported_rents", "properties", "computed_tax_year")):
        raise FilingPackageError("Rental workpapers need their computed tax-year witness")
    if (_field_num(f1040, "line_8_schedule1_other", "line_8") != 0
            or _field_num(f1040, "line_10_adjustments", "line_10") != 0
            or _section_present(result, "schedule_c") or government_income or misc_income or gambling_income
            or qtp_income or rental_active):
        out.append((_SCHEDULE_1, "01",
                    "schedule_1_government_benefits" if government_computed else
                    "schedule_1_other_income" if other_computed else None))
        if government_computed and other_computed:
            out.append(("Schedule 1 non-benefit income worksheet", "01", "schedule_1_other_income"))
    # Schedule 1-A (OBBBA tips/overtime/car-loan/senior below-AGI deductions) —
    # gated on the computed line-13b total. The official form prints Attachment
    # Sequence No. "1A"; _seq_sort_key parses it to (1, "A"), which sorts after
    # Schedule 1 ("01" → (1, "")) and before Schedule 2, so it still attaches
    # right after Schedule 1.
    if _field_num(f1040, "line_13b_schedule_1a_deductions", "line_13b") != 0:
        # line 13b is non-zero, so the `schedule_1a` section MUST carry the
        # per-provision tips/overtime/car-loan/senior worksheet detail —
        # packaging a bare Schedule 1-A row (or a total-only section like
        # {"total": 9000}, which _section_present would wave through) would
        # attach an incomplete form. Require at least one provision object with
        # an `allowed` figure, so an inconsistent result hard-stops instead of
        # emitting a keyed-but-hollow attachment.
        sch1a = result.get("schedule_1a")
        line_13b = _field_num(
            f1040, "line_13b_schedule_1a_deductions", "line_13b")
        allowed_sum = 0.0
        if isinstance(sch1a, dict):
            for p in ("tips", "overtime", "car_loan", "senior"):
                obj = sch1a.get(p)
                if isinstance(obj, dict) and "allowed" in obj:
                    allowed_sum += _field_num(
                        obj, "allowed", f"schedule_1a.{p}.allowed")
        # The per-provision `allowed` amounts must RECONCILE to line 13b — a
        # key check alone would pass a scaffold (every allowed:0) or a stale
        # section whose detail doesn't support the packaged total, attaching a
        # hollow/mismatched Schedule 1-A worksheet.
        if round(allowed_sum, 2) != round(line_13b, 2):
            raise FilingPackageError(
                f"schedule_1a per-provision allowed amounts (sum "
                f"{allowed_sum:.2f}) do not reconcile to Form 1040 line 13b "
                f"({line_13b:.2f}) — the attached Schedule 1-A worksheet must "
                f"support the packaged total; re-run /tax-compute before "
                f"packaging")
        # Car-loan Part IV: a nonzero car-loan deduction needs at least one
        # complete vehicle row (VIN + interest_paid) to complete Schedule 1-A
        # Part IV — a claim with no vehicle detail can't be assembled. (The
        # allowed amount is not reconciled to the row interest: the cap and
        # MAGI phase-out make allowed ≤ personal interest, so equality would
        # false-fail a legitimately capped/phased claim.)
        car_obj = sch1a.get("car_loan") if isinstance(sch1a, dict) else None
        car_allowed = (
            _field_num(car_obj, "allowed", "schedule_1a.car_loan.allowed")
            if isinstance(car_obj, dict) and "allowed" in car_obj else 0.0)
        if car_allowed > 0:
            detail = sch1a.get("car_loan_detail")
            has_row = isinstance(detail, list) and any(
                isinstance(row, dict) and row.get("vin")
                and _field_num(row, "interest_paid",
                               "car_loan_detail.interest_paid") > 0
                for row in detail)
            if not has_row:
                raise FilingPackageError(
                    "schedule_1a.car_loan.allowed is nonzero but "
                    "schedule_1a.car_loan_detail has no complete vehicle row "
                    "(vin + interest_paid) — Schedule 1-A Part IV requires the "
                    "VIN detail to attach; add it before packaging")
        out.append(("Schedule 1-A (Additional Deductions — tips/overtime/"
                    "car-loan/senior)", "1A", "schedule_1a"))
    # BOTH parts read off the 1040, which is where the return states them:
    # Part I is line 17 and Part II is line 23. The AMT test used to read
    # `form_6251.amt` directly, from the days when line 17 had no field — so
    # "is there a Schedule 2 Part I" had one answer on the 1040 and another in
    # `form_6251`, and `return_builder` now derives the first from the second.
    business_tax = result.get("schedule_se") or {}
    for index, _ in enumerate(business_tax.get("forms_7206", [])):
        out.append((f"Form 7206 (Self-Employed Health Insurance) — trade {index + 1}",
                    "206", f"schedule_se.forms_7206.{index}"))
    owners = business_tax.get("by_owner") or {}
    exemption = any(detail.get("approved_form_4361") and not detail.get("line_12_se_tax")
                    for detail in owners.values())
    if (_field_num(f1040, "line_23_other_taxes", "line_23") != 0
            or _field_num(f1040, "line_17_schedule2_part1", "line_17") != 0 or exemption):
        out.append(("Schedule 2 (Additional Taxes)", "02", "schedule_se" if owners else None))
    if (_field_num(f1040, "line_20_schedule3_line8", "line_20") != 0
            or _field_num(f1040, "line_31_schedule3_part2", "line_31") != 0
            or _field_num(f1040, "schedule_3_line_11_excess_ss",
                          "sch3_line11") != 0):
        out.append(("Schedule 3 (Additional Credits and Payments)", "03",
                    None))
    # Schedule B: >$1,500 interest or dividends, or Part III (foreign
    # accounts — mandatory for exactly this toolkit's FBAR audience).
    if (_field_num(f1040, "line_2b_taxable_interest", "line_2b") > 1500
            or _field_num(f1040, "line_3b_ordinary_dividends",
                          "line_3b") > 1500
            or _fbar_state(result)):
        out.append(("Schedule B (Interest and Ordinary Dividends — incl. "
                    "Part III foreign accounts)", "08", None))
    if type(business_tax.get("computed_tax_year")) is int:
        for owner, detail in owners.items():
            if _field_num(detail, "line_12_se_tax", "Schedule SE line 12") > 0:
                out.append((f"Schedule SE (Self-Employment Tax) — {owner}", "17", f"schedule_se.by_owner.{owner}"))
    elif _field_num(sch_c, "se_tax", "schedule_c.se_tax") > 0:
        out.append(("Schedule SE (Self-Employment Tax)", "17", None))
    if (_field_num(f1040, "line_19_ctc", "line_19_ctc") > 0
            or _field_num(f1040, "line_28_refundable_actc", "line_28_refundable_actc") > 0):
        out.append(("Schedule 8812 (Credits for Qualifying Children)", "47",
                    None))
    if form_8283_required(result, tax_law or {}):
        out.append(("Form 8283 (Noncash Charitable Contributions)", "36", None))
    return out


def _form_8938(result: dict, tax_law: dict | None) -> dict | None:
    """Repeat the covered-year screen for the reviewed Form 8938 residence."""
    fatca = result.get("form_8938_fatca")
    if fatca is None:
        return None
    # A list of assets or a bare flag would read as no section at all, dropping
    # the form and Schedule B's foreign-account signal with it.
    if not isinstance(fatca, dict):
        raise FilingPackageError("form_8938_fatca must be an object holding required and accounts.")
    required = fatca.get("required")
    # Any recorded verdict that is not a boolean is refused before presence is
    # read: `"true"` beside no accounts reads as an empty section, which would
    # drop the form and print the no-foreign-accounts line.
    if required is not None and type(required) is not bool:
        raise FilingPackageError("Record form_8938_fatca.required as true or false from check_form_8938_required.")
    # A bare `required: true` is a verdict, though presence reads it as empty.
    if required is not True and not _section_present(result, "form_8938_fatca"):
        return None
    if type(required) is not bool:
        raise FilingPackageError("Record form_8938_fatca.required as true or false from check_form_8938_required.")
    accounts = fatca.get("accounts")
    if required and (not isinstance(accounts, list) or not accounts):
        raise FilingPackageError("Required Form 8938 needs its account records.")
    if not accounts:
        return None
    try:
        status = _normalize_filing_status((result.get("meta") or {}).get("filing_status"))
    except ValueError:
        raise FilingPackageError("Form 8938 counts a spouse's and a joint asset by filing status; "
                                 "record meta.filing_status.") from None
    try:
        if type(fatca.get("lives_abroad")) is bool and _section_data(tax_law or {}, "federal.form_8938_thresholds"):
            screen = filing_8938_screen(fatca, status, tax_law or {})
        else:
            # Only a draft gets here: the filing checks refuse a return with no
            # residence answer or no cached thresholds, and name them on page 1.
            # No filer of a status has a higher threshold than abroad.
            screen = check_form_8938_required(accounts, status, lives_abroad=True)
            if screen["required"] and not required:
                raise ValueError("form_8938_fatca.required is false, but its accounts exceed every Form 8938 "
                                 "threshold for this filing status. Re-run check_form_8938_required.")
    except ValueError as exc:
        raise FilingPackageError(str(exc)) from None
    if not required:
        return None
    if not screen["reported_assets"]:
        raise FilingPackageError("Required Form 8938 needs its account records: none is reported on this return.")
    return screen


def _qtp_worksheet_only(result: dict, section: dict) -> bool:
    """A Form 8863 section kept only for its 529 worksheets claims no credit.

    The tie-out recomputes the tentative credits from the students, so a
    credit anywhere, line 29 included, keeps the form in the package.
    """
    try:
        coordinated = qtp_student_rows(result)
    except ValueError as exc:
        raise FilingPackageError(str(exc)) from None
    figures = [_field_num(section, field, "education credit") for field in
               ("aotc_tentative", "llc_tentative", "refundable_aotc_line29", "nonrefundable_credit_schedule3_line3")]
    figures.append(_field_num(result.get("form_1040"), "line_29_refundable_aotc", "line 29"))
    return bool(coordinated) and not any(figure > 0 for figure in figures)


def assembly_order(result: dict, *, tax_law: dict | None = None) -> list:
    """Paper-assembly order for the sections PRESENT in result.json.

    Returns a list of dicts {key, title, sequence} — Form 1040 first, then
    federal attachments by Attachment Sequence No., then state forms.
    Presence uses the same content rule as the YoY diff (`_section_present`)
    so template scaffolding never generates a phantom attachment line.
    """
    if not isinstance(result, dict):
        raise FilingPackageError("result must be a JSON object")
    if not _section_present(result, "form_1040"):
        raise FilingPackageError(
            "result.json has no computed form_1040 — run /tax-compute first")
    # Compute-evidence marker: parse-stage data alone fills income lines,
    # and packaging an uncomputed return would assemble a wrong filing.
    # meta.limitations is never empty after /tax-compute Step 12 (the same
    # evidence /tax-generate itself hard-gates on).
    if not ((result.get("meta") or {}).get("limitations")):
        raise FilingPackageError(
            "result.json shows no compute evidence (meta.limitations is "
            "empty) — run /tax-compute through Step 12 before packaging")
    _refuse_uncomputed_states(result)
    order = [{"key": "form_1040", "title": "Form 1040", "sequence": None}]
    federal = []
    for key, (title, seq) in _FEDERAL_SEQUENCE.items():
        if _section_present(result, key):
            section = result.get(key) or {}
            # The workpaper also records a simplified election, a deduction or
            # tax not claimed; only a Form 1116 year attaches the form.
            if key == "schedule_c" and len(section.get("activities") or []) > 1:
                for index, trade in enumerate(section["activities"]):
                    federal.append({"key": f"schedule_c.activities.{index}",
                                    "title": f"{title} — trade {index + 1} ({trade.get('person')})", "sequence": seq})
                continue
            if key == "form_8995_qbi" and section.get("form") == "8995-A":
                title, seq = "Form 8995-A (QBI Deduction)", "55A"
            if key == "form_1116_ftc" and section.get("method") != "form_1116":
                continue
            if key == "form_8863" and _qtp_worksheet_only(result, section):
                continue
            if key == "form_2210" and section.get("payment_table") is not None and (
                    section.get("method") == "irs_calculates" or section.get("no_penalty")):
                continue
            if key == "form_8606" and section.get("schema") == "individual-8606/v1":
                people = section.get("by_taxpayer")
                if not isinstance(people, dict) or not people:
                    raise FilingPackageError("Individual Form 8606 worksheets are missing")
                for owner, worksheet in people.items():
                    if owner not in {"primary", "spouse"} or not isinstance(worksheet, dict):
                        raise FilingPackageError("Invalid individual Form 8606 owner/worksheet")
                    if (worksheet.get("line_1_nondeductible_current")
                            or worksheet.get("line_8_converted")
                            or (worksheet.get("line_2_prior_basis") and worksheet.get("line_7_distributions"))):
                        federal.append({"key": f"form_8606.by_taxpayer.{owner}",
                                        "title": f"{title} — {owner}", "sequence": seq})
            else:
                federal.append({"key": key, "title": title, "sequence": seq})
    for title, seq, dkey in _derived_schedules(result, tax_law=tax_law):
        federal.append({"key": dkey, "title": title, "sequence": seq})
    federal.sort(key=lambda e: _seq_sort_key(e["sequence"]))
    order.extend(federal)
    withholding = result.get("other_forms_withholding")
    withholding_computed = isinstance(withholding, dict) and type(withholding.get("computed_tax_year")) is int
    if isinstance(withholding, dict) and not withholding_computed and (
            withholding.get("remaining_withholding") is not None or withholding.get("computed_tax_year") is not None
            or any(withholding.get(k) for k in ("w2g_withholding", "total"))):
        raise FilingPackageError("Other-form withholding needs its computed tax-year witness")
    if withholding_computed:
        if round(_field_num(withholding, "total", "other-form withholding total"), 2) != round(
                _field_num(result.get("form_1040"), "line_25c_other_withholding", "line25c"), 2):
            raise FilingPackageError("Other-form withholding workpaper must equal Form1040 line25c")
        order.append({"key": "other_forms_withholding", "title": "Form 1040 line 25c withholding reconciliation", "sequence": None})
    # Form 8938 files WITH the return but the template models it as an
    # international-compliance block; keep it after the sequenced forms.
    if _form_8938(result, tax_law) is not None:
        order.append({"key": "form_8938_fatca",
                      "title": "Form 8938 (Statement of Specified Foreign "
                               "Financial Assets)", "sequence": "175"})
    for key, title in _STATE_SECTIONS.items():
        if _section_present(result, key):
            order.append({"key": key, "title": title, "sequence": "STATE"})
    from agents.lib.tax_computations.state.registry import selected_ca_return, ca_section_key
    if selected_ca_return(result) == "540NR":
        key = ca_section_key("540NR")
        for suffix, title in (("schedule_ca", "Schedule CA (540NR) allocation worksheet"),
                              ("schedule_p", "Schedule P (540NR) AMT worksheet"),
                              ("schedule_p.ftb_3510", "FTB3510 prior AMT credit worksheet"),
                              ("ftb_3804_cr", "FTB3804-CR owner PTET credit worksheet")):
            order.append({"key": key + "." + suffix, "title": title, "sequence": "STATE"})
    rental = result.get("schedule_e_rentals") or {}
    if rental.get("california") is not None:
        order.append({"key": "schedule_e_rentals.california", "title": "FTB 3801 passive-loss worksheet", "sequence": "STATE"})
        for i, prop in enumerate(rental["properties"]):
            worksheet = prop.get("ftb_3885a") or {}
            if worksheet.get("line_8a") or worksheet.get("line_8b"):
                order.append({"key": f"schedule_e_rentals.properties.{i}.ftb_3885a", "title": f"FTB 3885A — {prop['property_id']}", "sequence": "STATE"})
    return order


def _credits_of_other_forms(result: dict) -> float:
    """What Schedule 3 line 8 holds beside the foreign tax and education credits, which have their own forms here."""
    form, education = result.get("form_1040") or {}, result.get("form_8863") or {}
    known = (_field_num(form, "schedule_3_line_1_foreign_tax_credit", "Schedule 3 line 1")
             + _field_num(education, "nonrefundable_credit_schedule3_line3", "Schedule 3 line 3"))
    other = round(_field_num(form, "line_20_schedule3_line8", "Schedule 3 line 8") - known, 2)
    return other if other > 1 else 0.0  # a line in whole dollars beside credits in cents is no other credit


def _paper_checklists(result: dict, *, tax_law: dict | None = None) -> tuple[list[str], list[str]]:
    """Build the attachment checklist and its signing and submission instructions."""
    _refuse_uncomputed_states(result)
    lines: list[str] = []
    sign_and_file: list[str] = []

    def filing_steps(*items: str) -> None:
        lines.extend(items)
        sign_and_file.extend(items)

    filing_steps(
        "Sign and date Form 1040 (both spouses on a joint return) — an "
        "unsigned return is not filed.",
        "Put Form 1040 first and assemble the federal attachments in the sequence shown in Part 1.",
        "Confirm the current IRS mailing address on irs.gov for where you live and whether "
        "you are enclosing a payment.",
    )
    lines += [
        "Attach each W-2, Copy B, to the front of Form 1040.",
        "Attach a 1099 ONLY when it shows federal income tax withheld "
        "(e.g. 1099-R with withholding).",
        "Attach Form 2441 when box 10 of a W-2 shows dependent care benefits, even with no credit: without its Part III they are taxed as wages.",
    ]
    if other := _credits_of_other_forms(result):
        lines.append(f"Schedule 3 line 8 holds ${other:,.2f} from its lines 2 and 4 to 7. Attach the form that each of those lines names: "
                     "Form 2441 for child and dependent care (line 2), Form 8880 for retirement savings (line 4).")
    if form_8283_required(result, tax_law or {}):
        lines.append("Complete and attach the covered-year Form 8283. Attach appraisal copies when its instructions "
                     "require them and retain the written acknowledgments with the tax records.")
    if household_appraisal_attached(result):
        lines.append("Attach the qualified appraisal and Form 8283 Section B for each clothing or household "
                     "item below good used condition claimed under the appraisal exception.")
    if form_1098c_attached(result, tax_law or {}):
        lines.append("Attach Copy B of each Form 1098-C (or the donee's other contemporaneous written acknowledgment) "
                     "for each donated vehicle over the threshold, one deducted at fair market value included.")
    f1040 = result.get("form_1040") or {}
    rental = result.get("schedule_e_rentals") or {}
    if type(rental.get("computed_tax_year")) is int:
        lines.append("Residential rentals: transfer the property ScheduleE and depreciation workpapers to official covered-year forms. Attach Form4562 for newly placed assets and Form8582 when required by its filing exceptions; retain every asset schedule and suspended-loss origin record. These summary workpapers are not completed official forms.")
        if rental.get("california") is not None:
            lines.append("CA rentals: retain the separate FTB3885A depreciation and FTB3801 passive-loss workpapers; complete and attach official forms when required. ScheduleCA SectionB line5 uses only the final allowed-net difference after both PAL limits, not the raw depreciation difference again.")
    if _field_num(result.get("other_forms_withholding") or {}, "w2g_withholding", "W-2G withholding") > 0:
        lines.append("Attach each Form W-2G, Copy B, showing federal withholding in box 4 to the front of Form 1040.")
    business_tax = result.get("schedule_se") or {}
    for owner, detail in (business_tax.get("by_owner") or {}).items():
        if detail.get("approved_form_4361") and not detail.get("line_12_se_tax"):
            lines.append(f"Schedule 2 line 4: report the approved Form 4361 exception for the {owner} where applicable. Retain the IRS approval.")

    if _section_present(result, "form_8962"):
        lines.append(
            "Form 8962: complete the covered-year form from the reviewed form_8962 lines and attach it "
            "to Form 1040. Do NOT attach Form 1095-A: keep each one, and any CORRECTED one, with the "
            "return records. Line 25 is the total of their column C (line 33C).")

    for index, activity in enumerate((result.get("schedule_c") or {}).get("activities") or [], 1):
        review = activity.get("expense_review") or {}
        if review.get("depreciation"):
            lines.append(f"Schedule C trade {index} — transfer the depreciation worksheet and attach Form 4562 when required.")
        if review.get("home_office"):
            lines.append(f"Schedule C trade {index} — retain the simplified worksheet or attach Form 8829 for actual expenses.")
    if _section_present(result, "form_8949"):
        lines.append(
            "Form 8949: two separate exceptions — Box A/D covered lots "
            "with NO adjustments may be reported directly on Schedule D "
            "lines 1a/8a with NO 8949 and NO attachment at all; for ANY "
            "box, a broker statement carrying the same columns may attach "
            "in place of additional 8949 pages (8949 instructions, "
            "Exception 2).")
    balance_due = _field_num(f1040, "line_37_amount_owed", "line_37")
    remaining_balance = balance_due
    federal_2210 = result.get("form_2210") or {}
    if federal_2210.get("payment_table") is not None:
        lines.append("Form 1040 line 26 uses reviewed federal estimates and any applied overpayment. Retain the IRS payment history, prior-return credit, and any joint-payment allocation with the return records.")
        if federal_2210.get("method") == "irs_calculates":
            lines.append("Form 1040 line 38: leave blank for the IRS to calculate any estimated-tax penalty.")
        try:
            already_paid = reviewed_balance_due(f1040, federal_2210["payment_table"])
        except ValueError as exc:
            raise FilingPackageError(str(exc)) from None
        if already_paid != _field_num(federal_2210, "balance_due_paid", "reviewed federal balance payment"):
            raise FilingPackageError("Form 2210 balance payments disagree with the reviewed payment table")
        if already_paid > balance_due:
            raise FilingPackageError(
                f"Reviewed balance-due payments (${already_paid:,.2f}) exceed Form 1040 line 37 "
                f"(${balance_due:,.2f}). Check each balance_due row against the IRS payment "
                "record; record a payment larger than the balance at the amount applied to it")
        if already_paid > 0:
            remaining_balance = round(balance_due - already_paid, 2)
            lines.append(f"Federal balance after reviewed early payments: ${remaining_balance:,.2f} of Form 1040 line 37 remains to be paid.")
    if remaining_balance > 0:
        filing_steps(
            "Federal balance due: include Form 1040-V — payee 'United "
            "States Treasury', memo with SSN, tax year, and 'Form 1040'; "
            "do NOT staple the payment to the return (or pay via IRS "
            "Direct Pay and skip the voucher).")
    if balance_due > 0:
        lines.append(
            "Owing this year usually means NEXT year needs estimated "
            "payments — run /tax-project for the 1040-ES (and CA 540-ES) "
            "voucher schedule; vouchers are not part of this package.")
    refund = _field_num(f1040, "line_35a_refund", "line_35a")
    if refund > 0:
        lines.append(
            "Refund: complete Form 1040 lines 35b-35d (routing number, "
            "account number, account type) for direct deposit. With a blank "
            "35b-d the IRS first mails a notice (CP53E), and an unanswered "
            "notice delays the paper check by about six weeks.")
    if _section_present(result, "form_8606"):
        lines.append(
            "Form 8606 is PER INDIVIDUAL — on a joint return, each spouse "
            "with nondeductible basis or a conversion files their OWN "
            "8606; individual worksheets in this package are labeled "
            "primary/spouse. Resolve any legacy joint section before filing.")
    from agents.lib.tax_computations.state.registry import (
        CA_FAMILY_CREDIT_LINES, ca_section_key, selected_ca_return,
    )
    ca_form = selected_ca_return(result) or "540"
    ca_key = ca_section_key(ca_form)
    if _section_present(result, ca_key):
        filing_steps(
            f"California Form {ca_form} mails in its OWN envelope to the FTB. "
            "Confirm the current mailing address for returns with or without payment on ftb.ca.gov.",
            f"CA {ca_form} attachments: W-2s (Copy 2) and W-2G/1099/592-B/593 forms showing CA withholding, Schedule CA ({ca_form}) when "
            "present, and a COMPLETE copy of the federal return whenever "
            "any federal schedule other than A or B was filed — for this "
            "toolkit's returns that is almost always.",
        )
        if (form_1098c_attached(result, tax_law or {}, california=True)
                or household_appraisal_attached(result, california=True)
                or form_8283_required(result, tax_law or {}, california=True)):
            lines.append("CA itemized gifts the federal return does not deduct: keep each Form 1098-C, Form 8283 and "
                         "qualified appraisal with the California return, and check the covered-year Schedule CA instructions "
                         "for whether to attach them.")
        ca = result.get(ca_key) or {}
        if any(_field_num(ca, line, f"Form {ca_form} {line}") > 0
               for line in CA_FAMILY_CREDIT_LINES[ca_form]):
            lines.append("CA family credits: attach the completed FTB 3514 to the California return.")
        amt_credit = (ca.get("schedule_p") or {}).get("ftb_3510") or {}
        ptet = ca.get("ftb_3804_cr") or {}
        if _field_num(amt_credit, "line_32", "FTB3510 available credit") > 0:
            lines.append("CA prior-year AMT credit: attach official FTB3510; retain the Schedule P credit-limit worksheet and attach Schedule P as required.")
        if _field_num(ptet, "line_3", "FTB3804-CR available credit") > 0:
            lines.append("CA owner PTET credit: attach official FTB3804-CR, including additional entity pages when needed; retain the Schedule P credit-limit worksheet.")
        penalty = (result.get(ca_key) or {}).get("ftb_5805")
        if isinstance(penalty, dict):
            method = penalty.get("method")
            lines.append("CA estimated-tax penalty: " + (
                "regular FTB5805 workpaper computed; attach the official FTB5805 when PartI requires it (including actual-date withholding)."
                if method == "regular" else
                "FTB billing elected; the unpriced penalty is excluded from this package's balance."
                if method == "ftb_bill" else
                "confirmed external FTB5805/5805F; attach the applicable official form and required waiver/annualized statements."
            ) + " This workpaper is not the official filing form.")
        if balance_due >= 0 and _section_present(result, ca_key):
            ca = result.get(ca_key) or {}
            ca_tax = _field_num(ca, "ca_total_tax", "ca_total_tax")
            ca_paid = (_field_num(ca, "ca_withholding_box17", "ca_wh")
                       + _field_num(ca, "ca_withholding_1099", "ca_1099_wh")
                       + _field_num(ca, "ca_withholding_592b_593", "ca_other_wh")
                       + _field_num(ca, "ca_excess_sdi_credit", "ca_sdi"))
            if ca.get("computed_tax_year") is not None:
                if (type(ca["computed_tax_year"]) is not int
                        or ca["computed_tax_year"] not in reviewed_form_years(ca_key)
                        or ca.get("ca_amount_owed") is None):
                    raise FilingPackageError("checked Form 540 needs its reviewed year and final amount owed")
                ca_due = _field_num(ca, "ca_amount_owed", "CA checked balance")
            else:
                ca_due = max(0, ca_tax - ca_paid)
            if ca_due > 0:
                filing_steps(
                    "CA balance due: check payable to 'Franchise Tax "
                    f"Board' with SSN and the covered year and Form {ca_form} in the "
                    f"memo, or pay via FTB Web Pay (mandatory e-pay may "
                    "apply — R&TC §19011.5).")
        if ca_form == "540NR":
            lines.append("Form540NR: attach ScheduleCA (540NR), applicable ScheduleP (540NR), official credit forms and required federal/withholding attachments. Confirm the current booklet attachment rules. Use tax is reported and paid separately to CDTFA; Form540NR line91 is the ISR penalty.")
    if _section_present(result, "new_york_it201"):
        # The TY2025 IT-201 instructions: Step 11 ("Finish your return"),
        # line 56, line 72's withholding forms and line 80's payment.
        filing_steps(
            "New York Form IT-201 mails to the NYS Tax Department, not the "
            "IRS — a return enclosing a payment and one "
            "without go to DIFFERENT PO boxes; confirm the current addresses "
            "in the IT-201 instructions on tax.ny.gov. Do not staple "
            "anything to it.")
        lines.append(
            "IT-201 attachments: do NOT send federal Form W-2 or 1099-R — "
            "include Form IT-2 (Summary of W-2 Statements) and IT-1099-R "
            "instead, any 1099-G or W-2G showing NYS, NYC or Yonkers tax "
            "withheld, and each IT form or schedule the return uses (IT-196, "
            "IT-225, IT-201-ATT...).")
        ny = result.get("new_york_it201") or {}
        if _field_num(ny.get("yonkers") or {},
                      "line_56_yonkers_nonresident_earnings_tax",
                      "ny_line_56") > 0:
            lines.append(
                "Line 56 (Yonkers nonresident earnings tax): submit Form "
                "Y-203 with the return.")
        if _field_num(ny, "line_80_amount_owed", "ny_owed") > 0:
            lines.append(
                "NY balance due (line 80): pay online at tax.ny.gov, or "
                "enclose a check or money order payable to 'New York State "
                "Income Tax' — last four SSN digits and '{tax year} Income "
                "Tax' on it — with Form IT-201-V, at the payment address.")
    if _section_present(result, "new_york_it203"):
        filing_steps("IT-203 files separately from the federal paper return. Attach IT-2/IT-1099-R, IT-203-B allocation schedules, IT-225, IT-196, IT-203-ATT and supporting credit forms when used; IT-360.1 for part-year NYC. Do not attach federal W-2; use IT-2. Confirm current mailing address at tax.ny.gov. Pay NY balance online or with IT-201-V; extension requires separate IT-370.")
    if _section_present(result, "washington_ltcg_excise"):
        filing_steps("WA excise files separately through My DOR with the federal return copy. Filing is required after a WA extension request or payment even if tax is zero. Final federal changes affecting WA gains or tax require a WA amendment within 90 days. No quarterly vouchers.")
    if _section_present(result, "north_carolina_d400"):
        filing_steps(
            "North Carolina Form D-400 files separately from the federal "
            "paper return. Refund returns use PO Box R; returns without a "
            "refund use PO Box 25000. Confirm the current address in the "
            "covered year's D-401 instructions on ncdor.gov.",
        )
        lines += [
            "D-400 attachments: W-2s and 1099s showing NC withholding; "
            "Schedule S, Schedule A and D-400TC when used; a copy of each "
            "other-state or country return supporting the Part 1 credit; "
            "1099-R for Bailey, and DD-214, 1099-R or similar proof for the "
            "uniformed-services deduction. Attach the federal return unless "
            "it shows an NC address or was filed electronically.",
            "D-400 balance due: pay through NCDOR or include a personalized "
            "D-400V and payment payable to North Carolina Department of "
            "Revenue. An automatic federal extension requires the Federal "
            "Extension circle on D-400; otherwise request D-410. Payment "
            "is still due at the original deadline.",
        ]
    form_8938 = _form_8938(result, tax_law)
    if form_8938 is not None:
        reported = form_8938["reported_assets"]
        line = ("Form 8938: complete the covered-year form and attach it to Form 1040. It reports "
                f"form_8938_fatca.accounts {', '.join(f'#{n}' for n in reported)}, each at the maximum value "
                f"of the entire asset (${form_8938['reported_total_max']:,.2f} in all); keep each asset's "
                "valuation source with the return records.")
        omitted = [n for n in range(1, len(result["form_8938_fatca"]["accounts"]) + 1) if n not in reported]
        if omitted:
            line += f" Not on this return: {', '.join(f'#{n}' for n in omitted)}, the spouse's own."
        lines.append(line)
    filing_steps(
        "To file electronically, check whether you qualify for IRS Free File at irs.gov/freefile "
        "or use tax software. Use Part 3 to find the relevant areas of the software.",
    )
    # FBAR: never a categorical all-clear — absence of the section only
    # means /tax-fbar hasn't run (review P1: gating on the wrong signal
    # printed 'nothing files outside this package' for a foreign-account
    # return; FBAR nonfiling penalties start ~$10K/violation).
    fbar = _fbar_state(result)
    if fbar == "required":
        filing_steps(
            "FBAR (FinCEN 114) is NOT part of this package — it files "
            "separately on the BSA e-filing system (see /tax-fbar).")
    elif fbar == "not_required":
        filing_steps(
            "FBAR (FinCEN 114): /tax-fbar computed that none is required for the foreign accounts here. "
            "Run it again if an account or a maximum balance changes (it files separately on the BSA system).")
    elif fbar:
        filing_steps(
            "FOREIGN-ACCOUNT SIGNALS present but no FBAR decision — the "
            "FBAR determination is PENDING: run /tax-fbar before filing "
            "(it files separately on the BSA system; nonfiling penalties "
            "start around $10K per violation).")
    elif _section_data(result, "form_8938_fatca").get("accounts"):
        filing_steps(
            "The confirmed FBAR inventory is EMPTY, but Form 8938 lists foreign assets in this return. If any of them "
            "is a financial account, run /tax-fbar again before filing: the FBAR and Schedule B Part III depend on it.")
    else:
        filing_steps(
            "No foreign-account signals in this return. If you DO have "
            "foreign accounts, run /tax-fbar — the FBAR files separately "
            "(BSA e-filing), never with this package.")
    return lines, sign_and_file


def attachment_checklist(result: dict, *, tax_law: dict | None = None) -> list[str]:
    """Human checklist for attaching and submitting the return."""
    lines, _ = _paper_checklists(result, tax_law=tax_law)
    return lines


def render_markdown(result: dict, *, disclosures=(), tax_law: dict | None = None) -> str:
    order = assembly_order(result, tax_law=tax_law)
    lines = ["# Filing package — assembly order", "",
             "**NOT an e-file artifact.** No MeF submission, no Form 8879. "
             "For paper filing, transcribe onto the OFFICIAL forms in this "
             "order (each form's Attachment Sequence No. is printed in its "
             "top-right corner — spot-check against the filing year's "
             "forms); for software filing, use the transfer mapping in the "
             "package PDF.", "",
             "| # | Form | Attachment Seq. |", "|---|---|---|"]
    for i, e in enumerate(order, 1):
        lines.append(f"| {i} | {e['title']} | {e['sequence'] or '—'} |")
    lines += ["", "## Attachment checklist", ""]
    for item in attachment_checklist(result, tax_law=tax_law):
        lines.append(f"- [ ] {item}")
    if disclosures:
        lines += ["", "## Source form reconciliation", "", *[f"- {item}" for item in disclosures]]
    return "\n".join(lines) + "\n"


def _draft_banner(checked, *, draft: bool = False) -> str:
    """The header a package carries: NOT VALIDATED for a draft, NOT FULLY
    VERIFIED for a validated one a gate had no verdict to give about, or "".

    On PAGE ONE, beside the limitations manifest the generated PDF already
    prints there: a reader who sees only the assembled forms cannot tell a draft
    from a return, and the one place they are certain to look is the top.

    The second header is the weaker claim and is deliberately NOT the first one:
    the package DOES describe this workspace, and every gate that had a verdict
    passed. What it does not carry is one gate's verification — Step 12.6 on a
    return whose Form 1040 lines 1-38 it does not govern. Stamping that
    "NOT VALIDATED — DRAFT ONLY" would say something false about a correct
    return, and saying nothing would ship the unverified arithmetic silently,
    which AGENTS.md §4 forbids in those words.
    """
    if checked.valid and not draft:
        if not checked.notes:
            return ""
        lines = ["# NOT FULLY VERIFIED", "",
                 "This package describes the workspace and every gate that had "
                 "a verdict passed — but one gate had none:", ""]
        lines += [f"- {note}" for note in checked.notes]
        lines += ["", "---", ""]
        return "\n".join(lines)
    if checked.valid:
        lines = ["# NOT VALIDATED — DRAFT ONLY", "", "This package was assembled with `--draft`.", ""]
        lines += [f"- {note}" for note in checked.notes]
        return "\n".join(lines + [""])
    lines = ["# NOT VALIDATED — DRAFT ONLY", "",
             "This package was assembled with `--draft`. The following items "
             "prevent final filing:", ""]
    lines += [f"- {reason}" for reason in checked.reasons]
    lines += ["", "Resolve open items and re-run /tax-compute before assembling "
                  "the final package.", "", "---", ""]
    return "\n".join(lines)


_LINE_KEY = re.compile(r"line_(\d+)([a-z]?)(?:_|$)")
_NUMBERED_BLOCKS = {
    "schedule_d": ("part_i_short_term", "part_ii_long_term"),
    "new_york_it201": ("nyc", "yonkers", "mctmt", "refundable_credits_and_payments"),
}
_PACKAGE_LINE_LABELS = {
    **pdf_render._NOT_THE_OFFICIAL_LINE,
    ("schedule_d", "line_1c_1099b_box_c"):
        "1099-B Box C (internal name — place per the Schedule D instructions)",
}

_SOFTWARE_SECTIONS = {
    "form_1040": "Federal return / Personal information, income, deductions and payments",
    "01": "Federal income and adjustments",
    "1A": "Federal deductions / Additional deductions",
    "02": "Federal taxes / AMT and other taxes",
    "03": "Federal credits and payments",
    "06": "Federal payments / Underpayment penalty",
    "07": "Federal deductions / Itemized deductions",
    "08": "Federal income / Interest, dividends and foreign accounts",
    "09": "Federal income / Self-employment",
    "12": "Federal income / Capital gains and losses",
    "12A": "Federal income / Investment sales",
    "13": "Federal income / Rental properties",
    "17": "Federal taxes / Self-employment tax",
    "19": "Federal credits / Foreign tax credit",
    "32": "Federal taxes / Alternative minimum tax",
    "36": "Federal deductions / Noncash charitable gifts",
    "47": "Federal credits / Child and dependent credits",
    "48": "Federal income / IRA distributions, basis and conversions",
    "50": "Federal credits / Education",
    "52": "Federal deductions and taxes / Health savings accounts",
    "55": "Federal deductions / Qualified business income",
    "55A": "Federal deductions / Qualified business income",
    "71": "Federal taxes / Additional Medicare Tax",
    "73": "Federal credits / Marketplace health coverage",
    "175": "Federal disclosures / Foreign financial assets",
    "179": "Federal income / Rental property depreciation",
    "858": "Federal income / Rental passive losses",
    "other_forms_withholding": "Federal payments / Other withholding",
    "schedule_ca_itemized": "California return / Deductions and adjustments",
    "california_540nr.schedule_ca": "California return / Allocation of income and deductions",
    "california_540nr.schedule_p": "California return / Alternative minimum tax",
    "california_540nr.schedule_p.ftb_3510": "California return / Prior alternative minimum tax credit",
    "california_540nr.ftb_3804_cr": "California return / Pass-through entity tax credit",
    "schedule_e_rentals.california": "California return / Rental passive losses",
    "ftb_3885a": "California return / Rental property depreciation",
    **{row.section: row.software_section for row in STATE_SECTIONS if row.software_section is not None},
}


def _transfer_rows(order: list[dict]) -> list[tuple[str, str]]:
    rows = []
    for entry in order:
        key = entry["key"] or ""
        software_section = (_SOFTWARE_SECTIONS.get(key)
                            or _SOFTWARE_SECTIONS.get(key.rsplit(".", 1)[-1])
                            or _SOFTWARE_SECTIONS.get(entry["sequence"])
                            or "Enter per the form's instructions.")
        rows.append((entry["title"], software_section))
    return rows


def _names_a_foreign_account(result: dict) -> bool:
    interest, fbar = _section_data(result, "interest_detail"), _section_data(result, "fbar_fincen_114")
    if _fbar_is_computed(result) and fbar.get("required") is False:
        # The confirmed inventory answers, whatever an earlier run left here.
        return interest.get("foreign_accounts_yes") is True
    return (interest.get("foreign_accounts_yes") is True or interest.get("fbar_required") is True
            or fbar.get("required") is True or _section_present(result, "fbar_fincen_114")
            or _section_present(result, "form_8938_fatca"))


def _fbar_is_computed(result: dict) -> bool:
    """Whether the converter wrote the verdict for this return's own year."""
    year = _section_data(result, "meta").get("tax_year")
    return bool(year) and _section_data(result, "fbar_fincen_114").get("computed_tax_year") == year


def _fbar_state(result: dict) -> "str | None":
    """required, pending, not_required, or None where nothing names a foreign account.

    The converter writes "pending", then the verdict with its year. A false with
    no year is an older template's own, and decides nothing."""
    verdict = _section_data(result, "fbar_fincen_114").get("required")
    if verdict is True:
        return "required"
    if verdict == "pending":
        return "pending"
    if not _names_a_foreign_account(result):
        return None
    return "not_required" if verdict is False and _fbar_is_computed(result) else "pending"


def _section_data(result: dict, dotted_key: str) -> dict:
    """Resolve assembly entries that name a workpaper within a dict or list."""
    node = result
    for part in dotted_key.split("."):
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, list) and part.isdecimal() and int(part) < len(node):
            node = node[int(part)]
        else:
            return {}
    return node if isinstance(node, dict) else {}


def _derived_page_values(entry: dict, result: dict, year: int | None) -> dict:
    """Use recorded totals and components for schedules without a full section."""
    form = result.get("form_1040") or {}
    sequence = entry["sequence"]
    if entry["title"] == _SCHEDULE_1:
        return {
            "line_3_schedule_c_profit_or_loss": _section_data(result, "schedule_c").get("line_31_net"),
            "line_10_additional_income_to_form_1040_line_8": form.get("line_8_schedule1_other"),
            "line_16_retirement": _section_data(result, "schedule_se").get("schedule_1_line_16_retirement"),
            "line_17_health": _section_data(result, "schedule_se").get("schedule_1_line_17_health"),
            "line_26_adjustments_to_form_1040_line_10": form.get("line_10_adjustments"),
        }
    if sequence == "02":
        # TY2024 moved AMT to line 2. Form 1040 line 17 also includes any
        # Form 8962 repayment, so it cannot supply the AMT component.
        amt_key = "alternative_minimum_tax"
        part_i = "part_i_total_to_form_1040_line_17"
        part_ii = "part_ii_total_to_form_1040_line_23"
        if year is not None and year >= 2024:
            amt_key = f"line_2_{amt_key}"
            part_i = f"line_3_{part_i}"
            part_ii = f"line_21_{part_ii}"
        elif year is not None and year >= 2019:
            amt_key = f"line_1_{amt_key}"
        return {
            amt_key: _section_data(result, "form_6251").get("amt"),
            part_i: form.get("line_17_schedule2_part1"),
            part_ii: form.get("line_23_other_taxes"),
        }
    if sequence == "03":
        return {
            "line_1_foreign_tax_credit": form.get("schedule_3_line_1_foreign_tax_credit"),
            "line_3_education_credits": _section_data(result, "form_8863").get("nonrefundable_credit_schedule3_line3"),
            "credits_of_lines_2_and_4_to_7": _credits_of_other_forms(result),
            "line_8_nonrefundable_credits_to_form_1040_line_20": form.get("line_20_schedule3_line8"),
            "line_9_net_premium_tax_credit": _section_data(result, "form_8962").get("line_26_net_ptc"),
            "line_10_extension_payment": form.get("schedule_3_line_10_extension_payment"),
            "line_11_excess_social_security_withholding": form.get("schedule_3_line_11_excess_ss"),
            "line_15_other_payments_and_credits_to_form_1040_line_31": form.get("line_31_schedule3_part2"),
        }
    if sequence == "08":
        interest, fbar = _section_data(result, "interest_detail"), _fbar_state(result)
        dividends = _section_data(result, "dividend_detail")
        return {
            "line_1_part_i_interest_by_payer": interest.get("items"),
            "line_4_taxable_interest_to_form_1040_line_2b": form.get("line_2b_taxable_interest"),
            "line_5_part_ii_ordinary_dividends_by_payer": dividends.get("items"),
            "line_6_ordinary_dividends_to_form_1040_line_3b": form.get("line_3b_ordinary_dividends"),
            # An open decision is no answer to line 7a, and neither is a template's false beside it.
            "part_iii_foreign_accounts": (True if _names_a_foreign_account(result) else
                                          None if fbar == "pending" else interest.get("foreign_accounts_yes")),
            "fbar_required": {"required": True, "not_required": False}.get(fbar or "", fbar),
        }
    if sequence == "17" and entry["key"] is None:
        return {"line_12_self_employment_tax": _section_data(result, "schedule_c").get("se_tax")}
    if sequence == "47":
        return {
            "line_14_nonrefundable_credit_to_form_1040_line_19": form.get("line_19_ctc"),
            "line_27_additional_child_tax_credit_to_form_1040_line_28": form.get("line_28_refundable_actc"),
        }
    return {}


def _form_rows(values: dict, section: str, year: int | None) -> tuple[list, list]:
    """Sort official lines numerically and collect the remaining workpaper fields."""
    if section == "california_540":
        return [], pdf_render._rows(values, section=section, number_lines=False)
    fields = dict(values)
    for block in _NUMBERED_BLOCKS.get(section, ()):
        nested = fields.get(block)
        if isinstance(nested, dict):
            fields.update({key: value for key, value in nested.items() if _LINE_KEY.match(key)})
            fields[block] = {key: value for key, value in nested.items() if not _LINE_KEY.match(key)}
    if section == "form_1040":
        for key in ("line_13b_schedule_1a_deductions", "line_13c_charitable_non_itemizer"):
            if fields.get(key) == 0:
                fields.pop(key)
        qbi = "line_13a_qbi_deduction"
        if year is not None and year < 2025 and qbi in fields:
            fields.setdefault("line_13_qbi_deduction", fields.pop(qbi))
    fields = pdf_render.printed_lines(fields, section, year)

    numbered: list[tuple[tuple[int, str], list]] = []
    supporting = {}
    detail = []
    for key, value in fields.items():
        line = _LINE_KEY.match(key)
        if not line:
            supporting[key] = value
            continue
        override = _PACKAGE_LINE_LABELS.get((section, key))
        rows = pdf_render._rows({key: value}, section=section)
        if not rows:
            continue
        if override:
            detail.extend([(override, rows[0][1]), *rows[1:]])
        else:
            numbered.append(((int(line[1]), line[2]), rows))
    numbered.sort(key=lambda item: item[0])
    detail.extend(pdf_render._rows(supporting, section=section))
    return [row for _, rows in numbered for row in rows], detail


def render_pdf(result: dict, out_path: Path, *, checked: receipt.VerifyReport,
               result_sha256: str, draft: bool = False) -> Path:
    """Write the assembly instructions and form workpapers as a private PDF."""
    bad = first_non_finite(result)
    if bad is not None:
        raise FilingPackageError(f"{bad} is not a finite number. Correct result.json before packaging.")
    if not isinstance(result, dict) or not isinstance(result.get("meta"), dict):
        raise FilingPackageError("result.json needs its computed return metadata")
    if not isinstance(result.get("form_1040"), dict):
        raise FilingPackageError("result.json needs its computed Form 1040 object")
    if not checked.valid and not draft:
        raise FilingPackageError("A final PDF requires a valid filing receipt")
    try:
        from reportlab.lib import colors
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import LongTable, PageBreak, Paragraph, TableStyle
    except ImportError as e:  # pragma: no cover - the lock pins reportlab
        raise FilingPackageError("ReportLab is required to render a filing package") from e

    styles = getSampleStyleSheet()
    pdf_render._register_fonts()
    for name in ("Title", "Heading2", "Heading3", "BodyText"):
        styles[name].fontName = pdf_render._FONT

    missing_glyphs: set[str] = set()

    def paragraph(value, style="BodyText"):
        text = redact(value)
        missing_glyphs.update(pdf_render._unrenderable(text))
        indent = len(text) - len(text.lstrip(" "))
        return Paragraph("&nbsp;" * indent + pdf_render._escape(text[indent:]), styles[style])

    def table(headers, rows, widths):
        cells = [[paragraph(value) for value in row] for row in (headers, *rows)]
        return LongTable(cells, colWidths=widths, repeatRows=1, hAlign="LEFT", style=TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e6edfa")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor("#50678c")),
            ("LINEBELOW", (0, 1), (-1, -1), 0.3, colors.HexColor("#d7dfe9")),
        ]))

    order = assembly_order(result, tax_law=checked.filing_law)
    checklist, sign_and_file = _paper_checklists(result, tax_law=checked.filing_law)
    year = result["meta"].get("tax_year")
    year = year if type(year) is int else None
    title = f"Tax Return Filing Package {year}" if year else "Tax Return Filing Package"
    story = [paragraph(title, "Title")]
    for line in _draft_banner(checked, draft=draft).splitlines():
        if line.startswith("# "):
            story.append(paragraph(line[2:], "Heading2"))
        elif line not in ("", "---"):
            story.append(paragraph(line.replace("`--draft`", "--draft")))
    story.extend([
        paragraph("NOT an e-file artifact", "Heading2"),
        paragraph("Transcribe these workpapers onto the official forms. Confirm each line and attachment "
                  "sequence against the instructions for the filing year. This package supplies no MeF "
                  "submission or Form 8879."),
        paragraph("Scope & Limitations", "Heading3"),
        *(paragraph(entry) for entry in pdf_render._limitations(result)),
    ])
    limitations_end = len(story)
    story.extend([
        paragraph("Part 1. Assembly order and attachment checklist", "Heading2"),
        table(("Order", "Form or workpaper", "Attachment Seq."),
              [(str(i), entry["title"], entry["sequence"] or "—") for i, entry in enumerate(order, 1)],
              (48, 315, 93)),
        paragraph("Attachment checklist", "Heading3"),
        *(paragraph(f"• {item}") for item in checklist),
    ])
    if checked.disclosures:
        story.append(paragraph("Source form reconciliation", "Heading3"))
        story.extend(paragraph(item) for item in checked.disclosures)
    story.extend([PageBreak(), paragraph("Part 2. Form workpapers", "Heading2")])
    for i, entry in enumerate(order):
        if i:
            story.append(PageBreak())
        story.append(paragraph(entry["title"], "Heading2"))
        key = entry["key"] or ""
        derived = _derived_page_values(entry, result, year)
        section = _section_data(result, key)
        if key == "form_1040" and section.get("line_13c_charitable_non_itemizer"):
            detail = _section_data(result, "charitable_non_itemizer")
            if detail:
                section = {**section, "charitable_non_itemizer": detail}
        if entry["sequence"] == "02":
            # Its workpaper uses Schedule SE lines, which are supporting
            # detail here even though that owner's Schedule SE is also attached.
            section = {"self_employment_workpaper": section} if section else {}
        if key == "california_540":
            story.append(paragraph("Use the California Form 540 instructions for line placement."))
        numbered, supporting = _form_rows({**derived, **section}, key, year)
        if numbered:
            story.append(table(("Line", "Value"), numbered, (300, 156)))
        if supporting:
            story.append(paragraph("Supporting detail", "Heading3"))
            story.append(table(("Field", "Value"), supporting, (230, 226)))
        if not numbered and not supporting:
            story.append(paragraph("Complete this form using the attachment checklist and the filing-year instructions."))
    story.extend([
        PageBreak(),
        paragraph("Part 3. Transfer mapping", "Heading2"),
        table(("Form or workpaper", "Typical software section"), _transfer_rows(order), (218, 238)),
        PageBreak(),
        paragraph("Part 4. Sign and file", "Heading2"),
        *(paragraph(f"{i}. {step}") for i, step in enumerate(sign_and_file, 1)),
    ])
    if missing_glyphs:
        story.insert(limitations_end, paragraph(
            "Some characters cannot be printed with the PDF font. Check the original workpapers for the affected text."
        ))
    return pdf_render._write_pdf(
        story, out_path, title=title, subject="Paper-filing workpapers",
        result_sha256=result_sha256, draft=draft,
    )


def _main(argv: list) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="agents.lib.filing_package")
    parser.add_argument("--result", required=True)
    add_workspace_argument(parser)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--pdf", action="store_true", help="write the filing package PDF to the workspace")
    parser.add_argument("--out", help="PDF path inside the workspace (requires --pdf)")
    parser.add_argument("--draft", action="store_true",
                        help="assemble anyway when the validation receipt is "
                             "stale, marked NOT VALIDATED on page 1")
    args = parser.parse_args(argv)
    if args.out is not None and not args.pdf:
        parser.error("--out requires --pdf")
    try:
        workspace = resolve_workspace(args.workspace).resolve()
        result_path = resolve_under_workspace(args.result, workspace)
        # Read ONCE, and check THESE bytes below: re-reading to verify checks a
        # file that may no longer be the one being packaged.
        raw = result_path.read_bytes()
        result = json.loads(raw)
        if refusal := projection_refusal(result):
            raise FilingPackageError(refusal)
        # V8: the package is assembled from gates that PASSED on the inputs that
        # are here NOW. Without this, a document arriving after Step 12.7 — the
        # second 1099 on Thursday — produced a filing package on a tie-out that
        # never saw it, and nothing in the package said so.
        #
        # `--draft` is the escape hatch, and it is banner-marked rather than
        # silent: a refusal with no way through is one an agent routes around by
        # not running this command at all, and a draft nobody can tell from a
        # final package is worse than either.
        checked = receipt.verify(workspace, for_filing=True, result_bytes=raw)
        # ...and the file being PACKAGED has to be the file the tie-out gate
        # validated. `--result` takes any path inside the workspace, so a
        # receipt covering `result.json` would otherwise certify a package
        # assembled from `result_draft.json` — a valid receipt on a return no
        # gate ever saw, which is the same defect one level up.
        packaged = receipt.covers_result(workspace, result_path, contents=raw)
        if packaged:
            checked = receipt.VerifyReport(False, checked.reasons + [packaged],
                                           checked.notes, checked.disclosures, filing_law=checked.filing_law)
        if not checked.valid and not args.draft:
            print("REFUSED: the return is not ready for final filing.", file=sys.stderr)
            for reason in checked.reasons:
                print(f"  - {reason}", file=sys.stderr)
            print("\nResolve open items and re-run /tax-compute, or pass "
                  "--draft for a NOT VALIDATED copy.",
                  file=sys.stderr)
            return 2
        if args.pdf:
            year = _section_data(result, "meta").get("tax_year") if isinstance(result, dict) else None
            year = year if type(year) is int else None
            out = resolve_under_workspace(args.out or f"Tax_Return_{year}_Filing_Package.pdf", workspace)
            if out.suffix.lower() != ".pdf" or out == result_path:
                raise FilingPackageError("--out must name a PDF separate from the source result")
            render_pdf(result, out, checked=checked, result_sha256=receipt._sha256(raw), draft=args.draft)
            print(f"wrote {redact(out)}")
        elif args.json:
            print(json.dumps({
                "assembly_order": assembly_order(result, tax_law=checked.filing_law),
                "attachment_checklist": attachment_checklist(result, tax_law=checked.filing_law),
                "validated": checked.valid,
                "receipt": checked.to_dict(),
            }, indent=2))
        else:
            print(_draft_banner(checked) + render_markdown(
                result, disclosures=checked.disclosures, tax_law=checked.filing_law))
    except (WorkspaceError, FilingPackageError, pdf_render.PdfRenderError, RolloverError, receipt.ReceiptError, OSError,
            json.JSONDecodeError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
