"""Form 1040 lines 1-24, derived rather than transcribed (V1, first slice).

The 1040's own arithmetic had no check anywhere: `tie_out` proves each document
reached a line and `capabilities` proves the engine can model the situation, but
nothing recomputed line 9 from its eight terms or line 24 from lines 22 and 23.
The agent did that in prose, and the skill's reference file carries a written
warning about forgetting line 6b — a warning that exists because a human is
doing the sum.

What these pin is the three properties that make deriving it worth anything:

1. **The derived lines reproduce the HAND-COMPUTED golden**, from the components
   alone, end to end through the eval fixture's own documents and law. That is
   the acceptance test for the whole slice: a builder scored against the old
   agent's output would only prove it copied the old agent.
2. **The line between a derived line and a component is DECLARED**, and covers
   the form. A field that is neither is a field nobody owns.
3. **Out of scope REFUSES.** A PFIC fund moves amounts out of lines 3a and 3b
   after the broker reported them; building those lines from the ledger would
   restore exactly the qualified treatment §1291 forbids.
"""

import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agents.lib import parse_records as PR  # noqa: E402
from agents.lib import receipt as RC  # noqa: E402
from agents.lib import return_builder as RB  # noqa: E402
from agents.lib import tie_out as T  # noqa: E402
from evals.fixture import _document  # noqa: E402
from tests.filing_law import (  # noqa: E402
    TABLE_ENDING_AT_FIVE,
    TY2025_BRACKET_TOPS,
    TY2025_TAX_TABLE,
    write_synthetic_filing_inputs,
    write_synthetic_filing_law,
)

GOLDEN_DIR = REPO / "evals" / "goldens" / "ca_mfj_2026"


def _law():
    """A minimal but complete federal block: round brackets, one status, and a
    Tax Table ending at $5, so the line 16 these cases pin is the bracket tax
    (the table's own cases use the TY2025 table)."""
    return {
        "federal": {
            "filing_statuses": {
                "mfj": {"standard_deduction": 30000,
                        "brackets": [{"rate": 0.10, "min": 0, "max": 20000},
                                     {"rate": 0.20, "min": 20000, "max": None}]},
            },
            "capital_gains_rates": {
                "zero_pct_limit": {"mfj": 90000},
                "fifteen_pct_limit": {"mfj": 550000},
            },
            "tax_table": json.loads(json.dumps(TABLE_ENDING_AT_FIVE)),
            "niit": {"rate": 0.038, "threshold": {"single": 200000, "mfj": 250000, "mfs": 125000}},
        },
    }


def _ty2025_table():
    """A copy of the printed TY2025 Tax Table (tests/filing_law.py)."""
    return json.loads(json.dumps(TY2025_TAX_TABLE))


def _template_1040():
    """The shipped `form_1040`, zeros and all.

    Tests start from it rather than from the two or three lines each one cares
    about, because a COMPONENT the builder cannot find is now a refusal: an
    absent line is a line nobody has decided, and reading it as zero drops that
    income out of every total below it. `tax-setup` copies this template into
    every workspace, so a complete section is the state a real run is in.
    """
    doc = json.loads(
        (REPO / "agents" / "templates" / "result_template.json").read_text(
            encoding="utf-8"))["form_1040"]
    return {k: v for k, v in doc.items() if not k.startswith("_")}


def _workspace(tmp_path, form_1040=None, *, records=(), law=None, extra=None,
               schedule_d=None, name="ws"):
    """A workspace the builder will read.

    `schedule_d` is a `(net_short, net_long)` pair. Line 7 is cross-checked
    against Schedule D, so a case that sets one must set the other — and it
    defaults to a long-term net EQUAL to line 7, which is what makes every case
    that does not care about Schedule D consistent without saying so.
    """
    ws = tmp_path / name
    (ws / "documents").mkdir(parents=True)
    (ws / "summaries").mkdir()
    lines = _template_1040()
    lines.update(form_1040 or {})
    net_st, net_lt = schedule_d if schedule_d else (0, lines["line_7_capital_gain"])
    result = {"meta": {"tax_year": 2026, "filing_status": "MFJ"},
              "form_1040": lines,
              "schedule_d": {
                  "part_i_short_term": {"line_7_net_short_term": net_st},
                  "part_ii_long_term": {"line_15_net_long_term": net_lt}}}
    result.update(extra or {})
    (ws / "result.json").write_text(json.dumps(result), encoding="utf-8")
    (ws / "taxpayer_profile.json").write_text(
        json.dumps({"filing_status": "MFJ", "tax_year": 2026}), encoding="utf-8")
    (ws / "tax_law_2026.json").write_text(
        json.dumps(law if law is not None else _law()), encoding="utf-8")
    for i, key_boxes in enumerate(records):
        document = f"doc{i}.pdf"
        (ws / "documents" / document).write_bytes(b"%PDF-1.4 synthetic\n")
        PR.write_record(ws, {"doc_id": f"d{i}", "file": f"documents/{document}",
                             "form_type": "synthetic information return", "payer": "synthetic",
                             "person": "primary", "key_boxes": key_boxes})
    PR.write_ledger(ws)
    return ws


def _build(ws):
    result, profile, ledger, tax_law, _bytes = RB.load(ws)
    return result, RB.build(result, tax_law, ledger,
                            RB._filing_status(profile, result), profile)


class TestItReproducesTheHandComputedGolden:
    """The acceptance test for the slice.

    `evals/goldens/ca_mfj_2026` is derived from IRS worksheets in
    `derivation.md`, not captured from a run — which is the only reason it can
    score a builder at all. Feed this module the fixture's documents and the
    fixture's law, strip every derived line from the golden so nothing is
    copied, and require it to put all of them back.
    """

    # The documents each case's ledger records. `zero_income` has none, and that
    # is the point of running this class over it: a builder is asked to derive
    # twenty-four lines from an EMPTY intake, which is where "absent is not
    # zero" and "zero is not absent" are the same code path read two ways.
    _RECORDS = {
        "ca_mfj_2026": {
            "W2_Acme.pdf": ("w2", "W-2",
                            {"wages": 185000.0, "federal_withholding_w2": 28000.0}),
            "1099INT_Meridian.pdf": ("int", "1099-INT", {"taxable_interest": 1200.0}),
            "1099DIV_Northgate.pdf": ("div", "1099-DIV",
                                      {"ordinary_dividends": 3000.0,
                                       "qualified_dividends": 2600.0}),
            "1099B_Northgate.pdf": ("b", "1099-B", {"capital_proceeds": 22000.0}),
        },
        "zero_income": {},
    }
    _GOLDEN_OF = {"ca_mfj_2026": "ca_mfj_2026", "zero_income": "zero_income_2026"}

    def _fixture_workspace(self, tmp_path, case="ca_mfj_2026"):
        sys.path.insert(0, str(REPO))
        from evals import fixture as F
        ws = tmp_path / "fixture"
        F.build_workspace(ws, case)
        for name, (doc_id, form, key_boxes) in self._RECORDS[case].items():
            PR.write_record(ws, {"doc_id": doc_id, "file": f"documents/{name}",
                                 "form_type": form, "payer": "synthetic",
                                 "person": "joint", "key_boxes": key_boxes})
        PR.write_ledger(ws)
        golden = json.loads(
            (REPO / "evals" / "goldens" / self._GOLDEN_OF[case]
             / "golden_result.json").read_text(encoding="utf-8"))
        components = json.loads(json.dumps(golden))
        for field in RB.DERIVED_FIELDS:
            components["form_1040"].pop(field, None)
        (ws / "result.json").write_text(json.dumps(components, indent=2),
                                        encoding="utf-8")
        return ws, golden

    @pytest.mark.parametrize("case", ["ca_mfj_2026", "zero_income"])
    def test_every_derived_line_comes_back_at_the_golden_figure(self, tmp_path, case):
        """Over BOTH goldens. This class is the only thing in the repo that
        re-prices a golden through the builder, and it was pinned to the first
        one — so seventeen of eighteen mutations of the second left every test
        that reads it green."""
        ws, golden = self._fixture_workspace(tmp_path, case)
        _, derived = _build(ws)
        assert derived == {f: golden["form_1040"][f] for f in derived}

    @pytest.mark.parametrize("case", ["ca_mfj_2026", "zero_income"])
    def test_it_puts_back_every_line_it_stripped(self, tmp_path, case):
        """A builder that quietly derived FEWER lines would pass the test above
        on the ones it kept. The two together are what make it total."""
        ws, golden = self._fixture_workspace(tmp_path, case)
        _, derived = _build(ws)
        assert set(derived) == set(RB.DERIVED_FIELDS)
        assert RB.DERIVED_FIELDS <= set(golden["form_1040"])

    def test_the_worksheet_and_not_the_brackets_priced_this_return(self, tmp_path):
        """The golden's own point: ordinary income (155,100) is already above
        the MFJ 0% breakpoint, so none of the 9,600 preferential stack is at 0%
        and the worksheet's 34,122 beats a straight bracket run's 34,794. A
        builder that fell through to `compute_bracket_tax` would produce the
        higher figure, which is the direction that looks conservative and is
        still wrong."""
        ws, _ = self._fixture_workspace(tmp_path)
        _, derived = _build(ws)
        from agents.lib.tax_computations import compute_bracket_tax
        result, _p, _l, tax_law, _b = RB.load(ws)
        brackets = tax_law["federal"]["filing_statuses"]["mfj"]["brackets"]
        straight, _ = compute_bracket_tax(derived["line_15_taxable_income"], brackets)
        assert derived["line_16_tax"] == 34122.0
        assert round(straight, 2) == 34794.0

    @pytest.mark.parametrize("case", ["ca_mfj_2026", "zero_income"])
    def test_the_cli_writes_the_stripped_return_back_to_the_golden(self, tmp_path, case):
        ws, golden = self._fixture_workspace(tmp_path, case)
        # This golden covers Form1040 TY2026, not an unreviewed Form540.
        # Exercise the federal CLI in isolation; CA's own suite proves the
        # TY2026 refusal and its separately reviewed TY2025 arithmetic.
        result = json.loads((ws / "result.json").read_text())
        result.pop("california_540", None)
        (ws / "result.json").write_text(json.dumps(result))
        profile = json.loads((ws / "taxpayer_profile.json").read_text())
        profile["address"]["state"] = "TX"
        (ws / "taxpayer_profile.json").write_text(json.dumps(profile))
        assert RB._main(["--workspace", str(ws)]) == 0
        written = json.loads((ws / "result.json").read_text(encoding="utf-8"))
        assert written["form_1040"] == golden["form_1040"]


class TestTheSliceBoundaryIsDeclaredAndCoversTheForm:
    """A field that is neither derived nor a declared component is one nobody
    owns — and the way a new line ends up silently outside every check."""

    def _template_1040(self):
        return json.loads(
            (REPO / "agents" / "templates" / "result_template.json").read_text(
                encoding="utf-8"))["form_1040"]

    def test_every_slice_field_exists_in_the_template(self):
        fields = {k for k in self._template_1040() if not k.startswith("_")}
        assert RB.SLICE_FIELDS <= fields, RB.SLICE_FIELDS - fields

    def test_every_numbered_template_line_is_inside_the_boundary(self):
        """The other direction, which is the one that catches an ADDED line.
        Parsed from the field NAME rather than listed again: `line_<n>` is the
        form's own numbering, and a new `line_20b_...` lands inside the
        boundary without anybody remembering to add it here."""
        outside = {f for f in self._template_1040()
                   if f.startswith("line_") and f not in RB.SLICE_FIELDS}
        assert not outside, f"1040 lines outside the boundary: {sorted(outside)}"

    def test_the_1040_fields_that_are_NOT_numbered_lines_stay_outside(self):
        """`schedule_e_k1_income` is /tax-ptet's phantom-income base and
        `schedule_3_line_11_excess_ss` is a persisted audit trail for a figure
        that flows into line 31 — neither is a box on the form, so neither is a
        line this module owns or requires."""
        for field in ("schedule_e_k1_income", "schedule_3_line_11_excess_ss",
                      "digital_asset_question"):
            assert field in self._template_1040()
            assert field not in RB.SLICE_FIELDS

    def test_derived_and_component_partition_the_slice(self):
        assert RB.DERIVED_FIELDS | RB.COMPONENT_FIELDS == RB.SLICE_FIELDS
        assert not (RB.DERIVED_FIELDS & RB.COMPONENT_FIELDS)

    def test_the_judgement_lines_are_components(self):
        """Named individually because this is the product decision, not an
        implementation detail: whether a distribution is taxable, whether to
        itemize, what the CTC worksheet allows. If one of these ever becomes
        derived it must be a deliberate edit here."""
        for field in ("line_4b_taxable_ira", "line_5b_taxable_pensions",
                      "line_6b_taxable_ss", "line_7_capital_gain",
                      "line_8_schedule1_other", "line_10_adjustments",
                      "line_12_standard_deduction", "line_13a_qbi_deduction",
                      "line_19_ctc", "line_20_schedule3_line8",
                      "line_23_other_taxes"):
            assert field in RB.COMPONENT_FIELDS, field

    def test_line_1z_sums_every_line_1_field_the_schema_has(self):
        """1z is the sum of lines 1a THROUGH 1h. The template models only two of
        the eight today; listing those two by hand would leave a third silently
        out of the total on the day somebody adds it, which is the failure this
        module exists to stop, one level up."""
        template = {k for k in self._template_1040() if not k.startswith("_")}
        expected = {f for f in template
                    if f.startswith("line_1") and f != "line_1z_total_wages"
                    and not f[len("line_1")].isdigit()}
        assert set(RB._LINE_1Z_TERMS) == expected
        assert "line_1a_wages" in expected and "line_1h_other_earned_income" in expected

    def test_the_ledger_lines_are_read_out_of_the_gates_own_table(self):
        """Not listed twice. The mapping from a canonical category to the line
        it lands on belongs to `tie_out`, and a second copy here is a second
        chance for the builder to put wages somewhere the gate does not look.

        The two withholding lines joined this set when the boundary reached
        line 38 — without an edit, because the rule is "one `form_1040` field
        inside the boundary" and the boundary is what moved."""
        assert RB.ledger_lines() == {
            "wages": "line_1a_wages",
            "tax_exempt_interest": "line_2a_tax_exempt_interest",
            "taxable_interest": "line_2b_taxable_interest",
            "qualified_dividends": "line_3a_qualified_dividends",
            "ordinary_dividends": "line_3b_ordinary_dividends",
            "ss_benefits": "line_6a_social_security",
            "federal_withholding_w2": "line_25a_w2_withholding",
            "federal_withholding_1099": "line_25b_1099_withholding",
        }

    def test_a_category_naming_two_lines_is_not_derived(self):
        """`retirement_gross` ties to lines 4a and 5a TOGETHER. The split
        between an IRA and a pension is not recoverable from their sum, so
        deriving either from it would invent one of the two."""
        assert T.CATEGORY_TARGETS["retirement_gross"][1] == [
            "line_4a_ira_distributions", "line_5a_pensions"]
        assert "line_4a_ira_distributions" not in RB.DERIVED_FIELDS
        assert "line_5a_pensions" not in RB.DERIVED_FIELDS

    def test_the_withholding_lines_come_from_the_ledger_too(self):
        """Box 2 of a W-2 is a transcription exactly as box 1 is, and it is the
        one figure on the payments side with a parsed document behind it. The
        first slice left both out because half a payments section is worse than
        none — the agent cannot tell which half it still owns — and the second
        slice is where the other half arrived."""
        assert T.CATEGORY_TARGETS["federal_withholding_w2"][1] == [
            "line_25a_w2_withholding"]
        assert "line_25a_w2_withholding" in RB.DERIVED_FIELDS
        assert "line_25b_1099_withholding" in RB.DERIVED_FIELDS


class TestTheArithmeticIsTheFormsArithmetic:

    def test_line_9_includes_the_taxable_social_security(self, tmp_path):
        """The one the reference file warns about in prose. 6b is the TAXABLE
        benefit and it is in the sum; 6a is gross and is not."""
        ws = _workspace(tmp_path, {
            "line_1a_wages": 0, "line_6b_taxable_ss": 8500.0,
        }, records=[{"ss_benefits": 20000.0}])
        _, derived = _build(ws)
        assert derived["line_6a_social_security"] == 20000.0
        assert derived["line_9_total_income"] == 8500.0

    def test_line_9_sums_all_eight_terms(self, tmp_path):
        ws = _workspace(tmp_path, {
            "line_1h_other_earned_income": 500.0,
            "line_4b_taxable_ira": 100.0, "line_5b_taxable_pensions": 200.0,
            "line_6b_taxable_ss": 300.0, "line_7_capital_gain": 400.0,
            "line_8_schedule1_other": 600.0,
        }, records=[{"wages": 1000.0, "taxable_interest": 10.0,
                     "ordinary_dividends": 20.0}])
        _, derived = _build(ws)
        assert derived["line_1z_total_wages"] == 1500.0
        assert derived["line_9_total_income"] == 3130.0

    def test_tax_exempt_interest_raises_no_line_but_is_still_recorded(self, tmp_path):
        """Line 2a is a memo line: it is not in line 9. It is derived anyway
        because the taxable-SS worksheet reads it, and an unrecorded 2a is the
        classic muni surprise."""
        ws = _workspace(tmp_path, records=[{"tax_exempt_interest": 5000.0}])
        _, derived = _build(ws)
        assert derived["line_2a_tax_exempt_interest"] == 5000.0
        assert derived["line_9_total_income"] == 0.0

    def test_taxable_income_floors_at_zero(self, tmp_path):
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 30000.0},
                        records=[{"wages": 10000.0}])
        _, derived = _build(ws)
        assert derived["line_11_agi"] == 10000.0
        assert derived["line_15_taxable_income"] == 0.0
        assert derived["line_16_tax"] == 0.0

    def test_credits_cannot_drive_the_tax_below_zero(self, tmp_path):
        """Line 22 floors at zero: lines 19 and 20 are NONREFUNDABLE. A
        negative line 22 would flow into line 24 and come back as a refund the
        taxpayer is not owed."""
        ws = _workspace(tmp_path, {
            "line_12_standard_deduction": 0, "line_19_ctc": 9000.0,
        }, records=[{"wages": 25000.0}])
        _, derived = _build(ws)
        assert derived["line_16_tax"] == 3000.0
        assert derived["line_21_total_credits"] == 9000.0
        assert derived["line_22_tax_minus_credits"] == 0.0
        assert derived["line_24_total_tax"] == 0.0

    def test_other_taxes_are_added_after_the_credits(self, tmp_path):
        """Line 23 is on the far side of line 22 — self-employment tax is not
        reduced by the child tax credit."""
        ws = _workspace(tmp_path, {
            "line_12_standard_deduction": 0, "line_19_ctc": 9000.0,
            "line_23_other_taxes": 4000.0,
        }, records=[{"wages": 25000.0}])
        _, derived = _build(ws)
        assert derived["line_24_total_tax"] == 4000.0


class TestTheCapitalGainCharacterRuleIsTheSharedOne:
    """`net_capital_gains` decides what is preferential, and every other
    consumer of the QDCG worksheet nets through it. Two of its cases change the
    tax in opposite directions and neither is visible on a gains-only return."""

    def _ws(self, tmp_path, net_st, net_lt, qualified=4000.0, wages=60000.0,
            line_7=None, name="ws"):
        return _workspace(
            tmp_path,
            {"line_12_standard_deduction": 0,
             "line_7_capital_gain": (net_st + net_lt if line_7 is None
                                     else line_7)},
            name=name, schedule_d=(net_st, net_lt),
            records=[{"wages": wages, "qualified_dividends": qualified,
                      "ordinary_dividends": qualified}])

    def test_a_net_capital_LOSS_does_not_shrink_the_preferential_stack(
            self, tmp_path):
        """A capital loss reduces taxable income; it does not make a qualified
        dividend ordinary. Netting it INTO the preferential stack instead of
        flooring it at zero moves 3,000 of dividend from the 15% band to the
        ordinary brackets, over-stating the tax.

        The case has to be built to bite, and two earlier drafts of it did not.
        The income is above the 0% breakpoint, because below it the whole stack
        is priced at 0% either way. And the Schedule D loss EXCEEDS the
        dividends, because `compute_qdcg_tax` floors a negative `net_ltcg`
        itself — so a smaller loss reaches the same tax through the worksheet
        and only a stack driven NEGATIVE skips the worksheet entirely. Line 7
        carries the §1211 capped 3,000; Schedule D nets the full 5,000, which is
        the shape a real return has."""
        _, derived = _build(self._ws(tmp_path, 0.0, -5000.0, line_7=-3000.0,
                                     wages=200000.0))
        # 200,000 wages + 4,000 ordinary dividends - 3,000 allowed = 201,000.
        assert derived["line_15_taxable_income"] == 201000.0
        # Ordinary income (197,000) is already past the 90,000 breakpoint, so
        # the 4,000 preferential stack is priced at 15%: 37,400 + 600. Taxed at
        # ordinary rates instead it would be 38,200.
        assert derived["line_16_tax"] == 38000.0

    def test_a_short_term_gain_is_ordinary_and_not_preferential(self, tmp_path):
        """A gain that survives as SHORT-term keeps ordinary character. Treating
        Schedule D line 16 as preferential would price it at 0/15/20%, which is
        the under-statement direction."""
        _, short = _build(self._ws(tmp_path, 10000.0, 0.0, name="st"))
        _, long = _build(self._ws(tmp_path, 0.0, 10000.0, name="lt"))
        assert short["line_15_taxable_income"] == long["line_15_taxable_income"]
        assert short["line_16_tax"] > long["line_16_tax"]


@pytest.mark.parametrize("wages,worksheet_tax,expected", [
    (100000, 18200, 18200),  # Regular tax at $101,000 = $2,000 + $81,000 × 20%.
    (100000, 18200.01, None),
])
def test_schedule_d_worksheet_tax_goes_to_line_16_without_exceeding_regular_tax(
        tmp_path, wages, worksheet_tax, expected):
    law = _law()
    law["federal"]["tax_table"] = {"worksheet_min_income": 100000, "max_taxable_income": 100000}
    ws = _workspace(tmp_path, {"line_7_capital_gain": 1000}, law=law,
                    records=[{"wages": wages}, {"unrecaptured_section_1250_gain": 1000}])
    result_path = ws / "result.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["schedule_d"]["tax_worksheet_tax"] = worksheet_tax
    result_path.write_text(json.dumps(result), encoding="utf-8")
    if expected is None:
        with pytest.raises(RB.Blocked, match="Schedule D Tax Worksheet.*exceeds"):
            _build(ws)
    else:
        assert _build(ws)[1]["line_16_tax"] == expected


@pytest.mark.parametrize("wages,provisional", [(48350, 5579), (48374, 5579)])
def test_schedule_d_tax_uses_the_table_amount_even_when_exact_brackets_differ(wages, provisional):
    # TY2025 single, line 15 $48,475 or $48,499. The draft's QDCG line 22 is
    # the $48,350-$48,400 row ($5,567) plus $125 x 15%, $5,585.75, so line 25
    # takes line 24, the printed $48,450-$48,500 row of $5,579 in both cases,
    # where exact brackets give $5,578.50 and $5,583.78. A reviewed $5,579 is
    # taken as recorded.
    law = {"federal": {
        "filing_statuses": {"single": {"brackets": [
            {"rate": .10, "min": 0, "max": 11925},
            {"rate": .12, "min": 11925, "max": 48475},
            {"rate": .22, "min": 48475, "max": None},
        ]}},
        "capital_gains_rates": {"zero_pct_limit": {"single": 48350}, "fifteen_pct_limit": {"single": 533400}},
        "tax_table": _ty2025_table(),
    }}
    form = _template_1040() | {"line_7_capital_gain": 125}
    result = {"meta": {"tax_year": 2025, "filing_status": "Single"}, "form_1040": form,
              "schedule_d": {"part_ii_long_term": {"line_15_net_long_term": 125}}}
    ledger = [T.LedgerRecord("wages", "documents/wages.pdf", "W-2", "Employer", "primary", (("wages", wages),), None),
              T.LedgerRecord("reit", "documents/reit.pdf", "1099-DIV", "Fund", "primary",
                             (("unrecaptured_section_1250_gain", 125),), None)]
    assert RB.build(result, law, ledger, "Single")["line_16_tax"] == provisional
    result["schedule_d"]["tax_worksheet_tax"] = 5579
    assert RB.build(result, law, ledger, "Single")["line_16_tax"] == 5579


_WORKSHEET_LAW = {"federal": {
    "filing_statuses": {"single": {"brackets": [
        {"rate": .10, "min": 0, "max": 11925},
        {"rate": .12, "min": 11925, "max": 48475},
        {"rate": .22, "min": 48475, "max": None},
    ]}},
    "capital_gains_rates": {"zero_pct_limit": {"single": 48350}, "fifteen_pct_limit": {"single": 533400}},
    "tax_table": TY2025_TAX_TABLE,
}}


def _worksheet_return(wages, worksheet_tax, *, qualified=0, ledger_gain=125, gain=125, flags=None):
    """A single filer with long-term gain; line 15 is wages + qualified + gain."""
    form = _template_1040() | {"line_7_capital_gain": gain, "line_3a_qualified_dividends": qualified,
                               "line_3b_ordinary_dividends": qualified}
    long_term = {"line_15_net_long_term": gain}
    result = {"meta": {"tax_year": 2025, "filing_status": "Single"}, "form_1040": form,
              "schedule_d": {"part_ii_long_term": long_term, "tax_worksheet_tax": worksheet_tax}}
    ledger = [T.LedgerRecord("wages", "documents/wages.pdf", "W-2", "Employer", "primary", (("wages", wages),), None),
              T.LedgerRecord("reit", "documents/reit.pdf", "1099-DIV", "Fund", "primary",
                             (("unrecaptured_section_1250_gain", ledger_gain),), None)]
    if qualified:
        ledger.append(T.LedgerRecord("div", "documents/div.pdf", "1099-DIV", "Fund", "primary",
                                     (("ordinary_dividends", qualified), ("qualified_dividends", qualified)), None))
    profile = {"filing_status": "Single", "flags": flags} if flags is not None else None
    return RB.build(result, _WORKSHEET_LAW, ledger, "Single", profile)["line_16_tax"]


def test_a_worksheet_tax_below_the_qdcg_figure_is_accepted():
    # $49,475 taxable with $1,000 of qualified dividends: QDCG prices all
    # $1,125 at 15% beside line 22's $48,350-$48,400 row ($5,567), $5,735.75.
    # The worksheet's 25% line taxes the $125 at the 12% ordinary rate:
    # line 44 is the $48,450-$48,500 row ($5,579) and line 47 $5,729.
    assert _worksheet_return(48350, None, qualified=1000) == 5735.75
    assert _worksheet_return(48350, 5729, qualified=1000) == 5729
    # Its floor is the table's row on line 18, $48,350 ($5,567), and its cap
    # the row on line 15, $49,450-$49,500 ($5,799): both bounds are exact
    # below the ceiling now that the engine has the table.
    assert _worksheet_return(48350, 5567, qualified=1000) == 5567
    with pytest.raises(RB.Blocked, match="below the tax"):
        _worksheet_return(48350, 5566.99, qualified=1000)
    assert _worksheet_return(48350, 5799, qualified=1000) == 5799
    with pytest.raises(RB.Blocked, match="exceeds the regular tax"):
        _worksheet_return(48350, 5799.01, qualified=1000)


