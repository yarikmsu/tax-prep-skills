"""`tax_law_fetcher.py needed`: the figures to fetch, from the interview alone."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agents.lib.tax_computations.federal.applicable_law import figures_fixed_by_law, figures_to_fetch, filing_issues
from agents.lib.tax_law_fetcher import _get_path, create_empty_tax_law, create_state_template, save_tax_law, set_figure
from evals import ca_filing_2025 as filing
from evals import advice, households

REPO = Path(__file__).resolve().parents[1]
ALEX = {"taxpayer": ("Alex", "Rivers", "0001", "1985-03-02", "Engineer")}
MISSING = ": required covered-year figure is missing."


def _run_cli(*args):
    return subprocess.run([sys.executable, str(REPO / "agents/lib/tax_law_fetcher.py"), *args], capture_output=True, text=True, cwd=REPO)


def _covered(path, listed):
    return any(path == row or path.startswith(row + ".") for row in listed)


def _paths(profile, law=None):
    rows, notes = figures_to_fetch(profile, law or create_empty_tax_law(profile["tax_year"]))
    return [row["path"] for row in rows], notes


@pytest.mark.parametrize("status", ["Single", "MFJ", "MFS", "HoH", "QSS"])
@pytest.mark.parametrize("flags", [{}, {"has_self_employment": True, "has_hsa": True, "has_ira_contributions": True, "has_k1_income": True},
                                   {"has_foreign_tax_paid": True, "age_65_plus_primary": True, "has_qualified_overtime": True}])
def test_the_list_holds_what_the_last_check_asks_for(status, flags):
    """The last check reads the finished return. The list is made before it, so it may ask for more and never for less."""
    person = households.profile(status, ALEX, **flags) | {"dependents": [{"first_name": "Casey", "ctc_eligible": True, "dob": "2016-05-11"}]}
    law = create_empty_tax_law(2025) | {"state": create_state_template("CA", 2025)}
    listed, _ = _paths(person, law)
    result = {
        "meta": {"tax_year": 2025, "filing_status": status},
        "form_1040": {"line_1a_wages": 90000, "line_2b_taxable_interest": 500, "line_3a_qualified_dividends": 400, "line_3b_ordinary_dividends": 600,
                      "line_7_capital_gain": 900, "line_15_taxable_income": 60000, "line_19_ctc": 2200, "schedule_3_line_11_excess_ss": 10},
        "schedule_d": {"part_ii_long_term": {"line_15_net_long_term": 900}},
        "schedule_a": {"use_itemized": True}, "schedule_ca_itemized": {"use_itemized": True},
        "california_540": {"line_19_taxable_income": 60000, "line_64": 2000}}
    if flags.get("has_self_employment"):
        result["schedule_c"] = {"line_1_gross_receipts": 9000, "line_7_gross_income": 9000, "line_28_total_expenses": 1000,
                                "line_29_tentative_profit": 8000, "line_31_net": 8000}
    asked = [issue.removesuffix(MISSING) for issue in filing_issues(result, person, law) if issue.endswith(MISSING)]
    assert len(asked) > 20
    assert [path for path in asked if not _covered(path, listed)] == []


@pytest.mark.parametrize("status, answer, spouse, listed", [
    ("Single", True, None, True), ("Single", None, None, True), ("Single", False, None, False), ("MFS", False, None, False),
    ("MFJ", False, None, True), ("MFJ", False, True, True), ("MFJ", False, False, False)])
def test_the_yearly_401k_limit_is_listed_unless_nobody_has_a_plan(status, answer, spouse, listed):
    """Two employers do not see each other's plan. Without the limit, the check of a return can only ask for it."""
    person = households.profile(status, ALEX, has_employer_retirement_plan=answer, has_employer_retirement_plan_spouse=spouse)
    assert ("federal.retirement_401k.elective_deferral" in _paths(person)[0]) is listed
    assert ("federal.retirement_401k.catch_up_60_63" in _paths(person)[0]) is listed
    assert "federal.retirement_401k.catch_up_60_63" not in _paths(person | {"tax_year": 2024})[0]  # it begins in 2025


