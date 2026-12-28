export interface Category {
  id: number;
  name: string;
  category_code: string;
  memo?: string;
  description?: string;
  active: boolean;
  created_date: string;
  created_at: string;
  updated_at: string;
  created_by?: number;
  updated_by?: number;
  created_by_name?: string;
  updated_by_name?: string;
  // Full-precision change token from the backend; echo it back as
  // expected_version when saving (see app.common.concurrency.version_token).
  version?: string;
}

export interface CategoryCreate {
  // category_code is generated server-side — not sent by the client.
  name: string;
  memo?: string;
  description?: string;
  active?: boolean;
}

export interface CategoryUpdate {
  name?: string;
  memo?: string;
  description?: string;
  active?: boolean;
  // Optimistic-concurrency check: the `version` the client last saw
  // (preferred, exact) or its updated_at (second precision). The backend
  // rejects the save with a 409 if the record changed since.
  expected_updated_at?: string;
  expected_version?: string;
}

export interface Brand {
  id: number;
  brand_name: string;
  brand_code: string;
  description?: string;
  active: boolean;
  created_at?: string;
  updated_at?: string;
  created_by?: number;
  updated_by?: number;
  created_by_name?: string;
  updated_by_name?: string;
  // Full-precision change token from the backend; echo it back as
  // expected_version when saving (see app.common.concurrency.version_token).
  version?: string;
}

export interface BrandCreate {
  // brand_code is generated server-side — not sent by the client.
  brand_name: string;
  description?: string;
  active?: boolean;
}

export interface BrandUpdate {
  brand_name?: string;
  description?: string;
  active?: boolean;
  // Optimistic-concurrency check: the `version` the client last saw
  // (preferred, exact) or its updated_at (second precision). The backend
  // rejects the save with a 409 if the record changed since.
  expected_updated_at?: string;
  expected_version?: string;
}

export interface Product {
  id: number;
  name: string;
  item_code: string;
  model?: string;
  item_type: string;
  unit_of_measure: string;
  tracking_type: "serial" | "batch" | "none";
  over_receipt_tolerance_pct?: number;  // % a PO line may be over-received
  under_receipt_tolerance_pct?: number;  // % short at which a PO line counts as fully received
  /** Manufacturing: a produced batch expires this many days after production (null = no expiry). */
  shelf_life_days?: number | null;
  /** Manufacturing: production output stays frozen until it passes a quality check. */
  requires_qc?: boolean;
  description?: string;
  website_active: boolean;
  website_price?: number;
  selling_price?: number;  // Selling price for sales stock
  active: boolean;
  cost_price: number;
  /** VAT/tax % added to this product's purchase order lines. */
  tax_rate?: number;
  category_id: number;
  items_brand_id: number;
  image_url?: string;
  /** General section (product master). */
  product_type_id?: number | null;
  product_type_name?: string | null;
  hs_code_id?: number | null;
  hs_code?: string | null;
  hs_code_description?: string | null;
  product_family?: string | null;
  target_market?: string | null;
  required_certificate?: string | null;
  /** Item Catalog item this product sells (null = service / non-stock). */
  material_id?: number | null;
  material_item_code?: string | null;
  material_name?: string | null;
  created_date: string;
  added_date: string;
  created_at: string;
  updated_at: string;
  created_by?: number;
  updated_by?: number;
  created_by_name?: string;
  updated_by_name?: string;
  price_tiers: PriceTier[];
  // Bulk-attached by the backend service (not real Product columns) — the
  // product's current minimum selling price and its preferred supplier's
  // company name, so the browse table can show them without a per-row fetch.
  minimum_selling_price?: number | null;
  preferred_supplier_name?: string | null;
  // Full-precision change token from the backend; echo it back as
  // expected_version when saving (see app.common.concurrency.version_token).
  version?: string;
}

export interface PriceTier {
  id: number;
  product_id: number;
  cost_price: number;
  minimum_selling_price: number;
  selling_price: number;
  website_price?: number;
  remark?: string;
  is_active: boolean;
  created_at?: string;
  updated_at?: string;
}

