---
name: tax-roth-convert
description: Model single-year Roth conversion ladders or reviewed multi-year plans, with individual IRA basis, explicit income and law assumptions, and separate federal, state and Medicare costs. Use when the user asks whether or how much to convert to a Roth, a conversion ladder across years, filling a bracket, or IRMAA. Planning-only.
license: Apache-2.0
---

# /tax-roth-convert — Roth Conversion Ladder Modeler

Sweeps Roth conversion amounts from `$0` to `--max` (default `$100,000`) in `--step`
increments (default `$5,000`), recomputing the **federal** tax effect of each rung and
reporting the marginal cost per dollar. A Roth conversion is taxable **ordinary income**,
modeled as an extra traditional-IRA distribution. The output flags exactly which rung
first trips each planning threshold:

- **LTCG bracket bumping** — conversion stacks under long-term gains / qualified
  dividends and pushes them over the 0%/15%/20% preferential breakpoints.
- **NIIT** — conversion lifts MAGI past the Net Investment Income Tax threshold, hitting
  existing investment income with the 3.8% surtax.
- **IRMAA** — conversion crosses a Medicare Part B/D premium surcharge tier (2-year
  lookback).

The absolute tax at each rung is **anchored** to your real `result.json` line 24 (same
contract as `/tax-scenario`) — only the marginal effect of the conversion is modeled.
Read-only with respect to the baseline: never modifies `result.json` or
`taxpayer_profile.json`. Reviewed full-year CA/NY/NC state/local liability can
be priced separately; follow `docs/contributing/state-planning.md` for the
covered-year inputs, retirement ownership/basis and named limitations.

## Prerequisites

These prerequisites describe the single-year sweep. The multi-year branch below
defines its own explicit annual income and law requirements.

- `result.json` with a computed `form_1040.line_24_total_tax`, `line_11_agi`
  (NIIT and Medicare MAGI are measured from it) and
  `line_12_standard_deduction` — the deduction the return took, standard or
  itemized, which the engine prices from and refuses without (else: run `/tax-compute`).
  **Before the return exists** (planning in December), start from the projection: run `/tax-project`
  step 8, then pass `--result projections/TY{year}_baseline.json` in every command below. The report
  says that it rests on a projection; keep that line whenever you quote a figure from it. California tax
  for a full-year resident comes from the projection's own calculation. Another state's is not priced: to see it,
  copy `projection_inputs.json` into `projections/`, add the amount to `other_income`, rework any reviewed AMT,
  foreign tax credit and Medicare blocks for the new income, and compare the state tax that `/tax-project` gives for the copy.
  Never save a baseline from that copy, or the amount is counted twice.
- `tax_law_{year}.json` (federal brackets, `niit`), with populated `federal.capital_gains_rates` (both `zero_pct_limit`
  and `fifteen_pct_limit` for the filing status) whenever the return has qualified
  dividends or a net long-term gain: the engine REFUSES to price that income at ordinary
  rates and names `/tax-setup` as the fix. A wages-only return runs without them.
- `taxpayer_profile.json` (for CTC-eligible dependent count).
- **For IRMAA flags:** the separate premium-year cache `tax_law_{year+2}.json`
  must have `federal.irmaa.lookback_years: 2` and the relevant
  `federal.irmaa.tiers.{single|mfj|mfs}` populated. If the file is missing or
  its table is empty, the ladder shows "IRMAA not modeled". If the file is there
  but cannot be used (unreadable, wrong year, no two-year lookback, an
  incomplete or invalid table, or an MFS profile without the lived-apart
  answer), the ladder stops when you enter a beneficiary. Without a
  beneficiary, it shows "IRMAA not modeled" and the reason. When the profile
  reports living abroad or territory residency, neither stop applies (see
  step 1).
  CMS publishes each table in the fall before its premium year, so the table
  for a conversion year comes out only in the fall of the next year. Until
  then the ladder shows "IRMAA not modeled". To fetch the table once it is out,
  follow the IRMAA steps of the `/tax-project` skill.
  Populated tables must be complete (five unmarried/joint rows, two cohabiting MFS
  rows from 2019), finite and increasing, with printed rounded boundaries;
  earlier years use their historical row counts and frozen boundaries.
  For MFS, ask and store the explicit boolean
  `taxpayer_profile.json.medicare_lived_apart_all_year`; no single-table default.
