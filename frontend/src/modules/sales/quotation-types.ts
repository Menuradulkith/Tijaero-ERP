// ==================== Enums ====================

export type QuoteType = 'quotation';

export type QuoteStatus =
  | 'created'
  | 'pending_approval'
  | 'submitted'
  | 'under_review'
  | 'approved'
  | 'sent'
  | 'confirmed'
  | 'accepted'
  | 'rejected'
  | 'expired'
  | 'partially_processed'
  | 'completed'
  | 'so_created';

export type DiscountType = 'none' | 'percentage' | 'fixed';
export type TaxMode = 'none' | 'inclusive' | 'exclusive';

// ==================== Quote Item Types ====================

export interface SalesQuoteItem {
  id: number;
  quote_id: number;
  product_id: number;
  quantity: number;
  selling_price: number;
  minimum_selling_price: number;
  warrenty_month: string;
  created_date: string;
  is_price_estimate: boolean;
  stock_status?: string; // 'in_stock', 'needs_procurement', or null
  description?: string;
  remark?: string;
  discount_percentage: number;
  item_status: 'pending' | 'so_created' | 'procurement' | 'po_created' | 'mo_created' | 'itn_created' | 'completed' | 'cancelled';  // per-item conversion status
  converted_qty: number;  // units already converted to SO
}

export interface SalesQuoteItemCreate {
  product_id: number;
  quantity: number;
  selling_price: number;
  minimum_selling_price: number;
  warrenty_month: string;
  is_price_estimate?: boolean;
  description?: string;
  remark?: string;
  discount_percent: number;
}

export interface SalesQuoteItemWithProduct extends SalesQuoteItem {
  product_name?: string;
  product_code?: string;
}

// ==================== Quote Types ====================

export interface SalesQuote {
  /** Concurrency token: echo it back as expected_version on update. */
  version?: string;
  id: number;
  quote_no: string;
  quote_type: QuoteType;
  customer_id: number;

  // Discount & Tax (persisted)
  discount_type?: DiscountType;
  discount_value?: number;
  tax_mode?: TaxMode;
  tax_rate?: number;

  created_date: string;
  created_date_time: string;
  /** Shown as "Expiry Date". */
  valid_until: string;
  /** Shown as "Requested Delivery Date". */
  expected_delivery_date?: string | null;
  /** Days after invoicing; 0 = due on receipt. */
  payment_term_days?: number | null;
  shipment_method?: string | null;

  status: QuoteStatus;
  approval: boolean;
  approval_id?: number;
  approved_by?: number;
  approved_by_name?: string;
  created_by_name?: string;
  updated_by_name?: string;
  special: boolean;
  sys_code?: number;

  is_estimate: boolean;
  remarks?: string;
  customer_notes?: string;
  total_amount: number;

  converted_to_invoice_id?: number;
  converted_at?: string;
  converted_by?: number;

  // Workflow date tracking
  submitted_date?: string;
  confirmed_date?: string;
  po_created_date?: string;
  approved_date?: string;
  approved_by_customer?: string;
  rejection_date?: string;
  conversion_date?: string;
  linked_po_id?: number;

  // Revision tracking
  parent_quote_id?: number;
  revision_number: number;

  // Rejection
  rejection_reason?: string;

  // Advance payment linked to this quotation
  advance_payment_id?: number;
  advance_amount?: number;

  created_at: string;
  updated_at: string;
}

export interface SalesQuoteWithItems extends SalesQuote {
  items: SalesQuoteItem[];
}

export interface RelatedPurchaseOrderSummary {
  id: number;
  purchasing_order_no: string;
  status: string;
  supplier_name?: string;
  ordered_quantity: number;
  received_quantity: number;
}

export interface SalesQuoteDetail extends SalesQuoteWithItems {
  customer_name?: string;
  converted_invoice_no?: string;
  related_purchase_orders: RelatedPurchaseOrderSummary[];
}

// ==================== Create/Update Types ====================

export interface SalesQuoteCreate {
  quote_type: QuoteType;
  customer_id: number;
  /** Shown as "Expiry Date". */
  valid_until: string;
  /** Shown as "Requested Delivery Date". */
  expected_delivery_date?: string | null;
  /** Days after invoicing; 0 = due on receipt. */
  payment_term_days?: number | null;
  shipment_method?: string | null;

