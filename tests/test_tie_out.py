"""Tests for the parse-to-return tie-out (agents/lib/tie_out.py, Epic A).

The invariant under test: a parsed document that never landed on a return
line is DETERMINISTICALLY caught, not hopefully noticed.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agents.lib import tie_out as T  # noqa: E402
from tests.skill_text import listed_boxes, skill_text  # noqa: E402
from tests.test_misc_income import source as misc_source  # noqa: E402

REPO = Path(__file__).resolve().parent.parent

# Quarterly §6621 underpayment rates spanning the PFIC recompute test horizon.
_PFIC_6621 = [{"effective_from": f"{y}-{m:02d}-01", "annual_rate": 0.08}
              for y in range(2014, 2027) for m in (1, 4, 7, 10)]
_HIST_RATE_ALL = {y: 0.37 for y in range(2014, 2026)}


def _record(doc_id="w2-acme", file="documents/W2_Acme.pdf", form_type="W-2",
            payer="Acme", person="primary", key_boxes=None, skipped=None,
            foreign=None, **more):
    rec = {**more,"doc_id": doc_id, "file": file, "form_type": form_type,
           "payer": payer, "person": person,
           "key_boxes": key_boxes if key_boxes is not None
           else {"wages": 100000.0, "federal_withholding_w2": 12000.0},
           "skipped": skipped}
    if foreign is not None:
        rec["foreign"] = foreign
    return rec


def _ledger(*records):
    return T.load_ledger({"records": list(records)})


def _result(wages=100000.0, w2_wh=12000.0, **extra_1040):
    # line 1a = W-2 box 1 (what the wages category ties to); line 1z = 1a–1h
    # sum. Equal here unless a test sets line_1h explicitly via extra_1040.
    f = {"line_1a_wages": wages, "line_1z_total_wages": wages,
         "line_25a_w2_withholding": w2_wh}
    f.update(extra_1040)
    return {"form_1040": f}


def _refund_only_case():
    rec=_record(doc_id='g',file='documents/1099G.pdf',form_type='1099-G',payer='FTB',
        key_boxes={'state_refund_1099g':800,'unemployment_compensation':0,'government_family_leave':0})
    rec['government_benefits']={'tax_year':2025,'form_revision':'03/2024','box_1':0,'box_10':None,
        'unemployment_repaid':0,'unemployment_contribution_reduction':0,'reviewed':True,'family_programs':[]}
    recs=_ledger(rec)
    result={'meta':{'tax_year':2025},'form_1040':{'line_8_schedule1_other':0}}
    result['schedule_1_government_benefits']=T.derive_government_workpaper(recs,result,{'tax_year':2025})
    return recs,result


# --------------------------------------------------------------------------
# ledger validation
# --------------------------------------------------------------------------

def test_valid_ledger_loads():
    recs = _ledger(_record())
    assert len(recs) == 1
    assert dict(recs[0].key_boxes)["wages"] == 100000.0


def test_unknown_category_hard_errors():
    """A category typo would silently drop the amount from the sums."""
    with pytest.raises(T.TieOutError, match="unknown category"):
        _ledger(_record(key_boxes={"wagess": 100000.0}))


def test_duplicate_doc_id_rejected():
    with pytest.raises(T.TieOutError, match="duplicate doc_id"):
        _ledger(_record(), _record(file="documents/other.pdf"))


def test_duplicate_file_rejected():
    """Codex P2 round 4: two records for one physical document double-count
    its amounts while still passing coverage — hard error."""
    with pytest.raises(T.TieOutError, match="duplicate file"):
        _ledger(_record(), _record(doc_id="w2-acme-again"))


@pytest.mark.parametrize("raw", [r"documents\W2.pdf", "./documents/W2.pdf"])
def test_legacy_source_paths_load_in_canonical_spelling(raw):
    record, = _ledger(_record(file=raw))
    assert record.file == "documents/W2.pdf"


def test_source_path_aliases_are_duplicates_before_summing_wages():
    with pytest.raises(T.TieOutError, match="duplicate file documents/W2.pdf"):
        _ledger(_record(file="documents/W2.pdf"), _record(doc_id="alias", file=r"documents\W2.pdf"))


@pytest.mark.parametrize("raw", [
    "/abs/documents/W2.pdf",
    r"C:\ws\documents\W2.pdf",
    r"C:documents\W2.pdf",
    r"\\server\share\documents\W2.pdf",
    "documents/../result.json",
    r"documents\sub\..\W2.pdf",
    "summaries/x.md",
])
def test_source_paths_must_stay_under_documents(raw):
    with pytest.raises(T.TieOutError, match=r"records\[0\]\.file: source path"):
        _ledger(_record(file=raw))


def test_non_skipped_record_needs_key_boxes():
    """An empty parse is either an explicit skip or a bug — never a silent
    empty record that trivially passes the sums."""
    with pytest.raises(T.TieOutError, match="must carry key_boxes"):
        _ledger(_record(key_boxes={}))


def test_skipped_record_needs_reason():
    with pytest.raises(T.TieOutError, match="non-empty reason"):
        _ledger(_record(key_boxes={}, skipped="  "))


def test_skipped_record_with_reason_ok():
    recs = _ledger(_record(key_boxes={}, skipped="duplicate of W2_Acme_copy.pdf"))
    assert recs[0].skipped.startswith("duplicate")


def test_skipped_record_with_key_boxes_rejected():
    """Codex P2 round 3: a skipped record carrying amounts earns coverage
    credit while its dollars vanish from the sums — the exact intake-drop the
    gate exists to catch. Hard error."""
    with pytest.raises(T.TieOutError, match="SKIPPED record must not carry"):
        _ledger(_record(key_boxes={"wages": 50000.0}, skipped="oops"))


def test_negative_amount_rejected_for_unsigned_category():
    with pytest.raises(T.TieOutError, match="cannot be negative"):
        _ledger(_record(key_boxes={"wages": -5.0}))


_QTP_PROFILE = {"filing_status": "mfj"}


def _qtp_row(gross=5300, earnings=950, *, on_return=True, doc_id="qtp", **changes):
    inputs = {"qtp_qualified_expenses": 8300, "credit_qualified_expenses": 8300, "tax_free_assistance": 3100,
              "credit": None, "credit_expenses_allocated": 0, "credit_on_return": False, "aotc_eligible": True,
              "qtp_distributions": [{"doc_id": doc_id, "use": "postsecondary", "box_1": gross, "box_2": earnings,
                                     "box_3": round(gross - earnings, 2), "box_7_code": None,
                                     "recipient": "beneficiary", "recipient_on_return": on_return}]}
    inputs.update(changes)
    return T.compute_qtp_coordination(**inputs)


def _qtp_record(gross=5300, earnings=950, doc_id="qtp", form_type="1099-Q"):
    return _record(doc_id=doc_id, file=f"documents/{doc_id}.pdf", form_type=form_type,
                   key_boxes={"qtp_gross_distribution": gross, "qtp_earnings": earnings})


def _qtp_case(gross=5300, earnings=950, *, on_return=True):
    ledger = _ledger(_qtp_record(gross, earnings))
    row = _qtp_row(gross, earnings, on_return=on_return)
    return ledger, {"meta": {"tax_year": 2025},
                    "form_8863": {"students": [dict(row, student_id="student-1")], "magi": 0,
                                  "aotc_tentative": 0, "llc_tentative": 0},
                    "form_1040": {"line_8_schedule1_other": 0, "line_11_agi": 0}}


def _qtp_problems(ledger, result, profile=None):
    report = T.evaluate(ledger, result, [rec.file for rec in ledger], profile=profile or _QTP_PROFILE)
    return [problem for problem in report.missing_result_targets if problem.startswith("Form 1099-Q: ")]


def test_qtp_ledger_evidence_requires_the_student_workpaper():
    ledger, result = _qtp_case(on_return=False)
    assert not T.evaluate(ledger, result, [ledger[0].file], profile=_QTP_PROFILE).failed
    result.pop("form_8863")
    assert _qtp_problems(ledger, result) == ["Form 1099-Q: each Form 1099-Q needs a coordinated Form 8863 student row"]


@pytest.mark.parametrize(("gross", "earnings"), [(5300, 950.01), (5300.01, 950)])
def test_qtp_rejects_an_amount_that_differs_from_the_ledger_by_a_cent(gross, earnings):
    ledger, result = _qtp_case(on_return=False)
    _, changed_result = _qtp_case(gross=gross, earnings=earnings, on_return=False)
    result["form_8863"] = changed_result["form_8863"]
    assert any("boxes 1 and 2" in problem for problem in _qtp_problems(ledger, result))


def test_qtp_student_rows_must_be_unique_and_match_their_recomputation():
    ledger, result = _qtp_case(on_return=False)
    students = result["form_8863"]["students"]
    students.append(dict(students[0]))
    assert any("unique student_id" in problem for problem in _qtp_problems(ledger, result))
    students.pop()
    students[0]["qtp_taxable_earnings"] = 0
    assert any("disagree with the recomputed worksheet" in problem for problem in _qtp_problems(ledger, result))


def test_qtp_form_records_both_categories_and_1099qa_is_not_a_1099q():
    _, result = _qtp_case(on_return=False)
    one_box = _ledger(_record(doc_id="qtp", file="documents/qtp.pdf", form_type="1099-Q",
                              key_boxes={"qtp_gross_distribution": 5300}))
    assert any("record both Form 1099-Q ledger categories" in problem for problem in _qtp_problems(one_box, result))
    misfiled = _ledger(_qtp_record(form_type="1099-R"))
    assert any("record both Form 1099-Q ledger categories" in problem for problem in _qtp_problems(misfiled, result))
    able = _ledger(_record(doc_id="able", file="documents/able.pdf", form_type="Form 1099-QA",
                           key_boxes={"wages": 1.0}))
    assert _qtp_problems(able, {"meta": {"tax_year": 2025}, "form_1040": {"line_8_schedule1_other": 0}}) == []


def test_qtp_skipped_transfer_is_outside_the_gate():
    transfer = _ledger(_record(doc_id="qtp", file="documents/qtp.pdf", form_type="1099-Q", key_boxes={},
                               skipped="trustee-to-trustee transfer, box 4 checked"))
    assert _qtp_problems(transfer, {"meta": {"tax_year": 2025}, "form_1040": {"line_8_schedule1_other": 0}}) == []


def test_qtp_earnings_reach_schedule1_once():
    ledger, result = _qtp_case()
    with pytest.raises(ValueError, match="confirm remaining Schedule1 income"):
        T.derive_schedule1_other_workpaper(ledger, result, {})
    result["schedule_1_other_income"] = {"remaining_income": 10, "remaining_income_confirmed": True}
    with pytest.raises(ValueError, match="excluding taxable QTP earnings"):
        T.derive_schedule1_other_workpaper(ledger, result, {})
    result["schedule_1_other_income"]["qtp_earnings_excluded_from_remaining"] = True
    workpaper = T.derive_schedule1_other_workpaper(ledger, result, {})
    assert workpaper["qtp_taxable_earnings_on_return"] == 17.92
    assert workpaper["total"] == 27.92
    result["schedule_1_other_income"] = workpaper
    result["form_1040"]["line_8_schedule1_other"] = 27.92
    assert not T.evaluate(ledger, result, [ledger[0].file], profile=_QTP_PROFILE).failed
    result["form_1040"]["line_8_schedule1_other"] = 10
    assert T.evaluate(ledger, result, [ledger[0].file], profile=_QTP_PROFILE).failed


def test_qtp_final_year_loss_ties_as_a_signed_ledger_amount():
    ledger, result = _qtp_case(earnings=-50)
    assert not T.evaluate(ledger, result, [ledger[0].file], profile=_QTP_PROFILE).failed


def _claimed_case(*rows, magi=100000, agi=100000, status="mfj"):
    """Coordinated rows with Form 8863 computed from them, as the skill does."""
    students = [dict(row, student_id=f"student-{i}") for i, row in enumerate(rows)]
    ledger = _ledger(*(_qtp_record(dist["box_1"], dist["box_2"], dist["doc_id"])
                       for row in rows for dist in row["qtp_distributions"]))
    credits = T.compute_education_credits(magi, status, students)
    result = {"meta": {"tax_year": 2025},
              "form_1040": {"line_8_schedule1_other": 0, "line_11_agi": agi,
                            "line_20_schedule3_line8": credits["nonrefundable_credit"],
                            "line_29_refundable_aotc": credits["refundable_aotc"]},
              "form_8863": {"students": students, "magi": magi, "aotc_tentative": credits["aotc_tentative"],
                            "llc_tentative": credits["llc_tentative"],
                            "refundable_aotc_line29": credits["refundable_aotc"],
                            "nonrefundable_credit_schedule3_line3": credits["nonrefundable_credit"]}}
    return ledger, result, {"filing_status": status}


def test_qtp_parents_claim_the_credit_the_worksheet_allocated():
    # Pub 970 Example 2 from the parents' side: the student receives the
    # 1099-Q, and the parents' return claims the AOTC on 4000.
    row = _qtp_row(on_return=False, credit="AOTC", credit_expenses_allocated=4000, credit_on_return=True)
    ledger, result, profile = _claimed_case(row)
    assert result["form_8863"]["aotc_tentative"] == 2500
    assert _qtp_problems(ledger, result, profile) == []
    for section, key, value in [("form_8863", "aotc_tentative", 0), ("form_8863", "refundable_aotc_line29", 1001),
                                ("form_1040", "line_29_refundable_aotc", 1001),
                                ("form_8863", "nonrefundable_credit_schedule3_line3", 1500.01)]:
        changed = {**result, section: {**result[section], key: value}}
        assert any("compute Form 8863 from form_8863.students" in problem
                   for problem in _qtp_problems(ledger, changed, profile)), key
    # The Credit Limit Worksheet may lower the nonrefundable part.
    limited = {**result, "form_8863": {**result["form_8863"], "nonrefundable_credit_schedule3_line3": 900}}
    assert _qtp_problems(ledger, limited, profile) == []
    disagreeing = {**result, "meta": {"tax_year": 2025, "filing_status": "MFS"}}
    assert any("one filing status" in problem for problem in _qtp_problems(ledger, disagreeing, profile))
    # Form 8863 line 7: the under-24 rules move the refundable 40% back.
    checked = {**result, "form_1040": {**result["form_1040"], "line_29_refundable_aotc": 0, "line_20_schedule3_line8": 2500},
               "form_8863": {**result["form_8863"], "no_refundable_aotc_checkbox": True,
                             "refundable_aotc_line29": 0, "nonrefundable_credit_schedule3_line3": 2500}}
    assert _qtp_problems(ledger, checked, profile) == []
    unrecorded = {**result, "form_1040": {key: value for key, value in result["form_1040"].items()
                                          if key != "line_11_agi"}}
    assert any("at least Form 1040 line 11" in problem for problem in _qtp_problems(ledger, unrecorded, profile))


def test_qtp_return_without_a_credit_needs_no_magi():
    ledger, result = _qtp_case(on_return=False)
    del result["form_8863"]["magi"]
    assert _qtp_problems(ledger, result) == []
    result["form_8863"]["students"].append({"student_id": "plain", "qualified_expenses": 4000, "aotc_eligible": True})
    result["form_8863"]["aotc_tentative"] = 2500
    assert any("form_8863.magi must be recorded" in problem for problem in _qtp_problems(ledger, result))


def test_qtp_students_own_return_carries_the_parents_allocation():
    # Pub 970 Example 2 on the student's return: the parents' AOTC
    # allocation lowers the AQEE here too, and this return claims no credit,
    # so its own MAGI and phase-out do not limit the allocation.
    row = _qtp_row(credit="AOTC", credit_expenses_allocated=4000, credit_on_return=False)
    ledger, result, profile = _claimed_case(row, magi=0, agi=30000, status="mfs")
    assert row["qtp_taxable_earnings_on_return"] == 734.91
    assert _qtp_problems(ledger, result, profile) == []


def test_qtp_plain_student_rows_join_the_tentative_credits():
    row = _qtp_row(on_return=False, credit="LLC", credit_expenses_allocated=4000, credit_on_return=True)
    ledger, result, profile = _claimed_case(row)
    students = result["form_8863"]["students"] + [{"student_id": "plain", "qualified_expenses": 4000, "aotc_eligible": True}]
    credits = T.compute_education_credits(100000, "mfj", students)
    result["form_1040"]["line_20_schedule3_line8"] = credits["nonrefundable_credit"]
    result["form_8863"].update(students=students, aotc_tentative=2500, refundable_aotc_line29=1000,
                               nonrefundable_credit_schedule3_line3=credits["nonrefundable_credit"])
    result["form_1040"]["line_29_refundable_aotc"] = 1000
    assert _qtp_problems(ledger, result, profile) == []


@pytest.mark.parametrize(("status", "magi"), [("mfs", 100000), ("mfj", 180000)])
def test_qtp_refuses_an_allocation_the_claimed_credit_cannot_use(status, magi):
    # No credit is figured on an MFS return or past the phase-out, so no
    # expenses were taken into account: allocating them would tax 734.91
    # of earnings instead of 17.92 for nothing.
    row = _qtp_row(on_return=False, credit="AOTC", credit_expenses_allocated=4000, credit_on_return=True)
    ledger, result, profile = _claimed_case(row, magi=magi, agi=magi, status=status)
    assert any("allows no education credit" in problem for problem in _qtp_problems(ledger, result, profile))


def test_qtp_claimed_credit_needs_magi_at_least_line_11():
    row = _qtp_row(on_return=False, credit="AOTC", credit_expenses_allocated=4000, credit_on_return=True)
    ledger, result, profile = _claimed_case(row, magi=90000, agi=100000)
    assert any("at least Form 1040 line 11" in problem for problem in _qtp_problems(ledger, result, profile))
    # A cent below passes, and so do whole dollars rounded half up, as on
    # Form 8962; rounded down, or half to even, they do not.
    for magi, agi, passes in [(85000.49, 85000.50, True), (85000.48, 85000.49, True),
                              (100000.01, 100000.02, True), (85000, 85000.40, True),
                              (85000, 85000.50, False), (85000, 85000.60, False)]:
        ledger, result, profile = _claimed_case(row, magi=magi, agi=agi)
        assert (_qtp_problems(ledger, result, profile) == []) is passes, (magi, agi)
    # A sibling's plain credit, figured at a MAGI from before this return's
    # taxable 529 earnings, is held to the same floor.
    row = _qtp_row(9000, 950, on_return=True)
    ledger, result, profile = _claimed_case(row, magi=165000, agi=165000)
    students = result["form_8863"]["students"] + [{"student_id": "plain", "qualified_expenses": 4000, "aotc_eligible": True}]
    credits = T.compute_education_credits(165000, "mfj", students)
    result["form_1040"]["line_20_schedule3_line8"] = credits["nonrefundable_credit"]
    result["form_8863"].update(students=students, aotc_tentative=2500,
                               refundable_aotc_line29=credits["refundable_aotc"],
                               nonrefundable_credit_schedule3_line3=credits["nonrefundable_credit"])
    result["form_1040"]["line_29_refundable_aotc"] = credits["refundable_aotc"]
    assert _qtp_problems(ledger, result, profile) == []
    result["form_1040"]["line_11_agi"] = 165000 + row["qtp_taxable_earnings_on_return"]
    assert any("at least Form 1040 line 11" in problem for problem in _qtp_problems(ledger, result, profile))


def test_qtp_llc_allocations_share_the_returns_10000_limit():
    # Two LLC students at 6000 each: the credit takes 10000 in all, so
    # allocating 12000 would over-state both students' taxable earnings.
    rows = [_qtp_row(8000, 2000, on_return=False, doc_id=f"qtp-{i}", tax_free_assistance=0, credit="LLC",
                     credit_expenses_allocated=amount, credit_on_return=True)
            for i, amount in enumerate((6000, 6000))]
    ledger, result, profile = _claimed_case(*rows)
    assert result["form_8863"]["llc_tentative"] == 2000
    assert any("12,000.00, 2,000.00 over the $10,000 limit" in problem
               for problem in _qtp_problems(ledger, result, profile))
    rows = [_qtp_row(8000, 2000, on_return=False, doc_id=f"qtp-{i}", tax_free_assistance=0, credit="LLC",
                     credit_expenses_allocated=5000, credit_on_return=True) for i in range(2)]
    ledger, result, profile = _claimed_case(*rows)
    assert _qtp_problems(ledger, result, profile) == []
    result["form_8863"]["llc_tentative"] = 1000
    assert any("compute Form 8863 from" in problem for problem in _qtp_problems(ledger, result, profile))
    # Exactly 10000.00 in cents, which a float sum puts a hair above.
    row = _qtp_row(8000, 2000, on_return=False, tax_free_assistance=0, credit="LLC",
                   credit_expenses_allocated=44.05, credit_on_return=True)
    ledger, result, profile = _claimed_case(row)
    result["form_8863"]["students"] += [{"student_id": str(amount), "qualified_expenses": amount, "aotc_eligible": False}
                                        for amount in (1565.41, 8390.54)]
    result["form_1040"]["line_20_schedule3_line8"] = 2000
    result["form_8863"]["llc_tentative"] = 2000
    result["form_8863"]["nonrefundable_credit_schedule3_line3"] = 2000
    assert _qtp_problems(ledger, result, profile) == []


def _credit_only(*students, magi=100000, status="mfj"):
    """A return that claims a credit and has no 529 plan."""
    ledger = _ledger(_record())
    credits = T.compute_education_credits(magi, status, list(students))
    result = _result()
    result["form_1040"].update(line_11_agi=magi, line_20_schedule3_line8=credits["nonrefundable_credit"],
                               line_29_refundable_aotc=credits["refundable_aotc"])
    result["form_8863"] = {"students": list(students), "magi": magi, "aotc_tentative": credits["aotc_tentative"],
                           "llc_tentative": credits["llc_tentative"], "refundable_aotc_line29": credits["refundable_aotc"],
                           "nonrefundable_credit_schedule3_line3": credits["nonrefundable_credit"]}
    return ledger, result, {"filing_status": status}


FRESHMAN = {"student_id": "first", "qualified_expenses": 4000, "aotc_eligible": True}


def _credit_problems(ledger, result, profile):
    report = T.evaluate(ledger, result, [rec.file for rec in ledger], profile=profile)
    return [problem for problem in report.missing_result_targets if problem.startswith("Form 8863: ")]


def test_an_education_credit_without_a_529_plan_is_recomputed():
    ledger, result, profile = _credit_only(FRESHMAN)
    assert (result["form_1040"]["line_29_refundable_aotc"], result["form_1040"]["line_20_schedule3_line8"]) == (1000, 1500)
    assert _credit_problems(ledger, result, profile) == []
    for section, key, value in [("form_8863", "aotc_tentative", 3000), ("form_8863", "refundable_aotc_line29", 2500),
                                ("form_1040", "line_29_refundable_aotc", 2500), ("form_8863", "magi", 90000),
                                ("form_8863", "nonrefundable_credit_schedule3_line3", 2500), ("form_8863", "students", []),
                                ("form_1040", "line_20_schedule3_line8", 0)]:
        changed = {**result, section: {**result[section], key: value}}
        assert _credit_problems(ledger, changed, profile), key


def test_a_credit_in_whole_dollars_is_the_same_credit():
    # MFJ at 171,111.20: (180,000 - 171,111.20) / 20,000 = 0.44444 of 2,500 is 1,111.10, 40% of it refundable.
    ledger, result, profile = _credit_only(FRESHMAN, magi=171111.20)
    form, section = result["form_1040"], result["form_8863"]
    assert (form["line_29_refundable_aotc"], form["line_20_schedule3_line8"]) == (444.44, 666.66)
    assert _credit_problems(ledger, result, profile) == []
    form.update(line_29_refundable_aotc=444, line_20_schedule3_line8=667)
    assert _credit_problems(ledger, result, profile) == []
    section.update(refundable_aotc_line29=444, nonrefundable_credit_schedule3_line3=667)
    assert _credit_problems(ledger, result, profile) == []
    for part, key, value in [(form, "line_29_refundable_aotc", 445), (form, "line_20_schedule3_line8", 666),
                             (section, "nonrefundable_credit_schedule3_line3", 668), (section, "refundable_aotc_line29", 443)]:
        kept = part[key]
        part[key] = value
        assert _credit_problems(ledger, result, profile), key
        part[key] = kept
    # 833.33 rounds down, so line 20 can be below the credit in cents.
    ledger, result, profile = _credit_only(FRESHMAN, magi=168888.92)
    assert result["form_1040"]["line_20_schedule3_line8"] == 833.33
    result["form_1040"]["line_20_schedule3_line8"] = 833
    assert _credit_problems(ledger, result, profile) == []


def test_two_credits_are_rounded_one_by_one():
    # 666.66 of the AOTC and 499.55 of the LLC: 667 + 500 = 1,167, and the sum 1,166.21 is 1,166.
    second = {"student_id": "second", "qualified_expenses": 5620, "aotc_eligible": False}
    for shown, passes in ((1166, True), (1167, True), (1168, False)):
        ledger, result, profile = _credit_only(FRESHMAN, second, magi=171111.20)
        assert result["form_8863"]["nonrefundable_credit_schedule3_line3"] == 1166.21
        result["form_8863"]["nonrefundable_credit_schedule3_line3"] = result["form_1040"]["line_20_schedule3_line8"] = shown
        assert (_credit_problems(ledger, result, profile) == []) is passes, shown


@pytest.mark.parametrize("foreign, carried, passes", [
    (1500, 1500, False), (1500, 3000, True), (1500, 3400, True), (10.60, 1510.60, True), (10.60, 1511, True), (10.40, 1510, True),
    (10.60, 1510, False)])
def test_line_20_holds_the_foreign_tax_credit_too(foreign, carried, passes):
    ledger, result, profile = _credit_only(FRESHMAN)
    result["form_1040"].update(schedule_3_line_1_foreign_tax_credit=foreign, line_20_schedule3_line8=carried)
    assert (_credit_problems(ledger, result, profile) == []) is passes


def test_line_20_may_round_only_the_sum():
    # 833.63 + 10.60 = 844.23, and 834 + 11 = 845. A line 20 of 844 is right as well.
    ledger, result, profile = _credit_only(FRESHMAN, magi=168884.92)
    assert result["form_1040"]["line_20_schedule3_line8"] == 833.63
    result["form_1040"].update(schedule_3_line_1_foreign_tax_credit=10.60, line_20_schedule3_line8=844)
    assert _credit_problems(ledger, result, profile) == []


@pytest.mark.parametrize("change, passes", [
    ({}, False), ({"credit": None, "qualified_expenses": 0}, True), ({"credit": "LLC"}, False)])
def test_a_student_whose_credit_was_never_worked_out_is_refused(change, passes):
    ledger, result, profile = _credit_only(FRESHMAN)
    result["form_1040"].update(line_20_schedule3_line8=0, line_29_refundable_aotc=0)
    result["form_8863"] = {"students": [FRESHMAN | change], "magi": 100000, "aotc_tentative": 0, "llc_tentative": 0,
                           "refundable_aotc_line29": 0, "nonrefundable_credit_schedule3_line3": 0}
    assert (_credit_problems(ledger, result, profile) == []) is passes


@pytest.mark.parametrize("value", ["1500", float("nan"), True, [1500]])
def test_a_credit_that_is_not_a_number_is_refused(value):
    for part, key in (("form_8863", "nonrefundable_credit_schedule3_line3"), ("form_1040", "line_20_schedule3_line8")):
        ledger, result, profile = _credit_only(FRESHMAN)
        result[part][key] = value
        assert _credit_problems(ledger, result, profile), key


def test_a_credit_line_with_no_form_8863_is_refused():
    ledger, result, profile = _credit_only(FRESHMAN)
    del result["form_8863"]["students"]
    assert "form_8863.students" in _credit_problems(ledger, result, profile)[0]
    del result["form_8863"]
    assert "form_8863.students" in _credit_problems(ledger, result, profile)[0]


@pytest.mark.parametrize("magi, status", [(180000, "mfj"), (90000, "single"), (50000, "mfs")])
def test_a_credit_that_the_income_or_the_status_ends_is_refused(magi, status):
    ledger, result, profile = _credit_only(FRESHMAN)
    result["form_1040"]["line_11_agi"] = result["form_8863"]["magi"] = magi
    assert _credit_problems(ledger, result, {"filing_status": status})


def test_one_student_cannot_have_two_rows():
    twin = FRESHMAN | {"student_id": "second"}
    assert _credit_problems(*_credit_only(FRESHMAN, twin)) == []
    for other in (FRESHMAN, twin | {"student_id": " first "}, {k: v for k, v in twin.items() if k != "student_id"}):
        assert "student_id" in _credit_problems(*_credit_only(FRESHMAN, other))[0]
    # A 529 student and a plain row for the same student.
    row = _qtp_row(on_return=False, credit="AOTC", credit_expenses_allocated=4000, credit_on_return=True)
    ledger, result, profile = _claimed_case(row)
    result["form_8863"]["students"].append(FRESHMAN | {"student_id": "student-0"})
    assert any("student_id" in problem for problem in _qtp_problems(ledger, result, profile))


def test_a_return_without_a_credit_needs_no_form_8863_figures():
    ledger, result, profile = _credit_only(FRESHMAN)
    result["form_1040"].update(line_20_schedule3_line8=0, line_29_refundable_aotc=0)
    result["form_8863"] = {"students": [], "magi": 0, "aotc_tentative": 0, "llc_tentative": 0,
                           "refundable_aotc_line29": 0, "nonrefundable_credit_schedule3_line3": 0}
    assert _credit_problems(ledger, result, profile) == []


def test_ca_qtp_over_distribution_requires_the_3805p_capability_flag(monkeypatch):
    from agents.lib import capabilities

    ledger, result = _qtp_case(gross=9000)
    profile = {"filing_status": "mfj", "address": {"state": "CA"}, "flags": {"ca_has_other_taxes": False}}
    report = T.evaluate(ledger, result, [ledger[0].file], profile=profile)
    assert any("FTB 3805P review" in problem for problem in report.missing_result_targets)
    profile["flags"]["ca_has_other_taxes"] = True
    assert not T._qtp_checks(ledger, result, profile)
    # The state is the one the ca_other_taxes rule reads, not the address:
    # a 540NR plan elsewhere needs the flag, and an IT-203 plan does not.
    profile = {"filing_status": "mfj", "address": {"state": "TX"}}
    assert not T._qtp_checks(ledger, result, profile)
    monkeypatch.setattr(capabilities, "_filing_state", lambda _profile: "CA")
    assert T._qtp_checks(ledger, result, profile)
    monkeypatch.setattr(capabilities, "_filing_state", lambda _profile: "NY")
    assert not T._qtp_checks(ledger, result, {**profile, "address": {"state": "CA"}})


def test_qtp_no_taxable_earnings_here_needs_no_3805p_flag():
    ledger, result = _qtp_case(gross=9000, earnings=0)
    assert not T._qtp_checks(ledger, result, {"filing_status": "mfj", "address": {"state": "CA"}})


def test_nan_amount_rejected():
    with pytest.raises(T.TieOutError, match="finite"):
        _ledger(_record(key_boxes={"wages": float("nan")}))


def test_bool_amount_rejected():
    with pytest.raises(T.TieOutError, match="must be a number"):
        _ledger(_record(key_boxes={"wages": True}))


def test_bad_person_rejected():
    with pytest.raises(T.TieOutError, match="primary/spouse/joint"):
        _ledger(_record(person="taxpayer"))


def test_wages_tie_to_line_1a_not_1z_with_line_1h_income():
    """Codex P1 (PR #47): the W-2 ledger total ties to line 1a, not line 1z.
    A return with $100K W-2 wages plus $350 of line-1h income (a J2 ESPP
    disqualifying-disposition ordinary component the former employer omitted)
    has line_1z = 100350 but line_1a = 100000 — it must still PASS."""
    recs = _ledger(_record(key_boxes={"wages": 100000.0}))
    result = _result(wages=100000.0, line_1z_total_wages=100350.0,
                     line_1h_other_earned_income=350.0)
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"])
    wage_check = next(c for c in report.sum_checks if c.category == "wages")
    assert wage_check.result_total == 100000.0 and wage_check.ok


def test_malformed_payload_rejected():
    with pytest.raises(T.TieOutError, match="'records' list"):
        T.load_ledger({"docs": []})


# --------------------------------------------------------------------------
# foreign marker → FBAR set-difference (G2)
# --------------------------------------------------------------------------

def test_foreign_payers_collected_including_skips():
    """A skipped duplicate scan of a foreign bank still evidences the
    account — /tax-fbar's set-difference must see it."""
    recs = _ledger(
        _record(),  # domestic W-2, no foreign field
        _record(doc_id="fb", file="documents/ForeignBank.pdf",
                form_type="1099-INT-equivalent", payer="Deutsche Bank",
                key_boxes={"taxable_interest": 300.0}, foreign=True),
        _record(doc_id="fb2", file="documents/ForeignBank_copy.pdf",
                form_type="1099-INT-equivalent", payer="Deutsche Bank",
                key_boxes={}, skipped="duplicate scan", foreign=True))
    assert T.foreign_payers(recs) == ["Deutsche Bank"]
    assert recs[0].foreign is False


def test_non_bool_foreign_rejected():
    with pytest.raises(T.TieOutError, match="foreign must be a boolean"):
        _ledger(_record(foreign="yes"))


# --------------------------------------------------------------------------
# A3 — second-read verification for high-value records
# --------------------------------------------------------------------------

def test_high_value_record_without_second_read_advisory():
    """Any key box ≥ $10K without a second_read outcome draws an advisory —
    visible, never a silent skip, never a hard failure."""
    recs = _ledger(_record())  # wages 100k, no second_read
    report = T.evaluate(recs, _result(), ["documents/W2_Acme.pdf"])
    assert not report.failed
    assert any("second-read" in a and "w2-acme" in a for a in report.advisories)


def test_schedule_1a_tips_overtime_draw_advisory():
    """A parsed tips/overtime figure feeds the Schedule 1-A deduction (line
    13b) — it must draw a to-verify advisory so a parsed statement with line
    13b left at $0 (a dropped deduction) can't silently report 'Tied out'."""
    recs = _ledger(_record(
        doc_id="w2-diner", file="documents/W2_Diner.pdf",
        key_boxes={"wages": 40000.0, "qualified_tips": 8000.0,
                   "qualified_overtime_premium": 3000.0}))
    report = T.evaluate(recs, _result(wages=40000.0, w2_wh=0.0),
                        ["documents/W2_Diner.pdf"])
    assert not report.failed  # informational — advisory, not a gate failure
    assert any("qualified_tips" in a and "line 13b" in a
               for a in report.advisories)
    assert any("qualified_overtime_premium" in a and "line 13b" in a
               for a in report.advisories)


def test_second_read_match_clears_advisory():
    rec = _record()
    rec["source_sha256"] = "a" * 64
    rec["second_read"] = {"source_sha256": "a" * 64, "amounts": dict(rec["key_boxes"])}
    report = T.evaluate(T.load_ledger({"records": [rec]}), _result(),
                        ["documents/W2_Acme.pdf"])
    assert not any("second-read" in a for a in report.advisories)


def test_low_value_record_needs_no_second_read():
    recs = _ledger(_record(key_boxes={"taxable_interest": 500.0}))
    report = T.evaluate(recs, {"form_1040": {"line_2b_taxable_interest": 500.0}},
                        ["documents/W2_Acme.pdf"])
    assert not any("second-read" in a for a in report.advisories)


def test_invalid_second_read_value_rejected():
    """An unrecognized value must not silently count as verified."""
    rec = _record()
    rec["second_read"] = "verified"
    with pytest.raises(T.TieOutError, match="second_read"):
        T.load_ledger({"records": [rec]})


# --------------------------------------------------------------------------
# A4 — expected_sources consumption (missing payer diff)
# --------------------------------------------------------------------------

def test_missing_expected_payer_surfaces():
    recs = _ledger(_record())  # payer "Acme"
    missing = T.missing_expected_payers(recs, {
        "_comment": "skipped",
        "w2_employers": ["Acme Corp"],
        "interest_payers": ["Chase Bank"],
        "brokerages": []})
    assert missing == ["Chase Bank"]  # Acme matched by normalized substring


def test_expected_payer_token_subset_matching_both_directions():
    recs = _ledger(_record(payer="Fidelity Brokerage Services LLC", form_type="1099-B",
                           key_boxes={"capital_proceeds": 100}))
    assert T.missing_expected_payers(
        recs, {"brokerages": ["Fidelity"]}) == []
    short = _ledger(_record(payer="Fidelity", form_type="1099-B", key_boxes={"capital_proceeds": 100}))
    assert T.missing_expected_payers(
        short, {"brokerages": ["Fidelity Brokerage Services LLC"]}) == []


def test_expected_payer_no_mid_word_false_match():
    """A raw substring test would match 'Ally' inside 'Tally Corp' and hide
    the missing payer — token matching must flag it."""
    recs = _ledger(_record(payer="Tally Corp"))
    assert T.missing_expected_payers(
        recs, {"interest_payers": ["Ally"]}) == ["Ally"]


def test_expected_sources_accepts_rollover_object_shapes():
    """P1 caught in review: /tax-rollover writes OBJECT entries, not strings
    — {'name','ein'} employers, {'name','country_code'} payers,
    {'institution',...} foreign accounts. A strings-only validator would
    hard-error on every rolled-over profile."""
    recs = _ledger(_record())  # payer "Acme"
    missing = T.missing_expected_payers(recs, {
        "w2_employers": [{"name": "Acme Corp", "ein": "12-3456789"}],
        "interest_payers": [{"name": "Monzo Bank", "country_code": "GB"}],
        "foreign_accounts": [{"institution": "Deutsche Bank",
                              "country_code": "DE", "account_last4": "1234"}]})
    assert missing == ["Deutsche Bank", "Monzo Bank"]


def test_expected_sources_validation():
    recs = _ledger(_record())
    with pytest.raises(T.TieOutError, match="must be a list"):
        T.missing_expected_payers(recs, {"w2_employers": "Acme"})
    with pytest.raises(T.TieOutError, match="non-empty"):
        T.missing_expected_payers(recs, {"w2_employers": [""]})
    with pytest.raises(T.TieOutError, match="name.*institution"):
        T.missing_expected_payers(recs, {"w2_employers": [{"ein": "12-3456789"}]})
    with pytest.raises(T.TieOutError, match="strings or objects"):
        T.missing_expected_payers(recs, {"w2_employers": [42]})
    with pytest.raises(T.TieOutError, match="must be an object"):
        T.missing_expected_payers(recs, None)
    assert T.missing_expected_payers(recs, {}) == []


def test_expected_forms_use_categories_and_block_when_one_is_missing():
    record = _record(payer="Example broker", form_type="1099-INT", key_boxes={"taxable_interest": 30})
    expected = {"interest_payers": ["Example broker"], "dividend_payers": ["Example broker"]}
    result = {"form_1040": {"line_2b_taxable_interest": 30, "line_3b_ordinary_dividends": 0}}
    report = T.evaluate(_ledger(record), result, [record["file"]], profile={"expected_sources": expected})
    assert report.failed and report.source_issues == (
        "Expected dividend reporting item #1 is missing from the reported intake.",)
    record["form_type"] = "Consolidated 1099"
    record["key_boxes"]["ordinary_dividends"] = 40
    result["form_1040"]["line_3b_ordinary_dividends"] = 40
    assert not T.evaluate(_ledger(record), result, [record["file"]],
                          profile={"expected_sources": expected}).failed
    expected["dividend_payers"] = [{"name": "Different issuer", "resolution": "issuer_confirmed_no_form"}]
    assert not T.evaluate(_ledger(record), result, [record["file"]],
                          profile={"expected_sources": expected}).failed


def test_source_copy_and_correction_need_evidence_and_equal_independent_forms_pass():
    original = dict(_record(person="primary"), source_sha256="a" * 64,
                    source_form={"tax_year": 2025, "series_id": "job"})
    same = dict(original, doc_id="copy", file="documents/copy.pdf")
    result = {"meta": {"tax_year": 2025}, "form_1040": {
        "line_1a_wages": 200000, "line_25a_w2_withholding": 24000}}
    files = [original["file"], same["file"]]
    counted = T.evaluate(_ledger(original, same), result, files)
    assert counted.failed and "Exact duplicate" in counted.source_issues[0]
    independent = dict(same, source_sha256="b" * 64,
                       source_form={"tax_year": 2025, "series_id": "other-job"})
    assert not T.evaluate(_ledger(original, independent), result, files).failed

    result["form_1040"] = {"line_1a_wages": 100000, "line_25a_w2_withholding": 12000}
    copy = dict(same, skipped="duplicate copy", key_boxes={})
    assert T.evaluate(_ledger(original, copy), result, files).failed
    copy["source_form"] = {"duplicate_of": original["doc_id"]}
    reviewed = T.evaluate(_ledger(original, copy), result, files)
    assert not reviewed.failed and "exact copy" in reviewed.source_disclosures[0]

    old = dict(original, skipped="superseded", key_boxes={},
               source_form={"tax_year": 2025, "series_id": "job", "superseded_by": "copy"})
    current = dict(independent, form_type="Form W-2c",
                   source_form={"tax_year": 2025, "series_id": "job", "corrected": True})
    corrected = T.evaluate(_ledger(old, current), result, files)
    assert not corrected.failed and "replaced superseded" in corrected.source_disclosures[0]
    current["source_form"]["series_id"] = "other-job"
    assert T.evaluate(_ledger(old, current), result, files).failed


def _form(doc_id, form_type, payer, digest, person="primary", series=None, **boxes):
    record = dict(_record(doc_id=doc_id, file=f"documents/{doc_id}.pdf", form_type=form_type,
                          payer=payer, person=person, key_boxes=boxes or None), source_sha256=digest)
    if series:
        record["source_form"] = {"tax_year": 2025, "series_id": series}
    return record


def _issues(*records, result=None):
    report = T.evaluate(_ledger(*records), result or {"meta": {"tax_year": 2025}},
                        [r["file"] for r in records])
    return report.source_issues, report.source_disclosures


@pytest.mark.parametrize("second", [
    ("W-2", "Acme", {}),                                   # downloaded twice, new bytes
    ("1099-DIV", "Example Fund Inc", {"ordinary_dividends": 40}),
    ("Consolidated 1099", "Example Fund", {"ordinary_dividends": 40}),
])
def test_byte_different_copies_of_one_statement_are_not_both_counted(second):
    """Only byte-identical copies were caught. A re-download, a longer payer
    name or a consolidated form beside its standalone part counted twice."""
    form_type, payer, boxes = second
    if form_type == "W-2":
        first = _form("first", "W-2", "Acme", "a" * 64)
        other = _form("second", "W-2", payer, "b" * 64)
    else:
        first = _form("first", "1099-DIV", "Example Fund", "a" * 64, ordinary_dividends=40)
        other = _form("second", form_type, payer, "b" * 64, **boxes)
    issues, _ = _issues(first, other)
    assert any("share a payer, recipient and form" in issue for issue in issues), issues
    first["source_form"] = {"tax_year": 2025, "series_id": "account-1"}
    other["source_form"] = {"tax_year": 2025, "series_id": "account-2"}
    assert not any("share a payer" in issue for issue in _issues(first, other)[0])


def test_equal_forms_for_two_recipients_stay_two():
    issues, _ = _issues(_form("primary", "W-2", "Acme", "a" * 64),
                        _form("spouse", "W-2", "Acme", "b" * 64, person="spouse"))
    assert not issues


def test_a_corrected_prefix_keeps_the_1099_k_rules():
    """"Corrected 1099-K" matched no business rule, so one payment on a
    1099-NEC and a corrected 1099-K counted twice with no books."""
    nec = _form("nec", "1099-NEC", "Client", "a" * 64, self_employment_gross=120)
    k = _form("k", "Corrected Form 1099-K", "Processor", "b" * 64, self_employment_gross=120,
              form_1099k_box_1a=120)
    result = {"meta": {"tax_year": 2025}, "schedule_c": {"line_1_gross_receipts": 240}}
    issues, _ = _issues(nec, k, result=result)
    assert any("receipt-level book" in issue for issue in issues), issues
    skipped = dict(k, skipped="overlap", key_boxes={})
    assert any("skipped Form 1099-K" in issue for issue in _issues(nec, skipped, result=result)[0])


def test_a_skip_beside_an_active_form_must_name_its_disposition():
    """A reason alone dropped a real second W-2: wages under-stated, refund
    over-stated. The link is what gets checked."""
    kept = _form("kept", "W-2", "Acme", "a" * 64, series="job")
    second = dict(_form("second", "W-2", "Acme", "b" * 64), skipped="duplicate copy", key_boxes={})
    assert any("skipped beside an active form" in issue for issue in _issues(kept, second)[0])
    second["source_form"] = {"duplicate_of": "kept"}  # but the bytes differ
    assert any("no matching evidence" in issue for issue in _issues(kept, second)[0])


@pytest.mark.parametrize("form", ["W-2", "1099-K"])
def test_a_form_for_another_year_is_left_out_and_named(form):
    """Last year's W-2 stays in many folders. No answer was accepted beside this year's, so a person had to move it."""
    kept = _form("kept", "W-2", "Acme", "a" * 64, wages=100)
    old = dict(_form("old", form, "Acme", "b" * 64), skipped="a 2024 form", key_boxes={}, source_form={"tax_year": 2024})
    issues, disclosures = _issues(kept, old)
    assert issues == () and any("Document #2 is left out as a form for 2024" in line for line in disclosures)
    for year in (None, 2025):
        assert _issues(kept, dict(old, source_form={"tax_year": year} if year else {}))[0], "the year is what sets it apart"
    counted = dict(old, skipped=None, key_boxes={"wages": 5}, form_type="W-2")
    assert any("different filing year" in issue for issue in _issues(kept, counted)[0])
    linked = dict(old, source_form={"tax_year": 2024, "superseded_by": "kept"})
    assert any("different filing year" in issue for issue in _issues(kept, linked)[0])


def test_a_standalone_form_inside_a_consolidated_one_is_included_once():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64,
                         ordinary_dividends=40, capital_proceeds=1000)
    standalone = dict(_form("standalone", "1099-B", "Broker", "b" * 64), skipped="in consolidated",
                      key_boxes={}, source_form={"included_in": "consolidated"})
    result = {"meta": {"tax_year": 2025}}
    issues, disclosures = _issues(consolidated, standalone, result=result)
    assert not [i for i in issues if "standalone" in i or "#2" in i], issues
    assert "Document #2 is reported within consolidated document #1." in disclosures
    w2 = dict(_form("w2", "W-2", "Broker", "c" * 64), skipped="inside", key_boxes={},
              source_form={"included_in": "consolidated"})
    assert any("no matching evidence" in issue for issue in _issues(consolidated, w2, result=result)[0])
    # Only a consolidated form contains another; a standalone 1099-DIV does not.
    single = _form("single", "1099-DIV", "Broker", "d" * 64, ordinary_dividends=40)
    inside_single = dict(standalone, source_form={"included_in": "single"})
    assert any("no matching evidence" in issue for issue in _issues(single, inside_single, result=result)[0])


