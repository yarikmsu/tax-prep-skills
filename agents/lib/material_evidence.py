"""Record material filing outcomes and the workspace inputs they depend on."""

from __future__ import annotations

import argparse
import json
import math
import re
import stat
import sys
from pathlib import Path

from agents.lib import receipt
from agents.lib.rollover import RolloverError, _validate_subpath
from agents.lib.secure_fs import atomic_write, redact
from agents.lib.workspace import (
    WorkspaceError,
    add_workspace_argument,
    hold_workspace,
    resolve_workspace,
)

FILENAME = receipt.MATERIAL_EVIDENCE_NAME
OUTCOMES = ("open", "computed", "reviewed", "not_applicable")
_FORM_PREFIX = "form."
W2_PREFIX = "w2."
SOURCE_PREFIX = "source."
_INPUT_PREFIX = "input."
DEDUCTION_ITEM = "input.deduction_election"
CHARITABLE_SUBSTANTIATION_ITEM = "input.charitable_substantiation"
FORM_1116_ITEM = "input.form_1116_review"
PERSONAL_1099K_ITEM = "input.1099k_personal_routing"
BUSINESS_OVERLAP_ITEM = "input.business_receipt_overlap"
EXCESS_SS_EMPLOYERS_ITEM = "input.excess_ss_employers"
SCHEDULE_D_WORKSHEET_ITEM = "input.schedule_d_tax_worksheet"
FORM_8962_ITEM = "input.form_8962"
CA_FAMILY_CREDITS_ITEM = "input.ca_family_credits"
EIC_ITEM = "input.earned_income_credit"
ADJUSTMENTS_ITEM = "input.adjustments"
OTHER_WITHHOLDING_ITEM = "input.other_withholding"
OTHER_LOSS_ITEM = "input.other_income_loss"
EARNED_INCOME_ITEM = "input.earned_income"
RETIREMENT_ITEM = "input.retirement_income"
OTHER_CA_SUBTRACTIONS_ITEM = "input.ca_other_subtractions"
BENEFITS_ITEM = "input.social_security"
# A required form with a reviewed route closes when its route item is
# reviewed and current; `filing_input_issues` holds that item to the form.
FORM_ROUTES = {"form.marketplace_insurance": FORM_8962_ITEM}
DEDUCTION_METHODS = ("standard", "itemized", "standard_worksheet")
_FILING_INPUT_LABELS = {
    CA_FAMILY_CREDITS_ITEM: "FTB 3514 CalEITC, Young Child and Foster Youth credit worksheets",
    DEDUCTION_ITEM: "Form 1040 line 12 deduction election",
    CHARITABLE_SUBSTANTIATION_ITEM: "Schedule A charitable substantiation",
    FORM_1116_ITEM: "Form 1116 and Schedule B workpapers",
    PERSONAL_1099K_ITEM: "Personal Form 1099-K receipts on a business return",
    BUSINESS_OVERLAP_ITEM: "Overlapping business receipt evidence",
    EXCESS_SS_EMPLOYERS_ITEM: "Schedule 3 line 11 employer identity",
    SCHEDULE_D_WORKSHEET_ITEM: "Schedule D Tax Worksheet for Form 1040 line 16",
    FORM_8962_ITEM: "Form 8962 premium tax credit and each Form 1095-A it reads",
    EIC_ITEM: "Form 1040 line 27 earned income credit worksheet",
    ADJUSTMENTS_ITEM: "Form 1040 line 10 adjustments of Schedule 1 Part II",
    OTHER_WITHHOLDING_ITEM: "Form 1040 line 25c withholding of other forms",
    OTHER_LOSS_ITEM: "Form 1040 line 8 loss, exclusion or other negative amount of Schedule 1 Part I",
    RETIREMENT_ITEM: "Form 1040 lines 4b and 5b where the taxable amount is not box 2a of Form 1099-R",
    EARNED_INCOME_ITEM: "Schedule 8812 line 18a earned income above the W-2s and the business",
    OTHER_CA_SUBTRACTIONS_ITEM: "Schedule CA other subtractions",
    BENEFITS_ITEM: "Form 1040 line 6b taxable Social Security without a confirmed regular worksheet",
    "input.nonrefundable_credits": "Form 1040 lines 19–20 nonrefundable credit worksheets",
    "input.amt": "Form 6251 alternative minimum tax worksheet",
    "input.other_taxes": "Schedule 2 Part II other-tax worksheets",
    "input.payments": "Form 1040 and Form 2210 payment worksheets",
}
# The files that every outcome is bound to. They are not its worksheet.
_RETURN_INPUT = re.compile(r"result\.json|taxpayer_profile\.json|parse_ledger\.json|tax_law_\d{4}\.json", re.IGNORECASE)
_EXCLUDED_INPUTS = {FILENAME, receipt.RECEIPT_NAME, "answers.md"}
# Compared case-folded: on a case-insensitive volume (macOS, Windows)
# `ANSWERS.md` IS answers.md, and an exact match let it through.
_EXCLUDED_FOLDED = {name.casefold() for name in _EXCLUDED_INPUTS}
_NOT_EVIDENCE = ("each evidence reference must name a canonical workspace input: a path from the taxpayer's folder, such as result.json, "
                 "taxpayer_profile.json, the tax-law file, or a file in summaries/ or reviews/. Only answers.md, material_evidence.json and "
                 "validation_receipt.json do not count, because they change later: write such facts to a file in reviews/")
_ID = re.compile(r"[a-z][a-z0-9_.-]{0,95}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
# Ids the tie-out derives from a digest. A hex digest holds a run of nine
# decimal digits about one time in four, which `redact` reads as an
# identifier, so these ids skip that check. The writer refuses manual
# entries under the prefix.
_LEDGER_ID = re.compile(r"(?:source\.[0-9a-f]{64}|w2\.[0-9a-f]{64}\.[12])")


class MaterialEvidenceError(Exception):
    """The material outcome record cannot support final export."""


def _distinct_keys(pairs: list[tuple[str, object]]) -> dict:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise MaterialEvidenceError(f"{FILENAME} contains duplicate keys")
    return data


def _label(value: object) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= 160
            and value == value.strip() and value.isprintable() and redact(value) == value)


def _source_path(name: str) -> Path:
    if not isinstance(name, str) or redact(name) != name or not name.isprintable():
        raise MaterialEvidenceError("each evidence reference must be a safe workspace-relative path")
    path = Path(name)
    if (path.is_absolute() or path.anchor or "\\" in name or ":" in name or ".." in path.parts
            or name != path.as_posix() or not path.parts or name.casefold() in _EXCLUDED_FOLDED):
        raise MaterialEvidenceError(_NOT_EVIDENCE)
    return path


def _dependency(workspace: Path, name: str) -> Path:
    path = _source_path(name)
    try:
        resolved = _validate_subpath(workspace / path, workspace)
    except RolloverError as exc:
        raise MaterialEvidenceError("an evidence reference points outside the workspace") from exc
    if resolved.relative_to(workspace.resolve()).as_posix().casefold() in _EXCLUDED_FOLDED:
        raise MaterialEvidenceError(_NOT_EVIDENCE)
    return resolved


def read(workspace: Path) -> tuple[bytes | None, dict]:
    """Load the exact evidence bytes and validate the versioned record."""
    path = _validate_subpath(workspace / FILENAME, workspace)
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise MaterialEvidenceError(f"{FILENAME} must be a regular file")
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, {}
    try:
        data = json.loads(raw, object_pairs_hook=_distinct_keys)
    except ValueError as exc:
        raise MaterialEvidenceError(f"{FILENAME} is not readable JSON") from exc
    if (not isinstance(data, dict) or type(data.get("version")) is not int
            or data["version"] != 1 or not isinstance(data.get("items"), dict)):
        raise MaterialEvidenceError(f"{FILENAME} must be a version 1 material evidence record")
    _check_items(data["items"])
    return raw, data["items"]


def _check_items(items: dict) -> None:
    for item_id, item in items.items():
        if (not _ID.fullmatch(item_id)
                or (not _LEDGER_ID.fullmatch(item_id) and redact(item_id) != item_id)
                or not isinstance(item, dict)
                or not _label(item.get("label")) or item.get("outcome") not in OUTCOMES):
            raise MaterialEvidenceError(f"{FILENAME} contains an invalid material item")
        inputs = item.get("inputs")
        if (not isinstance(inputs, dict)
                or (item["outcome"] == "open") != (not inputs)):
            raise MaterialEvidenceError(f"{FILENAME} requires source files for each recorded outcome")
        for name, digest in inputs.items():
            _source_path(name)
            if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
                raise MaterialEvidenceError(f"{FILENAME} contains an invalid source digest")


