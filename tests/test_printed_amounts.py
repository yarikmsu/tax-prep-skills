"""Each recorded amount must be printed in its own document.

Every other gate starts from the record, so a digit read wrong passed them all:
$24,000 of withholding read as $42,000 raised the refund by $18,000 with exit 0.
"""

import datetime
import hashlib
import json
import subprocess
import time

import openpyxl
import pytest

from agents.lib import parse_records, parse_utils
from agents.lib import tie_out as T
from evals import ca_filing_2025 as filing
from evals.fixture import _document

W2_LINES = [("1 Wages", "138,000.00"), ("2 Federal income tax withheld", "24,000.00"),
            ("17 State income tax", "9,800.00")]
W2_BOXES = {"wages": 138000.0, "federal_withholding_w2": 24000.0, "state_withholding_ca": 9800.0}


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "documents").mkdir()
    return tmp_path


def _record(name="w2.pdf", **fields):
    record = {"doc_id": name.split(".")[0], "file": f"documents/{name}", "form_type": "W-2", "payer": "Acme",
              "person": "primary", "key_boxes": W2_BOXES}
    return record | fields


def _review(workspace, *records):
    ledger = T.load_ledger({"records": list(records)})
    return T.unprinted_amounts(ledger, parse_utils.SourceText(workspace))


def _w2(workspace, lines=W2_LINES):
    _document(workspace / "documents/w2.pdf", "Form W-2", lines)


def _scan(path, *pages, heading=""):
    """A page that is one picture: no text layer, as a phone photo saved to PDF. `pages` go before it:
    a page of text, or None for a blank page."""
    from PIL import Image
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas
    page = canvas.Canvas(str(path))
    for text in pages:
        page.drawString(50, 700, text or "")
        page.showPage()
    page.drawString(50, 750, heading)
    page.drawImage(ImageReader(Image.new("RGB", (40, 60), "gray")), 50, 50, 400, 600)
    page.save()


def test_amounts_the_document_prints_pass(workspace):
    _w2(workspace)
    assert _review(workspace, _record()) == ([], [])


@pytest.mark.parametrize("category, misread", [
    ("wages", 118000.0), ("wages", 13800.0), ("federal_withholding_w2", 42000.0), ("state_withholding_ca", 9800.5)])
def test_an_amount_the_document_does_not_print_stops_and_names_document_and_category(workspace, category, misread):
    _w2(workspace)
    (stop,), notes = _review(workspace, _record(key_boxes=W2_BOXES | {category: misread}))
    assert "w2.pdf" in stop and category in stop and not notes
    assert all(other not in stop for other in W2_BOXES if other != category)
    assert "138" not in stop and str(int(misread)) not in stop, "a message never prints an amount"


@pytest.mark.parametrize("printed", ["138,000.00", "138000", "$138,000", "(138,000.00)", "137,999.60", "138,000 00"])
def test_the_ways_a_document_prints_one_amount(workspace, printed):
    _w2(workspace, [("1 Wages", printed)])
    assert _review(workspace, _record(key_boxes={"wages": 138000.0})) == ([], [])


def test_cents_printed_in_a_column_of_their_own(workspace):
    _w2(workspace, [("1 Wages", "138,000 37")])
    assert _review(workspace, _record(key_boxes={"wages": 138000.37})) == ([], [])


def test_cents_without_a_leading_zero(workspace):
    _w2(workspace, [("Interest", "$.37")])
    assert _review(workspace, INTEREST | {"file": "documents/w2.pdf", "key_boxes": {"taxable_interest": .37}}) == ([], [])


def test_dot_leaders_belong_to_no_amount():
    assert 2400000 in parse_utils._printed_numbers("Total dividends......24,000.00")


def test_a_zero_needs_no_print(workspace):
    _w2(workspace, [("1 Wages", "138,000.00")])
    assert _review(workspace, _record(key_boxes={"wages": 138000.0, "federal_withholding_w2": 0})) == ([], [])


# Sums ----------------------------------------------------------------------

INTEREST = _record("bank.pdf", form_type="1099-INT", key_boxes={"taxable_interest": 1250.0})


def _bank(workspace, *amounts):
    _document(workspace / "documents/bank.pdf", "Form 1099-INT", [(f"Box {n}", a) for n, a in enumerate(amounts, 1)])


def test_a_sum_names_its_printed_parts(workspace):
    _bank(workspace, "1,000.00", "250.00")
    (stop,), _ = _review(workspace, INTEREST)
    assert "amount_parts" in stop
    assert _review(workspace, INTEREST | {"amount_parts": {"taxable_interest": [1000, 250]}}) == ([], [])


