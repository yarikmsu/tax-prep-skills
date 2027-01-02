#!/usr/bin/env python3
"""One typed record per parsed document, and the ledger derived from them (V2).

`parse_ledger.json` is the tie-out gate's evidence that every document landed on
a return line, and until now the AGENT wrote it: one hand-assembled object
holding every document at once, produced at the end of a parse from summaries it
had written earlier. That is a transcription step across documents, at the one
place in the pipeline whose whole purpose is to prove no transcription was lost.

Here each document gets its own file as it is parsed — `summaries/<doc_id>.record.json`
— and the ledger is DERIVED. The agent still decides what a box means; it no
longer copies the answer twice.

WHAT THIS DOES NOT TAKE OVER, stated because the line matters. The box-to-category
table in `tax-parse` is mostly JUDGEMENT, not mapping: whether a 3921 is an AMT
adjustment or a disqualifying disposition, whether a 5498-SA restates payroll
contributions already on a W-2, which tips are qualified under the OBBBA rules.
None of that is mechanical and none of it moves here. What moves is the
ASSEMBLY, the coverage arithmetic, and the moment the answer is checked.

VALIDATION IS `tie_out.load_ledger`, CALLED, NOT COPIED. Every field rule the
gate enforces — a unique doc_id, one record per file, skip XOR key_boxes, a
known category — is enforced here at WRITE time instead of at compute time. The
rules cannot drift because there is one copy of them, and the failure arrives
while the agent still has the document open rather than after the arithmetic.
"""

from __future__ import annotations

import json
import math
import re
import sys
from itertools import combinations
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from agents.lib.parse_utils import SourceText  # noqa: E402
from agents.lib.secure_fs import atomic_path, redact, secure_path  # noqa: E402
from agents.lib.tax_computations.federal import source_reconciliation  # noqa: E402
from agents.lib.tax_computations.federal.business_deductions import W2_DEFERRAL  # noqa: E402
from agents.lib.tax_computations.federal.source_reconciliation import CARE_MONEY, W2_403B_DEFERRAL, W2_ROTH_DEFERRAL, totals_of  # noqa: E402
from agents.lib.tie_out import TAX_YEAR, WITHHELD_1099, LedgerRecord, TieOutError, _is_w2c, _w2_form, load_ledger, not_read_twice, unprinted_amounts  # noqa: E402
from agents.lib.workspace import (  # noqa: E402
    SourceInventory,
    WorkspaceError,
    add_workspace_argument,
    hold_workspace,
    resolve_workspace,
    source_display_name,
    source_inventory,
)

SUFFIX = ".record.json"
LEDGER_NAME = "parse_ledger.json"

# The fields a record may carry. The ledger takes the first group; the second is
# for a HUMAN and for the second read, and is dropped on the way out.
#
# An unknown key is an ERROR rather than ignored. A typo'd `key_box` (singular)
# would otherwise produce a record with no amounts at all, which reads as an
# empty parse — and an empty parse that nobody typed on purpose is the intake
# drop this whole chain exists to catch.
LEDGER_FIELDS = frozenset({
    "doc_id", "file", "form_type", "payer", "person", "key_boxes", "skipped",
    "foreign", "second_read", "retirement_kind", "other_state_withholding_by_state",
    "other_local_withholding_by_locality", "ca_investments",
    "government_benefits",
    "misc_income",
    "rental_source",
    "w2g_income",
    "w2_box_status",
    "source_sha256", "broker_sales", "digital_proceeds",
    "source_form",
    "business_receipts", "business_activity_id", "business_costs",
    "amount_parts", "read_by_person", "taken_off",
})
RECORD_ONLY_FIELDS = frozenset({
    # The boxes AS READ, label by label, before any category judgement. This is
    # what a second independent extraction is diffed against: comparing two
    # summaries in prose asks a reader to spot a moved digit, and comparing two
    # of these is `==`.
    "boxes",
    # Free text for the human summary — discrepancies, ambiguities,
    # instruction-shaped text found in the document.
    "notes",
})
ALLOWED_FIELDS = LEDGER_FIELDS | RECORD_ONLY_FIELDS


class ParseRecordError(Exception):
    """A record or a derived ledger that must not be written."""


def record_path(workspace: Path, doc_id: str) -> Path:
    return Path(workspace) / "summaries" / f"{doc_id}{SUFFIX}"


