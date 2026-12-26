# Backlog

**This is the only file in `docs/roadmap/`.** It holds what is OPEN, what is
blocked and on whom, what was declined and why, and an index of what shipped.
It does not hold implementation history.

Written 2026-09-20, replacing eight roadmap files totalling 3,626 lines.

## The three rules this file exists under

1. **Shipped work LEAVES this file.** When an item ships, its narrative moves to
   `docs/changelog/epic-<letter>.md` — PR numbers, review rounds, what was
   refuted and why — and its row moves to the shipped index at the bottom. That
   is `docs/changelog/README.md`'s own resolution rule, and it stopped being
   applied around PR #120: Epic Z's sixteen pull requests, W2's package split
   and Y7 all accumulated here instead. That is how one file reached 1,604
   lines with 633 of them — about two fifths — inside entries marked DONE,
   under a heading called "Backlog".
2. **Status is stated ONCE.** It was previously stated in five places — a
   shipped table, a `— DONE` marker on the entry, the sequencing step, the
   not-started list, and sometimes a ruling annotation — and a 396-line test
   class existed to keep those five synchronized. That is a mirror, and this
   repository's answer to a mirror is to have one copy (AGENTS.md §1 on the PII
   gate, CLAUDE.md on the `.claude/` three-way mirror). An id appears in the
   Open section or in the shipped index, never both.
3. **A review is a dated snapshot and is never maintained.** The measurements in
   a review go stale the week after it is written. Five of the eight deleted
   files were reviews by their own titles, still asserting figures that had
   moved — the 09-05 review's Part
   2 said 3,424 tests against a suite half again that size today, put
   `preflight.py` at 2,732 lines when it has since grown by about 7%, and said
   "No linter, no type checker, no `pyproject.toml`", all three of which shipped
   in PR #90. A reader acting on that files a ticket for finished work. Reviews
   now live in git history; their CONCLUSIONS live here as items.

## Where the deleted files went

| Deleted | Its content now |
|---|---|
| `2026-09-05-staff-agent-review.md` | Items → the Open section or shipped index below. Epic Z narrative → `docs/changelog/epic-Z.md`. W2 and W3 slice 3 → `epic-W.md`. Y7 → `epic-Y.md`. The review itself → git history. |
| `2026-08-12-product-owner-review.md` | Shipped Epics R-U → `docs/changelog/epic-R-U.md` (new), including **R1's audit baseline**. Distribution analysis → below. |
| `2026-state-support-ny-fl-wa.md` | Its WA stories shipped as Z5/Z6; see `docs/changelog/epic-Z.md`. Its FL and NY story tables are NOT moved — that work shipped and is narrated in `epic-P.md` and `epic-Z.md` from other sources; the tables themselves are in git history. |
| `2026-tax-planning-features.md` | All twelve features shipped; see `docs/changelog/pre-epic.md` and the historical design snapshot below. Its `/tax-retirement` v1.1 deferrals subsequently shipped as X10; see `docs/changelog/epic-X.md`. |
| `2026-multi-agent-portability.md` | Epic Q shipped in PR #66; plan retained at [2026-08-03-multi-agent-portability.md](https://github.com/yarikmsu/tax-prep-skills/blob/017d2dd45ead/docs/superpowers/plans/2026-08-03-multi-agent-portability.md). |
| `2026-07-12`, `2026-07-17`, `2026-07-20` reviews | Epics I-O, all shipped; `docs/changelog/epic-{I,J,K,L,M,N,O}.md`. |

