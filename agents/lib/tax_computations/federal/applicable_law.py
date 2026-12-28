"""Readiness of the covered-year law used for a filing package."""

from datetime import datetime
import re

from agents.lib import capabilities, tax_law_fetcher as cache
from agents.lib.projection import _full_status_key, _section_computed
from agents.lib.tax_computations._shared import _STATUS_FOR_A_REFUND, SCHEDULE_3A_NOTE, _normalize_filing_status, filing_status_conflict, qbi_status_key  # noqa: E402
from agents.lib.tax_computations.state.registry import CA_FAMILY_CREDIT_LINES, STATE_SECTIONS, ca_section_key
from agents.lib.yoy_diff import _section_present


def _positive(value) -> bool:
    return cache._is_number(value) and value > 0


def schedule_3a_issue(result: dict, year, flags) -> list[str]:
    """Name the 2026 schedule that lowers a refundable credit and that nothing here computes."""
    form = result.get("form_1040") or {}
    if type(year) is not int or year < 2026 or not (any(_positive(form.get(line)) for line in (
            "line_27_eic", "line_28_refundable_actc", "line_29_refundable_aotc"))
            or isinstance(flags, dict) and flags.get("has_adoption_expenses") is True):
        return []
    return ["This toolkit does not compute Schedule 3-A, for the refund that comes from the credits of Form 1040 lines 27a, 28, 29 and 30, so the refund here "
            f"can be too high. {SCHEDULE_3A_NOTE} File with tax software."]


def _state_figures(result: dict, profile: dict, law: dict, year: int, status: str) -> tuple[set[str], list[str]]:
    active = {entry.code for entry in STATE_SECTIONS if _section_computed(result, entry.section, entry.evidence_fields)
              or entry.informational_key and _section_present(result, entry.section)}
    selected = capabilities._filing_state(profile)
    if selected and cache._expected_state_regime(selected, year):
        active.add(selected)
    if not active:
        return set(), []
    state = law.get("state")
    code = cache.declared_state_code(law)
    if code is None or not isinstance(state, dict) or active != {code} or state.get("type") != cache._expected_state_regime(code, year):
        return set(), ["The cache needs the covered-year state law for " + ", ".join(sorted(active)) + "."]

    fields = {"state.type"}
    issues = []
    if code == "CA":
        key = {"mfs": "single", "qss": "mfj"}.get(status, status)
        from agents.lib.tax_computations import CA_SCHEDULE_BY_STATUS, state_brackets_for_status
        try:
            if not state_brackets_for_status(state, status):
                issues.append("California requires the applicable covered-year tax schedule.")
        except ValueError as exc:
            return fields, [str(exc)]
        fields.update({f"state.brackets.{CA_SCHEDULE_BY_STATUS[status]}", f"state.bracket_schedule_by_status.{status}"})
        fields.update({f"state.standard_deduction.{key}", "state.personal_exemption.amount",
                       f"state.exemption_phaseout.threshold.{status}", f"state.exemption_phaseout.band.{status}",
                       "state.exemption_phaseout.reduction_per_step",
                       f"state.underpayment_screen.minimum_balance.{status}", "state.underpayment_screen.tax_fraction"})
        amt_key = "mfj" if status == "qss" else status
        fields.update({f"state.amt.exemption.{amt_key}", f"state.amt.phaseout_start.{amt_key}", "state.amt.tmt_rate",
                       "state.amt.phaseout_rate", "state.schedule_ca.fund_asset_minimum"})
        # A missing limit cannot refuse a claimed family credit, so a claim needs both.
        credit_claimed = any(_positive(cache._get_path(result, f"{ca_section_key(variant)}.{line}"))
                             for variant, lines in CA_FAMILY_CREDIT_LINES.items() for line in lines)
        for limit in ("income_limit", "investment_income_limit"):
            path = f"state.caleitc.{limit}"
            if credit_claimed or cache._get_path(law, path) is not None:
                fields.add(path)
        if profile.get("dependents") or result.get("dependents"):
            fields.add("state.dependent_exemption.amount")
        if (result.get("schedule_ca_itemized") or {}).get("use_itemized") is True:
            fields.add(f"state.itemized_phaseout.{key}")
        if any(_positive(cache._get_path(result, f"{entry.section}.line_{123 if entry.variant == '540NR' else 113}"))
               for entry in STATE_SECTIONS if entry.code == "CA"):
            fields.add("state.underpayment_rates")
        fields.update({"state.tax_table.max_taxable_income", "state.tax_table.rows"})
    elif code == "NY":
        band = (state.get("bracket_schedule_by_status") or {}).get(status)
        if band not in ("a", "b", "c"):
            return fields, ["New York requires its covered-year bracket schedule for the filing status."]
        fields.update({f"state.brackets.{band}", f"state.standard_deduction.{status}",
                       "state.tax_table.max_taxable_income", "state.tax_table.row_segments",
                       "state.tax_table.table_bases"})
    elif code == "NC":
        fields.update({"state.brackets", f"state.standard_deduction.{status}"})
        if state.get("rate_tax_year") != year:
            issues.append("state.brackets: verify the North Carolina rate for the covered year.")
        if profile.get("dependents") or result.get("dependents"):
            key = {"mfj": "mfj_qss", "qss": "mfj_qss", "hoh": "hoh"}.get(status, "single_mfs")
            fields.add(f"state.child_deduction.{key}")
    elif code == "WA":
        fields.update(f"state.wa_capital_gains.{key}" for key in
                      ("tax_year", "standard_deduction", "charitable_minimum", "charitable_cap", "rates"))
    elif code == "FL" and _section_present(result, "florida_state"):
        sales = cache._get_path(result, "florida_state.sales_tax_deduction") or {}
        if sales.get("method") == "optional_tables" and _positive(sales.get("total_line_5a_candidate")):
            fields.update({"state.sales_tax.state_rate", "state.sales_tax.county_surtax_rate"})
    for optional in ("local", "modifications"):
        if optional in state:
            fields.add(f"state.{optional}")
    return fields, issues


