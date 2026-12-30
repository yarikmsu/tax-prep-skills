"""The return holds what crypto_transactions.json says. Invented transactions and amounts only."""
import copy
import json

import pytest

from agents.lib import archive, material_evidence, tie_out
from agents.lib.tax_computations.federal import source_reconciliation as S
from tests.test_crypto_accounts import event
from tests.test_crypto_options import merged
from tests.test_crypto_reporting import BASE, TWO_SALES, _manual_block, _merged, reporting, resolved, run


def _staking(usd, **more):
    return event("A", "reward", "income", "2025-05-01", usd=usd, income_type="staking", **more)


def _sales(reward=0):
    """One lot bought for 100 and sold for 150 with no broker form, and a reward."""
    return dict(transactions=copy.deepcopy(BASE) + ([_staking(reward)] if reward else []),
                broker_reporting=reporting(received=False), specific_identification=False)


def _return(source, line_8=None):
    result = copy.deepcopy(merged(source))
    result["form_1040"]["line_8_schedule1_other"] = result["crypto_summary"]["ordinary_income"] if line_8 is None else line_8
    return result


def _stops(source, result, profile=None):
    return tie_out._crypto_import_checks(result, source, profile)


def test_an_import_that_is_on_the_return_passes():
    source = _sales(15000)
    assert _stops(source, _return(source)) == []
    assert not tie_out.evaluate([], _return(source), [], option_exercise_answer=False, specific_identification_answer=False,
                                crypto_source=source).failed


def test_a_corrected_reward_stops_the_old_return():
    source = _sales(15000)
    result = _return(source)
    source["transactions"][-1]["usd_amount"] = 35000
    summary, income = _stops(source, result)
    assert "ordinary_income" in summary and "35,000.00" in income


@pytest.mark.parametrize("change", [
    lambda t: t.append(event("A", "second", "buy", "2025-06-01", usd=10)) or t.append(event("A", "new", "sell", "2025-06-02", usd=40000)),
    lambda t: t[1].update(usd_amount=40000), lambda t: t[1].update(date="2025-04-01"), lambda t: t[1].update(txn_id="other")])
def test_a_new_or_changed_sale_stops_the_old_return(change):
    source = _sales()
    result = _return(source)
    change(source["transactions"])
    assert any("Form 8949 are not the sales" in stop for stop in _stops(source, result))


@pytest.mark.parametrize("line_8, stops", [(15000, 0), (15000.4, 0), (0, 1), (30000, 1), (-15000, 1)])
def test_the_only_schedule_1_income_is_the_reward(line_8, stops):
    source = _sales(15000)
    assert len(_stops(source, _return(source, line_8))) == stops


def _other_income(result):
    result["form_1040"].update(line_8_schedule1_other=19000, taxable_state_refund=4000)


def _workpaper(result):
    result["form_1040"]["line_8_schedule1_other"] = 22000
    result["schedule_1_other_income"] = {"computed_tax_year": 2025, "remaining_income": 15000, "gambling_income": 7000}


def _beside_a_prize(result):
    result["form_1040"]["line_8_schedule1_other"] = 16000
    result["schedule_1_support"] = {"rows": [{"line": "Line 8v", "amount": 15000, "source_ref": "summaries/crypto.json"}]}


def _business(result):
    result["form_1040"]["line_8_schedule1_other"] = 9000
    result["crypto_summary"]["ordinary_income_on_schedule_c"] = 15000
    result["schedule_c"] = {"line_1_gross_receipts": 40000, "line_31_net": 9000}


def _part_business(result):
    result["form_1040"]["line_8_schedule1_other"] = 5000
    result["crypto_summary"]["ordinary_income_on_schedule_c"] = 10000
    result["schedule_c"] = {"line_1_gross_receipts": 10000}


@pytest.mark.parametrize("place", [_other_income, _workpaper, _beside_a_prize, _business, _part_business])
def test_a_reward_beside_other_income_or_in_a_business_passes(place):
    source = _sales(15000)
    result = _return(source)
    place(result)
    assert _stops(source, result) == []


