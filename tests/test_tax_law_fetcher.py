"""Tests for tax_law_fetcher freshness logic — the sdi_wage_limit year-aware
null exception (Codex P1 on PR #29)."""
import copy
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agents.lib.tax_law_fetcher import (  # noqa: E402
    check_freshness,
    verify_source_pinning,
    _source_host_authoritative,
    create_empty_tax_law,
    create_state_template,
    get_tax_law_path,
    load_tax_law,
    save_tax_law,
)


def _nc_child_table(top_bands):
    """One G.S. 105-153.5(a1) table: $3,000 per child stepping down $500 a band
    to $0, the bound INCLUSIVE ("Up to X"), the top band open. D-401 p.13."""
    return [{"agi_up_to": cap, "per_child": amount}
            for cap, amount in zip(list(top_bands) + [None],
                                   (3000, 2500, 2000, 1500, 1000, 500, 0))]


def _nc_filled(year=2025):
    """The NC template with its TY2025 D-401 figures in it (spec §3's evidence
    column). Test data only — the template ships every one of them None."""
    block = create_state_template("NC")
    block["brackets"] = [{"rate": 0.0425, "min": 0, "max": None}]
    block["rate_tax_year"] = year
    block["standard_deduction"] = {"single": 12750, "mfj": 25500, "mfs": 12750,
                                   "hoh": 19125, "qss": 25500,
                                   "mfs_spouse_itemizes": 0}
    block["child_deduction"] = {
        "mfj_qss": _nc_child_table((40000, 60000, 80000, 100000, 120000, 140000)),
        "hoh": _nc_child_table((30000, 45000, 60000, 75000, 90000, 105000)),
        "single_mfs": _nc_child_table((20000, 30000, 40000, 50000, 60000, 70000)),
    }
    block["itemized"] = {
        "real_estate_tax_cap": {"default": 10000, "mfs": 5000},
        "mortgage_plus_property_tax_cap": 20000,
        "medical_agi_floor_rate": 0.075,
        "claim_of_right": {"repayment_threshold": 3000, "agi_rate": 0.02},
    }
    block["irc_conformity_date"] = "2023-01-01"
    block["estimated_tax"] = {"required_threshold": 1000,
                              "current_year_rate": 0.90,
                              "prior_year_rate": 1.00,
                              "farmer_rate": 0.6667}
    return block


def _ca_synthetic_exemption_phaseout():
    """Complete, invented worksheet inputs for tests of unrelated cache gates."""
    statuses = ("single", "mfj", "mfs", "hoh", "qss")
    return {"threshold": {s: 100000 for s in statuses},
            "band": {s: 1000 for s in statuses}, "reduction_per_step": 10}


def _ca_synthetic_form540_law():
    """Required, invented CA law unrelated to the specific cache gate tested."""
    statuses = ("single", "mfj", "mfs", "hoh", "qss")
    return {"code": "CA",
            "brackets": {k: [{"min": 0, "max": None, "rate": .05}] for k in "xyz"},
            "bracket_schedule_by_status": {"single": "x", "mfs": "x", "mfj": "y", "qss": "y", "hoh": "z"},
            "caleitc": {"income_limit": 33000, "investment_income_limit": 5000},
            "tax_table": {"max_taxable_income": 10000, "rows": [
                {"min": 0, "max": 10001, "tax": dict.fromkeys(statuses, 0)}]},
            "amt": {"tmt_rate": .07, "phaseout_rate": .25, "exemption": dict.fromkeys(statuses[:-1], 1000),
                    "phaseout_start": dict.fromkeys(statuses[:-1], 100000)},
            "schedule_ca": {"fund_asset_minimum": .5},
            "underpayment_screen": {"minimum_balance": dict.fromkeys(statuses, 500),
                                    "tax_fraction": .1}}


def _write_cache(tmp_path, year, sdi_wage_limit="omit"):
    """A minimal fresh cache: only fields the walker will see. Pass
    sdi_wage_limit="omit" to simulate a legacy cache created before the field
    existed (key absent entirely)."""
    state = {"name": "California", "type": "graduated_income",
             "sdi_rate": 0.012,
             "exemption_phaseout": _ca_synthetic_exemption_phaseout(),
                      **_ca_synthetic_form540_law(),
             "itemized_phaseout": {"single": 244000, "mfj": 488000,
                                   "hoh": 366000}}
    if sdi_wage_limit != "omit":
        state["sdi_wage_limit"] = sdi_wage_limit
    data = {
        "tax_year": year,
        "_meta": {"fetched": datetime.now().isoformat()},
        "federal": {"fbar_threshold": 10000, "amt": {"exemption": {"single": 88100, "mfj": 137000, "mfs": 68500}, "phaseout_start": {"single": 626350, "mfj": 1252700, "mfs": 626350}, "rate_28_breakpoint": 239100}},
        "state": state,
        "exchange_rates": {"EUR": 0.92},
    }
    (tmp_path / f"tax_law_{year}.json").write_text(json.dumps(data))


def test_null_sdi_limit_valid_for_2024_plus(tmp_path):
    """Codex P1: SB 951 removed the ceiling for TY2024+ — a correctly-null
    sdi_wage_limit must NOT flag the cache INCOMPLETE forever."""
    _write_cache(tmp_path, 2025, sdi_wage_limit=None)
    result = check_freshness(2025, str(tmp_path))
    assert not any("sdi_wage_limit" in f for f in result["null_fields"])
    assert result["status"] == "FRESH"


def test_null_sdi_limit_flagged_before_2024(tmp_path):
    """Pre-2024 the ceiling existed — a null limit is a genuinely unfetched
    field and must surface as INCOMPLETE."""
    _write_cache(tmp_path, 2023, sdi_wage_limit=None)
    result = check_freshness(2023, str(tmp_path))
    assert any("sdi_wage_limit" in f for f in result["null_fields"])
    assert result["status"] == "INCOMPLETE" and "tax_law_fetcher.py needed 2023" in result["recommendation"]


def test_a_new_california_file_has_only_empty_figures(tmp_path):
    from agents.lib.tax_law_fetcher import create_state_template
    data = create_empty_tax_law(2026)
    data["state"] = create_state_template("CA", tax_year=2026)
    (tmp_path / "tax_law_2026.json").write_text(json.dumps(data))
    assert "wrong" not in check_freshness(2026, str(tmp_path))["recommendation"], "it would send the agent to figures that are not published"


def test_a_minimum_tax_rate_that_is_not_out_yet_is_empty_and_not_wrong():
    """In January the amounts of Schedule P are out and its rate is not: two first-day runs were told to correct it."""
    from agents.lib.tax_computations.state.ca import _ca_amt_law
    from agents.lib.tax_law_fetcher import _incomplete_advice
    every = {"single": 95902, "mfj": 127872, "mfs": 63932, "hoh": 95902}
    for rate, wrong in ((None, False), ("7%", True)):
        with pytest.raises(ValueError, match="state.amt.tmt_rate") as refused:
            _ca_amt_law({"amt": {"exemption": every, "phaseout_start": every, "phaseout_rate": .25, "tmt_rate": rate}})
        assert ("they are wrong" in _incomplete_advice([str(refused.value)], 2026)) == wrong


def test_an_empty_minimum_tax_rate_hides_no_wrong_figure(tmp_path):
    from agents.lib.tax_computations.state.ca import validate_ca_return_law
    from evals import ca_filing_2025
    ca_filing_2025.seed_law(tmp_path)
    law = json.loads((tmp_path / ca_filing_2025.LAW).read_text())["state"]
    validate_ca_return_law(law)
    law["amt"]["tmt_rate"] = None
    with pytest.raises(ValueError, match="tmt_rate is not fetched"):
        validate_ca_return_law(law)
    for block, key in (("underpayment_screen", "tax_fraction"), ("schedule_ca", "fund_asset_minimum"), ("amt", "phaseout_rate")):
        wrong = copy.deepcopy(law)
        wrong[block][key] = 10
        with pytest.raises(ValueError, match=key):
            validate_ca_return_law(wrong)


def test_a_figure_from_a_draft_is_named_until_the_final_form_replaces_it(tmp_path):
    (tmp_path / "tax_law_2026.json").write_text(json.dumps(create_empty_tax_law(2026)))
    final, draft = "https://www.irs.gov/pub/irs-drop/rp-25-32.pdf", "https://www.irs.gov/pub/irs-dft/i1040sca--dft.pdf"
    set_figure(2026, "federal.salt_cap.mfs_amount", 20200, final, str(tmp_path), applies_to=2026)
    assert "draft" not in check_freshness(2026, str(tmp_path))["recommendation"]
    set_figure(2026, "federal.salt_cap.amount", 40400, draft, str(tmp_path), applies_to=2026)
    assert "These come from an IRS draft: federal.salt_cap.amount." in check_freshness(2026, str(tmp_path))["recommendation"]
    set_figure(2026, "federal.salt_cap.amount", 40400, final, str(tmp_path), applies_to=2026)
    assert "draft" not in check_freshness(2026, str(tmp_path))["recommendation"]
    block = json.loads((tmp_path / "tax_law_2026.json").read_text())["federal"]["salt_cap"]
    set_figure(2026, "federal.salt_cap", block, draft, str(tmp_path), applies_to=2026)
    parts = [key for key, value in block.items() if value is not None and not key.startswith("_")]
    for part in parts:
        assert "IRS draft: federal.salt_cap." in check_freshness(2026, str(tmp_path))["recommendation"]
        set_figure(2026, f"federal.salt_cap.{part}", block[part], final, str(tmp_path), applies_to=2026)
    assert "IRS draft" not in check_freshness(2026, str(tmp_path))["recommendation"]


@pytest.mark.parametrize("field, wrong", [
    ("federal.salt_cap", False), ("exchange_rates (no rates loaded)", False), ("federal.irmaa.tiers.single (empty list)", False),
    ("federal.amt (expected dict/list, got None)", False), ("state.sdi_wage_limit (key absent — required)", False),
    ("federal.brackets (expected dict/list, got str: 'x')", True), ("tax_year (cache declares 2024 but was loaded for 2025)", True),
    ("_sources.federal (non-authoritative source 'https://blog.example')", True),
    ("_sources.state.FL (key absent — requires a separate source pin)", True),
    ("state.exemption_phaseout.threshold.single must be a number, got None", False),
    ("_provenance.federal.salt_cap (applies_to 2024)", True), ("federal.salt_cap: must be 40000", True)])
def test_an_incomplete_file_names_its_wrong_figures_apart_from_the_empty_ones(field, wrong):
    """An empty figure can concern nobody here. A wrong one never can wait, and the `needed` list does not show it."""
    from agents.lib.tax_law_fetcher import _incomplete_advice
    advice = _incomplete_advice([field], 2025)
    assert (f"Correct these first, they are wrong: {field.split(' (')[0].split(':')[0]}" in advice) == wrong
    assert ("leave the others empty" in advice) != wrong and ("last section" in advice) != wrong


def test_populated_sdi_limit_never_flagged(tmp_path):
    _write_cache(tmp_path, 2023, sdi_wage_limit=153164)
    result = check_freshness(2023, str(tmp_path))
    assert not any("sdi_wage_limit" in f for f in result["null_fields"])


def test_absent_sdi_key_flagged_for_pre_2024_ca(tmp_path):
    """Codex P2 round 12: a legacy pre-2024 CA cache created before the field
    existed has NO sdi_wage_limit key — the walker only visits present keys,
    so without the explicit check it reported FRESH and nothing ever prompted
    the refetch the excess-SDI credit needs."""
    _write_cache(tmp_path, 2023)  # key absent
    result = check_freshness(2023, str(tmp_path))
    assert any("sdi_wage_limit" in f and "absent" in f
               for f in result["null_fields"])
    assert result["status"] == "INCOMPLETE"


def test_absent_sdi_key_fine_for_2024_plus_ca(tmp_path):
    """TY2024+ has no ceiling — an absent key is as valid as a null one."""
    _write_cache(tmp_path, 2025)  # key absent
    result = check_freshness(2025, str(tmp_path))
    assert not any("sdi_wage_limit" in f for f in result["null_fields"])
    assert result["status"] == "FRESH"


@pytest.mark.parametrize("block", [None, {"income_limit": 33000},
                                  {"income_limit": False, "investment_income_limit": 5000}])
def test_unusable_ca_family_credit_limits_make_the_cache_incomplete(tmp_path, block):
    _write_cache(tmp_path, 2025)
    path = tmp_path / "tax_law_2025.json"
    data = json.loads(path.read_text())
    if block is None:
        del data["state"]["caleitc"]
    else:
        data["state"]["caleitc"] = block
    path.write_text(json.dumps(data))
    report = check_freshness(2025, str(tmp_path))
    assert report["status"] == "INCOMPLETE"
    assert any(field.startswith("state.caleitc.") for field in report["null_fields"])


def test_a_zero_ca_family_credit_limit_is_the_unfetched_state():
    """A state amount may be a real zero; these limits never are."""
    from agents.lib.tax_law_fetcher import TaxLawSetError, _check_number

    _check_number("state.personal_exemption.amount", 0)
    for key in ("income_limit", "investment_income_limit"):
        with pytest.raises(TaxLawSetError, match="unfetched state wearing a number"):
            _check_number(f"state.caleitc.{key}", 0)


def test_empty_underpayment_rates_not_flagged(tmp_path):
    """Self-review (PR #31): an empty federal.underpayment_rates is
    legitimate — a withholding-only taxpayer never needs the §6621 timeline,
    and compute_form_2210 degrades loudly at the point of need. Flagging it
    would nag INCOMPLETE forever (the sdi_wage_limit precedent)."""
    data = {
        "tax_year": 2025,
        "_meta": {"fetched": datetime.now().isoformat()},
        "federal": {"fbar_threshold": 10000, "underpayment_rates": [], "amt": {"exemption": {"single": 88100, "mfj": 137000, "mfs": 68500}, "phaseout_start": {"single": 626350, "mfj": 1252700, "mfs": 626350}, "rate_28_breakpoint": 239100}},
        "state": {"name": "California", "type": "graduated_income",
                  "sdi_rate": 0.012,
                  "exemption_phaseout": _ca_synthetic_exemption_phaseout(),
                      **_ca_synthetic_form540_law(),
                  "itemized_phaseout": {"single": 244000, "mfj": 488000,
                                        "hoh": 366000}},
        "exchange_rates": {"EUR": 0.92},
    }
    (tmp_path / "tax_law_2025.json").write_text(json.dumps(data))
    result = check_freshness(2025, str(tmp_path))
    assert not any("underpayment_rates" in f for f in result["null_fields"])
    assert result["status"] == "FRESH"

def test_unfetched_charitable_substantiation_limits_are_not_a_freshness_gap(tmp_path):
    """AA133: the applicable-law gate requires these only for current
    itemized gifts, so a null block is the default for everyone else."""
    from agents.lib.tax_computations.charitable import SUBSTANTIATION_LIMITS

    _write_cache(tmp_path, 2025)
    path = tmp_path / "tax_law_2025.json"
    data = json.loads(path.read_text())
    data["federal"]["charitable_substantiation"] = dict.fromkeys(SUBSTANTIATION_LIMITS)
    path.write_text(json.dumps(data))
    result = check_freshness(2025, str(tmp_path))
    assert not any("charitable_substantiation" in f for f in result["null_fields"]), result
    assert result["status"] == "FRESH"


def test_absent_itemized_phaseout_flagged_for_ca(tmp_path):
    """Codex P2 (PR #33): a pre-D1 CA cache has no itemized_phaseout key —
    the walker only visits present keys, so without the explicit guard it
    reported FRESH while compute_ca_itemized silently skipped the §17077
    phase-out (overstating high-AGI CA itemized deductions)."""
    data = {
        "tax_year": 2025,
        "_meta": {"fetched": datetime.now().isoformat()},
        "federal": {"fbar_threshold": 10000},
        "state": {"name": "California", "sdi_rate": 0.012},
        "exchange_rates": {"EUR": 0.92},
    }
    (tmp_path / "tax_law_2025.json").write_text(json.dumps(data))
    result = check_freshness(2025, str(tmp_path))
    assert any("itemized_phaseout" in f and "absent" in f
               for f in result["null_fields"])
    assert result["status"] == "INCOMPLETE"

def test_absent_amt_key_flagged(tmp_path):
    """Review P2 (PR #34): a pre-D9 cache has no federal.amt key — without
    the guard it reported FRESH while Form 6251 could only hard-error at
    point of need with no earlier refetch prompt."""
    data = {
        "tax_year": 2025,
        "_meta": {"fetched": datetime.now().isoformat()},
        "federal": {"fbar_threshold": 10000},
        "state": {"name": "California", "sdi_rate": 0.012,
                  "itemized_phaseout": {"single": 244000, "mfj": 488000,
                                        "hoh": 366000}},
        "exchange_rates": {"EUR": 0.92},
    }
    (tmp_path / "tax_law_2025.json").write_text(json.dumps(data))
    result = check_freshness(2025, str(tmp_path))
    assert any("federal.amt" in f and "absent" in f
               for f in result["null_fields"])


# --------------------------------------------------------------------------
# H4 (K2) — tax-law source pinning
# --------------------------------------------------------------------------

def test_source_host_authoritative_accepts_primary_and_rejects_others():
    assert _source_host_authoritative("https://www.irs.gov/pub/irs-drop/rp-24-40.pdf")
    assert _source_host_authoritative("https://ftb.ca.gov/forms/2025/index.html")
    assert _source_host_authoritative("https://www.law.cornell.edu/uscode/text/26/423")
    # subdomain of an authoritative base domain
    assert _source_host_authoritative("https://apps.irs.gov/app/x")
    # Codex P1 (PR #48): ANY .gov is authoritative (registry-restricted to US
    # government) — so state tax authorities work without enumerating 50 states.
    assert _source_host_authoritative("https://www.tax.ny.gov/pit/file/tax_tables.htm")
    assert _source_host_authoritative("https://www.nj.gov/treasury/taxation/")
    assert _source_host_authoritative("https://revenue.wi.gov/x")
    # non-primary / malformed / empty → not authoritative
    assert not _source_host_authoritative("https://smartasset.com/taxes/brackets")
    assert not _source_host_authoritative("https://en.wikipedia.org/wiki/Tax")
    assert not _source_host_authoritative("irs.gov not a url")
    assert not _source_host_authoritative("")
    assert not _source_host_authoritative(None)
    # a .gov lookalike must resolve to a NON-.gov host → rejected
    assert not _source_host_authoritative("https://irs.gov.evil.com/x")
    assert not _source_host_authoritative("https://irs.gov.co/x")


def test_source_requires_http_scheme():
    # Codex P2 (PR #48 round 3): a non-web scheme with a gov hostname is not a
    # retrievable authoritative source — reject javascript:/file:/ftp:/data:.
    assert not _source_host_authoritative("javascript://www.irs.gov/x")
    assert not _source_host_authoritative("file://www.irs.gov/etc/passwd")
    assert not _source_host_authoritative("ftp://www.irs.gov/x")
    assert not _source_host_authoritative("data://www.irs.gov/x")
    assert _source_host_authoritative("https://www.irs.gov/x")
    assert _source_host_authoritative("http://www.irs.gov/x")


def test_verify_source_pinning_state_name_normalizes_to_code():
    # Codex P2 (PR #48 round 3): a legacy state block with only `name`
    # normalizes to the documented state.<CODE> pin key, not state.<Name>.
    d = _populated()
    d["state"] = {"name": "California",
                  "brackets": [{"rate": 0.01, "min": 0, "max": 10000}]}
    u = verify_source_pinning(d)["unpinned"]
    assert "state.CA" in u
    assert not any(x.startswith("state.Cal") for x in u)
    d["_sources"] = {"state.CA": "https://www.ftb.ca.gov/forms/2025/"}
    assert "state.CA" not in verify_source_pinning(d)["unpinned"]


def test_verify_source_pinning_audits_exchange_rates():
    # Codex P2 (PR #48 round 3): fetched exchange rates scale reported USD
    # foreign income / FBAR values — they must be source-pinned too.
    d = create_empty_tax_law(2025)
    d["exchange_rates"] = {"EUR": 0.92, "GBP": 0.78}
    assert "exchange_rates" in verify_source_pinning(d)["unpinned"]
    d["_sources"] = {"exchange_rates":
                     "https://www.irs.gov/individuals/international-taxpayers/"
                     "yearly-average-currency-exchange-rates"}
    assert "exchange_rates" not in verify_source_pinning(d)["unpinned"]


def _populated(year=2025):
    d = create_empty_tax_law(year)
    d["federal"]["filing_statuses"]["single"]["standard_deduction"] = 15000
    d["federal"]["filing_statuses"]["single"]["brackets"] = [
        {"rate": 0.10, "min": 0, "max": 11925}]
    d["federal"]["capital_gains_rates"] = {"zero_pct_limit": 48350,
                                           "fifteen_pct_limit": 533400}
    return d


def test_verify_source_pinning_flags_non_authoritative_and_unpinned():
    d = _populated()
    d["_sources"] = {"federal.filing_statuses": "https://blog.example.com/brackets"}
    r = verify_source_pinning(d)
    assert r["non_authoritative"] == [
        ("federal.filing_statuses", "https://blog.example.com/brackets")]
    # capital_gains_rates is populated but has no _sources pin → unpinned
    assert "federal.capital_gains_rates" in r["unpinned"]


def test_verify_source_pinning_clean_when_all_authoritative():
    d = _populated()
    d["_sources"] = {
        "federal.filing_statuses": "https://www.irs.gov/pub/irs-drop/rp.pdf",
        "federal.capital_gains_rates": "https://www.irs.gov/taxtopics/tc409",
    }
    r = verify_source_pinning(d)
    assert r["non_authoritative"] == []
    assert r["unpinned"] == []


def test_verify_source_pinning_audits_all_fetched_blocks_not_just_two():
    # Codex P2 (PR #48 round 2): the unpinned audit covers EVERY fetched federal
    # block (derived from the schema), not just filing_statuses + capital_gains.
    d = create_empty_tax_law(2025)
    d["federal"]["child_tax_credit"] = {"amount_per_child": 2200,
                                        "refundable_limit": 1700}
    d["federal"]["social_security"]["wage_base"] = 176100
    r = verify_source_pinning(d)
    assert "federal.child_tax_credit" in r["unpinned"]
    assert "federal.social_security" in r["unpinned"]


