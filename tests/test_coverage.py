"""Setup and the capability gate share the reviewed state form registry."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from agents.lib import capabilities, material_evidence, receipt
from agents.lib.tax_computations.state import registry
from evals.ca_filing_2025 import run, write_json
from tests.test_ca_part_year import profile as ca_part_year_profile
from tests.test_ny_it203 import profile as ny_part_year_profile


def _profile(state, tax_year=2025):
    flags = dict.fromkeys(capabilities._REQUIRED_GATE_FLAGS, False)
    flags.update({rule.flag: False for rule in capabilities.RULES if rule.state == state})
    return {"tax_year": tax_year, "filing_status": "Single", "address": {"state": state}, "flags": flags}


def test_ca_unreviewed_year_coverage_blocks_before_writing_gate_files(tmp_path, capsys):
    data = _profile("CA", tax_year=2026)
    write_json(tmp_path / "taxpayer_profile.json", data)
    assert capabilities._main(["--workspace", str(tmp_path), "--coverage"]) == 2
    output = capsys.readouterr().out
    assert "California Form 540" in output and "unreviewed for TY2026" in output
    assert "Reviewed form years are TY2025" in output
    assert not (tmp_path / receipt.RECEIPT_NAME).exists()
    assert not (tmp_path / material_evidence.FILENAME).exists()
    finding, = capabilities.evaluate(data).blocking
    assert finding.rule_id == "state_form_year_unreviewed"
    assert not finding.acknowledged
    assert finding.form == "California Form 540"
    with pytest.raises(capabilities.CapabilityError, match="state_form_year_unreviewed"):
        capabilities.evaluate(data, extra_acknowledged={finding.rule_id})


@pytest.mark.parametrize(("state", "form", "depth"), [
    ("NC", "North Carolina Form D-400", "computed"),
    ("CA", "California Form 540", "computed_with_worksheets"),
    ("OR", None, "estimate_only"),
])
def test_setup_reports_each_supported_depth(tmp_path, state, form, depth):
    data = _profile(state)
    assert capabilities.coverage(data).depth == depth
    write_json(tmp_path / "taxpayer_profile.json", data)
    row = json.loads(run(tmp_path, "capabilities", "--coverage", "--json"))
    assert row["state"] == state and row["tax_year"] == 2025
    assert row["form"] == form and row["depth"] == depth
    assert row["reviewed"] is (True if form else None)
    assert row["residency"] == ("full_year" if form else None)
    assert not (tmp_path / receipt.RECEIPT_NAME).exists()
    assert not (tmp_path / material_evidence.FILENAME).exists()


@pytest.mark.parametrize(("make_profile", "state", "form"), [
    (ca_part_year_profile, "CA", "California Form 540NR"),
    (ny_part_year_profile, "NY", "New York Form IT-203"),
])
def test_form_variants_select_their_part_year_registry_row(make_profile, state, form):
    selected = capabilities.coverage(make_profile())
    assert selected.state == state and selected.form == form
    assert selected.residency == "part_year_nonresident"
    assert selected.reviewed is True


def test_fl_has_no_income_tax_form_year_gate():
    data = _profile("FL", tax_year=2026)
    assert capabilities.coverage(data).depth == "no_income_tax"
    assert capabilities.coverage(data).reviewed is None
    assert not capabilities.evaluate(data).blocking


def test_ny_it201_unreviewed_year_blocks():
    data = _profile("NY", tax_year=2026)
    assert capabilities.coverage(data).form == "New York Form IT-201"
    finding, = capabilities.evaluate(data).blocking
    assert finding.rule_id == "state_form_year_unreviewed"


def test_coverage_refuses_a_null_year(tmp_path):
    data = _profile("CA", tax_year=None)
    write_json(tmp_path / "taxpayer_profile.json", data)
    assert "tax_year must be a four-digit integer" in run(tmp_path, "capabilities", "--coverage", expected=1)
    with pytest.raises(capabilities.CapabilityError, match="tax_year must be"):
        capabilities.evaluate(data)


def test_readme_contains_the_generated_coverage_table():
    readme = Path(__file__).resolve().parent.parent / "README.md"
    assert registry.coverage_markdown() in readme.read_text(encoding="utf-8")


def test_state_note_uses_the_registry_years(monkeypatch):
    row = registry.BY_CODE["WA"]
    monkeypatch.setitem(registry.BY_CODE, "WA", replace(row, reviewed_years=frozenset({2025, 2026})))
    assert "TY2025, TY2026" in capabilities.evaluate(_profile("WA")).state_note


@pytest.mark.parametrize("flag, rule_id", [
    ("has_unmarked_collectibles_or_qsbs_sale", "special_rate_sale"),
    ("claims_foreign_earned_income_exclusion", "foreign_earned_income")])
def test_a_return_priced_too_low_blocks_and_stays_a_draft(flag, rule_id):
    """Accepting the block does not fix the tax, so it never releases a package."""
    data = _profile("NV")
    data["flags"]["lives_abroad"] = True
    assert capabilities.evaluate(data).blocking == () and capabilities.required_form_items(data) == {}
    data["flags"][flag] = True
    assert [f.rule_id for f in capabilities.evaluate(data).blocking] == [rule_id]
    data["acknowledged_limitations"] = [rule_id]
    assert capabilities.evaluate(data).blocking == ()
    assert list(capabilities.required_form_items(data)) == [f"form.{rule_id}"]
    del data["flags"][flag]
    assert flag in capabilities.evaluate(data).blocking[0].note
