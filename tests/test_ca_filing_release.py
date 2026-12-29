"""Exercise the checked California resident filing path without a model."""

import json
import subprocess
from hashlib import sha256

import pytest

from agents.lib import parse_records, parse_utils, receipt
from agents.lib.tax_computations import compute_schedule_a
from agents.lib.workspace import ABANDONED_NAME
from evals import ca_filing_2025 as release
from evals.fixture import _document
from tests.test_misc_income import source as misc_source


# Independent worksheet results. The derivation and source forms are in
# evals/README.md. None of these expectations are computed by the toolkit.
FEDERAL = {
    "line_1a_wages": 138000, "line_7_capital_gain": 4500, "line_11_agi": 142500,
    "line_12_standard_deduction": 15750, "line_15_taxable_income": 126750,
    "line_16_tax": 22862, "line_24_total_tax": 22862, "line_25a_w2_withholding": 24000,
    "line_26_estimated_payments": 0, "line_33_total_payments": 24000,
    "line_35a_refund": 1138, "line_37_amount_owed": 0, "line_38_estimated_tax_penalty": 0,
}
CALIFORNIA = {
    "line_13": 142500, "line_17": 142500, "line_18": 5706, "line_19": 136794,
    "line_31": 9160.48, "line_32": 153, "line_61": 0, "line_64": 9007.48,
    "line_71": 9800, "line_78": 9800, "line_113": 0, "line_114": 0, "line_115": 792.52,
}


@pytest.fixture
def workspace(tmp_path):
    release.make_workspace(tmp_path)
    return tmp_path


def _package(workspace, *args, expected=0):
    return release.run(workspace, "filing_package", "--result", "result.json", *args, expected=expected)


def _told_by_the_person(record, **boxes):
    """Amounts a test adds to a record, which its synthetic document does not print."""
    record["key_boxes"].update(boxes)
    record["read_by_person"] = [*record.get("read_by_person", []), *boxes]


def _save_ledger(workspace, ledger):
    """Through the records, as the parse guide wants. A ledger edited by hand beside other records is refused."""
    for record in ledger["records"]:
        parse_records.write_record(workspace, record)
    parse_records.write_ledger(workspace)


def _assert_ready(workspace, forms=("form_1040", "schedule_d", "california_540")):
    verified = json.loads(release.run(workspace, "receipt", "--for-filing", "--json", subcommand="verify"))
    assert verified["valid"] and not verified["reasons"] and not verified["notes"]
    gates = release.read_json(workspace / receipt.RECEIPT_NAME)["gates"]
    assert {name: entry["outcome"] for name, entry in gates.items()} == dict.fromkeys(receipt.REQUIRED_GATES, "PASS")
    assert "2025 was due April 15, 2026" in verified.pop("filing_dates")[0], "these returns are made after the date"
    package = json.loads(_package(workspace, "--json"))
    assert package["validated"] is True and package["receipt"] == verified, "the package does not carry the late date"
    assert [row["key"] for row in package["assembly_order"]] == list(forms)
    # Each recovery ends in a fresh export of BOTH artifacts, not the package alone.
    assert _pdf_lines(workspace)
    return package


def _assert_lines(actual, expected):
    assert {key: actual[key] for key in expected} == expected


def _pdf_lines(workspace, name="release.pdf"):
    if name == "release.pdf":
        release.run(workspace, "pdf_render", "--result", "result.json", "--out", name)
    pages = parse_utils.extract_pdf_text(str(workspace / name), workspace=str(workspace))
    return set(line for text in pages.values() for line in text.splitlines())


def _assert_refused(workspace, reason):
    assert reason in _package(workspace, expected=2)
    # Every export refuses on its own: the package PDF and the summary PDF too.
    assert reason in _package(workspace, "--pdf", "--out", "denied-package.pdf", expected=2)
    assert reason in release.run(workspace, "pdf_render", "--result", "result.json", "--out", "denied.pdf", expected=2)
    assert not (workspace / "denied.pdf").exists() and not (workspace / "denied-package.pdf").exists()


@pytest.mark.parametrize("health", [False, True])
def test_joint_retirement_review_and_recovery(workspace, health):
    release.add_overlapping_business(workspace)
    release.joint_employees(workspace)
    docs = workspace / "documents"
    release.write_w2(docs / "w2-one.pdf", 81000, 14000, 5100, employee="primary", deferred=22000)
    release.write_w2(docs / "w2-two.pdf", 57000, 10000, 4700, employee="spouse", deferred=19000)
    release._document(docs / "solo.pdf", "Solo plan statement", [("Amount", "1,000.00")])
    release._document(docs / "worksheet.pdf", "Reviewed Pub 560 worksheet", [("Amount", "1,000.00")])
    if health:
        release._document(docs / "health.pdf", "Health plan", [("Premiums", "2,400.00")])
    pub = "https://www.irs.gov/pub/irs-prior/p560--2025.pdf"
    for key, value, source in [("retirement_401k.elective_deferral", 23500, pub),
                               ("retirement_401k.total_annual_limit", 70000, pub),
                               ("qbi_threshold.mfj", 394600, release.IRS)]:
        release.set_figure(2025, f"federal.{key}", value, source, str(workspace), applies_to=2025)
    records = release.parse_sources(workspace)
    release.run(workspace, "capabilities", "--json")
    release.prepare_return(workspace, records)
    path = workspace / "result.json"
    result = release.read_json(path)
    inputs = result["schedule_se"]["inputs"]
    plans = [dict(person="primary", kind="w2", source="w2-one", plan_id="job", reviewed=True),
             dict(person="spouse", kind="w2", source="w2-two", plan_id="job", reviewed=True),
             dict(person="primary", kind="solo_401k", source="solo", plan_id="solo", reviewed=True,
                  worksheet="worksheet", allocations={"synthetic-trade": 1000})]
    inputs.update(remaining_adjustments=2000, retirement=dict(confirmed=True, other_adjustments=0, plans=plans))
    release.write_json(path, result)
    assert "line 16" in release.run(workspace, "return_builder", expected=2)
    _assert_refused(workspace, "return_builder")
    inputs["remaining_adjustments"] = 1000
    if health:
        months = [dict(month=i, premium=200, own_employer=False, spouse_employer=i > 6,
                       other_family_employer=False) for i in range(1, 13)]
        inputs["health"] = dict(confirmed=True, regular_schedule_c_only=True, other_adjustments=0,
                                other_medical=0, policies=[dict(source="health", activity_id="synthetic-trade",
                                established_under_trade=True, marketplace=False, months=months)])
        # Claiming all twelve months survives the retirement reconciliation.
        inputs["remaining_adjustments"] = 3400
        inputs["retirement"]["other_adjustments"] = 2400
        release.write_json(path, result)
        assert "line 17" in release.run(workspace, "return_builder", expected=2)
        _assert_refused(workspace, "return_builder")
        inputs["remaining_adjustments"] = 2200
        inputs["retirement"]["other_adjustments"] = 1200
    release.write_json(path, result)
    release.run(workspace, "return_builder")
    release.record_business_overlap(workspace)
    release.record_deduction(workspace)
    release.validate(workspace)
    built = release.read_json(path)
    assert built["form_1040"]["line_10_adjustments"] == (2906.48 if health else 1706.48)
    assert built["form_1040"]["line_13a_qbi_deduction"] == (1418.70 if health else 1658.70)
    forms = ["form_1040", "schedule_1_other_income", "schedule_se", "schedule_c",
             "schedule_d", "schedule_se.by_owner.primary", "form_8995_qbi"]
    if health:
        forms.append("schedule_se.forms_7206.0")
        for defect in ("missing", "line", "matching"):
            changed = release.read_json(path)
            if defect == "missing":
                del changed["form_8995_qbi"]
            else:
                changed["form_1040"]["line_13a_qbi_deduction"] += 1000
                if defect == "matching":
                    changed["form_8995_qbi"]["line_15_qbi_deduction"] += 1000
            release.write_json(path, changed)
            release.record_deduction(workspace)
            assert "8995" in release.run(workspace, "return_builder", "--check", expected=2)
            _assert_refused(workspace, "return_builder")
            release.run(workspace, "return_builder")
            assert release.read_json(path)["form_8995_qbi"] == built["form_8995_qbi"]
            release.record_deduction(workspace)
            release.validate(workspace)
    _assert_ready(workspace, [*forms, "california_540"])
    _package(workspace, "--pdf", "--out", "retirement.pdf")


