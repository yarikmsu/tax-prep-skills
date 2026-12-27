# tax-setup Step 2 — questions for one state

`interview.md` sends here for New York, North Carolina, Washington or Florida, and for a person with a second state. Read only
the part it names, then go back. Nobody else needs this file.

## Contents

- A second state: time spent, or a home, in another state
- Work from home for an office in another state
- Income from another state
- Washington and North Carolina
- New York City and Yonkers
- Florida: business or rental property (DR-405), whoever owns it
- Florida: residents, and owners of a home there

---

## A second state

**State the test. It is NEW YORK's, and only New York's** → sets
`flags.statutory_resident_of_another_state`. **New York taxes you as a
resident on ALL of your income, wherever it arose, if you spent 184 days or
more in the state AND kept a permanent place of abode there for substantially
all of the taxable year — more than 10 months from tax year 2022 (more than 11
months before it). Any part of a calendar day counts as a day, and you do not
have to have been at the home for the day to count. This applies WHATEVER your
domicile is**, which is how somebody who moved to Florida and kept the
Manhattan apartment stays a New York resident. Both prongs are required: days
in hotels is not it, and an empty apartment is not it. Tell them what does NOT
count — travel through the state, days confined to a medical institution,
active service in the armed forces — and that an undergraduate's term-time
residence is not a permanent place of abode. The New York CITY and Yonkers
tests are the same tests applied at that level, so ask the NYC question below
whenever NY appears in these counts, not only when the address is NY.
**Do NOT transplant these numbers to another state** — Massachusetts has no
abode-duration prong at all, Connecticut requires the whole year, and
California has no mechanical test whatsoever. For any state other than New
York, record the counts and hand it off; do not conclude.
Only set the flag when that other state actually TAXES INCOME — screen against
`capabilities._NO_INCOME_TAX_STATES`, or a snowbird with a Florida condo gets
blocked over a tax that does not exist. Two resident states tax the same income
and the credit between them is NOT modeled here, so this BLOCKS at
`/tax-compute` — tell the user now, not at compute time. Figures and sources:
`docs/contributing/residency-guardrails.md`.

## Work from home for an office in another state

This changes the NONRESIDENT allocation, not the residency test. **Wages are sourced where the
work is physically performed**; only Connecticut, Delaware, Nebraska, New York
and Pennsylvania (plus New Jersey's reciprocal version) apply a
convenience-of-the-employer rule, and New York's needs the employee's PRIMARY
OFFICE to be in New York before a home day counts as a New York work day.
Feed that into the source-income question of `interview.md` only when the employer's state
is one of those; treating every out-of-state employer as source income would
block the ordinary remote worker on correct data.

## Income from another state

**Capture WHICH state the income is sourced to and gate the
flag on that state** — set
`flags.has_nonresident_source_income` ONLY when the source state is NOT
on the no-income-tax allowlist
(`capabilities._NO_INCOME_TAX_STATES`: AK, FL, NV, SD, TX, WY, plus TN
for `tax_year >= 2021`). A source state with NO individual income tax at
all cannot impose a nonresident filing obligation on any of these income
types, regardless of amount — setting the flag anyway would false-block
`/tax-compute` on an unmodeled return that was never actually owed (e.g.
a CA resident's NV consulting gig, or an FL resident's TX K-1). Every
OTHER source state — including WA, which is deliberately NOT on that
allowlist despite taxing no wages (its capital-gains excise is a
separate, narrower tax) — keeps the flag set: fail-closed for anything
not affirmatively no-tax, since an unmodeled real income-tax state's
filing obligation is the dangerous direction to miss. This is DISTINCT
from `moved_states_this_year` (which only fires on a mid-year move): a
full-year resident of a no-tax state like FL can still owe a nonresident
return on out-of-state income, with no resident-state credit mechanism
to offset it. Nonresident state returns are NOT prepared — the source
state's tax on that income is unmodeled (`/tax-compute` capability gate
will block; tell the user now, not at compute time).

