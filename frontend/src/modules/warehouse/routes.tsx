import { Navigate, Route, Routes } from "react-router-dom";
import ProtectedRoute from "@/auth/components/ProtectedRoute";
import StockPage from "./pages/StockPage";
import StockMovementsPage from "./pages/StockMovementsPage";
import LocationsPage from "./pages/LocationsPage";
import StockCountsPage from "./pages/StockCountsPage";
import StockCountDetailPage from "./pages/StockCountDetailPage";
import SalesTrackPage from "./pages/SalesTrackPage";
import StockTransferNotesPage from "./pages/StockTransferNotesPage";
import ItemTransferNotesPage from "./pages/ItemTransferNotesPage";
import ItemTransferNoteApprovalsPage from "./pages/ItemTransferNoteApprovalsPage";
import ReceiveNotesPage from "./pages/ReceiveNotesPage";
import CompanyAssetsDashboard from "./pages/CompanyAssetsDashboard";

export default function WarehouseRoutes() {
  return (
    <Routes>
      <Route index element={<Navigate to="stock" replace />} />
      <Route path="stock" element={<ProtectedRoute resource="sales_stock" action="view"><StockPage key="items" kind="items" /></ProtectedRoute>} />
      <Route path="product-stock" element={<ProtectedRoute resource="sales_stock" action="view"><StockPage key="products" kind="products" /></ProtectedRoute>} />
      <Route path="stocks" element={<Navigate to="../stock" replace />} />
      <Route path="movements" element={<ProtectedRoute resource="sales_stock" action="view"><StockMovementsPage /></ProtectedRoute>} />
      <Route path="stock-counts" element={<ProtectedRoute resource="stock_count" action="view"><StockCountsPage /></ProtectedRoute>} />
      <Route path="stock-counts/:id" element={<ProtectedRoute resource="stock_count" action="view"><StockCountDetailPage /></ProtectedRoute>} />
      <Route path="locations" element={<ProtectedRoute resource="sales_stock" action="view"><LocationsPage /></ProtectedRoute>} />
      <Route path="company-assets" element={<ProtectedRoute resource="company_assets" action="view"><CompanyAssetsDashboard /></ProtectedRoute>} />
      <Route path="sales-track" element={<ProtectedRoute resource="warehouse_sales_track" action="view"><SalesTrackPage /></ProtectedRoute>} />
      <Route path="transfer-notes" element={<ProtectedRoute resource="item_transfer_notes" action="view"><StockTransferNotesPage /></ProtectedRoute>} />
      <Route path="item-transfer-notes" element={<ProtectedRoute resource="item_transfer_notes" action="view"><ItemTransferNotesPage /></ProtectedRoute>} />
      <Route path="approvals" element={<Navigate to="../itn-approvals" replace />} />
      <Route path="itn-approvals" element={<ProtectedRoute resource="itn_approvals" action="view"><ItemTransferNoteApprovalsPage /></ProtectedRoute>} />
      <Route path="receive-notes" element={<ProtectedRoute resource="receive_notes" action="view"><ReceiveNotesPage /></ProtectedRoute>} />
      <Route path="*" element={<Navigate to="." replace />} />
    </Routes>
  );
}