def _freshness(folder):
    done = _run_cli("freshness", "2025", str(folder))
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_freshness_says_first_if_this_persons_return_has_its_figures(tmp_path):
    """Six first-time runs read INCOMPLETE and 16 to 68 empty fields, and could not tell that their own return lacked nothing."""
    households.complete_law(tmp_path)
    cache = tmp_path / "tax_law_2025.json"
    law = json.loads(cache.read_text())
    law["federal"]["hsa_limits"]["self_only"] = None  # for somebody else
    cache.write_text(json.dumps(law))
    assert "this_return" not in _freshness(tmp_path)  # nobody is known yet
    path, person = tmp_path / "taxpayer_profile.json", households.profile("MFJ", ALEX)
    path.write_text(json.dumps(person))
    full = _freshness(tmp_path)
    assert full["status"] == "INCOMPLETE" and list(full)[1] == "this_return"
    assert full["this_return"].startswith("This person's return has every figure that `needed` lists.")
    path.write_text(json.dumps(households.profile("MFJ", ALEX, has_marketplace_insurance=True, claims_premium_tax_credit=True)))
    said = _freshness(tmp_path)["this_return"]
    assert "look for them in the file yourself: Not on this list" in said and "federal.premium_tax_credit" in said, "the note names a figure of this person"
    law["federal"]["social_security"]["wage_base"] = None
    cache.write_text(json.dumps(law))
    path.write_text(json.dumps(person))
    assert _freshness(tmp_path)["this_return"] == "This person's return still needs: federal.social_security.wage_base."
    law["federal"]["qbi_threshold"]["single"] = -5
    cache.write_text(json.dumps(law))
    assert _freshness(tmp_path)["this_return"].startswith("Correct the wrong figures")
    path.write_text("{")
    assert _freshness(tmp_path)["this_return"].startswith("Cannot tell which figures this return needs")
    path.write_text(json.dumps(person))
    households.complete_law(tmp_path)
    old = json.loads(cache.read_text())
    for entry in (old["_meta"], *old["_provenance"].values()):
        entry.update({key: "2026-01-02T00:00:00" for key in ("fetched", "retrieved") if key in entry})
    cache.write_text(json.dumps(old))
    late = _freshness(tmp_path)
    assert late["status"] == "STALE" and "this_return" not in late, "nothing is missing: an old file needs a look for new law"
    path.write_text(json.dumps(households.profile("MFJ", ALEX, has_student_loan_interest=True)))
    late = _freshness(tmp_path)
    assert late["status"] == "STALE" and "still needs: federal.student_loan_phaseout" in late["this_return"]


def test_a_fresh_file_still_says_what_this_person_needs(tmp_path):
    """No seed holds these limits, so a file without them is FRESH, and /tax-verify went on."""
    households.complete_law(tmp_path)
    path = tmp_path / "taxpayer_profile.json"
    path.write_text(json.dumps(households.profile("Single", ALEX)))
    plain = _freshness(tmp_path)
    assert plain["status"] == "FRESH" and "this_return" not in plain
    path.write_text(json.dumps(households.profile("Single", ALEX, has_student_loan_interest=True)))
    lacks = _freshness(tmp_path)
    assert "still needs: federal.student_loan_phaseout" in lacks["this_return"]
    assert lacks["recommendation"].startswith("Fetch each figure") and "current" not in lacks["recommendation"]
    path.write_text(json.dumps(households.profile("Single", ALEX, has_student_loan_interest=True) | {"filing_status": None}))
    assert "Cannot tell" in _freshness(tmp_path)["this_return"]
    path.write_text(json.dumps(households.profile("Single", ALEX, has_student_loan_interest=True)))
    for edge, amount in (("end", 100000), ("start", 85000)):
        set_figure(2025, f"federal.student_loan_phaseout.single.{edge}", amount, households.RP_2024_40, str(tmp_path), applies_to=2025)
    done = _freshness(tmp_path)
    assert done["status"] == "FRESH" and "this_return" not in done, "the column of a couple is for somebody else"
    path.write_text(json.dumps(households.profile("Single", ALEX, has_employer_retirement_plan=True)))
    assert "savers_credit" in _freshness(tmp_path)["this_return"]
    for column, edge, amount in (("single", "start", 100000), ("mfj", "start", 80000), ("mfj", "end", 90000)):
        with pytest.raises(ValueError, match="is not above|is below"):
            set_figure(2025, f"federal.student_loan_phaseout.{column}.{edge}", amount, households.RP_2024_40, str(tmp_path), applies_to=2025)