## Washington and North Carolina

For Washington, ask whether special federal
gain rules (section 1256, QOF, other RCW 82.87.020 normalization) apply →
`wa_has_special_gain_rules`; and whether there are registered domestic partners
or separately filed spouses → `wa_has_separate_household`. Set both true/false;
absent/null blocks. Record all `washington_inputs` in tax-compute's WA reference,
including reviewed asset exemptions, carryforward history, deduction eligibility
and same-asset credit worksheets. Confirm full-year WA domicile. There is no
wage income tax; excise zero requires reviewing ALL long-term gains.
Also ask whether the filer has checked the separate Working Families Tax Credit
application at https://workingfamiliescredit.wa.gov/eligibility. ITIN filers may
qualify under its EITC-equivalent rules. Record the application decision in
answers.md; no WFTC amount is inferred or included in the excise return.

For a North Carolina resident, ask every NC screening question below and
record explicit true/false answers; legacy missing answers block computation.
Read the covered year's D-401 Schedule S and D-400TC with the taxpayer.

- Bonus depreciation or section 179 adjustments? → `nc_has_business_adjustments`.
- Recovery deductions from prior-year NC add-backs (B23/B24/B34-B37)? → `nc_has_recovery_deductions`.
- A federal NOL add-back or NC NOL deduction? → `nc_has_nol`.
- Income or loss as an owner of an NC Taxed PTE? → `nc_has_taxed_pte`.
- Any other Schedule S deduction outside supported B17-B21, including B22/B25-B33? → `nc_has_other_schedule_s_deductions`.
- Historic rehabilitation, carried-over or NC-478 business credits? → `nc_has_other_credits`.

Each yes names an unsupported worksheet at the capability gate. Other Schedule S
ADDITIONS are reviewed manually and disclosed on `meta.limitations`; do not
omit them silently. Ask about a government/military 1099-R, Bailey and
uniformed-services eligibility; retain the taxable amount and the asserted
deduction separately for compute. Ask whether the filer can be claimed as a
dependent, and for MFS whether the spouse itemizes NC, who paid each expense,
and the spouse's mortgage/property deduction. Ask about raw NC Schedule A
expenses even when federal standard deduction was elected. Record these
answers in `answers.md`; a missing answer is never a zero.

## New York City and Yonkers

- If NY appears anywhere — the address, `residency.domicile_state`, or either
  count above: are you a New York City resident? → sets `nyc_resident`.
  **Not "if state is NY"**: the taxpayer this matters most to has a Florida
  address and a Manhattan apartment, and an address-gated question never
  reaches them. **If NY appears nowhere**, the condition has answered the City
  and both Yonkers questions: set `nyc_resident`, `yonkers_resident` and
  `yonkers_nonresident_earnings` to `false`. They ship `null`, and a null one
  blocks the gate as unanswered.

  This flag used to BLOCK the return and is now the **city-tax switch** — the
  New York City resident tax is computed on it (IT-201 lines 47-54). That
  makes an unanswered one worse, not better: a missing answer once stopped the
  return loudly and would now omit the city tax from a return that owes it, so
  it must still be answered explicitly, true or false.
- **On a JOINT return, ask a second question**: how many of you were New York
  City residents for the WHOLE year — both, or only one? → sets
  `nyc_resident_spouses` (0, 1 or 2). One household boolean cannot carry this:
  `nyc_resident` says whether the household owes city tax at all, and this says
  whether BOTH spouses are residents. **When exactly one was, IT-201 line 47 is
  not used at all** — that return is computed on line 51, which this engine
  does not do, and it REFUSES rather than taxing the whole household. Leaving
  it unanswered refuses too: assuming two over-states the city tax for a
  Manhattan-and-Connecticut couple by the non-resident spouse's entire share.
  NEITHER refuses as well: on a return that owes City tax it means both
  spouses lived in the City for only part of the year.
