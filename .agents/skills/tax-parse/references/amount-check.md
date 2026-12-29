# Is each recorded amount printed in its document?

`parse_records --build-ledger` and the tie-out look for every recorded amount except 0 in
the text of its own document. They look at `key_boxes`, the `broker_sales` lots and the
`business_costs` amounts. A digit read wrong stops here (exit 2), with the document and
the category. The amount itself is not shown.

**First read the document again.** Most stops are a misread box. Correct the record and
build the ledger again. Use a field below only when the record is right.

| The amount is | Do this |
|---|---|
| A sum of printed amounts (1099-INT box 1 + box 3, two W-2 copies in one file) | `"amount_parts": {"taxable_interest": [1000.00, 250.00]}`. The parts must add up, and each must be printed in the document. Repeat a part that counts more than once (twelve equal premiums). |
| A printed amount less one that another document already reports (Form 5498-SA box 2 less W-2 code W) | A negative part: `"amount_parts": {"hsa_contributions": [4300.00, -2000.00]}`. For a deduction or tax withheld, the negative part may be printed in any document of the return. For income, it needs its reason (below). Two shares must be different money: REIT dividends are a part of the ordinary dividends, and no share beside them. |
| Interest or a dividend less than its box: the part of a nominee, a bond premium, a dividend that is not qualified because the shares were held too short | The box and what comes off, with a minus: `"amount_parts": {"taxable_interest": [1000.00, -250.00]}`, and why in `taken_off` (below). The build compares the positive parts with 1099-INT boxes 1 and 3, with 1099-OID boxes 1, 2 and 8, and with 1099-DIV boxes 1a and 1b. Tax withheld, foreign tax and the penalty for an early withdrawal never come off here: they have their own lines. |
| A share of one printed box that goes to two categories (Form 1099-MISC box 3: part business, part other income) | The box less the other share, for each: `"amount_parts": {"self_employment_gross": [10000.00, -4000.00], "miscellaneous_other_income": [10000.00, -6000.00]}`. |
| In a document with no readable text: a photo, a scan, an old `.xls` | Ask for the PDF from the payroll, bank or broker site, or save the `.xls` as `.xlsx`. If there is none, **ask the person** to read each amount to you, record it, and list its name in `"read_by_person": ["wages", "federal_withholding_w2"]`. Name a zero and a blank box too, but not a box marked `unread`. For an amount worked out or converted, they read you the printed figures behind it. For lots the name is `broker_sales`. |
| In a skipped document, or a page of it, with no readable text | Ask the person what it is. If it holds tax amounts, record them. If not, add `"read_by_person": ["skipped"]`. An exact copy or a replaced form whose `source_form` names the record that counts needs nothing. |

**What comes off an income needs a reason.** An amount that is only printed somewhere proves nothing: the box of 40,000 once proved its own -40,000. Write
one row for each negative part in `taken_off`:

```json
"amount_parts": {"taxable_interest": [1000.00, -250.00]},
"taken_off": {"taxable_interest": [{"amount": 250.00, "reason": "nominee", "doc_id": "1099-to-the-owner"}]}
```

- `counted_in`: another active record counts the same income. `doc_id` names it. It must have the same category with that amount, and it counts once.
  An equal amount is no link: the two papers must name the same payer (or one of them names the payer of the other), and no different account or day of
  payment. When they do differ and it is the same money all the same, **ask the person**, and add `"confirmed_by_person": true` beside `doc_id`.
- `in_wages`: dividends on restricted stock that Form W-2 has as pay. Ask the person. Take what box 1b has of it off `qualified_dividends` too.
- `nominee` (interest, dividends, capital gain distributions), and for interest `accrued_interest`, `bond_premium`, `oid_adjustment` or `reported_before`
  (savings bonds). `doc_id` names the paper that prints the amount, also this document when it is in a box of its own, such as box 11. A box that has a
  category, such as tax withheld, is no proof, and neither is an amount as large as the box: a copy and a total print that too. The label of the amount, or of
  its column, must name the reason (a premium, accrued interest): the closing value of an account is no premium. One printed amount comes off once.
