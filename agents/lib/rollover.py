#!/usr/bin/env python3
"""Rollover prior-year carryforwards, identity, dependents, and expected sources
from archive/{year}/ into current-year workspace files.

Pure functions for diff/merge logic; thin I/O wrappers at edges.
"""

import copy
import json
import math
import re
import sys
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from agents.lib.secure_fs import (  # noqa: E402
    HalfApplied, PublishedButNotSecured, atomic_paths, first_non_finite, is_reparse_point, redact, year_or_shape)

if TYPE_CHECKING:
    from agents.lib.tie_out import LedgerRecord


class RolloverError(Exception):
    """Raised when /tax-rollover cannot safely proceed."""


class ImportedSeedError(RolloverError):
    """The archive is a prior-return import seed, which holds carryforwards
    for rollover and nothing a complete-return comparison could use."""


# --- FIELD_MAP -------------------------------------------------------------
# Stable carryforward/identity keys → JSON paths in source and target files.
# Schema renames in newer toolkit versions don't break older archived returns
# because lookup is by stable key, not raw path.

FIELD_MAP: dict[str, dict] = {
    "rental_carryforward": {
        "category": "carryforwards", "source_path": "schedule_e_rentals.carryforward",
        "target_file": "taxpayer_profile.json", "target_path": "prior_year.rental_carryforward",
        "transform": "rental_carryforward",
    },
    "charitable_carryforward_federal": {
        "category": "carryforwards", "source_path": "schedule_a",
        "target_file": "taxpayer_profile.json",
        "target_path": "prior_year.charitable_carryforward_ledger.federal",
        "transform": "charitable_ledger", "jurisdiction": "federal",
    },
    "charitable_carryforward_ca": {
        "category": "carryforwards", "source_path": "schedule_ca_itemized",
        "target_file": "taxpayer_profile.json",
        "target_path": "prior_year.charitable_carryforward_ledger.CA",
        "transform": "charitable_ledger", "jurisdiction": "CA",
    },
    # Category 1: Carryforwards (dollar amounts)
    "capital_loss_carryforward": {
        "category": "carryforwards",
        # Whole schedule_d block. `_capital_loss_changes` writes the
        # short/long SPLIT fields when the archive carries the Capital Loss
        # Carryover Worksheet block, and offers a combined lower bound on this
        # legacy target — for resolution, never applied as a split — when it
        # does not.
        "source_path": "schedule_d",
        "target_file": "taxpayer_profile.json",
        "target_path": "prior_year.capital_loss_carryforward",
        "transform": "capital_loss_split",
    },
    "qbi_loss_carryforward": {
        "category": "carryforwards",
        "source_path": "form_8995_qbi.line_16_qbi_loss_carryforward",
        "target_file": "taxpayer_profile.json",
        "target_path": "prior_year.qbi_loss_carryforward",
        "transform": "abs",
    },
    "reit_ptp_loss_carryforward": {
        "category": "carryforwards",
        "source_path": "form_8995_qbi.line_17_reit_ptp_loss_carryforward",
        "target_file": "taxpayer_profile.json",
        "target_path": "prior_year.reit_ptp_loss_carryforward",
        "transform": "abs",
    },
    "unused_ftc_carryforward": {
        "category": "carryforwards",
        "source_path": "form_1116_ftc",
        "target_file": "taxpayer_profile.json",
        "target_path": "prior_year.unused_ftc_carryforward",
        "transform": "ftc_unused",
    },
    "ira_basis": {
        "category": "carryforwards",
        "source_path": "form_8606",  # _ira_changes validates independent line 14 balances
        "target_file": "taxpayer_profile.json",
        "target_path": "prior_year.ira_basis_by_taxpayer",
        "transform": "ira_basis",
    },
    "amt_credit_carryforward": {
        "category": "carryforwards",
        # Written by /tax-compute: this year's deferral-attributable AMT
        # (compute_form_6251 form_8801_carryforward) PLUS any unused prior
        # credit (compute_form_8801_credit carryforward_remaining). Losing
        # it forfeits the ISO AMT money permanently.
        "source_path": "form_6251.form_8801_carryforward_to_next_year",
        "target_file": "taxpayer_profile.json",
        "target_path": "prior_year.amt_credit_carryforward",
        "transform": "abs",
    },
    "ca_amt_credit_carryforward": {
        "category": "carryforwards",
        # The checked builder writes the AGGREGATE: qualified opening credit
        # less FTB3510's credit ALLOWABLE, plus current ISO deferral AMT.
        # compute_ca_schedule_p alone supplies only the NEW deferral amount.
        # Never add the prior credit again during rollover.
        "source_path": "california_540.schedule_p.carryforward_to_next_year",
        "target_file": "taxpayer_profile.json",
        "target_path": "prior_year.ca_amt_credit_carryforward",
        "transform": "abs",
    },
    "ca_ptet_credit_carryovers": {
        "category": "carryforwards",
        "source_path": "california_540.ftb_3804_cr.carryovers_to_next_year",
        "target_file": "taxpayer_profile.json",
        "target_path": "prior_year.ca_ptet_credit_carryovers",
        "transform": "ca_ptet_vintages",
    },
    "prior_overpayment_applied": {
        "category": "carryforwards",
        # Form 1040 line 36 — the part of LAST year's overpayment applied to
        # THIS year's estimated tax. It becomes part of this year's line 26,
        # "estimated tax payments and amount applied from the prior-year
        # return", and it is the one payment on that line with no document
        # behind it: no 1099, no ledger record, nothing the tie-out gate can
        # see. The profile field existed and NOTHING wrote it — dead
        # scaffolding, which is the D1 lesson this repository already learned
        # once — so the carry was manual and silently skippable.
        #
        # Losing it UNDER-states line 26, which under-states line 33's
        # payments, which OVER-states line 37: the taxpayer is billed for money
        # they have already paid. The federal payment review reconciles this
        # opening amount to effective dates and allocations before deriving line 26.
        "source_path": "form_1040.line_36_applied_to_next_year",
        "target_file": "taxpayer_profile.json",
        "target_path": "prior_year.estimated_payments_applied",
        "transform": "federal_applied_payment",
    },
    "ca_prior_overpayment_applied": {
        "category": "carryforwards",
        "source_path": "california_540.line_98",
        "target_file": "taxpayer_profile.json",
        "target_path": "prior_year.ca_estimated_payments_applied",
        "transform": "ca_applied_payment",
    },
    # Category 2: Static identity
    "primary_first_name": {
        "category": "identity",
        "source_path": "primary.first_name",
        "target_file": "taxpayer_profile.json",
        "target_path": "primary.first_name",
        "transform": None,
    },
    "primary_middle_name": {
        "category": "identity", "source_path": "primary.middle_name",
        "target_file": "taxpayer_profile.json", "target_path": "primary.middle_name",
        "transform": None,
    },
    "primary_last_name": {
        "category": "identity", "source_path": "primary.last_name",
        "target_file": "taxpayer_profile.json", "target_path": "primary.last_name",
        "transform": None,
    },
    "primary_ssn_last4": {
        "category": "identity", "source_path": "primary.ssn_last4",
        "target_file": "taxpayer_profile.json", "target_path": "primary.ssn_last4",
        "transform": None,
    },
    "primary_dob": {
        "category": "identity", "source_path": "primary.dob",
        "target_file": "taxpayer_profile.json", "target_path": "primary.dob",
        "transform": None,
    },
    "primary_occupation": {
        "category": "identity", "source_path": "primary.occupation",
        "target_file": "taxpayer_profile.json", "target_path": "primary.occupation",
        "transform": None,
    },
    "spouse_block": {
        "category": "identity", "source_path": "spouse",
        "target_file": "taxpayer_profile.json", "target_path": "spouse",
        "transform": "spouse_conditional",
    },
    "address_block": {
        "category": "identity", "source_path": "address",
        "target_file": "taxpayer_profile.json", "target_path": "address",
        "transform": None,
    },
    "filing_status": {
        "category": "identity", "source_path": "filing_status",
        "target_file": "taxpayer_profile.json", "target_path": "filing_status",
        "transform": "filing_status_ask",
    },
}


# --- Dataclasses -----------------------------------------------------------

@dataclass(frozen=True)
class Change:
    category: str
    json_path: str
    target_file: str
    prior_value: Any
    current_value: Any
    action_suggested: str  # "apply" | "ask" | "skip"
    reason: str
    writes: bool = True  # False: a question for the person, which `apply` prints and never writes


@dataclass
class PriorReturn:
    year: int
    result: dict
    profile: dict
    ledger: list["LedgerRecord"] = field(default_factory=list)
    ledger_unreadable: bool = False


# --- I/O ------------------------------------------------------------------

def _refuse_non_finite(obj, name: str) -> None:
    """AGENTS.md §8 at the one boundary every archived figure crosses.

    `json.loads` accepts `NaN`, `Infinity` and `-Infinity`, and parses `1e999`
    to `inf`. All of them pass `isinstance(x, (int, float))`, and every
    comparison with NaN is False — so `+inf` passed the explicit block's
    `v > 0`, a NaN skipped it and fell to the legacy path where NaN and −inf
    passed `raw >= 0`, and the carryforward written into the profile was
    `nan` or `inf` (E6 of the 2026-09-05 review). Refused here, no transform
    has to know. The walk is `secure_fs.first_non_finite`, shared with the
    tax-law cache reader.
    """
    where = first_non_finite(obj)
    if where is not None:
        raise RolloverError(
            f"{name} holds a non-finite number at {where} — NaN and "
            "Infinity are not figures; correct the file")


