---
name: tax-rollover
description: Pull prior-year carryforwards, identity, dependents (age-ticked), recurring payers, and foreign-holding (PFIC/§988) history from archive/{year}/ into the current-year workspace. Use when starting a new tax year and archive/{year-1}/ exists, or the user mentions carryforwards, prior-year data, or last year's return.
license: Apache-2.0
---

# /tax-rollover

Roll forward data from a prior year's archived return into the current-year workspace. Eliminates manual re-typing of carryforward dollar amounts.

For an archived Form540NR, select `california_540nr`: qualified AMT closing
balance, PTET vintages and line102 applied overpayment retain their ownership
and source checks. Never take Form540 line98 or add the opening AMT credit
again. FTB5805 prior full-year means a twelve-month taxable year, not twelve
months of CA residence. New-year residency/allocations must be interviewed again.

## Usage
```
/tax-rollover <prior_year>
```

Example: after `/tax-setup 2025` for TY2025, run `/tax-rollover 2024` to pull from `archive/2024/`.

## Prerequisites
- `archive/{prior_year}/result.json` exists with matching `meta.tax_year`, or an
  original, text-bearing prior-return PDF is available for the import below
- Current-year workspace initialized (`result.json` + `taxpayer_profile.json` at root with `meta.tax_year > prior_year`)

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

### 1. Input validation

**SECURITY:** Validate `{prior_year}` is a 4-digit integer (2000–2099). Reject non-numeric.

### 1.5. First-time users: import an official-form PDF

If there is no toolkit archive and the filer has last year's software return,
follow [references/prior-return-import.md](references/prior-return-import.md).
The importer currently has reviewed TY2025 official-line mappings only, for
rollover into TY2026. It creates an owner-only, pending archive seed. Neither
the agent nor `rollover` may use a pending seed. Confirm every extracted figure
against the PDF, opened with `sh agents/lib/run.sh agents/lib/parse_utils.py extract 'FILE'`,
which hides its Social Security numbers. Resolve the ownership and missing-worksheet questions, and
record that review through the importer. Missing values are never zeros.
This seed is only for rollover, never a complete computed-return baseline.

### 2. Compute the diff

Run via Bash:

```bash
sh agents/lib/run.sh -m agents.lib.rollover diff \
 --from archive/{prior_year} \
 --year {current_year} \
 --json
```

Where `{current_year}` is read from `result.json` `meta.tax_year`. Parse the JSON output.

For expected forms, rollover uses the archived parse ledger when available:
one entry per form the prior year received. Where two or more forms share a
payer, each entry keeps its recorded owner (primary or spouse) and account last
four digits, so one form this year cannot clear both. The archived payer lists
serve older returns, entries missing from the ledger, and a ledger today's
rules cannot read; the diff then asks whether any payer sent more than one form.

### 3. Present each category and ask the user

Rental `schedule_e_rentals.carryforward` becomes
`prior_year.rental_carryforward`: retain each property's separate federal/CA
active-origin and other-origin suspended losses and every asset's independent
accumulated depreciation and source facts. The engine validates inventories
and refuses a missing closing record on a computed rental return. Conflicting
current balances require resolution, never silent zeroing. Inventory facts
are proposals to re-review, not next year's participation/basis confirmations;
they contain no addresses or source filenames. Do not add prior losses again.

For each of the five categories (`carryforwards`, `identity`, `dependents`, `expected_sources`, `foreign_holdings`) that has at least one change in the diff:

1. Render a brief preview of the changes (3–8 lines): show `json_path`, `prior_value`, `current_value`, `action_suggested`, `reason` for each change.
2. Highlight any change with `action_suggested == "ask"` — these are the ones with warnings (filing-status change, age tick crossings, non-zero current values, etc.). The capital-loss carryforward asks in four shapes, each with its reason in the change: a combined lower bound on the legacy `prior_year.capital_loss_carryforward` when the archive has no Capital Loss Carryover Worksheet block, OR has one whose total sits outside the bounds line 16 implies (a contradiction — the block exists and is wrong), in either case to be resolved from the prior return's worksheet before `/tax-compute`; an ask to zero a split field that sits beside that bound (it would let `/tax-compute` run past its STOP); an ask on every split write after an MFJ → anything change (a joint carryforward is allocated between the spouses, Reg. §1.1212-1(c), and a decedent's ends, Rev. Rul. 74-175); and an ask to retire a figure the archive shows no longer carries. A consistent block on a same-status return rolls straight into `capital_loss_carryforward_short_term` / `_long_term`.
3. Ask the user, one topic at a time — one prompt per category, with the options `Apply all` and `Skip category`. Do not batch several categories into a single question; each category is decided on its own.

**Non-interactive runs:** if this session cannot prompt the user (headless / batch / CI), read the answers from `answers.md` — a prior `## Rollover from TY{prior_year}` block, or an explicit per-category decision recorded there — and hard-stop on any missing REQUIRED answer. Never guess. A guessed filing status, residency or account fact silently produces a wrong return, and a guessed `ask`-flagged category (filing-status change, age tick crossing, non-zero current value, a foreign fund that is no longer held) writes a wrong carryforward into the current year.

