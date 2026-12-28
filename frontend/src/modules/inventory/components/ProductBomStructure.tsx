/**
 * ProductBomStructure - the "BOM Structure" tab of a product, as a tree table: the root BOM is the
 * finished (packed) product and each BOM under it is a stage made for the BOM above it, with the
 * Design Detail items it uses. Kept on the product page, separate from Manufacturing BOMs.
 *
 * - Every BOM row can take items and more BOMs, so stages nest step by step. One root BOM only.
 * - Each BOM is also a routing operation: Manufacturing work center in the row; setup, run time,
 *   workers, move/wait time, outside cost and instructions under "Details". Items: scrap % and notes.
 * - Quantities are per one of the BOM above; the total per product is shown when it differs.
 * - Items come only from the confirmed Design Detail and are used once. The API enforces this too.
 * - Multi-level: an item that is another product with its own BOM Structure shows it nested.
 * - Users who may see cost prices also get each item's price (its preferred supplier's) and the
 *   product's pre-costing. The printed BOM is for the factory: approved BOMs only, no prices.
 * - Lifecycle (enforced by the API): Draft → Pending approval (locked) → Approved (locked for good) |
 *   Rejected (reason; editable again). Whoever sent it cannot approve it.
 */
import { Fragment, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Alert,
  Autocomplete,
  Box,
  Button,
  Chip,
  CircularProgress,
  IconButton,
  InputAdornment,
  MenuItem,
  Paper,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  Tooltip,
  Typography,
} from "@mui/material";
import AccountTreeOutlinedIcon from "@mui/icons-material/AccountTreeOutlined";
import AddIcon from "@mui/icons-material/Add";
import ApproveIcon from "@mui/icons-material/CheckCircleOutline";
import DeleteOutlineIcon from "@mui/icons-material/DeleteOutline";
import PlaylistAddIcon from "@mui/icons-material/PlaylistAdd";
import TuneIcon from "@mui/icons-material/Tune";
import PrintIcon from "@mui/icons-material/Print";
import RejectIcon from "@mui/icons-material/ThumbDown";
import SendIcon from "@mui/icons-material/Send";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import {
  fmtLKR,
  handleApiError,
  showErrorToast,
  showInfoToast,
  showSuccessToast,
  TConfirmDialog,
  TPrintPreviewDialog,
  useConfirmDialog,
} from "@/components/tijaero";
import { usePermission } from "@/auth/permissions";
import { approvalsApi } from "@/modules/common/api";
import { bomStructureApi, designBriefApi, designDetailApi } from "../api";
import type { BomStructure, BomSubStructure, BomWorkCenter, DesignBriefItemOption, BomStructureStatus } from "../types";
import { SubAssembly } from "./BomParts";
import { BomPreCosting, costLine } from "./BomPreCosting";
import { flattenTree, fmtQty } from "./bomTree";
import { DocActivityHistory, DocStatusAlerts, EmptyLines, RejectReasonDialog } from "./DesignDocParts";
import { type ItemLine, MAX_TEXT, UNCATEGORISED } from "./designDocUtils";
import { useDocSaveGuard } from "./useDocSaveGuard";

interface DraftMaterial extends ItemLine {
  unit_of_measure: string;
  quantity: string;
  scrap_pct: string;
  notes: string;
  unit_price?: number | null;
  price_supplier_name?: string | null;
  sub_structure?: BomSubStructure | null;
}

