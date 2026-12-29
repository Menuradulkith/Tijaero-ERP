/**
 * HRPageFrame — wraps every HR page with its name, one line on what it is for and an optional "How it works".
 */
import { useEffect, useState } from "react";
import { Outlet, useLocation } from "react-router-dom";
import { Box, Button, Collapse, Typography } from "@mui/material";
import HelpOutlineIcon from "@mui/icons-material/HelpOutline";

interface PageHelp {
  title: string;
  about: string;
  steps?: string[];
}

const PAGES: Record<string, PageHelp> = {
  employees: {
    title: "Employees",
    about: "Everyone who works here. Open a person to see their job, pay, leave and documents in one place.",
    steps: [
      "Add Employee: name, branch and joining date are enough to start. A system login is not needed.",
      "Set the department, designation and shift on the Job tab.",
      "Add the bank account and EPF number on the Bank & Statutory tab.",
      "Set the salary on the Pay tab. Without a salary the person is left out of payroll.",
      "When someone leaves, use Resign / Terminate. Employees are never deleted.",
    ],
  },
  attendance: {
    title: "Attendance",
    about: "Check-in and check-out per day. Late minutes and overtime are worked out from the employee's shift.",
    steps: [
      "Add Attendance: pick the employee, the date and the times.",
      "Overtime is paid by the payroll run when the employee is set to paid overtime.",
      "Days already paid by a payroll run are locked.",
    ],
  },
  leaves: {
    title: "Leave Requests",
    about: "Apply for leave and follow each request.",
    steps: [
      "Apply for Leave: pick the employee, the leave type and the dates. Weekly offs and holidays are not counted.",
      "The request then waits under Approvals > Leave Approvals. You cannot approve your own leave.",
      "Approved leave comes off the balance. No-pay leave is cut from the salary by the payroll run.",
    ],
  },
  "leave-balances": {
    title: "Leave Balances",
    about: "How many leave days each employee has, has used and has left this year.",
  },
  "salary-profiles": {
    title: "Salary Profiles",
    about: "Basic salary and fixed allowances per employee. The payroll run pays from here.",
    steps: [
      "Each employee needs one salary profile before the first payroll.",
      "For an increment, edit the profile and set a new Effective From date. The old salary stays in the history.",
      "Tick EPF on an allowance only when it counts for EPF / ETF.",
    ],
  },
  deductions: {
    title: "Deductions",
    about: "One-off amounts to cut from a salary, such as a fine or a damage recovery. For loans use Loans & Advances.",
  },
  loans: {
    title: "Loans & Advances",
    about: "Money given to an employee and taken back in monthly instalments by the payroll run.",
  },
  "payroll-processing": {
    title: "Run Payroll",
    about: "The monthly salary run, from calculation to payment.",
    steps: [
      "Before the run: check attendance, approve leave, and enter loans and deductions.",
      "Run Payroll calculates overtime, no-pay, EPF, ETF, APIT and loan instalments for everyone with a salary profile.",
      "Check the figures, then submit. Another person must approve.",
      "Record the salary payment, then the EPF / ETF payment. Both post to Finance.",
      "Something wrong before payment? Cancel the batch, correct the data and run again.",
    ],
  },
  payroll: {
    title: "Payslips",
    about: "The pay of each employee for each month. Open a row to print the payslip.",
    steps: [
      "These records are made by Run Payroll. You normally do not add them by hand.",
      "A manual record is only for a special case. It joins that month's run exactly as you typed it.",
    ],
  },
  "sales-commissions": {
    title: "Sales Commissions",
    about: "Monthly commission per sales officer. Approved commissions are added to the next payroll run.",
  },
  reimbursements: {
    title: "Reimbursements",
    about: "Money employees spent for the company and claim back, with the bills.",
    steps: ["Add the claim with its expense items.", "It is approved, verified and paid under Approvals > Reimbursement Approvals."],
  },
  promotions: {
    title: "Promotions",
    about: "Designation changes with their date. If the salary changes too, update the salary profile.",
  },
  assets: {
    title: "Employee Assets",
    about: "Laptops, phones and other company items held by employees.",
  },
  "approvals/leave-approvals": { title: "Leave Approvals", about: "Leave requests waiting for a decision." },
  "approvals/payroll-approvals": { title: "Payroll Approvals", about: "Payroll batches waiting for approval. The person who ran the payroll cannot approve it." },
  "approvals/reimbursement-approvals": { title: "Reimbursement Approvals", about: "Claims to approve, verify and pay." },
  reports: { title: "HR Reports", about: "Headcount, birthdays, expiring contracts, leave and staff turnover." },
  setup: {
    title: "HR Setup",
    about: "The lists the other HR pages use. Set these up once, before adding employees.",
    steps: [
      "Departments and designations: your organisation structure.",
      "Shifts: working hours and weekly off days, used for late minutes and overtime.",
      "Holidays: one calendar per year. Create next year's calendar before January.",
      "Leave types: yearly days and rules for each kind of leave.",
      "Payroll: EPF / ETF rates, overtime and stamp duty.",
    ],
  },
};

export default function HRPageFrame() {
  const { pathname } = useLocation();
  const help = PAGES[pathname.replace(/^\/hr\/?/, "").replace(/\/$/, "")];
  const [open, setOpen] = useState(false);
  useEffect(() => setOpen(false), [pathname]);

  if (!help) return <Outlet />;
  return (
    <Box sx={{ height: "100%", display: "flex", flexDirection: "column", minHeight: 0 }}>
      <Box sx={{ px: 1.5, pb: 1, flexShrink: 0 }}>
        <Box sx={{ display: "flex", alignItems: "center", gap: 1, flexWrap: "wrap" }}>
          <Box sx={{ flex: 1, minWidth: 220 }}>
            {/* on a phone MasterDetailLayout prints the page name itself */}
            <Typography variant="h6" component="h1" fontWeight={600} sx={{ lineHeight: 1.3, display: { xs: "none", sm: "block" } }}>{help.title}</Typography>
            <Typography variant="body2" color="text.secondary">{help.about}</Typography>
          </Box>
          {help.steps && (
            <Button size="small" startIcon={<HelpOutlineIcon />} onClick={() => setOpen((o) => !o)} aria-expanded={open} sx={{ textTransform: "none" }}>
              {open ? "Hide help" : "How it works"}
            </Button>
          )}
        </Box>
        <Collapse in={open} unmountOnExit>
          <Box component="ol" sx={{ m: 0, mt: 1, py: 1, pl: 4, pr: 2, borderRadius: 1, bgcolor: "action.hover" }}>
            {help.steps?.map((s) => <Typography key={s} component="li" variant="body2" sx={{ py: 0.25 }}>{s}</Typography>)}
          </Box>
        </Collapse>
      </Box>
      <Box sx={{ flex: 1, minHeight: 0, overflow: "auto" }}>
        <Outlet />
      </Box>
    </Box>
  );
}