def test_verify_source_pinning_excludes_structural_constant_blocks():
    # se_tax / niit / additional_medicare_tax / form_8938_thresholds /
    # foreign_tax_credit_simplified ship fully-seeded (bill-fixed rates), so they
    # are NOT fetched figures and must not raise a false unpinned advisory. An
    # empty cache (all blocks == their seed) must produce ZERO advisories.
    d = create_empty_tax_law(2025)
    assert verify_source_pinning(d)["unpinned"] == []
    # even with real data elsewhere, the structural blocks never appear
    d["federal"]["filing_statuses"]["single"]["standard_deduction"] = 15000
    d["federal"]["filing_statuses"]["single"]["brackets"] = [
        {"rate": 0.10, "min": 0, "max": 11925}]
    unpinned = verify_source_pinning(d)["unpinned"]
    for structural in ("federal.se_tax", "federal.niit",
                       "federal.additional_medicare_tax",
                       "federal.form_8938_thresholds",
                       "federal.foreign_tax_credit_simplified"):
        assert structural not in unpinned


def test_verify_source_pinning_state_is_single_block():
    # Codex P2 (PR #48): the cache holds ONE state as a flat block under
    # `state` (state.code/state.brackets/…), so pinning is by the single
    # `state.<code>` key /tax-setup records — NOT per state field.
    d = _populated()
    d["state"] = {"code": "CA", "name": "California",
                  "brackets": [{"rate": 0.01, "min": 0, "max": 10000}]}
    r = verify_source_pinning(d)
    # the single expected state pin is "state.CA", never state.code/state.name
    assert "state.CA" in r["unpinned"]
    assert not any(u.startswith("state.") and u != "state.CA"
                   for u in r["unpinned"])
    # a state.CA pin satisfies it
    d["_sources"] = {"state.CA": "https://www.ftb.ca.gov/forms/2025/"}
    r2 = verify_source_pinning(d)
    assert "state.CA" not in r2["unpinned"]
    assert r2["non_authoritative"] == []


def test_verify_source_pinning_fl_requires_separate_county_rate_pin():
    """FL's two independently-fetched rates need two provenance keys."""
    d = create_empty_tax_law(2025)
    fl = create_state_template("FL")
    fl["sales_tax"]["state_rate"] = 0.06
    fl["sales_tax"]["county_surtax_rate"] = 0.01
    d["state"] = fl
    d["_sources"] = {
        "state.FL":
            "https://floridarevenue.com/taxes/taxesfees/Pages/sales_tax.aspx",
    }

    assert "state.FL.county_surtax_rate" in \
        verify_source_pinning(d)["unpinned"]

    d["_sources"]["state.FL.county_surtax_rate"] = (
        "https://floridarevenue.com/Forms_library/current/dr15dss.pdf")
    state_unpinned = [p for p in verify_source_pinning(d)["unpinned"]
                      if p.startswith("state.FL")]
    assert state_unpinned == []


def test_verify_source_pinning_malformed_sources_raises():
    d = _populated()
    d["_sources"] = ["not", "a", "dict"]
    try:
        verify_source_pinning(d)
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_freshness_non_authoritative_source_is_incomplete(tmp_path):
    d = _populated()
    d["_meta"] = {"fetched": datetime.now().isoformat()}
    d["state"] = {"name": "California", "sdi_rate": 0.012,
                  "itemized_phaseout": {"single": 244000, "mfj": 488000,
                                        "hoh": 366000}}
    d["federal"]["amt"] = {"exemption": {"single": 88100, "mfj": 137000,
                                         "mfs": 68500},
                           "phaseout_start": {"single": 626350, "mfj": 1252700,
                                              "mfs": 626350},
                           "rate_28_breakpoint": 239100}
    d["exchange_rates"] = {"EUR": 0.92}
    d["_sources"] = {"federal.filing_statuses": "https://smartasset.com/x"}
    (tmp_path / "tax_law_2025.json").write_text(json.dumps(d))
    result = check_freshness(2025, str(tmp_path))
    assert result["status"] == "INCOMPLETE"
    assert any("non-authoritative" in f and "federal.filing_statuses" in f
               for f in result["null_fields"])


def test_freshness_unpinned_is_advisory_not_status_flip(tmp_path):
    # A FRESH, timestamped cache with a populated core block but NO _sources
    # stays FRESH and carries the unpinned advisory (legacy caches predate the
    # field). Built minimally (only present keys are walked) so the sole
    # freshness signal is the unpinned source, not an unrelated null.
    d = {
        "tax_year": 2025,
        "_meta": {"fetched": datetime.now().isoformat()},
        "federal": {
            "fbar_threshold": 10000,
            "filing_statuses": {"single": {"standard_deduction": 15000,
                                           "brackets": [{"rate": 0.10, "min": 0,
                                                         "max": None}]}},
            "amt": {"exemption": {"single": 88100, "mfj": 137000, "mfs": 68500},
                    "phaseout_start": {"single": 626350, "mfj": 1252700,
                                       "mfs": 626350},
                    "rate_28_breakpoint": 239100},
        },
        "state": {"name": "California", "type": "graduated_income",
                  "sdi_rate": 0.012,
                  "exemption_phaseout": _ca_synthetic_exemption_phaseout(),
                      **_ca_synthetic_form540_law(),
                  "itemized_phaseout": {"single": 244000, "mfj": 488000,
                                        "hoh": 366000}},
        "exchange_rates": {"EUR": 0.92},
    }
    (tmp_path / "tax_law_2025.json").write_text(json.dumps(d))
    result = check_freshness(2025, str(tmp_path))
    assert result["status"] == "FRESH"
    assert "federal.filing_statuses" in result["unpinned_sources"]
    assert "UNPINNED" in result["recommendation"]


class TestStateRegimeType:
    def test_ca_ny_are_graduated_income(self):
        assert create_state_template("CA")["type"] == "graduated_income"
        assert create_state_template("NY")["type"] == "graduated_income"

    def test_generic_fallback_has_no_type_key(self):
        # Deliberate: unknown states keep pre-existing freshness behavior;
        # regimes are typed one modeled state at a time. CO (not on the
        # type-none allowlist) is the "truly unmodeled" example — round-3
        # finding D moved TX (and AK/NV/SD/WY) off the generic fallback onto
        # a minimal none-template; see TestNoTaxStateTemplates.
        assert "type" not in create_state_template("CO")

    def test_fl_template_shape(self):
        t = create_state_template("FL")
        assert t["code"] == "FL"
        assert t["type"] == "none"
        assert t["no_income_tax"] is True
        # No bracket/deduction keys: the freshness walker flags every empty
        # list, so a no-income-tax state structures them OUT (playbook step 1).
        assert "brackets" not in t
        assert "standard_deduction" not in t
        assert t["sales_tax"]["state_rate"] is None
        assert t["sales_tax"]["county_surtax_rate"] is None


class TestNoTaxStateTemplates:
    """Round-3 finding D: assigning type:none onto the generic type-less
    fallback (null standard_deduction + empty brackets) nagged INCOMPLETE
    forever for an allowed no-tax state. create_state_template now takes an
    OPTIONAL `tax_year` kwarg and returns a minimal none-template (mirroring
    FL's shape, minus the FL-only sales_tax block) for AK/NV/SD/TX/WY
    unconditionally, and for TN only when tax_year >= the Hall-tax repeal
    year (2021)."""

    @pytest.mark.parametrize("code", ["AK", "NV", "SD", "TX", "WY"])
    def test_always_none_states_get_minimal_template(self, code):
        t = create_state_template(code)
        assert t["code"] == code
        assert t["type"] == "none"
        assert t["no_income_tax"] is True
        assert "brackets" not in t
        assert "standard_deduction" not in t
        assert "sales_tax" not in t  # FL-only block, not extended

    def test_tx_template_shape(self):
        t = create_state_template("TX")
        assert t["code"] == "TX"
        assert t["name"] == "Texas"
        assert t["type"] == "none"
        assert t["no_income_tax"] is True
        assert "brackets" not in t
        assert "standard_deduction" not in t

    def test_tn_without_tax_year_keeps_generic_fallback(self):
        # No resolvable year — never guess "none" for TN.
        t = create_state_template("TN")
        assert "type" not in t
        assert "brackets" in t

    def test_tn_2020_keeps_generic_fallback(self):
        # Pre-repeal: TN still owed the Hall tax in TY2020.
        t = create_state_template("TN", tax_year=2020)
        assert "type" not in t
        assert "brackets" in t

    def test_tn_2021_gets_minimal_none_template(self):
        # First repeal year — the >= boundary.
        t = create_state_template("TN", tax_year=2021)
        assert t["code"] == "TN"
        assert t["name"] == "Tennessee"
        assert t["type"] == "none"
        assert t["no_income_tax"] is True
        assert "brackets" not in t
        assert "standard_deduction" not in t

    def test_fl_unaffected_by_tax_year_param(self):
        assert create_state_template("FL") == create_state_template("FL", tax_year=2025)

    def test_ca_unaffected_by_tax_year_param(self):
        assert create_state_template("CA") == create_state_template("CA", tax_year=2025)

    def test_generic_co_unaffected_by_tax_year_param(self):
        t = create_state_template("CO", tax_year=2025)
        assert "type" not in t
        assert t == create_state_template("CO")

    def test_tx_none_cache_is_freshness_clean(self, tmp_path):
        data = create_empty_tax_law(2025)
        data["state"] = create_state_template("TX")
        save_tax_law(2025, data, str(tmp_path))
        res = check_freshness(2025, str(tmp_path))
        nulls = [f for f in res["null_fields"]
                 if f == "state" or f.startswith("state.") or f.startswith("state ")]
        assert nulls == []


class TestFlFreshness:
    def _state_nulls(self, res):
        return [f for f in res["null_fields"]
                if f == "state" or f.startswith("state.") or f.startswith("state ")]

    def test_fl_block_clean_once_both_rates_fetched(self, tmp_path):
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        fl["sales_tax"]["state_rate"] = 0.06
        fl["sales_tax"]["county_surtax_rate"] = 0.01
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        assert self._state_nulls(check_freshness(2025, str(tmp_path))) == []

    def test_unfetched_sales_tax_rates_are_flagged(self, tmp_path):
        data = create_empty_tax_law(2025)
        data["state"] = create_state_template("FL")
        save_tax_law(2025, data, str(tmp_path))
        assert self._state_nulls(check_freshness(2025, str(tmp_path))) == [
            "state.sales_tax.state_rate",
            "state.sales_tax.county_surtax_rate",
        ]

    def test_legacy_single_pin_forces_fl_provenance_migration(self, tmp_path):
        """The old county-table `state.FL` pin must not bless state_rate."""
        fl = create_state_template("FL")
        fl["sales_tax"]["state_rate"] = 0.06
        fl["sales_tax"]["county_surtax_rate"] = 0.01
        data = {
            "tax_year": 2025,
            "federal": {
                "fbar_threshold": 10000,
                "amt": {
                    "exemption": {"single": 88100, "mfj": 137000,
                                  "mfs": 68500},
                    "phaseout_start": {"single": 626350, "mfj": 1252700,
                                       "mfs": 626350},
                    "rate_28_breakpoint": 239100,
                },
            },
            "state": fl,
            "exchange_rates": {"EUR": 0.92},
            "_sources": {
                # Legacy schema: this sole pin named the county table while
                # state_rate was the template's hardcoded 0.06 seed.
                "state.FL":
                    "https://floridarevenue.com/Forms_library/current/dr15dss.pdf",
            },
        }
        save_tax_law(2025, data, str(tmp_path))

        legacy = check_freshness(2025, str(tmp_path))
        assert legacy["status"] == "INCOMPLETE"
        assert any(f.startswith("_sources.state.FL.county_surtax_rate")
                   and "refetch legacy FL caches" in f
                   for f in legacy["null_fields"])

        data["_sources"] = {
            "state.FL":
                "https://floridarevenue.com/taxes/taxesfees/Pages/sales_tax.aspx",
            "state.FL.county_surtax_rate":
                "https://floridarevenue.com/Forms_library/current/dr15dss.pdf",
        }
        save_tax_law(2025, data, str(tmp_path))
        migrated = check_freshness(2025, str(tmp_path))
        assert migrated["status"] == "FRESH"
        assert not any("legacy FL caches" in f
                       for f in migrated["null_fields"])

    def test_empty_state_dict_still_flagged(self, tmp_path):
        # {} keeps meaning "not configured"; only a POSITIVE type:"none"
        # means "no tax". Regression pin on the existing check.
        data = create_empty_tax_law(2025)
        save_tax_law(2025, data, str(tmp_path))
        assert "state (no state tax data configured)" in \
            check_freshness(2025, str(tmp_path))["null_fields"]


class TestScalarByDesignThresholds:
    """`_EXPECT_STRUCTURED` matches on the KEY NAME, and `threshold` is a dict
    keyed by filing status nearly everywhere it appears. CA's mental-health
    services surcharge is the exception — Prop 63 / R&TC §17043 set a flat
    $1,000,000 threshold and never indexed it, so `create_state_template`
    hardcodes a bare int.

    The key-name rule therefore flagged the toolkit's OWN canonical CA template,
    and every California return reported INCOMPLETE at /tax-compute Step 0.5
    forever. That is worse than the sdi_wage_limit / underpayment_rates /
    phaseout_rate nags that preceded it, because Step 0.5 says INCOMPLETE plus
    no live web means STOP: a gate that fires on correct data teaches the agent
    to reason its way past the gate. Observed end to end — an agent hit this,
    correctly diagnosed the false positive, reclassified the cache FRESH, and
    computed a full return on placeholder brackets.

    The exemption is keyed by PATH so it cannot leak: a scalar `niit.threshold`
    is still corruption and must still flag.
    """

    def _nulls(self, tmp_path, mutate=None):
        data = create_empty_tax_law(2025)
        data["state"] = create_state_template("CA")
        if mutate:
            mutate(data)
        save_tax_law(2025, data, str(tmp_path))
        return check_freshness(2025, str(tmp_path))["null_fields"]

    def test_ca_surcharge_threshold_is_not_flagged(self, tmp_path):
        assert not [f for f in self._nulls(tmp_path) if "mental_health" in f], (
            "the canonical CA template must not report itself INCOMPLETE")

    def test_the_exemption_does_not_leak_to_other_thresholds(self, tmp_path):
        def scalarize(d):
            d["federal"]["niit"]["threshold"] = 200000

        flagged = [f for f in self._nulls(tmp_path, scalarize)
                   if f.startswith("federal.niit.threshold")]
        assert flagged and "expected dict/list" in flagged[0], (
            "niit.threshold is per-filing-status; a bare scalar is corruption "
            f"and must still flag. got: {flagged}")

    def test_a_null_surcharge_threshold_is_still_a_gap(self, tmp_path):
        def blank(d):
            d["state"]["mental_health_surcharge"]["threshold"] = None

        flagged = [f for f in self._nulls(tmp_path, blank) if "mental_health" in f]
        assert flagged, "a missing threshold is still a gap, exempt or not"
        assert "expected dict/list" not in flagged[0], (
            "an exempt path must not tell the reader to supply a dict for a "
            f"field that is a scalar by design. got: {flagged[0]}")

    # Every state this repo models a template for.
    STATES = ("CA", "NY", "NC", "NJ", "FL", "TX", "WA")

    def test_no_state_template_trips_the_shape_rule_on_its_own_data(self, tmp_path):
        """The class-level invariant, not just the one field that bit us.

        `_EXPECT_STRUCTURED` matches key NAMES, so ANY template hardcoding an
        unindexed statutory scalar at one of those names flags itself — and
        pinning the individual path catches this one while missing the fifth.
        CA's surcharge was the fourth field of this shape after sdi_wage_limit,
        underpayment_rates and phaseout_rate, which is the signal that
        instance-level tests were not holding the line.

        So walk every template and assert none of them provokes a SHAPE
        complaint about its own canonical data. A `got None` complaint is a
        real gap and stays in scope; only `got <scalar>` is the false positive
        this guards. The next one fails HERE, when the template is added.
        """
        offenders = []
        for st in self.STATES:
            data = create_empty_tax_law(2025)
            data["state"] = create_state_template(st)
            save_tax_law(2025, data, str(tmp_path))
            offenders += [
                f"{st}: {f}"
                for f in check_freshness(2025, str(tmp_path))["null_fields"]
                if "expected dict/list, got" in f and "got None" not in f
            ]
        assert not offenders, (
            "a state template reports its OWN correct data as malformed, so "
            "every return for that state stops at /tax-compute Step 0.5 — and "
            "a gate that fires on correct data teaches the agent to override "
            "it. Either give the field its real dict shape, or add its exact "
            f"path to _SCALAR_BY_DESIGN. {offenders}")

    def test_a_filled_nc_template_raises_no_complaint_at_all(self, tmp_path):
        """The template-level check with the data FILLED IN. An unfetched
        template nagging is correct; a correctly fetched one nagging is the
        false positive this class exists to stop. North Carolina carries two
        shapes no earlier template had — a one-band schedule and three
        child-deduction tables whose top band is open — so it is checked
        against its canonical TY2025 figures, not only its nulls."""
        data = create_empty_tax_law(2025)
        data["state"] = _nc_filled(2025)
        save_tax_law(2025, data, str(tmp_path))
        state_nulls = [f for f in check_freshness(2025, str(tmp_path))["null_fields"]
                       if f.startswith("state")]
        assert state_nulls == [], state_nulls


class TestFlSalesTaxAbsentKeyGuard:
    """Codex round-13 P2: the recursive freshness walker only examines
    PRESENT keys, so a FL cache with the WHOLE sales_tax block (or just its
    county_surtax_rate sub-key) deleted contributes no null_fields at all —
    the modeled-state absent-key guards (sdi_wage_limit, itemized_phaseout,
    type) didn't cover this separate required block. /tax-compute must read
    state.sales_tax.county_surtax_rate to produce the mandatory Schedule A
    line 5a candidate."""

    def _state_nulls(self, res):
        return [f for f in res["null_fields"]
                if f == "state" or f.startswith("state.") or f.startswith("state ")]

    def test_fl_missing_whole_sales_tax_block_is_flagged(self, tmp_path):
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        del fl["sales_tax"]
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        expected = ("state.sales_tax (key absent — required for FL's "
                    "Schedule A line 5a sales-tax election)")
        assert expected in self._state_nulls(check_freshness(2025, str(tmp_path)))

    def test_fl_missing_county_surtax_rate_key_is_flagged(self, tmp_path):
        # Distinct from the EXISTING present-but-null case (test_unfetched_
        # county_rate_is_flagged): here the sub-KEY itself is deleted, not
        # merely left null — a partially-edited cache, not the fresh
        # template's own default shape.
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        del fl["sales_tax"]["county_surtax_rate"]
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        assert ("state.sales_tax.county_surtax_rate (key absent — required "
                "for FL's Schedule A line 5a sales-tax election)") in \
            self._state_nulls(check_freshness(2025, str(tmp_path)))

    def test_fl_missing_state_rate_key_is_flagged(self, tmp_path):
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        del fl["sales_tax"]["state_rate"]
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        assert ("state.sales_tax.state_rate (key absent — required for FL's "
                "Schedule A line 5a sales-tax election)") in \
            self._state_nulls(check_freshness(2025, str(tmp_path)))

    def test_tx_missing_sales_tax_key_unaffected(self, tmp_path):
        # The guard is FL-specific — TX (a hand-typed type-none block with
        # no sales_tax modeled at all in v1) must not be flagged for a key
        # this state was never expected to have.
        data = create_empty_tax_law(2025)
        data["state"] = {"code": "TX", "name": "Texas", "type": "none",
                         "no_income_tax": True}
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert not any("sales_tax" in f for f in nulls)

    def test_fl_fully_fetched_stays_clean(self, tmp_path):
        # Regression: the genuine, fully-populated FL template (both keys
        # present, county rate fetched) is unaffected.
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        fl["sales_tax"]["state_rate"] = 0.06
        fl["sales_tax"]["county_surtax_rate"] = 0.01
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert not any("sales_tax" in f for f in nulls)

    def test_fl_scalar_sales_tax_is_flagged(self, tmp_path):
        # Codex round-17 P2: the absent-key guard's "sales_tax" not in
        # state_block check only fires when the key is entirely absent,
        # and its isinstance(..., dict) elif only fires when the value IS
        # a dict — a PRESENT scalar ("sales_tax": "oops") slipped through
        # both, and the generic walker did nothing for a bare non-dict/
        # non-list scalar either, so check_freshness reported no defect.
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        fl["sales_tax"] = "oops"
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert any("state.sales_tax" in f and "oops" in f for f in nulls)

    def test_fl_null_sales_tax_is_flagged(self, tmp_path):
        # Present-but-null was already caught by the generic walker's own
        # None-leaf check before this round's fix (a regression pin) —
        # adding "sales_tax" to _EXPECT_STRUCTURED changes the message
        # format (now "(expected dict/list, got None)") but must still flag.
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        fl["sales_tax"] = None
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert any(f.startswith("state.sales_tax") for f in nulls)


class TestStateTypeFreshnessGuard:
    """Codex P2: 'type' was in _SKIP_KEYS, so a deleted/null/misspelled
    regime discriminator passed freshness silently."""

    def _state_nulls(self, res):
        return [f for f in res["null_fields"]
                if f == "state" or f.startswith("state.") or f.startswith("state ")]

    def test_valid_none_passes(self, tmp_path):
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        fl["sales_tax"]["state_rate"] = 0.06
        fl["sales_tax"]["county_surtax_rate"] = 0.01
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert not any("type" in f for f in nulls)

    def test_null_type_flagged(self, tmp_path):
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        fl["sales_tax"]["state_rate"] = 0.06
        fl["sales_tax"]["county_surtax_rate"] = 0.01
        fl["type"] = None
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert any("type" in f for f in nulls)

    def test_misspelled_type_flagged(self, tmp_path):
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        fl["sales_tax"]["state_rate"] = 0.06
        fl["sales_tax"]["county_surtax_rate"] = 0.01
        fl["type"] = "no_tax"  # misspelled/unrecognized regime
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert ("state.type (unrecognized regime — expected "
                "graduated_income|capital_gains_excise|none)") in nulls

    def test_legacy_block_without_type_key_unflagged(self, tmp_path):
        # A generic/legacy state block never carried a "type" key at all
        # (typed one modeled state at a time) — absence must NOT be flagged.
        # CO (not TX — round-5 finding B extended the absent-type guard to
        # cover every code create_state_template now generates a typed
        # "none" cache for, including TX) is genuinely outside the closed
        # expected-regime map, so it's the correct "truly unmodeled" example.
        data = create_empty_tax_law(2025)
        data["state"] = {"code": "CO", "name": "Colorado",
                         "brackets": [{"rate": 0.044, "min": 0, "max": None}]}
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert not any("type" in f for f in nulls)

    def test_ca_graduated_income_passes(self, tmp_path):
        data = create_empty_tax_law(2025)
        data["state"] = create_state_template("CA")
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert not any("type" in f for f in nulls)