def _write(workspace: Path, items: dict) -> None:
    # The reader's checks, before anything reaches disk: a record its own
    # reader refuses would wedge every later gate on this workspace.
    _check_items(items)
    with atomic_write(workspace / FILENAME) as handle:
        json.dump({"version": 1, "items": items}, handle, indent=2, sort_keys=True)
        handle.write("\n")


def sync_required_forms(workspace: Path, required: dict[str, str]) -> None:
    """Register open forms from the capability gate without changing other items."""
    sync_group(workspace, _FORM_PREFIX,
               {key: {"label": label, "outcome": "open", "inputs": {}}
                for key, label in required.items()})


def sync_group(workspace: Path, prefix: str, replacements: dict) -> None:
    """Replace the records derived from one gate, preserving the other items."""
    _, items = read(workspace)
    updated = {key: item for key, item in items.items() if not key.startswith(prefix)}
    updated.update(replacements)
    if updated != items:
        _write(workspace, updated)


def _sources_unchanged(workspace: Path, item: dict) -> bool:
    for name, previous in item["inputs"].items():
        try:
            path = _dependency(workspace, name)
            if not (path.is_file() and receipt._file_digest(path) == previous):
                return False
        except (OSError, RolloverError, MaterialEvidenceError, receipt.ReceiptError):
            return False
    return True


def _route_closed(workspace: Path, item: dict | None) -> bool:
    return (isinstance(item, dict) and item.get("outcome") == "reviewed"
            and bool(item.get("inputs")) and _sources_unchanged(workspace, item))


def open_items(workspace: Path, items: dict, required: dict[str, str]) -> list[str]:
    """Report open or stale items, including required forms absent from the file.

    A required form stays open unless its reviewed route item is current."""
    reasons = [f"Open material item: {label}." for item_id, label in required.items()
               if not _route_closed(workspace, items.get(FORM_ROUTES.get(item_id, "")))]
    for item_id, item in sorted(items.items()):
        if item_id in required:
            continue
        label = item["label"]
        if item["outcome"] == "open":
            reasons.append(f"Open material item: {label}.")
            continue
        if not _sources_unchanged(workspace, item):
            reasons.append(f"Open material item: {label}. A source changed or is missing.")
    return reasons


def _positive(value) -> bool:
    from agents.lib.tax_law_fetcher import _is_number
    return _is_number(value) and value > 0


def _status_key(result: dict, profile: dict) -> str:
    from agents.lib.projection import _canonical_status
    status = (result.get("meta") or {}).get("filing_status") or profile.get("filing_status")
    return _canonical_status(status, "material filing inputs").lower()


def _above(value, threshold) -> bool:
    """Over a cached threshold; a missing threshold cannot rule the tax out."""
    from agents.lib.tax_law_fetcher import _is_number
    return not _is_number(threshold) or (_is_number(value) and value > threshold)


def _income_rules_out_refundable_credit(form: dict, income_limit, investment_limit) -> bool:
    """Use only Form 1040 amounts that can rule the credit out."""
    from agents.lib.tax_law_fetcher import _is_number

    agi = form.get("line_11_agi")
    if not _is_number(agi) or not _positive(income_limit) or not _positive(investment_limit):
        return False
    if agi >= income_limit:
        return True
    # FTB 3514 Worksheet 1 and the federal investment-income worksheet
    # add these lines in full. Unmodeled amounts can only add to the bound.
    amounts = [value for value in (form.get(line) for line in (
        "line_2a_tax_exempt_interest", "line_2b_taxable_interest", "line_3b_ordinary_dividends",
    )) if value is not None]
    if not all(_is_number(value) and value >= 0 for value in amounts):
        return False
    # A filer may round each line to whole dollars, so the cents are no part of the bound.
    return sum(math.floor(value) for value in amounts) > investment_limit


def _ca_family_credit_status(result: dict, profile: dict, law: dict) -> tuple[bool, bool] | None:
    """Return (claimed, ruled out) for a California return."""
    from agents.lib.tax_computations.state.registry import (
        CA_FAMILY_CREDIT_LINES, ca_section_key, selected_ca_return,
    )
    from agents.lib.tax_law_fetcher import _get_path, declared_state_code
    from agents.lib.yoy_diff import _section_present

    sections = {ca_section_key(variant): lines for variant, lines in CA_FAMILY_CREDIT_LINES.items()}
    if selected_ca_return(result) is None and not any(
        _section_present(result, section) for section in sections
    ):
        return None
    claimed = any(_positive(_get_path(result, f"{section}.{line}"))
                  for section, lines in sections.items() for line in lines)
    year = (result.get("meta") or {}).get("tax_year") or profile.get("tax_year")
    if type(year) is not int or year != law.get("tax_year") or declared_state_code(law) != "CA":
        return claimed, False
    return claimed, _income_rules_out_refundable_credit(
        result.get("form_1040") or {}, _get_path(law, "state.caleitc.income_limit"),
        _get_path(law, "state.caleitc.investment_income_limit"))


def _typed_without_a_document(result: dict, law: dict, ledger: list | None) -> set[str]:
    """Items for amounts that raise a refund and that neither a document nor the engine proves."""
    from agents.lib.tax_computations import _ROUNDING, REVIEWED_EARNED, additional_medicare_withheld
    from agents.lib.tax_computations.federal.source_reconciliation import crypto_income_on_schedule_1
    from agents.lib.tax_computations.state.registry import CA_FAMILY_CREDIT_LINES, ca_section_key
    from agents.lib.tax_law_fetcher import _get_path, _is_number

    def number(value) -> float:
        return value if _is_number(value) else 0.0

    form = result.get("form_1040") or {}
    adjustments = _typed_adjustments(result)
    sheet = result.get("schedule_se") or {}
    other = result.get("other_forms_withholding") or {}
    proved = (other.get("w2g_withholding") or 0) if other.get("computed_tax_year") else 0
    proved += additional_medicare_withheld([dict(row.key_boxes) for row in ledger or [] if row.skipped is None],
                                           number(_get_path(law, "federal.additional_medicare_tax.rate")))[1]
    withheld = form.get("line_25c_other_withholding") or 0
    # A business, a rental and the other tracked income have their own documents. Only the rest of line 8 is typed.
    typed_income = form.get("line_8_schedule1_other")
    for section, field in (("schedule_1_government_benefits", "other_income"), ("schedule_1_other_income", "remaining_income")):
        if _get_path(result, f"{section}.computed_tax_year"):
            typed_income = _get_path(result, f"{section}.{field}")
    # A recorded refund, partnership profit or crypto income inside it must not hide a loss of the same size.
    # A Form 1099-MISC can report the same rewards, and the workpaper keeps that income apart from the typed rest.
    misc = number(_get_path(result, "schedule_1_other_income.miscellaneous_other_income")) if _get_path(result, "schedule_1_other_income.computed_tax_year") else 0.0
    parts = [number(form.get(name)) for name in ("taxable_state_refund", "schedule_e_k1_income")] + [max(0, crypto_income_on_schedule_1(result) - misc)]
    loss = min(parts) < 0 or number(typed_income) - sum(parts) < -_ROUNDING
    # The recorded earned income asks for proof only where the refund of line 28 is not there without it.
    known = number(form.get("line_1z_total_wages")) + number(_get_path(result, "schedule_c.line_31_net")) - number(
        sheet.get("schedule_1_line_15_deductible_se_tax"))
    more_earned = number(form.get(REVIEWED_EARNED)) > known and (
        number(form.get("line_28_refundable_actc")) > .15 * max(0, known - 2500) + _ROUNDING)
    # The builder derives every other California subtraction from a document or a checked federal line.
    ca_less = any(_positive(_get_path(result, f"{ca_section_key(variant)}.schedule_ca_adjustments.other_subtractions"))
                  for variant in CA_FAMILY_CREDIT_LINES)
    return ({EIC_ITEM} if _positive(form.get("line_27_eic")) else set()) | ({ADJUSTMENTS_ITEM} if _positive(adjustments) else set()) | (
        {OTHER_WITHHOLDING_ITEM} if _positive(withheld) and withheld > proved + _ROUNDING else set()) | (
        {OTHER_LOSS_ITEM} if loss else set()) | ({EARNED_INCOME_ITEM} if more_earned else set()) | (
        {OTHER_CA_SUBTRACTIONS_ITEM} if ca_less else set())


