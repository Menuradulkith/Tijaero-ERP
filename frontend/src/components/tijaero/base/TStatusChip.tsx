/**
 * TStatusChip - Standardized status indicator chip
 * 
 * Provides consistent status display with predefined status maps
 * for common ERP status types.
 * 
 * @example
 * ```tsx
 * <TStatusChip status="active" statusMap="activeInactive" />
 * <TStatusChip status="approved" statusMap="orderStatus" />
 * <TStatusChip 
 *   status="custom" 
 *   customMap={{ custom: { label: "Custom", color: "info" }}} 
 * />
 * ```
 */

import { Chip, ChipProps } from "@mui/material";
import { alpha, darken, lighten, type Theme } from "@mui/material/styles";
import React from "react";

// Status color type
type StatusColor = "default" | "primary" | "secondary" | "success" | "error" | "warning" | "info";

// Status map entry
interface StatusMapEntry {
  label: string;
  color: StatusColor;
}

// Predefined status maps for common ERP scenarios
export const STATUS_MAPS = {
  // Active/Inactive status
  activeInactive: {
    active: { label: "Active", color: "success" as StatusColor },
    inactive: { label: "Inactive", color: "default" as StatusColor },
    true: { label: "Active", color: "success" as StatusColor },
    false: { label: "Inactive", color: "default" as StatusColor },
  },

  // Order/Document status
  orderStatus: {
    draft: { label: "Draft", color: "default" as StatusColor },
    pending: { label: "Pending", color: "warning" as StatusColor },
    pending_approval: { label: "Pending Approval", color: "warning" as StatusColor },
    approved: { label: "Approved", color: "info" as StatusColor },
    rejected: { label: "Rejected", color: "error" as StatusColor },
    cancelled: { label: "Cancelled", color: "error" as StatusColor },
    completed: { label: "Completed", color: "success" as StatusColor },
    closed: { label: "Closed", color: "default" as StatusColor },
    dispatched: { label: "Dispatched", color: "info" as StatusColor },
    in_transit: { label: "In Transit", color: "info" as StatusColor },
    partially_received: { label: "Partially Received", color: "info" as StatusColor },
    received: { label: "Received", color: "success" as StatusColor },
  },

  // Purchase order status
  purchaseStatus: {
    draft: { label: "Draft", color: "default" as StatusColor },
    submitted: { label: "Submitted", color: "info" as StatusColor },
    pending_approval: { label: "Pending Approval", color: "warning" as StatusColor },
    approved: { label: "Approved", color: "success" as StatusColor },
    rejected: { label: "Rejected", color: "error" as StatusColor },
    partially_received: { label: "Partially Received", color: "info" as StatusColor },
    received: { label: "Received", color: "success" as StatusColor },
    cancelled: { label: "Cancelled", color: "error" as StatusColor },
  },

  // Payment status
  paymentStatus: {
    unpaid: { label: "Unpaid", color: "error" as StatusColor },
    partial: { label: "Partial", color: "warning" as StatusColor },
    paid: { label: "Paid", color: "success" as StatusColor },
    overdue: { label: "Overdue", color: "error" as StatusColor },
    refunded: { label: "Refunded", color: "info" as StatusColor },
  },

  // Verification status
  verificationStatus: {
    unverified: { label: "Unverified", color: "warning" as StatusColor },
    verified: { label: "Verified", color: "success" as StatusColor },
    pending: { label: "Pending", color: "warning" as StatusColor },
    failed: { label: "Failed", color: "error" as StatusColor },
  },

  // Priority levels
  priority: {
    low: { label: "Low", color: "default" as StatusColor },
    medium: { label: "Medium", color: "info" as StatusColor },
    normal: { label: "Normal", color: "info" as StatusColor },
    high: { label: "High", color: "warning" as StatusColor },
    urgent: { label: "Urgent", color: "error" as StatusColor },
    critical: { label: "Critical", color: "error" as StatusColor },
  },

  // Stock status
  stockStatus: {
    in_stock: { label: "In Stock", color: "success" as StatusColor },
    low_stock: { label: "Low Stock", color: "warning" as StatusColor },
    out_of_stock: { label: "Out of Stock", color: "error" as StatusColor },
    reserved: { label: "Reserved", color: "info" as StatusColor },
  },

  // Employee status
  employeeStatus: {
    active: { label: "Active", color: "success" as StatusColor },
    on_leave: { label: "On Leave", color: "warning" as StatusColor },
    suspended: { label: "Suspended", color: "error" as StatusColor },
    terminated: { label: "Terminated", color: "default" as StatusColor },
  },

  // Yes/No boolean
  yesNo: {
    true: { label: "Yes", color: "success" as StatusColor },
    false: { label: "No", color: "default" as StatusColor },
    yes: { label: "Yes", color: "success" as StatusColor },
    no: { label: "No", color: "default" as StatusColor },
  },

  // Purchase order (alias for purchaseStatus)
  purchaseOrder: {
    draft: { label: "Draft", color: "default" as StatusColor },
    submitted: { label: "Submitted", color: "info" as StatusColor },
    pending_approval: { label: "Pending Approval", color: "warning" as StatusColor },
    approved: { label: "Approved", color: "info" as StatusColor },
    rejected: { label: "Rejected", color: "error" as StatusColor },
    partially_received: { label: "Partially Received", color: "info" as StatusColor },
    partially_completed: { label: "Partially Received", color: "info" as StatusColor },
    received: { label: "Received", color: "success" as StatusColor },
    cancelled: { label: "Cancelled", color: "error" as StatusColor },
    pending: { label: "Pending", color: "warning" as StatusColor },
    completed: { label: "Completed", color: "success" as StatusColor },
    closed: { label: "Closed", color: "default" as StatusColor },
    short_closed: { label: "Short Closed", color: "default" as StatusColor },
  },

  // Quote status
  quoteStatus: {
    draft: { label: "Draft", color: "default" as StatusColor },
    pending_approval: { label: "Pending Approval", color: "warning" as StatusColor },
    submitted: { label: "Submitted", color: "info" as StatusColor },
    under_review: { label: "Under Review", color: "secondary" as StatusColor },
    approved: { label: "Approved", color: "primary" as StatusColor },
    accepted: { label: "Accepted", color: "success" as StatusColor },
    partially_processed: { label: "Partially Processed", color: "warning" as StatusColor },
    completed: { label: "Completed", color: "success" as StatusColor },
    so_created: { label: "SO Created", color: "primary" as StatusColor },
    rejected: { label: "Rejected", color: "error" as StatusColor },
    expired: { label: "Expired", color: "default" as StatusColor },
    cancelled: { label: "Cancelled", color: "error" as StatusColor },
    revised: { label: "Revised", color: "default" as StatusColor },
  },

  // Purchase return status
  purchaseReturn: {
    draft: { label: "Draft", color: "default" as StatusColor },
    pending: { label: "Pending", color: "warning" as StatusColor },
    approved: { label: "Approved", color: "info" as StatusColor },
    rejected: { label: "Rejected", color: "error" as StatusColor },
  },

  // Sales return status
  salesReturn: {
    pending: { label: "Pending", color: "warning" as StatusColor },
    approved: { label: "Approved", color: "info" as StatusColor },
    processed: { label: "Processed", color: "success" as StatusColor },
    rejected: { label: "Rejected", color: "error" as StatusColor },
  },

  // GRN (Goods Received Note) status
  grn: {
    draft: { label: "Draft", color: "default" as StatusColor },
    received: { label: "Received", color: "success" as StatusColor },
    partial: { label: "Partial", color: "warning" as StatusColor },
    complete: { label: "Complete", color: "info" as StatusColor },
  },

  // Sales order status
  salesOrder: {
    draft: { label: "Draft", color: "default" as StatusColor },
    pending: { label: "Pending", color: "warning" as StatusColor },
    confirmed: { label: "Confirmed", color: "info" as StatusColor },
    processing: { label: "Processing", color: "info" as StatusColor },
    shipped: { label: "Shipped", color: "primary" as StatusColor },
    delivered: { label: "Delivered", color: "success" as StatusColor },
    cancelled: { label: "Cancelled", color: "error" as StatusColor },
  },

  // Invoice status
  invoice: {
    draft: { label: "Draft", color: "default" as StatusColor },
    pending: { label: "Pending", color: "warning" as StatusColor },
    pending_approval: { label: "Pending Approval", color: "warning" as StatusColor },
    pending_bank_verification: { label: "Awaiting Bank Verification", color: "warning" as StatusColor },
    approved: { label: "Approved", color: "info" as StatusColor },
    completed: { label: "Completed", color: "success" as StatusColor },
    rejected: { label: "Rejected", color: "error" as StatusColor },
    sent: { label: "Sent", color: "info" as StatusColor },
    paid: { label: "Paid", color: "success" as StatusColor },
    overdue: { label: "Overdue", color: "error" as StatusColor },
    cancelled: { label: "Cancelled", color: "error" as StatusColor },
  },

  // Service job status
  serviceJob: {
    accepted_by_technician: { label: "Accepted by Technician", color: "info" as StatusColor },
    check_in_progress: { label: "Check in Progress", color: "info" as StatusColor },
    repair_in_progress: { label: "Repair in Progress", color: "primary" as StatusColor },
    repair_in_progress_: { label: "Repair in Progress", color: "primary" as StatusColor },
    received_from_supplier: { label: "Received from Supplier", color: "info" as StatusColor },
    parts_pending: { label: "Parts Pending", color: "warning" as StatusColor },
    sent_to_supplier: { label: "Sent to Supplier", color: "info" as StatusColor },
    supplier_pending: { label: "Supplier Pending", color: "warning" as StatusColor },
    rejected_by_supplier: { label: "Rejected by Supplier", color: "error" as StatusColor },
    replacement_accepted: { label: "Replacement Accepted", color: "success" as StatusColor },
    warranty_rejected: { label: "Warranty Rejected", color: "error" as StatusColor },
    cannot_repair: { label: "Cannot Repair", color: "error" as StatusColor },
    ready_to_collect: { label: "Ready to Collect", color: "success" as StatusColor },
    informed_to_customer: { label: "Informed to Customer", color: "info" as StatusColor },
    rejected_by_customer: { label: "Rejected by Customer", color: "error" as StatusColor },
    estimate_approval_pending_of_customer: { label: "Estimate Approval Pending", color: "warning" as StatusColor },
    estimate_approved_by_customer: { label: "Estimate Approved", color: "success" as StatusColor },
    estimate_pending_sales_division: { label: "Estimate Pending - Sales", color: "warning" as StatusColor },
    closed: { label: "Closed", color: "default" as StatusColor },
  },

  // Commission status
  commissionStatus: {
    pending: { label: "Pending", color: "warning" as StatusColor },
    approved: { label: "Approved", color: "info" as StatusColor },
    paid: { label: "Paid", color: "success" as StatusColor },
    cancelled: { label: "Cancelled", color: "error" as StatusColor },
  },

  // Commission payment status
  commissionPaymentStatus: {
    pending: { label: "Pending", color: "warning" as StatusColor },
    verified: { label: "Verified", color: "success" as StatusColor },
    cancelled: { label: "Cancelled", color: "error" as StatusColor },
  },

  // Payment method display
  paymentMethod: {
    cash: { label: "Cash", color: "success" as StatusColor },
    cheque: { label: "Cheque", color: "info" as StatusColor },
    bank_transfer: { label: "Bank Transfer", color: "primary" as StatusColor },
  },

  // Bank transfer verification status
  bankTransferVerification: {
    pending_verification: { label: "Pending Verification", color: "warning" as StatusColor },
    verified: { label: "Verified", color: "success" as StatusColor },
    rejected: { label: "Rejected", color: "error" as StatusColor },
  },

  // Expense status
  expenseStatus: {
    pending: { label: "Pending", color: "default" as StatusColor },
    submitted: { label: "Submitted", color: "info" as StatusColor },
    approved: { label: "Approved", color: "success" as StatusColor },
    rejected: { label: "Rejected", color: "error" as StatusColor },
    paid: { label: "Paid", color: "primary" as StatusColor },
    recorded: { label: "Recorded", color: "secondary" as StatusColor },
  },

  // Reimbursement status
  reimbursementStatus: {
    pending: { label: "Pending", color: "warning" as StatusColor },
    approved: { label: "Approved", color: "info" as StatusColor },
    partial_approved: { label: "Partial Approved", color: "secondary" as StatusColor },
    rejected: { label: "Rejected", color: "error" as StatusColor },
    verified: { label: "Verified", color: "success" as StatusColor },
    paid: { label: "Paid", color: "primary" as StatusColor },
    completed: { label: "Completed", color: "success" as StatusColor },
    cancelled: { label: "Cancelled", color: "error" as StatusColor },
  },

  // Sales stock unit status (app.common.enums.StockStatus)
  salesStockStatus: {
    available: { label: "Available", color: "success" as StatusColor },
    reserved: { label: "Reserved", color: "warning" as StatusColor },
    sold: { label: "Sold", color: "info" as StatusColor },
    returned: { label: "Returned", color: "warning" as StatusColor },
    returned_to_supplier: { label: "Returned to Supplier", color: "info" as StatusColor },
    returned_non_restockable: { label: "Returned (Non-restockable)", color: "error" as StatusColor },
    return_pending: { label: "Return Pending", color: "warning" as StatusColor },
    transferred: { label: "Transferred", color: "info" as StatusColor },
    transfer_pending: { label: "Transfer Pending", color: "warning" as StatusColor },
    in_transit: { label: "In Transit", color: "info" as StatusColor },
    damaged: { label: "Damaged", color: "error" as StatusColor },
    frozen: { label: "Frozen (Hold)", color: "warning" as StatusColor },
    cancelled: { label: "Cancelled (GRN)", color: "default" as StatusColor },
  },

  // HR employee lifecycle status
  employeeLifecycle: {
    active: { label: "Active", color: "success" as StatusColor },
    probation: { label: "Probation", color: "info" as StatusColor },
    notice_period: { label: "Notice Period", color: "warning" as StatusColor },
    resigned: { label: "Resigned", color: "default" as StatusColor },
    terminated: { label: "Terminated", color: "error" as StatusColor },
    retired: { label: "Retired", color: "default" as StatusColor },
    inactive: { label: "Inactive", color: "default" as StatusColor },
  },

  // HR leave request status
  leaveStatus: {
    pending: { label: "Pending", color: "warning" as StatusColor },
    approved: { label: "Approved", color: "success" as StatusColor },
    rejected: { label: "Rejected", color: "error" as StatusColor },
    cancelled: { label: "Cancelled", color: "default" as StatusColor },
  },

  // HR daily attendance status
  attendanceStatus: {
    present: { label: "Present", color: "success" as StatusColor },
    late: { label: "Late", color: "warning" as StatusColor },
    absent: { label: "Absent", color: "error" as StatusColor },
    leave: { label: "On Leave", color: "info" as StatusColor },
  },

  // HR payroll record status
  // Manufacturing: production order lifecycle
  productionOrder: {
    draft: { label: "Draft", color: "default" as StatusColor },
    released: { label: "Released", color: "info" as StatusColor },
    in_progress: { label: "In Progress", color: "primary" as StatusColor },
    completed: { label: "Completed", color: "success" as StatusColor },
    closed: { label: "Closed", color: "secondary" as StatusColor },
    cancelled: { label: "Cancelled", color: "error" as StatusColor },
  },

  // Manufacturing: bill of materials lifecycle
  bomStatus: {
    draft: { label: "Draft", color: "default" as StatusColor },
    active: { label: "Active", color: "success" as StatusColor },
    archived: { label: "Archived", color: "default" as StatusColor },
  },

  // Manufacturing: routing operation / job card status
  operationStatus: {
    pending: { label: "Pending", color: "default" as StatusColor },
    in_progress: { label: "In Progress", color: "primary" as StatusColor },
    completed: { label: "Completed", color: "success" as StatusColor },
  },

  // Manufacturing: component availability of a production order
  materialAvailability: {
    ready: { label: "Ready", color: "success" as StatusColor },
    partial: { label: "Partial", color: "warning" as StatusColor },
    shortage: { label: "Shortage", color: "error" as StatusColor },
    issued: { label: "Issued", color: "info" as StatusColor },
  },

  payrollRecordStatus: {
    draft: { label: "Draft", color: "default" as StatusColor },
    pending_approval: { label: "Pending Approval", color: "warning" as StatusColor },
    approved: { label: "Approved", color: "info" as StatusColor },
    salary_paid: { label: "Paid", color: "success" as StatusColor },
    statutory_paid: { label: "Paid", color: "success" as StatusColor },
    completed: { label: "Completed", color: "success" as StatusColor },
    paid: { label: "Paid", color: "success" as StatusColor },
    rejected: { label: "Rejected", color: "error" as StatusColor },
    cancelled: { label: "Cancelled", color: "error" as StatusColor },
  },

  // Payroll batch status
  payrollStatus: {
    draft: { label: "Draft", color: "default" as StatusColor },
    pending_approval: { label: "Pending Approval", color: "warning" as StatusColor },
    approved: { label: "Approved", color: "info" as StatusColor },
    salary_paid: { label: "Salary Paid", color: "primary" as StatusColor },
    statutory_paid: { label: "Statutory Paid", color: "secondary" as StatusColor },
    completed: { label: "Completed", color: "success" as StatusColor },
    cancelled: { label: "Cancelled", color: "error" as StatusColor },
  },

  // Finance documents (write-offs, fixed assets, recurring journals, petty cash,
  // bank statements, posting failures)
  financeDocument: {
    draft: { label: "Draft", color: "default" as StatusColor },
    posted: { label: "Posted", color: "success" as StatusColor },
    written_off: { label: "Written off", color: "warning" as StatusColor },
    reversed: { label: "Reversed", color: "default" as StatusColor },
    active: { label: "Active", color: "success" as StatusColor },
    inactive: { label: "Inactive", color: "default" as StatusColor },
    closed: { label: "Closed", color: "default" as StatusColor },
    open: { label: "Open", color: "warning" as StatusColor },
    reconciled: { label: "Reconciled", color: "success" as StatusColor },
    fully_depreciated: { label: "Fully depreciated", color: "info" as StatusColor },
    sold: { label: "Sold", color: "default" as StatusColor },
    scrapped: { label: "Scrapped", color: "default" as StatusColor },
    failed: { label: "Failed", color: "error" as StatusColor },
    pending: { label: "Pending", color: "warning" as StatusColor },
    ignored: { label: "Ignored", color: "default" as StatusColor },
    resolved: { label: "Resolved", color: "success" as StatusColor },
    true: { label: "Active", color: "success" as StatusColor },
    false: { label: "Inactive", color: "default" as StatusColor },
  },
} as const;