class TestStateTypeAbsentKeyGuard:
    """Codex round-2 P2: round-1 only validated a PRESENT "type" value —
    deleting the key entirely still passed freshness for a modeled state
    (CA/NY/FL). Untyped generic/legacy states must stay unflagged.

    Round-5 finding B: create_state_template now also generates typed
    "none" caches for AK/NV/SD/TX/WY and (year-gated) TN, but the guard
    still only recognized CA/NY/FL — those newer states were silently
    exempt from the absent-key requirement. Extended to reuse
    _none_type_allowed (backed by the single _expected_state_regime table)
    instead of a hardcoded 3-state tuple."""

    def _state_nulls(self, res):
        return [f for f in res["null_fields"]
                if f == "state" or f.startswith("state.") or f.startswith("state ")]

    _EXPECTED_MSG = ("state.type (key absent — required for modeled states "
                     "CA/NY/NC (graduated_income) and FL/AK/NV/SD/TX/WY/TN "
                     "(none, once TN's year-aware regime resolves to none))")

    def test_fl_missing_type_key_flagged(self, tmp_path):
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        fl["sales_tax"]["state_rate"] = 0.06
        fl["sales_tax"]["county_surtax_rate"] = 0.01
        del fl["type"]
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert self._EXPECTED_MSG in nulls

    def test_ca_missing_type_key_flagged(self, tmp_path):
        data = create_empty_tax_law(2025)
        ca = create_state_template("CA")
        del ca["type"]
        data["state"] = ca
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert self._EXPECTED_MSG in nulls

    def test_ny_missing_type_key_flagged(self, tmp_path):
        data = create_empty_tax_law(2025)
        ny = create_state_template("NY")
        del ny["type"]
        data["state"] = ny
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert self._EXPECTED_MSG in nulls

    def test_nc_missing_type_key_flagged(self, tmp_path):
        data = create_empty_tax_law(2025)
        nc = _nc_filled(2025)
        del nc["type"]
        data["state"] = nc
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert self._EXPECTED_MSG in nulls

    def test_tx_missing_type_key_flagged(self, tmp_path):
        # Round-5 finding B: TX is on the closed no-income-tax allowlist
        # (capabilities._NO_INCOME_TAX_STATES) and create_state_template
        # now generates a typed "none" cache for it — a hand-edited or
        # half-migrated TX cache missing "type" must be flagged just like
        # FL, not silently pass as "generic/legacy".
        data = create_empty_tax_law(2025)
        data["state"] = {"code": "TX", "name": "Texas",
                         "brackets": [{"rate": 0.0, "min": 0, "max": None}]}
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert self._EXPECTED_MSG in nulls

    def test_tn_2020_missing_type_key_not_flagged(self, tmp_path):
        # Pre-repeal TN (Hall tax still live through TY2020): the
        # year-aware expected regime is "graduated_income", NOT a
        # positively-known "none" — TN is exempt from the absent-key
        # requirement until its regime actually resolves to "none".
        data = create_empty_tax_law(2020)
        data["state"] = {"code": "TN", "name": "Tennessee",
                         "brackets": [{"rate": 0.01, "min": 0, "max": None}]}
        save_tax_law(2020, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2020, str(tmp_path)))
        assert not any("key absent" in f for f in nulls)

    def test_tn_2021_missing_type_key_flagged(self, tmp_path):
        # TY2021 is the first year TN's expected regime resolves to
        # "none" (Hall tax repeal) — "type" is now required.
        data = create_empty_tax_law(2021)
        data["state"] = {"code": "TN", "name": "Tennessee"}
        save_tax_law(2021, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2021, str(tmp_path)))
        assert self._EXPECTED_MSG in nulls

    def test_co_generic_without_type_not_flagged(self, tmp_path):
        # CO is outside the closed expected-regime map entirely — absence
        # of "type" stays legacy behavior (never fetched, never required).
        data = create_empty_tax_law(2025)
        data["state"] = {"code": "CO", "name": "Colorado",
                         "brackets": [{"rate": 0.044, "min": 0, "max": None}]}
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert not any("key absent" in f for f in nulls)

    def test_ca_with_type_present_stays_clean(self, tmp_path):
        data = create_empty_tax_law(2025)
        data["state"] = create_state_template("CA")
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert not any("key absent" in f for f in nulls)


class TestStateRegimeVsCodeGuard:
    """Codex round-3 P1 finding C: the two guards above only validate
    VOCABULARY ("none"/"graduated_income" are recognized words) — a CA cache
    carrying type "none" passed both of them, because "none" is itself a
    valid word, just wrong for CA. The discriminator must be cross-checked
    against the state's own code via _expected_state_regime."""

    def _state_nulls(self, res):
        return [f for f in res["null_fields"]
                if f == "state" or f.startswith("state.") or f.startswith("state ")]

    def test_ca_typed_none_is_flagged(self, tmp_path):
        data = create_empty_tax_law(2025)
        ca = create_state_template("CA")
        ca["type"] = "none"
        data["state"] = ca
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert ('state.type ("none" not allowed for state.code "CA" — '
                'not a recognized no-income-tax state)') in nulls

    def test_fl_typed_none_is_clean(self, tmp_path):
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        fl["sales_tax"]["state_rate"] = 0.06
        fl["sales_tax"]["county_surtax_rate"] = 0.01
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert not any("state.code" in f for f in nulls)

    def test_tx_typed_none_is_clean(self, tmp_path):
        # TX has no pre-built create_state_template entry, but is in the
        # closed _NO_INCOME_TAX_STATES allowlist — a hand-typed TX "none"
        # block must not be flagged.
        data = create_empty_tax_law(2025)
        data["state"] = {"code": "TX", "name": "Texas", "type": "none",
                         "no_income_tax": True}
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert not any("state.code" in f for f in nulls)

    def test_tn_typed_none_flagged_for_2020(self, tmp_path):
        # TN's Hall tax was still live in TY2020 — "none" is wrong.
        data = create_empty_tax_law(2020)
        data["state"] = {"code": "TN", "name": "Tennessee", "type": "none",
                         "no_income_tax": True}
        save_tax_law(2020, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2020, str(tmp_path)))
        assert ('state.type ("none" not allowed for state.code "TN" — '
                'not a recognized no-income-tax state)') in nulls

    def test_tn_typed_none_clean_for_2021(self, tmp_path):
        # TY2021 is the first repeal year — "none" is correct.
        data = create_empty_tax_law(2021)
        data["state"] = {"code": "TN", "name": "Tennessee", "type": "none",
                         "no_income_tax": True}
        save_tax_law(2021, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2021, str(tmp_path)))
        assert not any("state.code" in f for f in nulls)

    def test_tn_typed_none_flagged_when_tax_year_missing(self, tmp_path):
        # Without a resolvable tax_year, default to the conservative
        # "not yet repealed" expectation (mirrors capabilities._tn_hall_
        # repealed's own missing-year default) — "none" should still flag.
        data = create_empty_tax_law(2020)
        data["state"] = {"code": "TN", "name": "Tennessee", "type": "none",
                         "no_income_tax": True}
        del data["tax_year"]
        save_tax_law(2020, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2020, str(tmp_path)))
        assert any("not allowed for state.code" in f for f in nulls)

    def test_unknown_code_graduated_income_is_clean(self, tmp_path):
        # CO is outside the closed expected-regime map — vocabulary-only
        # validation applies, so a plausible graduated_income CO cache is
        # unaffected by this guard. graduated_income is the SAFE default
        # for an unmodeled code (round-4 finding A) — unlike "none" below,
        # asserting a graduated income tax exists can't overstate a refund.
        data = create_empty_tax_law(2025)
        data["state"] = {"code": "CO", "name": "Colorado",
                         "type": "graduated_income",
                         "brackets": [{"rate": 0.044, "min": 0, "max": None}]}
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert not any("state.code" in f for f in nulls)

    def test_unknown_code_typed_none_is_flagged(self, tmp_path):
        # Round-4 finding A: the OPPOSITE of the graduated_income case above.
        # "none" is an AFFIRMATIVE no-tax claim, not a vocabulary-only word —
        # CO is not on the closed no-income-tax allowlist
        # (capabilities._NO_INCOME_TAX_STATES), so typing it "none" must be
        # flagged even though CO itself is an unmodeled/unmapped code (the
        # round-3 fix only caught a KNOWN-wrong code like CA; this closes
        # the gap for an unknown one). Renamed from
        # test_unknown_code_typed_none_is_also_clean, which codified the
        # bug this finding fixes.
        data = create_empty_tax_law(2025)
        data["state"] = {"code": "CO", "name": "Colorado", "type": "none"}
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert ('state.type ("none" not allowed for state.code "CO" — '
                'not a recognized no-income-tax state)') in nulls

    def test_wa_typed_none_is_flagged(self, tmp_path):
        # The sharpest case: Washington has no WAGE income tax (a common
        # taxpayer-facing claim) but IS NOT on the closed no-income-tax
        # allowlist here (it taxes capital gains via a state excise tax,
        # and — more importantly — it is simply not one of the modeled
        # AK/FL/NV/SD/TX/WY(+TN) codes) — asserting "none" for WA is exactly
        # the over-statement round-4 finding A targets, and is far more
        # plausible to hand-type by mistake than CO.
        data = create_empty_tax_law(2025)
        data["state"] = {"code": "WA", "name": "Washington", "type": "none"}
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert ('state.type ("none" not allowed for state.code "WA" — '
                'not a recognized no-income-tax state)') in nulls


class TestNoneTypeContradictionGuard:
    """Codex round-11 P1: an ALLOWED no-tax code (passes
    TestStateRegimeVsCodeGuard) could still carry leftover income-tax
    computation fields from a copied/partially-replaced graduated_income
    cache — e.g. a CA cache hand-edited to code: "FL", type: "none" without
    stripping CA's real brackets/standard_deduction. project_state_tax and
    loss_harvest._state_marginal_rate only check `if brackets:` before
    using them, so leftover REAL brackets would silently produce invented
    FL tax/harvest savings. A genuinely no-tax state's brackets/
    standard_deduction are never fetched at all — see
    create_state_template's FL/AK/NV/SD/TX/WY/TN templates."""

    def _state_nulls(self, res):
        return [f for f in res["null_fields"]
                if f == "state" or f.startswith("state.") or f.startswith("state ")]

    def test_fl_with_leftover_ca_brackets_is_flagged(self, tmp_path):
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        fl["sales_tax"]["state_rate"] = 0.06
        fl["sales_tax"]["county_surtax_rate"] = 0.01
        fl["brackets"] = [{"rate": 0.01, "min": 0, "max": 10412}]
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert any("state.brackets" in f and "FL" in f for f in nulls)

    def test_fl_with_leftover_standard_deduction_is_flagged(self, tmp_path):
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        fl["sales_tax"]["state_rate"] = 0.06
        fl["sales_tax"]["county_surtax_rate"] = 0.01
        fl["standard_deduction"] = {"single": 5540, "mfj": 11080}
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert any("state.standard_deduction" in f and "FL" in f for f in nulls)

    def test_fl_with_empty_brackets_key_triggers_generic_unfetched_not_contradiction(self, tmp_path):
        # An empty list / all-None dict is scaffold, not REAL data, so the
        # NEW contradiction guard (this class) must not fire — but the
        # PRE-EXISTING generic freshness walker still (correctly, if
        # coincidentally) flags the empty/None leaves as unfetched, since it
        # has no notion of "this key shouldn't exist for a none-type state"
        # either. This pins that the two mechanisms don't double-flag with
        # the SAME message, not that no flag appears at all.
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        fl["sales_tax"]["state_rate"] = 0.06
        fl["sales_tax"]["county_surtax_rate"] = 0.01
        fl["brackets"] = []
        fl["standard_deduction"] = {"single": None, "mfj": None}
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert not any("leftover/contradictory" in f for f in nulls)

    def test_tx_hand_typed_with_leftover_brackets_is_flagged(self, tmp_path):
        # TX has no pre-built create_state_template entry — a hand-typed
        # "none" block with leftover brackets must be flagged just the same.
        data = create_empty_tax_law(2025)
        data["state"] = {"code": "TX", "name": "Texas", "type": "none",
                         "no_income_tax": True,
                         "brackets": [{"rate": 0.05, "min": 0, "max": None}]}
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert any("state.brackets" in f and "TX" in f for f in nulls)

    def test_fl_clean_without_contradiction(self, tmp_path):
        # Regression: the genuine FL template (no brackets/standard_
        # deduction keys at all) stays clean.
        data = create_empty_tax_law(2025)
        fl = create_state_template("FL")
        fl["sales_tax"]["state_rate"] = 0.06
        fl["sales_tax"]["county_surtax_rate"] = 0.01
        data["state"] = fl
        save_tax_law(2025, data, str(tmp_path))
        nulls = self._state_nulls(check_freshness(2025, str(tmp_path)))
        assert not any("state.brackets" in f or "state.standard_deduction" in f
                       for f in nulls)


class TestFloridaDorPinAuthoritative:
    def test_floridarevenue_com_is_authoritative(self):
        from agents.lib.tax_law_fetcher import _source_host_authoritative
        # FL DOR is a .com — without the allowlist entry every state.FL pin
        # would read non-authoritative and flip the cache INCOMPLETE.
        assert _source_host_authoritative(
            "https://floridarevenue.com/taxes/taxesfees/Pages/sales_tax.aspx")


class TestFloridaResultSection:
    def _template(self):
        return json.load(open(Path(__file__).resolve().parent.parent
                              / "agents" / "templates" / "result_template.json"))

    def test_florida_section_shape(self):
        fl = self._template()["florida_state"]
        assert fl["state_return_required"] is False
        assert "total_line_5a_candidate" in fl["sales_tax_deduction"]

    def test_no_income_tax_statement_ships_null(self):
        # Codex round-11 P2: the template used to ship the real affirmative
        # sentence as the DEFAULT value, so an untouched/un-pruned scaffold
        # in a non-FL taxpayer's result.json would already read as "FL
        # section present" to yoy_diff._section_present (which keys
        # presence on this ONE field via INFORMATIONAL_SECTIONS, precisely
        # because the rest of the section is legitimately all zeros/bools
        # even when genuinely computed). It must ship null so only
        # /tax-compute's no-income-tax-states branch (which writes the real
        # sentence for a genuine FL/type-none taxpayer) can make this field
        # non-empty.
        fl = self._template()["florida_state"]
        assert fl["no_income_tax_statement"] is None

    def test_use_tax_note_has_default_disclosure(self):
        # Codex P2: use_tax_note had no producer (shipped null forever). The
        # template now ships a fixed disclosure; /tax-compute confirms with
        # the taxpayer and tailors/removes it per their answer.
        fl = self._template()["florida_state"]
        assert fl["use_tax_note"] is not None
        assert "DR-15MO" in fl["use_tax_note"]
        assert "use tax" in fl["use_tax_note"]

    def test_ca_only_fields_carry_prune_notes(self):
        t = self._template()
        assert "_note_ca_savings" in t["ira_contribution"]
        assert "_note_california_refund" in t["balance_due_summary"]


class TestCacheYearMismatchGuard:
    """Codex round-8 finding C: check_freshness(year) never compared the
    cache's OWN declared tax_year against the year it was loaded for, so a
    mis-saved/misnamed cache (tax_law_2020.json whose body still says
    "tax_year": 2021) silently defeated every year-gated check downstream
    (e.g. the TN Hall-tax repeal boundary) while reporting FRESH."""

    def test_mismatched_tax_year_is_flagged(self, tmp_path):
        _write_cache(tmp_path, 2025)  # body says "tax_year": 2025
        # ...but saved/loaded under the tax_law_2020.json filename.
        (tmp_path / "tax_law_2025.json").rename(tmp_path / "tax_law_2020.json")
        result = check_freshness(2020, str(tmp_path))
        assert (
            "tax_year (cache declares 2025 but was loaded for 2020 — "
            "refetch or fix the filename)"
        ) in result["null_fields"]
        assert result["status"] == "INCOMPLETE"

    def test_matching_tax_year_is_clean(self, tmp_path):
        _write_cache(tmp_path, 2025)
        result = check_freshness(2025, str(tmp_path))
        assert not any(f.startswith("tax_year") for f in result["null_fields"])
        assert result["status"] == "FRESH"

    def test_missing_tax_year_key_is_flagged(self, tmp_path):
        _write_cache(tmp_path, 2025)
        cache_path = tmp_path / "tax_law_2025.json"
        data = json.loads(cache_path.read_text())
        del data["tax_year"]
        cache_path.write_text(json.dumps(data))
        result = check_freshness(2025, str(tmp_path))
        assert any(f.startswith("tax_year (missing or invalid")
                   for f in result["null_fields"])
        assert result["status"] == "INCOMPLETE"


class TestCacheReparsePointGuard:
    """load_tax_law() refuses to read tax law through a link it did not verify.

    The figures in this cache decide every number on the return, so a cache
    file that silently resolves somewhere else is a wrong-return vector, not
    just a containment one.
    """

    def test_refuses_a_symlinked_cache(self, tmp_path):
        real = tmp_path / "elsewhere.json"
        real.write_text(json.dumps(create_empty_tax_law(2025)))
        get_tax_law_path(2025, str(tmp_path)).symlink_to(real)
        with pytest.raises(ValueError, match="symlink or junction"):
            load_tax_law(2025, str(tmp_path))

    def test_guard_uses_the_junction_aware_helper(self):
        """is_symlink() is False for an NTFS junction, so on a Windows clone
        the guard did not fire at all — and on Python 3.14 it converts an
        lstat failure to False. Asserted structurally: a junction cannot be
        created on POSIX CI, and simulating one end-to-end needs os.name ==
        "nt", which makes pathlib construct WindowsPath process-wide.
        `from ... import` binds per module, so identity is checked here."""
        import agents.lib.secure_fs as sfs
        import agents.lib.tax_law_fetcher as tlf

        # `#` comments stripped: the prose names is_symlink() to explain why it
        # is not used, so a raw scan would match the explanation, not a call.
        code = "\n".join(line.split("#", 1)[0]
                         for line in Path(tlf.__file__).read_text().splitlines())
        assert tlf.is_reparse_point is sfs.is_reparse_point
        assert ".is_symlink()" not in code, (
            "tax_law_fetcher still calls Path.is_symlink() — it would read tax "
            "law through an unverified junction")

    def test_fails_closed_when_the_cache_cannot_be_inspected(self, tmp_path, monkeypatch):
        """Python 3.14's is_symlink() converts every OSError to False. Reading
        tax law through a path whose nature could not be established is the
        outcome that guard exists to prevent, so the error propagates."""
        cache = get_tax_law_path(2025, str(tmp_path))
        cache.write_text(json.dumps(create_empty_tax_law(2025)))

        def denied(path):
            raise PermissionError(13, "denied")

        monkeypatch.setattr("agents.lib.secure_fs.os.lstat", denied)
        with pytest.raises(PermissionError):
            load_tax_law(2025, str(tmp_path))

    def test_reads_a_plain_cache_file(self, tmp_path):
        cache = get_tax_law_path(2025, str(tmp_path))
        cache.write_text(json.dumps(create_empty_tax_law(2025)))
        assert load_tax_law(2025, str(tmp_path))["tax_year"] == 2025


# ---------------------------------------------------------------------------
# V4 — the tax-law ingest CLI and per-block provenance.
#
# The agent used to write `tax_law_<year>.json` by hand: a figure typed into the
# wrong key, a bracket list out of order, a `.com` source pasted under
# `_sources`, and `save_tax_law` re-dating the WHOLE cache on every save (E7),
# so editing one figure made every other block look freshly retrieved. `set`
# is the one write path now: schema-validated, year-asserted, source-checked,
# and dated per block in `_provenance` beside the string-valued `_sources`.
# ---------------------------------------------------------------------------

from agents.lib.tax_law_fetcher import (  # noqa: E402
    TaxLawSetError,
    _expected_pins,
    set_figure,
    validate_cache,
)

IRS = "https://www.irs.gov/pub/irs-drop/rp-25-32.pdf"
FTB = "https://www.ftb.ca.gov/forms/2026/2026-540-booklet.html"
NOW = datetime(2026, 9, 5, 12, 0, 0)


def _fresh_cache(tmp_path, year=2026):
    """A `create`d scaffold whose `_meta.fetched` is a month old, so a test can
    tell a preserved stamp from a re-dated one."""
    save_tax_law(year, create_empty_tax_law(year), str(tmp_path))
    p = tmp_path / f"tax_law_{year}.json"
    data = json.loads(p.read_text())
    data["_meta"]["fetched"] = datetime(2026, 8, 1).isoformat()
    p.write_text(json.dumps(data))
    return p


def _set(tmp_path, path, value, source=IRS, year=2026, **kw):
    kw.setdefault("now", NOW)
    return set_figure(year, path, value, source, workspace=str(tmp_path), **kw)


def _read(tmp_path, year=2026):
    return json.loads((tmp_path / f"tax_law_{year}.json").read_text())


