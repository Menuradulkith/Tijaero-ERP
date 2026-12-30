/** Helpers for a customer's addresses, contact numbers and contact persons (form state, validation, what is sent). */
import { isValidPhone, normalizePhone } from "@/components/tijaero";
import { CUSTOMER_ADDRESS_TYPES, type Customer, type CustomerAddress, type CustomerAddressType, type CustomerContactPerson, type CustomerCreate } from "./types";

export const EMAIL_PATTERN = /^[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}$/i;

export const blankContact = (): CustomerContactPerson => ({
  title: "", full_name: "", designation: "", email: "", phone: "",
});

export const blankAddress = (address_type: CustomerAddressType): CustomerAddress => ({
  address_type, is_primary: false, address_line1: "", address_line2: "", city: "", state: "", postal_code: "", country_id: null, contact: null,
});

/** Nothing filled in: there is no contact person. */
export const isBlankContact = (c?: CustomerContactPerson | null) =>
  !c || ![c.title, c.full_name, c.designation, c.email, c.phone].some((v) => v?.trim());

export const isEmptyAddress = (a: CustomerAddress) =>
  ![a.address_line1, a.address_line2, a.city, a.state, a.postal_code].some((v) => v?.trim()) && !a.country_id;

export const addressTypeLabel = (type: CustomerAddressType) => CUSTOMER_ADDRESS_TYPES.find((t) => t.value === type)?.label ?? type;

/** The address on one line. */
export const addressText = (a?: CustomerAddress) =>
  a ? [a.address_line1, a.address_line2, a.city, a.state, a.postal_code].filter((v) => v?.trim()).join(", ") : "";

const isContactValid = (c?: CustomerContactPerson | null) =>
  !c ||
  isBlankContact(c) ||
  !!(
    c.title &&
    c.full_name.trim() &&
    c.phone?.trim() &&
    isValidPhone(c.phone) &&
    (!c.email?.trim() || EMAIL_PATTERN.test(c.email.trim()))
  );

/** Same rule as the backend: a billing address, and line 1, city and country in every address added. */
export const areAddressesValid = (addresses: CustomerAddress[] = []) =>
  addresses.some((a) => a.address_type === "billing") &&
  addresses.every((a) => a.address_line1?.trim() && a.city?.trim() && a.country_id && isContactValid(a.contact));

/** The customer's general contact person in the same shape as an address contact. */
export const generalContact = (c: CustomerCreate | Customer): CustomerContactPerson => ({
  title: c.contact_person_title,
  full_name: c.contact_person_name ?? "",
  designation: c.contact_person_designation,
  phone: c.contact_person_phone,
  email: c.contact_person_email,
});

/** It is optional; once started it needs a name, and the phone and email must be real ones. */
export const isGeneralContactValid = (form: CustomerCreate) => {
  const c = generalContact(form);
  return (
    isBlankContact(c) ||
    (!!c.full_name.trim() && isValidPhone(c.phone) && (!c.email?.trim() || EMAIL_PATTERN.test(c.email.trim())))
  );
};

/** Is extra number `index` the same as the primary number or an earlier extra one? */
export const isRepeatedNumber = (c: CustomerCreate | Customer, index: number) => {
  const all = [c.mobile_contact_number, ...(c.extra_contact_numbers ?? [])].map(normalizePhone);
  return !!all[index + 1] && all.indexOf(all[index + 1]) <= index;
};

const orNull = (v?: string | null) => v?.trim() || null;

/** What is sent to the backend. */
export const cleanAddresses = (addresses: CustomerAddress[] = []): CustomerAddress[] =>
  addresses.map((a) => ({
    address_type: a.address_type,
    is_primary: a.is_primary,
    address_line1: orNull(a.address_line1),
    address_line2: orNull(a.address_line2),
    city: orNull(a.city),
    state: orNull(a.state),
    postal_code: orNull(a.postal_code),
    country_id: a.country_id ?? null,
    contact:
      a.contact && !isBlankContact(a.contact)
        ? {
            title: orNull(a.contact.title),
            full_name: a.contact.full_name.trim(),
            designation: orNull(a.contact.designation),
            email: orNull(a.contact.email),
            phone: orNull(normalizePhone(a.contact.phone)),
          }
        : null,
  }));

export const sameAddresses = (a?: CustomerAddress[], b?: CustomerAddress[]) =>
  JSON.stringify(cleanAddresses(a)) === JSON.stringify(cleanAddresses(b));
