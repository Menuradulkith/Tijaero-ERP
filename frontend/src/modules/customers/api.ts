import apiClient from "@/api/client";
import {
  Customer,
  CustomerAgent,
  ShippingAgent,
  CustomerCreate,
  CustomerUpdate,
  CustomerCreditsSettle,
  CustomerCreditsSettleCreate,
  CustomerCreditsSettleWithTransactions,
} from "./types";
import { normalizePhone } from "@/components/tijaero";
import { cleanAddresses } from "./addresses";

// Type definitions for credit management responses
export interface CustomerCreditSummary {
  customer_id: number;
  customer_name: string;
  credit_days: number;
  max_credit_limit: number;
  initial_credit_amount: number;
  left_credit_amount: number;
  outstanding_credit: number;
  available_credit: number;
  overdue_count: number;
  total_overdue_amount: number;
  overdue_invoices: {
    invoice_id: number;
    invoice_no: string;
    invoice_date: string;
    due_date: string;
    days_overdue: number;
    credit_amount: number;
    remaining_amount: number;
  }[];
}

export interface CreditCheckResult {
  allowed: boolean;
  current_outstanding: number;
  new_credit_amount: number;
  new_total_outstanding: number;
  max_credit_limit: number;
  available_credit: number;
  will_exceed_limit: boolean;
  excess_amount: number;
  overdue_count: number;
  has_overdue: boolean;
  message: string;
}

// Comprehensive credit sale validation result
export interface CreditSaleValidationResult {
  allowed: boolean;
  time_check: {
    allowed: boolean;
    current_time: string;
    current_hour: number;
    allowed_start: string;
    allowed_end: string;
    message: string;
  } | null;
  customer_check: {
    valid: boolean;
    customer_id: number;
    customer_name: string;
    active: boolean;
    has_phone: boolean;
    has_email: boolean;
    has_address: boolean;
    errors: string[];
    warnings: string[];
  } | null;
  credit_check: {
    current_outstanding: number;
    new_credit_amount: number;
    new_total_outstanding: number;
    max_credit_limit: number;
    available_credit: number;
    will_exceed_limit: boolean;
    excess_amount: number;
    overdue_count: number;
    total_overdue_amount: number;
    has_overdue: boolean;
  } | null;
  errors: string[];
  warnings: string[];
}

export interface AgingReport {
  current: { count: number; amount: number };
  "1_30_days": { count: number; amount: number };
  "31_60_days": { count: number; amount: number };
  "61_90_days": { count: number; amount: number };
  over_90_days: { count: number; amount: number };
  total: { count: number; amount: number };
}

export interface CustomerStatement {
  customer_id: number;
  customer_name: string;
  from_date: string | null;
  to_date: string | null;
  credit_days: number;
  max_credit_limit: number;
  current_balance: number;
  statement_lines: {
    date: string;
    type: "SALE" | "PAYMENT";
    reference: string;
    description: string;
    debit: number;
    credit: number;
    balance: number;
    due_date: string | null;
  }[];
}

