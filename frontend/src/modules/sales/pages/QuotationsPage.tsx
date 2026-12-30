/**
 * QuotationsPage - Refactored to use Tijaero-style reusable components
 */

import { usePermission } from "@/auth/permissions";
import { useCurrencyStore } from "@/state/currencyStore";
import { formatDateTimeReadable } from "@/utils/formatters";
import {
  TChip,
  ActionToolbar,
  canPrintDocument,
  DetailPanelHeader,
  EmptyState,
  FormSection,
  getStatusProps,
  handleApiError,
  MasterDetailLayout,
  modernTableStyles,
  QUOTATION_STATUS_FILTER_OPTIONS,
  showErrorToast,
  showSuccessToast,
  TConfirmDialog,
  TCurrency,
  TDate,
  TPrintButton,
  TPrintPreviewDialog,
  TStatusChip,
  TStatusFilter,
  TRemarkField,
  useCrudMutation,
  useMasterDetailState,
  useTConfirmDialog,
  TEmailDialog,
  TActivityHistoryPanel,
  TDataGrid,
  type TDataGridColumn,
  continueOrReveal,
  TSearchField,
  TFilterDraft,
  TDatePicker,
  TSearchBar,
  getPaymentTermsLabel,
} from "@/components/tijaero";
import { useReferenceData } from "@/hooks";
import { minimumPriceApi } from "@/modules/inventory/api";
import { SHIPMENT_METHODS, getShipmentMethodLabel } from "@/modules/customers/shipping";
import { customerDisplayName } from "@/modules/customers/types";
import { EntityLink, EntityPeekButton } from "@/components/tijaero/peek";
import {
  Add as AddIcon,
  ArrowBack as ArrowBackIcon,
  Delete as DeleteIcon,
  Save as SaveIcon,
  Description as QuoteIcon,
  LocalShipping as POIcon,
  Receipt as TaxIcon,
  Send as SendIcon,
  ThumbDown as RejectIcon,
  CheckCircleOutline as ApproveIcon,
  Email as EmailIcon,
  History as HistoryIcon,
  OpenInNew as OpenInNewIcon,
} from "@mui/icons-material";
import {
  Autocomplete,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  IconButton,
  InputAdornment,
  MenuItem,
  Paper,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  Tooltip,
  Typography,
} from "@mui/material";
import type { GridRenderCellParams } from "@mui/x-data-grid";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import type { GridPaginationModel } from "@mui/x-data-grid";
import { useDebounce } from "@/hooks";
import { fetchAllPages } from "@/utils/fetchAllPages";
import { format } from "date-fns";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { quotationApi } from "../quotation-api";
import { type PricedLine, priceForProfit, profitPercent, totalProfit } from "../quoteCost";
import PaymentTermField from "../components/PaymentTermField";
import ProfitPercentField from "../components/ProfitPercentField";
import {
  QUOTE_TYPE_LABELS,
  QuoteType,
  SalesQuote,
  SalesQuoteCreate,
  SalesQuoteItemCreate,
} from "../quotation-types";

import CancelIcon from "@mui/icons-material/Cancel";
import CloneIcon from "@mui/icons-material/ContentCopy";
// Line item type
interface ItemFormData {
  product_id: number;
  quantity: number;
  selling_price: number;
  minimum_selling_price: number;
  warrenty_month: string;
  min_price?: number;
  max_price?: number;
  is_price_estimate: boolean;
  description?: string;
  discount_percent: number;
  tax_rate: number;
  price_tier_id?: number;
}

// Initial form data
const getEmptyQuoteForm = (quoteType: QuoteType): Partial<SalesQuoteCreate> => ({
  quote_type: quoteType,
  customer_id: 0,
  valid_until: "",
  expected_delivery_date: "",
  payment_term_days: null,
  shipment_method: null,
  is_estimate: quoteType === "quotation",
  remarks: "",
  customer_notes: "",
  special: false,
  items: [],
});

// A quotation needs no approval: it is printed / emailed to send it. Rejected and expired ones stay in.
const canPrintQuote = (status?: string) =>
  status === "created" || status === "confirmed" || canPrintDocument(status, ["rejected", "expired"]);