def _read_json(path: Path) -> dict:
    if not path.exists():
        raise RolloverError(f"{redact(path)} does not exist")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise RolloverError(f"{redact(path.name)} is malformed: {redact(e)}")
    _refuse_non_finite(data, redact(path.name))
    return data


def projection_refusal(result) -> "str | None":
    """Why `result` is not a return: a projection saved for December planning.

    `projection.exposure` lays a full-year estimate out as a return's lines. It
    has no documents, payments or credits behind it, so a tool that files,
    checks or carries a return forward raises this as its own error."""
    meta = result.get("meta") if isinstance(result, dict) else None
    if not isinstance(meta, dict) or meta.get("projected_as_of") is None:
        return None
    return ("This file is a projection, not a finished return. Only /tax-harvest, /tax-roth-convert and "
            "/tax-scenario can start from it. Run /tax-compute for the return.")


def load_prior(archive_dir: Path, year: int, *, allow_imported: bool = False) -> PriorReturn:
    archive_dir = Path(archive_dir)
    if not archive_dir.exists():
        raise RolloverError(
            f"archive directory {redact(archive_dir)} does not exist")
    result = _read_json(archive_dir / "result.json")
    if refusal := projection_refusal(result):
        raise RolloverError(refusal)
    profile = _read_json(archive_dir / "taxpayer_profile.json")
    meta_year = result.get("meta", {}).get("tax_year")
    if meta_year != year:
        raise RolloverError(
            f"Archive at {redact(archive_dir)} is for TY{meta_year}, not "
            f"TY{year}. Refusing to roll inconsistent data."
        )
    if result.get("meta", {}).get("source") == "imported_prior_return" or "prior_return_import" in result:
        if not allow_imported:
            raise ImportedSeedError(
                "An imported seed is not a complete computed return; use it only for reviewed rollover")
        from agents.lib.prior_return import ImportError, validate_reviewed, verify_source
        try:
            validate_reviewed(result, profile)
            verify_source(archive_dir.parent.parent, result)
        except (ImportError, ValueError, TypeError, KeyError) as exc:
            raise RolloverError("Imported prior return is pending review or has changed; confirm it before rollover") from exc
    ledger, unreadable = _archived_ledger(archive_dir / "parse_ledger.json")
    return PriorReturn(year=year, result=result, profile=profile, ledger=ledger,
                       ledger_unreadable=unreadable)


def _archived_ledger(path: Path) -> tuple[list["LedgerRecord"], bool]:
    """The archived intake ledger, or ([], True) when it cannot be read.

    Only expected sources use it. A ledger written before today's ledger rules
    stopped rollover, the year-over-year diff and the projection with it; the
    prior payer lists still serve, and the diff asks about the gap instead.
    """
    if is_reparse_point(path):
        return [], True
    if not path.exists():
        return [], False
    from agents.lib.tie_out import TieOutError, load_ledger
    try:
        return load_ledger(_read_json(path)), False
    except (OSError, RolloverError, TieOutError, TypeError, ValueError):
        return [], True


@dataclass
class CurrentState:
    result: dict
    profile: dict
    tax_law: dict


def _get_path(d: dict, dotted: str, default=None):
    """Read a.b.c from nested dict; return default if any segment missing."""
    cur = d
    for seg in dotted.split("."):
        if not isinstance(cur, dict) or seg not in cur:
            return default
        cur = cur[seg]
    return cur


def _set_path(d: dict, dotted: str, value: Any) -> None:
    """Write value at a.b.c in nested dict, creating intermediate dicts as needed."""
    cur = d
    segs = dotted.split(".")
    for seg in segs[:-1]:
        if seg not in cur or not isinstance(cur[seg], dict):
            cur[seg] = {}
        cur = cur[seg]
    cur[segs[-1]] = value


def _is_amount(raw) -> bool:
    """Whether an amount is actually THERE.

    `_amount` below reads an absent or unreadable one as 0, which is the right
    default for something being summed and the wrong answer to "did anybody
    write this figure down?". A bool is JSON's `true`, not a dollar, and
    `abs(True)` is 1; `_read_json` refuses a non-finite float before any
    transform runs, and this is the same rule for a caller that did not come
    through it.
    """
    return (not isinstance(raw, bool) and isinstance(raw, (int, float))
            and math.isfinite(raw))


def _amount(raw) -> float:
    """`raw` as an amount, or 0 when it is absent or not one."""
    return raw if _is_amount(raw) else 0


_STATUS_CODES = {
    "SINGLE": "SINGLE", "MFJ": "MFJ", "MFS": "MFS", "HOH": "HOH", "QSS": "QSS",
    "MARRIED FILING JOINTLY": "MFJ", "MARRIED FILING SEPARATELY": "MFS",
    "HEAD OF HOUSEHOLD": "HOH", "QUALIFYING SURVIVING SPOUSE": "QSS",
    "QUALIFYING WIDOW(ER)": "QSS", "QUALIFYING WIDOWER": "QSS", "QUALIFYING WIDOW": "QSS",
}


def _status_code(filing_status) -> "str | None":
    """The canonical short code, or None for a status this module cannot read.
    Not `projection._canonical_status`: capabilities imports this module at
    load and projection imports capabilities, so the mapping is spelled here."""
    return _STATUS_CODES.get(str(filing_status or "").strip().upper())


def _capital_loss_cap(filing_status) -> "tuple[int, bool]":
    """The prior return's §1211(b) cap, and whether it had to be ASSUMED.

    The constants are the engine's (`tax_computations.CAPITAL_LOSS_LIMIT*`),
    imported inside the function: capabilities imports this module at load
    and tax_computations sits behind projection on that path. A status this
    module cannot read takes the $3,000 cap — the SMALLER bound — and says so:
    the bound is a value the `ask` lands, so it must be the one no filer's
    true carryforward sits below (an MFS filer's is $1,500 higher, and the
    reason says that too).
    """
    from agents.lib.tax_computations import CAPITAL_LOSS_LIMIT, CAPITAL_LOSS_LIMIT_MFS
    code = _status_code(filing_status)
    if code is None:
        return CAPITAL_LOSS_LIMIT, True
    return (CAPITAL_LOSS_LIMIT_MFS if code == "MFS" else CAPITAL_LOSS_LIMIT), False


_SCHEDULE_D_NETS = (("part_i_short_term", "line_7_net_short_term"),
                    ("part_ii_long_term", "line_15_net_long_term"))


def _capital_loss_carryforward(raw, filing_status=None) -> dict:
    """The prior return's capital-loss carryforward, BY CHARACTER when known.

    A carryforward is not one figure: Schedule D line 6 takes the short-term
    part and line 14 the long-term part, and short-term loss offsets ordinary
    income first, so a combined number cannot be placed on the next return
    without a split nobody can guess (X3 of the 2026-09-05 review — the
    profile carried one figure and the compute skill had nowhere to put it).

    Returns one of:
      {"short_term": x, "long_term": y} — the explicit Capital Loss Carryover
        Worksheet block /tax-compute wrote, when its TOTAL sits between the
        bounds line 16 implies: at least abs(line 16) − cap, at most
        abs(line 16); the answer. Both ZERO when the archive positively
        establishes that nothing carries (a gain year with no block, or an
        explicit zero block beside a loss inside the cap) — an answer too,
        because a stale figure in the target profile must be retired, and
        "the archive says zero" is not "the archive is silent".
      {"combined": z, "unresolved": "contradiction"} — a block is present but
        its total is outside those bounds: below, it is the template's
        scaffolding (all zero), a half-filled one, or a sign slip; above (or
        any non-zero block beside a gain), it is the pre-deduction loss
        written where the carryover belongs. The lower bound is offered for
        RESOLUTION, never split by guess.
      {"combined": z, "unresolved": "legacy"} — no block (an archive older
        than the worksheet, or a bare line-16 number): the same lower bound,
        the same resolution. A loss INSIDE the cap with no block is this too,
        with a bound of zero: the worksheet uses less than the cap when
        taxable income is low, so "inside the cap" is not proof that nothing
        carries. `cap_assumed` is True when the prior filing status could not
        be read and the $3,000 cap — the smaller bound — was taken.
      {"combined": 0, "unresolved": "one_net"} — one of lines 7 and 15 holds an
        amount, the other is blank, and nothing states their sum.
      {} — the archive is SILENT: no Schedule D figure at all.

    The derivation is a LOWER bound: the worksheet only ever uses less than
    the cap (when taxable income is low), never more.
    """
    zeros = {"short_term": 0, "long_term": 0}
    if raw is None:
        return {}
    if isinstance(raw, dict):
        block = raw.get("loss_carryforward_to_next_year")
        has_block = isinstance(block, dict)
        blank = not has_block or all(block.get(side) is None for side in ("short_term", "long_term"))
        line16 = _amount(raw.get("line_16_combined"))
        parts = [(raw.get(part), line) for part, line in _SCHEDULE_D_NETS]
        nets = [part.get(line) if isinstance(part, dict) else None for part, line in parts]
        if raw.get("line_16_combined") is None and blank:
            # A return the builder does not govern may record its nets alone.
            if not all(_is_amount(net) for net in nets):
                return {"combined": 0, "unresolved": "one_net", "cap_assumed": False} if any(map(_amount, nets)) else {}
            line16 = round(sum(nets), 2)
            has_block = has_block and line16 < 0
        elif raw.get("line_16_combined") is None and all(_is_amount(net) for net in nets):
            line16 = round(sum(nets), 2)  # The block is held to the nets, not to a line 16 of 0.
        elif blank and line16 >= 0 and _is_amount(raw.get("line_16_combined")) and (
                not any(map(_amount, nets)) or round(sum(map(_amount, nets)), 2) == round(line16, 2)):
            has_block = False  # The template's nulls beside a gain or a recorded 0 contradict nothing.
        # An ANSWER needs both sides actually written down. A worksheet block
        # whose amounts are missing is the template's scaffolding, and reading
        # a missing amount as a computed zero turned "nobody filled this in"
        # into "the return establishes that nothing carries" — which retires a
        # live carryforward out of the target profile. A half-filled block
        # stays a contradiction, which is what the docstring above already
        # calls it.
        answered = has_block and all(_is_amount(block.get(side))
                                     for side in ("short_term", "long_term"))
        st = max(_amount(block.get("short_term")), 0) if answered else 0
        lt = max(_amount(block.get("long_term")), 0) if answered else 0
    else:
        line16, has_block, answered, st, lt = _amount(raw), False, False, 0, 0
    cap, cap_assumed = _capital_loss_cap(filing_status)
    lower_bound = max(abs(line16) - cap, 0) if line16 < 0 else 0
    upper_bound = abs(line16) if line16 < 0 else 0
    # In cents: the worksheet's own result sits ON a bound (the cap fully
    # used, or none of it), and float sums of cent amounts land one ulp off.
    total = round(st + lt, 2)
    if answered and (st > 0 or lt > 0) and round(lower_bound, 2) <= total <= round(upper_bound, 2):
        return {"short_term": st, "long_term": lt}
    if answered and st == lt == 0 and lower_bound == 0:
        return dict(zeros)            # a computed zero beside a loss inside the cap
    if not has_block and line16 >= 0:
        return dict(zeros)            # a gain year: nothing carries
    return {"combined": lower_bound,
            "unresolved": "contradiction" if has_block else "legacy",
            "cap_assumed": cap_assumed}


