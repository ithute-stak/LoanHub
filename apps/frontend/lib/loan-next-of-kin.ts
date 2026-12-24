import type { ClientNextOfKin } from "@/types/companyClient";

// Take a copy of one complete contact. A missing address must not pull
// details from an older KYC record belonging to a different relative.
export function loanNextOfKin(
  contact: ClientNextOfKin | null | undefined,
  saved?: Record<string, string> | null,
): Record<string, string> {
  if (contact) {
    return {
      name: contact.name,
      phone: contact.phone,
      relationship: contact.relationship,
      address: contact.address ?? "",
    };
  }
  return { ...(saved ?? { name: "", phone: "", relationship: "" }) };
}

type Contact = Partial<ClientNextOfKin>;

function clean(value: Contact) {
  return {
    name: value.name?.trim() ?? "",
    relationship: value.relationship?.trim() ?? "",
    phone: value.phone?.trim().replace(/[ ()-]/g, "") ?? "",
    address: value.address?.trim() || null,
  };
}

export function sameKin(a: Contact, b: Contact) {
  return JSON.stringify(clean(a)) === JSON.stringify(clean(b));
}

export function loanKinChange(initial: Contact, edited: Contact, expected: ClientNextOfKin | null) {
  const contact = clean(edited);
  if (sameKin(initial, contact)) return undefined;
  if (!contact.name || !contact.relationship || !/^\+?[0-9]{8,15}$/.test(contact.phone)) {
    throw new Error("Enter the next of kin’s full name, relationship and phone number (8–15 digits).");
  }
  return { expected, contact };
}
