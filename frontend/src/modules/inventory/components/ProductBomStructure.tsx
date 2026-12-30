/**
 * ProductBomStructure - the "BOM Structure" tab of a product: one card per BOM, top to bottom, on one
 * page. The root BOM is the finished, packed product; a BOM made for another one is indented under it.
 * Building and viewing use the same cards, so what is typed is what is seen later.
 *
 * - Any BOM can have items and more BOMs under it, so stages nest step by step. One root BOM only.
 * - Each BOM is also a routing operation: work center, setup, run time, workers, move/wait time,
 *   outside cost and instructions.
 * - Quantities are per one of the BOM above; the total per product is shown when it differs.
 * - Items come only from the confirmed Design Detail and are used once. The API enforces this too.
 * - Multi-level: an item that is another product with its own BOM Structure shows it nested.
 * - Users who may see cost prices also get each item's price (its preferred supplier's) and cost. The printed BOM is for the factory: approved BOMs only, no prices.
 * - Lifecycle (enforced by the API): Save keeps a Draft → Submit → Pending (locked) → Approved (locked for good) |
 *   Rejected (reason; editable, and saving it sends it for approval again). Approved or rejected on the BOM Approvals page only, not by whoever sent it.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { Alert, Box, Button, CircularProgress, Paper, TextField, Tooltip, Typography } from "@mui/material";
import AccountTreeOutlinedIcon from "@mui/icons-material/AccountTreeOutlined";
import AddIcon from "@mui/icons-material/Add";
import ApproveIcon from "@mui/icons-material/CheckCircleOutline";
import PrintIcon from "@mui/icons-material/Print";
import RejectIcon from "@mui/icons-material/ThumbDown";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import {
  fmtLKR,
  handleApiError,
  TSubmitForApprovalButton,
  showErrorToast,
  showSuccessToast,
  TConfirmDialog,
  TPrintPreviewDialog,
  useConfirmDialog,
} from "@/components/tijaero";
import { usePermission } from "@/auth/permissions";
import { approvalsApi } from "@/modules/common/api";
import { bomStructureApi, designBriefApi, designDetailApi } from "../api";
import type { BomStructure, BomStructureStatus } from "../types";
import { BomCard, type PickItem } from "./BomCard";
import { costLine } from "./bomCost";
import {
  bomHasError,
  comparable,
  type DraftBom,
  type DraftMaterial,
  NO_CATEGORY,
  numOrNull,
  toDraft,
  treeOf,
} from "./bomDraft";
import { DocActivityHistory, DocStatusAlerts, EmptyLines, RejectReasonDialog } from "./DesignDocParts";
import { MAX_TEXT, UNCATEGORISED } from "./designDocUtils";
import { useDocSaveGuard } from "./useDocSaveGuard";

const STATUS_CHIP: Record<BomStructureStatus, { label: string; color: "warning" | "info" | "success" | "error" }> = {
  draft: { label: "BOM: Draft", color: "warning" },
  pending: { label: "BOM: Pending Approval", color: "info" },
  confirmed: { label: "BOM: Approved", color: "success" },
  rejected: { label: "BOM: Rejected", color: "error" },
};

/** Same limit as the API. */
const MAX_BOMS = 50;

/**
 * BOM Structure state + UI for one product. The Products page wires the returned callbacks into its
 * own ActionToolbar (same Edit / Save / Cancel as the other tabs) and renders `panel` in the tab.
 */
