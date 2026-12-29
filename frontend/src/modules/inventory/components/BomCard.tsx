/**
 * One BOM as a card: its name and quantity, the items it uses, and where and how it is made. The same card
 * is used to build and to view. Times and instructions stay folded until they are needed.
 */
import { useState } from "react";
import {
  Autocomplete,
  Box,
  Button,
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
import DeleteOutlineIcon from "@mui/icons-material/DeleteOutline";
import ExpandLessIcon from "@mui/icons-material/ExpandLess";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import PlaylistAddIcon from "@mui/icons-material/PlaylistAdd";
import { fmtLKR } from "@/components/tijaero";
import type { BomWorkCenter } from "../types";
import { SubAssembly } from "./BomParts";
import type { CostLine } from "./bomCost";
import {
  centerDefaults,
  centerError,
  type DraftBom,
  type DraftMaterial,
  minutesError,
  nameError,
  qtyError,
  scrapError,
  workersError,
} from "./bomDraft";
import { fmtQty } from "./bomTree";
import { MAX_TEXT } from "./designDocUtils";

export interface PickItem {
  id: number;
  code: string;
  name: string;
  /** Design Detail quantity for one product. */
  quantity: number;
  unit: string;
}

/** Picking an item adds it at once; the box empties, ready for the next one. */
function ItemPicker({
  items,
  onPick,
  disabled,
  label,
}: {
  items: PickItem[];
  onPick: (id: number) => void;
  disabled: boolean;
  label: string;
}) {
  const [text, setText] = useState("");
  return (
    <Autocomplete
      size="small"
      sx={{ flex: "1 1 240px" }}
      options={items}
      value={null}
      inputValue={text}
      onInputChange={(_, v, reason) => setText(reason === "input" ? v : "")}
      onChange={(_, o) => o && onPick(o.id)}
      disabled={disabled}
      openOnFocus
      getOptionLabel={(o) => `${o.code} — ${o.name}`}
      getOptionKey={(o) => o.id}
      noOptionsText="No other Design Detail item matches"
      renderOption={({ key, ...props }, o) => (
        <Box component="li" key={key} {...props}>
          <Box sx={{ flex: 1 }}>
            {o.code} — {o.name}
          </Box>
          <Typography variant="caption" color="text.secondary" sx={{ ml: 1, whiteSpace: "nowrap" }}>
            {fmtQty(o.quantity)} {o.unit} / product
          </Typography>
        </Box>
      )}
      renderInput={(params) => (
        <TextField
          {...params}
          placeholder="Add an item..."
          inputProps={{ ...params.inputProps, "aria-label": label }}
          InputProps={{
            ...params.InputProps,
            startAdornment: <AddIcon color="primary" fontSize="small" sx={{ ml: 0.5 }} />,
          }}
        />
      )}
    />
  );
}

const centerLabel = (w: BomWorkCenter) =>
  `${w.code} — ${w.name}${w.is_outside ? " (outside)" : ""}${w.active ? "" : " (inactive)"}`;

const cellSx = { verticalAlign: "top", py: 1, px: 1 } as const;

export function BomCard({
  bom,
  name,
  parentName,
  perProduct,
  editing,
  busy,
  showErrors,
  isNew,
  costOf,
  itemError,
  pickItems,
  addBlocked,
  centers,
  onChange,
  onChangeItem,
  onRemoveItem,
  onPickItem,
  onAddAll,
  onRemove,
  onAddBom,
  addBomDisabled,
}: {
  bom: DraftBom;
  /** Its name without the product name in front. */
  name: string;
  /** null for the root BOM. */
  parentName: string | null;
  /** How many of this BOM one product needs. */
  perProduct: number;
  editing: boolean;
  busy: boolean;
  showErrors: boolean;
  /** Just added: its name gets the focus. */
  isNew: boolean;
  /** Left out for users who may not see cost prices. */
  costOf?: (m: DraftMaterial) => CostLine;
  itemError: (m: DraftMaterial) => string | null;
  /** Design Detail items not in any BOM yet. */
  pickItems: PickItem[];
  /** Why no item can be added at all, if so. */
  addBlocked: boolean;
  centers: BomWorkCenter[];
  onChange: (patch: Partial<DraftBom>) => void;
  onChangeItem: (key: string, patch: Partial<DraftMaterial>) => void;
  onRemoveItem: (key: string) => void;
  onPickItem: (id: number) => void;
  onAddAll: () => void;
  onRemove: () => void;
  onAddBom: () => void;
  addBomDisabled: boolean;
}) {
  const [moreOpen, setMoreOpen] = useState(false);
  /** Items whose empty note box was opened. */
  const [noteOpen, setNoteOpen] = useState<Set<string>>(new Set());
  const openNote = (key: string) => setNoteOpen((prev) => new Set(prev).add(key));
  const root = parentName === null;
  const nErr = showErrors ? nameError(bom.name) : null;
  const cErr = showErrors ? centerError(bom.work_center_id) : null;
  const qErr = showErrors ? qtyError(bom.quantity) : null;
  const center = centers.find((w) => w.id === bom.work_center_id) ?? bom.work_center;
  const outside = !!center?.is_outside;

  const num = (
    label: string,
    key: "minutes" | "setup" | "move" | "workers" | "outside_cost",
    unit: string | null,
    helper: string,
  ) => {
    const error = key === "workers" ? workersError(bom.workers) : minutesError(bom[key]);
    return (
      <TextField
        label={label}
        size="small"
        type="number"
        value={bom[key]}
        onChange={(e) => onChange({ [key]: e.target.value } as Partial<DraftBom>)}
        inputProps={{ min: key === "workers" ? 1 : 0, step: key === "workers" ? 1 : "any" }}
        InputProps={unit ? { endAdornment: <InputAdornment position="end">{unit}</InputAdornment> } : undefined}
        error={!!error}
        helperText={error || helper}
      />
    );
  };

  const itemRow = (m: DraftMaterial) => {
    const cost = costOf?.(m);
    const error = itemError(m);
    const total = Number(m.quantity) * perProduct;
    const qError = showErrors ? qtyError(m.quantity) : null;
    const sError = scrapError(m.scrap_pct);
    const price =
      cost &&
      (cost.unitCost == null
        ? "No supplier price"
        : `${fmtLKR(cost.unitCost)}${m.unit_of_measure ? ` / ${m.unit_of_measure}` : ""} · ${
            cost.supplier ?? (cost.fromBom ? "From its own BOM" : "Supplier not set")
          }`);
    return (
      <TableRow key={m.key} sx={{ "&&&": { bgcolor: "background.paper" } }}>
        <TableCell sx={cellSx}>
          <Typography variant="body2">{m.item_name}</Typography>
          <Typography variant="caption" color="text.secondary" sx={{ display: "block" }}>
            {[m.item_code, price].filter(Boolean).join(" · ")}
          </Typography>
          {error && (
            <Typography variant="caption" color="error" sx={{ display: "block" }}>
              {error}
            </Typography>
          )}
          {editing ? (
            m.notes || noteOpen.has(m.key) ? (
              <TextField
                size="small"
                variant="standard"
                fullWidth
                value={m.notes}
                // Stays open when the text is cleared while typing.
                onFocus={() => openNote(m.key)}
                onChange={(e) => onChangeItem(m.key, { notes: e.target.value })}
                autoFocus={!m.notes}
                placeholder="Note, e.g. colour, placement, cutting direction"
                inputProps={{ maxLength: MAX_TEXT, "aria-label": `Note of ${m.item_code}` }}
              />
            ) : (
              <Button
                size="small"
                onClick={() => openNote(m.key)}
                sx={{ textTransform: "none", p: 0, minWidth: 0 }}
                aria-label={`Add a note to ${m.item_code}`}
              >
                Add note
              </Button>
            )
          ) : (
            m.notes.trim() && (
              <Typography variant="caption" sx={{ display: "block", whiteSpace: "pre-line", overflowWrap: "anywhere" }}>
                Note: {m.notes.trim()}
              </Typography>
            )
          )}
          {m.sub_structure && <SubAssembly sub={m.sub_structure} />}
        </TableCell>
        <TableCell sx={cellSx}>
          {editing ? (
            <TextField
              size="small"
              type="number"
              fullWidth
              value={m.quantity}
              onChange={(e) => onChangeItem(m.key, { quantity: e.target.value })}
              inputProps={{ min: 0, step: "any", "aria-label": `Quantity of ${m.item_code}` }}
              InputProps={
                m.unit_of_measure
                  ? { endAdornment: <InputAdornment position="end">{m.unit_of_measure}</InputAdornment> }
                  : undefined
              }
              error={!!qError}
              helperText={qError}
            />
          ) : (
            `${m.quantity} ${m.unit_of_measure}`
          )}
          {!editing && m.scrap_pct && (
            <Typography variant="caption" color="text.secondary" sx={{ display: "block" }}>
              + {m.scrap_pct}% scrap
            </Typography>
          )}
          {perProduct !== 1 && total > 0 && (
            <Typography variant="caption" color="text.secondary" sx={{ display: "block" }}>
              {fmtQty(total)} / product
            </Typography>
          )}
        </TableCell>
        {editing && (
          <TableCell sx={cellSx}>
            <TextField
              size="small"
              type="number"
              fullWidth
              value={m.scrap_pct}
              onChange={(e) => onChangeItem(m.key, { scrap_pct: e.target.value })}
              placeholder="0"
              inputProps={{ min: 0, max: 99.99, step: "any", "aria-label": `Scrap % of ${m.item_code}` }}
              error={!!sError}
              helperText={sError}
            />
          </TableCell>
        )}
        {cost && (
          <TableCell sx={{ ...cellSx, whiteSpace: "nowrap", pt: editing ? 2 : 1 }} align="right">
            {cost.cost == null ? "—" : fmtLKR(cost.cost)}
          </TableCell>
        )}
        {editing && (
          <TableCell sx={cellSx} align="right">
            <Tooltip title="Remove item">
              <span>
                <IconButton
                  size="small"
                  color="error"
                  onClick={() => onRemoveItem(m.key)}
                  disabled={busy}
                  aria-label={`Remove ${m.item_code}`}
                >
                  <DeleteOutlineIcon fontSize="small" />
                </IconButton>
              </span>
            </Tooltip>
          </TableCell>
        )}
      </TableRow>
    );
  };

  const times = [
    bom.setup && `Setup ${bom.setup} min`,
    bom.minutes && `Run ${bom.minutes} min / product`,
    bom.workers && `${bom.workers} worker${bom.workers === "1" ? "" : "s"}`,
    bom.move && `Move / wait ${bom.move} min`,
    outside && bom.outside_cost && `Outside cost ${bom.outside_cost} / product`,
  ].filter(Boolean);
  // A wrong value in here is never hidden.
  const moreShown =
    moreOpen || !!workersError(bom.workers) || [bom.setup, bom.minutes, bom.move, bom.outside_cost].some(minutesError);
  const work = [center && centerLabel(center), bom.work_area, ...times].filter(Boolean).join(" · ");
  const label = name || "this BOM";

  const header = editing ? (
    <Box sx={{ display: "flex", gap: 1.5, flexWrap: "wrap", alignItems: "flex-start" }}>
      <TextField
        label={root ? "Root BOM (finished product)" : "BOM name"}
        size="small"
        sx={{ flex: "1 1 260px" }}
        value={bom.name}
        onChange={(e) => onChange({ name: e.target.value })}
        placeholder="e.g. Packing"
        autoFocus={isNew}
        onFocus={(e) => isNew && e.target.select()}
        inputProps={{ maxLength: 150 }}
        error={!!nErr}
        helperText={nErr}
      />
      {!root && (
        <TextField
          label={`Quantity for one ${parentName}`}
          size="small"
          type="number"
          sx={{ flex: "0 1 210px" }}
          value={bom.quantity}
          onChange={(e) => onChange({ quantity: e.target.value })}
          inputProps={{ min: 0, step: "any" }}
          error={!!qErr}
          helperText={qErr}
        />
      )}
      <Tooltip title="Remove BOM">
        <span>
          <IconButton size="small" color="error" onClick={onRemove} disabled={busy} aria-label={`Remove ${label}`}>
            <DeleteOutlineIcon fontSize="small" />
          </IconButton>
        </span>
      </Tooltip>
    </Box>
  ) : (
    <>
      <Typography variant="subtitle1" fontWeight={700} sx={{ overflowWrap: "anywhere" }}>
        {name}
      </Typography>
      <Typography variant="caption" color="text.secondary" sx={{ display: "block" }}>
        {root ? "Finished product" : `${bom.quantity} for one ${parentName}`}
      </Typography>
      {work && (
        <Typography variant="body2" sx={{ mt: 0.5, overflowWrap: "anywhere" }}>
          {work}
        </Typography>
      )}
      {bom.instructions.trim() && (
        <Typography
          variant="body2"
          color="text.secondary"
          sx={{ mt: 0.5, whiteSpace: "pre-line", overflowWrap: "anywhere" }}
        >
          {bom.instructions.trim()}
        </Typography>
      )}
    </>
  );

  return (
    <Paper variant="outlined" sx={{ p: 2, minWidth: 0 }} data-bom={bom.key}>
      {header}

      {bom.materials.length > 0 && (
        <TableContainer sx={{ mt: 1.5 }}>
          <Table size="small" sx={{ tableLayout: "fixed", minWidth: editing ? 470 : 280 }}>
            <TableHead>
              <TableRow>
                <TableCell sx={cellSx}>Item</TableCell>
                <TableCell sx={{ ...cellSx, width: editing ? 130 : 100 }}>Quantity</TableCell>
                {editing && <TableCell sx={{ ...cellSx, width: 84 }}>Scrap %</TableCell>}
                {costOf && (
                  <TableCell sx={{ ...cellSx, width: 100 }} align="right">
                    <Tooltip title="For one finished product, scrap included">
                      <span>Cost</span>
                    </Tooltip>
                  </TableCell>
                )}
                {editing && <TableCell sx={{ ...cellSx, width: 48 }} />}
              </TableRow>
            </TableHead>
            <TableBody>{bom.materials.map(itemRow)}</TableBody>
          </Table>
        </TableContainer>
      )}

      {editing && (
        <>
          {!addBlocked && pickItems.length > 0 && (
            <Box sx={{ display: "flex", gap: 1, mt: 1.5, flexWrap: "wrap", alignItems: "center" }}>
              <ItemPicker items={pickItems} onPick={onPickItem} disabled={busy} label={`Add an item to ${label}`} />
              <Button
                size="small"
                startIcon={<PlaylistAddIcon />}
                onClick={onAddAll}
                disabled={busy}
                sx={{ textTransform: "none" }}
              >
                {pickItems.length === 1 ? "Add the last item" : `Add all ${pickItems.length} items`}
              </Button>
            </Box>
          )}

          <Box sx={{ display: "flex", gap: 1, mt: 2, flexWrap: "wrap", alignItems: "flex-start" }}>
            <TextField
              select
              label="Work center"
              required
              size="small"
              sx={{ flex: "1 1 240px" }}
              value={bom.work_center_id ?? ""}
              onChange={(e) => {
                const id = e.target.value === "" ? null : Number(e.target.value);
                const wc = centers.find((w) => w.id === id) ?? null;
                onChange({ work_center_id: id, work_center: wc, ...centerDefaults(bom, wc) });
              }}
              error={!!cErr}
              helperText={centers.length ? cErr : "No work centers yet. Add one in Manufacturing first."}
            >
              {!centers.length && (
                <MenuItem value="" disabled>
                  No work centers yet
                </MenuItem>
              )}
              {centers.map((w) => (
                <MenuItem key={w.id} value={w.id}>
                  {centerLabel(w)}
                </MenuItem>
              ))}
            </TextField>
            <Button
              size="small"
              onClick={() => setMoreOpen(!moreShown)}
              endIcon={moreShown ? <ExpandLessIcon /> : <ExpandMoreIcon />}
              aria-expanded={moreShown}
              sx={{ textTransform: "none" }}
            >
              Times and instructions
            </Button>
          </Box>
          {!moreShown && (times.length > 0 || bom.instructions.trim()) && (
            <Typography variant="caption" color="text.secondary" sx={{ display: "block", mt: 0.5 }} noWrap>
              {[...times, bom.instructions.trim()].filter(Boolean).join(" · ")}
            </Typography>
          )}
          {moreShown && (
            <Box sx={{ mt: 2 }}>
              <Box sx={{ display: "grid", gap: 2, gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))" }}>
                {num("Setup time", "setup", "min", "Per batch")}
                {num("Run time", "minutes", "min", "Per finished product")}
                {num("Workers", "workers", null, " ")}
                {num("Move / wait", "move", "min", "Before the next BOM")}
                {outside && num("Outside cost", "outside_cost", null, "Per finished product")}
              </Box>
              <TextField
                label="Instructions"
                size="small"
                fullWidth
                multiline
                minRows={2}
                maxRows={8}
                value={bom.instructions}
                onChange={(e) => onChange({ instructions: e.target.value })}
                placeholder="How this is done, checks, machine settings..."
                inputProps={{ maxLength: MAX_TEXT }}
                sx={{ mt: 1.5 }}
              />
            </Box>
          )}

          <Button
            size="small"
            startIcon={<AccountTreeOutlinedIcon />}
            onClick={onAddBom}
            disabled={busy || addBomDisabled}
            sx={{ textTransform: "none", mt: 1.5 }}
          >
            Add BOM under {label}
          </Button>
        </>
      )}
    </Paper>
  );
}
