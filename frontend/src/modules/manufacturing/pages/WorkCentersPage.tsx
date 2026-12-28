/**
 * WorkCentersPage - Manufacturing work centers (machines / stations / lines)
 *
 * Master data for routing operations: capacity, efficiency and the labour /
 * overhead rates production orders absorb per hour of booked time. An outside
 * work center is a step another company does (washing, embroidery, lamination);
 * it is costed per unit on the BOM operation instead of by time.
 * Same browse-table -> detail pattern as the purchasing pages.
 */

import { useCurrencyStore } from "@/state/currencyStore";
import AddIcon from "@mui/icons-material/Add";
import ArrowBackIcon from "@mui/icons-material/ArrowBack";
import FactoryIcon from "@mui/icons-material/Factory";
import HistoryIcon from "@mui/icons-material/History";
import OpenInNewIcon from "@mui/icons-material/OpenInNew";
import {
  Autocomplete,
  Box,
  Button,
  FormControlLabel,
  IconButton,
  InputAdornment,
  Switch,
  TextField,
  Tooltip,
  Typography,
} from "@mui/material";
import type { GridRenderCellParams } from "@mui/x-data-grid";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { formatDateTimeReadable } from "@/utils/formatters";

import {
  ActionToolbar,
  DetailPanelHeader,
  EmptyState,
  fmtLKR,
  FormSection,
  MasterDetailLayout,
  TActivityHistoryPanel,
  TBranchFilter,
  TChip,
  TConfirmDialog,
  TDataGrid,
  type TDataGridColumn,
  TRemarkField,
  TStatusChip,
  TStatusFilter,
  useCrudMutation,
  useMasterDetailState,
  useTConfirmDialog,
  TSearchField,
  TSearchBar,
} from "@/components/tijaero";

import { useReferenceData } from "@/hooks";
import { usePermission } from "@/auth/permissions";
import { workCentersApi } from "@/modules/manufacturing/api";
import { WorkCenter, WorkCenterInput } from "@/modules/manufacturing/types";
import { suppliersApi } from "@/modules/purchasing/api";

const INITIAL_FORM_DATA: WorkCenterInput = {
  code: "",
  name: "",
  description: "",
  branch_code: null,
  capacity: 1,
  efficiency_pct: 100,
  working_hours_per_day: 8,
  labor_rate_per_hour: 0,
  overhead_rate_per_hour: 0,
  active: true,
  is_outside: false,
  supplier_id: null,
  default_setup_minutes: null,
  default_move_minutes: null,
  default_workers: null,
  default_outside_unit_cost: null,
};

const ACTIVE_FILTER_OPTIONS = [
  { value: "active", label: "Active" },
  { value: "inactive", label: "Inactive" },
];

const KIND_FILTER_OPTIONS = [
  { value: "inhouse", label: "In-house" },
  { value: "outside", label: "Outside work" },
];

// The BOM defaults are optional: empty stays empty, not 0.
const numberOrNull = (value: string | number | null | undefined) => {
  const n = value == null || value === "" ? NaN : Number(value);
  return isNaN(n) ? null : n;
};
const twoDecimals = (n: number) => Math.abs(n * 100 - Math.round(n * 100)) < 1e-6;
const defaultError = (n: number | null) =>
  n == null ? null : n < 0 ? "0 or more" : !twoDecimals(n) ? "Max 2 decimals" : null;
const workersError = (n: number | null) =>
  n == null || (Number.isInteger(n) && n >= 1 && n <= 1000) ? null : "1 to 1000";

const resetFormFromWorkCenter = (wc: WorkCenter): WorkCenterInput => ({
  code: wc.code,
  name: wc.name,
  description: wc.description || "",
  branch_code: wc.branch_code || null,
  capacity: wc.capacity,
  efficiency_pct: Number(wc.efficiency_pct),
  working_hours_per_day: Number(wc.working_hours_per_day),
  labor_rate_per_hour: Number(wc.labor_rate_per_hour),
  overhead_rate_per_hour: Number(wc.overhead_rate_per_hour),
  active: wc.active,
  is_outside: !!wc.is_outside,
  supplier_id: wc.supplier_id ?? null,
  default_setup_minutes: numberOrNull(wc.default_setup_minutes),
  default_move_minutes: numberOrNull(wc.default_move_minutes),
  default_workers: wc.default_workers ?? null,
  default_outside_unit_cost: numberOrNull(wc.default_outside_unit_cost),
});

