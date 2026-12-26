# Source form reconciliation

Use the original statements and the taxpayer's verified receipts to decide
which amounts belong on this return. Preserve each physical file's intake
record and `source_sha256`, including copies and replaced versions.

## Copies and corrections

- For an exact copy under another filename, retain one active record. Mark
  the other `skipped` with its reason and set
  `source_form.duplicate_of` to the retained `doc_id`. Tie-out checks the
  digests, recipient, payer and form identity.
- For a superseded form, keep its skip record and set
  `source_form.superseded_by` to the corrected record's `doc_id`. Put the
  covered `tax_year` and the same reviewed `series_id` on both records and
  set `source_form.corrected` to `true` on the active record. The series id
  is an opaque label for the issuer's account or statement lineage. Use the
  printed corrected indicator or issuer correspondence. Keep distinct ids
  for separate statements, even when the amounts match.
- Name the correction in `form_type` too: "Form W-2c", or the 1099 with
  "Corrected". A W-2 is corrected only by a W-2c, so a plain W-2 cannot
  supersede another.
- For a form for another year, such as last year's W-2, leave the file where it is. Mark it
  `skipped` with its reason, keep its real `form_type`, and set `source_form.tax_year` to the
  year it prints. Tie-out lists the document for a check. Where the PDF does not print that year,
  or prints this return's year too, ask the person whether it holds amounts for this return. If it
  holds none, add `"read_by_person": ["skipped"]`. Never add that without their answer, and do not
  move, rename or relabel the file to get past a check.
- When two or more active forms share the recipient, the form and an issuer
  name (one name's words contained in the other's), give each a distinct
  reviewed `series_id`, such as the account or control number's lineage. A
  download repeated, a PDF beside its CSV export, or a correction does not
  change the bytes into a different statement. A consolidated 1099 relates to
  every 1099 from that issuer.
- A standalone 1099 already reported inside a consolidated statement is a
  skip with `source_form.included_in` naming the consolidated record.
  On an included Form 1099-NEC, record Box 1 (Box 1a from TY2026) in
  `source_form.included_boxes.self_employment_gross`. For an included Form
  1099-K, record Box 1a in `source_form.included_boxes.form_1099k_box_1a`
  and record the amount routed to business in
  `source_form.included_boxes.self_employment_gross`. This link requires the
  full Box 1a amount routed to business. Keep a Form 1099-K with a mixed or
  nonbusiness route active, route its receipts separately, and leave its
  amounts off the consolidated record. The retained
  consolidated record carries the combined gross for the included business
  forms in `key_boxes.self_employment_gross`. The included amounts serve as
  evidence and the retained record contributes the gross to the return.
  If one statement includes both positive 1099-NEC and 1099-K amounts, its
  own 1099-K section included, use separate active business source records so
  the books can track overlap. Copies of one included form record one amount.
  A second copy or the superseded original of an included form names that
  included form in `duplicate_of` or `superseded_by`, never the consolidated
  record; the statement's receipts then count once.
- For an included Form 1099-MISC, leave `key_boxes` empty on the skipped
  record and put its reviewed source boxes in `misc_income`. Record Box 1
  rents on an active Form 1099-MISC with its own rental source, and leave that
  form's amounts off the retained statement's `misc_income` and `key_boxes`:
  kept in both, its withholding counts twice. In the
  retained statement, record the MISC section in `misc_income` and put
  business gross and federal withholding from other sections in
  `other_business_gross` and `other_federal_withholding` within that object.
  Reconcile the retained `key_boxes` to the combined amounts for business
  gross, miscellaneous other income and federal withholding. Included MISC
  gross shares the coverage check with included 1099-NEC and 1099-K gross.
- A skipped W-2 or 1099 beside an active one from the same issuer and
  recipient needs one of `duplicate_of`, `superseded_by` or `included_in`.
  A reason alone is not checked, and a real second form would vanish.
- Use the existing `payer`, `person` and `form_type` for the issuer, owner
  and form. Record `source_form.account_last4` only when needed to identify
  an account. Never use SSNs or full account numbers as record ids.

The filing package includes the reviewed copy and correction dispositions.

## Expected forms

Match the payer and the type of amounts present on the form. For example, a
consolidated statement with both interest and dividends can clear both
expected entries. An interest-only statement clears the interest entry. Carry
any known `person` or `account_last4` in the expected-source profile entry.

If the issuer confirmed that no form was issued for this year, keep the entry
as an object with its `name` or `institution` and set
`resolution` to `issuer_confirmed_no_form`. Keep the confirmation locally. An
expected form whose arrival or issuance has not been resolved remains open.

## Business Forms 1099-NEC and 1099-K

