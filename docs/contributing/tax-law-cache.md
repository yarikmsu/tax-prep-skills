# Reading `tax_law_<year>.json`

Relocated out of `AGENTS.md` §8 by Y5 (PR #113), which keeps the rules. The schema
itself is authoritative and §8 names where it lives; everything below is a map, and a
map goes stale in a way the schema cannot.

## Key paths

- `federal.filing_statuses.<single|mfj|mfs|hoh>.{brackets,standard_deduction}`
- `federal.capital_gains_rates.{zero_pct_limit,fifteen_pct_limit}`
- `federal.fbar_year_end_rates.<ISO>` — optional, one December 31 Treasury
  row per currency. Write `record_date` and positive `units_per_usd` together
  with `set`. The FBAR command divides each original maximum by that rate
  and tests the sum before rounding. USD needs no rate. Income conversions
  continue to use `exchange_rates`. See [Publication 5569](https://www.irs.gov/pub/irs-pdf/p5569.pdf)
  and [Treasury Fiscal Data](https://fiscaldata.treasury.gov/datasets/treasury-reporting-rates-exchange/).
- `federal.tax_table` — opt-in, outside `create_empty_tax_law` (the seed the
  freshness auditor's replay is pinned to); `cache_schema` adds it when present
  or written. `max_taxable_income` is the covered year's exclusive Tax Table
  ceiling. Read `worksheet_min_income` separately from the first row of the
  Tax Computation Worksheet. Both are required on every return, even above
  the table. For TY2025 see [Publication 1040, pages 13 and 14](https://www.irs.gov/pub/irs-prior/p1040--2025.pdf).
  The writer checks equality as soon as both readings are present. A
  truncated table can otherwise pass with a genuine printed end row.
  `row_segments` are
  `{over, not_over, row_width}` runs of rows, each row at least its floor but
  less than its ceiling, from 0 up to the ceiling in whole rows (TY2025: $5,
  $10, $25, then $50 from $3,000). `pinned_rows` are printed rows,
  `{at_least, less_than, single, mfj, mfs, hoh}` in whole dollars, at least one
  in every segment; a qualifying surviving spouse reads `mfj`. The cache writer
  and `return_builder` both run `tax_computations.check_tax_table`, which holds
  each pinned row to the segments and the cached brackets, column by column.
  The rows are required when line 15 less the qualified dividends and net
  capital gain is under the ceiling. Planning reads none of it.
- `federal.child_tax_credit.phase_out_start`
- `federal.additional_medicare_tax.threshold`
- `federal.niit.threshold`
- `federal.additional_standard_deduction.{married,unmarried}` — opt-in, added
  by `cache_schema` like `tax_table`, never seeded. What each box for age 65 or
  blindness adds to the standard deduction (§63(f)). `unmarried` is for Single
  and HoH; MFJ, MFS and QSS read `married`. The projection, the check of
  Form 1040 line 12 and the filing-law gate require it when a filer has a box.
- `federal.savers_credit.{max_contribution,rates,agi_limits.{mfj,hoh,other}}` —
  opt-in, added by `cache_schema`. The three steps of Form 8880, line 9: the
  highest income of each step, and its rate as a fraction. `other` is Single,
  MFS and QSS: a surviving spouse does not read the column of a couple. The
  limits are indexed. The block is written as a whole, and only through TY2026:
  the saver's match replaces the credit after that. The planners read it to name a step that a move crosses.
- `federal.student_loan_phaseout.{single,mfj}.{start,end}` — opt-in, added by
  `cache_schema`. The modified AGI over which the student loan interest of
  Schedule 1 line 21 shrinks, and where nothing is left (§221(b)(2)). `single`
  is every status but a joint return; a separate return gets no deduction. The
  engine takes line 21 as typed. The check of a software return reads the limits.
- `federal.educator_expenses.limit` and
  `federal.qualified_charitable_distribution.annual_limit` — opt-in, added by
  `cache_schema`. Schedule 1 line 11 for one educator (§62(d)(3)), and what one
  person can pay from an IRA to charities (§408(d)(8)(F)). Both are indexed. A
  return above $300 or $100,000 stops until the year's figure is fetched: no
  covered year has a lower one, so the two amounts can only ask too often.
- `federal.charitable_substantiation.{acknowledgment_minimum,form_8283_threshold,qualified_appraisal_threshold}`
  — amounts from the covered year's Schedule A and Form 8283 instructions.
  Required for current-year itemized gifts. The acknowledgment threshold is
  inclusive. Form 8283 and qualified appraisal requirements use amounts over
  their thresholds, subject to the applicable instructions.
  Within that block, `poor_condition_threshold` and
  `vehicle_acknowledgment_threshold` are separate Publication 526 figures.
  The filing gate requires each only for its applicable property class.
  The condition exception applies to a single item, independently of the
  amount claimed for the similar-property group.
- `federal.premium_tax_credit.repayment_limitation_applies` — opt-in, added by
  `cache_schema` like `tax_table`, never seeded. A boolean from the covered
  year's Form 8962 instructions: `true` where line 28 limits an excess advance
  credit repayment to Table 5 (TY2025), `false` where the limit does not apply
  (repealed for tax years beginning after 2025; the TY2026 form reserves lines
  28 and 29). The return builder and the filing-law gate require it when
  Form 8962 line 27 is positive.
- `federal.premium_tax_credit.repayment_limitations.{single,other}` — opt-in in
  the same block. Table 5's three line 28 amounts for single filers and for any
  other filing status, lowest household-income band first, whole dollars and
  strictly increasing (TY2025: 375/975/1,625 and 750/1,950/3,250). Indexed.
  Required, the filer's column only, where the limitation applies and line 27
  is positive. Line 28 is then line 5's band amount in that column, blank at
  400 and over; a higher amount or a blank inside a band passes only with
  `form_8962.line_28_pub_974_reason`, and a lower one never.
- `federal.premium_tax_credit.poverty_lines.{contiguous,alaska,hawaii}.{rows,each_additional}`
  — opt-in in the same block. Tables 1-1 to 1-3 of the covered year's Form 8962
  instructions (TY2025 prints the 2024 poverty lines): eight whole-dollar rows
  for a family of one to eight, strictly increasing, and the amount added per
  person above eight. Line 4 must equal the profile state's table at line 1:
  Alaska, Hawaii, or the 48 states and DC. Required with Table 5.
- `federal.irmaa.tiers.<single|mfj|mfs>` — a list of
  `{magi_threshold, annual_surcharge_per_person}`, each threshold the figure
  CMS prints. A tier applies ABOVE it, and from 2019 the top tier AT it
  (42 U.S.C. §1395r(i)(3)(C)), applied by the shared `federal/irmaa.py` reader.
  From premium year 2019 a populated unmarried/joint table needs all five
  surcharge rows, cohabiting MFS all two. Finite positive rows must increase
  strictly; rounded thresholds reject the old first-dollar spelling. Earlier
  ordinary tables have four rows and 2018 MFS has one. Frozen 2018/2019
  half-thousand boundaries are valid; indexed years use whole thousands.
  HOH/QSS use `single`; MFS requires explicit lived-apart evidence and otherwise
  uses `mfs`, never an unexamined unmarried default. The cache year names the
  premium year. `set` and the freshness audit apply the same year- and
  status-aware validator as the planning reader, including inside block writes.
  Projection and the single-year Roth ladder load the income-year-plus-two
  cache separately;
  current law is not a verified future-year estimate.
- `federal.salt_cap` — `{amount, mfs_amount}`
- `state.{brackets,standard_deduction}`
- `state.modifications` — optional `{tax_year, coverage_confirmed, rules}`.
  Each rule is `{id, description, direction}` with direction `add` or `subtract`.
  Ids are unique lower-case identifiers. Amounts are taxpayer worksheet outputs,
  held outside the law cache, and must answer every id exactly (zero included).
- `state.local` — optional `{tax_year, coverage_confirmed, jurisdictions}`.
  Each jurisdiction is `{id, name, form, tax_base, method, rate, brackets}`.
  Bases: `local_taxable_income`, `wages`, `state_tax`; methods: `rate`, `brackets`,
  `manual`. Rate methods need a fetched fraction and empty brackets; bracket
  methods need a fetched contiguous schedule and null rate; manual methods need
  null rate and empty brackets. Only income bases permit brackets. Generic
  routing names manual forms for applicable jurisdictions and computes no local
  liability. A dedicated module is required for that form's computation.
  Both optional blocks require a covered year and `coverage_confirmed: true`.
  An empty confirmed list is valid. Source pins are independently
  `state.<CODE>.modifications` and `state.<CODE>.local`; the setter accepts whole
  blocks only. Core scaffold output stays unchanged. Absence never certifies
  conformity or no local obligation. No rates or annual limits are seeded.
- `retirement_conformity.<STATE>.{tax_year,employee_401k,traditional_ira,hsa}` —
  optional planning matrix for all 50 states and DC. Each account is true,
  false or unfetched null, independently of the state's general conformity.
  Source pin `retirement_conformity.<STATE>`; write a whole year-matched row
  with the setter. Leaf edits invalidate the row's year. Unknown/unsupported
  treatment earns zero state savings with a visible note; no law is inferred
  from absence. Only a verified true, current-year, source-pinned entry earns
  a state saving. This optional matrix does not require every jurisdiction
  to be fetched for a single return.

## The keying is not uniform, and the wrong guess reads a real number

Residential rental returns opt into separate `federal.rental` and CA
`state.rental` blocks. Recovery life/MACRS starting year, active ownership,
special allowance, phaseout ceiling and rate are fetched; allowance/ceiling
use all five canonical statuses. `gds_percentages` contains month/age fraction
rows and may remain empty only for formula-method users. An established table
user requires the complete used row. Empty optional blocks do not burden
non-landlords. These are ordinary annual federal/state source pins, with no
multi-period exception. Scope and source handling: [rental-income.md](rental-income.md).

CA's `exemption_phaseout` is required for every return's Form 540 line 32.
Its `threshold` and `band` use all five statuses, with a shared
`reduction_per_step`; absent, partial or unfetched values block freshness.
`state.tax_table` and `state.amt` are also required for **every** CA return:
the checked Form 540 selects published table rows and runs Schedule P even
without an ISO exercise. AMT exemption/phaseout use single/mfj/mfs/hoh
(QSS maps to mfj). `underpayment_screen.minimum_balance` uses all five
statuses and `tax_fraction` is the fetched current-year annual-payment share.
`estimated_tax_safe_harbor` carries CA's prior-year shares, five-status prior-
AGI/current-AGI thresholds, installment shares and effective calendar dates;
these are fetched rather than defaults. `underpayment_rates` is a separate
January/July half-year schedule, pinned as `state.CA.underpayment_rates` with
calendar-year or `YYYY-H1`/`YYYY-H2` provenance. Only this sub-pin is multi-period;
`state.CA` remains annual. A successor half-year is never inferred from its
predecessor. Empty rates are permitted when the checked computation has no
priced days; uncovered days stop the penalty calculation.
`state.schedule_ca.fund_asset_minimum` is also fetched for the covered year,
from Schedule CA/Publication 1001. It is the fund asset-qualification fraction,
separate from each fund's income allocation percentages; missing law refuses
the checked builder even when a legacy cache otherwise looks complete.
`state.caleitc.income_limit` and `state.caleitc.investment_income_limit` come
from the covered year's FTB 3514 instructions and use the annual `state.CA`
pin. Federal AGI at the first limit or investment income above the second
rules out the California family credits. Missing limits leave the manual
review open, refuse a claimed credit at export and make the CA cache incomplete.
Only `amt_screening` remains optional scenario evidence, described in
[state-planning.md](state-planning.md). The CA standard deduction and itemized
phaseout retain their three-key grouping. The checked form contract is
[state-module-ca.md](state-module-ca.md).

An accessor that assumes four filing statuses everywhere does not fail — it silently
reads a key that exists for a DIFFERENT taxpayer, which is the shape AGENTS.md §4 calls
a hard error when it over-states.

| Block | Statuses it is keyed by |
|---|---|
| `filing_statuses`, `capital_gains_rates` | all four |
| `additional_medicare_tax.threshold`, `niit.threshold` | `single`, `mfj`, `mfs` |
| `child_tax_credit.phase_out_start`, `qbi_threshold` | `single`, `mfj` only |

For `qbi_threshold`, only MFJ uses `mfj`. All other statuses, including QSS, use `single` (see the [Form 8995 instructions](https://www.irs.gov/pub/irs-prior/i8995--2025.pdf)).

`filing_statuses` and `capital_gains_rates` have all four, and that is a fix rather than a fact: X1 found the breakpoints collapsing to `single`, which handed an MFS or HoH filer another taxpayer's 0%/15% limits. A test pins this sentence.

`irmaa.tiers` ships EMPTY, and §8 carries the obligation that follows. The degrade is
in the under-stating direction and banners itself, which is why an unfetched cache is a
loud gap rather than a silent wrong number.

## California rate schedules

The covered-year Form 540 rate schedules populate `state.brackets.x`,
`state.brackets.y` and `state.brackets.z`. Record the headings in
`state.bracket_schedule_by_status` with the same year's source. Single and
MFS use X, MFJ and QSS use Y, and HoH uses Z. A flat list needs a fresh
fetch because it carries no schedule identity. The receipt checks the
selected bands and the corresponding status mapping separately.

## New York's block is keyed by RATE SCHEDULE, not by filing status

`state.brackets` for New York is a DICT of §601 rate schedules — `a`, `b`, `c`. Three filing statuses share one
schedule and no status can be read off the bands themselves, so
`state.bracket_schedule_by_status` carries the mapping and is fetched beside them.

**A non-empty dict is TRUTHY**, so every `state.get("brackets") or []` gate passed a
New York cache straight through to code that iterates a list of dicts, where the
schedule KEYS arrive as strings. The one reader that knows both shapes is
`tax_computations.state_brackets_for_status`; a structural sweep forbids binding the
raw read anywhere else, while a boolean `if` stays fine.

Four more New York keys read wrong if they are audited as though they were California's:

- `tax_table_benefit_recapture` is **year-windowed** — §601's (d) subsections are each
  scoped to a range of years — and carries a per-schedule `entry_tier` and `tiers`, so
  a source that does not name the year window proves nothing about the figure.
- `tax_table` is a SEPARATE published method from the rate schedule, selected on BOTH
  NYAGI and taxable income, and its row widths are NOT constant at the bottom.
- `mctmt` has TWO ZONES carrying DIFFERENT rates, with a per-zone CLIFF threshold.
  Neither zone's rate stands in for the other's.
- `estimated_tax_safe_harbor` holds New York's OWN shares and thresholds, keyed to
  **New York** AGI. Verifying them against §6654 verifies the wrong statute.

`personal_exemption.amount` is **0 on purpose** — §616 grants an exemption for each one
allowed under IRC §151(c), the DEPENDENT subsection, and does not reference §151(b) —
so it is an affirmative declaration, not an unfetched field, and reporting it as one
fires on correct data.

## North Carolina's block: one band, three child tables

`state.brackets` for North Carolina is a LIST holding ONE band — a flat rate is a
one-band schedule, read for every status by `state_brackets_for_status`. The rate is set PER YEAR in G.S. 105-153.7, so `state.rate_tax_year`
is STAMPED by writing the brackets into that year's cache and is never `set` on its
own; the freshness audit refuses one that is not the cache's year: a carried-over
rate over-states once the statute cuts it.

`state.child_deduction` has THREE tables — `mfj_qss`, `hoh`, `single_mfs` — not one
per status, keyed on FEDERAL AGI, each band's `agi_up_to` an INCLUSIVE bound and the
top band's null. An accessor reading `qss` or `mfs` there finds nothing; map all five
statuses explicitly. `state.standard_deduction` has the five statuses plus
`mfs_spouse_itemizes`, the separate filer's amount when the spouse itemizes.

## Indexed per year, so a carried-over value goes stale silently

- `salt_cap` — not indexed, but it changes every year all the same, so it goes
  stale the same way. §164(b)(7) steps the cap: $40,000 for TY2025, $40,400 for TY2026,
  101% of the prior year through TY2029, then $10,000. The cache carries the
  amount BEFORE the per-return MAGI phasedown, which `tax_computations/federal/salt.py`
  applies for both the return's Schedule A and `/tax-ptet`. Both refuse a cached
  amount that differs from the schedule, allowing its nearest whole dollar
  (half up). `ptet._salt_cap` falls back when unfetched to that schedule, which
  is the STATUTE's own and not an
  inference — the section carries no inflation index, which is why AGENTS.md §2
  lists it as an enumerated exception rather than requiring a fetch. The published
  IRS figure must agree with that schedule before computation; a law change
  requires updating the schedule. Schedule A still requires a fetched amount.
- `child_tax_credit.refundable_limit` — the indexed per-child ACTC cap that
  `compute_child_tax_credit`'s refundable split requires.

## What is NOT in the cache

The statutory-fixed thresholds are hardcoded constants and live HERE, in one place:
the safe-harbor $150,000/$75,000, the ACTC $2,500 floor and its 15% rate, and the $500
ODC. AGENTS.md §8 used to carry the list and now points at this file — a FIGURE stated
in two files is two files to change when it moves, the failure §2 says has no
downstream check, and the instruction file keeps the ALARM rather than the list (§9).

They are constants on purpose: moving them into the cache would make an unindexed
figure look like one that needs fetching. Each is pinned to its engine constant by
test, which is the arrangement AGENTS.md §2's enumerated exceptions all ride on.
