/**
 * TPrintButton - Reusable print/report button for documents
 *
 * Provides a standardized print button with tooltip and disabled state handling.
 * Supports various document types across the ERP system.
 *
 * @example
 * ```tsx
 * // Basic usage
 * <TPrintButton
 *   documentType="purchase-order"
 *   documentId={poId}
 * />
 *
 * // With status check
 * <TPrintButton
 *   documentType="grn"
 *   documentId={grnId}
 *   disabled={!canPrintDocument(status)}
 *   disabledReason={getPrintDisabledReason(status)}
 * />
 * ```
 */

import PrintIcon from "@mui/icons-material/Print";
import { IconButton, Tooltip } from "@mui/material";
import React from "react";

/** Supported document types for printing */
export type TPrintDocumentType =
  | "purchase-order"
  | "grn"
  | "purchase-return"
  | "invoice"
  | "quotation"
  | "credit-note"
  | "journal-entry"
  | "payroll"
  | "payslip"
  | "expense"
  | "item-transfer-note"
  | "voucher"
  | "production-order"
  | "job-card"
  | "bom-structure";

export interface TPrintButtonProps {
  /** Document type for generating report URL */
  documentType: TPrintDocumentType;
  /** Document ID */
  documentId: number;
  /** Whether button is disabled */
  disabled?: boolean;
  /** Reason for disabled state (shown in tooltip) */
  disabledReason?: string;
  /** Button size */
  size?: "small" | "medium" | "large";
  /** Custom tooltip for enabled state */
  tooltip?: string;
  /** Custom icon */
  icon?: React.ReactNode;
  /** Base API URL (defaults to VITE_API_URL) */
  baseUrl?: string;
  /** Custom onClick handler (overrides default behavior) */
  onClick?: () => void;
}

/**
 * Get the report URL for a document
 *
 * @param documentType - Type of document
 * @param documentId - Document ID
 * @param baseUrl - Optional base URL override
 * @returns Full report URL
 */
export function getReportUrl(
  documentType: TPrintDocumentType,
  documentId: number,
  baseUrl?: string,
): string {
  const resolvedBaseUrl =
    baseUrl ||
    (import.meta.env.VITE_API_URL || "http://localhost:8000/api/v1").replace(
      /\/api\/v1$/,
      "",
    );

  let url = `${resolvedBaseUrl}/api/v1/reporting/documents/${documentType}/${documentId}`;

  try {
    const raw = localStorage.getItem("auth-storage");
    if (raw) {
      const parsed = JSON.parse(raw);
      const token = parsed?.state?.token;
      if (token) {
        url += `?token=${token}`;
      }
    }
  } catch (e) {
    // Ignore JSON parse errors
  }

  return url;
}

/** Statuses that are always non-printable (pending approval or draft) */
export const PENDING_APPROVAL_STATUSES = [
  "draft",
  "pending",
  "pending_approval",
  "pending_bank_verification",
  "return_pending",
];

/**
 * Statuses a document is in once approval is behind it. Only these can be printed or
 * emailed (the backend enforces the same list: app/common/document_guard.py).
 */
export const APPROVED_OR_LATER_STATUSES = [
  "approved", "partial_approved", "partially_approved",
  "completed", "partially_completed", "short_closed",
  "processed", "partially_processed", "so_created",
  "paid", "posted", "verified", "recorded", "salary_paid", "statutory_paid",
  "submitted", "under_review", "sent", "accepted",
  "dispatched", "in_transit", "partially_received", "received", "delivered", "closed",
];

/**
 * Determine if a document can be printed based on status.
 * Any document in a pending-approval state is blocked by default.
 *
 * @param status - Document status
 * @param additionalBlockedStatuses - Extra statuses to block (merged with pending defaults)
 * @returns Whether document can be printed
 */
export function canPrintDocument(
  status?: string,
  additionalBlockedStatuses: string[] = [],
): boolean {
  if (!status) return false;
  const s = status.toLowerCase();
  const blocked = [...PENDING_APPROVAL_STATUSES, ...additionalBlockedStatuses];
  if (blocked.includes(s)) return false;
  // Only documents that have passed approval may be printed or emailed
  return APPROVED_OR_LATER_STATUSES.includes(s);
}

/**
 * Get the disabled reason for printing based on status
 *
 * @param status - Document status
 * @param additionalBlockedStatuses - Extra statuses to block
 * @returns Disabled reason string or undefined if printable
 */
export function getPrintDisabledReason(
  status?: string,
  additionalBlockedStatuses: string[] = [],
): string | undefined {
  if (!canPrintDocument(status, additionalBlockedStatuses)) {
    const s = (status || "").toLowerCase();
    if (s.includes("pending_approval"))
      return "Cannot print: document is pending approval";
    if (s.includes("pending_bank"))
      return "Cannot print: bank transfer is pending verification";
    if (s === "pending") return "Cannot print: document is pending";
    if (s === "draft") return "Cannot print draft documents";
    return `Cannot print documents in '${status}' status`;
  }
  return undefined;
}

export const TPrintButton: React.FC<TPrintButtonProps> = ({
  documentType,
  documentId,
  disabled = false,
  disabledReason = "Cannot print this document",
  size = "small",
  tooltip = "Print / Preview Report",
  icon = <PrintIcon />,
  baseUrl,
  onClick,
}) => {
  const handlePrint = () => {
    if (onClick) {
      onClick();
    } else {
      const reportUrl = getReportUrl(documentType, documentId, baseUrl);
      window.open(reportUrl, "_blank");
    }
  };

  // Documents that cannot be printed (not approved, rejected, being edited...) get no button at all
  if (disabled) return null;

  const tooltipTitle = tooltip;

  return (
    <Tooltip title={tooltipTitle}>
      <span>
        <IconButton size={size} disabled={disabled} onClick={handlePrint}>
          {icon}
        </IconButton>
      </span>
    </Tooltip>
  );
};

export default TPrintButton;
