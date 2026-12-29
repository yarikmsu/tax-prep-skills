# Standard form extraction

For a declared California Form 540NR part-year plan, retain actual receipt and
service dates, each W-2 CA Box 16 wage amount (including a confirmed zero when
absent), payroll workday and source evidence, stock-exercise source and basis
worksheets, and resident and nonresident income allocations. Keep differences
in tax law separate from sourcing; annual wages divided by residence days is
not evidence. Use workday records and source evidence for allocations based on
where the wages were earned. Use the existing CA withholding, PTET and
ISO ledger categories once, regardless of mailing address. Leave uncertain
allocations open for tax-compute's `state-return-ca-part-year.md` reference;
parsing never guesses domicile. Use the taxpayer's reviewed residence facts
and income-source evidence.

### W-2 Extraction
Must capture: Boxes 1-8, 10-11, 12 (all codes), 13, 14 (14a-14b from TY2026; every label, SDI, PFL and UI among them), 15-20 (state and local wages, tax withheld and locality, every row)
Check: Box 12 codes (AA=Roth 401k, C=life ins, D=401k, DD=health, W=HSA)
Keep box 13 in `boxes`, `"13 Retirement plan": "X"` or `""`: a checked box limits an IRA deduction, whatever the profile says.
Without it both PDFs say that only the answer in the profile was used.
For TY2026, read TP (cash tips), TT (qualified overtime premium), TA (employer
Trump-account contributions), 14a (other labels) and 14b (TTOC). TP/TT feed
the [tip/overtime source review](tips-overtime.md); TA feeds neither deduction.

For each W-2, record the verified Box 1 amount as `key_boxes.wages` and Box 2
as `key_boxes.federal_withholding_w2`. Use numeric `0` for a verified zero.
For a box that is visibly blank, record `"blank"` under its number in
`w2_box_status`, for example `"w2_box_status": {"2": "blank"}`. An unread or
masked box uses `"unread"` and leaves the amount absent. If both amounts are
unread, use empty `key_boxes` with both statuses recorded. A missing amount
without verified blank evidence stays open too. A Box 1 `"blank"` stays open
when the same W-2 reports Box 2, 3 or 5: read Box 1 again, and record a
verified zero as the amount `0`.

Record the employee's Social Security tax withheld from Box 4 as
`key_boxes.ss_tax_withheld` and Medicare tax withheld from Box 6 as
`key_boxes.medicare_tax_withheld`. Preserve the full Box 6 amount, including
any Additional Medicare Tax, for Form 8959. These amounts stay with this
employee and employer. Record zero when verified and leave unread amounts
absent. Federal income tax withholding comes from Box 2.

A blank on Form W-2c, however the form type is spelled, can mean the original
amount was unchanged, and the tie-out refuses it. Reconcile
the correction with the original Form W-2 before recording the effective
amounts once. Keep the other document's coverage record and explain why its
amounts were not added again.

Record the verified employer EIN from Box b as `source_form.employer_ein` on
each W-2, using the printed `NN-NNNNNNN` format. Leave the field absent when
Box b is unreadable and review the original before claiming an excess Social
Security credit. Keep the reviewed employer name in `payer`.
When tie-out requires an employer review for Schedule 3 line 11, re-read Box b
for the EIN, Box c for the employer name and Box e for the employee on every
original W-2 it names. A W-2 recorded under the other spouse can create a credit
neither spouse has.
Confirm which forms came from each employer. Correct any transcription error,
rebuild the ledger, and recompute. If the forms support distinct employers, record
`input.excess_ss_employers` with `material_evidence --outcome reviewed`, binding
`parse_ledger.json`, each flagged W-2 and every W-2 the refusal says to keep as
`--input` files. Use document numbers in the review message and keep EINs in
the local source records. A W-2 the refusal says to re-parse has no source
bytes in the ledger; re-parse it before recording the outcome. Rerun tie-out
after recording the review.
If the corrected return has no Schedule 3 line 11 credit and tie-out clears
the employer check, replace any stale `input.excess_ss_employers` outcome with
`--outcome not_applicable`, binding the corrected ledger and the W-2s reviewed
for the correction. Rerun tie-out to capture the updated outcome.

