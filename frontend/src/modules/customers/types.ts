export type CustomerType = "individual" | "business";

/** Name to show in pickers, grids and documents: the company for business
 *  customers, the person's name for individuals. */
export const customerDisplayName = (
  c?: { customer_type?: CustomerType; customer_name: string; company_name?: string } | null,
): string =>
  !c
    ? ""
    : c.customer_type === "business" && c.company_name
      ? c.company_name
      : c.customer_name;

export interface Customer {
  id: number;
  /** Sequential display number (0001, 0002, ...) shown as the grid's first column. */
  customer_no: string;
  customer_type: CustomerType;
  customer_name: string;
  /** Person-only fields below are null for business customers. */
  title?: string;
  email?: string;
  mobile_contact_number?: string;
  /** More numbers besides mobile_contact_number, the primary one. */
  extra_contact_numbers?: string[];
  /** The general contact person at the customer (each address can have its own). */
  contact_person_title?: string | null;
  contact_person_name?: string | null;
  contact_person_designation?: string | null;
  contact_person_phone?: string | null;
  contact_person_email?: string | null;
  company_name?: string;
  vat_registration_number?: string;
  /** Tax treatment — see SUPPLIER_TAX_AREA (same list). */
  tax_area?: string;
  /** Receivables group — see CUSTOMER_ACCOUNTING_GROUP. */
  accounting_group?: string;
  /** customer | prospect | end_customer — see CUSTOMER_CATEGORY. */
  customer_category?: string;
  tax_registration_number?: string;
  company_registration_number?: string;
  occupation?: string;
  gender?: string;
  civil_status?: string;
  no_of_kids?: string;
  birthdate?: string;
  id_card_number?: string;
  passport_no?: string;
  bank_details?: string;
  bank_account_name?: string;
  bank_name?: string;
  bank_account_no?: string;
  bank_branch?: string;
  bank_branch_code?: string;
  bank_swift_code?: string;
  correspondent_bank_name?: string;
  correspondent_bank_location?: string;
  correspondent_bank_swift_code?: string;
  correspondent_bank_iban?: string;
  name_in_cheque_card?: string;
  credit_days: number;
  max_credit_limit: number;
  left_credit_amount?: number;
  initial_credit_amount?: number;
  active: boolean;
  /** The sales user who looks after this customer. */
  agent_user_id?: number | null;
  agent_name?: string | null;
  addresses?: CustomerAddress[];
  /** Incoterms 2020 code — see INCOTERMS. */
  incoterm?: string | null;
  shipment_method?: string | null;
  /** The freight company used for this customer (not the sales agent). */
  shipping_agent_id?: number | null;
  shipping_agent?: ShippingAgent | null;
  /** Other customers use this shipping agent too: its details are not edited here. */
  shipping_agent_shared?: boolean;
  country_id?: number;
  default_currency?: string;
  date_joined: string;
  created_at: string;
  updated_at: string;
  /** Concurrency token: echo it back as expected_version on update. */
  version?: string;
  created_by?: number;
  updated_by?: number;
  created_by_name?: string;
  updated_by_name?: string;
  /** New customer that is not approved yet. Never active; approving it makes it active. */
  is_draft?: boolean;
  /** Submitted and waiting for approval: locked until it is approved or rejected. */
  pending_approval?: boolean;
  approval_id?: number | null;
  submitted_at?: string | null;
  submitted_by_name?: string | null;
  /** Why it was last rejected (cleared when it is submitted again). */
  rejection_reason?: string | null;
  /** Tabs with required fields still empty ("Basic Info", "Address", "Payment"). */
  missing_tabs?: string[];
}

export type CustomerStatus = "Draft" | "Pending Approval" | "Rejected" | "Active" | "Inactive";

export const customerStatus = (c: Pick<Customer, "active" | "is_draft" | "pending_approval" | "rejection_reason">): CustomerStatus =>
  c.pending_approval ? "Pending Approval" : c.is_draft ? (c.rejection_reason ? "Rejected" : "Draft") : c.active ? "Active" : "Inactive";

export const CUSTOMER_STATUS_COLOR = { Draft: "warning", "Pending Approval": "info", Rejected: "error", Active: "success", Inactive: "default" } as const;

