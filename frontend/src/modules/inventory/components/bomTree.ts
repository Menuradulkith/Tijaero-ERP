/** The BOM Structure as a tree: a root BOM (the finished product) with BOMs nested under it. */
import type { BomStep } from "../types";

export interface TreeNode<T> {
  node: T;
  depth: number;
  /** How many of this BOM go into one finished product (its quantity × all the BOMs above it). */
  perProduct: number;
}

type Key = string | number;

function walk<T>(
  nodes: T[],
  keyOf: (n: T) => Key,
  parentOf: (n: T) => Key | null | undefined,
  qtyOf: (n: T) => number,
  childrenFirst: boolean,
): TreeNode<T>[] {
  const out: TreeNode<T>[] = [];
  const visit = (parent: Key | null, depth: number, perProduct: number) => {
    for (const n of nodes) {
      if ((parentOf(n) ?? null) !== parent) continue;
      const row = { node: n, depth, perProduct: perProduct * qtyOf(n) };
      if (!childrenFirst) out.push(row);
      visit(keyOf(n), depth + 1, row.perProduct);
      if (childrenFirst) out.push(row);
    }
  };
  visit(null, 0, 1);
  return out;
}

/** Display order: each BOM followed by the BOMs under it. */
export const flattenTree = <T>(
  nodes: T[],
  keyOf: (n: T) => Key,
  parentOf: (n: T) => Key | null | undefined,
  qtyOf: (n: T) => number,
) => walk(nodes, keyOf, parentOf, qtyOf, false);

const savedTree = (steps: BomStep[], childrenFirst: boolean) =>
  walk(
    steps,
    (s) => s.id,
    (s) => s.parent_id,
    (s) => s.quantity,
    childrenFirst,
  );

export const flattenSteps = (steps: BomStep[]) => savedTree(steps, false);
/** Working order: a BOM is made after the BOMs under it, so the root BOM comes last. */
export const makingOrder = (steps: BomStep[]) => savedTree(steps, true);

export const fmtQty = (n: number) => String(Number(n.toFixed(4)));
