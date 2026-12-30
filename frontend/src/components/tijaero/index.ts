/**
 * Tijaero ERP Component Library
 * 
 * A comprehensive, reusable UI component library for building consistent
 * enterprise-grade interfaces across the entire ERP application.
 * 
 * The library is organized into the following categories:
 * 
 * - **Base Components**: Core UI building blocks (buttons, inputs, selects, etc.)
 * - **Data Components**: Data display components (tables, grids, cards, stats)
 * - **Form Components**: Form building with react-hook-form integration
 * - **Feedback Components**: User feedback (alerts, loading, dialogs, toasts)
 * - **Navigation Components**: Navigation patterns (tabs, breadcrumbs, menus)
 * - **Layout Components**: Page and section layouts
 * - **Master-Detail Components**: Pre-built master-detail patterns
 * 
 * Usage Example:
 * ```tsx
 * import {
 *   // Base
 *   TButton, TTextField, TSelect, TStatusChip,
 *   // Data
 *   TDataGrid, TStatCard, TTable,
 *   // Forms
 *   TFormField, TFormDialog, TLineItemsTable,
 *   // Feedback
 *   TConfirmDialog, TLoading, showToast,
 *   // Navigation
 *   TTabs, TBreadcrumbs, TSteps,
 *   // Layout
 *   TPageHeader, TPageLayout, TSection,
 *   // Master-Detail
 *   MasterDetailLayout, useMasterDetailState,
 * } from "@/components/tijaero";
 * ```
 */

// =============================================================================
// BASE COMPONENTS - Core UI building blocks
// =============================================================================
export {
  STATUS_MAPS, TAutocomplete, TButton, TCheckbox, TChip, TDatePicker, TEditButton, TExportButton, TIconButton, TPrintButton, TSearchableSelect, TSelect, TStatusChip, TSwitch, TTextField, TPhoneField, normalizePhone, isValidPhone, phoneError, DEFAULT_PHONE_COUNTRY, canPrintDocument,
  getPrintDisabledReason, getReportUrl, getStatusProps, type TAutocompleteProps, type TButtonProps, type TCheckboxProps, type TChipProps, type TDatePickerProps, type TEditButtonProps, type TExportButtonProps, type TIconButtonProps, type TPrintButtonProps,
  type TPrintDocumentType, type TSearchableSelectOption, type TSearchableSelectProps, type TSelectProps, type TStatusChipProps, type TSwitchProps, type TTextFieldProps
} from './base';

// =============================================================================
// DATA COMPONENTS - Data display and visualization
// =============================================================================
export {
  TCurrency, TDataCard, TDataGrid, TDate, TInfoCard, TList, TNumber, TStatCard, TTable, formatCurrency, fmtLKR, type TCurrencyProps, type TDataCardProps, type TDataGridColumn, type TDataGridProps, type TDateProps, type TInfoCardProps, type TListProps, type TNumberProps, type TStatCardProps, type TTableProps
} from './data';

// Pagination Controls for load-balanced lists
export { TPaginationControls, type TPaginationControlsProps } from './data-display-extended/TPaginationControls';

// =============================================================================
// FORM COMPONENTS - Form building and management
// =============================================================================
export {
  GRN_STATUS_FILTER_OPTIONS,
  INVOICE_STATUS_FILTER_OPTIONS, PO_STATUS_FILTER_OPTIONS,
  QUOTATION_STATUS_FILTER_OPTIONS,
  TSubmitForApprovalButton,
  RETURN_STATUS_FILTER_OPTIONS, SALES_STATUS_FILTER_OPTIONS,
  SERVICE_JOB_STATUS_FILTER_OPTIONS, REIMBURSEMENT_STATUS_FILTER_OPTIONS,
  TFilterBar,
  TFilterPanel, TFormActions, TFormDialog, TFormField,
  TFilterDraft, TFormSection, TLineItemsTable, TSearchBar, TSearchField, TStatusFilter, TSupplierFilter, TTabFilterBar, useFormState, type TFilterBarProps, type TFilterConfig, type TFilterPanelProps, type TFilterStatusOption, type TFilterSupplier, type TFormActionsProps, type TFormDialogProps, type TFormFieldProps,
  type TFilterDraftProps, type TFormSectionProps, type TLineItemColumn, type TLineItemsTableProps, type TSearchBarProps, type TSearchFieldProps, type TStatusFilterProps, type TSupplierFilterProps, type TTabFilterBarProps, type TTabFilterTab
} from './forms-extended';

// =============================================================================
// FEEDBACK COMPONENTS - User feedback and notifications
// =============================================================================
export {
  TAlert, TConfirmDialog, TDetailSkeleton, TEmptyState, TEmailDialog, TLoading,
  TLoadingSkeleton, TPageSkeleton, TPrintPreviewDialog, TRemarkDialog, TRemarkField, showErrorToast,
  showInfoToast, showSuccessToast, showToast, showWarningToast, useTConfirmDialog as useConfirmDialog, useRemarkDialog, useTConfirmDialog, type TAlertProps, type TConfirmDialogProps,
  type TDetailSkeletonProps, type TEmptyStateProps, type TEmailDialogProps, type TLoadingProps,
  type TLoadingSkeletonProps, type TPageSkeletonProps, type TPageSkeletonVariant, type TPrintPreviewDialogProps, type TRemarkDialogProps, type TRemarkFieldProps,
  type UseRemarkDialogOptions,
  type UseRemarkDialogReturn
} from './feedback-extended';

