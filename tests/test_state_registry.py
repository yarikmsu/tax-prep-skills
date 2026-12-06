"""W10: the per-state tables derive from one registry, and nothing restates it.

Six parallel tables in four modules each had to be extended by hand when a
state was added, and nothing failed when one was missed. These pin that the
derived tables ARE the registry's projections, that every row the registry
holds is real in the result template, and that no other engine module carries
a literal listing two registered sections — which is what a local copy looks
like, and how the next drift would start.
"""

import ast
import json
from dataclasses import replace
from pathlib import Path

import pytest

from agents.lib import projection, yoy_diff
from agents.lib.tax_computations.state import registry
from agents.lib.tax_computations.state.registry import STATE_SECTIONS
from tests.engine_tree import engine_files, engine_relpath

REPO = Path(__file__).resolve().parent.parent
TEMPLATE = json.loads(
    (REPO / "agents" / "templates" / "result_template.json").read_text())


def _get(d, dotted):
    for part in dotted.split("."):
        if not isinstance(d, dict) or part not in d:
            return KeyError
        d = d[part]
    return d


def test_the_registry_holds_the_states_the_toolkit_knows():
    """California and New York return sections, Florida's statement — a
    state added or dropped is a decision, so the set is pinned exactly."""
    assert [s.code for s in STATE_SECTIONS] == ["CA", "FL", "NY", "NC", "WA", "NY", "CA"]
    assert set(registry.BY_CODE) == {"CA", "FL", "NY", "NC", "WA"}
    assert registry.BY_CODE["NY"].section == "new_york_it201"


def test_every_derived_table_is_the_registry_projection():
    assert projection.STATE_SECTION_KEYS == [s.section for s in STATE_SECTIONS]
    assert projection._STATE_SECTION_CODES == {
        s.section: s.code for s in STATE_SECTIONS}
    # IDENTITY, not equality: an equal local copy is what this refuses.
    assert projection._CA_COMPUTED_EVIDENCE_FIELDS is registry.BY_CODE[
        "CA"].evidence_fields
    assert projection._NY_COMPUTED_EVIDENCE_FIELDS is registry.BY_CODE[
        "NY"].evidence_fields
    from agents.lib import filing_package
    assert list(filing_package._STATE_SECTIONS.items()) == [
        f for s in STATE_SECTIONS for f in s.package_forms]
    assert set(s.section for s in STATE_SECTIONS) <= set(
        yoy_diff.OPTIONAL_SECTIONS)
    assert yoy_diff.INFORMATIONAL_SECTIONS == {"florida_state":
                                               "no_income_tax_statement"}
    assert set(yoy_diff.STATE_MOVER_FIELDS) == {"california_540",
                                                "new_york_it201", "north_carolina_d400", "washington_ltcg_excise", "new_york_it203", "california_540nr"}
    for s in STATE_SECTIONS:
        assert yoy_diff.STATE_MOVER_FIELDS.get(s.section, []) == list(
            s.mover_fields), s.code


def test_reviewed_form_years_and_filing_depth_are_declared():
    for row in STATE_SECTIONS:
        assert row.residency == ("full_year" if row.variant is None else "part_year_nonresident")
        if row.code == "FL":
            assert row.reviewed_years is None and row.depth == "statement"
        else:
            assert isinstance(row.reviewed_years, frozenset)
            assert 2025 in row.reviewed_years
            assert row.depth in {"computed", "computed_with_worksheets"}
    assert registry.BY_CODE["CA"].depth == "computed_with_worksheets"
    assert registry.BY_CODE["NC"].depth == "computed"


def test_engines_retain_the_registry_year_sets_by_identity():
    from agents.lib.tax_computations.state import ca, ca_credits, ca_nonresident, nc, ny_nonresident, planning, wa

    for section, years in [
        ("california_540", ca._CA_540_REVIEWED_YEARS),
        ("california_540", ca_credits._CA_CREDIT_REVIEWED_YEARS),
        ("california_540nr", ca_nonresident._CA_540NR_REVIEWED_YEARS),
        ("north_carolina_d400", nc._NC_D401_YEARS_READ),
        ("new_york_it203", ny_nonresident._NY_IT203_REVIEWED_YEARS),
        ("washington_ltcg_excise", wa._WA_REVIEWED_YEARS),
    ]:
        assert years is registry.BY_SECTION[section].reviewed_years
    assert set(planning._REVIEWED_YEARS) == {"CA", "NY", "NC"}
    for code, years in planning._REVIEWED_YEARS.items():
        assert years is registry.BY_CODE[code].reviewed_years


