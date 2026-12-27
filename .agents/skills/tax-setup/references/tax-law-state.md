# tax-setup Step 4 — the state part of the tax law

Read this after the federal part in `tax-law-fetch.md`. Its rules bind every
fetch here: live web results, a primary source that names the year, and
the ingest command.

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
  and the EDD page `https://edd.ca.gov/en/payroll_taxes/rates_and_withholding/`
  → populate `state.sdi_rate` from the sentence that names `{year}`: the page
  begins with the newest year and lists the earlier ones below. Populate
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
  `{year}-540-taxtable.pdf`. The forms are PDFs in the same folder: `{year}-540.pdf`
  prints the exemption credits (lines 7 to 10), and `{year}-540-p.pdf` the AMT rate
  (tentative minimum tax line). `{year}-540-tax-rate-schedules.pdf` prints the brackets of every filing
  status, and is out before the booklet. When a page refuses the agent's web reader, `curl`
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
  Take the early-filing deadline as FTB prints it, January 31, also on a weekend:
  its pages for 2025 keep January 31, 2026, a Saturday, and Form 5805 says
  "before February 1". Only the installment dates move to the next business
  day. Empty rates are permissible only when
  computation independently proves no priced days. Sources: the covered-year
  FTB5805/540-ES instructions and FTB interest/estimate-penalty rate schedule.
- **For every CA return:** fetch the share of a fund's assets that must be in
  exempt bonds, from the Schedule CA (540) instructions (`{year}-540-ca-instructions.html`), into `state.schedule_ca.fund_asset_minimum` (a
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
- **For NY and NC:** the generic one-search fallback is NOT enough. Read `tax-law-ny-nc.md`, which holds every figure of the two.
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

