"""A return that is made after its due date says so. A right return is not enough: a late payment costs more each month."""

import datetime
import json
from pathlib import Path

import pytest

from agents.lib import receipt
from agents.lib.tax_calendar import late_return_notes

REPO = Path(__file__).resolve().parents[1]
OWES, REFUND = {"line_37_amount_owed": 1200}, {"line_35a_refund": 900}


def _notes(today, form=None, state="CA", california=None, year=2025, plan=None, **flags):
    """Without the last line, which stands in every answer that is not empty."""
    profile = {"tax_year": year, "address": {"state": state}, "flags": flags, "state_filings": plan or {}}
    result = {"meta": {"tax_year": None}, "form_1040": form or REFUND, "california_540": california or {}}
    notes = late_return_notes(profile, result, datetime.date.fromisoformat(today))
    assert not notes or "after a disaster" in notes[-1]
    assert not notes or ("lived and worked outside" in notes[-1]) is (flags.get("lives_abroad") is True)
    return notes[:-1]


OWES_CALIFORNIA = {"ca_amount_owed": 300, "computed_tax_year": 2025}


@pytest.mark.parametrize("today", ["2026-01-20", "2026-04-15"])
def test_a_return_in_time_has_no_note(today):
    assert _notes(today, OWES, california=OWES_CALIFORNIA) == []


def test_a_federal_return_after_april_15():
    [owed] = _notes("2026-04-16", OWES)
    assert all(part in owed for part in ("April 15, 2026", "1,200.00", "/tax-extend", "not filed yet", "not possible"))
    [refund] = _notes("2026-04-16", REFUND)
    assert "no penalty" in refund and "April 17, 2029" in refund and "/tax-extend" not in refund, "a Sunday, then Emancipation Day"
    [even] = _notes("2026-04-16", {"line_37_amount_owed": 0, "line_1z_total_wages": 1})
    assert "file it now" in even and "refund" not in even


def test_a_refund_that_is_too_old_is_called_lost():
    assert "or the refund is lost" in _notes("2029-04-17", REFUND)[0]
    assert "most likely lost" in _notes("2029-04-18", REFUND)[0]


@pytest.mark.parametrize("year, last_day, extended", [
    (2022, "2026-04-15", False), (2027, "2031-04-15", False), (2025, "2029-10-15", True), (2020, "2024-05-17", False), (2019, "2023-07-17", False)])
def test_the_last_day_for_a_refund_counts_from_april_15(year, last_day, extended):
    """Tax withheld counts as paid on April 15 (IRC 6513(b)), also in a year when a weekend moved the return. Notice 2023-21 for 2019 and 2020."""
    day = datetime.date.fromisoformat(last_day)
    assert "or the refund is lost" in _notes(last_day, year=year, filed_extension=extended)[0]
    assert "most likely lost" in _notes((day + datetime.timedelta(1)).isoformat(), year=year, filed_extension=extended)[0]


def test_a_person_abroad_can_still_extend_until_june_15():
    [owed] = _notes("2026-06-15", OWES, state=None, lives_abroad=True)
    assert "June 15, 2026" in owed and "/tax-extend" in owed and "not possible" not in owed
    assert "not possible" in _notes("2026-06-16", OWES, state=None, lives_abroad=True)[0]


def test_an_extension_moves_the_return_and_not_the_payment():
    assert _notes("2026-06-01", REFUND, filed_extension=True) == []
    [owed] = _notes("2026-06-01", OWES, filed_extension=True)
    assert "payment was due April 15, 2026" in owed and "October 15, 2026" in owed
    late = _notes("2026-10-16", REFUND, filed_extension=True)[0]
    assert "federal return" in late and "October 15, 2026" in late


def test_california_gives_everyone_until_october_and_wants_its_money_in_april():
    assert len(_notes("2026-10-15")) == 1, "a refund is in time until October"
    [_, owed] = _notes("2026-06-01", california=OWES_CALIFORNIA)
    assert "California" in owed and "300.00" in owed and "April 15, 2026" in owed
    [_, late] = _notes("2026-10-16", california=OWES_CALIFORNIA)
    assert all(part in late for part in ("California", "October 15, 2026", "300.00", "April 15, 2026"))
    [_, refund] = _notes("2026-10-16")
    assert "October 15, 2026" in refund and "April" not in refund