export interface PriceTierCreate {
  cost_price: number;
  minimum_selling_price: number;
  selling_price: number;
  website_price?: number;
  remark?: string;
  is_active?: boolean;
}

export interface PriceTierUpdate {
  cost_price?: number;
  minimum_selling_price?: number;
  selling_price?: number;
  website_price?: number;
  remark?: string;
  is_active?: boolean;
}

// ── Product Design Brief ──────────────────────────────────────────────────────
/** draft → confirmed (locked for good) | rejected (reason; editing returns it to draft). */
export type DesignBriefStatus = "draft" | "confirmed" | "rejected";
/** BOM Structure: sent for approval first; "confirmed" = approved (locked). */
export type BomStructureStatus = DesignBriefStatus | "pending";

export interface DesignBriefLine {
  id: number;
  material_id: number;
  /** Snapshot of the Item Catalog item taken when the line was saved. */
  item_code: string;
  item_name: string;
  category_id?: number | null;
  category_name?: string | null;
  brief?: string | null;
  sort_order: number;
}

export interface DesignBrief {
  id: number;
  product_id: number;
  status: DesignBriefStatus;
  notes?: string | null;
  lines: DesignBriefLine[];
  confirmed_by_name?: string | null;
  confirmed_at?: string | null;
  rejected_by_name?: string | null;
  rejected_at?: string | null;
  reject_reason?: string | null;
  created_by_name?: string | null;
  updated_by_name?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  /** Echo back as expected_version on every write. */
  version?: string | null;
}

export interface DesignBriefLineInput {
  material_id: number;
  brief?: string | null;
}

export interface DesignBriefSave {
  expected_version: string | null;
  notes?: string | null;
  lines: DesignBriefLineInput[];
}

/** An active Item Catalog item offered in the Design Brief picker. */
export interface DesignBriefItemOption {
  id: number;
  item_code: string;
  name: string;
  category_id: number;
  category_name?: string | null;
  unit_of_measure?: string | null;
  colour?: string | null;
  unit_dimensions?: string | null;
  design_required: boolean;
  /** The preferred supplier's current price (only sent to users who may see cost prices). */
  unit_price?: number | null;
  price_supplier_name?: string | null;
}

// ── Product Design Detail (after the Design Brief is confirmed) ──────────────
export interface DesignDetailLine {
  id: number;
  material_id: number;
  item_code: string;
  item_name: string;
  category_id?: number | null;
  category_name?: string | null;
  /** The confirmed brief's text for this item (null for items added on the detail). */
  brief?: string | null;
  quantity: number;
  colour?: string | null;
  size?: string | null;
  design_url?: string | null;
  sort_order: number;
}

export interface DesignDetail {
  id: number;
  product_id: number;
  status: DesignBriefStatus;
  special_instructions?: string | null;
  packing_instructions?: string | null;
  lines: DesignDetailLine[];
  confirmed_by_name?: string | null;
  confirmed_at?: string | null;
  rejected_by_name?: string | null;
  rejected_at?: string | null;
  reject_reason?: string | null;
  created_by_name?: string | null;
  updated_by_name?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  version?: string | null;
}

export interface DesignDetailSave {
  expected_version: string | null;
  special_instructions?: string | null;
  packing_instructions?: string | null;
  lines: {
    material_id: number;
    quantity: number;
    brief?: string | null;
    colour?: string | null;
    size?: string | null;
    design_url?: string | null;
  }[];
}

// ── Product BOM Structure (steps until packed, materials per step) ───────────
/** Read-only structure of another product whose stock item is used as a material (multi-level). */
export interface BomSubStructure {
  product_id: number;
  product_code: string;
  product_name: string;
  status: BomStructureStatus;
  steps: BomStep[];
}

