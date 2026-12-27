# tax-setup Step 4 — the tax law of New York and North Carolina

Read this only for a return of one of the two, from `tax-law-state.md`, whose rules bind every fetch here.

## Contents

- For NY
- For NC

---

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

**Go back to `tax-law-state.md`** for what follows it.
