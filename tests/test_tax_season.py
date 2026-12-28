"""What a person who starts from an empty folder in January, with the tax forms, meets first."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from agents.lib import return_builder, rollover, tie_out
from agents.lib.secure_fs import write_secure
from agents.lib.tax_computations._shared import SCHEDULE_3A_NOTE
from agents.lib.tax_computations.federal import applicable_law
from agents.lib.tax_computations.federal.amt import compute_form_6251
from agents.lib.tax_computations.federal.ira_basis import opening_basis
from agents.lib.tax_law_fetcher import create_state_template, load_tax_law
from evals import ca_filing_2025
from tests.test_ca_540_builder import workspace
from tests.test_ca_5805_builder import priced

REPO = Path(__file__).resolve().parents[1]
SETUP = REPO / ".agents/skills/tax-setup/references"
IRS = "https://www.irs.gov/pub/irs-drop/rp-24-40.pdf"


def _fetcher(*args):
    return subprocess.run([sys.executable, "agents/lib/tax_law_fetcher.py", *map(str, args)], cwd=REPO,
                          capture_output=True, encoding="utf-8")


def _words(path):
    return " ".join(path.read_text(encoding="utf-8").split())


@pytest.fixture
def cache(tmp_path):
    assert _fetcher("create", 2025, tmp_path).returncode == 0
    return tmp_path


def _set_many(workspace, rows, year=2025):
    listed = workspace / "figures.json"
    listed.write_text(json.dumps(rows), encoding="utf-8")
    return _fetcher("set-many", listed, "--year", year, "--workspace", workspace)


def test_a_list_of_figures_is_written_with_a_source_for_each(cache):
    done = _set_many(cache, [
        {"path": "federal.filing_statuses.single.standard_deduction", "value": 15750, "source": "https://www.irs.gov/irb/2025-45_IRB"},
        {"path": "federal.capital_gains_rates.zero_pct_limit.single", "value": 48350, "source": IRS}])
    assert done.returncode == 0, done.stderr
    law = load_tax_law(2025, str(cache))
    assert law["federal"]["filing_statuses"]["single"]["standard_deduction"] == 15750
    assert law["federal"]["capital_gains_rates"]["zero_pct_limit"]["single"] == 48350
    dated = law["_provenance"]["federal.capital_gains_rates.zero_pct_limit.single"]
    assert dated["source"] == IRS and dated["applies_to"] == 2025


def test_a_figure_for_another_period_says_so(cache):
    row = {"path": "federal.historical_top_rate.2023", "value": 0.37, "source": IRS}
    assert _set_many(cache, [row | {"applies_to": 2022}]).returncode == 1
    for written in ("2023", 2023):  # `set` takes the year from the command line, as text
        done = _set_many(cache, [row | {"applies_to": written}])
        assert done.returncode == 0, done.stderr


def test_a_refused_figure_is_named_and_does_not_hide_the_others(cache):
    done = _set_many(cache, [
        {"path": "federal.filing_statuses.single.standard_deduction", "value": 15750, "source": "https://www.nerdwallet.com/x"},
        {"path": "federal.capital_gains_rates.zero_pct_limit.single", "value": 48350, "source": IRS},
        {"path": "federal.capital_gains_rates.fifteen_pct_limit.single", "value": 533400}])
    assert done.returncode == 1
    assert "federal.filing_statuses.single.standard_deduction" in done.stderr and "authoritative" in done.stderr
    assert "federal.capital_gains_rates.fifteen_pct_limit.single" in done.stderr and "1 of 3 figures written" in done.stdout
    law = load_tax_law(2025, str(cache))["federal"]
    assert law["filing_statuses"]["single"]["standard_deduction"] is None
    assert law["capital_gains_rates"]["zero_pct_limit"]["single"] == 48350


def test_figures_for_another_year_are_refused(cache):
    done = _set_many(cache, [{"path": "federal.capital_gains_rates.zero_pct_limit.single", "value": 48350, "source": IRS}], year=2024)
    assert done.returncode == 1 and "0 of 1 figures written" in done.stdout


@pytest.mark.parametrize("text", ["{}", "[]", "[1]", "not json"])
def test_a_list_that_cannot_be_read_is_one_plain_line(cache, text):
    listed = cache / "figures.json"
    listed.write_text(text, encoding="utf-8")
    done = _fetcher("set-many", listed, "--year", 2025, "--workspace", cache)
    assert done.returncode == 1 and "Traceback" not in done.stderr and "Error" in done.stderr


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_lists_the_commands(flag):
    done = _fetcher(flag)
    assert done.returncode == 0 and "set-many" in done.stdout and "freshness" in done.stdout


def test_a_filing_status_with_another_spelling_is_told_the_spelling():
    with pytest.raises(ValueError, match="Single, MFJ, MFS, HoH or QSS"):
        opening_basis({"filing_status": "single"})


@pytest.mark.parametrize("status", ["HoH", "HOH", "Single"])
def test_next_year_takes_over_the_ira_basis_of_each_spelling(status):
    prior = rollover.PriorReturn(2025, {"form_8606": {"basis_remaining": 4000}}, {"filing_status": status})
    current = rollover.CurrentState({}, {"filing_status": status, "prior_year": {}}, {})
    assert rollover._ira_changes(prior, current)[0].prior_value == 4000


def test_a_worksheet_that_the_final_check_wants_is_asked_for_at_once(tmp_path):
    for name in ("result.json", "taxpayer_profile.json", "tax_law_2025.json", "form_6251.md"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    said = {}
    for extra in ((), ("--input", "form_6251.md")):
        done = subprocess.run([sys.executable, "-m", "agents.lib.material_evidence", "--workspace", str(tmp_path), "--id", "input.amt",
                               "--label", "AMT", "--outcome", "computed", "--input", "result.json", "--input", "taxpayer_profile.json",
                               "--input", "tax_law_2025.json", *extra], cwd=REPO, capture_output=True, encoding="utf-8")
        assert done.returncode == 0, done.stderr
        said[bool(extra)] = done.stderr
    assert "reviewed worksheet" in said[False] and said[True] == ""


def test_the_california_screen_is_box_c_and_not_the_lower_total_income_figure():
    """2025 Form 540 instructions, line 61, Box C: Form 540 line 17 over $347,808, $463,745 or $231,868."""
    source = (REPO / "evals/ca_filing_2025.py").read_text(encoding="utf-8")
    row = re.search(r'"state\.amt_screening", dict\(zip\(STATUSES, \(([^)]*)\)', source)
    assert row and [int(n) for n in row[1].split(",")] == [347808, 463745, 231868, 347808, 463745]
    assert ca_filing_2025.STATUSES == ("single", "mfj", "mfs", "hoh", "qss")
    assert "Box C" in _words(SETUP / "tax-law-state.md")


def test_the_guides_say_what_a_first_reader_had_to_find_out():
    fetch, interview = (" ".join(_words(SETUP / name) for name in names) for names in (
        ("tax-law-fetch.md", "tax-law-state.md"), ("interview.md", "interview-income.md")))
    assert '{"min": 99951, "max": 100001, "tax": {"single": 5736' in fetch, "the shape of a California table row"
    assert "set-many" in fetch and "https://www.ftb.ca.gov/forms/{year}/{year}-540-booklet.html" in fetch
    assert "INCOMPLETE" in fetch.split("Medicare IRMAA {year}")[1].split("- Search:")[0]
    assert "`Single`, `MFJ`, `MFS`, `HoH` or `QSS`" in interview
    for key in ("current_tax_components_confirmed", "section_453a_interest", "accumulation_distribution_tax", "withholding_method"):
        assert f"`{key}`" in interview, key
    assert "CA's own AMT (Schedule P) is NOT computed" not in interview
    assert "the year of the forms" in _words(REPO / "docs/START-HERE.md")


def test_a_zero_california_penalty_does_not_read_like_one():
    profile, result, cache = priced()
    owed = return_builder.build_california(result, cache, [], profile)
    profile["ca_5805"]["prior_return"].update(tax=0, agi=0)
    none = return_builder.build_california(result, cache, [], profile)
    assert owed["line_113"] > 0 and "penalty computed" in owed["line_113_note"]
    assert none["line_113"] == 0 and "no FTB5805 penalty" in none["line_113_note"]


def test_the_federal_amt_note_sends_a_californian_to_the_state_worksheet():
    notes = " ".join(compute_form_6251(100000, "Single", 2025, 17000, exemption=88100, phaseout_start=626350,
                                       rate_28_breakpoint=239100, standard_deduction_taken=15750)["notes"])
    assert "Schedule P" in notes and "NOT computed" not in notes


ZERO, FIFTEEN = "federal.capital_gains_rates.zero_pct_limit.single", "federal.capital_gains_rates.fifteen_pct_limit.single"


def test_two_readings_of_one_figure_are_both_refused(cache):
    done = _set_many(cache, [{"path": ZERO, "value": 48350, "source": IRS}, {"path": FIFTEEN, "value": 533400, "source": IRS},
                             {"path": ZERO, "value": 47025, "source": IRS}])
    assert done.returncode == 1 and "1 of 3 figures written" in done.stdout
    assert "row 1" in done.stderr and "row 3" in done.stderr and "more than once" in done.stderr
    limits = load_tax_law(2025, str(cache))["federal"]["capital_gains_rates"]
    assert limits["zero_pct_limit"]["single"] is None and limits["fifteen_pct_limit"]["single"] == 533400


def test_a_list_cannot_blank_the_state_figures(cache):
    template = create_state_template("CA", 2025)
    ftb = "https://www.ftb.ca.gov/forms/2025/2025-540-booklet.html"
    assert _fetcher("set", "state", json.dumps(template), "--source", ftb, "--year", 2025, "--workspace", cache).returncode == 0
    assert _set_many(cache, [{"path": "state.standard_deduction.single", "value": 5706, "source": ftb}]).returncode == 0
    done = _set_many(cache, [{"path": "state", "value": template, "source": ftb}])
    assert done.returncode == 1 and "Leave this row out" in done.stderr
    assert load_tax_law(2025, str(cache))["state"]["standard_deduction"]["single"] == 5706


def test_a_whole_block_cannot_replace_a_figure_that_is_already_there(cache):
    block = {"path": "federal.capital_gains_rates.zero_pct_limit", "value": {"single": 48350, "mfj": 96700, "mfs": 48350, "hoh": 64750}, "source": IRS}
    done = _set_many(cache, [{"path": ZERO, "value": 48000, "source": IRS}, block])
    assert done.returncode == 1 and "row 2" in done.stderr and "replace" in done.stderr
    alone = _set_many(cache, [block])  # the guide says to send only the refused rows again
    assert alone.returncode == 1 and "replace" in alone.stderr
    assert load_tax_law(2025, str(cache))["federal"]["capital_gains_rates"]["zero_pct_limit"]["single"] == 48000


def test_a_block_and_then_one_figure_of_it_from_another_page(cache):
    block = {"path": "federal.capital_gains_rates.zero_pct_limit", "value": {"single": 48350, "mfj": 96700, "mfs": 48350, "hoh": 64750}, "source": IRS}
    done = _set_many(cache, [block, {"path": ZERO.replace("single", "hoh"), "value": 64800, "source": IRS}])
    assert done.returncode == 0, done.stderr


def _option_return(california, federal, records, difference):
    profile, result, cache = priced()
    result["form_6251"] = {"iso_bargain_element": federal}
    result["california_540"]["schedule_p"] = {"iso_bargain_element": california, "iso_california_difference": difference}
    ledger = [tie_out.LedgerRecord("d1", "3921.pdf", "3921", "Acme", "primary", (("iso_bargain", records),), None)] if records else []
    return result, cache, ledger, profile


@pytest.mark.parametrize("california, federal, records, difference, stops", [
    (0, 200000, 200000, None, True),       # the template's zero: no California AMT, and no word about it
    (0, 200000, 0, None, True),            # the spread was given in words, with no Form 3921
    (0, 0, 200000, None, True),
    (200000, 0, 0, None, True),
    (200000, 0, 200000, None, True),
    (200000, 200000, 200000, None, False),
    (150000, 200000, 200000, -50000, False),  # a California qualified option, reviewed
    (150000, 500000, 500000, -50000, True),   # one more Form 3921 after that review
    (0, 200000, 200000, -50000, True),
    (150000, 200000, 200000, True, True),
    (12346, 12346, 12345.67, None, False),    # the tie-out lets whole dollars stand beside cents
    (12340, 12346, 12345.67, None, True),
    (0, 0, 0, None, False),
    (0, None, 0, None, False),                # no options, and the federal field was left empty
])
def test_the_california_check_needs_the_option_spread_of_the_federal_one(california, federal, records, difference, stops):
    inputs = _option_return(california, federal, records, difference)
    if stops:
        with pytest.raises(return_builder.Blocked, match="ISO"):
            return_builder.build_california(*inputs)
    else:
        assert return_builder.build_california(*inputs)["schedule_p"]["iso_bargain_element"] == california


def test_a_late_form_3921_does_not_stop_the_first_build(tmp_path, capsys):
    """Step 6.5 needs line 15 of that build, so only the final check may stop on the spread."""
    folder = workspace(tmp_path)
    assert return_builder._main(["--workspace", str(folder)]) == 0
    ledger = json.loads((folder / "parse_ledger.json").read_text())
    write_secure(folder / "documents/3921.pdf", b"%PDF synthetic option form")
    ledger["records"][0]["key_boxes"]["wages"] = 120000
    ledger["records"].append({"doc_id": "option", "file": "documents/3921.pdf", "form_type": "3921", "payer": "Synthetic payer",
                              "person": "primary", "key_boxes": {"iso_bargain": 200000}})
    write_secure(folder / "parse_ledger.json", json.dumps(ledger))
    capsys.readouterr()
    assert return_builder._main(["--workspace", str(folder)]) == 0
    assert "ISO spread" in capsys.readouterr().err
    assert json.loads((folder / "result.json").read_text())["form_1040"]["line_1a_wages"] == 120000
    assert return_builder._main(["--workspace", str(folder), "--check"]) == 2
    assert "ISO spread" in capsys.readouterr().err


@pytest.mark.parametrize("status", [None, "Single"])  # setup records California's status when it asks for it
def test_the_federal_lines_come_out_before_california_is_started(tmp_path, capsys, status):
    """Step 10 works out California from lines that the build after Step 5 writes."""
    folder = workspace(tmp_path)
    result = json.loads((folder / "result.json").read_text())
    template = json.loads((REPO / "agents/templates/result_template.json").read_text(encoding="utf-8"))
    result["california_540"] = template["california_540"] | {"ca_filing_status": status}
    write_secure(folder / "result.json", json.dumps(result))
    assert return_builder._main(["--workspace", str(folder)]) == 0
    built = json.loads((folder / "result.json").read_text())
    assert built["form_1040"]["line_1a_wages"] == 100000 and built["form_1040"]["line_16_tax"] > 0
    assert built["california_540"] == result["california_540"]
    assert "Form 540 is not built yet" in capsys.readouterr().err
    assert return_builder._main(["--workspace", str(folder), "--check"]) == 2, "an unbuilt California return is never finished"


@pytest.mark.parametrize("fields", [{"ca_filing_status": None, "ca_deduction_method": None, "ca_preference_adjustments_confirmed": False},
                                    {"line_40": 0, "ca_filing_status": "MFJ"}])
def test_a_california_return_with_work_in_it_is_never_skipped(tmp_path, fields):
    folder = workspace(tmp_path)
    assert return_builder._main(["--workspace", str(folder)]) == 0
    result = json.loads((folder / "result.json").read_text())
    result["california_540"] |= fields
    write_secure(folder / "result.json", json.dumps(result))
    assert return_builder._main(["--workspace", str(folder)]) == 2


def test_the_last_check_asks_for_no_figure_that_only_the_planners_read():
    law = {"tax_year": 2025, "state": create_state_template("CA", 2025)}
    profile = {"tax_year": 2025, "filing_status": "MFJ", "address": {"state": "CA"}}
    fields, _ = applicable_law._state_figures({}, profile, law, 2025, "mfj")
    assert "state.amt.exemption.mfj" in fields and not any(field.startswith("state.amt_screening") for field in fields)


@pytest.mark.parametrize("filled, named", [
    ({"ca_deduction_method": "standard"}, "Schedule P Part I"), ({"ca_deduction": 5706}, "Schedule P Part I"),
    ({"ca_preference_adjustments": 0}, "Schedule P Part I"), ({"ca_preference_adjustments_confirmed": True}, "deduction"),
    ({"schedule_ca_adjustments": {"additions": 0, "subtractions": 100}}, "Schedule P Part I"),
    ({"ca_filing_status": "MFJ"}, "different CA filing status")])
def test_an_unfinished_step_10_is_named_and_not_skipped(tmp_path, capsys, filled, named):
    folder = workspace(tmp_path)
    result = json.loads((folder / "result.json").read_text())
    template = json.loads((REPO / "agents/templates/result_template.json").read_text(encoding="utf-8"))
    result["california_540"] = template["california_540"] | {"ca_filing_status": "Single"} | filled
    write_secure(folder / "result.json", json.dumps(result))
    assert return_builder._main(["--workspace", str(folder)]) == 2
    assert named in capsys.readouterr().err


@pytest.mark.parametrize("names, code", [(("summaries/*.md", "answers.md"), 0), (("summaries/*.csv",), 1)])
def test_a_quoted_pattern_means_files_of_the_workspace(tmp_path, names, code):
    """The shell looks for `summaries/*.md` in the toolkit's folder, where there is none."""
    tmp_path /= "Taxes [2025]"
    (tmp_path / "summaries").mkdir(parents=True)
    files = [tmp_path / "summaries/a.md", tmp_path / "summaries/b.md", tmp_path / "answers.md"]
    for file in files:
        file.write_text("x", encoding="utf-8")
        file.chmod(0o644)
    done = subprocess.run([sys.executable, "-m", "agents.lib.secure_fs", *names], cwd=REPO, capture_output=True, encoding="utf-8",
                          env=os.environ | {"TAX_WORKSPACE": str(tmp_path)})
    assert done.returncode == code, done.stderr
    if not code and os.name == "posix":
        assert {file.stat().st_mode & 0o777 for file in files} == {0o600}