def test_w2_and_brokerage_release(workspace):
    release.compute(workspace)
    result = release.read_json(workspace / "result.json")
    _assert_lines(result["form_1040"], FEDERAL)
    _assert_lines(result["california_540"], CALIFORNIA)
    _assert_lines(result["schedule_d"]["part_ii_long_term"]["line_8a_1099b_box_d"],
                  {"proceeds": 10000, "cost": 5500, "adjustment": 0, "gain": 4500})
    assert result["california_540"]["schedule_p"]["ca_tmt"] == 3482.57
    _assert_ready(workspace)
    lines = _pdf_lines(workspace)
    assert {"Line 16 — tax $22,862.00", "Line 35a — refund $1,138.00", "Line 31 $9,160.48",
            "Line 64 $9,007.48", "Line 115 $792.52"} <= lines


def test_two_w2s_and_posted_estimate_release(workspace):
    release.add_second_w2_and_estimate(workspace)
    release.compute(workspace)
    result = release.read_json(workspace / "result.json")
    _assert_lines(result["form_1040"], FEDERAL | {"line_26_estimated_payments": 600,
                  "line_33_total_payments": 24600, "line_35a_refund": 1738})
    _assert_lines(result["california_540"], CALIFORNIA)
    package = _assert_ready(workspace)
    assert any("line 26 uses reviewed federal estimates" in row for row in package["attachment_checklist"])
    lines = _pdf_lines(workspace)
    assert {"Line 26 — estimated payments $600.00", "Line 35a — refund $1,738.00", "Line 115 $792.52"} <= lines


def _with_flags(workspace, **flags):
    profile_path = workspace / "taxpayer_profile.json"
    profile = release.read_json(profile_path)
    profile["flags"].update(flags)
    release.write_json(profile_path, profile)


def _add_box_2b(workspace):
    """A $125 box 2b gain inside a $125 box 2a distribution on the broker form."""
    ledger_path = workspace / "parse_ledger.json"
    ledger = release.read_json(ledger_path)
    broker = next(record for record in ledger["records"] if record["doc_id"] == "broker")
    _told_by_the_person(broker, capital_gain_distributions=125, unrecaptured_section_1250_gain=125)
    _save_ledger(workspace, ledger)
    result_path = workspace / "result.json"
    result = release.read_json(result_path)
    result["form_1040"]["line_7_capital_gain"] = 4625
    result["schedule_d"]["part_ii_long_term"].update(line_13_cap_gain_dist=125, line_15_net_long_term=4625)
    result["schedule_d"]["line_16_combined"] = 4625
    release.write_json(result_path, result)
    release.run(workspace, "return_builder")
    release.record_deduction(workspace)
    release.validate(workspace)
    return ledger_path, ledger, broker, result_path


def test_a_depreciated_sale_blocks_release_until_worksheet_is_reviewed(workspace):
    from agents.lib.tax_law_fetcher import set_figure

    # A depreciated-property sale is a Form 4797 line the engine cannot
    # source, so the Schedule D Tax Worksheet stays a reviewed figure.
    _with_flags(workspace, sold_depreciated_real_property=True)
    release.compute(workspace)
    ledger_path, ledger, broker, result_path = _add_box_2b(workspace)

    # Draft uses the ordinary preferential rate for these extra $125.
    assert release.read_json(result_path)["form_1040"]["line_16_tax"] == 22880.75
    reason = "Open material item: Schedule D Tax Worksheet for Form 1040 line 16"
    assert reason in _package(workspace, "--draft")
    _assert_refused(workspace, reason)

    set_figure(release.YEAR, "federal.tax_table.max_taxable_income", 100000,
               "https://www.irs.gov/pub/irs-prior/i1040sd--2025.pdf", str(workspace), applies_to=release.YEAR)
    result = release.read_json(result_path)
    # The ordinary 24% band prices the $125 below the 25% maximum rate.
    result["schedule_d"]["tax_worksheet_tax"] = 22892
    release.write_json(result_path, result)
    release.run(workspace, "return_builder")
    release.record_deduction(workspace)
    worksheet = "schedule-d-tax-review.json"
    release.write_json(workspace / worksheet, {"line_47_tax": 22892})
    worksheet_inputs = ("--input", result_path.name, "--input", "taxpayer_profile.json", "--input", release.LAW,
                        "--input", ledger_path.name, "--input", worksheet, "--input", broker["file"])
    release.run(workspace, "material_evidence", "--id", "input.schedule_d_tax_worksheet",
                "--label", "Schedule D Tax Worksheet", "--outcome", "computed", *worksheet_inputs)
    release.validate(workspace)
    _assert_refused(workspace, f"{reason}. Record the worksheet outcome as reviewed.")
    release.run(workspace, "material_evidence", "--id", "input.schedule_d_tax_worksheet",
                "--label", "Reviewed Schedule D Tax Worksheet", "--outcome", "reviewed",
                "--input", result_path.name, "--input", "taxpayer_profile.json", "--input", release.LAW,
                "--input", ledger_path.name, "--input", worksheet, "--input", broker["file"])
    release.validate(workspace)
    assert release.read_json(result_path)["form_1040"]["line_16_tax"] == 22892
    _assert_ready(workspace)
    release.write_json(workspace / worksheet, {"line_47_tax": 22891})
    _assert_refused(workspace, reason)
    release.write_json(workspace / worksheet, {"line_47_tax": 22892})
    _assert_ready(workspace)
    # A re-read box 2b changes only the ledger: the worksheet priced the old one.
    broker["key_boxes"]["unrecaptured_section_1250_gain"] = 10
    _save_ledger(workspace, ledger)
    _assert_refused(workspace, f"{reason}. The result, profile or covered-year law or parse ledger needs fresh review.")


def test_amt_beside_a_special_rate_gain_needs_reviewed_work(workspace):
    # The engine's Form 6251 has no 25% or 28% rate, so its figure cannot close
    # the item. A standard-deduction return with no Form 6251 is not asked.
    _with_flags(workspace, has_k1_income=False, lives_abroad=False)
    release.compute(workspace)
    _, _, _, result_path = _add_box_2b(workspace)
    refusal = "Form 6251 Part III does not price collectibles gain"
    label = "Form 6251 alternative minimum tax worksheet"
    assert label not in _package(workspace, "--draft")
    release.write_json(result_path, {**release.read_json(result_path), "form_6251": {"amti": 142625, "amt": 0}})
    release.write_json(workspace / "amt.json", {"amt": 0})
    for outcome, refused in (("computed", True), ("not_applicable", True), ("reviewed", False)):
        release.run(workspace, "material_evidence", "--id", "input.amt", "--label", "AMT", "--outcome", outcome,
                    "--input", result_path.name, "--input", "taxpayer_profile.json", "--input", release.LAW,
                    "--input", "amt.json")
        draft = _package(workspace, "--draft")
        assert (refusal in draft) is refused and (label in draft) is refused, outcome
    # A reviewed Schedule D worksheet can leave lines 18 and 19 blank.
    _with_flags(workspace, sold_depreciated_real_property=True)
    result = release.read_json(result_path)
    result["schedule_d"].update(line_18_28_rate_gain=None, line_19_unrecaptured_1250_gain=None)
    release.write_json(result_path, result)
    release.run(workspace, "material_evidence", "--id", "input.amt", "--label", "AMT", "--outcome", "computed",
                "--input", result_path.name, "--input", "taxpayer_profile.json", "--input", release.LAW,
                "--input", "amt.json")
    assert refusal in _package(workspace, "--draft")


def test_a_reit_distribution_closes_the_worksheet_as_computed(workspace):
    # Every line the rate worksheets read is sourced: box 2b on the ledger,
    # and a no to the depreciated-sale and K-1 questions.
    _with_flags(workspace, has_k1_income=False, lives_abroad=False)
    release.compute(workspace)
    ledger_path, ledger, broker, result_path = _add_box_2b(workspace)
    result = release.read_json(result_path)
    # Form 1040 line 15 $126,875. §1250 worksheet line 18 = 125 (Schedule D
    # line 19). Tax Worksheet: line 13 4,500, line 21 = max(122,250, 122,375)
    # = 122,375, taxed at $22,217.00; line 31 4,500 x 15% = $675; line 39 0;
    # line 47 $22,892, the figure step 1's reviewer entered by hand.
    assert result["form_1040"]["line_16_tax"] == 22892
    assert (result["schedule_d"]["line_18_28_rate_gain"], result["schedule_d"]["line_19_unrecaptured_1250_gain"]) == (0, 125)
    reason = "Open material item: Schedule D Tax Worksheet for Form 1040 line 16"
    _assert_refused(workspace, reason)
    release.run(workspace, "material_evidence", "--id", "input.schedule_d_tax_worksheet",
                "--label", "Schedule D Tax Worksheet", "--outcome", "computed", "--input", result_path.name,
                "--input", "taxpayer_profile.json", "--input", release.LAW, "--input", ledger_path.name)
    release.validate(workspace)
    _assert_ready(workspace)
    # A hand figure that disagrees with the computed one is refused, both named.
    computed = result_path.read_bytes()
    release.write_json(result_path, {**result, "schedule_d": {**result["schedule_d"], "tax_worksheet_tax": 22880.75}})
    refused = release.run(workspace, "return_builder", "--check", expected=2)
    assert "22,880.75" in refused and "22,892.00" in refused
    result_path.write_bytes(computed)
    release.validate(workspace)
    _assert_ready(workspace)
    broker["key_boxes"]["unrecaptured_section_1250_gain"] = 10
    _save_ledger(workspace, ledger)
    _assert_refused(workspace, f"{reason}. The result, profile or covered-year law or parse ledger needs fresh review.")