def test_freshness_answers_for_a_plan_too(tmp_path):
    """Before the year ends some figures are not out, so the answer about a return names what no plan reads."""
    households.complete_law(tmp_path)
    cache, person = tmp_path / "tax_law_2025.json", tmp_path / "taxpayer_profile.json"
    law = json.loads(cache.read_text())
    law["federal"]["tax_table"] = dict.fromkeys(law["federal"]["tax_table"])  # comes with the instructions of the return
    law["federal"]["hsa_limits"]["self_only"] = None  # for somebody else
    law["federal"]["savers_credit"] = {"max_contribution": 2000, "rates": [0.5, 0.2, 0.1],
                                       "agi_limits": {"mfj": [47500, 51000, 79000], "hoh": [35625, 38250, 59250], "other": [23750, 25500, 39500]}}

    def said(status="INCOMPLETE"):
        cache.write_text(json.dumps(law))
        done = _run_cli("freshness", "2025", str(tmp_path), "--plan")
        assert done.returncode == 0, done.stderr
        answer = json.loads(done.stdout)
        assert answer["status"] == status and list(answer)[1] == "this_plan" and "this_return" not in answer
        assert "needed 2025`" not in answer["recommendation"] and ("needed 2025 --plan`" in answer["recommendation"]) is (status == "INCOMPLETE")
        assert ("from an IRS draft: federal.salt_cap.amount" in answer["recommendation"]) is draft
        return answer["this_plan"]

    draft = False
    assert said().startswith("Cannot tell which figures this plan needs: ") and "Correct the profile with /tax-setup" in said(), "no profile yet"
    person.write_text(json.dumps(households.profile("MFJ", ALEX)))
    assert said().startswith("Every figure that `needed 2025 --plan` lists is here.") and "days ago" not in said() and "look for them" not in said()
    assert "does not cover Medicare, a foreign currency" in said() and "`retirement_conformity.CA`" in said()
    source, draft = law["_provenance"].get("federal.salt_cap.amount"), True
    law["_provenance"]["federal.salt_cap.amount"] = {**next(iter(law["_provenance"].values())), "source": "https://www.irs.gov/pub/irs-dft/f1040sa--dft.pdf"}
    assert said()
    law["_provenance"]["federal.salt_cap.amount"], draft = source, False
    if source is None:
        del law["_provenance"]["federal.salt_cap.amount"]
    assert "federal.tax_table" in _freshness(tmp_path)["this_return"]
    law["federal"]["ira_limits"]["contribution_limit"] = None
    assert said().startswith("This plan still needs: federal.ira_limits.contribution_limit.")
    law["federal"]["qbi_threshold"]["single"] = -5
    assert said().startswith("Correct these first, they are wrong: ") and "This plan still needs" in said()
    law["federal"]["ira_limits"]["contribution_limit"], law["federal"]["qbi_threshold"]["single"] = 7000, 197300
    for entry in (law["_meta"], *law["_provenance"].values()):
        entry.update({key: "2026-01-02T00:00:00" for key in ("fetched", "retrieved") if key in entry})
    assert "days ago: search the web for new law" in said()
    # A figure that the return's check does not count as empty.
    law["federal"]["hsa_limits"]["self_only"] = 4300
    person.write_text(json.dumps(households.profile("MFJ", ALEX, has_charitable_giving=True)))
    law["federal"]["charitable_substantiation"] = dict.fromkeys(law["federal"]["charitable_substantiation"])
    assert "This plan still needs: federal.charitable_substantiation" in said("STALE")
    cache.unlink()
    gone = _run_cli("freshness", "2025", str(tmp_path), "--plan")
    assert gone.returncode == 2 and json.loads(gone.stdout)["status"] == "NOT_FOUND" and "/tax-setup" in json.loads(gone.stdout)["recommendation"]


def test_a_finished_cache_has_an_empty_list(tmp_path):
    households.complete_law(tmp_path)
    law = json.loads((tmp_path / "tax_law_2025.json").read_text())
    assert _paths(households.profile("MFJ", ALEX), law) == ([], [])
    law["state"]["exemption_phaseout"]["reduction_per_step"] = law["state"]["amt"]["exemption"]["single"] = None
    assert _paths(households.profile("MFJ", ALEX), law)[0] == ["state.amt.exemption.single", "state.exemption_phaseout.reduction_per_step"]


