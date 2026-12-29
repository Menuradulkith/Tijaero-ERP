/**
 * SalaryProfilesPage — Browse table + single-record detail toggle for employee salary profiles.
 */
import { useCallback, useEffect, useMemo, useRef } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Box, Button, IconButton, MenuItem, TextField, Tooltip, Typography } from "@mui/material";
import PersonIcon from "@mui/icons-material/Person";
import AddIcon from "@mui/icons-material/Add";
import ArrowBackIcon from "@mui/icons-material/ArrowBack";
import OpenInNewIcon from "@mui/icons-material/OpenInNew";
import type { GridRenderCellParams } from "@mui/x-data-grid";

import {
  ActionToolbar,
  DetailPanelHeader,
  EmptyState,
  FormSection,
  MasterDetailLayout,
  TConfirmDialog,
  TDataGrid,
  type TDataGridColumn,
  TDetailSkeleton,
  fmtLKR,
  handleApiError,
  showErrorToast,
  showSuccessToast,
  useMasterDetailState,
  useTConfirmDialog,
  TSearchField,
  TSearchBar,
} from "@/components/tijaero";
import { usePermission } from "@/auth/permissions";
import EmployeeSelect from "@/modules/hr/components/EmployeeSelect";
import { useEmployeeOptions } from "@/modules/hr/hooks";
import type { EmployeeListItem } from "@/modules/hr/core-api";
import { salaryProfilesApi } from "@/modules/hr/api";
import { formatDate, formatDateTimeReadable } from "@/utils/formatters";
import type { EmployeeSalaryProfile, EmployeeSalaryProfileCreate, SalaryRevisionReason } from "@/modules/hr/types";
import AllowancesEditor from "@/modules/hr/components/AllowancesEditor";
import SalaryHistory from "@/modules/hr/components/SalaryHistory";

const REASONS: { value: SalaryRevisionReason; label: string }[] = [
  { value: "increment", label: "Increment" },
  { value: "promotion", label: "Promotion" },
  { value: "adjustment", label: "Adjustment / correction" },
  { value: "joining", label: "Joining" },
];

const INITIAL_FORM: EmployeeSalaryProfileCreate = {
  employee_id: "",
  basic_salary: 0,
  allowances: [],
  designation: "",
  department: "",
  effective_from_date: "",
  benefits: "",
  revision_reason: "joining",
  revision_remarks: "",
};