export default function QuotationsPage() {
  const currencySymbol = useCurrencyStore((s) => s.symbol);
  const queryClient = useQueryClient();
  const location = useLocation();
  const navigate = useNavigate();

  const pageQuoteType: QuoteType = 'quotation';
  const pageTitle = 'Quotations';

  // Line items state
  const [lineItems, setLineItems] = useState<ItemFormData[]>([]);
  // True only when user has actively modified line items (not just loaded them for editing)
  const [lineItemsDirty, setLineItemsDirty] = useState(false);

  // Tax state (same as SalesPage)
  const [taxMode, setTaxMode] = useState<"inclusive" | "exclusive" | "none">("none");
  const [taxRate, setTaxRate] = useState<number>(0);
  const effectiveTaxRate = taxMode !== "none" ? taxRate : 0;

  // Filter states - all filters apply live as the user types/selects, no
  // separate "Search" step needed.
  const [filterStatus, setFilterStatus] = useState<string | null>(null);
  const [filterCustomerId, setFilterCustomerId] = useState<number | null>(null);
  const [filterDateFrom, setFilterDateFrom] = useState("");
  const [filterDateTo, setFilterDateTo] = useState("");

  // Print Dialog State
  const [printDialogOpen, setPrintDialogOpen] = useState(false);
  const [emailDialogOpen, setEmailDialogOpen] = useState(false);
  const [selectedQuoteForPrint, setSelectedQuoteForPrint] = useState<SalesQuote | null>(null);

  const [rejectDialogOpen, setRejectDialogOpen] = useState(false);
  const [rejectReason, setRejectReason] = useState("");

  // Permissions
  const canCreate = usePermission("quotations", "create");
  const canUpdate = usePermission("quotations", "update");
  // Cost/margin is sensitive — only shown to users with cost_price:view
  // (same permission gate used on the Sales Stock dashboard).
  const canViewCost = usePermission("cost_price", "view");

  // Confirm dialogs
  const confirmDialog = useTConfirmDialog();



  // Use reusable state hook
  const {
    searchQuery,
    setSearchQuery,
    selectedItem: selectedQuote,
    setSelectedItem: setSelectedQuote,
    isEditing,
    setIsEditing,
    isCreating,
    setIsCreating,
    hasChanges,
    formData,
    setFormData,
    handleSelectItem: handleSelectQuote,
    handleNew: handleNewQuote,
    handleCancel: baseHandleCancel,
    handleStartEdit,
    markAsSaved,
  } = useMasterDetailState<SalesQuote, Partial<SalesQuoteCreate>>({
    initialFormData: getEmptyQuoteForm(pageQuoteType),
    resetFormFromItem: (quote) => quote,
    defaultSortField: "created_date",
    confirmUnsavedChanges: async () => {
      return await confirmDialog.confirm({
        title: "Unsaved Changes",
        message: "You have unsaved changes. Are you sure you want to discard them?",
        confirmText: "Discard",
        confirmColor: "error",
      });
    },
    extraDirty: lineItemsDirty,
    onDiscard: () => { setLineItems([]); setLineItemsDirty(false); },
  });

  // Activity History is opened on demand from a detail icon next to the
  // Workflow Timeline section title, rather than shown inline.
  const [activityHistoryOpen, setActivityHistoryOpen] = useState(false);

  // OPTIMIZED: Use aggregated reference data endpoint instead of separate API calls
  const { data: refData } = useReferenceData(["products", "customers"], { productsLimit: 2000 });
  const products = refData?.products || [];
  const customers = refData?.customers || [];

  const handleClearFilters = useCallback(() => {
    setSearchQuery("");
    setFilterStatus(null);
    setFilterCustomerId(null);
    setFilterDateFrom("");
    setFilterDateTo("");
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Server-side paging: only the visible page is fetched; search, filters and sorting run in the
  // database and the API returns the total for the footer ("1-25 of N").
  const [paging, setPaging] = useState<GridPaginationModel>({ page: 0, pageSize: 25 });
  const [sort, setSort] = useState<{ field: string; sort: "asc" | "desc" } | null>(null);
  const debouncedSearch = useDebounce(searchQuery, 300);

  useEffect(() => {
    setPaging((m) => (m.page === 0 ? m : { ...m, page: 0 }));
  }, [debouncedSearch, filterStatus, filterCustomerId, filterDateFrom, filterDateTo, sort]);

  // Grid column -> sortable server column
  const SERVER_SORT: Record<string, string> = {
    quote_no: "quote_no", customer_display_name: "customer_name",
    created_date: "created_date", valid_until: "valid_until", status: "status", total_amount: "total_amount",
  };
  const pageParams = (page: number, size: number) => ({
    quote_type: pageQuoteType,
    search: debouncedSearch.trim(),
    status: (filterStatus ?? undefined) as never,
    customer_id: filterCustomerId ?? undefined,
    date_from: filterDateFrom || undefined,
    date_to: filterDateTo || undefined,
    sort_by: sort ? SERVER_SORT[sort.field] : undefined,
    order: sort?.sort,
    page: page + 1,
    per_page: size,
  });

  const { data: quotesData, isFetching: isLoading } = useQuery({
    queryKey: [
      "sales-quotes", pageQuoteType, "paged", paging.page, paging.pageSize, debouncedSearch.trim(), filterStatus,
      filterCustomerId, filterDateFrom, filterDateTo, sort?.field, sort?.sort,
    ],
    queryFn: () => quotationApi.getAll(pageParams(paging.page, paging.pageSize)),
    placeholderData: keepPreviousData,
    staleTime: 30 * 1000,
  });

  // Fetch selected quote with items
  const { data: selectedQuoteDetails } = useQuery({
    queryKey: ["sales-quote-details", selectedQuote?.id],
    queryFn: () => quotationApi.getById(selectedQuote!.id),
    enabled: !!selectedQuote?.id && !isCreating && !isEditing,
  });

  // Required/ordered/received/reserved/available/outstanding per item —
  // the procurement + stock-reservation traceability panel.
  const { data: procurementSummary } = useQuery({
    queryKey: ["sales-quote-procurement-summary", selectedQuote?.id],
    queryFn: () => quotationApi.getProcurementSummary(selectedQuote!.id),
    enabled: !!selectedQuote?.id && !!selectedQuote.approval && !isCreating && !isEditing,
  });

  // Reset selection and form on mount
  useEffect(() => {
    handleSelectQuote(null as unknown as SalesQuote);
    setLineItems([]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pageQuoteType]);

  // Populate line items when quote details are loaded
  useEffect(() => {
    if (selectedQuoteDetails?.items && !isCreating && !isEditing) {
      setLineItems(selectedQuoteDetails.items.map((item) => ({
        product_id: item.product_id,
        quantity: item.quantity,
        selling_price: Number(item.selling_price),
        minimum_selling_price: Number(item.minimum_selling_price),
        warrenty_month: item.warrenty_month,
        min_price: Number(item.minimum_selling_price),
        max_price: 0,
        is_price_estimate: item.is_price_estimate,
        description: item.description || "",
        discount_percent: item.discount_percentage || 0,
        tax_rate: 0,
      })));
      // Loading existing items is NOT a user change — keep lineItemsDirty false
      setLineItemsDirty(false);
    }
  }, [selectedQuoteDetails, isCreating, isEditing]);

  // Filter and sort
  const filteredQuotes: SalesQuote[] = useMemo(() => (quotesData?.items || []).filter(Boolean), [quotesData?.items]);

  // Handle navigation state: auto-select a specific quote (e.g. from another page)
  const navStateHandled = useRef(false);
  useEffect(() => {
    const navState = location.state as { selectedQuoteId?: number } | null;
    if (navState?.selectedQuoteId && !navStateHandled.current) {
      navStateHandled.current = true;
      quotationApi
        .getById(navState.selectedQuoteId)
        .then((targetQuote) => handleSelectQuote(targetQuote))
        .catch(() => showErrorToast("Could not open that quotation"));
      // Clear navigation state to prevent re-triggering
      window.history.replaceState({}, document.title);
    }
  }, [location.state, handleSelectQuote]);

  // No tab changes, form reset handled elsewhere

  // Helper functions
  const getCustomerName = (customerId: number) => {
    return customerDisplayName(customers?.find((c) => c.id === customerId)) || `Customer #${customerId}`;
  };

  // Calculate gross total (before item discounts)
  const calculateGrossTotal = () =>
    lineItems.reduce((sum, item) => sum + item.quantity * item.selling_price, 0);

  // Calculate total item discounts
  const calculateTotalItemDiscounts = () =>
    lineItems.reduce((sum, item) => {
      const gross = item.quantity * item.selling_price;
      return sum + gross * ((item.discount_percent || 0) / 100);
    }, 0);

  // Calculate line items total (after item discounts)
  const calculateLineItemsTotal = () =>
    lineItems.reduce((sum, item) => {
      const gross = item.quantity * item.selling_price;
      return sum + gross * (1 - (item.discount_percent || 0) / 100);
    }, 0);

  // Pre-costs, only for users with cost_price:view. A saved line keeps the cost it was priced on; the server
  // gives a new one today's.
  const isForm = isCreating || isEditing;
  const { data: savedCosts } = useQuery({
    queryKey: ["sales-quote-details", selectedQuote?.id, "costs"],
    queryFn: () => quotationApi.getCosts(selectedQuote!.id),
    enabled: canViewCost && !!selectedQuote?.id && !isCreating,
  });
  const lineProductIds = [...new Set(lineItems.map((i) => i.product_id).filter(Boolean))].sort((a, b) => a - b);
  const { data: preCosts } = useQuery({
    queryKey: ["quote-pre-costs", lineProductIds],
    queryFn: () => quotationApi.getPreCosts(lineProductIds),
    enabled: canViewCost && isForm && lineProductIds.length > 0,
    placeholderData: keepPreviousData,
    staleTime: 0,
  });
  /** undefined = still loading, null = no cost is known */
  const costOf = (productId: number): number | null | undefined => {
    const saved = isCreating ? undefined : savedCosts?.find((c) => c.product_id === productId)?.unit_cost;
    if (saved != null) return saved;
    if (!isForm) return savedCosts ? null : undefined;
    return preCosts?.find((c) => c.product_id === productId)?.unit_cost;
  };
  const pricedLine = (item: ItemFormData): PricedLine => ({
    quantity: item.quantity,
    price: item.selling_price,
    discountPercent: item.discount_percent || 0,
    includedTaxRate: taxMode === "inclusive" ? effectiveTaxRate : 0,
  });
  const costText = (cost: number | null | undefined) =>
    cost === undefined ? "" : cost ? <TCurrency value={cost} showSymbol={false} /> : (
      <Typography variant="body2" color="warning.main" noWrap>No cost</Typography>
    );

  // Mutations
  const createMutation = useCrudMutation({
    mutationFn: (data: SalesQuoteCreate) => quotationApi.create(data),
    getInvalidateQueryKeys: () => [["sales-quotes", pageQuoteType]],
    getSuccessMessage: (newQuote: SalesQuote) => `${QUOTE_TYPE_LABELS[newQuote.quote_type]} created successfully`,
    errorMessage: "Failed to create quote",
    onSuccess: (newQuote: SalesQuote) => {
      handleSelectQuote(newQuote);
      setIsCreating(false);
      setLineItems([]);
    },
  });

  const updateMutation = useCrudMutation({
    mutationFn: ({ id, data }: { id: number; data: Partial<SalesQuoteCreate> }) =>
      quotationApi.update(id, data),
    getInvalidateQueryKeys: () => [["sales-quotes", pageQuoteType]],
    successMessage: "Quote updated successfully",
    errorMessage: "Failed to update quote",
    onSuccess: (updatedQuote: SalesQuote) => {
      setSelectedQuote(updatedQuote);
      setFormData(updatedQuote);
      markAsSaved();
      setIsEditing(false);
      setLineItemsDirty(false);
      setLineItems([]);
      queryClient.invalidateQueries({ queryKey: ["sales-quote-details", updatedQuote.id] });
    },
  });

  // ==================== Workflow Mutations ====================

  const rejectMutation = useCrudMutation({
    mutationFn: ({ id, data }: { id: number; data: { reason: string } }) =>
      quotationApi.rejectWithOptions(id, data),
    getInvalidateQueryKeys: () => [["sales-quotes", pageQuoteType], ["sales-quote-details"]],
    successMessage: "Quote rejected",
    errorMessage: "Failed to reject",
    onSuccess: (updatedQuote: SalesQuote) => {
      handleSelectQuote(updatedQuote);
      setRejectDialogOpen(false);
      setRejectReason("");
    },
  });

  const markSentMutation = useCrudMutation({
    mutationFn: (id: number) => quotationApi.markAsSent(id),
    getInvalidateQueryKeys: () => [["sales-quotes", pageQuoteType], ["sales-quote-details"]],
    successMessage: "Quotation marked as sent",
    errorMessage: "Failed to mark as sent",
    onSuccess: (updatedQuote: SalesQuote) => {
      handleSelectQuote(updatedQuote);
    },
  });

  const confirmMutation = useCrudMutation({
    mutationFn: (id: number) => quotationApi.confirm(id),
    getInvalidateQueryKeys: () => [["sales-quotes", pageQuoteType], ["sales-quote-details"]],
    successMessage: "Quotation confirmed",
    errorMessage: "Failed to confirm quotation",
    onSuccess: (updatedQuote: SalesQuote) => {
      handleSelectQuote(updatedQuote);
    },
  });

  // ==================== Workflow Handlers ====================

  const [releasingReservation, setReleasingReservation] = useState(false);

  // Explicit release of stock reserved for this quotation's procurement —
  // never automatic. Available to any active quotation (most relevant once
  // cancelled or when an authorized user decides to free up committed stock).
  const handleReleaseReservation = useCallback(async () => {
    if (!selectedQuote) return;
    const confirmed = await confirmDialog.confirm({
      title: "Release Reserved Stock",
      message: `This returns any stock received for ${selectedQuote.quote_no}'s procurement back to the general available pool, so other customers can purchase it. Continue?`,
      confirmText: "Release Reservation",
      confirmColor: "warning",
    });
    if (!confirmed) return;
    setReleasingReservation(true);
    try {
      const result = await quotationApi.releaseReservation(selectedQuote.id);
      showSuccessToast(result.message);
      queryClient.invalidateQueries({ queryKey: ["sales-quote-procurement-summary", selectedQuote.id] });
      queryClient.invalidateQueries({ queryKey: ["sales-quote-details", selectedQuote.id] });
    } catch (err: unknown) {
      showErrorToast(handleApiError(err as Error, "Failed to release reservation"));
    } finally {
      setReleasingReservation(false);
    }
  }, [selectedQuote, confirmDialog, queryClient]);

  const handleRejectSubmit = useCallback(() => {
    if (!selectedQuote) return;
    rejectMutation.mutate({
      id: selectedQuote.id,
      data: { reason: rejectReason.trim() },
    });
  }, [selectedQuote, rejectReason, rejectMutation]);

  // Created -> Mark as Sent -> Confirm / Reject. A rejected or expired quotation can be cloned into a new one.
  // Purchase / sales orders are not made from quotations.
  const getAvailableActions = useCallback((): string[] => {
    if (!selectedQuote || isCreating || isEditing) return [];
    switch (selectedQuote.status) {
      case "created":
        return ["send"];
      case "sent":
        return ["confirm", "reject"];
      case "rejected":
      case "expired":
        return ["clone"];
      default:
        return [];
    }
  }, [selectedQuote, isCreating, isEditing]);

  // Opens New Quotation filled in from this one; the expiry date is picked again.
  const handleClone = useCallback(async () => {
    const source = selectedQuoteDetails;
    if (!source || !(await handleNewQuote())) return;
    const today = format(new Date(), "yyyy-MM-dd");
    setFormData({
      ...getEmptyQuoteForm(pageQuoteType),
      customer_id: source.customer_id,
      expected_delivery_date:
        source.expected_delivery_date && source.expected_delivery_date >= today ? source.expected_delivery_date : "",
      payment_term_days: source.payment_term_days ?? null,
      shipment_method: source.shipment_method ?? null,
      customer_notes: source.customer_notes || "",
      special: source.special,
    });
    setTaxMode((source.tax_mode as "none" | "inclusive" | "exclusive") || "none");
    setTaxRate(source.tax_rate || 0);
    setLineItems(
      source.items
        .filter((item) => item.item_status !== "cancelled")
        .map((item) => ({
          product_id: item.product_id,
          quantity: item.quantity,
          selling_price: Number(item.selling_price),
          minimum_selling_price: Number(item.minimum_selling_price),
          warrenty_month: item.warrenty_month,
          min_price: Number(item.minimum_selling_price),
          max_price: 0,
          is_price_estimate: item.is_price_estimate,
          description: item.description || "",
          discount_percent: item.discount_percentage || 0,
          tax_rate: 0,
        })),
    );
    setLineItemsDirty(true);
    showSuccessToast(`Copied from ${source.quote_no}. Pick an expiry date and save.`);
  }, [selectedQuoteDetails, handleNewQuote, setFormData, pageQuoteType]);

  const handleMarkSent = async () => {
    if (!selectedQuote || markSentMutation.isPending) return;
    const confirmed = await confirmDialog.confirm({
      title: "Mark as sent",
      message: `Mark ${selectedQuote.quote_no} as sent to the customer? It cannot be edited after that.`,
      confirmText: "Mark Sent",
    });
    if (confirmed) markSentMutation.mutate(selectedQuote.id);
  };

  // Handlers
  const handleDiscardChanges = useCallback(async () => {
    if ((isEditing || isCreating) && hasChanges) {
      const confirmed = await confirmDialog.confirm({
        title: "Unsaved Changes",
        message: "You have unsaved changes. Are you sure you want to discard them?",
        confirmText: "Discard",
        confirmColor: "error",
      });
      if (!confirmed) return;
    }

    // Cancelling out of "New Quote" should return to the browse table, not
    // auto-open the first quote the way useMasterDetailState's generic
    // handleCancel does (that made sense for the old always-visible detail
    // panel, but not here). Cancelling out of editing an existing quote
    // still just reverts its form, which the generic handler already does
    // correctly.
    if (isCreating) {
      setIsCreating(false);
      setIsEditing(false);
      setSelectedQuote(null);
    } else {
      baseHandleCancel(filteredQuotes);
    }
    setLineItems([]);
    setTaxMode("none");
    setTaxRate(0);
  }, [baseHandleCancel, filteredQuotes, isEditing, isCreating, hasChanges, confirmDialog, setIsCreating, setIsEditing, setSelectedQuote]);

  // Returns to the browse table from the detail view.
  const handleBackToQuotes = useCallback(() => {
    setSelectedQuote(null);
    if (isCreating) {
      setIsCreating(false);
      setIsEditing(false);
    }
    setLineItems([]);
    setTaxMode("none");
    setTaxRate(0);
  }, [isCreating, setSelectedQuote, setIsCreating, setIsEditing]);

  const handleEdit = useCallback(() => {
    if (selectedQuote) {
      setFormData({
        quote_type: selectedQuote.quote_type,
        customer_id: selectedQuote.customer_id,
        valid_until: selectedQuote.valid_until,
        expected_delivery_date: selectedQuote.expected_delivery_date || "",
        payment_term_days: selectedQuote.payment_term_days ?? null,
        shipment_method: selectedQuote.shipment_method ?? null,
        is_estimate: selectedQuote.is_estimate,
        remarks: selectedQuote.remarks || "",
        customer_notes: selectedQuote.customer_notes || "",
        special: selectedQuote.special,
      });
      setTaxMode((selectedQuote.tax_mode as "none" | "inclusive" | "exclusive") || "none");
      setTaxRate(selectedQuote.tax_rate || 0);
      setLineItemsDirty(false);
      handleStartEdit();
    }
  }, [selectedQuote, setFormData, handleStartEdit]);

  // Spans the whole save so a double-click cannot send two creates/updates
  // before the mutation's pending state has re-rendered the button.
  const saveInFlightRef = useRef(false);

  const handleSave = useCallback(() => {
    if (saveInFlightRef.current) return;
    if (!formData.customer_id || formData.customer_id === 0) {
      showErrorToast("Please select a customer");
      return;
    }

    if (lineItems.length === 0) {
      showErrorToast("Please add at least one item");
      return;
    }

    if (lineItems.some((item) => !item.product_id)) {
      showErrorToast("Select a product for every line, or remove the empty line.");
      return;
    }

    // Validate minimum prices
    const invalidItems = lineItems.filter(item =>
      item.minimum_selling_price > 0 && item.selling_price < item.minimum_selling_price
    );

    if (invalidItems.length > 0) {
      const product = products?.find(p => p.id === invalidItems[0].product_id);
      showErrorToast(`Price for ${product?.name || 'item'} cannot be less than minimum price (${invalidItems[0].minimum_selling_price})`);
      return;
    }

    const items: SalesQuoteItemCreate[] = lineItems.map((item) => ({
      product_id: item.product_id,
      quantity: item.quantity,
      selling_price: item.selling_price,
      minimum_selling_price: item.minimum_selling_price,
      warrenty_month: item.warrenty_month,
      is_price_estimate: item.is_price_estimate,
      description: item.description,
      discount_percent: item.discount_percent || 0,
      price_tier_id: item.price_tier_id,
    }));

    const header = { ...formData, expected_delivery_date: formData.expected_delivery_date || null };
    const releaseGuard = { onSettled: () => { saveInFlightRef.current = false; } };
    if (isCreating) {
      saveInFlightRef.current = true;
      createMutation.mutate({
        ...header,
        items,
        tax_mode: taxMode,
        tax_rate: effectiveTaxRate,
      } as SalesQuoteCreate, releaseGuard);
    } else if (isEditing && selectedQuote) {
      saveInFlightRef.current = true;
      updateMutation.mutate({
        id: selectedQuote.id,
        data: { ...header, items, tax_mode: taxMode, tax_rate: effectiveTaxRate, expected_version: selectedQuote.version } as never,
      }, releaseGuard);
    }
  }, [formData, lineItems, isCreating, isEditing, selectedQuote, createMutation, updateMutation]);

  // Add line item
  const handleAddLineItem = () => {
    setLineItemsDirty(true);
    setLineItems(
      [
        ...lineItems,
        {
          product_id: 0,
          quantity: 1,
          selling_price: 0,
          minimum_selling_price: 0,
          warrenty_month: "",
          is_price_estimate: formData.quote_type === "quotation",
          discount_percent: 0,
          tax_rate: 0,
          price_tier_id: undefined,
        },
      ]
    );
  };

  // Update line item
  const handleUpdateLineItem = async (index: number, field: keyof ItemFormData, value: unknown) => {
    // For non-product fields, update immediately
    if (field !== "product_id") {
      setLineItemsDirty(true);
      setLineItems(prev => {
        const updated = [...prev];
        updated[index] = { ...updated[index], [field]: value } as ItemFormData;

        return updated;
      });
      return;
    }

    // For product selection, fetch minimum price from MinimumPrice table
    if (field === "product_id" && value) {
      setLineItemsDirty(true);
      const product = products?.find((p) => p.id === value);
      if (product) {
        setLineItems(prev => {
          const updated = [...prev];
          updated[index] = {
            ...updated[index],
            product_id: value as number,
            price_tier_id: undefined,
            selling_price: product.selling_price || 0,
          } as ItemFormData;
          return updated;
        });

        const setMinPrice = (minSellingPrice: number) =>
          setLineItems(prev => {
            const updated = [...prev];
            updated[index].min_price = minSellingPrice;
            updated[index].minimum_selling_price = minSellingPrice;
            return updated;
          });
        try {
          // Fetch the current minimum price from the MinimumPrice table
          const minPriceData = await minimumPriceApi.getCurrent(product.id);
          // Update minimum price fields only — keep selling_price as product catalogue price
          setMinPrice(minPriceData?.minimum_price || 0);
          if (!minPriceData) {
            showErrorToast("No minimum price set for this product. Please set a minimum price first.");
          }
        } catch (error) {
          setMinPrice(0);
        }
      }
    }
  };

  // Remove line item
  const handleRemoveLineItem = (index: number) => {
    setLineItemsDirty(true);
    setLineItems(lineItems.filter((_, i) => i !== index));
  };

  // Only a quotation that was not sent yet can be edited.
  const canEditQuote = selectedQuote?.status === "created";

  // Whether we're showing a single quote's detail view (selected or being
  // created) instead of the browse table.
  const isQuoteDetailMode = !!selectedQuote || isCreating;

  // The table sorts by whichever column the user clicks; the Customer
  // column displays a looked-up name rather than the raw customer_id, so it
  // needs that name as its own field for the grid to sort on correctly.
  const quoteRows = useMemo(
    () =>
      filteredQuotes.map((quote) => ({
        ...quote,
        customer_display_name: getCustomerName(quote.customer_id),
      })),
    [filteredQuotes, customers] // eslint-disable-line react-hooks/exhaustive-deps
  );

  // Browse mode: a full-width table of every quote. Sorting is done
  // per-column via the grid's own column header menu, not a separate
  // "Sort by" control.
  const quoteColumns: TDataGridColumn<(typeof quoteRows)[number]>[] = useMemo(
    () => [
      { field: "quote_no", header: "Quote No", width: 150 },
      { field: "customer_display_name", header: "Customer", flex: 1, minWidth: 180 },
      {
        field: "created_date",
        header: "Date",
        width: 130,
        renderCell: (params: GridRenderCellParams<(typeof quoteRows)[number]>) => (
          <TDate value={params.row.created_date_time || params.row.created_date} format="short" />
        ),
      },
      {
        field: "valid_until",
        header: "Expiry Date",
        width: 130,
        renderCell: (params: GridRenderCellParams<(typeof quoteRows)[number]>) => (
          <TDate value={params.row.valid_until} format="short" />
        ),
      },
      {
        field: "status",
        header: "Status",
        width: 150,
        align: "center",
        headerAlign: "center",
        renderCell: (params: GridRenderCellParams<(typeof quoteRows)[number]>) => (
          <TStatusChip status={params.row.status} statusMap="quoteStatus" size="small" />
        ),
      },
      {
        field: "total_amount",
        header: "Total",
        width: 140,
        align: "right",
        headerAlign: "right",
        renderCell: (params: GridRenderCellParams<(typeof quoteRows)[number]>) => (
          <TCurrency value={params.row.total_amount} />
        ),
      },
      {
        field: "view",
        header: "",
        width: 56,
        sortable: false,
        align: "center",
        headerAlign: "center",
        renderCell: (params: GridRenderCellParams<(typeof quoteRows)[number]>) => (
          <Tooltip title="Open">
            <IconButton
              size="small"
              onClick={(e) => {
                e.stopPropagation();
                handleSelectQuote(params.row);
              }}
            >
              <OpenInNewIcon fontSize="small" color="action" />
            </IconButton>
          </Tooltip>
        ),
      },
    ],
    [handleSelectQuote]
  );

  const quoteTablePanel = (
    <Box sx={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
      <Box sx={{ flex: 1, overflow: "hidden", display: "flex" }}>
        <TDataGrid
          rows={quoteRows}
          columns={quoteColumns}
          loading={isLoading}
          serverPagination={{ rowCount: quotesData?.total ?? 0, paginationModel: paging, onPaginationModelChange: setPaging }}
          onServerSortChange={setSort}
          exportAllRows={() =>
            fetchAllPages((page) => quotationApi.getAll(pageParams(page, 200)).then((r) => ({ items: r.items, pages: r.pages }))).then((rows) =>
              rows.map((quote) => ({
                ...quote,
                customer_display_name: getCustomerName(quote.customer_id),
              }))
            )
          }
          onRowClick={(row) => handleSelectQuote(row)}
          pageSizeOptions={[10, 25, 50, 100]}
          pageSize={25}
          emptyMessage="No quotes found"
          autoHeight={false}
          height="100%"
        />
      </Box>
    </Box>
  );

  // Render detail panel
  const renderDetailPanel = () => {
    return (
      <Box sx={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
        <DetailPanelHeader
          breadcrumbs={[
            { label: "Sales" },
            { label: "Quotations", href: "/sales/quotations" },
            ...(selectedQuote || isCreating
              ? [{ label: isCreating ? "New Quotation" : selectedQuote?.quote_no || "" }]
              : []),
          ]}
          title={selectedQuote ? selectedQuote.quote_no : ""}
          titleIcon={<QuoteIcon color="primary" />}
          isCreating={isCreating}
          createTitle="New Quotation"
          noSelectionTitle="Select a Quotation"
          chips={
            selectedQuote
              ? (() => {
                const s = getStatusProps(selectedQuote.status || "created", "quoteStatus");
                return [{ label: s.label, color: s.color }];
              })()
              : []
          }
        />

        <ActionToolbar
          canCreate={canCreate}
          canUpdate={canUpdate && canEditQuote}
          isEditing={isEditing}
          isCreating={isCreating}
          hasSelection={!!selectedQuote}
          onAdd={handleNewQuote}
          onEdit={handleEdit}
          onSave={undefined}
          onCancel={undefined}
          isSaving={createMutation.isPending || updateMutation.isPending}
          endActions={
            isCreating || isEditing ? (
              <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                <Button aria-label="Cancel" title="Cancel" sx={{ minWidth: 36, px: 1 }} variant="contained" color="error" 
                  size="small"
                  onClick={handleDiscardChanges}
                  disabled={createMutation.isPending || updateMutation.isPending}><CancelIcon fontSize="small" /></Button>
                <Button aria-label="Save" title="Save" sx={{ minWidth: 36, px: 1 }}
                  size="small"
                  variant="contained"
                  color="success"
                  onClick={() =>
                    continueOrReveal(
                      !!(formData.customer_id && formData.valid_until && lineItems.length > 0),
                      handleSave,
                    )
                  }
                  disabled={createMutation.isPending || updateMutation.isPending}><SaveIcon fontSize="small" /></Button>
              </Box>
            ) : selectedQuote && !isCreating && !isEditing ? (
              <Box sx={{ display: "flex", gap: 0.5, alignItems: "center", flexWrap: "wrap" }}>
                {/* Workflow Action Buttons */}
                {getAvailableActions().includes('confirm') && (
                  <Tooltip title="The customer accepted this quotation">
                    <Button size="small" variant="contained" color="success" startIcon={<ApproveIcon />}
                      onClick={() => confirmMutation.mutate(selectedQuote.id)}
                      disabled={confirmMutation.isPending}>
                      Confirm
                    </Button>
                  </Tooltip>
                )}
                {getAvailableActions().includes('send') && (
                  <Tooltip title="Mark as sent to the customer. It cannot be edited after that.">
                    <Button size="small" variant="contained" color="primary" startIcon={<SendIcon />}
                      onClick={handleMarkSent}
                      disabled={markSentMutation.isPending}>
                      Mark as Sent
                    </Button>
                  </Tooltip>
                )}
                {getAvailableActions().includes('reject') && (
                  <Tooltip title="Reject Quotation">
                    <Button size="small" variant="outlined" color="error" startIcon={<RejectIcon />}
                      onClick={() => setRejectDialogOpen(true)}>
                      Reject
                    </Button>
                  </Tooltip>
                )}
                {getAvailableActions().includes('clone') && (
                  <Tooltip title="Copy this quotation into a new one">
                    <Button size="small" variant="outlined" color="primary" startIcon={<CloneIcon />}
                      onClick={handleClone}
                      disabled={!selectedQuoteDetails}>
                      Clone
                    </Button>
                  </Tooltip>
                )}
                {/* While the sent quotation awaits Confirm / Reject, no other button shows */}
                {!getAvailableActions().includes('confirm') && (<>
                {/* Customer advance — only once the quotation was sent */}
                {canPrintQuote(selectedQuote.status) && (<Tooltip title={!canPrintQuote(selectedQuote.status) ? `Cannot email: quotation is ${(selectedQuote.status || "").replace(/_/g, " ")}` : "Send via Email"}>
                  <span>
                    <Button size="small" variant="outlined" color="primary" startIcon={<EmailIcon />}
                      disabled={!canPrintQuote(selectedQuote.status)}
                      onClick={() => setEmailDialogOpen(true)}>
                      Email
                    </Button>
                  </span>
                </Tooltip>)}
                <Divider orientation="vertical" flexItem sx={{ mx: 0.5 }} />
                <TPrintButton
                  documentType="quotation"
                  documentId={selectedQuote.id}
                  disabled={!canPrintQuote(selectedQuote.status)}
                  disabledReason={`Cannot print: quotation is ${(selectedQuote.status || "").replace(/_/g, " ")}`}
                  onClick={() => {
                    setSelectedQuoteForPrint(selectedQuote);
                    setPrintDialogOpen(true);
                  }}
                />
                </>)}
              </Box>
            ) : undefined
          }
        />

        <Box sx={{ flex: 1, overflow: "auto", p: 1.5 }}>
          {!selectedQuote && !isCreating ? (
            <EmptyState
              icon={<QuoteIcon sx={{ fontSize: 48 }} />}
              message="Select a quote from the list or create a new one"
            />
          ) : isCreating || isEditing ? (
            renderFormContent()
          ) : (
            renderViewContent()
          )}
        </Box>
      </Box>
    );
  };

  // Render view content (without header/toolbar)
  const renderViewContent = () => {
    if (!selectedQuote) return null;
    const quote = selectedQuote;

    // Calculate totals from items (after item discounts, before tax)
    const calculateTotal = () => {
      if (!selectedQuoteDetails?.items) return quote.total_amount;
      return selectedQuoteDetails.items.reduce((sum, item) => {
        const lineGross = item.quantity * Number(item.selling_price);
        return sum + lineGross * (1 - (item.discount_percentage || 0) / 100);
      }, 0);
    };
    const savedLine = (item: { quantity: number; selling_price: number; discount_percentage?: number }): PricedLine => ({
      quantity: item.quantity,
      price: Number(item.selling_price),
      discountPercent: Number(item.discount_percentage || 0),
      includedTaxRate: quote.tax_mode === "inclusive" ? Number(quote.tax_rate || 0) : 0,
    });

    return (
      <>
        {/* Quote Information */}
        <FormSection title="Quote Information" columns={2}>
          <TextField
            label="Quote Number"
            size="small"
            value={quote.quote_no}
            disabled
            InputProps={{ readOnly: true }}
          />
          <TextField
            label="Customer"
            size="small"
            value={getCustomerName(quote.customer_id)}
            disabled
            InputProps={{ readOnly: true, endAdornment: <EntityPeekButton entity="customer" id={quote.customer_id} /> }}
          />
          <TextField
            label="Created Date"
            size="small"
            value={new Date(quote.created_date).toLocaleDateString()}
            disabled
            InputProps={{ readOnly: true }}
          />
          <TextField
            label="Expiry Date"
            size="small"
            value={new Date(quote.valid_until).toLocaleDateString()}
            disabled
            InputProps={{ readOnly: true }}
          />
          <TextField
            label="Requested Delivery Date"
            size="small"
            value={quote.expected_delivery_date ? new Date(quote.expected_delivery_date).toLocaleDateString() : "-"}
            disabled
            InputProps={{ readOnly: true }}
          />
          <TextField
            label="Payment Terms"
            size="small"
            value={getPaymentTermsLabel(quote.payment_term_days)}
            disabled
            InputProps={{ readOnly: true }}
          />
          <TextField
            label="Shipment Method"
            size="small"
            value={getShipmentMethodLabel(quote.shipment_method)}
            disabled
            InputProps={{ readOnly: true }}
          />
        </FormSection>

        {/* Related Purchase Orders (from the Sales Quotation -> PO workflow) */}
        {(selectedQuoteDetails?.related_purchase_orders?.length ?? 0) > 0 && (
          <FormSection title="Related Purchase Orders" columns={1}>
            <Paper variant="outlined" sx={{ overflow: "hidden", borderRadius: 3, border: "1px solid", borderColor: "divider" }}>
              <Table size="small">
                <TableHead>
                  <TableRow sx={modernTableStyles.headerRow}>
                    <TableCell>PO Number</TableCell>
                    <TableCell>Supplier</TableCell>
                    <TableCell>Status</TableCell>
                    <TableCell align="right">Ordered Qty</TableCell>
                    <TableCell align="right">Received Qty</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {selectedQuoteDetails!.related_purchase_orders.map((po) => (
                    <TableRow
                      key={po.id}
                      hover
                      sx={{ ...modernTableStyles.bodyRow, cursor: "pointer" }}
                      onClick={() =>
                        navigate("/purchasing/orders", {
                          state: { fromQuotation: true, purchaseOrderId: po.id, purchaseOrderNo: po.purchasing_order_no },
                        })
                      }
                    >
                      <TableCell>
                        <Box sx={{ display: "flex", alignItems: "center", gap: 0.5 }}>
                          <POIcon fontSize="small" color="primary" />
                          {po.purchasing_order_no}
                        </Box>
                      </TableCell>
                      <TableCell>{po.supplier_name || "Unknown supplier"}</TableCell>
                      <TableCell>
                        <TStatusChip status={po.status} statusMap="purchaseOrder" />
                      </TableCell>
                      <TableCell align="right">{po.ordered_quantity}</TableCell>
                      <TableCell align="right">{po.received_quantity}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </Paper>
          </FormSection>
        )}

        {/* Line Items */}
        <Box sx={{ display: "flex", alignItems: "center", justifyContent: "space-between", mb: 1, mt: 2 }}>
          <Typography variant="subtitle1" fontWeight="bold">Quote Items</Typography>
        </Box>

        <Paper variant="outlined" sx={{ overflow: "hidden", borderRadius: 3, border: "1px solid", borderColor: "divider" }}>
          <Table size="small">
            <TableHead>
              <TableRow sx={modernTableStyles.headerRow}>
                <TableCell sx={{ minWidth: 200 }}>Product</TableCell>
                <TableCell align="right" sx={{ width: 100 }}>Quantity</TableCell>
                <TableCell align="right" sx={{ width: 120 }}>Unit Price ({currencySymbol})</TableCell>
                <TableCell align="right" sx={{ width: 90 }}>Discount</TableCell>
                <TableCell sx={{ width: 100 }}>Warranty</TableCell>
                <TableCell align="right" sx={{ width: 120 }}>Amount ({currencySymbol})</TableCell>
                {canViewCost && (
                  <>
                    <TableCell align="right" sx={{ width: 120 }}>Unit Cost ({currencySymbol})</TableCell>
                    <TableCell align="right" sx={{ width: 90 }}>Profit</TableCell>
                  </>
                )}
              </TableRow>
            </TableHead>
            <TableBody>
              {selectedQuoteDetails?.items && selectedQuoteDetails.items.length > 0 ? (
                selectedQuoteDetails.items.map((item, index) => {
                  const product = products?.find(p => p.id === item.product_id);
                  const itemStatus = item.item_status ?? 'pending';
                  return (
                    <TableRow key={index} sx={{
                      ...modernTableStyles.bodyRow,
                      ...(index % 2 === 1 && { bgcolor: "grey.25" }),
                      ...(itemStatus === 'cancelled' && { opacity: 0.5 }),
                    }}>
                      <TableCell>
                        <EntityLink entity="product" id={item.product_id}>
                          {product?.name || `Product #${item.product_id}`}
                        </EntityLink>
                      </TableCell>
                      <TableCell align="right">{item.quantity}</TableCell>
                      <TableCell align="right"><TCurrency value={Number(item.selling_price)} showSymbol={false} /></TableCell>
                      <TableCell align="right">
                        {(item.discount_percentage || 0) > 0
                          ? <Typography variant="body2" color="error.main">{item.discount_percentage}%</Typography>
                          : <Typography variant="body2" color="text.disabled">-</Typography>}
                      </TableCell>
                      <TableCell>{item.warrenty_month || "-"}</TableCell>
                      <TableCell align="right">
                        <TCurrency value={item.quantity * Number(item.selling_price) * (1 - (item.discount_percentage || 0) / 100)} showSymbol={false} />
                      </TableCell>
                      {canViewCost && (() => {
                        const cost = costOf(item.product_id);
                        const pct = profitPercent(cost, savedLine(item));
                        return (
                          <>
                            <TableCell align="right">{costText(cost)}</TableCell>
                            <TableCell align="right">
                              <Typography variant="body2" color={pct == null ? "text.disabled" : pct >= 0 ? "success.main" : "error.main"}>
                                {pct == null ? "-" : `${pct.toFixed(1)}%`}
                              </Typography>
                            </TableCell>
                          </>
                        );
                      })()}
                    </TableRow>
                  );
                })
              ) : (
                <TableRow>
                  <TableCell colSpan={canViewCost ? 8 : 6} sx={modernTableStyles.emptyCell}>
                    No items in this quote
                  </TableCell>
                </TableRow>
              )}
              {/* Total Row */}
              <TableRow sx={modernTableStyles.footerRow}>
                <TableCell colSpan={5} align="right">
                  <Typography fontWeight="bold">Total:</Typography>
                </TableCell>
                <TableCell align="right">
                  <Typography fontWeight="bold"><TCurrency value={calculateTotal()} showSymbol={false} /></Typography>
                </TableCell>
                {canViewCost && (() => {
                  const { cost, percent } = totalProfit(
                    (selectedQuoteDetails?.items || []).map((item) => ({ ...savedLine(item), cost: costOf(item.product_id) })),
                  );
                  return (
                    <>
                      <TableCell align="right">
                        {percent != null && <Typography fontWeight="bold"><TCurrency value={cost} showSymbol={false} /></Typography>}
                      </TableCell>
                      <TableCell align="right">
                        {percent != null && (
                          <Typography fontWeight="bold" color={percent >= 0 ? "success.main" : "error.main"}>
                            {percent.toFixed(1)}%
                          </Typography>
                        )}
                      </TableCell>
                    </>
                  );
                })()}
              </TableRow>
            </TableBody>
          </Table>
        </Paper>

        {/* Procurement / Inventory traceability — required vs. ordered vs.
            received vs. reserved vs. available vs. outstanding per item */}
        {!!quote.approval && (procurementSummary?.items?.length ?? 0) > 0 && (
          <FormSection
            title="Procurement & Stock Reservation"
            columns={1}
            sx={{ mt: 2 }}
            titleAction={
              <Button
                size="small"
                color="warning"
                variant="outlined"
                disabled={releasingReservation || !procurementSummary!.items.some(i => i.reserved_quantity > 0)}
                onClick={handleReleaseReservation}
              >
                {releasingReservation ? "Releasing..." : "Release Reservation"}
              </Button>
            }
          >
            <Paper variant="outlined" sx={{ overflow: "hidden", borderRadius: 3, border: "1px solid", borderColor: "divider" }}>
              <Table size="small">
                <TableHead>
                  <TableRow sx={modernTableStyles.headerRow}>
                    <TableCell sx={{ minWidth: 180 }}>Product</TableCell>
                    <TableCell align="right">Required</TableCell>
                    <TableCell align="right">Ordered</TableCell>
                    <TableCell align="right">Received</TableCell>
                    <TableCell align="right">Reserved</TableCell>
                    <TableCell align="right">Available</TableCell>
                    <TableCell align="right">Outstanding</TableCell>
                    <TableCell align="right">To Purchase</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {procurementSummary!.items.map((row) => (
                    <TableRow key={row.item_id} sx={modernTableStyles.bodyRow}>
                      <TableCell>{row.product_name || `Product #${row.product_id}`}</TableCell>
                      <TableCell align="right">{row.required_quantity}</TableCell>
                      <TableCell align="right">{row.ordered_quantity}</TableCell>
                      <TableCell align="right">{row.received_quantity}</TableCell>
                      <TableCell align="right">
                        {row.reserved_quantity > 0
                          ? <TChip label={row.reserved_quantity} color="warning" size="small" sx={{ height: 20, fontSize: '0.7rem' }} />
                          : row.reserved_quantity}
                      </TableCell>
                      <TableCell align="right">{row.available_quantity}</TableCell>
                      <TableCell align="right">
                        {row.outstanding_quantity > 0
                          ? <TChip label={row.outstanding_quantity} color="info" size="small" sx={{ height: 20, fontSize: '0.7rem' }} />
                          : 0}
                      </TableCell>
                      <TableCell align="right">
                        {row.to_purchase_quantity > 0
                          ? <TChip label={row.to_purchase_quantity} color="warning" size="small" sx={{ height: 20, fontSize: '0.7rem' }} />
                          : 0}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </Paper>
          </FormSection>
        )}

        {/* Discount & Tax Summary (view mode) */}
        {(quote.tax_mode && quote.tax_mode !== 'none' && (quote.tax_rate || 0) > 0) && (() => {
          const rate = quote.tax_rate || 0;
          const subtotalAfterDiscounts = calculateTotal();
          let taxAmount: number;
          let grandTotal: number;
          if (quote.tax_mode === 'exclusive') {
            // Tax is added on top
            taxAmount = subtotalAfterDiscounts * (rate / 100);
            grandTotal = subtotalAfterDiscounts + taxAmount;
          } else {
            // Inclusive: tax is already inside the price
            taxAmount = subtotalAfterDiscounts * rate / (100 + rate);
            grandTotal = subtotalAfterDiscounts;
          }
          return (
            <Box sx={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 0.5, mt: 1, pr: 1 }}>
              <Box sx={{ display: 'flex', gap: 4 }}>
                <Typography variant="body2" color="text.secondary">Subtotal (excl. tax):</Typography>
                <Typography variant="body2">
                  <TCurrency value={quote.tax_mode === 'inclusive' ? subtotalAfterDiscounts - taxAmount : subtotalAfterDiscounts} />
                </Typography>
              </Box>
              <Box sx={{ display: 'flex', gap: 4 }}>
                <Typography variant="body2" color="info.main">
                  Tax ({rate}%{quote.tax_mode === 'exclusive' ? ' excl.' : ' incl.'}):
                </Typography>
                <Typography variant="body2" color="info.main">
                  {quote.tax_mode === 'exclusive' ? '+ ' : ''}<TCurrency value={taxAmount} />
                </Typography>
              </Box>
              <Divider sx={{ width: '100%' }} />
              <Box sx={{ display: 'flex', gap: 4 }}>
                <Typography variant="body2" fontWeight="bold">Grand Total:</Typography>
                <Typography variant="body2" fontWeight="bold"><TCurrency value={grandTotal} /></Typography>
              </Box>
            </Box>
          );
        })()}

        {/* Print Preview Dialog */}
        {selectedQuoteForPrint && (
          <TPrintPreviewDialog
            open={printDialogOpen}
            onClose={() => {
              setPrintDialogOpen(false);
              setSelectedQuoteForPrint(null);
            }}
            documentType="quotation"
            documentId={selectedQuoteForPrint.id}
            title={`Print Quote: ${selectedQuoteForPrint.quote_no}`}
          />
        )}


        <Divider sx={{ my: 2 }} />
        <FormSection title="Notes" columns={2}>
          <TRemarkField
            label="Internal Remarks"
            value={quote.remarks || ""}
            onChange={() => {}}
            disabled
            multiline
            rows={2}
            size="small"
          />
          <TRemarkField
            label="Customer Notes (shown on printed document)"
            value={quote.customer_notes || ""}
            onChange={() => {}}
            disabled
            multiline
            rows={2}
            size="small"
          />
        </FormSection>

        {/* Advance Payment */}
        {quote.advance_payment_id && (
          <>
            <Divider sx={{ my: 2 }} />
            <FormSection title="Advance Payment">
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
                <TChip
                  label="Advance Paid"
                  color="success"
                  size="small"
                />
                <Typography variant="body2" color="text.secondary">
                  Advance #{quote.advance_payment_id}
                </Typography>
                {quote.advance_amount && (
                  <TChip
                    label={<TCurrency value={quote.advance_amount} />}
                    color="success"
                    variant="outlined"
                    size="small"
                  />
                )}
              </Box>
            </FormSection>
          </>
        )}

        {
          quote.converted_to_invoice_id && (
            <>
              <Divider sx={{ my: 2 }} />
              <FormSection title="Conversion">
                <TChip
                  label={`Converted to Invoice #${quote.converted_to_invoice_id}`}
                  color="success"
                  variant="outlined"
                />
              </FormSection>
            </>
          )
        }

        <Divider sx={{ my: 2 }} />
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
            <Typography variant="caption" color="text.secondary">Created By</Typography>
            <Typography variant="body2">
              {/* created_by_name/updated_by_name are only stamped on the
                  single-quote GET (see SalesQuoteService._attach_user_names)
                  — the list response `quote` never carries them. */}
              {selectedQuoteDetails?.created_by_name || "-"}
              {(quote.created_date_time || quote.created_date)
                ? ` on ${formatDateTimeReadable(quote.created_date_time || quote.created_date)}`
                : ""}
            </Typography>
          </Box>
          <Box>
            <Typography variant="caption" color="text.secondary">Last Modified By</Typography>
            <Typography variant="body2">
              {selectedQuoteDetails?.updated_by_name || "-"}
              {selectedQuoteDetails?.updated_at ? ` on ${formatDateTimeReadable(selectedQuoteDetails.updated_at)}` : ""}
            </Typography>
          </Box>
          <Box>
            <Typography variant="caption" color="text.secondary">Approved By</Typography>
            <Typography variant="body2">
              {selectedQuoteDetails?.approved_by_name || quote.approved_by_name || "-"}
            </Typography>
          </Box>
        </FormSection>
      </>
    );
  };

  // Render form content (without header/toolbar)
  const renderFormContent = () => {
    return (
      <>

        {/* Quote Information */}
        <>
            {/* Basic Info */}
            <FormSection title="Basic Information" columns={3}>
              <Autocomplete
                size="small"
                options={customers || []}
                getOptionLabel={(option) => customerDisplayName(option)}
                isOptionEqualToValue={(option, value) => option.id === value.id}
                renderOption={({ key: _key, ...props }, option) => (
                  <li key={option.id} {...props}>
                    {customerDisplayName(option)}
                    {option.mobile_contact_number ? (
                      <Typography component="span" variant="caption" color="text.secondary" sx={{ ml: 1 }}>
                        {option.mobile_contact_number}
                      </Typography>
                    ) : null}
                    {option.is_draft && (
                      <TChip
                        label={option.pending_approval ? "Pending Approval" : "Draft"}
                        size="small"
                        color={option.pending_approval ? "info" : "warning"}
                        sx={{ ml: "auto" }}
                      />
                    )}
                  </li>
                )}
                value={customers?.find((c) => c.id === formData.customer_id) || null}
                onChange={(_, newValue) =>
                  setFormData({
                    ...formData,
                    customer_id: newValue?.id || 0,
                    // The customer's own terms are the starting point
                    ...(newValue && {
                      payment_term_days: newValue.credit_days ?? null,
                      shipment_method: newValue.shipment_method ?? null,
                    }),
                  })
                }
                renderInput={(params) => (
                  <TextField
                    {...params}
                    label="Customer"
                    required
                    InputProps={{
                      ...params.InputProps,
                      endAdornment: (
                        <>
                          <EntityPeekButton entity="customer" id={formData.customer_id} />
                          {params.InputProps.endAdornment}
                        </>
                      ),
                    }}
                  />
                )}
              />

              <TextField
                label="Requested Delivery Date"
                type="date"
                value={formData.expected_delivery_date || ""}
                onChange={(e) => setFormData({ ...formData, expected_delivery_date: e.target.value })}
                size="small"
                InputLabelProps={{ shrink: true }}
                inputProps={{ min: format(new Date(), "yyyy-MM-dd") }}
              />

              <PaymentTermField
                key={formData.customer_id}
                value={formData.payment_term_days}
                onChange={(days) => setFormData({ ...formData, payment_term_days: days })}
              />

              <TextField
                select
                label="Shipment Method"
                size="small"
                value={formData.shipment_method ?? ""}
                onChange={(e) => setFormData({ ...formData, shipment_method: e.target.value || null })}
              >
                <MenuItem value="">
                  <em>None</em>
                </MenuItem>
                {SHIPMENT_METHODS.map((o) => (
                  <MenuItem key={o.value} value={o.value}>
                    {o.label}
                  </MenuItem>
                ))}
              </TextField>

              <TextField
                label="Expiry Date"
                type="date"
                value={formData.valid_until || ""}
                onChange={(e) => setFormData({ ...formData, valid_until: e.target.value })}
                size="small"
                InputLabelProps={{ shrink: true }}
                inputProps={{ min: format(new Date(), "yyyy-MM-dd") }}
                required
              />

            </FormSection>

        </>

        {/* Quote Items */}
        <>
            {/* Line Items */}
            <Paper variant="outlined" sx={{ p: 2, mb: 3 }}>
              <Box sx={{ display: "flex", justifyContent: "space-between", alignItems: "center", mb: 2 }}>
                <Typography variant="subtitle2" fontWeight={600}>Line Items</Typography>
                <Button size="small" startIcon={<AddIcon />} onClick={handleAddLineItem}>
                  Add Item
                </Button>
              </Box>
              {lineItems.length === 0 ? (
                <Typography color="text.secondary" align="center" sx={{ py: 2 }}>
                  No items added. Click "Add Item" to add products.
                </Typography>
              ) : (
                <Table size="small" sx={{ tableLayout: "fixed", width: "100%" }}>
                  <TableHead>
                    <TableRow>
                      <TableCell sx={{ width: "30%" }}>Product</TableCell>
                      <TableCell align="right" sx={{ width: 90 }}>Qty</TableCell>
                      {canViewCost && (
                        <>
                          <TableCell align="right" sx={{ width: 110 }}>Cost ({currencySymbol})</TableCell>
                          <TableCell align="right" sx={{ width: 130 }}>Profit %</TableCell>
                        </>
                      )}
                      <TableCell align="right" sx={{ width: 130 }}>Price ({currencySymbol})</TableCell>
                      <TableCell align="right" sx={{ width: 110 }}>Disc %</TableCell>
                      <TableCell align="right" sx={{ width: 120 }}>Total ({currencySymbol})</TableCell>
                      <TableCell align="center" sx={{ width: 60 }}>Del</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {lineItems.map((item, index) => (
                      <TableRow key={index}>
                        <TableCell>
                          <Box sx={{ display: "flex", flexDirection: "column", gap: 1 }}>
                            <Autocomplete
                              options={[...(products || [])].sort((a, b) => a.name.localeCompare(b.name))}
                              getOptionLabel={(option) => `${option.item_code} - ${option.name}`}
                              filterOptions={(options, { inputValue }) => {
                                const q = inputValue.toLowerCase();
                                return options.filter(
                                  (o) =>
                                    o.name.toLowerCase().includes(q) ||
                                    o.item_code.toLowerCase().includes(q)
                                );
                              }}
                              value={products?.find((p) => p.id === item.product_id) || null}
                              onChange={(_, newValue) =>
                                handleUpdateLineItem(index, "product_id", newValue?.id || 0)
                              }
                              renderInput={(params) => (
                                <TextField
                                  {...params}
                                  size="small"
                                  placeholder="Search by name or code"
                                  InputProps={{
                                    ...params.InputProps,
                                    endAdornment: (
                                      <>
                                        <EntityPeekButton entity="product" id={item.product_id} />
                                        {params.InputProps.endAdornment}
                                      </>
                                    ),
                                  }}
                                />
                              )}
                            />
                          </Box>
                        </TableCell>
                        <TableCell align="right">
                          <TextField
                            type="number"
                            value={item.quantity}
                            onChange={(e) =>
                              handleUpdateLineItem(index, "quantity", parseInt(e.target.value) || 1)
                            }
                            size="small"
                            sx={{ width: "100%" }}
                            inputProps={{ min: 1, style: { textAlign: "right" } }}
                          />
                        </TableCell>
                        {canViewCost && (() => {
                          const cost = item.product_id ? costOf(item.product_id) : undefined;
                          const line = pricedLine(item);
                          return (
                            <>
                              <TableCell align="right">{costText(cost)}</TableCell>
                              <TableCell align="right">
                                <ProfitPercentField
                                  label={`Profit % of line ${index + 1}`}
                                  value={item.selling_price > 0 ? profitPercent(cost, line) : null}
                                  disabled={!cost}
                                  onChange={(percent) => {
                                    const price = cost ? priceForProfit(cost, percent, line) : null;
                                    if (price != null && price >= 0) handleUpdateLineItem(index, "selling_price", price);
                                  }}
                                />
                              </TableCell>
                            </>
                          );
                        })()}
                        <TableCell align="right">
                          <TextField
                            type="number"
                            value={Number(item.selling_price)}
                            onChange={(e) =>
                              handleUpdateLineItem(index, "selling_price", parseFloat(e.target.value) || 0)
                            }
                            size="small"
                            sx={{ width: "100%" }}
                            InputProps={{}}
                            inputProps={{ min: item.min_price || 0 }}
                            error={item.selling_price < (item.min_price || 0)}
                            helperText={item.selling_price < (item.min_price || 0) ? "Below min" : ""}
                          />
                        </TableCell>
                        <TableCell align="right">
                          <TextField
                            type="number"
                            value={item.discount_percent || ""}
                            onChange={(e) => {
                              const val = parseFloat(e.target.value) || 0;
                              if (val > 100) return;
                              handleUpdateLineItem(index, "discount_percent", val);
                            }}
                            size="small"
                            sx={{ width: "100%" }}
                            placeholder="0"
                            InputProps={{
                              endAdornment: <InputAdornment position="end">%</InputAdornment>,
                            }}
                            inputProps={{ min: 0, max: 100, step: 0.5 }}
                          />
                        </TableCell>
                        <TableCell align="right">
                          <Typography fontWeight="medium" noWrap>
                            <TCurrency
                              value={item.quantity * item.selling_price * (1 - (item.discount_percent || 0) / 100)}
                              showSymbol={false}
                            />
                          </Typography>
                        </TableCell>
                        <TableCell align="center">
                          <IconButton size="small" color="error" onClick={() => handleRemoveLineItem(index)}>
                            <DeleteIcon fontSize="small" />
                          </IconButton>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
              <Divider sx={{ my: 2 }} />

              {/* Discount & Tax section */}
              <Box sx={{ display: "flex", gap: 3, flexWrap: "wrap", mb: 2 }}>
                {/* Tax toggle */}
                <Box>
                  <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>Tax (VAT/GST)</Typography>
                  <ToggleButtonGroup
                    value={taxMode}
                    exclusive
                    onChange={(_, v) => {
                      if (v) { setTaxMode(v); if (v === "none") setTaxRate(0); }
                    }}
                    size="small"
                    sx={{ mb: 1 }}
                  >
                    <ToggleButton value="none">No Tax</ToggleButton>
                    <ToggleButton value="inclusive">Inclusive</ToggleButton>
                    <ToggleButton value="exclusive">Exclusive</ToggleButton>
                  </ToggleButtonGroup>
                  {taxMode !== "none" && (
                    <Box sx={{ display: "flex", gap: 1, alignItems: "center", mt: 1 }}>
                      <TextField
                        size="small"
                        type="number"
                        value={taxRate || ""}
                        onChange={(e) => {
                          const val = parseFloat(e.target.value) || 0;
                          if (val > 100) return;
                          setTaxRate(val);
                        }}
                        placeholder="0%"
                        sx={{ width: 100 }}
                        InputProps={{
                          startAdornment: <InputAdornment position="start"><TaxIcon fontSize="small" color="action" /></InputAdornment>,
                          endAdornment: <InputAdornment position="end">%</InputAdornment>,
                        }}
                        inputProps={{ min: 0, max: 100, step: 0.5 }}
                      />
                      {effectiveTaxRate > 0 && (
                        <IconButton size="small" color="error" onClick={() => setTaxRate(0)} sx={{ p: 0.5 }}>
                          <DeleteIcon fontSize="small" />
                        </IconButton>
                      )}
                    </Box>
                  )}
                  {/* Quick select chips */}
                  {taxMode !== "none" && (
                    <Box sx={{ display: "flex", gap: 0.5, mt: 1 }}>
                      {[1, 5, 8, 12, 18].map((rate) => (
                        <TChip
                          key={rate}
                          label={`${rate}%`}
                          size="small"
                          variant={taxRate === rate ? "filled" : "outlined"}
                          color={taxRate === rate ? "primary" : "default"}
                          onClick={() => setTaxRate(rate)}
                          sx={{ cursor: "pointer", minWidth: 40 }}
                        />
                      ))}
                    </Box>
                  )}
                </Box>
              </Box>

              {/* Summary rows */}
              <Box sx={{ display: "flex", flexDirection: "column", gap: 0.5, alignItems: "flex-end" }}>
                {calculateTotalItemDiscounts() > 0 && (
                  <>
                    <Box sx={{ display: "flex", gap: 4 }}>
                      <Typography variant="body2" color="text.secondary">Gross Total:</Typography>
                      <Typography variant="body2" fontWeight="medium">
                        <TCurrency value={taxMode === "inclusive" && effectiveTaxRate > 0 ? calculateGrossTotal() / (1 + effectiveTaxRate / 100) : calculateGrossTotal()} />
                      </Typography>
                    </Box>
                    <Box sx={{ display: "flex", gap: 4 }}>
                      <Typography variant="body2" color="error.main">Item Discounts:</Typography>
                      <Typography variant="body2" color="error.main">
                        - <TCurrency value={taxMode === "inclusive" && effectiveTaxRate > 0 ? calculateTotalItemDiscounts() / (1 + effectiveTaxRate / 100) : calculateTotalItemDiscounts()} />
                      </Typography>
                    </Box>
                  </>
                )}
                {effectiveTaxRate > 0 && (
                  <Box sx={{ display: "flex", gap: 4 }}>
                    <Typography variant="body2" color="info.main">
                      {taxMode === "exclusive" ? `Tax (${effectiveTaxRate}%):` : `Tax included (${effectiveTaxRate}%):`}
                    </Typography>
                    <Typography variant="body2" color="info.main">
                      {taxMode === "exclusive" ? "+ " : ""}
                      <TCurrency value={(() => {
                        const subtotal = calculateLineItemsTotal();
                        return taxMode === "exclusive"
                          ? subtotal * (effectiveTaxRate / 100)
                          : subtotal * (effectiveTaxRate / 100) / (1 + effectiveTaxRate / 100);
                      })()} />
                    </Typography>
                  </Box>
                )}
                <Divider sx={{ width: "100%", my: 0.5 }} />
                <Typography variant="h6" fontWeight={700} color="success.main">
                  Grand Total: <TCurrency value={(() => {
                    const subtotal = calculateLineItemsTotal();
                    return taxMode === "exclusive" ? subtotal * (1 + effectiveTaxRate / 100) : subtotal;
                  })()} />
                </Typography>
                {canViewCost && (() => {
                  const lines = lineItems.filter((i) => i.product_id);
                  const { profit, percent, missing } = totalProfit(
                    lines.map((item) => ({ ...pricedLine(item), cost: costOf(item.product_id) })),
                  );
                  if (percent == null) return null;
                  return (
                    <>
                      <Typography
                        variant="body2"
                        color={profit >= 0 ? "text.secondary" : "error.main"}
                        sx={{ display: "flex", gap: 0.5 }}
                      >
                        Profit: <TCurrency value={profit} /> ({percent.toFixed(1)}%)
                      </Typography>
                      {missing > 0 && (
                        <Typography variant="caption" color="warning.main">
                          {missing} {missing === 1 ? "item has" : "items have"} no cost and {missing === 1 ? "is" : "are"} not in the profit
                        </Typography>
                      )}
                    </>
                  );
                })()}
              </Box>
            </Paper >

            {/* Notes */}
            <FormSection title="Notes" columns={2}>
              <TRemarkField
                label="Internal Remarks"
                value={formData.remarks || ""}
                onChange={(value) => setFormData({ ...formData, remarks: value })}
                multiline
                rows={2}
                size="small"
              />
              <TRemarkField
                label="Customer Notes (shown on printed document)"
                value={formData.customer_notes || ""}
                onChange={(value) => setFormData({ ...formData, customer_notes: value })}
                multiline
                rows={2}
                size="small"
              />
            </FormSection>
        </>
      </>
    );
  };

  return (
    <>
      <MasterDetailLayout
        title={pageTitle}
        titleSlot={
          isQuoteDetailMode ? (
            <Button
              size="small"
              startIcon={<ArrowBackIcon fontSize="small" />}
              onClick={handleBackToQuotes}
              sx={{ textTransform: "none" }}
            >
              Back to Quotations
            </Button>
          ) : (
            <TSearchBar canClear={!!(searchQuery || filterStatus || filterCustomerId || filterDateFrom || filterDateTo)} onClear={handleClearFilters}>
              <TSearchField label="Search quotes" value={searchQuery} onChange={setSearchQuery} />
              <TStatusFilter
                label="Status"
                options={QUOTATION_STATUS_FILTER_OPTIONS}
                value={filterStatus}
                onChange={setFilterStatus}
              />
              <TFilterDraft
                value={customers?.find((c) => c.id === filterCustomerId) || null}
                onChange={(newValue) => setFilterCustomerId(newValue?.id || null)}
              >
                {(draft, setDraft) => (
                  <Autocomplete
                    size="small"
                    options={customers || []}
                    getOptionLabel={(option) => customerDisplayName(option)}
                    value={draft}
                    onChange={(_, v) => setDraft(v)}
                    renderInput={(params) => <TextField {...params} label="Customer" />}
                  />
                )}
              </TFilterDraft>
              <TDatePicker label="Date From" value={filterDateFrom} onChange={(v) => setFilterDateFrom(v ?? "")} />
              <TDatePicker label="Date To" value={filterDateTo} onChange={(v) => setFilterDateTo(v ?? "")} />
            </TSearchBar>
          )
        }
        headerActions={
          isQuoteDetailMode ? undefined : (
            <>
              {canCreate && (
                <Button
                  variant="contained"
                  size="small"
                  startIcon={<AddIcon />}
                  onClick={handleNewQuote}
                  sx={{ mr: 1 }}
                >
                  New Quotation
                </Button>
              )}
            </>
          )
        }
        onRefresh={() => {
          queryClient.invalidateQueries({ queryKey: ["sales-quotes", pageQuoteType] });
          queryClient.invalidateQueries({ queryKey: ["sales-quote-details"] });
        }}
        isLoading={isLoading}
        {...(isQuoteDetailMode
          ? { children: renderDetailPanel() }
          : { children: quoteTablePanel })}
      />
      <TConfirmDialog {...confirmDialog.dialogProps} />

      {/* Email Dialog */}
      {selectedQuote && (
        <TEmailDialog
          open={emailDialogOpen}
          onClose={() => setEmailDialogOpen(false)}
          documentType="quotation"
          documentId={selectedQuote.id}
        />
      )}

      {/* ==================== Reject Dialog ==================== */}
      <Dialog open={rejectDialogOpen} onClose={() => setRejectDialogOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>
          <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
            <RejectIcon color="error" />
            Reject Quotation
          </Box>
        </DialogTitle>
        <DialogContent>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
            Reject {selectedQuote?.quote_no}. A reason is required.
          </Typography>
          <Box sx={{ display: "flex", flexDirection: "column", gap: 2, mt: 1 }}>
            <TextField
              label="Rejection Reason" size="small" multiline rows={3} required
              inputProps={{ maxLength: 500 }}
              value={rejectReason}
              onChange={(e) => setRejectReason(e.target.value)}
              placeholder="e.g., Customer declined, pricing not competitive..."
            />
          </Box>
        </DialogContent>
        <DialogActions>
          <Button aria-label="Cancel" title="Cancel" sx={{ minWidth: 36, px: 1 }} variant="contained" color="error"  onClick={() => setRejectDialogOpen(false)}><CancelIcon fontSize="small" /></Button>
          <Button variant="contained" color="error" onClick={handleRejectSubmit}
            disabled={rejectMutation.isPending || !rejectReason.trim()}>
            {rejectMutation.isPending ? "Rejecting..." : "Reject"}
          </Button>
        </DialogActions>
      </Dialog>

      <TActivityHistoryPanel
        open={activityHistoryOpen}
        onClose={() => setActivityHistoryOpen(false)}
        entityType="sales_quote"
        entityId={selectedQuote?.id}
        actionLabels={{
          create: "Quote created",
          update: "Quote updated",
          status_change: "Status changed",
          confirm: "Confirmed by the customer",
          approve: "Quote approved",
          reject: "Quote rejected",
          convert: "Converted to invoice",
          release_reservation: "Stock reservation released",
          delete: "Quote deleted",
        }}
      />

    </>
  );
}
