# tax-setup Step 2 — the taxpayer interview

The question groups for `### 2. Interview the Taxpayer`. Read this when you
reach Step 2. The step's framing and the **non-interactive rule** (read answers
from `answers.md`, hard-stop on a missing REQUIRED answer, never guess) are in
`../SKILL.md` and bind everything below.

Every capability-gate flag in `agents/lib/capabilities.py` must be asked here —
a rule keyed on a flag nothing sets is dead code, and a test enforces it.

## Contents

- Group 1 — Filing basics
- Group 1.5 — Life events THIS tax year (H1)
- Group 2 — Address & state
- Questions for New York, North Carolina, Washington and Florida only — **not in this file.** `interview-states.md`.
- Groups 3 to 9 — **not in this file.** They go on in `interview-income.md`.
- Group 10 — Estimated taxes — in `../SKILL.md`, after Step 9.5.

---

**Group 1 — Filing basics:**
- Filing status: Single, Married Filing Jointly (MFJ), Married Filing Separately (MFS), Head of Household (HoH), Qualifying Surviving Spouse (QSS).
  Write it in `filing_status` as `Single`, `MFJ`, `MFS`, `HoH` or `QSS`, spelled exactly so.
- Primary taxpayer: full legal name, SSN (last 4 for display), date of birth, occupation
- If MFJ/MFS: Spouse name, SSN (last 4), DOB, occupation
- Write each date of birth as `YYYY-MM-DD` in `primary.dob` / `spouse.dob`. It decides the
  catch-up limits, and `/tax-compute` stops when the age-65 answer differs from it.
  For a person who died, record `date_of_death` in the same place and format.
- **If HoH selected — run the qualifying tests (H2) and record each answer in
  `answers.md` as the substantiation trail** (HoH is among the most-audited
  statuses; the IRS asks exactly these):
  1. **Qualifying person** (Pub 501 Table 4) — one of:
     - a qualifying CHILD who lived with you MORE than half the year (a
       MARRIED child counts only if you can claim them as a dependent —
       generally not if they file a joint return, unless filed solely to
       claim a refund);
     - a dependent PARENT (a parent need NOT live with you if you paid more
       than half the cost of keeping up the parent's main home for the
       whole year);
     - another QUALIFYING RELATIVE you can claim as a dependent who is
       related to you under the §152(d)(2)(A)-(G) list (grandparent,
       sibling, grandchild, aunt/uncle, in-law, step-parent — NOT the
       unrelated member-of-household catch-all) AND lived with you more
       than half the year.
     Name the person and their relationship.
  2. **Cost of keeping up the home:** did you pay MORE than half — rent or
     mortgage interest + property taxes, utilities, repairs, home insurance,
     and food eaten in the home (NOT clothing, education, medical, or the
     rental value of a home you own)?
  3. **If still legally married:** the "considered unmarried" test (§7703(b))
     — you file separately from your spouse, you paid >1/2 the cost of the
     home, the home was the main home of YOUR CHILD whom you can claim as a
     dependent (or could, but for a Form 8332 release to the noncustodial
     parent — HoH still stands), and your spouse did NOT live in the home
     during the LAST 6 months of the year. **Temporary absences do not
     count as not-living-there:** a spouse away for illness, education,
     business, vacation, or MILITARY DEPLOYMENT is considered to live in
     the home — a deployed spouse does NOT make you "considered unmarried".
     ALTERNATIVE: a spouse who was a NONRESIDENT ALIEN at any time in the
     year (no §6013(g) election) also makes you unmarried for HoH.
  If ANY test fails, HoH is not allowed — re-ask filing status (usually
  Single, or MFS if married). Append to `answers.md`:
  ```markdown
  ## HoH qualifying tests — TY{year}
  - Qualifying person: {name}, {relationship}, {months lived with taxpayer}
  - Paid >1/2 cost of keeping up home: {yes + basis}
  - Considered-unmarried (if married): {N/A | spouse absent since {month}}
  ```

