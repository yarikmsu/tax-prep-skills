---
name: tax-compute
description: Compute all tax form values from parsed data — federal 1040 + state return. Use when documents have been parsed and the user asks to compute, calculate or finalize the return, or when result.json must be produced or refreshed.
license: Apache-2.0
---

# /tax-compute

Compute all tax form line values from parsed source data.

## Usage
```
/tax-compute            # Compute all forms
/tax-compute --refresh  # Re-fetch tax law data before computing
```

## Prerequisites
- `taxpayer_profile.json` must exist
- `result.json` must have parsed income data (run `/tax-parse` first). `/tax-setup` left out the forms of other
  states, and Form 1116 without foreign tax: when a document needs one, copy it from `agents/templates/result_template.json`
- `tax_law_{year}.json` must exist (run `/tax-setup` first)
- `summaries/*.md` should exist with detailed parsed data

## Gates that run before computation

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

### Step 0.4: Did the last run finish?

```bash
sh agents/lib/run.sh -m agents.lib.receipt verify --json
```

Read `reasons`. A reason opening **"a run of ... started ... and never
finished"** means a previous run was KILLED part-way through and the engine
recorded it — a stale lock reclaimed into `.tax-workspace.abandoned`. Say so to
the user before anything else, in one line naming the command and when.

**Do NOT delete the record, and do NOT treat any gate verdict as standing.**
The gates it lists ran either before that interruption or during it, so their
digests matching proves only that nothing has changed SINCE — not that what is
in the workspace was ever whole. Re-run this whole skill from step 1; the
record clears itself when all three gates pass on what is in the workspace now.

`--json` is also how you tell this from an ordinary stale receipt: every OTHER
reason names a file that moved, and the remedy for those is the same re-run,
so a workspace with no interruption reason needs no extra step here.

This runs BEFORE the freshness check below, and before the capability gate: a
workspace whose last run died is one where every later answer is about a
half-written return, and a reader given that fact after two other verdicts has
already started believing them.

**Your own files stay in the workspace.** Put a worksheet, a helper script or a
printed result in `reviews/`, never in the system's temporary folder, where the
figures would stay. Make the workspace's folder owner-only first, then each file in it:
`WS="$(sh agents/lib/run.sh -m agents.lib.workspace --path)" && mkdir -p "$WS/reviews" && sh agents/lib/run.sh -m agents.lib.secure_fs "$WS/reviews"`

### Step 0.5: Tax Law Freshness Verification

Before any computation, verify tax law data is current:

1. **Validate** `{year}` is a 4-digit integer (2000–2099) before using in any command.
2. Run: `sh agents/lib/run.sh agents/lib/tax_law_fetcher.py freshness {year}`
3. **Exit 2 means NOT_FOUND — the STOP below.** It is the gates' blocked code,
   spent on the one status whose remedy is a stop; STALE and INCOMPLETE exit 0
   because their remedies are inline and are spelled out here. A 2 with an EMPTY
   report is not this gate at all — it is the launcher refusing (no venv, wrong
   interpreter), so read the JSON before acting on the code. Act on the status,
   which says WHICH figures:
   - **FRESH:** When there is a `this_return`, first do what it says, as under INCOMPLETE: fetch each figure that it names and the file does not have. Then proceed. Print the key rates being used (standard deduction, CTC amount, top bracket) so user can eyeball them.
   - **STALE:** Do what `this_return` says, when it is there. Then search the web (live results required — tax figures change annually; if your agent's web access is unavailable or cached-only, STOP and ask the user to paste the current figures with their source URL) to check for new legislation since the fetch date (`"federal tax law changes {year} since {fetch_date}"`). Re-fetch affected rates and record each changed figure with `tax_law_fetcher.py set`. Do not re-run `set` on an unchanged figure to refresh its date: final export checks each figure's pin, covered year and checksum, not when it was written.
   - **INCOMPLETE:** Read `this_return` first: it says what this person's return still lacks. Correct each wrong figure that `null_fields` names, and re-fetch the empty ones that apply (`tax_law_fetcher.py needed {year}` lists most federal and California ones; read its notes, and fetch those of another state and the others that concern this person too; same live-results requirement — with no live web access, STOP and ask the user to paste the missing figures with their source URL; never guess a rate or threshold). Keep unused blocks empty, such as exchange rates on a domestic return with no currency conversions.
   - **NOT_FOUND:** **STOP.** Tell user to run `/tax-setup` first. Do not proceed.
4. Print the rates being used:
   ```
   Tax Law Verification — TY{year}
   Status: {status} (fetched {age_days} days ago)
   MFJ standard deduction: ${amount}
   Child tax credit: ${amount}/child
   Top bracket: {rate}% on income over ${threshold}
   ```

### Step 0.6: Required Answers

Every question this return owes the taxpayer, at once, instead of stopping
mid-compute one at a time. It runs before the capability gate because a
question is cheaper to ask than a computation is to redo.

```
sh agents/lib/run.sh -m agents.lib.answers --check-required --for tax-compute
```

- **Exit 0** — nothing owed; continue.
- **Exit 2 — STOP.** Each missing answer is listed by id, with the step it
  would have stopped at. Ask the taxpayer, then record each one in `answers.md`
  as `- **[id]** the answer`, on one line (or with the answer on indented lines
  directly under the marker). The id is what the next run matches on; prose
  alone is not read.
- **Exit 1** — the check could not run. That is the same blocking condition as
  a missing engine: do not proceed on the assumption that nothing was owed.

`--for tax-compute` narrows it to this skill's questions, so a question
`tax-parse` owns cannot block a computation. Drop the flag for the
whole-workspace survey.

**An ACKNOWLEDGEMENT is re-asked every run, by design** — it accepts a known
wrong-direction risk on THIS year's figures, so a recorded one never satisfies
it again. Re-present it, and when the taxpayer accepts it again pass
`--acknowledge <id>` on THIS invocation. It is written nowhere: consent that
was never re-asked is not acceptance.

### Step 0.7: Capability Gate (scope guard)

Before loading any data, verify the engine can actually compute this taxpayer's
situation — the toolkit must never produce a plausible-looking return that
silently omits a form it cannot model:

1. Run: `sh agents/lib/run.sh agents/lib/capabilities.py`
2. Act on the exit code:
   - **0:** Proceed. The printed limitations manifest is reused in Step 12.
   - **2 (BLOCKED):** **STOP.** Show the user the blocked situations and the
     two options verbatim from the tool output. Do NOT compute past this point
     unless the user chooses one:
     a. Prepare this return in tax software / with a professional — the toolkit
        still checks that return (`/tax-verify`) and plans the year; or
     b. The user EXPLICITLY accepts proceeding without the named form(s). Then:
        (1) record the decision in `answers.md` (date, rule id, form, one-line
        user rationale); (2) add the rule id(s) to `acknowledged_limitations`
        in `taxpayer_profile.json`; (3) run
        `sh agents/lib/run.sh -m agents.lib.secure_fs answers.md taxpayer_profile.json || exit 1`
        — an editor that REPLACES a file rather than editing it in place leaves
        the replacement at the default mode, and this branch can END the run
        (option a, or a gate that still blocks), so the securing step in
        `references/finalize.md` may never be reached; (4) re-run the gate and
        confirm exit 0.
   - **1 (error):** Fix the reported profile problem (non-bool flag, unknown
     acknowledged id, malformed state). Never bypass the gate on an error.
3. NEVER add ids to `acknowledged_limitations` without the user's explicit
   confirmation in this conversation — the acknowledgment is the taxpayer's
   decision, not a convenience.

## Computation Order

Order matters — each step depends on previous results. Run the steps in order.
Read each reference file when you reach its steps; do not read them all up front.

| Steps | What they cover | Read |
|---|---|---|
| 1 – 4 | Load inputs, confidence check, applicable forms, income, AGI (1040 lines 1-11) | [references/income-and-agi.md](references/income-and-agi.md) |
| Before Step 4, with a Schedule C | Self-employed retirement plans and medical premiums (Schedule 1 lines 16-17) | [references/self-employed-plans.md](references/self-employed-plans.md) |
| 4, with an adjustment on Schedule 1 | The row, the paper and the limit of each: educator, HSA, IRA, student loan interest | [references/adjustment-rows.md](references/adjustment-rows.md) |
| 3, with IRA money given to a charity | What makes a `qcd` smaller, and its row | [references/qualified-charity.md](references/qualified-charity.md) |
| 5 | Deductions and taxable income: standard or itemized, Schedule 1-A, QBI (1040 lines 12-15) | [references/taxable-income.md](references/taxable-income.md) |
| Before AGI-dependent worksheets, when rentals apply | Reviewed TY2025 residential Schedule E, depreciation, passive losses and CA difference | [references/rental-income.md](references/rental-income.md) |
| 6 – 8 | Tax, AMT, credits, other taxes (1040 lines 16-24) | [references/tax-and-credits.md](references/tax-and-credits.md) |
| 9 – 9.5 | Payments, refund, estimated-tax penalty (1040 lines 25-38) | [references/payments.md](references/payments.md) |
| 10 | State return — California, no-income-tax states, the generic bracket estimate | [references/state-return.md](references/state-return.md) |
| 10 | State return — **California Form540NR** (reviewed TY2025 part-year allocation plan) | [references/state-return-ca-part-year.md](references/state-return-ca-part-year.md) |
| 10 | State return — **New York** (Form IT-201, full-year resident) | [references/state-return-ny.md](references/state-return-ny.md) |
| 10 | State return — **New York IT-203** (reviewed TY2025 part-year/nonresident plan; NYC IT-360.1) | [references/state-return-ny-nonresident.md](references/state-return-ny-nonresident.md) |
| 10 | State return — **North Carolina** (Form D-400, full-year resident, TY2025) | [references/state-return-nc.md](references/state-return-nc.md) |
| 10 | State return — **Washington** (LT capital-gains excise, TY2025) | [references/state-return-wa.md](references/state-return-wa.md) |
| 11 – 11.5 | International compliance and the optimization discovery engine | [references/international-and-optimization.md](references/international-and-optimization.md) |
| 12, 13 | Write result files and produce the summary | [references/finalize.md](references/finalize.md) |

Steps 0.4, 0.5, 0.7, 12.6 and 12.7 are gates and are written out in full in
this file. Never skip one because a reference file did not mention it.

### Form 1040 lines 1-38 are DERIVED — run the builder, do not type them

```
sh agents/lib/run.sh -m agents.lib.return_builder
```

Every 1040 line that is ARITHMETIC over other lines — 1z, 9, 11, 14, 15, 16, 17,
18, 21, 22, 24, 25d, 33, 34, 35a, 37 — plus the eight lines that are a straight
sum of the parse records (1a, 2a, 2b, 3a, 3b, 6a and the two withholding lines
25a and 25b) is computed by that command and written to `result.json`. The
builder also derives line 26 from reviewed estimates and applied overpayments
and updates line 38 when the Form 2210 review is present. For Schedule C it
reconciles line 31 to line 8 and Schedule SE to adjustments and other taxes.
**Do not
write one of them by hand.** Everything else on the form is a COMPONENT you
still decide: what is taxable, whether to itemize, and what the credits allow.

It is idempotent and it does not rewrite an unchanged file, so **run it whenever
a group of components is finished** and let Step 12.6 be what proves you
converged. The form's own dependencies make two passes the natural rhythm —
Form 6251 reads 1040 line 15, and Schedule 8812's Credit Limit Worksheet reads
line 18 — so run it at least:

- **After Step 5**, once the deductions are set. Lines 1z, 9, 11, 14, 15 and 16
  come back final — line 16 is the Qualified Dividends and Capital Gain Tax
  Worksheet, so Step 6 is now reading its answer rather than running it, and
  Step 6.5's AMT has the line 15 it needs.
- **After Step 9**, once the credits, the other taxes and the payments are in.
  Lines 17, 18, 21, 22, 24, 25d, 33, 34, 35a and 37 come back final.

Between those two passes lines 21-37 hold figures built from components that
are still zero, and they are not marked as provisional — the template ships
every component at 0 and nothing can tell "decided as zero" from "not decided
yet". Do not quote a total tax, a refund or a balance due to the user until the
second pass has run.

- **Exit 0** — built (or already agreed). It prints every line it changed, old
  and new. If it changed one, RE-READ `result.json` before using any figure
  below it: a changed line 16 means the CTC base, the state return and the
  payments section were computed from a number that is no longer there.
- **Exit 2 — STOP.** The return carries something this module does not model
  (today: a computed PFIC fund, whose §1291 reclassification moves amounts out
  of lines 3a and 3b), or the tax-law cache cannot price the return. Read the
  message; do not build lines 1-24 around it.
- **Exit 1** — the check could not run: a missing `result.json`,
  `parse_ledger.json`, profile or cache. Same blocking condition as a missing
  engine — fix the input, never proceed as though the lines were right.

## Gates that run regardless

Both gates write their verdict, and the digest of every file they read, into
`validation_receipt.json` — `/tax-generate --filing-package` refuses to assemble
a package whose gates never ran or ran against other inputs. Nothing here to do:
the tools write it. Do NOT edit that file; re-run the gate instead.

### Step 12.6: Form 1040 lines 1-38 still agree with their components

```
sh agents/lib/run.sh -m agents.lib.return_builder --check
```

The same rules, asserting instead of writing. It runs BEFORE the tie-out because
a derived line edited by hand after the build is exactly what the tie-out's
income checks can no longer see on their own: six of its category sums now
PRODUCE the lines they are compared against, so a later edit is the failure mode
that survived deriving them.

For a selected or computed California return this also checks Form540's
derived lines, Schedule P, withholding, checked FTB5805, final settlement and method disclosure.
That CA check still runs when the federal Form1040 is out of scope. Its
reviewed-year contract and required component worksheets are in
`docs/contributing/state-module-ca.md` and Step10's state reference.

- **Exit 0:** every derived line matches. Continue. **Unless it printed `NOT
  CHECKED`** — this return carries something the builder does not govern (a
  computed PFIC fund), so lines 1-38 are yours by hand and nothing verified
  them. That is a pass, not a failure, and the receipt records it as OUT OF
  SCOPE — `/tax-generate` then carries it onto page 1, beside the limitations
  manifest, and marks the filing package NOT FULLY VERIFIED. Surface it to the
  user as well, the way you would an unverifiable tie-out category.
- **Exit 2: STOP.** Each disagreeing line is named with both figures. Do not
  reconcile by editing the line — the components are the answer. Fix the
  component that is wrong, or re-run the builder without `--check` if the
  component was right and the line was stale. A cache that cannot price the
  return arrives here too, naming /tax-setup.
- **Exit 1:** could not run — fix the input; do not bypass.

**Only `--check` writes the validation receipt**, and `/tax-generate
--filing-package` requires it beside Step 0.7's and Step 12.7's. So the last
thing you do to `result.json` is followed by this command: the build mode
rewrites the file and certifies nothing, and a derived line edited afterwards
invalidates the receipt rather than riding into the package. A workspace that
last ran an older engine is refused with this gate named — re-run this step.

### Step 12.65: Record material filing outcomes

Record the deduction election on every return. For the basic standard
deduction, verify that Form 1040 line 12 equals the covered-year cached amount
for the filing status. Run the following after the final build, substituting
the covered year in the cache filename.

```bash
sh agents/lib/run.sh -m agents.lib.material_evidence --id input.deduction_election \
  --label 'Form 1040 line 12 deduction election' --outcome computed \
  --deduction-method standard --input result.json --input taxpayer_profile.json \
  --input tax_law_{year}.json
```

For an itemized election, use `--deduction-method itemized` and attach the
reviewed Schedule A worksheet. For a dependent's limit or the age or blindness
addition, use `--deduction-method standard_worksheet` and attach the reviewed
worksheet. The profile must record the fact (`age_65_plus_*`, or
`ca_exemptions.*_blind` / `*_can_be_claimed`): without one the basic amount
applies, and `standard` is refused when one is recorded. For age and blindness
the gate checks the exact amount against `federal.additional_standard_deduction`. Line 12 is never zero
on either route.

Record these outcomes when the corresponding worksheets apply:

- `input.nonrefundable_credits` for Form 1040 lines 19 and 20, including a
  prior-year AMT credit (`prior_year.amt_credit_carryforward`, Form 8801).
- `input.amt` for the Form 6251 review, with the worked form as one more `--input`
  (for example `reviews/form_6251.md`), a worked zero included.
- `input.other_taxes` for remaining Schedule 2 Part II taxes, and whenever AGI
  with investment income exceeds the NIIT threshold or wages and business
  income exceed the Additional Medicare threshold. Include the reviewed
  Form 5329 Part II worksheet whenever taxable QTP earnings are on this
  return, even when an exception leaves no additional tax.
- `input.adjustments` for Form 1040 line 10 without half of the
  self-employment tax: an IRA or HSA deduction, student loan interest. Attach
  the worksheet or the source, for example Form 1098-E, and write a row for each
  amount in `schedule_1_support.rows`.
- `input.social_security` for benefits without a confirmed regular worksheet (a
  lump-sum election, the IRA worksheet of Pub. 590-A): `reviewed`, with the worksheet.
- `input.other_withholding` for line 25c above what W-2Gs and the Additional
  Medicare withholding of box 6 explain, with `parse_ledger.json` as one more input.
- `input.other_income_loss` for a negative amount in line 8 that no tracked
  workpaper gives: a K-1 loss, a net operating loss, the Form 2555 exclusion.
  Attach the worksheet or the source.
- `input.earned_income` for a line 28 that needs more earned income than the
  W-2s and the business show (combat pay, a partnership K-1): the worked
  Schedule 8812 line 18a, with `parse_ledger.json` as one more input.
- `input.ca_other_subtractions` for an amount in Schedule CA `other_subtractions`:
  the worked difference between the federal and the California rule.
- `input.earned_income_credit` for a claimed line 27: `reviewed`, with the
  worksheet of the 1040 instructions or of tax software.
- `input.payments` for Schedule 3 payments, excess Social Security withholding
  included, and manual Form 2210 work.
- `input.excess_ss_employers` when tie-out asks for the employer review behind
  an excess Social Security credit: `reviewed`, with `parse_ledger.json` and
  each W-2 it names (Step 9 in `references/payments.md`).
- `input.schedule_d_tax_worksheet` for special-rate gains: `computed` when the
  builder priced the worksheet, `reviewed` otherwise (Step 6 in
  `references/tax-and-credits.md`).
- `input.form_8962` for a Form 8962: `reviewed`, with `parse_ledger.json`,
  every Form 1095-A in the ledger, a skipped one included, and the worked form as inputs (Step 9 in
  `references/payments.md`).
- `input.ca_family_credits` for the FTB 3514 CalEITC, Young Child and Foster
  Youth Tax Credit review when the covered-year limits leave eligibility open.
  Bind the worked FTB 3514 worksheets. Use `reviewed` for a claimed credit
  or a worked zero, or `not_applicable` with the evidence of ineligibility.

Use `computed`, `reviewed`, or `not_applicable` after completing the work.
Keep an unresolved outcome `open`. Record a worked zero with the same inputs
as a positive amount. Give each outcome the result, profile and covered-year
law cache as inputs. Add `--input` for each supporting worksheet or source.
Keep taxpayer workpapers owner-only in `reviews/`, using `secure_fs` when
creating them. Use generic labels without taxpayer data. A changed or missing
dependency reopens the item until it has been reviewed again. The tie-out
records the digest of `material_evidence.json` before final export.

The capability gate registers Form 8962 when advance credit was paid or the
credit is claimed, or when a Marketplace filer left either question
unanswered; two noes register nothing. An acknowledgment permits continuing
the computation for a draft. The engine does not compute Form 8962: final
export requires the worked form in `form_8962`, passing the builder's checks,
and a current `input.form_8962` review, which closes the form item.
Manual-worksheet findings continue to carry their existing instructions.

### Step 12.7: Parse-to-return tie-out (HARD GATE)

Prove every parsed document landed on the return — the CP2000 killer:

1. Run: `sh agents/lib/run.sh agents/lib/tie_out.py`
2. Act on the exit code:
   - **0:** Tied out. If the report lists ⚠ unverifiable categories or ⚠
     advisory items (a possibly-taxable state refund, a personal-item 1099-K,
     a net-negative SSA-1099, **an EIC line still
     at 0**), surface them to the user — they passed the gate but need a
     manual look before filing. The EIC one carries the largest dollars of
     the set and is the only one no other check can raise: nothing here
     computes the credit and it has no source document to tie against, so a 0
     left on Form 1040 line 27 or on IT-201 lines 65, 66 or 70 is a refund
     short by the whole credit with every gate green. Work each line from its
     OWN form — never copy one onto another — or record the worked $0 in
     `answers.md`.
   - **2 (FAILED): STOP — the return is NOT complete.** The report
     (`summaries/_tie_out.md`) names the exact failure: a document with no
     ledger record, a ledger record pointing at a missing file, a category
     sum that doesn't match the return (the classic dropped-1099), or a New
     York City or Yonkers line (IT-201 47a, 55, 56) the profile flags and
     nobody computed, or one written without its function's `method` beside
     it — compute it, write both, and recompute line 58; or an amount in a
     blocking category: re-read a legacy `unrouted_state_withholding` source
     and route it through the supported CA/NY/NC/locality category, including
     the payment on the return; an unresolved source still blocks. For
     `nft_first_sale_proceeds`, keep its record and prepare the return outside
     this toolkit, never re-file it under another category;
     or `has_digital_asset_option_exercise` or `has_crypto_specific_identification`
     unanswered with digital assets on the return — ask the taxpayer, set it,
     and re-run Step 0.7 first.
     A source changed since intake requires `/tax-parse` on that version of
     the file, or `/tax-parse-crypto` for an exchange export. Rebuild the ledger
     and recompute from the new amounts before re-running tie-out.
     For source reconciliation failures, review the expected forms, retained
     versions or business receipts using the source reconciliation reference in `/tax-parse`.
     Otherwise fix the aggregation (or, if the parse was wrong, the record in
     `summaries/`, and build the ledger again) and re-run. NEVER
     proceed to `/tax-generate` past a failed tie-out, and never "fix" a
     mismatch by editing the ledger to match the return without re-checking
     the source document.
   - **1 (error):** parse_ledger.json is missing (re-run `/tax-parse` step
     6.5) or malformed — fix it; do not bypass.
3. This gate exists because `/tax-review` audits the already-aggregated
   result.json and structurally cannot see a document that dropped during
   aggregation — only the ledger-to-result comparison can.
4. Run `sh agents/lib/run.sh -m agents.lib.receipt verify --for-filing --json`.
   Resolve any applicable-law findings with `tax_law_fetcher.py set` and the
   covered-year primary source. Recompute and rerun the gates after a cache
   change. If it lists open material items, name each one and describe the
   return as a draft. Tell the user each line of `filing_dates`: the return or a payment can be late.
   Re-read any open W-2 box from the source, repair its per-document intake
   record and rebuild the ledger before recomputing. Verify ownership when
   transcribing an amount. A missing source digest also requires re-parsing.


### Optional education allocation comparison

After the filing checks, use the [education election comparison](references/tax-and-credits.md#education-election-comparison)
if the taxpayer wants to compare reviewed allocations. If they select
a different allocation, recompute the return and rerun the filing checks.