def test_next_year_estimate_requires_credit_review_before_release(workspace):
    release.add_second_w2_and_estimate(workspace)
    release.compute(workspace)
    _assert_ready(workspace)
    profile_path = workspace / "taxpayer_profile.json"
    profile = release.read_json(profile_path)
    estimate = profile["estimated_payments"]["federal"][0]
    estimate["date"] = "2026-06-15"
    release.write_json(profile_path, profile)
    output = release.run(workspace, "return_builder", "--check", expected=2)
    assert "late_credit_confirmed" in output
    tie_out = release.run(workspace, "tie_out", "--json", expected=2)
    assert "late_credit_confirmed" in tie_out
    _assert_refused(workspace, "the tie_out gate recorded")
    estimate["late_credit_confirmed"] = True
    release.write_json(profile_path, profile)
    release.compute(workspace)
    _assert_ready(workspace)


def test_early_payment_near_a_posted_estimate_blocks_release(workspace):
    release.add_second_w2_and_estimate(workspace)
    release.compute(workspace)
    profile_path = workspace / "taxpayer_profile.json"
    profile = release.read_json(profile_path)
    rows = profile["estimated_payments"]["federal"]
    rows[0]["date"] = "2026-01-15"
    rows.append({"payment_id": "early-remittance", "kind": "balance_due", "amount": 600.01,
                 "date": "2026-01-16", "person": "primary", "tax_year": release.YEAR})
    release.write_json(profile_path, profile)

    for module, args in (("return_builder", ("--check",)), ("tie_out", ("--json",))):
        assert "distinct_payment_confirmed" in release.run(workspace, module, *args, expected=2)
    _assert_refused(workspace, "the tie_out gate recorded")


def test_one_source_entered_as_an_estimate_and_balance_due_blocks_release(workspace):
    release.add_second_w2_and_estimate(workspace)
    release.write_w2(workspace / "documents" / "w2-two.pdf", 57000, 7000, 4700)
    profile_path = workspace / "taxpayer_profile.json"
    profile = release.read_json(profile_path)
    payments = profile["estimated_payments"]
    estimate = payments["federal"][0]
    estimate.update(date="2026-04-15", late_credit_confirmed=True, distinct_payment_confirmed=True)
    balance = dict(estimate, payment_id="balance-confirmation", kind="balance_due")
    payments["federal"].append(balance)
    reviewed = payments["federal_review"]["remittances"] = {
        row["payment_id"]: {"source_ref": source_ref,
                            **{key: row[key] for key in ("kind", "tax_year", "date", "amount", "person")}}
        for row, source_ref in ((estimate, "posted-estimate-source"), (balance, "posted-balance-source"))
    }
    release.write_json(profile_path, profile)
    release.compute(workspace)

    reviewed["balance-confirmation"]["source_ref"] = "posted-estimate-source"
    release.write_json(profile_path, profile)
    for module, args in (("return_builder", ("--check",)), ("tie_out", ("--json",))):
        output = release.run(workspace, module, *args, expected=2)
        assert "federal_review.remittances" in output
        assert "posted-estimate-source" not in output
    _assert_refused(workspace, "the tie_out gate recorded")

    reviewed["balance-confirmation"]["source_ref"] = "posted-balance-source"
    release.write_json(profile_path, profile)
    release.compute(workspace)
    result = release.read_json(workspace / "result.json")
    assert result["form_1040"]["line_26_estimated_payments"] == 600
    assert result["form_2210"]["balance_due_paid"] == 600
    assert "posted-" not in json.dumps(result["form_2210"])
    package = _assert_ready(workspace)
    assert any("$662.00 of Form 1040 line 37 remains" in item for item in package["attachment_checklist"])
    assert "posted-" not in json.dumps(package)


def test_multiple_balance_due_payments_block_release_until_verified(workspace):
    release.add_second_w2_and_estimate(workspace)
    release.write_w2(workspace / "documents" / "w2-two.pdf", 57000, 7000, 4700)
    profile_path = workspace / "taxpayer_profile.json"
    profile = release.read_json(profile_path)
    rows = [
        {"payment_id": "earlier-payment", "kind": "balance_due", "amount": 600,
         "date": "2026-01-16", "person": "primary", "tax_year": release.YEAR},
        {"payment_id": "later-payment", "kind": "balance_due", "amount": 600.01,
         "date": "2026-01-17", "person": "primary", "tax_year": release.YEAR},
    ]
    profile["estimated_payments"]["federal"] = rows[:1]
    profile["estimated_payments"]["federal_review"].update(estimate_count=0, estimate_total=0)
    release.write_json(profile_path, profile)
    release.compute(workspace)

    profile["estimated_payments"]["federal"] = rows
    release.write_json(profile_path, profile)

    for module, args in (("return_builder", ("--check",)), ("tie_out", ("--json",))):
        assert "distinct_payment_confirmed" in release.run(workspace, module, *args, expected=2)
    _assert_refused(workspace, "the tie_out gate recorded")

    for row in rows:
        row["distinct_payment_confirmed"] = True
    release.write_json(profile_path, profile)
    for module, args in (("return_builder", ("--check",)), ("tie_out", ("--json",))):
        assert "federal_review.remittances" in release.run(workspace, module, *args, expected=2)
    _assert_refused(workspace, "the tie_out gate recorded")

    profile["estimated_payments"]["federal_review"]["remittances"] = {
        row["payment_id"]: {"source_ref": f"posted-balance-{index}",
                            **{key: row[key] for key in ("kind", "tax_year", "date", "amount", "person")}}
        for index, row in enumerate(rows, 1)
    }
    release.write_json(profile_path, profile)
    release.compute(workspace)
    assert release.read_json(workspace / "result.json")["form_2210"]["balance_due_paid"] == 1200.01
    _assert_ready(workspace)


def test_unallocated_joint_extension_payment_blocks_non_joint_release(workspace):
    release.compute(workspace)
    result_path = workspace / "result.json"
    result = release.read_json(result_path)
    result["form_1040"].update(schedule_3_line_10_extension_payment=500,
                              line_31_schedule3_part2=500, schedule_3_line_10_joint_4868=True)
    release.write_json(result_path, result)

    for module, args in (("return_builder", ("--check",)), ("tie_out", ("--json",))):
        assert "schedule_3_line_10_allocation_confirmed" in release.run(workspace, module, *args, expected=2)
    _assert_refused(workspace, "the tie_out gate recorded")


def test_duplicate_expense_cannot_release_after_refresh(workspace):
    release.add_overlapping_business(workspace)
    release.compute(workspace)
    path = workspace / "result.json"
    result = release.read_json(path)
    trade = result["schedule_c"]["activities"][0]
    assert trade["line_28_total_expenses"] == trade["expense_categories"]["supplies"] == 2000
    costs = trade["expense_review"]["expenses"]
    costs.append(costs[0].copy())
    release.write_json(path, result)
    assert "counted twice" in release.run(workspace, "return_builder", expected=2)
    release.record_deduction(workspace)
    assert "counted twice" in release.run(workspace, "tie_out", "--json", expected=2)
    _assert_refused(workspace, "the tie_out gate recorded")
    release.compute(workspace)
    _assert_ready(workspace, ("form_1040", "schedule_1_other_income", "schedule_se", "schedule_c",
                              "schedule_d", "schedule_se.by_owner.primary", "form_8995_qbi", "california_540"))


