"""Tests for agents/lib/filing_package.py — assembly order + checklist (F1)."""
import copy
import dataclasses
import json
import subprocess
import sys
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agents.lib import capabilities, filing_package as FP, material_evidence, receipt  # noqa: E402
from agents.lib import parse_records, pdf_render, return_builder, tie_out  # noqa: E402
from evals.fixture import _document  # noqa: E402
from tests.filing_law import write_synthetic_filing_inputs, write_synthetic_filing_law  # noqa: E402


def _result(**sections):
    base = {
        "meta": {"limitations": ["State: California includes manual worksheets and capability gates."]},
        "form_1040": {"line_9_total_income": 100000},
    }
    base.update(sections)
    return base


def test_1040_always_first_no_sequence():
    order = FP.assembly_order(_result())
    assert order[0] == {"key": "form_1040", "title": "Form 1040",
                        "sequence": None}


def test_sequence_ordering_12_before_12a_before_19():
    r = _result(form_1116_ftc={"method": "form_1116", "credit": 300},
                form_8949={"rows": [1]},
                schedule_d={"line_16": 5000})
    keys = [e["key"] for e in FP.assembly_order(r)]
    assert keys == ["form_1040", "schedule_d", "form_8949", "form_1116_ftc"]


def test_simplified_foreign_tax_credit_goes_on_schedule_3_without_form_1116():
    result = _result(form_1116_ftc={"method": "simplified", "ftc_allowed": 250})
    result["form_1040"].update(schedule_3_line_1_foreign_tax_credit=250, line_20_schedule3_line8=250)
    assert [row["sequence"] for row in FP.assembly_order(result)] == [None, "03"]


@pytest.mark.parametrize("method", [None, "deduction", "not_claimed"])
def test_only_a_form_1116_year_attaches_form_1116(method):
    result = _result(form_1116_ftc={"method": method, "foreign_tax_paid_usd": 450})
    assert [row["sequence"] for row in FP.assembly_order(result)] == [None]
    result["form_1116_ftc"]["method"] = "form_1116"
    assert [row["sequence"] for row in FP.assembly_order(result)] == [None, "19"]


def _asset(year_end, maximum, owner="taxpayer"):
    """One reviewed Form 8938 inventory row (the engine's row shape)."""
    return {"owner": owner, "year_end_value_usd": year_end, "max_value_usd": maximum,
            "valuation_method": "periodic_statement", "source": "annual statement"}


_FATCA_LAW = {"federal": {"form_8938_thresholds": {
    "single_us": {"year_end": 50000, "any_time": 75000},
    "mfj_us": {"year_end": 100000, "any_time": 150000},
    "single_foreign": {"year_end": 200000, "any_time": 300000},
    "mfj_foreign": {"year_end": 400000, "any_time": 600000},
}}}


def _fatca(status="Single", **section):
    """A result whose Form 8938 section is counted under `status`."""
    section.setdefault("lives_abroad", False)
    result = _result(form_8938_fatca=section)
    result["meta"]["filing_status"] = status
    return result


def test_full_table_ordering_pins_every_sequence():
    """Review round: pin the WHOLE table so any single sequence typo fails.
    Every mapped section present at once -> exact expected order."""
    r = _result(**{k: {"x": 1} for k in FP._FEDERAL_SEQUENCE})
    r["form_1116_ftc"]["method"] = "form_1116"
    r["form_8938_fatca"] = {"required": True, "lives_abroad": False, "accounts": [_asset(120000, 120000)]}
    r["meta"]["filing_status"] = "MFJ"
    r["california_540"] = {"ca_total_tax": 1}
    r["schedule_ca_itemized"] = {"total": 1}
    seqs = [e["sequence"] for e in FP.assembly_order(r, tax_law=_FATCA_LAW)]
    # Derived rows in this fixture: 01 (Schedule 1, from schedule_c
    # presence) and 08 (Schedule B Part III, from the form_8938 foreign
    # signal). 02/03/17/47 correctly absent — their value gates are 0 here.
    assert seqs == [None, "01", "06", "07", "08", "09", "12", "12A",
                    "19", "32", "48", "50", "52", "55", "71", "73", "175",
                    "STATE", "STATE"]


def test_form_8938_threshold_analysis_keeps_schedule_b_without_adding_form_8938():
    r = _fatca(required=False, accounts=[_asset(40000, 50000)])
    order = FP.assembly_order(r, tax_law=_FATCA_LAW)
    assert any(e["sequence"] == "08" for e in order)
    assert all(e["key"] != "form_8938_fatca" for e in order)


_WITHOUT_A_MAXIMUM = {k: v for k, v in _asset(120000, 120000).items() if k != "max_value_usd"}


@pytest.mark.parametrize("section", [{"required": True}, {"required": True, "accounts": []},
                                      {"required": True, "accounts": [_WITHOUT_A_MAXIMUM]},
                                      {"required": True, "accounts": ["x"]}])
def test_required_form_8938_needs_complete_account_values(section):
    with pytest.raises(FP.FilingPackageError, match="Form 8938.*account"):
        FP.assembly_order(_fatca(**section), tax_law=_FATCA_LAW)


_OVER_THE_US_ROWS = [_asset(120000, 200000)]


@pytest.mark.parametrize("verdict", ["true", 1, None, "missing"])
def test_a_form_8938_verdict_must_be_recorded_as_a_boolean(verdict):
    # On main any of these listed the form by presence; reading them as "not
    # required" would drop a form the filer must file from the package.
    section = {"accounts": _OVER_THE_US_ROWS}
    if verdict != "missing":
        section["required"] = verdict
    with pytest.raises(FP.FilingPackageError, match=r"form_8938_fatca\.required as true or false"):
        FP.assembly_order(_fatca(**section), tax_law=_FATCA_LAW)


@pytest.mark.parametrize("section", [[{"year_end_value_usd": 500000, "max_value_usd": 700000}], True, "yes"])
def test_a_form_8938_section_that_is_not_an_object_is_refused(section):
    # Read as no section, a list of assets dropped the form and Schedule B's
    # foreign-account signal.
    result = _fatca()
    result["form_8938_fatca"] = section
    with pytest.raises(FP.FilingPackageError, match="form_8938_fatca must be an object"):
        FP.assembly_order(result)


@pytest.mark.parametrize("verdict", ["true", "True", "yes", 1, 0])
def test_a_text_verdict_beside_no_accounts_is_refused_not_read_as_absent(verdict):
    # With no accounts the section reads as empty, so before this check a
    # "true" dropped the form and printed the no-foreign-accounts line.
    with pytest.raises(FP.FilingPackageError, match=r"form_8938_fatca\.required as true or false"):
        FP.assembly_order(_fatca(required=verdict, accounts=[]))


@pytest.mark.parametrize("status,year_end,any_time,refused", [
    ("Single", 200000, 300000, False), ("Single", 200000.01, 200000.01, True), ("Single", 0, 300000.01, True),
    ("MFJ", 400000, 600000, False), ("MFJ", 400000.01, 400000.01, True), ("HoH", 200000, 300000, False),
])
def test_a_not_required_verdict_abroad_uses_the_foreign_row(status, year_end, any_time, refused):
    r = _fatca(status, lives_abroad=True, required=False, accounts=[_asset(year_end, any_time)])
    if refused:
        with pytest.raises(FP.FilingPackageError, match="exceed the applicable Form 8938 threshold"):
            FP.assembly_order(r, tax_law=_FATCA_LAW)
    else:
        assert all(e["key"] != "form_8938_fatca" for e in FP.assembly_order(r, tax_law=_FATCA_LAW))


@pytest.mark.parametrize("status", ["Single", "MFJ"])
def test_form_8938_domestic_verdict_uses_the_filing_cache(status):
    result = _fatca(status, required=False, accounts=[_asset(120000, 120000)])
    for render in (FP.assembly_order, FP.attachment_checklist, FP.render_markdown):
        with pytest.raises(FP.FilingPackageError, match="applicable Form 8938"):
            render(result, tax_law=_FATCA_LAW)
        render(result)  # a draft: 120,000 is under every abroad row
        # Synthetic boundary distinct from both the statutory and foreign rows.
        key = "mfj_us" if status == "MFJ" else "single_us"
        row = dict(year_end=120000, any_time=130000)
        law = {"federal": {"form_8938_thresholds": {key: row}}}
        render(result, tax_law=law)
        row["year_end"] = float("nan")
        with pytest.raises(FP.FilingPackageError, match="positive finite"):
            render(result, tax_law=law)


@pytest.mark.parametrize("change, law", [({}, None), ({}, {"federal": {}}), ({"lives_abroad": None}, _FATCA_LAW)])
def test_a_draft_renders_before_the_form_8938_screen_is_settled(change, law):
    # No cache, or an older result with no residence answer: receipt.verify
    # refuses the final package, and the draft still lists what is recorded.
    listed = _fatca("Single", required=True, accounts=[_asset(40000, 40000)])
    listed["form_8938_fatca"].update(change)
    assert any(e["key"] == "form_8938_fatca" for e in FP.assembly_order(listed, tax_law=law))
    quiet = _fatca("Single", required=False, accounts=[_asset(200000, 300000)])
    quiet["form_8938_fatca"].update(change)
    assert all(e["key"] != "form_8938_fatca" for e in FP.assembly_order(quiet, tax_law=law))
    quiet["form_8938_fatca"]["accounts"] = [_asset(200000.01, 300000)]
    with pytest.raises(FP.FilingPackageError, match="exceed every Form 8938 threshold"):
        FP.assembly_order(quiet, tax_law=law)


@pytest.mark.parametrize("status, residence, test, abroad, settled", [
    ("Single", False, None, False, True), ("Single", True, True, True, True), ("Single", True, False, False, True),
    ("Single", True, None, False, False), ("Single", True, False, True, False), ("Single", False, True, True, False),
    ("Single", False, None, True, False), ("Single", None, None, False, False),
    # Treas. Reg. §1.6038D-2(a)(4): one qualifying spouse is enough on a joint
    # return, and the profile's answer covers both, so Form 2555 is screened too.
    ("MFJ", True, True, True, True), ("MFJ", False, True, True, False),
    ("MFJ", False, True, False, False), ("MFJ", False, None, True, False),
    ("MFS", False, True, True, False)])
def test_the_form_8938_residence_agrees_with_the_profile(status, residence, test, abroad, settled):
    from agents.lib.tax_computations.federal.international import filing_8938_screen
    section = {"required": True, "lives_abroad": abroad, "accounts": [_asset(1, 1)]}
    profile = {"filing_status": status, "flags": {"lives_abroad": residence, "form_8938_abroad_test": test}}
    if settled:
        assert filing_8938_screen(section, status, _FATCA_LAW, profile)["lives_abroad"] is abroad
    else:
        with pytest.raises(ValueError, match="residence test"):
            filing_8938_screen(section, status, _FATCA_LAW, profile)


def test_form_8938_abroad_verdict_requires_profile_and_live_source(tmp_path):
    from agents.lib.tax_computations.federal.applicable_law import filing_issues
    from agents.lib.tax_law_fetcher import create_empty_tax_law, load_tax_law, save_tax_law, set_figure

    result = _fatca("MFJ", required=False, lives_abroad=True, accounts=[_asset(120000, 120000)])
    result["meta"]["tax_year"] = 2025
    profile = dict(filing_status="MFJ", tax_year=2025, flags=dict(lives_abroad=False))
    law = create_empty_tax_law(2025)

    def problems():
        return [msg for msg in filing_issues(result, profile, law) if "8938" in msg]

    assert any("residence" in msg for msg in problems())
    profile["flags"]["lives_abroad"] = True
    assert any("residence" in msg for msg in problems())
    profile["flags"]["form_8938_abroad_test"] = True
    assert any("source" in msg for msg in problems())
    save_tax_law(2025, law, str(tmp_path))
    for key, amount in _FATCA_LAW["federal"]["form_8938_thresholds"]["mfj_foreign"].items():
        set_figure(2025, "federal.form_8938_thresholds.mfj_foreign." + key, amount,
                   "https://www.irs.gov/instructions/i8938", str(tmp_path))
    law = load_tax_law(2025, str(tmp_path))
    assert not problems()


def test_a_not_required_verdict_still_validates_its_accounts():
    r = _fatca(required=False, accounts=[_asset(40000, "nan")])
    with pytest.raises(FP.FilingPackageError, match="account #1 max_value_usd must be finite"):
        FP.assembly_order(r, tax_law=_FATCA_LAW)


# --- AA134 step 2: the package reads the engine's two figures. Expected values
# are the §1.6038D-2(f) example (T.D. 9706): H and W jointly own $90,000, H
# separately $10,000 and W separately $1,000, each at that value all year.
_H_AND_W_FOR_H = [_asset(90000, 90000, "joint"), _asset(10000, 10000, "taxpayer"),
                  _asset(1000, 1000, "spouse")]


def _form_8938_lines(result):
    return [line for line in FP.attachment_checklist(result, tax_law=_FATCA_LAW) if "Form 8938" in line]


def test_a_required_form_8938_reaches_the_package_and_its_checklist():
    # Joint return: $101,000, the joint asset once, over $100,000; the single
    # form reports all three at their whole maximum values.
    r = _fatca("MFJ", required=True, accounts=_H_AND_W_FOR_H)
    rows = [e for e in FP.assembly_order(r, tax_law=_FATCA_LAW) if e["key"] == "form_8938_fatca"]
    assert [e["sequence"] for e in rows] == ["175"]
    [line] = _form_8938_lines(r)
    assert "accounts #1, #2, #3" in line and "$101,000.00 in all" in line
    assert "Not on this return" not in line
    assert "Form 8938" in FP.render_markdown(r, tax_law=_FATCA_LAW)


def test_a_separate_return_package_reports_the_whole_joint_asset():
    # H's separate return: half the joint asset counts ($55,000 > $50,000),
    # the whole of it is reported, $90,000 + $10,000; W's own $1,000 is hers.
    r = _fatca("MFS", required=True, accounts=_H_AND_W_FOR_H)
    assert any(e["key"] == "form_8938_fatca" for e in FP.assembly_order(r, tax_law=_FATCA_LAW))
    [line] = _form_8938_lines(r)
    assert "accounts #1, #2, each" in line and "$100,000.00 in all" in line
    assert "Not on this return: #3, the spouse's own" in line


def test_a_not_required_verdict_reads_the_separate_return_count():
    # A separate return abroad counts half of a $400,000 joint asset: $200,000
    # is not MORE than the $200,000 row, so "false" stands. The whole value
    # would have refused it. One cent more is over the row.
    joint = _fatca("MFS", lives_abroad=True, required=False, accounts=[_asset(400000, 400000, "joint")])
    assert all(e["key"] != "form_8938_fatca" for e in FP.assembly_order(joint, tax_law=_FATCA_LAW))
    assert _form_8938_lines(joint) == []
    over = _fatca("MFS", lives_abroad=True, required=False, accounts=[_asset(400000.02, 400000.02, "joint")])
    with pytest.raises(FP.FilingPackageError, match="exceed the applicable Form 8938 threshold"):
        FP.assembly_order(over, tax_law=_FATCA_LAW)


@pytest.mark.parametrize("status", [None, "", "Married", 2])
def test_form_8938_accounts_need_the_return_filing_status(status):
    # Whose asset counts, and how much of a joint one, depends on the status.
    r = _fatca(status, required=False, accounts=[_asset(40000, 50000)])
    with pytest.raises(FP.FilingPackageError, match="record meta.filing_status"):
        FP.assembly_order(r, tax_law=_FATCA_LAW)


def test_a_required_form_reporting_nothing_on_this_return_is_refused():
    # Every row is the spouse's own asset, which a separate return omits.
    r = _fatca("MFS", required=True, accounts=[_asset(90000, 90000, "spouse")])
    with pytest.raises(FP.FilingPackageError, match="Required Form 8938 needs its account records"):
        FP.assembly_order(r, tax_law=_FATCA_LAW)


def test_every_federal_sequence_has_digits():
    for _, (title, seq) in FP._FEDERAL_SEQUENCE.items():
        assert any(c.isdigit() for c in seq), (title, seq)
    with pytest.raises(FP.FilingPackageError):
        FP._seq_sort_key("STATE")


def test_derived_schedule_1_2_3(  ):
    """Review P1: Schedules 1/2/3 must appear when the 1040 fields encode
    them — a Schedule C return without Schedule 1/2/SE is unfilable."""
    r = _result(schedule_c={"line_31_net_profit": 50000, "se_tax": 7065})
    r["form_1040"]["line_8_schedule1_other"] = 50000
    r["form_1040"]["line_23_other_taxes"] = 7065
    r["form_1040"]["line_20_schedule3_line8"] = 300
    seqs = [e["sequence"] for e in FP.assembly_order(r)]
    assert ["01", "02", "03"] == [s for s in seqs if s in ("01", "02", "03")]
    assert "17" in seqs  # Schedule SE from se_tax > 0
    titles = "\n".join(e["title"] for e in FP.assembly_order(r))
    assert "Schedule SE" in titles


def test_derived_schedule_b_triggers():
    # >$1,500 interest
    r = _result()
    r["form_1040"]["line_2b_taxable_interest"] = 2000
    assert any(e["sequence"] == "08" for e in FP.assembly_order(r))
    # Part III via foreign signals even under $1,500
    r2 = _result(interest_detail={"foreign_accounts_yes": True,
                                  "total": 500})
    assert any(e["sequence"] == "08" for e in FP.assembly_order(r2))
    # Neither -> no Schedule B
    assert not any(e["sequence"] == "08"
                   for e in FP.assembly_order(_result()))


def test_derived_schedule_1a_gated_on_line_13b():
    """OBBBA Schedule 1-A appears (Attachment Seq. 1A, after Schedule 1)
    when line 13b > 0, and is absent otherwise — a taxpayer with tips/
    overtime/car-loan/senior deductions can't mail an incomplete package."""
    r = _result()
    assert not any(e["sequence"] == "1A" for e in FP.assembly_order(r))
    r["form_1040"]["line_13b_schedule_1a_deductions"] = 12000
    r["schedule_1a"] = {"tips": {"allowed": 12000}, "total": 12000}
    seqs = [e["sequence"] for e in FP.assembly_order(r)]
    assert "1A" in seqs
    # 1A sorts after 01 and before 02.
    r["form_1040"]["line_8_schedule1_other"] = 5000  # forces Schedule 1 (01)
    ordered = [e["sequence"] for e in FP.assembly_order(r)]
    assert ordered.index("01") < ordered.index("1A")


def test_schedule_1a_derived_row_keys_the_real_section():
    """Unlike the reconstructed schedules (key None), Schedule 1-A has a real
    result section — the assembly entry must carry key='schedule_1a' so the
    filing package renders the per-provision worksheet detail, not just a bare
    attachment line. With line 13b > 0 but the section missing/scaffold, the
    result is inconsistent and packaging HARD-STOPS (a bare row can't attach)."""
    # line 13b set, no schedule_1a section -> incomplete result -> hard error.
    r = _result()
    r["form_1040"]["line_13b_schedule_1a_deductions"] = 9000
    with pytest.raises(FP.FilingPackageError):
        FP.assembly_order(r)
    # A total-only section (no per-provision detail) is ALSO rejected — a bare
    # total can't populate the attached Schedule 1-A worksheet.
    r["schedule_1a"] = {"total": 9000}
    with pytest.raises(FP.FilingPackageError):
        FP.assembly_order(r)
    # Provision detail that does NOT reconcile to line 13b is rejected too — a
    # scaffold (allowed:0) or stale section can't support the packaged total.
    r["schedule_1a"] = {"tips": {"allowed": 5000}, "total": 5000}  # 5000 != 9000
    with pytest.raises(FP.FilingPackageError):
        FP.assembly_order(r)
    # Real schedule_1a section present -> keyed so the section renders.
    r["schedule_1a"] = {"tips": {"allowed": 9000}, "total": 9000}
    entry2 = next(e for e in FP.assembly_order(r) if e["sequence"] == "1A")
    assert entry2["key"] == "schedule_1a"
    # Other derived schedules stay key None (they have no result section).
    r["form_1040"]["line_8_schedule1_other"] = 5000
    sch1 = next(e for e in FP.assembly_order(r) if e["sequence"] == "01")
    assert sch1["key"] is None


def test_schedule_1a_car_loan_requires_vehicle_detail():
    """Codex round-14 P2: a nonzero car-loan deduction needs a Part IV vehicle
    row (VIN + interest_paid) to attach Schedule 1-A — a claim with no
    car_loan_detail hard-stops; a complete row packages."""
    r = _result()
    r["form_1040"]["line_13b_schedule_1a_deductions"] = 4000
    r["schedule_1a"] = {"car_loan": {"allowed": 4000}, "total": 4000}
    with pytest.raises(FP.FilingPackageError):
        FP.assembly_order(r)
    # A complete vehicle row lets it package.
    r["schedule_1a"]["car_loan_detail"] = [
        {"vin": "1FTFW1E50NKE00000", "interest_paid": 4200}]
    assert any(e["sequence"] == "1A" for e in FP.assembly_order(r))


def test_derived_schedule_8812_value_gated():
    r = _result()
    r["form_1040"]["line_19_ctc"] = 4000
    assert any(e["sequence"] == "47" for e in FP.assembly_order(r))
    r["form_1040"]["line_19_ctc"] = 0
    assert not any(e["sequence"] == "47" for e in FP.assembly_order(r))


def test_state_forms_after_all_federal_incl_schedule_ca():
    r = _result(california_540={"ca_total_tax": 8000},
                schedule_ca_itemized={"total_ca_itemized": 30000},
                form_8959_additional_medicare={"line_18": 450})
    entries = FP.assembly_order(r)
    assert [e["sequence"] for e in entries[-2:]] == ["STATE", "STATE"]
    assert "Schedule CA (540)" in entries[-1]["title"] \
        or "Schedule CA (540)" in entries[-2]["title"]


def test_scaffold_sections_never_generate_attachment_lines():
    r = _result(schedule_a={"_include_if": "itemizing", "total_itemized": 0},
                form_6251={"amt": 0, "amti": 0})
    keys = [e["key"] for e in FP.assembly_order(r)]
    assert keys == ["form_1040"]