export function useProductBomStructure(
  productId: number | null,
  canEdit: boolean,
  /** New BOMs are named after the product ("<name> - Root BOM", "<name> - BOM #1"). */
  productName?: string,
  /**
   * Given only by the BOM Approvals page: Approve / Reject show there and nowhere else. Called after an
   * approval, as the last tab completed makes the product active.
   */
  onApproved?: (productId: number) => void,
) {
  const queryClient = useQueryClient();
  const confirmDialog = useConfirmDialog();
  const canApprove = usePermission("bom_approvals", "approve") && !!onApproved;
  const showPrices = usePermission("cost_price", "view");
  const keyOf = (id: number | null) => ["product-bom-structure", id];
  const qKey = keyOf(productId);
  const guard = useDocSaveGuard<BomStructure>(productId, "BOM structure", confirmDialog.confirm);

  const [editing, setEditing] = useState(false);
  const [boms, setBoms] = useState<DraftBom[]>([]);
  const [notes, setNotes] = useState("");
  const [showErrors, setShowErrors] = useState(false);
  const [printOpen, setPrintOpen] = useState(false);
  const [rejectOpen, setRejectOpen] = useState(false);
  const [rejectReason, setRejectReason] = useState("");
  const newKey = useRef(0);
  const baseline = useRef("");
  /** The BOM just added gets the focus on its name. */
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

  const { data: options = [] } = useQuery({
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
  const { data: detail, isLoading: detailLoading } = useQuery({
    queryKey: ["product-design-detail", productId],
    queryFn: () => designDetailApi.get(productId as number),
    enabled: editing && productId != null,
  });
  const detailConfirmed = detail?.status === "confirmed";
  const detailLines = useMemo(() => (detailConfirmed ? (detail?.lines ?? []) : []), [detail, detailConfirmed]);
  const detailIds = useMemo(() => new Set(detailLines.map((l) => l.material_id)), [detailLines]);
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
      afterWrite(
        id,
        data,
        data.status === "pending"
          ? "BOM structure saved and sent for approval again"
          : "BOM structure saved as a draft. Submit it for approval when it is ready.",
      );
      if (guard.isCurrent(id)) setEditing(false);
    },
    onError: (e, id) => onWriteError(id, e, "Failed to save the BOM structure.", true),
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

  const busy = saveMut.isPending || decideMut.isPending;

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
  const startEdit = () => {
    const saved = toDraft(structure);
    const draft = saved.length ? saved : [blankBom([], null)];
    setBoms(draft);
    setNotes(structure?.notes ?? "");
    baseline.current = comparable(draft, structure?.notes ?? "");
    lastAdded.current = null;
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

  const itemProblem = (m: DraftMaterial) =>
    isRepeated(m)
      ? "This item is already added in this BOM structure. Remove one of them."
      : showErrors && notInDetail(m)
        ? "This item is not in the confirmed Design Detail. Remove it."
        : null;
  const hasProblem = (b: DraftBom) => bomHasError(b) || b.materials.some((m) => isRepeated(m) || notInDetail(m));

  const save = async () => {
    if (!rows.length) {
      showErrorToast("Add the root BOM first.");
      return;
    }
    const bad = rows.find((r) => hasProblem(r.node))?.node;
    if (bad || notes.length > MAX_TEXT) {
      setShowErrors(true);
      if (bad)
        document.querySelector(`[data-bom="${bad.key}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" });
      showErrorToast(
        boms.some(bomHasError) || !bad
          ? "Fill in the highlighted fields first."
          : allMaterials.some(isRepeated)
            ? "An item can be added only once. Remove the repeated ones."
            : "Remove the items that are not in the confirmed Design Detail.",
      );
      return;
    }
    // Saving a rejected one sends it for approval and locks it, so a forgotten item is pointed out first.
    if (
      remaining.length &&
      !(await confirmDialog.confirm({
        title: "Items Not Added",
        message: `Not in any BOM yet: ${remaining.map((l) => l.item_name).join(", ")}.`,
        details:
          status === "rejected"
            ? "Saving sends the BOM structure for approval again. It cannot be changed while it waits."
            : undefined,
        confirmText: "Save Anyway",
        type: "warning",
      }))
    )
      return;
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
  const removeMaterial = (bom: DraftBom, key: string) =>
    updateBom(bom.key, {
      materials: bom.materials.filter((m) => m.key !== key),
    });
  // Design Detail items not yet used in any BOM.
  const usedIds = new Set(allMaterials.map((m) => m.material_id));
  const unitOf = (id: number) => options.find((o) => o.id === id)?.unit_of_measure ?? "";
  const remaining = detailLines.filter((l) => !usedIds.has(l.material_id));
  // The Design Detail's Quantity (M) is per product; a BOM's quantity is per one of that BOM.
  const perBom = (quantity: number, perProduct: number) =>
    String(Math.max(Number((quantity / (perProduct || 1)).toFixed(4)), 0.0001));
  /** Adds Design Detail items with their quantity, colour and size filled in. */
  const addItems = (bom: DraftBom, lines: typeof detailLines, perProduct: number) => {
    const added: DraftMaterial[] = lines.map((l) => ({
      key: `new-m-${newKey.current++}`,
      category_id: l.category_id ?? NO_CATEGORY,
      category_name: l.category_name || UNCATEGORISED,
      material_id: l.material_id,
      item_code: l.item_code,
      item_name: l.item_name,
      unit_of_measure: unitOf(l.material_id),
      scrap_pct: "",
      quantity: perBom(l.quantity, perProduct),
      notes: [l.colour, l.size].filter(Boolean).join(", "),
    }));
    updateBom(bom.key, { materials: [...bom.materials, ...added] });
  };

  const addBlocked = detailLoading
    ? "Loading the Design Detail..."
    : !detailConfirmed
      ? "Confirm the Design Detail first. Items come from there."
      : !detailLines.length
        ? "The confirmed Design Detail has no items."
        : null;

  const bomCount = structure?.steps.length ?? 0;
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
    canApprove && isPending && structure?.approval_id ? (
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

  // Shown by the page on its first tab only.
  const submitAction =
    canEdit && !editing && status === "draft" && structure ? (
      <TSubmitForApprovalButton
        name="BOM structure"
        submit={() => bomStructureApi.submit(productId as number, structure.version ?? null)}
        onSubmitted={(saved) => {
          queryClient.setQueryData(keyOf(productId), saved);
          queryClient.invalidateQueries({ queryKey: ["product-bom-structures"] });
        }}
        disabled={busy}
      />
    ) : null;

  // New BOMs are named after the product; the tree is easier to read without repeating it.
  const productPrefix = `${(productName ?? "").trim().slice(0, 130).trim()} - `;
  const shortName = (b: DraftBom) => {
    const name = b.name.trim();
    return productPrefix !== " - " && name.startsWith(productPrefix) ? name.slice(productPrefix.length) : name;
  };
  const costLines = rows.flatMap((r) => r.node.materials.map((m) => lineCost(m, r.perProduct)));
  const missing = costLines.filter((l) => !l.complete);
  const pickItems: PickItem[] = remaining.map((l) => ({
    id: l.material_id,
    code: l.item_code,
    name: l.item_name,
    quantity: l.quantity,
    unit: unitOf(l.material_id),
  }));
  const parentName = (b: DraftBom) => {
    const parent = rows.find((r) => r.node.key === b.parentKey)?.node;
    return parent ? shortName(parent) || "the BOM above" : null;
  };

  const editor = (
    <>
      {editing && addBlocked && <Alert severity="info">{addBlocked}</Alert>}
      {editing && !addBlocked && (
        <Alert severity={remaining.length ? "warning" : "success"}>
          {remaining.length
            ? `Not in any BOM yet: ${remaining.map((l) => l.item_name).join(", ")}`
            : "All Design Detail items are added."}
        </Alert>
      )}
      {rows.map(({ node, depth, perProduct }) => (
        // Very deep BOMs stop moving right, so the card keeps its room.
        <Box
          key={node.key}
          sx={{
            ml: { xs: Math.min(depth, 5), md: Math.min(depth, 5) * 4 },
            pl: depth ? { xs: 1, md: 2 } : 0,
            borderLeft: depth ? 3 : 0,
            borderColor: "primary.light",
          }}
        >
          <BomCard
            bom={node}
            name={shortName(node)}
            parentName={parentName(node)}
            perProduct={perProduct}
            editing={editing}
            busy={busy}
            showErrors={showErrors}
            isNew={lastAdded.current === node.key}
            costOf={showPrices ? (m) => lineCost(m, perProduct) : undefined}
            itemError={(m) => (editing ? itemProblem(m) : null)}
            pickItems={pickItems}
            addBlocked={!!addBlocked}
            centers={centerOptions(node)}
            onChange={(patch) => updateBom(node.key, patch)}
            onChangeItem={(key, patch) => updateMaterial(node.key, key, patch)}
            onRemoveItem={(key) => removeMaterial(node, key)}
            onPickItem={(id) =>
              addItems(
                node,
                remaining.filter((l) => l.material_id === id),
                perProduct,
              )
            }
            onAddAll={() => addItems(node, remaining, perProduct)}
            onRemove={() => removeBom(node)}
            onAddBom={() => addBom(node.key)}
            addBomDisabled={boms.length >= MAX_BOMS}
          />
        </Box>
      ))}
      {editing && rows.length === 0 && (
        <Button variant="outlined" startIcon={<AddIcon />} onClick={() => addBom(null)} sx={{ alignSelf: "start" }}>
          Add Root BOM
        </Button>
      )}
      {showPrices && costLines.length > 0 && (
        <Box sx={{ px: 2, textAlign: "right" }}>
          <Typography fontWeight={700}>
            Item cost for one product: {fmtLKR(costLines.reduce((n, l) => n + (l.cost ?? 0), 0))}
          </Typography>
          {missing.length > 0 && (
            <Typography variant="caption" color="warning.dark">
              Not complete. No supplier price for: {missing.map((l) => l.name).join(", ")}
            </Typography>
          )}
        </Box>
      )}
    </>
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
      <DocStatusAlerts
        doc={structure}
        noun="BOM structure"
        canEdit={canEdit}
        editing={editing}
        afterSave="send it for approval again"
      />

      {rows.length === 0 && !editing ? (
        <Paper variant="outlined">
          <EmptyLines
            icon={<AccountTreeOutlinedIcon />}
            title="No BOM structure yet"
            text={
              canChange
                ? 'Click the edit icon to build it from the root BOM (the packed product) down: the items each BOM uses and the BOMs under it.'
                : "No BOMs have been added for this product."
            }
          />
        </Paper>
      ) : (
        editor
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
    submitAction,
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