interface DraftBom {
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

const qtyError = (v: string) => {
  const n = Number(v);
  if (v.trim() === "" || !Number.isFinite(n)) return "Required";
  if (n <= 0) return "Must be more than 0";
  if (Math.abs(n * 10000 - Math.round(n * 10000)) > 1e-6) return "Max 4 decimals";
  return null;
};
const scrapError = (v: string) => {
  if (!v.trim()) return null;
  const n = Number(v);
  if (!Number.isFinite(n) || n < 0 || n >= 100) return "0 to 99.99";
  return null;
};
const minutesError = (v: string) => {
  if (!v.trim()) return null;
  const n = Number(v);
  if (!Number.isFinite(n) || n < 0) return "0 or more";
  if (Math.abs(n * 100 - Math.round(n * 100)) > 1e-6) return "Max 2 decimals";
  return null;
};
const nameError = (v: string) => (!v.trim() ? "Name is required" : null);
const workersError = (v: string) => {
  if (!v.trim()) return null;
  const n = Number(v);
  return Number.isInteger(n) && n >= 1 && n <= 1000 ? null : "1 to 1000";
};
const materialHasError = (m: DraftMaterial) =>
  m.material_id == null || !!qtyError(m.quantity) || !!scrapError(m.scrap_pct);
const detailsHaveError = (b: DraftBom) =>
  [b.minutes, b.setup, b.move, b.outside_cost].some((v) => !!minutesError(v)) || !!workersError(b.workers);
const bomHasError = (b: DraftBom) =>
  !!nameError(b.name) || !!qtyError(b.quantity) || detailsHaveError(b) || b.materials.some(materialHasError);
const numOrNull = (v: string) => (v.trim() ? Number(v) : null);
const strOf = (v?: number | null) => (v == null ? "" : String(v));

// Item snapshots can lack a category; give them one fixed id so the Category dropdown can still show them.
const NO_CATEGORY = 0;

const STATUS_CHIP: Record<BomStructureStatus, { label: string; color: "warning" | "info" | "success" | "error" }> = {
  draft: { label: "BOM: Draft", color: "warning" },
  pending: { label: "BOM: Pending Approval", color: "info" },
  confirmed: { label: "BOM: Approved", color: "success" },
  rejected: { label: "BOM: Rejected", color: "error" },
};

const toDraft = (s: BomStructure | null | undefined): DraftBom[] =>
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

const comparable = (boms: DraftBom[], notes: string) => JSON.stringify([boms, notes]);

/** Tree rows in display order, with depth and how many of each BOM one product needs. */
const treeOf = (boms: DraftBom[]) =>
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
const centerDefaults = (b: DraftBom, to: BomWorkCenter | null): Partial<DraftBom> => {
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

const INDENT = 2;
/** Same limit as the API. */
const MAX_BOMS = 50;
const cellSx = { verticalAlign: "top", py: 0.75, px: 1 } as const;

/**
 * BOM Structure state + UI for one product. The Products page wires the returned callbacks into its
 * own ActionToolbar (same Edit / Save / Cancel as the other tabs) and renders `panel` in the tab.
 */
export function useProductBomStructure(
  productId: number | null,
  canEdit: boolean,
  /** After an approval: the last tab completed makes the product active, so its record may have changed. */
  onApproved?: (productId: number) => void,
  /** New BOMs are named after the product ("<name> - Root BOM", "<name> - BOM #1"). */
  productName?: string,
) {
  const queryClient = useQueryClient();
  const confirmDialog = useConfirmDialog();
  const canApprove = usePermission("bom_approvals", "approve");
  const showPrices = usePermission("cost_price", "view");
  const keyOf = (id: number | null) => ["product-bom-structure", id];
  const qKey = keyOf(productId);
  const guard = useDocSaveGuard<BomStructure>(productId, "BOM structure", confirmDialog.confirm);

  const [editing, setEditing] = useState(false);
  const [boms, setBoms] = useState<DraftBom[]>([]);
  /** Rows with their "Details" open. */
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [notes, setNotes] = useState("");
  const [showErrors, setShowErrors] = useState(false);
  const [printOpen, setPrintOpen] = useState(false);
  const [rejectOpen, setRejectOpen] = useState(false);
  const [rejectReason, setRejectReason] = useState("");
  const newKey = useRef(0);
  const baseline = useRef("");
  /** The row just added gets the focus. */
  const lastAdded = useRef<string | null>(null);
  // One write at a time: a double click fires twice before `busy` re-renders the buttons disabled.
  const inFlight = useRef(false);
  const runOnce = (mutate: () => void) => {
    if (inFlight.current) return;
    inFlight.current = true;
    mutate();
  };
  const release = () => {
    inFlight.current = false;
  };

  useEffect(() => {
    setEditing(false);
    setShowErrors(false);
    setPrintOpen(false);
  }, [productId]);

  const {
    data: structure,
    isLoading,
    isFetching,
    isError,
    refetch,
  } = useQuery({
    queryKey: qKey,
    queryFn: () => bomStructureApi.get(productId as number),
    enabled: productId != null,
    // Always checked when a product is opened: other users save and confirm these too.
    staleTime: 0,
  });

  const { data: options = [], isLoading: optionsLoading } = useQuery({
    queryKey: ["design-brief-item-options"],
    queryFn: designBriefApi.itemOptions,
    enabled: editing,
    staleTime: 60_000,
  });

  const { data: workCenters = [] } = useQuery({
    queryKey: ["bom-work-centers"],
    queryFn: bomStructureApi.workCenters,
    enabled: editing,
    staleTime: 60_000,
  });
  // Active centers, plus the BOM's own center if it has gone inactive since.
  const centerOptions = (s: DraftBom) =>
    s.work_center && !workCenters.some((w) => w.id === s.work_center?.id)
      ? [...workCenters, s.work_center]
      : workCenters;
  const centerLabel = (w: BomWorkCenter) =>
    `${w.code} — ${w.name}${w.is_outside ? " (outside)" : ""}${w.active ? "" : " (inactive)"}`;

  const { data: detail, isLoading: detailLoading } = useQuery({
    queryKey: ["product-design-detail", productId],
    queryFn: () => designDetailApi.get(productId as number),
    enabled: editing && productId != null,
  });
  const detailConfirmed = detail?.status === "confirmed";
  const detailLines = useMemo(() => (detailConfirmed ? (detail?.lines ?? []) : []), [detail, detailConfirmed]);
  const detailIds = useMemo(() => new Set(detailLines.map((l) => l.material_id)), [detailLines]);
  // The only items a material can be: the confirmed Design Detail's (unit of measure from the catalog).
  const detailOptions = useMemo<DesignBriefItemOption[]>(
    () =>
      detailLines.map((l) => ({
        id: l.material_id,
        item_code: l.item_code,
        name: l.item_name,
        category_id: l.category_id ?? NO_CATEGORY,
        category_name: l.category_name || UNCATEGORISED,
        unit_of_measure: options.find((o) => o.id === l.material_id)?.unit_of_measure ?? undefined,
        design_required: false,
      })),
    [detailLines, options],
  );
  const notInDetail = (m: DraftMaterial) => !detailLoading && m.material_id != null && !detailIds.has(m.material_id);

  const allMaterials = useMemo(() => boms.flatMap((b) => b.materials), [boms]);
  // A material is used once in the whole structure (older drafts may still repeat one).
  const isRepeated = (m: DraftMaterial) =>
    m.material_id != null && allMaterials.some((o) => o.key !== m.key && o.material_id === m.material_id);
  const status: BomStructureStatus | null = structure?.status ?? null;
  const isApproved = status === "confirmed";
  const isPending = status === "pending";
  const rows = useMemo(() => treeOf(editing ? boms : toDraft(structure)), [editing, boms, structure]);

  // While editing, items can be ones just picked: their price comes from the item list.
  const lineCost = (m: DraftMaterial, perProduct: number) => {
    const o = editing ? options.find((x) => x.id === m.material_id) : undefined;
    return costLine(
      {
        key: m.key,
        code: m.item_code,
        name: m.item_name,
        unit: m.unit_of_measure,
        price: o ? o.unit_price : m.unit_price,
        supplier: o ? o.price_supplier_name : m.price_supplier_name,
        sub: m.sub_structure,
      },
      Number(m.quantity) * perProduct,
      Number(m.scrap_pct),
    );
  };

  // `id` is the product the write was made for: the user may have opened another one since.
  const afterWrite = (id: number, data: BomStructure, message: string) => {
    queryClient.setQueryData(keyOf(id), data);
    queryClient.invalidateQueries({ queryKey: ["product-bom-structures"] });
    showSuccessToast(message);
  };
  const onWriteError = (id: number, e: unknown, fallback: string, saving = false) => {
    showErrorToast(handleApiError(e, fallback));
    // Someone else changed it (or it got locked).
    if (!axios.isAxiosError(e) || e.response?.status !== 409) return;
    if (saving) void guard.onConflict(id, keyOf(id), bomStructureApi.get, () => setEditing(false));
    else queryClient.invalidateQueries({ queryKey: keyOf(id) });
  };

  const saveMut = useMutation({
    mutationFn: (id: number) =>
      bomStructureApi.save(id, {
        expected_version: guard.baseVersion.current,
        notes: notes.trim() || null,
        // Parents come before their children, so each parent's position is already known.
        steps: rows.map(({ node: s }) => ({
          name: s.name.trim(),
          parent_index: s.parentKey ? rows.findIndex((r) => r.node.key === s.parentKey) : null,
          quantity: s.parentKey ? Number(s.quantity) : 1,
          work_area: s.work_area.trim() || null,
          minutes_per_unit: numOrNull(s.minutes),
          instructions: s.instructions.trim() || null,
          work_center_id: s.work_center_id,
          setup_minutes: numOrNull(s.setup),
          move_minutes: numOrNull(s.move),
          workers: numOrNull(s.workers),
          outside_unit_cost: numOrNull(s.outside_cost),
          materials: s.materials.map((m) => ({
            material_id: m.material_id as number,
            quantity: Number(m.quantity),
            scrap_pct: m.scrap_pct.trim() ? Number(m.scrap_pct) : 0,
            notes: m.notes.trim() || null,
          })),
        })),
      }),
    onSuccess: (data, id) => {
      afterWrite(id, data, "BOM structure saved");
      if (guard.isCurrent(id)) setEditing(false);
    },
    onError: (e, id) => onWriteError(id, e, "Failed to save the BOM structure.", true),
    onSettled: release,
  });

  const submitMut = useMutation({
    mutationFn: (id: number) => bomStructureApi.submit(id, structure?.version ?? null),
    onSuccess: (data, id) => afterWrite(id, data, "BOM structure sent for approval"),
    onError: (e, id) => onWriteError(id, e, "Failed to send the BOM structure for approval."),
    onSettled: release,
  });

  const decideMut = useMutation({
    mutationFn: async ({ approve }: { id: number; approve: boolean }) => {
      const approvalId = structure?.approval_id as number;
      await (approve ? approvalsApi.approve(approvalId) : approvalsApi.reject(approvalId, rejectReason.trim()));
      return approve;
    },
    onSuccess: (approve, { id }) => {
      setRejectOpen(false);
      showSuccessToast(approve ? "BOM structure approved and locked" : "BOM structure rejected");
      if (approve) onApproved?.(id);
    },
    onError: (e) => showErrorToast(handleApiError(e, "Failed to record the decision.")),
    // Someone else may have decided it first: always show what the server has now.
    onSettled: (_data, _error, { id }) => {
      release();
      queryClient.invalidateQueries({ queryKey: keyOf(id) });
      queryClient.invalidateQueries({ queryKey: ["product-bom-structures"] });
    },
  });

  const busy = saveMut.isPending || submitMut.isPending || decideMut.isPending;

  const bomName = (existing: DraftBom[], root: boolean) => {
    const base = (productName ?? "").trim().slice(0, 130).trim();
    const named = (suffix: string) => (base ? `${base} - ${suffix}` : suffix);
    if (root) return named("Root BOM");
    let n = 1;
    while (existing.some((b) => b.name.trim() === named(`BOM #${n}`))) n += 1;
    return named(`BOM #${n}`);
  };
  const blankBom = (existing: DraftBom[], parentKey: string | null): DraftBom => ({
    key: `new-${newKey.current++}`,
    parentKey,
    quantity: "1",
    name: bomName(existing, parentKey === null),
    work_area: "",
    minutes: "",
    instructions: "",
    work_center_id: null,
    work_center: null,
    setup: "",
    move: "",
    workers: "",
    outside_cost: "",
    materials: [],
  });
  const blankMaterial = (): DraftMaterial => ({
    key: `new-m-${newKey.current++}`,
    category_id: null,
    category_name: "",
    material_id: null,
    item_code: "",
    item_name: "",
    unit_of_measure: "",
    quantity: "1",
    scrap_pct: "",
    notes: "",
  });

  const startEdit = () => {
    const saved = toDraft(structure);
    const draft = saved.length ? saved : [blankBom([], null)];
    setBoms(draft);
    setNotes(structure?.notes ?? "");
    baseline.current = comparable(draft, structure?.notes ?? "");
    lastAdded.current = null;
    setOpen(new Set());
    guard.baseVersion.current = structure?.version ?? null;
    setShowErrors(false);
    setEditing(true);
  };

  const isDirty = () => {
    if (!editing) return false;
    return comparable(boms, notes) !== baseline.current;
  };
  const cancelEdit = async () => {
    if (
      isDirty() &&
      !(await confirmDialog.confirm({
        title: "Discard Changes",
        message: "Discard your changes to the BOM structure?",
        confirmText: "Discard",
        type: "warning",
      }))
    )
      return;
    setEditing(false);
  };

  const save = () => {
    if (boms.some(bomHasError) || notes.length > MAX_TEXT) {
      setShowErrors(true);
      // Open the details that hold an error, so it can be seen.
      const bad = boms.flatMap((b) => [
        ...(detailsHaveError(b) ? [b.key] : []),
        ...b.materials.filter((m) => scrapError(m.scrap_pct)).map((m) => m.key),
      ]);
      setOpen((prev) => new Set([...prev, ...bad]));
      showErrorToast("Fill in the highlighted fields first.");
      return;
    }
    if (allMaterials.some(notInDetail)) {
      setShowErrors(true);
      showErrorToast("Remove the items that are not in the confirmed Design Detail.");
      return;
    }
    if (allMaterials.some(isRepeated)) {
      setShowErrors(true);
      showErrorToast("An item can be added only once. Remove the repeated ones.");
      return;
    }
    runOnce(() => saveMut.mutate(productId as number));
  };

  const updateBom = (key: string, patch: Partial<DraftBom>) =>
    setBoms((prev) => prev.map((b) => (b.key === key ? { ...b, ...patch } : b)));
  const addBom = (parentKey: string | null) => {
    const bom = blankBom(boms, parentKey);
    lastAdded.current = bom.key;
    setBoms((prev) => [...prev, bom]);
  };
  const removeBom = async (bom: DraftBom) => {
    const gone = new Set([bom.key]);
    // Parents come first in `rows`, so one pass finds everything under this BOM.
    for (const { node } of rows) if (node.parentKey && gone.has(node.parentKey)) gone.add(node.key);
    const items = boms.reduce((n, b) => n + (gone.has(b.key) ? b.materials.length : 0), 0);
    if (gone.size > 1 || items) {
      const under = [
        gone.size > 1 ? `${gone.size - 1} BOM${gone.size === 2 ? "" : "s"}` : "",
        items ? `${items} item${items === 1 ? "" : "s"}` : "",
      ].filter(Boolean);
      const ok = await confirmDialog.confirm({
        title: "Remove BOM",
        message: `Remove "${bom.name.trim() || "this BOM"}" and the ${under.join(" and ")} under it?`,
        confirmText: "Remove",
        type: "danger",
      });
      if (!ok) return;
    }
    setBoms((prev) => prev.filter((b) => !gone.has(b.key)));
  };
  const updateMaterial = (bomKey: string, key: string, patch: Partial<DraftMaterial>) =>
    setBoms((prev) =>
      prev.map((b) =>
        b.key === bomKey
          ? {
              ...b,
              materials: b.materials.map((m) => (m.key === key ? { ...m, ...patch } : m)),
            }
          : b,
      ),
    );
  const addMaterial = (bom: DraftBom) => {
    const line = blankMaterial();
    lastAdded.current = line.key;
    updateBom(bom.key, { materials: [...bom.materials, line] });
  };
  const removeMaterial = (bom: DraftBom, key: string) =>
    updateBom(bom.key, {
      materials: bom.materials.filter((m) => m.key !== key),
    });
  const toggle = (key: string) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (!next.delete(key)) next.add(key);
      return next;
    });