def test_only_figures_of_this_person_are_listed():
    listed, notes = _paths(households.profile("MFJ", ALEX))
    assert not any(word in path for path in listed for word in ("hsa_limits", "irmaa", "qbi_minimum", "se_tax", "exchange_rates", "child_tax_credit"))
    assert "federal.filing_statuses.mfj.standard_deduction" in listed and "federal.filing_statuses.hoh.standard_deduction" not in listed
    assert not any(path.endswith(("federal.amt.exemption.single", "federal.amt.exemption.mfs")) for path in listed)
    assert "federal.qbi_threshold.mfj" in listed, "any fund can pay the dividends of Form 8995"
    assert any("state template" in note for note in notes), "the cache has no state block yet"
    assert {"state.amt", "state.estimated_tax_safe_harbor"} <= set(listed), "one row for a block that is empty"


@pytest.mark.parametrize("year, status, figure", [(2025, "MFJ", None), (2026, "MFJ", "joint_amount"), (2026, "Single", "amount")])
def test_a_person_who_gives_needs_the_limits_of_a_gift(year, status, figure):
    listed, _ = _paths(households.profile(status, ALEX, has_charitable_giving=True) | {"tax_year": year})
    assert {f"federal.charitable_substantiation.{name}" for name in ("acknowledgment_minimum", "vehicle_acknowledgment_threshold")} <= set(listed)
    assert [path for path in listed if "non_itemizer" in path] == ([f"federal.charitable_non_itemizer.{figure}"] if figure else [])


def test_an_ira_needs_its_income_limits_too():
    rows, _ = figures_to_fetch(households.profile("MFJ", ALEX, has_ira_contributions=True), create_empty_tax_law(2025))
    [limits] = [row["value"] for row in rows if "ira_limits" in row["path"]]
    assert {"contribution_limit", "catch_up_50_plus", "traditional_deduction_phaseout", "roth_income_phaseout"} <= set(limits)


@pytest.mark.parametrize("status, column", [("MFJ", "mfj"), ("HOH", "single"), ("QSS", "single"), ("Single", "single"), ("MFS", None)])
def test_a_student_loan_needs_its_income_limits(status, column):
    """Without them the check of a software return could not say if the interest counts, and lost the total tax."""
    for plan in (False, True):
        rows, _ = figures_to_fetch(households.profile(status, ALEX, has_student_loan_interest=True), create_empty_tax_law(2025), plan=plan)
        named = [row["path"] for row in rows if "student_loan" in row["path"]]
        assert bool(named) is bool(column) and all(column in path or path.endswith("phaseout") for path in named)
    assert not [path for path in _paths(households.profile(status, ALEX))[0] if "student_loan" in path]


def test_a_return_with_a_401k_is_told_of_the_savers_credit():
    def told(year=2025, flags=None, law=None, **more):
        answers = households.profile("Single", ALEX, **({"has_employer_retirement_plan": True} if flags is None else flags)) | {"tax_year": year}
        return any("savers_credit" in note for note in figures_to_fetch(answers, law or create_empty_tax_law(year), **more)[1])
    assert told() and told(2026) and told(flags={"has_ira_contributions": True})
    assert not told(2027), "its last year is 2026"
    assert not told(flags={}) and not told(plan=True), "a plan lists the block itself"
    law = create_empty_tax_law(2025)
    law["federal"]["savers_credit"] = {"max_contribution": 2000}
    assert not told(law=law)


def test_a_half_written_table_is_listed_by_its_parts(tmp_path):
    """`set-many` refuses a block over figures that were written one by one."""
    law = create_empty_tax_law(2025)
    law["federal"]["tax_table"] = {"max_taxable_income": 100000}
    assert {"federal.tax_table.pinned_rows", "federal.tax_table.row_segments", "federal.tax_table.worksheet_min_income"} == {
        path for path in _paths(households.profile("Single", ALEX), law)[0] if path.startswith("federal.tax_table")}


def test_the_order_and_the_shape_fit_the_list_command(tmp_path):
    """The Tax Table rows are checked against the brackets of all four columns, so those come first."""
    rows, _ = figures_to_fetch(households.profile("Single", ALEX), create_empty_tax_law(2025))
    paths = [row["path"] for row in rows]
    brackets = [f"federal.filing_statuses.{status}.brackets" for status in ("single", "mfj", "mfs", "hoh")]
    assert set(brackets) <= set(paths) and max(map(paths.index, brackets)) < paths.index("federal.tax_table")
    table = rows[paths.index("federal.tax_table")]
    assert table == {"path": "federal.tax_table", "value": {"max_taxable_income": None, "worksheet_min_income": None, "row_segments": [], "pinned_rows": []},
                     "source": ""}
    filing.seed_law(tmp_path)
    set_figure(2025, "federal.tax_table", filing.TY2025_TAX_TABLE, filing.TAX_TABLE, str(tmp_path), applies_to=2025)
    todo = tmp_path / "figures.json"
    todo.write_text(json.dumps(rows))
    done = _run_cli("set-many", str(todo), "--year", "2025", "--workspace", str(tmp_path))
    assert done.returncode == 1 and f"0 of {len(rows)} figures written" in done.stdout, "an empty row is refused"


