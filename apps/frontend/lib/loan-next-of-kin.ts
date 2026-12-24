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