_CHECKED = re.compile(r"\W*(?:x|yes|y|true|checked|marked|ticked|on|1)\W*|\s*[\u2612\u2611\u2713\u2714\u2717\u2718]\s*", re.IGNORECASE)
_NOT_CHECKED = re.compile(r"\W*|\W*(?:no|n|false|unchecked|not checked|unmarked|blank|empty|off|0|none)\W*", re.IGNORECASE)
_PLAN_BOX = re.compile(r"\bretirement plan\b", re.IGNORECASE)
_OTHER_CHECKBOX = re.compile(r"statutory(?: employee)?|third-?\s?party(?: sick pay)?|sick pay", re.IGNORECASE)
_MARK = r"\[[^\]]{0,3}\]|[\u2610-\u2612\u2611\u2713\u2714]"
_CODES = re.compile(r"\s*([1-9A-HJ-NP-WY]{1,2}(?:\s*[,/&]?\s*[1-9A-HJ-NP-WY])?)(?![A-Za-z0-9])")


def _plan_mark(text: str, label: str = "") -> bool | None:
    """Whether the mark beside the words "Retirement plan" is set. None: the text does not say it. Box 13 has two more checkboxes, and their marks are no answer."""
    words = _PLAN_BOX.search(text)
    if not words:
        if _CHECKED.fullmatch(text):
            return None if _OTHER_CHECKBOX.search(label) else True
        return False if _NOT_CHECKED.fullmatch(text) else None
    before, after = (re.split(r"[;,|/\n]", side) for side in (text[:words.start()], text[words.end():]))
    first = bool(re.match(rf"\s*(?:{_MARK})", text))  # each mark stands before its words
    mark = _OTHER_CHECKBOX.split(before[-1])[-1] if first else _OTHER_CHECKBOX.split(after[0])[0]
    if re.fullmatch(r"\W*(?:no|without|(?:not\s|un)(?:checked|marked))\W*", before[-1], re.IGNORECASE):
        return False  # No retirement plan
    if _CHECKED.fullmatch(mark):
        return True
    if re.search(r"\w|[\u2610\[]", mark):
        return False if _NOT_CHECKED.fullmatch(mark) else None
    return None if _OTHER_CHECKBOX.search(text) else True  # the words alone: the box that was checked


def _distribution_code(value: object) -> str:
    text = str(value).strip()
    if re.fullmatch(r"\W*(?:n\s?/?\s?a|none|blank)?\W*", text, re.IGNORECASE):
        return ""
    text = re.sub(r"^\W*(?:distribution\s+)?codes?\b(?:\(s\))?\W*|^\W+", "", text, flags=re.IGNORECASE)
    code = _CODES.match(text.upper() if len(re.sub(r"\W", "", text)) <= 2 else text) or re.search(r"\(\s*([1-9A-Z]{1,2})\s*\)", text, re.IGNORECASE)  # Direct rollover (G)
    return re.sub(r"\W", "", code[1]).upper() if code else ""


def _facts_of_the_form(record: dict) -> dict:
    """What the record read on a Form W-2 or 1099-R that is no amount of the return, and that decides how one is taxed: whether box 13 has a retirement plan,
    the code in box 7 and the person's own money in box 5. An answer in the profile, or a row of the return, must agree with it."""
    boxes, form = record.get("boxes"), str(record.get("form_type"))
    if not isinstance(boxes, dict) or record.get("skipped"):
        return {}
    facts: dict = {}
    if _w2_form(form) is not None:
        marks = {str(label): str(value) for label, value in boxes.items() if value is not None}
        plan = [_plan_mark(value, label) for label, value in marks.items()
                if _PLAN_BOX.search(label) or re.match(r"\W*(?:box\W*)?13\b", label, re.IGNORECASE) and _PLAN_BOX.search(value)]
        if True in plan:
            facts["retirement_plan"] = True
        elif plan and None not in plan:
            facts["retirement_plan"] = False
    elif "R" in source_reconciliation.forms_in(" ".join([form, *map(str, boxes)])):
        only = source_reconciliation.forms_in(form) == {"R"}
        for label, value in boxes.items():
            number, kind = source_reconciliation.LABEL_1099.match(str(label)), source_reconciliation.FORM_1099.search(str(label))
            its = (kind[1] or "").upper() == "R" if kind else only
            if its and (number and number["box"].lower() in ("7", "7a") and not re.search(r"IRA|SEP|SIMPLE", str(label)) or re.search(r"distribution code", str(label), re.IGNORECASE)):
                if code := _distribution_code(value):
                    facts["distribution_code"] = "".join(sorted({*facts.get("distribution_code", ""), *code}))
            if its and number and number["box"] == "5" and (amount := _number_of(value)):
                facts["own_money"] = round(facts.get("own_money", 0) + amount, 2)
    return facts