def test_a_half_filled_california_block_keeps_its_rows():
    """The rate schedules and their map stand or fall together: one schedule alone made the reader refuse the block."""
    person, law = households.profile("Single", ALEX), create_empty_tax_law(2025) | {"state": create_state_template("CA", 2025)}
    before = {path for path in _paths(person, law)[0] if path.startswith("state.")}
    assert {"state.brackets.x", "state.brackets.y", "state.brackets.z", "state.bracket_schedule_by_status", "state.caleitc.income_limit"} <= before
    law["state"]["brackets"]["x"] = [{"min": 0, "max": None, "rate": .01}]
    assert before - {path for path in _paths(person, law)[0]} == {"state.brackets.x"}
    law["state"]["bracket_schedule_by_status"]["single"] = "x"
    assert {"state.bracket_schedule_by_status.mfj", "state.standard_deduction.single", "state.tax_table"} <= set(_paths(person, law)[0])


def test_the_income_limits_of_an_ira_stay_when_one_figure_is_written():
    law = create_empty_tax_law(2025)
    law["federal"]["ira_limits"]["contribution_limit"] = 7000
    listed, _ = _paths(households.profile("Single", ALEX, has_ira_contributions=True), law)
    assert "federal.ira_limits.roth_income_phaseout.single.start" in listed and "federal.ira_limits" not in listed


@pytest.mark.parametrize("code", ["NY", "NC", "WA", "OR"])
def test_another_state_is_named_as_not_listed(code):
    person = households.profile("Single", ALEX) | {"address": {"state": code}, "residency": {}}
    law = create_empty_tax_law(2025) | {"state": create_state_template(code, 2025)}
    listed, notes = _paths(person, law)
    assert not any(path.startswith("state.") for path in listed)
    assert [note for note in notes if f"NO figures for the state of {code}" in note], notes


@pytest.mark.parametrize("flag, figure", [("claims_premium_tax_credit", "premium_tax_credit"), ("has_rental_income", "federal.rental"),
                                          ("has_pfic_taxable_event", "historical_top_rate"), ("has_foreign_accounts", "form_8938_thresholds")])
def test_a_case_that_is_not_listed_is_named(flag, figure):
    assert flag in json.loads((REPO / "agents/templates/taxpayer_profile_template.json").read_text(encoding="utf-8"))["flags"]
    assert any(figure in note for note in _paths(households.profile("Single", ALEX, **{flag: True}))[1])
    assert not any(figure in note for note in _paths(households.profile("Single", ALEX))[1])


def test_open_questions_about_marketplace_insurance_name_the_form():
    person = households.profile("Single", ALEX, has_marketplace_insurance=True, has_advance_premium_credit=None, claims_premium_tax_credit=None)
    assert any("Form 8962" in note for note in _paths(person)[1])


def test_florida_and_a_territory():
    """Florida has only the figures of its sales tax tables. A territory is not a state, and the guide says to fetch no block for it."""
    person = households.profile("Single", ALEX) | {"address": {"state": "FL"}, "residency": {}}
    assert any("state.sales_tax" in note for note in _paths(person)[1])
    for code in ("PR", "VI", "GU"):
        listed, notes = _paths(person | {"address": {"state": code}})
        assert notes == [] and listed and not any(path.startswith("state.") for path in listed)


def test_the_minimum_deduction_of_an_active_business():
    flags = {"has_self_employment": True, "qbi_active_trade": True}
    for year, expected in ((2025, False), (2026, True)):
        listed, _ = _paths(households.profile("Single", ALEX, **flags) | {"tax_year": year})
        assert ("federal.qbi_minimum.amount" in listed) is expected