- **For Medicare premium cost:** give `--medicare-enrollees` and
  `--medicare-months` with one count from 1 to 12 per enrollee in the premium
  year. Confirm both parts with `--medicare-parts-b-and-d-confirmed` when an
  enrollee is present. Two enrollees require a joint lookback return. With
  zero enrollees, omit the month list; the premium cost is then $0. With a
  beneficiary entered and the table available, `result.json` must record line
  2a (0 when there is none). Without any `--medicare-*` option, the premium
  cost column shows "—" and a banner asks for the enrollment.
- **For Form 8606 basis pro-rata (optional):** pass `--ira-value` to dilute each rung's taxable conversion by the basis
  ratio. It is the sum of lines 6 to 8 of Form 8606: what all traditional, SEP and SIMPLE IRAs will hold on December 31, plus
  what was withdrawn or converted this year. Before December 31, start from today's balance, and add each payment and
  each rollover into these IRAs that will still come this year. Never add money that left for a rollover, a gift straight to
  charity (QCD), an HSA, or as a returned payment. Set `--max` to no more than these IRAs hold now: the ladder stops only at `--ira-value`.
  `--ira-basis` is line 14 of last year's Form 8606 plus the payments for this year, made by December 31, that are not deducted. On a joint return pass
  `--ira-owner primary|spouse`; the value and basis are only that person's traditional/SEP/SIMPLE pool. Without `--ira-basis`,
  the ladder takes the owner's opening basis from `prior_year.ira_basis_by_taxpayer` (legacy scalars follow the confirmed-owner
  migration rule), which holds no payment of this year. Without `--ira-value` it treats the full conversion as taxable (v1 default).

## Steps

### Engine preflight (HARD GATE — runs before every other step)

Run: `sh agents/lib/run.sh agents/lib/preflight.py`

- **Exit 0** — the engine is present and usable; continue. If the verdict says
  `OK, with N warning(s)`, show the user those lines first: the engine is fine,
  but something a later step needs is not — a missing package, or a workspace
  with no virtualenv — and it surfaces at first use instead of here.
- **Anything else — including the command failing because the file does not
  exist — STOP.** Do not parse, compute, or emit anything. Show the user the
  command's output and stop there.

The gates and computation this skill names are scripts under `agents/lib/`, a
sibling of `.agents/skills/` that does not travel with a copied skill — which
then still reads as a complete procedure while every script it names is absent.
So a failure to RUN this check IS the blocking condition, never a step to skip.

### Procedure

**Multi-year request:** after the same preflight, follow
[references/multi-year-plan.md](references/multi-year-plan.md) instead of the
single-year sweep below. The separate plan engine requires reviewed annual
assumptions, keeps individual basis/balances between years and prices Medicare
against the premium year two years later. Never substitute a hypothetical for
missing fetched law without the user's explicit plan selection.

0. **What could be converted?** Ask about money in a traditional, SEP or SIMPLE IRA, about old pre-tax 401(k) money, and
   about a new payment that would be converted at once. With none of these, say so and stop.
   - **Only old 401(k) money:** it can go to a Roth IRA if the plan pays it out; the plan's administrator says if and how.
     The ladder prices it as fully taxable. Leave out `--ira-value`: this money does not count in the IRA share below.
   - **A new payment converted at once (backdoor Roth):** `/tax-retirement` shows the room. Count the payment in both
     `--ira-value` and `--ira-basis`, and set `--max` to it. Without other money in such an IRA, only what the payment earned
     before the conversion is taxed. With other pre-tax money in one, most of the conversion can be taxable: show that before the
     person pays in. The return needs Form 8606.
     A conversion counts in the calendar year in which it is made, also when the payment is for last year: a payment made and
     converted in January to April belongs in the ladder of the new year.