def test_missing_1040_or_compute_evidence_hard_errors():
    with pytest.raises(FP.FilingPackageError):
        FP.assembly_order({"meta": {"limitations": ["x"]},
                           "schedule_d": {"line_16": 1}})
    # Parse-stage-only result (income lines filled, no compute marker):
    with pytest.raises(FP.FilingPackageError):
        FP.assembly_order({"form_1040": {"line_9_total_income": 100000},
                           "meta": {"limitations": []}})


def test_field_num_strictness():
    r = _result()
    r["form_1040"]["line_37_amount_owed"] = float("nan")
    with pytest.raises(FP.FilingPackageError):
        FP.attachment_checklist(r)
    r["form_1040"]["line_37_amount_owed"] = "1200"
    with pytest.raises(FP.FilingPackageError):
        FP.attachment_checklist(r)


def test_checklist_signature_and_w2_always_present():
    lines = "\n".join(FP.attachment_checklist(_result()))
    assert "Sign and date" in lines
    assert "W-2, Copy B" in lines
    assert "ONLY when it shows federal income tax withheld" in lines


def test_balance_checklist_refuses_unreviewed_extension_and_excess_credit():
    balance_row = {"kind": "balance_due", "date": "2026-04-15", "amount": 400}
    result = _result(form_2210={"payment_table": [balance_row], "balance_due_paid": 400})
    form = result["form_1040"]
    form.update(line_37_amount_owed=700, line_31_schedule3_part2=1000)
    with pytest.raises(FP.FilingPackageError, match="Record form_1040.schedule_3_line_10"):
        FP.attachment_checklist(result)
    form["schedule_3_line_10_extension_payment"] = 1000
    with pytest.raises(FP.FilingPackageError, match="not_extension_payment_confirmed"):
        FP.attachment_checklist(result)
    balance_row["not_extension_payment_confirmed"] = True
    checklist = FP.attachment_checklist(result)
    assert any("$300.00 of Form 1040 line 37 remains" in line for line in checklist)
    assert any("include Form 1040-V" in line for line in checklist)
    form["line_37_amount_owed"] = 400
    assert all("include Form 1040-V" not in line for line in FP.attachment_checklist(result))
    form["line_37_amount_owed"] = 399.99
    with pytest.raises(FP.FilingPackageError, match="exceed Form 1040 line 37"):
        FP.attachment_checklist(result)
    form["line_37_amount_owed"] = 700
    result["form_2210"]["balance_due_paid"] = 300
    with pytest.raises(FP.FilingPackageError, match="disagree with the reviewed payment table"):
        FP.attachment_checklist(result)
    result["form_2210"]["balance_due_paid"] = 400
    form["line_31_schedule3_part2"] = 800
    with pytest.raises(FP.FilingPackageError, match="exceed Form 1040 line 31"):
        FP.attachment_checklist(result)
    form["line_31_schedule3_part2"] = 1000
    form["schedule_3_line_10_extension_payment"] = None
    with pytest.raises(FP.FilingPackageError, match="schedule_3_line_10_extension_payment, 0 when"):
        FP.attachment_checklist(result)


def test_checklist_conditional_branches():
    r = _result(form_8949={"rows": [1]},
                california_540={"ca_total_tax": 8000,
                                "ca_withholding_box17": 5000},
                form_8606={"basis_remaining": 500},
                fbar_fincen_114={"accounts": [{"max": 1}], "required": True})
    r["form_1040"]["line_37_amount_owed"] = 1200
    lines = "\n".join(FP.attachment_checklist(r))
    assert "NO 8949 and NO attachment at all" in lines  # 1a/8a exception
    assert "United \nStates Treasury" in lines or "United" in lines
    assert "do NOT staple" in lines
    assert "1040-ES" in lines and "/tax-project" in lines
    assert "OWN envelope to the FTB" in lines
    assert "other than A or B" in lines
    assert "Franchise Tax" in lines  # CA balance-due payment mechanics
    assert "PER INDIVIDUAL" in lines  # 8606
    assert "BSA e-filing" in lines


def test_checklist_refund_direct_deposit():
    r = _result()
    r["form_1040"]["line_35a_refund"] = 900
    lines = "\n".join(FP.attachment_checklist(r))
    assert "35b-35d" in lines and "CP53E" in lines
    assert "1040-V" not in lines


def test_the_template_leaves_the_fbar_decision_open():
    template = json.loads((Path(FP.__file__).parents[1] / "templates" / "result_template.json").read_text())
    assert template["fbar_fincen_114"]["required"] is None
    assert FP._fbar_state(template) is None


def test_fbar_three_way_gating():
    """Review P1: absence of the fbar section is NOT an all-clear."""
    # Section present -> files-separately line.
    r1 = _result(fbar_fincen_114={"accounts": [{"max": 1}], "required": True})
    assert "NOT part of this package" in "\n".join(FP.attachment_checklist(r1))
    # Foreign signals but no section -> PENDING warning, never all-clear.
    r2 = _result(interest_detail={"fbar_required": True, "total": 100})
    lines2 = "\n".join(FP.attachment_checklist(r2))
    assert "PENDING" in lines2 and "/tax-fbar" in lines2
    assert "No foreign-account signals" not in lines2
    # /tax-fbar's yes alone, with no account rows and no flag beside the interest.
    r3 = _result(fbar_fincen_114={"required": True})
    lines3 = "\n".join(FP.attachment_checklist(r3))
    assert "NOT part of this package" in lines3 and "No foreign-account signals" not in lines3
    assert any(item["sequence"] == "08" for item in FP.assembly_order(r3))
    # A false may be an older template's own, so it says nothing either way.
    r5 = _result(fbar_fincen_114={"required": False}, interest_detail={"fbar_required": False})
    assert "No foreign-account signals" in "\n".join(FP.attachment_checklist(r5))
    assert not any(item["sequence"] == "08" for item in FP.assembly_order(r5))
    # An open decision is pending, not a no: beside a foreign account, beside
    # rows, or as /tax-fbar leaves it when the conversion fails.
    for sections in ({"fbar_fincen_114": {"required": None}, "interest_detail": {"foreign_accounts_yes": True}},
                     {"fbar_fincen_114": {"required": None, "accounts": [{"max": 1}]}},
                     {"fbar_fincen_114": {"required": "pending"}},
                     {"fbar_fincen_114": {"required": False}, "interest_detail": {"fbar_required": True}}):
        assert "PENDING" in "\n".join(FP.attachment_checklist(_result(**sections))), sections
        assert any(item["sequence"] == "08" for item in FP.assembly_order(_result(**sections)))
    # A computed no beside the accounts it was computed for, and the false an
    # older template shipped, or another year's, beside the same accounts.
    for year, shown in ((2025, "computed that none is required"), (None, "PENDING"), (2024, "PENDING")):
        r6 = _result(fbar_fincen_114={"required": False, "computed_tax_year": year},
                     interest_detail={"foreign_accounts_yes": True})
        r6["meta"] = {**r6.get("meta", {}), "tax_year": 2025}
        assert shown in "\n".join(FP.attachment_checklist(r6))


def test_an_empty_fbar_inventory_beside_form_8938_rows_is_no_all_clear():
    """The two inventories disagree. Form 8938 also takes assets that are no
    account, so this asks and does not hold the decision open."""
    result = _fatca(required=True, accounts=[_asset(120000, 120000)])
    result.update(fbar_fincen_114={"required": False, "computed_tax_year": 2025},
                  interest_detail={"foreign_accounts_yes": False})
    result["meta"]["tax_year"] = 2025
    lines = "\n".join(FP.attachment_checklist(result))
    assert "inventory is EMPTY" in lines and "No foreign-account signals" not in lines
    result["form_8938_fatca"] = {"required": False, "accounts": []}
    lines = "\n".join(FP.attachment_checklist(result))
    assert "inventory is EMPTY" not in lines and "No foreign-account signals" in lines


@pytest.mark.parametrize("fbar, yes, part_iii, shown", [
    # Schedule B line 7a asks for the account, whatever its value; a required
    # FBAR means there is one.
    (True, False, True, True), ("pending", True, True, "pending"), (False, True, True, False),
    (None, False, False, None), (None, None, None, None),
    # Nobody has answered yet, whatever the template ships.
    ("pending", False, None, "pending")])
def test_schedule_b_part_iii_agrees_with_the_fbar(fbar, yes, part_iii, shown):
    result = _result(fbar_fincen_114={"required": fbar, "computed_tax_year": 2025},
                     interest_detail={"foreign_accounts_yes": yes})
    result["form_1040"]["line_2b_taxable_interest"] = 2000
    result["meta"] = {**result.get("meta", {}), "tax_year": 2025}
    (entry,) = (item for item in FP.assembly_order(result) if item["sequence"] == "08")
    data = FP._derived_page_values(entry, result, 2025)
    for name in ("fbar_fincen_114", "form_8938_fatca"):
        rows = dict(result, **{name: dict(result.get(name) or {}, accounts=[{"max": 1}])})
        assert FP._derived_page_values(entry, rows, 2025)["part_iii_foreign_accounts"] is True
    assert (data["part_iii_foreign_accounts"], data["fbar_required"]) == (part_iii, shown)
    # A figure with no account row beside an old false, and an old yes beside
    # the converter's own empty inventory.
    old = _result(fbar_fincen_114={"required": False, "aggregate_max_usd": 25000})
    assert "PENDING" in "\n".join(FP.attachment_checklist(old))
    empty = {**result, "fbar_fincen_114": {"required": False, "computed_tax_year": 2025, "accounts": [{"max": 1}]},
             "interest_detail": {"foreign_accounts_yes": False, "fbar_required": True}}
    assert FP._derived_page_values(entry, empty, 2025)["part_iii_foreign_accounts"] is False
    assert "No foreign-account signals" in "\n".join(FP.attachment_checklist(empty))
    # Truly no signals -> neutral wording, no categorical negative.
    lines3 = "\n".join(FP.attachment_checklist(_result()))
    assert "No foreign-account signals" in lines3
    assert "nothing files outside" not in lines3


def test_render_markdown_carries_not_efile_banner():
    md = FP.render_markdown(_result(schedule_d={"line_16": 1}))
    assert "NOT an e-file artifact" in md
    assert "Form 8879" in md
    assert "| 1 | Form 1040 | — |" in md
    assert "- [ ]" in md


FIX_REPO = Path(__file__).resolve().parent.parent


def _prepare_export(tmp_path):
    write_synthetic_filing_law(tmp_path)
    write_synthetic_filing_inputs(tmp_path)


def _package(tmp_path, *flags):
    p = tmp_path / "result.json"
    if not p.exists():
        p.write_text(json.dumps(_result(schedule_d={"line_16": 5000})))
    return subprocess.run(
        [sys.executable, "-m", "agents.lib.filing_package",
         "--result", str(p), "--workspace", str(tmp_path), *flags],
        capture_output=True, text=True, cwd=FIX_REPO)


def _package_pdf_pages(path):
    import pdfplumber

    with pdfplumber.open(path) as pdf:
        return [page.extract_text() or "" for page in pdf.pages], pdf.metadata


def _pdf_workspace(tmp_path):
    (tmp_path / "parse_ledger.json").write_text('{"records": []}')
    (tmp_path / "result.json").write_text(json.dumps(_result(
        meta={"tax_year": 2025, "filing_status": "MFJ", "limitations": ["Synthetic limitation."]},
        form_1040={"line_11_agi": 100000, "line_9_total_income": 100000,
                   "line_13b_schedule_1a_deductions": 0, "note": "Synthetic supporting detail."},
        schedule_d={"part_i_short_term": {"line_1c_1099b_box_c": 250}},
    ), indent=2))
    _prepare_export(tmp_path)
    for gate in receipt.REQUIRED_GATES:
        receipt.record(tmp_path, gate, receipt.PASS)
    return tmp_path / "Tax_Return_2025_Filing_Package.pdf"


def test_pdf_writes_the_checked_return_and_orders_form_1040_lines(tmp_path):
    path = _pdf_workspace(tmp_path)
    out = _package(tmp_path, "--pdf")
    assert out.returncode == 0, out.stderr
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o777 == 0o600
    pages, metadata = _package_pdf_pages(path)
    digest = sha256((tmp_path / "result.json").read_bytes()).hexdigest()
    assert metadata["Keywords"] == f"result.json sha256 {digest}; validated"
    assert metadata["Author"] == metadata["Creator"] == "tax-prep-skills"
    assert "NOT an e-file artifact" in pages[0]
    assert "Synthetic limitation." in pages[0]
    assert "Attachment checklist" in pages[0] and "Sign and date Form 1040" in pages[0]
    assert pages[1].startswith("Part 2. Form workpapers\nForm 1040")
    assert pages[1].index("Line 9") < pages[1].index("Line 11") < pages[1].index("Supporting detail")
    assert "Line 13b" not in pages[1]
    schedule_d_labels = " ".join(pages[2].replace("$250.00", "").split())
    assert "internal name — place per the Schedule D instructions" in schedule_d_labels
    assert "Line 1c" not in pages[2]


def test_pdf_can_write_to_a_custom_workspace_path_and_repeat_identically(tmp_path):
    default_path = _pdf_workspace(tmp_path)
    custom_path = tmp_path / "custom.pdf"
    first = _package(tmp_path, "--pdf", "--out", custom_path.name)
    assert first.returncode == 0, first.stderr
    second = _package(tmp_path, "--pdf")
    assert second.returncode == 0, second.stderr
    assert default_path.read_bytes() == custom_path.read_bytes()


@pytest.mark.parametrize("output", ["../outside.pdf", "result.json"])
def test_pdf_rejects_unsafe_output_paths(tmp_path, output):
    _pdf_workspace(tmp_path)
    result = (tmp_path / "result.json").read_bytes()
    out = _package(tmp_path, "--pdf", "--out", output)
    assert out.returncode == 1
    assert (tmp_path / "result.json").read_bytes() == result
    assert not list(tmp_path.glob("*.pdf"))
    assert not (tmp_path.parent / "outside.pdf").exists()


@pytest.mark.parametrize("stale", [True, False])
def test_pdf_refuses_stale_receipt_and_marks_explicit_drafts(tmp_path, stale):
    path = _pdf_workspace(tmp_path)
    if stale:
        p = tmp_path / "result.json"
        result = json.loads(p.read_bytes())
        result["form_1040"]["line_9_total_income"] += 0.01
        p.write_text(json.dumps(result))
        final = _package(tmp_path, "--pdf")
        assert final.returncode == 2 and "REFUSED" in final.stderr
        assert not path.exists()
    draft = _package(tmp_path, "--pdf", "--draft")
    assert draft.returncode == 0, draft.stderr
    pages, metadata = _package_pdf_pages(path)
    assert "NOT VALIDATED" in pages[0]
    digest = sha256((tmp_path / "result.json").read_bytes()).hexdigest()
    assert metadata["Keywords"] == f"result.json sha256 {digest}; draft"


def test_pdf_refuses_nonfinite_supporting_figures_in_a_draft(tmp_path):
    path = _pdf_workspace(tmp_path)
    result = json.loads((tmp_path / "result.json").read_bytes())
    result["form_1040"]["unrelated_workpaper_amount"] = float("nan")
    (tmp_path / "result.json").write_text(json.dumps(result))
    out = _package(tmp_path, "--pdf", "--draft")
    assert out.returncode == 1 and "not a finite number" in out.stderr
    assert not path.exists()


def test_pdf_state_labels_and_nested_numbering(tmp_path):
    result = _result(
        california_540={"ca_total_tax": 800, "line_64": 800, "schedule_p": {"line_22": 0}},
        new_york_it201={
            "line_46_total_state_tax": 4200,
            "line_58_total_city_and_yonkers": 160,
            "yonkers": {"line_56_yonkers_nonresident_earnings_tax": 160, "note": "City note."},
            "refundable_credits_and_payments": {"line_72_state_withholding": 120},
        },
    )
    path = tmp_path / "package.pdf"
    FP.render_pdf(result, path, checked=receipt.VerifyReport(True, []), result_sha256="a" * 64)
    pages, _ = _package_pdf_pages(path)
    ca_page = next(page for page in pages if page.startswith("California Form 540"))
    ny_page = next(page for page in pages if page.startswith("New York Form IT-201"))
    assert "California Form 540 instructions for line placement" in ca_page
    assert "Line 64" not in ca_page and "Line 22" not in ca_page
    assert "Ca total tax" in ca_page and "$800.00" in ca_page
    assert ny_page.index("Line 56") < ny_page.index("Line 58") < ny_page.index("Line 72")
    assert ny_page.index("Line 72") < ny_page.index("Supporting detail") < ny_page.index("City note")


def test_pdf_derived_schedule_rows_and_year_caveats(tmp_path):
    form = {"line_9_total_income": 50000, "line_13a_qbi_deduction": 600,
            "line_8_schedule1_other": 3000, "line_10_adjustments": 215,
            "line_17_schedule2_part1": 400, "line_23_other_taxes": 430, "line_20_schedule3_line8": 100,
            "schedule_3_line_11_excess_ss": 250, "line_31_schedule3_part2": 250,
            "line_2b_taxable_interest": 2000, "line_3b_ordinary_dividends": 500, "line_28_refundable_actc": 135}
    result = _result(
        meta={"tax_year": 2024, "limitations": ["Synthetic limitation."]},
        form_1040=form, schedule_c={"line_31_net": 3000, "se_tax": 430},
        form_6251={"amt": 400}, form_8863={"nonrefundable_credit_schedule3_line3": 100},
        interest_detail={"items": [{"payer": "Example Bank", "amount": 2000}]},
        dividend_detail={"items": [{"payer": "Example Fund", "ordinary_dividends": 500}]},
    )
    path = tmp_path / "package.pdf"
    FP.render_pdf(result, path, checked=receipt.VerifyReport(True, []), result_sha256="a" * 64)
    pages, _ = _package_pdf_pages(path)
    forms = {page.splitlines()[0]: page for page in pages}
    main_form = next(page for page in pages if "Line 9 — total income" in page)
    assert "Line 13 — qbi deduction" in main_form and "Line 13a" not in main_form
    assert "Line 3 — schedule c profit or loss" in forms[FP._SCHEDULE_1]
    assert "Line 2 — alternative minimum tax $400.00" in forms["Schedule 2 (Additional Taxes)"]
    assert "Line 3 — education credits $100.00" in forms["Schedule 3 (Additional Credits and Payments)"]
    assert "Line 11 — excess social security withholding $250.00" in forms["Schedule 3 (Additional Credits and Payments)"]
    schedule_b = next(page for title, page in forms.items() if title.startswith("Schedule B "))
    assert "Example Bank" in schedule_b and "Example Fund" in schedule_b
    assert "Line 12 — self employment tax $430.00" in forms["Schedule SE (Self-Employment Tax)"]
    assert "Line 27 — additional child tax credit" in forms["Schedule 8812 (Credits for Qualifying Children)"]


def test_pdf_shows_new_deduction_labels_and_charitable_detail(tmp_path):
    result = _result(
        meta={"tax_year": 2026, "limitations": ["Synthetic limitation."]},
        form_1040={
            "line_9_total_income": 50000, "line_13c_charitable_non_itemizer": 150,
            "line_13b_schedule_1a_deductions": 200, "line_13a_qbi_deduction": 350,
        },
        charitable_non_itemizer={"eligible_cash_contributions": 150},
        schedule_1a={"overtime": {"allowed": 200}},
    )
    path = tmp_path / "package.pdf"
    FP.render_pdf(result, path, checked=receipt.VerifyReport(True, []), result_sha256="a" * 64)
    pages, _ = _package_pdf_pages(path)
    page = pages[1]
    # The 2026 form moved the gifts to 12f and put Schedule 1-A ahead of the business deduction.
    assert (page.index("Line 12f — charitable") < page.index("Line 13a — schedule 1a")
            < page.index("Line 13b — qbi"))
    assert "Line 13c" not in page
    assert "Eligible cash contributions $150.00" in page


@pytest.mark.parametrize("year,numbers", [
    (2025, ["7a", "11a", "12e", "13a", "13b", "24", "27a", "33"]),
    (2026, ["7a", "11a", "12e", "12f", "13a", "13b", "24a", "27a", "33"]),
])
def test_both_pdfs_print_the_lines_of_that_years_form(year, numbers):
    form = {"line_7_capital_gain": 1, "line_11_agi": 2, "line_12_standard_deduction": 3, "line_13a_qbi_deduction": 4,
            "line_13b_schedule_1a_deductions": 5, "line_13c_charitable_non_itemizer": 6 if year == 2026 else 0,
            "line_24_total_tax": 7, "line_27_eic": 8, "line_33_total_payments": 9}
    package, detail = FP._form_rows(form, "form_1040", year)
    summary = pdf_render._rows(pdf_render.printed_lines(form, "form_1040", year), section="form_1040")
    printed = [label.split(" — ")[0].removeprefix("Line ") for label, _ in package]
    assert printed == numbers and not detail
    assert [row for row in summary if row[1] != "$0.00"] == package
    assert dict(package)[f"Line {'13b' if year == 2026 else '13a'} — qbi deduction"] == "$4.00"
    # An itemized amount must not be called the standard deduction.
    assert dict(package)["Line 12e — standard or itemized deduction"] == "$3.00"
    assert pdf_render.printed_lines(form, "form_1040", 2024) == form


@pytest.mark.parametrize("care, other", [(600, 0), (0, 50), (600, 50), (0, 0)])
def test_a_credit_with_a_form_of_its_own_is_named(care, other):
    """Schedule 3 lines 2 and 4 to 7 say "Attach Form": the package listed Schedule 3 and never named Form 2441."""
    result = {"form_1040": {"line_20_schedule3_line8": care + other, "schedule_3_line_2_child_care_credit": care,
                            "schedule_3_lines_4_to_7_other_credits": other}}
    lines = FP._paper_checklists(result)[0]
    for amount, words in ((care, "Form 2441 for child"), (other, "Form 8880")):
        named = [line for line in lines if words in line]
        assert len(named) == bool(amount) and all(f"${amount:,.2f}" in line for line in named)
    # Benefits that paid for all the care leave no credit, and still need the form.
    assert any("Form 2441 when box 10" in line for line in lines)
    # The sum of several lines must not stand as the amount of one line.
    rows, detail = FP._form_rows({"credits_of_lines_4_to_7": other}, "form_1040", 2025)
    assert not rows and [value for _, value in detail] == [f"${other:,.2f}"]


