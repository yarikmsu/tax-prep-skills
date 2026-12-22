# tax-compute Steps 11-11.5 — international compliance and optimization discovery

FBAR / Form 8938 thresholds, then the six-category optimization sweep
that produces the opportunities table.

## Contents

- [Step 11: International Compliance](#step-11-international-compliance)
- [Step 11.5: Optimization Discovery Engine](#step-115-optimization-discovery-engine)

---

### Step 11: International Compliance

**FBAR check:**
- Only when the profile's `has_foreign_accounts` or
  `signature_authority_foreign_accounts` is true (ask if either is unanswered):
  follow `/tax-fbar` through Step 3, including signature authority and the
  confirmed inventory. Use `sh agents/lib/run.sh agents/lib/tax_law_fetcher.py fbar {year}`
  with December 31 Treasury rates. Copy its `required` verdict into
  `fbar_fincen_114.required` and `interest_detail.fbar_required`. Never use the
  income-tax annual average or decide from rounded amounts. Step 3 writes
  `"pending"` to both before it converts; after a failure leave that.

**Form 8938 check:**
Use `check_form_8938_required()` from `agents/lib/tax_computations/`:
- Record one row per specified foreign financial asset in
  `form_8938_fatca.accounts` with `owner` (`taxpayer`, `spouse`, `joint` with
  the spouse, or `joint_with_other` for a co-owner who is not the spouse or a
  spouse who is not a specified individual), `year_end_value_usd`,
  `max_value_usd`, `valuation_method` (`periodic_statement`,
  `year_end_value`, `reasonable_estimate`, `trust_distributions_plus_7520` or
  `distributions_received`) and
  `source`, the document the values come from. Resolve any missing or unknown
  one before running the screen, which refuses it, and retain the rows if the
  form is required.
- Set `form_8938_fatca.lives_abroad` to `flags.form_8938_abroad_test`, or to
  false when that is null and nobody on the return lives abroad (ask if it is
  null and someone does). Pass it as `lives_abroad`, with the cache's
  `federal.form_8938_thresholds`; the filing package refuses a null.
- Write the screen's `required` result, `true` or `false`, to
  `form_8938_fatca.required`. The filing package lists Form 8938 from it and
  refuses any other value.
- The screen returns two separate figures: `total_year_end` and `total_max`,
  what the threshold counts, and `reported_assets` and `reported_total_max`,
  what the form reports. A joint return counts a joint asset once; a separate
  return counts half of a `joint` asset toward the threshold, reports its whole
  value, and leaves the spouse's own assets to the spouse's return. Use those
  figures; never re-add the rows.
- Each `max_value_usd` is that asset's own maximum fair market value during
  the year (Treas. Reg. §1.6038D-5): an account's periodic statements, or an
  asset's value on the last day you held it when it is held outside an
  account, unless you know either does not reflect the maximum. A foreign trust
  interest of unknown fair market value is its distributions plus the section
  7520 value of the right to mandatory distributions; an estate, pension or
  deferred compensation interest of unknown value, its distributions. Record
  either as both the year-end and the maximum value: one last-day value that
  counts in both threshold tests. A trust interest of KNOWN value is a
  `reasonable_estimate` at that value, its maximum the higher of that value and
  the distributions-plus-7520 sum. Convert at the U.S. Treasury Bureau of
  the Fiscal Service rate for the last day of the tax year, or the rate on an
  annual or more frequent account statement, not the yearly average rates in
  `exchange_rates`. Never lower a maximum toward a combined figure. The
  screen's any-time test sums the counted maximums, a bound on the total on
  any one day: it can only say "required" where a day-by-day total would not.
- FBAR and Form 8938 differ in the assets, thresholds and joint-ownership rules
  they use, so their values are recorded separately

### Step 11.5: Optimization Discovery Engine

After computing the return, systematically check for missed optimization opportunities. For each item, compare the current return against what's possible:

**Category 1 — Deduction optimization:**
- Itemized vs standard deduction: compute itemized total (SALT up to the cap `compute_schedule_a` applies: `federal.salt_cap` from tax_law JSON is the year's amount before the phasedown — OBBBA RAISED it for TY2025-2029 with the base stepping up each year by statute, a phasedown on modified AGI above a high-income threshold, and a reversion in TY2030. No figure is written here: `compute_schedule_a` applies the phasedown from the return's modified AGI through `tax_computations/federal/salt.py`, the one place that decides the cap for the return and for `/tax-ptet`, and `/tax-review` carried a stale $10,000 in prose for as long as this row carried a number — plus mortgage interest, charitable, medical >7.5% AGI). Would itemizing save money?
- Charitable bunching: if charitable is close to tipping point, mention bunching strategy for next year
- Above-the-line deductions: student loan interest ($2,500 max — §221(b)(1), flat), educator expenses (the cap is INDEXED; take it from the covered year's Schedule 1 instructions), SE health insurance — all used?

**Category 2 — Credit optimization:**
- American Opportunity Tax Credit (AOTC) — up to $2,500, 40% refundable
- Lifetime Learning Credit — up to $2,000
- Saver's Credit — 10-50% of retirement contributions if AGI qualifies
- Energy credits: Residential Clean Energy (25D), Energy Efficient Home (25C) — **confirm for the COVERED YEAR whether each still applies and at what cap**; OBBBA moved several energy provisions' end dates, and a credit claimed after its termination is disallowed on examination
- EV credit: Clean Vehicle (30D), Previously Owned (25E) — same check: **confirm availability and cap for the covered year** before claiming either
- Dependent Care Credit (Form 2441) — verify current limits on the web if legislation changed
- Adoption Credit (Form 8839) — the per-child exclusion AND the OBBBA refundable portion are both INDEXED; take both from the covered year's instructions, and record which year's figures were used
- Premium Tax Credit (Form 8962) — if marketplace insurance. Required when advance credit was paid or the credit is claimed; with coverage and neither, ask whether the credit was worth claiming

**Category 3 — Retirement optimization:**
- 401(k) utilization: current deferral as % of max from `tax_law_{year}.json`. If `age_60_63`: use `catch_up_60_63` (supersedes `catch_up_50_plus`). If `age_50_plus` but NOT `age_60_63`: use `catch_up_50_plus`.
- IRA: room for contribution? Spousal IRA (IRC §219(c)) if spouse has low/no earned income?
- Roth IRA: income below phase-out? Direct contribution or backdoor needed?
- HSA: contribution at max (self-only / family limits from `tax_law_{year}.json` + catch-up from `hsa_limits.catch_up_55_plus` if 55+)?
- Mega backdoor Roth: if employer allows after-tax + in-service conversion

**Category 4 — Entity structure:**
- If Schedule C net profit > $50K (common heuristic — not from tax_law JSON): flag S-Corp election analysis opportunity (SE tax savings)
- If multiple Schedule Cs: consolidation opportunity?

**Category 5 — State optimization:**
- CA HSA: is the add-back computed correctly?
- State-specific credits: CA renter's credit ($60/$120), CA EITC, etc.
- Multi-state: any allocation or credit opportunities?

**Category 6 — Timing strategies:**
- Roth conversion window: if in lower bracket than expected future years
- Tax-loss harvesting: unrealized losses in brokerage accounts?
- Income deferral: if next year will be lower bracket (retirement, sabbatical, etc.)
- Estimated tax safe harbor: pay at least 90% of current year tax OR 100% of prior year tax (110% if prior year AGI >$150K MFJ / $75K MFS)

Output as a table:

```
## Optimization Opportunities Found

| # | Opportunity | Est. Savings | Action Required | Difficulty |
|---|------------|-------------|-----------------|------------|
| 1 | {description} | ${amount} | {what to do} | Easy/Medium/Hard |
...
```

Report each estimate against the current return. Identify opportunities that
are alternatives or use the same expenses and leave the estimates separate.

Only include opportunities where estimated savings > $50. Mark "Already optimized" items with ✅.

