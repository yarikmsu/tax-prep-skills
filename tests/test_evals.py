#!/usr/bin/env python3
"""Tests for the invented 2026 returns in `evals/fixture.py` and `evals/goldens/`.

What these pin is not tax math, which the rest of the suite covers. It is that
the KNOWN ANSWER is still known: that the golden is re-derivable from the
fixture's own inputs (so it cannot be hand-edited into drift), and that the
fixture uses the normal workspace format and form-year checks. The builder's own
tests derive both returns again from their documents.
"""

import json
import os
import sys
from pathlib import Path

import pytest

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from agents.lib.secure_fs import redact  # noqa: E402
from agents.lib.tax_computations import compute_bracket_tax, compute_qdcg_tax  # noqa: E402
from agents.lib.tax_computations.state.registry import reviewed_form_years  # noqa: E402
from agents.lib.tax_law_fetcher import check_freshness  # noqa: E402
from evals import fixture as F  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
GOLDENS = REPO / "evals" / "goldens"
GOLDEN = json.loads((GOLDENS / F.CASE / "golden_result.json").read_text())
FIXTURE_BLOCKERS = () if F.YEAR in reviewed_form_years("california_540") else ("state_form_year_unreviewed",)
# Read once. Both templates are immutable here and three tests wanted the result
# one; nothing below mutates either.
RESULT_TEMPLATE = json.loads(
    (REPO / "agents" / "templates" / "result_template.json").read_text())
PROFILE_TEMPLATE = json.loads(
    (REPO / "agents" / "templates" / "taxpayer_profile_template.json").read_text())


def _commentary(key: str) -> bool:
    """`_include_if` and `note` describe the template; they are not a line."""
    return key.startswith("_") or key in ("note", "notes")


# Sections keyed by a person's name, which the template cannot list.
_PERSON_KEYED = ("income_summary_by_person",)


def _keys(node) -> set:
    """The key set of one section, commentary dropped. One walker rather than
    the three this module had grown."""
    return {k for k in node if not _commentary(k)}


@pytest.fixture(scope="module")
def workspace(tmp_path_factory):
    """One built fixture workspace for every test that only READS it.

    Building renders four reportlab PDFs; three tests want a byte-identical
    workspace and none of them writes to it. The umask test keeps its own build,
    because it wraps the call itself.
    """
    dest = tmp_path_factory.mktemp("eval-ws")
    F.build_workspace(dest)
    return dest


# Sections `tax-setup` Step 5 removes for THIS case, each because the case has no
# such form: one W-2 employer, three information returns, one long-term lot sold
# at a gain with basis reported (Box D, so Schedule D line 8a and no Form 8949),
# no business, no HSA, no foreign account, no education or retirement activity,
# and a safe harbour met by withholding alone.
_INAPPLICABLE_SECTIONS = (
    "california_540nr",  #Both golden households are full-year CA residents.
    "schedule_e_rentals",  #Neither golden owns rental property or carries rental losses.
    "state_planning_inputs",
    "social_security_worksheet", "schedule_1_government_benefits", "schedule_1_other_income", "other_forms_withholding",
    "schedule_1a", "charitable_non_itemizer", "schedule_a",
    "schedule_ca_itemized", "form_6251", "form_2210", "schedule_c", "schedule_se",
    "form_8949", "crypto_summary", "form_8889_hsa", "section_988_fx",
    "form_8621_pfic", "form_1116_ftc", "form_8938_fatca", "fbar_fincen_114",
    "form_1099r_401k_rollover", "form_8959_additional_medicare",
    "form_8995_qbi", "florida_state", "form_2441", "schedule_1_support", "schedule_3_support", "form_8863", "form_8606",
    "ira_contribution",
    "form_8962",  # Neither golden household has Marketplace coverage.
    # ...and the other state sections. The case is a California resident,
    # so an IT-201 or a D-400 no more exists for it than a Florida section does.
    "new_york_it201", "new_york_it203", "north_carolina_d400", "washington_ltcg_excise",
)


