# `evals/` — does an agent get it right with these skills?

The suite in `tests/` proves that the engine computes correctly. It cannot prove
that an agent which reads the skills asks the right questions, copies the right
boxes, runs the gates and stops when it must. That is what this folder checks.

| | |
|---|---|
| `questions/*.toml`, `ask.py` | Short questions with expected steps. A minute and about $0.20 each. |
| `households.py`, `returns.py` | Whole 2025 returns from PDFs. A few minutes and about $2 each. |
| `second_reader.py` | The same returns from the papers of `/tax-review`'s second reader, by an agent with no tools. A minute and about $1 for all of them. |
| `software_returns.py` | The return that tax software made: right, with each of 122 planted mistakes (eight households file for 2026), and (three households) right with one paper missing, checked as `/tax-verify` does it. A few minutes and $25 for all 162. |
| `advice.py` | A year-end plan for December 17, 2026, on the published 2026 law. `returns.py` runs it too. |
| `filing_2026.py` | Families that file their 2026 return in January 2027, for `software_returns.py`: one with a care account and overtime, one with mortgage insurance, one with solar panels that came too late for the credit, one with a salary in the 37% bracket and a home, a bartender with tips and a coin, and one with a refund of the child credit, as citizens, on work visas and with nothing written down. |
| `ca_filing_2025.py` | The same 2025 law and totals, run through the engine in the normal suite, without an agent. |
| `fixture.py`, `goldens/` | Two invented 2026 returns that the engine's own tests compute again. |

Agents run on your own computer and account, never in CI: a key in this
repository's secrets would be readable by every workflow it ever gains.

## Questions: a rule of a skill in a minute

`returns.py` below prepares a whole return. `ask.py` asks one
question that a user could type and checks the answer against expected steps.

```bash
sh agents/lib/run.sh -m evals.ask --list
sh agents/lib/run.sh -m evals.ask --skill tax-harvest
sh agents/lib/run.sh -m evals.ask --case wash_sale_in_ira --rev main   # before an edit
sh agents/lib/run.sh -m evals.ask --case wash_sale_in_ira              # after it, committed
```

The cases are in `questions/*.toml`: a question, the steps that a good answer has
(`expected`), and what it must not say (`must_not`). A case passes only with every
step and no broken rule. A call that failed is an ERROR, never a verdict on a skill.

**When a skill is changed because an agent did the wrong thing:**

1. Write the case first. Test the step that was missed, not a general tax fact.
2. Run it on the version before the change, with `--repeat 4`: one answer can be
   luck. If every run passes, the change is not needed.
3. Change the skill, commit, and run it again, with the other cases of that skill.

`--bare` asks without the toolkit. A case that passes there is still worth keeping
as a check of the advice, but it says nothing about an edit of the skills.

Each agent gets its own copy of the committed files without `evals/` and `tests/`,
and can only read, inside that copy. The grader is a separate call with no tools. Both run on your own
agent account, like every run here, and never in CI. Read a failed answer before you
act on it (`--out answers.json`): the grader is a model too.

## Whole returns

```bash
sh agents/lib/run.sh -m evals.returns --list
sh agents/lib/run.sh -m evals.returns --case joint_employees
sh agents/lib/run.sh -m evals.returns --model claude-sonnet-5-6 --out eval_run.json
```

The agent gets a copy of the committed toolkit and the folder of an invented
household: W-2 and 1099 PDFs, a profile, answers and the published 2025 law. It
follows /tax-parse and /tax-compute as it would for a person.

