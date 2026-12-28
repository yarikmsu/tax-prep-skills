---
name: tax-scenario
description: Scenario modeling — fork the computed result.json, apply one or more signed income deltas (e.g. roth_conversion=40000), recompute the federal tax effect, and report the marginal cost. Stackable. Also puts every year-end move on one page. Use when the user asks a what-if question about extra income, a bonus, a conversion or a deduction change and wants the marginal tax effect, or asks what they can still do by December 31.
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
  **Before the return exists** (planning in December), start from the projection: run `/tax-project`
  step 8, then pass `--result projections/TY{year}_baseline.json` in every command below. The report
  says that it rests on a projection; keep that line whenever you quote a figure from it. California tax
  for a full-year resident comes from the projection's own calculation. Another state's is not priced: to see it,
  copy `projection_inputs.json` into `projections/`, add the amount to `other_income`, rework any reviewed AMT,
  foreign tax credit and Medicare blocks for the new income, and compare the state tax that `/tax-project` gives for the copy.
  Never save a baseline from that copy, or the amount is counted twice.
- `tax_law_{year}.json` (federal brackets for the filing status), with populated `federal.capital_gains_rates` (both `zero_pct_limit`
  and `fifteen_pct_limit` for the filing status) whenever the return has qualified
  dividends or a net long-term gain: the engine REFUSES to price that income at ordinary
  rates and names `/tax-setup` as the fix. A wages-only return runs without them.
