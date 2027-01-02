# tax-setup Step 2 — the taxpayer interview, second part

Groups 3 to 9. Read this when Groups 1 to 2 in `interview.md` are answered. The
same rules bind it: read answers from `answers.md` in a non-interactive run,
hard-stop on a missing REQUIRED answer, never guess.

## Contents

- Group 3 — Dependents
- Group 4 — Tax situations (yes/no flags)
- Group 5 — Foreign currencies (if applicable)
- Group 6 — Income estimates
- Group 7 — Retirement & savings detail
- Group 8 — Deductions & credits probe
- Group 9 — Prior year carryforwards
- Group 10 — Estimated taxes — in `../SKILL.md`, **not in this file.** It runs
  after Step 9.5, because `/tax-rollover` pre-fills the
  prior-year overpayment it asks about. See the end of this file.

---

**Group 3 — Dependents:**
- Number of dependents (0 = save `dependents: []`, which tells `/tax-rollover` that
  nobody is one this year, skip the rest, and set `has_dependent_unearned_income` to
  `false` — no dependent, no Form 8615)
- For each: name, SSN (last 4), DOB, relationship, months lived with taxpayer
- Under 17 at end of tax year, with a Social Security number valid for work, and
  meets the other rules of Schedule 8812? From 2025 the filer (one of a joint
  return) needs such a number too. All yes: `ctc_eligible: true`. Any no
  (an ITIN, for example): `false`. The final check of line 19 relies on it.
  A `false` for a child under 17 needs the person's reason in `ctc_ineligible_reason`: `no_ssn`, `taxpayer_no_ssn` (the filer, or both on a joint return),
  `not_qualifying_child`, `not_citizen_or_resident` or `other_parent_claims`. Never guess it.
- Does any dependent have investment/unearned income over the kiddie-tax
  threshold (INDEXED — take it from the covered year's Form 8615 instructions;
  do not state a figure to the taxpayer)? → sets `has_dependent_unearned_income` (Form 8615 is
  NOT modeled — capability gate)
- **Trump accounts (OBBBA §530A "MAGA"/newborn savings accounts) are NOT
  modeled** (out of persona): the $1,000 seed for children born 2025-2028 and
  the contribution/withdrawal mechanics are not computed — if a dependent has
  one, flag it for manual handling rather than silently omitting it.

**Group 4 — Tax situations (yes/no flags):**
- Do you have foreign bank/investment accounts? → triggers FBAR/8938 workflow (`has_foreign_accounts`)
- Do you have SIGNATURE AUTHORITY over (but no financial interest in) any foreign account — an employer's, a parent's, a nonprofit's? → FBAR Part IV even with no financial interest (`signature_authority_foreign_accounts`)
- Do you hold any NON-US-DOMICILED mutual funds or ETFs in ANY brokerage
  account — foreign OR US (e.g. a UK OEIC/unit trust, an Irish/Luxembourg UCITS
  ETF, a Canadian mutual fund)? → sets `has_foreign_mutual_funds`. **Ask this
  independently of the foreign-account questions:** PFIC status follows the
  FUND's domicile, NOT where it's held, so a foreign-domiciled fund bought
  through a US broker is still a PFIC and must set the flag even when the
  taxpayer has no foreign accounts. These are almost
  always PFICs (§1291-1298); **Form 8621 may be required per fund** — the
  obligation is EVENT-DRIVEN (an excess distribution, a sale, a QEF/MTM
  election, or the §1298(f) annual reporting, which has de-minimis exceptions),
  so determine per fund rather than assuming every fund needs a form. When a
  trigger applies the default §1291 regime is punitive (excess-distribution
  spreading + interest charge) and is NOT modeled here, so this lands on the
  limitations manifest and is flagged in `/tax-review`. US-domiciled funds
  (even ones holding foreign stocks) are NOT PFICs — this is about the FUND's
  domicile, not what it invests in.
  - **If yes — did any of those foreign-domiciled funds/ETFs pay a
    DISTRIBUTION or get SOLD this year?** → sets `has_pfic_taxable_event`. This
    is the load-bearing follow-up: a PFIC with a taxable event owes §1291 tax
    (excess-distribution spreading + top-rate-per-year + a compounding interest
    charge) that is PUNITIVE. `/tax-compute` **DOES compute it** (compute_pfic_1291)
    once you acknowledge the block and supply the facts — but it stays a hard
    stop by default (easy to under-state), and a fund with a QEF/MTM election, or
    one that became a PFIC AFTER acquisition, stays blocked (not modeled). Routing
    a PFIC distribution/gain through the normal qualified-dividend / LTCG path
    would UNDERSTATE tax. Buy-and-hold with no distribution/sale does NOT set
    this — that stays the reporting-only `has_foreign_mutual_funds` note. To
    enable the computation, populate `foreign_holdings_detail.holdings` per fund
    with the §1291 inputs: `fund_id` (a STABLE, UNIQUE per-fund identifier —
    ISIN/CUSIP or a slug — so the tie-out can match each taxable fund to its
    computed result), `acquisition_date`, the event date(s) — `distribution_date`
    AND `disposition_date` (a distribution and a sale in the same year are separate
    §1291 events with different allocation endpoints, so carry BOTH when both
    occur), `pfic_election`, `preceding_holding_years` (REQUIRED for a non-first-year
    distribution — without it the excess-distribution result is INCOMPLETE),
    `distributions_by_year` (the FULL zero-inclusive base-period history — a $0
    entry for every year with no distribution, summed per fund per year),
    `disposition_gain_usd` for a sale — the **SIGNED** proceeds-minus-basis for EVERY
    sale, INCLUDING a negative loss (only a POSITIVE gain is routed through §1291; a
    loss still goes on Schedule D, but the signed amount MUST be recorded so the
    tie-out can tell a real loss from an omitted/unknown amount — a `disposed` sale
    with no finite value is treated as an unverifiable event and BLOCKS the return),
    and `position_fully_closed` (true iff the sale closed the whole position — a
    PARTIAL sale is false so /tax-rollover keeps the remaining shares + history next
    year).
    Absent/short facts → the computation returns `complete=False` and the return
    stays blocked. A fund with a QEF/MTM
    election is hand-prepared (Form 8621 Part I/II/III), not §1291-computed — record
    it (so the event is on file) but expect no computed §1291 result for it.