- `held_too_short` (`qualified_dividends`, `qbi_dividends`): the shares were held for 60 days or less (45 for `qbi_dividends`) around the dividend. Without it
  the person pays too much. No row is needed when the document itself prints `Days held` for each holding. Else name the paper that shows the days.
- No paper prints it: **ask the person**, and write `"confirmed_by_person": true` in place of `doc_id`. Never write it on your own.

Each row is named in both PDFs. A box that is split between two categories needs no row when the shares add up to the box and `amount_parts` has both. Nothing
comes off `self_employment_gross` this way: when a Form 1099-K and a Form 1099-NEC count the same payment, use the receipt-level book in
[source reconciliation](source-reconciliation.md).

`read_by_person` says that a person looked at the document and told you the amount. Never
write it for an amount that you remembered, guessed or read yourself. Do not open the
image: it can show a full Social Security number. Each use is named in both PDFs.

These need no extra field:

- A total of a CSV or XLSX column, or of its rows with the same label. A total row that the
  table prints is not added again.
- Lots that add up to `capital_proceeds`, and for each account one subtotal less the lots
  listed on their own. The sales behind one Form 1099-K add up to its gross.
- State or local withholding that adds up from its breakdown, and a Form 1099-K split that
  adds up to its box 1a.
- A box that a Form W-2c does not repeat, when the W-2 it replaces prints it. It is listed:
  check that the correction does not change it.
- Amounts no form prints, such as the incentive stock option spread, the overtime premium, and a foreign statement converted to dollars. They are listed as
  not checked. So is a corrected basis or an adjustment that its cited document does not print.
- A page that is a photo in a document with text. It is named: check that nothing on it is
  missing.

## Is it the right box, sale and year?

A number from the wrong box is printed too. So the build compares the record with the `boxes` that it keeps, and the tie-out compares it with the text
of the PDF, wherever a label and its amount stand on one line:

- Pay, tax withheld, interest, dividends, capital gain distributions, 1099-R boxes 1 and 2a and SSA-1099 box 5, each with its own box. A category that the
  record lost counts as 0. Two equal amounts in two boxes are two amounts.
  "Gross distribution" on a Form 1099-SA or 1099-Q is no money out of a retirement account: the form named above the amount decides.
- Each sale of a Form 1099-B: proceeds, cost and wash sale, and short-term or long-term by box 2, by the heading over the sale or by its dates. All of them
  must stand in one row of the statement, or in one list of its boxes, and two sales with equal proceeds need a row each. Write the boxes of a list in the
  order of the statement: `Box 1d Proceeds A`, `Box 1e Cost A`, `Box 2 A`, then those of the next sale.
- The year of a Form W-2, 1098 or 1099. On a Form 1099-G it is the calendar year: box 3 is the year of a refunded state tax. A form for another year is recorded as skipped. If the person reads the year of the return on it, add
  `"read_by_person": ["tax_year"]`.

Most real forms print a row of labels over a row of amounts, and the text cannot say which amount is which. So the build stops when a PDF of Form W-2, 1099
or SSA-1099 has income or tax withheld and the record does not keep its box.

**What it cannot see.** A wrong label in `boxes` itself. The second read (step 6.7) is for that. A document with an amount of 10,000 or more needs one before the
final package, and the tie-out compares it with the record. The box counts, also when
all of it was taken off. A document that changed needs a new one. Ask the second reader also for:

- **Sales:** `reported_basis`, the cost of all recorded sales together.
- **Business costs:** each amount under the name that `business_costs` has. In business books the gross is `self_employment_book_gross`, not `self_employment_gross`.
- **A Form W-2c:** give the reader the W-2 that it corrects too. The corrected amount counts, and an amount that it does not repeat comes from the old form.
- **A statement in another currency:** convert the amounts of the second reader at the same rate.

An amount that another document already counts, such as property tax on Form 1098 box 10 and on the county bill: record 0 with
`"amount_parts": {"real_estate_taxes": [12400.00, -12400.00]}`. An amount that no paper prints, and how much of a Form 1099-K was business, need no second read.