A change with `writes: false` is a question that no choice can write: `Apply all` prints it again. Put it to the user and correct the profile by hand. Two kinds matter most:

- **A dependent of last year who is not in this year's list.** `/tax-setup` asks for the dependents before this skill runs, so this year's list stays as it is, with this year's answers. Rollover fills only a blank name, date of birth, last four or relationship there. Ask if the person is still a dependent, and copy the entry only after a yes.
- **A 0 in last year's return beside a figure in this year's profile.** Ask which one is right.

The `foreign_holdings` category carries each prior-year PFIC/§988 fund forward so the §1291 base history (the full zero-inclusive `distributions_by_year` and the correct `preceding_holding_years`) is not lost — it always surfaces as `ask`: `preceding_holding_years` is incremented and the per-year event fields (`event_date`, `received_distribution`, `disposed`, `disposition_gain_usd`) are reset, so the preparer MUST confirm each fund is still held and fold THIS year's distribution total into `distributions_by_year` before `/tax-compute` runs §1291. A rolled fund with a QEF/MTM election, or one blocked, stays as recorded.

If every change in a category has `action_suggested == "skip"`, do not ask — just note it in the summary.

California Form540 line98 carries separately to
`prior_year.ca_estimated_payments_applied`, never the federal credit field or
the cash-payment list. It belongs only to the immediately following tax year.
A worked zero can retire a stale target. A missing affirmative source election
or malformed amount refuses; resolve it from the archived return. An archive
from before line98 was recorded keeps an opening credit typed at setup, which
the builder refuses until `estimated_payments.ca_verified`. Status or
target conflicts are `ask`, particularly a joint credit becoming one filer's.
Changed CA opening credit resets `estimated_payments.ca_verified` to false;
reconcile the claimable allocation and record **[ca_state_payments]** before
computing. Never set verification true merely to clear that refusal.

### 4. Apply selected categories

Run:

```bash
sh agents/lib/run.sh -m agents.lib.rollover apply \
 --from archive/{prior_year} \
 --year {current_year} \
 --categories "{comma-separated user-selected categories}"
```

If the user selected no categories, skip this step and print *"No changes applied."*

### 5. Append audit block to `answers.md`

```markdown
## Rollover from TY{prior_year} — applied {today}
Categories applied: {comma-separated list}
Fields updated: {count}
Warnings:
- {warning 1}
- {warning 2}
```

Do **not** log specific field values (SSN, dollar amounts) into `answers.md` — only counts and warnings.

Then re-restrict it. Step 4's writes go through `agents.lib.rollover`, which
restricts what it writes itself; this block is written by YOU, and an editor
that REPLACES a file rather than editing it in place leaves the replacement at
the default mode — owner-only is not inherited from the file it overwrote.
`secure_fs`, not a bare `chmod`: under a POSIX-compatible shell on Windows
`chmod` only flips the read-only DOS attribute and leaves the inherited NTFS
ACL readable by every other local account.

```bash
sh agents/lib/run.sh -m agents.lib.secure_fs answers.md || exit 1
```

### 5.5. Surface the prior-year review checklist

If `archive/{prior_year}/reviews/{prior_year}-review.md` exists (the workpaper
`/tax-review` persists), read its **"Tax Planning for Next Year"** section and
print it as this year's starting checklist — those recommendations were made
FOR the year now being set up. Note in `answers.md` that the checklist was
surfaced (item count only, no dollar figures). If the file doesn't exist
(review never run, or pre-C3 archive), skip silently — this is additive.

### 6. Print final summary

Show:
- Categories applied and skipped
- Number of fields updated
- Warnings (aged-out dependents, deferred carryforward reminders, etc.)
- Reminder for deferred carryforwards (NOL; charitable vintages with missing worksheets):

  > NOL still needs manual entry. Verified federal and CA charitable vintage
  > ledgers, prior overpayments, IRA basis and AMT credits roll automatically.
  > A charitable total without its worksheets becomes an unresolved marker;
  > approving the category does not establish age or eligibility. Resolve it
  > explicitly before computation, following
  > `docs/contributing/charitable-carryovers.md`. A filing-status change also
  > needs a reviewed ownership/allocation resolution.

## Notes
- Re-runnable safely — diff against existing values surfaces conflicts as `action_suggested: ask`, and a dependent already in this year's list as `skip`.
- Refuses a `result.json` or `taxpayer_profile.json` of another year than `--year`.
- Reads `tax_law_{current_year}.json` to determine CTC age threshold for dependent age tick. If missing, defaults to 17.

Individual IRA basis follows [the migration contract](../../../docs/contributing/individual-ira-basis.md): separate line 14 balances stay with their owners, including zeros. A legacy joint worksheet without a confirmed owner, an identity change, or a spouse leaving this joint return creates `prior_year.ira_basis_unresolved`. Resolve using the prior individual worksheets and record answers before removing the marker; never move a spouse's basis into primary by guess.
