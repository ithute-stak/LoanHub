"use client";

import { useEffect, useRef, useState } from "react";
import { checkRegistrationOutcome } from "@/api/companyClients";
import { Button } from "@/components/ui/button";
import { forgetSubmission, pendingSubmissions } from "@/lib/registration-recovery";

type Props = { scope: string; onConfirmed: () => void };

export function RegistrationRecoveryNotice({ scope, onConfirmed }: Props) {
  // The register mounts this component only after the tenant has loaded.
  const [items, setItems] = useState(() => pendingSubmissions(scope));
  return items.map(({id, expires}) => (
    <SaveStatus key={id} scope={scope} id={id} expires={expires} onConfirmed={onConfirmed}
      onDismiss={() => setItems(current => current.filter(item => item.id !== id))} />
  ));
}

function SaveStatus({scope, id, expires, onConfirmed, onDismiss}: Props & {
  id: string; expires: number; onDismiss: () => void;
}) {
  const [status, setStatus] = useState<"unchecked" | "checking" | "pending" | "not_found" | "unknown" | "completed">("unchecked");
  const [reference, setReference] = useState("");
  const active = useRef(false);
  const busy = useRef(false);
  useEffect(() => {
    active.current = true;
    const timer = window.setTimeout(() => {
      active.current = false;
      forgetSubmission(scope, id);
      onDismiss();
    }, Math.max(0, expires - Date.now()));
    return () => { active.current = false; window.clearTimeout(timer); };
  }, [scope, id, expires, onDismiss]);

  function dismiss() {
    forgetSubmission(scope, id);
    onDismiss();
  }

  async function check() {
    if (busy.current || !active.current) return;
    if (Date.now() >= expires) return dismiss();
    busy.current = true;
    setStatus("checking");
    try {
      const outcome = await checkRegistrationOutcome(id);
      if (!active.current || Date.now() >= expires) return;
      if (outcome.status === "completed") {
        forgetSubmission(scope, id);
        setReference(outcome.account_reference);
        onConfirmed();
      }
      setStatus(outcome.status);
    } catch {
      if (active.current) setStatus("unknown");
    } finally {
      busy.current = false;
    }
  }

  return (
    <section className="flex flex-wrap items-center gap-3 rounded-xl border bg-muted/40 p-4 text-sm">
      <p role="status" className="min-w-48 flex-1">
        {status === "completed" ? "Registration confirmed. Client reference " + reference
          : status === "checking" ? "Checking save status…"
          : status === "pending" ? "The registration is still processing. Check again before opening another account."
          : status === "not_found" ? "No completed registration found yet. Check the register before starting again."
          : status === "unknown" ? "Unable to confirm the save. Check again when connected."
          : "An earlier registration may have been saved. Check its status before starting again."}
      </p>
      {status !== "completed" && (
        <Button type="button" variant="outline" disabled={status === "checking"} onClick={check}>
          Check save status
        </Button>
      )}
      {(status === "completed" || status === "not_found") && (
        <Button type="button" variant="ghost" onClick={dismiss}>
          {status === "completed" ? "Dismiss" : "I checked the register"}
        </Button>
      )}
    </section>
  );
}