def test_a_part_the_document_does_not_print_stops(workspace):
    _bank(workspace, "1,000.00", "520.00")
    (stop,), _ = _review(workspace, INTEREST | {"amount_parts": {"taxable_interest": [1000, 250]}})
    assert "taxable_interest" in stop


def test_a_negative_part_may_be_printed_in_another_document(workspace):
    """Form 5498-SA reports what the W-2 box 12 W already holds."""
    _w2(workspace, [("1 Wages", "138,000.00"), ("12 W", "2,000.00")])
    _document(workspace / "documents/hsa.pdf", "Form 5498-SA", [("2 Contributions", "4,300.00")])
    w2 = _record(key_boxes={"wages": 138000.0, "hsa_contributions": 2000.0})
    hsa = _record("hsa.pdf", form_type="5498-SA", key_boxes={"hsa_contributions": 2300.0},
                  amount_parts={"hsa_contributions": [4300, -2000]})
    assert _review(workspace, w2, hsa) == ([], [])
    assert _review(workspace, w2, hsa | {"amount_parts": {"hsa_contributions": [4300, -1500, -500]}})[0]


@pytest.mark.parametrize("parts, said", [
    ({"taxable_interest": [1000, 200]}, "add up"), ({"taxable_interest": [1250]}, "two"),
    ({"taxable_interest": [1250, float("nan")]}, "finite"), ({"wages": [1, 2]}, "key_boxes"), ([1000, 250], "object")])
def test_a_wrong_list_of_parts_is_refused_when_the_record_is_written(parts, said):
    with pytest.raises(T.TieOutError, match=said):
        T.load_ledger({"records": [INTEREST | {"amount_parts": parts}]})


def test_withholding_for_two_states_uses_the_breakdown_the_record_holds(workspace):
    _w2(workspace, [("1 Wages", "138,000.00"), ("17 OR", "700.00"), ("17 AZ", "300.00")])
    record = _record(key_boxes={"wages": 138000.0, "other_state_withholding": 1000.0},
                     other_state_withholding_by_state={"OR": 700.0, "AZ": 300.0})
    assert _review(workspace, record) == ([], [])
    record["other_state_withholding_by_state"] = {"OR": 600.0, "AZ": 400.0}
    assert "other_state_withholding" in _review(workspace, record)[0][0]


# Broker lots ---------------------------------------------------------------

def _lot(name, proceeds, basis, **fields):
    return {"broker_account": "a", "sale_id": name, "box": "D", "direct": True, "proceeds": proceeds,
            "reported_basis": basis} | fields


def _broker(lots, **fields):
    return _record("broker.pdf", form_type="1099-B", key_boxes={"capital_proceeds": sum(s["proceeds"] for s in lots)},
                   broker_sales=lots, **fields)


def _statement(workspace, *rows):
    _document(workspace / "documents/broker.pdf", "Form 1099-B", list(rows))


def test_lots_are_printed_and_their_total_needs_no_print(workspace):
    _statement(workspace, ("Lot 1", "10,000.00 5,500.00"), ("Lot 2", "3,000.00 2,000.00"))
    assert _review(workspace, _broker([_lot("1", 10000, 5500), _lot("2", 3000, 2000)])) == ([], [])


@pytest.mark.parametrize("lot", [_lot("1", 6000, 5500), _lot("1", 10000, 9500), _lot("1", 10000, 5500, wash_sale=100)])
def test_a_misread_lot_stops(workspace, lot):
    _statement(workspace, ("Lot 1", "10,000.00 5,500.00"))
    stops, _ = _review(workspace, _broker([lot]))
    assert any("broker_sales" in stop for stop in stops)


def test_a_subtotal_less_the_lots_listed_on_their_own(workspace):
    """The guide takes a lot with a wash sale out of the printed Box D subtotal."""
    _statement(workspace, ("Box D total", "50,000.00 41,000.00"), ("Lot 7", "2,000.00 2,600.00 wash 600.00"))
    lots = [_lot("box-d-total", 48000, 38400), _lot("7", 2000, 2600, direct=False, wash_sale=600)]
    assert _review(workspace, _broker(lots)) == ([], [])
    lots[0]["reported_basis"] = 34800
    assert "broker_sales" in _review(workspace, _broker(lots))[0][0]


def test_each_account_of_one_statement_may_print_its_own_subtotal(workspace):
    rows, lots = [], []
    for account, total in (("a", 50000), ("b", 70000)):
        rows += [(f"Account {account} Box D total", f"{total:,}.00 41,000.00"), (f"Lot {account}", "2,000.00 2,600.00 wash 600.00")]
        lots += [_lot("total", total - 2000, 38400, broker_account=account),
                 _lot("7", 2000, 2600, broker_account=account, direct=False, wash_sale=600)]
    _statement(workspace, *rows)
    assert _review(workspace, _broker(lots)) == ([], [])


