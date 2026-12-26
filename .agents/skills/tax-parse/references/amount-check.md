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
| A printed amount less one that another document already reports (Form 5498-SA box 2 less W-2 code W) | A negative part: `"amount_parts": {"hsa_contributions": [4300.00, -2000.00]}`. The negative part may be printed in any document of the return. |
| In a document with no readable text: a photo, a scan, an old `.xls` | Ask for the PDF from the payroll, bank or broker site, or save the `.xls` as `.xlsx`. If there is none, **ask the person** to read each amount to you, record it, and list its name in `"read_by_person": ["wages", "federal_withholding_w2"]`. For lots the name is `broker_sales`. |
| In a skipped document with no readable text | Ask the person what it is. If it holds tax amounts, record them. If not, add `"read_by_person": ["skipped"]`. |

`read_by_person` says that a person looked at the document and told you the amount. Never
write it for an amount that you worked out, remembered or read yourself. Do not open the
image: it can show a full Social Security number. Each use is named in both PDFs.

These need no extra field:

- A total or a share of a CSV or XLSX column, by the label beside it.
- Lots that add up to `capital_proceeds`, and one subtotal less the lots listed on their own.
- State or local withholding that adds up from its breakdown, and a Form 1099-K split that
  adds up to its box 1a.
- Amounts no form prints, such as the incentive stock option spread, and a foreign statement
  converted to dollars. They are listed as not checked.

**What it cannot see.** A number from the wrong box is also printed, so it passes. So does
an amount recorded as 0 or left out. The second read (step 6.7) is for those.