@pytest.mark.parametrize("wages,worksheet_tax", [(48350, 0), (48350, 5000), (100878, 0), (100878, 17000)])
def test_a_worksheet_tax_below_its_line_18_tax_is_refused(wages, worksheet_tax):
    # Line 18 is line 15 less the qualified dividends and net capital gain;
    # line 47 is never below the tax on it ($5,567, the $48,350-$48,400 row,
    # below the ceiling; $17,107.16 on $100,878 above it).
    with pytest.raises(RB.Blocked, match="below the tax on Form 1040 line 15"):
        _worksheet_return(wages, worksheet_tax)


@pytest.mark.parametrize("worksheet_tax,accepted", [(17134.66, True), (17135, True), (17135.01, False)])
def test_the_regular_tax_cap_allows_its_whole_dollar_rounding(worksheet_tax, accepted):
    # $101,003 taxable: $5,578.50 + 22% × $52,528 = $17,134.66, entered as $17,135.
    if accepted:
        assert _worksheet_return(100878, worksheet_tax) == worksheet_tax
    else:
        with pytest.raises(RB.Blocked, match="exceeds the regular tax"):
            _worksheet_return(100878, worksheet_tax)


@pytest.mark.parametrize("wages,worksheet_tax,accepted", [
    (99875, 16914, True), (99875, 16914.01, False), (99874.99, 16909, True), (99874.99, 16909.01, False),
])
def test_the_regular_tax_cap_is_the_table_row_below_the_ceiling(wages, worksheet_tax, accepted):
    # $100,000 taxable is the Tax Computation Worksheet: $5,578.50 + 22% x
    # $51,525 = $16,914 exactly. $99,999.99 is the $99,950-$100,000 row,
    # $16,909. Before the engine had the table, nothing capped it.
    if accepted:
        assert _worksheet_return(wages, worksheet_tax) == worksheet_tax
    else:
        with pytest.raises(RB.Blocked, match="exceeds the regular tax"):
            _worksheet_return(wages, worksheet_tax)


def test_a_foreign_earned_income_return_skips_only_the_cap():
    # Form 2555's line 16 stacks the exclusion, so the regular tax on line 15
    # is no cap; it is still at least the tax on line 18, less two table rows
    # and a dollar ($101,003 - $125 - $50 taxes at $17,096.16, $17,096 in whole
    # dollars, less $1).
    assert _worksheet_return(100878, 20000, flags={"lives_abroad": True}) == 20000
    with pytest.raises(RB.Blocked, match="exceeds the regular tax"):
        _worksheet_return(100878, 20000, flags={"lives_abroad": False})
    # A filer who moved home early in the year can claim it and not live abroad.
    moved = {"lives_abroad": False, "claims_foreign_earned_income_exclusion": True}
    assert _worksheet_return(100878, 20000, flags=moved) == 20000
    assert _worksheet_return(100878, 17095, flags={"lives_abroad": True}) == 17095
    for low in (0, 17094.99):
        with pytest.raises(RB.Blocked, match="below the tax"):
            _worksheet_return(100878, low, flags={"lives_abroad": True})


def test_the_floor_prices_line_18_with_the_table_not_line_15():
    # Line 15 $100,000 with $1 of dividends and $1 of 2b gain: line 21 is
    # $99,999, which the table prices at $16,909 (row $99,950-$100,000), so
    # line 47 is $16,909.15 although line 15 is at the ceiling ($16,914).
    assert _worksheet_return(99998, 16909.15, qualified=1, ledger_gain=1, gain=1) == 16909.15


@pytest.mark.parametrize("change,blocked", [
    ({}, None),
    ({"ledger_gain": 0}, "needs a special-rate gain"),
    ({"ledger_gain": 0, "flags": {"sold_depreciated_real_property": "yes"}}, None),
    ({"ledger_gain": 0, "flags": {"sold_depreciated_real_property": False}}, "needs a special-rate gain"),
])
def test_what_admits_a_worksheet_tax(change, blocked):
    # A recorded $0 box 2b is no special-rate gain; any answer but "no" to the
    # depreciated-sale question is.
    if blocked:
        with pytest.raises(RB.Blocked, match=blocked):
            _worksheet_return(48350, 5579, **change)
    else:
        assert _worksheet_return(48350, 5579, **change) == 5579


def test_an_unanswered_depreciated_sale_question_blocks_the_capability_gate():
    # Read as "no", a profile from before the question never held the sale.
    from agents.lib import capabilities as C

    flags = {flag: False for flag in C._REQUIRED_GATE_FLAGS} | {rule.flag: False for rule in C.RULES
                                                                if rule.state == "CA"}
    del flags["sold_depreciated_real_property"]
    profile = {"tax_year": 2025, "filing_status": "MFJ", "flags": flags, "address": {"state": "CA"}}
    blocking = C.evaluate(profile).blocking
    assert any("sold_depreciated_real_property" in finding.note for finding in blocking), blocking
    flags["sold_depreciated_real_property"] = False
    assert not C.evaluate(profile).blocking


def test_a_worksheet_tax_must_be_recorded_to_the_cent():
    with pytest.raises(RB.Blocked, match="to the cent"):
        _worksheet_return(48350, 5579.001)


# AA122 step 2: where the engine sources every line the two rate worksheets
# read, it computes the Schedule D Tax Worksheet itself. Expected figures are
# worked by hand from the TY2025 Schedule D instructions (i1040sd--2025.pdf,
# pp. 11-16) with Rev. Proc. 2024-40's brackets; each comment names the lines.

_REV_PROC_2024_40_TOPS = TY2025_BRACKET_TOPS  # the 10% to 35% bracket tops; 37% is open
# The Schedule D Tax Worksheet's printed lines 15, 19 and 26 for each status.
_PRINTED_LINES_15_19_26 = {
    "single": (48350, 197300, 533400), "mfj": (96700, 394600, 600050),
    "mfs": (48350, 197300, 300000), "hoh": (64750, 197300, 566700),
}
# A return whose every special-rate line the engine can source.
_SOURCED = {"sold_depreciated_real_property": False, "has_k1_income": False, "lives_abroad": False}
_BOTH = {"collectibles_transactions": 1, "collectibles_long_term_gain": 3000,
         "collectibles_gain_distributions": 1000, "unrecaptured_section_1250_gain": 2000}


def _ty2025_law():
    rates = (0.10, 0.12, 0.22, 0.24, 0.32, 0.35, 0.37)
    return {"federal": {
        "filing_statuses": {status: {"brackets": [
            {"rate": rate, "min": low, "max": high}
            for low, high, rate in zip((0, *tops), (*tops, None), rates)]}
            for status, tops in _REV_PROC_2024_40_TOPS.items()},
        "capital_gains_rates": {
            "zero_pct_limit": {s: lines[0] for s, lines in _PRINTED_LINES_15_19_26.items()},
            "fifteen_pct_limit": {s: lines[2] for s, lines in _PRINTED_LINES_15_19_26.items()}},
        "tax_table": _ty2025_table(),
    }}


def _special_rate_return(wages, boxes, *, qualified=0, long_term=0.0, short_term=0.0,
                         worksheet_tax=None, flags=_SOURCED, status="Single", extra=None):
    """Form 1040 line 15 is wages + qualified dividends + Schedule D line 16,
    with no deduction; `boxes` sit on one fund record."""
    form = _template_1040() | {"line_7_capital_gain": long_term + short_term,
                               "line_3a_qualified_dividends": qualified,
                               "line_3b_ordinary_dividends": qualified}
    schedule_d = {"part_i_short_term": {"line_7_net_short_term": short_term},
                  "part_ii_long_term": {"line_14_prior_year_carryover": 0, "line_15_net_long_term": long_term},
                  "tax_worksheet_tax": worksheet_tax}
    result = {"meta": {"tax_year": 2025, "filing_status": status}, "form_1040": form,
              "schedule_d": schedule_d, **(extra or {})}
    ledger = [T.LedgerRecord("wages", "documents/wages.pdf", "W-2", "Employer", "primary", (("wages", wages),), None),
              T.LedgerRecord("fund", "documents/fund.pdf", "1099-DIV", "Fund", "primary", tuple(boxes.items()), None)]
    if qualified:
        ledger.append(T.LedgerRecord("div", "documents/div.pdf", "1099-DIV", "Fund", "primary",
                                     (("ordinary_dividends", qualified), ("qualified_dividends", qualified)), None))
    return result, ledger, {"filing_status": status, "flags": dict(flags)}


def _line_16(case, law=None):
    result, ledger, profile = case
    return RB.build(result, law or _ty2025_law(), ledger, result["meta"]["filing_status"], profile)["line_16_tax"]


def _single_context(qualified, net_ltcg):
    brackets = _ty2025_law()["federal"]["filing_statuses"]["single"]["brackets"]
    return RB._Context(brackets, None, qualified, net_ltcg, tax_table=_ty2025_table())


def _changelog_case(**kwargs):
    # TY2025 single: $48,350 of wages, $1,000 of qualified dividends and a
    # $125 box 2b gain (#168's changelog case): line 15 is $49,475.
    return _special_rate_return(48350, {"unrecaptured_section_1250_gain": 125}, qualified=1000,
                                long_term=125, **kwargs)


def test_the_engine_computes_the_changelog_case_below_the_qdcg_figure():
    # §1250 worksheet line 11 125 with nothing to net: Schedule D line 19 125,
    # line 18 0. Schedule D Tax Worksheet: line 21 = max(48,350, 48,475) =
    # 48,475, so the 125 is taxed at 12% on line 44, the $48,450-$48,500 row
    # ($5,579; $5,578.50 by exact brackets); line 31 is 1,000 x 15% = 150;
    # line 46 the $49,450-$49,500 row ($5,799); line 47 $5,729. QDCG, which a
    # return the engine does not compute keeps as its draft, takes $5,735.75.
    case = _changelog_case()
    assert RB.schedule_d_rate_lines(*case) == {RB.LINE_18: 0, RB.LINE_19: 125}
    assert _line_16(case) == 5729
    RB._check_worksheet_tax(5729, 49475, _single_context(1000, 125))
    assert _line_16(_changelog_case(flags={})) == 5735.75


def test_both_categories_together():
    # $220,000 wages, $2,000 qualified dividends, Schedule D line 15 $13,000:
    # a $3,000 marked collectibles sale, box 2a $6,000 holding box 2d $1,000
    # and box 2b $2,000, and $4,000 of stock. 28% worksheet line 7 = 3,000 +
    # 1,000 = 4,000 (Schedule D line 18); §1250 worksheet line 18 = 2,000
    # (line 19). Tax Worksheet: line 21 220,000 -> 47,463; line 31 9,000 x
    # 15% = 1,350; line 40 2,000 x 25% = 500; line 43 4,000 x 28% = 1,120;
    # line 45 $50,433 against line 46's $52,263. QDCG: $47,463 + $2,250.
    case = _special_rate_return(220000, _BOTH, qualified=2000, long_term=13000)
    assert RB.schedule_d_rate_lines(*case) == {RB.LINE_18: 4000, RB.LINE_19: 2000}
    assert _line_16(case) == 50433
    RB._check_worksheet_tax(50433, 235000, _single_context(2000, 13000))
    assert _line_16(_special_rate_return(220000, _BOTH, qualified=2000, long_term=13000, flags={})) == 49713


def test_a_short_term_loss_nets_the_worksheet_inputs():
    # The same return with a $5,000 short-term loss: Schedule D line 16 is
    # 8,000 and Form 1040 line 15 230,000. The loss takes the whole 28% gain
    # (28% worksheet line 6: 4,000 - 5,000 -> 0) and 1,000 of the 25% gain
    # (§1250 lines 15-17: 2,000 - 1,000), so line 18 is 0 and line 19 1,000.
    # Tax Worksheet: line 7 8,000, line 12 1,000, line 13 9,000, line 21
    # 220,000 (47,463), line 31 1,350, line 40 1,000 x 25% = 250: $49,063.
    # Unnetted (4,000 and 2,000) line 13 would be 4,000 and the tax higher.
    case = _special_rate_return(220000, _BOTH, qualified=2000, long_term=13000, short_term=-5000)
    assert RB.schedule_d_rate_lines(*case) == {RB.LINE_18: 0, RB.LINE_19: 1000}
    assert _line_16(case) == 49063
    RB._check_worksheet_tax(49063, 230000, _single_context(2000, 8000))


def test_the_long_term_carryover_nets_through_the_builder():
    # Box 2a $6,000 holding box 2d $1,000 and box 2b $2,000, less a $1,500
    # carryover on Schedule D line 14: line 15 $4,500. 28% worksheet line 7 =
    # 1,000 - 1,500 -> 0; §1250 lines 14-17: 1,000 - 1,500 -> 500, line 18
    # 2,000 - 500 = 1,500. Tax Worksheet on $224,500: line 13 3,000, line 21
    # 220,000 (47,463), line 31 450, line 40 1,500 x 25% = 375: $48,288.
    boxes = {"collectibles_gain_distributions": 1000, "unrecaptured_section_1250_gain": 2000}
    case = _special_rate_return(220000, boxes, long_term=4500)
    case[0]["schedule_d"]["part_ii_long_term"]["line_14_prior_year_carryover"] = -1500
    case[2].setdefault("prior_year", {})["capital_loss_carryforward_long_term"] = 1500
    assert RB.schedule_d_rate_lines(*case) == {RB.LINE_18: 0, RB.LINE_19: 1500}
    assert _line_16(case) == 48288


def test_an_ordinary_long_term_gain_takes_no_worksheet_and_no_item():
    # $1,125 of stock gain and no special-rate box: QDCG prices all of it at
    # 15% above the $48,350 0% band beside line 22's $48,350-$48,400 row,
    # $5,567 + $168.75 = $5,735.75 (line 24's $49,450-$49,500 row is $5,799).
    from agents.lib import material_evidence as ME

    case = _special_rate_return(48350, {"capital_gain_distributions": 0}, long_term=1125)
    assert RB.schedule_d_rate_lines(*case) is None
    assert _line_16(case) == 5735.75
    result, ledger, profile = case
    assert ME.SCHEDULE_D_WORKSHEET_ITEM not in ME._required_filing_inputs(result, profile, {}, ledger=ledger)


@pytest.mark.parametrize("recorded,accepted", [(5729, True), (5728.50, False), (5729.01, False), (5735.75, False)])
def test_a_recorded_worksheet_tax_must_be_the_computed_one(recorded, accepted):
    # Line 16 takes the computed $5,729, a whole dollar because line 44 is a
    # Tax Table row. The exact-bracket $5,728.50 and the QDCG $5,735.75 are
    # refused naming both.
    case = _changelog_case(worksheet_tax=recorded)
    if accepted:
        assert _line_16(case) == 5729
    else:
        with pytest.raises(RB.Blocked) as refused:
            _line_16(case)
        assert f"{recorded:,.2f}" in str(refused.value) and "5,729.00" in str(refused.value)


@pytest.mark.parametrize("recorded,accepted", [(5729, True), (5733.78, False)])
def test_a_recorded_tax_table_figure_is_the_computed_one(recorded, accepted):
    # $48,374 of wages, $1,000 of dividends and a $125 box 2b gain: line 15
    # $49,499, line 21 max(48,374, 48,499) = 48,499. Line 44 is the
    # $48,450-$48,500 row ($5,579) and line 47 $5,729; exact brackets give
    # $5,583.78 + $150 = $5,733.78. Before the engine had the table, the
    # filer's correct $5,729 was refused and the exact figure taken.
    case = _special_rate_return(48374, {"unrecaptured_section_1250_gain": 125}, qualified=1000,
                                long_term=125, worksheet_tax=recorded)
    if accepted:
        assert _line_16(case) == 5729
    else:
        with pytest.raises(RB.Blocked, match="5,733.78.*5,729.00"):
            _line_16(case)


def test_a_recorded_figure_is_held_to_the_qdcg_line_16_the_netting_leaves():
    # A $1,000 box 2d gain and a $5,000 short-term loss: 28% worksheet line 7
    # = 1,000 - 5,000 -> 0 and no box 2b, so lines 18 and 19 are 0 and
    # Schedule D line 20 sends line 16 to QDCG: $220,000 ordinary (47,463)
    # plus 8,000 x 15% = $48,663. A recorded figure is held to that.
    def case(recorded):
        return _special_rate_return(220000, {"collectibles_gain_distributions": 1000}, long_term=13000,
                                    short_term=-5000, worksheet_tax=recorded)

    assert RB.schedule_d_rate_lines(*case(None)) == {RB.LINE_18: 0, RB.LINE_19: 0}
    assert _line_16(case(None)) == _line_16(case(48663)) == 48663
    with pytest.raises(RB.Blocked, match="48,700.00.*48,663.00"):
        _line_16(case(48700))


@pytest.mark.parametrize("flags,long_term,reason", [
    ({"sold_depreciated_real_property": True}, {}, "Form 4797"),
    ({"sold_depreciated_real_property": None}, {}, "Form 4797"),
    ({"has_k1_income": True}, {}, "K-1"),
    ({"has_k1_income": None}, {}, "K-1"),
    ({"lives_abroad": True}, {}, "Form 2555"),
    ({"lives_abroad": None}, {}, "Form 2555"),
    ({"claims_foreign_earned_income_exclusion": True}, {}, "Form 2555"),
    ({}, {"line_11_1099b": 500}, "line 11 or 12"),
    ({}, {"line_12_not_reported": 500}, "line 11 or 12"),
    ({}, {"line_8a_1099b_box_d": {"gain": 0, "adjustment_code": "q"}}, "code Q"),
])
def test_what_keeps_the_reviewed_worksheet(flags, long_term, reason):
    # Each is a line the engine cannot source, so step 1 stays: no derived
    # lines, the QDCG draft, and a reviewed figure within its bounds.
    case = _changelog_case(flags={**_SOURCED, **flags})
    case[0]["schedule_d"]["part_ii_long_term"].update(long_term)
    assert reason in RB.special_rate_review(case[0], case[2])
    assert RB.schedule_d_rate_lines(*case) is None
    assert _line_16(case) == 5735.75
    case[0]["schedule_d"]["tax_worksheet_tax"] = 5729
    assert _line_16(case) == 5729


@pytest.mark.parametrize("flags,nets,applies", [
    ({}, (5000, 5000), False),
    ({"has_k1_income": True}, (5000, 5000), True),
    ({"has_k1_income": True}, (None, None), True),
    ({"has_k1_income": True}, (-5000, 100), False),
    ({"has_k1_income": True}, (5000, 0), False),
])
def test_blank_rate_lines_hold_the_amt_only_where_they_may_be_missing(flags, nets, applies):
    # Where the engine works Schedule D lines 18 and 19, or line 15 or 16 is no
    # gain, a blank is line 17's "No" and there is no 25% or 28% gain to price.
    from agents.lib.material_evidence import _special_rates_apply

    result, ledger, profile = _changelog_case(flags={**_SOURCED, **flags})
    result["schedule_d"]["part_ii_long_term"]["line_15_net_long_term"] = nets[0]
    result["schedule_d"].update(line_16_combined=nets[1], **{RB.LINE_18: None, RB.LINE_19: None})
    assert _special_rates_apply(result, profile, ledger) is applies


def test_a_section_1202_row_or_a_pfic_keeps_the_reviewed_worksheet():
    result, _, profile = _changelog_case()
    result["form_8949"] = {"part_ii_long_term": [{"gain_loss": 0, "adjustment_code": "BQ"}]}
    assert "code Q" in RB.special_rate_review(result, profile)
    result, _, profile = _changelog_case(extra={"form_8621_pfic": {"funds": [{"fund_id": "x"}]}})
    assert "PFIC" in RB.special_rate_review(result, profile)


def test_form_4952_line_4g_is_required_beside_investment_interest():
    # Schedule A records investment interest, so Form 4952 may elect the
    # dividends into investment income: the worksheet will not read that as 0.
    for schedule_a in ({"investment_interest": 500}, {"investment_interest": 0, "inputs": {"investment_interest": 500}}):
        with pytest.raises(RB.Blocked, match="form_4952_line_4g"):
            _line_16(_changelog_case(extra={"schedule_a": dict(schedule_a)}))
    elected = {"investment_interest": 500, "form_4952_line_4g": 0}
    assert _line_16(_changelog_case(extra={"schedule_a": elected})) == 5729
    # Electing all $1,000 (worksheet lines 3 1,000 and 4 0): line 6 is 0, line
    # 21 49,475, and line 47 the regular tax, the $49,450-$49,500 row, $5,799.
    elected.update(form_4952_line_4g=1000)
    with pytest.raises(RB.Blocked, match="form_4952_line_4e beside the Form 4952 line 4g election"):
        _line_16(_changelog_case(extra={"schedule_a": elected}))
    elected.update(form_4952_line_4e=0)
    assert _line_16(_changelog_case(extra={"schedule_a": elected})) == 5799
    for bad in (-1, 1000.001, float("nan"), True):
        with pytest.raises(RB.Blocked, match="to the cent"):
            _line_16(_changelog_case(extra={"schedule_a": {**elected, "form_4952_line_4g": bad}}))


def test_a_recorded_election_reaches_line_16_without_special_rate_gains():
    # $48,350 wages and $1,000 qualified dividends, no special-rate box: QDCG
    # line 22's $48,350-$48,400 row ($5,567) + $150 = $5,717. Beside
    # investment interest, line 4g is asked for, since an election left
    # unrecorded would read as none. Electing all $1,000 (the header's "if you
    # file Form 4952 and you have an amount on line 4g") leaves line 21 at
    # 49,350: the $49,350-$49,400 row, $5,777.
    def case(schedule_a, qualified=1000, long_term=0.0):
        return _special_rate_return(48350, {"capital_gain_distributions": 0}, qualified=qualified,
                                    long_term=long_term, extra={"schedule_a": schedule_a})
    with pytest.raises(RB.Blocked, match="form_4952_line_4g"):
        _line_16(case({"investment_interest": 500}))
    assert _line_16(case({"investment_interest": 500, "form_4952_line_4g": 0})) == 5717
    assert _line_16(case({})) == 5717
    # Nothing to elect, so nothing to ask: no dividends and no net gain.
    assert _line_16(case({"investment_interest": 500}, qualified=0)) == 5567
    # A net capital gain alone can be elected too (Form 4952 line 4e).
    with pytest.raises(RB.Blocked, match="form_4952_line_4g"):
        _line_16(case({"investment_interest": 500}, qualified=0, long_term=1000))
    elected = {"investment_interest": 500, "form_4952_line_4g": 1000, "form_4952_line_4e": 0}
    assert _line_16(case(elected)) == 5777


def test_form_4952_line_4g_is_bounded_by_4b_plus_4e():
    # TY2025 single: $48,350 wages and a $10,000 long-term gain, no dividends,
    # $8,000 of investment interest. Electing the whole gain (4g 10,000, 4e
    # 10,000): worksheet line 9 is 0, so line 21 is 58,350 and line 47 the
    # regular tax, the $58,350-$58,400 row, $7,757. A 4g of 10,000 beside
    # a 4e of 0 is a form the instructions forbid (4g at most 4b + 4e).
    def case(schedule_a, qualified=0):
        return _special_rate_return(48350, {"capital_gain_distributions": 0}, qualified=qualified,
                                    long_term=10000, extra={"schedule_a": schedule_a})
    elected = {"investment_interest": 8000, "use_itemized": True,
               "form_4952_line_4g": 10000, "form_4952_line_4e": 10000}
    assert _line_16(case(elected)) == 7757
    with pytest.raises(RB.Blocked, match="10,000.00 exceeds form_4952_line_4e 0.00 plus"):
        _line_16(case({**elected, "form_4952_line_4e": 0}))
    # With $1,000 of qualified dividends, 4g may reach 4e + 1,000 and no more.
    assert _line_16(case({**elected, "form_4952_line_4e": 9000}, qualified=1000)) > 0
    with pytest.raises(RB.Blocked, match="line 4b plus line 4e"):
        _line_16(case({**elected, "form_4952_line_4e": 8999.99}, qualified=1000))
    # The standard deduction is no exemption: Form 4952 line 8 also reaches
    # Schedule E and a business schedule, so 4g is still asked and honored.
    standard = {"investment_interest": 8000, "use_itemized": False}
    with pytest.raises(RB.Blocked, match="form_4952_line_4g"):
        _line_16(case(standard))
    assert _line_16(case({**standard, "form_4952_line_4g": 10000, "form_4952_line_4e": 10000})) == 7757


def test_a_recorded_figure_beside_an_election_alone_is_held_to_the_engine():
    # The election alone sends line 16 to the worksheet, which the engine
    # works: a recorded figure is checked against it, never taken on review.
    def case(worksheet_tax, schedule_a):
        return _special_rate_return(48350, {"capital_gain_distributions": 0}, qualified=1000,
                                    worksheet_tax=worksheet_tax, extra={"schedule_a": schedule_a})
    elected = {"investment_interest": 500, "form_4952_line_4g": 1000, "form_4952_line_4e": 0}
    assert _line_16(case(5777, elected)) == 5777
    with pytest.raises(RB.Blocked, match="5,700.00.*5,777.00"):
        _line_16(case(5700, elected))
    with pytest.raises(RB.Blocked, match="special-rate gain recorded in intake, or a Form 4952 line 4g"):
        _line_16(case(5777, {**elected, "form_4952_line_4g": 0}))


@pytest.mark.parametrize("status", ["Single", "MFJ", "MFS", "HOH", "QSS"])
def test_every_status_brings_its_own_brackets_and_breakpoints(status, monkeypatch):
    from agents.lib import tax_computations
    from agents.lib.tax_computations import income_taxed_below_25_percent

    key = {"QSS": "mfj"}.get(status, status.lower())
    law, seen = _ty2025_law(), {}
    real = tax_computations.compute_schedule_d_tax_worksheet

    def spy(taxable, **kwargs):
        seen.update(kwargs)
        return real(taxable, **kwargs)

    monkeypatch.setattr(tax_computations, "compute_schedule_d_tax_worksheet", spy)
    _line_16(_changelog_case(status=status), law)
    zero, line_19, fifteen = _PRINTED_LINES_15_19_26[key]
    assert seen["brackets"] is law["federal"]["filing_statuses"][key]["brackets"]
    assert seen["tax_table"] is law["federal"]["tax_table"]
    assert (seen["cg_zero_limit"], seen["cg_fifteen_limit"]) == (zero, fifteen)
    assert income_taxed_below_25_percent(seen["brackets"]) == line_19


# AA121: below the Tax Table ceiling line 16, and each worksheet line, is the
# printed row for its own amount; from the ceiling up, the Tax Computation
# Worksheet. Figures are the printed TY2025 table (Publication 1040 (2025),
# pp. 2-13) and worksheet (p. 14); each comment names the row.

def _ordinary_return(wages, *, qualified=0, status="Single"):
    return _special_rate_return(wages, {"capital_gain_distributions": 0}, qualified=qualified, status=status)


@pytest.mark.parametrize("wages,status,line_16", [
    (30000, "Single", 3365),     # row $30,000-$30,050 ($3,361.50 by brackets)
    (30049.99, "Single", 3365),
    (30050, "Single", 3371),     # row $30,050-$30,100
    (99999, "Single", 16909),    # row $99,950-$100,000
    (100000, "Single", 16914),   # worksheet: $100,000 x 22% - $5,086.00
    (30000, "HOH", 3263),
    (30000, "QSS", 3126),        # the married-filing-jointly column
])
def test_line_16_is_the_tax_table_row_below_its_ceiling(wages, status, line_16):
    assert _line_16(_ordinary_return(wages, status=status)) == line_16


def test_an_investor_whose_ordinary_income_is_under_the_ceiling_gets_its_row():
    # $90,000 of wages and $30,000 of qualified dividends: line 15 is $120,000,
    # but QDCG line 22 prices $90,000, row $90,000-$90,050 ($14,720), and line
    # 24 is the worksheet ($120,000 x 24% - $7,153 = $21,647). Line 25 is
    # $14,720 + $4,500 = $19,220.
    assert _line_16(_ordinary_return(90000, qualified=30000)) == 19220


