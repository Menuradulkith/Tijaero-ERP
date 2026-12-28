import { useRef } from "react";
import { type QueryKey, useQueryClient } from "@tanstack/react-query";
import type { useConfirmDialog } from "@/components/tijaero";

interface VersionedDoc {
  version?: string | null;
}

/**
 * Keeps a product document's save (Design Brief, Design Detail, BOM Structure) on the document it
 * was made from.
 *
 * - `baseVersion` is the version the edit started from, so a document reloaded in the background
 *   cannot make an old form look up to date.
 * - `isCurrent` tells a late response whether its product is still the one on screen.
 * - `onConflict` is for a refused save (409): the typed values stay until the user chooses.
 */
export function useDocSaveGuard<T extends VersionedDoc>(
  productId: number | null,
  noun: string,
  confirm: ReturnType<typeof useConfirmDialog>["confirm"],
) {
  const queryClient = useQueryClient();
  const baseVersion = useRef<string | null>(null);
  const currentId = useRef(productId);
  currentId.current = productId;
  const isCurrent = (id: number) => currentId.current === id;

  const onConflict = async (
    id: number,
    queryKey: QueryKey,
    fetchDoc: (id: number) => Promise<T | null>,
    closeEditor: () => void,
  ) => {
    let fresh: T | null;
    try {
      fresh = await queryClient.fetchQuery({ queryKey, queryFn: () => fetchDoc(id), staleTime: 0 });
    } catch {
      return; // The form keeps its values; the next save meets the same conflict again.
    }
    if (!isCurrent(id)) return;
    const reload = await confirm({
      title: `${noun} changed by someone else`,
      message:
        "It was changed while you were editing, so your changes were not saved. " +
        "Load the latest version now? (Choose Keep Editing to note your changes first.)",
      details: "If you keep editing, your next save replaces the other user's changes, unless it is locked by then.",
      confirmText: "Load latest",
      cancelText: "Keep Editing",
      confirmColor: "warning",
      type: "warning",
    });
    if (!isCurrent(id)) return;
    if (reload) closeEditor();
    else baseVersion.current = fresh?.version ?? null;
  };

  return { baseVersion, isCurrent, onConflict };
}