- For a lower income, `federal.savers_credit` in `tax_law_{year}.json` (`/tax-setup`, from the covered year's Form 8880). The credit for
  savers falls in steps, so one more dollar of income can cost all of it. It is never priced: with the block, the report says what the credit
  can be before and after the change. Without it, look at the limits in the form yourself before you call a move good.
- `taxpayer_profile.json` (for CTC-eligible dependent count).

## Delta grammar
`KEY=AMOUNT` (signed; a leading `+` on the key or value is allowed). Repeated keys sum.
Recognized keys: `wages`, `taxable_interest`, `ordinary_dividends`, `qualified_dividends`,
`capital_gains` (net LTCG), `short_term_gain` (gain or loss; not with `--base`), `ira_distribution`, `roth_conversion` (alias → `ira_distribution`),
`self_employment_net`, `sep_ira`, `solo_deferral` and `solo_employer` (contributions, below zero; not with `--base`), `cash_gift`, `property_tax`, `mortgage_interest` and `state_income_tax` (below zero; not with `--base`), `other_income`. (Withholding/estimated-payment deltas are out of scope
in v1 — this skill reports the tax effect, not the balance due.)

`qualified_dividends` is the qualified SPLIT of `ordinary_dividends` (1040 line 3a ⊆ 3b): it
shifts how much of ordinary gets the preferential rate but does not change gross income on its
own (clamped to ≤ ordinary). To add dividend income, raise `ordinary_dividends` and, if it's
qualified, add a matching `qualified_dividends`. Deltas apply verbatim, so any delta is exactly
reversible when stacking.

Enter a larger pre-tax 401(k) deferral as `wages=-AMOUNT`. The 0.9% Additional Medicare Tax
then stays as it is, because a deferral does not lower Medicare wages.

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

1. **Validate prerequisites.** Confirm `result.json` (or the saved projection), `taxpayer_profile.json`, and
   `tax_law_{year}.json` exist. If `result.json` lacks a computed line 24 or line 12,
   stop and tell the user to run `/tax-compute`, or `/tax-project` step 8 before the return exists.
   Benefits require confirmed `social_security_worksheet` inputs; follow
   `docs/contributing/social-security-planning.md`. Missing gross benefits,
   exclusion add-backs, MFS evidence or adjustments are explicit asks, including
   in headless runs. Never infer gross benefits from line 6b. Lump-sum elections
   and combined IRA worksheets require separate reviewed modeling.
   A return is refused when the recompute, with no change, does not reproduce its
   line 11, line 15 and self-employment tax. Record what is missing (Schedule D,
   Schedule SE, Form 8995 line 2) with `/tax-compute`; never edit a line to pass.
   When a plan takes taxable income over `federal.qbi_threshold`, the deduction for
   a business depends on the wages it pays (Form 8995-A). Without `w2_wages`, `ubia`
   and `is_sstb` for the one business in `result.json` `qbi_inputs.trades`, the plan
   counts no wages, so the cost can read too high, and says so. A plan that starts
   over the limit stops without them. Ask the user for them. A K-1's deduction
   shrinks by the most it can there, with the same note.
   For state effects, read `docs/contributing/state-planning.md` and record
   reviewed `result.state_planning_inputs` plus covered-year fetched state law.
   (A projection brings California's own start instead. Skip this for it.)
   Ask for missing classification, residency, raw deductions and local evidence;
   in a headless run use `answers.md`, never template defaults. Reproduce the
   state baseline before pricing changes. An unavailable state verdict leaves
   federal planning available but supplies no combined estimate; surface its
   named limitation. Do not replace it with federal delta times a state rate.

2. **Pick a name and deltas.** Default name is `scenario`; pass `--name` for a meaningful
   label (a single path segment — letters, digits, `-`, `_`). To stack on a prior scenario,
   pass `--base scenarios/<other>.json`. A base priced on a different line 12, or saved
   before the anchor recorded one, is refused: re-run it from `result.json` first. A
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

### One page of year-end moves

Use this when the user asks what they can still do for this year. It puts the moves that the other skills found on
one page: each move alone, all of them together, the last day, the cash, and what is still missing.

1. **Start.** Before the return exists, save the projection (`/tax-project` step 8). It must hold the gains and losses
   already taken, and this year's pay after the 401(k) and HSA money that payroll takes out. An IRA or HSA
   contribution already paid from a bank account goes into its `forecast_overrides`. One still planned is a move in step 2.
   Never enter the same money in both.
2. **Collect the moves.** Run each skill that fits the household, and take the amount from its report. Never type an
   amount that no report or document gave.

   | Move | Skill | `changes` | `by` |
   |---|---|---|---|
   | Sell at a loss | `/tax-harvest` | the losses that its report lets the user take, below zero: `short_term_gain` for "of which short-term", `capital_gains` for "of which long-term" | December 31 |
   | Convert to Roth | `/tax-roth-convert` | `roth_conversion`: the taxable part | December 31 |
   | More pre-tax 401(k) | `/tax-retirement` | `wages`: below zero | the last payroll of the year |
   | HSA, or a deductible IRA | `/tax-retirement` | `deduction`: the deductible part, below zero | the filing deadline in the next year |
   | A business cost paid this year | the order or the bill | `self_employment_net`: the cost, below zero | December 31 |
   | SEP-IRA of a business owner | the owner names the amount; the command refuses more than fits and says the most | `sep_ira`: below zero | the filing deadline, October 15 with an extension |
   | Solo 401(k) of a business owner | the owner names the amounts; the command refuses more than fits and says the most | `solo_deferral` and `solo_employer`: each below zero | December 31 to choose the deferral, unless the plan opens next year; see below |
   | Cash to charity | the gift the user wants to make; beside the standard deduction the command refuses more than counts and says the most | `cash_gift`: below zero | December 31 |
   | Property tax of the home, paid early | the county's bill: the half that is due next year | `property_tax`: below zero | December 31 |
   | The January mortgage payment, made in December | the lender's statement: the interest until December 31 in that payment, no principal | `mortgage_interest`: below zero | December 31 |
   | Exercise incentive stock options and keep the shares | `/tax-project`, with a complete `amt_projection`: the most that shows no federal alternative minimum tax, and none of the state where the page prices it. Where it says "CALIFORNIA AMT NOT MODELED", say that the state's minimum tax was not worked out and can start sooner | `{}`: up to that number it does not change this year's tax; `cash` is what the shares cost | December 31 |
   | Sell shares from incentive stock options exercised this year: only where they fell since, bring alternative minimum tax, and the sale lowers federal and state tax together | `/tax-project`, its AMT reference: the sale that the user chose, and its projection as the start | `{}` for this move and for every other one: the start holds them all, because each moves that tax. Name in `later` the tax with and without the sale, and the credit that is given up | December 31 |
   | State income tax still to pay for this year (the January estimate, or the balance), paid in December by a filer who itemizes | `/tax-project`: the state balance; the command refuses more | `state_income_tax`: below zero | December 31 |
   | Any other tax payment, or a new W-4 | `/tax-withholding`, `/tax-project` | `{}`: it does not change the tax | its due date |

   Every `deduction`, `sep_ira`, solo 401(k) and business cost needs `state_follows`, from the state's covered-year instructions: `false`
   where the state does not allow it. California does not allow an HSA, and it allows a SEP-IRA and a solo 401(k). A Schedule A item is not a `deduction` here.
   For a filer who itemizes, a `cash_gift`, a `property_tax`, a `mortgage_interest` and a `state_income_tax` need a projection with `schedule_a_inputs` (`/tax-project`), so that every limit is
   worked again. California counts them only when the projection holds its itemized total (`state_itemized_deductions`).
   That can help a user who takes the federal standard deduction too: California's is much lower, and it has no limit on property tax.
   A property tax payment only moves a deduction from next year to this one. Offer it when this year's saving is larger, and say
   in `later` that next year's deduction is smaller by the same amount. Ask what the page asks, and add `"property_tax_confirmed": true`
   only when all of it is so. A bill that is not out yet does not count, whenever it is paid.
   A mortgage payment of January 1 pays for December, so its interest counts this year if the lender books it by December 31. Interest for January
   never does (Pub. 936). Ask what the page asks, add `"mortgage_interest_confirmed": true` only when all of it is so, and say in `later` that next
   year holds one payment less.
   With health insurance from a Marketplace such as Covered California, no row holds the premium tax credit. The page names the household income where
   it ends, once `federal.premium_tax_credit.poverty_lines` is in the law file. The income of a dependent who must file counts too (Form 8962 line 2b): when the page says
   that it is not in the figure, ask for it and add it. Keep the income after all moves at or below that line, or tell the user
   what going over costs: the credit of the whole year. Below the line, work out Form 8962 before and after the moves, and give the difference in `later`.
   Read the applicable percentage in the IRS table for the year (for 2026, Rev. Proc. 2025-25), never from memory, and note it in `answers.md` with its link.
   For an income a little above the line, a deduction that brings it below can save the whole credit, so look for one first.
   State income tax is deductible in the year it is paid, under the same federal limit as property tax. California gives nothing for it. So check it for every
   filer who itemizes and still owes the state for this year. Only tax that is really owed counts (Pub. 17). Where another move adds that tax, such as a
   conversion, put both changes in one move. Add `"state_income_tax_confirmed": true` only when all that the page asks is so, and say in `later` that next year's deduction is smaller.
   A `cash_gift` never pays for itself, so offer it only to a user who wants to give, and say what it costs after the tax.
   Only money is priced here, paid by December 31 straight to a public charity: no goods, no donor-advised fund, no supporting
   organization. A gift that the projection already holds (`charitable_cash_gifts`, `schedule_a_inputs`, `state_itemized_deductions`) is not entered again. Where it holds other
   gifts or a state itemized total, ask, and add `"gift_is_new": true` only when this one is not among them.
   A `deduction`, a `sep_ira` or a solo 401(k) is always a move of its own.
   A business cost must be ordinary, needed, and paid by December 31. A bill paid ahead (insurance, software, rent) counts
   this year only if what it buys lasts no more than 12 months and ends by December 31 of next year (Treas. Reg.
   §1.263(a)-4(f)): ask for both dates. A business that reports income when it is earned has other rules.
   Equipment must be in use by December 31 of this year, whenever it is paid, and counts in full only if the federal return can write it off at once; California often cannot, so set `state_follows` to `false`
   for it. Say that the user still spends more than the tax saves.
   Never enter a SEP-IRA as a `deduction`: it also lowers the 20% deduction for the business, so the saving would read too
   large. Ask four things: what is already paid into a SEP-IRA for this year; if anything is paid into a solo 401(k) or
   another plan of the business; if one person owns the whole profit; and if the business has employees, who must get the
   same share of their pay. On a page from a projection, what is already paid goes into the projection's
   `sep_ira_deduction` and never into this move. A page from a finished return never reads the projection, so there
   nothing may be paid yet. Add `"sep_confirmed": true` only when that is so, there is no other plan, one person owns the
   profit and nobody is employed. Else leave it out, and the page says "not yet": its limit and saving can be too large.
   A solo 401(k) can take more than a SEP-IRA at the same profit, because the owner also defers as an employee: offer it to
   an owner with no employees. Only pre-tax money is a move here: Roth money saves nothing now. `solo_deferral` is the owner's
   deferral, `solo_employer` the part of the business. Price it instead of new SEP-IRA money, never beside it. Ask what the
   owner puts this year into the 401(k), 403(b), SIMPLE IRA or Thrift Savings Plan of every job, Roth money too and with what
   this list still adds there, and enter it as `deferrals_elsewhere`, 0 if none. Ask when the plan opens and if the deferral is chosen,
   and enter `deferral_choice`: `made` when the owner chose it in writing this year and still has to pay it by the filing
   deadline; `by_december_31` for a plan that is open, or opens before the year ends: the choice must be made by then;
   `plan_opens_next_year` for a new plan opened after December 31, whose deferral is chosen and paid by the filing deadline,
   with no extension (Pub. 560), never for a plan that already holds money for this year. Tell the owner to ask a provider early. The part of the business can wait for the extended
   deadline, as a move of its own, if the owner files an extension.
   Add `"solo_confirmed": true` only when one person owns the business, nobody is employed, nothing is paid into another
   plan of the business, what is already paid into this plan for this year is in the projection's `solo_401k_paid`, never in this move
   or in `deferrals_elsewhere`, none of it is Roth money, which uses up the same limits, and no SEP-IRA is on Form 5305-SEP, which
   allows no other plan. SEP-IRA money already paid must be in the projection; on a page from a finished return nothing may be paid yet into either. Else leave it out.
   An owner who is 50 or older on December 31 can defer more: ask the age, enter it as `owner_age`, and enter the extra as
   `solo_catch_up` (only on this page) in the same move, after `solo_deferral` has used up the normal limit over every job.
   A SEP-IRA or a solo 401(k) counts as a plan at work, so it can also take away the deduction for a traditional IRA.
   A Roth conversion can shrink an IRA deduction. With both on the list, work out the deductible part at the income after
   the conversion, and use that amount.
3. **Write `scenarios/moves.json`**, then run
   `sh agents/lib/run.sh -m agents.lib.secure_fs scenarios scenarios/moves.json`. The amounts below only show the shape:
   ```json
   {"moves": [{"name": "Sell the losing fund", "changes": {"capital_gains": -4000}, "by": "2026-12-31", "cash": 0,
               "later": "The new shares have a lower cost, so a later sale is taxed more.",
               "missing": ["purchases in the spouse's account in the 30 days before and after"]}]}
   ```
   `later` says what the move does to later years. `cash` is the money the user must put in; leave the key out when it
   is not known. `missing` lists every open question that could change the amount or stop the move, such as
   an open wash-sale check. Leave the list out only when nothing is open.
   **List only the moves that you advise.** The page is a to-do list, and its last row adds all of them. To price a move that you
   advise against, or one that you only compare, run again with another `--name` and a second file: all the advised moves and
   that one. The difference between the two last rows is what it does to the tax. The warnings are about each move alone: when
   one names an income limit, check it at the income of all the moves together. Secure the second file with the same command.
4. **Run it.**
   ```bash
   sh agents/lib/run.sh -m agents.lib.scenario --result projections/TY{year}_baseline.json --year {year} \
 --moves scenarios/moves.json --name year-end
   ```
   With a finished return, pass `--result result.json`. Save the page as `scenarios/year-end.md` and secure it as in step 4 above.
5. **Show the page as it is.** Do not add the rows: the last row is worked out on its own, because one move changes what another
   saves. When it has no figure, or no state tax, say why. When one move saves $0 of a tax, name the rule in the answer: California gives no deduction for an HSA. A move that is "not yet" ready is not a recommendation until its open points are closed.
   Say first what has the nearest last day: a sign-up at work of step 6, where one fits, and then the moves.
6. **Add "For January" under the page.** These choices do not change this year's tax, so they never go into `moves.json` or its
   sum. Nobody asks about them, and the first two can have the nearest last day of all. Write only the lines that fit the household:
   - **Day care FSA (dependent care), where a job offers one** and they pay for the care of a child under 13, or of a disabled
     spouse or dependent, in order to work. Say all of this:
     - Write this in the answer: "Ask at work today: the employer sets the last day to sign up, and it can be over. You choose the amount
       once, before the year starts, and you normally cannot change it during the year. The plan may allow a change after an event
       such as a birth or a new price of the care." (Treas. Reg. §1.125-4)
     - Money left over is lost, so choose no more than the care will surely cost.
     - The limit is for the couple, not for each job, half of it for each spouse who files separately, and never more than the
       spouse with the lower pay earns (Form 2441, Part III). Look up next year's (Form 2441 instructions, Pub. 15-B). California
       taxes the part above its own, lower limit (FTB 3506 instructions).
     - The same care does not count again for the child care credit. Compare before they choose, except for a spouse who files
       separately, who normally has no credit. The credit is the rate for their income (Form 2441 instructions, line 8) times
       the care that counts: at most the form's cap for one child, or for two or more (line 3), less the FSA money, and
       no more than their tax. The FSA saves income tax and Medicare tax, Social Security tax only on pay under the wage base, and
       state tax only up to the state's limit. The rates went up in 2026, so with two children the credit can win.
   - **Health FSA:** the same last day. A general one closes the HSA of the employee, and of a spouse whose costs it can pay
     (Pub. 969). So can money left in one from this year, where the plan has a carryover or a grace period. Ask about both spouses.
   - **401(k) rate:** a rate raised for the last paychecks goes on in January. Choose it again: at least what brings the whole match of the
     employer, at most next year's limit over all jobs, spread over the year's paychecks. Look up that limit at the IRS.
   - **W-4, and the state's form (DE 4 in California):** the ones in force go on into next year, except that one that claims
     exemption ends in the middle of February without a new one (Pub. 15; the DE 4 too). Extra withholding meant for a few paychecks is taken from
     each paycheck of January too. Give payroll the new form as soon as the last paycheck of this year is closed, and ask from which
     one it works: a replacement can take 30 days. Take the extra amount off, and work out the rest with the IRS withholding
     estimator. `/tax-withholding` works on a computed return, not on next year.

   Name the tax year of each figure that you look up. If next year's is not published, say so. The comparison may then use this
   year's figures, named as this year's, never an older year's, and never as the limit for next year. An answer that is missing here
   is an open question under the page. It never stops the page.

## Security & safety
- Writes ONLY under `scenarios/`; a path guard refuses any other target and never
  overwrites `result.json` / `taxpayer_profile.json`.
- Scenario names are validated to a single safe path segment (no `/`, `\`, `..`, leading dot).
- `scenarios/` is gitignored — scenario files hold financial figures.
- Restrict every manually written file with `agents.lib.secure_fs`; the library
  already applies the same enforcement to its JSON output and directory.
- Any delegated sub-task must have NO network access and must NOT write outside `scenarios/`.
- Never extract or store full SSNs.
