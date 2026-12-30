import CustomersPage from "@/modules/sales/pages/CustomersPage";
import QuotationsPage from "@/modules/sales/pages/QuotationsPage";
import SalesApprovalsPage from "@/modules/sales/pages/SalesApprovalsPage";
import SalesDashboard from "@/modules/sales/pages/SalesDashboard";
import SalesOrderApprovalsPage from "@/modules/sales/pages/SalesOrderApprovalsPage";
import SalesPage from "@/modules/sales/pages/SalesPage";
import SalesTrackPage from "@/modules/sales/pages/SalesTrackPage";
import ProtectedRoute from "@/auth/components/ProtectedRoute";
import { Navigate, Route, Routes } from "react-router-dom";

export default function SalesRoutes() {
  return (
    <Routes>
      <Route index element={<ProtectedRoute resource="sales_orders" action="view"><SalesPage /></ProtectedRoute>} />
      <Route path="orders" element={<ProtectedRoute resource="sales_orders" action="view"><SalesPage /></ProtectedRoute>} />
      <Route path="quotations" element={<ProtectedRoute resource="quotations" action="view"><QuotationsPage /></ProtectedRoute>} />
      <Route path="track" element={<ProtectedRoute resource="sales_track" action="view"><SalesTrackPage /></ProtectedRoute>} />
      <Route path="dashboard" element={<ProtectedRoute resource="sales_dashboard" action="view"><SalesDashboard /></ProtectedRoute>} />
      <Route path="customers" element={<ProtectedRoute resource="customers" action="view"><CustomersPage key="customers" /></ProtectedRoute>} />
      {/* Approvals - parent hub and sub-routes */}
      <Route path="approvals" element={<SalesApprovalsPage />} />
      <Route path="approvals/customer-approvals" element={<ProtectedRoute resource="customer_approvals" action="view"><CustomersPage key="approvals" approvals /></ProtectedRoute>} />
      <Route path="approvals/so-approvals" element={<ProtectedRoute resource="so_approvals" action="view"><SalesOrderApprovalsPage /></ProtectedRoute>} />
      {/* Legacy routes for backward compatibility */}
      <Route path="*" element={<Navigate to="." replace />} />
    </Routes>
  );
}