def _included_business_form(form_type, *, doc_id="business", digest="b" * 64, amount=120):
    boxes = {"self_employment_gross": amount}
    if form_type == "1099-K":
        boxes["form_1099k_box_1a"] = amount
    return dict(_form(doc_id, form_type, "Broker", digest), skipped="in consolidated",
                key_boxes={}, source_form={"included_in": "consolidated", "included_boxes": boxes})


def _included_misc(**changes):
    source = misc_source(box_3=0, box_3_business=0, box_3_other=0, box_4=0, box_5=0, box_6=0)
    source.update(changes)
    return dict(_form("misc", "1099-MISC", "Broker", "d" * 64), skipped="in consolidated",
                key_boxes={}, source_form={"included_in": "consolidated"}, misc_income=source)


def test_included_misc_business_and_withholding_must_be_fully_carried():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64, taxable_interest=40)
    standalone = _included_misc(box_3=900, box_3_business=900, box_4=50)
    issues, disclosures = _issues(consolidated, standalone)
    for category in ("self_employment_gross", "federal_withholding_1099"):
        assert any("Consolidated document #1" in issue and "documents #2" in issue
                   and category in issue for issue in issues)
    assert not disclosures

    consolidated["key_boxes"].update(self_employment_gross=900, federal_withholding_1099=50)
    issues, _ = _issues(consolidated, standalone)
    assert any("reviewed misc_income" in issue for issue in issues)
    consolidated["misc_income"] = misc_source(box_3=0, box_3_business=0, box_3_other=0, box_4=0, box_5=0, box_6=0,
                                               other_business_gross=900, other_federal_withholding=50)
    assert any("Form 1099-MISC section must cover" in issue for issue in _issues(consolidated, standalone)[0])
    consolidated["misc_income"] = standalone["misc_income"]
    issues, disclosures = _issues(consolidated, standalone)
    assert not issues
    assert disclosures == ("Document #2 is reported within consolidated document #1.",)


def test_included_misc_substitute_payments_are_counted_once():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64, miscellaneous_other_income=90)
    standalone = _included_misc(box_8=90)
    consolidated["misc_income"] = standalone["misc_income"]
    ledger = _ledger(consolidated, standalone)
    result = {"meta": {"tax_year": 2025}, "schedule_1_other_income": {
        "remaining_income": 0, "remaining_income_confirmed": True}}
    workpaper = T.derive_schedule1_other_workpaper(ledger, result, {})
    assert workpaper["miscellaneous_other_income"] == 90
    assert not _issues(consolidated, standalone)[0]


def test_included_misc_business_amount_adds_to_included_nec_amount():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64, self_employment_gross=900)
    standalone = _included_misc(box_3=900, box_3_business=900)
    consolidated["misc_income"] = standalone["misc_income"]
    nec = _included_business_form("1099-NEC")
    issues, _ = _issues(consolidated, standalone, nec)
    assert any("documents #2, #3" in issue and "self_employment_gross" in issue
               for issue in issues)
    consolidated["misc_income"] = dict(standalone["misc_income"], other_business_gross=120)
    consolidated["key_boxes"]["self_employment_gross"] = 1020
    assert not _issues(consolidated, standalone, nec)[0]


def test_a_skipped_misc_requires_classification_or_an_active_rental_source():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64, taxable_interest=40)
    no_review = _included_misc()
    del no_review["misc_income"]
    issues, _ = _issues(consolidated, no_review)
    assert any("Document #2 in consolidated document #1" in issue and "reviewed misc_income" in issue
               for issue in issues)
    with pytest.raises(T.TieOutError, match="box1.*active.*rental"):
        _ledger(consolidated, _included_misc(box_1=600))


@pytest.mark.parametrize("side", ["included", "consolidated"])
def test_a_misc_source_from_another_year_is_refused_on_either_side(side):
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64, miscellaneous_other_income=90)
    standalone = _included_misc(box_8=90)
    consolidated["misc_income"] = dict(standalone["misc_income"])
    target = standalone if side == "included" else consolidated
    target["misc_income"] = dict(target["misc_income"], tax_year=2026, form_revision="12/2026")
    assert any("different filing year" in issue for issue in _issues(consolidated, standalone)[0])


@pytest.mark.parametrize("label,form", [
    ("MISC 1099", "1099MISC"), ("Substitute 1099-MISC", "1099MISC"), ("NEC 1099", "1099NEC"),
    ("Stripe Connect 1099-K", "1099K"), ("1099-G Connecticut", None), ("1099-INT Seneca", None),
    ("1099-B Miscellaneous", None), ("Consolidated 1099 (DIV, INT, MISC, B)", None),
    # A bare 1099 named by a word elsewhere.
    ("1099 Form NEC", "1099NEC"), ("1099 Nonemployee Comp (NEC)", "1099NEC"), ("1099 Form MISC", "1099MISC"),
    ("Miscellaneous Income 1099", "1099MISC"), ("1099 Form NEC and MISC", None),
    ("1099 Copy B NEC", "1099NEC"), ("1099 Tax Form NEC", "1099NEC"), ("Form 1099 Rev 2025 NEC", "1099NEC"),
    ("1099 for Nonemployee Compensation", "1099NEC"),
])
def test_a_form_name_counts_only_beside_the_number(label, form):
    # "CONNECT" holds the letters NEC: read anywhere, a 1099-K left both 1099-K rules.
    from agents.lib.tax_computations.federal import source_reconciliation as reconciliation

    base = reconciliation._base_form(label)
    assert base == form if form else base not in ("1099NEC", "1099K", "1099MISC")


@pytest.mark.parametrize("label", ["1099 Form NEC", "1099 Nonemployee Comp (NEC)"])
def test_an_included_nec_under_a_bare_number_keeps_its_amount_check(label):
    # Read as an unknown form, it was only disclosed and its receipts dropped.
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64, taxable_interest=40)
    issues, _ = _issues(consolidated, _included_business_form(label))
    assert any("self_employment_gross" in issue or "included_boxes" in issue for issue in issues), issues


@pytest.mark.parametrize("title", ["Consolidated 1099 (DIV, INT, MISC, B)", "1099-INT/MISC",
                                   "Consolidated 1099-DIV, 1099-INT, 1099-MISC, 1099-B"])
def test_a_statement_title_naming_misc_owes_its_inventory(title):
    # An unrecorded MISC section would skip the box 2, 9, 10 and 15 refusals;
    # a zero inventory clears a dividend-only statement.
    statement = _form("consolidated", title, "Broker", "a" * 64, ordinary_dividends=40)
    with pytest.raises(T.TieOutError, match="misc_income"):
        _ledger(statement)
    statement["misc_income"] = misc_source(box_3=0, box_3_business=0, box_3_other=0, box_4=0, box_5=0, box_6=0)
    assert len(_ledger(statement)) == 1


def test_a_title_naming_another_form_needs_no_misc_inventory():
    statement = _form("brokerage", "1099-B Miscellaneous", "Broker", "a" * 64, ordinary_dividends=40)
    assert len(_ledger(statement)) == 1


@pytest.mark.parametrize("form_type", ["Substitute 1099-MISC", "MISC 1099", "Form 1099 MISC"])
def test_included_misc_spellings_need_their_review(form_type):
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64, miscellaneous_other_income=90)
    standalone = dict(_included_misc(box_8=90), form_type=form_type)
    consolidated["misc_income"] = standalone["misc_income"]
    assert not _issues(consolidated, standalone)[0]
    del standalone["misc_income"]
    assert any("reviewed misc_income" in issue for issue in _issues(consolidated, standalone)[0])


def test_included_interest_still_uses_the_consolidated_disposition():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64, taxable_interest=40)
    interest = dict(_form("interest", "1099-INT", "Broker", "b" * 64), skipped="in consolidated",
                    key_boxes={}, source_form={"included_in": "consolidated"})
    assert _issues(consolidated, interest) == ((), ("Document #2 is reported within consolidated document #1.",))


def test_included_misc_copies_use_one_reviewed_amount_per_digest():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64, miscellaneous_other_income=90)
    standalone = _included_misc(box_8=90)
    consolidated["misc_income"] = standalone["misc_income"]
    copy = dict(standalone, doc_id="misc-copy", file="documents/misc-copy.pdf")
    assert not _issues(consolidated, standalone, copy)[0]
    copy["misc_income"] = dict(standalone["misc_income"], box_8=89)
    assert any("record different amounts" in issue for issue in _issues(consolidated, standalone, copy)[0])


@pytest.mark.parametrize("form_type", ["1099-NEC", "1099-K"])
def test_included_business_source_must_be_fully_carried_by_the_container(form_type):
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64, taxable_interest=40)
    standalone = _included_business_form(form_type)
    result = {"meta": {"tax_year": 2025}, "form_1040": {"line_2b_taxable_interest": 40},
              "schedule_c": {"line_1_gross_receipts": 0}}
    for amount in (None, 119.99):
        if amount is not None:
            consolidated["key_boxes"]["self_employment_gross"] = amount
        issues, disclosures = _issues(consolidated, standalone, result=result)
        assert any("Consolidated document #1" in issue and "documents #2" in issue
                   and "self_employment_gross" in issue for issue in issues)
        assert not disclosures
    consolidated["key_boxes"]["self_employment_gross"] = 120
    result["schedule_c"]["line_1_gross_receipts"] = 120
    ledger = _ledger(consolidated, standalone)
    report = T.evaluate(ledger, result, [record.file for record in ledger])
    gross = next(check for check in report.sum_checks if check.category == "self_employment_gross")
    assert gross.ledger_total == 120 and gross.ok
    assert not report.source_issues
    assert "Document #2 is reported within consolidated document #1." in report.source_disclosures


@pytest.mark.parametrize("included_boxes", [None, {"self_employment_gross": 119, "form_1099k_box_1a": 120}])
def test_included_1099_k_cannot_omit_or_partially_route_box_1a(included_boxes):
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64,
                         self_employment_gross=120)
    standalone = _included_business_form("1099-K")
    if included_boxes is None:
        standalone["source_form"].pop("included_boxes")
    else:
        standalone["source_form"]["included_boxes"] = included_boxes
    issues, disclosures = _issues(consolidated, standalone)
    assert any("Document #2 in consolidated document #1" in issue and "Box 1a" in issue for issue in issues)
    assert not disclosures


def test_included_1099_nec_needs_its_own_box_1_evidence():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64,
                         self_employment_gross=120)
    standalone = _included_business_form("1099-NEC")
    standalone["source_form"].pop("included_boxes")
    issues, disclosures = _issues(consolidated, standalone)
    assert any("Document #2 in consolidated document #1" in issue and "Box 1" in issue for issue in issues)
    assert not disclosures


def test_one_container_amount_cannot_clear_two_separate_business_forms():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64,
                         self_employment_gross=120)
    first = _included_business_form("1099-NEC")
    second = _included_business_form("1099-NEC", doc_id="another", digest="c" * 64)
    issues, _ = _issues(consolidated, first, second)
    assert any("covering all included business receipts from documents #2, #3" in issue for issue in issues)


def test_consolidated_business_link_keeps_the_cross_form_books_gate():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64,
                         self_employment_gross=120)
    nec = _included_business_form("1099-NEC")
    k = _form("active-k", "1099-K", "Processor", "c" * 64,
              self_employment_gross=120, form_1099k_box_1a=120)
    issues, _ = _issues(consolidated, nec, k)
    assert any("receipt-level book" in issue for issue in issues)


def test_mixed_business_forms_in_one_container_cannot_hide_overlap():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64,
                         self_employment_gross=240)
    nec = _included_business_form("1099-NEC")
    k = _included_business_form("1099-K", doc_id="another", digest="c" * 64)
    issues, _ = _issues(consolidated, nec, k)
    assert any("Keep the business forms active separately to trace overlap" in issue for issue in issues)


def test_included_consolidated_interest_keeps_its_existing_disposition():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64, taxable_interest=40)
    interest = dict(_form("interest", "1099-INT", "Broker", "b" * 64), skipped="in consolidated",
                    key_boxes={}, source_form={"included_in": "consolidated"})
    assert _issues(consolidated, interest) == ((), ("Document #2 is reported within consolidated document #1.",))


@pytest.mark.parametrize("routes, refused", [
    ({"self_employment_gross": 12000}, True),
    # Inside a consolidated statement capital_proceeds is the Form 1099-B
    # total, so it cannot account for the rest of Box 1a.
    ({"self_employment_gross": 12000, "capital_proceeds": 8000}, True),
    ({"self_employment_gross": 12000, "personal_1099k": 8000}, False),
    ({"self_employment_gross": 20000, "capital_proceeds": 50000}, False),
])
def test_box_1a_inside_a_consolidated_statement_is_routed_in_full(routes, refused):
    """The routing rule read the label, so a consolidated statement's Form
    1099-K section passed with $8,000 of Box 1a on no line."""
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64,
                         form_1099k_box_1a=20000, **routes)
    issues, _ = _issues(consolidated)
    routed = [issue for issue in issues if "Form 1099-K Box 1a" in issue]
    assert bool(routed) is refused
    if refused:
        assert "record a Form 1099-K with capital receipts as its own document" in routed[0]


@pytest.mark.parametrize("copy_link", ["duplicate_of", "included_in"])
def test_a_copy_of_an_included_business_form_counts_once(copy_link):
    """Every disposition of a second download was refused, and the coverage
    message asked for a consolidated gross twice the real receipts."""
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64,
                         self_employment_gross=120)
    included = _included_business_form("1099-NEC")
    copy = _included_business_form("1099-NEC", doc_id="copy")
    if copy_link == "duplicate_of":
        copy["source_form"] = {"duplicate_of": "business"}
    issues, disclosures = _issues(consolidated, included, copy)
    assert issues == ()
    assert "Document #2 is reported within consolidated document #1." in disclosures


def test_the_original_of_a_corrected_included_form_names_the_correction():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64,
                         self_employment_gross=120)
    corrected = _included_business_form("1099-NEC Corrected")
    corrected["source_form"].update(tax_year=2025, series_id="s", corrected=True)
    original = dict(_form("original", "1099-NEC", "Broker", "c" * 64), skipped="superseded", key_boxes={},
                    source_form={"tax_year": 2025, "series_id": "s", "superseded_by": "business"})
    issues, disclosures = _issues(consolidated, corrected, original)
    assert issues == ()
    assert "Document #2 replaced superseded document #3 for the same filer, year and statement." in disclosures


def test_a_copy_cannot_name_a_skip_outside_an_active_statement():
    nec = dict(_form("nec", "1099-NEC", "Broker", "b" * 64), skipped="not used", key_boxes={})
    copy = dict(_form("copy", "1099-NEC", "Broker", "b" * 64), skipped="copy", key_boxes={},
                source_form={"duplicate_of": "nec"})
    issues, _ = _issues(nec, copy)
    assert any("Document #2 must name an active retained form." in issue for issue in issues)


@pytest.mark.parametrize("wrong", ["person", "business_activity_id"])
def test_reported_payment_must_belong_to_the_books_owner_and_trade(wrong):
    form = _form("payer", "1099-NEC", "Synthetic", "a" * 64, self_employment_gross=400)
    book = _form("book", "books", "Books", "b" * 64, self_employment_book_gross=400)
    form["business_activity_id"] = book["business_activity_id"] = "one"
    book.update(source_form={"tax_year": 2025},
                business_receipts=[dict(payment_id="payment", amount=400, reported_by=["payer"])])
    assert not _issues(form, book)[0]
    form[wrong] = "spouse" if wrong == "person" else "two"
    assert any("same owner and activity" in message for message in _issues(form, book)[0])


def test_spouses_business_forms_need_no_shared_book():
    """Only forms sent to one recipient can report one payment twice. Pooling
    the household asked for a book the one-owner rule then refused."""
    primary_statement = _form("primary-1099", "Consolidated 1099", "Broker", "a" * 64,
                              self_employment_gross=120)
    nec = _included_business_form("1099-NEC", doc_id="nec")
    nec["source_form"]["included_in"] = "primary-1099"
    spouse_statement = _form("spouse-1099", "Consolidated 1099", "Bank", "c" * 64, person="spouse",
                             self_employment_gross=300)
    k = dict(_included_business_form("1099-K", doc_id="k", digest="d" * 64, amount=300),
             payer="Bank", person="spouse")
    k["source_form"]["included_in"] = "spouse-1099"
    issues, _ = _issues(primary_statement, nec, spouse_statement, k)
    assert not any("receipt-level book" in issue or "one Schedule C owner" in issue for issue in issues)
    nec["person"] = primary_statement["person"] = "spouse"
    issues, _ = _issues(primary_statement, nec, spouse_statement, k)
    assert any("receipt-level book" in issue for issue in issues)


@pytest.mark.parametrize("amounts", [(8000, 100), (100, 8000)])
def test_copies_of_an_included_form_cannot_disagree(amounts):
    """Keyed by digest, the last copy's amount won: 8,000 then 100 passed
    against a statement carrying 100."""
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64,
                         self_employment_gross=100)
    first = _included_business_form("1099-NEC", amount=amounts[0])
    copy = _included_business_form("1099-NEC", doc_id="copy", amount=amounts[1])
    issues, _ = _issues(consolidated, first, copy)
    assert any("record different amounts" in issue for issue in issues)


@pytest.mark.parametrize("gross", [20000, 28000])
def test_a_statements_own_1099_k_section_cannot_share_gross_with_an_included_nec(gross):
    """Box 1a of 20,000 matched a gross of 20,000 that also held an included
    1099-NEC's 8,000, so 8,000 of receipts left Schedule C."""
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64,
                         form_1099k_box_1a=20000, self_employment_gross=gross)
    nec = _included_business_form("1099-NEC", amount=8000)
    issues, _ = _issues(consolidated, nec)
    assert any("includes both Forms 1099-NEC and 1099-K" in issue for issue in issues)


def test_a_statements_own_1099_k_section_counts_for_the_books_gate():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64,
                         form_1099k_box_1a=20000, self_employment_gross=20000)
    nec = _form("nec", "1099-NEC", "Client", "b" * 64, self_employment_gross=8000)
    issues, _ = _issues(consolidated, nec)
    assert any("receipt-level book" in issue for issue in issues)


def test_a_joint_business_form_counts_for_each_spouses_books_gate():
    nec = _form("nec", "1099-NEC", "Client", "a" * 64, person="joint", self_employment_gross=120)
    k = _form("k", "1099-K", "Processor", "b" * 64, self_employment_gross=120, form_1099k_box_1a=120)
    issues, _ = _issues(nec, k)
    assert any("Record its recipient" in issue and "receipt-level book" in issue for issue in issues)


def test_a_1099_nec_carrying_box_1a_is_not_read_as_a_1099_k_section():
    """Read as a 1099-K, a 1099-NEC with the box beside a real 1099-K was one
    form class, and the books gate for the pair turned off."""
    nec = _form("nec", "1099-NEC", "Client", "a" * 64, self_employment_gross=8000, form_1099k_box_1a=8000)
    k = _form("k", "1099-K", "Processor", "b" * 64, self_employment_gross=500, form_1099k_box_1a=500)
    issues, _ = _issues(nec, k)
    assert any("Reconcile business Forms 1099-NEC and 1099-K" in issue for issue in issues)


def test_a_fraction_of_a_cent_in_the_consolidated_gross_is_named():
    consolidated = _form("consolidated", "Consolidated 1099", "Broker", "a" * 64,
                         self_employment_gross=120.001)
    issues, _ = _issues(consolidated, _included_business_form("1099-NEC"))
    assert any("Consolidated document #1 self_employment_gross: business receipts must be recorded to the cent"
               in issue for issue in issues)


@pytest.mark.parametrize("form_type, source_form", [
    ("1099-INT", {"included_in": "consolidated", "included_boxes": {"self_employment_gross": 120}}),
    ("1099-NEC", {"duplicate_of": "consolidated", "included_boxes": {"self_employment_gross": 120}}),
    ("1099-NEC", {"included_in": "consolidated", "included_boxes": {"wages": 120}}),
    ("1099-NEC", {"included_in": "consolidated", "included_boxes": {}}),
    ("1099-K", {"included_in": "consolidated",
                "included_boxes": {"self_employment_gross": 1, "form_1099k_box_1a": True}}),
    ("1099-NEC", {"included_in": "consolidated", "included_boxes": {"self_employment_gross": -1}}),
])
def test_included_boxes_are_refused_when_the_ledger_loads(form_type, source_form):
    record = dict(_form("business", form_type, "Broker", "b" * 64), skipped="in consolidated",
                  key_boxes={}, source_form=source_form)
    with pytest.raises(T.TieOutError, match="included_boxes"):
        _ledger(_form("consolidated", "Consolidated 1099", "Broker", "a" * 64, taxable_interest=40), record)


@pytest.mark.parametrize("kept_type, flag, accepted", [
    ("Form W-2c", True, True), ("W-2", True, False),            # a W-2 is corrected only by a W-2c
    ("1099-INT Corrected", True, True), ("1099-INT", True, False), ("Corrected 1099-INT", False, False),
])
def test_a_superseding_form_must_be_marked_corrected(kept_type, flag, accepted):
    form = "W-2" if "W-2" in kept_type else "1099-INT"
    boxes = {} if form == "W-2" else {"taxable_interest": 30}
    old = dict(_form("old", form, "Acme", "a" * 64, **boxes), skipped="superseded", key_boxes={},
               source_form={"tax_year": 2025, "series_id": "s", "superseded_by": "new"})
    new = _form("new", kept_type, "Acme", "b" * 64, series="s", **boxes)
    new["source_form"]["corrected"] = flag
    _, disclosures = _issues(old, new)
    assert any("replaced superseded" in d for d in disclosures) is accepted


def test_a_superseded_form_from_another_year_is_refused():
    """Both forms agree with each other and not with the return's year."""
    old = dict(_form("old", "W-2", "Acme", "a" * 64), skipped="superseded", key_boxes={},
               source_form={"tax_year": 2024, "series_id": "s", "superseded_by": "new"})
    new = _form("new", "Form W-2c", "Acme", "b" * 64, series="s")
    new["source_form"].update(tax_year=2024, corrected=True)
    issues, disclosures = _issues(old, new)
    assert not disclosures and any("no matching evidence" in issue for issue in issues)


@pytest.mark.parametrize("overlap", [True, False])
def test_nec_and_k_books_count_receipts_once_with_equal_independent_payments(overlap):
    nec = dict(_record(doc_id="nec", file="documents/nec.pdf", form_type="1099-NEC", person="primary",
                       key_boxes={"self_employment_gross": 120}), source_sha256="a" * 64)
    k = dict(_record(doc_id="k", file="documents/k.pdf", form_type="1099-K", person="primary",
                     key_boxes={"self_employment_gross": 120, "form_1099k_box_1a": 120}),
             source_sha256="b" * 64)
    result = {"meta": {"tax_year": 2025}, "schedule_c": {"line_1_gross_receipts": 240}}
    files = [nec["file"], k["file"]]
    assert T.evaluate(_ledger(nec, k), result, files).failed
    assert T.evaluate(_ledger(nec, dict(k, skipped="overlap", key_boxes={})), result, files).failed
    unclassified = T.evaluate(_ledger(nec, dict(k, key_boxes={"federal_withholding_1099": 0})), result, files)
    assert any("needs verified Form 1099-K Box 1a" in issue for issue in unclassified.source_issues)

    rows = ([{"payment_id": "payment-a", "amount": 120, "reported_by": ["nec", "k"]}] if overlap else
            [{"payment_id": "payment-a", "amount": 120, "reported_by": ["nec"]},
             {"payment_id": "payment-b", "amount": 120, "reported_by": ["k"]}])
    gross = 120 if overlap else 240
    book = dict(_record(doc_id="books", file="documents/books.csv", form_type="business books", person="primary",
                        key_boxes={"self_employment_book_gross": gross}),
                business_receipts=rows, source_form={"tax_year": 2025}, source_sha256="c" * 64)
    ledger = _ledger(nec, k, book)
    files.append(book["file"])
    options = {}
    if overlap:
        result["schedule_c"]["line_1_gross_receipts"] = gross
        refused = T.evaluate(ledger, result, files)
        assert refused.failed and any("evidence_file" in issue for issue in refused.source_issues)
        rows[0]["evidence_file"] = "processor-remittance.csv"
        ledger = _ledger(nec, k, book)
        options = {"ledger_sha256": "e" * 64, "evidence_items": {
            "input.business_receipt_overlap": {"outcome": "reviewed", "inputs": {
                "parse_ledger.json": "e" * 64, "processor-remittance.csv": "d" * 64,
            }},
        }}
        result["schedule_c"]["line_1_gross_receipts"] = 240
        assert T.evaluate(ledger, result, files, **options).failed
        result["schedule_c"]["line_1_gross_receipts"] = gross
    report = T.evaluate(ledger, result, files, **options)
    assert not report.failed
    assert bool(report.source_disclosures) is overlap
    if overlap:
        assert "1 receipt, $120.00" in report.source_disclosures[0]
        options["evidence_items"]["input.business_receipt_overlap"]["inputs"]["processor-remittance.csv"] = "c" * 64
        assert T.evaluate(ledger, result, files, **options).failed


@pytest.mark.parametrize("evidence,digest", [
    ("documents/w2.pdf", "d" * 64),   # another document the ledger holds
    ("summaries/k.md", "d" * 64),     # the parser's own summary
    ("remittance.csv", "f" * 64),     # a ledger document's bytes under a new name
])
def test_overlap_evidence_is_no_document_the_ledger_already_holds(evidence, digest):
    nec = dict(_record(doc_id="nec", file="documents/nec.pdf", form_type="1099-NEC", person="primary",
                       key_boxes={"self_employment_gross": 120}), source_sha256="a" * 64)
    k = dict(_record(doc_id="k", file="documents/k.pdf", form_type="1099-K", person="primary",
                     key_boxes={"self_employment_gross": 120, "form_1099k_box_1a": 120}),
             source_sha256="b" * 64)
    w2 = dict(_record(doc_id="w2", file=r"documents\w2.pdf"), source_sha256="f" * 64)
    rows = [{"payment_id": "payment-a", "amount": 120, "reported_by": ["nec", "k"], "evidence_file": evidence}]
    book = dict(_record(doc_id="books", file="documents/books.csv", form_type="business books", person="primary",
                        key_boxes={"self_employment_book_gross": 120}),
                business_receipts=rows, source_form={"tax_year": 2025}, source_sha256="c" * 64)
    result = {"meta": {"tax_year": 2025}, "schedule_c": {"line_1_gross_receipts": 120}}
    options = {"ledger_sha256": "e" * 64, "evidence_items": {"input.business_receipt_overlap": {
        "outcome": "reviewed", "inputs": {"parse_ledger.json": "e" * 64, evidence: digest}}}}
    report = T.evaluate(_ledger(nec, k, book, w2), result,
                        [nec["file"], k["file"], book["file"], "documents/w2.pdf"], **options)
    assert any("evidence_file" in issue for issue in report.source_issues), report.source_issues


