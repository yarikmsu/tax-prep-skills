# Answers — Tax Year {{TAX_YEAR}}

Persistent answers extracted from documents. Future sessions should read this file first
to avoid re-parsing or re-asking resolved questions.

Last updated: {{DATE}}

---

## Taxpayer Identity

- **Primary:** {{PRIMARY_NAME}}
- **Spouse:** {{SPOUSE_NAME}} (if MFJ)
- **Address:** {{ADDRESS}}
- **Filing status:** {{FILING_STATUS}}
- **State:** {{STATE}}

---

## Tax Year & Period

- **Tax year:** {{TAX_YEAR}} (January 1 -- December 31, {{TAX_YEAR}})
- **Filing jurisdictions:** {{JURISDICTIONS}}

---

## Institutions & Accounts

### Confirm each tip source's year/revision, cash-tip field, current occupation/TTOC eligibility and allocation, including sole/mixed 000 codes. Reconcile amounts already in income, Form4137 overlaps, recipient eligibility and any SE net-income cap; record the eligible engine input separately from source gross and allowed deduction.

*Asked by tax-compute income-and-agi.md; required when tips are reported at intake or present in the Schedule1-A workpaper.*

- **[tips_source_review]**

### Confirm each overtime source's year/revision, FLSA eligibility and premium field. TY2026 TT/NEC1d/MISC14 already contain the premium: do not divide again or add it to income. Resolve 1099 worker classification and recipient eligibility; overtime does not require a tipped-occupation code.

*Asked by tax-compute income-and-agi.md; required when overtime is reported at intake or present in the Schedule1-A workpaper.*

- **[overtime_source_review]**

### Confirm W-2G year/revision, winnings and withholding ownership, identical wagers and casual versus business income contributions. Reconcile all forms and books, Form5754/corrected forms and any separately reviewed income worksheet; never net casual losses.

*Asked by tax-compute income-and-agi.md; required when W-2G sources are present.*

- **[w2g_sources]**

### Reconfirm remaining Schedule1 income EXCLUDING separately mapped casual W-2G, MISC and UI/family income, including zero. Retain reviewed Schedule C NET income and other actual winning income absent from mapped contributions; never reuse an old aggregate.

*Asked by tax-compute income-and-agi.md; required when W-2G sources are present.*

- **[w2g_remaining_income]**

### Confirm remaining Form1040 line25c withholding EXCLUDING W-2Gs and all W-2/1099 line25a/b amounts, including zero. Use actual Form8959 line24, not net over-withholding credit, and other qualifying K-1/withholding forms for the covered year.

*Asked by tax-compute payments.md; required when W-2G sources or an adopted line25c workpaper are present.*

- **[line25c_remaining_withholding]**

### Confirm the MISC year/revision, box3 business/other split, substitute payments, withholding, business receipts and direct-sales checkbox. Resolve unknown or Schedule F payments rather than defaulting them to Schedule C.

*Asked by tax-compute income-and-agi.md; required when a 1099-MISC is present.*

- **[misc_income_sources]**

### For each 1099-Q: what was the money spent on (college, school before college, a student loan, a move to another plan), and who received it: the student, the student's school or the account owner? For each student: does this return claim the student, what were the year's expenses by kind, the scholarships and the refunds, and has the student claimed the American Opportunity Credit in four earlier years?

*Asked by tax-compute tax-and-credits.md; required when a 1099-Q is in the intake ledger.*

- **[qtp_use_and_recipient]**

### Confirm residential rental scope, every property/book and overlapping information return, ownership/active-participation history, separate federal/CA basis, depreciation method and suspended-loss origins. Confirm basis/at-risk and other loss limits, MAGI components and remaining Schedule1 income excluding rentals, including zero; unresolved facts block computation.

*Asked by tax-compute rental-income.md; required when rental income, a plan or prior rental balances are present.*

- **[rental_sources_and_scope]**

