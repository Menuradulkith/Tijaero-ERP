/**
 * What a BOM's items cost, from the current price of each item's preferred supplier. An item without a
 * supplier price that has its own BOM Structure costs what its items cost.
 */
import type { BomSubStructure } from "../types";
import { flattenSteps } from "./bomTree";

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