export interface BomMaterial {
  id: number;
  material_id: number;
  item_code: string;
  item_name: string;
  category_id?: number | null;
  category_name?: string | null;
  unit_of_measure?: string | null;
  /** Per one of its BOM. */
  quantity: number;
  scrap_pct: number;
  notes?: string | null;
  sort_order: number;
  /** The preferred supplier's current price (only sent to users who may see cost prices). */
  unit_price?: number | null;
  price_supplier_name?: string | null;
  sub_structure?: BomSubStructure | null;
}

/** A Manufacturing work center as a routing step uses it (current rates). */
export interface BomWorkCenter {
  id: number;
  code: string;
  name: string;
  active: boolean;
  is_outside: boolean;
  capacity: number;
  efficiency_pct: number;
  working_hours_per_day: number;
  labor_rate_per_hour: number;
  overhead_rate_per_hour: number;
  /** Fill the BOM's fields when the center is picked. */
  default_setup_minutes?: number | null;
  default_move_minutes?: number | null;
  default_workers?: number | null;
  default_outside_unit_cost?: number | null;
}

/** One BOM of the tree = one stage / routing operation; it is made after the BOMs under it. */
export interface BomStep {
  id: number;
  /** The BOM this one is made for; null = the root BOM. */
  parent_id?: number | null;
  /** How many of this BOM go into one of its parent. */
  quantity: number;
  sort_order: number;
  name: string;
  work_area?: string | null;
  /** Run time per finished product (minutes). */
  minutes_per_unit?: number | null;
  instructions?: string | null;
  work_center_id?: number | null;
  work_center?: BomWorkCenter | null;
  /** Per batch. */
  setup_minutes?: number | null;
  /** Waiting / moving to the next step. */
  move_minutes?: number | null;
  workers?: number | null;
  /** Outside work centers only. */
  outside_unit_cost?: number | null;
  materials: BomMaterial[];
}

export interface BomStructure {
  id: number;
  product_id: number;
  status: BomStructureStatus;
  notes?: string | null;
  steps: BomStep[];
  submitted_by_name?: string | null;
  submitted_at?: string | null;
  /** Set while pending: the approval to approve / reject. */
  approval_id?: number | null;
  confirmed_by_name?: string | null;
  confirmed_at?: string | null;
  rejected_by_name?: string | null;
  rejected_at?: string | null;
  reject_reason?: string | null;
  created_by_name?: string | null;
  updated_by_name?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  version?: string | null;
}

export interface BomStructureSave {
  expected_version: string | null;
  notes?: string | null;
  /** Parents before their children. */
  steps: {
    name: string;
    parent_index: number | null;
    quantity: number;
    work_area?: string | null;
    minutes_per_unit?: number | null;
    instructions?: string | null;
    work_center_id?: number | null;
    setup_minutes?: number | null;
    move_minutes?: number | null;
    workers?: number | null;
    outside_unit_cost?: number | null;
    materials: { material_id: number; quantity: number; scrap_pct: number; notes?: string | null }[];
  }[];
}

/** One row of the BOM Structures list page. */
export interface BomStructureListRow {
  id: number;
  product_id: number;
  product_code: string;
  product_name: string;
  product_active: boolean;
  category_name?: string | null;
  status: BomStructureStatus;
  step_count: number;
  material_count: number;
  total_minutes?: number | null;
  created_by_name?: string | null;
  created_at?: string | null;
  updated_by_name?: string | null;
  updated_at?: string | null;
  confirmed_by_name?: string | null;
  confirmed_at?: string | null;
}

export interface BomStructurePage {
  items: BomStructureListRow[];
  total: number;
  page: number;
  size: number;
  pages: number;
  /** Per status for the current search (ignores the status filter). */
  counts: { all: number; draft: number; pending: number; confirmed: number; rejected: number };
}

export interface MinimumPrice {
  id: number;
  minimum_price: number;
  product_id: number;
  created_date: string;
  created_at: string;
  updated_at: string;
}

export interface MinimumPriceCreate {
  minimum_price: number;
}