def test_unreviewed_2026_wa_and_ca_forms_are_still_refused():
    from agents.lib.tax_computations.state.ca import compute_ca_540
    from agents.lib.tax_computations.state.wa import compute_wa_capital_gains
    from tests.test_ca_540_builder import inputs as ca_inputs
    from tests.test_wa_state import config as wa_config, inputs as wa_inputs

    with pytest.raises(ValueError, match="source-verified TY2025 only"):
        compute_wa_capital_gains(2026, "Single", 0, wa_config(), **wa_inputs())
    if 2026 not in registry.reviewed_form_years("california_540"):
        with pytest.raises(ValueError, match="Form 540 line map has not been reviewed"):
            compute_ca_540(**ca_inputs(tax_year=2026))


def test_form540nr_consumers_use_the_reviewed_variant(monkeypatch, tmp_path):
    from agents.lib import filing_package, pdf_render, rollover

    row = registry.BY_SECTION["california_540nr"]
    years = registry.reviewed_form_years(row.section)
    year = max(years) + 1
    result = {"meta": {"tax_year": year, "ca_return_type": "540NR"},
              row.section: {"computed_tax_year": year, "allocation_review_current": True}}
    output = tmp_path / "summary.pdf"
    with pytest.raises(filing_package.FilingPackageError, match="needs its computed return"):
        filing_package._refuse_uncomputed_states(result)
    with pytest.raises(rollover.RolloverError, match="missing its computed return"):
        rollover._ca_source_path(result, "california_540.line_98")
    with pytest.raises(pdf_render.PdfRenderError, match="reviewed-year computed return"):
        pdf_render.render(result, output)
    # Change only the registry in this guard test. No unreviewed computation
    # or rendering runs.
    monkeypatch.setitem(registry.BY_SECTION, row.section, replace(row, reviewed_years=years | {year}))
    filing_package._refuse_uncomputed_states(result)
    assert rollover._ca_source_path(result, "california_540.line_98") == "california_540nr.line_102"
    monkeypatch.setattr(pdf_render, "first_non_finite", lambda _result: "numeric checks reached")
    with pytest.raises(pdf_render.PdfRenderError, match="numeric checks reached"):
        pdf_render.render(result, output)


def test_every_registered_field_is_real_in_the_result_template():
    """A row naming a field the template does not carry is evidence nothing
    can produce, or a mover that always reads zero."""
    for s in STATE_SECTIONS:
        section = TEMPLATE.get(s.section)
        assert isinstance(section, dict), s.section
        for field in s.evidence_fields:
            assert _get(section, field) is not KeyError, (s.code, field)
        for _label, path in s.mover_fields:
            assert _get(TEMPLATE, path) is not KeyError, (s.code, path)
        if s.informational_key:
            assert s.informational_key in section, (s.code,
                                                    s.informational_key)
        for key, _title in s.package_forms:
            assert isinstance(TEMPLATE.get(key), dict), (s.code, key)


def _literal_copies(source: str) -> "list[tuple[int, list[str]]]":
    sections = {s.section for s in STATE_SECTIONS}
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            elements = node.elts
        elif isinstance(node, ast.Dict):
            elements = [k for k in node.keys if k is not None]
        else:
            continue
        named = sorted({e.value for e in elements
                        if isinstance(e, ast.Constant) and e.value in sections})
        if len(named) >= 2:
            found.append((node.lineno, named))
    return found


def _form_year_copies(source: str, *, federal_rentals: bool = False) -> list[int]:
    years = {year for row in STATE_SECTIONS for year in (row.reviewed_years or ())}
    hits = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Set):
            elements = node.elts
        elif isinstance(node, ast.Compare) and any(isinstance(op, (ast.Eq, ast.NotEq)) for op in node.ops):
            if federal_rentals and ast.unparse(node) == "rental['computed_tax_year'] != 2025":
                continue
            elements = [node.left, *node.comparators]
        else:
            continue
        if any(isinstance(value, ast.Constant) and type(value.value) is int and value.value in years
               for value in elements):
            hits.append(node.lineno)
    return sorted(hits)