@pytest.mark.parametrize("business, receipts", [(15000, 0), (20000, 40000), (-1, 40000)])
def test_a_part_that_no_business_received_is_refused(business, receipts):
    source = _sales(15000)
    result = _return(source, 15000 - business)
    result["crypto_summary"]["ordinary_income_on_schedule_c"] = business
    result["schedule_c"] = {"line_1_gross_receipts": receipts}
    assert any("ordinary_income_on_schedule_c" in stop for stop in _stops(source, result))


def test_a_row_for_line_8v_without_the_income_is_refused():
    source = _sales()
    result = _return(source, 15000)
    result["schedule_1_support"] = {"rows": [{"line": "8v", "amount": 15000}]}
    assert any("0.00 of income for Schedule 1 line 8v" in stop for stop in _stops(source, result))


def test_a_reward_must_not_hide_a_loss_on_line_8():
    source = _sales(15000)
    result = _return(source, 1000)
    result["schedule_1_support"] = {"rows": [{"line": "8v", "amount": 15000}]}
    assert _stops(source, result) == []
    assert material_evidence.OTHER_LOSS_ITEM in material_evidence._typed_without_a_document(result, {}, [])
    assert material_evidence.OTHER_LOSS_ITEM not in material_evidence._typed_without_a_document(_return(source), {}, [])


def test_a_sale_merged_by_hand_is_not_a_difference():
    source = dict(transactions=TWO_SALES, broker_reporting=_manual_block(), specific_identification=False)
    built = resolved(run(_manual_block(), TWO_SALES))
    result = _merged(built)
    result.update(meta={"tax_year": 2025}, form_1040={"digital_asset_question": "Yes"})
    by_hand = {**built["broker_reporting"]["manual_disposals"][0]["fifo_rows"][0], "box": "K", "adjustment": 40, "gain_loss": 100}
    result["form_8949"]["part_ii_long_term"].append(by_hand)
    assert _stops(source, result) == []
    by_hand["txn_id"] = "unknown"
    assert any("Form 8949 are not the sales" in stop for stop in _stops(source, result))


@pytest.mark.parametrize("change", [{"usd_amount": 20}, {"date": "2025-01-15"}])
def test_a_changed_purchase_behind_a_sale_merged_by_hand_stops(change):
    source = dict(transactions=copy.deepcopy(TWO_SALES), broker_reporting=_manual_block(), specific_identification=False)
    built = resolved(run(_manual_block(), TWO_SALES))
    result = _merged(built)
    result.update(meta={"tax_year": 2025}, form_1040={"digital_asset_question": "Yes"})
    result["form_8949"]["part_ii_long_term"].append({**built["broker_reporting"]["manual_disposals"][0]["fifo_rows"][0], "box": "K"})
    assert _stops(source, result) == []
    source["transactions"][1].update(change)
    assert "manual_disposals" in _stops(source, result)[0]


def test_rewards_that_a_1099_misc_reports_too_are_counted_once():
    source = _sales(15000)
    result = _return(source)
    result["schedule_1_other_income"] = {"computed_tax_year": 2025, "remaining_income": 0, "miscellaneous_other_income": 15000}
    assert "do not add it again" in _stops(source, result)[0]
    result["schedule_1_support"] = {"rows": [{"line": "8v", "amount": 15000, "source_ref": "documents/misc.pdf"}]}
    assert _stops(source, result) == []
    assert material_evidence.OTHER_LOSS_ITEM not in material_evidence._typed_without_a_document(result, {}, [])
    result["schedule_1_other_income"].update(miscellaneous_other_income=0)
    assert material_evidence.OTHER_LOSS_ITEM in material_evidence._typed_without_a_document(result, {}, [])


def test_a_business_part_in_whole_dollars_passes():
    source = _sales(14999.6)
    result = _return(source, 0)
    result["crypto_summary"]["ordinary_income_on_schedule_c"] = 15000
    result["schedule_c"] = {"line_1_gross_receipts": 15000}
    assert _stops(source, result) == []