def test_the_2026_form_8959_puts_the_railroad_part_first():
    section = {"line_7_additional_tax": 70, "line_8_se_income": 80, "line_9_threshold": 90, "line_10_medicare_wages": 100,
               "line_11_remaining_threshold": 110, "line_12_taxable_se_income": 120, "line_13_se_additional_tax": 130,
               "line_17_rrta_additional_tax": 170, "line_18_total_additional_tax": 370, "line_22_additional_withholding": 220}
    printed, detail = FP._form_rows(section, "form_8959_additional_medicare", 2026)
    assert [(label.split(" — ")[0], value) for label, value in printed] == [
        ("Line 7", "$70.00"), ("Line 11", "$170.00"), ("Line 12", "$240.00"), ("Line 13", "$80.00"), ("Line 14", "$90.00"), ("Line 15", "$100.00"),
        ("Line 16", "$110.00"), ("Line 17", "$120.00"), ("Line 18", "$130.00"), ("Line 22", "$220.00")]
    # Line 12 is the tax without self-employment, 370 - 130. No 2026 line holds the sum.
    assert not detail
    wages_only = {"line_7_additional_tax": 70, "line_18_total_additional_tax": 70}
    assert [value for _, value in FP._form_rows(wages_only, "form_8959_additional_medicare", 2026)[0]] == ["$70.00", "$70.00"]
    pfic = {"line_11_regular_agi": 1, "line_24_regular_total_tax": 2, "line_24_addon": 3, "line_24_with_addon": 4}
    assert [label.split(" — ")[0] for label, _ in FP._form_rows(pfic, "form_8621_pfic", 2026)[0]] == [
        "Line 11a", "Line 24a", "Line 24a", "Line 24a"]
    assert dict(FP._form_rows(section, "form_8959_additional_medicare", 2025)[0])["Line 18 — total additional tax"] == "$370.00"


@pytest.mark.parametrize("year,form,flags,stopped", [
    (2026, {"line_28_refundable_actc": 500}, {}, True), (2026, {"line_29_refundable_aotc": 500}, {}, True),
    (2026, {"line_27_eic": 500}, {}, True), (2026, {}, {"has_adoption_expenses": True}, True),
    (2025, {"line_28_refundable_actc": 500}, {"has_adoption_expenses": True}, False),
    (2026, {"line_19_ctc": 500, "line_28_refundable_actc": 0}, {"has_adoption_expenses": False}, False)])
def test_a_2026_refundable_credit_stops_the_final_package(year, form, flags, stopped):
    """Schedule 3-A lowers these credits and nothing here computes it: the refund can read too high."""
    from agents.lib.tax_computations.federal.applicable_law import filing_issues
    result = _result(meta={"tax_year": year, "filing_status": "MFJ"}, form_1040=form)
    issues = filing_issues(result, {"tax_year": year, "flags": flags}, {"tax_year": year})
    assert any("Schedule 3-A" in issue for issue in issues) is stopped
    # /tax-compute reads the tie-out, and quotes the refund before any package exists.
    report = tie_out.evaluate([], result, [], profile_flags=flags)
    assert any("Schedule 3-A" in note for note in report.advisories) is stopped


def test_pdf_transfer_mapping_has_one_row_per_assembly_entry(tmp_path, monkeypatch):
    result = _result(
        schedule_c={"line_31_net": 1200},
        form_6251={"amt": 90},
        california_540={"ca_total_tax": 800},
    )
    order = FP.assembly_order(result)
    order.append({"key": "future_federal_form", "title": "New federal form", "sequence": "999"})
    monkeypatch.setattr(FP, "assembly_order", lambda *args, **kwargs: order)
    rows = FP._transfer_rows(order)
    assert [title for title, _ in rows] == [entry["title"] for entry in order]
    assert rows[-1] == ("New federal form", "Enter per the form's instructions.")
    assert ("California Form 540", "California return / Resident income tax") in rows

    path = tmp_path / "package.pdf"
    FP.render_pdf(result, path, checked=receipt.VerifyReport(True, []), result_sha256="a" * 64)
    pages, _ = _package_pdf_pages(path)
    _, transfer, sign_and_file = pages[-3:]
    assert transfer.startswith("Part 3. Transfer mapping")
    assert "Typical software section" in transfer
    assert transfer.count("Form 1040") == 1
    assert "New federal form Enter per the form's instructions." in transfer
    assert "California return / Resident income tax" in transfer
    for vendor in ("TurboTax", "FreeTaxUSA", "H&R Block", "TaxAct"):
        assert vendor.lower() not in transfer.lower()
    assert sign_and_file.startswith("Part 4. Sign and file")


@pytest.mark.parametrize("sections", [
    {},
    {"interest_detail": {"foreign_accounts_yes": True}},
    {"fbar_fincen_114": {"accounts": [{"max": 1}]}},
])
def test_pdf_sign_and_file_reuses_checklist_sentences_verbatim(tmp_path, sections):
    result = _result(california_540={"ca_total_tax": 800}, **sections)
    checklist = FP.attachment_checklist(result)
    separate_envelope = next(item for item in checklist if "OWN envelope" in item)
    assert "California Form 540" in separate_envelope
    fbar = checklist[-1]
    assert "FBAR" in fbar
    path = tmp_path / "package.pdf"
    FP.render_pdf(result, path, checked=receipt.VerifyReport(True, []), result_sha256="a" * 64)
    pages, _ = _package_pdf_pages(path)
    last_page = " ".join(pages[-1].split())
    for line in (checklist[0], separate_envelope, fbar):
        assert line in last_page
    assert "assemble the federal attachments in the sequence shown in Part 1" in last_page
    assert "Confirm the current IRS mailing address on irs.gov" in last_page
    assert "whether you are enclosing a payment" in last_page
    assert "IRS Free File" in last_page and "Use Part 3" in last_page


def test_cli_json_and_markdown(tmp_path):
    """`--draft`, because V8 refuses an unvalidated package: this workspace has
    no receipt, so the shape assertions run on the draft the escape hatch
    produces."""
    out = _package(tmp_path, "--json", "--draft")
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert data["assembly_order"][0]["key"] == "form_1040"
    assert any("Sign and date" in x for x in data["attachment_checklist"])
    assert data["validated"] is False
    out2 = _package(tmp_path, "--draft")
    assert "Filing package" in out2.stdout
    assert out2.stdout.startswith("# NOT VALIDATED — DRAFT ONLY")


def test_the_package_is_refused_when_the_gates_did_not_run(tmp_path):
    """V8: a filing package assembled on gates that never ran, or that ran
    against other inputs, does not describe the return it is packaging. The
    refusal names which gate and prints nothing on stdout — a caller piping
    this into a file gets an empty file, not half a package."""
    out = _package(tmp_path)
    assert out.returncode == 2
    assert out.stdout == ""
    assert "REFUSED" in out.stderr and "validation_receipt.json" in out.stderr
    assert "--draft" in out.stderr


def test_a_valid_receipt_assembles_with_no_banner(tmp_path):
    from agents.lib import receipt
    (tmp_path / "taxpayer_profile.json").write_text("{}")
    (tmp_path / "parse_ledger.json").write_text('{"records": []}')
    (tmp_path / "result.json").write_text(json.dumps(_result(schedule_d={"line_16": 5000})))
    _prepare_export(tmp_path)
    for gate in receipt.REQUIRED_GATES:
        receipt.record(tmp_path, gate, receipt.PASS)
    out = _package(tmp_path)
    assert out.returncode == 0, out.stderr
    assert out.stdout.startswith("# Filing package") or "Filing package" in out.stdout
    assert "NOT VALIDATED" not in out.stdout


def test_untouched_standard_deduction_is_an_open_item_even_with_passing_arithmetic(tmp_path):
    path = tmp_path / "result.json"
    path.write_text(json.dumps(_result(form_1040={"line_9_total_income": 100000,
                                                "line_12_standard_deduction": 0})), encoding="utf-8")
    law = write_synthetic_filing_law(tmp_path)

    def certify():
        for gate in receipt.REQUIRED_GATES:
            receipt.record(tmp_path, gate, receipt.PASS)

    certify()
    denied = _package(tmp_path)
    assert denied.returncode == 2
    assert "Open material item: Form 1040 line 12 deduction election." in denied.stderr
    draft = _package(tmp_path, "--draft")
    assert draft.returncode == 0 and "Form 1040 line 12 deduction election" in draft.stdout

    def record_basic_deduction():
        record = _material_cli(tmp_path, "--id", "input.deduction_election", "--label", "Deduction election",
                               "--outcome", "computed", "--deduction-method", "standard",
                               "--input", "result.json", "--input", "taxpayer_profile.json",
                               "--input", "tax_law_2025.json")
        assert record.returncode == 0, record.stderr
        certify()

    record_basic_deduction()
    assert "Line 12 must equal the covered-year basic standard deduction" in _package(tmp_path).stderr
    result = json.loads(path.read_text(encoding="utf-8"))
    result["form_1040"]["line_12_standard_deduction"] = law["federal"]["filing_statuses"]["mfj"]["standard_deduction"]
    path.write_text(json.dumps(result), encoding="utf-8")
    record_basic_deduction()
    assert _package(tmp_path).returncode == 0


def test_reviewed_zero_credit_clears_export_until_its_manual_worksheet_changes(tmp_path):
    flags = {"has_education_expenses": True}
    profile = {"tax_year": 2025, "filing_status": "MFJ", "flags": flags}
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(profile), encoding="utf-8")
    path = tmp_path / "result.json"
    path.write_text(json.dumps(_result(form_1040={"line_9_total_income": 100000,
                                                "line_12_standard_deduction": 30000,
                                                "line_20_schedule3_line8": 0})), encoding="utf-8")
    write_synthetic_filing_law(tmp_path)
    common_sources = ["result.json", "taxpayer_profile.json", "tax_law_2025.json"]
    material_evidence.record(tmp_path, "input.deduction_election", "Deduction election", "computed",
                             common_sources, deduction_method="standard")
    for gate in receipt.REQUIRED_GATES:
        receipt.record(tmp_path, gate, receipt.PASS)
    denied = _package(tmp_path)
    assert denied.returncode == 2 and "nonrefundable credit worksheets" in denied.stderr

    worksheet = tmp_path / "synthetic-education-worksheet.json"
    worksheet.write_text('{"eligible_paid_expenses": 0, "reason": "All expenses covered by grants"}', encoding="utf-8")
    material_evidence.record(tmp_path, "input.nonrefundable_credits", "Education credit", "reviewed",
                             common_sources + [worksheet.name])
    receipt.record(tmp_path, "tie_out", receipt.PASS)
    assert _package(tmp_path).returncode == 0

    worksheet.write_text('{"eligible_paid_expenses": 1000}', encoding="utf-8")
    receipt.record(tmp_path, "tie_out", receipt.PASS)
    changed = _package(tmp_path)
    assert changed.returncode == 2 and "nonrefundable credit worksheets. A source changed" in changed.stderr


def test_applicable_amt_and_child_credit_law_block_final_even_with_passing_gates(tmp_path):
    result = _result(form_1040={"line_9_total_income": 100000},
                     form_6251={"iso_bargain_element": 8000})
    result_path = tmp_path / "result.json"
    profile_path = tmp_path / "taxpayer_profile.json"
    result_path.write_text(json.dumps(result), encoding="utf-8")
    profile_path.write_text(json.dumps({"tax_year": 2025, "filing_status": "MFJ",
                                        "dependents": [{"relationship": "child"}]}), encoding="utf-8")
    law = write_synthetic_filing_law(tmp_path)
    law_path = tmp_path / "tax_law_2025.json"

    def recertify():
        write_synthetic_filing_inputs(tmp_path)
        for gate in receipt.REQUIRED_GATES:
            receipt.record(tmp_path, gate, receipt.PASS)

    recertify()
    blocked = _package(tmp_path)
    assert blocked.returncode == 2 and blocked.stdout == ""
    assert "federal.amt.exemption.mfj" in blocked.stderr
    assert "federal.child_tax_credit.refundable_limit" in blocked.stderr
    draft = _package(tmp_path, "--draft")
    assert draft.returncode == 0 and "federal.amt.exemption.mfj" in draft.stdout

    law["federal"].update(amt={"exemption": {"mfj": 140000},
                              "phaseout_start": {"mfj": 1000000}, "rate_28_breakpoint": 240000},
                          child_tax_credit={"amount_per_child": 2000, "phase_out_start": {"mfj": 390000},
                                            "refundable_limit": 1500})
    law_path.write_text(json.dumps(law), encoding="utf-8")
    recertify()
    assert "_sources.federal.amt" in _package(tmp_path).stderr

    law = write_synthetic_filing_law(tmp_path)
    assert "tax_law_2025.json changed" in _package(tmp_path).stderr
    recertify()
    assert _package(tmp_path).returncode == 0

    law["_provenance"]["federal.amt"]["applies_to"] = 2024
    law_path.write_text(json.dumps(law), encoding="utf-8")
    recertify()
    assert "covered year and retrieval date in _provenance.federal.amt" in _package(tmp_path).stderr

    verified = write_synthetic_filing_law(tmp_path)
    verified["federal"]["amt"]["exemption"]["mfj"] += 1000
    law_path.write_text(json.dumps(verified), encoding="utf-8")
    recertify()
    assert "federal.amt.exemption.mfj: record the exact verified figure" in _package(tmp_path).stderr

    from agents.lib.tax_law_fetcher import set_figure
    set_figure(2025, "federal.amt.exemption.mfj", 140000, "https://www.irs.gov/filing", str(tmp_path))
    recertify()
    assert _package(tmp_path).returncode == 0


def test_a_leaf_keeps_its_own_provenance_but_cannot_verify_its_sibling(tmp_path):
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(_result()), encoding="utf-8")
    law = write_synthetic_filing_law(tmp_path)
    result = json.loads(result_path.read_text(encoding="utf-8"))
    now = datetime.now()
    entry = law["_provenance"]["federal.filing_statuses"]
    law["_provenance"]["federal.filing_statuses.mfj.brackets"] = dict(entry)
    law["federal"]["filing_statuses"]["mfj"]["standard_deduction"] += 1000  # edited after `set`
    issues = filing_issues(result, {}, law, now=now)
    assert issues == ["federal.filing_statuses.mfj.standard_deduction: record the exact verified figure "
                      "with tax_law_fetcher.py set."]


def test_a_figure_from_a_draft_form_keeps_the_return_a_draft(tmp_path):
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(_result()), encoding="utf-8")
    law, now = write_synthetic_filing_law(tmp_path), datetime.now()
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert filing_issues(result, {}, law, now=now) == []
    entry = law["_provenance"]["federal.filing_statuses"]
    law["_provenance"]["federal.filing_statuses"] = entry | {"source": "https://www.irs.gov/pub/irs-dft/f1040--dft.pdf"}
    issues = filing_issues(result, {}, law, now=now)
    assert issues and all("the source is an IRS draft" in issue for issue in issues)


def test_a_retrieval_date_is_not_a_freshness_window(tmp_path):
    """The stamp says when `set` ran. A 14-day window on it was cleared by
    re-running `set` on an unchanged value, with no fetch at all."""
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(_result()), encoding="utf-8")
    law = write_synthetic_filing_law(tmp_path)
    result = json.loads(result_path.read_text(encoding="utf-8"))
    now = datetime.now()
    for entry in law["_provenance"].values():
        entry["retrieved"] = (now - timedelta(days=45)).isoformat()
    assert filing_issues(result, {}, law, now=now) == []
    law["_provenance"]["federal.filing_statuses"]["retrieved"] = (now + timedelta(days=2)).isoformat()
    assert any("in the future" in issue for issue in filing_issues(result, {}, law, now=now))


@pytest.mark.parametrize(("form_1040", "block"), [
    ({"line_2b_taxable_interest": 70000}, "federal.niit"),
    ({"line_1a_wages": 400000}, "federal.additional_medicare_tax"),
])
def test_law_a_return_uses_is_required_from_its_inputs(tmp_path, form_1040, block):
    """Keyed on its output line, a missing NIIT or Additional Medicare figure
    produced no line, so nothing required it and the tax was left out."""
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(_result(form_1040=form_1040)), encoding="utf-8")
    law = write_synthetic_filing_law(tmp_path)
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert filing_issues(result, {}, law) == []
    law["federal"][block.split(".")[1]] = None
    assert any(issue.startswith(block) and "missing" in issue for issue in filing_issues(result, {}, law))


def test_every_return_needs_the_tax_table_ceiling_and_the_rows_below_it(tmp_path):
    """AA121: the ceiling decides between the Tax Table and the Tax Computation
    Worksheet, so every package needs it; the rows only where line 15 less the
    qualified dividends and net capital gain is under it."""
    from agents.lib.tax_computations.federal.applicable_law import filing_issues
    from tests.filing_law import TY2025_TAX_TABLE, pin_synthetic_law

    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(_result(form_1040={"line_15_taxable_income": 150000})), encoding="utf-8")
    law = write_synthetic_filing_law(tmp_path)
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert filing_issues(result, {}, law) == []
    missing = "federal.tax_table.{}: required covered-year figure is missing."
    del law["federal"]["tax_table"]
    assert missing.format("max_taxable_income") in filing_issues(result, {}, pin_synthetic_law(law))
    law["federal"]["tax_table"] = {"max_taxable_income": 100000, "row_segments": [], "pinned_rows": []}
    assert missing.format("worksheet_min_income") in filing_issues(result, {}, pin_synthetic_law(law))
    law["federal"]["tax_table"]["worksheet_min_income"] = 100000
    assert filing_issues(result, {}, pin_synthetic_law(law)) == []
    result["form_1040"]["line_15_taxable_income"] = 30000
    assert {missing.format("row_segments"), missing.format("pinned_rows")} <= set(filing_issues(result, {}, law))
    law["federal"]["tax_table"] = dict(TY2025_TAX_TABLE, pinned_rows=[{"at_least": 0, "less_than": 5}])
    assert ("federal.tax_table.pinned_rows: the applicable figure is invalid for this return."
            in filing_issues(result, {}, pin_synthetic_law(law)))


def test_a_cache_built_by_create_and_set_passes_for_a_schedule_c_return(tmp_path):
    """The seeded SE factor and rates were required with provenance nothing can
    give them, so every Schedule C cache built the documented way was blocked."""
    from agents.lib.tax_computations.federal.applicable_law import filing_issues
    from agents.lib.tax_law_fetcher import create_empty_tax_law

    seed = create_empty_tax_law(2025)["federal"]
    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(_result(form_1040={"line_1a_wages": 50000})), encoding="utf-8")
    law = write_synthetic_filing_law(tmp_path)
    law["federal"]["se_tax"] = seed["se_tax"]
    law["federal"]["social_security"] = dict(seed["social_security"], wage_base=176100)
    for block in ("se_tax", "social_security", "niit", "additional_medicare_tax"):
        law["_sources"].pop(f"federal.{block}", None)
        law["_provenance"].pop(f"federal.{block}", None)
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["schedule_se"] = {"schedule_2_line_4_se_tax": 100}
    issues = filing_issues(result, {}, law)
    assert issues == ["federal.social_security.wage_base: pin an authoritative source at _sources.federal.social_security."]


def test_empty_exchange_rates_only_blocks_a_return_using_currency_conversion(tmp_path):
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(_result()), encoding="utf-8")
    law = write_synthetic_filing_law(tmp_path)
    law["exchange_rates"] = {}
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert filing_issues(result, {}, law) == []
    assert filing_issues(result, {"foreign_currencies": ["EUR"]}, law) == [
        "exchange_rates.EUR: required covered-year figure is missing."]


def test_state_regime_uses_the_filing_state(tmp_path):
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    result_path = tmp_path / "result.json"
    result_path.write_text(json.dumps(_result()), encoding="utf-8")
    law = write_synthetic_filing_law(tmp_path)
    result = json.loads(result_path.read_text(encoding="utf-8"))
    profile = {"address": {"state": "FL"}}
    assert filing_issues(result, profile, law) == ["The cache needs the covered-year state law for FL."]
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(profile), encoding="utf-8")
    assert filing_issues(result, profile, write_synthetic_filing_law(tmp_path)) == []


def _material_cli(tmp_path, *args):
    return subprocess.run(
        [sys.executable, "-m", "agents.lib.material_evidence", "--workspace", str(tmp_path), *args],
        capture_output=True, text=True, cwd=FIX_REPO)


@pytest.mark.parametrize("outcome", ["computed", "reviewed", "not_applicable"])
def test_material_outcome_controls_export_and_reopens_on_source_change(tmp_path, outcome):
    (tmp_path / "result.json").write_text(json.dumps(_result(schedule_d={"line_16": 5000})))
    _prepare_export(tmp_path)
    source = tmp_path / "reviewed-worksheet.json"
    source.write_text("{}")
    args = ("--id", "estimated-payments", "--label", "Form 1040 estimated payments")
    recorded = _material_cli(tmp_path, *args, "--outcome", "open")
    assert recorded.returncode == 0, recorded.stderr
    material_evidence.record(tmp_path, "source-field", "W-2 Box 12", "open", [])
    for gate in receipt.REQUIRED_GATES:
        receipt.record(tmp_path, gate, receipt.PASS)

    final = _package(tmp_path)
    assert final.returncode == 2 and final.stdout == ""
    assert "Open material item: Form 1040 estimated payments" in final.stderr
    draft = _package(tmp_path, "--draft")
    assert draft.returncode == 0, draft.stderr
    assert "NOT VALIDATED" in draft.stdout
    assert "Open material item: Form 1040 estimated payments" in draft.stdout
    assert "Open material item: W-2 Box 12" in draft.stdout

    recorded = _material_cli(tmp_path, *args, "--outcome", outcome, "--input", source.name)
    assert recorded.returncode == 0, recorded.stderr
    material_evidence.record(tmp_path, "source-field", "W-2 Box 12", "reviewed", [source.name])
    assert "material_evidence.json changed" in _package(tmp_path).stderr
    receipt.record(tmp_path, "tie_out", receipt.PASS)
    assert _package(tmp_path).returncode == 0

    source.write_text('{"revised": true}')
    receipt.record(tmp_path, "tie_out", receipt.PASS)
    stale = _package(tmp_path)
    assert stale.returncode == 2
    assert "Form 1040 estimated payments. A source changed or is missing." in stale.stderr