def test_a_cache_without_the_tax_table_prices_no_return():
    # The ceiling decides between the table and the worksheet, so without it
    # no return is priced; with only the ceiling, a return above it is.
    law = _ty2025_law()
    del law["federal"]["tax_table"]
    for wages in (30000, 150000):
        with pytest.raises(RB.Unpriceable, match="max_taxable_income is not fetched"):
            _line_16(_ordinary_return(wages), law)
    law["federal"]["tax_table"] = {"worksheet_min_income": 100000, "max_taxable_income": 100000}
    # $150,000 x 24% - $7,153 = $28,847.
    assert _line_16(_ordinary_return(150000), law) == 28847
    for case in (_ordinary_return(30000), _ordinary_return(90000, qualified=30000)):
        with pytest.raises(RB.Unpriceable, match="row_segments and pinned_rows are not fetched"):
            _line_16(case, law)


def test_an_amount_at_the_ceiling_by_subtraction_needs_no_rows():
    # QDCG line 5 is 138,483.99 - 19,531.77 - 18,952.22 = $100,000 exactly,
    # 99,999.99999999999 in floats. A cache holding only the ceiling prices it
    # with the Tax Computation Worksheet rather than refusing it as a table
    # amount: line 22 $16,914, line 18 38,483.99 x 15% = 5,772.60, line 23
    # $22,686.60, against line 24's $138,483.99 x 24% - $7,153 = $26,083.16.
    ctx = RB._Context(_ty2025_law()["federal"]["filing_statuses"]["single"]["brackets"], (48350, 533400),
                      19531.77, 18952.22, tax_table={"worksheet_min_income": 100000, "max_taxable_income": 100000})
    assert RB._tax(lambda field: {"line_15_taxable_income": 138483.99}[field], ctx) == 22686.60


def test_a_pinned_row_the_cached_brackets_do_not_give_refuses():
    law = _ty2025_law()
    next(row for row in law["federal"]["tax_table"]["pinned_rows"] if row["at_least"] == 30000)["single"] = 3364
    with pytest.raises(RB.Unpriceable, match="30,000-30,050 row reads 3,364 for single"):
        _line_16(_ordinary_return(150000), law)
    # A joint filer's column is its own.
    assert _line_16(_ordinary_return(30000, status="MFJ"), law) == 3126


def test_lines_18_and_19_are_written_and_then_checked(tmp_path, capsys):
    boxes = {"unrecaptured_section_1250_gain": 1000, "collectibles_transactions": 1,
             "collectibles_long_term_gain": 500}
    ws = _workspace(tmp_path, {"line_7_capital_gain": 3000}, records=[{"wages": 100000}, boxes])
    profile_path, result_path = ws / "taxpayer_profile.json", ws / "result.json"
    profile = {"filing_status": "MFJ", "tax_year": 2026, "flags": dict(_SOURCED)}
    profile_path.write_text(json.dumps(profile), encoding="utf-8")
    assert RB._main(["--workspace", str(ws)]) == 0
    schedule_d = json.loads(result_path.read_text(encoding="utf-8"))["schedule_d"]
    assert (schedule_d[RB.LINE_18], schedule_d[RB.LINE_19]) == (500, 1000)
    assert RB._main(["--workspace", str(ws), "--check"]) == 0
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["schedule_d"][RB.LINE_19] = 900
    result_path.write_text(json.dumps(result), encoding="utf-8")
    assert RB._main(["--workspace", str(ws), "--check"]) == 2
    assert "schedule_d.line_19_unrecaptured_1250_gain 900.00 -> 1,000.00" in capsys.readouterr().err
    # On the reviewed path the reviewed worksheet's lines print as recorded,
    # so Schedule D agrees with the line 16 it supports; line 16 never reads them.
    result["schedule_d"][RB.LINE_19] = 900
    result_path.write_text(json.dumps(result), encoding="utf-8")
    profile["flags"]["sold_depreciated_real_property"] = True
    profile_path.write_text(json.dumps(profile), encoding="utf-8")
    assert RB._main(["--workspace", str(ws)]) == 0
    schedule_d = json.loads(result_path.read_text(encoding="utf-8"))["schedule_d"]
    assert (schedule_d[RB.LINE_18], schedule_d[RB.LINE_19]) == (500, 900)
    assert RB._main(["--workspace", str(ws), "--check"]) == 0
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["schedule_d"][RB.LINE_19] = "900"
    result_path.write_text(json.dumps(result), encoding="utf-8")
    assert RB._main(["--workspace", str(ws), "--check"]) == 2
    assert "schedule_d.line_19_unrecaptured_1250_gain must be a finite nonnegative amount" in capsys.readouterr().err


def test_a_typed_line_18_without_a_special_rate_gain_is_a_difference():
    # No special-rate box: there is no worksheet to carry lines 18 and 19.
    case = _special_rate_return(48350, {"capital_gain_distributions": 0}, qualified=1000)
    case[0]["schedule_d"][RB.LINE_18] = 500
    assert RB.schedule_d_printed_lines(*case) is None
    assert RB.schedule_d_differences(case[0], RB.schedule_d_printed_lines(*case)) == [
        "schedule_d.line_18_28_rate_gain 500.00 -> null"]


class TestTheAmtReachesTotalTax:
    """The gap this slice closes. `form_6251.amt` was computed and recorded, and
    the 1040 had no line 17 field for it to land on — so an ISO exerciser's
    line 22 and line 24 were the regular tax alone, understating total tax by
    the whole AMT. That is the direction AGENTS.md §4 makes a hard error, on
    exactly the taxpayer Form 6251 is included for."""

    def _ws(self, tmp_path, amt):
        return _workspace(
            tmp_path,
            {"line_12_standard_deduction": 0, "line_19_ctc": 1000.0},
            records=[{"wages": 100000.0}],
            extra={"form_6251": {"amt": amt}})

    def test_the_amt_lands_on_line_17_and_raises_line_24(self, tmp_path):
        _, derived = _build(self._ws(tmp_path, 7500.0))
        assert derived["line_16_tax"] == 18000.0
        assert derived["line_17_schedule2_part1"] == 7500.0
        assert derived["line_18_tax_plus_schedule2"] == 25500.0
        assert derived["line_22_tax_minus_credits"] == 24500.0
        assert derived["line_24_total_tax"] == 24500.0

    def test_without_the_amt_line_18_is_line_16(self, tmp_path):
        _, derived = _build(self._ws(tmp_path, 0))
        assert derived["line_17_schedule2_part1"] == 0.0
        assert derived["line_18_tax_plus_schedule2"] == derived["line_16_tax"]

    def test_the_credits_are_netted_against_the_amt_inclusive_base(self, tmp_path):
        """Line 22 is 18 minus 21, not 16 minus 21 with the AMT added after.

        The credit has to EXCEED the regular tax for the two to differ, and the
        first version of this test used a credit smaller than it — where
        `max(0, 18 - 21)` and the wrong `max(0, 16 - 21) + 17` agree exactly,
        so the test passed on the defect it names. Here regular tax is 18,000,
        the AMT 7,500 and the credit 20,000: the form gives 5,500, and netting
        first floors at zero and hands back the whole 7,500."""
        ws = _workspace(
            tmp_path,
            {"line_12_standard_deduction": 0, "line_19_ctc": 20000.0},
            records=[{"wages": 100000.0}],
            extra={"form_6251": {"amt": 7500.0}})
        _, derived = _build(ws)
        assert derived["line_16_tax"] == 18000.0
        assert derived["line_18_tax_plus_schedule2"] == 25500.0
        assert derived["line_21_total_credits"] == 20000.0
        assert derived["line_22_tax_minus_credits"] == 5500.0

    def test_a_present_form_6251_with_a_null_amt_blocks(self, tmp_path):
        """The section is written when the form applies, so a null AMT is an
        unfinished computation — and read as zero it drops out of total tax
        exactly as the missing line-17 field used to."""
        ws = _workspace(tmp_path, records=[{"wages": 100000.0}],
                        extra={"form_6251": {"amt": None}})
        with pytest.raises(RB.Blocked, match="null"):
            _build(ws)

    def test_a_line_17_above_the_amt_blocks_instead_of_being_overwritten(
            self, tmp_path):
        """Schedule 2 Part I is the AMT plus excess advance premium tax credit,
        and the second is a capability-gate block. A LARGER line 17 is something
        this slice does not model, and rebuilding it from the AMT alone would
        take the difference out of total tax."""
        ws = _workspace(tmp_path,
                        {"line_17_schedule2_part1": 9000.0},
                        records=[{"wages": 100000.0}],
                        extra={"form_6251": {"amt": 7500.0}})
        with pytest.raises(RB.Blocked, match="line 17"):
            _build(ws)

    def test_a_stale_line_17_below_the_amt_is_simply_rebuilt(self, tmp_path):
        """The ordinary case: the first build pass ran before Step 6.5, so
        line 17 is the 0 it was then. Blocking on that would be a gate firing
        on correct in-progress work."""
        ws = _workspace(tmp_path,
                        {"line_12_standard_deduction": 0,
                         "line_17_schedule2_part1": 0},
                        records=[{"wages": 100000.0}],
                        extra={"form_6251": {"amt": 7500.0}})
        _, derived = _build(ws)
        assert derived["line_17_schedule2_part1"] == 7500.0


class TestAComponentIsNeverAssumed:
    """Every derived line reads its components and believes them, so what the
    components CANNOT be is where the arithmetic's honesty actually lives."""

    def test_an_absent_component_blocks_rather_than_reading_as_zero(self, tmp_path):
        """An absent line is a line nobody has decided. Read as zero it drops
        that income or that tax out of every total below it, while the totals
        still look computed."""
        ws = _workspace(tmp_path, records=[{"wages": 30000.0}])
        result = json.loads((ws / "result.json").read_text(encoding="utf-8"))
        del result["form_1040"]["line_8_schedule1_other"]
        (ws / "result.json").write_text(json.dumps(result), encoding="utf-8")
        with pytest.raises(RB.Blocked, match="line_8_schedule1_other"):
            _build(ws)

    def test_the_absent_component_block_is_the_blocked_exit_code(self, tmp_path):
        ws = _workspace(tmp_path, records=[{"wages": 30000.0}])
        result = json.loads((ws / "result.json").read_text(encoding="utf-8"))
        del result["form_1040"]["line_12_standard_deduction"]
        (ws / "result.json").write_text(json.dumps(result), encoding="utf-8")
        assert RB._main(["--workspace", str(ws)]) == 2

    @pytest.mark.parametrize("field", [
        "line_10_adjustments", "line_12_standard_deduction", "line_19_ctc",
        "line_23_other_taxes", "line_6b_taxable_ss"])
    def test_a_negative_magnitude_blocks(self, tmp_path, field):
        """A negative tax or deduction flows through the sums into a total tax
        below zero, which comes back as a refund nobody is owed. Type and
        finiteness do not catch it — -50,000 is a perfectly good float."""
        ws = _workspace(tmp_path, {field: -50000.0},
                        records=[{"wages": 30000.0}])
        with pytest.raises(RB.Blocked, match="negative"):
            _build(ws)

    def test_the_two_lines_that_MAY_be_negative_are(self, tmp_path):
        """A capital loss and a Schedule 1 net loss are real figures. Refusing
        them would be the gate crying wolf on a correct return."""
        ws = _workspace(tmp_path,
                        {"line_12_standard_deduction": 0,
                         "line_7_capital_gain": -3000.0,
                         "line_8_schedule1_other": -2000.0},
                        records=[{"wages": 30000.0}])
        _, derived = _build(ws)
        assert derived["line_9_total_income"] == 25000.0

    def test_the_negative_set_is_exactly_those_two(self):
        assert RB.MAY_BE_NEGATIVE == {"line_7_capital_gain",
                                      "line_8_schedule1_other"}

    def test_a_DERIVED_line_may_go_negative_and_the_build_stands(self, tmp_path):
        """The sign rule is on the INPUTS only. Line 9 is negative for a large
        enough Schedule 1 loss and line 11 for a taxpayer whose business lost
        money — both returns the IRS accepts. Checking the sign inside the
        reader every rule calls refused them at the moment the arithmetic
        produced the figure, which is the gate firing on correct data."""
        ws = _workspace(tmp_path,
                        {"line_12_standard_deduction": 31500.0,
                         "line_8_schedule1_other": -90000.0},
                        records=[{"wages": 30000.0}])
        _, derived = _build(ws)
        assert derived["line_9_total_income"] == -60000.0
        assert derived["line_11_agi"] == -60000.0
        # Line 15 is where a negative stops mattering, and it has the floor.
        assert derived["line_15_taxable_income"] == 0.0
        assert derived["line_24_total_tax"] == 0.0


class TestLine7IsCheckedAgainstScheduleD:
    """Line 7 is the ONE component with an independent second source in the
    file, so it is the one that can be checked rather than trusted — and the
    failure it catches is the worst-shaped one there is: the gain drops out of
    income while the QDCG worksheet, which reads Schedule D directly, still
    prices it and shrinks the ordinary band by it. Both halves look computed
    and the tax comes out low."""

    def _ws(self, tmp_path, line_7, net_st, net_lt):
        return _workspace(
            tmp_path, {"line_12_standard_deduction": 0,
                       "line_7_capital_gain": line_7},
            schedule_d=(net_st, net_lt), records=[{"wages": 100000.0}])

    def test_a_dropped_gain_blocks(self, tmp_path):
        with pytest.raises(RB.Blocked, match="line 7"):
            _build(self._ws(tmp_path, 0.0, 0.0, 20000.0))

    def test_a_matching_gain_builds(self, tmp_path):
        _, derived = _build(self._ws(tmp_path, 20000.0, 0.0, 20000.0))
        assert derived["line_9_total_income"] == 120000.0

    def test_the_1211_capped_loss_builds(self, tmp_path):
        """Line 7 takes the capped deduction even when Schedule D nets a larger loss."""
        _, derived = _build(self._ws(tmp_path, -3000.0, 0.0, -9000.0))
        assert derived["line_9_total_income"] == 97000.0

    def test_a_loss_deeper_than_schedule_d_blocks(self, tmp_path):
        with pytest.raises(RB.Blocked, match="line 7"):
            _build(self._ws(tmp_path, -9000.0, 0.0, -3000.0))

    def test_a_sign_flipped_line_7_blocks(self, tmp_path):
        with pytest.raises(RB.Blocked, match="line 7"):
            _build(self._ws(tmp_path, 20000.0, 0.0, -20000.0))

    def test_a_line_7_with_no_schedule_d_at_all_blocks(self, tmp_path):
        ws = _workspace(tmp_path, {"line_7_capital_gain": 5000.0},
                        records=[{"wages": 100000.0}], extra={"schedule_d": {}})
        with pytest.raises(RB.Blocked, match="line 7"):
            _build(ws)


class TestThePaymentsSideReachesTheRefund:
    """V1's second slice. Lines 25-38 had the same shape as lines 1-24 — a
    column of figures summed by hand — and two of them had no field at all."""

    def _ws(self, tmp_path, lines=None, extra=None, records=None, name="ws"):
        base = {"line_12_standard_deduction": 0}
        base.update(lines or {})
        ws = _workspace(
            tmp_path, base, extra=extra, name=name,
            records=records if records is not None else [
                {"wages": 30000.0, "federal_withholding_w2": 5000.0}])
        if base.get("line_26_estimated_payments"):
            amount = base["line_26_estimated_payments"]
            _set_federal_payments(ws, [_federal_row("receipt-a", amount)], 1, amount)
        return ws

    def test_the_withholding_lines_are_the_ledgers_own_sums(self, tmp_path):
        _, derived = _build(self._ws(tmp_path, records=[
            {"wages": 30000.0, "federal_withholding_w2": 5000.0},
            {"federal_withholding_1099": 700.0}]))
        assert derived["line_25a_w2_withholding"] == 5000.0
        assert derived["line_25b_1099_withholding"] == 700.0

    def test_line_25d_adds_the_other_withholding(self, tmp_path):
        """25c is the Form 8959 additional-Medicare over-withholding, and it is
        the agent's — but it is IN the total."""
        _, derived = _build(self._ws(tmp_path,
                                     {"line_25c_other_withholding": 450.0}))
        assert derived["line_25d_total_withholding"] == 5450.0

    def test_the_refundable_ACTC_reaches_line_33(self, tmp_path):
        """The defect this slice closes. `compute_child_tax_credit` splits into
        `nonrefundable_used` (line 19) and `refundable_actc`, and line 28 had no
        field — so the computed figure was thrown away and the refund was short
        by it, for exactly the families the credit exists for."""
        _, derived = _build(self._ws(tmp_path,
                                     {"line_28_refundable_actc": 1600.0}))
        assert derived["line_33_total_payments"] == 6600.0
        assert derived["line_34_overpayment"] == 2600.0
        assert derived["line_35a_refund"] == 2600.0

    def test_line_33_sums_every_term(self, tmp_path):
        _, derived = _build(self._ws(tmp_path, {
            "line_25c_other_withholding": 10.0,
            "line_26_estimated_payments": 20.0, "line_27_eic": 30.0,
            "line_28_refundable_actc": 40.0, "line_29_refundable_aotc": 50.0,
            "line_31_schedule3_part2": 60.0, "schedule_3_lines_12_to_14_other_payments": 60.0}))
        assert derived["line_33_total_payments"] == 5210.0

    def test_an_overpayment_and_an_amount_owed_are_mutually_exclusive(self, tmp_path):
        """Both are floored at zero and they are the two sides of one
        comparison. Deriving line 37 as the negation of line 34 would print a
        negative in the box on every refund."""
        _, big_tax = _build(self._ws(tmp_path, records=[{"wages": 30000.0}],
                                     name="owes"))
        assert big_tax["line_37_amount_owed"] == 4000.0
        assert big_tax["line_34_overpayment"] == 0.0
        _, refund = _build(self._ws(tmp_path, {"line_26_estimated_payments": 9000.0},
                                    records=[{"wages": 30000.0}], name="refund"))
        assert refund["line_34_overpayment"] == 5000.0
        assert refund["line_37_amount_owed"] == 0.0

    def test_an_amount_applied_to_next_year_comes_off_the_refund(self, tmp_path):
        _, derived = _build(self._ws(tmp_path, {
            "line_26_estimated_payments": 9000.0,
            "line_36_applied_to_next_year": 2000.0},
            records=[{"wages": 30000.0}], name="applied"))
        assert derived["line_34_overpayment"] == 5000.0
        assert derived["line_35a_refund"] == 3000.0

    def test_applying_more_than_the_overpayment_blocks(self, tmp_path):
        """The one check that has to run AFTER the build: line 36 is a
        component bounded by DERIVED figures, so there is nothing to compare it
        against until the arithmetic has run."""
        ws = self._ws(tmp_path, {"line_26_estimated_payments": 9000.0,
                                 "line_36_applied_to_next_year": 8000.0},
                      records=[{"wages": 30000.0}])
        with pytest.raises(RB.Blocked, match="line 36"):
            _build(ws)

    def test_a_balance_due_return_carrying_nothing_forward_is_not_blocked(
            self, tmp_path):
        """The bound is floored at zero. A return that OWES tax has a negative
        amount available and applies nothing forward, and comparing against the
        raw figure blocked every one of them on a line reading 0 — a gate
        firing on the most ordinary return there is."""
        _, derived = _build(self._ws(tmp_path, {
            "line_38_estimated_tax_penalty": 275.0},
            records=[{"wages": 30000.0}], name="plain"))
        assert derived["line_37_amount_owed"] == 4275.0

    def test_carrying_forward_with_nothing_available_still_blocks(self, tmp_path):
        ws = self._ws(tmp_path, {"line_36_applied_to_next_year": 100.0},
                      records=[{"wages": 30000.0}], name="nothing")
        with pytest.raises(RB.Blocked, match="available"):
            _build(ws)

    def test_the_penalty_narrows_what_may_be_carried_forward(self, tmp_path):
        """The bound is what is AVAILABLE, not line 34, and line 35a floors at
        zero — so carrying forward money the penalty has already consumed would
        not show up as a negative refund. It would VANISH, leaving the penalty
        unpaid on a return that shows nothing owed."""
        ws = self._ws(tmp_path, {"line_26_estimated_payments": 6000.0,
                                 "line_38_estimated_tax_penalty": 275.0,
                                 "line_36_applied_to_next_year": 2000.0},
                      records=[{"wages": 30000.0}], name="squeezed")
        with pytest.raises(RB.Blocked, match="available"):
            _build(ws)
        ok = self._ws(tmp_path, {"line_26_estimated_payments": 6000.0,
                                 "line_38_estimated_tax_penalty": 275.0,
                                 "line_36_applied_to_next_year": 1725.0},
                      records=[{"wages": 30000.0}], name="fits")
        _, derived = _build(ok)
        assert derived["line_35a_refund"] == 0.0
        assert derived["line_37_amount_owed"] == 0.0

    def test_the_estimated_tax_penalty_IS_inside_the_amount_owed(self, tmp_path):
        """The 1040's line-37 instruction says to add the line 38 penalty to
        the amount owed, and `references/tax-and-credits.md` step 9.5 has said
        so all along. The first draft of this slice left it out of both
        settlement lines and shipped a test asserting that was right: $4,000 of
        tax against a $275 penalty came back as $4,000 owed. That is the
        under-statement direction on a figure the taxpayer pays, certified by
        its own test."""
        _, derived = _build(self._ws(tmp_path,
                                     {"line_38_estimated_tax_penalty": 275.0},
                                     records=[{"wages": 30000.0}], name="owe"))
        assert derived["line_37_amount_owed"] == 4275.0
        assert derived["line_34_overpayment"] == 0.0

    def test_the_penalty_comes_out_of_a_refund(self, tmp_path):
        """Line 34 is the form's "amount overpaid" and is taken BEFORE the
        penalty — payments against tax, full stop. The penalty then reduces
        what is actually refunded."""
        _, derived = _build(self._ws(tmp_path, {
            "line_26_estimated_payments": 5000.0,
            "line_38_estimated_tax_penalty": 275.0},
            records=[{"wages": 30000.0}], name="refund"))
        assert derived["line_34_overpayment"] == 1000.0
        assert derived["line_35a_refund"] == 725.0
        assert derived["line_37_amount_owed"] == 0.0

    def test_a_penalty_larger_than_the_overpayment_becomes_a_balance_due(
            self, tmp_path):
        """The case the two formulas have to agree on: both are written from
        the same three figures, so the remainder lands on line 37 without a
        third branch deciding which side the return is on."""
        _, derived = _build(self._ws(tmp_path, {
            "line_26_estimated_payments": 4100.0,
            "line_38_estimated_tax_penalty": 275.0},
            records=[{"wages": 30000.0}], name="both"))
        assert derived["line_34_overpayment"] == 100.0
        assert derived["line_35a_refund"] == 0.0
        assert derived["line_37_amount_owed"] == 175.0

    def test_excess_social_security_larger_than_schedule_3_part_2_blocks(
            self, tmp_path):
        """`schedule_3_line_11_excess_ss` is persisted so the credit stays
        auditable, but it FLOWS INTO line 31, which is what line 33 adds. An
        excess larger than the total it belongs to means line 31 never picked
        it up (the credit is lost) or it is being counted twice."""
        ws = self._ws(tmp_path, {"line_31_schedule3_part2": 100.0},
                      extra=None)
        result = json.loads((ws / "result.json").read_text(encoding="utf-8"))
        result["form_1040"]["schedule_3_line_11_excess_ss"] = 900.0
        (ws / "result.json").write_text(json.dumps(result), encoding="utf-8")
        with pytest.raises(RB.Blocked, match="excess social security"):
            _build(ws)

    def test_an_excess_inside_part_2_is_fine(self, tmp_path):
        ws = self._ws(tmp_path, {"line_31_schedule3_part2": 900.0})
        result = json.loads((ws / "result.json").read_text(encoding="utf-8"))
        result["form_1040"]["schedule_3_line_11_excess_ss"] = 900.0
        (ws / "result.json").write_text(json.dumps(result), encoding="utf-8")
        _, derived = _build(ws)
        assert derived["line_33_total_payments"] == 5900.0

    def test_a_negative_excess_blocks(self, tmp_path):
        ws = self._ws(tmp_path)
        result = json.loads((ws / "result.json").read_text(encoding="utf-8"))
        result["form_1040"]["schedule_3_line_11_excess_ss"] = -50.0
        (ws / "result.json").write_text(json.dumps(result), encoding="utf-8")
        with pytest.raises(RB.Blocked, match="negative one reaches line 33"):
            _build(ws)