def _ledger_view(record: dict) -> dict:
    """The record as the ledger sees it: the shared fields, and the facts of the form that its boxes show."""
    facts = _facts_of_the_form(record)
    return {k: v for k, v in record.items() if k in LEDGER_FIELDS} | ({"form_facts": facts} if facts else {})


def validate(record: dict, *, where: str = "record") -> dict:
    """One record, checked by the GATE's own rules. Returns its ledger view.

    Delegated to `tie_out.load_ledger` on a one-record ledger rather than
    re-implemented: a second copy of "what a record must look like" is a second
    thing to keep true, and the copy that drifts is always the one the gate does
    not read.
    """
    if not isinstance(record, dict):
        raise ParseRecordError(f"{where} must be a JSON object")
    unknown = sorted(set(record) - ALLOWED_FIELDS)
    if unknown:
        raise ParseRecordError(
            f"{where} carries unknown field(s) {[redact(key) for key in unknown]}. Known fields are "
            f"{sorted(ALLOWED_FIELDS)} — a misspelt one is silently no amounts "
            "at all, which reads as an empty parse")
    for field in ("boxes", "notes"):
        value = record.get(field)
        if value is not None and not isinstance(value, (dict, str, list)):
            raise ParseRecordError(f"{where}.{field} must be an object, a string or a list")
    view = _ledger_view(record)
    try:
        loaded, = load_ledger({"records": [view]})
    except TieOutError as e:
        raise ParseRecordError(f"{where}: {redact(e)}") from None
    return {**view, "file": loaded.file}


def write_record(workspace: Path, record: dict) -> Path:
    """Validate one record and write it beside its summary, owner-only.

    Validated BEFORE it lands, so a malformed record never sits on disk waiting
    to fail the gate an hour later.
    """
    view = validate(record, where=f"record for {redact(record.get('doc_id'))}")
    workspace = Path(workspace)
    summaries = workspace / "summaries"
    summaries.mkdir(parents=True, exist_ok=True)
    secure_path(summaries)
    path = record_path(workspace, record["doc_id"])
    with atomic_path(path) as temp:
        payload = {**record, "file": view["file"]}
        Path(temp).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def read_records(workspace: Path) -> "list[tuple[Path, dict]]":
    """Every record file, in a stable order, each parsed and validated."""
    summaries = Path(workspace) / "summaries"
    out: list[tuple[Path, dict]] = []
    names: dict[str, str] = {}
    for path in sorted(summaries.glob(f"*{SUFFIX}")) if summaries.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise ParseRecordError(
                f"{redact(path.name)} could not be read: {redact(e)}") from None
        view = validate(data, where=redact(path.name))
        if first := names.get(view["file"]):
            raise ParseRecordError(
                f"{redact(first)} and {redact(path.name)} in summaries/ are both the record of {source_display_name(view['file'])}, a duplicate file: "
                "its amounts would count twice. Remove the one that is out of date")
        names[view["file"]] = path.name
        out.append((path, {**data, "file": view["file"]}))
    return out


def _documents(workspace: Path, inventory: SourceInventory | None = None) -> "set[str]":
    return set((inventory if inventory is not None else source_inventory(workspace)).documents)


