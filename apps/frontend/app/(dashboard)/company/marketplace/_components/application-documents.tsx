"use client";

import {useEffect, useState} from "react";
import {ExternalLink, FileText, IdCard, Landmark, Loader2, ShieldCheck, X} from "lucide-react";
import {api} from "@/lib/api";
import {Button} from "@/components/ui/button";

const kinds = {
    payslip: {label: "Payslip", icon: FileText},
    bank_statement: {label: "Bank statement", icon: Landmark},
    identity: {label: "ID or passport", icon: IdCard},
};
type Kind = keyof typeof kinds;
type Attachment = {
    kind: Kind;
    file_id: string | null;
    name: string | null;
    mime_type: string | null;
    attached_at: string;
    expires_on: string | null;
    non_expiring: boolean | null;
};

export function ApplicationDocuments({applicationId, reference}: {applicationId: string; reference: string}) {
    const path = `/professional/direct-applications/${applicationId}/documents`;
    const [files, setFiles] = useState<Attachment[]>();
    const [selected, setSelected] = useState<Attachment | null>(null);
    const [failed, setFailed] = useState(false);
    const [attempt, setAttempt] = useState(0);

    useEffect(() => {
        const controller = new AbortController();
        setFailed(false);
        void api.get<Attachment[]>(path, {signal: controller.signal, loanHubCache: {mode: "no-store"}})
            .then(({data}) => { if (!controller.signal.aborted) setFiles(data); })
            .catch(() => { if (!controller.signal.aborted) setFailed(true); });
        return () => controller.abort();
    }, [path, attempt]);

    return (
        <section aria-label="Application documents" className="space-y-3 rounded-2xl border bg-muted/20 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="flex items-center gap-2 font-bold"><ShieldCheck className="h-4 w-4 text-primary"/>Application documents</h3>
                <span className="text-xs text-muted-foreground">{reference} · Confidential</span>
            </div>
            {failed ? (
                <div role="alert" className="flex flex-wrap items-center gap-3 text-sm">
                    Could not load the attachments.
                    <Button type="button" variant="outline" size="sm" onClick={() => setAttempt((value) => value + 1)}>Retry</Button>
                </div>
            ) : !files ? <p role="status" className="text-sm">Checking attachments…</p>
                : !files.length ? <p className="text-sm text-muted-foreground">No documents were attached to this application at submission.</p>
                : <>
                    <p className="text-xs text-muted-foreground">Submitted files · Attached {new Date(files[0].attached_at).toLocaleDateString("en-GB")}</p>
                    <div className="grid gap-2 sm:grid-cols-3">
                        {(Object.keys(kinds) as Kind[]).map((kind) => {
                            const {label, icon: Icon} = kinds[kind];
                            const file = files.find((item) => item.kind === kind);
                            const active = selected?.kind === kind;
                            return (
                                <button type="button" key={kind} disabled={!file?.file_id} aria-pressed={active}
                                    className={`min-w-0 rounded-xl border p-3 text-left transition disabled:opacity-60 ${active ? "border-primary bg-primary/10" : "bg-background enabled:hover:border-primary/60"}`}
                                    onClick={() => setSelected(active ? null : file ?? null)}>
                                    <span className="flex items-center gap-2 text-sm font-bold"><Icon className="h-4 w-4 shrink-0 text-primary"/>{label}</span>
                                    <span className="mt-1 block truncate text-xs text-muted-foreground" title={file?.name ?? ""}>{file?.name ?? "File unavailable"}</span>
                                    {file?.file_id && <span className="mt-2 block text-xs font-bold text-primary">{active ? "Hide preview" : "View document"}</span>}
                                </button>
                            );
                        })}
                    </div>
                    {selected?.file_id && <DocumentPreview key={selected.file_id} file={selected}
                        path={`${path}/${selected.file_id}`} close={() => setSelected(null)} />}
                </>}
        </section>
    );
}

function DocumentPreview({file, path, close}: {file: Attachment; path: string; close: () => void}) {
    const [url, setUrl] = useState("");
    const [failed, setFailed] = useState(false);
    const [attempt, setAttempt] = useState(0);
    const title = kinds[file.kind].label;
    useEffect(() => {
        const controller = new AbortController();
        let local = "";
        setFailed(false);
        setUrl("");
        void api.get<Blob>(path, {
            responseType: "blob", signal: controller.signal, loanHubCache: {mode: "no-store"},
        }).then(({data}) => {
            if (controller.signal.aborted) return;
            if (!data.size || data.type !== file.mime_type || !["application/pdf", "image/jpeg", "image/png", "image/webp"].includes(data.type)) {
                throw new Error("Unexpected attachment format");
            }
            local = URL.createObjectURL(data);
            setUrl(local);
        }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
        return () => {
            controller.abort();
            if (local) URL.revokeObjectURL(local);
        };
    }, [path, file.mime_type, attempt]);

    return (
        <div className="overflow-hidden rounded-xl border bg-background">
            <div className="flex flex-wrap items-center gap-2 border-b p-3">
                <div className="min-w-0 flex-1">
                    <p className="text-sm font-bold">{title}</p>
                    {file.kind === "identity" && <p className="text-xs text-muted-foreground">
                        {file.non_expiring ? "Non-expiring" : file.expires_on ? "Expiry date · " + file.expires_on : "Expiry not recorded"}
                    </p>}
                </div>
                {url && <Button size="sm" variant="outline" asChild><a href={url} target="_blank" rel="noopener noreferrer">
                    Open in new tab <ExternalLink className="h-4 w-4"/>
                </a></Button>}
                <Button type="button" variant="ghost" size="icon" aria-label="Close document preview" onClick={close}><X className="h-4 w-4"/></Button>
            </div>
            {failed ? <div role="alert" className="space-y-2 p-4 text-sm">
                <p>Preview unavailable. Check the attachment before making a decision.</p>
                <Button type="button" size="sm" variant="outline" onClick={() => setAttempt((n) => n + 1)}>Retry preview</Button>
            </div> : !url ? <p role="status" className="flex items-center gap-2 p-4 text-sm"><Loader2 className="h-4 w-4 animate-spin"/>Loading {title}…</p>
                : file.mime_type === "application/pdf"
                    ? <iframe title={title} src={url} className="h-[60vh] w-full border-0" />
                    : <div className="max-h-[60vh] overflow-auto">
                        {/* eslint-disable-next-line @next/next/no-img-element -- Session-only object URL, never proxy private files. */}
                        <img alt={title} src={url} className="mx-auto h-auto max-w-full" onError={() => setFailed(true)} />
                    </div>}
        </div>
    );
}
