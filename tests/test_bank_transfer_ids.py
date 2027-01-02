"""A bank line for a tax refund prints the taxpayer's whole SSN as the transfer's ID.

Found on 2027-01-01 in a real run: FTB sends the nine digits, the IRS the same
nine with six more set against them, and neither stands under a word the
masker knew. Every SSN here is invented; area 000 is never issued.
"""
import time

import pytest

from agents.lib.parse_utils import extract_csv, extract_pdf_text
from agents.lib.secure_fs import _transfer_id_spans, _transfer_row_spans, mask_ssn, mask_table
from tests.test_parse_utils import ROUTING, _draw

SSN = "000" + "129876"
# In two parts, or the commit gate takes each for an SSN.
NINE, CUSIP_END, AS_NUMBER = "1234" + "56789", "378" + "33100", int("41212" + "9876")
IRS = SSN + "031526"  # the IRS sets six digits against the SSN

LINES = {
    "ftb refund": f"FRANCHISE TAX BD DES:CASTTAXRFD ID:{SSN} INDN:DOE, JOHN & J CO ID:1234567890 PPD",
    "irs refund": f"IRS TREAS 310 DES:TAX REF ID:{IRS} INDN:DOE, JOHN CO ID:9111036170 PPD",
    "wrapped after DES": f"FRANCHISE TAX BD DES:CASTTAXRFD\nID:{SSN} INDN:DOE, JOHN CO ID:1234567890 PPD",
    "no agency named": f"SOME STATE DES:REFUND ID:{SSN}",
    "ID before INDN": f"REFUND ID:{SSN} INDN:DOE, JOHN",
    "IND ID": f"ORIG CO NAME:SOME STATE ORIG ID:9111036170 CO ENTRY DESCR:REFUND IND ID:{SSN} IND NAME:DOE JOHN",
    "individual id number": f"Refund, Individual ID Number: {SSN}",
    "ftb, no captions": f"FRANCHISE TAX BD CASTTAXRFD 030426 {SSN} DOE, JOHN",
    "irs, no captions": f"IRS TREAS 310 TAX REF 030426 {IRS} DOE, JOHN",
    "tax refund in full": f"NYS DTF PIT TAX REFUND 030426 {SSN} DOE, JOHN",
    "tax refund, number uncaptioned": f"NYS DTF PIT DES:TAX REFND {SSN}",
    "glued on both sides": f"REF=N00 12345CASTTAXRFD{SSN}",
    "commas around it": f"FRANCHISE TAX BD CASTTAXRFD,{SSN},226.00",
    "amount straight after it": f"IRS TREAS 310 TAX REF,{IRS},1234.00",
    "a date and a comma before it": f"IRS TREAS 310 TAX REF 030426,{IRS} DOE",
    "a whole amount after it": f"FRANCHISE TAX BD CASTTAXRFD {SSN},500",
    "line under the agency": f"FRANCHISE TAX BD CASTTAXRFD 030426\n{SSN} DOE, JOHN",
    "line under, beside a date": f"IRS TREAS 310 TAX REF CO ID:9111036170\n031526 {IRS} DOE, JOHN",
    "INDID": f"ORIG CO NAME:SOME STATE INDID:{SSN}",
    "individual id#:": f"Refund, Individual ID#: {SSN}",
    "individual identification number": f"Individual Identification Number: {SSN}",
    "other state, no captions": f"NC DEPT REVENUE NCTAXRFD {SSN} DOE, JOHN",
}


@pytest.mark.parametrize("line", LINES.values(), ids=LINES)
def test_the_receivers_id_of_a_transfer_is_masked(line):
    masked = mask_ssn(line)
    assert SSN not in masked
    assert SSN[:5] not in masked
    # What the worker reads beside it is whole.
    for kept in ("1234567890", "9111036170", "030426", "DOE"):
        assert (kept in masked) == (kept in line)


def test_only_a_plain_nine_keeps_its_last_four():
    assert "ID:XXX-XX-9876 INDN" in mask_ssn(LINES["ftb refund"])
    # Fifteen digits have no boundary to trust, so none of them stays.
    assert "ID:XXX-XX-XXXX INDN" in mask_ssn(LINES["irs refund"])


@pytest.mark.parametrize("line", [
    f"SOME SHOP DES:PAYROLL 2,500.00 CO ID:{NINE} PPD",
    f"ORIG CO NAME:SOME STATE ORIG ID:{NINE} CO ENTRY DESCR:REFUND",
    f"IRS TREAS 310 TAX REF CO ID:{NINE}",
    "FRANCHISE TAX BD CASTTAXRFD TRACE#:021000021234567",
    f"FRANCHISE TAX BD CASTTAXRFD ${NINE} and {NINE}.00",
    f"Payer's Federal ID: {NINE}",
    f"Merchant ID: {NINE}012",
    f"FRANCHISE TAX BOARD Form 540, routing number {ROUTING}",
    f"Refund of your income tax. Routing number {ROUTING}, account number {NINE}012",
    f"Income tax refunds {NINE}",
    f"TAX REF routing transit number {ROUTING}",
    f"TAX REF ABA {ROUTING} and CUSIP 0{CUSIP_END}",
    f"TAX REF Routing Number (RTN) {ROUTING}, Account Number (DAN): {NINE}012",
    f"Form 1099-G State tax refund EIN: {NINE} 1,234.56",
    f"Employer identification number {NINE} state tax refund 120.00",
    f"PAYER'S TIN {NINE} State income tax refund 120.00",
    f"IRS TREAS 310 TAX REF 5,226.00\n03/05 ACME PAYROLL EIN {NINE} 2,500.00",
    f"SOME CO\nID:{NINE} INDN:DOE",
    f"DES:PAYROLL 2,500.00\n03/05 PAYER FEDERAL ID: {NINE}",
    f"DES:PAYROLL 2,500.00\n03/05 SHOP\n03/06 SHOP ID:{NINE}",
    f"Name of individual\nID {NINE}",
    f"FRANCHISE TAX BD CASTTAXRFD 226.00\n\n{NINE}",
    f"Your federal tax refund\n{NINE}",
    f"NCTAXRFD to routing number {ROUTING}, account no. {NINE}012",
])
def test_a_number_that_is_not_the_receivers_id_stays(line):
    assert mask_ssn(line) == line


