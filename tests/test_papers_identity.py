"""The papers of a checking agent leave out what identifies the household and what no line of a return needs."""

import json

import pytest

from agents.lib import review_findings
from evals import software_returns
from evals.fixture import _document
from evals.households import CASES

PROFILE = {"primary": {"first_name": "Alex", "middle_name": "James", "last_name": "Rivera"},
           "spouse": {"first_name": "Sam", "last_name": "Rivera"},
           "dependents": [{"first_name": "Kim", "last_name": "Rivera-Stone"}],
           "address": {"street": "4821 N Maple Creek Street, Apt 4", "city": "San Jose", "state": "CA", "zip": "95112"}}


def _hidden(text, profile=PROFILE):
    return review_findings._without_identity(text, profile)


def _named(last, first="Alex"):
    return {"primary": {"first_name": first, "last_name": last}}


@pytest.mark.parametrize("given, left", [
    ("Alex Rivera", "Alex [name]"),
    ("ALEX J RIVERA", "ALEX [name]"),
    ("Alex James Rivera Suff.", "Alex [name] Suff."),
    ("Alex J. Rivera", "Alex [name]"),
    ("RIVERA, ALEX J", "[name], ALEX J"),
    ("RIVERA, ALEX JAMES", "[name], ALEX"),
    ("Alex James", "Alex"),
    ("ALEX AND SAM RIVERA JT TEN", "ALEX AND SAM [name] JT TEN"),
    ("Kim Rivera-Stone", "Kim [name 2]"),
    ("KIM RIVERA STONE", "KIM [name 2]"),
    ("The Rivera Family Trust", "The [name] Family Trust"),
    ("File: w2_Rivera_2025.pdf", "File: w2_[name]_2025.pdf"),
    ("File: W2Rivera2025.pdf", "File: W2[name]2025.pdf"),
    ("File: w2_Alex_Rivera.pdf", "File: w2_Alex [name].pdf"),
    ("alex rivera", "alex [name]"),
    ("Riverahouse Inc", "Riverahouse Inc"),
])
def test_a_last_name_is_hidden_and_a_first_name_stays(given, left):
    assert _hidden(given) == left


@pytest.mark.parametrize("last, line", [
    ("Price", "Price 1,250.00 sale price"), ("Long", "Long-term gain, net long-term"), ("May", "Paid on May 5, which may be late"),
    ("March", "Paid on March 5"), ("Virginia", "Virginia municipal bond 40.00"), ("West", "West Virginia bond 40.00"),
    ("Roth", "Roth IRA 7,000.00"), ("Local", "18 Local wages 900.00"), ("Long", "Long-term gain 40.00"),
    ("Interest", '=== taxpayer_profile.json ===\n{"interest_payers":["Bay"]}\nInterest 40.00'), ("Jan", "Paid on Jan 5"), ("Ma", "15 State MA 85,000.00"), ("Li", "LI 40.00")])
def test_a_last_name_that_is_a_word_of_the_papers_is_hidden_only_beside_its_first_name(last, line):
    assert _hidden(f"{line}\nAlex {last}\n{last}, Alex", _named(last)) == f"{line}\nAlex [name]\n[name], Alex"


@pytest.mark.parametrize("typed", ["File: w2_rivera.pdf", "[sheet rivera]", '=== taxpayer_profile.json ===\n{"w2_employers":["rivera consulting"]}', "File 2: rivera state.pdf",
                                   "=== answers.md ===\n- rivera w2.pdf, W-2: box 1 85,000.00\n- mr. rivera has no other income\n\n=== BEGIN x The software return ==="])
def test_a_name_that_a_person_typed_in_small_letters_is_no_word_of_the_papers(typed):
    hidden = _hidden(f"{typed}\nThe Rivera Family Trust")
    assert "rivera" not in hidden.casefold()
    assert hidden.count("85,000.00") == typed.count("85,000.00")


@pytest.mark.parametrize("last, printed", [
    ("Núñez", "NUNEZ"), ("Núñez", "Núñez"), ("Núñez", "Nu\u0301n\u0303ez"), ("Đặng", "DANG"), ("Sørensen", "SORENSEN"), ("Weiß", "WEISS"), ("Garcia Lopez", "GARCIA-LOPEZ"), ("Rivera Jr.", "RIVERA"), ("Kim Jr.", "KIM"), ("O'Brien", "OBRIEN"), ("O'Brien", "O’BRIEN")])
def test_a_last_name_is_hidden_as_a_form_prints_it(last, printed):
    assert _hidden(f"ALEX {printed} and {printed} TRUST", _named(last)) == "ALEX [name] and [name] TRUST"


def test_a_part_of_a_double_last_name_is_hidden_only_beside_a_first_name():
    assert _hidden("ALEX CRUZ, Santa Cruz, CA", _named("de la Cruz")) == "ALEX [name], Santa Cruz, CA"


