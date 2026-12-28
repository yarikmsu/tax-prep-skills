# Self-employed retirement plans and medical premiums

Schedule 1 lines 16 and 17. Read this after Step 3 of `income-and-agi.md` when there is a Schedule C and
a retirement plan or a medical premium of that business. Go back to Step 4 there.

## Self-employed retirement plans

For each Schedule C owner, review the covered-year IRS Publication 560
worksheet, including compensation, employer aggregation, contributions
already deducted elsewhere and shared elective deferrals. Verify
`federal.retirement_401k.elective_deferral` and `total_annual_limit` for
the return year. Keep catch-ups, excess deferrals, multiple plans on one
statement and unresolved controlled groups out of this path. Stop for
separate review if ordinary limits and one worksheet per plan cannot
substantiate the deduction. Roth deferrals use the same limits but are never
deductible, so record them apart. A SIMPLE plan is not supported: that return
belongs in tax software. A partner's plan rests on K-1 earnings, which this
path does not read: skip its statement in the ledger with that reason and
keep the reviewed deduction in `other_adjustments`, or in line 10 where there
is no Schedule C.

When there are adjustments beyond half the SE tax or plan records, enter
`schedule_se.inputs.retirement` with `confirmed: true`, `other_adjustments`
excluding lines 15 and 16 (required with an empty list too), and a `plans`
list (empty for no claim). Each plan needs a local `plan_id`, `person`, `kind` (w2, solo_401k or sep),
`source` ledger document ID and `reviewed: true`. Include every W-2 for
a self-employed plan review. For each solo or SEP plan also give the
deduction worksheet document ID in `worksheet` and a map of Schedule C
activity IDs to deductible dollars in `allocations`. Include the reviewed
line 16 total once in `remaining_adjustments`. Use the resulting
`schedule_se.retirement_by_trade` amounts for QBI.

## Self-employed medical premiums

For each trade with a plan, apply the covered-year Form 7206 instructions.
The engine supports ordinary TY2025 and TY2026 Schedule C medical policies. Stop for
separate review of long-term care, excluded income, additional SE income,
public safety exclusions or other unsupported cases. Ask about subsidized
coverage eligibility through either spouse and any qualifying family
member for each month, even when nobody enrolled.

Record `schedule_se.inputs.health` with `confirmed: true` and a `policies`
list, empty for a confirmed absence. For a claim, confirm
`regular_schedule_c_only`. Record `other_adjustments` excluding lines
15–17 (with an empty list too) and `other_medical` excluding these policies. Include the line 17
total once in both remaining adjustments and the retirement review's
other adjustments. Each policy names its ledger `source`, `activity_id`,
`established_under_trade`, `marketplace`, and twelve ordered `months`
with month number, premium, and explicit eligibility booleans
`own_employer`, `spouse_employer` and `other_family_employer`.

Pass the same medical total, without the premiums line 17 deducts, to
`compute_schedule_a` and `compute_ca_itemized`, and keep the
`medical_expenses` each records. California itemizes by its own election.

Answer `marketplace` for the policy itself, not for the household. A
Marketplace policy at full price, with both credit questions answered no, is
an ordinary one. Where there is a credit, review Publication 974 with Form 8962, record
`coordination_reviewed`, the worked form in `reviewed_8962` and the
coordinated ledger `worksheet` ID. Revisit the review whenever the form
changes. For the other policies, record any reviewed unused
premiums claimed on Schedule A in `schedule_a_by_trade`. Never count a
premium twice. Read `schedule_se.health_by_trade` for QBI.