**Group 1.5 — Life events THIS tax year (H1):**
Most yes answers set a profile flag the `/tax-compute` capability gate (C1)
turns into a limitations-manifest line — ask ALL of these; a life event the
interview never captures is invisible to every downstream check.
- Did you get married this year? → sets `married_this_year` (Dec-31 rule:
  married at year-end → MFJ or MFS — or HoH ONLY via the considered-unmarried
  or nonresident-alien-spouse tests in Group 1; if MFS in a
  community-property state (incl. CA), Form 8958 income splitting applies
  and is NOT modeled)
- Did you divorce or legally separate this year? → sets `divorced_this_year`
  (unmarried at Dec 31 → Single or HoH only; ask who claims each dependent —
  Form 8332 release — and check any QDRO distributions)
- A child born or adopted this year? → add to Group 3 dependents (a child
  born ANY day of the year counts for the full year)
- ANY adoption expenses this year — including an adoption still IN
  PROGRESS, a failed domestic adoption, prior-year expenses first
  claimable this year (domestic expenses are claimed the year AFTER
  payment until final), or an adoption-credit carryforward? → sets
  `has_adoption_expenses` (Form 8839 credit — manual worksheet). Ask this
  even when no child was adopted THIS year.
- Did you SELL your primary home? → sets `sold_primary_home` (§121
  $250K/$500K-MFJ exclusion with the 2-of-5-year ownership AND use tests;
  the exclusion is once-every-2-years (§121(b)(3) — ask about other home
  sales in the prior 2 years); the $500K joint amount additionally needs
  BOTH spouses to meet the use test, either to meet ownership, and neither
  to have used the exclusion in the prior 2 years; **ask whether a Form
  1099-S was received** — if yes, the sale must be reported even when
  fully excluded)
- Did you sell real property for which depreciation was allowed or allowable,
  including rental property or a home used for business, receive an
  installment payment on such a sale, or receive a Schedule K-1 or Form 2439
  reporting unrecaptured section 1250 or 28% rate gain? Set
  `sold_depreciated_real_property` to
  true or false — the capability gate refuses it unanswered — and collect the
  depreciation and sale records for Schedule D Tax Worksheet review.
- Did you sell, at a gain and after more than one year, coins, bullion, art,
  antiques, shares of a fund that holds physical gold or silver, or another
  collectible that no Form 1099-B marks as a collectible (box 3)? Or do you claim
  the section 1202 exclusion for small-business stock? Answer no for a sale
  within one year, which is taxed at ordinary rates, and for a loss, unless
  another sale is marked as a collectible. Set `has_unmarked_collectibles_or_qsbs_sale` to true or
  false; the capability gate refuses it unanswered. A yes is NOT computed and
  belongs in tax software: the sale would get the 15% or 20% rate instead of up
  to 28%.
- Did you receive an inheritance? → sets `received_inheritance` (bequests
  themselves are not income, but capture date-of-death FMV basis
  documentation now; EXCEPTION — income in respect of a decedent (§691):
  inherited traditional IRA/401(k) distributions and the decedent's unpaid
  wages ARE taxable and get NO §1014 step-up; inherited IRAs carry
  SECURE-Act 10-year distribution rules)
