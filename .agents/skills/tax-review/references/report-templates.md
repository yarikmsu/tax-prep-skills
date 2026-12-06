# tax-review Step 4 — review report templates

The output format for `### 4. Generate Review Report`. Read this when you reach
Step 4, after the review checks and findings status have run.

The YoY, PTET and no-income-tax-state blocks embed the output of Steps 3.5, 3.6
and 3.7 respectively, or that step's skip note — never omit the section, because
a missing section reads as "checked and clean" rather than "not run".

## Contents

- IRS Officer Perspective — findings, information-return matching, international compliance, substantiation
- EA (Enrolled Agent) Perspective — missed opportunities, retirement optimization, next-year planning, document retention
- YoY What-Changed
- PTET Election Opportunity
- No-Income-Tax State Completeness

---

Use one table row per finding in `review_findings status --json`. Use the
status it returned. For Evidence reviewed, use the recorded evidence digests
from `evidence_sha256`. For a reopened finding, describe what needs rechecking
alongside any recorded discrepancy. For an absent dollar effect, show
“not calculated”. Show “$0.00” when the calculated effect was zero.
The digest at the top is `result_sha256` from Step 4.

Format the review as follows.

```
# Tax Return Review — TY{year}

Reviewed result SHA-256 `{result_sha256}`

## 🏛️ IRS Officer Perspective

### Findings

| Return line | Rule | Evidence reviewed | Open discrepancy | Dollar effect | Status |
|-------------|------|-------------------|------------------|---------------|--------|
| {line} | {rule} | {evidence digests} | {discrepancy} | {effect or not calculated} | {open, cleared, or reopened} |

### Information Return Matching
- ✅ All W-2s matched
- ✅ All 1099s matched
...

### International Compliance
- ✅/⚠️ FBAR: {status}
- ✅/⚠️ Form 8938: {status}
...

### Substantiation Gaps
1. {item needing documentation}
...

---

## 📊 EA (Enrolled Agent) Perspective

### Missed Opportunities
1. {opportunity} — Potential savings: ${X}
...

### Retirement Optimization
- 401(k) utilization: {X}% of max
- IRA: {status}
- HSA: {status}
...

### Tax Planning for Next Year
1. {recommendation}
...

### Document Retention
- Keep {year} return for {N} years
- Critical carryforward items: {list}

---

## 📅 YoY What-Changed
{embed Step 3.5 output here, or the skip note}

---

## 🏢 PTET Election Opportunity
{embed Step 3.6 output here, or the "not applicable" / skip note}

---

## 🏖️ No-Income-Tax State Completeness
{embed Step 3.7 output here, or the "not applicable" / skip note}
```