export interface ProductCreate {
  // item_code is generated server-side — not sent by the client.
  name: string;
  model?: string;
  item_type: string;
  unit_of_measure?: string;
  tracking_type?: string;
  over_receipt_tolerance_pct?: number;
  under_receipt_tolerance_pct?: number;
  shelf_life_days?: number | null;
  requires_qc?: boolean;
  description?: string;
  website_active?: boolean;
  website_price?: number;
  selling_price?: number;  // Selling price for sales stock
  active?: boolean;
  cost_price?: number;
  tax_rate?: number;
  category_id: number;
  items_brand_id: number;
  image_url?: string;
  /** Mandatory for products (the API enforces it); optional here so Materials can share the type. */
  product_type_id?: number;
  hs_code_id?: number;
  product_family?: string;
  target_market?: string;
  required_certificate?: string;
  // Initial minimum selling price, saved in the same transaction as the product.
  minimum_selling_price?: number;
  // Linked Item Catalog item; omitted = not linked (saving a product never creates an item).
  material_id?: number;
}

export interface ProductUpdate {
  name?: string;
  model?: string;
  item_type?: string;
  unit_of_measure?: string;
  tracking_type?: string;
  over_receipt_tolerance_pct?: number;
  under_receipt_tolerance_pct?: number;
  // null clears the shelf life
  shelf_life_days?: number | null;
  requires_qc?: boolean;
  description?: string;
  website_active?: boolean;
  website_price?: number;
  selling_price?: number;  // Selling price for sales stock
  active?: boolean;
  cost_price?: number;
  tax_rate?: number;
  category_id?: number;
  items_brand_id?: number;
  product_type_id?: number;
  hs_code_id?: number;
  product_family?: string;
  target_market?: string;
  required_certificate?: string;
  // Linked Item Catalog item (null clears the link; refused while the product has stock).
  material_id?: number | null;
  // No image_url: the upload/remove image endpoints are its only writers, so
  // a form save can't revert a just-uploaded image.
  // Saved as a new minimum-price history row, in the same transaction as the
  // product update, only when it differs from the current value.
  minimum_selling_price?: number;
  // Optimistic-concurrency check: the `version` the client last saw
  // (preferred, exact) or its updated_at (second precision). The backend
  // rejects the save with a 409 if the record changed since.
  expected_updated_at?: string;
  expected_version?: string;
}

// Product with related details
export interface ProductWithDetails extends Product {
  category?: Category;
  brand?: Brand;
}

// Minimum Price types
export interface MinimumPrice {
  id: number;
  minimum_price: number;
  product_id: number;
  created_date: string;
  created_at: string;
  updated_at: string;
}

export interface MinimumPriceCreate {
  minimum_price: number;
}

// Sales Stock Types - items available for sale
// Mirrors backend StockStatus (app/common/enums.py)
export type SalesStockStatus =
  | "available"
  | "sold"
  | "reserved"
  | "returned"
  | "returned_to_supplier"
  | "returned_non_restockable"
  | "return_pending"
  | "transferred"
  | "transfer_pending"
  | "in_transit"
  | "damaged"
  | "frozen"
  | "cancelled";

export interface SalesStock {
  id: number;
  product_id: number;
  barcode?: string | null;  // null for batch/none-tracked lots
  quantity: number;  // units this row represents (1 for serial)
  batch_no?: string | null;
  expiry_date?: string | null;
  branch_code: string;
  location_id?: number;  // Current physical location (good_received_locations)
  good_received_note_id: number;
  purchasing_order_items_id: number;
  warranty_month?: string;  // Warranty period from PO or entered in GRN
  status: SalesStockStatus;
  is_active: boolean;  // Soft delete flag
  returned_date?: string;  // When item was returned
  purchase_return_id?: number;  // Link to return record
  added_date: string;
  grn_no?: string;  // GRN number from relationship
  location_name?: string;  // Location name from GRN
  cost_price?: number;  // Cost price from product
  selling_price?: number;  // Selling price from product
  minimum_selling_price?: number;  // Minimum selling price from product
  product_name?: string;  // Product name from relationship
  item_code?: string;  // Item code from product
  brand_id?: number;  // Brand ID from product
}