def _medicare_figures(status: str) -> set[str]:
    # Form 8959: a qualifying surviving spouse uses the single threshold,
    # though NIIT gives that status the joint one.
    key = {"mfj": "mfj", "mfs": "mfs"}.get(status, "single")
    return {"federal.additional_medicare_tax.rate", f"federal.additional_medicare_tax.threshold.{key}"}


def _tax_table_figures(result: dict, law: dict) -> set[str]:
    """The Tax Table keys line 16 reads. Every return needs the ceiling: it is
    what decides between the table and the Tax Computation Worksheet. The rows
    are needed when line 15 less the qualified dividends and net capital gain,
    the smallest amount any line 16 worksheet prices, is below it, and
    whenever that cannot be read. The gain is Schedule D lines 7 and 15 netted
    by `net_capital_gains`, as `return_builder` nets them, so the gate asks
    for exactly the rows the builder would price."""
    from agents.lib.tax_computations import net_capital_gains

    form = result.get("form_1040") or {}
    fields = {"federal.tax_table.max_taxable_income", "federal.tax_table.worksheet_min_income"}
    ceiling = cache._get_path(law, "federal.tax_table.max_taxable_income")
    amounts = (form.get("line_15_taxable_income"), form.get("line_3a_qualified_dividends", 0),
               cache._get_path(result, "schedule_d.part_i_short_term.line_7_net_short_term") or 0,
               cache._get_path(result, "schedule_d.part_ii_long_term.line_15_net_long_term") or 0)
    if not cache._is_number(ceiling) or not all(cache._is_number(a) for a in amounts) \
            or round(amounts[0] - amounts[1] - max(0.0, net_capital_gains(amounts[2], amounts[3])[0]), 2) < ceiling:
        fields.update({"federal.tax_table.row_segments", "federal.tax_table.pinned_rows"})
    return fields


