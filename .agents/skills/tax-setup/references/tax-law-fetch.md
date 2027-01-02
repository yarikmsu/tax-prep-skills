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
- State: **not in this file.** Read `tax-law-state.md` when the federal part is done.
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
(below). Run it again until it prints `[]`, or only figures that the state has not published yet: leave those empty and say
so. In the first weeks of the year the last section names where California's figures stand first. An IRS draft that names the year
(`irs.gov/pub/irs-dft/`) is a source until the final form is out: say that it is a draft. `freshness` names each such figure, and the return stays a draft, until you `set` it from the final form. The entries below say where each figure stands and how to read it.

**IRS papers have the year in the address:** `https://www.irs.gov/pub/irs-prior/{paper}--{year}.pdf`, for example
`f6251--2025.pdf` for a form, `i1040gi--2025.pdf` for instructions and `p590a--2025.pdf` for a publication. A page that is
not found usually means that the final paper of that year is not out yet.

**Read its notes: they name what is not on the list.** It has no figures for the income tax of a state other than
California, for rented property, for Form 8962, 8621 or 8938. Nor does it have figures that concern only some people:
- `federal.underpayment_rates` and California's `underpayment_rates`, when too little was paid during the year;
- Medicare surcharges (`irmaa`), the total limit of a workplace plan and the credit for savers;
- the rate of a currency that the profile does not name;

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
- Search: `"IRS {year} HSA contribution limits"`. The IRS Rev. Proc. of the year does not name the extra amount from age 55:
  read it in the Instructions for Form 8889 or Publication 969 (it is fixed by IRC 223(b)(3), not indexed)
- Search: `"IRS {year} 401k contribution limit"`
- Search: `"IRS {year} IRA contribution limit phase out"`
- Social Security wage base: Publication 15 of the year
  (`https://www.irs.gov/pub/irs-pdf/p15.pdf`, an earlier year
  `https://www.irs.gov/pub/irs-prior/p15--{year}.pdf`), or line 7 of the year's
  Schedule SE. Read the year on the page first: `irs-pdf` holds the newest edition,
  which is next year's Publication 15 in December and last year's Schedule SE for
  part of the year. ssa.gov can refuse an automated reader.
- When a filer is 65 or older by year end, or blind, fetch
  `federal.additional_standard_deduction` with `set`: `married`, or
  `unmarried` for Single and head of household. It is one amount per box,
  "Aged or blind" in the IRS's inflation Revenue Procedure for the covered
  year, and it changes every year. /tax-project stops without it.
- With student loan interest, the list names `federal.student_loan_phaseout`:
  the income where the deduction starts to shrink, and where it ends ("Interest
  on Education Loans" in the same Revenue Procedure).
- When a teacher deducts more than $300 of own expenses, fetch
  `federal.educator_expenses.limit`; when a person pays more than $100,000 from an
  IRA to charities, `federal.qualified_charitable_distribution.annual_limit`. Both
  are indexed: the first is in the same Revenue Procedure ("Certain Expenses of
  Elementary and Secondary School Teachers"), the second in the IRS notice of the
  year's retirement plan limits.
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
  For a plan before those instructions are out, use their draft
  (`https://www.irs.gov/pub/irs-dft/i8962--dft.pdf`) when it names the year.
- Search: `"IRS {year} capital gains tax brackets"` — populate
  `federal.capital_gains_rates.zero_pct_limit` and `fifteen_pct_limit` for ALL
  FOUR statuses (`single`, `mfj`, `mfs`, `hoh`; QSS reads `mfj`) from the Rev.
  Proc. §1(h) table: head of household has its own breakpoints and married
  filing separately is half of joint. A cache carrying only `single`/`mfj`
  makes the engine REFUSE to price preferential income for an HoH or MFS
  filer rather than use the single figure. The `needed` list names only this
  person's status, which is enough for the return.
- Fetch `federal.tax_table` for every return from the covered year's Tax
  Table (Form 1040 instructions, or Publication 1040 `p1040--{year}.pdf`):
  Form 1040 line 16 uses it below its ceiling and the Tax Computation
  Worksheet from it up, so the return builder refuses a cache without the
  ceiling. Record `max_taxable_income`, the exclusive ceiling the line 16
  instructions print. Independently read the first "At least" amount on
  the covered-year Tax Computation Worksheet and pin it as
  `worksheet_min_income`. Never fill it by copying the ceiling. Stop and
  re-read both sources if they disagree, even when no table rows are needed.
  Read the PDF with `sh agents/lib/run.sh agents/lib/parse_utils.py extract 'FILE'`:
  `pdftotext` mixes up the first rows and columns.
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

**Exchange rates (if foreign income):**
- Search: `"IRS yearly average exchange rate {year} {currency}"`
- Write the rate as the IRS table prints it: units of the currency for ONE dollar. An amount is DIVIDED by it. A bank or
  a news site often prints the other way round (dollars for one euro): that is 1 divided by this rate, so do not store it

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
`freshness` lists them as empty. Do not search long for them, and never fill one from last year. Run
`needed {year} --plan`: it lists the federal and California figures that a plan of this person reads, without those that
come after the year ends. `freshness {year} --plan` says in `this_plan` what is still missing, wrong or old. `federal.savers_credit` may stay empty when the income is clearly over the limits of Form 8880.
Fetch these, and go on:

- **Federal:** brackets, standard deduction, capital gain breakpoints, the child credit, and `salt_cap`,
  `qbi_threshold`, `charitable_non_itemizer` or `savers_credit` where they can concern the user. IRS publishes these
  the autumn before the year. For any business income also `social_security.wage_base`: without it all of the profit
  is taxed as if no limit existed, with no error. For a filer who is 65 or blind, `additional_standard_deduction`.
- **Retirement limits** (IRS Notice for the year) and the HSA limits (IRS Rev. Proc. of the spring before).
- **California:** FTB publishes the year's brackets, standard deduction and exemption credits in the autumn, first in
  Tax News (`https://www.ftb.ca.gov/about-ftb/newsroom/tax-news/index.html` and its past issues), and the brackets in
  `https://www.ftb.ca.gov/forms/{year}/{year}-540-tax-rate-schedules.pdf`. The Form 540
  booklet comes around the new year. The Form 540-ES page of the year can still show last year's amounts:
  check the year beside each one.
- **California's alternative minimum tax:** the rate is on Schedule P. While the year's form is not out, leave
  `state.amt.tmt_rate` empty: the report then says that this tax is not worked out. Say it too.
- **California exemption credit:** without the year's booklet the projection needs **last year's** credits, as Form
  540-ES directs. Without them its California tax reads high. Where `tax_law_{year-1}.json` does not exist
  in the workspace or its archive, run `create {year-1}`, then `set state` with what
  `sh agents/lib/run.sh agents/lib/tax_law_fetcher.py state {year-1} CA` prints, and then `set` for
  `state.personal_exemption.amount`, `state.dependent_exemption.amount`, `state.exemption_phaseout` and, for a person who
  itemizes, `state.itemized_phaseout` (the plan uses last year's income limit and says so), each with
  `--year {year-1}` and last year's Form 540 booklet as the source. `create` replaces a whole file, so never run it on one that
  exists.
