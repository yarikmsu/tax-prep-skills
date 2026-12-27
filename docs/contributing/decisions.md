# Decisions, and what shipped

What the owner ruled, what was declined and why, and an index of the shipped work.
Code, tests and these documents cite a ruling by its number, such as Q13.

This file lists no open work. The owner keeps the one list of open work outside the
repository (2026-12-26). It replaced `docs/roadmap/BACKLOG.md`, whose last version is in
the [history](https://github.com/yarikmsu/tax-prep-skills/blob/02a5133d/docs/roadmap/BACKLOG.md).

## Rulings

**An implementer does not re-open a ruling without the owner.** The full question, what each
answer would have cost, and the reasoning are in git history and, for those that shipped, in
the changelog entry of the pull request that carried them.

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
| Q11 | Y3: package `agents/lib` as a distribution? | No, with a re-open trigger. See Declined below. | 2026-09-13 |
| Q12 | W3: what runs the hook before the venv exists? | A bash shim of a few lines, and W3 proceeds. Fail-DEFERRED, not fail-open. | 2026-09-13 |
| Q13 | AA3: what does MEASURED COSTS record, when no sitting on this host can meet its idle-machine precondition? | Counts, ratios and relative ordering; no absolute seconds. The hook timeout and the per-test headroom budget remain as compared thresholds, and one cold pass is re-timed only when either changes. | 2026-09-21 |
| Q14 | AA19: may the cached SALT cap override a conflicting statutory amount? | Refuse mismatches. Accept the statutory amount at cents or its nearest whole dollar (half up); a law change requires updating the schedule. AGENTS.md §2 changes with the check; the auditor edit stays gated on Y2. | 2026-10-03 |
| Q15 | AA120: what does acknowledging a MANDATORY form allow? | A draft only. The final package needs the form's result on its Form 1040 path and the form on the attachment list; the same rule covers every mandatory form, and AGENTS.md §4 changes with AA120. | 2026-11-18 |
| Q16 | AA123: should the uncomputed EIC and California family credits block final export? | Screen, then ask. Filers above the covered year's fetched limits are screened out; every other filer needs a recorded outcome before the final package. A never-asked profile is not a no. | 2026-11-18 |
| Q17 | AA133: a gift of $250 or more with no written acknowledgment? | Hold the final package until the acknowledgment is recorded or the gift is removed; drafts keep it with a banner, and nothing removes it automatically. Form 8283 joins the package for noncash gifts over $500. | 2026-11-18 |
| Q18 | How is work ordered within California-first? | Filing quality, then after-tax outcome, then ease of use. A small planning fix whose value ends on a fixed date goes ahead of filing work that cannot be used before that date. | 2026-11-18 |
| Q19 | AA121: should filed returns use the federal Tax Table rather than exact brackets? | Yes, at P2. Line 16 and the capital-gain worksheet's ordinary-tax lines follow the table the form requires; planning keeps exact brackets. | 2026-11-20 |
| Q24 | AA127 step 4: what if an added purchase redirects a larger loss into a later sale and increases the allowed loss? | Use the sale-order result and document the exception. A cap at the result without basis passing into a later sale was declined: it would cut a harvest the regulation allows. | 2026-12-02 |
| Q25 | AA145: should the single-year Roth ladder refuse a return the plan does not reproduce, or show its banner? | Settled by #260: the plan starts from the return's own line 10, a business return it cannot reproduce is refused, and the banner stays for the rest. | 2026-12-23 |
| Q26 | AA159: may agents push, and merge their own pull requests, without the owner? | Yes, in this repository and for both merge tiers. Never `main`. | 2026-12-20 |
| Q27 | AA159: may local Codex review again, after the 2026-09-07 ruling? | Yes, within the owner's reserve: 10% of each 5-hour window and 20% of each week stay free on Codex and on Claude. Claude reviews when Codex is at the reserve; the GitHub bot stays off. | 2026-12-20 |
| Q28 | AA159: must a tier-2 pull request's final review round come from Codex? | Wait for Codex where possible; the owner may relax this. | 2026-12-20 |
| Q29 | AA159: whose identity do agents commit under? | The owner's GitHub user with its no-reply address, as author and committer. | 2026-12-20 |
| Q30 | What is the toolkit for, and how is a change reviewed? | It checks a return that commercial software files, and gives year-end advice; anything outside that stops by name. At most two review rounds per pull request, one full and one of the fixes, then merge on green CI with no Codex final. Only wrong tax or advice on a supported return, a leak, a broken check or a regression blocks; the rest is recorded. Replaces Q28 and the two-clean-rounds rule. | 2026-12-23 |
| Q31 | When does the engine get new tax code? | Only for a supported household whose return or advice a plain agent, the same model without the toolkit, gets wrong. Measure that first with an invented household and `evals/second_reader.py`. A fix of a wrong figure or of a gate needs no such run. | 2026-12-26 |
| Q32 | How is the return of tax software checked? | Straight from the household's documents: a fresh agent with no tools gets the masked papers and that return (`/tax-verify` step 1). No computed return is needed, so a form year that the engine cannot make can be checked too. `/tax-parse` and `/tax-compute` are optional for it, and stay for year-end planning and for a person who wants a computed return. | 2026-12-26 |

**Defaults in force.** The owner has not ruled on these. The code follows the default until a
ruling replaces it.

| # | Question | Default | Item |
|---|---|---|---|
| Q20 | AA110: on a W-2 page whose OMB control number shares the SSN heading's line, an SSN beginning 1545 with its fifth digit unmapped prints eight digits. Drop the exemption there (A), which also refuses a page whose OMB hyphen is unmapped, or keep it only for control numbers listed from the official forms (B)? | A: refuse that page. A refusal is recovered by re-export or a local transcription; a printed identifier is not (AGENTS.md §1). | AA110 step 3 |
| Q21 | AA110: may a whitespace-grouped reading cross into a non-financial named column (Spouse, Note) beside an identifier column? It changes AA109's documented rule. | No step until ruled, and then measured with AA116 step 1's harness first. | AA110 |
| Q22 | AA116: does the layout `SSN \| 850 \| 12 500 \| 1`, which a real cut identifier also produces, stay masked for good, recovered through #134's transcription path? | Yes: step 2 frees only what the harness shows adds no leak and no lost figure. | AA116 step 2 |
| Q23 | AA127 step 4: matched in the order of sale, a loss can meet shares the same plan sold earlier. Does it count as deferred into that lot's basis, or move with that lot's loss? | Deferred, the side that under-states the harvest. | AA127 step 4 |

Q13's "per-test headroom budget" is two constants, the per-test rate and the
absolute minimum under it. Which constants re-time a cold pass when they change
is stated once, in `skill-invariants.sh`'s MEASURED COSTS block; the row above
keeps the owner's words.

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
