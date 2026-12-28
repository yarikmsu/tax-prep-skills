"""What a source document says beside its own box labels: the amounts, the term of each sale and the year of the form.

A misreading that every record repeats agrees with every record. Only the paper disagrees with it. The build of the ledger holds these rules to the
`boxes` that the reader wrote down, and the tie-out holds them to the text of the PDF. A paper that shows no label beside an amount proves nothing
here, and stops nothing.
"""
from __future__ import annotations

import datetime
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from itertools import combinations

import agents.lib  # noqa: F401 — enforce the workspace interpreter on direct execution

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


def captioned(text: str) -> Labelled:
    """The amounts that a page prints on one line with their own box number and label. A form that prints its amounts under a row of labels gives none."""
    return [(box, (-1 if sign else 1) * float(amount.replace(",", ""))) for box, pattern in _CAPTIONED.items() for sign, amount in pattern.findall(text)]


def differs(category: str, amounts: list[float], key_boxes: dict, parts: dict) -> bool:
    """Whether a recorded amount is none of those that its boxes come to. Interest or dividends can be less than their box: then amount_parts has the box."""
    listed = parts.get(category, []) if category in INVESTMENT_INCOME else []
    recorded = sum(part for part in listed if part > 0) if listed else key_boxes.get(category, 0)
    return all(abs(amount - recorded) > 1 for amount in amounts)


def income_beside_labels(text: str, key_boxes: dict, parts: dict) -> list[str]:
    """The categories whose recorded amount is not the one that the text prints beside the box. A category that the record lost counts as 0."""
    read = income_of(captioned(text))
    if bonds := key_boxes.get("us_obligation_interest"):  # box 3 can stand in a layout that shows no label beside its amount
        read = {name: [*amounts, *(amount + bonds for amount in amounts)] if name == "taxable_interest" else amounts for name, amounts in read.items()}
    if (listed := parts.get("taxable_interest")) and "taxable_interest" in read and "OID" in forms_in(text):  # its boxes can stand in a table without labels
        some = {0.0, *listed, *_sums_of(listed[:10])}
        if any(abs(amount - part) <= 1 for amount in read["taxable_interest"] for part in some):
            read.pop("taxable_interest")
    return [category for category, amounts in read.items() if differs(category, amounts, key_boxes, parts)]


# The year of the form itself. A date of revision, of a purchase or of a payment is not one.
_YEAR = r"(20\s?\d\d)(?![\d,.]\d|\d)"
_FORM_NAME = r"(?:form\s+)?(?:W-?2G?c?|SSA-?1099|1099|1098)(?:-(?:INT|DIV|OID|R|B|G|MISC|NEC|K|DA|SA|Q|E|T))?"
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


def _term_between(bought: datetime.date, sold: datetime.date) -> str:
    """Long is more than one year: from the day after the purchase to the day of the sale."""
    try:
        year_later = bought.replace(year=bought.year + 1)
    except ValueError:  # February 29
        year_later = datetime.date(bought.year + 1, 2, 28)
    return "long" if sold > year_later else "short"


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


def lots_beside_labels(sales: list[dict], boxes: Iterable[tuple[str, object]]) -> list[str]:
    """What the lots say otherwise than the labelled boxes of a Form 1099-B: an amount, or the term."""
    printed: dict[str, list[float]] = defaultdict(list)
    dates: dict[str, list[datetime.date]] = defaultdict(list)
    terms: set[str] = set()
    for label, value in boxes:
        label, value = str(label), str(value)
        if _TERM_LABEL.match(label) or _TERM_LABEL.search(label) and not _LOT_LABEL.match(label):
            terms |= said if len(said := _terms_in(value)) == 1 else set()
        elif box := _LOT_LABEL.match(label):
            if box[1].lower() in ("1b", "1c"):
                dates[box[1].lower()] += _dates_in(value)
            elif re.fullmatch(r"\s*-?\$?\s*[\d,]*\.?\d+\s*", value):
                printed[box[1].lower()].append(float(re.sub(r"[$,\s]", "", value)))
    if not terms and len(dates["1b"]) == len(dates["1c"]) == 1:  # the paper's own box 2 comes first: an inherited share is long from the first day
        terms = {_term_between(dates["1b"][0], dates["1c"][0])}
    wrong = _columns_that_differ(sales, printed)
    if terms and not {_term_of(sale) for sale in sales} <= terms:
        wrong.append(TERM_BOX)
    return wrong


def _cents(value: float) -> int:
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
    found = [(cost, wash) for i, cost in enumerate(others) if cost for j, gain in enumerate(others) if j > i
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
    rows: list[tuple[list[int], list[int], set[str]]] = []
    labelled: set[str] = set()
    heading: set[str] = set()
    for line in text.splitlines():
        amounts = [_cents(float(amount.replace(",", ""))) for amount in _ROW_AMOUNT.findall(line)]
        said, dates = _terms_in(line), _dates_in(line)
        if re.search(r"holding period|applicable check", line, re.IGNORECASE) and len(said) == 1:
            labelled |= said
        elif not amounts:
            heading = _heading(line, heading)
        elif len(amounts) >= 2 and dates or len(amounts) >= 3:
            # The broker's own word comes before the dates: an inherited share is long from the first day.
            term = said if len(said) == 1 else heading or ({_term_between(min(dates), max(dates))} if len(dates) == 2 else set())
            rows.append((amounts, [_cents(float(amount.replace(",", ""))) for amount in _WASH_MARK.findall(line)], term))
    for sale, proceeds, basis, wash in zip(sales, *(_column(sales, name) for name in ("proceeds", "reported_basis", "wash_sale")), strict=True):
        its_rows = [row for row in rows if proceeds and _near(_cents(proceeds), row[0])]
        shown = set().union(*(terms for _, _, terms in its_rows)) or labelled
        if shown and _term_of(sale) not in shown:
            wrong.append(TERM_BOX)
        # Boxes A, D, G and J are for a cost that the broker reports, so its row has one, also when it is 0.00.
        if its_rows and (basis or sale.get("box") in ("A", "D", "G", "J")):
            found = [_row_problems(next(a for a in amounts if _near(_cents(proceeds), [a])), _cents(basis), _cents(wash), amounts, marked) for amounts, marked, _ in its_rows]
            wrong += [] if set() in found else [WASH_BOX] if {WASH_BOX} in found else [COST_BOX]
    return list(dict.fromkeys(wrong))