// A browse-table row with display values precomputed so the grid's own
// column-header sort orders by what is shown.
type WorkCenterRow = WorkCenter & {
  branch_display: string;
  efficiency_num: number;
  labor_num: number;
  overhead_num: number;
  load_hours: number;
  status_key: string;
  supplier_display: string;
};

const numberOrZero = (value: string) => {
  const n = parseFloat(value);
  return isNaN(n) ? 0 : n;
};

export default function WorkCentersPage() {
  const currencySymbol = useCurrencyStore((s) => s.symbol);
  const queryClient = useQueryClient();
  const confirmDialog = useTConfirmDialog();
  const [touched, setTouched] = useState<Record<string, boolean>>({});
  const handleBlur = (field: string) => setTouched((prev) => ({ ...prev, [field]: true }));

  const [filterStatus, setFilterStatus] = useState<string | null>(null);
  const [filterBranch, setFilterBranch] = useState<string | null>(null);
  const [filterKind, setFilterKind] = useState<string | null>(null);
  const [activityHistoryOpen, setActivityHistoryOpen] = useState(false);

  const {
    searchQuery,
    setSearchQuery,
    selectedItem: selectedWorkCenter,
    setSelectedItem: setSelectedWorkCenter,
    isEditing,
    setIsEditing,
    isCreating,
    setIsCreating,
    formData,
    setFormData,
    handleSelectItem,
    handleNew: handleNewBase,
    handleCancel: handleCancelBase,
    handleStartEdit,
  } = useMasterDetailState<WorkCenter, WorkCenterInput>({
    initialFormData: INITIAL_FORM_DATA,
    resetFormFromItem: resetFormFromWorkCenter,
    defaultSortField: "code",
    confirmUnsavedChanges: () => confirmDialog.confirm({
      title: "Discard Changes",
      message: "You have unsaved changes. Discard them?",
      confirmText: "Discard",
      cancelText: "Keep Editing",
      confirmColor: "warning",
    }),
  });

  const { filteredBranches } = useReferenceData(["branches"]);
  const branches = useMemo(() => filteredBranches || [], [filteredBranches]);

  const { data: workCenters, isLoading, isError: loadFailed } = useQuery({
    queryKey: ["mfg-work-centers"],
    queryFn: () => workCentersApi.getAll(),
  });

  // Keep the open detail in sync with the latest list data (load figures move
  // as orders are released and time is booked).
  useEffect(() => {
    if (!selectedWorkCenter || !workCenters || isEditing) return;
    const fresh = workCenters.find((w) => w.id === selectedWorkCenter.id);
    if (fresh && fresh !== selectedWorkCenter) setSelectedWorkCenter(fresh);
  }, [workCenters]); // eslint-disable-line react-hooks/exhaustive-deps

  // Subcontractors for outside work centers (same lookup as the reorder rules page)
  const { data: suppliers = [] } = useQuery({
    queryKey: ["suppliers", "active"],
    queryFn: () => suppliersApi.getAll({ active: true }),
  });

  const canCreate = usePermission("work_centers", "create");
  const canUpdate = usePermission("work_centers", "update");
  const canDelete = usePermission("work_centers", "delete");

  const getBranchDisplay = useCallback((branchCode?: string | null) => {
    if (!branchCode) return "All branches";
    const branch = branches.find((b) => b.branch_code === branchCode);
    return branch ? `${branch.branch_code} - ${branch.branch_name}` : branchCode;
  }, [branches]);

  const handleClearFilters = useCallback(() => {
    setSearchQuery("");
    setFilterStatus(null);
    setFilterBranch(null);
    setFilterKind(null);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const rows: WorkCenterRow[] = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return (workCenters || [])
      .filter((wc) =>
        !q ||
        wc.code.toLowerCase().includes(q) ||
        wc.name.toLowerCase().includes(q) ||
        (wc.supplier_name || "").toLowerCase().includes(q)
      )
      .filter((wc) => !filterStatus || (filterStatus === "active") === wc.active)
      .filter((wc) => !filterKind || (filterKind === "outside") === !!wc.is_outside)
      .filter((wc) => !filterBranch || !wc.branch_code || wc.branch_code === filterBranch)
      .map((wc) => ({
        ...wc,
        branch_display: getBranchDisplay(wc.branch_code),
        efficiency_num: Number(wc.efficiency_pct),
        labor_num: Number(wc.labor_rate_per_hour),
        overhead_num: Number(wc.overhead_rate_per_hour),
        load_hours: Math.round((Number(wc.open_load_minutes) / 60) * 10) / 10,
        status_key: wc.active ? "active" : "inactive",
        supplier_display: wc.is_outside ? wc.supplier_name || "-" : "",
      }));
  }, [workCenters, searchQuery, filterStatus, filterBranch, filterKind, getBranchDisplay]);

  const afterSave = (saved: WorkCenter) => {
    setIsCreating(false);
    setIsEditing(false);
    setTouched({});
    setTimeout(() => handleSelectItem(saved), 0);
  };

  const createMutation = useCrudMutation({
    mutationFn: workCentersApi.create,
    invalidateQueryKeys: [["mfg-work-centers"], ["work-centers"], ["bom-work-centers"], ["job-cards"]],
    successMessage: "Work center created",
    errorMessage: "Failed to create work center",
    onSuccess: afterSave,
  });

  const updateMutation = useCrudMutation({
    mutationFn: workCentersApi.update,
    invalidateQueryKeys: [["mfg-work-centers"], ["work-centers"], ["bom-work-centers"], ["job-cards"]],
    successMessage: "Work center updated",
    errorMessage: "Failed to update work center",
    onSuccess: afterSave,
  });

  const deleteMutation = useCrudMutation({
    mutationFn: workCentersApi.delete,
    invalidateQueryKeys: [["mfg-work-centers"], ["work-centers"], ["bom-work-centers"], ["job-cards"]],
    successMessage: "Work center deleted",
    errorMessage: "Failed to delete work center",
    onSuccess: () => setSelectedWorkCenter(null),
  });

  // Blocks a second Save click before the first one has settled.
  const savingRef = useRef(false);
  const deletingRef = useRef(false);
  const isSaving = createMutation.isPending || updateMutation.isPending;

  const isFormValid =
    !!formData.code.trim() &&
    !!formData.name.trim() &&
    formData.capacity >= 1 &&
    formData.efficiency_pct >= 1 && formData.efficiency_pct <= 300 &&
    formData.working_hours_per_day > 0 && formData.working_hours_per_day <= 24 &&
    formData.labor_rate_per_hour >= 0 &&
    formData.overhead_rate_per_hour >= 0 &&
    !defaultError(formData.default_setup_minutes) &&
    !defaultError(formData.default_move_minutes) &&
    !workersError(formData.default_workers) &&
    (!formData.is_outside || !defaultError(formData.default_outside_unit_cost));

  const handleSave = useCallback(() => {
    if (savingRef.current) return;
    const payload: WorkCenterInput = {
      ...formData,
      code: formData.code.trim(),
      name: formData.name.trim(),
      description: formData.description?.trim() || null,
      branch_code: formData.branch_code || null,
      // A supplier only belongs to an outside work center
      supplier_id: formData.is_outside ? formData.supplier_id || null : null,
      default_outside_unit_cost: formData.is_outside ? formData.default_outside_unit_cost : null,
    };
    savingRef.current = true;
    const settle = { onSettled: () => { savingRef.current = false; } };
    if (isCreating) {
      createMutation.mutate(payload, settle);
    } else if (selectedWorkCenter) {
      updateMutation.mutate({ id: selectedWorkCenter.id, data: payload }, settle);
    } else {
      savingRef.current = false;
    }
  }, [formData, isCreating, selectedWorkCenter, createMutation, updateMutation]);

  const handleDelete = useCallback(async () => {
    if (!selectedWorkCenter) return;
    const confirmed = await confirmDialog.confirm({
      title: "Delete Work Center",
      message: `Delete work center "${selectedWorkCenter.code} - ${selectedWorkCenter.name}"? A work center used by a BOM or production order cannot be deleted; deactivate it instead.`,
      confirmText: "Delete",
      confirmColor: "error",
    });
    if (!confirmed || deletingRef.current) return;
    deletingRef.current = true;
    deleteMutation.mutate(selectedWorkCenter.id, { onSettled: () => { deletingRef.current = false; } });
  }, [selectedWorkCenter, confirmDialog, deleteMutation]);

  const handleNew = useCallback(() => {
    handleNewBase();
    setTouched({});
  }, [handleNewBase]);

  // Cancelling out of "New" returns to the browse table rather than opening the first row.
  const handleCancel = useCallback(() => {
    if (isCreating) {
      setIsCreating(false);
      setIsEditing(false);
      setSelectedWorkCenter(null);
    } else {
      handleCancelBase(rows);
    }
    setTouched({});
  }, [isCreating, handleCancelBase, rows, setIsCreating, setIsEditing, setSelectedWorkCenter]);

  const handleBack = useCallback(() => {
    setSelectedWorkCenter(null);
    if (isCreating) {
      setIsCreating(false);
      setIsEditing(false);
    }
  }, [isCreating, setSelectedWorkCenter, setIsCreating, setIsEditing]);

  const isDetailMode = !!selectedWorkCenter || isCreating;
  const readOnly = !isEditing && !isCreating;
  const showError = (field: string) => touched[field] || isCreating;

  const columns: TDataGridColumn<WorkCenterRow>[] = useMemo(
    () => [
      {
        field: "code",
        header: "Code",
        width: 130,
        renderCell: (params: GridRenderCellParams<WorkCenterRow>) => (
          <Typography variant="body2" fontWeight={600}>{params.row.code}</Typography>
        ),
      },
      {
        field: "name",
        header: "Name",
        flex: 1,
        minWidth: 200,
        renderCell: (params: GridRenderCellParams<WorkCenterRow>) => (
          <Box sx={{ display: "flex", alignItems: "center", gap: 1, minWidth: 0 }}>
            <Typography variant="body2" noWrap>{params.row.name}</Typography>
            {params.row.is_outside && <TChip label="Outside" size="small" color="secondary" variant="outlined" />}
          </Box>
        ),
      },
      { field: "supplier_display", header: "Supplier", width: 170 },
      { field: "branch_display", header: "Branch", width: 170 },
      { field: "capacity", header: "Capacity", width: 95, type: "number" },
      {
        field: "efficiency_num",
        header: "Efficiency",
        width: 105,
        align: "right",
        headerAlign: "right",
        renderCell: (params: GridRenderCellParams<WorkCenterRow>) => `${params.row.efficiency_num}%`,
      },
      {
        field: "labor_num",
        header: `Labour/h (${currencySymbol})`,
        width: 130,
        align: "right",
        headerAlign: "right",
        renderCell: (params: GridRenderCellParams<WorkCenterRow>) => (params.row.is_outside ? "-" : fmtLKR(params.row.labor_num)),
      },
      {
        field: "overhead_num",
        header: `Overhead/h (${currencySymbol})`,
        width: 140,
        align: "right",
        headerAlign: "right",
        renderCell: (params: GridRenderCellParams<WorkCenterRow>) => (params.row.is_outside ? "-" : fmtLKR(params.row.overhead_num)),
      },
      {
        field: "load_hours",
        header: "Open Load",
        width: 110,
        align: "right",
        headerAlign: "right",
        renderCell: (params: GridRenderCellParams<WorkCenterRow>) => `${params.row.load_hours} h`,
      },
      { field: "open_operations", header: "Open Ops", width: 95, type: "number" },
      {
        field: "status_key",
        header: "Status",
        width: 110,
        align: "center",
        headerAlign: "center",
        renderCell: (params: GridRenderCellParams<WorkCenterRow>) => (
          <TStatusChip status={params.row.status_key} statusMap="activeInactive" size="small" />
        ),
      },
      {
        field: "view",
        header: "",
        width: 56,
        sortable: false,
        align: "center",
        headerAlign: "center",
        renderCell: (params: GridRenderCellParams<WorkCenterRow>) => (
          <Tooltip title="Open">
            <IconButton size="small" onClick={(e) => { e.stopPropagation(); handleSelectItem(params.row); }}>
              <OpenInNewIcon fontSize="small" color="action" />
            </IconButton>
          </Tooltip>
        ),
      },
    ],
    [currencySymbol, handleSelectItem]
  );

  const tablePanel = (
    <Box sx={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
      <Box sx={{ flex: 1, overflow: "hidden", display: "flex" }}>
        <TDataGrid<WorkCenterRow>
          rows={rows}
          columns={columns}
          loading={isLoading}
          onRowClick={(row) => handleSelectItem(row)}
          pageSizeOptions={[10, 25, 50, 100]}
          pageSize={25}
          emptyMessage={loadFailed ? "Could not load work centers. Use refresh to try again." : "No work centers found"}
          autoHeight={false}
          height="100%"
        />
      </Box>
    </Box>
  );

  // Hourly cost the center charges a production order (labour + overhead).
  const hourlyCost = (Number(formData.labor_rate_per_hour) || 0) + (Number(formData.overhead_rate_per_hour) || 0);
  const capacityMinutesPerDay = (formData.working_hours_per_day || 0) * 60 * (formData.capacity || 0);

  const detailPanel = (
    <Box sx={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
      <DetailPanelHeader
        breadcrumbs={[
          { label: "Manufacturing", href: "/manufacturing" },
          { label: "Work Centers", href: "/manufacturing/work-centers" },
          ...(isDetailMode ? [{ label: isCreating ? "New Work Center" : selectedWorkCenter?.code || "" }] : []),
        ]}
        title={selectedWorkCenter ? `${selectedWorkCenter.code} - ${selectedWorkCenter.name}` : ""}
        titleIcon={<FactoryIcon color="primary" />}
        isCreating={isCreating}
        createTitle="New Work Center"
        noSelectionTitle="Select a Work Center"
        chips={
          selectedWorkCenter && !isCreating
            ? [
                { label: selectedWorkCenter.active ? "Active" : "Inactive", color: selectedWorkCenter.active ? "success" : "default" },
                ...(selectedWorkCenter.is_outside
                  ? [{ label: selectedWorkCenter.supplier_name ? `Outside · ${selectedWorkCenter.supplier_name}` : "Outside work", color: "secondary" as const, variant: "outlined" as const }]
                  : []),
              ]
            : undefined
        }
      />

      <ActionToolbar
        hasSelectedItem={!!selectedWorkCenter}
        isCreating={isCreating}
        isEditing={isEditing}
        isSaving={isSaving}
        isFormValid={isFormValid}
        canCreate={canCreate}
        canUpdate={canUpdate}
        canDelete={canDelete}
        canDuplicate={false}
        onNew={handleNew}
        onEdit={handleStartEdit}
        onSave={handleSave}
        onCancel={handleCancel}
        onDelete={handleDelete}
      />

      <Box sx={{ flex: 1, overflow: "auto", p: 1.5 }}>
        {!isDetailMode ? (
          <EmptyState message="Select a work center from the list or create a new one" />
        ) : (
          <>
            <FormSection title="Work Center" columns={3}>
              <TextField
                label="Code"
                size="small"
                required
                value={formData.code}
                onChange={(e) => setFormData({ ...formData, code: e.target.value })}
                onBlur={() => handleBlur("code")}
                disabled={readOnly}
                inputProps={{ maxLength: 30 }}
                error={showError("code") && !formData.code.trim()}
                helperText={showError("code") && !formData.code.trim() ? "Code is required" : undefined}
              />
              <TextField
                label="Name"
                size="small"
                required
                value={formData.name}
                onChange={(e) => setFormData({ ...formData, name: e.target.value })}
                onBlur={() => handleBlur("name")}
                disabled={readOnly}
                inputProps={{ maxLength: 150 }}
                error={showError("name") && !formData.name.trim()}
                helperText={showError("name") && !formData.name.trim() ? "Name is required" : undefined}
              />
              <Autocomplete
                size="small"
                options={branches}
                getOptionLabel={(b) => `${b.branch_code} - ${b.branch_name}`}
                value={branches.find((b) => b.branch_code === formData.branch_code) || null}
                onChange={(_, b) => setFormData({ ...formData, branch_code: b?.branch_code || null })}
                disabled={readOnly}
                renderInput={(params) => (
                  <TextField {...params} label="Branch" placeholder="All branches"
                    helperText="Leave empty to share the center across branches" />
                )}
              />
              <FormControlLabel
                control={
                  <Switch
                    checked={formData.active}
                    onChange={(e) => setFormData({ ...formData, active: e.target.checked })}
                    disabled={readOnly}
                  />
                }
                label={formData.active ? "Active" : "Inactive"}
              />
            </FormSection>

            <FormSection title="Outside Work" columns={3}>
              <FormControlLabel
                control={
                  <Switch
                    checked={formData.is_outside}
                    onChange={(e) => setFormData({ ...formData, is_outside: e.target.checked })}
                    disabled={readOnly}
                  />
                }
                label="Outside work (another company)"
              />
              <Autocomplete
                size="small"
                options={suppliers}
                getOptionLabel={(sp) => sp.company_name}
                value={suppliers.find((sp) => sp.id === formData.supplier_id) || null}
                onChange={(_, sp) => setFormData({ ...formData, supplier_id: sp?.id ?? null })}
                isOptionEqualToValue={(o, v) => o.id === v.id}
                disabled={readOnly || !formData.is_outside}
                renderInput={(params) => (
                  <TextField
                    {...params}
                    label="Supplier"
                    placeholder={
                      formData.is_outside && formData.supplier_id && !suppliers.some((sp) => sp.id === formData.supplier_id)
                        ? selectedWorkCenter?.supplier_name || undefined
                        : undefined
                    }
                    helperText={formData.is_outside ? "The company that does this step" : "Only for outside work"}
                  />
                )}
              />
              <Typography variant="body2" color="text.secondary" sx={{ alignSelf: "center" }}>
                {formData.is_outside
                  ? "Washing, embroidery, lamination and similar steps done by another company. Costed per unit, not by time. Labour and overhead rates are not used."
                  : "Switch on when another company does this step for you."}
              </Typography>
            </FormSection>

            <FormSection title="Capacity" columns={3}>
              <TextField
                label="Capacity (parallel operations)"
                size="small"
                type="number"
                required
                value={formData.capacity}
                onChange={(e) => setFormData({ ...formData, capacity: Math.floor(numberOrZero(e.target.value)) })}
                disabled={readOnly}
                inputProps={{ min: 1, max: 1000, step: 1 }}
                error={formData.capacity < 1}
                helperText={formData.capacity < 1 ? "At least 1" : formData.is_outside ? undefined : "Machines / stations working at once"}
              />
              <TextField
                label="Efficiency"
                size="small"
                type="number"
                required
                value={formData.efficiency_pct}
                onChange={(e) => setFormData({ ...formData, efficiency_pct: numberOrZero(e.target.value) })}
                disabled={readOnly}
                inputProps={{ min: 1, max: 300, step: 1 }}
                InputProps={{ endAdornment: <InputAdornment position="end">%</InputAdornment> }}
                error={formData.efficiency_pct < 1 || formData.efficiency_pct > 300}
                helperText={formData.is_outside ? undefined : "Planned minutes are divided by this"}
              />
              <TextField
                label="Working Hours / Day"
                size="small"
                type="number"
                required
                value={formData.working_hours_per_day}
                onChange={(e) => setFormData({ ...formData, working_hours_per_day: numberOrZero(e.target.value) })}
                disabled={readOnly}
                inputProps={{ min: 0.5, max: 24, step: 0.5 }}
                error={formData.working_hours_per_day <= 0 || formData.working_hours_per_day > 24}
                helperText={formData.is_outside ? "Used for lead time only" : `${capacityMinutesPerDay.toLocaleString()} capacity minutes per day`}
              />
            </FormSection>

            {formData.is_outside ? (
              <FormSection title="Costing" columns={1}>
                <Typography variant="body2" color="text.secondary">
                  Outside work is costed per unit. Set the supplier&apos;s usual price under BOM Defaults; each BOM can change it.
                </Typography>
              </FormSection>
            ) : (
            <FormSection title="Costing" columns={3}>
              <TextField
                label={`Labour Rate / Hour (${currencySymbol})`}
                size="small"
                type="number"
                value={formData.labor_rate_per_hour}
                onChange={(e) => setFormData({ ...formData, labor_rate_per_hour: numberOrZero(e.target.value) })}
                disabled={readOnly}
                inputProps={{ min: 0, step: 0.01 }}
              />
              <TextField
                label={`Overhead Rate / Hour (${currencySymbol})`}
                size="small"
                type="number"
                value={formData.overhead_rate_per_hour}
                onChange={(e) => setFormData({ ...formData, overhead_rate_per_hour: numberOrZero(e.target.value) })}
                disabled={readOnly}
                inputProps={{ min: 0, step: 0.01 }}
              />
              <TextField
                label={`Total Cost / Hour (${currencySymbol})`}
                size="small"
                value={fmtLKR(hourlyCost)}
                disabled
                helperText="Absorbed into production orders per hour booked"
              />
            </FormSection>
            )}

            {/* Copied into a BOM when this center is picked there */}
            <FormSection title="BOM Defaults" columns={formData.is_outside ? 4 : 3}>
              <TextField
                label="Setup Time"
                size="small"
                type="number"
                value={formData.default_setup_minutes ?? ""}
                onChange={(e) => setFormData({ ...formData, default_setup_minutes: numberOrNull(e.target.value) })}
                disabled={readOnly}
                inputProps={{ min: 0, step: "any" }}
                InputProps={{ endAdornment: <InputAdornment position="end">min</InputAdornment> }}
                error={!!defaultError(formData.default_setup_minutes)}
                helperText={defaultError(formData.default_setup_minutes) || "Per batch"}
              />
              <TextField
                label="Workers"
                size="small"
                type="number"
                value={formData.default_workers ?? ""}
                onChange={(e) => setFormData({ ...formData, default_workers: numberOrNull(e.target.value) })}
                disabled={readOnly}
                inputProps={{ min: 1, step: 1 }}
                error={!!workersError(formData.default_workers)}
                helperText={workersError(formData.default_workers) || "People on one operation"}
              />
              <TextField
                label="Move / Wait Time"
                size="small"
                type="number"
                value={formData.default_move_minutes ?? ""}
                onChange={(e) => setFormData({ ...formData, default_move_minutes: numberOrNull(e.target.value) })}
                disabled={readOnly}
                inputProps={{ min: 0, step: "any" }}
                InputProps={{ endAdornment: <InputAdornment position="end">min</InputAdornment> }}
                error={!!defaultError(formData.default_move_minutes)}
                helperText={defaultError(formData.default_move_minutes) || "Before the next operation"}
              />
              {formData.is_outside && (
                <TextField
                  label={`Outside Price / Unit (${currencySymbol})`}
                  size="small"
                  type="number"
                  value={formData.default_outside_unit_cost ?? ""}
                  onChange={(e) => setFormData({ ...formData, default_outside_unit_cost: numberOrNull(e.target.value) })}
                  disabled={readOnly}
                  inputProps={{ min: 0, step: "any" }}
                  error={!!defaultError(formData.default_outside_unit_cost)}
                  helperText={defaultError(formData.default_outside_unit_cost) || "The supplier's usual price"}
                />
              )}
            </FormSection>

            <FormSection title="Description" columns={1}>
              <TRemarkField
                label="Description"
                size="small"
                value={formData.description || ""}
                onChange={(value) => setFormData({ ...formData, description: value })}
                disabled={readOnly}
                multiline
                rows={2}
              />
            </FormSection>

            {selectedWorkCenter && !isCreating && !isEditing && (
              <>
                <FormSection title="Current Load" columns={3}>
                  <Box>
                    <Typography variant="caption" color="text.secondary">Open Operations</Typography>
                    <Typography variant="body2" fontWeight={600}>{selectedWorkCenter.open_operations}</Typography>
                  </Box>
                  <Box>
                    <Typography variant="caption" color="text.secondary">Open Load</Typography>
                    <Typography variant="body2" fontWeight={600}>
                      {(Number(selectedWorkCenter.open_load_minutes) / 60).toFixed(1)} h
                    </Typography>
                  </Box>
                  <Box>
                    <Typography variant="caption" color="text.secondary">Load (working days)</Typography>
                    <Typography variant="body2" fontWeight={600}>
                      {capacityMinutesPerDay > 0
                        ? (Number(selectedWorkCenter.open_load_minutes) / capacityMinutesPerDay).toFixed(1)
                        : "-"}
                    </Typography>
                  </Box>
                </FormSection>

                <FormSection
                  title="Activity History"
                  columns={2}
                  titleAction={
                    <Tooltip title="View activity history">
                      <IconButton size="small" onClick={() => setActivityHistoryOpen(true)}>
                        <HistoryIcon fontSize="small" />
                      </IconButton>
                    </Tooltip>
                  }
                >
                  <Box>
                    <Typography variant="caption" color="text.secondary">Created</Typography>
                    <Typography variant="body2">{formatDateTimeReadable(selectedWorkCenter.created_at) || "-"}</Typography>
                  </Box>
                  <Box>
                    <Typography variant="caption" color="text.secondary">Last Updated</Typography>
                    <Typography variant="body2">{formatDateTimeReadable(selectedWorkCenter.updated_at) || "-"}</Typography>
                  </Box>
                </FormSection>
              </>
            )}
          </>
        )}
      </Box>
    </Box>
  );

  return (
    <>
      <MasterDetailLayout
        title="Work Centers"
        titleSlot={
          isDetailMode ? (
            <Button size="small" startIcon={<ArrowBackIcon fontSize="small" />} onClick={handleBack} sx={{ textTransform: "none" }}>
              Back to Work Centers
            </Button>
          ) : (
            <TSearchBar canClear={!!(searchQuery || filterStatus || filterBranch || filterKind)} onClear={handleClearFilters}>
              <TSearchField label="Search work centers" value={searchQuery} onChange={setSearchQuery} />
              <TStatusFilter label="Status" options={ACTIVE_FILTER_OPTIONS} value={filterStatus} onChange={setFilterStatus} />
              <TStatusFilter label="Type" options={KIND_FILTER_OPTIONS} value={filterKind} onChange={setFilterKind} />
              <TBranchFilter label="Branch" branches={branches} value={filterBranch} onChange={setFilterBranch} />
            </TSearchBar>
          )
        }
        onRefresh={() => queryClient.invalidateQueries({ queryKey: ["mfg-work-centers"] })}
        isLoading={isLoading}
        {...(isDetailMode ? { children: detailPanel } : { children: tablePanel })}
        headerActions={
          isDetailMode || !canCreate ? undefined : (
            <Button variant="contained" size="small" startIcon={<AddIcon />} onClick={handleNew} sx={{ mr: 1 }}>
              Add Work Center
            </Button>
          )
        }
      />
      <TConfirmDialog {...confirmDialog.dialogProps} />
      <TActivityHistoryPanel
        open={activityHistoryOpen}
        onClose={() => setActivityHistoryOpen(false)}
        entityType="work_center"
        entityId={selectedWorkCenter?.id}
        actionLabels={{
          create: "Work center created",
          update: "Work center updated",
          delete: "Work center deleted",
        }}
      />
    </>
  );
}