def test_overlapping_business_receipts_release(workspace):
    release.add_overlapping_business(workspace)
    release.compute(workspace)
    result = release.read_json(workspace / "result.json")
    _assert_lines(result["schedule_c"], {"line_1_gross_receipts": 12000, "line_31_net": 10000})
    _assert_lines(result["schedule_se"], {"schedule_1_line_15_deductible_se_tax": 706.48,
                                         "schedule_2_line_4_se_tax": 1412.96})
    _assert_lines(result["form_1040"], FEDERAL | {"line_8_schedule1_other": 10000, "line_10_adjustments": 706.48,
                  "line_11_agi": 151793.52, "line_13a_qbi_deduction": 1858.70, "line_15_taxable_income": 134184.82,
                  "line_16_tax": 24646.36, "line_23_other_taxes": 1412.96, "line_24_total_tax": 26059.32,
                  "line_25a_w2_withholding": 27500, "line_33_total_payments": 27500, "line_35a_refund": 1440.68})
    _assert_lines(result["california_540"], CALIFORNIA | {"line_13": 151793.52, "line_17": 151793.52,
                  "line_19": 146087.52, "line_31": 10024.78, "line_64": 9871.78, "line_71": 11000,
                  "line_78": 11000, "line_115": 1128.22})
    package = _assert_ready(workspace, ("form_1040", "schedule_1_other_income", "schedule_se", "schedule_c",
                                       "schedule_d", "schedule_se.by_owner.primary", "form_8995_qbi", "california_540"))
    assert any("overlapping business forms were counted once" in row and "1 receipt, $12,000.00" in row
               for row in package["receipt"]["disclosures"])
    lines = _pdf_lines(workspace)
    assert {"Line 23 — other taxes $1,412.96", "Line 24 — total tax $26,059.32",
            "Line 35a — refund $1,440.68", "Line 115 $1,128.22"} <= lines


def test_missing_form_8959_part_ii_blocks_release(workspace):
    release.add_overlapping_business(workspace)
    release.write_w2(workspace / "documents" / "w2-one.pdf", 138000, 27500, 11000, medicare=193001)
    records = release.parse_sources(workspace)
    release.run(workspace, "capabilities", "--json")
    release.prepare_return(workspace, records)
    path = workspace / "result.json"
    result = release.read_json(path)
    result["schedule_se"]["inputs"]["other_taxes_exclude_additional_medicare"] = True
    release.write_json(path, result)
    release.run(workspace, "return_builder")
    result = release.read_json(path)
    # $9,235 of Schedule SE earnings use the last $6,999 of the threshold.
    assert result["form_8959_additional_medicare"]["line_13_se_additional_tax"] == 20.12
    del result["form_8959_additional_medicare"]
    release.write_json(path, result)
    builder = release.run(workspace, "return_builder", "--check", expected=2)
    tie_out = release.run(workspace, "tie_out", "--json", expected=2)
    assert "Form 8959 Part II" in builder and "Form 8959 Part II" in tie_out
    _assert_refused(workspace, "the tie_out gate recorded")


def test_same_path_correction_requires_new_intake(workspace):
    release.compute(workspace)
    _assert_ready(workspace)
    release.write_w2(workspace / "documents" / "w2-one.pdf", 138000, 24200, 9800)
    _assert_refused(workspace, "changed since")
    report = json.loads(release.run(workspace, "tie_out", "--json", expected=2))
    assert report["changed_sources"] == ["Document #2 in the parse ledger"]
    _assert_refused(workspace, "changed since intake")
    release.compute(workspace)
    _assert_ready(workspace)
    result = release.read_json(workspace / "result.json")
    _assert_lines(result["form_1040"], FEDERAL | {"line_25a_w2_withholding": 24200,
                  "line_33_total_payments": 24200, "line_35a_refund": 1338})
    _assert_lines(result["california_540"], CALIFORNIA)
    assert "Line 35a — refund $1,338.00" in _pdf_lines(workspace)


def test_box_5_wages_trigger_other_tax_review_for_final_export(workspace):
    release.compute(workspace)
    _assert_ready(workspace)
    ledger_path = workspace / "parse_ledger.json"
    ledger = release.read_json(ledger_path)
    w2 = next(record for record in ledger["records"] if record["form_type"] == "W-2")
    assert w2["key_boxes"]["wages"] == 138000
    # 0.90 of tax, inside the rounding that `--check` allows. More stops there first (tests/test_typed_lines.py).
    _told_by_the_person(w2, medicare_wages=200100, medicare_tax_withheld=2901.45)
    _save_ledger(workspace, ledger)
    release.validate(workspace)
    _assert_refused(workspace, "Open material item: Schedule 2 Part II other-tax worksheets")


def test_unread_w2_box_blocks_final_until_recovered(workspace):
    release.compute(workspace, unread_box_2=True)
    note = "Open material item: W-2 #1 Box 2"
    _assert_refused(workspace, note)
    assert note in _package(workspace, "--draft")
    release.compute(workspace)
    _assert_ready(workspace)
    _assert_lines(release.read_json(workspace / "result.json")["form_1040"], FEDERAL)


def test_personal_1099k_requires_source_bound_review_when_business_is_active(workspace):
    release.add_overlapping_business(workspace)
    release.compute(workspace)
    relative = "documents/personal-payments.pdf"
    source = workspace / relative
    release._document(source, "Synthetic Form 1099-K", [("Box 1a Gross Payments", "125.00")])
    ledger_path = workspace / "parse_ledger.json"
    ledger = release.read_json(ledger_path)
    ledger["records"].append({
        "doc_id": "personal-payments", "file": relative, "form_type": "1099-K",
        "person": "primary", "payer": "Synthetic Personal Payments",
        "source_sha256": sha256(source.read_bytes()).hexdigest(),
        "source_form": {"tax_year": release.YEAR, "series_id": "personal-payments"},
        "key_boxes": {"form_1099k_box_1a": 125, "personal_1099k": 125},
    })
    _save_ledger(workspace, ledger)
    release.record_business_overlap(workspace)
    release.run(workspace, "return_builder", "--check")
    report = release.run(workspace, "tie_out", "--json", expected=2)
    assert "input.1099k_personal_routing" in report
    _assert_refused(workspace, "the tie_out gate recorded")
    review = workspace / "personal-receipts-review.json"
    release.write_json(review, {"routing": "personal reimbursement"})
    release.run(workspace, "material_evidence", "--id", "input.1099k_personal_routing",
                "--label", "Personal source routing", "--outcome", "reviewed",
                "--input", "parse_ledger.json", "--input", relative, "--input", review.name)
    release.validate(workspace)
    assert json.loads(_package(workspace, "--json"))["validated"] is True
    release.write_json(review, {"routing": "review reopened"})
    stale = release.run(workspace, "tie_out", "--json", expected=2)
    assert "input.1099k_personal_routing" in stale


def test_included_business_receipts_missing_from_consolidated_statement_block_release(workspace):
    release.compute(workspace)
    records = {record["doc_id"]: record for _, record in parse_records.read_records(workspace)}
    retained = records["broker"]
    retained["form_type"] = "Consolidated 1099"
    parse_records.write_record(workspace, retained)
    source = workspace / "documents" / "included-nec.pdf"
    release._document(source, "Synthetic Form 1099-NEC", [("Box 1 Gross", "125.00")])
    parse_records.write_record(workspace, {
        "doc_id": source.stem, "file": source.relative_to(workspace).as_posix(),
        "person": retained["person"], "payer": retained["payer"], "form_type": "1099-NEC",
        "source_sha256": sha256(source.read_bytes()).hexdigest(),
        "skipped": "included in consolidated statement", "key_boxes": {},
        "source_form": {"tax_year": release.YEAR, "included_in": retained["doc_id"],
                        "included_boxes": {"self_employment_gross": 125}},
    })
    release.run(workspace, "parse_records", "--build-ledger")
    release.run(workspace, "return_builder", "--check")
    report = release.run(workspace, "tie_out", "--json", expected=2)
    assert "Consolidated document #1 needs self_employment_gross" in report
    _assert_refused(workspace, "the tie_out gate recorded")


def test_included_misc_missing_from_consolidated_statement_blocks_release(workspace):
    release.compute(workspace)
    records = {record["doc_id"]: record for _, record in parse_records.read_records(workspace)}
    retained = records["broker"]
    retained["form_type"] = "Consolidated 1099"
    parse_records.write_record(workspace, retained)
    source = workspace / "documents" / "included-misc.pdf"
    release._document(source, "Synthetic Form 1099-MISC", [("Box 8 Substitute payments", "125.00")])
    included = {
        "doc_id": source.stem, "file": source.relative_to(workspace).as_posix(),
        "person": retained["person"], "payer": retained["payer"], "form_type": "1099-MISC",
        "source_sha256": sha256(source.read_bytes()).hexdigest(),
        "skipped": "included in consolidated statement", "key_boxes": {},
        "source_form": {"tax_year": release.YEAR, "included_in": retained["doc_id"]},
    }
    parse_records.write_record(workspace, included)
    release.run(workspace, "parse_records", "--build-ledger")
    release.run(workspace, "return_builder", "--check")
    output = release.run(workspace, "tie_out", "--json", expected=2)
    assert "record reviewed misc_income" in output
    _assert_refused(workspace, "the tie_out gate recorded")

    included["misc_income"] = misc_source(box_3=0, box_3_business=0, box_3_other=0,
                                          box_4=0, box_5=0, box_6=0, box_8=125)
    parse_records.write_record(workspace, included)
    release.run(workspace, "parse_records", "--build-ledger")
    output = release.run(workspace, "tie_out", "--json", expected=2)
    assert "Consolidated document #1 needs miscellaneous_other_income" in output
    _assert_refused(workspace, "the tie_out gate recorded")

    retained["misc_income"] = included["misc_income"]
    _told_by_the_person(retained, miscellaneous_other_income=125)
    parse_records.write_record(workspace, retained)
    release.run(workspace, "parse_records", "--build-ledger")
    result_path = workspace / "result.json"
    result = release.read_json(result_path)
    result["schedule_1_other_income"] = {"remaining_income": 0, "remaining_income_confirmed": True}
    release.write_json(result_path, result)
    release.run(workspace, "return_builder")
    release.record_deduction(workspace)
    release.validate(workspace)
    assert release.read_json(result_path)["form_1040"]["line_8_schedule1_other"] == 125
    _assert_ready(workspace, forms=("form_1040", "schedule_1_other_income", "schedule_d", "california_540"))