def test_the_parse_guide_quotes_that_pattern():
    assert "secure_fs 'summaries/*.md' result.json" in _words(REPO / ".agents/skills/tax-parse/SKILL.md")


@pytest.mark.parametrize("key, real", [("line_19_child_tax_credit", "line_19_ctc"), ("line_12_deduction", "line_12_standard_deduction"),
                                       ("line_30_refundable_adoption_credit", None), ("line_1c_unreported_tips", None), ("line_13_qbi_deduction", "line_13a_qbi_deduction"),
                                       ("line_35_refund", "line_35a_refund"), ("line_12a_standard_deduction", "line_12_standard_deduction"),
                                       ("line_24a_total_tax", "line_24_total_tax")])
def test_an_amount_on_a_line_that_the_form_does_not_have_is_named(tmp_path, capsys, key, real):
    """A live run typed `line_19_child_tax_credit`: the build went on and showed 13,386 owed in place of a 6,340 refund."""
    folder = workspace(tmp_path)
    assert return_builder._main(["--workspace", str(folder)]) == 0
    before = (folder / "result.json").read_bytes()
    for value, code in ((4400, 2), ("4400", 2), (0, 0), (None, 0)):
        result = json.loads(before)
        result["form_1040"][key] = value
        write_secure(folder / "result.json", json.dumps(result))
        for option in ([], ["--check"]):
            capsys.readouterr()
            assert return_builder._main(["--workspace", str(folder), *option]) == code
            told = capsys.readouterr()
            assert (key in told.err + told.out) is bool(code)
            assert not code or (real or "has no field for it") in told.err + told.out