- Do you hold any foreign securities at a NON-US broker/custodian, or
  directly-registered foreign securities (not in a US brokerage account)? →
  sets `has_foreign_financial_account` (Form 8938 §6038D specified-foreign-
  asset reporting over the threshold; complements FBAR — assets in a US
  brokerage are generally excluded). Record the custody in
  `foreign_holdings_detail`.
- Is any holding under OFAC SANCTIONS — frozen/blocked so you cannot sell it or
  receive distributions (e.g. certain Russian securities post-2022)? → sets
  `has_sanctioned_blocked_asset` (blocked-income + §165(g) worthlessness are
  hand-analyzed — do NOT claim a loss on a merely-frozen asset; and the treaty/
  §901(j) FTC status of the sanctioning country is verified per year).
- Did you HOLD or dispose of any FOREIGN-CURRENCY BOND (non-USD debt) directly
  (not a fund)? → sets `has_foreign_bond` and records it in
  `foreign_holdings_detail.holdings` with kind `bond`, the currency, the
  foreign-currency cost/proceeds, and the acquisition/disposition spot rates, each as DOLLARS FOR ONE UNIT of the
  currency (the other way round from `exchange_rates`). A
  bond is DEBT, NOT a PFIC. Ask about HOLDING (not just selling): coupon
  interest translates to Schedule B and, if bought at a discount, §1272 OID
  accrues into income EVERY year even with no sale (MANUAL — omitting it
  understates income). On a disposition, `/tax-compute` also splits the §988
  ordinary FX gain/loss from the capital market gain/loss via
  `compute_section_988`.
- Did you, or on a joint return your spouse, LIVE abroad (tax home outside the
  US) during the year? → sets `lives_abroad`, true when either did. Only the
  foreign tax credit path is computed, so a yes lands on the limitations
  manifest. For foreign assets ask
  whether the filer also satisfies the Form 8938 tax-home and bona fide
  residence or physical presence requirements under the covered year's
  instructions. On a joint return ask it of either spouse, also when only the
  spouse lives abroad: one who qualifies is enough (Treas. Reg.
  §1.6038D-2(a)(4)). Record the separate boolean `flags.form_8938_abroad_test`
  whenever `lives_abroad` is true. A foreign address alone cannot establish eligibility.