  // Design Detail items not yet used in any BOM.
  const usedIds = new Set(allMaterials.map((m) => m.material_id));
  const remaining = detailLines.filter((l) => !usedIds.has(l.material_id));
  // The Design Detail's Quantity (M) is per product; a BOM's quantity is per one of that BOM.
  const perBom = (quantity: number, perProduct: number) =>
    String(Math.max(Number((quantity / (perProduct || 1)).toFixed(4)), 0.0001));
  // Picking a Design Detail item starts it with that item's quantity, colour and size.
  const fromDetail = (materialId: number | null, perProduct: number) => {
    const l = detailLines.find((x) => x.material_id === materialId);
    return l
      ? {
          quantity: perBom(l.quantity, perProduct),
          notes: [l.colour, l.size].filter(Boolean).join(", "),
        }
      : {};
  };

  const importFromDesignDetail = (bom: DraftBom, perProduct: number) => {
    const added: DraftMaterial[] = remaining.map((l) => ({
      key: `new-m-${newKey.current++}`,
      category_id: l.category_id ?? NO_CATEGORY,
      category_name: l.category_name || UNCATEGORISED,
      material_id: l.material_id,
      item_code: l.item_code,
      item_name: l.item_name,
      unit_of_measure: options.find((o) => o.id === l.material_id)?.unit_of_measure ?? "",
      scrap_pct: "",
      quantity: perBom(l.quantity, perProduct),
      notes: [l.colour, l.size].filter(Boolean).join(", "),
    }));
    if (!added.length) {
      showInfoToast("All Design Detail items are already added.");
      return;
    }
    // Drop untouched blank rows, then append the design items.
    const kept = bom.materials.filter((m) => m.material_id != null);
    updateBom(bom.key, { materials: [...kept, ...added] });
    showSuccessToast(
      `${added.length} item${added.length === 1 ? "" : "s"} added from the Design Detail. Check the quantities.`,
    );
  };