def test_foreign_tax_credit_needs_a_verified_election_to_release_without_form_1116(workspace):
    from agents.lib.tax_computations.state.ca import CA_INVESTMENT_COMPONENTS

    release.compute(workspace)
    source = workspace / "documents" / "foreign-tax-dividends.pdf"
    release._document(source, "Synthetic Form 1099-DIV", [
        ("Box 1a Ordinary dividends", "1,000.00"), ("Box 7 Foreign tax paid", "200.00"),
    ])
    parse_records.write_record(workspace, {
        "doc_id": source.stem, "file": source.relative_to(workspace).as_posix(),
        "person": "primary", "payer": "Synthetic Broker", "form_type": "1099-DIV",
        "source_sha256": sha256(source.read_bytes()).hexdigest(),
        "source_form": {"tax_year": release.YEAR, "series_id": source.stem},
        "key_boxes": dict.fromkeys(CA_INVESTMENT_COMPONENTS, 0) | {"ordinary_dividends": 1000, "foreign_tax_paid": 200},
        "boxes": {"1a": "1,000.00", "7": "200.00"},
        "ca_investments": {"tax_year": release.YEAR, "reviewed": True, "municipal_interest": [], "funds": []},
    })
    release.run(workspace, "parse_records", "--build-ledger")
    result_path = workspace / "result.json"
    result = release.read_json(result_path)
    result["form_1040"].update(schedule_3_line_1_foreign_tax_credit=200, line_20_schedule3_line8=200)
    result["form_1116_ftc"] = {"method": "simplified", "ftc_allowed": 200, "foreign_tax_paid_usd": 200,
                              "foreign_tax_paid_on_statements_usd": 200,
                              "all_foreign_source_income_passive_confirmed": True}
    release.write_json(result_path, result)
    release.run(workspace, "return_builder")
    output = release.run(workspace, "tie_out", "--json", expected=2)
    assert "qualified payee statements" in output
    _assert_refused(workspace, "the tie_out gate recorded")

    result = release.read_json(result_path)
    result["form_1116_ftc"]["all_foreign_income_and_taxes_on_payee_statements_confirmed"] = True
    release.write_json(result_path, result)
    review = "foreign-tax-credit-review.json"
    release.write_json(workspace / review, {"method": "simplified", "foreign_tax_credit": 200})
    release.run(workspace, "material_evidence", "--id", "input.nonrefundable_credits", "--label", "Credit review",
                "--outcome", "reviewed", "--input", result_path.name, "--input", "taxpayer_profile.json",
                "--input", release.LAW, "--input", review, "--input", source.relative_to(workspace).as_posix())
    release.record_deduction(workspace)
    release.validate(workspace)
    package = _assert_ready(workspace, forms=("form_1040", None, "schedule_d", "california_540"))
    assert [row["sequence"] for row in package["assembly_order"] if row["sequence"] in {"03", "19"}] == ["03"]


def test_changed_business_remittance_reopens_overlap_review(workspace):
    release.add_overlapping_business(workspace)
    release.compute(workspace)
    remittance = workspace / release.BUSINESS_REMITTANCE
    release.write_secure(remittance, "payment,amount\ndifferent-payment,12000.00\n")
    report = release.run(workspace, "tie_out", "--json", expected=2)
    assert "input.business_receipt_overlap" in report
    _assert_refused(workspace, "the tie_out gate recorded")


def test_open_deduction_blocks_even_when_arithmetic_passes(workspace):
    release.compute(workspace)
    release.run(workspace, "material_evidence", "--id", "input.deduction_election", "--label", "Basic standard deduction",
                "--outcome", "open")
    release.validate(workspace)
    note = "Open material item: Form 1040 line 12 deduction election"
    _assert_refused(workspace, note)
    assert note in _package(workspace, "--draft")
    release.record_deduction(workspace)
    release.validate(workspace)
    _assert_ready(workspace)


def test_unsupported_itemized_cash_gift_is_draft_only_until_acknowledged(workspace):
    from agents.lib.tax_law_fetcher import set_figure

    release.compute(workspace)
    schedule_a = "https://www.irs.gov/pub/irs-prior/i1040sca--2025.pdf"
    form_8283 = "https://www.irs.gov/pub/irs-prior/i8283--2025.pdf"
    form_6251 = "https://www.irs.gov/pub/irs-prior/f6251--2025.pdf"
    for field, value, source in (
        ("charitable_substantiation.acknowledgment_minimum", 250, schedule_a),
        ("charitable_substantiation.form_8283_threshold", 500, form_8283),
        ("charitable_substantiation.qualified_appraisal_threshold", 5000, form_8283),
        ("salt_cap.amount", 40000, schedule_a),
        ("amt.exemption.single", 88100, form_6251),
        ("amt.phaseout_start.single", 626350, form_6251),
        ("amt.rate_28_breakpoint", 239100, form_6251),
    ):
        set_figure(release.YEAR, f"federal.{field}", value, source, str(workspace), applies_to=release.YEAR)

    paper = workspace / "documents/form-1098.pdf"
    _document(paper, "Form 1098", [("1 Mortgage interest received", "19,750.00")])
    parse_records.write_record(workspace, {
        "doc_id": "form-1098", "file": "documents/form-1098.pdf", "form_type": "Form 1098", "payer": "Example Loans",
        "person": "primary", "key_boxes": {"mortgage_interest": 19750.0},
        "source_sha256": sha256(paper.read_bytes()).hexdigest(),
        "second_read": {"source_sha256": sha256(paper.read_bytes()).hexdigest(), "amounts": {"mortgage_interest": 19750.0}}})
    release.run(workspace, "parse_records", "--build-ledger")

    acknowledgment = "cash-acknowledgment.json"
    result_path = workspace / "result.json"
    result = release.read_json(result_path)
    result["schedule_a"] = compute_schedule_a(
        142500, "Single", release.YEAR, 15750, 40000, modified_agi=142500, mortgage_interest=19750, charitable_cash=250,
    ) | {"charitable_substantiation": [{"kind": "cash", "amount": 250, "acknowledgment_ref": acknowledgment}]}
    assert result["schedule_a"]["itemized_total"] == 20000
    result["form_1040"]["line_12_standard_deduction"] = 20000
    release.write_json(result_path, result)
    release.run(workspace, "return_builder")
    worksheet = "itemized-review.json"
    release.write_json(workspace / worksheet, {"itemized_total": 20000, "amt_due": 0})
    inputs = ("--input", result_path.name, "--input", "taxpayer_profile.json", "--input", release.LAW)
    release.run(workspace, "material_evidence", "--id", "input.deduction_election", "--label", "Itemized deduction",
                "--outcome", "reviewed", "--deduction-method", "itemized", *inputs, "--input", worksheet)
    release.run(workspace, "material_evidence", "--id", "input.amt", "--label", "AMT worksheet",
                "--outcome", "reviewed", *inputs, "--input", worksheet)
    release.validate(workspace)

    reason = "Open material item: Schedule A charitable substantiation"
    assert reason in _package(workspace, "--draft")
    _assert_refused(workspace, reason)
    assert release.read_json(result_path)["schedule_a"]["charitable_deductible"] == 250

    release.write_json(workspace / acknowledgment, {"amount": 250, "benefits_received": False})
    release.run(workspace, "material_evidence", "--id", "input.charitable_substantiation", "--label", "Gift evidence",
                "--outcome", "reviewed", *inputs, "--input", acknowledgment)
    release.validate(workspace)
    _assert_ready(workspace, forms=("form_1040", "schedule_a", "schedule_d", "california_540"))


