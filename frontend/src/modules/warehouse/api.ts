import axios from "axios";
import apiClient from "@/api/client";
import {
  ItemTransferNote,
  ItemTransferNoteCreate,
  ItemTransferNoteWithItems,
  ItemTransferNoteItem,
  ItemTransferNoteItemCreate,
  ItemReceiveNote,
  BarcodeValidationRequest,
  LotValidationRequest,
  LotValidationResponse,
  BarcodeValidationResponse,
  ReceiveItemsRequest,
  ReceiveItemsResponse,
  TransferNoteStatusResponse,
} from "./types";

/**
 * True when the shared axios interceptor (api/client.ts) has already toasted this error:
 * network / timeout failures and API errors with a detail, except 401 / 403. Call sites
 * that toast their own message use it to avoid showing the same error twice.
 */
export const errorAlreadyToasted = (error: unknown): boolean => {
  if (!axios.isAxiosError(error)) return false;
  const res = error.response;
  if (!res) return true;
  if (res.status === 401) return false;
  // api/client.ts toasts a 403 on POST/PUT/PATCH/DELETE; GET 403s stay quiet.
  if (res.status === 403) return !!error.config?.method && !/^(get|head)$/i.test(error.config.method);
  const data = res.data as { detail?: unknown; message?: unknown } | undefined;
  return !!(data?.detail || data?.message) || res.status >= 500;
};

// Item Transfer Notes API
export const transferNotesApi = {
  getAll: async (params?: {
    from_location_id?: number;
    to_location_id?: number;
    date_from?: string;
    date_to?: string;
    skip?: number;
    limit?: number;
  }) => {
    const response = await apiClient.get<ItemTransferNote[]>(
      "/warehouse/transfer-notes",
      { params }
    );
    return response.data;
  },

  getById: async (id: number): Promise<ItemTransferNoteWithItems> => {
    const response = await apiClient.get<ItemTransferNote>(
      `/warehouse/transfer-notes/${id}`
    );
    // Also fetch items for this transfer note
    const itemsResponse = await apiClient.get<ItemTransferNoteItem[]>(
      `/warehouse/transfer-notes/${id}/items`
    );
    return {
      ...response.data,
      items: itemsResponse.data,
    };
  },

  create: async (data: ItemTransferNoteCreate) => {
    const response = await apiClient.post<ItemTransferNote>(
      "/warehouse/transfer-notes",
      data
    );
    return response.data;
  },

  update: async (id: number, data: Partial<ItemTransferNoteCreate>) => {
    const response = await apiClient.put<ItemTransferNote>(
      `/warehouse/transfer-notes/${id}`,
      data
    );
    return response.data;
  },

  delete: async (id: number) => {
    await apiClient.delete(`/warehouse/transfer-notes/${id}`);
  },
};

// Transfer Note Items API
export const transferNoteItemsApi = {
  getAll: async (transferNoteId: number) => {
    const response = await apiClient.get<ItemTransferNoteItem[]>(
      `/warehouse/transfer-notes/${transferNoteId}/items`
    );
    return response.data;
  },

  getById: async (id: number) => {
    const response = await apiClient.get<ItemTransferNoteItem>(
      `/warehouse/transfer-note-items/${id}`
    );
    return response.data;
  },

  create: async (data: ItemTransferNoteItemCreate) => {
    const response = await apiClient.post<ItemTransferNoteItem>(
      "/warehouse/transfer-note-items",
      data
    );
    return response.data;
  },

  update: async (id: number, data: ItemTransferNoteItemCreate) => {
    const response = await apiClient.put<ItemTransferNoteItem>(
      `/warehouse/transfer-note-items/${id}`,
      data
    );
    return response.data;
  },

  delete: async (id: number) => {
    await apiClient.delete(`/warehouse/transfer-note-items/${id}`);
  },
};

// Receive Notes API
export const receiveNotesApi = {
  getAll: async (params?: {
    approved_status?: number;
    skip?: number;
    limit?: number;
  }) => {
    const response = await apiClient.get<ItemReceiveNote[]>(
      "/warehouse/receive-notes",
      { params }
    );
    return response.data;
  },

  getById: async (id: number) => {
    const response = await apiClient.get<ItemReceiveNote>(
      `/warehouse/receive-notes/${id}`
    );
    return response.data;
  },

  getByTransferNote: async (transferNoteId: number) => {
    const response = await apiClient.get<ItemReceiveNote>(
      `/warehouse/transfer-notes/${transferNoteId}/receive-note`
    );
    return response.data;
  },

  receiveItems: async (transferNoteId: number, data: ReceiveItemsRequest) => {
    const response = await apiClient.post<ReceiveItemsResponse>(
      `/warehouse/transfer-notes/${transferNoteId}/receive-items`,
      data
    );
    return response.data;
  },
};

// Transfer Notes Workflow API
export const transferWorkflowApi = {
  validateBarcode: async (data: BarcodeValidationRequest) => {
    const response = await apiClient.post<BarcodeValidationResponse>(
      "/warehouse/transfer-notes/validate-barcode",
      data
    );
    return response.data;
  },

  validateLot: async (data: LotValidationRequest) => {
    const response = await apiClient.post<LotValidationResponse>(
      "/warehouse/transfer-notes/validate-lot",
      data
    );
    return response.data;
  },

  dispatch: async (transferNoteId: number) => {
    const response = await apiClient.post<ItemTransferNote>(
      `/warehouse/transfer-notes/${transferNoteId}/dispatch`
    );
    return response.data;
  },

  submit: async (transferNoteId: number) => {
    const response = await apiClient.post<ItemTransferNote>(`/warehouse/transfer-notes/${transferNoteId}/submit`);
    return response.data;
  },

  // Pending or approved (not dispatched) notes; units reserved at approval become available again.
  cancel: async (transferNoteId: number) => {
    const response = await apiClient.post<ItemTransferNote>(
      `/warehouse/transfer-notes/${transferNoteId}/cancel`
    );
    return response.data;
  },

  getStatus: async (transferNoteId: number) => {
    const response = await apiClient.get<TransferNoteStatusResponse>(
      `/warehouse/transfer-notes/${transferNoteId}/status`
    );
    return response.data;
  },
};