  const addTip = detailLoading
    ? "Loading the Design Detail..."
    : !detailConfirmed
      ? "Confirm the Design Detail first. Items come from there."
      : !detailLines.length
        ? "The confirmed Design Detail has no items."
        : !remaining.length
          ? "All Design Detail items are already added."
          : "";

  const bomCount = structure?.steps.length ?? 0;
  const handleSubmit = async () => {
    const ok = await confirmDialog.confirm({
      title: "Send for Approval",
      message: `Send this BOM structure with ${bomCount} BOM${bomCount === 1 ? "" : "s"} for approval?`,
      details: "It cannot be changed while it waits for approval.",
      confirmText: "Send",
      confirmColor: "primary",
    });
    if (ok) runOnce(() => submitMut.mutate(productId as number));
  };
  const handleApprove = async () => {
    const ok = await confirmDialog.confirm({
      title: "Approve BOM Structure",
      message: `Approve this BOM structure with ${bomCount} BOM${bomCount === 1 ? "" : "s"}?`,
      details: "Once approved, the BOM structure is locked permanently and can never be edited or rejected.",
      confirmText: "Approve",
      confirmColor: "success",
      type: "warning",
    });
    if (ok) runOnce(() => decideMut.mutate({ id: productId as number, approve: true }));
  };

