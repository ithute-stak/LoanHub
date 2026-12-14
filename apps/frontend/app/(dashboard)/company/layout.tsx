"use client";

import { usePathname } from "next/navigation";
import { useTenant } from "@/provider/tenantProvider";
import type { ReactNode } from "react";

import { CompanyStatusGate } from "@/components/portal/company-status-gate";
import { PortalShell } from "@/components/portal/portal-shell";
import { RouteGuard } from "@/components/portal/route-guard";

export default function CompanyLayout({ children }: { children: ReactNode }) {
    const { activeRole } = useTenant();
    const pathname = usePathname();
    const restricted = activeRole === "company_owner_copy" &&
        /^\/company\/(settings|website|products|billing)(?:\/|$)/.test(pathname);
    return (
        <RouteGuard allowCompanyRoles>
            <CompanyStatusGate>
                <PortalShell mode="company">
                    {restricted ? (
                        <p role="alert">Owner Copy does not have access to company configuration or settings.</p>
                    ) : children}
                </PortalShell>
            </CompanyStatusGate>
        </RouteGuard>
    );
}
