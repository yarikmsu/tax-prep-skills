# tax-compute Steps 1-4 — income and AGI

Form 1040 lines 1-11. Read this when you reach Step 1.

Steps 0.5 (tax law freshness) and 0.7 (capability gate) live in
`../SKILL.md` and must have passed before any of this runs.

## Contents

- [Step 1: Load All Input Data](#step-1-load-all-input-data)
- [Step 1.5: Pre-Computation Confidence Check](#step-15-pre-computation-confidence-check)
- [Step 2: Determine Applicable Forms](#step-2-determine-applicable-forms)
- [Step 3: Compute Income (Form 1040 Lines 1-9)](#step-3-compute-income-form-1040-lines-1-9)
- [Step 4: Compute AGI (Form 1040 Lines 10-11)](#step-4-compute-agi-form-1040-lines-10-11)

---

### Step 1: Load All Input Data

Read these files:
1. `taxpayer_profile.json` — filing status, dependents, flags
2. `tax_law_{year}.json` — brackets, rates, thresholds, limits
   - If missing or `--refresh` flag: re-fetch from the web (see `/tax-setup` step 4)
3. `result.json` — current parsed data
4. `answers.md` — resolved questions
5. All `summaries/*.md` — detailed parsed data

### Step 1.5: Pre-Computation Confidence Check

Before computing, identify assumptions that could change the tax outcome by >$100. **First check `answers.md` "Confirmed Assumptions" and "Resolved Questions" — skip any question already answered there.** Ask the user about remaining unknowns, in batches of at most 5 questions.

**Non-interactive runs:** if this session cannot prompt the user (headless / batch / CI), read the answers from `answers.md` and hard-stop on any missing REQUIRED answer — never guess. A guessed assumption silently produces a wrong return that looks entirely plausible.
 Classify each as:
- **HIGH** (>$500 impact): MUST ask before proceeding
- **MEDIUM** ($100–$500): Ask with "Use default / Skip" option
- **LOW** (<$100): State default assumption, proceed

**Batch 1 — IRA & Retirement** (if `has_ira_contributions` or `has_employer_retirement_plan`):
- Traditional IRA or Roth IRA? (affects deductibility — HIGH)
- Is spouse covered by an employer retirement plan? (changes phaseout range — HIGH)
- Any pre-tax Traditional IRA balance at year-end? (pro-rata trap for backdoor Roth — HIGH)

**Batch 2 — Schedule C** (if `has_self_employment`):
- Is this a new business (started this year)? (startup cost deduction — MEDIUM)
- Home office used regularly and exclusively for business? (MEDIUM)
- Business vehicle miles driven? (MEDIUM)
- Any unreported business expenses not in documents? (HIGH if significant)
- Which spouse owns and participates in each business? Ask about joint ventures. Confirm each signed line 31 from the
  completed business worksheet and its Schedule SE treatment. For a Form 4361
  exemption, review the IRS approval and confirm the activity is covered by it.

**Batch 3 — Credits eligibility:**
- CTC: Confirm each child's age and residency for the full year (HIGH — `child_tax_credit.amount_per_child` from tax_law JSON)
- Dependent care expenses amount? (HIGH if >$0 — verify current credit limits on the web if legislation changed)
- Education credits: Any qualifying tuition/fees paid? (HIGH — AOTC up to $2,500)
- Saver's credit: Does income qualify? (MEDIUM)

**Batch 4 — Carryforwards & prior year:**
- Confirm capital loss carryforward amount from prior year return (HIGH if >$0)
- QBI loss carryforward? (MEDIUM)
- Estimated tax payments: confirm amounts and dates (HIGH — affects refund directly)

**Batch 5 — State-specific** (based on taxpayer's state):
- CA: Confirm HSA employer contribution amount for add-back (HIGH for CA return)
- Any state-specific credits claimed? (Renter's credit, etc.) (MEDIUM)

**Gating rule:** Do NOT proceed past Step 2 if any HIGH-impact questions are unresolved. Log all confirmed answers and defaults to `answers.md` under "Confirmed Assumptions".

### Step 2: Determine Applicable Forms

**State refunds:** whenever a 1099-G refund is present, work the federal
tax-benefit worksheet against the prior year's deduction election and actual
tax benefit. Record the taxable part (including a worked zero) in
`form_1040.taxable_state_refund`, set
`taxable_state_refund_worksheet_confirmed: true`, and include that part exactly
once in Schedule 1 line 1 / `line_8_schedule1_other`. A California return
subtracts that same taxable part on Schedule CA; the gross 1099-G refund is
not its subtraction.

**W-2G winnings:** record **[w2g_sources]** and **[w2g_remaining_income]**
in `answers.md`; follow the parse skill's `references/w2g-intake.md`. Reconcile
all forms, actual ownership, identical wagers and books. Preserve reported
box1 separately from the reviewed casual/business contributions. Loss and
professional business worksheets stay manual; do not net annual casual losses.
When W-2Gs apply, reconfirm signed `schedule_1_other_income.remaining_income`
and set `w2g_excluded_from_remaining: true`: it excludes separately mapped
casual W-2G and MISC income and UI/PFL. Keep other actual winning income absent
from the mapped contributions. Follow the separate Schedule C routing below.
An older confirmed aggregate is ambiguous; never infer its split.
Call `compute_schedule1_other` with both MISC `records` and `w2g_records`, plus
the new exclusion answer. Persist its output and use its total for actual
Form1040 line8 (or as the UI/PFL workpaper's other-income input) before Social
Security and AGI/MAGI worksheets. The builder repeats the derivation and checks
actual line8. Keep its W-2G manual-source disclosure in `meta.limitations`.

**Form 1099-Q:** run the student QTP coordination in step 1 under
[Education credits](tax-and-credits.md) before this income step. Publish the
student worksheets in `form_8863.students`. For taxable earnings whose
recipient files here, confirm that `schedule_1_other_income.remaining_income`
excludes those earnings and set `qtp_earnings_excluded_from_remaining: true`.
Run `agents.lib.tie_out.derive_schedule1_other_workpaper(ledger, result, profile)`
to reconcile the 1099-Qs and include their taxable earnings in Schedule 1
line 8z. Use the workpaper total before taxable Social Security and AGI.

**Form 1099-MISC:** record **[misc_income_sources]** and
**[schedule1_remaining_income]** in `answers.md`. Follow the parse skill's
`references/misc-income.md`. For nonbusiness MISC income, set
`schedule_1_other_income.remaining_income` to signed Schedule1 income EXCLUDING
tracked MISC, separately mapped casual W-2G and UI/family benefits. Confirm it
explicitly, including zero. Include taxable refunds and other applicable sources.
When Schedule C applies, exclude its net from this remainder and confirm the
exclusion as described below.
Call `compute_schedule1_other` using the covered year and source records before
Social Security or AGI/MAGI-dependent worksheets. Persist its output; without a
benefits workpaper, its total supplies actual Form1040 line8 programmatically.
With UI/PFL, its total supplies the government-benefits `other_income` argument;
copy that derived amount into the non-benefit answer instead of summing it again.
The builder repeats and checks both workpapers and actual line8 before any scope
waiver. Never put MISC withholding or a box-7 threshold
in business receipts. Refresh affected worksheets after an income change.

**Schedule C and Schedule SE:** record every reviewed Schedule C in
`schedule_c.activities` with `activity_id` (a unique local worksheet reference),
`person` (`primary` or `spouse`), signed
`line_31_net`, and `se_treatment` (`regular` or `approved_form_4361`). The
latter applies only to a minister's earnings from ministerial services: record
`approval_confirmed: true` after reviewing the IRS approval and
`ministerial_services: true` for that activity, and the interview must have set
`has_form_4361_exemption`.

For each activity supply `expense_review` with `reviewed: true`, the sole owner
in `participants`, and `qualified_joint_venture: false` only after confirming
both. Stop for joint ventures or shared activities. Record reviewed `returns`,
`cost_of_goods` and `other_income` including explicit zeros. Match the
activity id to the ledger's `business_activity_id`. With several trades,
record `business`, `naics_code`, `accounting_method`, `ein` and
`started_this_year` on each activity: each prints its own Schedule C.

- List `expenses` even when empty. Each row needs `doc_id`, `sha256`,
  `reference` to the cost in that source, `reviewed: true`, `paid`,
  `business_use` (fraction), `allowed` and `category`. Review limits using
  the covered-year instructions before recording the allowable share.
  Categories are advertising, vehicle, commissions, contract_labor, depletion,
  benefits, insurance, mortgage_interest, other_interest, professional,
  office, pension, equipment_rent, property_rent, repairs, supplies, taxes,
  travel, meals, utilities, wages and other. Exclude proprietor benefits and
  contributions deducted separately on Schedule 1.
- Provide separate `depreciation` and `home_office` objects or explicit nulls.
  Each needs the same source identifiers, review and allowed amount, with
  `worksheet` equal to the field name. Review the actual form or simplified
  worksheet independently. Keep its costs out of ordinary expenses.
- The builder derives line 28 including depreciation, subtracts home office
  separately on line 30, then sums signed line 31 across activities. Compare
  each owner's results with the reviewed worksheets before filing.
  See the [2025 Schedule C instructions](https://www.irs.gov/pub/irs-prior/i1040sc--2025.pdf)
  for that year. Verify the corresponding forms for other years.

Set `schedule_1_other_income.remaining_income` to the verified signed income
apart from Schedule C and other separately derived Schedule 1 sources. Set
`remaining_income_confirmed: true` and `schedule_c_excluded_from_remaining:
true`, including when the remainder is zero. Reconcile a legacy aggregate
against its source worksheets before reusing it. The builder adds Schedule C
once to Schedule 1 line 3 and Form 1040 line 8. It supplies the resulting
non-benefit income to the government-benefits worksheet when both apply.

Under `schedule_se.inputs`, enter the covered `tax_year` and the confirmed
`by_owner` inputs. Each owner has `ss_wages` from Schedule SE line 8d: the
parsed W-2 boxes 3 and 7 for that person, plus any `rrta_compensation`,
`line_8b_form_4137` and `line_8c_form_8919` amounts, which are recorded beside it.
The builder refuses a line 8d that differs from that sum, and a W-2 recorded as
`joint`. Signed
`other_net_profit` from qualifying non-Schedule-C sources, and `confirmed:
true`. Record zero amounts when they have been checked. Include every spouse
with income or loss that belongs on an individual Schedule SE. The builder
calculates regular Schedule SE and excludes approved Form 4361 income from
that calculation while retaining it in taxable Schedule 1 business income.
Review the covered-year Schedule SE instructions for the regular method and
flag other methods or exemptions before preparing the return.

**Government benefits (1099-G):** record **[government_benefit_sources]** and
**[schedule1_nonbenefit_income]** in `answers.md`. Confirm source year/revision,
UI versus family/medical program identity, actual receipts and applicable
same-year UI repayments/contribution reductions. Never reduce PFL by the old
nonitemizer contribution rule. The parse skill's government-benefits reference
defines `government_benefits` metadata and revision-aware withholding boxes.
When a non-benefit income workpaper applies, use its derived total as the following non-benefit
input; otherwise set `schedule_1_government_benefits.other_income` to the signed total of ALL
OTHER Schedule1 income, including refunds/business/K-1 income/losses, and set
`other_income_confirmed: true`.
Include a deliberate zero. Do not reuse an old
aggregate that may already contain some benefits. Before any Social Security,
AGI or MAGI-dependent worksheet, call `compute_government_benefits` with the
covered year, each record's `key_boxes`/`government_benefits`, the confirmed
non-benefit amount and whether this run selects CA. Persist its output with
`computed_tax_year` and set actual Form1040 line8 from its `total`
programmatically; never type or sum the benefits by hand. If another Schedule1
component changes later, recompute this workpaper and every affected worksheet.
The builder repeats that derivation before AGI and tax and checks the
workpaper on the same validation receipt. No-benefit legacy returns retain
their manual Schedule1 component path. Medical/unknown benefits need separate
source resolution; they are not family benefits by default.

Based on `taxpayer_profile.json` flags:

| Flag | Forms Triggered |
|------|----------------|
| Everyone | Form 1040 |
| interest + dividends > $1,500 | Schedule B |
| has_self_employment | Schedule C, Schedule SE |
| has_capital_gains | Schedule D, Form 8949 |
| has_hsa | Form 8889 |
| has_foreign_tax_paid | Form 1116, unless the §904(j) election under Foreign Tax Credit in Step 7 applies, or the tax is deducted or not claimed |
| has_foreign_accounts | Form 8938 threshold check, FBAR flag |
| dependents with CTC | CTC worksheet (Schedule 8812) |
| has_ira_contributions | Form 8606 / Schedule 1 line 20 |
| has_1099r | Form 1040 lines 4a/4b or 5a/5b |
| Medicare wages > $200K | Form 8959 (Additional Medicare Tax) |
| QBI or REIT dividends | Form 8995 |

### Step 3: Compute Income (Form 1040 Lines 1-9)

**`agents/lib/return_builder.py` writes the lines marked DERIVED below — do not
type one.** Lines 1a, 2a, 2b, 3a and 3b are the parse records' own sums, and
lines 1z and 9 are arithmetic over the rest. What this step is for is the
COMPONENTS: deciding what is taxable, and computing the worksheets that produce
4b, 5b, 6b, 7 and 8. Run the builder after Step 5 (see SKILL.md).

```
Line 1a: DERIVED — total wages from all W-2s (the ledger's `wages` sum)
Line 2a: DERIVED — tax-exempt interest (memo line; NOT in line 9, but the
         taxable-SS worksheet reads it)
Line 2b: DERIVED — total taxable interest (all 1099-INTs + foreign interest)
Line 3a: DERIVED — qualified dividends (sum of 1099-DIV Box 1b)
Line 3b: DERIVED — ordinary dividends (sum of 1099-DIV Box 1a)
Line 1z: DERIVED — 1a + 1h
Line 1h: other earned income NOT on a W-2 — yours
Line 4a/4b: IRA distributions (if applicable)
Line 5a/5b: Pensions (1099-R; Code G rollover = 5a only, 5b = $0)
Line 6a: DERIVED — SSA-1099 box 5 total (the ledger's `ss_benefits` sum)
Line 6b: taxable amount from compute_taxable_ss below — yours
Line 7: Capital gain/loss from Schedule D line 16
Line 8: Schedule 1 income; DERIVED from the active income and benefit workpapers
Line 9: DERIVED — TOTAL INCOME = 1z + 2b + 3b + 4b + 5b + 6b + 7 + 8
        (6b — the TAXABLE benefit amount — is IN the sum; omitting it
        understates AGI by exactly what the worksheet just computed, which is
        why the sum is no longer done by hand)
```

**Also record `schedule_e_k1_income` (L2):** write the GROSS POSITIVE
partnership / S-corp K-1 distributive income the return reflects to
`form_1040.schedule_e_k1_income` — the PTET-ELIGIBLE pass-through-entity income
ONLY. EXCLUDE Schedule E rental real estate and royalty income (not a
qualifying PTET entity), and do NOT net against other entities' K-1 LOSSES: the
PTET base is per-entity, so a $200K profitable CA K-1 alongside a separate
$100K loss is a real $200K base — record $200K, not the $100K net. Sum the
positive qualifying K-1 shares. `/tax-ptet`'s phantom-income guard compares the
user's supplied `--income` against this figure so a large unrelated line-8 item
can't mask a K-1 that isn't in the return, while a legitimate per-entity claim
isn't blocked by an unrelated Schedule E loss. Leave it 0 when there is no
qualifying K-1 income.

**Taxable Social Security (line 6b):** When any SSA-1099 exists, use
`compute_taxable_ss()` from `agents/lib/tax_computations/` — never hand-run
the worksheet:
- `ss_benefits` = SSA-1099 box 5, both spouses combined on a joint return
- `other_income` = all other 1040 income (lines 1z, 2b, 3b, 4b, 5b, 7, 8)
- `tax_exempt_interest` = line 2a — REQUIRED input: munis raise provisional
  income even though untaxed (the classic surprise)
- `adjustments` = Schedule 1 above-the-line adjustments
- `excluded_income_addbacks` = Pub 915 line-5-region add-backs that re-enter
  provisional income: Form 2555 FEIE/housing exclusions, excluded adoption
  benefits (8839), **Form 8815 excluded savings-bond interest** (the worksheet
  uses PRE-exclusion Schedule B line 2, not the post-exclusion 1040 line 2b —
  pass the excluded portion here), excluded territory income — REQUIRED for
  `lives_abroad` taxpayers, Form 8815 filers and an acknowledged
  `territory_resident`; omitting them understates line 6b
- `filing_status` is REQUIRED (no default) and MFS filers MUST pass
  `lived_apart_from_spouse_all_year` (hard error otherwise) — it selects
  between the Single-style worksheet and the $0-base 85% path.
- **ORDERING:** compute the Schedule 1 above-the-line adjustments (Step 4's
  line 10 inputs — ½ SE tax, deductible IRA/HSA, student-loan interest, etc.)
  BEFORE this worksheet and pass them as `adjustments` — leaving the default 0
  because "Step 4 comes later" overstates provisional income and line 6b. If a
  deduction itself depends on MAGI-including-6b (the deductible-IRA phase-out),
  use the Pub 590-A Appendix B combined worksheet rather than iterating by hand.
- **Lump-sum check:** if any SSA-1099/RRB-1099 shows amounts paid **for an
  earlier year**, pass them as `lump_sum_prior_year_benefits` and surface the
  returned `warning`: the Pub 915 lump-sum election (Worksheets 2-4, line 6c)
  can only LOWER taxable benefits and is NOT modeled — the computed line 6b is
  an upper bound the user should verify in tax software before filing.

Persist every actual argument above (including explicit zero amounts and the
lived-apart flag, null for a non-MFS filer) in
`social_security_worksheet.inputs`, with the covered `tax_year`. Set
`regular_worksheet_confirmed: true` only after confirming that the regular
worksheet applies without a lump-sum election or combined IRA/MAGI-dependent
adjustment feedback. Otherwise leave it false and record the reviewed method in
`answers.md`. Planning tools need this evidence to reprice line 6b; they refuse
legacy benefits without it. See `docs/contributing/social-security-planning.md`.

**Capital loss carryforward (Schedule D):** the PRIOR year's carryforward
enters this return BY CHARACTER — `prior_year.capital_loss_carryforward_short_term`
on Schedule D line 6 (record it in `schedule_d.part_i_short_term.line_6_prior_year_carryover`,
inside line 7's net) and `prior_year.capital_loss_carryforward_long_term` on
line 14 (`schedule_d.part_ii_long_term.line_14_prior_year_carryover`, inside
line 15's net). The profile fields are POSITIVE magnitudes; lines 6 and 14 take
the carryover as a NEGATIVE number, so each enters its net as a subtraction;
the builder refuses a line that differs from its profile field.
Inside the same nets, record an amount from another form (4684, 4797, 6252,
6781, 8824) on `line_4_other_forms` or `line_11_1099b`, and a K-1's on
`line_5_k1` or `line_12_not_reported`, or the builder cannot tell it from a
dropped sale or carryover.
On EVERY return record both nets, `line_7_net_short_term` and `line_15_net_long_term`,
0 for a term with no sales and no carryover: the template ships them null, the
builder refuses a gain or a loss with one missing, and null means not yet
answered. If only the LEGACY combined `prior_year.capital_loss_carryforward`
is non-zero and both split fields are zero, **STOP**: ask the user for the split
from the prior return's Capital Loss Carryover Worksheet (lines 8 and 13), record
it in answers.md as `- **[capital_loss_carryforward_split]** the answer` so the
next run's required-answer check reads it, write the split fields, and never divide a combined
figure by guess — short-term loss offsets ordinary income first, so a wrong split
changes the tax. For a net loss, enter the signed deduction from the covered
year's Schedule D line 21 on Form 1040 line 7. The builder verifies the
filing-status limit and writes `schedule_d.line_16_combined` (in every
year), `schedule_d.line_21_loss` and `schedule_d.loss_carryforward_to_next_year`. The Capital Loss Carryover
Worksheet uses taxable income before the line 15 floor, plus the senior
deduction inside line 13b: it is a section 151 deduction, which IRC
§1212(b)(2)(B) adds back, so the builder reads `schedule_1a.senior.allowed`
and refuses a positive line 13b that the four `schedule_1a` parts do not add
up to. Run the builder
again after changing income or deductions so both carryovers reconcile.
Where the builder refuses the return as out of scope, it writes none of the
three fields. Fill them by hand: `schedule_d.line_16_combined` with line 7 plus
line 15, in a gain year too; `schedule_d.line_21_loss` with the signed limited
loss on Form 1040 line 7, null for a gain; and
`schedule_d.loss_carryforward_to_next_year` from that worksheet's lines 8 and
13. `/tax-rollover` carries the block into next year. A block of zeros says that
nothing carries forward, and a zero line 16 beside a filled block reads as a
contradiction.

**Reconcile broker lots.** For each ledger `broker_sales` entry repeat
`broker_account`, `sale_id`, `box`, `proceeds`, `cost`, signed `adjustment`
(zero included) and `gain` on its filing row. Put direct covered sales
without adjustments in the `sales` array on Schedule D line 1a or 8a.
All others go in the corresponding Form 8949 part. Total A/D Form 8949
sales separately in `line_1b_1099b_box_a` or `line_8b_1099b_box_d`,
B/E on lines 2/9. Foot every column and each term's net.
For A/D use reported cost and put reported minus corrected basis in the
adjustment. For B/E use substantiated cost directly. Use code B when
correcting a printed basis. Add the disallowed wash loss to the adjustment
and append W to the code. For employer stock include `employer_stock: true`
and the positive `employer_basis_increase` on the Form 8949 lot before
netting any wash adjustment. Each reviewed `other_adjustments` entry on the
ledger lot adds its amount and its code; print the codes in alphabetical order, such as
`BQW`. A subtotal entry is one row like any other. Lot rows keep their cents;
a Schedule D line or net may show the whole dollar it rounds to.
See [TY2025 Form 8949](https://www.irs.gov/pub/irs-prior/i8949--2025.pdf)
and [Schedule D](https://www.irs.gov/pub/irs-prior/i1040sd--2025.pdf).

**Employer-stock basis adjustment — Form 8949 code B (J1):** Brokers report the
1099-B cost basis for RSU/ESPP/NQSO shares EXCLUDING the compensation already in
W-2 box 1 (for RSUs, typically $0 basis). Reporting that basis verbatim
DOUBLE-TAXES the W-2 income. Each `schedule_d` box detail row carries a signed
`adjustment` (Form 8949 column (g), code B in column (f)). **gain = proceeds −
cost + adjustment.** The box decides where the correction goes:
- **Box A/D** (the broker reported the basis to the IRS): leave `cost` at the
  BROKER-reported figure (column (e), so /tax-verify and software transfer
  match the 1099-B) and put the correction in `adjustment`, NEGATIVE (raises
  basis, reduces gain).
- **Box B/E** (it did not): enter the corrected basis as `cost`, with an
  `adjustment` of 0.

Either way the lot carries the increase in `employer_basis_increase`. Set the
row's `adjustment_code` to **"B"** AND set **`employer_stock` to true** — the
tie-out scopes the employer-stock reconciliation on the `employer_stock`
provenance marker, NOT the code (Form 8949 code B is also used for ordinary
non-employer 1099-B basis corrections, so the boolean is what keeps an
unrelated code-B correction on another lot from corrupting the total).

- **Report the adjusted lot on Form 8949.** A covered Box A/D transaction that
  carries ANY adjustment loses the direct-to-Schedule-D shortcut (that shortcut
  is only for adjustment-free Box A/D lots) — it MUST appear on Form 8949 (or an
  allowed substitute statement). Populate the `form_8949.part_i_short_term` /
  `part_ii_long_term` arrays for the lot IN ADDITION to the `schedule_d` box
  row, so the filing package and /tax-verify carry the required 8949 entry.
- **Apply ONLY from a documented source** — the broker supplemental
  ("adjusted cost basis") statement, Form 3922/3921, or a vest confirmation
  carrying the per-share compensation. **NEVER infer an adjustment** — an
  invented adjustment understates tax (the unsafe direction). No source
  document → NO adjustment → set a loud `possible_double_taxation` warning on
  the row instead (overstates tax but is visible; the /tax-review $0-basis
  check escalates it). Record each applied adjustment in answers.md: source
  doc, per-lot math, no aggregate invention.
- **Character/term and box classification are UNCHANGED by the adjustment** —
  an RSU lot's holding period still runs from the vest date, and the adjustment
  never moves a lot between 8949 boxes (foreign brokers stay Box B/E).
- **Sanity bounds:** the total adjustment for a grant type must NOT exceed the
  W-2-included equity compensation the user attests (ask once; if unknown,
  warn rather than block). Per lot, an adjustment that would drive corrected
  basis below $0 (adjustment magnitude > proceeds on a $0-basis lot is fine,
  but corrected basis can't go negative) is arithmetically impossible → hard
  error, re-examine the source figures.
- The tie-out (`employer_stock_basis_adjustment` category) sums the lots'
  `employer_basis_increase` and FAILS the hard gate if a ledgered supplemental
  statement's correction never landed here — so a dropped adjustment cannot
  pass review.

**Pay above the 401(k) limit of a person:** two employers do not see each other. Add the pre-tax and Roth pay put
into 401(k) and 403(b) plans (W-2 box 12 D, E, AA, BB; F and S for a SEP or SIMPLE plan) over all jobs of one person. What is above
`federal.retirement_401k.elective_deferral`, with the catch-up of their age, goes on **1040 line 1h** and in
`form_1040.deferrals_above_limit_on_line_1h`, also when a plan pays it back by April 15. Tell the person to ask one plan to pay it back by then. A part that is Roth money, or
a 403(b) catch-up of 15 years, goes in `form_1040.deferrals_above_limit_not_on_line_1h` and not on line 1h. The tie-out
accepts there no more than the W-2 records show as `w2_roth_deferrals` (AA, BB) and `w2_403b_deferrals` (E).

**ESPP §423 disposition split (J2):** For ESPP sales, use
`compute_espp_disposition()` from `agents/lib/tax_computations/` with the Form
3922 boxes (3 = grant FMV/sh, 4 = purchase FMV/sh, 5 = price paid/sh, 8 =
shares) + the sale proceeds and the grant/purchase/sale dates. It returns the
`ordinary_income` component, the corrected `capital_basis`, the
`capital_gain`, and the `term`:
- **The ordinary component must land in income exactly once — for BOTH
  disposition types.** The flow raises the capital basis by the ordinary amount
  (removing it from the capital gain), so if it isn't also added to wages it
  disappears from taxable income entirely (understates tax — the unsafe
  direction). Route it to **1040 line 1h** (other earned income) UNLESS it is
  documented as already included in W-2 box 1; record the routing/no-double-add
  decision in answers.md.
  - **DISQUALIFYING:** the employer is SUPPOSED to include it in W-2 box 1, but
    a FORMER employer often omits it → line 1h is the default. If box 1 already
    includes it, do NOT double-add — ASK, never assume.
  - **QUALIFYING:** the employer generally does NOT report it (they usually
    don't know you sold) → it almost always needs line 1h. Same
    already-in-W-2 check before adding, but the default is that it is NOT there.
- The corrected `capital_basis` = price paid + ordinary income; when the broker
  reported price-paid-only basis, the code-B `adjustment` for a Box A/D lot is
  (broker basis − corrected basis) — feed it through the code-B flow above so
  the ordinary component isn't taxed twice.

**§988 foreign-currency bond disposition (P3):** For a directly-held
foreign-currency (non-USD) BOND that was sold or redeemed — NOT a fund (a fund
is a PFIC and is BLOCKED by the capability gate, `pfic_taxable_event`) — call
`compute_section_988()` from `agents/lib/tax_computations/` with the
foreign-currency cost/proceeds and the spot rates on the acquisition and
disposition dates (from `foreign_holdings_detail.holdings`). It returns the
Reg. §1.988-2(b) split:
- **`exchange_gain_ordinary` → Schedule 1 (ordinary), regardless of holding
  period** — this is §988(a)(1) exchange gain/loss. **Source it by the
  taxpayer's RESIDENCE (§988(a)(3)): for a US resident it is US-SOURCE, so do
  NOT add it to Form 1116 foreign-source income** (mis-labeling it foreign-source
  inflates the FTC and understates US tax).
- **`market_gain_capital` → Schedule D** (short/long per `capital_term`). Set
  `long_term` from the holding period using the **one-year calendar-anniversary
  rule (§1222): held MORE THAN ONE YEAR, NOT a 365-day count** — a bond bought
  2023-07-01 and sold 2024-07-01 is held exactly one year → SHORT-term (even
  though 366 days elapsed across the leap day).
- **Do NOT net the two** — an exchange gain and a market loss of opposite sign
  land on different lines with different character; reporting the lump total as
  one capital figure misclassifies (and often understates) the ordinary FX
  piece. Write both to the `section_988_fx` result block; the coupon interest is
  translated at each payment-date spot rate to ordinary interest on Schedule B,
  and any §1272 OID accrues annually even while held (the `foreign_bond_oid_
  interest` MANUAL limitation surfaces both).
- If a spot rate is unavailable for either date, the function refuses — surface
  the FX component as MANUAL rather than compute a wrong ordinary amount.

**PFIC §1291 excess-distribution / disposition tax (P4):** When
`has_pfic_taxable_event` is set AND the user has **acknowledged** the
`pfic_taxable_event` block (recording the decision in answers.md) AND the
`foreign_holdings_detail.holdings` carry the §1291 facts, compute the punitive
§1291 tax per fund — NEVER route a PFIC distribution/gain through the
qualified-dividend or LTCG path (that understates):
- **ELECTION GUARD (do this FIRST, per fund):** compute_pfic_1291 is the
  no-election DEFAULT regime. Only route funds with `pfic_election == "none"`
  here. A fund with a timely `qef` (§1295) or `mtm` (§1296) election has a
  DIFFERENT treatment (QEF: pro-rata ordinary-earnings + LTCG inclusion; MTM:
  mark-to-market ordinary) that is NOT modeled — keep such a fund BLOCKED (do not
  run §1291 on it, which would over- or mis-state), and hand-prepare its Form 8621
  Part I/II/III. (For a delisted/sanctioned fund the elections are usually
  unavailable, so `none` is the expected value — but verify per fund, don't
  assume.)
- **AGGREGATE DISTRIBUTIONS PER FUND PER YEAR FIRST:** the §1291(b) 125% test is
  on the fund's TOTAL distributions for the tax year — SUM every distribution from
  that fund in the current year into one `current_distribution` (and each prior
  year's total into `prior_distributions`) BEFORE calling. Running it
  per-distribution would let two sub-threshold payouts each escape while their
  annual total is an excess distribution. One `compute_pfic_excess_distribution` +
  one `compute_pfic_1291` for the year's DISTRIBUTIONS, not per payout.
- **DISPOSITIONS do NOT aggregate — each partial sale is its OWN §1291(a)(2) event.**
  Unlike distributions (aggregated for the 125% test), each recognized GAIN is a
  separate excess distribution with its OWN allocation endpoint (the sale date), so
  the current-year-vs-prior-year split — and therefore the ordinary amount AND the
  deferred-tax/interest add-on — differ per sale. The v1 holding schema carries ONE
  `disposition_date` + `disposition_gain_usd`, so it can represent only ONE sale.
  **If a fund was sold in MULTIPLE partial transactions in the year, do NOT collapse
  them into one synthetic sale (that mis-dates the allocation and understates or
  overstates the tax) — BLOCK the return and hand-prepare Form 8621 with a separate
  §1291 computation per sale.** (v1 limitation; a per-disposition loop is future
  work.)
- **A DISTRIBUTION and a DISPOSITION in the SAME year are SEPARATE §1291 events —
  compute each on its own, then aggregate into the fund entry.** `compute_pfic_1291`
  takes one `amount` and one `event_date`; a distribution and a sale have DIFFERENT
  allocation endpoints (the distribution ends its ratable spread at the
  distribution date, the sale at the sale date), so you canNOT fold them into one
  call and must NOT drop either. **The holding therefore carries BOTH
  `distribution_date` and `disposition_date`** (not a single `event_date`) when
  both occur — pass each to its own call. Run `compute_pfic_1291` once for the
  aggregated excess distribution (`is_disposition=False`, `event_date` =
  `distribution_date`) and once for the disposition gain (`is_disposition=True`,
  `event_date` = `disposition_date`), then SUM their `total_1291_addon` /
  `ordinary_income_current` (and carry the distribution's `nonexcess_ordinary`)
  into the fund's totals and set the fund `complete` = AND of both. The fund's
  `total_1291_addon` still feeds the single TOTAL-TAX line-24 add-on (Step 6c) —
  NOT line 16. **Also record the disposition leg's ordinary allocation in the fund
  entry as `disposition_ordinary_income`** (the sale's `compute_pfic_1291`
  `ordinary_income_current`, always > 0 for a positive gain) — when a fund has BOTH
  a distribution and a sale-at-gain the same year, the tie-out requires this
  disposition-specific field to be present + positive so the sale's §1291 can't be
  silently dropped behind a small nonexcess-distribution result.
- `compute_pfic_excess_distribution(current_distribution, prior_distributions,
  is_first_holding_year, preceding_holding_years)` → the excess distribution
  (current − 125% × prior-base-period average; ZERO in the first holding year);
  the non-excess `ordinary_now` is a normal dividend this year. **You MUST pass
  `preceding_holding_years`** = the number of tax years the fund was held BEFORE
  the current year (from the holding dates), and `prior_distributions` MUST list
  the ANNUAL-TOTAL value for EACH of those base-period years **in CHRONOLOGICAL
  order (oldest→newest)** — **including `0` for any year with no distribution**.
  Only the MOST RECENT three entries form the §1291(b)(2)(A) base (the three tax
  years immediately preceding), so ordering matters: an old large distribution
  followed by recent zero years must NOT inflate the threshold. Omitting the count,
  or supplying only the non-zero years, makes the average denominator wrong (a
  too-high threshold → too little excess → understated tax); when the supplied
  history is short the result returns `complete=False` — keep the block until the
  full zero-inclusive history is in. **`preceding_holding_years` must equal the
  actual holding length (current tax year − acquisition year), NOT a shortened
  count** — the Step 12.7 tie-out re-derives it from `acquisition_date` and FAILS a
  fund whose asserted count is shorter (a short count shrinks the base window and can
  wrongly reclassify a real excess as non-excess). **A multi-year event owes
  prior-year deferred tax:** for a fund held ≥ 1 prior tax year, a DISPOSITION gain
  (entirely excess under §1291(a)(2)) and any EXCESS distribution allocate to the
  prior years, so `total_1291_addon` MUST be > 0 — the tie-out FAILS a multi-year
  gain or reclassified-out-of-line-3b excess that carries a $0 add-on.
- **A disposition at a LOSS does NOT go through §1291** — §1291(a)(2) converts
  only recognized GAIN to an excess distribution. A PFIC sold at a loss is an
  ordinary CAPITAL LOSS on Schedule D/Form 8949 (normal capital-loss rules); do
  NOT call `compute_pfic_1291` with a negative amount (it rejects it). Route the
  loss to Schedule D and record it; no deferred tax / interest arises.
  **You MUST still write a fund entry** to `form_8621_pfic.funds[]` documenting
  the disposition — `{"fund_id": <the holding's fund_id>, "fund": <name>,
  "is_disposition": true, "disposition_result": "loss", "total_1291_addon": 0,
  "ordinary_income_current": 0, "nonexcess_ordinary": 0, "complete": true, "note":
  "Loss disposition — §1291(a)(2) applies to gain only; loss routed to Schedule
  D/Form 8949, no deferred tax or interest"}` — the `fund_id` MUST match the
  `foreign_holdings_detail` holding (the identity gate matches on it), and BOTH
  amount fields (`total_1291_addon` + `ordinary_income_current`, here 0) MUST be
  present — so the Step 12.7 tie-out gate sees the acknowledged event WAS computed
  (a complete, zero-tax result) rather than silently skipped.
  A loss disposition with NO fund entry fails the gate exactly like an uncomputed
  gain. Set `form_8621_pfic.all_complete` accounting for this fund like any other.
- `compute_pfic_1291(amount, acquisition_date, event_date, current_year,
  historical_top_rate, underpayment_rates, pfic_start_date, is_disposition)` —
  `amount` = the excess distribution, or (for a **disposition at a GAIN**) the
  whole gain (always ≥ 0).
  `pfic_start_date` defaults to `acquisition_date` (v1 computes PFIC-FROM-
  ACQUISITION only — a `pfic_start_date` AFTER acquisition is a mid-holding
  transition and the call fails closed; block it / prepare Form 8621 manually).
  The holding period runs the DAY AFTER acquisition through the event (§1223).
  Route `ordinary_income_current` → 1040 ordinary
  income (normal rates); `total_1291_addon` (deferred tax at each prior PFIC
  year's highest ordinary rate + the §6621 interest charge) → an **add-on to Form
  1040 TOTAL TAX line 24** (deferred tax to the LEFT of line 24, interest via
  Schedule 2 line 17p, or 19a on the 2026 form → line 23), added AFTER nonrefundable credits and NOT re-run
  through brackets — see Step 6b/6c for the exact placement (folding it into line 16
  would let the CTC and other nonrefundable credits erode the §1291 charge). Write
  per-fund detail to `form_8621_pfic`. **For EVERY fund sold at a positive gain
  (pure disposition OR same-year distribution+sale), ALSO record the sale leg's
  `compute_pfic_1291` current-year ordinary allocation in the fund entry as
  `disposition_ordinary_income`** (always > 0 for a gain) — the tie-out requires
  this disposition-specific field so a sale's §1291 can't be masked by a stray
  `nonexcess_ordinary` (a distribution-only field) or a small distribution result.
  - **1099-B OVERLAP (a GAIN disposition) — REMOVE the gain from Schedule D/Form
    8949 first (avoid double tax):** a PFIC sale reported on a broker 1099-B is
    normally parsed into Form 8949/Schedule D as a capital gain. But under
    §1291(a)(2) the ENTIRE gain is an excess distribution routed through
    `compute_pfic_1291` (ordinary current-year allocation + deferred-tax add-on) —
    it is NOT a Schedule D capital gain. So ZERO that lot's gain on
    Form 8949/Schedule D before finalizing line 7, or it is taxed twice (once as
    capital gain, once via §1291). Keep the row and enter the gain as its
    NEGATIVE `adjustment` with code O, so proceeds − cost + adjustment is 0: a
    typed `gain` of 0 beside them is refused. Record the same amount and code in
    the ledger lot's `other_adjustments`, or the tie-out misses the gain. The gain must not remain in the
    Schedule D total. (A LOSS disposition is the opposite — it STAYS on Schedule D;
    §1291 doesn't touch losses.)
- `historical_top_rate` = `federal.historical_top_rate` (fetched); `underpayment_
  rates` = the §6621 cache (same one Form 2210 / underpayment-interest use).
- Write each fund's `complete` flag = **the AND of BOTH computations' `complete`**
  (`compute_pfic_excess_distribution["complete"]` AND `compute_pfic_1291["complete"]`)
  to `form_8621_pfic.funds[]`, and set `form_8621_pfic.all_complete` = (every fund
  complete). A short distribution history makes the excess-distribution result
  `complete=False` even when rates/interest are fully covered — so writing only
  the `compute_pfic_1291` flag would wrongly pass the gate. **Every fund entry MUST
  carry the same `fund_id` as its `foreign_holdings_detail` holding** — the tie-out
  matches taxable no-election funds to computed results BY `fund_id`, so a taxable
  fund with no complete matching entry FAILS (a bare count let two entries for one
  fund hide a second omitted fund). **This is MACHINE-checked:** the Step 12.7
  tie-out gate (`tie_out.py`) FAILS (exit 2, return NOT complete) when a taxable
  no-election fund has no complete matching `fund_id`, when `form_8621_pfic` is
  present but not all-complete, OR when a nonzero `total_1291_addon` was not
  reconciled into TOTAL TAX line 24 (below) — so an acknowledged
  `pfic_taxable_event` cannot exit cleanly with an incomplete or unincorporated
  §1291 figure.
- **Bias — punitive regime, never under-compute:** if any fund returns
  `complete=False` (a missing historical top rate, an uncovered §6621 quarter, or
  incomplete distribution history), the return is INCOMPLETE — do NOT file it and
  keep the block; fetch the missing law. Frozen/blocked funds: do not assume a
  blocked distribution was received (the `sanctioned_blocked_asset` constructive-
  receipt question stays MANUAL); a frozen fund is not a disposition.

**Form 8606 — separate individual IRA basis (lines 4a/4b):**

Compute BEFORE finalizing line 4b when either individual has a conversion,
nondeductible contribution, opening basis, or IRA distribution. Follow the
[individual IRA input/migration contract](../../../../docs/contributing/individual-ira-basis.md).
Use `compute_individual_8606()` from `agents.lib.tax_computations` through
`sh agents/lib/run.sh`, retaining the entire returned `result.form_8606` block.
Gather each owner's prior worksheet, current nondeductible contributions,
following-year contribution subset, complete adjusted Dec 31 traditional/SEP/SIMPLE
balances and outstanding IRA-to-IRA rollovers. Aggregate only that owner's accounts.

For each parsed 1099-R, confirm the individual recipient and retirement kind;
allocate its gross exactly once among ordinary distributions, conversions and
reviewed line-7 exclusions. Never treat an IRA as jointly owned. Confirm the
regular worksheet applies; inherited IRAs, Roth distributions and special
worksheets remain outside this wrapper's scope. Missing confirmations or an
`ira_basis_unresolved` marker BLOCK, including headless runs with no answer.
Legacy one-person scalars map to primary; a joint scalar needs a confirmed owner,
and a joint flat result must be migrated to independent worksheets.

Route derived `gross_to_1040` to **4a** and `taxable_to_1040` to **4b**; pensions
remain on 5a/5b. Keep `basis_remaining` separately in each owner's worksheet for
rollover, even if zero. The completion gate reproduces the worksheets and the
intake gate ties each allocation to its owner's document. When either owner's
`pro_rata_triggered` is true, warn that their conversion is only partly tax-free.

### Self-employed retirement plans

For each Schedule C owner, review the covered-year IRS Publication 560
worksheet, including compensation, employer aggregation, contributions
already deducted elsewhere and shared elective deferrals. Verify
`federal.retirement_401k.elective_deferral` and `total_annual_limit` for
the return year. Keep catch-ups, excess deferrals, multiple plans on one
statement and unresolved controlled groups out of this path. Stop for
separate review if ordinary limits and one worksheet per plan cannot
substantiate the deduction. Roth deferrals use the same limits but are never
deductible, so record them apart. A SIMPLE plan is not supported: that return
belongs in tax software. A partner's plan rests on K-1 earnings, which this
path does not read: skip its statement in the ledger with that reason and
keep the reviewed deduction in `other_adjustments`, or in line 10 where there
is no Schedule C.

When there are adjustments beyond half the SE tax or plan records, enter
`schedule_se.inputs.retirement` with `confirmed: true`, `other_adjustments`
excluding lines 15 and 16 (required with an empty list too), and a `plans`
list (empty for no claim). Each plan needs a local `plan_id`, `person`, `kind` (w2, solo_401k or sep),
`source` ledger document ID and `reviewed: true`. Include every W-2 for
a self-employed plan review. For each solo or SEP plan also give the
deduction worksheet document ID in `worksheet` and a map of Schedule C
activity IDs to deductible dollars in `allocations`. Include the reviewed
line 16 total once in `remaining_adjustments`. Use the resulting
`schedule_se.retirement_by_trade` amounts for QBI.

### Self-employed medical premiums

For each trade with a plan, apply the covered-year Form 7206 instructions.
The engine supports ordinary TY2025 and TY2026 Schedule C medical policies. Stop for
separate review of long-term care, excluded income, additional SE income,
public safety exclusions or other unsupported cases. Ask about subsidized
coverage eligibility through either spouse and any qualifying family
member for each month, even when nobody enrolled.

Record `schedule_se.inputs.health` with `confirmed: true` and a `policies`
list, empty for a confirmed absence. For a claim, confirm
`regular_schedule_c_only`. Record `other_adjustments` excluding lines
15–17 (with an empty list too) and `other_medical` excluding these policies. Include the line 17
total once in both remaining adjustments and the retirement review's
other adjustments. Each policy names its ledger `source`, `activity_id`,
`established_under_trade`, `marketplace`, and twelve ordered `months`
with month number, premium, and explicit eligibility booleans
`own_employer`, `spouse_employer` and `other_family_employer`.

Pass the same medical total, without the premiums line 17 deducts, to
`compute_schedule_a` and `compute_ca_itemized`, and keep the
`medical_expenses` each records. California itemizes by its own election.

Answer `marketplace` for the policy itself, not for the household. A
Marketplace policy at full price, with both credit questions answered no, is
an ordinary one. Where there is a credit, review Publication 974 with Form 8962, record
`coordination_reviewed`, the worked form in `reviewed_8962` and the
coordinated ledger `worksheet` ID. Revisit the review whenever the form
changes. For the other policies, record any reviewed unused
premiums claimed on Schedule A in `schedule_a_by_trade`. Never count a
premium twice. Read `schedule_se.health_by_trade` for QBI.

### Step 4: Compute AGI (Form 1040 Lines 10-11)

Line 11 is DERIVED. When Schedule C applies, enter all other Schedule 1
adjustments in `schedule_se.inputs.remaining_adjustments` and set
`adjustments_exclude_se_deduction: true` after review. The builder adds the
deductible half of Schedule SE tax from Schedule 1 line 15 and writes line 10.

```
Line 10: Adjustments to income from Schedule 1 Part II:
  - IRA deduction (check eligibility based on employer plan, MAGI, filing status)
  - SE tax deduction (half of SE tax, if Schedule C profit)
  - HSA deduction (personal contributions beyond employer) — see the Form 8889
    return-side test below
  - Student loan interest (if applicable)
Line 11: AGI = Line 9 - Line 10
```

Write a row in `schedule_1_support.rows` for each of these: the Schedule 1 `line`
(13 HSA, 20 IRA, 21 student loan interest), the `amount`, and as `source_ref` the paper or worksheet that shows it.
Give that paper to the review `input.adjustments`. Leave out what `schedule_se` works out: line 15, and its part of
lines 16 and 17. A row for line 16 or 17 is for another plan or policy, never the same one again. When only one
spouse has a Schedule C, a partnership's earnings of the other go in `by_owner` too. A partner without any
Schedule C has no `schedule_se`, so line 15 needs a row.

**Form 8889 HSA return-side test (`has_hsa`):** run `compute_form_8889()` from
`agents/lib/tax_computations/` to get the HSA deduction (line 13) AND catch an
EXCESS contribution + its §4973 6% excise. Pass `coverage_type` /
`eligible_months` / `last_month_rule` / `family_limit_share` from
`hsa_detail`, the employee + employer (W-2 box 12 code W) contributions, and the
`hsa_limits` (self_only / family / catch_up_55_plus) from `tax_law_{year}.json`.
**Do NOT assume full-year eligibility:** on the return side, comparing
contributions against the FULL annual limit when the taxpayer was covered only
part of the year MISSES a real excess + its excise (an understatement — the
inverse of the planning-side bias). If `hsa_detail.eligible_months` is not
available, keep the HSA excess check MANUAL (note it) rather than assume 12.
Surface `excess_contribution` / `excise_tax` / the testing-period note; the
`hsa_deduction` feeds Schedule 1 line 13.

⚠️ **OBBBA tips / overtime / car-loan / senior are NOT here.** They are
**Schedule 1-A deductions taken BELOW AGI** (Form 1040 line 13b), computed in
Step 5 — NOT Schedule 1 Part II adjustments. Putting them in line 10 wrongly
cuts AGI and corrupts every MAGI-gated computation downstream (IRA phase-out,
taxable SS, NIIT, education credits, ACA PTC). Do not touch `line_10_adjustments`
for them.

**IRA deduction eligibility check:**
- Use phaseout ranges from `tax_law_{year}.json`
- If spouse not covered by employer plan: use higher phaseout
- MAGI = AGI before IRA deduction (circular — use iterative or direct calc)

**Go on with Step 5 in `taxable-income.md`:** the deductions and taxable income.