def _required_filing_inputs(result: dict, profile: dict, law: dict | None = None, *,
                            ledger: list | None = None) -> dict[str, bool]:
    """Applicable inputs, with True when a positive amount is already claimed
    or the return's own inputs make the item apply."""
    from agents.lib.return_builder import schedule_2_line_1a
    from agents.lib.tax_law_fetcher import _get_path
    from agents.lib.tie_out import filing_medicare_wages, has_rrta_amounts, has_special_rate_gains
    from agents.lib.tax_computations import qtp_student_rows
    from agents.lib.yoy_diff import _section_present
    from agents.lib.tax_computations.charitable import substantiated_gifts

    flags = profile.get("flags") or {}
    form = result.get("form_1040") or {}
    required = {DEDUCTION_ITEM: True}
    if has_special_rate_gains(ledger or [], profile):
        required[SCHEDULE_D_WORKSHEET_ITEM] = True
    if _form_8962_required(result, profile):
        required[FORM_8962_ITEM] = True
    if (result.get("retirement_support") or {}).get("rows"):
        required[RETIREMENT_ITEM] = True
    # `return_builder --check` holds line 6b to a confirmed worksheet. A zero that nobody worked out looks the same as a worked one.
    if (form.get("line_6a_social_security") or form.get("line_6b_taxable_ss")) and not regular_worksheet_confirmed(result):
        required[BENEFITS_ITEM] = True

    def flags_set(*names):
        return any(flags.get(name) is True for name in names)

    def positive_lines(*names):
        return any(_positive(form.get(name)) for name in names)

    # The key /tax-rollover and the template write. `form_8801_carryforward`
    # was read here and in AA114, and nothing writes it, so a prior-year AMT
    # credit (Form 8801 through Schedule 3 line 6b) never asked for review.
    amt_credit = _positive((profile.get("prior_year") or {}).get("amt_credit_carryforward"))
    credits = positive_lines("line_19_ctc", "line_20_schedule3_line8")
    if credits or amt_credit or profile.get("dependents") or result.get("dependents") or flags_set(
            "has_dependent_care", "has_education_expenses", "has_foreign_tax_paid", "has_energy_credits", "has_ev_purchase"):
        required["input.nonrefundable_credits"] = credits
    # Line 17 also holds the Form 8962 repayment (Schedule 2 line 1a), which
    # is not an AMT; an unreadable Form 8962 leaves the whole line to review.
    return_status = (result.get("meta") or {}).get("filing_status") or profile.get("filing_status")
    amt = positive_lines("line_17_schedule2_part1") and _positive(
        round(form["line_17_schedule2_part1"] - schedule_2_line_1a(result, law, return_status, profile), 2))
    if amt or amt_credit or flags_set("has_iso_exercise") or (result.get("schedule_a") or {}).get("use_itemized") is True or _section_present(result, "form_6251"):
        required["input.amt"] = amt
    se_total = (result.get("schedule_se") or {}).get("schedule_2_line_4_se_tax")
    other_tax = form.get("line_23_other_taxes", 0)
    remainder = _positive(other_tax) and round(other_tax, 2) != (se_total or 0)
    # NIIT and Additional Medicare tax apply from the return's own inputs. A
    # line 23 at 0, or equal to the SE tax alone, left a $390,000 joint return
    # with $30,000 of investment income validated with neither tax.
    status = _status_key(result, profile)
    key = {"mfj": "mfj", "qss": "mfj", "mfs": "mfs"}.get(status, "single")
    law = law or {}
    investment = positive_lines("line_2b_taxable_interest", "line_3b_ordinary_dividends",
                                "line_7_capital_gain") or _section_present(result, "schedule_e_rentals")
    niit_applies = investment and _positive(form.get("line_11_agi")) and _above(
        form.get("line_11_agi"), _get_path(law, f"federal.niit.threshold.{key}"))
    business = (result.get("schedule_c") or {}).get("line_31_net")
    # Form 8959 line 8 never nets one spouse's loss against the other's
    # earnings, so the Schedule SE earnings per owner screen as well.
    se_owners = ((result.get("schedule_se") or {}).get("by_owner") or {}).values()
    se_earnings = sum(owner["net_earnings"] for owner in se_owners
                      if isinstance(owner, dict) and _positive(owner.get("net_earnings")))
    if se_earnings and not (isinstance(business, (int, float)) and business >= se_earnings):
        business = se_earnings
    wages = filing_medicare_wages(ledger or [], form.get("line_1a_wages"))
    earnings = 0.0
    for value in (wages, business):
        if isinstance(value, (int, float)) and _positive(value):
            earnings += value
    medicare_key = "single" if status == "qss" else key
    medicare_applies = _positive(earnings) and _above(
        earnings, _get_path(law, f"federal.additional_medicare_tax.threshold.{medicare_key}"))
    # Form 5329 Part II is due for any taxable QTP distribution here, even
    # when the scholarship or credit exception leaves no additional tax.
    qtp_applies = any(_positive(row.get("qtp_taxable_earnings_on_return")) for row in qtp_student_rows(result))
    applies = remainder or niit_applies or medicare_applies or qtp_applies
    if applies or flags_set(
            "has_unreported_or_allocated_tips", "has_household_employees", "has_dependent_unearned_income",
            "has_hsa", "has_1099r") or _section_present(result, "form_8959_additional_medicare"):
        required["input.other_taxes"] = applies

    # Excess Social Security withholding is part of line 31. The tie-out
    # checks it against W-2 boxes 3, 4 and 7 and bounds a railroad employee's
    # share using reported RRTA compensation. The payment review checks the
    # combined worksheet, so any RRTA amount on any active record asks for it,
    # including one the tie-out leaves out because it is not named as a W-2.
    other_payment = form.get("line_31_schedule3_part2", 0)
    has_other_payment = _positive(other_payment)
    dated_payments = (result.get("form_2210") or {}).get("payment_table") is not None
    needs_manual_penalty = not dated_payments and positive_lines("line_38_estimated_tax_penalty")
    if (has_other_payment or needs_manual_penalty or flags_set("filed_extension")
            or has_rrta_amounts(ledger or [])):
        required["input.payments"] = has_other_payment or needs_manual_penalty
    gifts = substantiated_gifts(result)
    if gifts is None or any(gifts):
        required[CHARITABLE_SUBSTANTIATION_ITEM] = True
    if (result.get("form_1116_ftc") or {}).get("method") == "form_1116":
        required[FORM_1116_ITEM] = True
    # A claim the limits rule out is refused by `filing_input_issues` itself.
    required |= dict.fromkeys(_typed_without_a_document(result, law, ledger), True)
    ca_credit = _ca_family_credit_status(result, profile, law)
    if ca_credit is not None and not ca_credit[1]:
        required[CA_FAMILY_CREDITS_ITEM] = ca_credit[0]
    return required


def _form_8962_required(result: dict, profile: dict) -> bool:
    """The capability gate requires the form, or the return carries one."""
    from agents.lib import capabilities
    from agents.lib.yoy_diff import _section_present

    try:
        required = "form.marketplace_insurance" in capabilities.required_form_items(profile)
    except capabilities.CapabilityError:
        required = True
    return required or _section_present(result, "form_8962")


def _form_8962_problem(result: dict, profile: dict, law: dict, ledger: list | None, inputs: dict,
                       bound: set, outcome: str) -> str:
    """The worked form, checked on the captured result and law, and bound to
    every Form 1095-A it reads and to itself."""
    from agents.lib.return_builder import ReturnBuilderError, premium_tax_credit
    from agents.lib.tie_out import ADVANCE_PTC, category_sums, is_form_1095a

    if outcome != "reviewed":
        return "Record the worked Form 8962 as reviewed: the engine does not compute it."
    status = (result.get("meta") or {}).get("filing_status") or profile.get("filing_status")
    try:
        if premium_tax_credit(result, law, status, profile) is None:
            return "Record the worked Form 8962 in result.json form_8962."
    except ReturnBuilderError as exc:
        return redact(str(exc))
    # Every Form 1095-A in the ledger is bound, a skipped one too: the reviewer
    # attaches and sees each form a skip takes out of line 25.
    forms = {record.file for record in ledger or [] if is_form_1095a(record)}
    if not any(record.skipped is None and is_form_1095a(record) for record in ledger or []):
        return "Record each Form 1095-A the form reads in the parse ledger."
    # A yes to advance credit with no advance credit anywhere turns the whole
    # credit into a refund: column C misread as blank, or a wrong answer.
    if (profile.get("flags") or {}).get("has_advance_premium_credit") is True and (
            not result["form_8962"]["line_25_advance_ptc"]
            or not category_sums(ledger or []).get(ADVANCE_PTC)):
        return ("flags.has_advance_premium_credit says advance credit was paid, but Form 8962 "
                "line 25 or the Forms 1095-A column C total is 0. Re-read column C of each "
                "Form 1095-A, or correct the answer.")
    if not forms <= inputs.keys():
        return "Attach each Form 1095-A in the parse ledger, a skipped one included, as a source."
    if not inputs.keys() - bound - forms:
        return "Attach the worked Form 8962 as a source."
    return ""


