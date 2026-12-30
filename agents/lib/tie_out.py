#!/usr/bin/env python3
"""Parse-to-return tie-out for /tax-compute (Epic A2) over the /tax-parse
ledger (A1).

THE problem this solves (the IRS reviewer's central P1): numbers flow
document → prose summaries → hand-aggregated result.json, and nothing ever
proves a parsed 1099 actually landed on a return line. A silently dropped
document is the textbook CP2000/AUR under-report. /tax-review cannot catch it
because it audits the already-aggregated result — this module audits the
intake-to-output MAPPING instead:

  Check A (coverage): every source file under documents/ has exactly one
    ledger record — parsed with key boxes, or skipped with a reason. A file
    with no record, or a record pointing at a missing file, FAILS. A skip
    whose reason starts with "pending" (another skill still owes the parse,
    e.g. "pending /tax-parse-crypto") also FAILS — it is a to-do, not a
    resolution, and coverage credit for it would let the return complete
    with that document's amounts never entering any sum.
  Check B (category validity): every key_boxes key is a known category from
    the canonical registry (a typo would silently drop a sum — hard error).
  Check C (sums): per-category ledger totals match the mapped result.json
    lines within tolerance ($1 default). A mismatch FAILS with both figures.
    Fixed-template fields absent from a PRESENT section read as $0 (the
    return reports nothing there), so a dropped 1099 still mismatches.
    Payer-reported figures the return legitimately recomputes (1099-R box
    2a vs line 4b/5b) WARN on mismatch instead of failing; potentially
    taxable informational categories (state refund, personal 1099-K) emit
    loud advisories rather than being silently skipped.
    Government-benefit gross categories also require their recomputed taxable
    workpaper and actual Form 1040 line 8 settlement, so merely populating
    gross target fields cannot hide a dropped benefit.
  Check D (verifiability): ledger income whose result SECTION is absent
    FAILS (the form was never computed); a present section whose comparable
    figures are genuinely unavailable (zero-scaffold Schedule D proceeds
    detail) is WARNED loudly, never silently passed. A ledger amount in a
    blocking category (_BLOCKING_CATEGORIES: a payment or proceeds no result
    line can hold) FAILS the same way, and is never tied.

Pure compute + markdown renderer + CLI, following projection/capabilities.py.
Read-only: writes only summaries/_tie_out.md (workspace-bounded), never touches
result.json. CLI exit codes mirror the capability gate: 0 = tied out
(warnings allowed, printed), 2 = FAILED (compute must not be marked complete),
1 = error.

Ledger contract (parse_ledger.json, written by /tax-parse step 6):
  {"records": [
      {"doc_id": "w2-acme-primary",
       "file": "documents/W2_Acme.pdf",
       "form_type": "W-2",
       "payer": "Acme Corp",
       "person": "primary",              # primary | spouse | joint
       "key_boxes": {"wages": 100000.0, "federal_withholding_w2": 12000.0},
       "skipped": null,                  # or a non-empty reason string
       "foreign": false,                 # optional; true = foreign institution
       "source_sha256": "<digest>",
       "second_read": {"source_sha256": "<the same digest>", "amounts": {"wages": 100000.0, "federal_withholding_w2": 12000.0}}},
      ...]}
foreign feeds /tax-fbar's set-difference. Bool or absent ONLY — null is a
hard error; when domicile is unknown, OMIT the field and flag the doc for
follow-up instead. second_read holds what a second, independent reader
took from the same file, for records with any key box ≥ $10K (/tax-parse step
6.7). Two different amounts fail the tie-out. A record without a second read
draws an advisory here and stops the final package.
key_boxes are keyed by CANONICAL CATEGORY (registry below), mapped from the
raw form boxes at parse time — the skill documents the box→category table.
"""

import json
import math
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from itertools import combinations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from agents.lib import material_evidence, parse_utils, receipt  # noqa: E402
from agents.lib.parse_utils import printed_cents  # noqa: E402
from agents.lib.tax_computations.federal import payments as federal_payments  # noqa: E402
from agents.lib.tax_computations.federal import schedule_c  # noqa: E402
from agents.lib.tax_computations.federal.ira_basis import PART_TO_CHARITY, retirement_notes, taxable_by_document  # noqa: E402
from agents.lib.tax_computations.federal import source_reconciliation  # noqa: E402
from agents.lib.tax_computations.federal.source_reconciliation import (  # noqa: E402
    _form_words, _marketplace_form, _marketplace_title, _sums_of, totals_of,
)
from agents.lib.rollover import (  # noqa: E402
    RolloverError,
    _validate_subpath,
    projection_refusal,
)
from agents.lib.secure_fs import (  # noqa: E402
    atomic_write,
    is_reparse_point,
    redact,
    secure_path,
)
from agents.lib.capabilities import _NY_HOUSEHOLD_RULE_ID  # noqa: E402
from agents.lib.tax_computations import (  # noqa: E402
    NY_HOUSEHOLD_LINES,
    NY_HOUSEHOLD_METHODS,
    ny_household_refusals,
    compute_pfic_1291,
    compute_pfic_excess_distribution,
    compute_ca_schedule_ca,
    compute_education_credits,
    compute_qtp_coordination,
    qtp_student_rows,
    rerun_schedule_a,
    _LLC_EXPENSE_CAP,
)
from agents.lib.tax_computations.state.ca import CA_INVESTMENT_COMPONENTS, _ca_input, rerun_ca_itemized  # noqa: E402
from agents.lib.tax_computations.federal.business_deductions import HEALTH_BOXES, PLAN_BOXES, W2_DEFERRAL  # noqa: E402
from agents.lib.tax_computations.federal.government_benefits import (  # noqa: E402
    BENEFIT_CATEGORIES, compute_government_benefits, validate_government_benefits,
)
from agents.lib.tax_computations.federal.misc_income import (  # noqa: E402
    MISC_OTHER, compute_schedule1_other, validate_misc_income,
)
from agents.lib.tax_computations.federal.gambling_income import (  # noqa: E402
    GAMBLING_REPORTED, GAMBLING_WITHHOLDING, is_w2g_form, validate_w2g_income,
    compute_other_forms_withholding, compute_w2g_totals,
)
from agents.lib.tax_computations.federal.international import (  # noqa: E402
    check_foreign_tax_credit, FTC_STATEMENT_TAX, QUALIFIED_PAYEE_STATEMENTS,
)
from agents.lib.workspace import (  # noqa: E402
    SOURCE_DOCUMENT_EXTENSIONS,
    SourceInventory,
    WorkspaceError,
    add_workspace_argument,
    canonical_source_path,
    hold_workspace,
    resolve_workspace,
    source_display_name,
    source_inventory,
)


class TieOutError(Exception):
    """Raised when the tie-out cannot safely evaluate its inputs."""


DEFAULT_TOLERANCE = 1.0  # dollars; whole-dollar rounding across many docs

# Source-document extensions that MUST have a ledger record.
_DOCUMENT_EXTENSIONS = SOURCE_DOCUMENT_EXTENSIONS

# Categories that may legitimately be negative: SSA-1099 box 5 goes negative
# when repayments exceed gross benefits (Pub 915) — taxable SS is then $0 and
# the repayment may be deductible, so a negative total becomes an advisory
# instead of a sum tie (line 6a conventions vary for the repayment case).
# The long-term gain on 1099-B sales marked collectibles is a gain OR a loss:
# the 28% Rate Gain Worksheet's line 1 nets the two.
COLLECTIBLES_GAIN = "collectibles_long_term_gain"
QTP_GROSS = "qtp_gross_distribution"
QTP_EARNINGS = "qtp_earnings"
# Form 1099-QA reports ABLE accounts, a different program.
_QTP_FORM = re.compile(r"1099Q(?!A)")
_SIGNED_CATEGORIES = {"ss_benefits", COLLECTIBLES_GAIN, QTP_EARNINGS}
ADVANCE_PTC = "advance_premium_tax_credit"

# Categories captured for cross-checks but not sum-tied to a single line
# (Box 3/5 wages never land on the return; SDI feeds the CA credit inputs;
# a 1099-G refund is taxable only if the prior year itemized and would
# false-mismatch against the aggregate Schedule 1 line 8; a personal-item
# 1099-K belongs on Form 8949, not Schedule C).
# qualified_tips / qualified_overtime_premium feed the OBBBA Schedule 1-A
# BELOW-AGI deduction (line 13b), not a 1040 income line — informational like
# ss_tips. The deduction is capped and MAGI-phased, so the ledger figure won't
# equal any result line; the record just makes the raw amount traceable.
_INFORMATIONAL = {"ss_wages", "ss_tips", "medicare_wages", "sdi_withheld",
                  "ss_tax_withheld", "medicare_tax_withheld",
                  # Components already included in the federal aggregates.
                  # The reviewed CA derivation below checks their use.
                  "state_refund_1099g", "personal_1099k", source_reconciliation.K_REPORTED_GROSS,
                  "qualified_tips", "qualified_overtime_premium",
                  QTP_GROSS, QTP_EARNINGS,
                  # Form 3922 ESPP boxes — feed the §423 disposition split and
                  # FUTURE-year basis; no single result line to tie to.
                  "espp_purchase_info",
                  # AA59: withholding for a state whose return this run does
                  # not compute; it is claimed on that state's own return.
                  "other_state_withholding",
                  # AA63: the same for a locality. An advisory rather than a
                  # capability block: some states settle local tax on the
                  # state return, and an occupational tax on wages may have
                  # no return at all.
                  "other_local_withholding"}
_SPECIAL_RATE_GAIN_CATEGORIES = {
    "unrecaptured_section_1250_gain", "collectibles_gain_distributions", "collectibles_transactions",
    COLLECTIBLES_GAIN,
}
_INFORMATIONAL.update(CA_INVESTMENT_COMPONENTS, _SPECIAL_RATE_GAIN_CATEGORIES)
_INFORMATIONAL.add(source_reconciliation.BOOK_GROSS)
_INFORMATIONAL.update(HEALTH_BOXES, PLAN_BOXES, {W2_DEFERRAL, source_reconciliation.W2_ROTH_DEFERRAL, source_reconciliation.W2_403B_DEFERRAL,
                                                 source_reconciliation.CARE_MONEY, "qbi_dividends"})
_INFORMATIONAL.update({"rrta_compensation", "rrta_tier1_tax_withheld"})
# Each Schedule A paper category and the `compute_schedule_a` inputs it supports.
_DEDUCTION_PAPERS = {
    "mortgage_interest": ("mortgage_interest",),
    "mortgage_points": ("mortgage_points",),
    "real_estate_taxes": ("real_estate_taxes",),
    "charitable_gifts": ("charitable_cash", "charitable_noncash"),
}
_INFORMATIONAL.update(_DEDUCTION_PAPERS)
# The Schedule A lines behind the total, in the order of the form.
_SCHEDULE_A_LINES = ("medical_deductible", "salt_deductible", "mortgage_deductible", "investment_interest", "charitable_deductible")

# Informational categories that are POTENTIALLY taxable — never silently
# skipped: their presence in the ledger emits a loud advisory (not a
# failure), so a taxable state refund or misclassified 1099-K can't vanish
# without the reviewer seeing a to-verify line.
_INFORMATIONAL_ADVISORIES = {
    "other_state_withholding": (
        "state income tax withheld for a state whose return this run does not "
        "compute — claim it on that state's return, filed separately, or the "
        "payment is never refunded or credited. An amount for a state with its own "
        "withholding category whose return this run computes never belongs here. "
        "Schedule A line 5a counts it once, from its own form, where an itemizer "
        "deducts it"),
    "other_local_withholding": (
        "local income tax withheld for a locality whose return this run does not "
        "compute — that locality may require its own return to credit or refund it "
        "(many Ohio and Pennsylvania municipalities do), its state may settle it on "
        "the state return, or an occupational tax on wages may have no return at "
        "all; confirm the locality's filing rules, or the payment may never be "
        "credited or refunded. NYC and Yonkers tax under a computed New York return "
        "never belongs here, and neither does a flat head tax, which is not an "
        "income tax. Schedule A line 5a counts it once, from its own form, where an "
        "itemizer deducts it"),
    "state_refund_1099g": (
        "taxable on Schedule 1 line 1 if the prior year itemized and got a "
        "tax benefit from the deduction — verify against the prior-year "
        "return / answers.md"),
    "personal_1099k": (
        "personal-item sales are not Schedule C income: gains belong on "
        "Form 8949, losses are non-deductible — verify the classification "
        "recorded in answers.md"),
    "qualified_tips": (
        "feeds the OBBBA Schedule 1-A tip deduction (line 13b) — verify the "
        "computed schedule_1a.tips.allowed / line_13b is nonzero, OR that the "
        "occupation/SSN/MFS rules disqualify it (a parsed tip figure with "
        "line 13b at $0 is a dropped deduction)"),
    "qualified_overtime_premium": (
        "feeds the OBBBA Schedule 1-A overtime deduction (line 13b) — verify "
        "the computed schedule_1a.overtime.allowed / line_13b is nonzero, OR "
        "that eligibility disqualifies it (a parsed premium with line 13b at "
        "$0 is a dropped deduction)"),
}

# Form 1099-R box 2a against lines 4b and 5b: a payer's figure that the return can correct, with a reason for each document
# (`ira_basis.taxable_by_document`). As a mere advisory, 32,000 of a rollover to a Roth IRA was filed as 0 under a valid receipt.
_RETIREMENT_TAXABLE = "retirement_taxable"

# category → (result section, [field names summed on the result side]).
# The comparison is sum(ledger category) == sum(present mapped fields).
CATEGORY_TARGETS = {
    GAMBLING_REPORTED: ("schedule_1_other_income", [GAMBLING_REPORTED]),
    GAMBLING_WITHHOLDING: ("other_forms_withholding", ["w2g_withholding"]),
    MISC_OTHER: ("schedule_1_other_income", [MISC_OTHER]),
    "unemployment_compensation": ("schedule_1_government_benefits", ["unemployment_gross"]),
    "government_family_leave": ("schedule_1_government_benefits", ["family_leave_gross"]),
    # W-2 box 1 ties to line 1a (the pure "total from Forms W-2, box 1"), NOT
    # line 1z. Line 1z = the sum of lines 1a–1h, which can legitimately EXCEED
    # the W-2 total (line 1h carries non-W-2 earned income — e.g. a J2 ESPP
    # disqualifying-disposition ordinary component the former employer omitted).
    # Tying to line 1z would false-fail a correct return with any 1b–1h income.
    "wages": ("form_1040", ["line_1a_wages"]),
    "federal_withholding_w2": ("form_1040", ["line_25a_w2_withholding"]),
    "federal_withholding_1099": ("form_1040", ["line_25b_1099_withholding"]),
    "taxable_interest": ("form_1040", ["line_2b_taxable_interest"]),
    "tax_exempt_interest": ("form_1040", ["line_2a_tax_exempt_interest"]),
    "ordinary_dividends": ("form_1040", ["line_3b_ordinary_dividends"]),
    "qualified_dividends": ("form_1040", ["line_3a_qualified_dividends"]),
    "retirement_gross": ("form_1040", ["line_4a_ira_distributions", "line_5a_pensions"]),
    "retirement_taxable": ("form_1040", ["line_4b_taxable_ira", "line_5b_taxable_pensions"]),
    # Field name matches result_template.json exactly (line_6a_social_security,
    # NOT line_6a_ss_benefits) — a mismatch here demotes a dropped SSA-1099
    # from hard failure to a mere unverifiable warning.
    "ss_benefits": ("form_1040", ["line_6a_social_security"]),
    "state_withholding_ca": ("california_540", ["ca_withholding_box17"]),
    "ca_1099_withholding": ("california_540", ["ca_withholding_1099"]),
    "ca_592b_593_withholding": ("california_540", ["ca_withholding_592b_593"]),
    "ca_ptet_credit": ("california_540", ["ftb_3804_cr.reported_credit_total"]),
    "rental_gross_rents": ("schedule_e_rentals", ["gross_rents"]),
    "rental_reported_rents": ("schedule_e_rentals", ["reported_rents"]),
    "rental_operating_expenses": ("schedule_e_rentals", ["operating_expenses"]),
    # Form 3921 (box 4 FMV - box 3 strike) x box 5 shares, HELD-through-
    # year-end exercises only (same-year disqualifying dispositions are W-2
    # ordinary income and are recorded as skips). Ties to the input echo
    # /tax-compute step 6.5 writes — a dropped 3921 otherwise leaves the
    # AMT bargain element user-asserted and invisible (D9 review).
    "iso_bargain": ("form_6251", ["iso_bargain_element"]),
    # Broker totals: only verifiable when /tax-compute filled proceeds detail
    # somewhere in schedule_d (either part — a long-term-only return must not
    # be compared against Part I's zero template rows); otherwise Check D
    # warns loudly (never a silent pass).
    "capital_proceeds": ("schedule_d", ["_proceeds_total"]),
    # 1099-DIV box 2a → Schedule D line 13. The template ships the line as 0,
    # which counts as present — a dropped mutual-fund distribution therefore
    # FAILS the sum check rather than hiding as unverifiable.
    "capital_gain_distributions": ("schedule_d", ["part_ii_long_term.line_13_cap_gain_dist"]),
    "foreign_tax_paid": ("form_1116_ftc", [FTC_STATEMENT_TAX]),
    # J1: employer-stock (RSU/ESPP/NQSO) Form 8949 code-B basis corrections.
    # The ledger records the POSITIVE sum of (adjusted basis − 1099-B basis) for
    # lots sold this year; the result side is the NEGATED sum of the signed
    # schedule_d `adjustment` fields (negative = reduces gain), so the two tie
    # (see _adjustments_total via the special branch in _result_total). A
    # supplemental statement that parsed into the ledger but whose adjustment
    # never landed in result.json therefore FAILS the hard gate — the
    # double-taxation scenario this category exists to kill.
    "employer_stock_basis_adjustment": ("schedule_d", ["_adjustments_total"]),
    # 1099-NEC compensation / reviewed MISC business box3,5,6 / business-K → C gross
    # receipts. AT-LEAST check (not equality): gross receipts may legitimately
    # EXCEED the 1099 totals (cash income without an information return), but
    # ledger > result is the under-report direction and fails. Section absent
    # (no schedule_c on the return despite 1099-NEC docs) → Check D warns.
    "self_employment_gross": ("schedule_c", ["line_1_gross_receipts"]),
    # 1099-SA box 1 / (5498-SA + W-2 box 12-W) → Form 8889.
    "hsa_distributions": ("form_8889_hsa", ["line_14a_distributions"]),
    "hsa_contributions": ("form_8889_hsa", ["line_2_contributions", "line_9_employer_contributions"]),
    # NY state withholding from W-2/1099/W-2G → IT-201 line 72; NYC/Yonkers
    # local withholding → lines 73/74. Separate categories, because they
    # are two lines on the form and two separate refunds: a city amount
    # dropped into the state line still ties, and still leaves the city
    # withholding unclaimed on a return that owes city tax.
    #
    # `state_withholding_ca` is the precedent and the shape is deliberately
    # the same — per STATE, never a generic `state_withholding`. A category
    # that spans states cannot fail when one state's amount lands in another's
    # section, which is the whole failure this is watching for.
    "state_withholding_ny": ("new_york_it201",
                             ["refundable_credits_and_payments."
                              "line_72_state_withholding"]),
    "city_withholding_nyc": ("new_york_it201",
                             ["refundable_credits_and_payments."
                              "line_73_city_withholding"]),
    "city_withholding_yonkers": ("new_york_it201", ["refundable_credits_and_payments.line_74_yonkers_withholding"]),
    "state_withholding_nc": ("north_carolina_d400",
                             ["line_20a_withholding", "line_20b_spouse_withholding"]),
    # AA120: each Form 1095-A's column C annual total (line 33C) → the reviewed
    # Form 8962 line 25. AT-LEAST: an advance payment left off line 25 is a
    # repayment left off Schedule 2, the refund-raising direction.
    ADVANCE_PTC: ("form_8962", ["line_25_advance_ptc"]),
}

# Categories where the return may legitimately report MORE than the ledger
# (receipts a business book holds beyond the forms); only ledger > result fails
# (under-report). Schedule C line 1 itself comes from the ledger alone.
_AT_LEAST_CATEGORIES = {"self_employment_gross", ADVANCE_PTC}

# AA59: categories the ledger records only so the gate can refuse them, each an
# amount a return this toolkit computes owes but has no line for. Dropped, a
# withheld payment over-states the balance due and first-sale NFT proceeds
# under-state income; neither is sum-tied, since there is nothing to tie it to.
# Which states route their 1099 withholding is /tax-parse's table, not this.
# Named apart from the per-state `state_withholding_*` categories above.
_BLOCKING_CATEGORIES = {
    "unrouted_state_withholding": (
        "legacy or unresolved state income tax withheld on a 1099 or W-2G, or New York City or Yonkers "
        "tax withheld on one. Nothing waives this: re-read the source and use the supported "
        "CA/NY/NC or locality category, then include the payment on its return. Do not delete "
        "the record or hide it in other_state_withholding; an unsupported or unresolved source "
        "still prevents completion, federal included"),
    "nft_first_sale_proceeds": (
        "Form 1099-DA box 11c proceeds from first sales of specified NFTs by their "
        "creator or minter, which box 1f leaves out and this toolkit does not "
        "model. Nothing waives this: keep the record, and report those sales "
        "outside this toolkit"),
}

# A3: records with any key box at or above this get a second independent
# extraction (/tax-parse step 6.7). Absence is an ADVISORY here, so a draft can go
# on, and `material_evidence.filing_input_issues` stops the final package for it.
# Two readings that differ are a failure.
_SECOND_READ_THRESHOLD = 10000.0

# Records from before the amounts were kept. The word alone proves nothing, so it still loads and counts as no second read.
_OLD_SECOND_READ = {"match", "mismatch_resolved"}

# The Earned Income Credit lines, and the ONE thing every other dropped figure
# on this return has that they do not: a source document. Checks A-D all work
# by comparing the ledger to the result, so a credit — which no payer issues a
# form for — is invisible to every one of them. These lines are inputs that
# default to 0 and flow into the payments totals (`_LINE_33_TERMS` federally,
# `_NY_REFUNDABLE_CREDIT_LINES` for New York), so an eligible filer's refund is
# short by the whole credit with this gate green and the tie-out satisfied.
#
# FOUR federal/New York EIC lines. An earlier draft carried lines 65 and 70 and called
# the set complete; `tax_computations/state/ny.py` names the pair that gets
# missed in its own comment — "the noncustodial parent EIC and the New York
# City EIC" — and this had picked up one of the two. Line 66 is an uncomputed
# input on identical terms.
# California's three family-credit lines are separate inputs and use FTB 3514.
#
# THE THIRD ELEMENT IS A GATE SECTION, and line 70 needs one. The NYC EIC sits
# in `refundable_credits_and_payments`, which carries no `_include_if`; only
# the sibling `nyc` block is gated on `flags.nyc_resident`. Without this, every
# New York filer — City resident or not — was told to work a New York City
# credit, which is the cry-wolf shape this repository has a recorded lesson
# about. The gate reads the result rather than the profile because /tax-setup
# removes inapplicable sections (AGENTS.md §8), so the block's PRESENCE is the
# return's own statement that it is a City return. A setup that did not prune
# over-reports, which is the loud direction.
_EIC_LINES = (
    ("Form 1040 line 27", ("form_1040", "line_27_eic"), None),
    ("CA Form 540 line 75 (CalEITC)", ("california_540", "line_75"), None),
    ("CA Form 540 line 76 (Young Child Tax Credit)", ("california_540", "line_76"), None),
    ("CA Form 540 line 77 (Foster Youth Tax Credit)", ("california_540", "line_77"), None),
    ("NY IT-201 line 65 (Form IT-215)",
     ("new_york_it201", "refundable_credits_and_payments",
      "line_65_earned_income"), None),
    ("NY IT-201 line 66 (Form IT-209, noncustodial parent)",
     ("new_york_it201", "refundable_credits_and_payments",
      "line_66_noncustodial_parent_eic"), None),
    ("NY IT-201 line 70 (NYC EIC)",
     ("new_york_it201", "refundable_credits_and_payments",
      "line_70_nyc_earned_income"), ("new_york_it201", "nyc")),
)


def _section(result: dict, path) -> "dict | None":
    """Walk `path` and return the dict it names, or None if any step is not one."""
    node = result
    for key in path:
        node = node.get(key) if isinstance(node, dict) else None
    return node if isinstance(node, dict) else None


def _eic_lines_still_zero(result: dict) -> "tuple[str, ...]":
    """Which EIC lines this return records as zero or worse, in form order.

    A line whose SECTION is absent is not reported: a return with no
    `new_york_it201` block is not a New York return, and naming its lines would
    send the reader to look for a form they do not file.

    Everything INSIDE a present section is reported, and that is the opposite
    of what an earlier draft did. `_result_total` one screen up settles the same
    question: "a present section always yields a number: absent/non-numeric
    mapped fields count as 0". An absent `line_27_eic` key is not a line that
    does not exist — Form 1040 always has one — and `return_builder.build`
    reads it as `working.get(field, 0)`, so it contributes a real $0 to line 33
    either way. Skipping it here would make the one check that can say so
    silent about the case where the key was dropped.

    ZERO OR NEGATIVE. An EIC is a credit and is never negative, so a minus sign
    on one of these lines is a sign error or a hand-edit, not a figure — and
    `value == 0` let it silence the advisory, which is the direction that loses
    the credit. The federal line is already refused upstream by
    `return_builder._check_components` (it is a COMPONENT_FIELD and not in
    MAY_BE_NEGATIVE); the three New York lines are not, and this gate also runs
    standalone.
    """
    out = []
    for label, path, gate in _EIC_LINES:
        if gate is not None and _section(result, gate) is None:
            continue
        # Scoped by the TOP-LEVEL section, which is what says whether this is
        # a New York return at all. A missing intermediate block inside it is
        # the same case as a missing field: an emptied credit block already
        # warned, and a deleted one must not be the quieter way to lose it.
        if _section(result, path[:1]) is None:
            continue
        node = _section(result, path[:-1]) or {}
        value = node.get(path[-1])
        if not _is_figure(value) or value == 0:
            out.append(label)
    variant = _section(result, ("new_york_it203",))
    if variant is not None and (variant.get("computed_tax_year") or (result.get("meta") or {}).get("ny_return_type") == "IT203"):
        if not _is_figure(variant.get("line_43_earned_income")) or variant.get("line_43_earned_income") == 0:
            out.append("IT-203 line43 state EIC (IT-215 worksheet input)")
        out.append("IT-203-ATT refundable EIC/NYC EIC must be checked separately; line61 aggregate does not prove eligibility was reviewed")
    from agents.lib.tax_computations.state.registry import ca_section_key
    nr = _section(result, (ca_section_key("540NR"),))
    if nr is not None and (nr.get("computed_tax_year") or (result.get("meta") or {}).get("ca_return_type") == "540NR"):
        for line, label in ((85, "CalEITC"), (86, "Young Child Tax Credit"), (87, "Foster Youth Tax Credit")):
            value = nr.get(f"line_{line}")
            if not _is_figure(value) or value == 0:
                out.append(f"CA Form540NR line{line} ({label})")
    return tuple(out)


def _is_figure(value) -> bool:
    """A finite, non-negative number — what a computed line holds. A bool is
    not one, though `isinstance(True, int)` says otherwise."""
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value) and value >= 0)


def _flags_for_city_and_yonkers(profile: dict, flags: dict) -> dict:
    """The household flags the line checks below should hold the return to.

    A household the engine refuses, ACKNOWLEDGED at Step 0.7 (AA30), has its
    City or Yonkers tax prepared by hand on IT-360.1, line 51 or Form Y-203,
    not on the engine's line 47a, 55 or 56; demanding that line would send the
    hand figure to a field with the wrong line number. Only the refused
    households are exempted, and only with the acknowledgement.
    """
    from agents.lib.tax_computations.state.ny_nonresident import ny_it203_plan
    try:
        if ny_it203_plan(profile):
            return flags  # A legacy IT201 acknowledgement cannot waive modeled IT203 City tax.
    except ValueError as exc:
        raise TieOutError(f"NY filing plan: {exc}") from None
    acknowledged = profile.get("acknowledged_limitations")
    if not (isinstance(acknowledged, list)
            and _NY_HOUSEHOLD_RULE_ID in acknowledged):
        return flags
    try:
        refusals = ny_household_refusals(profile.get("filing_status"), flags)
    except ValueError as exc:
        raise TieOutError(f"taxpayer_profile.json filing_status: {exc}") from None
    refused = {flag for flag, _why in refusals}
    return {k: v for k, v in flags.items() if k not in refused}


def _ny_city_and_yonkers_findings(result: dict, flags: "dict | None",
                                  tolerance: float) -> "tuple[str, ...]":
    """IT-201 lines 47a, 55 and 56, and the line 58 they flow into (AA29).

    Each of the three is owed only by the household its profile flag names,
    and comes from its own function. The template ships them null, so a line
    nobody computed stays null rather than reading as a computed zero, and
    `compute_city_and_yonkers_total` refuses a flagged one it was not passed.
    That guarded only a total computed THROUGH it: a line 58 assembled without
    it, or typed into result.json, treated the missing line as $0, which
    under-states what the return owes with nothing to say so. This is where
    every route to line 58 meets.

    Three checks, on a New York return whose profile was read. An ABSENT flag
    is Step 0.7's to refuse — all three are required gate questions there —
    and reads here as unflagged:

    - a flagged line must hold a figure — null, absent, a pruned block, NaN, a
      bool, a negative or a string all fail, and so does a flag that is not a
      boolean, which the engine would refuse by name;
    - and beside it, as `<field>_method`, the `method` its function returned
      (AA32): a figure is a VALUE and says nothing of where it came from, so a
      0 typed over the null passed as computed;
    - line 58 must be at least line 54 plus lines 54e, 55 and 56, the terms no
      City credit reaches. A line 58 that dropped one fails; one that says MORE
      passes, the loud direction.

    A household the engine REFUSES — a part-year City or Yonkers resident, a
    joint return with one resident spouse, Form Y-203 on a joint return — still
    owes that tax and nothing here computes it, so failing is the right
    verdict; the finding says so instead of pointing at a function that will
    refuse again.
    """
    variant = _section(result, ("new_york_it203",))
    if (result.get("meta") or {}).get("ny_return_type") == "IT203" or (variant and variant.get("computed_tax_year")):
        if not variant or not _is_figure(variant.get("computed_tax_year")) or not variant.get("computed_tax_year"):
            return ("IT-203 is selected but has no computation evidence",)
        problems = []
        if isinstance(flags, dict) and flags.get("nyc_resident") is True:
            city = variant.get("nyc_it3601")
            if (not isinstance(city, dict) or city.get("method") != "rate_schedule_part_year"
                    or not _is_figure(city.get("line_55_nyc_tax"))
                    or not _is_figure(variant.get("line_51_nyc_tax"))
                    or abs(city["line_55_nyc_tax"]-variant["line_51_nyc_tax"]) > tolerance):
                problems.append("IT-203 NYC resident needs the computed IT-360.1 tax and method")
        for key in ("line_51_nyc_tax", "line_52_nyc_child_care", "line_52f_mctmt", "line_53_yonkers_nonresident_tax", "line_54_yonkers_part_year_tax", "line_55_city_and_mctmt", "line_50_state_tax", "line_56_use_tax", "line_57_voluntary", "line_58_total_taxes"):
            if not _is_figure(variant.get(key)):
                problems.append(f"IT-203 requires a computed {key}")
        if not problems:
            minimum = max(0.0,variant["line_51_nyc_tax"]-variant["line_52_nyc_child_care"]) + sum(variant[k] for k in ("line_52f_mctmt", "line_53_yonkers_nonresident_tax", "line_54_yonkers_part_year_tax"))
            if abs(variant["line_55_city_and_mctmt"]-minimum) > tolerance:
                problems.append("IT-203 line55 drops City/MCTMT/Yonkers tax")
            total = sum(variant[k] for k in ("line_50_state_tax","line_55_city_and_mctmt","line_56_use_tax","line_57_voluntary"))
            if abs(variant["line_58_total_taxes"]-total) > tolerance:
                problems.append("IT-203 line58 disagrees with computed State/City/MCTMT/use tax")
        return tuple(problems)
    ny = _section(result, ("new_york_it201",))
    if ny is None or not isinstance(flags, dict):
        return ()
    out = []
    for flag, arg, block, field, line in NY_HOUSEHOLD_LINES:
        flagged = flags.get(flag)
        if flagged is not None and not isinstance(flagged, bool):
            out.append(f"IT-201 line {line}: flags.{flag} is not "
                       "true or false, so whether the household owes it is "
                       "unanswered.")
            continue
        if not flagged:
            continue
        node = _section(ny, (block,)) or {}
        value = node.get(field)
        if not _is_figure(value):
            out.append(
                f"IT-201 line {line}: flags.{flag} is set and "
                f"new_york_it201.{block}.{field} is not a computed "
                f"figure, so line 58 would read it as $0. Compute it with "
                f"compute_{arg} and total line 58 through "
                "compute_city_and_yonkers_total. Where that function refuses "
                "this household (a part-year resident, a joint return with "
                "one resident spouse, Form Y-203 on a joint return) the tax is "
                "still owed and is not computed here: prepare it by hand. "
                "Never enter 0.")
            continue
        method = node.get(f"{field}_method")
        # A str test first: a list or dict is unhashable, and the set lookup
        # would raise past the gate's own exit codes rather than report it.
        if not isinstance(method, str) or method not in NY_HOUSEHOLD_METHODS[field]:
            out.append(
                f"IT-201 line {line}: new_york_it201.{block}.{field}_method "
                "is not the `method` "
                f"compute_{arg} returns, so nothing shows the figure was "
                "computed — a 0 typed over the template's null reads exactly "
                "like a computed one. Write the line and its method together "
                f"from compute_{arg}.")

    def figure(path) -> float:
        node = _section(ny, path[:-1]) or {}
        value = node.get(path[-1])
        return float(value) if _is_figure(value) else 0.0

    # 54e is written by compute_mctmt into the `mctmt` block and echoed by the
    # total into `nyc`; the larger of the two is the one a dropped term hides.
    floor = round(
        figure(("nyc", "line_54_after_city_credits"))
        + max(figure(("mctmt", "line_54e_total_mctmt")),
              figure(("nyc", "line_54e_total_mctmt")))
        + sum(figure((block, field))
              for _flag, _arg, block, field, _line in NY_HOUSEHOLD_LINES
              if field != "line_47a_nyc_resident_tax"), 2)
    line_58 = ny.get("line_58_total_city_and_yonkers")
    if floor > 0 and (not _is_figure(line_58)
                      or line_58 < floor - tolerance):
        out.append(
            f"IT-201 line 58 is invalid or below {floor:,.2f} — line 54 "
            "plus lines 54e, 55 and 56, which no City credit reaches. A term "
            "was left out of the total. Recompute line 58 through "
            "compute_city_and_yonkers_total.")
    return tuple(out)


_ALL_CATEGORIES = set(CATEGORY_TARGETS) | _INFORMATIONAL | set(_BLOCKING_CATEGORIES)
_W2_BOXES = {
    "1": ("wages", "wages"),
    "2": ("federal_withholding_w2", "federal income tax withheld"),
}


@dataclass(frozen=True)
class LedgerRecord:
    doc_id: str
    file: str
    form_type: str
    payer: str
    person: str
    key_boxes: "tuple[tuple[str, float], ...]"
    skipped: "str | None"
    # Document is from a foreign institution (foreign brokerage/bank — the
    # Box B/E no-basis convention is a hint). /tax-fbar set-differences these
    # payers against the FBAR account table so an institution that earned
    # interest in the ledger can't silently miss FinCEN 114.
    foreign: bool = False
    # What the second reader of a high-value record took from the same file:
    # {"source_sha256": ..., "amounts": {category: amount}}.
    second_read: "dict | str | None" = None
    retirement_kind: "str | None" = None
    # One physical document may withhold for several other states. Preserve
    # the breakdown, not just the category total, so a computed state's
    # payment cannot hide in the informational category.
    other_state_withholding_by_state: "tuple[tuple[str, float], ...]" = ()
    # Keyed "<state>:<locality as the form names it>", e.g. "OH:COLUMBUS".
    other_local_withholding_by_locality: "tuple[tuple[str, float], ...]" = ()
    ca_investments: "dict | None" = None
    government_benefits: "dict | None" = None
    misc_income: "dict | None" = None
    w2g_income: "dict | None" = None
    business_activity_id: str | None = None
    business_costs: dict | None = None
    rental_source: "dict | None" = None
    w2_box_status: "dict[str, str] | None" = None
    source_sha256: "str | None" = None
    source_form: "dict | None" = None
    business_receipts: "list[dict] | None" = None
    broker_sales: list[dict] | None = None
    digital_proceeds: float = 0
    amount_parts: dict[str, list[float]] | None = None
    read_by_person: tuple[str, ...] = ()
    taken_off: dict[str, list[dict]] | None = None
    form_facts: dict | None = None  # `parse_records` takes them from the boxes that the record keeps


@dataclass(frozen=True)
class SumCheck:
    category: str
    ledger_total: float
    result_total: float
    delta: float
    ok: bool


@dataclass(frozen=True)
class TieOutReport:
    records: int
    skipped: int
    missing_records: "tuple[str, ...]"  # documents/ files with no ledger record
    phantom_files: "tuple[str, ...]"  # ledger records whose file doesn't exist
    pending_skips: "tuple[str, ...]"  # skips deferring to a skill that never ran — fails
    sum_checks: "tuple[SumCheck, ...]"
    missing_result_targets: "tuple[str, ...]"  # ledger amounts no result line holds, and unmet completeness — fails
    pfic_incomplete: "tuple[str, ...]"  # form_8621_pfic present but not all_complete — fails
    ny_city_and_yonkers: "tuple[str, ...]"  # IT-201 47a/55/56 uncomputed or line 58 short — fails
    unverifiable: "tuple[str, ...]"  # Check D warnings (section present, figures unavailable)
    advisories: "tuple[str, ...]"  # loud manual-verify notes (never a failure)
    failed: bool
    changed_sources: "tuple[str, ...]" = ()
    source_issues: "tuple[str, ...]" = ()
    source_disclosures: "tuple[str, ...]" = ()
    refused_documents: "tuple[str, ...]" = ()
    unprinted_amounts: "tuple[str, ...]" = ()


def _num(value, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TieOutError(f"{where} must be a number, got {value!r}")
    v = float(value)
    if not math.isfinite(v):
        raise TieOutError(f"{where} must be finite, got {value!r}")
    return v


def _require_str(value, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TieOutError(f"{where} must be a non-empty string, got {value!r}")
    return value.strip()


_LOCALITY_KEY = re.compile(r"([A-Z]{2}):(\S(?:.*\S)?)")


def _withholding_breakdown(rec: dict, boxes: dict, where: str, category: str,
                           valid_key, key_rule: str) -> "tuple[tuple[str, float], ...]":
    """An advisory withholding category's per-jurisdiction amounts, which
    must add to the category: the breakdown is what lets a computed return's
    payment be found if it was hidden there."""
    field = _BREAKDOWN_FIELDS[category]
    total = boxes.get(category, 0)
    raw = rec.get(field, {})
    if not isinstance(raw, dict):
        raise TieOutError(f"{where}.{field} must be an object")
    amounts = []
    for key, amount in raw.items():
        if not isinstance(key, str) or not valid_key(key):
            raise TieOutError(f"{where}.{field} requires {key_rule}")
        value = _num(amount, f"{where}.{field}[{key}]")
        if value < 0:
            raise TieOutError(f"{where}.{field} amounts cannot be negative")
        amounts.append((key, value))
    if not math.isclose(sum(v for _, v in amounts), total, rel_tol=0, abs_tol=0.005):
        raise TieOutError(f"{where}.{field} must sum to {category}; "
                          "re-read the source's withholding boxes, including for an older record")
    return tuple(sorted(amounts))


_BREAKDOWN_FIELDS = {"other_state_withholding": "other_state_withholding_by_state",
                     "other_local_withholding": "other_local_withholding_by_locality"}


def _other_withholding_states(rec: dict, boxes: dict, where: str) -> "tuple[tuple[str, float], ...]":
    from agents.lib.capabilities import _USPS_STATES
    return _withholding_breakdown(rec, boxes, where, "other_state_withholding",
                                  lambda key: key in _USPS_STATES, "valid uppercase state codes")


def _other_withholding_localities(rec: dict, boxes: dict, where: str) -> "tuple[tuple[str, float], ...]":
    from agents.lib.capabilities import _USPS_STATES

    def valid(key):
        match = _LOCALITY_KEY.fullmatch(key)
        return match is not None and match.group(1) in _USPS_STATES
    return _withholding_breakdown(rec, boxes, where, "other_local_withholding", valid,
                                  'keys of a state code and the form\'s locality name, as in "OH:COLUMBUS"')


# "W-2", "Form W-2 (Copy B)", "W-2 2025", "W-2c". A letter after the 2 other
# than C is a different form: W-2G is gambling, W-2GU/W-2AS/W-2VI territorial.
# An exact-code match let every longer spelling through with no box items.
_W2_FORM = re.compile(r"(?<![A-Z0-9])W[\s\-‐‑–—]*2(?:[\s\-‐‑–—]*(C))?(?![A-Z0-9])")
# Boxes 3–7 appear on a W-2 and on no other source, so a record holding
# only them is still a W-2 whose boxes 1 and 2 need an outcome.
_W2_SIGNALS = (W2_DEFERRAL, "wages", "federal_withholding_w2", "ss_wages", "medicare_wages", "ss_tips",
               "ss_tax_withheld", "medicare_tax_withheld")


def _w2_form(form_type: str) -> "re.Match | None":
    if is_w2g_form(form_type):  # "W2-G" puts a separator before the G
        return None
    return _W2_FORM.search(form_type.upper())


def _is_w2(form_type: str, boxes: dict) -> bool:
    return _w2_form(form_type) is not None or any(category in boxes for category in _W2_SIGNALS)


def is_form_1095a(record: "LedgerRecord") -> bool:
    """A Form 1095-A record, by its form type or its column C category. "Form
    1095 A", an en dash, a non-breaking hyphen and an underscore all read as
    the form, so do its title and a bare "Form 1095"; 1095-B and 1095-C do not,
    nor California's FTB 3895, which shares the title."""
    return (_marketplace_form(record.form_type)
            or any(category == ADVANCE_PTC for category, _ in record.key_boxes))


# "Form1095A" and "Form1095A2025" are one word. More digits on either side make
# a longer number, and a letter after the A another word.
_JOINED_1095A = re.compile(r"(?<![0-9])1095A[0-9]{0,4}(?![0-9A-Z])")


def _names_form_1095a(filename: str) -> bool:
    """A file NAME says the form outright: a bare 1095 in one may end an account number."""
    words = _form_words(Path(filename).stem)
    if any(_JOINED_1095A.search(word) for word in words):
        return True
    return _marketplace_title(" ".join(word for word in words if word != "1095")) or any(
        pair == ("1095", "A") for pair in zip(words, words[1:]))


# Part and box labels the form itself prints, spaces dropped. A letter, an
# organizer or Form 8962's instructions name the form without them, and
# California's FTB 3895 has no "Recipient Information" part.
_FORM_1095A_LABELS = ("1095A", "RECIPIENTINFORMATION", "MARKETPLACEASSIGNEDPOLICYNUMBER", "COVEREDINDIVIDUALS")


def _check_marketplace_pdfs(sources: parse_utils.SourceText, files: set[str], missing: list[str],
                            advisories: list[str]) -> None:
    """Look for the printed form even in a misclassified or skipped PDF."""
    pdfs = [name for name in sorted(files) if Path(name).suffix.lower() == ".pdf"]
    # Extraction refuses every PDF off the lock, which would read below as a
    # folder of unreadable documents and pass.
    off_lock = parse_utils._off_lock_parsers() if pdfs else ""
    if off_lock:
        missing.append(f"No PDF could be screened for Form 1095-A: {off_lock}. Restore the pinned tree: "
                       "sh agents/lib/run.sh -m pip install -r requirements.txt")
        return
    unread = []
    for name in pdfs:
        pages = sources.pages(name)
        if not pages or any(not page.strip() for page in pages.values()):
            unread.append(source_display_name(name))
        for page in pages.values():
            printed = "".join(_form_words(page))
            if all(label in printed for label in _FORM_1095A_LABELS):
                missing.append(f"{source_display_name(name)}: this PDF is a Form 1095-A and needs a "
                               "Form 1095-A ledger record.")
                break
    if unread:
        advisories.append("Not screened for Form 1095-A, because the PDF or a page of it could not be read. Open each and "
                          f"check that it is not one: {', '.join(unread)}.")


_READ_LOTS = "broker_sales"
_READ_SKIPPED = "skipped"

# Categories the parse works out from other figures (shares times a price, a count,
# a share of overtime pay). No document has to print them, so they are only named.
_WORKED_OUT = frozenset({
    "iso_bargain", "espp_purchase_info", "employer_stock_basis_adjustment", "collectibles_transactions",
    "collectibles_long_term_gain", "qualified_overtime_premium", "mortgage_points",
})
_W2_STATUS_BOXES = {"1": "wages", "2": "federal_withholding_w2"}


def _second_read_problem(value: object, costs: object = None) -> str:
    """Why a second read is not in its form, or ""."""
    if value is None or isinstance(value, str) and value in _OLD_SECOND_READ:
        return ""
    if not isinstance(value, dict) or value.keys() != {"source_sha256", "amounts"}:
        return 'must be {"source_sha256": the digest of the file that was read, "amounts": {category: amount}}'
    if not isinstance(value["source_sha256"], str) or not re.fullmatch("[0-9a-f]{64}", value["source_sha256"]):
        return "needs the source_sha256 of the file that was read"
    amounts = value["amounts"]
    if not isinstance(amounts, dict) or not amounts or not all(type(amount) in (int, float) and math.isfinite(amount) for amount in amounts.values()):
        return "needs a number for each category that was read"
    unknown = sorted(redact(name) for name in amounts if name not in _ALL_CATEGORIES | {_ALL_BASIS} | set(costs or {}))
    return f"names unknown categories: {', '.join(unknown)}" if unknown else ""


_ALL_BASIS = "reported_basis"


def amounts_to_read_twice(record: LedgerRecord) -> dict[str, float]:
    """The key boxes, each business cost, and what the reported basis of all sales comes to."""
    found = {reference: _figure(cost.get("amount")) for reference, cost in (record.business_costs or {}).items()}
    if record.broker_sales:
        found[_ALL_BASIS] = round(sum(_figure(sale.get(_ALL_BASIS)) for sale in record.broker_sales), 2)
    return found | dict(record.key_boxes)


def _answered_by_the_person(record: LedgerRecord) -> set[str]:
    """What the person read from the paper, and the split of a Form 1099-K: how much of it was business is the person's answer."""
    own_1099k = source_reconciliation._base_form(record.form_type) == "1099K"
    split = set(source_reconciliation._K_ROUTES) if source_reconciliation.K_REPORTED_GROSS in dict(record.key_boxes) else set()
    if not own_1099k:  # in a consolidated statement the proceeds are those of its Form 1099-B
        split -= {"capital_proceeds"}
    return set(record.read_by_person) | split | ({_ALL_BASIS} if _READ_LOTS in record.read_by_person else set())


def _box_of(record: LedgerRecord, name: str, amount: float) -> float:
    """What the document prints for an amount from which something was taken off."""
    parts = (record.amount_parts or {}).get(name, [])
    return round(sum(part for part in parts if part > 0), 2) if any(part < 0 for part in parts) else amount


def not_read_twice(record: LedgerRecord) -> list[str]:
    """The amounts of a high-value record that no second reader took from the file as it is now."""
    # The box counts, not what is left of it: 40,000 less 40,000 is still a box of 40,000.
    amounts = {name: _box_of(record, name, amount) for name, amount in amounts_to_read_twice(record).items()}
    if record.skipped is not None or all(abs(amount) < _SECOND_READ_THRESHOLD for amount in amounts.values()):
        return []
    second = record.second_read if isinstance(record.second_read, dict) else None
    read = second["amounts"] if second and second["source_sha256"] == record.source_sha256 else {}
    return [name for name, amount in amounts.items() if amount and name not in read and name not in _WORKED_OUT | _answered_by_the_person(record)]


def read_differently(record: LedgerRecord) -> list[str]:
    """The categories on which the two readers of a file do not agree. One that the record does not have counts as 0."""
    if record.skipped is not None or not isinstance(record.second_read, dict) or record.second_read["source_sha256"] != record.source_sha256:
        return []
    amounts, answered = amounts_to_read_twice(record), _answered_by_the_person(record)

    def same(name: str, amount: float) -> bool:
        printed = [part for part in _breakdown(record, name) if part > 0]  # what comes off the box can stand on another paper
        if name in (record.amount_parts or {}) and _less_is_less_tax(name) and not _is_a_share(record, name) and any(part < 0 for part in _breakdown(record, name)):
            return abs(amount - sum(printed)) < 1  # a reader who saw only what is left did not read the box
        return any(abs(amount - known) < 1 for known in (amounts.get(name, 0), *([sum(printed)] if printed else [])))
    return [name for name, amount in record.second_read["amounts"].items() if name not in answered and not same(name, amount)]


def _breakdown(record: LedgerRecord, category: str) -> list[float]:
    """The printed amounts a record already lists behind one category."""
    if category in (record.amount_parts or {}):
        return (record.amount_parts or {})[category]
    if category == "other_state_withholding":
        return [amount for _, amount in record.other_state_withholding_by_state]
    if category == "other_local_withholding":
        return [amount for _, amount in record.other_local_withholding_by_locality]
    if category == "self_employment_book_gross":
        return [row["amount"] for row in record.business_receipts or []]
    if category in ("rental_gross_rents", "rental_reported_rents"):
        return [row["rents"] for row in (record.rental_source or {}).get("entries", [])]
    if category == "rental_operating_expenses":
        return [amount for row in (record.rental_source or {}).get("entries", []) for amount in row["expenses"].values()]
    return []


def _figure(value) -> float:
    """The amount, or 0 for what is not one: the check that owns the field refuses it there."""
    return value if type(value) in (int, float) and math.isfinite(value) else 0


def _column_is_printed(sales: list[dict], column: str, group_by: tuple[str, ...], printed: set[int]) -> bool:
    """One lot of a group may be the group's printed subtotal less the others."""
    groups = defaultdict(list)
    for sale in sales:
        groups[tuple(str(sale.get(key)) for key in group_by)].append(_figure(sale.get(column)))
    for values in groups.values():
        unprinted = [value for value in values if value and printed_cents(value) not in printed]
        if len(unprinted) > 1 or unprinted and printed_cents(sum(values)) not in printed:
            return False
    return True


def _lots_are_printed(sales: list[dict], columns: tuple[str, ...], printed: set[int]) -> bool:
    """Each lot's columns. A subtotal may be of one account's box, or of the box in every account."""
    return all(any(_column_is_printed(sales, column, group_by, printed) for group_by in (("broker_account", "box"), ("box",)))
               for column in columns)


def _unprinted(record: LedgerRecord, printed: set[int], everywhere: set[int]) -> list[str]:
    """The record's amounts, by category or cost reference, that its document does not print."""
    boxes = dict(record.key_boxes)
    routes = source_reconciliation._K_ROUTES
    gross = boxes.get(source_reconciliation.K_REPORTED_GROSS)
    split_of_gross = gross is not None and printed_cents(sum(boxes.get(route, 0) for route in routes)) == printed_cents(gross)

    def explained(category: str, value: float) -> bool:
        parts = [part for part in _breakdown(record, category) if part]
        if value and printed_cents(value) in printed or not value and not parts:  # a box less all of it is 0, and its parts are no less an entry
            return True
        if category == "capital_proceeds" and record.broker_sales is not None:
            # Its lots and its digital part add up to it, and the lots are held to the document below.
            return not record.digital_proceeds or printed_cents(record.digital_proceeds) in printed
        if category in routes and split_of_gross:
            return True  # how much was business is the person's answer; the gross is printed
        # What a box leaves for another category of the same record: the two shares are held to the box.
        subtractable = everywhere | {printed_cents(other) for name, other in boxes.items() if name != category}
        # What comes off an income needs more than to be printed somewhere: `_taken_off_income` asks why.
        return bool(parts) and all(part < 0 and _less_is_less_tax(category) or printed_cents(part) in (subtractable if part < 0 else printed) for part in parts)

    names = [category for category, value in boxes.items() if not explained(category, value)]
    names += [reference for reference, cost in (record.business_costs or {}).items()
              if not explained(reference, _figure(cost.get("amount")))]
    # A Form 1099-K prints one gross for all its sales. The lots add up to capital_proceeds, held to it above.
    gross_only = source_reconciliation._base_form(record.form_type) == "1099K" and "capital_proceeds" not in names and (
        split_of_gross or printed_cents(boxes.get("capital_proceeds", 0)) in printed)
    columns = ("reported_basis", "wash_sale") if gross_only else ("proceeds", "reported_basis", "wash_sale")
    return names if _lots_are_printed(record.broker_sales or [], columns, printed) else [*names, _READ_LOTS]


# Where less is not less tax: tax that was withheld, deductions, costs and credits. Every other category is income or raises a tax, also a new one.
_LESS_IS_NOT_LESS_TAX = {
    *_DEDUCTION_PAPERS, *HEALTH_BOXES, *PLAN_BOXES, "federal_withholding_w2", "federal_withholding_1099", GAMBLING_WITHHOLDING, "state_withholding_ca", "ca_1099_withholding",
    "ca_592b_593_withholding", "state_withholding_ny", "city_withholding_nyc", "city_withholding_yonkers", "state_withholding_nc", "other_state_withholding",
    "other_local_withholding", "ss_tax_withheld", "medicare_tax_withheld", "rrta_tier1_tax_withheld", "sdi_withheld", "ca_ptet_credit", "foreign_tax_paid",
    "hsa_contributions", "qualified_dividends", "qbi_dividends", "us_obligation_interest", "rental_operating_expenses", "employer_stock_basis_adjustment",
    "qualified_tips", "qualified_overtime_premium"}
_NO_SUCH_AMOUNT = 1e12
COUNTED_IN, CONFIRMED, HELD_SHORT = "counted_in", "confirmed_by_person", "held_too_short"
# Less of these is more tax, and it still needs its reason: 40,000 of qualified dividends were taxed at the full rate for no reason. The rate is that of
# shares held for more than these days, of the 121 around the ex-dividend date (IRC 1(h)(11)(B)(iii)) or of the 91 (IRC 199A(b)(2)(B), regulation 1.199A-3(c)(2)(ii)).
_DAYS_TO_HOLD = {"qualified_dividends": 60, "qbi_dividends": 45}
# The adjustments that Schedule B names for the lines under interest and dividends.
_INTEREST_REASONS = ("nominee", "accrued_interest", "bond_premium", "oid_adjustment")
_TAKEN_OFF_REASONS = {
    "taxable_interest": (*_INTEREST_REASONS, "reported_before"), "tax_exempt_interest": _INTEREST_REASONS, "municipal_interest": _INTEREST_REASONS,
    "ordinary_dividends": ("nominee", "in_wages"), "qualified_dividends": (HELD_SHORT, "nominee", "in_wages"), "qbi_dividends": (HELD_SHORT, "nominee"), **dict.fromkeys(("fund_ordinary_dividends", "capital_gain_distributions", "exempt_interest_dividends"), ("nominee",))}
# Two of these are never the same money. A part of a box, such as the REIT dividends in the ordinary ones, is no other share of it.
_SHARES = frozenset({"taxable_interest", "ordinary_dividends", "capital_gain_distributions", "tax_exempt_interest", "miscellaneous_other_income", "self_employment_gross",
                     "personal_1099k", "state_refund_1099g", "unemployment_compensation", "government_family_leave", "rental_gross_rents", "gambling_winnings", "capital_proceeds"})


def _qualified_above_ordinary(ledger: list[LedgerRecord]) -> list[str]:
    """Each paper by itself: ordinary dividends of another payer can hide it in the sums of lines 3a and 3b."""
    stops = []
    for record in ledger:
        if record.skipped is not None:
            continue
        boxes, rows = dict(record.key_boxes), record.taken_off or {}
        qualified, ordinary = boxes.get("qualified_dividends", 0), boxes.get("ordinary_dividends", 0)
        in_pay, in_pay_1a = (sum(row["amount"] for row in rows.get(name, []) if row["reason"] == "in_wages") for name in ("qualified_dividends", "ordinary_dividends"))
        if qualified > ordinary + .01:
            stops.append(f"{redact(record.doc_id)} has {qualified:,.2f} of qualified dividends (box 1b) and {ordinary:,.2f} of ordinary ones (box 1a). Box 1b is a part of "
                         "box 1a, so it is never more. " + ("Something was taken off box 1a: take what box 1b has of it off box 1b too, in amount_parts and taken_off."
                                                             if "ordinary_dividends" in rows else "Read both boxes again (/tax-parse)."))
        if in_pay > in_pay_1a + .01:
            stops.append(f"{redact(record.doc_id)} takes {in_pay:,.2f} off box 1b as pay on Form W-2, and {in_pay_1a:,.2f} off box 1a. The rest would be taxed twice. "
                         "Take the same pay off ordinary_dividends too.")
    return stops


def _less_is_less_tax(category: str) -> bool:
    """A category where a negative part needs a reason. One that is worked out, or that can be a loss, has a cost or a loss in its parts."""
    return category in _ALL_CATEGORIES and category not in _LESS_IS_NOT_LESS_TAX | _WORKED_OUT | {COLLECTIBLES_GAIN, QTP_EARNINGS}


def _is_a_share(record: LedgerRecord, category: str) -> bool:
    """One box that goes to two or more categories: each is the box less the others, and together they are the box."""
    parts = {name: its for name, its in (record.amount_parts or {}).items() if name in _SHARES}
    for box in {part for part in parts.get(category, []) if part > 0}:
        shares = {name: printed_cents(box) - sum(printed_cents(part) for part in its if part < 0) for name, its in parts.items() if box in its and min(its) < 0}
        if len(shares) > 1 and category in shares and min(shares.values()) > 0 and sum(shares.values()) == printed_cents(box):
            return True
    return False


# The words that a name shares with those of other payers.
_ANY_PAYER = frozenset("THE AND OF FOR INC CO CORP CORPORATION COMPANY LLC LLP LP LTD PLC NA FSB BANK TRUST FUND FUNDS FINANCIAL SECURITIES SERVICES SERVICE BROKERAGE INVESTMENTS "
                       "INVESTMENT CAPITAL GROUP HOLDINGS NATIONAL FIRST AMERICAN FEDERAL CREDIT UNION SAVINGS US USA CLEARING ACCOUNT ACCOUNTS CONSOLIDATED STATEMENT".split())
# "Account number 1234-5678" and "Account Alpha", and not "Account closing value".
_ACCOUNT_LINE = re.compile(r"^\W*(?:your )?account(?:\s*(?:number|no\b\.?|id\b|#))?\s*[:#]?\s+(\S*\d\S*|\S+(?=\s*$))", re.IGNORECASE | re.MULTILINE)
_PAID_LINE = re.compile(r"^\W*(?:date )?paid(?: on)?\b|^\W*(?:payment|pay) date\b", re.IGNORECASE)


def _name_words(name: str) -> set[str]:
    return {word for word in re.findall(r"[A-Z0-9]+", name.upper()) if len(word) > 1} - _ANY_PAYER


def _another_payment(record: LedgerRecord, other: LedgerRecord, sources: parse_utils.SourceText) -> str:
    """Why two documents do not show the same money, "" when they can. Two payers once paid 20,000 each, and one payment was taken off as a copy of the other."""
    here, there = ("\n".join(sources.pages(row.file).values()) if _is_pdf(row) else "" for row in (record, other))
    mine, its = _name_words(record.payer), _name_words(other.payer)
    # A broker's statement names the fund whose own form counts the same dividend, and the other way round.
    same_name = " ".join(record.payer.upper().split()) == " ".join(other.payer.upper().split())
    if not same_name and not mine & its and not (mine and mine <= _name_words(there)) and not (its and its <= _name_words(here)):
        return "the two papers name different payers"
    accounts = [{re.sub(r"\W", "", name).upper()[-4:] for name in _ACCOUNT_LINE.findall(text)} for text in (here, there)]
    if all(accounts) and not accounts[0] & accounts[1]:
        return "the two papers name different accounts"
    days = [{day for line in text.splitlines() if _PAID_LINE.search(line) for day in source_reconciliation._dates_in(line)} for text in (here, there)]
    return "the two papers name different days of payment" if all(days) and not days[0] & days[1] else ""


def _counted_there(category: str, amount: float, other: LedgerRecord | None, used: Counter) -> str:
    """Why another document does not already count an amount, "" when it does. It counts an amount once, for one document."""
    counted = dict(other.key_boxes).get(category, 0) if other is not None else 0  # a skipped record has no boxes
    if other is None or counted <= 0:
        return f"the document that {COUNTED_IN} names has no {category} in the ledger"
    known = [counted, *(part for part in _breakdown(other, category) if part > 0)]
    if all(abs(amount - one) > 1 for one in known):
        return f"{redact(other.doc_id)} counts another amount of {category}"
    used[other.doc_id, category] += amount
    return f"{redact(other.doc_id)} counts less {category} than all that is taken off for it" if used[other.doc_id, category] > counted + 1 else ""


# What the label of an amount says when it is that adjustment. The closing value of an account once passed as a bond premium.
_LABEL_OF_A_REASON = {reason: re.compile(words, re.IGNORECASE) for reason, words in {
    "bond_premium": r"premium|amorti[sz]", "accrued_interest": r"accrued|purchased interest|interest (?:paid|purchased|bought)",
    "oid_adjustment": r"\bOID\b|original issue|acquisition premium", "nominee": r"nominee|owner|share|portion|behalf|belong|joint",
    "reported_before": r"previous|prior|earlier|already|before|last year", "in_wages": r"wage|compensation|restricted|award|\bW-?2\b",
    HELD_SHORT: r"\bheld\b|holding|non-?\s?qualified|not qualified"}.items()}


# Words of another box of the form, which never lowers taxable interest: boxes 2, 9, 10 and 13 of a Form 1099-INT.
_ANOTHER_BOX = re.compile(r"early withdrawal penalty|specified private activity bond interest|(?:accrued\s+)?market discount|"
                          r"bond premium\W+(?:on\s+)?tax-?\s?exempt|tax-?\s?exempt (?:interest|bond premium)", re.IGNORECASE)
_NAMES_THE_INCOME = re.compile("interest|dividend|distribution|gain|report", re.IGNORECASE)


def _lines_with_the_reason(reason: str, amount: float, text: str, other_paper: bool = False, taxable: bool = True) -> int:
    """How many different lines print an amount as this adjustment: the label stands on its line, over an amount that has no words of its own, or over the
    column of a table. `other_paper`: the form for the other owner, or that of the earlier year, prints the amount as plain income."""
    found, label, over = set(), "", False
    words = _LABEL_OF_A_REASON[reason]
    if other_paper and reason in ("nominee", "reported_before"):
        words = re.compile(f"{words.pattern}|{_NAMES_THE_INCOME.pattern}", re.IGNORECASE)
    for line in text.splitlines():
        line = _ANOTHER_BOX.sub("another box", line) if taxable else line
        amounts = source_reconciliation._ROW_AMOUNT.findall(line)
        own_words = bool(re.search(r"[A-Za-z]{3}", line))
        if printed_cents(amount) in parse_utils._printed_numbers(line) and (
                words.search(line) or not own_words and words.search(label) or len(amounts) > 1 and over):
            found.add(" ".join(line.split()))
        if own_words:
            label = line
            if not amounts:  # a heading, and one of a table names other columns too
                over = bool(words.search(line)) and len(re.findall(r"[A-Za-z]{3,}", words.sub(" ", line))) > 1
    return len(found)


_DAYS_HELD = re.compile(r"\bdays held\b[^\n]*?(?<![\d.,])(\d{1,3})[ \t]*$", re.IGNORECASE | re.MULTILINE)


def _held_too_short(category: str, paper: LedgerRecord | None, sources: parse_utils.SourceText) -> bool:
    """Whether a paper says for each holding that it was held for too few days."""
    days = [int(day) for text in (sources.pages(paper.file).values() if paper and _is_pdf(paper) else ()) for day in _DAYS_HELD.findall(text)]
    return bool(days) and max(days) <= _DAYS_TO_HOLD.get(category, 0)


def _shown_for(record: LedgerRecord, category: str, row: dict, paper: LedgerRecord | None, sources: parse_utils.SourceText, used: Counter) -> str:
    """Why a paper does not show an adjustment for the reason of its row, or shows it for another row already."""
    amount, reason = row["amount"], row["reason"]
    if reason == HELD_SHORT and _held_too_short(category, paper, sources):
        return ""
    if (problem := _shown_by(record, category, amount, paper, sources)) or paper is None:
        return problem
    lines = 1
    if _is_pdf(paper) and not (lines := _lines_with_the_reason(reason, amount, "\n".join(sources.pages(paper.file).values()), paper.file != record.file,
                                                                category not in ("tax_exempt_interest", "municipal_interest"))):
        return (f"{redact(paper.doc_id)} prints the amount, and not as {reason.replace('_', ' ')}. Give the paper that names it so. If no paper does, ask the person, and write "
                f'"{CONFIRMED}": true in place of doc_id')
    used[paper.doc_id, category, printed_cents(amount)] += 1
    return f"{redact(paper.doc_id)} prints the amount for fewer rows than take it off" if used[paper.doc_id, category, printed_cents(amount)] > lines else ""


def _shown_by(record: LedgerRecord, category: str, amount: float, paper: LedgerRecord | None, sources: parse_utils.SourceText) -> str:
    """Why a paper does not show an adjustment of interest or dividends. A box with a category of its own is another amount: the box itself, tax withheld or pay."""
    if paper is None or not (sources.workspace / paper.file).is_file():
        return "the paper in doc_id is not in the ledger"
    if printed_cents(amount) not in sources.amounts(paper.file):
        return f"{redact(paper.doc_id)} does not print the amount"
    box = [part for part in (record.amount_parts or {})[category] if part > 0]
    if any(abs(amount - whole) <= 1 for whole in (*box, sum(box))):
        return "the amount is the box itself, which a copy or a total prints too"
    own = [value for source in (paper, record) for value in (*dict(source.key_boxes).values(), *(part for its in (source.amount_parts or {}).values() for part in its if part > 0))]
    return f"{redact(paper.doc_id)} prints the amount as another box" if any(value and abs(amount - value) <= 1 for value in own) else ""


def _taken_off_income(record: LedgerRecord, records: dict[str, LedgerRecord], sources: parse_utils.SourceText, used: Counter) -> tuple[list[str], list[str]]:
    """What a record takes off an income without a reason, and what it takes off with one. The box of 40,000 once proved its own -40,000."""
    stops, notes = [], []
    for category, parts in (record.amount_parts or {}).items():
        less = [-part for part in parts if part < 0]
        if not less or not (_less_is_less_tax(category) or category in _DAYS_TO_HOLD) or _is_a_share(record, category):
            continue
        if category == "ss_benefits":  # box 5 can be below zero, when more was paid back than was paid
            if any(_shown_by(record, category, amount, record, sources) for amount in less):
                stops.append(f"amount_parts takes something off {category} that is no box 5 below zero of this document. Record box 5 of each form")
            continue
        rows = (record.taken_off or {}).get(category, [])
        if category in _DAYS_TO_HOLD and not rows:
            if _held_too_short(category, record, sources):
                notes.append(f"a part of {category} was taken off: the document says that the shares were held for too few days")
            else:
                stops.append(f"amount_parts takes something off {category} without a reason, and that raises the tax. If the shares were held for more than "
                             f"{_DAYS_TO_HOLD[category]} days around the dividend, take the negative part out. If not, write in taken_off the amount, the reason "
                             f'"{HELD_SHORT}", and the doc_id of the paper that shows the days, or "{CONFIRMED}": true after you asked the person')
            continue
        if category == "self_employment_gross":
            stops.append("amount_parts takes something off self_employment_gross. Record the whole box. For a box that is partly no business income, write the parts of the other "
                         "category too. When a Form 1099-K and a Form 1099-NEC count the same payment, the receipt-level book says so: references/source-reconciliation.md")
            continue
        if Counter(map(printed_cents, less)) - Counter(printed_cents(row["amount"]) for row in rows):
            stops.append(f"amount_parts takes something off {category} without a reason. If the income is the person's, take the negative part out and record the whole box. "
                         f'If not, write in taken_off why: {{"{category}": [{{"amount": 250.00, "reason": "{COUNTED_IN}", "doc_id": "the record that counts it"}}]}}. For '
                         f'interest and dividends the reason can be {", ".join(_TAKEN_OFF_REASONS["taxable_interest"])}, with the doc_id of the paper that prints it, or '
                         f'"{CONFIRMED}": true after you asked the person. For a box that two categories share, write the amount_parts of both')
            continue
        for row in rows:
            amount, reason, paper = row["amount"], row["reason"], records.get(row.get("doc_id", ""))
            if reason == COUNTED_IN:
                problem = "a document cannot count its own amount twice" if row["doc_id"] == record.doc_id else _counted_there(category, amount, paper, used)
                if not problem and CONFIRMED not in row and paper is not None and (apart := _another_payment(record, paper, sources)):
                    problem = (f"{apart}, and an equal amount alone does not make two payments one. If it is the same money all the same, ask the person, and add "
                               f'"{CONFIRMED}": true beside doc_id')
            else:
                problem = "" if CONFIRMED in row else _shown_for(record, category, row, paper, sources, used)
            if problem:
                stops.append(f"taken_off for {category}: {problem}. Correct the row, or take the negative part out and record the whole box")
            else:
                shown = "the person said so, and no paper was checked" if "doc_id" not in row else f"see {redact(row['doc_id'])}" + (
                    ", which names another payer, account or day. The person said that it is the same money" if CONFIRMED in row else "")
                notes.append(f"{'all' if printed_cents(amount) == printed_cents(sum(part for part in parts if part > 0)) else 'a part'} of {category} was taken off as "
                             f"{reason.replace('_', ' ')}: {shown}")
    return stops, notes


# A label with its own amount behind it. On the form itself the amounts stand under a row of labels: "2 Federal income tax withheld 3 Social".
_WITHHELD = re.compile(r"federal income tax withheld[ \t:.$]*(?!20\d\d(?![\d,.]))(\d{1,3}(?:,\d{3})+(?:\.\d\d)?|\d+\.\d\d|\d{3,})(?![\d,.]*\d)(?![ \t]*[a-z])", re.IGNORECASE)
_WITHHELD_W2, WITHHELD_1099 = "federal_withholding_w2", "federal_withholding_1099"
_OTHER_W2_BOXES = (W2_DEFERRAL, "wages", "ss_wages", "medicare_wages", "ss_tax_withheld", "medicare_tax_withheld", source_reconciliation.CARE_MONEY)


def _other_box_as_withholding(record: LedgerRecord, sources: parse_utils.SourceText) -> str:
    """Why the federal tax withheld of a W-2 or a 1099 is not what its paper shows, "" when nothing says so.

    An amount of another box is a refund of money that nobody withheld. An amount that the record lost is a bill for tax that was paid."""
    boxes = dict(record.key_boxes)
    wages = _is_w2(record.form_type, boxes)
    name = _WITHHELD_W2 if wages else WITHHELD_1099
    recorded = boxes.get(name, 0)
    # A box 2 that is marked unread has a stop of its own when the return is made final.
    silent = _is_w2c(record.form_type) or (record.w2_box_status or {}).get("2") == "unread" or not wages and "1099" not in record.form_type
    if name in record.read_by_person or name not in boxes and silent:
        return ""
    pages = sources.pages(record.file).values() if _is_pdf(record) else []
    printed = [float(amount.replace(",", "")) for page in pages for amount in _WITHHELD.findall(page)]
    parts = (record.amount_parts or {}).get(name)
    if printed:
        if parts:  # their own check looks for each of them in the document: here none may be missing
            there = all(any(abs(amount - known) <= 1 for known in (*parts, *_sums_of(parts[:10]), recorded)) for amount in printed if amount)
        else:
            there = any(abs(amount - recorded) <= 1 for amount in (printed if wages else totals_of(printed)))
        return "" if there else f"the document prints another amount beside \"Federal income tax withheld\" than the recorded {name}"
    if parts:
        return ""
    others = _OTHER_W2_BOXES if wages else [category for category in boxes if category != name]
    twin = next((other for other in others if recorded and boxes.get(other) == recorded), None)
    return f"the record has the same amount for {name} and {twin}" if twin else ""


TAX_YEAR = "tax_year"
_LINKED = {"duplicate_of", "superseded_by", "included_in"}


def _form_of_another_year(record: LedgerRecord, pages: str, year: object) -> set[int]:
    """The years that an active Form W-2, 1098 or 1099 names as its own, when the return's year is not among them."""
    if type(year) is not int or TAX_YEAR in record.read_by_person or record.foreign:
        return set()
    if source_reconciliation.is_1099_g(record.form_type):
        years = source_reconciliation.years_of_1099_g(pages, dict(record.key_boxes))
        return set() if year in years else years
    if not source_reconciliation.its_form_has_a_year(record.form_type):
        return set()
    claimed = (record.source_form or {}).get(TAX_YEAR)
    years = source_reconciliation.form_years(pages) or ({claimed} if type(claimed) is int else set())
    return set() if year in years else years


def _otherwise_on_paper(record: LedgerRecord, sources: parse_utils.SourceText, year: object) -> list[str]:
    """Where the record contradicts what its document prints beside the labels: another year, another box or another lot."""
    pages = "\n".join(sources.pages(record.file).values()) if _is_pdf(record) else ""
    found = []
    if years := _form_of_another_year(record, pages, year):
        found.append(f"this is a form for {', '.join(map(str, sorted(years)))}, and the return is for {year}. Look at the year on the form. A form for another "
                     'year is recorded as skipped, with its source_form.tax_year. If the person reads the year of the return on it, name "tax_year" in read_by_person')
    if record.foreign or _is_w2c(record.form_type):
        return found
    names = [name for name in source_reconciliation.income_beside_labels(pages, dict(record.key_boxes), record.amount_parts or {}, record.taken_off or (), record.form_type)
             if name not in record.read_by_person]
    if names:
        found.append(f"the document prints another amount beside the box of {', '.join(names)} than the record has. Read the box again, and add the category if "
                     "the record lost it. If the record is right, ask the person to read that box, then name the category in read_by_person")
    lots = [] if _READ_LOTS in record.read_by_person else source_reconciliation.lots_in_text(record.broker_sales or [], pages)
    if lots:
        found.append(f"the lots in broker_sales do not agree with {', '.join(lots)} of the document. Read each sale again: its proceeds, its cost, and whether it is "
                     "short-term or long-term. If the record is right, ask the person to read the sales, then name broker_sales in read_by_person")
    return found


def _unseen(record: LedgerRecord) -> list[str]:
    """Everything a record says about a document no parser reads. A zero counts, and so does a blank box, which is
    recorded as one. A box marked unread is not recorded: it has an open item of its own."""
    return list(dict.fromkeys([*(category for category, _ in record.key_boxes), *_unprinted(record, set(), set())]))


def _carried_over(record: LedgerRecord, unprinted: list[str], records: list[LedgerRecord], sources: parse_utils.SourceText,
                  everywhere: set[int]) -> list[str]:
    """The amounts of a Form W-2c, which repeats only the boxes it corrects, that the form it replaces prints."""
    if not unprinted or not _is_w2c(record.form_type):
        return []
    replaced = [other.file for other in records if (other.source_form or {}).get("superseded_by") == record.doc_id]
    before = set().union(*(sources.amounts(name) for name in replaced))
    still = _unprinted(record, sources.amounts(record.file) | before, everywhere)
    return [name for name in unprinted if name not in still]


_READ_AGAIN = (
    "Read the document again and correct the record. If the amount is a sum or a share of a printed amount, list "
    "what it is made of in amount_parts. If the text does not show it, ask the person to read it from the document, then name it "
    "in read_by_person")
_NO_TEXT = (
    "this document has no readable text (a photo, a scan or an .xls file), so nothing holds these amounts to it: "
    "{names}. Ask the person for the PDF from the payroll, bank or broker site, or save an .xls as .xlsx. If there "
    "is none, ask them to read each amount from the document (for one worked out or converted, the printed figures "
    "behind it), then name it in read_by_person")
_SKIPPED_SCAN = (
    "skipped, and it has no readable text, so nothing shows what was left out. Ask the person what it is. If it "
    'holds amounts, record them. If it does not, add "read_by_person": ["skipped"]')
_YEAR_NOT_SHOWN = (
    "skipped as a form for {claimed}, but its text does not print {claimed}, or prints {year} too. Look at the form's own year. "
    'If it holds amounts for {year}, record them. If the person confirms that it holds none, add "read_by_person": ["skipped"]')
_PICTURE_SKIPPED = (
    "skipped, and {pages} of it is a photo or a scan, so nothing shows what was left out. Ask the person what is on "
    'it. If it holds amounts, record them. If it does not, add "read_by_person": ["skipped"]')


def _is_pdf(record: LedgerRecord) -> bool:
    return Path(record.file).suffix.lower() == ".pdf"


def _page_names(pages: list[int]) -> str:
    return f"page {', '.join(map(str, pages))}" if pages else ""


def _retained(record: LedgerRecord) -> str | None:
    """The record that holds the amounts of an exact copy or a replaced form; the source checks prove the link."""
    link = record.source_form or {}
    return link.get("duplicate_of") or link.get("superseded_by")


def _schedule_a_total(inputs: dict, names: tuple[str, ...]) -> float | None:
    """The sum of some inputs, None when one of them is not an amount."""
    values = [inputs.get(name) or 0 for name in names]
    if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0 for value in values):
        return None
    return round(sum(values), 2)


def _schedule_a_stops(section: dict, inputs: dict, tolerance: float) -> list[str]:
    """Schedule A's own lines must follow from the inputs that the papers are compared with."""
    if section.get("use_itemized") is True and not {name for names in _DEDUCTION_PAPERS.values() for name in names} <= inputs.keys():
        return ["schedule_a.inputs: Schedule A is used and its inputs are not all recorded, so it cannot be compared with "
                "the papers. Record the whole output of compute_schedule_a."]
    if not inputs:
        return []
    amount = {name: _figure(value) for name, value in inputs.items()}
    line = {name: _figure(section.get(name)) for name in (*_SCHEDULE_A_LINES, "salt_before_cap")}

    def total(*names: str) -> float:
        return sum(amount.get(name, 0) for name in names)

    # The form takes income tax or sales tax, never both.
    most = {"mortgage_deductible": total("mortgage_interest", "mortgage_points"),
            "salt_before_cap": max(total("state_local_income_taxes"), total("state_local_sales_taxes"))
            + total("real_estate_taxes", "personal_property_taxes"),
            "salt_deductible": line["salt_before_cap"],
            "itemized_total": sum(line[name] for name in _SCHEDULE_A_LINES) - _figure(section.get("obbba_70111_reduction"))}
    if not (inputs.get("charitable_prior_ledger") or inputs.get("charitable_worksheet")):
        # Gifts carried from earlier years have a ledger, and the builder checks it.
        most["charitable_deductible"] = total("charitable_cash", "charitable_noncash")
    return [f"schedule_a.{name} ({_figure(section.get(name)):,.2f}) is more than its parts give ({limit:,.2f}): work Schedule A "
            "again with compute_schedule_a and record its whole output."
            for name, limit in most.items() if _figure(section.get(name)) - limit > tolerance]


def _schedule_a_again(section: dict, inputs: dict, result: dict, profile: dict, tax_law: dict, tolerance: float) -> tuple[list[str], list[str]]:
    """Schedule A worked again at the return's own AGI: its limits move with income, and a line can be copied past its limit."""
    form, meta = result.get("form_1040") or {}, result.get("meta") or {}
    year, status = (meta.get(name) or profile.get(name) for name in ("tax_year", "filing_status"))
    agi, used = form.get("line_11_agi"), section.get("use_itemized") is True
    if not inputs or type(agi) not in (int, float) or not math.isfinite(agi):
        return [], []  # the builder derives line 11, so a return ready to file has it
    again = "Work Schedule A again with compute_schedule_a at the final income and record its whole output."
    from agents.lib.tax_computations._shared import _normalize_filing_status
    try:
        if inputs.get("tax_year") != year or _normalize_filing_status(inputs.get("filing_status")) != _normalize_filing_status(status):
            raise ValueError("it was worked for another tax year or filing status than the return's")
        at = inputs.get("agi_at_compute")
        near = type(at) in (int, float) and abs(at - agi) <= tolerance
        out, most, least = (rerun_schedule_a(inputs, at if near else agi, top_bracket_income=base)
                            for base in _above_the_top_bracket(result, agi, status, tax_law))
    except (ValueError, TypeError, KeyError) as exc:
        said = f"schedule_a.inputs: {redact(str(exc))}. {again}"
        return ([said], []) if used else ([], [f"Nothing shows whether itemizing is better now. {said}"])
    if not used:
        # Line 12 has the amounts for age and blindness, which the inputs can lack. A spouse who does not itemize can bar it.
        standard = max(_figure(form.get("line_12_standard_deduction")), _figure(inputs.get("standard_deduction")))
        better = out["itemized_total"] - standard - _figure(form.get("line_13c_charitable_non_itemizer"))
        barred = _normalize_filing_status(status) == "MFS" and inputs.get("mfs_spouse_itemizes") is not True
        only = " On a separate return this is possible only if the spouse itemizes too, or files as head of household." if barred else ""
        return [], [f"schedule_a: at the final income itemizing is {better:,.2f} better than the standard deduction, and "
                    f"the return does not itemize.{only} {again}"] if better > tolerance else []
    stops, notes = [], []
    for name in ("medical_deductible", "salt_before_cap", "salt_deductible", "mortgage_deductible", "investment_interest", "charitable_deductible"):
        recorded, limit = _figure(section.get(name)), out[name]
        if recorded - limit > tolerance:
            stops.append(f"schedule_a.{name} ({recorded:,.2f}) is more than the law allows at this income ({limit:,.2f}). {again}")
        elif limit - recorded > tolerance:
            notes.append(f"schedule_a.{name} ({recorded:,.2f}) is less than the law allows at this income ({limit:,.2f}). {again}")
    # What is left is the cut for the highest bracket.
    total = _figure(section.get("itemized_total"))
    line = (f"schedule_a.itemized_total ({total:,.2f}) is {{}} than the law allows at this income ({out['itemized_total']:,.2f}, after a cut of "
            f"{out['obbba_70111_reduction']:,.2f} for the highest bracket). {again}")
    if not stops and total - most["itemized_total"] > tolerance:
        stops.append(line.format("more"))
    elif not stops and not notes and least["itemized_total"] - total > tolerance:
        notes.append(line.format("less"))
    standard = _full_standard_deduction(inputs, status, profile, tax_law)
    if not stops and standard - total > tolerance:
        notes.append(f"schedule_a: the standard deduction ({standard:,.2f}, with what age 65, blindness and gifts add) is larger than the itemized "
                     f"{total:,.2f}, and the return itemizes. {again}")
    return stops, notes


def _full_standard_deduction(inputs: dict, status: "str | None", profile: dict, tax_law: dict) -> float:
    """What a person who itemizes gives up, or 0 where the law bars it or it needs its own worksheet: a separate return or a dependent."""
    from agents.lib.projection import _full_status_key
    from agents.lib.tax_computations import additional_standard_deduction, age_and_blind_boxes
    key, federal = _full_status_key(status, "return"), tax_law.get("federal") or {}
    if key == "mfs" or any((profile.get("ca_exemptions") or {}).get(f"{who}_can_be_claimed") is True for who in ("primary", "spouse")):
        return 0.0
    gifts = _figure(inputs.get("non_itemizer_charitable"))  # deducted beside the standard deduction, and never beside Schedule A
    basic = _figure(((federal.get("filing_statuses") or {}).get(key) or {}).get("standard_deduction"))
    try:
        added = additional_standard_deduction(str(status), age_and_blind_boxes(profile, str(status)), federal.get("additional_standard_deduction"))
    except ValueError:
        added = 0.0  # the check of a standard deduction asks for the figure
    return gifts + (basic + added if basic else _figure(inputs.get("standard_deduction")))


def _above_the_top_bracket(result: dict, agi: float, status: "str | None", tax_law: dict) -> tuple[float, float, float]:
    """The income of section 68(a)(2), taxable income before itemized deductions above the start of the highest bracket: with the
    final QBI deduction, with the largest and with none. The cut was worked before that deduction was final. For a trade in the
    phase-in range the deduction then falls, by at most the rate times the trade's income; an income limit can only raise it."""
    from agents.lib.projection import _full_status_key
    federal, form = tax_law.get("federal") or {}, result.get("form_1040") or {}
    brackets = ((federal.get("filing_statuses") or {}).get(_full_status_key(status, "return")) or {}).get("brackets") or []
    if not brackets:
        return 0.0, 0.0, 0.0  # the builder refuses a return without brackets
    income = agi - _figure(form.get("line_13b_schedule_1a_deductions")) - max(brackets, key=lambda row: row["rate"])["min"]
    final, rate, paper = _figure(form.get("line_13a_qbi_deduction")), _figure(federal.get("qbi_deduction_rate")), result.get("form_8995_qbi") or {}
    trades = paper.get("trades")
    if isinstance(trades, dict):
        largest = rate * sum(max(0, _figure(trade.get("net"))) for trade in trades.values())
        largest += max(_figure(paper.get(line)) for line in ("line_9_reit_component", "line_31_reit_component"))
    else:  # a form worked by hand names no trades: no deduction is above the rate times the income
        largest = rate * max(0, agi) if any(_figure(value) for value in paper.values()) else 0
    return tuple(max(0.0, income - deduction) for deduction in (final, max(final, largest), 0))  # type: ignore[return-value]


def _papers_with_one_amount(ledger: list[LedgerRecord]) -> list[str]:
    seen: dict[tuple[str, float], list[str]] = defaultdict(list)
    for record in ledger:
        for category, amount in record.key_boxes if record.skipped is None else ():
            if category in _DEDUCTION_PAPERS and amount:
                seen[category, amount].append(source_display_name(record.file))
    return [f"{category}: {', '.join(names)} show the same amount. Check that it is not one payment on two papers."
            for (category, _), names in seen.items() if len(names) > 1]


def _deduction_papers(ledger: list[LedgerRecord], sums: dict[str, float], result: dict,
                      tolerance: float, profile: dict, tax_law: dict) -> tuple[list[str], list[str]]:
    """Schedule A's inputs against the papers behind them: what must be fixed, and what a person should look at.

    More than the papers is too little tax. Gifts are only named: a small cash gift can rest on a bank record.
    """
    section = result.get("schedule_a")
    section = section if isinstance(section, dict) else {}
    inputs = section.get("inputs")
    inputs = inputs if isinstance(inputs, dict) else {}
    stops, notes = _schedule_a_stops(section, inputs, tolerance), _papers_with_one_amount(ledger)
    if not stops:
        stops, limits = _schedule_a_again(section, inputs, result, profile, tax_law, tolerance)
        notes += limits
    if inputs:
        above, below = _inputs_against_papers("Schedule A", "schedule_a", inputs, sums, tolerance)
        return stops + above, notes + below
    if not stops:
        notes += [f"{category} ({sums[category]:,.2f}): Schedule A was not worked with compute_schedule_a, so nothing "
                  "shows whether these papers give a larger deduction, federal or state." for category in _DEDUCTION_PAPERS if sums.get(category)]
    return stops, notes


def _inputs_against_papers(title: str, section: str, inputs: dict, sums: dict[str, float], tolerance: float) -> tuple[list[str], list[str]]:
    """What a worksheet of deductions was given, against the papers in the folder."""
    stops, notes = [], []
    for category, names in _DEDUCTION_PAPERS.items():
        papers, used = sums.get(category), _schedule_a_total(inputs, names)
        if used is None:
            stops.append(f"{category}: {section}.inputs holds a value that is not an amount.")
        elif used - (papers or 0) > tolerance:
            line = f"{category}: {title} uses {used:,.2f}, more than the papers show ({papers or 0:,.2f})."
            if category == "charitable_gifts":
                notes.append(f"{line} Check what the person keeps as proof of the rest.")
            else:
                stops.append(f"{line} Read the papers again. If a paper is missing, add it to documents/ and record it.")
        elif papers and papers - used > tolerance:
            notes.append(f"{category}: {title} uses {used:,.2f}, less than the papers show ({papers:,.2f}). Check that the "
                         "rest is not deductible here, or belongs to another form or person.")
    return stops, notes


def _california_deduction(sums: dict[str, float], result: dict, tolerance: float, profile: dict, tax_law: dict) -> tuple[list[str], list[str]]:
    """Form 540 line 18 against the worksheet behind it, worked again at the return's own income, and against the papers."""
    form, section = result.get("california_540") or {}, result.get("schedule_ca_itemized") or {}
    inputs, agi = section.get("inputs"), (result.get("form_1040") or {}).get("line_11_agi")
    method, state = form.get("ca_deduction_method"), tax_law.get("state") or {}
    if method not in ("itemized", "standard", "dependent_worksheet") or type(agi) not in (int, float) or not math.isfinite(agi):
        return [], []  # no Form 540, or none that the builder finishes
    again = "Work it again with compute_ca_itemized at the final income and record its whole output in schedule_ca_itemized."
    from agents.lib.projection import ProjectionError, _full_status_key
    try:
        status = _full_status_key(form.get("ca_filing_status"), "California return")
    except ProjectionError:
        return [], []  # the builder of Form 540 stops there
    key = {"mfs": "single", "qss": "mfj"}.get(status, status)
    standard, limit = ((state.get(name) or {}).get(key) for name in ("standard_deduction", "itemized_phaseout"))
    taken = _figure(form.get("ca_deduction") if method == "dependent_worksheet" else standard)
    if not isinstance(inputs, dict) or not inputs:
        papers = sum(sums.get(category) or 0 for category in _DEDUCTION_PAPERS)
        if method == "itemized":
            return [f"California itemizes, and schedule_ca_itemized.inputs is not recorded, so line 18 is compared with nothing. {again}"], []
        return [], [f"The papers show {papers:,.2f} of mortgage interest, property tax and gifts, and California takes its standard deduction of "
                    f"{taken:,.2f}. {again}"] if papers > taken else []
    meta = result.get("meta") or {}
    try:
        if inputs.get("tax_year") != (meta.get("tax_year") or profile.get("tax_year")) or inputs.get("married_filing_separately") is not (status == "mfs"):
            raise ValueError("it was worked for another tax year or filing status than the return's")
        if inputs.get("ca_standard_deduction") != standard or inputs.get("phaseout_threshold") != limit:
            raise ValueError("its standard deduction or its income limit is not the one of the tax-law file")
        at = inputs.get("agi_at_compute")  # it can lack the cents, and a worksheet of gifts from several years is bound to it
        out = rerun_ca_itemized(inputs, at if type(at) in (int, float) and abs(at - agi) <= tolerance else agi)
    except (ValueError, TypeError) as exc:
        said = f"schedule_ca_itemized.inputs: {redact(str(exc))}. {again}"
        return ([said], []) if method == "itemized" else ([], [said])
    # A spouse who files as head of household and does not itemize binds nobody. Every other spouse of a separate filer does.
    bound = status == "mfs" and (inputs.get("mfs_spouse_itemizes") is not False or inputs.get("mfs_spouse_is_a_separate_filer") is not False)
    if bound and out["use_itemized"] is not (method == "itemized"):
        return [f"california_540.ca_deduction_method is {method}, and the spouse's choice allows only the other one: both itemize or both "
                f"take the standard deduction. {again}"], []
    stops, notes = _inputs_against_papers("California's Schedule CA", "schedule_ca_itemized", inputs, sums, tolerance)
    if method != "itemized":
        better = out["itemized_total"] - taken
        if not bound and better > tolerance:
            notes.append(f"At the final income itemizing for California is {better:,.2f} better than its standard deduction. {again}")
        return [], notes
    by_hand = max(0, _figure(section.get("other_by_hand")))
    if by_hand:
        notes.append(f"California deducts {by_hand:,.2f} of casualty or gambling losses that were worked by hand. Nothing here checks them.")
    for name, recorded, right in (("schedule_ca_itemized.itemized_total", section.get("itemized_total"), out["itemized_total"]),
                                  ("california_540.ca_deduction", form.get("ca_deduction"), out["itemized_total"] + by_hand)):
        if abs(_figure(recorded) - right) > tolerance:
            stops.append(f"{name} ({_figure(recorded):,.2f}) is not the {right:,.2f} that its own inputs give at this income. {again}")
    return stops, notes


def _other_year(record: LedgerRecord, year: object) -> int | None:
    """The year that a form with no link to another record was left out for, None for a form of this return's year."""
    details = record.source_form or {}
    claimed = details.get("tax_year")
    linked = _LINKED & details.keys()
    return claimed if claimed != year and not linked else None


def _prints_only(record: LedgerRecord, sources: parse_utils.SourceText, claimed: int, year: object) -> bool:
    """The text names the claimed year outside an amount, and the return's year in no spelling: 2025, 20 25 or 12/31/25."""
    text = " ".join(sources.pages(record.file).values()) if _is_pdf(record) else ""
    own = re.search(rf"(?<![\d$.,]){claimed}(?!\d|[.,]\d)", text)
    ours = year is not None and re.search(rf"(?<!\d)20\s?{str(year)[2:]}(?!\d)|[/'’-]{str(year)[2:]}(?!\d)", text)
    return bool(own) and not ours


def unprinted_amounts(ledger: list[LedgerRecord], sources: parse_utils.SourceText,
                      year: object = None) -> tuple[list[str], list[str]]:
    """What must be read again, and what rests on something other than the document's text. `year` is the return's."""
    records = [record for record in ledger if (sources.workspace / record.file).is_file()]
    if any(Path(record.file).suffix.lower() in (".pdf", ".xlsx") for record in records) and (
            off_lock := parse_utils._off_lock_parsers()):
        return [f"No PDF or workbook could be read to check its amounts: {off_lock}. Restore the pinned tree: "
                "sh agents/lib/run.sh -m pip install -r requirements.txt"], []
    stops, notes = [], []
    subtracted = any(part < 0 for record in records for parts in (record.amount_parts or {}).values() for part in parts)
    everywhere = set().union(*(sources.amounts(record.file) for record in records)) if subtracted else set()
    everywhere |= {printed_cents(value) for record in records for category, value in record.key_boxes
                   if category in record.read_by_person}
    known = {record.doc_id for record in records}
    by_id, used = {record.doc_id: record for record in ledger}, Counter()
    for record in records:
        name, by_person = source_display_name(record.file), record.read_by_person
        readable = sources.readable(record.file)
        pages = _page_names(sources.pictures(record.file)) if readable and _is_pdf(record) else ""
        if record.skipped is not None:
            claimed = _other_year(record, year)
            if readable and claimed and not _prints_only(record, sources, claimed, year):
                photo = f" Its {pages} is a photo or a scan." if pages else ""
                if _READ_SKIPPED in by_person:
                    notes.append(f"{name}: skipped as a form for {claimed}; the person says it holds no amounts for this return.{photo}")
                else:
                    stops.append(f"{name}: {_YEAR_NOT_SHOWN.format(claimed=claimed, year=year or 'the year of the return')}.{photo}")
                continue
            if (readable and not pages) or _retained(record) in known:
                continue
            if _READ_SKIPPED in by_person:
                notes.append(f"{name}: skipped with no readable text{pages and ' on ' + pages}; the person says it holds "
                             "no amounts for this return.")
            else:
                stops.append(f"{name}: {_PICTURE_SKIPPED.format(pages=pages) if pages else _SKIPPED_SCAN}.")
            continue
        unprinted = _unprinted(record, sources.amounts(record.file), everywhere) if readable else _unseen(record)
        carried = _carried_over(record, unprinted, records, sources, everywhere) if readable else []
        unprinted = [item for item in unprinted if item not in carried]
        read = [item for item in unprinted if item in by_person]
        worked_out = [item for item in unprinted if item not in read and readable
                      and (item in _WORKED_OUT or record.foreign)]
        wrong = [item for item in unprinted if item not in read and item not in worked_out]
        if read:
            notes.append(f"{name}: read from the document by the person, not checked against its text: {', '.join(read)}.")
        if pages:
            notes.append(f"{name}: {pages} is a photo or a scan that was not read. Check that no amount on it is missing.")
        if carried:
            notes.append(f"{name}: printed only in the form that this one replaces: {', '.join(carried)}. Check that the "
                         "correction does not change them.")
        if worked_out:
            notes.append(f"{name}: worked out or converted, not printed in the document: {', '.join(worked_out)}.")
        if readable and not {_WITHHELD_W2, WITHHELD_1099} & set(wrong) and (problem := _other_box_as_withholding(record, sources)):
            stops.append(f"{name}: {problem}. Read the box for federal income tax withheld again. If the record is right, ask the person to read that box "
                         "from the document, then name it in read_by_person (record 0 for an empty box).")
        stops += [f"{name}: {problem}." for problem in _otherwise_on_paper(record, sources, year)]
        without_reason, taken = _taken_off_income(record, by_id, sources, used)
        stops += [f"{name}: {problem}." for problem in without_reason]
        notes += [f"{name}: {what}." for what in taken]
        if TAX_YEAR in by_person:
            notes.append(f"{name}: the person read the year of the form.")
        if wrong and readable:
            stops.append(f"{name}: the document does not print the recorded {', '.join(wrong)}. {_READ_AGAIN}.")
        elif wrong:
            stops.append(f"{name}: {_NO_TEXT.format(names=', '.join(wrong))}.")
    return stops, notes + _cited_amount_notes(records, sources)


def _cited_amount_notes(records: list[LedgerRecord], sources: parse_utils.SourceText) -> list[str]:
    files = {record.doc_id: record.file for record in records}
    notes = []
    for record in records:
        for sale in record.broker_sales or []:
            cited = [("a corrected basis", sale.get("basis_evidence") or {}, sale.get("corrected_basis"))]
            cited += [("an adjustment", row, row.get("amount")) for row in sale.get("other_adjustments") or []]
            for what, evidence, amount in cited:
                source = files.get(str(evidence.get("doc_id")))
                if source and printed_cents(_figure(amount)) not in sources.amounts(source):
                    notes.append(f"{source_display_name(source)}: does not print {what} recorded from it for "
                                 f"{source_display_name(record.file)}; check how it was worked out.")
    return list(dict.fromkeys(notes))


_NEGATIONS = {"NOT", "NO", "UNCHECKED", "UNMARKED", "UNTICKED", "BLANK", "EMPTY", "FALSE"}


def _marked(form_type: str, mark: str) -> bool:
    """`mark` is a word of the form type with no negation within three words of
    it: "VOID box not checked" and "VOID: no" are not marked, nor "uncorrected".
    A negation near both marks cancels both, so a form type read that way only
    refuses: binding it to one mark read "VOID box not checked, CORRECTED box
    checked" as VOID. The plain types "1095-A VOID" and "1095-A CORRECTED" are
    what the parse writes for a checked box."""
    words = _form_words(form_type)
    return any(word == mark and not _NEGATIONS & set(words[max(0, i - 3):i + 4])
               for i, word in enumerate(words))


def _same_policy(first: "LedgerRecord", second: "LedgerRecord", *, require_account: bool = True) -> bool:
    """Two forms for one policy: the same filer and payer, and the same covered
    year and `series_id` (the policy's lineage) recorded on both, and the same
    policy number's last four (`account_last4`) unless checking for ambiguous candidates."""
    a, b = first.source_form or {}, second.source_form or {}
    return (first.doc_id != second.doc_id and first.person == second.person
            and source_reconciliation._payer_identity(first.payer)
            == source_reconciliation._payer_identity(second.payer)
            and all(a.get(key) is not None and a.get(key) == b.get(key) for key in ("tax_year", "series_id"))
            and (_account_matches(first, second)
                 or not require_account and ("account_last4" not in a or "account_last4" not in b)))


_SKIP_UNPROVEN = (
    "a skipped Form 1095-A takes its advance payments out of line 25. Keep it in the sums unless "
    "both records have matching line 2 account_last4 and the ledger holds a VOID form and the one form it voids for the same policy, both skipped "
    "(same filer, payer, source_form.tax_year and series_id), or a CORRECTED Form 1095-A "
    "replaces it and its source_form.superseded_by names that record. A policy shared with "
    "another tax family needs Form 8962 Part IV, which this toolkit does not support")
_SKIP_AMBIGUOUS = (
    "a skipped Form 1095-A cannot show which form its VOID pair is: {count} records share one "
    "filer, payer, source_form.tax_year and series_id. Give each policy its own series_id, and "
    "record account_last4 (line 2's policy number) on every form, so a VOID form pairs with the "
    "one form it voids")


def _skip_word(record: "LedgerRecord") -> str:
    """The whole first word of a skip reason, when it is one of the two."""
    word = re.match(r"(void|superseded)\b", (record.skipped or "").strip(), re.I)
    return word.group(1).lower() if word else ""


def _void_partners(record: "LedgerRecord", records: "dict[str, LedgerRecord]") -> "list[LedgerRecord]":
    """Every Form 1095-A of the other kind (VOID against not) for this policy."""
    void = _marked(record.form_type, "VOID")
    return [other for other in records.values() if is_form_1095a(other)
            and _marked(other.form_type, "VOID") != void and _same_policy(record, other, require_account=False)]


def _form_1095a_skip_problem(record: "LedgerRecord", records: "dict[str, LedgerRecord]") -> str:
    """Why a skipped Form 1095-A is not proven, or "" when it is. The two skips
    the Form 8962 instructions allow, each with its proof.

    VOID: "you previously received a Form 1095-A for the policy shown in Part I
    that was sent in error ... Do not use the information on the Form 1095-A
    with the 'VOID' box checked or the previously received Form 1095-A." Every
    printed form carries the word VOID by its box, so the mark proves nothing
    alone. A VOID skip needs its ONE partner for the same policy, the form it
    voids beside the VOID form, paired one to one, and that partner skipped as
    void too: neither is used. A VOID form kept in the sums is no VOID form.

    Superseded: a live CORRECTED Form 1095-A named in
    `source_form.superseded_by`. Both records must carry matching policy
    number suffixes. `source_reconciliation` checks the rest of the disposition.

    Any other skip takes column C out of line 25, the way past the tie a
    shared policy's Part IV share would take."""
    word = _skip_word(record)
    if word == "void":
        partners = _void_partners(record, records)
        mirror = _void_partners(partners[0], records) if len(partners) == 1 else []
        if len(partners) > 1 or len(mirror) > 1:
            return _SKIP_AMBIGUOUS.format(count=1 + max(len(partners), len(mirror)))
        return ("" if partners and _account_matches(record, partners[0])
                and _skip_word(partners[0]) == "void" else _SKIP_UNPROVEN)
    if word == "superseded":
        retained = records.get((record.source_form or {}).get("superseded_by", ""))
        if (retained is not None and retained.skipped is None and is_form_1095a(retained)
                and _marked(retained.form_type, "CORRECTED") and _same_policy(record, retained)):
            return ""
    return _SKIP_UNPROVEN


def _account_matches(first: "LedgerRecord", second: "LedgerRecord") -> bool:
    a = (first.source_form or {}).get("account_last4")
    b = (second.source_form or {}).get("account_last4")
    return a is not None and a == b


def _is_w2c(form_type: str) -> bool:
    match = _w2_form(form_type)
    return match is not None and (match.group(1) is not None or "CORRECTED" in form_type.upper())


def _w2_box_status(status: object, boxes: dict, is_w2: bool, where: str) -> dict[str, str]:
    if status is None:
        return {}
    if not is_w2 or not isinstance(status, dict):
        raise TieOutError(f"{where}.w2_box_status requires a non-skipped W-2 record and an object")
    for box, value in status.items():
        if box not in _W2_BOXES or value not in ("blank", "unread"):
            raise TieOutError(f"{where}.w2_box_status accepts blank or unread for box 1 or 2")
        category, _ = _W2_BOXES[box]
        if category in boxes:
            raise TieOutError(f"{where}: W-2 box {box} has both an amount and a blank or unread status")
    return status


def load_ledger(raw: dict) -> "list[LedgerRecord]":
    """Validate the parse_ledger.json payload strictly — a malformed ledger
    must never look like a passing tie-out."""
    if not isinstance(raw, dict) or not isinstance(raw.get("records"), list):
        raise TieOutError("parse_ledger.json must be an object with a 'records' list")
    records = []
    seen_ids, seen_files = set(), set()
    for i, rec in enumerate(raw["records"]):
        where = f"records[{i}]"
        if not isinstance(rec, dict):
            raise TieOutError(f"{where} must be an object")
        doc_id = _require_str(rec.get("doc_id"), f"{where}.doc_id")
        if doc_id in seen_ids:
            raise TieOutError(
                f"duplicate doc_id {redact(repr(doc_id))} — records "
                f"must be unique")
        seen_ids.add(doc_id)
        raw_file = _require_str(rec.get("file"), f"{where}.file")
        try:
            file = canonical_source_path(raw_file)
        except ValueError as exc:
            raise TieOutError(f"{where}.file: {exc}") from None
        if file in seen_files:
            raise TieOutError(
                f"duplicate file {source_display_name(file)} — one physical document must have "
                "exactly ONE record; two records would double-count its "
                "amounts while still passing coverage."
            )
        seen_files.add(file)
        source_sha256 = rec.get("source_sha256")
        if source_sha256 is not None and (not isinstance(source_sha256, str)
                                          or not re.fullmatch("[0-9a-f]{64}", source_sha256)):
            raise TieOutError(f"{where}.source_sha256 must be a lowercase SHA-256 digest")
        skipped = rec.get("skipped")
        if skipped is not None and (not isinstance(skipped, str) or not skipped.strip()):
            raise TieOutError(f"{where}.skipped must be null or a non-empty reason")
        boxes = rec.get("key_boxes")
        if boxes is None:
            boxes = {}
        if not isinstance(boxes, dict):
            raise TieOutError(f"{where}.key_boxes must be an object")
        form_type = _require_str(rec.get("form_type"), f"{where}.form_type")
        w2_status = _w2_box_status(rec.get("w2_box_status"), boxes,
                                   skipped is None and _is_w2(form_type, boxes), where)
        if _is_w2c(form_type) and "blank" in w2_status.values():
            raise TieOutError(f"{where}: reconcile Form W-2c blanks with the original W-2")
        costs = rec.get("business_costs")
        activity_id = rec.get("business_activity_id")
        if activity_id is not None and not source_reconciliation._opaque_id(activity_id):
            raise TieOutError(f"{where}: invalid Schedule C activity reference")
        if costs is not None and (not isinstance(costs, dict) or not costs or skipped is not None
                                  or not all(isinstance(cost, dict) and source_reconciliation._opaque_id(
                                      cost.get("activity_id") or activity_id) for cost in costs.values())
                                  or not source_sha256 or rec.get("person") not in ("primary", "spouse")):
            raise TieOutError(f"{where}: Schedule C costs need an active source, owner and activity")
        expense_only = form_type == "Schedule C expenses" and costs is not None
        if skipped is None and not boxes and not w2_status and not expense_only:
            raise TieOutError(
                f"{where} ({redact(doc_id)}): a non-skipped record must carry "
                "key_boxes — "
                "an empty parse is either a skip (give the reason) or a bug."
            )
        if skipped is not None and boxes:
            raise TieOutError(
                f"{where} ({redact(doc_id)}): a SKIPPED record must not carry key_boxes "
                "— its amounts would earn coverage credit while vanishing from "
                "the sum checks (the exact intake-drop the gate exists to "
                "catch). Either it's a skip (no amounts) or a parse (no skip)."
            )
        validated = []
        for cat, amount in boxes.items():
            if cat not in _ALL_CATEGORIES:
                raise TieOutError(
                    f"{where}.key_boxes: unknown category {cat!r}. Valid: "
                    f"{sorted(_ALL_CATEGORIES)}. A typo here would silently "
                    "drop the amount from the tie-out sums."
                )
            v = _num(amount, f"{where}.key_boxes[{cat}]")
            if v < 0 and cat not in _SIGNED_CATEGORIES:
                raise TieOutError(
                    f"{where}.key_boxes[{cat}] cannot be negative ({v})")
            validated.append((cat, v))
        # A count of marked sales prices nothing: the Schedule D Tax Worksheet
        # reads their gain or loss, which is required beside the count.
        if dict(validated).get("collectibles_transactions", 0) > 0 and COLLECTIBLES_GAIN not in boxes:
            raise TieOutError(
                f"{where} ({redact(doc_id)}): collectibles_transactions counts 1099-B sales marked "
                f"collectibles, so record {COLLECTIBLES_GAIN}, their long-term gain or (loss) for "
                "Form 8949 Part II (0 when every marked sale was short-term).")
        validated.extend((_W2_BOXES[box][0], 0.0) for box, value in w2_status.items()
                         if value == "blank")
        person = rec.get("person") or "joint"
        if person not in ("primary", "spouse", "joint"):
            raise TieOutError(f"{where}.person must be primary/spouse/joint")
        try:
            source_form = source_reconciliation.validate_form(rec.get("source_form"), skipped is not None, form_type)
            business_receipts = source_reconciliation.validate_book(
                rec.get("business_receipts"), boxes, person, skipped is not None)
        except ValueError as exc:
            raise TieOutError(f"{where}: {exc}") from None
        foreign = rec.get("foreign", False)
        if not isinstance(foreign, bool):
            raise TieOutError(
                f"{where}.foreign must be a boolean, got {foreign!r} — a "
                "truthy string here would silently corrupt the FBAR "
                "set-difference")
        second_read = rec.get("second_read")
        if problem := _second_read_problem(second_read, rec.get("business_costs")):
            raise TieOutError(f"{where}.second_read {problem}")
        from agents.lib.tax_computations.federal.ira_basis import RETIREMENT_KINDS
        retirement_kind = rec.get("retirement_kind")
        if retirement_kind is not None and (not isinstance(retirement_kind, str)
                                            or retirement_kind not in RETIREMENT_KINDS):
            raise TieOutError(f"{where}.retirement_kind must be a recognized IRA/pension kind")
        other_states = _other_withholding_states(rec, boxes, where)
        other_localities = _other_withholding_localities(rec, boxes, where)
        government_benefits = None
        is_1099g = "1099G" in re.sub(r"[^a-zA-Z0-9]", "", str(rec.get("form_type", ""))).upper()
        if (skipped is None and (is_1099g or any(k in boxes for k in BENEFIT_CATEGORIES))) or "government_benefits" in rec:
            try:
                if skipped is not None:
                    raise ValueError("a skipped record cannot carry benefit amounts")
                government_benefits = validate_government_benefits(rec.get("government_benefits"), boxes)
            except ValueError as exc:
                raise TieOutError(f"{where}: {exc}") from None
        rental_source = None
        from agents.lib.tax_computations.federal.rentals import validate_rental_source, RENTAL_RENTS, RENTAL_EXPENSES, RENTAL_REPORTED
        if "rental_source" in rec or any(k in boxes for k in (RENTAL_RENTS, RENTAL_EXPENSES, RENTAL_REPORTED)):
            try:
                if skipped is not None:
                    raise ValueError("a skipped rental book cannot carry income/expense source facts")
                rental_source = validate_rental_source(rec.get("rental_source"), boxes)
            except ValueError as exc:
                raise TieOutError(f"{where}: {exc}") from None
        ca_investments = None
        misc_income = None
        form_letters = re.sub(r"[^a-zA-Z0-9]", "", str(rec.get("form_type", ""))).upper()
        # A title naming the MISC section ("1099-INT/MISC", "Consolidated 1099
        # (DIV, INT, MISC, B)") still owes its inventory, if only a zero one: an
        # unrecorded section would skip the box 2, 9, 10 and 15 refusals.
        type_words = re.sub(r"[^a-zA-Z0-9]", " ", str(rec.get("form_type", ""))).upper().split()
        is_misc = (source_reconciliation._base_form(str(rec.get("form_type", ""))) == "1099MISC"
                   or "1099MISC" in form_letters or "1099" in form_letters and "MISC" in type_words)
        if (skipped is None and (is_misc or MISC_OTHER in boxes)) or "misc_income" in rec:
            try:
                included_in = source_form.get("included_in") if source_reconciliation._base_form(form_type) == "1099MISC" else None
                misc_income = validate_misc_income(rec.get("misc_income"), boxes, skipped=skipped is not None,
                                                   included_in=included_in)
                if misc_income["box_1"] and (rental_source is None or rental_source["kind"] != "information_return"):
                    raise ValueError("1099-MISC box1 needs a reconciled rental information-return source, separate from complete property books")
            except ValueError as exc:
                raise TieOutError(f"{where}: {exc}") from None
        if "ca_investments" in rec:
            from agents.lib.tax_computations.state.ca import validate_ca_investments
            try:
                if skipped is not None:
                    raise ValueError("a skipped record cannot carry investment inputs")
                ca_investments = validate_ca_investments(rec["ca_investments"], boxes)
            except ValueError as exc:
                raise TieOutError(f"{where}: {exc}") from None
        try:
            _validate_broker_sales(rec.get("broker_sales"), rec.get("digital_proceeds", 0))
            amount_parts, read_by_person = _amount_fields(rec, boxes)
            _check_taken_off(rec.get("taken_off"), amount_parts)
            _check_form_facts(rec.get("form_facts"))
        except ValueError as exc:
            raise TieOutError(f"{where}: {exc}") from None
        w2g_income = None
        if (skipped is None and (is_w2g_form(rec.get("form_type")) or any(
                k in boxes for k in (GAMBLING_REPORTED, GAMBLING_WITHHOLDING)))) or "w2g_income" in rec:
            try:
                w2g_income = validate_w2g_income(rec.get("w2g_income"), boxes, skipped=skipped is not None)
            except ValueError as exc:
                raise TieOutError(f"{where}: {exc}") from None
        records.append(LedgerRecord(
            doc_id=doc_id, file=file,
            form_type=form_type,
            payer=_require_str(rec.get("payer"), f"{where}.payer"),
            person=person, key_boxes=tuple(validated), skipped=skipped,
            foreign=foreign, second_read=second_read, retirement_kind=retirement_kind,
            other_state_withholding_by_state=other_states,
            other_local_withholding_by_locality=other_localities, ca_investments=ca_investments,
            business_activity_id=rec.get("business_activity_id"), business_costs=rec.get("business_costs"),
            government_benefits=government_benefits, misc_income=misc_income, w2g_income=w2g_income,
            rental_source=rental_source, w2_box_status=w2_status, source_sha256=source_sha256,
            digital_proceeds=rec.get("digital_proceeds", 0),
            source_form=source_form, broker_sales=rec.get("broker_sales"), business_receipts=business_receipts,
            amount_parts=amount_parts, read_by_person=read_by_person, taken_off=rec.get("taken_off"),
            form_facts=rec.get("form_facts")))
    return records


def _expected_payer_name(entry, where: str) -> str:
    """Extract the institution name from an expected_sources entry — a plain
    string, or the object shapes /tax-rollover writes ('name' for
    employers/payers, 'institution' for foreign accounts)."""
    if isinstance(entry, str):
        if entry.strip():
            return entry.strip()
        raise TieOutError(f"{where} string entries must be non-empty")
    if isinstance(entry, dict):
        for key in ("name", "institution"):
            v = entry.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
        raise TieOutError(
            f"{where} object entries must carry a non-empty 'name' or "
            f"'institution', got {redact(repr(entry))} — an unnamed entry "
            "can never match a ledger payer and would false-alarm forever")
    raise TieOutError(
        f"{where} entries must be strings or objects, got "
        f"{redact(repr(entry))}")


def _payer_tokens(name: str) -> frozenset:
    return frozenset(
        t for t in "".join(
            ch if ch.isalnum() else " " for ch in name.casefold()).split()
        if t)


_EXPECTED_FORM_LABELS = {
    "w2_employers": "Form W-2", "interest_payers": "interest reporting",
    "dividend_payers": "dividend reporting", "brokerages": "brokerage reporting",
    "foreign_accounts": "foreign account statement",
}


def _has_expected_kind(record: LedgerRecord, kind: str) -> bool:
    boxes = dict(record.key_boxes)
    code = source_reconciliation.form_code(record.form_type)
    if kind == "w2_employers":
        return _is_w2(record.form_type, boxes)
    if kind == "interest_payers":
        return ("taxable_interest" in boxes or ("tax_exempt_interest" in boxes
                and ("exempt_interest_dividends" not in boxes or
                     boxes["tax_exempt_interest"] > boxes["exempt_interest_dividends"])))
    if kind == "dividend_payers":
        return bool(boxes.keys() & {"ordinary_dividends", "qualified_dividends", "capital_gain_distributions",
                                    "exempt_interest_dividends", "qbi_dividends"})
    if kind == "brokerages":
        return ("capital_proceeds" in boxes or "1099B" in code or "CONSOLIDATED" in code or "BROKERAGE" in code)
    return record.foreign


def missing_expected_forms(ledger: list[LedgerRecord], expected_sources: dict) -> list[tuple[str, str]]:
    """A4: expected payers (rolled over from the prior year by /tax-rollover)
    with no matching ledger payer — each is a document that existed last year
    and is absent this year (the CP2000 intake gap /tax-parse step 2.5 must
    resolve: closed account, or a missing document). Matching is a
    case/punctuation-insensitive TOKEN-SUBSET test in either direction, so
    "Fidelity" matches "Fidelity Brokerage Services LLC" but "Ally" does NOT
    match "Tally Corp" — a raw substring test would hide exactly the missing
    payer this function exists to surface. A renamed institution false-alarms
    (safe direction: one extra question) rather than false-matching."""
    if not isinstance(expected_sources, dict):
        raise TieOutError("expected_sources must be an object")
    missing = []
    for key, values in expected_sources.items():
        missing.extend(_missing_of_kind(ledger, key, values))
    return missing


def _missing_of_kind(ledger: list[LedgerRecord], key: str, values) -> list[tuple[str, str]]:
    """Each received form clears at most one expected entry of its kind.

    One 1099-INT used to clear every entry naming its bank, so a second
    account's missing form passed. Entries are matched to forms as a maximum
    matching, so the order of either list cannot leave one unmatched that
    another assignment would have cleared.
    """
    if key.startswith("_"):
        return []
    if not isinstance(values, list):
        raise TieOutError(f"expected_sources.{key} must be a list")
    if key not in _EXPECTED_FORM_LABELS:
        raise TieOutError("expected_sources contains an unrecognized source kind")
    received = [record for record in ledger if record.skipped is None and _has_expected_kind(record, key)]
    expected, candidates = [], []
    for v in values:
        # /tax-rollover writes OBJECT entries — {"name", "ein"} for
        # employers, {"name", "country_code"} for payers,
        # {"institution", "country_code", "account_last4"} for foreign
        # accounts. Plain strings are accepted for hand-maintained lists.
        name = _expected_payer_name(v, f"expected_sources.{key}")
        detail = v if isinstance(v, dict) else {}
        if detail.get("resolution") == "issuer_confirmed_no_form":
            continue
        if "resolution" in detail:
            raise TieOutError("expected-source resolution must be issuer_confirmed_no_form or absent")
        tokens = _payer_tokens(name)
        person = detail.get("person")
        last4 = detail.get("account_last4")
        if person is not None and person not in ("primary", "spouse", "joint"):
            raise TieOutError("expected-source person must be primary, spouse or joint")
        if last4 is not None and (not isinstance(last4, str) or not re.fullmatch(r"[0-9]{4}", last4)):
            raise TieOutError("expected-source account_last4 must contain four account digits")
        expected.append(name)
        candidates.append([
            index for index, record in enumerate(received)
            if tokens and (payer := _payer_tokens(record.payer)) and (tokens <= payer or payer <= tokens)
            and (person is None or record.person == person)
            and (last4 is None or last4 == (record.source_form or {}).get("account_last4"))])
    holder: dict[int, int] = {}

    def assign(entry: int, tried: set[int]) -> bool:
        for index in candidates[entry]:
            if index not in tried:
                tried.add(index)
                if index not in holder or assign(holder[index], tried):
                    holder[index] = entry
                    return True
        return False

    matched = {entry for entry in range(len(expected)) if assign(entry, set())}
    return [(_EXPECTED_FORM_LABELS[key], name) for entry, name in enumerate(expected) if entry not in matched]


def missing_expected_payers(ledger: list[LedgerRecord], expected_sources: dict) -> list[str]:
    """Compatibility view for the intake prompt."""
    return sorted({name for _, name in missing_expected_forms(ledger, expected_sources)})


def foreign_payers(ledger: "list[LedgerRecord]") -> "list[str]":
    """Sorted unique payers of foreign-institution records — the FBAR
    set-difference input (/tax-fbar step 1.6). Skipped records count too: a
    duplicate scan of a foreign bank's statement still evidences the account."""
    return sorted({r.payer for r in ledger if r.foreign})


def _category_target(result: dict, category: str):
    from agents.lib.projection import _section_computed
    from agents.lib.tax_computations.state.registry import BY_CODE, BY_SECTION, selected_ca_return, ca_section_key
    try:
        ca_form = selected_ca_return(result)
    except ValueError as exc:
        raise TieOutError(str(exc)) from None
    if ca_form == "540NR" and CATEGORY_TARGETS[category][0] == BY_CODE["CA"].section:
        return ca_section_key(ca_form), CATEGORY_TARGETS[category][1]
    row = BY_SECTION["new_york_it203"]
    from agents.lib.tax_computations.state.registry import selected_ny_return
    try:
        selected = selected_ny_return(result) == "IT203"
    except ValueError as exc:
        raise TieOutError(str(exc)) from None
    if selected:
        primary = BY_CODE["NY"]
        if _section_computed(result, primary.section, primary.evidence_fields):
            raise TieOutError("Both NY return variants are computed; select one return")
        if category == "state_withholding_ny":
            return row.section, ["line_62_state_withholding"]
        if category == "city_withholding_nyc":
            return row.section, ["line_63_city_withholding"]
        if category == "city_withholding_yonkers":
            return row.section, ["line_64_yonkers_withholding"]
    return CATEGORY_TARGETS[category]


def _digital_row_placement_checks(result: dict) -> list[str]:
    from agents.lib.crypto_importer import _SCHEDULE_D_TARGETS
    targets = {target[1]: target[0] for target in _SCHEDULE_D_TARGETS.values()}
    section = result.get('schedule_d')
    for part_key in ('part_i_short_term', 'part_ii_long_term'):
        part = section.get(part_key) if isinstance(section, dict) else None
        if isinstance(part, dict) and any(key.endswith(_DIGITAL_ASSET_ROW_SUFFIX) and (
                key not in targets or targets[key] != part_key or not isinstance(row, dict))
                for key, row in part.items()):
            return ['Unknown, misplaced or malformed Schedule D digital-asset row; rebuild from the routed import']
    return []


def _whole_cents(value) -> bool:
    try:
        return _is_figure(value) and round(value, 2) == value
    except OverflowError:
        return False


def _digital_broker_proceeds(name: str, row: dict) -> "tuple[float, str | None]":
    """A digital row's own broker figure, and why it cannot be trusted if it
    cannot. A problem is a missing result target, never a raise: a raise
    would read as a malformed ledger and hide every other finding."""
    value = row.get('broker_proceeds')
    if name in _NO_BROKER_FORM_DIGITAL_ROWS:
        if value not in (None, 0):
            return 0.0, 'A no-form digital-asset row cannot claim broker_proceeds'
        return 0.0, None
    active = any(row.get(field) not in (None, 0, '') for field in (
        'proceeds', 'cost', 'adjustment', 'gain', 'adjustment_code', 'source'))
    if value is None and not active:
        return 0.0, None  # untouched template scaffold
    if not _whole_cents(value):
        return 0.0, (f'{name}.broker_proceeds needs a finite non-negative whole-cent amount; '
                     'rebuild digital-asset rows from the reviewed import, never infer it from the legacy excess scalar')
    return float(value), None


def _digital_proceeds_checks(result: dict) -> "tuple[float, list[str]]":
    """Column (d) of the form-backed digital rows above their broker figures,
    and the problems that keep the capital-proceeds tie from trusting them.

    The tie itself sums each row's broker figure, so column (d) has to be
    held to the ledger here: its excess over those figures must be exactly the
    excess the import reported with reviewed evidence. A column (d) merged
    twice, or a broker figure that went stale, leaves a difference no import
    reported, and the equity rows can no longer be offset by a stale scalar.
    """
    problems, reported, broker = [], [], []
    for name, row in _digital_asset_rows(result):
        own_broker, problem = _digital_broker_proceeds(name, row)
        if problem:
            problems.append(problem)
        if name in _NO_BROKER_FORM_DIGITAL_ROWS:
            continue
        proceeds = row.get('proceeds', 0)
        if not _whole_cents(proceeds):
            problems.append('Digital-asset proceeds must be finite non-negative whole-cent amounts')
            continue
        reported.append(proceeds)
        broker.append(own_broker)
    try:
        difference = round(math.fsum(reported) - math.fsum(broker), 2)
    except OverflowError:
        return 0.0, problems + ['Digital-asset proceeds totals must remain finite']
    summary = result.get('crypto_summary')
    claimed = summary.get('reporting_proceeds_above_forms', 0) if isinstance(summary, dict) else 0
    # A hand-prepared row's column (d) is the preparer's, and the import that
    # left it out reported no excess for it: set the merged manual rows'
    # excess over their own broker figures aside before comparing.
    difference = round(difference - _manual_excess(result), 2)
    if problems:
        # A missing or malformed figure counted as 0 would add a second,
        # misleading "exceeds by" line beside the accurate one.
        return max(difference, 0.0), problems
    if difference < 0:
        problems.append('Digital-asset column (d) is below its broker proceeds; rebuild the reconciled rows')
    elif not _whole_cents(claimed):
        problems.append('crypto_summary.reporting_proceeds_above_forms must be a finite non-negative amount')
    elif difference != round(claimed, 2):
        problems.append(f'Digital-asset column (d) exceeds its rows\' broker_proceeds by {difference:,.2f}, '
                        f'but the import reported {claimed:,.2f} above its forms; rebuild the digital rows '
                        'and crypto_summary from one import')
    return max(difference, 0.0), problems


def _manual_excess(result: dict) -> float:
    pending = _manual_entries(result) or []
    keys = {(entry.get('account_id'), entry.get('txn_id')) for entry in pending}
    rows = [row for merged in _manual_rows_by_key(result.get('form_8949'), keys).values() for _, row in merged]
    return math.fsum(row['proceeds'] - row['broker_proceeds'] for row in rows
                     if _whole_cents(row.get('proceeds')) and _whole_cents(row.get('broker_proceeds')))


def _manual_disposals_on_the_return(result: dict) -> list[str]:
    """Each disposal the import left for manual preparation, merged as
    account-tagged Form 8949 rows with a box. Its broker form is normally in
    the ledger too, but this does not depend on the parse having kept it.

    The money columns are the preparer's; the term is the lot's. A row's box
    decides its Schedule D line, so the box must agree with the part the row
    sits in, and per term the rows' broker figures and FIFO basis must be
    what the import recorded: column (d) can tie while a short-term slice
    sits in Part II, and a $0-basis slice moves no basis between terms."""
    pending = _manual_entries(result)
    if pending is None:
        return ['crypto_summary.manual_disposals is malformed; re-run the import and copy it']
    keys = {(entry.get('account_id'), entry.get('txn_id')) for entry in pending}
    merged = _manual_rows_by_key(result.get('form_8949'), keys)
    problems = []
    for entry in pending:
        key = (entry.get('account_id'), entry.get('txn_id'))
        name = f'crypto disposal {key[0]}/{key[1]}'
        claimed, boxes = entry.get('broker_proceeds'), entry.get('boxes_by_term')
        terms = {field: entry.get(field) for field in ('broker_proceeds_by_term', 'fifo_cost_basis')}
        if not _whole_cents(claimed) or any(
                not isinstance(value, dict) or not all(_whole_cents(value.get(p)) for p in ('short', 'long'))
                for value in terms.values()) or not (
                isinstance(boxes, dict) and all(isinstance(boxes.get(p), list) for p in ('short', 'long'))):
            problems.append(f'crypto_summary.manual_disposals entry {key[0]}/{key[1]} is malformed or from an '
                            'older import; re-run the import and copy it')
            continue
        rows = merged.get(key)
        if rows is None:
            problems.append(f'{name} was left for manual preparation and is not on the return; merge each of '
                            'its fifo_rows as a Form 8949 row with its account_id, txn_id, box, broker_proceeds '
                            'and fifo_cost_basis')
            continue
        problems += _manual_rows_problems(name, rows, round(claimed * 100), terms, boxes)
    return problems


def _manual_entries(result: dict) -> "list | None":
    summary = result.get('crypto_summary')
    pending = summary.get('manual_disposals', []) if isinstance(summary, dict) else []
    if not isinstance(pending, list) or any(not isinstance(entry, dict) for entry in pending):
        return None
    return pending


def _manual_rows_by_key(form, keys) -> dict:
    """The boxed account rows of each pending manual disposal, each with the
    part it sits in."""
    merged: dict = {}
    for part in ('part_i_short_term', 'part_ii_long_term'):
        for row in ((form.get(part) or []) if isinstance(form, dict) else []):
            if not isinstance(row, dict) or row.get('box') is None:
                continue
            key = (row.get('account_id'), row.get('txn_id'))
            if key in keys:
                merged.setdefault(key, []).append((part, row))
    return merged


def _manual_rows_problems(name: str, rows: list, claimed: int, terms: dict, boxes: dict) -> list[str]:
    def cents(value):
        return round(value * 100) if _whole_cents(value) else 0
    # A row's box decides its Schedule D line and its Form 8949 checkbox: it
    # must be one the form type gives the term of the part the row sits in.
    if any(row['box'] not in boxes['short' if part == 'part_i_short_term' else 'long'] for part, row in rows):
        return [f'{name} has a merged row whose box is not one its form type gives the part it sits in '
                f"(Part I {', '.join(boxes['short'])}, Part II {', '.join(boxes['long'])}); give each slice the "
                'box of the part its holding period puts it in']
    broker = sum(cents(row.get('broker_proceeds')) for _, row in rows)
    if broker != claimed:
        # Every slice of it, once: the rows' broker figures must add to the
        # forms' proceeds the import recorded.
        return [f'{name} is ' + ('only partly' if broker < claimed else 'more than once')
                + f' on the return: its merged rows\' broker_proceeds add to {broker / 100:,.2f}, '
                f'not the {claimed / 100:,.2f} its forms report']
    if any(not _whole_cents(row.get('fifo_cost_basis')) for _, row in rows):
        return [f'{name} has a merged row without its fifo_cost_basis; copy each slice\'s from its fifo_rows']
    for field in ('broker_proceeds_by_term', 'fifo_cost_basis'):
        recorded = terms[field]
        found = {period: sum(cents(row.get(field.removesuffix('_by_term'))) for part, row in rows
                             if part == ('part_i_short_term' if period == 'short' else 'part_ii_long_term'))
                 for period in ('short', 'long')}
        if any(found[period] != round(recorded[period] * 100) for period in ('short', 'long')):
            return [f'{name} is on the return in other holding periods than its lots: its merged rows\' '
                    f"{field.removesuffix('_by_term')} must be {recorded['short']:,.2f} in Part I and "
                    f"{recorded['long']:,.2f} in Part II; keep each FIFO slice in its own term's part"]
    return []


def _digital_rows_match_form_8949(result: dict) -> list[str]:
    """Each Schedule D digital row against the sum, by box, of the result's
    own routed Form 8949 account rows, in cents.

    The capital-proceeds checks are totals, so moving column (d) and gain from
    a short-term row to a long-term one, swapping the rows, or merging a $0
    loss twice changes the return while every total holds. The importer
    builds each box from those same rows, so a merge that kept them is exact.
    Applies only where account rows were merged; a result holding Schedule D
    figures alone keeps the totals' checks.
    """
    from agents.lib.crypto_importer import _SCHEDULE_D_TARGETS
    form = result.get('form_8949')
    rows = [row for part in ('part_i_short_term', 'part_ii_long_term')
            for row in ((form.get(part) or []) if isinstance(form, dict) else [])
            if isinstance(row, dict) and 'account_id' in row]
    if not rows:
        return []
    fields = (('proceeds', 'proceeds'), ('cost', 'cost_basis'), ('adjustment', 'adjustment'), ('gain', 'gain_loss'))

    def cents(value):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError
        return round(value * 100)

    wanted: dict = {}
    try:
        for row in rows:
            if row.get('box') is None:
                continue  # unrouted: the reporting gate already refuses it
            part, target, _ = _SCHEDULE_D_TARGETS[row['box']]
            entry = wanted.setdefault((part, target), {'broker_proceeds': None, **dict.fromkeys(dict(fields), 0)})
            for field, source in fields:
                entry[field] += cents(row.get(source, 0))
            if row.get('broker_proceeds') is not None:
                entry['broker_proceeds'] = (entry['broker_proceeds'] or 0) + cents(row['broker_proceeds'])
        problems = []
        schedule = result.get('schedule_d') if isinstance(result.get('schedule_d'), dict) else {}
        actual = {(part, name): row for part in ('part_i_short_term', 'part_ii_long_term')
                  for name, row in (schedule.get(part) or {}).items()
                  if name.endswith(_DIGITAL_ASSET_ROW_SUFFIX) and isinstance(row, dict)}
        for key in sorted(set(wanted) | set(actual)):
            want = wanted.get(key, {'broker_proceeds': None, **dict.fromkeys(dict(fields), 0)})
            row = actual.get(key, {})
            got = {field: cents(row.get(field) or 0) for field, _ in fields}
            broker = row.get('broker_proceeds')
            matches = got == {field: want[field] for field, _ in fields} and (
                broker in (None, 0) if want['broker_proceeds'] is None
                else broker is not None and cents(broker) == want['broker_proceeds'])
            if not matches:
                problems.append(f'Schedule D {key[1]} disagrees with the sum of its routed Form 8949 digital rows; '
                                'rebuild both from one import')
        return problems
    except (KeyError, ValueError, TypeError, OverflowError):
        return ['Form 8949 digital rows or their Schedule D rows are malformed; rebuild both from one import']


# Digital-asset sales keep Schedule D rows of their own beside the 1099-B rows
# (`line_1b_digital_assets` ... `line_10_digital_assets`). Line 3 and line 10
# pair Box C/F with I/L: sales no broker form reports.
_DIGITAL_ASSET_ROW_SUFFIX = "_digital_assets"
_NO_BROKER_FORM_DIGITAL_ROWS = frozenset({"line_3_digital_assets", "line_10_digital_assets"})


def _digital_asset_rows(result: dict) -> "list[tuple[str, dict]]":
    section = result.get("schedule_d")
    rows = []
    for part_key in ("part_i_short_term", "part_ii_long_term"):
        part = section.get(part_key) if isinstance(section, dict) else None
        if isinstance(part, dict):
            rows += [(key, row) for key, row in part.items()
                     if key.endswith(_DIGITAL_ASSET_ROW_SUFFIX) and isinstance(row, dict)]
    return rows


_BROKER_LINES = {
    "A": ("part_i_short_term", "line_1b_1099b_box_a"),
    "B": ("part_i_short_term", "line_2_1099b_box_b"),
    "D": ("part_ii_long_term", "line_8b_1099b_box_d"),
    "E": ("part_ii_long_term", "line_9_1099b_box_e"),
}
_DIRECT_LINES = {"A": "line_1a_1099b_box_a", "D": "line_8a_1099b_box_d"}


_EVIDENCE_KEYS = {"doc_id", "sha256", "reference"}
_SALE_REQUIRED = {"broker_account", "sale_id", "box", "direct", "proceeds", "reported_basis"}
_SALE_KEYS = _SALE_REQUIRED | {"corrected_basis", "basis_evidence", "employer_stock", "wash_sale", "other_adjustments"}
# Form 8949 column (f) codes a review can add. B and W come from the lot's own fields.
_REVIEWED_CODES = frozenset("CDEHLMNOPQRSTXYZ")


class _SaleProblem(ValueError):
    """Why the lots do not reconcile, in words that carry no amount or name."""


def _validate_broker_sales(sales, digital) -> None:
    """Refuse a misspelt field where it is written: a wash sale under another name
    would otherwise read as none, and the return would take the whole loss."""
    if type(digital) not in (int, float) or not math.isfinite(digital) or digital < 0:
        raise ValueError("digital_proceeds must be a finite nonnegative amount")
    if sales is None:
        return
    if not isinstance(sales, list) or not sales or not all(isinstance(sale, dict) for sale in sales):
        raise ValueError("broker_sales must be a non-empty list of sales")
    for number, sale in enumerate(sales, 1):
        if not _SALE_REQUIRED <= sale.keys() <= _SALE_KEYS:
            raise ValueError(f"broker_sales entry {number} needs exactly {sorted(_SALE_REQUIRED)}, and may add "
                             f"{sorted(_SALE_KEYS - _SALE_REQUIRED)}")
        others = sale.get("other_adjustments", [])
        if not isinstance(others, list) or ("other_adjustments" in sale and not others):
            raise ValueError(f"broker_sales entry {number}: other_adjustments must be a non-empty list")
        for name, proof, keys in [("basis_evidence", sale.get("basis_evidence"), _EVIDENCE_KEYS)][:"basis_evidence" in sale] + [
                ("other_adjustments", other, _EVIDENCE_KEYS | {"code", "amount"}) for other in others]:
            if not isinstance(proof, dict) or proof.keys() != keys:
                raise ValueError(f"broker_sales entry {number}: {name} needs exactly {sorted(keys)}")
        if ("corrected_basis" in sale) != ("basis_evidence" in sale):
            raise ValueError(f"broker_sales entry {number}: a corrected basis and its evidence go together")


def _check_form_facts(facts: object) -> None:
    if facts is None:
        return
    if not isinstance(facts, dict) or facts.keys() - {"retirement_plan", "distribution_code", "own_money"} or not isinstance(facts.get("retirement_plan", False), bool) or (
            not isinstance(facts.get("distribution_code", ""), str)) or type(facts.get("own_money", 0)) not in (int, float) or not 0 <= facts.get("own_money", 0) < _NO_SUCH_AMOUNT:
        raise ValueError("form_facts come from the boxes of the record. Build the ledger again with parse_records --build-ledger")


def _check_taken_off(taken_off: object, parts: dict[str, list[float]]) -> None:
    """The form of taken_off, refused where it is written: a row for a negative part, its reason, and one proof."""
    if taken_off is None:
        return
    if not isinstance(taken_off, dict):
        raise ValueError("taken_off must be an object of lists")
    for category, rows in taken_off.items():
        if category not in _ALL_CATEGORIES or category in _LESS_IS_NOT_LESS_TAX - _DAYS_TO_HOLD.keys():
            raise ValueError("taken_off may only name a category of income. A deduction or tax withheld needs no row")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("taken_off needs a list of rows for each category")
        reasons = {COUNTED_IN, *_TAKEN_OFF_REASONS.get(category, ())}
        for row in rows:
            if row.keys() not in ({"amount", "reason", "doc_id"}, {"amount", "reason", CONFIRMED}) and not (
                    row.keys() == {"amount", "reason", "doc_id", CONFIRMED} and row["reason"] == COUNTED_IN):
                raise ValueError(f"each row of taken_off needs amount, reason, and either doc_id or {CONFIRMED}")
            if not isinstance(row["reason"], str) or row["reason"] not in reasons:
                raise ValueError(f"the reason in taken_off for {category} must be one of {', '.join(sorted(reasons))}")
            if CONFIRMED in row and (row[CONFIRMED] is not True or row["reason"] == COUNTED_IN and "doc_id" not in row):
                raise ValueError(f"{CONFIRMED} in taken_off is true, or it is left out. {COUNTED_IN} needs the doc_id of the other document too")
            if "doc_id" in row and not isinstance(row["doc_id"], str):
                raise ValueError("doc_id in taken_off must be a string")
            if type(row["amount"]) not in (int, float) or not 0 < row["amount"] < _NO_SUCH_AMOUNT:
                raise ValueError("amount in taken_off must be more than zero, and an amount of money")
        listed = Counter(printed_cents(part) for part in parts.get(category, []) if -_NO_SUCH_AMOUNT < part < 0)
        if Counter(printed_cents(row["amount"]) for row in rows) - listed:
            raise ValueError("each row of taken_off needs the same amount, with a minus, in amount_parts")


def _amount_fields(record: dict, boxes: dict) -> tuple[dict[str, list[float]], tuple[str, ...]]:
    """amount_parts and read_by_person of one record, refused where it is written."""
    known = {**boxes, **{reference: cost.get("amount") for reference, cost in (record.get("business_costs") or {}).items()}}
    parts = record.get("amount_parts", {})
    if not isinstance(parts, dict):
        raise ValueError("amount_parts must be an object of lists")
    for name, amounts in parts.items():
        if name not in known:
            raise ValueError("amount_parts may only name a category in key_boxes or a business cost")
        if not isinstance(amounts, list) or len(amounts) < 2:
            raise ValueError("amount_parts needs at least two printed amounts for each sum")
        if not all(type(amount) in (int, float) and math.isfinite(amount) for amount in amounts):
            raise ValueError("amount_parts must be finite numbers")
        if round(sum(amounts) * 100) != round(_figure(known[name]) * 100):
            raise ValueError("amount_parts must add up to the recorded amount")
    names = record.get("read_by_person", [])
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError("read_by_person must be a list of names")
    blank_boxes = {_W2_STATUS_BOXES.get(box) for box, status in (record.get("w2_box_status") or {}).items() if status == "blank"}
    skipped = record.get("skipped") is not None
    if skipped != (_READ_SKIPPED in names) and names:
        raise ValueError('read_by_person is ["skipped"] on a skipped record and nowhere else')
    if not skipped and any(name not in known and name not in blank_boxes and name != TAX_YEAR
                           and not (name == _READ_LOTS and record.get(_READ_LOTS)) for name in names):
        raise ValueError("read_by_person may only name a category in key_boxes, a business cost, broker_sales or tax_year")
    return parts, tuple(names)


def _sale_cents(value) -> int:
    if type(value) not in (int, float) or not math.isfinite(value) or round(value, 2) != value:
        raise ValueError
    return round(value * 100)


def _as_printed(recorded: int, *exact: int) -> bool:
    """Whether a Schedule D figure is one of these, or the whole dollar it rounds to."""
    return any(recorded == figure or (recorded % 100 == 0 and abs(recorded - figure) <= 50) for figure in exact)


def _sale_columns(row: dict) -> tuple[int, ...]:
    return tuple(_sale_cents(row[key]) for key in ("proceeds", "cost", "adjustment", "gain"))


def _broker_sales(ledger: list[LedgerRecord], result: dict) -> None:
    """Compare source lots to the actual filing rows, then foot each line independently."""
    schedule = result.get("schedule_d") or {}
    form = result.get("form_8949") or {}
    # A replaced supplement supports nothing: the lots that cite it reopen.
    evidence = {r.doc_id: r.source_sha256 for r in ledger if r.source_sha256
                and not {"superseded_by", "duplicate_of"} & (r.source_form or {}).keys()}
    expected: dict[tuple, tuple] = {}
    totals: dict[str, list[int]] = {}
    corrections: set[tuple] = set()
    digital = 0
    employer = 0

    def supported(proof):
        token = (proof["sha256"], proof["reference"])
        if (not isinstance(token[1], str) or not token[1].strip() or token in corrections
                or evidence.get(proof["doc_id"]) != token[0] or not token[0]):
            raise _SaleProblem("a correction needs its own reference in a current ledger document")
        corrections.add(token)

    for record in ledger:
        sales = record.broker_sales
        proceeds = dict(record.key_boxes).get("capital_proceeds")
        if sales is None:
            kind = re.sub("[^A-Z0-9]", "", record.form_type.upper())
            # A 1099-DA of its own goes through the digital import whole.
            only_digital = "1099DA" in kind and not any(s in kind for s in ("1099B", "CONSOLIDATED", "BROKERAGE"))
            if proceeds is not None and (not only_digital or record.digital_proceeds):
                if _sale_cents(proceeds) != _sale_cents(record.digital_proceeds):
                    raise _SaleProblem("a statement (Form 1099-B, 1099-K or another) has capital_proceeds "
                                       "and no broker_sales list")
                digital += _sale_cents(proceeds)
            elif record.digital_proceeds:
                raise _SaleProblem("digital proceeds need the statement's capital_proceeds")
            continue
        if not isinstance(sales, list) or not sales or not record.source_sha256 or record.skipped:
            raise _SaleProblem("a statement with lots needs its digest and cannot be skipped")
        subtotal = _sale_cents(record.digital_proceeds)
        digital += subtotal
        if subtotal < 0:
            raise ValueError
        for sale in sales:
            account, lot, box = sale["broker_account"], sale["sale_id"], sale["box"]
            if not all(isinstance(s, str) and s.strip() for s in (account, lot)):
                raise ValueError
            key = (account, lot)
            part, line = _BROKER_LINES[box]
            direct = sale["direct"]
            if type(direct) is not bool or key in expected:
                raise _SaleProblem("a lot is listed twice, or its `direct` answer is missing")
            p = _sale_cents(sale["proceeds"])
            basis = sale["reported_basis"]
            cost = _sale_cents(basis) if basis is not None else None
            if cost is not None and cost < 0:
                raise ValueError
            stock = sale.get("employer_stock", False)
            if type(stock) is not bool or (stock and "corrected_basis" not in sale):
                raise ValueError
            wash = _sale_cents(sale.get("wash_sale", 0))
            code = ""
            adjustment = 0
            increase = 0
            if "corrected_basis" in sale:
                corrected = _sale_cents(sale["corrected_basis"])
                if corrected < 0:
                    raise ValueError
                supported(sale["basis_evidence"])
                if box in _DIRECT_LINES and cost is None:
                    raise _SaleProblem("a Box A or D lot needs the basis the broker reported")
                if stock:
                    # A noncovered lot can print no basis: the increase is all of it.
                    increase = corrected - (cost or 0)
                    if increase <= 0:
                        raise _SaleProblem("an employer stock correction must raise the basis")
                    employer += increase
                if box in _DIRECT_LINES:
                    adjustment = cost - corrected
                else:
                    cost = corrected
                code = "B" if basis is not None else ""
            # Box 1d prints a loss on an option or a forward in parentheses.
            if cost is None or min(cost, wash) < 0:
                raise _SaleProblem("a lot has no basis, or a negative basis or wash sale")
            for other in sale.get("other_adjustments", []):
                if other["code"] not in _REVIEWED_CODES or other["code"] in code:
                    raise _SaleProblem("another adjustment needs one Form 8949 code of its own, other than B or W")
                supported(other)
                code += other["code"]
                adjustment += _sale_cents(other["amount"])
            if wash:
                # Form 8949 code W can disallow at most the corrected lot loss.
                if wash > cost - adjustment - p:
                    raise _SaleProblem("a wash sale is larger than the loss on its lot")
                code += "W"
                adjustment += wash
            code = "".join(sorted(code))
            if direct:
                if code or "corrected_basis" in sale:
                    raise _SaleProblem("a sale with a correction or a code goes on Form 8949, not line 1a or 8a")
                line = _DIRECT_LINES[box]
            columns = (p, cost, adjustment, p - cost + adjustment)
            subtotal += p
            expected[key] = (part, line, box, code, columns, stock, increase)
            values = totals.setdefault(line, [0] * 4)
            for index, amount in enumerate(columns):
                values[index] += amount
        if subtotal != _sale_cents(proceeds):
            raise _SaleProblem("the lots do not add up to the statement's capital_proceeds")

    def match(row, part, line):
        key = (row.get("broker_account"), row.get("sale_id"))
        stock = row.get("employer_stock", False)
        if type(stock) is not bool or expected.pop(key, None) != (
                part, line, row["box"], row.get("adjustment_code") or "", _sale_columns(row), stock,
                _sale_cents(row.get("employer_basis_increase", 0))):
            raise _SaleProblem("a filing row differs from its source lot")

    for part, net, extra in (
        ("part_i_short_term", "line_7_net_short_term",
         ("line_4_other_forms", "line_5_k1", "line_6_prior_year_carryover")),
        ("part_ii_long_term", "line_15_net_long_term",
         ("line_11_1099b", "line_12_not_reported", "line_13_cap_gain_dist", "line_14_prior_year_carryover")),
    ):
        for row in form.get(part) or []:
            if "broker_account" in row or ("account_id" not in row and row.get("box") in _BROKER_LINES):
                match(row, part, _BROKER_LINES[row["box"]][1])
            elif "account_id" not in row and row.get("box") not in ("C", "F"):
                raise _SaleProblem("a Form 8949 row names no lot, digital account or box")
        section = schedule.get(part) or {}
        lines = {line for box, (name, line) in _BROKER_LINES.items() if name == part}
        lines.update(line for box, line in _DIRECT_LINES.items() if _BROKER_LINES[box][0] == part)
        for line in lines:
            detail = section.get(line, {})
            for row in detail.get("sales", []):
                if line not in _DIRECT_LINES.values():
                    raise ValueError
                match(row, part, line)
            if line in totals or any(detail.get(k) for k in ("proceeds", "cost", "adjustment", "gain")):
                shown = _sale_columns(detail)
                foot = shown[0] - shown[1] + shown[2]
                if (line not in totals or not all(map(_as_printed, shown[:3], totals[line]))
                        or not _as_printed(shown[3], totals[line][3], foot)):
                    raise _SaleProblem("a Schedule D line differs from the sum of its lots")
        if totals and section:
            for name, values in section.items():
                if isinstance(values, dict) and name not in lines and name not in (
                        "line_1c_1099b_box_c", "line_10_1099b_box_f") and not name.endswith(_DIGITAL_ASSET_ROW_SUFFIX):
                    raise ValueError
            gains = {name: _sale_cents(row["gain"]) for name, row in section.items() if isinstance(row, dict)}
            other_lines = sum(_sale_cents(section.get(k) or 0) for k in extra)
            exact = sum(totals[name][3] if name in totals else gain for name, gain in gains.items())
            if not _as_printed(_sale_cents(section[net]), sum(gains.values()) + other_lines, exact + other_lines):
                raise _SaleProblem("a Schedule D net differs from the sum of its lines")
    if digital:
        routed = sum(_sale_cents(row.get("broker_proceeds") or 0)
                     for part in ("part_i_short_term", "part_ii_long_term")
                     for name, row in (schedule.get(part) or {}).items() if name.endswith(_DIGITAL_ASSET_ROW_SUFFIX))
        if routed < digital:
            raise _SaleProblem("digital proceeds are not all on the digital asset rows")
    if expected:
        raise _SaleProblem("a source lot has no filing row")
    if (totals and employer != sum(
            _sale_cents(dict(r.key_boxes).get("employer_stock_basis_adjustment", 0)) for r in ledger)):
        raise _SaleProblem("the employer stock increases differ from employer_stock_basis_adjustment")


def _form_backed_sales(result: dict) -> bool:
    """Whether any Schedule D row a broker form backs is in use: a 1099-B row
    outside Box C/F with a figure, or a digital row carrying its broker figure
    (an explicit zero included). These are the rows the capital_proceeds tie
    reads, and that tie runs only for a ledgered category."""
    section = result.get("schedule_d")
    for part_key in ("part_i_short_term", "part_ii_long_term"):
        part = section.get(part_key) if isinstance(section, dict) else None
        for key, row in part.items() if isinstance(part, dict) else ():
            if (not isinstance(row, dict) or "box_c" in key or "box_f" in key
                    or key in _NO_BROKER_FORM_DIGITAL_ROWS):
                continue
            if key.endswith(_DIGITAL_ASSET_ROW_SUFFIX):
                if row.get("broker_proceeds") is not None:
                    return True
            elif any(row.get(field) not in (None, 0) for field in ("proceeds", "cost", "adjustment", "gain")):
                return True
    return False


def _crypto_csv_source_checks(ledger: list[LedgerRecord], source: object) -> list[str]:
    records = [
        record for record in ledger
        if source_reconciliation.form_code(record.form_type) == "CRYPTOCSV"
        and not (record.skipped or "").strip().lower().startswith("pending")
        and not {"duplicate_of", "superseded_by", "included_in"} & (record.source_form or {}).keys()
    ]
    if not records and (not isinstance(source, dict)
                        or not {"source_sha256", "csv_source_digests"} & source.keys()):
        return []
    from agents.lib.crypto_importer import CryptoImportError, crypto_csv_source_digests

    try:
        digests = crypto_csv_source_digests(source)
    except CryptoImportError as exc:
        return [str(exc)]
    expected = sorted(record.source_sha256 for record in records if record.source_sha256)
    if len(expected) != len(records) or sorted(digests) != expected:
        return ["Crypto CSV source digests in crypto_transactions.json disagree with the parse ledger. "
                "Re-import the affected exports and rebuild the ledger from the same snapshots."]
    return []


# What the return keeps from an import. A missing key counts as zero, false or empty.
_IMPORT_FIGURES = ("disposals", "realized_capital_gain", "ordinary_income", "needs_basis_count", "complete", "unresolved_inputs",
                   "reporting_complete", "reporting_unresolved", "reporting_proceeds_above_forms", "manual_disposals")
_ROW_FACTS = ("account_id", "txn_id", "date_acquired", "date_sold", "box")
_ROW_MONEY = ("proceeds", "cost_basis", "adjustment", "gain_loss")
_IMPORT_AGAIN = "Run /tax-parse-crypto again and replace the crypto rows, crypto_summary and the income on the return"


def _crypto_import_checks(result: dict, source: object, profile: "dict | None") -> list[str]:
    """Hold the return to the transactions it came from.

    The receipt noticed a corrected transaction, and a new run of the gates then certified the old figures: a reward of
    35,000 stood as 15,000, and a new sale stood on no form. `_crypto_option_checks` compares more, and only for options.
    `source` is None where a caller has no workspace, and empty where the workspace has no file."""
    from collections import Counter
    from agents.lib.crypto_importer import CryptoImportError, build_crypto_import
    if isinstance(source, list):  # the importer takes a bare list too
        source = {"transactions": source}
    if not isinstance(source, dict):
        return []
    picked = source.get("specific_identification") is True
    if picked and ((profile or {}).get("flags") or {}).get("has_crypto_specific_identification") is False:
        return ["crypto_transactions.json says that the person picks the lots (specific_identification), and the profile says no. Ask, and correct the wrong one"]
    raw = result.get("crypto_summary")
    summary = raw if isinstance(raw, dict) else {}
    transactions = source.get("transactions")
    if not transactions:
        return ["crypto_transactions.json has no transactions, and the return has crypto sales or income. Put the file of the import back"
                ] if summary.get("disposals") or summary.get("ordinary_income") else []
    year = (result.get("meta") or {}).get("tax_year") or (profile or {}).get("tax_year")
    try:
        by_account = summary.get("basis_mode") == "account_fifo" or any("account_id" in row for row in transactions)
        built = build_crypto_import(transactions, tax_year=year, specific_identification=source.get("specific_identification"),
                                    account_aware=True if by_account else None, transfer_links=source.get("transfer_links"),
                                    broker_reporting=source.get("broker_reporting"))
        problems = []
        # Without accounts the basis depends on how the lots were pooled, which the file does not say.
        fresh = {key: built["crypto_summary"][key] for key in (_IMPORT_FIGURES if by_account else ("disposals", "ordinary_income"))
                 if key in built["crypto_summary"]}
        changed = [key for key, value in fresh.items() if summary.get(key, type(value)()) != value]
        if changed:
            problems.append(f"crypto_summary disagrees with crypto_transactions.json in {', '.join(changed)}. {_IMPORT_AGAIN}")
        by_hand = {(row.get("account_id"), row.get("txn_id")) for row in built["crypto_summary"].get("manual_disposals") or []}

        def rows(form: dict, part: str) -> Counter:
            return Counter((*(row.get(key) for key in _ROW_FACTS), *(round(float(row.get(key) or 0) * 100) for key in _ROW_MONEY))
                           for row in form.get(part) or [] if isinstance(row, dict) and "account_id" in row
                           and (row["account_id"], row.get("txn_id")) not in by_hand)

        form = result.get("form_8949") or {}
        if by_account and any(rows(form, part) != rows(built["form_8949"], part) for part in ("part_i_short_term", "part_ii_long_term")):
            problems.append(f"the crypto rows of Form 8949 are not the sales in crypto_transactions.json. {_IMPORT_AGAIN}")
        if built["digital_asset_question"] == "Yes" and (result.get("form_1040") or {}).get("digital_asset_question") != "Yes":
            problems.append("form_1040.digital_asset_question must be Yes: crypto_transactions.json has a sale or income of this year")
        return problems + source_reconciliation.crypto_income_problems(result, built["ordinary_income"]["total"])
    except (CryptoImportError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        if picked and isinstance(exc, CryptoImportError):
            return []  # sales from picked lots are prepared outside this engine, which refuses them
        return [f"crypto_transactions.json cannot be compared with the return: {redact(exc)}"]


def _crypto_option_checks(result, source, answer, profile=None):
    """An acknowledgement is not evidence that option premiums were priced.

    Rebuild the normalized source, then compare actual Form 8949 and Schedule D
    dollars. A copied completeness flag or a current workpaper over stale gains
    cannot pass. These are cent figures, never subject to the ledger tolerance.
    """
    summary = result.get('crypto_summary') or {}
    summary = summary if isinstance(summary, dict) else {}
    broker = source.get('broker_reporting') if isinstance(source, dict) else None
    review_present = ('option_exercise_review' in summary or
                      isinstance(broker, dict) and 'option_exercise_review' in broker)
    if answer is not True and not review_present:
        return []
    if (not isinstance(source, dict) or not isinstance(broker, dict)
            or not isinstance(broker.get('option_exercise_review'), dict)):
        if answer is not True:
            return ['crypto option review contradicts flags.has_digital_asset_option_exercise; reconfirm the answer']
        return ['crypto option exercises require reviewed premium source events in crypto_transactions.json; acknowledgement alone cannot price them']
    from collections import Counter
    from agents.lib.crypto_importer import CryptoImportError, build_crypto_import
    try:
        if {'source_corrections', 'tax_calendar_review', 'option_exercise_review'} & set(source):
            raise ValueError('review metadata must be inside broker_reporting')
        meta = result.get('meta') or {}
        year = meta.get('tax_year') if isinstance(meta, dict) else None
        if year is None and isinstance(profile, dict):
            year = profile.get('tax_year')
        built = build_crypto_import(source.get('transactions'), tax_year=year,
            specific_identification=source.get('specific_identification'),
            account_aware=True, transfer_links=source.get('transfer_links'), broker_reporting=broker)
        if (built['crypto_summary'].get('complete') is not True
                or built['crypto_summary'].get('reporting_complete') is not True):
            raise ValueError('source inventory or broker reporting remains unresolved')
        # The flag says THIS year's return has an option-affected sale. A
        # review naming only events no filing-year row reaches (a lot sold in
        # an earlier year, inventory still held) cannot price that sale, and
        # it leaves a truthful "no" uncontradicted.
        reached = _option_review_reaches(built)
        if answer is not True:
            return (['crypto option review reaches a filing-year sale, contradicting '
                     'flags.has_digital_asset_option_exercise; reconfirm the answer'] if reached else [])
        if not reached:
            return ['crypto option review prices no filing-year Form 8949 row; review the premium '
                    'of the exercise behind this year\'s option-affected sale']
        failures = []
        if any(summary.get(key) != value for key, value in built['crypto_summary'].items()):
            failures.append('crypto option pricing: crypto_summary disagrees with the rebuilt source/workpaper')
        columns = ('description', 'date_acquired', 'date_sold', 'proceeds', 'cost_basis', 'gain_loss',
                   'box', 'needs_basis', 'account_id', 'txn_id', 'origin_account_id', 'origin_txn_id',
                   'adjustment_code', 'adjustment', 'fifo_cost_basis', 'form_id')
        money = ('proceeds', 'cost_basis', 'gain_loss', 'adjustment', 'fifo_cost_basis')
        def row_key(row):
            values = {key: row.get(key) for key in columns}
            for key in money:
                value = values[key]
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise ValueError('Form 8949 option rows need finite numeric amounts')
                values[key] = float(value)
            return json.dumps(values, sort_keys=True)
        form = result.get('form_8949') or {}
        if not isinstance(form, dict):
            raise ValueError('missing Form 8949 option rows')
        for part in ('part_i_short_term', 'part_ii_long_term'):
            actual = form.get(part) or []
            if not isinstance(actual, list):
                raise ValueError('Form 8949 rows must be lists')
            actual_rows = [row for row in actual if isinstance(row, dict) and 'account_id' in row]
            if Counter(map(row_key, actual_rows)) != Counter(map(row_key, built['form_8949'][part])):
                failures.append(f'crypto option pricing: {part} Form 8949 rows disagree with the rebuilt source')
        expected = {(route['part'], route['row']): route
                    for route in built['broker_reporting']['schedule_d_routing'].values()}
        schedule = result.get('schedule_d') or {}
        if not isinstance(schedule, dict):
            raise ValueError('missing Schedule D option rows')
        actual_rows = {}
        for part in ('part_i_short_term', 'part_ii_long_term'):
            section = schedule.get(part) or {}
            if not isinstance(section, dict):
                raise ValueError('Schedule D parts must be objects')
            for name, row in section.items():
                if name.endswith(_DIGITAL_ASSET_ROW_SUFFIX):
                    if not isinstance(row, dict):
                        raise ValueError('Schedule D digital-asset rows must be objects')
                    actual_rows[(part, name)] = row
        for name in set(expected) | set(actual_rows):
            actual, wanted = actual_rows.get(name, {}), expected.get(name, {})
            for field in ('proceeds', 'cost', 'adjustment', 'gain'):
                value = actual.get(field, 0)
                if (isinstance(value, bool) or not isinstance(value, (int, float))
                        or not math.isfinite(value) or value != wanted.get(field, 0)):
                    failures.append('crypto option pricing: Schedule D digital-asset amounts disagree with the rebuilt source')
                    break
            if wanted and actual.get('adjustment_code') != wanted['adjustment_code']:
                failures.append('crypto option pricing: Schedule D adjustment codes disagree with the rebuilt source')
        return list(dict.fromkeys(failures))
    except (CryptoImportError, ValueError, TypeError, KeyError, OverflowError) as exc:
        return [f'crypto option pricing cannot be verified: {redact(exc)}']


def _option_review_reaches(built: dict) -> bool:
    """Whether a reviewed premium event is a filing-year row's own sale or
    the acquisition its lot came from, through any transfer."""
    review = built['crypto_summary'].get('option_exercise_review') or {}
    events = {(event['account_id'], event['txn_id']) for event in review.get('events', [])}
    return any((row.get('account_id'), row.get('txn_id')) in events
               or (row.get('origin_account_id'), row.get('origin_txn_id')) in events
               for part in ('part_i_short_term', 'part_ii_long_term') for row in built['form_8949'][part])


def _result_total(result: dict, category: str) -> "float | None":
    """Sum the mapped result-side fields. None ONLY when the section itself
    is absent, or for capital_proceeds without non-zero detail rows — the
    genuinely unverifiable cases. For fixed-template categories a present
    section always yields a number: absent/non-numeric mapped fields count
    as 0, so a return that never filled the line (form_1040 present, no
    line_2b_taxable_interest) produces a $0-vs-ledger MISMATCH instead of
    demoting the dropped 1099 to an unverifiable warning."""
    section_name, fields = _category_target(result, category)
    section = result.get(section_name)
    if not isinstance(section, dict):
        return None
    if category == "retirement_gross":
        # The form leaves 4a or 5a blank when all of the payment is taxable, and 4b or 5b then holds it.
        lines = [[section.get(line) for line in pair] for pair in (("line_4a_ira_distributions", "line_4b_taxable_ira"), ("line_5a_pensions", "line_5b_taxable_pensions"))]
        numbers = [[float(line) if isinstance(line, (int, float)) and not isinstance(line, bool) else 0.0 for line in pair] for pair in lines]
        return sum(gross or taxable for gross, taxable in numbers)
    if category == "capital_proceeds":
        # Proceeds live in detail rows of EITHER Schedule D part. Verifiable
        # only when a NON-ZERO proceeds figure exists somewhere: the template
        # ships zero-valued Part I rows, and treating those as "found" would
        # compare a long-term-only broker's ledger total against $0 and fail a
        # correct return ("section present" = non-zero, per repo convention).
        # Box C/F rows, and the digital-asset rows for lines 3 and 10 (Box
        # I/L, or C/F before TY2025), are EXCLUDED: by definition no broker
        # form backs them (exchange CSVs are ledgered as documented skips, so
        # their proceeds are on the result side only; personal no-1099-B sales
        # go there too). Including them would fail a correct broker+crypto
        # return. A broker row misfiled into one under-counts the result side →
        # ledger > result → still FAILS (the safe direction). Digital-asset
        # rows a broker form DOES report (Box G/H/J/K, or A/B/D/E before
        # TY2025) tie using their own allocated broker proceeds, instead of
        # subtracting one global excess from unrelated Schedule D proceeds.
        # A non-zero no-form row still makes the tie VERIFIABLE while adding
        # nothing to it: otherwise a broker form answered "no form received"
        # and filed there left every other row zero, and the dropped proceeds
        # degraded to an unverifiable warning instead of failing.
        total, found = 0.0, False
        for part_key in ("part_i_short_term", "part_ii_long_term"):
            part = section.get(part_key)
            if not isinstance(part, dict):
                continue
            for row_key, row in part.items():
                if isinstance(row, dict):
                    p = row.get("proceeds")
                    if row_key.endswith(_DIGITAL_ASSET_ROW_SUFFIX):
                        broker, _ = _digital_broker_proceeds(row_key, row)  # problems: _digital_proceeds_checks
                        if broker or any(row.get(k) not in (None, 0, '') for k in ('proceeds', 'cost', 'adjustment', 'gain')):
                            found = True
                        total += broker
                        continue
                    if isinstance(p, (int, float)) and not isinstance(p, bool):
                        if p != 0:
                            found = True
                        if ("box_c" not in row_key and "box_f" not in row_key
                                and row_key not in _NO_BROKER_FORM_DIGITAL_ROWS):
                            total += float(p)
        return total if found else None
    if category == "employer_stock_basis_adjustment":
        # Sum the SIGNED `adjustment` across the Schedule D box detail rows
        # flagged `employer_stock`, then NEGATE: employer-stock corrections are
        # negative (basis up → gain down), while the ledger records the positive
        # basis correction, so −Σadjustment ties. Scope on the `employer_stock`
        # boolean provenance marker, NOT the adjustment_code — Form 8949 code
        # 'B' is not unique to employer stock (a non-employer 1099-B basis
        # correction also uses code B), so a code-only filter could pull an
        # unrelated correction into (or offset) the employer-stock total.
        # schedule_d present with no employer-stock rows returns 0.0 (a real "no
        # adjustment landed" figure a nonzero ledger fails against) — None only
        # when the section is absent (already handled above). Crypto never
        # shares these rows: it has its own, and evaluate() fails a
        # digital-asset row that claims to be employer stock.
        form = result.get("form_8949")
        if isinstance(form, dict):
            lots = [row for name in ("part_i_short_term", "part_ii_long_term")
                    for row in (form.get(name) or []) if isinstance(row, dict) and "broker_account" in row]
            if lots:
                try:
                    return sum(_sale_cents(row["employer_basis_increase"]) for row in lots
                               if row.get("employer_stock") is True) / 100
                except (KeyError, ValueError, TypeError, OverflowError):
                    return 0.0
        total = 0.0
        for part_key in ("part_i_short_term", "part_ii_long_term"):
            part = section.get(part_key)
            if not isinstance(part, dict):
                continue
            for row in part.values():
                if not isinstance(row, dict):
                    continue
                if row.get("employer_stock") is not True:
                    continue
                adj = row.get("adjustment")
                if isinstance(adj, (int, float)) and not isinstance(adj, bool):
                    total += float(adj)
        return -total
    total = 0.0
    for field in fields:
        node = section
        for seg in field.split("."):
            if not isinstance(node, dict) or seg not in node:
                node = None
                break
            node = node[seg]
        if isinstance(node, (int, float)) and not isinstance(node, bool):
            total += float(node)
    # PFIC dividend reclassification: a broker-reported PFIC distribution is parsed
    # into 1099-DIV box 1a/1b and ledgered there, but the EXCESS portion is REMOVED
    # from line 3b/3a and routed through §1291 (Schedule 1 line 8 as
    # ordinary_income_current). Without accounting for that, the ledger (full box
    # 1a) > the reduced line 3b and the sum-check fails a CORRECTLY reclassified
    # return (Codex round 22). Add the recorded reclassified amount BACK to the
    # result-side dividend total so it ties to the broker box, while the filed line
    # stays correctly reduced.
    #
    # The reclassification add-back is a BOOKKEEPING bridge from the broker's full
    # box-1a/1b to the reduced filed line, NOT an income check — added back in FULL
    # (uncapped). It is NOT capped at total_ordinary_income_current: for a MULTI-YEAR
    # excess distribution only the current-year day allocation is
    # ordinary_income_current, while the prior-year allocations are reflected in the
    # deferred-tax add-on, so a cap at current-year income would reject an otherwise
    # correct multi-year PFIC return (Codex round 28 corrected the round-25 cap). That
    # the removed excess was actually run through §1291 (not just erased from line 3b)
    # is proved by OTHER gates: the all-zero gate fails a positive-event fund with a
    # zero §1291 result, and the multi-year add-on checks fail a multi-year
    # excess/disposition whose prior-year deferred tax was omitted. A PFIC dividend is
    # never qualified, so its nonexcess portion is removed from line 3a but kept in
    # line 3b (recharacterizing qualified → ordinary only raises tax; the box-1a check
    # proves the income stays in line 3b).
    if category == "ordinary_dividends":
        v = _get_num(result, "form_8621_pfic.reclassified_from_line_3b")
        if v is not None and v > 0:
            total += v
    elif category == "qualified_dividends":
        v = _get_num(result, "form_8621_pfic.reclassified_from_line_3a")
        if v is not None and v > 0:
            total += v
    return total


def _get_num(doc: dict, path: str) -> "float | None":
    """Return the FINITE number at a dotted path, or None if absent/non-numeric/
    non-finite. json.loads accepts NaN/Infinity, which pass isinstance(x, float)
    but defeat every `> 0` / `< -tol` comparison (all NaN comparisons are False) —
    so a NaN must read as ABSENT here, never slip through a reconciliation guard."""
    node = doc
    for seg in path.split("."):
        if not isinstance(node, dict) or seg not in node:
            return None
        node = node[seg]
    if isinstance(node, (int, float)) and not isinstance(node, bool) and math.isfinite(node):
        return float(node)
    return None


# US-domicile markers (the PFIC test is the FUND's country of registration; a
# US-domiciled fund is never a PFIC regardless of what it holds or where it is
# custodied).
_US_DOMICILE = {"US", "USA", "U.S.", "UNITED STATES"}
# The ONLY recognized election values. None / "none" → no election (§1291 default,
# computed). "qef"/"mtm" → a timely election (hand-prepared, not §1291-computed).
_NO_ELECTION = {None, "none"}
_ELECTED = {"qef", "mtm"}


def _expected_pfic_fund_ids(profile: dict) -> "tuple[set, bool, list]":
    """Inspect `foreign_holdings_detail.holdings` and return
    ``(expected_ids, any_taxable_recorded, invalid_elections)``:

    - ``expected_ids`` = the set of ``fund_id`` values for NO-ELECTION foreign
      funds that had a §1291 taxable event this year (a distribution OR a
      disposition). Each MUST have one COMPLETE computed form_8621_pfic result
      with a matching ``fund_id`` (a loss disposition still emits its zero-tax
      entry). A no-election taxable fund WITHOUT a fund_id contributes an
      unmatchable ``"__unlabeled_{i}"`` placeholder so the gate fails until the
      preparer assigns a stable id (identity matching — a bare count let two
      entries for one fund hide a second omitted fund; Codex round 10).
    - ``any_taxable_recorded`` = True if ANY taxable fund (elected OR not) is
      recorded, so an elected-only event (hand-prepared Form 8621, no §1291
      result) is NOT failed by the acknowledged-but-nothing-recorded check.
    - ``invalid_elections`` = taxable funds whose ``pfic_election`` is neither a
      recognized election (qef/mtm) nor no-election (none/None) — a typo like
      "unknown" would otherwise be silently treated as elected and skip §1291
      entirely (Codex round 15). The caller FAILS the gate on any of these.
    Only ``qef``/``mtm`` count as elected (hand-prepared). A fund whose
    ``fund_domicile`` is the US is NOT a PFIC (the PFIC test is the FUND's
    domicile) — a US mutual fund held at a foreign broker can legitimately appear
    here, so its distribution/sale is NOT a §1291 event and is skipped entirely
    (Codex round 13). An ABSENT/unknown domicile is treated as potentially foreign
    (fail-closed — the safe direction against understatement).
    """
    detail = profile.get("foreign_holdings_detail")
    holdings = detail.get("holdings") if isinstance(detail, dict) else None
    if not isinstance(holdings, list):
        return set(), False, []
    expected: set = set()
    any_taxable = False
    invalid_elections: list = []
    for i, h in enumerate(holdings):
        if not isinstance(h, dict) or h.get("kind") != "fund":
            continue
        dom = h.get("fund_domicile")
        if isinstance(dom, str) and dom.strip().upper() in _US_DOMICILE:
            continue  # a US-domiciled fund is not a PFIC — not a §1291 event
        taxable = h.get("received_distribution") is True or h.get("disposed") is True
        if not taxable:
            continue
        any_taxable = True
        election = h.get("pfic_election")
        fid = h.get("fund_id") if isinstance(h.get("fund_id"), str) and h.get("fund_id").strip() \
            else f"__unlabeled_{i}"
        if election in _ELECTED:
            continue  # elected funds are hand-prepared, not §1291 auto-computed
        if election not in _NO_ELECTION:
            # An unrecognized election value (typo / "unknown") must NOT be treated
            # as a valid election that skips §1291 — fail closed.
            invalid_elections.append(f"{fid}: pfic_election={election!r}")
            continue
        if fid in expected:
            # Two DISTINCT taxable no-election funds sharing a fund_id would collapse
            # into one expected identity — a single computed result would then cover
            # both while the second fund's tax is never computed (Codex round 16).
            # Give the duplicate an UNMATCHABLE id so coverage fails until the
            # preparer assigns distinct fund_ids.
            expected.add(f"__duplicate_fund_id:{fid}#{i}")
        else:
            expected.add(fid)
    return expected, any_taxable, invalid_elections


def _acq_year(h: dict) -> "int | None":
    """The taxpayer's ACQUISITION calendar year of a holding, or None if the date is
    absent/unparseable. The holding period is measured from `acquisition_date` — NOT
    `pfic_start_date`, which is a separate PFIC-STATUS input and can legitimately fall
    BEFORE acquisition (a fund that was already a PFIC when the taxpayer bought it);
    using it as the acquisition would overstate the holding length (Codex round 30)."""
    v = h.get("acquisition_date")
    if isinstance(v, str) and len(v.strip()) >= 4:
        head = v.strip()[:4]
        if head.isdigit():
            return int(head)
    return None


def _pfic_holding_year_checks(profile: dict, current_year) -> "tuple[set, set, set]":
    """Cross-check each no-election taxable fund against its ACQUISITION DATE (which
    the tie-out trusts far less easily than a self-asserted count). Returns
    ``(holding_mismatch_ids, multiyear_disposition_ids, excess_distribution_multiyear_ids)``:

    - ``holding_mismatch_ids`` = funds whose asserted `preceding_holding_years` is
      LESS than the count derived from the acquisition year (current_year −
      acq_year). Understating the count shrinks the §1291(b) base window and can turn
      a real excess distribution into non-excess ordinary income — the profile
      already carries the dates, so the asserted count must not be shorter than they
      imply (Codex round 28).
    - ``multiyear_disposition_ids`` = funds sold at a positive gain that were held
      across at least one PRIOR tax year (derived ≥ 1). The entire gain is an excess
      distribution (§1291(a)(2)) allocated across the holding period, so the prior
      years MUST produce a deferred-tax add-on; a $1 current allocation with a $0
      add-on cannot be correct for a multi-year gain (Codex round 28).
    - ``excess_distribution_multiyear_ids`` = funds with a positive distribution held
      across at least one prior year — a distribution with an EXCESS (reclassified out
      of line 3b) on such a fund likewise owes prior-year deferred tax."""
    detail = profile.get("foreign_holdings_detail")
    holdings = detail.get("holdings") if isinstance(detail, dict) else None
    if not isinstance(holdings, list):
        return set(), set(), set()
    try:
        cy = int(current_year) if current_year is not None else None
    except (ValueError, TypeError):
        cy = None
    mismatch: set = set()
    multiyear_disp: set = set()
    multiyear_dist: set = set()

    def _finite_pos(v):
        return (isinstance(v, (int, float)) and not isinstance(v, bool)
                and math.isfinite(v) and v > 0)

    for h in holdings:
        if not isinstance(h, dict) or h.get("kind") != "fund":
            continue
        dom = h.get("fund_domicile")
        if isinstance(dom, str) and dom.strip().upper() in _US_DOMICILE:
            continue
        if h.get("pfic_election") not in _NO_ELECTION:
            continue
        fid = h.get("fund_id")
        if not (isinstance(fid, str) and fid.strip()):
            continue
        acq = _acq_year(h)
        if acq is None or cy is None:
            continue  # can't derive the holding length → other gates handle it
        derived = cy - acq  # number of prior tax years implied by the dates
        asserted = h.get("preceding_holding_years")
        if (isinstance(asserted, int) and not isinstance(asserted, bool)
                and derived >= 1 and asserted < derived):
            mismatch.add(fid)  # asserted base period too short → understates excess
        if derived >= 1:
            dby = h.get("distributions_by_year")
            amt = dby.get(str(cy), dby.get(cy)) if isinstance(dby, dict) else None
            if h.get("received_distribution") is True and _finite_pos(amt):
                multiyear_dist.add(fid)
            if h.get("disposed") is True and _finite_pos(h.get("disposition_gain_usd")):
                multiyear_disp.add(fid)
    return mismatch, multiyear_disp, multiyear_dist


_RECOMPUTE_DUMMY_RATE = 0.37  # any rate in (0,1]; the ordinary allocation is rate-independent


def _pfic_recompute_checks(profile: dict, result: dict, current_year,
                           tolerance: float,
                           historical_top_rate: "dict | None" = None,
                           underpayment_rates: "list | None" = None) -> "list[str]":
    """SECOND-READ: recompute each taxable no-election fund's §1291 result from the
    profile's holding DATES + reported gain/distribution and compare to the computed
    result, so a self-reported allocation/add-on that does not correspond to the
    actual event is caught. Reuses `compute_pfic_1291` /
    `compute_pfic_excess_distribution`, so a correctly computed return recomputes to
    the same figures.

    Verifies (both the distribution and disposition legs, summed):
    - `ordinary_income_current` == Σ each leg's recomputed CURRENT-year allocation
      (rate-independent). This is the field routed into 1040 income, so it — not the
      auxiliary `disposition_ordinary_income` — must carry the sale's inclusion
      (Codex round 30 #1/#3).
    - `nonexcess_ordinary` == the distribution's recomputed non-excess ordinary_now.
    - `disposition_ordinary_income` == the sale leg's current allocation (round 29).
    - `total_1291_addon` == Σ each leg's recomputed FULL add-on (deferred tax at the
      historical top rates PLUS the §6621 interest at the quarterly rates), when the
      recompute is COMPLETE. This is an EXACT comparison — the interest is verified,
      not just the deferred tax (Codex round 32 #3). `compute_pfic_1291`'s own
      `complete` flag decides which years need a rate (so a same-day-before-year-end
      acquisition that allocates nothing to the prior year needs no prior-year rate;
      round 32 #4). When either rate set is absent/incomplete for a year that DOES
      receive a prior-year allocation, the add-on is UNVERIFIABLE and the fund FAILS
      closed — the untrusted `complete=True` on the result can't substitute (round
      32 #1).

    A NEGATIVE current-year distribution is malformed (distributions can't be
    negative — distinct from a negative `disposition_gain_usd`, a legitimate sale
    loss) and FAILS (round 32 #2).

    Fails CLOSED: a taxable fund whose §1291 cannot be re-derived (missing/malformed
    dates, blocked mid-holding PFIC transition) BLOCKS rather than passing unverified
    (round 30 #1). Holding length is measured from `acquisition_date`; `pfic_start_date`
    is passed only as the separate PFIC-status input (round 30 #4). Returns failure
    messages."""
    failures: list = []
    detail = profile.get("foreign_holdings_detail")
    holdings = detail.get("holdings") if isinstance(detail, dict) else None
    if not isinstance(holdings, list):
        return failures
    pblock = result.get("form_8621_pfic")
    pblock = pblock if isinstance(pblock, dict) else {}
    funds = pblock.get("funds") if isinstance(pblock.get("funds"), list) else []
    # A fund_id must appear AT MOST ONCE in the computed funds[]. A dict keyed by
    # fund_id silently keeps only the last of a duplicate, but the aggregate /
    # line-24 checks sum BOTH — so two identical complete entries for one real fund
    # would double its income + §1291 add-on yet pass every recompute (Codex round
    # 33). Detect duplicates and fail.
    fund_by_id: dict = {}
    _dup_ids: set = set()
    for f in funds:
        if isinstance(f, dict) and isinstance(f.get("fund_id"), str):
            fid_ = f["fund_id"]
            if fid_ in fund_by_id:
                _dup_ids.add(fid_)
            fund_by_id[fid_] = f
    for fid_ in sorted(_dup_ids):
        failures.append(
            f"PFIC fund '{fid_}' has MORE THAN ONE entry in form_8621_pfic.funds — "
            "each fund_id must have exactly one computed result. Duplicate entries "
            "are summed by the aggregate / line-24 reconciliation, doubling the "
            "fund's income and §1291 add-on. Merge them into one entry.")
    try:
        cy = int(current_year) if current_year is not None else None
    except (ValueError, TypeError):
        cy = None
    real_rates = historical_top_rate if (isinstance(historical_top_rate, dict)
                                         and historical_top_rate) else None

    def _finite(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

    def _band(expected):
        # The recompute uses the SAME attested dates/distributions/gain as the
        # original, so a correct return matches to the cent — the allowance is
        # whole-dollar rounding accumulation only (across the two legs), NOT a
        # percentage (a 2% band would let a $1M allocation pass at $980k; Codex
        # round 31). tolerance is the whole-dollar DEFAULT_TOLERANCE.
        return max(tolerance, 0.02)

    def _leg(amount, acq_date, event_date, pfic_start, is_disposition):
        """Recompute one §1291 leg. Returns (ordinary_current, addon_or_None). `addon`
        is the EXACT `total_1291_addon` (deferred tax + §6621 interest) when the
        recompute is fully COMPLETE — `compute_pfic_1291` itself decides which years
        need a rate (round 32 #4), so a genuinely all-current-year event returns a
        complete $0 add-on. `addon` is None when the historical rates OR the §6621
        timeline don't cover a year that receives a prior-year allocation → the
        caller BLOCKS (round 32 #1/#3). Ordinary is rate-independent and always
        returned. A mid-holding PFIC transition raises to the caller."""
        acq_y = int(acq_date[:4])
        dummy = {yr: _RECOMPUTE_DUMMY_RATE for yr in range(acq_y, cy)} \
            or {cy: _RECOMPUTE_DUMMY_RATE}
        if real_rates is not None:
            try:
                rc = compute_pfic_1291(float(amount), acq_date, event_date, cy,
                                       real_rates, underpayment_rates=underpayment_rates,
                                       is_disposition=is_disposition, pfic_start_date=pfic_start)
                if rc.get("complete"):
                    return rc.get("ordinary_income_current"), rc.get("total_1291_addon")
                # rates and/or §6621 interest incomplete for an allocated prior year →
                # add-on unverifiable. Recompute ordinary (rate-independent) via dummy.
                return rc.get("ordinary_income_current"), None
            except ValueError:
                # a present-but-malformed rate — fall through to the dummy recompute
                # (a mid-holding transition re-raises there and propagates).
                pass
        rc = compute_pfic_1291(float(amount), acq_date, event_date, cy, dummy,
                               underpayment_rates=None, is_disposition=is_disposition,
                               pfic_start_date=pfic_start)
        # A COMPLETE dummy recompute (no prior-year allocation → first-year event) has
        # a real $0 add-on; otherwise the add-on is unverifiable without real rates.
        return rc.get("ordinary_income_current"), (0.0 if rc.get("complete") else None)

    for h in holdings:
        if not isinstance(h, dict) or h.get("kind") != "fund":
            continue
        dom = h.get("fund_domicile")
        if isinstance(dom, str) and dom.strip().upper() in _US_DOMICILE:
            continue
        if h.get("pfic_election") not in _NO_ELECTION:
            continue
        fid = h.get("fund_id")
        if not (isinstance(fid, str) and fid.strip()):
            continue
        gain = h.get("disposition_gain_usd")
        has_gain = h.get("disposed") is True and _finite(gain) and gain > 0
        dby = h.get("distributions_by_year")
        dist_amt = dby.get(str(cy), dby.get(cy)) if isinstance(dby, dict) and cy is not None else None
        # #2: a distribution can NEVER be negative (unlike disposition_gain_usd, which
        # may be a legitimate sale loss). A finite negative current-year distribution
        # is malformed — a mistyped sign would otherwise hide taxable income entirely
        # (skipped by both the positive and missing sets), so fail it (Codex round 32).
        if h.get("received_distribution") is True and _finite(dist_amt) and dist_amt < 0:
            failures.append(
                f"PFIC fund '{fid}' has a NEGATIVE current-year distribution "
                f"({dist_amt}) in distributions_by_year — a distribution cannot be "
                "negative. Correct the amount (a sale loss belongs in "
                "disposition_gain_usd, not here) or keep the return blocked.")
        has_dist = h.get("received_distribution") is True and _finite(dist_amt) and dist_amt > 0
        if not (has_gain or has_dist):
            continue
        # #1: a taxable fund with a positive event MUST have a derivable ACQUISITION
        # date + tax year — otherwise the holding-period allocation can't be verified.
        acq_year = _acq_year(h)
        acq_date = h.get("acquisition_date")
        if acq_year is None or cy is None or not isinstance(acq_date, str):
            failures.append(
                f"PFIC fund '{fid}' has a positive taxable event but no derivable "
                "acquisition_date + tax year — the §1291 holding-period allocation "
                "cannot be verified; supply the dates or keep the return blocked.")
            continue
        f = fund_by_id.get(fid)
        if not isinstance(f, dict):
            continue  # coverage gate handles a taxable fund with no computed result
        pfic_start = h.get("pfic_start_date")
        # Use the ASSERTED preceding_holding_years for the excess (what the skill
        # used); the round-28 mismatch gate independently blocks an understated one.
        asserted = h.get("preceding_holding_years")
        preceding = asserted if (isinstance(asserted, int) and not isinstance(asserted, bool)
                                 and asserted >= 0) else (cy - acq_year)
        exp_ordinary = 0.0   # §1291 CURRENT-year allocations only (excess + sale legs)
        exp_addon = 0.0      # Σ each leg's FULL add-on (deferred tax + §6621 interest)
        addon_unverified = False  # a leg whose add-on couldn't be fully recomputed
        broke = False

        def _acc(o, addon):
            nonlocal exp_ordinary, exp_addon, addon_unverified
            if _finite(o):
                exp_ordinary += float(o)
            if addon is None:
                addon_unverified = True
            elif _finite(addon):
                exp_addon += float(addon)

        if has_dist:
            priors, bad = [], False
            if isinstance(dby, dict):
                ymap = {}
                for k, v in dby.items():
                    try:
                        yr = int(k)
                    except (ValueError, TypeError):
                        bad = True
                        break
                    if not _finite(v):
                        bad = True
                        break
                    ymap[yr] = float(v)
                if not bad and preceding >= 1:
                    denom = min(3, preceding)
                    priors = [ymap.get(cy - off, 0.0) for off in range(denom, 0, -1)]
            try:
                ed = compute_pfic_excess_distribution(
                    float(dist_amt), priors, is_first_holding_year=(preceding == 0),
                    preceding_holding_years=preceding)
            except (ValueError, TypeError):
                ed = None
            if ed is None or not ed.get("complete"):
                failures.append(
                    f"PFIC fund '{fid}': the distribution excess could not be "
                    "recomputed from distributions_by_year + the holding length "
                    "(short/malformed history) — supply the full zero-inclusive base "
                    "period or keep the return blocked.")
                broke = True
            else:
                excess = ed.get("excess_distribution") or 0.0
                # The NON-excess portion (ordinary_now) is a normal dividend on line 3b
                # and is recorded in `nonexcess_ordinary`, NOT `ordinary_income_current`
                # — verify it against THAT field only; it does NOT belong in the
                # §1291 current-year total (Codex round 31).
                recorded_ne = f.get("nonexcess_ordinary")
                rne = float(recorded_ne) if _finite(recorded_ne) else None
                exp_ne = float(ed.get("ordinary_now") or 0.0)
                if rne is None or abs(rne - exp_ne) > _band(exp_ne):
                    failures.append(
                        f"PFIC fund '{fid}': nonexcess_ordinary {recorded_ne!r} does "
                        f"not match the recomputed non-excess portion ~${exp_ne:,.2f} "
                        "of the distribution.")
                if excess > tolerance:
                    dist_date = h.get("distribution_date") or h.get("event_date")
                    try:
                        _acc(*_leg(excess, acq_date, dist_date, pfic_start, False))
                    except Exception:  # noqa: BLE001
                        failures.append(
                            f"PFIC fund '{fid}': could not recompute the distribution "
                            "excess §1291 allocation from the dates — verify the "
                            "acquisition/distribution dates.")
                        broke = True

        if has_gain and not broke:
            disp_date = h.get("disposition_date") or h.get("event_date")
            try:
                o, addon = _leg(gain, acq_date, disp_date, pfic_start, True)
            except Exception:  # noqa: BLE001
                failures.append(
                    f"PFIC fund '{fid}': could not recompute the disposition's §1291 "
                    f"allocation from the dates + ${gain:,.2f} gain — verify the dates "
                    "(a blocked mid-holding PFIC transition must be hand-prepared).")
                broke = True
                o = addon = None
            if _finite(o):
                # disposition_ordinary_income (the sale-specific field) must equal the
                # sale leg's current allocation (round 29).
                rec_disp = f.get("disposition_ordinary_income")
                rd = float(rec_disp) if _finite(rec_disp) else None
                if rd is None or abs(rd - float(o)) > _band(float(o)):
                    failures.append(
                        f"PFIC fund '{fid}': disposition_ordinary_income {rec_disp!r} "
                        f"does not match the §1291 current-year allocation of the "
                        f"${gain:,.2f} gain (expected ~${float(o):,.2f}). A multi-year "
                        "gain cannot be reported as a token current-year amount.")
            if not broke:
                _acc(o, addon)

        if broke:
            continue
        # #1/#3: ordinary_income_current (the field reconciled into 1040 income) must
        # equal the SUM of both legs' current allocations — matching the auxiliary
        # disposition field alone does not prove the inclusion reached this total.
        rec_oic = f.get("ordinary_income_current")
        roic = float(rec_oic) if _finite(rec_oic) else None
        if roic is None or abs(roic - exp_ordinary) > _band(exp_ordinary):
            failures.append(
                f"PFIC fund '{fid}': ordinary_income_current {rec_oic!r} does not "
                f"match the recomputed §1291 current-year ordinary allocation "
                f"~${exp_ordinary:,.2f} (distribution + disposition legs). The "
                "current-year inclusion routed into 1040 income is wrong.")
        # §1291 ADD-ON (deferred tax + §6621 interest): if a leg's add-on couldn't be
        # fully recomputed (historical rate OR §6621 timeline missing for an allocated
        # prior year), it is UNVERIFIABLE — the untrusted result `complete=True` can't
        # substitute, so block until the rates are pinned (Codex round 32 #1/#3).
        if addon_unverified:
            failures.append(
                f"PFIC fund '{fid}': the §1291 deferred tax + §6621 interest add-on "
                "cannot be verified — federal.historical_top_rate and/or "
                "federal.underpayment_rates do not cover every prior holding year that "
                "receives an allocation. Pin the historical top rates AND the §6621 "
                "quarterly rates for all prior years, or keep the return blocked.")
            continue
        # The recorded add-on must EXACTLY match the recomputed deferred tax + interest
        # (both from the same rates/dates), not merely cover the deferred tax — so an
        # add-on that omits the §6621 interest FAILS (round 32 #3). Compare EVEN when
        # the recompute is $0 (a wholly-current-year event owes no deferred tax): a
        # nonzero add-on there would add §1291 tax the statute does not impose (Codex
        # round 33). The add-on is verified here (addon_unverified already blocked).
        rec_addon = f.get("total_1291_addon")
        ra = float(rec_addon) if _finite(rec_addon) else None
        if ra is None or abs(ra - exp_addon) > _band(exp_addon):
            failures.append(
                f"PFIC fund '{fid}': total_1291_addon {rec_addon!r} does not match "
                f"the recomputed §1291 add-on ${exp_addon:,.2f} (deferred tax at the "
                "historical top rates + §6621 interest; $0 when the event is wholly "
                "allocated to the current year). The deferred tax or its interest is "
                "mis-stated — recompute the per-year allocation.")
    return failures


def _pfic_positive_event_ids(profile: dict, current_year) -> "tuple[set, set, set]":
    """Classify each no-election taxable fund's ATTESTED event and return
    ``(positive_ids, missing_amount_ids, disposition_positive_ids)``:

    - ``positive_ids`` = funds with a current-year distribution > 0 or a
      disposition_gain_usd > 0 — the computed §1291 result MUST carry a positive
      amount (an all-zero result silently drops it; Codex round 20). A below-
      threshold broker-reported distribution is NOT exempt: it must record its
      nonexcess amount in `nonexcess_ordinary` so it flows through the income
      reconciliation + the 1099-DIV parse-ledger tie-out (Codex round 27 retired the
      unverifiable `distribution_in_parsed_docs` exemption).
    - ``missing_amount_ids`` = funds whose event MAGNITUDE is unknown — a
      `disposed` sale with no finite `disposition_gain_usd`, or a
      `received_distribution` with no finite current-year `distributions_by_year`
      entry. Without the amount the tie-out cannot tell a real gain/positive
      distribution from a loss/zero, so it fails closed (Codex round 21).
    - ``disposition_positive_ids`` = EVERY fund with a positive disposition gain
      (whether or not it also had a distribution). Its computed entry must carry a
      positive DISPOSITION-specific `disposition_ordinary_income` (the sale leg's
      current-year §1291 ordinary allocation, ALWAYS > 0 for a gain). The all-zero
      check sums total_1291_addon + ordinary_income_current + nonexcess_ordinary, but
      `nonexcess_ordinary` is a DISTRIBUTION-only concept — so a sale-at-gain fund
      with a stray $10 nonexcess and zero real §1291 would otherwise pass while the
      gain's tax was omitted (Codex round 25/26). Requiring the disposition-specific
      allocation proves the sale itself was run through §1291, for pure-disposition
      AND same-year distribution+sale funds alike.
    A LOSS/zero-gain disposition and a $0 distribution legitimately compute $0.
    Mirrors the filtering in `_expected_pfic_fund_ids` (fund, non-US, no-election,
    real fund_id)."""
    detail = profile.get("foreign_holdings_detail")
    holdings = detail.get("holdings") if isinstance(detail, dict) else None
    if not isinstance(holdings, list):
        return set(), set(), set()
    positive: set = set()
    missing: set = set()
    disp_positive: set = set()

    def _finite(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

    for h in holdings:
        if not isinstance(h, dict) or h.get("kind") != "fund":
            continue
        dom = h.get("fund_domicile")
        if isinstance(dom, str) and dom.strip().upper() in _US_DOMICILE:
            continue
        if h.get("pfic_election") not in _NO_ELECTION:
            continue
        fid = h.get("fund_id")
        if not (isinstance(fid, str) and fid.strip()):
            continue  # unlabeled funds already fail coverage
        if h.get("received_distribution") is True:
            dby = h.get("distributions_by_year")
            amt = dby.get(str(current_year), dby.get(current_year)) \
                if isinstance(dby, dict) and current_year is not None else None
            if not _finite(amt):
                missing.add(fid)  # distribution magnitude unknown
            elif amt > 0:
                positive.add(fid)
        if h.get("disposed") is True:
            gain = h.get("disposition_gain_usd")
            if not _finite(gain):
                missing.add(fid)  # gain/loss unknown → can't tell gain from loss
            elif gain > 0:
                positive.add(fid)
                disp_positive.add(fid)
    return positive, missing, disp_positive


def category_sums(ledger: "list[LedgerRecord]") -> "dict[str, float]":
    """Total per canonical category across the ledger — the ONE reading of it.

    A SKIPPED record contributes nothing: its `skipped` reason is the whole
    record, and counting a skip's boxes would give coverage credit to amounts
    the parse deliberately did not take. `return_builder` derives the 1040's
    record-backed income lines from this, and `evaluate` compares the return
    against it; one function so the return can never be built from a different
    reading of the ledger than the gate checks it against.
    """
    sums: "dict[str, float]" = {}
    for rec in ledger:
        if rec.skipped is not None:
            continue
        for cat, amount in rec.key_boxes:
            sums[cat] = sums.get(cat, 0.0) + amount
    return sums


def has_special_rate_gains(ledger: list[LedgerRecord], profile: dict) -> bool:
    """The return may need the Schedule D Tax Worksheet, computed by
    `return_builder` where it can source every line and reviewed otherwise.

    A present answer that is not false holds it ("yes" as a string is not a
    "no"); an absent one is the capability gate's to ask, the flag being in
    `capabilities._REQUIRED_GATE_FLAGS`.
    """
    sold = (profile.get("flags") or {}).get("sold_depreciated_real_property")
    return (sold is not None and sold is not False
            or any(category in _SPECIAL_RATE_GAIN_CATEGORIES and amount > 0
                   for record in ledger if record.skipped is None for category, amount in record.key_boxes))


def filing_medicare_wages(ledger: list[LedgerRecord], fallback) -> float:
    """The wages that decide whether the Additional Medicare review applies.

    Box 5 raises the screen above line 1a (pre-tax deferrals) but never lowers
    it: nothing ties box 5 to a source, so a misread box 5 would clear a review
    line 1a requires. A W-2 without box 5 counts the larger of box 1 and
    boxes 3 and 7. This screens for a review; it is not Form 8959 line 4.
    """
    total = 0.0
    for record in ledger:
        boxes = dict(record.key_boxes)
        if record.skipped is None and _is_w2(record.form_type, boxes):
            total += (boxes["medicare_wages"] if "medicare_wages" in boxes else
                      max(boxes.get("wages", 0), boxes.get("ss_wages", 0) + boxes.get("ss_tips", 0)))
    total = round(total, 2)
    if isinstance(fallback, (int, float)) and not isinstance(fallback, bool) and math.isfinite(fallback):
        return max(total, fallback)
    return total


def _ss_wages(boxes: dict) -> float:
    return boxes.get("ss_wages", 0.0) + boxes.get("ss_tips", 0.0)


def _social_security_w2s(ledger: list[LedgerRecord]) -> dict[str, list[tuple[LedgerRecord, dict]]]:
    employees: dict[str, list[tuple[LedgerRecord, dict]]] = {}
    for record in ledger:
        boxes = dict(record.key_boxes)
        if record.skipped is None and _is_w2(record.form_type, boxes):
            if _ss_wages(boxes) > 0 or boxes.get("ss_tax_withheld", 0) > 0:
                employees.setdefault(record.person, []).append((record, boxes))
    return employees


def has_multiple_ss_wage_forms(ledger: list[LedgerRecord]) -> bool:
    """The wage-base check applies once one employee has multiple reported W-2s."""
    return any(sum(_ss_wages(boxes) > 0 for _, boxes in forms) >= 2
               for forms in _social_security_w2s(ledger).values())


def _rrta_people(ledger: list[LedgerRecord]) -> set[str]:
    """Employees whose active W-2s report Tier 1 railroad retirement tax.

    Only a record named as a W-2 or W-2c counts, as `_rrta_bound` reads it.
    """
    return {record.person for record in ledger
            if record.skipped is None and _w2_form(record.form_type) is not None
            and dict(record.key_boxes).get("rrta_tier1_tax_withheld", 0) > 0}


def _reports_rrta(record: LedgerRecord) -> bool:
    boxes = dict(record.key_boxes)
    return (record.skipped is None
            and (boxes.get("rrta_tier1_tax_withheld", 0) > 0 or boxes.get("rrta_compensation", 0) > 0))


def has_rrta_amounts(ledger: list[LedgerRecord]) -> bool:
    """Whether any active record reports RRTA compensation or Tier 1 tax.

    Broader than `_rrta_people` on purpose. The tie-out ignores RRTA amounts
    on a record not named as a W-2, and a parse leaves an unread Tier 1
    amount out, so either way the helper's credit can be too low. The
    payments review is where that is caught.
    """
    return any(_reports_rrta(record) for record in ledger)


def _document_numbers(ledger: list[LedgerRecord], files: "set[str]") -> str:
    return ", ".join(f"#{number}" for number, record in enumerate(ledger, 1) if record.file in files)


def _rrta_note(ledger: list[LedgerRecord]) -> str:
    """Railroad tax the ledger holds but a refusal could not count."""
    unnamed = {record.file for record in ledger if _reports_rrta(record) and _w2_form(record.form_type) is None}
    # A parse leaves an unread Tier 1 amount out, which reads as no railroad tax.
    unread = {record.file for record in ledger if _reports_rrta(record) and _w2_form(record.form_type) is not None
              and "rrta_tier1_tax_withheld" not in dict(record.key_boxes)}
    note = ""
    if unnamed:
        note += (f" Documents {_document_numbers(ledger, unnamed)} report RRTA amounts but are not recorded as a "
                 "W-2 or W-2c, so this check leaves their railroad tax out. If an original is a W-2, record its "
                 "form type as W-2.")
    if unread:
        note += (f" W-2 documents {_document_numbers(ledger, unread)} report RRTA amounts with no Tier 1 tax "
                 "recorded. Re-read the Tier 1 tax on the original, and record 0 where none is printed.")
    return note


_EMPLOYEE_ROLE = {"primary": "the taxpayer's", "spouse": "the spouse's"}


def _review_employer_ein(person: str, *, railroad: bool = False) -> str:
    forms = "W-2s" if railroad else "Social Security W-2s"
    return (f"Review W-2 Box b and record the employer EIN on each of {_EMPLOYEE_ROLE.get(person, 'the')} "
            f"{forms}.")


def _employer_ein(record: LedgerRecord) -> str | None:
    return (record.source_form or {}).get("employer_ein")


def _related_payer_tokens(first: frozenset, second: frozenset) -> bool:
    return bool(first and second) and (first <= second or second <= first)


def _employer_groups(forms: list[tuple[LedgerRecord, dict]]) -> list[list[dict]]:
    """One employer per verified EIN (W-2 Box b).

    Names alone split "Acme Corp" from "Acme Corporation", so one employer's
    own over-withholding read as a second employer's and was credited. W-2s
    without an EIN join each other by related names, and join an EIN only
    when theirs is the one EIN their names relate to. Two EINs never share a
    group in the actual calculation: joined through a W-2 without one, two employers' real excess read
    as zero and a claim of zero was accepted. A related name shared with two
    EINs leaves the W-2 alone, whatever the file's order, so the credit stays
    positive and the EIN review fires. A positive credit with an EIN missing
    is refused, so a name join settles only a zero-credit check. A misread
    Box b can still split one employer in two, so a positive credit also
    needs every supporting W-2 reviewed (`_excess_ss_checks`).
    """
    tokens = [_payer_tokens(record.payer) for record, _ in forms]
    eins = [_employer_ein(record) for record, _ in forms]
    groups = list(range(len(forms)))

    def root(index: int) -> int:
        while groups[index] != index:
            index = groups[index]
        return index

    pairs = list(combinations(range(len(forms)), 2))
    for i, j in pairs:
        if eins[i] == eins[j] and (eins[i] is not None or _related_payer_tokens(tokens[i], tokens[j])):
            groups[root(j)] = root(i)
    # Decided before any join, so a join cannot change what another sees.
    matches: dict[int, dict[str, int]] = {}
    for i, j in pairs:
        if (eins[i] is None) != (eins[j] is None) and _related_payer_tokens(tokens[i], tokens[j]):
            unknown, known = (i, j) if eins[i] is None else (j, i)
            matches.setdefault(root(unknown), {})[str(eins[known])] = known
    for unknown, found in matches.items():
        if len(found) == 1:
            groups[root(unknown)] = root(next(iter(found.values())))
    members: dict[int, list[dict]] = {}
    for index, (_, boxes) in enumerate(forms):
        members.setdefault(root(index), []).append(boxes)
    return list(members.values())


def _employer_excess(employers: list[list[dict]], wages: list[float], base: float, rate: float) -> float:
    from agents.lib.tax_computations import compute_excess_ss_withholding

    withheld = [sum(boxes["ss_tax_withheld"] for boxes in group) for group in employers]
    return compute_excess_ss_withholding(withheld, wages, base, rate)["excess_credit"]


def _employer_source_reviewed(record: LedgerRecord, sources: dict[str, str]) -> bool:
    return bool(record.source_sha256 and sources.get(record.file) == record.source_sha256)


def _employer_review_message(unverified: list[LedgerRecord], numbers: dict[str, int], kept: list[int]) -> str:
    documents = ", ".join(f"#{numbers[record.file]}" for record in unverified)
    railroad = any(category.startswith("rrta_") for record in unverified for category, _ in record.key_boxes)
    fields = ", name in Box c, and RRTA compensation and Tier 1 tax" if railroad else " and name in Box c"
    message = (f"Review original W-2 documents {documents} for the employer EIN in Box b{fields}. "
               "Confirm that the employee in Box e is the person recorded. "
               "Correct any transcription error, rebuild the parse ledger, and recompute. ")
    # An outcome binds source bytes; a record without them can never match.
    unbound = [f"#{numbers[record.file]}" for record in unverified if not record.source_sha256]
    if unbound:
        message += f"Re-parse documents {', '.join(unbound)} to record their source bytes first. "
    message += (f"If the forms support distinct employers, record {material_evidence.EXCESS_SS_EMPLOYERS_ITEM} "
                "bound to the forms and parse ledger")
    # Recording the outcome replaces its inputs: a form it binds now and drops
    # would be named again by the next run, and the review would go in circles.
    if kept:
        message += f", keeping documents {', '.join(f'#{number}' for number in kept)} it already binds"
    return message + "."


def _person_excess(person: str, forms: list[tuple[LedgerRecord, dict]], base: float, rate: float) -> float:
    """The employee's excess credit using the EINs recorded in the ledger."""
    employers = _employer_groups(forms)
    wages = [sum(_ss_wages(boxes) for boxes in group) for group in employers]
    if len(wages) < 2:
        return 0.0
    if any(_ss_wages(boxes) == 0 and boxes.get("ss_tax_withheld", 0) > 0 for _, boxes in forms):
        raise ValueError("Review W-2 Boxes 3 and 7 for the reported Social Security withholding.")
    if sum(wages) <= base:
        # Even if an employer withheld too much, wages below the
        # per-person cap cannot establish a return credit.
        return 0.0
    if any("ss_tax_withheld" not in boxes for _, boxes in forms):
        raise ValueError("Review W-2 Box 4 for every employer before claiming the excess.")
    credit = _employer_excess(employers, wages, base, rate)
    if credit and any(_employer_ein(record) is None for record, _ in forms):
        raise ValueError(_review_employer_ein(person))
    return credit


@dataclass(frozen=True)
class _RailroadBound:
    """The most Topic 608 credits one railroad employee (`_rrta_bound`)."""
    upper: float  # unread Tier 1 tax counted as withheld
    lower: float  # unread Tier 1 tax counted as zero
    records: "list[LedgerRecord]"  # what the bound rests on; reviewed when positive
    unread: "list[LedgerRecord]"  # W-2s whose compensation would settle upper and lower
    limited: "list[LedgerRecord]"  # W-2s whose recorded compensation lowered the bound


def _railroad_employer_share(group: list[dict], maximum: float, base: float,
                             rate: float) -> tuple[float, float, float]:
    """One employer's creditable Social Security and Tier 1 tax, up to one maximum.

    Returns the share with any unread Tier 1 tax counted as withheld, the
    share with it counted as zero, and the share were Tier 1 not limited by
    compensation.
    """
    social = min(sum(boxes.get("ss_tax_withheld", 0) for boxes in group),
                 round(rate * min(sum(_ss_wages(boxes) for boxes in group), base), 2))
    withheld = sum(boxes.get("rrta_tier1_tax_withheld", 0) for boxes in group)
    uncapped = min(maximum, social + withheld)
    if withheld and any("rrta_compensation" not in boxes for boxes in group):
        return uncapped, min(maximum, social), uncapped
    compensation = sum(boxes.get("rrta_compensation", 0) for boxes in group)
    share = min(maximum, social + min(withheld, round(rate * min(compensation, base), 2)))
    return share, share, uncapped


def _rrta_bound(ledger: list[LedgerRecord], person: str, base: float, rate: float) -> _RailroadBound:
    """The most Topic 608 credits a railroad employee.

    Each employer's Social Security tax counts up to its rate on that
    employer's own Box 3 and 7 wages, as `compute_excess_ss_withholding`
    counts it. Tier 1 tax counts up to the same rate on that employer's own
    reported RRTA compensation, using the Social Security equivalent rate
    and base (26 USC 6413(c)(1)). The two count up to one annual maximum per
    employer (Topic 608: an employer's own over-withholding is that
    employer's to refund). The bound is their sum less one maximum.

    An employer's compensation is unread while any of its W-2s lacks one,
    which leaves its Tier 1 tax unknown between zero and the amount withheld.
    """
    forms = []
    for record in ledger:
        if record.skipped is not None or record.person != person:
            continue
        boxes = dict(record.key_boxes)
        if not _is_w2(record.form_type, boxes):
            continue
        # Preserve the ordinary Box 3/4/7 route for known W-2 box signals.
        # The RRTA categories require a W-2 or W-2c form designation; such a
        # record reports none, and asking for its compensation would loop.
        if _w2_form(record.form_type) is None:
            boxes.pop("rrta_tier1_tax_withheld", None)
            boxes["rrta_compensation"] = 0
        forms.append((record, boxes))
    railroad_eins = {_employer_ein(record) for record, boxes in forms if boxes.get("rrta_tier1_tax_withheld", 0)}
    # Every W-2 from a Tier 1 employer can hold part of its compensation.
    forms = [(record, boxes) for record, boxes in forms if _ss_wages(boxes) or boxes.get("ss_tax_withheld", 0)
             or boxes.get("rrta_tier1_tax_withheld", 0) or _employer_ein(record) in railroad_eins
             or (boxes.get("rrta_compensation", 0) and _employer_ein(record) is None)]
    if any(_ss_wages(boxes) == 0 and boxes.get("ss_tax_withheld", 0) > 0 for _, boxes in forms):
        raise ValueError("Review W-2 Boxes 3 and 7 for the reported Social Security withholding.")
    if any(_ss_wages(boxes) and "ss_tax_withheld" not in boxes for _, boxes in forms):
        raise ValueError("Review W-2 Box 4 for every employer before claiming the excess.")
    if any(_employer_ein(record) is None for record, _ in forms):
        raise ValueError(_review_employer_ein(person, railroad=True))
    maximum = round(base * rate, 2)
    # Every W-2 here has an EIN, so the EIN alone is the employer.
    employers: dict[str | None, list[tuple[LedgerRecord, dict]]] = {}
    for record, boxes in forms:
        employers.setdefault(_employer_ein(record), []).append((record, boxes))
    upper = lower = 0.0
    unread: list[LedgerRecord] = []
    limited: list[LedgerRecord] = []
    for group in employers.values():
        high, low, uncapped = _railroad_employer_share([boxes for _, boxes in group], maximum, base, rate)
        upper, lower = upper + high, lower + low
        # Ask only for a compensation that can move its employer's share.
        if low < high:
            unread += [record for record, boxes in group if "rrta_compensation" not in boxes]
        elif high < uncapped:
            limited += [record for record, _ in group]
    return _RailroadBound(max(0.0, round(upper - maximum, 2)), max(0.0, round(lower - maximum, 2)),
                          [record for record, _ in forms], unread, limited)


def _wage_base_and_rate(tax_law: dict) -> tuple[float, float]:
    from agents.lib.tax_computations._shared import _amount

    law = (tax_law.get("federal") or {}).get("social_security") or {}
    base = _amount(law.get("wage_base"), "cached Social Security wage base")
    if base <= 0:
        raise ValueError("Review the covered-year Social Security wage base.")
    rate = _amount(law.get("employee_rate"), "cached Social Security employee rate")
    if not 0 < rate < 1:
        raise ValueError("Review the covered-year Social Security employee rate.")
    return base, rate


def _joint_return(result: dict, profile: dict) -> bool:
    from agents.lib.tax_computations._shared import _normalize_filing_status

    # Both sources must say joint; a missing or disagreeing one is not joint.
    statuses = {_normalize_filing_status(status) for status in
                ((result.get("meta") or {}).get("filing_status"), profile.get("filing_status"))
                if isinstance(status, str) and status.strip()}
    return statuses == {"MFJ"}


def _foreign_tax_credit_checks(ledger: list[LedgerRecord], result: dict, profile: dict,
                               law: dict, statement_tax: float) -> list[str]:
    problems = []
    for number, record in enumerate(ledger, 1):
        if record.skipped is not None or not dict(record.key_boxes).get("foreign_tax_paid"):
            continue
        code = source_reconciliation.form_code(record.form_type)
        # A consolidated statement qualifies only as a consolidated Form 1099: a
        # foreign broker's "Consolidated Tax Certificate" is no U.S. payee statement.
        payee_statement = ("1099DIV" in code or "1099INT" in code
                           or ("1099" in code and source_reconciliation._consolidated(code))
                           or "K3" in code or ("K1" in code and "1041" in code))
        if not payee_statement or not record.source_sha256:
            problems.append(f"Document #{number} needs a source-bound qualified payee statement for foreign tax paid: "
                            f"{QUALIFIED_PAYEE_STATEMENTS}.")
    try:
        check_foreign_tax_credit(result, profile, law, statement_tax)
    except (ValueError, TypeError, OverflowError) as exc:
        problems.append(f"Foreign tax credit: {redact(exc)}")
    return problems


def _excess_ss_checks(ledger: list[LedgerRecord], result: dict, profile: dict,
                      tax_law: dict, *, employer_sources: dict[str, str] | None = None) -> list[str]:
    from agents.lib.tax_computations._shared import _amount

    form = result.get("form_1040") or {}
    try:
        claimed = _amount(form.get("schedule_3_line_11_excess_ss", 0), "Schedule 3 line 11")
        employees = _social_security_w2s(ledger)
        railroad = _rrta_people(ledger)
        joint = employees.get("joint", [])
        # Checked before anything is skipped: a spouse's W-2s on a separate
        # return, or W-2s with no employee, cannot support a credit at all.
        if ((joint and (claimed or sum(map(len, employees.values())) > 1))
                or (claimed and "joint" in railroad)
                or ((employees.get("spouse") or "spouse" in railroad) and not _joint_return(result, profile))):
            return ["Schedule 3 line 11 needs the employee on each W-2 used for Social Security or Tier 1 railroad tax."]
        if not claimed and not any(len(forms) > 1 for forms in employees.values()):
            return []
        base, rate = _wage_base_and_rate(tax_law)
        by_employee = {person: _person_excess(person, forms, base, rate)
                       for person, forms in employees.items() if person not in railroad}
        credit = round(sum(by_employee.values()), 2)
        if railroad and claimed < credit:
            return ["Schedule 3 line 11 is less than the other employee's supported Social Security credit."
                    + _rrta_note(ledger)]
        if not railroad and credit != round(claimed, 2):
            # Only an employee with two W-2s can have a credit an EIN would
            # reveal; a spouse's single W-2 without one is not the error.
            unverified = [person for person, forms in employees.items() if len(forms) > 1
                          and any(_employer_ein(record) is None for record, _ in forms)]
            if claimed > credit and unverified:
                raise ValueError(_review_employer_ein(unverified[0]))
            return ["Schedule 3 line 11 disagrees with the excess Social Security withholding "
                    "supported by each employee's W-2s." + _rrta_note(ledger)]
        # OCR can misread both Box b and Box c, splitting one employer in two.
        # Review every W-2 that supplies wages or tax for an employee's
        # positive credit or railroad bound. Even a W-2 with zero Box 4 can
        # change the wage cap for another W-2 from its employer. A zero
        # cannot be over-stated, so it needs no review.
        supporting = [record for person, amount in by_employee.items() if amount > 0
                      for record, _ in employees[person]]
        # Only a claim that includes railroad credit needs its EINs and upper
        # bound. The payments review still checks the worksheet.
        if railroad and claimed > credit:
            bounds = [_rrta_bound(ledger, person, base, rate) for person in sorted(railroad)]
            bound = round(credit + sum(found.upper for found in bounds), 2)
            if claimed > bound:
                # Ledger figures alone set the bound, so an employer review
                # cannot lift it. Re-reading a misread compensation can.
                limited = {record.file for found in bounds for record in found.limited}
                reread = (f" The RRTA compensation recorded on W-2 documents {_document_numbers(ledger, limited)} "
                          "limits the Tier 1 tax counted. If the claim is right, re-read it on the originals."
                          if limited else "")
                return ["Schedule 3 line 11 exceeds the employer-capped upper bound for Social Security "
                        "and Tier 1 railroad tax." + reread + _rrta_note(ledger)]
            # A claim within the bound that counts unread Tier 1 as zero needs
            # no compensation; only one above it rests on the unread amount.
            floor = round(credit + sum(found.lower for found in bounds), 2)
            unread = {record.file for found in bounds for record in found.unread} if claimed > floor else set()
            if unread:
                raise ValueError(f"Review original W-2 documents {_document_numbers(ledger, unread)} for the RRTA "
                                 "compensation from an employer that withheld Tier 1 railroad tax. Record the "
                                 "amount printed, or 0 where none is, before claiming the excess.")
            supporting += [record for found in bounds if found.upper for record in found.records]
        sources = employer_sources or {}
        unverified = [record for record in supporting if not _employer_source_reviewed(record, sources)]
        if unverified:
            # One outcome binds both paths, so both paths' forms are named
            # together. A railroad W-2 that cannot be bounded refuses first.
            numbers = {record.file: number for number, record in enumerate(ledger, 1)}
            named = {record.file for record in unverified}
            kept = [number for number, record in enumerate(ledger, 1) if record.file not in named
                    and _employer_source_reviewed(record, sources)]
            raise ValueError(_employer_review_message(unverified, numbers, kept))
    except (ValueError, TypeError, OverflowError) as exc:
        return [f"Schedule 3 line 11: {redact(exc)}"]
    return []


# New York's localities that withhold income tax, by name with its spacing
# and punctuation dropped: a row pairing one with another state's code would
# otherwise hide it from a computed New York return.
_NY_LOCALITY_NAMES = {"NYC", "NEWYORKCITY", "CITYOFNEWYORK", "NEWYORK", "YONKERS", "CITYOFYONKERS"}

# The dedicated route for a computed state's local tax, or why it has none.
_LOCAL_TAX_ROUTE = {
    "NY": ("route NYC tax to city_withholding_nyc and Yonkers tax to city_withholding_yonkers, "
           "the only New York localities that withhold income tax"),
    "CA": "California has no local income tax; re-read the box, and record an amount labelled SDI or CASDI as sdi_withheld",
    "NC": "North Carolina has no local income tax; re-read the box",
}


def _dedicated_returns(result: dict, profile: "dict | None") -> "dict[str, str]":
    """Each state whose dedicated return this run computes or the profile
    selects, mapped to its state-withholding category. Raises ValueError when
    the profile cannot say which return is selected."""
    from agents.lib.projection import _section_computed
    from agents.lib.tax_computations.state.registry import BY_SECTION
    computed, supported = {}, {}
    for category in CATEGORY_TARGETS:
        if not category.startswith("state_withholding_"):
            continue
        section, _ = _category_target(result, category)
        row = BY_SECTION[section]
        code = category.removeprefix("state_withholding_").upper()
        supported[code] = category
        if _section_computed(result, section, row.evidence_fields):
            computed[code] = category
    if isinstance(profile, dict):
        from agents.lib.capabilities import CapabilityError, _filing_state
        try:
            selected = _filing_state(profile)
        except (CapabilityError, ValueError):
            raise ValueError("unresolved filing state") from None
        # Dropping a selected state's entire result cannot turn its payment
        # into an external-state advisory. Generic estimates have no route.
        if selected in supported:
            computed[selected] = supported[selected]
    return computed


def _other_state_routing_checks(ledger: "list[LedgerRecord]", result: dict,
                                profile: "dict | None" = None) -> list[str]:
    """A selected/computed state's payment cannot be demoted to an advisory,
    and neither can a payment to one of its localities."""
    records = [rec for rec in ledger if rec.skipped is None
               and any(dict(rec.key_boxes).get(cat, 0) > 0 for cat in _BREAKDOWN_FIELDS)]
    if not records:
        return []
    try:
        computed = _dedicated_returns(result, profile)
    except ValueError:
        present = sorted({cat for rec in records for cat, amount in rec.key_boxes
                          if cat in _BREAKDOWN_FIELDS and amount > 0})
        return [f"{' and '.join(present)}: resolve the profile state/NY filing plan before choosing the payment's return"]
    errors = []
    for rec in records:
        boxes, doc = dict(rec.key_boxes), redact(rec.doc_id)
        # Validate here too for callers constructing typed records directly.
        try:
            states = _other_withholding_states(
                {"other_state_withholding_by_state": dict(rec.other_state_withholding_by_state)},
                boxes, "other_state_withholding record")
        except (TieOutError, TypeError, ValueError) as exc:
            errors.append(f"other_state_withholding ({doc}): {redact(exc)}")
            states = ()
        try:
            localities = _other_withholding_localities(
                {"other_local_withholding_by_locality": dict(rec.other_local_withholding_by_locality)},
                boxes, "other_local_withholding record")
        except (TieOutError, TypeError, ValueError) as exc:
            errors.append(f"other_local_withholding ({doc}): {redact(exc)}")
            localities = ()
        for state, amount in states:
            if amount > 0 and state in computed:
                route = computed[state]
                if state == "CA":
                    route += " for W-2, ca_1099_withholding for 1099/W-2G, or ca_592b_593_withholding for Forms 592-B/593"
                errors.append(f"other_state_withholding ({doc}): {state} return is selected or computed; "
                              f"re-read the source and route its withholding to {route}, not an advisory")
        named = {state for state, place in (key.split(":", 1) for key, amount in localities if amount > 0)
                 if "NY" in computed and re.sub(r"[^A-Z]", "", place.upper()) in _NY_LOCALITY_NAMES}
        if named - {"NY"}:
            errors.append(f"other_local_withholding ({doc}): a New York City or Yonkers locality under another "
                          f"state's code while the NY return is selected or computed; {_LOCAL_TAX_ROUTE['NY']}")
        for state in sorted({key.split(":", 1)[0] for key, amount in localities if amount > 0}):
            if state in computed:
                errors.append(f"other_local_withholding ({doc}): {state} return is selected or computed; "
                              f"{_LOCAL_TAX_ROUTE[state]}, not an advisory")
    return errors


def _w2g_sources(ledger: "list[LedgerRecord]", profile: dict) -> tuple[list, list]:
    records, years = [], []
    for rec in ledger:
        boxes = dict(rec.key_boxes)
        related = (rec.w2g_income is not None or is_w2g_form(rec.form_type)
                   or any(k in boxes for k in (GAMBLING_REPORTED, GAMBLING_WITHHOLDING)))
        if not related:
            continue
        if rec.skipped is not None:
            if any(k in boxes for k in (GAMBLING_REPORTED, GAMBLING_WITHHOLDING)):
                raise ValueError("a skipped W-2G cannot carry source categories")
            if rec.w2g_income is not None:
                source = validate_w2g_income(rec.w2g_income, boxes, skipped=True)
                years.append(source["tax_year"])
            continue
        source = validate_w2g_income(rec.w2g_income, boxes)
        records.append({"key_boxes": boxes, "w2g_income": source})
        years.append(source["tax_year"])
    if not years and (profile.get("flags") or {}).get("has_w2g") is True:
        raise ValueError("W-2G was reported at intake but has no reviewed source inventory")
    return records, years


def _covered_source_year(result: dict, profile: dict, years: list, label: str) -> int:
    result_year = (result.get("meta") or {}).get("tax_year")
    profile_year = profile.get("tax_year")
    if any(v is not None and type(v) is not int for v in (result_year, profile_year)):
        raise ValueError(f"{label} return years must be integers")
    if result_year is not None and profile_year is not None and result_year != profile_year:
        raise ValueError(f"{label} return/profile years disagree")
    year = result_year if result_year is not None else profile_year
    if type(year) is not int or any(source_year != year for source_year in years):
        raise ValueError(f"{label} source year must match the covered return year, including zero-income forms")
    return year


def derive_other_forms_withholding(ledger: "list[LedgerRecord]", result: dict, profile: dict) -> "dict | None":
    records, years = _w2g_sources(ledger, profile)
    sheet = result.get("other_forms_withholding")
    scaffold = (isinstance(sheet, dict) and sheet.get("remaining_withholding") is None
                and sheet.get("computed_tax_year") is None
                and not any(sheet.get(k) for k in ("w2g_withholding", "total")))
    positive = any(r["w2g_income"]["box_4"] for r in records)
    inactive = not positive and (sheet is None or scaffold)
    if not years and inactive:
        return None
    year = _covered_source_year(result, profile, years, "W-2G withholding")
    if inactive:
        return None
    if not isinstance(sheet, dict) or scaffold:
        raise ValueError("confirm remaining line25c withholding EXCLUDING W-2Gs, W-2s and 1099s, including zero")
    return compute_other_forms_withholding(tax_year=year, records=records,
        remaining_withholding=sheet.get("remaining_withholding"),
        remaining_withholding_confirmed=sheet.get("remaining_withholding_confirmed"))


def other_forms_withholding_differences(result: dict, built: "dict | None") -> list[str]:
    if built is None:
        return []
    fields = []
    stored = result.get("other_forms_withholding")
    if not ca_values_agree(stored, built):
        fields.append("other_forms_withholding")
    if not isinstance(stored, dict) or type(stored.get("computed_tax_year")) is not int:
        fields.append("other_forms_withholding.computed_tax_year")
    if not ca_values_agree((result.get("form_1040") or {}).get("line_25c_other_withholding"), built["total"]):
        fields.append("form_1040.line_25c_other_withholding")
    return fields


def _other_forms_withholding_checks(ledger: "list[LedgerRecord]", result: dict, profile) -> list[str]:
    try:
        built = derive_other_forms_withholding(ledger, result, profile or {})
        return ["Other-form withholding disagrees: " + f for f in other_forms_withholding_differences(result, built)]
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        return [f"Other-form withholding: {redact(exc)}"]


def rental_is_active(ledger, result: dict, profile: dict) -> bool:
    # An acknowledged rental outside the reviewed scope is prepared on external
    # worksheets, as the capability note says; deriving it would refuse forever.
    if "rental_income" in (profile.get("acknowledged_limitations") or []):
        from agents.lib.capabilities import _profile_state
        from agents.lib.tax_computations import ny_it203_plan
        from agents.lib.tax_computations.federal.rentals import rental_in_computed_scope
        if not rental_in_computed_scope(profile, _profile_state(profile), ny_it203_plan(profile)):
            return False
    return (profile.get("rental_return") is not None
        or (profile.get("flags") or {}).get("has_rental_income") is True
        or (profile.get("prior_year") or {}).get("rental_carryforward") is not None
        or any(rec.rental_source is not None or any(k.startswith("rental_") for k, _v in rec.key_boxes) for rec in ledger)
        or isinstance(result.get("schedule_e_rentals"), dict) and result["schedule_e_rentals"].get("computed_tax_year") is not None)


def derive_rental_workpaper(ledger, result: dict, profile: dict, tax_law: dict) -> "dict | None":
    """Independent reading, without trusting stored rental net or stale AGI."""
    if not rental_is_active(ledger, result, profile):
        return None
    from agents.lib.tax_computations.state.ca_nonresident import ca_540nr_plan
    if ca_540nr_plan(profile):
        raise ValueError("move-year rental passive/depreciation worksheets are outside the Form540NR path")
    from agents.lib.tax_computations.federal.rentals import compute_residential_rental_return
    from agents.lib.capabilities import _NO_INCOME_TAX_STATES, _profile_state
    from agents.lib.return_builder import ledger_income, _LINE_1Z_TERMS
    from agents.lib.tax_computations import ny_it203_plan
    state = _profile_state(profile)
    law_state = tax_law.get("state") or {}
    if ny_it203_plan(profile) or state not in _NO_INCOME_TAX_STATES | {"CA", "WA"}:
        raise ValueError("rental_income: this computed state needs its own reviewed rental conformity worksheets")
    expected_type = "graduated_income" if state == "CA" else "capital_gains_excise" if state == "WA" else "none"
    if law_state.get("code") != state or law_state.get("type") != expected_type:
        raise ValueError("rental state regime must match the covered return")
    year = _covered_source_year(result, profile, [tax_law.get("tax_year")], "rental")
    # A California return needs California's own basis, method and passive
    # limits; the federal-only path would copy federal results onto Form 540.
    if state == "CA" and not isinstance(law_state.get("rental"), dict):
        raise ValueError("a California rental needs the covered-year state.rental block (FTB 3885A/3801); fetch it via /tax-setup")
    other = derive_schedule1_other_workpaper(ledger, result, profile, include_rentals=False)
    government = derive_government_workpaper(ledger, result, profile, include_rentals=False)
    if other is None:
        raise ValueError("confirm remaining Schedule1 income EXCLUDING rentals, including zero")
    components = {**(result.get("form_1040") or {}), **ledger_income(ledger)}
    components["line_1z_total_wages"] = round(sum(_num(components.get(k, 0), "rental MAGI wages") for k in _LINE_1Z_TERMS), 2)
    records = [{"doc_id": rec.doc_id, "key_boxes": dict(rec.key_boxes), "rental_source": rec.rental_source}
               for rec in ledger if rec.rental_source is not None and rec.skipped is None]
    return compute_residential_rental_return(tax_year=year,
        filing_status=profile.get("filing_status"), plan=profile.get("rental_return"), source_records=records,
        opening=(profile.get("prior_year") or {}).get("rental_carryforward"),
        federal_law=(tax_law.get("federal") or {}).get("rental"),
        ca_law=law_state.get("rental") if state == "CA" else None,
        income_components=components, nonrental_schedule1_income=government["total"] if government else other["total"])


def rental_workpaper_differences(result: dict, built: "dict | None", *, require_review=True) -> list[str]:
    if built is None:
        return []
    out = []
    if not ca_values_agree(result.get("schedule_e_rentals"), built):
        out.append("schedule_e_rentals")
    if type((result.get("schedule_e_rentals") or {}).get("computed_tax_year")) is not int:
        out.append("schedule_e_rentals.computed_tax_year")
    if not ca_values_agree((result.get("form_1040") or {}).get("line_8_schedule1_other"), built["total_schedule1"]):
        out.append("form_1040.line_8_schedule1_other (rental settlement)")
    if require_review and built["related_forms_review_current"] is not True:
        out.append("rental_return.related_forms_review (refresh QBI, NIIT and income-dependent worksheets for related_forms_input_digest)")
    notes = (result.get("meta") or {}).get("limitations", [])
    if not isinstance(notes, list) or built["source_note"] not in notes:
        out.append("meta.limitations (residential rentals)")
    if isinstance(notes, list) and any(isinstance(n, str) and n.startswith("Residential rentals:") and n != built["source_note"] for n in notes):
        out.append("meta.limitations (stale residential rental disclosure)")
    return out


def _rental_checks(ledger, result: dict, profile, tax_law) -> list[str]:
    try:
        built = derive_rental_workpaper(ledger, result, profile or {}, tax_law or {})
        return ["Residential rentals disagree: " + field for field in rental_workpaper_differences(result, built)]
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, TieOutError) as exc:
        return [f"Residential rentals: {redact(exc)}"]


def _qtp_workpapers(ledger: "list[LedgerRecord]", result: dict) -> list[dict]:
    """Recompute each student and reconcile every distribution to a source form."""
    sources = {}
    for rec in ledger:
        if rec.skipped is not None:
            continue
        boxes = dict(rec.key_boxes)
        is_form = _QTP_FORM.search(source_reconciliation.form_code(rec.form_type)) is not None
        if not is_form and not ({QTP_GROSS, QTP_EARNINGS} & boxes.keys()):
            continue
        if not is_form or not {QTP_GROSS, QTP_EARNINGS} <= boxes.keys():
            raise ValueError("record both Form 1099-Q ledger categories, including zeros, on the source form")
        sources[rec.doc_id] = boxes

    built = []
    students = set()
    for row in qtp_student_rows(result):
        student_id = row.get("student_id")
        if not isinstance(student_id, str) or not student_id.strip() or student_id in students:
            raise ValueError("each coordinated Form 8863 row needs a unique student_id")
        students.add(student_id)
        computed = compute_qtp_coordination(
            qtp_qualified_expenses=row.get("qtp_qualified_expenses"),
            credit_qualified_expenses=row.get("credit_qualified_expenses"),
            tax_free_assistance=row.get("tax_free_assistance"), credit=row.get("credit"),
            credit_expenses_allocated=row.get("credit_expenses_allocated"),
            credit_on_return=row.get("credit_on_return"),
            aotc_eligible=row.get("aotc_eligible"), qtp_distributions=row.get("qtp_distributions"))
        if any(not ca_values_agree(row.get(key), value, exact=True) for key, value in computed.items()):
            raise ValueError("Form 8863 student QTP amounts disagree with the recomputed worksheet")
        for distribution in computed["qtp_distributions"]:
            boxes = sources.pop(distribution["doc_id"], None)
            if boxes is None or (boxes[QTP_GROSS], boxes[QTP_EARNINGS]) != (
                    distribution["box_1"], distribution["box_2"]):
                raise ValueError("each Form 8863 distribution must match one Form 1099-Q ledger row and its boxes 1 and 2")
        built.append(computed)
    if sources:
        raise ValueError("each Form 1099-Q needs a coordinated Form 8863 student row")
    return built


def _qtp_filing_status(result: dict, profile: dict) -> str:
    from agents.lib.tax_computations._shared import _normalize_filing_status

    meta = result.get("meta")
    statuses = {_normalize_filing_status(status) for status in
                ((meta if isinstance(meta, dict) else {}).get("filing_status"), profile.get("filing_status"))
                if status is not None}
    if len(statuses) != 1:
        raise ValueError("record one filing status in the profile and result.meta")
    return statuses.pop()


def _one_row_per_student(students: list) -> None:
    """Two rows for one person would claim two credits, which section 25A does not allow."""
    ids = [row.get("student_id") for row in students if isinstance(row, dict)]
    named = [value.strip() for value in ids if isinstance(value, str) and value.strip()]
    if len(students) > 1 and len(set(named)) != len(students):
        raise ValueError("give each student one row in form_8863.students, with a student_id of its own")


def _in_dollars(amount: float) -> float:
    """The amount as a return in whole dollars shows it: half a dollar goes up."""
    return float(math.floor(amount + 0.5))


def _ways_to_add(first: float, second: float) -> tuple[float, float, float]:
    """The sum in cents, the sum in whole dollars, and the sum of two whole-dollar lines."""
    total = round(first + second, 2)
    return total, _in_dollars(total), _in_dollars(first) + _in_dollars(second)


def _is_credit(recorded: object, credit: float) -> bool:
    """A credit in cents, or in whole dollars."""
    return ca_values_agree(recorded, credit) or ca_values_agree(recorded, _in_dollars(credit))


def _education_credit_check(result: dict, profile: dict, rows: "list[dict]") -> None:
    """Tie the credit the return claims to its students. `rows` are the coordinated 529 worksheets.

    An allocation is what the credit takes into account (Pub 970 ch. 7), and
    it raises the student's taxable earnings. So Form 8863 must be computed
    from form_8863.students, and an allocation the claimed credit cannot use
    is refused: none on an MFS return or past the phase-out, and no LLC
    expenses past the $10,000 the return's credit can take.
    """
    section = result.get("form_8863")
    if not isinstance(section, dict) or not section.get("students"):
        raise ValueError("record each student of the education credit in form_8863.students")
    magi = section.get("magi")
    credits = compute_education_credits(
        0 if magi is None else magi, _qtp_filing_status(result, profile), section["students"],
        no_refundable_aotc=section.get("no_refundable_aotc_checkbox") is True)
    claimed = [row for row in rows if row["qualified_expenses"] > 0]
    if claimed or credits["aotc_tentative"] or credits["llc_tentative"]:
        _one_row_per_student(section["students"])
        # Taxable 529 earnings raise AGI, so a MAGI from before them
        # leaves any student's credit too high, not only a 529 student's.
        agi = _get_num(result, "form_1040.line_11_agi")
        # A cent of slack, or line 11 rounded half up to whole dollars, as
        # the Form 8962 MAGI floor allows; the difference is rounded, as a
        # float cent is not exact.
        if magi is None or agi is None or (round(agi - magi, 2) > 0.01 and magi != math.floor(agi + 0.5)):
            raise ValueError("form_8863.magi must be recorded and at least Form 1040 line 11")
    # The Credit Limit Worksheet can only lower the nonrefundable credit.
    nonrefundable = _get_num(section, "nonrefundable_credit_schedule3_line3") or 0.0
    if not ca_values_agree(section.get("nonrefundable_credit_schedule3_line3") or 0.0, nonrefundable):
        raise ValueError("form_8863.nonrefundable_credit_schedule3_line3 must be a number")
    if (any(not _is_credit(section.get(key, 0), credits[value]) for key, value in (
            ("aotc_tentative", "aotc_tentative"), ("llc_tentative", "llc_tentative"),
            ("refundable_aotc_line29", "refundable_aotc")))
            or not _is_credit(_get_num(result, "form_1040.line_29_refundable_aotc") or 0.0, credits["refundable_aotc"])
            or round(nonrefundable, 2) > max(_ways_to_add(credits["aotc_nonrefundable"], credits["llc_after_phaseout"]))):
        raise ValueError("compute Form 8863 from form_8863.students, coordinated rows included, "
                         "and carry its line 29 to Form 1040")
    carried = _get_num(result, "form_1040.line_20_schedule3_line8") or 0.0
    # The foreign tax credit is the other Schedule 3 credit that a return records on a line of its own.
    foreign = _get_num(result, "form_1040.schedule_3_line_1_foreign_tax_credit") or 0.0
    if round(carried - min(_ways_to_add(nonrefundable, foreign)), 2) < 0:
        raise ValueError("carry the education credit of Schedule 3 line 3 to Form 1040 line 20, beside the foreign tax credit")
    if not claimed:
        return
    if not credits["allowed"] or credits["phase_out_ratio"] == 0:
        raise ValueError("this return allows no education credit; allocate no QTP expenses to one")
    pool = round(sum(entry["expenses_used"] for entry in credits["assignment"] if entry["credit"] == "LLC"), 2)
    if pool > _LLC_EXPENSE_CAP and any(row["credit"] == "LLC" for row in claimed):
        raise ValueError(f"the return's LLC expenses total {pool:,.2f}, {pool - _LLC_EXPENSE_CAP:,.2f} over "
                         "the $10,000 limit: lower the 529 students' LLC allocations by that, or to zero")


def _qtp_checks(ledger: "list[LedgerRecord]", result: dict, profile: dict) -> list[str]:
    from agents.lib.capabilities import CapabilityError, _filing_state

    try:
        rows = _qtp_workpapers(ledger, result)
        if rows:
            _education_credit_check(result, profile, rows)
        if any(row["qtp_over_distribution_on_return"] for row in rows):
            try:
                state = _filing_state(profile)
            except CapabilityError:
                raise ValueError("unresolved filing state") from None
            # The state test the ca_other_taxes capability rule applies.
            flags = profile.get("flags")
            if state == "CA" and not (isinstance(flags, dict) and flags.get("ca_has_other_taxes") is True):
                return ["QTP over-distribution: set flags.ca_has_other_taxes for FTB 3805P review"]
    except (ValueError, TypeError, OverflowError) as exc:
        return [f"Form 1099-Q: {redact(exc)}"]
    return []


def _form_8863_checks(result: dict, profile: dict) -> list[str]:
    """An education credit without a 529 plan. With one, `_qtp_checks` makes the same check."""
    try:
        section = result.get("form_8863")
        figures = [section.get(key) for key in (
            "aotc_tentative", "llc_tentative", "refundable_aotc_line29", "nonrefundable_credit_schedule3_line3",
        )] if isinstance(section, dict) else []
        form = result.get("form_1040")
        figures.append(form.get("line_29_refundable_aotc") if isinstance(form, dict) else None)
        students = section.get("students") if isinstance(section, dict) else None
        # A student with expenses for a credit counts too: a credit nobody worked out would be lost.
        figures += [row.get("qualified_expenses") for row in students or [] if isinstance(row, dict)
                    and row.get("credit", "") is not None and row.get("credit_on_return") is not False]
        if any(figure not in (None, 0) for figure in figures) and not qtp_student_rows(result):
            _education_credit_check(result, profile, [])
    except (ValueError, TypeError, OverflowError) as exc:
        return [f"Form 8863: {redact(exc)}"]
    return []


def schedule1_other_is_scaffold(sheet: object) -> bool:
    """The Schedule 1 workpaper as tax-setup ships it, with nothing recorded.

    Without a source that makes it active, the builder leaves it untouched,
    whatever its confirmation flags say."""
    return (isinstance(sheet, dict) and sheet.get("remaining_income") is None
            and sheet.get("computed_tax_year") is None
            # Zeros and nulls are placeholders; an amount is a claim to settle.
            and not any(sheet.get(k) for k in (MISC_OTHER, GAMBLING_REPORTED, "gambling_income", "gambling_business_gross",
                                               "schedule_1_line_3_business_income", "total")))


def derive_schedule1_other_workpaper(ledger: "list[LedgerRecord]", result: dict, profile: dict, *, include_rentals=True) -> "dict | None":
    """Tracked non-benefit income plus a separately confirmed remainder."""
    records, source_years = [], []
    for rec in ledger:
        boxes = dict(rec.key_boxes)
        related = (rec.misc_income is not None or MISC_OTHER in boxes
                   or "1099MISC" in re.sub(r"[^a-zA-Z0-9]", "", rec.form_type).upper())
        if not related:
            continue
        if rec.skipped is not None:
            if rec.misc_income is not None:
                included_in = ((rec.source_form or {}).get("included_in")
                               if source_reconciliation._base_form(rec.form_type) == "1099MISC" else None)
                source = validate_misc_income(rec.misc_income, boxes, skipped=True, included_in=included_in)
                source_years.append(source["tax_year"])
            continue
        source = validate_misc_income(rec.misc_income, boxes)
        source_years.append(source["tax_year"])
        records.append({"key_boxes": boxes, "misc_income": rec.misc_income})
    if not source_years and (profile.get("flags") or {}).get("has_1099_misc") is True:
        raise ValueError("1099-MISC was reported at intake but has no reviewed source inventory")
    w2g_records, w2g_years = _w2g_sources(ledger, profile)
    source_years.extend(w2g_years)
    sheet = result.get("schedule_1_other_income")
    scaffold = schedule1_other_is_scaffold(sheet)
    positive = any(dict(r["key_boxes"]).get(MISC_OTHER, 0) for r in records)
    positive = positive or any(r["w2g_income"]["box_1"] or r["w2g_income"]["schedule_1_income"]
        or r["w2g_income"]["schedule_c_gross"] or r["w2g_income"]["income_method"] == "reviewed_worksheet"
        for r in w2g_records)
    qtp_taxable = round(sum(row["qtp_taxable_earnings_on_return"]
                            for row in _qtp_workpapers(ledger, result)), 2)
    rentals = rental_is_active(ledger, result, profile)
    business_net = schedule_c.schedule_c_net(result, profile)
    inactive = not positive and not qtp_taxable and not rentals and business_net is None and (sheet is None or scaffold)
    if not source_years and inactive:
        return None
    year = _covered_source_year(result, profile, source_years, "Schedule1")
    if inactive:
        return None
    if not isinstance(sheet, dict) or scaffold:
        raise ValueError("confirm remaining Schedule1 income, excluding separately computed business income, rentals, MISC, W-2G, QTP earnings and benefits")
    if business_net is not None and sheet.get("schedule_c_excluded_from_remaining") is not True:
        raise ValueError("confirm remaining Schedule1 income excluding Schedule C line 31, including zero")
    if rentals and sheet.get("rentals_excluded_from_remaining") is not True:
        raise ValueError("reconfirm remaining Schedule1 income EXCLUDING computed rentals; do not retain an old manual rental net")
    if qtp_taxable and sheet.get("qtp_earnings_excluded_from_remaining") is not True:
        raise ValueError("confirm remaining Schedule1 income excluding taxable QTP earnings, including zero")
    built = compute_schedule1_other(tax_year=year, records=records,
        remaining_income=sheet.get("remaining_income"),
        remaining_income_confirmed=sheet.get("remaining_income_confirmed"),
        w2g_records=w2g_records, w2g_excluded_from_remaining=sheet.get("w2g_excluded_from_remaining", False))
    if business_net is not None:
        built["schedule_c_excluded_from_remaining"] = True
        built["schedule_1_line_3_business_income"] = business_net
        built["total"] = round(built["total"] + business_net, 2)
    if qtp_taxable:
        built["qtp_earnings_excluded_from_remaining"] = True
        built["qtp_taxable_earnings_on_return"] = qtp_taxable
        built["total"] = round(built["total"] + qtp_taxable, 2)
    if rentals:
        built["rentals_excluded_from_remaining"] = True
        if include_rentals:
            stored = result.get("schedule_e_rentals") or {}
            amount = ((stored.get("federal") or {}).get("schedule_e_line26"))
            from agents.lib.tax_computations.federal.government_benefits import _money
            built["rental_income"] = _money(amount, "computed rental ScheduleE net", signed=True)
            built["total"] = round(built["total"] + built["rental_income"], 2)
    return built


def schedule1_other_differences(result: dict, built: "dict | None", government: "dict | None") -> list[str]:
    notes = (result.get("meta") or {}).get("limitations", [])
    if not isinstance(notes, list) or any(not isinstance(n, str) for n in notes):
        if built is not None:
            raise ValueError("Schedule1 workpapers require meta.limitations to be disclosure strings")
        return []
    note = built.get("source_note") if built is not None else None
    disclosures = []
    if note and note not in notes:
        disclosures.append("meta.limitations (gambling income worksheet)")
    if any(n.startswith("W-2G income:") and n != note for n in notes):
        disclosures.append("meta.limitations (stale gambling income worksheet)")
    if built is None:
        return disclosures
    out = disclosures
    stored = result.get("schedule_1_other_income")
    if not ca_values_agree(stored, built):
        out.append("schedule_1_other_income")
    if not isinstance(stored, dict) or type(stored.get("computed_tax_year")) is not int:
        out.append("schedule_1_other_income.computed_tax_year")
    total = government["total"] if government is not None else built["total"]
    if not ca_values_agree((result.get("form_1040") or {}).get("line_8_schedule1_other"), total):
        out.append("form_1040.line_8_schedule1_other")
    return out


def _schedule1_other_checks(ledger: "list[LedgerRecord]", result: dict, profile) -> list[str]:
    try:
        built = derive_schedule1_other_workpaper(ledger, result, profile or {})
        government = derive_government_workpaper(ledger, result, profile or {}) if built is not None else None
        return ["Schedule1 other income disagrees: " + field
                for field in schedule1_other_differences(result, built, government)]
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        return [f"Schedule1 other income: {redact(exc)}"]


def government_workpaper_is_scaffold(sheet: object) -> bool:
    """The government-benefits workpaper as tax-setup ships it: no 1099-G
    source has made it active, so the builder leaves it untouched and prices
    line 8 without it, whatever its other fields hold."""
    return (isinstance(sheet, dict) and sheet.get("other_income") is None
            and sheet.get("computed_tax_year") is None
            and not any(sheet.get(k) for k in ("unemployment_gross", "family_leave_gross", "total")))


def derive_government_workpaper(ledger: "list[LedgerRecord]", result: dict, profile: dict, *, include_rentals=True) -> "dict | None":
    """The additional Schedule1 source-to-income check; legacy no-benefit path stays manual."""
    records = []
    for rec in ledger:
        boxes = dict(rec.key_boxes)
        related = (rec.government_benefits is not None or any(k in boxes for k in BENEFIT_CATEGORIES)
                   or "1099G" in re.sub(r"[^a-zA-Z0-9]", "", rec.form_type).upper())
        if rec.skipped is not None:
            if rec.government_benefits is not None or any(k in boxes for k in BENEFIT_CATEGORIES):
                raise ValueError("a skipped benefits record cannot carry amounts or source facts")
            continue
        if related:
            records.append({"key_boxes": boxes, "government_benefits": rec.government_benefits})
    sheet = result.get("schedule_1_government_benefits")
    flags = profile.get("flags") or {}
    if not records and flags.get("has_1099g_benefits") is True:
        raise ValueError("government benefits were reported at intake but have no source ledger record")
    scaffold = government_workpaper_is_scaffold(sheet)
    if not records and (sheet is None or scaffold):
        return None
    result_year = (result.get("meta") or {}).get("tax_year")
    profile_year = profile.get("tax_year")
    if any(v is not None and type(v) is not int for v in (result_year, profile_year)):
        raise ValueError("government benefit return years must be integers")
    if result_year is not None and profile_year is not None and result_year != profile_year:
        raise ValueError("government benefit return/profile years disagree")
    year = result_year if result_year is not None else profile_year
    positive = any(dict(r["key_boxes"]).get(k, 0) for r in records for k in BENEFIT_CATEGORIES)
    # Any 1099-G record satisfied the intake flag, so a refund-only form
    # stood in for the unemployment form that never reached documents/.
    if not positive and flags.get("has_1099g_benefits") is True:
        raise ValueError("government benefits were reported at intake but no source record carries a benefit amount")
    # With no benefit, an unconfirmed copy of line 8 is not a figure to
    # restore: keep following line 8 rather than reverting a later edit.
    unconfirmed = isinstance(sheet, dict) and sheet.get("other_income_confirmed") is not True
    other_sheet = derive_schedule1_other_workpaper(ledger, result, profile, include_rentals=include_rentals)
    if other_sheet is not None:
        other, confirmed = other_sheet["total"], True
    elif sheet is None or scaffold or (not positive and unconfirmed):
        if positive:
            raise ValueError("record and confirm Schedule1 income EXCLUDING these government benefits, including zero")
        other = (result.get("form_1040") or {}).get("line_8_schedule1_other")
        confirmed = False
    elif isinstance(sheet, dict):
        other, confirmed = sheet.get("other_income"), sheet.get("other_income_confirmed")
    else:
        raise ValueError("schedule_1_government_benefits must be an object or absent")
    from agents.lib.tax_computations import ny_it203_plan, ca_540nr_plan
    from agents.lib.tax_computations.state.registry import selected_ca_return
    from agents.lib.projection import _ca_section_computed
    address = profile.get("address") or {}
    require_ca = (isinstance(address, dict) and isinstance(address.get("state"), str)
                  and address["state"].strip().upper() == "CA" and not ny_it203_plan(profile))
    require_ca = require_ca or _ca_section_computed(result)
    require_ca = require_ca or bool(ca_540nr_plan(profile)) or selected_ca_return(result) == "540NR"
    built = compute_government_benefits(tax_year=year, records=records, other_income=other,
        other_income_confirmed=confirmed, require_ca=require_ca)
    # Schedule 1 line 7: only a filer who does not itemize nets contributions
    # to a governmental UI program; an itemizer takes them on Schedule A.
    if built["unemployment_contribution_reduction"] and (result.get("schedule_a") or {}).get("use_itemized") is True:
        raise ValueError("an itemizer deducts UI program contributions on Schedule A, not on Schedule 1 line 7")
    built["computed_tax_year"] = year
    return built


def government_workpaper_differences(result: dict, built: "dict | None") -> list[str]:
    notes = (result.get("meta") or {}).get("limitations", [])
    if not isinstance(notes, list) or any(not isinstance(n, str) for n in notes):
        if built is not None:
            raise ValueError("government benefits require meta.limitations to be disclosure strings")
        return []
    out = []
    note = built.get("source_note") if built is not None else None
    if built is not None:
        if not ca_values_agree(result.get("schedule_1_government_benefits"), built):
            out.append("schedule_1_government_benefits")
        stored = result.get("schedule_1_government_benefits") or {}
        if type(stored.get("computed_tax_year")) is not int:
            out.append("schedule_1_government_benefits.computed_tax_year")
        if not ca_values_agree((result.get("form_1040") or {}).get("line_8_schedule1_other"), built["total"]):
            out.append("form_1040.line_8_schedule1_other")
        if note and note not in notes:
            out.append("meta.limitations (government benefits)")
    if any(n.startswith("Government benefits:") and n != note for n in notes):
        out.append("meta.limitations (stale government benefits disclosure)")
    return out


def _government_income_checks(ledger: "list[LedgerRecord]", result: dict, profile) -> list[str]:
    try:
        built = derive_government_workpaper(ledger, result, profile or {})
        return ["Government benefits disagree: " + field for field in government_workpaper_differences(result, built)]
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        return [f"Government benefits: {redact(exc)}"]


def ca_values_agree(was, value, *, exact: bool = False) -> bool:
    """Monetary workpapers, with exact mode for form rates and source proof."""
    if isinstance(value, bool):
        return isinstance(was, bool) and was == value
    if isinstance(value, (int, float)):
        try:
            return (not isinstance(was, bool) and isinstance(was, (int, float))
                    and math.isfinite(was) and (float(was) == float(value) if exact
                        else round(float(was), 2) == round(float(value), 2)))
        except OverflowError:
            return False
    if isinstance(value, dict):
        return (isinstance(was, dict) and set(was) == set(value)
                and all(ca_values_agree(was[k], v, exact=exact) for k, v in value.items()))
    if isinstance(value, list):
        return (isinstance(was, list) and len(was) == len(value)
                and all(ca_values_agree(a, b, exact=exact) for a, b in zip(was, value)))
    return type(was) is type(value) and was == value


def derive_ca_schedule_ca(ledger: "list[LedgerRecord]", result: dict, profile: dict,
                          tax_law: dict, *, section_key: str | None = None) -> dict:
    """One source-to-worksheet reading shared by the builder and tie-out."""
    result_year = (result.get("meta") or {}).get("tax_year")
    profile_year = profile.get("tax_year")
    if any(value is not None and type(value) is not int for value in (result_year, profile_year)):
        raise ValueError("CA return years must be integers")
    if result_year is not None and profile_year is not None and result_year != profile_year:
        raise ValueError("CA investment source/return years disagree")
    year = result_year if result_year is not None else profile_year
    if section_key is None:
        from agents.lib.tax_computations.state.registry import ca_section_key, selected_ca_return
        section_key = ca_section_key(selected_ca_return(result) or "540")
    ca = result.get(section_key) or {}
    adjustments = ca.get("schedule_ca_adjustments")
    flags = profile.get("flags")
    if not isinstance(adjustments, dict) or not isinstance(flags, dict):
        raise ValueError("CA adjustments and explicit screening answers are required")
    investment_records = []
    relevant = set(CA_INVESTMENT_COMPONENTS) | {"taxable_interest", "tax_exempt_interest", "ordinary_dividends"}
    for rec in ledger:
        if rec.skipped is not None:
            continue
        boxes = dict(rec.key_boxes)
        if rec.ca_investments is not None or any(boxes.get(k, 0) for k in relevant):
            if rec.ca_investments is None:
                raise ValueError("re-read investment sources: a California return needs ca_investments, with the interest and dividends of each document split, "
                                 "zeros included (tax-parse, California investments)")
            investment_records.append({"key_boxes": boxes, "ca_investments": rec.ca_investments})
    federal = result.get("form_1040") or {}
    ss = _ca_input(federal.get("line_6b_taxable_ss", 0), "federally taxable Social Security")
    if any(dict(r.key_boxes).get("ss_benefits", 0) > 0 for r in ledger if r.skipped is None) \
            and "line_6b_taxable_ss" not in federal:
        raise ValueError("work the federal taxable Social Security amount before its CA subtraction")
    refund_records = [dict(r.key_boxes)["state_refund_1099g"] for r in ledger
                      if r.skipped is None and "state_refund_1099g" in dict(r.key_boxes)]
    refund = federal.get("taxable_state_refund")
    if refund_records or flags.get("has_1099g_state_refund") is True or refund is not None:
        refund = _ca_input(refund, "federally taxable state refund")
        if federal.get("taxable_state_refund_worksheet_confirmed") is not True:
            raise ValueError("confirm the federal state-refund tax-benefit worksheet, including a worked zero")
        if refund_records and refund > sum(refund_records) + .005:
            raise ValueError("federally taxable state refund exceeds its source refunds")
    else:
        refund = 0.0
    other_flag = flags.get("ca_has_other_schedule_ca_adjustments")
    if type(other_flag) is not bool:
        raise ValueError("answer ca_has_other_schedule_ca_adjustments explicitly")
    other_add = _ca_input(adjustments.get("other_additions"), "other CA additions")
    other_sub = _ca_input(adjustments.get("other_subtractions"), "other CA subtractions")
    confirmed = adjustments.get("other_adjustments_confirmed")
    if type(confirmed) is not bool:
        raise ValueError("other_adjustments_confirmed must be an explicit boolean")
    if (other_add or other_sub) and not other_flag:
        raise ValueError("other CA adjustments contradict their screening answer")
    if other_flag and not confirmed:
        raise ValueError("confirm the separately worked other CA adjustments, including a worked zero")
    # CA does not conform to section 223: the federal deduction (Form 8889
    # line 13) comes back in full, and the employer add-back is line 9's
    # W-2 box 12 code W amount, so the typed figure must agree with it.
    hsa = result.get("form_8889_hsa")
    if hsa is not None and not isinstance(hsa, dict):
        raise ValueError("form_8889_hsa must be an object")
    hsa_deduction = _ca_input((hsa or {}).get("line_13_hsa_deduction", 0), "Form 8889 line 13 HSA deduction")
    if hsa:
        employer = _ca_input(hsa.get("line_9_employer_contributions", 0), "Form 8889 line 9")
        if abs(_ca_input(adjustments.get("hsa_employer_addback"), "HSA employer addback") - employer) > .005:
            raise ValueError("hsa_employer_addback must equal Form 8889 line 9 employer contributions")
    state = tax_law.get("state") or {}
    law_year = tax_law.get("tax_year", year)
    if state.get("code") != "CA" or type(law_year) is not int or law_year != year:
        raise ValueError("Schedule CA needs the covered-year California law block")
    schedule = state.get("schedule_ca") or {}
    government = derive_government_workpaper(ledger, result, profile)
    w2g_records, _ = _w2g_sources(ledger, profile)
    lottery = compute_w2g_totals(tax_year=year, records=w2g_records)["ca_lottery_income"] if w2g_records else 0
    rental = derive_rental_workpaper(ledger, result, profile, tax_law)
    built = compute_ca_schedule_ca(tax_year=year, investment_records=investment_records,
        fund_asset_minimum=schedule.get("fund_asset_minimum"), taxable_social_security=ss,
        taxable_state_refund=refund, other_additions=other_add, other_subtractions=other_sub,
        hsa_deduction_addback=hsa_deduction,
        taxable_unemployment=government["unemployment_taxable"] if government else 0,
        taxable_ca_family_leave=government["ca_family_leave_exempt"] if government else 0,
        ca_family_line_7=government["ca_family_leave_line_7"] if government else 0,
        ca_lottery_winnings=lottery,
        rental_addition=rental["ca_addition"] if rental else 0,
        rental_subtraction=rental["ca_subtraction"] if rental else 0,
        **{k: adjustments.get(k) for k in ("hsa_employer_addback", "hsa_interest_addback", "hsa_dividend_addback")})
    for key, field in (("ca_has_us_obligation_income", "has_us_obligation_income"),
                       ("ca_has_nonca_muni_interest", "has_nonca_muni_interest")):
        if type(flags.get(key)) is not bool or flags[key] != built[field]:
            raise ValueError(f"answer {key} and reconcile it with the source investment components")
    built["other_adjustments_confirmed"] = confirmed
    return built


def _ca_schedule_checks(ledger: "list[LedgerRecord]", result: dict, profile, tax_law) -> list[str]:
    from agents.lib.projection import _ca_section_computed
    from agents.lib.tax_computations import ny_it203_plan
    from agents.lib.tax_computations.state.ca_nonresident import ca_540nr_plan
    from agents.lib.tax_computations.state.registry import selected_ca_return, ca_section_key
    profile = profile if isinstance(profile, dict) else {}
    address = profile.get("address") or {}
    try:
        nr_plan = ca_540nr_plan(profile)
        selected_form = selected_ca_return(result)
        selected = bool(nr_plan) or (isinstance(address, dict) and isinstance(address.get("state"), str)
                    and address["state"].strip().upper() == "CA"
                    and not ny_it203_plan(profile))
        section = ca_section_key("540NR" if nr_plan else selected_form or "540")
    except ValueError:
        return ["CA Schedule CA: resolve the malformed NY filing plan before selecting state adjustments"]
    if not selected and selected_form != "540NR" and not _ca_section_computed(result):
        return []
    ca = result.get(section)
    if not isinstance(ca, dict):
        return [f"CA Schedule CA: selected California return has no {section} section"]
    if (type(ca.get("computed_tax_year")) is not int
            and not any(r.ca_investments is not None or any(dict(r.key_boxes).get(k, 0)
                        for k in CA_INVESTMENT_COMPONENTS) for r in ledger if r.skipped is None)):
        return []
    try:
        built = derive_ca_schedule_ca(ledger, result, profile or {}, tax_law or {}, section_key=section)
    except (ValueError, TypeError, AttributeError, OverflowError) as exc:
        return [f"CA Schedule CA: {redact(exc)}"]
    if not ca_values_agree(ca.get("schedule_ca_adjustments"), built):
        return ["CA Schedule CA: adjustments/workpaper disagree with the source components and federal taxable amounts"]
    return []


def _ca_5805_checks(ledger, result: dict, profile, tax_law) -> list[str]:
    """Independently rebuild computed CA returns before any federal waiver."""
    from agents.lib.return_builder import build_california, california_differences, Blocked
    from agents.lib.projection import _ca_section_computed
    from agents.lib.tax_computations.state.ca_nonresident import ca_540nr_plan
    from agents.lib.tax_computations.state.registry import selected_ca_return
    try:
        if ca_540nr_plan(profile or {}) or selected_ca_return(result) == "540NR":
            built = build_california(result, tax_law or {}, ledger, profile or {})
            if not built or california_differences(result, built):
                return ["CA Form540NR: source allocation, review, arithmetic, FTB5805, credits or disclosures disagree; rebuild the return"]
            return []
    except (Blocked, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        return [f"CA Form540NR: {redact(exc)}"]
    ca = result.get("california_540")
    if not isinstance(ca, dict) or (not _ca_section_computed(result)
            and ca.get("computed_tax_year") is None and ca.get("ftb_5805") is None):
        return []
    try:
        built = build_california(result, tax_law or {}, ledger, profile or {})
        differences = california_differences(result, built)
    except (Blocked, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        return [f"CA FTB5805: {redact(exc)}"]
    if differences:
        return ["CA FTB5805/Form540: checked workpaper, source inputs, settlement or disclosure disagree; rebuild the CA return"]
    return []


def _ca_owner_credit_checks(ledger, result: dict, profile, tax_law) -> list[str]:
    """Recompute allowable credits even when the checked builder was omitted."""
    from agents.lib.return_builder import ca_credit_inputs, ca_values_agree, _tax_year, ReturnBuilderError
    from agents.lib.tax_computations.state.ca_credits import compute_ca_credit_order
    if not isinstance(profile, dict):
        return []
    from agents.lib.tax_computations.state.ca_nonresident import ca_540nr_plan
    from agents.lib.tax_computations.state.registry import selected_ca_return
    from agents.lib.tax_computations.state.ny_nonresident import ny_it203_plan
    try:
        if ca_540nr_plan(profile) or selected_ca_return(result) == "540NR":
            return []  # The independent NR constructor checks these with source TMT/proration.
        address = profile.get("address") or {}
        if str(address.get("state", "")).strip().upper() != "CA":
            return []
        if ny_it203_plan(profile):
            return []
        year = (result.get("meta") or {}).get("tax_year") or profile.get("tax_year")
        inputs = ca_credit_inputs(profile, ledger, (tax_law or {}).get("state") or {}, year)
        if inputs is None:
            return []
        ca = result.get("california_540") or {}
        p = ca.get("schedule_p") or {}
        expected = compute_ca_credit_order(regular_tax=ca.get("line_31"),
            exemption_credits=ca.get("line_32"), form540_line35=ca.get("line_35"),
            tentative_minimum_tax=p.get("ca_tmt"), dependent_care=ca.get("line_40"),
            renters_credit=ca.get("line_46"), tax_year=_tax_year(result, profile),
            new_deferral_credit=p.get("iso_credit_generated"), **inputs)
        if (not ca_values_agree(ca.get("credit_workpaper"), expected)
                or not ca_values_agree(ca.get("ftb_3804_cr"), expected["ftb_3804_cr"])
                or not ca_values_agree(p.get("ftb_3510"), expected["ftb_3510"])
                or any(not ca_values_agree(ca.get(key), expected[key]) for key in ("line_43", "line_44", "line_45"))):
            raise ValueError("FTB3510/3804-CR, Schedule P order, claimed credits or vintage carryovers disagree; rebuild the return")
    except (ValueError, TypeError, KeyError, AttributeError, ReturnBuilderError) as exc:
        return [f"CA owner credits: {redact(exc)}"]
    return []


def _ca_return_checks(result: dict, profile: "dict | None", refund_recorded: bool,
                      tolerance: float) -> list[str]:
    """CA subtractions and carried AMT credit cannot vanish behind an acknowledgement."""
    profile = profile if isinstance(profile, dict) else {}
    from agents.lib.tax_computations.state.ca_nonresident import ca_540nr_plan
    from agents.lib.tax_computations.state.registry import selected_ca_return
    try:
        if ca_540nr_plan(profile) or selected_ca_return(result) == "540NR":
            return []  # NR source columns/credits are independently rebuilt by _ca_5805_checks.
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return [f"CA return selection: {redact(exc)}"]
    flags = profile.get("flags") if isinstance(profile.get("flags"), dict) else {}
    prior = profile.get("prior_year") if isinstance(profile.get("prior_year"), dict) else {}
    carried = _get_num({"prior": prior}, "prior.ca_amt_credit_carryforward")
    expected_credit = flags.get("ca_has_amt_credit") is True or bool(carried and carried > 0)
    ca = result.get("california_540")
    if not isinstance(ca, dict):
        from agents.lib.tax_computations.state.ny_nonresident import ny_it203_plan
        address = profile.get("address") if isinstance(profile.get("address"), dict) else {}
        try:
            ca_profile = (isinstance(address.get("state"), str)
                          and address["state"].strip().upper() == "CA" and not ny_it203_plan(profile))
        except ValueError:
            return ["CA return: reconcile the malformed NY filing plan before deciding whether the CA worksheets apply"]
        if not ca_profile:
            return []
        # Keep checking the federal amounts even when the entire CA section was
        # dropped. A missing section cannot waive a required subtraction.
        ca = {}
    errors = []
    federal = result.get("form_1040") if isinstance(result.get("form_1040"), dict) else {}
    ss = _get_num(result, "form_1040.line_6b_taxable_ss") or 0
    refund = _get_num(result, "form_1040.taxable_state_refund")
    if refund_recorded or flags.get("has_1099g_state_refund") is True or (refund and refund > 0):
        if (refund is None or refund < 0
                or federal.get("taxable_state_refund_worksheet_confirmed") is not True):
            errors.append("CA state refund: record the federally taxable amount from a confirmed tax-benefit worksheet, including a worked zero")
    expected_subtractions = 0.0
    adjustments = ca.get("schedule_ca_adjustments")
    for label, expected, field in (
            ("Social Security", ss, "taxable_social_security_subtraction"),
            ("state refund", refund or 0, "taxable_state_refund_subtraction")):
        actual = _get_num(ca, f"schedule_ca_adjustments.{field}")
        present = isinstance(adjustments, dict) and field in adjustments
        # An omitted zero is harmless; a present gross benefit/refund is not.
        # Even a worked federal zero must not become a state subtraction.
        if (expected > 0 or present) and (actual is None or abs(actual - expected) > tolerance):
            errors.append(f"CA {label}: Schedule CA subtraction must equal the federally taxable amount, regardless of screening answers")
        expected_subtractions += expected
    total_subs = _get_num(ca, "schedule_ca_adjustments.total_subtractions")
    if expected_subtractions > 0 and (total_subs is None or total_subs + tolerance < expected_subtractions):
        errors.append("CA Schedule CA: total_subtractions omits taxable Social Security or the taxable state refund")
    p = ca.get("schedule_p")
    if not expected_credit and not (isinstance(p, dict) and p.get("ftb3510_credit_available") is not None):
        return errors
    if not isinstance(p, dict) or p.get("ftb3510_worksheet_confirmed") is not True:
        errors.append("CA AMT credit: a confirmed worked FTB 3510 is required, including a worked zero; acknowledgement cannot waive it")
        return errors
    values = {k: _get_num(p, k) for k in ("ftb3510_credit_available", "ftb3510_credit_allowable",
              "iso_credit_generated", "carryforward_to_next_year", "ca_amt")}
    if any(v is None or v < 0 for v in values.values()):
        errors.append("CA AMT credit: available, allowable, ISO-generated and next-year amounts must all be finite and non-negative")
        return errors
    available, allowable = values["ftb3510_credit_available"], values["ftb3510_credit_allowable"]
    generated, next_year = values["iso_credit_generated"], values["carryforward_to_next_year"]
    if abs(available - (carried or 0)) > tolerance:
        errors.append("CA AMT credit: FTB 3510 opening credit does not match the prior-year carryforward; reconcile the source worksheet")
    if allowable > available:
        errors.append("CA AMT credit: the allowable credit exceeds the available credit")
    amt = values["ca_amt"]
    # FTB 3510 lines 33-38 limit the credit to regular tax above TMT.
    # If current AMT is positive, that excess is zero, never a usable credit.
    if allowable > 0 and amt > 0:
        errors.append("CA AMT credit: a positive current-year CA AMT leaves no allowable prior-year credit; reconcile FTB 3510")
    if abs(next_year - round(available - allowable + generated, 2)) > tolerance:
        errors.append("CA AMT credit: carryforward must equal available minus ALLOWABLE credit plus new ISO credit; an unclaimed allowable credit needs an amended return")
    if generated > 0 and (amt is None or generated > amt + tolerance
                          or not (_get_num(p, "iso_bargain_element") or 0) > 0):
        errors.append("CA AMT credit: new ISO credit requires a supporting ISO spread and cannot exceed current CA AMT")
    return errors


def _business_return(ledger: "list[LedgerRecord]", result: dict, profile: dict) -> bool:
    """A return with business receipts, whatever the interview flag says.

    Keyed on `has_self_employment` alone, a profile left false let a 1099-K be
    routed personal beside an active Schedule C with no review.
    """
    if (profile.get("flags") or {}).get("has_self_employment") is True:
        return True
    if any(record.skipped is None and (record.business_receipts
                                       or dict(record.key_boxes).get(source_reconciliation.BUSINESS_GROSS, 0) > 0)
           for record in ledger):
        return True
    try:
        return schedule_c.schedule_c_net(result, profile) is not None
    except ValueError:
        return True  # an unreadable Schedule C still asks for the review


def _papers_that_differ(result: dict, workspace: Path | None) -> tuple[list[str], set[str]]:
    """The rows of retirement_support whose own worksheet has another taxable amount, and the worksheets that agree: 32,000 stood in the paper, and 0 in
    the row that named it."""
    rows = [row for row in (result.get("retirement_support") or {}).get("rows") or [] if isinstance(row, dict) and isinstance(row.get("source_ref"), str)
            and type(row.get("taxable")) in (int, float)]
    by_paper: dict[str, list[dict]] = {}
    for row in rows:
        by_paper.setdefault(row["source_ref"], []).append(row)
    problems, worked = [], set()
    for name, its in by_paper.items():
        if workspace is None or not name.lower().endswith(".json"):
            continue
        try:
            paper = json.loads(_validate_subpath(Path(workspace) / name, Path(workspace)).read_bytes())
        except (OSError, ValueError, RolloverError):
            continue  # the review of this item asks for the paper itself
        shown = paper.get("taxable") if isinstance(paper, dict) else None
        amounts = [row["taxable"] for row in its]
        if type(shown) not in (int, float):
            continue
        if any(abs(shown - amount) <= 1 for amount in (*amounts, sum(amounts))):
            worked.add(name)
        else:
            problems.append(f"{redact(name)} has another taxable amount than the row of retirement_support that names it. Work it out again, and correct the one that is wrong")
    return problems, worked


def evaluate(ledger: "list[LedgerRecord]", result: dict,
             document_files: "list[str]",
             tolerance: float = DEFAULT_TOLERANCE,
             pfic_event_expected: bool = False,
             expected_pfic_fund_ids: "set | None" = None,
             any_taxable_pfic_recorded: bool = False,
             invalid_pfic_elections: "list | None" = None,
             pfic_positive_event_ids: "set | None" = None,
             pfic_missing_amount_ids: "set | None" = None,
             pfic_disposition_positive_ids: "set | None" = None,
             pfic_holding_mismatch_ids: "set | None" = None,
             pfic_multiyear_disposition_ids: "set | None" = None,
             pfic_recompute_failures: "list | None" = None,
             eic_screening: "bool | None" = False,
             profile_flags: "dict | None" = None,
             option_exercise_answer: "bool | None" = None,
             specific_identification_answer: "bool | None" = None,
             crypto_source: "dict | None" = None,
             profile: "dict | None" = None,
             tax_law: "dict | None" = None, *,
             refused_documents: tuple[str, ...] = (),
             evidence_items: dict | None = None,
             ledger_sha256: str | None = None,
             source_workspace: Path | None = None) -> TieOutReport:
    """Run checks A-D. document_files are workspace-relative paths of the
    source files that exist under documents/."""
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) \
            or not math.isfinite(tolerance) or tolerance < 0:
        raise TieOutError(f"tolerance must be a finite non-negative number, got {tolerance!r}")
    if not isinstance(result, dict):
        raise TieOutError("result.json must be a JSON object")
    if refusal := projection_refusal(result):
        raise TieOutError(refusal)

    ledger_files = {r.file for r in ledger}
    doc_set = set(document_files)
    missing_records = tuple(sorted(doc_set - ledger_files))
    phantom_files = tuple(source_display_name(file) for file in sorted(ledger_files - doc_set))

    # A "pending <skill>" skip is a promissory note: /tax-parse ledgers
    # unprocessed crypto CSVs as "pending /tax-parse-crypto", and coverage
    # credit for those would let the return complete with the CSV's taxable
    # disposals never imported. The named skill's own record (an upsert by
    # file) replaces the pending skip when it runs.
    pending_skips = tuple(sorted(
        f"{source_display_name(r.file)} — {redact(r.skipped)}" for r in ledger
        if r.skipped is not None and r.skipped.strip().lower().startswith("pending")))

    sums = category_sums(ledger)
    meta = result.get("meta")
    year = (meta.get("tax_year") if isinstance(meta, dict) else None) or (profile or {}).get("tax_year")
    evidence = evidence_items or {}
    personal_sources = None
    if _business_return(ledger, result, profile or {}):
        item = evidence.get(material_evidence.PERSONAL_1099K_ITEM) or {}
        personal_sources = material_evidence.reviewed_ledger_sources(item, ledger_sha256)
    overlap_item = evidence.get(material_evidence.BUSINESS_OVERLAP_ITEM) or {}
    overlap_sources = material_evidence.reviewed_ledger_sources(overlap_item, ledger_sha256)
    employer_item = evidence.get(material_evidence.EXCESS_SS_EMPLOYERS_ITEM) or {}
    employer_sources = material_evidence.reviewed_ledger_sources(employer_item, ledger_sha256)
    source_review = source_reconciliation.review(
        ledger, year, personal_1099k_sources=personal_sources, overlap_sources=overlap_sources)
    expected = (profile or {}).get("expected_sources")
    missing_forms = missing_expected_forms(ledger, expected) if expected is not None else []
    source_issues = source_review.problems + tuple(
        f"Expected {label} item #{number} is missing from the reported intake."
        for number, (label, _) in enumerate(missing_forms, 1))
    if source_review.business_gross is not None:
        sums[source_reconciliation.BUSINESS_GROSS] = source_review.business_gross

    sum_checks, unverifiable, missing_targets, advisories = [], [], [], []
    missing_targets.extend(federal_payments.filing_differences(result, profile or {}, tax_law or {}))
    missing_targets.extend(_excess_ss_checks(
        ledger, result, profile or {}, tax_law or {}, employer_sources=employer_sources))
    try:
        business_tax, medicare = schedule_c.business_tax_workpapers(
            result, profile or {}, ledger, tax_law or {}, require_other_taxes=True)
        if business_tax is None and any(r.business_costs for r in ledger):
            missing_targets.append("Review Schedule C costs and include the corresponding trade")
        if business_tax is not None:
            if schedule_c.activity_workpaper(result["schedule_c"], ledger, year) != result["schedule_c"]:
                missing_targets.append("Rebuild Schedule C from each activity's receipts and reviewed expenses")
        missing_targets.extend(schedule_c.flow_differences(result, business_tax))
        missing_targets.extend(schedule_c.medicare_differences(result, medicare))
    except (ValueError, TypeError, OverflowError) as exc:
        missing_targets.append(f"Schedule C, Schedule SE or Form 8959: {redact(exc)}")
    missing_targets.extend(source_reconciliation.deferral_stops(ledger, result, profile or {}, tax_law or {}, year))
    missing_targets.extend(source_reconciliation.care_stops(ledger, result, profile or {}, year))
    missing_targets.extend(_other_state_routing_checks(ledger, result, profile))
    missing_targets.extend(_other_forms_withholding_checks(ledger, result, profile))
    missing_targets.extend(_foreign_tax_credit_checks(ledger, result, profile or {}, tax_law or {},
                                                      sums.get("foreign_tax_paid", 0)))
    missing_targets.extend(_rental_checks(ledger, result, profile, tax_law))
    missing_targets += _qualified_above_ordinary(ledger)
    missing_targets.extend(_schedule1_other_checks(ledger, result, profile))
    missing_targets.extend(_qtp_checks(ledger, result, profile or {}))
    missing_targets.extend(_form_8863_checks(result, profile or {}))
    missing_targets.extend(_government_income_checks(ledger, result, profile))
    missing_targets.extend(_ca_return_checks(
        result, profile, sums.get("state_refund_1099g", 0) > 0, tolerance))
    missing_targets.extend(_ca_schedule_checks(ledger, result, profile, tax_law))
    missing_targets.extend(_ca_5805_checks(ledger, result, profile, tax_law))
    missing_targets.extend(_ca_owner_credit_checks(ledger, result, profile, tax_law))
    crypto = result.get("crypto_summary")
    try:
        _broker_sales(ledger, result)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        reason = f". First problem: {exc}" if isinstance(exc, _SaleProblem) else ""
        missing_targets.append("Broker sales: reconcile source-bound basis, adjustments and gains by account "
                               f"and lot to Form 8949 and Schedule D, including direct sales{reason}")
    form8949 = result.get("form_8949") or {}
    account_rows = (isinstance(form8949, dict) and any(
        isinstance(row, dict) and "account_id" in row
        for key in ("part_i_short_term", "part_ii_long_term")
        for row in (form8949.get(key) or []) if isinstance(form8949.get(key), list)))
    if account_rows and not isinstance(crypto, dict):
        missing_targets.append("crypto account FIFO: completeness workpaper is missing")
    if isinstance(crypto, dict) and (any(key in crypto for key in ("basis_mode", "complete", "unresolved_inputs")) or account_rows):
        if (crypto.get("basis_mode") != "account_fifo"
                or crypto.get("complete") is not True
                or crypto.get("unresolved_inputs") != []):
            missing_targets.append("crypto account FIFO: resolve inventory, ownership and transfer evidence before completion")
    # AA41: a crypto row's Form 8949 box comes from reconciled broker-form
    # evidence. A summary predating it — whose only mark of crypto is a
    # non-zero `disposals` count — or one that dropped the keys, or merged
    # digital-asset rows with no summary at all, still owes the reconciliation.
    missing_targets.extend(_digital_row_placement_checks(result))
    missing_targets.extend(_digital_rows_match_form_8949(result))
    missing_targets.extend(_manual_disposals_on_the_return(result))
    digital_rows = _digital_asset_rows(result)
    # The sum loop only visits ledgered categories. A form-backed sale with
    # no capital_proceeds entry otherwise passes without any source tie at all,
    # even when its broker reports zero proceeds and the sale makes a loss.
    if 'capital_proceeds' not in sums and _form_backed_sales(result):
        missing_targets.append('Form-backed Schedule D rows (1099-B, or a digital row with broker_proceeds) '
                               'require ledgered capital_proceeds, including a reported zero')
    missing_targets.extend(_crypto_csv_source_checks(ledger, crypto_source))
    missing_targets.extend(_crypto_option_checks(result, crypto_source, option_exercise_answer, profile))
    missing_targets.extend(_crypto_import_checks(result, crypto_source, profile))
    if any(row.get("employer_stock") is True for _, row in digital_rows):
        missing_targets.append("schedule_d digital-asset row flagged employer_stock: a crypto adjustment "
                               "is never employer stock")
    summary = crypto if isinstance(crypto, dict) else {}
    # A zero-proceeds loss is still a disposal. Empty template rows are not.
    merged_crypto = account_rows or any(
        any(row.get(key) not in (None, 0) for key in ('proceeds', 'cost', 'adjustment', 'gain'))
        or row.get('broker_proceeds') is not None
        or row.get('adjustment_code') not in (None, '') or row.get('source') not in (None, '')
        for _, row in digital_rows)
    crypto_present = merged_crypto or summary.get("disposals", 0) != 0 or any(key in summary for key in (
        "basis_mode", "complete", "unresolved_inputs", "reporting_complete", "reporting_unresolved",
        "reporting_proceeds_above_forms"))
    if crypto_present:
        if summary.get("reporting_complete") is not True or summary.get("reporting_unresolved") != []:
            missing_targets.append("crypto Form 8949 reporting: reconcile broker forms and route every "
                                   "row to its box before completion")
        above, problems = _digital_proceeds_checks(result)
        missing_targets.extend(problems)
        if above and not problems:
            advisories.append(f"crypto proceeds exceed their broker forms by {above:,.2f} — Form 8949 "
                              "column (d) shows the correct figure under reviewed evidence; the "
                              "capital_proceeds tie sums each digital row's own broker_proceeds; confirm them against the forms")
    # AA59: the import no longer refuses box 3a's "Gross", so the option
    # question is all that catches a disposal an option's exercise caused. The
    # capability gate asks it only once has_crypto is set, in skill prose; the
    # merged rows, or a ledgered 1099-DA routed anywhere, are the data, as a
    # taxable PFIC fund is for its flag.
    # Containment, not equality: nothing pins the label, and a corrected,
    # substitute or consolidated 1099-DA missed here passes the question unasked.
    form_da = any(rec.skipped is None and "1099DA" in re.sub(r"[^0-9A-Z]", "", rec.form_type.upper())
                  for rec in ledger)
    if (crypto_present or form_da) and not isinstance(option_exercise_answer, bool):
        missing_targets.append("digital assets are on this return but flags.has_digital_asset_option_exercise "
                               "is unanswered: ask whether any digital asset was sold, exchanged or spent this "
                               "year because an option was exercised, or from a lot an option's exercise bought "
                               "in any year, set it true or false, and re-run the capability gate, which blocks "
                               "a yes until it is acknowledged")
    if (crypto_present or form_da) and not isinstance(specific_identification_answer, bool):
        missing_targets.append("digital assets are on this return but flags.has_crypto_specific_identification "
                               "is unanswered: answer the lot-selection question at every broker and wallet, "
                               "including standing instructions, a broker's only offered method and prior "
                               "history, and re-run the capability gate, which blocks a yes until it is "
                               "acknowledged; specific identification requires external Form 8949 preparation")
    taxable, open_payments = taxable_by_document(ledger, result, profile, tax_law)
    differ, worked = _papers_that_differ(result, source_workspace)
    gifts = {row.get("source_ref") for row in (result.get("retirement_support") or {}).get("rows") or [] if isinstance(row, dict) and row.get("reason") == "qcd"}
    missing_targets += [problem for problem in open_payments if problem != PART_TO_CHARITY or not gifts or not gifts <= worked]
    missing_targets += differ
    if profile is not None:
        hsa_stops, hsa_notes = source_reconciliation.hsa_problems(ledger, result, profile, tax_law or {})
        missing_targets += hsa_stops
        advisories += hsa_notes
    if taxable is not None and isinstance(result.get("form_1040"), dict):
        on_lines = round(_result_total(result, _RETIREMENT_TAXABLE) or 0, 2)
        sum_checks.append(SumCheck(category=_RETIREMENT_TAXABLE, ledger_total=taxable, result_total=on_lines, delta=round(taxable - on_lines, 2),
                                   ok=abs(taxable - on_lines) <= tolerance))
    for cat in sorted(sums):
        if cat == _RETIREMENT_TAXABLE:
            continue
        if cat in _BLOCKING_CATEGORIES:
            if sums[cat]:
                docs = sorted({redact(rec.doc_id) for rec in ledger if rec.skipped is None
                               and any(c == cat and amount for c, amount in rec.key_boxes)})
                missing_targets.append(f"{cat} ({sums[cat]:,.2f}; {', '.join(docs)}): "
                                       f"{_BLOCKING_CATEGORIES[cat]}")
            continue
        if cat in _INFORMATIONAL:
            note = _INFORMATIONAL_ADVISORIES.get(cat)
            if note is not None:
                advisories.append(f"{cat} ({sums[cat]:,.2f}): {note}")
            continue
        if cat == "ss_benefits" and sums[cat] < 0:
            # Repayments exceeded gross benefits — taxable SS is $0 and the
            # net-negative case has no stable line-6a convention to tie to.
            advisories.append(
                f"ss_benefits net NEGATIVE ({sums[cat]:,.2f}) — repayments "
                "exceeded gross benefits: taxable SS is $0 and the repayment "
                "may be deductible (Pub 915) — verify; line 6a not sum-tied "
                "for this case")
            continue
        result_total = _result_total(result, cat)
        if result_total is None:
            # A dropped SECTION is a dropped form — ledger income with no
            # result-side section to land on FAILS (a 1099-NEC with no
            # schedule_c means no SE tax was computed; warning was too soft).
            # Only a PRESENT section whose comparable figures are unavailable
            # (zero-scaffold Schedule D proceeds detail) degrades to a warning.
            section_name = _category_target(result, cat)[0]
            if isinstance(result.get(section_name), dict):
                unverifiable.append(cat)
            elif cat == ADVANCE_PTC and sums[cat] == 0:
                # No advance credit was paid: Form 8962 is required only if the
                # credit is claimed, which the capability gate holds.
                pass
            elif cat == "foreign_tax_paid" and sums[cat] == 0 and not (
                    (result.get("form_1040") or {}).get("line_20_schedule3_line8") or ((profile or {}).get("prior_year") or {}).get("imported_ftc_baskets")):
                # A printed zero. A credit on line 20 or one carried from last year still needs the section.
                pass
            else:
                missing_targets.append(
                    f"{cat} (ledger total {round(sums[cat], 2):,.2f}) — no "
                    f"'{section_name}' section in result.json"
                    + ('. If line 20 holds no foreign tax credit and none is carried from last year, record the section with "method": "not_claimed"'
                       if cat == "foreign_tax_paid" and sums[cat] == 0 else ""))
            continue
        delta = round(sums[cat] - result_total, 2)
        # at-least categories: only ledger > result (the under-report
        # direction) fails; a return reporting MORE than the 1099s is legal.
        if cat == source_reconciliation.BUSINESS_GROSS and source_review.business_gross is not None:
            ok = delta == 0
        else:
            ok = delta <= tolerance if cat in _AT_LEAST_CATEGORIES else abs(delta) <= tolerance
        sum_checks.append(SumCheck(
            category=cat, ledger_total=round(sums[cat], 2),
            result_total=round(result_total, 2), delta=delta,
            ok=ok))

    deduction_stops, deduction_notes = _deduction_papers(ledger, sums, result, tolerance, profile or {}, tax_law or {})
    california_stops, california_notes = _california_deduction(sums, result, tolerance, profile or {}, tax_law or {})
    missing_targets += deduction_stops + california_stops
    advisories += deduction_notes + california_notes

    records_by_id = {rec.doc_id: rec for rec in ledger}
    marketplace_files = {rec.file for rec in ledger if is_form_1095a(rec)}
    unclassified = doc_set - marketplace_files
    missing_targets.extend(f"{source_display_name(name)}: the filename says Form 1095-A, and no Form 1095-A "
                           "ledger record names the file." for name in sorted(unclassified) if _names_form_1095a(name))
    unprinted: list[str] = []
    not_checked: list[str] = []
    if source_workspace is not None:
        sources = parse_utils.SourceText(source_workspace)
        _check_marketplace_pdfs(sources, unclassified, missing_targets, advisories)
        unprinted, not_checked = unprinted_amounts(ledger, sources, year)
    if marketplace_files and profile is not None:
        answers = profile.get("flags")
        if not isinstance(answers, dict) or answers.get("has_marketplace_insurance") is not True:
            missing_targets.append("Form 1095-A received. Revisit has_marketplace_insurance and both credit questions.")
    for rec in ledger:
        if not is_form_1095a(rec):
            continue
        if rec.skipped is None and ADVANCE_PTC not in dict(rec.key_boxes):
            missing_targets.append(
                f"{redact(rec.doc_id)}: a Form 1095-A records {ADVANCE_PTC}, its column C "
                "annual total (line 33C), 0 when column C is blank; without it Form 8962 "
                "line 25 is checked against nothing")
        elif rec.skipped is not None and (problem := _form_1095a_skip_problem(rec, records_by_id)):
            missing_targets.append(f"{redact(rec.doc_id)}: {problem}")

    from agents.lib.tax_computations.federal.ira_basis import tie_individual_8606
    try:
        tie_individual_8606(ledger, result)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        missing_targets.append(f"Individual IRA ownership/source tie-out: {exc}")

    # A3: a high-value record needs a second independent extraction — a transposed
    # digit or the amount of another box is material there. Its absence is an
    # advisory, so a draft can go on; the final package stops for it.
    for rec in ledger:
        if differ := read_differently(rec):
            missing_targets.append(
                f"{redact(rec.doc_id)}: the two readers of the document do not agree on {', '.join(differ)}. Ask the person to look at the paper. If the record is "
                "wrong, correct it. If the second reader is wrong, name the category in read_by_person (broker_sales for reported_basis). If another document already "
                "counts the amount, record 0 here and both in amount_parts, such as [12400.00, -12400.00], and for income say why in taken_off. Then build the ledger again")
        if missing := not_read_twice(rec):
            advisories.append(
                f"{redact(rec.doc_id)}: an amount of {_SECOND_READ_THRESHOLD:,.0f} or more, and NO second-read of {', '.join(missing)}. "
                "Read them again independently (/tax-parse step 6.7): the final package stops without it")

    # The EIC, which no check above can reach — see _EIC_LINES.
    #
    # TRI-STATE, and the third state is the point. `True` is the taxpayer's own
    # yes; `False` is their no and ends it, because firing on every return
    # regardless would bleed the advisory block dry for the PFIC and second-read
    # warnings that share it. `None` is a profile that predates the screening
    # question, and silence there is not deference to an assertion — there is
    # no assertion. `unanswered_pfic_event` in capabilities.py is the same
    # shape at blocking level; this stays an ADVISORY because the direction is
    # an UNDER-statement, which AGENTS.md §4 degrades rather than stops.
    #
    # The PARAMETER defaults to False and `_main`'s variable to None, and the
    # two differ on purpose: every other default here is the inert value, while
    # a CLI run that consulted a workspace and found no answer HAS established
    # that nobody was asked. A caller passing nothing has established nothing.
    if eic_screening is not False:
        zero_lines = _eic_lines_still_zero(result)
        if zero_lines:
            named = ", ".join(zero_lines)
            plural = "record" if len(zero_lines) > 1 else "records"
            if eic_screening is None:
                opening = (
                    "Earned Income Credit: the screening question "
                    f"(flags.may_qualify_for_eic) is UNANSWERED and {named} "
                    f"still {plural} 0. Absence is not a 'no' — nobody was "
                    "asked. Answer it in /tax-setup, or work the lines below.")
            else:
                opening = (
                    "Earned Income Credit: the profile screens POSITIVE "
                    f"(flags.may_qualify_for_eic) and {named} still {plural} 0.")
            # EACH LINE CARRIES ITS OWN AUTHORITY, and an earlier draft sent
            # every one of them to Pub 596. The New York and New York City
            # credits are not the federal credit and are not copied from it, so
            # a single federal remedy over a list that includes lines 65, 66 and
            # 70 invites the federal figure onto three New York lines — an
            # OVER-statement of the New York refund, which AGENTS.md §4 calls a
            # hard error. The comment that stood here claimed the per-line
            # scoping the code did not implement.
            # The authority table is built from the lines that are actually
            # in the list, for the same reason the list is: an authority named
            # for a line this return does not need is a form the reader goes
            # looking for, and the remedy is the half of an advisory a reader
            # acts on.
            where = []
            if any(line.startswith("Form 1040") for line in zero_lines):
                where.append(
                    "Form 1040 line 27 from the covered year's EIC worksheet "
                    "(the 1040 instructions / Pub 596)")
            if any(line.startswith("NY ") for line in zero_lines):
                where.append(
                    "each IT-201 line from the form named beside it above")
            ca_note = ""
            if any(line.startswith("CA ") for line in zero_lines):
                where.append(
                    "each California family-credit line named above from the covered year's "
                    "FTB 3514 eligibility and credit worksheets")
                ca_note = (" For California, record input.ca_family_credits with the reviewed "
                           "FTB 3514 workpaper: final export holds for it unless the covered-year "
                           "limits rule the credits out.")
            advisories.append(
                opening + " Nothing in this toolkit computes the EIC — not "
                "federally, not for New York, New York City or California's family credits — and no "
                "source document exists for this gate to tie it to, so a 0 "
                "left on a federal or New York line is a refund short by the "
                "whole credit that every check passes. Each line named above has its OWN form and its "
                "own eligibility test: take " + "; ".join(where) + ". Do NOT "
                "copy one line's figure onto another. Work the ones that "
                "apply, and record a worked $0 in answers.md so the next "
                "reader knows the line was worked and not skipped. Never "
                "guess one." + ca_note)

    # PFIC §1291 completeness (machine-checked, not just the tax-compute doc): a
    # §1291 result that computed but returned complete=False (short distribution
    # history, missing historical top rate, or an uncovered §6621 quarter) is
    # punitive-and-understated — it must NOT let the return complete. The compute
    # writes form_8621_pfic.all_complete (and per-fund `complete`); a present
    # block that is not all-complete FAILS the gate here rather than relying on
    # the acknowledgment path (Codex: an acknowledged pfic_taxable_event otherwise
    # exits cleanly regardless of the computed completeness).
    pfic_incomplete = []
    pfic_block = result.get("form_8621_pfic") if isinstance(result.get("form_8621_pfic"), dict) else {}
    funds = pfic_block.get("funds")
    # A COMPUTED §1291 result carries actual funds. /tax-setup copies
    # result_template.json which ships the scaffold (all_complete: false, funds:
    # []) on EVERY return, so an empty funds list is NOT a computed result —
    # gating on it would fail every non-PFIC return (Codex P1).
    computed_funds = [f for f in funds if isinstance(f, dict)] if isinstance(funds, list) else []
    expected_ids = expected_pfic_fund_ids if isinstance(expected_pfic_fund_ids, set) else set()
    # A PFIC taxable event was acknowledged (we only reach the tie-out with the
    # capability gate passed) but NO taxable fund is recorded in
    # foreign_holdings_detail — the attested holding dates / distributions /
    # election / fund identity the §1291 computation requires are missing. Fail
    # closed REGARDLESS of whether a funds[] entry exists (Codex round 11): a
    # fabricated complete entry with no recorded holding must not pass. An
    # elected-only event (QEF/MTM, hand-prepared Form 8621, no §1291 result) DOES
    # record its fund, so any_taxable_pfic_recorded is True and this does not fire.
    if pfic_event_expected and not any_taxable_pfic_recorded:
        pfic_incomplete.append(
            "A PFIC taxable event was acknowledged (flags.has_pfic_taxable_event) "
            "but NO taxable fund is recorded in foreign_holdings_detail — the "
            "attested holding dates / distributions / election / fund_id the §1291 "
            "computation requires are missing. Record the taxable fund (and compute "
            "it, unless QEF/MTM-elected) or keep the return blocked; do not file "
            "with the event unreported.")
    # Flag/holding CONTRADICTION: foreign_holdings_detail records a taxable fund
    # (distribution/disposition) but the flag says there is no PFIC event. A stale
    # or contradictory flag would then bypass the capability BLOCK entirely — an
    # elected (QEF/MTM) taxable fund escapes its hand-prepared Form 8621, a
    # no-election fund escapes §1291 (Codex round 12). Derive the event from the
    # recorded holding: fail closed on the mismatch so the flag must be corrected
    # (which re-arms the capability gate).
    if any_taxable_pfic_recorded and not pfic_event_expected:
        pfic_incomplete.append(
            "foreign_holdings_detail records a taxable foreign fund (distribution "
            "or disposition) but flags.has_pfic_taxable_event is not set — a "
            "flag/holding contradiction. Set the flag (so the capability gate "
            "blocks and the fund is §1291-computed, or hand-prepared if QEF/MTM) or "
            "correct the holding; a stale flag must not bypass Form 8621.")
    # An UNRECOGNIZED pfic_election value (a typo like "unknown") must not be
    # silently treated as a valid QEF/MTM election that skips §1291 (Codex round 15).
    if invalid_pfic_elections:
        pfic_incomplete.append(
            "foreign_holdings_detail has a taxable fund with an unrecognized "
            "pfic_election (" + "; ".join(str(x) for x in invalid_pfic_elections) +
            ") — only 'none' (§1291-computed) or 'qef'/'mtm' (hand-prepared) are "
            "valid. Correct the election; an unknown value must not skip Form 8621.")
    if computed_funds:
        incomplete_funds = [f for f in computed_funds if f.get("complete") is not True]
        if pfic_block.get("all_complete") is not True or incomplete_funds:
            pfic_incomplete.append(
                "form_8621_pfic is present but not all_complete — the §1291 "
                "tax is incomplete (short distribution history / missing "
                "historical top rate / uncovered §6621 quarter). The return "
                "must not be marked complete; fetch the missing law or "
                "prepare Form 8621 with a preparer.")
        # Every COMPLETE computed fund MUST carry finite amount fields — a fund
        # marked complete with only a fund_id lets _fund_sum read the missing
        # amounts as 0, so a positive distribution/gain leaves the aggregates at
        # their template default and skips both reconciliations (Codex round 15).
        # $0 is valid (a genuine zero-tax loss disposition), but the fields must be
        # PRESENT and finite.
        amount_missing = []
        for f in computed_funds:
            if f.get("complete") is not True:
                continue
            for key in ("total_1291_addon", "ordinary_income_current", "nonexcess_ordinary"):
                v = f.get(key)
                if not (isinstance(v, (int, float)) and not isinstance(v, bool)
                        and math.isfinite(v)):
                    amount_missing.append(f"{f.get('fund_id', '?')!r}.{key}")
        if amount_missing:
            pfic_incomplete.append(
                "a COMPLETE form_8621_pfic fund is missing a finite amount field (" +
                ", ".join(amount_missing) + ") — every computed fund must carry "
                "total_1291_addon, ordinary_income_current, AND nonexcess_ordinary "
                "(the non-excess normal-dividend portion; 0 is valid for a zero-tax "
                "event or a disposition, but the fields must be present) so the "
                "line-15/16 reconciliation cannot be skipped by treating absent "
                "amounts as $0.")
    # Per-fund coverage BY IDENTITY: every no-election taxable fund
    # (foreign_holdings_detail) must have a COMPLETE computed result carrying its
    # `fund_id`. A bare count let two entries for one fund (or generic
    # {complete: true} entries with no id) satisfy the check while a second taxable
    # fund was silently omitted — the exact underreporting this gate prevents
    # (Codex round 10). Match on fund_id so duplicates and unlabeled entries can't
    # cover a missing fund.
    complete_ids = {f.get("fund_id") for f in computed_funds
                    if f.get("complete") is True and isinstance(f.get("fund_id"), str)}
    missing_ids = expected_ids - complete_ids
    if missing_ids:
        shown = ", ".join(sorted(str(m) for m in missing_ids))
        pfic_incomplete.append(
            f"no-election taxable PFIC fund(s) [{shown}] in foreign_holdings_detail "
            "have NO complete computed §1291 result with a matching fund_id — a "
            "taxable fund was left uncomputed, unlabeled, or DUPLICATE-labeled "
            "(a __duplicate_fund_id token means two taxable funds share a fund_id). "
            "Compute §1291 for every taxable fund (a loss disposition still needs "
            "its complete zero-tax entry) and give each holding + computed fund a "
            "stable, DISTINCT fund_id, or keep the return blocked.")
    def _fund_num(f, key):
        """A computed fund's numeric field as a FINITE float, or None."""
        v = f.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            return float(v)
        return None

    def _fund_sum(key):
        return sum(n for f in computed_funds if (n := _fund_num(f, key)) is not None)

    # A fund whose ATTESTED event is POSITIVE (a distribution > 0 or a disposition
    # GAIN > 0, per foreign_holdings_detail) must produce a computed result with a
    # POSITIVE amount — its complete fund cannot be all-zero (Codex round 20). An
    # all-zero result is legitimate only for a documented zero distribution or a
    # LOSS/zero-gain disposition. Without this, a real taxable event could carry an
    # all-zero §1291 fund, pass ID coverage, skip the positive-only reconciliation
    # branches, and contribute no income or tax.
    positive_ids = pfic_positive_event_ids if isinstance(pfic_positive_event_ids, set) else set()
    missing_ids2 = pfic_missing_amount_ids if isinstance(pfic_missing_amount_ids, set) else set()
    disposition_positive_ids = pfic_disposition_positive_ids \
        if isinstance(pfic_disposition_positive_ids, set) else set()
    if positive_ids:
        zero_result_ids = []
        for f in computed_funds:
            fid = f.get("fund_id")
            if not (isinstance(fid, str) and fid in positive_ids):
                continue
            # A broker-reported BELOW-THRESHOLD distribution is NOT exempt from this
            # check: its entire (nonexcess) amount must be recorded in
            # `nonexcess_ordinary` (> 0), which keeps the fund out of the all-zero set
            # AND routes the income through the ordinary-income → line 9/11/15
            # reconciliation below. That, together with the parse-ledger 1099-DIV
            # tie-out, is what proves the income is actually on the return — an
            # unverifiable `distribution_in_parsed_docs` flag never could (a
            # foreign-statement distribution NOT in any parsed 1099-DIV would
            # otherwise be marked broker-reported and omitted entirely; Codex
            # round 27). There is no broker-reported exemption.
            total = sum(v for k in ("total_1291_addon", "ordinary_income_current",
                                    "nonexcess_ordinary")
                        if (v := _fund_num(f, k)) is not None)
            if total <= tolerance:
                zero_result_ids.append(fid)
        if zero_result_ids:
            pfic_incomplete.append(
                "PFIC fund(s) [" + ", ".join(sorted(zero_result_ids)) + "] have an "
                "attested POSITIVE event (a distribution > 0 or a disposition gain "
                "> 0 in foreign_holdings_detail) but an ALL-ZERO computed §1291 "
                "result (total_1291_addon + ordinary_income_current + "
                "nonexcess_ordinary = 0). A real taxable event must produce income "
                "or tax; recompute it (zero results are only for a $0 distribution or "
                "a loss/zero-gain disposition). A below-threshold broker-reported "
                "distribution must record its nonexcess amount in nonexcess_ordinary "
                "so it flows through the income reconciliation and the 1099-DIV "
                "parse-ledger tie-out.")
    # A recorded sale with NO finite gain/loss, or a distribution with NO finite
    # current-year amount, leaves the event magnitude unknown — the tie-out cannot
    # tell a taxable gain/positive distribution from a loss/zero, so it must fail
    # closed rather than accept an all-zero result (Codex round 21).
    if missing_ids2:
        pfic_incomplete.append(
            "PFIC fund(s) [" + ", ".join(sorted(str(m) for m in missing_ids2)) +
            "] have a recorded disposition or distribution with NO finite amount "
            "(disposition_gain_usd / the current-year distributions_by_year entry) "
            "in foreign_holdings_detail — the event magnitude is unknown, so the "
            "§1291 result cannot be verified. Supply the gain/loss and the "
            "current-year distribution amount, or keep the return blocked.")

    # DISPOSITION GAIN: EVERY fund sold at a positive gain must carry a positive
    # disposition-specific `disposition_ordinary_income` (the sale leg's current-year
    # §1291 ordinary allocation, ALWAYS > 0 for a gain). The all-zero check sums
    # total_1291_addon + ordinary_income_current + nonexcess_ordinary, but
    # `nonexcess_ordinary` is a DISTRIBUTION-only concept — so a sale-at-gain fund
    # with a stray $10 nonexcess and zero real §1291 would pass while the gain's tax
    # was omitted (Codex round 26), and a same-year distribution+sale fund could hide
    # the sale behind a small distribution result (round 25). Requiring the
    # disposition-specific allocation proves the sale itself was run through §1291.
    if disposition_positive_ids:
        disp_bad = []
        for f in computed_funds:
            fid = f.get("fund_id")
            if not (isinstance(fid, str) and fid in disposition_positive_ids):
                continue
            disp_ord = _fund_num(f, "disposition_ordinary_income")
            if disp_ord is None or disp_ord <= tolerance:
                disp_bad.append(fid)
        if disp_bad:
            pfic_incomplete.append(
                "PFIC fund(s) [" + ", ".join(sorted(disp_bad)) + "] were sold at a "
                "positive gain but the computed entry does not carry a positive "
                "disposition_ordinary_income (the sale leg's current-year §1291 "
                "ordinary allocation, always > 0 for a gain). Neither the all-zero "
                "check nor the ordinary/add-on reconciliation can prove the sale's "
                "§1291 was computed — a stray nonexcess_ordinary (a distribution-only "
                "field) or a small distribution result would otherwise mask an omitted "
                "gain. Compute the disposition (is_disposition=True) and record "
                "disposition_ordinary_income, or the sale's deferred tax + interest "
                "may be silently omitted.")

    # HOLDING-PERIOD CROSS-CHECK: the asserted preceding_holding_years must not be
    # shorter than the acquisition date implies. Understating it shrinks the §1291(b)
    # base window and can turn a real excess distribution into non-excess ordinary
    # income (Codex round 28). Derived from the profile dates in _main.
    holding_mismatch_ids = pfic_holding_mismatch_ids \
        if isinstance(pfic_holding_mismatch_ids, set) else set()
    if holding_mismatch_ids:
        pfic_incomplete.append(
            "PFIC fund(s) [" + ", ".join(sorted(str(m) for m in holding_mismatch_ids)) +
            "] assert a preceding_holding_years SHORTER than their acquisition date "
            "implies (current tax year − acquisition year). A too-short base period "
            "raises the §1291(b) 125% threshold and can wrongly reclassify a real "
            "excess distribution as non-excess ordinary income. Set "
            "preceding_holding_years to the full holding length (with a $0 "
            "distributions_by_year entry for every year in between).")

    # MULTI-YEAR DISPOSITION add-on: the entire gain on a sale is an excess
    # distribution allocated across the holding period, so a gain on a fund held ≥ 1
    # prior tax year MUST produce a prior-year deferred-tax add-on. A $1
    # disposition_ordinary_income with a $0 add-on cannot be right for a multi-year
    # gain — the disposition-specific field alone doesn't prove the prior-year §1291
    # tax was computed (Codex round 28).
    multiyear_disp_ids = pfic_multiyear_disposition_ids \
        if isinstance(pfic_multiyear_disposition_ids, set) else set()
    if multiyear_disp_ids:
        no_addon = []
        for f in computed_funds:
            fid = f.get("fund_id")
            if not (isinstance(fid, str) and fid in multiyear_disp_ids):
                continue
            addon = _fund_num(f, "total_1291_addon")
            if addon is None or addon <= tolerance:
                no_addon.append(fid)
        if no_addon:
            pfic_incomplete.append(
                "PFIC fund(s) [" + ", ".join(sorted(no_addon)) + "] were sold at a "
                "gain after being held across at least one PRIOR tax year, but carry "
                "a ZERO total_1291_addon. The gain is an excess distribution (§1291"
                "(a)(2)) allocated across the holding period, so the prior years owe "
                "deferred tax + §6621 interest — a multi-year gain cannot have a $0 "
                "add-on. Recompute the disposition's per-year §1291 allocation.")

    # RECOMPUTE-VERIFY: per-fund §1291 allocations re-derived from the profile dates +
    # gain/distribution (in _main via _pfic_recompute_checks) that do NOT match the
    # computed result — a disposition_ordinary_income that doesn't correspond to the
    # gain, a per-fund excess with a $0 add-on, or a taxable fund with no derivable
    # holding dates. This replaces the round-28 AGGREGATE excess-add-on guard with a
    # PER-FUND one (another fund's add-on can no longer cover a fund whose excess was
    # untaxed; Codex round 29).
    for msg in (pfic_recompute_failures or []):
        if isinstance(msg, str) and msg:
            pfic_incomplete.append(msg)

    def _agg_nonfinite(key):
        """True iff pfic_block[key] is PRESENT as a non-finite number (NaN/Inf)."""
        raw = pfic_block.get(key)
        return (isinstance(raw, (int, float)) and not isinstance(raw, bool)
                and not math.isfinite(raw))

    # §1291 deferred tax + interest and current ordinary income are ALL amounts
    # that only INCREASE tax — a negative or non-finite figure is malformed
    # (deferred tax / §6621 interest / an excess-distribution ordinary portion can
    # never be negative or NaN) and would sail past the reconciliation below,
    # understating the return (Codex round 12/13/14). Check EACH fund individually
    # — a bare aggregate lets a -500 in one fund be masked by a +1000 in another
    # (round 13) — AND the aggregates, INCLUDING a present-but-non-finite aggregate
    # that _get_num turns into None (round 14).
    _addon_raw = _get_num(pfic_block, "total_1291_addon")
    _ord_raw = _get_num(pfic_block, "total_ordinary_income_current")
    _nonexcess_raw = _get_num(pfic_block, "total_nonexcess_ordinary")
    neg_bits = []
    for agg_key in ("total_1291_addon", "total_ordinary_income_current",
                    "total_nonexcess_ordinary"):
        if _agg_nonfinite(agg_key):
            neg_bits.append(f"{agg_key}={pfic_block.get(agg_key)!r} (non-finite)")
    if _addon_raw is not None and _addon_raw < -tolerance:
        neg_bits.append(f"total_1291_addon {_addon_raw:,.2f}")
    if _ord_raw is not None and _ord_raw < -tolerance:
        neg_bits.append(f"total_ordinary_income_current {_ord_raw:,.2f}")
    if _nonexcess_raw is not None and _nonexcess_raw < -tolerance:
        neg_bits.append(f"total_nonexcess_ordinary {_nonexcess_raw:,.2f}")
    for f in computed_funds:
        for key in ("total_1291_addon", "ordinary_income_current", "nonexcess_ordinary"):
            raw = f.get(key)
            # A present-but-non-finite value is malformed; a finite negative is
            # mis-signed. Both must fail (a NaN would otherwise defeat every guard).
            if raw is None:
                continue
            n = _fund_num(f, key)
            if n is None or n < -tolerance:
                neg_bits.append(f"fund {f.get('fund_id', '?')!r} {key}={raw!r}")
    if neg_bits:
        pfic_incomplete.append(
            "form_8621_pfic has a NEGATIVE or non-finite §1291 figure (" +
            "; ".join(neg_bits) + ") — deferred tax, §6621 interest, and the "
            "current-year ordinary portion can never be negative or NaN. A "
            "malformed/mis-signed result must not pass; recompute (a loss "
            "disposition is a Schedule D capital loss, not a §1291 add-on).")

    # Line-24 (TOTAL TAX) reconciliation: a complete nonzero §1291 add-on must
    # actually be IN the filed tax, and by the right amount. all_complete proves the
    # funds are computed, not that total_1291_addon reached Form 1040 (Codex round
    # 10). Two self-reported fields that merely agree do NOT prove the add-on
    # actually INCREASED the tax (round 11).
    #
    # The §1291 deferred tax + §6621 interest is an ADDITIONAL TAX added to TOTAL TAX
    # (Form 1040 line 24) AFTER nonrefundable credits — the deferred tax entered to
    # the LEFT of line 24, the interest via Schedule 2 line 17p -> line 23 (IRS
    # Instructions for Form 8621, Rev. Dec 2025, Part V line 16). It must NOT be
    # folded into line 16 regular tax: line 16 feeds the pre-credit base (line 22 =
    # line 16 + line 17 − credits), so a §1291 charge on line 16 would be eroded by
    # the CTC/other nonrefundable credits and UNDERSTATE the tax (Codex round 23).
    # So (a) line 16 carries NO add-on — form_1040.line_16_tax == line_16_regular_tax
    # — and (b) form_1040.line_24_total_tax == line_24_regular_total_tax (the
    # counterfactual total tax WITHOUT the add-on) + Σ per-fund add-ons. Trigger when
    # EITHER the aggregate OR the per-fund sum is nonzero (round 14).
    fund_addons = _fund_sum("total_1291_addon")
    if (_addon_raw is not None and _addon_raw > tolerance) or fund_addons > tolerance:
        line_16 = _get_num(result, "form_1040.line_16_tax")
        line_16_reg = _get_num(pfic_block, "line_16_regular_tax")
        line_24 = _get_num(result, "form_1040.line_24_total_tax")
        recorded_addon = _get_num(pfic_block, "line_24_addon")
        with_addon = _get_num(pfic_block, "line_24_with_addon")
        regular_24 = _get_num(pfic_block, "line_24_regular_total_tax")
        ok = (_addon_raw is not None and abs(_addon_raw - fund_addons) <= tolerance
              and recorded_addon is not None and abs(recorded_addon - fund_addons) <= tolerance
              # line 16 must NOT include the add-on (credits would erode it):
              and line_16 is not None and line_16_reg is not None
              and abs(line_16 - line_16_reg) <= tolerance
              # the add-on lands in TOTAL TAX (line 24), after credits:
              and with_addon is not None and line_24 is not None
              and abs(with_addon - line_24) <= tolerance
              and regular_24 is not None
              and abs((regular_24 + fund_addons) - line_24) <= tolerance)
        if not ok:
            pfic_incomplete.append(
                f"§1291 add-on (Σ funds = {fund_addons:,.2f}) is not arithmetically "
                "reconciled into Form 1040 TOTAL TAX (line 24): require "
                "total_1291_addon == Σ funds' total_1291_addon == line_24_addon, "
                "form_1040.line_16_tax == line_16_regular_tax (the add-on is NOT on "
                "line 16 — credits would erode it), line_24_regular_total_tax + "
                "add-on == form_1040.line_24_total_tax, and line_24_with_addon == "
                "form_1040.line_24_total_tax. The §1291 deferred tax + interest is an "
                "additional tax added AFTER nonrefundable credits (to the left of "
                "line 24 / Schedule 2 line 17p, or 19a from 2026); on line 16 it would be reduced by the "
                "CTC and understate the filed tax.")

    # Current-year ORDINARY income reconciliation: TWO ordinary components are
    # taxed at normal rates THIS year and BOTH must reach taxable income — the
    # excess-distribution current-year allocation (`ordinary_income_current`) AND
    # the NON-excess normal-dividend portion (`nonexcess_ordinary`, from
    # compute_pfic_excess_distribution). A below-threshold distribution has $0
    # excess (so total_1291_addon and ordinary_income_current are 0) but a positive
    # nonexcess_ordinary that would otherwise be omitted entirely when supplied via
    # foreign_holdings_detail rather than a parsed 1099-DIV (Codex round 17). Anchor
    # the FULL current PFIC ordinary (both components) ARITHMETICALLY to the filed
    # line 15 (round 12/14/15). Trigger on any aggregate OR per-fund component.
    fund_ord = _fund_sum("ordinary_income_current")
    fund_nonexcess = _fund_sum("nonexcess_ordinary")
    pfic_ordinary = fund_ord + fund_nonexcess
    triggered = ((_ord_raw is not None and _ord_raw > tolerance)
                 or (_nonexcess_raw is not None and _nonexcess_raw > tolerance)
                 or fund_ord > tolerance or fund_nonexcess > tolerance)
    if triggered:
        in_line15 = _get_num(pfic_block, "line_15_pfic_ordinary_income")
        line_15 = _get_num(result, "form_1040.line_15_taxable_income")
        regular_15 = _get_num(pfic_block, "line_15_regular_taxable_income")
        # line_15_regular_taxable_income is the COUNTERFACTUAL line 15 WITHOUT the
        # PFIC ordinary income. Routing PFIC income through gross income/AGI can
        # push line 15 up by MORE than the PFIC amount itself — more taxable Social
        # Security once provisional income crosses a threshold, AGI-limited
        # deductions shrinking, etc. (Codex round 20). So require line 15 to grow by
        # AT LEAST the PFIC ordinary income (>=), not EXACTLY — an exact-equality
        # check false-rejects a correctly-recomputed threshold return, while `>=`
        # still catches PFIC income OMITTED from line 15 (which leaves line 15 short).
        ok = (_ord_raw is not None and abs(_ord_raw - fund_ord) <= tolerance
              and _nonexcess_raw is not None and abs(_nonexcess_raw - fund_nonexcess) <= tolerance
              and in_line15 is not None and abs(in_line15 - pfic_ordinary) <= tolerance
              and line_15 is not None and regular_15 is not None
              and line_15 >= (regular_15 + pfic_ordinary) - tolerance)
        if not ok:
            pfic_incomplete.append(
                f"§1291 current-year ordinary income (Σ funds' ordinary_income_"
                f"current {fund_ord:,.2f} + nonexcess_ordinary {fund_nonexcess:,.2f} "
                f"= {pfic_ordinary:,.2f}) is not reconciled into taxable income: "
                "require total_ordinary_income_current == Σ funds' "
                "ordinary_income_current, total_nonexcess_ordinary == Σ funds' "
                "nonexcess_ordinary, line_15_pfic_ordinary_income == their SUM, AND "
                "form_1040.line_15_taxable_income >= line_15_regular_taxable_income "
                "(the counterfactual line 15 WITHOUT PFIC income) + that sum — line "
                "15 must grow by AT LEAST the PFIC ordinary income (more if it also "
                "raised taxable Social Security or shrank AGI-limited deductions). A "
                "non-excess PFIC distribution or the excess current-year portion "
                "omitted from line 15 understates the tax.")
        # The line-15 check alone does not prove the income flowed through GROSS
        # income → AGI; a preparer could bolt it onto line 15 while leaving lines
        # 9/11 unchanged, omitting its effect on taxable SS, NIIT/MAGI, and
        # AGI-limited items (Codex round 21). Require line 9 (total income) AND line
        # 11 (AGI) to each grow by AT LEAST the PFIC ordinary income, measured from
        # the recorded counterfactual (WITHOUT PFIC income) baselines.
        line_9 = _get_num(result, "form_1040.line_9_total_income")
        regular_9 = _get_num(pfic_block, "line_9_regular_total_income")
        line_11 = _get_num(result, "form_1040.line_11_agi")
        regular_11 = _get_num(pfic_block, "line_11_regular_agi")
        agi_ok = (line_9 is not None and regular_9 is not None
                  and line_9 >= (regular_9 + pfic_ordinary) - tolerance
                  and line_11 is not None and regular_11 is not None
                  and line_11 >= (regular_11 + pfic_ordinary) - tolerance)
        if not agi_ok:
            pfic_incomplete.append(
                f"§1291 current-year ordinary income ({pfic_ordinary:,.2f}) is not "
                "reconciled into GROSS income / AGI: require form_1040.line_9_total_"
                "income >= line_9_regular_total_income + it AND form_1040.line_11_agi "
                ">= line_11_regular_agi + it (both counterfactuals WITHOUT PFIC "
                "income). PFIC ordinary income bolted onto line 15 but missing from "
                "lines 9/11 leaves taxable Social Security, NIIT/MAGI, and "
                "AGI-limited deductions/credits computed on a pre-PFIC AGI.")

    from agents.lib.tax_computations.federal.applicable_law import schedule_3a_issue
    advisories += schedule_3a_issue(result, (result.get("meta") or {}).get("tax_year"), profile_flags)

    ny_city_and_yonkers = _ny_city_and_yonkers_findings(
        result, profile_flags, tolerance)
    failed = bool(missing_records or phantom_files or pending_skips or refused_documents
                  or missing_targets or pfic_incomplete
                  or ny_city_and_yonkers or source_issues or unprinted
                  or any(not c.ok for c in sum_checks))
    return TieOutReport(
        records=len(ledger), skipped=sum(1 for r in ledger if r.skipped is not None),
        missing_records=missing_records, phantom_files=phantom_files,
        pending_skips=pending_skips,
        sum_checks=tuple(sum_checks),
        missing_result_targets=tuple(missing_targets),
        pfic_incomplete=tuple(pfic_incomplete),
        ny_city_and_yonkers=ny_city_and_yonkers,
        unverifiable=tuple(unverifiable),
        advisories=tuple(advisories),
        failed=failed, source_issues=source_issues, source_disclosures=source_review.disclosures + tuple(not_checked) + tuple(retirement_notes(ledger, result)),
        refused_documents=refused_documents, unprinted_amounts=tuple(unprinted))


# What a mismatch in a category can mean beyond a dropped amount.
_MISMATCH_NOTES = {
    _RETIREMENT_TAXABLE: (" — lines 4b and 5b together must be box 2a of each Form 1099-R. Where the taxable amount is another one, write why in "
                          "`retirement_support.rows` (doc_id, taxable, reason, source_ref), or work an IRA with own money in it through "
                          "compute_individual_8606"),
    ADVANCE_PTC: (" — Form 8962 line 25 is below the Forms 1095-A column C total. Re-read "
                  "column C, or correct line 25. A Part IV allocation of a policy shared with "
                  "another tax family is not supported: such a return stays a draft"),
}


def render_markdown(report: TieOutReport) -> str:
    lines = ["# Parse-to-return tie-out", ""]
    lines.append(f"- Ledger records: {report.records} ({report.skipped} skipped with reason)")
    lines.append("")
    if report.refused_documents:
        lines += ["## ⛔ Refused source entries", "", *[f"- {f}" for f in report.refused_documents], ""]
    if report.missing_records:
        lines += ["## ⛔ Documents with NO ledger record (parsed nothing?)", ""]
        lines += [f"- {f}" for f in report.missing_records]
        lines += ["", "Every source file must be parsed or explicitly skipped "
                  "with a reason — a silent drop here is the CP2000 scenario.", ""]
    if report.phantom_files:
        lines += ["## ⛔ Ledger records pointing at missing files", ""]
        lines += [f"- {f}" for f in report.phantom_files]
        lines.append("")
    if report.changed_sources:
        lines += ["## ⛔ Source documents changed since intake", ""]
        lines += [f"- {item}" for item in report.changed_sources]
        lines += ["", "Re-parse these documents and rebuild the ledger before computing again.", ""]
    if report.unprinted_amounts:
        lines += ["## ⛔ Recorded amounts their document does not print", "", *[f"- {item}" for item in report.unprinted_amounts],
                  "", "After a correction build the ledger again and compute the return again.", ""]
    if report.source_issues:
        lines += ["## ⛔ Unresolved source forms", "", *[f"- {item}" for item in report.source_issues], ""]
    if report.source_disclosures:
        lines += ["## Source form reconciliation", "", *[f"- {item}" for item in report.source_disclosures], ""]
    if report.pending_skips:
        lines += ["## ⛔ Documents skipped PENDING another skill", ""]
        lines += [f"- {s}" for s in report.pending_skips]
        lines += ["", "A pending skip is a to-do, not a resolution — its "
                  "amounts are in no sum. Run the named skill (its record "
                  "replaces the pending skip), then re-run /tax-compute.", ""]
    if report.missing_result_targets:
        lines += ["## ⛔ Ledger amounts with NO result section to land on", ""]
        lines += [f"- {t}" for t in report.missing_result_targets]
        lines += ["", "Each amount has no line on the return as computed — a "
                  "dropped form such as Schedule C, 8889 or Schedule D, or an "
                  "amount this toolkit does not route. None is a rounding issue.", ""]
    if report.pfic_incomplete:
        lines += ["## ⛔ PFIC §1291 computation INCOMPLETE", ""]
        lines += [f"- {t}" for t in report.pfic_incomplete]
        lines.append("")
    if report.ny_city_and_yonkers:
        lines += ["## ⛔ New York City / Yonkers tax not computed or not totalled", ""]
        lines += [f"- {t}" for t in report.ny_city_and_yonkers]
        lines.append("")
    lines += ["## Category sums (ledger vs result.json)", "",
              "| Category | Ledger | Result | Δ | |",
              "|---|---:|---:|---:|---|"]
    for c in report.sum_checks:
        if c.ok:
            mark = "✅"
        else:
            mark = "⛔ MISMATCH" + _MISMATCH_NOTES.get(c.category, "")
        lines.append(f"| {c.category} | {c.ledger_total:,.2f} | "
                     f"{c.result_total:,.2f} | {c.delta:,.2f} | {mark} |")
    if not report.sum_checks:
        lines.append("| (no tieable categories in ledger) | | | | |")
    lines.append("")
    if report.unverifiable:
        lines += ["## ⚠ Unverifiable categories (no result-side figures to tie to)", ""]
        lines += [f"- {c}" for c in report.unverifiable]
        lines += ["", "These sums exist in the ledger but the mapped result "
                  "section is absent/empty — verify them manually before "
                  "trusting the return.", ""]
    if report.advisories:
        lines += ["## ⚠ Advisory items (verify manually — not sum-tied)", ""]
        lines += [f"- {a}" for a in report.advisories]
        lines.append("")
    lines.append("## Verdict")
    lines.append("")
    lines.append("**FAILED — do not mark the return complete.**" if report.failed
                 else "**Tied out.**")
    lines.append("")
    return "\n".join(lines)


def list_document_files(workspace: Path, inventory: SourceInventory | None = None) -> "list[str]":
    return (inventory if inventory is not None else source_inventory(workspace)).documents


def write_report(workspace: Path, markdown: str) -> Path:
    summaries = workspace / "summaries"
    # mkdir(exist_ok=True) accepts a symlink (or, on Windows, a junction —
    # is_reparse_point() catches both; see secure_fs.py's module docstring
    # for why is_symlink() alone misses a junction) pointing at an existing
    # directory without complaint (is_dir() follows it), and the chmod below
    # would then resolve through the link and mutate the external target's
    # permissions — before _validate_subpath's resolve()-based check further
    # down ever gets a chance to reject the path as outside workspace.
    # is_reparse_point() fails CLOSED — everything but FileNotFoundError
    # propagates rather than certifying an uninspected path as safe — and this
    # call sits OUTSIDE any try, so an untranslated OSError would escape
    # write_report as a bare traceback past every caller's `except TieOutError`
    # (including _main's).
    try:
        summaries_is_reparse = is_reparse_point(summaries)
    except OSError as e:
        raise TieOutError(
            f"Could not determine whether {redact(summaries)} is a symlink "
            f"or junction: {redact(e)} — refusing to write through a path "
            f"that could not be inspected.") from e
    if summaries_is_reparse:
        raise TieOutError(
            f"{redact(summaries)} is a symlink or junction, not a real "
            f"directory — refusing to write through it.")
    summaries.mkdir(mode=0o700, exist_ok=True)
    # summaries/ holds one file per source document, named after it, so the
    # listing discloses on its own. A chmod failure here fails the write
    # rather than continuing into a directory that could not be secured —
    # archive.py and scenario.py hold the same line for the runtime paths
    # they create (AGENTS.md SECURITY §1).
    try:
        secure_path(summaries)
    except OSError as e:
        raise TieOutError(
            f"Could not secure {redact(summaries)} (chmod 700): "
            f"{redact(e)}") from None
    target = _validate_subpath((summaries / "_tie_out.md").resolve(), workspace)
    # `mode` on os.open is a create-only argument — POSIX ignores it when
    # target already exists (a re-run of the tie-out gate over a report from
    # before this hardening), so opening alone does not guarantee 600. The
    # explicit secure_fd right after open, before any content is written,
    # closes that window instead of leaving the report at its old, possibly
    # looser mode for the whole write — scenario.py holds the same line.
    # secure_fd prefers fchmod on the open descriptor where the platform has
    # it; it does not exist on Windows, a supported platform, so it falls
    # back there to the same PowerShell-ACL-based enforcement secure_path
    # uses everywhere else on that platform.
    # ONE writer for every runtime artifact (V10, `secure_fs.atomic_write`).
    # This wrote IN PLACE, and it is the HARD GATE's own record — the artifact
    # V8's receipt binds a filing package to — so an interrupted write left a
    # truncated report under the name the next reader trusts.
    try:
        with atomic_write(target, encoding="utf-8") as f:
            f.write(markdown)
    except OSError as e:
        raise TieOutError(f"Could not write {redact(target)}: {redact(e)}") from e
    return target


def _read_json_snapshot(path: Path, what: str) -> tuple[bytes, dict]:
    if not path.exists():
        raise TieOutError(f"{what} not found at {redact(path)}")
    try:
        raw = path.read_bytes()
        return raw, json.loads(raw)
    except json.JSONDecodeError as e:
        raise TieOutError(f"{what} is malformed: {redact(e)}")


def _read_json(path: Path, what: str) -> dict:
    return _read_json_snapshot(path, what)[1]


def _w2_outcomes(ledger: list[LedgerRecord], ledger_digest: str) -> dict:
    records = (record for record in ledger if record.skipped is None
               and _is_w2(record.form_type, dict(record.key_boxes)))
    items = {}
    for number, record in enumerate(records, 1):
        boxes = dict(record.key_boxes)
        status = record.w2_box_status or {}
        # The AA128 shape, declared instead of dropped: box 1 "blank" while the
        # same form reports any other W-2 amount (boxes 2-7). A verified zero
        # is recorded as the amount 0, never as a blank.
        reported = any(value > 0 for category, value in record.key_boxes
                       if category in _W2_SIGNALS and category != "wages")
        for box, (category, meaning) in _W2_BOXES.items():
            if status.get(box) == "blank" and box == "1" and reported:
                outcome = "open"
                meaning = "wages; recorded blank beside other W-2 amounts"
            elif status.get(box) == "blank":
                outcome = "not_applicable"
            elif category in boxes:
                outcome = "reviewed"
            else:
                outcome = "open"
            item_id = f"{material_evidence.W2_PREFIX}{receipt._entry_key(record.doc_id)}.{box}"
            items[item_id] = {
                "label": f"W-2 #{number} Box {box} ({meaning})",
                "outcome": outcome,
                "inputs": {"parse_ledger.json": ledger_digest} if outcome != "open" else {},
            }
    return items


def _source_outcomes(ledger: list[LedgerRecord], gate_inputs: dict) -> tuple[dict, tuple[str, ...]]:
    items = {}
    changed = []
    for number, record in enumerate(ledger, 1):
        key = receipt._entry_key(record.file)
        current = gate_inputs.get(key, {}).get("digest")
        if current is None:
            continue  # Coverage reports a missing or ineligible file.
        if record.source_sha256 is None:
            detail = "re-parse required to bind source bytes"
        elif current != record.source_sha256:
            detail = "changed since intake"
            changed.append(f"Document #{number} in the parse ledger")
        else:
            continue
        items[f"{material_evidence.SOURCE_PREFIX}{key}"] = {
            "label": f"Document #{number} in the parse ledger ({detail})", "outcome": "open", "inputs": {},
        }
    return items, tuple(changed)


def _main(argv: list) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="agents.lib.tie_out")
    add_workspace_argument(parser)
    parser.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE)
    parser.add_argument("--json", action="store_true", help="emit JSON instead of markdown")
    args = parser.parse_args(argv)

    try:
        workspace = resolve_workspace(args.workspace).resolve()
        hold_workspace(workspace, "tie_out")
        ledger_path = _validate_subpath((workspace / "parse_ledger.json").resolve(), workspace)
        result_path = _validate_subpath((workspace / "result.json").resolve(), workspace)
        ledger_raw, ledger_data = _read_json_snapshot(ledger_path, "parse_ledger.json")
        ledger = load_ledger(ledger_data)
        crypto_name = "crypto_transactions.json"
        crypto_path = _validate_subpath(workspace / crypto_name, workspace)
        crypto_raw, crypto_source = (
            _read_json_snapshot(crypto_path, crypto_name) if crypto_path.exists() else (None, {})
        )
        # BEFORE anything is read: the digests this gate's verdict will be
        # bound to. Hashing after the verdict would bind a PASS to a document
        # that arrived while the report was being written — a gate certifying a
        # file it never saw, which is what the receipt exists to catch (V8).
        inventory = source_inventory(workspace)
        gate_inputs = receipt.gate_inputs(workspace, "tie_out", inventory=inventory, contents={
            material_evidence.FILENAME: None,
            "parse_ledger.json": ledger_raw,
            crypto_name: crypto_raw,
        })
        source_items, changed_sources = _source_outcomes(ledger, gate_inputs)
        material_evidence.sync_group(workspace, material_evidence.SOURCE_PREFIX, source_items)
        ledger_sha256 = receipt._sha256(ledger_raw)
        material_evidence.sync_group(workspace, material_evidence.W2_PREFIX,
                                     _w2_outcomes(ledger, ledger_sha256))
        evidence_raw, evidence_items = material_evidence.read(workspace)
        for item_id in (material_evidence.PERSONAL_1099K_ITEM, material_evidence.BUSINESS_OVERLAP_ITEM,
                        material_evidence.EXCESS_SS_EMPLOYERS_ITEM):
            if item_id in evidence_items and material_evidence.open_items(
                    workspace, {item_id: evidence_items[item_id]}, {}):
                evidence_items.pop(item_id)
        if evidence_raw is not None:
            name = material_evidence.FILENAME
            gate_inputs[receipt._entry_key(name)] = {"name": name, "digest": receipt._sha256(evidence_raw)}
        result = _read_json(result_path, "result.json")
        # A PFIC taxable event acknowledged in the profile REQUIRES a computed
        # §1291 result — read the flag so the gate can fail an event that reached
        # compute (gate acknowledged) but produced no fund. Also count the
        # no-election foreign funds that had a taxable distribution/disposition so
        # the gate can require ONE computed result per taxable fund (not just one).
        pfic_event_expected = False
        expected_pfic_fund_ids: set = set()
        any_taxable_pfic_recorded = False
        invalid_pfic_elections: list = []
        pfic_positive_event_ids: set = set()
        pfic_missing_amount_ids: set = set()
        pfic_disposition_positive_ids: set = set()
        pfic_holding_mismatch_ids: set = set()
        pfic_multiyear_disposition_ids: set = set()
        pfic_recompute_failures: list = []
        eic_screening: "bool | None" = None
        profile_flags: "dict | None" = None
        prof: "dict | None" = None
        ca_law: "dict | None" = None
        option_exercise_answer: "bool | None" = None
        specific_identification_answer: "bool | None" = None
        profile_path = (workspace / "taxpayer_profile.json").resolve()
        if profile_path.exists():
            prof = _read_json(_validate_subpath(profile_path, workspace),
                              "taxpayer_profile.json")
            flags = prof.get("flags") if isinstance(prof.get("flags"), dict) else {}
            pfic_event_expected = flags.get("has_pfic_taxable_event") is True
            # Absent and null both stay None — see the tri-state note in
            # `evaluate`. Any present non-bool reads as unanswered rather
            # than as a no: capabilities._flag_value refuses it by name at
            # Step 0.7, so this gate is never reached with one in the
            # pipeline, and the loud direction is the safe one if it is.
            _eic_flag = flags.get("may_qualify_for_eic")
            eic_screening = _eic_flag if isinstance(_eic_flag, bool) else None
            profile_flags = _flags_for_city_and_yonkers(prof, flags)
            # Absent, null or non-bool are all unanswered (capabilities refuses
            # a non-bool by name at Step 0.7).
            _opt = flags.get("has_digital_asset_option_exercise")
            option_exercise_answer = _opt if isinstance(_opt, bool) else None
            _lots = flags.get("has_crypto_specific_identification")
            specific_identification_answer = _lots if isinstance(_lots, bool) else None
            (expected_pfic_fund_ids, any_taxable_pfic_recorded,
             invalid_pfic_elections) = _expected_pfic_fund_ids(prof)
            _cy = result.get("meta", {}).get("tax_year") if isinstance(result.get("meta"), dict) else None
            if _cy is None:
                _cy = prof.get("tax_year")
            (pfic_positive_event_ids, pfic_missing_amount_ids,
             pfic_disposition_positive_ids) = _pfic_positive_event_ids(prof, _cy)
            (pfic_holding_mismatch_ids, pfic_multiyear_disposition_ids,
             _mydist) = _pfic_holding_year_checks(prof, _cy)
            # Load the fetched historical top rates + §6621 quarterly rates so the
            # recompute can verify the per-fund deferred tax AND interest (the full
            # add-on), not just the deferred lower bound. Absent/incomplete → a
            # multi-year fund's add-on is unverifiable and the recompute FAILS closed.
            _hist_rate, _under_rates = None, None
            if type(_cy) is int:
                _law_path = (workspace / f"tax_law_{_cy}.json").resolve()
                if _law_path.exists():
                    try:
                        _law = _read_json(_validate_subpath(_law_path, workspace),
                                          f"tax_law_{_cy}.json")
                        ca_law = _law
                        _fed = _law.get("federal") if isinstance(_law.get("federal"), dict) else {}
                        _htr = _fed.get("historical_top_rate")
                        if isinstance(_htr, dict) and _htr:
                            _hist_rate = _htr
                        _ur = _fed.get("underpayment_rates")
                        if isinstance(_ur, list) and _ur:
                            _under_rates = _ur
                    except TieOutError:
                        _hist_rate, _under_rates = None, None
            pfic_recompute_failures = _pfic_recompute_checks(
                prof, result, _cy, args.tolerance, historical_top_rate=_hist_rate,
                underpayment_rates=_under_rates)
        report = evaluate(ledger, result, list_document_files(workspace, inventory),
                          source_workspace=workspace,
                          refused_documents=tuple(entry.diagnostic() for entry in inventory.refused),
                          tolerance=args.tolerance,
                          pfic_event_expected=pfic_event_expected,
                          expected_pfic_fund_ids=expected_pfic_fund_ids,
                          any_taxable_pfic_recorded=any_taxable_pfic_recorded,
                          invalid_pfic_elections=invalid_pfic_elections,
                          pfic_positive_event_ids=pfic_positive_event_ids,
                          pfic_missing_amount_ids=pfic_missing_amount_ids,
                          pfic_disposition_positive_ids=pfic_disposition_positive_ids,
                          pfic_holding_mismatch_ids=pfic_holding_mismatch_ids,
                          pfic_multiyear_disposition_ids=pfic_multiyear_disposition_ids,
                          pfic_recompute_failures=pfic_recompute_failures,
                          eic_screening=eic_screening,
                          profile_flags=profile_flags,
                          option_exercise_answer=option_exercise_answer,
                          specific_identification_answer=specific_identification_answer,
                          crypto_source=crypto_source,
                          profile=prof, tax_law=ca_law,
                          evidence_items=evidence_items, ledger_sha256=ledger_sha256)
        if changed_sources:
            report = replace(report, failed=True, changed_sources=changed_sources)
        markdown = render_markdown(report)
    except (WorkspaceError, TieOutError, RolloverError, receipt.ReceiptError,
            material_evidence.MaterialEvidenceError, OSError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return 1

    # The VERDICT is printed, and its exit code decided, BEFORE the report is
    # persisted. write_report deliberately fails CLOSED on a chmod/write error
    # (an unsecured report is worse than no report), but that failure must not
    # be allowed to suppress a verdict already computed, nor to downgrade a
    # FAILED gate to exit 1 — which /tax-compute Step 12.7 documents as
    # "parse_ledger.json is missing or malformed", sending the agent to fix a
    # ledger that is fine while the dropped-1099 failure this gate exists to
    # raise is never printed at all. A permissions fault must not be able to
    # mask a tax-correctness fault.
    if args.json:
        out = {
            "failed": report.failed,
            "records": report.records,
            "skipped": report.skipped,
            "missing_records": list(report.missing_records),
            "phantom_files": list(report.phantom_files),
            "refused_documents": list(report.refused_documents),
            "changed_sources": list(report.changed_sources),
            "unprinted_amounts": list(report.unprinted_amounts),
            "source_issues": list(report.source_issues),
            "source_disclosures": list(report.source_disclosures),
            "pending_skips": list(report.pending_skips),
            "sum_checks": [vars(c) for c in report.sum_checks],
            "missing_result_targets": list(report.missing_result_targets),
            "ny_city_and_yonkers": list(report.ny_city_and_yonkers),
            "unverifiable": list(report.unverifiable),
            "advisories": list(report.advisories),
        }
        print(json.dumps(out, indent=2))
    else:
        print(markdown)

    exit_code = 2 if report.failed else 0
    try:
        write_report(workspace, markdown)
    except (WorkspaceError, TieOutError, RolloverError, receipt.ReceiptError, OSError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        # Never below 1 (the write really did fail, so this is not a clean
        # pass) and never below the verdict's own code — 2 outranks it, so a
        # FAILED tie-out still exits 2 even when its report could not be
        # written. The receipt is NOT written when the report could not be:
        # that was one `try` before this was extracted, and keeping the early
        # return preserves it exactly.
        return max(exit_code, 1)
    # ...and the receipt, for the same reason and under the same rule, which
    # `record_after_verdict` now holds once for all three gates: written AFTER
    # the verdict is printed, a failure here never lowers the verdict's exit
    # code, and a FAILED gate is RECORDED as failed rather than left unwritten —
    # /tax-generate can tell "this gate failed" from "this gate never ran", and
    # both refuse a filing package (V8).
    return receipt.record_after_verdict(
        workspace, "tie_out", receipt.PASS if not report.failed else "FAILED",
        exit_code, inputs=gate_inputs, disclosures=report.source_disclosures)


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
