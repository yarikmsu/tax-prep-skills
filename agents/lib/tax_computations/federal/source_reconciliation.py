"""Reconcile information-return copies, corrections, and business receipts."""

from __future__ import annotations

import datetime
import math
import re
from collections import Counter, defaultdict
from collections.abc import Container, Iterable
from decimal import Decimal
from itertools import combinations
from typing import TYPE_CHECKING, NamedTuple

from agents.lib.irs_dates import holding_period
from agents.lib.secure_fs import redact
from agents.lib.tax_computations.federal.business_deductions import W2_DEFERRAL
from agents.lib.tax_computations.federal.misc_income import classify_misc_income, validate_misc_income

if TYPE_CHECKING:
    from agents.lib.tie_out import LedgerRecord

BOOK_GROSS = "self_employment_book_gross"
BUSINESS_GROSS = "self_employment_gross"
K_REPORTED_GROSS = "form_1099k_box_1a"
_K_ROUTES = (BUSINESS_GROSS, "personal_1099k", "capital_proceeds")
_BUSINESS_FORMS = {"1099NEC", "1099K"}
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:-]{1,96}")
_EMPLOYER_EIN = re.compile(r"[0-9]{2}-[0-9]{7}")


def form_code(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", name).upper().removeprefix("FORM")


def _clean_code(name: str) -> str:
    # "Corrected 1099-K" and "1099-K Corrected" are one form. Removing the word
    # only as a suffix left "CORRECTED1099K", which matched no business rule,
    # so one payment on a 1099-NEC and a corrected 1099-K counted twice.
    return form_code(name).replace("CORRECTED", "").removeprefix("FORM")


def _base_form(name: str) -> str:
    code = _clean_code(name)
    # Containment, as the 1099-DA rule reads it: "Substitute 1099-K" or
    # "PayPal 1099-K" matched no business rule as a prefix test. A NEC or MISC
    # name counts beside the number on either side ("MISC 1099") and nowhere
    # else: "Stripe Connect 1099-K" holds the letters NEC, and as a 1099-NEC
    # it skipped both 1099-K rules.
    if not _consolidated(code):
        for form in ("1099NEC", "1099K", "1099MISC"):
            if form in code or form != "1099K" and form[4:] + "1099" in code:
                return form
        named = _named_by_word(name)
        if named:
            return named
    return "W2" if code == "W2C" else code


# A bare "1099" names its form in a word elsewhere ("1099 Form NEC",
# "Miscellaneous Income 1099"), unless the number already carries another
# form's letters ("1099-B Miscellaneous", "1099-INT Seneca").
_FORM_NAME_WORDS = {"NEC": "1099NEC", "NONEMPLOYEE": "1099NEC", "MISC": "1099MISC", "MISCELLANEOUS": "1099MISC"}
# The other 1099 forms' letters: any other short word after the number
# ("Copy", "Tax", "2025") is not a form, and the label's NEC or MISC still counts.
_OTHER_1099_LETTERS = {"A", "B", "C", "CAP", "DA", "DIV", "G", "H", "INT", "K", "LS", "LTC", "OID", "PATR",
                       "Q", "QA", "R", "S", "SA", "SB"}


def _named_by_word(name: str) -> str | None:
    words = re.sub(r"[^A-Za-z0-9]", " ", name).upper().split()
    if "1099" not in words:
        return None
    after = words[words.index("1099") + 1:words.index("1099") + 2]
    if after and after[0] in _OTHER_1099_LETTERS:
        return None  # "1099-B", "1099-INT", "1099-DIV": the number's own letters
    found = {_FORM_NAME_WORDS[word] for word in words if word in _FORM_NAME_WORDS}
    return found.pop() if len(found) == 1 else None


def _marked_corrected(name: str) -> bool:
    """The form says it is a correction: W-2c, or a 1099 marked CORRECTED."""
    return "CORRECTED" in form_code(name) or _clean_code(name) == "W2C"


def _crypto_csv_copy(record: LedgerRecord, kept: LedgerRecord) -> bool:
    """A second download of an imported exchange CSV, byte for byte.

    Every crypto CSV record is a skip (its rows reach the return through the
    importer), so a copy's link could never name an active form, and the
    tie-out's digest check counted the copy as a second import.
    """
    return (form_code(record.form_type) == form_code(kept.form_type) == "CRYPTOCSV"
            and bool(record.source_sha256) and record.source_sha256 == kept.source_sha256
            and not (kept.source_form or {}).get("duplicate_of"))


def _information_return(form: str) -> bool:
    return form == "W2" or "1099" in form


def _consolidated(form: str) -> bool:
    return form == "1099" or "CONSOLIDATED" in form or "COMPOSITE" in form


def _related_forms(first: str, second: str) -> bool:
    """One form, or a consolidated 1099 beside a form it can contain."""
    return first == second or (("1099" in first and "1099" in second)
                               and (_consolidated(first) or _consolidated(second)))


def _related_payers(first: tuple[str, ...], second: tuple[str, ...]) -> bool:
    # "Example Fund" and "Example Fund Inc" are one issuer. Exact names kept
    # two downloads of one form apart, so both were counted.
    return bool(first and second) and (set(first) <= set(second) or set(second) <= set(first))


def _opaque_id(value: object) -> bool:
    return isinstance(value, str) and bool(_IDENTIFIER.fullmatch(value)) and redact(value) == value


def _form_words(form_type: str) -> list[str]:
    """The letters-and-digits runs of a form type, as the 1099-DA check reads one."""
    return re.findall(r"[0-9A-Z]+", form_type.upper())


def _marketplace_title(title: str) -> bool:
    words = _form_words(title)
    bare = any(word == "1095A" or word == "1095" and following not in ("B", "C")
               for word, following in zip(words, [*words[1:], ""]))
    california = bool({"3895", "FTB", "CALIFORNIA"} & set(words))
    return bare or "MARKETPLACESTATEMENT" in "".join(words) and not california


def _marketplace_form(form_type: str) -> bool:
    """A Form 1095-A by its recorded type. "Form1095-A" and "1095A2025" are joined
    words, which the title check does not split; in a file name they may be part
    of a longer number, so that reader has its own rule."""
    return "1095A" in "".join(_form_words(form_type)) or _marketplace_title(form_type)


def _account_shape(form_type: str) -> str:
    """A Marketplace policy number may end in letters; no other account here does."""
    return r"[0-9A-Z]{4}" if _marketplace_form(form_type) else r"[0-9]{4}"


def validate_form(value: object, skipped: bool, form_type: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict) or set(value) - {
        "included_boxes",
        "tax_year", "series_id", "account_last4", "corrected", "duplicate_of", "superseded_by", "included_in",
        "employer_ein",
    }:
        raise ValueError("source_form must use the filing year, series, employer, correction and disposition fields")
    if "tax_year" in value and (type(value["tax_year"]) is not int or not 2000 <= value["tax_year"] <= 2099):
        raise ValueError("source_form.tax_year must be a four-digit filing year")
    for field in ("series_id", "duplicate_of", "superseded_by", "included_in"):
        if field in value and not _opaque_id(value[field]):
            raise ValueError(f"source_form.{field} must be an opaque local identifier")
    if "corrected" in value and type(value["corrected"]) is not bool:
        raise ValueError("source_form.corrected must be true or false")
    if "account_last4" in value and (not isinstance(value["account_last4"], str)
                                    or not re.fullmatch(_account_shape(form_type), value["account_last4"])):
        raise ValueError("source_form.account_last4 must record only four account digits "
                         "(capital letters too on a Form 1095-A policy number)")
    if "employer_ein" in value and (not isinstance(value["employer_ein"], str)
                                    or not _EMPLOYER_EIN.fullmatch(value["employer_ein"])):
        raise ValueError("source_form.employer_ein must use the W-2 Box b format NN-NNNNNNN")
    links = {"duplicate_of", "superseded_by", "included_in"} & set(value)
    if len(links) > 1 or (links and not skipped):
        raise ValueError("a duplicate, superseded or included form must be a skip with one retained record")
    if "included_boxes" in value:
        boxes = value["included_boxes"]
        if ("included_in" not in links or _base_form(form_type) not in _BUSINESS_FORMS
                or not isinstance(boxes, dict) or not boxes or boxes.keys() - {BUSINESS_GROSS, K_REPORTED_GROSS}):
            raise ValueError("source_form.included_boxes must record business amounts on an included 1099-K or 1099-NEC")
        try:
            for amount in boxes.values():
                _cents(amount)
        except ValueError as exc:
            raise ValueError(f"source_form.included_boxes: {exc}") from None
    return value


def _cents(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("business receipts must be nonnegative finite amounts")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite or value < 0:
        raise ValueError("business receipts must be nonnegative finite amounts")
    cents = Decimal(str(value)) * 100
    if cents != cents.to_integral_value():
        raise ValueError("business receipts must be recorded to the cent")
    return int(cents)


def row_activity(record: LedgerRecord, row: dict) -> str | None:
    """The trade of one receipt or cost: its own where one document serves two trades."""
    return row.get("activity_id") or record.business_activity_id


def validate_book(rows: object, boxes: dict, person: str, skipped: bool) -> list[dict]:
    if rows is None and BOOK_GROSS not in boxes:
        return []
    from agents.lib.material_evidence import MaterialEvidenceError, _source_path

    if skipped or person not in {"primary", "spouse"} or not isinstance(rows, list) or not rows:
        raise ValueError("business receipts need a non-skipped book record and one taxpayer owner")
    if set(boxes) != {BOOK_GROSS}:
        raise ValueError("a business book record carries only its book gross category")
    required = {"payment_id", "amount", "reported_by"}
    for row in rows:
        if not isinstance(row, dict) or not required <= row.keys() <= required | {"evidence_file", "activity_id"}:
            raise ValueError("each book receipt needs payment_id, amount and reported_by")
        reporters = row["reported_by"]
        if (not _opaque_id(row["payment_id"]) or not _opaque_id(row.get("activity_id", "own"))
                or not isinstance(reporters, list)
                or not all(_opaque_id(doc_id) for doc_id in reporters)
                or len(set(reporters)) != len(reporters)):
            raise ValueError("book receipts require an opaque payment id and distinct source ids")
        if "evidence_file" in row:
            try:
                _source_path(row["evidence_file"])
            except MaterialEvidenceError:
                raise ValueError("business receipt evidence_file must be a safe workspace input") from None
    if sum(_cents(row["amount"]) for row in rows) != _cents(boxes[BOOK_GROSS]):
        raise ValueError("business-book receipt amounts must reconcile to the book gross")
    return rows


class SourceReview(NamedTuple):
    problems: tuple[str, ...]
    disclosures: tuple[str, ...]
    business_gross: float | None


def _payer_identity(name: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\W_]+", name.casefold()))


def _review_1099k(record: LedgerRecord, number: int,
                  personal_sources: dict[str, str] | None, *, own_form: bool = True) -> list[str]:
    boxes = dict(record.key_boxes)
    # Inside another statement, capital_proceeds is also its Form 1099-B
    # total, so it cannot show how much of Box 1a went to Schedule D.
    route_names = _K_ROUTES if own_form else (BUSINESS_GROSS, "personal_1099k")
    routes = {route: boxes[route] for route in route_names if route in boxes}
    reported = boxes.get(K_REPORTED_GROSS)
    if reported is None:
        return [f"Document #{number} needs verified Form 1099-K Box 1a in {K_REPORTED_GROSS}."]
    # Every dollar of Box 1a has a line (IRS, "What to do with Form 1099-K").
    # Routing only part of it dropped the rest from Schedule C unseen, and
    # leaving it unrouted needed less review than calling it personal.
    routed = round(sum(routes.values()), 2)
    if routed != round(reported, 2):
        if not own_form:
            return [f"Document #{number} routes ${routed:,.2f} of its ${reported:,.2f} Form 1099-K Box 1a "
                    "to business or personal receipts. Route all of it, or record a Form 1099-K with "
                    "capital receipts as its own document."]
        return [f"Document #{number} routes ${routed:,.2f} of its ${reported:,.2f} Form 1099-K Box 1a. "
                "Route all of it to business, personal or capital receipts."]
    if (personal_sources is not None and (routes.get("personal_1099k") or routes.get("capital_proceeds"))
            and (not record.source_sha256 or personal_sources.get(record.file) != record.source_sha256)):
        return [f"Document #{number} needs a reviewed input.1099k_personal_routing outcome "
                "bound to the form and parse ledger before treating its receipts as personal."]
    return []


def _included_business_amount(record: LedgerRecord, form: str) -> int:
    boxes = (record.source_form or {}).get("included_boxes", {})
    business = boxes.get(BUSINESS_GROSS)
    if form == "1099NEC":
        if boxes.keys() != {BUSINESS_GROSS}:
            raise ValueError(f"record Form 1099-NEC Box 1 (Box 1a from TY2026) in included_boxes.{BUSINESS_GROSS}")
    elif boxes.keys() != {BUSINESS_GROSS, K_REPORTED_GROSS} or business != boxes[K_REPORTED_GROSS]:
        raise ValueError("record Form 1099-K Box 1a in included_boxes and route the full amount to "
                         "business receipts for this link. Keep a mixed or nonbusiness Form 1099-K active "
                         "and route its amounts separately")
    return _cents(business)


def _included_misc_amounts(record: LedgerRecord, year: object) -> dict[str, int]:
    if record.misc_income is None:
        raise ValueError("record reviewed misc_income on the included Form 1099-MISC")
    source = validate_misc_income(record.misc_income, dict(record.key_boxes), skipped=True,
                                  included_in=(record.source_form or {}).get("included_in"))
    if year is not None and source["tax_year"] != year:
        raise ValueError("included Form 1099-MISC names a different filing year")
    return {category: _cents(amount) for category, amount in classify_misc_income(source).items()}


def _included_in_active(records: dict, record: LedgerRecord) -> bool:
    """A form reported inside an active consolidated statement.

    Its copy or its superseded original names it, never the statement: the
    statement's sum check would otherwise count one form's receipts twice.
    """
    target = records.get((record.source_form or {}).get("included_in"))
    return target is not None and target[1].skipped is None


def _own_1099k_section(record: LedgerRecord) -> bool:
    """A consolidated statement that reports a Form 1099-K's Box 1a itself.

    Only a consolidated one: a 1099-NEC carrying the box by mistake (its
    TY2026 Box 1a) read as a 1099-K and turned off the books gate beside a
    real one.
    """
    return _consolidated(_base_form(record.form_type)) and dict(record.key_boxes).get(K_REPORTED_GROSS, 0) > 0


def _review_forms(ledger: list[LedgerRecord], year: object,
                  personal_sources: dict[str, str] | None
                  ) -> tuple[list[str], list[str], set[tuple[str, str]]]:
    problems, disclosures = [], []
    records = {r.doc_id: (number, r) for number, r in enumerate(ledger, 1)}
    digests: dict[str, list[tuple[int, LedgerRecord]]] = defaultdict(list)
    active: list[tuple[int, LedgerRecord, str, tuple[str, ...]]] = []
    unlinked: list[tuple[int, LedgerRecord, str, tuple[str, ...]]] = []
    included_amounts: dict[str, list[tuple[int, str, dict[str, int], str]]] = defaultdict(list)
    for number, record in records.values():
        details = record.source_form or {}
        source_year = details.get("tax_year")
        serial = details.get("series_id")
        form = _base_form(record.form_type)
        payer = _payer_identity(record.payer)
        if record.source_sha256:
            digests[record.source_sha256].append((number, record))
        link = details.get("duplicate_of") or details.get("superseded_by") or details.get("included_in")
        if source_year is not None and year is not None and source_year != year:
            if record.skipped is not None and not link:
                # The tie-out looks for proof of that year (`unprinted_amounts`).
                disclosures.append(f"Document #{number} is left out as a form for {source_year}. Check that it is not for {year}.")
                continue
            problems.append(f"Document #{number} names a different filing year.")
        if record.skipped is None:
            # The box decides, not the label: a consolidated statement's
            # Form 1099-K section otherwise passed with Box 1a half routed.
            if form == "1099K" or K_REPORTED_GROSS in dict(record.key_boxes):
                problems.extend(_review_1099k(record, number, personal_sources, own_form=form == "1099K"))
            if _information_return(form):
                active.append((number, record, form, payer))
            elif "mortgage_interest" in dict(record.key_boxes):
                active.append((number, record, "1098", payer))  # Whatever its label says, a copy doubles the interest.
            continue
        copy_of, superseded_by = details.get("duplicate_of"), details.get("superseded_by")
        included_in = details.get("included_in")
        if not link:
            if form == "1099K":
                problems.append(f"Document #{number} is a skipped Form 1099-K. Record its disposition or route the form.")
            elif _information_return(form):
                unlinked.append((number, record, form, payer))
            continue
        retained = records.get(link)
        if copy_of and retained is not None and _crypto_csv_copy(record, retained[1]):
            continue
        if retained is None or (retained[1].skipped is not None and not (
                (copy_of or superseded_by) and _included_in_active(records, retained[1]))):
            problems.append(f"Document #{number} must name an active retained form.")
            continue
        kept_number, kept = retained
        kept_details = kept.source_form or {}
        kept_form = _base_form(kept.form_type)
        same_owner = record.person == kept.person and _related_payers(payer, _payer_identity(kept.payer))
        same_source = (record.person == kept.person and form == kept_form
                       and payer == _payer_identity(kept.payer))
        same_bytes = bool(record.source_sha256 and record.source_sha256 == kept.source_sha256)
        if copy_of and same_source and same_bytes:
            disclosures.append(f"Document #{number} was an exact copy of retained document #{kept_number}.")
        elif (superseded_by and same_source and not same_bytes and source_year is not None and source_year == year
              and source_year == kept_details.get("tax_year") and serial and serial == kept_details.get("series_id")
              and kept_details.get("corrected") is True and _marked_corrected(kept.form_type)
              and record.source_sha256 and kept.source_sha256):
            disclosures.append(f"Document #{kept_number} replaced superseded document #{number} for the same filer, year and statement.")
        elif (included_in and same_owner and "1099" in form and not _consolidated(form)
              and _consolidated(kept_form) and record.source_sha256 and kept.source_sha256):
            if form in _BUSINESS_FORMS or form == "1099MISC":
                try:
                    amounts = (_included_misc_amounts(record, year) if form == "1099MISC"
                               else {BUSINESS_GROSS: _included_business_amount(record, form)})
                except ValueError as exc:
                    problems.append(f"Document #{number} in consolidated document #{kept_number}: {exc}.")
                else:
                    included_amounts[kept.doc_id].append((number, form, amounts, record.source_sha256))
            else:
                disclosures.append(f"Document #{number} is reported within consolidated document #{kept_number}.")
        else:
            problems.append(f"Document #{number} has no matching evidence for its duplicate, superseded or included disposition.")
    for group in digests.values():
        counted = [(number, record) for number, record in group if record.skipped is None]
        if len(counted) > 1:
            numbers = ', '.join(str(number) for number, _ in counted)
            problems.append(f"Exact duplicate sources are both counted (documents {numbers}).")
        elif len(counted) == 1 and len(group) > 1:
            _, retained_record = counted[0]
            for number, record in group:
                if record.skipped and (record.source_form or {}).get("duplicate_of") != retained_record.doc_id:
                    problems.append(f"Document #{number} needs an exact-copy disposition linked to the retained form.")
    problems += _shared_statements(active)
    for number, record, form, payer in unlinked:
        # A skip reason alone dropped a real second W-2 or a standalone 1099-B
        # beside a consolidated form: name the record it duplicates, replaces
        # or sits inside, so the disposition is checked.
        if any(_related(record, form, payer, other, other_form, other_payer)
               for _, other, other_form, other_payer in active):
            problems.append(f"Document #{number} is skipped beside an active form from the same payer and "
                            "recipient. Record duplicate_of, superseded_by or included_in.")
    included_classes: set[tuple[str, str]] = set()
    for kept_id, included in included_amounts.items():
        kept_number, kept = records[kept_id]
        numbers = ", ".join(f"#{number}" for number, _, _, _ in included)
        # One download saved twice is one form: its receipts count once, and
        # copies that disagree cannot both be its reading.
        readings: dict[str, tuple[str, dict[str, int]]] = {}
        if any(readings.setdefault(digest, (form, amounts)) != (form, amounts)
               for _, form, amounts, digest in included):
            problems.append(f"Consolidated document #{kept_number}: copies of one included form "
                            f"in documents {numbers} record different amounts.")
            continue
        totals: dict[str, int] = defaultdict(int)
        misc_totals: dict[str, int] = defaultdict(int)
        for form, amounts in readings.values():
            for category, cents in amounts.items():
                totals[category] += cents
                if form == "1099MISC":
                    misc_totals[category] += cents
        kept_boxes = dict(kept.key_boxes)
        try:
            missing = []
            for category, total in totals.items():
                if category not in kept_boxes or _cents(kept_boxes[category]) < total:
                    missing.append(category)
        except ValueError as exc:
            problems.append(f"Consolidated document #{kept_number} {category}: {exc}.")
            continue
        if missing:
            for category in missing:
                description = "business receipts" if category == BUSINESS_GROSS else "amounts"
                problems.append(f"Consolidated document #{kept_number} needs {category} covering "
                                f"all included {description} from documents {numbers}. A copy or the "
                                "original of an included form names that form in duplicate_of or superseded_by.")
            continue
        if misc_totals:
            try:
                if kept.misc_income is None:
                    raise ValueError("record reviewed misc_income for the consolidated Form 1099-MISC section")
                source = validate_misc_income(kept.misc_income, kept_boxes)
                if year is not None and source["tax_year"] != year:
                    raise ValueError("the consolidated Form 1099-MISC section names a different filing year")
                own_misc = classify_misc_income(dict(source, other_business_gross=0, other_federal_withholding=0))
                if any(_cents(own_misc.get(category, 0)) < total for category, total in misc_totals.items()):
                    raise ValueError("the reviewed Form 1099-MISC section must cover the included MISC amounts")
            except ValueError as exc:
                problems.append(f"Consolidated document #{kept_number} for included documents {numbers}: {exc}.")
                continue
        classes = {form for form, amounts in readings.values() if form in _BUSINESS_FORMS and amounts.get(BUSINESS_GROSS)}
        # The statement's own Form 1099-K section shares its gross with the
        # included forms, so Box 1a matched with a 1099-NEC's receipts in it.
        if _own_1099k_section(kept):
            classes.add("1099K")
        if _BUSINESS_FORMS <= classes:
            problems.append(f"Consolidated document #{kept_number} includes both Forms 1099-NEC and 1099-K "
                            f"in documents {numbers}. Keep the business forms active separately to trace overlap.")
            continue
        included_classes.update((kept.person, form) for form in classes)
        for number, _, _, _ in included:
            disclosures.append(f"Document #{number} is reported within consolidated document #{kept_number}.")
    return problems, disclosures, included_classes


def _related(record, form, payer, other, other_form, other_payer) -> bool:
    # One mortgage paper names both borrowers: "joint" on one copy and "primary" on the other is still one paper.
    owners = {record.person, other.person}
    same_owner = len(owners) == 1 or form == other_form == "1098" and "joint" in owners
    return (same_owner and _related_forms(form, other_form)
            and _related_payers(payer, other_payer))


def _shared_statements(active: list) -> list[str]:
    """Active forms that may be one statement need distinct reviewed identities.

    Different bytes do not make different statements: a W-2 downloaded twice,
    a PDF and its CSV export, a form and its correction. Equal amounts do not
    make one statement either. Only a reviewed `series_id` on each tells them
    apart, so every related group of two or more needs one per record."""
    groups = list(range(len(active)))

    def root(index: int) -> int:
        while groups[index] != index:
            index = groups[index]
        return index

    for i, (_, first, first_form, first_payer) in enumerate(active):
        for j in range(i + 1, len(active)):
            _, second, second_form, second_payer = active[j]
            if _related(first, first_form, first_payer, second, second_form, second_payer):
                groups[root(j)] = root(i)
    members: dict[int, list[tuple[int, LedgerRecord]]] = defaultdict(list)
    for index, (number, record, _, _) in enumerate(active):
        members[root(index)].append((number, record))
    problems = []
    for group in members.values():
        if len(group) < 2:
            continue
        serials = [(record.source_form or {}).get("series_id") for _, record in group]
        if None in serials or len(set(serials)) != len(serials):
            numbers = ", ".join(str(number) for number, _ in sorted(group, key=lambda item: item[0]))
            problems.append(f"Documents {numbers} share a payer, recipient and form. Record a distinct reviewed "
                            "series_id on each, or a disposition for the copy.")
    return problems


def _book_total(ledger: list[LedgerRecord], year: object,
                overlap_sources: dict[str, str],
                included_classes: set[tuple[str, str]]) -> tuple[float | None, int, int]:
    reported = {r.doc_id: r for r in ledger if r.skipped is None and BUSINESS_GROSS in dict(r.key_boxes)}
    # Only forms sent to one recipient can report one payment twice. Pooling
    # the household asked a couple with one form each for a book that the
    # one-owner rule below then refused.
    classes: dict[str, set[str]] = defaultdict(set)
    for person, form in included_classes:
        classes[person].add(form)
    for r in reported.values():
        if dict(r.key_boxes)[BUSINESS_GROSS] > 0:
            classes[r.person].add("1099K" if _own_1099k_section(r) else _base_form(r.form_type))
    # A form recorded for both spouses may report a payment either one's form
    # reports too.
    joint = classes.pop("joint", set())
    books = [r for r in ledger if r.business_receipts]
    if not books:
        for forms in [*classes.values(), set()]:
            if _BUSINESS_FORMS <= forms:
                raise ValueError("Reconcile business Forms 1099-NEC and 1099-K to a receipt-level book "
                                 "before final export.")
            if _BUSINESS_FORMS <= forms | joint:
                # A book has one owner, so a joint record can never be on one.
                raise ValueError("A business Form 1099-NEC or 1099-K is recorded for both spouses. Record "
                                 "its recipient, then reconcile that recipient's Forms 1099-NEC and 1099-K "
                                 "to a receipt-level book before final export.")
        return None, 0, 0
    if type(year) is not int or any((r.source_form or {}).get("tax_year") != year for r in books):
        raise ValueError("business books must identify the covered tax year")
    if any(not book.source_sha256 for book in books):
        raise ValueError("re-parse the business books to bind their source evidence")
    seen: set[tuple] = set()
    totals: dict[str, int] = defaultdict(int)
    # The evidence is the processor's report or the client's remittance, never
    # a document the ledger already holds: a superseded copy of the 1099-K, or
    # the parser's own summary of it, vouched for the overlap it was to prove.
    reported_files = {r.file.casefold() for r in ledger}
    reported_files.update({"parse_ledger.json", "result.json", "taxpayer_profile.json", f"tax_law_{year}.json"})
    reported_digests = {None, *(r.source_sha256 for r in ledger)}
    gross, overlap_count, overlap_cents = 0, 0, 0
    for book in books:
        for row in book.business_receipts or []:
            payment_id, reporters = row["payment_id"], row["reported_by"]
            # Each owner's and trade's book counts its own payments.
            activity = row_activity(book, row)
            payment = (book.person, activity, payment_id)
            if payment in seen:
                raise ValueError("a business payment occurs more than once in the books")
            seen.add(payment)
            cents = _cents(row["amount"])
            gross += cents
            for doc_id in reporters:
                if doc_id not in reported or not reported[doc_id].source_sha256:
                    raise ValueError("a book receipt names an unbound or inactive business source")
                reporter = reported[doc_id]
                if reporter.person != book.person or reporter.business_activity_id not in (None, activity):
                    raise ValueError("A receipt and its reporting form must have the same owner and activity")
                totals[doc_id] += cents
            if len(reporters) > 1:
                evidence = row.get("evidence_file")
                if (not isinstance(evidence, str) or evidence.casefold() in reported_files
                        or evidence.casefold().startswith("summaries/")
                        or overlap_sources.get(evidence) in reported_digests):
                    raise ValueError("An overlapping business receipt needs a separate evidence_file "
                                     "bound to input.business_receipt_overlap and the current parse ledger.")
                if cents > 0:
                    overlap_count += 1
                    overlap_cents += cents
    for doc_id, record in reported.items():
        if totals[doc_id] != _cents(dict(record.key_boxes)[BUSINESS_GROSS]):
            raise ValueError("the books do not reconcile the full reported amount of each business form")
    return gross / 100, overlap_count, overlap_cents


def review(ledger: list[LedgerRecord], tax_year: object, *,
           personal_1099k_sources: dict[str, str] | None = None,
           overlap_sources: dict[str, str] | None = None) -> SourceReview:
    problems, disclosures, included_classes = _review_forms(ledger, tax_year, personal_1099k_sources)
    try:
        gross, count, cents = _book_total(ledger, tax_year, overlap_sources or {}, included_classes)
    except ValueError as exc:
        problems.append(str(exc))
        return SourceReview(tuple(problems), tuple(disclosures), None)
    if count:
        unit = "receipt" if count == 1 else "receipts"
        disclosures.append("Payments reported on overlapping business forms were counted once "
                           f"from the reviewed books ({count} {unit}, ${cents / 100:,.2f}).")
    return SourceReview(tuple(problems), tuple(disclosures), gross)


# Two boxes of a W-2 that have a limit: pay put into a retirement plan (box 12) and care money (box 10). Two employers do not see
# each other. Each keeps its own W-2 under the yearly limit, and the return owes tax on what is above the limit of the person or the couple.
CARE_MONEY = "dependent_care_benefits"
W2_ROTH_DEFERRAL, W2_403B_DEFERRAL = "w2_roth_deferrals", "w2_403b_deferrals"  # parts of W2_DEFERRAL
_TOLERANCE = 1.0  # a form in whole dollars beside papers in cents
_FIFTEEN_YEARS = 3000.0  # section 402(g)(7)(A)(i), not indexed: the most that 15 years of service add to the 403(b) limit in one year


def _box_amount(value, name: str) -> float:
    if value is None:
        return 0.0
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be an amount of zero or more")
    return float(value)


def _limit(profile: dict, person: str, limits: dict, year: int) -> float:
    """The limit of one person over the plans of every job, IRC 402(g) with the catch-up of their age."""
    normal, birth = _box_amount(limits.get("elective_deferral"), "the deferral limit"), (profile.get(person) or {}).get("dob")
    try:
        age = year - int(str(birth)[:4])
    except ValueError:
        raise ValueError(f"{person}.dob in taxpayer_profile.json is needed: the limit of the pay put into 401(k) and 403(b) plans depends on it") from None
    key = "catch_up_60_63" if 60 <= age <= 63 and year >= 2025 else "catch_up_50_plus" if age >= 50 else ""
    if key and not limits.get(key):
        raise ValueError(f"fetch federal.retirement_401k.{key} with /tax-setup: the limit of a person of {age} years depends on it")
    return normal + (_box_amount(limits[key], key) if key else 0.0)


def deferral_stops(ledger, result: dict, profile: dict, tax_law: dict, year) -> list[str]:
    """Pay above the one limit of a person must be on line 1h."""
    form, limits = result.get("form_1040") or {}, (tax_law.get("federal") or {}).get("retirement_401k") or {}
    by_person: dict[str, list[float]] = {}
    roth: dict[str, float] = {}
    from_403b: dict[str, float] = {}
    for record in ledger:
        boxes = dict(record.key_boxes)
        apart = boxes.get(W2_ROTH_DEFERRAL, 0) + boxes.get(W2_403B_DEFERRAL, 0)
        if record.skipped is None and apart - boxes.get(W2_DEFERRAL, 0) > _TOLERANCE:
            return [f"{record.doc_id}: {W2_ROTH_DEFERRAL} and {W2_403B_DEFERRAL} are parts of {W2_DEFERRAL}, and they add up to more than it. Record all of that pay there, and "
                    f"a Roth 403(b) (code BB) only as {W2_ROTH_DEFERRAL}."]
        if record.skipped is None and (amount := boxes.get(W2_DEFERRAL)):
            by_person.setdefault(record.person, []).append(amount)
            # Roth money was taxed already, and only a 403(b) plan has the catch-up of 15 years. A Roth 403(b) counts as Roth money.
            roth[record.person] = roth.get(record.person, 0.0) + boxes.get(W2_ROTH_DEFERRAL, 0)
            from_403b[record.person] = from_403b.get(record.person, 0.0) + boxes.get(W2_403B_DEFERRAL, 0)
    try:
        shown = _box_amount(form.get("deferrals_above_limit_on_line_1h"), "deferrals_above_limit_on_line_1h")
        elsewhere = _box_amount(form.get("deferrals_above_limit_not_on_line_1h"), "deferrals_above_limit_not_on_line_1h")
        if len(by_person.get("joint", [])) > 1 or len(by_person) > 1 and "joint" in by_person:
            return ["Say whose W-2 each one is (`person`): the limit of the pay put into 401(k) and 403(b) plans belongs to one person."]
        if not limits.get("elective_deferral"):
            several = any(len(amounts) > 1 for amounts in by_person.values())
            return ["Fetch federal.retirement_401k with /tax-setup: one person put pay into the plans of two jobs, and both share one limit."] if several else []
        above = {}
        for person, amounts in by_person.items():
            total = round(sum(amounts), 2)
            if total > limits["elective_deferral"]:
                above[person] = round(total - _limit(profile, "primary" if person == "joint" else person, limits, year), 2)
        above = {person: amount for person, amount in above.items() if amount > 0}
        excess = round(sum(above.values()), 2)
        as_roth = round(sum(min(amount, roth[person]) for person, amount in above.items()), 2)
        most = round(sum(min(amount, roth[person] + min(from_403b[person], _FIFTEEN_YEARS)) for person, amount in above.items()), 2)
        taxable = round(sum(min(amount, sum(by_person[person]) - roth[person]) for person, amount in above.items()), 2)
        if shown - _box_amount(form.get("line_1h_other_earned_income"), "line 1h") > _TOLERANCE:
            return [f"form_1040.deferrals_above_limit_on_line_1h is a part of line 1h: {shown:,.2f} is more than the whole line."]
    except ValueError as exc:
        return [f"Pay above the 401(k) limit: {exc}."]
    if shown and shown + elsewhere - excess > _TOLERANCE:
        return [f"form_1040.deferrals_above_limit_on_line_1h taxes {shown:,.2f} of pay as above the 401(k) limit, and the W-2s show {excess:,.2f} above it. "
                "Correct the field and line 1h, or the person pays tax on income that they do not have."]
    if shown - taxable > _TOLERANCE:
        return [f"form_1040.deferrals_above_limit_on_line_1h taxes {shown:,.2f} of pay as above the 401(k) limit, and only {taxable:,.2f} of that pay was not taxed yet: "
                f"box 1 of the W-2s has the Roth money ({W2_ROTH_DEFERRAL}) already. Put the Roth part in form_1040.deferrals_above_limit_not_on_line_1h and take it off line 1h."]
    if elsewhere - most > _TOLERANCE:
        return [f"form_1040.deferrals_above_limit_not_on_line_1h keeps {elsewhere:,.2f} of pay above the 401(k) limit off line 1h, and the W-2s support {most:,.2f} "
                f"of that. Only Roth money (box 12 codes AA and BB, recorded as {W2_ROTH_DEFERRAL}) and the catch-up of 15 years of a 403(b) plan (code E, "
                f"recorded as {W2_403B_DEFERRAL}, at most {_FIFTEEN_YEARS:,.0f} a year) stay off line 1h. Record the codes, or put the rest on line 1h."]
    if elsewhere - as_roth > _TOLERANCE and not str(form.get("deferrals_403b_catch_up_source") or "").strip():
        return [f"form_1040.deferrals_above_limit_not_on_line_1h holds {elsewhere - as_roth:,.2f} as the catch-up of 15 years of a 403(b) plan. It is only for a person with 15 years "
                "at one school, hospital, church or similar employer whose plan allows it, and earlier years can have used it up. Work Publication 571, chapter 4, and name that "
                "worksheet in form_1040.deferrals_403b_catch_up_source. Without it, put the amount on line 1h."]
    if excess - shown - elsewhere <= _TOLERANCE:
        return []
    return [f"The W-2s of one person show {excess:,.2f} more pay put into 401(k) and 403(b) plans than the yearly limit allows, and the return has "
            f"{shown:,.2f} of it (form_1040.deferrals_above_limit_on_line_1h). The part above the limit is taxable this year, also when the plan pays it back by "
            "April 15: record it in that field, add it to line 1h, and tell the person to ask one plan to pay it back. For Roth money, or a 403(b) catch-up of 15 years, record that part in "
            f"form_1040.deferrals_above_limit_not_on_line_1h, and the codes of box 12 as {W2_ROTH_DEFERRAL} or {W2_403B_DEFERRAL}."]


def _care_is_claimed(profile: dict) -> bool:
    detail = profile.get("dependent_care_detail") or {}
    return bool((profile.get("flags") or {}).get("has_dependent_care") is True and detail.get("work_related_confirmed") is True
                and detail.get("qualifying_persons") and detail.get("qualified_expenses"))


def _old_inputs(inputs: dict, result: dict, profile: dict, year) -> list[str]:
    """The inputs of Form 2441 that the return or the profile no longer has. A loss as AGI is 0 there."""
    from agents.lib.tax_computations import _normalize_filing_status
    detail = profile.get("dependent_care_detail") or {}
    status = (result.get("meta") or {}).get("filing_status") or profile.get("filing_status")
    agi = (result.get("form_1040") or {}).get("line_11_agi")
    if isinstance(agi, (int, float)) and agi < 0:
        agi = 0
    now = {"agi": agi, "filing_status": _normalize_filing_status(status), "tax_year": year}
    inputs = {**inputs, "filing_status": _normalize_filing_status(inputs.get("filing_status"))}
    now |= {name: detail[name] for name in ("qualifying_persons", "qualified_expenses") if detail.get(name) is not None}

    def same(name: str, old, new) -> bool:
        amounts = name in ("agi", "qualified_expenses") and type(old) in (int, float) and type(new) in (int, float)
        return abs(old - new) <= _TOLERANCE if amounts else old == new
    return [name for name, value in now.items() if not same(name, inputs.get(name), value)]


def _tax_free_care_money(inputs: dict, year: int) -> float:
    """The most that Form 2441 lines 16 to 25 can keep out of income: the care paid, the pay of each spouse, the limit."""
    from agents.lib.tax_computations import _DCC_DEEMED_MONTHLY_MULTI, _DCC_DEEMED_MONTHLY_ONE, _normalize_filing_status, care_money_limit
    status = _normalize_filing_status(inputs["filing_status"])
    together = status == "MFJ" or status == "MFS" and not inputs.get("lived_apart_exception")
    if together and inputs.get("spouse_earned_income") is None:
        raise ValueError("spouse_earned_income is needed: line 19 limits the tax-free care money by the pay of the spouse, also on a separate return")
    # The form counts some pay for each month of a student or a disabled spouse. This is the most that it can count.
    monthly = _DCC_DEEMED_MONTHLY_ONE if inputs.get("qualifying_persons") == 1 else _DCC_DEEMED_MONTHLY_MULTI
    pay = [_box_amount(inputs.get(f"{who}_earned_income"), f"{who}_earned_income") + monthly * (inputs.get(f"{who}_student_disabled_months") or 0)
           for who in (("taxpayer", "spouse") if together else ("taxpayer",))]
    return min(care_money_limit(year) / (2 if together and status == "MFS" else 1), _box_amount(inputs.get("qualified_expenses"), "qualified_expenses"), *pay)


def _in_wages_already(ledger, section: dict, year: int) -> float:
    """The part of box 10 that line 12 leaves out: box 1 has it. The back of the W-2 says so for any amount above the plan limit of one employer.

    Without another word that is what one job shows above the limit of the year."""
    from agents.lib.tax_computations import care_money_limit
    boxes = [dict(record.key_boxes).get(CARE_MONEY, 0) for record in ledger if record.skipped is None]
    shown = round(sum(max(0.0, amount - care_money_limit(year)) for amount in boxes), 2) if any(boxes) else 0.0
    told = section.get("box_10_already_in_box_1")
    if told is None or abs(_box_amount(told, "box_10_already_in_box_1") - shown) <= _TOLERANCE:
        return shown
    if told > sum(boxes) or not str(section.get("box_10_already_in_box_1_source") or "").strip():
        raise ValueError(f"box_10_already_in_box_1 is {told:,.2f}, and the W-2s show {shown:,.2f} above the limit of one job. Say in box_10_already_in_box_1_source "
                         "where the employer says so, or leave the field null")
    return float(told)


def _signed(value, name: str) -> float:
    if value is None:
        return 0.0
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{name} must be an amount in dollars, with a minus for less")
    return float(value)


def _own_business(result: dict, person: str) -> tuple[float, float]:
    """The earned income of one person from their own business, less half of the self-employment tax: with and without `other_net_profit`.

    That field is a partner's share. For a minister it is the pay that box 1 has too."""
    rows = (result.get("schedule_c") or {}).get("activities") or []
    settled = ((result.get("schedule_se") or {}).get("by_owner") or {}).get(person) or {}
    own = (sum(_signed(row.get("line_31_net"), "Schedule C line 31") for row in rows if row.get("person") == person)
           - _signed(settled.get("line_13_deductible_half"), "Schedule SE line 13"))
    other = _signed(settled.get("other_net_profit"), "other_net_profit")
    return own + other, own + min(other, 0.0)


def _student_months(profile: dict, inputs: dict) -> dict[str, int]:
    """The months as a student or disabled that a sum by month in the form can hold. Only a joint return has them, and only one spouse for each month."""
    from agents.lib.tax_computations import _normalize_filing_status
    names = {who: f"{who}_student_disabled_months" for who in ("taxpayer", "spouse")}
    detail = profile.get("dependent_care_detail") or {}
    months = {who: detail.get(name) or 0 for who, name in names.items()}
    if any(type(count) is not int or not 0 <= count <= 12 for count in months.values()):
        raise ValueError("the months as a student or disabled in dependent_care_detail must be whole numbers from 0 to 12")
    if _normalize_filing_status(inputs["filing_status"]) != "MFJ":
        return dict.fromkeys(names, 0)
    return {who: 0 if inputs.get(name) else months[who] for who, name in names.items()}


def _months_problem(ledger, result: dict, profile: dict, inputs: dict, taxable: float) -> str:
    """Form 2441 worked with other months as a student or disabled than the profile has. A sum by month in the pay holds them too."""
    from agents.lib.tax_computations import _normalize_filing_status, compute_form_2441
    detail = profile.get("dependent_care_detail") or {}
    _student_months(profile, inputs)  # refuses months that are no number of months
    names = {who: f"{who}_student_disabled_months" for who in ("taxpayer", "spouse")}
    told, used = ({who: source.get(name) or 0 for who, name in names.items()} for source in (detail, inputs))
    for who, name in names.items():
        # One month counts for one spouse only, so with months of both the form can hold fewer.
        if used[who] > told[who] or 0 < used[who] < told[who] and not all(told.values()):
            return (f"Form 2441 counts {used[who]} months as a student or disabled for the {who}, and the profile has {told[who]} (dependent_care_detail.{name}). "
                    "Correct the one that is wrong and run compute_form_2441 again.")
    if _normalize_filing_status(inputs["filing_status"]) != "MFJ" or str((result.get("form_2441") or {}).get("student_months_pay_source") or "").strip():
        return ""
    alone = _with_pay_of_the_papers(ledger, result, {**profile, "dependent_care_detail": {**detail, **dict.fromkeys(names.values(), 0)}}, inputs)
    for who, name in names.items():
        pay = f"{who}_earned_income"
        months = min(told[who], 12 - sum(used.values()))
        if used[who] or months <= 0 or (inputs.get(pay) or 0) - (alone.get(pay) or 0) > _TOLERANCE:
            continue
        with_months = {**inputs, name: months}
        try:
            more = compute_form_2441(**with_months)["credit"] - compute_form_2441(**inputs)["credit"] > _TOLERANCE
        except ValueError:  # the credit depends on a sum by month
            more = True
        year = inputs["tax_year"]
        if more or taxable > _TOLERANCE and _tax_free_care_money(with_months, year) - _tax_free_care_money(inputs, year) > _TOLERANCE:
            return (f"The profile has {told[who]} months as a student or disabled for the {who} (dependent_care_detail.{name}), and Form 2441 was worked without them, which "
                    "can cost a part of the credit. Run compute_form_2441 again with the months, or with the sum by month that it asks for. If the pay of each of those months "
                    "was higher than the amount of the form, name the paper that shows it in form_2441.student_months_pay_source.")
    return ""


def _with_pay_of_the_papers(ledger, result: dict, profile: dict, inputs: dict) -> dict:
    """The inputs of Form 2441 with the pay that the papers can support, where they have another one. Lines 4, 5, 18 and 19."""
    from agents.lib.tax_computations import _DCC_DEEMED_MONTHLY_MULTI, _DCC_DEEMED_MONTHLY_ONE, _normalize_filing_status
    form, section, business = result.get("form_1040") or {}, result.get("form_2441") or {}, result.get("schedule_c") or {}
    joint = _normalize_filing_status(inputs["filing_status"]) == "MFJ"
    pay = {"primary": 0.0, "spouse": 0.0}
    for record in ledger:
        if record.skipped is None and (wages := dict(record.key_boxes).get("wages")):
            if joint and record.person not in pay:
                raise ValueError("say whose W-2 each one is (`person`): the credit is limited by the pay of the spouse who has less")
            pay[record.person if record.person in pay else "primary"] += wages
    # No field says whose these are, so either spouse can have them, and only once.
    unnamed = _signed(business.get("line_31_net"), "Schedule C line 31") - sum(
        _signed(row.get("line_31_net"), "Schedule C line 31") for row in business.get("activities") or [])
    shared = _box_amount(form.get("line_1h_other_earned_income"), "line 1h") + max(unnamed, 0.0)
    monthly = _DCC_DEEMED_MONTHLY_ONE if inputs.get("qualifying_persons") == 1 else _DCC_DEEMED_MONTHLY_MULTI
    months = _student_months(profile, inputs)
    left = monthly * (12 - (inputs.get("taxpayer_student_disabled_months") or 0) - (inputs.get("spouse_student_disabled_months") or 0))
    fixed = dict(inputs)
    for who, person in (("taxpayer", "primary"), ("spouse", "spouse"))[:2 if joint else 1]:
        change = _signed(section.get(f"{who}_pay_adjustment"), f"{who}_pay_adjustment")
        if change and not str(section.get("pay_adjustment_source") or "").strip():
            raise ValueError(f"{who}_pay_adjustment needs pay_adjustment_source: which paper shows it")
        most, least = (max(0.0, pay[person] + own + change) for own in _own_business(result, person))
        used = _box_amount(inputs.get(f"{who}_earned_income"), f"{who}_earned_income")
        deemed = min(monthly * months[who], max(left, 0.0), max(used - most, 0.0))
        extra = min(shared, max(used - most - deemed, 0.0))
        left, shared = left - deemed, shared - extra
        supported = min(max(used, least + min(unnamed, 0.0), 0.0), most + deemed + extra)
        if abs(supported - used) > _TOLERANCE:
            fixed[f"{who}_earned_income"] = round(supported, 2)
    return fixed


def care_stops(ledger, result: dict, profile: dict, year) -> list[str]:
    """Form 2441 worked again at the final income: its credit on Schedule 3 line 2, and its taxable benefits on line 1e."""
    from agents.lib.tax_computations import compute_form_2441
    form, section = result.get("form_1040") or {}, result.get("form_2441") or {}
    boxes = sum(dict(record.key_boxes).get(CARE_MONEY, 0) for record in ledger if record.skipped is None)
    try:
        credit = _box_amount(form.get("schedule_3_line_2_child_care_credit"), "Schedule 3 line 2")
        taxable = _box_amount(form.get("line_1e_taxable_dependent_care_benefits"), "line 1e")
        in_wages = _in_wages_already(ledger, section, year)
        received = round(boxes - in_wages + _box_amount(section.get("line_13_benefits_carried_in"), "line 13")
                         - _box_amount(section.get("line_14_benefits_forfeited_or_carried_on"), "line 14"), 2)
        told = _box_amount((profile.get("dependent_care_detail") or {}).get("employer_dcb"), "dependent_care_detail.employer_dcb")
        if told and not boxes:
            return [f"The profile has {told:,.2f} of care money from a job (dependent_care_detail.employer_dcb), and no W-2 record has box 10. "
                    f"Record the box as {CARE_MONEY}, or correct the profile."]
        inputs = section.get("inputs")
        if not isinstance(inputs, dict):
            if not (boxes or credit or taxable or _care_is_claimed(profile)):
                return []
            why = f"box 10 of the W-2s shows {boxes:,.2f} of care money" if boxes else "the return or the profile has child care costs"
            return [f"Form 2441 is missing, and {why}. Run compute_form_2441 (step 7) and record its whole output, with its inputs, in form_2441."]
        if old := _old_inputs(inputs, result, profile, year):
            return [f"Form 2441 was worked with another {', '.join(old)} than the return has now. Run compute_form_2441 again and record its whole output."]
        worked = compute_form_2441(**inputs)["credit"]
        excluded = _box_amount(inputs.get("dependent_care_benefits"), "dependent_care_benefits")
        most = _tax_free_care_money(inputs, year) if excluded else 0.0
        if (worked or excluded) and (profile.get("dependent_care_detail") or {}).get("work_related_confirmed") is not True:
            return ["Form 2441 gives a credit or tax-free care money, and dependent_care_detail.work_related_confirmed in the profile is not true. Both are only for care "
                    "that let the person, and a spouse, work or look for work. Ask, and correct the profile or the form."]
        if problem := _months_problem(ledger, result, profile, inputs, taxable):
            return [problem]
        papers = _with_pay_of_the_papers(ledger, result, profile, inputs)
        if papers != inputs and (abs(compute_form_2441(**papers)["credit"] - worked) > _TOLERANCE
                                 or excluded and excluded - _tax_free_care_money(papers, year) > _TOLERANCE):
            wrong = " and ".join(f"{name} {inputs.get(name) or 0:,.2f} (the papers: {papers[name]:,.2f})" for name in papers if papers[name] != inputs.get(name))
            return [f"Form 2441 was worked with {wrong}. Take box 1 of the W-2s of each person with their own business or partnership (K-1 box 14), "
                    "less half of the self-employment tax, and run compute_form_2441 again. Where that differs from the W-2s and Schedule SE, write the difference in "
                    "form_2441.taxpayer_pay_adjustment or spouse_pay_adjustment and the paper in pay_adjustment_source. Examples: a partnership without a Schedule C, "
                    "and, with a minus, money in box 1 that is no pay for work of the year (box 11)."]
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return [f"Form 2441: {exc}."]
    stops = []
    if abs(worked - _box_amount(section.get("credit"), "form_2441.credit")) > _TOLERANCE or abs(worked - credit) > _TOLERANCE:
        stops.append(f"Form 2441 gives a credit of {worked:,.2f}, and Schedule 3 line 2 (form_1040.schedule_3_line_2_child_care_credit) has {credit:,.2f}. "
                     "Correct line 2, then line 20.")
    room = max(0.0, _box_amount(form.get("line_18_tax_plus_schedule2"), "line 18") - _box_amount(form.get("schedule_3_line_1_foreign_tax_credit"), "Schedule 3 line 1"))
    without_tax: dict = {**inputs, "tax_liability": None}
    uncapped = compute_form_2441(**without_tax)["credit"]
    if abs(credit - min(uncapped, room)) > _TOLERANCE and not stops:
        stops.append(f"The credit of Form 2441 is at most the tax that is left, {room:,.2f} (line 18 less the foreign tax credit), and the form itself gives "
                     f"{uncapped:,.2f}. Pass {room:,.2f} as tax_liability and record the output again.")
    if abs(received - excluded - taxable) > _TOLERANCE:
        apart = f", since {in_wages:,.2f} of box 10 is in box 1 already" if in_wages else ""
        stops.append(f"W-2 box 10 leaves {received:,.2f} of care money (Form 2441 line 15{apart}), and the return shows {excluded:,.2f} as tax-free "
                     f"(form_2441.inputs.dependent_care_benefits) and {taxable:,.2f} as taxable (line 1e). The two must add up to it."
                     + ("" if boxes else f" No W-2 record has box 10: record it there as {CARE_MONEY}."))
    elif excluded - most > _TOLERANCE:
        stops.append(f"Of the care money in W-2 box 10, at most {most:,.2f} is tax-free here: the yearly limit is one for both spouses, and it is never more than the "
                     f"care paid or a spouse's pay. The return keeps {excluded:,.2f} tax-free. Put the rest on line 1e (Form 2441 line 26) and build again.")
    return stops


# Fields of form_8889_hsa under the numbers of the IRS form, and the names that an older return can still have.
_OLD_HSA_FIELDS = {"line_15_qualified_medical": "line_14c_qualified_medical", "line_16_taxable_distributions": "line_15_taxable_distributions"}
HSA_EXCEPTIONS = ("age_65", "disability", "death")  # IRC 223(f)(4)(B) and (C)
_HSA_ADDITIONAL_TAX = .2  # IRC 223(f)(4)(A), not indexed


def _hsa_line(form: dict, name: str) -> float:
    for field in (name, _OLD_HSA_FIELDS.get(name, name)):
        value = form.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value:
            return float(value)
    return 0.0


def hsa_additional_tax(result: dict) -> float:
    """Form 8889 line 17b, which goes to line 23: 20% of the taxable money. With an exception, of the part before it, or what the form says."""
    form = result.get("form_8889_hsa") or {}
    if form.get("line_17a_exception") in HSA_EXCEPTIONS:
        return max(_hsa_line(form, "line_17b_additional_tax"), round(_HSA_ADDITIONAL_TAX * _hsa_line(form, "taxable_before_65"), 2))
    return round(_HSA_ADDITIONAL_TAX * _hsa_line(form, "line_16_taxable_distributions"), 2)


def _typed_on_line_8(result: dict) -> float:
    """The part of line 8 of Form 1040 that a person typed, without the state refund and the partnership profit, which have fields of their own."""
    lines = result.get("form_1040") or {}
    typed = lines.get("line_8_schedule1_other") or 0
    for section, field in (("schedule_1_government_benefits", "other_income"), ("schedule_1_other_income", "remaining_income")):
        if (sheet := result.get(section) or {}).get("computed_tax_year"):
            typed = sheet.get(field) or 0
    return typed - sum(max(0, lines.get(name) or 0) for name in ("taxable_state_refund", "schedule_e_k1_income"))


def _listed_on(result: dict, line: str) -> float:
    return sum(row["amount"] for row in (result.get("schedule_1_support") or {}).get("rows") or [] if isinstance(row, dict)
               and type(row.get("amount")) in (int, float) and re.fullmatch(rf"(?:line\s*)?{line}", str(row.get("line")).strip(), re.IGNORECASE))


def _crypto_amount(result: dict, key: str) -> float:
    summary = result.get("crypto_summary")
    value = summary.get(key) if isinstance(summary, dict) else 0
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else 0


def crypto_income_on_schedule_1(result: dict) -> float:
    """Rewards and other crypto income on Schedule 1 line 8v: all of it, less what a business has on Schedule C."""
    return round(_crypto_amount(result, "ordinary_income") - _crypto_amount(result, "ordinary_income_on_schedule_c"), 2)


def crypto_income_problems(result: dict, income: float) -> list[str]:
    """Hold the income of the transactions to the return: once, on Schedule 1 or in the receipts of a business."""
    stops, business = [], _crypto_amount(result, "ordinary_income_on_schedule_c")
    receipts = (result.get("schedule_c") or {}).get("line_1_gross_receipts") or 0
    if not 0 <= business <= income + _TOLERANCE or business > receipts + _TOLERANCE:
        stops.append(f"crypto_summary.ordinary_income_on_schedule_c is {business:,.2f}. It is the part of the {income:,.2f} of crypto income that is in the receipts of a "
                     f"business, and Schedule C line 1 has {receipts:,.2f}. Leave it out when mining or staking is not a business.")
    rest = max(0, round(income - business, 2))
    listed = _listed_on(result, "8v")
    if (rest or listed) and abs(listed - rest) > _TOLERANCE and (listed or abs(_typed_on_line_8(result) - rest) > _TOLERANCE):
        stops.append(f"crypto_transactions.json has {rest:,.2f} of income for Schedule 1 line 8v, and line 8 of Form 1040 does not show it once. If a Form 1099-MISC already has this "
                     "income, or it is on line 8 beside other income or a loss, do not add it again: say so with a row for line 8v, the amount and its source_ref in "
                     "`schedule_1_support.rows`. If it is missing, add it to `other_income` or `remaining_income` when a workpaper builds line 8, else to `line_8_schedule1_other`. If mining or staking is a business, put the part that is in its receipts in "
                     "`crypto_summary.ordinary_income_on_schedule_c`.")
    return stops


def _hsa_money_out(ledger: list[LedgerRecord], result: dict, profile: dict) -> list[str]:
    """Form 8889 Part II: 15,000 without a medical bill was taxable on the form, and stood on no line of the return."""
    form = result.get("form_8889_hsa") or {}
    paid, moved, medical, taxable = (_hsa_line(form, name) for name in ("line_14a_distributions", "line_14b_rollovers", "line_15_qualified_medical", "line_16_taxable_distributions"))
    if not (paid or taxable):
        return []
    stops, should = [], round(max(0, paid - moved - medical), 2)
    if abs(taxable - should) > _TOLERANCE:
        stops.append(f"Form 8889 line 16 (form_8889_hsa.line_16_taxable_distributions) must be line 14a less the rollovers of line 14b and the medical bills of line 15: {should:,.2f}, "
                     f"and it has {taxable:,.2f}. Ask the person which medical bills the money paid.")
    if taxable and abs(_typed_on_line_8(result) - taxable) > _TOLERANCE and abs(_listed_on(result, "8f") - taxable) > _TOLERANCE:
        stops.append(f"Form 8889 line 16 has {taxable:,.2f} of taxable HSA money, and line 8 of Form 1040 (Schedule 1 line 8f) does not show it. Add it once: to `other_income` or "
                     "`remaining_income` when a workpaper builds line 8, else to `line_8_schedule1_other`. If it is there beside other income or a loss, say so with a row for line 8f, "
                     "the amount and its source_ref in `schedule_1_support.rows`.")
    exception, extra = form.get("line_17a_exception"), _hsa_line(form, "line_17b_additional_tax")
    if exception and exception not in HSA_EXCEPTIONS:
        stops.append(f"form_8889_hsa.line_17a_exception must be one of {', '.join(HSA_EXCEPTIONS)}, or blank.")
    elif exception == "age_65":
        from agents.lib.capabilities import age_at_year_end
        owners = {record.person for record in ledger if record.skipped is None and dict(record.key_boxes).get("hsa_distributions")} & {"primary", "spouse"} or {"primary"}
        year = (result.get("meta") or {}).get("tax_year") or profile.get("tax_year")
        ages = [age_at_year_end(profile, who, year) if type(year) is int else None for who in owners]
        if all(age is None or age < 65 for age in ages):
            stops.append("Form 8889 line 17a names the age of 65, and by the birth date in the profile the owner was younger, or the date is missing. Record the date, or take the exception off.")
        elif 65 in ages and type(form.get("taxable_before_65")) not in (int, float):
            stops.append("The owner of the HSA became 65 in this year, and the 20% of Form 8889 line 17b still counts for money that was paid out before that birthday. Ask for the dates, and "
                         "record that part of line 16 in form_8889_hsa.taxable_before_65, 0 if there is none.")
    if extra and abs(extra - hsa_additional_tax(result)) > _TOLERANCE or extra > _HSA_ADDITIONAL_TAX * taxable + _TOLERANCE:
        stops.append("Form 8889 line 17b is 20% of the taxable money on line 16. Less needs an exception in line_17a_exception.")
    return stops


def _hsa_money_in(ledger: list[LedgerRecord], result: dict, profile: dict, law: dict) -> tuple[list[str], list[str]]:
    """Form 8889 Part I. The calculator had the right deduction, and nothing held the return to it: 4,300 was lost, or money of the employer was deducted."""
    from agents.lib.capabilities import age_at_year_end
    from agents.lib.tax_computations import compute_form_8889
    from agents.lib.tax_law_fetcher import _get_path, _is_number

    form = result.get("form_8889_hsa") or {}
    own, employer, deduction = (_hsa_line(form, name) for name in ("line_2_contributions", "line_9_employer_contributions", "line_13_hsa_deduction"))
    active = [record for record in ledger if record.skipped is None and dict(record.key_boxes).get("hsa_contributions")]
    on_w2 = sum(dict(record.key_boxes)["hsa_contributions"] for record in active if _base_form(record.form_type) == "W2")
    claimed = sum(row["amount"] for row in (result.get("schedule_1_support") or {}).get("rows") or [] if isinstance(row, dict) and type(row.get("amount")) in (int, float)
                  and re.fullmatch(r"(?:line\s*)?13", str(row.get("line")).strip(), re.IGNORECASE))
    stops: list[str] = []
    if on_w2 > employer + _TOLERANCE:
        stops.append(f"Form W-2 box 12 code W shows {on_w2:,.2f} that went into an HSA through the employer, and Form 8889 line 9 has {employer:,.2f}. That money gives no deduction: move it to "
                     "line_9_employer_contributions.")
    if deduction > own + _TOLERANCE:
        stops.append(f"Form 8889 line 13 has {deduction:,.2f}, and the person paid {own:,.2f} themselves (line 2). Only that can be deducted.")
    if abs(deduction - claimed) > _TOLERANCE:
        stops.append(f"Form 8889 line 13 has {deduction:,.2f}, and the rows of schedule_1_support for Schedule 1 line 13 have {claimed:,.2f}. The deduction stands on both, or it is lost.")
    funded = _hsa_line(form, "line_10_funding_distribution")  # money moved from an IRA uses up the limit too
    if stops or not own + employer + funded:
        return stops, []
    detail, year = profile.get("hsa_detail") or {}, (result.get("meta") or {}).get("tax_year") or profile.get("tax_year")
    whose = {record.person for record in active}
    joint = (result.get("meta") or {}).get("filing_status") == "MFJ"
    if joint and whose >= {"primary", "spouse"}:
        return [], ["Form 8889: the HSA papers are of both spouses, so line 13 is held to the yearly limits only. Work out one form for each spouse."]
    limits = [_get_path(law, f"federal.hsa_limits.{name}") for name in ("self_only", "family")]
    months, coverage = detail.get("eligible_months"), detail.get("coverage_type")
    if not own and (type(months) is not int or not coverage or not all(map(_is_number, limits))):
        return [], ["The employer paid into an HSA, and the profile does not say for how many months the person could have one, or the limits are not fetched. What is over the limit is income."]
    if type(months) is not int or not coverage:
        return ["The person paid into an HSA, and the profile does not say for how many months they could, or with which cover. Ask, and record `hsa_detail.coverage_type` and "
                "`hsa_detail.eligible_months`: with six months only half of the yearly limit counts."], []
    if not all(map(_is_number, limits)):
        return ["The person paid into an HSA, which has a yearly limit. Fetch federal.hsa_limits with /tax-setup."], []
    more = _get_path(law, "federal.hsa_limits.catch_up_55_plus")
    # On a joint return without a paper that names the owner, the HSA can be of either spouse.
    owners = (sorted(whose & {"primary", "spouse"}) or ["primary", "spouse"]) if joint else ["primary"]
    ages = [age_at_year_end(profile, who, year) if type(year) is int else None for who in owners]
    last, share, family = detail.get("last_month_rule") is True, detail.get("family_limit_share"), detail.get("family_months")
    if family is not None and (type(family) is not int or not 0 <= family <= months):
        return ["`hsa_detail.family_months` is how many of the `eligible_months` had family cover, a whole number."], []

    def worked_out(age: int | None) -> dict:
        old, extra = age is not None and age >= 55, more if _is_number(more) else 1000.0
        sheets = [compute_form_8889(coverage, months, own, employer + funded, limits[0], limits[1], old, extra, last, share)] if family is None or last else []  # type: ignore[arg-type]
        if family is not None and months:  # the cover changed: each month has the limit of its own cover (Line 3 Limitation Chart)
            each = (family * limits[1] * (1 if share is None else share) + (months - family) * limits[0]) / months
            sheets.append(compute_form_8889("self_only", months, own, employer + funded, each, each, old, extra))
        return max(sheets, key=lambda sheet: sheet["allowed_limit"], default={"hsa_deduction": 0.0, "excess_contribution": own + employer + funded, "excess_employer_taxable": employer})
    try:
        choices = [worked_out(age) for age in ages]
    except ValueError as error:
        return [f"Form 8889 cannot be worked out from `hsa_detail`: {redact(error)}."], []
    sheet = min(choices, key=lambda sheet: abs(deduction - sheet["hsa_deduction"]))
    allowed, age = sheet["hsa_deduction"], None if None in ages else 0
    if abs(deduction - allowed) > _TOLERANCE:
        dated = " A person of 55 or more has a larger limit: record the birth date." if age is None else ""
        if joint and deduction > allowed:
            dated += " If each spouse has an own HSA, record a paper of each one with its `person`, such as the statement of the HSA."
        stops.append(f"Form 8889 line 13 has {deduction:,.2f}. For the recorded cover, {months} months and what the employer paid it is {allowed:,.2f}. Correct it there, in the row for "
                     f"Schedule 1 line 13 and in Form 1040 line 10, or correct `hsa_detail`.{dated}")
    over, theirs = sheet["excess_contribution"], sheet["excess_employer_taxable"]
    income = f" {theirs:,.2f} of it came from the employer. That part is other income on line 8 if the Form W-2 does not have it in box 1." if theirs else ""
    return stops, [f"Form 8889: {over:,.2f} was paid over the limit of the year. If it does not come out by the due date of the return, Form 5329 taxes it with 6% on line 23.{income}"] if over else []


def hsa_problems(ledger: list[LedgerRecord], result: dict, profile: dict, law: dict) -> tuple[list[str], list[str]]:
    """What Form 8889 has that the return lost, or claims too much of, and what the person should look at."""
    if not isinstance(result.get("form_1040"), dict):
        return [], []  # no federal return yet
    if not isinstance(result.get("form_8889_hsa") or {}, dict):
        return ["form_8889_hsa must be an object."], []
    stops, notes = _hsa_money_in(ledger, result, profile, law)
    return [*_hsa_money_out(ledger, result, profile), *stops], notes


# What a source document says beside its own box labels: the amounts, the term of each sale and the year of the form.
#
# A misreading that every record repeats agrees with every record. Only the paper disagrees with it. The build of the ledger holds these rules to the
# `boxes` that the reader wrote down, and the tie-out holds them to the text of the PDF. A paper that shows no label beside an amount proves nothing
# here, and stops nothing.

Box = tuple[str, str]  # ("DIV", "2a")
Labelled = list[tuple[Box, float]]

FORM_1099 = re.compile(r"(?<!RRB.)1099\W?(INT|DIV|OID|R|B|G|MISC|NEC|K|DA)(?![A-Z])|(SSA)\W?1099", re.IGNORECASE)
LABEL_1099 = re.compile(rf"\W*(?:form\W*)?(?:{FORM_1099.pattern})?\W*(?:box\W*)?(?P<box>\d{{1,2}}[a-f]?)(?!\w|[.,]\d)", re.IGNORECASE)
# The boxes that the income of a 1099 comes from. Original issue discount is taxed each year; market discount only for a person who chose that.
INCOME_BOXES: dict[Box, str] = {
    ("INT", "1"): "taxable_interest", ("INT", "3"): "taxable_interest", ("OID", "1"): "taxable_interest", ("OID", "2"): "taxable_interest",
    ("OID", "8"): "taxable_interest", ("DIV", "1a"): "ordinary_dividends", ("DIV", "1b"): "qualified_dividends", ("DIV", "2a"): "capital_gain_distributions",
    ("R", "1"): "retirement_gross", ("R", "2a"): "retirement_taxable", ("SSA", "5"): "ss_benefits", ("W2", "1"): "wages"}
INVESTMENT_INCOME = {"taxable_interest", "ordinary_dividends", "qualified_dividends", "capital_gain_distributions"}
MARKET_DISCOUNT = {("INT", "10"), ("OID", "5")}
# Tax withheld, a penalty for an early withdrawal, investment expenses and foreign tax have their own lines and never make this income less.
NOT_TAKEN_OFF = {("INT", "2"), ("INT", "4"), ("INT", "5"), ("INT", "6"), ("OID", "3"), ("OID", "4"), ("OID", "9"), ("DIV", "4"), ("DIV", "6"), ("DIV", "7")}


def _sums_of(amounts) -> set[float]:
    """Every sum of two or more of these amounts."""
    return {round(sum(some), 2) for size in range(2, len(amounts) + 1) for some in combinations(amounts, size)}


def totals_of(amounts: list[float], copies: bool = True) -> list[float]:
    """What these lines can come to in all: their sum, where a line that is itself the sum of others is a subtotal.

    With `copies`, lines that are all there again count once: a document prints them so in a summary, and a W-2 on each of its copies."""
    lines = Counter(amount for amount in amounts if amount)
    times = math.gcd(*lines.values()) if lines and copies else 1
    found = [0.0] if not lines else []
    for repeats in {1, times}:
        some = sorted(amount for amount, count in lines.items() for _ in range(count // repeats))
        found.append(round(sum(some), 2))
        if len(some) > 10:  # too many to try each combination
            continue
        for size in range(2, len(some)):
            for kept in set(combinations(some, size)):
                rest = Counter(some) - Counter(kept)
                if all(any(abs(amount - known) <= 1 for known in _sums_of(kept)) for amount in rest):
                    found.append(round(sum(kept), 2))
    return found


def forms_in(text: str) -> set[str]:
    """The kinds of Form 1099 that a title or a label names, "1099-DIV/INT" too."""
    named = {(kind or ssa).upper() for kind, ssa in FORM_1099.findall(text)}
    return named | set(re.findall(r"(?<![A-Z])(?:INT|DIV|OID|MISC|NEC)(?![A-Z])", text.upper()))


def boxes_of_1099(amounts: Iterable[tuple[str, float]], form: str) -> Labelled:
    """Each amount with its form and box. A label of a statement with several forms must name its own."""
    kinds, found = forms_in(form), []
    for label, amount in amounts:
        number, named = LABEL_1099.match(label), FORM_1099.search(label)
        kind = (named[1] or named[2]).upper() if named else next(iter(kinds)) if len(kinds) == 1 else ""
        if kind and number:
            found.append(((kind, number["box"].lower()), amount))
    return found


def _together(boxes: Iterable[list[float]]) -> list[float]:
    """Every sum of one total of each box. A page can print any number of amounts, so past a limit each box is its plain sum."""
    sums = {0.0}
    for amounts in boxes:
        totals = set(totals_of(amounts))
        if len(sums) * len(totals) > 5000:
            totals = {round(sum(amounts), 2)}
        sums = {round(before + total, 2) for before in sums for total in totals}
    return sorted(sums)


def income_of(found: Labelled) -> dict[str, list[float]]:
    """What the boxes can come to, by category. Two boxes of one form are two amounts, also when they are equal: only within a box can one be a copy."""
    boxes: dict[str, dict[Box, list[float]]] = defaultdict(lambda: defaultdict(list))
    for box, amount in found:
        if category := INCOME_BOXES.get(box):
            boxes[category][box].append(amount)
    more = [amount for box, amount in found if box in MARKET_DISCOUNT and amount]
    read = {category: _together(by_box.values()) for category, by_box in boxes.items()}
    if interest := read.get("taxable_interest"):
        read["taxable_interest"] = [round(amount + extra, 2) for amount in interest for extra in {0.0, *more, *totals_of(more), *_sums_of(more[:10])}]
    return read


_AMOUNT = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d\d)?|\d+\.\d\d)"
# The box number, the words of the IRS form, and the amount that ends that label. Another number between them belongs to another box.
_CAPTIONS: dict[Box, str] = {
    ("W2", "1"): r"wages, tips, other comp", ("INT", "1"): r"interest income", ("INT", "3"): r"interest on u\.?\s?s\.? (?:savings|treas)", ("DIV", "1a"): r"(?:total )?ordinary div",
    ("DIV", "1b"): r"qualified div", ("DIV", "2a"): r"(?:total )?capital gain", ("R", "1"): r"gross dist", ("R", "2a"): r"taxable amount(?! not)",
    ("INT", "10"): r"market discount", ("OID", "5"): r"market discount", ("OID", "1"): r"original issue discount", ("OID", "2"): r"other periodic interest",
    ("OID", "8"): r"original issue discount on u", ("SSA", "5"): r"net (?:social security )?benefits", ("B", "1d"): r"proceeds", ("B", "1e"): r"cost\b", ("B", "1g"): r"wash sale"}
_CAPTIONED = {box: re.compile(rf"(?:^|[\s|])(?:box\s*)?{box[1]}[.:)]?[ \t]+{words}[^\d\n]{{0,80}}?(?:\([^)\n]*\))?[^\d\n]{{0,40}}?([-(]?)[ \t]*\$?[ \t]*({_AMOUNT})"
                              r"(?![\d,.]*\d)(?![ \t]*[a-z])", re.IGNORECASE) for box, words in _CAPTIONS.items()}


# Forms 1099-SA, 1099-Q and 1099-QA have a "gross distribution" in box 1 too, and it is no money out of a retirement account.
_PAYS_OUT = re.compile(r"1099\W?(SA|QA|Q|R)(?![A-Z])", re.IGNORECASE)


def _is_of_1099_r(text: str, at: int, form: str) -> bool:
    """Whether a "gross distribution" at this place is that of a Form 1099-R: by the last form that the paper names above it, else the only one that it
    names, else the form of the record. Without any of them it is one."""
    named = [(its.start(), its[1].upper()) for its in _PAYS_OUT.finditer(text)]
    kinds = [kind for start, kind in named if start < at][-1:] or list({kind for _, kind in named}) or [kind.upper() for kind in _PAYS_OUT.findall(form)]
    return len(set(kinds)) != 1 or kinds[0] == "R"


def captioned(text: str, form: str = "") -> Labelled:
    """The amounts that a page prints on one line with their own box number and label. A form that prints its amounts under a row of labels gives none."""
    return [(box, (-1 if its[1] else 1) * float(its[2].replace(",", ""))) for box, pattern in _CAPTIONED.items() for its in pattern.finditer(text)
            if box[0] != "R" or _is_of_1099_r(text, its.start(), form)]


def differs(category: str, amounts: list[float], key_boxes: dict, parts: dict, taken: Container[str] = ()) -> bool:
    """Whether a recorded amount is none of those that its boxes come to. Interest or dividends can be less than their box: then amount_parts has the box.
    So can an amount in `taken`, which has its reason in taken_off."""
    listed = parts.get(category, []) if category in INVESTMENT_INCOME or category in taken else []
    recorded = sum(part for part in listed if part > 0) if listed else key_boxes.get(category, 0)
    return all(abs(amount - recorded) > 1 for amount in amounts)


def income_beside_labels(text: str, key_boxes: dict, parts: dict, taken: Container[str] = (), form: str = "") -> list[str]:
    """The categories whose recorded amount is not the one that the text prints beside the box. A category that the record lost counts as 0."""
    read = income_of(captioned(text, form))
    if bonds := key_boxes.get("us_obligation_interest"):  # box 3 can stand in a layout that shows no label beside its amount
        read = {name: [*amounts, *(amount + bonds for amount in amounts)] if name == "taxable_interest" else amounts for name, amounts in read.items()}
    if (listed := parts.get("taxable_interest")) and "taxable_interest" in read and "OID" in forms_in(text):  # its boxes can stand in a table without labels
        some = {0.0, *listed, *_sums_of(listed[:10])}
        if any(abs(amount - part) <= 1 for amount in read["taxable_interest"] for part in some):
            read.pop("taxable_interest")
    return [category for category, amounts in read.items() if differs(category, amounts, key_boxes, parts, taken)]


# The year of the form itself. A date of revision, of a purchase or of a payment is not one.
_YEAR = r"(20\s?\d\d)(?![\d,.]\d|\d)"
_FORM_NAME = r"(?:form\s+)?(?:W-?2G?c?|SSA-?1099|1099|1098)(?:-?(?:INT|DIV|OID|R|B|G|MISC|NEC|K|DA|SA|Q|E|T))?"
_DAY = re.compile(r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
                  r"\s+(?:\d{1,2}(?:st|nd|rd|th)?,?\s+)?20\d\d\b", re.IGNORECASE)
_FORM_YEARS = (re.compile(rf"(?<![\d$,./-]){_YEAR}\s+(?:consolidated\s+|composite\s+|combined\s+)?(?:{_FORM_NAME}(?!\w)|tax (?:reporting|information) (?:statement|package))", re.IGNORECASE),
               re.compile(rf"(?<!\w){_FORM_NAME}(?:\s+(?:statement|wage and tax statement))?[\s,:–—-]*{_YEAR}", re.IGNORECASE),
               re.compile(rf"\b(?:tax|calendar) year\W{{0,3}}(?:of\s+|is\s+)?{_YEAR}", re.IGNORECASE))
_HAS_A_YEAR = re.compile(r"(?<![A-Z\d])(?:W-?2|SSA-?1099|1099|1098)(?!\d)", re.IGNORECASE)


def form_years(text: str) -> set[int]:
    title = _DAY.sub("|", " ".join(text.split()))
    return {int(year.replace(" ", "")) for pattern in _FORM_YEARS for year in pattern.findall(title)}


def years_beside(boxes: dict) -> set[int]:
    """The years that the reader wrote down beside a label such as "Tax year"."""
    return {int(found[0]) for label, value in boxes.items() if re.fullmatch(r"\W*(?:box\W*\d+\w?\W*)?(?:tax|calendar|form) year\W*", str(label), re.IGNORECASE)
            and (found := re.fullmatch(r"\s*(20\d\d)\s*", str(value)))}


def its_form_has_a_year(form: str) -> bool:
    """A Form W-2, 1098 or 1099. Box 3 of a Form 1099-G names an earlier year for a refund of that year."""
    return bool(_HAS_A_YEAR.search(form)) and "G" not in forms_in(form)


def is_1099_g(form: str) -> bool:
    return "G" in forms_in(form)


def _pays_a_benefit(key_boxes: dict) -> bool:
    """Anything but the refund of a state tax, which has the year of that tax in box 3."""
    return any(amount for category, amount in key_boxes.items() if category != "state_refund_1099g")


_CALENDAR_YEAR = re.compile(rf"\bcalendar year\W{{0,3}}(?:of\s+|is\s+)?{_YEAR}", re.IGNORECASE)


def years_of_1099_g(text: str, key_boxes: dict) -> set[int]:
    """The calendar year of a Form 1099-G, and for a benefit the year in its title too. "Tax year" on this form can be box 3."""
    title = _DAY.sub("|", " ".join(text.split()))
    patterns = (_CALENDAR_YEAR, *_FORM_YEARS[:2]) if _pays_a_benefit(key_boxes) else (_CALENDAR_YEAR,)
    return {int(year.replace(" ", "")) for pattern in patterns for year in pattern.findall(title)}


def years_beside_1099_g(boxes: dict, key_boxes: dict) -> set[int]:
    """The same from the labels that the reader kept. A refund of a state tax beside a benefit makes a bare "Tax year" unclear, so it is left out."""
    bare = _pays_a_benefit(key_boxes) and not key_boxes.get("state_refund_1099g")
    return years_beside({label: value for label, value in boxes.items() if not re.match(r"\W*(?:box\W*)?\d", str(label), re.IGNORECASE)
                         and (bare or not re.search(r"\btax year", str(label), re.IGNORECASE))})


_LONG = set("DEFJKL")
_TERM = re.compile(r"\b(short|long)[\s-]*term\b", re.IGNORECASE)
_TERM_LABEL = re.compile(r"\W*(?:box\W*)?2\b(?![.,]\d)|type of gain|holding period|applicable check", re.IGNORECASE)
_LOT_LABEL = re.compile(r"\W*(?:form\W*)?(?:1099-?B\W*)?(?:box\W*)?(1[bcdeg])\b", re.IGNORECASE)
_LOT_COLUMNS = (("1d", "proceeds"), ("1e", "reported_basis"), ("1g", "wash_sale"))
COST_BOX, WASH_BOX, TERM_BOX = "box 1e (reported_basis)", "box 1g (wash_sale)", "box 2 (short-term or long-term)"
_DATE = re.compile(r"(?<![\d-])(?:(20\d\d|19\d\d)-(\d\d)-(\d\d)|(\d\d?)[/-](\d\d?)[/-]((?:19|20)?\d\d))(?!\d)")


def _dates_in(text: str) -> list[datetime.date]:
    found = []
    for year, month, day, us_month, us_day, us_year in _DATE.findall(text):
        whole = int(year or us_year)
        whole += 0 if whole > 99 else 1900 if whole > 69 else 2000
        try:
            found.append(datetime.date(whole, int(month or us_month), int(day or us_day)))
        except ValueError:
            continue
    return found


def _terms_in(text: str) -> set[str]:
    return {term.lower() for term in _TERM.findall(text)}


def _term_of(sale: dict) -> str:
    return "long" if sale.get("box") in _LONG else "short"


def _column(sales: list[dict], name: str) -> list[float]:
    values = [sale.get(name) for sale in sales]
    return [float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else 0.0 for value in values]


def _columns_that_differ(sales: list[dict], printed: dict[str, list[float]]) -> list[str]:
    """The columns whose lots are neither the printed amounts one by one nor what these come to."""
    wrong = []
    for box, name in _LOT_COLUMNS:
        lots, amounts = _column(sales, name), printed.get(box) or []
        if amounts and not _one_by_one(sales, lots, amounts) and all(abs(sum(lots) - total) > 1 for total in totals_of(amounts)):
            wrong.append(f"box {box} ({name})")
    return wrong


def _one_by_one(sales: list[dict], lots: list[float], amounts: list[float]) -> bool:
    """Whether each lot has a printed amount of its own, and each amount left over is a total of the lots, or of those of one term or one box."""
    left = [amount for amount in amounts if amount]
    for lot in filter(None, lots):
        if (its := next((amount for amount in left if abs(lot - amount) < .01), None)) is None:
            return False
        left.remove(its)
    totals = {"all": sum(lots)}
    for sale, lot in zip(sales, lots, strict=True):
        for part in (_term_of(sale), str(sale.get("box"))):
            totals[part] = totals.get(part, 0) + lot
    return all(any(abs(amount - total) <= 1 for total in totals.values()) for amount in left)


def _amount_in(value: str) -> float | None:
    """The amount that a labelled box holds: the whole value, or the first amount after its name. Another box can follow on the line."""
    if re.fullmatch(r"\s*-?\$?\s*[\d,]*\.?\d+\s*", value):
        return float(re.sub(r"[$,\s]", "", value))
    printed = _ROW_AMOUNT.findall(value)
    return float(printed[0].replace(",", "")) if printed else None


def _labelled_sales(boxes: Iterable[tuple[str, str]]) -> "list[Row]":
    """The sales of a statement that prints the boxes of each one as a list, box 1d of a sale and then its box 1e. Each becomes a row, like that of a table.

    A box that comes again belongs to the next sale. A list of all proceeds and then all costs keeps the order of the sales. Any other list says
    nothing about which cost belongs to which sale."""
    found: list[tuple[str, float | set[str] | datetime.date | None]] = []
    for label, value in boxes:
        lot = _LOT_LABEL.match(label)
        box = lot[1].lower() if lot else "2" if _TERM_LABEL.match(label) else ""
        said, dates = _terms_in(value), _dates_in(value)
        # A blank box, or "Various", keeps its place. Else the date of the next sale would stand in it.
        if box == "2":
            found.append((box, said if len(said) == 1 else None))
        elif box in ("1b", "1c"):
            found.append((box, dates[0] if len(dates) == 1 else None))
        elif box in ("1d", "1e", "1g") and (amount := _amount_in(value)) is not None:
            found.append((box, amount))
    sales: list[dict] = [{}]
    for box, its in found:
        if box in sales[-1]:
            sales.append({})
        sales[-1][box] = its
    sales = [sale for sale in sales if any(its is not None for its in sale.values())]
    if not all({"1d", "1e"} <= sale.keys() for sale in sales):
        by_box: dict[str, list] = defaultdict(list)
        for box, its in found:
            by_box[box].append(its)
        many = len(by_box["1d"])
        if not many or len(by_box["1e"]) != many:
            return []
        sales = [{box: some[number] for box, some in by_box.items() if len(some) == many} for number in range(many)]
    rows: list[Row] = []
    for sale in sales:
        proceeds, cost, wash = sale["1d"], sale["1e"], sale.get("1g", 0)
        term = sale.get("2") or ({holding_period(sale["1b"], sale["1c"])} if sale.get("1b") and sale.get("1c") else set())
        lost = [_printed_cents(wash)] if wash else []
        rows.append(([_printed_cents(proceeds), _printed_cents(cost), *lost, _printed_cents(proceeds - cost + wash)], lost, term))
    return rows if len(rows) > 1 else []


def lots_beside_labels(sales: list[dict], boxes: Iterable[tuple[str, object]]) -> list[str]:
    """What the lots say otherwise than the labelled boxes of a Form 1099-B: an amount, or the term."""
    read = [(str(label), str(value)) for label, value in boxes]
    printed: dict[str, list[float]] = defaultdict(list)
    dates: dict[str, list[datetime.date]] = defaultdict(list)
    terms: set[str] = set()
    for label, value in read:
        if _TERM_LABEL.match(label) or _TERM_LABEL.search(label) and not _LOT_LABEL.match(label):
            terms |= said if len(said := _terms_in(value)) == 1 else set()
        elif box := _LOT_LABEL.match(label):
            if box[1].lower() in ("1b", "1c"):
                dates[box[1].lower()] += _dates_in(value)
            elif re.fullmatch(r"\s*-?\$?\s*[\d,]*\.?\d+\s*", value):
                printed[box[1].lower()].append(float(re.sub(r"[$,\s]", "", value)))
    if not terms and len(dates["1b"]) == len(dates["1c"]) == 1:  # the paper's own box 2 comes first: an inherited share is long from the first day
        terms = {holding_period(dates["1b"][0], dates["1c"][0])}
    wrong = _columns_that_differ(sales, printed)
    if terms and not {_term_of(sale) for sale in sales} <= terms:
        wrong.append(TERM_BOX)
    if rows := _labelled_sales(read):
        wrong += _against_the_rows(sales, rows, set())
    return list(dict.fromkeys(wrong))


# A sale as a statement prints it: its amounts, those of them that are marked as a wash sale, and its term.
Row = tuple[list[int], list[int], set[str]]


def _printed_cents(value: float) -> int:
    return round(abs(value) * 100)


def _near(amount: int, amounts: Iterable[int]) -> bool:
    """The same amount, or the whole dollar that it rounds to."""
    return any(abs(amount - known) <= 100 for known in amounts)


def _costs_in(proceeds: int, row: list[int]) -> list[tuple[int, int]]:
    """Each (cost, wash sale) of a row that explains its gain. The cost is printed before the gain, so a gain is never read as the cost.

    Rows print a loss as -300.00, (300.00) or 300.00, so the sign is not used."""
    others = list(row)
    if proceeds in others:
        others.remove(proceeds)
    found = [(cost, wash) for i, cost in enumerate(others) for j, gain in enumerate(others) if j > i
             for wash in (0, *(amount for k, amount in enumerate(others) if k not in (i, j) and amount)) if abs(abs(proceeds - cost + wash) - gain) <= 1]
    return [pair for pair in found if not pair[1]] or found


def _row_problems(proceeds: int, basis: int, wash: int, row: list[int], marked: list[int]) -> set[str]:
    """What a lot says otherwise than one row with its proceeds."""
    explained = _costs_in(proceeds, row)
    its = [lost for cost, lost in explained if _near(basis, [cost])]
    if not (its if explained else _near(basis, row)):
        return {COST_BOX}
    lost = marked or ([] if not its or 0 in its else its)
    return {WASH_BOX} if lost and not _near(wash, lost) else set()


_ROW_AMOUNT = re.compile(rf"(?<![\d.,]){_AMOUNT}(?![\d,.]*\d)")
_WASH_MARK = re.compile(rf"(?<![\d.,])({_AMOUNT})[ \t]*W\b")  # brokers print market discount (D) and wash sales (W) in one column
_A_LOT_BOX = re.compile(r"(?=\b1[a-g]\b(?![.,]\d))", re.IGNORECASE)  # one line can print two boxes of a sale
_NO_TERM = re.compile(r"\b(?:undetermined|unknown|unclassified)[\s-]*term|\bterm\W+(?:is\s+)?(?:undetermined|unknown)", re.IGNORECASE)


def _heading(line: str, before: set[str]) -> set[str]:
    """The term of the sales below. A sentence about long-term gains is no heading, and a section of an undetermined term ends the one above."""
    said = _terms_in(line)
    if _NO_TERM.search(line):
        return set()
    if not said or len(line) > 120 or line.rstrip().endswith("."):
        return before
    return said if len(said) == 1 else set()


def lots_in_text(sales: list[dict], text: str) -> list[str]:
    """What the lots say otherwise than the lines of the statement: the cost of another sale, no cost where one is printed, a lost wash sale, or the other term."""
    printed: dict[str, list[float]] = defaultdict(list)
    for (kind, box), amount in captioned(text):
        if kind == "B":
            printed[box].append(amount)
    wrong = _columns_that_differ(sales, printed)
    # A row of a table: a date or three amounts. Two amounts alone can be this year and last year of a summary.
    rows: list[Row] = []
    listed: list[str] = []
    labelled: set[str] = set()
    heading: set[str] = set()
    for line in text.splitlines():
        amounts = [_printed_cents(float(amount.replace(",", ""))) for amount in _ROW_AMOUNT.findall(line)]
        said, dates = _terms_in(line), _dates_in(line)
        if re.search(r"holding period|applicable check", line, re.IGNORECASE) and len(said) == 1:
            labelled |= said
        elif not amounts:
            heading = _heading(line, heading)
        elif len(amounts) >= 2 and dates or len(amounts) >= 3:
            # The broker's own word comes before the dates: an inherited share is long from the first day.
            term = said if len(said) == 1 else heading or ({holding_period(min(dates), max(dates))} if len(dates) == 2 else set())
            rows.append((amounts, [_printed_cents(float(amount.replace(",", ""))) for amount in _WASH_MARK.findall(line)], term))
            continue
        listed += _A_LOT_BOX.split(line)
    return list(dict.fromkeys([*wrong, *_against_the_rows(sales, [*rows, *_labelled_sales((its, its) for its in listed)], labelled)]))


def _against_the_rows(sales: list[dict], rows: list[Row], labelled: set[str]) -> list[str]:
    """What the lots say otherwise than the sales that the statement prints. `labelled` are the terms that it names for no sale in particular."""
    wrong: list[str] = []
    fitting: list[tuple[list[int], list[int]]] = []  # for each sale: the rows with its proceeds, and those of them that agree in everything
    read: dict[tuple, tuple[list[int], list[int], list[str]]] = {}  # a statement can have thousands of equal sales
    for sale, proceeds, basis, wash in zip(sales, *(_column(sales, name) for name in ("proceeds", "reported_basis", "wash_sale")), strict=True):
        # Boxes A, D, G and J are for a cost that the broker reports, so its row has one, also when it is 0.00.
        alike = proceeds, basis, wash, bool(basis or sale.get("box") in ("A", "D", "G", "J")), _term_of(sale)
        if alike not in read:
            read[alike] = _rows_of_a_sale(*alike, rows, labelled)
        its_rows, fit, problems = read[alike]
        fitting.append((its_rows, fit))
        wrong += problems
    if _share_a_row(fitting, rows):
        wrong.append(COST_BOX)
    return wrong


def _rows_of_a_sale(proceeds: float, basis: float, wash: float, has_cost: bool, term_of_sale: str, rows: list[Row],
                    labelled: set[str]) -> tuple[list[int], list[int], list[str]]:
    """The rows with the proceeds of a sale, those of them that agree in everything, and what is wrong in the nearest one when none does."""
    its_rows = [number for number, row in enumerate(rows) if proceeds and _near(_printed_cents(proceeds), row[0])]
    shown = set().union(*(rows[number][2] for number in its_rows)) or labelled
    found: dict[int, set[str]] = {}
    for number in its_rows:
        row, marked, term = rows[number]
        printed_proceeds = next(a for a in row if _near(_printed_cents(proceeds), [a]))
        found[number] = _row_problems(printed_proceeds, _printed_cents(basis), _printed_cents(wash), row, marked) if has_cost else set()
        if (term or shown) and term_of_sale not in (term or shown):
            found[number] = found[number] | {TERM_BOX}
    if not found:
        return its_rows, [], [TERM_BOX] if shown and term_of_sale not in shown else []
    nearest: set[str] = min(found.values(), key=lambda some: (len(some), COST_BOX in some))
    return its_rows, [number for number, some in found.items() if not some], sorted(nearest)


_MOST_EQUAL_SALES = 200  # past this many sales with the same proceeds, each is held to its own row alone


def _share_a_row(fitting: list[tuple[list[int], list[int]]], rows: list[Row]) -> bool:
    """Whether two sales with equal proceeds need the same row, while the statement has a row for each: the short-term sale stood twice, and the long-term one was lost."""
    groups: dict[tuple[int, ...], list[list[int]]] = defaultdict(list)
    for its_rows, fit in fitting:
        if fit:
            groups[tuple(its_rows)].append(fit)
    for same_rows, sales in groups.items():
        if not 1 < len(sales) <= min(len(same_rows), _MOST_EQUAL_SALES):
            continue
        # A statement can print each sale twice, in its own section and for Form 8949. Then a sale has all of its copies, and not one of them.
        alike: dict[tuple, list[int]] = defaultdict(list)
        for row in same_rows:
            alike[tuple(amount for amount in rows[row][0] if amount)].append(row)
        every = math.gcd(*map(len, alike.values()))
        copies = max(number for number in range(1, every + 1) if every % number == 0 and (number == 1 or len(sales) * number <= len(same_rows)))
        if copies > 1:
            slot = {row: copy[number % (len(copy) // copies)] for copy in alike.values() for number, row in enumerate(copy)}
            sales = [sorted({slot[row] for row in fit}) for fit in sales]
        holder: dict[int, int] = {}

        def assign(sale: int, tried: set[int], sales: list[list[int]] = sales, holder: dict[int, int] = holder) -> bool:
            for row in sales[sale]:
                if row not in tried:
                    tried.add(row)
                    if row not in holder or assign(holder[row], tried):
                        holder[row] = sale
                        return True
            return False
        if not all(assign(sale, set()) for sale in range(len(sales))):
            return True
    return False