def test_the_city_stays_when_it_has_the_last_name():
    profile = _named("Cruz") | {"address": {"city": "Santa Cruz", "state": "CA"}}
    assert _hidden("ALEX CRUZ, Santa Cruz, CA", profile) == "ALEX [name], Santa Cruz, CA"


@pytest.mark.parametrize("middle, given, left", [
    ("May", "April May 5, April May Rivera", "April May 5, April [name]"), ("Price", "April Price 5.00 sale price", "April Price 5.00 sale price"),
    ("Lee", "April Lee 5, April L. E. Rivera", "April 5, April [name]")])
def test_a_middle_name_that_is_a_word_or_a_month_stays_alone(middle, given, left):
    assert _hidden(given, {"primary": {"first_name": "April", "middle_name": middle, "last_name": "Rivera"}}) == left


def test_a_first_name_that_another_person_has_as_a_last_name_stays():
    couple = {"primary": {"first_name": "Grant", "last_name": "Taylor"}, "spouse": {"first_name": "Taylor", "last_name": "Stone"}}
    assert _hidden('"first_name":"Taylor"\nTAYLOR J STONE\nGRANT TAYLOR', couple) == '"first_name":"Taylor"\nTAYLOR [name 2]\nGRANT [name]'


def test_the_street_of_a_rental_stays():
    text = "Property 12 Elm St, San Jose. Property 40 Oak Ave, San Jose."
    profile = {"address": {"street": "12 Elm St"}, "rental_return": {"properties": [{"street": "40 Oak Ave"}]}}
    assert _hidden(text, profile) == "Property [street], San Jose. Property 40 Oak Ave, San Jose."


@pytest.mark.parametrize("street, label", [("16 State St", "16 State wages, tips 85,000.00"), ("2 Federal St", "2 Federal income tax withheld 9,400.00"),
                                           ("1 1/2 Wages Rd", "1 Wages 9,400.00"), ("123 45 St", "Box 123 45 1 Wages")])
def test_a_street_that_reads_like_a_box_of_a_form_leaves_the_box(street, label):
    assert _hidden(label, {"address": {"street": street}}) == label


@pytest.mark.parametrize("given, left", [
    ("4821 N Maple Creek Street, Apt 4", "[street], Apt 4"),
    ("4821 NORTH MAPLE CREEK ST APT 4", "[street] APT 4"),
    ("4821 Maple Creek 4 Social security tax", "[street] 4 Social security tax"),
    ("San Jose, CA 95112-1234", "San Jose, CA [ZIP]"),
    ("SAN JOSE CA 95112", "SAN JOSE CA [ZIP]"),
    ("SAN JOSE CA 95112" + "1234", "SAN JOSE CA [ZIP]"),
    ("CA 95112.00 of wages", "CA 95112.00 of wages"),
    ("1 Wages 95112 2 Tax 4821", "1 Wages 95112 2 Tax 4821"),
    ("100 Maple Creek Bank", "100 Maple Creek Bank"),
])
def test_the_street_and_the_zip_code_are_hidden_and_amounts_stay(given, left):
    assert _hidden(given) == left


@pytest.mark.parametrize("street, printed", [
    ("88 O'Farrell St", "88 O’FARRELL STREET"), ("88 O'Farrell St", "88 OFARRELL ST"), ("12-34 40th Ave", "12-34 40TH AVENUE"),
    ("5 Winston-Salem Rd", "5 WINSTON SALEM RD"), ("77 5th Ave", "77 5TH AVENUE"), ("41-25 Kissena Blvd", "41-25 KISSENA BLVD"),
    ("123 1/2 Elm St", "123 1/2 ELM ST"), ("100 Broadway", "100 BROADWAY"), ("PO Box 310", "P.O. BOX 310"),
    ("One Market Street, Suite 300", "ONE MARKET ST"), ("N6W23001 Bluemound Rd", "N6W23001 BLUEMOUND ROAD"), ("Via Roma 5", "VIA ROMA 5"), ("350 W 45 St", "350 W 45 ST"), ("RR 2 Box 310", "RR 2 BOX 310"), ("One St. Mark's Place", "ONE ST MARKS PL"), ("P.O. Box 310", "PO BOX 310"), ("12B Elm Rd", "12B ELM ROAD"), ("9 West St", "9 WEST ST")])
def test_other_kinds_of_streets_are_hidden(street, printed):
    assert _hidden(f"{printed} 25,000.00", {"address": {"street": street}}) == "[street] 25,000.00"