def _deduction_facts(profile: dict, key: str) -> tuple[bool, bool]:
    """(65 or older or blind, can be claimed as a dependent): the facts that move
    line 12 off the basic amount. The spouse counts only on a joint return."""
    flags = profile.get("flags") or {}
    exemptions = profile.get("ca_exemptions") or {}
    people = ("primary", "spouse") if key == "mfj" else ("primary",)
    older = any(flags.get(f"age_65_plus_{who}") is True or exemptions.get(f"{who}_blind") is True
                for who in people)
    dependent = any(exemptions.get(f"{who}_can_be_claimed") is True for who in people)
    return older, dependent


def _deduction_problem(result: dict, profile: dict, law: dict, method: str | None) -> str:
    from agents.lib.projection import ProjectionError, _full_status_key
    from agents.lib.tax_computations import additional_standard_deduction, age_and_blind_boxes
    from agents.lib.tax_computations._shared import _amount
    from agents.lib.tax_law_fetcher import _get_path

    form = result.get("form_1040") or {}
    try:
        amount = _amount(form.get("line_12_standard_deduction"), "Form 1040 line 12")
        sched_a = result.get("schedule_a") or {}
        if method != "itemized" and (sched_a.get("inputs") or {}).get("mfs_spouse_itemizes") is True:
            return "Use the reviewed Schedule A election when the spouse itemizes."
        if method == "itemized":
            itemized = _amount(sched_a.get("itemized_total"), "Schedule A itemized total")
            if sched_a.get("use_itemized") is not True or round(amount, 2) != round(itemized, 2):
                return "Line 12 must equal the elected Schedule A deduction."
        elif method in ("standard", "standard_worksheet"):
            status = str((result.get("meta") or {}).get("filing_status") or profile.get("filing_status"))
            key = _full_status_key(status, "line 12 deduction election")
            older, dependent = _deduction_facts(profile, key)
            base = _amount(_get_path(law, f"federal.filing_statuses.{key}.standard_deduction"), "cached standard deduction")
            boxes = age_and_blind_boxes(profile, status)
            # On a separate return the boxes of a spouse with no income can count. The profile records the boxes, not the income.
            spouse = age_and_blind_boxes(profile, "MFJ") - boxes if key == "mfs" and method == "standard_worksheet" else 0
            if sched_a.get("use_itemized") is True:
                return "The reviewed standard deduction conflicts with the Schedule A election."
            if method == "standard":
                if older or dependent:
                    return ("Use the reviewed standard deduction worksheet for age, blindness or a filer "
                            "who can be claimed as a dependent.")
                if amount != base or base <= 0:
                    return "Line 12 must equal the covered-year basic standard deduction."
            # The worksheet is for a fact the profile records. Without one it
            # accepted any line 12 with any file attached, the AA113 zero included.
            elif not (older or dependent or spouse):
                return "Use the basic standard deduction: no age, blindness or dependent fact needs the worksheet."
            try:
                added = [additional_standard_deduction(status, boxes + more, _get_path(law, "federal.additional_standard_deduction"))
                         for more in range(spouse + 1)]
            except ValueError as exc:
                return str(exc)
            allowed = added[0] < amount <= base + added[-1] if dependent else amount in [base + more for more in added]
            if not allowed:
                return "Line 12 is outside what the standard deduction worksheet allows for these facts."
        else:
            return "Record the deduction method."
    except (ValueError, TypeError, AttributeError, OverflowError, ProjectionError):
        return "Review the elected deduction and the inputs that support it."
    return ""


def filing_input_issues(captured: dict[str, bytes | None], *, ledger: list | None = None) -> list[str]:
    """Check required outcomes against the snapshots being used at export."""
    from agents.lib.projection import ProjectionError

    try:
        result = json.loads(captured.get("result.json") or b"{}")
        profile = json.loads(captured.get("taxpayer_profile.json") or b"{}")
        evidence = json.loads(captured.get(FILENAME) or b"{}")
        if not all(isinstance(doc, dict) for doc in (result, profile, evidence)) or not isinstance(result.get("form_1040"), dict):
            return []
        items = evidence.get("items") or {}
        law_name = _law_name(result, profile)
        law = json.loads(captured.get(law_name) or b"{}")
        mandatory = {"result.json", "taxpayer_profile.json", law_name}
        reasons = []
        # A property of the return, whatever the item list requires.
        if _ca_family_credit_status(result, profile, law) == (True, True):
            reasons.append(f"{_FILING_INPUT_LABELS[CA_FAMILY_CREDITS_ITEM]}: "
                           "the covered-year limits rule out the claimed credit.")
        if _positive(result["form_1040"].get("line_27_eic")) and (profile.get("flags") or {}).get("may_qualify_for_eic") is False:
            reasons.append(f"{_FILING_INPUT_LABELS[EIC_ITEM]}: the profile answers no to `flags.may_qualify_for_eic`, and line 27 claims the credit. "
                           "Correct the one that is wrong.")
        reasons += _rows_without_their_field(result)
        reasons += _large_amounts_read_once(ledger or [])
        for item_id, positive in _required_filing_inputs(result, profile, law, ledger=ledger).items():
            item = items.get(item_id) or {}
            outcome = item.get("outcome")
            inputs = item.get("inputs") or {}
            prefix = f"Open material item: {_FILING_INPUT_LABELS[item_id]}."
            if item_id == CA_FAMILY_CREDITS_ITEM and outcome == "computed":
                reasons.append(f"{prefix} Record the FTB 3514 outcome as reviewed.")
                continue
            if outcome not in OUTCOMES or outcome == "open":
                reasons.append(prefix)
                continue
            if outcome == "not_applicable" and positive:
                reasons.append(f"{prefix} The return still reports an applicable amount or election.")
                continue
            # The worksheet reads box 2b and 2d amounts the return does not
            # restate, so a re-read source changes only the ledger; the
            # Form 8962 reads each Form 1095-A's column C total there, and
            # line 25c each W-2's boxes 5 and 6.
            bound = mandatory | ({"parse_ledger.json"} if item_id in (SCHEDULE_D_WORKSHEET_ITEM, FORM_8962_ITEM, OTHER_WITHHOLDING_ITEM, EARNED_INCOME_ITEM,
                                                                      RETIREMENT_ITEM) else set())
            if not bound <= inputs.keys() or any(not captured.get(name) or
                    inputs[name] != receipt._sha256(captured[name] or b"") for name in bound):
                ledger_note = " or parse ledger" if "parse_ledger.json" in bound else ""
                reasons.append(f"{prefix} The result, profile or covered-year law{ledger_note} needs fresh review.")
                continue
            method = item.get("deduction_method")
            if not _worksheet_attached(item_id, method, inputs, bound, outcome):
                reasons.append(f"{prefix} Attach the reviewed worksheet as a source.")
                continue
            if item_id == "input.amt" and outcome != "reviewed" and _special_rates_apply(result, profile, ledger):
                reasons.append(f"{prefix} The engine's Form 6251 Part III does not price collectibles gain, "
                               "unrecaptured section 1250 gain or a Form 4952 election. Work the form in tax "
                               "software and record it as reviewed.")
                continue
            if detail := _typed_part_problem(item_id, result, {name for name in inputs if not _RETURN_INPUT.fullmatch(name)}, profile, law, ledger):
                reasons.append(f"{prefix} {detail}")
                continue
            if item_id in (EIC_ITEM, BENEFITS_ITEM) and outcome != "reviewed":
                reasons.append(f"{prefix} Record it as reviewed: the engine does not compute it.")
                continue
            if item_id == SCHEDULE_D_WORKSHEET_ITEM:
                detail = _schedule_d_worksheet_problem(result, profile, outcome)
                if detail:
                    reasons.append(f"{prefix} {detail}")
                    continue
            if item_id == FORM_8962_ITEM:
                detail = _form_8962_problem(result, profile, law, ledger, inputs, bound, outcome)
                if detail:
                    reasons.append(f"{prefix} {detail}")
                continue
            if item_id == DEDUCTION_ITEM:
                detail = _deduction_problem(result, profile, law, method)
                if detail:
                    reasons.append(f"{prefix} {detail}")
            elif item_id == CHARITABLE_SUBSTANTIATION_ITEM:
                from agents.lib.tax_computations.charitable import substantiation_issues

                if outcome != "reviewed":
                    reasons.append(f"{prefix} Record the gift inventory and its evidence as reviewed.")
                    continue
                reasons.extend(f"{prefix} {issue}" for issue in substantiation_issues(result, law, set(inputs) - mandatory))
            elif item_id == FORM_1116_ITEM:
                workpaper = (result["form_1116_ftc"].get("review") or {})
                rows = workpaper.get("categories")
                if (outcome != "reviewed" or not isinstance(rows, list) or not rows
                        or any(not isinstance(row, dict) or not isinstance(row.get("source_ref"), str)
                               or row["source_ref"] not in inputs.keys() - mandatory for row in rows)):
                    reasons.append(f"{prefix} Bind the reviewed form or worksheet for each separate category.")
        return reasons
    except (ValueError, TypeError, AttributeError, OverflowError, ProjectionError):
        return ["Could not validate the material filing inputs."]