def _transform_abs(raw):
    return abs(_amount(raw))


def _ftc_paid_less_allowed(raw: dict) -> float:
    return max(_amount(raw.get("foreign_tax_paid_usd")) - _amount(raw.get("ftc_allowed")), 0)


def _transform_ftc_unused(raw):
    """Unused taxes originate only in a Form 1116 year.

    A simplified election, a deduction or tax not claimed has no limitation to
    exceed, so paid less allowed there is no carryforward. The carryforward
    diff routes this entry through `_ftc_changes`, which rolls Schedule B
    baskets instead of this aggregate.
    """
    if not isinstance(raw, dict) or raw.get("method") != "form_1116":
        return 0
    return _ftc_paid_less_allowed(raw)


def _transform_ira_basis(raw):
    """Form 8606 line 14 basis remaining → next-year line 2. Non-negative; 0 if absent."""
    return max(_amount(raw), 0)


def _transform_federal_applied_payment(raw):
    """Form 1040 line 36 is never negative. abs() turned a malformed -500 into
    a $500 credit on next year's line 26."""
    try:
        valid = _is_amount(raw)
    except OverflowError:
        valid = False
    if not valid or raw < 0:
        raise RolloverError("Prior Form 1040 line 36 must be a finite nonnegative amount")
    return round(float(raw), 2)


TRANSFORMS = {
    "abs": _transform_abs,
    "federal_applied_payment": _transform_federal_applied_payment,
    "ftc_unused": _transform_ftc_unused,
    "ira_basis": _transform_ira_basis,
}

_CAPITAL_LOSS_LEGACY = "prior_year.capital_loss_carryforward"
_CAPITAL_LOSS_SPLIT = {"short_term": "prior_year.capital_loss_carryforward_short_term",
                       "long_term": "prior_year.capital_loss_carryforward_long_term"}


def _capital_loss_changes(prior: "PriorReturn", profile: dict, raw) -> list:
    """The carryforward category's capital-loss entries, per `_capital_loss_carryforward`.

    Two things the generic loop does not know. A joint-year carryforward is
    not the separate-year filer's: Reg. §1.1212-1(c) allocates it between the
    spouses by each one's own net loss, and a decedent's dies with them (Rev.
    Rul. 74-175), so an MFJ → anything transition turns every split write
    into an `ask`. And /tax-compute's STOP on a combined-only figure is armed
    only while both split fields are zero, so the combined branch asks to
    zero a non-zero split beside the bound it offers.
    """
    def change(json_path, prior_value, current_value, action, reason):
        return Change(category="carryforwards", json_path=json_path,
                      target_file="taxpayer_profile.json", prior_value=prior_value,
                      current_value=current_value, action_suggested=action, reason=reason)
    status = (prior.result.get("meta") or {}).get("filing_status") \
        or prior.profile.get("filing_status")
    # Fails CLOSED on a current status this module cannot read (the profile
    # template ships `null`): the joint figure is applied only to a joint return.
    left_joint = (_status_code(status) == "MFJ"
                  and _status_code(profile.get("filing_status")) != "MFJ")
    found = _capital_loss_carryforward(raw, status)
    out = []
    if "short_term" in found:
        for side, json_path in _CAPITAL_LOSS_SPLIT.items():
            prior_value = found[side]
            current_value = _get_path(profile, json_path, default=0)
            if not prior_value and not current_value:
                continue
            if current_value and current_value != prior_value:
                why = ("the archived return shows no carryforward remains"
                       if not prior_value else f"prior ({prior_value})")
                out.append(change(json_path, prior_value, current_value, "ask",
                                  f"Current value ({current_value}) differs from {why}"))
            elif left_joint:
                out.append(change(
                    json_path, prior_value, current_value, "ask",
                    "A joint-year carryforward is allocated between the spouses by "
                    "each one's own net loss (Reg. §1.1212-1(c)), and a decedent's "
                    "dies with them (Rev. Rul. 74-175) — confirm this filer's share"))
            else:
                out.append(change(json_path, prior_value, current_value, "apply",
                                  "Pulled from schedule_d.loss_carryforward_to_next_year"
                                  f".{side}"))
        legacy_current = _get_path(profile, _CAPITAL_LOSS_LEGACY, default=0)
        if legacy_current and (found["short_term"] or found["long_term"]):
            out.append(change(_CAPITAL_LOSS_LEGACY, 0, legacy_current, "apply",
                              "Legacy combined figure superseded by the short/long split"))
        elif legacy_current:
            out.append(change(_CAPITAL_LOSS_LEGACY, 0, legacy_current, "ask",
                              f"Current value ({legacy_current}) differs from the archived "
                              "return, which shows no carryforward remains"))
    elif "combined" in found:
        why = ("the archived worksheet block totals outside the bounds line 16 implies "
               "(a correct carryover is between the loss beyond the cap and the loss)"
               if found["unresolved"] == "contradiction"
               else "the archived Schedule D records one of its two nets and no line 16, so what "
               "carries forward is unknown"
               if found["unresolved"] == "one_net"
               else "the archived return predates the Capital Loss Carryover Worksheet block"
               if found["combined"] else
               "the archived return shows a loss inside the cap and no worksheet block; "
               "the worksheet uses less than the cap when taxable income is low, so a "
               "carryforward may remain")
        if found.get("cap_assumed"):
            why += ("; the prior filing status could not be read, so the $3,000 cap was "
                    "assumed — an MFS filer's bound is $1,500 higher")
        current_value = _get_path(profile, _CAPITAL_LOSS_LEGACY, default=0)
        # A bound of ZERO establishes nothing, so it must not be able to LAND.
        # `apply_changes` writes an `ask`'s prior_value once its category is
        # approved, and a zero there wrote "no carryforward remains" into the
        # profile on the strength of an archive saying the opposite — the
        # reason on this very change says a carryforward may remain — and the
        # split asks below zeroed a figure the filer may have keyed from the
        # paper worksheet. With nothing to write, the change carries the
        # profile's own value: the question still stands in the report, and
        # approving it changes nothing.
        landing = found["combined"] or current_value
        out.append(change(
            _CAPITAL_LOSS_LEGACY, landing, current_value, "ask",
            f"Combined lower bound only — {why}; resolve the short/long split from the "
            "prior return's Capital Loss Carryover Worksheet (lines 8 and 13) before "
            "/tax-compute, which cannot place a combined figure on Schedule D lines 6 and 14"))
        for side, json_path in _CAPITAL_LOSS_SPLIT.items():
            current_value = _get_path(profile, json_path, default=0)
            # Only a bound there IS can be run past: with no combined figure to
            # arm the STOP, zeroing the split would delete the one carryforward
            # in the workspace to protect a figure that is not there.
            if current_value and found["combined"]:
                out.append(change(
                    json_path, 0, current_value, "ask",
                    "The archive supports only a combined lower bound; a non-zero split "
                    "here would let /tax-compute run past its STOP on that figure"))
    return out


def _charitable_changes(prior, current, entry):
    from agents.lib.tax_computations.charitable import validate_charitable_ledger
    path = entry["target_path"]
    section = _get_path(prior.result, entry["source_path"], {}) or {}
    if not isinstance(section, dict):
        raise RolloverError("Archived charitable section must be an object")
    ledger = section.get("charitable_ledger")
    incoming = _get_path(prior.profile, path)
    existing = _get_path(current.profile, path)
    if ledger is None and not section.get("charitable_carryforward") and not incoming:
        return []  # An absent worksheet never retires an existing ledger.
    reason = "Verified charitable vintage ledger; preserve origin, category and jurisdiction"
    action = "apply"
    try:
        ledger = validate_charitable_ledger(ledger, prior.year, entry["jurisdiction"])
        if round(sum(r["remaining_amount"] for r in ledger["entries"]), 2) != section.get("charitable_carryforward"):
            raise ValueError("Archived charitable total differs from its vintage ledger")
        prior_status = _status_code((prior.result.get("meta") or {}).get("filing_status")
                                    or prior.profile.get("filing_status"))
        current_status = _status_code(current.profile.get("filing_status"))
        if prior_status is None or current_status is None or prior_status != current_status:
            raise ValueError("Changed filing status needs a reviewed ownership/allocation resolution")
    except ValueError as exc:
        action = "ask"
        reason = f"{exc}; resolve from prior worksheets before computation, never infer vintage from totals"
        ledger = {"as_of_year": prior.year, "verified": False, "reason": reason}
    if existing is not None and existing != ledger:
        action = "ask"
        reason += "; current ledger differs — confirm replacement"
    return [Change("carryforwards", path, "taxpayer_profile.json", ledger, existing, action, reason)]


