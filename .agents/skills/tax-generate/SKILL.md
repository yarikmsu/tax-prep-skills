---
name: tax-generate
description: Generate PDF summary of tax return from result.json. Use when the user asks for a PDF, a summary, a filing package, or a printable version of the return, after tax-compute has run.
license: Apache-2.0
---

# /tax-generate

Generate a formatted PDF summary of the computed tax return.

## Usage
```
/tax-generate                   # publish the summary and filing package
/tax-generate --filing-package  # also walk through the filing package
```

## Prerequisites
- `result.json` must exist with computed values (run `/tax-compute` first)
- Python package: reportlab (the renderer is `agents/lib/pdf_render.py`, tracked
  in this clone — there is no per-workspace generator to create any more)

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

### 1. Verify Prerequisites

Check that `result.json` exists and has non-zero values in key fields:
- `form_1040.line_9_total_income` > 0
- `form_1040.line_15_taxable_income` > 0
- `balance_due_summary` exists

If result.json looks empty/template-like, warn the user and suggest running `/tax-compute` first.

### 1.5. Pre-Generation Completeness Check

Before generating the PDF, verify result.json internal consistency:

1. **Income sum check:**
   - Verify `line_9_total_income` = `line_1z_total_wages` + 2b + 3b + 4b + 5b + `line_6b_taxable_ss` + 7 + 8
   - Note: `line_1z_total_wages` = `line_1a_wages` when no OBBBA sub-line adjustments apply; `line_6b_taxable_ss` may be $0
   - If mismatch > $1: warn and show expected vs actual

2. **Tax computation check:**
   - Verify `line_16_tax` is reasonable for `line_15_taxable_income` (within expected bracket range)
   - Verify `line_24_total_tax` = line_16 - credits + other taxes

3. **Payments check:**
   - Verify `line_25d_total_withholding` = sum of withholding components
   - Verify refund/owed = total payments - total tax
   - If `line_38_estimated_tax_penalty` > 0: show it as its own line in the
     summary ("Estimated-tax penalty (Form 2210)"). On a balance-due return
     the payment amount includes it; on an overpayment return verify
     `line_35a_refund` = line 34 − line 38 (an unreduced refund alongside a
     nonzero line 38 is a mismatch — warn). If the `form_2210` section says
     a penalty applies but `penalty_computed` is false, print the
     rates-unfetched note instead of silently showing $0