For railroad employees, transcribe the specifically labeled RRTA compensation
and Tier 1 tax amounts into `key_boxes.rrta_compensation` and
`key_boxes.rrta_tier1_tax_withheld`. Use the covered-year W-2's railroad
reporting box: Box 14 for 2025 and Box 14a for 2026; for a later year, the
covered-year W-2 and W-3 instructions name it. Each category takes the
amount printed under its own label. Once a W-2 reports either amount, record
both, as numeric `0` for a printed zero or a label the original does not
print. Every other W-2 from an employer (Box b EIN) that withheld Tier 1 tax
records `rrta_compensation` too, `0` when it prints none: the tie-out needs
each before a claim rests on that employer's Tier 1 tax. Leave only an
unread amount out, and re-read the original before claiming an excess. If a
W-2c changes either amount, record the effective amounts once after
reconciling it to the original.
[2025 IRS W-2 and W-3 instructions](https://www.irs.gov/pub/irs-prior/iw2w3--2025.pdf) ·
[current IRS W-2 and W-3 instructions](https://www.irs.gov/instructions/iw2w3) (Box 14a from 2026).

For local manual recovery, inspect the original Box 1 or 2 and confirm its
owner against the record's `person`. Transcribe only the verified amount or
blank into that person's existing source record. Remove an `unread` status
when entering its amount. Rebuild the ledger, recompute the return and rerun
tie-out. Use the existing masked identification conventions throughout.
[IRS General Instructions for Forms W-2 and W-3](https://www.irs.gov/instructions/iw2w3).

### 1099-NEC Extraction
Must capture: TY2025 boxes 1-7; TY2026 boxes 1a-1d and 2-7, including every state row.
TY2026 box1a is total compensation, including 1b cash tips and 1d qualified
overtime premium; 1c is TTOC, not money. Federal withholding remains box4;
state tax/state ID/state income remain 5/6/7. Preserve source amounts once
and follow the [tip/overtime source review](tips-overtime.md).

### 1099-DIV Extraction
Must capture: Boxes 1a (ordinary), 1b (qualified), 2a (capital gain distributions), 2b (unrecaptured section 1250 gain), 2d (collectibles gain), 5 (Sec 199A), 12 (exempt-interest dividends), 14-16 (state, state tax withheld). Read boxes 2b and 2d on standalone and consolidated statements. They are already included in box 2a. For CA, obtain the annual fund supplement and follow [California investments](california-investments.md).
Capture foreign tax paid from 1099-DIV box 7 and 1099-INT box 6 in
`foreign_tax_paid`. Preserve the USD amount and reviewed source, including
when the payer reports the boxes in a consolidated statement. Use the same
category for documented amounts on other qualified payee statements under
the covered-year Form 1116 instructions.

### 1099-B Extraction
Must capture: Proceeds, cost basis, wash sale adjustments, gain/loss, box 3 (collectibles or QOF indicators), boxes 14-16 (state, state tax withheld).
Count transactions with the collectibles
box marked in `collectibles_transactions`, and record their long-term gain or
(loss), each sale's proceeds less basis plus its adjustment, in
`collectibles_long_term_gain` (0 when every marked sale was short-term). The
ledger refuses the count without it: the Schedule D Tax Worksheet's 28% line
reads the amount.
For TY2023-2024 crypto, also capture boxes 1a-1g, 2-13, 14-16 and CUSIP, keeping blanks explicit.
Use the reviewed 1099-B input table in `docs/contributing/crypto-accounts.md`:
an older summary that omitted a special-treatment box must be re-read from
the form before `/tax-parse-crypto` can route it.
Note Box type (Form 8949 checkboxes):
A (short-term, basis reported to IRS), B (short-term, basis NOT reported to IRS),
C (short-term, no 1099-B received),
D (long-term, basis reported to IRS), E (long-term, basis NOT reported to IRS),
F (long-term, no 1099-B received)
Foreign brokerages: typically Box B or E (basis not reported to IRS)
The ledger record needs `source_sha256` and the lots in `broker_sales`:
[Broker sales](source-reconciliation.md#broker-sales).

### 1099-DA Extraction
Must capture, per transaction: boxes 1a-1i (blank stays blank), 2, 3a, 3b, 4-6, 8, 9, 11a-11c, 14-16 and CUSIP.
From TY2025 a digital asset never uses C/F: `/tax-parse-crypto` routes each
transaction G-L from these boxes, so never pick its Form 8949 box here.

### 1099-R Extraction
Must capture: Boxes 1, 2a, 2b, 4, 5, 7 (distribution code), 14-19 (state and local tax withheld, state, locality, distributions)
Record box 2a as `retirement_taxable` whenever the form prints it, also 0.00 and also when box 2b is checked. Leave it out only when it is blank.
Code G = direct rollover. **Box 2a says if it is taxable**: 0 into a traditional IRA or a pre-tax plan, and the untaxed money into a Roth IRA or a Roth plan
(Code H, from a designated Roth account to a Roth IRA, is not taxable). When no paper names the account that got the money, ask the person.
Code 1 = early distribution (10% penalty unless exception)
Keep boxes 5 and 7 in `boxes` of the record, `"5 Employee contributions": "0.00"` and `"7 Distribution code": "G"`. They do not go in `key_boxes`. The ledger takes
the code and the own money from there, and the tie-out holds each reason for a smaller taxable amount to them.

### Form 1099-Q (education distributions)

- Record each form's covered year, ledger `doc_id`, box 1 gross distribution,
  box 2 earnings or final-year loss, and box 3 basis. Reconcile box 1 to the
  sum of the signed box 2 and box 3. Resolve a blank or masked amount against
  the original statement and the program's basis records before proceeding.
  Enter boxes 1 and 2 in `key_boxes` as `qtp_gross_distribution` and
  `qtp_earnings`, including zeros. Keep box 3 and box 7's distribution
  code (or "FMV" when it holds a value) in the local summary.
- Inspect boxes 4a-4b, 5a-5c and 6 to identify the transfer, plan and named
  recipient. Record the student and whether the recipient files on this
  return. For a QTP paid to the beneficiary or directly to their school,
  the beneficiary is the recipient; otherwise use the account owner. For a
  Coverdell ESA (box 5c) the beneficiary is always the recipient. Keep
  identifiers masked.
- Confirm the distribution use before applying the postsecondary worksheet.
  A trustee-to-trustee transfer to another QTP, Coverdell ESA or ABLE
  account (box 4a checked) only moves the account: record it `skipped`
  with that reason and no `key_boxes`. A Coverdell ESA paid for
  postsecondary expenses uses the same worksheet. A K–12 use, §529(f)
  credentialing, loan repayment, other rollover or Roth IRA transfer
  (box 4b) stays in the ledger with its boxes and fails the tie-out, as
  the worksheet takes postsecondary uses only. The worksheet also refuses
  a box 7 code 2 or 3 (withdrawn excess Coverdell contributions, whose
  earnings are taxable whatever the expenses), 5 (death) or 6 (prohibited
  transaction), and a Coverdell with boxes 2 and 3 blank and an FMV in
  box 7: never enter those boxes as zero, since the earnings need the
  account's contribution records. Tell the user that part of the return
  needs separate preparation; never skip it to pass the gate.

[Form 1099-Q instructions](https://www.irs.gov/instructions/i1099q) ·
[Publication 970, chapter 7](https://www.irs.gov/pub/irs-prior/p970--2025.pdf)

### Form 3921 (ISO exercise)
One 3921 PER EXERCISE — a combined annual PDF holds several.
Must capture (PER exercise): Box 1 (grant date), Box 2 (exercise date),
Box 3 (exercise price PER SHARE), Box 4 (FMV PER SHARE on exercise date),
Box 5 (number of shares), corporation name.
The AMT bargain element is (box 4 − box 3) × box 5 per exercise — the
ledger row in step 6.5 explains held-vs-sold and the per-FILE record rule.


### HSA (1099-SA + 5498-SA)
1099-SA: Boxes 1 (distributions), 2 (earnings on excess), 3 (distribution code)
5498-SA: Boxes 1 (contributions), 2 (employer contributions)

### Form 1095-A (Health Insurance Marketplace Statement)
One form per Marketplace policy; Form 8962 reads every one in the tax family.
Must capture: line 2 (policy number, for a Part IV allocation only), lines
10-11 (policy dates), Part II lines 16-20 coverage start and end months, and
Part III lines 21-33 columns A (enrollment premium), B (second lowest cost
silver plan premium) and C (advance payment of the premium tax credit), every
month and the line 33 annual totals.
- The ledger records `advance_premium_tax_credit` = line 33 column C, the
  annual advance payments; 0 when column C is blank. Check it against the sum
  of lines 21-32 column C and re-read a form whose total does not match.
- These are the only two skips, and the tie-out refuses any other: a skip
  carries no amounts, so it would take column C out of line 25. Each needs
  its proof in the record, not just its reason.
  - "VOID" checked: the policy's previously received form was sent in
    error, and the instructions use neither. Every printed form has the word
    VOID by its box, so the word alone proves nothing: keep BOTH forms in
    the ledger as skips, the VOID one with "VOID" in its `form_type`, each
    with a reason starting "void", and the same `person`, payer, covered
    `source_form.tax_year` and `series_id` (and `account_last4`, the policy
    number's last four, required on both). The pairing is one to one: when
    two or more forms share those fields, record `account_last4` on every
    one so each VOID form names the one form it voids. A VOID form kept in
    the sums excuses nothing. A form type that says the box is not checked is
    not VOID. Write the plain form type `1095-A VOID` or `1095-A CORRECTED`
    for a checked box, and `1095-A` when neither box is checked.
  - "CORRECTED" checked: use it, with "CORRECTED" in its `form_type`, and
    skip the original it replaces with the reason "superseded by a corrected
    Form 1095-A" and `source_form.superseded_by` naming the corrected
    record's `doc_id`. Give both the covered `tax_year` and the same
    `series_id` (the policy's lineage), and `source_form.corrected: true` on
    the corrected one, as in [source reconciliation](source-reconciliation.md).
    Record matching `account_last4` from line 2 on both, its last four letters
    or digits, letters in capitals. If unavailable, or if the correction changed
    the policy number, hold for review: ask the Marketplace for a VOID form for
    the old number. Never substitute a shared series for the policy number.
- California's FTB 3895 ("California Health Insurance Marketplace
  Statement") is a state form, not a Form 1095-A: Form 8962 never reads it.
- The `input.form_8962` review binds every Form 1095-A file, skipped ones
  included, so the reviewer attaches and sees each.
- A form issued to someone outside the tax family (an adult child the filer
  told the Marketplace would not be a dependent) belongs to that person's
  return: keep it out of `documents/`.
- A policy shared with another tax family (divorce, separation, married
  filing separately) needs Form 8962 Part IV, which the toolkit does not
  support: record the form's whole column C and leave the return a draft.
- Part I lines 5 and 8 and Part II column B are SSNs, and lines 6 and 9 and
  Part II column C dates of birth. Never extract them, even into an
  intermediate file (AGENTS.md §1): a first name and the coverage months
  identify a covered individual in the summary.
- Form 1095-A is never attached to the return; the worked Form 8962 is.