def _federal_figures(result: dict, profile: dict, law: dict, year: int, status: str) -> set[str]:
    from agents.lib.return_builder import (POVERTY_LINES, REPAYMENT_LIMITATION, REPAYMENT_LIMITS,
                                           _POVERTY_REGIONS as POVERTY_REGIONS, schedule_2_line_1a)
    from agents.lib.tax_computations.charitable import (
        PROPERTY_LIMITS, SUBSTANTIATION_LIMITS, VEHICLE_SOLD_BY_DONEE, substantiated_gifts)
    from agents.lib.tax_computations import age_and_blind_boxes
    from agents.lib.tax_computations.federal.schedule_c import schedule_c_net

    flags = profile.get("flags") or {}
    form = result.get("form_1040") or {}
    filing_key = "mfj" if status == "qss" else status
    two_status_key = "mfj" if status == "mfj" else "single"  # a surviving spouse has the limits of a single person here
    fields = {f"federal.filing_statuses.{filing_key}.brackets", f"federal.filing_statuses.{filing_key}.standard_deduction"}

    # An itemizer's too, since the two deductions are compared. On a separate return the spouse's boxes can count.
    if age_and_blind_boxes(profile, "mfj" if status == "mfs" else status):
        fields.add(f"federal.additional_standard_deduction.{'unmarried' if status in ('single', 'hoh') else 'married'}")
    if _positive(form.get("line_3a_qualified_dividends")) or _positive(cache._get_path(result, "schedule_d.part_ii_long_term.line_15_net_long_term")):
        fields.update(f"federal.capital_gains_rates.{key}.{filing_key}" for key in ("zero_pct_limit", "fifteen_pct_limit"))
    fields.update(_tax_table_figures(result, law))
    if (profile.get("dependents") or result.get("dependents") or _positive(form.get("line_19_ctc"))
            or _positive(form.get("line_28_refundable_actc"))):
        fields.update({"federal.child_tax_credit.amount_per_child", "federal.child_tax_credit.refundable_limit",
                       f"federal.child_tax_credit.phase_out_start.{two_status_key}"})
    itemizes = (result.get("schedule_a") or {}).get("use_itemized") is True
    prior = profile.get("prior_year") or {}
    # Form 8962 line 27: whether the year limits its repayment decides line 29,
    # and in a year that does, Table 5's column for this status bounds line 28.
    if _positive(cache._get_path(result, "form_8962.line_27_excess_advance_ptc")):
        fields.add(REPAYMENT_LIMITATION)
        if cache._get_path(law, REPAYMENT_LIMITATION) is True:
            fields.add(f"{REPAYMENT_LIMITS}.{'single' if status == 'single' else 'other'}")
            # Line 4's table, for the state of residence (Tables 1-1 to 1-3).
            state = str((profile.get("address") or {}).get("state") or "").strip().upper()
            region = f"{POVERTY_LINES}.{POVERTY_REGIONS.get(state, 'contiguous')}"
            fields.update({f"{region}.rows", f"{region}.each_additional"})
    # Line 17 also holds that repayment (Schedule 2 line 1a), which is no AMT.
    line_17 = form.get("line_17_schedule2_part1")
    return_status = (result.get("meta") or {}).get("filing_status") or profile.get("filing_status")
    amt_on_line_17 = (_positive(line_17) and isinstance(line_17, (int, float))
                      and _positive(round(line_17 - schedule_2_line_1a(result, law, return_status, profile), 2)))
    if (itemizes or flags.get("has_iso_exercise") is True or _section_present(result, "form_6251")
            or amt_on_line_17 or _positive(prior.get("amt_credit_carryforward"))):
        amt_key = "single" if status == "hoh" else filing_key
        fields.update({f"federal.amt.exemption.{amt_key}", f"federal.amt.phaseout_start.{amt_key}", "federal.amt.rate_28_breakpoint"})
        if cache._get_path(law, "federal.amt.phaseout_rate") is not None:
            fields.add("federal.amt.phaseout_rate")
    if itemizes:
        fields.add("federal.salt_cap.mfs_amount" if status == "mfs" else "federal.salt_cap.amount")
    # Federal or California-only itemized gifts: both rest on these limits.
    gifts = substantiated_gifts(result)
    if gifts is None or any(gifts):
        fields.update(f"federal.charitable_substantiation.{key}" for key in SUBSTANTIATION_LIMITS)
        schedule = result.get("schedule_a")
        rows = schedule.get("charitable_substantiation") if isinstance(schedule, dict) else None
        for row in rows if isinstance(rows, list) else ():
            if isinstance(row, dict):
                sold = row.get("kind") == VEHICLE_SOLD_BY_DONEE
                kind = "vehicle_at_market_value" if sold else row.get("property_type")
                if (sold or row.get("kind") == "noncash") and isinstance(kind, str) and kind in PROPERTY_LIMITS:
                    fields.add(f"federal.charitable_substantiation.{PROPERTY_LIMITS[kind]}")
    if flags.get("has_hsa") is True or _section_present(result, "form_8889_hsa"):
        fields.update({"federal.hsa_limits.self_only", "federal.hsa_limits.family", "federal.hsa_limits.catch_up_55_plus"})
    if flags.get("has_ira_contributions") is True or _section_present(result, "ira_contribution"):
        fields.add("federal.ira_limits.contribution_limit")
    if flags.get("has_foreign_tax_paid") is True or _section_present(result, "form_1116_ftc"):
        election_key = "mfj" if status == "mfj" else "single"
        fields.add(f"federal.foreign_tax_credit_simplified.max_{election_key}")
    business_income = schedule_c_net(result, profile)
    # Triggered by the INPUTS. Keyed on Form 8959's section, a missing figure
    # left no section, so the requirement never arose: circular.
    if (_section_present(result, "form_8959_additional_medicare") or _positive(form.get("line_1a_wages"))
            or _positive(business_income)):
        fields.update(_medicare_figures(status))
    # NIIT was never required: with its threshold null compute_niit returned 0
    # and a $70,000 investment return reached a final package.
    if (_section_present(result, "form_8960_niit") or _section_present(result, "schedule_e_rentals")
            or any(_positive(form.get(line)) for line in (
                "line_2b_taxable_interest", "line_3b_ordinary_dividends", "line_7_capital_gain"))):
        niit_key = {"mfs": "mfs", "mfj": "mfj", "qss": "mfj"}.get(status, "single")  # §1411(b): the joint threshold for a surviving spouse
        fields.update({"federal.niit.rate", f"federal.niit.threshold.{niit_key}"})
    if _positive(form.get("schedule_3_line_11_excess_ss")):
        fields.update({"federal.social_security.wage_base", "federal.social_security.employee_rate"})
    if cache._get_path(result, "schedule_se.inputs.retirement.plans"):
        fields.update({"federal.retirement_401k.elective_deferral", "federal.retirement_401k.total_annual_limit"})
    business = business_income
    if _positive(cache._get_path(result, "schedule_se.schedule_2_line_4_se_tax")) or (
            _positive(business) and not (result.get("schedule_se") or {}).get("by_owner")):
        fields.update({"federal.social_security.wage_base", "federal.social_security.employee_rate",
                       "federal.se_tax.rate", "federal.se_tax.net_earnings_factor"})
    if business is not None or flags.get("has_k1_income") is True or _section_present(result, "form_8995_qbi"):
        fields.add(f"federal.qbi_threshold.{qbi_status_key(status)}")
        if _section_present(result, "form_8995_qbi"):
            fields.add("federal.qbi_deduction_rate")
            if year >= 2026 and flags.get("qbi_active_trade") is True:
                fields.update({"federal.qbi_minimum.amount", "federal.qbi_minimum.income_threshold"})
        phase_range = "mfj" if status == "mfj" else "other"
        optional = f"federal.qbi_phase_in_range.{phase_range}"
        if cache._get_path(law, optional) is not None:
            fields.add(optional)
    if _positive(form.get("line_38_estimated_tax_penalty")) and (result.get("form_2210") or {}).get("penalty_computed") is True:
        fields.add("federal.underpayment_rates")
    if _positive(cache._get_path(result, "form_8621_pfic.total_1291_addon")):
        fields.update({"federal.historical_top_rate", "federal.underpayment_rates"})
    if 2025 <= year <= 2028 and status != "mfs":
        if flags.get("has_qualified_tips") is True or _positive(cache._get_path(result, "schedule_1a.tips.allowed")):
            fields.update({"federal.schedule_1a.tips_cap", f"federal.schedule_1a.tips_overtime_phaseout_start.{two_status_key}"})
        if flags.get("has_qualified_overtime") is True or _positive(cache._get_path(result, "schedule_1a.overtime.allowed")):
            fields.update({f"federal.schedule_1a.overtime_cap.{two_status_key}", f"federal.schedule_1a.tips_overtime_phaseout_start.{two_status_key}"})
        if flags.get("has_car_loan_interest") is True or _positive(cache._get_path(result, "schedule_1a.car_loan.allowed")):
            fields.update({"federal.schedule_1a.car_loan_cap", f"federal.schedule_1a.car_loan_phaseout_start.{two_status_key}"})
        if flags.get("age_65_plus_primary") is True or flags.get("age_65_plus_spouse") is True:
            fields.update({"federal.schedule_1a.senior_amount_per_person", f"federal.schedule_1a.senior_phaseout_start.{two_status_key}"})
    if _section_present(result, "charitable_non_itemizer"):
        fields.add("federal.charitable_non_itemizer.joint_amount" if status == "mfj" else "federal.charitable_non_itemizer.amount")
    if _section_present(result, "schedule_e_rentals"):
        fields.add("federal.rental")
        if any(_section_present(result, entry.section) for entry in STATE_SECTIONS if entry.code == "CA"):
            fields.add("state.rental")
    rates = (result.get("meta") or {}).get("exchange_rates") or {}
    declared = profile.get("foreign_currencies") or []
    if not isinstance(declared, list) or not isinstance(rates, dict):
        raise ValueError("Invalid exchange-rate inputs")
    for code in [*declared, *rates]:
        if not isinstance(code, str) or not re.fullmatch(r"[A-Z]{3}", code):
            raise ValueError("Use currency codes in the exchange-rate inputs")
        if code != "USD":
            fields.add(f"exchange_rates.{code}")
    return fields