def _ira_changes(prior: PriorReturn, current: CurrentState) -> list[Change]:
    """Keep individual line 14 balances; ambiguous legacy archives stay blocked."""
    from agents.lib.tax_computations.federal.ira_basis import (
        SCHEMA, STATUS_HELP, STATUSES, amount, validate_individual_8606,
    )
    section = prior.result.get("form_8606") or {}
    if not isinstance(section, dict):
        raise RolloverError("Archived Form 8606 must be an object")
    path = "prior_year.ira_basis_by_taxpayer"
    legacy_path = "prior_year.ira_basis"
    if not section:
        return []
    if section.get("schema") not in (None, SCHEMA):
        raise RolloverError("Unknown archived individual IRA worksheet schema")
    status = prior.profile.get("filing_status")
    if status not in STATUSES:
        raise RolloverError(f"Archived IRA basis needs a canonical filing status: {STATUS_HELP}")
    try:
        if section.get("schema") == SCHEMA:
            if section.get("tax_year") != prior.year:
                raise ValueError("Archived IRA basis year differs from the selected archive")
            validate_individual_8606(prior.result, prior.profile, archived=True)
            balances = {owner: worksheet["basis_remaining"]
                        for owner, worksheet in section["by_taxpayer"].items()}
        else:
            value = amount(section.get("basis_remaining", 0), "archived IRA basis")
            if not value:
                return []
            owner = section.get("person") or (prior.profile.get("prior_year") or {}).get("ira_basis_owner")
            if owner is None and status != "MFJ":
                owner = "primary"
            if owner == "spouse" and status != "MFJ":
                raise ValueError("Archived spouse IRA basis belongs on a separate return")
            if owner not in {"primary", "spouse"}:
                balances = None
            else:
                balances = {owner: value}
    except (ValueError, KeyError, TypeError) as exc:
        raise RolloverError(f"Archived individual IRA worksheet is invalid: {exc}") from exc
    reason = None
    if balances is None:
        reason = "Legacy joint Form 8606 has no confirmed individual owner"
    elif any(balances.values()):
        for owner, value in balances.items():
            if not value:
                continue
            if owner == "spouse" and current.profile.get("filing_status") != "MFJ":
                reason = "Spouse IRA basis needs reassignment to that individual's separate workspace"
            before, after = prior.profile.get(owner) or {}, current.profile.get(owner) or {}
            if any(before.get(k) and after.get(k) and before[k] != after[k]
                   for k in ("ssn_last4", "dob", "first_name", "last_name")):
                reason = "IRA owner identity changed; confirm each individual's carryforward"
    if reason:
        marker = {"status": "unresolved", "reason": reason,
                  "source_year": prior.year, "by_taxpayer": balances,
                  "legacy_basis": section.get("basis_remaining")}
        target = "prior_year.ira_basis_unresolved"
        return [Change("carryforwards", target, "taxpayer_profile.json", marker,
                       _get_path(current.profile, target), "apply",
                       reason + "; resolve ownership and remove this blocking marker")]
    # Preserve the old one-person scalar path only for legacy nonjoint archives.
    if section.get("schema") != SCHEMA and status != "MFJ":
        path, balances = legacy_path, next(iter(balances.values()))
    existing = _get_path(current.profile, path)
    action = "ask" if existing and existing != balances else "apply"
    if path != legacy_path and _get_path(current.profile, legacy_path, default=0):
        action = "ask"  # clear/migrate the old scalar explicitly, never add it
    return [Change("carryforwards", path, "taxpayer_profile.json", balances, existing,
                   action, "Independent Form 8606 line 14 balances; confirm any existing conflict")]


def _ca_applied_payment_changes(prior: PriorReturn, current: CurrentState, entry: dict) -> list[Change]:
    """A dated, jurisdiction-specific payment; never abs() a malformed credit."""
    def amount(value, where):
        try:
            valid = _is_amount(value)
        except OverflowError:
            valid = False
        if not valid or value < 0:
            raise RolloverError(f"{where} must be a finite nonnegative amount")
        return round(float(value), 2)

    source_path = _ca_source_path(prior.result, entry["source_path"])
    nr = source_path != entry["source_path"]
    form, forward_line, overpayment_line = ("540NR", 102, 101) if nr else ("540", 98, 97)
    raw = _get_path(prior.result, source_path)
    elected = _get_path(prior.profile, "flags.ca_applies_overpayment_forward")
    if elected is not None and not isinstance(elected, bool):
        raise RolloverError("Archived CA forward-election answer must be a boolean or an absent legacy answer")
    if raw is None:
        # An archive predating line_98 cannot confirm an opening credit typed
        # at setup; keep it, since the builder refuses it until ca_verified.
        # An archived yes, or an archived no beside a typed credit, conflicts.
        if elected is True or (elected is False and _get_path(current.profile, entry["target_path"], 0)):
            raise RolloverError(f"CA applied credit cannot be reconciled because prior Form{form} line{forward_line} is missing; resolve the source amount")
        return []
    raw = amount(raw, f"Prior CA Form{form} line{forward_line}")
    if isinstance(elected, bool) and elected != (raw > 0):
        raise RolloverError(f"Prior CA forward-election answer contradicts Form{form} line{forward_line}")
    result_year = _get_path(current.result, "meta.tax_year")
    profile_year = current.profile.get("tax_year")
    for value_year in (result_year, profile_year):
        if value_year is not None and (type(value_year) is not int or not 2000 <= value_year <= 2099):
            raise RolloverError("Current CA payment destination must identify a valid tax year")
    if result_year is not None and profile_year is not None and result_year != profile_year:
        raise RolloverError("Current result/profile tax years disagree; resolve before carrying a CA payment")
    target_year = result_year if result_year is not None else profile_year
    if type(prior.year) is not int or not 2000 <= prior.year <= 2099:
        raise RolloverError("CA applied payment source must identify a valid tax year")
    archived_year = _get_path(prior.result, "meta.tax_year")
    if archived_year is not None and (type(archived_year) is not int or archived_year != prior.year):
        raise RolloverError("Archived CA payment source tax year disagrees with the selected prior year")
    if type(target_year) is not int or not 2000 <= target_year <= 2099 or target_year != prior.year + 1:
        if raw:
            raise RolloverError(f"CA line{forward_line} applies only to the immediately following tax year")
        return []
    limit = _get_path(prior.result, _ca_source_path(prior.result, "california_540.line_97"))
    if source_path != entry["source_path"] and limit is None:
        raise RolloverError("prior Form540NR line102 requires its verified line101 overpayment")
    if limit is not None and raw > amount(limit, f"Prior CA Form{form} line{overpayment_line}"):
        raise RolloverError(f"Prior CA line{forward_line} cannot exceed its verified line{overpayment_line} overpayment")
    path = entry["target_path"]
    current_value = _get_path(current.profile, path, 0)
    current_value = amount(current_value, "Current CA opening applied payment")
    value = round(raw, 2)
    old_status = _status_code(_get_path(prior.result, _ca_source_path(prior.result, "california_540.ca_filing_status"))
                              or _get_path(prior.result, "meta.filing_status") or prior.profile.get("filing_status"))
    new_status = _status_code(current.profile.get("filing_status")
                              or _get_path(current.result, "meta.filing_status"))
    if value == current_value and (not value or (old_status == new_status and old_status is not None)):
        return []
    review = bool(current_value) or old_status is None or new_status is None or old_status != new_status
    reason = f"CA {source_path} becomes next year's opening estimated-payment credit; reconcile its ownership/allocation before claiming"
    if old_status != new_status or old_status is None or new_status is None:
        reason += "; filing status changed or is unknown, so never assume the full joint payment belongs to one filer"
    return [
        Change("carryforwards", path, entry["target_file"], value, current_value,
               "ask" if review else "apply", reason),
        Change("carryforwards", "estimated_payments.ca_verified", "taxpayer_profile.json", False,
               _get_path(current.profile, "estimated_payments.ca_verified"), "apply",
               "A changed CA opening credit invalidates the previous payment reconciliation"),
    ]


def _ca_source_path(result: dict, path: str) -> str:
    """Resolve archived CA carry sources through the selected form variant."""
    from agents.lib.tax_computations.state.registry import reviewed_form_years, selected_ca_return, ca_section_key
    try:
        form = selected_ca_return(result)
    except ValueError as exc:
        raise RolloverError(str(exc)) from None
    if form == "540NR":
        section = ca_section_key(form)
        nr = result.get(section)
        if (not isinstance(nr, dict) or type(nr.get("computed_tax_year")) is not int
                or nr["computed_tax_year"] not in reviewed_form_years(section)
                or nr["computed_tax_year"] != (result.get("meta") or {}).get("tax_year")
                or nr.get("allocation_review_current") is not True):
            raise RolloverError("selected prior Form540NR is missing its computed return")
        if path.startswith(ca_section_key() + "."):
            suffix = path.split(".", 1)[1]
            suffix = {"line_98": "line_102", "line_97": "line_101"}.get(suffix, suffix)
            return section + "." + suffix
    return path