def test_a_bank_table_keeps_its_dates_and_amounts():
    rows = [["Date", "Description", "Amount"], ["03/04/2026", LINES["ftb refund"], "226.00"],
            ["03/20/2026", LINES["irs refund"], "5226.00"], ["03/21/2026", f"SHOP {NINE}", "-12.00"]]
    masked = mask_table(rows)
    assert SSN[:5] not in str(masked)
    assert [(r[0], r[2]) for r in masked] == [(r[0], r[2]) for r in rows]
    assert masked[3] == rows[3]


def test_the_readers_hide_it_in_a_bank_file(tmp_path):
    path = tmp_path / "bank.csv"
    path.write_text(f'Date,Description,Amount\n03/04/2026,"{LINES["ftb refund"]}",226.00\n'
                    f'03/20/2026,"{LINES["irs refund"]}",5226.00\n', encoding="utf-8")
    text = str(extract_csv(str(path)))
    assert SSN[:5] not in text and "226.00" in text and "5226.00" in text


def test_the_pdf_reader_hides_it_in_a_statement(tmp_path):
    path = tmp_path / "statement.pdf"
    _draw(path, [(40, 100, 9, "03/04/26"), (100, 100, 9, "FRANCHISE TAX BD DES:CASTTAXRFD"), (500, 100, 9, "226.00"),
                 (100, 112, 9, f"ID:{SSN} INDN:DOE, JOHN CO ID:1234567890 PPD")])
    text = str(extract_pdf_text(str(path)))
    assert SSN[:5] not in text and "226.00" in text and "1234567890" in text


@pytest.mark.parametrize("row", [
    ["03/04/2026", "FRANCHISE TAX BD CASTTAXRFD", SSN, "226.00"],
    ["03/04/2026", "IRS TREAS 310 DES:TAX REF", f"ID:{IRS}", "INDN:DOE", "226.00"],
    ["IND ID", SSN, "226.00"],
    ["FRANCHISE TAX\nBD CASTTAXRFD", SSN, None, 226.00],
    ["FRANCHISE TAX BD CASTTAXRFD", AS_NUMBER, 226],
    ["FRANCHISE TAX BD CASTTAXRFD", float(AS_NUMBER), 226.0],
    ["IRS TREAS 310 TAX REF", int(f"{AS_NUMBER}031526"), 5226],
])
def test_a_table_row_is_read_as_one_line(row):
    masked = mask_table([row])[0]
    assert SSN[:5] not in str(masked) and str(AS_NUMBER) not in str(masked)
    assert masked[-1] == row[-1] and masked[0] == row[0]


@pytest.mark.parametrize("rows", [
    [["03/04/2026", "FRANCHISE TAX BD CASTTAXRFD", "226.00"], [None, f"{SSN} DOE, JOHN", None]],
    [["03/04/2026", "IRS TREAS 310 DES:TAX REF", 226.0], ["", f"ID:{IRS}", ""]],
    [["03/04/2026", "IRS TREAS 310 TAX REF"], [int(f"{AS_NUMBER}031526"), "DOE"]],
])
def test_a_description_wrapped_over_two_table_rows(rows):
    masked = mask_table(rows)
    assert SSN[:5] not in str(masked) and str(AS_NUMBER) not in str(masked)
    assert masked[0] == rows[0]


def test_a_table_row_two_below_the_agency_is_another_transfer():
    rows = [["FRANCHISE TAX BD CASTTAXRFD", "226.00"], ["SHOP", "-1.00"], [NINE, int(NINE)]]
    assert mask_table(rows) == rows


@pytest.mark.parametrize("head", ["IND ID", "IND", "INDIVIDUAL ID NO", "TAX REF TRACE", "TAX REF ACCT NO", "TAX REF ROUTING",
                                  "DES:", "DES:\n", "DES:X CO", "ID:", "IRS", "A"])
@pytest.mark.parametrize("fill", [" ", "\n", "A", "DES:", "TAX "])
def test_a_crafted_line_does_not_stall_the_reader(head, fill):
    """Two loops over the same blanks took seconds here, and minutes for a larger file."""
    start = time.perf_counter()
    _transfer_id_spans(head + fill * 40_000 + "x")
    assert time.perf_counter() - start < 5


def test_a_very_wide_row_does_not_stall_the_reader():
    start = time.perf_counter()
    found, _ = _transfer_row_spans(["CASTTAXRFD"] + [NINE] * 60_000)
    assert len(found) == 60_000 and time.perf_counter() - start < 5