export type StatusMapName = keyof typeof STATUS_MAPS;

export interface TStatusChipProps extends Omit<ChipProps, "color" | "label"> {
  /** Status value */
  status: string | boolean | number;
  /** Predefined status map name */
  statusMap?: StatusMapName;
  /** Custom status map (overrides statusMap) */
  customMap?: Record<string, StatusMapEntry>;
  /** Fallback label if status not found */
  fallbackLabel?: string;
  /** Chip size */
  size?: "small" | "medium";
  /** Chip variant */
  variant?: "filled" | "outlined";
}

/**
 * Get status props (label and color) from a status value and map
 * Useful for passing to other components that need status display info
 * 
 * @example
 * ```tsx
 * const { label, color } = getStatusProps("approved", "purchaseOrder");
 * // returns { label: "Approved", color: "success" }
 * ```
 */
export function getStatusProps(
  status: string | boolean | number,
  statusMap: StatusMapName = "activeInactive",
  fallbackLabel?: string
): { label: string; color: StatusColor } {
  const statusKey = String(status).toLowerCase().replace(/\s+/g, "_");
  const map = STATUS_MAPS[statusMap] || STATUS_MAPS.activeInactive;
  const entry = (map as Record<string, StatusMapEntry>)[statusKey];

  return {
    label: entry?.label || fallbackLabel || String(status),
    color: entry?.color || "default",
  };
}

