---
name: tax-scenario
description: Scenario modeling — fork the computed result.json, apply one or more signed income deltas (e.g. roth_conversion=40000), recompute the federal tax effect, and report the marginal cost. Stackable. Use when the user asks a what-if question about extra income, a bonus, a conversion or a deduction change and wants the marginal tax effect.
license: Apache-2.0
---

# /tax-scenario — What-If Scenario Modeling

Forks the **computed** baseline in `result.json`, applies one or more signed income
deltas, recomputes the federal tax effect, and reports the marginal cost (Δ tax per
Δ income), the projected scenario tax, and the movement in AGI / taxable income /
effective rate. Saves each scenario to `scenarios/<name>.json` so scenarios can be
**stacked** (`--base scenarios/<other>.json`). Read-only with respect to the baseline:
never modifies `result.json` or `taxpayer_profile.json`. Reviewed full-year
CA/NY/NC state and local liability can be priced separately under
`docs/contributing/state-planning.md`; unsupported scope remains explicit.

The absolute scenario tax is **anchored** to the real `result.json` line 24 — only the
marginal effect of the delta is modeled, since the recompute is a simplified federal
model that does not reproduce every credit/schedule of the filed return.

## Prerequisites
- `result.json` with a computed `form_1040.line_24_total_tax` and
  `line_12_standard_deduction` — the deduction the return took, standard or
  itemized, which the engine prices from and refuses without (else: run `/tax-compute`).
- `tax_law_{year}.json` (federal brackets for the filing status), with populated `federal.capital_gains_rates` (both `zero_pct_limit`
  and `fifteen_pct_limit` for the filing status) whenever the return has qualified
  dividends or a net long-term gain: the engine REFUSES to price that income at ordinary
  rates and names `/tax-setup` as the fix. A wages-only return runs without them.
- `taxpayer_profile.json` (for CTC-eligible dependent count).

## Delta grammar
`KEY=AMOUNT` (signed; a leading `+` on the key or value is allowed). Repeated keys sum.
Recognized keys: `wages`, `taxable_interest`, `ordinary_dividends`, `qualified_dividends`,
`capital_gains` (net LTCG), `ira_distribution`, `roth_conversion` (alias → `ira_distribution`),
`self_employment_net`, `other_income`, `ss_wages`, `medicare_wages`. (Withholding/estimated-payment deltas are out of scope
in v1 — this skill reports the tax effect, not the balance due.)
`ss_wages` is the change to Schedule SE line 8d (W-2 box 3), which `wages` (box 1) cannot
state: a larger 401(k) deferral lowers box 1 and leaves box 3, and a pay cut lowers both. It
is not income and needs the return's Schedule SE owner rows: any stated `ss_wages`, `ss_wages=0`
included, REFUSES without them. Without it, a `wages` raise is
added to line 8d in full (the caveats say so), and a `wages` cut that could change the SE tax
REFUSES: re-run with `ss_wages=0` for a deferral or `ss_wages=-AMOUNT` for a pay cut.
Additional Medicare Tax reads W-2 box 5, priced as the return's Form 8959 line 4 (box 1 itself
where no line 4 is recorded) raised by a `wages` raise, as pay is (add `medicare_wages=0` where the raise is a smaller deferral). A `wages` cut alone leaves it, as a
deferral does, and the report says a pay cut can save more: re-run with `medicare_wages=-AMOUNT`,
the change to box 5, on any return. Where no line 4 is recorded, box 5 can sit above box 1, so the
report says a raise can cost, and a stated cut save, more than shown. It is not
income, and once stated box 5 moves by it alone. A stated `ss_wages` with no `medicare_wages` that differs
from `wages` leaves box 5 open (a deferral holds box 5, pay above the wage base moves box 5
and not box 3): such a change prices only when box 5 moving by `wages` and by `ss_wages` gives
the same Form 8959 tax at line 4 (or, with none recorded, at box 1 and at the most box 5 the
return's Schedule SE earnings leave under the threshold; with no SE earnings either, readings
that differ refuse), and otherwise REFUSES and asks for `medicare_wages` or the revised W-2.
**Stacks:** when the base scenario already changes `wages` or states `ss_wages` or
`medicare_wages`, a step that states `ss_wages` or `medicare_wages` (0 included) or changes `wages`
REFUSES, as does a `self_employment_net` change on a return with Schedule SE owner rows. The one
exception: with no owner rows and neither box stated, raises stack on raises and cuts on cuts. Else re-run from `result.json` with all of those changes in ONE
scenario, where the checks above read the whole change. A step that changes none of them,
or a stack whose base changes none of those wages, prices as usual. On a
joint return, with or without Schedule SE owner rows, a `wages` or `self_employment_net`
change (and, with owner rows, an `ss_wages` change) needs an owner allocation the grammar cannot give, so it refuses, unless no
owner can reach Schedule SE's line 4c threshold however it is split (with no owner rows, either
spouse may hold the whole Schedule C), or the return has no business and a new one owes the same
SE tax whichever spouse runs it (it prices as one spouse's, and asks for the household's W-2 box 3
in `w2_summary.box_3_ss_wages` where neither it nor Form 8959 line 4 is recorded), or, with owner rows, a change to wages alone leaves each
owner's SE tax the same whoever earned it. A single filer with no owner rows keeps box 1 as line 8d.