def test_one_subtotal_may_cover_two_accounts(workspace):
    _statement(workspace, ("Box D total", "120,000.00 80,000.00"), ("Lot 7", "2,000.00 2,600.00"))
    lots = [_lot("total", 118000, 77400, broker_account="a"), _lot("7", 2000, 2600, broker_account="b")]
    assert _review(workspace, _broker(lots)) == ([], [])


def test_another_adjustment_is_looked_for_in_the_document_it_cites(workspace):
    _statement(workspace, ("Lot 1", "10,000.00 5,500.00"), ("Fee", "25.00"))
    fee = {"code": "E", "amount": -25, "doc_id": "broker", "sha256": "a" * 64, "reference": "fee"}
    assert _review(workspace, _broker([_lot("1", 10000, 5500, direct=False, other_adjustments=[fee])])) == ([], [])
    _, (note,) = _review(workspace, _broker([_lot("1", 10000, 5500, direct=False, other_adjustments=[fee | {"amount": -52}])]))
    assert "adjustment" in note


def test_a_corrected_basis_is_looked_for_in_the_document_it_cites(workspace):
    _statement(workspace, ("Lot 1", "10,000.00 0.00"))
    _document(workspace / "documents/supplement.pdf", "Supplement", [("Adjusted cost basis", "9,100.00")])
    supplement = _record("supplement.pdf", form_type="Supplement", source_sha256="a" * 64,
                         key_boxes={"employer_stock_basis_adjustment": 9100.0})
    lot = _lot("1", 10000, 0, direct=False, employer_stock=True, corrected_basis=9100,
               basis_evidence={"doc_id": "supplement", "sha256": "a" * 64, "reference": "lot 1"})
    assert _review(workspace, supplement, _broker([lot])) == ([], [])
    lot["corrected_basis"] = 9700
    _, (note,) = _review(workspace, supplement, _broker([lot]))
    assert "corrected basis" in note, "a basis worked out from shares and a price is shown, not refused"


# Books and spreadsheets ----------------------------------------------------

def test_a_spreadsheet_column_total_and_its_part_by_label(workspace):
    book = openpyxl.Workbook()
    for row in [("date", "kind", "amount"), ("2025-01-04", "supplies", 120.5), ("2025-02-04", "travel", 300),
                ("2025-03-04", "supplies", 79.5)]:
        book.active.append(row)
    book.save(workspace / "documents/book.xlsx")
    record = _record("book.xlsx", form_type="Schedule C expenses", key_boxes={}, source_sha256="a" * 64,
                     business_activity_id="trade", business_costs={
                         "supplies": {"category": "supplies", "amount": 200, "allowed": 200, "business_use": 1},
                         "travel": {"category": "travel", "amount": 300, "allowed": 300, "business_use": 1}})
    assert _review(workspace, record) == ([], [])
    record["business_costs"]["supplies"]["amount"] = 2000
    (stop,), _ = _review(workspace, record)
    assert "supplies" in stop and "travel" not in stop


def test_a_column_total_counts_its_negative_cells(workspace):
    (workspace / "documents/premiums.csv").write_text("month,premium\n1,500.00\n2,500.00\n3,(200.00)\n", encoding="utf-8")
    record = _record("premiums.csv", form_type="Health statement", key_boxes={"se_health_premiums": 800.0})
    assert _review(workspace, record) == ([], [])
    assert _review(workspace, record | {"key_boxes": {"se_health_premiums": 1200.0}})[0]


@pytest.mark.parametrize("rows, right, wrong", [
    ("Category,Paid\nbooks,100\npaper,200\nTotal,300\n", 300, 600),
    ("Category,2025\nbooks,100\npaper,200\n", 300, 2325),
    ("books,100\npaper,200\nSubtotal,300\nads,40\nink,10\nSubtotal,50\n", 350, 400),
    ("books,100\npaper,200\n,300\n", 300, 600),
    # Three payments with no name: the last is no total of the others.
    ("100\n200\n300\n", 600, 350),
    ("rent,2000\nrent,500\n", 2500, 2400),
    ("books,$   1,,200.00\npaper,$     300.00\n".replace(",,", ""), 1500, 1800),
    # A cost that only happens to equal the ones above it is still a cost.
    ("books,100\npaper,200\nTotal Wine shop,40\nads,340\n", 680, 340.5)])
def test_a_total_row_and_a_year_heading_are_not_added(workspace, rows, right, wrong):
    (workspace / "documents/book.csv").write_text(rows, encoding="utf-8")
    record = _record("book.csv", form_type="Health statement", key_boxes={"se_health_premiums": right})
    assert _review(workspace, record) == ([], [])
    assert _review(workspace, record | {"key_boxes": {"se_health_premiums": wrong}})[0]