def test_acknowledged_form_8962_stays_open_while_a_manual_worksheet_is_advisory(tmp_path):
    flags = dict.fromkeys(capabilities._REQUIRED_GATE_FLAGS, False)
    flags.update(has_marketplace_insurance=True, may_qualify_for_eic=True)
    profile = {"tax_year": 2025, "address": {"state": "FL"}, "filing_status": "MFJ", "flags": flags,
               "acknowledged_limitations": ["marketplace_insurance"]}
    profile_path = tmp_path / "taxpayer_profile.json"
    profile_path.write_text(json.dumps(profile))
    (tmp_path / "result.json").write_text(json.dumps(_result(schedule_d={"line_16": 5000})))
    write_synthetic_filing_law(tmp_path)

    def run_gates():
        write_synthetic_filing_inputs(tmp_path)
        gate = subprocess.run([sys.executable, "-m", "agents.lib.capabilities",
                               "--workspace", str(tmp_path)], capture_output=True, text=True,
                              cwd=FIX_REPO)
        assert gate.returncode == 0, gate.stderr
        assert "MANUAL WORKSHEET" in gate.stdout
        for name in ("return_builder", "tie_out"):
            receipt.record(tmp_path, name, receipt.PASS)

    run_gates()
    evidence = tmp_path / material_evidence.FILENAME
    assert json.loads(evidence.read_text())["items"]["form.marketplace_insurance"]["outcome"] == "open"
    assert "Open material item: Form 8962" in _package(tmp_path).stderr
    draft = _package(tmp_path, "--draft", "--json")
    assert draft.returncode == 0, draft.stderr
    details = json.loads(draft.stdout)
    assert not details["validated"]
    assert any("Open material item: Form 8962" in reason for reason in details["receipt"]["reasons"])
    failed_record = _material_cli(tmp_path, "--id", "form.marketplace_insurance",
                                  "--label", "Form 8962", "--outcome", "reviewed",
                                  "--input", "result.json")
    assert failed_record.returncode == 1
    assert "required forms must be completed through their filing workflow" in failed_record.stderr

    profile["flags"]["has_marketplace_insurance"] = False
    profile_path.write_text(json.dumps(profile))
    run_gates()
    assert _package(tmp_path).returncode == 0


# AA120: the TY2025 Form 8962 instructions ("Who Must File") require the form
# when advance credit was paid for anyone in the tax family or the filer takes
# the credit. Marketplace coverage with neither needs no Form 8962.
_FORM_8962_QUESTIONS = capabilities._FORM_8962_QUESTIONS  # the engine's own list


def _marketplace_profile(covered=True, acknowledged=(), **answers):
    flags = dict.fromkeys(capabilities._REQUIRED_GATE_FLAGS, False)
    flags.update(has_marketplace_insurance=covered, **answers)
    return {"tax_year": 2025, "address": {"state": "FL"}, "filing_status": "MFJ",
            "flags": flags, "acknowledged_limitations": list(acknowledged)}


def _marketplace_gates(tmp_path, profile):
    """Write the workspace and run the capability gate, then the other two."""
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(profile))
    (tmp_path / "result.json").write_text(json.dumps(_result(schedule_d={"line_16": 5000})))
    write_synthetic_filing_law(tmp_path)
    write_synthetic_filing_inputs(tmp_path)
    gate = subprocess.run([sys.executable, "-m", "agents.lib.capabilities",
                           "--workspace", str(tmp_path)], capture_output=True, text=True,
                          cwd=FIX_REPO)
    for name in ("return_builder", "tie_out"):
        receipt.record(tmp_path, name, receipt.PASS)
    return gate


def _held_to_a_draft(tmp_path):
    final = _package(tmp_path)
    assert final.returncode == 2 and final.stdout == ""
    assert "Open material item: Form 8962" in final.stderr
    draft = _package(tmp_path, "--draft", "--json")
    assert draft.returncode == 0, draft.stderr
    assert not json.loads(draft.stdout)["validated"]


def test_marketplace_coverage_with_neither_advance_credit_nor_a_claim_files_final(tmp_path):
    profile = _marketplace_profile(**dict.fromkeys(_FORM_8962_QUESTIONS, False))
    report = capabilities.evaluate(profile)
    assert (report.blocking, report.acknowledged) == ((), ())
    assert capabilities.required_form_items(profile) == {}

    gate = _marketplace_gates(tmp_path, profile)
    assert gate.returncode == 0, gate.stdout + gate.stderr
    assert "Form 8962" not in gate.stdout
    items = json.loads((tmp_path / material_evidence.FILENAME).read_text())["items"]
    assert "form.marketplace_insurance" not in items
    final = _package(tmp_path, "--json")
    assert final.returncode == 0, final.stderr
    assert json.loads(final.stdout)["validated"] is True


@pytest.mark.parametrize("answer", _FORM_8962_QUESTIONS)
def test_advance_credit_or_a_claim_is_blocked_then_draft_only_when_acknowledged(tmp_path, answer):
    answers = dict.fromkeys(_FORM_8962_QUESTIONS, False) | {answer: True}
    profile = _marketplace_profile(**answers)
    gate = _marketplace_gates(tmp_path, profile)
    assert gate.returncode == 2, gate.stdout + gate.stderr
    assert "`marketplace_insurance`" in gate.stdout

    profile["acknowledged_limitations"] = ["marketplace_insurance"]
    gate = _marketplace_gates(tmp_path, profile)
    assert gate.returncode == 0, gate.stdout + gate.stderr
    assert "NOT COMPUTED (user acknowledged)" in gate.stdout
    _held_to_a_draft(tmp_path)


@pytest.mark.parametrize("answers", [
    {},
    {"has_advance_premium_credit": False},
    {"claims_premium_tax_credit": False},
    {"has_advance_premium_credit": False, "claims_premium_tax_credit": None},
    {"has_advance_premium_credit": None, "claims_premium_tax_credit": False},
])
def test_an_unanswered_form_8962_question_holds_and_is_never_read_as_no(tmp_path, answers):
    profile = _marketplace_profile(**answers)
    unanswered = [name for name in _FORM_8962_QUESTIONS if answers.get(name) is None]
    assert list(capabilities.required_form_items(profile)) == ["form.marketplace_insurance"]
    [finding] = capabilities.evaluate(profile).blocking
    assert finding.rule_id == "marketplace_insurance"
    for name in _FORM_8962_QUESTIONS:
        assert (f"flags.{name}" in finding.note) == (name in unanswered), finding.note

    profile["acknowledged_limitations"] = ["marketplace_insurance"]
    gate = _marketplace_gates(tmp_path, profile)
    assert gate.returncode == 0, gate.stdout + gate.stderr
    _held_to_a_draft(tmp_path)


@pytest.mark.parametrize("value", ["no", "false", 0, 1, []])
@pytest.mark.parametrize("answer", _FORM_8962_QUESTIONS)
def test_a_form_8962_answer_that_is_not_true_or_false_is_refused(answer, value):
    for covered in (True, False):
        profile = _marketplace_profile(covered, **{answer: value})
        with pytest.raises(capabilities.CapabilityError, match=f"flags.{answer} must be true/false"):
            capabilities.evaluate(profile)
        with pytest.raises(capabilities.CapabilityError, match=f"flags.{answer} must be true/false"):
            capabilities.required_form_items(profile)


@pytest.mark.parametrize("answer", _FORM_8962_QUESTIONS)
def test_either_yes_requires_form_8962_whatever_the_coverage_answer(answer):
    """Someone else can enroll a member of the tax family, so a filer can
    answer no to their own coverage and still owe the reconciliation."""
    for covered in (False, None):
        profile = _marketplace_profile(covered, **{answer: True})
        assert list(capabilities.required_form_items(profile)) == ["form.marketplace_insurance"]
        expected = {"marketplace_insurance"}
        if covered is None:
            expected.add("unanswered_gate_questions")
        assert {f.rule_id for f in capabilities.evaluate(profile).blocking} == expected


def test_unanswered_coverage_is_a_separate_blocker():
    profile = _marketplace_profile(None, **dict.fromkeys(_FORM_8962_QUESTIONS))
    assert capabilities.required_form_items(profile) == {}
    for _ in range(2):
        blocker, = capabilities.evaluate(profile).blocking
        assert blocker.rule_id == "unanswered_gate_questions"
        assert "has_marketplace_insurance" in blocker.note
        profile["flags"].pop("has_marketplace_insurance", None)


def test_no_coverage_with_the_questions_unanswered_needs_no_form_8962():
    profile = _marketplace_profile(False, **dict.fromkeys(_FORM_8962_QUESTIONS))
    assert capabilities.required_form_items(profile) == {}
    assert capabilities.evaluate(profile).blocking == ()


def test_the_form_8962_questions_are_null_in_the_template_and_asked_by_the_interview():
    from tests.skill_text import skill_text

    template = json.loads((FIX_REPO / "agents/templates/taxpayer_profile_template.json").read_text())
    setup = skill_text("tax-setup")
    for name in ("has_marketplace_insurance", *_FORM_8962_QUESTIONS):
        assert name in template["flags"] and template["flags"][name] is None, name
        assert f"`{name}`" in setup, name


@pytest.mark.parametrize("wage, box1_status", [(None, None), (None, "unread"), (0, None), (38000, None)])
def test_w2_box_outcomes_reach_the_filing_gate(tmp_path, wage, box1_status):
    documents = tmp_path / "documents"
    documents.mkdir()
    wage_doc = documents / "w2.pdf"
    interest_doc = documents / "interest.pdf"
    withholding = 500 if wage is None else 0
    _document(wage_doc, "Form W-2", [("1 Wages", "38,000.00"), ("2 Federal income tax withheld", f"{withholding}.00")])
    _document(interest_doc, "Form 1099-INT", [("1 Interest income", "200.00")])
    source = {"doc_id": "w2-sample", "file": "documents/w2.pdf", "form_type": "Form W-2",
              "payer": "Example employer", "person": "spouse",
              "source_sha256": sha256(wage_doc.read_bytes()).hexdigest(),
              "key_boxes": {"federal_withholding_w2": withholding}}
    if wage is not None:
        source["key_boxes"]["wages"] = wage
    if box1_status:
        source["w2_box_status"] = {"1": box1_status}

    def read_twice(record):
        return record | {"second_read": {"source_sha256": record["source_sha256"], "amounts": dict(record["key_boxes"])}}
    parse_records.write_record(tmp_path, {"doc_id": "interest", "file": "documents/interest.pdf",
                                         "form_type": "1099-INT", "payer": "Example bank",
                                         "source_sha256": sha256(interest_doc.read_bytes()).hexdigest(),
                                         "key_boxes": {"taxable_interest": 200}})

    def run(module, *args):
        return subprocess.run([sys.executable, "-m", f"agents.lib.{module}", "--workspace",
                               str(tmp_path), *args], capture_output=True, text=True, cwd=FIX_REPO)

    def build_and_check():
        parse_records.write_record(tmp_path, read_twice(source))
        ledger_path = parse_records.write_ledger(tmp_path)
        ledger = tie_out.load_ledger(json.loads(ledger_path.read_text()))
        assert next(record for record in ledger if record.doc_id == "w2-sample").person == "spouse"
        lines = return_builder.ledger_income(ledger)
        data = _result(form_1040={"line_1a_wages": lines["line_1a_wages"],
                                  "line_2b_taxable_interest": lines["line_2b_taxable_interest"],
                                  "line_25a_w2_withholding": withholding})
        (tmp_path / "result.json").write_text(json.dumps(data))
        _prepare_export(tmp_path)
        for gate in ("capabilities", "return_builder"):
            receipt.record(tmp_path, gate, receipt.PASS)
        tying = run("tie_out", "--json")
        assert tying.returncode == 0, tying.stderr
        assert receipt.verify(tmp_path, required=(return_builder.GATE,)).valid
        return lines["line_1a_wages"]

    assert build_and_check() == (wage or 0)
    final = run("filing_package", "--result", "result.json")
    if wage is None:
        assert final.returncode == 2 and "Open material item: W-2 #1 Box 1" in final.stderr
        draft = run("filing_package", "--result", "result.json", "--draft")
        assert draft.returncode == 0 and "Open material item: W-2 #1 Box 1" in draft.stdout
    else:
        assert final.returncode == 0, final.stderr
    if box1_status == "unread":
        # Local review confirms an amount from the original for the same owner.
        source["key_boxes"]["wages"] = 38000
        del source["w2_box_status"]
        assert build_and_check() == 38000
        repaired = run("filing_package", "--result", "result.json")
        assert repaired.returncode == 0, repaired.stderr


def test_w2_blank_and_verified_zero_are_distinct_and_cannot_conflict():
    raw = {"doc_id": "w2", "file": "documents/w2.pdf", "form_type": "W-2", "payer": "Example employer",
           "key_boxes": {"wages": 0}, "w2_box_status": {"2": "blank"}}
    ledger = tie_out.load_ledger({"records": [raw]})
    assert dict(ledger[0].key_boxes) == {"wages": 0, "federal_withholding_w2": 0}
    items = tie_out._w2_outcomes(ledger, "a" * 64)
    assert [item["outcome"] for item in items.values()] == ["reviewed", "not_applicable"]
    with pytest.raises(tie_out.TieOutError, match="reconcile Form W-2c blanks"):
        tie_out.load_ledger({"records": [dict(raw, form_type="Form W-2c")]})
    raw["key_boxes"]["federal_withholding_w2"] = 0
    with pytest.raises(tie_out.TieOutError, match="box 2 has both"):
        tie_out.load_ledger({"records": [raw]})


def _w2(form_type="W-2", **boxes):
    return {"doc_id": "w2", "file": "documents/w2.pdf", "form_type": form_type,
            "payer": "Example employer", "key_boxes": boxes}


def _w2_items(*records):
    ledger = tie_out.load_ledger({"records": list(records)})
    return [(item["label"], item["outcome"])
            for item in tie_out._w2_outcomes(ledger, "a" * 64).values()]


def test_w2_item_ids_survive_the_reader_for_any_doc_id(tmp_path):
    """The id embeds a hex digest, and about one digest in four holds a run of
    nine decimal digits that `redact` reads as an identifier. The reader
    refused those ids, so tie-out failed for an ordinary W-2 and stayed
    wedged: the next sync read the bad file before it could replace it."""
    from agents.lib.secure_fs import redact
    doc_id = next(f"w2-{n}" for n in range(1000)
                  if redact(receipt._entry_key(f"w2-{n}")) != receipt._entry_key(f"w2-{n}"))
    ledger = tie_out.load_ledger({"records": [dict(_w2(wages=38000, federal_withholding_w2=500),
                                                   doc_id=doc_id)]})
    items = tie_out._w2_outcomes(ledger, "a" * 64)
    material_evidence.sync_group(tmp_path, material_evidence.W2_PREFIX, items)
    assert material_evidence.read(tmp_path)[1] == items


def test_the_writer_refuses_a_record_its_reader_would_refuse(tmp_path):
    bad = {"note." + "1" * 9: {"label": "Form 1040 line 1", "outcome": "open", "inputs": {}}}
    with pytest.raises(material_evidence.MaterialEvidenceError, match="invalid material item"):
        material_evidence.sync_group(tmp_path, "note.", bad)
    assert not (tmp_path / material_evidence.FILENAME).exists()


def test_w2_ids_cannot_be_recorded_by_hand(tmp_path):
    with pytest.raises(material_evidence.MaterialEvidenceError, match="parse ledger"):
        material_evidence.record(tmp_path, "w2." + "a" * 64 + ".1", "W-2 Box 1", "open", [])


@pytest.mark.parametrize("form_type", ["Form W-2 (Copy B)", "W-2 2025", "IRS Form W-2",
                                       "W-2 Wage and Tax Statement", "Wage and Tax Statement"])
def test_a_w2_withholding_only_record_is_open_whatever_its_spelling(form_type):
    """An exact "W2" code let every longer spelling through with no items, so
    the AA128 record (withholding, no wages) reached a final package."""
    items = _w2_items(_w2(form_type, federal_withholding_w2=500, ss_wages=38000))
    assert items[0] == ("W-2 #1 Box 1 (wages)", "open")


@pytest.mark.parametrize("form_type", ["W-2G", "W2-G", "Form W-2G", "W-2GU", "1099-INT"])
def test_other_forms_carry_no_w2_items(form_type):
    assert not tie_out._is_w2(form_type, {"taxable_interest": 10})


@pytest.mark.parametrize("form_type", ["Form W-2c (Corrected)", "Corrected W-2", "W-2C"])
def test_a_corrected_w2_cannot_declare_a_blank_whatever_its_spelling(form_type):
    """A blank on a W-2c means "no change", not zero: read the original."""
    raw = dict(_w2(form_type, federal_withholding_w2=600), w2_box_status={"1": "blank"})
    with pytest.raises(tie_out.TieOutError, match="reconcile Form W-2c blanks"):
        tie_out.load_ledger({"records": [raw]})


@pytest.mark.parametrize("boxes, outcome", [({"federal_withholding_w2": 500}, "open"),
                                            ({"ss_wages": 38000}, "open"),
                                            ({"ss_tips": 900}, "open"),
                                            ({"ss_tax_withheld": 2356}, "open"),
                                            ({"medicare_tax_withheld": 551}, "open"),
                                            ({}, "not_applicable")])
def test_a_blank_box_1_beside_other_w2_amounts_stays_open(boxes, outcome):
    """The AA128 shape again, declared rather than dropped. A verified zero is
    the amount 0 and stays the route for a genuine one."""
    raw = dict(_w2("W-2", **boxes), w2_box_status={"1": "blank"})
    assert _w2_items(raw)[0][1] == outcome
    zero = _w2("W-2", wages=0, **boxes)
    assert _w2_items(zero)[0][1] == "reviewed"


def test_source_item_ids_survive_the_reader_for_any_path(tmp_path):
    """The W-2 ids' defect again: a path whose digest holds a run of nine
    decimal digits made the source item unreadable and tie-out wedged."""
    from agents.lib.secure_fs import redact
    path = next(f"documents/interest{n}.csv" for n in range(1000)
                if redact(receipt._entry_key(f"documents/interest{n}.csv"))
                != receipt._entry_key(f"documents/interest{n}.csv"))
    ledger = tie_out.load_ledger({"records": [{"doc_id": "interest", "file": path, "form_type": "1099-INT",
                                               "payer": "Example bank", "key_boxes": {"taxable_interest": 200}}]})
    items, _ = tie_out._source_outcomes(ledger, {receipt._entry_key(path): {"digest": "a" * 64}})
    assert len(items) == 1
    material_evidence.sync_group(tmp_path, material_evidence.SOURCE_PREFIX, items)
    assert material_evidence.read(tmp_path)[1] == items


def test_same_path_source_correction_requires_reparsing_before_final_export(tmp_path):
    source_file = tmp_path / "documents" / "interest.csv"
    source_file.parent.mkdir()
    source_file.write_text("Taxable interest\n200\n")
    source = {"doc_id": "interest", "file": "documents/interest.csv",
              "form_type": "1099-INT", "payer": "Example bank",
              "key_boxes": {"taxable_interest": 200}}

    def run(module, *args):
        return subprocess.run([sys.executable, "-m", f"agents.lib.{module}", "--workspace",
                               str(tmp_path), *args], capture_output=True, text=True, cwd=FIX_REPO)

    def publish_and_check():
        parse_records.write_record(tmp_path, source)
        ledger = parse_records.write_ledger(tmp_path)
        amount = source["key_boxes"]["taxable_interest"]
        (tmp_path / "result.json").write_text(json.dumps(_result(form_1040={"line_2b_taxable_interest": amount})))
        _prepare_export(tmp_path)
        for gate in ("capabilities", "return_builder"):
            receipt.record(tmp_path, gate, receipt.PASS)
        checked = run("tie_out", "--json")
        assert checked.returncode == 0, checked.stderr
        return json.loads(ledger.read_text())["records"][0]

    def reparse():
        extracted = subprocess.run(
            [sys.executable, "-m", "agents.lib.parse_utils", "--workspace", str(tmp_path),
             "csv", source["file"], "--with-source-digest"], capture_output=True, text=True, cwd=FIX_REPO)
        assert extracted.returncode == 0, extracted.stderr
        data = json.loads(extracted.stdout)
        source["source_sha256"] = data["source_sha256"]
        source["key_boxes"]["taxable_interest"] = int(data["data"][1][0])
        return publish_and_check()

    publish_and_check()
    legacy = run("filing_package", "--result", "result.json")
    assert legacy.returncode == 2 and "re-parse required to bind source bytes" in legacy.stderr
    legacy_draft = run("filing_package", "--result", "result.json", "--draft")
    assert legacy_draft.returncode == 0 and "re-parse required to bind source bytes" in legacy_draft.stdout

    bound = reparse()
    assert bound["source_sha256"] == source["source_sha256"]
    assert publish_and_check() == bound  # The carried-over record keeps its original digest.
    assert run("filing_package", "--result", "result.json").returncode == 0

    source_file.write_text("Taxable interest\n275\n")
    assert run("filing_package", "--result", "result.json").returncode == 2
    retied = run("tie_out", "--json")
    assert retied.returncode == 2 and json.loads(retied.stdout)["changed_sources"]
    assert run("filing_package", "--result", "result.json").returncode == 2
    assert reparse()["key_boxes"]["taxable_interest"] == 275
    assert run("filing_package", "--result", "result.json").returncode == 0


def test_validated_package_shows_reviewed_source_dispositions(tmp_path):
    documents = tmp_path / "documents"
    documents.mkdir()
    _document(documents / "retained.pdf", "Form 1099-INT", [("1 Interest income", "100.00")])
    content = (documents / "retained.pdf").read_bytes()
    (documents / "copy.pdf").write_bytes(content)
    source = {"doc_id": "kept", "file": "documents/retained.pdf", "form_type": "1099-INT",
              "payer": "Example bank", "person": "primary", "source_sha256": sha256(content).hexdigest(),
              "key_boxes": {"taxable_interest": 100}}
    parse_records.write_record(tmp_path, source)
    parse_records.write_record(tmp_path, dict(source, doc_id="copy", file="documents/copy.pdf", key_boxes={},
                                              skipped="exact copy", source_form={"duplicate_of": "kept"}))
    parse_records.write_ledger(tmp_path)
    (tmp_path / "result.json").write_text(json.dumps(_result(form_1040={"line_2b_taxable_interest": 100})))
    _prepare_export(tmp_path)
    for gate in ("capabilities", "return_builder"):
        receipt.record(tmp_path, gate, receipt.PASS)
    command = [sys.executable, "-m"]
    tying = subprocess.run([*command, "agents.lib.tie_out", "--workspace", str(tmp_path)], cwd=FIX_REPO,
                            capture_output=True, text=True)
    assert tying.returncode == 0, tying.stderr
    package = subprocess.run([*command, "agents.lib.filing_package", "--workspace", str(tmp_path),
                              "--result", "result.json"], cwd=FIX_REPO, capture_output=True, text=True)
    assert package.returncode == 0, package.stderr
    assert "Document #1 was an exact copy of retained document #2." in package.stdout
    assert "NOT FULLY VERIFIED" not in package.stdout
    pdf = _package(tmp_path, "--pdf", "--out", "package.pdf")
    assert pdf.returncode == 0, pdf.stderr
    pages, _ = _package_pdf_pages(tmp_path / "package.pdf")
    assert "Document #1 was an exact copy of retained document #2." in "\n".join(pages)


