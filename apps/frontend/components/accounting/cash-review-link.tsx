"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { useTenant } from "@/provider/tenantProvider";

export function CashReviewLink() {
  const { activeRole, activeBranchId, activeCompanyId } = useTenant();
  const [enabled, setEnabled] = useState("");
  const scope = [activeCompanyId, activeBranchId, activeRole].join("/");
  useEffect(() => {
    if (!activeCompanyId) return;
    const abort = new AbortController();
    void api.get<{ id: string } | null>("/expense-management/cash-reconciliation", { signal: abort.signal })
      .then(({ data }) => {
        if (!abort.signal.aborted) setEnabled(data && (!activeBranchId || activeBranchId === data.id) ? scope : "");
      }).catch(() => { if (!abort.signal.aborted) setEnabled(""); });
    return () => abort.abort();
  }, [activeCompanyId, activeBranchId, scope]);
  if (enabled !== scope) return null;
  return <Button asChild size="sm" variant="outline">
    <Link href="/company/expense-management/cash-reconciliation">Cash funding &amp; reconciliation</Link>
  </Button>;
}
