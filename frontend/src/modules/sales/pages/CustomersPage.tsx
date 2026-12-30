/**
 * CustomersPage - Refactored to use Tijaero-style reusable components
 *
 * A new customer is a draft: once its tabs are complete it is submitted for approval (locked meanwhile) and
 * becomes active when approved. /sales/approvals/customer-approvals is this same page with `approvals`: the
 * customers waiting for approval, read-only, with Approve / Reject.
 */

import { formatDateTimeReadable, formatCurrency } from "@/utils/formatters";
import PersonIcon from "@mui/icons-material/Person";
import AddIcon from "@mui/icons-material/Add";
import ApproveIcon from "@mui/icons-material/CheckCircleOutline";
import RejectIcon from "@mui/icons-material/ThumbDown";
import SendIcon from "@mui/icons-material/Send";
import ArrowBackIcon from "@mui/icons-material/ArrowBack";
import OpenInNewIcon from "@mui/icons-material/OpenInNew";
import AccountBalanceWalletOutlinedIcon from "@mui/icons-material/AccountBalanceWalletOutlined";
import LocationOnOutlinedIcon from "@mui/icons-material/LocationOnOutlined";
import LocalShippingOutlinedIcon from "@mui/icons-material/LocalShippingOutlined";
import {
  Alert,
  Avatar,
  Box,
  Button,
  FormControlLabel,
  IconButton,
  InputAdornment,
  MenuItem,
  Switch,
  TextField,
  Tooltip,
  Typography,
} from "@mui/material";
import HistoryIcon from "@mui/icons-material/History";
import type { GridRenderCellParams } from "@mui/x-data-grid";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import type { GridPaginationModel } from "@mui/x-data-grid";
import { useDebounce } from "@/hooks";
import { fetchAllPages } from "@/utils/fetchAllPages";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  TChip,
  ActionToolbar,
  continueOrReveal,
  DetailPanelHeader,
  EmptyState,
  FormSection,
  MasterDetailLayout,
  showErrorToast,
  TConfirmDialog,
  TDetailSkeleton,
  SUPPLIER_PAYMENT_TERMS,
  getPaymentTermsLabel,
  SUPPLIER_PAYMENT_TERMS_CUSTOM,
  TAutocomplete,
  TITLE_CHOICES,
  TStatusFilter,
  useCrudMutation,
  useMasterDetailState,
  useTConfirmDialog,
  TActivityHistoryPanel,
  TDataGrid,
  type TDataGridColumn,
  TTabs,
  normalizePhone,
  isValidPhone,
  TTabPanel,
  type TTabConfig,
  SUPPLIER_TAX_AREA,
  CUSTOMER_CATEGORY,
  CUSTOMER_ACCOUNTING_GROUP,
  TSearchField,
  TSearchBar,
} from "@/components/tijaero";

import { usePermission } from "@/auth/permissions";
import { useCurrencyStore } from "@/state/currencyStore";
import { useReferenceData, type CountryRef, type CurrencyRef } from "@/hooks/useReferenceData";
import CustomerAddresses from "@/modules/sales/components/CustomerAddresses";
import CustomerContactInfo from "@/modules/sales/components/CustomerContactInfo";
import CustomerShippingInfo from "@/modules/sales/components/CustomerShippingInfo";
import { customersApi } from "@/modules/customers/api";
import { areAddressesValid, isEmptyAddress, isGeneralContactValid, isRepeatedNumber, sameAddresses } from "@/modules/customers/addresses";
import { isShippingAgentValid, shippingAgentChange } from "@/modules/customers/shipping";
import { approvalsApi } from "@/modules/common/api";
import { RejectReasonDialog } from "@/modules/inventory/components/DesignDocParts";
import {
  CUSTOMER_STATUS_COLOR,
  Customer,
  CustomerAgent,
  CustomerCreate,
  customerDisplayName,
  customerStatus,
} from "@/modules/customers/types";

// Status filter options
const CUSTOMER_STATUS_OPTIONS = [
  { value: "draft", label: "Draft" },
  { value: "pending", label: "Pending Approval" },
  { value: "active", label: "Active" },
  { value: "inactive", label: "Inactive" },
];

const CUSTOMER_TYPE_OPTIONS = [
  { value: "individual", label: "Individual" },
  { value: "business", label: "Company" },
];

// The Category field (Customer / Prospect / End Customer) is hidden, not removed:
// set this to true to show it again. While hidden, new customers are saved as "customer".
const SHOW_CUSTOMER_CATEGORY: boolean = false;

type CustomerSection = "general" | "shipping" | "address" | "payment";

const CUSTOMER_DETAIL_TABS: (TTabConfig & { id: CustomerSection })[] = [
  { id: "general", label: "Basic Info", icon: <PersonIcon fontSize="small" /> },
  { id: "shipping", label: "Shipping Info", icon: <LocalShippingOutlinedIcon fontSize="small" /> },
  { id: "address", label: "Address", icon: <LocationOnOutlinedIcon fontSize="small" /> },
  { id: "payment", label: "Payment", icon: <AccountBalanceWalletOutlinedIcon fontSize="small" /> },
];

// Formats for the correspondent bank SWIFT/BIC and IBAN (backend checks the same).
const SWIFT_RE = /^[A-Za-z0-9]{8}([A-Za-z0-9]{3})?$/;
const IBAN_RE = /^[A-Za-z]{2}[0-9]{2}[A-Za-z0-9]{11,30}$/;

const INITIAL_FORM_DATA: CustomerCreate = {
  customer_type: "individual",
  customer_name: "",
  title: "",
  email: "",
  mobile_contact_number: "",
  extra_contact_numbers: [],
  contact_person_title: "",
  contact_person_name: "",
  contact_person_designation: "",
  contact_person_phone: "",
  contact_person_email: "",
  company_name: "",
  tax_registration_number: "",
  vat_registration_number: "",
  tax_area: undefined,
  accounting_group: undefined,
  customer_category: SHOW_CUSTOMER_CATEGORY ? undefined : "customer",
  company_registration_number: "",
  occupation: "",
  gender: "m",
  civil_status: "single",
  no_of_kids: "0",
  birthdate: "",
  id_card_number: "",
  passport_no: "",
  bank_details: "",
  name_in_cheque_card: "",
  bank_account_name: "",
  bank_name: "",
  bank_account_no: "",
  bank_branch: "",
  bank_branch_code: "",
  bank_swift_code: "",
  correspondent_bank_name: "",
  correspondent_bank_location: "",
  correspondent_bank_swift_code: "",
  correspondent_bank_iban: "",
  credit_days: 0,
  max_credit_limit: 0,
  default_currency: undefined,
  agent_user_id: null,
  incoterm: null,
  shipment_method: null,
  shipping_agent_id: null,
  shipping_agent: null,
  shipping_agent_existing: false,
  addresses: [],
};

