# HR module — full check and QA audit (2026-12-05)

Three parts: (1) does HR cover what a Sri Lankan company needs, (2) logic bugs found by reading the code, (3) QA audit run live.
IFS Cloud (C:\27R1\workspace) was used as a checklist only. Nothing was changed in the product.

**Phases run:** tests, security (authZ, branch scope, mass assignment), field validation (API), duplicates & races (API), smoke (20 pages, 1440 wide).
**Not run:** load (done 2026-11-03), UI form-by-form validation, 390 px layout, payroll payment flows in the UI (they post journals).
**Optional checks:** #1 workflow partly (leave apply→approve→cancel, loan issue→repay); #5 approval matrix skipped (covered by tests); #13 regression pinning skipped (no fixes made); others skipped (trigger not met or done on 2026-11-02 / 11-03).

## 1. QA audit results

| Area | Result |
|---|---|
| HR test suite | 237 of 238 pass. `test_hr_audit::TestLeaveScope::test_other_branch_leave_is_invisible_and_untouchable` fails on weekends: it applies leave for "today" and Saturday is a weekly off (test bug, Low). |
| AuthN / authZ | All 109 HR paths (every method): 401 without a token, 403/404 for a user with no permissions. No anomalies. |
| Branch scope | A user limited to QA-D1 sees no other-branch rows in any HR list; 9 by-id reads and 6 creates against a QA-B1 employee all return 403 (including claims / check-ins tagged with the user's own branch). |
| Validation | 21 bad inputs (negative / huge / NaN amounts, bad dates and periods, end before start, unknown leave type, 10k-char text, future attendance, empty claim, month 13, EPF 150 %, malformed JSON): all clean 4xx, no 5xx. |
| Mass assignment | Leave sent with `status: approved` stays pending; loan sent with `status / loan_no / recovered` ignores them. |
| Races | 6× approve one leave, 6× cancel, 6× same application, 8× full loan repayment, 5× identical loan create, 6 department-code variants, 6× check-in: exactly one success each, rest clean 400, no 5xx. Identical loan creates are now refused server-side. |
| Exports | Statutory returns send `Cache-Control: no-store` and `nosniff`; formula cells are neutralised (fixed 2026-11-03). |
| Browser | All 20 HR pages load: no crash, console error, failed API call, stuck spinner or sideways scroll at 1440. |

QA data: everything created was removed, except loans LN-2026-0011 (settled) and LN-2026-0012 (cancelled) with net-zero journals.

## 2. Logic bugs (found by reading the code; H1–H3 and M1 confirmed against code and data, the rest not reproduced)

| # | Sev | Finding | Where |
|---|---|---|---|
| H1 | High | **Running payroll locks the whole month's attendance.** Any check-in, check-out or edit for a day in a month that has a batch is refused. Run payroll on the 25th and nobody can check in from the 26th to month end; that overtime is never paid. | `attendance/service.py:58-63` (`_payroll_open`) |
| H2 | High | **Commissions can be marked paid without being paid.** The run adds only commissions already approved. Paying the batch then marks *every* approved commission of that month as paid — including ones approved after the run, which were never in anyone's pay. | `hr/service.py:854-858`, `1104-1113` |
| H3 | High | **Manual payroll records are a dead end.** A manual record removes the employee from the month's batch, but has no approve / pay path: that person is missing from the bank file, EPF/ETF lists and the ledger. It is also the only place a bonus can be entered today. | `hr/service.py:812-818`, `727-735` |
| M1 | Medium | **Holidays stop working on 1 January 2027.** 53 of 61 employees are pinned to the 2026 holiday list and the lookup uses that list whatever the year; no 2027 list exists. Leave will count holidays as leave days and holiday work will not be overtime. | `hr_core/service.py:448-456` |
| M2 | Medium | **Absence is never deducted.** Only approved no-pay leave reduces pay; someone absent with no leave filed gets full salary. | `hr/service.py:650-670` |
| M3 | Medium | **No-pay rate uses calendar days, quantity uses working days.** A full month of no-pay (22 working days in a 30-day month) deducts only ~73 % of salary. | `hr/service.py:604` |
| M4 | Medium | **Negative net pay is allowed** and nets are summed for the bank credit, so one negative employee understates everyone else's payment. | `hr/service.py:634`, `finance/purchase_expense_payroll_gl.py:1204` |
| M5 | Medium | **Late cut ignores approved half-day leave**: morning leave + 13:00 check-in = 240 late minutes deducted on top of the leave. | `attendance/service.py:223-227` |
| M6 | Medium | **Overtime is automatic**: one minute past the shift is paid; no approval or minimum. Sunday / Poya work is paid at the same single rate, and a lieu day can also be granted for it (paid twice). | `attendance/service.py:217-220` |
| M7 | Medium | **APIT and stamp duty payable are never cleared**: the statutory payment only settles EPF and ETF. Salary expense is dated on the payment date, not the payroll month. | `purchase_expense_payroll_gl.py:1696-1712`, `:1349` |
| L | Low | Overnight shifts impossible (check-out must be later the same day); carry-forward needs a prior-year row; a draft batch can't be recalculated (cancel and rerun); probation never ends by itself; `delete_profile` has no checks; promotion matches designation by name; maternity leave can't span two years; seed text "first two live births" is outdated. | various |

## 3. Sri Lankan compliance

| Rule | Status |
|---|---|
| EPF 8 % / 12 %, ETF 3 % on basic + EPF-liable allowances less no-pay | Correct, rates configurable. New allowance lines default to **not** EPF-liable (easy to under-contribute). Commission is always excluded. |
| APIT 2025/26 (Rs 1.8 m relief; 6 / 18 / 24 / 30 / 36 %) | Correct, but **hard-coded**: a budget change needs a code change. No bonus/lump-sum table, no annual T10 certificate. |
| Stamp duty Rs 25 above Rs 25,000 | Correct, configurable. |
| Annual leave 14 with the joining-quarter rule (14/10/7/4), casual 7, maternity 84 working days | Correct. |
| OT 1.5× with /240 | Correct for Shop & Office; Wages Board trades need /200 (configurable). No Poya / Sunday rate. |
| Gratuity: half month per completed year after 5 years | Calculation correct, but display only — no payment or journal. No leave encashment on exit. |
| EPF C form / ETF R4 | CSV worksheets only, not the e-return file layouts. |
| Bonus / 13th month | Missing from the payroll run. |
| Proration for joiners / leavers | By calendar days — fine. |

## 4. Gaps a company hits in the first three months (ranked; smallest useful version)

| # | Need | Today | Smallest version |
|---|---|---|---|
| 1 | Bonus / one-off earnings in the run | Missing | "Additions" per employee and month (mirror of Deductions) with EPF / taxable flags; replaces the manual payroll page (fixes H3) |
| 2 | Absent days → no-pay | Missing | List of working days with no attendance or leave + a button to create no-pay leave |
| 3 | Attendance import (fingerprint CSV) | Missing | One upload: employee, date, in, out |
| 4 | Recurring deductions (welfare, insurance) | Missing | "Repeat monthly until" on a deduction |
| 5 | OT approval | Missing | Minimum-minutes setting, or an "approved OT" tick before payroll |
| 6 | Bulk payslips / email | Single print only | Print all for a batch; email later |
| 7 | Self-service leave | Partial | "My leave": default the employee to the logged-in user; approver = reports-to |
| 8 | EPF / ETF e-return files, bank templates | Partial (plain CSV) | Fixed-layout export; per-bank templates on demand |
| 9 | Final settlement payment + leave encashment | Calculation only | A "Pay" action that posts the journal |
| 10 | Year-end: new holiday list, carry forward, encash | Partial | "Start new year" action (copy holiday list, generate allocations); fixes M1 |
| 11 | Probation / document expiry reminders | Report only | Notification 14 / 30 days before |
| 12 | Bulk increment | Missing | % or amount by department with an effective date |
| 13 | T10 annual APIT certificate | Missing | Yearly sum per employee from payroll records |

From IFS, worth borrowing in simple form: lock attendance only once it is *approved for payroll* (replaces H1's month lock), OT pre-approval, leave overlap and employment-date checks, disciplinary/warning records with expiry, manager ("reports to") routing for approvals. Deliberately skipped: wage-code engines, time banks, headcount plans, salary-review campaigns, succession/talent, full training and recruitment suites, OSHA.

## 5. Over-built / confusing (candidates to simplify)
- Manual payroll page (dead end) → fold into one-off additions.
- Batch has six statuses; "complete" does nothing → merge into statutory paid.
- Reimbursement needs approve + verify + pay by different people → make verify optional.
- Four separate approval pages.
- Legacy fields: `add_1/add_2`, unused deduction columns, salary profile's own designation / department text, promotions separate from salary revisions.

## 6. Fixes (same day, on request "fix all bugs")

Migration `s152_hr_payroll_fixes` (batch attendance cut-off; settings `deduct_absence`, `ot_min_minutes`).

| # | Fix |
|---|---|
| H1 | A payroll run pays attendance up to the day it is run (`payroll_batches.attendance_from / attendance_to`, shown on the batch). Only those days are locked; later days of the month stay open and are paid by next month's run, which then locks them. Old batches keep the whole-month lock. |
| H2 | The run takes every approved commission no payroll has taken yet (this month or earlier) and ties it to the record that pays it. Paying a batch marks only those as paid; cancelling the batch releases them. Marking paid by hand accepts a later month's record. |
| H3 | Manual payroll records of the month join the batch at run time (as entered, not recalculated), so they are approved, paid, reported and posted with everyone else. A record added while the batch is a draft joins it; after that adding is refused. Note: cancelling the batch cancels them too. |
| M1 | Holiday lookups follow the year: the employee's list for that year, else the list of the same name for that year ("Head office 2026" -> "Head office 2027"), else that year's default list. **A 2027 list still has to be created** (HR Setup -> Holidays) before January. |
| M2 | New setting "Cut absent days as no-pay" (off by default): a working day inside the batch's attendance window with no attendance and no approved leave is a no-pay day. |
| M3 | A no-pay day costs monthly salary / working days of that month (was calendar days), capped at the month's pay: a whole month of no-pay is a whole month unpaid. **This changes no-pay amounts** from now on. |
| M4 | A run that would give anyone a negative net pay stops with a message naming them; nothing of the batch is kept. |
| M5 | Late minutes on a day with approved leave are not cut. |
| M6 | New setting "Minimum overtime per day (minutes)" (0 = unchanged). Granting a lieu day for a day that carries overtime removes that overtime (one compensation, not two); refused if payroll already paid it. |
| M7 | The statutory payment now also clears APIT (2150) and stamp duty (2140). |
| Low | A deduction's headline amount beyond its components is deducted; a salary profile used by payroll can't be deleted; carry-forward works without last year's allocation row; maternity seed text updated; the date-dependent test now skips holidays. |

Tests: new `tests/test_hr_fixes_2026_12_05.py` (11) + one commission run test; five existing tests updated to the new rules. HR, payroll and money suites: 284 passed. Frontend `tsc` and eslint clean; settings screen checked in the browser.

**Not changed (features, not bugs — left for a decision):** overnight shifts, recalculating a draft batch (cancel and rerun), probation ending by itself, promotions matching designation by name, leave spanning two years, salary expense dated on the payment date, a separate Poya / Sunday overtime rate, hard-coded APIT table.
