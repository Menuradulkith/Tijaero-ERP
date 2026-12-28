/**
 * Draft values for controls inside a TSearchBar.
 *
 * Inside a bar, a control keeps what the user picks to itself and hands it to
 * the page only when the search icon is clicked. Outside a bar the hook is a
 * plain pass-through, so the same control works unchanged in forms.
 */

import { createContext, useContext, useEffect, useRef, useState } from "react";

export interface FilterDraftField {
  /** Send the draft to the page, if it differs from the applied value */
  commit: () => void;
  /** Drop the draft and show the applied value again */
  reset: () => void;
}

export interface FilterDraftRegistry {
  /** null inside a TFilterDraft, which already holds the draft for its fields */
  register: ((field: FilterDraftField) => () => void) | null;
}

export const FilterDraftContext = createContext<FilterDraftRegistry | null>(null);

export const useInSearchBar = () => useContext(FilterDraftContext) !== null;

const keyOf = (value: unknown) => JSON.stringify(value ?? null);

export function useFilterDraft<T>(
  value: T,
  onChange: (value: T) => void,
): [T, (value: T) => void] {
  const register = useContext(FilterDraftContext)?.register ?? null;
  const [draft, setDraft] = useState<T>(() => value);

  const updateDraft = (next: T) => setDraft(() => next);

  const latest = useRef({ value, draft, onChange });
  latest.current = { value, draft, onChange };

  // The applied value changed (search, clear, a link into the page): follow it.
  const appliedKey = register ? keyOf(value) : "";
  useEffect(() => {
    if (register) setDraft(() => latest.current.value);
  }, [register, appliedKey]);

  useEffect(() => {
    if (!register) return;
    return register({
      commit: () => {
        const { value: applied, draft: next, onChange: apply } = latest.current;
        if (keyOf(applied) !== keyOf(next)) apply(next);
      },
      reset: () => setDraft(() => latest.current.value),
    });
  }, [register]);

  return register ? [draft, updateDraft] : [value, onChange];
}