class TestOutOfScopeRefuses:

    def test_a_pfic_fund_blocks_the_build(self, tmp_path):
        ws = _workspace(tmp_path, records=[{"ordinary_dividends": 4000.0}],
                        extra={"form_8621_pfic": {"funds": [{"fund_id": "f1"}]}})
        with pytest.raises(RB.OutOfScope, match="PFIC"):
            _build(ws)

    def test_a_reclassified_total_with_no_funds_is_still_out_of_scope(self, tmp_path):
        """`reclassified_from_line_3b` is a SIBLING of `funds`, not an entry in
        it. Keyed on `funds` alone, a section §1291 has reworked reads as in
        scope, and the builder rebuilds line 3b from the ledger — restoring the
        ordinary/qualified treatment §1291 removed, which is the one outcome
        this refusal exists to prevent."""
        ws = _workspace(tmp_path, records=[{"ordinary_dividends": 4000.0}],
                        extra={"form_8621_pfic": {
                            "funds": [], "reclassified_from_line_3b": 8000.0}})
        with pytest.raises(RB.OutOfScope, match="PFIC"):
            _build(ws)

    def test_a_counterfactual_is_not_evidence_that_1291_ran(self, tmp_path):
        """`line_16_regular_tax` is what the return WOULD have been WITHOUT
        §1291 — an audit trail the PFIC computation records, not a sign it
        changed a line. This is the one predicate where a FALSE POSITIVE is the
        dangerous direction, because it grants the pass: read as evidence, a
        return with a typed refund and no PFIC at all came back NOT CHECKED."""
        ws = _workspace(tmp_path, {"line_35a_refund": 5000.0},
                        records=[{"ordinary_dividends": 4000.0}],
                        extra={"form_8621_pfic": {"funds": [],
                                                  "line_16_regular_tax": 100.0}})
        assert RB._main(["--workspace", str(ws), "--check"]) == 2

    def test_every_field_of_the_shipped_pfic_section_is_decided(self):
        """No gap between evidence and not-evidence. A field added to the
        section lands on one side or the other, and the side that grants a
        waiver is the one nothing else checks."""
        section = json.loads(
            (REPO / "agents" / "templates" / "result_template.json").read_text(
                encoding="utf-8"))["form_8621_pfic"]
        keys = {k for k in section if not k.startswith("_")}
        not_evidence = {
            "funds",                        # handled separately: a LIST, not a number
            "all_complete",                 # a completeness flag, not an amount
            "total_ordinary_income_current",  # components of the add-on below
            "total_nonexcess_ordinary",
            "total_deferred_tax",
            "total_interest",
            "line_15_pfic_ordinary_income",
            "line_9_regular_total_income",  # the counterfactual return, WITHOUT §1291
            "line_11_regular_agi",
            "line_15_regular_taxable_income",
            "line_16_regular_tax",
            "line_24_regular_total_tax",
            "line_24_with_addon",           # line 24 restated; `line_24_addon` is the move
        }
        assert keys == set(RB._PFIC_EVIDENCE) | not_evidence

    def test_an_empty_pfic_section_does_not(self, tmp_path):
        """The template ships the section, and `_include_if` prose is not a
        gate. An all-zero section with no funds is a return with no PFIC."""
        ws = _workspace(tmp_path, records=[{"ordinary_dividends": 4000.0}],
                        extra={"form_8621_pfic": {"funds": []}})
        _, derived = _build(ws)
        assert derived["line_3b_ordinary_dividends"] == 4000.0

    def test_the_pfic_refusal_is_the_blocked_exit_code(self, tmp_path):
        ws = _workspace(tmp_path, records=[{"ordinary_dividends": 4000.0}],
                        extra={"form_8621_pfic": {"funds": [{"fund_id": "f1"}]}})
        assert RB._main(["--workspace", str(ws)]) == 2

    def test_a_pfic_return_the_tax_table_cannot_price_is_not_waived(self, tmp_path):
        """Out of scope is a pass, so it is granted only where the cache can
        price line 16: the Tax Table ceiling for any return, and its rows for
        the hand-kept line 15 below it."""
        pfic = {"form_8621_pfic": {"funds": [{"fund_id": "f1"}]}}
        law = _law()
        del law["federal"]["tax_table"]
        ws = _workspace(tmp_path, records=[{"ordinary_dividends": 4000.0}], extra=pfic, law=law, name="none")
        with pytest.raises(RB.Unpriceable, match="max_taxable_income"):
            _build(ws)
        law["federal"]["tax_table"] = {"worksheet_min_income": 100000, "max_taxable_income": 100000}
        ws = _workspace(tmp_path, {"line_15_taxable_income": 50000}, records=[{"ordinary_dividends": 4000.0}],
                        extra=pfic, law=law, name="ceiling")
        with pytest.raises(RB.Unpriceable, match="row_segments"):
            _build(ws)
        ws = _workspace(tmp_path, {"line_15_taxable_income": 150000}, records=[{"ordinary_dividends": 4000.0}],
                        extra=pfic, law=law, name="above")
        with pytest.raises(RB.OutOfScope, match="PFIC"):
            _build(ws)

    def test_preferential_income_with_no_breakpoints_refuses(self, tmp_path):
        """The shared guard: a cache whose `capital_gains_rates` was never
        fetched must not price qualified dividends at ordinary rates.

        `Unpriceable`, not `OutOfScope`: an unfetched cache is a return nobody
        can compute yet, and the check-mode pass out-of-scope now carries would
        have let one into a filing package."""
        law = _law()
        law["federal"]["capital_gains_rates"] = {}
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"qualified_dividends": 5000.0,
                                  "ordinary_dividends": 5000.0}], law=law)
        with pytest.raises(RB.Unpriceable, match="tax_law|Capital gains"):
            _build(ws)

    def test_no_preferential_income_still_builds_without_breakpoints(self, tmp_path):
        """A wages-only return has nothing for a breakpoint to price, and
        refusing it would be the gate crying wolf on correct data."""
        law = _law()
        law["federal"]["capital_gains_rates"] = {}
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"wages": 30000.0}], law=law)
        _, derived = _build(ws)
        assert derived["line_16_tax"] == 4000.0

    def test_missing_brackets_refuse(self, tmp_path):
        law = _law()
        law["federal"]["filing_statuses"] = {}
        ws = _workspace(tmp_path, records=[{"wages": 30000.0}], law=law)
        with pytest.raises(RB.Unpriceable, match="brackets"):
            _build(ws)

    def test_a_negative_total_in_an_UNSIGNED_category_is_a_block_not_a_waiver(
            self, tmp_path):
        """Only `ss_benefits` may go negative, and only that one is a line with
        no convention to derive. Any other category summing negative is corrupt
        data — `load_ledger` refuses it record by record — and must not share
        the verdict that `--check` now records as a pass."""
        with pytest.raises(RB.Blocked, match="may be negative") as caught:
            RB.ledger_income([T.LedgerRecord(
                doc_id="d1", file="documents/a.pdf", form_type="1099-INT",
                payer="p", person="primary",
                key_boxes=(("taxable_interest", -100.0),),
                skipped=None, second_read=None)])
        assert not isinstance(caught.value, RB.OutOfScope)

    def test_a_net_negative_social_security_total_refuses(self, tmp_path):
        """Repayments exceeding gross benefits: the tie-out already records
        that line 6a has no convention for it. Writing a negative gross benefit
        would be inventing one.

        BLOCKED and not OUT OF SCOPE, because this refusal is about ONE LINE
        and fires mid-build: the pass would waive the comparison of every other
        line, and a hand-typed line 35a refund went through all three gates
        that way."""
        ws = _workspace(tmp_path, records=[{"ss_benefits": -4000.0}])
        with pytest.raises(RB.Blocked, match="NEGATIVE") as caught:
            _build(ws)
        assert not isinstance(caught.value, RB.OutOfScope)

    def test_a_typed_refund_is_not_waived_by_the_line_6a_refusal(self, tmp_path):
        """The failure that made the distinction: no payments, no tax, and a
        line 35a of $5,000 — waived by an out-of-scope pass, and a filing
        package assembled on it."""
        ws = _workspace(tmp_path, {"line_35a_refund": 5000.0},
                        records=[{"ss_benefits": -4000.0}])
        assert RB._main(["--workspace", str(ws), "--check"]) == 2

    @pytest.mark.parametrize("value", [float("nan"), float("inf")])
    def test_a_non_finite_component_refuses(self, tmp_path, value):
        """`json.loads` accepts NaN and Infinity, both pass an isinstance
        check, and then every comparison they touch is False — `max(0, nan)` is
        nan and the whole return prices at nan without raising anywhere."""
        ws = _workspace(tmp_path, records=[{"wages": 1000.0}])
        result = json.loads((ws / "result.json").read_text(encoding="utf-8"))
        result["form_1040"]["line_8_schedule1_other"] = value
        # `json.dumps` emits the bare NaN / Infinity literals that `json.loads`
        # then accepts — which is the whole reason the guard has to exist.
        (ws / "result.json").write_text(json.dumps(result), encoding="utf-8")
        with pytest.raises(RB.ReturnBuilderError, match="finite"):
            _build(ws)

    def test_a_string_component_refuses(self, tmp_path):
        ws = _workspace(tmp_path, {"line_10_adjustments": "1,200"},
                        records=[{"wages": 1000.0}])
        with pytest.raises(RB.ReturnBuilderError, match="finite number"):
            _build(ws)


class TestItDoesNotRepublishAnUnchangedReturn:
    """V8's validation receipt binds each gate's verdict to the DIGEST of the
    files it read, so rewriting an identical `result.json` invalidates a pass
    that is still true and `/tax-generate --filing-package` then refuses a
    package whose gates did run. This is a contract, not an optimization."""

    def test_a_second_run_leaves_the_file_untouched(self, tmp_path):
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"wages": 30000.0}])
        assert RB._main(["--workspace", str(ws)]) == 0
        first = (ws / "result.json").read_bytes()
        stamp = (ws / "result.json").stat().st_mtime_ns
        assert RB._main(["--workspace", str(ws)]) == 0
        assert (ws / "result.json").read_bytes() == first
        assert (ws / "result.json").stat().st_mtime_ns == stamp

    def test_the_second_run_says_it_wrote_nothing(self, tmp_path, capsys):
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"wages": 30000.0}])
        RB._main(["--workspace", str(ws)])
        capsys.readouterr()
        RB._main(["--workspace", str(ws)])
        assert "nothing written" in capsys.readouterr().out

    def test_it_is_idempotent_so_the_skill_may_run_it_twice(self, tmp_path):
        """The skill invokes it once before the credits and once after: the
        second pass is the same command over a fuller return."""
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"wages": 30000.0}])
        RB._main(["--workspace", str(ws)])
        after_first = json.loads((ws / "result.json").read_text(encoding="utf-8"))
        after_first["form_1040"]["line_19_ctc"] = 1000.0
        (ws / "result.json").write_text(json.dumps(after_first), encoding="utf-8")
        RB._main(["--workspace", str(ws)])
        final = json.loads((ws / "result.json").read_text(encoding="utf-8"))
        assert final["form_1040"]["line_21_total_credits"] == 1000.0
        assert final["form_1040"]["line_24_total_tax"] == 3000.0

    @pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
    def test_the_written_file_is_owner_only(self, tmp_path):
        """The one privacy property of this module a test can hold, and it is
        pinned to 0600 exactly rather than to "no group or other bits". The
        write goes through `secure_fs.write_secure`, which secures the
        descriptor before the first byte; a later refactor to a plain
        `path.write_text` would publish the whole return at the umask default
        and nothing else in the suite would notice."""
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"wages": 30000.0}])
        RB._main(["--workspace", str(ws)])
        assert (ws / "result.json").stat().st_mode & 0o777 == 0o600

    def test_the_bytes_match_the_other_writer_of_this_file(self, tmp_path):
        """`rollover.apply_changes` also publishes `result.json`, as
        `json.dumps(document, indent=2)` with no trailing newline. Two writers
        with two byte-formats churn the digest V8's receipt binds each gate's
        verdict to — which is the thing this whole class is about."""
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"wages": 30000.0}])
        RB._main(["--workspace", str(ws)])
        raw = (ws / "result.json").read_bytes()
        assert raw == json.dumps(json.loads(raw), indent=2).encode()

    def test_nothing_outside_form_1040_is_disturbed(self, tmp_path):
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"wages": 30000.0}],
                        extra={"california_540": {"ca_tax": 1234.0},
                               "meta": {"tax_year": 2026, "filing_status": "MFJ",
                                        "limitations": ["one"]}})
        RB._main(["--workspace", str(ws)])
        written = json.loads((ws / "result.json").read_text(encoding="utf-8"))
        assert written["california_540"] == {"ca_tax": 1234.0}
        assert written["meta"]["limitations"] == ["one"]


class TestTheCheckMode:

    def test_a_disagreeing_line_is_the_blocked_exit_code(self, tmp_path):
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0,
                                   "line_24_total_tax": 99.0},
                        records=[{"wages": 30000.0}])
        assert RB._main(["--workspace", str(ws), "--check"]) == 2

    def test_check_writes_nothing(self, tmp_path):
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0,
                                   "line_24_total_tax": 99.0},
                        records=[{"wages": 30000.0}])
        before = (ws / "result.json").read_bytes()
        RB._main(["--workspace", str(ws), "--check"])
        assert (ws / "result.json").read_bytes() == before

    def test_check_names_the_line_and_both_figures(self, tmp_path, capsys):
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0,
                                   "line_24_total_tax": 99.0},
                        records=[{"wages": 30000.0}])
        RB._main(["--workspace", str(ws), "--check"])
        err = capsys.readouterr().err
        assert "line 24" in err and "99.00" in err and "4,000.00" in err

    def test_a_built_return_passes_its_own_check(self, tmp_path):
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"wages": 30000.0}])
        assert RB._main(["--workspace", str(ws)]) == 0
        assert RB._main(["--workspace", str(ws), "--check"]) == 0


class TestTheCheckIsReceipted:
    """Step 12.6 writes its verdict into `validation_receipt.json`, so
    `/tax-generate --filing-package` can prove the derived lines were checked
    against the inputs that are here now (V8). Without it the check was a gate
    an agent could skip with nothing downstream able to tell."""

    def _entry(self, ws):
        data = json.loads((ws / RC.RECEIPT_NAME).read_text(encoding="utf-8"))
        return data["gates"].get(RB.GATE)

    def test_a_passing_check_records_a_pass_bound_to_what_it_read(self, tmp_path):
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"wages": 30000.0}])
        assert RB._main(["--workspace", str(ws)]) == 0
        assert RB._main(["--workspace", str(ws), "--check"]) == 0
        entry = self._entry(ws)
        assert entry["outcome"] == RC.PASS
        names = {v["name"] for v in entry["inputs"].values()}
        assert names == {"result.json", "parse_ledger.json",
                         "taxpayer_profile.json", "tax_law_2026.json"}

    def test_a_disagreeing_check_is_recorded_rather_than_left_unwritten(self, tmp_path):
        """"This gate disagreed" and "this gate never ran" are both refusals,
        and only one of them is answered by running the gate."""
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0,
                                   "line_24_total_tax": 99.0},
                        records=[{"wages": 30000.0}])
        assert RB._main(["--workspace", str(ws), "--check"]) == 2
        assert self._entry(ws)["outcome"] == "FAILED"

    def test_a_refused_return_is_recorded_as_blocked(self, tmp_path):
        """A return this slice will not build is a different remedy from one
        whose line is stale, so the receipt says which."""
        ws = _workspace(tmp_path, {"line_12_standard_deduction": -50000.0},
                        records=[{"wages": 30000.0}])
        assert RB._main(["--workspace", str(ws), "--check"]) == 2
        assert self._entry(ws)["outcome"] == "BLOCKED"

    def test_a_check_that_could_not_run_records_nothing(self, tmp_path):
        """Exit 1 is "no verdict". A receipt here would say the gate ran and
        disagreed, sending the agent after a line when the input is missing."""
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"wages": 30000.0}])
        (ws / "tax_law_2026.json").unlink()
        assert RB._main(["--workspace", str(ws), "--check"]) == 1
        assert not (ws / RC.RECEIPT_NAME).exists()

    def test_the_write_mode_certifies_nothing(self, tmp_path):
        """It rewrites the very file a receipt would be bound to; a verdict
        recorded there would be stale before the command returned."""
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0,
                                   "line_24_total_tax": 99.0},
                        records=[{"wages": 30000.0}])
        assert RB._main(["--workspace", str(ws)]) == 0
        assert not (ws / RC.RECEIPT_NAME).exists()

    def test_the_receipt_holds_the_bytes_the_builder_PARSED(self, tmp_path,
                                                            monkeypatch):
        """Hashing the paths in a second read left a window: a `result.json`
        replaced between the hash and the parse produced a PASS bound to bytes
        the builder never evaluated, and the same check re-run a second later
        exited 2 on the file the receipt said was fine.

        Asserted at the CALL, because the two orders agree on every workspace
        that holds still — which is exactly why the defect survived a suite
        that only ever looked at the result."""
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"wages": 30000.0}])
        RB._main(["--workspace", str(ws)])
        seen: dict = {}
        real = RC.gate_inputs

        def watching(workspace, gate, *, contents=None):
            seen["contents"] = contents
            return real(workspace, gate, contents=contents)

        monkeypatch.setattr(RB.receipt, "gate_inputs", watching)
        assert RB._main(["--workspace", str(ws), "--check"]) == 0
        passed = seen["contents"] or {}
        assert set(passed) == {"result.json", "parse_ledger.json",
                               "taxpayer_profile.json", "tax_law_2026.json"}
        assert passed["result.json"] == (ws / "result.json").read_bytes()

    def test_a_derived_line_edited_after_the_check_invalidates_it(self, tmp_path):
        """The failure mode the receipt closes: pass Step 12.6, then edit line
        24, then assemble a filing package on a check that never saw it."""
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"wages": 30000.0}])
        RB._main(["--workspace", str(ws)])
        assert RB._main(["--workspace", str(ws), "--check"]) == 0
        assert RC.verify(ws, required=(RB.GATE,)).valid
        result = json.loads((ws / "result.json").read_text(encoding="utf-8"))
        result["form_1040"]["line_24_total_tax"] = 99.0
        (ws / "result.json").write_text(json.dumps(result), encoding="utf-8")
        report = RC.verify(ws, required=(RB.GATE,))
        assert not report.valid
        assert any("result.json changed" in r for r in report.reasons)

    def test_a_return_this_module_does_not_govern_passes_the_check(
            self, tmp_path, capsys):
        """A computed PFIC fund keeps lines 1-38 with the agent, so there is no
        verdict here to fail. Refusing would put this gate between a correct
        return and its filing package for ever, with `--draft` — NOT VALIDATED
        stamped across a return that is fine — as the only way past."""
        ws = _workspace(tmp_path, records=[{"ordinary_dividends": 4000.0}],
                        extra={"form_8621_pfic": {"funds": [{"fund_id": "f1"}]}})
        assert RB._main(["--workspace", str(ws), "--check"]) == 0
        assert self._entry(ws)["outcome"] == RC.NOT_APPLICABLE
        assert RC.verify(ws, required=(RB.GATE,)).valid
        # On STDOUT: the run succeeded, and a reader that prints stderr only on
        # a non-zero exit would otherwise see an empty stdout and read it as a
        # clean check.
        out = capsys.readouterr()
        assert "NOT CHECKED" in out.out and "NOT CHECKED" not in out.err

    def test_a_return_that_is_out_of_scope_AND_wrong_is_still_blocked(self, tmp_path):
        """Scope is decided LAST, and this is why. Decided first, one field read
        before the return had been looked at at all waived every other refusal:
        a negative line 23 on a PFIC return came back NOT CHECKED, was recorded
        as a pass, and reached a filing package as a refund nobody is owed."""
        ws = _workspace(tmp_path, {"line_23_other_taxes": -4000.0},
                        records=[{"ordinary_dividends": 4000.0}],
                        extra={"form_8621_pfic": {"funds": [{"fund_id": "f1"}]}})
        assert RB._main(["--workspace", str(ws), "--check"]) == 2
        assert self._entry(ws)["outcome"] == "BLOCKED"

    def test_the_same_return_still_refuses_to_be_BUILT(self, tmp_path):
        """The point of the refusal is that this module must not WRITE those
        lines here — §1291 moves amounts out of 3a and 3b after the broker
        reported them, and rebuilding from the ledger restores the qualified
        treatment it forbids."""
        ws = _workspace(tmp_path, records=[{"ordinary_dividends": 4000.0}],
                        extra={"form_8621_pfic": {"funds": [{"fund_id": "f1"}]}})
        assert RB._main(["--workspace", str(ws)]) == 2
        assert not (ws / RC.RECEIPT_NAME).exists()

    def test_a_cache_that_cannot_price_the_return_outranks_the_waiver(self, tmp_path):
        """The waiver is granted after `_context`, so a return this module does
        not govern AND cannot price is BLOCKED. Asked earlier it came back NOT
        CHECKED — a cache with no brackets certified, which is the one thing
        AGENTS.md §2 says nothing downstream catches."""
        law = _law()
        law["federal"]["filing_statuses"] = {}
        ws = _workspace(tmp_path, records=[{"ordinary_dividends": 4000.0}], law=law,
                        extra={"form_8621_pfic": {"funds": [{"fund_id": "f1"}]}})
        assert RB._main(["--workspace", str(ws), "--check"]) == 2
        assert self._entry(ws)["outcome"] == "BLOCKED"

    def test_an_unfetched_cache_is_not_an_out_of_scope_pass(self, tmp_path):
        """The separation `Unpriceable` exists for. A cache with no capital-gains
        breakpoints is a return nobody can compute yet (AGENTS.md §2) — folded
        in with the returns this module declines to govern, it would have ridden
        into a filing package under that pass."""
        law = _law()
        law["federal"]["capital_gains_rates"] = {}
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"qualified_dividends": 5000.0,
                                  "ordinary_dividends": 5000.0}], law=law)
        assert RB._main(["--workspace", str(ws), "--check"]) == 2
        assert self._entry(ws)["outcome"] == "BLOCKED"
        assert not RC.verify(ws, required=(RB.GATE,)).valid

    def test_a_document_arriving_afterwards_does_not_fire_this_gate(self, tmp_path):
        """The derived lines are a function of the four files this gate reads.
        An unparsed document cannot have moved one, so invalidating here would
        fire on correct work — the tie-out's own entry is what covers the
        documents, and a filing package needs both."""
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0},
                        records=[{"wages": 30000.0}])
        RB._main(["--workspace", str(ws)])
        RB._main(["--workspace", str(ws), "--check"])
        (ws / "documents" / "late_1099.pdf").write_bytes(b"%PDF-1.4 thursday\n")
        assert RC.verify(ws, required=(RB.GATE,)).valid
        RC.record(ws, "tie_out", RC.PASS)   # ...and the gate that DOES cover them
        (ws / "documents" / "later_1099.pdf").write_bytes(b"%PDF-1.4 friday\n")
        assert not RC.verify(ws, required=("tie_out",)).valid


class TestTheReportAndTheOrder:

    def test_the_lines_are_reported_in_the_forms_own_order(self):
        """Sorted from the field names, so 9 comes before 11 and 13a before
        13b. A hand-kept order would be a third copy of the form's numbering,
        after the field name and the sort key, and the one nothing checks."""
        assert RB.DERIVED_ORDER == (
            "line_1a_wages", "line_1z_total_wages",
            "line_2a_tax_exempt_interest", "line_2b_taxable_interest",
            "line_3a_qualified_dividends", "line_3b_ordinary_dividends",
            "line_6a_social_security", "line_9_total_income", "line_11_agi",
            "line_14_total_deductions", "line_15_taxable_income",
            "line_16_tax", "line_17_schedule2_part1",
            "line_18_tax_plus_schedule2", "line_21_total_credits",
            "line_22_tax_minus_credits", "line_24_total_tax",
            "line_25a_w2_withholding", "line_25b_1099_withholding",
            "line_25d_total_withholding", "line_26_estimated_payments", "line_33_total_payments",
            "line_34_overpayment", "line_35a_refund", "line_37_amount_owed")

    def test_every_derived_line_has_a_stated_rule(self):
        assert set(RB.RULES) == set(RB.DERIVED_ORDER) | {
            "line_8_schedule1_other", "line_10_adjustments", "line_13a_qbi_deduction",
            "line_23_other_taxes", "line_38_estimated_tax_penalty"}
        assert all(RB.RULES[f].strip() for f in RB.DERIVED_ORDER)

    def test_the_report_names_the_rule_not_just_the_figures(self, tmp_path, capsys):
        """The agent is told to fix the COMPONENT rather than the line, so a
        bare `line 24: 99.00 -> 4,000.00` leaves it guessing at what to look
        at."""
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0,
                                   "line_24_total_tax": 99.0},
                        records=[{"wages": 30000.0}])
        RB._main(["--workspace", str(ws), "--check"])
        err = capsys.readouterr().err
        assert "(22 + 23)" in err

    def test_an_unusable_recorded_line_is_simply_rebuilt(self, tmp_path):
        """A line already on the return that is not a usable number — a bool, a
        string, a NaN — is one the build REPLACES, not one it refuses over. The
        refusal is for a COMPONENT: the difference is between reading a line and
        reporting on one."""
        ws = _workspace(tmp_path, {"line_12_standard_deduction": 0,
                                   "line_24_total_tax": True},
                        records=[{"wages": 30000.0}])
        _, derived = _build(ws)
        assert derived["line_24_total_tax"] == 4000.0
        changes = {c.field: c for c in RB.differences(
            json.loads((ws / "result.json").read_text(encoding="utf-8")), derived)}
        assert changes["line_24_total_tax"].was is None


class TestTheCacheGoesThroughTheSharedReader:
    """`tax_law_fetcher.load_tax_law` is the ONE read site every consumer
    shares, and it refuses two things a plain JSON read does not."""

    def test_a_non_finite_figure_anywhere_in_the_cache_refuses(self, tmp_path):
        """A NaN bracket rate passes the "is this a non-empty list" check and
        then defeats every comparison inside the worksheet — which is how a
        corrupt cache prices a whole preferential stack at 0%."""
        law = _law()
        law["federal"]["filing_statuses"]["mfj"]["brackets"][0]["rate"] = float("nan")
        ws = _workspace(tmp_path, records=[{"wages": 30000.0}], law=law)
        with pytest.raises(RB.ReturnBuilderError, match="non-finite"):
            _build(ws)

    @pytest.mark.skipif(os.name == "nt", reason="POSIX symlink")
    def test_a_cache_reached_through_a_symlink_refuses(self, tmp_path):
        """`is_reparse_point`, not `is_symlink`: the latter reads False for an
        NTFS junction. The target is kept INSIDE the workspace on purpose —
        one pointing out is refused a step earlier, by the path check, so only
        this shape exercises the reparse-point rule."""
        ws = _workspace(tmp_path, records=[{"wages": 30000.0}])
        real = ws / "cache_real.json"
        real.write_text(json.dumps(_law()), encoding="utf-8")
        (ws / "tax_law_2026.json").unlink()
        (ws / "tax_law_2026.json").symlink_to(real.name)
        with pytest.raises(RB.ReturnBuilderError, match="symlink|junction"):
            _build(ws)

    @pytest.mark.skipif(os.name == "nt", reason="POSIX symlink")
    def test_a_cache_pointing_OUT_of_the_workspace_refuses(self, tmp_path):
        ws = _workspace(tmp_path, records=[{"wages": 30000.0}])
        real = tmp_path / "elsewhere.json"
        real.write_text(json.dumps(_law()), encoding="utf-8")
        (ws / "tax_law_2026.json").unlink()
        (ws / "tax_law_2026.json").symlink_to(real)
        with pytest.raises(RB.ReturnBuilderError, match="traversal"):
            _build(ws)


class TestTheCouldNotRunCode:
    """1 is "could not run", 2 is "blocked". A missing input is the first: the
    workspace is not ready, and reporting it as a block would tell the agent a
    return was refused when nothing was ever read."""

    def test_a_missing_workspace_is_one(self, tmp_path):
        assert RB._main(["--workspace", str(tmp_path / "nope")]) == 1

    def test_a_missing_ledger_is_one(self, tmp_path):
        ws = _workspace(tmp_path, records=[{"wages": 1.0}])
        (ws / "parse_ledger.json").unlink()
        assert RB._main(["--workspace", str(ws)]) == 1

    def test_a_malformed_result_is_one(self, tmp_path):
        ws = _workspace(tmp_path, records=[{"wages": 1.0}])
        (ws / "result.json").write_text("{ not json", encoding="utf-8")
        assert RB._main(["--workspace", str(ws)]) == 1

    def test_a_missing_tax_law_cache_is_one(self, tmp_path):
        ws = _workspace(tmp_path, records=[{"wages": 1.0}])
        (ws / "tax_law_2026.json").unlink()
        assert RB._main(["--workspace", str(ws)]) == 1

    def test_a_ledger_the_gate_rejects_is_one(self, tmp_path):
        """Not 2. The ledger is `tax-parse`'s output and its own gate reports
        it; this module has no verdict to give about a return it never read."""
        ws = _workspace(tmp_path, records=[{"wages": 1.0}])
        (ws / "parse_ledger.json").write_text(
            json.dumps({"records": [{"doc_id": "x"}]}), encoding="utf-8")
        assert RB._main(["--workspace", str(ws)]) == 1

    def test_no_filing_status_anywhere_is_one(self, tmp_path):
        ws = _workspace(tmp_path, records=[{"wages": 1.0}])
        (ws / "result.json").write_text(
            json.dumps({"meta": {"tax_year": 2026}, "form_1040": {}}),
            encoding="utf-8")
        (ws / "taxpayer_profile.json").write_text(json.dumps({"tax_year": 2026}),
                                                  encoding="utf-8")
        assert RB._main(["--workspace", str(ws)]) == 1

    def test_a_later_profile_edit_neither_re_prices_the_return_nor_is_ignored(self, tmp_path):
        """The old status used to win, and a corrected profile left both PDFs with the tax of the wrong one."""
        ws = _workspace(tmp_path, records=[{"wages": 1.0}])
        profile = json.loads((ws / "taxpayer_profile.json").read_text(
            encoding="utf-8"))
        profile["filing_status"] = "Single"
        (ws / "taxpayer_profile.json").write_text(json.dumps(profile),
                                                  encoding="utf-8")
        result = json.loads((ws / "result.json").read_text(encoding="utf-8"))
        assert RB._filing_status({}, result) == "MFJ"
        with pytest.raises(RB.Blocked, match="Two filing statuses"):
            RB._filing_status(profile, result)