export default function SalaryProfilesPage() {
  const qc = useQueryClient();
  const canCreate = usePermission("salary_profiles", "create");
  const canUpdate = usePermission("salary_profiles", "update");
  const canDelete = usePermission("salary_profiles", "delete");

  const {
    searchQuery, setSearchQuery,
    selectedItem, setSelectedItem, isEditing, isCreating,
    setIsCreating, setIsEditing,
    formData, setFormData,
    handleSelectItem, handleNew, handleCancel: baseCancel, handleStartEdit, openItem,
  } = useMasterDetailState<EmployeeSalaryProfile, EmployeeSalaryProfileCreate>({
    initialFormData: INITIAL_FORM,
    resetFormFromItem: (p) => ({
      employee_id: p.employee_id,
      basic_salary: Number(p.basic_salary),
      allowances: (p.allowances || []).map((a) => ({ ...a, amount: Number(a.amount) })),
      designation: p.designation || "",
      department: p.department || "",
      effective_from_date: p.effective_from_date || "",
      benefits: p.benefits || "",
      revision_reason: "increment",
      revision_remarks: "",
    }),
    defaultSortField: "created_desc",
  });

  const { data: profiles, isLoading, refetch } = useQuery({
    queryKey: ["salary-profiles"],
    queryFn: () => salaryProfilesApi.getAll(),
  });

  // the employee's own designation and department are the starting point
  const pickEmployee = useCallback((code: string, emp: EmployeeListItem | null) => {
    setFormData((f) => ({
      ...f, employee_id: code, designation: emp?.designation_name || "", department: emp?.department_name || "",
      effective_from_date: f.effective_from_date || emp?.date_of_joining || "",
    }));
  }, [setFormData]);

  // /hr/salary-profiles?employee=CODE (from the employee record): open that salary, or start one
  const [params, setParams] = useSearchParams();
  const wanted = params.get("employee");
  const { data: employees, isError: noEmployeeList } = useEmployeeOptions();
  useEffect(() => {
    if (!wanted || !profiles || (!employees && !noEmployeeList)) return;
    setParams({}, { replace: true });
    const existing = profiles.find((p) => p.employee_id === wanted);
    if (existing) openItem(existing);
    else if (canCreate) handleNew().then((ok) => { if (ok) pickEmployee(wanted, employees?.find((e) => e.employee_id === wanted) ?? null); });
  }, [wanted, profiles, employees, noEmployeeList, canCreate, setParams, openItem, handleNew, pickEmployee]);

  const filtered = useMemo(() => {
    const q = searchQuery.toLowerCase();
    const list = (profiles || []).filter(
      (p) => !q || p.employee_id.toLowerCase().includes(q) || (p.employee_name || "").toLowerCase().includes(q) || (p.designation || "").toLowerCase().includes(q) || (p.department || "").toLowerCase().includes(q)
    );
    // Fixed default order (newest first) — the browse table's own
    // column-header sort takes over from here.
    list.sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
    return list;
  }, [profiles, searchQuery]);

  const createMut = useMutation({
    mutationFn: (d: EmployeeSalaryProfileCreate) => salaryProfilesApi.create(d),
    onSuccess: (rec) => {
      qc.invalidateQueries({ queryKey: ["salary-profiles"] });
      showSuccessToast("Salary profile created");
      setIsCreating(false); setIsEditing(false);
      setTimeout(() => handleSelectItem(rec), 0);
    },
    onError: (e) => showErrorToast(handleApiError(e, "Failed to create profile")),
  });

  const updateMut = useMutation({
    mutationFn: ({ id, data }: { id: number; data: EmployeeSalaryProfileCreate }) => salaryProfilesApi.update(id, data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["salary-profiles"] });
      qc.invalidateQueries({ queryKey: ["salary-revisions"] });
      showSuccessToast("Salary profile updated");
      setIsEditing(false);
    },
    onError: (e) => showErrorToast(handleApiError(e, "Failed to update profile")),
  });

  const deleteMut = useMutation({
    mutationFn: (id: number) => salaryProfilesApi.delete(id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["salary-profiles"] });
      showSuccessToast("Salary profile deleted");
      // Return to the browse table rather than the hook's default handleCancel,
      // which would try to re-select an item from the (now stale) filtered list.
      setSelectedItem(null);
    },
    onError: (e) => showErrorToast(handleApiError(e, "Failed to delete profile")),
  });

  const confirmDialog = useTConfirmDialog();

  const savingRef = useRef(false);   // blocks a second click before the first save has settled
  const handleSave = useCallback(() => {
    if (savingRef.current) return;
    const done = { onSettled: () => { savingRef.current = false; } };
    if (isCreating) { savingRef.current = true; createMut.mutate(formData, done); }
    else if (selectedItem) { savingRef.current = true; updateMut.mutate({ id: selectedItem.id, data: formData }, done); }
  }, [isCreating, selectedItem, formData, createMut, updateMut]);

  const handleDelete = useCallback(async () => {
    if (!selectedItem) return;
    const ok = await confirmDialog.confirm({ title: "Delete Profile", message: "Delete this salary profile?", confirmText: "Delete", confirmColor: "error" });
    if (ok) deleteMut.mutate(selectedItem.id);
  }, [selectedItem, deleteMut, confirmDialog]);

  const allowancesValid = (formData.allowances || []).every((a) => a.name.trim() && Number(a.amount) > 0);
  const isFormValid = !!formData.employee_id && formData.basic_salary > 0 && allowancesValid;
  const isSaving = createMut.isPending || updateMut.isPending;
  const isDisabled = !isEditing && !isCreating;

  const allowanceTotal = (formData.allowances || []).reduce((s, a) => s + (Number(a.amount) || 0), 0);
  const epfEarnings = formData.basic_salary
    + (formData.allowances || []).filter((a) => a.epf_liable).reduce((s, a) => s + (Number(a.amount) || 0), 0);
  const totalSalary = formData.basic_salary + allowanceTotal;

  // Cancelling a brand-new record returns to the browse table (the hook's
  // default handleCancel would instead auto-select the first item, which made
  // sense for the old always-visible detail panel but not here). Cancelling
  // an edit of an existing record still just reverts its form.
  const handleCancelProfile = useCallback(() => {
    if (isCreating) {
      setIsCreating(false);
      setIsEditing(false);
      setSelectedItem(null);
    } else {
      baseCancel(filtered);
    }
  }, [isCreating, filtered, baseCancel, setIsCreating, setIsEditing, setSelectedItem]);

  // Returns to the browse table from the detail view.
  const handleBackToProfiles = useCallback(() => {
    setSelectedItem(null);
    if (isCreating) {
      setIsCreating(false);
      setIsEditing(false);
    }
  }, [isCreating, setSelectedItem, setIsCreating, setIsEditing]);

  // Whether we're showing a single profile's detail view (selected or being
  // created) instead of the browse table.
  const isDetailMode = !!selectedItem || isCreating;

  const columns: TDataGridColumn<EmployeeSalaryProfile>[] = useMemo(
    () => [
      {
        field: "employee_id",
        header: "Employee",
        flex: 1,
        minWidth: 160,
        renderCell: (params: GridRenderCellParams<EmployeeSalaryProfile>) => params.row.employee_name || params.row.employee_id,
      },
      {
        field: "basic_salary",
        header: "Basic Salary",
        width: 140,
        align: "right",
        headerAlign: "right",
        renderCell: (params: GridRenderCellParams<EmployeeSalaryProfile>) => fmtLKR(params.row.basic_salary),
      },
      {
        field: "allowances_total",
        header: "Allowances",
        width: 140,
        align: "right",
        headerAlign: "right",
        renderCell: (params: GridRenderCellParams<EmployeeSalaryProfile>) => fmtLKR(params.row.allowances_total || 0),
      },
      {
        field: "epf_earnings",
        header: "EPF Earnings",
        width: 140,
        align: "right",
        headerAlign: "right",
        renderCell: (params: GridRenderCellParams<EmployeeSalaryProfile>) => fmtLKR(params.row.epf_earnings || params.row.basic_salary),
      },
      {
        field: "effective_from_date",
        header: "Effective Date",
        width: 140,
        renderCell: (params: GridRenderCellParams<EmployeeSalaryProfile>) =>
          formatDate(params.row.effective_from_date) || "-",
      },
      {
        field: "designation",
        header: "Designation",
        flex: 1,
        minWidth: 150,
        renderCell: (params: GridRenderCellParams<EmployeeSalaryProfile>) =>
          [params.row.designation, params.row.department].filter(Boolean).join(" • ") || "-",
      },
      {
        field: "view",
        header: "",
        width: 56,
        sortable: false,
        align: "center",
        headerAlign: "center",
        renderCell: (params: GridRenderCellParams<EmployeeSalaryProfile>) => (
          <Tooltip title="Open">
            <IconButton
              size="small"
              onClick={(e) => {
                e.stopPropagation();
                handleSelectItem(params.row);
              }}
            >
              <OpenInNewIcon fontSize="small" color="action" />
            </IconButton>
          </Tooltip>
        ),
      },
    ],
    [handleSelectItem]
  );

  // Browse mode: a full-width table of every salary profile. Sorting is
  // done per-column via the grid's own column header menu.
  const tablePanel = (
    <Box sx={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
      <Box sx={{ flex: 1, overflow: "hidden", display: "flex" }}>
        <TDataGrid<EmployeeSalaryProfile>
          rows={filtered}
          columns={columns}
          loading={isLoading}
          onRowClick={(row) => handleSelectItem(row)}
          pageSizeOptions={[10, 25, 50, 100]}
          pageSize={25}
          emptyMessage="No salary profiles found"
          autoHeight={false}
          height="100%"
        />
      </Box>
    </Box>
  );

  // Detail mode: the existing detail content, unchanged, shown full-width.
  const detailContent = (
    <Box sx={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
      <DetailPanelHeader
        breadcrumbs={[{ label: "HR", href: "/hr" }, { label: "Salary Profiles", href: "/hr/salary-profiles" },
          ...(selectedItem || isCreating ? [{ label: isCreating ? "New Profile" : selectedItem?.employee_name || selectedItem?.employee_id || "" }] : [])]}
        title={selectedItem ? `${selectedItem.employee_name || selectedItem.employee_id}${selectedItem.designation ? " • " + selectedItem.designation : ""}` : ""}
        titleIcon={<PersonIcon color="primary" />}
        isCreating={isCreating} createTitle="New Salary Profile" noSelectionTitle="Select a Salary Profile"
      />
      <ActionToolbar canCreate={canCreate} canUpdate={canUpdate} canDelete={canDelete} hasSelectedItem={!!selectedItem}
        isCreating={isCreating} isEditing={isEditing} isSaving={isSaving} isFormValid={isFormValid}
        onNew={handleNew} onDelete={handleDelete} onSave={handleSave} onCancel={handleCancelProfile} onEdit={handleStartEdit}
      />
      <Box sx={{ flex: 1, overflow: "auto", p: 1.5 }}>
        {!selectedItem && !isCreating ? (
          <EmptyState message="Select a salary profile from the list or create a new one" />
        ) : isLoading && !isCreating ? (
          <TDetailSkeleton sections={3} fieldsPerSection={3} showHeader={false} showToolbar={false} />
        ) : (
          <>
            <FormSection title="Basic Information" columns={3}>
              <EmployeeSelect by="code" value={formData.employee_id} onChange={pickEmployee} disabled={isDisabled || !isCreating} required />
              <TextField label="Designation" size="small" value={formData.designation || ""} onChange={(e) => setFormData({ ...formData, designation: e.target.value })} disabled={isDisabled} />
              <TextField label="Department" size="small" value={formData.department || ""} onChange={(e) => setFormData({ ...formData, department: e.target.value })} disabled={isDisabled} />
              <TextField label="Effective From" size="small" type="date" value={formData.effective_from_date || ""} onChange={(e) => setFormData({ ...formData, effective_from_date: e.target.value })} disabled={isDisabled} InputLabelProps={{ shrink: true }} />
              <Box sx={{ gridColumn: "1 / -1" }}>
                <TextField label="Benefits" size="small" value={formData.benefits || ""} onChange={(e) => setFormData({ ...formData, benefits: e.target.value })} disabled={isDisabled} fullWidth multiline rows={2} />
              </Box>
            </FormSection>

            <FormSection title="Salary Breakdown" columns={1}>
              <TextField label="Basic Salary" size="small" type="number" value={Number(formData.basic_salary) || ""} onChange={(e) => setFormData({ ...formData, basic_salary: parseFloat(e.target.value) || 0 })} disabled={isDisabled} required inputProps={{ step: "0.01" }} sx={{ maxWidth: 240 }} />
              <AllowancesEditor value={formData.allowances || []} onChange={(rows) => setFormData({ ...formData, allowances: rows })} disabled={isDisabled} />
            </FormSection>

            <FormSection title="Totals" columns={3}>
              <Box>
                <Typography variant="caption" color="text.secondary">Total Monthly Salary</Typography>
                <Typography variant="h6" fontWeight={700} color="success.main">{fmtLKR(totalSalary)}</Typography>
              </Box>
              <Box>
                <Typography variant="caption" color="text.secondary">EPF / ETF Earnings</Typography>
                <Typography variant="h6" fontWeight={600}>{fmtLKR(epfEarnings)}</Typography>
              </Box>
              <Box>
                <Typography variant="caption" color="text.secondary">Employee EPF 8% (approx.)</Typography>
                <Typography variant="h6" fontWeight={600}>{fmtLKR(Math.round(epfEarnings * 8) / 100)}</Typography>
              </Box>
            </FormSection>

            {(isCreating || isEditing) && (
              <FormSection title="Why is the salary changing?" columns={2}>
                <TextField select label="Reason" size="small" value={formData.revision_reason || "adjustment"}
                  onChange={(e) => setFormData({ ...formData, revision_reason: e.target.value as SalaryRevisionReason })}
                  helperText="A pay change with a new Effective From date is kept in the salary history">
                  {REASONS.map((r) => <MenuItem key={r.value} value={r.value}>{r.label}</MenuItem>)}
                </TextField>
                <TextField label="Remarks" size="small" value={formData.revision_remarks || ""}
                  onChange={(e) => setFormData({ ...formData, revision_remarks: e.target.value })} />
              </FormSection>
            )}

            {selectedItem && !isCreating && (
              <FormSection title="Salary History" columns={1}>
                <SalaryHistory employeeId={selectedItem.employee_id} canDelete={canUpdate && !isEditing} />
              </FormSection>
            )}

            {selectedItem && !isCreating && !isEditing && (
              <FormSection title="Record Info" columns={2}>
                <Box><Typography variant="caption" color="text.secondary">Created</Typography><Typography variant="body2">{formatDateTimeReadable(selectedItem.created_at) || "-"}</Typography></Box>
                <Box><Typography variant="caption" color="text.secondary">Last Modified</Typography><Typography variant="body2">{formatDateTimeReadable(selectedItem.updated_at) || "-"}</Typography></Box>
              </FormSection>
            )}
          </>
        )}
      </Box>
    </Box>
  );

  return (
    <>
      <MasterDetailLayout
        title="Salary Profiles"
        titleSlot={
          isDetailMode ? (
            <Button
              size="small"
              startIcon={<ArrowBackIcon fontSize="small" />}
              onClick={handleBackToProfiles}
              sx={{ textTransform: "none" }}
              disabled={isSaving}
            >
              Back to Salary Profiles
            </Button>
          ) : (
            <TSearchBar canClear={!!(searchQuery)} onClear={() => setSearchQuery("")}>
              <TSearchField label="Search employee, designation" value={searchQuery} onChange={setSearchQuery} />
            </TSearchBar>
          )
        }
        headerActions={
          !isDetailMode && canCreate ? (
            <Button variant="contained" size="small" startIcon={<AddIcon />} onClick={handleNew} sx={{ mr: 1 }}>
              Add Salary Profile
            </Button>
          ) : undefined
        }
        onRefresh={refetch}
        isLoading={isLoading}
      >
        {isDetailMode ? detailContent : tablePanel}
      </MasterDetailLayout>
      <TConfirmDialog {...confirmDialog.dialogProps} />
    </>
  );
}