1. **Validate prerequisites.** Confirm `result.json` (or the saved projection), `taxpayer_profile.json`, and
   `tax_law_{year}.json` exist. If `result.json` lacks a computed line 11, 12 or 24,
   stop and tell the user to run `/tax-compute`, or `/tax-project` step 8 before the return exists. Check that `tax_law_{year+2}.json`
   exists; if not, tell the user IRMAA will not be modeled. The ladder still shows
   Medicare MAGI, except when the profile reports living or moving abroad this
   year or claims the foreign earned income exclusion, leaves `lives_abroad`
   unanswered, or reports territory residency (by flag, address or domicile).
   In those cases Medicare MAGI must add back excluded income that the return
   does not record, so the Medicare MAGI column is blank. All of them except
   territory residency also turn NIIT off. With a beneficiary entered, a
   missing `lives_abroad` answer stops the ladder: ask the user for it.

2. **Pick the sweep.** Default `--max 100000 --step 5000`. Use a finer `--step` near a
   bracket the user cares about, or a larger `--max` for big conversions. The sweep is
   capped at 200 rungs.

3. **Compute.** Run:
   ```bash
   sh agents/lib/run.sh -m agents.lib.roth_ladder --result result.json --year {year} \
 --name {name} --max {max} --step {step} [--ira-value {balance} --ira-basis {basis}] --json
   ```
   Add `--ira-value` (and optionally `--ira-basis`) to apply the Form 8606 pro-rata rule so
   each rung's *taxable* conversion is diluted by the after-tax basis fraction.
   For two beneficiaries with 12 and 6 months of coverage, append
   `--medicare-enrollees 2 --medicare-months 12,6 --medicare-parts-b-and-d-confirmed`.
   This writes `scenarios/{name}.json` with owner-only permissions through
   `agents.lib.secure_fs` (default name `roth-ladder`) and emits the JSON report.

4. **Render.** Run the same command without `--json` to print the markdown report. Save it
   to `scenarios/{name}.md`, immediately run
   `sh agents/lib/run.sh -m agents.lib.secure_fs scenarios/{name}.md`, and present the ladder
   table (marginal rate per rung) and the "Threshold crossings" section so the user
   can pick a conversion amount that fills a bracket without spilling into the next
   penalty zone.

5. **Audit note.** Append one line to `answers.md` (NO dollar PII duplicated):
   ```
   ## Roth ladder "{name}" TY{year} — swept $0..{max} step {step}. Run {today}.
   ```
   Then run `sh agents/lib/run.sh -m agents.lib.secure_fs answers.md` in case the write
   replaced the file rather than preserving its existing permissions.

## How to read it
- **Marginal rate** column already reflects LTCG bracket bumping (the QDCG worksheet
  stacks the conversion under preferential income), so a jump in marginal rate at a rung
  with no flag usually means an ordinary-bracket step.
- **NIIT add** column is the incremental 3.8% surtax the conversion creates (baseline NIIT
  is already inside line 24); it caps once exposed investment income equals total NII.
- **Medicare premium cost** shows the change in the Part B and D surcharge
  from the zero-conversion rung for the entered enrollment months. The
  threshold section shows the annual change per beneficiary. The federal and
  combined income-tax columns exclude the premium cost.

## Caveats (v1)
- State/local liability requires reviewed `result.state_planning_inputs` and
  fetched covered-year law under `docs/contributing/state-planning.md`. A projection
  brings California's own start instead, and needs neither.
  Missing residency, retirement classification/basis, raw deduction or local
  answers are explicit asks (read `answers.md` in headless runs). Never fill
  missing evidence from template defaults or conformity metadata. An unavailable
  state verdict has null state/combined costs; present the named limitation.
  Federal cost/rate columns remain separate; combined liability excludes
  refundable credits, payments, use tax and penalties.