- Does anyone on the return claim the foreign earned income or housing exclusion
  (Form 2555)? Ask it of every filer: a move home early in the year can still
  leave a claim. Set `claims_foreign_earned_income_exclusion` to true or false;
  the capability gate refuses it unanswered. A yes is NOT computed and belongs in
  tax software: line 16 would leave out the higher rates on the other income.
- Did you receive unemployment compensation or governmental paid family or
  medical leave, including electronic Forms 1099-G? Record an explicit answer
  in `has_1099g_benefits`; obtain the statements even if no paper form arrived.
  Separate UI, CA EDD PFL, other governmental family programs and medical or
  private benefits. Medical/unknown amounts need their own resolved source
  treatment; do not label them as family leave. Confirm applicable same-year
  UI repayments and UI contribution reductions, including zero; employee PFL
  contributions do not reduce family benefits under the TY2025+ rule.
- Did you receive a Form 1099-MISC, including prizes, awards, substitute
  payments or a direct-sales notice? → `has_1099_misc`. Review the source year
  and payment's nature; box 3 is generally Schedule1 other income, with a
  separately confirmed business route. Box 4 is withholding; box 7 is a checkbox
  about products sold TO you. Ask for actual resale receipts and expenses,
  never infer sales from the checkbox. Resolve Schedule F, legal exclusions
  and other uncomputed payments separately before preparing the return.
