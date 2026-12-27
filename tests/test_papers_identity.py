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
    ("ALEX AND SAM RIVERA JT TEN", "ALEX AND SAM [name] JT TEN"),
    ("Kim Rivera-Stone", "Kim [name]"),
    ("KIM RIVERA STONE", "KIM [name]"),
    ("The Rivera Family Trust", "The [name] Family Trust"),
    ("File: w2_Rivera_2025.pdf", "File: w2_[name]_2025.pdf"),
    ("alex rivera", "alex [name]"),
    ("Riverahouse Inc", "Riverahouse Inc"),
])
def test_a_last_name_is_hidden_and_a_first_name_stays(given, left):
    assert _hidden(given) == left


@pytest.mark.parametrize("last, line", [
    ("Price", "Price 1,250.00 sale price"), ("Long", "Long-term gain, net long-term"), ("May", "Paid on May 5, which may be late"),
    ("March", "Paid on March 5"), ("Virginia", "Virginia municipal bond 40.00"), ("West", "West Virginia bond 40.00")])
def test_a_last_name_that_is_a_word_of_the_papers_is_hidden_only_beside_its_first_name(last, line):
    assert _hidden(f"{line}\nAlex {last}", _named(last)) == f"{line}\nAlex [name]"


def test_a_last_name_with_an_accent_is_hidden_as_a_form_prints_it():
    assert _hidden("ALEX NUNEZ, Alex Núñez", _named("Núñez")) == "ALEX [name], Alex [name]"


@pytest.mark.parametrize("given, left", [
    ("4821 N Maple Creek Street, Apt 4", "[street], Apt 4"),
    ("4821 NORTH MAPLE CREEK ST APT 4", "[street] APT 4"),
    ("4821 Maple Creek 4 Social security tax", "[street] 4 Social security tax"),
    ("San Jose, CA 95112-1234", "San Jose, CA [ZIP]"),
    ("SAN JOSE CA 95112", "SAN JOSE CA [ZIP]"),
    ("1 Wages 95112 2 Tax 4821", "1 Wages 95112 2 Tax 4821"),
    ("100 Maple Creek Bank", "100 Maple Creek Bank"),
])
def test_the_street_and_the_zip_code_are_hidden_and_amounts_stay(given, left):
    assert _hidden(given) == left


@pytest.mark.parametrize("street, printed", [
    ("77 5th Ave", "77 5TH AVENUE"), ("P.O. Box 310", "PO BOX 310"), ("12B Elm Rd", "12B ELM ROAD"), ("9 West St", "9 WEST ST")])
def test_other_kinds_of_streets_are_hidden(street, printed):
    assert _hidden(f"{printed} 25,000.00", {"address": {"street": street}}) == "[street] 25,000.00"


@pytest.mark.parametrize("given, left", [
    ("Email alex.rivera+tax@mail.example.com", "Email [e-mail]"),
    ("Phone no. (408) 555-0123", "Phone no. [phone]"),
    ("Phone 408-555-0123 1,200.00", "Phone [phone] 1,200.00"),
    ("Phone +1 408.555.0123", "Phone [phone]"),
    ("Sold 10@12.50 and 100 @ 1.25", "Sold 10@12.50 and 100 @ 1.25"),
    ("(408) 555 120.00", "(408) 555 120.00"),
    ("Passport: C01234567", "Passport: X"),
    ("Паспорт гражданина РФ: 45 08 123456, выдан 01.02.2010", "Паспорт гражданина РФ: X, выдан 01.02.2010"),
    ("паспорт серия 4508 № 123456", "паспорт серия X"),
    ("Driver's license no. D1234567", "Driver's license no. X"),
    ("Passport fee 130.00", "Passport fee 130.00"),
    ("Passport fees 12,345.00 in 2025", "Passport fees 12,345.00 in 2025"),
])
def test_contacts_and_document_numbers_are_hidden(given, left):
    assert _hidden(given) == left


@pytest.mark.parametrize("profile", [{}, {"primary": None, "address": None}, {"primary": {"first_name": None, "last_name": ""}},
                                     {"primary": {"last_name": 7}, "address": {"street": 5, "zip": 95112}}, {"address": {"street": "4821"}}])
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
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(profile), encoding="utf-8")
    _document(tmp_path / "documents/w2_Rivera.pdf", "Form W-2", [
        ("Employee's name", "Alex James Rivera"), ("Address", "4821 N Maple Creek St, San Jose, CA 95112"), ("1 Wages", "1,234.00")])
    with (tmp_path / "answers.md").open("a", encoding="utf-8") as answers:
        answers.write("\n- Alex Rivera paid 777.00 for child care, call 408-555-0123.\n")
    return tmp_path


def test_the_papers_hold_first_names_and_amounts_and_no_address(workspace, capsys):
    assert review_findings._main(["--workspace", str(workspace), "papers", "--software", "return.pdf"]) == 0
    papers = (workspace / "reviews/2025-software-check-papers.md").read_text(encoding="utf-8")
    for private in ("rivera", "maple", "95112", "555-0123", "middle_name", "last_name"):
        assert private not in papers.casefold()
    for needed in ('"first_name":"Alex"', "Alex [name] paid 777.00", "File: w2_[name].pdf", "1,234.00", "San Jose, CA [ZIP]"):
        assert needed in papers