### After rebuilding rentals, refresh QBI, NIIT, federal/CA AMT and every affected income-dependent worksheet. Record the reviewed input digest in rental_return.related_forms_review; gross rent is not the signed allowed Form8960 rental contribution.

*Asked by tax-compute rental-income.md; required when a computed rental workpaper is present.*

- **[rental_related_forms_review]**

### Confirm signed remaining Schedule1 income EXCLUDING tracked nonbusiness MISC, mapped casual W-2G and UI/family benefits, including a deliberate zero. Include business NET income and losses, taxable refunds and other sources. Never reuse an old aggregate.

*Asked by tax-compute income-and-agi.md; required when a 1099-MISC is present.*

- **[schedule1_remaining_income]**

### Confirm the 1099-G year/revision, unemployment versus governmental family/medical programs, actual gross receipts, same-year UI repayments and eligible UI contribution reductions. Identify CA EDD PFL separately; unknown or medical benefits need resolution.

*Asked by tax-compute income-and-agi.md; required when governmental UI or family benefits are reported.*

- **[government_benefit_sources]**

### What is the signed Schedule1 income EXCLUDING these unemployment and family benefits, including a deliberate zero? Reconcile refunds, business/K-1 income, losses and other sources; an old aggregate may already contain benefits.

*Asked by tax-compute income-and-agi.md; required when governmental UI or family benefits are reported.*

- **[schedule1_nonbenefit_income]**

### Confirm the 540NR resident/source inventory, actual allocation rows and separate worldwide/CA deduction, AMT, ISO basis and credit worksheets. Record the current allocation digest in state_filings.CA.worksheet_review; use tax is a separate CDTFA obligation.

*Asked by tax-compute state-return-ca-part-year.md; required when a California Form540NR plan is declared.*

- **[ca_part_year_allocation]**

### Confirm the investment-source split for California: direct US-obligation interest, municipal interest by issuer, fund ordinary/exempt dividends, US RIC status and annual asset-test evidence and income percentages. Record an explicit none when absent; an unknown source or qualification is not zero.

*Asked by tax-compute state-return.md; required when this run selects a CA return.*

- **[ca_investment_sources]**

### From the federal state-refund tax-benefit worksheet, what refund amount was included in federal income, including a worked zero? Confirm that amount before its CA subtraction.

*Asked by tax-compute state-return.md; required when a CA return has a state refund or worked taxable-refund field.*

- **[ca_state_refund_worksheet]**

### What CA estimates, extension payments, K-1 allocations and prior applied overpayment are credited to this tax year? Confirm their dates, account ownership and claimable shares from source records, including an explicit none; identify the opening applied credit separately from new payments. Review the credited-year payment count and total before setting ca_verified; record matching-row questions and their source-confirmed resolutions in answers.md.

*Asked by tax-compute state-return.md; required when this run selects a CA return.*

- **[ca_state_payments]**

### Which FTB5805 method applies? Confirm regular-method eligibility, PartII tax components, prior-return facts and withholding/payment dates; otherwise provide a confirmed special-method worksheet or explicitly elect eligible FTB billing. Confirm the early-return exception separately.

*Asked by tax-compute state-return.md; required when this run selects a CA return.*

- **[ca_penalty_method]**

### How much of California line97 should be applied to next year's estimates? This is a binding election; confirm the amount, including a deliberate zero.

*Asked by tax-compute state-return.md; required when this run selects a CA return.*

- **[ca_overpayment_election]**

### What qualified opening CA AMT credit is reconciled to the prior return, including a worked zero? Confirm ca_credits.amt_opening_confirmed. The engine computes FTB3510 allowable credit and the remaining carryforward.

*Asked by tax-compute state-return.md; required when a CA return has a prior-year AMT credit flag or carryforward.*

- **[ca_amt_credit_worksheet]**

### Confirm CA PTET direct individual ownership, election/payment eligibility, spouse allocation, reported K-1 credit sources and origin-year carryovers. Record ca_credits.ptet_eligibility_confirmed and ptet_owner_type.

