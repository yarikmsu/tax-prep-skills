"""What a person who starts from an empty folder in December meets first."""
import datetime
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agents.lib import capabilities, projection, withholding
from agents.lib.retirement_dashboard import _retirement_state_treatment
from agents.lib.tax_law_fetcher import create_state_template
from tests.test_capabilities import _profile
from tests.test_projection import _declared_standard, _tax_law_2026
from tests.test_withholding import _bonus, _ca_result

REPO = Path(__file__).resolve().parents[1]
YEAR = 2026


@pytest.mark.parametrize("pay, last_payday, today, left", [
    ("biweekly", (12, 17), (12, 25), 1),   # December 31 is still to come
    ("biweekly", (12, 18), (12, 18), 1),   # January 1 is a bank holiday, so that pay comes on December 31
    ("biweekly", (12, 24), (12, 25), 0),   # January 7
    ("biweekly", (12, 3), (12, 25), 1),    # the paystub is one payday old: 17 has passed, 31 has not
    ("biweekly", (12, 17), (12, 31), 0),   # today's payday is over
    ("weekly", (12, 24), (12, 25), 1),
    ("weekly", (12, 25), (12, 25), 1),
    ("weekly", (12, 25), (12, 31), 0),
    ("biweekly", (6, 25), (7, 1), 13),
])
def test_paydays_are_counted_from_the_newest_paystub(pay, last_payday, today, left):
    last, now = datetime.date(YEAR, *last_payday), datetime.date(YEAR, *today)
    assert projection.paychecks_available_for_year(pay, YEAR, now, 99, last) == left


def test_a_payday_in_another_year_or_twice_a_month_keeps_the_share_of_the_year():
    share = projection.paychecks_available_for_year("semimonthly", YEAR, datetime.date(YEAR, 6, 30), 99)
    assert projection.paychecks_available_for_year("semimonthly", YEAR, datetime.date(YEAR, 6, 30), 99, datetime.date(YEAR, 6, 15)) == share == 12
    assert projection.paychecks_available_for_year("biweekly", YEAR, datetime.date(YEAR + 1, 1, 5), 99, datetime.date(YEAR, 12, 17)) == 0


def test_both_reports_see_the_payday_of_december_31(monkeypatch):
    last, now = datetime.date(YEAR, 12, 17), datetime.date(YEAR, 12, 25)
    inputs = _bonus(0, 24400) | {"tax_year": YEAR, "pay_frequency": "biweekly"}
    assert withholding.build_report(_ca_result(), inputs, None, YEAR, last, today=now).inputs.paychecks_remaining == 0, "no paystub"
    inputs["paystub_provenance"] = {"jobs": [{"selected": {"pay_date": "2026-12-17"}}] * 2}
    assert withholding.build_report(_ca_result(), inputs, None, YEAR, last, today=now).inputs.paychecks_remaining == 1
    assert projection.newest_payday(inputs, YEAR) == last and projection.newest_payday(inputs, YEAR + 1) is None
    assert projection.newest_payday({"paystub_provenance": {"jobs": [{"selected": {"pay_date": "soon"}}]}}, YEAR) is None
    other_job = {"paystub_provenance": {"jobs": [*inputs["paystub_provenance"]["jobs"], {"selected": {"pay_date": "2026-12-22"}}]}}
    assert projection.newest_payday(other_job, YEAR) is None, "the payday of another job starts another count"
    monkeypatch.setattr("agents.lib.paystub.validate_projection_provenance", lambda *_: None)  # the import has its own tests
    report = projection.build_report(_declared_standard(inputs), {"tax_year": YEAR, "filing_status": "Single", "dependents": []},
                                     _tax_law_2026(), None, YEAR, last, today=now)
    assert report.proj.paychecks_remaining == 1


def test_an_unreviewed_year_still_allows_a_plan(tmp_path, capsys):
    profile = _profile() | {"tax_year": YEAR}
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(profile), encoding="utf-8")
    assert capabilities._main(["--workspace", str(tmp_path), "--coverage"]) == 2
    said = capsys.readouterr().out
    assert "plan the year: /tax-project" in said and "/tax-verify" in said


def test_california_says_that_it_allows_no_hsa():
    law = {"state": create_state_template("CA", YEAR)}
    allowed, note = _retirement_state_treatment(law, "CA", YEAR, "hsa")
    assert not allowed and "does not allow" in note and "unverified" not in note
    assert "unverified" in _retirement_state_treatment(law, "CA", YEAR, "employee_401k")[1]
    assert "unverified" in _retirement_state_treatment(law, "NY", YEAR, "hsa")[1]


def test_freshness_takes_the_year_the_way_set_does(tmp_path):
    runs = [subprocess.run([sys.executable, "agents/lib/tax_law_fetcher.py", "create", *year, str(tmp_path)], cwd=REPO,
                           capture_output=True, encoding="utf-8") for year in (["2026"], ["--year", "2026"])]
    assert [run.returncode for run in runs] == [0, 0] and runs[0].stdout == runs[1].stdout
    lost = subprocess.run([sys.executable, "agents/lib/tax_law_fetcher.py", "create", "--year"], cwd=REPO, capture_output=True, encoding="utf-8")
    assert lost.returncode == 1 and "not a valid year" in lost.stderr, "it must never fall back to last year and replace that file"


def test_setup_keeps_the_answers_that_it_reads():
    text = " ".join((REPO / ".agents/skills/tax-setup/SKILL.md").read_text(encoding="utf-8").split())
    assert "Where `answers.md` exists for {year}, never copy over it" in text