def test_the_total_of_one_label_in_a_long_export(workspace, monkeypatch):
    """Its labels that stand once are thousands, and they must not crowd out the ones that repeat."""
    monkeypatch.setattr(parse_utils, "_LABEL_TOTALS", 10)
    names = [f"once {n}" if n < 20 else "supplies" if n % 2 else "travel" for n in range(1, 41)]
    rows = "".join(f"id{n},item {n},{name},{n}.25\n" for n, name in enumerate(names, 1))
    (workspace / "documents/book.csv").write_text(rows, encoding="utf-8")
    supplies = sum(n + .25 for n in range(21, 41, 2))
    record = _record("book.csv", form_type="Health statement", key_boxes={"se_health_premiums": supplies})
    assert _review(workspace, record) == ([], [])


def test_a_dated_payment_is_no_total_of_the_ones_above(workspace):
    book = openpyxl.Workbook()
    for day, amount in ((1, 100), (2, 200), (3, 300)):
        book.active.append([datetime.date(2025, 1, day), amount])
    book.save(workspace / "documents/book.xlsx")
    record = _record("book.xlsx", form_type="Health statement", key_boxes={"se_health_premiums": 600.0})
    assert _review(workspace, record) == ([], [])


def test_the_digital_part_of_a_statement_is_printed_too(workspace):
    _statement(workspace, ("Lot 1", "10,000.00 5,500.00"), ("Digital assets", "700.00"))
    record = _broker([_lot("1", 10000, 5500)], digital_proceeds=700)
    record["key_boxes"] = {"capital_proceeds": 10700.0}
    assert _review(workspace, record) == ([], [])
    record |= {"digital_proceeds": 7000, "key_boxes": {"capital_proceeds": 17000.0}}
    assert "capital_proceeds" in _review(workspace, record)[0][0]


def test_a_csv_receipts_book(workspace):
    (workspace / "documents/book.csv").write_text("id,amount\nr1,1200.00\nr2,\"$2,300.50\"\n", encoding="utf-8")
    receipts = [{"payment_id": "r1", "amount": 1200, "reported_by": []}, {"payment_id": "r2", "amount": 2300.5, "reported_by": []}]
    record = _record("book.csv", form_type="book", key_boxes={"self_employment_book_gross": 3500.5}, business_receipts=receipts)
    assert _review(workspace, record) == ([], [])


def test_a_1099k_split_adds_up_to_its_printed_gross(workspace):
    _document(workspace / "documents/k.pdf", "Form 1099-K", [("1a Gross amount", "12,000.00")])
    boxes = {"form_1099k_box_1a": 12000.0, "self_employment_gross": 9000.0, "personal_1099k": 3000.0}
    record = _record("k.pdf", form_type="1099-K", key_boxes=boxes)
    assert _review(workspace, record) == ([], [])
    assert _review(workspace, record | {"key_boxes": boxes | {"personal_1099k": 2000.0}})[0]


def test_a_hostile_file_neither_crashes_the_check_nor_keeps_it_busy(workspace):
    rows = ["9" * 400, " " * 20000 + "x", ",".join(["label", "1"] * 3000)]
    (workspace / "documents/w2.csv").write_text("\n".join(rows * 5) + "\n138000,24000,9800\n", encoding="utf-8")
    started = time.monotonic()
    assert _review(workspace, _record("w2.csv")) == ([], [])
    assert time.monotonic() - started < 5
    assert parse_utils._printed_numbers("9" * 400 + " 24,000.00") == {2400000}


# Amounts no document prints ------------------------------------------------

def test_a_computed_amount_is_a_note(workspace):
    _document(workspace / "documents/3921.pdf", "Form 3921", [("3 Strike", "5.00"), ("4 Value", "25.00"), ("5 Shares", "100")])
    stops, (note,) = _review(workspace, _record("3921.pdf", form_type="3921", key_boxes={"iso_bargain": 2000.0}))
    assert not stops and "iso_bargain" in note and "3921.pdf" in note


def test_a_foreign_statement_converted_to_dollars_is_a_note(workspace):
    _document(workspace / "documents/bank.pdf", "Jahressteuerbescheinigung", [("Zinsen", "1.000,00")])
    stops, (note,) = _review(workspace, INTEREST | {"foreign": True})
    assert not stops and "taxable_interest" in note