class TestTheSkillTellsTheAgentToRunIt:

    def _skill(self, name):
        return (REPO / ".agents" / "skills" / name / "SKILL.md").read_text(
            encoding="utf-8")

    def test_tax_compute_names_the_module_and_all_three_exit_codes(self):
        text = self._skill("tax-compute")
        assert "-m agents.lib.return_builder" in text
        section = text.split("return_builder")[1]
        for code in ("Exit 0", "Exit 2", "Exit 1"):
            assert code in section, code

    def test_the_skill_says_only_the_check_writes_the_receipt(self):
        """The build mode rewrites `result.json` and certifies nothing, so an
        agent that runs the two in the other order has a receipt bound to a
        file that changed underneath it — and /tax-generate refuses. The order
        is a rule the skill has to state, not one the exit codes imply."""
        text = self._skill("tax-compute")
        section = text.split("Step 12.6")[1].split("Step 12.7")[0]
        assert "receipt" in section
        assert "--filing-package" in section

    def test_tax_generate_names_all_three_gates_behind_the_refusal(self):
        """The refusal names which gate is stale; a skill that lists two of the
        three sends the agent to re-run the wrong step."""
        text = self._skill("tax-generate")
        for step in ("Step 0.7", "Step 12.6", "Step 12.7"):
            assert step in text, step

    def test_the_skill_does_not_ask_the_agent_to_type_a_derived_line(self):
        """The reference file's line-9 formula is the instruction this module
        replaces. It may still SHOW the form's arithmetic — a reader needs to
        know what line 9 is — but it must name the builder as what does it."""
        text = (REPO / ".agents" / "skills" / "tax-compute" / "references"
                / "income-and-agi.md").read_text(encoding="utf-8")
        assert "return_builder" in text


def _federal_row(payment_id, amount, *, kind="estimate", date="2026-04-15", person="primary", year=2026):
    return {"payment_id": payment_id, "amount": amount, "kind": kind, "tax_year": year,
            "date": date, "person": person}


def _reviewed_remittance(row, source_ref):
    return {"source_ref": source_ref, **{key: row[key] for key in ("kind", "tax_year", "date", "amount", "person")}}


def _set_federal_payments(ws, rows, count, total, *, carry=None, config=None, status="MFJ"):
    path = ws / "taxpayer_profile.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    profile["filing_status"] = status
    profile["prior_year"] = {"estimated_payments_applied": carry}
    profile["estimated_payments"] = {
        "federal": rows,
        "federal_review": {"confirmed": True, "tax_year": 2026, "estimate_count": count,
                           "estimate_total": total},
        "federal_2210": config,
    }
    path.write_text(json.dumps(profile), encoding="utf-8")
    return profile


def _waiver_payments(*rows):
    from agents.lib.tax_computations.federal.payments import FederalPayments
    return FederalPayments(2026, "MFJ", tuple(rows))


@pytest.mark.parametrize(("rows", "allowed"), [
    ((), False),                                                           # nothing paid
    (({"kind": "balance_due", "date": "2027-01-29", "amount": 100.0},), False),  # part paid
    (({"kind": "balance_due", "date": "2027-02-02", "amount": 4000.0},), False),  # paid late
    (({"kind": "balance_due", "date": "2027-02-01", "amount": 4000.0},), True),   # Jan 31 is a Sunday
])
def test_the_january_exception_needs_the_balance_paid_by_january_31(rows, allowed):
    """§6654(h): filed AND paid in full by January 31. The flag alone zeroed
    the fourth installment with the balance unpaid, under-stating line 38."""
    from agents.lib.tax_computations.federal.payments import _check_january_waiver
    payments = _waiver_payments(*rows)
    if allowed:
        _check_january_waiver(payments, 4000.0)
    else:
        with pytest.raises(ValueError, match="January 31 exception"):
            _check_january_waiver(payments, 4000.0)
    _check_january_waiver(_waiver_payments(), 0.0)  # nothing owed: nothing to pay


def test_the_regular_method_needs_the_prior_year_prong():
    """Leaving out the prior-year tax can only RAISE the required payment, and
    line 38 is now written to the return from it."""
    from agents.lib.tax_computations.federal.payments import form_2210_workpaper
    form = {"line_24_total_tax": 10000, "line_25d_total_withholding": 8000}
    config = {"method": "regular", "schedule_3_refundable_credits": 0, "excluded_current_year_tax": 0}
    law = {"federal": {"underpayment_rates": []}}
    with pytest.raises(ValueError, match="needs the prior-year tax"):
        form_2210_workpaper(form, _waiver_payments(), config, law)
    with pytest.raises(ValueError, match="must be a boolean"):
        form_2210_workpaper(form, _waiver_payments(), dict(config, no_prior_year_return_confirmed="yes"), law)
    try:
        form_2210_workpaper(form, _waiver_payments(), dict(config, no_prior_year_return_confirmed=True), law)
    except ValueError as exc:
        assert "prior-year tax" not in str(exc)


def test_an_unsubstantiated_line_26_refuses_the_builder_and_both_final_gates(tmp_path):
    ws = _workspace(tmp_path, {"line_26_estimated_payments": 15000})
    path = ws / "taxpayer_profile.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    profile["prior_year"] = {"estimated_payments_applied": 1000}
    path.write_text(json.dumps(profile), encoding="utf-8")
    with pytest.raises(RB.Blocked, match="reviewed federal payments"):
        _build(ws)
    assert RB._main(["--workspace", str(ws), "--check"]) == 2
    assert T._main(["--workspace", str(ws)]) == 2


@pytest.mark.parametrize(("rows", "count", "total", "carry", "message"), [
    ([_federal_row("q1", 500)], 2, 1000, 0, "count or total"),
    ([_federal_row("q1", 500)] * 2, 2, 1000, 0, "duplicates"),
    ([_federal_row("q1", 500, year=2025)], 1, 500, 0, "wrong federal tax year"),
    ([_federal_row("q1", 500)], 1, 500, 1000, "prior-year credit"),
    ([_federal_row("q1", float("nan"))], 1, 500, 0, "finite"),
    ([_federal_row("q1", 500, date="20260415")], 1, 500, 0, "effective date"),
])
def test_invalid_payments_are_blocked_instead_of_changing_the_claim(tmp_path, rows, count, total, carry, message):
    ws = _workspace(tmp_path)
    _set_federal_payments(ws, rows, count, total, carry=carry)
    with pytest.raises(RB.Blocked, match=message):
        _build(ws)


@pytest.mark.parametrize("date,confirmation,accepted", [
    ("2027-01-15", None, True),   # Fourth installment for 2026, the last date without review.
    ("2027-01-19", None, False),  # Late fourth installment, or next year's.
    ("2027-04-15", None, False),  # The 2027 first installment's own due date.
    ("2027-04-15", False, False),
    ("2027-04-15", True, True),
    ("2027-06-15", None, False),
    ("2027-06-15", "true", False),
    ("2027-06-15", True, True),
])
def test_late_estimate_needs_credit_confirmed_for_this_year(tmp_path, date, confirmation, accepted):
    from agents.lib.tax_computations.federal.payments import reviewed_payments

    ws = _workspace(tmp_path)
    row = _federal_row("posted-estimate", 500, date=date)
    if confirmation is not None:
        row["late_credit_confirmed"] = confirmation
    profile = _set_federal_payments(ws, [row], 1, 500)
    result = {"meta": {"tax_year": 2026, "filing_status": "MFJ"}}
    if accepted:
        assert reviewed_payments(result, profile).line_26 == 500
    else:
        with pytest.raises(ValueError, match="late_credit_confirmed"):
            reviewed_payments(result, profile)


@pytest.mark.parametrize("confirmation", [None, "true", True])
def test_balance_due_matching_estimate_requires_separate_remittances(tmp_path, confirmation):
    from agents.lib.tax_computations.federal.payments import reviewed_payments

    ws = _workspace(tmp_path)
    estimate = _federal_row("posted-estimate", 500, date="2027-04-15")
    estimate["late_credit_confirmed"] = True  # isolates the double entry from the date rule
    balance = _federal_row("balance-payment", 500, date="2027-04-15", kind="balance_due")
    if confirmation is not None:
        balance["distinct_payment_confirmed"] = confirmation
    profile = _set_federal_payments(ws, [balance, estimate], 1, 500)
    result = {"meta": {"tax_year": 2026, "filing_status": "MFJ"}}
    if confirmation is True:
        with pytest.raises(ValueError, match="federal_review.remittances"):
            reviewed_payments(result, profile)
        profile["estimated_payments"]["federal_review"]["remittances"] = {
            "balance-payment": _reviewed_remittance(balance, "posted-balance-source"),
            "posted-estimate": _reviewed_remittance(estimate, "posted-estimate-source"),
        }
        reviewed = reviewed_payments(result, profile)
        assert reviewed.line_26 == 500 and len(reviewed.rows) == 2
    else:
        with pytest.raises(ValueError, match="distinct_payment_confirmed"):
            reviewed_payments(result, profile)


@pytest.mark.parametrize(("field", "value"), [
    ("source_ref", "POSTED-JOINT-BALANCE"),  # The same source under a second row ID and role.
    ("source_ref", "posted-joint-balance\u200b"),
    ("source_ref", " "),
    ("source_ref", "000-00-0000"),  # An identity number's shape.
    ("source_ref", "eft-27041234"),  # A confirmation number inside a label.
    ("kind", "balance_due"),
    ("tax_year", 2027),  # A next-year installment does not belong on this return.
    ("date", "2027-04-14"),
    ("amount", 500),  # The posted amount exceeds this separate return's reviewed share.
    ("amount", True),
    ("person", "primary"),
])
def test_mixed_payments_require_distinct_sources_matching_the_reviewed_share(tmp_path, field, value):
    from agents.lib.tax_computations.federal.payments import reviewed_payments

    ws = _workspace(tmp_path)
    estimate = dict(_federal_row("estimate", 250, date="2027-04-15", person="joint"),
                    late_credit_confirmed=True, allocation_confirmed=True, distinct_payment_confirmed=True)
    balance = dict(_federal_row("balance", 250, date="2027-04-15", kind="balance_due", person="joint"),
                   allocation_confirmed=True, distinct_payment_confirmed=True)
    profile = _set_federal_payments(ws, [estimate, balance], 1, 250, status="MFS")
    review = profile["estimated_payments"]["federal_review"]
    review["remittances"] = {"estimate": _reviewed_remittance(estimate, "posted-joint-estimate"),
                             "balance": _reviewed_remittance(balance, "posted-joint-balance")}
    result = {"meta": {"tax_year": 2026, "filing_status": "MFS"}}
    assert reviewed_payments(result, profile).line_26 == 250

    review["remittances"]["estimate"][field] = value
    with pytest.raises(ValueError, match="federal_review.remittances") as raised:
        reviewed_payments(result, profile)
    assert "posted-joint-" not in str(raised.value).lower()


def test_an_estimate_matching_the_extension_payment_needs_separate_remittances(tmp_path):
    from agents.lib.tax_computations.federal.payments import reviewed_payments

    ws = _workspace(tmp_path)
    row = _federal_row("posted-estimate", 1000, date="2027-04-15")
    row["late_credit_confirmed"] = True
    profile = _set_federal_payments(ws, [row], 1, 1000)
    result = {"meta": {"tax_year": 2026, "filing_status": "MFJ"},
              "form_1040": {"line_31_schedule3_part2": 1000,
                            "schedule_3_line_10_extension_payment": 1000}}
    # Line 31 already counts the Form 4868 payment; line 26 would count it again.
    with pytest.raises(ValueError, match="extension payment.*distinct_payment_confirmed"):
        reviewed_payments(result, profile)
    row["distinct_payment_confirmed"] = True
    assert reviewed_payments(result, profile).line_26 == 1000
    # A cent apart is the same remittance typed twice, not a second payment.
    result["form_1040"]["schedule_3_line_10_extension_payment"] = 999.99
    del row["distinct_payment_confirmed"]
    with pytest.raises(ValueError, match="extension payment.*distinct_payment_confirmed"):
        reviewed_payments(result, profile)
    # An estimate paid in the return year cannot be the Form 4868 payment.
    row.update(date="2026-09-15")
    del row["late_credit_confirmed"]
    assert reviewed_payments(result, profile).line_26 == 1000


@pytest.mark.parametrize("estimate_date,needs_confirmation", [
    # A settlement window's own edges let one remittance typed a day apart
    # through on either side; an earlier installment is months away.
    ("2026-06-15", False), ("2026-09-15", False), ("2026-09-16", True), ("2026-12-31", True),
    ("2027-01-01", True), ("2027-01-15", True), ("2027-04-15", True), ("2027-04-16", True),
])
def test_estimates_near_balance_due_payments_require_separate_remittances(tmp_path, estimate_date,
                                                                          needs_confirmation):
    from agents.lib.tax_computations.federal.payments import reviewed_payments

    ws = _workspace(tmp_path)
    estimate = _federal_row("posted-estimate", 500, date=estimate_date)
    estimate["late_credit_confirmed"] = True
    near_match = _federal_row("early-payment", 500.01, date="2027-01-01", kind="balance_due")
    later = _federal_row("later-payment", 1000, date="2027-02-01", kind="balance_due")
    profile = _set_federal_payments(ws, [near_match, estimate, later], 1, 500)
    result = {"meta": {"tax_year": 2026, "filing_status": "MFJ"}}
    if needs_confirmation:
        with pytest.raises(ValueError, match="distinct_payment_confirmed"):
            reviewed_payments(result, profile)
        near_match["distinct_payment_confirmed"] = True
        with pytest.raises(ValueError, match="distinct_payment_confirmed"):
            reviewed_payments(result, profile)
    near_match["distinct_payment_confirmed"] = True
    later["distinct_payment_confirmed"] = True
    # Two balance-due rows need their postings even beside an early estimate.
    with pytest.raises(ValueError, match="federal_review.remittances"):
        reviewed_payments(result, profile)
    posted = (near_match, estimate, later) if needs_confirmation else (near_match, later)
    profile["estimated_payments"]["federal_review"]["remittances"] = {
        row["payment_id"]: _reviewed_remittance(row, f"posted-source-{index}")
        for index, row in enumerate(posted, 1)
    }
    reviewed = reviewed_payments(result, profile)
    assert reviewed.line_26 == 500 and len(reviewed.rows) == 3


@pytest.mark.parametrize("estimate_date,needs_confirmation", [
    ("2026-06-15", False), ("2026-09-15", False), ("2026-09-16", True), ("2026-12-31", True),
    ("2027-01-01", True), ("2027-01-15", True), ("2027-04-15", True), ("2027-04-16", True),
])
def test_a_late_estimate_beside_one_balance_due_payment_requires_separate_remittances(
        tmp_path, estimate_date, needs_confirmation):
    # One balance-due row, so the count rule cannot fire: only the estimate's
    # date decides, as it did before two rows needed the flag on their own.
    from agents.lib.tax_computations.federal.payments import reviewed_payments

    ws = _workspace(tmp_path)
    estimate = _federal_row("posted-estimate", 500, date=estimate_date)
    estimate["late_credit_confirmed"] = True
    near_match = _federal_row("early-payment", 500.01, date="2027-01-01", kind="balance_due")
    profile = _set_federal_payments(ws, [estimate, near_match], 1, 500)
    result = {"meta": {"tax_year": 2026, "filing_status": "MFJ"}}
    if needs_confirmation:
        with pytest.raises(ValueError, match=r"third installment.*distinct_payment_confirmed.*federal\[2\]"):
            reviewed_payments(result, profile)
        near_match["distinct_payment_confirmed"] = True
        profile["estimated_payments"]["federal_review"]["remittances"] = {
            "posted-estimate": _reviewed_remittance(estimate, "posted-estimate-source"),
            "early-payment": _reviewed_remittance(near_match, "posted-balance-source"),
        }
    reviewed = reviewed_payments(result, profile)
    assert reviewed.line_26 == 500 and len(reviewed.rows) == 2


@pytest.mark.parametrize("estimate_date,needs_confirmation", [("2024-09-16", False), ("2024-09-17", True)])
def test_the_third_installment_date_rolls_past_a_weekend(estimate_date, needs_confirmation):
    # September 15, 2024 was a Sunday, so the third installment was due on the 16th.
    from agents.lib.tax_computations.federal.payments import reviewed_payments

    rows = [_federal_row("estimate", 500, date=estimate_date, year=2024),
            _federal_row("early-payment", 600, kind="balance_due", date="2025-02-01", year=2024)]
    profile = {"tax_year": 2024, "filing_status": "MFJ", "prior_year": {"estimated_payments_applied": None},
               "estimated_payments": {"federal": rows, "federal_review": {
                   "confirmed": True, "tax_year": 2024, "estimate_count": 1, "estimate_total": 500}}}
    result = {"meta": {"tax_year": 2024, "filing_status": "MFJ"}}
    if needs_confirmation:
        with pytest.raises(ValueError, match="third installment.*distinct_payment_confirmed"):
            reviewed_payments(result, profile)
    else:
        assert reviewed_payments(result, profile).line_26 == 500


def test_balance_due_payments_without_estimates_need_no_confirmation(tmp_path):
    from agents.lib.tax_computations.federal.payments import reviewed_payments

    ws = _workspace(tmp_path)
    rows = [_federal_row("early-payment", 500, date="2027-01-16", kind="balance_due")]
    profile = _set_federal_payments(ws, rows, 0, 0)
    reviewed = reviewed_payments({"meta": {"tax_year": 2026, "filing_status": "MFJ"}}, profile)
    assert reviewed.line_26 == 0 and len(reviewed.rows) == 1


def test_multiple_balance_due_payments_without_estimates_require_separate_remittances(tmp_path):
    from agents.lib.tax_computations.federal.payments import reviewed_payments

    ws = _workspace(tmp_path)
    first = _federal_row("early-payment", 600, date="2027-01-16", kind="balance_due")
    second = _federal_row("next-payment", 600.01, date="2027-01-17", kind="balance_due")
    profile = _set_federal_payments(ws, [first, second], 0, 0)
    result = {"meta": {"tax_year": 2026, "filing_status": "MFJ"}}
    with pytest.raises(ValueError, match=r"Two or more balance-due.*distinct_payment_confirmed.*"
                                         r"federal\[1\], estimated_payments\.federal\[2\]\)"):
        reviewed_payments(result, profile)
    first["distinct_payment_confirmed"] = True
    with pytest.raises(ValueError, match=r"distinct_payment_confirmed on every balance-due row "
                                         r"\(estimated_payments\.federal\[2\]\)"):
        reviewed_payments(result, profile)
    second["distinct_payment_confirmed"] = True
    with pytest.raises(ValueError, match=r"federal_review\.remittances needs one separately reviewed"):
        reviewed_payments(result, profile)
    # One payment typed twice: Form 2210 would count it twice as paid.
    remittances = profile["estimated_payments"]["federal_review"]["remittances"] = {
        "early-payment": _reviewed_remittance(first, "posted-balance"),
        "next-payment": _reviewed_remittance(second, "Posted-Balance"),
    }
    with pytest.raises(ValueError, match="reuses an IRS payment source at estimated_payments.federal\\[2\\]"):
        reviewed_payments(result, profile)
    remittances["next-payment"]["source_ref"] = "posted-second-balance"
    remittances["removed-row"] = _reviewed_remittance(second, "posted-removed")
    with pytest.raises(ValueError, match=r"entries for rows that need none \(1 in all\)"):
        reviewed_payments(result, profile)
    del remittances["removed-row"]
    reviewed = reviewed_payments(result, profile)
    assert reviewed.line_26 == 0
    assert [row["amount"] for row in reviewed.rows] == [600, 600.01]


@pytest.mark.parametrize("extension,line_31,excess", [
    (-5, 0, 0), (1000, 0, 0), (600, 1000, 500), ("1000", 1000, 0),
])
def test_the_extension_payment_must_sit_inside_line_31(tmp_path, extension, line_31, excess):
    ws = _workspace(tmp_path, {"line_31_schedule3_part2": line_31,
                              "schedule_3_line_11_excess_ss": excess,
                              "schedule_3_line_10_extension_payment": extension})
    with pytest.raises((RB.Blocked, RB.ReturnBuilderError), match="Schedule 3 line 10|finite"):
        _build(ws)


def test_an_extension_payment_inside_line_31_builds(tmp_path):
    ws = _workspace(tmp_path, {"line_31_schedule3_part2": 1500, "schedule_3_line_11_excess_ss": 500,
                              "schedule_3_line_10_extension_payment": 1000})
    assert RB._main(["--workspace", str(ws)]) == 0


@pytest.mark.parametrize("joint,allocation,extension,problem", [
    (None, None, 1000, "schedule_3_line_10_joint_4868"),
    ("false", None, 1000, "schedule_3_line_10_joint_4868"),
    (True, None, 1000, "schedule_3_line_10_allocation_confirmed"),
    (True, "true", 1000, "schedule_3_line_10_allocation_confirmed"),
    (True, True, 1000, None),
    (False, None, 1000, None),
    (None, None, 0, None),
])
def test_separate_return_extension_payment_requires_reviewed_ownership(tmp_path, joint, allocation,
                                                                     extension, problem):
    from agents.lib.tax_computations.federal.payments import filing_differences

    ws = _workspace(tmp_path, {"line_31_schedule3_part2": extension,
                              "schedule_3_line_10_extension_payment": extension})
    result, profile, _, law, _ = RB.load(ws)
    result["meta"]["filing_status"] = profile["filing_status"] = "MFS"
    if joint is not None:
        result["form_1040"]["schedule_3_line_10_joint_4868"] = joint
    if allocation is not None:
        result["form_1040"]["schedule_3_line_10_allocation_confirmed"] = allocation
    issues = filing_differences(result, profile, law)
    if problem:
        with pytest.raises(RB.Blocked, match=problem):
            RB.check(result, profile)
        assert any(problem in issue for issue in issues)
    else:
        RB.check(result, profile)
        assert not issues


@pytest.mark.parametrize("meta_status,profile_status,refused", [
    ("MFJ", "MFS", True), ("MFS", "MFJ", True), ("MFJ", "MFJ", False), ("mfj", "MFJ", False),
])
def test_a_disagreeing_status_is_not_joint_for_the_extension_payment(tmp_path, meta_status,
                                                                     profile_status, refused):
    """Result meta saying MFJ beside a profile saying MFS skipped the check,
    and with no payment review nothing else compared the two."""
    from agents.lib.tax_computations.federal.payments import filing_differences

    ws = _workspace(tmp_path, {"line_31_schedule3_part2": 1000,
                              "schedule_3_line_10_extension_payment": 1000,
                              "schedule_3_line_10_joint_4868": True})
    result, profile, _, law, _ = RB.load(ws)
    result["meta"]["filing_status"] = meta_status
    profile["filing_status"] = profile_status
    issues = filing_differences(result, profile, law)
    if refused:
        with pytest.raises(RB.Blocked, match="schedule_3_line_10_allocation_confirmed"):
            RB.check(result, profile, filing_status=meta_status)
        assert any("schedule_3_line_10_allocation_confirmed" in issue for issue in issues)
    else:
        RB.check(result, profile, filing_status=meta_status)
        assert not any("schedule_3_line_10" in issue for issue in issues)


def test_no_recorded_status_leaves_the_extension_check_to_the_caller():
    from agents.lib.tax_computations.federal.payments import check_extension_allocation

    # The caller's own status requirement reports the missing input (exit 1);
    # this check must not turn it into a recorded verdict.
    check_extension_allocation({"schedule_3_line_10_extension_payment": 1000}, None, (None, " "))
    with pytest.raises(ValueError, match="schedule_3_line_10_joint_4868"):
        check_extension_allocation({"schedule_3_line_10_extension_payment": 1000}, None, ("MFS",))


def test_2210_refundable_credits_exclude_the_extension_payment(tmp_path):
    # Line 31 is all extension payment, so no Schedule 3 refundable credit is left
    # for Form 2210 to subtract from the current-year tax.
    ws = _workspace(tmp_path, {"line_23_other_taxes": 4000, "line_31_schedule3_part2": 1000,
                              "schedule_3_line_10_extension_payment": 1000})
    config = {"method": "irs_calculates", "schedule_3_refundable_credits": 500,
              "excluded_current_year_tax": 0}
    q4 = dict(_federal_row("q4", 500, date="2027-01-15"), distinct_payment_confirmed=True)
    _set_federal_payments(ws, [q4], 1, 500, config=config)
    with pytest.raises(RB.Blocked, match="additional refundable credits exceed"):
        _build(ws)


def test_2210_requires_extension_payment_different_from_balance_payment(tmp_path):
    ws = _workspace(tmp_path, {"line_23_other_taxes": 4000, "line_31_schedule3_part2": 1000,
                              "schedule_3_line_10_extension_payment": 1000})
    row = _federal_row("balance-payment", 500, date="2027-04-15", kind="balance_due")
    config = {"method": "irs_calculates", "schedule_3_refundable_credits": 0,
              "excluded_current_year_tax": 0}
    _set_federal_payments(ws, [row], 0, 0, config=config)
    with pytest.raises(RB.Blocked, match="not_extension_payment_confirmed"):
        _build(ws)
    row["not_extension_payment_confirmed"] = True
    _set_federal_payments(ws, [row], 0, 0, config=config)
    assert RB._main(["--workspace", str(ws)]) == 0
    result = json.loads((ws / "result.json").read_text(encoding="utf-8"))
    assert result["form_2210"]["payment_table"][0]["not_extension_payment_confirmed"] is True


def test_only_the_reviewed_joint_share_flows_to_a_separate_return(tmp_path):
    from agents.lib.tax_computations.federal.payments import reviewed_payments

    ws = _workspace(tmp_path)
    result = {"meta": {"tax_year": 2026, "filing_status": "MFS"}}
    row = _federal_row("joint", 450, person="joint")
    profile = _set_federal_payments(ws, [row], 1, 450, status="MFS")
    with pytest.raises(ValueError, match="reviewed individual allocation"):
        reviewed_payments(result, profile)
    row["allocation_confirmed"] = True
    assert reviewed_payments(result, profile).line_26 == 450
    row["person"] = "spouse"
    with pytest.raises(ValueError, match="reviewed individual allocation"):
        reviewed_payments(result, profile)