def test_positive_1099k_box_1a_cannot_be_routed_entirely_to_zero():
    record = _form("k", "1099-K", "Processor", "b" * 64,
                   form_1099k_box_1a=120, self_employment_gross=0, personal_1099k=0)
    result = {"meta": {"tax_year": 2025}, "schedule_c": {"line_1_gross_receipts": 0}}
    refused = T.evaluate(_ledger(record), result, [record["file"]])
    assert refused.failed
    assert any("routes $0.00 of its $120.00 Form 1099-K Box 1a" in issue
               for issue in refused.source_issues)
    record["key_boxes"]["form_1099k_box_1a"] = 0
    assert not T.evaluate(_ledger(record), result, [record["file"]]).failed


@pytest.mark.parametrize("routes", [{"self_employment_gross": 47000},
                                    {"self_employment_gross": 0.01},
                                    {"self_employment_gross": 30000, "capital_proceeds": 30000}])
def test_every_dollar_of_1099k_box_1a_is_routed(routes):
    # $3,000 left unrouted dropped from Schedule C line 1 with no review, while
    # routing it as personal needed one; routing more than Box 1a over-states.
    record = _form("k", "1099-K", "Processor", "b" * 64, form_1099k_box_1a=50000, **routes)
    result = {"meta": {"tax_year": 2025}, "schedule_c": {"line_1_gross_receipts": 60000}}
    report = T.evaluate(_ledger(record), result, [record["file"]])
    assert any("Form 1099-K Box 1a" in issue for issue in report.source_issues), report.source_issues
    record["key_boxes"] = {"form_1099k_box_1a": 50000, "self_employment_gross": 50000}
    report = T.evaluate(_ledger(record), result, [record["file"]])
    assert not any("Box 1a" in issue for issue in report.source_issues)


@pytest.mark.parametrize("label", ["Substitute 1099-K", "PayPal 1099-K"])
def test_a_1099k_is_read_whatever_its_label_says(label):
    record = _form("k", label, "Processor", "b" * 64, form_1099k_box_1a=120)
    report = T.evaluate(_ledger(record), {"meta": {"tax_year": 2025}}, [record["file"]])
    assert any("routes $0.00 of its $120.00" in issue for issue in report.source_issues)


@pytest.mark.parametrize("business", [{"schedule_c": {"line_1_gross_receipts": 5000}}, "ledger"])
def test_personal_1099k_review_follows_the_return_not_only_the_interview(business):
    # The profile's has_self_employment is false, but the return has a business.
    personal = _form("k", "1099-K", "Processor", "b" * 64, form_1099k_box_1a=3000, personal_1099k=3000)
    records = [personal]
    result = {"meta": {"tax_year": 2025}, "form_1040": {}}
    if business == "ledger":
        records.append(_form("nec", "1099-NEC", "Client", "a" * 64, self_employment_gross=5000))
    else:
        result.update(business)
    report = T.evaluate(_ledger(*records), result, [r["file"] for r in records],
                        profile={"flags": {"has_self_employment": False}})
    assert any("input.1099k_personal_routing" in issue for issue in report.source_issues)


@pytest.mark.parametrize("category", ["personal_1099k", "capital_proceeds"])
@pytest.mark.parametrize("spelling", ["documents/k.pdf", r"documents\k.pdf"])
def test_personal_1099k_on_a_business_return_needs_current_review(category, spelling):
    record = _form("k", "1099-K", "Processor", "b" * 64, form_1099k_box_1a=120, **{category: 120})
    record["file"] = spelling
    result = {"meta": {"tax_year": 2025}}
    profile = {"flags": {"has_self_employment": True}}
    ledger_digest = "a" * 64

    def routing_issues(item=None):
        report = T.evaluate(
            _ledger(record), result, ["documents/k.pdf"], profile=profile,
            evidence_items={"input.1099k_personal_routing": item}, ledger_sha256=ledger_digest,
        )
        return [problem for problem in report.source_issues if "input.1099k_personal_routing" in problem]

    assert routing_issues()
    item = {"outcome": "reviewed", "inputs": {"parse_ledger.json": ledger_digest}}
    assert routing_issues(item)
    item["inputs"]["documents/k.pdf"] = "b" * 64
    assert not routing_issues(item)
    item["inputs"]["parse_ledger.json"] = "c" * 64
    assert routing_issues(item)


# --------------------------------------------------------------------------
# Check A — coverage
# --------------------------------------------------------------------------

def test_document_without_record_fails():
    """THE CP2000 case: a file in documents/ with no ledger record."""
    recs = _ledger(_record())
    report = T.evaluate(recs, _result(),
                        ["documents/W2_Acme.pdf", "documents/1099_Fidelity.pdf"])
    assert report.failed
    assert report.missing_records == ("documents/1099_Fidelity.pdf",)


def test_phantom_ledger_file_fails():
    recs = _ledger(_record(file="documents/GONE.pdf"))
    report = T.evaluate(recs, _result(), [])
    assert report.failed
    assert report.phantom_files == ("documents/GONE.pdf",)


def test_full_coverage_passes():
    recs = _ledger(_record())
    report = T.evaluate(recs, _result(), ["documents/W2_Acme.pdf"])
    assert not report.failed


def test_skipped_record_counts_as_coverage():
    # A non-tax notice: a skipped W-2 beside an active one from the same
    # payer must now name the record it duplicates (AA130), tested below.
    recs = _ledger(_record(),
                   _record(doc_id="dup", file="documents/dup.pdf", form_type="Benefits notice",
                           key_boxes={}, skipped="not a tax form"))
    report = T.evaluate(recs, _result(),
                        ["documents/W2_Acme.pdf", "documents/dup.pdf"])
    assert not report.failed
    assert report.skipped == 1


def test_pending_skip_fails_the_gate():
    """Codex P2 round 9: a 'pending /tax-parse-crypto' skip satisfies coverage
    while the CSV's taxable disposals enter no sum — it must FAIL, not pass
    like a duplicate/non-tax skip."""
    recs = _ledger(_record(),
                   _record(doc_id="cb", file="documents/coinbase_2025.csv",
                           form_type="crypto-csv", payer="Coinbase",
                           key_boxes={}, skipped="pending /tax-parse-crypto"))
    report = T.evaluate(recs, _result(),
                        ["documents/W2_Acme.pdf", "documents/coinbase_2025.csv"])
    assert report.failed
    assert report.pending_skips == (
        "documents/coinbase_2025.csv — pending /tax-parse-crypto",)
    assert "PENDING another skill" in T.render_markdown(report)


def test_pending_skip_detection_is_case_insensitive():
    recs = _ledger(_record(key_boxes={}, skipped="  Pending /tax-parse-crypto"))
    report = T.evaluate(recs, _result(wages=0), ["documents/W2_Acme.pdf"])
    assert report.failed and len(report.pending_skips) == 1


def test_resolved_crypto_skip_passes():
    """/tax-parse-crypto's upsert replaces the pending placeholder with a
    documented skip pointing at its FIFO reconciliation — that passes."""
    recs = _ledger(_record(),
                   dict(_record(doc_id="cb", file="documents/coinbase_2025.csv",
                           form_type="crypto-csv", payer="Coinbase",
                           key_boxes={},
                           skipped="crypto exchange CSV — ingested by "
                                   "/tax-parse-crypto; amounts flow to Form "
                                   "8949/Schedule D via crypto_summary"), source_sha256="c" * 64))
    files = ["documents/W2_Acme.pdf", "documents/coinbase_2025.csv"]
    report = T.evaluate(recs, _result(), files, crypto_source={"transactions": [],
                                                               "csv_source_digests": ["c" * 64]})
    assert not report.failed
    assert report.pending_skips == ()
    assert not T.evaluate(recs, _result(), files, crypto_source={"source_sha256": "c" * 64}).failed
    for source in (None, {"csv_source_digests": ["d" * 64]}, {"csv_source_digests": ["c" * 64] * 2}):
        blocked = T.evaluate(recs, _result(), files, crypto_source=source)
        assert blocked.failed
        assert any("Crypto CSV source digests" in item for item in blocked.missing_result_targets)


def test_a_second_download_of_an_imported_crypto_csv_is_one_import():
    reason = "crypto exchange CSV — ingested by /tax-parse-crypto; amounts flow via crypto_summary"
    imported = dict(_record(doc_id="cb", file="documents/coinbase.csv", form_type="crypto-csv",
                            payer="Coinbase", key_boxes={}, skipped=reason), source_sha256="c" * 64)
    copy = dict(imported, doc_id="cb-copy", file="documents/coinbase (1).csv")
    files = ["documents/W2_Acme.pdf", imported["file"], copy["file"]]
    source = {"transactions": [], "csv_source_digests": ["c" * 64]}
    # Unlinked, the copy reads as a second import the JSON does not hold.
    assert T.evaluate(_ledger(_record(), imported, copy), _result(), files, crypto_source=source).failed
    copy["source_form"] = {"duplicate_of": "cb"}
    report = T.evaluate(_ledger(_record(), imported, copy), _result(), files, crypto_source=source)
    assert not report.failed, (report.source_issues, report.missing_result_targets)
    # Different bytes are a different export, not a copy.
    other = dict(copy, source_sha256="d" * 64)
    assert T.evaluate(_ledger(_record(), imported, other), _result(), files, crypto_source=source).failed


# --------------------------------------------------------------------------
# Check C — sums
# --------------------------------------------------------------------------

def test_sum_mismatch_fails_with_both_figures():
    """Ledger says $112K of wages landed; result carries $100K — the dropped
    $12K W-2 fails deterministically."""
    recs = _ledger(_record(),
                   _record(doc_id="w2-beta", file="documents/W2_Beta.pdf",
                           payer="Beta", key_boxes={"wages": 12000.0}))
    report = T.evaluate(recs, _result(wages=100000.0),
                        ["documents/W2_Acme.pdf", "documents/W2_Beta.pdf"])
    assert report.failed
    check = next(c for c in report.sum_checks if c.category == "wages")
    assert check.ledger_total == 112000.0
    assert check.result_total == 100000.0
    assert not check.ok


def test_sum_within_tolerance_passes():
    recs = _ledger(_record(key_boxes={"wages": 100000.6}))
    report = T.evaluate(recs, _result(wages=100000.0), ["documents/W2_Acme.pdf"])
    assert not report.failed


def test_multi_category_sums():
    recs = _ledger(
        _record(),
        _record(doc_id="int-bank", file="documents/1099INT_Bank.pdf",
                form_type="1099-INT", payer="Bank",
                key_boxes={"taxable_interest": 500.0, "federal_withholding_1099": 50.0}))
    result = _result(line_2b_taxable_interest=500.0,
                     line_25b_1099_withholding=50.0)
    report = T.evaluate(recs, result,
                        ["documents/W2_Acme.pdf", "documents/1099INT_Bank.pdf"])
    assert not report.failed
    assert {c.category for c in report.sum_checks} == {
        "wages", "federal_withholding_w2", "taxable_interest",
        "federal_withholding_1099"}


def test_retirement_gross_sums_4a_plus_5a():
    recs = _ledger(_record(doc_id="r", file="documents/1099R.pdf",
                           form_type="1099-R", payer="Broker",
                           key_boxes={"retirement_gross": 30000.0, "retirement_taxable": 0}))
    result = {"form_1040": {"line_4a_ira_distributions": 10000.0,
                            "line_5a_pensions": 20000.0}}
    report = T.evaluate(recs, result, ["documents/1099R.pdf"])
    assert not report.failed


def test_informational_categories_not_tied():
    recs = _ledger(_record(key_boxes={"wages": 100000.0,
                                      "federal_withholding_w2": 12000.0,
                                      "ss_wages": 100000.0,
                                      "medicare_wages": 100000.0}))
    report = T.evaluate(recs, _result(), ["documents/W2_Acme.pdf"])
    assert not report.failed
    assert not any(c.category in ("ss_wages", "medicare_wages")
                   for c in report.sum_checks)


def test_w2_payroll_tax_withholding_is_preserved_without_changing_box_2():
    payroll_taxes = {"ss_tax_withheld": 6200, "medicare_tax_withheld": 1450}
    recs = _ledger(_record(key_boxes={"wages": 100000, "federal_withholding_w2": 12000,
                                      **payroll_taxes}))
    amounts = T.category_sums(recs)
    assert {key: amounts[key] for key in payroll_taxes} == payroll_taxes
    report = T.evaluate(recs, _result(), ["documents/W2_Acme.pdf"])
    assert not report.failed
    assert all(check.category not in payroll_taxes for check in report.sum_checks)
    assert next(check for check in report.sum_checks
                if check.category == "federal_withholding_w2").ledger_total == 12000


def test_skipped_records_excluded_from_sums():
    recs = _ledger(_record(),
                   _record(doc_id="dup", file="documents/dup.pdf",
                           key_boxes={}, skipped="duplicate scan"))
    report = T.evaluate(recs, _result(),
                        ["documents/W2_Acme.pdf", "documents/dup.pdf"])
    check = next(c for c in report.sum_checks if c.category == "wages")
    assert check.ledger_total == 100000.0


_SOCIAL_SECURITY_LAW = {"federal": {"social_security": {"wage_base": 176100, "employee_rate": .062}}}


def _ftc_return(*, paid, claimed, status="Single", form_type="Consolidated 1099", **changes):
    return {"meta": {"tax_year": 2025, "filing_status": status},
            "form_1040": {"line_16_tax": 1000, "line_20_schedule3_line8": claimed,
                          "schedule_3_line_1_foreign_tax_credit": claimed},
            "form_1116_ftc": {"method": "simplified", "foreign_tax_paid_usd": paid,
                              "foreign_tax_paid_on_statements_usd": paid if form_type else 0,
                              "ftc_allowed": claimed, "all_foreign_source_income_passive_confirmed": True,
                              "all_foreign_income_and_taxes_on_payee_statements_confirmed": True, **changes}}


_FTC_LAW = {"federal": {"foreign_tax_credit_simplified": {"max_single": 300, "max_mfj": 600}}}


def _evaluate_ftc(result, paid, form_type="Consolidated 1099", profile=None, *, digest="a" * 64, law=None):
    records = [_form("fund", form_type, "Fund", digest, foreign_tax_paid=paid)] if form_type else []
    ledger = _ledger(*records)
    return T.evaluate(ledger, result, [record.file for record in ledger], tax_law=law or _FTC_LAW, profile=profile)


def _ftc_issues(result, paid, form_type="Consolidated 1099", **kwargs):
    return _evaluate_ftc(result, paid, form_type, **kwargs).missing_result_targets


@pytest.mark.parametrize("form_type", ["1099-INT", "1099-DIV", "Consolidated 1099", "Schedule K-3"])
def test_qualified_statements_support_the_simplified_foreign_tax_credit(form_type):
    result = _ftc_return(paid=250, claimed=250, form_type=form_type)
    report = _evaluate_ftc(result, 250, form_type)
    assert not report.failed
    assert any(check.category == "foreign_tax_paid" and check.ok for check in report.sum_checks)
    result["form_1116_ftc"]["foreign_tax_paid_on_statements_usd"] = 249.99
    assert _evaluate_ftc(result, 250, form_type).failed


def test_small_foreign_tax_credit_needs_a_payee_statement():
    result = _ftc_return(paid=200, claimed=200, form_type=None)
    report = _evaluate_ftc(result, 0, form_type=None)
    assert any("qualified payee statements" in issue for issue in report.missing_result_targets)
    result = _ftc_return(paid=200, claimed=200)
    assert _evaluate_ftc(result, 200, form_type="foreign bank receipt").failed
    result["form_1116_ftc"]["method"] = None
    report = _evaluate_ftc(result, 200)
    assert any("Record how the return treats foreign tax paid" in issue for issue in report.missing_result_targets)


@pytest.mark.parametrize("form_type", ["Consolidated Tax Certificate", "Annual Consolidated Statement",
                                       "Composite Annual Tax Voucher", "Schedule K-1 (Form 1065)"])
def test_only_qualified_payee_statements_carry_foreign_tax_paid(form_type):
    # 2025 Form 1116 instructions: "Qualified payee statements include Form
    # 1099-DIV, Form 1099-INT, Schedule K-1 (Form 1041), Schedule K-3 (Form
    # 1065), Schedule K-3 (Form 1120-S), or similar substitute statements." A
    # consolidated statement qualifies only as a consolidated Form 1099.
    issues = _ftc_issues(_ftc_return(paid=250, claimed=250), 250, form_type)
    assert any(issue.endswith("Schedule K-1 (Form 1041), Schedule K-3 (Form 1065 or 1120-S), "
                              "or a substitute statement for one.") for issue in issues), issues


def test_a_trust_k1_qualifies_and_every_payee_statement_needs_its_digest():
    result = _ftc_return(paid=250, claimed=250)
    assert not _evaluate_ftc(result, 250, "Schedule K-1 (Form 1041)").failed
    issues = _ftc_issues(result, 250, "1099-DIV", digest=None)
    assert any("source-bound qualified payee statement" in issue for issue in issues), issues


def test_a_zero_foreign_tax_needs_no_section():
    """A 1099-DIV prints a zero in box 7. A live run dropped the section as not applicable, and the gate stopped."""
    result = _ftc_return(paid=0, claimed=0)
    del result["form_1116_ftc"]
    assert not _evaluate_ftc(result, 0).failed
    assert any("'form_1116_ftc' section" in issue for issue in _ftc_issues(result, 1))
    for claim in ({"schedule_3_line_1_foreign_tax_credit": 100}, {"line_20_schedule3_line8": 450}):
        claimed = result | {"form_1040": result["form_1040"] | claim}
        assert _evaluate_ftc(claimed, 0).failed, claim
    carried = {"filing_status": "Single", "prior_year": {"imported_ftc_baskets": [{"category": "passive"}]}}
    assert any("'form_1116_ftc' section" in issue for issue in _ftc_issues(result, 0, profile=carried))
    # An education credit is on line 20 too. The message says how to go on, and that way works.
    result["form_1040"]["line_20_schedule3_line8"] = 1500
    assert any('"method": "not_claimed"' in issue for issue in _ftc_issues(result, 0))
    assert not any("not_claimed" in issue for issue in _ftc_issues(result, 1) if "section in" in issue)
    assert not _evaluate_ftc(result | {"form_1116_ftc": {"method": "not_claimed"}}, 0).failed


def test_foreign_tax_paid_needs_an_explicit_treatment():
    # Form 1040 line 20 has no decomposition here, so a credit typed into it
    # with Schedule 3 line 1 left at zero is visible only as a missing method.
    result = _ftc_return(paid=450, claimed=0, method=None)
    result["form_1040"]["line_20_schedule3_line8"] = 450
    for method in (None, "credit"):
        result["form_1116_ftc"]["method"] = method
        assert any("Record how the return treats foreign tax paid" in issue
                   for issue in _ftc_issues(result, 450)), method
    del result["form_1116_ftc"]
    assert any("Record the form_1116_ftc workpaper and its method" in issue for issue in _ftc_issues(result, 450))
    result["form_1040"]["schedule_3_line_1_foreign_tax_credit"] = 450
    assert any("requires Form 1116 or a verified simplified election" in issue
               for issue in _ftc_issues(result, 0, form_type=None))


@pytest.mark.parametrize("method", ["deduction", "not_claimed"])
def test_a_deducted_or_unclaimed_foreign_tax_still_reconciles_its_statements(method):
    def case(**changes):
        return _ftc_return(paid=450, claimed=0, method=method, **changes)

    assert not _evaluate_ftc(case(), 450).failed  # above the simplified limit: no election is made
    assert _evaluate_ftc(case(foreign_tax_paid_on_statements_usd=400), 450).failed
    for field in ("carryover_applied_usd", "carryforward_created_usd"):
        assert any("cannot apply a carryover" in issue for issue in _ftc_issues(case(**{field: 1}), 450))
    claimed = case(ftc_allowed=300)
    claimed["form_1040"].update(schedule_3_line_1_foreign_tax_credit=300, line_20_schedule3_line8=300)
    assert any("leaves Schedule 3 line 1 at zero" in issue for issue in _ftc_issues(claimed, 450))


def _amt_case(result):
    result["form_1040"].update(line_16_tax=200, line_17_schedule2_part1=100)
    result["form_6251"] = {"amt": 100}


_SIMPLIFIED_REFUSALS = {
    "passive unconfirmed": (lambda r, p: r["form_1116_ftc"].update(all_foreign_source_income_passive_confirmed=None),
                            "qualify as passive"),
    "statements unconfirmed": (lambda r, p: r["form_1116_ftc"].update(
        all_foreign_income_and_taxes_on_payee_statements_confirmed=False), "qualify as passive"),
    "tax paid off the statements": (lambda r, p: r["form_1116_ftc"].update(foreign_tax_paid_usd=260),
                                    "qualify as passive"),
    "paid below the statements": (lambda r, p: r["form_1116_ftc"].update(foreign_tax_paid_usd=240),
                                  "Reconcile foreign tax paid"),
    "credit above tax paid": (lambda r, p: (r["form_1116_ftc"].update(foreign_tax_paid_usd=250, ftc_allowed=260),
                                            r["form_1040"].update(schedule_3_line_1_foreign_tax_credit=260,
                                                                  line_20_schedule3_line8=260)),
                              "exceeds foreign tax paid or regular income tax"),
    "credit above line 16": (lambda r, p: r["form_1040"].update(line_16_tax=249.99),
                             "exceeds foreign tax paid or regular income tax"),
    "AMT counted as regular tax": (lambda r, p: _amt_case(r), "exceeds foreign tax paid or regular income tax"),
    "credit is not the reviewed credit": (lambda r, p: r["form_1116_ftc"].update(ftc_allowed=240),
                                          "must match the reviewed credit"),
    "credit outside line 20": (lambda r, p: r["form_1040"].update(line_20_schedule3_line8=249.99),
                               "included in Form 1040 line 20"),
    "return and profile disagree": (lambda r, p: p.update(filing_status="MFJ"), "must agree on filing status"),
    "a cent over the single limit": (lambda r, p: r["form_1116_ftc"].update(
        foreign_tax_paid_usd=300.01, foreign_tax_paid_on_statements_usd=300.01), "exceeds the simplified election"),
    "separate return at the joint limit": (lambda r, p: (
        r["meta"].update(filing_status="MFS"), p.update(filing_status="MFS"),
        r["form_1116_ftc"].update(foreign_tax_paid_usd=600, foreign_tax_paid_on_statements_usd=600)),
        "exceeds the simplified election"),
}


@pytest.mark.parametrize("name", sorted(_SIMPLIFIED_REFUSALS))
def test_every_simplified_election_rule_refuses_on_its_own(name):
    change, message = _SIMPLIFIED_REFUSALS[name]
    result, profile = _ftc_return(paid=250, claimed=250), {"filing_status": "Single"}
    assert not _evaluate_ftc(result, 250, profile=profile).failed
    change(result, profile)
    paid = result["form_1116_ftc"]["foreign_tax_paid_on_statements_usd"]
    issues = _ftc_issues(result, paid, profile=profile)
    assert any(message in issue for issue in issues), issues


def test_the_simplified_limit_and_regular_tax_bounds_are_inclusive():
    exactly = _ftc_return(paid=300, claimed=300)
    exactly["form_1040"]["line_16_tax"] = 300
    assert not _evaluate_ftc(exactly, 300).failed
    # "the total of Form 1040 ... line 16, and Schedule 2 (Form 1040), Part I,
    # line 1z": line 17 less the Form 6251 AMT is line 1z.
    with_1z = _ftc_return(paid=250, claimed=250)
    with_1z["form_1040"].update(line_16_tax=200, line_17_schedule2_part1=50)
    assert not _evaluate_ftc(with_1z, 250).failed
    separate = _ftc_return(paid=300, claimed=300, status="MFS")
    assert not _evaluate_ftc(separate, 300, profile={"filing_status": "MFS"}).failed


def test_the_simplified_election_needs_tax_on_a_statement_and_a_fetched_limit():
    nothing = _ftc_return(paid=0, claimed=0, form_type=None)
    assert any("qualify as passive" in issue for issue in _ftc_issues(nothing, 0, form_type=None))
    unfetched = {"federal": {"foreign_tax_credit_simplified": {"max_single": 0, "max_mfj": 600}}}
    issues = _ftc_issues(_ftc_return(paid=250, claimed=250), 250, law=unfetched)
    assert any("Fetch the covered-year simplified" in issue for issue in issues), issues


def test_surviving_spouse_uses_the_single_simplified_limit_on_tax_paid():
    qss = _ftc_return(paid=450, claimed=200, status="QSS")
    report = _evaluate_ftc(qss, 450)
    assert any("exceeds the simplified election limit" in issue for issue in report.missing_result_targets)
    joint = _ftc_return(paid=450, claimed=200, status="MFJ")
    assert not _evaluate_ftc(joint, 450).failed


def test_simplified_election_leaves_an_unused_prior_credit_available():
    profile = {"filing_status": "Single", "prior_year": {"unused_ftc_carryforward": 800}}
    result = _ftc_return(paid=250, claimed=250)
    assert not _evaluate_ftc(result, 250, profile=profile).failed
    for field in ("carryover_applied_usd", "carryforward_created_usd"):
        result["form_1116_ftc"][field] = 1
        report = _evaluate_ftc(result, 250, profile=profile)
        assert any("cannot apply a carryover" in issue for issue in report.missing_result_targets)
        del result["form_1116_ftc"][field]


def _form_1116_return():
    result = _ftc_return(paid=800, claimed=900, method="form_1116",
                         carryover_applied_usd=100, carryforward_created_usd=0)
    # Line 18 worksheet: 120,000 - 26,000 + 6,000 of Schedule 1-A line 37 (the
    # senior part of line 13b) = 100,000; the 8,409.01 of qualified dividends
    # are taxed at 15%, so worksheet line 9 = 8,409.01 x 0.5946 = 5,000.
    result["form_1040"].update(line_11_agi=120000, line_14_total_deductions=26000,
                               line_13b_schedule_1a_deductions=10000, line_16_tax=20000,
                               line_3a_qualified_dividends=8409.01, line_3b_ordinary_dividends=8409.01)
    result["schedule_1a"] = {"tips": {"allowed": 4000}, "senior": {"allowed": 6000}, "total": 10000}
    result["form_1116_ftc"]["review"] = {
        "tax_year": 2025, "method": "checked", "line_18_base": 100000,
        "line_18_adjustment": 5000, "line_18": 95000, "line_20": 20000,
        "schedule_2_line_1z": 0, "line_34_boycott_reduction": 0,
        "categories": [
            {"basket": "passive", "source_ref": "reviews/passive.json", "line_9_tax_paid": 300,
             "line_10_carryover_by_origin_year": {"2023": 250}, "line_14_eligible_tax": 550,
             "line_17_foreign_income": 1900, "line_19_ratio": .02, "line_23_limitation": 400,
             "line_24_credit": 400, "used_carryover_by_origin_year": {"2023": 100},
             "closing_carryforward_by_origin_year": {"2023": 150}},
            {"basket": "general", "source_ref": "reviews/general.json", "line_9_tax_paid": 500,
             "line_10_carryover_by_origin_year": {}, "line_14_eligible_tax": 500,
             "line_17_foreign_income": 4750, "line_19_ratio": .05, "line_23_limitation": 1000,
             "line_24_credit": 500, "closing_carryforward_by_origin_year": {}},
        ],
    }
    profile = {"tax_year": 2025, "filing_status": "Single", "prior_year": {"imported_ftc_baskets": [
        {"basket": "passive", "carryforward_by_origin_year": {"2023": 250}},
    ]}}
    return result, profile


def test_form_1116_reconciles_multiple_categories_to_schedule_3_line_1():
    result, profile = _form_1116_return()
    # Passive: min(300 + 250, (1900 / 95000) × 20000) = 400.
    # General: min(500, (4750 / 95000) × 20000) = 500.
    assert not _evaluate_ftc(result, 800, profile=profile).failed
    result["form_1040"]["schedule_3_line_1_foreign_tax_credit"] = 899
    assert _evaluate_ftc(result, 800, profile=profile).failed


def test_form_1116_requires_actual_carryover_usage_and_the_schedule_1a_add_back():
    result, profile = _form_1116_return()
    review = result["form_1116_ftc"]["review"]
    review["categories"][0]["closing_carryforward_by_origin_year"]["2023"] = 250
    report = _evaluate_ftc(result, 800, profile=profile)
    assert any("closing carryforward" in issue for issue in report.missing_result_targets)
    review["categories"][0]["closing_carryforward_by_origin_year"]["2023"] = 150
    review.update(line_18_base=90000, line_18=85000)
    report = _evaluate_ftc(result, 800, profile=profile)
    assert any("Schedule 1-A line 37" in issue for issue in report.missing_result_targets)


def test_form_1116_requires_a_covered_year_workpaper_or_reviewed_external_form():
    result, profile = _form_1116_return()
    result["form_1116_ftc"]["review"]["tax_year"] = 2026
    assert _evaluate_ftc(result, 800, profile=profile).failed
    result["meta"]["tax_year"] = profile["tax_year"] = 2026
    assert _evaluate_ftc(result, 800, profile=profile).failed
    result["form_1116_ftc"]["review"]["method"] = "external"
    assert not _evaluate_ftc(result, 800, profile=profile).failed


def _passive(result):
    return result["form_1116_ftc"]["review"]["categories"][0]


def _general(result):
    return result["form_1116_ftc"]["review"]["categories"][1]


def _review(result):
    return result["form_1116_ftc"]["review"]


def _claim(result, credit):
    result["form_1116_ftc"]["ftc_allowed"] = credit
    result["form_1040"].update(schedule_3_line_1_foreign_tax_credit=credit, line_20_schedule3_line8=credit)


def _amt_in_line_20(result):
    # Form 1040 line 17 is the Form 6251 AMT alone, so Schedule 2 line 1z is 0.
    result["form_1040"]["line_17_schedule2_part1"] = 5000
    result["form_6251"] = {"amt": 5000}
    _review(result).update(schedule_2_line_1z=5000, line_20=25000)


def _negative_current_tax(result):
    _passive(result).update(line_14_eligible_tax=200, line_24_credit=200)


def _reduction_carried_forward(result):
    # General: line 9 5,000 less a 4,000 line 12 reduction (tax on excluded
    # income) is 1,000 available; against a 1,000 limitation, Schedule B line
    # 6 is zero. A reduced tax is never carried forward.
    _general(result).update(line_9_tax_paid=5000, line_14_eligible_tax=1000, line_23_limitation=1000,
                            line_24_credit=1000, closing_carryforward_by_origin_year={"2025": 4000})
    result["form_1116_ftc"].update(foreign_tax_paid_usd=5300, carryforward_created_usd=4000)
    _claim(result, 1400)


def _expired_origin_kept(result, profile):
    profile["prior_year"]["imported_ftc_baskets"][0]["carryforward_by_origin_year"] = {"2015": 250}
    _passive(result).update(line_10_carryover_by_origin_year={"2015": 250}, used_carryover_by_origin_year={"2015": 100},
                            closing_carryforward_by_origin_year={"2015": 150})


_FORM_1116_REFUSALS = {
    "line 18 is not base less adjustment": (lambda r, p: _review(r).update(line_18=95000.01),
                                            "must match its adjusted worldwide income worksheet"),
    "adjustment above dividends and gain": (lambda r, p: r["form_1040"].update(line_3a_qualified_dividends=4999.99),
                                            "exceeds the qualified dividends and capital gain"),
    "Schedule 1-A total added back": (lambda r, p: _review(r).update(line_18_base=104000, line_18=99000),
                                      "plus Schedule 1-A line 37"),
    "Schedule 1-A not recorded": (lambda r, p: r.pop("schedule_1a"), "Record schedule_1a.senior"),
    "senior above line 13b": (lambda r, p: r["schedule_1a"]["senior"].update(allowed=10000.01),
                              "exceeds the Schedule 1-A total"),
    "AMT counted in line 20": (lambda r, p: _amt_in_line_20(r), "reconcile to Form 1040 line 16 and Schedule 2"),
    "line 20 is not line 16 plus 1z": (lambda r, p: _review(r).update(line_20=20000.01),
                                       "reconcile to Form 1040 line 16 and Schedule 2"),
    "external line 20 above regular tax": (lambda r, p: _review(r).update(method="external", line_20=20000.01),
                                           "exceeds Form 1040 line 16 plus Schedule 2 line 1z"),
    "line 10 above the opening balance": (lambda r, p: _passive(r).update(
        line_10_carryover_by_origin_year={"2023": 250.01}), "exceeds the available carryover"),
    "line 14 above lines 9 and 10": (lambda r, p: _passive(r).update(line_14_eligible_tax=550.01),
                                     "overstates eligible foreign tax"),
    "line 24 is not the smaller of 14 and 23": (lambda r, p: _general(r).update(line_24_credit=499.99),
                                                "reconcile its eligible tax, limitation and credit"),
    "credit without foreign income": (lambda r, p: _general(r).update(line_17_foreign_income=0),
                                      "reconcile its eligible tax, limitation and credit"),
    "carryover used that line 10 lacks": (lambda r, p: _passive(r).update(
        used_carryover_by_origin_year={"2023": 100, "2022": 1}), "overstates carryover used"),
    "checked method outside its categories": (lambda r, p: _general(r).update(basket="treaty_resourced"),
                                              "needs the reviewed external form"),
    "line 19 ratio": (lambda r, p: _general(r).update(line_19_ratio=.0501), "line 19 ratio inconsistent"),
    "line 23 is not ratio times line 20": (lambda r, p: _general(r).update(line_23_limitation=1000.51),
                                           "line 23 limitation inconsistent"),
    "carryover used before current tax": (lambda r, p: _passive(r).update(
        used_carryover_by_origin_year={"2023": 250}, closing_carryforward_by_origin_year={}),
        "only against an excess limitation"),
    "current-year tax below zero": (lambda r, p: _negative_current_tax(r), "needs the reviewed external reconciliation"),
    "new carryforward above the excess": (lambda r, p: _passive(r).update(
        closing_carryforward_by_origin_year={"2023": 150, "2025": 1}), "closing carryforward to Schedule B"),
    "line 12 reduction carried forward": (lambda r, p: _reduction_carried_forward(r),
                                          "closing carryforward to Schedule B"),
    "tenth-year origin carried forward": (_expired_origin_kept, "outside the reviewed origin years"),
    "opening category never reviewed": (lambda r, p: p["prior_year"]["imported_ftc_baskets"].append(
        {"basket": "foreign_branch", "carryforward_by_origin_year": {"2023": 10}}), "Reconcile each opening"),
    "opening older than ten years": (lambda r, p: p["prior_year"]["imported_ftc_baskets"][0].update(
        carryforward_by_origin_year={"2023": 250, "2014": 10}), "outside the reviewed origin years"),
    "unreconciled legacy aggregate": (lambda r, p: p.update(prior_year={"unused_ftc_carryforward": 300}),
                                      "Reconcile the prior foreign tax carryover"),
    "tax paid off the categories": (lambda r, p: r["form_1116_ftc"].update(foreign_tax_paid_usd=800.01),
                                    "reconcile to total foreign tax paid"),
    "carryover applied total": (lambda r, p: r["form_1116_ftc"].update(carryover_applied_usd=99.99),
                                "reconcile the carryover applied"),
    "carryforward created total": (lambda r, p: r["form_1116_ftc"].update(carryforward_created_usd=.01),
                                   "reconcile the carryover applied"),
    "Part IV": (lambda r, p: _claim(r, 899.99), "Part IV must reconcile"),
}


@pytest.mark.parametrize("name", sorted(_FORM_1116_REFUSALS))
def test_every_form_1116_rule_refuses_on_its_own(name):
    change, message = _FORM_1116_REFUSALS[name]
    result, profile = _form_1116_return()
    assert not _evaluate_ftc(result, 800, profile=profile).failed
    change(result, profile)
    issues = _ftc_issues(result, 800, profile=profile)
    assert any(message in issue for issue in issues), issues


def test_form_1116_line_18_admits_a_positive_capital_gain_and_part_iv_stops_at_line_20():
    result, profile = _form_1116_return()
    result["form_1040"].update(line_3a_qualified_dividends=0, line_7_capital_gain=5000)
    assert not _evaluate_ftc(result, 800, profile=profile).failed
    result["form_1040"]["line_7_capital_gain"] = 4999.99
    assert _evaluate_ftc(result, 800, profile=profile).failed
    # A capital loss reduces neither the dividends nor the bound.
    result["form_1040"].update(line_3a_qualified_dividends=8409.01, line_7_capital_gain=-4000)
    assert not _evaluate_ftc(result, 800, profile=profile).failed
    # Part IV line 33 is the smaller of line 20 and the summed credits (900).
    result, profile = _form_1116_return()
    result["form_1040"]["line_16_tax"] = 850
    _review(result).update(method="external", line_20=850)
    _claim(result, 900)
    assert any("Part IV must reconcile" in issue for issue in _ftc_issues(result, 800, profile=profile))
    _claim(result, 850)
    assert not _evaluate_ftc(result, 800, profile=profile).failed


