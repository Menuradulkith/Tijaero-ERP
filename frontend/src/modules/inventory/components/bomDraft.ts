/** The BOM Structure while it is shown or edited: draft shape, field checks and work center defaults. */
import type { BomStructure, BomSubStructure, BomWorkCenter } from "../types";
import { flattenTree } from "./bomTree";
import { type ItemLine, UNCATEGORISED } from "./designDocUtils";

export interface DraftMaterial extends ItemLine {
  unit_of_measure: string;
  quantity: string;
  scrap_pct: string;
  notes: string;
  unit_price?: number | null;
  price_supplier_name?: string | null;
  sub_structure?: BomSubStructure | null;
}

export interface DraftBom {
  key: string;
  /** The BOM this one is under; null = the root BOM. */
  parentKey: string | null;
  /** How many go into one of the BOM above. */
  quantity: string;
  name: string;
  /** Free text from before routing; kept and shown under the work center. */
  work_area: string;
  /** Run time per finished product. */
  minutes: string;
  instructions: string;
  work_center_id: number | null;
  /** The saved center (it may since have gone inactive, so it is not in the option list). */
  work_center: BomWorkCenter | null;
  setup: string;
  move: string;
  workers: string;
  outside_cost: string;
  materials: DraftMaterial[];
}

export const qtyError = (v: string) => {
  const n = Number(v);
  if (v.trim() === "" || !Number.isFinite(n)) return "Required";
  if (n <= 0) return "Must be more than 0";
  if (Math.abs(n * 10000 - Math.round(n * 10000)) > 1e-6) return "Max 4 decimals";
  return null;
};
export const scrapError = (v: string) => {
  if (!v.trim()) return null;
  const n = Number(v);
  if (!Number.isFinite(n) || n < 0 || n >= 100) return "0 to 99.99";
  return null;
};
export const minutesError = (v: string) => {
  if (!v.trim()) return null;
  const n = Number(v);
  if (!Number.isFinite(n) || n < 0) return "0 or more";
  if (Math.abs(n * 100 - Math.round(n * 100)) > 1e-6) return "Max 2 decimals";
  return null;
};
export const nameError = (v: string) => (!v.trim() ? "Name is required" : null);
export const centerError = (id: number | null) => (id == null ? "Select a work center" : null);
export const workersError = (v: string) => {
  if (!v.trim()) return null;
  const n = Number(v);
  return Number.isInteger(n) && n >= 1 && n <= 1000 ? null : "1 to 1000";
};
export const materialHasError = (m: DraftMaterial) =>
  m.material_id == null || !!qtyError(m.quantity) || !!scrapError(m.scrap_pct);
export const detailsHaveError = (b: DraftBom) =>
  [b.minutes, b.setup, b.move, b.outside_cost].some((v) => !!minutesError(v)) || !!workersError(b.workers);
export const bomHasError = (b: DraftBom) =>
  !!nameError(b.name) ||
  !!qtyError(b.quantity) ||
  !!centerError(b.work_center_id) ||
  detailsHaveError(b) ||
  b.materials.some(materialHasError);
export const numOrNull = (v: string) => (v.trim() ? Number(v) : null);
export const strOf = (v?: number | null) => (v == null ? "" : String(v));

// Item snapshots can lack a category; give them one fixed id so the Category dropdown can still show them.
export const NO_CATEGORY = 0;

export const toDraft = (s: BomStructure | null | undefined): DraftBom[] =>
  (s?.steps ?? []).map((st) => ({
    key: `saved-${st.id}`,
    parentKey: st.parent_id == null ? null : `saved-${st.parent_id}`,
    quantity: String(st.quantity),
    name: st.name,
    work_area: st.work_area ?? "",
    minutes: strOf(st.minutes_per_unit),
    instructions: st.instructions ?? "",
    work_center_id: st.work_center_id ?? null,
    work_center: st.work_center ?? null,
    setup: strOf(st.setup_minutes),
    move: strOf(st.move_minutes),
    workers: strOf(st.workers),
    outside_cost: strOf(st.outside_unit_cost),
    materials: st.materials.map((m) => ({
      key: `saved-m-${m.id}`,
      category_id: m.category_id ?? NO_CATEGORY,
      category_name: m.category_name || UNCATEGORISED,
      material_id: m.material_id,
      item_code: m.item_code,
      item_name: m.item_name,
      unit_of_measure: m.unit_of_measure ?? "",
      quantity: String(m.quantity),
      scrap_pct: m.scrap_pct ? String(m.scrap_pct) : "",
      notes: m.notes ?? "",
      unit_price: m.unit_price,
      price_supplier_name: m.price_supplier_name,
      sub_structure: m.sub_structure ?? null,
    })),
  }));

export const comparable = (boms: DraftBom[], notes: string) => JSON.stringify([boms, notes]);

/** Tree rows in display order, with depth and how many of each BOM one product needs. */
export const treeOf = (boms: DraftBom[]) =>
  flattenTree(
    boms,
    (b) => b.key,
    (b) => b.parentKey,
    (b) => Number(b.quantity) || 0,
  );

/**
 * Picking a work center fills its default setup, move / wait, workers and outside cost. A value the
 * user typed stays; one that came from the previous center is replaced.
 */
export const centerDefaults = (b: DraftBom, to: BomWorkCenter | null): Partial<DraftBom> => {
  const from = b.work_center;
  const next = (value: string, before?: number | null, after?: number | null) =>
    !value.trim() || (before != null && Number(value) === before) ? strOf(after) : value;
  return {
    setup: next(b.setup, from?.default_setup_minutes, to?.default_setup_minutes),
    move: next(b.move, from?.default_move_minutes, to?.default_move_minutes),
    workers: next(b.workers, from?.default_workers, to?.default_workers),
    outside_cost: next(b.outside_cost, from?.default_outside_unit_cost, to?.default_outside_unit_cost),
  };
};