4. **State return check:**
   - **Cache-vs-taxpayer cross-check — BEFORE any state branching, for ALL
     regimes (mirrors `/tax-compute` Step 10):** `tax_law.state.code` MUST
     equal the taxpayer's validated `taxpayer_profile.json address.state`.
     The render branch below selects state content SOLELY from
     `tax_law.state` — a stale-but-internally-consistent cache left over
     from a different state (e.g. a leftover FL `type: "none"` cache
     sitting beside a CA taxpayer's workspace after an address correction)
     would otherwise render the FL no-income-tax statement (or any other
     state's content) for the wrong taxpayer. If `tax_law.state.code` !=
     `taxpayer_profile.address.state`, HARD STOP: "state cache is for
     {cache_code} but the taxpayer resides in {profile_state} — re-run
     /tax-setup; do not render any state content." Do not render the
     `florida_state` block, the generic no-income-tax sentence, the Form
     540/state-return page, or any other state branch until this check
     passes. This check is excluded from the "proceed anyway?" prompt for
     checks 1-5 below, for the same reason as check 6: an affirmative
     state statement for the wrong reason is worse than no PDF at all.
   - **Cache-year cross-check — BEFORE `_none_type_allowed` or any state
     branch selection (Codex round-13 P2):** `tax_law_{year}.json`'s OWN
     embedded `tax_year` field MUST equal `{year}` (the year this PDF is
     being generated for, i.e. `result.json meta.tax_year`). The
     regime-vs-code check below is itself year-gated (TN's Hall-tax repeal
     boundary), so a cache that's merely FILE-named for the right year but
     whose BODY declares a different `tax_year` can satisfy that check for
     the WRONG year — e.g. a completed TY2020 Tennessee result generated
     after `tax_law_2020.json` gets replaced with a body declaring
     `"tax_year": 2021` and `"type": "none"`: TN's repeal boundary is
     satisfied against the embedded 2021, so the next check would wrongly
     treat "none" as legitimate and this branch would emit a federal-only
     PDF instead of the Hall-tax state content that TY2020 actually owed.
     If `tax_law.tax_year` is missing, malformed, or != `{year}`, HARD
     STOP the same way as the cache-vs-taxpayer mismatch above: "state law
     cache does not declare tax_year {year} (found {found_year}) — re-run
     /tax-setup; do not render any state content." This check is likewise
     excluded from the "proceed anyway?" prompt.
   - **Regime-vs-code validation — BEFORE trusting `state.type == "none"`
     (Codex round-10 P1):** a matching `code` alone does not prove `type`
     is legitimate for it. A CA cache with the correct year and
     `code: "CA"` but a corrupted (hand-edited or fetch-bug) `type: "none"`
     passes the cross-check above and, without this step, would fall
     straight into the no-income-tax branch below — rendering the generic
     "no individual income tax" sentence and OMITTING the Form 540 page
     entirely for a taxpayer who owes CA tax. `/tax-generate` never calls
     `check_freshness` (it reads `tax_law_{year}.json` directly), so verify
     the combination here: `type == "none"` is legitimate ONLY for a code
     in `agents.lib.tax_law_fetcher._NO_INCOME_TAX_STATES` (AK, FL, NV, SD,
     TX, WY, plus TN for `tax_year >= 2021` — same allowlist
     `capabilities._state_note` and `_none_type_allowed` use). If `code` is
     NOT on that allowlist for `tax_year` (e.g. CA, NY, WA, or a
     pre-repeal-year TN) yet `type == "none"`, HARD STOP the same way as
     the cache-vs-taxpayer mismatch above: "state law cache declares
     type=none for {code}, but {code} is not a recognized no-income-tax
     state for {tax_year} — re-run /tax-setup; do not render any state
     content." This check is likewise excluded from the "proceed anyway?"
     prompt.
   - Determine the regime from `tax_law_{year}.json` `state.type`:
     - `"none"` **AND `state.code == "FL"`**: render the affirmative
       statement block from `florida_state` (`no_income_tax_statement` +
       the sales-tax-deduction table when populated) instead of a state
       return page; PDF subject/header is "Federal" only. **Rendering the
       sales-tax block when `sales_tax_deduction.method` is
       `"actual_receipts"`:** `total_line_5a_candidate` is the
       actual-receipts total and the `table_amount`/`local_addition`/
       `big_ticket_tax` components are the LOSING optional-table
       computation kept as comparison evidence — render the total as the
       deduction and LABEL the components as the table comparison; never
       present them as addends of the total (they intentionally do not
       sum to it). When `method` is `"optional_tables"` (or absent on a
       legacy result), the components DO sum to the total and may be
       rendered as its breakdown.
     - `"none"` for any OTHER state code (e.g. TN once its Hall-tax-repeal
       year gate passes, or TX/WY/AK/NV/SD): there is no `florida_state`-
       shaped result.json section for these states — do NOT render the
       `florida_state` block (it would show FL's constitutional citation
       for the wrong state). Instead render the affirmative no-income-tax
       sentence from `meta.limitations` (the capability gate's
       `_state_note`, e.g. "State (TN): no individual income tax — no
       individual income-tax return exists or is required (this state's
       own property/use-tax filings, if any, are not modeled here)..." —
       the state-NEUTRAL caveat; FL form names DR-405/DR-15MO appear ONLY
       in FL's own note (`code == "FL"`), and `/tax-review` treats Florida
       forms inside a non-FL limitation line as a finding (Codex round-22
       P2 — do not copy FL wording into another state's PDF)); PDF
       subject/header is "Federal" only.
     - otherwise: if taxpayer is in an income-tax state, verify the state
       return section is populated; if empty, warn "State return not
       computed — run /tax-compute first?"

5. **Missing sections check:**
   - If `has_self_employment=true` in profile but no Schedule C in result.json: warn
   - If `has_hsa=true` but no Form 8889 section: warn
   - If `has_capital_gains=true` but no Schedule D: warn

6. **Limitations manifest check (C2) — HARD STOP, not a warning:**
   - `meta.limitations` must be a non-empty list (it always carries at least
     the state-scope note after `/tax-compute` Step 12). If it is empty or
     missing: **STOP — do not generate.** Re-run `/tax-compute` Step 12 (or the
     capability gate directly:
     `sh agents/lib/run.sh agents/lib/capabilities.py --json`)
     to populate it first. This check is deliberately EXCLUDED from
     the "proceed anyway?" prompt below: a PDF without the page-1 scope box
     presents itself as complete coverage, which is the exact failure C2 exists
     to prevent.

If any of checks 1-5 fails: print warnings and ask "Proceed with PDF generation anyway, or fix first?" (**Check 6, and THREE checks that open check 4, are hard stops and are never bypassed this way** (Codex round-16 P2 — a later summary line can't quietly override what the detailed bullets above already declared non-bypassable): the cache-vs-taxpayer cross-check, the cache-year cross-check (round 13), and the regime-vs-code validation (round 10) — all three fire BEFORE any state branch is selected and all three are individually marked "excluded from the 'proceed anyway?' prompt" in their own bullets above. Only the rest of check 4's state-CONTENT warnings (missing state return section, etc.) — the parts that run AFTER those three checks pass — follow the "proceed anyway?" prompt.)

### 2. Publish the validated PDF pair

```bash
sh agents/lib/run.sh -m agents.lib.finalize
```

Finalization holds the workspace lock while it reruns the capabilities
(Step 0.7), derived-lines (Step 12.6) and tie-out (Step 12.7) gates from
`/tax-compute`. It writes the summary with `pdf_render.py` and writes the
filing package from the same checked `result.json`. Both PDFs record its
SHA-256 and are secured before publication.

The summary opens with **Scope & Limitations**. It includes a saved
year-over-year report when its title years and current-year totals match.
When a saved report is stale, the summary names the omission on page 1.
Re-run `yoy_diff --save` after the return changes.

**NOT FULLY VERIFIED** means a gate ran without a verdict on this return.
Read the note to the user and verify the affected figures before filing.

Exit 0 means the pair was published. Exit 2 means validation refused
publication and existing PDFs were preserved. Review the gate findings
and any material evidence or tax-law issues. Resolve applicable-law
findings through `/tax-setup`. Re-parse source documents whose intake
digest is missing or whose bytes changed, then recompute.

Add `--draft` to publish a pair marked **NOT VALIDATED**. All three gates
still have to run successfully. The summary includes any remaining filing
findings on page 1. Never file from a draft. Exit 1 reports an execution
or write error.

**A workspace that has run an older version of this skill still has a
`generate_tax_pdf.py` at its root.** It is no longer used. Leave it alone or
delete it — do NOT run it, do not update it, and do not copy anything out of it:
it is per-workspace source code carrying the taxpayer's name, which is why the
PII gate still blocks it by name.

### 3. Verify the output

Check both PDF paths reported by the command. Verify page 1 for the
limitations and validation notices. The engine has already secured both files.

### 4. Report

Report:
- Output file path
- File size
- Page count (use pdfplumber to count pages if desired)

### 4.5. Filing package mode (`--filing-package`, F1)

Use the package already published in Step 2. If the pair has not been
published in this run, generate it with the same finalization command.

```bash
sh agents/lib/run.sh -m agents.lib.finalize
```

The engine writes `Tax_Return_{year}_Filing_Package.pdf` alongside the
summary. Page 1 carries Scope & Limitations and the e-file notice.

1. **Assembly order and attachment checklist.** The engine supplies the
   computed order, checklist and source form reconciliation. Spot-check
   attachment sequence numbers against the filing year's official forms.
2. **Form workpapers.** The engine prints numbered lines in numeric order,
   separates supporting detail, and flags internal field names that need the
   filing-year instructions for placement.
3. **Transfer mapping.** The engine gives each form or workpaper a typical
   software section. Use the filing-year form instructions for any unmapped
   entry.
4. **Sign and file.** The engine repeats the checklist's signature, assembly,
   mailing and applicable state instructions and its FBAR reminder. Confirm
   current mailing addresses before mailing the official forms.

### 5. Summary

Print:
- Both published PDF paths
- {N} pages
- Sections included: {list of forms/sections in the PDF}
- Suggested next step: `/tax-verify <software-return.pdf>` to cross-check against tax software
