"""A return that is made after its due date says so. A right return is not enough: a late payment costs more each month."""

import datetime
import json
from pathlib import Path

import pytest

from agents.lib import receipt
from agents.lib.tax_calendar import late_return_notes

REPO = Path(__file__).resolve().parents[1]
OWES, REFUND = {"line_37_amount_owed": 1200}, {"line_35a_refund": 900}


def _notes(today, form=None, state="CA", ca_owed=0, **flags):
    profile = {"tax_year": 2025, "address": {"state": state}, "flags": flags}
    result = {"meta": {"tax_year": 2025}, "form_1040": form or REFUND, "california_540": {"ca_amount_owed": ca_owed}}
    return late_return_notes(profile, result, datetime.date.fromisoformat(today))


@pytest.mark.parametrize("today", ["2026-01-20", "2026-04-15"])
def test_a_return_in_time_has_no_note(today):
    assert _notes(today, OWES, ca_owed=300) == []


def test_a_federal_return_after_april_15():
    [owed] = _notes("2026-04-16", OWES)
    assert all(part in owed for part in ("April 15, 2026", "1,200.00", "/tax-extend", "not filed yet"))
    [refund] = _notes("2026-04-16", REFUND)
    assert "no penalty" in refund and "three years" in refund and "/tax-extend" not in refund


def test_an_extension_moves_the_return_and_not_the_payment():
    assert _notes("2026-06-01", REFUND, filed_extension=True) == []
    [owed] = _notes("2026-06-01", OWES, filed_extension=True)
    assert "payment was due April 15, 2026" in owed and "October 15, 2026" in owed
    late = _notes("2026-10-16", REFUND, filed_extension=True)[0]
    assert "federal return" in late and "October 15, 2026" in late


def test_california_gives_everyone_until_october_and_wants_its_money_in_april():
    [_, owed] = _notes("2026-06-01", ca_owed=300)
    assert "California" in owed and "300.00" in owed and "April 15, 2026" in owed
    assert len(_notes("2026-10-15")) == 1, "a refund is in time until October"
    assert "300.00" in late_return_notes({"address": {"state": "CA"}}, {"meta": {"tax_year": 2025}, "california_540nr": {"ca_amount_owed": 300}},
                                         datetime.date(2026, 6, 1))[1]
    [_, late] = _notes("2026-10-16")
    assert "California" in late and "October 15, 2026" in late


def test_a_person_abroad_has_until_june_and_another_state_is_named():
    assert _notes("2026-05-20", REFUND, state=None, lives_abroad=True) == []
    [owed] = _notes("2026-05-20", OWES, state=None, lives_abroad=True)
    assert "payment was due April 15, 2026" in owed and "June 15, 2026" in owed
    assert "June 15, 2026" in _notes("2026-06-16", REFUND, state=None, lives_abroad=True)[0]
    assert "state of NY" in _notes("2026-04-16", state="NY")[1]
    assert len(_notes("2026-04-16", state="TX")) == 1


def test_a_weekend_moves_the_date():
    """April 15, 2028 is a Saturday and Monday, April 17, is Emancipation Day in Washington."""
    profile = {"tax_year": 2027, "address": {"state": "CA"}, "flags": {}}
    result = {"meta": {"tax_year": 2027}, "form_1040": REFUND}
    assert late_return_notes(profile, result, datetime.date(2028, 4, 18)) == []
    assert "April 18, 2028" in late_return_notes(profile, result, datetime.date(2028, 4, 19))[0]


def test_the_filing_check_prints_it_and_the_package_does_not(tmp_path, capsys):
    """A note of the gates marks the package as not fully verified. A late date says nothing about the figures."""
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps({"tax_year": 2020, "address": {"state": "CA"}, "flags": {}}))
    (tmp_path / "result.json").write_text(json.dumps({"meta": {"tax_year": 2020}, "form_1040": REFUND}))
    receipt._main(["verify", "--workspace", str(tmp_path), "--for-filing", "--json"])
    assert "April 15, 2021" in json.loads(capsys.readouterr().out)["filing_dates"][0]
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