// Helper to clean empty strings to null for optional fields
const cleanCustomerData = (data: CustomerCreate | CustomerUpdate) => {
  return {
    ...data,
    email: data.email?.trim() || null,
    extra_contact_numbers: data.extra_contact_numbers?.map(normalizePhone).filter(Boolean),
    contact_person_title: data.contact_person_title?.trim() || null,
    contact_person_name: data.contact_person_name?.trim() || null,
    contact_person_designation: data.contact_person_designation?.trim() || null,
    contact_person_phone: normalizePhone(data.contact_person_phone) || null,
    contact_person_email: data.contact_person_email?.trim() || null,
    incoterm: data.incoterm || null,
    shipment_method: data.shipment_method || null,
    shipping_agent_existing: undefined, // form only
    company_name: data.company_name?.trim() || null,
    tax_registration_number: data.tax_registration_number?.trim() || null,
    vat_registration_number: data.vat_registration_number?.trim() || undefined,
    occupation: data.occupation?.trim() || null,
    birthdate: data.birthdate?.trim() || null,
    id_card_number: data.id_card_number?.trim() || null,
    passport_no: data.passport_no?.trim() || null,
    bank_details: data.bank_details?.trim() || null,
    bank_account_name: data.bank_account_name?.trim() || null,
    bank_name: data.bank_name?.trim() || null,
    bank_account_no: data.bank_account_no?.trim() || null,
    bank_branch: data.bank_branch?.trim() || null,
    bank_branch_code: data.bank_branch_code?.trim() || null,
    bank_swift_code: data.bank_swift_code?.trim() || null,
    correspondent_bank_name: data.correspondent_bank_name?.trim() || null,
    correspondent_bank_location: data.correspondent_bank_location?.trim() || null,
    correspondent_bank_swift_code: data.correspondent_bank_swift_code?.trim() || null,
    correspondent_bank_iban: data.correspondent_bank_iban?.trim() || null,
    name_in_cheque_card: data.name_in_cheque_card?.trim() || null,
    agent_user_id: data.agent_user_id ?? null,
    addresses: data.addresses && cleanAddresses(data.addresses),
  };
};

export interface PagedCustomers {
  items: Customer[];
  total: number;
  page: number;
  size: number;
  pages: number;
}