- Do you have self-employment income (1099-NEC, freelance, business)? → triggers Schedule C (`has_self_employment`)
  - **If yes (or you have K-1 pass-through business income):** Is that income
    from an ACTIVE qualified trade or business you materially participate in —
    NOT a passive/portfolio investment (e.g. a rental, a limited-partner
    interest you don't run, or REIT dividends)? → sets `qbi_active_trade`. This
    is load-bearing for TY2026+: §70105 grants an active qualified business a
    MINIMUM QBI deduction once QBI is at or above an income threshold — both
    figures INDEXED and both fetched into `federal.qbi_minimum`, which is why
    neither is written here — even when 20% of QBI is smaller. It defaults
    False (no floor → no over-claim), so leaving it unset silently forgoes an
    otherwise-applicable floor and OVERSTATES tax for a small active business.
    Ask explicitly whenever `has_self_employment` or `has_k1_income` is set.
  - **If yes:** Are you a minister, member of a religious order or Christian
    Science practitioner whose IRS-approved Form 4361 exempts your earnings from
    ministerial services from self-employment tax? → `has_form_4361_exemption`.
    Only those earnings are exempt; every other business still owes it.
- Do you have rental real estate, including a no-rent year with continuing
  activity, or suspended losses? → `has_rental_income`. Review the
  [residential contract](../../../../docs/contributing/rental-income.md) before
  selecting `rental_return.method: residential_rental_v1`: TY2025 direct U.S.
  long-term residential buildings/structural improvements, no personal use,
  services/self-rental, other passive activities, dispositions/grouping/credits,
  RE-professional treatment, equipment/ADS/bonus/section179 or method corrections.
  Ask every `RENTAL_SCOPE_FACTS` question; do not default confirmations. Other
  cases retain `rental_income`, including NY/NC conformity pending support.
  Collect complete per-property cash books AND overlapping MISC box1 forms,
  addresses/type/rental days, ownership minimum and management history,
  land-excluded federal/CA asset bases/service dates/established methods,
  conversion FMV, independent prior allowed/allowable depreciation and losses
  split by active/nonactive origin. Ask MFS whether spouses lived apart all
  year. Reconcile basis/at-risk/other loss limits and source-state obligations.
  Confirm Form8582 MAGI adjustment/exclusion components and remaining Schedule1
  income excluding rentals; record **[rental_sources_and_scope]**. After the
  first build, refresh QBI, NIIT, federal/CA AMT and all income-dependent forms,
  bind the reviewed input digest and record **[rental_related_forms_review]**.
- **The template ships many flags as `false`. That is not an answer:** ask each question here, and list what the person did not
  answer as open in `answers.md`.
- Do you have an HSA (Health Savings Account)? → sets `has_hsa`. **If yes**, for the Form 8889
  return-side excess check (`hsa_detail`): what was your HDHP coverage
  (`self_only`/`family`), and for **how many months** were you an HSA-eligible
  individual (HDHP on the 1st of the month, no disqualifying coverage)? If the
  cover changed in the year, how many of these months had family cover
  (`family_months`)? Were you
  eligible on **December 1** (the §223(b)(8) last-month rule → full annual limit,
  but a testing period applies)? If married and BOTH spouses have HSAs with
  family coverage, what share of the family limit is yours? (A partial-year
  filer who contributed the full annual limit has an EXCESS + a 6% excise — the
  months matter.)
- Were you active in a 401(k) or another retirement plan of an employer or of your own business this year (Form W-2 box 13)? Was your spouse? An old account that got no money does not count. (a teacher or a public employee usually has one)
- Did you put money into an IRA, traditional or Roth, for this year? → sets `has_ira_contributions`
- Did money come out of a 401(k), IRA or pension, or move between two of them (Form 1099-R)? → sets `has_1099r`
- Did you sell stock, a fund, a bond or another investment, or did a fund pay you a capital gain? → sets `has_capital_gains`
- Did you pay foreign tax, also through a fund (1099-DIV box 7)? → sets `has_foreign_tax_paid`
- Did you receive a state tax refund for the prior year (Form 1099-G)? → may be taxable if you itemized
- Did you employ anyone in your household (nanny, caregiver)? → sets
  `has_household_employees` (Schedule H is NOT modeled — capability gate)

**Group 5 — Foreign currencies (if applicable):**
- Which foreign currencies? (for exchange rate lookup)

**Group 6 — Income estimates:**
- Approximate total W-2 income? (for threshold screening: AMT, NIIT, Medicare surtax)
- Any gig/freelance income (1099-NEC)? Crypto transactions (buy/sell/exchange)?
  - **If crypto: did you specifically identify any units sold, exchanged, spent
    or transferred at any broker or wallet, including standing instructions,
    HIFO or LIFO, in any history used to establish this return's inventory?**
    Include prior-year lot choices and identifications recorded in your own
    books under applicable relief. Also ask whether any broker offered only one
    lot-selection method: under Reg. 1.1012-1(j)(3)(ii) that method is the
    taxpayer's standing order, so a broker offering only HIFO is a yes. Notice
    2025-7's own-records relief covers only broker-held units disposed of in
    2025, and an identification made after the sale is not adequate.
    → sets `has_crypto_specific_identification`
    true or false. With no crypto, leave it `null`. Confirm FIFO explicitly;
    customer-provided acquisition dates (Form 1099-DA box 8) can support FIFO
    and do not answer this question. A yes requires external lot-selection
    and Form 8949 preparation because the importer supports FIFO only.
  - **If crypto: was any digital asset sold, exchanged or spent this year because an option was
    exercised, or from a lot an option's exercise bought in any year**, an
    option the taxpayer held or wrote? A covered call that was assigned, so
    the coins were "called away", is a yes. → sets
    `has_digital_asset_option_exercise` true or false. With no crypto, leave it
    `null`: `/tax-parse-crypto` sets `has_crypto` later, and the capability gate
    then blocks until the question is answered, as it must. The premium
    moves that sale's amount realized or that lot's basis, which the
    crypto import does not price, and a Form 1099-DA's box 3a cannot clear
    a sale: "Gross proceeds" can show on ordinary sales and on an option's
    sale whose premium the broker did not net.
- Stock compensation: RSU vesting, ISO exercises, ESPP purchases?
  - **If ISOs were EXERCISED (and any shares held past year-end)** → sets
    `has_iso_exercise`; otherwise set it `false`. This is load-bearing: it triggers the federal AMT
    computation (Form 6251 — the bargain element is the most common AMT
    trigger and can add tens of thousands of tax) and the Form 8801 credit
    carryforward. California has its own AMT (Schedule P):
    `/tax-compute` works it out from the same spread. Tell a CA exerciser to
    compare that part with their software. An option that is a **California
    qualified stock option** can have another spread for California: ask. If Form 3921
    is among the documents, /tax-parse extracts the spread per exercise —
    only ask for the figure (FMV − strike per share × shares held) when no
    3921 will be provided.
    (RSU/ESPP alone do NOT set this flag — they are ordinary W-2 wage
    events.)
  - **If RSUs VESTED this year, NQSOs were exercised, OR you SOLD any
    RSU/NQSO employer shares this year (even shares that vested/were exercised
    in a PRIOR year)** → sets `has_rsu_vesting`. **If ESPP shares were
    PURCHASED or SOLD this year (any purchase year)** → sets `has_espp`. The
    SALE trigger is load-bearing: the double-tax happens at SALE, so a taxpayer
    liquidating long-held employer stock with no current-year vesting still
    needs the basis correction — keying only on current-year vesting would
    leave the primary scenario unprotected. These are load-bearing for basis
    correction: brokers report the 1099-B cost basis for employer stock
    EXCLUDING the compensation already in W-2 box 1 (for RSUs, typically $0
    basis), so an unadjusted sale DOUBLE-TAXES the W-2 income — routinely a
    four-to-five-figure overstatement.
    When either flag is set AND any 1099-B is present, the broker's
    *supplemental information* statement (the "adjusted cost basis" pages) —
    or the equity-plan vest confirmations / Form 3922 (ESPP) / Form 3921 (ISO)
    — becomes a REQUIRED intake document; `/tax-parse` will prompt for it and
    `/tax-compute` applies the Form 8949 code-B basis adjustment only from that
    documentation (never inferred).
- K-1 income from partnerships or S-corporations? If yes, ask **which states the entities are based in** (sets `flags.k1_states`, e.g. `["CA", "NY"]`). PTET is an entity-level state tax — the partnership / S-corp files in its operating state, not the partner's resident state — so a TX-resident partner in a CA partnership needs `k1_states: ["CA"]` to get the right PTET reminders in `tax_calendar_{year}.ics`.
- Gambling income, including winnings without a W-2G? → `has_gambling_income`.
  Did you receive any W-2G (including a corrected or zero form)? → `has_w2g`.
  Record both answers explicitly. Reconcile actual winnings and losses with
  forms and annual books, distinguish casual gambling from a trade/business,
  and resolve shared winners using Form5754/payer-issued allocations before
  claiming winnings or withholding. Loss/expense limits remain manual; do not
  net annual casual losses against the separately reported winnings.
- **OBBBA Schedule 1-A deductions (TY2025-2028 only — BELOW-AGI, line 13b).**
  Ask the unreported/allocated-tips question below in EVERY year:
  `has_unreported_or_allocated_tips` is a required gate question, and Form
  4137 is not a Schedule 1-A item.
  - Any **qualified tip income** in a customarily-tipped occupation? → sets
    `has_qualified_tips` (§224). Review the
    [covered-year sources and occupation codes](../../tax-parse/references/tips-overtime.md).
    TY2026 uses W-2 box12 TP / 14b TTOC, NEC1b / 1c, MISC13a / 13b and
    1099-K 1c / 1d.
    TY2025 uses the designated W-2 box14 amount or separate statement,
    otherwise box7 (with full tip records when the wage-base cap truncates it).
    Do not carry that fallback into TY2026 by default. Record the source and
    occupation allocation, including unknown, sole000 or mixed codes. The SSN test
    is RECIPIENT-specific: the spouse who RECEIVED the tips must have a valid
    SSN (an ITIN on the OTHER, non-recipient spouse does NOT disqualify the
    return); MFS doesn't qualify — married must file jointly. **Unreported or
    employer-ALLOCATED tips (W-2 box 8)?** → sets
    `has_unreported_or_allocated_tips` (Form 4137 — adds them to wages on 1040
    line 1c and computes SS/Medicare tax on Schedule 2 line 5; NOT modeled by
    the engine, so it lands in the limitations manifest). They ARE §224
    qualified tips (Schedule 1-A Part II has a Form 4137 line), so once the
    paired Form 4137 income + FICA are hand-entered they CAN feed
    `qualified_tips` (set `has_qualified_tips` too) — exclude them only while
    that paired treatment is unhandled; don't permanently drop the deduction.
    The toolkit has no field for line 1c, so finish this return in tax software.
  - Any **overtime pay**? → sets `has_qualified_overtime`. Capture the **FLSA
    premium portion ONLY** (the "half" of time-and-a-half). TY2026 W-2 box12
    TT / NEC1d / MISC14 already report that premium; do not divide it again.
    TY2025 needs a reviewed box14/employer statement or records (§225).
    Confirm FLSA and recipient-specific valid-SSN/joint-filing eligibility;
    a TTOC is not needed for overtime. Resolve a missing/inconsistent field
    and 1099 worker classification. The 1099 subamounts are already in gross
    income, and W-2 TA is neither tips nor overtime. Record the applicable
    `tips_source_review` / `overtime_source_review` intake answers for `/tax-compute`.
  - **Car-loan interest** on a vehicle bought after 2024-12-31? → sets
    `has_car_loan_interest` (§70203). Only qualifies if: NEW vehicle (original
    use), first-lien loan originated after 2024-12-31, US final assembly,
    a qualified passenger vehicle with **GVWR under 14,000 lbs** (car/SUV/van/
    pickup/motorcycle — NOT a heavier commercial vehicle), personal use, the
    VIN is reported on the return, and the filer is NOT married-filing-
    separately (§70203 is unavailable to MFS). Ask for the VIN and the GVWR;
    route an unknown/over-14,000-lb vehicle to manual verification (don't set
    the flag).
- **Legally blind** (either spouse) by year end? Ask every filer, in every
  state → `ca_exemptions.primary_blind` and, for a married couple,
  `spouse_blind`: an explicit yes or no for each. Blindness adds to the
  FEDERAL standard deduction (§63(f)), so the answer is not only for California.
- **Age 65 or older** (either spouse) by year end? → sets
  `age_65_plus_primary` / `age_65_plus_spouse`. Drives BOTH the §63(f)
  additional standard deduction AND the separate OBBBA §70103 enhanced senior
  deduction (Schedule 1-A line 13b — they STACK). The spouse's §70103 senior
  deduction counts only on MFJ; the §63(f) additional standard deduction,
  however, may ALSO count the spouse's age/blindness box on an MFS return when
  the spouse had NO income, isn't filing a return, and can't be claimed as a
  dependent by another taxpayer (2025 Form 1040 line 12d). **Valid-SSN split:**
  the §70103 senior deduction (unlike §63(f)) requires the 65+ person to have a
  valid SSN. The `age_65_plus_*` flags drive §63(f), so KEEP them set for a 65+
  ITIN person — but do NOT pass that person's age boolean into
  `compute_schedule_1a` (screen §70103 SSN eligibility separately), or Schedule
  1-A over-claims the senior deduction for a non-SSN filer.
  **Final (decedent) returns:** a taxpayer/spouse who was born before the
  cutoff but DIED before actually reaching age 65 does NOT qualify (per the
  Schedule 1-A instructions) — do NOT set the flag in that case even though
  the birth year would otherwise suggest 65+. Record `date_of_death`, or the
  capability gate stops on the difference.

**Group 7 — Retirement & savings detail:**
- IRA type: Traditional, Roth, or both? Any Roth conversion this year? → sets `has_roth_conversion`
- For **each individual**, collect prior Form 8606 basis into `prior_year.ira_basis_by_taxpayer` (`primary` / `spouse`), current nondeductible contributions, following-year contribution subset, complete Dec 31 traditional/SEP/SIMPLE accounts and outstanding IRA-to-IRA rollovers. Confirm the 1099-R recipient and each account owner; never pool spouses' balances. Resolve any legacy joint scalar by confirming `ira_basis_owner` and migrate it; `ira_basis_unresolved` blocks until reviewed. Confirm regular worksheet scope and record answers in `answers.md`; inherited/Roth-distribution/special worksheets remain manual. Follow [individual IRA basis](../../../../docs/contributing/individual-ira-basis.md).
- Backdoor Roth? → sets `has_backdoor_roth` (If yes: check pro-rata trap — any pre-tax Traditional IRA balance at year-end?)
- 401(k): Traditional/Roth split? Total deferral amount?
- Age by December 31, for each spouse. Set `age_50_plus_*`, `age_55_plus_*` and `age_60_63_*` (`primary` / `spouse`) from the
  date of birth; ask only where there is none. What they are for:
- Age 50-59 or 64+? (catch-up eligibility for 401k/IRA — amounts from `tax_law JSON` `retirement_401k.catch_up_50_plus` and `ira_limits.catch_up_50_plus`)
- Age 60-63? (SECURE 2.0 super catch-up for 401k — amount from `tax_law JSON` `retirement_401k.catch_up_60_63`, which **supersedes** the standard catch-up if both apply)
- **Fetch the SECURE 2.0 §603 high-earner threshold** → `tax_law JSON` `retirement_401k.secure_2_0_high_earner_threshold`: the indexed prior-year plan-determined FICA-wage threshold under IRC §414(v)(7)(A). Required whenever the dashboard evaluates the TY2026+ Roth catch-up rule; there is no annual default. Confirm the source names the contribution year and the relevant prior-year wages.
- Age 55+? (HSA catch-up: amount from `tax_law JSON` `hsa_limits.catch_up_55_plus`)
- Are RMDs (required minimum distributions) currently required from primary or spouse's traditional IRA / 401(k) accounts? (sets `subject_to_rmd_primary` / `subject_to_rmd_spouse` — drives Dec 31 RMD reminders in `tax_calendar_{year}.ics`). RMD start age is birth-year-cohort-dependent under SECURE 2.0 — generally age 73 for those born 1951–1959, age 75 for those born 1960 or later; inherited IRAs trigger RMDs at any age. If unsure, confirm with the taxpayer's preparer.
- Mega backdoor Roth: Does employer plan allow after-tax contributions + in-service conversion?

**Group 8 — Deductions & credits probe:**
- Student loan interest paid? Educator expenses (if teacher)?
- College tuition/education expenses? (AOTC / Lifetime Learning Credit) → sets `has_education_expenses`.
  Form 8863 IS computed by `/tax-compute` (D5) — collect per student NOW:
  **whether the student is claimed as a dependent on THIS return** (only the
  taxpayer, spouse, or a CLAIMED dependent's expenses count — §25A(f)(1);
  a dependent student claims nothing on their own return, and a
  non-claimed relative's tuition earns $0), 1098-T box 1 payments and box 5
  scholarships (expenses are netted per Pub 970), and the AOTC eligibility
  facts (degree program, at least half-time, first 4 years, AOTC claimed
  fewer than 4 prior years, no felony drug conviction, TIN by the due
  date). MFS gets neither credit; QSS phases out on the SINGLE $80K-$90K
  MAGI range.
- Child/dependent care expenses? (Form 2441) → sets `has_dependent_care`.
  **If yes**, collect `dependent_care_detail` for the §21 credit: how many
  QUALIFYING persons (under 13, or a spouse/dependent incapable of self-care who
  lived with you more than half the year)? How much did the work-related care cost
  in all, with what a day care FSA paid or paid back? Did BOTH spouses (if married) work, look for work, or attend school
  full-time (the §21(d) work-related rule — confirm)? Was any of it paid through
  an employer dependent-care FSA (W-2 box 10)? For a non-working spouse who was
  a full-time student or disabled, how many months, and what did they earn in
  those months and in the others? Do you have the care
  provider's name and TIN (required — due diligence)? If MFS, did you live apart
  from your spouse the last 6 months (the §21(e)(2) exception — otherwise MFS
  gets no credit)? The credit is now COMPUTED from these facts.
- **Earned income this year, and income possibly low enough for the Earned
  Income Credit?** → sets `may_qualify_for_eic`. **Set it TRUE on a MAYBE.**
  A false positive costs one manifest line; a false negative costs the whole
  credit, because NOTHING in this toolkit computes the EIC — Form 1040 line 27,
  IT-201 line 65 (Form IT-215), line 66 (Form IT-209, the noncustodial parent
  credit) and line 70 (the NYC EIC) are four inputs that default to 0, flow
  into the payments totals, and produce no source document for the tie-out to
  miss. Each has its OWN form; never copy one line's figure onto another. The
  flag is what puts the gap on `meta.limitations`. **Leaving it unanswered is
  not a no** — the tie-out says so — but answering it here is what makes the
  manifest line appear at all. **On a New York return, also answer YES for a
  noncustodial parent paying court-ordered child support** — Form IT-209 has
  its own eligibility test, not the federal one, so a federal NO does not
  rule it out. **On a California return, also screen FTB 3514's CalEITC,
  Young Child Tax Credit and Foster Youth Tax Credit:** ITIN filers can qualify,
  CalEITC does not require a child, and the young-child credit can allow zero
  earned income. Use each covered-year eligibility worksheet. Keep this flag
  TRUE if any jurisdiction's answer is yes or maybe; a later federal no must
  not overwrite a California or New York yes. Screen the federal credit on SHAPE, not on figures: earned income
  from work or self-employment; a qualifying child, or the taxpayer (on MFJ, at
  least one spouse) in the childless age band; SSNs valid for employment;
  filing status other than MFS unless the separated-spouse rules are met;
  investment income under the year's cap. **That list is a prompt, not the
  test** — §32 also requires US citizenship or resident-alien status all year,
  no Form 2555, and that the filer is not another taxpayer's qualifying child.
  The US-home test depends on the case: WITHOUT a qualifying child, the filer's
  own main home must be in the US for more than half the year; WITH one, it is
  the CHILD who must have lived with the filer in the US for more than half the
  year, and a child born or who died during the year still counts. None of this
  is a reason to answer NO — every omission from the prompt biases toward a
  YES, which is the direction this question wants. The amounts
  and the cap index annually and the age band is statutory but has moved — take
  all of them from the covered year's Form 1040 instructions (Pub 596) when the
  credit is actually worked, never from memory and never from here.
- Charitable giving? (approximate amount, cash vs property donations) → sets `has_charitable_giving`
- Energy-efficient home improvements? (heat pump, solar, insulation — 25C/25D) → sets `has_energy_credits`
- EV purchase or lease this year? (30D/25E) → sets `has_ev_purchase`
- Marketplace health insurance for you, your spouse, a dependent, or anyone
  you told the Marketplace would be in your tax family (a child you expected
  to claim included), or a plan someone else enrolled them in — or did you
  get any Form 1095-A? → require an explicit yes/no for `has_marketplace_insurance`
  even on a reused profile (confirm any prior default of false). **If yes, ask
  both, from every Form 1095-A** (get a copy from whoever enrolled a family
  member; skip one with its VOID box checked and use the corrected copy):
  - Does column C of lines 21-32 (the monthly advance payments of the credit)
    show an amount for any month, for anyone in your tax family or anyone you
    enrolled? → sets `has_advance_premium_credit`
  - Will you claim the premium tax credit on this return? → sets
    `claims_premium_tax_credit`. If unsure, answer yes.

  Record each true or false; with no coverage, leave both `null`. A yes to
  either means Form 8962 is required (Form 8962 instructions, "Who Must
  File"), and it is NOT computed: the `/tax-compute` capability gate blocks,
  and acknowledging it allows a draft only, so warn the user now. With
  coverage, an unanswered question holds the return the same way. Two noes
  need no Form 8962, and the return can be final. A filer someone else claims
  as a dependent answers both no: the person who claims them files the Form
  8962.

**Group 9 — Prior year carryforwards:**
- Capital loss carryforward from prior year? Ask for the SHORT-term and
  LONG-term amounts separately (the prior return's Capital Loss Carryover
  Worksheet, lines 8 and 13) → `prior_year.capital_loss_carryforward_short_term`
  and `prior_year.capital_loss_carryforward_long_term`. A figure the user only
  knows combined goes in the legacy `prior_year.capital_loss_carryforward`; do
  not split it by guess — `/tax-compute` stops for the split before Schedule D.
- Charitable carryovers? None: leave both ledgers `null`. Otherwise request prior worksheets with each origin year,
  contribution category, federal/CA jurisdiction, expiry and original/used/
  lapsed/remaining amounts. Store verified ledgers in
  `prior_year.charitable_carryforward_ledger` as described in
  `docs/contributing/charitable-carryovers.md`. An aggregate is not proof of
  vintage or eligibility. Missing worksheets require an explicit manual
  resolution recorded as `- **[charitable_carryovers]** the answer` in
  answers.md; until resolved, store `{"verified": false}` for the affected
  jurisdiction. Never substitute an empty ledger for an unresolved balance.
- QBI (qualified business income) loss carryforward?
- With REIT dividends (Form 1099-DIV box 5; many index funds pay them): did
  last year's Form 8995 line 17 (Form 8995-A line 40) carry a REIT/PTP loss? →
  `prior_year.reit_ptp_loss_carryforward`, 0 for none
- Unused foreign tax credit carryforward? Review the prior Schedule B and
  record each category and origin year in `prior_year.imported_ftc_baskets`.
  Keep the Form 1116 section when those balances are relevant to this return,
  including years with no new foreign tax paid.
- Net operating loss (NOL) carryforward?

---

## The interview does not end here

Group 9 is the last group in THIS file, not the last group in the interview.
Return to `../SKILL.md` and continue at **Step 9.5**, which auto-invokes
`/tax-rollover` when a prior-year archive exists, and then **Group 10 —
Estimated taxes**, which lives there rather than here on purpose: the rollover
pre-fills the prior-year overpayment Group 10 asks about, so asking it first
would have the taxpayer recall from memory a figure the next step supplies.

After saving the profile, run the filing coverage check in Step 3.1 of
`../SKILL.md` before proceeding to intake.