def _provenance_problem(path: str, law: dict, year: int, now: datetime, pin_paths: dict) -> str | None:
    pin = cache._pin_key(path, law)
    sources = law.get("_sources")
    provenance = law.get("_provenance")
    if not isinstance(sources, dict) or not cache._source_host_authoritative(sources.get(pin)):
        return f"{path}: pin an authoritative source at _sources.{pin}."
    if not isinstance(provenance, dict):
        return f"{path}: record covered-year live source provenance."

    value = cache._get_path(law, path)
    leaves = cache._figure_leaves(value, path)
    for leaf in leaves:
        candidates = []
        for key, entry in provenance.items():
            if not isinstance(key, str):
                continue
            parent = pin_paths.get(key, key)
            if leaf == parent or leaf.startswith(parent + "."):
                candidates.append((len(parent.split(".")), key, entry))
        if not candidates:
            return f"{leaf}: record covered-year live source provenance."
        _, key, entry = max(candidates, key=lambda item: (item[0], item[1] != pin))
        try:
            if not isinstance(entry, dict) or not cache._source_host_authoritative(entry.get("source")):
                raise ValueError
            period = entry.get("applies_to")
            if period is None or cache._check_applies_to(pin, leaf, period, year) != period:
                raise ValueError
            stamp = entry.get("retrieved")
            if not isinstance(stamp, str):
                raise ValueError
            retrieved = cache._naive(datetime.fromisoformat(stamp))
        except (TypeError, ValueError, cache.TaxLawSetError):
            return f"{leaf}: verify the authoritative source, covered year and retrieval date in _provenance.{key}."
        if cache.is_draft(entry):
            return f"{leaf}: the source is an IRS draft. Find the final form and `set` the figure again from it."
        # A retrieval stamp says when `set` ran, not that anything was fetched,
        # so a window on it was cleared by re-running `set` on an unchanged
        # value. What a figure can prove is its pin, its covered year and its
        # checksum; freshness against new legislation is the cache-level
        # STALE review and the season-open audit.
        if retrieved > now:
            return f"{leaf}: the retrieval date in _provenance.{key} is in the future."
        digests = entry.get("figure_digests")
        if not isinstance(digests, dict) or digests.get(leaf) != cache._figure_digest(cache._get_path(law, leaf)):
            return f"{leaf}: record the exact verified figure with tax_law_fetcher.py set."
    return None


