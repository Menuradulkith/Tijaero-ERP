import { InputAdornment, TextField, Tooltip } from "@mui/material";
import { useState } from "react";

interface Props {
  /** Profit % of the current price; null when it cannot be worked out. */
  value: number | null;
  onChange: (percent: number) => void;
  disabled?: boolean;
  label: string;
}

/** Shows the profit % of a price, and sets the price when a % is typed. Keeps the typed text while focused,
 * because the price is rounded to cents and would change the digits under the cursor. */
export default function ProfitPercentField({ value, onChange, disabled, label }: Props) {
  const [text, setText] = useState<string | null>(null);
  const shown = value == null ? "" : String(Math.round(value * 10) / 10);

  return (
    <Tooltip title={disabled ? "" : "Added on top of the cost: cost 1,000 + 25% = price 1,250"}>
      <TextField
        type="number"
        size="small"
        sx={{ width: "100%" }}
        disabled={disabled}
        value={text ?? shown}
        error={value != null && value < 0}
        onChange={(e) => {
          setText(e.target.value);
          const percent = parseFloat(e.target.value);
          if (Number.isFinite(percent)) onChange(percent);
        }}
        onBlur={() => setText(null)}
        InputProps={{ endAdornment: <InputAdornment position="end">%</InputAdornment> }}
        inputProps={{ step: 1, "aria-label": label }}
      />
    </Tooltip>
  );
}