class TestSetFigureWritesOneValidatedFigure:

    def test_a_leaf_is_written_pinned_and_dated_per_block(self, tmp_path):
        from hashlib import sha256

        _fresh_cache(tmp_path)
        out = _set(tmp_path, "federal.filing_statuses.mfj.standard_deduction", 32200)
        data = _read(tmp_path)
        assert data["federal"]["filing_statuses"]["mfj"]["standard_deduction"] == 32200
        assert data["_sources"]["federal.filing_statuses"] == IRS
        # Dated per FIGURE: one re-fetched leaf never re-dates its siblings.
        prov = data["_provenance"]["federal.filing_statuses.mfj.standard_deduction"]
        assert prov == {"retrieved": NOW.isoformat(), "applies_to": 2026, "source": IRS,
                        "figure_digests": {"federal.filing_statuses.mfj.standard_deduction":
                                           list(sha256(b"32200").digest())}}
        assert "federal.filing_statuses" not in data["_provenance"]
        assert out["pin"] == "federal.filing_statuses"
        # E7: the cache-wide stamp is NOT re-dated by a per-block write.
        assert data["_meta"]["fetched"] == datetime(2026, 8, 1).isoformat()
        assert data["tax_year"] == 2026

    @pytest.mark.parametrize("key", ["acknowledgment_minimum", "form_8283_threshold",
                                     "qualified_appraisal_threshold", "poor_condition_threshold",
                                     "vehicle_acknowledgment_threshold"])
    def test_charitable_substantiation_limits_are_positive_whole_dollars(self, tmp_path, key):
        _fresh_cache(tmp_path)
        before = (tmp_path / "tax_law_2026.json").read_text()
        for value, message in ((0, "amount of zero"), (250.5, "positive whole-dollar")):
            with pytest.raises(TaxLawSetError, match=message):
                _set(tmp_path, f"federal.charitable_substantiation.{key}", value)
        assert (tmp_path / "tax_law_2026.json").read_text() == before
        _set(tmp_path, f"federal.charitable_substantiation.{key}", 250)
        assert _read(tmp_path)["federal"]["charitable_substantiation"][key] == 250

    def test_the_year_must_match_the_cache(self, tmp_path):
        _fresh_cache(tmp_path)
        (tmp_path / "tax_law_2027.json").write_text(
            json.dumps(dict(_read(tmp_path), tax_year=2026)))
        with pytest.raises(TaxLawSetError, match="tax_year"):
            _set(tmp_path, "federal.filing_statuses.mfj.standard_deduction",
                 32200, year=2027)

    def test_a_missing_cache_is_refused_not_created(self, tmp_path):
        with pytest.raises(TaxLawSetError, match="create"):
            _set(tmp_path, "federal.filing_statuses.mfj.standard_deduction", 32200)
        assert not (tmp_path / "tax_law_2026.json").exists()

    @pytest.mark.parametrize("path", [
        "tax_year", "_meta.fetched", "_sources.federal.amt",
        "_provenance.federal.amt", "federal._note", "nonsense",
        "federal.no_such_block", "federal.filing_statuses.mfj.bonus",
        "federal.filing_statuses.qss.standard_deduction",
    ])
    def test_a_path_outside_the_schema_is_refused(self, tmp_path, path):
        _fresh_cache(tmp_path)
        before = (tmp_path / "tax_law_2026.json").read_text()
        with pytest.raises(TaxLawSetError):
            _set(tmp_path, path, 1)
        assert (tmp_path / "tax_law_2026.json").read_text() == before

    def test_a_non_authoritative_source_is_refused_and_nothing_is_written(self, tmp_path):
        _fresh_cache(tmp_path)
        before = (tmp_path / "tax_law_2026.json").read_text()
        for url in ("https://smartasset.com/taxes", "javascript://www.irs.gov/x",
                    "irs.gov", "", None):
            with pytest.raises(TaxLawSetError, match="authoritative"):
                _set(tmp_path, "federal.filing_statuses.mfj.standard_deduction",
                     32200, source=url)
        assert (tmp_path / "tax_law_2026.json").read_text() == before

    @pytest.mark.parametrize("value", [None, True, "32200", float("nan"),
                                       float("inf"), -1, [32200], {"x": 1}])
    def test_a_number_leaf_takes_only_a_finite_non_negative_number(self, tmp_path, value):
        _fresh_cache(tmp_path)
        with pytest.raises(TaxLawSetError):
            _set(tmp_path, "federal.filing_statuses.mfj.standard_deduction", value)

    def test_a_rate_leaf_is_bounded_to_the_unit_interval(self, tmp_path):
        _fresh_cache(tmp_path)
        _set(tmp_path, "state", create_state_template("CA"), source=FTB)
        _set(tmp_path, "state.sdi_rate", 0.012, source=FTB)
        with pytest.raises(TaxLawSetError, match="rate"):
            _set(tmp_path, "state.sdi_rate", 1.2, source=FTB)
        with pytest.raises(TaxLawSetError, match="rate"):
            _set(tmp_path, "federal.additional_medicare_tax.rate", 9)

    def test_a_structural_constant_keeps_its_type(self, tmp_path):
        _fresh_cache(tmp_path)
        with pytest.raises(TaxLawSetError):
            _set(tmp_path, "federal.capital_gains_rates.twenty_pct_above", 1)
        _set(tmp_path, "federal.capital_gains_rates.twenty_pct_above", False)
        assert _read(tmp_path)["federal"]["capital_gains_rates"]["twenty_pct_above"] is False


class TestSetFigureValidatesBrackets:
    GOOD = [{"rate": 0.10, "min": 0, "max": 24800},
            {"rate": 0.12, "min": 24800, "max": 100800},
            {"rate": 0.22, "min": 100800, "max": None}]

    def test_a_contiguous_ascending_list_is_accepted(self, tmp_path):
        _fresh_cache(tmp_path)
        _set(tmp_path, "federal.filing_statuses.mfj.brackets", self.GOOD)
        assert _read(tmp_path)["federal"]["filing_statuses"]["mfj"]["brackets"] == self.GOOD

    @pytest.mark.parametrize("bad, why", [
        ([], "empty"),
        ([{"rate": 0.10, "min": 0, "max": 100}, {"rate": 0.12, "min": 200, "max": None}], "contiguous"),
        ([{"rate": 0.10, "min": 0, "max": 100}, {"rate": 0.09, "min": 100, "max": None}], "ascending"),
        ([{"rate": 1.5, "min": 0, "max": None}], "rate"),
        ([{"rate": 0.10, "min": 0, "max": 100}, {"rate": 0.12, "min": 100, "max": 50}], "max"),
        ([{"rate": 0.10, "min": 0, "max": None}, {"rate": 0.12, "min": 100, "max": None}], "last"),
        ([{"rate": 0.10, "min": 5, "max": None}], "zero"),
        ([{"rate": 0.10, "max": None}], "min"),
        ("not a list", "list"),
    ])
    def test_a_malformed_list_is_refused(self, tmp_path, bad, why):
        _fresh_cache(tmp_path)
        with pytest.raises(TaxLawSetError, match=why):
            _set(tmp_path, "federal.filing_statuses.mfj.brackets", bad)

    def test_underpayment_rates_need_dated_ascending_entries(self, tmp_path):
        _fresh_cache(tmp_path)
        good = [{"effective_from": "2026-04-01", "annual_rate": 0.07},
                {"effective_from": "2026-07-01", "annual_rate": 0.08}]
        _set(tmp_path, "federal.underpayment_rates", good)
        with pytest.raises(TaxLawSetError, match="ascending"):
            _set(tmp_path, "federal.underpayment_rates", list(reversed(good)))
        with pytest.raises(TaxLawSetError, match="effective_from"):
            _set(tmp_path, "federal.underpayment_rates",
                 [{"effective_from": "April", "annual_rate": 0.07}])

    def test_irmaa_tiers_need_ascending_thresholds(self, tmp_path):
        _fresh_cache(tmp_path)
        good = _synthetic_irmaa_tiers(5)
        _set(tmp_path, "federal.irmaa.tiers.single", good)
        with pytest.raises(TaxLawSetError, match="ascending"):
            _set(tmp_path, "federal.irmaa.tiers.single", list(reversed(good)))


def _synthetic_irmaa_tiers(count):
    # Synthetic boundaries/premiums, not a published year's amounts.
    return [{"magi_threshold": 100000 + i * 50000,
             "annual_surcharge_per_person": (i + 1) * 1000}
            for i in range(count)]


class TestSetFigureUsesThePlanningIrmaaValidator:

    @pytest.mark.parametrize("year,status,count", [
        (2017, "single", 4), (2018, "single", 4), (2018, "mfs", 1),
        (2019, "single", 5), (2019, "mfs", 2), (2026, "mfj", 5),
    ])
    def test_uses_the_cache_premium_year_and_status(self, tmp_path, year, status, count):
        _fresh_cache(tmp_path, year=year)
        tiers = _synthetic_irmaa_tiers(count)
        _set(tmp_path, f"federal.irmaa.tiers.{status}", tiers, year=year)
        assert _read(tmp_path, year)["federal"]["irmaa"]["tiers"][status] == tiers

    @pytest.mark.parametrize("year", [2018, 2019, 2028])
    def test_accepts_the_years_half_thousand_boundary(self, tmp_path, year):
        _fresh_cache(tmp_path, year=year)
        tiers = _synthetic_irmaa_tiers(4 if year == 2018 else 5)
        tiers[-1]["magi_threshold"] += 500
        _set(tmp_path, "federal.irmaa.tiers.mfj", tiers, year=year)

    @pytest.mark.parametrize("path", [
        "federal.irmaa.tiers.single", "federal.irmaa.tiers", "federal.irmaa",
    ])
    @pytest.mark.parametrize("defect,match", [
        ("missing_row", "complete statutory"), ("first_dollar", "printed rounded"),
        ("flat_surcharge", "increase strictly"), ("zero_surcharge", "nonpositive"),
    ])
    def test_rejects_malformed_leaf_and_block_writes_without_changes(
            self, tmp_path, path, defect, match):
        cache = _fresh_cache(tmp_path)
        before = cache.read_bytes()
        data = _read(tmp_path)
        tiers = _synthetic_irmaa_tiers(5)
        if defect == "missing_row":
            tiers.pop()
        elif defect == "first_dollar":
            tiers[0]["magi_threshold"] += 1
        elif defect == "flat_surcharge":
            tiers[1]["annual_surcharge_per_person"] = tiers[0]["annual_surcharge_per_person"]
        else:
            tiers[0]["annual_surcharge_per_person"] = 0
        data["federal"]["irmaa"]["tiers"]["single"] = tiers
        value = data
        for part in path.split("."):
            value = value[part]
        with pytest.raises(TaxLawSetError, match=match):
            _set(tmp_path, path, value)
        assert cache.read_bytes() == before

    def test_freshness_audit_catches_a_hand_edited_incomplete_table(self):
        from agents.lib.tax_law_fetcher import validate_cache
        data = create_empty_tax_law(2026)
        data["federal"]["irmaa"]["tiers"]["mfs"] = _synthetic_irmaa_tiers(1)
        assert any("complete statutory 2-tier" in p for p in validate_cache(data, 2026))


class TestSetFigureCrossChecksTheStatuses:

    def test_mfj_must_be_at_least_single(self, tmp_path):
        _fresh_cache(tmp_path)
        _set(tmp_path, "federal.filing_statuses.mfj.standard_deduction", 32200)
        with pytest.raises(TaxLawSetError, match="mfj"):
            _set(tmp_path, "federal.filing_statuses.single.standard_deduction", 40000)
        _set(tmp_path, "federal.filing_statuses.single.standard_deduction", 16100)
        _set(tmp_path, "federal.capital_gains_rates.zero_pct_limit",
             {"single": 49450, "mfj": 98900, "mfs": 49450, "hoh": 66200})
        with pytest.raises(TaxLawSetError, match="mfj"):
            _set(tmp_path, "federal.capital_gains_rates.fifteen_pct_limit",
                 {"single": 545500, "mfj": 500000, "mfs": 272750, "hoh": 517450})

    def test_fifteen_must_be_above_zero_limit(self, tmp_path):
        _fresh_cache(tmp_path)
        _set(tmp_path, "federal.capital_gains_rates.zero_pct_limit",
             {"single": 49450, "mfj": 98900, "mfs": 49450, "hoh": 66200})
        with pytest.raises(TaxLawSetError, match="fifteen_pct_limit"):
            _set(tmp_path, "federal.capital_gains_rates.fifteen_pct_limit",
                 {"single": 40000, "mfj": 98900, "mfs": 20000, "hoh": 66200})

    def test_a_block_value_may_not_carry_keys_the_schema_lacks(self, tmp_path):
        _fresh_cache(tmp_path)
        with pytest.raises(TaxLawSetError, match="qss"):
            _set(tmp_path, "federal.capital_gains_rates.zero_pct_limit",
                 {"single": 49450, "mfj": 98900, "qss": 98900})


class TestSetFigureOnStateAndDynamicBlocks:

    def test_the_state_block_is_written_from_its_template_and_pinned_by_code(self, tmp_path):
        _fresh_cache(tmp_path)
        _set(tmp_path, "state", create_state_template("CA"), source=FTB)
        _set(tmp_path, "state.standard_deduction.mfj", 11080, source=FTB)
        data = _read(tmp_path)
        assert data["state"]["code"] == "CA"
        assert data["state"]["standard_deduction"]["mfj"] == 11080
        assert data["_sources"] == {"state.CA": FTB}
        # The whole-block write is dated under the pin; the leaf under its path.
        assert set(data["_provenance"]) == {"state.CA", "state.standard_deduction.mfj"}

    _NYS = "https://www.tax.ny.gov/pit/file/tax-tables/it201i-2025.htm"

    def _ny_cache(self, tmp_path):
        """A NY state block, unfetched, written straight in."""
        cache = _fresh_cache(tmp_path)
        seeded = json.loads(cache.read_text())
        seeded["state"] = create_state_template("NY")
        cache.write_text(json.dumps(seeded))
        return cache

    def test_new_yorks_table_bases_are_written_and_read_fresh(self, tmp_path):
        """AA14. `table_bases` seeds as None, and a None seed is a NUMBER to
        the generic checker, so `set` refused every list — the one write path
        could not record the key the engine reads. And the freshness walker
        flags every empty list, while `[]` is the documented fetch result for
        a table that follows its schedule (the City's TY2025 one does): a
        correct cache would have read INCOMPLETE forever."""
        self._ny_cache(tmp_path)
        _set(tmp_path, "state.tax_table.table_bases",
             [{"schedule": "a", "min": 23600}], source=self._NYS)
        _set(tmp_path, "state.nyc_tax.tax_table.table_bases", [],
             source=self._NYS)
        data = _read(tmp_path)
        assert data["state"]["tax_table"]["table_bases"] == [
            {"schedule": "a", "min": 23600}]
        assert data["state"]["nyc_tax"]["tax_table"]["table_bases"] == []
        nulls = check_freshness(2026, str(tmp_path))["null_fields"]
        assert not any("table_bases" in f for f in nulls), nulls
        assert not any("table_bases" in e for e in validate_cache(data, 2026))

    def test_an_unfetched_table_bases_still_reads_incomplete(self, tmp_path):
        self._ny_cache(tmp_path)
        nulls = check_freshness(2026, str(tmp_path))["null_fields"]
        assert "state.tax_table.table_bases" in nulls

    @pytest.mark.parametrize("bad", [
        # The old shape: the engine sums the figure, so one carrying it
        # refuses rather than lingering.
        [{"schedule": "a", "min": 23600, "base": 976.25}],
        [{"schedule": "", "min": 23600}],
        [{"schedule": "a", "min": -1}],
        [{"schedule": "a", "min": 23600}, {"schedule": "a", "min": 23600}],
        {"a": 23600},
    ])
    def test_a_table_bases_entry_of_the_wrong_shape_is_refused(self, tmp_path,
                                                                bad):
        self._ny_cache(tmp_path)
        with pytest.raises(TaxLawSetError, match="table_bases"):
            _set(tmp_path, "state.tax_table.table_bases", bad,
                 source=self._NYS)

    def _ny_filled(self):
        """The NY template with the fixture's published TY2025 schedules in
        it, State and City, every other figure left as the seed's null."""
        from tests.ny_fixtures import ny_state_cache
        block = create_state_template("NY")
        block["brackets"] = copy.deepcopy(ny_state_cache()["brackets"])
        block["nyc_tax"]["brackets"] = copy.deepcopy(ny_state_cache()["brackets"])
        return block

    def test_a_fetched_new_york_cache_reads_its_brackets_as_valid(self, tmp_path):
        """AA28. New York's brackets are keyed by rate schedule, and the
        audit read `state.brackets` as one list: every fetched New York cache
        reported the brackets INCOMPLETE, and the remedy the compute skill
        gives, re-fetching them with `set`, was refused the same way."""
        data = create_empty_tax_law(2026)
        data["state"] = self._ny_filled()
        assert not any("brackets" in e for e in validate_cache(data, 2026)), (
            validate_cache(data, 2026))

    def test_set_writes_new_yorks_whole_state_block_and_its_schedules(self, tmp_path):
        _fresh_cache(tmp_path)
        block = self._ny_filled()
        _set(tmp_path, "state", block, source=self._NYS)
        _set(tmp_path, "state.brackets", block["brackets"], source=self._NYS)
        _set(tmp_path, "state.brackets.c", block["brackets"]["c"],
             source=self._NYS)
        assert _read(tmp_path)["state"]["brackets"] == block["brackets"]

    @pytest.mark.parametrize("path", ["state.brackets.a",
                                      "state.nyc_tax.brackets.a"])
    @pytest.mark.parametrize("break_it, match", [
        # A gap between bands, which the generic bracket rule refuses first.
        (lambda s: s[1].update(min=s[1]["min"] + 100), "contiguous"),
        # A band with no published base, which the engine refuses to sum.
        (lambda s: s[2].pop("base"), "has no 'base'"),
        # A transposed base, more than New York's dollar of rounding off.
        (lambda s: s[3].update(base=s[3]["base"] + 50), "mis-transcribed"),
        # Values, not only presence: NaN passes the dollar comparison, every
        # comparison with it being False, and a string crashed it (§8).
        (lambda s: s[2].update(base=float("nan")), "must be finite"),
        (lambda s: s[2].update(base=True), "must be a number"),
        (lambda s: s[0].update(base=-1), "cannot be negative"),
        (lambda s: s[2].update(base="1,202"), "must be a number"),
        # A closed top band, which the engine refuses for every return.
        (lambda s: s[-1].update(max=s[-1]["min"] + 1), "max must be null"),
    ])
    def test_set_refuses_a_schedule_the_return_would_refuse(self, tmp_path,
                                                             path, break_it, match):
        """AA28. One schedule written at a time matched no validator and got
        only "expected a list", so a schedule the return then refused went
        into the cache as fetched. It now meets the engine's own check."""
        self._ny_cache(tmp_path)
        schedule = copy.deepcopy(self._ny_filled()["brackets"]["a"])
        break_it(schedule)
        with pytest.raises(TaxLawSetError, match=match):
            _set(tmp_path, path, schedule, source=self._NYS)

    def test_the_audit_holds_a_stored_schedule_to_the_engines_rule(self, tmp_path):
        """`set` normalises an inclusive "over X" floor before it writes, and
        the audit ran the same normalisation on its in-memory copy: a floor a
        dollar above the band beneath, written into the file by hand, read
        FRESH while the engine refused it as a gap. The audit now holds the
        stored schedule to New York's rule, which is also the one path that
        reaches the engine's own contiguity check."""
        data = create_empty_tax_law(2026)
        data["state"] = self._ny_filled()
        data["state"]["brackets"]["a"][1]["min"] += 1
        problems = validate_cache(data, 2026)
        assert any("state.brackets.a" in e and "gap or an overlap" in e
                   for e in problems), problems

    def test_a_string_base_is_an_audit_finding_not_a_crash(self, tmp_path):
        data = create_empty_tax_law(2026)
        data["state"] = self._ny_filled()
        data["state"]["nyc_tax"]["brackets"]["c"][2]["base"] = "1202"
        problems = validate_cache(data, 2026)
        assert any("state.nyc_tax.brackets.c" in e and "must be a number" in e
                   for e in problems), problems

    def test_set_writes_and_the_audit_reads_the_recapture_tiers(self, tmp_path):
        """AA28's sibling. The recapture tiers are keyed by schedule as the
        brackets are, and got only "expected a list"."""
        from tests.ny_fixtures import ny_state_cache
        tiers = ny_state_cache()["tax_table_benefit_recapture"]["tiers"]
        self._ny_cache(tmp_path)
        _set(tmp_path, "state.tax_table_benefit_recapture.tiers.a",
             copy.deepcopy(tiers["a"]), source=self._NYS)
        assert (_read(tmp_path)["state"]["tax_table_benefit_recapture"]
                ["tiers"]["a"] == tiers["a"])
        data = create_empty_tax_law(2026)
        data["state"] = self._ny_filled()
        data["state"]["tax_table_benefit_recapture"]["tiers"] = copy.deepcopy(tiers)
        assert not any("tiers" in e for e in validate_cache(data, 2026))

    @pytest.mark.parametrize("break_it, match", [
        (lambda t: t[0].pop("recapture_base"), "has no 'recapture_base'"),
        (lambda t: t[1].update(taxable_income_over=t[0]["taxable_income_not_over"] + 1),
         "gap or an overlap"),
        (lambda t: t[-1].update(taxable_income_not_over=9_000_000),
         "must be null"),
        (lambda t: t[0].update(incremental_benefit=float("nan")), "must be finite"),
        (lambda t: t.clear(), "non-empty list"),
    ])
    def test_set_refuses_recapture_tiers_the_return_would_refuse(self, tmp_path,
                                                                 break_it, match):
        """A tier with no base compute_ny_tax read as a KeyError, and a closed
        top tier left every return above it in no tier at all."""
        from tests.ny_fixtures import ny_state_cache
        tiers = copy.deepcopy(
            ny_state_cache()["tax_table_benefit_recapture"]["tiers"]["a"])
        break_it(tiers)
        self._ny_cache(tmp_path)
        with pytest.raises(TaxLawSetError, match=match):
            _set(tmp_path, "state.tax_table_benefit_recapture.tiers.a", tiers,
                 source=self._NYS)

    def test_a_state_field_needs_the_block_first(self, tmp_path):
        _fresh_cache(tmp_path)
        with pytest.raises(TaxLawSetError, match="state"):
            _set(tmp_path, "state.sdi_rate", 0.012, source=FTB)

    def test_a_state_block_with_the_wrong_key_set_is_refused(self, tmp_path):
        _fresh_cache(tmp_path)
        block = dict(create_state_template("CA"))
        block["nyc_tax"] = {}
        with pytest.raises(TaxLawSetError, match="nyc_tax"):
            _set(tmp_path, "state", block, source=FTB)
        block = dict(create_state_template("CA"))
        del block["sdi_rate"]
        with pytest.raises(TaxLawSetError, match="sdi_rate"):
            _set(tmp_path, "state", block, source=FTB)

    def test_a_state_field_outside_the_template_is_refused(self, tmp_path):
        _fresh_cache(tmp_path)
        _set(tmp_path, "state", create_state_template("CA"), source=FTB)
        with pytest.raises(TaxLawSetError, match="sales_tax"):
            _set(tmp_path, "state.sales_tax.state_rate", 0.06, source=FTB)

    def test_florida_county_rate_takes_its_own_pin(self, tmp_path):
        _fresh_cache(tmp_path)
        dor = "https://floridarevenue.com/taxes/taxesfees/Pages/sales_tax.aspx"
        _set(tmp_path, "state", create_state_template("FL"), source=dor)
        _set(tmp_path, "state.sales_tax.state_rate", 0.06, source=dor)
        county = "https://floridarevenue.com/forms_library/current/dr15dss.pdf"
        _set(tmp_path, "state.sales_tax.county_surtax_rate", 0.01, source=county)
        data = _read(tmp_path)
        assert data["_sources"] == {"state.FL": dor,
                                    "state.FL.county_surtax_rate": county}
        assert data["_provenance"]["state.FL.county_surtax_rate"]["retrieved"] == NOW.isoformat()

    def test_exchange_rates_take_an_upper_case_currency_and_a_positive_rate(self, tmp_path):
        _fresh_cache(tmp_path)
        url = "https://www.irs.gov/individuals/international-taxpayers/yearly-average-currency-exchange-rates"
        _set(tmp_path, "exchange_rates.EUR", 0.92, source=url)
        data = _read(tmp_path)
        assert data["exchange_rates"] == {"EUR": 0.92}
        assert data["_sources"]["exchange_rates"] == url
        with pytest.raises(TaxLawSetError, match="currency"):
            _set(tmp_path, "exchange_rates.eur", 0.92, source=url)
        with pytest.raises(TaxLawSetError):
            _set(tmp_path, "exchange_rates.GBP", 0, source=url)

    def test_historical_top_rate_is_keyed_by_year_and_is_a_rate(self, tmp_path):
        _fresh_cache(tmp_path)
        _set(tmp_path, "federal.historical_top_rate.2019", 0.37, applies_to=2019)
        prov = _read(tmp_path)["_provenance"]["federal.historical_top_rate.2019"]
        assert prov["applies_to"] == 2019
        with pytest.raises(TaxLawSetError, match="calendar year"):
            _set(tmp_path, "federal.historical_top_rate.2018", 0.37, applies_to=2019)
        with pytest.raises(TaxLawSetError, match="year"):
            _set(tmp_path, "federal.historical_top_rate.abc", 0.37)
        with pytest.raises(TaxLawSetError, match="rate"):
            _set(tmp_path, "federal.historical_top_rate.2018", 37)

    def test_ptet_takes_a_schedule_per_entity_state(self, tmp_path):
        _fresh_cache(tmp_path)
        url = "https://www.ftb.ca.gov/file/business/credits/pass-through-entity-elective-tax.html"
        _set(tmp_path, "ptet.CA", {"schedule": [[0, 0.093, 0]], "vintage": "AB 150"},
             source=url)
        data = _read(tmp_path)
        assert data["ptet"]["CA"]["schedule"] == [[0, 0.093, 0]]
        assert data["_sources"]["ptet.CA"] == url
        with pytest.raises(TaxLawSetError, match="lower"):
            _set(tmp_path, "ptet.NY", {"schedule": [[1000, 0.0685, 0]], "vintage": "x"},
                 source="https://www.tax.ny.gov/bus/ptet/")
        with pytest.raises(TaxLawSetError, match="state"):
            _set(tmp_path, "ptet.California", {"schedule": [[0, 0.093, 0]], "vintage": "x"},
                 source=url)