def test_a_package_needs_the_derived_lines_gate_too(tmp_path):
    """Step 12.6 is a REQUIRED gate. Before it was receipted an agent could
    skip it — or pass it and then edit line 24 — and nothing downstream could
    tell; the tie-out's income checks cannot see a hand-edited derived line,
    because six of its category sums now produce the lines they compare."""
    from agents.lib import receipt
    (tmp_path / "taxpayer_profile.json").write_text("{}")
    (tmp_path / "parse_ledger.json").write_text('{"records": []}')
    (tmp_path / "result.json").write_text(json.dumps(_result(schedule_d={"line_16": 5000})))
    receipt.record(tmp_path, "capabilities", receipt.PASS)
    receipt.record(tmp_path, "tie_out", receipt.PASS)
    out = _package(tmp_path)
    assert out.returncode == 2
    assert "return_builder gate has not run" in out.stderr


def test_a_gate_with_no_verdict_stamps_the_package_but_does_not_refuse_it(tmp_path):
    """A return whose Form 1040 lines 1-38 the builder does not govern is
    correct and complete, so refusing it would leave `--draft` — NOT VALIDATED
    across a good return — as the only way to a package. It assembles, and it
    says on page 1 that one gate verified nothing."""
    from agents.lib import receipt
    (tmp_path / "taxpayer_profile.json").write_text("{}")
    (tmp_path / "parse_ledger.json").write_text('{"records": []}')
    (tmp_path / "result.json").write_text(json.dumps(_result(schedule_d={"line_16": 5000})))
    _prepare_export(tmp_path)
    receipt.record(tmp_path, "capabilities", receipt.PASS)
    receipt.record(tmp_path, "tie_out", receipt.PASS)
    receipt.record(tmp_path, "return_builder", receipt.NOT_APPLICABLE)
    out = _package(tmp_path)
    assert out.returncode == 0, out.stderr
    assert "NOT FULLY VERIFIED" in out.stdout
    assert "return_builder" in out.stdout
    # ...and NOT the draft banner: the package does describe this workspace.
    assert "NOT VALIDATED" not in out.stdout
    pdf = _package(tmp_path, "--pdf", "--out", "package.pdf")
    assert pdf.returncode == 0, pdf.stderr
    pages, _ = _package_pdf_pages(tmp_path / "package.pdf")
    assert "NOT FULLY VERIFIED" in pages[0] and "return_builder" in pages[0]
    assert "NOT VALIDATED" not in pages[0]


def test_a_document_that_arrives_after_the_tie_out_refuses_the_package(tmp_path):
    """The Thursday 1099. The gate passed on Wednesday's documents, and nothing
    bound its verdict to that set until the receipt did."""
    from agents.lib import receipt
    (tmp_path / "taxpayer_profile.json").write_text("{}")
    (tmp_path / "parse_ledger.json").write_text('{"records": []}')
    (tmp_path / "result.json").write_text(json.dumps(_result(schedule_d={"line_16": 5000})))
    _prepare_export(tmp_path)
    (tmp_path / "documents").mkdir()
    (tmp_path / "documents" / "w2.pdf").write_bytes(b"%PDF-1.4 first")
    for gate in receipt.REQUIRED_GATES:
        receipt.record(tmp_path, gate, receipt.PASS)
    assert _package(tmp_path).returncode == 0
    (tmp_path / "documents" / "1099int.pdf").write_bytes(b"%PDF-1.4 second")
    late = _package(tmp_path)
    assert late.returncode == 2
    assert "1099int.pdf appeared after that gate ran" in late.stderr


def test_cli_path_traversal_rejected(tmp_path):
    outside = tmp_path.parent / "outside.json"
    outside.write_text("{}")
    out = subprocess.run(
        [sys.executable, "-m", "agents.lib.filing_package",
         "--result", str(outside), "--workspace", str(tmp_path)],
        capture_output=True, text=True, cwd=FIX_REPO)
    assert out.returncode == 1


def test_a_valid_receipt_does_not_certify_another_result_file(tmp_path):
    """`--result` takes any path inside the workspace, and the gates only ever
    validate result.json: verifying the receipt while packaging some other file
    is a valid receipt on a return no gate has seen."""
    from agents.lib import receipt
    (tmp_path / "taxpayer_profile.json").write_text("{}")
    (tmp_path / "parse_ledger.json").write_text('{"records": []}')
    result = json.dumps(_result(schedule_d={"line_16": 5000}))
    (tmp_path / "result.json").write_text(result)
    for gate in receipt.REQUIRED_GATES:
        receipt.record(tmp_path, gate, receipt.PASS)
    other = tmp_path / "result_draft.json"
    other.write_text(result)
    out = subprocess.run(
        [sys.executable, "-m", "agents.lib.filing_package",
         "--result", str(other), "--workspace", str(tmp_path)],
        capture_output=True, text=True, cwd=FIX_REPO)
    assert out.returncode == 2
    assert "no gate has seen this file" in out.stderr



def test_a_new_york_return_assembles_its_it201():
    """W10: the state table listed California alone, so a NY package had no
    state form at all. It comes from the registry now."""
    r = _result(new_york_it201={"line_46_total_state_tax": 4200})
    entries = FP.assembly_order(r)
    assert entries[-1] == {"key": "new_york_it201",
                           "title": "New York Form IT-201",
                           "sequence": "STATE"}


def test_a_florida_statement_is_not_a_state_form():
    r = _result(florida_state={"no_income_tax_statement": "FL has none"})
    assert [e["key"] for e in FP.assembly_order(r)] == ["form_1040"]


def test_the_new_york_checklist():
    """IT-201 instructions, Step 11: no federal W-2 or 1099-R, Form IT-2
    instead; payment and no-payment returns mail to different PO boxes."""
    r = _result(new_york_it201={"line_46_total_state_tax": 4200,
                                "line_80_amount_owed": 0})
    lines = "\n".join(FP.attachment_checklist(r))
    assert "do NOT send federal Form W-2 or 1099-R" in lines
    assert "IT-2 (Summary" in lines and "Do not staple" in lines
    assert "DIFFERENT PO boxes" in lines
    assert "NY balance due" not in lines and "Y-203" not in lines
    assert "Franchise Tax" not in lines  # no CA line on a NY-only return
    r["new_york_it201"]["line_80_amount_owed"] = 350
    r["new_york_it201"]["yonkers"] = {
        "line_56_yonkers_nonresident_earnings_tax": 120}
    lines = "\n".join(FP.attachment_checklist(r))
    assert "IT-201-V" in lines and "New York State Income Tax" in lines
    assert "Form Y-203" in lines


def test_a_two_state_return_keeps_california_then_new_york():
    r = _result(california_540={"ca_total_tax": 8000},
                schedule_ca_itemized={"total_ca_itemized": 30000},
                new_york_it201={"line_46_total_state_tax": 4200})
    assert [e["key"] for e in FP.assembly_order(r)][-3:] == [
        "california_540", "schedule_ca_itemized", "new_york_it201"]


@pytest.mark.parametrize("section, block", [
    ("new_york_it201", {"line_80_amount_owed": 0,
                        "refundable_credits_and_payments": {
                            "line_72_state_withholding": 3000}}),
    ("california_540", {"ca_withholding_box17": 3000, "ca_total_tax": 0}),
    ("schedule_ca_itemized", {"total_ca_itemized": 30000}),
])
def test_a_state_section_with_only_parsed_data_refuses_the_package(
        section, block):
    """Bias review: parse-stage withholding makes a section PRESENT while its
    tax and line 80 are template zeros — packaged, it read as a $0 return with
    no balance-due line. Both entry points refuse."""
    r = _result(**{section: block})
    with pytest.raises(FP.FilingPackageError, match="no computed"):
        FP.assembly_order(r)
    with pytest.raises(FP.FilingPackageError, match="no computed"):
        FP.attachment_checklist(r)


def test_zero_net_schedule1_still_attaches_and_renders_government_benefit_detail():
    # UI850 + governmental PFL500 - unrelated Schedule1 loss1350 =0;
    # a zero aggregate does not erase the income and loss lines to be filed.
    r=_result(schedule_1_government_benefits={
        "computed_tax_year":2025,"unemployment_gross":1000,"family_leave_gross":500,
        "unemployment_repaid":100,"other_income":-1350,"total":0})
    r["form_1040"]["line_8_schedule1_other"]=0
    entry=next(e for e in FP.assembly_order(r) if e["sequence"]=="01")
    assert entry["key"]=="schedule_1_government_benefits"
    r["schedule_1_government_benefits"]["total"]=500
    with pytest.raises(FP.FilingPackageError,match="total must equal"):
        FP.assembly_order(r)


def test_inactive_government_scaffold_does_not_conjure_a_schedule1_attachment():
    r=_result(schedule_1_government_benefits={
        "computed_tax_year":None,"other_income":None,"total":0})
    assert not any(e["sequence"]=="01" for e in FP.assembly_order(r))


def test_ca_owner_credit_attachments_are_conditional_on_available_credit():
    r = _result(california_540={"ca_taxable_income": 10000,
        "schedule_p": {"ftb_3510": {"line_32": 100}},
        "ftb_3804_cr": {"line_3": 200}})
    lines = "\n".join(FP.attachment_checklist(r))
    assert "attach official FTB3510" in lines
    assert "attach official FTB3804-CR" in lines
    r["california_540"]["schedule_p"]["ftb_3510"]["line_32"] = 0
    r["california_540"]["ftb_3804_cr"]["line_3"] = 0
    lines = "\n".join(FP.attachment_checklist(r))
    assert "attach official FTB3510" not in lines
    assert "attach official FTB3804-CR" not in lines


# AA113 review: triggers, deduction facts and the outcome checks, pinned
# directly so a fixture that records whatever is required cannot hide them.

_LAW_2025 = {"tax_year": 2025, "federal": {
    "filing_statuses": {"mfj": {"standard_deduction": 30000}, "single": {"standard_deduction": 15000}},
    "niit": {"rate": 0.038, "threshold": {"single": 200000, "mfj": 250000, "mfs": 125000}},
    "additional_medicare_tax": {"rate": 0.009, "threshold": {"single": 200000, "mfj": 250000, "mfs": 125000}}}}


def _inputs(form, profile=None, status="MFJ", *, law=_LAW_2025, **sections):
    result = {"meta": {"tax_year": 2025, "filing_status": status}, "form_1040": form, **sections}
    return material_evidence._required_filing_inputs(result, profile or {"filing_status": status}, law)


_CA_CREDIT_ITEM = "input.ca_family_credits"
_FTB_3514 = "https://www.ftb.ca.gov/forms/2025/2025-3514-booklet.html"
_CA_CREDIT_LIMITS = {"income_limit": 32901, "investment_income_limit": 4814}
_CA_CREDIT_LAW = {**_LAW_2025, "state": {"code": "CA", "type": "graduated_income",
                                       "caleitc": _CA_CREDIT_LIMITS}}


@pytest.mark.parametrize("section", ["california_540", "california_540nr"])
@pytest.mark.parametrize("agi,ordinary_dividends,required", [
    (32900, 0, True),   # FTB 3514 TY2025 Step 1 requires AGI less than $32,901.
    (32901, 0, False),
    (30000, 1814, True),  # Worksheet 1 lines 1+3 exceed $4,814 only with the extra dollar.
    (30000, 1815, False),
    # The FTB lets a filer round to whole dollars, so cents alone never rule out.
    (30000, 1814.99, True),
])
def test_ca_family_credit_screen_uses_fetched_agi_and_investment_boundaries(
    section, agi, ordinary_dividends, required,
):
    form = {"line_11_agi": agi, "line_2a_tax_exempt_interest": 1000,
            "line_2b_taxable_interest": 2000, "line_3b_ordinary_dividends": ordinary_dividends}
    profile = {"filing_status": "Single", "flags": {"may_qualify_for_eic": False}}
    inputs = _inputs(form, profile, "Single", law=_CA_CREDIT_LAW,
                     **{section: {"computed_tax_year": 2025}})
    assert inputs.get(_CA_CREDIT_ITEM) is (False if required else None)


def test_a_return_without_a_california_section_needs_no_ftb_3514_outcome():
    assert _CA_CREDIT_ITEM not in _inputs({"line_11_agi": 20000}, law=_CA_CREDIT_LAW)


@pytest.mark.parametrize("limit", sorted(_CA_CREDIT_LIMITS))
@pytest.mark.parametrize("bad", [None, "32901", float("nan"), float("inf"), False, 0])
def test_an_unusable_ca_family_credit_limit_keeps_review_open(limit, bad):
    """Either usable limit would rule this return out, so only the guard keeps it."""
    law = {**_CA_CREDIT_LAW, "state": {**_CA_CREDIT_LAW["state"], "caleitc": {
        **_CA_CREDIT_LIMITS, limit: bad}}}
    form = {"line_11_agi": 200000, "line_2b_taxable_interest": 10000}
    assert _inputs(form, law=law, california_540={"computed_tax_year": 2025})[_CA_CREDIT_ITEM] is False


@pytest.mark.parametrize("bad", [None, "30000", float("nan"), float("inf"), False])
def test_unusable_agi_cannot_rule_out_the_ca_family_credits(bad):
    form = {"line_11_agi": bad, "line_2b_taxable_interest": 10000}
    assert _inputs(form, law=_CA_CREDIT_LAW, california_540={"computed_tax_year": 2025})[
        _CA_CREDIT_ITEM] is False


@pytest.mark.parametrize("bad", [-1000, "1000", float("inf"), True])
def test_an_unusable_investment_line_cannot_rule_out_the_ca_family_credits(bad):
    """Without the guard, -1000 + 6000 or True + 6000 clears $4,814 and an infinity always does."""
    form = {"line_11_agi": 20000, "line_2a_tax_exempt_interest": bad, "line_2b_taxable_interest": 6000}
    assert _inputs(form, law=_CA_CREDIT_LAW, california_540={"computed_tax_year": 2025})[
        _CA_CREDIT_ITEM] is False


@pytest.mark.parametrize("law_year,code", [(2024, "CA"), (2025, "NY")])
def test_limits_for_another_year_or_state_cannot_rule_out_the_ca_family_credits(law_year, code):
    law = {**_CA_CREDIT_LAW, "tax_year": law_year, "state": {**_CA_CREDIT_LAW["state"], "code": code}}
    assert _inputs({"line_11_agi": 200000}, law=law, california_540={"computed_tax_year": 2025})[
        _CA_CREDIT_ITEM] is False


def test_present_ca_family_credit_limits_need_covered_year_provenance():
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    result = {"meta": {"tax_year": 2025, "filing_status": "Single"},
              "california_540": {"ca_standard_deduction": 5706}}
    law = {**_CA_CREDIT_LAW, "_sources": {"state.CA": _FTB_3514}}
    issues = filing_issues(result, {"tax_year": 2025, "filing_status": "Single"}, law)
    assert {f"state.caleitc.{key}: record covered-year live source provenance."
            for key in _CA_CREDIT_LIMITS} <= set(issues)


@pytest.mark.parametrize("section,line", [("california_540", "line_75"), ("california_540nr", "line_86")])
def test_a_claimed_ca_family_credit_needs_both_covered_year_limits(section, line):
    """Missing limits cannot refuse a claim, so the claim must wait for them."""
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    result = {"meta": {"tax_year": 2025, "filing_status": "Single"},
              "california_540": {"ca_standard_deduction": 5706}}
    result[section] = {**result.get(section, {}), "computed_tax_year": 2025, line: 300}
    law = {**_LAW_2025, "state": {"code": "CA", "type": "graduated_income"}}
    missing = {f"state.caleitc.{key}: required covered-year figure is missing." for key in _CA_CREDIT_LIMITS}
    assert missing <= set(filing_issues(result, {"tax_year": 2025, "filing_status": "Single"}, law))
    result[section][line] = 0
    assert not missing & set(filing_issues(result, {"tax_year": 2025, "filing_status": "Single"}, law))


@pytest.mark.parametrize("status,key", [("Single", "single"), ("MFJ", "mfj"), ("MFS", "single"),
                                        ("HOH", "hoh"), ("QSS", "mfj")])
def test_a_ca_itemizer_needs_the_phaseout_for_its_own_filing_status(status, key):
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    result = {"meta": {"tax_year": 2025, "filing_status": status},
              "california_540": {"ca_standard_deduction": 5706},
              "schedule_ca_itemized": {"use_itemized": True}}
    issues = filing_issues(result, {"tax_year": 2025, "filing_status": status}, _CA_CREDIT_LAW)
    assert f"state.itemized_phaseout.{key}: required covered-year figure is missing." in issues
    assert not [issue for issue in issues if issue.startswith("state.itemized_phaseout.") and key not in issue]


@pytest.mark.parametrize("category", ["unrecaptured_section_1250_gain", "collectibles_gain_distributions",
                                      "collectibles_transactions"])
def test_special_rate_gain_sources_require_schedule_d_tax_worksheet(category):
    item = "input.schedule_d_tax_worksheet"
    result = {"meta": {"filing_status": "MFJ"}, "form_1040": {"line_7_capital_gain": 1000}}
    source = tie_out.LedgerRecord("fund", "documents/fund.pdf", "1099-DIV", "Fund", "primary",
                                  ((category, 1),), None)
    assert material_evidence._required_filing_inputs(result, {}, _LAW_2025, ledger=[source])[item]
    assert item not in material_evidence._required_filing_inputs(result, {}, _LAW_2025)
    assert material_evidence._required_filing_inputs(
        result, {"flags": {"sold_depreciated_real_property": True}}, _LAW_2025)[item]


def test_a_prior_year_amt_credit_asks_for_the_credit_and_amt_reviews():
    """`form_8801_carryforward` was read and nothing writes it; rollover writes
    prior_year.amt_credit_carryforward."""
    required = _inputs({}, {"filing_status": "MFJ", "prior_year": {"amt_credit_carryforward": 12000}})
    assert "input.nonrefundable_credits" in required and "input.amt" in required
    from agents.lib.tax_computations.federal.applicable_law import _federal_figures
    fields = _federal_figures({"form_1040": {}}, {"prior_year": {"amt_credit_carryforward": 12000}}, {}, 2025, "mfj")
    assert "federal.amt.exemption.mfj" in fields


@pytest.mark.parametrize(("form", "required"), [
    ({"line_11_agi": 390000, "line_3b_ordinary_dividends": 30000}, True),   # NIIT applies
    ({"line_11_agi": 240000, "line_3b_ordinary_dividends": 30000}, False),  # under the threshold
    ({"line_1a_wages": 360000, "line_11_agi": 360000}, True),               # Additional Medicare
    ({"line_1a_wages": 240000, "line_11_agi": 240000}, False),
])
def test_niit_and_additional_medicare_ask_for_the_other_tax_review(form, required):
    """A line 23 at 0 left both taxes out of a validated $390,000 return."""
    items = _inputs(form)
    assert ("input.other_taxes" in items) is required
    if required:
        assert items["input.other_taxes"] is True  # not_applicable is refused


def test_taxable_qtp_earnings_require_form_5329_review_even_at_zero_line23():
    from tests.test_tie_out import _qtp_case

    # 5000 is within the 5200 of AQEE, so nothing is taxable; 9000 to a
    # recipient who files separately is taxable on their return, not here.
    for gross, on_return in [(5000, True), (9000, False)]:
        _, result = _qtp_case(gross=gross, on_return=on_return)
        assert "input.other_taxes" not in _inputs({}, form_8863=result["form_8863"])
    form = {"line_23_other_taxes": 0}
    # Pub 970 Example 1: 17.92 is taxable only because of the scholarship,
    # so the additional tax is 0, but Form 5329 Part II is still filed.
    _, excepted = _qtp_case()
    assert _inputs(form, form_8863=excepted["form_8863"])["input.other_taxes"] is True
    _, over = _qtp_case(gross=9000)
    assert _inputs(form, form_8863=over["form_8863"])["input.other_taxes"] is True
    items = {**_deduction(), "input.other_taxes": {
        "label": "Form 5329 Part II", "outcome": "not_applicable", "names": list(_ALL)}}
    captured = _captured(form, items, sections={"form_8863": over["form_8863"]})
    assert any("other-tax worksheets" in issue and "applicable amount" in issue
               for issue in material_evidence.filing_input_issues(captured))


def test_qtp_earnings_keep_schedule1_and_a_creditless_8863_leaves_the_package():
    from tests.test_tie_out import _qtp_case

    ledger, qtp = _qtp_case()
    result = _result(form_8863=qtp["form_8863"])
    result["meta"]["tax_year"] = 2025
    result["form_1040"]["line_8_schedule1_other"] = 0
    result["schedule_1_other_income"] = {"remaining_income": -17.92, "remaining_income_confirmed": True,
                                         "qtp_earnings_excluded_from_remaining": True}
    result["schedule_1_other_income"] = tie_out.derive_schedule1_other_workpaper(ledger, result, {})
    keys = {item["key"] for item in FP.assembly_order(result)}
    assert "schedule_1_other_income" in keys
    assert "form_8863" not in keys
    result["form_8863"]["refundable_aotc_line29"] = 1000
    assert "form_8863" in {item["key"] for item in FP.assembly_order(result)}
    # Any sign of a claimed credit keeps the form: the verified tentative
    # amounts, or Form 1040 line 29 even when the section omits its copy.
    result["form_8863"]["refundable_aotc_line29"] = 0
    result["form_8863"]["llc_tentative"] = 800
    assert "form_8863" in {item["key"] for item in FP.assembly_order(result)}
    result["form_8863"]["llc_tentative"] = 0
    result["form_1040"]["line_29_refundable_aotc"] = 1000
    assert "form_8863" in {item["key"] for item in FP.assembly_order(result)}
    result["form_8863"].update(students=None, magi=100000)
    with pytest.raises(FP.FilingPackageError, match="form_8863.students must be a list"):
        FP.assembly_order(result)


