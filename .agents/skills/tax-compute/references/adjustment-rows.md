# The rows behind the adjustments of Schedule 1

For Step 4, when line 10 of Form 1040 has an amount beside half of the self-employment tax. `income-and-agi.md` says which
adjustments there are.

Write a row in `schedule_1_support.rows` for each of these: the Schedule 1 `line`
(11 educator expenses, 13 HSA, 20 IRA, 21 student loan interest), the `amount`, and as `source_ref` the paper or worksheet that shows it.
Student loan interest is what the worksheet of Schedule 1 allows, not what Form 1098-E shows: at most $2,500, less above
`federal.student_loan_phaseout.{single|mfj}.start`, nothing from `end` on or on a married separate return. Between the two, write what was paid (1098-E box 1) as `paid` in the row too. The review checks it.
The review also holds the other rows to what counts, not to what was paid:

- Line 11: one limit for each educator. Above $300, fetch `federal.educator_expenses.limit` for the year.
- Line 13: the same amount as `form_8889_hsa.line_13_hsa_deduction` (the sum of both forms for two spouses), not more than the person paid (line 2), nor than `federal.hsa_limits` less what the employer paid.
- Line 20: the limit of the year, and less above an income for a person with a plan at work, or whose spouse has one. It reads `federal.ira_limits`, the dates of birth,
  `flags.has_employer_retirement_plan` with `_spouse`, the job plans on each Form W-2 (own payments, and box 13, which counts more than the answer in the profile) and a plan of an own business (line 16). It is never more than pay and business profit. Money within the limit that gives no deduction goes to
  Form 8606 as own money. Money over the limit does not: it must come out by the due date, or Form 5329 taxes it.
- On a joint return, write one row for each person, with `person` as `primary` or `spouse`, when the two limits are not the same or one row is over the limit of one person.

Give that paper to the review `input.adjustments`. Leave out what `schedule_se` works out: line 15, and its part of
lines 16 and 17. A row for line 16 or 17 is for another plan or policy, never the same one again. When only one
spouse has a Schedule C, a partnership's earnings of the other go in `by_owner` too. A partner without any
Schedule C has no `schedule_se`, so line 15 needs a row.