@pytest.mark.parametrize("typed", ["line_13a_schedule_1a_deductions", "line_13b_qbi_deduction", "line_13a_other"])
def test_a_line_that_the_2026_form_renumbered_is_not_sent_to_the_wrong_one(typed):
    """The 2026 form prints Schedule 1-A on 13a and QBI on 13b. The fields keep the numbers of 2025."""
    lines = json.loads((REPO / "agents/templates/result_template.json").read_text(encoding="utf-8"))["form_1040"]
    with pytest.raises(return_builder.Blocked) as stop:
        return_builder._check_components(lines | {typed: 6000})
    named = {field for field in ("line_13a_qbi_deduction", "line_13b_schedule_1a_deductions") if field in str(stop.value)}
    assert named == {"line_13a_schedule_1a_deductions": {"line_13b_schedule_1a_deductions"}, "line_13b_qbi_deduction": {"line_13a_qbi_deduction"},
                     "line_13a_other": {"line_13a_qbi_deduction", "line_13b_schedule_1a_deductions"}}[typed]


def test_every_guide_to_unreported_tips_says_where_the_return_is_finished():
    """Form 4137 puts them on line 1c, which has no field here: the build stops on it."""
    from agents.lib.capabilities import RULES
    texts = [_words(REPO / ".agents/skills" / name) for name in ("tax-compute/references/taxable-income.md",
             "tax-parse/references/tips-overtime.md", "tax-setup/references/interview-income.md")]
    texts.append(next(rule.note for rule in RULES if rule.rule_id == "unreported_allocated_tips"))
    assert all("no field for line 1c, so finish this return in tax software" in text for text in texts)