class TestFreshnessIsPerBlock:
    """E7: `_meta.fetched` stood in for retrieval time, and `save_tax_law`
    rewrote it on every save. Freshness is the OLDEST block now, with the
    cache-wide stamp as the legacy fallback for a block that has no entry."""

    def _populated(self, tmp_path, meta_fetched, provenance, others=None):
        """A cache the walker reports no gaps on — the readiness fixture's
        complete federal side plus a no-tax state — so status turns on age
        alone. Every populated block is pinned. `others` dates every block
        `provenance` does not name; left None, those blocks have no entry and
        fall back to the cache-wide stamp."""
        from tests.test_ty2026_readiness import _complete_federal_ty2026_tax_law
        data = _complete_federal_ty2026_tax_law()
        data["state"] = create_state_template("TX", tax_year=2026)
        data["_sources"] = {pin: IRS for pin, _ in _expected_pins(data)}
        if others is not None and isinstance(provenance, dict):
            provenance = dict({pin: {"retrieved": others.isoformat(), "applies_to": 2026}
                               for pin, _ in _expected_pins(data)}, **provenance)
        data["_provenance"] = provenance
        data["_meta"] = {"tax_year": 2026, "fetched": meta_fetched.isoformat(),
                         "source": "x"}
        (tmp_path / "tax_law_2026.json").write_text(json.dumps(data))
        res = check_freshness(2026, str(tmp_path))
        return res, [f for f in res["null_fields"] if "_provenance" in f]

    def test_the_oldest_block_decides(self, tmp_path):
        res, _ = self._populated(
            tmp_path, datetime.now(),
            {"federal.filing_statuses": {"retrieved": datetime.now().isoformat(),
                                         "applies_to": 2026},
             "federal.capital_gains_rates": {
                 "retrieved": (datetime.now() - timedelta(days=40)).isoformat(),
                 "applies_to": 2026}},
            others=datetime.now())
        assert res["status"] == "STALE"
        assert res["age_days"] == 40
        assert res["oldest_block"] == "federal.capital_gains_rates"
        assert "federal.capital_gains_rates" in res["recommendation"]
        assert res["block_ages"]["federal.filing_statuses"] == 0
        assert res["block_ages"]["federal.capital_gains_rates"] == 40
        assert set(res["block_ages"]) == {p for p, _ in _expected_pins(
            json.loads((tmp_path / "tax_law_2026.json").read_text()))}

    def test_a_stale_cache_wide_stamp_does_not_age_blocks_that_are_dated(self, tmp_path):
        recent = datetime.now().isoformat()
        res, _ = self._populated(
            tmp_path, datetime.now() - timedelta(days=300),
            {"federal.filing_statuses": {"retrieved": recent, "applies_to": 2026},
             "federal.capital_gains_rates": {"retrieved": recent, "applies_to": 2026}},
            others=datetime.now())
        assert res["status"] == "FRESH", res
        assert res["age_days"] == 0

    def test_a_block_without_an_entry_falls_back_to_the_legacy_stamp(self, tmp_path):
        res, _ = self._populated(
            tmp_path, datetime.now() - timedelta(days=300),
            {"federal.filing_statuses": {"retrieved": datetime.now().isoformat(),
                                         "applies_to": 2026}})
        assert res["status"] == "STALE"
        assert res["age_days"] == 300
        assert res["block_ages"]["federal.filing_statuses"] == 0
        assert res["block_ages"]["federal.capital_gains_rates"] == 300
        assert res["block_ages"][res["oldest_block"]] == 300

    def test_a_legacy_cache_with_no_provenance_reads_as_before(self, tmp_path):
        res, _ = self._populated(tmp_path, datetime.now() - timedelta(days=3), {})
        assert res["status"] == "FRESH" and res["age_days"] == 3
        assert res["oldest_block"] is None or res["oldest_block"] in res["block_ages"]

    def test_a_malformed_provenance_block_is_incomplete(self, tmp_path):
        for bad in (["x"], {"federal.filing_statuses": "2026-01-01"},
                    {"federal.filing_statuses": {"retrieved": "yesterday",
                                                 "applies_to": 2026}}):
            res, prov = self._populated(tmp_path, datetime.now(), bad)
            assert res["status"] == "INCOMPLETE", bad
            assert prov, bad

    def test_a_block_that_applies_to_another_year_is_incomplete(self, tmp_path):
        res, prov = self._populated(
            tmp_path, datetime.now(),
            {"federal.filing_statuses": {"retrieved": datetime.now().isoformat(),
                                         "applies_to": 2025}})
        assert res["status"] == "INCOMPLETE"
        assert any("applies_to" in f and "2025" in f for f in prov)

    def test_the_multi_period_blocks_may_name_another_year(self, tmp_path):
        data = create_empty_tax_law(2026)
        data["federal"]["historical_top_rate"] = {"2019": 0.37}
        data["federal"]["underpayment_rates"] = [
            {"effective_from": "2027-01-01", "annual_rate": 0.07}]
        data["_sources"] = {"federal.historical_top_rate": IRS,
                            "federal.underpayment_rates": IRS}
        data["_provenance"] = {
            "federal.historical_top_rate": {"retrieved": datetime.now().isoformat(),
                                            "applies_to": 2019},
            "federal.underpayment_rates": {"retrieved": datetime.now().isoformat(),
                                           "applies_to": "2027-Q1"}}
        data["_meta"] = {"tax_year": 2026, "fetched": datetime.now().isoformat()}
        (tmp_path / "tax_law_2026.json").write_text(json.dumps(data))
        res = check_freshness(2026, str(tmp_path))
        assert not [f for f in res["null_fields"] if "_provenance" in f], res["null_fields"]

    def test_expected_pins_is_the_shared_block_roster(self):
        data = create_empty_tax_law(2026)
        data["federal"]["salt_cap"] = {"amount": 40400, "mfs_amount": 20200}
        data["state"] = create_state_template("FL")
        data["state"]["sales_tax"] = {"state_rate": 0.06, "county_surtax_rate": 0.01}
        data["exchange_rates"] = {"EUR": 0.92}
        assert [k for k, _ in _expected_pins(data)] == [
            "federal.salt_cap", "state.FL", "state.FL.county_surtax_rate",
            "exchange_rates"]


class TestTheSetCli:

    def _run(self, *args, cwd):
        import subprocess
        return subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parent.parent
                                 / "agents" / "lib" / "tax_law_fetcher.py"), *args],
            capture_output=True, text=True, cwd=str(cwd))

    def test_set_round_trips_through_the_command_line(self, tmp_path):
        _fresh_cache(tmp_path)
        proc = self._run("set", "federal.filing_statuses.mfj.standard_deduction",
                         "32200", "--source", IRS, "--year", "2026", cwd=tmp_path)
        assert proc.returncode == 0, proc.stderr
        data = _read(tmp_path)
        assert data["federal"]["filing_statuses"]["mfj"]["standard_deduction"] == 32200
        assert "federal.filing_statuses.mfj.standard_deduction" in data["_provenance"]
        proc = self._run("set", "federal.filing_statuses.mfj.brackets",
                         json.dumps(TestSetFigureValidatesBrackets.GOOD),
                         "--source", IRS, "--year", "2026", cwd=tmp_path)
        assert proc.returncode == 0, proc.stderr
        assert len(_read(tmp_path)["federal"]["filing_statuses"]["mfj"]["brackets"]) == 3

    def test_a_refusal_is_one_error_line_and_exit_1(self, tmp_path):
        _fresh_cache(tmp_path)
        proc = self._run("set", "federal.filing_statuses.mfj.standard_deduction",
                         "32200", "--source", "https://nerdwallet.com/x",
                         "--year", "2026", cwd=tmp_path)
        assert proc.returncode == 1
        assert proc.stderr.startswith("Error: ") and "Traceback" not in proc.stderr
        proc = self._run("set", "federal.filing_statuses.mfj.brackets", "[{bad",
                         "--source", IRS, "--year", "2026", cwd=tmp_path)
        assert proc.returncode == 1 and "JSON" in proc.stderr

    def test_a_bare_word_is_a_string_and_a_numeral_is_a_number(self, tmp_path):
        _fresh_cache(tmp_path)
        proc = self._run("set", "state", json.dumps(create_state_template("CA")),
                         "--source", FTB, "--year", "2026", cwd=tmp_path)
        assert proc.returncode == 0, proc.stderr
        proc = self._run("set", "state.sdi_rate", "0.012", "--source", FTB,
                         "--year", "2026", cwd=tmp_path)
        assert proc.returncode == 0, proc.stderr
        assert _read(tmp_path)["state"]["sdi_rate"] == 0.012
        # The bare word: no quotes on the command line, a string in the file.
        proc = self._run("set", "state.type", "graduated_income", "--source", FTB,
                         "--year", "2026", cwd=tmp_path)
        assert proc.returncode == 0, proc.stderr
        assert _read(tmp_path)["state"]["type"] == "graduated_income"


class TestTheDocumentsNameTheIngestPath:

    def test_the_fetch_reference_writes_through_set_and_never_by_hand(self):
        fetch = (Path(__file__).resolve().parent.parent / ".agents" / "skills"
                 / "tax-setup" / "references" / "tax-law-fetch.md").read_text()
        assert "tax_law_fetcher.py set" in fetch
        assert "--source" in fetch and "--year" in fetch
        assert "by hand" in fetch.lower()
        assert "_provenance" in fetch

    def test_the_runbook_writes_through_set_and_names_the_per_block_dates(self):
        """V4 deliberately left the auditor definition alone: its bytes are
        digest-pinned by the acceptance record, and an edit demands the
        fresh-session replay the season-open runbook schedules. That edit rode
        Y2's replay, in #7."""
        root = Path(__file__).resolve().parent.parent
        runbook = (root / "docs" / "ops" / "season-open-runbook.md").read_text()
        assert "tax_law_fetcher.py set" in runbook
        assert "_provenance" in runbook


class TestTheReviewRoundRules:
    """The rules the pre-merge review round added to `set` and to the
    freshness audit. Each is a door the first cut left open, named in the
    docstring; every synthetic figure is a plausible transcription slip."""

    def test_a_closed_top_bracket_is_refused_and_a_closed_table_cannot_undertax(self, tmp_path):
        """Dropping the "and over" row passed every check, and
        `compute_bracket_tax` returned the tax on the part below it."""
        from agents.lib.tax_computations import compute_bracket_tax
        _fresh_cache(tmp_path)
        closed = [{"rate": 0.10, "min": 0, "max": 11925},
                  {"rate": 0.12, "min": 11925, "max": 48475}]
        with pytest.raises(TaxLawSetError, match="last bracket's max must be null"):
            _set(tmp_path, "federal.filing_statuses.single.brackets", closed)
        with pytest.raises(ValueError, match="closed bracket table"):
            compute_bracket_tax(60000, closed)
        assert compute_bracket_tax(40000, closed)[0] == pytest.approx(1192.5 + 0.12 * 28075)

    def test_the_irs_inclusive_reading_is_normalised_not_refused(self, tmp_path):
        """'Over $11,925 but not over $48,475' transcribes as min 11926; the
        bounds are half-open, so it is normalised to the previous max."""
        _fresh_cache(tmp_path)
        inclusive = [{"rate": 0.10, "min": 0, "max": 11925},
                     {"rate": 0.12, "min": 11926, "max": None}]
        _set(tmp_path, "federal.filing_statuses.single.brackets", inclusive)
        assert _read(tmp_path)["federal"]["filing_statuses"]["single"]["brackets"][1]["min"] == 11925
        with pytest.raises(TaxLawSetError, match="half-open"):
            _set(tmp_path, "federal.filing_statuses.single.brackets",
                 [{"rate": 0.10, "min": 0, "max": 11925},
                  {"rate": 0.12, "min": 12000, "max": None}])

    def test_a_partial_block_is_refused_and_a_leaf_write_seeds_its_parent(self, tmp_path):
        """A block written with fewer keys than the seed replaced a fuller one,
        and a leaf under a missing parent materialised `{}` — both invisible
        to the freshness walker, which only sees keys that are present."""
        _fresh_cache(tmp_path)
        with pytest.raises(TaxLawSetError, match="exactly the schema's keys"):
            _set(tmp_path, "federal.filing_statuses.single", {"standard_deduction": 15000})
        data = _read(tmp_path)
        del data["federal"]["amt"]
        (tmp_path / "tax_law_2026.json").write_text(json.dumps(data))
        _set(tmp_path, "federal.amt.exemption.single", 90400)
        amt = _read(tmp_path)["federal"]["amt"]
        assert amt["exemption"] == {"single": 90400, "mfj": None, "mfs": None}
        assert set(amt) == set(create_empty_tax_law(2026)["federal"]["amt"])
        res = check_freshness(2026, str(tmp_path))
        assert any("federal.amt.exemption.mfj" in f for f in res["null_fields"])

    def test_a_whole_federal_or_ptet_write_is_refused_not_a_traceback(self, tmp_path):
        _fresh_cache(tmp_path)
        for dotted in ("federal", "ptet"):
            with pytest.raises(TaxLawSetError, match="too coarse"):
                _set(tmp_path, dotted, {"x": 1})

    def test_provenance_is_per_figure_and_the_oldest_entry_under_a_pin_dates_the_block(self, tmp_path):
        """One re-fetched leaf used to re-date the whole block (E7 at block
        scope) and overwrite the block's source with a page holding only
        that leaf."""
        _fresh_cache(tmp_path)
        old = NOW.replace(year=NOW.year - 1)
        _set(tmp_path, "federal.filing_statuses.mfj.standard_deduction", 32200, now=old)
        _set(tmp_path, "federal.filing_statuses.single.standard_deduction", 16100)
        data = _read(tmp_path)
        assert set(data["_provenance"]) == {
            "federal.filing_statuses.mfj.standard_deduction",
            "federal.filing_statuses.single.standard_deduction"}
        assert data["_sources"]["federal.filing_statuses"] == IRS
        res = check_freshness(2026, str(tmp_path))
        assert res["block_ages"]["federal.filing_statuses"] >= 364
        assert res["oldest_block"] == "federal.filing_statuses"

    def test_a_cache_with_no_usable_meta_is_not_re_dated_by_a_set(self, tmp_path):
        """`save_tax_law(stamp_fetched=False)` minted `_meta.fetched` when
        `_meta` was missing, dating every un-provenanced block today."""
        _fresh_cache(tmp_path)
        data = _read(tmp_path)
        del data["_meta"]
        (tmp_path / "tax_law_2026.json").write_text(json.dumps(data))
        _set(tmp_path, "federal.fbar_threshold", 10000)
        data = _read(tmp_path)
        assert "fetched" not in data["_meta"]
        assert check_freshness(2026, str(tmp_path))["status"] != "FRESH"

    def test_applies_to_is_checked_at_write_time_whatever_its_spelling(self, tmp_path):
        """Only an `int` period was compared to the year, so "TY2019" pinned a
        prior-year figure into the cache with no complaint."""
        _fresh_cache(tmp_path)
        for period in ("TY2019", "2019", 2019, 2019.0):
            with pytest.raises(TaxLawSetError, match="applies_to"):
                _set(tmp_path, "federal.filing_statuses.single.standard_deduction",
                     15750, applies_to=period)
        _set(tmp_path, "federal.filing_statuses.single.standard_deduction", 15750,
             applies_to=2026)

    def test_a_retrieved_time_in_the_future_is_incomplete(self, tmp_path):
        _fresh_cache(tmp_path)
        data = _read(tmp_path)
        data["_provenance"] = {"federal.filing_statuses": {
            "retrieved": NOW.replace(year=NOW.year + 2).isoformat(), "applies_to": 2026}}
        (tmp_path / "tax_law_2026.json").write_text(json.dumps(data))
        res = check_freshness(2026, str(tmp_path))
        assert any("in the future" in f for f in res["null_fields"])

    def test_the_audit_runs_the_write_rules_over_a_cache_it_did_not_write(self, tmp_path):
        """A hand-edited swap of the single and joint figures, and a zero
        where an indexed amount belongs, are INCOMPLETE — not FRESH."""
        _fresh_cache(tmp_path)
        data = _read(tmp_path)
        data["federal"]["schedule_1a"]["overtime_cap"] = {"single": 25000, "mfj": 12500}
        (tmp_path / "tax_law_2026.json").write_text(json.dumps(data))
        res = check_freshness(2026, str(tmp_path))
        assert res["status"] == "INCOMPLETE"
        assert any("overtime_cap.mfj" in f and "below" in f for f in res["null_fields"])

    def test_the_sibling_rule_is_derived_from_the_schema(self, tmp_path):
        """The hand table covered seven of the fifteen single/mfj pairs; the
        rule now reads the cache, so `schedule_1a` is covered too."""
        _fresh_cache(tmp_path)
        _set(tmp_path, "federal.schedule_1a.overtime_cap.single", 12500)
        with pytest.raises(TaxLawSetError, match="below"):
            _set(tmp_path, "federal.schedule_1a.overtime_cap.mfj", 6000)
        with pytest.raises(TaxLawSetError, match="unfetched state wearing a number"):
            _set(tmp_path, "federal.child_tax_credit.amount_per_child", 0)
        _set(tmp_path, "federal.child_tax_credit.amount_per_child", 2200)
        with pytest.raises(TaxLawSetError, match="below"):
            _set(tmp_path, "federal.child_tax_credit.refundable_limit", 2500)

    def test_a_non_finite_number_anywhere_in_the_cache_refuses_to_load(self, tmp_path):
        """`1e400` parses to inf and passed every `is None` guard; `_is_number`
        guards then SKIPPED it, and the next save wrote the literal Infinity."""
        _fresh_cache(tmp_path)
        raw = (tmp_path / "tax_law_2026.json").read_text()
        assert ": null" in raw
        (tmp_path / "tax_law_2026.json").write_text(raw.replace(": null", ": 1e400", 1))
        with pytest.raises(ValueError, match="non-finite"):
            load_tax_law(2026, str(tmp_path))
        res = check_freshness(2026, str(tmp_path))
        assert res["status"] == "INCOMPLETE" and "non-finite" in res["null_fields"][0]
        with pytest.raises(ValueError, match="non-finite"):   # the loader's, before any write
            _set(tmp_path, "federal.social_security.wage_base", 184500)


class TestTheCapitalGainsBreakpointsAreStatusSpecific:
    """X1: the seed carries four keys, `set` takes all four, and the ordering
    HoH between single and joint, MFS never above single, is a refusal."""

    def test_the_seed_keys_all_four_statuses(self):
        cg = create_empty_tax_law(2026)["federal"]["capital_gains_rates"]
        assert set(cg["zero_pct_limit"]) == {"single", "mfj", "mfs", "hoh"}
        assert set(cg["fifteen_pct_limit"]) == {"single", "mfj", "mfs", "hoh"}

    def test_set_takes_all_four_and_orders_them(self, tmp_path):
        _fresh_cache(tmp_path)
        _set(tmp_path, "federal.capital_gains_rates.zero_pct_limit",
             {"single": 48350, "mfj": 96700, "mfs": 48350, "hoh": 64750})
        _set(tmp_path, "federal.capital_gains_rates.fifteen_pct_limit",
             {"single": 533400, "mfj": 600050, "mfs": 300000, "hoh": 566700})
        with pytest.raises(TaxLawSetError, match="hoh"):
            _set(tmp_path, "federal.capital_gains_rates.zero_pct_limit.hoh", 99000)
        with pytest.raises(TaxLawSetError, match="mfs"):
            _set(tmp_path, "federal.capital_gains_rates.fifteen_pct_limit.mfs", 540000)

    def test_the_fetch_reference_and_the_cache_doc_say_all_four(self):
        """Y5 moved the per-status keying TABLE out of AGENTS.md, so the positive
        claim is pinned where the table now lives. The negative is asserted against
        BOTH files: the pre-X1 text grouped `capital_gains_rates` with the two-key
        blocks, and that grouping must not come back anywhere an accessor is
        written from."""
        root = Path(__file__).resolve().parent.parent
        fetch = (root / ".agents" / "skills" / "tax-setup" / "references"
                 / "tax-law-fetch.md").read_text()
        assert "`mfs`, `hoh`" in fetch and "half of joint" in fetch
        cache_doc = (root / "docs" / "contributing" / "tax-law-cache.md").read_text()
        assert "`filing_statuses` and `capital_gains_rates` have all four" in cache_doc
        for text in (cache_doc, (root / "AGENTS.md").read_text()):
            assert "`capital_gains_rates`, `child_tax_credit.phase_out_start`" not in text
        # The TABLE, not only the sentence under it. An accessor author reads the
        # row; asserting the prose alone let the row be edited to state X1's
        # exact pre-fix error — `capital_gains_rates` moved in beside the two-key
        # blocks — with this test green and the doc contradicting itself.
        rows = [ln for ln in cache_doc.splitlines()
                if ln.startswith("|") and "capital_gains_rates" in ln]
        assert len(rows) == 1, (
            f"`capital_gains_rates` appears in {len(rows)} keying rows; it is "
            "keyed by all four statuses and belongs in exactly one")
        assert "all four" in rows[0], (
            f"the keying table now says {rows[0].strip()!r} — collapsing capital "
            "gains breakpoints to `single` is what X1 fixed, and it handed an MFS "
            "or HoH filer another taxpayer's 0%/15% limits")