  const canChange = canEdit && !isApproved && !isPending;

  const decisionActions =
    canChange && !editing && status === "draft" ? (
      <Tooltip title={bomCount ? "Send this BOM structure for approval" : "Add the root BOM first"}>
        <span>
          <Button
            size="small"
            variant="contained"
            startIcon={<SendIcon />}
            onClick={handleSubmit}
            disabled={busy || !bomCount}
          >
            Send for Approval
          </Button>
        </span>
      </Tooltip>
    ) : canApprove && isPending && structure?.approval_id ? (
      <Box sx={{ display: "flex", gap: 0.5, alignItems: "center" }}>
        <Button
          size="small"
          variant="contained"
          color="success"
          startIcon={<ApproveIcon />}
          onClick={handleApprove}
          disabled={busy}
        >
          Approve
        </Button>
        <Button
          size="small"
          variant="outlined"
          color="error"
          startIcon={<RejectIcon />}
          onClick={() => {
            setRejectReason("");
            setRejectOpen(true);
          }}
          disabled={busy}
        >
          Reject
        </Button>
      </Box>
    ) : isApproved ? (
      <Tooltip title="Print or download the BOM as a PDF for manufacturing (no prices on it)">
        <Button size="small" variant="outlined" startIcon={<PrintIcon />} onClick={() => setPrintOpen(true)}>
          Print / PDF
        </Button>
      </Tooltip>
    ) : null;

  // Stays in view when a narrow screen scrolls the table sideways.
  const actionsSx = {
    ...cellSx,
    pt: 1,
    whiteSpace: "nowrap",
    position: "sticky",
    right: 0,
    zIndex: 1,
    bgcolor: "inherit",
  } as const;
  // Plain text lines up with the inputs next to it while editing.
  const textSx = { ...cellSx, pt: editing ? 1.75 : 0.75 };

  const action = (
    title: string,
    icon: ReactNode,
    onClick: () => void,
    label: string,
    opts: { disabled?: boolean; color?: "error" | "primary" } = {},
  ) => (
    <Tooltip title={title}>
      <span>
        <IconButton
          size="small"
          sx={{ p: 0.4 }}
          color={opts.color}
          onClick={onClick}
          disabled={busy || opts.disabled}
          aria-label={label}
        >
          {icon}
        </IconButton>
      </span>
    </Tooltip>
  );

  const columns = 5 + (showPrices ? 2 : 0) + (editing ? 1 : 0);
  const detailsRow = (depth: number, children: ReactNode) => (
    <TableRow>
      <TableCell colSpan={columns} sx={{ ...cellSx, pl: 1 + depth * INDENT, pb: 1.5 }}>
        <Box sx={{ bgcolor: "action.hover", borderRadius: 1.5, p: 1.5, pt: 2 }}>{children}</Box>
      </TableCell>
    </TableRow>
  );

  // What is filled in under "Details", in one line below the name.
  const caption = (parts: (string | false | null | undefined)[]) => {
    const text = parts.filter(Boolean).join(" · ");
    return text ? (
      <Typography
        variant="caption"
        color="text.secondary"
        sx={{
          display: "block",
          mt: 0.25,
          px: editing ? 1.75 : 0,
          whiteSpace: "pre-line",
          overflowWrap: "anywhere",
        }}
      >
        {text}
      </Typography>
    ) : null;
  };

  const qtyField = (value: string, label: string, onChange: (v: string) => void) => {
    const error = showErrors ? qtyError(value) : null;
    return (
      <TextField
        size="small"
        type="number"
        fullWidth
        value={value}
        onChange={(e) => onChange(e.target.value)}
        inputProps={{ min: 0, step: "any", "aria-label": label }}
        error={!!error}
        helperText={error}
      />
    );
  };