def _large_amounts_read_once(ledger: list) -> list[str]:
    from agents.lib.tie_out import _SECOND_READ_THRESHOLD, not_read_twice

    return [f"{redact(record.doc_id)} has an amount of {_SECOND_READ_THRESHOLD:,.0f} or more, and no second reader took {', '.join(missing)} from the document as it is "
            "now. Do step 6.7 of /tax-parse for it and build the ledger again. If a second read is not possible, ask the person to read these amounts from the paper, then "
            "name them in read_by_person." for record in ledger if (missing := not_read_twice(record))]


def _typed_adjustments(result: dict):
    """Form 1040 line 10 without half of the self-employment tax, line 16 and line 17 where the engine works them out from their own documents."""
    sheet = result.get("schedule_se") or {}
    if not sheet.get("computed_tax_year"):
        return (result.get("form_1040") or {}).get("line_10_adjustments")
    return round(((sheet.get("inputs") or {}).get("remaining_adjustments") or 0) - (sheet.get("schedule_1_line_16_retirement") or 0)
                 - (sheet.get("schedule_1_line_17_health") or 0), 2)


def _line_name(row: dict) -> str:
    """One spelling for each line of a form: "13B", "Line 13b", "line 13 (b)" and "13b" are all "13b"."""
    line = str(row.get("line")).strip().lower()
    found = re.fullmatch(r"(?:lines?\W*)?0?(\d{1,2})[\s.(-]*([a-z]{0,2})[\s.):]*", line)
    return found[1] + found[2] if found else line


def _form_line(row: dict) -> str:
    """The number of a row's line, without the letter of its part: "13b" is of line 13."""
    name = _line_name(row)
    number = re.fullmatch(r"(\d{1,2})[a-z]{0,2}", name)
    return number[1] if number else name


def _with_letters(number: int, last: str, reserved: str = "") -> set[str]:
    """6a to 6m and 6z. The letters between are on no form."""
    return {f"{number}{chr(letter)}" for letter in range(ord("a"), ord(last) + 1) if chr(letter) not in reserved} | {f"{number}z"}


# The lines that take an amount, read from the forms of 2024 and 2025, which have the same ones. Left out: a line that is "Reserved for future use"
# (Schedule 1 line 22, Schedule 3 line 6e), a heading (24) and a line for a date or a number (19b). For 2026 Schedule 1 is the same, and Schedule 3 reserves
# line 5b and has a new line 13e.
_SCHEDULE_1_LINES = {"1", "2a", *map(str, range(3, 8)), *_with_letters(8, "v"), *map(str, range(9, 19)), "19a", "20", "21", "23",
                     *_with_letters(24, "k"), "25", "26"}
_SCHEDULE_3_LINES = {"1", "2", "3", "4", "5a", "5b", *_with_letters(6, "m", "e"), *map(str, range(7, 13)), *_with_letters(13, "d"), "14", "15"}
_LINES_OF_THE_YEAR = {year: {"schedule_1_support": _SCHEDULE_1_LINES, "schedule_3_support": _SCHEDULE_3_LINES} for year in (2024, 2025)}
_LINES_OF_THE_YEAR[2026] = {"schedule_1_support": _SCHEDULE_1_LINES, "schedule_3_support": _SCHEDULE_3_LINES - {"5b"} | {"13e"}}
_LAST_LINE = {"schedule_1_support": 26, "schedule_3_support": 15}


def _no_such_line(row: dict, section: str, year: object) -> bool:
    """A year whose form is not in the table yet is held to the numbers of its lines alone."""
    lines = _LINES_OF_THE_YEAR.get(year) if isinstance(year, int) else None
    if lines is not None:
        return _line_name(row) not in lines[section]
    return _form_line(row) not in {str(line) for line in range(1, _LAST_LINE[section] + 1)}


# The typed amounts that no function computes and no box of the ledger shows: the item that reviews each, the section with its rows, and its lines.
_TYPED_PARTS = {
    "line_10_adjustments": (ADJUSTMENTS_ITEM, "schedule_1_support", tuple(str(line) for line in range(11, 25))),
    "schedule_3_lines_4_to_7_other_credits": ("input.nonrefundable_credits", "schedule_3_support", ("4", "5", "6", "7")),
    "schedule_3_line_10_extension_payment": ("input.payments", "schedule_3_support", ("10",)),
    "schedule_3_lines_12_to_14_other_payments": ("input.payments", "schedule_3_support", ("12", "13", "14"))}


# Lines of Schedule 3 that only add up the letters of another line: 6a to 6z on line 7, 13a to 13z on line 14.
_SUM_LINES = {"7": "6", "14": "13"}
_STUDENT_LOAN_CAP = 2500.0  # section 221(b)(1), not indexed


def _one_line(first: str, second: str) -> bool:
    """The same line, or "13" beside "13b": a year whose form is not in the table yet takes both."""
    short, long = sorted((first, second), key=len)
    return short == long or short.isdigit() and long.rstrip("abcdefghijklmnopqrstuvwxyz") == short


def _rows_of(result: dict, section: str, lines: tuple[str, ...]) -> list[dict]:
    rows = (result.get(section) or {}).get("rows") or []
    return [row for row in rows if isinstance(row, dict) and _form_line(row) in lines]


def regular_worksheet_confirmed(result: dict) -> bool:
    evidence = result.get("social_security_worksheet")
    return isinstance(evidence, dict) and evidence.get("regular_worksheet_confirmed") is True


def worksheet_adjustments(result: dict) -> float:
    """What the Social Security worksheet takes off: Schedule 1 lines 11 to 20, 23 and 25, so line 10 without student loan interest (line 21)."""
    loan = 0.0
    for row in _rows_of(result, "schedule_1_support", ("21",)):
        amount = row.get("amount")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not 0 <= amount < math.inf:
            raise ValueError("the row for line 21 in schedule_1_support.rows needs an amount of zero or more")
        loan += amount
    return round(((result.get("form_1040") or {}).get("line_10_adjustments") or 0) - loan, 2)


def _counted_once(shown: list[dict], section: str) -> tuple[list[dict], str]:
    """The rows that add up to the field, and why they cannot. A schedule that is copied whole has a credit twice: on its own line and in the sum."""
    seen: set[tuple] = set()
    for row in shown:
        name = _line_name(row)
        # Each spouse can pay the same into an IRA, and each educator can have the same expenses.
        whose = row.get("person") if section == "schedule_1_support" and _form_line(row) in ("11", "20") else None
        its = name, row["amount"], str(row.get("source_ref")), whose
        if row["amount"] and any(its[1:] == other[1:] and _one_line(name, other[0]) for other in seen):
            return [], (f"{section}.rows has line {row['line']} with {row['amount']:,.2f} twice from the same paper. Delete the copy. "
                        "If the paper shows two such amounts, write one row with their sum.")
        seen.add(its)
    for total_line, part in _SUM_LINES.items() if section == "schedule_3_support" else ():
        parts, sums = ([row for row in shown if _form_line(row) == line] for line in (part, total_line))
        if parts and sums:
            if abs(sum(row["amount"] for row in parts) - sum(row["amount"] for row in sums)) > 1:
                return [], (f"Schedule 3 line {total_line} adds up lines {part}a to {part}z, and {section}.rows has {sum(row['amount'] for row in sums):,.2f} for it "
                            f"and {sum(row['amount'] for row in parts):,.2f} for its parts. Correct the wrong row, or delete the row for line {total_line}.")
            shown = [row for row in shown if row not in sums]
    return shown, ""