def test_a_share_of_a_printed_box_is_the_box_less_the_other_share(workspace):
    _document(workspace / "documents/misc.pdf", "Form 1099-G", [("Box 1", "10,000.00")])
    shares = {"state_refund_1099g": 6000.0, "taxable_interest": 4000.0}
    parts = {"state_refund_1099g": [10000, -4000], "taxable_interest": [10000, -6000]}
    record = _record("misc.pdf", form_type="statement", key_boxes=shares)
    assert "a share" in _review(workspace, record)[0][0]
    assert _review(workspace, record | {"amount_parts": parts}) == ([], [])
    # Half of a box cannot be its own other half.
    half = {"key_boxes": {"taxable_interest": 5000.0}, "amount_parts": {"taxable_interest": [10000, -5000]}}
    assert _review(workspace, record | half)[0]
    # All of a box can belong to a nominee. The box itself does not say so: the person does, and the PDFs name it.
    none = {"key_boxes": {"taxable_interest": 0}, "amount_parts": {"taxable_interest": [10000, -10000]}}
    assert "without a reason" in _review(workspace, record | none)[0][0]
    none["taken_off"] = {"taxable_interest": [{"amount": 10000, "reason": "nominee", "confirmed_by_person": True}]}
    stops, (note,) = _review(workspace, record | none)
    assert not stops and "all of taxable_interest was taken off as nominee: the person said so" in note
    assert _review(workspace, record | none | {"amount_parts": {"taxable_interest": [9999, -9999]},
                                               "taken_off": {"taxable_interest": [{"amount": 9999, "reason": "nominee", "confirmed_by_person": True}]}})[0]
    # 9,000 and 4,000 do not add up to the printed 10,000.
    wrong = {"state_refund_1099g": [13000, -4000], "taxable_interest": [10000, -6000]}
    assert _review(workspace, record | {"key_boxes": shares | {"state_refund_1099g": 9000.0}, "amount_parts": wrong})[0]


def test_two_sales_behind_one_1099k_total(workspace):
    """The guide wants one lot for each sale, and the form prints only their gross."""
    _document(workspace / "documents/broker.pdf", "Form 1099-K", [("1a Gross amount", "12,000.00")])
    record = _broker([_lot("1", 7000, 0), _lot("2", 5000, 0)])
    record |= {"form_type": "1099-K", "key_boxes": {"capital_proceeds": 12000.0, "form_1099k_box_1a": 12000.0}}
    assert not _review(workspace, record)[0]
    mixed = record | {"key_boxes": {"self_employment_gross": 5000.0, "capital_proceeds": 7000.0, "form_1099k_box_1a": 12000.0},
                      "broker_sales": [_lot("1", 4000, 0), _lot("2", 3000, 0)]}
    assert not _review(workspace, mixed)[0]
    # The form prints no basis, so a recorded one comes from somewhere else.
    assert "broker_sales" in _review(workspace, record | {"broker_sales": [_lot("1", 7000, 6500), _lot("2", 5000, 0)]})[0][0]
    record["broker_sales"][1]["proceeds"], record["key_boxes"]["capital_proceeds"] = 6000, 13000.0
    assert "broker_sales" in _review(workspace, record)[0][0]


def test_a_corrected_form_may_keep_a_box_of_the_form_it_replaces(workspace):
    """A Form W-2c that corrects box 2 does not print box 1 again."""
    _w2(workspace)
    _document(workspace / "documents/w2c.pdf", "Form W-2c", [("2 correct", "21,000.00")])
    old = _record(key_boxes={}, skipped="superseded", source_form={"tax_year": 2025, "superseded_by": "w2c"})
    new = _record("w2c.pdf", form_type="W-2c", key_boxes=W2_BOXES | {"federal_withholding_w2": 21000.0})
    stops, (note,) = _review(workspace, old, new)
    assert not stops and "wages, state_withholding_ca" in note and "federal" not in note
    assert _review(workspace, old, new | {"key_boxes": W2_BOXES | {"wages": 118000.0}})[0]
    # The replaced tax printed on the old form only is named, and any other corrected form prints every box again.
    assert "federal_withholding_w2" in _review(workspace, old, new | {"key_boxes": W2_BOXES})[1][0]
    _document(workspace / "documents/new.pdf", "Form 1099-INT", [("1 Interest", "9,000.00")])
    corrected = _record("new.pdf", doc_id="w2c", form_type="1099-INT", key_boxes={"taxable_interest": 24000.0})
    assert _review(workspace, old, corrected)[0]


# Documents with no readable text -------------------------------------------

def test_a_scan_stops_until_the_person_has_read_its_amounts(workspace):
    _scan(workspace / "documents/w2.pdf")
    (stop,), _ = _review(workspace, _record())
    assert "no readable text" in stop and "read_by_person" in stop
    (stop,), _ = _review(workspace, _record(read_by_person=["wages"]))
    assert "federal_withholding_w2" in stop
    stops, (note,) = _review(workspace, _record(read_by_person=list(W2_BOXES)))
    assert not stops and "w2.pdf" in note and "wages" in note