def test_no_state_form_year_gate_restates_the_registry():
    modules = (
        "tax_computations/state/ca.py", "tax_computations/state/nc.py",
        "tax_computations/state/planning.py", "tax_computations/state/ca_credits.py",
        "tax_computations/state/ca_nonresident.py", "tax_computations/state/ny_nonresident.py",
        "tax_computations/state/wa.py", "filing_package.py", "pdf_render.py", "rollover.py",
    )
    copies = {}
    for name in modules:
        source = (REPO / "agents" / "lib" / name).read_text(encoding="utf-8")
        hits = _form_year_copies(source, federal_rentals=name == "filing_package.py")
        if hits:
            copies[name] = hits
    assert not copies, f"state form year literals outside the registry: {copies}"


def test_form_year_copy_finder_finds_sets_and_guards():
    source = (
        "YEARS = {2025}\n"
        "FROZEN = frozenset({2025})\n"
        "if tax_year != 2025: pass\n"
        "if 2025 == reviewed_year: pass\n"
        'if rental["computed_tax_year"] != 2025: pass\n'
    )
    assert _form_year_copies(source) == [1, 2, 3, 4, 5]
    assert _form_year_copies(source, federal_rentals=True) == [1, 2, 3, 4]


def test_no_engine_module_keeps_a_local_copy_of_the_registry():
    """A literal listing two registered sections is a parallel table: the next
    state added to the registry would not reach it, and nothing would fail."""
    copies = {}
    for path in engine_files():
        if path.resolve() == Path(registry.__file__).resolve():
            continue
        hits = _literal_copies(path.read_text(encoding="utf-8"))
        if hits:
            copies[engine_relpath(path)] = hits
    assert not copies, (
        f"per-state tables outside the registry: {copies}. Derive them from "
        "agents/lib/tax_computations/state/registry.py instead")


def test_the_copy_finder_finds_a_copy():
    """Non-vacuity: the check above passes only because it can fail."""
    assert _literal_copies(
        'X = ["california_540", "new_york_it201"]\n'
        'Y = {"florida_state": 1, "california_540": 2}\n'
        'Z = ("california_540",)\n') == [
            (1, ["california_540", "new_york_it201"]),
            (2, ["california_540", "florida_state"])]


def _window_copies(source: str) -> "list[int]":
    """Lines of a dict literal mapping two PTET states to a (year, year|None)
    pair — the shape of a regime-window table, whatever it is named."""
    def is_window(v):
        return (isinstance(v, ast.Tuple) and len(v.elts) == 2
                and all(isinstance(e, ast.Constant)
                        and (e.value is None or type(e.value) is int)
                        for e in v.elts))
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Dict):
            hits = [k for k, v in zip(node.keys, node.values)
                    if isinstance(k, ast.Constant)
                    and k.value in registry.PTET_STATES and is_window(v)]
            if len(hits) >= 2:
                found.append(node.lineno)
    return found


def test_ptet_windows_have_one_copy():
    """`/tax-ptet` and `/tax-calendar` each carried their own PTET windows,
    commented "MUST stay in sync"; both now read the registry's. A window
    table anywhere else, under any name, is the next drift."""
    copies = {engine_relpath(p): hits for p in engine_files()
              if p.resolve() != Path(registry.__file__).resolve()
              and (hits := _window_copies(p.read_text(encoding="utf-8")))}
    assert not copies, f"PTET window tables outside the registry: {copies}"
    assert registry.PTET_STATES == {"CA", "NY", "NJ"}


def test_the_window_finder_finds_a_copy():
    """Non-vacuity, and the shape it must NOT match: a rate schedule."""
    assert _window_copies(
        'W = {"CA": (2021, 2030), "NJ": (2020, None)}\n'
        'R = {"CA": [(0.0, 0.093, 0.0)], "NY": [(0.0, 0.0685, 0.0)]}\n') == [1]


def test_the_shared_windows_are_read_only():
    import pytest
    with pytest.raises(TypeError):
        registry.PTET_WINDOWS["CA"] = (2021, 2035)  # type: ignore[index]


def test_ptet_window_edges():
    """CA's SB 132 sunset after TY2030 and the first year of each regime."""
    active = registry.ptet_window_active
    assert not active("CA", 2020) and active("CA", 2021)
    assert active("CA", 2030) and not active("CA", 2031)
    assert not active("NY", 2020) and active("NY", 2099)
    assert not active("NJ", 2019) and active("NJ", 2020)


