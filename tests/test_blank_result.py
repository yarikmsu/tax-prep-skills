"""The blank result.json that /tax-setup starts a return with."""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from agents.lib import return_builder
from evals import households

REPO = Path(__file__).resolve().parent.parent
TEMPLATE = json.loads((REPO / "agents/templates/result_template.json").read_text(encoding="utf-8"))
ALEX = {"primary": ("Alex", "Sample", "4321", "1984-04-02", "Engineer")}
COUPLE = ALEX | {"spouse": ("Robin", "Sample", "8765", "1986-11-15", "Teacher")}


def _blank(status="Single", people=ALEX, state="CA", **flags):
    person = households.profile(status, people, **flags)
    person["address"]["state"] = state
    return return_builder.blank_result(TEMPLATE, person)


def test_the_header_and_the_people_come_from_the_profile():
    person = households.profile("MFJ", COUPLE)
    person["dependents"] = [{"first_name": "Casey", "last_name": "Sample", "ssn_last4": "2468"}, {"_template_placeholder": True, "first_name": None}]
    out = return_builder.blank_result(TEMPLATE, person)
    assert out["meta"]["tax_year"] == 2025 and out["meta"]["filing_status"] == "MFJ" and out["meta"]["standard_deduction"] is None
    assert out["taxpayers"]["primary"] == {"name": "Alex Sample", "ssn_last4": "4321", "dob": "1984-04-02", "occupation": "Engineer"}
    assert out["taxpayers"]["spouse"]["name"] == "Robin Sample"
    assert out["taxpayers"]["address"] == "418 Mission Street, San Jose, CA 95112"
    assert out["dependents"] == [{"first_name": "Casey", "last_name": "Sample", "ssn_last4": "2468"}]
    assert {"alex", "robin"} <= set(out["income_summary_by_person"]) and "primary" not in out["income_summary_by_person"]


def test_two_people_with_one_first_name_keep_their_own_rows():
    out = _blank("MFJ", {"primary": COUPLE["primary"], "spouse": ("Alex", *COUPLE["spouse"][1:])})
    assert {"alex", "alex (spouse)"} <= set(out["income_summary_by_person"])


def test_a_section_goes_only_when_the_interview_answered_no():
    plain = _blank()
    for gone in ("schedule_c", "schedule_se", "schedule_d", "form_8949", "crypto_summary", "form_8889_hsa", "form_8606", "ira_contribution",
                 "schedule_e_rentals", "form_1116_ftc", "form_8863", "form_8962", "fbar_fincen_114", "state_planning_inputs"):
        assert gone not in plain, gone
    # Nothing of the interview says that these do not apply, so they stay for /tax-compute.
    for kept in ("form_1040", "schedule_a", "form_6251", "interest_detail", "form_8959_additional_medicare", "schedule_1a", "california_540"):
        assert kept in plain, kept
    asked = _blank(has_self_employment=True, has_capital_gains=True, has_hsa=True, has_ira_contributions=True, claims_premium_tax_credit=True)
    assert {"schedule_c", "schedule_se", "schedule_d", "form_8949", "form_8889_hsa", "form_8606", "ira_contribution", "form_8962"} <= set(asked)


@pytest.mark.parametrize("flag, section", [
    ("has_self_employment", "schedule_c"), ("has_capital_gains", "schedule_d"), ("has_hsa", "form_8889_hsa"), ("has_1099r", "form_1099r_401k_rollover"),
    ("signature_authority_foreign_accounts", "fbar_fincen_114"), ("has_rental_income", "schedule_e_rentals")])
def test_an_open_question_keeps_its_section(flag, section):
    assert section not in _blank()
    assert section in _blank(**{flag: None})


@pytest.mark.parametrize("state, kept", [
    ("CA", {"california_540", "schedule_ca_itemized"}), ("NY", {"new_york_it201"}), ("NC", {"north_carolina_d400"}),
    ("FL", {"florida_state"}), ("WA", {"washington_ltcg_excise"}), ("TX", set())])
def test_only_the_resident_state_has_its_form(state, kept):
    out = _blank(state=state)
    states = {"california_540", "california_540nr", "schedule_ca_itemized", "new_york_it201", "new_york_it203", "north_carolina_d400",
              "florida_state", "washington_ltcg_excise"}
    assert states <= set(TEMPLATE) and states & set(out) == kept
    assert ("california_refund" in out["balance_due_summary"]) == (state == "CA")


def test_a_declared_part_year_return_changes_the_state_form():
    person = households.profile("Single", ALEX) | {"state_filings": {"CA": {"form": "540NR"}}}
    out = return_builder.blank_result(TEMPLATE, person)
    assert "california_540nr" in out and "california_540" not in out and "schedule_ca_itemized" in out
    person = households.profile("Single", ALEX) | {"state_filings": {"NY": {"form": "IT203"}}}
    person["address"]["state"] = "NJ"
    out = return_builder.blank_result(TEMPLATE, person)
    assert "new_york_it203" in out and "new_york_it201" not in out and out["meta"]["ny_return_type"] == "IT203"


def test_a_basis_or_a_carried_credit_of_last_year_keeps_its_form():
    person = households.profile("Single", ALEX)
    person["prior_year"].update(ira_basis=5000, imported_ftc_baskets=[{"category": "passive"}])
    out = return_builder.blank_result(TEMPLATE, person)
    assert "form_8606" in out and "form_1116_ftc" in out


@pytest.mark.parametrize("who", ["primary", "dependents"])
def test_a_longer_number_than_four_digits_is_never_copied(who):
    person = households.profile("Single", ALEX) | {"dependents": [{"first_name": "Casey", "ssn_last4": "2468"}]}
    (person["primary"] if who == "primary" else person["dependents"][0])["ssn_last4"] = "0" * 5 + "4321"
    with pytest.raises(return_builder.ReturnBuilderError, match="not exactly four digits") as refused:
        return_builder.blank_result(TEMPLATE, person)
    assert "4321" not in str(refused.value)


def _run(folder):
    return subprocess.run([sys.executable, "-m", "agents.lib.return_builder", "--blank", "--workspace", str(folder)], cwd=REPO, capture_output=True, text=True)


def test_the_command_writes_an_owner_only_file_and_never_over_a_return(tmp_path):
    assert _run(tmp_path).returncode == 1, "no profile yet"
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(households.profile("Single", ALEX)))
    done = _run(tmp_path)
    assert done.returncode == 0, done.stderr
    path = tmp_path / "result.json"
    first = path.read_text(encoding="utf-8")
    assert json.loads(first)["meta"]["tax_year"] == 2025
    assert "Sample" not in done.stdout and "4321" not in done.stdout
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    again = _run(tmp_path)
    assert again.returncode == 1 and "result.json is already there" in again.stderr and path.read_text(encoding="utf-8") == first


@pytest.mark.parametrize("change, said", [({"tax_year": None}, "tax_year"), ({"filing_status": "Married"}, "filing_status"), ({"address": {}}, "address.state")])
def test_an_unfinished_profile_is_refused_without_its_values(tmp_path, change, said):
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(households.profile("Single", ALEX) | change))
    done = _run(tmp_path)
    assert done.returncode == 1 and said in done.stderr and "Married" not in done.stderr and not (tmp_path / "result.json").exists()