def test_one_brokerage_account_does_not_clear_two_expected_accounts(workspace):
    release.compute(workspace)
    profile_path = workspace / "taxpayer_profile.json"
    profile = release.read_json(profile_path)
    profile["expected_sources"] = {"brokerages": [
        {"name": "Synthetic broker", "person": "primary", "account_last4": suffix}
        for suffix in ("1011", "1012")
    ]}
    release.write_json(profile_path, profile)
    ledger_path = workspace / "parse_ledger.json"
    ledger = release.read_json(ledger_path)
    broker = next(record for record in ledger["records"] if record["form_type"] == "1099-B")
    broker["source_form"]["account_last4"] = "1011"
    _save_ledger(workspace, ledger)
    release.run(workspace, "capabilities", "--json")
    release.run(workspace, "return_builder", "--check")
    report = release.run(workspace, "tie_out", "--json", expected=2)
    assert "Expected brokerage reporting item #1 is missing" in report
    _assert_refused(workspace, "the tie_out gate recorded")


def test_unverified_applicable_law_blocks_even_after_gates_are_refreshed(workspace):
    release.compute(workspace)
    path = workspace / release.LAW
    law = release.read_json(path)
    figure = "federal.capital_gains_rates.fifteen_pct_limit.single"
    del law["_provenance"][figure]
    release.write_json(path, law)
    release.record_deduction(workspace)
    release.validate(workspace)
    _assert_refused(workspace, f"{figure}: record covered-year live source provenance")
    release.seed_law(workspace)
    release.record_deduction(workspace)
    release.validate(workspace)
    _assert_ready(workspace)


def test_crypto_csv_mismatch_blocks_final_until_reimported(workspace):
    release.compute(workspace)
    relative = "documents/crypto-export.csv"
    source = workspace / relative
    release.write_secure(source, "Transaction Type,Asset\n")
    digest = sha256(source.read_bytes()).hexdigest()
    ledger_path = workspace / "parse_ledger.json"
    ledger = release.read_json(ledger_path)
    ledger["records"].append({
        "doc_id": "crypto-export", "file": relative, "form_type": "crypto-csv",
        "payer": "Synthetic exchange", "person": "primary", "key_boxes": {},
        "skipped": "crypto exchange CSV — ingested by /tax-parse-crypto",
        "source_sha256": digest,
    })
    _save_ledger(workspace, ledger)
    normalized = workspace / "crypto_transactions.json"
    release.write_json(normalized, {"transactions": [], "csv_source_digests": ["f" * 64]})
    release.run(workspace, "return_builder", "--check")
    report = release.run(workspace, "tie_out", "--json", expected=2)
    assert "Crypto CSV source digests" in report
    _assert_refused(workspace, "the tie_out gate recorded")

    release.write_json(normalized, {"transactions": [], "csv_source_digests": [digest]})
    release.validate(workspace)
    _assert_ready(workspace)


def test_interrupted_compute_blocks_final_until_validated_retry(workspace):
    release.compute(workspace)
    _assert_ready(workspace)
    # Simulate process loss after publishing one intermediate result, before
    # the context manager or the evidence gates have a chance to run.
    interrupted = subprocess.run([
        "sh", "agents/lib/run.sh", "-c",
        "import os, sys\nfrom pathlib import Path\n"
        "from agents.lib.workspace import workspace_lock\n"
        "from evals.ca_filing_2025 import read_json, write_json\n"
        "root = Path(sys.argv[1])\n"
        "with workspace_lock(root, 'release-compute'):\n"
        "    path = root / 'result.json'\n"
        "    data = read_json(path)\n"
        "    data['form_1040']['line_35a_refund'] = 0\n"
        "    write_json(path, data)\n"
        "    os._exit(7)\n", str(workspace),
    ], cwd=release.ROOT, capture_output=True, text=True, timeout=60)
    assert interrupted.returncode == 7, interrupted.stderr
    _assert_refused(workspace, "result.json changed")
    release.run(workspace, "parse_records", "--check")
    assert (workspace / ABANDONED_NAME).is_file()
    _assert_refused(workspace, "release-compute")
    release.compute(workspace)
    assert not (workspace / ABANDONED_NAME).exists()
    _assert_ready(workspace)
    _assert_lines(release.read_json(workspace / "result.json")["form_1040"], FEDERAL)