The historical design directory was retired after the 2026-10-03 review.
The extensions it recovered have all shipped; AA44, the last, in #82.
Maintained state contracts and the template moved to
`docs/contributing/state-module-{ny,nc,wa,template}.md`,
indexed in AGENTS.md §9. Origins below and historical changelog citations link
to the [pre-migration Git snapshot](https://github.com/yarikmsu/tax-prep-skills/tree/017d2dd45ead/docs/superpowers).
Old plans remain available there, including their contemporary roadmap
citations; they no longer direct contributor work in the current checkout.

---

## Status

**Order: California filers first** (owner, 2026-10-24). Every current user
files in California, so the plan finishes what a CA filer needs before anything
else: CA work, then federal work a CA filer reaches, then other states, then
the repository itself. An entry's priority is its severity for a filer it
reaches; the plan's order is who those filers are.

**Within that, by outcome** (owner, 2026-11-18, Q18): filing quality first —
the filed return is complete and correct, and nothing incomplete passes as
validated — then the household's after-tax outcome, then ease of use. A small
planning fix whose value ends on a fixed date, such as a December 31 decision,
goes ahead of filing work that cannot be used before that date.

**Shipped from the owner's 2026-11-26 queue:** AA127 step 2 (#146), AA138 (#147),
AA137 (#148-#151) and AA139 (#152-#155), each fixed in review before merge.

**Shipped from the owner's 2026-11-27 queue:** AA127 step 2b (#158) and AA140
steps 1-3 (#159-#161), each fixed in review before merge. What review left that
can over-state a return became AA141.

**Shipped from the 2026-11-28 extension:** AA141 steps 1-4 (#164-#167), AA122
step 1 (#168), AA134 step 1 (#169), AA133 (#170) and AA124 steps 1-2 (#171,
#172), each fixed in review before merge. What review left that can over-state
a return is tracked under AA142.

**Shipped since:** AA122 step 2 (#174), AA134 step 2 (#175), AA121 (#177),
AA120 steps 1-2 (#178, #186), AA127 steps 3a, 3b and 4 (#185, #188, #189) and
AA123 step 1 (#190), AA126 (#191) and AA125 step 1 (#192), each fixed in
review before merge; what
their reviews left joined AA142, AA127 step 5 for the harvest, or AA123's entry
for the family credits. AA147–AA151, what #192's review left in 1099-Q
intake and education credits, remain outside the current queue.

**Shipped from the 2026-12-11 California MFJ review:** AA144 (#229), AA145
(#260), AA146 (#231), AA115's joint household (#232), AA152 (#233), AA153
(#234), AA157 (#235), AA158 (#236), AA154 (#237), AA156 (#240) and AA155
(#238), and AA142's appraisal, Form 8938, Tax Table, FBAR and Marketplace gaps
(#241–#244, #246).

**Shipped 2026-12-05 and recorded on 2026-12-24:** AA117 (#194–#196),
AA118 (#197, #198), AA119 (#199–#202), AA135 (#203, #204), AA116 (#205, #206), AA110
(#207–#209) and AA111 (#210–#213). They stayed under Open after their merges.

**One federal calculator (AA161).** The planners and the projection price lines 11
to 24 with `federal_tax`, and the return builder takes lines 16 and 22 from it
(#265). Every plan starts from the return and is refused when it does not reproduce
its lines 11 and 15 (#263, #266). **California has one too:** the return, the planners
and the projection take Form 540 lines 31 to 33 and 62 from `ca_income_tax`, and the
return and the projection take line 61 from `ca_schedule_p`
(`agents/lib/tax_computations/state/ca.py`).

**What the toolkit is for (owner, 2026-12-23, Q30).** Commercial software
files the return. This toolkit reads the documents, checks the return and gives
year-end advice, for California households with W-2 and 1099 income,
investments, 401(k) and Roth accounts, business expenses and deductions. A
situation outside that stops with the name of the form; it does not get new
code. #245, #247, #248 and #249–#251 were closed under this rule: each priced a
form few of these households file. #261 holds the stops that replace the last
three, and #260 replaced #230. The branches are kept.

**Engineering: the original V, W and X queue is complete.** The 2026-10-03
review of the retired design directory recovered useful, unimplemented extensions;
AA42 to AA46 carried the rest of that scope, and all five have shipped.
The suite's size is stated nowhere: since AA8 the
MEASURED COSTS block in `.claude/hooks/skill-invariants.sh` counts only the
seven modules that hook selects, and a count restated here would be the mirror
this file was collapsed to remove.

**Product: blocked on one decision.** The repository is public, but Discussions
are off and there are zero non-owner users. Every distribution item has been
waiting on that since 2026-08-12.

**CI runs automatically.** Pull requests and main-branch pushes register CI,
including the per-trigger PII scan, and the weekly schedule audits the locks.
Trigger and range behavior is documented in
[`ci-and-locks.md`](../contributing/ci-and-locks.md).

---

## The plan, in order

| When | What | Why |
|---|---|---|
| **0. Advice before 2026-12-31** | **AA84** when the remaining FTB inputs are available. | The moves that lower the 2026 tax end on December 31. The year-end page shows them, and its California figures wait for these inputs. |
| **1. Proof on whole households** | **AA115** — an agent prepares whole returns of invented households, first on the TY2025 law, and the five in `tests/test_households.py` are compared with commercial software. | The engine is well tested. What an agent does with it is not. |
| **2. January to April, for the current users** | **AA164** — the 2026 Schedule 3-A and the forms still missing. **AA83** — the TY2026 Form 540. **AA48** — the TY2026 Form 8949 boxes. **Y8** — the 2027 §6621 quarters, the 2026 exchange rates and the TY2026 state tables. | AA83 decides whether a California return for TY2026 can be checked here. AA48 blocks every TY2026 crypto import. The blocked table dates each check. |
| **3. After that** | **AA123** step 2 — the federal earned income credit screen, after the owner's replay. | The California screen shipped in #190. |
| **Parked until a user needs it (Q30)** | **AA142**, **AA148–AA151**, **AA127** step 5b, **AA80**, **AA79**. | Each one serves a situation that no current user has. They do not all stop: the gaps in Forms 1116 and 8962 (AA142) and New York's 529 add-back (AA150) can let a too-low tax pass. Take the item before a household that needs it files. |
| **Owner decision; excluded from the current implementation queue** | **Y1** — enable Discussions on the now-public repository, or demote the distribution goal in writing. | The TY2025 window ended 2026-10-15; the next opens in January 2027. |
| **Closed** | W7, W8, W9 — declined. Y3 — declined with a re-open trigger. | All three trade a working mechanism for tidiness. |

---

## Open

### AA — the 2026-09-20 product-owner review, and what later reviews filed under it


- **AA48 (P1, S): Add the TY2026 Form 8949 boxes before TY2026 crypto imports.**
  `_REPORTING_REGIMES` holds TY2023-2025 only, so every TY2026 import with a
  filing-year disposal blocks. One that supplies `broker_reporting` is refused
  outright, exit 1, with no FIFO or form workpaper. A test pins that refusal on
  purpose: evidence the engine cannot read for its year is refused like
  malformed evidence. When the TY2026 Form 8949 instructions publish, add the
  entry and its row in `crypto-accounts.md`'s table from a year-pinned
  `irs-prior` copy, as the source test requires. Found by AA41's review.
  **Blocked on the IRS, as of a live check on 2026-10-13:** the year-pinned
  [TY2026 Form 8949 instructions](https://www.irs.gov/pub/irs-prior/i8949--2026.pdf)
  returned HTTP 404, and the IRS's
  [current instructions](https://www.irs.gov/pub/irs-pdf/i8949.pdf) still named
  TY2025. Keep the unreviewed-year refusal until the TY2026 instructions
  publish. Do not carry the TY2025 boxes forward, and do not pin the entry to a
  URL that does not resolve yet: the source test checks the prefix and the
  year, not that the file exists. AA55 re-read every TY2026 Form 1099-DA box,
  whether the import reads it or not, and each kept its meaning, so the entry
  needs no per-year input map. A TY2026 import cannot carry `broker_reporting`
  until this lands, so a TY2025 return that moved a sale back from 2026-01-01
  under AA47's reviewed dates (#46) relies on its `YEAR MOVE` record in
  `answers.md` until then.




- **AA79 (P2, M): Review TY2026 for the NY and NC payment forecasts.** AA43
  shipped for the TY2025 form year only. Reviewed live 2026-10-25 and BLOCKED
  (blocked table). New York's [2026 IT-2105 instructions](https://www.tax.ny.gov/pdf/2026/inc/it2105i_2026.pdf)
  print the rate schedule (every rate below 6.85% down a tenth of a point),
  recapture bases, the $150,000 MCTMT threshold and the standard deduction,
  but not the household credit tables, the §615 itemized-deduction limitation
  or the subtraction caps the forecast reads, nor the IT-201 tax table the
  engine uses at or below the entry threshold; they direct the 2025 returns
  and instructions as a guide, and caching 2025 figures for TY2026 is the
  inference AGENTS.md §2 forbids. North Carolina's
  [2026 estimator worksheet](https://www.ncdor.gov/taxes-forms/individual-income-tax/estimated-income-tax/2026-individual-income-tax-estimator-worksheet)
  keeps the 2025 structure at 3.99%, but `nc.py` reads Schedule S lines and the
  IRC conformity date per year from the D-401. When the TY2026 instructions
  publish, add the year to `planning._REVIEWED_YEARS` after reading them; the
  review must also make `compute_ny_itemized` honour each charitable tier's
  `first_year`/`last_year`, which nothing reads today, so a lapsed §615(g) tier
  cannot halve the deduction. The last 2026 voucher is 2027-01-15; NY usually
  publishes the IT-201 instructions in December. P2 while no current user
  files in NY or NC. Found by AA43's review.

- **AA80 (P2, M): Review AA74's part-year return for TY2026, with the renter's
  credit six-month test.** AA74 computes a reviewed CA part-year return for
  TY2025 only. The renter's credit is computed on neither form: it is a manual
  capability rule, and on the 540NR path `agents/lib/capabilities.py` swaps
  only the line, to Form 540NR line 61. Its note warns one way, that omitting
  an eligible credit over-states CA tax, but a part-year filer's likelier error
  is the opposite. The 540NR qualification record asks whether the filer was a
  California resident for at least six full months of the year and paid rent
  for at least half of it on a California principal residence
  ([2025 540NR booklet](https://www.ftb.ca.gov/forms/2025/2025-540nr-booklet.pdf),
  page 25), and one who fails either gets no credit. A banner does not fix a
  filed position nothing asked about: when FTB publishes the 2026 booklet,
  review the part-year return against it and give the rule a 540NR note naming
  that test, as `ca_use_tax` and `ca_noniso_amt` already have, with a test
  pinning the wording. Found by AA74's review.



- **AA83 (P1, M): Review the TY2026 Form 540 before TY2026 CA returns.**
  `agents/lib/tax_computations/state/registry.py` limits the checked
  resident return to TY2025. Review the Form 540 line map, Schedule CA
  rebuild, credits, FTB 5805 and filing package together. The FTB's
  [2026 rate schedules](https://www.ftb.ca.gov/forms/2026/2026-540-tax-rate-schedules.pdf)
  are read by AA153's selector. Keep the year gate until the 2026 Form 540 booklet,
  Schedule CA, Schedule P and FTB 5805 instructions have been verified.
  Check each computed, manual and unsupported line against those sources.
  Verify FTB 3514 Step 1 and Worksheet 1 for AA123's family-credit screen.
  Require an AA115 joint return with independent TY2026 totals before
  enabling the year. AA80 covers part-year returns.

- **AA84 (P1, S): Review TY2026 for CA tax in Roth and scenario planning.**
  `_REVIEWED_YEARS` in `agents/lib/tax_computations/state/planning.py` holds
  2025 for CA, a gate separate from AA83's, so `/tax-roth-convert` and
  `/tax-scenario` price no CA tax for TY2026 and print "State/local tax not
  modeled". The degrade under-states, as AGENTS.md §4 allows, but a 2026
  conversion has to be made by December 31, so a CA filer deciding one now sees
  no state cost unless the plan starts from a saved projection, which prices
  California (#273). **Live review 2026-12-24.** Published for 2026: the
  [rate schedules](https://www.ftb.ca.gov/forms/2026/2026-540-tax-rate-schedules.pdf),
  the [Tax Table](https://www.ftb.ca.gov/forms/2026/2026-540-taxtable.pdf) and the
  [Schedule P (540) instructions](https://www.ftb.ca.gov/forms/2026/2026-540-p-instructions.html)
  with the AMT exemption and its phaseout. Still 404: Form 540 and its booklet,
  Schedule CA and its instructions, the Schedule P form and FTB 5805. So
  `planning._ca` still lacks `state.exemption_phaseout`, `state.itemized_phaseout`
  and `state.amt_screening` (the federal AGI where exemption credits and itemized
  deductions start to shrink, and the Form 540 Box C amounts), and the exemption
  credits rest on a Tax News page alone. The 2026 Form 540-ES worksheet
  directs the prior-year credits, so it cannot fill the gap. Keep the
  reviewed-year gate closed until those inputs and the planner's CA contracts can
  be reviewed; do not derive them from the announced inflation percentage or
  substitute TY2025 values. Found by the 2026-10-25 review.
- **AA115 (P1, M): Extend the California filing release test as paths land.** The
  TY2025 W-2 and brokerage household, two W-2s with a posted estimate and an
  overlapping-receipts proprietor shipped in #141 with hand-worked federal and
  California figures, each recovery ending in a fresh export. Still to add, each
  when its path lands: refundable credits (AA123), Form 1095-A (AA120), special-rate
  gains (AA122), a Tax Table return (AA121, no scenario reaches it yet), and TY2026
  after AA83. Each new tier-1 fix adds its negative case. The tests stay runnable
  without model credentials (Q2). Found by the 2026-11-18 external review.

  The joint household of two employees shipped in #232. Five whole households,
  each with its year-end plan, are in `tests/test_households.py` (#260); the
  business ones are built from their receipts, costs, SEP and health records.
  The ten households of `evals/` with totals agree with PolicyEngine US
  (`evals/outside.py`), which is no commercial software and checks no payments.
  Still to do: compare those five with commercial software.

  Extend the release fixture in stages as each path lands.

  | Household variation | What must reconcile |
  |---|---|
  | Two employees, then a wage earner and a proprietor | W-2 boxes 1, 2, 3, 5 and 17 by person, federal and state withholding, both CA exemptions |
  | Two employees with one side business, then two proprietors | Overlapping NEC/K payments counted once, separate Schedule SE calculations, joint Form 8959 and QBI |
  | Brokerage, dividends and interest | Basis, holding period, qualified dividends, Treasury and municipal interest adjustments |
  | Employee stock and prior losses | W-2 compensation, supplemental basis, wash sales and loss carryovers |
  | High income and itemized deductions | NIIT, Additional Medicare Tax, AMT, mortgage interest, property tax, SALT and gifts |
  | HSA, estimates and prior-year credit | CA conformity adjustments, payment ownership and timing, Form 2210 and FTB 5805 |

- **AA164 (P1, S): The 2026 Schedule 3-A and the forms still missing.** The IRS
  published the [2026 Form 1040](https://www.irs.gov/pub/irs-pdf/f1040.pdf) and most
  schedules (read 2026-12-25). Lines moved on Form 1040 and Form 8959, and both PDFs
  print the 2026 numbers from one table, `pdf_render._LINES_2026`; the recorded field
  names stay as they are. Schedules 1, SE and D and Forms 6251, 8606, 8889 and 8960
  kept the lines used here, and so did Schedule 2 with its totals on lines 3 and 21;
  the interest of Form 8621 moved there from 17p to 19a. What remains: a new Schedule 3-A gives line 32b, which
  lowers the refundable credits of lines 27a to 30. A 2026 return with one of them
  stays a draft, and the tie-out says why: its refund can be too high. When the IRS publishes the
  schedule, work it or stop only the returns it changes. Then compare Schedule 3-A, Schedule A, Form 8949 and
  Form 8995 with the 2025 lines. Some messages still name 2025 lines (13b, and the
  senior line of Schedule 1-A), and `prior_return.py` reads a 2026 return in 2027.
- **AA123 (P2, M): Screen the federal and California refundable credits (Q16).**
  The capability rule `earned_income_credit` (`agents/lib/capabilities.py`)
  discloses the federal EIC and FTB 3514's CalEITC, Young Child and Foster Youth
  credits (Form 540 lines 75-77, 540NR lines 85-87) without computing them, and
  is MANUAL on purpose: a hard stop on a maybe teaches filers to answer no. Three
  gaps, reproduced on main (327af4e). The template ships
  `flags.may_qualify_for_eic: false` and `tie_out._main` reads a present false as
  the taxpayer's no: the tie-out CLI over an $18,000-wage return with line 27 at
  0 prints no EIC advisory with the template's value, and the UNANSWERED one with
  the key removed. Nothing records that a worksheet was worked:
  `material_evidence._required_filing_inputs` for that return with a
  `california_540` section asks only `input.deduction_election`. And there is no
  limit to screen with: neither `create_empty_tax_law` nor
  `create_state_template("CA")` has an EIC or CalEITC key. Per Q16 the engine
  screens out a return at or above the covered year's FETCHED limits and holds
  every other final package until an outcome is recorded; an open item keeps the
  draft banner through the existing reasons. Two steps, each one pull request,
  California first because it needs no acceptance replay.
  **The screen, shared by both steps.** It reads only what rules a credit out
  whatever the facts the engine cannot see. AGI (`form_1040.line_11_agi`) against
  the limit for three or more qualifying children, the largest column: the
  profile's `dependents` do not bound EIC children, since a custodial parent who
  releases a dependency on Form 8332 keeps the child for the EIC. And a lower
  bound on investment income, lines 2a + 2b + 3b (`line_2a_tax_exempt_interest`,
  `line_2b_taxable_interest`, `line_3b_ordinary_dividends`), which both
  worksheets add in full while each other line they add is zero or more, each
  rounded down first, since a filer may round to whole dollars. A missing,
  non-numeric or non-finite limit or AGI screens nobody out, so a claimed credit
  needs both limits: a missing one cannot refuse it.
  `material_evidence._income_rules_out_refundable_credit` is the screen, and
  step 2 calls it with the federal limits. Do not
  reuse `material_evidence._above`: it answers True on a missing threshold, right
  for "does this tax apply" and backwards here (`_above(200000, None)` is True
  on main). Neither the screen nor the hold reads `may_qualify_for_eic`: a
  profile's no is a screening answer, not a worked worksheet. Each item is
  positive when its lines hold a credit, so the existing rule refuses
  `not_applicable` there; a positive line on a screened-out return is refused as
  a credit the covered-year limits rule out (the over-statement direction); and
  `computed` is refused on both items, since nothing computes them. A limit
  present in the cache joins `applicable_law._state_figures` or
  `_federal_figures`, as the optional `federal.amt.phaseout_rate` does, and
  both do once a credit is claimed, so a
  carried-over or unpinned limit refuses the package instead of screening with an
  older year's lower figure.
  **Step 1, California, shipped in #190.** `state.caleitc` holds
  `income_limit`, the first federal AGI that fails FTB 3514 (TY2025 $32,901),
  and `investment_income_limit`, the most investment income it allows
  ($4,814); both are checked for freshness, and a present one needs
  covered-year provenance at export. `input.ca_family_credits` is required on a
  Form 540 or 540NR return the screen does not rule out, positive when lines
  75-77 or 85-87 hold a credit. A claim the limits rule out and a `computed`
  outcome are refused, and a claim lists FTB 3514 as an attachment. The
  template ships `may_qualify_for_eic` as null. The tie-out advisory and the
  capability text name the outcome for the California lines, and keep "every
  check passes" for the federal and New York lines. What step 1 left: a
  profile filing in California whose result has no California section is asked
  for no outcome, since the screen keys on the section as this entry defines a
  California return. Each limit has its own convention (the first AGI that
  fails, the most investment income allowed), and nothing checks a seeded
  figure against it, so one copied a dollar off moves the screen a dollar
  either way; the season-open runbook row states both. And the screen has no
  reviewed-year gate of its own: AA83 re-reads its lines before a TY2026
  California return.
  **Step 2, federal.** Add `earned_income_credit: {"completed_phaseout": {"mfj":
  None, "other": None}, "investment_income_limit": None}` to
  `create_empty_tax_law`: Rev. Proc. 2024-40's completed phaseout amount for
  three or more children, "at or above which no credit is allowed" ($68,675
  joint, $61,555 for all other statuses, TY2025), and its excessive investment
  income ($11,950, not allowed if it "exceeds"). The keying is joint against
  everyone else, so a surviving spouse reads `other`, unlike `qbi_threshold` and
  `child_tax_credit` where QSS maps to `mfj`: add the row to
  `tax-law-cache.md`'s keying table. A separate return reads `other` as well;
  the separated-spouse rule is a worksheet fact, not a limit. Add
  `input.earned_income_credit` ("Form 1040 line 27 earned income credit
  worksheet"), required unless the screen rules the return out, positive when
  `line_27_eic` is. The seed moves the freshness auditor's Replay B input: with
  it, `tests/test_claude_agents.py` fails because the verdict pins input
  354044de500b and the replay builds a new digest, which depends on where the
  block sits (probe on main). Only a fresh-session replay renews
  that pin (`docs/ops/review-subagent-acceptance.md`, "When to re-run"), which
  an implementer cannot run: stop at that test and hand it to the owner, or land
  this step in the season-open sitting, whose step 5 is that replay. Also: a
  federal bullet in `tax-law-fetch.md`, the runbook row, the complete fixture and
  an absence case (item open) in `tests/test_ty2026_readiness.py`, the figures
  in `evals/ca_filing_2025.py::seed_law`, and the closing `== []` assertion of
  `test_filing_package.py::test_outcome_checks_that_fixtures_cannot_reach`, whose
  form has no AGI and so now needs the item. Tests at the TY2025 figures: MFJ at
  AGI 68,674 (required) and 68,675 (no item); QSS at 61,555 (no item, the `other`
  column) and 61,554 (required); single at AGI 40,000 with 2a + 2b + 3b of
  11,951 (no item) and 11,950 (required); a California single at AGI 45,000
  (California screened out, federal required), then federal `not_applicable`
  with a worksheet attached and no California item; line 27 at 600 on MFJ AGI
  70,000 (refused). Done when each new rule turns its test red when reverted, and
  the tie-out advisory, the capability note, the template's `_note_line_27` and
  `tax-compute/references/tax-and-credits.md` line 27 name the outcome rather
  than answers.md. New York's IT-215, IT-209 and City EIC lines keep today's
  advisory. Found by the 2026-11-18 external review. [IRS Publication 596,
  TY2025](https://www.irs.gov/pub/irs-prior/p596--2025.pdf) · [Rev. Proc.
  2024-40](https://www.irs.gov/pub/irs-drop/rp-24-40.pdf) · [FTB 3514
  instructions, 2025](https://www.ftb.ca.gov/forms/2025/2025-3514-booklet.html)

- **AA127 (P1, M): Require transaction coverage for harvest recommendations.**
  Step 1 shipped in #128: no lot clears §1091 until a `transaction_coverage`
  statement covers the whole file. Step 2 shipped in #146: a purchase of another
  ticker inside the window needs a reviewed `wash_sale_classifications`
  decision, and a lot whose replacement purchase another lot also matched is
  held when that lot is fully blocked, held back or a different ticker. Step 2b
  shipped in #158: `tax_advantaged` is required on every lot and `owner` on a
  separate return; a quantity-less purchase is a lot's own only alone at its
  key; same-day lots match by loss per share; a lot the plan does not sell
  leaves its own purchase to replace the others, which are held; the history
  lists every share bought in the window; and MFS in a community-property state
  is refused (Form 8958). Step 3a shipped in #185: an `as_of` outside the tax
  year is refused, and the report names the sale it assumes (`as_of_source`),
  the last day a purchase replaces it (`window_closes`), the tickers not to buy
  (`no_buy_tickers`), the last trade date its figures hold for
  (`sale_valid_through`, past `as_of` only with a `planned_purchases_through`
  statement) and the lots each lot must be sold with (`sell_with`). Step 3b
  shipped in #188: the report's `effects` give this year's savings, the
  carryforward added by character from the Capital Loss Carryover Worksheet
  (`capital_loss_carryover`), flagged a lower bound where taxable income may
  fall below zero, and the deferred, permanent and unresolved replacement
  basis. Step 4 shipped in #189: `planned_sales` prices an explicit set and
  the default set reprices until none drops out; losses are matched under
  Treas. Reg. §1.1091-1 in the order of sale, each replacement share once, and
  basis and holding period pass into a later planned sale (Q23's default;
  Q24). Each order the file leaves open, same-day purchases and same-day
  sales, is priced, and a figure is used only when lowest in both terms; a
  split of alike shares no finite set of orders covers holds the sale with its
  reason.
  **Step 5b.** In `agents/lib/loss_harvest.py` and
  `tests/test_loss_harvest.py`, cover the remaining cases from #188 and #189.
  (c) On a separate return a spouse's taxable
  replacement counts in the filer's deferred basis (`_basis_adjustment`'s
  `taxable`), though the shares and their basis are the spouse's; report it
  apart from the filer's. (d) An owner-less purchase at a key holding both
  spouses' lots is linked to neither, so it can replace the lots it bought,
  and the fully blocked table calls that loss deferred; require the purchase's
  owner at such a key. (e) A lot that takes basis from several sales and is
  then partly replaced is held (`SLICE_GAP`) rather than priced; pricing each
  order of its slices, as same-day orders are, could recover some. (f) When
  step 3b's reprice holds line 12, a lower AGI still lowers the medical-expense
  floor on the real return, so the after and added carryforwards can be
  under-stated with no `lower_bound` flag. Tests: each case above. Done when
  each rule turns its test red when reverted.
  Found by the 2026-11-18 external review and the reviews of #146, #158, #188
  and #189.
  [IRS Publication 550, TY2025](https://www.irs.gov/pub/irs-prior/p550--2025.pdf) ·
  [IRS Schedule D instructions,
  TY2025](https://www.irs.gov/pub/irs-prior/i1040sd--2025.pdf) ·
  [Treas. Reg. §1.1091-1](https://www.ecfr.gov/current/title-26/chapter-I/subchapter-A/part-1/subject-group-ECFR4a3aa9fd5a8fa4c/section-1.1091-1)

- **AA142 (P3, M): Close what the reviews of #164-#186 left that can over-state
  a return.** Not yet written to the queue standard. Each gap is done when its
  rule turns a test red when reverted.
  **Special-rate gains.** Collectibles without a Form 1099-B mark, a §1202
  exclusion and an AMT screen beside Schedule D line 18 or 19 or a Form 4952
  line 4g election now stop the return by name. Computing them needs Form 6251
  Part III's second worksheet; #249 and #250 are the closed drafts.
  **Form 1116.** The line 18 adjustment bound is loose, and line 17 has no bound
  of its own; both pass only through the reviewed workpaper. #245 is the closed
  draft.
  **Form 8962.** Line 24, the credit, is the reviewer's: nothing recomputes
  Part I's monthly columns. Line 2a's Worksheet 1-1 floor adds no Form 8814
  child interest and no Form 2555 lines 45 and 50. Married filing separately
  rests on the reviewer's reading of Exception 2's line A. Line 31 is checked
  as a floor of Schedule 3 lines 9, 10 and 11, not as an identity, and Form
  2210's refundable-credit input is the agent's figure. In the ledger, a second
  policy given the first's `series_id`, with no `account_last4` on either
  record, still passes as superseded, and a Form 1095-A under a title
  `tie_out.is_form_1095a` does not know is skipped unbound. A TY2026 case,
  with no repayment limitation, joins the tests when the TY2026 instructions
  publish.
  Found by the reviews of #164-#186.

- **AA148 (P3, S): Name Form 5329 and FTB 3805P in the attachment checklist.**
  Not yet written to the queue standard. Since #192 the federal review requires
  Form 5329's outcome for taxable 529 earnings on the return, and a California
  over-distribution requires the FTB 3805P flag, but the filing package's
  checklist names neither form, so its list of what to attach falls short. List
  each when its trigger holds. Found by #192's review.

- **AA149 (P3, S): Exempt a disability distribution from the FTB 3805P flag.**
  Not yet written to the queue standard. A box 7 code 4 (disability) 1099-Q
  above the student's gross expenses still asks California filers for
  `ca_has_other_taxes`, which the `ca_other_taxes` rule then blocks until it is
  acknowledged, although FTB 3805P exempts disability. Blocking is the safe
  side and the case is rare; leave code 4 out of the California test, and
  record the exception on Form 5329's federal review. Found by #192's review.
  [FTB 3805P instructions, 2025](https://www.ftb.ca.gov/forms/2025/2025-3805p-instructions.html)

- **AA150 (P2, S): Ask for New York's 529 add-back.** Not yet written to the
  queue standard. A non-qualified withdrawal from a New York 529 plan is added
  back on IT-201 line 22, and the engine reads it as
  `additions.college_savings_withdrawals`, but neither the interview nor the
  tie-out asks for it. A New York filer whose 1099-Q passes the distributions
  past the student's expenses therefore files with line 22 at 0, which
  under-states New York income. Ask whether a 1099-Q is from a New York plan,
  and refuse a New York return that has one without the line 22 answer.
  Pre-existing; found by #192's review.

- **AA151 (P3, M): Give unsupported 1099-Q uses an acknowledged path.** Not
  yet written to the queue standard. K-12 tuition, credentialing, loan
  repayment, rollovers and Roth IRA transfers fail the tie-out with no way to
  finish the return. Blocking is the safe side; a capability rule with a
  profile flag and an interview question, as AGENTS.md §4 requires, would let
  the filer acknowledge the limit and file a draft. Found by #192's review.

### Autonomous develop, review and merge — 2026-12-20

- **AA159 (P1, M) — Let agents take the queue to merged pull requests.** The owner's
  rulings Q26–Q29 let an agent push, review with local Codex inside a usage reserve,
  and merge. The contract is `docs/contributing/autonomous-pipeline.md`.
  - **Step 1:** the budget, reviewer choice and merge tier in
    `scripts/agent_pipeline.py`, chosen by a known-answer replay; the contract; the
    instruction files.
  - **Step 2:** make the merge safe without the owner, in three PRs (owner,
    2026-12-20). **2a** (#256, merged 2026-12-21): `review` runs Codex in a fresh clone
    of the pinned base and head with `.agents/` off the disk, proven absent from
    Codex's prompt, which closes two of the three gaps step 1's last final round left
    open (owner, 2026-12-21); it records each Codex review for the gate; and
    `review --claude` gives Claude round 1 of a PR the owner's Codex prepared.
    **2b** (this step's second PR): `merge --pr N`, a gate that checks the contract's conditions before `gh pr merge`
    (CI on the head SHA, a tier-2 final round that still covers the head, no open
    thread, the no-reply identity), with the ruleset on `main` that requires CI and
    refuses force pushes drafted for the owner to apply. **2c:** a headless
    `claude -p` session refreshes no Claude reading; save one from its stream, and
    count granted steps until it arrives.
    **2b** shipped in #257.
  - **Stopped (owner, 2026-12-23):** 2c, steps 3 and 4 and AA160. The pipeline cost more
    review time than it saved. The rules now in force are at the top of the contract.
  - **Step 3:** a driver that runs the loop: starts a fresh session for each item so
    no item pays for another's context, calls `decide` before each step, sleeps until
    `until`, and parks what the contract says to park. Then take the open queue,
    #229–#254, through it in the plan's order.
  - **Step 4:** measure Claude's step costs as Codex's are measured, replacing the
    estimates.
- **AA160 (stopped, 2026-12-23) — One pipeline for every project.** The owner, 2026-12-20, wants
  other projects developed the same way. After AA159 step 2 and before step 3, move
  `agent_pipeline.py` out of this repository into a tool on the owner's machine,
  shipped as a Claude Code plugin with the loop as a skill. Each project keeps a small
  config, read from the BASE commit as the PII scanner is: its tier-1 paths, its
  pre-review gate, the environment variables to strip, its CI workflow. Usage limits
  belong to the owner's accounts, not to a repository, so the cost log becomes one
  per machine. Step 3's driver is then built in the shared tool.

### Recovered design follow-ups — reviewed against the engine on 2026-10-03

These are extensions, not unfinished portions of the shipped v1 deliveries.
The historical specs supply their origin; the scope stated here governs the
work. The split capital-loss carryforward, Form 1040 line 36 rollover, IRA and
AMT basis rollover, NIIT projection, full-status capital-gains cache and
CA/NY/NC withholding true-ups already exist and are not reopened.

All shipped: AA44, the last, in #69, #70 and #82.


### Y — distribution and product

- **Y1 (P1, XS): Enable Discussions on the public repository.**
  The repository is public, verified 2026-10-15; Discussions are still off.
  Every artifact the publish gate asked for is in place: R1's full-history audit
  (one adjudicated-benign finding, baseline recorded in
  `docs/changelog/epic-R-U.md`), R3's intake surface, R5's QUICKSTART with
  verified output, R2's standing controls, the pre-push PII scan, hashed locks,
  Apache-2.0. There is no remaining engineering precondition. Discussions are
  what R6's pinned thread needs, and that thread is the ONLY signal the design
  permits — the tool is local-first, so filing is structurally unobservable and
  the stated success criterion ("a stranger files a return with it") cannot be
  evaluated without it.

- **Y8 (P2, XS): Fetch the TY2026 figures still unpublished at season open.**
  The season-open runbook's "Verified 2026-10-12 (Y2)" record names three: the
  2027 §6621 quarters, the IRS yearly average exchange rates for 2026, due in
  January, and the state figures that publish with the year's full tables.
  With them goes the step AA14 and AA28 left for TY2026: when the NY State and
  City tables publish, compare each with its rate schedule and fetch
  `state.tax_table.table_bases` and `state.nyc_tax.tax_table.table_bases`, per
  the runbook's AA14 section. The freshness gate reads INCOMPLETE on the
  exchange rates and the state figures, so neither can be missed at compute
  time. It does not gate the quarters: since AA58 Form 2210 leaves a penalty
  uncomputed, with a note, where a later quarter it accrues in is missing. The
  Q1 2027 rate, published in Rev. Rul. 2026-25, covers the TY2026 penalty
  through April 15, 2027; an extension's interest window reaches the later
  quarters, and a PFIC §1291 charge the second even without one. Fetch each
  through `set` as it publishes. Filed by the review that recorded Y2 as
  shipped.

---

## Blocked on an owner ACTION or an outside publication, not a ruling

| Item | What it waits on |
|---|---|
| **Y1** | The owner enabling Discussions. Verified 2026-10-15: public, Discussions off, 0 stars. |
| **Y8** | The 2027 §6621 quarters from Q2, published one at a time (Q1 is out: Rev. Rul. 2026-25); the IRS's 2026 yearly average exchange rates, in January; and the TY2026 state tables, NY's included. |
| **AA48** | The IRS publishing the TY2026 Form 8949 instructions. The entry dates the last check, and the season-open runbook's Form 8949 step repeats it. |
| **AA83** | Verify the final FTB resident forms and instructions listed in AA83. The 2026 rate schedules alone do not clear the filing gate. |
| **AA84** | The remaining TY2026 planner inputs and contract review: AMT screening, exemption phaseout and itemized phaseout. On 2026-12-24 the rate schedules, the Tax Table and the Schedule P instructions were out and the Form 540 booklet was not; the entry records the missing inputs. |
| **AA79** | The TY2026 IT-201 and IT-196 instructions (NY) and D-401 (NC), which print the household credit tables, the §615 limitation, the subtraction caps, the IT-201 tax table and NC's Schedule S lines and conformity date; the 2026 IT-2105 and NC estimator worksheet alone were live on 2026-10-25. |
| **AA80** | FTB publishing the 2026 Form 540NR booklet, whose renter's credit qualification record and line 61 the review reads. Its year-pinned URL returned 404 on 2026-10-24. |
| **AA123** step 2 | The owner's fresh-session replay of the freshness auditor: the step's seed moves the replay's pinned input (`docs/ops/review-subagent-acceptance.md`, "When to re-run"), or the season-open sitting, whose step 5 is that replay. |

## Declined, with the reasoning kept so it is not re-proposed

- **W7 — ADRs for multi-paragraph "why" comments. DECLINED.** AGENTS.md §9's size
  criterion governs the INSTRUCTION FILES, which are capped because Codex
  truncates them silently. Source comments have no such cap and no such reader —
  what they have is the next person editing the line, and moving the reasoning to
  `docs/adr/` removes it from exactly there. Every defect fixed in the 09-11 and
  09-12 sessions was found by reading one of those paragraphs beside the code it
  guards. If `preflight.py`'s ~890 comment lines are the concern, the question is
  whether they are TRUE and load-bearing, not where they live.

- **W8 — renumber the fractional skill steps. DECLINED.** The fractional numbers
  are what keeps every existing cross-reference valid. `tests/test_portability.py`
  pins every `/tax-safe-harbor step N` an engine module names against the skill's
  real headings; AGENTS.md §4 cites "Step 12.7" and "Step 0.7" by number; the
  changelog and merged PR bodies cite them too. A renumber breaks a reference in
  each for a tidier sequence, and the one thing fractional numbering buys — that
  step 6.5 is visibly a later insertion between 6 and 7 — is information, not
  accretion.

- **W9 — trim `_comment_*` keys in the profile template. DECLINED for
  `foreign_holdings_detail._comment` specifically.** Measured at 2,923 characters
  of 17,663. It is not prose: it is the field-by-field schema an agent must
  follow to fill the block, and several clauses are ALARMS — "the signed amount
  MUST be recorded because the tie-out treats a `disposed` holding with no finite
  value as an unverifiable event and BLOCKS the return"; "every taxable fund needs
  a UNIQUE one"; "carry BOTH `distribution_date` and `disposition_date` when both
  occur". The agent that fills this block reads this template. The smaller keys
  are a different question and could go.

- **Epic Q's v2 parking lot — DECLINED at portability v1 (PR #66), and one of
  the four is now live again.** Recorded here because the reasons are the kind
  that get re-proposed: **plugin/marketplace packaging** (a Codex
  `.codex-plugin/plugin.json` plus a repo marketplace, a `kimi.plugin.json`, and a
  Cursor plugin — the last blocked outright because the public marketplace
  requires a PUBLIC repository, so Y1 gates it); **MCP server packaging** (one
  `.mcp.json` already serves Claude and Kimi natively, and the Codex/Cursor config
  is documented in `docs/contributing/agents-compat.md` instead); **Windows
  symlink automation**, with the superpowers workflow docs staying Claude-only;
  and **a per-agent CI matrix**, declined because there are no vendor CLI licenses
  in CI, with a monthly "agent-surface drift" re-verification checklist as the
  substitute. AA2 restored the Python/Windows CI matrix in #189; that does not
  exercise vendor agent sessions or assign an owner to the drift checklist.
  Note this is a DIFFERENT ground from the Distribution table's
  refusal of a plugin bundle below, which turns on §1 forbidding a real return in
  a hosted sandbox rather than on packaging mechanics.

- **Y3 — package `agents/lib` as a distribution. DECLINED at Q11, with a re-open
  trigger.** At Q11 the repository was not public, so there was no consumer to
  install a distribution — the largest contract change in the backlog against
  zero demand signal, and it defeats the venv-refusal guard by design. It is
  public now, verified 2026-10-15, and still has no consumer outside a clone, so
  the trigger has not fired. **Re-open when a second consumer of the engine
  exists outside a clone.**

## Rulings

Recorded rather than asked mid-flight (owner instruction 2026-09-07: document the
question, skip that task, take the next). **None is re-opened by an implementer
without the owner.** The full question, what each answer would have cost, and the
reasoning are in git history and — for those that shipped — in the changelog entry
for the PR that carried them.

| # | Question | Ruling | Date |
|---|---|---|---|
| Q1 | V3's first golden: whose return shape? | The synthetic CA + federal MFJ return, hand-computed from the worksheets. | 2026-09-07 |
| Q2 | Where do V3's model-driven runs happen, on whose budget? | Locally, on demand, before a release tag. The workflow ships DISABLED; no API key becomes a repository secret. | 2026-09-07 |
| Q3 | Which agents form V3's cross-agent matrix? | One for the first slice, growing when a second is actually in use. Cost accepted: the five-agent portability promise stays unexercised. | 2026-09-07 |
| Q4 | V6: what counts as "isolation established"? | The implementer picks the strongest mechanism the installed build supports and writes down what it does NOT stop. If nothing clears the adversarial bar, ship the sequential fallback SAYING so. | 2026-09-07 |
| Q5 | Y2's uncertified reviewer definitions. | Write the procedure, touch nothing. The digest pin makes the state visible rather than silent. | 2026-09-07 |
| Q6 | Should the toolkit SHIP a font? | Keep the declaration; ship no font. A Cyrillic or CJK name prints as empty boxes and page 1 says so. Committing a binary would widen the PII gate. | 2026-09-07 |
| Q7 | Three sibling forms, three contracts for one itemize-vs-standard election. | Require `standard_deduction` on all three. "Breaks callers" measured at 22 test edits and 3 skill paragraphs, all in this repository. Shipped #156. | 2026-09-13 |
| Q8 | May an indexed figure that changes a return DEGRADE, when §2 says STOP? | Degrade only when BOTH hold — the output is ADVISORY and the fallback UNDER-states; otherwise STOP. Now AGENTS.md §2. Shipped #158. | 2026-09-13 |
| Q9 | Should `state/ny.py` VALUE-validate filing status? | Convert. The only input that starts being refused is input already taking the wrong branch. Shipped #156. | 2026-09-13 |
| Q10 | May a skill state a figure both statutorily NAMED and FETCHED? | Yes for §164(b)(7): state the two anchors, the 101% rule and the 2030 reversion, name the cache key, pin to an engine constant by test. §2's third enumerated exception. Shipped #158. | 2026-09-13 |
| Q11 | Y3: package `agents/lib` as a distribution? | No, with a re-open trigger. See Declined above. | 2026-09-13 |
| Q12 | W3: what runs the hook before the venv exists? | A bash shim of a few lines, and W3 proceeds. Fail-DEFERRED, not fail-open. | 2026-09-13 |
| Q13 | AA3: what does MEASURED COSTS record, when no sitting on this host can meet its idle-machine precondition? | Counts, ratios and relative ordering; no absolute seconds. The hook timeout and the per-test headroom budget remain as compared thresholds, and one cold pass is re-timed only when either changes. | 2026-09-21 |
| Q14 | AA19: may the cached SALT cap override a conflicting statutory amount? | Refuse mismatches. Accept the statutory amount at cents or its nearest whole dollar (half up); a law change requires updating the schedule. AGENTS.md §2 changes with the check; the auditor edit stays gated on Y2. | 2026-10-03 |
| Q15 | AA120: what does acknowledging a MANDATORY form allow? | A draft only. The final package needs the form's result on its Form 1040 path and the form on the attachment list; the same rule covers every mandatory form, and AGENTS.md §4 changes with AA120. | 2026-11-18 |
| Q16 | AA123: should the uncomputed EIC and California family credits block final export? | Screen, then ask. Filers above the covered year's fetched limits are screened out; every other filer needs a recorded outcome before the final package. A never-asked profile is not a no. | 2026-11-18 |
| Q17 | AA133: a gift of $250 or more with no written acknowledgment? | Hold the final package until the acknowledgment is recorded or the gift is removed; drafts keep it with a banner, and nothing removes it automatically. Form 8283 joins the package for noncash gifts over $500. | 2026-11-18 |
| Q18 | How is work ordered within California-first? | Filing quality, then after-tax outcome, then ease of use. A small planning fix whose value ends on a fixed date goes ahead of filing work that cannot be used before that date. | 2026-11-18 |
| Q19 | AA121: should filed returns use the federal Tax Table rather than exact brackets? | Yes, at P2. Line 16 and the capital-gain worksheet's ordinary-tax lines follow the table the form requires; planning keeps exact brackets. | 2026-11-20 |
| Q24 | AA127 step 4: what if an added purchase redirects a larger loss into a later sale and increases the allowed loss? | Use the sale-order result and document the exception. A cap at the result without basis passing into a later sale was declined: it would cut a harvest the regulation allows. | 2026-12-02 |
| Q26 | AA159: may agents push, and merge their own pull requests, without the owner? | Yes, in this repository and for both merge tiers. Never `main`. | 2026-12-20 |
| Q27 | AA159: may local Codex review again, after the 2026-09-07 ruling? | Yes, within the owner's reserve: 10% of each 5-hour window and 20% of each week stay free on Codex and on Claude. Claude reviews when Codex is at the reserve; the GitHub bot stays off. | 2026-12-20 |
| Q28 | AA159: must a tier-2 pull request's final review round come from Codex? | Wait for Codex where possible; the owner may relax this. | 2026-12-20 |
| Q29 | AA159: whose identity do agents commit under? | The owner's GitHub user with its no-reply address, as author and committer. | 2026-12-20 |
| Q25 | AA145: should the single-year Roth ladder refuse a return the plan does not reproduce, or show its banner? | Settled by #260: the plan starts from the return's own line 10, a business return it cannot reproduce is refused, and the banner stays for the rest. | 2026-12-23 |
| Q30 | What is the toolkit for, and how is a change reviewed? | It checks a return that commercial software files, and gives year-end advice; anything outside that stops by name. At most two review rounds per pull request, one full and one of the fixes, then merge on green CI with no Codex final. Only wrong tax or advice on a supported return, a leak, a broken check or a regression blocks; the rest is recorded. Replaces Q28 and the two-clean-rounds rule. | 2026-12-23 |
| Q31 | When does the engine get new tax code? | Only for a supported household whose return or advice a plain agent, the same model without the toolkit, gets wrong. Measure that first with an invented household and `evals/second_reader.py`. A fix of a wrong figure or of a gate needs no such run. | 2026-12-26 |
| Q32 | How is the return of tax software checked? | Straight from the household's documents: a fresh agent with no tools gets the masked papers and that return (`/tax-verify` step 1). No computed return is needed, so a form year that the engine cannot make can be checked too. `/tax-parse` and `/tax-compute` are optional for it, and stay for year-end planning and for a person who wants a computed return. | 2026-12-26 |

**Open, awaiting the owner.** Each is recorded rather than asked mid-flight, as
above; the queue proceeds on the default shown until a ruling replaces it.

| # | Question | Default the queue uses | Item |
|---|---|---|---|
| Q20 | AA110: on a W-2 page whose OMB control number shares the SSN heading's line, an SSN beginning 1545 with its fifth digit unmapped prints eight digits. Drop the exemption there (A), which also refuses a page whose OMB hyphen is unmapped, or keep it only for control numbers listed from the official forms (B)? | A: refuse that page. A refusal is recovered by re-export or a local transcription; a printed identifier is not (AGENTS.md §1). | AA110 step 3 |
| Q21 | AA110: may a whitespace-grouped reading cross into a non-financial named column (Spouse, Note) beside an identifier column? It changes AA109's documented rule. | No step until ruled, and then measured with AA116 step 1's harness first. | AA110 |
| Q22 | AA116: does the layout `SSN \| 850 \| 12 500 \| 1`, which a real cut identifier also produces, stay masked for good, recovered through #134's transcription path? | Yes: step 2 frees only what the harness shows adds no leak and no lost figure. | AA116 step 2 |
| Q23 | AA127 step 4: matched in the order of sale, a loss can meet shares the same plan sold earlier. Does it count as deferred into that lot's basis, or move with that lot's loss? | Deferred, the side that under-states the harvest. | AA127 step 4 |

Q13's "per-test headroom budget" is two constants, the per-test rate and the
absolute minimum under it. Which constants re-time a cold pass when they change
is stated once, in `skill-invariants.sh`'s MEASURED COSTS block; the row above
keeps the owner's words.

---

## Distribution

Carried forward from the 2026-08-12 review, because it is the live plan and not a
finding. **The landing point is fixed by AGENTS.md §1, not chosen:** "never run a
real return on a vendor cloud VM" applies to every hosted channel including a chat
sandbox, so **every hosted channel is advisory-only and PII-free; filing is always
local.** The funnel has one shape and `docs/QUICKSTART.md` is its landing page.

| Option | Verdict |
|---|---|
| **GitHub-native** — publish, add topics, let the aggregators that index public `SKILL.md` repos find it | **Foundation.** It is Y1 anyway. |
| **Skill-upload channel** — the advisory skill in Claude.ai and the plugin marketplaces | **Yes.** Reaches non-developers; the chat→clone jump is the weak link. |
| **Plugin bundle of the whole toolkit** | **No.** §1 blocks real returns in a hosted sandbox, so it only serves local-agent users, who can already clone. |
| **Seasonal posts** timed to Oct 15 / Jan 15 / season open | **Yes.** Highest-intent traffic available, no infrastructure; one-shot, so it needs Y1 first. |

**Competitive context.** `filedcom/opentax` and `habutax` already occupy "an
open-source tax engine exists". The differentiation is not the engine — it is the
integrity chain (parse ledger → tie-out gate → capability gate → source-pinned law
→ limitations manifest) and running natively across five agents. The README must
say that in its first screen.

---

## Shipped

The index. Narrative lives in `docs/changelog/` — one file per epic, listed in
`docs/changelog/README.md`. Pull-request numbers restarted at #1 when the
repository was recreated on 2026-10-10, so one number can name two pull
requests. A row writes the private repository's (`tax-prep-skills-private`)
as `old #N` and this repository's as `#N`; the test checks each against its
own side of the recreation, commit `0a05d0c`, whose history holds every old
merge.

| Item | PRs | Remaining scope / follow-ups |
|---|---|---|
| AA23 | old #203, old #204, old #205, old #206, old #217 | — |
| V0 | old #85 | — |
| V1 | old #109, old #110, old #111 | — |
| V2 | old #108 | — |
| V3 | old #97, old #98, old #107, old #116, old #117, old #141 | — |
| V4 | old #87 | the auditor's `_provenance` check shipped with Y2 in #7 |
| V5 | old #103, old #104 | — |
| V6 | old #99, old #100, old #101, old #106 | — |
| V7 | old #115 | needs `TAX_WORKSPACE` set, or it isolates nothing |
| V8 | old #91 | — |
| V9 | old #92 | — |
| V10 | old #93, old #102, old #139, old #140 | — |
| V11 | old #95 | — |
| W1 | old #90 | — |
| W2 | old #148, old #149, old #150, old #151, old #152 | — |
| W3 | old #163, old #164, old #230 | Single invariant-pass runtime; cheap Bash change boundary and red memory preserved. |
| W4 | old #90, old #118 | the MEASURED COSTS seconds were retired by Q13 rather than re-measured |
| W5 | old #90, old #166 | Floor-reading follow-up shipped as W5a; its remaining comparisons are listed below. |
| W5a | old #191 | the matrix legs, the tool targets, `MIN_PYTHON` and the prose still state the floor, compared rather than read; the lock headers are uv's record and stay |
| W6 | old #105 | — |
| W10 | old #208, old #209, old #210, old #211, old #227 | Registry and wiring; generic year-bound adjustment workpapers and explicit local-tax routing. |
| W11 | old #226 | Shared state true-up specification; public report behavior retained and NY timing-note crash fixed. |
| W12 | old #225 | Test-owned hook input declarations and independent read/import audit. |
| X1 | old #89 | the auditor's keying note was corrected with Y2 in #7 |
| X2 | old #86 | — |
| X3 | old #88 | — |
| X4 | old #110, old #142 | — |
| X5 | old #143, old #144, old #155 | Wrapped and paired limit detection completed under X9. |
| X6 | old #154 | The statutory SALT step schedule remains the fallback; #216 requires cached amounts to agree at cents or the nearest whole dollar (half up), before phasedown. |
| X7 | old #218 | future-sale tax and chained wash-sale repricing remain outside the replacement basis plan |
| X8 | old #159 | Engine entry-point status validation: direct checks or declared delegation probed at both ends |
| X9 | old #228 | Wrapped and paired amounts, Markdown block boundaries, code/CLI handling and shared figure gates. |
| X10 | old #224 | Roth catch-up split, confirmed HSA eligibility and fetched per-account state conformity. |
| Y2 | #7 | The figures still unpublished on 2026-10-12 are Y8, and Y2's review filed AA52-AA54. |
| Y4 | old #112 | — |
| Y5 | old #113 | — |
| Y6 | old #114, old #119, old #165 | — |
| Y7 | old #120 | no Windows coverage — the Windows job runs two modules |
| Z4 | old #219 | TY2025 full-year D-400; other form years and farmer/annualized NC-40 worksheets remain manual |
| Z5 | old #220 | TY2025 excise; separate households and special federal normalization remain out of scope. Harvest pricing shipped as Z6. |
| Z6 | old #223 | WA excise harvest pricing, crypto domicile workpapers and separate WFTC reminder. |
| Z8 | old #221 | TY2025 NY source allocations and NYC IT-360.1; other-state returns/credits, MFS, mixed spouses, IT-230 ratios and IT-203 Yonkers remain manual/refused; NY forecasts are skipped |
| Z1 | old #123, old #124-old #137 | IT-201 remains full-year NY resident only. Reviewed TY2025 IT-203 and NYC IT-360.1 plans shipped as Z8; statutory second residency and other taxable-state returns retain their gates. AA13 supplies IT-201 line 47a, and AA12 supplies whole-year Yonkers line 55 or non-joint nonresident line 56. IT-201 part-year City/Yonkers lines 50/57, special condition Y1, joint Y-203, IT-196 worksheets, other taxes, refundable-credit amounts, use tax and city-level day counts retain manual work or refusals on `meta.limitations`. |
| Z2 | old #130 | City taxable income, the City household credit, the MCTMT and the line-58 caps; the City resident tax, line 47a, came later with AA13, and Yonkers lines 55-56 with AA12 |
| Z3 | old #131 | — |
| Z7 | old #121 | domicile as a GATE is deliberately not modeled |
| AA1 | old #171 | the EIC is DISCLOSED, not computed — out of persona by the 2026-07-12 ruling |
| AA3 | old #172 | Whole-suite count removed by AA8, pass timing added by AA9, and review leftovers addressed by AA10. The timing lint's accepted limits remain listed under AA10. |
| AA7 | old #174 | IT-201 remains resident-only; IT-203 uses the declared plan in #221, while other taxable-state obligations retain their gates |
| AA13 | old #175 | IT-201 part-year City line 50 remains manual/refused; reviewed TY2025 IT-203 NYC IT-360.1 plans shipped as Z8. |
| AA11 | old #175 | — |
| AA12 | old #176 | Part-year Yonkers, special condition Y1 and joint Y-203 remain refused/manual. Line-58 guards and household-method checks shipped as AA15, AA29, AA30 and AA32. |
| AA6 | old #178 | three blocks cannot be sized from public data (statutory residency in a second state, a PFIC event, out-of-state income other than a commute); the figures are tax year 2023 and need a yearly refresh |
| AA16 | old #179 | The compute step forms modified AGI. AA23 re-prices the SALT phasedown from recorded inputs; legacy or unsupported planning inputs retain held-baseline caveats. PTET still holds Schedule A. |
| AA20 | old #180 | AA23 re-prices supported Schedule A inputs, including medical/SALT limits, confirmed charitable caps, elections and §68. Legacy or unsupported inputs stay held with caveats or refuse where required. |
| AA21 | old #181 | Complete Schedule A forecasts re-price under AA23; the legacy declared-total path retains its warning. Non-itemizer §170(p) support shipped as AA22. |
| AA22 | old #182 | AA23 owns the itemize-or-standard election. Gifts remain declared inputs; an unfetched required cap refuses until its block is fetched. The note's acknowledgment-threshold policy remains the owner's call. |
| AA25 | old #185 | Exposure-scan dependence is verified under AA26; its remaining test limits are listed below. |
| AA4 | old #184 | Walk shape remains pinned; AA24 added comparison with the configured timeout. |
| AA5 | old #186 | — |
| AA8 | old #186 | the suite's size is stated nowhere, and the scale row's "about twice" a cold pass is a reader's to keep, not a check's |
| AA17 | old #188 | a part-year return across the border is blocked, not modeled, and so is a non-citizen's dual-status federal year |
| AA14 | old #189 | a cache without `table_bases` gets a note, and the row can be a dollar off either way; the TY2026 check is Y8 |
| AA27 | old #189 | — |
| AA28 | old #190 | the TY2026 `table_bases` check is Y8 |
| AA29 | old #192 | AA30 moved household screening to Step 0.7; AA32 requires computation methods beside flagged household values. A typed method is not a receipt-bound proof. |
| AA18 | old #193 | an acknowledged territory return adds the excluded income back by hand; a territory mailing address on a stateside resident blocks too, the degrade direction |
| AA31 | old #194 | — |
| AA30 | old #195 | AA32 added household computation methods; an acknowledged unsupported household's City or Yonkers tax remains manual. Supported Z8 plans use their variant guards. |
| AA35 | old #238 | Verified federal/CA charitable vintage ledgers through setup, computation and rollover; missing worksheets require explicit resolution. |
| AA36 | old #240 | Local paystub intake reconciles confirmed jobs into projection YTD with source and period evidence, masked extraction and secured publication. |
| AA37 | old #241 | Confirmed regular Social Security worksheets reprice taxable benefits across scenario stacks and Roth rungs; the original income frame and covered-year evidence remain bound. |
| AA38 | old #242 | Reviewed full-year TY2025 CA/NY/NC state/local liability reprices independently in scenarios and Roth sweeps; missing worksheets, allocations and unreviewed form years stay named limitations. |
| AA39 | old #243 | Independent primary/spouse Form 8606 worksheets bind owned IRA balances and source allocations, preserve separate closing basis through rollover, and label individual reports and Roth planning. |
| AA40 | old #244 | Account-specific crypto FIFO moves reviewed original lot slices through owned transfer links; missing inventory/evidence blocks completion and untagged universal imports from 2025 are diagnostic-only. |
| AA41 | #6 | Reviewed years TY2023-2025 only: the TY2026 boxes are AA48, the cases that block for good AA47, a per-row broker-proceeds tie AA49, a narrower event map AA50, the 1099-DA boxes it never names AA59. |
| AA19 | old #216, #7 | — |
| AA51 | #7 | A PDF the auditor's own fetch saves outside the export stays unread by decision, so such a figure goes UNVERIFIED; the export and the engine still answer four questions differently, filed as AA52. |
| AA55 | #10 | Input boxes only: TY2026's Form 8949 boxes are AA48, and the 1099-DA boxes the import never names are AA59. |
| AA59 | #12 | CA and NY 1099 withholding blocks the tie-out until AA60 routes it; the TY2023-2024 Form 1099-B boxes are AA61, specific identification AA62, local tax no return here claims AA63. |
| AA77 | #15 | Schedule P Part II only: Part III's credit limits start from Form 540 line 35, after the exemption credits, and are AA72's. |
| AA75 | #16 | — |
| AA68 | #17 | The CA family credits (lines 75-77), FTB 3506 and the renter's credit carry manual notes rather than computing. |
| AA60 | #18 | Withholding for a state no return here prepares stays an advisory other_state_withholding record with a state-coded breakdown. |
| AA69 | #19 | Reviewed TY2025 form only; a claimable child's Schedule P line 22 exemption limit refuses rather than computing. |
| AA70 | #20 | A payment entered twice under two payment ids is guarded only by the ca_verified reconciliation. |
| AA71 | #21 | The section 17145(d) fund-of-funds exception is a review step, not an input; the taxable state refund is not cross-checked against Schedule 1. |
| AA65 | #22 | Prior-year unemployment repayments over $3,000 need their own worksheet. |
| AA67 | #23 | Boxes 2, 9, 10 and 15 refuse until they have routes; box 1 rents are AA73's. |
| AA66 | #24 | Gambling losses stay a manual worksheet; CA lottery winnings not on a W-2G use the manual Schedule CA path. |
| AA64 | #25 | The continuous-use December 2026 forms need re-reading at each season open for TY2027-2028. |
| AA52 | #26 | — |
| AA54 | #26 | — |
| AA76 | #26 | Regular method only; annualized, farmer and waiver cases need their own worksheet. |
| AA62 | #27 | A taxpayer who specifically identified lots prepares those lots and Form 8949 externally. |
| AA58 | #28, #259 | — |
| AA57 | #29 | The cause of the dispatch-only period was never established. |
| AA72 | #30 | A disregarded single-member LLC owner's PTET credit refuses. |
| AA73 | #31 | Reviewed residential_rental_v1 scope only; vacation, commercial, royalty and disposition cases stay blocked. |
| AA74 | #32 | TY2025 only; the renter's credit six-month residency test is not checked. |
| AA43 | #33 | Reviewed TY2025 form year only: TY2026 mid-year runs refuse until that year is reviewed. |
| AA42 | #34 | The IRMAA dollar figure needs the premium-year table CMS publishes the November before, so a mid-year run normally reports MAGI only. |
| AA53 | #34 | — |
| AA81 | #40 | Rows sharing every field become questions in `answers.md`, not refusals; the review reads only the profile. |
| AA78 | #41 | Regular credit only: an AMT foreign tax credit, or a positive prior-year AMT credit, still needs the full Form 6251 worksheet. |
| AA82 | #42 | — |
| AA61 | #43 | — |
| AA85 | #49 | — |
| AA56 | #53 | — |
| AA46 | #50, #57 | Arbitrary recursive field diffs stay out, and a separate `/tax-diff` skill is demand-gated. |
| AA63 | #62 | Advisory only: no local return is computed, and a flat head tax is recorded nowhere. |
| AA50 | #63 | FIFO matching still prices every lot slice in exact fractions, the import's remaining cost. |
| AA47 | #44, #45, #46, #47, #60, #64, #66 | A first-sale NFT form (box 11c) and a date moved into a later year still refuse, and the collectible 28% rate stays unmodeled. |
| AA49 | #51, #67 | A stale import whose own figures still agree with each other can offset an equity over-merge of the same size; closing it needs each ledgered 1099-DA linked to its broker form's ID. |
| AA45 | #71 | A filing-year plan whose return records the owner's IRA flows or Dec 31 value refuses; future CA years wait on AA84; refundable credits are not repriced. |
| AA86 | #73 | — |
| AA89 | #76, #77, #80 | Unlettered columns retain the heading reach until a first entry establishes a chain; late first entries require a lettered or numbered caption. A nine-digit run just above an SSN label whose own box is blank is masked (a ZIP+4 above a 1099's empty recipient TIN, a FEIN typed without its hyphen above FTB 593's empty individual row), the safe direction. |
| AA88 | #81 | An overlay on a wrapped heading's lower row, or rotated off its row, printed whole until AA91 (#85). Digits interleaved with an identifier label leave with it, a misregistered value on the label included, the safe direction. |
| AA44 | #69, #70, #82 | No software-produced return PDF has been read yet: check the first real import's report table by table. Birth dates, residency, credit eligibility and continuation dependents stay interview questions; a Side 4 figure off its printed cents row is asked. |
| AA90 | #84 | Only IT-213's exact "SSN or ITIN" heading gets the long column reach. Forms 2848 and 8821 printed whole until AA93 (#88). |
| AA91 | #85 | What still prints is AA92. A rotated word touching a label goes whole only as nine digits running on together, and only its glyphs on the label's own line go otherwise, the safe direction. |
| AA93 | #88 | A bare nine-digit EIN in Form 2848's EIN field, beside its SSN fields, masks as an SSN, the safe direction; hyphenated it stays. |
| AA92 | #87 | Still printing, as on main: an SSN tracked past a word's gap, or with a space glyph drawn elsewhere between its digits in the stream; split beside a separator on a level page, which AA95 (#91) masks under a label only. A date joined to a number by position alone, at 90 degrees or more, goes as an SSN would, the safe direction. Form 1042-S's "Recipient's U.S. TIN" was no label until AA94 (#90). |
| AA94 | #90 | Only box 13i's dotted "U.S." before TIN labels; recipient GIIN and FTIN headings, and "Payer's TIN", stay unlabelled. |
| AA95 | #91 | Label-only: an unlabelled split prints whole, as does one page text breaks across lines on a steep page; one only position ties to its label printed whole until AA96 (#94). A split-shaped figure on the line under a label, or in a cell a label governs, masks as an SSN, the safe direction. The delimiter pattern, filename refusal, redactor and pre-commit gate keep the contiguous spellings. |
| AA97 | #93 | A value is a label's own only straight after it. One further along its row, or after other words ("SSN (last 4): XXX-XX-1234"), leaves the label governing the line under it, which masks an identifier-shaped figure there, the safe direction. A split straight after its label never counts as its value (AA95). The SSN under a label whose row prints an identifier-shaped figure far across it with nothing between, which page text joins straight after the label, printed whole until AA98 (#96). |
| AA96 | #94 | Split runs are positional targets only, never a sign that a label's value is there. Still printing: an unlabelled split. On a tilted page the overlay pass drops a split under a label whole, as on main, so its last four is lost. A split-shaped figure a label governs by position masks as an SSN, and one after a heading wrapped onto "number" makes the heading a label, which then masks nine-digit figures down its column, the safe direction. Two governed runs sharing digits mask whole, their neighbour's digits included. |
| AA99 | #97 | A run governed on neither the original page nor the cleaned one still prints, as on main. A figure whose digits match a run governed on the original page masks wherever it prints, the safe direction. |
| AA98 | #96 | A value is a label's own only within `_BESIDE` heights of the label or its dot leader. One further along its row leaves the label governing the line under it, which masks an identifier-shaped figure there, the safe direction. The overlay pass still decides which copies to keep as page text reads labels. |
| AA127 | #128, #146, #158, #185, #188, #189, #220 | OPEN: no lot clears §1091 until `transaction_coverage` covers the window (#128); a purchase of another ticker needs a reviewed decision and a shared purchase holds the later lot (#146); every lot states `tax_advantaged`, a separate return each owner, and an unsold lot's own purchase holds the lots it may replace (#158); the report names the sale it assumes and the dates its figures hold for (#185); the effects by year (#188); matching in the order of the plan's sales, each order the file leaves open priced or held (#189). Step 5a holds ambiguous harvest inputs. Step 5b remains open. |
| AA125 | #130, #192, #221 | the summed savings line is gone (#130); each 1099-Q is reconciled to its student's worksheet and the credit it serves, and Form 8863 recomputed where one exists (#192). Household education elections are compared together. AA147 shipped; AA148–AA151 track the other follow-ups. |
| AA118 | #131, #197, #198 | `reviewed_years` in the state registry is the one source of form years; `capabilities --coverage` runs at setup, and a year nobody reviewed stops before the documents are read. |
| AA117 | #194, #195, #196 | — |
| AA119 | #199, #200, #201, #202 | — |
| AA135 | #203, #204 | — |
| AA110 | #207, #208, #209 | A six-digit piece of an identifier in its own column prints, since the masker needs nine digits. A whitespace-grouped identifier cut between the identifier column and a named one prints too: masking it would mask grouped amounts. No step until the owner rules. |
| AA111 | #210, #211, #212, #213 | — |
| AA136 | #132 | `material_evidence.json` binds each material outcome to its evidence and the receipt; deleting it together with the receipt drops items recorded only through the CLI, while required forms, W-2 boxes, sources and filing inputs are re-derived. A Marketplace filer with no advance credit is held to a draft until AA120. |
| AA128 | #133 | W-2 boxes 1 and 2 by word-boundary form match; a declared blank beside other W-2 amounts stays open. |
| AA116 | #134, #205, #206 | Both rules that would free a grouped amount printed new identifiers in the measurement, so the masks stay and the figure is recovered by local transcription. |
| AA112 | #135 | Per-page digests of a long PDF and the crypto JSON are AA139's. |
| AA130 | #136 | Related forms need distinct series ids; overlap and expected-form evidence are AA139's. |
| AA132 | #137 | Estimate date bounds and double entry are AA138's. |
| AA129 | #138 | Line 13 rounds to the cent by float, one cent from half-up at times; an SE deduction also typed into the remaining adjustments is not detectable; Form 8959 Part II is AA137's. |
| AA114 | #139 | Freshness against new legislation is the cache-level STALE review and the season-open audit, not a window on each figure; any `.gov` host is accepted for a state pin; the wage base is AA137's. |
| AA113 | #140 | Medicare wages above box 1 and excess Social Security against box 4 are AA137's. |
| AA115 | #141, #232, #260 | OPEN: the TY2025 release households, one of them joint, and five whole households with their plans shipped; the comparison with commercial software and the additional filing paths remain. |
| AA138 | #147 | An estimate after the fourth installment needs `late_credit_confirmed`, a payment matching another needs separate remittances, and line 10 sits inside line 31. A one-day or one-cent near miss and a separate return's line 10 allocation are AA140's; a typed 0 on line 10 is the user's statement; Form 2210 does not date an early Form 4868 payment; the evals score a recorded 0 against a golden null. |
| AA137 | #148, #149, #150, #151 | Form 8959 Part II from Schedule SE with sourced floors under lines 2, 3, 4 and 17; the Medicare screens read box 5, never below line 1a; boxes 4 and 6 are informational; excess Social Security is checked per person and employer, a railroad employee's share bounded. Part I with no Schedule SE earnings is the reviewed other-taxes outcome's, as on a wage-only return; Form 8959 tax also left in `remaining_other_taxes` beside the confirmation is not detectable; the projection still screens Medicare on line 1a; employer identity and an excess typed into line 31 alone are AA140's. |
| AA139 | #152, #153, #154, #155 | Every dollar of Box 1a is routed, with a reviewed personal routing on any business return; an overlap needs a separate bound evidence file; each received form clears one expected entry; a long PDF and each crypto CSV bind to one digest. A rental 1099-K has no route, books are required only for the NEC and K pair across the household, and the intake prompt lists a missing payer once; a 1099 inside a consolidated statement is AA140's; the crypto JSON's digests are self-reported. |
| AA140 | #159, #160, #161 | Excess Social Security is grouped by W-2 Box b EIN, a positive credit needing one on each of that employee's W-2s; an included 1099-NEC or 1099-K carries its amount, which the consolidated statement must cover, and a statement's own Box 1a is routed and counts as a 1099-K; a balance-due row beside a late installment and a following-year estimate beside line 10 need separate remittances, and line 10 off a joint return needs the Form 4868 ownership. A railroad bound by employer, a mistyped EIN, an included 1099-MISC and two payment row shapes are AA141's. |
| AA142 | #222, #225, #226, #241, #242, #243, #244, #246, #261 | OPEN: employers, railroad tax, payments, donated goods, Form 8938, the Tax Table ceiling, the FBAR rate, Marketplace screening and the special-rate gain stops shipped. Forms 1116 and 8962 keep the gaps in Open. |
| AA161 | #263, #265, #266 | A plan over the business deduction's income limit prices Form 8995-A for one business. Two of them, a separately worked form and a business that does not qualify are refused by name; a deduction held from a K-1 shrinks there by the most it can, so the cost can read high. A plan holds the return's lines 17, 20 and 23. |
| AA163 | #275 | — |
| AA162 | #279 | One page answers "what can I still do by December 31?": each move alone and all of them together, federal and California. |
| AA147 | #280 | Form 8863 is worked again from each student's expenses on every return that claims a credit. |
| AA143 | #261 | Closed as a stop: a Form 2555 claim holds the return. The worksheet itself was not built (#251). |
| AA144 | #229 | — |
| AA145 | #260, #263 | A forecast year of the multi-year Roth plan leaves out the business deduction from REIT dividends. |
| AA146 | #231 | — |
| AA152 | #233 | — |
| AA153 | #234 | — |
| AA154 | #237 | 2026 follows the draft forms of May 2026; check the final ones at season open. A rental, a K-1 and several trades above the threshold take the filer's own reviewed form. |
| AA155 | #238 | A Form 1099-K capital sale prints in Box B/E rather than C/F; a Form 1099-B with a negative total of proceeds is refused. |
| AA156 | #240 | Joint ventures and shared ownership are refused by name. |
| AA157 | #235 | SIMPLE and partnership plans and a solo catch-up are refused by name. |
| AA158 | #236 | One Publication 974 worksheet cannot serve two Marketplace policies; record one per policy. |
| AA141 | #164, #165, #166, #167 | Two or more balance-due rows each need separate remittances confirmed; related employer names with different EINs need a reviewed outcome when merging them lowers the credit; a railroad employee's share is bounded by employer, Social Security counted on that employer's own wages; an included 1099-MISC carries its amounts, which the statement must cover. Two faults in one W-2 pair, Tier 1 withheld below the maximum and a remittance typed as both kinds are AA142's; one included form linked into two statements rests on the series id, and a joint Form 4868 payment typed as a row on both separate returns on the `federal_review` confirmation. |
| AA122 | #168, #174 | Boxes 2b and 2d and the 1099-B collectibles mark hold the final package; the engine works the 28% Rate Gain, Unrecaptured Section 1250 Gain and Schedule D Tax Worksheets where it sources every line, and keeps a reviewed figure, bounded both ways, where it does not; Form 4952 line 4g is asked beside investment interest and bounded by 4b plus 4e. The worksheet's table lines wait on AA121; collectibles without a mark, a §1202 exclusion, Form 6251 Part III and a Form 4952 election off Schedule A are AA142's. |
| AA134 | #169, #175 | Each Form 8938 asset records its owner, values, valuation method and source; a joint return counts a joint asset once, a separate return half toward the threshold and whole in the report; an interest valued by its distributions counts one last-day value in both tests; a non-boolean verdict or a non-object section is refused. The currency rate, the asset type and the owner labels are the filer's to get right; the package's ceiling and its `false` check are AA142's. |
| AA121 | #177 | Form 1040 line 16 below the ceiling, the QDCG worksheet's lines 22 and 24 and the Schedule D Tax Worksheet's lines 44 and 46 price their amounts with the fetched Tax Table, read at the cent; the opt-in `federal.tax_table` block pins each segment's first and last row against the cached brackets, and a cache without its ceiling refuses every return. Planning stays on exact brackets. A ceiling misread low with re-copied pins is AA142's; Form 2555's stacking is AA143. |
| AA120 | #178, #186 | The two Form 1095-A questions decide whether Form 8962 is required. A reviewed Form 8962, held to its identities, Table 5 by line 5's band, the fetched poverty lines and every Form 1095-A in the ledger, skipped ones proven void or superseded, carries line 26 to Schedule 3 line 9 and line 29 to Schedule 2 line 1a and reaches a final package. Line 24 is the reviewer's figure and a Part IV allocation stays a draft; what can over-state a return is AA142's. |
| AA133 | #170 | Each itemized gift needs its acknowledgment, and over $5,000 per item or group of similar items its appraisal, securities excepted; Form 8283 is listed over $500 of noncash gifts and in a carryover year; a vehicle the charity sold needs its Form 1098-C; a California-only itemizer is held. Intellectual property and inventory are asked for an appraisal they do not need, the safe direction, and the securities and vehicle labels are the reviewer's; a household item not in good used condition and a vehicle the charity used are AA142's. |
| AA124 | #171, #172 | Foreign tax paid is a ledger category; the simplified credit needs every §904(j) condition, deducting or not claiming has a path, and Form 1116 needs each category's lines, Schedule B by origin year and a reviewed outcome, carryovers following one path from compute to rollover. The election's limit compares tax paid rather than creditable tax, and a high-tax kickout can refuse a correct external line 14, both the safe direction; the loose line 18 bound and line 17 are AA142's. |
| AA126 | #191 | NIIT and Medicare MAGI from line 11 plus each rung's change; IRMAA from the premium-year cache, a premium cost for entered enrollment, and an unusable cache refused only with a beneficiary. Form 8815 interest is not added back (a caveat); an unanswered `lives_abroad` without a beneficiary leaves NIIT out under a banner; the recompute's level is AA144-AA146's. |
| AA123 | #190 | OPEN: a California return the covered-year FTB 3514 limits do not rule out needs a reviewed family-credit outcome at final export; a claim they rule out, or one recorded as computed, is refused, and a claim needs both limits with covered-year provenance. The federal EIC is step 2, waiting on the owner's replay; what step 1 left is in the Open entry. |
| AA109 | #124 | A header label reaches a value one cell off its column, past a blank row or under a header wrapped over two rows, and a dependents row one cell off its header masks in CSV and Excel. Whole values bound every crossing run; only routing, account and transit columns keep nine digits, and a comb in any other named column masks. A whole date stays whole only in an owned date column or under a flag label, so a count before a date beside any other label masks both, the safe direction. An unknown PDF glyph is a possible digit at any width, and only an IRS OMB number is metadata. What it left is AA110. |
| AA106 | #121 | Partially readable identifier fields refuse before extraction returns: overlaid on a label, crossed by letters or rows, or with some digits mapped. No glyph is decoded. An unknown glyph is a possible digit only within the widths of readable digits in its own font, so an unmapped dash or checkbox beside readable figures does not refuse the page. What it left is in AA109. |
| AA108 | #120 | A header label introduces a comb or dashed value crossing cells on the next row only, and a whole comb past a spacer or another cell on the label's row masks. A filled label stays open for variant spellings below it. A flag beside a whole date keeps both. What it left is AA109. |
| AA107 | #116, #117, #118 | A table row is read as one line for a comb its cells cut apart that a label on the row introduces, a dependent's comb after a whole one included. A label whose own value is a spaced comb still governs variant spellings below it. The gate bounds a candidate where its digits change script. What it left is AA108. |
| AA105 | #114 | The gate reads identifier spellings with one awk tokenizer that keeps byte spans for exact allowlisting, in linear time on macOS; a digit of another script cannot hide nine ASCII or fullwidth digits. The masker reads a comb with a soft hyphen in every gap. What it left is AA106 and AA107. |
| AA104 | #113 | Digest cleanup and both filename rules block when their tool fails, an early `grep -q` match included. The report keeps one row per real path and refusal. |
| AA103 | #110, #111 | The view reads the remaining spellings and adds to what is printed. Which drawn-over digits stay is decided from the printed labels alone. Nine unreadable glyphs of two kinds in a row refuse the read, and a heading in an unmapped font refuses too. The gate reads Unicode spellings, and ASCII lines take a pattern their size. What it left is AA104 and AA105. |
| AA102 | #107, #108 | The view of the text adds to what is printed and never replaces it; positional readers keep the printed text's labels and values. `(cid:N)` needs a label, and a wrapped value must open its line or follow its label. A stack under a label with each group alone on its line masks, even an amount with its cents on their own row. Spellings it left are AA103. |
| AA101 | #101 | Sixteen marks read as a dash; tight they mask with no label, set apart they need one. A real figure in that tight shape masks, as its hyphen spelling does, and a spaced figure-shaped filename refuses with a rename message. Spellings it left are AA102. |
| AA100 | #99 | Runs and text rules resolve together on the source; boundaries that disagree keep no digit. That can take digits beside an SSN: a number sharing eight of its digits, or the cents of an amount drawn against its box. An SSN with a typographic dash printed whole until AA101. |
| AA87 | #74 | Identifiers past its reaches (FTB 3532, Forms 1095-A/B/C, Schedule EIC, Form 8332, IT-201's dependents 6 and 7) are AA89, and an SSN drawn over its own label is AA88; a page that masks its first dependent and prints the next in full still leaks. |
| AA34 | old #207 | AA23 now supplies provisional QBI when re-pricing §68; legacy or unsupported inputs retain the held path and its caveats. |
| AA32 | old #202 | an agent that types a household line can type its method too; a receipt binding would close it |
| AA26 | old #201 | the scan call for a bounded command naming archive outside `archive/YYYY` has no test; the `git` and `rg` tests pin less than their names |
| AA10 | old #200 | outside MEASURED COSTS the timing rule reads whole-line comments only, and catches no duration in words |
| AA33 | old #199 | The permissions-hook absolute-timing rule reads whole-line comments only, as recorded under AA10; this is separate from X9's tax-figure prose lint. |
| AA24 | old #198 | it prices the walk only when the walk ran past a second, and reads its timeout from `settings.json` |
| AA9 | old #197 | it times the pytest pass, not the selector and scan around it |
| AA2 | old #189 | the first green full matrix on `main` ran on #189's merge |
| AA15 | old #188 | AA29 checks flagged household values and the line-58 floor even for a typed total; AA32 adds method markers, which remain unbound to a computation receipt. |
| Q7 | old #156 | — |
| Q9 | old #156 | — |
| Q8 | old #158 | — |
| Q10 | old #158 | — |
| hygiene | old #160, old #161, old #162, old #167 | Changes outside named backlog items; narrated in `docs/changelog/`. |

Epics I through U shipped earlier; see `docs/changelog/README.md` for the
per-epic index and `epic-R-U.md` for R1's audit baseline.