def test_a_california_balance_that_nobody_worked_out():
    by_hand = {"ca_total_tax": 4000, "ca_amount_owed": 0}
    assert "any balance" in _notes("2026-06-01", california=by_hand)[1] and "any balance" in _notes("2026-10-16", california=by_hand)[1]
    assert len(_notes("2026-06-01", california=by_hand | {"computed_tax_year": 2025})) == 1
    part_year = {"address": {"state": "CA"}, "tax_year": 2025}, {"california_540": None, "california_540nr": OWES_CALIFORNIA}
    assert "300.00" in late_return_notes(*part_year, datetime.date(2026, 6, 1))[1]


def test_the_return_of_another_state_can_be_late_alone():
    """IRS's extension does not move the New York return, and a mover owes a return to the new state."""
    assert "state of NY" in _notes("2026-06-01", REFUND, state="NY", filed_extension=True)[0]
    assert _notes("2026-04-15", REFUND, state="NY", filed_extension=True) == []


def test_a_mover_hears_of_the_new_state(monkeypatch):
    monkeypatch.setattr("agents.lib.capabilities._filing_state", lambda profile: "CA")
    plan = {"CA": {"other_state_obligations": [{"state": "OR", "return_required": True}, {"state": "TX", "return_required": False}]}}
    notes = " ".join(_notes("2026-06-01", state="OR", plan=plan))
    assert "state of OR" in notes and "TX" not in notes


def test_the_state_of_the_return_and_not_of_the_address(monkeypatch):
    """A person who left California during the year files Form 540NR from the new home."""
    monkeypatch.setattr("agents.lib.capabilities._filing_state", lambda profile: "CA")
    assert "300.00" in _notes("2026-06-01", state="TX", california=OWES_CALIFORNIA)[1]
    monkeypatch.undo()
    assert "California" in _notes("2026-06-01", state="ca", california=OWES_CALIFORNIA)[1]
    assert "state of NY" in _notes("2026-04-16", state="NY")[1]
    assert len(_notes("2026-04-16", state="TX")) == 1
    assert len(_notes("2026-04-16", state=None, lives_abroad=True)) == 1


@pytest.mark.parametrize("year, last_day", [(2020, "2021-05-17"), (2019, "2020-07-15"), (2027, "2028-04-18")])
def test_a_moved_date(year, last_day):
    """IRS moved 2019 and 2020 for everyone. April 15, 2028 is a Saturday, and Monday is Emancipation Day in Washington."""
    day = datetime.date.fromisoformat(last_day)
    assert _notes(last_day, year=year) == []
    assert f"{day:%B} {day.day}, {day.year}" in _notes((day + datetime.timedelta(1)).isoformat(), year=year)[0]


def test_the_filing_check_prints_it_and_the_package_does_not(tmp_path, capsys):
    """A note of the gates marks the package as not fully verified. A late date says nothing about the figures."""
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps({"tax_year": 2020, "address": {"state": "CA"}, "flags": {}}))
    (tmp_path / "result.json").write_text(json.dumps({"meta": {"tax_year": 2020}, "form_1040": REFUND}))
    receipt._main(["verify", "--workspace", str(tmp_path), "--for-filing", "--json"])
    assert "May 17, 2021" in json.loads(capsys.readouterr().out)["filing_dates"][0]
    receipt._main(["verify", "--workspace", str(tmp_path), "--for-filing"])
    assert "NOTE: " in capsys.readouterr().out
    receipt._main(["verify", "--workspace", str(tmp_path), "--json"])
    assert "filing_dates" not in json.loads(capsys.readouterr().out)
    assert not any("due" in note for note in receipt.verify(tmp_path, for_filing=True).notes)
    (tmp_path / "result.json").write_text("[]")
    receipt._main(["verify", "--workspace", str(tmp_path), "--for-filing", "--json"])
    assert "filing_dates" not in json.loads(capsys.readouterr().out)


def test_the_guide_tells_the_person():
    assert "`filing_dates`" in (REPO / ".agents/skills/tax-compute/SKILL.md").read_text(encoding="utf-8")
    assert "until June 15" in (REPO / ".agents/skills/tax-extend/SKILL.md").read_text(encoding="utf-8")