class TestTheStatusChainIsDerivedFromTheSchema:
    """joint ≥ head of household ≥ single ≥ separate, for every per-status
    map in the cache — derived by walking it, so the ordering table holds only
    what the chain cannot see (the transposed standard deductions, the 15% ≥
    0% breakpoints, the SALT and CTC pairs)."""

    def test_a_map_the_old_table_never_listed_is_ordered(self, tmp_path):
        _fresh_cache(tmp_path)
        _set(tmp_path, "federal.niit.threshold",
             {"single": 200000, "mfj": 250000, "mfs": 125000})
        with pytest.raises(TaxLawSetError, match="below"):
            _set(tmp_path, "federal.niit.threshold",
                 {"single": 200000, "mfj": 250000, "mfs": 260000})

    def test_the_four_status_breakpoints_follow_the_chain(self, tmp_path):
        _fresh_cache(tmp_path)
        good = {"single": 49450, "mfj": 98900, "mfs": 49450, "hoh": 66200}
        _set(tmp_path, "federal.capital_gains_rates.zero_pct_limit", good)
        for bad in ({**good, "hoh": 99000}, {**good, "mfs": 50000}, {**good, "hoh": 40000}):
            with pytest.raises(TaxLawSetError, match="below"):
                _set(tmp_path, "federal.capital_gains_rates.zero_pct_limit", bad)

    def test_a_populated_cache_satisfies_the_chain(self):
        from agents.lib.tax_law_fetcher import _get_path, _sibling_pairs, _STATUS_CHAIN
        assert _STATUS_CHAIN == ("mfj", "hoh", "single", "mfs")
        law = _populated()
        pairs = _sibling_pairs(law)
        assert pairs, "the walk found no per-status map"
        for hi, lo in pairs:
            assert _get_path(law, hi) >= _get_path(law, lo), (hi, lo)


class TestTheBreakpointRelationsTheStatuteImposes:
    """Not just "not below": head of household is STRICTLY above single, the
    separate 15% breakpoint strictly below single's, and the separate 0%
    breakpoint EQUAL to single's. A copied single column — the usual slip —
    passes every non-strict pair and none of these."""

    GOOD = {"single": 48350, "mfj": 96700, "mfs": 48350, "hoh": 64750}
    GOOD15 = {"single": 533400, "mfj": 600050, "mfs": 300000, "hoh": 566700}

    def test_a_copied_single_column_is_refused(self, tmp_path):
        _fresh_cache(tmp_path)
        _set(tmp_path, "federal.capital_gains_rates.zero_pct_limit", self.GOOD)
        _set(tmp_path, "federal.capital_gains_rates.fifteen_pct_limit", self.GOOD15)
        with pytest.raises(TaxLawSetError, match="not above"):
            _set(tmp_path, "federal.capital_gains_rates.zero_pct_limit.hoh", 48350)
        with pytest.raises(TaxLawSetError, match="not above"):
            _set(tmp_path, "federal.capital_gains_rates.fifteen_pct_limit.mfs", 533400)
        with pytest.raises(TaxLawSetError, match="same class"):
            _set(tmp_path, "federal.capital_gains_rates.zero_pct_limit.mfs", 40000)


class TestAStructuralConstantThatDriftedFromTheSeedIsIncomplete:
    """The Form 8938 `mfj_us` row was wrong in the seed until 2026-09-06;
    every cache created before that still carries the doubled pair, the
    engine prefers the cache, and nothing pinned it — a domestic couple with
    $180K abroad was told no Form 8938 was due."""

    def test_the_old_doubled_pair_reads_incomplete(self, tmp_path):
        _fresh_cache(tmp_path)
        data = _read(tmp_path)
        data["federal"]["form_8938_thresholds"]["mfj_us"] = {"year_end": 200000, "any_time": 300000}
        (tmp_path / "tax_law_2026.json").write_text(json.dumps(data))
        res = check_freshness(2026, str(tmp_path))
        assert res["status"] == "INCOMPLETE"
        assert any("form_8938_thresholds.mfj_us.year_end" in f and "older seed" in f
                   for f in res["null_fields"])

    def test_the_seed_itself_is_clean(self, tmp_path):
        from agents.lib.tax_law_fetcher import _structural_drift
        assert _structural_drift(create_empty_tax_law(2026), 2026) == []


def test_a_two_key_breakpoint_cache_reads_incomplete(tmp_path):
    """The walker sees only present keys, so a pre-X1 cache keyed single/mfj
    was FRESH while the accessor read None for HoH/MFS and refused, naming
    /tax-setup — a loop for the filer."""
    _fresh_cache(tmp_path)
    data = _read(tmp_path)
    data["federal"]["capital_gains_rates"] = {
        "zero_pct_limit": {"single": 48350, "mfj": 96700},
        "fifteen_pct_limit": {"single": 533400, "mfj": 600050}}
    (tmp_path / "tax_law_2026.json").write_text(json.dumps(data))
    res = check_freshness(2026, str(tmp_path))
    assert res["status"] == "INCOMPLETE"
    assert any("zero_pct_limit.hoh (key absent" in f for f in res["null_fields"])
    assert any("fifteen_pct_limit.mfs (key absent" in f for f in res["null_fields"])


class TestTheCodexRoundRules:
    """The local `codex review --base` pass over this branch. Three of its
    four findings are about a figure's AGE — the quantity the whole freshness
    contract is — and the fourth is a figure a state had no way to state."""

    def _legacy_pair(self, tmp_path):
        """A cache carrying an UNPROVENANCED figure beside the one a `set` is
        about to write: the shape every cache written before this command has,
        and the only one in which the legacy stamp still says anything."""
        _fresh_cache(tmp_path)
        data = _read(tmp_path)
        data["federal"]["filing_statuses"]["mfj"]["standard_deduction"] = 32200
        (tmp_path / "tax_law_2026.json").write_text(json.dumps(data))
        return (datetime.now() - datetime(2026, 8, 1)).days

    def test_a_leaf_write_leaves_its_untouched_siblings_as_old_as_they_were(
            self, tmp_path):
        """A block was dated from its entries ALONE once it had any, so one
        `set` against a legacy cache reported every other figure in that block
        as retrieved today — stale law passing the freshness contract, which
        is the direction AGENTS.md §4 makes a hard error. The ingest path
        writes one figure at a time, so this is its ordinary use."""
        legacy = self._legacy_pair(tmp_path)
        _set(tmp_path, "federal.filing_statuses.single.standard_deduction", 15750)
        res = check_freshness(2026, str(tmp_path))
        assert res["block_ages"]["federal.filing_statuses"] == legacy

    def test_the_legacy_stamp_drops_out_once_every_figure_is_covered(self, tmp_path):
        """...and the rule cannot be "a legacy cache is stale for ever", which
        is a gate crying wolf on a block that has been re-read in full."""
        self._legacy_pair(tmp_path)
        _set(tmp_path, "federal.filing_statuses.single.standard_deduction", 15750)
        _set(tmp_path, "federal.filing_statuses.mfj.standard_deduction", 32200)
        res = check_freshness(2026, str(tmp_path))
        assert res["block_ages"]["federal.filing_statuses"] == (
            datetime.now() - NOW).days

    def test_a_block_write_supersedes_the_entries_inside_it(self, tmp_path):
        """An entry for a figure the write has just replaced went on dating the
        block from a retrieval that no longer describes anything in it, so a
        complete re-fetch could not clear STALE."""
        _fresh_cache(tmp_path)
        last_year = NOW.replace(year=NOW.year - 1)
        _set(tmp_path, "federal.salt_cap.amount", 40400, now=last_year)
        _set(tmp_path, "federal.salt_cap", {"amount": 40400, "mfs_amount": 20200})
        data = _read(tmp_path)
        assert [k for k in data["_provenance"] if k.startswith("federal.salt_cap")] \
            == ["federal.salt_cap"]
        res = check_freshness(2026, str(tmp_path))
        assert res["block_ages"]["federal.salt_cap"] == (datetime.now() - NOW).days

    def test_a_state_can_say_it_has_no_standard_deduction(self, tmp_path):
        """New Jersey has none. The schema's null means "not fetched", so
        refusing every zero left the figure unstatable: writing it failed and
        leaving it null read INCOMPLETE for ever on a figure read correctly."""
        _fresh_cache(tmp_path)
        data = _read(tmp_path)
        data["state"] = create_state_template("CA")
        (tmp_path / "tax_law_2026.json").write_text(json.dumps(data))
        _set(tmp_path, "state.standard_deduction.single", 0, source=FTB)
        assert _read(tmp_path)["state"]["standard_deduction"]["single"] == 0

    def test_a_federal_zero_is_still_the_unfetched_state(self, tmp_path):
        """The asymmetry: every federal amount here is indexed, and none of
        them is ever zero."""
        _fresh_cache(tmp_path)
        with pytest.raises(TaxLawSetError, match="zero"):
            _set(tmp_path, "federal.fbar_threshold", 0)

    def test_a_retrieved_time_carrying_an_offset_is_read_not_crashed_on(
            self, tmp_path):
        """`fromisoformat` returns an AWARE datetime for a stamp written with
        an offset or a `Z`, and comparing one against the naive `datetime.now()`
        this module dates everything from raised TypeError — a crash where a
        freshness verdict belongs, reachable through `set_figure` itself."""
        from datetime import timezone
        _fresh_cache(tmp_path)
        out = _set(tmp_path, "federal.filing_statuses.single.standard_deduction",
                   15750, now=NOW.replace(tzinfo=timezone.utc))
        res = check_freshness(2026, str(tmp_path))
        assert isinstance(res["block_ages"][out["pin"]], int)
        assert not [f for f in res["null_fields"] if "_provenance" in f]


class TestEveryGateCliUsesOneExitContract:
    """V5. Four CLIs answer "is it safe to continue" and three of them said so
    the same way: 0 clean, 2 blocked, 1 could not run. The freshness check —
    which AGENTS.md §2 opens by calling the only check there is for a stale
    figure, because "a stale figure silently produces a wrong return that looks
    completely plausible" — printed its verdict and exited 0 for FRESH, STALE,
    INCOMPLETE and NOT_FOUND alike.

    So a workspace with NO CACHE AT ALL, the state every skill's Step 0.5 says to
    STOP on, reported success to anything reading `$?`. The one gate with no
    downstream check was the one that could not fail.

    The JSON is still what a reader acts on — which figures, which block, how old.
    The exit code says only whether it is safe to continue, which is what a script
    can act on, and now every gate says it the same way.
    """

    CLEAN, BLOCKED, COULD_NOT_RUN = 0, 2, 1

    def _run(self, args, cwd):
        return subprocess.run([sys.executable, *args], capture_output=True,
                              text=True, cwd=str(cwd))

    def _fetcher(self, workspace, year=2026):
        return self._run([str(REPO / "agents" / "lib" / "tax_law_fetcher.py"),
                          "freshness", str(year), str(workspace)], REPO)

    def test_a_fresh_cache_is_clean(self, tmp_path):
        """The other half, and the one this class was missing: every assertion
        here was about BLOCKING, so a change that exited 2 unconditionally passed
        the lot — and that failure blocks every run of every skill rather than
        letting a stale one through. A contract needs both ends pinned.

        The cache comes from `evals.fixture`, which exists to build a complete
        one and whose own suite asserts it reports FRESH — the same question, so
        the same builder rather than a second hand-filled schema here."""
        from evals import fixture as F
        F.save_tax_law(F.YEAR, F.tax_law(), str(tmp_path))
        proc = self._fetcher(tmp_path, year=F.YEAR)
        assert json.loads(proc.stdout)["status"] == "FRESH", proc.stdout[:400]
        assert proc.returncode == self.CLEAN

    def test_a_missing_cache_is_blocked_not_clean(self, tmp_path):
        """The case that was exiting 0, and the one every Step 0.5 calls a STOP."""
        proc = self._fetcher(tmp_path)
        assert proc.returncode == self.BLOCKED
        assert json.loads(proc.stdout)["status"] == "NOT_FOUND"

    def test_a_stale_but_otherwise_correct_cache_is_NOT_blocked(self, tmp_path):
        """STALE means "older than the window", not "wrong" — every figure here
        is right and `null_fields` is empty. Step 0.5's own bullet ends "if no
        changes, proceed", so blocking it would contradict the step it serves,
        and the freshness window is far shorter than a filing season.

        The first version of this fix DID block it, and the test that was meant
        to cover the case used an EMPTY cache — 56 nulls, reported INCOMPLETE —
        against an assertion that accepted either status. It never tested STALE
        at all."""
        from evals import fixture as F
        F.save_tax_law(F.YEAR, F.tax_law(), str(tmp_path))
        cache = tmp_path / f"tax_law_{F.YEAR}.json"
        law = json.loads(cache.read_text())
        law["_meta"]["fetched"] = "2000-01-01T00:00:00"
        cache.write_text(json.dumps(law))
        proc = self._fetcher(tmp_path, year=F.YEAR)
        report = json.loads(proc.stdout)
        assert report["status"] == "STALE", report["status"]
        assert report["null_fields"] == [], "not a clean stale cache; fix the setup"
        assert proc.returncode == self.CLEAN

    def test_an_incomplete_cache_is_not_blocked_and_keeps_its_null_fields(
            self, tmp_path):
        """INCOMPLETE fires on CORRECT DATA for the commonest taxpayer there is:
        `exchange_rates` is empty for every domestic-only filer. Blocking on it
        exited 2 on every Step 0.5 of a wholly ordinary return — `gates that cry
        wolf`, which is a gate the agent learns to reason past.

        And the report has to survive, because the step's remedy is to re-fetch
        the fields `null_fields` names."""
        from evals import fixture as F
        law = F.tax_law()
        law["exchange_rates"] = {}          # a domestic-only taxpayer
        F.save_tax_law(F.YEAR, law, str(tmp_path))
        proc = self._fetcher(tmp_path, year=F.YEAR)
        report = json.loads(proc.stdout)
        assert report["status"] == "INCOMPLETE"
        assert report["null_fields"], "the report must still say WHICH figures"
        assert proc.returncode == self.CLEAN

    def test_the_report_is_still_printed_when_it_blocks(self, tmp_path):
        """The exit code replaces nothing: it carries the one bit a script can
        act on without parsing, and the JSON carries everything a reader acts
        on."""
        proc = self._fetcher(tmp_path)
        assert proc.returncode == self.BLOCKED
        report = json.loads(proc.stdout)
        assert "status" in report and "recommendation" in report

    def test_a_cache_this_process_cannot_read_is_could_not_run(self, tmp_path):
        """The contract's third arm, which one revision of this claimed was
        unreachable — in the source, in a test docstring, in test-invariants and
        in the changelog. `load_tax_law` reads with `read_text()`, so a file this
        process cannot open raises PermissionError straight through, and
        AGENTS.md §1 mandates 0600 on that very file: a restored backup or one
        owned by another uid is the ordinary way here.

        "The figures are stale" and "I could not tell" are different
        instructions, and a traceback is neither."""
        if os.name == "nt" or os.geteuid() == 0:  # pragma: no cover
            pytest.skip("POSIX mode bits, and root reads anything")
        cache = tmp_path / "tax_law_2026.json"
        cache.write_text("{}")
        cache.chmod(0o000)
        try:
            proc = self._fetcher(tmp_path)
        finally:
            cache.chmod(0o600)
        assert proc.returncode == self.COULD_NOT_RUN
        assert "Traceback" not in proc.stderr
        assert "could not check freshness" in proc.stderr

    def test_a_corrupt_cache_is_blocked_and_not_a_traceback(self, tmp_path):
        """`check_freshness` handles a corrupt cache itself — it warns, removes
        it so the figures can be re-fetched, and reports NOT_FOUND. What this
        pins is that the wrapper does not turn that into either a clean exit or
        a traceback.

        It does NOT cover the contract's could-not-run arm: no input reaches it,
        which the source says beside the handler rather than leaving a reader to
        assume this test exercises it."""
        (tmp_path / "tax_law_2026.json").write_text("{not json")
        proc = self._fetcher(tmp_path)
        assert proc.returncode == self.BLOCKED
        assert "Traceback" not in proc.stderr
        assert json.loads(proc.stdout)["status"] == "NOT_FOUND"

    def test_every_skill_that_runs_it_no_longer_says_the_exit_code_lies(self):
        """Five skills carried a workaround in prose — "act on the status field,
        NOT the exit code, `freshness` exits 0 even for NOT_FOUND". They were
        compensating for a CLI that lied, which is the clearest possible sign the
        CLI was wrong. A workaround left standing over a fixed defect teaches the
        next reader that the fix did not happen."""
        skills = ("tax-compute", "tax-verify", "tax-fbar", "tax-review", "tax-parse")
        for name in skills:
            text = (REPO / ".agents" / "skills" / name / "SKILL.md").read_text()
            assert "freshness" in text, name
            assert "exits 0 even" not in text, (
                f"{name} still says the freshness command exits 0 on a bad cache")
            assert "Exit 2 means NOT_FOUND" in text, (
                f"{name} does not say what the blocked code means here")
            assert "it is the launcher refusing" in text, (
                f"{name} does not warn that `run.sh` and the engine's own venv "
                "guard ALSO exit 2, with no output — a claim that any non-zero "
                "exit is this gate's verdict is false, and the first version of "
                "this change pinned that false claim in a test")

    def test_this_class_covers_the_fetcher_and_says_who_covers_the_rest(self):
        """The first spelling of this was a source grep — `"2" in source and
        "blocked" in source.lower()` across four modules — and it asserted
        nothing: a 2 appears in any file of that size, so three of the four gates
        were "covered" by containing a digit. That is the same defect a review
        caught one PR earlier in a different test, which is the argument for
        writing down what a class does NOT cover.

        What this class covers is the FETCHER, behaviourally, because it is the
        gate that disagreed. The other three already exit 2 when blocked and
        already have that pinned where their own blocked states are cheap to
        build — `test_capabilities.py`, `test_preflight.py`, `test_tie_out.py`.
        Rebuilding those workspaces here to re-assert it would be a second, and
        weaker, owner of a question they already answer."""
        for module, suite in (("capabilities", "test_capabilities.py"),
                              ("preflight", "test_preflight.py"),
                              ("tie_out", "test_tie_out.py")):
            text = (REPO / "tests" / suite).read_text()
            assert "returncode == 2" in text or "_main(" in text and "== 2" in text, (
                f"{suite} no longer pins {module}'s blocked exit code, and this "
                "class does not cover it either — one of the two has to")


# --- Z1 slice 1: the NY fetched block ---------------------------------------
#
# The block is a SKELETON — every indexed figure null until /tax-setup fetches
# it. What these pin is the SHAPE, because the shape is where a state module
# goes wrong before it computes anything: a status mapped to another status's
# schedule, a regime with no key to put it in, and a "fetched" cache that is
# missing the rules that decide the return.
#
# Every case below exists because a review of the FIRST version of this block
# found the shape inadequate against the statute, in the UNDER-statement
# direction. They are written as the corrections, not as decoration.
#
# Maintained contract and sources:
# docs/contributing/state-module-ny.md


def test_the_california_status_map_takes_only_the_ftb_pairings(tmp_path):
    cache = create_empty_tax_law(2026)
    cache["state"] = create_state_template("CA", 2026)
    save_tax_law(2026, cache, str(tmp_path))
    for status, schedule in {"single": "x", "mfs": "x", "mfj": "y", "qss": "y", "hoh": "z"}.items():
        path = f"state.bracket_schedule_by_status.{status}"
        for wrong in {"x", "y", "z"} - {schedule}:
            with pytest.raises(TaxLawSetError, match="does not match the California schedule heading"):
                _set(tmp_path, path, wrong, source=FTB)
        _set(tmp_path, path, schedule, source=FTB)
        assert _read(tmp_path)["state"]["bracket_schedule_by_status"][status] == schedule