def _form_8995_path(result: dict, path: str) -> str:
    """Form 8995's two carryforwards change line between years and on Form 8995-A;
    the name after the number does not."""
    section, _, key = path.partition(".")
    block = result.get(section)
    if section != "form_8995_qbi" or not isinstance(block, dict):
        return path
    name = key.split("_", 2)[2]
    held = [other for other in block if other.endswith("_" + name)]
    return f"{section}.{next((other for other in held if block[other]), held[0])}" if held else path


def _diff_carryforwards(prior: PriorReturn, current: CurrentState) -> list[Change]:
    out: list[Change] = []
    computed = not _never_computed(prior)  # the zeros of an empty template say nothing
    for key, entry in FIELD_MAP.items():
        if entry["category"] != "carryforwards":
            continue
        if entry.get("transform") == "ca_applied_payment":
            out.extend(_ca_applied_payment_changes(prior, current, entry))
            continue
        if entry.get("transform") == "charitable_ledger":
            out.extend(_charitable_changes(prior, current, entry))
            continue
        if entry.get("transform") == "ira_basis":
            out.extend(_ira_changes(prior, current))
            continue
        if entry.get("transform") == "ftc_unused":
            out.extend(_ftc_changes(prior, current, entry))
            continue
        source_path = _form_8995_path(prior.result, _ca_source_path(prior.result, entry["source_path"]))
        raw = _get_path(prior.result, source_path)
        if raw is None:
            if source_path != entry["source_path"]:
                raise RolloverError("prior Form540NR is missing a closing credit/payment workpaper; reconcile before rollover")
            if entry.get("transform") == "rental_carryforward" and _get_path(prior.result, "schedule_e_rentals.computed_tax_year") is not None:
                raise RolloverError("computed rental return has no closing carryforward; restore every property and asset balance")
            # Schema drift backward: missing source path
            continue
        if entry.get("transform") == "capital_loss_split":
            out.extend(_capital_loss_changes(prior, current.profile, raw))
            continue
        if entry.get("transform") == "ca_ptet_vintages":
            from agents.lib.tax_computations.state.ca_credits import validate_ca_ptet_carryovers
            try:
                raw = validate_ca_ptet_carryovers(raw, prior.year + 1)
            except ValueError as exc:
                raise RolloverError(str(exc)) from None
        if entry.get("transform") == "rental_carryforward":
            from agents.lib.tax_computations.federal.rentals import rental_carryforward_from_workpaper
            try:
                raw = rental_carryforward_from_workpaper(prior.result.get("schedule_e_rentals"), prior.year)
            except (ValueError, TypeError) as exc:
                raise RolloverError(str(exc)) from None
        transform = TRANSFORMS.get(entry.get("transform"))
        prior_value = transform(raw) if transform else raw
        target_doc = current.profile if entry["target_file"] == "taxpayer_profile.json" else current.result
        current_value = _get_path(target_doc, entry["target_path"], default=0)
        if current_value and computed and _is_amount(raw) and not raw:
            out.append(Change("carryforwards", entry["target_path"], entry["target_file"], prior_value, current_value, "ask",
                              f"Last year's return says 0 ({source_path}) and this year's file has a figure. Ask which one is right. "
                              "Nothing is written: correct this year's file by hand if the 0 is right", writes=False))
            continue
        if not prior_value and not (entry.get("transform") == "ca_ptet_vintages" and current_value):
            continue
        if current_value and current_value != prior_value:
            action = "ask"
            reason = f"Current value ({current_value}) differs from prior ({prior_value})"
        else:
            action = "apply"
            reason = f"Pulled from {source_path}"
        if entry.get("transform") == "rental_carryforward":
            old_status = _status_code(_get_path(prior.result, "meta.filing_status") or prior.profile.get("filing_status"))
            new_status = _status_code(current.profile.get("filing_status"))
            if old_status is None or new_status is None or old_status != new_status:
                action = "ask"
                reason = "Changed/unknown filing status requires reviewed ownership and spouse allocation of rental basis and suspended losses"
        if entry.get("transform") == "federal_applied_payment":
            # As for California's line 98: a joint credit applied forward may
            # belong to either spouse, and copying all of it to one separate
            # return over-states that return's line 26.
            old_status = _status_code(_get_path(prior.result, "meta.filing_status") or prior.profile.get("filing_status"))
            new_status = _status_code(current.profile.get("filing_status")
                                      or _get_path(current.result, "meta.filing_status"))
            if old_status is None or new_status is None or old_status != new_status:
                action = "ask"
                reason = ("Form 1040 line 36 opens next year's line 26; filing status changed or is unknown, "
                          "so never assume the full joint credit belongs to one filer")
        out.append(Change(
            category="carryforwards",
            json_path=entry["target_path"],
            target_file=entry["target_file"],
            prior_value=prior_value,
            current_value=current_value,
            action_suggested=action,
            reason=reason,
        ))
    return out


_FTC_NO_CARRYFORWARD = {
    None: "The prior return does not record its foreign tax method.",
    "simplified": "The simplified election year used and generated none.",
    "deduction": "A deduction year generated none and reduces each older carryover by the credit it would have used.",
    "not_claimed": "A year claiming no foreign tax generated none.",
}


def _ftc_changes(prior: PriorReturn, current: CurrentState, entry: dict) -> list[Change]:
    """Foreign tax carryovers into the new year, by category and origin year.

    A Form 1116 year passes on its verified Schedule B closing balances. Any
    other year, or a prior return without the workpaper, passes on its opening
    baskets less the origin years that expire. Every change is "ask". The
    legacy aggregate is offered only for review: paid less allowed from an
    archive with no method, which may be any of the four, or an older opening
    balance when no basket carries.
    """
    raw = prior.result.get("form_1116_ftc")
    section = raw if isinstance(raw, dict) else {}
    method = section.get("method")
    changes = _ftc_basket_changes(prior, current, section)
    if method == "form_1116":
        return changes
    target, target_file = entry["target_path"], entry["target_file"]
    current_value = _get_path(current.profile, target, default=0)
    legacy = _ftc_paid_less_allowed(section) if method is None else 0
    opening = 0 if changes else _amount(_get_path(prior.profile, target, 0))
    if legacy:
        changes.append(Change("carryforwards", target, target_file, legacy, current_value, "ask",
                              "The prior return does not record whether it filed Form 1116, took the simplified "
                              "election, deducted foreign tax or claimed none. Confirm the Form 1116 Schedule B "
                              "carryforward by category and origin year before using paid less allowed."))
    elif opening > 0:
        reason = _FTC_NO_CARRYFORWARD.get(method, "The prior foreign tax method is not one this toolkit records.")
        changes.append(Change("carryforwards", target, target_file, opening, current_value, "ask",
                              f"Review the surviving older foreign tax carryovers by origin year. {reason}"))
    return changes


def _ftc_basket_changes(prior: PriorReturn, current: CurrentState, section: dict) -> list[Change]:
    from agents.lib.tax_computations.federal.international import (
        CARRYOVER_PATH, carryover_baskets, verify_form_1116,
    )

    method = section.get("method")
    try:
        if method == "form_1116":
            rows = verify_form_1116(section, prior.result, prior.profile)
        else:
            existing = _get_path(prior.profile, CARRYOVER_PATH, [])
            if not existing:
                return []
            balances = carryover_baskets(existing, prior.year)
            rows = []
            for row in existing:
                # Ten years forward from the origin year: an origin before
                # prior.year - 9 had its last year on the prior return.
                amounts = {origin: amount for origin, amount in balances[row["basket"]].items()
                           if int(origin) >= prior.year - 9}
                if amounts:
                    rows.append({**row, "carryforward_by_origin_year": amounts})
    except (ValueError, TypeError, OverflowError) as exc:
        raise RolloverError(str(exc)) from None
    target = _get_path(current.profile, CARRYOVER_PATH, [])
    if not rows and not target:
        return []
    if current.profile.get("tax_year", prior.year + 1) != prior.year + 1:
        raise RolloverError("Reconcile Form 1116 carryovers for the intervening tax years.")
    reason = "Review Form 1116 Schedule B balances and ownership by category and origin year."
    action = "ask"
    if method != "form_1116":
        reason += " " + _FTC_NO_CARRYFORWARD.get(method, "The prior foreign tax method is not one this toolkit records.")
    if method not in ("form_1116", "simplified"):
        # Only the election year leaves them whole (Form 1116 instructions:
        # "Don't reduce the carryback or carryforward"). A deduction year or one
        # claiming neither still absorbs them up to its excess limitation, and an
        # archive with no method may have filed Form 1116 by hand.
        action = "skip"
        reason += (" Excess limitation absorbs these carryovers whether or not a credit was claimed "
                   "(Treas. Reg. §1.904-2(c)(3)(ii)): import the filed return's Schedule B with "
                   "prior_return rather than carrying these balances unreduced.")
    return [Change("carryforwards", CARRYOVER_PATH, "taxpayer_profile.json", rows, target, action, reason)]