def filing_issues(result: dict, profile: dict, law: dict, *, now: datetime | None = None,
                  ledger: list | None = None) -> list[str]:
    """Refuse required omissions and unverified provenance, ignoring unused blocks."""
    from agents.lib.tie_out import filing_medicare_wages, has_multiple_ss_wage_forms

    meta = result.get("meta") or {}
    year = meta.get("tax_year") or profile.get("tax_year")
    profile_year = profile.get("tax_year", year)
    law_year = law.get("tax_year")
    if (type(year) is not int or not 2000 <= year <= 2099 or type(profile_year) is not int
            or profile_year != year or type(law_year) is not int or law_year != year):
        return ["The return, profile and tax-law cache need the same covered year."]
    if conflict := filing_status_conflict(result, profile):
        return [conflict]
    try:
        raw_status = (meta.get("filing_status") or profile.get("filing_status"))
        key = _full_status_key(raw_status, "filing law")
        status = "qss" if isinstance(raw_status, str) and raw_status.strip().upper() == "QSS" else key
        fields = _federal_figures(result, profile, law, year, status)
        if _positive(filing_medicare_wages(ledger or [], None)):
            fields.update(_medicare_figures(status))
        state_fields, issues = _state_figures(result, profile, law, year, status)
    except (ValueError, TypeError, AttributeError, capabilities.CapabilityError):
        return ["Could not determine the applicable law from the return and profile."]
    if has_multiple_ss_wage_forms(ledger or []):
        fields.update({"federal.social_security.wage_base", "federal.social_security.employee_rate"})

    issues += schedule_3a_issue(result, year, profile.get("flags"))

    ceiling = cache._get_path(law, "federal.tax_table.max_taxable_income")
    floor = cache._get_path(law, "federal.tax_table.worksheet_min_income")
    if ceiling is not None and floor is not None and ceiling != floor:
        issues.append("Tax Table ceiling disagrees with the first Tax Computation Worksheet row.")

    fatca = result.get("form_8938_fatca")
    if isinstance(fatca, dict) and fatca.get("accounts"):
        from .international import filing_8938_screen
        try:
            screen = filing_8938_screen(fatca, meta.get("filing_status") or "", law, profile)
            row = ("mfj" if screen["filing_status"] == "mfj" else "single") + (
                "_foreign" if screen["lives_abroad"] else "_us")
            fields.update(f"federal.form_8938_thresholds.{row}.{name}" for name in ("year_end", "any_time"))
        except (ValueError, TypeError, AttributeError, OverflowError):
            issues.append("Verify the Form 8938 verdict, residence, filing status and covered-year thresholds.")
    pin_paths = cache.source_pins(law)
    timestamp = cache._naive(now) if now is not None else datetime.now()
    seed = cache.create_empty_tax_law(year)
    for path in sorted(fields | state_fields):
        value = cache._get_path(law, path)
        if value in (None, [], {}):
            issues.append(f"{path}: required covered-year figure is missing.")
            continue
        if value == cache._get_path(seed, path) and not path.startswith("federal.form_8938_thresholds."):
            # A statutory constant the template ships complete (the SE factor,
            # NIIT and Additional Medicare rates and thresholds). Nothing
            # fetches it, so nothing can give it provenance, and requiring
            # one blocked every Schedule C return built the documented way.
            continue
        try:
            ref = cache._reference_for(path, law, value, year)
            cache._check_against(path, ref, value, top=True, strict=False, year=year)
        except cache.TaxLawSetError:
            issues.append(f"{path}: the applicable figure is invalid for this return.")
            continue
        provenance_issue = _provenance_problem(path, law, year, timestamp, pin_paths)
        if provenance_issue:
            issues.append(provenance_issue)
    return issues


