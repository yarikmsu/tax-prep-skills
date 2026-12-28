---
name: tax-harvest
description: Tax-loss harvesting scanner — reads brokerage lot data, ranks losing positions by harvestable loss, checks the §1091 wash-sale window (±30 days, all accounts pooled), and reports federal + state $ savings. Planning-only, never mutates the baseline. Use when the user asks about harvesting losses, offsetting capital gains, selling losing positions, or year-end portfolio tax moves.
license: Apache-2.0
---

# /tax-harvest — Tax-Loss Harvesting Scanner

Scans `holdings.json` for unrealized losses, separates wash-sale-blocked lots
from harvestable ones, computes the post-harvest Schedule D netting against the
baseline gains in `result.json`, and reports the federal + state tax savings of
executing the eligible harvest **this tax year**.

Federal savings is **anchored** to the real `result.json` line 24 (same contract
as `/tax-scenario` and `/tax-roth-convert`): only the marginal effect of the
harvest is computed against the keystone, so the rendered savings is the actual
$ delta around your real tax. State savings come from the state calculator of
`/tax-scenario` where it can price the start: a saved projection of a Californian, or
a return with reviewed `state_planning_inputs`. Elsewhere they are a simplified estimate
(the federal taxable-income reduction through the state's ordinary brackets), and are one
of three states depending on `tax_law.state`:
- **Modeled** — `state.brackets` is populated: state savings is the estimate above.
- **No state income tax** — `state.type == "none"` (FL, TX, ...) AND the full
  residence chain holds (a KNOWN resident state matching the cache's code and
  year): state savings is reported as **$0 — correct and complete**, not a gap
  to fill; there is no state tax to save. An UNKNOWN resident state (no
  `address.state`) degrades to "not modeled" instead of affirming — the claim
  needs a resident to attribute it to. When
  `flags.has_nonresident_source_income` is set, the claim degrades to
  "$0 for the RESIDENT state — NOT the complete picture" and a nonresident
  income exposure warning renders: the source state's unmodeled tax can
  change both the value and the ranking of harvested lots.
- **Not fetched** — `state.brackets` is empty and `state.type` is not `"none"`:
  degrades to "state savings not modeled" with a warning to run `/tax-setup`.

**Washington exception:** the separate LT excise uses the fetched WA annual
law and computed `washington_ltcg_excise` baseline with reviewed profile
`washington_inputs`. Add `holdings.wa_harvest` with `deductions_unchanged: true`
only after review, and `taxable_lots: {"L1": true, "L2": false}` covering exactly
every planned lot with long-term loss, a lot that takes a long-term holding period
from an earlier planned sale included. True means allocated to WA and not exempt; false means
exempt/nonallocated. Only allowed LT losses reduce the excise. ST losses save
no WA tax. The scanner reprices deduction and rate crossings, including the
combined harvest; lot ranking is a standalone estimate, not additive savings.
Missing classifications, stale baseline, changed deductions, credit allocations
or unsupported scope show **WA excise savings not modeled** with the reason.
Full-year WA domicile remains required; no ordinary state rate applies.

Read-only with respect to the baseline: never modifies `result.json` or
`taxpayer_profile.json`. Writes a single `scenarios/<name>.json` with owner-only
permissions through the same guarded writer `/tax-scenario` uses.

## Prerequisites
- `result.json` with a computed `form_1040.line_24_total_tax` and
  `line_12_standard_deduction` — the deduction the return took, standard or
  itemized, which the engine prices from and refuses without (else: run `/tax-compute`).
  **Before the return exists** (planning in December), start from the projection: run `/tax-project`
  step 8, then pass `--result projections/TY{year}_baseline.json` in every command below. The report
  says that it rests on a projection; keep that line whenever you quote a figure from it.
- `taxpayer_profile.json` (filing status, state).
- `tax_law_{year}.json` with **populated `federal.capital_gains_rates`** (both
  `zero_pct_limit` and `fifteen_pct_limit` for the filing status). The scanner REFUSES
  to run when these are missing AND the baseline has LT cap gains or qualified dividends —
  the keystone would otherwise silently price preferential income at ordinary rates,
  inflating fed_savings. Run `/tax-setup` if `/tax-harvest` errors out with this message.
  State brackets are optional: absent AND `state.type == "none"` (FL, TX, ...) reports
  "$0 — correct and complete" when the resident state is known and matches the cache
  (degraded when unknown, or when `flags.has_nonresident_source_income` is set);
  absent otherwise degrades to "state savings not modeled".
- `holdings.json` in the workspace — see schema below.

## Schema: `holdings.json`

```json
{
  "as_of": "2026-12-15",
  "planned_purchases_through": "2027-01-30",
  "transaction_coverage": {
    "accounts": ["Schwab Brokerage", "Spouse Schwab", "Fidelity IRA"],
    "from": "2026-11-15",
    "through": "2026-12-15"
  },
  "wash_sale_classifications": [
    {"ticker": "VTSAX", "other_ticker": "VTI", "classification": "identical"}
  ],
  "planned_sales": ["L1"],
  "lots": [
    {
      "id": "L1",
      "ticker": "VTSAX",
      "account": "Schwab Brokerage",
      "acquired": "2024-01-15",
      "quantity": 100,
      "cost_basis": 12000,
      "current_value": 10500,
      "tax_advantaged": false
    },
    {
      "id": "L2",
      "ticker": "META",
      "account": "Fidelity IRA",
      "acquired": "2022-05-01",
      "quantity": 10,
      "cost_basis": 4000,
      "current_value": 2500,
      "tax_advantaged": true
    }
  ],
  "recent_transactions": [
    {
      "ticker": "VTI",
      "account": "Spouse Schwab",
      "date": "2026-12-01",
      "kind": "buy",
      "quantity": 5,
      "account_type": "taxable",
      "cost_basis": 525,
      "amount": 525
    }
  ]
}
```

The scanner refuses unknown keys at the top level of `holdings.json`, in each lot and in each transaction.

- **`as_of`** (optional): the trade date of the planned sale, used for holding-period and
  wash-sale window calculations. Defaults to today. It must fall in the tax year: a sale's
  loss belongs to the return for the year of its trade date, so the scanner refuses an
  `as_of` in another year, and a missing one when today is in another year. The figures
  hold for a sale from
  `as_of` through the report's `sale_valid_through`; a sale outside those dates needs a
  re-run with `as_of` set to its trade date.
- **`planned_purchases_through`** (optional): the user's statement that every purchase
  planned through this date is listed in `recent_transactions` (step 2). It may not be
  before `as_of`. A sale after `as_of` needs its own 30 days after it covered, so the
  report clears sales only up to 30 days before this date. Without it the figures hold
  only for a sale on `as_of`: an absent statement clears no sale after `as_of`.
- **`planned_sales`** (optional): lot IDs for the full lots to sell on `as_of`.
  List each taxable lot on this return at most once, at a loss or exactly at its cost: new
  shares that have not come in yet stand at their cost. An empty list models
  keeping every lot; `null` is refused. The example above prices L1 alone: omit the
  field to price every eligible lot. If this field is omitted, the scanner starts with all eligible
  losing lots and reprices whenever it drops a sale. A fully blocked sale stays in
  the plan when a later sale with an allowable loss relies on it: its basis flows
  into that sale, or it takes replacement shares that would otherwise replace it.
- **Date fields are TRADE dates, not settlement dates.** `acquired`, `recent_transactions[].date`,
  and `as_of` MUST all be trade dates per IRS Pub. 550 (gain/loss is recognized on trade
  date; §1091's ±30-day window is also measured from trade date). A Schwab/Fidelity CSV
  export typically has both columns — pick the "Trade Date" / "Transaction Date" column,
  not "Settlement Date". The 2-business-day skew between the two can shift wash-sale
  classification incorrectly. (Short-sale closes are the legitimate §1233 exception —
  see action plan.)
- **`lots`**: open positions. `cost_basis` and `current_value` are TOTAL (not per share).
  `acquired` is the lot's tax-basis date (per IRS lot-tracking rules). `quantity` MUST
  be > 0 — closed/empty lots (a brokerage export that still carries a row after a full
  sell) must be filtered out; otherwise the scanner refuses the file. A `cost_basis` of
  0 is fine (gift / employer-match shares); a `current_value` of 0 is fine (worthless
  security harvest under §165(g)).
- **`tax_advantaged`** (required JSON boolean): set to `false` for taxable brokerage lots
  and to `true` for lots inside an IRA, Roth IRA,
  401(k), 403(b), HSA, or any other tax-advantaged account. §165 does NOT allow Schedule D
  capital losses for sales inside such accounts, so the scanner EXCLUDES these lots from
  the harvest plan (recommending the sell would produce $0 of real tax savings). However,
  per **Rev. Rul. 2008-5**, BUY transactions in these accounts STILL trigger §1091 on
  harvests in your taxable accounts — and the disallowed loss in that case is permanently
  lost (no IRA basis to absorb it). So: include the IRA accounts in `holdings.json` (lots
  + transactions) so the wash-sale pool is correct, but mark the IRA lots
  `tax_advantaged: true` so their losses don't get recommended. Same goes for HSAs and
  Roth accounts.
- **`owner`** (required on a married filing separately return): set to `"taxpayer"`
  or `"spouse"` on every lot. On every return but a joint one, the spouse's losses
  are shown separately and excluded from the harvest and savings. Include the
  spouse's purchases when checking wash sales. Keep account labels distinct by owner
  and identify purchase ownership when the same label covers both owners. A separate
  return domiciled or addressed in a community-property state is refused: Form 8958 splits community gains
  and losses between the spouses, which the scanner does not model. [IRS Publication 550](https://www.irs.gov/publications/p550)
- **Replacement basis plan:** give each buy's `account_type` (`taxable`, `ira`,
  `roth_ira`, or `other_tax_advantaged`) and its actual quantity. Taxable purchases
  receive the matched disallowed loss as a basis increase. For IRA/Roth-IRA
  purchases also confirm `owner_is_taxpayer: true`: the seller's own IRA loses
  the loss permanently under Rev. Rul. 2008-5; a spouse's IRA requires manual
  treatment. Missing quantities, ownership or classifications leave the basis
  unresolved, as do other tax-advantaged regimes. Optional `cost_basis` is the
  full purchase's actual basis, including fees, and permits matched before/after
  basis amounts, unless the order of same-day purchases decides which buy's shares take the loss. Sales follow acquisition date; lots acquired the same day are tied
  under Reg. §1.1091-1(b), so every order of them is priced like the purchases below. Purchase dates determine replacement order. The
  input has no time of day, so purchases on one date that can replace a planned
  sale, and same-day sales that meet replacement shares, are priced in every order,
  each only among tickers reviewed `identical` to a planned one. A sale is held when
  it takes part of the shares one account bought the same day and those shares belong
  to more than one holding, one of them sold later in the plan, or when it meets
  shares bought the same day beside another owner's lot: which shares are whose is
  not settled. The order allowing the least loss is used
  when the sales it plans allow no more short-term and no more long-term loss in
  any other order. Otherwise the plan is held: less in total is not always less
  saved, since Washington taxes only long-term gain and 15% long-term gain can sit
  beside a 12% ordinary bracket. When the order changes only which replacement takes
  a disallowed loss, the report shows as deferred or permanent only what every order
  agrees on, and the rest as unresolved; Washington savings are left unpriced when
  another order puts less long-term loss on a planned lot. Whenever the order changes
  any figure, the figures hold only for a sale on `as_of`, and the basis plan table
  is marked as one order's assignment; the broker's trade times settle it. The shares
  of one purchase share a date, so when a lot's shares carry different basis or
  holding periods and go to different places, which ones go where is not settled: an
  explicit plan is held, and a default plan keeps the earlier sales that pass basis
  into that lot, naming the reason in the fully blocked or held table. A kept lot's
  purchase can still replace a
  sale. A purchase linked to a later sale carries matched basis and holding period
  into that sale. A match to shares sold earlier in the plan is treated as deferred.
  Reconcile the plan with broker records after the trades.
  [Treas. Reg. §1.1091-1](https://www.govinfo.gov/content/pkg/CFR-2025-title26-vol13/xhtml/CFR-2025-title26-vol13-sec1-1091-1.html)
  [IRS Publication 550](https://www.irs.gov/publications/p550)
- **`recent_transactions`**: only BUYS within ±30 days of `as_of` matter for wash-sale
  detection. Include ALL accounts §1091 reaches (your IRAs, your spouse's accounts,
  controlled trusts). Future-dated buys (≤ 30 days after the sale) also poison a loss —
  include every KNOWN planned trade through `planned_purchases_through` so the scanner
  can warn. **You can (and typically
  should) leave the original acquisition buys of any open lots in this list** — the
  matcher links shares by `(date, ticker, account)`. It skips a lot's own shares
  when matching that lot's sale. **`account` MUST be populated on every buy txn for self-exclusion to work**:
  a buy without an `account` field, or with a different account name than the lot
  it acquired, is treated as a genuine §1091 replacement (a same-day same-ticker buy
  in your spouse's account IS a wash-sale trigger per Rev. Rul. 2008-5 + spousal-account
  rules — and the scanner correctly catches it). Account comparison is case-insensitive
  and whitespace-trimmed. A purchase without a quantity that is the only buy at its date,
  ticker and account holds the sale of every lot there its owner may hold until it
  states one, since any shares past the lots' own replace them. Beside another buy
  at that key, and for every other sale, it is a replacement of unknown size.
- **`transaction_coverage`**: the user's statement that `recent_transactions` is the
  whole history. `accounts` names every account `recent_transactions` must include
  (above), by the labels the lots and buys use, and must include every account the
  file itself mentions. `from` and `through` are the trade dates the history spans:
  from 30 days before `as_of` through the earlier of 30 days after it and today. With
  the statement, `recent_transactions` must be present, an empty list means "no
  purchases in the window", and every share of a lot acquired inside the window
  needs its buy listed (a split after the purchase is recorded in its share count). **Until the statement covers the whole file, the scanner holds back every
  taxable losing lot** — out of the plan and the savings, under "Held back", with the
  reason in the report's banner — rather than reading a lot as clear. A malformed
  statement, or a `recent_transactions` that is not a list, is refused.
- **`wash_sale_classifications`** records reviewed decisions for each pair of
  different tickers. Each row names `ticker`, `other_ticker` and
  `classification`. Use `identical` when the securities are substantially
  identical under §1091 and their purchases belong in the same replacement
  pool. Use `not_identical` when the reviewed purchase should be ignored. The
  order and case of the two tickers do not matter. Enter each pair once.
  Neither answer is the cautious default: `identical` adds replacement shares,
  but matched to an earlier sale they can leave a later sale clear, so it can
  raise the harvest as well as lower it.
  The data above illustrates the field with a hypothetical decision.
  An omitted pair with an in-window buy holds the affected sale out of the
  savings estimate. An explicit set with a held sale needs the review resolved
  before any of its sales can be priced. Changing the sale set changes which lot
  first matches a replacement and can change the allowable loss. Malformed or
  duplicate decisions stop the scan.
  [IRS Publication 550, Wash Sales](https://www.irs.gov/publications/p550)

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

1. **Verify prerequisites.** Confirm `result.json` (or the saved projection), `taxpayer_profile.json`,
   `tax_law_{year}.json`, and `holdings.json` exist. If `result.json` lacks a computed
   line 24, stop and tell the user to run `/tax-compute`, or `/tax-project` step 8 before the return exists. If `holdings.json` is missing,
   ask the user to export their lots from their brokerage (Schwab/Fidelity/Vanguard all
   offer "unrealized gain/loss by lot" CSV exports — you can help convert to the schema
   above).

   Then run `sh agents/lib/run.sh -m agents.lib.secure_fs holdings.json` before continuing —
   **whether the file was already there or you just helped create it.** It carries
   every lot's cost basis and account label. A file the user exported themselves
   arrives at their shell's default mode, so the already-exists path is the one
   that needs this most, not the one that gets to skip it.

2. **Sanity-check the holdings.**
   - Per-lot: `current_value < cost_basis` → at a loss; `acquired` is not in the future;
     `quantity > 0`. The library rejects malformed inputs.
   - **A purchase date or cost that the export does not have:** ask for the export by lot
     ("unrealized gain/loss by lot"). Never write a placeholder, also when the user names a
     date for every lot: it decides long-term or short-term, and it can hide a purchase of
     the last 30 days. If they cannot get it, leave the lot out, list its recent purchases
     in `recent_transactions`, and say which lots are not priced. If no lot is left, stop:
     nothing can be priced before they have the dates.
   - Pool all accounts subject to §1091 reach. **Ask the user** which accounts those
     are, and whether each one's purchases across the window are in
     `recent_transactions`: record dividend reinvestments, automatic investments,
     RSU vests and ESPP purchases as buys. Record the answer as
     `transaction_coverage` (schema above). Never write the statement on the user's
     behalf from what the file already holds: an account missing from the file is
     exactly what it exists to catch. If they cannot confirm an account, leave it out;
     the scanner holds the losses back and says why.
   - **Ask the user** for the latest sale date they are considering, then for every
     purchase planned through 30 days after it (at most January 30 of the next year,
     for a December 31 sale), in every pooled account: list each as a buy, or stop it.
     Record that date as `planned_purchases_through`. Never write it on the user's
     behalf; without it the report holds only for a sale on `as_of`.
   - Review each losing ticker against the other tickers bought within the window.
     **Ask the user** for each decision, after they review the securities and the
     relevant facts. Never write a classification on the user's behalf, and never
     record `not_identical` to clear a held lot: that is the decision the hold exists
     to ask for. The report lists unresolved purchases by lot.

3. **Compute.** Run:
   ```bash
   sh agents/lib/run.sh -m agents.lib.loss_harvest --result result.json \
 --year {year} --holdings holdings.json --name {name} --json
   ```
   Writes `scenarios/{name}.json` with owner-only permissions through
   `agents.lib.secure_fs` (default name `harvest`) and emits JSON.

4. **Render.** Run the same command without `--json` to print the markdown report. Save
   it to `scenarios/{name}.md`, immediately run
   `sh agents/lib/run.sh -m agents.lib.secure_fs scenarios/{name}.md`, and walk the user through:
   - **What this models** — the sale date the figures price (`as_of`), where it came from
     (`as_of_source`: `holdings.json` or today), and `sale_valid_through`, the last trade
     date the figures hold for. It is the earliest of December 31; 30 days before
     `planned_purchases_through` (`as_of` when the file does not state one); 31 days
     before the first purchase listed after the sale's 30 days that may replace it; the
     last sale date the transaction history confirms; the last date a matched
     purchase stays inside the window; and the last short-term day of a short-term
     lot. When basis crosses between planned sales, the estimate holds for `as_of`.
   - **Bottom-line table** — eligible loss and current-year federal and state tax savings.
     "Wash-sale exposure" is the loss §1091 disallows, deferred or lost, counted once
     when it passes into a later planned sale; "Losses on lots kept" is the loss on
     taxable lots outside the plan, and the row is missing when there is none. A lot that must not be sold now stands
     in its own section below the table, not in the row of what this plan loses for good.
     The report shows how much short-term and long-term loss the plan adds to next
     year's federal carryforward and how much loss it defers to replacement basis,
     permanently disallows or leaves unresolved. The saved `effects` also records
     baseline and post-harvest carryforwards, by term and in total. When taxable
     income may be below $0 after the harvest, or the return gives only a Form 1040
     line 7 loss at the cap, the report marks the carryforwards as lower bounds. When
     taxable income may be below $0, or Schedule D has no short- and long-term
     detail, the report gives only the total added, not a split by term.
   - **Schedule D after harvest** — baseline vs. post-harvest net ST/LT.
   - **Harvest plan** — planned lots in execution order (`planned_sale_lot_ids` in
     the JSON). A lot's **Sell with** cell names the earlier sales that absorb
     replacement shares or pass basis into it. The ranking heuristic appears
     alongside the allowable loss.
   - **Wash-sale blocked lots** — what's locked out, by which transaction, until when.
   - **Held back** — losses excluded from savings pending transaction history or
     review of the purchases listed for the lot. Re-run after resolving the review.

5. **Action plan.** Recommend the user:
   - **Trade by the final trading day of the tax year** (December 31, or the prior
     business day when 12/31 falls on a weekend or market holiday). Per IRS Pub. 550,
     gain/loss on securities traded on an established market is recognized on the
     **trade date**, not the settlement date — T+2 settlement timing affects when cash
     moves, not which tax year the trade counts in. A late-December harvest sale
     executed on Dec 31 is a Schedule D event for the current year even though
     settlement clears in early January.
   - **Short-sale exception (§1233):** if the harvest is closing a short position,
     gain/loss is recognized on the **settlement** date, not the trade date. Plan to
     close short positions earlier in December so settlement still falls in this tax year.
   - **Sell on a date the report names:** from `as_of` through `sale_valid_through`
     ("What this models") and execute the lots in the order shown. Set
     `planned_sales` and re-run to evaluate a different subset. Set `as_of` and
     re-run to evaluate a different trade date.
   - **From today until 30 days after the actual trade date, do NOT buy** any ticker in
     `no_buy_tickers` or any substantially identical security (nor acquire one in a fully
     taxable trade, nor a contract or option to buy one), in any account the file pools
     (yours, spouse's, IRA) or through a corporation you control: a buy before a later
     trade date replaces the sale too. The
     report's caveats name that date for a sale on `as_of` (`window_closes`); a later
     sale moves it later by the same number of days. A buy poisons the loss. §1091's
     ±30-day window is measured from the trade date, the same date Schedule D recognizes.
   - For wash-blocked lots, tell the user **the first day to sell** as the report names it, with the last day, the
     condition about new purchases and the year of the loss that stand beside it. Do not work out a day of your own. Where the report
     names none, the purchase history does not confirm one: complete it first. Re-run `/tax-harvest` before the sale.
   - **Blocked by new shares in a taxable account, such as an RSU vest:** ask if the user may
     sell them too this year (an employer can close trading around the end of a quarter), and
     wants to. A sale of all the shares, old and new, after the new ones came in brings the loss this
     year. To price it, add the new shares of one day as one lot beside their buy, at their cost while the price
     is not known, set `as_of` to the sale and name both lots in `planned_sales`. It holds only if
     none of the shares is kept and none comes in for 30 days after the sale. A gain on the new
     shares comes off the loss.

6. **Audit note.** Append one line to `answers.md` (NO dollar PII):
   ```
   ## Tax-loss harvest "{name}" TY{year} as of {as_of} — {N} lots eligible, run {today}.
   ```
   Then re-restrict it — an editor that REPLACES the file rather than editing
   it in place leaves the replacement at the default mode, and owner-only is
   not inherited from the file it overwrote:
   ```bash
   sh agents/lib/run.sh -m agents.lib.secure_fs answers.md || exit 1
   ```

## How to read the savings

- **Federal savings** is anchored — it's the precise Δ around `result.json` line 24
  via the shared `compute_scenario` keystone, so it accounts for character preservation
  (ST loss → ordinary, LT loss → LTCG when offsetting LT gains) and the $3K loss cap.
- **State savings**: the report says which way it worked them out. Either the state tax of the
  start, worked again at the lower income, or a *simplified* estimate: the federal
  taxable-income reduction through the state's ordinary brackets. Most states (CA, NJ, NY, MA, etc.) tax capital gains as
  ordinary income, so this is close; states with preferential cap-gains treatment may
  differ.
- **Value-per-dollar** column on the per-lot table is a heuristic for ranking, not a
  precise per-lot savings — the actual marginal value of a lot depends on which lots
  before it have already consumed the $3K ordinary cap and the LT-gain headroom.

## Caveats (v1)
- **Wash sale §1091 is bilateral** — buys ±30 days from the sale poison the loss. The
  scanner can check the trailing window directly (in `recent_transactions`) and the
  forward window only if the user lists planned buys; from today until 30 days after
  the trade date, the user must not buy a `no_buy_tickers` ticker, a substantially
  identical security, or a contract or option to buy one, in any pooled account.
- **Different tickers require a reviewed §1091 decision.** Review the security
  pair using the facts and circumstances of the transaction. `identical` can raise
  the harvest as well as lower it, so it is not a safe default.
- **A purchase can change which sale receives the basis.** In a chain with a
  later sale of replacement shares, a new earlier buy can redirect a larger
  loss into that later sale. Reprice the full sale plan when the purchases change.
- **Accounts are pooled across the file.** The user controls which accounts to include.
  Omitting a spouse account or an IRA hides §1091 reach, which is why a lot is cleared
  only against a `transaction_coverage` statement that covers every account the file
  names.
- **QSBS §1202 (not modeled — do not assert the old rule).** OBBBA revised §1202 for
  qualified small-business stock ACQUIRED after 2025-07-04: a tiered exclusion of
  50% / 75% / 100% at 3 / 4 / 5-year holding (vs the old flat 5-year / 100%-only), with
  a raised per-issuer cap and gross-assets ceiling. The earliest affected sales ripen
  2028+. This scanner does NOT compute §1202 gain exclusion — if a losing/gaining lot is
  QSBS, the exclusion is hand-checked against the acquisition date; don't apply the
  pre-OBBBA 5-year/100% rule to post-2025-07-04 stock.
- **Federal only on the anchored side.** State is a marginal estimate.
- **Holding period uses fixed 365-day comparison.** Leap years may shift the boundary
  by 1 day on lots held very close to one year.
- **NIIT relief (§1411, 3.8%)** is part of the federal savings. A high-MAGI taxpayer harvesting capital losses
  gets NIIT relief from a lower NII base AND from MAGI dropping further below (or even
  below) the §1411 threshold; both effects are reflected. NII is interest, ordinary
  dividends and the Schedule D net, short-term gains included; a net loss lowers it up to
  the yearly capital-loss limit (Form 8960 line 5a). Below the threshold, NIIT relief is $0
  and the bottom-line table collapses to a single `Federal tax savings` row.
- **LTCG bracket down-shifting** (a harvest dropping AGI from the 20%→15% or 15%→0%
  preferential bracket) IS reflected automatically via the QDCG worksheet inside the
  keystone.
- **Where the return's Schedule A recorded its `inputs` (AA23)**, the federal side is
  re-priced at the harvested AGI instead — medical floor, SALT phasedown and the
  confirmed charitable caps, the election and the haircut after provisional QBI.
  Missing inputs or a re-run refusal hold the deduction; the report says which. The state estimate
  keeps the held deduction either way, and says so. Otherwise:
- **The deduction is the return's own line 12, held at the baseline**, so a harvest is
  priced from where the return actually sits, standard or itemized. Two parts of an
  itemizer's deduction move with AGI and are not re-computed: the medical-expense floor,
  and for TY2025-2029 the SALT cap's phasedown above the §164(b)(7)(B) threshold. A
  harvest lowers AGI, so it can save more than shown; the output says so wherever either
  can move.
- **Binding charitable caps require confirmed classifications.** Complete
  Schedule A inputs re-price the AGI cap only when
  `schedule_a.charitable_limits_confirmed` is true, confirming public-charity
  cash and appreciated-property noncash gifts. Otherwise the tool refuses
  an AGI change; re-run `/tax-compute` to record the classifications.
- A planning estimate, not a filed return.

## Security & safety
- Writes ONLY under `scenarios/`; the path guard refuses any other target and never
  overwrites `result.json` / `taxpayer_profile.json`.
- `--holdings` paths are validated against the workspace boundary (rejects absolute
  paths or `../` escapes outside the workspace).
- Scenario names must be a single safe path segment (no `/`, `\`, `..`, leading dot).
- `holdings.json` and `scenarios/` are gitignored — both hold lot-level financial data.
- Restrict every manually written file with `agents.lib.secure_fs`; the library
  already applies the same enforcement to its JSON output and directory.
- Any delegated sub-task must have NO network access and must NOT write outside `scenarios/`.
- Never extract or store full SSNs or account numbers; the holdings schema uses
  human-readable account labels (e.g. "Schwab Brokerage"), not account numbers.
