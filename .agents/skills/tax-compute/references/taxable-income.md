# tax-compute Step 5 — deductions and taxable income

Form 1040 lines 12-15. Read this when AGI is final, after `income-and-agi.md`.

## Contents

- [Step 5: Compute Taxable Income (Form 1040 Lines 12-15)](#step-5-compute-taxable-income-form-1040-lines-12-15)

---

### Step 5: Compute Taxable Income (Form 1040 Lines 12-15)

```
Line 12: Standard deduction (from tax_law JSON = the §63(c) BASE for the
         filing status only). Two separate add-ons are NOT in that cached
         figure and must be handled explicitly:
           • §63(f) age-65/blind ADDITIONAL standard deduction — one box per
             65+ AND one per blind person, for filers taking the STANDARD
             deduction. Fetch `federal.additional_standard_deduction` and add
             `additional_standard_deduction(status, boxes, amounts)`, with
             `age_and_blind_boxes(profile, status)` for the boxes. If
             `ca_exemptions.primary_blind` or, on a joint return,
             `spouse_blind` is null, ask first, in any state. On MFS add
             the spouse's boxes too when the spouse has no income, files no
             return and cannot be claimed. Leaving it out overstates taxable
             income for a 65+/blind filer.
           • OBBBA §70103 enhanced senior deduction — a SEPARATE Schedule 1-A
             item on line 13b (below), available to itemizers too; NOT part of
             line 12.
         OR itemized deductions (Schedule A) — election COMPUTED below
Line 13a: QBI deduction (Form 8995)
Line 13b: Schedule 1-A deductions (compute_schedule_1a — below)
Line 13c: §170(p) non-itemizer charitable deduction (compute_charitable_non_itemizer — below; TY2026+, STANDARD-deduction filers only)
Line 14: DERIVED — total deductions = Line 12 + Line 13a + Line 13b + Line 13c
Line 15: DERIVED — taxable income = max(0, Line 11 - Line 14)
```

Lines 12, 13a, 13b and 13c are yours; 14 and 15 are `return_builder`'s. **Run
`sh agents/lib/run.sh -m agents.lib.return_builder` when this step
is done** — it settles lines 1z, 9, 11, 14, 15 and 16, which is what Step 6.5's
AMT and the whole of Step 6 read.

**Schedule 1-A (OBBBA tips / overtime / car-loan / senior) — run
`compute_schedule_1a()` whenever any of those items exist (TY2025-2028).**
BELOW-AGI deductions; they never touch line 10/11.
- Inputs: `filing_status`, `tax_year`, `magi` (= AGI plus Form 2555 lines 45
  and 50, Form 4563 line 15 and any excluded Puerto Rico income — Part I,
  lines 2a-2d. Line 50 is the foreign housing DEDUCTION, not an exclusion,
  and is added back all the same. MAGI = AGI only when none applies, and a
  bona fide resident of Puerto Rico (§933) or American Samoa (§931, Form 4563)
  has one without `lives_abroad`),
  `limits` = `federal.schedule_1a` from tax_law
  JSON, plus the raw per-provision amounts and the two `age_65` booleans.
- **Overtime is the FLSA premium portion ONLY** (the "half" of
  time-and-a-half), not gross overtime pay — pass the premium, and surface
  the function's warning note.
  Follow the [covered-year source review](../../tax-parse/references/tips-overtime.md)
  and require `tips_source_review` / `overtime_source_review` in `answers.md`
  where applicable. TY2026 W-2 TP, NEC1b and MISC13a supply cash-tip evidence;
  TT, NEC1d and MISC14 ALREADY supply the overtime premium. Do not divide it
  again or add any of these subamounts to wages/business income. Occupation
  codes gate tips, not overtime; preserve raw source evidence separately
  from eligible/capped engine inputs and the allowed deduction.
- **SSTB tips are excluded for EVERYONE** — tips earned in a specified service
  trade or business (§199A(d)(2)) don't qualify whether the earner is a W-2
  employee OF the SSTB or self-employed IN it. Screen SSTB out of
  `qualified_tips` for both sources before calling (v1 doesn't model it).
  **Transition-relief exception:** a worker in an occupation that CUSTOMARILY
  and regularly received tips before 2025 is treated as NON-SSTB under the
  applicable Schedule 1-A instructions' transition relief (until the separate
  SSTB regulations end it; the April 2026 occupation/tip regulations do not) — do
  NOT strip those tips even if the business is otherwise an SSTB.
- **Unreported / employer-allocated tips (Form 4137) — MANUAL, CONDITIONAL:**
  those amounts belong on 1040 line 1c (wages) and Schedule 2 line 5 (employee
  SS/Medicare tax) via Form 4137, which v1 does not compute. They ARE qualified
  tips (2025 Schedule 1-A Part II has a Form 4137 line), so do not lose the
  deduction: include them in `qualified_tips` ONLY ONCE the paired Form 4137
  income + FICA have been entered by hand. While that paired treatment is NOT
  done, keep them OUT of `qualified_tips` (else the deduction is claimed while
  the income + payroll tax are dropped). The capability gate flags this as a
  manual item either way. The toolkit has no field for line 1c, so finish this return in tax software: its total income
  and tax here leave the tips out.
- **Self-employed tips:** additionally, `qualified_tips` from a Schedule C /
  1099 trade or business must already be capped at that business's NET PROFIT
  **reduced by the allocable ½-SE-tax, SE-retirement, and SE-health-insurance
  deductions** (Schedule 1-A line 5 per the final instructions) — v1 does NOT
  model the cap, so a low/negative-profit tipped business would otherwise
  overstate the deduction. Surface the function's caveat.
  Record `schedule_1a.se_tips_deducted`, the portion of `tips.allowed` that
  belongs to self-employment after the cap and phaseout, from the worked
  Schedule 1-A/Form 8995 source split. Record 0 for employee-only tips.
  Never substitute raw tips or infer the split on a mixed employee/business
  return. Planning tools need this amount to exclude deducted SE tips from
  QBI and refuse a tipped business return without the recorded split.
- The `total` goes to `form_1040.line_13b_schedule_1a_deductions` and the
  `schedule_1a` result section. **AGI (line 11) is unchanged** — verify the
  IRA phase-out, taxable SS, NIIT, and education-credit MAGI you already
  computed do not move.
- **QBI base:** compute Schedule 1-A BEFORE the Form 8995 overall cap and
  pass `taxable_income_before_qbi` = line 11 − line 12 − line 13b to
  `compute_qbi_deduction` — Schedule 1-A shrinks the QBI cap base.
- **AMT:** pass the `senior_deduction` (= `schedule_1a` senior allowed) to
  `compute_form_6251` in Step 6.5 — the §70103 senior deduction is a
  Schedule 1-A line-37 AMT add-back. Tips/overtime/car-loan are NOT added
  back for AMT in v1 (verify against the final 6251 instructions).
- MFS gets $0 for ALL FOUR Schedule 1-A provisions — tips, overtime, senior,
  AND car-loan interest. The OBBBA §70203 car-loan deduction is unavailable to
  a married taxpayer who files separately (verified vs IRS/H&R Block/Federal
  Register guidance), same as the joint-filing bar on tips/overtime/senior; the
  function zeros them and emits the disallowed notes — do not re-add car-loan.
- **Valid-SSN eligibility (screen PER RECIPIENT, not return-wide):** tips,
  overtime, and the senior deduction require the PERSON who received the
  tips/overtime — or each 65+ person claiming the senior amount — to have a
  valid SSN; an ITIN holder does NOT qualify. Apply the test per recipient:
  on a joint return where only one spouse received the tips/overtime (or only
  one 65+ spouse has a valid SSN), the valid-SSN spouse's amount STILL flows
  to line 13b — do NOT zero the whole deduction because the OTHER spouse
  holds an ITIN. The engine takes amounts + age booleans only, so screen SSN
  eligibility BEFORE calling and pass $0 (or omit that person's age flag) for
  the non-SSN recipient ONLY; the function caveats this.

**§170(p) non-itemizer charitable deduction (OBBBA, TY2026+) — run
`compute_charitable_non_itemizer()` for EVERY filer with cash charitable gifts,
provisionally first (the election weighs it), whichever way the election goes:**
- Inputs: `cash_contributions` (CASH gifts only — NOT donor-advised-fund or
  §509(a)(3) supporting-org gifts, and NOT noncash; confirm/attest),
  `filing_status`, `tax_year`, `itemizes` (the computed election result — pass
  `True` and it returns $0, since itemizers claim charitable on Schedule A),
  `over_250_substantiated` (the same tri-state as Schedule A), and
  `amount`/`joint_amount` from `federal.charitable_non_itemizer`.
- The `allowed` goes to `form_1040.line_13c_charitable_non_itemizer` and the
  `charitable_non_itemizer` result section, with the cash gifts in its `raw`:
  the builder works line 13c out again from them and stops on another amount. It is BELOW AGI (in line 14, NOT
  line 10) — verify AGI and every MAGI-gated computation are unchanged, exactly
  like line 13b.
- **QBI base:** line 13c ALSO reduces the Form 8995 taxable-income-before-QBI
  base (it comes before QBI in the deduction stack) — see the QBI section.
- CHICKEN-AND-EGG with the election: call this FIRST provisionally, with
  `itemizes=False`, and pass its `allowed` to `compute_schedule_a` as
  `non_itemizer_charitable` — the election weighs it on the standard side
  (below). Then call this again with the resolved `itemizes` to finalize. An itemizer's cache set up when only a
  standard-deduction filer needed the cap lacks it, and the provisional call
  refuses: run `/tax-setup`'s §170(p) search for the year alone, never pass a
  guessed cap or skip the comparison.
- Copy `notes` verbatim (DAF exclusion, no-0.5%-floor, no-carryforward,
  substantiation). $0 and a not-in-effect note before TY2026.

**Itemized vs standard (Schedule A) — run `compute_schedule_a()` whenever ANY
itemizable expense exists** (state withholding alone qualifies — for the CA
persona SALT usually exceeds the OBBBA cap by itself):
- Inputs: AGI (line 11), filing status, tax year, the filing status's
  standard deduction, `salt_cap` = `federal.salt_cap.amount`
  (`mfs_amount` for MFS) from tax_law JSON, and `modified_agi` = the same
  figure Schedule 1-A takes — the line 5e worksheet adds back the same Form
  2555 lines 45 and 50, Form 4563 line 15 and excluded Puerto Rico income —
  and AGI itself only when none applies. `salt_cap` is the year's amount BEFORE
  the §164(b)(7)(B) phasedown; the function applies the phasedown from
  `modified_agi`, and for TY2025-2029 it REFUSES without one, because a cap
  left whole over-states the deduction — unless state and local tax before the
  cap, or the cap itself, is at or under the phasedown's floor, where no MAGI
  can change the deduction. Pass it anyway: `/tax-ptet` reads it back, in
  the review too. It also
  refuses a `modified_agi` below AGI. Record the result's `salt_cap_applied`, `modified_agi` and
  `medical_expenses` (the gross, which the planning tools read) in the
  `schedule_a` section as they come back — the cap is null where no MAGI was
  given and one could have moved it — and copy its phasedown note when there
  is one. On any
  re-call, pass `salt_cap` from the cache again, never `salt_cap_applied`:
  the applied cap fed back in is reduced a second time.
- `state_local_income_taxes` = every item of line 5a's income-tax list in
  the year's Schedule A instructions, each one STATE AND LOCAL. Tax withheld,
  each amount counted once from its own form, never from a ledger category
  total (`state_withholding_nc` and `other_state_withholding` hold W-2 box 17
  too): W-2 box 17 (all states) and box 19 (every locality's income tax, NYC
  and Yonkers included, read by its label: a flat head tax such as Denver's
  occupational privilege tax or Pennsylvania's Local Services Tax is not an
  income tax, one levied as a percentage of wages is),
  every 1099's state tax withheld (all states, routed or not) and local tax
  withheld (1099-R box 17), a W-2G's (boxes 15 and 17), and the recipient's
  California tax withheld on Forms 592-B and 593 (the amount Form 540 line 73
  claims: tax withheld, though no wage form shows it). Each mandatory
  contribution that list describes, read from W-2 box 14 (14a from TY2026) by
  its label: to a state's own disability fund (CA SDI, NJ, RI, and NY's
  Nonoccupational Disability Benefit Fund), unemployment fund (AK, CA, NJ,
  PA) or WA's supplemental workers' compensation fund, and to a governmental
  paid family or medical leave program (CA PFL, NJ FLI, and the WA, MA, CT,
  OR or CO kind, family and medical parts both: Rev. Rul. 2025-4). Never to a
  private or voluntary plan, such as CA VPDI or the private carrier most New
  York employers insure disability and paid family leave through: a NY DBL or
  PFL amount counts only when the employer confirms the state fund (Pub. 17,
  Taxes). State and local estimated payments PAID
  during the year, a prior-year overpayment credited to them included, and
  prior-year state and local balances paid this year, never their penalties
  or interest. Never an estimated payment not made in good faith, nor tax on
  income federal law exempts, unless that income is interest (Pub. 17,
  Taxes). Leave out a withheld tax already deducted on Schedule C, E or F. Ask the user for the estimated payments and prior-year balances —
  they're not on any W-2 — and record both in answers.md as
  `- **[state_local_taxes_paid_outside_withholding]** the answer`. Re-ask if
  only the old `state_taxes_paid_outside_withholding` answer exists: it did
  not ask about local payments or credited overpayments. Filing
  separately, take only this filer's own payments, and of a joint state or
  local return's payments only the share Pub. 17 gives (Taxes, "Joint state
  and local returns").
  California's dated `estimated_payments.state` records identify the return
  credited by `tax_year`; that is not automatically the Schedule A payment
  year. Keep the cash-year/credited-overpayment answer above separate from
  Form540 line72 and never infer the federal deduction from that line's total.
- **FL filer ordering — compute `state_local_sales_taxes` BEFORE this call
  (Codex round-18 P1):** when the profile state is FL (`type: "none"`,
  `code: "FL"`), the line-5a income-vs-sales election needs the FL sales-tax
  deduction candidate as an INPUT to this `compute_schedule_a` call — run the
  ENTIRE Step 10 FL sales-tax computation NOW, including the actual-receipts
  METHOD ELECTION that leads it (ask the substantiation question first, then
  the Optional State Sales Tax Table lookup + `compute_sales_tax_deduction`,
  then the larger-of comparison; it needs only Step 4's AGI, the
  nontaxable-income interview, and the county-surtax/big-ticket/receipts
  inputs, so nothing blocks running it here) and pass its
  `total_line_5a_candidate` as `state_local_sales_taxes`. Running only the
  table lookup here and skipping the method election would re-create the
  understatement the election exists to prevent. Deferring it to Step 10's document position and
  "passing it to the existing call" leaves line 5a at $0 inside an
  already-made election — the finalized return omits the deduction or keeps
  a stale standard-vs-itemized election.
- Mortgage: 1098 box 1 + deductible points; ask for the average balance and
  whether the loan predates Dec 16 2017 (the $1M grandfather). If the
  balance is unknown the function takes the interest in FULL and notes the
  overstatement risk — surface that note.
- Mortgage insurance premiums (1098 box 5): deductible again from TY2026, on Schedule A
  line 8d, less 10% for each $1,000 of AGI, or part of it, above $100,000 (MFS: $500 and
  $50,000; §163(h)(3)(E) and (F)(i)(III)). Only for a loan that bought, built or improved
  the person's own main or second home: premiums on a rental or business property are an
  expense of that activity. `compute_schedule_a` has NO input for them. Never add them to
  `mortgage_interest`: the state would get them too, and the tie-out refuses. With such
  an amount, work line 8d by hand from the year's instructions, even when the standard
  deduction won without it. Tell the person the amount, that this return leaves it out,
  so its federal tax can be too high, and that their software must have it. Write the same
  under `## Computed Results` in `answers.md`, and add it to `meta.limitations` after Step 12
  fills that list, so that the PDF says it.
- Charitable: ask for the cash and noncash amounts even when the taxpayer
  takes the standard deduction, since cash gifts can feed §170(p) line 13c.
  For a return that itemizes on Schedule A or on Schedule CA (540) alone,
  retain `compute_schedule_a`'s current gift inputs and inventory each gift
  in `schedule_a.charitable_substantiation` using `kind` (`cash`,
  `noncash`, `publicly_traded_securities`, or `vehicle_sold_by_donee`) and
  `amount`. Schedule CA starts from the federal Schedule A amounts, so a
  California-only itemizer's gifts need the same evidence.
  Reconcile the inventory to the current gifts before income limits. Use
  `source_ref` or `acknowledgment_ref` for the supporting record, and
  `acknowledgment_ref` for gifts at or above the covered-year acknowledgment
  threshold. Verify that each
  acknowledgment was received before the earlier of filing or the extended
  due date. For `noncash`, assign a `similar_group` across all recipients
  (case and spacing do not split a group) and supply `appraisal_ref` for
  each gift in groups over the appraisal threshold. For each `noncash`
  row ask which `property_type` applies. Use `household_or_clothing`
  for all clothing and household goods, a bag or a set included, but not for food,
  paintings, antiques, other art objects, jewelry, gems or collections, which are
  `other` (IRC §170(f)(16)(D)). Ask whether it is in good used condition or
  better (`good_used_condition`, boolean). If false, remove the deduction
  unless the individual amount exceeds the fetched exception threshold; set
  `individual_item` true only for a row that is one item, never a bag or a set.
  Above it bind a qualified appraisal as `appraisal_ref` and attach the
  appraisal with Form 8283 Section B. Use `vehicle_at_market_value`
  for a car, boat or airplane deducted at fair market value. That is allowed
  when the market value is at or below the fetched
  `vehicle_acknowledgment_threshold`; when the charity sold the vehicle for that
  threshold or less (deduct the SMALLER of the threshold and the market value);
  or under an exception its Form 1098-C states: the charity's significant use or
  material improvement, or a gift or a sale well below market value to a needy
  person. Record that exception as `vehicle_exception` (`significant_use`,
  `material_improvement` or `needy_person`). Record the market value on the gift
  date as `fair_market_value` on every such row. Above the vehicle threshold bind Form 1098-C or equivalent acknowledgment
  as `acknowledgment_ref` and attach it. Check the group appraisal rule too.
  Use `other` only after ruling out both classes, and never for a car,
  boat or airplane, unless the donor held it mainly for sale to customers (a
  dealer's stock: IRC §170(f)(12)(E) excludes it from the vehicle rules). See the covered year's
  Publication 526 ([2025 edition](https://www.irs.gov/pub/irs-prior/p526--2025.pdf)).
  Use
  `vehicle_sold_by_donee` only for a vehicle sold for more than that threshold
  and so limited to the donee's gross sale proceeds; bind its Form 1098-C (or other
  contemporaneous written acknowledgment) as `acknowledgment_ref` and record its
  sale price as `gross_proceeds` and its market value on the gift date as
  `fair_market_value`; the deduction cannot exceed the smaller one. It needs
  no appraisal, and the package asks for the Form 1098-C to be attached.
  Verify the publicly traded status of securities with market
  records. Use the covered-year Form 8283 instructions for appraisal and
  attachment requirements. Keep carryover sources with their vintages; the
  package also lists Form 8283 in a year that deducts a noncash carryover.
  Record `input.charitable_substantiation` with outcome `reviewed` through
  `material_evidence`, binding the result, profile, law cache and each
  supporting source. A missing review holds final export and allows a draft.
  If you remove the gifts, recompute before closing any previously recorded
  open outcome as `not_applicable`. Surface the carryforward for /tax-rollover.
  [TY2025 Schedule A instructions](https://www.irs.gov/pub/irs-prior/i1040sca--2025.pdf)
  [Form 8283 instructions, Rev. December 2025](https://www.irs.gov/pub/irs-prior/i8283--2025.pdf)
  Also confirm whether all cash gifts are to public charities and all noncash
  gifts are appreciated property, the classifications this engine models.
  Record `schedule_a.charitable_limits_confirmed` as true only when both are
  confirmed (an absent gift category qualifies); otherwise false. Planning
  tools require this confirmation before re-pricing a binding charitable cap.
- **Charitable vintages (AA35):** follow
  `docs/contributing/charitable-carryovers.md` when an opening carryover exists
  OR this year's computation produces a carryforward. Supply
  `charitable_prior_ledger` from the profile and a reviewed
  `charitable_worksheet` to `compute_schedule_a`; save `charitable_ledger`
  and the returned `inputs` unchanged, even when taking the standard
  deduction. The worksheet resolves current gifts, category ordering, oldest
  eligible vintages, expiration, floors and standard-deduction absorption.
  Missing prior worksheets require explicit manual resolution in answers.md
  (`[charitable_carryovers]`); an aggregate is never split or aged by guess.
  The derived-lines gate reproduces the settlement and refuses missing,
  dropped or edited vintages. A scenario at another AGI requires another
  reviewed worksheet; it must not reuse the baseline allocation.
- MFS: ask whether the spouse itemizes; record it as
  `- **[mfs_spouse_itemizes]** the answer`. The answer binds BOTH ways —
  §63(c)(6)(A) zeroes the standard deduction of both spouses once either
  itemizes, so a YES forces itemizing whatever the total and a NO bars
  itemizing even when it is worth more (CA and NY state this as "both or
  neither"). **Pass it to the state functions along with the separate-filing
  status, and pass it even when the answer is NO** — `compute_ca_itemized`
  treats an omitted answer as unknown and REFUSES rather than guessing, and
  the two facts are only meaningful together.
- **The state answer is not the federal answer.** The elections are
  INDEPENDENT — a spouse may take the federal standard deduction and itemize
  for CA, which is why `compute_ca_itemized` emits "the elections are
  independent" — so passing the federal boolean to it bars this filer from
  itemizing on a CA return where the spouse did itemize. Ask per return and
  record the state answer where it differs.
- **When the answer is NO, ask one more question**: does the spouse file their
  own SEPARATE return, or are they considered unmarried and filing as head of
  household? A considered-unmarried spouse is not a separate filer, §63(c)(6)
  never reaches them, and this filer may itemize. `compute_ca_itemized` takes
  it as `mfs_spouse_is_a_separate_filer` and REFUSES without it — but only
  where the two answers give different numbers, so most returns can pass it
  as unknown. Ask the question anyway when the answer is no: the interview is
  cheap and the refusal arrives mid-computation.
- **TY2026+ §70111 haircut (§68 as amended):** itemized deductions are
  reduced by 2/37 of the lesser of the itemized total or §68(a)(2)'s base —
  "so much of the taxable income ... (determined without regard to this
  section and increased by such amount of itemized deductions) as exceeds"
  the start of the 37% bracket. The base ADDS THE ITEMIZED DEDUCTIONS BACK,
  so it is not the taxable income inside the 37% bracket. The deductions
  cancel: the base is AGI − a PROVISIONAL QBI deduction (Form 8995 computed
  against the UN-reduced itemized total as line 12, since the statute
  measures taxable income "without regard to this section") − line 13b −
  the 37% threshold, unfloored, and 0 when not positive. The threshold is
  the `min` of the `rate` 0.37 entry in
  `federal.filing_statuses.<single|mfj|mfs|hoh>.brackets` (QSS reads mfj).
  Pass it as `top_bracket_income` and use the function's result; the FINAL
  QBI deduction below then uses the reduced line 12. A taxpayer whose
  taxable income sits below the 37% bracket can still owe the haircut, by up
  to the itemized total. Skipping it on such a return overstates line 12
  (the function emits a loud note when the input is absent).
- Use `use_itemized` for line 12; write the result into the `schedule_a`
  section when itemizing (or when `election_margin` is within $500, or when a
  note says §170(p) decided the election — document the close call), and
  write its `inputs` there too, unchanged: the last check (step 12.7) and the
  planning tools re-run the function from them at their own AGI
  (`rerun_schedule_a`, AA23). When line 11 changes after this step, work it again. Copy `notes` verbatim, and surface
  `charitable_carryforward` for next year.
- **§170(p) tilts the election (TY2026+), and `compute_schedule_a` owns it
  (AA23).** A standard-deduction donor ALSO gets the §170(p) line-13c
  deduction, so the comparison is `itemized_total` vs `standard_deduction +
  §170(p) allowed`: a donor near the margin who would itemize on the bare
  numbers can come out ahead taking the standard deduction. Pass the
  provisional `allowed` as `non_itemizer_charitable` — the CAPPED figure, never
  the raw gifts. Where it can decide the election (2026+, an itemized total above
  the standard deduction by no more than the cash gifts) the function REFUSES
  without it, and a
  $0 beside cash gifts carries a `WEIGHED AS $0` note: right only if no gift
  qualifies. Its `use_itemized` and `election_margin`
  already include it; do not re-tilt by hand. Record `use_itemized` as
  `schedule_a.use_itemized` wherever the section is written (`/tax-ptet` and
  the planning tools read it back) before finalizing line 13c. **Mandatory
  itemization:** a forced MFS itemizer (`mfs_spouse_itemizes`, §63(c)(6)(A))
  has no standard side: the function itemizes regardless and weighs nothing,
  and line 13c stays $0.

**QBI Deduction (Form 8995):**
For TY2025 and TY2026, enter `qbi_inputs.reviewed` and
`ordinary_trades_only` after reviewing eligibility. Key `trades` by
Schedule C activity ID. Each record supplies `person`, `qualified` and
`half_se_tax` assigned to the activity. For a single trade over the
threshold include `w2_wages`, `ubia` and `is_sstb`; a year-end plan that goes
over it reads them too. Use an empty map
for a REIT-only return. Confirm `no_qualified_business` when no trade
qualifies; REIT dividends still count. The builder writes `form_8995_qbi`
(TY2026 with that draft form's line numbers) and Form 1040 line 13a, then
checks both. Never type either output. REIT dividends need
`prior_year.reit_ptp_loss_carryforward`, 0 for none. With a rental or a K-1
that carries no QBI, set `other_income_qualified: false`.

The builder names what it does not compute: QBI from a rental or a K-1,
several trades above the threshold, a loss with a specified service trade
above it, self-employed tips, Form 2555, a Form 4361 exemption and other
years. There, work Form 8995 or 8995-A by hand, record it in `form_8995_qbi`
under its own line names (`form: "8995-A"` for that form, with
`line_31_reit_component` and `schedule_c_prior_loss` where they apply, which
the planners read), and confirm
`qbi_inputs.separate_form_reviewed`. The builder takes line 13a from it and
checks it only against the income limitation.

The calculation uses `compute_qbi_deduction()` from `agents/lib/tax_computations/`.
- QBI = Schedule C net income (can be negative → loss carryforward). **Exclude
  §224 qualified tips:** when the Schedule 1-A tip deduction (line 13b) came
  from this trade or business, the 2025 Form 8995 instructions EXCLUDE that tip
  income from QBI — subtract the qualified-tip amount from the Schedule C net
  income BEFORE passing it as QBI, or the same dollars get both the line-13b
  deduction and an extra 20% QBI deduction (double benefit → understatement).
- REIT dividends = Section 199A dividends from 1099-DIVs
- **Net the QBI base by the SE deductions attributable to the trade**
  (§199A(c)(4) / Reg. §1.199A-3(b)(1)(vi) / Form 8995 line 1): for a
  self-employed filer, pass the portion of each of these that is attributable to
  the qualifying trade — `half_se_tax` (the deductible ½ of SE tax, Schedule 1
  line 15), `se_health_insurance` (Schedule 1 line 17), and `se_retirement`
  (SEP/SIMPLE/qualified-plan contributions, Schedule 1 line 16). `compute_qbi_deduction`
  subtracts their sum from `qbi_income` BEFORE taking the 20%. **Do NOT pre-net
  them into `qbi_income`** — pass the raw Schedule C net profit (less any §224
  tip exclusion above) and the SE deductions separately, or they'd be
  double-counted. Omitting them OVERSTATES QBI and the deduction (understates
  tax). For a W-2-only / no-SE-activity filer these stay 0 (the default). With
  multiple trades, attribute each deduction to the trade that generated it. The
  result reports `qbi_income_before_se_deductions` and `se_deductions_attributable`
  for transparency; `qbi_income` is the netted Form 8995 line-1 figure.
- **ALWAYS pass the overall-cap inputs** — Form 8995 lines 11-14 cap the deduction
  at 20% × (taxable income before QBI − net capital gain):
  - `taxable_income_before_qbi` = max(0, Line 11 − Line 12 − Line 13b − Line 13c),
    with Line 12 AFTER the §70111 haircut (the provisional QBI the haircut's
    base used took it before)
    — BOTH the Schedule 1-A total (13b) AND the §170(p) charitable deduction
    (13c) reduce the QBI overall-cap base, since both come before QBI in the
    deduction stack. Omitting either overstates the cap.
  - `net_capital_gain` = qualified dividends (line 3a) plus the smaller of Schedule D lines 15 and 16, floored at zero
  - `threshold` = `federal.qbi_threshold` from tax_law JSON (keyed single/mfj — map MFJ→mfj, else single including QSS)
- **§70105 minimum QBI deduction (TY2026+):** pass `tax_year`, `qbi_minimum` =
  `federal.qbi_minimum` (`{income_threshold, amount}`), and
  `active_qualified_trade` = the profile's `flags.qbi_active_trade` (the
  attestation `/tax-setup` collects — True only when the QBI is from an ACTIVE
  qualified trade/business the taxpayer materially participates in, NOT a
  passive/portfolio activity). A small active business at or above the income
  threshold gets AT LEAST the indexed minimum even when 20% of QBI is smaller.
  **Do NOT default this to True** — the flag defaults False so a passive/
  portfolio filer never gets a floor they don't qualify for; but confirm the
  flag was actually set (a legacy profile predating the flag reads False),
  because omitting it for a genuine active business OVERSTATES tax. Taxpayer-
  favorable: it DEGRADES (no floor, `qbi_minimum_note` surfaced) when the cache
  is unfetched — never guess. Surface `qbi_minimum_note` when present.
- **Over the §199A threshold — compute Form 8995-A (N2).** When `over_threshold`
  would be true, supply the trade's **W-2 wages, UBIA of qualified property, and
  SSTB status** so the wage/UBIA limitation and SSTB phase-out are COMPUTED, not
  warned. Pass `w2_wages`, `ubia`, `is_sstb` (an attested bool — the trade's
  SSTB determination per §199A(d)(2)), and `filing_status` (drives the phase-in
  range: $50k/$100k-MFJ ≤TY2025, $75k/$150k-MFJ TY2026+ per OBBBA §70105; a
  fetched `federal.qbi_phase_in_range.{other,mfj}` override may be passed as
  `phase_in_range`). Inputs are per **trade or business** — §199A limits are
  per-trade; a single K-1 with multiple trades needs a Reg. §1.199A-4
  aggregation election (combine the QBI/wages/UBIA first) or one call per trade.
  The result carries a `form_8995a` block (regime, wage_ubia_limit,
  applicable_percentage for an SSTB in the range) and `form_8995a_applied: true`,
  and the unmodeled-limit `warning` is suppressed.
- Stop if the required 8995-A inputs are missing. A simplified estimate
  above the threshold cannot support final export.