# Lines that make `_federal_figures` ask for the figures of pay, interest, dividends and gains, and of both deductions.
_ANY_RETURN = {
    "form_1040": {"line_1a_wages": 1, "line_2b_taxable_interest": 1, "line_3a_qualified_dividends": 1, "line_3b_ordinary_dividends": 1,
                  "line_7_capital_gain": 1, "schedule_3_line_11_excess_ss": 1},
    "schedule_a": {"use_itemized": True}, "schedule_ca_itemized": {"use_itemized": True},
}
_ANY_BUSINESS = {"line_1_gross_receipts": 1, "line_7_gross_income": 1, "line_28_total_expenses": 0, "line_29_tentative_profit": 1, "line_31_net": 1}


# Situations whose figures the list does not hold: the section of the guide says how to read them.
_NOT_LISTED = {
    ("has_rental_income",): "`federal.rental` and `state.rental` for rented property",
    ("has_pfic_taxable_event",): "`federal.historical_top_rate` and `federal.underpayment_rates` for Form 8621",
    ("has_foreign_accounts", "has_foreign_financial_account"): "`federal.form_8938_thresholds`: write the row again with its source, although the file holds it",
}
# The builder of Form 540 checks these for every filing status, and the safe harbor also where no penalty is due.
_CA_BUILDER_BLOCKS = ("amt", "exemption_phaseout", "underpayment_screen", "estimated_tax_safe_harbor", "bracket_schedule_by_status")
# In the papers of the year's return, which come out after the year ends. A plan goes on without them.
_CA_AFTER_THE_YEAR = ("amt", "exemption_phaseout", "itemized_phaseout", "underpayment_screen", "estimated_tax_safe_harbor", "caleitc", "schedule_ca")
# This year's are read only together with `exemption_phaseout`. A plan uses last year's whole credit, as Form 540-ES directs.
_CA_CREDIT = ("personal_exemption", "dependent_exemption")
_WHOLE_BLOCKS = ("federal.tax_table", "federal.ira_limits", "state.tax_table", *(f"federal.premium_tax_credit.poverty_lines.{region}" for region in ("contiguous", "alaska", "hawaii")), *(f"state.{name}" for name in _CA_BUILDER_BLOCKS))


def _leaves(node, path: str) -> set[str]:
    return set().union(*(_leaves(value, f"{path}.{key}") for key, value in node.items())) if isinstance(node, dict) and node else {path}


def _missing_rows(fields: set[str], law: dict) -> set[str]:
    """The empty ones. A block that must agree with itself is one row, until a part of it is written: `set-many` then takes only parts."""
    paths = {path for path in fields if cache._get_path(law, path) in (None, [], {})}
    for block in _WHOLE_BLOCKS:
        parts = {path for path in paths if path.startswith(block + ".")}
        if parts and all(cache._get_path(law, leaf) in (None, [], {}) for leaf in _leaves(cache._get_path(law, block) or {}, block)):
            paths = paths - parts | {block}
    return paths


def _state_rows(profile: dict, law: dict, result: dict, year: int, status: str) -> tuple[dict, set[str], list[str]]:
    """The law with a state block, the state's figures and notes. Only California's figures are listed."""
    code = capabilities._filing_state(profile)
    if code is None:
        if (profile.get("flags") or {}).get("lives_abroad") is True:
            return law, set(), []
        raise ValueError("Set address.state in the profile")
    if code in capabilities._TERRITORIES:  # not a state: its tax is outside this toolkit, and it has no state block
        return law, set(), []
    notes = []
    if cache.declared_state_code(law) != code:
        law = law | {"state": cache.create_state_template(code, tax_year=year)}
        notes.append(f"Write the empty state template of {code} first, with `set state`.")
    if code != "CA":
        if code == "FL":
            notes.append("Not on this list: `state.sales_tax`, for a person who itemizes with Florida's sales tax tables.")
        elif cache._expected_state_regime(code, year) != "none":
            notes.append(f"This list has NO figures for the state of {code}. Fetch all that its entry in tax-law-state.md names.")
        return law, set(), notes
    # A half-written set of rate schedules is an error to the check, and here only something to list.
    fields, _ = _state_figures(result, profile, law | {"state": law["state"] | {"brackets": {}}}, year, status)
    seed = cache.create_state_template("CA", tax_year=year)
    fields = {path for path in fields if not path.startswith("state.brackets")} | {f"state.brackets.{schedule}" for schedule in "xyz"}
    fields = fields.union(*(_leaves(seed[name], f"state.{name}") for name in _CA_BUILDER_BLOCKS))
    return law, fields | {"state.sdi_rate", "state.dependent_exemption.amount", "state.caleitc.income_limit", "state.caleitc.investment_income_limit"}, notes


