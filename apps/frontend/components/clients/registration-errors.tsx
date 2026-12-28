"use client";

import { useEffect, useId, useRef } from "react";

export type RegistrationIssue = {
  message: string;
  target?: "national_id" | "passport_number" | "first_name" | "middle_name" | "last_name"
    | "phone" | "email" | "date_of_birth" | "nationality" | "district"
    | "employer" | "monthly_income" | "income_day" | "debts" | "banking"
    | "kin_name" | "kin_relationship" | "kin_phone" | "password" | "confirmation"
    | "documents" | "credit" | "share";
};

function focusItem(element: HTMLElement) {
  element.focus({ preventScroll: true });
  element.scrollIntoView({ block: element.tabIndex === -1 ? "start" : "center", inline: "nearest" });
}

export function RegistrationErrors({ issues }: { issues: RegistrationIssue[] }) {
  const summary = useRef<HTMLDivElement>(null);
  const title = useId();
  useEffect(() => {
    if (summary.current) focusItem(summary.current);
  }, [issues]);

  function jump(target: RegistrationIssue["target"]) {
    const form = summary.current?.closest("form");
    if (!form || !target) return;
    const item = form.querySelector<HTMLElement>(`[data-registration-target="${target}"]`);
    if (item) focusItem(item);
  }

  return (
    <div ref={summary} tabIndex={-1} role="group" aria-labelledby={title}
      className="rounded-xl border border-destructive/50 p-4 text-sm text-destructive focus:ring-2 focus:ring-destructive">
      <h3 id={title} className="font-bold">
        {issues.length === 1 ? "Review 1 issue before continuing" : `Review ${issues.length} issues before continuing`}
      </h3>
      <ul className="mt-2 list-disc space-y-1 pl-5">
        {issues.map(({message, target}, index) => (
          <li key={index}>
            {target ? (
              <button type="button" className="py-1 text-left underline underline-offset-4 focus-visible:ring-2"
                onClick={() => jump(target)}>{message}</button>
            ) : message}
          </li>
        ))}
      </ul>
    </div>
  );
}
