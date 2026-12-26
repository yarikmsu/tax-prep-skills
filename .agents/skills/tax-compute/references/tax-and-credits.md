# tax-compute Steps 6-9.5 — tax, AMT, credits, other taxes and payments

Form 1040 lines 16-38. Read this when you reach Step 6, after taxable
income is final.

## Contents

- [Step 6: Compute Tax (Form 1040 Line 16)](#step-6-compute-tax-form-1040-line-16)
- [Step 6.5: AMT (Form 6251 → Schedule 2 line 2 → 1040 line 17)](#step-65-amt-form-6251-schedule-2-line-2-1040-line-17)
- [Step 7: Compute Credits (Form 1040 Lines 19-21)](#step-7-compute-credits-form-1040-lines-19-21)
- [Step 8: Compute Other Taxes (Form 1040 Line 23)](#step-8-compute-other-taxes-form-1040-line-23)
- [Step 9: Compute Payments and Result (Form 1040 Lines 25-37)](#step-9-compute-payments-and-result-form-1040-lines-25-37)
- [Step 9.5: Estimated-Tax Penalty (Form 2210 → line 38)](#step-95-estimated-tax-penalty-form-2210-line-38)

---

### Step 6: Compute Tax (Form 1040 Line 16)

**Line 16 is DERIVED — `agents/lib/return_builder.py` computed it when you ran
it at the end of Step 5.** Read it out of `result.json` and EXPLAIN it; do not
run the worksheet by hand and do not type the line. What follows is what the
builder does, so you can say which path it took and why, and so you can check
the inputs it read (line 15, line 3a, and Schedule D line 15) are the ones you
meant.

**The Tax Table.** Below `federal.tax_table.max_taxable_income` the builder
prices line 16, and each ordinary-tax line of the worksheets below on its own
amount, with the covered year's Tax Table: the printed row, which is the
brackets at its midpoint rounded half up to the dollar. From the ceiling up it
uses the Tax Computation Worksheet, which is the exact bracket tax. It refuses a
cache without both the ceiling and a matching `worksheet_min_income`
from the first worksheet row, and one without `row_segments` and `pinned_rows`
whenever line 15 less the qualified dividends and net capital gain is under it,
naming `/tax-setup`; a pinned row the cached brackets do not reproduce in the
filer's column refuses too. Planning skills keep exact brackets.

**Special-rate gains.** Line 16 may need the Schedule D Tax Worksheet when
Form 1099-DIV reports box 2b or 2d, Form 1099-B marks a collectibles sale, or
the taxpayer sold depreciated real property, received an installment payment on
such a sale, or received a K-1 or Form 2439 reporting unrecaptured section 1250
or 28% rate gain (the `sold_depreciated_real_property` answer covers all three).

*Computed.* The builder works the 28% Rate Gain Worksheet, the Unrecaptured
Section 1250 Gain Worksheet and the Schedule D Tax Worksheet itself
(`compute_rate_gain_lines`, `compute_schedule_d_tax_worksheet`) when it can
source every line they read: boxes 2b and 2d, `collectibles_long_term_gain` on
marked 1099-B sales, the Schedule D line 14 carryover and a line 7 loss. That
takes `sold_depreciated_real_property`, `has_k1_income` and `lives_abroad`
(Form 2555) answered false, no §1291 PFIC result, zero in the internal
`schedule_d` fields `line_11_1099b` and `line_12_not_reported`, and no Form
8949 Part II row with code Q. It writes Schedule D lines 18 and 19
(`schedule_d.line_18_28_rate_gain` and `line_19_unrecaptured_1250_gain`;
never type them) and line 16, pricing worksheet lines 44 and 46 with the Tax
Table below its ceiling. When Schedule A records investment interest on
a return with qualified dividends or a net capital gain, record Form 4952 line
4g in `schedule_a.form_4952_line_4g` (0 when nothing is elected) and line 4e,
or its dotted-line amount, in `form_4952_line_4e` beside a positive 4g: the
builder refuses line 16 without them, special-rate gains or not, and a positive
4g sends line 16 to the worksheet on any return, which the builder works. Line
4g may not exceed line 4b plus line 4e (the builder refuses 4g above 4e plus the
qualified dividends). The standard deduction does not excuse it: Form 4952 line
8 also reaches Schedule E and a business schedule. Leave
`schedule_d.tax_worksheet_tax` null; a recorded figure must be the computed one
or its whole-dollar rounding. Record `input.schedule_d_tax_worksheet` as
`computed` through `material_evidence`, with `result.json`,
`taxpayer_profile.json`, the covered-year law cache and `parse_ledger.json`.

*Reviewed.* On any other such return, review the covered-year Schedule D
instructions. Work the Schedule D Tax Worksheet
when required after netting the gains and losses. If the instructions direct
another line 16 method after netting, document that determination and work the
directed tax calculation. Enter the reviewed tax in `schedule_d.tax_worksheet_tax`
and rerun the builder to derive Form 1040 line 16. Record the reviewed
worksheet's Schedule D lines 18 and 19 in the same two fields, so the printed
Schedule D agrees with line 16; the builder checks only that each is an amount
to the cent, and line 16 never reads them. Record
`input.schedule_d_tax_worksheet` as `reviewed` through `material_evidence`,
with the worksheet, `result.json`, `taxpayer_profile.json`, the covered-year
law cache, `parse_ledger.json` and the source documents used. The builder
refuses a figure below the tax on line 15 less the qualified dividends and net
capital gain (the worksheet's line 18), or above the tax on line 15, each
figured as Form 1040 figures it (the Tax Table's row below its ceiling) and
allowing its whole-dollar rounding. A Form 2555 return's line 16 comes
from the Foreign Earned Income Tax Worksheet, so a filer living abroad keeps a
floor on exact brackets, with two table rows and a dollar of allowance, but not
the cap. Recompute dependent tax worksheets
from the updated line 16 and rerun the validation gates. While
the worksheet review is open, the ordinary calculation is provisional and
only a draft can be exported.
[2025 IRS Schedule D instructions](https://www.irs.gov/pub/irs-prior/i1040sd--2025.pdf)

**QDCG Tax Worksheet** (if qualified dividends or net capital gain > 0):

`compute_qdcg_tax()` from `agents/lib/tax_computations/`:
- taxable_income: Form 1040 line 15
- qualified_dividends: Form 1040 line 3a
- **net_ltcg: Schedule D line 15 (NET long-term, AFTER foreign losses)**
  ⚠️ CRITICAL: Use NET LTCG, not gross capital gain distributions
- brackets: from `tax_law_{year}.json`
- cg_zero_limit / cg_fifteen_limit: from `tax_law_{year}.json` at
  `federal.capital_gains_rates.{zero,fifteen}_pct_limit.<single|mfj|mfs|hoh>` — the
  FILER'S status key (QSS reads `mfj`); if that key is absent or null, **STOP** and
  run `/tax-setup` — never substitute another status's breakpoint (MFS's 15%
  breakpoint is half of joint, far below single's)

If no qualified dividends and no net capital gain: line 16 is `compute_regular_tax()` on line 15,
the Tax Table below its ceiling and the Tax Computation Worksheet (exact brackets) from it up.
The builder passes `tax_table` (`federal.tax_table`) to the worksheet as well, which prices its
lines 22 and 24 each on its own amount.

**PFIC §1291 — order matters (ordinary income BEFORE the tax calc; the add-on
AFTER):** if `form_8621_pfic` carries computed funds (Step for PFIC above), do
these IN ORDER:

**6a. In the INCOME phase (back at Steps 3-4, BEFORE AGI and every AGI/MAGI-gated
calc) — route the PFIC current-year ordinary income through GROSS INCOME, not
bolted onto line 15.** BOTH current-year ordinary components are ordinary income
this year and must be in GROSS income → line 9 total income → line 11 AGI so that
every AGI/MAGI-dependent item (NIIT/Form 8960 MAGI, taxable Social Security,
education credits, IRMAA, IRA-deduction phase-outs, etc.) sees them; adding them
only at line 15 leaves AGI pre-PFIC and those items understated:
   - `ordinary_income_current` = the EXCESS-distribution current-year allocation
     (from `compute_pfic_1291`) → **Schedule 1 line 8 other income** (Form 8621
     Part V current-year inclusion), which flows to line 9/line 11; and
   - `nonexcess_ordinary` = the NON-excess normal-dividend portion
     (`compute_pfic_excess_distribution`'s `ordinary_now`) → an **ordinary dividend
     (line 3b, NOT qualified)** — $0 for a disposition, but for a BELOW-THRESHOLD
     distribution the excess is $0 and this is the ENTIRE distribution. **ALWAYS
     record `nonexcess_ordinary` at its true value (> 0 for any nonzero
     distribution), even when the distribution was already reported on a parsed
     1099-DIV** — there is NO broker-reported all-zero exemption (an unverifiable
     "it's already in line 3b" claim let a foreign-statement distribution be omitted
     entirely; Codex round 27 retired it). The value flows through the line-9/11/15
     reconciliation, and the 1099-DIV parse-ledger tie-out then proves the income is
     actually on the return: if it's genuinely in a parsed 1099-DIV, line 3b (incl.
     it) ties the box-1a ledger; if it's a foreign statement not in any parsed doc,
     either line 3b omits it (→ line 9/11/15 fail the reconciliation) or line 3b
     includes it without a matching parsed doc (→ the box-1a parse-ledger fails).
   - **PFIC dividends are NEVER qualified (remove from line 3a).** Even the
     non-excess portion is ordinary income — it must NOT sit in line 3a (qualified
     dividends), or the QDCG worksheet applies the preferential rate and understates
     tax. If a broker reported the PFIC distribution as qualified (box 1b → line 3a),
     **REMOVE the full PFIC amount from line 3a while KEEPING it in line 3b** (still
     an ordinary dividend). Record the removed qualified amount in
     **`form_8621_pfic.reclassified_from_line_3a`** so the box-1b parse-ledger ties
     (the tie-out adds it back UNCAPPED — the income stays in line 3b, proven by the
     box-1a check, and recharacterizing qualified→ordinary only raises tax).
   - **1099-DIV EXCESS OVERLAP (avoid double-count).** If the distribution was
     parsed into line 3b and it has an EXCESS portion, **REMOVE the FULL excess from
     line 3b** (and line 3a if it was there) and record the **FULL amount removed** in
     **`form_8621_pfic.reclassified_from_line_3b`** — this is the entire excess
     distribution, NOT just its current-year allocation. (Under §1291 the excess is
     allocated across the holding period: only the current-year slice is
     `ordinary_income_current` on Schedule 1; the prior-year slices are taxed via the
     deferred-tax add-on, not reported as current income. So the amount removed from
     line 3b exceeds `ordinary_income_current` for a multi-year distribution.) The
     tie-out adds the full `reclassified_from_line_3b` back to the result-side
     ordinary-dividend total **UNCAPPED** — the box-1a ledger reflects the broker's
     full distribution, and that the excess was actually run through §1291 (not just
     erased) is verified by the per-fund recompute (the deferred-tax add-on must cover
     the recomputed prior-year tax). Set `reclassified_from_line_3b`/`_3a` to 0 when
     nothing was removed from that line.
   After AGI is rebuilt, record the COUNTERFACTUAL baselines (each recomputed
   WITHOUT the PFIC ordinary income, everything else held):
   `form_8621_pfic.line_9_regular_total_income`, `line_11_regular_agi`, and
   `line_15_regular_taxable_income`. Then the filed `form_1040.line_9_total_income`,
   `line_11_agi`, and `line_15_taxable_income` include the PFIC income AND any
   downstream effects. Record `total_ordinary_income_current` = Σ
   `ordinary_income_current`, `total_nonexcess_ordinary` = Σ `nonexcess_ordinary`,
   `line_15_pfic_ordinary_income` = their SUM. **The tie-out FAILS** unless those
   aggregates == the per-fund sums AND EACH of `form_1040.line_9_total_income`,
   `line_11_agi`, `line_15_taxable_income` **>=** its `*_regular_*` counterfactual +
   the PFIC ordinary income. Each must grow by AT LEAST the PFIC ordinary income
   (the >= — MORE is valid, since routing it through AGI can raise taxable Social
   Security or shrink AGI-limited items; an exact-equality check would wrongly
   reject a correctly-recomputed threshold return, and checking only line 15 would
   miss income bolted onto taxable income but absent from AGI). **Every computed
   fund MUST carry `total_1291_addon`, `ordinary_income_current`, AND
   `nonexcess_ordinary`** (0
   valid, but present).

**6b. Compute the QDCG/bracket regular tax on the AUGMENTED line 15** (which already
includes the PFIC ordinary income from 6a, and AGI/MAGI-dependent items already
recomputed), passing `tax_table=federal.tax_table` to `compute_qdcg_tax`, or calling
`compute_regular_tax(line_15, brackets, federal.tax_table)` when there is no
preferential income, so it is the Tax Table below its ceiling as Form 1040 requires;
the builder records this return out of scope and does not price it for you
→ this is `form_8621_pfic.line_16_regular_tax`, and it is ALSO
`form_1040.line_16_tax` **unchanged**: the §1291 deferred-tax/interest add-on does
NOT go on line 16. Then finish the return NORMALLY through the nonrefundable credits
(line 22) and the Schedule 2 Part II other taxes (line 23) to get the counterfactual
**`line_24_regular_total_tax`** = Form 1040 line 24 total tax computed WITHOUT the
§1291 add-on.

**6c. AFTER 6b — apply the §1291 add-on to TOTAL TAX (line 24), NOT line 16.** The
aggregate `total_1291_addon` (Σ funds' deferred tax at each prior PFIC year's top
rate + the §6621 interest charge) is an ADDITIONAL TAX added AFTER nonrefundable
credits: per the IRS Instructions for Form 8621 (Rev. Dec 2025, Part V line 16), the
deferred tax is entered to the LEFT of Form 1040 line 24 and the interest on Schedule
2 line 17p, or 19a on the 2026 form (→ Schedule 2 Part II → Form 1040 line 23 → line 24). **Do NOT add it to
line 16** — line 16 feeds the pre-credit base (line 22 = line 16 + line 17 − credits),
so a §1291 charge on line 16 would be reduced by the CTC and other nonrefundable
credits and UNDERSTATE the tax. Set **`form_1040.line_24_total_tax` =
`line_24_regular_total_tax` + the add-on**, and record `line_24_addon` = the add-on
and `line_24_with_addon` = the same `form_1040.line_24_total_tax`. **The tie-out
FAILS** unless, when `total_1291_addon` is nonzero: `total_1291_addon` == Σ funds'
`total_1291_addon` == `line_24_addon`, `form_1040.line_16_tax` == `line_16_regular_tax`
(the add-on is NOT on line 16), `line_24_regular_total_tax` + add-on ==
`form_1040.line_24_total_tax`, and `line_24_with_addon` == `form_1040.line_24_total_tax`.
(All §1291 figures are ≥ 0; a NEGATIVE or non-finite amount is malformed and also
FAILS — a loss disposition is a Schedule D capital loss, not a §1291 entry.)

### Step 6.5: AMT (Form 6251 → Schedule 2 line 2 → 1040 line 17)

Run `compute_form_6251()` **whenever the return itemizes, or ANY addback
input is nonzero** (`has_iso_exercise`, private-activity-bond interest, a
prior-year Form 8801 carryforward — the TMT is needed even when no AMT is
due this year). It is a cheap pure function returning $0 harmlessly — a
"looks unlikely" judgment call is how SALT-only AMT gets silently omitted
(post-OBBBA a $40K SALT deduction alone is a real trigger in the
$250-450K band). `return_builder --check` works it again when `form_6251`
was not filled, and refuses a return that owes it:

- Inputs: `taxable_income` = line 15 — **but when line 15 is $0 because
  deductions exceeded AGI, pass line 11 AGI minus line 14 deductions (a
  NEGATIVE number)** per the Form 6251 line 1 instructions; passing $0
  overstates AMTI by the shortfall; `regular_tax` = line 16 PLUS a Form 8962
  repayment (Schedule 2 line 1z) MINUS the
  Schedule 3 line 1 foreign tax credit; `amt_ftc` = that same FTC on the
  simplified path (the AMT FTC equals the regular FTC when no Form 1116 is
  required); `federal.amt` from tax_law JSON (exemption/phaseout_start by
  status — map QSS→mfj, HoH→single; `rate_28_breakpoint` is the single
  published figure, the function halves it for MFS). Pass `tax_year` (the
  return year) and `exemption_phaseout_rate` = `federal.amt.phaseout_rate`
  (usually `null` → the function applies the §55(d)(3) statutory rate: 25%
  through TY2025, **50% from TY2026** per OBBBA §70107). A TY2026 ISO
  exerciser in the phase-out range keeps too much exemption if `tax_year` is
  wrong — pass it explicitly, never default.
- Addback: `salt_deducted` (Schedule A line 7 = the salt_deductible figure,
  plus the foreign tax on line 6 under the `deduction` method)
  when itemizing, else `standard_deduction_taken` = line 12 — one or the
  other, never both.
- `iso_bargain_element`: **prefer the parsed Form 3921s** — /tax-parse
  records (box 4 FMV − box 3 strike) × box 5 shares per exercise under the
  `iso_bargain` ledger category for shares HELD past year-end (same-year
  sales are ordinary W-2 income, not an AMT adjustment). Sum those
  records; fall back to asking the user only when no 3921 was provided
  (record in answers.md). **Write the figure to
  `form_6251.iso_bargain_element`** — the Step 12.7 tie-out compares the
  ledger's iso_bargain records against this input echo, so a dropped 3921
  fails the gate instead of silently shrinking the AMT.
- **ISO shares from a PRIOR-year exercise sold this year:** include the
  NEGATIVE line 2k basis adjustment (regular gain − AMT gain, since the
  AMT basis is higher by the old spread) in `other_adjustments` — it
  lowers this year's TMT, which is exactly what frees the Form 8801
  credit. Ask whenever `prior_year.amt_credit_carryforward` > 0.
- **Taxable state tax refund** (`form_1040.taxable_state_refund`, Form 6251
  line 2b) and, when itemizing, `schedule_a.obbba_70111_reduction` (it is not
  made for AMT): include both as NEGATIVE amounts in `other_adjustments`.
- `senior_deduction`: the OBBBA Schedule 1-A line 37 enhanced senior
  deduction (TY2025+, per eligible spouse — take the amount from the covered
  year's Schedule 1-A instructions rather than from here) is NOT allowed for
  AMT — pass the amount claimed so it's added back to AMTI.
- Pass `qualified_dividends`/`net_ltcg` + the capital_gains_rates limits so
  Part III taxes them at 0/15/20 inside AMT.
- **Routing:** `amt` → Schedule 2 line 2 → line 3 → 1040 **line 17** (tax
  BEFORE credits), NOT line 23. These are the line numbers from TY2024; the
  TY2023 Schedule 2 printed the AMT on line 1 and the Form 8962 repayment on
  line 2. Schedule 2 line 3 also adds line 1z, whose line 1a is a Form 8962
  excess advance credit repayment (Step 9). This
  matters downstream: the CTC Credit Limit
  Worksheet A base in Step 7 is line 18 = line 16 + line 17 —
  omitting the AMT from it under-allows nonrefundable CTC and spills the
  difference into refundable ACTC. **`form_1040.line_17_schedule2_part1` and
  `line_18_tax_plus_schedule2` are DERIVED** from `form_6251.amt` and the
  `form_8962` repayment: write the AMT into `form_6251` and let
  `return_builder` place it. Until this slice the
  1040 had no line 17 field at all, so an AMT filer's line 22 and line 24 were
  the regular tax alone and the AMT never reached total tax. Copy the result into the `form_6251`
  section. **CA AMT is now computed** — a CA ISO exerciser's Schedule P (540)
  runs in the Step 10 California sub-steps (`compute_ca_schedule_p`), so the CA
  side is no longer a verify-in-software note.
- **Special-rate gains:** `compute_form_6251` prices every gain in Part III at
  15% or 20%. When Schedule D line 18 or 19, or `form_4952_line_4g`, is above
  zero, do not use its result: work Form 6251 in tax software, copy its
  figures (`amti`, `exemption_allowed`, `tmt`, `amt` and both Form 8801 carryforward fields)
  into `form_6251`, and record `input.amt` as `reviewed`. The filing package
  refuses `computed` and `not_applicable` there.
- **Form 8801 prior credit:** when `prior_year.amt_credit_carryforward` >
  0, run `compute_form_8801_credit(prior_carryforward, regular_tax, tmt,
  nonrefundable_credits)` where `nonrefundable_credits` = ALL nonrefundable
  credits claimed before it (line 19 CTC + Schedule 3 lines 1-4) — §53(c)
  nets them; passing 0 overstates the usable credit and understates tax.
  `credit_allowed` goes to Schedule 3 line 6b (→ line 20).
- **ALWAYS write `form_8801_carryforward_to_next_year`** whenever
  `compute_form_6251` ran = this year's `form_8801_carryforward` + (the
  8801 `carryforward_remaining` if a prior credit was used, else 0). This
  is NOT conditional on having a prior credit — a FIRST-year ISO exerciser
  is exactly who generates the credit, and /tax-rollover reads this field;
  leaving it unwritten forfeits the money permanently.

### Step 7: Compute Credits (Form 1040 Lines 19-21)

Lines 19 and 20 are yours; **line 21 is DERIVED**, and so are lines 22 and 24.
The Credit Limit Worksheet A base is line 18 — after Step 6.5 that is
`form_1040.line_16_tax` + `form_6251.amt`; the second builder pass records it as
`line_18_tax_plus_schedule2`. If the two disagree, the builder's is right and
the credit has to be recomputed against it.

**Child Tax Credit + ODC (Line 19) and refundable ACTC (Line 28):**
Use `compute_child_tax_credit()` — check OBBBA/current year amount from tax_law JSON.
Pass the full Schedule 8812 inputs, not just the child count:
- `num_other_dependents` — dependents NOT qualifying for CTC (17+, qualifying
  relatives) each earn the $500 nonrefundable ODC; the phase-out reduces the
  COMBINED CTC+ODC.
- `tax_liability` — the **Credit Limit Worksheet A amount**, NOT raw line 18:
  line 18 tax (= line 16 **+ line 17**, the Step 6.5 AMT plus any Form 8962
  repayment — both are part of the pre-credit base) MINUS the nonrefundable credits claimed
  before the CTC (Schedule 3 part I — FTC, dependent care, education,
  residential energy, etc.). Passing raw line 18 lets the CTC consume tax
  already used by earlier credits, overstating line 19 and suppressing the
  ACTC on line 28; omitting the AMT from line 18 does the reverse — it
  under-allows nonrefundable CTC and spills the difference into refundable
  ACTC.
- `earned_income` (wages + SE earnings) and `actc_limit_per_child`
  (`federal.child_tax_credit.refundable_limit` from tax_law JSON) → the result
  splits into `nonrefundable_used` (line 19) and `refundable_actc` (**line
  28**). Skipping this drops the refundable credit for families whose tax is
  smaller than the credit.
- If `actc_3plus_ss_alternative_not_modeled` is true, tell the user: with 3+
  children the Schedule 8812 SS-tax alternative can only INCREASE the ACTC — the
  computed figure may be understated; verify in tax software.

**Foreign Tax Credit (Line 20 via Schedule 3):**
Record the qualified payee statement total in
`form_1116_ftc.foreign_tax_paid_on_statements_usd` and the total foreign tax
paid in `foreign_tax_paid_usd`. Qualified payee statements are Form 1099-DIV,
Form 1099-INT, Schedule K-1 (Form 1041), Schedule K-3 (Form 1065 or 1120-S),
or a substitute statement for one. Always set `method` once the section
exists or the ledger records foreign tax paid; the tie-out refuses a
section without one:
- `form_1116`: complete the covered-year Form 1116.
- `simplified`: the §904(j) election. Use it only after confirming that all
  foreign-source income qualifies as passive and that all of it and its tax
  were reported on qualified payee statements. Set both corresponding
  `*_confirmed` fields. The foreign tax paid on those statements must be
  within the covered-year `foreign_tax_credit_simplified` limit: `max_mfj`
  for a joint return only, `max_single` for every other status, a surviving
  spouse included. The credit is the smaller of the creditable foreign tax
  and the regular tax: Form 1040 line 16 plus Schedule 2 line 1z, never the
  AMT.
- `deduction`: the foreign tax is an itemized deduction on Schedule A line 6.
- `not_claimed`: the return claims neither.

Only `form_1116` and `simplified` put a credit on Schedule 3 line 1. Only
`form_1116` may apply a carryover or create a carryforward, so record zero
for `carryover_applied_usd` and `carryforward_created_usd` under every other
method, and keep any earlier unused balances with their origin years.
Review creditability and reductions under the covered-year instructions.
Record the reviewed `ftc_allowed` in
`form_1040.schedule_3_line_1_foreign_tax_credit` and include it in line 20.

For Form 1116, complete `form_1116_ftc.review` with the `tax_year` and the
reviewed `line_18_base`, `line_18_adjustment` and `line_18`. The TY2025
base is Form 1040 line 11b less line 14 plus Schedule 1-A line 37, the
senior deduction in `schedule_1a.senior.allowed`, never the whole line 13b.
Review the worldwide qualified dividend and capital gain worksheet or
document the applicable adjustment exception; the adjustment can never
exceed Form 1040 line 3a plus a positive line 7. Record `line_20`, the
separate credits, and `line_34_boycott_reduction`. Line 20 is Form 1040
line 16 plus Schedule 2 line 1z and never includes the Form 6251 AMT.
Choose `method: checked` inside the review for the TY2025 ordinary
passive, general, or foreign branch calculation and record
`schedule_2_line_1z`. Use `method: external` inside the review for other
years or calculations requiring other lines or worksheets. Review those
forms against the instructions for the return year.

Record each separate `categories` entry with `basket` and a workspace
relative `source_ref` identifying the form or workpaper. Enter
`line_9_tax_paid`, `line_10_carryover_by_origin_year`,
`line_14_eligible_tax`, `line_17_foreign_income`, `line_23_limitation`,
and `line_24_credit`, plus `line_19_ratio` for the checked method. Review
Schedule B alongside the form. Record line 4 amounts as positive numbers
in `used_carryover_by_origin_year` and line 8 amounts in
`closing_carryforward_by_origin_year`, both keyed by four-digit origin year.
Use empty objects when there are no balances. Under either method,
Schedule B line 4 uses a carryover only against an excess limitation,
oldest origin year first, and the new carryforward is at most line 14 less
line 10 less line 23. Section 951A category income has no carryover in or
out. Reconcile the opening balances in `prior_year.imported_ftc_baskets`
using the prior Schedule B before applying them. Rollover carries them past a
simplified-election year unreduced, but not past a year that deducted foreign
tax, claimed none or recorded no method: its excess limitation still absorbed
them, so import that return's Schedule B. Sum amounts actually used in `carryover_applied_usd` and the
current-year closing balances in `carryforward_created_usd`. Attach the
reviewed worksheets for all categories and bind them, the result, profile,
and covered-year tax-law file to `input.form_1116_review` as `reviewed`.
[2025 Form 1116 instructions](https://www.irs.gov/pub/irs-prior/i1116--2025.pdf)
· [Schedule B instructions](https://www.irs.gov/instructions/i1116sb)

**Education credits (Form 8863 → Schedule 3 line 3 + 1040 line 29):**
When `flags.has_education_expenses` is true or the ledger has Form 1099-Q,
review the students' expenses and distributions. Use `compute_education_credits()`
for any credits claimed on this return.
0. **WHO may claim (the biggest Pub 970 trap — check FIRST):** qualified
   expenses count only for the taxpayer, spouse, or a dependent the taxpayer
   CLAIMS on this return (§25A(f)(1)(A)). A student who is claimed as a
   dependent claims NOTHING on their own return; expenses paid BY that
   dependent student are treated as paid by the claiming parent (§25A(g)(3));
   tuition paid for someone who is NOT a claimed dependent (e.g. a
   grandchild not claimed) earns $0. Confirm each 1098-T student's
   dependency status on THIS return before counting their expenses.
1. Settle step 2's AOTC facts first. Then, for each student with a
   1099-Q, call `agents.lib.tax_computations.compute_qtp_coordination`
   before computing Schedule 1 or AGI. For a household election comparison,
   use the same worksheet for every student and pass an empty
   `qtp_distributions` list for a student without a 1099-Q. Their
   `qtp_qualified_expenses` cover the reviewed postsecondary expenses
   before tax-free assistance, including the eligible credit expenses.
   Otherwise a student without a 1099-Q can keep a plain row with expenses
   net of tax-free assistance.
   Provide `qtp_qualified_expenses` and `credit_qualified_expenses` after
   refunds, `tax_free_assistance`, the `credit` that takes the expenses
   (`"AOTC"`, `"LLC"` or `None`),
   `credit_expenses_allocated` (what that credit takes into account),
   `credit_on_return` (whether THIS return claims it) and `aotc_eligible`
   from step 2. When the parents
   claim the credit and the student's own return reports the 1099-Q
   (Pub 970 Example 2), the student's row keeps the parents' credit and
   allocation with `credit_on_return: false`. Use the chosen credit's
   expense rules: the LLC includes course materials only when paid to the
   institution as a condition of enrollment. Allocate nothing a credit on
   this return cannot use: no credit on an MFS return or past the
   phase-out, and at most $10,000 of LLC expenses across the return. The
   tie-out refuses each, since an unused allocation taxes earnings for no
   credit. The allocation raises MAGI, so after step 3, if MAGI is past
   the phase-out, run this step again with no allocation.

   Give every 1099-Q as one entry in `qtp_distributions` with its ledger
   `doc_id`, `box_1`, `box_2`, `box_3`, `box_7_code` (the distribution code
   as a string, `"FMV"` when a Coverdell reports a value there, or `None`
   when blank; codes 2, 3, 5 and 6 and `"FMV"` are refused),
   `use: "postsecondary"`,
   `recipient` (`"beneficiary"` or `"account_owner"`) and explicit
   `recipient_on_return`. Keep all forms for a beneficiary in one row;
   nothing checks this. Record the whole output in `form_8863.students`
   with a unique local `student_id`, and pass that list unchanged to the
   credit computation below. Each student has one row, also without a
   1099-Q: when two or more are listed, every row needs its own
   `student_id`. The tie-out recomputes the tentative credits and line 29
   from the list for every return that claims a credit. Preserve the worksheet for recipients
   filing separately and tell them which earnings their own return must
   account for.

   A Coverdell ESA paid for postsecondary expenses, with boxes 2 and 3
   filled, joins the same row:
   Pub 970 Example 3 splits the AQEE between the two in proportion to
   the distributions, which the one fraction over all forms does. The
   worksheet takes postsecondary uses only. A K–12, §529(f) credentialing,
   loan repayment, rollover or Roth rollover 1099-Q fails the tie-out (the
   parse skill's 1099-Q section names the one skip it permits; the
   tie-out does not read skip reasons); for California, those uses also
   need the Schedule CA line 8z adjustment and FTB 3805P. Form 5329 Part II is due whenever taxable earnings are
   on this return, even when the scholarship or credit exception leaves
   no additional tax: record `input.other_taxes` with the worksheet and
   apply its Schedule 2 amount. When the student's distributions also
   exceed the gross QTP expenses, a California return sets
   `flags.ca_has_other_taxes` for the FTB 3805P gate.

   [Publication 970, chapter 7](https://www.irs.gov/pub/irs-prior/p970--2025.pdf) ·
   [2025 Schedule CA instructions](https://www.ftb.ca.gov/forms/2025/2025-540-ca-instructions.html) ·
   [2025 FTB 3805P instructions](https://www.ftb.ca.gov/forms/2025/2025-3805p-instructions.html)
2. Per student, assert the AOTC facts explicitly with the user: degree
   program, at least half-time for one academic period, within the first 4
   years, AOTC/Hope claimed fewer than 4 prior years, no felony drug
   conviction, student TIN issued by the return due date (§25A(i)(6)), the
   institution's EIN available (Form 8863 line 22), and no prior AOTC
   disallowance requiring Form 8862 → `aotc_eligible`. When false, review
   eligibility for the LLC. **A student with NO
   TIN gets NEITHER credit (§25A(g)(1)) — OMIT them from the students list
   entirely**, except that a student with a 1099-Q keeps the coordinated
   row with `credit: None`, since the tie-out matches every 1099-Q; don't
   pool them into the LLC; only the issued-AFTER-the-due-
   date timing rule is AOTC-specific (such a student, with a TIN by filing,
   may still take the LLC). **Lifetime-budget caveat:** §25A allows only
   4 AOTC years per student and the credit is ELECTIVE — in a low-expense
   year (e.g. freshman fall with $800 of tuition) claiming AOTC burns a
   lifetime year for a small credit. If the user defers, keep the confirmed
   eligibility and set the row's `credit` to `"LLC"`, or to `None` with
   zero `qualified_expenses`.
3. `magi` = AGI plus Form 2555 lines 45 and 50 (the foreign earned income and
   housing exclusions, and the foreign housing deduction), Form 4563 line 15
   and any excluded Puerto Rico income — Pub 970 Worksheets 2-1 and 3-1. The
   last two are for a bona fide resident of American Samoa or Puerto Rico, who
   is not `lives_abroad`.
   **QSS phases out on the SINGLE $80K-$90K range** (Form 8863 groups QSS
   with Single/HoH — not the usual QSS→MFJ mapping). MFS gets neither credit.
4. `tax_liability` = line 18 minus the Form 8863 Credit Limit Worksheet
   credits — Schedule 3 **lines 1, 2, 6d, and 6l** (FTC, dependent care,
   Schedule R elderly/disabled, Form 8978): in this pipeline the FTC plus
   any hand-computed Form 2441 / Schedule R / 8978 amounts (manual
   worksheets here, but the form still reserves their tax first). Record the
   available tax as `form_8863.credit_limit_worksheet` and the sum of the
   preceding credits as `form_8863.credit_limit_prior_credits`. Record zeros
   when either amount is zero.
5. Route the outputs: `nonrefundable_credit` → Schedule 3 line 3;
   `refundable_aotc` → **form_1040.line_29_refundable_aotc** (payments
   section — it pays out even at $0 tax and MUST be summed into
   line_33_total_payments); set the line 7 checkbox input
   `no_refundable_aotc` ONLY when the Form 8863 line 7 conditions hold —
   the age/support BRANCHES differ: (a) UNDER 18 at year end → condition
   met regardless of support; (b) exactly 18 → met only if earned income
   was LESS than half their own support; (c) 19-23 AND a full-time
   student → met only if earned income was LESS than half their own
   support (exactly half does NOT check the box — strict less-than);
   plus, in every branch, at least one living parent and not filing MFJ.
   A self-supporting 22-year-old student KEEPS the refundable 40%;
   checking the box on "student under 24" alone denies up to $1,000.
6. Write the `form_8863` section to result.json, retaining the students'
   coordinated worksheets. Record step 3's `magi` and set
   `no_refundable_aotc_checkbox` to step 5's answer: the tie-out
   recomputes the credit from them, refuses a `magi` below Form 1040
   line 11 whenever a credit shows, and refuses a Form 1040 line 20 that
   is less than the credit on Schedule 3 line 3 and the foreign tax
   credit together. Subtract Schedule 3 line 3
   from the CTC's Credit Limit Worksheet amount above.
7. For an election comparison, confirm `llc_eligible` per student and
   record `aotc_qualified_expenses` and `llc_qualified_expenses` for credits
   the student can use. Verify the claimant under step 0 even when the
   recorded election is no credit. For an eligible student with no
   recorded credit, set `credit_claimant_on_return` to whether this
   return could claim the candidate credit. Use each credit's separate expense
   rules before assistance. Where scholarship terms permit nonqualified
   spending, record a `scholarship` object. Its `flexible_total` is the
   amount available to elect, capped at actual reviewed nonqualified
   expenses paid during the year. Record the taxable amount already
   `included` and whether the student reports it on this return
   (`recipient_on_return`). Check that the taxable amount is in the
   recipient's income and the remaining scholarship is in
   `tax_free_assistance`. Leave the object absent if no optional election
   applies. In every state, answer whether another taxpayer can claim each
   filer (`ca_exemptions.primary_can_be_claimed`, plus
   `spouse_can_be_claimed` on a joint return): such a filer's standard
   deduction and Form 8615 tax move with education income, and the
   comparison does not price them. Complete the return before running the
   [education election comparison](#education-election-comparison).

**Dependent-care credit (Form 2441, `has_dependent_care`):** run
`compute_form_2441()` from `agents/lib/tax_computations/` (Schedule 3 line 6f
→ nonrefundable). Pass from `dependent_care_detail`: `qualifying_persons`,
`qualified_expenses`, `dependent_care_benefits` (= W-2 box 10 excluded), the
`taxpayer_student_disabled_months` / `spouse_student_disabled_months`, and
`lived_apart_exception`; plus `taxpayer_earned_income` / `spouse_earned_income`
(computed earned income), `agi`, `filing_status`, and `tax_liability` (the
Credit Limit Worksheet amount — it is NONREFUNDABLE). The GATES stay step 0:
only run it when `work_related_confirmed` and a qualifying person exist, and
confirm the provider name/TIN is on file (due diligence). MFS gets $0 unless
`lived_apart_exception`. Surface the notes (deemed-income both-spouses caveat,
DCB Part III, nonrefundable limit).

**Other credits:** energy/EV/etc. as applicable (manual worksheets — see the limitations manifest).

### Step 8: Compute Other Taxes (Form 1040 Line 23)

Calculate applicable Schedule 2 Part II taxes. **Run
`sh agents/lib/run.sh -m agents.lib.return_builder` when this step
is done** — the second pass settles lines 17, 18, 21, 22 and 24.

**Self-Employment Tax:**
When Schedule C applies, enter the checked total of every other Schedule 2
Part II tax in `schedule_se.inputs.remaining_other_taxes` and set
`other_taxes_exclude_se_tax: true`. Record a deliberate zero when applicable.
The builder calculates Schedule SE separately for each owner, from the
covered-year Social Security wage base and SE law cache. It applies the
Schedule SE line 4c threshold after the net-earnings factor, carries the tax to
Schedule 2 line 4, and derives Form 1040 line 23. Complete this review before
running the final gates. For a return without Schedule C, use the applicable
Schedule SE worksheet when preparing other self-employment tax by hand.

**Additional Medicare Tax (Form 8959):**
Use the covered-year Form 8959 instructions and the cached filing-status
threshold. When Schedule SE earnings and Medicare wages together exceed the
threshold, enter the reviewed Form 8959 wage inputs. Use all W-2 box 5 amounts,
Form 4137 line 6 and Form 8919 line 6. Record line 4 in
`form_8959_additional_medicare.line_4_total_medicare_wages` if the intake ledger
does not contain every W-2 box 5. Record any separately computed RRTA tax in
`line_17_rrta_additional_tax`, which is line 11 on the 2026 form. Exclude all Form 8959 tax from `schedule_se.inputs.remaining_other_taxes`
and confirm with `other_taxes_exclude_additional_medicare: true`. The builder
derives Part II from Schedule SE line 6 for each filer and Form 8959 line 4,
and carries Form 8959 line 18 through Schedule 2 line 11 to Form 1040 line 23.
The 2026 forms split that total: wages on Form 8959 line 12 to Schedule 2 line 17b,
self-employment on line 18 to Schedule 2 line 11. The sum on line 23 is the same.
It refuses a line 4 below the parsed box 5 amounts plus boxes 3 and 7 of any
W-2 without box 5, lines 2 and 3 below the Form 4137 and Form 8919 amounts on
Schedule SE, and a line 17 below the tax on listed RRTA compensation. A
computed Form 8959 the builder no longer derives is refused too; remove its
computed lines.
For wage-only returns, compute Form 8959 when the instructions require it.
[IRS Form 8959 instructions, TY2025](https://www.irs.gov/pub/irs-prior/i8959--2025.pdf)

For Form1040 line25c, use actual Additional Medicare withholding from the
covered-year Form8959 worksheet (TY2025 line24). Its net `over_withholding_credit`
is not the amount to copy to line25c. Keep the liability in the tax calculation
and claim the actual withholding once in payments.

**NIIT (Form 8960):**
If MAGI > threshold (from tax_law JSON): 3.8% on lesser of net investment income or excess MAGI.
Include 1099-MISC box8 substitute interest/dividend payments in the reviewed
NII input (Form8960 line7 under the [TY2025 instructions](https://www.irs.gov/instructions/i8960));
they are already ordinary Schedule1 income and must not be added to AGI again.
Do not include all MISC income, active business income or UI/PFL indiscriminately.
Confirm the covered year's Form8960 worksheet and deductible investment expenses.
Where they make line 12 differ from interest, dividends and line 7 added together, record line 12 in
`form_1040.form_8960_line_12_net_investment_income`.

The final `--check` compares lines 19, 23 and 28 with the profile's dependents, W-2 box 5 and the investment income, and
stops when a credit or a tax is missing or a credit is too large.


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
  It goes on Schedule 3 line 9: include it in `line_31_schedule3_part2`.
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


### Education election comparison

Run this optional comparison after the federal and state returns reconcile,
including the Form 1040 and state settlement lines and the parse tie-out.
Use reviewed [State Planning inputs](../../../../docs/contributing/state-planning.md)
to price state income changes. For California, verify Schedule CA conformity
for the particular scholarship and education distributions before confirming
the planning inputs. When taxable 529 earnings change for a New York return,
review the separate subtraction worksheet. [2025 New York IT-201 instructions,
line 30](https://www.tax.ny.gov/pdf/2025/inc/it201i_2025.pdf)

```bash
sh agents/lib/run.sh -m agents.lib.education_plan --result result.json --year <YEAR> --name education-plan
```

Show each household allocation's federal tax, refundable AOTC, state tax
and settlements separately. The table lists the 15 lowest combined
settlements, ranked or not, and the recorded election; the saved scenario
holds every candidate. Student numbers follow the order in
`form_8863.students`. Each credit is tried at its expense tiers ($2,000 and
$4,000 for the AOTC, the $10,000 LLC pool), at the expenses a 529 does not
pay, and at the scholarship inclusion that reaches each tier. Show the
report's notes with the table: an amount between two tiers can cost less
where a bracket boundary or the credit's phase-out falls between them, the
Tax Table can reorder close settlements, and an AOTC uses one of the
student's four years. Where a named limitation leaves the candidates unranked,
review the affected worksheets before comparing settlements. If the user
selects an election, record it through the education worksheet in step 1 and
recompute the full return and its filing checks.
