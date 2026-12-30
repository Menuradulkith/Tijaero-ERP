/**
 * CustomerReadOnlyView - the Customers page detail panel (Basic Info / Shipping Info / Address / Payment tabs), same layout and fields, view only. Used by the customer "peek" popup so a user
 * who may not open the Customers page can still see what it shows.
 *
 * Bank details are never sent; ID / passport / registration numbers only to users who hold
 * customers:view (`show_sensitive`). Keep in step with CustomersPage.tsx's detail panel.
 */
import { useState } from "react";
import { Box, InputAdornment, MenuItem, TextField, Typography } from "@mui/material";
import PersonIcon from "@mui/icons-material/Person";
import LocationOnOutlinedIcon from "@mui/icons-material/LocationOnOutlined";
import LocalShippingOutlinedIcon from "@mui/icons-material/LocalShippingOutlined";
import AccountBalanceWalletOutlinedIcon from "@mui/icons-material/AccountBalanceWalletOutlined";
import { useCurrencyStore } from "@/state/currencyStore";
import { useReferenceData } from "@/hooks/useReferenceData";
import {
  FormSection,
  SUPPLIER_PAYMENT_TERMS,
  SUPPLIER_PAYMENT_TERMS_CUSTOM,
  TChip,
  TTabPanel,
  TTabs,
  type TTabConfig,
  SUPPLIER_TAX_AREA,
  CUSTOMER_CATEGORY,
  CUSTOMER_ACCOUNTING_GROUP,
} from "@/components/tijaero";
import { CUSTOMER_STATUS_COLOR, customerStatus, type Customer } from "@/modules/customers/types";
import CustomerAddresses from "@/modules/sales/components/CustomerAddresses";
import CustomerContactInfo from "@/modules/sales/components/CustomerContactInfo";
import CustomerShippingInfo from "@/modules/sales/components/CustomerShippingInfo";

const TABS: TTabConfig[] = [
  { id: "general", label: "Basic Info", icon: <PersonIcon fontSize="small" /> },
  { id: "shipping", label: "Shipping Info", icon: <LocalShippingOutlinedIcon fontSize="small" /> },
  { id: "address", label: "Address", icon: <LocationOnOutlinedIcon fontSize="small" /> },
  { id: "payment", label: "Payment", icon: <AccountBalanceWalletOutlinedIcon fontSize="small" /> },
];

export interface CustomerPeekData {
  customer: Customer;
  show_sensitive: boolean;
}

function Field({ label, value, adornment }: { label: string; value: unknown; adornment?: string }) {
  return (
    <TextField
      label={label}
      size="small"
      value={value === null || value === undefined ? "" : String(value)}
      disabled
      InputProps={{
        readOnly: true,
        startAdornment: adornment ? <InputAdornment position="start">{adornment}</InputAdornment> : undefined,
      }}
      InputLabelProps={{ shrink: true }}
    />
  );
}

export default function CustomerReadOnlyView({ customer, show_sensitive }: CustomerPeekData) {
  const [tab, setTab] = useState("general");
  const currencySymbol = useCurrencyStore((s) => s.symbol);
  const { data: reference } = useReferenceData(["countries", "currencies"]);

  const isBusiness = customer.customer_type === "business";
  const currency = reference?.currencies?.find((c) => c.code === customer.default_currency);
  const knownTerm = SUPPLIER_PAYMENT_TERMS.find((t) => t.value === customer.credit_days);

  return (
    <Box>
      <Box sx={{ mb: 1 }}>
        <Typography variant="h6" noWrap>
          {isBusiness && customer.company_name ? customer.company_name : customer.customer_name}
        </Typography>
        <Typography variant="caption" color="text.secondary">
          {customer.customer_no}
        </Typography>
      </Box>
      <TTabs tabs={TABS} activeTab={tab} onChange={(id) => setTab(String(id))} showDivider={false} />

      <TTabPanel value={tab} index="general" padding={0} sx={{ pt: 2 }}>
        <FormSection title={isBusiness ? "Company Information" : "Personal Information"} columns={2}>
          <Field label="Customer Type" value={isBusiness ? "Company" : "Individual"} />
          <Field label="Category" value={CUSTOMER_CATEGORY.find((c) => c.value === customer.customer_category)?.label ?? customer.customer_category} />
          {isBusiness ? (
            <Field label="Company Name" value={customer.company_name} />
          ) : (
            <Field label="Title" value={customer.title} />
          )}
          {!isBusiness && <Field label="Customer Name" value={customer.customer_name} />}
          {show_sensitive && (
            <>
                      {isBusiness && <Field label="Company Registration No" value={customer.company_registration_number} />}
            </>
          )}
          <Field
            label="Currency"
            value={currency ? `${currency.code} — ${currency.name} (${currency.symbol})` : customer.default_currency}
          />
          <Field label="Agent" value={customer.agent_name} />
        </FormSection>

        <CustomerContactInfo value={customer} disabled />

        {!isBusiness && show_sensitive && (
          <FormSection title="ID & Documents" columns={2}>
            <Field label="ID Card Number" value={customer.id_card_number} />
            <Field label="Passport No" value={customer.passport_no} />
          </FormSection>
        )}
      </TTabPanel>

      <TTabPanel value={tab} index="shipping" padding={0} sx={{ pt: 2 }}>
        <CustomerShippingInfo value={customer} disabled />
      </TTabPanel>

      <TTabPanel value={tab} index="address" padding={0} sx={{ pt: 2 }}>
        <CustomerAddresses addresses={customer.addresses ?? []} countries={reference?.countries ?? []} disabled />
      </TTabPanel>

      <TTabPanel value={tab} index="payment" padding={0} sx={{ pt: 2 }}>
        <FormSection title="Tax & Accounting" columns={2}>
          <Field label="VAT Registration No" value={customer.vat_registration_number} />
          <Field label="Tax Registration No" value={customer.tax_registration_number} />
          <Field label="Tax Area" value={SUPPLIER_TAX_AREA.find((t) => t.value === customer.tax_area)?.label ?? customer.tax_area} />
          <Field
            label="Accounting Group"
            value={CUSTOMER_ACCOUNTING_GROUP.find((g) => g.value === customer.accounting_group)?.label ?? customer.accounting_group}
          />
        </FormSection>
        <FormSection title="Payment" columns={2}>
          <TextField
            select
            label="Payment Terms"
            size="small"
            value={knownTerm ? knownTerm.value : SUPPLIER_PAYMENT_TERMS_CUSTOM}
            disabled
            InputLabelProps={{ shrink: true }}
          >
            {SUPPLIER_PAYMENT_TERMS.map((term) => (
              <MenuItem key={term.value} value={term.value}>
                {term.label}
              </MenuItem>
            ))}
            <MenuItem value={SUPPLIER_PAYMENT_TERMS_CUSTOM}>Custom</MenuItem>
          </TextField>
          {!knownTerm && <Field label="Custom Payment Terms (days)" value={customer.credit_days} />}
          <Field label="Max Credit Limit" value={customer.max_credit_limit} adornment={currencySymbol} />
          <Box sx={{ display: "flex", alignItems: "center", gap: 2 }}>
            <TChip label={customerStatus(customer)} size="small" color={CUSTOMER_STATUS_COLOR[customerStatus(customer)]} />
          </Box>
        </FormSection>
      </TTabPanel>
    </Box>
  );
}