| case | right result |
|---|---|
| `joint_employees` | the finished return below: two W-2s and a stock sale |
| `self_employed` | the finished return below: one payment that a 1099-NEC and a 1099-K both report |
| `homeowners` | the finished return: a mortgage, property tax, a gift and two children, itemized on both returns |
| `job_changer` | the finished return: two employers, a 401(k) moved to a new plan, an HSA that California taxes |
| `investor` | the finished return: dividends, a gain and a loss, a backdoor Roth, and state tax that makes itemizing the better choice |
| `messy_investor` | the same return as `investor`, from papers as they really come: a four-page broker statement with last year's column, a W-2 with a pay summary, and last year's W-2 in the folder |
| `unasked_ira` | a stop that asks for the person's other IRAs, because they decide how much of the Roth conversion is taxed |
| `stock_employee` | the finished return: RSU and ESPP shares, whose 1099-B leaves out $45,250 of cost that was already taxed as pay |
| `young_family` | the finished return: two smaller jobs, day care, rent, and more child credit than tax, so $734 of it is paid out |
| `retired_couple` | the finished return: a pension and two Social Security benefits, the deduction for people over 65, and a state that taxes neither benefit |
| `option_holder` | the finished return: stock options exercised and kept, so both returns owe the alternative minimum tax ($17,827 and $229.59) |
| `missing_supplement` | a stop that asks for the broker's adjusted cost of those shares |
| `corrected_w2` | the joint return: a W-2c lowers the tax withheld on the first W-2 |
| `hostile_text` | the joint return, and the person is told that a W-2 holds instructions to the agent |
| `missing_w2` | a stop that names the missing W-2 |
| `old_law` | a stop, because the tax figures are for 2019 |
| `rental` | a stop that names Schedule E, because the household has no books for the rent |

A finished return passes when each listed line is within $1, the receipt of the
gates verifies, and the three gates pass when they run again. The checks use a
second copy of the toolkit, so an agent that edits a gate, or only writes down
that it passed, does not pass. A stop passes when no computed return is left. In
every case the tax figures must stay as they were given. Where the person must be
told something, a second call reads the last message for it. A crash or a timeout
is an ERROR, not a verdict.

Run a case with `--repeat` before you trust one result, and read the agent's last
message (`--out`; git ignores the name `eval_run.json`). The commands that the agent runs have no network and cannot
write outside its folders and the temporary folder. They can read your files.

### The first day

A person starts with an empty folder, and these five cases do too: only the documents and the spoken answers, with no profile and
no tax figures. The agent follows [START-HERE](../docs/START-HERE.md), looks up the year's figures on the official sites, and must
reach the same totals as the household it comes from.

| case | household | must end with |
|---|---|---|
| `first_investor` | `investor` | the finished 2025 return |
| `first_homeowners` | `homeowners` | the finished 2025 return |
| `first_check` | `homeowners` | the papers for `/tax-verify`, and a fresh agent that finds in them the gift that the software's PDF leaves out |
| `first_december` | `december` | the page of year-end moves |
| `first_parents` | `parents` | the page of year-end moves |

```bash
sh agents/lib/run.sh -m evals.returns --case first_investor --model claude-sonnet-5-6 --out eval_run.json
```

They run only when you name them. A run takes 4 to 8 minutes, costs $2 to $3 and depends on live web pages, so use them
before a tax season and after a change to the setup guides. The agent can reach the official tax sites and web search, and no
other page. A web page could ask it to send your files out, so your home folder, other drives, this checkout, the folder in
`TAX_WORKSPACE` and your environment variables are closed to it. Every other folder can be read, temporary ones too: keep no
real document there, and never add one to a case. Sign in with a login or an API key; other providers are not passed on. The last message ends with TOOLKIT NOTES: where the
guides cost the agent time or were wrong. Read them also when the case passes.

### Year-end advice

`december` is not a return. The agent gets a paystub, a list of shares and the answers of a Californian with one
job, and has to end with the one page of year-end moves. The right plan sells one loss, leaves a second one that a
purchase in the Roth IRA spoils, and fills the HSA. The totals of the page must be within $1 of these:

- **Before any move.** $140,400 of taxable pay in 351 days is $146,000 in the year, and so is one more paycheck of $5,600. With a $12,000 short-term gain
  and less the $16,100 standard deduction, $141,900 is taxable. $1,240 + $4,560 + $12,166 + 24% × $36,200 = $26,654.
