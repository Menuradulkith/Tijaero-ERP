/**
 * Item display / picking for manufacturing screens.
 * - ItemLink: the item's name (or a given label) linked to the Item Catalog when the
 *   row has an item; old product-only rows show plain text.
 * - ItemAutocomplete: picks an Item Catalog item ("MAT000012 — Steel Sheet"), UOM shown.
 * - MadePartAutocomplete: picks what a BOM / order makes, a product or an item.
 */
import { Autocomplete, Box, Link, TextField, Typography } from "@mui/material";
import { useMemo, type ReactNode } from "react";
import { Link as RouterLink } from "react-router-dom";
import type { Product } from "@/modules/inventory/types";
import type { MadePart } from "@/modules/manufacturing/types";
import type { Material } from "@/modules/materials/api";
import { itemCatalogUrl, itemOptionLabel, mfgItemName, type MfgItemLike } from "@/modules/manufacturing/itemDisplay";

export function ItemLink({ row, label }: { row: MfgItemLike; label?: ReactNode }) {
  const text = label ?? mfgItemName(row);
  if (!row.material_id) return <>{text}</>;
  return (
    <Link component={RouterLink} to={itemCatalogUrl(row.material_id)} underline="hover" onClick={(e) => e.stopPropagation()}>
      {text}
    </Link>
  );
}

interface ItemAutocompleteProps {
  items: Material[];
  /** Selected item id (0 / null = none). */
  value: number | null | undefined;
  onChange: (item: Material | null) => void;
  label?: string;
  placeholder?: string;
  error?: boolean;
  helperText?: ReactNode;
  required?: boolean;
  disabled?: boolean;
  size?: "small" | "medium";
  loading?: boolean;
  onBlur?: () => void;
  minWidth?: number;
  /** Table cells: no "UOM: ..." hint under the field. */
  hideUomHint?: boolean;
}

export function ItemAutocomplete({
  items,
  value,
  onChange,
  label,
  placeholder,
  error,
  helperText,
  required,
  disabled,
  size = "small",
  loading,
  onBlur,
  minWidth,
  hideUomHint,
}: ItemAutocompleteProps) {
  const selected = (value && items.find((m) => m.id === value)) || null;
  return (
    <Autocomplete
      size={size}
      options={items}
      value={selected}
      loading={loading}
      disabled={disabled}
      getOptionLabel={itemOptionLabel}
      isOptionEqualToValue={(a, b) => a.id === b.id}
      onChange={(_, m) => onChange(m)}
      onBlur={onBlur}
      sx={minWidth ? { minWidth } : undefined}
      renderOption={(props, m) => (
        <Box component="li" {...props} key={m.id}>
          <Box sx={{ display: "flex", justifyContent: "space-between", width: "100%", gap: 1 }}>
            <Typography variant="body2" noWrap>{itemOptionLabel(m)}</Typography>
            <Typography variant="caption" color="text.secondary" sx={{ flexShrink: 0 }}>{m.unit_of_measure}</Typography>
          </Box>
        </Box>
      )}
      renderInput={(params) => (
        <TextField
          {...params}
          label={label}
          placeholder={placeholder}
          required={required}
          error={error}
          helperText={helperText ?? (!hideUomHint && selected?.unit_of_measure ? `UOM: ${selected.unit_of_measure}` : undefined)}
        />
      )}
    />
  );
}

interface MadeOption {
  key: string;
  group: "Products" | "Items";
  id: number;
  label: string;
  unit_of_measure?: string | null;
}

interface MadePartAutocompleteProps {
  products: Product[];
  items: Material[];
  value: MadePart;
  /** Exactly one id is set, or both are 0 when cleared. */
  onChange: (part: { product_id: number; material_id: number }) => void;
  error?: boolean;
  helperText?: ReactNode;
  loading?: boolean;
}

export function MadePartAutocomplete({ products, items, value, onChange, error, helperText, loading }: MadePartAutocompleteProps) {
  const options = useMemo<MadeOption[]>(
    () => [
      ...products.map((p) => ({ key: `p${p.id}`, group: "Products" as const, id: p.id, label: itemOptionLabel(p), unit_of_measure: p.unit_of_measure })),
      ...items.map((m) => ({ key: `m${m.id}`, group: "Items" as const, id: m.id, label: itemOptionLabel(m), unit_of_measure: m.unit_of_measure })),
    ],
    [products, items]
  );
  const selectedKey = value.product_id ? `p${value.product_id}` : value.material_id ? `m${value.material_id}` : "";
  const selected = options.find((o) => o.key === selectedKey) || null;
  return (
    <Autocomplete
      size="small"
      options={options}
      value={selected}
      loading={loading}
      groupBy={(o) => o.group}
      getOptionLabel={(o) => o.label}
      isOptionEqualToValue={(a, b) => a.key === b.key}
      onChange={(_, o) =>
        onChange({ product_id: o?.group === "Products" ? o.id : 0, material_id: o?.group === "Items" ? o.id : 0 })
      }
      renderOption={(props, o) => (
        <Box component="li" {...props} key={o.key}>
          <Box sx={{ display: "flex", justifyContent: "space-between", width: "100%", gap: 1 }}>
            <Typography variant="body2" noWrap>{o.label}</Typography>
            <Typography variant="caption" color="text.secondary" sx={{ flexShrink: 0 }}>{o.unit_of_measure}</Typography>
          </Box>
        </Box>
      )}
      renderInput={(params) => (
        <TextField {...params} label="Product / item to make" required error={error} helperText={helperText} />
      )}
    />
  );
}