def test_box_5_wage_evidence_reaches_the_material_and_law_checks():
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    record = tie_out.LedgerRecord(
        "w2", "documents/w2.pdf", "W-2", "synthetic", "primary",
        (("wages", 195000), ("medicare_wages", 205000)), None,
    )
    result = {"meta": {"tax_year": 2025, "filing_status": "Single"},
              "form_1040": {"line_1a_wages": 195000}}
    assert "input.other_taxes" not in material_evidence._required_filing_inputs(result, {}, _LAW_2025)
    with_box_5 = material_evidence._required_filing_inputs(result, {}, _LAW_2025, ledger=[record])
    assert with_box_5["input.other_taxes"] is True
    # Applicability already requests the Medicare cache for positive box 1.
    # A return with no box 1 wages must also require it when box 5 is positive.
    result["form_1040"]["line_1a_wages"] = 0
    law = {"tax_year": 2025}
    without_box_5 = set(filing_issues(result, {}, law))
    with_box_5_law = set(filing_issues(result, {}, law, ledger=[record]))
    assert with_box_5_law - without_box_5 == {
        f"federal.additional_medicare_tax.{key}: required covered-year figure is missing."
        for key in ("threshold.single", "rate")
    }


def _box_w2(doc_id, **boxes):
    return tie_out.LedgerRecord(doc_id, f"documents/{doc_id}.pdf", "W-2", "synthetic", "primary",
                                tuple(boxes.items()), None)


def test_box_5_raises_the_medicare_screen_but_never_lowers_it():
    # Nothing ties box 5 to a source, so a misread box 5 cannot clear the
    # review line 1a requires.
    assert tie_out.filing_medicare_wages([_box_w2("a", wages=210000, medicare_wages=195000)],
                                         210000) == 210000
    # A W-2 without box 5 counts the larger of box 1 and boxes 3 and 7: the
    # 401(k) deferral that lowers box 1 does not lower box 3.
    with_box_5 = _box_w2("a", wages=130000, medicare_wages=150000)
    assert tie_out.filing_medicare_wages([with_box_5, _box_w2("b", wages=110000)], 240000) == 260000
    assert tie_out.filing_medicare_wages([_box_w2("c", wages=115000, ss_wages=130000)], 115000) == 130000


def test_a_surviving_spouse_screens_medicare_at_the_single_threshold():
    form = {"line_1a_wages": 220000, "line_11_agi": 230000, "line_2b_taxable_interest": 5000}
    # Form 8959 gives a qualifying surviving spouse the $200,000 threshold.
    assert _inputs(dict(form), status="QSS")["input.other_taxes"] is True
    # NIIT gives the same status the $250,000 joint threshold.
    assert "input.other_taxes" not in _inputs({**form, "line_1a_wages": 0}, status="QSS")


def test_a_surviving_spouse_needs_the_thresholds_its_taxes_use():
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    result = {"meta": {"tax_year": 2025, "filing_status": "QSS"},
              "form_1040": {"line_1a_wages": 100000, "line_2b_taxable_interest": 1000}}
    issues = set(filing_issues(result, {}, {"tax_year": 2025}))

    def missing(path):
        return f"{path}: required covered-year figure is missing."
    assert {missing("federal.additional_medicare_tax.threshold.single"),
            missing("federal.niit.threshold.mfj")} <= issues
    assert not {missing("federal.additional_medicare_tax.threshold.mfj"),
                missing("federal.niit.threshold.single")} & issues


def test_a_surviving_spouse_needs_the_single_simplified_foreign_tax_limit():
    # The election's joint figure is for "married filing a joint return" only.
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    result = {"meta": {"tax_year": 2025, "filing_status": "QSS"}, "form_1040": {"line_1a_wages": 100000},
              "form_1116_ftc": {"method": "simplified", "foreign_tax_paid_usd": 450}}
    issues = set(filing_issues(result, {}, {"tax_year": 2025}))
    path = "federal.foreign_tax_credit_simplified.max_{}: required covered-year figure is missing."
    assert path.format("single") in issues and path.format("mfj") not in issues


def test_one_spouses_business_loss_does_not_hide_the_others_medicare_tax():
    # Schedule C nets the spouses to $40,000; Form 8959 line 8 counts only the
    # primary's $92,350, so wages plus earnings exceed the joint $250,000.
    owners = {"primary": {"net_earnings": 92350}, "spouse": {"net_earnings": 0}}
    sections = {"schedule_c": {"line_31_net": 40000}, "schedule_se": {"by_owner": owners}}
    assert _inputs({"line_1a_wages": 200000}, **sections)["input.other_taxes"] is True
    owners["primary"]["net_earnings"] = 36940
    assert "input.other_taxes" not in _inputs({"line_1a_wages": 200000}, **sections)


def test_a_symlinked_ledger_inside_the_workspace_reads_as_the_gates_read_it(tmp_path):
    from agents.lib import receipt
    (tmp_path / "taxpayer_profile.json").write_text("{}")
    (tmp_path / "ledger-copy.json").write_text('{"records": []}')
    (tmp_path / "parse_ledger.json").symlink_to("ledger-copy.json")
    (tmp_path / "result.json").write_text(json.dumps(_result(schedule_d={"line_16": 5000})))
    _prepare_export(tmp_path)
    for gate in receipt.REQUIRED_GATES:
        receipt.record(tmp_path, gate, receipt.PASS)
    assert receipt.verify(tmp_path).valid
    filing = receipt.verify(tmp_path, for_filing=True)
    assert not any("parse_ledger.json" in reason for reason in filing.reasons), filing.reasons


def test_excess_social_security_needs_the_payment_review():
    """Nothing compares the excess with W-2 box 4, and it was excluded here."""
    items = _inputs({"line_31_schedule3_part2": 4000, "schedule_3_line_11_excess_ss": 4000})
    assert items["input.payments"] is True


def test_two_social_security_w2s_for_one_employee_require_the_wage_base():
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    first = tie_out.LedgerRecord("first", "documents/w2-a.pdf", "W-2", "Employer A", "primary",
                                 (("ss_wages", 1000),), None)
    other = tie_out.LedgerRecord("second", "documents/w2-b.pdf", "W-2", "Employer B", "primary",
                                 (("ss_wages", 1000),), None)
    spouse = tie_out.LedgerRecord("spouse", "documents/w2-c.pdf", "W-2", "Employer C", "spouse",
                                  (("ss_wages", 1000),), None)
    result = {"meta": {"tax_year": 2025, "filing_status": "MFJ"}, "form_1040": {}}
    law = {"tax_year": 2025}
    expected = "federal.social_security.wage_base: required covered-year figure is missing."
    assert expected in filing_issues(result, {}, law, ledger=[first, other])
    assert expected not in filing_issues(result, {}, law, ledger=[first, spouse])


def test_railroad_tax_source_requires_the_manual_combined_payment_review():
    record = tie_out.LedgerRecord("rrta", "documents/rrta-w2.pdf", "W-2", "Railroad", "primary",
                                  (("rrta_tier1_tax_withheld", 2000), ("rrta_compensation", 33000)), None,
                                  source_sha256="a" * 64,
                                  source_form={"employer_ein": "12-0000001"})
    result = {"meta": {"filing_status": "Single"}, "form_1040": {}}
    inputs = material_evidence._required_filing_inputs(result, {}, _LAW_2025, ledger=[record])
    assert inputs["input.payments"] is False   # A reviewed inapplicable credit is legitimate.
    law = {"federal": {"social_security": {"wage_base": 176100, "employee_rate": 0.062}}}

    def checked(records, claimed, reviewed=True):
        sources = {record.file: record.source_sha256 for record in records} if reviewed else None
        return tie_out._excess_ss_checks(
            records, {"form_1040": {"schedule_3_line_11_excess_ss": claimed}}, {}, law,
            employer_sources=sources)
    # Tier 1 tax shares the Social Security base and rate: $2,000 withheld
    # leaves no combined excess, so a claimed $400 is refused.
    assert checked([record], 400)
    # A second railroad employer: $12,000 withheld less the $10,918.20 maximum.
    second = tie_out.LedgerRecord("rrta-2", "documents/rrta-w2-2.pdf", "W-2", "Short Line", "primary",
                                  (("rrta_tier1_tax_withheld", 10000), ("rrta_compensation", 162000)), None,
                                  source_sha256="b" * 64,
                                  source_form={"employer_ein": "12-0000002"})
    assert not checked([record, second], 1081.80)
    assert any("input.excess_ss_employers" in issue for issue in checked([record, second], 1081.80, False))
    assert checked([record, second], 1081.81)


_SS_LAW = {"federal": {"social_security": {"wage_base": 176100, "employee_rate": 0.062}}}


def _ss_w2(doc_id, payer, person, wages, withheld, *, employer_ein):
    return tie_out.LedgerRecord(doc_id, f"documents/{doc_id}.pdf", "W-2", payer, person,
                                (("ss_wages", wages), ("ss_tax_withheld", withheld)), None,
                                source_sha256=sha256(doc_id.encode()).hexdigest(),
                                source_form={"employer_ein": employer_ein})


def _line_11(records, claimed, status="MFJ", profile=None, *, employer_sources=None):
    return tie_out._excess_ss_checks(
        records, {"meta": {"filing_status": status},
                  "form_1040": {"schedule_3_line_11_excess_ss": claimed}}, profile or {}, _SS_LAW,
        employer_sources=employer_sources)


def test_a_spouses_railroad_tax_leaves_the_other_spouses_credit_checked():
    # Two employers for the primary: $12,400 withheld less $10,918.20.
    primary = [_ss_w2("a", "Alpha", "primary", 100000, 6200, employer_ein="12-0000001"),
               _ss_w2("b", "Beta", "primary", 100000, 6200, employer_ein="12-0000002")]
    railroad = tie_out.LedgerRecord("rr", "documents/rr.pdf", "W-2", "Railroad", "spouse",
                                    (("rrta_tier1_tax_withheld", 2000),), None,
                                    source_form={"employer_ein": "12-0000003"})
    reviewed = {record.file: record.source_sha256 for record in primary}
    assert not _line_11([*primary, railroad], 1481.80, employer_sources=reviewed)
    # With the EIN recorded, the bound (one employer, none) refuses it.
    assert any("upper bound" in issue
               for issue in _line_11([*primary, railroad], 5000, employer_sources=reviewed))


@pytest.mark.parametrize("person,status", [("joint", "MFJ"), ("spouse", "Single")])
def test_railroad_only_w2_requires_an_employee_on_this_return(person, status):
    forms = [tie_out.LedgerRecord(
        doc_id, f"documents/{doc_id}.pdf", "W-2", payer, person,
        (("rrta_tier1_tax_withheld", 6200),), None, source_form={"employer_ein": ein})
        for doc_id, payer, ein in (("rr", "Railroad", "12-0000001"), ("sl", "Short Line", "12-0000002"))]
    assert any("needs the employee" in issue for issue in _line_11(forms, 1481.80, status=status))


def test_one_employer_under_two_names_is_one_employer():
    # A payroll change: "Acme" and "Acme Inc" are one employer, whose own
    # over-withholding the employer refunds. No credit.
    forms = [_ss_w2("a", "Acme", "primary", 150000, 9300, employer_ein="12-0000001"),
             _ss_w2("b", "Acme Inc", "primary", 50000, 3100, employer_ein="12-0000001")]
    assert not _line_11(forms, 0, status="Single")
    assert _line_11(forms, 1481.80, status="Single")


@pytest.mark.parametrize("status,profile", [("MFS", {}), (None, {}), ("MFJ", {"filing_status": "MFS"})])
def test_a_spouses_w2s_support_no_credit_off_a_joint_return(status, profile):
    forms = [_ss_w2("a", "Alpha", "spouse", 100000, 6200, employer_ein="12-0000001"),
             _ss_w2("b", "Beta", "spouse", 100000, 6200, employer_ein="12-0000002")]
    assert _line_11(forms, 1481.80, status=status, profile=profile)


@pytest.mark.parametrize(("profile", "method", "amount", "accepted"), [
    ({}, "standard", 30000, True),
    ({"ca_exemptions": {"primary_blind": True}}, "standard", 30000, False),
    ({"ca_exemptions": {"spouse_can_be_claimed": True}}, "standard", 30000, False),
    ({}, "standard_worksheet", 0, False),                                   # the AA113 zero
    ({}, "standard_worksheet", 32000, False),                               # no fact needs it
    ({"flags": {"age_65_plus_primary": True}}, "standard_worksheet", 31600, True),
    ({"flags": {"age_65_plus_primary": True}}, "standard_worksheet", 30000, False),
    ({"ca_exemptions": {"primary_can_be_claimed": True}}, "standard_worksheet", 4450, True),
    ({"ca_exemptions": {"primary_can_be_claimed": True}}, "standard_worksheet", 31000, False),
])
def test_the_deduction_election_follows_the_profile_facts(profile, method, amount, accepted):
    result = {"meta": {"filing_status": "MFJ"}, "form_1040": {"line_12_standard_deduction": amount}}
    law = {"federal": {**_LAW_2025["federal"], "additional_standard_deduction": {"married": 1600, "unmarried": 2000}}}
    problem = material_evidence._deduction_problem(result, {"filing_status": "MFJ", **profile}, law, method)
    assert (problem == "") is accepted, problem


def _captured(form, items, *, worksheet=b"reviewed worksheet", sections=None, law_data=None, extra_sources=(), profile=None):
    result = json.dumps({"meta": {"tax_year": 2025, "filing_status": "MFJ"}, "form_1040": form,
                         **(sections or {})}).encode()
    profile = json.dumps({"filing_status": "MFJ", "tax_year": 2025, **(profile or {})}).encode()
    law = json.dumps(_LAW_2025 if law_data is None else law_data).encode()
    digests = {"result.json": receipt._sha256(result), "taxpayer_profile.json": receipt._sha256(profile),
               "tax_law_2025.json": receipt._sha256(law), "reviews/worksheet.json": receipt._sha256(worksheet)}
    digests.update({name: receipt._sha256(name.encode()) for name in extra_sources})
    built = {key: dict(item, inputs={name: digests[name] for name in item.pop("names")})
             for key, item in items.items()}
    evidence = json.dumps({"version": 1, "items": built}).encode()
    return {"result.json": result, "taxpayer_profile.json": profile, "tax_law_2025.json": law,
            material_evidence.FILENAME: evidence}


_ALL = ["result.json", "taxpayer_profile.json", "tax_law_2025.json"]


def _deduction(**extra):
    return {"input.deduction_election": {"label": "Form 1040 line 12 deduction election", "outcome": "reviewed",
                                         "deduction_method": "standard", "names": list(_ALL), **extra}}


@pytest.mark.parametrize("section,line", [("california_540", "line_75"),
                                         ("california_540nr", "line_87")])
@pytest.mark.parametrize("agi,amount,outcome,message", [
    (32900, 0, None, "Open material item: FTB 3514"),
    (32901, 0, None, None),
    (40000, 300, "reviewed", "covered-year limits rule out"),
    (30000, 300, "computed", "Record the FTB 3514 outcome as reviewed"),
    (30000, 300, "not_applicable", "still reports an applicable amount"),
    (30000, 0, "reviewed", None),
    (30000, 300, "reviewed", None),
])
def test_ca_family_credit_outcome_controls_filing(section, line, agi, amount, outcome, message):
    items = _deduction()
    if outcome is not None:
        items[_CA_CREDIT_ITEM] = {"label": "FTB 3514", "outcome": outcome,
                                  "names": [*_ALL, "reviews/worksheet.json"]}
    captured = _captured({"line_11_agi": agi, "line_12_standard_deduction": 30000}, items,
                         sections={section: {"computed_tax_year": 2025, line: amount}},
                         law_data=_CA_CREDIT_LAW)
    issues = [issue for issue in material_evidence.filing_input_issues(captured) if "FTB 3514" in issue]
    if message is None:
        assert not issues
    else:
        assert any(message in issue for issue in issues)


@pytest.mark.parametrize("variant,section,line", [("540", "california_540", "line_76"),
                                                ("540NR", "california_540nr", "line_86")])
def test_ca_family_credit_claim_lists_ftb_3514_attachment(variant, section, line):
    computed = {"ca_standard_deduction": 5706} if variant == "540" else {
        "allocation_review_current": True}
    result = {"meta": {"tax_year": 2025, "ca_return_type": variant},
              section: {"computed_tax_year": 2025, "ca_amount_owed": 0, line: 300, **computed}}
    assert any("attach the completed FTB 3514" in item for item in FP.attachment_checklist(result))
    result[section][line] = 0
    assert not any("FTB 3514" in item for item in FP.attachment_checklist(result))


def test_the_ftb_3514_outcome_cannot_be_recorded_as_computed(tmp_path):
    """Nothing in the engine computes these credits."""
    with pytest.raises(material_evidence.MaterialEvidenceError, match="record the FTB 3514 outcome as reviewed"):
        material_evidence.record(tmp_path, _CA_CREDIT_ITEM, "FTB 3514", "computed", ["result.json"])
    assert not (tmp_path / material_evidence.FILENAME).exists()


_GIFT_REVIEW = "input.charitable_substantiation"
_GIFT_LAW = {"federal": {**_LAW_2025["federal"], "charitable_substantiation": {
    "acknowledgment_minimum": 250, "form_8283_threshold": 500, "qualified_appraisal_threshold": 5000,
    "poor_condition_threshold": 500, "vehicle_acknowledgment_threshold": 500}}}


def _itemized_gifts(cash, noncash, rows=()):
    return {"use_itemized": True, "itemized_total": 35000, "charitable_deductible": cash + noncash,
            "inputs": {"charitable_cash": cash, "charitable_noncash": noncash},
            "charitable_substantiation": list(rows)}


def _gift_issues(schedule, sources=(), *, outcome="reviewed", law=_GIFT_LAW, **sections):
    captured = _captured({"line_12_standard_deduction": 35000}, {
        _GIFT_REVIEW: {"label": "Gift evidence", "outcome": outcome,
                       "names": [*_ALL, "reviews/worksheet.json", *sources]},
        **_deduction(deduction_method="itemized", names=[*_ALL, "reviews/worksheet.json"]),
    }, sections={"schedule_a": schedule, **sections}, law_data=law, extra_sources=sources)
    return [issue for issue in material_evidence.filing_input_issues(captured)
            if "Schedule A charitable substantiation" in issue]


def test_itemized_cash_gift_needs_its_bound_acknowledgment_at_the_threshold():
    acknowledgment = "reviews/cash-gift.json"
    schedule = _itemized_gifts(250, 0, [{"kind": "cash", "amount": 250, "acknowledgment_ref": acknowledgment}])
    assert any("still reports an applicable amount" in issue for issue in _gift_issues(schedule, outcome="not_applicable"))
    assert any("written acknowledgment for charitable gift #1" in issue for issue in _gift_issues(schedule))
    assert not _gift_issues(schedule, [acknowledgment])


def test_listed_stock_over_the_threshold_needs_form_8283_without_appraisal():
    acknowledgment = "reviews/stock-gift.json"
    schedule = _itemized_gifts(0, 6000, [
        {"kind": "publicly_traded_securities", "amount": 6000, "acknowledgment_ref": acknowledgment},
    ])
    assert not _gift_issues(schedule, [acknowledgment])
    result = _result(schedule_a=schedule)
    assert any(item["sequence"] == "36" for item in FP.assembly_order(result, tax_law=_GIFT_LAW))
    assert any("Form 8283" in item for item in FP.attachment_checklist(result, tax_law=_GIFT_LAW))
    result["schedule_a"] = _itemized_gifts(0, 500)
    assert all(item["sequence"] != "36" for item in FP.assembly_order(result, tax_law=_GIFT_LAW))


def test_similar_noncash_gifts_are_grouped_across_recipients_for_appraisal():
    first, second, appraisal = "reviews/first.json", "reviews/second.json", "reviews/appraisal.json"
    rows = [{"kind": "noncash", "property_type": "other", "amount": 3000, "similar_group": "books", "acknowledgment_ref": ref,
             "appraisal_ref": appraisal} for ref in (first, second)]
    schedule = _itemized_gifts(0, 6000, rows)
    issues = _gift_issues(schedule, [first, second])
    assert sum("qualified appraisal" in issue for issue in issues) == 2
    assert not _gift_issues(schedule, [first, second, appraisal])
    assert any("Reconcile the gift inventory" in issue
               for issue in _gift_issues(_itemized_gifts(0, 9000, rows), [first, second, appraisal]))


def _vintage(category, used, *, origin=2024):
    return {"as_of_year": 2025, "entries": [{"origin_year": origin, "category": category, "used_this_year": used,
                                             "source_ref": "prior-worksheet"}]}


def _lists_form_8283(schedule):
    result = _result(schedule_a=schedule)
    listed = any(item["sequence"] == "36" for item in FP.assembly_order(result, tax_law=_GIFT_LAW))
    assert listed == any("Form 8283" in line for line in FP.attachment_checklist(result, tax_law=_GIFT_LAW))
    return listed


def test_carryover_alone_or_a_standard_deduction_needs_no_current_gift_review():
    """A carryover's evidence stays with its vintage, so no current-year item.
    Form 8283's "When To File" still asks for the form "for any carryover
    year described in section 170(d)" when a noncash vintage is deducted."""
    carryover = _itemized_gifts(0, 0) | {"charitable_deductible": 3000,
                                         "charitable_ledger": _vintage("noncash_appreciated_public", 3000)}
    standard = _itemized_gifts(1000, 1000) | {"use_itemized": False}
    for schedule in (carryover, standard):
        assert _GIFT_REVIEW not in _inputs({}, schedule_a=schedule)
    assert _lists_form_8283(carryover)
    assert not _lists_form_8283(standard)
    for category in ("noncash_other", "conservation"):
        assert _lists_form_8283(carryover | {"charitable_ledger": _vintage(category, 3000)})
    # Cash, an unused vintage, this year's own entry, or a standard-deduction
    # absorption is not a noncash deduction carried into this year.
    for ledger in (_vintage("cash_public", 3000), _vintage("noncash_other", 0),
                   _vintage("noncash_other", 3000, origin=2025)):
        assert not _lists_form_8283(carryover | {"charitable_ledger": ledger})
    assert not _lists_form_8283(carryover | {"use_itemized": False})