@pytest.mark.parametrize("method", ["checked", "external"])
def test_schedule_b_uses_the_oldest_carryover_first_under_either_method(method):
    # Passive: current-year tax 300 against a 400 limitation leaves a 100 excess
    # limitation. Schedule B line 4 takes it from 2022's 50, then 50 of 2023.
    result, profile = _form_1116_return()
    profile["prior_year"]["imported_ftc_baskets"][0]["carryforward_by_origin_year"] = {"2022": 50, "2023": 250}
    _review(result)["method"] = method
    _passive(result).update(line_10_carryover_by_origin_year={"2022": 50, "2023": 250}, line_14_eligible_tax=600,
                            used_carryover_by_origin_year={"2022": 50, "2023": 50},
                            closing_carryforward_by_origin_year={"2023": 200})
    assert not _evaluate_ftc(result, 800, profile=profile).failed
    _passive(result).update(used_carryover_by_origin_year={"2023": 100},
                            closing_carryforward_by_origin_year={"2022": 50, "2023": 150})
    issues = _ftc_issues(result, 800, profile=profile)
    assert any("must use the oldest carryover first" in issue for issue in issues), issues


def test_section_951a_category_income_has_no_carryover():
    # "No foreign tax carryovers are allowed for foreign taxes paid or accrued
    # on section 951A category income" (2025 Form 1116 instructions, line 10).
    result, profile = _form_1116_return()
    profile["prior_year"]["imported_ftc_baskets"][0]["basket"] = "section_951a"
    issues = _ftc_issues(result, 800, profile=profile)
    assert any("Section 951A category foreign taxes have no carryover" in issue for issue in issues), issues
    result, profile = _form_1116_return()
    _review(result)["method"] = "external"
    _general(result).update(basket="section_951a", line_23_limitation=400, line_24_credit=400,
                            closing_carryforward_by_origin_year={"2025": 100})
    result["form_1116_ftc"]["carryforward_created_usd"] = 100
    _claim(result, 800)
    issues = _ftc_issues(result, 800, profile=profile)
    assert any("section 951A category income, which has no foreign tax carryover" in issue
               for issue in issues), issues
    _general(result)["basket"] = "general"
    assert not _evaluate_ftc(result, 800, profile=profile).failed


def _ss_w2(number, wage, withheld, *, person="primary", payer=None, tips=0):
    record = _record(doc_id=f"ss-{number}", file=f"documents/ss-{number}.pdf",
                     payer=payer or f"Employer {number}", person=person,
                     key_boxes={"wages": wage, "federal_withholding_w2": 0,
                                "ss_wages": wage, "ss_tax_withheld": withheld, "ss_tips": tips})
    record["source_form"] = {"tax_year": 2025, "series_id": f"payroll-{number}",
                             "employer_ein": f"12-{number:07d}"}
    return record


_SS_LEDGER_DIGEST = "a" * 64
_SS_EMPLOYER_REVIEW = "input.excess_ss_employers"


def _review_ss_employers(*records):
    sources = {"parse_ledger.json": _SS_LEDGER_DIGEST}
    for index, record in enumerate(records, 1):
        record["source_sha256"] = f"{index:064x}"
        sources[record["file"]] = record["source_sha256"]
    return {_SS_EMPLOYER_REVIEW: {"outcome": "reviewed", "inputs": sources}}


def _ss_return(*records, claimed=0, evidence=None):
    ledger = _ledger(*records)
    result = _result(wages=sum(r["key_boxes"]["wages"] for r in records), w2_wh=0,
                     schedule_3_line_11_excess_ss=claimed, line_31_schedule3_part2=claimed)
    result["meta"] = {"tax_year": 2025, "filing_status": "MFJ"}
    return T.evaluate(ledger, result, [r.file for r in ledger], tax_law=_SOCIAL_SECURITY_LAW,
                      evidence_items=evidence, ledger_sha256=_SS_LEDGER_DIGEST)


def test_excess_social_security_credit_matches_w2s_for_one_employee():
    first = _ss_w2(1, 100000, 6200)
    second = _ss_w2(2, 90000, 6200, tips=10000)
    # $6,200 + $6,200 minus $176,100 × 6.2% = $1,481.80. The second
    # employer's tax covers taxable tips as well as Box 3 wages.
    evidence = _review_ss_employers(first, second)
    assert not _ss_return(first, second, claimed=1481.80, evidence=evidence).failed
    report = _ss_return(first, second)
    assert report.failed
    assert any("Schedule 3 line 11 disagrees" in item for item in report.missing_result_targets)
    second["key_boxes"].pop("ss_tax_withheld")
    incomplete = _ss_return(first, second, claimed=1481.80)
    assert any("W-2 Box 4" in item for item in incomplete.missing_result_targets)


def test_excess_social_security_is_never_pooled_between_spouses():
    first = _ss_w2(1, 100000, 6200)
    second = _ss_w2(2, 100000, 6200, person="spouse")
    assert not _ss_return(first, second).failed
    assert _ss_return(first, second, claimed=1481.80).failed


def test_one_employer_over_withholding_is_excluded_from_the_credit():
    employer_error = _ss_w2(1, 176100, 11400)
    # A single employer's excess over $10,918.20 is corrected by that employer.
    assert not _ss_return(employer_error).failed
    assert _ss_return(employer_error, claimed=481.80).failed
    first = _ss_w2(1, 100000, 6200, payer="Acme Corp")
    second = _ss_w2(2, 100000, 6200, payer="Acme Corporation")
    second["source_form"]["employer_ein"] = first["source_form"]["employer_ein"]
    assert not _ss_return(first, second).failed
    assert _ss_return(first, second, claimed=1481.80).failed


def test_distinct_employer_eins_support_the_credit_even_when_names_match():
    first = _ss_w2(1, 100000, 6200, payer="Example Payroll")
    second = _ss_w2(2, 100000, 6200, payer="Example Payroll")
    assert _ss_return(first, second, claimed=1481.80).failed
    evidence = _review_ss_employers(first, second)
    assert not _ss_return(first, second, claimed=1481.80, evidence=evidence).failed


def test_related_employer_names_require_review_bound_to_both_w2s_and_the_ledger():
    first = _ss_w2(1, 100000, 6200, payer="Acme")
    second = _ss_w2(2, 100000, 6200, payer="Acme Inc")
    report = _ss_return(first, second, claimed=1481.80)
    assert any(_SS_EMPLOYER_REVIEW in item and "Review original W-2 documents #1, #2" in item
               # A spouse's W-2 filed under the other makes a credit neither has.
               and "the employee in Box e is the person recorded" in item
               for item in report.missing_result_targets)
    evidence = _review_ss_employers(first, second)
    assert not _ss_return(first, second, claimed=1481.80, evidence=evidence).failed

    item = evidence[_SS_EMPLOYER_REVIEW]
    for name in (first["file"], second["file"], "parse_ledger.json"):
        wrong_inputs = item["inputs"] | {name: "b" * 64}
        stale = {_SS_EMPLOYER_REVIEW: {**item, "inputs": wrong_inputs}}
        assert _ss_return(first, second, claimed=1481.80, evidence=stale).failed
    opened = {_SS_EMPLOYER_REVIEW: {"outcome": "open", "inputs": {}}}
    assert _ss_return(first, second, claimed=1481.80, evidence=opened).failed


def test_misread_ein_and_unrelated_ocr_name_cannot_support_excess_social_security():
    first = _ss_w2(1, 100000, 6200, payer="Northwind USA")
    second = _ss_w2(2, 100000, 6200, payer="N0rthw1nd United States")
    # If these are one employer, the excess above the annual maximum is
    # that employer's to repay. Parsed names and distinct EINs can both be wrong.
    report = _ss_return(first, second, claimed=1481.80)
    assert any(_SS_EMPLOYER_REVIEW in issue and "#1" in issue and "#2" in issue
               for issue in report.missing_result_targets)

    reviewed = _review_ss_employers(first, second)
    item = reviewed[_SS_EMPLOYER_REVIEW]
    inputs = item["inputs"]
    for file in (first["file"], second["file"]):
        partial = {_SS_EMPLOYER_REVIEW: {**item, "inputs": {k: v for k, v in inputs.items() if k != file}}}
        assert _ss_return(first, second, claimed=1481.80, evidence=partial).failed
    assert not _ss_return(first, second, claimed=1481.80, evidence=reviewed).failed

    second["source_form"]["employer_ein"] = first["source_form"]["employer_ein"]
    assert _ss_return(first, second, claimed=1481.80).failed
    assert not _ss_return(first, second).failed


def test_related_employer_names_below_wage_base_need_no_review():
    first = _ss_w2(1, 80000, 4960, payer="Acme")
    second = _ss_w2(2, 80000, 4960, payer="Acme Inc")
    assert not _ss_return(first, second).failed


def test_a_positive_railroad_bound_names_every_supporting_w2():
    first = _ss_w2(1, 50000, 3100, payer="Acme")
    first["key_boxes"].update(rrta_tier1_tax_withheld=1, rrta_compensation=100)
    second = _ss_w2(2, 50000, 3100, payer="Acme Inc")
    unrelated = _ss_w2(3, 100000, 6200, payer="Other Company")
    evidence = _review_ss_employers(first, second)
    report = _ss_return(first, second, unrelated, claimed=1482.80, evidence=evidence)
    assert any("Review original W-2 documents #3" in item for item in report.missing_result_targets)
    evidence = _review_ss_employers(first, second, unrelated)
    assert not _ss_return(first, second, unrelated, claimed=1482.80, evidence=evidence).failed


def test_multiple_related_employers_can_need_review_even_if_each_pair_does_not():
    records = [_ss_w2(index, 60000, 3720, payer=payer) for index, payer in
               enumerate(("Acme", "Acme Inc", "Acme West"), 1)]
    # Any pair earns less than the wage base. Together, one merged employer
    # would have no credit, versus $11,160 less $10,918.20 for three employers.
    assert _ss_return(*records, claimed=241.80).failed
    evidence = _review_ss_employers(*records)
    assert not _ss_return(*records, claimed=241.80, evidence=evidence).failed


def test_a_misread_railroad_employer_needs_every_w2_reviewed():
    # One employer read as two, with $1 of Tier 1 tax on one W-2. Two groups
    # bound $6,200 + $6,201 - $10,918.20 = $1,482.80; as one employer the
    # $12,400 counts up to one maximum, $10,918.20, and the bound is zero.
    first = _ss_w2(1, 100000, 6200, payer="Northwind USA")
    first["key_boxes"].update(rrta_tier1_tax_withheld=1, rrta_compensation=100)
    second = _ss_w2(2, 100000, 6200, payer="N0rthw1nd United States")
    report = _ss_return(first, second, claimed=1482.80)
    assert any(_SS_EMPLOYER_REVIEW in item and "Review original W-2 documents #1, #2" in item
               and "RRTA compensation and Tier 1 tax" in item
               for item in report.missing_result_targets), report.missing_result_targets
    reviewed = _review_ss_employers(first, second)
    item = reviewed[_SS_EMPLOYER_REVIEW]
    for file in (first["file"], second["file"]):
        partial = {k: v for k, v in item["inputs"].items() if k != file}
        assert _ss_return(first, second, claimed=1482.80,
                          evidence={_SS_EMPLOYER_REVIEW: {**item, "inputs": partial}}).failed
    assert not _ss_return(first, second, claimed=1482.80, evidence=reviewed).failed