export const TStatusChip: React.FC<TStatusChipProps> = ({
  status,
  statusMap = "activeInactive",
  customMap,
  fallbackLabel,
  size = "small",
  variant = "filled",
  sx,
  ...rest
}) => {
  // Normalize status to string
  const statusKey = String(status).toLowerCase().replace(/\s+/g, "_");

  // Get the map to use
  const map = customMap || STATUS_MAPS[statusMap] || STATUS_MAPS.activeInactive;

  // Find the status entry
  const entry = (map as Record<string, StatusMapEntry>)[statusKey];

  // Determine label and color
  const label = entry?.label || fallbackLabel || String(status);
  const color = entry?.color || "default";

  // "filled" (the default) is the ERP list-table status style: a soft tinted
  // pill with a coloured dot and dark text of the same hue, rather than a
  // solid block with white text — calmer in dense tables, still one fixed
  // colour per status. Text is the status colour darkened (lightened in dark
  // mode) instead of the palette's `dark` shade, which for amber/light-blue
  // is too pale to read on a tint.
  const tinted = (theme: Theme) => {
    const isLight = theme.palette.mode === "light";
    const main = color === "default" ? theme.palette.text.secondary : theme.palette[color].main;
    return {
      backgroundColor: color === "default" ? theme.palette.action.selected : alpha(main, isLight ? 0.14 : 0.22),
      color: color === "default" ? theme.palette.text.secondary : isLight ? darken(main, 0.45) : lighten(main, 0.35),
      "&::before": {
        content: '""',
        width: 6,
        height: 6,
        borderRadius: "50%",
        backgroundColor: "currentColor",
        marginLeft: "9px",
        flexShrink: 0,
      },
      "& .MuiChip-label": { paddingLeft: "6px", paddingRight: "10px" },
    };
  };

  return (
    <Chip
      {...rest}
      label={label}
      color={variant === "filled" ? undefined : color}
      size={size}
      variant={variant}
      sx={[
        {
          fontWeight: 600,
          fontSize: "0.75rem",
          height: size === "small" ? "22px" : "28px",
          borderRadius: size === "small" ? "11px" : "14px",
          "& .MuiChip-label": { px: 1.5 },
        },
        variant === "filled" && tinted,
        ...(Array.isArray(sx) ? sx : [sx]),
      ]}
    />
  );
};

export default TStatusChip;