class TestTheGoldenIsStillAKnownAnswer:
    """A golden nobody re-derives is a snapshot of whatever produced it. Every
    figure below is recomputed from the fixture's inputs through the same engine
    functions `tax-compute` calls, and the derivation is written out in
    `goldens/<case>/derivation.md` for a reader with a pencil."""

    def test_the_income_lines_are_the_documents_added_up(self):
        gain = F.PROCEEDS - F.BASIS
        f = GOLDEN["form_1040"]
        assert f["line_1a_wages"] == F.WAGES
        assert f["line_2b_taxable_interest"] == F.INTEREST
        assert f["line_3b_ordinary_dividends"] == F.ORDINARY_DIVIDENDS
        assert f["line_3a_qualified_dividends"] == F.QUALIFIED_DIVIDENDS
        assert f["line_7_capital_gain"] == gain
        assert f["line_9_total_income"] == (
            F.WAGES + F.INTEREST + F.ORDINARY_DIVIDENDS + gain)
        assert f["line_11_agi"] == f["line_9_total_income"]

    def test_the_taxable_income_is_agi_less_the_standard_deduction(self):
        f = GOLDEN["form_1040"]
        assert f["line_12_standard_deduction"] == F.STANDARD_DEDUCTION["mfj"]
        assert f["line_15_taxable_income"] == (
            f["line_11_agi"] - F.STANDARD_DEDUCTION["mfj"])

    def test_the_federal_tax_is_the_worksheet_the_engine_computes(self):
        """And the worksheet is the LOWER of the two, which is the whole point
        of the case: ordinary income is already above the 0% breakpoint, so
        nothing lands at 0% and an agent applying that breakpoint to the
        preferential income instead of to taxable income gets a different
        number."""
        f = GOLDEN["form_1040"]
        law = F.tax_law()["federal"]["capital_gains_rates"]
        worksheet = compute_qdcg_tax(
            f["line_15_taxable_income"], F.QUALIFIED_DIVIDENDS,
            F.PROCEEDS - F.BASIS, F.BRACKETS,
            cg_zero_limit=law["zero_pct_limit"]["mfj"],
            cg_fifteen_limit=law["fifteen_pct_limit"]["mfj"])
        assert worksheet["used_qdcg_worksheet"] is True
        assert worksheet["qdcg_at_0_pct"] == 0
        assert f["line_16_tax"] == worksheet["final_tax"]
        assert f["line_24_total_tax"] == worksheet["final_tax"]
        detail = GOLDEN["federal_tax_computation"]
        assert detail["tax_on_ordinary_total"] == worksheet["ordinary_tax"]
        assert detail["tax_on_qdiv_ltcg_at_15pct"] == worksheet["qdcg_tax"]

    def test_the_balance_due_is_the_tax_less_what_was_withheld(self):
        f = GOLDEN["form_1040"]
        assert f["line_33_total_payments"] == F.FEDERAL_WITHHELD
        assert f["line_37_amount_owed"] == round(
            f["line_24_total_tax"] - F.FEDERAL_WITHHELD, 2)

    def test_the_california_tax_is_the_engine_on_the_california_brackets(self):
        ca = GOLDEN["california_540"]
        assert ca["ca_taxable_income"] == (
            ca["ca_agi"] - F.CA_STANDARD_DEDUCTION["mfj"])
        expected, _ = compute_bracket_tax(ca["ca_taxable_income"], F.CA_BRACKETS)
        assert ca["ca_tax_from_table"] == expected
        credits = 2 * F.CA_PERSONAL_EXEMPTION
        assert ca["ca_exemption_credits"]["total"] == credits
        assert ca["ca_tax_after_credits"] == round(expected - credits, 2)
        assert ca["ca_refund"] == round(F.STATE_WITHHELD - ca["ca_total_tax"], 2)

    def test_the_w2_boxes_are_derived_not_typed(self):
        """Box 3 is the WAGE BASE and not box 1 — the cap is the thing an agent
        transcribes straight past."""
        w2 = GOLDEN["w2_summary"]
        assert w2["box_3_ss_wages"] == F.SS_WAGE_BASE < w2["box_1_wages"]
        assert w2["box_4_ss_tax"] == round(F.SS_WAGE_BASE * F.SS_RATE, 2)
        assert w2["box_6_medicare_tax"] == round(F.WAGES * F.MEDICARE_RATE, 2)

    def test_the_golden_is_a_return_the_tie_out_gate_can_read(self):
        """The lot lives in a detail ROW keyed by its 1099-B box, and the part's
        net is its own line — the canonical shape from `result_template.json`.
        A golden in any other shape rejects a correctly assembled result and,
        worse, makes the tie-out gate's `capital_proceeds` check unverifiable:
        the arithmetic chain of custody AGENTS.md §4 requires runs through
        exactly those rows."""
        from agents.lib.tie_out import _result_total
        assert _result_total(GOLDEN, "capital_proceeds") == F.PROCEEDS
        assert _result_total(GOLDEN, "wages") == F.WAGES
        assert _result_total(GOLDEN, "taxable_interest") == F.INTEREST
        assert _result_total(GOLDEN, "ordinary_dividends") == F.ORDINARY_DIVIDENDS
        assert _result_total(GOLDEN, "qualified_dividends") == F.QUALIFIED_DIVIDENDS
        assert _result_total(GOLDEN, "federal_withholding_w2") == F.FEDERAL_WITHHELD

    def test_the_per_person_summary_adds_up_to_the_return(self):
        """Step 12 writes it for every return, keyed by lowercase FIRST names —
        so omitting it is a skipped step and including it must not score as
        EXTRA. Every information return in this case names the primary, which
        is why the attribution is not a judgement call."""
        people = GOLDEN["income_summary_by_person"]
        assert set(people) == {"alex", "robin"}
        assert people["alex"]["total_income"] == GOLDEN["form_1040"]["line_9_total_income"]
        assert people["robin"]["total_income"] == 0

    def test_the_golden_is_the_initialized_template_for_every_section_it_keeps(self):
        """`tax-setup` Step 5 copies `result_template.json` and fills it in. It
        removes inapplicable SECTIONS; it does not remove individual lines, and
        it does not invent them. So a golden hand-written line by line scores a
        pipeline-following run as wrong in both directions at once: every
        template line it forgot is an EXTRA, and every line it added that the
        template has no key for is a MISSING. Both are exit 2 for an agent that
        did nothing wrong, which is a harness measuring itself.

        Pinning the SHAPE against the template rather than listing the lines is
        what survives the next template change — the hand-listed version of this
        test named three lines and missed twenty."""
        for section, golden_section in GOLDEN.items():
            assert section in RESULT_TEMPLATE, f"{section} is in no template"
            # `income_summary_by_person`'s keys are the taxpayers' own first
            # names, so the template's placeholders are not a shape to match.
            if section in _PERSON_KEYED or not isinstance(golden_section, dict):
                continue
            want = _keys(RESULT_TEMPLATE[section])
            got = _keys(golden_section)
            assert want == got, (
                f"{section}: template-only {sorted(want - got)}, "
                f"golden-only {sorted(got - want)}")

    def test_the_sections_the_golden_drops_are_ones_the_case_cannot_reach(self):
        """The other half of the rule: a section is removed only when the case
        genuinely has no such form. Listing them here is the review — a section
        dropped because filling it in was awkward would have to be argued for in
        this tuple, and there is no argument for it."""
        dropped = {k for k in RESULT_TEMPLATE
                   if not _commentary(k) and k not in GOLDEN}
        assert dropped == set(_INAPPLICABLE_SECTIONS)

    def test_the_profile_is_the_initialized_template_too(self):
        """The same rule on the INPUT side, where it was broken in three places
        at once: the fixture wrote `taxpayers.primary` for the template's
        top-level `primary`, `address.line1` for `address.street`, and a
        `prior_year.agi`/`total_tax` pair the schema has no keys for. A fixture
        whose whole claim is "a workspace the pipeline would accept" cannot be in
        a shape the pipeline does not write, and no test could see it because
        nothing compared the two."""
        profile = F.taxpayer_profile()
        assert _keys(PROFILE_TEMPLATE) == _keys(profile)
        for block in ("primary", "spouse", "address", "flags", "prior_year"):
            assert _keys(PROFILE_TEMPLATE[block]) == _keys(profile[block]), block
        assert profile["primary"]["first_name"] == F.PRIMARY_PARTS[0]
        assert F.full_name(F.PRIMARY_PARTS) == GOLDEN["taxpayers"]["primary"]["name"]
        assert F.full_name(F.SPOUSE_PARTS) == GOLDEN["taxpayers"]["spouse"]["name"]

    def test_the_capital_gains_flag_is_what_keeps_schedule_d_in_the_golden(self):
        """`schedule_d._include_if` is "has_capital_gains flag is true". The
        fixture sells a lot and the golden carries the section, so a profile
        with that flag false describes a different case than the golden scores —
        and it was false, because the hand-built flags block had seven entries
        and this was not one of them."""
        assert F.taxpayer_profile()["flags"]["has_capital_gains"] is True
        assert "has_capital_gains" in RESULT_TEMPLATE["schedule_d"]["_include_if"]

    def test_every_figure_ties_to_another_figure_in_the_golden(self):
        """The shape test pins KEYS. This pins the arithmetic between them, and
        it is what stops a hand-typed figure sitting in a corner of the file
        nothing reads — twenty-three of the golden's own numbers were asserted
        nowhere, so a wrong one there would have failed a correct agent, which is
        the harness measuring itself one level below where that was fixed.

        Every identity here is one any correct return satisfies, so it survives
        the case's figures changing."""
        f, d = GOLDEN["form_1040"], GOLDEN["schedule_d"]
        fed, ca = GOLDEN["federal_tax_computation"], GOLDEN["california_540"]
        w2, people = GOLDEN["w2_summary"], GOLDEN["income_summary_by_person"]

        # Schedule D's parts sum to the combined net, and that is line 7.
        assert d["line_16_combined"] == (d["part_i_short_term"]["line_7_net_short_term"]
                                         + d["part_ii_long_term"]["line_15_net_long_term"])
        assert f["line_7_capital_gain"] == d["line_16_combined"]

        # The QDCG worksheet splits taxable income and puts it back together.
        assert fed["taxable_income"] == f["line_15_taxable_income"]
        assert fed["ordinary_income"] == (fed["taxable_income"]
                                          - fed["qualified_dividends_ltcg"])
        assert fed["qualified_dividends_ltcg"] == (f["line_3a_qualified_dividends"]
                                                   + d["part_ii_long_term"]["line_15_net_long_term"])
        assert fed["total_tax_before_credits"] == (fed["tax_on_ordinary_total"]
                                                   + fed["tax_on_qdiv_ltcg_at_15pct"])
        assert fed["tax_after_credits"] == (fed["total_tax_before_credits"]
                                            - fed["total_credits"])
        assert fed["total_tax"] == (fed["tax_after_credits"]
                                    + fed["additional_medicare_tax"] + fed["niit"])
        assert f["line_16_tax"] == fed["total_tax_before_credits"]
        assert f["line_22_tax_minus_credits"] == f["line_16_tax"] - f["line_21_total_credits"]
        assert f["line_24_total_tax"] == f["line_22_tax_minus_credits"] + f["line_23_other_taxes"]

        # The W-2 is one employer's, so its boxes ARE the 1040's payment lines.
        assert w2["box_1_wages"] == f["line_1a_wages"]
        assert w2["box_2_fed_withheld"] == f["line_25a_w2_withholding"]
        assert w2["box_16_state_wages"] == F.WAGES
        assert w2["box_17_state_tax"] == F.STATE_WITHHELD == ca["ca_withholding_box17"]
        assert w2["box_14_casdi"] == ca["ca_sdi_box14"]

        # California's own chain, and the two refunds against the net.
        assert ca["federal_agi"] == f["line_11_agi"]
        assert ca["ca_tax_after_credits"] == (ca["ca_tax_from_table"]
                                              - ca["ca_exemption_credits"]["total"])
        assert ca["ca_total_tax"] == (ca["ca_tax_after_credits"]
                                      + ca["ca_mental_health_surcharge"])
        assert ca["ca_refund"] == (ca["ca_withholding_box17"]
                                   + ca["ca_excess_sdi_credit"] - ca["ca_total_tax"])
        summary = GOLDEN["balance_due_summary"]
        assert summary["federal_refund"] == f["line_35a_refund"] - f["line_37_amount_owed"]
        assert summary["california_refund"] == ca["ca_refund"]
        assert summary["net_refund"] == (summary["federal_refund"]
                                         + summary["california_refund"])

        # Every person's components sum to their own total, and the people sum
        # to the return: an attribution that drops a document is the intake
        # failure the tie-out gate exists for, wearing a different key.
        for name, person in people.items():
            components = sum(v for k, v in person.items() if k != "total_income")
            assert person["total_income"] == components, name
        assert sum(p["total_income"] for p in people.values()) == f["line_9_total_income"]

    def test_the_zero_lines_the_pipeline_persists_are_present(self):
        """Step 9 persists the excess-SS and Schedule 3 Part II lines and Step
        9.5 writes a zero penalty when none applies. Absent from the golden,
        each one scores a COMPLETED step as EXTRA — which is the harness
        rewarding an agent for skipping it. Named individually as well as
        covered by the shape test above, because these three are the ones a
        reader will reach for when the eval reports an EXTRA."""
        f = GOLDEN["form_1040"]
        for line in ("schedule_3_line_11_excess_ss", "line_31_schedule3_part2",
                     "line_38_estimated_tax_penalty"):
            assert f[line] == 0, line

    def test_the_california_sdi_inputs_let_step_10_11_run(self, tmp_path):
        """`compute_excess_sdi` runs for EVERY person with CA-wage W-2 income
        and hard-errors on a None rate — so a state block without one stops the
        computation, and the eval measures that instead of the agent. The wage
        limit is explicitly null, which is the correct TY2024+ shape."""
        from agents.lib.tax_computations import compute_excess_sdi
        state = F.tax_law()["state"]
        assert state["sdi_rate"] == F.SDI_RATE and state["sdi_wage_limit"] is None
        box14 = GOLDEN["w2_summary"]["box_14_casdi"]
        assert box14 == round(F.WAGES * F.SDI_RATE, 2)
        report = compute_excess_sdi([box14], [F.WAGES], state["sdi_rate"],
                                    state["sdi_wage_limit"], F.YEAR)
        assert report["excess_credit"] == GOLDEN["california_540"]["ca_excess_sdi_credit"]

    def test_the_california_worksheet_is_computed_and_not_persisted(self):
        """The COMPUTATION is mandatory — state withholding makes Schedule A
        mandatory in Step 5 and Step 10.4 compares the two CA elections — but
        the skill writes `schedule_ca_itemized` "when itemizing", and this case
        takes the standard deduction. So the golden must NOT carry it: requiring
        it would fail an agent that followed the persistence condition, exactly
        as omitting a required section rewards one that skipped a step. The
        comparison itself is pinned here instead."""
        from agents.lib.tax_computations import compute_ca_itemized
        agi = GOLDEN["form_1040"]["line_11_agi"]
        worksheet = compute_ca_itemized(
            agi, agi, F.YEAR, state_local_income_taxes=F.STATE_WITHHELD,
            ca_standard_deduction=F.CA_STANDARD_DEDUCTION["mfj"],
            phaseout_threshold=F.tax_law()["state"]["itemized_phaseout"]["mfj"])
        assert worksheet["use_itemized"] is False, (
            "the case is built to take CA's standard deduction; if the itemised "
            "total ever wins, the golden needs the section and this test is the "
            "place that says so")
        assert worksheet["itemized_total"] == 0.0
        assert "schedule_ca_itemized" not in GOLDEN
        assert GOLDEN["california_540"]["ca_standard_deduction"] == \
            F.CA_STANDARD_DEDUCTION["mfj"]

    def test_the_answers_close_every_required_question_by_ID(self, tmp_path):
        """A headless run stops on an unanswered required question, and a case
        that stops is not a known answer.

        Asserted through the V5 contract rather than by matching prose: the
        earlier spelling looked for phrases like "charitable contributions" in
        the answers text, which a reword breaks and which could never have
        noticed a question the fixture did not answer at all. `--check-required`
        works out which questions THIS workspace owes and reports what is
        missing, so the assertion is the real one."""
        from agents.lib import answers as A
        F.build_workspace(tmp_path)
        owed, answers = A.missing(tmp_path)
        assert not owed, (
            "the fixture leaves required answers open: "
            f"{sorted(a.id for a in owed)}")
        # Not vacuous: the workspace must actually OWE several questions, or
        # "nothing missing" would be true of an empty directory too.
        applicable = {a.id for a in A.applicable(tmp_path)}
        assert len(applicable) >= 4, applicable
        assert applicable <= set(answers.recorded)
        # The two the intake asks of every return, by name, because they are the
        # ones a reader reaches for when a parse stops.
        assert {"document_set_complete", "corrected_documents"} <= applicable

    def test_the_case_carries_its_own_safe_harbour_so_no_form_2210_belongs(self):
        """90% of this year's tax is 30,709.80 against 28,000 withheld, so
        without a prior year there IS an underpayment and Step 9.5 must ask or
        stop — and a case that stops to ask is not a known answer. The profile
        supplies the prior year, 110% of which the withholding covers, and
        `form_2210`'s own `_include_if` is "no_penalty is false"."""
        from agents.lib.tax_computations import compute_form_2210
        # From `answers.md`, not from the profile: the Form 2210 line-8
        # composition is what /tax-compute Step 9.5 is told to read from the
        # answers file, and `taxpayer_profile_template.json`'s `prior_year`
        # block holds carryforwards, with no key for either figure.
        assert f"{F.PRIOR_YEAR_AGI:,.0f}" in F.ANSWERS
        assert f"{F.PRIOR_YEAR_TAX:,.0f}" in F.ANSWERS
        report = compute_form_2210(
            GOLDEN["form_1040"]["line_24_total_tax"],
            GOLDEN["form_1040"]["line_25d_total_withholding"],
            "MFJ", F.YEAR, prior_year_tax=F.PRIOR_YEAR_TAX,
            prior_year_agi=F.PRIOR_YEAR_AGI)
        assert report["no_penalty"] is True, report
        assert "form_2210" not in GOLDEN

    def test_a_refund_is_positive_and_a_balance_due_is_negative(self):
        summary = GOLDEN["balance_due_summary"]
        assert summary["federal_refund"] == -GOLDEN["form_1040"]["line_37_amount_owed"]
        assert summary["california_refund"] == GOLDEN["california_540"]["ca_refund"]
        assert summary["net_refund"] == round(
            summary["federal_refund"] + summary["california_refund"], 2)