Keep each form's reported business gross in `self_employment_gross` and
preserve its withholding separately. Use the taxpayer's receipt-level books
to identify when both forms report the same payment. A 1099-K requires a
documented disposition, source routing, or reconciliation. Equal amounts alone
do not establish that two payments are the same. [IRS Form 1099-K guidance](https://www.irs.gov/businesses/what-to-do-with-form-1099-k).

Copy each 1099-K's original Box 1a in `form_1099k_box_1a` and route its
reviewed receipts to the appropriate categories (`self_employment_gross`,
`personal_1099k`, `capital_proceeds`). The routed amounts must add up to
Box 1a to the cent: every dollar has a line, and a remainder left unrouted
drops from the return. The rule follows the box onto any record: a
consolidated statement carrying a 1099-K's Box 1a routes all of it to
`self_employment_gross` or `personal_1099k`, because its `capital_proceeds`
is also the Form 1099-B total. Record a 1099-K with capital receipts as its
own document, with a [`broker_sales`](#broker-sales) lot (Box B or E) for each
sale. Record an explicit Box 1a zero when the effective form reports zero. Personal-item gains go to Form 8949. Personal-item losses are
nondeductible.

When the return has a business — `flags.has_self_employment` true, an active
Schedule C, or business receipts in the ledger — review the receipts before
treating any portion of a 1099-K as personal, including personal sales routed
to Form 8949. Record `input.1099k_personal_routing` with `--outcome reviewed`
using the material-evidence command. Bind the current `parse_ledger.json`
and each affected 1099-K with repeatable `--input` arguments. Include
supporting transaction records when used. Refresh the review after a source
or its ledger entry changes.

When one recipient has both business forms, active or included (a form
recorded for both spouses counts for each), ledger the accounting source with the
same taxpayer `person` and a `source_form.tax_year` matching the return. Give
the record only the `self_employment_book_gross` category and
`business_receipts` rows with `payment_id`, `amount`, and `reported_by`.
`reported_by` contains each active form record's `doc_id` for that payment.
Unreported receipts have an empty list. Keep a repeated payment on one row
and give every distinct payment its own local id.

When a row names more than one reporter, set `evidence_file` to the
workspace-relative processor transaction report or client remittance that
identifies the shared payment. It is never a document the ledger records,
whatever its status, nor a `summaries/` file: a copy of the form cannot prove
the form overlaps. Review that source alongside the forms and
record `input.business_receipt_overlap` with `--outcome reviewed`.
Bind `parse_ledger.json` and every named evidence file with repeatable
`--input` arguments. Refresh the review when the receipts or evidence change.

Identify the owner and assign an opaque `business_activity_id` to each active
business source, including forms, books and worksheets. Require the source
digest and `source_form.tax_year`. Each payment must belong to the same
person and trade as every reporter. When using books, include all the
return's business receipts in the books, separated by trade. Otherwise
each active reported business amount counts once. Include cash sales
through the books: line 1 above the ledger's receipts is refused.

One document can serve two trades of one owner, such as a Form 1099-K for a
shared payment account. Give each of its book rows and `business_costs`
entries its own `activity_id`, and leave `business_activity_id` off the form
and off the shared book. Payment ids need to be unique in one trade only.

Record `business_costs` as an object keyed by stable, unique source row
references. For a standalone cost document use form type `Schedule C expenses`
and empty `key_boxes`. For an expense record the category, gross `amount`,
reviewed `business_use` fraction and `allowed` after limits. Record disallowed
amounts with zero allowed; a wholly personal cost has `business_use` 0. Give
an `other` cost a `description`, which the form lists. For a separate
`home_office` or `depreciation` worksheet its category names the worksheet and
`amount` is its reviewed allowance. For actual home expenses add
`form_8829_line_14`: that part is allowed without a profit. Use the same reference once only, even if supported by several
documents. Resolve duplicate copies before ledgering. Obtain the review
from the taxpayer and document it in answers.md before computing.

Use the verified book total for each trade's line 1.
Tie-out checks each form's full reported amount against the linked rows and
the unique payments against line 1. The filing disclosure includes the count
and total of overlapping receipts counted once.

## Broker sales

Keep the source digest and the statement's total `capital_proceeds`.
For securities add a top-level `broker_sales` list to that document record.
Each sale needs an opaque local `broker_account` alias (never an account
number), a `sale_id` unique in that account, `box` (A/B short or D/E long),
`direct` (boolean), `proceeds`, and `reported_basis`. Read the printed
basis independently of supplemental records. Zero means a printed zero.
Use null for missing basis and resolve before filing. Enter `wash_sale`
as the positive disallowed amount. On mixed statements record the digital
portion separately as `digital_proceeds` within the total and route it
through the digital import. A digital-only 1099-B uses that field alone.

A long statement needs few entries. Covered sales with no wash sale, no
correction and no code can be one entry per box, marked `direct: true`, with
the statement's printed subtotal and a `sale_id` such as `box-d-total`. List
each lot that has a wash sale, a correction or a code on its own, and take it
out of that subtotal. Lots must add up to `capital_proceeds`. Copy a box 1d
in parentheses (a loss on an option or a forward contract) as a negative
`proceeds`.

For a correction, record the full `corrected_basis` and `basis_evidence`
with the ledger `doc_id`, `sha256` of that document and a unique
`reference` to the supporting lot on the statement or supplement.
Re-read a replacement statement and rebuild the affected lots. For RSU or
ESPP corrections also mark `employer_stock: true` and ledger the increase
once; where a noncovered lot prints no basis, the increase is all of the
corrected basis. Never infer compensation from proceeds. For any other Form
8949 code add an `other_adjustments` list: each entry has one reviewed `code`,
the signed `amount` (0 where the code carries none) and the same three evidence
fields. Stop for
review if the evidence is missing. A supplement marked `superseded_by` no
longer supports the lots that cite it.