An IRA deduction cannot exceed earned income, and line 10 does not say how much of it is one. Where
a `wages` or `self_employment_net` cut leaves less earned income than line 10 holds, the rest is
priced as lost, and the report says the cut saves more if it is another deduction.

Beside a business, line 10 amounts beyond half the SE tax may or may not reduce QBI (a SEP
does, an IRA deduction does not). The total of the Schedule C rows of Form 8995 line 1
(`form_8995_qbi.line_1_schedule_c_total_qbi`) tells them apart. Without it, or where it
does not fit the profit and line 10, every change
REFUSES, here and in every planner that prices one; record the total with `/tax-compute` and
re-run. A return with no self-employment needs none: its line 10 belongs to no business.
Where the business does own some of line 10, a `self_employment_net` cut REFUSES, and so does a
raise where that total is 0 (the deductions used up the profit) or the return does not list
exactly one business in `schedule_c.activities` (one of several may be capped by its own profit, and the step cannot say whose raise it is): their limit moves with the
earnings, so price it with `/tax-compute` on a copy.

`qualified_dividends` is the qualified SPLIT of `ordinary_dividends` (1040 line 3a ⊆ 3b): it
shifts how much of ordinary gets the preferential rate but does not change gross income on its
own (clamped to ≤ ordinary). To add dividend income, raise `ordinary_dividends` and, if it's
qualified, add a matching `qualified_dividends`. Deltas apply verbatim, so any delta is exactly
reversible when stacking.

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

1. **Validate prerequisites.** Confirm `result.json`, `taxpayer_profile.json`, and
   `tax_law_{year}.json` exist. If `result.json` lacks a computed line 24 or line 12,
   stop and tell the user to run `/tax-compute`.
   Benefits require confirmed `social_security_worksheet` inputs; follow
   `docs/contributing/social-security-planning.md`. Missing gross benefits,
   exclusion add-backs, MFS evidence or adjustments are explicit asks, including
   in headless runs. Never infer gross benefits from line 6b. Lump-sum elections
   and combined IRA worksheets require separate reviewed modeling.
   For state effects, read `docs/contributing/state-planning.md` and record
   reviewed `result.state_planning_inputs` plus covered-year fetched state law.
   Ask for missing classification, residency, raw deductions and local evidence;
   in a headless run use `answers.md`, never template defaults. Reproduce the
   state baseline before pricing changes. An unavailable state verdict leaves
   federal planning available but supplies no combined estimate; surface its
   named limitation. Do not replace it with federal delta times a state rate.

2. **Pick a name and deltas.** Default name is `scenario`; pass `--name` for a meaningful
   label (a single path segment — letters, digits, `-`, `_`). To stack on a prior scenario,
   pass `--base scenarios/<other>.json`. A base priced on a different line 12, saved
   before the anchor recorded one, or saved before line 10, Schedule C and wage changes were
   carried as they are now, is refused: re-run it from `result.json` first. A
   return whose charitable deduction hit its AGI limit (`schedule_a.charitable_carryforward`
   above zero) refuses unless complete inputs re-price it and
   `schedule_a.charitable_limits_confirmed` explicitly confirms public-charity
   cash gifts and appreciated-property noncash gifts. Re-run `/tax-compute` to
   record those classifications; never set the flag to bypass a refusal.

3. **Compute.** Run:
   ```bash
   sh agents/lib/run.sh -m agents.lib.scenario --result result.json --year {year} \
 --name {name} [--base scenarios/{other}.json] --json {KEY=AMOUNT ...}
   ```
   This writes `scenarios/{name}.json` with owner-only permissions through
   `agents.lib.secure_fs` and emits the JSON report.

4. **Render.** Run the same command without `--json` to print the markdown report. Save it
   to `scenarios/{name}.md`, immediately run
   `sh agents/lib/run.sh -m agents.lib.secure_fs scenarios/{name}.md`, and present the
   bottom-line table and marginal rate.

5. **Audit note.** Append one line to `answers.md` (NO dollar PII duplicated):
   ```
   ## Scenario "{name}" TY{year} — base {base}, deltas {keys}. Run {today}.
   ```
   Then run `sh agents/lib/run.sh -m agents.lib.secure_fs answers.md` in case the write
   replaced the file rather than preserving its existing permissions.

## Security & safety
- Writes ONLY under `scenarios/`; a path guard refuses any other target and never
  overwrites `result.json` / `taxpayer_profile.json`.
- Scenario names are validated to a single safe path segment (no `/`, `\`, `..`, leading dot).
- `scenarios/` is gitignored — scenario files hold financial figures.
- Restrict every manually written file with `agents.lib.secure_fs`; the library
  already applies the same enforcement to its JSON output and directory.
- Any delegated sub-task must have NO network access and must NOT write outside `scenarios/`.
- Never extract or store full SSNs.