export const customersApi = {
  // One page of customers; search, filters and sort run on the server
  getPage: async (params: {
    page: number;
    size: number;
    q?: string;
    active?: boolean;
    draft?: boolean;
    pending?: boolean;
    customer_type?: string;
    agent_user_id?: number;
    sort_by?: string;
    order?: "asc" | "desc";
  }) => {
    const clean = Object.fromEntries(
      Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "")
    );
    const response = await apiClient.get<PagedCustomers>("/customers/paged", { params: clean });
    return response.data;
  },

  getAll: async (skip = 0, limit = 100000, activeOnly = true) => {
    const response = await apiClient.get<Customer[]>("/customers/", {
      params: { skip, limit, active_only: activeOnly },
    });
    return response.data;
  },

  search: async (query: string, skip = 0, limit = 100000, activeOnly = true) => {
    const response = await apiClient.get<Customer[]>("/customers/search", {
      params: { q: query, skip, limit, active_only: activeOnly },
    });
    return response.data;
  },

  getById: async (id: number) => {
    const response = await apiClient.get<Customer>(`/customers/${id}`);
    return response.data;
  },

  /** Sales users who can be picked as a customer's agent. */
  getAgents: async () => {
    const response = await apiClient.get<CustomerAgent[]>("/customers/agents");
    return response.data;
  },

  /** Freight companies already created, for any customer. */
  getShippingAgents: async () => {
    const response = await apiClient.get<ShippingAgent[]>("/customers/shipping-agents");
    return response.data;
  },

  create: async (data: CustomerCreate) => {
    const cleanData = cleanCustomerData(data);
    const response = await apiClient.post<Customer>("/customers/", cleanData);
    return response.data;
  },

  update: async (id: number, data: CustomerUpdate) => {
    const cleanData = cleanCustomerData(data);
    const response = await apiClient.put<Customer>(`/customers/${id}`, cleanData);
    return response.data;
  },

  /** Active <-> inactive only. Not `update`: that one sends every missing field as null and would clear it. */
  setActive: async (customer: Pick<Customer, "id" | "version">, active: boolean) => {
    const response = await apiClient.put<Customer>(`/customers/${customer.id}`, {
      active,
      expected_version: customer.version,
    });
    return response.data;
  },

  /** Send a complete draft for approval. */
  submit: async (customer: Pick<Customer, "id" | "version">) => {
    const response = await apiClient.post<Customer>(`/customers/${customer.id}/submit`, {
      expected_version: customer.version,
    });
    return response.data;
  },

  // ==================== CREDIT MANAGEMENT ====================

  getCreditSummary: async (customerId: number) => {
    const response = await apiClient.get<CustomerCreditSummary>(
      `/customers/${customerId}/credit-summary`
    );
    return response.data;
  },

  checkCredit: async (
    customerId: number,
    saleAmount: number,
    allowOverLimit = false
  ) => {
    const response = await apiClient.post<CreditCheckResult>(
      `/customers/${customerId}/credit-check`,
      null,
      { params: { sale_amount: saleAmount, allow_over_limit: allowOverLimit } }
    );
    return response.data;
  },

  /**
   * Comprehensive credit sale validation.
   * Checks time restriction, customer eligibility, and credit limits.
   */
  validateCreditSale: async (
    customerId: number,
    saleAmount: number,
    options?: { skipTimeCheck?: boolean; allowOverLimit?: boolean }
  ) => {
    const response = await apiClient.post<CreditSaleValidationResult>(
      `/customers/${customerId}/credit-sale-validation`,
      null,
      { 
        params: { 
          sale_amount: saleAmount, 
          skip_time_check: options?.skipTimeCheck ?? false,
          allow_over_limit: options?.allowOverLimit ?? false 
        } 
      }
    );
    return response.data;
  },

  getAgingReport: async (customerId: number) => {
    const response = await apiClient.get<AgingReport>(
      `/customers/${customerId}/aging-report`
    );
    return response.data;
  },

  getAllAgingReport: async () => {
    const response = await apiClient.get<AgingReport>("/customers/reports/aging");
    return response.data;
  },

  getStatement: async (
    customerId: number,
    fromDate?: string,
    toDate?: string
  ) => {
    const response = await apiClient.get<CustomerStatement>(
      `/customers/${customerId}/statement`,
      { params: { from_date: fromDate, to_date: toDate } }
    );
    return response.data;
  },

  // ==================== CREDIT SETTLEMENTS ====================

  createCreditSettlement: async (
    customerId: number,
    data: CustomerCreditsSettleCreate
  ) => {
    const response = await apiClient.post<CustomerCreditsSettle>(
      `/customers/${customerId}/credit-settlements`,
      data
    );
    return response.data;
  },

  getCreditSettlements: async (customerId: number, skip = 0, limit = 100000) => {
    const response = await apiClient.get<CustomerCreditsSettle[]>(
      `/customers/${customerId}/credit-settlements`,
      { params: { skip, limit } }
    );
    return response.data;
  },

  getCreditSettlement: async (customerId: number, settlementId: number) => {
    const response = await apiClient.get<CustomerCreditsSettleWithTransactions>(
      `/customers/${customerId}/credit-settlements/${settlementId}`
    );
    return response.data;
  },

  getPaymentReport: async (params?: {
    date_from?: string;
    date_to?: string;
    customer_id?: number;
  }) => {
    const response = await apiClient.get<CustomerPaymentReport>(
      "/customers/payments/report",
      { params }
    );
    return response.data;
  },

  getOutstandingDocuments: async (params?: {
    customer_id?: number;
  }) => {
    const response = await apiClient.get<OutstandingDocumentsReport>(
      "/customers/outstanding-documents",
      { params }
    );
    return response.data;
  },
};

// Customer payment report types
export interface CustomerPaymentReportItem {
  id: number;
  date: string;
  customer_id: number;
  customer_name: string;
  document_no: string;
  invoice_refs: string;
  payment_method: string;
  amount: number;
  remarks: string;
}

export interface CustomerPaymentReportSummary {
  total_amount: number;
  total_count: number;
  credit_settlements: number;
  credit_settlements_count: number;
}

export interface CustomerPaymentReport {
  items: CustomerPaymentReportItem[];
  summary: CustomerPaymentReportSummary;
}

// Outstanding Documents types
export interface OutstandingDocumentItem {
  invoice_id: number;
  invoice_no: string;
  invoice_date: string;
  customer_id: number;
  customer_name: string;
  credit_amount: number;
  paid_amount: number;
  balance_due: number;
  due_date: string;
  days_overdue: number;
  is_overdue: boolean;
}

export interface OutstandingDocumentSummary {
  total_documents: number;
  total_outstanding: number;
  total_overdue: number;
  overdue_count: number;
}

export interface OutstandingDocumentsReport {
  items: OutstandingDocumentItem[];
  summary: OutstandingDocumentSummary;
}

