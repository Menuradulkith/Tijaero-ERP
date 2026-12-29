/**
 * HRDashboard — the HR home page: what needs attention today, where this month's payroll stands,
 * and what is still to be set up.
 */
import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import {
  Alert, Box, Button, Chip, Grid, LinearProgress, List, ListItemButton, ListItemIcon, ListItemText, Paper, Skeleton, Typography,
} from "@mui/material";
import AddIcon from "@mui/icons-material/Add";
import AccessTimeIcon from "@mui/icons-material/AccessTime";
import CheckCircleIcon from "@mui/icons-material/CheckCircle";
import ChevronRightIcon from "@mui/icons-material/ChevronRight";
import EventAvailableIcon from "@mui/icons-material/EventAvailable";
import EventBusyIcon from "@mui/icons-material/EventBusy";
import GroupIcon from "@mui/icons-material/Group";
import PlayCircleIcon from "@mui/icons-material/PlayCircle";
import RadioButtonUncheckedIcon from "@mui/icons-material/RadioButtonUnchecked";

import { KpiSparkCard } from "@/components/dashboard";
import { usePermission } from "@/auth/permissions";
import { hrStatisticsApi } from "@/modules/hr/api";
import { hrOverviewApi, hrReportsApi, type HROverview } from "@/modules/hr/core-api";

const monthName = (month: number, year: number) => new Date(year, month - 1, 1).toLocaleDateString("en", { month: "long", year: "numeric" });
const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
const people = (n: number) => count(n, "employee", "employees");

function Card({ title, extra, children }: { title: string; extra?: ReactNode; children: ReactNode }) {
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Box sx={{ display: "flex", alignItems: "center", gap: 1, mb: 1 }}>
        <Typography variant="subtitle1" component="h2" fontWeight={600} sx={{ flex: 1 }}>{title}</Typography>
        {extra}
      </Box>
      {children}
    </Paper>
  );
}

type StepState = "done" | "now" | "later";
const STEP_ICON: Record<StepState, ReactNode> = {
  done: <CheckCircleIcon fontSize="small" color="success" titleAccess="Done" />,
  now: <PlayCircleIcon fontSize="small" color="primary" titleAccess="Next" />,
  later: <RadioButtonUncheckedIcon fontSize="small" color="disabled" titleAccess="To do" />,
};

function Step({ state, text, hint, onClick }: { state: StepState; text: string; hint?: string; onClick?: () => void }) {
  return (
    <ListItemButton dense disabled={!onClick} onClick={onClick} sx={{ borderRadius: 1, "&.Mui-disabled": { opacity: 1 } }}>
      <ListItemIcon sx={{ minWidth: 34 }}>{STEP_ICON[state]}</ListItemIcon>
      <ListItemText primary={text} secondary={hint}
        primaryTypographyProps={{ variant: "body2", fontWeight: state === "now" ? 600 : 400, color: state === "done" ? "text.secondary" : "text.primary" }}
        secondaryTypographyProps={{ variant: "caption" }} />
      {onClick && <ChevronRightIcon fontSize="small" color="action" />}
    </ListItemButton>
  );
}

// ─── This month's payroll ────────────────────────────────────────────────────

/** Index (in `steps` below) of the step to do next, by batch status. */
const NEXT_STEP: Record<string, number> = { draft: 3, pending_approval: 4, approved: 5, salary_paid: 6, statutory_paid: 7, completed: 8 };