def test_a_profile_without_a_state_is_refused():
    person = households.profile("Single", ALEX) | {"address": {"state": None}, "residency": {}}
    with pytest.raises(ValueError, match="address.state"):
        figures_to_fetch(person, create_empty_tax_law(2025))
    person["flags"]["lives_abroad"] = True
    assert figures_to_fetch(person, create_empty_tax_law(2025))[0]


@pytest.mark.parametrize("status", ["Single", "MFJ", "HoH", "QSS"])
def test_the_filled_list_goes_in_at_once_and_the_next_one_is_empty(tmp_path, status):
    full, new = tmp_path / "full", tmp_path / "new"
    full.mkdir()
    new.mkdir()
    households.complete_law(full)
    law = json.loads((full / "tax_law_2025.json").read_text())
    flags = {"has_ira_contributions": True, "has_charitable_giving": True, "has_hsa": True, "has_self_employment": True}
    (new / "taxpayer_profile.json").write_text(json.dumps(households.profile(status, ALEX, **flags)))
    save_tax_law(2025, create_empty_tax_law(2025) | {"state": create_state_template("CA", 2025)}, str(new))
    rows = json.loads(_run_cli("needed", "2025", str(new)).stdout)
    for row in rows:
        row.update(value=_get_path(law, row["path"]), source=filing.FTB if row["path"].startswith("state.") else filing.IRS)
    assert len(rows) > 25 and all(row["value"] not in (None, [], {}) for row in rows)
    (tmp_path / "figures.json").write_text(json.dumps(rows))
    done = _run_cli("set-many", str(tmp_path / "figures.json"), "--year", "2025", "--workspace", str(new))
    assert done.returncode == 0, done.stderr
    assert json.loads(_run_cli("needed", "2025", str(new)).stdout) == []


@pytest.mark.parametrize("joint", [False, True])
def test_the_listed_figures_are_enough_to_finish_a_return(tmp_path, joint):
    """The builder reads whole California blocks, and the last check only this person's part. A live run met the difference."""
    full, work = tmp_path / "full", tmp_path / "work"
    full.mkdir()
    work.mkdir()
    households.complete_law(full)
    law = json.loads((full / "tax_law_2025.json").read_text())
    filing.make_workspace(work)
    if joint:
        filing.joint_employees(work)
    save_tax_law(2025, create_empty_tax_law(2025), str(work))
    set_figure(2025, "state", create_state_template("CA", 2025), filing.FTB, str(work), applies_to=2025)
    rows, _ = figures_to_fetch(json.loads((work / "taxpayer_profile.json").read_text()), json.loads((work / "tax_law_2025.json").read_text()))
    for row in rows:
        set_figure(2025, row["path"], _get_path(law, row["path"]), filing.FTB if row["path"].startswith("state.") else filing.IRS, str(work), applies_to=2025)
    filing.compute(work)
    assert json.loads(filing.run(work, "receipt", "--for-filing", "--json", subcommand="verify"))["valid"]


@pytest.mark.parametrize("status, key, investment_key", [("MFJ", "mfj", "mfj"), ("QSS", "single", "mfj"), ("HoH", "single", "single"), ("MFS", "single", "mfs")])
def test_a_surviving_spouse_has_the_limits_of_a_joint_return_only_where_the_form_says_so(status, key, investment_key):
    """Schedule 8812 line 9 and Schedule 1-A lines 9 and 17 name the joint return alone. IRC 1411(b) names the surviving spouse too."""
    person = households.profile(status, ALEX, has_qualified_overtime=True) | {"dependents": [{"first_name": "Casey", "ctc_eligible": True, "dob": "2016-05-11"}]}
    law = create_empty_tax_law(2025)
    law["federal"]["niit"]["threshold"] = dict.fromkeys(("single", "mfj", "mfs"))  # fixed by law, so the empty file holds them
    listed, _ = _paths(person, law)
    for name, right in (("child_tax_credit.phase_out_start", key), ("schedule_1a.overtime_cap", key), ("niit.threshold", investment_key)):
        assert {path for path in listed if path.startswith(f"federal.{name}")} == ({f"federal.{name}.{right}"} if (status, name) != ("MFS", "schedule_1a.overtime_cap") else set())


def test_a_state_without_an_income_tax_and_a_profile_with_no_status():
    texas = households.profile("Single", ALEX) | {"address": {"state": "TX"}, "residency": {}}
    listed, notes = _paths(texas)
    assert not any(path.startswith("state.") for path in listed) and not any("NO figures" in note for note in notes)
    with pytest.raises(ValueError, match="same covered year"):
        figures_to_fetch(texas, create_empty_tax_law(2026))
    with pytest.raises(ValueError, match="filing_status"):
        figures_to_fetch({"tax_year": 2025}, create_empty_tax_law(2025))


