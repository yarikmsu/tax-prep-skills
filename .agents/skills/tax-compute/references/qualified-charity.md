# IRA money that went straight to a charity

For a row with the reason `qcd` in `retirement_support` (Step 3), or with that `exclusion_reason` in the Form 8606
worksheets: the two fields below work in both. `income-and-agi.md` says who can have one.

An IRA deduction for a year in which the person was 70½ or older makes the amount that stays out of income smaller, until
each deduction was used once (IRC 408(d)(8)(A)). Ask for the deductions of this year (Schedule 1 line 20) and of each
earlier year since that age, and which part already made an earlier `qcd` smaller.

Write in the row, beside `taxable` and `paid_on`:

- `paid_to_charity`: what went straight to the charity. Leave it out when that is all of box 1.
- `earlier_deductions`: what is left of the deductions of earlier years, 0 when the person says that there is none. Without
  it both PDFs say that nobody recorded it.

The amount that stays out (box 1 less `taxable`, or `excluded`) is at most `paid_to_charity`, up to the yearly limit, less
both deductions (Pub. 590-B, Appendix D). Example: 10,000 went to
the charity, 3,000 is deducted this year and 4,000 is left from earlier years: 3,000 stays out, and `taxable` is 7,000. On a
joint return the deduction of one spouse does not touch the `qcd` of the other, so the row for line 20 needs `person`.

The other way is to take no deduction this year and to keep the payment into the IRA on Form 8606 as own money.

A JSON paper named in `source_ref` with a `taxable` amount must have the same amount as the row.
