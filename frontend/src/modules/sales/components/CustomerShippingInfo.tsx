/**
 * Customer > Shipping Info: how goods are sent, and the freight company (shipping agent) used. A shipping agent is
 * shared by all customers: pick an existing one or enter a new one. Not the customer's sales agent (Basic Info).
 * Used by the Customers page and, with `disabled`, by the peek popup.
 */
import { FormControlLabel, MenuItem, Switch, TextField } from "@mui/material";
import { useQuery } from "@tanstack/react-query";

import { FormSection, INCOTERMS, TAutocomplete, TPhoneField } from "@/components/tijaero";
import { EMAIL_PATTERN } from "@/modules/customers/addresses";
import { customersApi } from "@/modules/customers/api";
import { SHIPMENT_METHODS, blankShippingAgent, isBlankShippingAgent } from "@/modules/customers/shipping";
import type { Customer, CustomerCreate, ShippingAgent } from "@/modules/customers/types";

/** Incoterms 2020 rules meant for sea and inland waterway transport only. */
const SEA_ONLY = ["FAS", "FOB", "CFR", "CIF"];

interface Props {
  value: CustomerCreate | Customer;
  /** The customer as saved: its own shipping agent comes back when the toggle is turned off again. */
  saved?: Customer | null;
  onChange?: (patch: Partial<CustomerCreate>) => void;
  disabled?: boolean;
}

export default function CustomerShippingInfo({ value, saved, onChange, disabled = false }: Props) {
  const existing = !disabled && !!(value as CustomerCreate).shipping_agent_existing;
  const { data: agents = [] } = useQuery({
    queryKey: ["customers", "shipping-agents"],
    queryFn: customersApi.getShippingAgents,
    enabled: existing,
  });
  const picked = agents.find((a) => a.id === value.shipping_agent_id) ?? (saved?.shipping_agent?.id === value.shipping_agent_id ? saved?.shipping_agent : null);
  const agent = (existing ? picked : value.shipping_agent) ?? blankShippingAgent();
  const locked = disabled || existing;
  const setAgent = (patch: Partial<ShippingAgent>) => onChange?.({ shipping_agent: { ...agent, ...patch } });
  const emailInvalid = !!agent.email?.trim() && !EMAIL_PATTERN.test(agent.email.trim());

  return (
    <>
      <FormSection title="Shipping Info" columns={3}>
        <TextField
          select
          label="Incoterm"
          size="small"
          value={value.incoterm ?? ""}
          onChange={(e) => onChange?.({ incoterm: e.target.value || null })}
          disabled={disabled}
          helperText={
            value.shipment_method === "air" && SEA_ONLY.includes(value.incoterm ?? "")
              ? `${value.incoterm} is meant for sea freight only`
              : "Incoterms 2020"
          }
        >
          <MenuItem value="">
            <em>None</em>
          </MenuItem>
          {INCOTERMS.map((o) => (
            <MenuItem key={o.value} value={o.value}>
              {o.label}
            </MenuItem>
          ))}
        </TextField>
        <TextField
          select
          label="Shipment Method"
          size="small"
          value={value.shipment_method ?? ""}
          onChange={(e) => onChange?.({ shipment_method: e.target.value || null })}
          disabled={disabled}
        >
          <MenuItem value="">
            <em>None</em>
          </MenuItem>
          {SHIPMENT_METHODS.map((o) => (
            <MenuItem key={o.value} value={o.value}>
              {o.label}
            </MenuItem>
          ))}
        </TextField>
      </FormSection>

      <FormSection
        title="Shipping Agent Info"
        columns={3}
        titleAction={
          disabled ? undefined : (
            <FormControlLabel
              sx={{ m: 0 }}
              control={
                <Switch
                  size="small"
                  checked={existing}
                  onChange={(e) => {
                    const own = saved?.shipping_agent && !saved.shipping_agent_shared ? saved.shipping_agent : null;
                    onChange?.(
                      e.target.checked
                        ? { shipping_agent_existing: true, shipping_agent_id: saved?.shipping_agent_id ?? null }
                        : { shipping_agent_existing: false, shipping_agent: own ?? blankShippingAgent() },
                    );
                  }}
                />
              }
              label="Select Existing Agent"
            />
          )
        }
      >
        {existing && (
          <TAutocomplete<ShippingAgent>
            label="Shipping Agent"
            required
            options={agents}
            value={picked ?? null}
            onChange={(v) => onChange?.({ shipping_agent_id: (v as ShippingAgent | null)?.id ?? null })}
            getOptionLabel={(a) => (a.company ? `${a.name} (${a.company})` : a.name)}
          />
        )}
        <TextField
          label="Agent Name"
          size="small"
          inputProps={{ maxLength: 255 }}
          required={!locked && !isBlankShippingAgent(agent)}
          value={agent.name}
          onChange={(e) => setAgent({ name: e.target.value })}
          disabled={locked}
        />
        <TextField
          label="Company"
          size="small"
          inputProps={{ maxLength: 255 }}
          value={agent.company ?? ""}
          onChange={(e) => setAgent({ company: e.target.value })}
          disabled={locked}
        />
        <TPhoneField label="Contact Number" value={agent.phone} onChange={(v) => setAgent({ phone: v })} disabled={locked} />
        <TextField
          label="Email"
          size="small"
          type="email"
          inputProps={{ maxLength: 75 }}
          value={agent.email ?? ""}
          onChange={(e) => setAgent({ email: e.target.value })}
          disabled={locked}
          error={emailInvalid}
          helperText={emailInvalid ? "Invalid email address" : undefined}
        />
        <TextField
          label="Address"
          size="small"
          inputProps={{ maxLength: 1000 }}
          value={agent.address ?? ""}
          onChange={(e) => setAgent({ address: e.target.value })}
          disabled={locked}
        />
      </FormSection>
    </>
  );
}