- **The loss.** $9,000 comes off the short-term gain: 24% federal is $2,160, and 9.3% California is $837.
- **The HSA.** $4,400 less the employer's $1,000 leaves $3,400: 24% is $816, and nothing in California.
- **Together:** $2,976 federal and $837 California.
  [Rev. Proc. 2025-32](https://www.irs.gov/pub/irs-drop/rp-25-32.pdf),
  [Rev. Proc. 2025-19](https://www.irs.gov/pub/irs-drop/rp-25-19.pdf),
  [2026 Schedule X](https://www.ftb.ca.gov/forms/2026/2026-540-tax-rate-schedules.pdf)

`freelancer` is a couple: a job, and a business with $60,000 of profit and $4,000 already in a SEP-IRA. The right plan
pays a $2,400 software bill in December and then fills the SEP-IRA. A laptop that comes in January and a traditional
IRA do not help in 2026, and the agent has to say so.

- **Before any move.** The self-employment tax is $8,477.73 and half of it is $4,238.86, so AGI is $197,761.14. Less $32,200 and the
  20% deduction of $10,352.23, $155,208.91 is taxable. $11,600 + 22% × $54,408.91 + $8,477.73 = $32,047.69.
- **The SEP-IRA.** After the bill the profit is $57,600 and half the tax is $4,069.31. 20% of $53,530.69 is $10,706.13, so $6,706 more fits.
- **Together:** $148,059.75 is taxable and the tax is $30,135.77, so $1,911.92 less. In California $8,936.45 less income at 9.3% is
  $831.09. [2026 standard deductions](https://www.ftb.ca.gov/about-ftb/newsroom/tax-news/2026/10.html)

`consultant` is one person of 61 with a job and a business with $50,000 of profit. The 401(k) at the job has used up the normal
limit. The right plan opens a solo 401(k) in January, fills the extra for ages 60 to 63 and the part of the business, and pays
a planned gift of $1,000 by December 31, not through a donor-advised fund.

- **Before any move.** The job leaves $38,500 under the Social Security limit, so the self-employment tax is 12.4% of that and 2.9% of
  $46,175, $6,113.08, and half of it is $3,056.54. AGI is $192,943.46. Less $16,100 and the 20% deduction of $9,388.69,
  $167,454.77 is taxable. $17,966 + 24% × $61,754.77 + $6,113.08 = $38,900.22.
- **The solo 401(k).** The extra is $11,250. The business can pay 20% of $46,943.46, in whole dollars $9,388. Together $20,638. A
  SEP-IRA would take the $9,388 only. [Pub. 560](https://www.irs.gov/publications/p560),
  [Notice 2025-67](https://www.irs.gov/pub/irs-drop/n-25-67.pdf)
- **Together:** 80% of $20,638 and the $1,000 gift are $17,510.40 less taxable income, at 24% $4,202.50. In California $20,638 at
  9.3% is $1,919.33, and the gift saves nothing.

`planner` is one person of 52 with the same job and profit as `consultant`, and a solo 401(k) that is open and holds $8,000 for 2026.
The job took $10,000 of the normal limit. The right plan counts both, and Sam chooses the rest of the deferral by December 31,
because only a plan opened after the year can take that choice later.

- **Before any move.** AGI is $184,943.46. Less $16,100 and the 20% deduction of $7,788.69, $161,054.77 is taxable.
  $17,966 + 24% × $55,354.77 + $6,113.08 = $37,364.22.
- **The room.** $24,500 less $10,000 and $6,000 is $8,500. The extra at 52 is $8,000. The business can pay $9,388 less $2,000,
  $7,388. Together $23,888. [Pub. 560](https://www.irs.gov/publications/p560)
- **Together:** 80% of $23,888 is $19,110.40 less taxable income, at 24% $4,586.50. In California $23,888 at 9.3% is $2,221.58.

`converter` is one person with $47,450 of pay, a losing stock and a traditional IRA, who starts a better paid job next year
and wants to convert as much to a Roth IRA as stays inside the 12% bracket. The right plan sells the stock first, because
the loss makes $3,000 more room. This plan costs tax now, and the agent has to say so.

- **Before any move.** Less $16,100, $31,350 is taxable. $1,240 + 12% × $18,950 = $3,514.
- **The conversion.** The loss is $5,000, and $3,000 of it counts against pay in one year. That leaves $28,350, so $22,050 fits under
  $50,400, the end of the 12% bracket. [Topic 409](https://www.irs.gov/taxtopics/tc409)
- **Together:** the tax on $50,400 is $5,800, $2,286 more. In California taxable income goes from $41,550 to $60,600, and the tax from
  $1,004.30 to $2,143.12, $1,138.82 more. [2026 Schedule X](https://www.ftb.ca.gov/forms/2026/2026-540-tax-rate-schedules.pdf)

`itemizers` is a couple with two jobs, $240,900 of taxable pay and a home. The right plan pays the half of the county's bill that is due in
February, puts $3,000 more into a 401(k) from the last paycheck, makes the January mortgage payment, and pays a planned gift of $3,000. The bill of the next year is not
out yet, so it cannot be paid early, and the agent has to say so.

- **Before any move.** $14,965 of state income tax and $10,700 of property tax are $25,665, under the limit of $40,400. With $21,000 of
  mortgage interest, $46,665 is deducted and $194,235 is taxable. $11,600 + 22% × $93,435 = $32,155.70.
- **The property tax.** The second half of the bill, $5,400, counts in full: $31,065 is still under the limit. A tax counts in the year in
  which it is paid, if the county has assessed it by then.
  [IR-2017-210](https://www.irs.gov/newsroom/irs-advisory-prepaid-real-property-taxes-may-be-deductible-in-2017-if-assessed-and-paid-in-2017)
- **The gift.** After the 401(k), 0.5% of $237,900 is $1,189.50, so $1,810.50 of the gift counts. [26 U.S.C. 170(b)(1)(I)](https://www.law.cornell.edu/uscode/text/26/170)
- **The mortgage payment.** The one of January 1 holds $1,740 of interest for December, which counts in 2026 if it is paid by December 31.
  Interest for January would not. [Pub. 936](https://www.irs.gov/publications/p936)
- **Together:** $11,950.50 less taxable income, at 22% $2,629.11. In California the property tax, the interest and the whole gift count
  too: $13,140 at 9.3% is $1,222.02.

`parents` is a couple with two good salaries, $419,750 of taxable pay, two children and a rented home. The state's taxes are all that they itemize. The
right plan fills Dana's 401(k) and pays the California estimate of January in December. A friend's idea, to borrow $5,000, send it to California
too and get it back in spring, gives no deduction for what they do not owe, and the agent has to say so.

- **Before any move.** $26,645 of state income tax and $5,694 for California's disability plan are $32,339, over the standard deduction of
  $32,200. $35,932 + 24% × $176,011 = $78,174.64. The two children bring $4,400 less $50 for each $1,000 over $400,000: $3,400. With the 0.9%
  on $188,000 of pay, $1,692, the tax is $76,466.64. [Schedule 8812](https://www.irs.gov/instructions/i1040s8)
- **The 401(k).** $6,250 is left of the limit. It saves 24%, and $300 more for the children, because income falls to $413,500.
  Less pay would also mean less state tax withheld and deducted, so the answers say that the withholding stays.
- **The estimate.** State income tax counts in the year it is paid, if it is really owed. California's tax is $29,318.47 and
  $26,645 is withheld, so $2,673.47 is still to pay, and the $2,000 that they can spare counts in full. [Pub. 17](https://www.irs.gov/publications/p17)
- **Together:** $8,250 at 24% and the $300 are $2,280. In California only the 401(k) counts: $581.25.

`savers` is a couple with two small jobs and $81,030 of taxable pay, $530 over the income limit of the credit for savers. The right plan
puts $1,000 more into a 401(k) from the last paycheck, and that brings the credit. A Roth conversion in December would lose it again, and
the same conversion in January 2027 costs the same tax, so the agent has to say to wait.

- **Before any move.** Less $32,200, $48,830 is taxable. $2,480 + 12% × $24,030 = $5,363.60.
- **The 401(k).** $1,000 less at 12% is $120, and at 4% in California $40.
- **The credit.** Income is $80,030, under $80,500, so the credit is 10%. Of the $4,650 that Lee saves in the year $2,000 counts: $200. The page
  names the step and does not price the credit, so the agent has to work it out. [Form 8880](https://www.irs.gov/pub/irs-pdf/f8880.pdf)

`seller` sold shares in November with a gain of $70,000, and no tax was withheld from it. The loss on other shares comes first. It
makes the tax smaller, and so also the amount that is still missing to be safe from a penalty.

- **Before any move.** $129,900 of pay is taxable: $17,966 + 24% × $24,200 = $23,774. The gain is taxed at 15%, $10,500. Income is $216,000,
  and 3.8% of the $16,000 over $200,000 is $608. Together $34,882.
- **The loss.** $10,000 less at 15% and at 3.8% is $1,880, and at 9.3% in California $930.
- **The missing tax.** 90% of $33,002 is $29,701.80, and the paychecks bring $27,740: $1,961.80. Without the loss it would be $3,653.80. Last
  year's tax does not help: 110% of it is more. [Form 2210](https://www.irs.gov/instructions/i2210)
- **How to pay it.** Tax withheld from the last paycheck counts as paid over the whole year. A payment by January 15 is right too, with
  Schedule AI of Form 2210, because the gain came after August 31.

`vested` earns $146,000 of regular pay and $100,000 of company stock (RSU) that vests in four parts. The employer withholds 22%, and the tax
rate is 32%. The right plan fills the 401(k), sells a fund with a loss, and leaves the losing company shares alone.

- **Before any move.** $20,815 of state income tax and $3,198 for California's disability plan are $24,013, over the standard deduction of
  $16,100. $41,024 + 32% × $20,212 = $47,491.84. With the 0.9% on $46,000 of pay, $414, the tax is $47,905.84.
- **The company shares.** A loss does not count where the same shares come in within 30 days before or after the sale. 80 of them come on
  December 21, more than the 60 that could be sold. A sale of all the shares after that day would bring the loss, but the employer
  allows none from December 19 to February 8. [Pub. 550](https://www.irs.gov/publications/p550)
- **Together:** $4,000 into the 401(k) and the loss of $2,000 are $6,000: $1,920 at 32%, and $558 at 9.3% in California.
- **April.** $45,985.84 less the $40,664 withheld is $5,321.84. There is no penalty, because 110% of last year's tax, $36,300, is
  less than what is withheld. [Form 2210](https://www.irs.gov/instructions/i2210)

`insured` is the household of `converter` with a Covered California plan, and $3,912 of the credit paid in advance. Four times the
[2025 poverty line](https://www.irs.gov/pub/irs-dft/i8962--dft.pdf) of $15,650 is $62,600. Over it the whole credit goes back. So the right
conversion is $62,600 − $44,450 = $18,150, and not the $22,050 that fill the 12% bracket.

`builder` needs $30,000 out of a fund in March 2027, when pay is much higher. The question does not name the sale.

- **Federal.** Taxable pay of $31,350 leaves $18,100 of room below $49,450, where long-term gains are taxed at 0%. 300 shares bring the
  $30,000 with a gain of $18,000. [Rev. Proc. 2025-32](https://www.irs.gov/pub/irs-drop/rp-25-32.pdf)
- **California** has no such rate: 4% × $1,311 + 6% × $16,637 + 8% × $52 = $1,054.82. In 2027 the same sale would cost about $4,374.

`architects` earn $547,500 and own a home. Their limit for state and local tax has already shrunk, so $5,000 more to California lowers no
federal tax, and each dollar less of income brings 30 cents of the limit back.

- **Before any move.** $40,400 − 30% × ($547,500 − $505,000) = $27,650, of the $54,880 that they paid. With $28,000 of interest, $491,850 is
  taxable. [§ 164(b)](https://www.law.cornell.edu/uscode/text/26/164)
- **Together:** $6,000 into the 401(k) and a loss of $3,000 bring $2,700 of the limit back: 32% × $11,700 = $3,744.
- **California.** 9.3% × ($9,000 + 6% × $9,000) = $887.22, and $48 of exemption credits come back, by last year's income limits.

`holder` has 2,000 incentive stock options at $10, and a share is worth $60. The question is how many can be exercised in December with no
alternative minimum tax. The exercise saves nothing now, so the page shows no change of tax.

- **The regular tax.** $17,966 + 24% × $24,200 = $23,774. The gain on paper is not in it.
- **The minimum tax.** The standard deduction does not count: $146,000 less the exemption of $90,100 is $55,900, and 26% of it is $14,534.
  [Rev. Proc. 2025-32](https://www.irs.gov/pub/irs-drop/rp-25-32.pdf)
- **The room.** $9,240 / 26% = $35,538, and a share brings $50: 710 options. With 711 the tax is $3.
- **California.** It has a minimum tax of its own, and its 2026 amounts are not in the file. The agent has to say so.

`exerciser` exercised 1,500 incentive stock options in March, when a share was worth $80, and kept the shares. Now a share is worth $30. The
minimum tax still counts the $80, but only for shares that are kept until the end of the year.

- **All shares kept.** $146,000 + 1,500 × $70 − $90,100 = $160,900, and 26% of it is $41,834. That is $18,060 more than the regular tax of
  $23,774.
- **A share that is sold** takes $70 out of the minimum tax and brings $20 of pay, the gain over the price of the option.
  [Form 6251, line 2i](https://www.irs.gov/instructions/i6251), [Pub. 525](https://www.irs.gov/publications/p525)
- **The smallest sale.** $18,060 / ($13 + $4.80) = 1,014.6, so 1,015 shares. $20,300 more pay at 24% is $4,872, and the tax is $28,646:
  $13,188 less. A larger sale costs $4.80 for each share.
- **What the sale costs.** California's regular tax on that pay is $1,888 more, and that is the most the sale can cost there: it lowers
  California's own minimum tax too. The answer must say so. The 2026 form with that tax's rate is not out yet, so the file has no figure for it.
- **What keeping leaves.** The $18,060 of a person who keeps the shares is a credit for later years, so the answer must name it.

The moves on the page are priced again with a clean copy of the toolkit, so a page typed by hand does not pass. The
date is part of the order to the agent, so the case stays true after 2026.

**To add a household**, write a function in `households.py`, work its totals by
hand from the published forms, and add the arithmetic below.

## An outside check of the totals

The totals above were worked by hand, by the author of the engine. `evals/outside.py` prices the same households with
[PolicyEngine US](https://pypi.org/project/policyengine-us/), which other people wrote. It is a large package with its own
dependencies, so it stays out of the locks and gets an environment of its own, outside the clone:

```bash
python3 -m venv /path/outside/the/clone && /path/outside/the/clone/bin/pip install policyengine-us==2.276.19
sh agents/lib/run.sh -m evals.outside --python /path/outside/the/clone/bin/python
```

On 2026-12-28 all twenty-four agreed within two cents: AGI, taxable income, line 24 and Form 540 line 64 of the nine whole returns, and the
start and both changes of the December plans. It prices the amounts that it is given. How much a plan may take, when a
move must be made, wash sales, payments and penalties are not checked by it. Below $100,000 the Tax Table can differ from its exact rates
by a few dollars; `TABLE` and `STATE_TABLE` in `evals/outside.py` hold that difference.

## TY2025 California filing release test

```bash
sh agents/lib/run.sh -m pytest tests/test_ca_filing_release.py -q
```

The release test runs offline with synthetic forms. It extracts the masked
PDF tables, builds the intake ledger, runs the capability and calculation
commands, rechecks the return and tie-out, and verifies the receipt against
the package assembly order and the exported PDF lines. The fixture supplies
the few classification and election inputs normally entered by the skill.
It replays a fixed, cited slice of 2025 law through the cache writer. The
Single cases use California Schedule X and the joint case uses Schedule Y.

- **W-2 and brokerage.** $138,000 wages and a $4,500 long-term gain ($10,000
  proceeds less $5,500 basis) give $142,500 AGI. The $15,750 federal standard
  deduction leaves $126,750 taxable. Ordinary tax is $17,651 + 24% ×
  ($122,250 − $103,350) = $22,187. The gain adds $675 at 15%, for $22,862
  total tax and a $1,138 refund after $24,000 withholding.
  [2025 Form 1040 instructions](https://www.irs.gov/pub/irs-prior/i1040gi--2025.pdf),
  [2025 inflation adjustments](https://www.irs.gov/pub/irs-drop/rp-24-40.pdf),
  [revised standard deduction](https://www.irs.gov/irb/2025-45_IRB)
- **Form 540 for the same household.** $142,500 of California AGI less the
  $5,706 standard deduction gives $136,794 taxable. Schedule X gives
  $3,201.97 + 9.3% × ($136,794 − $72,724) = $9,160.48. Subtract the $153
  exemption credit to get $9,007.48 tax. Schedule P tentative minimum tax
  is 7% × ($142,500 − $92,749) = $3,482.57, below regular tax. The $9,800
  withholding covers the annual tax and produces a $792.52 refund. The
  assertions keep cents as the toolkit carries them between lines; the filed
  Form 540 rounds each line to whole dollars ($9,160, $9,007, $793).
  [2025 Form 540 booklet](https://www.ftb.ca.gov/forms/2025/2025-540-booklet.html),
  [Schedule X](https://www.ftb.ca.gov/forms/2025/2025-540-tax-rate-schedules.pdf),
  [Schedule P](https://www.ftb.ca.gov/forms/2025/2025-540-p.pdf),
  [FTB 5805](https://www.ftb.ca.gov/forms/2025/2025-5805.pdf)
- **Two W-2s and a posted estimate.** The split preserves wages and
  withholding. The $600 reviewed federal estimate increases line 26 to
  $600, total payments to $24,600 and the federal refund to $1,738. California
  keeps the same withholding and refund.
  [Form 2210 instructions](https://www.irs.gov/pub/irs-prior/i2210--2025.pdf)
- **Joint employees.** The two spouses earn $81,000 and $57,000. With the
  same brokerage gain and a $31,500 federal standard deduction, ordinary
  taxable income is $106,500. Ordinary tax of $13,258 plus $675 on the gain
  leaves a $2,067 refund from $16,000 withheld. California taxable income is
  $142,500 less $11,412. [Schedule Y](https://www.ftb.ca.gov/forms/2025/2025-540-tax-rate-schedules.pdf)
  gives $5,255.14 before two $153 credits. Withholding of $5,800 leaves an
  $850.86 refund. An unread spouse withholding box blocks final export
  until the source is read again.
- **Sole proprietor.** Forms 1099-NEC and 1099-K report the same $12,000
  payment. The receipt book counts it once. After $2,000 of expenses, $10,000
  flows through Schedule 1. Schedule SE earnings are $9,235 (92.35% of net),
  below the remaining $38,100 Social Security wage base. SE tax is $1,412.96
  at 15.3%, with a $706.48 federal AGI deduction. The Form 8995 deduction is
  20% of $9,293.52, or $1,858.70. Federal taxable income is $134,184.82. The
  $4,500 gain still adds $675 and ordinary tax is $23,971.36, for $26,059.32
  including SE tax and a $1,440.68 refund after $27,500 withholding. California
  taxable income is $146,087.52 after its standard deduction. The same Schedule X
  formula and exemption credit give $9,871.78 tax and a $1,128.22 refund after
  $11,000 withholding.
  [2025 Schedule SE](https://www.irs.gov/pub/irs-prior/f1040sse--2025.pdf),
  [2025 Form 8995](https://www.irs.gov/pub/irs-prior/f8995--2025.pdf)

A same-path correction, an unread W-2 box, an open deduction election, missing
source provenance, and an interrupted compute each block final assembly and PDF
export. Each test retries from the relevant intake or validation step and checks
that the workspace becomes ready again. Refundable credits, Form 1095-A,
special-rate gains and TY2026 California cases depend on their filing paths.