def test_the_command_prints_the_list(tmp_path):
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(households.profile("Single", ALEX)))
    assert _run_cli("needed", "2025", str(tmp_path)).returncode == 2, "no cache yet"
    assert _run_cli("create", "2025", str(tmp_path)).returncode == 0
    done = _run_cli("needed", "2025", str(tmp_path))
    assert done.returncode == 0, done.stderr
    assert {"federal.tax_table", "state.tax_table"} <= {row["path"] for row in json.loads(done.stdout)}
    assert "state template" in done.stderr
    assert _run_cli("needed", "2026", str(tmp_path)).returncode == 2, "the profile is for another year"
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(households.profile("Married", ALEX)))
    done = _run_cli("needed", "2025", str(tmp_path))
    assert done.returncode == 2 and "Single/MFJ/MFS/HoH/QSS" in done.stderr and "Traceback" not in done.stderr
    (tmp_path / "taxpayer_profile.json").unlink()
    done = _run_cli("needed", "2025", str(tmp_path))
    assert done.returncode == 2 and "taxpayer_profile.json" in done.stderr


def _filled(node, path=""):
    if isinstance(node, dict) and node:
        return set().union(*(_filled(value, f"{path}.{key}".strip(".")) for key, value in node.items()))
    return set() if node in (None, [], {}) else {path}


@pytest.mark.parametrize("name", sorted(advice.CASES))
def test_the_list_of_a_plan_holds_what_the_plans_of_the_evals_read(tmp_path, name):
    """Their 2026 files were written by hand from the official pages, before this list was."""
    workspace = tmp_path.resolve() / "w"
    workspace.mkdir()
    advice.CASES[name].build(workspace)
    person = json.loads((workspace / "taxpayer_profile.json").read_text(encoding="utf-8"))
    empty = create_empty_tax_law(2026) | {"state": create_state_template("CA", 2026)}
    listed = [row["path"] for row in figures_to_fetch(person, empty, plan=True)[0]]
    given = _filled(json.loads((workspace / "tax_law_2026.json").read_text(encoding="utf-8"))) - _filled(empty)
    unlisted = {path for path in given if path.startswith(("federal.", "state.")) and not _covered(path, listed)}
    # The file is the same for everybody. These belong to another filing status, or to a person with an HSA, a child or a gift.
    # The plan reads California's exemption credit of last year, not this one.
    assert {path.split(".")[1] for path in unlisted} <= {"personal_exemption", "dependent_exemption", "child_tax_credit", "qbi_threshold", "salt_cap", "charitable_non_itemizer", "hsa_limits"}
    flags = person["flags"]
    assert not (flags.get("has_hsa") and any("hsa_limits" in path for path in unlisted))
    assert not (flags.get("has_charitable_giving") and "federal.charitable_non_itemizer." + (
        "joint_amount" if person["filing_status"] == "MFJ" else "amount") in unlisted)
    assert "federal.qbi_threshold." + ("mfj" if person["filing_status"] == "MFJ" else "single") not in unlisted


def test_a_plan_is_not_sent_to_look_for_figures_that_are_not_out(tmp_path):
    person = households.profile("Single", ALEX) | {"tax_year": 2026}
    law = create_empty_tax_law(2026) | {"state": create_state_template("CA", 2026)}
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(person))
    (tmp_path / "tax_law_2026.json").write_text(json.dumps(law))
    late = {"federal.tax_table", "state.tax_table", "state.amt", "state.exemption_phaseout", "state.underpayment_screen",
            "state.estimated_tax_safe_harbor", "state.personal_exemption.amount", "state.dependent_exemption.amount"}
    whole, plan = _run_cli("needed", "2026", str(tmp_path)), _run_cli("needed", "2026", "--plan", str(tmp_path))
    assert plan.returncode == 0, plan.stderr
    whole_paths, plan_paths = ({row["path"] for row in json.loads(done.stdout)} for done in (whole, plan))
    assert late <= whole_paths and not late & plan_paths
    assert "two things from tax_law_2025.json" in plan.stderr and "tax_law_2025.json" not in whole.stderr
    assert "do not search for them" in plan.stderr and "do not search for them" not in whole.stderr
    assert "federal.savers_credit" in plan_paths, "2026 is its last year"
    later, _ = figures_to_fetch(person | {"tax_year": 2027}, create_empty_tax_law(2027), plan=True)
    assert "federal.savers_credit" not in {row["path"] for row in later}


