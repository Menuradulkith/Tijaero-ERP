import { useCallback, useRef } from "react";
import { useSearchParams } from "react-router-dom";

/**
 * Page filters kept in the URL query (so links can land on a filtered page
 * and a reload keeps the filters). Empty values are removed from the URL.
 */
export function useUrlFilters<K extends string>(keys: readonly K[]) {
  const [searchParams, setSearchParams] = useSearchParams();

  const filters = {} as Record<K, string>;
  keys.forEach((k) => {
    filters[k] = searchParams.get(k) || "";
  });

  // A search bar applies several filters in one tick, before the URL has
  // re-rendered, so each call builds on the previous call's result.
  const latest = useRef(searchParams);
  latest.current = searchParams;

  const setFilters = useCallback(
    (patch: Partial<Record<K, string>>) => {
      const next = new URLSearchParams(latest.current);
      (Object.keys(patch) as K[]).forEach((k) => {
        const v = patch[k];
        if (v) next.set(k, v);
        else next.delete(k);
      });
      latest.current = next;
      setSearchParams(next, { replace: true });
    },
    [setSearchParams],
  );

  return { filters, setFilters, hasParam: (k: K) => searchParams.has(k) };
}

/** Number from a URL param, or undefined. */
export const numParam = (v: string) => (v && Number.isFinite(Number(v)) ? Number(v) : undefined);