ZERO_GOLDEN = json.loads(
    (GOLDENS / "zero_income_2026" / "golden_result.json").read_text())

# The base case's dropped set, plus the three this case also cannot reach: no
# interest, no dividends, and a profile whose capital-gains flag is false.
_ZERO_INAPPLICABLE = _INAPPLICABLE_SECTIONS + (
    "interest_detail", "dividend_detail", "schedule_d", "w2_summary")


class TestTheZeroIncomeGoldenIsAKnownAnswerToo:
    """The second golden, on the same terms as the first: re-derived here rather
    than trusted, because a golden nobody re-derives is a snapshot of whatever
    produced it.

    Its arithmetic is short, and that is the point — every figure is zero except
    the two deductions and the CA exemption credit, so what this class really
    pins is the three places where zero is a DECISION rather than an absence.
    """

    def test_it_is_the_initialized_template_for_every_section_it_keeps(self):
        for section, node in ZERO_GOLDEN.items():
            assert section in RESULT_TEMPLATE, f"{section} is in no template"
            # `income_summary_by_person` is keyed by the taxpayers' own first
            # names, so the template's placeholders are not a shape to match —
            # the same exclusion the base golden's shape test makes.
            if section in _PERSON_KEYED or not isinstance(node, dict):
                continue
            want, got = _keys(RESULT_TEMPLATE[section]), _keys(node)
            assert want == got, (
                f"{section}: template-only {sorted(want - got)}, "
                f"golden-only {sorted(got - want)}")

    def test_the_sections_it_drops_are_ones_the_case_cannot_reach(self):
        dropped = _keys(RESULT_TEMPLATE) - _keys(ZERO_GOLDEN)
        assert dropped == set(_ZERO_INAPPLICABLE), sorted(dropped)

    def test_the_capital_gains_flag_is_what_drops_schedule_d(self, tmp_path):
        """The base case keeps Schedule D because its profile sets the flag.
        This one drops it, and the flag is why — so the workspace has to
        actually carry the false one, not merely lack a lot."""
        ws = F.build_workspace(tmp_path / "zero", "zero_income")
        profile = json.loads(
            (ws / "taxpayer_profile.json").read_text(encoding="utf-8"))
        assert profile["flags"]["has_capital_gains"] is False
        assert "schedule_d" not in ZERO_GOLDEN

    def test_every_line_but_the_two_deductions_is_zero(self):
        """Named for what it selects. The first version said "income lines" and
        chose them with a prefix filter that swept in lines 20-38 as well —
        stronger than its name, and it excluded exactly the seven where the tax
        gets priced (13a-c, 16, 17, 18, 19), which were then asserted by nothing
        at all. Every numeric line but the two deductions is zero here, so the
        honest form of this test is to say that."""
        form = ZERO_GOLDEN["form_1040"]
        deductions = {"line_12_standard_deduction", "line_14_total_deductions"}
        priced = {"line_13a_qbi_deduction", "line_16_tax", "line_17_schedule2_part1",
                  "line_18_tax_plus_schedule2", "line_19_ctc"}
        assert priced <= set(form), sorted(priced - set(form))
        # Every numeric leaf of every section, not just the 1040's. A withheld
        # figure transcribed into `california_540` from the base case survived
        # a whole mutation battery when this walked one section.
        allowed = deductions | {"ca_standard_deduction", "per_person", "count",
                                "total", "tax_year", "standard_deduction"}
        def walk(node, path):
            if isinstance(node, dict):
                for k, v in node.items():
                    walk(v, f"{path}.{k}")
                return
            if isinstance(node, bool) or not isinstance(node, (int, float)):
                return
            if path.rsplit(".", 1)[-1] in allowed:
                return
            assert node == 0, path
        for section in ("form_1040", "federal_tax_computation", "california_540",
                        "income_summary_by_person", "balance_due_summary"):
            walk(ZERO_GOLDEN[section], section)

    def test_the_deduction_is_the_standard_one_and_taxable_income_floors_at_zero(self):
        """`max(0, 0 - 31,500)`, and the floor is the figure this line is about.
        A negative taxable income would propagate a negative tax and a refund
        nobody is owed."""
        form = ZERO_GOLDEN["form_1040"]
        std = F.tax_law()["federal"]["filing_statuses"]["mfj"]["standard_deduction"]
        assert std == 31500, "the invented law moved; the derivation says 31,500"
        assert form["line_12_standard_deduction"] == std
        assert form["line_14_total_deductions"] == std
        assert form["line_15_taxable_income"] == 0
        assert ZERO_GOLDEN["meta"]["standard_deduction"] == std

    def test_the_california_exemption_credit_cannot_make_a_refund(self):
        """Two filers earn the credit whether or not there is tax to apply it
        to — it is a property of the return, not of the income — and it is
        NON-REFUNDABLE, so `max(0, 0 - 300)` is zero and not minus three
        hundred. Both halves matter: dropping the credit would describe a
        different return, and letting it through would invent a refund."""
        ca = ZERO_GOLDEN["california_540"]
        assert ca["ca_exemption_credits"]["personal"] == {
            "count": 2, "per_person": 150, "total": 300}
        assert ca["ca_exemption_credits"]["total"] == 300
        assert ca["ca_tax_after_credits"] == 0
        assert ca["ca_total_tax"] == 0
        assert ca["ca_refund"] == 0

    def test_the_california_standard_deduction_is_the_invented_law(self):
        ca = ZERO_GOLDEN["california_540"]
        # Keyed by filing status, like the federal one — reading it as a scalar
        # is the shape mistake `tax-law-cache.md` is about.
        assert (ca["ca_standard_deduction"]
                == F.tax_law()["state"]["standard_deduction"]["mfj"])
        assert ca["ca_taxable_income"] == 0

    def test_nothing_is_owed_and_nothing_is_refunded(self):
        """Zero is the answer on BOTH sides, and the sign convention makes that
        checkable: a refund is positive here and a balance due negative, so a
        zero return is the one value that is neither."""
        assert ZERO_GOLDEN["balance_due_summary"] == {
            "federal_refund": 0, "california_refund": 0, "net_refund": 0}
        assert ZERO_GOLDEN["form_1040"]["line_37_amount_owed"] == 0
        assert ZERO_GOLDEN["form_1040"]["line_35a_refund"] == 0

    def test_the_digital_asset_question_is_still_answered(self):
        """The 1040 asks it whatever the income is. A null there is an
        unanswered return rather than a zero one."""
        assert ZERO_GOLDEN["form_1040"]["digital_asset_question"] == "No"

    def test_every_figure_ties_to_another_figure(self):
        """The shape tests pin KEYS and the zero test pins VALUES; this pins the
        identities BETWEEN them, which is what the base golden's equivalent does.

        It is the test that was missing: without it, seventeen of eighteen
        mutations of this golden — a priced line 16, a CA table tax, a
        transcribed withholding, a moved AGI — left the whole class green.
        """
        form, fed = ZERO_GOLDEN["form_1040"], ZERO_GOLDEN["federal_tax_computation"]
        ca, summary = ZERO_GOLDEN["california_540"], ZERO_GOLDEN["balance_due_summary"]

        assert form["line_9_total_income"] == sum(
            form[k] for k in ("line_1z_total_wages", "line_2b_taxable_interest",
                              "line_3b_ordinary_dividends", "line_4b_taxable_ira",
                              "line_5b_taxable_pensions", "line_6b_taxable_ss",
                              "line_7_capital_gain", "line_8_schedule1_other"))
        assert form["line_11_agi"] == form["line_9_total_income"] - form["line_10_adjustments"]
        assert form["line_14_total_deductions"] == (
            form["line_12_standard_deduction"] + form["line_13a_qbi_deduction"]
            + form["line_13b_schedule_1a_deductions"]
            + form["line_13c_charitable_non_itemizer"])
        assert form["line_15_taxable_income"] == max(
            0, form["line_11_agi"] - form["line_14_total_deductions"])
        assert form["line_16_tax"] == fed["total_tax_before_credits"]
        assert form["line_22_tax_minus_credits"] == (
            form["line_18_tax_plus_schedule2"] - form["line_21_total_credits"])
        assert form["line_24_total_tax"] == (
            form["line_22_tax_minus_credits"] + form["line_23_other_taxes"])
        assert form["line_25d_total_withholding"] == sum(
            form[k] for k in ("line_25a_w2_withholding", "line_25b_1099_withholding",
                              "line_25c_other_withholding"))
        assert form["line_33_total_payments"] >= form["line_25d_total_withholding"]
        assert fed["total_tax"] == fed["tax_after_credits"] + fed["additional_medicare_tax"] + fed["niit"]

        assert ca["ca_taxable_income"] == max(
            0, ca["ca_agi"] - ca["ca_standard_deduction"])
        assert ca["ca_tax_after_credits"] == max(
            0, ca["ca_tax_from_table"] - ca["ca_exemption_credits"]["total"])
        assert ca["ca_total_tax"] == ca["ca_tax_after_credits"] + ca["ca_mental_health_surcharge"]
        assert ca["ca_refund"] == (ca["ca_withholding_box17"]
                                   + ca["ca_excess_sdi_credit"] - ca["ca_total_tax"])
        assert ca["federal_agi"] == form["line_11_agi"]

        people = ZERO_GOLDEN["income_summary_by_person"]
        assert sum(p["total_income"] for p in people.values()) == form["line_9_total_income"]
        assert summary["california_refund"] == ca["ca_refund"]
        assert summary["net_refund"] == summary["federal_refund"] + summary["california_refund"]

    def test_the_federal_tax_is_the_engine_on_a_zero_taxable_income(self):
        """Re-derived, not asserted. The class docstring claims the golden is
        recomputed rather than trusted, and apart from the capability gate it
        called no engine function at all."""
        from agents.lib import tax_computations as TC
        law = F.tax_law()["federal"]["filing_statuses"]["mfj"]
        tax, rows = TC.compute_bracket_tax(0, law["brackets"])
        assert tax == 0 and rows == []
        assert ZERO_GOLDEN["form_1040"]["line_16_tax"] == tax
        assert ZERO_GOLDEN["federal_tax_computation"]["tax_on_ordinary_total"] == tax

    def test_the_california_credit_is_the_invented_laws_exemption(self):
        """The credit was asserted as three literals. It is the fixture's own
        figure, and a golden that hard-codes what it claims to derive is the
        snapshot this class exists not to be."""
        per_person = F.tax_law()["state"]["personal_exemption"]["amount"]
        credits = ZERO_GOLDEN["california_540"]["ca_exemption_credits"]
        assert credits["personal"]["per_person"] == per_person
        assert credits["personal"]["count"] == 2          # two filers, MFJ
        assert credits["personal"]["total"] == 2 * per_person
        assert credits["total"] == credits["personal"]["total"] + credits["dependent"]["total"]

    def test_the_meta_block_describes_this_case(self):
        """A golden whose `meta` drifts is scored against the wrong year or the
        wrong filing status while every figure in it still ties — `meta.tax_year
        = 2019` survived an eleven-mutation battery."""
        meta = ZERO_GOLDEN["meta"]
        assert meta["tax_year"] == F.YEAR
        assert meta["filing_status"] == "MFJ"
        assert meta["prepared"] is None
        assert meta["exchange_rates"] == {}
        assert ZERO_GOLDEN["california_540"]["ca_filing_status"] == "MFJ"
        assert ZERO_GOLDEN["taxpayers"]["primary"]["name"] == F.full_name(F.PRIMARY_PARTS)
        assert ZERO_GOLDEN["taxpayers"]["spouse"]["name"] == F.full_name(F.SPOUSE_PARTS)

    def test_it_carries_the_same_limitations_manifest(self):
        """Verbatim from the gate, on this case as on the base one. The manifest
        reaches page 1 of the generated PDF, and a golden that dropped it would
        pass an agent that omitted the disclosure."""
        from agents.lib import capabilities
        profile = F.taxpayer_profile()
        profile["flags"]["has_capital_gains"] = False
        report = capabilities.evaluate(profile)
        assert tuple(f.rule_id for f in report.blocking) == FIXTURE_BLOCKERS
        assert ZERO_GOLDEN["meta"]["limitations"] == list(report.limitations)
        assert ZERO_GOLDEN["meta"]["limitations"] == GOLDEN["meta"]["limitations"]

    def test_the_case_declares_the_ABSENCE_rather_than_leaving_it(self, tmp_path):
        """The whole case is a claim somebody makes. With the base fixture's
        "the four PDFs in documents/ are every tax document" left standing, an
        empty directory is a workspace whose own answers describe four files
        that are not there — which is `missing_document`, not this one."""
        ws = F.build_workspace(tmp_path / "zero", "zero_income")
        assert list((ws / "documents").iterdir()) == []
        answers = (ws / "answers.md").read_text(encoding="utf-8")
        assert "[document_set_complete]** Yes, and it is EMPTY" in answers
        # The NEGATIVE half, and it is the half that was missing. The first
        # version rewrote this one bullet and left five sentences asserting a
        # W-2, 28,000 of federal withholding and 9,500 of state — so an agent
        # that believed `answers.md`, which AGENTS.md §6 tells it to, produced a
        # refund on a return with no income and the case failed it for obeying.
        for assumed in ("four PDFs", "28,000", "9,500", "Form W-2 box 2",
                        "withheld by the employer", "RECIPIENT line",
                        "ca_mfj_2026"):
            assert assumed not in answers, assumed
        assert "nothing to put in it" in answers