def test_a_claim_above_the_railroad_bound_is_refused_before_any_review():
    # Two railroad employers bound $2,000 + $10,000 - $10,918.20 = $1,081.80
    # with Tier 1 uncapped. The RRTA compensation can only lower that, and a
    # review cannot raise it, so $5,000 is refused without asking for either.
    records = []
    for index, tier_1 in ((1, 2000), (2, 10000)):
        record = _ss_w2(index, 100000, 0)
        record["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=tier_1)
        records.append(record)
    report = _ss_return(*records, claimed=5000)
    assert any("upper bound" in item for item in report.missing_result_targets), report.missing_result_targets
    assert not any(_SS_EMPLOYER_REVIEW in item or "RRTA compensation" in item
                   for item in report.missing_result_targets)
    # Within the uncapped bound, the compensation comes first, then the review.
    report = _ss_return(*records, claimed=1081.80)
    assert any("Review original W-2 documents #1, #2 for the RRTA compensation" in item
               for item in report.missing_result_targets), report.missing_result_targets
    assert not any(_SS_EMPLOYER_REVIEW in item for item in report.missing_result_targets)
    for record in records:
        # $176,100 caps Tier 1 at $10,918.20, above either amount withheld.
        record["key_boxes"]["rrta_compensation"] = 176100
    assert any(_SS_EMPLOYER_REVIEW in item for item in _ss_return(*records, claimed=1081.80).missing_result_targets)


def test_a_zero_railroad_bound_needs_no_employer_review():
    # $100,000 of wages in all: a zero bound cannot be over-stated, so the
    # claim is refused by the bound, not sent to a review.
    first = _ss_w2(1, 50000, 3100, payer="Acme")
    first["key_boxes"]["rrta_tier1_tax_withheld"] = 1
    second = _ss_w2(2, 50000, 3100, payer="Acme Inc")
    report = _ss_return(first, second, claimed=0.01)
    assert any("upper bound" in item for item in report.missing_result_targets), report.missing_result_targets
    assert not any(_SS_EMPLOYER_REVIEW in item for item in report.missing_result_targets)


def test_a_claim_the_social_security_w2s_support_needs_no_rrta_compensation():
    # $6,200 + $6,200 - $10,918.20 = $1,481.80 without any Tier 1 tax, so the
    # unread compensation behind $100 of Tier 1 tax cannot matter to that
    # claim. Above it, the claim rests on the unread amount.
    first = _ss_w2(1, 100000, 6200)
    second = _ss_w2(2, 100000, 6200)
    railroad = _ss_w2(3, 10000, 0)
    railroad["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=100)
    evidence = _review_ss_employers(first, second, railroad)
    assert not _ss_return(first, second, railroad, claimed=1481.80, evidence=evidence).failed
    report = _ss_return(first, second, railroad, claimed=1481.81, evidence=evidence)
    assert any("Review original W-2 documents #3 for the RRTA compensation" in item
               for item in report.missing_result_targets), report.missing_result_targets
    railroad["key_boxes"]["rrta_compensation"] = 10000
    evidence = _review_ss_employers(first, second, railroad)
    assert not _ss_return(first, second, railroad, claimed=1581.80, evidence=evidence).failed
    assert _ss_return(first, second, railroad, claimed=1581.81, evidence=evidence).failed


def test_every_w2_from_a_tier_1_employer_needs_its_rrta_compensation():
    # One railroad employer on two W-2s, $50,000 each: $100,000 caps its
    # $6,200 of Tier 1 tax at $6,200, and $6,200 + $6,200 - $10,918.20 is
    # $1,481.80. With only the first W-2's compensation recorded, the second
    # read as $0 and capped Tier 1 at $3,100: a refusal no message explained.
    first = _ss_w2(1, 50000, 0)
    first["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=6200)
    second = _ss_w2(2, 50000, 0)
    second["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=0)
    second["source_form"]["employer_ein"] = first["source_form"]["employer_ein"]
    ss = _ss_w2(3, 100000, 6200)
    records = (first, second, ss)
    report = _ss_return(*records, claimed=1481.80, evidence=_review_ss_employers(*records))
    assert any("Review original W-2 documents #1, #2 for the RRTA compensation" in item
               for item in report.missing_result_targets), report.missing_result_targets
    first["key_boxes"]["rrta_compensation"] = 50000
    report = _ss_return(*records, claimed=1481.80, evidence=_review_ss_employers(*records))
    assert any("Review original W-2 documents #2 for the RRTA compensation" in item
               for item in report.missing_result_targets), report.missing_result_targets
    second["key_boxes"]["rrta_compensation"] = 50000
    assert not _ss_return(*records, claimed=1481.80, evidence=_review_ss_employers(*records)).failed
    # A W-2 from that employer that prints no RRTA compensation records 0.
    second["key_boxes"]["rrta_compensation"] = 0
    assert _ss_return(*records, claimed=1481.80, evidence=_review_ss_employers(*records)).failed


def test_a_refusal_names_rrta_amounts_on_a_record_not_named_as_a_w2():
    ss = _ss_w2(1, 100000, 6200)
    railroad = _ss_w2(2, 100000, 0)
    railroad["form_type"] = "Wage and Tax Statement"
    railroad["key_boxes"].update(ss_wages=0, rrta_compensation=100000, rrta_tier1_tax_withheld=6200)
    report = _ss_return(ss, railroad, claimed=1481.80, evidence=_review_ss_employers(ss, railroad))
    assert any("Documents #2 report RRTA amounts but are not recorded as a W-2" in item
               for item in report.missing_result_targets), report.missing_result_targets
    railroad["form_type"] = "W-2"
    assert not _ss_return(ss, railroad, claimed=1481.80, evidence=_review_ss_employers(ss, railroad)).failed
    # Its RRTA amounts are dropped, so asking for its compensation would loop.
    unnamed = _ss_w2(3, 1000, 0)
    unnamed["form_type"] = "Wage and Tax Statement"
    unnamed["key_boxes"].update(ss_wages=0)
    unnamed["source_form"]["employer_ein"] = railroad["source_form"]["employer_ein"]
    records = (ss, railroad, unnamed)
    assert not _ss_return(*records, claimed=1481.80, evidence=_review_ss_employers(*records)).failed


def test_a_refusal_over_a_compensation_capped_bound_names_the_w2s_to_reread():
    # RRTA compensation misread as $9,000 caps the $5,580 of Tier 1 tax at
    # $558: $558 + $6,200 is below $10,918.20, so the bound is zero. Read as
    # $90,000 the cap is $5,580: $5,580 + $6,200 - $10,918.20 = $861.80.
    railroad = _ss_w2(1, 100000, 0)
    railroad["key_boxes"].update(ss_wages=0, rrta_compensation=9000, rrta_tier1_tax_withheld=5580)
    social = _ss_w2(2, 100000, 6200)
    evidence = _review_ss_employers(railroad, social)
    report = _ss_return(railroad, social, claimed=861.80, evidence=evidence)
    assert any("upper bound" in item and "RRTA compensation recorded on W-2 documents #1 limits" in item
               for item in report.missing_result_targets), report.missing_result_targets
    railroad["key_boxes"]["rrta_compensation"] = 90000
    assert not _ss_return(railroad, social, claimed=861.80, evidence=evidence).failed
    # A cap that counts all of the Tier 1 tax lowered nothing, so the
    # refusal does not send the filer to re-read the compensation.
    report = _ss_return(railroad, social, claimed=861.81, evidence=evidence)
    assert any("upper bound" in item for item in report.missing_result_targets), report.missing_result_targets
    assert not any("re-read" in item for item in report.missing_result_targets)


def test_an_unread_compensation_that_cannot_move_its_employers_share_is_not_asked_for():
    # The first employer's Social Security tax is already the $10,918.20
    # maximum, so its $100 of Tier 1 tax counts for nothing whatever its
    # compensation. The second employer's $6,200 is unknown between $0 and
    # $6,200 until its compensation is read: the bound is $6,200, the floor $0.
    first = _ss_w2(1, 176100, 10918.20)
    first["key_boxes"].update(rrta_tier1_tax_withheld=100)
    second = _ss_w2(2, 100000, 0)
    second["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=6200)
    evidence = _review_ss_employers(first, second)
    report = _ss_return(first, second, claimed=6200, evidence=evidence)
    assert any("Review original W-2 documents #2 for the RRTA compensation" in item
               for item in report.missing_result_targets), report.missing_result_targets
    second["key_boxes"]["rrta_compensation"] = 100000
    assert not _ss_return(first, second, claimed=6200, evidence=evidence).failed


def test_refusals_name_railroad_tax_they_could_not_count():
    first = _ss_w2(1, 100000, 6200)
    second = _ss_w2(2, 100000, 6200)
    # A parse leaves an unread Tier 1 amount out, so this W-2 adds nothing.
    compensation_only = _ss_w2(3, 100000, 0)
    compensation_only["key_boxes"].update(ss_wages=0, rrta_compensation=100000)
    records = (first, second, compensation_only)
    report = _ss_return(*records, claimed=2000, evidence=_review_ss_employers(*records))
    assert any("disagrees" in item and "W-2 documents #3 report RRTA amounts with no Tier 1 tax" in item
               for item in report.missing_result_targets), report.missing_result_targets
    compensation_only["key_boxes"]["rrta_tier1_tax_withheld"] = 0
    report = _ss_return(*records, claimed=2000, evidence=_review_ss_employers(*records))
    assert not any("no Tier 1 tax" in item for item in report.missing_result_targets)
    # Below the primary's $1,481.80, the spouse's railroad claim is refused
    # before any bound, and the record its bound would leave out is named.
    railroad = _ss_w2(4, 100000, 0, person="spouse")
    railroad["key_boxes"].update(ss_wages=0, rrta_compensation=100000, rrta_tier1_tax_withheld=6200)
    unnamed = _ss_w2(5, 100000, 0, person="spouse")
    unnamed["form_type"] = "Wage and Tax Statement"
    unnamed["key_boxes"].update(ss_wages=0, rrta_compensation=100000, rrta_tier1_tax_withheld=6200)
    report = _ss_return(first, second, railroad, unnamed, claimed=1000)
    assert any("is less than the other employee's" in item and "Documents #4 report RRTA amounts" in item
               for item in report.missing_result_targets), report.missing_result_targets


def test_a_w2_without_box_4_still_needs_the_employer_review():
    # Under the second employer's EIN, the untaxed W-2's wages lift that
    # employer's cap from $3,100 to $9,300, so all $6,200 counts: $12,400
    # less $10,918.20 is $1,481.80. Were its Box b misread, the second
    # employer over-withheld $3,100 of its own and the credit is zero.
    first = _ss_w2(1, 100000, 6200)
    second = _ss_w2(2, 50000, 6200)
    untaxed = _ss_w2(3, 100000, 0)
    untaxed["source_form"]["employer_ein"] = second["source_form"]["employer_ein"]
    reviewed = _review_ss_employers(first, second)
    report = _ss_return(first, second, untaxed, claimed=1481.80, evidence=reviewed)
    assert any("Review original W-2 documents #3" in item for item in report.missing_result_targets), \
        report.missing_result_targets
    assert not _ss_return(first, second, untaxed, claimed=1481.80,
                          evidence=_review_ss_employers(first, second, untaxed)).failed


def test_an_employer_review_asks_to_reparse_a_w2_without_source_bytes():
    first = _ss_w2(1, 100000, 6200)
    second = _ss_w2(2, 100000, 6200)
    evidence = _review_ss_employers(first, second)
    del second["source_sha256"]
    report = _ss_return(first, second, claimed=1481.80, evidence=evidence)
    assert any("Review original W-2 documents #2" in item and "Re-parse documents #2" in item
               for item in report.missing_result_targets), report.missing_result_targets
    # No W-2 here reports RRTA, so the review does not send the filer to look for it.
    assert not any("RRTA" in item for item in report.missing_result_targets)


def test_a_refusal_keeps_the_forms_the_current_outcome_binds():
    # The outcome binds the primary's pair; the spouse's pair, newly in play,
    # is named, and so are the bound forms, since recording replaces inputs.
    records = [_ss_w2(1, 100000, 6200, payer="Acme"), _ss_w2(2, 100000, 6200, payer="Acme Inc"),
               _ss_w2(3, 100000, 6200, payer="Beta", person="spouse"),
               _ss_w2(4, 100000, 6200, payer="Beta Corp", person="spouse")]
    evidence = _review_ss_employers(*records[:2])
    for index, record in enumerate(records[2:], 3):
        record["source_sha256"] = f"{index:064x}"
    report = _ss_return(*records, claimed=2963.60, evidence=evidence)
    assert any("Review original W-2 documents #3, #4" in item and "keeping documents #1, #2 it already binds" in item
               for item in report.missing_result_targets), report.missing_result_targets


def test_both_spouses_unreviewed_w2s_are_named_in_one_refusal():
    records = [_ss_w2(1, 100000, 6200, payer="Acme"), _ss_w2(2, 100000, 6200, payer="Acme Inc"),
               _ss_w2(3, 100000, 6200, payer="Beta", person="spouse"),
               _ss_w2(4, 100000, 6200, payer="Beta Corp", person="spouse")]
    report = _ss_return(*records, claimed=2963.60)
    assert any("Review original W-2 documents #1, #2, #3, #4" in item
               for item in report.missing_result_targets), report.missing_result_targets
    evidence = _review_ss_employers(*records)
    assert not _ss_return(*records, claimed=2963.60, evidence=evidence).failed


@pytest.mark.parametrize("claimed", [0, 1481.80])
def test_positive_social_security_credit_needs_ein_on_each_employee_w2(claimed):
    first = _ss_w2(1, 100000, 6200)
    second = _ss_w2(2, 100000, 6200)
    del second["source_form"]["employer_ein"]
    report = _ss_return(first, second, claimed=claimed)
    assert any("W-2 Box b" in item for item in report.missing_result_targets)


def test_unrelated_spouse_does_not_need_ein_or_review_for_employee_credit():
    first = _ss_w2(1, 100000, 6200)
    second = _ss_w2(2, 100000, 6200)
    spouse = _ss_w2(3, 100000, 6200, person="spouse")
    del spouse["source_form"]["employer_ein"]
    evidence = _review_ss_employers(first, second)
    assert not _ss_return(first, second, spouse, claimed=1481.80, evidence=evidence).failed


def test_legacy_zero_credit_can_group_related_names():
    first = _ss_w2(1, 100000, 6200, payer="Example")
    second = _ss_w2(2, 100000, 6200, payer="Example Inc")
    for record in (first, second):
        del record["source_form"]["employer_ein"]
    assert not _ss_return(first, second).failed
    report = _ss_return(first, second, claimed=1481.80)
    assert any("W-2 Box b" in item for item in report.missing_result_targets)


@pytest.mark.parametrize("second_ein", [None, "12-0000009"])
def test_a_w2_without_an_ein_joins_a_related_employer_on_the_zero_path(second_ein):
    """With one EIN known, names were ignored for the EIN; with two known, for
    the W-2 lacking one. Adding an employer that withheld nothing turned a
    zero-credit return into a refusal."""
    first = _ss_w2(1, 176100, 10918.20, payer="Acme")
    no_ein = _ss_w2(2, 50000, 3100, payer="Acme Inc")
    del no_ein["source_form"]["employer_ein"]
    records = [first, no_ein]
    if second_ein:
        other = _ss_w2(9, 10000, 0, payer="Beta")
        other["source_form"]["employer_ein"] = second_ein
        records.append(other)
    assert not _ss_return(*records).failed
    report = _ss_return(*records, claimed=3100)
    assert any("each of the taxpayer's Social Security W-2s" in item for item in report.missing_result_targets)


def test_a_w2_without_an_ein_bridging_two_eins_refuses_a_claim():
    first = _ss_w2(1, 100000, 6200, payer="Acme")
    second = _ss_w2(2, 100000, 6200, payer="Acme Inc")
    third = _ss_w2(3, 10000, 620, payer="Acme Holdings")
    del third["source_form"]["employer_ein"]
    # The EIN-less W-2 relates to both names and joins them, which can only
    # lower the credit; a claim is refused until its EIN is recorded.
    report = _ss_return(first, second, third, claimed=1481.80)
    assert any("W-2 Box b" in item for item in report.missing_result_targets)


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 0, 1), (1, 2, 0)])
def test_a_w2_without_an_ein_never_merges_two_eins_into_a_zero_credit(order):
    """Joined to both, it merged two employers and read their $11,228.20
    excess as zero, so a claim of zero passed with the credit lost."""
    first = _ss_w2(1, 176100, 10918.20, payer="Acme")
    second = _ss_w2(2, 176100, 10918.20, payer="Acme Holdings")
    bridge = _ss_w2(3, 5000, 310, payer="Acme Holdings West")
    del bridge["source_form"]["employer_ein"]
    records = [(first, second, bridge)[index] for index in order]
    report = _ss_return(*records)
    assert any("W-2 Box b" in item for item in report.missing_result_targets)
    # Recorded, it is a third employer: $10,918.20 + $10,918.20 + $310 less
    # one year's $10,918.20 maximum.
    bridge["source_form"]["employer_ein"] = "12-0000003"
    assert _ss_return(*records, claimed=11228.20).failed
    evidence = _review_ss_employers(*records)
    assert not _ss_return(*records, claimed=11228.20, evidence=evidence).failed


@pytest.mark.parametrize("order", [(0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0)])
def test_a_w2_related_to_two_eins_stays_alone_in_any_order(order):
    """It joined whichever employer the loop met first: beside one at the
    maximum, a zero claim passed in some orders and not in others."""
    first = _ss_w2(1, 176100, 10918.20, payer="Acme")
    second = _ss_w2(2, 5000, 0, payer="Acme Holdings")
    unknown = _ss_w2(3, 5000, 310, payer="Acme Holdings West")
    del unknown["source_form"]["employer_ein"]
    records = [(first, second, unknown)[index] for index in order]
    report = _ss_return(*records)
    assert any("W-2 Box b" in item for item in report.missing_result_targets)


def test_the_ein_review_names_the_employee_with_two_w2s():
    """A spouse's single W-2 without an EIN cannot have a credit, so the
    taxpayer's wrong figure was reported as the spouse's missing EIN."""
    first = _ss_w2(1, 100000, 6200)
    second = _ss_w2(2, 100000, 6200)
    spouse = _ss_w2(3, 50000, 3100, person="spouse")
    del spouse["source_form"]["employer_ein"]
    report = _ss_return(first, second, spouse, claimed=1481.81)
    assert any("Schedule 3 line 11 disagrees" in item for item in report.missing_result_targets)
    assert not any("W-2 Box b" in item for item in report.missing_result_targets)
    spouse["key_boxes"].update(wages=100000, ss_wages=100000, ss_tax_withheld=6200)
    spouse_second = _ss_w2(4, 100000, 6200, person="spouse")
    report = _ss_return(first, second, spouse, spouse_second, claimed=2963.60)
    assert any("each of the spouse's Social Security W-2s" in item for item in report.missing_result_targets)


def test_railroad_credit_requires_an_ein_on_each_w2():
    ss = _ss_w2(1, 100000, 6200)
    railroad = _ss_w2(2, 100000, 0)
    railroad["key_boxes"].update(ss_wages=0, rrta_compensation=100000, rrta_tier1_tax_withheld=6200)
    evidence = _review_ss_employers(ss, railroad)
    for record in (ss, railroad):
        del record["source_form"]["employer_ein"]
    for index, record in enumerate((ss, railroad), 1):
        report = _ss_return(ss, railroad, claimed=1481.80, evidence=evidence)
        assert any("W-2 Box b" in item for item in report.missing_result_targets)
        record["source_form"]["employer_ein"] = f"12-{index:07d}"
    evidence = _review_ss_employers(ss, railroad)
    assert not _ss_return(ss, railroad, claimed=1481.80, evidence=evidence).failed
    assert _ss_return(ss, railroad, claimed=1481.81, evidence=evidence).failed


def test_single_railroad_employer_overwithholding_cannot_support_credit():
    railroad = _ss_w2(1, 200000, 0)
    railroad["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=12000)
    assert not _ss_return(railroad).failed
    assert _ss_return(railroad, claimed=1081.80).failed


def test_railroad_and_social_security_from_the_same_employer_are_capped_together():
    railroad = _ss_w2(1, 100000, 0)
    railroad["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=6200)
    ss = _ss_w2(2, 100000, 6200)
    ss["source_form"]["employer_ein"] = railroad["source_form"]["employer_ein"]
    assert _ss_return(railroad, ss, claimed=1481.80).failed


@pytest.mark.parametrize("ss_withheld,claimed,refused", [
    (6200, 1481.80, True), (6200, 0, False), (3100, 0, False), (3100.01, 0.01, True),
])
def test_a_social_security_employers_own_overwithholding_stays_out_of_the_railroad_bound(
        ss_withheld, claimed, refused):
    # $50,000 of Box 3 wages bears $3,100 of Social Security tax; with
    # $6,200 of Tier 1 the two employers' creditable tax is $9,300, under one
    # maximum, so no credit. Counted in full, $6,200 + $6,200 bound $1,481.80.
    railroad = _ss_w2(1, 100000, 0)
    railroad["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=6200)
    ss = _ss_w2(2, 50000, ss_withheld)
    assert _ss_return(railroad, ss, claimed=claimed).failed is refused


def test_railroad_employers_own_overwithholding_below_the_annual_maximum_stays_out_of_the_credit():
    railroad = _ss_w2(1, 100000, 0)
    railroad["key_boxes"].update(ss_wages=0, rrta_compensation=95000, rrta_tier1_tax_withheld=6200)
    social = _ss_w2(2, 100000, 6200)
    evidence = _review_ss_employers(railroad, social)
    # The railroad could withhold only $5,890. Add $6,200 from the other
    # employer and subtract the $10,918.20 maximum for a $1,171.80 credit.
    assert not _ss_return(railroad, social, claimed=1171.80, evidence=evidence).failed
    for claimed in (1171.81, 1481.80):
        report = _ss_return(railroad, social, claimed=claimed, evidence=evidence)
        assert any("employer-capped upper bound" in item for item in report.missing_result_targets)


def test_railroad_compensation_from_another_w2_with_the_same_ein_applies_to_the_employers_cap():
    railroad = _ss_w2(1, 100000, 0)
    railroad["key_boxes"].update(ss_wages=0, rrta_compensation=50000, rrta_tier1_tax_withheld=6200)
    other = _ss_w2(2, 100000, 0)
    other["key_boxes"].update(ss_wages=0, rrta_compensation=50000, rrta_tier1_tax_withheld=0)
    other["source_form"]["employer_ein"] = railroad["source_form"]["employer_ein"]
    social = _ss_w2(3, 100000, 6200)
    evidence = _review_ss_employers(railroad, other, social)
    # The railroad could withhold $6,200 on $100,000 across its two forms.
    assert not _ss_return(railroad, other, social, claimed=1481.80, evidence=evidence).failed
    employer_ein = other["source_form"].pop("employer_ein")
    report = _ss_return(railroad, other, social, claimed=1481.80, evidence=evidence)
    assert any("Review W-2 Box b" in item for item in report.missing_result_targets)
    other["source_form"]["employer_ein"] = employer_ein
    del evidence[_SS_EMPLOYER_REVIEW]["inputs"][other["file"]]
    report = _ss_return(railroad, other, social, claimed=1481.80, evidence=evidence)
    assert any(_SS_EMPLOYER_REVIEW in item and "W-2 documents #2" in item
               for item in report.missing_result_targets), report.missing_result_targets


def test_positive_railroad_credit_needs_explicit_compensation_for_its_withholding():
    railroad = _ss_w2(1, 100000, 0)
    railroad["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=6200)
    social = _ss_w2(2, 100000, 6200)
    evidence = _review_ss_employers(railroad, social)
    assert not _ss_return(railroad, social).failed
    report = _ss_return(railroad, social, claimed=1481.80, evidence=evidence)
    assert any("RRTA compensation" in item for item in report.missing_result_targets)
    # A reviewed zero is a real amount. None of the railroad tax contributes.
    railroad["key_boxes"]["rrta_compensation"] = 0
    report = _ss_return(railroad, social, claimed=0.01, evidence=evidence)
    assert any("employer-capped upper bound" in item for item in report.missing_result_targets)


def test_tier_1_withholding_does_not_bypass_employer_review_when_both_identity_boxes_are_misread():
    first = _ss_w2(1, 100000, 6200, payer="Northwind USA")
    second = _ss_w2(2, 100000, 6200, payer="N0rthw1nd United States")
    railroad = _ss_w2(3, 1000, 0, payer="Synthetic Railroad")
    railroad["key_boxes"].update(ss_wages=0, rrta_compensation=1000, rrta_tier1_tax_withheld=0.01)
    evidence = _review_ss_employers(railroad)
    report = _ss_return(first, second, railroad, claimed=1481.80, evidence=evidence)
    assert any(_SS_EMPLOYER_REVIEW in item and "W-2 documents #1, #2" in item and "keeping documents #3" in item
               for item in report.missing_result_targets), report.missing_result_targets
    second["source_form"]["employer_ein"] = first["source_form"]["employer_ein"]
    evidence = _review_ss_employers(first, second, railroad)
    report = _ss_return(first, second, railroad, claimed=1481.80, evidence=evidence)
    assert any("employer-capped upper bound" in item for item in report.missing_result_targets)


def test_rrta_tags_on_a_non_w2_do_not_change_the_social_security_credit_check():
    first = _ss_w2(1, 100000, 6200)
    second = _ss_w2(2, 100000, 6200)
    # A zero wage category must not make a non-W-2's RRTA stray tags count.
    stray = _record(doc_id="misc", file="documents/misc.pdf", form_type="1099-INT",
                    payer="Synthetic Bank", person="primary", key_boxes={
                        "wages": 0, "rrta_tier1_tax_withheld": 0.01, "rrta_compensation": 100000})
    evidence = _review_ss_employers(first, second)
    report = _ss_return(first, second, stray, claimed=1000, evidence=evidence)
    assert any("Schedule 3 line 11 disagrees" in item for item in report.missing_result_targets)
    assert not _ss_return(first, second, stray, claimed=1481.80, evidence=evidence).failed


def test_a_w2_identified_by_ordinary_boxes_keeps_its_social_security_share_only():
    railroad = _ss_w2(1, 100000, 0)
    railroad["key_boxes"].update(ss_wages=0, rrta_compensation=100000, rrta_tier1_tax_withheld=6200)
    social = _ss_w2(2, 100000, 6200)
    social["form_type"] = "Employer wage statement"
    social["key_boxes"].update(rrta_compensation=50000, rrta_tier1_tax_withheld=1000)
    evidence = _review_ss_employers(railroad, social)
    # The wage statement's ordinary boxes count, but RRTA requires a W-2.
    assert not _ss_return(railroad, social, claimed=1481.80, evidence=evidence).failed
    report = _ss_return(railroad, social, claimed=1481.81, evidence=evidence)
    assert any("employer-capped upper bound" in item for item in report.missing_result_targets)


def test_railroad_social_security_withholding_needs_its_wages():
    railroad = _ss_w2(1, 100000, 6200)
    railroad["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=6200)
    other = _ss_w2(2, 100000, 0)
    other["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=6200)
    report = _ss_return(railroad, other, claimed=1481.80)
    assert any("Boxes 3 and 7" in item for item in report.missing_result_targets)


def test_a_social_security_w2_beside_a_railroad_w2_needs_its_box_4():
    railroad = _ss_w2(1, 100000, 0)
    railroad["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=6200)
    ss = _ss_w2(2, 100000, 6200)
    del ss["key_boxes"]["ss_tax_withheld"]
    report = _ss_return(railroad, ss, claimed=1481.80)
    assert any("Review W-2 Box 4" in item for item in report.missing_result_targets)


def test_a_mistyped_railroad_ein_needs_the_employer_review():
    # One railroad under two EINs: its own $12,000 is the employer's to
    # refund, but two groups bound $1,081.80.
    records = []
    for index, payer in enumerate(("Union Pacific", "Union Pacific Railroad"), 1):
        record = _ss_w2(index, 100000, 0, payer=payer)
        record["key_boxes"].update(ss_wages=0, rrta_compensation=100000, rrta_tier1_tax_withheld=6000)
        records.append(record)
    report = _ss_return(*records, claimed=1081.80)
    assert any(_SS_EMPLOYER_REVIEW in item and "Review original W-2 documents #1, #2" in item
               for item in report.missing_result_targets), report.missing_result_targets
    evidence = _review_ss_employers(*records)
    assert not _ss_return(*records, claimed=1081.80, evidence=evidence).failed


def test_social_security_and_railroad_w2s_are_named_in_one_refusal():
    # One outcome replaces the last one's inputs, so a refusal naming one path
    # at a time sent the review round in a circle.
    records = [_ss_w2(1, 100000, 6200, payer="Acme"), _ss_w2(2, 100000, 6200, payer="Acme Inc")]
    for index, payer in ((3, "Union Pacific"), (4, "Union Pacific Railroad")):
        record = _ss_w2(index, 100000, 0, payer=payer, person="spouse")
        record["key_boxes"].update(ss_wages=0, rrta_compensation=100000, rrta_tier1_tax_withheld=6000)
        records.append(record)
    report = _ss_return(*records, claimed=2563.60)
    assert any("Review original W-2 documents #1, #2, #3, #4" in item
               for item in report.missing_result_targets), report.missing_result_targets
    evidence = _review_ss_employers(*records)
    assert not _ss_return(*records, claimed=2563.60, evidence=evidence).failed


def test_a_railroad_employees_w2_without_either_tax_needs_no_ein():
    railroad = _ss_w2(1, 100000, 0)
    railroad["key_boxes"].update(ss_wages=0, rrta_compensation=100000, rrta_tier1_tax_withheld=6200)
    ss = _ss_w2(2, 100000, 6200)
    bare = _ss_w2(3, 20000, 0)
    bare["key_boxes"].update(ss_wages=0)
    del bare["source_form"]["employer_ein"]
    # Nor a review: the outcome binds only the two W-2s behind the bound.
    evidence = _review_ss_employers(railroad, ss)
    assert not _ss_return(railroad, ss, bare, claimed=1481.80, evidence=evidence).failed


@pytest.mark.parametrize("claimed", [0, 1000])
def test_a_railroad_spouse_cannot_hide_the_other_spouses_exact_credit(claimed):
    first = _ss_w2(1, 100000, 6200)
    second = _ss_w2(2, 100000, 6200)
    railroad = _ss_w2(3, 100000, 0, person="spouse")
    railroad["key_boxes"].update(ss_wages=0, rrta_tier1_tax_withheld=6200)
    report = _ss_return(first, second, railroad, claimed=claimed)
    assert any("less than the other employee's" in item for item in report.missing_result_targets)


@pytest.mark.parametrize("ein", [None, "12-34", "１２-３４５６７８９", "12-123456a", "12-12345678", "123-4567890"])
def test_employer_ein_requires_w2_box_b_shape(ein):
    record = _ss_w2(1, 100000, 6200)
    record["source_form"]["employer_ein"] = ein
    with pytest.raises(T.TieOutError, match=r"source_form\.employer_ein.*Box b"):
        _ledger(record)


def test_missing_mapped_field_in_present_section_fails():
    """Codex P1 round 7: form_1040 present but line_2b_taxable_interest
    absent must read as $0 and MISMATCH the ledger — not demote the dropped
    1099-INT to an unverifiable warning (exit 0)."""
    recs = _ledger(_record(doc_id="int", file="documents/1099INT.pdf",
                           form_type="1099-INT", payer="Bank",
                           key_boxes={"taxable_interest": 500.0}))
    report = T.evaluate(recs, _result(), ["documents/1099INT.pdf"])
    assert report.failed
    assert report.unverifiable == ()
    check = next(c for c in report.sum_checks if c.category == "taxable_interest")
    assert check.result_total == 0.0 and not check.ok


def test_missing_dotted_path_field_fails():
    """Same class, dotted path: schedule_d present but part_ii_long_term
    absent → cap-gain distributions compare against $0 and fail."""
    recs = _ledger(_record(doc_id="d", file="documents/1099DIV.pdf",
                           form_type="1099-DIV", payer="Fund",
                           key_boxes={"capital_gain_distributions": 3000.0}))
    report = T.evaluate(recs, {"schedule_d": {"line_16_combined": 0}},
                        ["documents/1099DIV.pdf"])
    assert report.failed
    check = next(c for c in report.sum_checks
                 if c.category == "capital_gain_distributions")
    assert check.result_total == 0.0 and not check.ok


def test_state_withholding_ties_to_ca_540():
    recs = _ledger(_record(key_boxes={"wages": 100000.0,
                                      "federal_withholding_w2": 12000.0,
                                      "state_withholding_ca": 6000.0}))
    result = _result()
    result["california_540"] = {"ca_withholding_box17": 6000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"])
    assert not report.failed


class TestNewYorkWithholding:
    """TWO categories, not one. New York City withholding is IT-201 line 73
    and the state's is line 72 — two lines and two refunds — so a city amount
    dropped into the state category would still tie while leaving the city
    withholding unclaimed on a return that owes city tax."""

    def _ny(self, state=0.0, city=0.0):
        return {"new_york_it201": {"refundable_credits_and_payments": {
            "line_72_state_withholding": state,
            "line_73_city_withholding": city}}}

    WAGES = 180000.0
    FED_WH = 31000.0

    def _base(self):
        return _result(wages=self.WAGES, w2_wh=self.FED_WH)

    def _recs(self, **boxes):
        return _ledger(_record(key_boxes={"wages": self.WAGES,
                                          "federal_withholding_w2": self.FED_WH,
                                          **boxes}))

    def test_both_lines_tie(self):
        report = T.evaluate(
            self._recs(state_withholding_ny=11200.0,
                       city_withholding_nyc=6400.0),
            {**self._base(), **self._ny(state=11200.0, city=6400.0)},
            ["documents/W2_Acme.pdf"])
        assert not report.failed

    def test_city_withholding_folded_into_the_state_line_FAILS(self):
        """The defect two categories exist to catch: one figure of 17,600 on
        line 72 ties against nothing, and line 73's 6,400 is lost."""
        report = T.evaluate(
            self._recs(state_withholding_ny=11200.0,
                       city_withholding_nyc=6400.0),
            {**self._base(), **self._ny(state=17600.0, city=0.0)},
            ["documents/W2_Acme.pdf"])
        assert report.failed
        failed = {c.category for c in report.sum_checks if not c.ok}
        assert failed == {"state_withholding_ny", "city_withholding_nyc"}

    def test_a_dropped_city_amount_fails_rather_than_warning(self):
        """The section is present, so the comparison is against a real $0 —
        never demoted to an unverifiable warning."""
        report = T.evaluate(
            self._recs(city_withholding_nyc=6400.0),
            {**self._base(), **self._ny()}, ["documents/W2_Acme.pdf"])
        assert report.failed
        check = next(c for c in report.sum_checks
                     if c.category == "city_withholding_nyc")
        assert check.result_total == 0.0 and not check.ok

    def test_the_categories_are_per_state_like_californias(self):
        """A category spanning states cannot fail when one state's amount
        lands in another state's section — the whole failure this watches
        for. `state_withholding_ca` is the precedent and the shape matches."""
        assert "state_withholding_ny" in T.CATEGORY_TARGETS
        assert "city_withholding_nyc" in T.CATEGORY_TARGETS
        assert "state_withholding" not in T.CATEGORY_TARGETS
        assert T.CATEGORY_TARGETS["state_withholding_ny"][0] == "new_york_it201"
        assert T.CATEGORY_TARGETS["city_withholding_nyc"][0] == "new_york_it201"

    def test_both_halves_shipped_or_the_gate_is_vacuous(self):
        """A registered-but-never-emitted category is dead protection: the
        ledger never carries it, every sum check passes on an empty set, and
        the gate reports clean. Both halves or neither."""
        parse_md = skill_text("tax-parse")
        for category in ("state_withholding_ny", "city_withholding_nyc"):
            assert category in parse_md, category
        assert "Yonkers" in parse_md, (
            "Yonkers withholding is IT-201 line 74 and has no category; the "
            "parse table must SAY so rather than leaving a reader to assume "
            "a zero")

    def test_every_target_path_is_a_real_template_field(self):
        """A path that resolves to nothing compares against $0 for ever — a
        check that can only fail, or only pass, for the wrong reason."""
        template = json.loads(
            (REPO / "agents/templates/result_template.json").read_text())
        for category in ("state_withholding_ny", "city_withholding_nyc"):
            section_name, fields = T.CATEGORY_TARGETS[category]
            node = template[section_name]
            for field in fields:
                for seg in field.split("."):
                    assert seg in node, f"{category}: {field}"
                    node = node[seg]


class TestUnroutedStateWithholding:
    """AA59: a 1099 state amount for CA or NY, whose returns this toolkit
    computes but whose 1099 withholding it does not route yet, blocks the
    gate. Dropped instead, it is a payment the return never claims, which
    over-states the balance due."""

    FILES = ["documents/W2_Acme.pdf", "documents/1099DA.pdf", "documents/1099R.pdf"]

    def _recs(self, amount, category="unrouted_state_withholding", other=None):
        records = [_record(), _record(
            doc_id="da-exchange", file="documents/1099DA.pdf", form_type="1099-DA",
            payer="Exchange", key_boxes={category: amount})]
        if other is not None:
            records.append(_record(doc_id="r-pension", file="documents/1099R.pdf", form_type="1099-R",
                                   payer="Pension", key_boxes={category: other}))
        if category == "other_state_withholding":
            for record in records[1:]:
                record["other_state_withholding_by_state"] = {"CA": record["key_boxes"][category]}
        return _ledger(*records)

    def _target(self, report, category="unrouted_state_withholding"):
        (target,) = [t for t in report.missing_result_targets if t.startswith(category)]
        return target

    def test_an_amount_fails_the_gate_names_its_form_and_says_what_to_do(self):
        report = T.evaluate(self._recs(125.0), _result(), self.FILES[:2])
        assert report.failed
        target = self._target(report)
        assert "da-exchange" in target and "Nothing waives this" in target
        # Preparing only the state return elsewhere clears nothing here.
        assert "still prevents completion, federal included" in target
        # Each way round the block that loses the payment is named, the
        # advisory category among them: nothing checks which state it holds.
        assert "re-read the source and use the supported" in target
        assert "Do not delete the record or hide it" in target
        assert "state income tax withheld on a 1099 or W-2G" in target
        assert "New York City or Yonkers tax withheld" in target

    def test_only_the_forms_carrying_an_amount_are_named(self):
        report = T.evaluate(self._recs(125.0, other=0.0), _result(), self.FILES)
        assert "r-pension" not in self._target(report)

    def test_it_is_never_tied_or_demoted_to_a_warning(self):
        """No result field can hold it, so a sum check could only compare it
        against a section that does not exist."""
        report = T.evaluate(self._recs(125.0), _result(), self.FILES[:2])
        assert all(c.category != "unrouted_state_withholding" for c in report.sum_checks)
        assert "unrouted_state_withholding" not in report.unverifiable

    def test_a_zero_amount_blocks_nothing(self):
        # The 1099-DA owes the option answer whatever its boxes hold (AA59).
        assert not T.evaluate(self._recs(0.0), _result(), self.FILES[:2],
                              option_exercise_answer=False, specific_identification_answer=False).failed

    def test_first_sale_nft_proceeds_block_too(self):
        """Box 11c's proceeds are kept out of 1f, so `capital_proceeds` never
        sees them, and a form that never reaches broker_reporting would
        lose them."""
        report = T.evaluate(self._recs(900.0, "nft_first_sale_proceeds"), _result(), self.FILES[:2])
        target = self._target(report, "nft_first_sale_proceeds")
        assert report.failed and "da-exchange" in target and "Nothing waives this" in target

    def test_another_states_withholding_is_an_advisory_not_a_block(self):
        """A state whose return this run does not compute is claimed on a
        return filed elsewhere: blocking the federal return over it is a block
        with no way through, and dropping it silently loses the reminder."""
        report = T.evaluate(self._recs(300.0, "other_state_withholding"), _result(), self.FILES[:2],
                            option_exercise_answer=False, specific_identification_answer=False)
        assert not report.failed
        (advisory,) = [a for a in report.advisories if a.startswith("other_state_withholding")]
        # The amount is on this return too, for an itemizer, once.
        assert "Schedule A line 5a counts it once, from its own form" in advisory
        # By category AND computed return: a Texas resident's CA 1099 belongs
        # here, as does a generic-estimate state's W-2 box 17.
        assert ("An amount for a state with its own withholding category whose return "
                "this run computes never belongs here") in advisory

    def test_a_1099_routes_only_to_a_state_return_this_run_computes(self):
        """A Texas resident's CA-withheld 1099 has no CA return here: blocking
        their federal return over it would name a return that does not exist."""
        parse_md = skill_text("tax-parse")
        for category in ("ca_1099_withholding", "state_withholding_ny", "state_withholding_nc"):
            (row,) = [line for line in parse_md.splitlines()
                      if "1099's state-tax-withheld box" in line and f"`{category}`" in line]
            assert "this run computes" in row, category

    def test_ptet_takes_line_5a_less_the_usable_credit(self):
        """Tax attributable to K-1 income can differ from the usable PTET
        credit, and a usable credit refunded next year is income then under
        the tax benefit rule, so its timing is not savings. Both the procedure
        and the headroom description must subtract the credit, refunded or not,
        and an unknown credit must degrade toward savings that read low."""
        ptet = " ".join((REPO / ".agents/skills/tax-ptet/SKILL.md").read_text(encoding="utf-8").split())
        assert "`state_local_income_taxes` recipe" in ptet
        assert "PTET credit this year's election makes usable**" in ptet
        assert "less the credit this year's election makes usable" in ptet
        assert "tax benefit rule" in ptet
        assert "Never subtract a credit from an earlier year's election" in ptet
        # The electing state's tax counts at the smaller of payments and the
        # year's tax, and the credit nets against that tax: a prior-year
        # balance or over-withholding otherwise let a refundable excess, PTET
        # already deducted and income in full next year, through as savings.
        assert "smaller of what was paid toward it this year and the owner's tax for the year" in ptet
        assert "no more than that state's tax for the year" in ptet
        assert "**Stop** when a refundable credit (NY, NJ) exceeds that state's tax" in ptet
        assert "`PTET (<STATE>): not priced — refundable credit exceeds the owner's <STATE> tax`" in ptet
        assert "A nonrefundable CA credit beyond the tax carries forward instead: no stop" in ptet
        # Payments below the credit can take the figure negative, which the
        # analyzer refuses; two entities in one state are one credit; and the
        # stopped state must leave the run, or its savings still print.
        assert "flooring the result at 0" in ptet
        # $44,000 less the $10,000 credit; the year's $20,000 tax, paid exactly,
        # counts in full and caps nothing here.
        assert "paid exactly, and a usable $10,000 credit leave `--other-salt 34000`" in ptet
        assert "all of that state's entities' credits together" in ptet
        assert "Leave that state's `--income` out of the run" in ptet
        assert "This holds on the standard deduction too" in ptet
        assert "when every state stops, give the stop lines and deadlines and skip the run" in ptet
        assert "at the same marginal rate both years" in ptet
        assert "as if the entity did not elect" in ptet
        assert "Unknown, take this year's whole PTET as the credit" in ptet
        assert "Do not reduce already-paid withholding" not in ptet
        assert "less the state income tax on the step-2 qualifying income" not in ptet
        assert "less the tax on the electing income" not in ptet
        assert "state income/wage" not in ptet

    def test_every_state_with_a_w2_category_has_a_1099_route(self):
        """CA retains its W-2-only field; NY/NC widen their form totals.
        Every registered state must have its corresponding route in both
        the parse table and the broker-box contract, never only one."""
        parse_md = skill_text("tax-parse")
        accounts = (REPO / "docs/contributing/crypto-accounts.md").read_text(encoding="utf-8")
        computed = {c.removeprefix("state_withholding_").upper() for c in T.CATEGORY_TARGETS
                    if c.startswith("state_withholding_")}
        for code in computed:
            category = "ca_1099_withholding" if code == "CA" else f"state_withholding_{code.lower()}"
            (row,) = [line for line in parse_md.splitlines()
                      if "1099's state-tax-withheld box" in line and f"`{category}`" in line]
            assert "this run computes" in row
            assert f"`{category}` for {code}" in accounts
        assert "other_state_withholding_by_state" in parse_md and "other_state_withholding_by_state" in accounts

    def test_a_w2g_routes_as_a_1099_does(self):
        """W-2G is not a 1099; its withheld payment must be explicitly routed."""
        parse_md = skill_text("tax-parse")
        (row,) = [line for line in parse_md.splitlines() if "1099's state-tax-withheld box" in line]
        assert "W-2G" in row.split("|")[1]
        for category in ("ca_1099_withholding", "state_withholding_ny", "state_withholding_nc"):
            assert f"`{category}`" in row

    def test_a_1099_local_tax_for_nyc_or_yonkers_has_its_own_route(self):
        """IT-201 72-74 / IT-203 62-64 include retirement/gambling withholding;
        a city payment is never folded into the state line."""
        parse_md = skill_text("tax-parse")
        for category in ("city_withholding_nyc", "city_withholding_yonkers"):
            (row,) = [line for line in parse_md.splitlines()
                      if line.lstrip().startswith("| W-2") and f"`{category}`" in line]
            assert "1099/W-2G local-tax box" in row and "this run computes NY" in row

    def test_every_1099_state_amount_reaches_the_schedule_a_recipe(self):
        """State income tax withheld is deductible on Schedule A line 5a
        whichever state's return claims it."""
        recipe = (REPO / ".agents/skills/tax-compute/references/taxable-income.md").read_text(encoding="utf-8")
        line = recipe[recipe.index("- `state_local_income_taxes` ="):].split("\n- ")[0]
        assert "every 1099's state" in line and "all states" in line.split("1099")[1], line

    def test_the_schedule_a_recipe_takes_every_item_of_the_line_5a_list(self):
        """Each item of the TY2025 Schedule A instructions' line 5a list, the
        local half of each included: the recipe once took W-2 box 17, CA SDI
        and STATE payments alone, so a NYC resident's box 19 never reached an
        itemized return."""
        recipe = (REPO / ".agents/skills/tax-compute/references/taxable-income.md").read_text(encoding="utf-8")
        line = " ".join(recipe[recipe.index("- `state_local_income_taxes` ="):].split("\n- ")[0].split())
        for item in ("W-2 box 17 (all states)", "counted once from its own form",
                     "box 19 (every locality's income tax", "local tax withheld (1099-R box 17)",
                     "a W-2G's (boxes 15 and 17)", "Forms 592-B and 593",
                     "state's own disability fund", "unemployment fund (AK, CA, NJ, PA)",
                     "paid family or medical leave program", "Rev. Rul. 2025-4",
                     "State and local estimated payments", "prior-year overpayment credited",
                     "prior-year state and local balances", "never their penalties or interest",
                     "supplemental workers' compensation fund",
                     "Never to a private or voluntary plan", "employer confirms the state fund",
                     "Local Services Tax is not an income tax",
                     "deducted on Schedule C, E or F", '"Joint state and local returns"',
                     "made in good faith", "unless that income is interest", "(14a from TY2026)"):
            assert item in line, item

    # Each form's own face (W-2 2025 and 2026, 1099-R, and the 1099-DIV,
    # 1099-B and 1099-DA AA59 read): the state and local tax-withheld boxes,
    # with the boxes that say whose tax it is, and the W-2's box 14, where the
    # recipe reads the state-fund contributions. A summary that never captured
    # one has nothing for the recipe above to sum.
    _WITHHELD_BOXES = {
        "W-2": {"14", "15", "17", "19", "20"},
        "1099-R": {"14", "15", "17", "18"},
        "1099-DIV": {"14", "15", "16"},
        "1099-B": {"14", "15", "16"},
        "1099-DA": {"14", "15", "16"},
    }

    @pytest.mark.parametrize("form", sorted(_WITHHELD_BOXES))
    def test_tax_parse_captures_each_forms_withheld_boxes(self, form):
        parse_md = skill_text("tax-parse")
        listed = parse_md[parse_md.index(f"### {form} Extraction"):].splitlines()[1]
        assert self._WITHHELD_BOXES[form] <= listed_boxes(listed.split(":", 1)[1]), listed
        if form == "W-2":  # box 14's labels name the funds the recipe reads
            assert "every label, SDI, PFL and UI among them" in listed, listed

    def test_compute_names_each_one_where_a_failed_gate_sends_the_reader(self):
        """Step 12.7's exit-2 guidance says "fix the ledger"; for these the fix
        is to keep the record, so each one must be named where that is read."""
        compute = (REPO / ".agents/skills/tax-compute/SKILL.md").read_text(encoding="utf-8")
        start = compute.index("**2 (FAILED): STOP")
        guidance = " ".join(compute[start:compute.index("**1 (error):**", start)].split())
        for category in T._BLOCKING_CATEGORIES:
            assert f"`{category}`" in guidance, category
        assert "never re-file it under another category" in guidance

    def test_none_of_them_is_also_tied(self):
        """Each names an amount no result line holds, so none may sit in a
        registry that compares it with one."""
        assert not set(T._BLOCKING_CATEGORIES) & (set(T.CATEGORY_TARGETS) | T._INFORMATIONAL)
        assert "other_state_withholding" not in T.CATEGORY_TARGETS


# --------------------------------------------------------------------------
# Check D — unverifiable categories warn loudly, never silently pass
# --------------------------------------------------------------------------

def test_broker_totals_alone_are_unverifiable():
    """Section PRESENT but comparable figures unavailable (only summarized
    gains, no proceeds detail) now requires a re-read."""
    recs = _ledger(_record(doc_id="b", file="documents/1099B.pdf",
                           form_type="1099-B", payer="Broker",
                           key_boxes={"capital_proceeds": 50000.0}))
    result = {"schedule_d": {"line_16_combined": 8000.0}}
    report = T.evaluate(recs, result, ["documents/1099B.pdf"])
    assert report.failed and any("Broker sales" in t for t in report.missing_result_targets)
    assert report.unverifiable == ("capital_proceeds",)
    assert "Unverifiable" in T.render_markdown(report)


def test_broker_doc_without_schedule_d_section_fails():
    """Codex P1 round 6 (same class): ledger proceeds with NO schedule_d
    section at all = a dropped brokerage, not a detail gap."""
    recs = _ledger(_record(doc_id="b", file="documents/1099B.pdf",
                           form_type="1099-B", payer="Broker",
                           key_boxes={"capital_proceeds": 50000.0}))
    report = T.evaluate(recs, {"form_1040": {}}, ["documents/1099B.pdf"])
    assert report.failed
    assert any("capital_proceeds" in t for t in report.missing_result_targets)


def test_capital_proceeds_verifiable_when_schedule_d_detail_present():
    recs = _ledger(_record(doc_id="b", file="documents/1099B.pdf",
                           form_type="1099-B", payer="Broker",
                           key_boxes={"capital_proceeds": 50000.0}) | dict(
        source_sha256="a" * 64, broker_sales=[dict(broker_account="one", sale_id="lot", box="A",
                                                  direct=True, proceeds=50000, reported_basis=42000)]))
    result = {"schedule_d": {"part_i_short_term": {
        "line_1a_1099b_box_a": {"proceeds": 50000.0, "cost": 42000.0, "gain": 8000.0}}}}
    part = result["schedule_d"]["part_i_short_term"]
    part["line_7_net_short_term"] = 8000
    row = part["line_1a_1099b_box_a"]
    row["adjustment"] = 0
    row["sales"] = [dict(row, broker_account="one", sale_id="lot", box="A")]
    report = T.evaluate(recs, result, ["documents/1099B.pdf"])
    assert not report.failed
    assert report.unverifiable == ()


@pytest.mark.parametrize("row", [
    {"proceeds": 50000.0, "cost": 42000.0, "gain": 8000.0},
    {"proceeds": 0, "cost": 4000.0, "gain": -4000.0}])
def test_1099b_rows_need_a_ledgered_capital_proceeds_category(row):
    """A 1099-B ledgered without its proceeds leaves the sum loop nothing to
    compare, so the Box A row passed with no tie at all."""
    recs = _ledger(_record(doc_id="b", file="documents/1099B.pdf",
                           form_type="1099-B", payer="Broker",
                           key_boxes={"federal_withholding_1099": 0.0}))
    result = {"form_1040": {"line_25b_1099_withholding": 0.0},
              "schedule_d": {"part_i_short_term": {"line_1a_1099b_box_a": row}}}
    report = T.evaluate(recs, result, ["documents/1099B.pdf"])
    assert report.failed
    assert any("ledgered capital_proceeds" in t for t in report.missing_result_targets)


def test_box_c_and_f_rows_need_no_ledgered_capital_proceeds():
    recs = _ledger(_record())
    result = _result()
    result["schedule_d"] = {
        "part_i_short_term": {
            "line_1a_1099b_box_a": {"proceeds": 0, "cost": 0, "gain": 0},
            "line_1c_1099b_box_c": {"proceeds": 10000.0, "cost": 6000.0, "gain": 4000.0}},
        "part_ii_long_term": {
            "line_10_1099b_box_f": {"proceeds": 7000.0, "cost": 2000.0, "gain": 5000.0}}}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"])
    assert not report.failed, report.missing_result_targets


def test_zero_template_rows_do_not_supply_missing_long_term_detail():
    """Codex P2 round 1: the template ships zero-valued Part I rows — a
    long-term-only broker must not be compared against \\$0 short-term
    proceeds. The missing long-term sales still block filing."""
    recs = _ledger(_record(doc_id="b", file="documents/1099B.pdf",
                           form_type="1099-B", payer="Broker",
                           key_boxes={"capital_proceeds": 50000.0}))
    result = {"schedule_d": {
        "part_i_short_term": {
            "line_1a_1099b_box_a": {"proceeds": 0, "cost": 0, "gain": 0}},
        "part_ii_long_term": {"line_15_net_long_term": 8000.0}}}
    report = T.evaluate(recs, result, ["documents/1099B.pdf"])
    assert report.failed and any("Broker sales" in t for t in report.missing_result_targets)
    assert report.unverifiable == ("capital_proceeds",)


def test_crypto_box_c_f_rows_excluded_from_proceeds_tie():
    """Codex P1 round 10: /tax-parse-crypto merges crypto disposals into Box
    C/F rows (no 1099-B backs them) while its CSVs are ledgered as documented
    skips — a broker+crypto return must not fail because the result side
    carries crypto proceeds the ledger never will."""
    recs = _ledger(_record(doc_id="b", file="documents/1099B.pdf",
                           form_type="1099-B", payer="Broker",
                           key_boxes={"capital_proceeds": 50000.0}) | dict(
        source_sha256="a" * 64, broker_sales=[dict(broker_account="one", sale_id="lot", box="A",
                                                  direct=True, proceeds=50000, reported_basis=42000)]))
    result = {"schedule_d": {
        "part_i_short_term": {
            "line_1a_1099b_box_a": {"proceeds": 50000.0, "cost": 42000.0, "gain": 8000.0},
            "line_1c_1099b_box_c": {"proceeds": 10000.0, "cost": 6000.0, "gain": 4000.0}},
        "part_ii_long_term": {
            "line_15_net_long_term": 5000, "line_10_1099b_box_f": {"proceeds": 7000.0, "cost": 2000.0, "gain": 5000.0}}}}
    part = result["schedule_d"]["part_i_short_term"]
    part["line_7_net_short_term"] = 12000
    row = part["line_1a_1099b_box_a"]
    row["adjustment"] = 0
    row["sales"] = [dict(row, broker_account="one", sale_id="lot", box="A")]
    report = T.evaluate(recs, result, ["documents/1099B.pdf"])
    assert not report.failed
    check = next(c for c in report.sum_checks if c.category == "capital_proceeds")
    assert check.result_total == 50000.0 and check.ok


def test_a_taxable_amount_below_box_2a_needs_its_reason():
    """It was a warning, and 32,000 moved to a Roth IRA was filed as 0 under a valid receipt. A return can correct box 2a, and says why."""
    recs = _ledger(_record(doc_id="r", file="documents/1099R.pdf",
                           form_type="1099-R", payer="Broker", form_facts={"distribution_code": "7"},
                           key_boxes={"retirement_gross": 30000.0,
                                      "retirement_taxable": 30000.0}))
    result = {"form_1040": {"line_4a_ira_distributions": 30000.0,
                            "line_5a_pensions": 0,
                            "line_4b_taxable_ira": 12000.0,
                            "line_5b_taxable_pensions": 0}}
    report = T.evaluate(recs, result, ["documents/1099R.pdf"])
    assert report.failed
    check = next(c for c in report.sum_checks
                 if c.category == "retirement_taxable")
    assert not check.ok and "retirement_support.rows" in T.render_markdown(report)
    assert next(c for c in report.sum_checks if c.category == "retirement_gross").ok
    result["retirement_support"] = {"rows": [{"doc_id": "r", "taxable": 12000, "reason": "after_tax_money", "source_ref": "reviews/basis.md"}]}
    report = T.evaluate(recs, result, ["documents/1099R.pdf"])
    assert not report.failed and "less is taxed than Form 1099-R shows" in " ".join(report.source_disclosures)


def test_dropped_1099r_still_fails_via_gross():
    recs = _ledger(_record(doc_id="r", file="documents/1099R.pdf",
                           form_type="1099-R", payer="Broker",
                           key_boxes={"retirement_gross": 30000.0}))
    report = T.evaluate(
        recs, {"form_1040": {"line_4a_ira_distributions": 0,
                             "line_5a_pensions": 0}},
        ["documents/1099R.pdf"])
    assert report.failed


def test_negative_ss_benefits_allowed_and_advisory():
    """Codex P2 round 10: SSA-1099 box 5 goes negative when repayments exceed
    gross benefits (Pub 915) — must load and produce an advisory, not exit 1
    or a sum tie."""
    recs = _ledger(_record(doc_id="ssa", file="documents/SSA1099.pdf",
                           form_type="SSA-1099", payer="SSA",
                           key_boxes={"ss_benefits": -1200.0}))
    report = T.evaluate(recs, {"form_1040": {"line_6a_social_security": 0}},
                        ["documents/SSA1099.pdf"])
    assert not report.failed
    assert not any(c.category == "ss_benefits" for c in report.sum_checks)
    assert any("NEGATIVE" in a for a in report.advisories)
    assert "Advisory items" in T.render_markdown(report)


def test_state_refund_emits_advisory():
    """Codex P2 round 10: a 1099-G refund may be taxable (prior-year
    itemizer) — informational must not mean invisible."""
    recs,result = _refund_only_case()
    report = T.evaluate(recs, result, ["documents/1099G.pdf"])
    assert not report.failed
    assert any("state_refund_1099g" in a and "itemized" in a
               for a in report.advisories)


def test_personal_1099k_informational_with_advisory():
    """Codex P2 round 10: a personal-item 1099-K is not Schedule C income —
    it must not be forced into self_employment_gross, and its presence emits
    a classification advisory."""
    recs = _ledger(_record(doc_id="k", file="documents/1099K.pdf",
                           form_type="1099-K", payer="Venmo",
                           key_boxes={"personal_1099k": 2500.0, "form_1099k_box_1a": 2500.0}))
    report = T.evaluate(recs, {"form_1040": {}}, ["documents/1099K.pdf"])
    assert not report.failed
    assert not any(c.category == "personal_1099k" for c in report.sum_checks)
    assert any("personal_1099k" in a and "8949" in a for a in report.advisories)


def test_capital_proceeds_found_in_part_ii_detail():
    recs = _ledger(_record(doc_id="b", file="documents/1099B.pdf",
                           form_type="1099-B", payer="Broker",
                           key_boxes={"capital_proceeds": 50000.0}) | dict(
        source_sha256="a" * 64, broker_sales=[dict(broker_account="one", sale_id="lot", box="D",
                                                  direct=True, proceeds=50000, reported_basis=30000)]))
    result = {"schedule_d": {"part_ii_long_term": {
        "line_8a_1099b_box_d": {"proceeds": 50000.0, "cost": 30000.0, "gain": 20000.0}}}}
    part = result["schedule_d"]["part_ii_long_term"]
    part["line_15_net_long_term"] = 20000
    row = part["line_8a_1099b_box_d"]
    row["adjustment"] = 0
    row["sales"] = [dict(row, broker_account="one", sale_id="lot", box="D")]
    report = T.evaluate(recs, result, ["documents/1099B.pdf"])
    assert not report.failed
    assert report.unverifiable == ()


def test_capital_gain_distributions_tie_to_schedule_d_line_13():
    """Codex P2 round 1: 1099-DIV box 2a needs a category — matched passes."""
    recs = _ledger(_record(doc_id="d", file="documents/1099DIV.pdf",
                           form_type="1099-DIV", payer="Fund",
                           key_boxes={"capital_gain_distributions": 3000.0}))
    result = {"schedule_d": {"part_ii_long_term": {"line_13_cap_gain_dist": 3000.0}}}
    report = T.evaluate(recs, result, ["documents/1099DIV.pdf"])
    assert not report.failed


def test_dropped_capital_gain_distribution_fails():
    """The template ships line 13 as 0 — present — so a dropped mutual-fund
    distribution FAILS the sum check instead of hiding as unverifiable."""
    recs = _ledger(_record(doc_id="d", file="documents/1099DIV.pdf",
                           form_type="1099-DIV", payer="Fund",
                           key_boxes={"capital_gain_distributions": 3000.0}))
    result = {"schedule_d": {"part_ii_long_term": {"line_13_cap_gain_dist": 0}}}
    report = T.evaluate(recs, result, ["documents/1099DIV.pdf"])
    assert report.failed
    check = next(c for c in report.sum_checks
                 if c.category == "capital_gain_distributions")
    assert check.result_total == 0.0 and not check.ok


def test_employer_stock_adjustment_ties_when_applied():
    """J1: supplemental statement ledgers a +$50K basis correction; the
    Schedule D row carries adjustment −50000 (reduces gain) → the negated sum
    ties, gate passes. The consolidated statement also ledgers its 1099-B
    proceeds, which every Box A row needs."""
    proof = dict(doc_id="s", sha256="a" * 64, reference="1")
    sales = [
        dict(broker_account="one", sale_id="first", box="A", direct=False, proceeds=60000,
             employer_stock=True, reported_basis=0, corrected_basis=50000, basis_evidence=proof)]
    recs = _ledger(_record(doc_id="s", file="documents/supp.pdf",
                           form_type="brokerage_statement", payer="Broker",
                           key_boxes={"employer_stock_basis_adjustment": 50000.0,
                                      "capital_proceeds": 60000.0}) | dict(source_sha256="a" * 64, broker_sales=sales))
    result = {"schedule_d": {"part_i_short_term": {
        "line_1b_1099b_box_a": {"proceeds": 60000.0, "cost": 0.0,
                                "adjustment": -50000.0, "adjustment_code": "B",
                                "employer_stock": True, "gain": 10000.0}}}}
    part = result["schedule_d"]["part_i_short_term"]
    result["form_8949"] = {"part_i_short_term": [
        dict(row, employer_basis_increase=50000 if sale.get("employer_stock") else 0,
             broker_account="one", sale_id=sale["sale_id"], box=sale["box"])
        for row, sale in zip(part.values(), sales, strict=True)]}
    part["line_7_net_short_term"] = 10000
    report = T.evaluate(recs, result, ["documents/supp.pdf"])
    assert not report.failed
    check = next(c for c in report.sum_checks
                 if c.category == "employer_stock_basis_adjustment")
    assert check.result_total == 50000.0 and check.ok


def test_employer_stock_adjustment_ignores_non_employer_code_b_rows():
    """Codex P2 (PR #47): code B is NOT unique to employer stock — a non-
    employer 1099-B basis correction (also code B) on another lot must not
    corrupt the reconciliation. The scan filters on the `employer_stock`
    provenance marker, not the code. Proceeds 60,000 + 9,000 = 69,000."""
    proof = dict(doc_id="s", sha256="a" * 64, reference="1")
    sales = [
        dict(broker_account="one", sale_id="first", box="A", direct=False, proceeds=60000,
             employer_stock=True, reported_basis=0, corrected_basis=50000, basis_evidence=proof),
        dict(broker_account="one", sale_id="second", box="B", direct=False, proceeds=9000,
             reported_basis=12000, corrected_basis=13000, basis_evidence=dict(proof, reference="2"))]
    recs = _ledger(_record(doc_id="s", file="documents/supp.pdf",
                           form_type="brokerage_statement", payer="Broker",
                           key_boxes={"employer_stock_basis_adjustment": 50000.0,
                                      "capital_proceeds": 69000.0}) | dict(source_sha256="a" * 64, broker_sales=sales))
    result = {"schedule_d": {"part_i_short_term": {
        "line_1b_1099b_box_a": {"proceeds": 60000.0, "cost": 0.0,
                                "adjustment": -50000.0, "adjustment_code": "B",
                                "employer_stock": True, "gain": 10000.0},
        "line_2_1099b_box_b": {"proceeds": 9000.0, "cost": 13000.0,
                               "adjustment": 0.0, "adjustment_code": "B",
                               "employer_stock": False, "gain": -4000.0}}}}
    part = result["schedule_d"]["part_i_short_term"]
    result["form_8949"] = {"part_i_short_term": [
        dict(row, employer_basis_increase=50000 if sale.get("employer_stock") else 0,
             broker_account="one", sale_id=sale["sale_id"], box=sale["box"])
        for row, sale in zip(part.values(), sales, strict=True)]}
    part["line_7_net_short_term"] = 6000
    report = T.evaluate(recs, result, ["documents/supp.pdf"])
    assert not report.failed
    check = next(c for c in report.sum_checks
                 if c.category == "employer_stock_basis_adjustment")
    assert check.result_total == 50000.0 and check.ok


def test_employer_stock_adjustment_dropped_fails_hard_gate():
    """The double-tax scenario this category exists to kill: the supplemental
    statement parsed into the ledger but the adjustment never landed in
    result.json (row shows the unadjusted $0-basis gain) → FAIL."""
    recs = _ledger(_record(doc_id="s", file="documents/supp.pdf",
                           form_type="brokerage_statement", payer="Broker",
                           key_boxes={"employer_stock_basis_adjustment": 50000.0}))
    result = {"schedule_d": {"part_i_short_term": {
        "line_1a_1099b_box_a": {"proceeds": 60000.0, "cost": 0.0,
                                "adjustment": 0, "gain": 60000.0}}}}
    report = T.evaluate(recs, result, ["documents/supp.pdf"])
    assert report.failed
    check = next(c for c in report.sum_checks
                 if c.category == "employer_stock_basis_adjustment")
    assert check.result_total == 0.0 and not check.ok


def test_espp_purchase_info_is_informational_not_gated():
    """A Form 3922 with no sale of those shares is an informational record —
    it never fails the sum gate (feeds future-year basis)."""
    recs = _ledger(_record(doc_id="f", file="documents/3922.pdf",
                           form_type="3922", payer="Employer",
                           key_boxes={"espp_purchase_info": 1200.0}))
    result = {"schedule_d": {"part_i_short_term": {}}}
    report = T.evaluate(recs, result, ["documents/3922.pdf"])
    assert not report.failed
    assert not any(c.category == "espp_purchase_info" for c in report.sum_checks)


def test_self_employment_gross_is_at_least_check():
    """Codex P2 round 3: Schedule C gross receipts may legitimately EXCEED the
    1099 totals (cash income) — only ledger > result fails."""
    recs = _ledger(_record(doc_id="nec", file="documents/1099NEC.pdf",
                           form_type="1099-NEC", payer="Client",
                           key_boxes={"self_employment_gross": 30000.0}))
    more_on_return = T.evaluate(
        recs, {"schedule_c": {"line_1_gross_receipts": 35000.0}},
        ["documents/1099NEC.pdf"])
    assert not more_on_return.failed
    under_reported = T.evaluate(
        recs, {"schedule_c": {"line_1_gross_receipts": 20000.0}},
        ["documents/1099NEC.pdf"])
    assert under_reported.failed


def test_1099_nec_without_schedule_c_section_fails():
    """Codex P1 round 6: a 1099-NEC with NO schedule_c section means the form
    (and its SE tax) was never computed — that must FAIL the gate, not warn."""
    recs = _ledger(_record(doc_id="nec", file="documents/1099NEC.pdf",
                           form_type="1099-NEC", payer="Client",
                           key_boxes={"self_employment_gross": 30000.0}))
    report = T.evaluate(recs, {"form_1040": {}}, ["documents/1099NEC.pdf"])
    assert report.failed
    assert any("self_employment_gross" in t and "schedule_c" in t
               for t in report.missing_result_targets)
    assert "NO result section" in T.render_markdown(report)


def test_hsa_distributions_tie_to_8889():
    recs = _ledger(_record(doc_id="sa", file="documents/1099SA.pdf",
                           form_type="1099-SA", payer="HSA Bank",
                           key_boxes={"hsa_distributions": 2000.0}))
    report = T.evaluate(
        recs, {"form_8889_hsa": {"line_14a_distributions": 2000.0}},
        ["documents/1099SA.pdf"])
    assert not report.failed


def test_state_refund_is_informational():
    """1099-G refunds are taxable only if the prior year itemized — sum-tying
    them against the aggregate Schedule 1 line 8 would false-fail; the
    category exists for coverage, not sums."""
    recs,result = _refund_only_case()
    report = T.evaluate(recs, result, ["documents/1099G.pdf"])
    assert not report.failed
    assert not any(c.category == "state_refund_1099g" for c in report.sum_checks)
    assert "state_refund_1099g" not in report.unverifiable


def test_ss_benefits_tie_to_line_6a_social_security():
    """Codex P2 round 2: the mapping must use the schema's real field name
    (line_6a_social_security) — a guessed name demotes a dropped SSA-1099
    from hard failure to unverifiable warning."""
    recs = _ledger(_record(doc_id="ssa", file="documents/SSA1099.pdf",
                           form_type="SSA-1099", payer="SSA",
                           key_boxes={"ss_benefits": 24000.0}))
    ok = T.evaluate(recs, {"form_1040": {"line_6a_social_security": 24000.0}},
                    ["documents/SSA1099.pdf"])
    assert not ok.failed and ok.unverifiable == ()
    dropped = T.evaluate(recs, {"form_1040": {"line_6a_social_security": 0}},
                         ["documents/SSA1099.pdf"])
    assert dropped.failed


def test_category_targets_fields_exist_in_result_template():
    """Every mapped field must exist in result_template.json — drift between
    the registry and the schema silently turns Check C failures into Check D
    warnings (the exact bug Codex caught on ss_benefits)."""
    template = json.loads(
        (REPO / "agents/templates/result_template.json").read_text())
    for cat, (section_name, fields) in T.CATEGORY_TARGETS.items():
        if cat in ("capital_proceeds", "employer_stock_basis_adjustment"):
            continue  # detail-row scan (_proceeds_total / _adjustments_total),
            #            not fixed field names
        section = template.get(section_name)
        assert isinstance(section, dict), f"{cat}: no {section_name} in template"
        for field in fields:
            node = section
            for seg in field.split("."):
                assert isinstance(node, dict) and seg in node, (
                    f"{cat}: {section_name}.{field} not in result_template")
                node = node[seg]


# --------------------------------------------------------------------------
# renderer + CLI
# --------------------------------------------------------------------------

def test_render_failure_verdict():
    recs = _ledger(_record())
    report = T.evaluate(recs, _result(wages=50000.0), ["documents/W2_Acme.pdf"])
    md = T.render_markdown(report)
    assert "FAILED" in md and "MISMATCH" in md


def _write_w2(path):
    """A document that prints what `_record()` holds: the gate looks for each amount in it."""
    from evals.fixture import _document
    _document(path, "Form W-2", [(category, f"{amount:,.2f}") for category, amount in _record()["key_boxes"].items()])


def _build_workspace(tmp_path, wages_in_result):
    (tmp_path / "documents").mkdir()
    _write_w2(tmp_path / "documents" / "W2_Acme.pdf")
    (tmp_path / "parse_ledger.json").write_text(json.dumps(
        {"records": [_record()]}))
    (tmp_path / "result.json").write_text(json.dumps(
        _result(wages=wages_in_result)))


def _run_cli(workspace, *extra):
    return subprocess.run(
        [sys.executable, str(REPO / "agents/lib/tie_out.py"),
         "--workspace", str(workspace), *extra],
        capture_output=True, text=True)


def test_cli_exit_zero_and_writes_report(tmp_path):
    _build_workspace(tmp_path, wages_in_result=100000.0)
    res = _run_cli(tmp_path)
    assert res.returncode == 0
    assert "Tied out" in res.stdout
    assert (tmp_path / "summaries" / "_tie_out.md").exists()


def test_cli_exit_two_on_mismatch(tmp_path):
    _build_workspace(tmp_path, wages_in_result=50000.0)
    res = _run_cli(tmp_path)
    assert res.returncode == 2
    assert "FAILED" in res.stdout


def test_cli_json_output(tmp_path):
    _build_workspace(tmp_path, wages_in_result=100000.0)
    res = _run_cli(tmp_path, "--json")
    assert res.returncode == 0
    data = json.loads(res.stdout)
    assert data["failed"] is False
    assert data["records"] == 1


def test_cli_missing_ledger_errors(tmp_path):
    (tmp_path / "result.json").write_text("{}")
    res = _run_cli(tmp_path)
    assert res.returncode == 1
    assert "parse_ledger.json not found" in res.stderr


def test_cli_malformed_ledger_errors(tmp_path):
    (tmp_path / "parse_ledger.json").write_text("{oops")
    (tmp_path / "result.json").write_text("{}")
    res = _run_cli(tmp_path)
    assert res.returncode == 1
    assert "malformed" in res.stderr


def test_bad_tolerance_rejected():
    with pytest.raises(T.TieOutError, match="tolerance"):
        T.evaluate([], {}, [], tolerance=float("nan"))


def test_iso_bargain_category_registered():
    """D9 review follow-up: Form 3921 bargain elements tie to the
    form_6251.iso_bargain_element input echo — a dropped 3921 must fail
    the gate, not stay invisible as a user assertion."""
    from agents.lib.tie_out import CATEGORY_TARGETS
    assert CATEGORY_TARGETS["iso_bargain"] == (
        "form_6251", ["iso_bargain_element"])


def test_every_category_documented_in_tax_parse_skill():
    """E5-review P1 enforcement: the tie-out only checks categories the
    ledger EMITS, and parse subagents learn categories from tax-parse.md's
    step-6.5 table — a category registered in CATEGORY_TARGETS but absent
    from the skill doc is dead protection (the gate passes vacuously).
    Mirrors the capabilities interview-asks-it grep test."""
    from agents.lib.tie_out import _ALL_CATEGORIES
    skill = skill_text("tax-parse")
    for cat in sorted(_ALL_CATEGORIES):
        assert f"`{cat}`" in skill, (
            f"tie-out category {cat!r} is registered but never documented "
            f"in .agents/skills/tax-parse/SKILL.md — parse subagents can't emit "
            f"it, so the tie never fires (register both halves or neither)")


# --------------------------------------------------------------------------
# PFIC §1291 completeness gate (machine-checked fail-closed)
# --------------------------------------------------------------------------

def test_pfic_incomplete_all_complete_false_fails():
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {"all_complete": False,
                                "funds": [{"complete": False}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"])
    assert report.failed
    assert report.pfic_incomplete


def test_pfic_incomplete_fund_level_false_fails():
    # all_complete missing/true but a per-fund complete=False still fails.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {"all_complete": True,
                                "funds": [{"complete": True}, {"complete": False}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"])
    assert report.failed
    assert report.pfic_incomplete


def test_pfic_all_complete_true_passes():
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {"all_complete": True,
                                "funds": [{"complete": True, "total_1291_addon": 0,
                                           "ordinary_income_current": 0, "nonexcess_ordinary": 0}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"])
    assert not report.pfic_incomplete
    assert not report.failed


def test_no_pfic_block_does_not_fail():
    # A return with no PFIC event is unaffected (backward compatible).
    recs = _ledger(_record())
    report = T.evaluate(recs, _result(), ["documents/W2_Acme.pdf"])
    assert not report.pfic_incomplete


def test_template_scaffold_empty_funds_does_not_fail():
    # Codex P1: result_template.json ships form_8621_pfic with all_complete:false
    # and funds:[] on EVERY return — the empty scaffold must NOT fail the gate.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {"all_complete": False, "funds": []}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"])
    assert not report.pfic_incomplete
    assert not report.failed


def test_acknowledged_pfic_event_with_no_fund_fails():
    # Codex P1: a PFIC taxable event acknowledged in the profile but with NO
    # computed fund (empty scaffold) must FAIL — the §1291 computation was skipped.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {"all_complete": False, "funds": []}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True)
    assert report.failed and report.pfic_incomplete


def test_acknowledged_pfic_event_absent_block_fails():
    # Even if the block was removed entirely, an acknowledged event with no
    # computation must fail closed.
    recs = _ledger(_record())
    report = T.evaluate(recs, _result(), ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True)
    assert report.failed and report.pfic_incomplete


def test_acknowledged_pfic_event_with_complete_fund_passes():
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {"all_complete": True, "funds": [
        {"complete": True, "total_1291_addon": 0, "ordinary_income_current": 0, "nonexcess_ordinary": 0}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, any_taxable_pfic_recorded=True)
    assert not report.pfic_incomplete and not report.failed


def test_acknowledged_pfic_event_fabricated_fund_no_holding_fails():
    # Codex round 11 P1: a complete funds[] entry with NO recorded taxable holding
    # must NOT pass — the attested holding facts are missing.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {"all_complete": True,
                                "funds": [{"complete": True, "fund_id": "A"}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, any_taxable_pfic_recorded=False)
    assert report.failed and report.pfic_incomplete


def test_pfic_per_fund_coverage_one_fund_missing_fails():
    # Codex round 9/10 P1: TWO taxable no-election funds (A, B) but only A computed —
    # identity matching by fund_id must catch the silently-omitted B.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {"all_complete": True,
                                "funds": [{"complete": True, "fund_id": "A"}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A", "B"},
                        any_taxable_pfic_recorded=True)
    assert report.failed and report.pfic_incomplete


def test_pfic_per_fund_coverage_all_present_passes():
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 0},
                  {"complete": True, "fund_id": "B", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 0}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A", "B"},
                        any_taxable_pfic_recorded=True)
    assert not report.pfic_incomplete and not report.failed


def test_pfic_duplicate_fund_id_does_not_cover_missing():
    # Codex round 10 P1: two COMPLETE entries for the SAME fund A must NOT satisfy
    # coverage of a second taxable fund B.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A"}, {"complete": True, "fund_id": "A"}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A", "B"},
                        any_taxable_pfic_recorded=True)
    assert report.failed and any("B" in m for m in report.pfic_incomplete)


def test_pfic_generic_entry_without_id_fails_coverage():
    # Codex round 10 P1: a generic {complete: true} entry with no fund_id cannot
    # cover an expected taxable fund.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {"all_complete": True, "funds": [{"complete": True}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"},
                        any_taxable_pfic_recorded=True)
    assert report.failed and report.pfic_incomplete


def test_pfic_elected_only_event_passes_without_computed_fund():
    # Codex round 10 P1: has_pfic_taxable_event set solely for an elected (QEF/MTM)
    # fund — hand-prepared, no §1291 result. Recorded but no expected no-election
    # id → must NOT fail (no fictitious result required).
    recs = _ledger(_record())
    report = T.evaluate(recs, _result(), ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids=set(),
                        any_taxable_pfic_recorded=True)
    assert not report.pfic_incomplete and not report.failed


def test_pfic_line24_addon_not_reconciled_fails():
    # Codex round 10 P1 / round 23: a nonzero total_1291_addon that never reached
    # TOTAL TAX (line 24) must fail — all_complete alone does not prove the charge
    # was filed. The add-on belongs on line 24 (after credits), not line 16.
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_16_tax"] = 20000.0
    result["form_1040"]["line_24_total_tax"] = 20000.0  # add-on never added
    result["form_8621_pfic"] = {
        "all_complete": True, "funds": [{"complete": True, "fund_id": "A",
            "total_1291_addon": 5000.0, "ordinary_income_current": 0,
            "nonexcess_ordinary": 0}],
        "total_1291_addon": 5000.0, "line_16_regular_tax": 20000.0,
        "line_24_regular_total_tax": 20000.0, "line_24_addon": 0,
        "line_24_with_addon": 20000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert report.failed and any("line 24" in m for m in report.pfic_incomplete)


def test_pfic_line24_addon_reconciled_passes():
    # Codex round 23: line 16 stays regular tax; the add-on lands in total tax.
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_16_tax"] = 20000.0  # regular tax only — NO add-on
    result["form_1040"]["line_24_total_tax"] = 22000.0  # reg total 17000 + add-on 5000
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": 5000.0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 0}],
        "total_1291_addon": 5000.0, "line_16_regular_tax": 20000.0,
        "line_24_regular_total_tax": 17000.0, "line_24_addon": 5000.0,
        "line_24_with_addon": 22000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert not report.pfic_incomplete and not report.failed


def test_pfic_addon_on_line16_fails_credits_would_erode():
    # Codex round 23 P1: folding the add-on into line 16 (so credits reduce it)
    # must FAIL — line 16 must equal line_16_regular_tax with NO add-on.
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_16_tax"] = 25000.0  # WRONG: regular 20000 + add-on 5000
    result["form_1040"]["line_24_total_tax"] = 25000.0
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": 5000.0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 0}],
        "total_1291_addon": 5000.0, "line_16_regular_tax": 20000.0,
        "line_24_regular_total_tax": 25000.0, "line_24_addon": 5000.0,
        "line_24_with_addon": 25000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert report.failed and any("line 24" in m for m in report.pfic_incomplete)


def test_pfic_line24_self_consistent_but_arithmetically_wrong_fails():
    # Codex round 11 P1: line_24_addon=5000 and line_24_with_addon=17000==line_24_tax
    # AGREE with each other, but the true total should be 22000 (reg 17000 + 5000).
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_16_tax"] = 20000.0
    result["form_1040"]["line_24_total_tax"] = 17000.0  # add-on never actually applied
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": 5000.0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 0}],
        "total_1291_addon": 5000.0, "line_16_regular_tax": 20000.0,
        "line_24_regular_total_tax": 17000.0, "line_24_addon": 5000.0,
        "line_24_with_addon": 17000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert report.failed and any("line 24" in m for m in report.pfic_incomplete)


def test_pfic_aggregate_addon_must_equal_fund_sum():
    # total_1291_addon must equal the SUM of the per-fund add-ons.
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_16_tax"] = 20000.0
    result["form_1040"]["line_24_total_tax"] = 22000.0
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": 3000.0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 0}],  # != 5000
        "total_1291_addon": 5000.0, "line_16_regular_tax": 20000.0,
        "line_24_regular_total_tax": 17000.0, "line_24_addon": 5000.0,
        "line_24_with_addon": 22000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert report.failed and any("line 24" in m for m in report.pfic_incomplete)


def test_pfic_flag_holding_contradiction_fails():
    # Codex round 12 P1: a taxable fund recorded but flag says no event — a stale
    # flag must not bypass Form 8621. Fail closed on the mismatch.
    recs = _ledger(_record())
    report = T.evaluate(recs, _result(), ["documents/W2_Acme.pdf"],
                        pfic_event_expected=False, any_taxable_pfic_recorded=True)
    assert report.failed and any("contradiction" in m for m in report.pfic_incomplete)


def test_pfic_negative_addon_fails():
    # Codex round 12 P1: a negative add-on skips the `> 0` reconciliation — must
    # be rejected outright (deferred tax / interest can never be negative).
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": -500.0}],
        "total_1291_addon": -500.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert report.failed and any("NEGATIVE" in m for m in report.pfic_incomplete)


def test_pfic_ordinary_income_not_in_line15_fails():
    # Codex round 12 P1: current-year ordinary income computed but never folded
    # into taxable income (line_15_pfic_ordinary_income absent) must fail.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "ordinary_income_current": 10000.0, "nonexcess_ordinary": 0}],
        "total_ordinary_income_current": 10000.0}  # not reconciled into line 15
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert report.failed and any("taxable income" in m for m in report.pfic_incomplete)


def test_pfic_ordinary_income_reconciled_passes():
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_15_taxable_income"] = 90000.0  # 80000 regular + 10000
    result["form_1040"]["line_9_total_income"] = 100000.0    # +10000 into gross income
    result["form_1040"]["line_11_agi"] = 100000.0            # +10000 into AGI
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "ordinary_income_current": 10000.0,
                   "total_1291_addon": 0, "nonexcess_ordinary": 0}],
        "total_ordinary_income_current": 10000.0, "total_nonexcess_ordinary": 0,
        "line_9_regular_total_income": 90000.0, "line_11_regular_agi": 90000.0,
        "line_15_regular_taxable_income": 80000.0,
        "line_15_pfic_ordinary_income": 10000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert not report.pfic_incomplete and not report.failed


def test_pfic_ordinary_income_line15_unchanged_fails():
    # Codex round 15 P1: the self-reported fields agree, but line 15 was left at
    # the pre-PFIC value (regular + ordinary != filed line 15) — must FAIL.
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_15_taxable_income"] = 80000.0  # NOT increased by 10000
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "ordinary_income_current": 10000.0,
                   "total_1291_addon": 0}],
        "total_ordinary_income_current": 10000.0,
        "line_15_regular_taxable_income": 80000.0,
        "line_15_pfic_ordinary_income": 10000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert report.failed and any("taxable income" in m for m in report.pfic_incomplete)


def test_expected_pfic_fund_ids():
    # Distribution OR disposition on a no-election fund yields its fund_id; a
    # no-id taxable fund yields an unmatchable placeholder; elected counts as
    # recorded but not expected; buy-and-hold/non-fund/junk excluded.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "received_distribution": True, "fund_id": "A"},
        {"kind": "fund", "pfic_election": "none", "disposed": True},  # no fund_id → placeholder
        {"kind": "fund", "pfic_election": "none"},                    # buy-and-hold
        {"kind": "fund", "pfic_election": "qef", "disposed": True, "fund_id": "Q"},  # elected
        {"kind": "bond", "disposed": True},                          # not a fund
        "junk",
    ]}}
    ids, any_taxable, invalid = T._expected_pfic_fund_ids(profile)
    assert "A" in ids and any(i.startswith("__unlabeled_") for i in ids) and len(ids) == 2
    assert any_taxable is True and invalid == []


def test_expected_pfic_fund_ids_unknown_election():
    # Codex round 15 P1: an unrecognized election value is neither computed nor
    # treated as valid QEF/MTM — it lands in invalid_elections.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "unknown", "disposed": True, "fund_id": "X"},
    ]}}
    ids, any_taxable, invalid = T._expected_pfic_fund_ids(profile)
    assert ids == set() and any_taxable is True and len(invalid) == 1 and "X" in invalid[0]


def test_pfic_invalid_election_fails_gate():
    recs = _ledger(_record())
    report = T.evaluate(recs, _result(), ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, any_taxable_pfic_recorded=True,
                        invalid_pfic_elections=["X: pfic_election='unknown'"])
    assert report.failed and any("unrecognized" in m for m in report.pfic_incomplete)


def test_expected_pfic_fund_ids_missing_detail():
    assert T._expected_pfic_fund_ids({}) == (set(), False, [])
    assert T._expected_pfic_fund_ids({"foreign_holdings_detail": {}}) == (set(), False, [])
    assert T._expected_pfic_fund_ids({"foreign_holdings_detail": {"holdings": "x"}}) == (set(), False, [])


def test_us_domiciled_fund_not_a_pfic_event():
    # Codex round 13 P1: a US-domiciled fund at a foreign broker is NOT a PFIC —
    # its distribution/sale must not be a §1291 event (would wrongly block a valid
    # return). An absent/foreign domicile stays a PFIC event (fail-closed).
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "fund_domicile": "US", "pfic_election": "none",
         "received_distribution": True, "fund_id": "USFUND"},
        {"kind": "fund", "fund_domicile": "IE", "pfic_election": "none",
         "received_distribution": True, "fund_id": "IEFUND"},
        {"kind": "fund", "received_distribution": True, "fund_id": "UNKNOWN"},  # no domicile
    ]}}
    ids, any_taxable, invalid = T._expected_pfic_fund_ids(profile)
    assert ids == {"IEFUND", "UNKNOWN"}  # US excluded; unknown treated as foreign
    assert any_taxable is True and invalid == []