  const renderMaterial = (bom: DraftBom, m: DraftMaterial, depth: number, perProduct: number) => {
    const label = m.item_code || "new item";
    const isOpen = editing && open.has(m.key);
    const sErr = scrapError(m.scrap_pct);
    const used = new Set(allMaterials.filter((o) => o.key !== m.key).map((o) => o.material_id));
    const itemError = isRepeated(m)
      ? "This item is already added in this BOM structure. Remove one of them."
      : showErrors && m.material_id == null
        ? "Select an item"
        : showErrors && notInDetail(m)
          ? "This item is not in the confirmed Design Detail. Remove it."
          : null;
    const total = Number(m.quantity) * perProduct;
    const cost = showPrices ? lineCost(m, perProduct) : null;
    return (
      <Fragment key={m.key}>
        <TableRow sx={{ "&&&": { bgcolor: "background.paper" } }}>
          <TableCell sx={{ ...cellSx, pl: 1 + depth * INDENT }}>
            {editing ? (
              <Autocomplete
                size="small"
                clearIcon={null}
                options={detailOptions.filter((o) => !used.has(o.id))}
                loading={optionsLoading || detailLoading}
                value={
                  m.material_id == null
                    ? null
                    : (detailOptions.find((o) => o.id === m.material_id) ?? {
                        id: m.material_id,
                        item_code: m.item_code,
                        name: m.item_name,
                        category_id: m.category_id ?? NO_CATEGORY,
                        category_name: m.category_name,
                        design_required: false,
                      })
                }
                getOptionLabel={(o) => `${o.item_code} — ${o.name}`}
                isOptionEqualToValue={(a, b) => a.id === b.id}
                onChange={(_, o) =>
                  updateMaterial(bom.key, m.key, {
                    material_id: o?.id ?? null,
                    item_code: o?.item_code ?? "",
                    item_name: o?.name ?? "",
                    category_id: o?.category_id ?? null,
                    category_name: o?.category_name ?? "",
                    unit_of_measure: o?.unit_of_measure ?? "",
                    unit_price: undefined,
                    price_supplier_name: undefined,
                    sub_structure: null,
                    ...fromDetail(o?.id ?? null, perProduct),
                  })
                }
                renderInput={(params) => (
                  <TextField
                    {...params}
                    placeholder="Select design detail item"
                    autoFocus={lastAdded.current === m.key}
                    inputProps={{
                      ...params.inputProps,
                      "aria-label": `Item under ${bom.name}`,
                    }}
                    error={!!itemError}
                    helperText={itemError}
                  />
                )}
              />
            ) : (
              <Typography variant="body2">
                {m.item_code} — {m.item_name}
              </Typography>
            )}
            {!isOpen && caption([m.scrap_pct && `Scrap ${m.scrap_pct}%`, m.notes.trim()])}
            {m.sub_structure && <SubAssembly sub={m.sub_structure} />}
          </TableCell>
          <TableCell sx={textSx}>Item</TableCell>
          <TableCell sx={{ ...textSx, color: "text.disabled" }}>—</TableCell>
          <TableCell sx={cellSx}>
            {editing
              ? qtyField(m.quantity, `Quantity of ${label}`, (quantity) => updateMaterial(bom.key, m.key, { quantity }))
              : m.quantity}
            {perProduct !== 1 && total > 0 && (
              <Typography variant="caption" color="text.secondary" sx={{ display: "block" }}>
                {fmtQty(total)} / product
              </Typography>
            )}
          </TableCell>
          <TableCell sx={textSx}>{m.unit_of_measure || "—"}</TableCell>
          {cost && (
            <>
              <TableCell sx={textSx} align="right">
                {cost.unitCost == null ? "—" : fmtLKR(cost.unitCost)}
              </TableCell>
              <TableCell sx={textSx} align="right">
                {cost.cost == null ? "—" : fmtLKR(cost.cost)}
              </TableCell>
            </>
          )}
          {editing && (
            <TableCell sx={actionsSx} align="right">
              {action(
                "Scrap % and notes",
                <TuneIcon fontSize="small" />,
                () => toggle(m.key),
                `Details of ${label}`,
                isOpen ? { color: "primary" } : {},
              )}
              {action(
                "Remove item",
                <DeleteOutlineIcon fontSize="small" />,
                () => removeMaterial(bom, m.key),
                `Remove ${label}`,
                { color: "error" },
              )}
            </TableCell>
          )}
        </TableRow>
        {isOpen &&
          detailsRow(
            depth,
            <Box sx={{ display: "grid", gap: 2, gridTemplateColumns: "130px 1fr" }}>
              <TextField
                label="Scrap %"
                size="small"
                type="number"
                value={m.scrap_pct}
                onChange={(e) => updateMaterial(bom.key, m.key, { scrap_pct: e.target.value })}
                placeholder="0"
                inputProps={{
                  min: 0,
                  max: 99.99,
                  step: "any",
                  "aria-label": `Scrap % of ${label}`,
                }}
                error={!!sErr}
                helperText={sErr}
              />
              <TextField
                label="Notes"
                size="small"
                value={m.notes}
                onChange={(e) => updateMaterial(bom.key, m.key, { notes: e.target.value })}
                placeholder="e.g. colour, placement, cutting direction"
                inputProps={{
                  maxLength: MAX_TEXT,
                  "aria-label": `Notes of ${label}`,
                }}
              />
            </Box>,
          )}
      </Fragment>
    );
  };

  const renderBomDetails = (b: DraftBom, center: BomWorkCenter | null) => {
    const outside = !!center?.is_outside;
    const num = (
      label: string,
      key: "minutes" | "setup" | "move" | "workers" | "outside_cost",
      unit: string | null,
      helper: string,
    ) => {
      const error = key === "workers" ? workersError(b.workers) : minutesError(b[key]);
      return (
        <TextField
          label={label}
          size="small"
          type="number"
          value={b[key]}
          onChange={(e) => updateBom(b.key, { [key]: e.target.value } as Partial<DraftBom>)}
          inputProps={{
            min: key === "workers" ? 1 : 0,
            step: key === "workers" ? 1 : "any",
            "aria-label": `${label} of ${b.name}`,
          }}
          InputProps={
            unit
              ? {
                  endAdornment: <InputAdornment position="end">{unit}</InputAdornment>,
                }
              : undefined
          }
          error={!!error}
          helperText={error || helper}
        />
      );
    };
    return (
      <>
        <Box
          sx={{
            display: "grid",
            gap: 2,
            gridTemplateColumns: "repeat(auto-fit, minmax(130px, 1fr))",
          }}
        >
          {num("Setup time", "setup", "min", "Per batch")}
          {num("Run time", "minutes", "min", "Per finished product")}
          {num("Workers", "workers", null, " ")}
          {num("Move / wait", "move", "min", "Before the next BOM")}
          {outside && num("Outside cost", "outside_cost", null, "Per finished product")}
        </Box>
        {center && !outside && (
          <Typography variant="caption" color="text.secondary" sx={{ display: "block", mt: 0.5 }}>
            From {center.code}: labour {fmtLKR(center.labor_rate_per_hour)} / h · overhead{" "}
            {fmtLKR(center.overhead_rate_per_hour)} / h · capacity {center.capacity} · efficiency{" "}
            {fmtQty(center.efficiency_pct)}% · {fmtQty(center.working_hours_per_day)} h / day
          </Typography>
        )}
        <TextField
          label="Instructions"
          size="small"
          fullWidth
          multiline
          minRows={2}
          maxRows={8}
          value={b.instructions}
          onChange={(e) => updateBom(b.key, { instructions: e.target.value })}
          placeholder="How this stage is done, checks, machine settings..."
          inputProps={{
            maxLength: MAX_TEXT,
            "aria-label": `Instructions of ${b.name}`,
          }}
          sx={{ mt: 1.5 }}
        />
      </>
    );
  };

