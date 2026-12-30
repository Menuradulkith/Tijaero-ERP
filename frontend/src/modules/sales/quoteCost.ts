/**
 * Profit on a quotation line: what is left after the product's cost, as a % of that cost.
 * Cost 1,000 + 25% = price 1,250. The line discount and a tax included in the price are not profit.
 */

export interface PricedLine {
  quantity: number;
  price: number;
  discountPercent: number;
  /** Tax % already inside the price; 0 when tax is added on top or there is none. */
  includedTaxRate: number;
}

const round2 = (n: number) => Math.round((n + Number.EPSILON) * 100) / 100;

/** What one unit brings in after its discount and included tax. */
const netPrice = (line: PricedLine) =>
  (line.price * (1 - line.discountPercent / 100)) / (1 + line.includedTaxRate / 100);

/** null = no cost is known. */
export const profitPercent = (cost: number | null | undefined, line: PricedLine): number | null =>
  cost ? ((netPrice(line) - cost) / cost) * 100 : null;

/** The unit price that gives this profit %; null when no price can (a 100% discount). */
export function priceForProfit(cost: number, percent: number, line: PricedLine): number | null {
  const kept = 1 - line.discountPercent / 100;
  if (kept <= 0) return null;
  return round2((cost * (1 + percent / 100) * (1 + line.includedTaxRate / 100)) / kept);
}

/** Cost and profit of all lines that have a cost; `missing` counts the ones that do not. */
export function totalProfit(lines: (PricedLine & { cost: number | null | undefined })[]) {
  let cost = 0;
  let profit = 0;
  let missing = 0;
  for (const line of lines) {
    if (!line.cost) {
      missing += 1;
      continue;
    }
    cost += line.quantity * line.cost;
    profit += line.quantity * (netPrice(line) - line.cost);
  }
  return { cost, profit, percent: cost > 0 ? (profit / cost) * 100 : null, missing };
}