def test_pfic_per_fund_negative_masked_by_positive_fails():
    # Codex round 13 P1: a -500 add-on in one fund masked by +1000 in another has a
    # positive aggregate but is still malformed — per-fund check must catch it.
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_16_tax"] = 20500.0
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": -500.0},
                  {"complete": True, "fund_id": "B", "total_1291_addon": 1000.0}],
        "total_1291_addon": 500.0, "line_16_regular_tax": 20000.0,
        "line_24_addon": 500.0, "line_24_with_addon": 20500.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A", "B"}, any_taxable_pfic_recorded=True)
    assert report.failed and any("NEGATIVE" in m for m in report.pfic_incomplete)


def test_pfic_nan_value_treated_as_absent():
    # Codex round 13 P1: json NaN must not slip through the reconciliation guards.
    import math as _math
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": _math.nan}],
        "total_1291_addon": _math.nan}
    report = T.evaluate(_ledger(_record()), result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    # The NaN add-on is caught by the per-fund non-finite check.
    assert report.failed and any("non-finite" in m for m in report.pfic_incomplete)


def test_get_num_rejects_nan():
    assert T._get_num({"x": float("nan")}, "x") is None
    assert T._get_num({"x": float("inf")}, "x") is None
    assert T._get_num({"x": 5.0}, "x") == 5.0


def test_pfic_positive_per_fund_addon_with_zero_aggregate_fails():
    # Codex round 14 P1: a positive per-fund add-on but the aggregate left at the
    # template default 0 must NOT skip reconciliation (line 16 unchanged).
    recs = _ledger(_record())
    result = _result()  # line_16_tax default (unchanged)
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": 5000.0}],
        "total_1291_addon": 0}  # aggregate never updated
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert report.failed and any("line 16" in m for m in report.pfic_incomplete)


def test_pfic_positive_per_fund_ordinary_with_zero_aggregate_fails():
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "ordinary_income_current": 10000.0, "nonexcess_ordinary": 0}],
        "total_ordinary_income_current": 0}  # aggregate never updated
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert report.failed and any("taxable income" in m for m in report.pfic_incomplete)


def test_pfic_nonfinite_aggregate_with_finite_funds_fails():
    # Codex round 14 P1: NaN aggregate (→ _get_num None) while per-fund is finite
    # must be caught as malformed, not silently skip reconciliation.
    import math as _math
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_16_tax"] = 25000.0
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": 5000.0}],
        "total_1291_addon": _math.nan, "line_16_regular_tax": 20000.0,
        "line_24_addon": 5000.0, "line_24_with_addon": 25000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert report.failed and any("non-finite" in m for m in report.pfic_incomplete)


def test_pfic_complete_fund_missing_amount_fields_fails():
    # Codex round 15 P1: a complete no-election fund with only a fund_id (no
    # amount fields) lets _fund_sum read the missing amounts as 0, skipping
    # reconciliation for a real distribution/gain. Require the fields present.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True, "funds": [{"complete": True, "fund_id": "A"}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert report.failed and any("missing a finite amount field" in m
                                 for m in report.pfic_incomplete)


def test_pfic_complete_fund_zero_amounts_ok():
    # $0 is a valid amount (a genuine zero-tax loss disposition) as long as the
    # fields are PRESENT.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 0}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert not report.pfic_incomplete and not report.failed


def test_expected_pfic_fund_ids_duplicate_ids_unmatchable():
    # Codex round 16 P1: two distinct taxable no-election funds sharing a fund_id
    # must NOT collapse — the duplicate gets an unmatchable placeholder so coverage
    # fails until distinct ids are assigned.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "disposed": True, "fund_id": "DUP"},
        {"kind": "fund", "pfic_election": "none", "received_distribution": True, "fund_id": "DUP"},
    ]}}
    ids, any_taxable, invalid = T._expected_pfic_fund_ids(profile)
    assert "DUP" in ids
    assert any(i.startswith("__duplicate_fund_id:DUP") for i in ids)
    assert len(ids) == 2  # one real + one unmatchable duplicate


def test_pfic_duplicate_holding_fund_id_fails_coverage():
    # A single computed result for the shared id must NOT satisfy both funds.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "DUP", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 0}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"DUP", "__duplicate_fund_id:DUP#1"},
                        any_taxable_pfic_recorded=True)
    assert report.failed and any("DUP" in m for m in report.pfic_incomplete)


def test_pfic_nonexcess_ordinary_omitted_from_line15_fails():
    # Codex round 17 P1: a below-threshold distribution has $0 excess (0 add-on,
    # 0 ordinary_income_current) but a positive nonexcess_ordinary that must reach
    # line 15. If line 15 was not increased by it, the gate must FAIL.
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_15_taxable_income"] = 80000.0  # NOT increased by 2000
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 2000.0}],
        "total_ordinary_income_current": 0, "total_nonexcess_ordinary": 2000.0,
        "line_15_regular_taxable_income": 80000.0,
        "line_15_pfic_ordinary_income": 2000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert report.failed and any("line 15" in m for m in report.pfic_incomplete)


def test_pfic_nonexcess_ordinary_reconciled_passes():
    # Below-threshold distribution correctly folded into line 15.
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_15_taxable_income"] = 82000.0  # 80000 + 2000 nonexcess
    result["form_1040"]["line_9_total_income"] = 92000.0
    result["form_1040"]["line_11_agi"] = 92000.0
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 2000.0}],
        "total_ordinary_income_current": 0, "total_nonexcess_ordinary": 2000.0,
        "line_9_regular_total_income": 90000.0, "line_11_regular_agi": 90000.0,
        "line_15_regular_taxable_income": 80000.0,
        "line_15_pfic_ordinary_income": 2000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True,
                        expected_pfic_fund_ids={"A"}, any_taxable_pfic_recorded=True)
    assert not report.pfic_incomplete and not report.failed


def test_pfic_positive_event_ids():
    # Codex round 20: a positive current-year distribution or a positive gain →
    # the fund must produce a nonzero result. A loss disposition / $0 distribution
    # does not.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "received_distribution": True,
         "fund_id": "DIST", "distributions_by_year": {"2024": 3000}},
        {"kind": "fund", "pfic_election": "none", "disposed": True,
         "fund_id": "GAIN", "disposition_gain_usd": 5000},
        {"kind": "fund", "pfic_election": "none", "disposed": True,
         "fund_id": "LOSS", "disposition_gain_usd": -2000},
        {"kind": "fund", "pfic_election": "none", "received_distribution": True,
         "fund_id": "ZERO", "distributions_by_year": {"2024": 0}},
    ]}}
    ids, missing, disp = T._pfic_positive_event_ids(profile, 2024)
    assert ids == {"DIST", "GAIN"} and missing == set()
    # Only the DISPOSITION gain is disposition-positive.
    assert disp == {"GAIN"}


def test_pfic_missing_event_amount_ids():
    # Codex round 21: a disposition with no gain amount, or a distribution with no
    # current-year amount, has unknown magnitude → flagged missing.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "disposed": True, "fund_id": "NOGAIN"},
        {"kind": "fund", "pfic_election": "none", "received_distribution": True,
         "fund_id": "NODIST"},  # no distributions_by_year
    ]}}
    ids, missing, disp = T._pfic_positive_event_ids(profile, 2024)
    assert ids == set() and missing == {"NOGAIN", "NODIST"}
    assert disp == set()


def test_pfic_missing_amount_fails_gate():
    recs = _ledger(_record())
    report = T.evaluate(recs, _result(), ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, any_taxable_pfic_recorded=True,
                        pfic_missing_amount_ids={"NOGAIN"})
    assert report.failed and any("finite amount" in m for m in report.pfic_incomplete)


def test_pfic_broker_reported_distribution_all_zero_fails():
    # Codex round 27: the unverifiable `distribution_in_parsed_docs` exemption is
    # RETIRED — a below-threshold broker-reported distribution must record its
    # nonexcess amount in nonexcess_ordinary (so it flows through the income
    # reconciliation + the parse-ledger tie-out). An all-zero fund for a positive
    # attested distribution now FAILS, even with the (obsolete) flag set.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "DIST", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 0,
                   "distribution_in_parsed_docs": True}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, expected_pfic_fund_ids={"DIST"},
                        any_taxable_pfic_recorded=True,
                        pfic_positive_event_ids={"DIST"})
    assert report.failed and any("ALL-ZERO" in m for m in report.pfic_incomplete)


def test_pfic_below_threshold_records_nonexcess_ordinary_ok():
    # The correct handling: a below-threshold broker-reported distribution records
    # its full nonexcess amount in nonexcess_ordinary (> 0), so the fund is not
    # all-zero and the income reconciles through lines 9/11/15.
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_15_taxable_income"] = 81000.0
    result["form_1040"]["line_9_total_income"] = 91000.0
    result["form_1040"]["line_11_agi"] = 91000.0
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "OK", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 1000}],
        "total_ordinary_income_current": 0, "total_nonexcess_ordinary": 1000,
        "line_15_pfic_ordinary_income": 1000,
        "line_9_regular_total_income": 90000.0, "line_11_regular_agi": 90000.0,
        "line_15_regular_taxable_income": 80000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, expected_pfic_fund_ids={"OK"},
                        any_taxable_pfic_recorded=True,
                        pfic_positive_event_ids={"OK"})
    assert not report.pfic_incomplete and not report.failed


def test_pfic_disposition_positive_detected():
    # Codex round 25/26: a fund with a positive disposition gain (with OR without a
    # same-year distribution) is a disposition-positive fund.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "BOTH",
         "preceding_holding_years": 3,
         "received_distribution": True,
         "distributions_by_year": {"2021": 2000, "2022": 2000, "2023": 2000,
                                   "2024": 1000},  # below threshold
         "disposed": True, "disposition_gain_usd": 5000},
        {"kind": "fund", "pfic_election": "none", "fund_id": "PURE",
         "disposed": True, "disposition_gain_usd": 3000},  # pure disposition
        {"kind": "fund", "pfic_election": "none", "fund_id": "LOSS",
         "disposed": True, "disposition_gain_usd": -1000},  # loss → not included
    ]}}
    ids, missing, disp = T._pfic_positive_event_ids(profile, 2024)
    assert disp == {"BOTH", "PURE"} and {"BOTH", "PURE"} <= ids


def test_pfic_pure_disposition_missing_disposition_ordinary_fails():
    # Codex round 26 P1: a fund SOLD AT A GAIN with no same-year distribution passes
    # the all-zero check on a stray nonexcess_ordinary=$10 even though the gain's
    # §1291 was never computed (ordinary_income_current/add-on = 0). Requiring a
    # positive disposition_ordinary_income for EVERY sale-at-gain fund catches it.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "PURE", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 10}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, expected_pfic_fund_ids={"PURE"},
                        any_taxable_pfic_recorded=True,
                        pfic_positive_event_ids={"PURE"},
                        pfic_disposition_positive_ids={"PURE"})
    assert report.failed and any("disposition_ordinary_income" in m
                                 for m in report.pfic_incomplete)


def test_pfic_dual_event_missing_disposition_ordinary_fails():
    # Codex round 25 P1: a dual-event fund whose aggregate result is nonzero (from a
    # small nonexcess distribution) but carries NO positive disposition_ordinary_
    # income must FAIL — the sale's §1291 may have been dropped behind the
    # distribution.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "BOTH", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 100}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, expected_pfic_fund_ids={"BOTH"},
                        any_taxable_pfic_recorded=True,
                        pfic_positive_event_ids={"BOTH"},
                        pfic_disposition_positive_ids={"BOTH"})
    assert report.failed and any("disposition_ordinary_income" in m
                                 for m in report.pfic_incomplete)