def test_the_digital_asset_answer_follows_the_transactions():
    source = _sales()
    result = _return(source)
    result["form_1040"]["digital_asset_question"] = "No"
    assert ["must be Yes" in stop for stop in _stops(source, result)] == [True]
    held = dict(source, transactions=source["transactions"][:1])  # bought and held: No is right, and Yes is not refused
    result.update(crypto_summary={}, form_8949={})
    result["crypto_summary"] = merged(held)["crypto_summary"]
    assert _stops(held, result) == []


def test_a_return_with_crypto_needs_the_file(tmp_path, capsys):
    source = _sales()
    (tmp_path / "documents").mkdir()
    flags = {"has_digital_asset_option_exercise": False, "has_crypto_specific_identification": False}
    for name, value in {"parse_ledger.json": {"records": []}, "result.json": _return(source), "crypto_transactions.json": source,
                        "taxpayer_profile.json": {"tax_year": 2025, "flags": flags}}.items():
        (tmp_path / name).write_text(json.dumps(value))
    assert tie_out._main(["--workspace", str(tmp_path)]) == 0
    (tmp_path / "crypto_transactions.json").unlink()
    capsys.readouterr()
    assert tie_out._main(["--workspace", str(tmp_path)]) == 2
    assert "crypto_transactions.json has no transactions" in capsys.readouterr().out


def test_no_import_and_lots_picked_by_the_person_are_left_alone():
    assert _stops({}, {}) == [] and _stops(None, _return(_sales())) == []
    picked = dict(_sales(), specific_identification=True)
    assert _stops(picked, {"crypto_summary": {"disposals": 3}}) == []
    assert "Ask, and correct" in _stops(picked, {}, {"flags": {"has_crypto_specific_identification": False}})[0]


@pytest.mark.parametrize("shape", [lambda rows: {"transactions": rows, "specific_identification": True}, list])
def test_rewards_are_compared_for_picked_lots_and_in_a_bare_list(shape):
    def of(usd):
        return shape([{key: value for key, value in _staking(usd).items() if key not in ("account_id", "txn_id")}])

    result = {"meta": {"tax_year": 2025}, "crypto_summary": {"ordinary_income": 15000},
              "form_1040": {"digital_asset_question": "Yes", "line_8_schedule1_other": 15000}}
    assert _stops(of(15000), result) == []
    assert "ordinary_income" in _stops(of(35000), result)[0]


def test_a_file_that_cannot_be_read_as_transactions_stops():
    for broken in ({"transactions": 5}, {"transactions": [5]}, {"transactions": [{"kind": "sell"}]}):
        assert "cannot be compared" in _stops(broken, {"meta": {"tax_year": 2025}})[0]


def test_an_old_import_without_accounts_is_held_to_its_sales_and_income():
    lots = [{k: v for k, v in row.items() if k not in ("account_id", "txn_id")} for row in BASE + [_staking(500)]]
    for row in lots:
        row["date"] = row["date"].replace("2025", "2023").replace("2024", "2022")
    source = {"transactions": lots, "specific_identification": False}
    result = {"meta": {"tax_year": 2023}, "crypto_summary": {"disposals": 1, "ordinary_income": 500, "realized_capital_gain": 1},
              "form_1040": {"digital_asset_question": "Yes", "line_8_schedule1_other": 500}}
    assert _stops(source, result) == []
    result["crypto_summary"]["disposals"] = 2
    assert "in disposals." in _stops(source, result)[0]


def test_the_archive_takes_the_transactions(tmp_path):
    (tmp_path / "result.json").write_text(json.dumps({"meta": {"tax_year": 2025}}))
    (tmp_path / "crypto_transactions.json").write_text("{}")
    assert "crypto_transactions.json" in archive.archive_year(2025, tmp_path, dry_run=True).moved
    archive.archive_year(2025, tmp_path)
    assert (tmp_path / "archive/2025/crypto_transactions.json").exists() and not (tmp_path / "crypto_transactions.json").exists()


def test_a_crypto_amount_that_is_no_number_is_no_income():
    for bad in ("15000", None, True, float("nan")):
        assert S.crypto_income_on_schedule_1({"crypto_summary": {"ordinary_income": bad}}) == 0
    assert S.crypto_income_on_schedule_1({"crypto_summary": "x"}) == S.crypto_income_on_schedule_1({}) == 0