class TestTheNewYorkBlock:

    STATUSES = ("single", "mfj", "mfs", "hoh", "qss")
    SCHEDULES = ("a", "b", "c")

    def test_the_brackets_are_keyed_by_schedule_not_by_status(self):
        """§601 has THREE schedules and the status pairings are statutory
        identities — (a) covers MFJ and the surviving spouse, (c) covers single
        and MFS. Five per-status lists would let a fetch populate `mfj` and
        leave `qss` empty, and an empty schedule is a silent ZERO tax rather
        than an error. One list per schedule cannot be half-fetched that way."""
        block = create_state_template("NY")
        assert set(block["brackets"]) == set(self.SCHEDULES), (
            "NY's brackets are keyed by something other than the three §601 "
            "schedules; a per-status keying can go half-fetched")
        assert all(v == [] for v in block["brackets"].values())
        mapping = block["bracket_schedule_by_status"]
        assert set(mapping) == set(self.STATUSES)
        assert mapping["qss"] == mapping["mfj"] == "a", (
            "QSS uses the married-joint schedule under §601(a) — splitting "
            "them invites an empty QSS schedule and a zero-tax return")
        assert mapping["mfs"] == mapping["single"] == "c", (
            "MFS uses the SINGLE schedule under §601(c). This is the pairing "
            "an agent is most likely to guess wrong, because MFS looks married")

    def test_the_standard_deduction_keeps_the_dependent_split(self):
        """The real trap in New York's table, and it is not the one it looks
        like. QSS's amount EQUALS MFJ's and MFS's equals single's — those are
        pairings to get right, not differences to hunt for. What has no
        analogue anywhere else in this cache is a SINGLE filer who can be
        claimed as a dependent on another return: a different, much smaller
        amount, on a fact nothing in the intake asks yet."""
        deduction = create_state_template("NY")["standard_deduction"]
        assert set(deduction) == set(self.STATUSES) | {"single_dependent"}
        assert all(v is None for v in deduction.values())

    def test_the_recapture_can_hold_every_tier(self):
        """The correction that mattered most. Above the entry threshold the
        taxpayer's NY TAXABLE INCOME selects a tier, each with its own
        recapture base and incremental benefit, and both move year to year. A
        shape holding only the entry threshold reproduces the first worksheet
        and nothing else — which UNDER-states every return above the first
        tier, in the direction the bias rule calls a hard error."""
        block = create_state_template("NY")["tax_table_benefit_recapture"]
        assert block["entry_threshold"] is None
        assert not isinstance(block["entry_threshold"], dict), (
            "the entry threshold is ONE figure for every filing status; a "
            "per-status dict here invites four copies of one number")
        assert set(block["tiers"]) == set(self.SCHEDULES), (
            "the recapture tiers are not keyed by §601 schedule, so the "
            "per-schedule base and benefit amounts have nowhere to live")
        assert block["full_recapture"] == {"nyagi_over": None, "rate": None}, (
            "the top regime is not a recapture at all — above a very high "
            "NYAGI the whole taxable income is taxed at one rate with no "
            "schedule, and without its own key the compute falls back to the "
            "tiers and under-states it")

    def test_the_citation_is_a_range_not_one_subsection(self):
        """§601 carries (d) through (d-7), each opening "Notwithstanding the
        provisions of subsection (d), (d-1) …" with its own taxable-year
        window: (d-5) governs 2026, (d-6) governs 2027 onward. Naming one
        subsection in a year-parameterised toolkit dates the comment the
        moment the window rolls — and the first draft named (d-1), which had
        been superseded four times."""
        source = (REPO / "agents" / "lib" / "tax_law_fetcher.py").read_text()
        block = source[source.index('"NY": {'):source.index('"FL": {')]
        assert "(d-1)" in block and "(d-7)" in block, (
            "the recapture comment no longer states the SUBSECTION RANGE, so a "
            "reader takes whichever one it names as current")
        assert "(d-5)" in block, (
            "the comment no longer says which subsection governs which year — "
            "the whole point of naming a range")

    def test_the_itemized_reduction_keeps_four_mechanisms_apart(self):
        """§615(f) reduces TWICE, a flat plateau sits above those, and §615(g)
        REPLACES all of it with a charitable-only limit at very high NYAGI.
        They are mutually exclusive by band: a compute that applies the
        reduction and then the charitable limit double-limits."""
        block = create_state_template("NY")["itemized_reduction"]
        assert set(block["first_threshold"]) == set(self.STATUSES)
        assert block["second_threshold"] is None, (
            "the second reduction lost its own threshold — it applies above a "
            "single figure for every status and is not the first one again")
        assert "second_band" in block, (
            "the second worksheet divides by its OWN band. Reusing the first "
            "is an undeclared coupling: right today, silently wrong if either "
            "figure moves")
        assert "flat_threshold" in block and "flat_rate" in block, (
            "the flat plateau between the second reduction and the charitable "
            "regime has no key, so it is only recoverable as an arithmetic "
            "coincidence of two others")
        assert "charitable_only_threshold" in block, (
            "nothing says where §615(f) STOPS and §615(g) takes over, so the "
            "two can be applied together")

    def test_a_lapsed_charitable_tier_can_be_expressed_as_lapsed(self):
        """Omitting a lapsed tier reads as "not fetched" — the same confusion
        `applies: None` exists to prevent for the city layer."""
        block = create_state_template("NY")
        source = (REPO / "agents" / "lib" / "tax_law_fetcher.py").read_text()
        assert block["charitable_limit"]["tiers"] == []
        assert "first_year" in source and "last_year" in source, (
            "the charitable tiers carry no YEAR WINDOW, so a tier that has "
            "expired cannot be distinguished from one nobody fetched")

    def test_the_tax_table_is_a_method_with_its_own_row_widths(self):
        """The table and the schedule are different METHODS, selected on BOTH
        NYAGI and taxable income, and the table is the schedule at each row's
        MIDPOINT rounded to the dollar. The row width is NOT constant — the
        bottom of the table is narrower than the $50 it settles into — so one
        assumed width would be a guess at exactly the figure this pins. The
        first version of this block held the cutoff as a bare scalar and had
        nowhere to put the widths, and `compute_ny_tax` ignored it entirely."""
        block = create_state_template("NY")["tax_table"]
        assert block["max_taxable_income"] is None
        assert block["row_segments"] == [], (
            "the tax table has no place for its row widths, so a caller has to "
            "assume one — and it is wrong at the bottom of the table")
        # AA14: the table is not always built on the schedule's published
        # base, and only the rows show where. None is "not fetched", which
        # the engine notes; [] is a fetch that found no departure.
        assert block["table_bases"] is None
        assert create_state_template("NY")["nyc_tax"]["tax_table"][
            "table_bases"] is None

    def test_new_york_does_not_conform_to_federal(self):
        """This key read True until the module existed, and that is what makes
        a bracket estimate look like a return: NY applies its own IT-225
        modifications, and IT-196 itemizing runs on federal rules AS THEY STOOD
        BEFORE THE TCJA."""
        assert create_state_template("NY")["conforms_to_federal"] is False

    def test_the_absent_personal_exemption_is_declared_not_missing(self):
        """Tax Law §616 grants an exemption for each one allowed under IRC
        §151(c) — the DEPENDENT subsection. §151(b), the taxpayer and spouse,
        is not referenced. A declared zero says that was researched; an absent
        key says nobody looked, and the two must not read the same."""
        block = create_state_template("NY")
        assert block["personal_exemption"]["amount"] == 0
        assert block["dependent_exemption"]["amount"] is None, (
            "the dependent exemption was seeded from the statute — §616 states "
            "it and does not index it, but a statutory figure may still be "
            "amended, so it is CONFIRMED by fetch like every other one")

    def test_every_credit_has_somewhere_to_land(self):
        """`personal_exemption: 0` exists so an absent key cannot read as "not
        researched". The same argument applies to the credits, and the first
        draft gave them nowhere at all — six credits on the face of IT-201."""
        credits = create_state_template("NY")["credits"]
        for name in ("household", "empire_state_child",
                     "child_and_dependent_care", "earned_income_share",
                     "real_property_tax", "college_tuition"):
            assert name in credits, f"no key for the {name} credit"

    def test_the_pension_exclusion_is_per_spouse_with_an_age_gate(self):
        """A household-level figure cannot express it: each spouse has their
        own exclusion, neither can claim the unused part of the other's, and
        there is an age gate. It sits on the IT-201 FACE, not on IT-225, which
        is why deferring modifications to IT-225 does not cover it."""
        block = create_state_template("NY")["subtractions"]
        assert set(block["pension_annuity_exclusion"]) == {"amount",
                                                           "minimum_age"}

    def test_the_city_layer_distinguishes_absent_from_unfetched(self):
        """`applies: None` is the same distinction `type` draws for the state:
        "no city tax" and "not fetched" are different answers, and a False here
        would let an unfetched cache compute a New York City return as zero."""
        block = create_state_template("NY")
        assert block["nyc_tax"]["applies"] is None
        assert block["yonkers_tax"]["applies"] is None, (
            "Yonkers has the same parity with the state residency test that "
            "the City has — a module that models one and not the other ships "
            "a silent gap for a real population")

    def test_the_school_tax_credit_is_two_credits(self):
        """A fixed amount by filing status under an income ceiling, AND a rate
        reduction that is its own per-schedule bracket table. A scalar holds
        neither, and the first draft had a scalar."""
        block = create_state_template("NY")["nyc_tax"]["school_tax_credit"]
        assert set(block["fixed_amount"]) == set(self.STATUSES)
        assert set(block["rate_reduction"]) == set(self.SCHEDULES), (
            "the rate reduction is a bracket schedule, not a number")

    def test_yonkers_holds_the_exclusion_that_keeps_it_honest(self):
        """The nonresident earnings tax allows an EXCLUSION first. Omitting it
        OVER-states the tax and bills a filer below the no-file floor for a tax
        they do not owe — the cry-wolf direction, and the one that teaches a
        taxpayer to reason past the next gate."""
        block = create_state_template("NY")["yonkers_tax"]
        assert block["nonresident_exclusion"] == {"table": []}
        assert "resident_surcharge_rate" in block
        assert "nonresident_earnings_rate" in block

    def test_the_mctmt_rates_are_labelled_by_zone(self):
        """Split by GEOGRAPHY, not by income tier. An unlabelled rate list read
        positionally mis-assigns the two zones, which nearly doubles or halves
        the tax. The threshold is PER ZONE and it is a CLIFF — once a zone's
        earnings exceed it the WHOLE zone amount is taxed, not the excess — so
        a key named like an exemption invites subtracting it."""
        block = create_state_template("NY")["mctmt"]
        assert set(block) == {"zone_1", "zone_2",
                              "net_earnings_threshold_per_zone"}
        assert "New York" in block["zone_1"]["counties"]
        assert "Westchester" in block["zone_2"]["counties"]
        assert block["zone_1"]["rate"] is None
        assert block["zone_2"]["rate"] is None

    def test_the_safe_harbour_is_new_yorks_and_says_so(self):
        """Equal quarters — April, June, September, the following January —
        against CA's 30/40/0/30 with no September installment. The thresholds
        are keyed to NEW YORK AGI, and the de-minimis figure is NOT the federal
        one: without a key a compute reaches for the federal amount and
        wrongly clears a New York filer who owes."""
        block = create_state_template("NY")
        assert block["estimated_payment_schedule"] == "equal_quarters"
        harbor = block["estimated_tax_safe_harbor"]
        assert "high_income_nyagi_threshold" in harbor, (
            "the threshold no longer names NYAGI, and a consumer holding "
            "FEDERAL AGI misapplies it for anyone with IT-225 modifications")
        assert "high_income_nyagi_threshold_mfs" in harbor, (
            "MFS has its own threshold and it is not the general one")
        assert "farmer_fisherman_share" in harbor, (
            "a farmer or fisherman makes ONE January installment at a lower "
            "share; without a key they are told to make four at the standard "
            "one")
        assert "de_minimis" in harbor

    def test_the_payroll_items_are_year_aware_by_shape(self):
        """The CA scar: the SDI wage ceiling DISAPPEARED in TY2024, and a cap
        read as a constant mis-computed every later return. Both NY items
        carry their cap as a fetched field for the same reason."""
        block = create_state_template("NY")
        assert set(block["paid_family_leave"]) == {"rate", "wage_cap"}
        assert set(block["disability_benefits"]) == {"employee_rate",
                                                     "weekly_cap"}

    def test_an_unfetched_ny_block_is_not_fresh(self):
        """The whole point of a skeleton: it must not pass as law. Every null
        and every empty container has to reach the freshness walker, or a cache
        that has been `create_state_template`'d and never fetched would compute
        a return. The empty-LIST regimes are named explicitly because a walker
        that flags nulls and not empty containers would pass them."""
        import tempfile
        with tempfile.TemporaryDirectory() as workspace:
            data = create_empty_tax_law(2026)
            data["state"] = create_state_template("NY", 2026)
            save_tax_law(2026, data, workspace)
            report = check_freshness(2026, workspace)
            assert report["status"] == "INCOMPLETE", (
                f"an entirely unfetched NY block reported {report['status']}")
            flagged = " ".join(report.get("null_fields", []))
            for expected in ("brackets", "tax_table_benefit_recapture",
                             "itemized_reduction", "standard_deduction",
                             "charitable_limit", "mctmt", "credits",
                             "nyc_tax", "yonkers_tax"):
                assert expected in flagged, (
                    f"{expected} is unfetched and the freshness walker did not "
                    f"name it:\n{flagged}")


class TestTheNorthCarolinaBlock:
    """Z4 slice 2: `create_state_template("NC")`, fetched-law contract in
    docs/contributing/state-module-nc.md.

    Two shapes are new to this cache. The rate is a ONE-band schedule, year-
    gated by G.S. 105-153.7, so the year the rate page named travels with it.
    And the child deduction has THREE tables (G.S. 105-153.5(a1)) — MFJ/QSS,
    HOH, Single/MFS — each open at the top, which the walker must read as the
    table's shape and not as an unfetched bound."""

    NCDOR = "https://www.ncdor.gov/2025-d-401-individual-income-tax-instructions"

    def _state_nulls(self, tmp_path, block, year=2025):
        data = create_empty_tax_law(year)
        data["state"] = block
        save_tax_law(year, data, str(tmp_path))
        return [f for f in check_freshness(year, str(tmp_path))["null_fields"]
                if f.startswith("state")]

    @staticmethod
    def _fetched_leaves(node, prefix="state"):
        """Every None or empty-list leaf of the seed: what step 4 must fetch."""
        if isinstance(node, dict):
            return [leaf for k, v in node.items()
                    for leaf in TestTheNorthCarolinaBlock._fetched_leaves(
                        v, f"{prefix}.{k}")]
        if isinstance(node, list):
            return [prefix] if not node or any(
                v is None for row in node if isinstance(row, dict)
                for k, v in row.items() if k != "max") else []
        return [prefix] if node is None else []

    def test_no_figure_is_inlined(self):
        """AGENTS.md §2: every rate, amount and threshold is fetched — the
        statutory, unindexed ones included."""
        leaves = self._fetched_leaves(create_state_template("NC"))
        assert len(leaves) == 22, leaves
        nums = []

        def walk(node, path):
            if isinstance(node, dict):
                for k, v in node.items():
                    walk(v, f"{path}.{k}")
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    walk(v, f"{path}[{i}]")
            elif isinstance(node, (int, float)) and not isinstance(node, bool):
                nums.append((path, node))
        walk(create_state_template("NC"), "state")
        # The one band's floor is structural: every schedule starts at zero.
        assert nums == [("state.brackets[0].min", 0)], nums

    def test_an_unfetched_template_nags_every_fetched_field(self, tmp_path):
        nulls = self._state_nulls(tmp_path, create_state_template("NC"))
        flagged = " ".join(nulls)
        for leaf in self._fetched_leaves(create_state_template("NC")):
            name = leaf.replace("state.brackets", "state.brackets[0].rate")
            assert name in flagged, f"{name} unfetched and not flagged: {nulls}"
        # And nothing beyond the fetched fields: no shape complaint about the
        # template's own structure (the one-band seed, the open tops).
        assert not [f for f in nulls if "expected" in f or "must" in f], nulls

    def test_a_filled_block_passes_clean(self, tmp_path):
        assert self._state_nulls(tmp_path, _nc_filled(2025)) == []
        data = create_empty_tax_law(2025)
        data["state"] = _nc_filled(2025)
        assert validate_cache(data, 2025) == []

    def test_the_one_band_schedule_reads_the_same_for_every_status(self):
        """A LIST, so the one reader of `state.brackets` returns the band for
        all five statuses, and bracket math is rate times income."""
        from agents.lib.tax_computations import (compute_bracket_tax,
                                                 state_brackets_for_status)
        block = _nc_filled(2025)
        for status in ("single", "mfj", "mfs", "hoh", "qss"):
            assert state_brackets_for_status(block, status) == [
                {"rate": 0.0425, "min": 0, "max": None}], status
        # D-400 line 15: line 14 × 4.25% — $50,000 × 0.0425 = $2,125.00.
        bands = state_brackets_for_status(block, "single")
        assert compute_bracket_tax(50000, bands)[0] == 2125.00

    @pytest.mark.parametrize("bands, match", [
        ([{"rate": 0.0425, "min": 0, "max": 100000}], "max must be null"),
        ([{"rate": 4.25, "min": 0, "max": None}], r"rate must be in \(0, 1\]"),
        ([{"rate": 0.0425, "min": 0}], "rate, min and max"),
    ])
    def test_a_misread_band_is_refused(self, tmp_path, bands, match):
        _fresh_cache(tmp_path, 2025)
        _set(tmp_path, "state", create_state_template("NC"), source=self.NCDOR,
             year=2025)
        with pytest.raises(TaxLawSetError, match=match):
            _set(tmp_path, "state.brackets", bands, source=self.NCDOR, year=2025)

    def test_the_block_is_written_through_set_from_its_seed(self, tmp_path):
        """The documented ingest: paste the template, then each figure. The
        seed's null band must not make the paste itself a refusal."""
        _fresh_cache(tmp_path, 2025)
        _set(tmp_path, "state", create_state_template("NC"), source=self.NCDOR,
             year=2025)
        filled = _nc_filled(2025)
        for key in ("brackets", "standard_deduction",
                    "child_deduction", "itemized", "irc_conformity_date",
                    "estimated_tax"):
            _set(tmp_path, f"state.{key}", filled[key], source=self.NCDOR,
                 year=2025)
        stored = _read(tmp_path, 2025)
        assert stored["state"] == filled
        assert stored["_sources"]["state.NC"] == self.NCDOR
        state_nulls = [f for f in check_freshness(2025, str(tmp_path))["null_fields"]
                       if f.startswith("state") or "state.NC" in f]
        assert state_nulls == [], state_nulls

    def test_the_rate_must_be_the_filing_years(self, tmp_path):
        """G.S. 105-153.7(a): "In 2025 4.25%", "After 2025 3.99%". A TY2025
        rate carried into a TY2026 cache over-states by 0.26 points."""
        carried = _nc_filled(2025)
        nulls = self._state_nulls(tmp_path, carried, year=2026)
        assert any(f.startswith("state.rate_tax_year (2025) is not 2026")
                   for f in nulls), nulls
        _fresh_cache(tmp_path, 2026)
        _set(tmp_path, "state", create_state_template("NC"), source=self.NCDOR)
        assert _read(tmp_path, 2026)["state"]["rate_tax_year"] is None
        # Bias review: an attestation set apart from the rate could vouch for
        # a carried-over one, so it is never set on its own.
        for year in (2025, 2026):
            with pytest.raises(TaxLawSetError, match="stamped by writing"):
                _set(tmp_path, "state.rate_tax_year", year, source=self.NCDOR)
        _set(tmp_path, "state.brackets",
             [{"rate": 0.0399, "min": 0, "max": None}], source=self.NCDOR)
        assert _read(tmp_path, 2026)["state"]["rate_tax_year"] == 2026

    def test_the_conformity_date_is_a_date(self, tmp_path):
        _fresh_cache(tmp_path, 2025)
        _set(tmp_path, "state", create_state_template("NC"), source=self.NCDOR,
             year=2025)
        for bad in ("01/01/2023", 20230101, "2023-02-30", ""):
            with pytest.raises(TaxLawSetError, match="irc_conformity_date"):
                _set(tmp_path, "state.irc_conformity_date", bad,
                     source=self.NCDOR, year=2025)
        _set(tmp_path, "state.irc_conformity_date", "2023-01-01",
             source=self.NCDOR, year=2025)

    # --- the three-key child-deduction table ---------------------------------

    def test_the_child_table_has_three_keys_not_five(self):
        """MFJ/QSS, HOH, Single/MFS — G.S. 105-153.5(a1), D-401 p.13. An
        accessor reading `qss` or `mfs` must find nothing, so neither exists."""
        assert set(create_state_template("NC")["child_deduction"]) == {
            "mfj_qss", "hoh", "single_mfs"}

    @pytest.mark.parametrize("key", ["qss", "mfs", "mfj", "single"])
    def test_a_per_status_child_key_is_refused(self, tmp_path, key):
        _fresh_cache(tmp_path, 2025)
        _set(tmp_path, "state", create_state_template("NC"), source=self.NCDOR,
             year=2025)
        with pytest.raises(TaxLawSetError, match="not in the schema"):
            _set(tmp_path, f"state.child_deduction.{key}",
                 _nc_child_table((1, 2, 3, 4, 5, 6)), source=self.NCDOR,
                 year=2025)

    @pytest.mark.parametrize("key", ["mfj_qss", "hoh", "single_mfs"])
    def test_a_missing_child_table_is_flagged(self, tmp_path, key):
        """The walker sees only present keys; a cache that lost one table
        would otherwise read FRESH for every filer that table serves."""
        block = _nc_filled(2025)
        del block["child_deduction"][key]
        nulls = self._state_nulls(tmp_path, block)
        assert any(f.startswith(f"state.child_deduction.{key} (key absent")
                   for f in nulls), nulls

    def test_the_open_top_band_is_shape_not_a_gap(self, tmp_path):
        nulls = self._state_nulls(tmp_path, _nc_filled(2025))
        assert not [f for f in nulls if "agi_up_to" in f], nulls
        # ...but only the TOP band may be open: a null inside is unfetched.
        block = _nc_filled(2025)
        block["child_deduction"]["hoh"][2]["agi_up_to"] = None
        nulls = self._state_nulls(tmp_path, block)
        assert "state.child_deduction.hoh[2].agi_up_to" in nulls, nulls

    @pytest.mark.parametrize("break_it, match", [
        (lambda t: t[-1].update(agi_up_to=150000), "top band's agi_up_to must be null"),
        (lambda t: t[2].update(agi_up_to=t[1]["agi_up_to"]), "ascending"),
        (lambda t: t[3].update(per_child=2600), "rises with AGI"),
        (lambda t: t[0].update(per_child=-1), "cannot be negative"),
        (lambda t: t[0].update(per_child=float("nan")), "must be finite"),
        (lambda t: t[0].update(per_child=True), "must be a number"),
        (lambda t: t[0].pop("per_child"), r"exactly \{agi_up_to, per_child\}"),
        (lambda t: t[0].update(agi_over=0), r"exactly \{agi_up_to, per_child\}"),
        (lambda t: t.clear(), "at least two"),
    ])
    def test_a_misread_child_table_is_refused(self, tmp_path, break_it, match):
        _fresh_cache(tmp_path, 2025)
        _set(tmp_path, "state", create_state_template("NC"), source=self.NCDOR,
             year=2025)
        table = _nc_child_table((40000, 60000, 80000, 100000, 120000, 140000))
        break_it(table)
        with pytest.raises(TaxLawSetError, match=match):
            _set(tmp_path, "state.child_deduction.mfj_qss", table,
                 source=self.NCDOR, year=2025)

    def test_the_audit_holds_a_stored_child_table_to_the_same_rule(self, tmp_path):
        """A table written by hand around `set` meets the rule at freshness."""
        block = _nc_filled(2025)
        block["child_deduction"]["single_mfs"][-1]["agi_up_to"] = 80000
        nulls = self._state_nulls(tmp_path, block)
        assert any("single_mfs" in f and "must be null" in f for f in nulls), nulls

    # --- the fetch is wired --------------------------------------------------

    def test_tax_setup_step_4_fetches_every_nc_field(self):
        """Playbook step 1: one bullet per FETCHED field, mapped to its JSON
        path — the generic fallback fetches brackets and a standard deduction
        only, and every other field would then nag INCOMPLETE for ever."""
        fetch = (REPO / ".agents" / "skills" / "tax-setup" / "references"
                 / "tax-law-ny-nc.md").read_text()
        nc = fetch[fetch.index("**For NC"):]
        nc = nc[:nc.index("\n**Go back")]
        import re

        def named(path):
            return re.search(rf"(?<![\w.]){re.escape(path)}(?![\w.])", nc)
        for leaf in self._fetched_leaves(create_state_template("NC")):
            # Every leaf by its path, except the standard deduction, whose
            # bullet names the block and lists its five status keys.
            parent = leaf.rsplit(".", 1)[0]
            assert named(leaf) or (parent == "state.standard_deduction"
                                   and named(parent)), (
                f"{leaf} has no step-4 bullet")
        for needle in ("ncdor.gov", "ncleg.gov", "G.S. 105-153.7",
                       "state.rate_tax_year", "names the tax year"):
            assert needle in nc, needle