def _diff_identity(prior: PriorReturn, current: CurrentState) -> list[Change]:
    out: list[Change] = []
    new_filing_status = current.profile.get("filing_status")
    spouse_ok_statuses = {"MFJ", "MFS", "QSS"}

    for key, entry in FIELD_MAP.items():
        if entry["category"] != "identity":
            continue
        raw = _get_path(prior.profile, entry["source_path"])
        target_doc = current.profile  # all identity targets live in profile
        current_value = _get_path(target_doc, entry["target_path"])
        transform = entry.get("transform")

        if transform == "spouse_conditional":
            if new_filing_status not in spouse_ok_statuses:
                if isinstance(raw, dict) and any(raw.values()):
                    out.append(Change(
                        category="identity",
                        json_path=entry["target_path"],
                        target_file=entry["target_file"],
                        prior_value=raw,
                        current_value=current_value,
                        action_suggested="skip",
                        reason=f"Spouse block dropped: new filing status {new_filing_status} does not permit spouse",
                    ))
                continue

        if transform == "filing_status_ask":
            # Filing status always surfaces as ask (never silently overwritten),
            # even when prior and current values match — confirm every year.
            if raw is not None:
                out.append(Change(
                    category="identity",
                    json_path=entry["target_path"],
                    target_file=entry["target_file"],
                    prior_value=raw,
                    current_value=current_value,
                    action_suggested="ask",
                    reason="Filing status changes affect the entire return — confirm",
                ))
            continue

        if raw is None:
            continue
        if current_value == raw:
            continue
        action = "ask" if (current_value not in (None, "", 0)) else "apply"
        out.append(Change(
            category="identity",
            json_path=entry["target_path"],
            target_file=entry["target_file"],
            prior_value=raw,
            current_value=current_value,
            action_suggested=action,
            reason=f"Pulled from prior profile.{entry['source_path']}",
        ))
    return out


def _age_at_end_of_year(dob_str: str, year: int) -> int:
    """Return age at Dec 31 of given year. Raises ValueError on malformed DOB."""
    dob = date.fromisoformat(dob_str)
    end = date(year, 12, 31)
    return end.year - dob.year - ((end.month, end.day) < (dob.month, dob.day))


_WHO = ("first_name", "last_name", "ssn_last4", "dob", "relationship")


def _same_dependent(a: dict, b: dict) -> bool:
    """One person in two lists. Twins share a date of birth, so a date alone counts only where a name is missing.
    A baby can have the first name of a grandparent, so a name alone counts only in the same relationship."""
    def fact(dep: dict, key: str) -> str:
        text = str(dep.get(key) or "").strip().casefold()
        return re.sub(r"\D", "", text)[-4:] if key == "ssn_last4" else text

    both = {key for key in ("first_name", "ssn_last4", "dob", "relationship") if fact(a, key) and fact(b, key)}
    same = {key for key in both if fact(a, key) == fact(b, key)}
    if (both - same) & {"dob", "ssn_last4"}:
        return False
    if "ssn_last4" in same or same >= {"first_name", "dob"}:
        return True
    return "first_name" in same and "relationship" not in both - same or "dob" in same and "first_name" not in both


def _keep_this_years(change: Change, place: int, listed: list[tuple[int, dict]], age: int | None, ctc_age: int) -> list[Change]:
    """Hold last year's dependent to the list that this year's interview already made.

    The interview comes before rollover, so that list is newer. Writing by position
    lost a new baby, counted the older child twice and undid this year's answers."""
    same = [(index, dep) for index, dep in listed if _same_dependent(change.prior_value, dep)]
    match = next((row for row in same if row[1].get("first_name")), same[0] if same else None)  # a named twin before a blank row
    if match is None:
        return [replace(change, json_path="dependents", action_suggested="ask", writes=False,
                        reason=f"Number {place} of last year's list is not in this year's, or is there under another name: ask if this person is "
                               f"still a dependent, and add the entry by hand if so. {change.reason}")]
    listed.remove(match)
    index, dep = match
    kept = replace(change, json_path=f"dependents[{index}]", current_value=dep)
    blanks = {key: change.prior_value[key] for key in _WHO if not dep.get(key) and change.prior_value.get(key)}
    out = [replace(kept, prior_value={**dep, **blanks}, action_suggested="apply",
                   reason=f"This year's answers stay; only {', '.join(blanks)} filled in")] if blanks else []
    if dep.get("ctc_eligible") is None or dep["ctc_eligible"] is True and age is not None and age >= ctc_age:
        out.append(replace(kept, action_suggested="ask", writes=False,
                           reason=f"This year's entry stays. Its answer about the child credit is open or does not fit the age: {change.reason}"))
    return out or [replace(kept, action_suggested="skip", reason=f"This year's answers stay. {change.reason}")]


def _diff_dependents(prior: PriorReturn, current: CurrentState, tax_law_new: dict) -> list[Change]:
    out: list[Change] = []
    prior_deps = prior.profile.get("dependents", []) or []
    rows = current.profile.get("dependents")
    listed = [(index, dep) for index, dep in enumerate(rows or []) if isinstance(dep, dict) and any(dep.get(key) for key in _WHO)]
    this_year = bool(listed) or rows == []  # an empty list says "nobody"; no list or the blank row of the template says nothing
    new_year = current.profile.get("tax_year") or _get_path(current.result, "meta.tax_year")
    ctc_age = tax_law_new.get("dependent_age_thresholds", {}).get("ctc_age", 17)
    qc_general = tax_law_new.get("dependent_age_thresholds", {}).get("qualifying_child_general", 19)
    qc_student = tax_law_new.get("dependent_age_thresholds", {}).get("qualifying_child_student", 24)

    for idx, dep in enumerate(prior_deps):
        if not isinstance(dep, dict) or not any(dep.get(key) for key in _WHO):
            continue
        dob = dep.get("dob")
        try:
            new_age = _age_at_end_of_year(dob, new_year)
        except (ValueError, TypeError):
            unread = Change(
                category="dependents",
                json_path="dependents",
                target_file="taxpayer_profile.json",
                prior_value=dep,
                current_value=None,
                action_suggested="ask",
                reason=f"Last year's entry has no date of birth that can be read ({dob!r}), so no age: enter this person by hand",
                writes=False,
            )
            out += _keep_this_years(unread, idx + 1, listed, None, ctc_age) if this_year else [unread]
            continue

        new_dep = dict(dep)
        # The age can end the credit and cannot give it: the child also needs a Social Security number, and only a person can say that.
        # Last year's no stays open, because a number can come later and the template's default is no.
        new_dep["ctc_eligible"] = False if new_age >= ctc_age else dep.get("ctc_eligible") is True or None
        new_dep.pop("ctc_ineligible_reason", None)  # last year's reason does not answer for this year
        warnings = []
        if new_age < ctc_age and dep.get("ctc_eligible") is not True:
            warnings.append(f"{new_age} at the end of the year, but last year's profile does not say that the child counts for the child credit: "
                            "ask if the child now has a Social Security number and meets the other rules of Schedule 8812")
        if dep.get("ctc_eligible") and not new_dep["ctc_eligible"]:
            warnings.append(
                f"turned {new_age} — no longer CTC-eligible (now qualifies for $500 "
                "Credit for Other Dependents if still a dependent)"
            )
        if new_age == qc_general:
            warnings.append(f"turned {new_age} — qualifying-child general age cutoff")
        if new_age == qc_student:
            warnings.append(f"turned {new_age} — qualifying-child student age cutoff")

        action = "ask" if warnings else "apply"
        reason = "; ".join(warnings) if warnings else f"Age tick {new_age} — no transitions"
        change = Change(
            category="dependents",
            json_path=f"dependents[{idx}]",
            target_file="taxpayer_profile.json",
            prior_value=new_dep,
            current_value=None,
            action_suggested=action,
            reason=reason,
        )
        out += _keep_this_years(change, idx + 1, listed, new_age, ctc_age) if this_year else [change]
    return out


def _expected_from_intake(ledger: list["LedgerRecord"], key: str, legacy: list[dict]) -> list[dict]:
    from agents.lib.tie_out import _has_expected_kind, _payer_tokens
    from agents.lib.tax_computations.federal.source_reconciliation import form_code

    label = "institution" if key == "foreign_accounts" else "name"
    legacy_tokens = [_payer_tokens(row[label]) for row in legacy]
    # Capital proceeds from a personal sale do not identify a brokerage.
    records = [record for record in ledger
               if record.skipped is None and _has_expected_kind(record, key)
               and not (key == "brokerages" and "1099K" in form_code(record.form_type))]
    payers = [_payer_tokens(record.payer) for record in records]
    covered: set[int] = set()
    entries = []
    for record, payer in zip(records, payers, strict=True):
        account = (record.source_form or {}).get("account_last4")
        matches = [
            index for index, (row, tokens) in enumerate(zip(legacy, legacy_tokens, strict=True))
            if payer and tokens and (payer <= tokens or tokens <= payer)
            and row.get("person") in (None, record.person)
            and row.get("account_last4") in (None, account)
        ]
        entry = dict(legacy[matches[0]]) if matches else {}
        entry[label] = record.payer
        # Owner and account tell apart forms from one payer; on a lone form a
        # "joint" default, or a last four next year's form omits, became an
        # exact match that the same payer's form then failed.
        if sum(1 for other in payers if payer and other and (payer <= other or other <= payer)) > 1:
            if record.person in ("primary", "spouse"):
                entry["person"] = record.person
            if account is not None:
                entry["account_last4"] = account
        entries.append(entry)
        covered.update(matches)
    return entries + [row for index, row in enumerate(legacy) if index not in covered]