def _rows_without_their_field(result: dict) -> list[str]:
    """A paper shows an amount, and the return lost it: a paid extension of 3,400 was in the rows, and line 10 was 0."""
    problems = []

    def amounts(section: str, lines: tuple[str, ...] | None) -> list[dict]:
        rows = (result.get(section) or {}).get("rows") or []
        return [row for row in rows if isinstance(row, dict) and type(row.get("amount")) in (int, float) and row["amount"] > 1
                and (lines is None or _form_line(row) in lines)]
    year = (result.get("meta") or {}).get("tax_year")
    for section in _LAST_LINE:
        problems += [f"{section}.rows has {row['amount']:,.2f} for line {row.get('line')}, which takes no amount on that schedule"
                     f"{f' for {year}' if year in _LINES_OF_THE_YEAR else ''}. Read the line on the form again, and write it with its letter, such as 13b."
                     for row in amounts(section, None) if _no_such_line(row, section, year)]
    engine = bool((result.get("schedule_se") or {}).get("computed_tax_year"))
    for field, (item, section, lines) in _TYPED_PARTS.items():
        claimed = _typed_adjustments(result) if item == ADJUSTMENTS_ITEM else result["form_1040"].get(field)
        shown = amounts(section, lines)
        if shown and not _positive(claimed) and engine and item == ADJUSTMENTS_ITEM and all(_form_line(row) in ("15", "16", "17") for row in shown):
            problems.append(f"{_FILING_INPUT_LABELS[item]}: {section}.rows has {shown[0]['amount']:,.2f} for line {shown[0]['line']}, and schedule_se works that line out "
                            "itself. Delete the row: the deduction is in line 10 already.")
        elif shown and not _positive(claimed):
            problems.append(f"{_FILING_INPUT_LABELS[item]}: {section}.rows has {shown[0]['amount']:,.2f} for line {shown[0]['line']}, and form_1040.{field} has nothing "
                            "for it. Add it there and to the total, or give the row the amount that the line can take.")
    return problems


def _student_loan_problem(rows: list[dict], result: dict, profile: dict, law: dict) -> str:
    """Schedule 1 line 21 above what the income allows. The 1098-E shows what was paid, and not what counts."""
    claimed = sum(row["amount"] for row in rows)
    from agents.lib.tax_computations import _normalize_filing_status
    from agents.lib.tax_law_fetcher import _get_path, _is_number

    status = _normalize_filing_status((result.get("meta") or {}).get("filing_status") or profile.get("filing_status"))
    if status == "MFS":
        return "Schedule 1 line 21 has student loan interest, and a married person who files a separate return cannot deduct it. Take it off lines 21 and 10."
    path = f"federal.student_loan_phaseout.{'mfj' if status == 'MFJ' else 'single'}"
    start, end = (_get_path(law, f"{path}.{edge}") for edge in ("start", "end"))
    agi = result["form_1040"].get("line_11_agi")
    if not (_is_number(start) and _is_number(end) and _is_number(agi) and start < end):
        return f"Schedule 1 line 21 has student loan interest, which shrinks above an income. Fetch {path} with /tax-setup and build the return first."
    income = agi + claimed  # the worksheet adds the deduction itself back, and foreign income only raises it
    share = min(1.0, max(0.0, (end - income) / (end - start)))
    paid = [float(row["paid"]) for row in rows if _is_number(row.get("paid")) and row["paid"] >= 0]
    if 0 < share < 1 and len(paid) < len(rows):
        return ("Schedule 1 line 21 has student loan interest at an income where only a part of it counts. Write the interest that was paid (Form 1098-E box 1) "
                "as `paid` in the row, beside the amount that the worksheet allows.")
    most = round(min(_STUDENT_LOAN_CAP, sum(paid) if len(paid) == len(rows) else _STUDENT_LOAN_CAP) * share, 2)
    if claimed - most <= 2:  # the worksheet rounds the share to three places
        return ""
    return (f"Schedule 1 line 21 has {claimed:,.2f} of student loan interest, and at an income of {income:,.2f} at most {most:,.2f} counts: it shrinks from "
            f"{start:,.0f} and ends at {end:,.0f}. Work the Student Loan Interest Deduction Worksheet, and correct the row and line 10.")


_EDUCATOR_WITHOUT_A_FIGURE = 300.0  # section 62(d)(3) indexes it, and no year from 2022 on has less. More needs the figure of the year


def _over_the_shares(rows: list[dict], most: dict[str, float], what: str) -> str:
    """Why the rows of a line cannot stand, when each person has an own limit. A row names its `person` where the limits do not say it."""
    named = {who: sum(row["amount"] for row in rows if row.get("person") == who) for who in most}
    unnamed = sum(row["amount"] for row in rows) - sum(named.values())
    limits = " and ".join(f"{amount:,.2f} for {who}" for who, amount in most.items())
    if any(named[who] > amount + 2 for who, amount in most.items()) or unnamed > sum(max(0, amount - named[who]) for who, amount in most.items()) + 2:
        return f"{what}, and at most {limits} counts. Correct the row and line 10."
    if len(most) > 1 and unnamed > max(most.values()) + 2 or unnamed > min(most.values()) + 2 and len(set(most.values())) > 1:
        return f"{what}, and the limit is {limits}. Write one row for each person, with `person` as primary or spouse."
    return ""


def _educator_problem(rows: list[dict], people: tuple[str, ...], law: dict) -> str:
    """Schedule 1 line 11 is what one educator paid, up to a limit, and not all of it: 3,000 of expenses lowered the income by 3,000."""
    from agents.lib.tax_law_fetcher import _get_path, _is_number

    cached = _get_path(law, "federal.educator_expenses.limit")
    limit = float(cached) if _is_number(cached) else _EDUCATOR_WITHOUT_A_FIGURE
    problem = _over_the_shares(rows, dict.fromkeys(people, limit), "Schedule 1 line 11 has educator expenses")
    return problem and problem + ("" if _is_number(cached) else " If the year has a larger limit, fetch federal.educator_expenses.limit with /tax-setup.")


def _compensation(result: dict) -> float:
    """The most that pay and business profit can be: an IRA deduction is never above it (section 219(b)(1)(B)), for a couple together."""
    form, sheet = result["form_1040"], result.get("schedule_se") or {}
    profit = ((result.get("schedule_1_other_income") or {}).get("schedule_1_line_3_business_income") or 0) - (sheet.get("schedule_1_line_15_deductible_se_tax") or 0) - (sheet.get("schedule_1_line_16_retirement") or 0)
    earned = (form.get("line_1z_total_wages") or 0) + max(0, profit)
    return max(earned, form.get("schedule_8812_line_18a_earned_income") or 0)