def test_pfic_dual_event_with_disposition_ordinary_passes():
    # A dual-event fund that records the sale leg's disposition_ordinary_income > 0
    # proves the disposition was run through §1291 → passes.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "BOTH", "total_1291_addon": 200,
                   "ordinary_income_current": 5100, "nonexcess_ordinary": 100,
                   "disposition_ordinary_income": 5000}]}
    result["form_1040"]["line_15_taxable_income"] = 85200.0
    result["form_1040"]["line_9_total_income"] = 95200.0
    result["form_1040"]["line_11_agi"] = 95200.0
    result["form_1040"]["line_16_tax"] = 20000.0
    result["form_1040"]["line_24_total_tax"] = 20200.0
    result["form_8621_pfic"].update({
        "total_ordinary_income_current": 5100, "total_nonexcess_ordinary": 100,
        "line_15_pfic_ordinary_income": 5200,
        "line_9_regular_total_income": 90000.0, "line_11_regular_agi": 90000.0,
        "line_15_regular_taxable_income": 80000.0,
        "total_1291_addon": 200, "line_16_regular_tax": 20000.0,
        "line_24_regular_total_tax": 20000.0, "line_24_addon": 200,
        "line_24_with_addon": 20200.0})
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, expected_pfic_fund_ids={"BOTH"},
                        any_taxable_pfic_recorded=True,
                        pfic_positive_event_ids={"BOTH"},
                        pfic_disposition_positive_ids={"BOTH"})
    assert not report.pfic_incomplete and not report.failed


def test_pfic_holding_year_checks_derives_from_dates():
    # Codex round 28: the asserted preceding_holding_years must not be shorter than
    # the acquisition date implies. Acquired 2020, event 2025 → derived 5 prior years;
    # asserting 1 is a mismatch. A DISPOSITION gain held ≥ 1 prior year and a
    # DISTRIBUTION held ≥ 1 prior year are flagged multi-year.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "UNDER",
         "acquisition_date": "2020-03-01", "preceding_holding_years": 1,
         "received_distribution": True, "distributions_by_year": {"2025": 10000}},
        {"kind": "fund", "pfic_election": "none", "fund_id": "SALE",
         "acquisition_date": "2021-01-01", "preceding_holding_years": 4,
         "disposed": True, "disposition_gain_usd": 50000},
        {"kind": "fund", "pfic_election": "none", "fund_id": "FIRSTYR",
         "acquisition_date": "2025-06-01", "preceding_holding_years": 0,
         "disposed": True, "disposition_gain_usd": 3000},  # same-year → not multi-year
    ]}}
    mismatch, multi_disp, multi_dist = T._pfic_holding_year_checks(profile, 2025)
    assert mismatch == {"UNDER"}          # asserted 1 < derived 5
    assert multi_disp == {"SALE"}         # FIRSTYR acquired same year → excluded
    assert multi_dist == {"UNDER"}


def test_pfic_holding_mismatch_fails_gate():
    recs = _ledger(_record())
    report = T.evaluate(recs, _result(), ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, any_taxable_pfic_recorded=True,
                        pfic_holding_mismatch_ids={"UNDER"})
    assert report.failed and any("SHORTER" in m for m in report.pfic_incomplete)


def test_pfic_multiyear_disposition_no_addon_fails():
    # Codex round 28: a multi-year sale-at-gain must produce a prior-year deferred-tax
    # add-on — a $1 disposition_ordinary_income with a $0 add-on is not a complete
    # multi-year §1291 computation.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "SALE", "total_1291_addon": 0,
                   "ordinary_income_current": 1, "nonexcess_ordinary": 0,
                   "disposition_ordinary_income": 1}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, expected_pfic_fund_ids={"SALE"},
                        any_taxable_pfic_recorded=True,
                        pfic_positive_event_ids={"SALE"},
                        pfic_disposition_positive_ids={"SALE"},
                        pfic_multiyear_disposition_ids={"SALE"})
    assert report.failed and any("PRIOR tax year" in m for m in report.pfic_incomplete)


def test_pfic_reclassified_dividend_ties_ledger():
    # Codex round 22: removing the PFIC excess from line 3b makes the (full box-1a)
    # ledger sum exceed the reduced filed line. reclassified_from_line_3b adds the
    # removed amount back to the result-side dividend total so the sum-check ties.
    result = _result()
    result["form_1040"]["line_3b_ordinary_dividends"] = 1000.0  # reduced by 400 excess
    result["form_8621_pfic"] = {"reclassified_from_line_3b": 400.0}
    # box 1a ledgered at the FULL 1400; result-side must reconcile to 1400.
    assert T._result_total(result, "ordinary_dividends") == 1400.0
    # without the reclassification field it would only see the reduced 1000.
    del result["form_8621_pfic"]["reclassified_from_line_3b"]
    assert T._result_total(result, "ordinary_dividends") == 1000.0


def test_pfic_reclassified_dividend_3b_uncapped():
    # Codex round 28: the line-3b add-back is UNCAPPED (a bookkeeping bridge), not
    # limited to total_ordinary_income_current — a multi-year excess allocates only
    # its current-year slice to ordinary_income_current, the rest to the deferred-tax
    # add-on, so a cap would reject a correct multi-year return. Here a $10,000 excess
    # with only $1,000 current allocation must still add back the full $10,000.
    result = _result()
    result["form_1040"]["line_3b_ordinary_dividends"] = 0.0
    result["form_8621_pfic"] = {"reclassified_from_line_3b": 10000.0,
                                "total_ordinary_income_current": 1000.0}
    assert T._result_total(result, "ordinary_dividends") == 10000.0


def test_pfic_recompute_per_fund_excess_addon_below_deferred_fails():
    # Codex round 29/30: a distribution with a recomputed EXCESS on a multi-year fund
    # must carry an add-on that at least covers the recomputed deferred tax (at the
    # real historical rates). Fund XS: 2020-acquired, $10,000 all-excess 2025
    # distribution, held 5 prior years — the prior-year allocations at 37% are
    # thousands of dollars, so a token $1 add-on FAILS. (Requires rates for the
    # deferred-tax magnitude check.)
    import agents.lib.tax_computations as TC
    rate_map = {yr: 0.37 for yr in range(2020, 2025)}
    exc = TC.compute_pfic_excess_distribution(10000, [0, 0, 0],
                                              preceding_holding_years=5)["excess_distribution"]
    rc = TC.compute_pfic_1291(exc, "2020-01-01", "2025-06-15", 2025, rate_map)
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "XS",
         "acquisition_date": "2020-01-01", "preceding_holding_years": 5,
         "received_distribution": True, "distribution_date": "2025-06-15",
         "distributions_by_year": {"2022": 0, "2023": 0, "2024": 0, "2025": 10000}},
    ]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "XS", "total_1291_addon": 1,
                   "ordinary_income_current": rc["ordinary_income_current"],
                   "nonexcess_ordinary": 0}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE,
                                        historical_top_rate=rate_map)
    assert any("deferred tax" in m and "XS" in m for m in failures)


def test_pfic_recompute_missing_acquisition_date_fails():
    # Codex round 29: a taxable fund with a positive event but no derivable acquisition
    # date must FAIL — the holding-period allocation can't be verified.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "NODATE",
         "disposed": True, "disposition_gain_usd": 50000},  # no acquisition_date
    ]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "NODATE",
                   "disposition_ordinary_income": 10000}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE)
    assert any("no derivable" in m and "NODATE" in m for m in failures)


def test_pfic_recompute_disposition_allocation_mismatch_fails():
    # Codex round 29: a large multi-year gain reported as a token current-year amount
    # must FAIL — disposition_ordinary_income is recomputed from the dates + gain.
    # Acquired 2020-01-01, sold 2025-12-31 → ~1/6 of the $120,000 gain is current-year
    # ordinary (~$20k); reporting $1 is a gross mismatch.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "SALE",
         "acquisition_date": "2020-01-01", "disposition_date": "2025-12-31",
         "disposed": True, "disposition_gain_usd": 120000},
    ]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "SALE", "total_1291_addon": 5000,
                   "disposition_ordinary_income": 1}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE)
    assert any("does not match" in m and "SALE" in m for m in failures)


def test_pfic_recompute_correct_disposition_passes():
    # A disposition whose ordinary allocation AND full add-on match the recompute
    # (both rate sets supplied) passes.
    import agents.lib.tax_computations as TC
    rc = TC.compute_pfic_1291(120000, "2020-01-01", "2025-12-31", 2025, _HIST_RATE_ALL,
                              underpayment_rates=_PFIC_6621, is_disposition=True)
    assert rc["complete"]
    expected = rc["ordinary_income_current"]
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "SALE",
         "acquisition_date": "2020-01-01", "disposition_date": "2025-12-31",
         "disposed": True, "disposition_gain_usd": 120000},
    ]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "SALE",
                   "total_1291_addon": rc["total_1291_addon"],
                   "ordinary_income_current": expected,  # both-legs total = disp leg
                   "disposition_ordinary_income": expected}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE,
                                        historical_top_rate=_HIST_RATE_ALL,
                                        underpayment_rates=_PFIC_6621)
    assert failures == []


def test_pfic_recompute_disposition_income_must_reach_ordinary_total():
    # Codex round 30 #3: a correct disposition_ordinary_income does NOT prove the
    # sale's allocation reached ordinary_income_current (the field routed into 1040
    # income). Here disposition_ordinary_income is right but ordinary_income_current
    # is 0 → the current-year inclusion is omitted → FAIL.
    import agents.lib.tax_computations as TC
    rate_map = {yr: 0.37 for yr in range(2020, 2025)}
    expected = TC.compute_pfic_1291(120000, "2020-01-01", "2025-12-31", 2025,
                                    rate_map, is_disposition=True)["ordinary_income_current"]
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "SALE",
         "acquisition_date": "2020-01-01", "disposition_date": "2025-12-31",
         "disposed": True, "disposition_gain_usd": 120000},
    ]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "SALE", "total_1291_addon": 5000,
                   "ordinary_income_current": 0,  # sale allocation NOT in the total
                   "disposition_ordinary_income": expected}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE)
    assert any("ordinary_income_current" in m and "SALE" in m for m in failures)


def test_pfic_recompute_holding_from_acquisition_not_pfic_start():
    # Codex round 30 #4: a fund already a PFIC in 2020 but PURCHASED in 2023 is held
    # from 2023 (2 prior years), not 2020. _acq_year must use acquisition_date, so a
    # correct preceding_holding_years=2 is NOT flagged as a mismatch.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "LATE",
         "acquisition_date": "2023-04-01", "pfic_start_date": "2020-01-01",
         "preceding_holding_years": 2, "received_distribution": True,
         "distributions_by_year": {"2025": 100}},
    ]}}
    mismatch, _d, _dist = T._pfic_holding_year_checks(profile, 2025)
    assert mismatch == set()  # derived from acquisition (2025-2023=2) == asserted 2


def test_pfic_recompute_addon_exact_match_passes():
    # Codex round 32 #3: the recorded add-on must EXACTLY match the recomputed deferred
    # tax + §6621 interest (both rate sets supplied) — a correct multi-year
    # distribution passes.
    import agents.lib.tax_computations as TC
    exc = TC.compute_pfic_excess_distribution(10000, [0, 0, 0],
                                              preceding_holding_years=5)["excess_distribution"]
    rc = TC.compute_pfic_1291(exc, "2020-01-01", "2025-06-15", 2025, _HIST_RATE_ALL,
                              underpayment_rates=_PFIC_6621)
    assert rc["complete"]
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "XS",
         "acquisition_date": "2020-01-01", "preceding_holding_years": 5,
         "received_distribution": True, "distribution_date": "2025-06-15",
         "distributions_by_year": {"2022": 0, "2023": 0, "2024": 0, "2025": 10000}},
    ]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "XS",
                   "total_1291_addon": rc["total_1291_addon"],  # deferred + interest, exact
                   "ordinary_income_current": rc["ordinary_income_current"],
                   "nonexcess_ordinary": 0}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE,
                                        historical_top_rate=_HIST_RATE_ALL,
                                        underpayment_rates=_PFIC_6621)
    assert failures == []


def test_pfic_recompute_addon_omitting_interest_fails():
    # Codex round 32 #3: an add-on that covers only the deferred tax (omitting §6621
    # interest) must FAIL the exact match.
    import agents.lib.tax_computations as TC
    exc = TC.compute_pfic_excess_distribution(10000, [0, 0, 0],
                                              preceding_holding_years=5)["excess_distribution"]
    rc = TC.compute_pfic_1291(exc, "2020-01-01", "2025-06-15", 2025, _HIST_RATE_ALL,
                              underpayment_rates=_PFIC_6621)
    assert rc["interest_total"] > T.DEFAULT_TOLERANCE
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "XS",
         "acquisition_date": "2020-01-01", "preceding_holding_years": 5,
         "received_distribution": True, "distribution_date": "2025-06-15",
         "distributions_by_year": {"2022": 0, "2023": 0, "2024": 0, "2025": 10000}},
    ]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "XS",
                   "total_1291_addon": rc["deferred_tax_total"],  # interest OMITTED
                   "ordinary_income_current": rc["ordinary_income_current"],
                   "nonexcess_ordinary": 0}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE,
                                        historical_top_rate=_HIST_RATE_ALL,
                                        underpayment_rates=_PFIC_6621)
    assert any("add-on" in m and "XS" in m for m in failures)


def test_pfic_recompute_no_rates_multiyear_fails_closed():
    # Codex round 32 #1: a multi-year event with NO cached rates must FAIL closed —
    # the untrusted result complete=True cannot substitute for verification.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "XS",
         "acquisition_date": "2020-01-01", "preceding_holding_years": 5,
         "received_distribution": True, "distribution_date": "2025-06-15",
         "distributions_by_year": {"2022": 0, "2023": 0, "2024": 0, "2025": 10000}},
    ]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "XS", "total_1291_addon": 2,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 0}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE)
    assert any("cannot be verified" in m and "XS" in m for m in failures)


def test_pfic_recompute_below_threshold_zero_ordinary_passes():
    # Codex round 31 #1: a fully NON-excess distribution belongs in nonexcess_ordinary
    # with ordinary_income_current == 0 — the recompute must NOT expect the nonexcess
    # in the §1291 current-year total. $100 vs a $2,000 three-year avg (threshold
    # $2,500) → 0 excess, whole $100 non-excess.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "LOW",
         "acquisition_date": "2021-01-01", "preceding_holding_years": 3,
         "received_distribution": True, "distribution_date": "2025-06-15",
         "distributions_by_year": {"2022": 2000, "2023": 2000, "2024": 2000,
                                   "2025": 100}},
    ]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "LOW", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 100}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE)
    assert failures == []


def test_pfic_recompute_partial_rates_incomplete_fails():
    # Codex round 31 #3: a rate cache missing one prior holding year cannot verify the
    # deferred tax — the fund must FAIL, not pass on a partial deferred. Fund held
    # 2020-2025; rate map omits 2021.
    partial = {2020: 0.37, 2022: 0.37, 2023: 0.37, 2024: 0.37}  # 2021 missing
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "GAP",
         "acquisition_date": "2020-01-01", "disposition_date": "2025-12-31",
         "disposed": True, "disposition_gain_usd": 120000}]}}
    import agents.lib.tax_computations as TC
    full = {yr: 0.37 for yr in range(2020, 2025)}
    exp = TC.compute_pfic_1291(120000, "2020-01-01", "2025-12-31", 2025, full,
                               is_disposition=True)["ordinary_income_current"]
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "GAP", "total_1291_addon": 50000,
                   "ordinary_income_current": exp, "disposition_ordinary_income": exp}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE,
                                        historical_top_rate=partial,
                                        underpayment_rates=_PFIC_6621)
    assert any("cannot be verified" in m and "GAP" in m for m in failures)


def test_pfic_recompute_negative_distribution_fails():
    # Codex round 32 #2: a NEGATIVE current-year distribution is malformed (distinct
    # from a negative disposition_gain_usd, a legit sale loss) and must FAIL.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "NEG",
         "acquisition_date": "2021-01-01", "received_distribution": True,
         "distributions_by_year": {"2025": -5000}}]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "NEG", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 0}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE)
    assert any("NEGATIVE current-year distribution" in m and "NEG" in m for m in failures)


def test_pfic_recompute_last_day_acquisition_needs_no_prior_rate():
    # Codex round 32 #4: a fund acquired on the LAST day of the prior tax year
    # (2024-12-31) allocates NOTHING to 2024 (holding starts 2025-01-01), so the
    # recompute must NOT demand a 2024 rate. A cache lacking 2024 still verifies (the
    # whole gain is current-year ordinary, $0 add-on).
    import agents.lib.tax_computations as TC
    rc = TC.compute_pfic_1291(50000, "2024-12-31", "2025-12-31", 2025,
                              {2025: 0.37}, underpayment_rates=_PFIC_6621,
                              is_disposition=True)
    assert rc["complete"] and rc["total_1291_addon"] == 0
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "EOY",
         "acquisition_date": "2024-12-31", "disposition_date": "2025-12-31",
         "disposed": True, "disposition_gain_usd": 50000}]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "EOY", "total_1291_addon": 0,
                   "ordinary_income_current": rc["ordinary_income_current"],
                   "disposition_ordinary_income": rc["ordinary_income_current"]}]}}
    # historical cache present but WITHOUT 2024 — must still pass.
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE,
                                        historical_top_rate={2025: 0.37},
                                        underpayment_rates=_PFIC_6621)
    assert failures == []


def test_pfic_recompute_band_is_whole_dollar_not_percentage():
    # Codex round 31 #4: the band is whole-dollar (the recompute reproduces the exact
    # figure), NOT 2% — a $1M current-year allocation reported at $980,000 must FAIL.
    import agents.lib.tax_computations as TC
    full = {yr: 0.37 for yr in range(2015, 2025)}
    exp = TC.compute_pfic_1291(6000000, "2015-01-01", "2025-12-31", 2025, full,
                               is_disposition=True)["ordinary_income_current"]
    assert exp > 500000  # ~ current-year allocation of a large multi-year gain
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "BIG",
         "acquisition_date": "2015-01-01", "disposition_date": "2025-12-31",
         "disposed": True, "disposition_gain_usd": 6000000}]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "BIG", "total_1291_addon": 900000,
                   "ordinary_income_current": exp - 20000,  # $20k short
                   "disposition_ordinary_income": exp - 20000}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE)
    assert any("does not match" in m and "BIG" in m for m in failures)


def test_pfic_recompute_nonzero_addon_when_recompute_zero_fails():
    # Codex round 33: a wholly-current-year event (acquired and sold the same year)
    # owes NO deferred tax — the recomputed add-on is $0. A nonzero total_1291_addon
    # adds §1291 tax the statute does not impose and must FAIL, even though the
    # expected add-on is zero.
    import agents.lib.tax_computations as TC
    rc = TC.compute_pfic_1291(30000, "2025-01-01", "2025-12-31", 2025, {2025: 0.37},
                              underpayment_rates=_PFIC_6621, is_disposition=True)
    assert rc["complete"] and rc["total_1291_addon"] == 0
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "SAMEYR",
         "acquisition_date": "2025-01-01", "disposition_date": "2025-12-31",
         "disposed": True, "disposition_gain_usd": 30000}]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "SAMEYR", "total_1291_addon": 100,
                   "ordinary_income_current": rc["ordinary_income_current"],
                   "disposition_ordinary_income": rc["ordinary_income_current"]}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE)
    assert any("does not match" in m and "SAMEYR" in m for m in failures)


def test_pfic_recompute_duplicate_fund_entries_fail():
    # Codex round 33: two entries for the same fund_id in form_8621_pfic.funds would
    # be summed by the aggregate/line-24 checks, doubling the fund's income + add-on,
    # while the per-fund recompute only sees the last. Detect + fail.
    profile = {"foreign_holdings_detail": {"holdings": [
        {"kind": "fund", "pfic_election": "none", "fund_id": "DUP",
         "acquisition_date": "2025-01-01", "disposed": True,
         "disposition_gain_usd": 30000}]}}
    result = {"meta": {"tax_year": 2025}, "form_8621_pfic": {
        "funds": [{"complete": True, "fund_id": "DUP", "total_1291_addon": 0,
                   "ordinary_income_current": 100},
                  {"complete": True, "fund_id": "DUP", "total_1291_addon": 0,
                   "ordinary_income_current": 100}]}}
    failures = T._pfic_recompute_checks(profile, result, 2025, T.DEFAULT_TOLERANCE)
    assert any("MORE THAN ONE entry" in m and "DUP" in m for m in failures)


def test_pfic_recompute_failures_emitted_by_evaluate():
    # evaluate appends passed-in recompute failures to pfic_incomplete and fails.
    recs = _ledger(_record())
    report = T.evaluate(recs, _result(), ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, any_taxable_pfic_recorded=True,
                        pfic_recompute_failures=["PFIC fund 'X': recompute mismatch"])
    assert report.failed and any("recompute mismatch" in m for m in report.pfic_incomplete)


def test_pfic_reclassified_qualified_dividend_ties_ledger():
    # Codex round 27: a PFIC dividend is NEVER qualified, so its nonexcess portion is
    # removed from line 3a but KEPT in line 3b as ordinary. The box-1b (qualified)
    # ledger reconciles via reclassified_from_line_3a — UNCAPPED, because the income
    # stays in line 3b (proven by the box-1a check) and recharacterizing qualified →
    # ordinary only RAISES tax. So no total_ordinary_income_current backing needed.
    result = _result()
    result["form_1040"]["line_3a_qualified_dividends"] = 600.0
    result["form_8621_pfic"] = {"reclassified_from_line_3a": 200.0}  # no Sch-1 backing
    assert T._result_total(result, "qualified_dividends") == 800.0


def test_pfic_agi_not_reconciled_fails():
    # Codex round 21: PFIC ordinary bolted onto line 15 but lines 9/11 unchanged.
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_15_taxable_income"] = 90000.0
    result["form_1040"]["line_9_total_income"] = 90000.0  # NOT increased
    result["form_1040"]["line_11_agi"] = 90000.0          # NOT increased
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "ordinary_income_current": 10000.0,
                   "total_1291_addon": 0, "nonexcess_ordinary": 0}],
        "total_ordinary_income_current": 10000.0, "total_nonexcess_ordinary": 0,
        "line_9_regular_total_income": 90000.0, "line_11_regular_agi": 90000.0,
        "line_15_regular_taxable_income": 80000.0,
        "line_15_pfic_ordinary_income": 10000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, expected_pfic_fund_ids={"A"},
                        any_taxable_pfic_recorded=True)
    assert report.failed and any("AGI" in m for m in report.pfic_incomplete)


def test_pfic_positive_event_with_zero_result_fails():
    # A recorded positive distribution but an all-zero fund result must FAIL.
    recs = _ledger(_record())
    result = _result()
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "DIST", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 0}]}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, expected_pfic_fund_ids={"DIST"},
                        any_taxable_pfic_recorded=True,
                        pfic_positive_event_ids={"DIST"})
    assert report.failed and any("ALL-ZERO" in m for m in report.pfic_incomplete)


def test_pfic_line15_may_grow_more_than_pfic_income():
    # Codex round 20: routing PFIC income through AGI can raise line 15 by MORE than
    # the PFIC amount (e.g. extra taxable SS). The >= reconciliation must accept it.
    recs = _ledger(_record())
    result = _result()
    # regular 80000 + 2000 nonexcess + 1500 downstream (extra taxable SS) = 83500
    result["form_1040"]["line_15_taxable_income"] = 83500.0
    # AGI also rises by the 2000 PFIC + 1500 extra taxable SS.
    result["form_1040"]["line_9_total_income"] = 93500.0
    result["form_1040"]["line_11_agi"] = 93500.0
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 2000.0}],
        "total_ordinary_income_current": 0, "total_nonexcess_ordinary": 2000.0,
        "line_9_regular_total_income": 90000.0, "line_11_regular_agi": 90000.0,
        "line_15_regular_taxable_income": 80000.0,
        "line_15_pfic_ordinary_income": 2000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, expected_pfic_fund_ids={"A"},
                        any_taxable_pfic_recorded=True)
    assert not report.pfic_incomplete and not report.failed


def test_pfic_line15_short_still_fails():
    # But line 15 SHORT of regular + PFIC income (omitted) still fails.
    recs = _ledger(_record())
    result = _result()
    result["form_1040"]["line_15_taxable_income"] = 80500.0  # only +500, need +2000
    result["form_8621_pfic"] = {
        "all_complete": True,
        "funds": [{"complete": True, "fund_id": "A", "total_1291_addon": 0,
                   "ordinary_income_current": 0, "nonexcess_ordinary": 2000.0}],
        "total_ordinary_income_current": 0, "total_nonexcess_ordinary": 2000.0,
        "line_15_regular_taxable_income": 80000.0,
        "line_15_pfic_ordinary_income": 2000.0}
    report = T.evaluate(recs, result, ["documents/W2_Acme.pdf"],
                        pfic_event_expected=True, expected_pfic_fund_ids={"A"},
                        any_taxable_pfic_recorded=True)
    assert report.failed and any("line 15" in m for m in report.pfic_incomplete)


# --------------------------------------------------------------------------
# write_report — the report lands in a restricted directory
# --------------------------------------------------------------------------

def test_write_report_restricts_the_summaries_directory(tmp_path):
    """`summaries/` holds one markdown file per source document, named after the
    document. 600 on `_tie_out.md` does nothing about a 755 directory listing
    `w2-acme.md` beside it. Pinned at umask 022 — under umask 077 mkdir's 0777
    request already yields 0700 and the assertion would pass unaided."""
    old = os.umask(0o022)
    try:
        T.write_report(tmp_path, "# tie-out\n")
    finally:
        os.umask(old)
    mode = (tmp_path / "summaries").stat().st_mode & 0o777
    assert mode == 0o700, f"summaries/ is {oct(mode)}, listing per-document filenames"


def test_write_report_fails_closed_when_directory_chmod_fails(tmp_path, monkeypatch):
    """A summaries/ that already exists with permissive permissions and can't be
    tightened must abort the write, not drop _tie_out.md into a listable
    directory — the tie-out HARD GATE has to fail loudly, not report success
    over an unsecured path.

    write_report() secures paths via secure_path() (agents/lib/secure_fs.py),
    which calls os.chmod() directly rather than the Path.chmod() method, so
    the failure is injected there — os is a singleton module, so patching it
    through any importer's `os` name (here tie_out.py's) reaches the same
    call secure_fs.py makes."""
    real_chmod = os.chmod

    def refuse(path, *args, **kwargs):
        if Path(path).name == "summaries":
            raise OSError("simulated chmod failure")
        return real_chmod(path, *args, **kwargs)

    monkeypatch.setattr("agents.lib.secure_fs.os.chmod", refuse)
    with pytest.raises(T.TieOutError, match="summaries"):
        T.write_report(tmp_path, "# tie-out\n")
    assert not (tmp_path / "summaries" / "_tie_out.md").exists()


def test_write_report_fails_closed_when_file_chmod_fails(tmp_path, monkeypatch):
    """Same guarantee on the report file itself: a chmod 600 that can't be
    applied must not leave a world-readable _tie_out.md behind silently — the
    file is created at mode 600 directly, but a chmod failure removes it
    rather than trusting whatever mode the creation call actually landed at."""
    real_chmod = os.chmod

    def refuse(path, *args, **kwargs):
        if "_tie_out.md" in Path(path).name:   # the temp beside it, too
            raise OSError("simulated chmod failure")
        return real_chmod(path, *args, **kwargs)

    monkeypatch.setattr("agents.lib.secure_fs.os.chmod", refuse)
    with pytest.raises(T.TieOutError, match="_tie_out.md"):
        T.write_report(tmp_path, "# tie-out\n")
    assert not (tmp_path / "summaries" / "_tie_out.md").exists(), \
        "chmod failure must not leave an unsecured report file behind"


def test_write_report_file_created_at_restricted_mode(tmp_path):
    """_tie_out.md is opened with mode 600 from creation, not written under
    the ambient umask and tightened afterward — closing the window where a
    freshly written report would sit at 644/664 until the following chmod."""
    old = os.umask(0o022)
    try:
        target = T.write_report(tmp_path, "# tie-out\n")
    finally:
        os.umask(old)
    assert target.stat().st_mode & 0o777 == 0o600


def test_write_report_refuses_symlinked_summaries_directory(tmp_path, tmp_path_factory):
    """summaries/ replaced with a symlink to an external directory must be
    refused before mkdir/chmod ever run — mkdir(exist_ok=True) accepts a
    symlink to an existing directory silently, and the chmod that follows
    would resolve through it before _validate_subpath's own check on the
    report path gets a chance to reject it as outside workspace."""
    external = tmp_path_factory.mktemp("external_summaries")
    (external / "private.txt").write_bytes(b"not the taxpayer's workspace")
    external_mode_before = external.stat().st_mode & 0o777

    (tmp_path / "summaries").symlink_to(external, target_is_directory=True)

    with pytest.raises(T.TieOutError, match="symlink"):
        T.write_report(tmp_path, "# tie-out\n")

    assert external.stat().st_mode & 0o777 == external_mode_before, \
        "chmod followed the symlink and mutated a directory outside the workspace"


def test_write_report_refuses_windows_junction_summaries_directory(tmp_path, monkeypatch):
    """summaries/ standing in for an NTFS junction must be refused the same
    way a symlinked summaries/ is (see test above) — Path.is_symlink()
    returns False for a junction (see secure_fs.py's module docstring), so
    this simulates one via is_reparse_point() directly on a real, plain
    directory, since a junction can't be created on POSIX. Patched at
    tie_out.py's own imported name (T.is_reparse_point), a `from X import Y`
    binding decoupled from secure_fs.py's own name once imported."""
    real_is_reparse_point = T.is_reparse_point

    def fake(path):
        if Path(path).name == "summaries":
            return True
        return real_is_reparse_point(path)

    monkeypatch.setattr("agents.lib.tie_out.is_reparse_point", fake)
    with pytest.raises(T.TieOutError, match="symlink or junction"):
        T.write_report(tmp_path, "# tie-out\n")


def _minimal_failing_workspace(tmp_path):
    """A workspace whose tie-out FAILS: the ledger claims a document that does
    not exist under documents/ (a phantom file), which the gate reports as a
    hard failure — exit 2, "return NOT complete"."""
    (tmp_path / "documents").mkdir()
    (tmp_path / "parse_ledger.json").write_text(json.dumps({"records": [
        {"doc_id": "w2-acme", "file": "documents/missing_W2.pdf",
         "form_type": "W-2", "payer": "Acme Corp", "person": "primary",
         "key_boxes": {"wages": 100000.0}, "skipped": None}]}))
    (tmp_path / "result.json").write_text(json.dumps({
        "meta": {"tax_year": 2026}, "form_1040": {"line_1a_wages": 100000.0}}))
    return tmp_path


def test_main_failing_gate_exits_2_even_when_the_report_cannot_be_written(
        tmp_path, monkeypatch, capsys):
    """A permissions fault must not mask a tax-correctness fault. write_report
    fails CLOSED on a chmod/write error, but if that raise happened before the
    verdict were printed, a FAILED gate (exit 2 = "do not mark the return
    complete") would be reported as exit 1 — which /tax-compute Step 12.7
    documents as "parse_ledger.json is missing or malformed", sending the agent
    to fix a ledger that is fine while the dropped-document failure is never
    printed at all."""
    ws = _minimal_failing_workspace(tmp_path)

    def exploding_write_report(workspace, markdown):
        raise T.TieOutError("Could not secure summaries (chmod 700): simulated")

    monkeypatch.setattr("agents.lib.tie_out.write_report", exploding_write_report)
    code = T._main(["--workspace", str(ws)])
    out = capsys.readouterr()
    assert code == 2, (
        "a FAILED tie-out must still exit 2 when only the report write failed")
    assert "FAILED" in out.out, "the verdict was suppressed by the write failure"
    assert "missing_W2.pdf" in out.out, "the failing document was never named"
    assert "Could not secure" in out.err, "the write failure went unreported"


def test_main_passing_gate_exits_1_when_the_report_cannot_be_written(
        tmp_path, monkeypatch, capsys):
    """The mirror case: an otherwise-clean tie-out whose report cannot be
    persisted is not a clean pass (exit 0) — write_report fails closed, so the
    run is an error (exit 1). The verdict is still printed."""
    ws = tmp_path
    (ws / "documents").mkdir()
    (ws / "parse_ledger.json").write_text(json.dumps({"records": []}))
    (ws / "result.json").write_text(json.dumps({"meta": {"tax_year": 2026}}))

    def exploding_write_report(workspace, markdown):
        raise T.TieOutError("Could not secure summaries (chmod 700): simulated")

    monkeypatch.setattr("agents.lib.tie_out.write_report", exploding_write_report)
    code = T._main(["--workspace", str(ws)])
    out = capsys.readouterr()
    assert code == 1, "a report that could not be written is not a clean pass"
    assert out.out.strip(), "the verdict was suppressed by the write failure"


def test_write_report_translates_an_uninspectable_summaries_path(tmp_path, monkeypatch):
    """is_reparse_point() fails CLOSED — every OSError but FileNotFoundError
    propagates — and this call sits outside any try, so without translation a
    PermissionError would escape write_report as a bare traceback past every
    caller's `except TieOutError`, including _main's."""
    def raising(path):
        raise PermissionError("simulated access denied")

    monkeypatch.setattr("agents.lib.tie_out.is_reparse_point", raising)
    with pytest.raises(T.TieOutError, match="could not be inspected"):
        T.write_report(tmp_path, "# tie-out\n")




# --------------------------------------------------------------------------
# The Earned Income Credit — the one dropped figure no check here can reach
# --------------------------------------------------------------------------
#
# Every other check in this module works by comparing the ledger to the
# return. A credit issues no source document, so a dropped EIC is invisible to
# all of them; these pin the advisory that carries the gap instead, and pin it
# as an ADVISORY — an under-statement degrades loudly under AGENTS.md §4, and
# a worksheet that legitimately comes out at $0 is a correct return this gate
# must never refuse.

def _eic_report(*, screening=True, nyc=False, **lines):
    result = _result(**{k: v for k, v in lines.items() if k.startswith("line_")})
    if "ny" in lines:
        result["new_york_it201"] = {
            "refundable_credits_and_payments": lines["ny"]}
        if nyc:
            result["new_york_it201"]["nyc"] = {"line_47_nyc_taxable_income": 0}
    return T.evaluate(_ledger(_record()), result, ["documents/W2_Acme.pdf"],
                      eic_screening=screening)


def _eic_advisories(report):
    return [a for a in report.advisories if "Earned Income Credit" in a]


def test_eic_advisory_fires_on_a_zero_federal_line():
    report = _eic_report(line_27_eic=0)
    assert not report.failed
    assert len(_eic_advisories(report)) == 1
    assert "Form 1040 line 27" in _eic_advisories(report)[0]


def test_eic_advisory_is_silent_when_the_taxpayer_screened_negative():
    """The flag is the taxpayer's own answer, and a `no` ends it. A gate that
    fired on every return regardless would be the cry-wolf shape: the reader
    learns to skip the advisory block, and the PFIC and second-read warnings
    that share it go with it."""
    assert _eic_advisories(_eic_report(screening=False, line_27_eic=0)) == []


def test_eic_advisory_fires_when_the_screening_question_is_unanswered():
    """Absence is not a `no` — nobody was asked. A profile predating the flag
    would otherwise get the silence this whole change exists to end, and there
    is no assertion there to defer to. `unanswered_pfic_event` in
    capabilities.py is the same shape at blocking level; this stays an advisory
    because the direction is an under-statement."""
    text = _eic_advisories(_eic_report(screening=None, line_27_eic=0))[0]
    assert "UNANSWERED" in text and "not a 'no'" in text


def test_eic_advisory_is_silent_once_a_figure_is_on_the_line():
    assert _eic_advisories(_eic_report(line_27_eic=3_400.0)) == []


def test_eic_advisory_never_fails_the_gate():
    """The whole point of the level. A worksheet that comes out at $0 for a
    filer whose investment income is over the cap is a CORRECT return, and a
    gate that refused it would teach the agent to route around the one warning
    that carries a thousands-of-dollars under-statement."""
    report = _eic_report(line_27_eic=0, nyc=True,
                         ny={"line_65_earned_income": 0,
                             "line_66_noncustodial_parent_eic": 0,
                             "line_70_nyc_earned_income": 0})
    assert not report.failed
    assert len(_eic_advisories(report)) == 1


def test_eic_advisory_names_all_four_lines_on_a_new_york_city_return():
    """FOUR, not three. An earlier draft named 65 and 70 and called the set
    complete, while `_NY_REFUNDABLE_CREDIT_LINES`' own comment names the pair
    that gets missed as the noncustodial parent EIC and the NYC EIC — this had
    picked up one of the two."""
    text = _eic_advisories(_eic_report(
        line_27_eic=0, nyc=True,
        ny={"line_65_earned_income": 0, "line_66_noncustodial_parent_eic": 0,
            "line_70_nyc_earned_income": 0}))[0]
    assert "Form 1040 line 27" in text
    assert "line 65" in text and "IT-215" in text
    assert "line 66" in text and "IT-209" in text
    assert "line 70" in text and "NYC" in text


def test_eic_advisory_omits_the_city_line_for_a_new_york_filer_outside_the_city():
    """`refundable_credits_and_payments` carries no `_include_if`; only the
    sibling `nyc` block is gated on flags.nyc_resident. Without the gate every
    New York filer was told to work a New York City credit — the cry-wolf
    shape, on the module whose advisory block also carries the PFIC and
    second-read warnings."""
    text = _eic_advisories(_eic_report(
        line_27_eic=0,
        ny={"line_65_earned_income": 0, "line_66_noncustodial_parent_eic": 0,
            "line_70_nyc_earned_income": 0}))[0]
    assert "line 65" in text and "line 66" in text
    assert "line 70" not in text and "NYC" not in text