def figures_fixed_by_law(year: int, filing_status: str) -> list[str]:
    """Federal amounts that a statute names and the engine holds as constants, in words, for an agent that may not use what it remembers.

    The cache has no place for them. Only for years whose Form 2441 rates were read, from the first year of today's state tax cap."""
    status = _normalize_filing_status(filing_status)
    from agents.lib import tax_computations as engine
    from agents.lib.tax_computations.federal import salt

    if not salt.phasedown_applies(year) or year not in engine._DCC_REVIEWED_YEARS:
        return []
    half = 2 if status == "MFS" else 1
    rate, phases = engine._DCC_TO_2025 if year < 2026 else engine._DCC_2026_JOINT if status == "MFJ" else engine._DCC_2026_OTHER
    steps = "; ".join(f"one point less for each {step:,.0f} of AGI, or part of it, over {start:,.0f}, but not below {floor:.0%}"
                      for start, step, floor in phases)
    lines = [
        f"State and local tax cap: it falls by {salt.SALT_PHASEDOWN_RATE / half:.0%} of the modified AGI over "
        f"{salt.magi_threshold(year, status == 'MFS'):,.0f}, but not below {salt.SALT_PHASEDOWN_FLOOR / half:,.0f}.",
        f"Mortgage interest counts on {engine._MORTGAGE_LIMIT_TCJA / half:,.0f} of debt, or on {engine._MORTGAGE_LIMIT_GRANDFATHERED / half:,.0f} "
        "for a loan from before December 16, 2017.",
        f"Form 2441: expenses up to {engine._DCC_EXPENSE_CAP_ONE:,.0f} for one person and {engine._DCC_EXPENSE_CAP_MULTI:,.0f} for more, less the "
        f"tax-free care money from a job. The rate is {rate:.0%}; {steps}.",
        f"Care money from a job is tax-free up to {engine.care_money_limit(year) / half:,.0f}.",
    ]
    if year >= engine._CHARITY_OBBBA_FLOOR_FROM:
        lines.append(f"Schedule A counts only the gifts over {engine._CHARITY_OBBBA_FLOOR_RATE:.1%} of AGI.")
    if year >= 2026:
        lines.append("Schedule 3-A, Form 1040 line 32b: the credits of lines 27a, 28, 29 and 30 above the total tax come back only when the person, or one spouse "
                     f"on a joint return, is {_STATUS_FOR_A_REFUND}, on the day of the first return for the year that claims the credit. A work or student visa "
                     "alone is not enough. When the return has such a refund and the papers do not say this, always ask it.")
    return lines


def _fields_of_a_plan(fields: set[str], year: int) -> tuple[set[str], set[str]]:
    """The figures of a return, turned into those of a plan, and California's that are not out yet."""
    late = {path for path in fields if path.startswith(tuple(f"state.{name}" for name in (*_CA_AFTER_THE_YEAR, *_CA_CREDIT)))}
    savings = _leaves(cache.create_empty_tax_law(year)["federal"]["retirement_401k"], "federal.retirement_401k")
    if year <= cache.SAVERS_CREDIT_LAST_YEAR:
        savings.add("federal.savers_credit")
    return {path for path in fields - late if not path.startswith(("federal.tax_table", "state.tax_table"))} | savings, late