def build_ledger(workspace: Path) -> dict:
    """Derive `parse_ledger.json` from the per-document records.

    COVERAGE IS CHECKED HERE, not only at the gate. `tie_out` already fails on a
    document with no record — but it does so at `tax-compute` step 12.7, after
    the parse is over and the arithmetic is done. The same check at build time
    names the file while the agent is still looking at it, which is the whole
    point of deriving rather than assembling.
    """
    workspace = Path(workspace)
    inventory = source_inventory(workspace)
    if inventory.refused:
        raise ParseRecordError("Refused source entries: " + "; ".join(entry.diagnostic() for entry in inventory.refused))
    records = read_records(workspace)
    covered = {data["file"] for _, data in records}
    documents = _documents(workspace, inventory)

    missing = sorted(documents - covered)
    if missing:
        raise ParseRecordError(
            f"{len(missing)} file(s) in documents/ have no record: "
            f"{', '.join(redact(m) for m in missing)}. Every document is parsed "
            "or SKIPPED with a reason — a file with neither is the intake drop "
            "the tie-out gate exists to catch, and it fails there too, later.")
    phantom = sorted(covered - documents)
    if phantom:
        raise ParseRecordError(
            f"{len(phantom)} record(s) name a file that is not in documents/: "
            f"{', '.join(source_display_name(p) for p in phantom)}. A record for a document "
            "nobody supplied earns coverage credit for amounts with no source.")

    ledger = {"records": [_ledger_view(data) for _, data in records]}
    # Through the gate's loader one last time, as a WHOLE: the per-record checks
    # cannot see a duplicate `file` across two records, which is how one
    # document's amounts get counted twice while coverage still passes.
    try:
        load_ledger(ledger)
    except TieOutError as e:
        raise ParseRecordError(f"the derived ledger is not valid: {redact(e)}") from None
    return ledger