def test_a_scan_recorded_as_blank_or_foreign_still_needs_the_person(workspace):
    _scan(workspace / "documents/w2.pdf")
    blank = _record(key_boxes={}, w2_box_status={"1": "blank", "2": "blank"})
    assert "wages" in _review(workspace, blank)[0][0]
    assert not _review(workspace, blank | {"read_by_person": ["wages", "federal_withholding_w2"]})[0]
    foreign = _record(form_type="statement", key_boxes={"taxable_interest": 9400.0}, foreign=True)
    assert "the printed figures behind it" in _review(workspace, foreign)[0][0]
    # A box nobody could read is its own open item, and a person cannot confirm it.
    unread = _record(key_boxes={"wages": 138000.0}, read_by_person=["wages"], w2_box_status={"2": "unread"})
    assert not _review(workspace, unread)[0]
    with pytest.raises(T.TieOutError, match="read_by_person may only name"):
        _review(workspace, unread | {"read_by_person": ["wages", "federal_withholding_w2"]})


def test_an_amount_read_from_a_scan_can_be_subtracted_elsewhere(workspace):
    _scan(workspace / "documents/w2.pdf")
    _document(workspace / "documents/hsa.pdf", "Form 5498-SA", [("2 Contributions", "4,300.00")])
    w2 = _record(key_boxes={"hsa_contributions": 2000.0}, read_by_person=["hsa_contributions"])
    hsa = _record("hsa.pdf", form_type="5498-SA", key_boxes={"hsa_contributions": 2300.0},
                  amount_parts={"hsa_contributions": [4300, -2000]})
    assert not _review(workspace, w2, hsa)[0]


def test_a_document_that_cannot_be_opened_is_a_scan_too(workspace, capsys):
    (workspace / "documents/w2.pdf").write_bytes(b"%PDF-1.4 broken secret-name")
    (stop,), _ = _review(workspace, _record())
    assert "no readable text" in stop and "secret-name" not in stop + "".join(capsys.readouterr())


def test_a_skipped_scan_stops_until_the_person_has_looked_at_it(workspace):
    """A scanned W-2 was skipped as unreadable, and the final package said nothing."""
    _scan(workspace / "documents/w2.pdf")
    skipped = _record(key_boxes={}, skipped="no text could be read")
    (stop,), _ = _review(workspace, skipped)
    assert "w2.pdf" in stop and "skipped" in stop
    stops, (note,) = _review(workspace, skipped | {"read_by_person": ["skipped"]})
    assert not stops and "w2.pdf" in note


def test_a_picture_behind_a_page_of_text(workspace):
    """A letter with a date on page 1, and the W-2 as a picture on page 2."""
    _scan(workspace / "documents/w2.pdf", "Letter of January 31, 2026")
    (stop,), _ = _review(workspace, _record(key_boxes={}, skipped="a letter"))
    assert "page 2" in stop
    stops, (note,) = _review(workspace, _record(form_type="statement", key_boxes={"taxable_interest": 31.0}))
    assert not stops and "page 2" in note


def test_a_blank_page_is_not_a_picture(workspace):
    from reportlab.pdfgen import canvas
    page = canvas.Canvas(str(workspace / "documents/w2.pdf"))
    page.drawString(50, 700, "This letter only says that the bank has a new address and a new name")
    page.showPage()
    page.showPage()
    page.save()
    assert _review(workspace, _record(key_boxes={}, skipped="a letter")) == ([], [])


@pytest.mark.parametrize("link", ["duplicate_of", "superseded_by"])
def test_a_scanned_copy_that_names_the_form_it_repeats_is_no_question(workspace, link):
    _w2(workspace)
    _scan(workspace / "documents/copy.pdf")
    copy = _record("copy.pdf", key_boxes={}, skipped="copy", source_form={"tax_year": 2025, link: "w2"})
    assert _review(workspace, _record(), copy) == ([], [])
    assert _review(workspace, copy)[0], "the record that holds its amounts is not there"


def test_a_scan_said_to_be_in_another_form_is_a_question(workspace):
    """Nothing shows what a page without text holds, so only an exact copy or a replaced form goes unasked."""
    _w2(workspace)
    _scan(workspace / "documents/copy.pdf")
    link = {"tax_year": 2025, "included_in": "w2"}
    copy = _record("copy.pdf", form_type="1099-MISC", key_boxes={}, skipped="in the other", source_form=link)
    assert _review(workspace, _record(), copy)[0]


