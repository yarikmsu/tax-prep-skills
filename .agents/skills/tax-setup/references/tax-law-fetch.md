# tax-setup Step 4 — fetching and caching current tax law

The per-figure search list, cache-write schema and source-pinning rules for
`### 4. Fetch Current Tax Law`. Read this when you reach Step 4.

**The freshness contract in `../SKILL.md` binds every fetch below:** live web
results are required, and if web access is unavailable or cached-only you STOP
and ask the user to paste the current figures with their source URL. Never infer
a figure from a prior year.

For a validated California Form540NR plan, the selected filing state is CA
regardless of mailing address. Fetch the entire existing CA schema for the
covered year; part-year deductions, tax and AMT use these annual inputs.

## Contents

- Federal (IRS.gov)
- State (based on taxpayer's state)
- Exchange rates (if foreign income)
- Check for new tax legislation
- Before the year ends: a plan, not a return

---

**Start with the list of this person's figures.** It comes from the profile, so do not write your own:

```bash
sh agents/lib/run.sh agents/lib/tax_law_fetcher.py needed {year}
```

It prints the federal and California figures that this person's return can ask for and the cache does not have, with an
empty `value` and `source`. Fill both from the official page of the covered year and send the file with `set-many`
(below). Run it again until it prints `[]`. The entries below say where each figure stands and how to read it.

**Read its notes: they name what is not on the list.** It has no figures for the income tax of a state other than
California, for rented property, for Form 8962, 8621 or 8938. Nor does it have figures that concern only some people:
- `federal.underpayment_rates` and California's `underpayment_rates`, when too little was paid during the year;
- Medicare surcharges (`irmaa`), workplace plan limits and the credit for savers;
- the rate of a currency that the profile does not name;
- `state.sdi_rate`, for a person with two jobs or an SDI deduction.

Skip those that do not concern this person, also where `freshness` calls them empty.
**For a plan before the year ends** use the last section of this file instead: several figures of the list are not
published yet, and the plan reads others.

**Federal (IRS.gov):**
- Search: `"IRS {year} tax brackets married filing jointly"`
- Search: `"IRS {year} standard deduction"`
- Search: `"IRS {year} child tax credit amount"` — populate BOTH
  `child_tax_credit.amount_per_child` AND `child_tax_credit.refundable_limit`
  (the per-child ACTC cap, INDEXED — fetch it for the filing year rather than
  carrying one over; needed for the Schedule 8812 refundable split in
  `/tax-compute`)
- Search: `"IRS {year} section 199A QBI taxable income threshold"` — populate
  `federal.qbi_threshold` (`single`/`mfj`; above it Form 8995-A limits apply and
  `compute_qbi_deduction` flags `over_threshold`)
- Search: `"IRS {year} SALT deduction cap"` — populate `federal.salt_cap`
  (`amount`/`mfs_amount`): the year's §164(b)(7)(A) amount, the same for every
  filer — BEFORE the MAGI phasedown, never a filer's reduced cap, because
  `compute_schedule_a` in `/tax-compute` and `/tax-ptet` apply the phasedown
  per return and would reduce it twice. OBBBA's amount steps 101% a year by
  statute through TY2029, not by an inflation index, and reverts in TY2030.
  Both consumers refuse a cached amount that disagrees with the statutory
  schedule, allowing its nearest whole dollar (half up). Re-fetch an incorrect
  cap; if the law changed, update the engine's statutory schedule first.
- Search: `"IRS {year} HSA contribution limits"`
- Search: `"IRS {year} 401k contribution limit"`
- Search: `"IRS {year} IRA contribution limit phase out"`
- Search: `"IRS {year} social security wage base"`
- When a filer is 65 or older by year end, or blind, fetch
  `federal.additional_standard_deduction` with `set`: `married`, or
  `unmarried` for Single and head of household. It is one amount per box,
  "Aged or blind" in the IRS's inflation Revenue Procedure for the covered
  year, and it changes every year. /tax-project stops without it.
- When the income of the year can be under the last limit of Form 8880, fetch
  `federal.savers_credit` with `set`, as one block: `max_contribution` (line
  6), `rates` (line 9 as fractions, highest first) and `agi_limits` with three
  limits each for `mfj`, `hoh` and `other` (Single, MFS and QSS). The limits
  are in the IRS notice of the covered year's retirement plan limits (Notice
  2025-67 for 2026), which is out before the form. Until late in the year the
  form on irs.gov can still be last year's: read the year in its title. The
  planners then warn when a move crosses a step. Through 2026 only: from 2027
  the saver's match replaces this credit for 401(k) and IRA money.
- For current-year itemized gifts, fetch `federal.charitable_substantiation`.
  Get `acknowledgment_minimum` from the covered-year Schedule A instructions,
  and `form_8283_threshold` and `qualified_appraisal_threshold` from the
  covered-year Form 8283 instructions. Read `poor_condition_threshold`
  for clothing and household items and `vehicle_acknowledgment_threshold`
  for qualified vehicles from the covered year's IRS Publication 526.
  Pin the source for each figure independently.
- For each Form 8938 inventory verify the covered-year instructions for
  `federal.form_8938_thresholds`. Use `set` on both `year_end` and `any_time`
  in the applicable row (`mfj` or `single`, suffixed `_us` or `_foreign`).
  Pin the live source even when the figures equal the seed.
- When Form 8962 is required (`has_advance_premium_credit` or
  `claims_premium_tax_credit` is true), fetch
  `federal.premium_tax_credit.repayment_limitation_applies` from the covered
  year's Form 8962 instructions (`i8962--{year}.pdf`): `true` when line 28
  reads a Table 5 repayment limitation (TY2025), `false` when they say the
  limitation no longer applies (TY2026: "Repayment limitation for excess
  advance premium tax credit (APTC) eliminated"). Pin the instructions as the
  source. The return builder refuses an excess advance payment without it.
  When it is `true`, also fetch `federal.premium_tax_credit.repayment_limitations`
  from the same instructions' Table 5: `single` and `other` (any other filing
  status), each the three line 28 amounts in order (line 5 under 200, 200 to
  under 300, 300 to under 400). They are indexed: never carry them over.
  Fetch `federal.premium_tax_credit.poverty_lines.{contiguous,alaska,hawaii}`
  from the same instructions' Tables 1-1, 1-2 and 1-3 (TY2025 prints the 2024
  lines): `rows`, the eight amounts for a family of one to eight, and
  `each_additional`, the amount added for each person above eight.
