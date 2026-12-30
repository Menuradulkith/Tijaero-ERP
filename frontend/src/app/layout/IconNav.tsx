import { hasAnyModuleAccess, hasModuleAccess, hasPermission } from "@/auth/permissions";
import { TConfirmDialog, useConfirmDialog } from "@/components/tijaero";
import { useAuthStore } from "@/state/authStore";
import { useFormGuardStore } from "@/state/formGuardStore";
import HomeIcon from "@mui/icons-material/Home";
import MenuIcon from "@mui/icons-material/Menu";
import MenuOpenIcon from "@mui/icons-material/MenuOpen";
import SearchIcon from "@mui/icons-material/Search";
import {
  Box,
  ClickAwayListener,
  IconButton,
  InputAdornment,
  List,
  ListItemButton,
  ListItemText,
  Paper,
  Popper,
  TextField,
  Tooltip,
  Typography,
} from "@mui/material";
import { useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

// Page-level VIEW permission per searchable path — mirrors the route guards so
// search never lists a page the user would be denied on (or hides one they can
// open). Paths not listed fall back to the module-level check.
const PAGE_PERMISSIONS: Record<string, { resource: string; action: string }> = {
  "/sales/customers": { resource: "customers", action: "view" },
  "/sales/approvals/customer-approvals": { resource: "customer_approvals", action: "view" },
  "/sales/dashboard": { resource: "sales_dashboard", action: "view" },
  "/materials/item-catalog": { resource: "materials", action: "view" },
  "/materials/categories": { resource: "materials", action: "view" },
  "/materials/brands": { resource: "brands", action: "view" },
  "/sales/orders": { resource: "sales_orders", action: "view" },
  "/purchasing/suppliers": { resource: "suppliers", action: "view" },
  "/purchasing/orders": { resource: "purchase_orders", action: "view" },
  "/purchasing/approvals/po-approvals": { resource: "po_approvals", action: "view" },
  "/purchasing/grn": { resource: "grn", action: "view" },
  "/purchasing/returns": { resource: "purchase_returns", action: "view" },
  "/purchasing/approvals/return-approvals": { resource: "purchase_return_approvals", action: "view" },
  "/purchasing/payments": { resource: "supplier_payments", action: "view" },
  "/finance/supplier-payments/report": { resource: "supplier_payments", action: "view" },
  "/purchasing/payment-approvals": { resource: "payment_approvals", action: "view" },
  "/manufacturing/work-centers": { resource: "work_centers", action: "view" },
  "/manufacturing/orders": { resource: "production_orders", action: "view" },
  "/manufacturing/job-cards": { resource: "shop_floor", action: "view" },
  "/manufacturing/mrp": { resource: "mrp", action: "view" },
  "/manufacturing/reorder-rules": { resource: "mrp", action: "view" },
  "/product-catalogs": { resource: "products", action: "view" },
  "/product-catalogs/boms": { resource: "products", action: "view" },
  "/product-catalogs/bom-approvals": { resource: "bom_approvals", action: "view" },
  "/product-catalogs/categories": { resource: "categories", action: "view" },
  "/product-catalogs/brands": { resource: "brands", action: "view" },
  "/warehouse": { resource: "sales_stock", action: "view" },
  "/warehouse/stock": { resource: "sales_stock", action: "view" },
  "/warehouse/product-stock": { resource: "sales_stock", action: "view" },
  "/warehouse/movements": { resource: "sales_stock", action: "view" },
  "/warehouse/stock-counts": { resource: "stock_count", action: "view" },
  "/warehouse/locations": { resource: "sales_stock", action: "view" },
};

interface IconNavProps {
  width: number;
  sidebarOpen: boolean;
  onToggleSidebar: () => void;
}

// All searchable pages in the app — module field maps to MODULE_PERMISSIONS key
const allPages = [
  {
    text: "Dashboard",
    path: "/dashboard",
    keywords: ["home", "main", "overview"],
    module: "/dashboard",
  },
  {
    text: "Customers",
    path: "/sales/customers",
    keywords: ["clients", "people"],
    module: "/sales",
  },
  {
    text: "Customer Approvals",
    path: "/sales/approvals/customer-approvals",
    keywords: ["approve", "authorize", "pending", "customer"],
    module: "/sales",
  },
  {
    text: "Sales Dashboard",
    path: "/sales/dashboard",
    keywords: ["revenue", "orders"],
    module: "/sales",
  },
  {
    text: "Sales Orders",
    path: "/sales/orders",
    keywords: ["invoices", "transactions"],
    module: "/sales",
  },
  {
    text: "Item Catalog",
    path: "/materials/item-catalog",
    keywords: ["materials", "material master", "items"],
    module: "/materials",
  },
  {
    text: "Suppliers",
    path: "/purchasing/suppliers",
    keywords: ["vendors"],
    module: "/purchasing",
  },
  {
    text: "Purchase Orders",
    path: "/purchasing/orders",
    keywords: ["PO", "buy"],
    module: "/purchasing",
  },
  {
    text: "PO Approvals",
    path: "/purchasing/approvals/po-approvals",
    keywords: ["approve", "authorize", "pending", "purchase order"],
    module: "/purchasing",
  },
  {
    text: "Good Received Notes",
    path: "/purchasing/grn",
    keywords: ["GRN", "receive"],
    module: "/purchasing",
  },
  {
    text: "Purchase Returns",
    path: "/purchasing/returns",
    keywords: ["return goods"],
    module: "/purchasing",
  },
  {
    text: "Purchase Return Approvals",
    path: "/purchasing/approvals/return-approvals",
    keywords: ["approve return", "return approval"],
    module: "/purchasing",
  },
  {
    text: "Supplier Payments",
    path: "/purchasing/payments",
    keywords: [
      "cash",
      "bank",
      "cheque",
      "pay supplier",
      "credits",
      "settlements",
      "credit settlement",
    ],
    module: "/purchasing",
  },
  {
    text: "Payment Report",
    path: "/finance/supplier-payments/report",
    keywords: [
      "payment report",
      "supplier report",
      "export csv",
      "payment history",
      "consolidated",
    ],
    module: "/finance",
  },
  {
    text: "Payment Approvals",
    path: "/purchasing/payment-approvals",
    keywords: ["verify", "approve payment", "payment verification"],
    module: "/purchasing",
  },
  {
    text: "Products",
    path: "/product-catalogs",
    keywords: ["items", "stock"],
    module: "/product-catalogs",
  },
  {
    text: "BOM",
    path: "/product-catalogs/boms",
    keywords: ["bom", "bill of materials", "steps", "process", "packing"],
    module: "/product-catalogs",
  },
  {
    text: "BOM Approvals",
    path: "/product-catalogs/bom-approvals",
    keywords: ["bom", "approve", "approval", "pending"],
    module: "/product-catalogs",
  },
  {
    text: "Categories",
    path: "/product-catalogs/categories",
    keywords: ["groups"],
    module: "/product-catalogs",
  },
  {
    text: "Brands",
    path: "/product-catalogs/brands",
    keywords: ["manufacturers"],
    module: "/product-catalogs",
  },
  {
    text: "Finance",
    path: "/finance",
    keywords: ["accounting", "money"],
    module: "/finance",
  },
  {
    text: "HR",
    path: "/hr",
    keywords: ["employees", "human resources", "staff"],
    module: "/hr",
  },
  {
    text: "Warehouse",
    path: "/warehouse",
    keywords: ["warehouse", "storage", "logistics"],
    module: "/warehouse",
  },
  {
    text: "Stock",
    path: "/warehouse/stock",
    keywords: ["stocks", "stock summary", "on hand", "stock position", "lots", "serials", "inventory"],
    module: "/warehouse",
  },
  {
    text: "Product Stock",
    path: "/warehouse/product-stock",
    keywords: ["finished goods", "product on hand", "products in stock"],
    module: "/warehouse",
  },
  {
    text: "Stock Movements",
    path: "/warehouse/movements",
    keywords: ["stock ledger", "stock card", "movement history", "stock transactions"],
    module: "/warehouse",
  },
  {
    text: "Stock Counts",
    path: "/warehouse/stock-counts",
    keywords: ["stock count", "stocktake", "stock take", "physical count", "cycle count", "count adjustment"],
    module: "/warehouse",
  },
  {
    text: "Stock Locations",
    path: "/warehouse/locations",
    keywords: ["store", "warehouse location", "shelf", "bin"],
    module: "/warehouse",
  },
  {
    text: "Support",
    path: "/support",
    keywords: ["help", "tickets"],
    module: "/support",
  },
  {
    text: "Reporting",
    path: "/reporting",
    keywords: ["reports", "analytics"],
    module: "/reporting",
  },
  {
    text: "Users",
    path: "/users",
    keywords: ["accounts", "members"],
    module: "/users",
  },
  {
    text: "Roles",
    path: "/roles",
    keywords: ["permissions", "groups", "security"],
    module: "/roles",
  },
  {
    text: "Settings",
    path: "/company-settings",
    keywords: ["company config", "settings"],
    module: "/company-settings",
  },
  {
    text: "Manufacturing Dashboard",
    path: "/manufacturing",
    keywords: ["production", "mrp", "factory"],
    module: "/manufacturing",
  },
  {
    text: "Production Orders",
    path: "/manufacturing/orders",
    keywords: ["work orders", "manufacturing orders", "MO", "production"],
    module: "/manufacturing",
  },
  {
    text: "Work Centers",
    path: "/manufacturing/work-centers",
    keywords: ["machines", "workstations", "capacity"],
    module: "/manufacturing",
  },
  {
    text: "Job Cards",
    path: "/manufacturing/job-cards",
    keywords: ["shop floor", "operations", "time"],
    module: "/manufacturing",
  },
  {
    text: "Material Requirements (MRP)",
    path: "/manufacturing/mrp",
    keywords: ["MRP", "shortages", "planning", "planned orders"],
    module: "/manufacturing",
  },
  {
    text: "Reordering Rules",
    path: "/manufacturing/reorder-rules",
    keywords: ["min max", "reorder point", "safety stock", "minimum stock"],
    module: "/manufacturing",
  },
  {
    text: "My Preferences",
    path: "/settings",
    keywords: ["preferences", "configuration", "profile", "account"],
    module: "/settings",
  },
];

export default function IconNav({
  width,
  sidebarOpen,
  onToggleSidebar,
}: IconNavProps) {
  const navigate = useNavigate();
  const location = useLocation();
  const isDirty = useFormGuardStore((s) => s.isDirty);
  const executeDiscard = useFormGuardStore((s) => s.executeDiscard);
  const discardDialog = useConfirmDialog();
  const user = useAuthStore((s) => s.user);
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const searchButtonRef = useRef<HTMLButtonElement>(null);

  // Filter pages the user has access to
  const accessiblePages = useMemo(() => {
    return allPages.filter((page) => {
      // Dashboard is only visible if the user can access at least one module
      if (page.module === "/dashboard") return hasAnyModuleAccess(user);
      const pagePerm = PAGE_PERMISSIONS[page.path];
      if (pagePerm) return hasPermission(user, pagePerm.resource, pagePerm.action);
      return hasModuleAccess(user, page.module);
    });
  }, [user]);

  const guardedNavigate = async (path: string) => {
    if (location.pathname === path) return;
    if (isDirty) {
      const confirmed = await discardDialog.confirm({
        title: "Discard Changes",
        message: "You have unsaved changes. Discard them?",
        confirmText: "Discard",
        cancelText: "Keep Editing",
        type: "warning",
        confirmColor: "warning",
      });
      if (!confirmed) return;
      executeDiscard();
    }
    navigate(path);
  };

  const filteredPages = useMemo(() => {
    if (!searchQuery.trim()) return accessiblePages;
    const q = searchQuery.toLowerCase();
    return accessiblePages.filter(
      (page) =>
        page.text.toLowerCase().includes(q) ||
        page.path.toLowerCase().includes(q) ||
        page.keywords.some((k) => k.toLowerCase().includes(q)),
    );
  }, [searchQuery, accessiblePages]);

  const handleSearchSelect = (path: string) => {
    guardedNavigate(path);
    setSearchOpen(false);
    setSearchQuery("");
  };

  const handleSearchKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" && filteredPages.length > 0) {
      handleSearchSelect(filteredPages[0].path);
    } else if (e.key === "Escape") {
      setSearchOpen(false);
      setSearchQuery("");
    }
  };

  return (
    <Box
      sx={{
        position: "fixed",
        left: 0,
        top: 0,
        width,
        height: "100dvh",
        bgcolor: "primary.dark",
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        py: 1,
        zIndex: 1300,
      }}
    >
      {/* Home button */}
      <Tooltip title="Home" placement="right">
        <IconButton
          onClick={() => guardedNavigate("/dashboard")}
          sx={{
            color: "white",
            "&:hover": { bgcolor: "primary.main" },
            mb: 1,
          }}
        >
          <HomeIcon />
        </IconButton>
      </Tooltip>

      {/* Sidebar toggle */}
      <Tooltip
        title={sidebarOpen ? "Hide Sidebar" : "Show Sidebar"}
        placement="right"
      >
        <IconButton
          onClick={onToggleSidebar}
          sx={{
            color: "white",
            "&:hover": { bgcolor: "primary.main" },
            mb: 1,
          }}
        >
          {sidebarOpen ? <MenuOpenIcon /> : <MenuIcon />}
        </IconButton>
      </Tooltip>

      {/* Search button */}
      <Tooltip title="Find Page" placement="right">
        <IconButton
          ref={searchButtonRef}
          onClick={() => setSearchOpen((prev) => !prev)}
          sx={{
            color: searchOpen ? "primary.light" : "white",
            "&:hover": { bgcolor: "primary.main" },
          }}
        >
          <SearchIcon />
        </IconButton>
      </Tooltip>

      {/* Search Popper */}
      <Popper
        open={searchOpen}
        anchorEl={searchButtonRef.current}
        placement="right-start"
        sx={{ zIndex: 1400 }}
      >
        <ClickAwayListener onClickAway={() => setSearchOpen(false)}>
          <Paper
            elevation={8}
            sx={{
              width: 280,
              maxHeight: 400,
              overflow: "hidden",
              display: "flex",
              flexDirection: "column",
              ml: 1,
            }}
          >
            <Box sx={{ p: 1 }}>
              <TextField
                autoFocus
                fullWidth
                size="small"
                placeholder="Find a page..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                onKeyDown={handleSearchKeyDown}
                InputProps={{
                  startAdornment: (
                    <InputAdornment position="start">
                      <SearchIcon fontSize="small" />
                    </InputAdornment>
                  ),
                }}
              />
            </Box>
            <List dense sx={{ overflow: "auto", maxHeight: 320, py: 0 }}>
              {filteredPages.length > 0 ? (
                filteredPages.map((page) => (
                  <ListItemButton
                    key={page.path}
                    onClick={() => handleSearchSelect(page.path)}
                    sx={{ py: 0.75 }}
                  >
                    <ListItemText
                      primary={page.text}
                      secondary={page.path}
                      primaryTypographyProps={{ fontSize: "0.875rem" }}
                      secondaryTypographyProps={{ fontSize: "0.75rem" }}
                    />
                  </ListItemButton>
                ))
              ) : (
                <Box sx={{ p: 2, textAlign: "center" }}>
                  <Typography variant="body2" color="text.secondary">
                    No pages found
                  </Typography>
                </Box>
              )}
            </List>
          </Paper>
        </ClickAwayListener>
      </Popper>
      <TConfirmDialog {...discardDialog.dialogProps} />
    </Box>
  );
}