function PayrollCard({ data }: { data: HROverview["payroll"] }) {
  const navigate = useNavigate();
  const canAttendance = usePermission("attendance", "view");
  const canLoans = usePermission("deductions", "view");
  const canProcess = usePermission("payroll_processing", "view");
  const canApprove = usePermission("payroll_approvals", "view");
  const toRun = canProcess ? "/hr/payroll-processing" : undefined;
  const steps: { text: string; hint?: string; to?: string }[] = [
    { text: "Check attendance and leave", hint: "Overtime, late minutes and no-pay come from here", to: canAttendance ? "/hr/attendance" : undefined },
    { text: "Enter loans, advances and deductions", to: canLoans ? "/hr/loans" : undefined },
    { text: "Run payroll", hint: "Calculates every salary with EPF, ETF and tax", to: toRun },
    { text: "Check the figures and submit", to: toRun },
    { text: "Approve", hint: "By someone other than the person who ran it", to: canApprove ? "/hr/approvals/payroll-approvals" : undefined },
    { text: "Pay the salaries", to: toRun },
    { text: "Pay EPF / ETF", to: toRun },
    { text: "Close the month", to: toRun },
  ];
  // nothing records that attendance or loans were checked, so before the run the first step is simply "next"
  const next = data.current ? NEXT_STEP[data.current.status] ?? 3 : 0;
  return (
    <Card title={`Payroll for ${monthName(data.month, data.year)}`} extra={data.current && <Chip size="small" variant="outlined" label={data.current.batch_no} />}>
      {data.unfinished && (
        <Alert severity="warning" sx={{ mb: 1 }} action={toRun && <Button size="small" color="inherit" onClick={() => navigate(toRun)}>Open</Button>}>
          {monthName(data.unfinished.month, data.unfinished.year)} payroll ({data.unfinished.batch_no}) is not finished.
        </Alert>
      )}
      <List dense disablePadding>
        {steps.map(({ text, hint, to }, i) => (
          <Step key={text} state={i < next ? "done" : i === next ? "now" : "later"} text={`${i + 1}. ${text}`} hint={hint} onClick={to ? () => navigate(to) : undefined} />
        ))}
      </List>
    </Card>
  );
}

// ─── Setup checklist ─────────────────────────────────────────────────────────

function SetupCard({ data }: { data: HROverview }) {
  const navigate = useNavigate();
  const canSetup = usePermission("hr_setup", "view");
  const canEmployees = usePermission("employees", "view");
  const { setup, missing, today } = data;
  const setupTab = (tab: string) => (canSetup ? `/hr/setup?tab=${tab}` : undefined);
  const gap = (what: string) => (canEmployees ? `/hr/employees?missing=${what}` : undefined);
  const left = (n: number, why = "") => (n ? `${people(n)} left${why}` : undefined);
  const items: { text: string; done: boolean; hint?: string; to?: string }[] = [
    { text: "Create departments", done: setup.departments > 0, to: setupTab("departments") },
    { text: "Create designations (job titles)", done: setup.designations > 0, to: setupTab("designations") },
    { text: "Set the working hours (shifts)", done: setup.shifts > 0, to: setupTab("shifts") },
    { text: `Enter the ${today.date.slice(0, 4)} holidays`, done: setup.holidays_this_year > 0, to: setupTab("holidays") },
    { text: "Check the leave types", done: setup.leave_types > 0, to: setupTab("leave") },
    { text: "Add employees", done: today.employees > 0, to: canEmployees ? "/hr/employees" : undefined },
    { text: "Put every employee in a department", done: missing.department === 0, hint: left(missing.department), to: gap("department") },
    { text: "Give every employee a designation", done: missing.designation === 0, hint: left(missing.designation), to: gap("designation") },
    { text: "Set every employee's salary", done: missing.salary === 0, hint: left(missing.salary, ". The payroll run skips them"), to: gap("salary") },
    { text: "Enter bank accounts", done: missing.bank === 0, hint: left(missing.bank, ". The bank file has no account for them"), to: gap("bank") },
  ];
  const done = items.filter((i) => i.done).length;
  const first = items.findIndex((i) => !i.done);
  if (first === -1) return null;
  return (
    <Card title="Getting started with HR" extra={<Typography variant="body2" color="text.secondary">{done} of {items.length} done</Typography>}>
      <LinearProgress variant="determinate" value={(done / items.length) * 100} sx={{ height: 6, borderRadius: 3, mb: 1 }} aria-label="HR setup progress" />
      <List dense disablePadding>
        {items.map(({ text, done: isDone, hint, to }, i) => (
          <Step key={text} state={isDone ? "done" : i === first ? "now" : "later"} text={text} hint={hint} onClick={to ? () => navigate(to) : undefined} />
        ))}
      </List>
    </Card>
  );
}