def figures_to_fetch(profile: dict, law: dict, *, plan: bool = False) -> tuple[list[dict], list[str]]:
    """The empty figures that a return of this person can need, as rows for `set-many`, and notes on what is not listed.

    The last check (`filing_issues`) reads the finished return. This reads the interview, before anything is fetched, and takes
    pay, interest, dividends, a gain and itemized deductions as present. `plan` is for a year that is still open: it adds what the
    pages of a plan read, and leaves out what is published after the year ends."""
    from agents.lib.tax_computations.charitable import PROPERTY_LIMITS, SUBSTANTIATION_LIMITS

    year = law["tax_year"]
    if profile.get("tax_year") != year:
        raise ValueError("The profile and the tax-law cache need the same covered year")
    if not profile.get("filing_status"):
        raise ValueError("Set filing_status in the profile")
    status = "qss" if str(profile["filing_status"]).strip().upper() == "QSS" else _full_status_key(profile["filing_status"], "list of figures")
    flags = {name for name, answer in (profile.get("flags") or {}).items() if answer is True}
    result = _ANY_RETURN | {"meta": {"filing_status": profile["filing_status"]}}
    if "has_self_employment" in flags:
        result["schedule_c"] = _ANY_BUSINESS
    law, fields, notes = _state_rows(profile, law, result, year, status)
    fields |= _federal_figures(result, profile, law, year, status)
    fields.add(f"federal.qbi_threshold.{qbi_status_key(status)}")  # any fund can pay the dividends of Form 8995
    if "qbi_active_trade" in flags and year >= 2026:
        fields |= {"federal.qbi_minimum.amount", "federal.qbi_minimum.income_threshold"}
    if plan or "has_ira_contributions" in flags:  # the last check asks for the first limit, the return also for those of the income
        fields |= _leaves(cache.create_empty_tax_law(year)["federal"]["ira_limits"], "federal.ira_limits")
    if "has_student_loan_interest" in flags and status != "mfs":  # the deduction shrinks above an income, and a separate return has none
        fields |= {f"federal.student_loan_phaseout.{'mfj' if status == 'mfj' else 'single'}.{edge}" for edge in ("start", "end")}
    answers = profile.get("flags") or {}
    if any(answers.get(f"has_employer_retirement_plan{who}") is not False for who in (("", "_spouse") if status == "mfj" else ("",))):
        # Two employers do not see each other's 401(k), and pay above the one limit of the person is taxable.
        fields |= {f"federal.retirement_401k.{key}" for key in ("elective_deferral", "catch_up_50_plus")}
        if year >= 2025:  # its first year
            fields.add("federal.retirement_401k.catch_up_60_63")
    if "has_charitable_giving" in flags:
        fields |= {f"federal.charitable_substantiation.{key}" for key in (*SUBSTANTIATION_LIMITS, *PROPERTY_LIMITS.values())}
        if year >= 2026:  # the deduction for a person who does not itemize
            fields.add("federal.charitable_non_itemizer.joint_amount" if status == "mfj" else "federal.charitable_non_itemizer.amount")
    marketplace = capabilities._form_8962_required(answers)  # also while its two questions are open
    if plan:
        fields, late = _fields_of_a_plan(fields, year)
        if marketplace and year > 2025:  # above four times this line there is no credit, and a plan must not cross it unseen
            from agents.lib.return_builder import POVERTY_LINES, poverty_region
            fields |= {f"{POVERTY_LINES}.{poverty_region(profile)}.{part}" for part in ("rows", "each_additional")}
        if _missing_rows(late, law):
            notes.append(f"A plan goes on without {', '.join(f'`state.{name}`' for name in _CA_AFTER_THE_YEAR)}, so do not search for them: California "
                         "puts them in the papers of the year's return, after the year ends. Where one matters, the plan reads last year's or says what it left out.")
            notes.append(f"A plan reads two things from tax_law_{year - 1}.json: California's exemption credit, without which its tax reads too high, "
                         "and for a person who itemizes `state.itemized_phaseout`, the income over which it cuts deductions. "
                         "tax-law-fetch.md, \"Before the year ends\", says how to add them.")
        code = capabilities._filing_state(profile)
        row = (law.get("retirement_conformity") or {}).get(code) or {}
        if code and code in cache.create_retirement_conformity_template() and cache._expected_state_regime(code, year) != "none" and row.get("tax_year") != year:
            notes.append(f"Not on this list: `retirement_conformity.{code}`, which says if {code} allows the deduction for a 401(k), an IRA and an HSA. Without it "
                         "`/tax-retirement` counts no state saving. Its guide has the command, below \"State savings require\".")
    paths = _missing_rows(fields, law)
    if any(path.startswith("federal.tax_table") for path in paths):  # its rows are checked against the brackets of all four columns
        paths |= _missing_rows({f"federal.filing_statuses.{column}.brackets" for column in ("single", "mfj", "mfs", "hoh")}, law)
    saves = flags & {"has_employer_retirement_plan", "has_employer_retirement_plan_spouse", "has_ira_contributions"}
    if saves and not plan and year <= cache.SAVERS_CREDIT_LAST_YEAR and not (law.get("federal") or {}).get("savers_credit"):
        notes.append("Not on this list: `federal.savers_credit`, a credit for a person of lower income who pays into a 401(k) or an IRA. Look at the last income "
                     f"limit of Form 8880 for {year}. When the income can be under it, tax-law-fetch.md says how to add the limits.")
    notes += [f"Not on this list, and the profile says it can matter: {what}." for names, what in _NOT_LISTED.items() if flags & set(names)]
    if marketplace:
        notes.append("Not on this list, and the profile says it can matter: " + (
            f"the applicable percentage of Form 8962 for {year}. The law file has no place for it: read it in the IRS table and note it in answers.md."
            if plan else "`federal.premium_tax_credit` for Form 8962."))
    # In this order the brackets stand before the tax table, whose rows are checked against them.
    return [{"path": path, "value": cache._reference_for(path, law, None, year), "source": ""} for path in sorted(paths)], notes