  const renderBom = (b: DraftBom, depth: number, perProduct: number) => {
    const root = b.parentKey === null;
    const isOpen = editing && open.has(b.key);
    const nErr = showErrors ? nameError(b.name) : null;
    const center = centerOptions(b).find((w) => w.id === b.work_center_id) ?? b.work_center;
    const outside = !!center?.is_outside;
    return (
      <Fragment key={b.key}>
        <TableRow sx={{ "&&&": { bgcolor: "background.default" } }}>
          <TableCell sx={{ ...cellSx, pl: 1 + depth * INDENT }}>
            {editing ? (
              <TextField
                size="small"
                fullWidth
                value={b.name}
                onChange={(e) => updateBom(b.key, { name: e.target.value })}
                placeholder="BOM name, e.g. Packing"
                autoFocus={lastAdded.current === b.key}
                inputProps={{
                  maxLength: 150,
                  "aria-label": root ? "Root BOM name" : "BOM name",
                }}
                error={!!nErr}
                helperText={nErr}
              />
            ) : (
              <Typography variant="body2" fontWeight={600}>
                {b.name}
              </Typography>
            )}
            {!isOpen &&
              caption([
                b.work_area && `Work area: ${b.work_area}`,
                b.setup && `Setup ${b.setup} min`,
                b.minutes && `Run ${b.minutes} min`,
                b.workers && `${b.workers} worker${b.workers === "1" ? "" : "s"}`,
                b.move && `Move / wait ${b.move} min`,
                outside && b.outside_cost && `Outside cost ${b.outside_cost}`,
                b.instructions.trim(),
              ])}
          </TableCell>
          <TableCell sx={{ ...textSx, whiteSpace: "nowrap", fontWeight: 600 }}>{root ? "Root BOM" : "BOM"}</TableCell>
          <TableCell sx={cellSx}>
            {editing ? (
              <TextField
                select
                size="small"
                fullWidth
                value={b.work_center_id ?? ""}
                onChange={(e) => {
                  const id = e.target.value === "" ? null : Number(e.target.value);
                  const wc = centerOptions(b).find((w) => w.id === id) ?? null;
                  updateBom(b.key, { work_center_id: id, work_center: wc, ...centerDefaults(b, wc) });
                  // Show what was filled in; the run time is the product's own, so it is typed there.
                  if (wc) setOpen((prev) => new Set(prev).add(b.key));
                }}
                SelectProps={{ displayEmpty: true }}
                inputProps={{ "aria-label": `Work center of ${b.name}` }}
              >
                <MenuItem value="">
                  <Typography component="span" variant="body2" color="text.secondary">
                    {workCenters.length ? "Select" : "None yet"}
                  </Typography>
                </MenuItem>
                {centerOptions(b).map((w) => (
                  <MenuItem key={w.id} value={w.id}>
                    {centerLabel(w)}
                  </MenuItem>
                ))}
              </TextField>
            ) : center ? (
              centerLabel(center)
            ) : (
              "—"
            )}
          </TableCell>
          <TableCell sx={root ? textSx : cellSx}>
            {root
              ? "—"
              : editing
                ? qtyField(b.quantity, `Quantity of ${b.name}`, (quantity) => updateBom(b.key, { quantity }))
                : b.quantity}
          </TableCell>
          <TableCell sx={{ ...textSx, color: "text.disabled" }}>—</TableCell>
          {showPrices && <TableCell colSpan={2} sx={cellSx} />}
          {editing && (
            <TableCell sx={actionsSx} align="right">
              {action(
                addTip || "Add all remaining Design Detail items",
                <PlaylistAddIcon fontSize="small" />,
                () => importFromDesignDetail(b, perProduct),
                `Add all Design Detail items to ${b.name}`,
                { disabled: !remaining.length },
              )}
              {action(
                addTip || "Add item",
                <AddIcon fontSize="small" />,
                () => addMaterial(b),
                `Add item to ${b.name}`,
                { disabled: !remaining.length },
              )}
              {action(
                "Add BOM under this",
                <AccountTreeOutlinedIcon fontSize="small" />,
                () => addBom(b.key),
                `Add BOM under ${b.name}`,
                { disabled: boms.length >= MAX_BOMS },
              )}
              {action(
                "Times, workers and instructions",
                <TuneIcon fontSize="small" />,
                () => toggle(b.key),
                `Details of ${b.name}`,
                isOpen ? { color: "primary" } : {},
              )}
              {action("Remove BOM", <DeleteOutlineIcon fontSize="small" />, () => removeBom(b), `Remove ${b.name}`, {
                color: "error",
              })}
            </TableCell>
          )}
        </TableRow>
        {isOpen && detailsRow(depth, renderBomDetails(b, center))}
        {b.materials.map((m) => renderMaterial(b, m, depth + 1, perProduct))}
      </Fragment>
    );
  };

  const itemCount = rows.reduce((n, r) => n + r.node.materials.length, 0);
  const minutes = rows.reduce((n, r) => n + (Number(r.node.minutes) || 0), 0);

