# tax-compute Step 10 — state return

California Form 540 uses the checked engine builder and manual component worksheets;
the reviewed form contract is `docs/contributing/state-module-ca.md` (TY2025).
New York has its own file; every other state is
a bracket estimate. A `type: "none"` state is a positive declaration, not an
empty section.

**A TERRITORY IS NOT A STATE.** When `address.state` is PR, VI, GU, AS or MP,
the return reached here only by acknowledging `territory_resident`: compute
NO state return and no estimate. The territory's own return is out of scope.

**NEW YORK IS NOT HERE.** When `tax_law.state.code == "NY"`, run the
cache-vs-taxpayer cross-check below and then read
[state-return-ny.md](state-return-ny.md) instead of any branch in this file.
New York's `state.brackets` is keyed by §601 rate SCHEDULE rather than being a
flat list, so the generic path below does not even read it correctly — and
plain bracket math there UNDER-states the tax by the whole benefit of the
graduated schedule above the §601(d-x) recapture threshold.

**NORTH CAROLINA:** after the same cache-vs-taxpayer cross-check, when
`tax_law.state.code == "NC"`, read [state-return-nc.md](state-return-nc.md).
Its D-400 branch replaces the generic bracket estimate below.

**WASHINGTON:** after that cross-check, `state.code == "WA"` routes to
[state-return-wa.md](state-return-wa.md). Use its `capital_gains_excise`
regime and LONG-TERM base; never an ordinary-income bracket estimate.

## Contents