def _diff_expected_sources(prior: PriorReturn, current: CurrentState) -> list[Change]:
    pr = prior.result
    w2_employers = []
    w2 = pr.get("w2_summary") or {}
    if w2.get("employer"):
        w2_employers.append({"name": w2["employer"], "ein": w2.get("employer_ein", "")})

    interest_payers = [
        {"name": item["payer"], "country_code": item.get("country", "US")}
        for item in (pr.get("interest_detail", {}).get("items") or [])
        if item.get("payer")
    ]
    dividend_payers = [
        {"name": item["payer"]}
        for item in (pr.get("dividend_detail", {}).get("items") or [])
        if item.get("payer")
    ]
    # Foreign accounts: dedup by (institution, country_code, account_last4)
    seen: set[tuple] = set()
    foreign_accounts = []
    for src in ("form_8938_fatca", "fbar_fincen_114"):
        for acc in (pr.get(src, {}).get("accounts") or []):
            key = (acc.get("institution"), acc.get("country_code"), acc.get("account_last4"))
            if all(k is not None for k in key) and key not in seen:
                seen.add(key)
                foreign_accounts.append({
                    "institution": acc["institution"],
                    "country_code": acc["country_code"],
                    "account_last4": acc["account_last4"],
                })

    rows = [
        ("w2_employers", w2_employers),
        ("interest_payers", interest_payers),
        ("dividend_payers", dividend_payers),
        ("brokerages", []),
        ("foreign_accounts", foreign_accounts),
    ]
    out: list[Change] = []
    if prior.ledger_unreadable:
        out.append(Change(
            category="expected_sources", json_path="expected_sources",
            target_file="taxpayer_profile.json", prior_value=None,
            current_value=_get_path(current.profile, "expected_sources", default=None),
            action_suggested="ask",
            reason=("The archived parse_ledger.json could not be read, so expected forms come from "
                    "the prior payer lists alone. Ask whether any payer sent more than one form "
                    "(two accounts, or one per spouse) and list each one."),
            writes=False,
        ))
    for key, legacy in rows:
        value = _expected_from_intake(prior.ledger, key, legacy) if prior.ledger else legacy
        if not value:
            continue
        path = f"expected_sources.{key}"
        current_value = _get_path(current.profile, path, default=[])
        action = "ask" if current_value else "apply"
        out.append(Change(
            category="expected_sources",
            json_path=path,
            target_file="taxpayer_profile.json",
            prior_value=value,
            current_value=current_value,
            action_suggested=action,
            reason=("Derived from archived intake and prior payer/account lists" if prior.ledger
                    else "Derived from prior result.json payer/account lists"),
        ))
    return out


# Per-year event fields on a foreign-holding entry — TRUE only for the tax year
# the distribution/sale happened. They MUST be re-collected from this year's
# documents each year, never carried forward (a stale prior-year sale would
# silently re-assert a §1291 event that didn't occur this year).
_FOREIGN_HOLDING_EVENT_FIELDS = {
    "event_date": None,
    "distribution_date": None,
    "disposition_date": None,
    "received_distribution": False,
    "disposed": False,
    "disposition_gain_usd": None,
    "position_fully_closed": None,
}


def _roll_foreign_holdings_forward(prior_holdings: Any, prior_year: int) -> list:
    """Carry each prior-year foreign holding into the new year so the §1291 base
    history is not lost (Form 8621 needs the full zero-inclusive distribution
    history and the correct holding-period length every year the fund is held).

    Preserves the STATIC per-fund facts (kind, fund_domicile, custody, currency,
    acquisition_date, pfic_election, …) and the accumulated ``distributions_by_year``
    cumulative history; INCREMENTS ``preceding_holding_years`` by one (the tax year
    just completed becomes a preceding year); and RESETS the per-year event fields
    (event_date / received_distribution / disposed / disposition_gain_usd) so this
    year's distribution/sale is re-collected from documents rather than inherited.
    The carried entry surfaces as an ``ask`` — the preparer confirms the fund is
    still held and folds this year's distribution total into distributions_by_year.
    """
    if not isinstance(prior_holdings, list):
        return []
    rolled: list = []
    for h in prior_holdings:
        if not isinstance(h, dict):
            continue
        # A fund whose position was FULLY closed in the prior year is gone — do NOT
        # carry it forward (resetting `disposed` to False would resurrect a sold
        # fund with stale history; Codex round 9). But a PARTIAL disposition still
        # sets `disposed: true` while shares (and their base history) remain —
        # dropping it would silently lose that history and omit future distributions
        # (Codex round 18). So drop ONLY on an EXPLICIT full close; a partial or an
        # UNKNOWN (`position_fully_closed` absent) disposition is carried forward
        # (fail-safe against understatement — the preparer confirms via the `ask`).
        if h.get("disposed") is True and h.get("position_fully_closed") is True:
            continue
        nh = copy.deepcopy(h)
        phy = nh.get("preceding_holding_years")
        if isinstance(phy, int) and not isinstance(phy, bool) and phy >= 0:
            nh["preceding_holding_years"] = phy + 1
        # The fund was held THROUGH `prior_year`; that year is now a preceding
        # base-period year. If it had NO distribution, distributions_by_year lacks
        # an entry for it — so when the fund later distributes,
        # compute_pfic_excess_distribution sees a short zero-inclusive history and
        # marks the result INCOMPLETE, permanently blocking the return (Codex round
        # 22). Add an explicit `{prior_year: 0}` when absent — INCLUDING when the
        # mapping itself is missing (a fund with no prior distributions can validly
        # have no `distributions_by_year` at all; initialize it, Codex round 31).
        dby = nh.get("distributions_by_year")
        if not isinstance(dby, dict):
            dby = {}
            nh["distributions_by_year"] = dby
        if str(prior_year) not in dby and prior_year not in dby:
            dby[str(prior_year)] = 0
        for field_name, reset_value in _FOREIGN_HOLDING_EVENT_FIELDS.items():
            if field_name in nh:
                nh[field_name] = reset_value
        rolled.append(nh)
    return rolled


def _diff_foreign_holdings(prior: PriorReturn, current: CurrentState) -> list[Change]:
    """Carry foreign-holdings (PFIC / §988) per-fund history forward. Surfaces as a
    single ``ask`` change over ``foreign_holdings_detail.holdings`` — the preparer
    must confirm each fund is still held and add this year's events before compute."""
    prior_holdings = _get_path(prior.profile, "foreign_holdings_detail.holdings")
    rolled = _roll_foreign_holdings_forward(prior_holdings, prior.year)
    if not rolled:
        return []
    current_value = _get_path(current.profile, "foreign_holdings_detail.holdings", default=[])
    # If the current profile already carries holdings (the preparer re-entered
    # them), never silently overwrite — surface for confirmation.
    return [Change(
        category="foreign_holdings",
        json_path="foreign_holdings_detail.holdings",
        target_file="taxpayer_profile.json",
        prior_value=rolled,
        current_value=current_value,
        action_suggested="ask",
        reason=("Prior-year foreign holdings carried forward (preceding_holding_years "
                "incremented, per-year distribution/sale events reset). Confirm each "
                "fund is still held and add THIS year's distribution total to "
                "distributions_by_year before /tax-compute runs §1291."),
    )]


def _never_computed(prior: PriorReturn) -> list[Change]:
    """A question when the archived return is the empty template: it was checked and filed with other software."""
    form = prior.result.get("form_1040")
    if not isinstance(form, dict) or "line_11_agi" not in form or any(
            isinstance(value, (int, float)) and not isinstance(value, bool) and value for value in form.values()):
        return []
    return [Change(
        category="carryforwards", json_path="carryforwards", target_file="taxpayer_profile.json", prior_value=None, current_value=None,
        action_suggested="ask",
        reason=(f"The archived {prior.year} return was never computed here, so no unused loss or credit can come from it. Take each one from "
                "the return that was filed: capital losses, state capital losses, charitable gifts, IRA basis on Form 8606, "
                "minimum tax credits, and a refund applied to the next year."), writes=False)]


def compute_diff(
    prior: PriorReturn,
    current: CurrentState,
    categories: set[str],
    tax_law_new: dict,
) -> dict[str, list[Change]]:
    out: dict[str, list[Change]] = {}
    if prior.result.get("meta", {}).get("source") == "imported_prior_return" or "prior_return_import" in prior.result:
        from agents.lib.prior_return import ImportError, imported_changes, imported_identity_changes, validate_reviewed
        try:
            validate_reviewed(prior.result, prior.profile)
            if "carryforwards" in categories:
                out["carryforwards"] = imported_changes(prior, current)
            out.update({cat: changes for cat, changes in imported_identity_changes(prior, current).items() if cat in categories})
        except (ImportError, ValueError, TypeError, KeyError) as exc:
            raise RolloverError("Imported prior return must be reviewed and consistent before rollover") from exc
        # Imported identity/dependents are re-interviewed at setup: a masked
        # PDF is not an instruction to replace this year's reviewed identity.
        return out
    if "carryforwards" in categories:
        out["carryforwards"] = _never_computed(prior) + _diff_carryforwards(prior, current)
    if "identity" in categories:
        out["identity"] = _diff_identity(prior, current)
    if "dependents" in categories:
        out["dependents"] = _diff_dependents(prior, current, tax_law_new)
    if "expected_sources" in categories:
        out["expected_sources"] = _diff_expected_sources(prior, current)
    if "foreign_holdings" in categories:
        out["foreign_holdings"] = _diff_foreign_holdings(prior, current)
    return out


# --- apply_changes -----------------------------------------------------------

@dataclass
class WritePaths:
    result: Path
    profile: Path