- Non-deductible IRA **basis** (Form 8606 pro-rata) is applied when `--ira-value` (and
  `--ira-basis`/profile basis) are supplied; otherwise the full conversion is taxable. Basis
  aggregates all traditional/SEP/SIMPLE IRAs (per IRS rules) and is per-individual.
- NIIT and Medicare MAGI start from Form 1040 line 11 and add each rung's change
  in AGI. Medicare MAGI also adds line 2a tax-exempt interest. When
  line 2a is not recorded, the ladder stops if a beneficiary is entered and the
  table is available; otherwise it warns that a tier can come sooner and the
  cost can be higher. Medicare MAGI does not add back excluded savings-bond
  interest (Form 8815), so for a Form 8815 filer it can read low.
  [SSA Medicare MAGI and lookback](https://secure.ssa.gov/POMS.NSF/LNX/0601101010)
- A return is refused when the recompute, with no conversion, does not reproduce its
  line 11, line 15 and self-employment tax: every bracket and limit would start from
  the wrong income. Run `/tax-compute` again; never edit a line to pass.
- A conversion that takes taxable income over `federal.qbi_threshold` can shrink the
  deduction for a business (Form 8995-A). Without `w2_wages`, `ubia` and `is_sstb` for
  the one business in `qbi_inputs.trades`, the ladder counts no wages, so the cost can
  read too high, and says so. A year that starts over the limit stops without them.
  Ask the user for them. A forecast year of a multi-year plan uses the wages of the
  business on the filed return. A K-1's deduction shrinks by the most it can.
- When line 10 holds adjustments beyond half the SE tax, a banner says
  they are held fixed. One that phases out as income rises (an IRA deduction,
  student-loan interest) makes the federal cost, MAGI and the Medicare cost
  higher than shown.
- A return with Marketplace coverage, or one that needs Form 8962 (advance
  credit or a credit claim for anyone in the tax family), needs a separate
  review. A taxable
  conversion can raise household income and reduce the premium tax credit. The
  ladder reports when the conversion could cost more for this reason.
  [IRS Form 8962 instructions](https://www.irs.gov/instructions/i8962)
- Social Security taxability is recomputed at each rung from confirmed
  `social_security_worksheet` inputs, required when benefits exist. Follow
  `docs/contributing/social-security-planning.md`; missing evidence is an
  explicit ask, including in headless runs. Lump-sum elections and combined
  IRA worksheets require separate reviewed modeling.
- Where the return's Schedule A recorded its `inputs` (AA23), every rung re-prices it
  at the rung's AGI, including election changes and the haircut after provisional
  QBI, all rungs or none. Missing inputs or a re-run refusal hold the whole ladder. Otherwise:
- The deduction is the return's own line 12, standard or itemized, held at the
  baseline. Two parts of an itemizer's deduction move with AGI and are not
  re-computed: the medical-expense floor, and for TY2025-2029 the SALT cap's phasedown
  on modified AGI (§164(b)(7)(B)). A conversion can cost more than shown; the output
  says so wherever either can move.
- HOH/QSS use unmarried IRMAA tiers. MFS living apart uses unmarried tiers;
  MFS living together requires the fetched separate-return table.
- **Binding charitable caps require confirmed classifications.** Complete
  Schedule A inputs re-price the AGI cap only when
  `schedule_a.charitable_limits_confirmed` is true, confirming public-charity
  cash and appreciated-property noncash gifts. Otherwise the tool refuses
  an AGI change; re-run `/tax-compute` to record the classifications.
- A planning estimate, not a filed return.

## Security & safety
- Writes ONLY under `scenarios/`; a path guard (reused from `/tax-scenario`) refuses any
  other target and never overwrites `result.json` / `taxpayer_profile.json`.
- Scenario names are validated to a single safe path segment (no `/`, `\`, `..`, leading dot).
- `scenarios/` is gitignored — ladder files hold financial figures.
- Restrict every manually written file with `agents.lib.secure_fs`; the library
  already applies the same enforcement to its JSON output and directory.
- Any delegated sub-task must have NO network access and must NOT write outside `scenarios/`.
- Never extract or store full SSNs.