def test_a_picture_under_a_long_heading(workspace):
    _scan(workspace / "documents/w2.pdf", heading="Scanned with the free version of a well known app for phones and tablets")
    (stop,), _ = _review(workspace, _record(key_boxes={}, skipped="a letter"))
    assert "page 1" in stop


def test_a_long_statement_is_read_in_slices(workspace, monkeypatch):
    _w2(workspace)
    real, asked = parse_utils.extract_pdf_text, []
    monkeypatch.setattr(parse_utils, "PAGES_AT_ONCE", 1)
    monkeypatch.setattr(parse_utils, "extract_pdf_text", lambda *a, **k: asked.append(k["pages"]) or real(*a, **k))
    _scan(workspace / "documents/long.pdf", "1,000.00", "250.00")
    record = _record("long.pdf", form_type="1099-INT", key_boxes={"taxable_interest": 250.0})
    assert not _review(workspace, record)[0]
    assert asked == [[0], [1], [2]]


def test_a_workbook_no_locked_parser_reads_is_not_called_a_scan(workspace, monkeypatch):
    openpyxl.Workbook().save(workspace / "documents/book.xlsx")
    monkeypatch.setattr(parse_utils, "_off_lock_parsers", lambda: "openpyxl 0.0 is not the pinned version")
    (stop,), _ = _review(workspace, _record("book.xlsx", form_type="Health statement", key_boxes={"se_health_premiums": 1.0}))
    assert "pinned" in stop and "scan" not in stop


def test_a_skipped_document_with_text_is_not_looked_at(workspace):
    _w2(workspace)
    assert _review(workspace, _record(key_boxes={}, skipped="a second copy")) == ([], [])


@pytest.mark.parametrize("value, said", [("wages", "list"), (["ordinary_dividends"], "key_boxes"), (["skipped"], "skipped")])
def test_a_wrong_read_by_person_is_refused_when_the_record_is_written(value, said):
    with pytest.raises(T.TieOutError, match=said):
        T.load_ledger({"records": [_record(read_by_person=value)]})


# The commands --------------------------------------------------------------

@pytest.fixture
def household(tmp_path):
    filing.make_workspace(tmp_path)
    filing.compute(tmp_path)
    return tmp_path


def _misread(workspace, doc_id, change):
    for path in (workspace / f"summaries/{doc_id}.record.json", workspace / "parse_ledger.json"):
        data = filing.read_json(path)
        change(next((r for r in data.get("records", []) if r["doc_id"] == doc_id), data))
        filing.write_json(path, data)


def test_the_tie_out_stops_on_a_misread_box(household):
    """The return is computed from the same misread, and the record has it beside the box too, so every other check agrees."""
    def misread(row):
        row["key_boxes"].update(federal_withholding_w2=42000.0)
        if "boxes" in row:  # the ledger does not keep them
            (label,) = [label for label in row["boxes"] if parse_records._read_in_boxes(row | {"boxes": {label: 1.0}}).get("federal_withholding_w2")]
            row["boxes"][label] = 42000.0
    _misread(household, "w2-one", misread)
    filing.run(household, "return_builder")
    assert filing.read_json(household / "result.json")["form_1040"]["line_25a_w2_withholding"] == 42000
    report = json.loads(filing.run(household, "tie_out", "--json", expected=2))
    assert all(check["ok"] for check in report["sum_checks"])
    (stop,) = report["unprinted_amounts"]
    assert "w2-one.pdf" in stop and "federal_withholding_w2" in stop
    assert stop in (household / "summaries/_tie_out.md").read_text(encoding="utf-8")


def test_the_ledger_is_not_built_from_a_misread_box(household):
    """The first stop: the person who can look at the document again is still there."""
    before = (household / "parse_ledger.json").read_bytes()
    path = household / "summaries/w2-one.record.json"
    record = filing.read_json(path)
    record["key_boxes"]["wages"] = 118000.0
    filing.write_json(path, record)
    said = filing.run(household, "parse_records", "--build-ledger", expected=2)
    assert "w2-one.pdf" in said and "wages" in said
    assert (household / "parse_ledger.json").read_bytes() == before


def test_amounts_the_person_read_are_named_in_the_receipt(household):
    source = household / "documents/w2-one.pdf"
    _scan(source)
    digest = parse_utils.sha256(source.read_bytes()).hexdigest()
    _misread(household, "w2-one", lambda r: r.update(source_sha256=digest, read_by_person=list(r["key_boxes"])))
    report = json.loads(filing.run(household, "tie_out", "--json"))
    (note,) = [n for n in report["source_disclosures"] if "w2-one.pdf" in n]
    receipt = filing.read_json(household / "validation_receipt.json")
    assert note in receipt["gates"]["tie_out"]["disclosures"]


