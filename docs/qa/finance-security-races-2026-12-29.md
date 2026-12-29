# Finance module: races, security, duplicates (2026-12-29)

Scope: everything in the Finance menu. That is the `finance` module, plus supplier payments, settlements and advances (`purchasing`), customer payments, agent commissions and gift vouchers (`customers`, `sales`).
Method: code read, then a live attack script (parallel HTTP calls, several logins) against a **scratch copy** of the database, before and after the fixes. The dev database was not attacked.

Result: 64 live probes. Before: 60 failed, 4 passed (R1, R14, R21, D17). **After: 64 pass**, no deadlocks, every journal balanced, no posting left unposted.

## Races
| # | What was done | Before | After |
|---|---|---|---|
| R7 | Supplier advance of 1,000 returned 6x at once | 6,000 refunded in the books | 1,000 |
| R11 | Supplier payment cancelled 5x at once | Money given back to the invoice each time (paid 220 became 20) | Once |
| R9 | Supplier payment verified and cancelled at once | Both accepted, 8 of 8 | One wins |
| R10 | Supplier payment deleted while verified | Server error, 8 of 8 | Clean refusal |
| R6 | Journal edited while it is approved | Approved journal had other lines, 8 of 8 | 0 of 8 |
| R2 | Five cash expenses of 800 paid at once from a till of 1,000 | Till at -3,000 | One paid |
| R3 | Six deposits of about 900 from a till of 1,000 | 4 accepted | 1 |
| R4 | Expense recorded 6x at once | 6 accepted | 1 |
| R5 | Petty cash fund opened 6x at once | 6 open funds | 1 |
| R15 | Same bank statement 6x at once | 6 | 1 |
| R16 | Six bank accounts created at once | 4 refused with a conflict | All created |
| R17 | Agent commission entered 6x at once | Up to 3 for one invoice | 1 |
| R18 | Gift voucher refunded 6x at once | 2 accepted, 4 server errors | 1 |
| R19 | Two accounts put under each other | Loop, 6 of 6 | 0 of 6 |
| R20 | Cash flow statement regenerated while finalised | Final statement lost, 4 of 4 | 0 of 4 |

R1 (expense edited while approved) and R21 (journal written into a period being closed) did not show up live. The gap was visible in the code, so both now take the row first.

## Wrong money without any race
| # | What was done | Before | After |
|---|---|---|---|
| R8 | Advance 1,000, 900 returned, 10 used | 990 still available | 90 |
| R12 | Verified supplier settlement deleted | Gone, its payment stayed in the ledger | Refused: cancel it, which reverses it |
| R13 | Supplier advance deleted | Gone, its payment stayed in the ledger | Payment is reversed |
| S11 | Supplier A's advance used on supplier B's goods | Allowed | Refused |
| S3 | Credit note on another customer's invoice, above the invoice, on an unknown invoice | Allowed | Refused |
| S6 | Advance on another customer's quotation | Allowed | Refused |

## Duplicates
Before, a double click (6 identical requests) recorded 6 documents. Now 1: expense, bank deposit, cheque, card payment, customer advance, credit note, petty cash expense and top-up, journal, recurring journal, opening balances, fixed asset, supplier payment, supplier advance (D1 to D14) and a customer's part payment (R22: 600 was taken off the invoice instead of 100).
Also refused, however long ago: the same bill number of the same vendor and amount (D15), the same cheque number of the same bank and person (D16).

## Security
| # | What was done | Severity | Before | After |
|---|---|---|---|---|
| S12 | One person enters, approves and pays out an agent commission | High | Allowed | 403 |
| S14 | Verify a supplier settlement you entered | High | Allowed | 403 |
| S15, S16 | Approve an expense you entered (a colleague pressed Submit) or whose amount you changed | High | Allowed | 403 |
| S17 | Approve a journal whose lines you changed | High | Allowed | 403 |
| S23 | Pay a credit invoice without a second person by adding a small cash invoice | High | Paid at once | Waits for approval |
| S1, S2 | Dodge the write-off limit by splitting; raise the limit of your own group | High | Allowed | 403 |
| S25 | Hand-made deposit or cheque posing as a sale's | High | Skipped the till check; could be bounced onto a customer | 400 |
| S8 | Bank accounts and statements of another branch: see, add, edit, delete | High | Allowed | 404 |
| S10 | Use another branch's supplier advance | High | Allowed | 403 |
| S4, S5, S9, S13 | Credit notes, customer advances, supplier payments, commissions of other branches | Medium | Shown | Own branches only |
| S7 | Day-end figures of other branches and the company | Medium | Shown | Own branches only |
| S19, S21, S22 | Edit another branch's cost center; card payment on its invoice; refund its voucher | Medium | Allowed | 403 / 404 |
| S20, S24 | Log for posting rules, write-off limits, bank accounts, ignored postings, voucher refunds | Medium | Missing | Written |
| S18 | Expense and bank deposit CSV export | Low | Did not work (422) | Works |

## How it is kept fixed
- `backend/app/modules/finance/guards.py`: one lock helper, one double-click rule, one maker-checker rule.
- Migration `s158_finance_race_guards`: one open petty cash fund per branch, one live commission per invoice and agent; corrects advances whose returned money had come back. Tested up, down and up again; applied to dev. It stops if duplicates already exist, so a person can look at them.
- `backend/tests/test_finance_security_races_2026_12_29.py` (40 cases). 34 of the first 39 fail on the old code; the other 5 check the guard itself, the database indexes and steps done one after the other.

## Tests
Main suite: 2531 passed, 2 skipped, 1 failed. The failure was my double-click rule being too strict for journals (same text and total, other accounts); the rule now compares the lines. After that change the 29 finance test files were run again: 468 passed.
`tests/integration`: 446 passed, 7 failed (products and purchase order create). The same 7 fail on the code before this work.

## Rules users will notice
- Whoever entered or changed a document cannot approve or verify it. Superusers are exempt, except for journals, where the rule was already strict.
- The same document cannot be entered twice within one minute. Change a detail, or wait.
- The write-off limit counts per invoice.
- A verified supplier settlement is cancelled, not deleted.

## Left as it is
- A credit note has no approval step; it is now limited to the value of its invoice, but a note without an invoice has no limit.
- One person can reverse a manual journal without a second person.
- An expense is booked on its expense date, not its payment date.
- Bank accounts without a branch, depreciation runs and VAT settlements are company-wide.

## Phases
Run: security, duplicates and races (live, scratch copy), page smoke (29 pages). Not run: load.
Optional checks: 1 workflow, 2 accounting integrity, 5 approval matrix, 13 regression pinning run (this change); 6 exports partly run (reachable); 8 migration part run on scratch; 3, 4, 7, 9, 10, 11, 12, 14 skipped (trigger not met).