- [Step 10: State Return](#step-10-state-return)

---

### Step 10: State Return

**Declared CA part-year filing first:** validate `ca_540nr_plan(profile)` through the
launcher. A valid Form540NR plan selects CA law regardless of mailing address;
require matching covered-year CA law, read
[state-return-ca-part-year.md](state-return-ca-part-year.md), and return to Step11.
Never run the full-year Form540 branch for this plan. Malformed or competing
plans stop.

**Declared NY filing first:** validate `ny_it203_plan(profile)` through the
launcher. A valid IT203 plan selects NY law regardless of mailing address:
require `tax_law.state.code == "NY"` and matching year, then read
[state-return-ny-nonresident.md](state-return-ny-nonresident.md) and return to
Step 11. Do not compute a resident return for the mailing-address state.
Malformed plans hard-stop. With no NY plan, the cross-check below still applies.

**Cache-vs-taxpayer cross-check — BEFORE any state branching, for ALL
regimes (round-4 finding E):** `tax_law.state.code` MUST equal the
taxpayer's validated `taxpayer_profile.json address.state`. The round-3/
round-4 freshness guards in `tax_law_fetcher.py` only validate that a cache
is internally consistent (`state.type` matches `state.code`) — they never
compare the cache against the TAXPAYER, so a stale-but-valid cache left over
from a different state (e.g. a leftover FL `type: "none"` cache sitting
beside a CA taxpayer's workspace after an address correction) would
otherwise pass every existing check and silently write the FL no-income-tax
statement while skipping Form 540 entirely — an affirmative "you owe
nothing" statement for the wrong reason. If `tax_law.state.code` !=
`taxpayer_profile.address.state`, HARD STOP: "state cache is for
{cache_code} but the taxpayer resides in {profile_state} — re-run
/tax-setup to fetch the correct state law; do NOT compute any state
branch." Do not compute Form 540, the FL no-income-tax statement, the
generic-state path, or any other state branch until this check passes.

Read taxpayer's state from `taxpayer_profile.json`. Compute state return:

**California (Form 540):**
1. Start with Federal AGI
2. Schedule CA adjustments:
   - Record **[ca_investment_sources]** in `answers.md`, including an explicit
     none. Follow the parse skill's `references/california-investments.md`:
     every relevant ledger record needs explicit components and reviewed
     `ca_investments` metadata. Obtain missing supplements before computing.
     The checked builder runs `compute_ca_schedule_ca` from those records:
     direct US interest and eligible fund shares subtract on line 2 column B;
     nonexempt municipal interest/DIV box 12 add on line 2 column C. Fund asset
     qualification uses fetched `state.schedule_ca.fund_asset_minimum` for each
     quarter, independently of the income percentage. Never type these totals.
   - HSA add-backs (employer contributions + HSA earnings) — CA non-conformity.
     The employer add-back must equal Form 8889 line 9 (W-2 box 12 code W).
     The builder also adds back the federal HSA deduction from Form 8889
     line 13 (Section C line 13, column B) and puts HSA earnings in line 2
     column C; never type either.
   - Day care money from a job (W-2 box 10): where the federal exclusion (Form 2441 Part III)
     is larger than California's limit for the year, the part above that limit is California
     income. Add it to `other_additions`, with `ca_has_other_schedule_ca_adjustments` yes. The
     limit is in `answers.md`, or in the year's FTB 3506 instructions. No gate notices it left out.
   - California lottery winnings on a W-2G (`w2g_income.ca_lottery_income`) are
     derived as `ca_lottery_subtraction` (Section B line 8b, column B).
   - Subtract the federally taxable Social Security on Form 1040 line 6b,
     recording `schedule_ca_adjustments.taxable_social_security_subtraction`.
     Do not subtract the gross SSA-1099 benefits.
   - Subtract only `form_1040.taxable_state_refund`, the amount included in
     federal AGI from the tax-benefit worksheet; record it as
     `schedule_ca_adjustments.taxable_state_refund_subtraction`.
     Record **[ca_state_refund_worksheet]** when a refund is present; this is
     the federal worksheet's confirmed taxable part, including zero. The builder
     derives both subtractions and the totals; the tie-out checks them even if
     a screening flag says no or a limitation was acknowledged.
   - The checked government-benefits workpaper derives net UI and eligible
     governmental PFL subtractions from amounts actually included federally.
     `unemployment_subtraction` and `paid_family_leave_subtraction` are derived;
     their source-reviewed routes populate Section B line 7 column B or the
     Other Income subtraction. Follow `references/government-benefits.md` in
     the parse skill; unknown CA treatment of non-EDD programs must be resolved.
     Do not add gross benefits or duplicate these amounts in other subtractions.
     UI/PFL alone no longer sets `ca_has_other_schedule_ca_adjustments`;
     re-answer an older flag set only by these now-computed benefits.
   - Enter other acknowledged source worksheets only in `other_additions` and
     `other_subtractions`, with `other_adjustments_confirmed: true`, including
     a worked zero when the other-adjustment screen is yes. A subtraction also
     needs its worksheet, recorded as `input.ca_other_subtractions` in Step 12.65. Retain the separate
     existing HSA components. Never migrate an old aggregate total by guessing
     its components. Remove obsolete `ca_us_obligation_income` and
     `ca_nonca_muni_interest` acknowledgements after re-reading their sources;
     acknowledgements cannot waive missing investment facts. The federal refund
     worksheet remains manual (`ca_state_refund`); its CA subtraction is computed.
3. CA AGI = Federal AGI + additions - subtractions
4. CA deduction — run `compute_ca_itemized()` whenever `compute_schedule_a`
   ran (SOURCE figures, not the federal total — CA has no SALT cap but
   disallows income/sales taxes, keeps the $1M mortgage limit, caps cash
   gifts at 50% of AGI, still allows misc 2%-floor expenses, and phases out
   itemized deductions above the R&TC §17077 FEDERAL-AGI threshold from
   `state.itemized_phaseout` — keyed `single`/`mfj`/`hoh`: map MFS→single
   (FTB publishes Single/MFS as one tier) and QSS→mfj; unfetched REFUSES
   when the return has deductions subject to the phase-out, so fetch it). All AGI-anchored floors use
   FEDERAL AGI (the function handles this — pass both AGIs). Pass
   `mfs_spouse_itemizes` AND `married_filing_separately` for MFS/RDP-
   separate — BOTH, or the call is refused, and `mfs_spouse_itemizes` must
   be the ANSWER rather than omitted: unknown is not "no". FTB states the
   rule as separate spouses "either both itemize your deductions (even if
   the itemized deductions of one spouse/RDP are less than the standard
   deduction) or both take the standard deduction", so the spouse's choice
   decides this return in BOTH directions and the itemized-vs-standard
   comparison never runs. This is not a CA-only rule — R&TC §17073.5
   incorporates §63(c)(6), which zeroes the standard deduction of BOTH
   spouses once either itemizes; FTB simply states the consequence as an
   instruction to the couple. **Exception:** a spouse who is CONSIDERED
   UNMARRIED and files as head of household is not an MFS filer, so the
   coupling does not bind and this filer may itemize — pass
   `mfs_spouse_is_a_separate_filer`, which the engine REFUSES to default
   wherever the two answers differ. `mfs_spouse_itemizes` here means the
   spouse's CALIFORNIA election, which may differ from their federal one. (The CA mortgage limit also halves to $500K.) **`ca_standard_deduction` is REQUIRED and
   keyword-only** — it used to be optional, and omitting it returned
   `use_itemized: None` with no `election_margin`, which reads as "do not
   itemize" to a caller testing it and under-states the deduction for any
   taxpayer whose CA standard deduction is larger. Pass it from the tax_law
   JSON CA section; if it is not there, STOP and re-run `/tax-setup`. The
   function makes the election: **the CA election is independent of the
   federal one** — with CA's small standard deduction, itemizing CA-only
   is the norm for the persona. Write its whole output, with `inputs`, into
   `schedule_ca_itemized`: the last check works it again at the final income
   and compares `ca_deduction` with it. Casualty and gambling losses are not
   in the function: work them by hand, put the sum in `other_by_hand`, and add
   it to `ca_deduction` only. A California-only itemizer with gifts still keeps
   `schedule_a.inputs` and the `schedule_a.charitable_substantiation`
   inventory that `income-and-agi.md` describes; the final package holds
   until `input.charitable_substantiation` is reviewed.
   **Charitable vintages:** pass the separate CA opening ledger and reviewed
   CA worksheet as `charitable_prior_ledger` / `charitable_worksheet`.
   Persist `charitable_ledger` AND `charitable_inputs` in
   `schedule_ca_itemized`, including when CA takes the standard deduction.
   Follow `docs/contributing/charitable-carryovers.md`; federal vintage usage
   is never a substitute for CA usage. Other-state charitable worksheets
   remain manual and are not declared conforming by this ledger.
5. CA taxable income = CA AGI - CA deduction. **Line 18 is
   `use_itemized` — NEVER `max(itemized_total, ca_standard_deduction)`.**
   `compute_ca_itemized` returns no `deduction` key, so the caller picks, and
   "larger of" is wrong in both directions for a separate filer: it takes the
   itemized total where the coupling bars it (over-stating), and the standard
   deduction where the coupling forces itemizing (the election FTB forbids).
   Use `itemized_total if use_itemized else ca_standard_deduction`.
6. `compute_ca_540` derives line 31 from the published Tax Table at or below
   `state.tax_table.max_taxable_income`, and the fetched rate schedule above
   that ceiling. Fetch a missing row; never substitute bracket math or an
   inferred midpoint for a published table amount.
7. CA exemption credits — run `compute_ca_exemption_credit()` for Form 540
   line 32, including the AGI Limitation Worksheet. Pass **federal AGI**
   (Form 540 line 13), `filing_status`, the eligible box counts from lines
   7-9 as `personal_blind_senior_count` and line 10 as `dependent_count`,
   `state.personal_exemption.amount`, `state.dependent_exemption.amount`,
   and the REQUIRED `state.exemption_phaseout` block from the tax-law cache.
   Build the senior part of the count from `flags.age_65_plus_primary` and,
   on a joint return only, `flags.age_65_plus_spouse`; add the eligible
   personal and blind counts under the filing year's Form 540 instructions.
   Confirm eligibility (including whether another filer can claim either
   spouse as a dependent) and any unanswered age/blindness facts before
   counting; never assume an unanswered count is zero. Do not count a senior
   or blind exemption for a person another filer can claim as a dependent.
   The function applies the fetched per-status threshold and ceiling steps,
   flooring the two credit groups independently. Use `exemption_credit` as
   line 32's credit in step 8 and `ca_exemption_credits.total`. Store
   `personal_blind_senior_credit` in `ca_exemption_credits.personal.total`
   and `dependent_credit` in `ca_exemption_credits.dependent.total`; keep
   each group's eligible count and fetched unit amount, and record the
   `phaseout_steps` / `reduction_per_head` workpaper in `answers.md` so the
   reduced totals are explained. Unfetched inputs HARD-ERROR even below the
   threshold: re-fetch via `/tax-setup`, never keep the full credit as a
   fallback. Run this worksheet above the Schedule P screening ceiling too;
   the planner's separate AMT screen is not a limit on this function.
8. CA tax after credits — **floored at zero**. The exemption credit is
   NON-refundable, so `max(0, tax_from_table - credits)`: a return with no CA
   tax still earns 2 x $150 for two filers, and subtracting it without the
   floor produces a negative tax that becomes an invented refund downstream.
   Over-stating a refund is the direction AGENTS.md §4 calls a hard error.
   **Child care (`line_40`, FTB 3506) and the renter's credit (`line_46`)** are
   worked by hand when `has_dependent_care` or `ca_paid_rent` is true, and no
   gate notices one left out. Take the year's tables from `answers.md` and the
   decimals for the computed federal AGI. If they are not there, read the FTB
   pages that `/tax-setup` names, or ask: never leave a silent 0. Care that the job's
   money paid earns no credit: FTB 3506 line 33 takes the smallest of its two lines
   above and federal Form 2441 line 31. Write in each
   line only what is used, because the builder refuses more: `line_40` up to
   line 35 less Schedule P's tentative minimum tax, then `line_46` up to the
   tax left after line 40, the other Section A credits and the AMT credit. The
   PTET credit comes after both: it carries over, and these two do not.
9. Mental health surcharge (1% on income > $1M)
9.5. **CA Schedule P (540) AMT** — run `compute_ca_schedule_p()` on EVERY CA
    return, including one without an ISO exercise. The CA analogue
    of Form 6251: pass `ca_taxable_income` (Form 540 line 19), `ca_regular_tax`
    (Form 540 line 31 — step 6's tax before credits), the CA
    `filing_status`, and `exemption` / `phaseout_start` from **`state.amt`**
    keyed by status (map MFS→`mfs`, QSS→`mfj`) — unfetched HARD-ERRORS (never a
    guessed exemption). Pass `iso_bargain_element` (same CA-conforming spread as
    federal — CA conforms to the ISO adjustment; the final check stops when
    `california_540.schedule_p.iso_bargain_element` differs from the federal
    figure or the Form 3921 records. A California qualified stock option can
    explain it: record California's amount less the federal one in
    `schedule_p.iso_california_difference`, with the reason in `answers.md`) and any other CA Schedule P
    preference/adjustment items via `ca_preference_adjustments`. Pass `tmt_rate=state.amt.tmt_rate` and
    `phaseout_rate=state.amt.phaseout_rate`, fetched for the covered year. **`ca_amt` is ADDED to
    the CA tax** (write the `schedule_p` block: ca_amti / ca_exemption_allowed /
    ca_tmt / ca_amt / iso_bargain_element / carryforward_to_next_year). The
    `schedule_p_carryforward` is the deferral-attributable (ISO) CA AMT credit —
    write it to `california_540.schedule_p.iso_credit_generated`. For a return
    with no opening AMT credit it also becomes `carryforward_to_next_year`, so
    /tax-rollover carries it to `prior_year.ca_amt_credit_carryforward` (a
    SEPARATE carryforward from the federal Form 8801).
    **Opening CA AMT credit and owner PTET credit:** reconcile
    `prior_year.ca_amt_credit_carryforward` to the prior return's qualified
    balance (FTB3510 line32), including the exclusion refigure for an external
    prior return; confirm `ca_credits.amt_opening_confirmed` and record
    **[ca_amt_credit_worksheet]** in `answers.md`. Do not enter the allowable
    credit. The checked builder computes FTB3510 PartII and replaces
    `ftb3510_credit_available` / `ftb3510_credit_allowable`, then writes the
    aggregate unused opening credit plus new ISO credit for rollover.
    An unclaimed allowable credit requires an amended return, not more carry.
    For PTET, retain each K-1's full owner credit allocated to this return, before
    the tax limit, in the ledger's
    `ca_ptet_credit` key box and `ca_credits.ptet_current` rows
    (`credit_id`, ledger `source_id`, `amount`). Retain whole-source amounts and the separate-spouse allocation worksheet
    in the summary. These are allocated credit dollars; do not multiply them by an entity tax rate again. Reconcile
    `prior_year.ca_ptet_credit_carryovers` by `credit_id`, `origin_year`, `amount`.
    Confirm eligibility/election/payment and spouse allocation in
    `ptet_eligibility_confirmed` and **[ca_ptet_owner_credits]**. Set
    `ptet_owner_type: "direct_individual"`; a disregarded SMLLC needs a separately
    reviewed tax-difference limit and refuses this path. Fetch
    `state.ptet_credit.carryforward_years` and `.first_tax_year`. List `ca_credits.other_credits` as
    `{code, amount}` already allowed by their own worksheets, including an
    explicit empty list. Lines40/46 retain their separate allowed worksheets.
    The builder computes code188 after A1/other A2 using exemptions and TMT,
    then code242 after B3 OSTC using the remaining regular tax, including tax
    below TMT. Neither credit uses Box C. It derives lines43–45, FTB3804-CR,
    vintage expiry/carryforward and settlement before FTB5805. Never put
    either credit in payments. Check the generated credit disclosure and
    preserve the full workpapers; the tie-out independently recomputes them.
    Other special-credit eligibility, business-credit limits and Section C
    solar offsets remain named manual/unsupported worksheets.
    **General Schedule P input worksheets remain manual:** an ISO-only call does not price
    all Part I adjustments. Read the covered-year form, including standard
    deduction (line 1), medical (2), property taxes (3), non-acquisition-debt
    interest (4), miscellaneous deductions (5), property-tax refunds (6), and
    the itemized phase-out reversal (18 on TY2025). These are return figures,
    not additional interview answers. Prepare the general worksheet when
    required, including on a non-ISO return; never infer zero AMT from a no to
    Boxes A/B or from the Box C special-credit screen. The checked Form 540
    builder combines them as the signed `ca_preference_adjustments` net and
    adds the elected standard deduction automatically. Exclude both the
    standard deduction and ISO spread from that net to avoid doubling them.
    Include lines 16, 17, 18 and 20 with their proper directions, too.
    Record the net and `ca_preference_adjustments_confirmed: true` only after
    working the complete Part I; unknown is not zero. The builder uses the
    unfloored line 17 minus 18 for Schedule P's taxable-income starting point.
10. CA withholding: write W-2 box 17 alone to `ca_withholding_box17`,
    1099/W-2G California income tax withheld to `ca_withholding_1099`, and
    Forms 592-B/593 recipient withholding to `ca_withholding_592b_593`.
    Form 540 line 71 is the first two totals; line 73 is the third.
    Tie each to its own ledger category. Include all three exactly once in
    payments and the refund/balance calculation; none reduces tax itself.
    (`ca_total_tax` is Form 540 line 64: line 48, which is the CA tax after
    exemption credits plus line 34's distribution taxes less the separately
    worked allowable nonrefundable credits, floored at zero; plus `ca_amt`
    from step 9.5 (line 61), the mental-health surcharge (62) and line 63's
    other taxes. The step 13 builder derives it.)
    **Line72 payments:** resolve **[ca_state_payments]** from source confirmations,
    including a confirmed none. Use the existing `estimated_payments.state`
    list and the record contract in `docs/contributing/state-module-ca.md`:
    `payment_id`, state, credited tax year, actual date (or explicit null),
    kind, claimable amount and account owner. Verify allocations and reconcile
    MyFTB/receipts/K-1s. Before asking for `estimated_payments.ca_verified`, run
    `sh agents/lib/run.sh -m agents.lib.return_builder --review-ca-payments`.
    Present the credited tax year, CA payment count and total claimed, with
    the new payments and opening applied credit separately. Record these
    figures under **[ca_state_payments]** in `answers.md`. For each
    `matching_record_groups` entry (zero-based list positions), record a
    question and its source-confirmed resolution in `answers.md`: do rows
    sharing state, credited year, kind, person, date and amount represent
    distinct payments? Matching rows do not refuse the build or authorize
    deleting either payment. Set `estimated_payments.ca_verified` only after
    reconciling the displayed claim with the account and resolving questions.
    Keep `prior_year.ca_estimated_payments_applied` outside that list. The builder
    derives line72 and the payment workpaper, excludes other states/years with
    a disclosure, and refuses unverified or contradictory inputs. Never type a
    second line72 total. Unknown timing receives a disclosure and cannot support
    a positive priced penalty.
    **Line113 penalty:** resolve **[ca_penalty_method]** and fill `profile.ca_5805`.
    The checked builder prices the reviewed TY2025 regular method, with fetched
    CA installment weights and independently fetched half-year rates. Confirm
    `regular_method_confirmed` only after screening annualized income, farmers/
    fishermen, waivers, disaster/special deadlines, fiscal years and estate/trust
    methods. Work a selected special method externally (`method: manual`, named
    FTB5805/5805F, confirmed worksheet and finite `manual_penalty`), or explicitly
    elect `ftb_bill` only after confirming no PartI attachment requirement.
    Never default a missing method to zero.
    For regular pricing, confirm `current_tax_components_confirmed`, the actual
    `section_453a_interest` in line63 and `accumulation_distribution_tax` in
    line34; `ca_lump_sum_tax` supplies the remaining line34 tax. The builder
    excludes both distribution taxes, includes lines48/61/62 and only that
    interest, and uses withholding lines71+73. Review `prior_return` (preceding
    `tax_year`, `filing_status`, `filed`, `full_year`, PartII `tax`, CA `agi`, `withholding`,
    `confirmed`), rather than copying aggregate total tax. If no return was filed,
    review the prior-year liability/floor separately from the current-year
    annual-payment prong. An unknown prior floor cannot mean a positive penalty. Unknown prior facts
    block when they can change the penalty; independently proved zero needs no
    invented prior values.
    Choose `withholding_method: deemed` with `actual_withholding: []`, or
    `actual` with source-confirmed withholding dates (`actual_withholding_confirmed`)
    reconciled to lines71+73. Actual withholding
    and `balance_payments` use `{payment_id, date, amount}`; dates must be actual
    and the latter require confirmed CA destination/year/ownership/claimable
    shares (`balance_payments_confirmed`). Return-balance payments affect
    penalty timing only, never line72; IDs cannot duplicate AA70 payments.
    `early_return` is null unless `{filed_date, fully_paid_date, verified: true}`
    establishes filing AND the entire return paid by the fetched effective
    deadline. That exception removes only the fourth installment's penalty.
    Rebuild `california_540.ftb_5805`, line113 and settlement together; the
    standalone tie-out independently checks the workpaper and final balance.
    **Line98 election:** resolve **[ca_overpayment_election]**, record the explicit
    amount in `line_98` and the matching `ca_applies_overpayment_forward` flag,
    including zero. Explain that the election is binding before filing. The
    builder enforces the line97 limit, reduces the cash refund and rollover
    carries the elected amount only to the immediately following CA tax year.
11. Historical excess SDI/VPDI: run `compute_excess_sdi()`
    for EVERY person with any CA-wage W-2 — no trigger condition (cheap pure
    function, zeros when nothing is wrong; conditional triggers miss
    below-cap wage-relative employer errors, and TY2024+ has no cap to
    exceed at all yet still surfaces recover-from-employer amounts). One
    call PER PERSON with the per-employer
    W-2 Box 14 SDI amounts, **the matching per-employer CA-wages-subject-to-SDI
    list** (same wage-eligibility rule as the federal credit),
    `state.sdi_rate` / `state.sdi_wage_limit` from
    tax_law JSON, **and the tax year** — the year disambiguates a null wage
    limit: for TY2024+ (SB 951 removed the ceiling) null correctly yields
    "not applicable"; for pre-2024 years null HARD-ERRORS (the cap existed —
    fetch it; treating it as no-ceiling would silently drop a refundable
    credit). A nonzero `employer_error_amount` means that portion is
    recovered from the employer (EDD DE 1964), not the return; only
    a historical `excess_credit` may be claimed on its reviewed year's form.
    Write it to `ca_excess_sdi_credit` for the workpaper only. **TY2025 line 74
    is the refundable Motion Picture credit, never excess SDI.**
12. CA refund/owed. Claim each separately worked CA credit once in the proper
    place: nonrefundable credits reduce regular tax under their Schedule P
    limitations, while CalEITC / young-child / foster-youth credits on lines
    75-77 add to payments. Use FTB 3514 for each of these credits, including
    the zero-earned-income route for the Young Child Tax Credit when applicable.
    In Step 12.65 record `input.ca_family_credits` with the reviewed worksheet
    when the covered-year screen leaves the credits possible. Never copy a
    federal credit onto a California line.
13. **Checked Form 540 build:** record the elected deduction in `ca_deduction`
    and `ca_deduction_method` (`standard`, `itemized`, or `dependent_worksheet`),
    the Schedule CA totals, confirmed exemption eligibility in the profile,
    and separately worked amounts in the `line_<number>` component fields.
    All `CA_540_COMPONENT_LINES` must be present, including worked zeros;
    the builder overwrites lines 71, 72 and 73 from the ledger and the
    payment records, so never type a total there.
    Record the Schedule G-1 portion of line 34 separately as `ca_lump_sum_tax`
    for the FTB5805 tax base; record FTB5870A tax separately as accumulation tax.
    Existing capability gates still govern uncomputed credits/taxes/payments.
    Run `sh agents/lib/run.sh -m agents.lib.return_builder`; the CA withholding
    lines come from the ledger and the builder writes the entire arithmetic,
    Schedule P, FTB5805 workpaper, line113 and final settlement. Run Step 12.6's `--check` after every
    final edit. A federal out-of-scope waiver does not waive the CA check.
    An unreviewed form year refuses; fetching rates alone never reviews a form.

**No-income-tax states (`tax_law state.type == "none"` — FL):**
1. Do NOT compute a state return and do NOT leave the section empty.
   Populate `florida_state` from the template: `state_return_required:
   false` + the affirmative `no_income_tax_statement`. **The template ships
   `no_income_tax_statement: null` on purpose** (Codex round-11 P2) — WRITE
   the real sentence yourself here, verbatim: "Florida imposes no personal
   income tax (Fla. Const. Art. VII, §5). No Florida individual income-TAX
   return exists or is required (Florida property and use-tax filings may
   still apply — see the use-tax note and property-tax items in this
   section for the specific forms). Wages, capital gains, retirement
   income, and interest/dividends are not state-taxed." **The parenthetical
   is deliberately form-NEUTRAL (Codex round-23 P2):** the correct use-tax
   form depends on the dealer-registration answer collected in item 3
   below (DR-15 for registered dealers, DR-15MO otherwise), which has not
   been asked yet when this statement is written — naming DR-15MO here
   unconditionally would contradict the tailored `use_tax_note` in the
   same PDF for a registered dealer. Do NOT skip this
   because the template "already has similar text" — a null field here is
   the ONLY evidence `/tax-review` (step 3.7) and `/tax-diff`'s
   year-over-year report have that this section was genuinely computed for
   this taxpayer, as opposed to an un-pruned template scaffold sitting
   untouched in a non-FL taxpayer's result.json; leaving it null when this
   branch runs would make the affirmative statement invisible and let a
   dropped computation pass as complete. A blank section reads as "not
   done"; the written statement reads as "done — and the answer is zero by
   law." **`type: "none"` is not FL-exclusive** — setup can
   legitimately produce it for any state with no individual income tax
   (e.g. TX, TN, WY, AK, NV, SD). For a `type: "none"` state OTHER than FL,
   no `result_template.json` section exists yet for it (only `florida_state`
   is modeled) — do NOT fabricate one and do NOT leave the return silent on
   the point. Instead, record the same affirmative no-income-tax statement
   in `meta.limitations` (and note it in `answers.md`) so the return
   explicitly states "no state income tax return exists or is required for
   {state}" rather than omitting state coverage without explanation.
2. **Schedule A sales-tax input — FL ONLY (`state.code == "FL"`):** the SALT
   line-5a election for a no-income-tax state is general SALES tax, since FL
   levies no income tax to elect. Another state's withholding, estimates or
   prior-year balance still go in `state_local_income_taxes`, and line 5a
   takes the larger of the two.
   **Compute the worksheet income BEFORE selecting TABLE_AMOUNT (round-4
   finding C).** The IRS Optional State Sales Tax Tables are NOT keyed on
   AGI alone — the Schedule A instructions' Optional Sales Tax Tables
   worksheet defines the lookup "income" as AGI PLUS nontaxable receipts
   (nontaxable Social Security/railroad-retirement benefits, tax-exempt
   interest, veterans' benefits, workers' compensation, the nontaxable
   portion of IRA/pension distributions, nontaxable combat pay, public
   assistance, etc.). Using AGI alone UNDERSTATES the lookup income — and
   therefore the deduction — for any taxpayer with these receipts. Compute:
   `worksheet_income = form_1040.line_11_agi + (form_1040.
   line_6a_social_security − form_1040.line_6b_taxable_ss) [nontaxable
   Social Security/RRB benefits] + form_1040.line_2a_tax_exempt_interest
   [tax-exempt interest] + OTHER_NONTAXABLE_RECEIPTS`, where
   `OTHER_NONTAXABLE_RECEIPTS` is an interview catch-all — ask the taxpayer
   whether they received VA disability/veterans' benefits, workers'
   compensation, a nontaxable IRA/pension/annuity distribution (excluding
   rollovers), nontaxable combat pay, or public assistance during the
   year, **and also ask an explicit open-ended question: "Did you receive
   any OTHER nontaxable income or benefits this year not otherwise
   reported on your return?"** (Codex round-17 P2) — these five categories
   are EXAMPLES from the IRS worksheet's own income definition ("plus any
   nontaxable items, such as the following"), not an exhaustive list;
   stopping at only these five would UNDERSTATE `worksheet_income` (and
   therefore the FL table-lookup deduction) for a taxpayer with some other
   nontaxable receipt the worksheet's own wording doesn't name. Sum
   whatever they report. Show the arithmetic (each component and its
   source) in `answers.md` so it's auditable, the same way the
   county-surtax time-weighting above is. Use
   `worksheet_income`, NOT AGI, as {income} in the table lookup below.
   **Method election FIRST (Codex round-19 P2): the optional tables are an
   ALTERNATIVE method, not the only one.** Schedule A line 5a lets the
   taxpayer deduct their ACTUAL state and local general sales taxes when
   they kept receipts substantiating them (the Schedule A instructions
   frame the tables as the fallback: "Instead of using your actual
   expenses, you can use the optional sales tax tables"). Ask: "Did you
   keep receipts or records substantiating the actual general sales taxes
   you paid this year?" If YES: total the general-rate sales tax actually
   paid from those records for PERSONAL purchases ONLY — sales tax on
   items used in a trade or business (a Schedule C filer's supplies,
   equipment, materials) is EXCLUDED from the line-5a personal deduction
   (Codex round-21 P2): it belongs on the business side, already inside
   the Schedule C expense or the asset's depreciable basis, so counting it
   here both inflates line 5a and double-deducts the same tax. Ask a
   Schedule C / business-owner taxpayer to separate personal from
   business-use receipts BEFORE totaling. **Also ask NOW (not only at the
   use-tax disclosure in item 3): "Did you actually PAY Florida use tax
   during {year} on personal out-of-state/online purchases (a DR-15MO or
   DR-15 payment)?"** — compensating use tax PAID at the general rate is
   part of deductible state and local general sales taxes under the
   actual-expense method (Schedule A instructions), so include it in the
   actual total; include ONLY amounts actually paid during the tax year
   (never an accrued-but-unpaid liability) and ONLY on personal-use
   purchases (business-use follows the business-receipts exclusion above).
   Paid use tax is an ACTUAL-METHOD input only — never add it on top of
   the optional-table amount (the table method's only permitted additions
   are the enumerated big-ticket classes; Codex round-24 P2). (An
   actual-receipts total
   already includes the county surtax and any big-ticket purchases — do
   NOT add BIG_TICKET_TAX
   or apply the county-surtax ratio on top of it.) Still compute the table
   result below for comparison, and use the LARGER of the two as the
   line-5a candidate; set `sales_tax_deduction.method` to
   `"actual_receipts"` when actual wins (else `"optional_tables"`), and
   record both figures plus the substantiation answer in `answers.md`.
   Always selecting the table without asking UNDERSTATES line 5a (and can
   flip the standard-vs-itemized election) for a receipts-keeping taxpayer
   whose actual taxes exceed the table amount. If NO receipts: the table
   method below is the only permitted path (set `method` to
   `"optional_tables"`). Look
   up the IRS Optional State Sales Tax Table amount for {worksheet_income,
   exemptions, FL} in the current-year Schedule A instructions (search the web),
   then:
   ```bash
   sh agents/lib/run.sh -c "from agents.lib.tax_computations import compute_sales_tax_deduction; print(compute_sales_tax_deduction(TABLE_AMOUNT, STATE_RATE, COUNTY_SURTAX_RATE, BIG_TICKET_TAX))"
   ```
   (STATE_RATE from the runtime-fetched `state.sales_tax.state_rate`; never
   substitute a remembered or inline Florida rate. COUNTY_SURTAX_RATE from
   `state.sales_tax.county_surtax_rate` — UNLESS
   `answers.md` records a time-weighted local rate because the taxpayer lived
   in more than one FL county this year or the county's surtax rate changed
   mid-year (the `/tax-setup` county follow-up question), in which case use
   THAT recorded weighted rate instead of the single fetched county figure;
   BIG_TICKET_TAX from answers.md — actual sales tax paid on a QUALIFYING
   big-ticket purchase class ONLY: motor vehicles (INCLUDING sales tax
   paid on a LEASED motor vehicle — the Schedule A instructions include
   leased vehicles explicitly, and FL charges sales tax on each lease
   payment; Codex round-24 P2), boats, aircraft, a MOBILE/PREFABRICATED
   home purchase that carried general sales tax, or
   building materials for a home/substantial addition/major renovation, at
   the general sales tax rate, per the Schedule A Optional Sales Tax Tables
   instructions. A CONVENTIONAL existing-home purchase is NOT in the
   class (Codex round-25 P2) — it carries documentary stamp tax, not
   sales tax; doc stamps, intangible tax, and closing taxes NEVER feed
   BIG_TICKET_TAX. Ordinary purchases — furniture, jewelry, electronics,
   appliances, clothing — are already inside TABLE_AMOUNT; do not add their
   sales tax here or the deduction double-counts.) Write the result into
   `florida_state.sales_tax_deduction` (`total` → `total_line_5a_candidate`).
   When the actual-receipts method won the comparison above,
   `total_line_5a_candidate` is the ACTUAL total instead, `method` is
   `"actual_receipts"`, and the `table_amount`/`local_addition`/
   `big_ticket_tax` components record the LOSING table computation as
   comparison evidence — note in `answers.md` that the total intentionally
   does not equal the component sum in that case.
   **ORDERING (Codex round-18 P1): this computation is an INPUT to Step 5,
   which in document order has already run by the time you reach Step 10 —
   Step 5's Schedule A bullet therefore requires running THIS lookup before
   the `compute_schedule_a` call and passing the total as
   `state_local_sales_taxes`, so the income-vs-sales election and the SALT
   cap (`federal.salt_cap`) price it in.** If Schedule A was nonetheless
   already computed WITHOUT this value (or the value changed after — e.g. a
   big-ticket purchase surfaced late in the interview), do NOT just record
   the figure here: re-run `compute_schedule_a` with `state_local_sales_taxes`
   set and recompute EVERY dependent line — the Step 5 election and lines
   12–15, Step 6 tax, Step 6.5 AMT, Step 7 credits, Step 8 other taxes,
   Step 9 payments/refund, and the Step 9.5 §6654 penalty. A stale election
   silently omits line 5a or finalizes the wrong standard-vs-itemized
   choice. **The fetched FL state rate and the FL optional-table lookup are
   FLORIDA-SPECIFIC — do NOT reuse them for any other `type: "none"` state.**
   For a `type: "none"` state OTHER than FL (state.code != "FL" — e.g. TX,
   TN, WY, AK, NV, SD): do NOT run this computation. A TX filer computed
   at FL's 6% table/rate would silently misprice Schedule A line 5a (TX's
   actual state rate is 6.25%, and TX has no `county_surtax_rate` fetched
   at all — v1 models FL's sales-tax election only). Instead, skip the
   automated computation and record in BOTH `meta.limitations` and
   `answers.md` that "Schedule A line 5a general sales-tax deduction should
   be computed manually from the IRS Optional State Sales Tax Tables for
   {state} — the automated computation is FL-specific and does not apply
   here (v1 models FL only)." **AK and TN variants (Codex rounds 23/26):**
   the capability gate's note differs for these two — AK has NO statewide
   sales tax and uses the IRS Optional LOCAL Sales Tax Tables only, while
   post-repeal TN uses BOTH the state table AND the local table (both are
   on the IRS local-table list in the Schedule A instructions worksheet).
   Copy the gate's state-specific wording verbatim; a state-table-only
   note for AK or TN omits the locality amount and understates line 5a.
3. **Use-tax disclosure (`florida_state.use_tax_note`, FL only):** the
   template ships a fixed disclosure naming BOTH forms and the condition
   that selects between them. Confirm with the taxpayer whether they made
   untaxed out-of-state/online purchases this year and tailor or remove
   the note accordingly (e.g. record an actual use-tax liability if they
   identify one, or delete the field if they affirmatively made none) —
   record the answer in `answers.md`. **Also ask: "Are you registered as a
   Florida sales-and-use-tax dealer?"** (Codex round-16 P2, verified
   against floridarevenue.com's consumer use-tax guidance: "Registered
   Florida dealers should not use the Out-of-State Purchase Return
   (DR-15MO) to remit use tax" — they report and pay it on their regular
   Form DR-15 instead) — a Schedule C taxpayer who makes taxable retail
   sales and is registered to collect FL sales tax on those sales is
   typically ALSO registered as a dealer, so `has_self_employment` alone
   is not the right screen; ask directly. If registered, tailor the note
   to name Form DR-15 (NOT DR-15MO); if not registered, name Form DR-15MO
   as before. Naming the wrong form to a registered dealer directs them to
   file the wrong return. **If this question surfaces personal use tax
   that was actually PAID during {year} AND item 2 elected the
   actual-receipts method WITHOUT it** (the item-2 ask was missed or the
   taxpayer remembered late), do NOT just update the note: add the paid
   amount to the actual total, re-run the actual-vs-table comparison, and
   — if the winner or the amount changed — re-run `compute_schedule_a`
   and every dependent line per the Step 10 item 2 recompute fallback
   (Codex round-24 P2).
4. Skip THIS state's own refund/withholding pieces only: there is no
   {state} withholding to reconcile (no income tax to withhold), and a
   1099-G state-refund recovery **originating from {state} itself** can
   never arise (this state never taxed the income it would be refunding).
   **This does NOT extend to a 1099-G from a DIFFERENT, PRIOR income-tax
   state** — a full-year {state} resident who moved from an income-tax
   state (e.g. NY → FL) may still hold a taxable 1099-G for a refund of
   that PRIOR state's tax paid before the move, or from a return filed
   this year for a prior tax year. `flags.has_1099g_state_refund` therefore
   stays LIVE for type-none-state residents (do not suppress the
   `/tax-parse` check just because the CURRENT resident state has no
   income tax) — when set, route it through the normal taxable-state-
   refund worksheet (tax-benefit-rule limited to the lesser of the refund
   or the SALT amount actually itemized in the refund year) to
   **Schedule 1 line 1**, sourced from the issuing state's own prior-year
   return, not from {state}.

**Other states:** Follow state-specific rules from `tax_law_{year}.json`.
For a generic income-tax estimate, require the reviewed `state.modifications`
and `state.local` blocks described in `docs/contributing/tax-law-cache.md`;
fetch missing blocks through `/tax-setup`, never assume federal conformity or
no local obligation. Through `sh agents/lib/run.sh`, import these helpers from
`agents.lib.tax_computations`:

- `state_rules_for_year(tax_law, year, "modifications")` validates the block,
  its covered year and its independent primary source. Collect each rule's
  reviewed worksheet amount, applying the fetched eligibility/caps first;
  record explicit zeroes for inapplicable rules in `answers.md`.
- `compute_state_modifications(federal_agi, amounts, rules, year)` derives
  state AGI and its additions/subtractions workpaper. Use that state AGI for
  the existing state deduction and bracket estimate; retain the workpaper.
- `state_rules_for_year(tax_law, year, "local")`, then
  `state_local_requirements(rules, applicability, year)`, require explicit
  applicability for every jurisdiction. If `manual_forms` is nonempty, STOP
  the generic state calculation and complete the named form through a
  dedicated module or manual preparation. Never subtract combined state/local
  withholding from a liability that omits an applicable local tax.

These are generic workpapers, not a complete state filing module. Retain the
capability gate's bracket-estimate limitation and verify the state's remaining
credits, recapture and form-specific rounding manually. Existing dedicated
return paths above retain their own adjustment and local computations.
**EXCEPTION — NY:** never reaches this branch; see the pointer at the top of
this file.
**EXCEPTION — pre-2021 TN (Hall tax):** do NOT bracket-estimate a TN return
for a tax year before 2021. The Hall income tax applied ONLY to interest
and dividends — a generic bracket estimate over AGI would fabricate tax on
wages/SE/capital gains the Hall regime never imposed (the skill-level twin
of the lib guards: `projection.project_state_tax` and
`loss_harvest._state_marginal_rate` both refuse TN bracket math). Record
the capability gate's Hall-specific not-modeled note (Form INC 250 is
manual) and compute nothing.