- Do you pay or receive alimony/spousal support under ANY decree? Branch
  by instrument date:
  - PRE-2019 decree → sets `has_pre2019_alimony` (federally taxable to
    recipient / deductible by payer. CAUTION: a pre-2019 decree MODIFIED
    after 2018 loses grandfathering ONLY if the modification expressly
    applies the TCJA repeal — read the modification, not just the decree
    date)
  - POST-2018 decree → sets `has_post2018_alimony` (federally NEITHER
    income nor deduction; other states' conformity varies)
  - California, for BOTH branches → every agreement signed before 2026 stays
    taxed to the recipient and deductible by the payer, unless it was modified
    in 2026 or later with words that apply the state's new law (SB 711): then
    California neither taxes nor deducts it. Whenever the federal return
    differs, in either direction, a Schedule CA adjustment is due, not
    auto-computed. Signed in 2026 or later → as federal. Record the date of
    the agreement and of each modification, and which law its words apply.
    Source: https://www.ftb.ca.gov/file/personal/income-types/alimony.html
- Did your spouse pass away this year (or in the prior two years)? Year of
  death → MFJ with the deceased spouse is available ONLY if you did NOT
  remarry by Dec 31 (if you remarried, you file MFJ/MFS with the NEW
  spouse and the deceased spouse's final return is MFS); the TWO FOLLOWING
  years → QSS **only if the tests pass**: a dependent CHILD lived with you ALL year, you paid >1/2
  the cost of the home, you were entitled to file MFJ in the death year,
  and you have not remarried. Record the QSS test answers in `answers.md`
  like the HoH block. Also capture basis step-up on inherited assets
  (FULL step-up on community property incl. CA) → consider
  `received_inheritance`.
- Moved states? asked in Group 2 (`moved_states_this_year`), and moved to or
  from another country (`moved_abroad_this_year`).

**Group 2 — Address & state:**
- Street address, city, state, ZIP
- State of residence (for state return). **Washington or North Carolina:** ask the questions of that state in `interview-states.md` now.
- Did you move states during THIS tax year? → sets `moved_states_this_year`
  (part-year returns are NOT modeled — the `/tax-compute` capability gate will
  block; tell the user now, not at compute time)
- Did you move to or from ANOTHER COUNTRY during THIS tax year? → sets
  `moved_abroad_this_year`. Ask it separately: someone who emigrated in June
  truthfully answers "no" to the states question, and without this one gets a
  full-year resident return taxing the months they lived abroad. It blocks at
  the same gate, for the same reason; tell the user now. Living abroad all
  year is `lives_abroad` (Group 4), not this.
- Were you (or your spouse) a bona fide resident of Puerto Rico, American
  Samoa, Guam, the Northern Mariana Islands or the US Virgin Islands at any
  point this year? → sets `bona_fide_territory_resident`. A territory is not a
  foreign country, so `lives_abroad` does not cover it, and the excluded
  territory income changes modified AGI. It blocks at the gate (and so does a
  territory address or `residency.domicile_state`); tell the user now.
- If NY appears anywhere — the address, `residency.domicile_state`, or either count above — ask the New York City and Yonkers
  questions in `interview-states.md`. **Not "if state is NY"**: a Florida address with a Manhattan apartment counts too.
  **If NY appears nowhere**, that has answered them: set `nyc_resident`, `yonkers_resident` and `yonkers_nonresident_earnings` to
  `false`. They ship `null`, and a null one blocks the gate as unanswered.
- Before finalizing state scope, ask whether California residence changed.
  A reviewed TY2025 part-year plan uses `state_filings.CA`, Form540NR, actual
  residence dates and income-source allocations, identical joint periods and
  a complete resident/source-state obligation inventory. Follow tax-compute's
  `references/state-return-ca-part-year.md` for every required fact. Confirm
  separate deduction/AMT/ISO basis and credit worksheets, separate CDTFA use
  tax, and keep true move/source flags. Validate `ca_540nr_plan` through the
  launcher before selecting CA law. Do not infer CA filing from an address.
- Before finalizing state scope, ask whether NY residence changed during the
  year or nonresident NY-source income exists. For TY2025 IT203, record the
  complete `state_filings.NY` plan: actual continuous NY/NYC residence dates,
  resident and source state inventories, every other state's return obligation,
  same-period confirmation for joint spouses, convenience-of-employer and
  special-accrual worksheet review, no Yonkers tax and no special condition A6.
  The required plan fields are detailed in tax-compute's
  `references/state-return-ny-nonresident.md`; call `ny_it203_plan` through the
  launcher to validate them before selecting NY law. Ask City/Yonkers questions
  even when the mailing address is elsewhere. Keep move/source flags true when
  they apply. A supported filing plan, never a false flag, clears covered gates.
- **Ask EVERY taxpayer, whatever their address:** "What state do you consider
  your permanent home — the one you intend to return to?" → sets
  `residency.domicile_state`. There is exactly ONE, and it need not be the
  mailing address. Then, for any OTHER state they spent real time in this year,
  ask BOTH counts and record them in `residency.days_present_by_state` and
  `residency.abode_months_by_state`, keyed by 2-letter state code:
  - "About how many days were you physically in <state> this year?"
  - "How many months did you keep a home there that was available to you
    year-round — owned or rented, yours to use, not a hotel?"

  **Ask for the NUMBERS, never "were you there a lot?"** A statutory test has a
  line in it and no honest boolean answer near that line; the numbers are what
  the taxpayer can actually answer, they go in `answers.md`, and the engine
  applies the threshold so nobody has to do it in their head.
- **Then state the test — it is NEW YORK's, and only New York's** → sets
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
- If they work remotely for an employer whose office is in another state → sets
  `residency.telecommutes_for_out_of_state_employer`. This changes the
  NONRESIDENT allocation, not the residency test. **Wages are sourced where the
  work is physically performed**; only Connecticut, Delaware, Nebraska, New York
  and Pennsylvania (plus New Jersey's reciprocal version) apply a
  convenience-of-the-employer rule, and New York's needs the employee's PRIMARY
  OFFICE to be in New York before a home day counts as a New York work day.
  Feed that into the source-income question below only when the employer's state
  is one of those; treating every out-of-state employer as source income would
  block the ordinary remote worker on correct data.
- Do you have ANY income SOURCED to a state other than your resident state
  (even if your resident state has no income tax)? **Ask broadly — do not
  stop at W-2/K-1/rental** (Codex round-15 P1): those three are EXAMPLES,
  not an exhaustive list. Also prompt specifically for (1) self-employment
  / Schedule C work actually PERFORMED in another state (a consultant who
  lives in FL but does client work on-site in another state sources that
  income there) and (2) the SALE of real property LOCATED in another state
  (a nonresident capital-gain filing trigger, separate from rental
  income). **Capture WHICH state the income is sourced to and gate the
  flag on that state (Codex round-16 P2)** — set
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
- **Ask EVERY taxpayer, regardless of resident state:** "Do you own tangible
  personal property (equipment, furniture, fixtures, etc.) used in any
  business OR rental activity, and where is that property physically
  LOCATED as of January 1?" — DR-405 tangible personal property tax follows
  property SITUS, not the taxpayer's residence, and covers property used in
  RENTAL activity (furnishings/appliances/equipment in a rental unit) just
  as much as a sole proprietorship's business equipment — narrowing the
  question to "sole proprietorship" would silently miss a landlord's rental
  furnishings. This is NOT a Florida-resident-only question — a Georgia
  resident with Florida business or rental equipment still owes DR-405 and
  would never be asked if this stood among the questions for Florida residents.
  Ask where the assets sit, not just whether they exist. Property located in
  a DIFFERENT state (not Florida) → do NOT set the flag; record that other
  state as a limitations note in `answers.md` (that state's own
  tangible-property tax, if any, is unmodeled — v1's calendar covers FL
  DR-405 only, out of scope for every other state).
  - **If the property is located in Florida,** ask the DR-405 questions in `interview-states.md`.

**For NON-Florida residents, first ask (Codex round-26 P2):** "Do you own
any residential real property located in Florida?" — nothing else in this
interview elicits non-business FL residential ownership from a
non-resident, so without this question the F.S. 196.031
dependent-residence homestead path below is UNREACHABLE (a GA resident
whose otherwise-unreported FL home is a dependent's permanent residence
would never be screened, both homestead flags would stay false, and the
DR-501 reminder would be suppressed). If YES, run the homestead question
of `interview-states.md` for them (the dependent-residence screening in its note); if NO,
skip it.

**A Florida resident** gets the Florida questions of `interview-states.md`: the county, the sales tax and the homestead.

**California Form 540 screening — CA filers only:**
Ask each question and record an explicit yes/no; an unknown is not no.
Confirm California's own filing status, including registered domestic
partnership and any exception to the federal filing status. Give it to step 5's
command with `--ca-status`; do not assume it matches. The checked
builder refuses differing statuses/pro-forma federal returns rather than
using a single federal AGI for a joint California return.
Re-use the existing senior answers `age_65_plus_primary` / `age_65_plus_spouse`;
do not ask age again. Re-use `has_1099g_state_refund` for state refunds and
work the federal tax-benefit worksheet before subtracting the taxable part.

- Is either filer eligible for the California blind exemption? → `ca_has_blind_exemption`.
  Re-use the blindness answers in `ca_exemptions.primary_blind` and
  `spouse_blind`; do not ask again. Ask whether another taxpayer **can** claim
  either filer, even if they will not, and record `primary_can_be_claimed` /
  `spouse_can_be_claimed` in `ca_exemptions`. Explicit booleans are required;
  the builder combines them with the existing senior flags and dependent list.
  When the primary filer can be claimed and is not filing jointly, also ask
  whether they are under 19, or a full-time student under 24, at year end →
  `ca_exemptions.primary_schedule_p_child`. A yes stops the checked build:
  Schedule P line 22 limits that child's AMT exemption, and the builder does
  not compute the limit.
- Did you receive a Form 1099-G state or local tax refund? → the existing `has_1099g_state_refund` flag; do not ask it again if already answered.
- Any US-obligation interest or fund dividends with an underlying US-obligation portion, even when the fund ultimately does not qualify for the CA exemption? → `ca_has_us_obligation_income`.
- Any non-California municipal interest or exempt-interest dividends taxable by California? → `ca_has_nonca_muni_interest`.
  These two investment screens now feed the checked Schedule CA builder.
  Include US-obligation fund income even when the fund ultimately fails the
  asset test. Obtain the annual fund supplements: each quarter's qualifying
  asset fraction or an explicit annual provider certification, confirmed US
  regulated-investment-company status, and the separate
  US/CA-exempt income percentages. Missing qualification must be resolved, not
  treated as zero. Capture issuer jurisdictions for direct municipal interest;
  the broker's address is not the bond issuer. The parse skill's California
  investment reference defines the per-record fields and federal total rules.
- Any other Schedule CA Part I difference: section 1202, federal/CA basis or depreciation, CA K-1 amounts, moving expenses, IRA basis, California lottery winnings not reported on a W-2G (a W-2G's are derived), educator expenses, day care money from a job above California's limit (FTB 3506 instructions), or the foreign earned income exclusion add-back? Ask about each category, recording the applicable lines → `ca_has_other_schedule_ca_adjustments`. Record their acknowledged worksheets separately as `other_additions`/`other_subtractions` and confirm them, including a worked zero. HSA add-backs retain their existing components; federally taxable Social Security, the confirmed federally taxable state refund, net UI and eligible governmental PFL are derived subtractions. UI/PFL alone does not set this flag; re-answer an older true flag if these benefits alone set it. Do not include them again in other_subtractions.
- Any Schedule P Box A preferences/adjustments after applying the filing year's trade/business gross-receipts carve-out, or Box B investment-interest expense/installment-sale income? Any mortgage interest on debt not used to buy or improve the home? → `ca_has_noniso_amt_items`. Read the covered-year booklet's carve-out; do not block an exempt business item merely because it appears in Box A. ISO income keeps its existing `has_iso_exercise` question. Standard/itemized-deduction AMT adjustments are return figures, not another yes/no question.
- A lump-sum distribution requiring Schedule G-1 or an accumulation distribution requiring FTB 5870A? → `ca_has_special_distribution_tax`.
- California early-distribution or other additional taxes, including FTB 3805P? → `ca_has_other_taxes`.
- For each CA entity in `flags.k1_states`, did it elect PTET and report a credit? Also ask about unused FTB 3804-CR carryovers even without a current CA K-1/election → `ca_has_ptet_credit` if either applies. The credit is not a payment. Collect K-1 credit statements and vintage carryovers. Confirm direct individual ownership, election/payment eligibility and spouse allocation in `ca_credits`; a disregarded SMLLC needs a separate tax-difference worksheet. Record **[ca_ptet_owner_credits]**. A current-year credit also needs the entity's federally deducted PTE tax added back on Schedule CA (`other_additions`, with `ca_has_other_schedule_ca_adjustments` yes); the builder refuses the credit without it.
- A CA AMT credit from an earlier return, including one prepared elsewhere? → `ca_has_amt_credit`. A nonzero `prior_year.ca_amt_credit_carryforward` sets the situation at the gate even if this answer is false. Reconcile the qualified opening balance (FTB3510 line32), including the exclusion refigure for an external return, and set `ca_credits.amt_opening_confirmed`. Record **[ca_amt_credit_worksheet]**. The engine computes the allowable credit and remainder; never enter a parallel allowable amount.
- Any other unused California credit carryover? → `ca_has_other_credit_carryover`.
- Any CA estimated or extension payment, prior overpayment applied to this year, or estate/trust/S corporation K-1 allocation claimable on this return? → `ca_has_nonw2_payments`. W-2/1099/W-2G and Forms 592-B/593 withholding have supported parse routes and do not trigger this flag; ask for those statements separately. Re-answer an older true flag if withholding alone set it.
  Reconcile positive payments with confirmations/MyFTB and record the claimable
  shares in `estimated_payments.state`: one stable opaque `payment_id`, uppercase
  `state`, credited `tax_year`, ISO `date` (or explicit null if unknown), `kind`
  (`estimate`, `extension`, `k1_estimate`), finite nonnegative `amount`, and
  `person` (`primary`, `spouse`, `joint` account). A payment made in the next
  calendar year can still credit this tax year. Keep other-year/state records
  distinct; never infer jurisdiction from the mailing address. Store opening
  CA applied credit only in `prior_year.ca_estimated_payments_applied`, not in
  this list. Confirm allocations when filing status/account ownership changed,
  including FTB notification or the required joint-return explanation. Before
  asking for reconciliation, run
  `sh agents/lib/run.sh -m agents.lib.return_builder --review-ca-payments`.
  Present its CA payment count and total for the credited tax year, showing
  new payments and the opening applied credit separately; exclude other
  states/years. Record the figures under **[ca_state_payments]** in `answers.md`.
  For every `matching_record_groups` entry (zero-based list positions), record
  a question in `answers.md` about whether those rows are distinct payments,
  and the source-confirmed resolution. Matching state, credited year, kind,
  person, date and amount is a prompt, not a refusal or permission to delete
  either row: two identical payments can both be real. Set
  `estimated_payments.ca_verified: true` only after reviewing the claimable
  amount and destination of each source. An explicit no must agree with zero
  CA records and zero opening credit. Document **[ca_state_payments]**.
- Which estimated-tax penalty method applies? Record **[ca_penalty_method]**
  and `ca_5805`: confirm regular-method eligibility or a named external
  FTB5805/5805F worksheet; eligible FTB billing is an explicit election.
  The regular method stops unless all of these are answered, a worked zero included:
  `method`, `regular_method_confirmed`, `current_tax_components_confirmed`,
  `section_453a_interest`, `accumulation_distribution_tax`, `withholding_method`
  (`deemed` or `actual`), and the lists `actual_withholding` and `balance_payments`.
  Ask about annualized income, farming/fishing, waivers, disaster/special
  deadlines, fiscal years and estate/trust methods before confirming regular.
  For regular pricing collect the preceding CA return's year, filing status (Single, MFJ,
  MFS, HoH or QSS; the mid-year reports use these facts only when it has not changed), filed/full-year
  facts, reviewed PartII tax base, CA AGI and withholding. They go into `ca_5805.prior_return`: read the figures
  back to the person from that return, and set `confirmed` to true. Without `confirmed` the December plan and the
  penalty leave them out. A couple that files together now and filed two returns last year adds the tax, CA AGI and
  withholding of both and records MFJ: one person's figures make the penalty too low. Confirm the current
  line34 split between lump-sum and accumulation-distribution taxes and line63's
  actual IRC453A interest. `withholding_method` is `deemed` for nearly everybody with a paycheck: California counts
  withheld tax as paid in its installments, unless the person shows other dates
  (https://www.ftb.ca.gov/forms/2025/2025-5805-instructions.html, Part I question 3). Then choose `actual`, and reconcile every actual
  covered-year withholding date to lines71+73 and set
  `actual_withholding_confirmed` only after reviewing that date evidence. Preserve payment dates; separately
  confirm any return-balance payments' CA destination, credited year, ownership
  and claimable share, without adding those payments to line72 or duplicating
  estimate IDs. Ask whether an early return was filed AND the entire balance
  paid by the fetched effective deadline; verify both facts before claiming
  its fourth-installment exception. See the compute reference and maintained CA
  contract for exact profile fields. Unnecessary prior facts may stay unanswered
  when known facts independently prove zero; never guess a larger penalty.
- Will any California overpayment be applied to next year? → `ca_applies_overpayment_forward`.
  Record the amount in `california_540.line_98`, including a deliberate zero,
  and document **[ca_overpayment_election]**. The amount cannot exceed line97;
  explain the binding election before filing. The builder checks the answer
  against the amount and rollover carries it separately from the federal credit.
  The former payment/forward capability blocks are retired; remove obsolete
  acknowledgements for them after migrating and confirming these inputs.
- Any California use tax due on untaxed purchases? Work the covered-year use-tax instructions to determine the answer → `ca_owes_use_tax`.
- Any health-coverage penalty after working FTB 3853's coverage and exemption rules? → `ca_has_coverage_penalty`.
- Rent paid for a California residence? → `ca_paid_rent`. The tax-law file has no figures for this credit. Work the Nonrefundable
  Renter's Credit Qualification Record in `https://www.ftb.ca.gov/forms/{year}/{year}-540-booklet.html` (a Form 540NR filer:
  `{year}-540nr-booklet.html`), and write the answers, the income limit, the amount and the link in `answers.md`.
- Any other California special credit claimed from its own worksheet? → `ca_claims_special_credits`; carryovers, PTET and the AMT credit have separate blocking questions above.

For `may_qualify_for_eic`, also screen California's CalEITC, Young Child Tax
Credit and Foster Youth Tax Credit using the filing year's FTB 3514. A federal
no does not answer the California question: California accepts ITIN filers,
CalEITC need not involve a child, and the young-child credit can allow zero
earned income. Check the year's foster-youth age/eligibility rules separately.
Set the existing flag true on a yes or maybe; never copy the federal credit.
`has_dependent_care` also requires a separate FTB 3506 worksheet; only the
federal credit is computed by the engine, and the tax-law file has no figures
for the state's. Read `https://www.ftb.ca.gov/forms/{year}/{year}-3506-instructions.html`
and write in `answers.md`: the most expenses that count, the whole tables of
lines 7 and 9, the income limit and the link. `/tax-compute` picks the decimals
when the federal AGI is known. With day care money from a job (W-2 box 10), write
down California's limit for that exclusion too. If it is lower than the federal one and
the money is above it, answer `ca_has_other_schedule_ca_adjustments` yes, and tell
the person why: the return then stops until they acknowledge that this amount is
worked by hand.

**The interview goes on with Group 3 in `interview-income.md`,** and ends with Group 10 in `../SKILL.md`.