def test_similar_property_groups_ignore_case_and_spacing():
    """Similar items are "of the same general category or type" (Form 8283
    instructions): a label's spelling must not split one group in two."""
    first, second = "reviews/first.json", "reviews/second.json"
    rows = [{"kind": "noncash", "property_type": "other", "amount": 3000, "similar_group": group, "acknowledgment_ref": ref}
            for group, ref in (("used books", first), (" Used  BOOKS ", second))]
    issues = _gift_issues(_itemized_gifts(0, 6000, rows), [first, second])
    assert sum("qualified appraisal" in issue for issue in issues) == 2, issues
    rows[1]["similar_group"] = "paintings"
    assert not _gift_issues(_itemized_gifts(0, 6000, rows), [first, second])


def test_a_vehicle_sold_by_the_donee_needs_its_1098c_and_no_appraisal():
    """Form 8283 Section A takes "A vehicle ... if your deduction for the
    vehicle is limited to the gross proceeds from its sale and you obtained a
    contemporaneous written acknowledgment" even over $5,000, and the return
    attaches the Form 1098-C."""
    form_1098c, bank = "reviews/1098-c.json", "reviews/bank.json"
    vehicle = {"kind": "vehicle_sold_by_donee", "amount": 7000, "gross_proceeds": 7000, "fair_market_value": 7000,
               "acknowledgment_ref": form_1098c}
    schedule = _itemized_gifts(0, 7000, [vehicle])
    assert not _gift_issues(schedule, [form_1098c])
    assert any("Bind the Form 1098-C" in issue for issue in _gift_issues(schedule, [bank]))
    # The acknowledgment is the exemption's condition at any amount. The sale
    # price decides the class: 900 with a deduction limited to a 450 basis stays,
    # at the threshold or less the donor deducts up to it, and no more is
    # deductible than the car was worth, whatever an auction brought.
    for amount, proceeds, value, issue in (
            (450, 900, 900, None), (900, 900, 1000, None), (900.01, 900, 1000, "gross_proceeds or less"), (900, 900, 899, "fair_market_value or less"),
            (450, 500, 900, "vehicle_at_market_value"), (7000, 300, 900, "vehicle_at_market_value"),
            (450, None, 900, "Record as gross_proceeds"), (450, "900", 900, "Record as gross_proceeds"),
            (450, True, 900, "Record as gross_proceeds"), (450, 900, None, "as fair_market_value"),
            (450, 900, "900", "as fair_market_value")):
        sold = {"kind": "vehicle_sold_by_donee", "amount": amount, "source_ref": bank, "gross_proceeds": proceeds,
                "fair_market_value": value}
        issues = _gift_issues(_itemized_gifts(0, amount, [sold]), [bank])
        assert any("Bind the Form 1098-C" in found for found in issues)
        assert len(issues) == (2 if issue else 1) and (issue is None or any(issue in found for found in issues)), proceeds
    result = _result(schedule_a=schedule)
    assert any(item["sequence"] == "36" for item in FP.assembly_order(result, tax_law=_GIFT_LAW))
    assert any("Form 1098-C" in line for line in FP.attachment_checklist(result, tax_law=_GIFT_LAW))
    used = vehicle | {"kind": "noncash", "property_type": "vehicle_at_market_value",
                      "similar_group": "vehicles", "appraisal_ref": "reviews/appraisal.json",
                      "vehicle_exception": "significant_use"}
    schedule = _itemized_gifts(0, 7000, [used])
    assert any("qualified appraisal" in issue for issue in _gift_issues(schedule, [form_1098c]))
    assert any("Bind the Form 1098-C" in issue for issue in _gift_issues(schedule, [used["appraisal_ref"]]))
    assert not _gift_issues(schedule, [form_1098c, used["appraisal_ref"]])
    for exception in (None, "sold", ["needy_person"]):
        assert any("exception Form 1098-C states" in issue for issue in _gift_issues(
            _itemized_gifts(0, 7000, [used | {"vehicle_exception": exception}]), [form_1098c, used["appraisal_ref"]]))
    assert not _gift_issues(_itemized_gifts(0, 500, [used | {"amount": 500, "vehicle_exception": None}]), [form_1098c])
    # Sold for 150 and worth 200: the threshold allows 500 and the value 200.
    for amount, value, issue in ((200, 200, None), (500, 200, "to its fair_market_value or less"),
                                 (500, None, "as fair_market_value"), (500, "900", "as fair_market_value")):
        issues = _gift_issues(_itemized_gifts(0, amount, [used | {"amount": amount, "fair_market_value": value}]), [form_1098c])
        assert (not issues) if issue is None else [i for i in issues if issue in i]
    assert any("Form 1098-C" in line for line in FP.attachment_checklist(_result(schedule_a=schedule),
                                                                          tax_law=_GIFT_LAW))
    # A draft with no fetched limits is still reminded; a small vehicle needs none.
    assert any("Form 1098-C" in line for line in FP.attachment_checklist(_result(schedule_a=schedule), tax_law={}))
    small = _itemized_gifts(0, 500, [used | {"amount": 500}])
    assert not any("Form 1098-C" in line for line in FP.attachment_checklist(_result(schedule_a=small),
                                                                             tax_law=_GIFT_LAW))


def test_household_exception_is_per_item_and_needs_a_bound_appraisal():
    # Pub 526 (2025) pp. 11 and 33. Only a single item over the limit qualifies.
    letter, appraisal = "reviews/letter.json", "reviews/appraisal.json"
    row = dict(kind="noncash", similar_group="chairs", acknowledgment_ref=letter, amount=501,
               appraisal_ref=appraisal)
    schedule = _itemized_gifts(0, 501, [row])
    assert any("classification" in issue for issue in _gift_issues(schedule, [letter]))
    row.update(property_type="household_or_clothing", good_used_condition=1)
    assert any("condition" in issue for issue in _gift_issues(schedule, [letter]))
    row.update(good_used_condition=True)
    assert not _gift_issues(schedule, [letter])
    row.update(good_used_condition=False)
    assert any("is one item" in issue for issue in _gift_issues(schedule, [letter, appraisal]))
    row.update(individual_item=True)
    assert any("qualified appraisal" in issue for issue in _gift_issues(schedule, [letter]))
    assert not _gift_issues(schedule, [letter, appraisal])
    assert any("Form 8283 Section B" in line for line in FP.attachment_checklist(
        _result(schedule_a=schedule), tax_law=_GIFT_LAW))
    pair = _itemized_gifts(0, 1000, [dict(row, amount=500), dict(row, amount=500)])
    assert sum("Remove charitable gift" in issue for issue in _gift_issues(pair, [letter, appraisal])) == 2


def test_a_california_only_itemizer_is_told_to_keep_the_gift_documents():
    # The gate held the package for both documents, and no checklist named them.
    ca = ("california_540", "schedule_ca_itemized")
    vehicle = dict(kind="noncash", property_type="vehicle_at_market_value", amount=3000, fair_market_value=3000)
    sofa = dict(kind="noncash", property_type="household_or_clothing", good_used_condition=False, amount=900)
    chair = dict(sofa, good_used_condition=True)
    art = dict(kind="noncash", property_type="other", similar_group="art", amount=501)
    for row, federal, reminded in ((vehicle, False, True), (sofa, False, True), (dict(sofa, amount=400), False, True),
                                   (dict(chair, amount=400), False, False), (art, False, True), (art, True, False),
                                   (vehicle, True, False)):
        schedule = _itemized_gifts(0, row["amount"], [row]) | {"use_itemized": federal}
        result = _result(schedule_a=schedule, **{ca[0]: {"ca_total_tax": 1}, ca[1]: {
            "use_itemized": True, "charitable_inputs": schedule["inputs"]}})
        lines = FP.attachment_checklist(result, tax_law=_GIFT_LAW)
        assert any("CA itemized gifts the federal return does not deduct" in line for line in lines) is reminded, row
        assert any("Attach Copy B of each Form 1098-C" in line for line in lines) is (federal and row is vehicle)


def test_a_small_gift_may_rest_on_its_acknowledgment():
    letter = "reviews/letter.json"
    schedule = _itemized_gifts(100, 0, [{"kind": "cash", "amount": 100, "acknowledgment_ref": letter}])
    assert not _gift_issues(schedule, [letter])
    [issue] = [issue for issue in _gift_issues(schedule) if "supporting record for charitable gift #1" in issue]
    assert "`source_ref`" in issue and "--input" in issue


@pytest.mark.parametrize("federal, state, reminded", [
    # Each return's own ledger, and California's only where it alone deducts one.
    (True, True, False), (True, False, False), (False, True, True), (False, False, False)])
@pytest.mark.parametrize("both_itemize", [True, False])
def test_a_california_noncash_carryover_keeps_its_form_8283(federal, state, reminded, both_itemize):
    ledger = {"as_of_year": 2025, "entries": [
        {"category": "noncash_other", "origin_year": 2023, "used_this_year": 2000}]}
    used_up = {"as_of_year": 2025, "entries": []}
    result = _result(schedule_a={"use_itemized": federal or both_itemize, "inputs": {},
                                 "charitable_ledger": ledger if federal or not both_itemize else used_up},
                     california_540={"ca_total_tax": 1},
                     schedule_ca_itemized={"use_itemized": state or both_itemize,
                                           "charitable_ledger": ledger if state or not both_itemize else used_up})
    lines = FP.attachment_checklist(result, tax_law=_GIFT_LAW)
    assert any("CA itemized gifts the federal return does not deduct" in line for line in lines) is reminded
    assert FP.form_8283_required(result, _GIFT_LAW) is federal


def test_each_vehicle_row_needs_the_vehicle_threshold():
    from agents.lib.tax_computations.federal.applicable_law import _federal_figures

    figure = "federal.charitable_substantiation.vehicle_acknowledgment_threshold"
    for row, needed in (({"kind": "vehicle_sold_by_donee"}, True), ({"kind": "cash", "property_type": "vehicle_at_market_value"}, False),
                        ({"kind": "noncash", "property_type": "vehicle_at_market_value"}, True),
                        ({"kind": "noncash", "property_type": ["vehicle"]}, False)):
        schedule = _itemized_gifts(0, 700, [row | {"amount": 700}])
        assert (figure in _federal_figures({"form_1040": {}, "schedule_a": schedule}, {}, {}, 2025, "mfj")) is needed, row


def test_a_california_only_itemizer_substantiates_the_same_gifts():
    """Schedule CA (540) Part II column A is the federal Schedule A, adjusted
    only for the differences its instructions list; substantiation is not one."""
    from agents.lib.tax_computations.federal.applicable_law import _federal_figures

    letter = "reviews/letter.json"
    federal = _itemized_gifts(9000, 0, [{"kind": "cash", "amount": 9000, "acknowledgment_ref": letter}])
    federal |= {"use_itemized": False, "charitable_deductible": 0}
    ca = {"use_itemized": True, "itemized_total": 20000, "charitable_deductible": 9000}
    assert _GIFT_REVIEW in _inputs({}, schedule_a=federal, schedule_ca_itemized=ca)
    fields = _federal_figures({"form_1040": {}, "schedule_a": federal, "schedule_ca_itemized": ca}, {}, {}, 2025, "mfj")
    assert "federal.charitable_substantiation.acknowledgment_minimum" in fields
    assert any("written acknowledgment for charitable gift #1" in issue
               for issue in _gift_issues(federal, schedule_ca_itemized=ca))
    assert not _gift_issues(federal, [letter], schedule_ca_itemized=ca)
    unrecorded = {"use_itemized": False, "inputs": {}}
    assert any("separately from carryovers" in issue
               for issue in _gift_issues(unrecorded, schedule_ca_itemized=ca))
    assert _GIFT_REVIEW not in _inputs({}, schedule_a=federal, schedule_ca_itemized=ca | {"use_itemized": False})
    # Itemizing on both, the inventory is the federal one, though California
    # recorded fewer gifts (the College Access Tax Credit subtraction).
    both = federal | {"use_itemized": True, "charitable_deductible": 9000}
    fewer = ca | {"charitable_inputs": {"charitable_cash": 8000, "charitable_noncash": 0}, "charitable_deductible": 8000}
    assert not _gift_issues(both, [letter], schedule_ca_itemized=fewer)


def test_gift_review_needs_fetched_limits_and_a_reviewed_outcome():
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    letter = "reviews/letter.json"
    schedule = _itemized_gifts(1000, 0, [{"kind": "cash", "amount": 1000, "acknowledgment_ref": letter}])
    assert any(issue.endswith("Fetch the covered-year charitable substantiation limits.")
               for issue in _gift_issues(schedule, [letter], law=_LAW_2025))
    assert any(issue.endswith("Record the gift inventory and its evidence as reviewed.")
               for issue in _gift_issues(schedule, [letter], outcome="computed"))
    missing = [f"federal.charitable_substantiation.{key}: required covered-year figure is missing."
               for key in ("acknowledgment_minimum", "form_8283_threshold", "qualified_appraisal_threshold")]
    result = {"meta": {"tax_year": 2025, "filing_status": "MFJ"}, "form_1040": {}, "schedule_a": schedule}
    profile = {"filing_status": "MFJ", "tax_year": 2025}
    assert set(missing) <= set(filing_issues(result, profile, _LAW_2025))
    assert not set(missing) & set(filing_issues(result, profile, _GIFT_LAW | {"tax_year": 2025}))
    assert not set(missing) & set(filing_issues(dict(result, schedule_a=schedule | {"use_itemized": False}),
                                                profile, _LAW_2025))


def test_zero_gift_inputs_cannot_clear_a_deduction_without_a_carryover_ledger():
    schedule = _itemized_gifts(0, 0) | {"charitable_deductible": 3000}
    assert _GIFT_REVIEW in _inputs({}, schedule_a=schedule)
    assert any("current cash and noncash gifts separately from carryovers" in issue for issue in _gift_issues(schedule))


def test_form_1116_filing_review_binds_each_category_source():
    form = {"line_12_standard_deduction": 30000}
    review = {"categories": [{"source_ref": "reviews/worksheet.json"}]}
    sections = {"form_1116_ftc": {"method": "form_1116", "review": review}}
    item = {"label": "Form 1116 and Schedule B workpapers", "outcome": "reviewed",
            "names": [*_ALL, "reviews/worksheet.json"]}
    items = {**_deduction(), material_evidence.FORM_1116_ITEM: dict(item)}
    assert material_evidence.filing_input_issues(_captured(form, items, sections=sections)) == []
    items = {**_deduction(), material_evidence.FORM_1116_ITEM: dict(item, outcome="computed")}
    issues = material_evidence.filing_input_issues(_captured(form, items, sections=sections))
    assert any("each separate category" in issue for issue in issues), issues
    review["categories"].append({"source_ref": "reviews/unbound.json"})
    items = {**_deduction(), material_evidence.FORM_1116_ITEM: dict(item)}
    issues = material_evidence.filing_input_issues(_captured(form, items, sections=sections))
    assert any("each separate category" in issue for issue in issues)


@pytest.mark.parametrize("field, item, line, total", [
    ("line_10_adjustments", "input.adjustments", "24z", "line_10_adjustments"),
    ("schedule_3_lines_4_to_7_other_credits", "input.nonrefundable_credits", "5a", "line_20_schedule3_line8"),
    ("schedule_3_line_10_extension_payment", "input.payments", "10", "line_31_schedule3_part2"),
    ("schedule_3_lines_12_to_14_other_payments", "input.payments", "13z", "line_31_schedule3_part2")])
def test_a_typed_part_of_schedule_1_or_3_names_its_paper(field, item, line, total):
    """A review with a worksheet of zeros supported a payment of 3,400, and the refund grew by it."""
    paper, section = "reviews/worksheet.json", "schedule_1_support" if item == "input.adjustments" else "schedule_3_support"
    items = {**_deduction(), item: {"label": "Worksheets", "outcome": "reviewed", "names": [*dict.fromkeys((*_ALL, "parse_ledger.json", paper))]}}

    def issues(*rows, claimed=3400):
        form = {"line_12_standard_deduction": 30000, total: claimed, field: claimed}
        captured = _captured(form, copy.deepcopy(items), sections={section: {"rows": list(rows)}}, extra_sources=("parse_ledger.json",))
        return " ".join(material_evidence.filing_input_issues(captured))
    row = {"line": line, "amount": 3400, "source_ref": paper}
    assert issues(row) == "" and issues({**row, "amount": 3400.4}) == ""
    assert issues({**row, "amount": 3000}, {**row, "amount": 400}) == ""
    for wrong in ((), ({**row, "line": "25"},), ({**row, "amount": 0},), (row, {**row, "amount": 3000})):
        assert f"{field} is 3,400.00" in issues(*wrong)
    assert "has no source_ref that this review names" in issues({**row, "source_ref": "reviews/other.json"})
    assert "has no source_ref that this review names" in issues({**row, "source_ref": "result.json"}), "the return is no paper"
    assert "has no source_ref that this review names" in issues({**row, "source_ref": "parse_ledger.json"})
    for amount in (-400, None, "400", True, float("nan")):
        assert "needs an amount of zero or more" in issues(row, {**row, "amount": amount}), amount
    assert "needs an amount of zero or more" in issues({"line": line})
    # The same row twice doubled the money, and the review of its paper covered both.
    assert "twice from the same paper" in issues(row, row, claimed=6800) and "twice from the same paper" in issues(row, {**row, "line": f" {line} "}, claimed=6800)
    assert issues(row, {**row, "amount": 0}, {**row, "amount": 0}) == ""
    # The rows show the money, and the return lost it.
    for lost in (0, None):
        assert f"3,400.00 for line {line}, and form_1040.{field} has nothing" in issues(row, claimed=lost)
    assert issues({**row, "amount": 0}, claimed=0) == issues({**row, "line": "1"}, claimed=0) == ""
    for same in (line.upper(), f"Line {line}"):
        assert issues({**row, "line": same}) == "" and "has nothing" in issues({**row, "line": same}, claimed=0)
    for unknown in ("27", "22b", "6(e)", None):
        assert "takes no amount on that schedule for 2025" in issues({**row, "line": unknown}, claimed=0)


@pytest.mark.parametrize("line", ["13b", "13B", " 13b ", "Line 13b", "line 13 (b)", "13(b)", "13.b", "Line 13b.", "lines 13b"])
def test_every_spelling_of_a_line_is_the_same_line(line):
    """"13b" beside "Line 13b", from one worksheet, gave 6,800 for a payment of 3,400."""
    assert material_evidence._line_name({"line": line}) == "13b" and material_evidence._form_line({"line": line}) == "13"
    rows = [{"line": name, "amount": 3400, "source_ref": "reviews/sheet.md"} for name in ("13b", line)]
    assert "twice from the same paper" in material_evidence._counted_once(rows, "schedule_3_support")[1]
    rows[1]["line"] = "13"  # both pass in a year whose form is not read yet
    assert "twice from the same paper" in material_evidence._counted_once(rows, "schedule_3_support")[1]
    for other in ("13a", "1", "3"):
        rows[1]["line"] = other
        assert material_evidence._counted_once(rows, "schedule_3_support") == (rows, "")


@pytest.mark.parametrize("year", [2024, 2025])
@pytest.mark.parametrize("section, good, bad", [
    ("schedule_1_support", ["1", "2a", "8a", "8v", "8z", "11", "19a", "21", "23", "24a", "24k", "24z", "26"], ["2", "2b", "8", "8w", "19", "19b", "22", "24", "24l", "24y", "27", "0", "x"]),
    ("schedule_3_support", ["1", "4", "5a", "5b", "6a", "6d", "6f", "6m", "6z", "7", "12", "13a", "13d", "13z", "15"], ["5", "5c", "6", "6e", "6n", "6x", "7a", "13", "13e", "16"])])
def test_an_amount_stands_only_on_a_line_that_the_form_has(year, section, good, bad):
    """Read from the forms of 2024 and 2025: line 22 of Schedule 1 and line 6e of Schedule 3 are "Reserved for future use"."""
    def refused(line, year=year):
        result = {"meta": {"tax_year": year}, "form_1040": {}, section: {"rows": [{"line": line, "amount": 3400, "source_ref": "reviews/sheet.md"}]}}
        return "takes no amount on that schedule" in " ".join(material_evidence._rows_without_their_field(result))
    assert [line for line in good if refused(line)] == [] and [line for line in bad if not refused(line)] == []
    assert not refused("6e" if section == "schedule_3_support" else "22", year=2027), "the form of 2027 is not read yet: only the numbers count"
    assert refused("27", year=2027)
    moved = {"5b": True, "13e": False} if section == "schedule_3_support" else {}
    assert all(refused(line, year=2026) is moved.get(line, False) for line in good + list(moved))
    assert all(refused(line, year=2026) is moved.get(line, True) for line in bad)


def test_a_row_for_a_line_that_schedule_se_works_out_is_deleted():
    """The message said to add the 4,000 to line 10, which holds it already."""
    result = {"form_1040": {"line_10_adjustments": 4000}, "schedule_se": {"computed_tax_year": 2025, "inputs": {"remaining_adjustments": 4000}, "schedule_1_line_16_retirement": 4000},
              "schedule_1_support": {"rows": [{"line": "16", "amount": 4000, "source_ref": "reviews/sep.md"}]}}
    [said] = material_evidence._rows_without_their_field(result)
    assert "Delete the row" in said and "Add it" not in said
    result["schedule_1_support"]["rows"].append({"line": "20", "amount": 500, "source_ref": "reviews/ira.md"})
    assert "Add it there" in material_evidence._rows_without_their_field(result)[0]


@pytest.mark.parametrize("field, item, parts, total_line, total", [
    ("schedule_3_lines_4_to_7_other_credits", "input.nonrefundable_credits", ("6b", "6f"), "7", "line_20_schedule3_line8"),
    ("schedule_3_lines_12_to_14_other_payments", "input.payments", ("13b", "13z"), "14", "line_31_schedule3_part2")])