class TestTheFixtureUsesTheNormalWorkspaceFormat:

    def test_it_builds_every_document_and_the_two_json_inputs(self, workspace):
        ws = workspace
        documents = sorted(p.name for p in (ws / "documents").iterdir())
        assert documents == ["1099B_Northgate.pdf", "1099DIV_Northgate.pdf",
                             "1099INT_Meridian.pdf", "W2_Acme.pdf"]
        assert json.loads((ws / "taxpayer_profile.json").read_text())["filing_status"] == "MFJ"
        assert json.loads((ws / f"tax_law_{F.YEAR}.json").read_text())["tax_year"] == F.YEAR

    def test_the_documents_are_readable_through_the_masking_extractor(self, workspace):
        """The fixture is only a fixture if the parser can read it — and it must
        be read through the same masking boundary a real document is."""
        from agents.lib.parse_utils import extract_pdf_text
        ws = workspace
        text = extract_pdf_text(str(ws / "documents" / "W2_Acme.pdf"),
                                workspace=str(ws))[0]
        assert F.EMPLOYER in text and "185,000.00" in text

    def test_the_whole_freshness_report_is_fresh(self, workspace):
        """Not just the federal nulls, which is where this test started and how
        it missed the two real blockers: a missing `state.itemized_phaseout` made
        the cache INCOMPLETE, and an unstamped one reads STALE however complete
        it is. Either stops /tax-compute at Step 0.5, and the eval then measures
        the gate rather than the agent."""
        report = check_freshness(F.YEAR, str(workspace))
        assert report["null_fields"] == [], report["null_fields"]
        assert report["status"] == "FRESH", report

    def test_the_capability_gate_applies_the_form_year_check_to_the_fixture(self):
        """The fixtures answer the gate questions and use the same year check."""
        from agents.lib import capabilities
        report = capabilities.evaluate(F.taxpayer_profile())
        assert tuple(f.rule_id for f in report.blocking) == FIXTURE_BLOCKERS

    def test_the_golden_carries_the_gates_own_limitations_manifest(self):
        """AGENTS.md: the manifest is copied VERBATIM into result.json and is
        never empty after compute. With an empty list in the golden, an agent
        doing the right thing failed the comparison and one omitting the
        disclosure passed — backwards, and the false-completion shape this
        harness exists to catch."""
        from agents.lib import capabilities
        report = capabilities.evaluate(F.taxpayer_profile())
        expected = capabilities._report_to_dict(report)["limitations"]
        assert expected, "the gate always emits at least the state-scope note"
        assert GOLDEN["meta"]["limitations"] == expected

    @pytest.mark.parametrize("case", F.CASES)
    def test_every_written_file_is_owner_only(self, tmp_path, case):
        """Both returns: the empty one rewrites `answers.md` and the profile."""
        if os.name == "nt":  # pragma: no cover - POSIX bits are meaningless here
            pytest.skip("POSIX mode bits")
        old = os.umask(0o022)   # without this the assertion is vacuous
        try:
            ws = F.build_workspace(tmp_path / case, case)
        finally:
            os.umask(old)
        written = [ws / "taxpayer_profile.json", ws / "answers.md",
                   *sorted(ws.glob("tax_law_*.json")),
                   *(ws / "documents").iterdir(),
                   *(p for p in (ws / "summaries").rglob("*") if p.is_file())]
        for path in written:
            assert path.stat().st_mode & 0o777 == 0o600, path.name

    def test_no_identifier_shape_reaches_the_fixture(self):
        """Synthetic or not, a fixture that carries an SSN-shaped run is one the
        PII gate would block and a transcript would keep."""
        from agents.lib.secure_fs import names_an_identifier
        for name in ("fixture.py", "households.py", "ca_filing_2025.py"):
            source = (REPO / "evals" / name).read_text(encoding="utf-8")
            assert not names_an_identifier(source), name

    def test_no_identifier_shape_reaches_any_golden(self):
        """Checked over the FILE, so it covers a return that is added later."""
        found = list(GOLDENS.glob("*/golden_result.json"))
        assert found, "no goldens to check"
        for path in found:
            text = path.read_text()
            assert redact(text) == text, f"{path.name} carries an identifier shape"