// =============================================================================
// NAVIGATION COMPONENTS - Navigation patterns
// =============================================================================
export {
  TBreadcrumbs,
  TContextMenu, TDropdownMenu,
  TSectionNav, TSteps, TTabPanel, TTabs, useContextMenu, type TBreadcrumbItem, type TBreadcrumbsProps, type TContextMenuProps,
  type TDropdownMenuProps, type TSectionNavItem, type TSectionNavProps, type TStepConfig, type TStepsProps, type TTabConfig, type TTabsProps
} from './navigation';

// =============================================================================
// LAYOUT COMPONENTS - Page and content layouts
// =============================================================================
export {
  TCardLayout, TGridItem, TGridLayout, TPageHeader,
  TPageLayout, TSection, TSidebar,
  TSplitPane, type TCardLayoutProps, type TGridItemProps, type TGridLayoutProps, type TPageHeaderProps,
  type TPageLayoutProps, type TSectionProps, type TSidebarItem, type TSidebarProps, type TSplitPaneProps
} from './layout';

// =============================================================================
// STYLES - Reusable style utilities
// =============================================================================
export {
  actionCellSx, currencyCellSx, getRowStyle, modernTableCellSx, modernTableContainerSx,
  modernTableHeaderCellSx, modernTableStyles, numberCellSx
} from './styles';

// =============================================================================
// MASTER-DETAIL COMPONENTS - Pre-built master-detail patterns (legacy)
// =============================================================================

// Types
export * from "./types";

// Hooks
export {
  useCrudMutation,
  useMasterDetailState,
  useRowSelection,
  type UseRowSelectionReturn,
  useRecordParam,
  useTabParam,
  type UseRecordParamOptions,
  type UseRecordParamReturn,
} from "./hooks";

// Layouts
export { MasterDetailLayout } from "./layouts";

// Lists
export { SearchableList, SelectableListItem } from "./lists";

// Panels
export { DetailPanelHeader, TSidePanel, type TSidePanelProps, TActivityHistoryPanel, type TActivityHistoryPanelProps } from "./panels";

// Toolbars
export { ActionToolbar, revealRequiredFields, clearRequiredHighlight, continueOrReveal } from "./toolbars";

// Forms (legacy - use TFormSection for new code)
export { FormSection } from "./forms";

// Feedback (legacy - use TEmptyState for new code)
export { EmptyState } from "./feedback";

// =============================================================================
// ERROR HANDLING - Centralized API error utilities
// =============================================================================
export { handleApiError, extractFieldErrors } from "../../utils/errorHandling";

// =============================================================================
// CONSTANTS - ERP Enums and Constants
// =============================================================================
export {
  CARD_TYPE, CIVIL_CHOICES,
  // Payment methods
  CUSTOMER_PAYMENT_METHOD,
  // Expenses
  EXPENSES_METHOD, EXPENSE_CATEGORIES, EXPENSE_TYPES, EXPENSE_PAYMENT_METHODS,
  // Reimbursement
  REIMBURSEMENT_TYPES, REIMBURSEMENT_EXPENSE_TYPES, REIMBURSEMENT_PAYMENT_METHODS,
  GENDER_CHOICES, GENERIC_PAYMENT_METHOD, OCCUPATION_CHOICES,
  // Product/Inventory
  PRODUCT_ITEM_TYPE, PRODUCT_TRACKING_TYPE, PRODUCT_UOM, PURCHASE_ORDER_PAYMENT_METHOD, PURCHASING_PAYMENT_METHOD, SALES_RETURN_PAYMENT_METHOD, SERVICE_JOB_FAULT_TYPE,
  // Service Job
  SERVICE_JOB_STATUS, SUPPLIER_PAYMENT_METHOD,
  // Supplier
  SUPPLIER_TAX_AREA, SUPPLIER_ACCOUNTING_GROUP, CUSTOMER_CATEGORY, CUSTOMER_ACCOUNTING_GROUP, INCOTERMS, SHIPMENT_METHODS, SUPPLIER_PAYMENT_TERMS, SUPPLIER_PAYMENT_TERMS_CUSTOM, getPaymentTermsLabel,
  SUPPLIER_SAVED_PAYMENT_METHOD_TYPE, SUPPLIER_PAYMENT_CARD_TYPE, SUPPLIER_LC_TYPE, SUPPLIER_WALLET_PROVIDER,
  // Person/Employee choices
  TITLE_CHOICES, choicesToAutocompleteOptions, choicesToSelectOptions,
  // Helper functions
  getChoiceLabel, type CardType, type CivilChoice, type CustomerPaymentMethod, type ExpensesMethod, type GenderChoice, type GenericPaymentMethod, type OccupationChoice, type ProductItemType, type ProductUom, type PurchaseOrderPaymentMethod, type PurchasingPaymentMethod, type SalesReturnPaymentMethod, type ServiceJobFaultType, type ServiceJobStatus, type SupplierPaymentMethod, type SupplierTaxArea, type SupplierPaymentTermDays, type SupplierSavedPaymentMethodType, type SupplierPaymentCardType, type SupplierLcType, type SupplierWalletProvider,
  // Types
  type TitleChoice
} from "./constants";