export interface CustomerCreate {
  customer_type?: CustomerType;
  customer_name: string;
  title?: string;
  email?: string;
  mobile_contact_number?: string;
  /** More numbers besides mobile_contact_number, the primary one. */
  extra_contact_numbers?: string[];
  /** The general contact person at the customer (each address can have its own). */
  contact_person_title?: string | null;
  contact_person_name?: string | null;
  contact_person_designation?: string | null;
  contact_person_phone?: string | null;
  contact_person_email?: string | null;
  company_name?: string;
  vat_registration_number?: string;
  /** Tax treatment — see SUPPLIER_TAX_AREA (same list). */
  tax_area?: string;
  /** Receivables group — see CUSTOMER_ACCOUNTING_GROUP. */
  accounting_group?: string;
  /** customer | prospect | end_customer — see CUSTOMER_CATEGORY. */
  customer_category?: string;
  tax_registration_number?: string;
  company_registration_number?: string;
  occupation?: string;
  gender?: string;
  civil_status?: string;
  no_of_kids?: string;
  birthdate?: string;
  id_card_number?: string;
  passport_no?: string;
  bank_details?: string;
  bank_account_name?: string;
  bank_name?: string;
  bank_account_no?: string;
  bank_branch?: string;
  bank_branch_code?: string;
  bank_swift_code?: string;
  correspondent_bank_name?: string;
  correspondent_bank_location?: string;
  correspondent_bank_swift_code?: string;
  correspondent_bank_iban?: string;
  name_in_cheque_card?: string;
  credit_days?: number;
  max_credit_limit?: number;
  left_credit_amount?: number;
  initial_credit_amount?: number;
  active?: boolean;
  agent_user_id?: number | null;
  /** The whole list: an address type left out is removed. Leave undefined to keep them as they are. */
  addresses?: CustomerAddress[];
  incoterm?: string | null;
  shipment_method?: string | null;
  /** Pick an existing shipping agent, or enter one in shipping_agent. */
  shipping_agent_id?: number | null;
  shipping_agent?: ShippingAgent | null;
  /** Form only: the Select Existing Agent toggle. */
  shipping_agent_existing?: boolean;
  country_id?: number;
  default_currency?: string;
}

export interface CustomerUpdate {
  expected_version?: string;
  customer_name?: string;
  title?: string;
  email?: string;
  mobile_contact_number?: string;
  /** More numbers besides mobile_contact_number, the primary one. */
  extra_contact_numbers?: string[];
  /** The general contact person at the customer (each address can have its own). */
  contact_person_title?: string | null;
  contact_person_name?: string | null;
  contact_person_designation?: string | null;
  contact_person_phone?: string | null;
  contact_person_email?: string | null;
  company_name?: string;
  tax_registration_number?: string;
  vat_registration_number?: string;
  /** Tax treatment — see SUPPLIER_TAX_AREA (same list). */
  tax_area?: string;
  /** Receivables group — see CUSTOMER_ACCOUNTING_GROUP. */
  accounting_group?: string;
  /** customer | prospect | end_customer — see CUSTOMER_CATEGORY. */
  customer_category?: string;
  occupation?: string;
  gender?: string;
  civil_status?: string;
  no_of_kids?: string;
  birthdate?: string;
  id_card_number?: string;
  passport_no?: string;
  bank_details?: string;
  bank_account_name?: string;
  bank_name?: string;
  bank_account_no?: string;
  bank_branch?: string;
  bank_branch_code?: string;
  bank_swift_code?: string;
  correspondent_bank_name?: string;
  correspondent_bank_location?: string;
  correspondent_bank_swift_code?: string;
  correspondent_bank_iban?: string;
  name_in_cheque_card?: string;
  credit_days?: number;
  max_credit_limit?: number;
  left_credit_amount?: number;
  initial_credit_amount?: number;
  active?: boolean;
  agent_user_id?: number | null;
  /** The whole list: an address type left out is removed. Leave undefined to keep them as they are. */
  addresses?: CustomerAddress[];
  incoterm?: string | null;
  shipment_method?: string | null;
  /** Pick an existing shipping agent, or enter one in shipping_agent. */
  shipping_agent_id?: number | null;
  shipping_agent?: ShippingAgent | null;
  /** Form only: the Select Existing Agent toggle. */
  shipping_agent_existing?: boolean;
  country_id?: number;
  default_currency?: string;
}