const resetFormFromCustomer = (customer: Customer): CustomerCreate => ({
  customer_type: customer.customer_type,
  customer_name: customer.customer_name,
  // The Title select only knows TITLE_CHOICES; anything else loads blank so the user picks one.
  title: TITLE_CHOICES.find((t) => t.value === (customer.title || "").trim().replace(/\.$/, "").toLowerCase())?.value ?? "",
  email: customer.email || "",
  mobile_contact_number: normalizePhone(customer.mobile_contact_number),
  extra_contact_numbers: (customer.extra_contact_numbers ?? []).map(normalizePhone),
  contact_person_title: customer.contact_person_title || "",
  contact_person_name: customer.contact_person_name || "",
  contact_person_designation: customer.contact_person_designation || "",
  contact_person_phone: normalizePhone(customer.contact_person_phone),
  contact_person_email: customer.contact_person_email || "",
  company_name: customer.company_name || "",
  tax_registration_number: customer.tax_registration_number || "",
  vat_registration_number: customer.vat_registration_number || "",
  tax_area: customer.tax_area || undefined,
  accounting_group: customer.accounting_group || undefined,
  customer_category: customer.customer_category || (SHOW_CUSTOMER_CATEGORY ? undefined : "customer"),
  company_registration_number: customer.company_registration_number || "",
  occupation: customer.occupation || "",
  gender: customer.gender,
  civil_status: customer.civil_status,
  no_of_kids: customer.no_of_kids,
  birthdate: customer.birthdate || "",
  id_card_number: customer.id_card_number || "",
  passport_no: customer.passport_no || "",
  default_currency: customer.default_currency || undefined,
  bank_details: customer.bank_details || "",
  bank_account_name: customer.bank_account_name || "",
  bank_name: customer.bank_name || "",
  bank_account_no: customer.bank_account_no || "",
  bank_branch: customer.bank_branch || "",
  bank_branch_code: customer.bank_branch_code || "",
  bank_swift_code: customer.bank_swift_code || "",
  correspondent_bank_name: customer.correspondent_bank_name || "",
  correspondent_bank_location: customer.correspondent_bank_location || "",
  correspondent_bank_swift_code: customer.correspondent_bank_swift_code || "",
  correspondent_bank_iban: customer.correspondent_bank_iban || "",
  name_in_cheque_card: customer.name_in_cheque_card || "",
  credit_days: customer.credit_days,
  max_credit_limit: customer.max_credit_limit,
  agent_user_id: customer.agent_user_id ?? null,
  incoterm: customer.incoterm ?? null,
  shipment_method: customer.shipment_method ?? null,
  shipping_agent_id: customer.shipping_agent_id ?? null,
  shipping_agent: customer.shipping_agent ?? null,
  // An agent other customers use too is a picked one: its details are not edited here.
  shipping_agent_existing: !!customer.shipping_agent_shared,
  addresses: customer.addresses ?? [],
});

/** Customer avatar: shows the name's initials, or a generic placeholder icon
 * for a brand-new, not-yet-named customer being created — mirrors the
 * company logo/initials circle on the Suppliers page. */
function CustomerAvatarCircle({ name, size = 36 }: { name?: string; size?: number }) {
  const initials = name?.trim() ? name.trim().slice(0, 2).toUpperCase() : null;
  return (
    <Avatar
      variant="circular"
      sx={{
        width: size,
        height: size,
        fontSize: size * 0.4,
        bgcolor: "action.disabledBackground",
        color: "text.secondary",
      }}
    >
      {initials || <PersonIcon sx={{ fontSize: size * 0.55 }} />}
    </Avatar>
  );
}