- **On every OTHER return, ask instead**: were you a New York City resident for
  the WHOLE year? → sets `nyc_resident_full_year` (true or false). A City
  resident for only part of the year figures the City tax on IT-360.1 (IT-201
  line 50), which this engine does not do, so `/tax-compute` REFUSES rather than
  taxing the whole year's income, and an unanswered one refuses too. Tell the
  taxpayer now, not at compute time.
- Under the same "if NY appears anywhere" condition, ask BOTH Yonkers
  questions. They are two DIFFERENT taxes with two different populations, and
  a taxpayer can owe either without the other, so one question cannot stand
  for both:
  - "Did you live in Yonkers?" → sets `yonkers_resident` (the resident income
    tax surcharge, IT-201 line 55)
  - "Did you EARN wages or self-employment income in Yonkers while living
    somewhere else?" → sets `yonkers_nonresident_earnings` (the nonresident
    earnings tax, line 56)
  - **If they lived in Yonkers, on a JOINT return** ask how many of you lived
    in Yonkers for the WHOLE year → sets `yonkers_resident_spouses` (0, 1 or
    2). With exactly one, the surcharge is figured on that spouse's tax as if
    you had filed separately (special condition Y1), which this engine does
    not do, and `/tax-compute` REFUSES; zero refuses too.
  - **On every other return**, ask whether they lived in Yonkers for the
    WHOLE year → sets `yonkers_resident_full_year` (true or false). A
    part-year Yonkers resident files IT-360.1 (line 57), which is not modeled,
    so false or unanswered refuses. Tell the taxpayer now.
  - **If either Yonkers answer is yes**, ask whether the return reconciles a
    STAR credit on Form IT-119, and record its line 3 amount in `answers.md`,
    0 when there is none. The Yonkers worksheet takes it back out of the
    credits, and `/tax-compute` refuses without an answer.
  - **If they earned in Yonkers while living elsewhere**, record in
    `answers.md` the wages and self-employment earnings earned in Yonkers
    (Form Y-203 Schedules A and C allocate a job done partly outside it) and
    any START-UP NY wages. On a JOINT return Form Y-203 is not modeled and
    `/tax-compute` REFUSES, because its limit can be read as each spouse's
    surcharge figured as if they had filed separately; tell the taxpayer now.
    Someone who lived in Yonkers for part of the year and earned there while
    living elsewhere is a part-year resident, which refuses too.

  Both are required-present for the same reason `nyc_resident` is: absence
  reads as False and drops a real liability.

## Florida: business or rental property (DR-405), whoever owns it

  - **If the property is located in Florida, first ask: "Do you have
    property in more than one Florida county (or more than one business
    site/account within a county)?"** (Codex round-16 P2, verified against
    floridarevenue.com's TPP taxpayer guidance: "You must file a single
    return for each site in the county where you transact business," the
    $25,000 exemption is tracked "per return" not per taxpayer statewide,
    and the F.S. 196.183 continuing-filer waiver is granted/tracked "at
    the individual return level" — DR-405 is filed PER COUNTY/PER ACCOUNT
    with that county's property appraiser, so filing history, the January
    1 value test, and appraiser-request status can all differ by county:
    equipment in one county may already be covered by the waiver while a
    second county's rental furnishings still need an initial return).
    **Repeat the three follow-ups below for EACH Florida county/account
    separately** — do not answer them once for "the property" as a whole:
    (1) "Was the INITIAL DR-405 already filed in a prior year for THIS
    county's/account's property?", (2) "What was THIS county's/account's
    property value AS OF JANUARY 1 of {tax_year} — not its value today —
    did it exceed $25,000?" (DR-405's $25,000 exemption, F.S. 196.183, and
    the filing obligation itself are both determined by the property's
    assessed value on the January 1 assessment date, not its value at
    interview time — a taxpayer whose exempt equipment was worth over
    $25,000 on January 1 but was later sold or depreciated below that
    threshold before this interview must still get the filing reminder,
    not a false pass from reporting "current value", Codex round-9 P2),
    and (3) "Has THIS county's property appraiser specifically requested a
    return this year?" — the statute's one override on the waiver, and the
    taxpayer may know this even without prompting. Set
    `flags.fl_business_tangible_property` (the DR-405 Apr 1 calendar
    reminder) if ANY ONE county/account requires a filing THIS year: its
    initial return has NOT yet been filed, OR its January-1 value exceeded
    $25,000, OR its appraiser requested one. **Record WHICH counties/
    accounts require a return (and which are covered by the waiver) in
    `answers.md`** — the calendar reminder itself stays a single generic
    "check whether you owe DR-405 this year" prompt (round-7 finding D),
    but the per-county detail is what tells the taxpayer/preparer which
    specific county property appraiser(s) actually need a return filed.
    Only when EVERY county/account clears the waiver (initial already
    filed, value ≤ $25,000, no appraiser request, for ALL of them) do NOT
    set the flag; instead record a note in `answers.md` that no DR-405
    filing is expected this year under the F.S. 196.183 continuing-filer
    waiver (re-ask next year for every county — value and appraiser
    requests can change independently per county).