*Asked by tax-setup interview.md / tax-compute state-return.md; required when a CA return has owner PTET credits or carryovers.*

- **[ca_ptet_owner_credits]**

### Is the document set complete — is every W-2, 1099 and statement for the year in documents/?

*Asked by tax-parse Step 2.5; required when always, before parsing.*

- **[document_set_complete]**

### Is any document a CORRECTED form (W-2c, corrected 1099), and if so which figure does it supersede?

*Asked by tax-parse Step 2.5; required when always, before parsing.*

- **[corrected_documents]**

### From the prior return's Capital Loss Carryover Worksheet (lines 8 and 13): how much of the carryforward is SHORT-term and how much LONG-term?

*Asked by tax-compute income-and-agi.md; required when the legacy combined prior_year.capital_loss_carryforward is non-zero and both split fields are zero.*

- **[capital_loss_carryforward_split]**

### State and local estimated payments made in good faith DURING this tax year, any prior-year overpayment credited to them included, and any prior-year state or local balance paid during it, without its penalties or interest. Filing separately, only your own share. (Schedule A line 5a — neither is on a W-2.)

*Asked by tax-compute taxable-income.md; required when always — a resident of a state with no income tax can still pay a former or another state's tax, and no profile field records last year's state; the two figures are inputs to compute_schedule_a and appear on no document.*

- **[state_local_taxes_paid_outside_withholding]**

### Cash and non-cash charitable gifts for the year, with the documentation you hold for each (a written acknowledgment is required for every gift of $250 or more).

*Asked by tax-compute income-and-agi.md; required when always — cash gifts feed the §170(p) non-itemizer deduction, so a STANDARD-deduction filer in a state with no income tax is asked too; unasked, that deduction is silently zero and the tax overstated.*

- **[charitable_gifts]**

### Resolve each charitable carryover's vintage, category, jurisdiction, eligibility and balance from prior worksheets; document the manual resolution.

*Asked by tax-compute taxable-income.md; required when an opening charitable ledger is unresolved or a closing total lacks vintages.*

- **[charitable_carryovers]**

### Does your spouse itemize ON EACH RETURN they file — federal, and California or New York if either applies? The elections are INDEPENDENT (a spouse can take the federal standard deduction and itemize for CA), so record the state answer separately where it differs and pass each one to its own function. It binds this return BOTH ways: §63(c)(6) zeroes the standard deduction of both spouses once either itemizes, so a yes forces itemizing whatever the total, and a no bars it even when it is worth more. A no is an ANSWER, not an absence — the engine refuses to guess it. If the answer is no, also record whether the spouse files their own SEPARATE return or is considered unmarried and files as head of household: the coupling does not bind the second, and the two answers differ by the whole margin.

*Asked by tax-compute taxable-income.md; required when the filing status is married filing separately.*

- **[mfs_spouse_itemizes]**

### Is this the COMPLETE list of foreign financial accounts you held at ANY point during the year, including accounts closed mid-year and ones you only have signature authority over?

*Asked by tax-fbar Step 1.5; required when the profile reports foreign accounts or signature authority over one; an omitted account is an unfiled FBAR.*

- **[foreign_account_completeness]**

### These disposals have no acquisition on record and were given $0 basis, which OVERSTATES the gain. Supply the missing acquisition, or accept over-reporting on those rows.

*Asked by tax-parse-crypto Step 4; required when result.json crypto_summary.needs_basis is non-empty.*

**This is an ACKNOWLEDGEMENT, and it is re-asked every run.** It accepts a known wrong-direction risk on THIS year's figures, so a recorded one never satisfies it again — the run clears it with `--acknowledge`.

- **[crypto_disposals_without_basis]**

*Raised by the run itself rather than predictable from the inputs, so it is not listed above and `--check-required` names it separately:* `software_filing_status_mismatch`.