def test_eic_advisory_omits_new_york_lines_on_a_return_that_has_none():
    """A return with no `new_york_it201` block is not a New York return, and
    naming IT-215 there sends the reader after a form they do not file.

    The REMEDY half is asserted too, and it is the half a mutation found
    unguarded: the authority clause says "each IT-201 line from the form named
    beside it", which contains neither IT-215 nor IT-209, so checking only the
    line list left the clause free to appear on a federal-only return."""
    text = _eic_advisories(_eic_report(line_27_eic=0))[0]
    assert "IT-215" not in text and "IT-209" not in text
    assert "IT-201" not in text
    # "not for New York" DOES belong here: it is the statement of what the
    # toolkit computes, true on every return, and not an instruction to go
    # anywhere. Only the remedy is scoped.


def test_eic_advisory_names_only_the_line_still_at_zero():
    text = _eic_advisories(_eic_report(
        line_27_eic=1_200.0,
        ny={"line_65_earned_income": 800.0,
            "line_66_noncustodial_parent_eic": 0}))[0]
    assert "Form 1040 line 27" not in text and "line 65" not in text
    assert "line 66" in text


def test_eic_each_line_is_sent_to_its_own_form_not_to_pub_596():
    """The over-statement this advisory could cause. A single federal remedy
    over a list that includes the New York lines invites the federal figure
    onto three New York lines — and the New York and City credits are not the
    federal credit. §4 calls an over-statement a hard error."""
    text = _eic_advisories(_eic_report(
        line_27_eic=0, nyc=True,
        ny={"line_65_earned_income": 0, "line_66_noncustodial_parent_eic": 0,
            "line_70_nyc_earned_income": 0}))[0]
    assert "OWN form" in text
    assert "Do NOT copy one line's figure onto another" in text
    assert "Form 1040 line 27 from the covered year's EIC worksheet" in text


def test_eic_a_null_on_the_line_counts_as_zero():
    """A null is not a figure anybody entered. Reading it as "something is on
    the line" is the direction that loses the credit."""
    assert len(_eic_advisories(_eic_report(line_27_eic=None))) == 1


def test_eic_a_non_finite_figure_counts_as_zero():
    """`json.loads` accepts NaN and Infinity, both pass isinstance, and every
    comparison with NaN is False (AGENTS.md §8) — so `value <= 0` alone would
    read a NaN line as a figure that is present."""
    for bad in (float("nan"), float("inf"), True):
        assert len(_eic_advisories(_eic_report(line_27_eic=bad))) == 1, bad


def test_eic_a_negative_figure_counts_as_zero():
    """An EIC is a credit and is never negative, so a minus sign is a sign
    error or a hand-edit, not a figure. `value == 0` let it silence the
    advisory. The federal line is refused upstream by
    return_builder._check_components; the three New York lines are not."""
    assert len(_eic_advisories(_eic_report(line_27_eic=-500.0))) == 1


def test_eic_an_absent_field_in_a_present_section_is_still_reported():
    """The opposite of what an earlier draft did, and `_result_total` one
    screen up settles the same question the same way: a present section always
    yields a number. Form 1040 always HAS a line 27 — only the JSON key is
    missing — and `return_builder.build` reads it as `working.get(field, 0)`,
    so it contributes a real $0 to line 33 either way."""
    report = T.evaluate(_ledger(_record()), {"form_1040": {}},
                        ["documents/W2_Acme.pdf"], eic_screening=True)
    assert len(_eic_advisories(report)) == 1


def test_eic_advisory_says_it_is_uncomputed_and_untieable():
    """The two facts a reader needs and cannot get anywhere else: nothing
    computes it, and nothing downstream will notice its absence."""
    text = _eic_advisories(_eic_report(line_27_eic=0))[0]
    assert "no source document" in text
    assert "every check passes" in text
    assert "may_qualify_for_eic" in text


def test_eic_advisory_names_the_ca_outcome_only_for_california_lines():
    """California's lines are held at final export; the federal and New York
    lines still have no gate, so their warning must not soften."""
    assert "input.ca_family_credits" not in _eic_advisories(_eic_report(line_27_eic=0))[0]
    result = _result(line_27_eic=0)
    result["california_540"] = {"line_75": 0, "line_76": 0, "line_77": 0}
    report = T.evaluate(_ledger(_record()), result, ["documents/W2_Acme.pdf"], eic_screening=True)
    text = _eic_advisories(report)[0]
    assert "input.ca_family_credits" in text
    assert "every check passes" in text


def test_eic_ca_lines_are_the_filing_gate_lines():
    """The tie-out keeps its own copy of the lines the filing gate reads."""
    from agents.lib.tax_computations.state.registry import CA_FAMILY_CREDIT_LINES

    assert tuple(path[1] for _, path, _ in T._EIC_LINES
                 if path[0] == "california_540") == CA_FAMILY_CREDIT_LINES["540"]
    zero = T._eic_lines_still_zero({"meta": {"ca_return_type": "540NR"},
                                    "california_540nr": {"computed_tax_year": 2025}})
    assert tuple(label.split()[2] for label in zero if label.startswith("CA Form540NR")) == tuple(
        line.replace("_", "") for line in CA_FAMILY_CREDIT_LINES["540NR"])


def test_eic_lines_are_real_paths_in_the_result_template():
    """A path that resolves to nothing reports nothing for ever, and every
    fixture in this file is hand-built, so the constant and the fixtures could
    drift from the template together. Same check `_EIC_LINES`' neighbours get
    in `test_category_targets_fields_exist_in_result_template`."""
    template = json.loads(
        (REPO / "agents/templates/result_template.json").read_text())
    for label, path, gate in T._EIC_LINES:
        node = template
        for key in path[:-1]:
            assert isinstance(node, dict) and key in node, (label, key)
            node = node[key]
        assert path[-1] in node, (label, path[-1])
        if gate is not None:
            g = template
            for key in gate:
                assert isinstance(g, dict) and key in g, (label, key)
                g = g[key]


def test_every_eic_line_in_the_new_york_credit_block_is_covered():
    """DERIVED, not listed — a mutation over `_EIC_LINES` probes the members
    present and can never find the member absent, which is exactly how line 66
    was missed. Every refundable New York line whose NAME says it is an earned
    income credit must have an entry; New York adding one goes red here."""
    template = json.loads(
        (REPO / "agents/templates/result_template.json").read_text())
    block = template["new_york_it201"]["refundable_credits_and_payments"]
    named = {k for k in block
             if not k.startswith("_") and ("earned_income" in k or "eic" in k)}
    assert named, "the template's New York credit block named no EIC line"
    covered = {path[-1] for _, path, _ in T._EIC_LINES}
    assert named <= covered, (
        f"{sorted(named - covered)} are earned-income-credit lines in "
        "result_template.json's New York refundable block with no _EIC_LINES "
        "entry — an uncomputed input defaulting to 0 that this gate cannot "
        "see")


def test_the_tie_out_reads_the_flag_the_capability_rule_is_keyed_on():
    """Two modules spell one flag and nothing linked them: renaming it in the
    template and the rule left the suite green while this gate read a key that
    no longer existed — the disclosure half silently stopping, in the
    under-statement direction, with the capability half still passing."""
    from agents.lib import capabilities as C
    flag = C._RULES_BY_ID["earned_income_credit"].flag
    source = (REPO / "agents" / "lib" / "tie_out.py").read_text()
    assert f'flags.get("{flag}")' in source, (
        f"tie_out.py does not read flags.{flag}, which is what the "
        "`earned_income_credit` capability rule is keyed on")


def test_eic_cli_reads_the_screening_flag_from_the_profile(tmp_path):
    """The flag reaches the gate through the profile, like every other
    profile-derived input here — a parameter nothing in _main sets is a
    feature that works only in tests."""
    (tmp_path / "parse_ledger.json").write_text(json.dumps(
        {"records": [_record()]}))
    (tmp_path / "result.json").write_text(json.dumps(_result(line_27_eic=0)))
    (tmp_path / "documents").mkdir()
    _write_w2(tmp_path / "documents" / "W2_Acme.pdf")
    profile = tmp_path / "taxpayer_profile.json"

    def run():
        return subprocess.run(
            [sys.executable, str(REPO / "agents/lib/tie_out.py"),
             "--workspace", str(tmp_path)], capture_output=True, text=True)

    profile.write_text(json.dumps({"flags": {"may_qualify_for_eic": True}}))
    out = run()
    assert out.returncode == 0 and "screens POSITIVE" in out.stdout

    profile.write_text(json.dumps({"flags": {"may_qualify_for_eic": False}}))
    out = run()
    assert out.returncode == 0 and "Earned Income Credit" not in out.stdout

    # A profile that predates the question is UNANSWERED, not a no.
    profile.write_text(json.dumps({"flags": {}}))
    out = run()
    assert out.returncode == 0 and "UNANSWERED" in out.stdout

    template = json.loads((REPO / "agents/templates/taxpayer_profile_template.json").read_text())
    profile.write_text(json.dumps({"flags": template["flags"]}))
    out = run()
    assert out.returncode == 0 and "UNANSWERED" in out.stdout


def test_eic_a_deleted_new_york_credit_block_is_still_reported():
    """An EMPTIED credit block already warned; a DELETED one went silent, which
    made deleting the block the quieter way to lose all three New York lines.
    Scoped by the return's top-level section instead."""
    report = T.evaluate(
        _ledger(_record()),
        {**_result(line_27_eic=500.0), "new_york_it201": {}},
        ["documents/W2_Acme.pdf"], eic_screening=True)
    text = _eic_advisories(report)[0]
    assert "line 65" in text and "line 66" in text


# --------------------------------------------------------------------------
# AA29: a flagged New York City or Yonkers line that nobody computed, and a
# line 58 that left one out. Line 58 read a missing 47a, 55 or 56 as $0, which
# under-states what the return owes; `compute_city_and_yonkers_total` refuses
# that only for a total computed through it, so the gate checks the result
# every route to line 58 lands in.
# --------------------------------------------------------------------------

_NY_FLAGS = {"nyc_resident": True, "yonkers_resident": True,
             "yonkers_nonresident_earnings": True}


def _ny_result(nyc=None, yonkers=None, mctmt=None, line_58=2074.0):
    ny = {"line_58_total_city_and_yonkers": line_58}
    for name, block in (("nyc", nyc), ("yonkers", yonkers), ("mctmt", mctmt)):
        if block is not None:
            ny[name] = block
    return {**_result(), "new_york_it201": ny}


def _ny_report(result, flags):
    return T.evaluate(_ledger(_record()), result, ["documents/W2_Acme.pdf"],
                      profile_flags=flags)


def _computed():
    # Line 54 is 47a after the City credits (none here); line 58 = 54 + 55 +
    # 56 = 1,292 + 782 + 0 = 2,074.
    # Each line carries the `method` its function returned (AA32).
    return {
        "nyc": {"line_47a_nyc_resident_tax": 1292.0,
                "line_47a_nyc_resident_tax_method": "table",
                "line_54_after_city_credits": 1292.0},
        "yonkers": {"line_55_yonkers_resident_surcharge": 782.0,
                    "line_55_yonkers_resident_surcharge_method": "worksheet",
                    "line_56_yonkers_nonresident_earnings_tax": 0,
                    "line_56_yonkers_nonresident_earnings_tax_method":
                        "form_y203"},
    }


def test_ny_household_lines_computed_pass_including_a_computed_zero():
    """A computed $0 is a figure: Y-203's line 6 can be zero."""
    report = _ny_report(_ny_result(**_computed()), _NY_FLAGS)
    assert not report.failed, report.ny_city_and_yonkers
    assert report.ny_city_and_yonkers == ()


@pytest.mark.parametrize("flag,_arg,block,field,line", T.NY_HOUSEHOLD_LINES)
@pytest.mark.parametrize("value", [None, "absent", float("nan"), True, -1.0,
                                   "1,292"])
def test_a_flagged_line_without_a_figure_fails_the_gate(flag, _arg, block,
                                                         field, line, value):
    blocks = _computed()
    if value == "absent":
        del blocks[block][field]
    else:
        blocks[block][field] = value
    report = _ny_report(_ny_result(**blocks), {flag: True})
    assert report.failed
    (finding,) = report.ny_city_and_yonkers
    assert f"line {line}" in finding and f"flags.{flag}" in finding
    assert "Never enter 0" in finding
    assert "not computed or not totalled" in T.render_markdown(report)


@pytest.mark.parametrize("flag,_arg,block,field,line", T.NY_HOUSEHOLD_LINES)
def test_a_flagged_figure_without_its_method_fails_the_gate(flag, _arg, block,
                                                            field, line):
    """AA32: a 0 typed over the template's null is a figure, so the figure
    check passed it as computed. The method its function returned is what a
    typed figure lacks — absent, null, made up, or another line's."""
    others = {m for f, ms in T.NY_HOUSEHOLD_METHODS.items() if f != field
              for m in ms}
    for method in ("absent", None, "typed", ["table"], {"m": 1},
                   *sorted(others)):
        blocks = _computed()
        blocks[block][field] = 0
        if method == "absent":
            del blocks[block][f"{field}_method"]
        else:
            blocks[block][f"{field}_method"] = method
        report = _ny_report(_ny_result(**blocks), {flag: True})
        assert report.failed, (field, method)
        (finding,) = report.ny_city_and_yonkers
        assert f"line {line}" in finding and f"{field}_method" in finding
    blocks = _computed()
    blocks[block][field] = 0
    assert not _ny_report(_ny_result(**blocks), {flag: True}).failed, (
        "a computed 0 with its method is a computed 0")


def test_a_flagged_line_whose_block_was_pruned_fails_the_gate():
    report = _ny_report(_ny_result(line_58=0), {"nyc_resident": True})
    assert report.failed
    assert "line 47a" in report.ny_city_and_yonkers[0]


@pytest.mark.parametrize("flag_value", ["true", 1, "yes"])
def test_a_household_flag_that_is_not_a_boolean_fails_the_gate(flag_value):
    """Skipping it read an unanswered flag as a no: the under-statement."""
    report = _ny_report(_ny_result(**_computed()),
                        {**_NY_FLAGS, "nyc_resident": flag_value})
    assert report.failed
    (finding,) = report.ny_city_and_yonkers
    assert "flags.nyc_resident" in finding and "not true or false" in finding


@pytest.mark.parametrize("line_58", [0, 1292.0, None, "2,074"])
def test_a_line_58_that_left_a_term_out_fails_the_gate(line_58):
    """Every line computed and line 58 short of 54 + 55 + 56: the total typed
    by hand, or assembled without one of the taxes."""
    report = _ny_report(_ny_result(**_computed(), line_58=line_58), _NY_FLAGS)
    assert report.failed
    (finding,) = report.ny_city_and_yonkers
    assert "line 58" in finding and "2,074.00" in finding


def test_the_mctmt_counts_toward_line_58_from_its_own_block():
    """54e is added after both City credit caps, like the Yonkers taxes."""
    blocks = {**_computed(), "mctmt": {"line_54e_total_mctmt": 500.0}}
    assert _ny_report(_ny_result(**blocks), _NY_FLAGS).failed
    assert not _ny_report(_ny_result(**blocks, line_58=2574.0),
                          _NY_FLAGS).failed


def test_a_line_58_that_says_more_passes():
    """Over the floor is the loud direction; the floor is not the form."""
    assert not _ny_report(_ny_result(**_computed(), line_58=2500.0),
                          _NY_FLAGS).failed


def test_an_unflagged_household_line_left_null_is_not_a_finding():
    """The template ships the lines null, and a household that does not owe
    one leaves it there."""
    nulls = {"nyc": {"line_47a_nyc_resident_tax": None},
             "yonkers": {"line_55_yonkers_resident_surcharge": None,
                         "line_56_yonkers_nonresident_earnings_tax": None}}
    report = _ny_report(_ny_result(**nulls, line_58=0),
                        {"nyc_resident": False, "yonkers_resident": False})
    assert not report.failed


def test_no_new_york_return_and_no_profile_ask_nothing():
    assert not _ny_report(_result(), _NY_FLAGS).failed
    assert not _ny_report(_ny_result(nyc={}, line_58=0), None).failed


def test_the_template_ships_the_household_lines_null():
    """A 0 default is the hazard: a line nobody computed read as a computed
    zero. null stays visibly uncomputed and is what the gate refuses."""
    template = json.loads((REPO / "agents/templates/result_template.json")
                          .read_text())["new_york_it201"]
    for _flag, _arg, block, field, _line in T.NY_HOUSEHOLD_LINES:
        assert template[block][field] is None, field
        assert template[block][f"{field}_method"] is None, field


def test_ny_household_cli_reads_the_flags_from_the_profile(tmp_path):
    """The flags reach the gate through the profile, and the verdict is the
    gate's exit 2 — a parameter only tests set is a check nothing runs."""
    (tmp_path / "parse_ledger.json").write_text(json.dumps(
        {"records": [_record()]}))
    (tmp_path / "documents").mkdir()
    _write_w2(tmp_path / "documents" / "W2_Acme.pdf")
    (tmp_path / "result.json").write_text(json.dumps(
        _ny_result(nyc={"line_47a_nyc_resident_tax": None}, line_58=0)))
    profile = tmp_path / "taxpayer_profile.json"

    profile.write_text(json.dumps({"flags": {"nyc_resident": True}}))
    out = _run_cli(tmp_path)
    assert out.returncode == 2, out.stdout + out.stderr
    assert "line 47a" in out.stdout

    profile.write_text(json.dumps({"flags": {"nyc_resident": False}}))
    out = _run_cli(tmp_path)
    assert out.returncode == 0, out.stdout + out.stderr

    profile.write_text(json.dumps({"flags": {"nyc_resident": True}}))
    out = _run_cli(tmp_path, "--json")
    assert out.returncode == 2
    assert json.loads(out.stdout)["ny_city_and_yonkers"]


@pytest.mark.parametrize("location", ["flag", "figure", "method", "total"])
@pytest.mark.parametrize("shape", ["text", "list", "object"])
@pytest.mark.parametrize("output_args", [(), ("--json",)])
def test_ny_rejected_runtime_contents_stay_private_in_cli(
        tmp_path, location, shape, output_args):
    sentinel = "SYNTHETIC_PRIVATE_TEXT"
    invalid = {"text": sentinel, "list": [sentinel],
               "object": {"private": sentinel}}[shape]
    result = _ny_result(**_computed())
    flags = dict(_NY_FLAGS)
    if location == "flag":
        flags["nyc_resident"] = invalid
    elif location == "figure":
        result["new_york_it201"]["nyc"]["line_47a_nyc_resident_tax"] = invalid
    elif location == "method":
        result["new_york_it201"]["nyc"][
            "line_47a_nyc_resident_tax_method"] = invalid
    else:
        result["new_york_it201"]["line_58_total_city_and_yonkers"] = invalid
    (tmp_path / "parse_ledger.json").write_text(json.dumps(
        {"records": [_record()]}))
    (tmp_path / "documents").mkdir()
    (tmp_path / "documents" / "W2_Acme.pdf").write_bytes(b"%PDF-1.4\n")
    (tmp_path / "result.json").write_text(json.dumps(result))
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps({"flags": flags}))

    out = _run_cli(tmp_path, *output_args)
    assert out.returncode == 2
    assert "IT-201 line" in out.stdout
    assert sentinel not in out.stdout + out.stderr



def test_an_acknowledged_refused_household_is_not_held_to_the_engines_line():
    """AA30: a part-year City resident who acknowledged the gate's block
    prepares the City tax by hand on line 50 (IT-360.1), not 47a. Without the
    acknowledgement the line is still required."""
    flags = {"nyc_resident": True, "nyc_resident_full_year": False}
    profile = {"filing_status": "single", "flags": flags,
               "acknowledged_limitations":
                   ["ny_city_or_yonkers_household_unmodeled"]}
    result = _ny_result(nyc={"line_47a_nyc_resident_tax": None}, line_58=0)
    exempted = T._flags_for_city_and_yonkers(profile, flags)
    assert not _ny_report(result, exempted).failed
    profile["acknowledged_limitations"] = []
    assert _ny_report(result,
                      T._flags_for_city_and_yonkers(profile, flags)).failed



def test_each_received_form_clears_one_expected_entry():
    def interest(doc_id, payer):
        return _record(doc_id=doc_id, file=f"documents/{doc_id}.pdf", payer=payer,
                       form_type="1099-INT", key_boxes={"taxable_interest": 10})
    expected = {"interest_payers": [{"name": "Example Bank"}, {"name": "Example Bank"}]}
    assert T.missing_expected_forms(_ledger(interest("a", "Example Bank")), expected) == [
        ("interest reporting", "Example Bank")]
    # Matched as a whole: the short name may serve either entry, so the order of
    # the forms cannot strand the entry only the other form fits.
    expected = {"interest_payers": [{"name": "First National Bank of Omaha"},
                                    {"name": "First National Bank Alaska"}]}
    for order in (("a", "First National Bank"), ("b", "First National Bank of Omaha")), \
                 (("b", "First National Bank of Omaha"), ("a", "First National Bank")):
        received = _ledger(*(interest(doc_id, payer) for doc_id, payer in order))
        assert T.missing_expected_forms(received, expected) == []


def test_a_collectibles_count_needs_its_long_term_gain_or_loss():
    """AA122 step 2: the 28% Rate Gain Worksheet's line 1 is the collectibles
    gain or (loss) on Form 8949 Part II, and a count of marked sales prices
    nothing. The amount is recorded beside the count, signed."""
    boxes = {"capital_proceeds": 5000.0, "collectibles_transactions": 2}
    broker = _record(doc_id="broker", file="documents/broker.pdf", form_type="1099-B", key_boxes=boxes)
    with pytest.raises(T.TieOutError, match="collectibles_long_term_gain"):
        _ledger(broker)
    boxes["collectibles_long_term_gain"] = -300.0
    (record,) = _ledger(broker)
    assert dict(record.key_boxes)["collectibles_long_term_gain"] == -300.0
    # Every marked sale short-term: a recorded zero, not an absent amount.
    boxes["collectibles_long_term_gain"] = 0
    assert _ledger(broker)
    boxes["collectibles_transactions"] = -1
    with pytest.raises(T.TieOutError, match="cannot be negative"):
        _ledger(broker)


@pytest.mark.parametrize("value", ["Jane Q Sample 4471", 10 ** 400, -98765.43, float("nan")])
def test_an_unreadable_schedule_c_line_is_a_refusal_that_shows_no_value(value):
    """No intake flag: the line alone makes the sheet active. The builder prints this
    message, and `_business_return` runs before the tie-out's own error handling."""
    from agents.lib.tax_computations.federal.schedule_c import schedule_c_net

    result = {"form_1040": {}, "schedule_c": {"line_1_gross_receipts": 0, "line_6_other_income": value}}
    with pytest.raises(ValueError, match="line_6_other_income must be a finite") as caught:
        schedule_c_net(result, {})
    assert not any(part in str(caught.value) for part in ("Jane", "4471", "98765", "10000", "nan"))
    assert T._business_return([], result, {}) is True


def _one_lot(sale, row, *, net=None, line="line_2_1099b_box_b", others=(), schedule=None, boxes=None, rows=()):
    """A statement with one Form 8949 lot, and the return that files it."""
    source = _record(doc_id="statement", form_type="1099-B", file="documents/broker.pdf",
                     key_boxes={"capital_proceeds": sale["proceeds"], **(boxes or {})})
    source.update(source_sha256="a" * 64, broker_sales=[
        {"broker_account": "alpha", "sale_id": "one", "box": "B", "direct": False, "reported_basis": None, **sale}])
    row = {"broker_account": "alpha", "sale_id": "one", "box": source["broker_sales"][0]["box"],
           "proceeds": sale["proceeds"], **row}
    short = row["box"] in "AB"
    part = {line: {key: row[key] for key in ("proceeds", "cost", "adjustment", "gain")}, **(schedule or {}),
            ("line_7_net_short_term" if short else "line_15_net_long_term"): row["gain"] if net is None else net}
    name = "part_i_short_term" if short else "part_ii_long_term"
    report = T.evaluate(_ledger(source, *others), {"form_8949": {name: [row, *rows]}, "schedule_d": {name: part}},
                        ["documents/broker.pdf", *(other["file"] for other in others)])
    return [target for target in report.missing_result_targets if "Broker sales" in target]


def _proof(reference="line 1", doc_id="statement", sha256="a" * 64):
    return {"doc_id": doc_id, "sha256": sha256, "reference": reference}


def test_a_k1_or_another_form_adds_to_the_short_term_net():
    sale, row = {"proceeds": 100, "reported_basis": 60}, {"cost": 60, "adjustment": 0, "gain": 40}
    extra = {"line_4_other_forms": 25, "line_5_k1": 500, "line_6_prior_year_carryover": None}
    assert not _one_lot(sale, row, net=565, schedule=extra)
    assert "a Schedule D net differs" in _one_lot(sale, row, net=540, schedule=extra)[0]


@pytest.mark.parametrize("sale,row,line", [
    # A PFIC gain of 4,000 taxed under section 1291, not on Schedule D.
    ({"box": "D", "proceeds": 10000, "reported_basis": 6000,
      "other_adjustments": [{"code": "O", "amount": -4000, **_proof()}]},
     {"cost": 6000, "adjustment": -4000, "adjustment_code": "O", "gain": 0}, "line_8b_1099b_box_d"),
    # Basis raised by 100, a 300 loss of which 50 is a wash sale, and a code Q
    # exclusion: the codes print in alphabetical order.
    ({"box": "D", "proceeds": 1000, "reported_basis": 1200, "corrected_basis": 1300, "basis_evidence": _proof("line 2"),
      "wash_sale": 50, "other_adjustments": [{"code": "Q", "amount": -10, **_proof()}]},
     {"cost": 1200, "adjustment": -60, "adjustment_code": "BQW", "gain": -260}, "line_8b_1099b_box_d"),
    # Selling costs of 5 make the loss that the wash sale disallows, on a collectible.
    ({"box": "D", "proceeds": 100, "reported_basis": 100, "wash_sale": 5,
      "other_adjustments": [{"code": "E", "amount": -5, **_proof()}, {"code": "C", "amount": 0, **_proof("line 3")}]},
     {"cost": 100, "adjustment": 0, "adjustment_code": "CEW", "gain": 0}, "line_8b_1099b_box_d"),
])
def test_a_reviewed_form_8949_adjustment_reconciles(sale, row, line):
    assert not _one_lot(sale, row, line=line)
    unreviewed = {key: value for key, value in sale.items() if key != "other_adjustments"}
    assert re.search("a filing row differs|larger than the loss", _one_lot(unreviewed, row, line=line)[0])
    first, *rest = sale["other_adjustments"]
    for change, reason in (({"sha256": "b" * 64}, "current ledger document"), ({"code": "W"}, "other than B or W"),
                           ({"code": "BQ"}, "other than B or W")):
        changed = {**sale, "other_adjustments": [{**first, **change}, *rest]}
        assert reason in _one_lot(changed, row, line=line)[0]
        # The same code twice is one adjustment, with one total.
        changed = {**sale, "other_adjustments": [first, *rest, {**first, "amount": 0, **_proof("line 4")}]}
        reason = "code of its own"
        assert reason in _one_lot(changed, row, line=line)[0]


def test_a_noncovered_employer_lot_can_print_no_basis():
    sale = {"proceeds": 100, "corrected_basis": 90, "basis_evidence": _proof(), "employer_stock": True}
    row = {"cost": 90, "adjustment": 0, "gain": 10, "employer_stock": True, "employer_basis_increase": 90}
    boxes = {"employer_stock_basis_adjustment": 90}
    assert not _one_lot(sale, row, boxes=boxes)
    # Box A means the broker did report one.
    refused = _one_lot({**sale, "box": "A"}, row, line="line_1b_1099b_box_a", boxes=boxes)
    assert "needs the basis the broker reported" in refused[0]
    # Compensation is added to a basis, so a correction never lowers it.
    lowered = _one_lot({**sale, "reported_basis": 95}, {**row, "adjustment_code": "B", "employer_basis_increase": -5},
                       boxes=boxes)
    assert "must raise the basis" in lowered[0]


def test_a_schedule_d_in_whole_dollars_reconciles():
    sale = {"box": "D", "proceeds": 5000.4, "reported_basis": 3765.84}
    row, line = {"cost": 3765.84, "adjustment": 0, "gain": 1234.56}, "line_8b_1099b_box_d"
    assert not _one_lot(sale, row, line=line, net=1235)
    for off in (1234, 1236, 1234.5):
        assert "a Schedule D net differs" in _one_lot(sale, row, line=line, net=off)[0]
    # The row's own rounded columns foot to 1,234, a dollar under its rounded gain.
    shown = {"proceeds": 5000, "cost": 3766, "adjustment": 0}
    for gain, net in ((1234, 1234), (1235, 1235), (1234, 1235)):
        assert not _one_lot(sale, row, line=line, net=net, schedule={line: {**shown, "gain": gain}})
    for change in ({"gain": 1236}, {"gain": 1233, "cost": 3767}, {"gain": 1235, "proceeds": 5001}):
        assert "a Schedule D line differs" in _one_lot(sale, row, line=line, net=1234, schedule={line: {**shown, "gain": 0, **change}})[0]


def test_an_option_loss_prints_negative_proceeds():
    source = _record(doc_id="statement", form_type="1099-B", file="documents/broker.pdf", key_boxes={"capital_proceeds": 9700})
    lots = [{"broker_account": "alpha", "sale_id": name, "box": "B", "direct": False, "proceeds": amount, "reported_basis": cost}
            for name, amount, cost in (("stock", 10000, 8000), ("option", -300, 0))]
    source.update(source_sha256="a" * 64, broker_sales=lots)
    rows = [{key: lot[key] for key in ("broker_account", "sale_id", "box", "proceeds")}
            | {"cost": lot["reported_basis"], "adjustment": 0, "gain": lot["proceeds"] - lot["reported_basis"]} for lot in lots]
    part = {"line_2_1099b_box_b": {"proceeds": 9700, "cost": 8000, "adjustment": 0, "gain": 1700}, "line_7_net_short_term": 1700}
    report = T.evaluate(_ledger(source), {"form_8949": {"part_i_short_term": rows}, "schedule_d": {"part_i_short_term": part}},
                        ["documents/broker.pdf"])
    assert not [target for target in report.missing_result_targets if "Broker sales" in target]


def test_a_form_8949_row_with_no_lot_or_box_is_refused():
    sale, row = {"proceeds": 100, "reported_basis": 60}, {"cost": 60, "adjustment": 0, "gain": 40}
    stray = {"proceeds": 5000, "cost": 9000, "adjustment": 0, "gain": -4000}
    assert not _one_lot(sale, row, rows=[{**stray, "box": "C"}, {**stray, "box": "G", "account_id": "coins"}])
    for box in ({}, {"box": "X"}):
        assert "names no lot, digital account or box" in _one_lot(sale, row, rows=[{**stray, **box}])[0]
    assert "a filing row differs" in _one_lot(sale, row, rows=[{**stray, "box": "B"}])[0]


@pytest.mark.parametrize("form_type,asks", [("1099-K", True), ("statement", True), ("1099-DA", False),
                                            ("Consolidated 1099-DA", True)])
def test_every_statement_with_capital_receipts_lists_its_sales(form_type, asks):
    source = _record(doc_id="statement", form_type=form_type, file="documents/broker.pdf", key_boxes={"capital_proceeds": 100})
    try:
        T._broker_sales(_ledger(source), {})
    except T._SaleProblem as problem:
        assert asks and "no broker_sales list" in str(problem)
    else:
        assert not asks


def test_a_replaced_supplement_no_longer_supports_a_basis():
    sale = {"proceeds": 100, "corrected_basis": 90, "basis_evidence": _proof(doc_id="old", sha256="c" * 64)}
    row = {"cost": 90, "adjustment": 0, "gain": 10}
    old = _record(doc_id="old", form_type="statement", file="documents/old.pdf", key_boxes={})
    old.update(source_sha256="c" * 64, skipped="basis supplement")
    assert not _one_lot(sale, row, others=[old])
    old["source_form"] = {"superseded_by": "new"}
    refused = _one_lot(sale, row, others=[old])
    assert "current ledger document" in refused[0]
    assert "90" not in refused[0] and "alpha" not in refused[0]


@pytest.mark.parametrize("change,reason", [
    ({"wash_sale_disallowed": 60}, "may add"),
    ({"other_adjustments": [{"code": "Q", "amount": -5}]}, "other_adjustments needs exactly"),
    ({"other_adjustments": []}, "non-empty list"), ({"other_adjustments": {"code": "Q"}}, "non-empty list"),
    ({"corrected_basis": 90, "basis_evidence": None}, "basis_evidence needs exactly"),
    ({"corrected_basis": 90}, "go together"),
    ({"basis_evidence": _proof()}, "go together"),
])
def test_a_misspelt_sale_field_is_refused_where_it_is_written(change, reason):
    from agents.lib import parse_records

    sale = {"broker_account": "alpha", "sale_id": "one", "box": "B", "direct": False, "proceeds": 100, "reported_basis": 160}
    source = _record(doc_id="statement", form_type="1099-B", file="documents/broker.pdf", key_boxes={"capital_proceeds": 100})
    source.update(source_sha256="a" * 64, broker_sales=[sale])
    parse_records.validate(source)
    with pytest.raises(parse_records.ParseRecordError, match=reason):
        parse_records.validate({**source, "broker_sales": [{**sale, **change}]})


@pytest.mark.parametrize("field,value,reason", [
    ("broker_sales", "junk", "non-empty list"), ("broker_sales", [], "non-empty list"), ("broker_sales", [{}], "needs exactly"),
    ("digital_proceeds", -1, "nonnegative"), ("digital_proceeds", "5", "nonnegative"), ("digital_proceeds", float("nan"), "nonnegative")])
def test_broker_lists_are_checked_at_load(field, value, reason):
    source = _record(doc_id="statement", form_type="1099-B", file="documents/broker.pdf", key_boxes={"capital_proceeds": 100})
    source.update({"source_sha256": "a" * 64, field: value})
    with pytest.raises(T.TieOutError, match=reason):
        T.load_ledger(_ledger(source))


@pytest.mark.parametrize("fault", ["offset", "wash", "excess_wash", "basis", "proof", "duplicate", "term", "zeros", "nan"])
def test_broker_lot_errors_cannot_net_out(fault):
    proof = dict(doc_id="statement", reference="supplement-line-1", sha256="a" * 64)
    sales = [dict(broker_account="alpha", sale_id="one", box="A", direct=False,
                  proceeds=100, reported_basis=0, corrected_basis=105, basis_evidence=proof,
                  employer_stock=True, wash_sale=5),
             dict(broker_account="beta", sale_id="one", box="A", direct=False,
                  proceeds=100, reported_basis=90)]
    source = _record(doc_id="statement", form_type="1099-B", file="documents/broker.pdf",
                     key_boxes={"capital_proceeds": 200, "employer_stock_basis_adjustment": 105})
    source.update(source_sha256="a" * 64, broker_sales=sales)
    rows = [dict(broker_account="alpha", sale_id="one", box="A", proceeds=100, cost=0, adjustment=-100,
                 adjustment_code="BW", employer_stock=True, employer_basis_increase=105, gain=0),
            dict(broker_account="beta", sale_id="one", box="A", proceeds=100, cost=90, adjustment=0, gain=10)]
    # Disallowed loss +5 partially offsets the -105 compensation correction.
    line = dict(proceeds=200, cost=90, adjustment=-100, gain=10)
    result = dict(form_8949=dict(part_i_short_term=rows), schedule_d=dict(
        part_i_short_term=dict(line_1b_1099b_box_a=line, line_7_net_short_term=10)))

    def check():
        return T.evaluate(_ledger(source), result, ["documents/broker.pdf"])

    assert not check().failed
    if fault == "offset":
        rows[0].update(cost=1, gain=-1)
        rows[1].update(cost=89, gain=11)
    elif fault == "excess_wash":
        # Every total agrees, but a $5 loss cannot support a $6 disallowance.
        sales[0]["wash_sale"] = 6
        rows[0].update(adjustment=-99, gain=1)
        line.update(adjustment=-99, gain=11)
        result["schedule_d"]["part_i_short_term"]["line_7_net_short_term"] = 11
    elif fault == "wash":
        sales[0].pop("wash_sale")
    elif fault == "basis":
        rows[0].update(cost=105, gain=-105)
        line.update(cost=195, gain=-95)
        result["schedule_d"]["part_i_short_term"]["line_7_net_short_term"] = -95
    elif fault == "proof":
        proof["sha256"] = "b" * 64
    elif fault == "duplicate":
        sales[1].update(corrected_basis=90, basis_evidence=proof)
        rows[1].update(adjustment_code="B")
    elif fault == "term":
        sales[1]["box"] = "D"
    elif fault == "zeros":
        sales[0]["reported_basis"] = None
    else:
        sales[0]["reported_basis"] = float("nan")
    assert any("Broker sales" in target for target in check().missing_result_targets)