def test_reviewed_estimates_and_carry_in_control_the_penalty_and_settlement(tmp_path):
    law = _law()
    law["federal"]["underpayment_rates"] = [
        {"effective_from": f"2026-{quarter}-01", "annual_rate": 0.073}
        for quarter in ("04", "07", "10")
    ] + [{"effective_from": "2027-01-01", "annual_rate": 0.073}]
    ws = _workspace(tmp_path, {"line_23_other_taxes": 4000, "line_12_standard_deduction": 30000}, law=law,
                    extra={"meta": {"tax_year": 2026, "filing_status": "MFJ",
                                    "limitations": ["Synthetic return"]}})
    rows = [
        _federal_row("prior-return", 1000, kind="carry_in"),
        _federal_row("first-confirmation", 500, person="spouse", date="2026-09-15"),
        _federal_row("second-confirmation", 500, date="2026-09-15"),
        _federal_row("early-balance", 2000, kind="balance_due", date="2027-02-01"),
    ]
    config = {"method": "regular", "schedule_3_refundable_credits": 0, "excluded_current_year_tax": 0,
              "prior_year_tax": 5000, "prior_year_agi": 30000}
    _set_federal_payments(ws, rows, 2, 1000, carry=1000, config=config)
    write_synthetic_filing_law(ws)
    args = ["--workspace", str(ws)]
    assert RB._main(args) == 0
    result_path = ws / "result.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    form = result["form_1040"]
    # $900 required per installment, $100 carry-in left after Q1. Q2 has
    # $800 outstanding for 92 days, Q3 has $700 for 139 days, Q4 has $900
    # for 17 days, all at the synthetic 7.3% annual rate.
    assert form["line_24_total_tax"] == 4000
    assert form["line_26_estimated_payments"] == form["line_33_total_payments"] == 2000
    assert form["line_34_overpayment"] == form["line_35a_refund"] == 0
    assert form["line_38_estimated_tax_penalty"] == 37.24
    assert form["line_37_amount_owed"] == 2037.24
    assert result["form_2210"]["estimated_payments_total"] == 4000
    assert result["form_2210"]["balance_due_paid"] == 2000
    write_synthetic_filing_inputs(ws)
    assert RB._main(args + ["--check"]) == T._main(args) == 0
    assert RC.verify(ws, required=("return_builder", "tie_out")).valid
    assert RB._main(args) == 0
    assert RC.verify(ws, required=("return_builder", "tie_out")).valid
    from agents.lib import filing_package
    RC.record(ws, "capabilities", RC.PASS)
    package_args = [*args, "--result", "result.json"]
    assert filing_package._main(package_args) == 0
    assert any("$37.24 of Form 1040 line 37 remains" in item
               for item in filing_package.attachment_checklist(result))

    # Moving a date without changing totals invalidates the workpaper and
    # makes both final gates refuse until the actual timeline is restored.
    result["form_2210"]["payment_table"][0]["date"] = "2026-06-15"
    result_path.write_text(json.dumps(result), encoding="utf-8")
    assert not RC.verify(ws, required=("return_builder", "tie_out")).valid
    assert RB._main(args + ["--check"]) == T._main(args) == 2
    assert RB._main(args) == RB._main(args + ["--check"]) == T._main(args) == 0

    # Alter line 26 independently of the estimate history and 2210 workpaper.
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["form_1040"]["line_26_estimated_payments"] = 1000
    result_path.write_text(json.dumps(result), encoding="utf-8")
    assert RB._main(args + ["--check"]) == T._main(args) == 2
    assert filing_package._main(package_args) == 2


def test_let_irs_calculate_still_reconciles_payments_and_omits_form_2210(tmp_path):
    from agents.lib import filing_package

    ws = _workspace(tmp_path, {"line_23_other_taxes": 4000},
                    extra={"meta": {"tax_year": 2026, "filing_status": "MFJ",
                                    "limitations": ["Synthetic return"]}})
    config = {"method": "regular", "schedule_3_refundable_credits": 0, "excluded_current_year_tax": 0}
    rows = [_federal_row("quarterly-estimate", 1000),
            _federal_row("early-balance", 3000, kind="balance_due", date="2027-03-01")]
    _set_federal_payments(ws, rows, 1, 1000, config=config)
    args = ["--workspace", str(ws)]
    assert RB._main(args) == 2  # No cached rates and a payment is late.
    _set_federal_payments(ws, rows, 1, 1000, config={**config, "method": "irs_calculates"})
    assert RB._main(args) == RB._main(args + ["--check"]) == T._main(args) == 0
    result = json.loads((ws / "result.json").read_text(encoding="utf-8"))
    assert result["form_1040"]["line_26_estimated_payments"] == 1000
    assert result["form_1040"]["line_38_estimated_tax_penalty"] == 0
    assert result["form_1040"]["line_37_amount_owed"] == 3000
    assert all(entry["key"] != "form_2210" for entry in filing_package.assembly_order(result))
    checklist = filing_package.attachment_checklist(result)
    assert any("leave blank for the IRS" in line for line in checklist)
    assert any("$0.00 of Form 1040 line 37 remains" in line for line in checklist)
    assert not any("1040-V" in line for line in checklist)


def _schedule_c_lines(net, gross=50000):
    """Schedule C lines 1-31 consistent with a line 31 of `net`."""
    return {"line_1_gross_receipts": gross, "line_7_gross_income": gross,
            "line_28_total_expenses": gross - net, "line_29_tentative_profit": net,
            "line_30_home_office": 0, "line_31_net": net}


def _tied_schedule_c(net):
    """The smallest Schedule C the builder ties to a line 31 of `net`: receipts
    equal to a profit, or expenses equal to a loss."""
    return _schedule_c_lines(net, gross=max(net, 0))


def _schedule_c_workspace(tmp_path, net=40000, *, exempt=False, other_taxes=250, records=()):
    law = _law()
    law["federal"].update({"social_security": {"wage_base": 175000, "employee_rate": 0.062},
                           "se_tax": {"rate": 0.153, "net_earnings_factor": 0.9235},
                           "additional_medicare_tax": {"rate": .009,
                                                      "threshold": {"mfj": 250000, "single": 200000}}})
    activity = {"activity_id": "business-a", "person": "primary", "line_31_net": net, "se_treatment": "regular"}
    if exempt:
        activity.update(se_treatment="approved_form_4361", approval_confirmed=True, ministerial_services=True)
    ws = _workspace(tmp_path, law=law, records=records, extra={
        "meta": {"tax_year": 2026, "filing_status": "MFJ", "limitations": ["Synthetic return"]},
        "qbi_inputs": {"reviewed": True, "no_qualified_business": True},
        "schedule_c": {**_schedule_c_lines(net, gross=max(50000, net)), "activities": [activity]},
        "schedule_1_other_income": {"remaining_income": 500, "remaining_income_confirmed": True,
                                    "schedule_c_excluded_from_remaining": True},
        "schedule_se": {"inputs": {"tax_year": 2026,
                                   "by_owner": {"primary": {"confirmed": True, "ss_wages": 0, "other_net_profit": 0}},
                                   "remaining_adjustments": 200, "adjustments_exclude_se_deduction": True,
                                   "retirement": {"confirmed": True, "other_adjustments": 200, "plans": []},
                                   "health": {"confirmed": True, "other_adjustments": 200, "policies": []},
                                   "remaining_other_taxes": other_taxes, "other_taxes_exclude_se_tax": True}},
    })
    if exempt:
        path = ws / "taxpayer_profile.json"
        profile = json.loads(path.read_text(encoding="utf-8"))
        profile["flags"] = {"has_form_4361_exemption": True}
        path.write_text(json.dumps(profile), encoding="utf-8")
    return ws


def _bind_trade(ws):
    from hashlib import sha256
    from agents.lib.secure_fs import write_secure
    result = json.loads((ws / "result.json").read_text())
    trade = result["schedule_c"]
    supplies = trade["line_28_total_expenses"]
    document = ws / "documents" / "books.csv"
    write_secure(document, f"gross,supplies\n{trade['line_1_gross_receipts']},{supplies}\n")
    digest = sha256(document.read_bytes()).hexdigest()
    PR.write_record(ws, dict(doc_id="books", file="documents/books.csv", form_type="business books",
                             person="primary", payer="Synthetic", source_form={"tax_year": 2026},
                             business_activity_id="business-a", source_sha256=digest,
                             key_boxes={"self_employment_book_gross": trade["line_1_gross_receipts"]},
                             business_receipts=[dict(payment_id="sale", amount=trade["line_1_gross_receipts"],
                                                     reported_by=[])],
                             business_costs={"s": dict(category="supplies", amount=supplies, allowed=supplies, business_use=1)},
                             second_read={"source_sha256": digest, "amounts": {"self_employment_book_gross": trade["line_1_gross_receipts"], "s": supplies}}))
    PR.write_ledger(ws)
    trade["activities"][0]["expense_review"] = dict(
        reviewed=True, participants=["primary"], qualified_joint_venture=False, returns=0, cost_of_goods=0,
        other_income=0, depreciation=None, home_office=None,
        expenses=[dict(category="supplies", paid=supplies, business_use=1, allowed=supplies,
                       reviewed=True, doc_id="books", reference="s", sha256=digest)])
    write_secure(ws / "result.json", json.dumps(result))


def test_form_8959_part_ii_comes_from_schedule_se_and_medicare_wages(tmp_path):
    ws = _schedule_c_workspace(tmp_path, net=300000, other_taxes=0, records=(
        {"wages": 100000, "ss_wages": 100000, "medicare_wages": 100000},
    ))
    _document(ws / "documents/doc0.pdf", "Form W-2", [("1 Wages", "100,000.00")])
    _bind_trade(ws)
    result_path = ws / "result.json"
    result = json.loads(result_path.read_text())
    result["meta"]["filing_status"] = "Single"
    inputs = result["schedule_se"]["inputs"]
    inputs["by_owner"]["primary"]["ss_wages"] = 100000
    result_path.write_text(json.dumps(result))
    profile_path = ws / "taxpayer_profile.json"
    profile = json.loads(profile_path.read_text())
    profile["filing_status"] = "Single"
    profile_path.write_text(json.dumps(profile))
    law_path = ws / "tax_law_2026.json"
    law = json.loads(law_path.read_text())
    for values in (law["federal"]["filing_statuses"], *law["federal"]["capital_gains_rates"].values()):
        values["single"] = values["mfj"]
    law_path.write_text(json.dumps(law))
    args = ["--workspace", str(ws)]
    assert RB._main(args) == 2
    inputs["other_taxes_exclude_additional_medicare"] = True
    result_path.write_text(json.dumps(result))
    assert RB._main(args) == RB._main(args + ["--check"]) == T._main(args) == 0
    built = json.loads(result_path.read_text())
    form = built["form_8959_additional_medicare"]
    # Schedule SE line 6 is $300,000 x .9235. Form 8959 line 11 is
    # $200,000 - $100,000. Line 13 is .009 x ($277,050 - $100,000).
    assert form == {"computed_tax_year": 2026,
                    "line_1_medicare_wages": 100000, "line_4_total_medicare_wages": 100000,
                    "line_5_mfj_threshold": 200000, "line_7_additional_tax": 0,
                    "line_8_se_income": 277050, "line_9_threshold": 200000,
                    "line_10_medicare_wages": 100000, "line_11_remaining_threshold": 100000,
                    "line_12_taxable_se_income": 177050, "line_13_se_additional_tax": 1593.45,
                    "line_18_total_additional_tax": 1593.45}
    # Regular SE tax is $75,000 x .124 + $277,050 x .029 = $17,334.45.
    assert built["form_1040"]["line_23_other_taxes"] == 18927.90
    del built["form_8959_additional_medicare"]
    result_path.write_text(json.dumps(built))
    assert RB._main(args + ["--check"]) == T._main(args) == 2
    assert RB._main(args) == RB._main(args + ["--check"]) == T._main(args) == 0


def _medicare_inputs(tmp_path, net=300000, records=(), **owner):
    ws = _schedule_c_workspace(tmp_path, net=net, other_taxes=0, records=records)
    result, profile, ledger, tax_law, _ = RB.load(ws)
    inputs = result["schedule_se"]["inputs"]
    inputs["by_owner"]["primary"].update(owner)
    inputs["other_taxes_exclude_additional_medicare"] = True

    def settle():
        return RB.schedule_c.business_tax_workpapers(result, profile, ledger, tax_law,
                                                     require_other_taxes=True)
    return result, settle


def test_a_w2_without_box_5_sets_a_floor_under_form_8959_line_4(tmp_path):
    # Box 5 is never below box 3, so a reviewed line 4 of zero would drop
    # $100,000 of wages and raise line 11 by as much.
    result, settle = _medicare_inputs(tmp_path, records=({"wages": 100000, "ss_wages": 100000},),
                                      ss_wages=100000)
    result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": 0}
    with pytest.raises(ValueError, match="line 4 disagrees"):
        settle()
    result["form_8959_additional_medicare"]["line_4_total_medicare_wages"] = 100000
    assert settle()[1]["line_10_medicare_wages"] == 100000


@pytest.mark.parametrize("field,line", [("line_8b_form_4137", "line_2_unreported_tips"),
                                        ("line_8c_form_8919", "line_3_form_8919_wages")])
def test_form_8959_lines_2_and_3_include_the_schedule_se_wages(tmp_path, field, line):
    result, settle = _medicare_inputs(
        tmp_path, records=({"wages": 100000, "ss_wages": 100000, "medicare_wages": 100000},),
        ss_wages=110000, **{field: 10000})
    with pytest.raises(ValueError, match="lines 2 and 3"):
        settle()
    result["form_8959_additional_medicare"] = {line: 10000}
    assert settle()[1]["line_4_total_medicare_wages"] == 110000


def test_form_8959_line_17_includes_the_rrta_tax_on_listed_compensation(tmp_path):
    result, settle = _medicare_inputs(tmp_path, net=10000, ss_wages=300000,
                                      rrta_compensation=300000)
    with pytest.raises(ValueError, match="line_17_rrta"):
        settle()
    # .009 x ($300,000 - the $250,000 joint threshold)
    result["form_8959_additional_medicare"] = {"line_17_rrta_additional_tax": 450}
    assert settle()[1]["line_18_total_additional_tax"] == 450


def test_a_computed_form_8959_left_behind_is_refused(tmp_path):
    # Under the threshold and unconfirmed, the builder derives no Form 8959.
    result, settle = _medicare_inputs(tmp_path, net=40000)
    result["schedule_se"]["inputs"]["other_taxes_exclude_additional_medicare"] = False
    assert settle()[1] is None
    # A computed Part I left behind (the confirmation withdrawn) still read $450.
    result["form_8959_additional_medicare"] = {"computed_tax_year": 2026,
                                               "line_7_additional_tax": 450,
                                               "line_18_total_additional_tax": 450}
    with pytest.raises(ValueError, match="computed Form 8959 remains"):
        settle()
    # A typed wage-only Form 8959 is the user's, not a computed one.
    result["form_8959_additional_medicare"] = {"line_7_additional_tax": 90}
    assert settle()[1] is None
    del result["schedule_c"], result["schedule_se"]
    result["form_8959_additional_medicare"] = {"computed_tax_year": 2026, "line_8_se_income": 277050}
    with pytest.raises(ValueError, match="computed Form 8959 remains"):
        settle()


@pytest.mark.parametrize(("net", "exempt", "tax", "deduction"), [
    (40000, False, 5651.82, 2825.91),  # line 4a: 40000 x .9235; SS + Medicare: x .153
    (-4000, False, 0, 0),              # deductible business loss, with no net earnings for SE
    (40000, True, 0, 0),               # approved Form 4361 for the only business
])
def test_schedule_c_settles_income_and_se_separately(tmp_path, net, exempt, tax, deduction):
    from agents.lib import filing_package

    remainder = 0 if exempt else 250
    ws = _schedule_c_workspace(tmp_path, net, exempt=exempt, other_taxes=remainder)
    _bind_trade(ws)
    args = ["--workspace", str(ws)]
    assert RB._main(args) == RB._main(args + ["--check"]) == T._main(args) == 0
    result = json.loads((ws / "result.json").read_text(encoding="utf-8"))
    form = result["form_1040"]
    assert result["schedule_1_other_income"]["schedule_1_line_3_business_income"] == net
    assert form["line_8_schedule1_other"] == net + 500
    assert result["schedule_se"]["schedule_1_line_15_deductible_se_tax"] == deduction
    assert result["schedule_se"]["schedule_2_line_4_se_tax"] == tax
    assert form["line_10_adjustments"] == 200 + deduction
    assert form["line_11_agi"] == net + 300 - deduction
    assert form["line_23_other_taxes"] == tax + remainder
    schedule_keys = [entry["key"] for entry in filing_package.assembly_order(result)]
    assert ("schedule_se.by_owner.primary" in schedule_keys) == bool(tax)
    if exempt:
        assert "schedule_se" in schedule_keys  # Schedule 2 still reports the approved exception.
        assert any("Form 4361" in item for item in filing_package.attachment_checklist(result))
    if tax:
        assert form["line_24_total_tax"] == 11396.64
        assert form["line_37_amount_owed"] == 11396.64


def test_schedule_c_dropped_or_duplicated_flows_block_export(tmp_path):
    from agents.lib import filing_package

    ws = _schedule_c_workspace(tmp_path)
    _bind_trade(ws)
    write_synthetic_filing_law(ws)
    built = json.loads((ws / "result.json").read_text(encoding="utf-8"))
    built["form_1040"]["line_12_standard_deduction"] = 30000
    built["schedule_1_support"] = {"rows": [{"line": "20", "amount": 200, "source_ref": "synthetic-filing-workpaper.json"}]}
    (ws / "result.json").write_text(json.dumps(built), encoding="utf-8")
    args = ["--workspace", str(ws)]
    package_args = [*args, "--result", "result.json"]
    assert RB._main(args) == 0
    write_synthetic_filing_inputs(ws)
    assert RB._main(args + ["--check"]) == T._main(args) == 0
    RC.record(ws, "capabilities", RC.PASS)
    assert filing_package._main(package_args) == 0
    path = ws / "result.json"
    original = path.read_text(encoding="utf-8")
    for field, amount in (("line_8_schedule1_other", 500), ("line_8_schedule1_other", 80500),
                          ("line_10_adjustments", 200), ("line_23_other_taxes", 250)):
        changed = json.loads(original)
        changed["form_1040"][field] = amount
        path.write_text(json.dumps(changed), encoding="utf-8")
        assert RB._main(args + ["--check"]) == T._main(args) == filing_package._main(package_args) == 2
    path.write_text(original, encoding="utf-8")
    assert RB._main(args + ["--check"]) == T._main(args) == filing_package._main(package_args) == 0


def test_build_before_other_taxes_are_reviewed_does_not_clear_final_gates(tmp_path):
    ws = _schedule_c_workspace(tmp_path, other_taxes=None)
    args = ["--workspace", str(ws)]
    assert RB._main(args) == 0
    result = json.loads((ws / "result.json").read_text(encoding="utf-8"))
    assert result["form_1040"]["line_11_agi"] == 37474.09
    assert RB._main(args + ["--check"]) == T._main(args) == 2


def test_schedule_se_prices_each_spouse_against_their_own_wage_cap(tmp_path):
    ws = _schedule_c_workspace(tmp_path, records=({"ss_wages": 175000, "medicare_wages": 175000},))
    result, profile, ledger, tax_law, _ = RB.load(ws)
    business = result["schedule_c"]
    business.update(_schedule_c_lines(48000))
    business["activities"].append({"activity_id": "business-b", "person": "spouse",
                                    "line_31_net": 8000, "se_treatment": "regular"})
    owners = result["schedule_se"]["inputs"]["by_owner"]
    owners["primary"]["ss_wages"] = 175000
    owners["spouse"] = {"confirmed": True, "ss_wages": 0, "other_net_profit": 0}
    derived = RB.build(result, tax_law, ledger, "MFJ", profile)
    # Primary: only Medicare on 36,940 net earnings. Spouse: both taxes on 7,388.
    assert derived["line_23_other_taxes"] == 250 + 1071.26 + 1130.36
    assert derived["line_10_adjustments"] == 200 + 535.63 + 565.18
    # Raise the combined Medicare wages. Both owners' SE earnings count once
    # against the $40,000 of the joint threshold left after $210,000 wages.
    result["form_8959_additional_medicare"] = {
        "line_2_unreported_tips": 35000, "line_4_total_medicare_wages": 210000,
    }
    result["schedule_se"]["inputs"]["other_taxes_exclude_additional_medicare"] = True
    business_tax, medicare = RB.schedule_c.business_tax_workpapers(
        result, profile, ledger, tax_law, require_other_taxes=True,
    )
    assert medicare["line_8_se_income"] == 44328
    assert medicare["line_13_se_additional_tax"] == 38.95  # .009 x $4,328
    assert business_tax["line_23_other_taxes"] == 2490.57
    business["activities"][1]["activity_id"] = "business-a"
    with pytest.raises(RB.Blocked, match="unique local reference"):
        RB.build(result, tax_law, ledger, "MFJ", profile)


@pytest.mark.parametrize(("change", "message"), [
    ({"line_31_net": 0}, "line 31 must equal line 29 less line 30"),       # AA129's $40,000 dropped again
    ({"line_7_gross_income": 0, "line_29_tentative_profit": -10000}, "line 7 must equal"),
    ({"line_29_tentative_profit": 0}, "line 29 must equal"),
    ({"line_7_gross_income": None}, "line_7_gross_income"),
])
def test_schedule_c_line_31_is_tied_to_the_forms_own_lines(tmp_path, change, message):
    """The tie-out reaches line 1. A line 31 typed 0 beside it passed every
    gate with no Schedule 1 income and no SE tax."""
    ws = _schedule_c_workspace(tmp_path)
    result, profile, ledger, tax_law, _ = RB.load(ws)
    result["schedule_c"].update(change)
    if "line_31_net" in change:
        result["schedule_c"]["activities"][0]["line_31_net"] = change["line_31_net"]
    with pytest.raises(RB.Blocked, match=message):
        RB.build(result, tax_law, ledger, "MFJ", profile)


def test_cost_of_goods_and_home_office_keep_schedule_c_consistent(tmp_path):
    ws = _schedule_c_workspace(tmp_path)
    result, profile, ledger, tax_law, _ = RB.load(ws)
    result["schedule_c"].update(line_4_cost_of_goods_sold=6000, line_7_gross_income=44000,
                                line_28_total_expenses=4000, line_29_tentative_profit=40000,
                                line_30_home_office=0)
    assert RB.build(result, tax_law, ledger, "MFJ", profile)["line_23_other_taxes"] == 250 + 5651.82


@pytest.mark.parametrize("missing", ["has_form_4361_exemption", "ministerial_services"])
def test_a_form_4361_exemption_needs_the_interview_answer_and_ministerial_earnings(tmp_path, missing):
    """Two result.json booleans exempted any business from SE tax."""
    ws = _schedule_c_workspace(tmp_path, exempt=True, other_taxes=0)
    result, profile, ledger, tax_law, _ = RB.load(ws)
    assert RB.build(result, tax_law, ledger, "MFJ", profile)["line_23_other_taxes"] == 0
    if missing == "has_form_4361_exemption":
        profile["flags"] = {}
    else:
        del result["schedule_c"]["activities"][0]["ministerial_services"]
    with pytest.raises(RB.Blocked, match="Form 4361"):
        RB.build(result, tax_law, ledger, "MFJ", profile)


def test_schedule_se_line_8d_is_the_parsed_wages_plus_listed_amounts(tmp_path):
    """One spouse carrying the household's box 3 used up the wage base and
    dropped that owner's SE tax: only a lower bound was checked."""
    ws = _schedule_c_workspace(tmp_path, records=({"ss_wages": 50000, "medicare_wages": 50000},))
    result, profile, ledger, tax_law, _ = RB.load(ws)
    owner = result["schedule_se"]["inputs"]["by_owner"]["primary"]
    owner["ss_wages"] = 50000
    assert RB.build(result, tax_law, ledger, "MFJ", profile)["line_23_other_taxes"] == 250 + 5651.82
    owner["ss_wages"] = 175000
    with pytest.raises(RB.Blocked, match="line 8d must equal"):
        RB.build(result, tax_law, ledger, "MFJ", profile)
    owner["rrta_compensation"] = 125000
    RB.build(result, tax_law, ledger, "MFJ", profile)


def test_a_joint_w2_cannot_reach_schedule_se_line_8a(tmp_path):
    ws = _schedule_c_workspace(tmp_path)
    (ws / "documents" / "joint.pdf").write_bytes(b"%PDF-1.4 synthetic\n")
    PR.write_record(ws, {"doc_id": "joint-w2", "file": "documents/joint.pdf", "form_type": "W-2",
                         "payer": "synthetic", "person": "joint",
                         "key_boxes": {"wages": 1000, "ss_wages": 1000}})
    PR.write_ledger(ws)
    result, profile, ledger, tax_law, _ = RB.load(ws)
    with pytest.raises(RB.Blocked, match="employee"):
        RB.build(result, tax_law, ledger, "MFJ", profile)


def test_a_schedule_se_left_without_schedule_c_is_refused(tmp_path):
    """Removing Schedule C after a build kept its SE tax on line 23 and its
    form in the package, with every gate green."""
    ws = _schedule_c_workspace(tmp_path)
    assert RB._main(["--workspace", str(ws)]) == 0
    result, profile, ledger, tax_law, _ = RB.load(ws)
    del result["schedule_c"]
    with pytest.raises(RB.Blocked, match="without an active Schedule C"):
        RB.build(result, tax_law, ledger, "MFJ", profile)


class TestTheRolloverFillsTheFieldNothingUsedToWrite:
    """`prior_year.estimated_payments_applied` sat in the profile template
    written by nothing and read by nothing — dead scaffolding, the D1 lesson
    this repository already learned once."""

    def test_the_field_map_carries_line_36(self):
        from agents.lib.rollover import FIELD_MAP
        entry = FIELD_MAP["prior_overpayment_applied"]
        assert entry["source_path"] == "form_1040.line_36_applied_to_next_year"
        assert entry["target_path"] == "prior_year.estimated_payments_applied"
        assert entry["category"] == "carryforwards"

    def test_the_target_exists_in_the_profile_template(self):
        """A carryforward whose target is not a real field writes into a
        document nothing reads."""
        template = json.loads(
            (REPO / "agents/templates/taxpayer_profile_template.json")
            .read_text(encoding="utf-8"))
        assert "estimated_payments_applied" in template["prior_year"]

    def test_the_source_exists_in_the_result_template(self):
        template = json.loads(
            (REPO / "agents/templates/result_template.json")
            .read_text(encoding="utf-8"))
        assert "line_36_applied_to_next_year" in template["form_1040"]

    def test_both_ends_are_documented_as_a_pair(self):
        """The note used to say the carry was manual. A stale caveat is worse
        than none: it tells a reader to do by hand what the engine now does,
        and a figure entered twice is a payment counted twice."""
        template = json.loads(
            (REPO / "agents/templates/result_template.json")
            .read_text(encoding="utf-8"))
        note = template["form_1040"]["_note_line_36"]
        assert "still manual" not in note
        assert "CARRIES it" in note
        from tests.skill_text import skill_text
        body = skill_text("tax-compute")
        assert "prior_year.estimated_payments_applied" in body


@pytest.mark.parametrize(("status", "limit"), [("MFJ", 3000), ("MFS", 1500)])
@pytest.mark.parametrize("extra", [-1, 0, 1])
def test_loss_deduction_matches_schedule_d_line_21(status, limit, extra):
    loss = limit + extra
    result = {"form_1040": {"line_7_capital_gain": -min(limit, loss)}}
    RB._check_line_7_against_schedule_d(result, -loss, status)
    for wrong in (0, loss, -limit - 1, -min(limit, loss) + 1):
        result["form_1040"]["line_7_capital_gain"] = wrong
        with pytest.raises(RB.Blocked, match="line 7"):
            RB._check_line_7_against_schedule_d(result, -loss, status)


@pytest.mark.parametrize(("wages", "short", "long"), [(0, 2000, 7000), (11000, 1000, 7000), (14000, 0, 6000)])
def test_loss_worksheet_before_taxable_income_floor(tmp_path, wages, short, long):
    # Only wages above the $10k deduction absorb losses, short-term first.
    ws = _workspace(tmp_path, {"line_7_capital_gain": -3000, "line_12_standard_deduction": 10000},
                    schedule_d=(-2000, -7000), records=[{"wages": wages}])
    args = ["--workspace", str(ws)]
    assert RB._main(args) == 0
    path = ws / "result.json"
    result = json.loads(path.read_text())
    schedule = result["schedule_d"]
    assert schedule["line_21_loss"] == -3000
    carry = schedule["loss_carryforward_to_next_year"]
    assert carry == {"short_term": short, "long_term": long}
    assert RB._main(args + ["--check"]) == 0
    carry.update(short_term=short + 1, long_term=long - 1)
    path.write_text(json.dumps(result))
    assert RB._main(args + ["--check"]) == 2