class TestTheNorthCarolinaChildTableIsWhole:
    """Bias review: a table read short — one band, or an open top that is not
    zero — kept a deduction G.S. 105-153.5(a1) phases out, and read FRESH."""

    @pytest.mark.parametrize("table", [
        [{"agi_up_to": None, "per_child": 3000}],
        [{"agi_up_to": 20000, "per_child": 3000},
         {"agi_up_to": None, "per_child": 2500}],
        [{"agi_up_to": 0, "per_child": 3000},
         {"agi_up_to": None, "per_child": 0}],
    ])
    def test_a_short_table_is_refused(self, table):
        from agents.lib.tax_law_fetcher import _check_nc_child_table
        with pytest.raises(TaxLawSetError):
            _check_nc_child_table("state.child_deduction.hoh", table)

    def test_a_whole_table_passes(self):
        from agents.lib.tax_law_fetcher import _check_nc_child_table
        _check_nc_child_table("state.child_deduction.hoh", [
            {"agi_up_to": 20000, "per_child": 3000},
            {"agi_up_to": None, "per_child": 0}])

    @pytest.mark.parametrize("key,status", [("single_mfs", "Single"),
                                           ("mfj_qss", "MFJ"), ("hoh", "HoH")])
    @pytest.mark.parametrize("field", ["agi_up_to", "per_child"])
    @pytest.mark.parametrize("shape", ["text", "list", "object"])
    def test_rejected_child_table_contents_stay_private(
            self, tmp_path, key, status, field, shape):
        from agents.lib.tax_computations import compute_nc_child_deduction

        sentinel = "SYNTHETIC_PRIVATE_CACHE_CONTENT"
        rejected = {"text": sentinel, "list": [sentinel],
                    "object": {"private": sentinel}}[shape]
        data = create_empty_tax_law(2025)
        data["state"] = _nc_filled(2025)
        data["state"]["child_deduction"][key][0][field] = rejected
        save_tax_law(2025, data, str(tmp_path))

        proc = subprocess.run(
            ["sh", str(REPO / "agents/lib/run.sh"), "-m",
             "agents.lib.tax_law_fetcher", "freshness", "2025", str(tmp_path)],
            cwd=REPO, capture_output=True, text=True)
        assert proc.returncode == 0  # INCOMPLETE prompts a refetch, not a stop.
        report = json.loads(proc.stdout)
        assert report["status"] == "INCOMPLETE"
        path = f"state.child_deduction.{key}[0].{field}"
        assert any(path in problem for problem in report["null_fields"])
        assert sentinel not in proc.stdout + proc.stderr
        assert sentinel not in json.dumps(validate_cache(data, 2025))
        with pytest.raises(ValueError) as error:
            compute_nc_child_deduction(status, 100000, 1, data["state"])
        assert path in str(error.value)
        assert sentinel not in str(error.value)

    def test_a_float_rate_year_names_the_problem(self):
        from agents.lib.tax_law_fetcher import _rate_year_problems
        assert "integer year" in _rate_year_problems(
            {"state": {"rate_tax_year": 2025.0}}, 2025)[0]


def test_conformity_rows_are_year_bound_source_pinned_and_partial_edits_invalidate(tmp_path):
    _fresh_cache(tmp_path)
    row = dict(tax_year=2026, employee_401k=True, traditional_ira=False, hsa=None)
    _set(tmp_path, 'retirement_conformity.CA', row, source='https://www.ftb.ca.gov/')
    law = _read(tmp_path)
    assert law['_sources']['retirement_conformity.CA'] == 'https://www.ftb.ca.gov/'
    assert 'retirement_conformity.CA' not in verify_source_pinning(law)['unpinned']
    _set(tmp_path, 'retirement_conformity.CA.employee_401k', False,
         source='https://www.ftb.ca.gov/')
    assert _read(tmp_path)['retirement_conformity']['CA']['tax_year'] is None
    assert any('retirement_conformity.CA.tax_year' in x
               for x in check_freshness(2026,str(tmp_path))['null_fields'])
    with pytest.raises(TaxLawSetError):
        _set(tmp_path, 'retirement_conformity.CA.tax_year', 2026)
    _set(tmp_path, 'retirement_conformity.CA', row, source='https://www.ftb.ca.gov/')
    assert _read(tmp_path)['retirement_conformity']['CA']['tax_year'] == 2026


@pytest.mark.parametrize('bad', [dict(tax_year=2025,employee_401k=True,traditional_ira=False,hsa=None),
    dict(tax_year=2026,employee_401k='true',traditional_ira=False,hsa=None),
    dict(tax_year=2026,employee_401k=1,traditional_ira=False,hsa=None)])
def test_invalid_conformity_row_refuses_without_writing(tmp_path,bad):
    _fresh_cache(tmp_path)
    before = _read(tmp_path)
    with pytest.raises(TaxLawSetError):
        _set(tmp_path,'retirement_conformity.CA',bad)
    assert _read(tmp_path) == before


class TestStateWriteAndExportConsistency:
    @pytest.mark.parametrize('legacy', ['lowercase', 'name_only'])
    def test_state_leaf_uses_the_same_canonical_schema_as_export(self, tmp_path, legacy):
        from agents.lib.secure_fs import secure_path
        from agents.lib.tax_law_export import audit_schema
        from agents.lib.tax_law_fetcher import state_schema
        secure_path(tmp_path)
        data = create_empty_tax_law(2026)
        data['state'] = create_state_template('CA', tax_year=2026)
        if legacy == 'lowercase':
            data['state']['code'] = 'ca'
        else:
            data['state'].pop('code')
        save_tax_law(2026, data, str(tmp_path))
        # Synthetic rate tests schema selection, not any filing-year figure.
        set_figure(2026, 'state.sdi_rate', .01, FTB, str(tmp_path))
        updated = load_tax_law(2026, str(tmp_path))
        assert audit_schema(updated, 2026)['state_seed'] == state_schema('CA', 2026)
        assert updated['state']['sdi_rate'] == .01

    def test_whole_state_refetch_removes_old_leaf_and_pin_provenance(self, tmp_path):
        from datetime import timedelta
        from agents.lib.secure_fs import secure_path
        secure_path(tmp_path)
        data = create_empty_tax_law(2026)
        data['state'] = create_state_template('FL', tax_year=2026)
        data['state']['sales_tax'] = {'state_rate': .05, 'county_surtax_rate': .01}
        save_tax_law(2026, data, str(tmp_path))
        now = datetime.now().replace(microsecond=0)
        data = load_tax_law(2026, str(tmp_path))
        data['_meta']['fetched'] = (now-timedelta(days=90)).isoformat()
        save_tax_law(2026, data, str(tmp_path), stamp_fetched=False)
        set_figure(2026, 'state.sales_tax.state_rate', .05, FTB, str(tmp_path), now=now-timedelta(days=90))
        set_figure(2026, 'state.sales_tax.county_surtax_rate', .01, FTB, str(tmp_path), now=now-timedelta(days=90))
        state = load_tax_law(2026, str(tmp_path))['state']
        set_figure(2026, 'state', state, FTB, str(tmp_path), now=now)
        updated = load_tax_law(2026, str(tmp_path))
        assert set(updated['_provenance']) == {'state.FL'}
        assert updated['_provenance']['state.FL']['retrieved'] == now.isoformat()
        fresh = check_freshness(2026, str(tmp_path))
        assert fresh['block_ages']['state.FL'] == 0
        assert fresh['block_ages']['state.FL.county_surtax_rate'] == 0

    def test_unresolved_legacy_state_uses_the_bare_expected_pin(self, tmp_path):
        from agents.lib.secure_fs import secure_path
        secure_path(tmp_path)
        data = create_empty_tax_law(2026)
        save_tax_law(2026, data, str(tmp_path))
        state = create_state_template('UNRESOLVED', tax_year=2026)
        state['brackets'] = [{'min': 0, 'max': None, 'rate': .05}]
        result = set_figure(2026, 'state', state, FTB, str(tmp_path))
        assert result['pin'] == 'state'
        updated = load_tax_law(2026, str(tmp_path))
        assert ('state', 'state') in _expected_pins(updated)
        assert 'state.state' not in updated['_sources']

@pytest.mark.parametrize("legacy", ["status", "flat"])
def test_writing_the_california_schedules_clears_a_legacy_table(tmp_path, legacy):
    # A table keyed by status kept its old keys beside x, y and z, so the
    # documented refresh left every California figure refused.
    from agents.lib.tax_computations import state_brackets_for_status
    _write_cache(tmp_path, 2026)
    path = tmp_path / "tax_law_2026.json"
    data = json.loads(path.read_text())
    schedules = data["state"]["brackets"]
    statuses = data["state"].pop("bracket_schedule_by_status")
    data["state"]["brackets"] = ({"single": schedules["x"], "mfj": schedules["y"]} if legacy == "status"
                                 else schedules["x"])
    path.write_text(json.dumps(data))
    for letter in "xyz":
        _set(tmp_path, f"state.brackets.{letter}", schedules[letter], source=FTB)
    for status, letter in statuses.items():
        _set(tmp_path, f"state.bracket_schedule_by_status.{status}", letter, source=FTB)
    state = _read(tmp_path)["state"]
    assert set(state["brackets"]) == {"x", "y", "z"}
    assert state_brackets_for_status(state, "MFJ") == schedules["y"]
    assert not [f for f in check_freshness(2026, str(tmp_path))["null_fields"] if f.startswith("state.bracket")]


def test_refreshing_the_status_map_one_status_at_a_time_clears_its_old_date(tmp_path):
    # The whole map's older entry outlived five newer ones, so the state
    # stayed STALE however often it was fetched again.
    _write_cache(tmp_path, 2026)
    statuses = _read(tmp_path)["state"]["bracket_schedule_by_status"]
    whole = "state.bracket_schedule_by_status"
    _set(tmp_path, whole, statuses, source=FTB, now=datetime(2026, 1, 1))
    for number, (status, letter) in enumerate(statuses.items(), 1):
        _set(tmp_path, f"{whole}.{status}", letter, source=FTB)
        assert (whole in _read(tmp_path)["_provenance"]) is (number < len(statuses))


def test_ca_flat_schedule_requires_refresh(tmp_path):
    _write_cache(tmp_path, 2025)
    path = tmp_path / "tax_law_2025.json"
    data = json.loads(path.read_text())
    data["state"]["brackets"] = data["state"]["brackets"]["x"]
    path.write_text(json.dumps(data))
    report = check_freshness(2025, str(tmp_path))
    assert report["status"] == "INCOMPLETE"
    assert any("refresh California schedules" in field for field in report["null_fields"])



_TREASURY = "https://fiscaldata.treasury.gov/datasets/treasury-reporting-rates-exchange/"
_FBAR_PATH = "federal.fbar_year_end_rates.EUR"
_FBAR_RATE = {"record_date": "2025-12-31", "units_per_usd": 2}


def test_fbar_maxima_need_their_own_year_end_rates(tmp_path):
    from agents.lib.tax_law_fetcher import fbar_values, validate_cache

    _fresh_cache(tmp_path, 2025)
    _set(tmp_path, "federal.fbar_threshold", 10000, year=2025)
    _set(tmp_path, "exchange_rates.EUR", 3, year=2025)
    raw = dict(tax_year=2025, inventory_confirmed=True, accounts=[
        dict(currency="EUR", maximum=18000), dict(currency="USD", maximum=1000)])
    with pytest.raises(ValueError, match="December 31"):
        fbar_values(raw, _read(tmp_path, 2025), 2025)
    _set(tmp_path, _FBAR_PATH, _FBAR_RATE, source=_TREASURY, year=2025)
    law = _read(tmp_path, 2025)
    assert not validate_cache(law, 2025)
    # Synthetic units per dollar. At two units/USD the sum is exactly 10k.
    # An extra 0.002 unit crosses the test before display rounding. Using
    # the annual average of three instead would miss the filing requirement.
    assert not fbar_values(raw, law, 2025)["required"]
    raw["accounts"][0]["maximum"] += .002
    report = fbar_values(raw, law, 2025)
    assert report["required"] and report["accounts"][0]["maximum_usd"] == 9000
    law["federal"]["fbar_year_end_rates"]["EUR"]["units_per_usd"] = 3
    with pytest.raises(ValueError, match="Treasury"):
        fbar_values(raw, law, 2025)


@pytest.mark.parametrize("change", [dict(record_date="2024-12-31"), dict(record_date="2025-09-30"),
                                    dict(units_per_usd=False), dict(units_per_usd=0),
                                    dict(units_per_usd=float("inf")), dict(units_per_usd=float("nan"))])
def test_fbar_rate_has_a_single_dated_source(tmp_path, change):
    _fresh_cache(tmp_path, 2025)
    with pytest.raises(TaxLawSetError):
        _set(tmp_path, _FBAR_PATH, _FBAR_RATE | change, source=_TREASURY, year=2025)
    with pytest.raises(TaxLawSetError):
        _set(tmp_path, _FBAR_PATH, _FBAR_RATE, source=IRS, year=2025)
    with pytest.raises(TaxLawSetError):
        _set(tmp_path, _FBAR_PATH, _FBAR_RATE, source=_TREASURY, year=2025, now=datetime(2025, 10, 1))


def _fbar_case(tmp_path, *accounts):
    from agents.lib.tax_law_fetcher import fbar_values

    _fresh_cache(tmp_path, 2025)
    _set(tmp_path, "federal.fbar_threshold", 10000, year=2025)
    _set(tmp_path, _FBAR_PATH, _FBAR_RATE, source=_TREASURY, year=2025)
    return fbar_values(dict(tax_year=2025, inventory_confirmed=True, accounts=list(accounts)),
                       _read(tmp_path, 2025), 2025)


def test_form_114_takes_each_maximum_rounded_up(tmp_path):
    # The instructions' own example: $15,265.25 is recorded as $15,266.
    report = _fbar_case(tmp_path, dict(currency="USD", maximum=15265.25), dict(currency="USD", maximum=700),
                        dict(currency="EUR", maximum=.002))
    assert [row["form_value_usd"] for row in report["accounts"]] == [15266, 700, 1]
    assert report["aggregate_usd"] == 15965.25


@pytest.mark.parametrize("accounts, required, partial", [
    ([], False, False),
    # Item 15a: an aggregate that cannot be determined may be over the threshold.
    ([dict(currency="JPY", maximum=None)], True, True),
    ([dict(currency="JPY", maximum=None), dict(currency="USD", maximum=5)], True, True),
    ([dict(currency="USD", maximum=5)], False, False)])
def test_fbar_decides_an_empty_or_unknown_inventory(tmp_path, accounts, required, partial):
    report = _fbar_case(tmp_path, *accounts)
    assert (report["required"], report["aggregate_is_partial"]) == (required, partial)
    assert [row.get("maximum_unknown", False) for row in report["accounts"]] == [
        account["maximum"] is None for account in accounts]


_OTHER_RATE = dict(record_date="2025-12-31", units_per_usd=4, source="Central bank, 2025-12-31", no_treasury_rate=True)


def test_fbar_takes_another_source_only_where_treasury_has_none(tmp_path):
    (row,) = _fbar_case(tmp_path, dict(currency="XYZ", maximum=10, other_rate=_OTHER_RATE))["accounts"]
    assert (row["maximum_usd"], row["form_value_usd"], row["rate_source"]) == (2.5, 3, _OTHER_RATE["source"])


@pytest.mark.parametrize("code, change", [
    ("EUR", {}), ("USD", {}), ("XYZ", dict(no_treasury_rate=1)), ("XYZ", dict(source=" ")), ("XYZ", dict(source=None)),
    ("XYZ", dict(units_per_usd=0)), ("XYZ", dict(units_per_usd=True)), ("XYZ", dict(units_per_usd=float("nan"))),
    ("XYZ", dict(note="x")), ("XYZ", dict(record_date="2024-12-31")), ("XYZ", dict(record_date=None))])
def test_an_unproven_other_rate_refuses(tmp_path, code, change):
    with pytest.raises(ValueError):
        _fbar_case(tmp_path, dict(currency=code, maximum=10, other_rate=_OTHER_RATE | change))


def test_fbar_cli_writes_only_a_private_workpaper(tmp_path):
    import subprocess
    from agents.lib.secure_fs import secure_path, write_secure

    _fresh_cache(tmp_path, 2025)
    _set(tmp_path, "federal.fbar_threshold", 10000, year=2025)
    _set(tmp_path, _FBAR_PATH, _FBAR_RATE, source=_TREASURY, year=2025)
    folder = tmp_path / "summaries"
    folder.mkdir()
    secure_path(folder)
    source = folder / "fbar-input.json"
    raw = dict(tax_year=2025, inventory_confirmed=True, accounts=[dict(currency="EUR", maximum=24680)])
    write_secure(source, json.dumps(raw))
    args = [sys.executable, "-m", "agents.lib.tax_law_fetcher", "fbar", "2025", str(tmp_path)]
    process = subprocess.run(args, capture_output=True, text=True)
    assert process.returncode == 0, process.stderr
    assert "24680" not in process.stdout and "12340" not in process.stdout
    output = folder / "fbar-values.json"
    assert json.loads(output.read_text())["aggregate_usd"] == 12340
    if sys.platform != "win32":
        assert not output.stat().st_mode & 0o077
    raw["inventory_confirmed"] = False
    write_secure(source, json.dumps(raw))
    assert subprocess.run(args, capture_output=True).returncode == 2
    assert not output.exists()  # an earlier run's values answer nothing now


def _fbar_command(tmp_path, command, result, year=2025):
    import subprocess
    from agents.lib.secure_fs import write_secure

    path = tmp_path / "result.json"
    write_secure(path, json.dumps(result))
    os.chmod(path, 0o644)
    code = subprocess.run([sys.executable, "-m", "agents.lib.tax_law_fetcher", command, str(year), str(tmp_path)],
                          capture_output=True).returncode
    if sys.platform != "win32":
        assert code == 2 and result["meta"]["tax_year"] != 2025 or not path.stat().st_mode & 0o077
    return code, json.loads(path.read_text())


def test_fbar_records_its_own_verdict(tmp_path):
    from agents.lib.secure_fs import secure_path, write_secure

    _fresh_cache(tmp_path, 2025)
    _set(tmp_path, "federal.fbar_threshold", 10000, year=2025)
    earlier = {"meta": {"tax_year": 2025}, "form_1040": {"line_11_agi": 5},
               "fbar_fincen_114": {"required": False, "computed_tax_year": 2025, "accounts": [{"x": 1}]}}
    # No inventory yet: whatever an earlier run decided is open again.
    for command, expected in (("fbar-open", 0), ("fbar", 2)):
        code, result = _fbar_command(tmp_path, command, earlier)
        assert code == expected and result["form_1040"] == {"line_11_agi": 5}
        assert result["fbar_fincen_114"] == {"required": "pending", "computed_tax_year": None, "accounts": [{"x": 1}]}
        assert result["interest_detail"]["fbar_required"] is None
    (tmp_path / "summaries").mkdir()
    secure_path(tmp_path / "summaries")
    for accounts, required in (([], False), ([dict(currency="USD", maximum=10000)], False),
                               ([dict(currency="USD", maximum=10000.01)], True)):
        write_secure(tmp_path / "summaries" / "fbar-input.json",
                     json.dumps(dict(tax_year=2025, inventory_confirmed=True, accounts=accounts)))
        code, result = _fbar_command(tmp_path, "fbar", {"meta": {"tax_year": 2025}})
        assert code == 0 and result["fbar_fincen_114"] == {"required": required, "computed_tax_year": 2025}
        assert result["interest_detail"] == {"foreign_accounts_yes": bool(accounts), "fbar_required": required}
        from agents.lib.yoy_diff import compute_section_changes
        assert not compute_section_changes({}, result)
    # A return with no year takes the year that was decided: the checklist reads
    # the verdict only beside a matching one, and asked for /tax-fbar forever.
    from agents.lib.filing_package import _fbar_state
    code, result = _fbar_command(tmp_path, "fbar", {"meta": {"tax_year": None}})
    assert code == 0 and result["meta"]["tax_year"] == 2025 and _fbar_state(result) == "required"
    # The wrong year typed on it leaves it without one: the builder reads the
    # return's year before the profile's, and the right year was refused after.
    for command in ("fbar", "fbar-open"):
        code, result = _fbar_command(tmp_path, command, {"meta": {"tax_year": None}}, year=2024)
        assert result["meta"]["tax_year"] is None
    write_secure(tmp_path / "taxpayer_profile.json", json.dumps({"tax_year": 2026}))
    unlabelled = {"meta": {"tax_year": None}}
    assert _fbar_command(tmp_path, "fbar", unlabelled) == (2, unlabelled)
    (tmp_path / "taxpayer_profile.json").unlink()
    # Another year's return is not this command's to change.
    other = {"meta": {"tax_year": 2024}, "fbar_fincen_114": {"required": False}}
    assert _fbar_command(tmp_path, "fbar", other) == (2, other)


def test_fbar_says_when_no_return_holds_the_decision(tmp_path, capsys):
    import agents.lib.tax_law_fetcher as tlf
    assert tlf._fbar_main(tmp_path, 2025, convert=False) == 0
    out = capsys.readouterr()
    assert "Nothing marked" in out.out and "recorded in no return" in out.err


def test_fbar_says_whether_a_refused_run_left_the_earlier_decision(tmp_path, capsys, monkeypatch):
    import agents.lib.tax_law_fetcher as tlf
    from agents.lib.secure_fs import write_secure
    from agents.lib.workspace import WorkspaceBusy

    earlier = {"meta": {"tax_year": 2025}, "fbar_fincen_114": {"required": False, "computed_tax_year": 2025}}
    write_secure(tmp_path / "result.json", json.dumps(earlier))

    def busy(*_):
        raise WorkspaceBusy("another command, tie_out, holds this workspace")

    monkeypatch.setattr(tlf, "hold_workspace", busy)
    assert tlf._fbar_main(tmp_path, 2025) == 2
    refused = capsys.readouterr().err
    assert "tie_out, holds" in refused and "NOT marked pending" in refused
    assert json.loads((tmp_path / "result.json").read_text()) == earlier
    # Marked first, then refused for want of an inventory: the decision is open.
    monkeypatch.setattr(tlf, "hold_workspace", lambda *_: None)
    assert tlf._fbar_main(tmp_path, 2025) == 2
    assert "NOT marked pending" not in capsys.readouterr().err
    assert json.loads((tmp_path / "result.json").read_text())["fbar_fincen_114"]["required"] == "pending"


def test_fbar_even_usd_only_requires_verified_threshold(tmp_path):
    from agents.lib.tax_law_fetcher import fbar_values

    _fresh_cache(tmp_path, 2025)
    raw = dict(tax_year=2025, inventory_confirmed=True, accounts=[dict(currency="USD", maximum=123)])
    with pytest.raises(ValueError, match="threshold"):
        fbar_values(raw, _read(tmp_path, 2025), 2025)
    _set(tmp_path, "federal.fbar_threshold", 120, year=2025)
    law = _read(tmp_path, 2025)
    assert fbar_values(raw, law, 2025)["required"]
    law["federal"]["fbar_threshold"] = 125
    with pytest.raises(ValueError, match="threshold"):
        fbar_values(raw, law, 2025)