# The per-state BEHAVIOUR stays in the module that owns it, keyed by code (the
# registry docstring says why). What W10 adds for those modules is that a
# state the registry says is COMPUTED and one of them never heard of cannot
# ship: nothing failed when a module was missed, and the filing package's
# CA-only table proved it — a NY package had no IT-201 (W10, third slice).
COMPUTED = [s for s in STATE_SECTIONS if s.evidence_fields]


def test_the_computed_states_are_ca_ny_and_nc():
    assert {s.code for s in COMPUTED} == {"CA", "NY", "NC", "WA"}


@pytest.mark.parametrize("s", COMPUTED, ids=lambda s: s.code)
def test_a_computed_state_is_wired_into_every_module(s):
    from agents.lib import capabilities, tax_calendar, tie_out, withholding
    # The tie-out checks the state's W-2 withholding against its section.
    if s.regime == "capital_gains_excise":
        assert s.code == "WA"
        assert "state_withholding_wa" not in tie_out.CATEGORY_TARGETS
        assert "computed in depth" in capabilities._state_note({"address": {"state": "WA"}})
        events = tax_calendar.build_events({"address": {"state": "WA"}, "flags": {}}, 2025)
        assert not any(e.category == "state_estimated_tax" for e in events)
        assert any("WA capital-gains" in e.summary for e in events)
        assert not hasattr(withholding, "build_wa_true_up")
        assert s.package_forms[0][0] == s.section
        return
    if s.variant == "IT203":
        from tests.test_ny_it203 import profile
        r = {"meta":{"ny_return_type":"IT203"},s.section:{"computed_tax_year":2025}}
        assert tie_out._category_target(r,"state_withholding_ny")[0] == s.section
        assert "computed in depth" in capabilities._state_note(profile())
        events = tax_calendar.build_events(profile(),2025)
        assert any(e.category == "state_estimated_tax" for e in events)
        extended = tax_calendar.events_extension(2025,state="NY",ny_return_type="IT203")[1]
        assert "IT-203" in extended.description
        assert s.package_forms[0][0] == s.section
        return
    if s.variant == "540NR":
        from tests.test_ca_part_year import profile
        r = {"meta": {"ca_return_type": "540NR"}, s.section: {"computed_tax_year": 2025}}
        assert tie_out._category_target(r, "state_withholding_ca")[0] == s.section
        assert "Form540NR" in capabilities._state_note(profile())
        events = tax_calendar.build_events(profile(), 2025)
        assert any(e.category == "state_estimated_tax" for e in events)
        extended = tax_calendar.events_extension(2025, state="CA", ca_return_type="540NR")[1]
        assert "Form 540NR" in extended.description
        assert s.package_forms[0][0] == s.section
        return
    category = f"state_withholding_{s.code.lower()}"
    assert tie_out.CATEGORY_TARGETS[category][0] == s.section, category
    # The capability gate tells the reader the state has a dedicated return section,
    # not that it is a bracket estimate.
    note = capabilities._state_note({"address": {"state": s.code}})
    if s.code == "CA":
        assert "Form 540 arithmetic and Schedule P" in note
        assert "checked builder" in note and "separately worked" in note
        assert "NOT COMPUTED" in note
    else:
        assert "computed in depth" in note, (s.code, note)
    # The calendar schedules the state's own estimated-tax payments.
    events = tax_calendar.build_events(
        {"address": {"state": s.code}, "flags": {}}, 2026)
    assert any(e.category == "state_estimated_tax" for e in events), s.code
    # An extension names the state return it extends, by the package's form
    # name ("Form 540", "Form IT-201"), or the October date reads federal-only.
    title = s.package_forms[0][1]
    extended = tax_calendar.events_extension(2026, state=s.code)[1]
    assert title[title.index("Form"):] in extended.description, s.code
    # Withholding has no generic state path: a state without its own true-up
    # silently drops out of /tax-withholding.
    assert callable(getattr(withholding,
                            f"build_{s.code.lower()}_true_up", None)), s.code
    # The filing package assembles the state's return.
    assert s.package_forms and s.package_forms[0][0] == s.section


def test_every_state_withholding_category_names_a_registered_state():
    """The other direction: a category for a state the registry does not
    know is a section the projection, review and package never see."""
    from agents.lib import tie_out
    for category, (section, _fields) in tie_out.CATEGORY_TARGETS.items():
        if category.startswith("state_withholding_"):
            code = category.removeprefix("state_withholding_").upper()
            assert registry.BY_CODE[code].section == section, category