def _ira_deduction_problem(rows: list[dict], more: float, own_plans: list[dict], people: tuple[str, ...], status: str, result: dict, profile: dict, law: dict, ledger: list) -> str:
    """Schedule 1 line 20 above the limit of the year, or above what is left of it for a person with a plan at work. `more` is the student loan interest,
    which the worksheet adds back with the deduction itself. Other income that it adds back only shrinks the limit."""
    from agents.lib.capabilities import age_at_year_end
    from agents.lib.retirement_dashboard import RetirementError, _apply_irs_phaseout_rounding, compute_ira_traditional_deductible_fraction
    from agents.lib.tax_computations.federal.business_deductions import W2_DEFERRAL
    from agents.lib.tax_law_fetcher import _get_path, _is_number

    flags, year = profile.get("flags") or {}, (result.get("meta") or {}).get("tax_year") or profile.get("tax_year")
    limit, extra = (_get_path(law, f"federal.ira_limits.{name}") for name in ("contribution_limit", "catch_up_50_plus"))
    agi, claimed = result["form_1040"].get("line_11_agi"), sum(row["amount"] for row in rows)
    if not _is_number(limit) or not _is_number(agi):
        return "Schedule 1 line 20 has an IRA deduction, which has a limit. Fetch federal.ira_limits with /tax-setup and build the return first."
    limits: dict[str, float] = {}
    without_a_date = [who for who in people if not (profile.get(who) or {}).get("dob")]
    for who in people:
        age = age_at_year_end(profile, who, year) if type(year) is int else None
        older = age >= 50 if age is not None else flags.get(f"age_50_plus_{who}") is True
        if older and not _is_number(extra) and claimed > limit:
            return "Schedule 1 line 20 is over the limit of a person under 50. Fetch federal.ira_limits.catch_up_50_plus with /tax-setup."
        limits[who] = limit + (extra if older and _is_number(extra) else 0)
    # More than the limit is no deduction and no own money either: it stays in the IRA as a payment that was too large.
    if found := _over_the_shares(rows, limits, f"Schedule 1 line 20 has {claimed:,.2f} of IRA deduction"):
        dated = f" A person of 50 or more has a larger limit: record {' and '.join(f'{who}.dob' for who in without_a_date)}." if without_a_date else ""
        return f"{found}{dated} Money that was paid over the limit must come out by the due date of the return, or Form 5329 taxes it."
    pay = _compensation(result)
    if claimed > pay + 2:
        return (f"Schedule 1 line 20 has {claimed:,.2f} of IRA deduction, and the return has {pay:,.2f} of pay and business profit. Only that much counts. If there is other earned "
                "income, as from a partnership or nontaxable combat pay, record it all in `form_1040.schedule_8812_line_18a_earned_income`.")
    sheet = result.get("schedule_se") or {}
    if any(_form_line(row) == "16" and row["amount"] and row.get("person") not in people for row in own_plans) and len(people) > 1:
        return "Schedule 1 line 16 has a plan of a business, which lowers the IRA deduction of its owner. Write `person` in that row: primary or spouse."
    plan = {who: flags.get(f"has_employer_retirement_plan{'' if who == 'primary' else '_spouse'}") for who in ("primary", "spouse")}
    plan |= {(record.person if len(people) > 1 else "primary"): True for record in ledger
             if record.skipped is None and dict(record.key_boxes).get(W2_DEFERRAL, 0) > 0 and (len(people) > 1 or record.person != "spouse")}
    # The employer checks box 13 for a person who was active in a plan, also one without own payments into it. An answer in the profile does not undo it.
    boxed = {(record.person if len(people) > 1 else "primary") for record in ledger
             if record.skipped is None and (record.form_facts or {}).get("retirement_plan") is True and (len(people) > 1 or record.person != "spouse")}
    plan |= dict.fromkeys(boxed, True)
    # The plan of an own business is a plan at work too.
    if _positive(sheet.get("schedule_1_line_16_retirement")):
        plan |= {row["person"]: True for row in ((sheet.get("inputs") or {}).get("retirement") or {}).get("plans") or [] if row.get("person") in people}
    plan |= {row["person"] if len(people) > 1 else "primary": True for row in own_plans if row["amount"]}

    def problem(without_answer: bool) -> str:
        covered = {who: answer if isinstance(answer, bool) else without_answer for who, answer in plan.items()}
        most = {}
        for who, other in (("primary", "spouse"), ("spouse", "primary")):
            if who in people:
                share = compute_ira_traditional_deductible_fraction(
                    law, modified_agi=agi + claimed + more, filing_status=status, covered_by_employer_plan=covered[who], spouse_covered_by_employer_plan=covered[other],
                    lived_apart_from_spouse_all_year=flags.get("lived_apart_from_spouse_all_year") is True)
                most[who] = min(limits[who], _apply_irs_phaseout_rounding(limits[who] * share))
        return _over_the_shares(rows, most, f"Schedule 1 line 20 has {claimed:,.2f} of IRA deduction at an income of {agi + claimed + more:,.2f}")
    try:
        if found := problem(False):
            apart = (" If the spouses lived apart all year, answer `flags.lived_apart_from_spouse_all_year`." if status == "MFS" and flags.get("lived_apart_from_spouse_all_year") is None
                     else "")
            if boxed:
                return (f"{found} Form W-2 box 13 of {' and '.join(sorted(boxed))} is checked for a retirement plan, which ends the deduction above an income. Take off what is over it, and keep that "
                        "payment on Form 8606 as own money. If the box is wrong, only a corrected Form W-2 changes it.")
            return (f"{found} A plan at work ends the deduction above an income. It counts only for a year in which the person was active in it (Form W-2 box 13): correct "
                    f"`flags.has_employer_retirement_plan` if not.{apart} The rest of the payment is not lost: Form 8606 keeps it as own money.")
        if problem(True):
            return ("Schedule 1 line 20 has an IRA deduction that a retirement plan at work would lower at this income. Ask each person if they had one (Form W-2 box 13), and "
                    "answer `flags.has_employer_retirement_plan` and `flags.has_employer_retirement_plan_spouse`.")
    except RetirementError:
        return "Schedule 1 line 20 has an IRA deduction, which a plan at work lowers above an income. Fetch federal.ira_limits.traditional_deduction_phaseout with /tax-setup."
    return ""


def _hsa_problem(rows: list[dict], people: tuple[str, ...], result: dict, profile: dict, law: dict) -> str:
    """Schedule 1 line 13 above line 13 of Form 8889, or that line above the limit of the year less what the employer paid."""
    from agents.lib.capabilities import age_at_year_end
    from agents.lib.tax_law_fetcher import _get_path, _is_number

    form, year = result.get("form_8889_hsa") or {}, (result.get("meta") or {}).get("tax_year") or profile.get("tax_year")
    allowed, claimed = form.get("line_13_hsa_deduction") or 0, sum(row["amount"] for row in rows)
    if claimed > allowed + 2:
        return (f"Schedule 1 line 13 has {claimed:,.2f}, and form_8889_hsa.line_13_hsa_deduction has {allowed:,.2f}. Work out Form 8889 (compute_form_8889) and record it, for "
                "two spouses with an own HSA the sum of both forms. Money from the employer gives no deduction.")
    own, family, extra = (_get_path(law, f"federal.hsa_limits.{name}") for name in ("self_only", "family", "catch_up_55_plus"))
    if not (_is_number(own) and _is_number(family)):
        return "Schedule 1 line 13 has an HSA deduction, which has a limit. Fetch federal.hsa_limits with /tax-setup."
    most = max(own * len(people), 0 if form.get("line_1_coverage_type") == "self_only" else family)
    ages = {who: age_at_year_end(profile, who, year) if type(year) is int else None for who in people}
    most += sum(extra if _is_number(extra) else 0 for age in ages.values() if age is None or age >= 55)
    most = max(0, most - (form.get("line_9_employer_contributions") or 0))
    return "" if claimed <= most + 2 else (f"Schedule 1 line 13 has {claimed:,.2f}, and at most {most:,.2f} counts for this coverage after what the employer paid. Work out Form 8889 again.")


def _adjustment_problem(shown: list[dict], result: dict, profile: dict, law: dict, ledger: list) -> str:
    """Why an amount of Schedule 1 Part II is not allowed. A paper that shows what was paid does not show what counts."""
    from agents.lib.capabilities import CapabilityError
    from agents.lib.tax_computations import _normalize_filing_status

    of_line = {line: [row for row in shown if _form_line(row) == line and row["amount"]] for line in ("11", "13", "16", "20", "21")}
    if not any(rows for line, rows in of_line.items() if line != "16"):  # line 16 is read only for the IRA deduction
        return ""
    status = _normalize_filing_status((result.get("meta") or {}).get("filing_status") or profile.get("filing_status"))
    people = ("primary", "spouse") if status == "MFJ" else ("primary",)
    if of_line["21"] and (problem := _student_loan_problem(of_line["21"], result, profile, law)):
        return problem
    if of_line["11"] and (problem := _educator_problem(of_line["11"], people, law)):
        return problem
    try:
        if of_line["13"] and (problem := _hsa_problem(of_line["13"], people, result, profile, law)):
            return problem
        return _ira_deduction_problem(of_line["20"], sum(row["amount"] for row in of_line["21"]), of_line["16"], people, status, result, profile, law, ledger) if of_line["20"] else ""
    except CapabilityError as error:
        return redact(error)