@dataclass
class ApplyReport:
    written: list[str] = field(default_factory=list)
    skipped_categories: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def apply_changes(
    changes: dict[str, list[Change]],
    category_decisions: dict[str, str],  # category -> "apply" | "skip"
    targets: WritePaths,
) -> ApplyReport:
    """Apply selected categories atomically. All-or-nothing across all selected categories."""
    report = ApplyReport()
    profile = _read_json(targets.profile)
    result = _read_json(targets.result)
    dirty: set = set()

    any_changes = False
    for category, change_list in changes.items():
        if category_decisions.get(category) != "apply":
            report.skipped_categories.append(category)
            continue
        for change in change_list:
            if not change.writes:
                report.warnings.append(f"{category}: still to answer: {change.reason}")
                continue
            if change.action_suggested == "skip":
                report.warnings.append(f"{category}: skipped {change.json_path} ({change.reason})")
                continue
            target_doc = profile if change.target_file == "taxpayer_profile.json" else result
            dirty.add(change.target_file)
            if change.json_path.startswith("dependents["):
                # Dependents list: append/replace by index
                idx = int(change.json_path[len("dependents["):-1])
                deps = target_doc.setdefault("dependents", [])
                while len(deps) <= idx:
                    deps.append({})
                deps[idx] = change.prior_value
            else:
                _set_path(target_doc, change.json_path, change.prior_value)
            report.written.append(f"{change.target_file}:{change.json_path}")
            any_changes = True

    if not any_changes:
        return report

    # ONE WRITER, including for the two-file case. This was the last hand-rolled
    # temp-then-rename in the engine, kept out of V10's first half because the
    # single-file helper could not express a transaction. `secure_fs.atomic_paths`
    # is the shape that can, and moving here fixed three things the local copy
    # had: a FIXED scratch name, so two applies running at once wrote the same
    # file and one published the other's bytes; a rollback via `write_bytes`,
    # which can half-succeed; and a handler that read the target back to decide
    # whether to restore, so a read that itself failed escaped the handler.
    #
    # ONLY THE DOCUMENTS THAT CHANGED ARE PUBLISHED, and that is not a
    # micro-optimisation. Every `FIELD_MAP` entry targets the profile today, so
    # the old code re-serialised `result.json` and republished it unchanged in
    # intent but CHANGED IN BYTES — which moves its digest, and V8's receipt
    # binds the tie-out gate's verdict to exactly that digest. A rollover run
    # after a compute therefore invalidated the receipt and blocked
    # `--filing-package`, for a file it had not edited.
    #
    # It also collapses the residual. `atomic_paths` cannot close the window a
    # CRASH between two renames leaves open; publishing one file means there is
    # no window, and one file is what every call in the toolkit makes today. The
    # transaction stays for the day a `result.json` target lands in `FIELD_MAP`.
    to_write = [(targets.profile, profile)] if "taxpayer_profile.json" in dirty else []
    if "result.json" in dirty:
        to_write.append((targets.result, result))
    try:
        with atomic_paths(*[path for path, _ in to_write]) as temps:
            for temp, (_, document) in zip(temps, to_write):
                temp.write_text(json.dumps(document, indent=2), encoding="utf-8")
    except HalfApplied as e:
        raise RolloverError(
            f"Write failed and the rollback did not complete — the workspace is "
            f"HALF APPLIED and must not be trusted: {redact(e)}") from e
    except PublishedButNotSecured as e:
        raise RolloverError(
            f"Changes WERE applied, but a file could not be restricted to the "
            f"owner: {redact(e)}") from e
    except OSError as e:
        raise RolloverError(
            f"Atomic write failed, no changes applied: {redact(e)}") from e

    return report


# --- CLI entry point ----------------------------------------------------------

def _load_current_state(workspace: Path, year: int) -> CurrentState:
    result = _read_json(workspace / "result.json")
    profile = _read_json(workspace / "taxpayer_profile.json")
    for name, held in (("result.json", _get_path(result, "meta.tax_year")), ("taxpayer_profile.json", profile.get("tax_year"))):
        if held is not None and held != year:
            raise RolloverError(f"{name} is for {year_or_shape(held)}, not TY{year}. Last year's figures go into the file of the year after it only.")
    tax_law_path = workspace / f"tax_law_{year}.json"
    tax_law = _read_json(tax_law_path) if tax_law_path.exists() else {}
    return CurrentState(result=result, profile=profile, tax_law=tax_law)


def _validate_subpath(candidate: Path, workspace: Path) -> Path:
    """Ensure candidate is under workspace (no path traversal)."""
    candidate = candidate.resolve()
    workspace = workspace.resolve()
    try:
        candidate.relative_to(workspace)
    except ValueError:
        raise RolloverError(
            f"Path {redact(candidate)} is outside workspace "
            f"{redact(workspace)}")
    return candidate


def _validate_year_arg(value: str) -> int:
    try:
        year = int(value)
    except ValueError:
        raise RolloverError(
            f"Year must be a 4-digit integer, got {redact(repr(value))}")
    if not (2000 <= year <= 2099):
        raise RolloverError(f"Year {year} out of range (2000-2099)")
    return year


ROLLOVER_CATEGORIES = frozenset({
    "carryforwards",
    "identity",
    "dependents",
    "expected_sources",
    "foreign_holdings",
})


def _parse_categories(value: str) -> set[str]:
    """Normalize the CLI list and reject tokens the diff engine would ignore."""
    categories = [category.strip() for category in value.split(",")]
    if not categories or any(not category for category in categories):
        raise RolloverError("Categories must be a non-empty comma-separated list")
    unknown = sorted(set(categories) - ROLLOVER_CATEGORIES)
    if unknown:
        raise RolloverError(
            "Unknown rollover categories: " + ", ".join(unknown)
        )
    return set(categories)


def _change_to_dict(c: Change) -> dict:
    return {
        "category": c.category,
        "json_path": c.json_path,
        "target_file": c.target_file,
        "prior_value": c.prior_value,
        "current_value": c.current_value,
        "action_suggested": c.action_suggested,
        "writes": c.writes,
        "reason": c.reason,
    }


def _main(argv: list[str]) -> int:
    # IMPORTED HERE, not at module scope: `workspace` imports `_validate_subpath`
    # from this module, so a top-level import back would be a cycle. The CLI is
    # the only part of this file that needs it, which is what makes the local
    # import the honest shape rather than a workaround.
    from agents.lib.workspace import (
        WorkspaceError,
        add_workspace_argument,
        resolve_under_workspace,
        hold_workspace,
    resolve_workspace,
    )

    import argparse
    parser = argparse.ArgumentParser(prog="agents.lib.rollover")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("diff", "apply"):
        p = sub.add_parser(cmd)
        p.add_argument("--from", dest="src", required=True)
        add_workspace_argument(p, "--to", dest="dst")
        p.add_argument("--year", required=True)
        if cmd == "diff":
            p.add_argument("--json", action="store_true")
            p.add_argument("--categories", default="carryforwards,identity,dependents,expected_sources,foreign_holdings")
        else:
            p.add_argument("--categories", required=True)
    args = parser.parse_args(argv)

    try:
        year = _validate_year_arg(args.year)
        categories = _parse_categories(args.categories)
        # `--to` IS the workspace under an older name, kept as an alias so the
        # documented command still runs; `--from archive/2025` resolves under
        # it rather than under whatever directory the command was run from.
        workspace = resolve_workspace(args.dst).resolve()
        hold_workspace(workspace, "rollover")
        src = resolve_under_workspace(args.src, workspace)
        # CLI's --year is the NEW year; archive should contain prior return (year - 1)
        prior = load_prior(src, year - 1, allow_imported=True)
        # Inside the boundary: the workspace files go through the same
        # non-finite refusal as the archive, and it must print as one line.
        current = _load_current_state(workspace, year)
        diff = compute_diff(prior, current, categories=categories,
                            tax_law_new=current.tax_law)
    except (WorkspaceError, RolloverError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return 1

    if args.cmd == "diff":
        from agents.lib.tax_computations.federal.international import CARRYOVER_PATH

        private_ftc = {CARRYOVER_PATH, "prior_year.unused_ftc_carryforward"}
        if args.json:
            payload = {cat: [_change_to_dict(c) for c in changes] for cat, changes in diff.items()}
            for cat, records in payload.items():
                for record in records:
                    path = record["json_path"]
                    if path in private_ftc or cat in {"identity", "dependents"} and path.startswith("prior_year.imported_"):
                        record["prior_value"] = record["current_value"] = "Inspect the owner-only prior-return workpaper"
            print(json.dumps(payload, indent=2, default=str))
        else:
            for cat, changes in diff.items():
                print(f"\n## {cat}")
                for c in changes:
                    # The VALUES stay raw, and that is deliberate: this is
                    # the diff a user approves field by field, so it has to
                    # show what it is proposing, and redact() masks any run
                    # of nine or more digits — a legitimate nine-figure
                    # amount would print as [REDACTED]. Identity is stored
                    # masked already (ssn_last4 holds XXX-XX-1234, which
                    # §1 requires and which redact() leaves alone). The
                    # json_path is a path and is redacted.
                    if (c.json_path in private_ftc or cat in {"identity", "dependents"}
                            and c.json_path.startswith("prior_year.imported_")):
                        print(f"  [{c.action_suggested}] {redact(c.json_path)}: inspect the owner-only prior-return workpaper")
                        continue
                    print(f"  [{c.action_suggested}] {redact(c.json_path)}: "
                          f"{c.prior_value!r} (currently {c.current_value!r})"
                          f" — {c.reason}")
        return 0

    # apply
    decisions = {cat: "apply" for cat in categories}
    targets = WritePaths(result=workspace / "result.json", profile=workspace / "taxpayer_profile.json")
    try:
        report = apply_changes(diff, category_decisions=decisions, targets=targets)
    except (WorkspaceError, RolloverError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return 1
    print(f"Applied {len(report.written)} changes")
    for line in report.written:
        # Each line is "{target_file}:{json_path}" — a runtime path.
        print(f"  + {redact(line)}")
    for w in report.warnings:
        print(f"  ! {w}")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