// ─── Needs your attention ────────────────────────────────────────────────────

function AttentionCard({ data }: { data: HROverview }) {
  const navigate = useNavigate();
  const canLeave = usePermission("leave_approvals", "view");
  const canClaims = usePermission("reimbursement_approvals", "view");
  const canPayroll = usePermission("payroll_approvals", "view");
  const canReports = usePermission("hr_reports", "view");
  const canSetup = usePermission("hr_setup", "view");
  const canEmployees = usePermission("employees", "view");
  const { data: stats } = useQuery({ queryKey: ["hr-statistics"], queryFn: () => hrStatisticsApi.getStatistics(), refetchOnMount: "always" });
  const { data: exp } = useQuery({ queryKey: ["hr", "report", "expiring", 30], queryFn: () => hrReportsApi.expiring(30), enabled: canReports });

  const items: { text: string; to: string }[] = [];
  if (canLeave && stats?.pending_leaves) items.push({ text: `${count(stats.pending_leaves, "leave request is", "leave requests are")} waiting for approval`, to: "/hr/approvals/leave-approvals" });
  if (canClaims && stats?.pending_reimbursements) items.push({ text: `${count(stats.pending_reimbursements, "claim is", "claims are")} waiting for approval`, to: "/hr/approvals/reimbursement-approvals" });
  const waiting = [data.payroll.current, data.payroll.unfinished].find((b) => b?.status === "pending_approval");
  if (canPayroll && waiting) items.push({ text: `${monthName(waiting.month, waiting.year)} payroll is waiting for approval`, to: "/hr/approvals/payroll-approvals" });
  const [year, month] = data.today.date.split("-").map(Number);
  if (canSetup && month >= 10 && data.setup.holidays_next_year === 0) items.push({ text: `Enter the ${year + 1} holidays before January`, to: "/hr/setup?tab=holidays" });
  [
    ...(exp?.contracts ?? []).map((r) => ({ ...r, what: "contract ends" })),
    ...(exp?.probation ?? []).map((r) => ({ ...r, what: "probation ends" })),
    ...(exp?.documents ?? []).map((r) => ({ ...r, what: `${r.title ?? "document"} expires` })),
  ].sort((a, b) => a.days_left - b.days_left).slice(0, 5).forEach((r) => items.push({
    text: `${r.name ?? r.employee_id}: ${r.what} ${r.days_left < 0 ? "(overdue)" : r.days_left === 0 ? "today" : `in ${count(r.days_left, "day", "days")}`}`,
    to: canEmployees ? `/hr/employees?id=${r.employee_pk}` : "/hr/reports",
  }));

  return (
    <Card title="Needs your attention">
      {items.length === 0 ? (
        <Typography variant="body2" color="text.secondary">Nothing is waiting for you.</Typography>
      ) : (
        <List dense disablePadding>
          {items.map((i) => (
            <ListItemButton key={i.text} dense onClick={() => navigate(i.to)} sx={{ borderRadius: 1 }}>
              <ListItemText primary={i.text} primaryTypographyProps={{ variant: "body2" }} />
              <ChevronRightIcon fontSize="small" color="action" />
            </ListItemButton>
          ))}
        </List>
      )}
    </Card>
  );
}

// ─── People ──────────────────────────────────────────────────────────────────