  const table = (
    <Paper variant="outlined" sx={{ overflow: "hidden" }}>
      <Box
        sx={{
          px: 2,
          py: 1.5,
          display: "flex",
          alignItems: "center",
          gap: 1,
          flexWrap: "wrap",
        }}
      >
        <AccountTreeOutlinedIcon color="primary" fontSize="small" />
        <Typography variant="subtitle1" fontWeight={600}>
          Structure
        </Typography>
        <Chip size="small" label={`${rows.length} BOM${rows.length === 1 ? "" : "s"}`} />
        <Chip size="small" label={`${itemCount} item${itemCount === 1 ? "" : "s"}`} />
        {minutes > 0 && <Chip size="small" label={`${fmtQty(minutes)} min per product`} />}
        {editing && (
          <Tooltip title={rows.length ? "A product has only one root BOM. Add the others under it." : ""}>
            <Box component="span" sx={{ ml: "auto" }}>
              <Button
                size="small"
                variant="outlined"
                startIcon={<AddIcon />}
                onClick={() => addBom(null)}
                disabled={busy || rows.length > 0}
              >
                Add Root BOM
              </Button>
            </Box>
          </Tooltip>
        )}
      </Box>
      <TableContainer>
        <Table
          size="small"
          sx={{
            "& thead tr": { bgcolor: "action.hover" },
            tableLayout: "fixed",
            minWidth: (editing ? 690 : 560) + (showPrices ? 180 : 0),
          }}
        >
          <TableHead>
            <TableRow>
              <TableCell sx={cellSx}>Name / Item</TableCell>
              <TableCell sx={{ ...cellSx, width: 72 }}>Type</TableCell>
              <TableCell sx={{ ...cellSx, width: 124 }}>Work Center</TableCell>
              <TableCell sx={{ ...cellSx, width: 78 }}>
                <Tooltip title="For one of the BOM above it">
                  <span>Qty</span>
                </Tooltip>
              </TableCell>
              <TableCell sx={{ ...cellSx, width: 48 }}>UOM</TableCell>
              {showPrices && (
                <>
                  <TableCell sx={{ ...cellSx, width: 90 }} align="right">
                    <Tooltip title="The item's preferred supplier's price">
                      <span>Unit Price</span>
                    </Tooltip>
                  </TableCell>
                  <TableCell sx={{ ...cellSx, width: 90 }} align="right">
                    <Tooltip title="For one finished product, scrap included">
                      <span>Cost</span>
                    </Tooltip>
                  </TableCell>
                </>
              )}
              {editing && (
                <TableCell sx={{ ...actionsSx, width: 134 }} align="right">
                  Actions
                </TableCell>
              )}
            </TableRow>
          </TableHead>
          <TableBody>
            {rows.map((r) => renderBom(r.node, r.depth, r.perProduct))}
            {rows.length === 0 && (
              <TableRow>
                <TableCell colSpan={columns} sx={{ color: "text.secondary", py: 3 }} align="center">
                  Start with &quot;Add Root BOM&quot;.
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </TableContainer>
    </Paper>
  );

  const view = isLoading ? (
    <Box sx={{ display: "flex", justifyContent: "center", py: 6 }}>
      <CircularProgress size={28} />
    </Box>
  ) : isError ? (
    <Alert severity="error" action={<Button onClick={() => refetch()}>Retry</Button>}>
      Could not load the BOM structure.
    </Alert>
  ) : (
    <Box sx={{ display: "flex", flexDirection: "column", gap: 2, pt: 1 }}>
      <DocStatusAlerts doc={structure} noun="BOM structure" canEdit={canEdit} editing={editing} />

      {rows.length === 0 && !editing ? (
        <Paper variant="outlined">
          <EmptyLines
            icon={<AccountTreeOutlinedIcon />}
            title="No BOM structure yet"
            text={
              canChange
                ? 'Click "Edit" to build it from the root BOM (the packed product) down: the items each BOM uses and the BOMs under it.'
                : "No BOMs have been added for this product."
            }
          />
        </Paper>
      ) : (
        table
      )}

      {showPrices && (
        <BomPreCosting
          lines={rows.flatMap((r) =>
            r.node.materials.filter((m) => m.material_id != null).map((m) => lineCost(m, r.perProduct)),
          )}
        />
      )}

      {(editing || structure?.notes) && (
        <Paper variant="outlined" sx={{ p: 2 }}>
          <Typography variant="subtitle1" fontWeight={600} gutterBottom>
            General Notes
          </Typography>
          <TextField
            size="small"
            fullWidth
            multiline
            minRows={3}
            disabled={!editing}
            value={editing ? notes : (structure?.notes ?? "")}
            onChange={(e) => setNotes(e.target.value)}
            placeholder="Anything that applies to the whole process (quality standards, special handling...)"
            inputProps={{ maxLength: MAX_TEXT, "aria-label": "General Notes" }}
          />
        </Paper>
      )}

      {structure && !editing && (
        <DocActivityHistory doc={structure} entityType="product_bom_structure" productId={productId} />
      )}

      <RejectReasonDialog
        open={rejectOpen}
        title="Reject BOM Structure"
        reason={rejectReason}
        onReasonChange={setRejectReason}
        onClose={() => setRejectOpen(false)}
        onSubmit={() => runOnce(() => decideMut.mutate({ id: productId as number, approve: false }))}
        pending={decideMut.isPending}
        note="A reason is required. It can then be edited and sent for approval again."
        placeholder="e.g., Washing step missing, wrong fabric quantity..."
      />
      {structure && isApproved && (
        <TPrintPreviewDialog
          open={printOpen}
          onClose={() => setPrintOpen(false)}
          documentType="bom-structure"
          documentId={structure.id}
          title="Print Bill of Materials"
        />
      )}
      <TConfirmDialog {...confirmDialog.dialogProps} />
    </Box>
  );

  return {
    panel: view,
    decisionActions,
    statusChip: status ? STATUS_CHIP[status] : null,
    /** Approved = this tab is complete (a product needs all of them to be made active). */
    isConfirmed: isApproved,
    editing,
    /** Typed changes that are not saved yet. */
    isDirty: isDirty(),
    canEdit: canChange && !isLoading && !isError && !(isFetching && !structure),
    isSaving: busy,
    startEdit,
    save,
    cancelEdit,
  };
}
