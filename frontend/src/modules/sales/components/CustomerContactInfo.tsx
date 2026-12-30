/**
 * Customer > Basic Info > Contact Information: the customer's email and number (+ adds more numbers), and optionally
 * one general contact person at the customer. Used by the Customers page and, with `disabled`, by the peek popup.
 */
import { Box, TextField, Typography } from "@mui/material";
import AddIcon from "@mui/icons-material/Add";
import DeleteOutlineIcon from "@mui/icons-material/DeleteOutline";

import { FormSection, TIconButton, TPhoneField } from "@/components/tijaero";
import { generalContact, isRepeatedNumber } from "@/modules/customers/addresses";
import type { Customer, CustomerCreate } from "@/modules/customers/types";
import ContactPersonFields from "./ContactPersonFields";

const MAX_EXTRA_NUMBERS = 20; // same as the backend
// Small right padding, so the whole number shows next to the button on a narrow screen.
const NUMBER_SX = { flex: 1, minWidth: 0, display: "grid", "& .MuiInputBase-root": { pr: 0 }, "& .MuiInputBase-input": { pr: 0.25 } } as const;

interface Props {
  value: CustomerCreate | Customer;
  onChange?: (patch: Partial<CustomerCreate>) => void;
  disabled?: boolean;
}

export default function CustomerContactInfo({ value, onChange, disabled = false }: Props) {
  const extra = value.extra_contact_numbers ?? [];
  const setExtra = (extra_contact_numbers: string[]) => onChange?.({ extra_contact_numbers });

  return (
    <FormSection title="Contact Information" columns={3}>
      <TextField
        label="Email"
        inputProps={{ maxLength: 75 }}
        size="small"
        type="email"
        value={value.email ?? ""}
        onChange={(e) => onChange?.({ email: e.target.value })}
        disabled={disabled}
      />
      <Box sx={{ display: "flex", alignItems: "flex-start", gap: 0.5 }}>
        <Box sx={NUMBER_SX}>
          <TPhoneField
            label="Contact No"
            value={value.mobile_contact_number}
            onChange={(v) => onChange?.({ mobile_contact_number: v })}
            disabled={disabled}
            required
          />
        </Box>
        {!disabled && extra.length < MAX_EXTRA_NUMBERS && (
          <TIconButton tooltip="Add another contact number" aria-label="Add another contact number" onClick={() => setExtra([...extra, ""])}>
            <AddIcon />
          </TIconButton>
        )}
      </Box>
      {extra.map((number, i) => (
        <Box key={i} sx={{ display: "flex", alignItems: "flex-start", gap: 0.5 }}>
          <Box sx={NUMBER_SX}>
            <TPhoneField
              label={`Contact No ${i + 2}`}
              value={number}
              onChange={(v) => setExtra(extra.map((n, at) => (at === i ? v : n)))}
              disabled={disabled}
              helperText={isRepeatedNumber(value, i) ? "This number is already entered" : undefined}
            />
          </Box>
          {!disabled && (
            <TIconButton
              tooltip="Remove this contact number"
              aria-label={`Remove contact number ${i + 2}`}
              onClick={() => setExtra(extra.filter((_, at) => at !== i))}
            >
              <DeleteOutlineIcon />
            </TIconButton>
          )}
        </Box>
      ))}

      <Box sx={{ gridColumn: "1 / -1", borderTop: 1, borderColor: "divider", pt: 1.5, mt: 0.5 }}>
        <Typography variant="body2" fontWeight={600} color="text.secondary">
          General Contact Person (optional)
        </Typography>
      </Box>
      <ContactPersonFields
        nameOnly
        contact={generalContact(value)}
        onChange={(patch) =>
          onChange?.({
            ...("title" in patch && { contact_person_title: patch.title ?? "" }),
            ...("full_name" in patch && { contact_person_name: patch.full_name }),
            ...("designation" in patch && { contact_person_designation: patch.designation ?? "" }),
            ...("phone" in patch && { contact_person_phone: patch.phone ?? "" }),
            ...("email" in patch && { contact_person_email: patch.email ?? "" }),
          })
        }
        disabled={disabled}
      />
    </FormSection>
  );
}
