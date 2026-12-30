/** Helpers for a customer's shipping agent (form state, validation, what is sent). */
import { isValidPhone, normalizePhone } from "@/components/tijaero";
import { EMAIL_PATTERN } from "./addresses";
import type { Customer, CustomerCreate, ShippingAgent } from "./types";

export const SHIPMENT_METHODS = [
  { value: "sea", label: "Sea Freight" },
  { value: "air", label: "Air Freight" },
];

export const getShipmentMethodLabel = (value?: string | null) =>
  SHIPMENT_METHODS.find((m) => m.value === value)?.label ?? value ?? "-";

export const blankShippingAgent = (): ShippingAgent => ({ name: "", company: "", phone: "", email: "", address: "" });

export const isBlankShippingAgent = (a?: ShippingAgent | null) =>
  !a || ![a.name, a.company, a.phone, a.email, a.address].some((v) => v?.trim());

/** Nothing is required; a picked or started agent must be complete. */
export const isShippingAgentValid = (form: CustomerCreate) => {
  if (form.shipping_agent_existing) return !!form.shipping_agent_id;
  const a = form.shipping_agent;
  if (!a || isBlankShippingAgent(a)) return true;
  return !!a.name.trim() && isValidPhone(a.phone) && (!a.email?.trim() || EMAIL_PATTERN.test(a.email.trim()));
};

const orNull = (v?: string | null) => v?.trim() || null;

const cleanAgent = (a: ShippingAgent): ShippingAgent => ({
  id: a.id,
  name: a.name.trim(),
  company: orNull(a.company),
  phone: orNull(normalizePhone(a.phone)),
  email: orNull(a.email),
  address: orNull(a.address),
});

/** The fields to send: the picked agent, the entered one, none, or nothing at all when it did not change. */
export const shippingAgentChange = (form: CustomerCreate, saved?: Customer | null): Pick<CustomerCreate, "shipping_agent" | "shipping_agent_id"> => {
  const savedId = saved?.shipping_agent_id ?? null;
  if (form.shipping_agent_existing || isBlankShippingAgent(form.shipping_agent)) {
    const id = form.shipping_agent_existing ? form.shipping_agent_id ?? null : null;
    return id === savedId ? {} : { shipping_agent_id: id };
  }
  const entered = cleanAgent(form.shipping_agent!);
  return saved?.shipping_agent && JSON.stringify(entered) === JSON.stringify(cleanAgent(saved.shipping_agent)) ? {} : { shipping_agent: entered };
};
