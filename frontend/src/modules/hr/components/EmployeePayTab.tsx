/**
 * EmployeePayTab — salary, loans and recent payslips of one employee, on the employee record.
 */
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { isAxiosError } from "axios";
import { Alert, Box, Button, LinearProgress, Table, TableBody, TableCell, TableHead, TableRow, Typography } from "@mui/material";

import { fmtLKR, FormSection, TStatusChip } from "@/components/tijaero";
import { usePermission } from "@/auth/permissions";
import { loansApi, payrollApi, salaryProfilesApi } from "@/modules/hr/api";
import SalaryHistory from "@/modules/hr/components/SalaryHistory";
import type { EmployeeDetail } from "@/modules/hr/core-api";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

const Figure = ({ label, value }: { label: string; value: number }) => (
  <Box>
    <Typography variant="caption" color="text.secondary">{label}</Typography>
    <Typography variant="h6" fontWeight={600}>{fmtLKR(value)}</Typography>
  </Box>
);

export default function EmployeePayTab({ employee }: { employee: EmployeeDetail }) {
  const navigate = useNavigate();
  const canSalary = usePermission("salary_profiles", "view");
  const canAddSalary = usePermission("salary_profiles", "create");
  const canEditSalary = usePermission("salary_profiles", "update");
  const canLoans = usePermission("deductions", "view");
  const canPayslips = usePermission("payroll", "view");
  const code = employee.employee_id;

  const profile = useQuery({
    queryKey: ["salary-profiles", "employee", code],
    // no profile yet is an answer here, not an error
    queryFn: () => salaryProfilesApi.getByEmployeeId(code).catch((e) => { if (isAxiosError(e) && e.response?.status === 404) return null; throw e; }),
    enabled: canSalary,
  });
  const loans = useQuery({ queryKey: ["hr-loans", "employee", employee.id], queryFn: () => loansApi.getAll({ employee_pk: employee.id }), enabled: canLoans });
  const payslips = useQuery({ queryKey: ["payroll", "employee", code], queryFn: () => payrollApi.getAll({ employee_id: code, limit: 12 }), enabled: canPayslips });

  const openSalary = () => navigate(`/hr/salary-profiles?employee=${encodeURIComponent(code)}`);
  const activeLoans = (loans.data ?? []).filter((l) => l.status === "active");
  const paid = (payslips.data ?? []).filter((p) => p.status !== "cancelled");

  return (
    <>
      {canSalary && (
        <FormSection title="Monthly salary" columns={1}>
          {profile.isLoading && <LinearProgress />}
          {profile.isError && <Alert severity="error">The salary could not be loaded.</Alert>}
          {profile.data === null && (
            <Alert severity="warning" action={canAddSalary ? <Button color="inherit" size="small" onClick={openSalary}>Set salary</Button> : undefined}>
              No salary is set. This person is left out of the payroll run.
            </Alert>
          )}
          {profile.data && (
            <>
              <Box sx={{ display: "flex", gap: 4, flexWrap: "wrap", alignItems: "center" }}>
                <Figure label="Basic salary" value={Number(profile.data.basic_salary)} />
                <Figure label="Allowances" value={Number(profile.data.allowances_total || 0)} />
                <Figure label="Total" value={Number(profile.data.basic_salary) + Number(profile.data.allowances_total || 0)} />
                <Box sx={{ flex: 1 }} />
                <Button size="small" variant="outlined" sx={{ textTransform: "none" }} onClick={openSalary}>{canEditSalary ? "Change salary" : "Open salary profile"}</Button>
              </Box>
              <SalaryHistory employeeId={code} />
            </>
          )}
        </FormSection>
      )}
      {canLoans && (
        <FormSection title="Loans and advances" columns={1}>
          {loans.isLoading ? <LinearProgress /> : activeLoans.length === 0 ? (
            <Typography variant="body2" color="text.secondary">Nothing to recover.</Typography>
          ) : (
            <Table size="small">
              <TableHead><TableRow><TableCell>No.</TableCell><TableCell align="right">Amount</TableCell><TableCell align="right">Monthly</TableCell><TableCell align="right">Balance</TableCell></TableRow></TableHead>
              <TableBody>
                {activeLoans.map((l) => (
                  <TableRow key={l.id}>
                    <TableCell>{l.loan_no}</TableCell><TableCell align="right">{fmtLKR(l.amount)}</TableCell>
                    <TableCell align="right">{fmtLKR(l.installment_amount)}</TableCell><TableCell align="right"><strong>{fmtLKR(l.balance)}</strong></TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </FormSection>
      )}
      {canPayslips && (
        <FormSection title="Recent payslips" columns={1} isLast>
          {payslips.isLoading ? <LinearProgress /> : paid.length === 0 ? (
            <Typography variant="body2" color="text.secondary">No payroll has been run for this person yet.</Typography>
          ) : (
            <Table size="small">
              <TableHead><TableRow><TableCell>Month</TableCell><TableCell align="right">Gross</TableCell><TableCell align="right">Deductions</TableCell><TableCell align="right">Net pay</TableCell><TableCell>Status</TableCell></TableRow></TableHead>
              <TableBody>
                {paid.map((p) => (
                  <TableRow key={p.id}>
                    <TableCell>{p.payroll_month ? `${MONTHS[p.payroll_month - 1]} ${p.payroll_year}` : "-"}</TableCell>
                    <TableCell align="right">{fmtLKR(p.gross_salary || 0)}</TableCell><TableCell align="right">{fmtLKR(p.total_deductions || 0)}</TableCell>
                    <TableCell align="right"><strong>{fmtLKR(p.net_salary || 0)}</strong></TableCell>
                    <TableCell>{p.status ? <TStatusChip status={p.status} statusMap="payrollRecordStatus" size="small" /> : "-"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </FormSection>
      )}
      {!canSalary && !canLoans && !canPayslips && <Alert severity="info">Pay details are only visible to users with payroll permissions.</Alert>}
    </>
  );
}
