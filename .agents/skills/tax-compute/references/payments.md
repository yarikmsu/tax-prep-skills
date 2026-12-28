# tax-compute Steps 9-9.5 — payments, refund and the estimated-tax penalty

Form 1040 lines 25-38. Read this when you reach Step 9, after total tax is
final.

## Contents

- [Step 9: Compute Payments and Result (Form 1040 Lines 25-38)](#step-9-compute-payments-and-result-form-1040-lines-25-38)
- [Step 9.5: Estimated-Tax Penalty (Form 2210 → line 38)](#step-95-estimated-tax-penalty-form-2210--line-38)

---

### Step 9: Compute Payments and Result (Form 1040 Lines 25-38)

**W-2G and other-form withholding:** record **[line25c_remaining_withholding]**
in `answers.md`. For a W-2G credit, set
`other_forms_withholding.remaining_withholding` to separately confirmed other
qualifying line25c withholding, excluding W-2Gs and all line25a/b W-2/1099
amounts. Include a deliberate zero; use `remaining_withholding_confirmed: true`.
Preserve Form8959 actual withholding, K-1 and other qualifying form amounts.
Call `compute_other_forms_withholding` with the source records and covered year;
persist its output and assign actual line25c from its total programmatically.
The builder derives and checks this workpaper before line25d/payments/refunds;
a federal scope waiver cannot waive it. Source-proven zero W-2G withholding
preserves the legacy manual component unless the workpaper is explicitly adopted.
Attach W-2G Copy B when box4 shows federal withholding.

**`agents/lib/return_builder.py` writes the lines marked DERIVED — do not type
one.** Run it when this step is done; that is the second pass SKILL.md asks for.

```
Line 25a: DERIVED — federal tax withheld from W-2(s) Box 2 (the ledger's
          `federal_withholding_w2` sum)
Line 25b: DERIVED — federal tax withheld from 1099s (the ledger's
          `federal_withholding_1099` sum)
Line 25c: DERIVED from other_forms_withholding when applicable (W-2G box4
          + confirmed remaining other-form withholding); otherwise the manual
          component. Form8959 actual withholding, not its net overpayment
Line 25d: DERIVED — total withholding = 25a + 25b + 25c
Line 26: Estimated tax payments (1040-ES) + prior-year overpayment applied
Line 27: EIC — NOT COMPUTED by this toolkit, federally or for New York.
         Nothing in agents/lib calculates it. The capability gate DISCLOSES it
         (`earned_income_credit`, on flags.may_qualify_for_eic) and the tie-out
         advises while the line is still 0 — neither computes it. If the
         taxpayer is eligible, take the figure from the EIC worksheet in the
         1040 instructions or from tax software and write it to `line_27_eic`;
         leaving it 0 understates the refund, and no check downstream can see
         that, because a credit has no source document to tie against. NEVER
         guess. A worked $0 goes in answers.md so the next reader knows the
         line was worked and not skipped.
Line 28: `compute_child_tax_credit()`'s `refundable_actc` — write it to
         `line_28_refundable_actc`. Step 7 computes it; this is where it lands.
         With one or two children, and no home in Puerto Rico, it is at most
         15% of the earned income over $2,500. Nontaxable combat pay and the self-employment earnings of a
         Schedule K-1 count too: then record line 18a in
         `form_1040.schedule_8812_line_18a_earned_income`.
Line 29: refundable AOTC (Form 8863 line 8)
Line 31: Schedule 3 Part II total. Excess social security withholding is INSIDE
         it — record the audit figure in `schedule_3_line_11_excess_ss` AND
         include it in line 31. So is line 9, the Form 8962 net premium tax
         credit (`form_8962.line_26_net_ptc`). The builder refuses a line 31
         below lines 9, 10 and 11 together.
Line 26: DERIVED — reviewed federal estimates plus any applied prior-year
         overpayment. See Step 9.5 for the shared payment records.
Line 33: DERIVED — total payments = 25d + 26 + 27 + 28 + 29 + 31
Line 34: DERIVED — overpayment = max(0, 33 - 24)
Line 35a: DERIVED — refund = 34 - 36
Line 36: amount APPLIED to next year's estimated tax — yours, and it may not
         exceed line 34. `/tax-rollover` CARRIES it into next year's
         `prior_year.estimated_payments_applied`, and next year's builder
         reconciles it to the reviewed carry-in records.
Line 37: DERIVED — amount owed = max(0, 24 + 38 - 33). The line 38 penalty IS
         in it; the 1040's line-37 instruction says so and tax software does
         the same, which is what lets /tax-verify compare like for like.
Line 38: estimated-tax penalty (Step 9.5). Reviewed federal payments feed
         Form 2210 and the builder writes line 38 before computing settlement.
```

**Premium tax credit (Form 8962 → Schedule 3 line 9 or Schedule 2 line 1a):**
the engine does NOT compute Form 8962; it records the worked one. When the
capability gate registers it (`has_advance_premium_credit` or
`claims_premium_tax_credit`), work the covered-year form from every Form 1095-A
and copy Part II and III into `form_8962`, each line in dollars and cents, and
`tax_year`. The builder refuses anything else (TY2025 Form 8962 and its
instructions):

- Line 9 is two answers, each `true` or `false`. `part_iv_allocation`: policy
  amounts allocated with another taxpayer (divorce or separation, a policy
  shared with another tax family, married filing separately). Part IV is NOT
  supported and is refused, because line 25 then holds only this return's
  share of a shared form's monthly column C: the return stays a draft.
  `part_v_alternative_calculation`: the alternative calculation for year of
  marriage. With it, and line 24 above line 25, line 26 is 0 and lines 27-29
  are skipped (instructions, line 26).

- Line 25 is the total of each Form 1095-A's column C (line 33C). The tie-out
  refuses it below the ledger's `advance_premium_tax_credit` total: an advance
  payment left off is a repayment left off. A Part IV allocation that moves
  part of a shared policy to another taxpayer cannot be recorded here.
- Line 26 = max(0, 24 - 25), the net credit, except under Part V as above.
  It goes on Schedule 3 line 9: include it in `line_31_schedule3_part2`. Fuel tax and other payments
  of Schedule 3 lines 12 to 14 go in `schedule_3_lines_12_to_14_other_payments` and in line 31 too. The
  builder refuses a line 31 that lines 9 to 14 do not explain. For line 10 and lines 12 to 14 write a row in
  `schedule_3_support.rows` for each amount: `line`, `amount`, and as `source_ref` the paper that shows it. Give that
  paper to `input.payments`. Line 14 only adds up lines 13a to 13z. A row whose field is 0 stops the return: a payment was lost.
- `has_advance_premium_credit` true needs advance payments on line 25 and in
  the ledger: a 0 in either is refused, so re-read column C or correct the
  answer.
- Line 27 = max(0, 25 - 24). When it is positive, the covered year decides the
  rest, from `federal.premium_tax_credit.repayment_limitation_applies`
  (`/tax-setup` fetches it):
  - `true` (TY2025): record Part I lines 1-5 as worked (`line_1_tax_family_size`,
    `line_2a_modified_agi`, `line_2b_dependents_modified_agi`,
    `line_3_household_income`, `line_4_federal_poverty_line`, `line_5`). Line
    1 is at most you, your spouse on a joint return and the profile's
    dependents. Line 2b is 0 when the profile lists no dependents. Line 4 is
    the poverty line for line 1 and the profile's state (Alaska, Hawaii, or
    the 48 states and DC), from `federal.premium_tax_credit.poverty_lines`.
    Line 3 is 2a plus 2b, either may be negative, floored at 0; line 5 is
    Worksheet 2, line 3 over line 4 times 100 with the decimals dropped, or
    401 above 400%. Line 3 is 2a plus 2b as recorded, to the cent. Work
    lines 2a, 2b and 3 to the cent or all in whole dollars ("you must round
    all amounts"): only a form rounded throughout may show line 2a as its
    floor rounded half up. Line 1
    counts only real dependents, never the template's placeholder entry.
    Line 2a may not
    fall below Form 1040 line 11 plus line 2a and line 6a less 6b (Worksheet
    1-1); the builder checks it on the derived lines. Line 28 is then line
    5's band in the filing status's column of
    `federal.premium_tax_credit.repayment_limitations` (TY2025: Single $375 /
    $975 / $1,625, any other status $750 / $1,950 / $3,250, for line 5 under
    200 / 200 to under 300 / 300 to under 400), or null at 400 or more; the
    builder refuses a lower one always, and a higher one or a blank unless
    `line_28_pub_974_reason` names the Pub. 974 case behind it
    (`self_employed_health_insurance` or `not_lawfully_present`), with that
    worksheet attached. Line 29 is the smaller of 27 and 28, or 27 when 28 is
    blank. A self-employed health
    insurance deduction or an individual not lawfully present changes line 28
    (Pub. 974).
  - `false` (TY2026: the limitation is repealed and the draft form reserves
    lines 28 and 29): both null, and line 27 is the repayment.
- With line 27 at 0, line 28 is null and line 29 is 0.

The repayment reaches Schedule 2 line 1a and line 17 through the builder;
never type it into line 17. Record `input.form_8962` as `reviewed` with the
result, profile, law cache, `parse_ledger.json`, every Form 1095-A in the
ledger (a skipped one included) and the worked form (owner-only under
`reviews/`). That closes the required form
item; an edited result or a re-read Form 1095-A reopens it. The package lists
Form 8962 (sequence 73); Form 1095-A is kept, never attached.

**Excess Social Security withholding (Schedule 3 line 11 → line 31):** Run
`compute_excess_ss_withholding()` for **EVERY person with at least one W-2** —
no trigger condition. It is a cheap pure function that returns zeros when
nothing is wrong, and every conditional trigger misses an employer-error edge
case (e.g. $6,000 withheld on $50,000 of wages is an error well below the
annual max). Group each employee's W-2s by the verified employer EIN in Box b.
One call PER PERSON (never pool a couple's
Box 4 amounts) with that person's per-employer W-2 Box 4 list, **the matching
per-employer SS-wage list = Box 3 + Box 7 (Social Security tips — Box 4 covers
both, so Box 3 alone misclassifies a tipped employee's correct withholding as
employer error)** (withholding alone can't establish the
credit — erroneous over-withholding on below-base wages is an employer error,
not a credit), and
`federal.social_security.wage_base` from tax_law JSON. If the result has a
nonzero `employer_error_amount`, tell the user to recover that portion from the
employer (or Form 843) — per IRS Topic 608 an individual employer's
over-withholding is NEVER a credit on the return, even alongside other
employers; only `excess_credit` goes on Schedule 3 line 11 — **write it to
`schedule_3_line_11_excess_ss` in result.json and include it in
`line_31_schedule3_part2` → line 33** (persisting it keeps the refundable
payment auditable for `/tax-generate` and `/tax-verify` instead of silently
folding into the total). It is INSIDE line 31, never beside it: line 33 adds
line 31 and not the two, and `return_builder` refuses an excess larger than the
Part II total it belongs to. **Railroad
employees (Tier 1 RRTA):** the helper models SS tax only — when
any employer withheld Tier 1 RRTA, compute Schedule 3 line 11 by hand per
Topic 608 (excess tier 1 RRTA, and combined SS + tier 1 over the base, are
also creditable) and tell the user the helper's figure would understate it.
The tie-out compares Boxes 3, 4 and 7 by employee and employer EIN. A
positive credit needs the EIN recorded on each of that employee's Social
Security W-2s; a W-2 without one can join one related payer name only for a
zero-credit check. When an employee's W-2s record RRTA compensation or Tier 1
withholding, attach the combined worksheet to the payments review. For a
railroad employee, record the EIN on each W-2 that reports Social Security
wages, either tax, or RRTA compensation.
For a railroad employee the tie-out counts each employer's Social Security
tax only up to the rate on that employer's own Box 3 and 7 wages, and its
Tier 1 tax only up to the same rate on that employer's reported RRTA
compensation (the Social Security equivalent base). It caps the two at the
annual maximum per employer, then subtracts one annual maximum from their sum
to bound the employee's share. A claim above that bound is refused outright;
the refusal names the W-2s whose recorded RRTA compensation limited the Tier
1 tax counted, so a misread amount can be re-read.
Until every W-2 from an employer that withheld Tier 1 tax has its RRTA
compensation recorded (0 where none is printed), that Tier 1 tax counts in
full toward that refusal and as zero toward the claim: a claim that needs any
of it needs those amounts recorded, and the tie-out names the W-2s of each
employer whose share they could change. RRTA amounts on a record not named as
a W-2 or W-2c are left out, and a refusal of the claim names the record, as
it does a W-2 with RRTA amounts and no Tier 1 tax recorded. The total claim
must also cover any exact credit supported by the other spouse's W-2s.
A scanned W-2 can misread both Box b and Box c, so one employer reads as two.
For each employee with a positive Social Security credit or railroad bound,
re-read the EIN in Box b, the employer name in Box c, the employee in Box e, and the RRTA
compensation and Tier 1 tax where reported on every original W-2 the tie-out
names. This includes a W-2 whose RRTA compensation supports its employer's cap
even when it reports no Tier 1 tax. Correct any errors in the source records,
rebuild the ledger and recompute. When the original forms support distinct
employers, record `input.excess_ss_employers` as `reviewed` with the current
`parse_ledger.json` and each named W-2, and include every W-2 the refusal says
to keep. A W-2 the refusal says to re-parse has no source bytes for the
outcome to bind. If the corrected return has no Schedule 3 line 11 credit and
the tie-out clears the employer check, replace a stale outcome with
`not_applicable`, binding the corrected ledger and the W-2s reviewed.
[IRS Topic 608](https://www.irs.gov/taxtopics/tc608) · [RRB taxable Tier I compensation](https://www.rrb.gov/RERI_Chapter_5_Compensation_Tax_and_Benefit_Relationships)

### Step 9.5: Estimated-Tax Penalty (Form 2210 → line 38)

Reconcile federal payment sources before the first builder run. Use the
[IRS account payment history](https://www.irs.gov/payments/online-account-for-individuals),
payment confirmations, and the prior return for any applied overpayment. Use an
opaque local `payment_id` that maps to one source payment in private workpapers.
Store each row in `estimated_payments.federal` with its `tax_year` (the credited
return), `date` (effective ISO date), `person` (`primary`, `spouse` or `joint`),
`amount` (the confirmed share belonging on this return), and `kind`:

- `estimate` for 1040-ES payments. Reconcile the list to the expected count
  and total from the payment history and verified receipts. Retain independent
  payments of the same amount under distinct source references.
  For a payment dated after the fourth installment's due date (January 15 of
  the following year, or the next business day), set
  `late_credit_confirmed: true` only when the IRS account shows the payment
  credited to this return year as an estimated tax payment. The next year's
  first installment is due April 15, so a payment on that date is usually the
  next year's. When Schedule 3 line 10 is positive, every estimate dated in
  the following year needs `distinct_payment_confirmed: true` after confirming
  separate remittances, whatever its amount: line 31 already counts the
  extension payment.
- `carry_in` for a prior-year overpayment applied to this tax year. Reconcile
  the combined carry-in to `prior_year.estimated_payments_applied` (pre-filled
  from the prior return by rollover, then confirmed). If the previous return
  was paid in full before April 15, use April 15 of the current tax year. If
  the overpayment arose from a payment made after that date, use the date
  of that payment. Use the covered-year Form 2210 line 11 instructions for
  the effective date.
- `balance_due` for a reviewed payment already made with an early-filed balance-due
  return, using the covered-year Table 1 effective date. It affects Form
  2210 timing and the remaining remittance in the filing checklist. If there
  are multiple balance-due rows, or an estimate is dated after the third
  installment's due date (September 15, or the next business day), confirm
  each balance-due row represents a separate remittance, set
  `distinct_payment_confirmed: true` on every balance-due row, and record
  the postings in `federal_review.remittances` as described below.
  Record the reviewed federal extension payment in
  `form_1040.schedule_3_line_10_extension_payment` and include it in
  Form 1040 line 31. If line 31 includes payments besides excess Social
  Security, review line 10 and record zero when there was no extension
  payment before recording any balance-due rows. When line 10 is positive,
  verify each balance-due row is a separate remittance and mark it
  `not_extension_payment_confirmed: true`.
  For a positive line 10 on a return that is not joint in result.json meta
  and the profile alike, set
  `form_1040.schedule_3_line_10_joint_4868` to `true` or `false` after
  checking the original extension. If the extension was joint, record only
  the agreed share belonging to this return and set
  `form_1040.schedule_3_line_10_allocation_confirmed: true`.
  [2025 Form 4868 instructions](https://www.irs.gov/pub/irs-prior/f4868--2025.pdf)

For a separate return, include only the taxpayer's own amounts and confirmed
allocations from joint payments. Record `allocation_confirmed: true` on each
joint row after reviewing the division. Reconcile the carry-in to the share
belonging to this return and record how it was allocated in `answers.md`.
Save `estimated_payments.federal_review` with `tax_year`, `confirmed: true`,
`estimate_count`, and `estimate_total` from the independent review of posted
estimates. A legacy line 26 amount or an undated list needs source review.
With a documented zero estimate total, record count and total zero. A carry-in
requires review even for a taxpayer who made no estimates.

When two or more balance-due payments are recorded, or one is recorded
alongside an estimate dated after the third installment's due date, add a
`remittances` object to `federal_review`. Key it by `payment_id` and include
every balance-due row and every such estimate, and nothing else.
For each entry, independently verify its `kind` and credited `tax_year` against
the IRS posting, then record the reviewed effective `date`, `person`, and
`amount` attributable to this return. Assign a unique opaque local `source_ref`
to each posted transaction in private workpapers. Use only ASCII letters,
digits, hyphens, or underscores, with at most four digits in all, so that no
IRS confirmation, account or identity number can be recorded. Use the same
reference for all copies of a transaction.
The check treats upper- and lowercase references as equivalent. It catches a
reference used twice; it cannot tell whether the postings were reviewed.
If IRS history shows a remittance belongs to the next tax year's estimated
payments, remove its rows from this return's payment list and remove their
entries from `remittances`. Remove the `remittances` object once neither case
applies. Reconcile `estimate_count`, `estimate_total`, and
`flags.has_estimated_payments` to the corrected list for this return year.

Save the reviewed Form 2210 inputs in `estimated_payments.federal_2210` and rerun
`sh agents/lib/run.sh -m agents.lib.return_builder`. Include `method` as
`regular` when the toolkit's regular, even-withholding method applies, or
`irs_calculates` when the covered-year Form 2210 instructions allow the IRS to
figure the penalty and the taxpayer confirms that choice. Review Part II for
any required form or special method first. For `excluded_current_year_tax`, use
the amount included in Form 1040 line 24 that covered-year Form 2210 lines 1–2
exclude. For `schedule_3_refundable_credits`, record the qualifying Schedule 3
credits on Form 2210 line 3, leaving Schedule 3 line 11 in withholding. Record
zero for each field only after its review. For `regular`, record
`prior_year_tax` from the covered-year line 8 instructions, or set
`no_prior_year_return_confirmed: true` when no 12-month prior-year return was
filed; without either the penalty would be over-stated, so the builder refuses.
Confirm `filed_and_paid_by_jan31` for the §6654(h) fourth-installment exception
only after confirming timely filing and full payment, and record the payment as
a `balance_due` row: the builder refuses the exception unless those rows, dated
by January 31 (or the next business day), pay the return in full. The builder
persists the dated payment workpaper,
derives line 38, and recalculates settlement. The independent tie-out compares
the workpaper and both 1040 lines to those inputs before export.

For an older return with no federal payment activity and no federal review,
the existing `compute_form_2210()` call supplies the regular calculation.
For a manually built PFIC return, use `reviewed_payments` and
`form_2210_workpaper` in `agents.lib.tax_computations.federal.payments` with the
completed 1040 lines and the same reviewed profile and cache. Transfer
`payments.line_26` to line 26, the workpaper to `form_2210`, and its `line_38`
to line 38, then run the gates.

Inputs:
- `current_year_tax`: line 24 **minus ALL refundable credits** — EIC,
  refundable ACTC, refundable AOTC, net Premium Tax Credit, fuel credit
  (Form 4136), §1341 credit, refundable adoption credit (the Form 2210
  line 2/3 treatment; excess SS/RRTA is NOT here — it counts as withholding
  on line 6). NOT raw line 22. The result may be NEGATIVE (credits exceed
  tax) — pass it as-is; the de minimis test resolves it to no-penalty.
- `withholding`: line 25d **plus Schedule 3 line 11 excess SS/RRTA**
  (`schedule_3_line_11_excess_ss`) — Form 2210 line 6 treats the excess-SS
  special refund as withholding (IRC §31(b)), deemed evenly paid like the
  rest. Omitting it overstates the penalty and can trigger a Form 2210 that
  isn't due at all.
- `filing_status`, `tax_year` from the profile.
- `prior_year_zero_liability_confirmed`: pass `True` **only** when the
  composition below comes out to exactly $0 AND you have confirmed all THREE
  §6654(e)(2) preconditions with the user — the prior year covered a full 12
  months, the taxpayer had NO LIABILITY for it, and was a US citizen or
  resident throughout it. No liability means that year's Form 1040 TOTAL TAX
  line was $0, or that no return was required at all; it is NOT the
  composition below, which subtracts refundable credits and reaches $0 on a
  positive total tax ($500 of SE tax under a $2,000 EIC). That exception
  clears the whole year, so it is not taken from a figure that happens to
  equal zero. It does NOT require that a return was filed.
- `prior_year_return_filed_12_months_confirmed`: the SECOND route to a $0
  base, and an independent test — ask about it separately whenever the
  composition comes out to $0, including when the answer to the citizenship
  question above was "no". Pass `True` once the user confirms the prior year
  covered a full 12 months **and** a return was filed for it. That is
  §6654(d)(1)(B)'s closing text, the only thing standing between a taxpayer
  and the ordinary prior-year prong, and it asks nothing about citizenship or
  residency: 100%/110% of a $0 prior-year tax is $0, so the required annual
  payment is $0. Collapsing the two questions charged 90% of the current year
  to every $0-prior-year filer who could not affirm citizenship — a first-year
  green-card holder or dual-status filer with a full 12-month $0 return is
  covered, and was being told to pay.
  Left unconfirmed on BOTH, the engine DROPS the prior-year prong (the
  90%-of-current test stands alone), which overstates rather than clearing a
  penalty that attaches; record both answers in `answers.md`.
- `prior_year_tax`: the completed **pre-factor** prior-year tax composition
  under line 8 of the Form 2210 instructions for the COVERED year. Build it
  from that chart's enumerated income-tax and other-tax lines, exclusions, and
  refundable credits; raw Form 1040 line 24 minus credits is not sufficient.
  In particular, the chart conditionally excludes household employment taxes
  and can exclude §965 net tax, while admitting only named Schedule 2 items.
  Record the verified composition in `answers.md`; if it is not complete, pass
  `None` and leave the prior prong unresolved rather than infer it from the
  archive. `prior_year_agi` must come from **the same return figure 1 was
  composed from**, read off THAT year's own layout by the printed label:
  **Form 1040 line 11 holds AGI only from 2020 on**, and is 8b on 2019, 7
  on 2018, 37 on 2017. The number printed at line 11 on each of those is a
  small one — it reads as under the threshold and applies 100% where 110%
  is owed, the same tenth-low failure the amended-AGI trap below produces.
  Do NOT take it from the archived `line_11_agi` without confirming which
  return the archive holds: `/tax-amend` overwrites
  `archive/{year}/result.json` with the AMENDED return's figures, and
  §6654(d)(1)(B)(ii) reads the tax shown on the controlling return (the
  original, unless amended before that year's return was due). Pairing an
  original-return base with an amended AGI that crossed the
  $150,000/$75,000 threshold applies 100% where 110% is owed — the
  required annual payment comes out 10% low, on the filed return. Ask
  whether the prior return was amended and when; if the pair cannot be
  established from one return, pass `prior_year_agi=None` and take the
  flagged 100% factor rather than guessing.
  With no completed base, the calculation degrades to the 90%-of-current test
  — the prior-year harbor could only lower the requirement, so this never
  understates the amount needed for that remaining prong.
- The federal payment workpaper supplies the complete dated estimate,
  carry-in and early balance-due timeline. Withholding is modeled separately
  and spread evenly across due dates. For the legacy no-payment call, use an
  empty `estimated_payments` list.
- `underpayment_rates`: `federal.underpayment_rates` from tax_law JSON.

For the legacy no-payment call, act on the result as follows:
- `no_penalty` → `line_38_estimated_tax_penalty` = 0; omit the `form_2210`
  section; note the reason in answers.md. When the reason is the
  prior-year-zero exception, first CONFIRM its two preconditions with the
  user (the prior year covered a full 12 months AND the taxpayer was a US
  citizen/resident all year) — record the confirmation in answers.md before
  zeroing line 38.
- `penalty_computed` → write the penalty to `line_38_estimated_tax_penalty`
  and copy the result into the `form_2210` section. Then:
  Lines 37 and 35a then follow from it and are DERIVED — write line 38 and
  re-run `return_builder`; do not adjust either by hand. What it does, so you
  can explain it:
  - balance due: `line_37_amount_owed` = (line 24 − line 33) **+ line 38** —
    the 1040 line-37 instruction says to include the line 38 penalty in the
    line 37 entry, and tax software does the same, so `/tax-verify` compares
    like for like;
  - overpayment (line 34 > 0): **the refund is reduced** — line 35a = line 34 −
    line 38 − line 36 (a big January estimate can produce a refund at filing
    while Q1-Q3 still accrued a penalty); if the penalty exceeds the
    overpayment, the remainder becomes the line 37 balance due, from the same
    three figures rather than a second branch. Line 34 itself is taken BEFORE
    the penalty — it is the form's "amount overpaid", payments against tax.
- penalty applies but `penalty_computed` is false (rates unfetched or a quarter
  with accruing debt is missing) → keep
  line 38 at 0, include the `form_2210` section with its notes, and tell the
  user: fetch the §6621 quarterly rates via `/tax-setup`, or file without
  line 38 and let the IRS bill the penalty. Never guess a rate.
  An unchanged rate still needs its own quarter entry; neither an earlier nor
  a later cached rate covers a missing quarter. Debts paid before a missing
  quarter do not require that future rate. The quarter beginning April 1 after
  the tax year is never needed: the January quarter's rate also prices April
  1-15 (IRC §6621(b)(2)(B); Form 2210 instructions, Rate Period 4).
- Surface the Schedule AI note when income was concentrated late in the year
  (RSU vest, year-end sale) — the annualized method usually reduces the
  penalty but is manual.


