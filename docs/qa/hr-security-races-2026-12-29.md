# HR module: races, security, duplicates (2026-12-29)

Scope: `hr`, `hr_core`, `attendance`, the HR part of the shared approvals screen, HR reference data and prints.
Method: code read, then a live attack script (parallel HTTP calls, several logins) against a **scratch copy** of the database, before and after the fixes. The dev database was not used for the attacks.

Result: 34 live probes. Before: 26 failed, 6 passed, 2 were not reached (S13 and R13, the script stopped there). **After: 34 pass.** Rows below without a live "before" result say so.

## Races
| # | What was done | Before | After |
|---|---|---|---|
| R1 | Payroll of two months started together | Same deduction, commission and loan instalment used in both | Used once |
| R3 | Deduction saved while payroll runs | 14 of 18 accepted deductions never reached the pay | 0 of 19 (4 runs); 21 later ones refused with "Payroll ... already exists" |
| R4 | Loan repaid in cash while payroll runs | Recovered twice | Recovered once |
| R5 | Leave edited while it is approved | Approved leave changed (8 of 8) | 0 of 8 |
| R7 | One attendance row edited twice at once | Minutes did not match the times (8 of 8) | 0 of 8 |
| R10 | All salary revisions deleted at once | Employee left without any salary (6 of 6) | One always stays |
| R9 | Sales summary generated 8x at once | 1 worked, 7 clean refusals (409) | All 8 get the same summary |

## Duplicates
| # | What was done | Before | After |
|---|---|---|---|
| D1, D2 | Same deduction / claim sent 6x | 6 records | 1 |
| D3 | Same receipt claimed again | Accepted again | Refused, names the first claim |
| D4 | Promotion edited into a copy of another | Allowed | Refused |
| D6 | Lieu day granted again after its remark was edited | 2 days | 1 day |
| D7 | Payroll cancelled and re-run after the next month was done | Overtime days paid by both | Paid once |
| D8 | Commission in a payroll also marked paid by hand | Allowed | Refused |

## Security
| # | What was done | Severity | Before | After |
|---|---|---|---|---|
| S3 | HR officer raises own salary, own loan, own payroll, own leave days, own overtime | High | Allowed | 403 |
| S4 | HR officer switches off an administrator's login through *Separate* | High | Allowed | 403 |
| S11 | Bank account, NIC and EPF lists with only the *Payroll: view* permission | High | Shown | 403 |
| S12 | Approve a payroll that holds a record you added yourself | High | Allowed | 403 |
| S5 | Link an account of another branch to an employee and edit it | High | Allowed | 404 |
| S6 | Approve leave from the shared approvals screen | High | Said approved, leave stuck on pending | Really approved |
| S7 | Approve a claim from the same screen | Medium | Error 500 | Works |
| S8 | Decide another branch's leave there | High | Allowed | 403 / 404 |
| S1, S2 | Other branches' commissions and company totals | Medium | Shown | Own branches only |
| S9 | Leave days of another branch's employee | Low | Shown | 403 |
| S10 | Loan news sent to the whole branch | Medium | Colleagues notified | Nobody else |
| S13 | Audit log for attendance, leave decisions, commissions, batch completion | Medium | Missing (seen in the code) | Written |
| S0 | Oversized payroll id | Low | Raw database refusal | 422 |

Also fixed while reading the code: assets of another branch could be handed out; people could verify their own claim; the employee reference list ignored branches; the open leave request of someone who leaves stayed in the approval queue.

## How it is kept fixed
- `backend/app/modules/hr/locks.py`: everything that feeds a payroll takes a shared lock, a payroll run takes it alone. Someone who waits more than 15 seconds sees "Payroll is being processed right now".
- Migration `s157_hr_race_guards`: unique indexes for attendance per day, payroll batch per month, payroll record per employee and month, active holder of an asset, loan recovery per payroll, primary emergency contact. It stops with a database error if old duplicates exist in money or time records, so a person can look at them first. Tested up, down and up again on the scratch copy; applied to dev.
- `backend/tests/test_hr_security_races_2026_12_29.py` (27 cases). All 40 test files that touch HR: 1110 passed, 2 skipped, 1 failed; that one built two live payrolls for one month, was corrected and passes on re-run.
- Older tests adapted to the new rules: `test_hr_audit`, `test_hr_branch_scope_2026_11_03`, `test_hr_core`, `test_qa_audit_fixes_2026_11_03_hr`, `test_report_reconciliation_2026_11_03`.

## Rules users will notice
- Nobody can change their own salary, loan, deduction, promotion, leave days, payroll or attendance times. A colleague or a superuser does it. Own contact details and today's check-in still work.
- *Also deactivate the system login* shows only to people who may edit users.
- The bank and EPF / ETF lists need the payroll processing or payroll approval permission.
- The same deduction, or the same claim without a receipt, cannot be entered again within one minute.

## Left as it is
- A payroll batch covers the whole company, not one branch.
- Holders of `common:update` can decide any approval type (that is what the permission means). Own requests stay blocked.
- Leave that HR enters for someone else can be approved by the same HR person.

## Phases
Run: security, duplicates and races (live, scratch copy), page smoke. Not run: load.
Optional checks: 1 workflow run (leave, claim, payroll transitions); 4 calculation run (attendance minutes, loan balances); 5 approval matrix run (this change); 13 regression pinning run; 8 migration part run on scratch; 2, 3, 6, 7, 9, 10, 11, 12, 14 skipped (trigger not met).
