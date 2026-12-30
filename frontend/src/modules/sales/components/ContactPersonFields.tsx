/** One contact person: title, name, designation, phone and email. Used under each customer address and for the general contact. */
import { MenuItem, TextField } from "@mui/material";

import { TITLE_CHOICES, TPhoneField } from "@/components/tijaero";
import { EMAIL_PATTERN, isBlankContact } from "@/modules/customers/addresses";
import type { CustomerContactPerson } from "@/modules/customers/types";

interface Props {
  contact: CustomerContactPerson;
  onChange?: (patch: Partial<CustomerContactPerson>) => void;
  disabled?: boolean;
  /** Only the name is needed once something is filled in; otherwise the title and phone are too. */
  nameOnly?: boolean;
}

export default function ContactPersonFields({ contact, onChange, disabled = false, nameOnly = false }: Props) {
  const needed = !isBlankContact(contact);
  const emailInvalid = !!contact.email?.trim() && !EMAIL_PATTERN.test(contact.email.trim());
  return (
    <>
      <TextField
        select
        label="Title"
        size="small"
        required={needed && !nameOnly}
        value={TITLE_CHOICES.find((t) => t.value === (contact.title ?? "").replace(/\.$/, "").toLowerCase())?.value ?? ""}
        onChange={(e) => onChange?.({ title: e.target.value })}
        disabled={disabled}
      >
        {TITLE_CHOICES.map((o) => (
          <MenuItem key={o.value} value={o.value}>
            {o.label}
          </MenuItem>
        ))}
      </TextField>
      <TextField
        label="Contact Person"
        size="small"
        inputProps={{ maxLength: 255 }}
        required={needed}
        value={contact.full_name}
        onChange={(e) => onChange?.({ full_name: e.target.value })}
        disabled={disabled}
      />
      <TextField
        label="Designation"
        size="small"
        inputProps={{ maxLength: 255 }}
        value={contact.designation ?? ""}
        onChange={(e) => onChange?.({ designation: e.target.value })}
        disabled={disabled}
      />
      <TPhoneField
        label="Contact Person's No"
        required={needed && !nameOnly}
        value={contact.phone}
        onChange={(v) => onChange?.({ phone: v })}
        disabled={disabled}
      />
      <TextField
        label="Contact Person's Email"
        size="small"
        type="email"
        inputProps={{ maxLength: 75 }}
        value={contact.email ?? ""}
        onChange={(e) => onChange?.({ email: e.target.value })}
        disabled={disabled}
        error={emailInvalid}
        helperText={emailInvalid ? "Invalid email address" : undefined}
      />
    </>
  );
}