## Florida: residents, and owners of a home there

**For Florida residents additionally ask** (EXCEPTION — the homestead
question below is NOT residents-only: ask it of ANY taxpayer who owns
Florida residential property, per the non-resident elicitation question
above and its F.S. 196.031 dependent-residence
note; the county/surtax and sales-tax questions here remain FL-residents
questions because the Schedule A sales-tax election follows the taxpayer's
own state of residence)**:**
- "Which Florida county do you live in?" → record the county in
  `answers.md` (ZIP codes can span multiple counties — confirm the county
  explicitly with the taxpayer, don't infer it from the ZIP). Feeds the
  county discretionary sales surtax rate fetch in the State section below.
  - **Follow-up:** "Did you live in more than one Florida county this year,
    or did your county's discretionary surtax rate change mid-year?" If yes,
    a single county's rate is wrong for the whole year — per the IRS
    Optional Sales Tax Tables / Schedule A locality worksheet, compute a
    TIME-WEIGHTED local rate instead: `local_rate = Σ(rate_i × days_i) / 365`
    (366 in a leap year), summed over each county/rate period `i` the
    taxpayer lived under during the tax year. Show the arithmetic (each
    period's rate, days, and the weighted sum) in `answers.md` so it's
    auditable, and pass the RESULT as `COUNTY_SURTAX_RATE` — never a single
    county's rate when more than one applied. A same-county, same-rate,
    full-year taxpayer just uses that county's rate directly (no weighting
    needed).
- "Did you buy **or lease** a motor vehicle, buy a boat or aircraft, buy a
  MOBILE or PREFABRICATED home, or buy building MATERIALS to build a home
  (or for a substantial addition / major renovation) this year?" → the IRS
  Optional Sales Tax Tables method (Schedule A
  instructions) allows adding ACTUAL sales tax paid on top of the table
  amount ONLY for these specific purchase classes — motor vehicles
  (**including sales tax paid on a LEASED motor vehicle** — the Schedule A
  instructions include leased vehicles explicitly; a lessee pays FL sales
  tax on each lease payment, so a purchase-only question would miss it and
  understate line 5a; Codex round-24 P2), boats, aircraft, and the home
  class, at the general sales tax rate. **The home class qualifies ONLY
  when GENERAL SALES TAX was actually charged** (Codex round-25 P2): a
  mobile/prefabricated home purchase, or building materials for building
  a home / a substantial addition / a major renovation. A CONVENTIONAL
  existing-home purchase carries documentary stamp tax, NOT sales tax —
  documentary stamps, intangible tax, and other closing taxes NEVER
  qualify, and recording them as big-ticket sales tax would overstate
  line 5a. Record actual sales tax paid on a qualifying
  purchase or vehicle lease in `answers.md` (feeds the Schedule A line 5a
  sales-tax election in /tax-compute). Do **NOT** record ordinary
  purchases here (furniture, jewelry, electronics, appliances, clothing,
  etc.) — those are already inside the table amount, and adding them on
  top would double-count.
- "Did you newly establish a Florida homestead this year — and if so, on
  what date?" **Also ask this of a NON-FL-resident taxpayer who owns
  Florida residential property** (Codex round-25 P2): F.S. 196.031 extends
  the homestead exemption to property maintained as the permanent
  residence of someone legally or naturally DEPENDENT upon the owner — a
  GA-resident owner whose FL home is their dependent parent's or child's
  permanent residence can hold an eligible FL homestead, so this screening
  (and the flags it sets) must not be skipped just because
  `address.state` isn't FL; the calendar emits the DR-501 reminder from
  the asserted flags alone. **Ask for the specific date, don't stop at
  "this year"**
  (Codex round-10 P2): F.S. 196.011 eligibility is determined by ownership
  AND occupancy as of January 1, so a taxpayer who first owned/occupied on
  January 1 of *this* tax year already satisfies THIS year's eligibility
  test — routing them into the forward-looking next-year flag below would
  skip the deadline that's actually due now. Branch on the date:
  - Established EXACTLY on January 1 of this tax year: this is a
    CURRENT-year eligibility case, not a forward-looking one. **Ask a
    follow-up before setting any flag** (Codex round-11 P2): "Have you
    already filed the initial DR-501 for this homestead?" If NOT yet
    filed, set `flags.fl_homestead_unfiled` (the same flag used for a
    prior-year establishment that's still unfiled; a January 1-this-year
    establisher is unfiled for the same current exemption year), which
    sets the CURRENT-year March 1 reminder. If ALREADY filed, do NOT set
    `fl_homestead_unfiled` — no filing remains due, and setting it anyway
    would show a phantom current-year deadline (with a description that
    incorrectly implies the homestead was established before this year).
    Do NOT set `fl_new_homestead` for this date either way.
  - Established on any OTHER date during this tax year (after January 1):
    **ask the same already-filed follow-up before setting the flag**
    (Codex round-16 P2, verified: Fla. Admin. Code Ann. R. 12D-7.001 —
    "Property appraisers are permitted, at their option, to grant
    homestead exemptions upon proper application throughout the year for
    the succeeding year" — pre-filing the initial DR-501 for the UPCOMING
    exemption year is legally authorized county-appraiser practice, not
    hypothetical): "Have you already filed the initial DR-501 for next
    year's exemption?" If NOT yet filed, set `flags.fl_new_homestead`
    (homestead eligibility is determined as of January 1, so a homestead
    newly established after January 1 is first eligible next year — this
    sets a DR-501 reminder due March 1 of *next* year; clear the flag
    after the first year — renewals are automatic in most counties). If
    ALREADY filed (pre-filed), do NOT set `fl_new_homestead` — the filing
    is done and a reminder would be phantom (note: pre-filing is "at
    [the property appraiser's] option" per the rule above, so a "no" answer
    may also mean the taxpayer's county doesn't offer it — the reminder
    stays the safe default in that case).
- "Do you already own and occupy a Florida homestead as of January 1 THIS
  year, but have NOT yet filed the initial DR-501?" → `flags.
  fl_homestead_unfiled` (covers BOTH a homestead established late in a
  PRIOR year that was never claimed, AND a homestead established EXACTLY
  on January 1 of this tax year per the branch above — both share the same
  CURRENT-year March 1 reminder; distinct from `fl_new_homestead`'s
  forward-looking next-year event, which only covers a homestead
  established AFTER January 1 during this year; clear the flag once filed
  — renewals are automatic in most counties).

**Go back to `interview.md`** and on with its next question.