def test_one_railroad_employers_overwithholding_cannot_support_filing(workspace):
    release.add_second_w2_and_estimate(workspace)
    release.compute(workspace)
    ledger_path = workspace / "parse_ledger.json"
    ledger = release.read_json(ledger_path)
    first, second = (record for record in ledger["records"] if record["form_type"] == "W-2")
    first["source_form"]["employer_ein"] = "12-0000001"
    second["source_form"]["employer_ein"] = "12-0000002"
    first["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=12000)
    # A Box 4 the second W-2 never recorded is refused first; record its $0.
    second["key_boxes"].setdefault("ss_tax_withheld", 0)
    _save_ledger(workspace, ledger)

    result_path = workspace / "result.json"
    result = release.read_json(result_path)
    result["form_1040"].update(schedule_3_line_11_excess_ss=1081.80, line_31_schedule3_part2=1081.80)
    release.write_json(result_path, result)
    release.run(workspace, "return_builder")
    output = release.run(workspace, "tie_out", "--json", expected=2)
    assert "exceeds the employer-capped" in output
    _assert_refused(workspace, "the tie_out gate recorded")


def test_below_maximum_railroad_overwithholding_blocks_release_until_the_credit_is_corrected(workspace):
    release.add_second_w2_and_estimate(workspace)
    documents = workspace / "documents"
    release._document(documents / "w2-one.pdf", "Synthetic Railroad Form W-2", [
        ("Box b Employer EIN", "12-0000001"), ("Box c Employer name", "Synthetic Railroad"),
        ("Box 1 Wages", "90,000.00"), ("Box 2 Federal income tax withheld", "16,000.00"),
        ("Box 14 RRTA compensation", "90,000.00"), ("Box 14 Tier 1 tax", "6,000.00"),
        ("Box 17 CA income tax withheld", "6,000.00"),
    ])
    release._document(documents / "w2-two.pdf", "Synthetic Form W-2", [
        ("Box b Employer EIN", "12-0000002"), ("Box c Employer name", "Synthetic Freight"),
        ("Box 1 Wages", "100,000.00"), ("Box 2 Federal income tax withheld", "17,000.00"),
        ("Box 3 Social Security wages", "100,000.00"), ("Box 4 Social Security tax withheld", "6,200.00"),
        ("Box 5 Medicare wages", "100,000.00"), ("Box 17 CA income tax withheld", "7,000.00"),
    ])
    records = release.parse_sources(workspace)
    w2s = [record for record in records if record["form_type"] == "W-2"]
    for record in w2s:
        boxes = record["boxes"]
        record["payer"] = boxes["Box c Employer name"]
        record["source_form"]["employer_ein"] = boxes["Box b Employer EIN"]
        for label, category in (("Box 14 RRTA compensation", "rrta_compensation"),
                                ("Box 14 Tier 1 tax", "rrta_tier1_tax_withheld"),
                                ("Box 4 Social Security tax withheld", "ss_tax_withheld")):
            if label in boxes:
                record["key_boxes"][category] = release._amount(boxes, label)
        record["second_read"]["amounts"] = dict(record["key_boxes"])
        parse_records.write_record(workspace, record)
    release.run(workspace, "parse_records", "--build-ledger")
    release.run(workspace, "capabilities", "--json")
    release.prepare_return(workspace, records)
    release.run(workspace, "material_evidence", "--id", "input.excess_ss_employers",
                "--label", "Reviewed employer identity and RRTA boxes", "--outcome", "reviewed",
                "--input", "parse_ledger.json", "--input", w2s[0]["file"], "--input", w2s[1]["file"])

    result_path = workspace / "result.json"
    result = release.read_json(result_path)
    # Using the full $6,000 and $6,200 would create an apparent $1,281.80 credit.
    result["form_1040"].update(schedule_3_line_11_excess_ss=1281.80, line_31_schedule3_part2=1281.80)
    release.write_json(result_path, result)
    release.run(workspace, "return_builder")
    report = release.run(workspace, "tie_out", "--json", expected=2)
    assert "exceeds the employer-capped upper bound" in report
    _assert_refused(workspace, "the tie_out gate recorded")

    # The railroad can count $90,000 x 6.2% = $5,580. The allowed credit is
    # $5,580 + $6,200 - $10,918.20. Correct the claim and rebuild both exports.
    result["form_1040"].update(schedule_3_line_11_excess_ss=861.80, line_31_schedule3_part2=861.80)
    release.write_json(result_path, result)
    release.run(workspace, "return_builder")
    worksheet = "payments-review.json"
    release.write_json(workspace / worksheet, {"schedule_3_line_11": 861.80})
    release.run(workspace, "material_evidence", "--id", "input.payments", "--label", "Payments review",
                "--outcome", "reviewed", "--input", result_path.name, "--input", "taxpayer_profile.json",
                "--input", release.LAW, "--input", "parse_ledger.json", "--input", worksheet)
    release.record_deduction(workspace)
    release.validate(workspace)
    assert release.read_json(result_path)["form_1040"]["schedule_3_line_11_excess_ss"] == 861.80
    _assert_ready(workspace, forms=("form_1040", None, "schedule_d", "california_540"))


def test_dropped_excess_social_security_credit_blocks_release(workspace):
    release.add_second_w2_and_estimate(workspace)
    release.compute(workspace)
    _assert_ready(workspace)
    ledger_path = workspace / "parse_ledger.json"
    ledger = release.read_json(ledger_path)
    for index, record in enumerate(ledger["records"]):
        if record["form_type"] == "W-2":
            _told_by_the_person(record, ss_wages=100000, ss_tax_withheld=6200)
            record["payer"] = record["doc_id"]  # Distinct synthetic employers.
            record["source_form"]["employer_ein"] = f"12-{index:07d}"
    _save_ledger(workspace, ledger)
    release.run(workspace, "return_builder", "--check")
    output = release.run(workspace, "tie_out", "--json", expected=2)
    assert "Schedule 3 line 11 disagrees" in output
    _assert_refused(workspace, "the tie_out gate recorded")


def test_employer_name_variants_cannot_turn_one_employers_excess_into_a_credit(workspace):
    release.add_second_w2_and_estimate(workspace)
    release.compute(workspace)
    ledger_path = workspace / "parse_ledger.json"
    ledger = release.read_json(ledger_path)
    wages = [record for record in ledger["records"] if record["form_type"] == "W-2"]
    for index, (record, payer) in enumerate(zip(wages, ("Acme Corp", "Acme Corporation"), strict=True)):
        record["payer"] = payer
        record["source_form"].update(employer_ein="12-0000001", series_id=f"statement-{index}")
        _told_by_the_person(record, ss_wages=100000, ss_tax_withheld=6200)
    _save_ledger(workspace, ledger)

    result_path = workspace / "result.json"
    result = release.read_json(result_path)
    result["form_1040"].update(schedule_3_line_11_excess_ss=1481.80, line_31_schedule3_part2=1481.80)
    release.write_json(result_path, result)
    release.run(workspace, "return_builder")
    output = release.run(workspace, "tie_out", "--json", expected=2)
    assert "Schedule 3 line 11 disagrees" in output
    _assert_refused(workspace, "the tie_out gate recorded")


def test_related_w2_employers_with_distinct_eins_require_review_before_release(workspace):
    release.add_second_w2_and_estimate(workspace)
    release.compute(workspace)
    ledger_path = workspace / "parse_ledger.json"
    ledger = release.read_json(ledger_path)
    wages = [record for record in ledger["records"] if record["form_type"] == "W-2"]
    for index, (record, payer) in enumerate(zip(wages, ("Acme", "Acme Inc"), strict=True), 1):
        record["payer"] = payer
        record["source_form"].update(employer_ein=f"12-{index:07d}", series_id=f"statement-{index}")
        _told_by_the_person(record, ss_wages=100000, ss_tax_withheld=6200)
    _save_ledger(workspace, ledger)

    result_path = workspace / "result.json"
    result = release.read_json(result_path)
    result["form_1040"].update(schedule_3_line_11_excess_ss=1481.80, line_31_schedule3_part2=1481.80)
    release.write_json(result_path, result)
    release.run(workspace, "return_builder")
    output = release.run(workspace, "tie_out", "--json", expected=2)
    assert "input.excess_ss_employers" in output
    _assert_refused(workspace, "the tie_out gate recorded")

    review_note = "employer-review.txt"
    (workspace / review_note).write_text("Box b re-read: two employers\n")
    release.run(workspace, "material_evidence", "--id", "input.excess_ss_employers",
                "--label", "Verified employers", "--outcome", "reviewed", "--input", ledger_path.name,
                "--input", wages[0]["file"], "--input", wages[1]["file"], "--input", review_note)
    worksheet = "payments-review.json"
    release.write_json(workspace / worksheet, {"schedule_3_line_11": 1481.80})
    release.run(workspace, "material_evidence", "--id", "input.payments", "--label", "Payments review",
                "--outcome", "reviewed", "--input", result_path.name, "--input", "taxpayer_profile.json",
                "--input", release.LAW, "--input", worksheet)
    release.record_deduction(workspace)
    release.validate(workspace)
    _assert_ready(workspace, forms=("form_1040", None, "schedule_d", "california_540"))
    # A changed bound source drops the outcome, so the next tie-out asks again.
    (workspace / review_note).write_text("Box b re-read: one employer\n")
    stale = release.run(workspace, "tie_out", "--json", expected=2)
    assert "input.excess_ss_employers" in stale


def test_misread_w2_employer_name_and_ein_cannot_support_filing(workspace):
    release.add_second_w2_and_estimate(workspace)
    release.compute(workspace)
    ledger_path = workspace / "parse_ledger.json"
    ledger = release.read_json(ledger_path)
    first, second = (record for record in ledger["records"] if record["form_type"] == "W-2")
    # Simulate the parsed Social Security boxes and conflicting OCR identities.
    first["payer"] = "Northwind USA"
    second["payer"] = "N0rthw1nd United States"
    for index, record in enumerate((first, second), 1):
        record["source_form"].update(employer_ein=f"12-{index:07d}", series_id=f"statement-{index}")
        _told_by_the_person(record, ss_wages=100000, ss_tax_withheld=6200)
    _save_ledger(workspace, ledger)

    result_path = workspace / "result.json"
    result = release.read_json(result_path)
    # A second employer would create $12,400 - $10,918.20 of excess.
    result["form_1040"].update(schedule_3_line_11_excess_ss=1481.80, line_31_schedule3_part2=1481.80)
    release.write_json(result_path, result)
    release.run(workspace, "return_builder")
    output = release.run(workspace, "tie_out", "--json", expected=2)
    assert "input.excess_ss_employers" in output
    _assert_refused(workspace, "the tie_out gate recorded")

    release.run(workspace, "material_evidence", "--id", "input.excess_ss_employers",
                "--label", "Employer review", "--outcome", "reviewed", "--input", ledger_path.name,
                "--input", first["file"])
    partial = release.run(workspace, "tie_out", "--json", expected=2)
    assert "input.excess_ss_employers" in partial

    # Simulate a source review correcting both OCR fields to one employer.
    # Take that employer's excess out of the return before releasing it.
    second["payer"] = first["payer"]
    second["source_form"]["employer_ein"] = first["source_form"]["employer_ein"]
    _save_ledger(workspace, ledger)
    result["form_1040"].update(schedule_3_line_11_excess_ss=0, line_31_schedule3_part2=0)
    release.write_json(result_path, result)
    release.run(workspace, "return_builder")
    release.record_deduction(workspace)
    release.validate(workspace)
    _assert_refused(workspace, "Open material item: Schedule 3 line 11 employer identity")
    release.run(workspace, "material_evidence", "--id", "input.excess_ss_employers",
                "--label", "Employer review", "--outcome", "not_applicable", "--input", ledger_path.name,
                "--input", first["file"], "--input", second["file"])
    release.validate(workspace)
    _assert_ready(workspace)


def test_joint_schedule_substitution_blocks_even_after_rebuilding(workspace):
    release.joint_employees(workspace)
    path = workspace / release.LAW
    law = release.read_json(path)
    schedules = law["state"]["brackets"]
    joint = schedules["y"]
    schedules["y"] = schedules["x"]
    release.write_json(path, law)
    release.compute(workspace)
    _assert_refused(workspace, "state.brackets.y: record the exact verified figure")
    schedules["y"] = joint
    release.write_json(path, law)
    release.compute(workspace)
    _assert_ready(workspace)
    _package(workspace, "--pdf", "--out", "joint-rates.pdf")


@pytest.mark.parametrize(("status", "schedule"), [
    ("single", "x"), ("mfs", "x"), ("mfj", "y"), ("qss", "y"), ("hoh", "z"),
])
def test_ca_schedule_selection_and_breakpoints(workspace, status, schedule):
    from agents.lib.tax_computations import state_brackets_for_status
    from agents.lib.tax_computations.state.planning import _ca_tax

    state = release.read_json(workspace / release.LAW)["state"]
    bands = state["brackets"][schedule]
    assert state_brackets_for_status(state, status.upper()) is bands
    table = state["tax_table"]
    ceiling = table["max_taxable_income"]
    # A synthetic last row distinguishes the inclusive ceiling from rate math.
    table["rows"].append({"min": ceiling, "max": ceiling + 1, "tax": {status: 123}})
    assert _ca_tax(ceiling, status, state) == 123

    def integrated(income):
        return round(sum(max(0, min(income, b["max"] or income) - b["min"]) * b["rate"]
                         for b in bands), 2)

    assert _ca_tax(ceiling + 1, status, state) == integrated(ceiling + 1)
    # Exercise the lower schedule bands separately from the published table.
    table["max_taxable_income"] = 1
    for band in bands[1:]:
        for offset in (-1, 0, 1):
            taxable = band["min"] + offset
            assert _ca_tax(taxable, status, state) == integrated(taxable)
    with pytest.raises(ValueError, match="Refresh California"):
        _ca_tax(ceiling, status, dict(state, brackets=bands))
    state["bracket_schedule_by_status"][status] = "x" if schedule != "x" else "y"
    with pytest.raises(ValueError, match="status map"):
        _ca_tax(ceiling, status, state)


def _reread_w2(workspace, **change):
    """Write the W-2 record again, as a person does who finds a wrong box, and leave the saved ledger alone."""
    record = next(row for _, row in parse_records.read_records(workspace) if row["form_type"] == "W-2")
    boxes = record["key_boxes"] | change.pop("key_boxes", {})
    parse_records.write_record(workspace, record | change | {"key_boxes": boxes})


def test_a_corrected_record_stops_the_old_refund(workspace):
    """The W-2 was read as 29,000 of tax withheld, and the paper says 24,000. The old ledger kept 5,000 too much refund ready to file."""
    release.compute(workspace)
    _reread_w2(workspace, notes="read twice")
    _assert_ready(workspace)
    _reread_w2(workspace, key_boxes={"federal_withholding_w2": 19000}, read_by_person=["federal_withholding_w2"])
    report = receipt.verify(workspace, for_filing=True)
    assert not report.valid and any("--build-ledger" in reason for reason in report.reasons)
    release.run(workspace, "return_builder", "--check", expected=2)
    release.run(workspace, "return_builder", expected=2)
    release.run(workspace, "parse_records", "--build-ledger")
    release.run(workspace, "return_builder")
    assert release.read_json(workspace / "result.json")["form_1040"]["line_25a_w2_withholding"] == 19000


def test_joint_employees_release(workspace):
    from agents.lib import scenario

    release.joint_employees(workspace)
    release.compute(workspace, unread_box_2=True)
    _assert_refused(workspace, "Open material item: W-2 #2 Box 2")
    release.compute(workspace)
    records = release.read_json(workspace / "parse_ledger.json")["records"]
    employees = [(row["person"], tuple(row["key_boxes"][k] for k in release.W2_FIELDS.values()))
                 for row in records if row["form_type"] == "W-2"]
    assert sorted(employees) == [("primary", (81000, 10000, 81000, 81000, 3100)),
                                 ("spouse", (57000, 6000, 57000, 57000, 2700))]
    result = release.read_json(workspace / "result.json")
    profile = release.read_json(workspace / "taxpayer_profile.json")
    law = release.read_json(workspace / release.LAW)
    kwargs = scenario._rate_kwargs(profile, law, "MFJ", result)
    baseline = scenario.compute_scenario(scenario.extract_baseline_inputs(result), {}, **kwargs)
    assert baseline["agi"] == result["form_1040"]["line_11_agi"]
    # AGI comes before the brackets; the joint rate path shows only past them.
    assert (baseline["taxable_income"], baseline["total_federal_tax"]) == (111000, 13933)
    # QDCG ordinary $106,500 gives $11,157 + 22% of $9,550. Add 15% of $4,500.
    _assert_lines(result["form_1040"], FEDERAL | {
        "line_12_standard_deduction": 31500, "line_15_taxable_income": 111000,
        "line_16_tax": 13933, "line_24_total_tax": 13933, "line_25a_w2_withholding": 16000,
        "line_33_total_payments": 16000, "line_35a_refund": 2067})
    # Schedule Y gives $3,974.82 + 8% of $16,004 before two exemption credits.
    _assert_lines(result["california_540"], CALIFORNIA | {
        "line_18": 11412, "line_19": 131088, "line_31": 5255.14, "line_32": 306,
        "line_64": 4949.14, "line_71": 5800, "line_78": 5800, "line_115": 850.86})
    _assert_ready(workspace)
    _package(workspace, "--pdf", "--out", "joint-package.pdf")
    assert (workspace / "joint-package.pdf").read_bytes().startswith(b"%PDF")
    # Both exports print the hand-worked joint figures, so a renderer that drops
    # the spouse's withholding or prints another refund cannot pass.
    printed = {"Line 25a — w2 withholding $16,000.00", "Line 33 — total payments $16,000.00",
               "Line 35a — refund $2,067.00", "Ca withholding box17 $5,800.00", "Ca refund $850.86",
               "Ca filing status MFJ"}
    assert printed <= _pdf_lines(workspace, "joint-package.pdf")
    # The summary also prints the federal status and the 540 lines one by one.
    assert printed | {"Filing status: MFJ", "Line 71 $5,800.00", "Line 115 $850.86"} <= _pdf_lines(workspace)


def test_joint_uncapped_loss_blocks_release(workspace):
    release.joint_employees(workspace)
    release._document(workspace / "documents/broker.pdf", "Synthetic Form 1099-B", [
        ("Box 1d Proceeds", "10,000.00"), ("Box 1e Cost basis", "19,000.00"),
        ("Holding period", "Long-term"), ("Basis reported to IRS", "Yes"),
    ])
    records = release.parse_sources(workspace)
    release.run(workspace, "capabilities", "--json")
    release.prepare_return(workspace, records)
    # The full loss reaches line 7 despite internally consistent Schedule D nets.
    release.record_deduction(workspace)
    assert "line 7" in release.run(workspace, "return_builder", expected=2)
    _assert_refused(workspace, "return_builder")
    path = workspace / "result.json"
    result = release.read_json(path)
    result["form_1040"]["line_7_capital_gain"] = -3000
    release.write_json(path, result)
    release.run(workspace, "return_builder")
    release.record_deduction(workspace)
    release.validate(workspace)
    result = release.read_json(path)
    assert result["form_1040"]["line_11_agi"] == 135000
    assert result["schedule_d"]["loss_carryforward_to_next_year"] == {"short_term": 0, "long_term": 6000}
    _assert_ready(workspace)
    _package(workspace, "--pdf", "--out", "loss-package.pdf")


def test_joint_basis_change_requires_corrected_source(workspace):
    release.joint_employees(workspace)
    release.compute(workspace)
    path = workspace / "result.json"
    result = release.read_json(path)
    schedule = result["schedule_d"]
    long = schedule["part_ii_long_term"]
    direct = long["line_8a_1099b_box_d"]
    for row in (direct, direct["sales"][0]):
        row.update(cost=9500, gain=500)
    long["line_15_net_long_term"] = schedule["line_16_combined"] = result["form_1040"]["line_7_capital_gain"] = 500
    release.write_json(path, result)
    release.run(workspace, "return_builder")
    release.record_deduction(workspace)
    release.run(workspace, "return_builder", "--check")
    assert "Broker sales" in release.run(workspace, "tie_out", "--json", expected=2)
    _assert_refused(workspace, "the tie_out gate recorded")
    release._document(workspace / "documents" / "broker.pdf", "Corrected synthetic Form 1099-B", [
        ("Box 1d Proceeds", "10,000.00"), ("Box 1e Cost basis", "9,500.00"),
        ("Holding period", "Long-term"), ("Basis reported to IRS", "Yes"),
    ])
    assert json.loads(release.run(workspace, "tie_out", "--json", expected=2))["changed_sources"]
    release.compute(workspace)
    assert release.read_json(path)["form_1040"]["line_7_capital_gain"] == 500
    _assert_ready(workspace)
    _package(workspace, "--pdf", "--out", "corrected.pdf")
    assert (workspace / "corrected.pdf").read_bytes().startswith(b"%PDF")


def test_a_large_document_that_was_read_once_stops_the_final_package(workspace):
    release.compute(workspace)
    path, record = next((path, record) for path, record in parse_records.read_records(workspace) if record["form_type"] == "W-2")

    def built(second):
        parse_records.write_record(workspace, {key: value for key, value in record.items() if key != "second_read"} | ({"second_read": second} if second else {}))
        said = release.run(workspace, "parse_records", "--build-ledger")
        release.validate(workspace)
        return said
    assert path.name in built(None).replace(".pdf", ".record.json")
    _assert_refused(workspace, "no second reader took")
    built("match")
    _assert_refused(workspace, "no second reader took")
    assert "Read a second time" not in built(record["second_read"])
    _assert_ready(workspace, forms=("form_1040", "schedule_d", "california_540"))