def _loss_ws(tmp_path, line_7, nets, *, status="MFJ", name="ws"):
    law = _law()
    federal = law["federal"]
    # The MFJ figures stand in for MFS: only the loss limit is under test.
    federal["filing_statuses"]["mfs"] = federal["filing_statuses"]["mfj"]
    for limit in federal["capital_gains_rates"].values():
        limit["mfs"] = limit["mfj"]
    ws = _workspace(tmp_path, {"line_7_capital_gain": line_7, "line_12_standard_deduction": 10000},
                    schedule_d=nets, records=[{"wages": 50000}], law=law, name=name)
    result = json.loads((ws / "result.json").read_text())
    result["meta"]["filing_status"] = status
    (ws / "result.json").write_text(json.dumps(result))
    (ws / "taxpayer_profile.json").write_text(json.dumps({"filing_status": status, "tax_year": 2026}))
    return ws


def _edit_schedule_d(ws, **fields):
    path = ws / "result.json"
    result = json.loads(path.read_text())
    result["schedule_d"].update(fields)
    path.write_text(json.dumps(result))
    # The profile carries what lines 6 and 14 take, unless the test says otherwise.
    profile_path = ws / "taxpayer_profile.json"
    profile = json.loads(profile_path.read_text())
    prior = profile.setdefault("prior_year", {})
    for part, term, line in (("part_i_short_term", "short_term", "line_6_prior_year_carryover"),
                             ("part_ii_long_term", "long_term", "line_14_prior_year_carryover")):
        amount = (fields.get(part) or {}).get(line)
        if isinstance(amount, (int, float)):
            prior[f"capital_loss_carryforward_{term}"] = abs(amount)
    profile_path.write_text(json.dumps(profile))
    return path


def test_the_builder_holds_an_mfs_loss_to_the_mfs_limit(tmp_path, capsys):
    # §1211(b): nets -2,000 / -7,000 = -9,000; the MFS limit is $1,500, not
    # the $3,000 every other status takes. Resolved by the builder from the
    # meta and profile status, not passed in by the test.
    ws = _loss_ws(tmp_path, -3000, (-2000, -7000), status="MFS", name="mfj_limit")
    assert RB._main(["--workspace", str(ws)]) == 2
    assert "filing-status-limited loss" in capsys.readouterr().err
    ws = _loss_ws(tmp_path, -1500, (-2000, -7000), status="MFS", name="mfs_limit")
    assert RB._main(["--workspace", str(ws)]) == 0
    schedule = json.loads((ws / "result.json").read_text())["schedule_d"]
    assert schedule["line_21_loss"] == -1500
    # Carryover worksheet, taxable income positive: line 4 = 1,500 absorbs
    # short-term first, 2,000 - 1,500 = 500; nothing reaches long-term, 7,000.
    assert schedule["loss_carryforward_to_next_year"] == {"short_term": 500, "long_term": 7000}


@pytest.mark.parametrize("line_21", [None, -2999, -9000])
def test_check_refuses_a_wrong_line_21_beside_a_matching_carryover(tmp_path, capsys, line_21):
    # Nets -9,000, MFJ: line 21 is the $3,000 limited loss. The carryover
    # (2,000 - 3,000 → 0; 7,000 - 1,000 → 6,000) is left as built.
    ws = _loss_ws(tmp_path, -3000, (-2000, -7000))
    args = ["--workspace", str(ws)]
    assert RB._main(args) == 0
    schedule = json.loads((ws / "result.json").read_text())["schedule_d"]
    assert schedule["loss_carryforward_to_next_year"] == {"short_term": 0, "long_term": 6000}
    _edit_schedule_d(ws, line_21_loss=line_21)
    assert RB._main(args + ["--check"]) == 2
    assert "Schedule D loss or carryover disagrees" in capsys.readouterr().err


def test_a_gain_year_clears_a_stale_carryover(tmp_path, capsys):
    # Nets 0 / +500: a gain, so no line 21 and nothing carries forward. A
    # 4,000 long-term block left by an earlier loss build would roll into
    # next year as a phantom loss.
    ws = _loss_ws(tmp_path, 500, (0, 500))
    args = ["--workspace", str(ws)]
    stale = {"short_term": 0, "long_term": 4000}
    _edit_schedule_d(ws, loss_carryforward_to_next_year=stale)
    assert RB._main(args + ["--check"]) == 2
    assert "Schedule D loss or carryover disagrees" in capsys.readouterr().err
    assert RB._main(args) == 0
    schedule = json.loads((ws / "result.json").read_text())["schedule_d"]
    assert schedule["loss_carryforward_to_next_year"] == {"short_term": 0, "long_term": 0}
    assert schedule["line_21_loss"] is None
    assert RB._main(args + ["--check"]) == 0


def _senior_loss_ws(tmp_path, wages, senior, *, name="ws", **others):
    """Nets -10,000 / 0 and line 7 -3,000 (the $3,000 limit is the same for
    Single and MFJ); line 14 = 17,750 on line 12 + the Schedule 1-A senior
    deduction on line 13b = 23,750 with a 6,000 senior deduction."""
    ws = _workspace(tmp_path, {"line_7_capital_gain": -3000, "line_12_standard_deduction": 17750,
                               "line_13b_schedule_1a_deductions": 6000},
                    schedule_d=(-10000, 0), records=[{"wages": wages}], name=name)
    path = ws / "result.json"
    result = json.loads(path.read_text())
    result["schedule_1a"] = {"senior": senior, "total": 6000, **others}
    path.write_text(json.dumps(result))
    if senior and senior["allowed"]:  # the last check works the deduction again: 6,000 for one person of 65 on a joint return
        law, profile = json.loads((ws / "tax_law_2026.json").read_text()), json.loads((ws / "taxpayer_profile.json").read_text())
        law["federal"]["schedule_1a"] = {"senior_amount_per_person": 6000, "senior_phaseout_start": {"mfj": 150000}}
        profile.setdefault("flags", {})["age_65_plus_primary"] = True
        (ws / "tax_law_2026.json").write_text(json.dumps(law))
        (ws / "taxpayer_profile.json").write_text(json.dumps(profile))
    return ws


def _senior(allowed):
    return {"raw": 0, "allowed": allowed, "disallowed_by_cap": 0, "disallowed_by_phaseout": 0}


def test_the_carryover_worksheet_adds_back_the_senior_deduction(tmp_path, capsys):
    # IRC 1212(b)(2)(B): adjusted taxable income adds back the section 151
    # deduction, and the senior deduction is 151(d)(5)(C).
    # AGI = 20,000 - 3,000 = 17,000; line 14 = 23,750 (6,000 senior).
    # Taxable income before the floor = 17,000 - 23,750 = -6,750.
    # Worksheet line 1 = -6,750 + 6,000 = -750; line 2 = 3,000;
    # line 3 = -750 + 3,000 = 2,250; line 4 = min(2,250, 3,000) = 2,250.
    # Short-term carryover = 10,000 - 2,250 = 7,750 (10,000 without the add-back).
    ws = _senior_loss_ws(tmp_path, 20000, _senior(6000))
    args = ["--workspace", str(ws)]
    assert RB._main(args) == 0, capsys.readouterr().err
    schedule = json.loads((ws / "result.json").read_text())["schedule_d"]
    assert schedule["line_21_loss"] == -3000
    assert schedule["loss_carryforward_to_next_year"] == {"short_term": 7750, "long_term": 0}
    assert RB._main(args + ["--check"]) == 0
    # The over-stated 10,000 that line 14 alone would give is refused.
    _edit_schedule_d(ws, loss_carryforward_to_next_year={"short_term": 10000, "long_term": 0})
    assert RB._main(args + ["--check"]) == 2


def test_the_last_check_refuses_a_senior_deduction_for_a_person_under_65(tmp_path, capsys):
    ws = _senior_loss_ws(tmp_path, 50000, _senior(6000))
    args = ["--workspace", str(ws)]
    assert RB._main(args) == 0 and RB._main([*args, "--check"]) == 0
    profile = json.loads((ws / "taxpayer_profile.json").read_text())
    profile["flags"]["age_65_plus_primary"] = False
    (ws / "taxpayer_profile.json").write_text(json.dumps(profile))
    capsys.readouterr()
    assert RB._main([*args, "--check"]) == 2 and "age_65_plus_primary" in capsys.readouterr().err


def test_the_senior_add_back_cannot_move_a_carryover_income_already_absorbs(tmp_path):
    # AGI = 50,000 - 3,000 = 47,000; taxable income before the floor =
    # 47,000 - 23,750 = 23,250, so line 4 = 3,000 with or without the
    # 6,000 add-back: short-term carryover = 10,000 - 3,000 = 7,000.
    ws = _senior_loss_ws(tmp_path, 50000, _senior(6000))
    assert RB._main(["--workspace", str(ws)]) == 0
    schedule = json.loads((ws / "result.json").read_text())["schedule_d"]
    assert schedule["loss_carryforward_to_next_year"] == {"short_term": 7000, "long_term": 0}


def test_a_line_13b_without_a_senior_deduction_adds_nothing_back(tmp_path):
    # Line 13b = 6,000 of tips, senior allowed 0: worksheet line 1 = -6,750,
    # line 3 = -6,750 + 3,000 < 0, line 4 = 0, so the whole 10,000 carries.
    ws = _senior_loss_ws(tmp_path, 20000, _senior(0), tips=_senior(6000))
    assert RB._main(["--workspace", str(ws)]) == 0
    schedule = json.loads((ws / "result.json").read_text())["schedule_d"]
    assert schedule["loss_carryforward_to_next_year"] == {"short_term": 10000, "long_term": 0}


@pytest.mark.parametrize("senior", [None, {}, _senior(None), _senior("6000"), _senior(float("nan")),
                                    _senior(-1), _senior(6000.01)])
def test_an_unreadable_senior_deduction_refuses_the_carryover(tmp_path, capsys, senior):
    # Reading a missing figure as 0 is the 10,000 over-stated carryover above.
    ws = _senior_loss_ws(tmp_path, 20000, senior)
    path = ws / "result.json"
    result = json.loads(path.read_text())
    if senior is None:
        del result["schedule_1a"]
    path.write_text(json.dumps(result))
    assert RB._main(["--workspace", str(ws)]) == 2
    assert "senior deduction" in capsys.readouterr().err


@pytest.mark.parametrize("senior,others,exit_code", [
    # The template's untouched zeros beside a 6,000 line 13b nobody split.
    (0, {}, 2), (0, {"tips": 0, "overtime": 0, "car_loan": 0}, 2),
    (0, {"tips": 5999.99}, 2), (6000, {"tips": 1}, 2), (6001, {"tips": -1}, 2),
    (0, {"overtime": None}, 2), (0, {"car_loan": "6000"}, 2),
    # A part nobody can read refuses even where the others make line 13b.
    (6000, {"overtime": None}, 2), (6000, {"car_loan": "0"}, 2), (6001, {"tips": -1, "car_loan": None}, 2),
    (0, {"overtime": 6000}, 0), (0, {"car_loan": 6000}, 0),
    (1000.1, {"tips": 2000.2, "overtime": 2999.7}, 0)])
def test_the_senior_add_back_needs_the_four_parts_to_make_line_13b(tmp_path, capsys, senior, others, exit_code):
    ws = _senior_loss_ws(tmp_path, 20000, _senior(senior), **{k: _senior(v) for k, v in others.items()})
    assert RB._main(["--workspace", str(ws)]) == exit_code
    assert ("adding up to line 13b" in capsys.readouterr().err) is (exit_code == 2)


@pytest.mark.parametrize("nets", [0, None, "absent"])
@pytest.mark.parametrize("fields", [
    {"line_16_combined": -9000, "loss_carryforward_to_next_year": {"short_term": 0, "long_term": 6000}},
    {"line_16_combined": -9000}, {"loss_carryforward_to_next_year": {"short_term": 6000, "long_term": 0}},
    # Typed with Schedule D's sign, typed as text, and line 21 alone.
    {"loss_carryforward_to_next_year": {"short_term": 0, "long_term": -6000}},
    {"loss_carryforward_to_next_year": {"short_term": 0, "long_term": "6000"}},
    {"loss_carryforward_to_next_year": 6000}, {"line_16_combined": "-9000"}, {"line_21_loss": -3000},
    # A gain is erased the same way, and income with it.
    {"line_16_combined": 7000}])
def test_a_recorded_result_is_not_erased_by_unfilled_nets(tmp_path, capsys, nets, fields):
    # Line 7 is unfilled too, so it agrees with nets of zero. Deriving from
    # them wrote line 16 = 0 and a 0/0 carryover over the 6,000 recorded.
    ws = _loss_ws(tmp_path, 0, (0, 0))
    path = _edit_schedule_d(ws, **fields)
    result = json.loads(path.read_text())
    for part, line in (("part_i_short_term", "line_7_net_short_term"), ("part_ii_long_term", "line_15_net_long_term")):
        if nets == "absent":
            result["schedule_d"].pop(part)
        else:
            result["schedule_d"][part][line] = nets
    path.write_text(json.dumps(result))
    before = path.read_bytes()
    assert RB._main(["--workspace", str(ws)]) == 2
    assert "Schedule D records a gain or loss" in capsys.readouterr().err
    assert path.read_bytes() == before


@pytest.mark.parametrize("block", [True, False])
def test_a_gain_beside_a_blank_net_needs_the_other_recorded(tmp_path, capsys, block):
    # The blank may be the loss that turns the total: with -9,000 in it, line
    # 7 is -3,000 and 5,500 carries, not a 500 gain and a 0/0 carryover.
    ws = _loss_ws(tmp_path, 500, (500, 0))
    path = ws / "result.json"
    result = json.loads(path.read_text())
    result["schedule_d"]["part_ii_long_term"]["line_15_net_long_term"] = None
    if block:
        result["schedule_d"]["loss_carryforward_to_next_year"] = {"short_term": 0, "long_term": 0}
    else:
        for field in ("loss_carryforward_to_next_year", "line_16_combined", "line_21_loss"):
            result["schedule_d"].pop(field, None)
    path.write_text(json.dumps(result))
    assert RB._main(["--workspace", str(ws)]) == 2
    assert "part_ii_long_term.line_15_net_long_term is not recorded" in capsys.readouterr().err


@pytest.mark.parametrize("part,line", [("part_i_short_term", "line_7_net_short_term"),
                                       ("part_ii_long_term", "line_15_net_long_term")])
def test_a_zero_beside_a_blank_net_needs_the_other_recorded(tmp_path, capsys, part, line):
    # One answered 0 says nothing of the other: -9,000 in it is a 3,000
    # deduction and a 6,000 carryover.
    ws = _loss_ws(tmp_path, 0, (0, 0))
    path = ws / "result.json"
    result = json.loads(path.read_text())
    result["schedule_d"][part][line] = None
    path.write_text(json.dumps(result))
    assert RB._main(["--workspace", str(ws)]) == 2
    assert f"schedule_d.{part}.{line} is not recorded" in capsys.readouterr().err


def test_an_unanswered_schedule_d_stays_unanswered(tmp_path):
    ws = _loss_ws(tmp_path, 0, (0, 0))
    blank = {"part_i_short_term": {"line_7_net_short_term": None}, "part_ii_long_term": {"line_15_net_long_term": None},
             "line_16_combined": None, "line_21_loss": None,
             "loss_carryforward_to_next_year": {"short_term": None, "long_term": None}}
    path = _edit_schedule_d(ws, **blank)
    assert RB._main(["--workspace", str(ws)]) == 0
    built = json.loads(path.read_text())["schedule_d"]
    # A written 0/0 told next year's rollover to retire a live carryforward.
    assert {key: built[key] for key in blank} == blank


@pytest.mark.parametrize("part, line, value", [
    ("part_ii_long_term", "line_14_prior_year_carryover", -9000),
    ("part_i_short_term", "line_1a_1099b_box_a", {"proceeds": 5000, "cost": 2000, "gain": 3000}),
    ("part_ii_long_term", "rows", [{"gain": 0}, {"gain": 12.5}])])
def test_a_sale_or_carryover_beside_blank_nets_refuses(tmp_path, capsys, part, line, value):
    # Both nets read as 0, line 7 agreed, and the 9,000 vanished from this
    # return and from next year's rollover.
    ws = _loss_ws(tmp_path, 0, (0, 0))
    schedule = _template_schedule_d()
    schedule[part][line] = value
    path = _edit_schedule_d(ws, **schedule)
    assert RB._main(["--workspace", str(ws)]) == 2
    assert "none of it reaches Form 1040 line 7" in capsys.readouterr().err
    built = json.loads(path.read_text())
    nets = {"part_i_short_term": "line_7_net_short_term", "part_ii_long_term": "line_15_net_long_term"}
    for name, net in nets.items():
        built["schedule_d"][name][net] = 0
    path.write_text(json.dumps(built))
    # Two zeros typed to pass do not make the amount disappear either.
    assert RB._main(["--workspace", str(ws)]) == 2
    assert f"{part}.{nets[part]} is 0, but" in capsys.readouterr().err


@pytest.mark.parametrize("row, carryover, distribution, code", [
    # A sale the carryover uses up exactly, to the cent and to the whole dollar.
    ({"proceeds": 12000, "cost": 3000, "gain": 9000}, -9000, 0, 0),
    ({"proceeds": 12000, "cost": 3000, "gain": 9000}, -9000.4, 0, 0),
    ({"proceeds": 12000, "cost": 3100, "adjustment": 100, "gain": 0}, -9000, 0, 0),
    ({"gain": 8000}, -9000, 1000, 0),
    ({"gain": 8000}, -9000, 0, 2),
    ({"proceeds": 12000, "cost": 3000, "gain": 0}, 0, 0, 2),
])
def test_a_zero_net_must_be_what_its_part_comes_to(tmp_path, capsys, row, carryover, distribution, code):
    ws = _loss_ws(tmp_path, 0, (0, 0))
    schedule = _template_schedule_d()
    schedule["part_i_short_term"]["line_7_net_short_term"] = 0
    long = schedule["part_ii_long_term"]
    long["line_8a_1099b_box_d"].update(row)
    long.update(line_14_prior_year_carryover=carryover, line_15_net_long_term=0)
    long["line_13_cap_gain_dist"] = distribution
    _edit_schedule_d(ws, **schedule)
    assert RB._main(["--workspace", str(ws)]) == code, capsys.readouterr().err


@pytest.mark.parametrize("prior, line_6, line_14, named", [
    # Lines 6 and 14 left at 0: the 3,000 deduction and the rest of 9,000 were
    # lost, and the 0/0 carryover written told next year nothing was left.
    ({"capital_loss_carryforward_long_term": 9000}, 0, 0, "line_14_prior_year_carryover is 0.00"),
    ({"capital_loss_carryforward_short_term": 9000}, 0, -9000, "line_6_prior_year_carryover is 0.00"),
    ({"capital_loss_carryforward_long_term": 9000}, 0, -900, "line_14_prior_year_carryover is -900.00"),
    ({"capital_loss_carryforward_long_term": 9000}, 0, 9000, "line_14_prior_year_carryover is 9,000.00"),
    ({"capital_loss_carryforward_long_term": "9000"}, 0, 0, "capital_loss_carryforward_long_term"),
    ({"capital_loss_carryforward": "9000"}, 0, 0, "capital_loss_carryforward"),
    ({"capital_loss_carryforward_long_term": 9000.4}, 0, -9000, None),  # a whole-dollar line
    ({"capital_loss_carryforward_long_term": None, "capital_loss_carryforward": None}, 0, 0, None),
    # The combined figure is never split by guess, and beside a split is spent.
    ({"capital_loss_carryforward": 9000}, 0, -9000, "both split fields"),
    ({"capital_loss_carryforward": 9000, "capital_loss_carryforward_long_term": 9000}, 0, -9000, None),
    # A loss the profile does not support, or counted in both terms.
    ({"capital_loss_carryforward_long_term": 0}, 0, -9000, "line_14_prior_year_carryover is -9,000.00"),
    ({}, 0, -9000, "line_14_prior_year_carryover is -9,000.00"),
    ({"capital_loss_carryforward_short_term": 9000}, -9000, -9000, "line_14_prior_year_carryover is -9,000.00"),
])
def test_the_profile_carryforward_reaches_schedule_d(tmp_path, capsys, prior, line_6, line_14, named):
    net = -9000 if line_14 else 0
    ws = _loss_ws(tmp_path, -3000 if net else 0, (0, net))
    schedule = _template_schedule_d()
    schedule["part_i_short_term"].update(line_6_prior_year_carryover=line_6, line_7_net_short_term=0)
    schedule["part_ii_long_term"].update(line_14_prior_year_carryover=line_14, line_15_net_long_term=net)
    _edit_schedule_d(ws, **schedule)
    path = ws / "taxpayer_profile.json"
    profile = json.loads(path.read_text())
    profile["prior_year"] = prior
    path.write_text(json.dumps(profile))
    unreadable = "9000" in prior.values()
    assert RB._main(["--workspace", str(ws)]) == (1 if unreadable else 2 if named else 0)
    err = capsys.readouterr().err
    assert named is None or named in err, err


@pytest.mark.parametrize("carryover, net, line_7, code", [
    # A 10,000 gain less 9,000. Left out of the net it taxed 9,000 more, and
    # added to it 18,000 more; both wrote a 0/0 carryover.
    (-9000, 1000, 1000, 0), (-9000, 10000, 10000, 2), (-9000, 19000, 19000, 2), (0, 10000, 10000, 0),
    # 500 from a partnership is on line 12, where this part may hold no row.
    (-9000, 1500, 1500, 0)])
def test_a_net_that_leaves_out_its_carryover_refuses(tmp_path, capsys, carryover, net, line_7, code):
    ws = _loss_ws(tmp_path, line_7, (0, net))
    schedule = _template_schedule_d()
    schedule["part_i_short_term"]["line_7_net_short_term"] = 0
    long = schedule["part_ii_long_term"]
    long["line_8a_1099b_box_d"].update(proceeds=12000, cost=2000, gain=10000)
    long.update(line_14_prior_year_carryover=carryover, line_15_net_long_term=net)
    _edit_schedule_d(ws, **schedule)
    assert RB._main(["--workspace", str(ws)]) == code, capsys.readouterr().err
    assert code == 0 or "Take the carryover off that net" in capsys.readouterr().err


def test_a_carryover_of_a_dollar_is_not_read_as_left_out(tmp_path, capsys):
    # 9,999.60 less 1.20 is 9,998.40. Each line in whole dollars, 10,000 less 1,
    # is 9,999: rounding, not a carryover left out of the net.
    ws = _loss_ws(tmp_path, 9999, (0, 9999))
    schedule = _template_schedule_d()
    schedule["part_i_short_term"]["line_7_net_short_term"] = 0
    long = schedule["part_ii_long_term"]
    long["line_8a_1099b_box_d"].update(proceeds=11999.60, cost=2000, gain=9999.60)
    long.update(line_14_prior_year_carryover=-1.20, line_15_net_long_term=9999)
    _edit_schedule_d(ws, **schedule)
    assert RB._main(["--workspace", str(ws)]) == 0, capsys.readouterr().err


@pytest.mark.parametrize("rows, cost, carryover, net", [
    # 6,000.50 less 1,000.49, twice, is 5,001 twice in whole dollars. Less a
    # carryover of 1 it is 10,001, where the cents come to 9,998.82.
    (2, 1000.49, -1.20, 10001),
    # 5,000.30 three times less 1.40 is 14,999.50, rounded once at the end. By
    # rows it is 15,002.
    (3, 1000.20, -1.40, 15000)])
def test_rounding_over_rows_is_not_a_carryover_mistake(tmp_path, capsys, rows, cost, carryover, net):
    ws = _loss_ws(tmp_path, net, (0, net))
    schedule = _template_schedule_d()
    schedule["part_i_short_term"]["line_7_net_short_term"] = 0
    long = schedule["part_ii_long_term"]
    for row in ("line_8a_1099b_box_d", "line_8b_1099b_box_d", "line_9_1099b_box_e")[:rows]:
        long[row].update(proceeds=6000.50, cost=cost, gain=round(6000.50 - cost, 2))
    long.update(line_14_prior_year_carryover=carryover, line_15_net_long_term=net)
    _edit_schedule_d(ws, **schedule)
    assert RB._main(["--workspace", str(ws)]) == 0, capsys.readouterr().err


@pytest.mark.parametrize("carryover, net", [(-1.90, 10001.90), (-1.00, 10001.00), (-1.90, 10000)])
def test_a_small_carryover_added_to_its_net_still_refuses(tmp_path, capsys, carryover, net):
    # 10,000 less 1.90 is 9,998.10. Added, the net is 3.80 too high: more than
    # whole-dollar rounding moves it.
    ws = _loss_ws(tmp_path, net, (0, net))
    schedule = _template_schedule_d()
    schedule["part_i_short_term"]["line_7_net_short_term"] = 0
    long = schedule["part_ii_long_term"]
    long["line_8a_1099b_box_d"].update(proceeds=12000, cost=2000, gain=10000)
    long.update(line_14_prior_year_carryover=carryover, line_15_net_long_term=net)
    _edit_schedule_d(ws, **schedule)
    assert RB._main(["--workspace", str(ws)]) == 2
    assert "Take the carryover off that net" in capsys.readouterr().err


def test_the_builder_names_the_schedule_d_lines_it_writes(tmp_path, capsys):
    ws = _loss_ws(tmp_path, -3000, (-2000, -7000))
    assert RB._main(["--workspace", str(ws)]) == 0
    assert ("Rewrote Schedule D: line_16_combined, line_21_loss, loss_carryforward_to_next_year."
            in capsys.readouterr().out)
    path = ws / "result.json"
    result = json.loads(path.read_text())
    result["schedule_d"]["line_21_loss"] = -2999
    path.write_text(json.dumps(result))
    assert RB._main(["--workspace", str(ws)]) == 0
    out = capsys.readouterr().out
    assert "Rewrote Schedule D: line_21_loss." in out and "Rewrote 0" not in out
    assert RB._main(["--workspace", str(ws)]) == 0
    assert "Rewrote" not in capsys.readouterr().out


def test_a_section_1291_gain_leaves_its_row_by_an_adjustment(tmp_path, capsys):
    # The 9,000 is taxed on Form 8621: a typed 0 gain is the template's own.
    ws = _loss_ws(tmp_path, 0, (0, 0))
    path = ws / "result.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"form_8621_pfic": {"funds": [{"fund_id": "f1"}]}}))
    for adjustment, code in ((0, 2), (-9000, 0)):
        schedule = _template_schedule_d()
        schedule["part_i_short_term"]["line_7_net_short_term"] = schedule["part_ii_long_term"]["line_15_net_long_term"] = 0
        schedule["part_ii_long_term"]["line_8a_1099b_box_d"].update(proceeds=12000, cost=3000, adjustment=adjustment)
        _edit_schedule_d(ws, **schedule)
        assert RB._main(["--workspace", str(ws), "--check"]) == code
        assert code == 0 or "section 1291 taxes stays off the net" in capsys.readouterr().err


@pytest.mark.parametrize("pfic", [False, True])
@pytest.mark.parametrize("part, change, named", [
    # Text is an amount nobody can add up, and read as 0 it lost the carryover.
    ("part_ii_long_term", {"line_14_prior_year_carryover": "-9000"}, "line_14_prior_year_carryover must be a finite"),
    ("part_i_short_term", {"line_1a_1099b_box_a": {"gain": "3000"}}, "line_1a_1099b_box_a.gain must be a finite"),
    ("part_i_short_term", {"line_1a_1099b_box_a": [{"proceeds": 5, "cost": "3"}]}, "line_1a_1099b_box_a.cost must be"),
    # A sale over a zero net, which a PFIC return's waiver passed.
    ("part_ii_long_term", {"line_8a_1099b_box_d": {"proceeds": 12000, "cost": 3000}}, "the difference would be lost"),
    ("part_ii_long_term", {"line_8a_1099b_box_d": {"proceeds": 5, "cost": 5, "source": "1099-B", "adjustment": None}}, None)])