// Customer Advance Payments Types
export interface CustomerAdvancePayments {
  id: number;
  advance_payments_no: string;
  payment_method: string;
  payment_amount: number;
  remarks?: string;
  created_date: string;
  customer_id: number;
  cheque_date: string;
  active: boolean;
}

export interface CustomerAdvancePaymentsCreate {
  advance_payments_no: string;
  payment_method: string;
  payment_amount: number;
  remarks?: string;
  customer_id: number;
  cheque_date: string;
  active?: boolean;
}

export interface CustomerAdvancePaymentsUpdate {
  payment_method?: string;
  payment_amount?: number;
  remarks?: string;
  cheque_date?: string;
  active?: boolean;
}


// Customer Credit Notes Types
export interface CustomerCreditNotes {
  id: number;
  customer_id: number;
  date: string;
  amount: number;
  remark: string;
  invoice_no?: string;
}

export interface CustomerCreditNotesCreate {
  customer_id: number;
  amount: number;
  remark: string;
  invoice_no?: string;
}


// Customer Credits Settle Types
export interface CustomerCreditsSettleTransaction {
  id: number;
  payment_method: string;
  cheque_date: string;
  payment_amount: number;
  payment_method_number?: string;
  remarks?: string;
  created_date: string;
  customer_credit_settle_id: number;
  invoice_id: number;
}

export interface CustomerCreditsSettleTransactionCreate {
  payment_method: string;
  cheque_date: string;
  payment_amount: number;
  payment_method_number?: string;
  remarks?: string;
  invoice_id: number;
}

export interface CustomerCreditsSettle {
  id: number;
  customer_credits_settle_no: string;
  created_date: string;
  customer_id: number;
}

export interface CustomerCreditsSettleCreate {
  customer_credits_settle_no: string;
  customer_id: number;
  transactions: CustomerCreditsSettleTransactionCreate[];
}

export interface CustomerCreditsSettleWithTransactions extends CustomerCreditsSettle {
  transactions: CustomerCreditsSettleTransaction[];
}


// Customer Support Types
export interface CustomerCallLog {
  id: number;
  date: string;
  contact_person?: string;
  comment?: string;
  customer_support_id?: number;
}

export interface CustomerCallLogCreate {
  contact_person?: string;
  comment?: string;
  customer_support_id?: number;
}

export interface CustomerSupport {
  id: number;
  job_number: string;
  job_type: string;
  date: string;
  job_description?: string;
  contact_person: string;
  assigned_user_id: number;
  customer_id?: number;
  invoice_id?: number;
}

export interface CustomerSupportCreate {
  job_number: string;
  job_type: string;
  date: string;
  job_description?: string;
  contact_person: string;
  assigned_user_id: number;
  customer_id?: number;
  invoice_id?: number;
}

export interface CustomerSupportUpdate {
  job_type?: string;
  date?: string;
  job_description?: string;
  contact_person?: string;
  assigned_user_id?: number;
  customer_id?: number;
  invoice_id?: number;
}

export interface CustomerSupportWithCallLogs extends CustomerSupport {
  call_logs: CustomerCallLog[];
}

/** The person to reach at one of the customer's addresses, or at the customer in general. */
export interface CustomerContactPerson {
  title?: string | null;
  full_name: string;
  designation?: string | null;
  email?: string | null;
  phone?: string | null;
}

export const CUSTOMER_ADDRESS_TYPES = [
  { value: "billing", label: "Billing Address" },
  { value: "shipping", label: "Shipping Address" },
  { value: "warehouse", label: "Warehouse Address" },
] as const;

export type CustomerAddressType = (typeof CUSTOMER_ADDRESS_TYPES)[number]["value"];

/** One address per type, with the person to contact there. */
export interface CustomerAddress {
  address_type: CustomerAddressType;
  /** One address of the customer is the primary one. */
  is_primary: boolean;
  address_line1?: string | null;
  address_line2?: string | null;
  city?: string | null;
  state?: string | null;
  postal_code?: string | null;
  country_id?: number | null;
  contact?: CustomerContactPerson | null;
}

/** A freight / forwarding company, shared by all customers. */
export interface ShippingAgent {
  /** Missing until it is saved. */
  id?: number;
  name: string;
  company?: string | null;
  phone?: string | null;
  email?: string | null;
  address?: string | null;
}

/** A user who can be picked as a customer's agent. */
export interface CustomerAgent {
  id: number;
  name: string;
}