@pytest.mark.parametrize("given, left", [
    ("Email alex.rivera+tax@mail.example.com", "Email [e-mail]"),
    ("Phone no. (408) 555-0123", "Phone no. [phone]"),
    ("Phone 408-555-0123 1,200.00", "Phone [phone] 1,200.00"),
    ("Phone +1 408.555.0123", "Phone [phone]"),
    ("Phone +1 408 555 0123", "Phone [phone]"),
    ("Phone no. 408 555 0123 Email", "Phone no. [phone] Email"),
    ("Tel. " + "408555" + "0123", "Tel. [phone]"),
    ("Cell: (408) 555 0123", "Cell: [phone]"),
    ("Telephone: 100 200 1000", "Telephone: 100 200 1000"),
    ("Fax: 100 200 3000.00", "Fax: 100 200 3000.00"),
    ("Fax (408) 555 1200.50", "Fax (408) 555 1200.50"),
    ("Driver license 1234567", "Driver license X"),
    ("Phone no. 100 200 3000.00", "Phone no. 100 200 3000.00"),
    ("Telephone 100 200 1000", "Telephone 100 200 1000"),
    ("Net (408) 555 1200", "Net (408) 555 1200"),
    ("Sold 10@12.50 and 100 @ 1.25", "Sold 10@12.50 and 100 @ 1.25"),
    ("(408) 555 120.00", "(408) 555 120.00"),
    ("(408)-555-0123", "[phone]"),
    ("Phone " + "408555" + "0123", "Phone [phone]"),
    ("Passport: C01234567", "Passport: X"),
    ("Passport expires 2030-01-01, no. C01234567", "Passport expires 2030-01-01, no. X"),
    ("Passport (expires 01/02/2030): C01X00T47", "Passport (expires 01/02/2030): X"),
    ("Passport 12AB34567", "Passport X"),
    ("Driver license WDLABC1D234E", "Driver license X"),
    ("Driver license S123-456-78-901-0", "Driver license X"),
    ("Driver license no.D1234567", "Driver license no.X"),
    ("Passport 01-02-2030 and 2030-01-02", "Passport 01-02-2030 and 2030-01-02"),
    ("Passport fees 130 140 1500 1.123456", "Passport fees 130 140 1500 1.123456"),
    ("passport fee,2025-04-03,130.00", "passport fee,2025-04-03,130.00"),
    ("Паспорт гражданина РФ: 45 08 123456, выдан 01.02.2010", "Паспорт гражданина РФ: X, выдан 01.02.2010"),
    ("паспорт серия 4508 № 123456", "паспорт серия X"),
    ("Driver's license no. D1234567", "Driver's license no. X"),
    ("Passport fee 130.00", "Passport fee 130.00"),
    ("Passport fee 130.00 Wages 125000", "Passport fee 130.00 Wages 125000"),
    ("Passport C01234567 Wages 1250000", "Passport X Wages 1250000"),
    ("Passport fees 12,345.00 in 2025", "Passport fees 12,345.00 in 2025"),
])
def test_contacts_and_document_numbers_are_hidden(given, left):
    assert _hidden(given) == left


@pytest.mark.parametrize("stored", ["95112-1234", "95112" + "1234", " 95112 "])
def test_a_stored_zip_code_of_nine_digits_is_found(stored):
    assert _hidden("SAN JOSE CA 95112", {"address": {"zip": stored}}) == "SAN JOSE CA [ZIP]"


@pytest.mark.parametrize("profile", [{}, {"primary": None, "address": None}, {"primary": {"first_name": None, "last_name": ""}},
                                     {"primary": {"last_name": 7}, "address": {"street": 5, "zip": 951}}, {"address": {"street": "4821"}},
                                     {"dependents": {}, "address": "4821 Net"}])
def test_a_profile_without_a_name_or_a_street_hides_nothing_else(profile):
    text = "1 Wages 85,000.00 CA 5,800.00 4821 Net 7"
    assert _hidden(text, profile) == text


@pytest.fixture
def workspace(tmp_path):
    CASES["joint_employees"].build(tmp_path)
    software_returns.write_software_return(tmp_path / "return.pdf", "joint_employees", False)
    profile = json.loads((tmp_path / "taxpayer_profile.json").read_text(encoding="utf-8"))
    profile["primary"] |= PROFILE["primary"]
    profile["address"] |= PROFILE["address"]
    profile["spouse"]["last_name"] = "Núñez"
    profile["expected_sources"] = {"w2_employers": ["Rivera Consulting", "Núñez Consulting"]}
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(profile), encoding="utf-8")
    _document(tmp_path / "documents/w2_Rivera.pdf", "Form W-2", [
        ("Employee's name", "Alex James Rivera"), ("Address", "4821 N Maple Creek St, San Jose, CA 95112"), ("1 Wages", "1,234.00")])
    with (tmp_path / "answers.md").open("a", encoding="utf-8") as answers:
        answers.write("\n- Alex Rivera paid 777.00 for child care, call 408-555-0123.\n")
    return tmp_path


def test_the_papers_hold_first_names_and_amounts_and_no_address(workspace, capsys):
    assert review_findings._main(["--workspace", str(workspace), "papers", "--software", "return.pdf"]) == 0
    papers = (workspace / "reviews/2025-software-check-papers.md").read_text(encoding="utf-8")
    for private in ("rivera", "núñez", "\\u00f1", "maple", "95112", "555-0123", "middle_name", "last_name"):
        assert private not in papers.casefold()
    for needed in ('"first_name":"Alex"', "Alex [name] paid 777.00", "File: w2_[name].pdf", "1,234.00", "San Jose, CA [ZIP]"):
        assert needed in papers
