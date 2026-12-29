/**
 * EmployeeSelect — pick an employee by typing a name or an ID.
 * `by="code"` works with the employee code, `by="pk"` with the row id (each HR endpoint uses one of them).
 */
import { Autocomplete, Box, TextField, Typography, type SxProps, type Theme } from "@mui/material";

import { useEmployeeOptions } from "@/modules/hr/hooks";
import type { EmployeeListItem } from "@/modules/hr/core-api";
import { isLiveEmployee } from "@/modules/hr/types";

interface CommonProps {
  label?: string;
  disabled?: boolean;
  required?: boolean;
  helperText?: string;
  sx?: SxProps<Theme>;
}
type Props = CommonProps & (
  | { by: "code"; value: string; onChange: (value: string, employee: EmployeeListItem | null) => void }
  | { by: "pk"; value: number | ""; onChange: (value: number, employee: EmployeeListItem | null) => void }
);

const labelOf = (e: EmployeeListItem) => (e.full_name ? `${e.full_name} (${e.employee_id})` : e.employee_id);

export default function EmployeeSelect(props: Props) {
  const { label = "Employee", disabled, required, helperText, sx, value } = props;
  const { data = [], isLoading, isError } = useEmployeeOptions();

  // someone who may enter the record but not open the employee list can still type the code
  if (isError && props.by === "code") {
    return (
      <TextField label={`${label} ID`} size="small" fullWidth required={required} disabled={disabled} helperText={helperText} sx={sx}
        value={props.value} onChange={(e) => props.onChange(e.target.value, null)} />
    );
  }

  const selected = data.find((e) => (props.by === "code" ? e.employee_id === value : e.id === value)) ?? null;
  const options = data.filter((e) => isLiveEmployee(e) || e === selected);
  const pick = (e: EmployeeListItem | null) => {
    if (props.by === "code") props.onChange(e?.employee_id ?? "", e);
    else props.onChange(e?.id ?? 0, e);
  };

  return (
    <Autocomplete
      size="small"
      fullWidth
      sx={sx}
      options={options}
      loading={isLoading}
      disabled={disabled}
      value={selected}
      onChange={(_, e) => pick(e)}
      getOptionLabel={labelOf}
      isOptionEqualToValue={(a, b) => a.id === b.id}
      noOptionsText="No employee found"
      renderOption={(optionProps, e) => (
        <Box component="li" {...optionProps} key={e.id}>
          <Box>
            <Typography variant="body2">{labelOf(e)}</Typography>
            <Typography variant="caption" color="text.secondary">
              {[e.designation_name, e.department_name, e.branch_code].filter(Boolean).join(" · ") || "No job details yet"}
            </Typography>
          </Box>
        </Box>
      )}
      renderInput={(params) => (
        <TextField {...params} label={label} required={required} placeholder="Type a name or ID" helperText={helperText} />
      )}
    />
  );
}