def test_schedule_d_parts_are_checked_even_where_the_build_waives(tmp_path, capsys, pfic, part, change, named):
    ws = _loss_ws(tmp_path, 0, (0, 0))
    schedule = _template_schedule_d()
    schedule["part_i_short_term"]["line_7_net_short_term"] = schedule["part_ii_long_term"]["line_15_net_long_term"] = 0
    schedule[part].update(change)
    _edit_schedule_d(ws, **schedule)
    if pfic:
        path = ws / "result.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | {"form_8621_pfic": {"funds": [{"fund_id": "f1"}]}}))
    else:
        RB._main(["--workspace", str(ws)])
        capsys.readouterr()
    code = RB._main(["--workspace", str(ws), "--check"])
    err = capsys.readouterr().err
    assert (code == 0) is (named is None) and (named is None or named in err), err


@pytest.mark.parametrize("line_5, carryover, net, code", [
    # A 5,000 broker gain: a K-1's 5,000 loss brings line 7 to 0, and its 1,000
    # gain hides a 1,000 carryover's, so each must be on a line of its own.
    (-5000, 0, 0, 0), (0, 0, 0, 2), (1000, -1000, 5000, 0), (0, -1000, 5000, 2)])
def test_a_k1_amount_on_line_5_explains_a_net(tmp_path, capsys, line_5, carryover, net, code):
    ws = _loss_ws(tmp_path, net, (net, 0))
    schedule = _template_schedule_d()
    short = schedule["part_i_short_term"]
    short["line_1a_1099b_box_a"].update(proceeds=12000, cost=7000, gain=5000)
    short.update(line_5_k1=line_5, line_6_prior_year_carryover=carryover, line_7_net_short_term=net)
    schedule["part_ii_long_term"]["line_15_net_long_term"] = 0
    _edit_schedule_d(ws, **schedule)
    assert RB._main(["--workspace", str(ws)]) == code
    assert code == 0 or "a K-1's on line_5_k1" in capsys.readouterr().err


def _template_schedule_d():
    template = Path(RB.__file__).parents[1] / "templates" / "result_template.json"
    return json.loads(template.read_text())["schedule_d"]


def test_the_untouched_template_records_no_loss(tmp_path):
    # Its carryover block holds a `_comment` beside the two blanks, which
    # next year's rollover must not read as "nothing carries".
    ws = _loss_ws(tmp_path, 0, (0, 0))
    schedule = _template_schedule_d()
    assert "_comment" in schedule["loss_carryforward_to_next_year"]
    path = _edit_schedule_d(ws, **schedule)
    assert RB._main(["--workspace", str(ws)]) == 0
    from agents.lib.rollover import _capital_loss_carryforward
    assert _capital_loss_carryforward(json.loads(path.read_text())["schedule_d"], "Single") == {}


@pytest.mark.parametrize("short, exit_code", [(None, 2), (0, 0), (2000, 0)])
def test_a_net_the_template_ships_is_not_a_recorded_zero(tmp_path, capsys, short, exit_code):
    # A 9,000 long-term loss beside a forgotten 2,000 short-term gain: line 7
    # is -3,000 either way, and a shipped 0 carried 6,000 where 4,000 is right.
    ws = _loss_ws(tmp_path, -3000, (0, 0))
    schedule = _template_schedule_d()
    schedule["part_ii_long_term"]["line_15_net_long_term"] = -9000
    if short is not None:
        schedule["part_i_short_term"]["line_7_net_short_term"] = short
    path = _edit_schedule_d(ws, **schedule)
    assert RB._main(["--workspace", str(ws)]) == exit_code
    if exit_code:
        assert "part_i_short_term.line_7_net_short_term is not recorded" in capsys.readouterr().err
    else:
        carry = json.loads(path.read_text())["schedule_d"]["loss_carryforward_to_next_year"]
        assert (carry["short_term"], carry["long_term"]) == (0, 6000 - short)


@pytest.mark.parametrize("part,line", [("part_i_short_term", "line_7_net_short_term"),
                                       ("part_ii_long_term", "line_15_net_long_term")])
def test_a_recorded_loss_is_not_erased_by_a_gain_beside_a_blank_net(tmp_path, capsys, part, line):
    # A 500 gain in the other net agrees with line 7, so the blank one read
    # as 0 made line 16 = 500 and a 0/0 carryover over the 6,000 recorded.
    ws = _loss_ws(tmp_path, 500, (500, 500))
    path = _edit_schedule_d(ws, line_16_combined=-9000, line_21_loss=None,
                            loss_carryforward_to_next_year={"short_term": 0, "long_term": 6000})
    result = json.loads(path.read_text())
    result["schedule_d"][part][line] = None
    path.write_text(json.dumps(result))
    before = path.read_bytes()
    assert RB._main(["--workspace", str(ws)]) == 2
    assert "Schedule D records a gain or loss" in capsys.readouterr().err
    assert path.read_bytes() == before


@pytest.mark.parametrize("part,line", [("part_i_short_term", "line_7_net_short_term"),
                                       ("part_ii_long_term", "line_15_net_long_term")])
@pytest.mark.parametrize("null", [True, False])
def test_a_loss_carryover_needs_both_nets_recorded(tmp_path, capsys, part, line, null):
    # A missing +2,000 beside a -9,000 loss still leaves line 7 at -3,000, but
    # the carryover is 7,000 - 3,000 = 4,000, not 9,000 - 3,000 = 6,000.
    ws = _loss_ws(tmp_path, -3000, (-9000, -9000))
    path = ws / "result.json"
    result = json.loads(path.read_text())
    if null:
        result["schedule_d"][part][line] = None
    else:
        del result["schedule_d"][part]
    path.write_text(json.dumps(result))
    assert RB._main(["--workspace", str(ws)]) == 2
    assert f"schedule_d.{part}.{line} is not recorded" in capsys.readouterr().err
    # Recorded, it enters the worksheet: 0 leaves 6,000, and 2,000 leaves 4,000.
    for net, carried in ((0, 6000), (2000, 4000)):
        result["schedule_d"].setdefault(part, {})[line] = net
        path.write_text(json.dumps(result))
        assert RB._main(["--workspace", str(ws)]) == 0
        carry = json.loads(path.read_text())["schedule_d"]["loss_carryforward_to_next_year"]
        assert carry["short_term"] + carry["long_term"] == carried


@pytest.mark.parametrize("line_7,nets", [(7000, (0, 7000)), (0, (500, -500))])
def test_a_year_without_a_loss_records_a_line_16_that_is_absent(tmp_path, capsys, line_7, nets):
    ws = _loss_ws(tmp_path, line_7, nets)
    assert "line_16_combined" not in json.loads((ws / "result.json").read_text())["schedule_d"]
    assert RB._main(["--workspace", str(ws), "--check"]) == 2
    assert "schedule_d.line_16_combined reads None" in capsys.readouterr().err
    assert RB._main(["--workspace", str(ws)]) == 0
    assert json.loads((ws / "result.json").read_text())["schedule_d"]["line_16_combined"] == line_7
    # A return with no Schedule D is not given one.
    path = ws / "result.json"
    result = json.loads(path.read_text())
    del result["schedule_d"]
    result["form_1040"]["line_7_capital_gain"] = 0
    path.write_text(json.dumps(result))
    assert RB._main(["--workspace", str(ws)]) == 0
    assert not (json.loads(path.read_text()).get("schedule_d") or {})


@pytest.mark.parametrize("line_7, nets, carryover", [
    (500, (0, 500), {"short_term": 0, "long_term": 0}),
    # -9,000 less the 3,000 deducted; wages 50,000 absorb the deduction.
    (-3000, (-2000, -7000), {"short_term": 0, "long_term": 6000}),
])
@pytest.mark.parametrize("recorded", [0, 9999])
def test_the_builder_derives_line_16_and_check_refuses_a_stale_one(
        tmp_path, capsys, line_7, nets, carryover, recorded):
    # Line 16 = line 7 + line 15. The template seeds it at 0 and no step asks
    # for it, so the builder writes it in a gain year as in a loss year;
    # rollover and the planners read it, so --check refuses a stale figure.
    ws = _loss_ws(tmp_path, line_7, nets)
    _edit_schedule_d(ws, line_16_combined=recorded)
    assert RB._main(["--workspace", str(ws), "--check"]) == 2
    assert "Capital Loss Carryover Worksheet" in capsys.readouterr().err
    assert RB._main(["--workspace", str(ws)]) == 0
    schedule = json.loads((ws / "result.json").read_text())["schedule_d"]
    assert schedule["line_16_combined"] == sum(nets)
    assert schedule["loss_carryforward_to_next_year"] == carryover
    assert RB._main(["--workspace", str(ws), "--check"]) == 0


@pytest.mark.parametrize("nets", [(1000.1, 0.2), (-0.1, -0.2), (-1000.1, -0.2)])
def test_a_line_7_right_to_the_cent_builds_despite_a_float_tail(tmp_path, nets):
    # An agent that writes line 7 as the nets' sum in floats carries a tail
    # (1000.3000000000001); the return is right to the cent, as on main.
    ws = _loss_ws(tmp_path, nets[0] + nets[1], nets)
    assert RB._main(["--workspace", str(ws)]) == 0
    assert RB._main(["--workspace", str(ws), "--check"]) == 0


def test_line_7_and_worksheet_refusals_name_the_figures_and_the_remedy(tmp_path, capsys):
    ws = _loss_ws(tmp_path, -2500, (-2000, -7000), name="line_7")
    assert RB._main(["--workspace", str(ws)]) == 2
    err = capsys.readouterr().err
    assert "reads -2,500.00" in err and "net -9,000.00" in err and "must be -3,000.00" in err
    # A loss year built before line 21 was recorded: the carryover is right,
    # line_21_loss is missing, and --check says which field and what to run.
    ws = _loss_ws(tmp_path, -3000, (-2000, -7000), name="pre_line_21")
    assert RB._main(["--workspace", str(ws)]) == 0
    path = _edit_schedule_d(ws)
    result = json.loads(path.read_text())
    del result["schedule_d"]["line_21_loss"]
    path.write_text(json.dumps(result))
    assert RB._main(["--workspace", str(ws), "--check"]) == 2
    err = capsys.readouterr().err
    assert "schedule_d.line_21_loss reads None, the worksheet gives -3000" in err
    assert "Run the builder without --check" in err
    assert "loss_carryforward_to_next_year" not in err


def test_two_schedule_c_trades_keep_profit_loss_and_worksheets_separate(tmp_path):
    from agents.lib import filing_package

    ws = _schedule_c_workspace(tmp_path, other_taxes=0)
    result, profile, _, law, _ = RB.load(ws)
    sources, activities = [], []
    for person, digest, gross, paid in (("primary", "a" * 64, 50000, 16000), ("spouse", "b" * 64, 5000, 18000)):
        proof = dict(doc_id=person, sha256=digest, reviewed=True)
        costs = {"s": dict(category="supplies", amount=paid, allowed=paid / 2, business_use=.5)}
        review = dict(reviewed=True, participants=[person], qualified_joint_venture=False, returns=0,
                      cost_of_goods=0, other_income=0, depreciation=None, home_office=None,
                      expenses=[dict(proof, category="supplies", paid=paid, business_use=.5,
                                     allowed=paid / 2, reference="s")])
        if person == "primary":
            for name in ("depreciation", "home_office"):
                review[name] = dict(proof, reference=name, worksheet=name, allowed=1000)
                costs[name] = dict(category=name, amount=1000)
        activities.append(dict(activity_id=person, person=person, expense_review=review, se_treatment="regular",
                               business=f"{person} trade", naics_code="541990", accounting_method="Cash"))
        sources.append(dict(doc_id=person, file=f"documents/{person}.csv", form_type="books",
                            payer="Synthetic", person=person, source_sha256=digest, source_form={"tax_year": 2026},
                            business_activity_id=person, business_costs=costs,
                            business_receipts=[dict(payment_id=person, amount=gross, reported_by=[])],
                            key_boxes={"self_employment_book_gross": gross}))
    ledger = T.load_ledger({"records": sources})
    trade = RB.schedule_c.activity_workpaper({"activities": activities}, ledger, 2026)
    # Primary supplies 8k + depreciation 1k, then office 1k. Spouse supplies 9k.
    assert trade["line_28_total_expenses"] == 18000
    assert trade["line_30_home_office"] == 1000
    assert [row["line_31_net"] for row in trade["activities"]] == [40000, -4000]
    assert trade["line_31_net"] == 36000
    result["schedule_c"] = trade
    result["schedule_se"]["inputs"]["by_owner"]["spouse"] = dict(confirmed=True, ss_wages=0, other_net_profit=0)
    se, _ = RB.schedule_c.business_tax_workpapers(result, profile, ledger, law, require_other_taxes=True)
    assert se["by_owner"]["primary"]["line_12_se_tax"] == 5651.82
    assert se["by_owner"]["spouse"]["line_12_se_tax"] == 0
    result["form_1040"].update(RB.build(result, law, ledger, "MFJ", profile))
    result["schedule_1_other_income"] = RB.schedule1_other_workpaper(result, ledger, profile)
    result["schedule_se"] = se
    keys = [row["key"] for row in filing_package.assembly_order(result)]
    titles = [row["title"] for row in filing_package.assembly_order(result) if "trade" in row["title"]]
    assert [title.split(" — ")[1] for title in titles] == ["trade 1 (primary)", "trade 2 (spouse)"]
    for field in ("business", "naics_code", "accounting_method"):
        nameless = [activities[0], {key: value for key, value in activities[1].items() if key != field}]
        with pytest.raises(ValueError, match="each activity's own"):
            RB.schedule_c.activity_workpaper({"activities": nameless}, ledger, 2026)
    checklist = " ".join(filing_package.attachment_checklist(result))
    assert "Form 4562" in checklist and "Form 8829" in checklist
    assert [key for key in keys if key and key.startswith("schedule_c")] == [
        "schedule_c.activities.0", "schedule_c.activities.1"]


def _trades(*names, boxes=None, rows=(), costs=None, forms=(), **review):
    """One shared book, and activities whose reviews cite its costs."""
    costs = costs or {}
    record = dict(doc_id="book", file="documents/book.csv", form_type="books", payer="Synthetic", person="primary",
                  source_sha256="a" * 64, source_form={"tax_year": 2026}, business_costs=costs or None,
                  business_receipts=list(rows), key_boxes={"self_employment_book_gross": sum(r["amount"] for r in rows)})
    proof = dict(doc_id="book", sha256="a" * 64, reviewed=True)
    activities = []
    for name in names:
        own = {ref: cost for ref, cost in costs.items() if cost.get("activity_id", name) == name}
        sheet = {ref: dict(proof, reference=ref, worksheet=ref, allowed=cost["amount"])
                 for ref, cost in own.items() if ref == "home_office"}
        activities.append(dict(activity_id=name, person="primary", se_treatment="regular", business=name, naics_code="541990",
            accounting_method="Cash", expense_review=dict(dict(reviewed=True, participants=["primary"],
                qualified_joint_venture=False, returns=0, cost_of_goods=0, other_income=0, depreciation=None,
                home_office=sheet.get("home_office"), expenses=[
                    dict(proof, reference=ref, category=cost["category"], paid=cost["amount"], allowed=cost["allowed"],
                         business_use=cost["business_use"]) for ref, cost in own.items() if ref != "home_office"]), **review)))
    if len(names) == 1:
        record["business_activity_id"] = names[0]
    return activities, T.load_ledger({"records": [record, *forms]})


def _receipt(name, amount, trade=None, **more):
    return dict(payment_id=name, amount=amount, reported_by=[], **({"activity_id": trade} if trade else {}), **more)


def test_a_cost_moved_between_categories_is_published(tmp_path):
    ws = _schedule_c_workspace(tmp_path)
    _bind_trade(ws)
    # The year can be on the return alone.
    profile = json.loads((ws / "taxpayer_profile.json").read_text())
    del profile["tax_year"]
    (ws / "taxpayer_profile.json").write_text(json.dumps(profile))
    assert RB._main(["--workspace", str(ws)]) == 0
    path = ws / "result.json"
    before = json.loads(path.read_text())
    record = next(ws.rglob("*books*.json"))
    record.write_text(record.read_text().replace('"supplies"', '"utilities"'))
    PR.write_ledger(ws)
    moved = json.loads(path.read_text())
    moved["schedule_c"]["activities"][0]["expense_review"]["expenses"][0]["category"] = "utilities"
    path.write_text(json.dumps(moved))
    assert RB._main(["--workspace", str(ws)]) == 0
    after = json.loads(path.read_text())
    assert after["form_1040"] == before["form_1040"]
    categories = after["schedule_c"]["activities"][0]["expense_categories"]
    assert categories["utilities"] == after["schedule_c"]["line_28_total_expenses"] and "supplies" not in categories


def test_income_above_the_ledger_is_refused_and_not_deleted():
    work = RB.schedule_c.activity_workpaper
    activities, ledger = _trades("a", rows=[_receipt("1", 30000)])
    for typed in ({"line_1_gross_receipts": 40000}, {"activities": [{**activities[0], "line_1_gross_receipts": 40000}]}):
        with pytest.raises(ValueError, match="cash included"):
            work({"activities": activities, **typed}, ledger, 2026)
    built = work({"activities": activities, "line_1_gross_receipts": 30000}, ledger, 2026)
    assert work(built, ledger, 2026) == built
    with pytest.raises(ValueError, match="cash included"):
        work({**built, "line_1_gross_receipts": 40000}, ledger, 2026)
    # The builder's own line 1 follows a corrected book, down or up.
    for amount in (20000, 50000):
        _, corrected = _trades("a", rows=[_receipt("1", amount)])
        assert work(built, corrected, 2026)["line_1_gross_receipts"] == amount
    # Cash typed on a form that was already built, on one line or on both.
    page = {**built["activities"][0], "line_1_gross_receipts": 40000}
    for typed in ({"activities": [page]}, {"activities": [page], "line_1_gross_receipts": 40000}):
        with pytest.raises(ValueError, match="cash included"):
            work({**built, **typed}, ledger, 2026)


def test_other_income_above_its_review_is_refused():
    work = RB.schedule_c.activity_workpaper
    activities, ledger = _trades("a", rows=[_receipt("1", 30000)])
    for typed in ({"line_6_other_income": 5000}, {"activities": [{**activities[0], "line_6_other_income": 5000}]}):
        with pytest.raises(ValueError, match="expense_review.other_income"):
            work({"activities": activities, **typed}, ledger, 2026)
    activities[0]["expense_review"]["other_income"] = 5000
    built = work({"activities": activities, "line_6_other_income": 5000}, ledger, 2026)
    assert built["line_31_net"] == 35000
    # A corrected review replaces the figure the builder wrote.
    built["activities"][0]["expense_review"]["other_income"] = 0
    assert work(built, ledger, 2026)["line_31_net"] == 30000


def test_a_removed_trade_leaves_the_total():
    work = RB.schedule_c.activity_workpaper
    activities, ledger = _trades("a", "b", rows=[_receipt("1", 30000, "a"), _receipt("2", 20000, "b")])
    built = work({"activities": activities}, ledger, 2026)
    assert built["line_1_gross_receipts"] == 50000
    _, left = _trades("a", rows=[_receipt("1", 30000)])
    assert work({**built, "activities": built["activities"][:1]}, left, 2026)["line_1_gross_receipts"] == 30000


def _form(doc, digest, trade="a", **more):
    boxes = more.pop("boxes")
    return dict(doc_id=doc, file=f"documents/{doc}.pdf", form_type="1099-K", payer="Processor", person="primary",
                source_sha256=digest * 64, source_form={"tax_year": 2026}, key_boxes=boxes,
                **({"business_activity_id": trade} if trade else {}), **more)


def test_a_form_that_lists_fees_keeps_its_receipts():
    # The platform's own 1099-K names its fees, and there is no receipts book.
    fee = dict(category="commissions", amount=5000, allowed=5000, business_use=1)
    form = _form("k", "b", boxes={"self_employment_gross": 50000, "form_1099k_box_1a": 50000}, business_costs={"fee": fee})
    activities, _ = _trades("a", rows=[_receipt("1", 1)])
    activities[0]["expense_review"]["expenses"] = [dict(
        doc_id="k", sha256="b" * 64, reviewed=True, reference="fee", category="commissions", paid=5000, allowed=5000, business_use=1)]
    ledger = T.load_ledger({"records": [form]})
    built = RB.schedule_c.activity_workpaper({"activities": activities}, ledger, 2026)
    assert (built["line_1_gross_receipts"], built["line_31_net"]) == (50000, 45000)


@pytest.mark.parametrize("books", [True, False])
def test_a_personal_1099k_needs_no_trade(books):
    personal = _form("p", "c", trade=None, boxes={"form_1099k_box_1a": 800, "personal_1099k": 800, "self_employment_gross": 0})
    del personal["source_form"]
    activities, ledger = _trades("a", rows=[_receipt("1", 9000)], forms=[personal])
    if not books:
        ledger = T.load_ledger({"records": [_form("n", "d", boxes={"self_employment_gross": 9000}), personal]})
    assert RB.schedule_c.activity_workpaper({"activities": activities}, ledger, 2026)["line_1_gross_receipts"] == 9000
    # A business form still names its trade when no book does.
    nameless = T.load_ledger({"records": [_form("n", "d", trade=None, boxes={"self_employment_gross": 9000})]})
    with pytest.raises(ValueError, match="activity reference"):
        RB.schedule_c.activity_workpaper({"activities": activities}, nameless, 2026)
    # And a form for a trade the return leaves out is not dropped beside the books.
    other = _form("n", "d", trade="z", boxes={"self_employment_gross": 9000})
    _, ledger = _trades("a", rows=[_receipt("1", 9000)], forms=[other])
    with pytest.raises(ValueError, match="Unassigned"):
        RB.schedule_c.activity_workpaper({"activities": activities}, ledger, 2026)


@pytest.mark.parametrize("home,line_14,net", [(500, None, 0), (1200, 1200, -700), (1200, 400, None), (800, 400, None), (501, None, None),
                                              (800, 1200, -300)])
def test_only_form_8829_line_14_is_allowed_without_profit(home, line_14, net):
    office = dict(category="home_office", amount=home) | ({} if line_14 is None else {"form_8829_line_14": line_14})
    activities, ledger = _trades("a", rows=[_receipt("1", 500)], costs={"home_office": office})
    if net is None:
        with pytest.raises(ValueError, match="form_8829_line_14"):
            RB.schedule_c.activity_workpaper({"activities": activities}, ledger, 2026)
    else:
        assert RB.schedule_c.activity_workpaper({"activities": activities}, ledger, 2026)["line_31_net"] == net


def test_one_form_and_one_book_can_serve_two_trades():
    from agents.lib.tax_computations.federal import source_reconciliation as S
    form = dict(doc_id="k", file="documents/k.pdf", form_type="1099-K", payer="Processor", person="primary",
                source_sha256="b" * 64, source_form={"tax_year": 2026},
                key_boxes={"self_employment_gross": 50000, "form_1099k_box_1a": 50000})
    # Each trade numbers its own payments.
    rows = [{**_receipt("1", 30000, "a"), "reported_by": ["k"]}, {**_receipt("1", 20000, "b"), "reported_by": ["k"]}]
    costs = {"x": dict(category="supplies", amount=100, allowed=100, business_use=1, activity_id="a"),
             "y": dict(category="supplies", amount=300, allowed=300, business_use=1, activity_id="b")}
    activities, ledger = _trades("a", "b", rows=rows, costs=costs, forms=[form])
    assert not [problem for problem in S.review(ledger, 2026).problems if "book" in problem or "activity" in problem]
    built = RB.schedule_c.activity_workpaper({"activities": activities}, ledger, 2026)
    assert [row["line_31_net"] for row in built["activities"]] == [29900, 19700]
    # A form that names one trade still cannot pay the other.
    _, wrong = _trades("a", "b", rows=rows, costs=costs, forms=[{**form, "business_activity_id": "a"}])
    assert any("same owner and activity" in problem for problem in S.review(wrong, 2026).problems)
    _, twice = _trades("a", "b", rows=[rows[0], {**rows[1], "activity_id": "a"}], costs=costs, forms=[form])
    assert any("more than once" in problem for problem in S.review(twice, 2026).problems)
    # The other trade's cost, and a cost with no trade at all.
    swapped = json.loads(json.dumps(activities))
    swapped[0]["expense_review"]["expenses"], swapped[1]["expense_review"]["expenses"] = (
        swapped[1]["expense_review"]["expenses"], swapped[0]["expense_review"]["expenses"])
    with pytest.raises(ValueError, match="this owner and activity"):
        RB.schedule_c.activity_workpaper({"activities": swapped}, ledger, 2026)
    with pytest.raises(T.TieOutError, match="owner and activity"):
        _trades("a", "b", rows=rows, costs={"x": {key: value for key, value in costs["x"].items() if key != "activity_id"}})
    with pytest.raises(ValueError, match="activity reference"):
        RB.schedule_c.activity_workpaper({"activities": activities}, _trades("a", "b", rows=[_receipt("1", 5)])[1], 2026)


def test_other_expenses_are_listed_and_a_personal_cost_is_disallowed():
    costs = {"x": dict(category="other", amount=5000, allowed=5000, business_use=1, description="Software"),
             "y": dict(category="other", amount=300, allowed=0, business_use=0),
             "z": dict(category="other", amount=70, allowed=70, business_use=1)}
    activities, ledger = _trades("a", rows=[_receipt("1", 9000)], costs=costs)
    stale = {"activities": activities, "line_27a_other_expenses": 0, "other_expenses_detail": [{"description": "old", "amount": 1}]}
    built = RB.schedule_c.activity_workpaper(stale, ledger, 2026)
    detail = [{"description": "Software", "amount": 5000}, {"description": "z", "amount": 70}]
    for page in (built, built["activities"][0]):
        assert page["line_27a_other_expenses"] == page["line_28_total_expenses"] == 5070
        assert page["other_expenses_detail"] == detail
    costs["y"]["allowed"] = 1
    activities, ledger = _trades("a", rows=[_receipt("1", 9000)], costs=costs)
    with pytest.raises(ValueError, match="business-use share"):
        RB.schedule_c.activity_workpaper({"activities": activities}, ledger, 2026)


@pytest.mark.parametrize("fault", ["duplicate", "inflated", "share", "joint", "missing", "other_owner", "stale", "missing_review"])
def test_schedule_c_expense_faults_block_rebuild(tmp_path, fault):
    ws = _schedule_c_workspace(tmp_path)
    _bind_trade(ws)
    result, _, _, _, _ = RB.load(ws)
    review = result["schedule_c"]["activities"][0]["expense_review"]
    expense = review["expenses"][0]
    if fault == "duplicate":
        review["expenses"].append(expense)
    elif fault == "inflated":
        expense.update(paid=11000, allowed=11000)
    elif fault == "share":
        expense["business_use"] = .5
    elif fault == "joint":
        review["qualified_joint_venture"] = True
    elif fault == "missing":
        review["expenses"].clear()
    elif fault == "missing_review":
        del result["schedule_c"]["activities"][0]["expense_review"]
    elif fault == "other_owner":
        review["participants"] = ["spouse"]
    else:
        expense["sha256"] = "f" * 64
    (ws / "result.json").write_text(json.dumps(result))
    assert RB._main(["--workspace", str(ws)]) == 2
