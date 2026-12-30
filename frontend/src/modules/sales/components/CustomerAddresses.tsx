/**
 * The customer's addresses, one block per address type (billing / shipping / warehouse).
 * Each block has the address and, right below it, the person to contact there; one address is the primary one.
 * Used by the Customers page and, with `disabled`, by the customer peek popup.
 */
import { Box, Button, FormControlLabel, MenuItem, Switch, TextField, Typography } from "@mui/material";
import AddIcon from "@mui/icons-material/Add";
import DeleteOutlineIcon from "@mui/icons-material/DeleteOutline";

import { FormSection, TAutocomplete, TChip, TIconButton } from "@/components/tijaero";
import type { CountryRef } from "@/hooks/useReferenceData";
import {
  CUSTOMER_ADDRESS_TYPES,
  type CustomerAddress,
  type CustomerAddressType,
} from "@/modules/customers/types";
import { addressTypeLabel, blankAddress, blankContact } from "@/modules/customers/addresses";
import ContactPersonFields from "./ContactPersonFields";

interface Props {
  addresses: CustomerAddress[];
  onChange?: (addresses: CustomerAddress[]) => void;
  countries: CountryRef[];
  disabled?: boolean;
}

export default function CustomerAddresses({ addresses, onChange, countries, disabled = false }: Props) {
  // Something to type into from the start; it only becomes part of the form once the user fills it in.
  const rows = addresses.length || disabled ? addresses : [{ ...blankAddress("billing"), is_primary: true }];
  const freeTypes = CUSTOMER_ADDRESS_TYPES.filter((t) => !rows.some((a) => a.address_type === t.value));

  const setAddress = (index: number, patch: Partial<CustomerAddress>) =>
    onChange?.(rows.map((a, i) => (i === index ? { ...a, ...patch } : a)));

  if (rows.length === 0)
    return (
      <Typography variant="body2" color="text.secondary">
        No address added yet.
      </Typography>
    );

  return (
    <>
      {rows.map((address, index) => {
        const contact = address.contact ?? blankContact();
        const text = (label: string, field: "address_line1" | "address_line2" | "city" | "state" | "postal_code", maxLength: number, required = false) => (
          <TextField
            label={label}
            inputProps={{ maxLength }}
            size="small"
            required={required}
            value={address[field] ?? ""}
            onChange={(e) => setAddress(index, { [field]: e.target.value })}
            disabled={disabled}
          />
        );
        const remove = () => {
          const left = rows.filter((_, i) => i !== index);
          // There is always one primary address.
          onChange?.(left.some((a) => a.is_primary) ? left : left.map((a, i) => ({ ...a, is_primary: i === 0 })));
        };

        return (
          <FormSection
            // The type is unique per customer, but it can be changed in place: keep the block mounted.
            key={index}
            title={addressTypeLabel(address.address_type)}
            columns={3}
            titleAction={
              disabled ? (
                address.is_primary && <TChip label="Primary" size="small" color="primary" />
              ) : (
                <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
                  <FormControlLabel
                    sx={{ m: 0 }}
                    control={
                      <Switch
                        size="small"
                        checked={address.is_primary}
                        // Turned off only by making another address the primary one.
                        onChange={(e) => e.target.checked && onChange?.(rows.map((a, i) => ({ ...a, is_primary: i === index })))}
                      />
                    }
                    label="Primary Address"
                  />
                  {rows.length > 1 && (
                    <TIconButton
                      tooltip={`Remove ${addressTypeLabel(address.address_type).toLowerCase()}`}
                      aria-label={`Remove ${addressTypeLabel(address.address_type).toLowerCase()}`}
                      onClick={remove}
                    >
                      <DeleteOutlineIcon />
                    </TIconButton>
                  )}
                </Box>
              )
            }
          >
            <TextField
              select
              label="Address Type"
              size="small"
              required
              value={address.address_type}
              onChange={(e) => setAddress(index, { address_type: e.target.value as CustomerAddressType })}
              disabled={disabled}
            >
              {CUSTOMER_ADDRESS_TYPES.map((t) => (
                <MenuItem
                  key={t.value}
                  value={t.value}
                  disabled={t.value !== address.address_type && rows.some((a) => a.address_type === t.value)}
                >
                  {t.label}
                </MenuItem>
              ))}
            </TextField>
            {text("Address Line 1", "address_line1", 1000, true)}
            {text("Address Line 2", "address_line2", 255)}
            {text("City", "city", 120, true)}
            {text("State / Province", "state", 120)}
            {text("Postal Code", "postal_code", 20)}
            <TAutocomplete<CountryRef>
              label="Country"
              required
              options={countries}
              value={countries.find((c) => c.id === address.country_id) || null}
              onChange={(value) => setAddress(index, { country_id: (value as CountryRef | null)?.id ?? null })}
              getOptionLabel={(c) => c.name}
              disabled={disabled}
            />

            <Box sx={{ gridColumn: "1 / -1", borderTop: 1, borderColor: "divider", pt: 1.5, mt: 0.5 }}>
              <Typography variant="body2" fontWeight={600} color="text.secondary">
                Contact Info
              </Typography>
            </Box>
            <ContactPersonFields
              contact={contact}
              onChange={(patch) => setAddress(index, { contact: { ...contact, ...patch } })}
              disabled={disabled}
            />
          </FormSection>
        );
      })}
      {!disabled && freeTypes.length > 0 && (
        <Button
          size="small"
          variant="outlined"
          startIcon={<AddIcon />}
          onClick={() => onChange?.([...rows, blankAddress(freeTypes[0].value)])}
        >
          Add Address
        </Button>
      )}
    </>
  );
}