def test_the_last_command_says_that_the_tie_out_left_points_to_check(household):
    """A box of $10,000 or more without a second read was named only in a report nobody opened."""
    said = filing.run(household, "finalize")
    assert "tie-out left" in said and "summaries/_tie_out.md" in said
    assert "138" not in said, "the report holds amounts, so only the number of points is printed"


def test_the_extractor_says_that_a_page_has_no_text(household):
    _scan(household / "documents/photo.pdf")
    command = ["sh", "agents/lib/run.sh", "agents/lib/parse_utils.py", "--workspace", str(household), "extract"]
    scan, text = (subprocess.run([*command, str(household / f"documents/{name}.pdf"), "--with-source-digest"], cwd=filing.ROOT,
                                 capture_output=True, text=True, timeout=60) for name in ("photo", "w2-one"))
    assert scan.returncode == 0 and "no readable text" in scan.stderr and "a photo or a scan" in scan.stderr
    assert "no readable text" not in text.stderr
    assert json.loads(scan.stdout)["data"] == {"0": ""}, "the note stays out of the JSON"


OLD = {"key_boxes": {}, "skipped": "last year's form", "source_form": {"tax_year": 2024}}


def _year_review(workspace, record, year=2025):
    return T.unprinted_amounts(T.load_ledger({"records": [record]}), parse_utils.SourceText(workspace), year)


@pytest.mark.parametrize("title, stops", [
    ("Form W-2 - 2024", False), ("Form W-2 - 2025", True), ("Form W-2 no. 120245", True),
    ("Form W-2 - 2025 (Rev. January 2024)", True), ("Form W-2 for 20 24", True), ("Form W-2 for 20 25 (Rev. January 2024)", True),
    ("Form W-2, 2024 to 12/31/25", True), ("Form W-2, fee 2024.50", True), ("Form W-2, fee 2,024", True), ("Form W-2, no. 25, 2024", False)])
def test_a_form_left_out_for_its_year_prints_only_that_year(workspace, title, stops):
    """Else a typed year could drop a real second W-2. What the text cannot show, the person says."""
    _document(workspace / "documents/w2.pdf", title, W2_LINES)
    said, notes = _year_review(workspace, _record(**OLD))
    assert bool(said) is stops and not notes and all("skipped as a form for 2024" in line for line in said)
    said, notes = _year_review(workspace, _record(**OLD, read_by_person=["skipped"]))
    assert not said and bool(notes) is stops and all("the person says" in line for line in notes)


def test_only_another_year_is_asked_about(workspace):
    _document(workspace / "documents/w2.pdf", "Notice", W2_LINES)
    assert _year_review(workspace, _record(**OLD | {"source_form": {"tax_year": 2025}})) == ([], [])
    assert _year_review(workspace, _record(**OLD | {"source_form": {}})) == ([], [])
    assert _year_review(workspace, _record(**OLD), None)[0], "with no year of the return the PDF must still print its own"


def test_a_photo_beside_an_unclear_year_is_asked_about_too(workspace):
    _scan(workspace / "documents/w2.pdf", "Form W-2 2024 and 2025: wages of 138,000.00 and tax withheld of 24,000.00 for the year")
    said, _ = _year_review(workspace, _record(**OLD))
    assert len(said) == 1 and "page 2 is a photo or a scan" in said[0]
    _, notes = _year_review(workspace, _record(**OLD, read_by_person=["skipped"]))
    assert "page 2 is a photo or a scan" in notes[0]


def test_a_table_left_out_for_its_year_needs_the_person(workspace):
    (workspace / "documents/w2.csv").write_text("wages,100\n", encoding="utf-8")
    assert _year_review(workspace, _record("w2.csv", **OLD))[0]
    assert not _year_review(workspace, _record("w2.csv", **OLD, read_by_person=["skipped"]))[0]


def test_the_ledger_and_the_tie_out_ask_for_the_year(workspace):
    _document(workspace / "documents/w2.pdf", "Form W-2 - 2025", W2_LINES)
    record = _record(**OLD, source_sha256=hashlib.sha256((workspace / "documents/w2.pdf").read_bytes()).hexdigest())
    report = T.evaluate(T.load_ledger({"records": [record]}), {"meta": {"tax_year": 2025}}, ["documents/w2.pdf"], source_workspace=workspace)
    assert "skipped as a form for 2024" in str(report.to_dict() if hasattr(report, "to_dict") else report)
    parse_records.write_record(workspace, record)
    (workspace / "taxpayer_profile.json").write_text('{"tax_year": 2025}')
    with pytest.raises(parse_records.ParseRecordError, match="skipped as a form for 2024"):
        parse_records._require_printed_amounts(workspace)