def test_a_sum_line_of_schedule_3_does_not_count_its_parts_again(field, item, parts, total_line, total):
    """Line 7 adds up 6a to 6z. With both in the rows, one credit of 3,400 lowered the tax by 6,800."""
    paper = "reviews/worksheet.json"
    items = {**_deduction(), item: {"label": "Worksheets", "outcome": "reviewed", "names": [*dict.fromkeys((*_ALL, "parse_ledger.json", paper))]}}

    def issues(claimed, *rows):
        form = {"line_12_standard_deduction": 30000, total: claimed, field: claimed}
        shown = [{"line": line, "amount": amount, "source_ref": paper} for line, amount in rows]
        return " ".join(material_evidence.filing_input_issues(_captured(form, copy.deepcopy(items), sections={"schedule_3_support": {"rows": shown}},
                                                                        extra_sources=("parse_ledger.json",))))
    first, second = parts
    whole = ((first, 3000), (second, 400), (total_line, 3400))
    assert issues(3400, *whole) == issues(3400, *whole[:2]) == issues(3400, whole[2]) == ""
    assert f"{field} is 6,800.00" in issues(6800, *whole)
    assert f"line {total_line} adds up lines" in issues(3400, (first, 3000), (total_line, 3400)) and "adds up lines" in issues(6400, (first, 3000), (total_line, 3400))
    other = "5b" if total_line == "7" else "12"
    assert issues(3900, *whole, (other, 500)) == ""


def _student_loan(claimed, agi, status="Single", law=None, paid_row=True, paid=2500):
    figures = {"single": {"start": 85000, "end": 100000}, "mfj": {"start": 170000, "end": 200000}} if law is None else law  # Rev. Proc. 2024-40
    rows = [{"line": "21", "amount": claimed, "paid": paid, "source_ref": "reviews/loan.md"}] if paid_row else [{"line": "18", "amount": claimed, "source_ref": "reviews/loan.md"}]
    result = {"meta": {"filing_status": status}, "form_1040": {"line_10_adjustments": claimed, "line_11_agi": agi}, "schedule_1_support": {"rows": rows}}
    return material_evidence._typed_part_problem("input.adjustments", result, {"reviews/loan.md"}, {}, {"federal": {"student_loan_phaseout": figures}})


@pytest.mark.parametrize("claimed, agi, status, most", [
    (2500, 82500, "Single", 2500), (2500, 135500, "Single", 0), (1250, 91250, "Single", 1250), (1251, 91250, "Single", 1250), (1256, 91250, "HOH", 1249), (2500, 91250, "QSS", 1041.67),
    (2500, 167500, "MFJ", 2500), (2500, 182500, "MFJ", 1250), (3000, 50000, "Single", 2500), (100, 99900, "Single", 0)])
def test_student_loan_interest_shrinks_with_the_income(claimed, agi, status, most):
    """2,500 x (100,000 - income) / 15,000. The income is AGI with the deduction itself added back. A row of 2,500 at 138,000 passed, and 0 counts."""
    said = _student_loan(claimed, agi, status)
    assert bool(said) is (claimed - most > 2), said
    assert not said or f"at most {most:,.2f} counts" in said


def test_student_loan_interest_that_was_paid_shrinks_and_not_the_cap():
    """1,000 paid at an income of 92,500: half of it counts. Against 2,500 the whole 1,000 passed."""
    assert "at most 500.00 counts" in _student_loan(1000, 91500, paid=1000) and _student_loan(500, 92000, paid=1000) == ""
    assert "at most 1,250.00 counts" in _student_loan(1500, 91000, paid=4000)
    for paid in (None, "1000", -1):
        assert "as `paid` in the row" in _student_loan(500, 92000, paid=paid)
    assert _student_loan(1000, 50000, paid=None) == "" and "at most 0.00" in _student_loan(1000, 138000, paid=None)
    assert "at most 800.00" in _student_loan(1000, 50000, paid=800)


def test_student_loan_interest_needs_its_status_and_its_figures():
    assert "separate return cannot deduct it" in _student_loan(100, 50000, "MFS")
    for law in ({}, {"single": {"start": None, "end": None}}, {"single": {"start": 85000, "end": 85000}}):
        assert "Fetch federal.student_loan_phaseout.single" in _student_loan(100, 50000, law=law)
    assert "Fetch" in _student_loan(100, None)
    assert _student_loan(2500, 138000, paid_row=False) == "", "another line is another matter"


# Pub. 590-A for 2025: 7,000, and 1,000 more from 50. With a plan at work it shrinks from 79,000 to 89,000, 126,000 to 146,000 on a joint return, and
# 236,000 to 246,000 for a spouse who has none.
IRA_LIMITS = {"contribution_limit": 7000, "catch_up_50_plus": 1000, "traditional_deduction_phaseout": {
    "single_covered": {"start": 79000, "end": 89000}, "mfj_covered": {"start": 126000, "end": 146000}, "mfj_spouse_not_covered": {"start": 236000, "end": 246000}}}
NO_PLAN, PLAN = ({"has_employer_retirement_plan": answer, "has_employer_retirement_plan_spouse": False} for answer in (False, True))


def _adjustment(line, claimed, agi=70000, status="Single", flags=NO_PLAN, law=None, dob=("1985-06-07", "1985-06-07"), ledger=(), hsa=None, more=(), pay=200000, **sections):
    rows = [{"line": line, "source_ref": "reviews/a.md", **(row if isinstance(row, dict) else {"amount": row})} for row in (claimed if isinstance(claimed, list) else [claimed])]
    rows += [{"line": name, "amount": amount, "paid": amount, "source_ref": "reviews/b.md"} for name, amount in more]
    result = {"meta": {"filing_status": status, "tax_year": 2025}, "form_1040": {"line_10_adjustments": sum(row["amount"] for row in rows), "line_11_agi": agi, "line_1z_total_wages": pay},
              "schedule_1_support": {"rows": rows}, **sections, **({"form_8889_hsa": {"line_13_hsa_deduction": hsa}} if hsa is not None else {})}
    profile = {"tax_year": 2025, "filing_status": status, "flags": flags, "primary": {"dob": dob[0]}, "spouse": {"dob": dob[1]}}
    law = {"federal": {"ira_limits": IRA_LIMITS, "student_loan_phaseout": {"single": {"start": 85000, "end": 100000}}} if law is None else law}
    return material_evidence._typed_part_problem("input.adjustments", result, {"reviews/a.md", "reviews/b.md"}, profile, law, ledger)


@pytest.mark.parametrize("claimed, case, problem", [
    (7000, {}, ""), (7500, {}, "or Form 5329 taxes it"), (8000, {"dob": ("1975-12-31", None)}, ""), (8000, {"dob": ("1976-01-01", None)}, "at most 7,000.00"), (8000, {"dob": (None, None)}, "record primary.dob"),
    (7000, {"flags": PLAN}, ""), (7000, {"flags": PLAN, "agi": 138000}, "Form 8606 keeps it as own money"),
    # Pay and business profit are the other limit.
    (7000, {"pay": 0}, "has 0.00 of pay"), (7000, {"pay": 6000}, "has 6,000.00 of pay"),
    (7000, {"pay": 1000, "schedule_1_other_income": {"schedule_1_line_3_business_income": 9000}, "schedule_se": {"schedule_1_line_15_deductible_se_tax": 600}}, ""),
    (7000, {"pay": 1000, "schedule_1_other_income": {"schedule_1_line_3_business_income": -9000}}, "has 1,000.00 of pay"), (3500, {"flags": PLAN, "agi": 80500}, ""), (3600, {"flags": PLAN, "agi": 80500}, "at most 3,430.00"),
    (200, {"flags": PLAN, "agi": 88790}, ""), (201, {"flags": PLAN, "agi": 88990}, "at most 0.00"),  # nothing under 200 while a part is left
    # The interest of a student loan is added back.
    (3500, {"flags": PLAN, "agi": 80500, "more": [("21", 2000)]}, "at most 2,100.00"), (7000, {"flags": NO_PLAN, "agi": 500000}, ""),
    # No answer about a plan: it matters only where a plan would lower the deduction.
    (7000, {"flags": {}}, ""), (7000, {"flags": {}, "agi": 138000}, "answer `flags.has_employer_retirement_plan`"), (7500, {"flags": {}, "agi": 138000}, "at most 7,000.00"),
    (14000, {"status": "MFJ"}, "one row for each person"), ([{"amount": 7000, "person": "primary"}, {"amount": 7000, "person": "spouse"}], {"status": "MFJ"}, ""), ([{"amount": 7000, "person": "primary"}, {"amount": 7000, "person": "spouse"}], {"status": "MFJ", "flags": PLAN, "agi": 200000}, "at most 0.00 for primary and 7,000.00 for spouse"),
    (7000, {"status": "MFJ", "flags": PLAN, "agi": 200000}, "one row for each person"), ([{"amount": 7000, "person": "spouse"}], {"status": "MFJ", "flags": PLAN, "agi": 200000}, ""),
    ([{"amount": 7000, "person": "primary"}], {"status": "MFJ", "flags": PLAN, "agi": 200000}, "counts"), ([{"amount": 9000, "person": "primary"}], {"status": "MFJ"}, "counts"),
    (7000, {"status": "MFS", "flags": {**NO_PLAN, "has_employer_retirement_plan_spouse": True}}, "answer `flags.lived_apart_from_spouse_all_year`"),
    (7000, {"status": "MFS", "flags": {**NO_PLAN, "has_employer_retirement_plan_spouse": True, "lived_apart_from_spouse_all_year": True}}, ""),
    (7000, {"law": {}}, "Fetch federal.ira_limits with"), (7000, {"agi": None}, "build the return first"), (7000, {"flags": PLAN, "law": {"contribution_limit": 7000}}, "Fetch federal.ira_limits"),
    (7000, {"flags": PLAN, "law": {"ira_limits": {"contribution_limit": 7000}}}, "traditional_deduction_phaseout"),
    (8000, {"dob": ("1970-01-01", None), "law": {"ira_limits": {"contribution_limit": 7000}}}, "catch_up_50_plus"),
    (8000, {"dob": (None, None), "flags": {**NO_PLAN, "age_50_plus_primary": True}}, ""), (7000, {"dob": ("soon", None)}, "primary.dob")])
def test_an_ira_deduction_has_its_limit(claimed, case, problem):
    """7,000 passed at 138,000 with a plan at work, where 0 counts: a paper that shows a payment supported it."""
    said = _adjustment("20", claimed, **case)
    assert problem in said and bool(said) is bool(problem), said


def test_a_w2_that_shows_a_plan_answers_for_the_person():
    from types import SimpleNamespace
    pay = SimpleNamespace(skipped=None, person="primary", form_type="W-2", key_boxes=(("w2_elective_deferrals", 5000),), form_facts={"retirement_plan": False})
    assert "at most 0.00" in _adjustment("20", 7000, agi=138000, ledger=[pay]) and "at most 0.00" in _adjustment("20", 7000, agi=138000, flags={}, ledger=[pay])
    for change in ({"skipped": "a copy"}, {"person": "spouse"}, {"key_boxes": (("w2_elective_deferrals", 0),)}):
        assert _adjustment("20", 7000, agi=138000, ledger=[SimpleNamespace(**{**vars(pay), **change})]) == ""


def test_box_13_counts_more_than_the_answer():
    """The profile said that there is no plan, and box 13 of the W-2 was checked."""
    from types import SimpleNamespace
    pay = SimpleNamespace(skipped=None, person="primary", form_type="W-2", key_boxes=(), form_facts={"retirement_plan": True})
    said = _adjustment("20", 7000, agi=138000, ledger=[pay])
    assert "at most 0.00" in said and "box 13 of primary" in said and _adjustment("20", 7000, agi=60000, ledger=[pay]) == ""
    for change in ({"skipped": "a copy"}, {"person": "spouse"}, {"form_facts": {"retirement_plan": False}}, {"form_facts": None, "form_type": "W-2G"}):
        assert _adjustment("20", 7000, agi=138000, ledger=[SimpleNamespace(**{**vars(pay), **change})]) == ""


@pytest.mark.parametrize("claimed, status, limit, problem", [
    (300, "Single", None, ""), (600, "Single", None, "fetch federal.educator_expenses.limit"), (3000, "Single", None, "at most 300.00"), (350, "Single", 350, ""), (400, "Single", 350, "at most 350.00"),
    (600, "MFJ", None, "one row for each person"), (700, "MFJ", None, "at most 300.00 for primary and 300.00 for spouse"), (300, "MFJ", None, ""),
    ([{"amount": 300, "person": "primary"}, {"amount": 299, "person": "spouse"}], "MFJ", None, ""), ([{"amount": 600, "person": "primary"}], "MFJ", None, "counts")])
def test_educator_expenses_have_their_limit(claimed, status, limit, problem):
    """3,000 of expenses lowered the income by 3,000."""
    said = _adjustment("11", claimed, status=status, law={"educator_expenses": {"limit": limit}} if limit else {})
    assert problem in said and bool(said) is bool(problem), said
    assert not limit or "fetch" not in said


HSA_LIMITS = {"self_only": 4300, "family": 8550, "catch_up_55_plus": 1000}  # Rev. Proc. 2024-25


@pytest.mark.parametrize("claimed, case, problem", [
    (4000, {"hsa": 4000}, ""), (4000, {"hsa": 4300}, ""), (4000, {"hsa": 1000}, "compute_form_8889"), (4000, {}, "compute_form_8889"), (4000, {"hsa": 4000, "law": {}}, "Fetch federal.hsa_limits"),
    (8550, {}, ""), (10000, {}, "at most 8,550.00"), (5000, {"cover": "self_only"}, "at most 4,300.00"), (5300, {"cover": "self_only", "dob": ("1970-06-07", None)}, ""),
    (5300, {"cover": "self_only", "dob": (None, None)}, ""), (8550, {"employer": 1000}, "at most 7,550.00"), (8600, {"status": "MFJ", "cover": "self_only"}, ""), (9000, {"status": "MFJ"}, "at most 8,600.00")])
def test_an_hsa_deduction_is_that_of_form_8889_and_within_its_limit(claimed, case, problem):
    case = {"hsa": claimed if "cover" in case or "employer" in case or claimed > 4000 else None, "law": {"hsa_limits": HSA_LIMITS}, **case}
    form = {"line_13_hsa_deduction": case.pop("hsa"), "line_1_coverage_type": case.pop("cover", None), "line_9_employer_contributions": case.pop("employer", 0)}
    said = _adjustment("13", claimed, form_8889_hsa=form, **case)
    assert problem in said and bool(said) is bool(problem), said


def test_the_plan_of_an_own_business_is_a_plan_at_work():
    """A SEP of 10,000 and an IRA deduction of 7,000 at 138,000 both passed."""
    own = {"schedule_1_line_16_retirement": 10000, "inputs": {"remaining_adjustments": 17000, "retirement": {"plans": [{"person": "primary"}]}}}
    assert "at most 0.00" in _adjustment("20", 7000, agi=138000, schedule_se=own) and _adjustment("20", 7000, agi=138000, schedule_se={**own, "schedule_1_line_16_retirement": 0}) == ""
    assert "at most 0.00" in _adjustment("20", 7000, agi=138000, more=[("16", 9000)])
    assert "Write `person` in that row" in _adjustment("20", [{"amount": 7000, "person": "spouse"}], agi=200000, status="MFJ", more=[("16", 9000)])


def test_a_copy_of_a_row_is_no_second_person():
    row = {"line": "4", "amount": 100, "source_ref": "a"}
    assert "twice from the same paper" in material_evidence._counted_once([row, {**row, "person": "primary"}], "schedule_3_support")[1]
    assert "twice from the same paper" in material_evidence._counted_once([{**row, "line": "18"}, {**row, "line": "18", "person": "primary"}], "schedule_1_support")[1]


def test_outcome_checks_that_fixtures_cannot_reach():
    form = {"line_12_standard_deduction": 30000, "line_31_schedule3_part2": 500}
    payments = {"label": "Form 1040 and Form 2210 payment worksheets", "outcome": "not_applicable",
                "names": [*_ALL, "reviews/worksheet.json"]}
    issues = material_evidence.filing_input_issues(_captured(form, {**_deduction(), "input.payments": payments}))
    assert any("still reports an applicable amount" in issue for issue in issues), issues
    payments.update(outcome="reviewed", names=list(_ALL))
    issues = material_evidence.filing_input_issues(_captured(form, {**_deduction(), "input.payments": dict(payments)}))
    assert any("Attach the reviewed worksheet" in issue for issue in issues), issues
    stale = _deduction(names=["result.json", "taxpayer_profile.json"])
    issues = material_evidence.filing_input_issues(_captured({"line_12_standard_deduction": 30000}, stale))
    assert any("needs fresh review" in issue for issue in issues), issues
    assert material_evidence.filing_input_issues(_captured({"line_12_standard_deduction": 30000}, _deduction())) == []


def test_a_separate_return_whose_spouse_itemizes_cannot_take_the_standard_deduction():
    result = {"meta": {"filing_status": "MFS"}, "form_1040": {"line_12_standard_deduction": 15000},
              "schedule_a": {"inputs": {"mfs_spouse_itemizes": True}}}
    law = {"federal": {"filing_statuses": {"mfs": {"standard_deduction": 15000}}}}
    assert "spouse itemizes" in material_evidence._deduction_problem(result, {"filing_status": "MFS"}, law, "standard")


@pytest.mark.parametrize("form_type,boxes", [
    # Not named as a W-2: the bound ignores its Tier 1 tax, so the helper's
    # credit can be too low.
    ("Wage and Tax Statement", (("wages", 90000), ("rrta_compensation", 90000), ("rrta_tier1_tax_withheld", 5580))),
    # Tier 1 tax left out as unread, as the parse rule says.
    ("W-2", (("wages", 100000), ("rrta_compensation", 100000))),
    # Only the railroad boxes, under no W-2 name: no box marks it as a W-2.
    ("Wage and Tax Statement", (("rrta_compensation", 100000), ("rrta_tier1_tax_withheld", 6200))),
])
def test_any_rrta_amount_asks_for_the_payments_review(form_type, boxes):
    record = tie_out.LedgerRecord("rr", "documents/rr.pdf", form_type, "Railroad", "primary", boxes, None)
    result = {"meta": {"filing_status": "Single"}, "form_1040": {}}
    assert "input.payments" in material_evidence._required_filing_inputs(result, {}, _LAW_2025, ledger=[record])
    skipped = dataclasses.replace(record, skipped="duplicate")
    assert "input.payments" not in material_evidence._required_filing_inputs(result, {}, _LAW_2025, ledger=[skipped])


def test_railroad_tax_counts_only_on_an_active_w2():
    primary = [_ss_w2("a", "Alpha", "primary", 100000, 6200, employer_ein="12-0000001"),
               _ss_w2("b", "Beta", "primary", 100000, 6200, employer_ein="12-0000002")]
    stray = tie_out.LedgerRecord("int", "documents/int.pdf", "1099-INT", "Bank", "primary",
                                 (("taxable_interest", 10), ("rrta_tier1_tax_withheld", 0.01)), None)
    reviewed = {record.file: record.source_sha256 for record in primary}
    # Checked exactly, not only bounded: the stray amount is no railroad W-2.
    assert all(any("disagrees" in issue for issue in _line_11([*primary, stray], claimed, employer_sources=reviewed))
               for claimed in (1000, 5000))
    assert not _line_11([*primary, stray], 1481.80, employer_sources=reviewed)


# AA122 step 2: the Schedule D Tax Worksheet closes as `computed` where the
# return builder prices it, and stays `reviewed` everywhere else.

_SOURCED_FLAGS = {"sold_depreciated_real_property": False, "has_k1_income": False, "lives_abroad": False}


def _worksheet_issues(outcome, *, flags, attach=False, tax=None, line_16=5728.50):
    form = {"line_12_standard_deduction": 30000, "line_7_capital_gain": 125, "line_16_tax": line_16}
    result = {"meta": {"tax_year": 2025, "filing_status": "MFJ"}, "form_1040": form,
              "schedule_d": {"tax_worksheet_tax": tax}}
    files = {"result.json": json.dumps(result).encode(),
             "taxpayer_profile.json": json.dumps({"filing_status": "MFJ", "tax_year": 2025, "flags": flags}).encode(),
             "tax_law_2025.json": json.dumps(_LAW_2025).encode(), "parse_ledger.json": b'{"records": []}',
             "reviews/worksheet.json": b"reviewed worksheet"}
    digests = {name: receipt._sha256(data) for name, data in files.items()}
    bound = [*_ALL, "parse_ledger.json", *(["reviews/worksheet.json"] if attach else [])]
    items = {"input.deduction_election": {"label": "Deduction", "outcome": "reviewed", "deduction_method": "standard",
                                          "inputs": {name: digests[name] for name in _ALL}},
             material_evidence.SCHEDULE_D_WORKSHEET_ITEM: {"label": "Schedule D Tax Worksheet", "outcome": outcome,
                                                           "inputs": {name: digests[name] for name in bound}}}
    captured = {name: files[name] for name in (*_ALL, "parse_ledger.json")}
    captured[material_evidence.FILENAME] = json.dumps({"version": 1, "items": items}).encode()
    ledger = [tie_out.LedgerRecord("fund", "documents/fund.pdf", "1099-DIV", "Fund", "primary",
                                   (("unrecaptured_section_1250_gain", 125),), None)]
    return [issue for issue in material_evidence.filing_input_issues(captured, ledger=ledger)
            if "Schedule D Tax Worksheet" in issue]


def test_the_worksheet_closes_as_computed_only_where_the_engine_prices_it():
    assert _worksheet_issues("computed", flags=_SOURCED_FLAGS) == []
    sold = {**_SOURCED_FLAGS, "sold_depreciated_real_property": True}
    assert any("Record the worksheet outcome as reviewed." in issue
               for issue in _worksheet_issues("computed", flags=sold))
    # An unanswered K-1 question is not a "no": the engine does not price it.
    assert any("Record the worksheet outcome as reviewed." in issue
               for issue in _worksheet_issues("computed", flags={**_SOURCED_FLAGS, "has_k1_income": None}))


def test_a_reviewed_worksheet_still_binds_its_figure_where_the_engine_does_not():
    sold = {**_SOURCED_FLAGS, "sold_depreciated_real_property": True}
    assert any("Attach the reviewed worksheet" in issue for issue in _worksheet_issues("reviewed", flags=sold))
    assert any("Record the reviewed tax" in issue for issue in _worksheet_issues("reviewed", flags=sold, attach=True))
    assert _worksheet_issues("reviewed", flags=sold, attach=True, tax=5728.50) == []
    # The engine's own figure needs no recorded twin: the builder's gate holds line 16.
    assert _worksheet_issues("reviewed", flags=_SOURCED_FLAGS, attach=True) == []