- Search: `"IRS {year} capital gains tax brackets"` — populate
  `federal.capital_gains_rates.zero_pct_limit` and `fifteen_pct_limit` for ALL
  FOUR statuses (`single`, `mfj`, `mfs`, `hoh`; QSS reads `mfj`) from the Rev.
  Proc. §1(h) table: head of household has its own breakpoints and married
  filing separately is half of joint. A cache carrying only `single`/`mfj`
  makes the engine REFUSE to price preferential income for an HoH or MFS
  filer rather than use the single figure.
- Fetch `federal.tax_table` for every return from the covered year's Tax
  Table (Form 1040 instructions, or Publication 1040 `p1040--{year}.pdf`):
  Form 1040 line 16 uses it below its ceiling and the Tax Computation
  Worksheet from it up, so the return builder refuses a cache without the
  ceiling. Record `max_taxable_income`, the exclusive ceiling the line 16
  instructions print. Independently read the first "At least" amount on
  the covered-year Tax Computation Worksheet and pin it as
  `worksheet_min_income`. Never fill it by copying the ceiling. Stop and
  re-read both sources if they disagree, even when no table rows are needed.
  To correct one already written, `set` the whole `federal.tax_table` block:
  a single key would disagree with the other.
  Record `row_segments` exactly as printed: each run of
  rows of one width as `{over, not_over, row_width}`, each row "at least" its
  floor "but less than" its ceiling, from 0 up to the ceiling, including the
  narrower rows at the bottom of the table. Then copy `pinned_rows` from the
  printed table: `{at_least, less_than, single, mfj, mfs, hoh}`, all four
  columns in whole dollars: the first and the last row of every segment, so
  the table's very last row (the one just above its "or over" line) among
  them, and a few across the range. A boundary read in the wrong place asks
  for a row the table does not print: stop and re-read it. Write the
  brackets first: `set` refuses a pinned row the cached segments and brackets
  do not reproduce, column by column, which is how a misread width or another
  year's brackets is caught at fetch. Never carry the rows over from another
  year's cache; TY2026 needs its rows from the TY2026 table at season open.
- Search: `"Medicare IRMAA {year} income brackets Part B Part D"` — populate `federal.irmaa.tiers`
  (`single`/`mfj`/`mfs` lists of `{magi_threshold, annual_surcharge_per_person}`, annualizing the
  monthly Part B + Part D surcharge above the standard premium). `magi_threshold` is the
  figure CMS prints for the tier, never the first dollar past it: a tier applies above it
  and the top tier at it. From premium year 2019, fetch all five surcharge rows
  for unmarried/joint and the two separate-return rows, with the printed rounded
  thresholds (from 2028 the joint top tier may be a half-thousand). QSS/HOH use unmarried; MFS needs an explicit lived-apart answer.
  Optional; leave as `[]` if not relevant. `freshness` then stays INCOMPLETE
  on these tiers, and on `exchange_rates` for a person with no foreign income: a
  return that needs neither goes on. These are the named PREMIUM year's
  figures, read for income two years earlier. `/tax-project` and the
  single-year `/tax-roth-convert` ladder use the separate cache two years after
  the modeled income year. Unpublished premium-year law stays unmodeled.
