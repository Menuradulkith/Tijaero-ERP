/** Payment Terms dropdown of a quotation, with a days field for terms outside the standard list. */
import { useState } from "react";
import { MenuItem, TextField } from "@mui/material";

import { SUPPLIER_PAYMENT_TERMS, SUPPLIER_PAYMENT_TERMS_CUSTOM } from "@/components/tijaero";

const MAX_DAYS = 3650;

interface Props {
  /** Days after invoicing; null = not set. */
  value?: number | null;
  onChange: (days: number | null) => void;
}

export default function PaymentTermField({ value, onChange }: Props) {
  const [customPicked, setCustomPicked] = useState(false);
  const custom = customPicked || (value != null && !SUPPLIER_PAYMENT_TERMS.some((t) => t.value === value));

  return (
    <>
      <TextField
        select
        label="Payment Terms"
        size="small"
        value={custom ? SUPPLIER_PAYMENT_TERMS_CUSTOM : value ?? ""}
        onChange={(e) => {
          const picked = e.target.value;
          setCustomPicked(picked === SUPPLIER_PAYMENT_TERMS_CUSTOM);
          if (picked !== SUPPLIER_PAYMENT_TERMS_CUSTOM) onChange(picked === "" ? null : Number(picked));
        }}
      >
        <MenuItem value="">
          <em>None</em>
        </MenuItem>
        {SUPPLIER_PAYMENT_TERMS.map((term) => (
          <MenuItem key={term.value} value={term.value}>
            {term.label}
          </MenuItem>
        ))}
        <MenuItem value={SUPPLIER_PAYMENT_TERMS_CUSTOM}>Custom</MenuItem>
      </TextField>
      {custom && (
        <TextField
          label="Custom Payment Terms (days)"
          size="small"
          type="number"
          value={value ?? ""}
          onChange={(e) => {
            const days = parseInt(e.target.value, 10);
            onChange(Number.isNaN(days) ? null : Math.min(Math.max(days, 0), MAX_DAYS));
          }}
          inputProps={{ min: 0, max: MAX_DAYS }}
        />
      )}
    </>
  );
}
