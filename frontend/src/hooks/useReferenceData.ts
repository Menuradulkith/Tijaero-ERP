/**
 * useReferenceData - Optimized hook for fetching multiple reference datasets in a single API call.
 * 
 * This hook reduces the number of API calls needed when loading pages that require
 * multiple reference datasets (categories, brands, locations, products, etc.)
 * 
 * BEFORE: 6 separate API calls
 * AFTER: 1 aggregated API call
 * 
 * @example
 * // Fetch categories and brands in one call
 * const { data, isLoading } = useReferenceData(["categories", "brands"]);
 * 
 * // Access other individual datasets
 * const categories = data?.categories || [];
 */

import apiClient from "@/api/client";
import { useQuery, UseQueryOptions } from "@tanstack/react-query";

// Types for reference data items
export interface CategoryRef {
  id: number;
  name: string;
  is_active?: boolean;
}

export interface BrandRef {
  id: number;
  brand_name: string;
}

export interface LocationRef {
  id: number;
  name: string;
}

export interface ProductRef {
  id: number;
  name: string;
  item_code: string;
  category_id?: number;
  items_brand_id?: number;
  cost_price?: number;
  selling_price?: number;
  item_type?: string;
  unit_of_measure?: string;
  website_active?: boolean;
  active?: boolean;
  description?: string;
  model?: string;
  website_price?: number;
  minimum_price?: number;
  price_tiers?: any[];
}

export interface CountryRef {
  id: number;
  name: string;
  iso: string;
}

export interface CurrencyRef {
  id: number;
  code: string;
  name: string;
  symbol: string;
}

export interface SupplierRef {
  id: number;
  company_name: string;
}

export interface CustomerRef {
  id: number;
  customer_name: string;
  customer_type?: "individual" | "business";
  company_name?: string;
  mobile_contact_number?: string;
  email?: string;
  active?: boolean;
  /** Not approved yet: may get quotations, not orders. */
  is_draft?: boolean;
  pending_approval?: boolean;
  /** Payment terms and shipment method: defaults for a new quotation. */
  credit_days?: number | null;
  shipment_method?: string | null;
}

export interface EmployeeRef {
  id: number;
  employee_id: string;
  user_id?: number | null;
  first_name: string;
  last_name: string;
  full_name: string;
}

export interface SalesStockRef {
  id: number;
  product_code: string;
  product_name: string;
  description?: string;
  category_id?: number;
  brand_id?: number;
  unit_of_measure?: string;
  reorder_level?: number;
  status: boolean;
  available_quantity: number;
}

// All available reference data types
export type ReferenceDataType =
  | "categories"
  | "brands"
  | "locations"
  | "products"
  | "countries"
  | "currencies"
  | "suppliers"
  | "customers"
  | "employees"
  | "sales_stock";

// Response type from the API
export interface ReferenceDataResponse {
  categories?: CategoryRef[];
  brands?: BrandRef[];
  locations?: LocationRef[];
  products?: ProductRef[];
  countries?: CountryRef[];
  currencies?: CurrencyRef[];
  suppliers?: SupplierRef[];
  customers?: CustomerRef[];
  employees?: EmployeeRef[];
  sales_stock?: SalesStockRef[];
}

// Options for the hook
export interface UseReferenceDataOptions {
  /** Maximum number of products to fetch (default: 500) */
  productsLimit?: number;
  /** Whether the query should be enabled (default: true) */
  enabled?: boolean;
  /** Additional React Query options */
  queryOptions?: Omit<UseQueryOptions<ReferenceDataResponse, Error>, 'queryKey' | 'queryFn'>;
}

/**
 * Fetch reference data from the optimized aggregated endpoint
 */
async function fetchReferenceData(
  include: ReferenceDataType[],
  productsLimit: number = 500
): Promise<ReferenceDataResponse> {
  const response = await apiClient.get<ReferenceDataResponse>("/common/reference-data", {
    params: {
      include: include.join(","),
      products_limit: productsLimit,
    },
  });
  return response.data;
}

/**
 * Hook for fetching multiple reference datasets in a single optimized API call.
 * 
 * @param include - Array of reference data types to include
 * @param options - Additional options like productsLimit and React Query options
 * @returns Query result with aggregated reference data
 */
export function useReferenceData(
  include: ReferenceDataType[],
  options: UseReferenceDataOptions = {}
) {
  const { productsLimit = 500, enabled = true, queryOptions = {} } = options;

  // Sort include array to ensure consistent query keys
  const sortedInclude = [...include].sort();

  const query = useQuery<ReferenceDataResponse, Error>({
    queryKey: ["referenceData", sortedInclude.join(","), productsLimit],
    queryFn: () => fetchReferenceData(sortedInclude, productsLimit),
    // Reference data can change (customers, products, etc.), use shorter stale time
    staleTime: 30 * 1000, // 30 seconds - refetch if data is older than 30 seconds
    gcTime: 30 * 60 * 1000, // 30 minutes (formerly cacheTime)
    refetchOnWindowFocus: true, // Refetch when window regains focus
    enabled,
    ...queryOptions,
  });

  return query;
}

/**
 * Predefined reference data combinations for common use cases
 */
export const REFERENCE_DATA_PRESETS = {
  /** For sales pages: customers, products, employees */
  SALES: ["customers", "products", "employees"] as ReferenceDataType[],
  /** For quotations: customers, products, employees */
  QUOTATIONS: ["customers", "products", "employees"] as ReferenceDataType[],
  /** For purchasing pages: suppliers, products */
  PURCHASING: ["suppliers", "products"] as ReferenceDataType[],
  /** For inventory pages: categories, brands, products */
  INVENTORY: ["categories", "brands", "products"] as ReferenceDataType[],
  /** For warehouse pages: locations, products */
  WAREHOUSE: ["locations", "products"] as ReferenceDataType[],
  /** For dashboard: categories, brands, locations, products */
  DASHBOARD: ["categories", "brands", "locations", "products"] as ReferenceDataType[],
} as const;

export default useReferenceData;
