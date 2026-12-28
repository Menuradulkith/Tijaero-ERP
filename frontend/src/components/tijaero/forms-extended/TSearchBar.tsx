/**
 * TSearchBar - The one filter/search row used by every list and report page
 *
 * Fields sit left to right with their name as the label, and the search icon
 * sits at the far right. Nothing is searched while the user types or picks:
 * each field holds a draft, and clicking the icon applies them all at once.
 *
 * TSearchField, TDatePicker, TSearchableSelect, TBranchFilter, TSupplierFilter
 * and TStatusFilter hold their draft by themselves when placed in the bar.
 * Wrap any other control in TFilterDraft.
 *
 * All changed fields call their `onChange` in the same tick, so handlers must
 * use functional state updates when they share one state object.
 *
 * @example
 * ```tsx
 * <TSearchBar canClear={!!search || !!status} onClear={clearFilters}>
 *   <TSearchField label="Search PO No" value={search} onChange={setSearch} />
 *   <TDatePicker label="Date From" value={from} onChange={(v) => setFrom(v ?? "")} />
 *   <TStatusFilter options={OPTIONS} value={status} onChange={setStatus} />
 * </TSearchBar>
 * ```
 */

import React, { ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Box, IconButton, TextField, Tooltip } from "@mui/material";
import ClearIcon from "@mui/icons-material/Clear";
import SearchIcon from "@mui/icons-material/Search";
import {
  FilterDraftContext,
  useFilterDraft,
  type FilterDraftField,
  type FilterDraftRegistry,
} from "../base/filterDraft";

export interface TSearchBarProps {
  /** Filter fields */
  children?: ReactNode;
  /** Reset the page's filters. Omit to hide the clear icon. */
  onClear?: () => void;
  /** Whether any filter is applied (the clear icon shows only then) */
  canClear?: boolean;
  /** Called after the changed fields are applied */
  onSearch?: () => void;
}

export const TSearchBar: React.FC<TSearchBarProps> = ({ children, onClear, canClear = true, onSearch }) => {
  const fields = useRef(new Set<FilterDraftField>());
  const registry = useMemo<FilterDraftRegistry>(
    () => ({
      register: (field) => {
        fields.current.add(field);
        return () => {
          fields.current.delete(field);
        };
      },
    }),
    [],
  );

  // A page may refuse or tidy a value (trim it, fall back to a default). Once the
  // search has rendered, show what was really applied.
  const [searches, setSearches] = useState(0);
  useEffect(() => {
    if (searches) [...fields.current].forEach((f) => f.reset());
  }, [searches]);

  const handleSearch = () => {
    [...fields.current].forEach((f) => f.commit());
    setSearches((n) => n + 1);
    onSearch?.();
  };

  const handleClear = () => {
    [...fields.current].forEach((f) => f.reset());
    onClear?.();
  };

  return (
    <Box
      role="search"
      sx={{ display: "flex", alignItems: "center", gap: 1, flex: 1, minWidth: 0, py: 0.75 }}
    >
      <Box
        sx={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          columnGap: 1.5,
          rowGap: 1.25,
          flex: 1,
          minWidth: 0,
          "& > *": { flex: { xs: "1 1 100%", sm: "1 1 128px" }, minWidth: 0, maxWidth: { sm: 224 } },
          // Dates need the extra room to show "28 Dec 2026" next to the calendar icon.
          "& > :has(input[type='date'])": { flexBasis: { sm: "150px" } },
          "& > .MuiFormControlLabel-root": { flex: "0 0 auto", maxWidth: "none", mr: 0 },
          "& .MuiFormControlLabel-label": { fontSize: "0.8125rem" },
          // Repeated class: wins over the pill radius some controls set themselves.
          "& .MuiOutlinedInput-root.MuiOutlinedInput-root.MuiOutlinedInput-root": { borderRadius: "8px" },
          "& .MuiInputBase-input": { fontSize: "0.8125rem" },
          "& .MuiInputLabel-root": { fontSize: "0.8125rem" },
          // Small inputs are shorter than MUI's default, so center the resting label.
          "& .MuiInputLabel-sizeSmall:not(.MuiInputLabel-shrink)": {
            transform: "translate(14px, 6px) scale(1)",
            maxWidth: "calc(100% - 44px)",
          },
        }}
      >
        <FilterDraftContext.Provider value={registry}>{children}</FilterDraftContext.Provider>
      </Box>
      <Box sx={{ display: "flex", alignItems: "center", flexShrink: 0, mr: 0.5 }}>
        {onClear && canClear && (
          <Tooltip title="Clear filters">
            <IconButton size="small" onClick={handleClear} aria-label="Clear filters">
              <ClearIcon fontSize="small" />
            </IconButton>
          </Tooltip>
        )}
        <Tooltip title="Search">
          <IconButton size="small" color="primary" onClick={handleSearch} aria-label="Search">
            <SearchIcon />
          </IconButton>
        </Tooltip>
      </Box>
    </Box>
  );
};

export interface TSearchFieldProps {
  /** Field name, e.g. "Search PO No" */
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  type?: "text" | "number";
}

/** Text filter for a TSearchBar */
export const TSearchField: React.FC<TSearchFieldProps> = ({ label, value, onChange, placeholder, type = "text" }) => {
  const [draft, setDraft] = useFilterDraft(value, onChange);
  return (
    <TextField
      size="small"
      type={type}
      label={label}
      placeholder={placeholder}
      value={draft}
      onChange={(e) => setDraft(e.target.value)}
    />
  );
};

export interface TFilterDraftProps<T> {
  value: T;
  onChange: (value: T) => void;
  children: (value: T, setValue: (value: T) => void) => ReactNode;
}

const HELD: FilterDraftRegistry = { register: null };

/**
 * Holds the draft for any controlled input in a TSearchBar. Give it an object
 * value when fields depend on each other (a branch and its locations).
 */
export function TFilterDraft<T>({ value, onChange, children }: TFilterDraftProps<T>) {
  const [draft, setDraft] = useFilterDraft(value, onChange);
  return <FilterDraftContext.Provider value={HELD}>{children(draft, setDraft)}</FilterDraftContext.Provider>;
}

export default TSearchBar;