def _return_year(workspace: Path) -> object:
    """The year of the return, None before there is a readable profile. The tie-out takes it from the return."""
    try:
        profile = json.loads((workspace / "taxpayer_profile.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return profile.get("tax_year") if isinstance(profile, dict) else None


def _year_of_the_result(workspace: Path) -> object:
    """The year the gates take: of the computed return, and before there is one, of the profile. The profile can already be for the next year."""
    try:
        result = json.loads((workspace / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = None
    meta = result.get("meta") if isinstance(result, dict) else None
    return (meta.get("tax_year") if isinstance(meta, dict) else None) or _return_year(workspace)


# The boxes of a W-2 whose number alone says what they are, by the category that `tax-parse` gives them.
_W2_BOXES = {1: "wages", 2: "federal_withholding_w2", 3: "ss_wages", 4: "ss_tax_withheld", 5: "medicare_wages", 6: "medicare_tax_withheld",
             10: CARE_MONEY}
_ALWAYS_NEEDED = {"federal_withholding_w2", WITHHELD_1099, CARE_MONEY, W2_DEFERRAL, *source_reconciliation.INCOME_BOXES.values()}
_BOX_NUMBER = re.compile(r"\W*(?:box\W*)?(\d{1,2})(?!\w|[.,]\d)", re.IGNORECASE)
# The codes of box 12 for pay that shares the one yearly limit of a person. "12a" is a row and "12AA" a code; "12D" can be either.
_BOX_12 = re.compile(r"\W*(?:[Bb][Oo][Xx]\W*)?12([A-Za-z]{0,2})(?![A-Za-z\d])(?:\W+(?:[Cc]ode\W+)?([A-Z]{1,2})\b)?")
_A_CODE = re.compile(r"\W*(?:[Cc]ode\W+)?([A-Z]{1,2})\W*")
_CODED_AMOUNT = re.compile(r"\b([A-Z]{1,2})\b\D*(\d[\d,]*(?:\.\d+)?)")
_PLAN_NAME = re.compile(r"\b4\d\d[A-Za-z]?\s*\([a-z]\)(?:\(\d+\))?|\b4\d\d[a-z]\b")  # 401(k) is no amount
_BOX_12_CODES = {W2_DEFERRAL: ("D", "E", "F", "S", "AA", "BB"), W2_ROTH_DEFERRAL: ("AA", "BB"), W2_403B_DEFERRAL: ("E",)}
_FEDERAL_WITHHELD = re.compile(r"\bfederal\W+(?:income\W+)?(?:tax\W+)?withh", re.IGNORECASE)


def _number_of(value: object) -> float | None:
    try:
        number = float(str(value).replace(",", "").replace("$", "").strip())
    except ValueError:
        return None
    return number if math.isfinite(number) else None  # "nan" agreed with every amount


def _deferrals_in(boxes: dict, recorded: bool) -> dict[str, list[float]]:
    """What box 12 can hold for each category of pay put into a plan. An amount without a code counts as either, once the record has the category."""
    coded: list[tuple[str, float]] = []
    codes: dict[str, str] = {}
    bare: dict[str, float] = {}
    for label, value in boxes.items():
        if not (found := _BOX_12.match(str(label))):
            continue
        letters, code, amount = found[1], found[2], _number_of(value)
        if letters.lower() not in ("", "a", "b", "c", "d"):  # 12AA is a code, and 12a a row
            letters, code = "", letters.upper()
        # What tells one entry from another: "12a code" and "12a amount", or "Box 12 code 1" and "Box 12 amount 1".
        entry = letters.lower() + re.sub(r"code|amount|\W", "", str(label)[found.end():].lower())
        if amount is not None and code:
            coded.append((code, amount))
        elif amount is not None:
            bare[entry] = amount
        elif alone := _A_CODE.fullmatch(str(value)):
            codes[entry] = alone[1]
        else:
            coded += [(name, _number_of(printed) or 0.0) for name, printed in _CODED_AMOUNT.findall(_PLAN_NAME.sub(" ", str(value)))]
    coded += [(codes[entry], bare.pop(entry)) for entry in list(bare) if entry in codes]
    if not coded and not bare:
        return {}
    unknown = [amount for amount in bare.values() if amount]
    read = {}
    for category, names in _BOX_12_CODES.items():
        known = sum(amount for code, amount in coded if code in names)
        # An amount that nobody named can be this pay too. A record without the category must say so first.
        fewest = 1 if unknown and not recorded else 0
        read[category] = [round(known + sum(some), 2) for size in range(fewest, len(unknown) + 1) for some in combinations(unknown, size)]
    return read


def _numbers_of(boxes: dict) -> dict[str, float]:
    return {str(label): amount for label, value in boxes.items() if (amount := _number_of(value)) is not None}


def _read_in_boxes(record: dict) -> dict[str, list[float]]:
    """What the record read beside its boxes, by the category that each amount has: the totals that agree with it."""
    boxes, form = record.get("boxes"), str(record.get("form_type"))
    read: dict[str, list[float]] = {}
    if not isinstance(boxes, dict) or record.get("skipped"):
        return read
    amounts = _numbers_of(boxes)
    if _w2_form(form) is not None and not _is_w2c(form):
        for label, amount in amounts.items():
            if (number := _BOX_NUMBER.match(label)) and int(number[1]) in _W2_BOXES:
                read.setdefault(_W2_BOXES[int(number[1])], []).append(amount)
        read = {category: totals_of(some) for category, some in read.items()}  # two W-2s can stand in one file
        read |= _deferrals_in(boxes, W2_DEFERRAL in (record.get("key_boxes") or {}))
    elif "1099" in form:
        withheld = []
        for label, amount in amounts.items() if not record.get("misc_income") else ():  # its own check adds the tax withheld that stands beside box 4
            number, kind = source_reconciliation.LABEL_1099.match(label), source_reconciliation.FORM_1099.search(label) or source_reconciliation.FORM_1099.search(form)
            its_box = kind and number and number["box"] == ("6" if kind[0].upper().startswith("SSA") else "4")
            if its_box or _FEDERAL_WITHHELD.search(label):
                withheld.append((label, amount))
        if withheld:
            totals = [amount for label, amount in withheld if re.search(r"\btotal\b", label, re.IGNORECASE)]
            read[WITHHELD_1099] = totals or totals_of([amount for _, amount in withheld], copies=False)
        read |= source_reconciliation.income_of(source_reconciliation.boxes_of_1099(amounts.items(), form))
    return read


def _boxes_that_disagree(record: dict) -> list[str]:
    """The categories whose amount is not the one that the record itself read beside the box.

    A category that the record lost counts as 0 where the return needs it: pay, tax withheld, care money, pay put into a 401(k), interest, dividends, gains of
    a fund, money out of a retirement account and Social Security.
    Interest or dividends can be less than their box, such as those of a nominee. Then amount_parts has the box and what comes off."""
    key_boxes, read_by_person, parts = record.get("key_boxes") or {}, record.get("read_by_person") or [], record.get("amount_parts") or {}

    def takes_off(category: str, others: list[float]) -> bool:
        return category in source_reconciliation.INVESTMENT_INCOME and any(part < 0 and any(abs(part + other) < .01 for other in others) for part in parts.get(category, []))
    read = _read_in_boxes(record)
    others = [amount for box, amount in source_reconciliation.boxes_of_1099(_numbers_of(record["boxes"]).items(), str(record.get("form_type")))
              if box in source_reconciliation.NOT_TAKEN_OFF] if read else []
    return [category for category, amounts in read.items()
            if category not in read_by_person and (category in key_boxes or category in _ALWAYS_NEEDED)
            and (source_reconciliation.differs(category, amounts, key_boxes, parts, record.get("taken_off") or ()) or takes_off(category, others))]


# What tax the return owes or gets back comes from these. Each amount must stand beside the box that it was read from.
_BOUND = {"federal_withholding_w2", WITHHELD_1099, *source_reconciliation.INCOME_BOXES.values()}


def _amounts_without_a_box(record: dict) -> list[str]:
    """The material amounts of a Form W-2 or 1099 whose record does not keep the labelled box. On the IRS layout, a row of labels over a row of amounts, the
    text alone cannot say which amount is which."""
    form = str(record.get("form_type"))
    if record.get("skipped") or record.get("foreign") or _is_w2c(form) or not source_reconciliation.its_form_has_a_year(form) or not record["file"].lower().endswith(".pdf"):
        return []
    by_person, read = record.get("read_by_person") or [], _read_in_boxes(record)
    return [category for category, amount in (record.get("key_boxes") or {}).items() if amount and category in _BOUND and category not in read and category not in by_person]


def _boxes_of_another_sale_or_year(record: dict, year: object) -> list[str]:
    """Where the lots, or the year, are not those that the record itself read beside the boxes."""
    boxes, form, by_person = record.get("boxes"), str(record.get("form_type")), record.get("read_by_person") or []
    if not isinstance(boxes, dict) or record.get("skipped"):
        return []
    found = []
    if TAX_YEAR in by_person or record.get("foreign"):
        years = set()
    elif source_reconciliation.is_1099_g(form):
        years = source_reconciliation.years_beside_1099_g(boxes, record.get("key_boxes") or {})
    else:
        years = source_reconciliation.years_beside(boxes) if source_reconciliation.its_form_has_a_year(form) else set()
    if years and type(year) is int and year not in years:
        found.append(f"it is a form for {', '.join(map(str, sorted(years)))}, and the return is for {year}. Record it as skipped, with its source_form.tax_year")
    a_sale = record.get("broker_sales") or "B" in source_reconciliation.forms_in(" ".join([form, *map(str, boxes)]))
    if a_sale and "broker_sales" not in by_person and (
            lots := source_reconciliation.lots_beside_labels(record.get("broker_sales") or [], boxes.items())):
        found.append(f"the lots in broker_sales do not agree with {', '.join(lots)} that the record read. Read each sale again: its proceeds, its cost, and "
                     "whether it is short-term or long-term")
    return found


def _records_against_their_boxes(records: "list[tuple[Path, dict]]", year: object) -> list[str]:
    """Where a record contradicts the boxes that it read itself. No document is opened."""
    wrong = [f"{source_display_name(record['file'])}: the record read another amount beside the box of {', '.join(names)} than it has in key_boxes. "
             "Read the box again and correct the one that is wrong, or add it. When another amount takes away from interest or dividends, such as those of a "
             "nominee or a bond premium, record the box and that amount, with a minus, in amount_parts, and the reason in taken_off. Tax withheld, foreign tax and a penalty for an early "
             "withdrawal have their own lines and take nothing away" for _, record in records if (names := _boxes_that_disagree(record))]
    wrong += [f"{source_display_name(record['file'])}: {problem}" for _, record in records for problem in _boxes_of_another_sale_or_year(record, year)]
    return wrong


def _require_printed_amounts(workspace: Path) -> None:
    """The tie-out asks this again. Here the document is still open."""
    year = _return_year(workspace)
    records = read_records(workspace)
    wrong = _records_against_their_boxes(records, year)
    wrong += [f"{source_display_name(record['file'])}: the record does not keep the box of {', '.join(names)}. Read the document again, and write each box in "
              '`boxes` with its number and its amount as printed, such as "2a": "32,000.00". On a statement with several forms the label names its form, such as '
              '"1099-DIV box 1a"' for _, record in records if (names := _amounts_without_a_box(record))]
    if wrong:
        raise ParseRecordError("\n  ".join(wrong))
    ledger = load_ledger(build_ledger(workspace))
    unprinted, _ = unprinted_amounts(ledger, SourceText(workspace), year)
    if unprinted:
        raise ParseRecordError("\n  ".join(unprinted))


def ledger_drift(workspace: Path, ledger: "list[LedgerRecord]") -> str:
    """Where the saved ledger and the records differ, or where a record differs from its own boxes, or "".

    Every gate reads the ledger alone, so a box corrected in its record left the old
    refund ready to file. The ledger does not hold the boxes: a corrected box whose
    `key_boxes` amount stayed the old one looks like no change at all. That covers the boxes that `_read_in_boxes` knows, of a W-2
    and of most Forms 1099, and not Form 1098. A ledger row without
    a record is not a difference: a small ledger can be written by hand.
    """
    def figures(row: LedgerRecord) -> dict:
        return vars(row) | {"key_boxes": dict(row.key_boxes)}
    saved = {row.file: figures(row) for row in ledger}
    try:
        records = read_records(workspace)
        rows = [load_ledger({"records": [_ledger_view(data)]})[0] for _, data in records]
    except ParseRecordError as exc:
        return str(exc)
    changed = []
    for row in rows:
        old, new = saved.get(row.file), figures(row)
        if old != new:
            fields = ", ".join(key for key in new if old and old[key] != new[key]) or "no row in the ledger"
            changed.append(f"{source_display_name(row.file)} ({fields})")
    if not changed:
        if wrong := _records_against_their_boxes(records, _year_of_the_result(workspace)):
            return ("\n  ".join(wrong) + "\n  Then run `sh agents/lib/run.sh -m agents.lib.parse_records --build-ledger` and compute the return again.")
        return ""
    return (f"The record in summaries/ and {LEDGER_NAME} differ for {'; '.join(changed)}. Read the document again and correct the record if it is wrong. "
            "Then run `sh agents/lib/run.sh -m agents.lib.parse_records --build-ledger` and compute the return again.")


def write_ledger(workspace: Path) -> Path:
    workspace = Path(workspace)
    ledger = build_ledger(workspace)
    for record, _ in read_records(workspace):
        secure_path(record)  # an editor that replaces the file gives it the default mode
    path = workspace / LEDGER_NAME
    with atomic_path(path) as temp:
        Path(temp).write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    return path


def _main(argv: list) -> int:
    import argparse
    parser = argparse.ArgumentParser(
        prog="agents.lib.parse_records",
        description="Per-document parse records, and the ledger derived from them (V2).")
    add_workspace_argument(parser)
    parser.add_argument("--build-ledger", action="store_true",
                        help="derive parse_ledger.json from summaries/*.record.json")
    parser.add_argument("--check", action="store_true",
                        help="validate the records and the derived ledger, writing nothing")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if not exc.code else 1

    try:
        # The "is this a usable directory" refusal lives in `resolve_workspace`
        # now, with a message that names $TAX_WORKSPACE and where the path came
        # from — neither of which the local copy that stood here could say.
        workspace = resolve_workspace(args.workspace)
        hold_workspace(workspace, "parse_records")
    except WorkspaceError as e:
        print(f"Error: {redact(e)}", file=sys.stderr)
        return 1
    if not (args.build_ledger or args.check):
        parser.print_usage()
        return 1
    try:
        _require_printed_amounts(workspace)
        if args.check:
            ledger = build_ledger(workspace)
            print(f"{len(ledger['records'])} record(s) derive a valid ledger.")
        else:
            path = write_ledger(workspace)
            count = len(json.loads(path.read_text(encoding="utf-8"))["records"])
            # LEDGER_NAME, not `path.name`: the two are the same string and only
            # one of them is a constant. A runtime path in a message is what the
            # redaction sweep is for, and it does not know they are equal.
            print(f"Wrote {LEDGER_NAME} from {count} record(s).")
            once = [source_display_name(row.file) for row in load_ledger(build_ledger(workspace)) if not_read_twice(row)]
            if once:
                print(f"Read a second time before the final package (/tax-parse step 6.7): {', '.join(once)}")
    except ParseRecordError as e:
        print(f"BLOCKED: {redact(e)}", file=sys.stderr)
        # 2 is the gates' blocked code, and this IS the tie-out's coverage check
        # arriving early — the same failure, named at the document rather than
        # after the arithmetic.
        return 2
    except OSError as e:
        print(f"Error: {redact(e)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry
    sys.exit(_main(sys.argv[1:]))