export default function CustomersPage({ approvals = false }: { approvals?: boolean }) {
  const queryClient = useQueryClient();

  // Permissions
  const canCreate = usePermission("customers", "create") && !approvals;
  const mayUpdate = usePermission("customers", "update") && !approvals;
  const canApprove = usePermission("customer_approvals", "approve") && approvals;
  const defaultStatus = approvals ? "pending" : null;

  // Filter state - all filters apply live as the user types/selects, no
  // separate "Search" step needed.
  const [filterStatus, setFilterStatus] = useState<string | null>(defaultStatus);
  const [filterAgent, setFilterAgent] = useState<string | null>(null);
  const [filterCategory, setFilterCategory] = useState<string | null>(null);
  const [activeSection, setActiveSection] = useState<CustomerSection>("general");
  // The customer just created in this session: it is walked through the remaining tabs with Next.
  const [justCreatedId, setJustCreatedId] = useState<number | null>(null);
  const [paymentTermsCustom, setPaymentTermsCustom] = useState(false);
  const currencySymbol = useCurrencyStore((s) => s.symbol);
  const systemCurrencyCode = useCurrencyStore((s) => s.code);
  const { data: countryRefData } = useReferenceData(["countries", "currencies"]);
  const countries: CountryRef[] = countryRefData?.countries || [];
  const currencies: CurrencyRef[] = countryRefData?.currencies || [];
  const { data: salesAgents } = useQuery({ queryKey: ["customers", "agents"], queryFn: customersApi.getAgents, staleTime: 5 * 60 * 1000 });

  // Use reusable state hook
  const {
    searchQuery,
    setSearchQuery,
    selectedItem: selectedCustomer,
    setSelectedItem: setSelectedCustomer,
    isEditing,
    setIsEditing,
    isCreating,
    setIsCreating,
    formData,
    setFormData,
    handleSelectItem: handleSelectCustomer,
    handleNew: handleNewCustomer,
    handleCancel: baseHandleCancel,
    handleStartEdit,
    openItem: openCustomer,
  } = useMasterDetailState<Customer, CustomerCreate>({
    initialFormData: INITIAL_FORM_DATA,
    resetFormFromItem: resetFormFromCustomer,
    defaultSortField: "customer_name",
  });

  // A customer waiting for approval is locked until it is approved or rejected.
  const canUpdate = mayUpdate && !selectedCustomer?.pending_approval;

  // Activity History is opened on demand from a detail icon next to the
  // Activity History section title, rather than shown inline.
  const [activityHistoryOpen, setActivityHistoryOpen] = useState(false);

  const handleClearFilters = useCallback(() => {
    setSearchQuery("");
    setFilterStatus(defaultStatus);
    setFilterAgent(null);
    setFilterCategory(null);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Server-side paging (inactive customers included): the grid fetches only the
  // visible page; search, the status / category / agent filters and column
  // sorting run in the database and the API returns the total for the footer.
  const [paging, setPaging] = useState<GridPaginationModel>({ page: 0, pageSize: 25 });
  const [sort, setSort] = useState<{ field: string; sort: "asc" | "desc" } | null>(null);
  const debouncedSearch = useDebounce(searchQuery, 300);

  // Any change to the search, a filter or the sort starts again from page 1.
  useEffect(() => {
    setPaging((m) => (m.page === 0 ? m : { ...m, page: 0 }));
  }, [debouncedSearch, filterStatus, filterAgent, filterCategory, sort]);

  const pageParams = (page: number, size: number) => ({
    page,
    size,
    q: debouncedSearch.trim(),
    active: filterStatus === "active" ? true : filterStatus === "inactive" ? false : undefined,
    draft: filterStatus === "draft" ? true : undefined,
    pending: filterStatus === "pending" ? true : undefined,
    customer_type: filterCategory ?? undefined,
    agent_user_id: filterAgent ? Number(filterAgent) : undefined,
    sort_by: sort?.field,
    order: sort?.sort,
  });

  const { data: customersPage, isFetching: isLoading, isLoading: isFirstLoad } = useQuery({
    queryKey: [
      "customers", "paged", paging.page, paging.pageSize, debouncedSearch.trim(), filterStatus, filterAgent, filterCategory,
      sort?.field, sort?.sort,
    ],
    queryFn: () => customersApi.getPage(pageParams(paging.page, paging.pageSize)),
    placeholderData: keepPreviousData,
    staleTime: 30 * 1000,
  });
  const filteredCustomers: Customer[] = useMemo(() => customersPage?.items ?? [], [customersPage]);

  // Mutations
  const createMutation = useCrudMutation({
    mutationFn: customersApi.create,
    invalidateQueryKeys: [["customers"], ["customers-all"], ["referenceData"]],
    getSuccessMessage: (saved) =>
      saved.is_draft ? "Customer saved as a draft. Complete the other tabs, then submit it for approval." : "Customer created successfully",
    errorMessage: "Failed to create customer",
    onSuccess: (newCustomer) => {
      // Reset state first to avoid "unsaved changes" prompt
      setIsCreating(false);
      setIsEditing(false);
      setJustCreatedId(newCustomer.id);
      setTimeout(() => handleSelectCustomer(newCustomer), 0);
    },
  });

  const updateMutation = useCrudMutation({
    mutationFn: ({ id, data }: { id: number; data: CustomerCreate }) =>
      customersApi.update(id, data),
    invalidateQueryKeys: [["customers"], ["customers-all"], ["referenceData"]],
    getSuccessMessage: (saved) =>
      saved.pending_approval
        ? "Customer saved and sent for approval again"
        : saved.is_draft && !saved.missing_tabs?.length
        ? "Customer saved. All tabs are complete: you can submit it for approval on the General tab."
        : "Customer updated successfully",
    errorMessage: "Failed to update customer",
    onSuccess: (updatedCustomer) => {
      // Also reloads the form: rows just added (addresses, shipping agent) now have ids, so the next save updates them.
      openCustomer(updatedCustomer as Customer);
    },
  });

  const confirmDialog = useTConfirmDialog();

  // The Active switch only moves a customer between active and inactive; it saves at once, without Edit.
  const statusMutation = useCrudMutation({
    mutationFn: ({ customer, active }: { customer: Customer; active: boolean }) =>
      customersApi.setActive(customer, active),
    invalidateQueryKeys: [["customers"], ["customers-all"], ["referenceData"]],
    getSuccessMessage: (saved) => (saved.active ? "Customer is now active" : "Customer is now inactive"),
    errorMessage: "Failed to change the customer status",
    onSuccess: (saved) => setSelectedCustomer(saved),
  });
  const handleToggleActive = async (customer: Customer) => {
    if (statusMutation.isPending) return;
    if (customer.active) {
      const confirmed = await confirmDialog.confirm({
        title: "Make customer inactive",
        message: `Make "${customerDisplayName(customer)}" inactive? New sales cannot be made to this customer until you activate it again.`,
        confirmText: "Make inactive",
        confirmColor: "warning",
      });
      if (!confirmed) return;
    }
    statusMutation.mutate({ customer, active: !customer.active });
  };

  const submitMutation = useCrudMutation({
    mutationFn: customersApi.submit,
    invalidateQueryKeys: [["customers"], ["customers-all"], ["referenceData"]],
    successMessage: "Customer submitted for approval",
    errorMessage: "Failed to submit the customer",
    onSuccess: (saved) => setSelectedCustomer(saved),
  });
  const handleSubmitForApproval = async (customer: Customer) => {
    const confirmed = await confirmDialog.confirm({
      title: "Submit for approval",
      message: `Submit "${customerDisplayName(customer)}" for approval? It cannot be changed until it is approved or rejected.`,
      confirmText: "Submit",
    });
    if (confirmed && !submitMutation.isPending) submitMutation.mutate(customer);
  };

  const [rejectOpen, setRejectOpen] = useState(false);
  const [rejectReason, setRejectReason] = useState("");
  const decideMutation = useCrudMutation({
    mutationFn: ({ approvalId, approve }: { approvalId: number; approve: boolean }) =>
      approve ? approvalsApi.approve(approvalId) : approvalsApi.reject(approvalId, rejectReason.trim()),
    invalidateQueryKeys: [["customers"], ["customers-all"], ["referenceData"]],
    getSuccessMessage: (_data, { approve }) => (approve ? "Customer approved" : "Customer rejected"),
    errorMessage: "Failed to save the decision",
    onSuccess: () => {
      setRejectOpen(false);
      setSelectedCustomer(null); // decided: back to the list of those still waiting
    },
  });
  const handleApprove = async (customer: Customer) => {
    if (!customer.approval_id) return;
    const confirmed = await confirmDialog.confirm({
      title: "Approve customer",
      message: `Approve "${customerDisplayName(customer)}"? It can then be used in sales orders.`,
      confirmText: "Approve",
      confirmColor: "success",
    });
    if (confirmed && !decideMutation.isPending) decideMutation.mutate({ approvalId: customer.approval_id, approve: true });
  };

  // Handlers
  // One save at a time: Enter + click (or two quick clicks) used to create the customer twice.
  const saveInFlightRef = useRef(false);
  const handleSave = useCallback(async () => {
    if (saveInFlightRef.current) return;
    // Companies have no separate contact person field; the company name is
    // the customer's display name.
    const payload: CustomerCreate =
      formData.customer_type === "business"
        ? { ...formData, customer_name: formData.company_name ?? "" }
        : { ...formData };
    // Sent only when changed: an address saved before city and country were required must not block other edits.
    if (sameAddresses(payload.addresses, selectedCustomer?.addresses)) delete payload.addresses;
    delete payload.shipping_agent;
    delete payload.shipping_agent_id;
    Object.assign(payload, shippingAgentChange(formData, selectedCustomer));
    saveInFlightRef.current = true;
    try {
      if (isCreating) {
        await createMutation.mutateAsync(payload).catch(() => undefined);
      } else if (selectedCustomer) {
        await updateMutation
          .mutateAsync({ id: selectedCustomer.id, data: { ...payload, expected_version: selectedCustomer.version } as CustomerCreate })
          .catch(() => undefined);
      }
    } finally {
      saveInFlightRef.current = false;
    }
  }, [isCreating, selectedCustomer, formData, createMutation, updateMutation]);

  const handleDuplicate = useCallback(() => {
    if (selectedCustomer) {
      setFormData({
        ...formData,
        customer_name: `${selectedCustomer.customer_name} (Copy)`,
      });
      handleNewCustomer();
    }
  }, [selectedCustomer, formData, setFormData, handleNewCustomer]);

  // Start on "Basic Info" whenever a different customer is selected or a new one
  // is started, not on whichever tab the previous record was left on.
  useEffect(() => {
    setActiveSection("general");
  }, [selectedCustomer?.id, isCreating]);

  const isBusiness = formData.customer_type === "business";
  // An agent who can no longer be picked still shows on the customers they already have.
  const agentOptions: CustomerAgent[] = useMemo(() => {
    const list = salesAgents ?? [];
    const saved = selectedCustomer?.agent_user_id;
    return saved && !list.some((a) => a.id === saved)
      ? [...list, { id: saved, name: selectedCustomer?.agent_name || `User ${saved}` }]
      : list;
  }, [salesAgents, selectedCustomer?.agent_user_id, selectedCustomer?.agent_name]);
  // Individuals need a mobile number; companies need a company name instead.
  // Every contact number must be a different one.
  const extraNumbersValid = (formData.extra_contact_numbers ?? []).every((n, i) => isValidPhone(n) && !isRepeatedNumber(formData, i));
  // Each tab saves on its own: only the fields of the section being saved
  // gate Save, so a customer can be created from Basic Info alone and the
  // other tabs filled in afterwards.
  const isGeneralValid = !!(
    (isBusiness ? formData.company_name?.trim() : formData.customer_name && formData.title) &&
    formData.mobile_contact_number &&
    isValidPhone(formData.mobile_contact_number) &&
    extraNumbersValid &&
    isGeneralContactValid(formData) &&
    formData.customer_category
  );
  const isShippingValid = isShippingAgentValid(formData);
  const isAddressValid = areAddressesValid(formData.addresses);
  const isPaymentValid = !!(
    formData.vat_registration_number?.trim() &&
    formData.tax_area &&
    formData.accounting_group &&
    formData.bank_account_name?.trim() &&
    formData.bank_name?.trim() &&
    formData.bank_account_no?.trim() &&
    (!formData.bank_swift_code?.trim() || SWIFT_RE.test(formData.bank_swift_code.trim())) &&
    (!formData.correspondent_bank_swift_code?.trim() || SWIFT_RE.test(formData.correspondent_bank_swift_code.trim())) &&
    (!formData.correspondent_bank_iban?.trim() || IBAN_RE.test(formData.correspondent_bank_iban.replace(/\s/g, "")))
  );
  // A new customer only needs Basic Info; afterwards Save validates the tab it is on.
  const isFormValid = isCreating
    ? isGeneralValid
    : activeSection === "address"
      ? isAddressValid
      : activeSection === "shipping"
      ? isShippingValid
      : activeSection === "payment"
        ? isPaymentValid
        : isGeneralValid;

  // Shipping Info, Address and Payment stay editable without an Edit click for as long as
  // they have nothing saved in them yet (users who can update customers).
  const isAddressUnfilled = (selectedCustomer?.addresses ?? []).every(isEmptyAddress);
  const isShippingUnfilled =
    !selectedCustomer?.incoterm && !selectedCustomer?.shipment_method && !selectedCustomer?.shipping_agent_id;
  const isPaymentUnfilled =
    !selectedCustomer ||
    (!selectedCustomer.bank_account_name &&
      !selectedCustomer.bank_name &&
      !selectedCustomer.bank_account_no &&
      !selectedCustomer.vat_registration_number &&
      !selectedCustomer.tax_area &&
      !selectedCustomer.accounting_group);
  const isShippingEditable = isEditing || isCreating || (canUpdate && isShippingUnfilled);
  const isAddressEditable = isEditing || isCreating || (canUpdate && isAddressUnfilled);
  const isPaymentEditable = isEditing || isCreating || (canUpdate && isPaymentUnfilled);
  const showToolbarSave =
    activeSection === "address"
      ? isAddressEditable
      : activeSection === "shipping"
      ? isShippingEditable
      : activeSection === "payment"
        ? isPaymentEditable
        : isEditing || isCreating;
  const isSaving = createMutation.isPending || updateMutation.isPending;
  const isDisabled = !isEditing && !isCreating;
  // A new customer starts on the system currency (saved with it, not just shown).
  useEffect(() => {
    if (isCreating && !formData.default_currency) {
      setFormData((prev) => ({ ...prev, default_currency: systemCurrencyCode }));
    }
  }, [isCreating, formData.default_currency, systemCurrencyCode, setFormData]);

  // Whether we're showing a single customer's detail view (selected or
  // being created) instead of the browse table.
  // "Next" (only after the first save) validates the tab being left (highlighting what is missing) before moving on.
  const nextCustomerTab = CUSTOMER_DETAIL_TABS[CUSTOMER_DETAIL_TABS.findIndex((t) => t.id === activeSection) + 1];
  const prevCustomerTab = CUSTOMER_DETAIL_TABS[CUSTOMER_DETAIL_TABS.findIndex((t) => t.id === activeSection) - 1];
  const activeSectionValid =
    activeSection === "general" ? isGeneralValid : activeSection === "shipping" ? isShippingValid : activeSection === "address" ? isAddressValid : true;

  const isCustomerDetailMode = !!selectedCustomer || isCreating;

  // Returns to the browse table from the detail view.
  const handleBackToCustomers = useCallback(() => {
    setSelectedCustomer(null);
    if (isCreating) {
      setIsCreating(false);
      setIsEditing(false);
    }
  }, [isCreating, setSelectedCustomer, setIsCreating, setIsEditing]);

  // Cancelling out of "New Customer" should return to the browse table, not
  // auto-open the first customer the way useMasterDetailState's generic
  // handleCancel does (that made sense for the old always-visible detail
  // panel, but not here). Cancelling out of editing an existing customer
  // still just reverts its form, which the generic handler already does
  // correctly.
  const handleCancelCustomer = useCallback(() => {
    if (isCreating) {
      setIsCreating(false);
      setIsEditing(false);
      setSelectedCustomer(null);
    } else {
      baseHandleCancel(filteredCustomers);
    }
  }, [isCreating, filteredCustomers, baseHandleCancel, setIsCreating, setIsEditing, setSelectedCustomer]);

  // Browse mode: a full-width table of every customer. Sorting is done
  // per-column via the grid's own column header menu, not a separate
  // "Sort by" control.
  const customerColumns: TDataGridColumn<Customer>[] = useMemo(
    () => [
      { field: "customer_no", header: "No.", width: 90 },
      {
        field: "customer_name",
        header: "Name",
        flex: 1,
        minWidth: 180,
        renderCell: (params: GridRenderCellParams<Customer>) => (
          <Box sx={{ display: "flex", alignItems: "center", gap: 1.25, height: "100%" }}>
            <CustomerAvatarCircle name={params.row.customer_name} size={30} />
            <Typography variant="body2" fontWeight={600}>
              {params.row.customer_type === "business"
                ? params.row.customer_name
                : `${params.row.title ?? ""} ${params.row.customer_name}`.trim()}
            </Typography>
          </Box>
        ),
      },
      {
        field: "customer_type",
        header: "Category",
        width: 110,
        renderCell: (params: GridRenderCellParams<Customer>) => (
          <TChip
            label={params.row.customer_type === "business" ? "Company" : "Individual"}
            size="small"
            variant="outlined"
            color={params.row.customer_type === "business" ? "primary" : "default"}
          />
        ),
      },
      { field: "mobile_contact_number", header: "Contact No", width: 150 },
      {
        field: "agent_name",
        header: "Agent",
        width: 160,
        sortable: false,
        renderCell: (params: GridRenderCellParams<Customer>) => params.row.agent_name || "-",
      },
      {
        field: "active",
        header: "Status",
        width: 110,
        align: "center",
        headerAlign: "center",
        renderCell: (params: GridRenderCellParams<Customer>) => (
          <TChip
            label={customerStatus(params.row)}
            size="small"
            color={CUSTOMER_STATUS_COLOR[customerStatus(params.row)]}
          />
        ),
      },
      {
        field: "credit_days",
        header: "Payment Terms",
        width: 140,
        renderCell: (params: GridRenderCellParams<Customer>) =>
          getPaymentTermsLabel(params.row.credit_days),
      },
      {
        field: "max_credit_limit",
        header: "Credit Limit",
        width: 150,
        align: "right",
        headerAlign: "right",
        renderCell: (params: GridRenderCellParams<Customer>) =>
          formatCurrency(params.row.max_credit_limit || 0),
      },
      {
        field: "view",
        header: "",
        width: 56,
        sortable: false,
        align: "center",
        headerAlign: "center",
        renderCell: (params: GridRenderCellParams<Customer>) => (
          <Tooltip title="Open">
            <IconButton
              size="small"
              onClick={(e) => {
                e.stopPropagation();
                handleSelectCustomer(params.row);
              }}
            >
              <OpenInNewIcon fontSize="small" color="action" />
            </IconButton>
          </Tooltip>
        ),
      },
    ],
    [handleSelectCustomer]
  );

  const customerTablePanel = (
    <Box sx={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
      <Box sx={{ flex: 1, overflow: "hidden", display: "flex" }}>
        <TDataGrid<Customer>
          rows={filteredCustomers}
          columns={customerColumns}
          // Placeholders only on the first load; a search keeps the current rows until the new page arrives.
          loading={isFirstLoad}
          serverPagination={{ rowCount: customersPage?.total ?? 0, paginationModel: paging, onPaginationModelChange: setPaging }}
          onServerSortChange={setSort}
          exportAllRows={async () =>
            (await fetchAllPages((page) => customersApi.getPage(pageParams(page, 200)))).map(
              (c) => ({ ...c, active: customerStatus(c) }) as unknown as Customer,
            )
          }
          onRowClick={(row) => handleSelectCustomer(row)}
          pageSizeOptions={[10, 25, 50, 100]}
          pageSize={25}
          emptyMessage={
            approvals && filterStatus === "pending" && !debouncedSearch.trim() ? "No customers are waiting for approval" : "No customers found"
          }
          autoHeight={false}
          height="100%"
        />
      </Box>
    </Box>
  );

  // Detail mode: a narrow left panel showing only the current customer (or
  // the "New Customer" placeholder while creating), with a "Back to
  // Customers" link returning to the table.
  // Detail Panel
  const detailPanel = (
    <Box
      sx={{
        flex: 1,
        display: "flex",
        flexDirection: "column",
        overflow: "hidden",
      }}
    >
      <DetailPanelHeader
        breadcrumbs={[
          { label: "Sales", href: "/sales" },
          approvals
            ? { label: "Customer Approvals", href: "/sales/approvals/customer-approvals" }
            : { label: "Customers", href: "/sales/customers" },
          ...(selectedCustomer || isCreating
            ? [
                {
                  label: isCreating
                    ? "New Customer"
                    : selectedCustomer?.customer_name || "",
                },
              ]
            : []),
        ]}
        title={
          selectedCustomer
            ? customerDisplayName(selectedCustomer)
            : ""
        }
        titleIcon={<PersonIcon color="primary" />}
        isCreating={isCreating}
        createTitle="New Customer"
        noSelectionTitle="Select a Customer"
        tabsSlot={
          (selectedCustomer || isCreating) && (
            <TTabs
              tabs={CUSTOMER_DETAIL_TABS.map((t) => (isCreating && t.id !== "general" ? { ...t, disabled: true } : t))}
              activeTab={activeSection}
              onChange={(id) => setActiveSection(id as CustomerSection)}
              appearance="segmented"
              showDivider={false}
              sx={{ mx: 2, my: 1 }}
            />
          )
        }
        chips={
          selectedCustomer
            ? [
                {
                  label: customerStatus(selectedCustomer),
                  color: CUSTOMER_STATUS_COLOR[customerStatus(selectedCustomer)],
                },
              ]
            : []
        }
        actions={
          !selectedCustomer || isCreating ? undefined : selectedCustomer.is_draft ? (
            selectedCustomer.pending_approval ? (
              canApprove && (
                <>
                  <Button
                    size="small"
                    variant="contained"
                    color="success"
                    startIcon={<ApproveIcon />}
                    onClick={() => handleApprove(selectedCustomer)}
                    disabled={decideMutation.isPending}
                  >
                    Approve
                  </Button>
                  <Button
                    size="small"
                    variant="outlined"
                    color="error"
                    startIcon={<RejectIcon />}
                    onClick={() => {
                      setRejectReason("");
                      setRejectOpen(true);
                    }}
                    disabled={decideMutation.isPending}
                  >
                    Reject
                  </Button>
                </>
              )
            ) : (
              canUpdate && activeSection === "general" && !selectedCustomer.submitted_at && (
                <Box sx={{ display: "flex", alignItems: "center", gap: 1.5, flexWrap: "wrap" }}>
                  {!!selectedCustomer.missing_tabs?.length && (
                    <Typography variant="body2" color="text.secondary">
                      Complete the {selectedCustomer.missing_tabs.join(" and ")}{" "}
                      {selectedCustomer.missing_tabs.length === 1 ? "tab" : "tabs"} to submit this customer
                    </Typography>
                  )}
                  <Button
                    size="small"
                    variant="contained"
                    startIcon={<SendIcon />}
                    onClick={() => handleSubmitForApproval(selectedCustomer)}
                    disabled={!!selectedCustomer.missing_tabs?.length || isEditing || isSaving || submitMutation.isPending}
                  >
                    Submit
                  </Button>
                </Box>
              )
            )
          ) : canUpdate ? (
            <FormControlLabel
              sx={{ m: 0 }}
              control={
                <Switch
                  size="small"
                  color="success"
                  checked={selectedCustomer.active}
                  disabled={isEditing || isSaving || statusMutation.isPending}
                  onChange={() => handleToggleActive(selectedCustomer)}
                />
              }
              label="Active"
            />
          ) : undefined
        }
      />

      <ActionToolbar
        canCreate={canCreate}
        canUpdate={canUpdate}
        hasSelectedItem={!!selectedCustomer}
        isCreating={isCreating}
        isEditing={showToolbarSave}
        isSaving={isSaving}
        isFormValid={!!isFormValid}
        onNew={handleNewCustomer}
        onDuplicate={handleDuplicate}
        onSave={handleSave}
        onBack={
          prevCustomerTab && !isCreating && selectedCustomer?.id === justCreatedId
            ? () => setActiveSection(prevCustomerTab.id)
            : undefined
        }
        onNext={
          nextCustomerTab && !isCreating && selectedCustomer?.id === justCreatedId
            ? () => continueOrReveal(activeSectionValid, () => setActiveSection(nextCustomerTab.id))
            : undefined
        }
        onCancel={handleCancelCustomer}
        onEdit={handleStartEdit}
      />

      <Box sx={{ flex: 1, overflow: "auto", p: 1.5 }}>
        {!selectedCustomer && !isCreating ? (
          <EmptyState message="Select a customer from the list or create a new one" />
        ) : isSaving || isLoading ? (
          <TDetailSkeleton
            sections={3}
            fieldsPerSection={4}
            showHeader={false}
            showToolbar={false}
          />
        ) : (
          <>
            {selectedCustomer?.pending_approval && (
              <Alert severity="info" sx={{ mb: 1.5 }}>
                Waiting for approval. Submitted by <b>{selectedCustomer.submitted_by_name || "-"}</b>
                {selectedCustomer.submitted_at ? ` on ${formatDateTimeReadable(selectedCustomer.submitted_at)}` : ""}. It
                cannot be changed until it is approved or rejected.
              </Alert>
            )}
            {selectedCustomer?.is_draft && !selectedCustomer.pending_approval && selectedCustomer.rejection_reason && (
              <Alert severity="error" sx={{ mb: 1.5 }}>
                Rejected: {selectedCustomer.rejection_reason}
                {canUpdate && " — correct it and save: it goes for approval again."}
              </Alert>
            )}
            {isEditing && !isCreating && selectedCustomer && !selectedCustomer.is_draft && (
              <Alert severity="warning" sx={{ mb: 1.5 }}>
                Saving a change sends this customer for approval again. New sales orders are blocked until it is approved.
              </Alert>
            )}
            <TTabPanel value={activeSection} index="general" padding={0}>
            {/* Personal Information */}
            <FormSection
              title={isBusiness ? "Company Information" : "Personal Information"}
              columns={3}
            >
              {selectedCustomer && !isCreating && (
                <TextField
                  label="Customer No"
                  size="small"
                  value={selectedCustomer.customer_no ?? ""}
                  disabled
                  helperText="Generated automatically"
                />
              )}
              {SHOW_CUSTOMER_CATEGORY && (
                <TextField
                  select
                  label="Category"
                  size="small"
                  required
                  value={formData.customer_category ?? ""}
                  onChange={(e) => setFormData({ ...formData, customer_category: e.target.value || undefined })}
                  disabled={isDisabled}
                  SelectProps={{ displayEmpty: true }}
                  InputLabelProps={{ shrink: true }}
                >
                  <MenuItem value="" disabled>
                    <em>Select category</em>
                  </MenuItem>
                  {CUSTOMER_CATEGORY.map((option) => (
                    <MenuItem key={option.value} value={option.value}>
                      {option.label}
                    </MenuItem>
                  ))}
                </TextField>
              )}
              {isBusiness ? (
                <TextField
                  label="Company Name"
                  inputProps={{ maxLength: 255 }}
                  size="small"
                  value={formData.company_name}
                  onChange={(e) =>
                    setFormData({ ...formData, company_name: e.target.value })
                  }
                  disabled={isDisabled}
                  required
                />
              ) : (
                <TextField
                  label="Title"
                  size="small"
                  required
                  select
                  value={formData.title ?? ""}
                  onChange={(e) =>
                    setFormData({ ...formData, title: e.target.value })
                  }
                  disabled={isDisabled}
                >
                  {TITLE_CHOICES.map((option) => (
                    <MenuItem key={option.value} value={option.value}>
                      {option.label}
                    </MenuItem>
                  ))}
                </TextField>
              )}
              {!isBusiness && (
                <TextField
                  label="Customer Name"
                  inputProps={{ maxLength: 255 }}
                  size="small"
                  value={formData.customer_name}
                  onChange={(e) =>
                    setFormData({ ...formData, customer_name: e.target.value })
                  }
                  disabled={isDisabled}
                  required
                />
              )}
              {isBusiness ? (
                <>
                  <TextField
                    label="Company Registration No"
                    inputProps={{ maxLength: 50 }}
                    size="small"
                    value={formData.company_registration_number}
                    onChange={(e) =>
                      setFormData({
                        ...formData,
                        company_registration_number: e.target.value,
                      })
                    }
                    disabled={isDisabled}
                  />
                </>
              ) : null}
              <TextField
                select
                label="Currency"
                size="small"
                value={formData.default_currency || systemCurrencyCode}
                onChange={(e) => setFormData({ ...formData, default_currency: e.target.value })}
                disabled={isDisabled}
              >
                {currencies.map((currency) => (
                  <MenuItem key={currency.code} value={currency.code}>
                    {currency.code} — {currency.name} ({currency.symbol})
                  </MenuItem>
                ))}
              </TextField>
              <TAutocomplete<CustomerAgent>
                label="Agent"
                options={agentOptions}
                value={agentOptions.find((a) => a.id === formData.agent_user_id) || null}
                onChange={(value) => setFormData({ ...formData, agent_user_id: (value as CustomerAgent | null)?.id ?? null })}
                getOptionLabel={(a) => a.name}
                disabled={isDisabled}
              />
            </FormSection>

            {/* Contact Information */}
            <CustomerContactInfo
              value={formData}
              onChange={(patch) => setFormData((prev) => ({ ...prev, ...patch }))}
              disabled={isDisabled}
            />

            {/* ID & Documents (individuals only) */}
            {!isBusiness && (
            <FormSection title="ID & Documents" columns={2}>
              <TextField
                label="ID Card Number"
                inputProps={{ maxLength: 12 }}
                size="small"
                value={formData.id_card_number}
                onChange={(e) =>
                  setFormData({ ...formData, id_card_number: e.target.value })
                }
                disabled={isDisabled}
              />
              <TextField
                label="Passport No"
                inputProps={{ maxLength: 50 }}
                size="small"
                value={formData.passport_no}
                onChange={(e) =>
                  setFormData({ ...formData, passport_no: e.target.value })
                }
                disabled={isDisabled}
              />
            </FormSection>
            )}

            {/* Activity History (view mode only) */}
            {selectedCustomer && !isCreating && !isEditing && (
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
                  <Typography variant="caption" color="text.secondary">
                    Created By
                  </Typography>
                  <Typography variant="body2">
                    {selectedCustomer.created_by_name || "-"}
                    {selectedCustomer.created_at ? ` on ${formatDateTimeReadable(selectedCustomer.created_at)}` : ""}
                  </Typography>
                </Box>
                <Box>
                  <Typography variant="caption" color="text.secondary">
                    Last Modified By
                  </Typography>
                  <Typography variant="body2">
                    {selectedCustomer.updated_by_name || "-"}
                    {selectedCustomer.updated_at ? ` on ${formatDateTimeReadable(selectedCustomer.updated_at)}` : ""}
                  </Typography>
                </Box>
              </FormSection>
            )}
            </TTabPanel>

            <TTabPanel value={activeSection} index="shipping" padding={0} sx={{ pt: 2 }}>
              <CustomerShippingInfo
                value={formData}
                saved={selectedCustomer}
                onChange={(patch) => setFormData((prev) => ({ ...prev, ...patch }))}
                disabled={!isShippingEditable}
              />
            </TTabPanel>

            <TTabPanel value={activeSection} index="address" padding={0} sx={{ pt: 2 }}>
              <CustomerAddresses
                addresses={formData.addresses ?? []}
                onChange={(addresses) => setFormData({ ...formData, addresses })}
                countries={countries}
                disabled={!isAddressEditable}
              />
            </TTabPanel>

            <TTabPanel value={activeSection} index="payment" padding={0} sx={{ pt: 2 }}>
            <FormSection title="Tax & Accounting" columns={3}>
              <TextField
                label="VAT Registration No"
                inputProps={{ maxLength: 50 }}
                size="small"
                required
                value={formData.vat_registration_number ?? ""}
                onChange={(e) => setFormData({ ...formData, vat_registration_number: e.target.value })}
                disabled={!isPaymentEditable}
              />
              <TextField
                label="Tax Registration No"
                inputProps={{ maxLength: 50 }}
                size="small"
                value={formData.tax_registration_number ?? ""}
                onChange={(e) => setFormData({ ...formData, tax_registration_number: e.target.value })}
                disabled={!isPaymentEditable}
              />
              <TextField
                select
                label="Tax Area"
                size="small"
                required
                value={formData.tax_area ?? ""}
                onChange={(e) => setFormData({ ...formData, tax_area: e.target.value || undefined })}
                disabled={!isPaymentEditable}
                SelectProps={{ displayEmpty: true }}
                InputLabelProps={{ shrink: true }}
              >
                <MenuItem value="" disabled>
                  <em>Select tax area</em>
                </MenuItem>
                {SUPPLIER_TAX_AREA.map((option) => (
                  <MenuItem key={option.value} value={option.value}>
                    {option.label}
                  </MenuItem>
                ))}
              </TextField>
              <TextField
                select
                label="Accounting Group"
                size="small"
                required
                value={formData.accounting_group ?? ""}
                onChange={(e) => setFormData({ ...formData, accounting_group: e.target.value || undefined })}
                disabled={!isPaymentEditable}
                SelectProps={{ displayEmpty: true }}
                InputLabelProps={{ shrink: true }}
              >
                <MenuItem value="" disabled>
                  <em>Select accounting group</em>
                </MenuItem>
                {CUSTOMER_ACCOUNTING_GROUP.map((option) => (
                  <MenuItem key={option.value} value={option.value}>
                    {option.label}
                  </MenuItem>
                ))}
              </TextField>
            </FormSection>

            {/* Banking Details */}
            <FormSection title="Banking Details" columns={3}>
              <Typography variant="body2" fontWeight={600} color="text.secondary" sx={{ gridColumn: "1 / -1" }}>
                Bank Account Info
              </Typography>
              <TextField
                label="Account Name"
                size="small"
                value={formData.bank_account_name ?? ""}
                onChange={(e) => setFormData({ ...formData, bank_account_name: e.target.value })}
                disabled={!isPaymentEditable}
                required
                inputProps={{ maxLength: 255 }}
              />
              <TextField
                label="Bank Name"
                size="small"
                value={formData.bank_name ?? ""}
                onChange={(e) => setFormData({ ...formData, bank_name: e.target.value })}
                disabled={!isPaymentEditable}
                required
                inputProps={{ maxLength: 255 }}
              />
              <TextField
                label="Account No"
                size="small"
                value={formData.bank_account_no ?? ""}
                onChange={(e) => setFormData({ ...formData, bank_account_no: e.target.value })}
                disabled={!isPaymentEditable}
                required
                inputProps={{ maxLength: 50 }}
              />
              <TextField
                label="Bank Branch"
                size="small"
                value={formData.bank_branch ?? ""}
                onChange={(e) => setFormData({ ...formData, bank_branch: e.target.value })}
                disabled={!isPaymentEditable}
                inputProps={{ maxLength: 255 }}
              />
              <TextField
                label="Bank Branch Code"
                size="small"
                value={formData.bank_branch_code ?? ""}
                onChange={(e) => setFormData({ ...formData, bank_branch_code: e.target.value })}
                disabled={!isPaymentEditable}
                inputProps={{ maxLength: 30 }}
              />
              <TextField
                label="Swift Code"
                size="small"
                value={formData.bank_swift_code ?? ""}
                onChange={(e) => setFormData({ ...formData, bank_swift_code: e.target.value.toUpperCase() })}
                disabled={!isPaymentEditable}
                inputProps={{ maxLength: 20 }}
                error={!!formData.bank_swift_code && !SWIFT_RE.test(formData.bank_swift_code.trim())}
                helperText={
                  formData.bank_swift_code && !SWIFT_RE.test(formData.bank_swift_code.trim())
                    ? "8 or 11 letters/digits"
                    : undefined
                }
              />

              <Box sx={{ gridColumn: "1 / -1", borderTop: 1, borderColor: "divider", pt: 1.5, mt: 0.5 }}>
                <Typography variant="body2" fontWeight={600} color="text.secondary">
                  Correspondent Bank Info
                </Typography>
                <Typography variant="caption" color="text.secondary">
                  Intermediary bank used for international transfers (optional)
                </Typography>
              </Box>
              <TextField
                label="Correspondent Bank Name"
                size="small"
                value={formData.correspondent_bank_name ?? ""}
                onChange={(e) => setFormData({ ...formData, correspondent_bank_name: e.target.value })}
                disabled={!isPaymentEditable}
                inputProps={{ maxLength: 255 }}
              />
              <TextField
                label="Correspondent Bank Location"
                size="small"
                placeholder="City, Country"
                value={formData.correspondent_bank_location ?? ""}
                onChange={(e) => setFormData({ ...formData, correspondent_bank_location: e.target.value })}
                disabled={!isPaymentEditable}
                inputProps={{ maxLength: 255 }}
              />
              <TextField
                label="Correspondent SWIFT Code"
                size="small"
                value={formData.correspondent_bank_swift_code ?? ""}
                onChange={(e) => setFormData({ ...formData, correspondent_bank_swift_code: e.target.value.toUpperCase() })}
                disabled={!isPaymentEditable}
                inputProps={{ maxLength: 11 }}
                error={!!formData.correspondent_bank_swift_code && !SWIFT_RE.test(formData.correspondent_bank_swift_code.trim())}
                helperText={
                  formData.correspondent_bank_swift_code && !SWIFT_RE.test(formData.correspondent_bank_swift_code.trim())
                    ? "8 or 11 letters/digits"
                    : undefined
                }
              />
              <TextField
                label="Correspondent IBAN"
                size="small"
                value={formData.correspondent_bank_iban ?? ""}
                onChange={(e) => setFormData({ ...formData, correspondent_bank_iban: e.target.value.toUpperCase() })}
                disabled={!isPaymentEditable}
                inputProps={{ maxLength: 42 }}
                error={!!formData.correspondent_bank_iban && !IBAN_RE.test(formData.correspondent_bank_iban.replace(/\s/g, ""))}
                helperText={
                  formData.correspondent_bank_iban && !IBAN_RE.test(formData.correspondent_bank_iban.replace(/\s/g, ""))
                    ? "Country code, 2 check digits, then account (15-34 chars)"
                    : undefined
                }
              />
            </FormSection>

            {/* Credit Settings */}
            <FormSection title="Payment" columns={3}>
              <TextField
                select
                label="Payment Terms"
                size="small"
                value={
                  paymentTermsCustom ||
                  !SUPPLIER_PAYMENT_TERMS.some((t) => t.value === formData.credit_days)
                    ? SUPPLIER_PAYMENT_TERMS_CUSTOM
                    : formData.credit_days
                }
                onChange={(e) => {
                  if (e.target.value === SUPPLIER_PAYMENT_TERMS_CUSTOM) {
                    setPaymentTermsCustom(true);
                    return;
                  }
                  setPaymentTermsCustom(false);
                  setFormData({ ...formData, credit_days: Number(e.target.value) });
                }}
                disabled={!isPaymentEditable}
                helperText="How many days after invoicing this customer is expected to pay"
              >
                {SUPPLIER_PAYMENT_TERMS.map((term) => (
                  <MenuItem key={term.value} value={term.value}>
                    {term.label}
                  </MenuItem>
                ))}
                <MenuItem value={SUPPLIER_PAYMENT_TERMS_CUSTOM}>Custom</MenuItem>
              </TextField>
              {(paymentTermsCustom ||
                !SUPPLIER_PAYMENT_TERMS.some((t) => t.value === formData.credit_days)) && (
                <TextField
                  label="Custom Payment Terms (days)"
                  size="small"
                  type="number"
                  value={formData.credit_days}
                  onChange={(e) =>
                    setFormData({ ...formData, credit_days: parseInt(e.target.value) || 0 })
                  }
                  disabled={!isPaymentEditable}
                  inputProps={{ min: 0 }}
                />
              )}
              <TextField
                label="Max Credit Limit"
                size="small"
                type="number"
                value={formData.max_credit_limit}
                onChange={(e) =>
                  setFormData({ ...formData, max_credit_limit: parseInt(e.target.value) || 0 })
                }
                disabled={!isPaymentEditable}
                inputProps={{ min: 0 }}
                InputProps={{
                  startAdornment: (
                    <InputAdornment position="start">{currencySymbol}</InputAdornment>
                  ),
                }}
              />
            </FormSection>
            </TTabPanel>
          </>
        )}
      </Box>
    </Box>
  );

  return (
    <>
      <MasterDetailLayout
        title={approvals ? "Customer Approvals" : "Customers"}
        titleSlot={
          isCustomerDetailMode ? (
          <Button
            size="small"
            startIcon={<ArrowBackIcon fontSize="small" />}
            onClick={handleBackToCustomers}
            sx={{ textTransform: "none" }}
          >
            {approvals ? "Back to Customer Approvals" : "Back to Customers"}
          </Button>
          ) : (
            <TSearchBar canClear={!!(searchQuery || filterStatus !== defaultStatus || filterAgent || filterCategory)} onClear={handleClearFilters}>
              <TSearchField label="Search customers" value={searchQuery} onChange={setSearchQuery} />
              <TStatusFilter label="Status" options={CUSTOMER_STATUS_OPTIONS} value={filterStatus} onChange={setFilterStatus} />
              <TStatusFilter
                label="Agent"
                options={(salesAgents ?? []).map((a) => ({ value: String(a.id), label: a.name }))}
                value={filterAgent}
                onChange={setFilterAgent}
              />
              <TStatusFilter
                label="Category"
                options={CUSTOMER_TYPE_OPTIONS}
                value={filterCategory}
                onChange={setFilterCategory}
              />
            </TSearchBar>
          )
        }
        headerActions={
          isCustomerDetailMode ? undefined : (
            <>
              {canCreate && (
                <Button
                  variant="contained"
                  size="small"
                  startIcon={<AddIcon />}
                  onClick={handleNewCustomer}
                  sx={{ mr: 1 }}
                >
                  Add Customer
                </Button>
              )}
            </>
          )
        }
        onRefresh={() => {
          queryClient.invalidateQueries({ queryKey: ["customers"] });
        }}
        isLoading={isLoading}
        {...(isCustomerDetailMode
          ? { children: detailPanel }
          : { children: customerTablePanel })}
      />
      <TConfirmDialog {...confirmDialog.dialogProps} />
      <RejectReasonDialog
        open={rejectOpen}
        title="Reject customer"
        reason={rejectReason}
        onReasonChange={setRejectReason}
        onClose={() => setRejectOpen(false)}
        onSubmit={() => {
          if (selectedCustomer?.approval_id && !decideMutation.isPending)
            decideMutation.mutate({ approvalId: selectedCustomer.approval_id, approve: false });
        }}
        pending={decideMutation.isPending}
        placeholder="e.g. The bank account number is wrong"
        note="A reason is required. Once the customer is corrected and saved, it comes back for approval."
      />

      <TActivityHistoryPanel
        open={activityHistoryOpen}
        onClose={() => setActivityHistoryOpen(false)}
        entityType="customer"
        entityId={selectedCustomer?.id}
        actionLabels={{
          create: "Customer created",
          update: "Customer updated",
          delete: "Customer deleted",
        }}
      />
    </>
  );
}