def test_the_guide_names_the_command():
    for name in ("SKILL.md", "references/tax-law-fetch.md"):
        assert "tax_law_fetcher.py needed" in (REPO / ".agents/skills/tax-setup" / name).read_text(encoding="utf-8")


def test_the_amounts_that_the_law_fixes_stand_in_words():
    """The reader of the check papers may not use a remembered figure, and the cache has no place for these.

    Section 164(b)(7): 505,000 and 30% for 2026, 500,000 for 2025, both halved on a separate return. Section 129(a)(2): 7,500 from 2026, 5,000
    before. Section 21(a)(2) from 2026: 50% down to 35% from 15,000 of AGI, then down to 20% from 150,000 (joint) or 75,000. Section 170(b)(1)(I): 0.5%."""
    joint, apart, old = (" ".join(figures_fixed_by_law(*key)) for key in ((2026, "MFJ"), (2026, "MFS"), (2025, "Single")))
    for part in ("30% of the modified AGI over 505,000, but not below 10,000", "750,000 of debt", "1,000,000 for a loan from before December 16, 2017",
                 "up to 3,000 for one person and 6,000 for more", "The rate is 50%", "each 4,000 of AGI, or part of it, over 150,000, but not below 20%",
                 "tax-free up to 7,500", "gifts over 0.5% of AGI"):
        assert part in joint, part
    for part in ("15% of the modified AGI over 252,500, but not below 5,000", "375,000 of debt", "over 75,000, but not below 20%", "tax-free up to 3,750"):
        assert part in apart, part
    for part in ("over 500,000, but not below 10,000", "The rate is 35%; one point less for each 2,000 of AGI, or part of it, over 15,000", "tax-free up to 5,000"):
        assert part in old, part
    assert "Schedule 3-A" in joint and "A work or student visa alone is not enough" in joint and "Schedule 3-A" not in old
    assert "gifts" not in old and figures_fixed_by_law(2027, "MFJ") == [] == figures_fixed_by_law(2024, "MFJ")


def test_a_plan_names_the_state_row_of_the_savings_page():
    """Without it /tax-retirement counts no California saving for a 401(k), and nothing said so before that page."""
    def said(code, **more):
        person = households.profile("Single", ALEX) | {"tax_year": 2026, "address": {"state": code}, "residency": {}}
        law = create_empty_tax_law(2026) | {"state": create_state_template(code, 2026)} | more
        return ["retirement_conformity." + code in " ".join(figures_to_fetch(person, law, plan=plan)[1]) for plan in (True, False)]
    assert said("CA") == [True, False] and said("NY") == [True, False]
    assert said("CA", retirement_conformity={"CA": {"tax_year": 2025}}) == [True, False]
    assert said("CA", retirement_conformity={"CA": {"tax_year": 2026}}) == [False, False]
    assert said("FL") == [False, False]
    guide = (Path(__file__).resolve().parents[1] / ".agents/skills/tax-retirement/SKILL.md").read_text(encoding="utf-8")
    assert "State savings require" in guide and "set retirement_conformity." in guide


@pytest.mark.parametrize("state, region", [("CA", "contiguous"), ("HI", "hawaii"), ("AK", "alaska")])
def test_a_plan_with_marketplace_insurance_asks_for_the_poverty_lines(state, region):
    """The year-end page and the Roth ladder name the income where the credit ends only when they are in the file."""
    person = households.profile("Single", ALEX) | {"tax_year": 2026}
    person["address"] = person["address"] | {"state": state}
    law = create_empty_tax_law(2026)
    row = f"federal.premium_tax_credit.poverty_lines.{region}"
    assert not any("poverty" in found["path"] for found in figures_to_fetch(person, law, plan=True)[0])
    person["flags"] |= {"has_marketplace_insurance": True, "has_advance_premium_credit": True}
    rows, notes = figures_to_fetch(person, law, plan=True)
    assert [found["path"] for found in rows if "poverty" in found["path"]] == [row]
    assert any("applicable percentage of Form 8962 for 2026" in note for note in notes)
    assert not any("poverty" in found["path"] for found in figures_to_fetch(person, law)[0])