export interface SalesStockCreate {
  product_id: number;
  barcode?: string;  // required for serial-tracked products only
  quantity?: number;  // defaults to 1; the lot size for batch/none products
  batch_no?: string;
  expiry_date?: string;
  branch_code: string;
  location_id?: number;  // good_received_locations_id from GRN
  good_received_note_id: number;
  purchasing_order_items_id: number;
  warranty_month?: string;  // From PO item or entered in GRN
  status?: string;
}

// Branch-scoped KPI counters returned alongside the paginated list
export interface SalesStockSummary {
  in_stock: number;
  reserved: number;
  sold_today: number;
  returned: number; // purchase returns: sent back to a supplier or waiting to go
  in_transit: number; // item-transfer units between branches
  damaged: number; // units marked damaged
}

// Server-side paginated sales-stock response
export interface SalesStockPaginated {
  items: SalesStock[];
  total: number;
  summary: SalesStockSummary;
}

// One product's aggregated on-hand position (Stock Summary view)
export interface StockSummaryRow {
  product_id: number | null;
  material_id?: number | null;
  item_code: string;
  product_name: string;
  brand_name?: string | null;
  category_name?: string | null;
  unit_of_measure: string;
  total_quantity: number;
  allocated_quantity: number;
  available_quantity: number;
  issued_quantity: number;
  freezed_quantity: number;
  in_transit_quantity: number;
  damaged_quantity: number;
  unit_cost?: number | null;
  total_value?: number | null;
  in_house_date?: string | null;
  ageing_days?: number | null;
  supplier_name?: string | null;
  supplier_code?: string | null;
  invoice_no?: string | null;
  low_stock: boolean;
}

export interface StockSummaryPaginated {
  items: StockSummaryRow[];
  total: number;
}

// Extra context for a tracking event
export interface StockTrackingEventExtra {
  po_no?: string | null;
  location?: string | null;
  branch?: string | null;
  selling_price?: number | null;
  return_price?: number | null;
  condition?: string | null;
  restocked?: boolean | null;
  from_location?: string | null;
  to_location?: string | null;
  received?: boolean | null;
  status?: string | null;
}

// Stock Tracking Event — one entry in the item's lifecycle timeline
export interface StockTrackingEvent {
  date: string | null;
  action: string;          // Received, Sold, Customer Return, Returned to Supplier, Transferred, Marked Damaged
  details: string;         // Human-readable description
  reference_type: string | null;  // GRN, Invoice, SaleReturn, PurchaseReturn, ITN
  reference_no: string | null;
  extra: StockTrackingEventExtra;
  color: string;           // Timeline dot colour
}

// Company Assets Types - Real table for company-owned items
export interface CompanyAsset {
  id: number;
  product_id?: number;
  inventory_no: string;
  item: string;
  description?: string;
  branch_code: string;
  asigned_to?: number;
  barcode?: string;
  warranty_month?: string;
  good_received_note_id?: number;
  purchasing_order_items_id?: number;
  status: "available" | "in_use" | "retired" | "disposed" | "returned";
  return_reason?: string;
  sale_return_id?: number;
  source?: "grn" | "sale_return";
  added_date?: string;
  // Enriched fields from backend
  product_name?: string;
  item_code?: string;
  brand_id?: number;
  cost_price?: number;
  grn_no?: string;
}

export interface CompanyAssetCreate {
  product_id?: number;
  inventory_no: string;
  item: string;
  description?: string;
  branch_code: string;
  asigned_to?: number;
  barcode?: string;
  warranty_month?: string;
  good_received_note_id?: number;
  purchasing_order_items_id?: number;
  status?: string;
  return_reason?: string;
  sale_return_id?: number;
  source?: string;
}