- Search: `"IRS {year} AMT exemption amount phase out"` — populate `federal.amt`
  (`exemption` + `phaseout_start` by status, and `rate_28_breakpoint` — the
  26%→28% figure, published with the Rev. Proc. inflation adjustments;
  the MFS breakpoint is derived by halving, don't store it). Required for
  ISO exercisers — `compute_form_6251` hard-errors on an unfetched table.
  Leave `phaseout_rate` as `null` unless a source contradicts the built-in
  schedule (25% ≤TY2025, 50% from TY2026 per OBBBA §70107) — the statutory
  rate is coded, so a null is correct, not a gap. **TY2026+ staleness
  tripwire:** §70107 also RESETS the phase-out thresholds to the 2018 base
  (~$500K single / $1M MFJ, reindexed), so a TY2026 fetch that returns
  TY2025-magnitude `phaseout_start` values (~$626K single) is reading a stale
  source — re-search for the post-OBBBA figures.
- Search: `"IRS Schedule 1-A {year} tips overtime deduction limits"` — populate
  `federal.schedule_1a` (`tips_cap`, `overtime_cap` by single/mfj,
  `car_loan_cap`, `senior_amount_per_person`, and the three phase-out-start
  pairs: `tips_overtime_phaseout_start`, `car_loan_phaseout_start`,
  `senior_phaseout_start`). ONLY needed when the taxpayer has tips, overtime,
  car-loan interest, or is 65+ (TY2025-2028) — leave the block all-null
  otherwise (freshness does not nag; `compute_schedule_1a` hard-errors at the
  point of use if a figure is missing when actually needed). The phase-out
  MECHANICS ($100/$1,000, $200/$1,000, 6%) are coded, not fetched.
- Search: `"IRS §170(p) non-itemizer charitable deduction {year} amount"` —
  populate `federal.charitable_non_itemizer` (`amount` ~$1,000 non-joint,
  `joint_amount` ~$2,000 MFJ). Needed for a TY2026+ filer with cash charitable
  gifts, an itemizer included: the deduction can make the standard deduction
  the better choice, and `/tax-compute` and `/tax-project` both weigh it — leave
  all-null otherwise (freshness does not nag; `compute_charitable_non_itemizer`
  hard-errors at use if unfetched when actually needed).
- Search: `"IRS §70105 minimum QBI deduction {year} amount threshold"` —
  populate `federal.qbi_minimum` (`income_threshold` and `amount`, BOTH
  indexed — fetch both, and do not carry either over). ONLY needed for a TY2026+ filer with a small ACTIVE qualified
  trade — leave all-null otherwise (the minimum is taxpayer-favorable, so
  `compute_qbi_deduction` DEGRADES with a note rather than guessing).
- Search: `"IRS quarterly interest rates underpayment {year}"` (and `{year+1}`
  quarters as published) — populate `federal.underpayment_rates` as a list of
  `{"effective_from": "YYYY-MM-DD", "annual_rate": 0.08}` covering every §6621
  rate period. **Fetch scope — two consumers with DIFFERENT windows:**
  - `compute_form_2210` (estimated-tax penalty) accrues Apr 15 of {year} through
    Apr 15 of {year+1}.
  - `compute_underpayment_interest` (§6601/§6622 interest on a late-paid balance,
    M3) accrues from the {year+1} Apr-15 DUE DATE forward to the pay date — so an
    October extension filer needs the {year+1} Q2/Q3/Q4 quarters (Apr/Jul/Oct),
    which are BEYOND the 2210 window. Extend the fetch forward through the quarter
    containing the anticipated pay date whenever an extension is in play.

  The irs.gov quarterly interest-rate news releases are the source; record each
  under `_sources` (K2). Future quarters aren't published yet at setup time —
  both consumers refuse to guess: `compute_form_2210` degrades on missing periods,
  and `compute_underpayment_interest` reports interest only PARTIAL-through the
  last cached quarter with a loud note (never extrapolating the last rate across
  an unfetched quarter). `/tax-compute` and `/tax-extend` re-check at use.
- **ONLY when `has_pfic_taxable_event` is set** (an acknowledged PFIC §1291
  event on a fund held across prior years): Search `"highest individual federal
  income tax rate {Y}"` for EACH prior calendar year `Y` the fund was held (the
  span from `acquisition_date`'s year through `event_date`'s year, per
  `foreign_holdings_detail.holdings`) — populate `federal.historical_top_rate`
  as `{"{Y}": 0.37, ...}` (e.g. 37% for 2018-2025, 39.6% for 2013-2017, 35% for
  2003-2012 — verify + pin each year under `_sources`, K2). Each prior-PFIC-year
  excess-distribution slice is taxed at THAT year's top ordinary rate
  (§1291(c)(2)), not the taxpayer's bracket. **This fetch is REQUIRED to unblock
  the return:** `compute_pfic_1291` marks any prior year whose rate is absent
  `complete=False`, and the Step 12.7 tie-out gate then keeps the return blocked
  (fail-closed — never a guessed rate). Skip entirely for a first-year-only event
  (no prior PFIC year) and for every non-PFIC return (the table stays empty, which
  is the default — freshness does NOT nag).
  - **ALSO extend the `federal.underpayment_rates` (§6621) fetch BACKWARD** to
    cover the PFIC interest span: `compute_pfic_1291` runs §6621 interest from EACH
    prior PFIC year's UNEXTENDED return due date (≈ Apr 15 of Y+1) through the
    current return's due date, so the cache must include every §6621 quarter from
    the EARLIEST prior-PFIC-year due date onward — NOT just the current-year Form
    2210 window. For a 2022 allocation that means the 2023-Q2 rate (Apr 2023) and
    every quarter through the current due date. A missing opening quarter makes
    `compute_underpayment_interest` return incomplete → the fund `complete=False` →
    the return stays blocked. Search `"IRS quarterly interest rates underpayment
    {Y}"` for each such prior year and prepend those periods to
    `federal.underpayment_rates` (source-pin each). Historical §6621 rates are
    published and stable, so this is a one-time backfill.

**State (based on taxpayer's state):**
- **The `state` block is SINGLE-STATE, not multi-state**: `tax_law_<year>.json`
  holds only one state's rates/type/code at a time. If the taxpayer's
  `address.state` changes after this cache was fetched (a mid-interview
  correction, a move, or re-running `/tax-setup` for a different taxpayer in
  the same workspace by mistake), re-run this fetch step for the NEW state —
  a stale cache left over from a different state is internally consistent by
  itself and will otherwise pass freshness. `/tax-compute` step 10 hard-stops
  when `tax_law.state.code` doesn't match the validated `address.state`
  (round-4 finding E) rather than silently computing the wrong state's
  branch, but the fix at that point is to come back here and re-fetch.
- For CA, read every schedule heading on the covered-year Form 540 rate
  schedules. Save each complete band list to `state.brackets.x`,
  `state.brackets.y`, and `state.brackets.z`. Save the verified
  `state.bracket_schedule_by_status` map (single and mfs use x, mfj and
  qss use y, hoh uses z) with the same annual source. Refresh legacy flat
  lists from the source. A shared URL alone cannot identify a schedule, so
  `set` refuses a Schedule Y that is not twice X, or a Z that is X or Y.
- For CA: Search `"FTB California {year} tax brackets"`, `"California {year} standard deduction"`,
  and `"California SDI rate {year}"` → populate `state.sdi_rate`. Populate
  `state.sdi_wage_limit` ONLY for pre-2024 years (SB 951 removed the SDI wage
  ceiling from TY2024 — leave it null for 2024+, which correctly disables the
  excess-SDI credit in `/tax-compute`)
- For CA: Search `"FTB California {year} itemized deduction phaseout AGI threshold"`
  → populate `state.itemized_phaseout` (`single`/`mfj`/`hoh` AGI thresholds,
  indexed annually — R&TC §17077; FTB publishes them with the exemption
  credits). Unfetched → `compute_ca_itemized` skips the phase-out with a
  loud overstatement note for high-AGI itemizers.
- For CA: Fetch the covered year's **FTB 3514 instructions**. Record the first
  federal AGI that fails the Step 1 test as `state.caleitc.income_limit`.
  Record the maximum investment income still eligible under Worksheet 1 as
  `state.caleitc.investment_income_limit`. Pin the covered-year FTB 3514
  source with `set`. These two limits also screen Form 540NR.
- For **every CA return**, including without an ISO exercise: Search
  `"California Schedule P 540 {year} AMT exemption amount phase-out"` → populate
  `state.amt.exemption` and `state.amt.phaseout_start` (both keyed
  `single`/`mfj`/`mfs`/`hoh`, indexed annually — FTB publishes them in the
  Schedule P instructions). Record the URL under `_sources` (K2). Also fetch `state.amt.tmt_rate` and
  `state.amt.phaseout_rate` from that covered-year form; unindexed rates are
  not an exception to fetching. Unfetched HARD-ERRORS at compute for a
  CA return (never a guessed exemption that would zero the CA AMT).
- For a reviewed residential rental return, fetch every `federal.rental` field
  and separately `state.rental` for CA: `residential_recovery_years`,
  `macrs_first_year`, `minimum_active_ownership`, `phaseout_rate`,
  `special_allowance` and `phaseout_ceiling` for all five canonical filing
  statuses. Read covered-year IRS Pub527/Form8582 and FTB3885A/3801 instructions;
  confirm separate-spouse living-apart eligibility. Existing published-table
  depreciation users also need `gds_percentages` rows (`month`, complete
  recovery-age `rates` as fractions) from the covered-year authority; do not
  silently switch methods. Formula users may leave that table empty. Pin the
  federal block to the annual federal source and CA block to `state.CA`.
  An optional empty block is not a non-landlord's obligation; a rental return
  must fetch every used value, never carry prior-year figures by inference.
- For CA owner PTET credit/carryovers, fetch `state.ptet_credit.carryforward_years` and `.first_tax_year`
  from the covered-year FTB3804-CR instructions and source-pin it to CA. The first
  year includes eligible predecessor-regime carryovers; a successor statute
  does not restart the vintage clock. Read
  current FTB SB132 guidance for years from2026: the successor is R&TC17052.11,
  with a June-payment shortfall reduction; never apply the2025 sunset to2026.
  A new year still requires review of Form540 before enabling its builder.
- **For every CA return:** fetch Form 540 line 32's AGI Limitation Worksheet
  into `state.exemption_phaseout`: `threshold` and `band` keyed by all five
  statuses (`single`/`mfj`/`mfs`/`hoh`/`qss`), and `reduction_per_step`.
  Fetch the personal/blind/senior amount into `state.personal_exemption.amount`
  and the dependent amount into `state.dependent_exemption.amount`. These are
  required even when the taxpayer is below the threshold, and source-pinned
  to the filing year's Form 540 instructions. No missing block may retain
  the full exemption credit.
- **California pages.** Instructions are web pages:
  `https://www.ftb.ca.gov/forms/{year}/{year}-540-booklet.html`, and the same with
  `540-p-instructions`, `540-ca-instructions`, `540-es-instructions`,
  `5805-instructions` or `3514-booklet`. The tax table is
  `{year}-540-taxtable.pdf`. When a page refuses the agent's web reader, `curl`
  with a browser's user agent can get it.
- **For every CA return:** fetch Form 540's tax-table ceiling and published
  rows into `state.tax_table`. Include the actual row for the return's taxable
  income at/below the ceiling; use the fetched rate schedule above it. `min` is
  the printed lower figure and `max` the printed upper figure **plus 1**, because a
  row holds incomes below its `max`. The 2025 row "99,951 to 100,000" is
  `{"min": 99951, "max": 100001, "tax": {"single": 5736, "mfs": 5736, "mfj": 3068, "qss": 3068, "hoh": 3708}}`.
  Fetch
  line 113's per-status balance screen into
  `state.underpayment_screen.minimum_balance` and its percentage screen into
  `state.underpayment_screen.tax_fraction`. These are required fetched figures,
  never engine defaults. Source-pin the covered-year instructions.
- **CA FTB5805 regular method:** fetch the covered year's PartII/WorksheetII
  into `state.estimated_tax_safe_harbor`: prior-year shares (ordinary and high
  income), five-status prior-AGI thresholds and current-AGI override thresholds,
  four installment shares, legally rolled due dates, penalty end date and the
  effective early-filing/full-payment deadline, and Part II line 2's current-year
  share into `current_year_share` (the 90%, never line 113's 10% screen). Reuse
  `underpayment_screen.minimum_balance` for the minimum; all figures remain fetched.
  When a penalty needs pricing, fetch every R&TC19521 half-year actually used
  into `state.underpayment_rates` (`effective_from` January1/July1,
  `annual_rate`), including the following year through the penalty end.
  A missing successor never carries a rate forward. A published period spanning
  two half-years can supply both rows, with the source explicitly supporting
  both. Pin this schedule independently as `state.CA.underpayment_rates`;
  `--applies-to` accepts a calendar year or `YYYY-H1`/`YYYY-H2` for this pin.
  Keep the ordinary `state.CA` pin annual, including brackets and exemptions.
  Verify weekend/holiday treatment for the early-filing deadline rather than
  copying an unadjusted nominal date. Empty rates are permissible only when
  computation independently proves no priced days. Sources: the covered-year
  FTB5805/540-ES instructions and FTB interest/estimate-penalty rate schedule.
- **For every CA return:** fetch the Schedule CA/Publication 1001 fund asset
  qualification threshold into `state.schedule_ca.fund_asset_minimum` (a
  fraction). Verify the covered year and pin it under `state.CA`. The engine
  compares each quarter's qualifying assets against it; do not substitute an
  income allocation percentage or carry a prior year's rule forward.
- **Optional CA scenario/Roth planning:** fetch Box C screening
  ceilings into `state.amt_screening`: the limits for Form 540 line 17 under
  **Box C** in the Form 540 instructions (search the page for "Box C"), never the lower
  "total income" figures of line 61, which are the Schedule P exemptions. No filed
  return needs this block. Fetch all tax-table rows a sweep touches, without
  inferring a midpoint. These are independently year/source-pinned figures;
  see `docs/contributing/state-planning.md`. No covered form means unavailable
  state planning, even if a newer year's rate has been fetched.
- **For NY — the generic one-search fallback is NOT enough.**
  The validated IT203 filing plan also selects this entire NY schema regardless
  of mailing address. TY2025 IT203/IT360.1 additionally require live covered-year
  IT-203-I and IT-360.1-I source checks pinned in `_sources`; their household
  table and City schedules share the existing NY fields. Do not use IT-201's
  City tax table for the IT-360.1 part-year worksheet.
  A generic fetch of brackets and a standard deduction leaves the regimes that actually
  decide a New York return unset, and the block then reads as fetched. Maintained
  contract and sources: `docs/contributing/state-module-ny.md`.
  - Search `"New York State {year} tax rate schedules site:tax.ny.gov"` →
    populate `state.brackets`, keyed by **SCHEDULE** (`a`/`b`/`c`), not by
    filing status: Tax Law §601(a) covers married-filing-jointly AND the
    surviving spouse, §601(b) the head of household, §601(c) the single filer
    AND married-filing-separately. `state.bracket_schedule_by_status` already
    holds the mapping — do not re-derive it, and do not split the schedules
    per status: an empty schedule is a silent ZERO tax, not an error.
    **Record each band's published cumulative BASE as well as its rate and
    floor** (`{"rate", "min", "max", "base"}`). New York publishes the schedule
    as "base plus rate on the excess" and ROUNDS each base to the nearest
    dollar, so summing the bands disagrees with the form by cents at every
    step — and `/tax-verify` ties against software that uses the published
    schedule. `compute_ny_tax` refuses a band with no `base` rather than
    falling back to summation, because a fallback is a second answer that
    differs quietly.
  - Search `"New York {year} standard deduction site:tax.ny.gov"` →
    `state.standard_deduction`, which has **SIX** keys. `qss` equals `mfj` and
    `mfs` equals `single` today — those are the pairings, not differences to
    hunt for, and **MFS is the one most often guessed wrong** because it looks
    married. The key with no analogue is `single_dependent`: a single filer who
    CAN be claimed as a dependent on another federal return (IT-201 item C).
  - Search `"New York {year} tax computation worksheet IT-201 recapture base
    incremental benefit"` → `state.tax_table_benefit_recapture`. **This is the
    one that decides whether the return is right.** Fetch ALL of it:
    `entry_threshold` (one figure for every status), `phase_in_band`, the
    per-schedule `entry_tier` — whose FIRST worksheet phases up to a FLAT RATE
    on the whole taxable income rather than using a base and benefit, and whose
    rate differs by schedule — the per-schedule `tiers` — each
    `{taxable_income_over,
    taxable_income_not_over, recapture_base, incremental_benefit,
    nyagi_excess_over}` — and `full_recapture` for the top regime, where the
    whole taxable income is taxed at one rate with no schedule. The base and
    benefit amounts MOVE YEAR TO YEAR; they are not structural. Fetching only
    the entry threshold reproduces the first worksheet and **UNDER-states every
    return above the first tier**, which is the direction the bias rule calls a
    hard error. The governing statute is a RANGE — §601(d) through (d-7), each
    with its own year window — so cite the one whose window contains `{year}`.
  - Search `"New York {year} tax table site:tax.ny.gov"` → `state.tax_table`.
    The table and the schedule are different METHODS, selected on BOTH NYAGI
    and taxable income, and the table is the schedule evaluated at each row's
    MIDPOINT and rounded to the dollar — the row FLOOR is a dollar low. Record
    `max_taxable_income` (the table's top) AND `row_segments`, because the rows
    are NOT all the same width: the bottom of the table is narrower than the
    $50 it settles into. Each segment is `{over, not_over, row_width}` and they
    must span 0 up to the top. Using the schedule where the form says table is
    worth up to two dollars and runs BOTH ways, against an acceptance bar of
    one dollar a line — `compute_ny_tax` refuses rather than guessing a width.
    Then record `table_bases`: the bands where the TABLE is not built on the
    schedule's printed base but on the bands beneath it summed, UNROUNDED.
    Where those two bases differ only by cents, the departure moves just the
    rows whose rounding it tips, so a band's first row can agree while later
    ones do not — check EVERY row. For each band that starts below the table's
    top, in each column, compute each $50 row's midpoint tax on the printed
    base and on the summed one, both rounded half up, and read the table's
    figure. A band whose rows match the summed base wherever the two differ
    departs: enter `{"schedule", "min"}` — the band, never the figure, which
    the engine sums itself. A band whose rows match neither throughout is a
    misread; stop. Record `[]` when no band departs, because a missing key is
    "not fetched" and the return then carries a note that its table line may
    be a dollar off. Which bands depart is a fact about THIS year's table;
    never carry an entry over from a prior year's cache.
  - Search `"New York IT-196 itemized deduction limitation {year}"` →
    `state.itemized_reduction`, which holds **FOUR** mutually exclusive
    mechanisms by NYAGI band: a first reduction (per-status threshold, band,
    rate), a SECOND with its own threshold AND its own band, a flat plateau
    above those, and `charitable_only_threshold` marking where §615(f) stops
    entirely. Then `state.charitable_limit.tiers` for §615(g), each tier
    carrying `first_year`/`last_year` — a lapsed tier must be expressible as
    lapsed, or it reads as unfetched. Applying a reduction AND the charitable
    limit double-limits.
  - Search `"New York IT-201 dependent exemption amount {year}"` →
    `state.dependent_exemption.amount`. §616 states it and does not index it,
    so this is a CONFIRMATION; it is fetched anyway because a statutory figure
    may still be amended. **Watch for a source that returns 0**: post-TCJA IRC
    §151(d)(5) zeroes the FEDERAL exemption amount while §616 keys off the
    §151(c) ENTITLEMENT, which is why New York still allows one. NY grants no
    exemption for the taxpayer or spouse, which is why
    `personal_exemption.amount` ships as a declared 0 rather than a null.
  - Search `"New York State household credit table {year} site:tax.ny.gov"` →
    `state.credits.household.table`, which has **THREE** sub-tables and the
    grouping is NOT the one the rate schedules use: `single` alone, `mfs`
    alone, and `mfj_hoh_qss` together. MFS pairs with single for §601 and gets
    roughly HALF the credit here. It is keyed on **FEDERAL** adjusted gross
    income — IT-201 line 19, not line 33 — unlike every other threshold in this
    block. Record each band's `agi_over`/`agi_not_over` (a null `agi_over` is
    the lowest band, whose floor "could be 0 or a negative amount"), single's
    flat `amount`, and for the other two the full `by_exemptions` column list
    PLUS `each_additional`, the per-head increment ADDED to the last column for
    a larger household.
  - Search for each remaining NY credit on IT-201 → `state.credits`: the
    Empire State child credit, the child-and-dependent-care table, the EIC
    share of the federal credit, the real-property-tax credit, and the
    college-tuition credit's expense cap and maximum.
  - Search `"New York IT-225 instructions {year} filers do not enter"` →
    `state.it225.codes_not_valid_on_it201`. Record EVERY code an IT-201 filer
    may not carry, additions and subtractions and their pass-through `EA-`/`ES-`
    forms. New York DISALLOWS those modifications rather than adjusting them,
    so one on a return is a correction, not a rounding. Unfetched, the engine
    still totals the modifications and says loudly that it did not check them.
  - Search `"New York pension and annuity income exclusion {year}"` and
    `"New York 529 college savings deduction {year}"` → `state.subtractions`.
    The pension exclusion is **PER SPOUSE** with an age gate and no transfer of
    an unused part between spouses — a household figure cannot express it — and
    it sits on the IT-201 FACE, not on IT-225. The 529 deduction is keyed
    **married-joint against everybody else**, so `single` covers single,
    head-of-household, married-filing-separately and the surviving spouse;
    reading it with four status keys finds three absent.
  - **If the taxpayer is a New York City resident** (`nyc_resident`, or NY in
    the `residency` counts): search
    `"New York City {year} resident income tax rate schedule site:tax.ny.gov"`
    → `state.nyc_tax.brackets` (same three schedules, each band carrying
    `{min, max, rate, base}` with the PUBLISHED base, as the State's do) and set
    `applies`. Then the City's own TAX TABLE → `state.nyc_tax.tax_table`:
    `max_taxable_income` (the line-47 ceiling below which the table is used) and
    `row_segments`, recorded from the CITY table itself — its narrow bottom rows
    are not the State table's, and reusing those puts a small return in the
    wrong row. `compute_nyc_resident_tax` refuses without either. Check the
    City table's `table_bases` the State's way, row by row. The
    school tax credit is **TWO** credits: a fixed amount by status under an
    income ceiling, and a rate reduction that is its own bracket schedule.
    Also fetch the NYC household credit — tables 4, 5 and 6, with the SAME
    three-way status grouping and the SAME federal-AGI keying as the state's
    tables 1-3 — and the NYC EIC share. And record
    `state.mctmt.net_earnings_threshold_per_zone`: it is a CLIFF, not an
    exemption, so once a zone's earnings exceed it the WHOLE zone amount is
    taxed.
  - **If the taxpayer is a Yonkers resident or earns there**: search
    `"Yonkers resident income tax surcharge {year}"` and `"Yonkers nonresident
    earnings tax {year} exclusion"` → `state.yonkers_tax`. The resident
    surcharge is a rate on the STATE TAX, not on income. The nonresident
    earnings tax allows an EXCLUSION first, prorated by month for a part-year
    filer — omitting it OVER-states the tax — and is capped at what the
    resident surcharge would have been. Record `resident_surcharge_rate` from
    line n of the IT-201-I Yonkers worksheet, `nonresident_earnings_rate` from
    Form Y-203 line 6, and `nonresident_exclusion.table` from the TWELVE-month
    row of Y-203's exclusion table, as `{"over", "not_over", "exclusion"}`
    rows on line 3b with the top row's `not_over` null.
  - Leave `applies` NULL on either city block when not fetched: null and "no
    city tax" are different answers, exactly as `type` distinguishes them for
    the state.
  - **If the taxpayer has self-employment income in the MCTD**: search
    `"metropolitan commuter transportation mobility tax {year} self-employed
    zone rate threshold site:tax.ny.gov"` → `state.mctmt`. Two ZONES with
    different rates — geography, not income tiers — and the counties are
    already in the template. The threshold is **PER ZONE**, computed
    individually even on a joint return, and it is a **CLIFF**: once a zone's
    earnings exceed it the WHOLE zone amount is taxed, not the excess. **It
    changes for tax year 2026**, so confirm the page is current for `{year}`
    or a filer who owes nothing gets taxed.
  - Search `"New York estimated tax {year} 90% 100% 110% site:tax.ny.gov"` →
    `state.estimated_tax_safe_harbor`. The thresholds are keyed to **NEW YORK**
    AGI, not federal. Fetch `farmer_fisherman_share` (one January installment
    at a lower share) and `de_minimis` too — the de-minimis figure is NOT the
    federal one, and without it a compute reaches for the federal amount and
    wrongly clears a New York filer who owes. NY's installments are **equal
    quarters** — April, June, September, the following January — which is NOT
    California's 30/40/0/30, and one IT-2105 voucher covers NYS, NYC, Yonkers
    and MCTMT together. That schedule is structural and already in the template.
  - Search `"New York Paid Family Leave {year} employee contribution rate wage
    cap"` → `state.paid_family_leave`, and the disability-benefits employee
    rate → `state.disability_benefits`. **Both are year-aware on purpose**:
    the CA scar is that the SDI wage ceiling DISAPPEARED in TY2024, and a cap
    read as a constant mis-computed every later return.
- **For NC — the generic one-search fallback is NOT enough either.** Maintained
  contract and sources: `docs/contributing/state-module-nc.md` (fetched-law block).
  `set state` to the `create_state_template("NC")` output first, then each
  figure below. Every source is the North Carolina Department of Revenue
  (`ncdor.gov` — the D-401 instructions for `{year}` and its rate and
  estimated-tax pages) or the General Statutes on `ncleg.gov`, and **each page
  you cite must be the one that names the tax year `{year}`** — a statute page
  states the rule for every year, so read it for the subsection that covers
  `{year}`, and a prior year's D-401 is never a source for this year's figure.
  - Search `"North Carolina individual income tax rate {year} site:ncdor.gov"`
    → `set state.brackets '[{"rate": <rate>, "min": 0, "max": null}]'` — ONE
    band, a flat rate, with the top `max` null. **The rate is YEAR-GATED by
    G.S. 105-153.7**: subsection (a) names a rate per year ("In 2025 …",
    "After 2025 …") and (a1) cuts it further from TY2027 only when a revenue
    trigger is met, so neither the statute alone nor last year's cache settles
    it. Confirm the rate against BOTH the NCDOR page naming `{year}` and the
    G.S. 105-153.7 text on `ncleg.gov`; if they disagree, STOP and ask. Write
    the rate only once the page names the tax year: writing `state.brackets`
    into the `{year}` cache stamps `state.rate_tax_year` itself, and `set`
    refuses that field on its own — an attestation written apart from the
    rate could vouch for one carried over, which over-states.
  - Search `"North Carolina standard deduction {year} D-401 site:ncdor.gov"` →
    `state.standard_deduction`: `single`, `mfj`, `mfs`, `hoh` and `qss` (QSS
    equals MFJ on the chart — record it under its own key all the same), plus
    `state.standard_deduction.mfs_spouse_itemizes`, the amount for a
    married-filing-separately filer whose spouse itemizes (the chart's zero —
    G.S. 105-153.5(a)(1)).
  - Search `"North Carolina child deduction table {year} D-401 site:ncdor.gov"`
    → `state.child_deduction`, which has **THREE** tables, not one per status:
    `state.child_deduction.mfj_qss`, `state.child_deduction.hoh` and
    `state.child_deduction.single_mfs` (G.S. 105-153.5(a1)). Each is a list
    of `{"agi_up_to", "per_child"}` bands keyed on FEDERAL AGI, ascending; the
    bound is INCLUSIVE ("Up to X", "Over X - Up to Y" → `agi_up_to: Y`) and the
    top band's `agi_up_to` is `null`. `set` refuses a closed top, a band out
    of order, or a per-child amount that rises with AGI.
  - Search `"North Carolina Schedule A itemized deductions {year} D-401
    site:ncdor.gov"` → `state.itemized`: the Sch A line 2 real-estate-tax cap
    `state.itemized.real_estate_tax_cap.default` and its MFS figure
    `state.itemized.real_estate_tax_cap.mfs`; the line 4 combined
    mortgage-interest-plus-property-tax cap
    `state.itemized.mortgage_plus_property_tax_cap` (household-wide even for
    MFS — G.S. 105-153.5(a2)); the line 7 medical floor
    `state.itemized.medical_agi_floor_rate` (a decimal of federal AGI); and
    line 8's claim-of-right worksheet,
    `state.itemized.claim_of_right.repayment_threshold` and
    `state.itemized.claim_of_right.agi_rate`. North Carolina's Schedule A is
    independent of the federal election and has no income- or sales-tax line.
  - Search `"North Carolina IRC conformity date {year} site:ncleg.gov"` (G.S.
    105-228.90(b)(7)) and the D-401 Schedule S introduction →
    `set state.irc_conformity_date '"YYYY-MM-DD"'`, the date of the Code North
    Carolina reads for `{year}`. It decides whether a federal change reaches
    the NC return at all, and the General Assembly moves it by session law.
  - Search `"North Carolina estimated income tax {year} NC-40 site:ncdor.gov"`
    and G.S. 105-163.15 on `ncleg.gov` → `state.estimated_tax`:
    `state.estimated_tax.required_threshold` (the tax-due amount at which
    estimates are required), and the required-annual-payment shares as
    DECIMALS — `state.estimated_tax.current_year_rate`,
    `state.estimated_tax.prior_year_rate` and the farmer/fisherman
    `state.estimated_tax.farmer_rate`. North Carolina has NO high-income
    prior-year tier; do not carry the federal 110% over.
- **No-income-tax states (template `type: "none"` — FL):** do NOT search for
  income brackets; there are none, and an empty bracket list would keep the
  cache permanently INCOMPLETE. Record the pre-built FL template and fetch
  only its fetched fields:
  - FL: Search `"Florida general state sales and use tax rate {year}
    site:floridarevenue.com"` and confirm the authoritative DOR result is
    current/effective for `{year}` → `set state.sales_tax.state_rate` (decimal),
    with `--source` the general-rate page — the command pins it under
    `_sources["state.FL"]`. Then search
    `"Florida {county recorded in answers.md} county discretionary
    sales surtax rate {year} site:floridarevenue.com"` — use the county the
    taxpayer named in the Group 2 FL interview above (never infer it from the
    ZIP) → `set state.sales_tax.county_surtax_rate` (decimal, e.g. 0.01; 0.0 for
    no-surtax counties), with `--source` the county table/page — the command
    pins that one separately under `_sources["state.FL.county_surtax_rate"]`
    (the authoritative-host audit checks every source entry; `state.FL` remains
    the required state-block pin).
    If either current-year figure cannot be verified live, STOP under the
    freshness rule rather than retaining the template's `null`.
- **A territory (PR, VI, GU, AS, MP) is not a state: fetch NO state block.**
  The capability gate blocks it as `territory_resident`; an acknowledged one
  computes no state return, so a territory's own rates must never be cached
  as a `graduated_income` "state".
- **Generic income-tax estimates — adjustments and local obligations:** After
  fetching the state's base template, fetch its covered-year adjustment
  instructions and local-tax obligations from primary authorities. Use
  `create_state_modifications_template()` and `create_state_local_template()`
  from `agents.lib.tax_law_fetcher` through `sh agents/lib/run.sh`. Fill their
  complete reviewed lists, covered `tax_year`, and `coverage_confirmed: true`;
  write each whole block with the normal setter at `state.modifications` or
  `state.local`. They receive independent `state.<CODE>.modifications` and
  `state.<CODE>.local` source pins. Do not copy a prior-year list or attest one
  by changing its year. A verified empty list declares no adjustments or local
  obligations; absence declares neither. Rule and jurisdiction fields are
  specified in `docs/contributing/tax-law-cache.md`. All local methods remain
  manual without a dedicated module; recording a fetched rate does not add
  city return support. CA/NY/NC/WA retain their dedicated return paths.
- For other states: Search `"{state} {year} income tax rates"`. `type:
  "none"` (the FL pattern — a positive declaration, never an empty bracket
  list) may be assigned ONLY to a state on this closed allowlist: **AK, FL,
  NV, SD, TX, WY** — plus **TN, but only for tax_year >= 2021** (Hall
  income-tax repeal; a pre-2021 TN profile still owed the Hall tax on
  interest/dividends, so a pre-2021 TN return keeps the generic
  estimate/unmodeled path, never `type: "none"`). **Generate the block with
  `create_state_template(state, tax_year=year)` — do NOT hand-build it.**
  For AK/NV/SD/TX/WY (unconditionally) and TN (only when `tax_year >= 2021`)
  this now returns a MINIMAL none-template (round-3 finding D — code, name,
  `type: "none"`, `no_income_tax: True`, an affirmative note; deliberately
  NO `brackets`/`standard_deduction`/`sales_tax` keys, the `sales_tax` county-
  surtax block stays FL-only) instead of the generic type-less fallback, so
  the cache doesn't nag INCOMPLETE forever for fields the design never
  fetches. Passing `tax_year=None` (or omitting it) for TN falls back to the
  generic fallback — never guess `type: "none"` for TN without a resolvable
  year. Every other state — **regardless of what a web search claims** —
  keeps the generic estimate/unmodeled path (fetch brackets normally; if
  none are found, leave the state block as an unfetched generic block, NOT
  `type: "none"`).
  **WA is NEVER `type: "none"`**: WA is commonly (and misleadingly)
  described as having no income tax, but it levies a real capital-gains
  excise tax on long-term gains (RCW 82.87) — declaring WA `type: "none"`
  would silently zero that liability. Use `capital_gains_excise` with
  `state.brackets: []`. Fetch the covered year's `state.wa_capital_gains`
  COMPLETE block: `tax_year`, indexed `standard_deduction`, indexed
  `charitable_minimum`, indexed `charitable_cap`, and `rates` as min/max/rate
  bands with the final max null. Read DOR's capital-gains page and that year's
  tier notice live, confirming the named year; never extrapolate deductions.
  Write the whole block through the cache setter with its source and covered
  period, not a separate year attestation. Partial updates clear the year.
  Pin DOR and RCW 82.87 sources in `_sources`. TY2025 is the module's verified
  form year; other form years stop. **NH is excluded** pending confirmation that its repealed
  interest-and-dividends tax (RSA 77, repeal effective TY2025) leaves no
  residual filing obligation for every year this tool targets — NH keeps
  the estimate note until that's verified and its own module lands.
  This allowlist's single source of truth is
  `agents/lib/capabilities.py`'s `_NO_INCOME_TAX_STATES` set (plus its
  `_tn_hall_repealed`/`_TN_HALL_REPEAL_YEAR` TN year gate) — the two MUST
  be changed together; do not add a state here without adding it there
  (and vice versa).
- **PTET rate schedules when the taxpayer has K-1 income** (`has_k1_income`,
  for EACH state in `flags.k1_states` that is CA/NY/NJ — the K-1 ENTITY state,
  not the resident state): Search `"{state} pass-through entity tax PTET rate
  schedule {year}"` → populate `ptet.<STATE>` (top-level, keyed by entity
  state) as `{"schedule": [[lower, rate, base_tax], ...], "vintage": "<cite>"}`.
  The first bracket must start at `lower: 0`; CA is a single flat bracket
  (`[[0, 0.093, 0]]`), NY/NJ are graduated. Record the URL under `_sources` as
  `ptet.<STATE>`. Unfetched is NOT fatal — `/tax-ptet` falls back to its
  built-in statutory schedule with a LOUD unfetched-schedule warning naming the
  vintage (the NJ BAIT overhaul is the drift precedent); a corrupt block
  hard-errors. Fetch it so the price is version-controlled per year.

**Exchange rates (if foreign income):**
- Search: `"IRS yearly average exchange rate {year} {currency}"`

**Check for new tax legislation:**
- Search: `"federal tax law changes {year}"` to catch any mid-year legislation (like OBBBA for 2025)

**Write every figure with the ingest command — never edit `tax_law_{year}.json`
by hand.** The cache starts from the `create` command at the top of Step 4;
each fetched figure then goes in through:

```bash
sh agents/lib/run.sh agents/lib/tax_law_fetcher.py set <dotted.path> '<value as JSON>' --source '<authoritative URL>' --year {year}
```

**For a whole return use the list command: it is much faster.** Write the figures
that you read into one JSON file, outside the toolkit's folder, and send them together:

```bash
sh agents/lib/run.sh agents/lib/tax_law_fetcher.py set-many <figures.json> --year {year}
```

The file is a list, with the source of every figure beside it:
`[{"path": "federal.salt_cap.amount", "value": 40000, "source": "https://www.irs.gov/…"}, …]`.
A figure for another period also has `"applies_to"`. Each one goes through the checks below. A
refused row is named and the others are written; correct it and send **only the refused rows** again.
Write the empty state template first, with `set` as shown below, never in a list.

**A revenue procedure can be out of date for its own year.** Rev. Proc. 2024-40 prints a 2025 standard deduction that a later
law raised. Read the 2025 amount in the 2025 Form 1040 instructions, and compare every other amount of the year with its form.

For example `set federal.filing_statuses.mfj.standard_deduction 32200 --source
'https://www.irs.gov/pub/irs-drop/rp-25-32.pdf' --year {year}`, or a whole list:
`set federal.filing_statuses.mfj.brackets '[{"rate":0.10,"min":0,"max":24800}, …]'`.
The state block is written first from its template, then field by field:
`set state "$(sh agents/lib/run.sh agents/lib/tax_law_fetcher.py state {year} CA)" --source '<FTB URL>' --year {year}`,
then `set state.sdi_rate 0.012 --source '<EDD URL>' --year {year}`. The command
REFUSES, writing nothing, when the path is not in the schema, the value has the
wrong shape or is out of range (a rate above 1, a negative or ZERO amount — for an
indexed figure a zero is the unfetched state wearing a number — a bracket list
out of order, with a gap, or with a closed top bracket, any joint figure below
its single one, a whole block carrying fewer keys than the seed), the cache's
`tax_year` is not `--year`, or the source host is not authoritative — a refusal
is a wrong reading to fix, never a reason to open the file in an editor.
Brackets are half-open (each `min` equals the previous `max`); the IRS's "over
$11,925" reading, transcribed as `min` 11926, is normalised, not refused. The
last bracket's `max` is null. `--applies-to` names the period a figure covers
only for `historical_top_rate` (the calendar year in the key) and
`underpayment_rates` (a `YYYY-Qn` quarter, optional — the list dates itself);
for every other figure the period IS the tax year, and any other value is
refused at write time.

**The command pins and dates the block (H4 + E7).** Each `set` records the
`--source` URL under `_sources` keyed by block path — every fetched federal
rate/bracket block (`federal.filing_statuses`, `federal.capital_gains_rates`,
`federal.child_tax_credit`, `federal.amt`, `federal.salt_cap`,
`federal.qbi_threshold`, …), the single state block keyed by its **2-letter
code** (`state.CA`), `exchange_rates`, and `ptet.<STATE>` — the FIRST source a
block was read from, replaced only by a whole-block write — and writes the
retrieval time, applicable period and source under `_provenance`, keyed by the
FIGURE written (the block's pin for a whole-block write). `freshness` is per
block: the OLDEST entry under a pin dates the block, the OLDEST block decides,
and the report names it (`oldest_block`, `block_ages`), so re-fetching one
figure never re-dates its siblings. `freshness` also runs this command's
validation over the whole cache, so a figure hand-edited around the command
reads INCOMPLETE, never FRESH.
Use only PRIMARY sources accepted by
`tax_law_fetcher._source_host_authoritative` — any US-government `.gov` site
(irs.gov, ftb.ca.gov, edd.ca.gov, tax.ny.gov, nj.gov, ssa.gov, treasury.gov,
congress.gov, govinfo.gov) or its explicit non-`.gov` primary-authority
exceptions (`law.cornell.edu` and Florida DOR's `floridarevenue.com` today),
with an **https/http** URL. A blog or aggregator (smartasset, nerdwallet, a news
site) is NOT acceptable —
`tax_law_fetcher.check_freshness` reports a non-authoritative (or non-web)
recorded URL as **INCOMPLETE**, and a populated-but-unpinned fetched block as an
advisory. This is the chain-of-custody pin: an LLM-fetched bracket must trace to
a government source before it flows into a filed return.

**Before the year ends: a plan, not a return**

For `/tax-project` and the planners in the covered year, some state figures are not published yet, and
`freshness` lists them as empty. Do not search long for them, and never fill one from last year. Fetch what the
plan reads, and go on:

- **Federal:** brackets, standard deduction, capital gain breakpoints, the child credit, and `salt_cap`,
  `qbi_threshold`, `charitable_non_itemizer` or `savers_credit` where they can concern the user. IRS publishes these
  the autumn before the year. For any business income also `social_security.wage_base`: without it all of the profit
  is taxed as if no limit existed, with no error. For a filer who is 65 or blind, `additional_standard_deduction`.
- **Retirement limits** (IRS Notice for the year) and the HSA limits (IRS Rev. Proc. of the spring before).
- **California:** FTB publishes the year's brackets, standard deduction and exemption credits in the autumn, first in
  Tax News (`https://www.ftb.ca.gov/about-ftb/newsroom/tax-news/index.html` and its past issues). The Form 540
  booklet comes around the new year. The Form 540-ES page of the year can still show last year's amounts:
  check the year beside each one.
- **California exemption credit:** without the year's booklet the projection needs **last year's** credits, as Form
  540-ES directs. Without them its California tax reads high. Where `tax_law_{year-1}.json` does not exist
  in the workspace or its archive, run `create {year-1}`, then `set state` with the value of
  `create_state_template("CA", tax_year={year-1})`, and then `set` for
  `state.personal_exemption.amount`, `state.dependent_exemption.amount` and `state.exemption_phaseout`, each with
  `--year {year-1}` and last year's Form 540 booklet as the source. `create` replaces a whole file, so never run it on one that
  exists.
