# HR module — usability check and fixes (2026-12-29)

Question asked: can someone who does not know HR open this module and use it like a standard ERP? Logic, security and payroll rules were checked on 2026-11-02, 11-03 and 12-05; this pass looked at how the pages are used.

**Phases run:** smoke (all HR pages at 1440 wide, 6 pages at 390), field validation and authZ on the changed endpoints (pytest), races on the new employee number (live).
**Not run:** load, payroll run / payment in the UI (it posts journals), field-by-field validation of unchanged forms.
**Optional checks:** #10 accessibility partly (names, labels); #13 regression pinning run (`tests/test_hr_usability_2026_12_29.py`); others skipped (trigger not met, or covered by the earlier reports).

## Findings, all fixed

| # | Page | Finding | Severity | Fix |
|---|---|---|---|---|
| 1 | Employees | An employee could only be added by linking a system user, so a driver or cleaner needed a login first | High | Name + branch are enough. An account row that cannot sign in (inactive, no role, random password) carries the name; it can be turned into a login on the Users page |
| 2 | Attendance, Leaves | The employee list showed codes only, no names | High | One searchable employee picker (name or ID) on every HR form |
| 3 | Salary Profiles, Promotions, Payroll Records | The employee ID had to be typed from memory | High | Same picker; designation, department and joining date are filled in |
| 4 | HR dashboard | Counters only; nothing said what to do first or next | High | Setup checklist, "Needs your attention", and this month's payroll as 8 steps |
| 5 | All list pages | No page name and no explanation | Medium | Name, one line on the purpose, and "How it works" on the main pages |
| 6 | Employee record | The person's name was not visible, and pay was not on the record | Medium | Name in the header; new Pay tab (salary, history, loans, payslips) |
| 7 | Deductions, Promotions, Assets, Leaves | Showed `Employee #13841`, `#12`, `UNPAID` | Medium | Names of the employee, asset and leave type |
| 8 | Employees | No way to find people without a department, salary or bank account | Medium | "Incomplete" filter; the checklist links to it |
| 9 | Employees | HR could not correct a person's first or last name | Medium | Editable (an administrator's name only by an administrator) |
| 10 | Employee ID | HR had to invent the number | Low | Left empty, the next `EMP-0001` number is given |
| 11 | Payroll Records | "Add Payroll Record" was the main button although the run makes these records | Low | Now "Manual record", secondary, with an explanation |
| 12 | Menu | Leave and attendance pages were loose; names were unclear | Low | Grouped under Time & Leave; Payroll follows the order of work; Run Payroll, Payslips, Leave Requests |

## Checked
- Live: add employee (double-click: one record) → Pay tab → Set salary (double-click: one record) → rename → shown in the leave, attendance and promotion pickers.
- Races: 8 employees at once got 8 different numbers; 5 spellings of one ID gave 1 created and 4 clean refusals.
- Tests: 15 new. 14 HR, payroll, user and auth test files: 411 passed, 1 failed. The failure is `test_attendance_products.py::TestProductPriceValidation::test_create_duplicate_name_rejected` (products answers 409, the test expects 400), which is not HR.
- Frontend type check clean. Lint: 2 older "unused eslint-disable" errors remain in the payroll and reimbursement approval pages.
- All QA records of this pass were removed.

## Still open
| Need | Today |
|---|---|
| **2027 holiday calendar** | Not entered. Until it is, holidays in 2027 count as working days. HR Setup → Holidays |
| Bonus / one-off earnings | Only through a manual payroll record |
| Attendance import from a fingerprint machine | Typed one by one |
| Bulk payslips, payslip email | One at a time |
| Final settlement payment, leave encashment | Calculated, not paid or posted |
| APIT table | Fixed in code; a budget change needs a developer |
| Employee self-service, recruitment, appraisals, training | Not built |