def test_no_guide_opens_a_taxpayer_file_in_the_toolkits_folder():
    """With TAX_WORKSPACE set, the toolkit's folder holds none of them."""
    for guide in sorted((REPO / ".agents/skills").rglob("*.md")):
        assert not re.search(r"""open\(['"](?!/)""", guide.read_text(encoding="utf-8")), guide


def test_the_guides_name_what_two_live_runs_got_wrong():
    fetch = _words(REPO / ".agents/skills/tax-setup/references/tax-law-fetch.md")
    assert "Rev. Proc. 2024-40 prints a 2025 standard deduction that a later law raised" in fetch
    assert "run the builder again" in _words(REPO / ".agents/skills/tax-compute/references/finalize.md")


def test_the_check_asks_who_may_have_the_refund_of_a_credit():
    """With nothing written down, the reader called a 2026 return right in 5 of 5 runs whose refund can be 2,137 too high."""
    guide = _words(REPO / ".agents/skills/tax-verify/SKILL.md")
    assert 'a US citizen, a US national or a "qualified alien"' in guide and "Write only yes or no, never the kind of visa." in guide
    for note in (guide, SCHEDULE_3A_NOTE):
        assert "a permanent resident, a refugee or a person with asylum" in note and "on a joint return" in note.lower() and "above the total tax" in note


def test_one_read_shows_a_whole_guide():
    """An agent reads a file up to about 25,000 tokens, which was 52,000 bytes of these guides, and gets no error for the rest.

    Four guides were longer: a live run never saw Schedule A, which stood after the cut. Split a guide that grows; do not shorten its rules.
    """
    guides = list((REPO / ".agents/skills").rglob("*.md"))
    assert len(guides) > 20
    assert not {str(guide.relative_to(REPO)) for guide in guides if guide.stat().st_size > 50_000}