function PeopleCards() {
  const navigate = useNavigate();
  const { data: head } = useQuery({ queryKey: ["hr", "report", "headcount"], queryFn: hrReportsApi.headcount });
  const { data: bdays } = useQuery({ queryKey: ["hr", "report", "birthdays", 14], queryFn: () => hrReportsApi.birthdays(14) });
  const fmt = (d: string) => new Date(`${d}T00:00:00`).toLocaleDateString("en", { month: "short", day: "numeric" });
  return (
    <>
      <Grid item xs={12} md={6}>
        <Card title="Employees by department" extra={<Button size="small" sx={{ textTransform: "none" }} onClick={() => navigate("/hr/reports")}>All reports</Button>}>
          {(head?.by_department ?? []).slice(0, 6).map((r) => (
            <Box key={String(r.key)} sx={{ display: "flex", justifyContent: "space-between", py: 0.25 }}>
              <Typography variant="body2">{r.key === null ? "No department yet" : r.label}</Typography><Typography variant="body2" fontWeight={600}>{r.count}</Typography>
            </Box>
          ))}
          {head && head.by_department.length === 0 && <Typography variant="body2" color="text.secondary">No employees yet.</Typography>}
        </Card>
      </Grid>
      <Grid item xs={12} md={6}>
        <Card title="Birthdays in the next 14 days">
          {(bdays ?? []).slice(0, 6).map((r) => (
            <Box key={r.employee_pk} sx={{ display: "flex", justifyContent: "space-between", py: 0.25 }}>
              <Typography variant="body2">{r.name}</Typography>
              <Typography variant="body2" color={r.days_to_go === 0 ? "primary" : "text.secondary"}>{r.days_to_go === 0 ? "Today" : fmt(r.date)}</Typography>
            </Box>
          ))}
          {bdays && bdays.length === 0 && <Typography variant="body2" color="text.secondary">No birthdays coming up.</Typography>}
        </Card>
      </Grid>
    </>
  );
}

// ─── Page ────────────────────────────────────────────────────────────────────

export default function HRDashboard() {
  const navigate = useNavigate();
  const canReports = usePermission("hr_reports", "view");
  const canAddEmployee = usePermission("employees", "create");
  const canEmployees = usePermission("employees", "view");
  const canAttendance = usePermission("attendance", "view");
  const canLeaves = usePermission("leaves", "view");
  const { data, isError, refetch } = useQuery({ queryKey: ["hr", "overview"], queryFn: hrOverviewApi.get, refetchOnMount: "always" });

  const go = (allowed: boolean, path: string) => (allowed ? () => navigate(path) : undefined);
  const kpis = data && [
    { title: "Employees", value: data.today.employees, icon: <GroupIcon />, color: "primary" as const, onClick: go(canEmployees, "/hr/employees") },
    { title: "Present today", value: data.today.present, icon: <AccessTimeIcon />, color: "success" as const, onClick: go(canAttendance, "/hr/attendance") },
    { title: "On leave today", value: data.today.on_leave, icon: <EventAvailableIcon />, color: "info" as const, onClick: go(canLeaves, "/hr/leaves") },
    { title: "Not marked today", value: data.today.not_marked, icon: <EventBusyIcon />, color: "warning" as const, onClick: go(canAttendance, "/hr/attendance") },
  ];

  return (
    <Box sx={{ p: { xs: 1, md: 1.5 }, height: "100%", overflow: "auto" }}>
      <Box sx={{ display: "flex", alignItems: "center", gap: 1, flexWrap: "wrap", mb: 2 }}>
        <Box sx={{ flex: 1, minWidth: 220 }}>
          <Typography variant="h5" component="h1" fontWeight={700}>Human Resources</Typography>
          <Typography variant="body2" color="text.secondary">Employees, attendance, leave and payroll</Typography>
        </Box>
        {canAddEmployee && <Button size="small" variant="contained" startIcon={<AddIcon />} onClick={() => navigate("/hr/employees?new=1")}>Add Employee</Button>}
      </Box>

      {isError && (
        <Alert severity="error" sx={{ mb: 2 }} action={<Button size="small" color="inherit" onClick={() => refetch()}>Try again</Button>}>
          The HR figures could not be loaded.
        </Alert>
      )}
      {!data && !isError && <Skeleton variant="rounded" height={360} />}
      {data && kpis && (
        <Grid container spacing={2}>
          {kpis.map((k) => <Grid item xs={6} md={3} key={k.title}><KpiSparkCard {...k} /></Grid>)}
          <Grid item xs={12} md={6} sx={{ display: "flex", flexDirection: "column", gap: 2 }}>
            <AttentionCard data={data} />
            <PayrollCard data={data.payroll} />
          </Grid>
          <Grid item xs={12} md={6}><SetupCard data={data} /></Grid>
          {canReports && <PeopleCards />}
        </Grid>
      )}
    </Box>
  );
}