def _typed_part_problem(item_id: str, result: dict, sources, profile: dict | None = None, law: dict | None = None, ledger: list | None = None) -> str:
    """Why a typed part of Schedule 1 or 3 has no support. A review that names a paper does not say which amount stands on it: a worksheet of zeros
    supported 3,400."""
    if item_id == RETIREMENT_ITEM and (loose := [row for row in result["retirement_support"]["rows"] if row.get("source_ref") not in sources]):
        return f"The row of retirement_support.rows for {redact(str(loose[0].get('doc_id')))} has no source_ref that this review names. Give that paper as an --input of this item."
    for field, (item, section, lines) in _TYPED_PARTS.items():
        claimed = _typed_adjustments(result) if item == ADJUSTMENTS_ITEM else result["form_1040"].get(field)
        if item != item_id or not _positive(claimed):
            continue
        shown = _rows_of(result, section, lines)
        if any(not (type(row.get("amount")) in (int, float) and row["amount"] >= 0) for row in shown):
            return f"Each row of {section}.rows for form_1040.{field} needs an amount of zero or more. Correct a wrong amount in its own row."
        if item == ADJUSTMENTS_ITEM and (result.get("schedule_se") or {}).get("computed_tax_year") and any(_form_line(row) == "15" and row["amount"] for row in shown):
            return ("schedule_1_support.rows has line 15, and schedule_se deducts half of the self-employment tax itself. Record all self-employment earnings of each "
                    "spouse in schedule_se.inputs.by_owner, and delete the row. If remaining_adjustments holds that half too, take it out there, then build again.")
        counted, problem = _counted_once(shown, section)
        if problem:
            return problem
        total = sum(row["amount"] for row in counted)
        if abs(total - claimed) > 1:  # whole dollars beside cents
            typed = f"The typed part of form_1040.{field}" if item == ADJUSTMENTS_ITEM else f"form_1040.{field}"
            return (f"{typed} is {claimed:,.2f}, and {section}.rows has {total:,.2f} for it. Write a row with "
                    "line, amount and source_ref for each amount that a paper shows, or correct the field.")
        if loose := [row for row in shown if row.get("source_ref") not in sources]:
            return f"The row of {section}.rows for line {loose[0]['line']} has no source_ref that this review names. Give that paper as an --input of this item."
        if item == ADJUSTMENTS_ITEM and (problem := _adjustment_problem(shown, result, profile or {}, law or {}, ledger or [])):
            return problem
    return ""


def _law_name(result, profile) -> str:
    year = (result.get("meta") or {}).get("tax_year") or profile.get("tax_year")
    return f"tax_law_{year}.json" if type(year) is int and 2000 <= year <= 2099 else ""


def _worksheet_attached(item_id, method, inputs, mandatory, outcome=None) -> bool:
    # The engine's own Schedule D Tax Worksheet is in the bound result.
    return bool(item_id == DEDUCTION_ITEM and method == "standard"
                or item_id == SCHEDULE_D_WORKSHEET_ITEM and outcome == "computed"
                or any(not _RETURN_INPUT.fullmatch(name) for name in inputs.keys() - mandatory))


def _special_rates_apply(result: dict, profile: dict, ledger) -> bool:
    """Whether line 16 took the 25% or 28% rate, or moved gain to ordinary
    rates: `compute_form_6251` prices all of it at 15% or 20%.

    Blank Schedule D lines 18 and 19 are an answer where the engine works them,
    and where line 15 or 16 is no gain. On the reviewed path they may only be
    missing, so a source that may carry such a gain counts until both are
    recorded."""
    from agents.lib.return_builder import special_rate_review
    from agents.lib.tax_law_fetcher import _get_path, _is_number
    from agents.lib.tie_out import has_special_rate_gains

    gains, election = result.get("schedule_d") or {}, result.get("schedule_a") or {}
    lines = gains.get("line_18_28_rate_gain"), gains.get("line_19_unrecaptured_1250_gain")
    if any(_positive(amount) for amount in (*lines, election.get("form_4952_line_4g"))):
        return True
    nets = _get_path(gains, "part_ii_long_term.line_15_net_long_term"), gains.get("line_16_combined")
    no_gain = any(_is_number(net) and not _positive(net) for net in nets)
    if no_gain or special_rate_review(result, profile) is None:
        return False
    return has_special_rate_gains(ledger or [], profile) and not all(_is_number(line) for line in lines)


def _schedule_d_worksheet_problem(result: dict, profile: dict, outcome: str) -> str:
    """`computed` only where `return_builder` prices the worksheet itself, whose
    gate then holds line 16 to it; `reviewed` anywhere, with the reviewed tax
    on line 16 where the engine does not compute it."""
    from agents.lib.return_builder import special_rate_review
    from agents.lib.tax_law_fetcher import _get_path, _is_number

    engine_prices = special_rate_review(result, profile) is None
    if outcome == "computed" and engine_prices:
        return ""
    if outcome != "reviewed":
        return "Record the worksheet outcome as reviewed."
    tax = _get_path(result, "schedule_d.tax_worksheet_tax")
    if not engine_prices and (not _is_number(tax) or tax < 0 or tax != result["form_1040"].get("line_16_tax")):
        return "Record the reviewed tax and apply it to Form 1040 line 16."
    return ""


def reviewed_ledger_sources(item: dict, ledger_sha256: str | None) -> dict[str, str]:
    """Return the sources of a reviewed item tied to the current ledger."""
    sources = item.get("inputs") or {}
    if (item.get("outcome") != "reviewed" or ledger_sha256 is None
            or sources.get("parse_ledger.json") != ledger_sha256):
        return {}
    return sources


def record(workspace: Path, item_id: str, label: str, outcome: str,
           inputs: list[str], *, deduction_method: str | None = None) -> None:
    """Record an outcome after working its evidence. The caller holds the workspace lock."""
    if not _ID.fullmatch(item_id) or redact(item_id) != item_id or not _label(label):
        raise MaterialEvidenceError("use a stable item id and a short label without taxpayer details")
    if item_id.startswith(_FORM_PREFIX):
        raise MaterialEvidenceError("required forms must be completed through their filing workflow")
    if item_id.startswith(W2_PREFIX):
        raise MaterialEvidenceError("W-2 box outcomes come from the parse ledger")
    if item_id.startswith(SOURCE_PREFIX):
        raise MaterialEvidenceError("source-document outcomes come from the parse ledger")
    if outcome not in OUTCOMES or (outcome == "open") != (not inputs):
        raise MaterialEvidenceError("record a closed outcome with its source files, or mark it open")
    if item_id.startswith(_INPUT_PREFIX):
        if item_id not in _FILING_INPUT_LABELS:
            raise MaterialEvidenceError("unknown material filing input")
        label = _FILING_INPUT_LABELS[item_id]
        if item_id == CA_FAMILY_CREDITS_ITEM and outcome == "computed":
            raise MaterialEvidenceError("record the FTB 3514 outcome as reviewed")
        if item_id == DEDUCTION_ITEM and outcome != "open" and deduction_method not in DEDUCTION_METHODS:
            raise MaterialEvidenceError("record the reviewed deduction method")
    if deduction_method is not None and (item_id != DEDUCTION_ITEM or outcome == "open"):
        raise MaterialEvidenceError("a deduction method belongs on a completed deduction election")
    _, items = read(workspace)
    digests = {}
    for name in inputs:
        path = _dependency(workspace, name)
        if not path.is_file():
            raise MaterialEvidenceError("each evidence reference must name an existing regular file")
        try:
            digests[name] = receipt._file_digest(path)
        except receipt.ReceiptError as exc:
            raise MaterialEvidenceError("an evidence source could not be read") from exc
    item = {"label": label, "outcome": outcome, "inputs": digests}
    if deduction_method is not None:
        item["deduction_method"] = deduction_method
    if items.get(item_id) != item:
        items[item_id] = item
        _write(workspace, items)


def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="agents.lib.material_evidence")
    add_workspace_argument(parser)
    parser.add_argument("--id", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--outcome", choices=OUTCOMES, required=True)
    parser.add_argument("--deduction-method", choices=DEDUCTION_METHODS)
    parser.add_argument("--input", action="append", default=[],
                        help="workspace-relative evidence or input file (repeatable)")
    args = parser.parse_args(argv)
    try:
        workspace = resolve_workspace(args.workspace).resolve()
        hold_workspace(workspace, "material_evidence")
        record(workspace, args.id, args.label, args.outcome, args.input,
               deduction_method=args.deduction_method)
        if args.outcome != "open" and args.id.startswith(_INPUT_PREFIX) and not _worksheet_attached(
                args.id, args.deduction_method, dict.fromkeys(args.input),
                {name for name in args.input if _RETURN_INPUT.fullmatch(name)}, args.outcome):
            print("WARNING: recorded without a worksheet. When this return needs this item, the final check asks for the "
                  "reviewed worksheet: record it again with one more --input that names it.", file=sys.stderr)
    except (MaterialEvidenceError, WorkspaceError, RolloverError, receipt.ReceiptError, OSError) as exc:
        print(f"ERROR: {redact(exc)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
