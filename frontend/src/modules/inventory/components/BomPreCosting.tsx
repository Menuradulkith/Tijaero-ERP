/**
 * BomPreCosting - what one product's items cost, from the current price of each item's preferred
 * supplier. Items only: no labour, overhead or outside work. An item without a supplier price that
 * has its own BOM Structure costs what its items cost.
 */
import {
  Alert,
  Box,
  Paper,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Typography,
} from "@mui/material";
import PaymentsIcon from "@mui/icons-material/Payments";
import { fmtLKR } from "@/components/tijaero";
import type { BomSubStructure } from "../types";
import { flattenSteps, fmtQty } from "./bomTree";

const withScrap = (qty: number, scrapPct: number) => qty * (1 + (scrapPct || 0) / 100);
const money = (n: number) => Math.round((n + Number.EPSILON) * 100) / 100;

/** Cost of one of an item; null when it cannot be worked out. `complete` = no price missing under it. */
export function unitCost(
  price: number | null | undefined,
  sub?: BomSubStructure | null,
): { cost: number | null; fromBom: boolean; complete: boolean } {
  // A supplier link saved without a price holds 0.
  if (price) return { cost: price, fromBom: false, complete: true };
  let cost = 0;
  let found = false;
  let complete = true;
  for (const { node, perProduct } of flattenSteps(sub?.steps ?? []))
    for (const m of node.materials) {
      const one = unitCost(m.unit_price, m.sub_structure);
      if (one.cost != null) {
        cost += one.cost * withScrap(m.quantity, m.scrap_pct) * perProduct;
        found = true;
      }
      complete = complete && one.complete;
    }
  return { cost: found ? cost : null, fromBom: found, complete: found && complete };
}

export interface CostLine {
  key: string;
  code: string;
  name: string;
  unit: string;
  supplier: string | null;
  /** Per finished product, scrap included. */
  quantity: number;
  unitCost: number | null;
  cost: number | null;
  fromBom: boolean;
  complete: boolean;
}

export function costLine(
  item: {
    key: string;
    code: string;
    name: string;
    unit: string;
    price?: number | null;
    supplier?: string | null;
    sub?: BomSubStructure | null;
  },
  quantity: number,
  scrapPct: number,
): CostLine {
  const { price, sub, supplier, ...rest } = item;
  const one = unitCost(price, sub);
  const used = withScrap(quantity, scrapPct);
  return {
    ...rest,
    supplier: price ? (supplier ?? null) : null,
    quantity: used,
    unitCost: one.cost,
    cost: one.cost != null && Number.isFinite(used) ? money(one.cost * used) : null,
    fromBom: one.fromBom,
    complete: one.complete,
  };
}

export function BomPreCosting({ lines }: { lines: CostLine[] }) {
  if (!lines.length) return null;
  const total = money(lines.reduce((n, l) => n + (l.cost ?? 0), 0));
  const missing = lines.filter((l) => !l.complete);
  return (
    <Paper variant="outlined" sx={{ overflow: "hidden" }}>
      <Box sx={{ px: 2, py: 1.5, display: "flex", alignItems: "center", gap: 1, flexWrap: "wrap" }}>
        <PaymentsIcon color="primary" fontSize="small" />
        <Typography variant="subtitle1" fontWeight={600}>
          Pre-Costing
        </Typography>
        <Typography variant="caption" color="text.secondary">
          Items for one product, at the preferred supplier&apos;s current price
        </Typography>
      </Box>
      {missing.length > 0 && (
        <Alert severity="warning" sx={{ mx: 2, mb: 1.5 }}>
          The total is not complete. No preferred supplier price for: {missing.map((l) => l.code).join(", ")}.
        </Alert>
      )}
      <TableContainer>
        <Table size="small" sx={{ "& thead tr": { bgcolor: "action.hover" }, minWidth: 560 }}>
          <TableHead>
            <TableRow>
              <TableCell>Item</TableCell>
              <TableCell>Preferred Supplier</TableCell>
              <TableCell align="right">Qty (with scrap)</TableCell>
              <TableCell align="right">Unit Price</TableCell>
              <TableCell align="right">Cost</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {lines.map((l) => (
              <TableRow key={l.key}>
                <TableCell>
                  {l.code} — {l.name}
                </TableCell>
                <TableCell sx={{ color: l.supplier ? undefined : "text.secondary" }}>
                  {l.supplier ?? (l.fromBom ? "From its own BOM" : "Not set")}
                </TableCell>
                <TableCell align="right">
                  {Number.isFinite(l.quantity) ? fmtQty(l.quantity) : "—"} {l.unit}
                </TableCell>
                <TableCell align="right">{l.unitCost == null ? "—" : fmtLKR(l.unitCost)}</TableCell>
                <TableCell align="right">{l.cost == null ? "—" : fmtLKR(l.cost)}</TableCell>
              </TableRow>
            ))}
            <TableRow sx={{ "& td": { fontWeight: 700, borderBottom: 0 } }}>
              <TableCell colSpan={4}>Total item cost per product</TableCell>
              <TableCell align="right">{fmtLKR(total)}</TableCell>
            </TableRow>
          </TableBody>
        </Table>
      </TableContainer>
    </Paper>
  );
}