  discount_type?: DiscountType;
  discount_value?: number;
  tax_mode?: TaxMode;
  tax_rate?: number;

  is_estimate?: boolean;
  remarks?: string;
  customer_notes?: string;
  special?: boolean;

  items: SalesQuoteItemCreate[];
}

export interface SalesQuoteUpdate {
  expected_version?: string;
  customer_id?: number;
  valid_until?: string;
  /** Shown as "Requested Delivery Date". */
  expected_delivery_date?: string | null;
  /** Days after invoicing; 0 = due on receipt. */
  payment_term_days?: number | null;
  shipment_method?: string | null;

  discount_type?: DiscountType;
  discount_value?: number;
  tax_mode?: TaxMode;
  tax_rate?: number;

  is_estimate?: boolean;
  remarks?: string;
  customer_notes?: string;
  special?: boolean;

  items?: SalesQuoteItemCreate[];
}

export interface SalesQuoteStatusUpdate {
  status: QuoteStatus;
  remarks?: string;
}

// ==================== Conversion Types ====================

export interface ConvertToInvoiceRequest {
  payment_method: string;
  cash_amount?: number;
  card_visa_amount?: number;
  card_mastercard_amount?: number;
  card_amex_amount?: number;
  cheque_amount?: number;
  cheque_date?: string;
  bank_transfer_amount?: number;
  credit_amount?: number;
  payment_adjustments?: number;
  remarks?: string;
}

export interface ConvertToInvoiceResponse {
  quote_id: number;
  quote_no: string;
  invoice_id: number;
  invoice_no: string;
  message: string;
}


// ==================== List/Filter Types ====================

export interface SalesQuoteList {
  items: SalesQuote[];
  total: number;
  page: number;
  per_page: number;
  pages: number;
}

export interface SalesQuoteFilter {
  quote_type?: QuoteType;
  status?: QuoteStatus;
  customer_id?: number;
  date_from?: string;
  date_to?: string;
  is_expired?: boolean;
  search?: string;
}

// Status display (label + color) lives in TStatusChip's STATUS_MAPS.quoteStatus
// — that's the map actually rendered on the Quotation pages, so it's the
// single source of truth instead of a second, easily-out-of-sync copy here.

// Partial SO request
export interface PartialSOItemRequest {
  item_id: number;
  quantity: number;
}
export interface CreatePartialSORequest {
  items: PartialSOItemRequest[];
  payment_method?: string;
  remarks?: string;
}

export const QUOTE_TYPE_LABELS: Record<QuoteType, string> = {
  quotation: 'Quotation',
};

// ==================== Stock Availability Types ====================

export interface StockAvailabilityItem {
  product_id: number;
  product_name?: string;
  requested_quantity: number;
  available_quantity: number;
  is_sufficient: boolean;
  /** Partial availability: requested_quantity minus what's already in stock. */
  to_purchase_quantity: number;
}

export interface StockAvailabilityResponse {
  quote_id: number;
  items: StockAvailabilityItem[];
  all_sufficient: boolean;
}

// ==================== Procurement / Reservation Types ====================

export interface ProcurementSummaryItem {
  item_id: number;
  product_id: number;
  product_name?: string;
  required_quantity: number;
  ordered_quantity: number;
  received_quantity: number;
  reserved_quantity: number;
  on_hand_quantity: number;
  available_quantity: number;
  outstanding_quantity: number;
  to_purchase_quantity: number;
}

/** What one of a product costs; null when no cost is known. Only for users with cost_price:view. */
export interface QuoteUnitCost {
  product_id: number;
  unit_cost: number | null;
}

export interface ProcurementSummaryResponse {
  quote_id: number;
  items: ProcurementSummaryItem[];
}

export interface ReleaseReservationRequest {
  item_id?: number;
  reason?: string;
}

export interface ReleaseReservationResponse {
  quote_id: number;
  units_released: number;
  message: string;
}

// ==================== Reject Quote Types ====================

export interface RejectQuoteRequest {
  reason?: string;
  cancel_linked_po?: boolean;
}

// ==================== Customer Approval Types ====================

export interface CustomerApprovalRequest {
  approved_by_customer?: string;
  remarks?: string;
}
