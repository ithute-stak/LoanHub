"use client";

import {useEffect, useState} from "react";
import {ExternalLink, FileText, IdCard, Landmark, Loader2, ShieldCheck, X} from "lucide-react";
import {api} from "@/lib/api";
import {getErrorMessage} from "@/utils/apiError";
import {toast} from "@/utils/toast";
import {Button} from "@/components/ui/button";

const kinds = {
    payslip: {label: "Payslip", icon: FileText},
    bank_statement: {label: "Bank statement", icon: Landmark},
    identity: {label: "ID or passport", icon: IdCard},
};
type Kind = keyof typeof kinds;
type Attachment = {
    kind: Kind;
    status: "pending" | "verified" | "rejected" | "unavailable" | "expired";
    reason: string | null;
    current_id: string;
    reviewed_at?: string | null;
    file_id: string | null;
    name: string | null;
    mime_type: string | null;
    attached_at: string;
    expires_on: string | null;
    non_expiring: boolean | null;
};

const states = {pending: "Awaiting verification", verified: "Verified", rejected: "Rejected", expired: "Expired", unavailable: "Unavailable"};
const order = Object.keys(kinds) as Kind[];

export function ApplicationDocuments({applicationId, reference, manager, editable, onVerified}: {
    applicationId: string; reference: string; manager: boolean; editable: boolean;
    onVerified: (id: string | null) => void;
}) {
    const base = `/professional/direct-applications/${applicationId}`;
    const path = base + (manager ? "/documents" : "/document-checks");
    const [files, setFiles] = useState<Attachment[]>();
    const [selected, setSelected] = useState<Kind | null>(null);
    const [failed, setFailed] = useState(false);
    const [attempt, setAttempt] = useState(0);
    const [saving, setSaving] = useState(false);
    const count = files?.filter((f) => f.status === "verified").length ?? 0;
    const current = files?.find((f) => f.kind === selected);
    function refresh() {
        onVerified(null);
        setFiles(undefined);
        setSelected(null);
        setAttempt((v) => v + 1);
    }
    useEffect(() => {
        const controller = new AbortController();
        setFailed(false);
        setFiles(undefined);
        onVerified(null);
        void api.get<Attachment[]>(path, {signal: controller.signal, loanHubCache: {mode: "no-store"}})
            .then(({data}) => {
                if (controller.signal.aborted) return;
                setFiles(data);
                if (manager && order.every((k) => data.some((f) => f.kind === k && f.status === "verified"))) onVerified(applicationId);
            })
            .catch(() => { if (!controller.signal.aborted) setFailed(true); });
        return () => controller.abort();
    }, [path, attempt, applicationId, onVerified, manager]);

    async function save(suffix: string, body: FormData | {decision: string; reason: string | null}, message: string) {
        if (saving || !editable) return;
        setSaving(true);
        try {
            await api.post(base + "/documents/" + suffix, body, {timeout: 180000});
            toast.success(message);
            refresh();
        } catch (error) {
            toast.error(getErrorMessage(error, "Could not save the document change. Refresh and try again."));
        } finally { setSaving(false); }
    }

    return (
        <section aria-label="Application documents" className="space-y-3 rounded-2xl border bg-muted/20 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="flex items-center gap-2 font-bold"><ShieldCheck className="h-4 w-4 text-primary"/>Application documents</h3>
                <span className="text-xs text-muted-foreground">{reference} · Confidential</span>
                <Button type="button" size="sm" variant="outline" disabled={saving} onClick={refresh}>Refresh documents</Button>
            </div>
            {failed ? <p role="alert">Could not load the attachments. Refresh documents to retry.</p>
                : !files ? <p role="status" className="text-sm">Checking attachments…</p>
                : !files.length && !editable ? <p className="text-sm">No documents were attached to this application at submission.</p>
                : <>
                    <p role="status" className="text-sm font-medium">{count} of 3 verified
                        {editable && count < 3 && " · Approval requires all three current documents."}</p>
                    <div className="grid gap-2 sm:grid-cols-3">
                        {order.map((kind) => {
                            const {label, icon: Icon} = kinds[kind];
                            const file = files.find((item) => item.kind === kind);
                            const active = selected === kind;
                            const needsFile = !file || ["rejected", "unavailable", "expired"].includes(file.status);
                            return <div key={kind} className={`min-w-0 space-y-2 rounded-xl border p-3 ${active ? "border-primary bg-primary/10" : "bg-background"}`}>
                                <span className="flex items-center gap-2 text-sm font-bold"><Icon className="h-4 w-4 shrink-0 text-primary"/>{label}</span>
                                <p className={`text-xs font-semibold ${needsFile ? "text-destructive" : file?.status === "verified" ? "text-emerald-600" : "text-muted-foreground"}`}>{file ? states[file.status] : "Missing"}</p>
                                {file?.reason && <p className="break-words text-sm">{file.reason}</p>}
                                {manager && file?.file_id && <>
                                    <p className="truncate text-xs text-muted-foreground" title={file.name ?? ""}>{file.name}</p>
                                    <Button type="button" size="sm" variant="outline" disabled={saving} aria-pressed={active}
                                        onClick={() => setSelected(active ? null : kind)}>{active ? "Hide preview" : "View document"}</Button>
                                </>}
                                {editable && needsFile && <Supply key={file?.current_id ?? kind} kind={kind} busy={saving}
                                    submit={(form) => {
                                        if (file) form.append("previous", file.current_id);
                                        void save(kind + "/supply", form, "Document uploaded for verification");
                                    }} />}
                            </div>;
                        })}
                    </div>
                    {manager && current?.file_id && <DocumentPreview key={current.file_id} file={current}
                        path={`${path}/${current.file_id}`} close={() => setSelected(null)}
                        canDecide={editable && current.status === "pending"} busy={saving}
                        decide={(decision, reason) => void save(current.file_id + "/decision", {decision, reason},
                            decision === "verified" ? "Document verified" : "Document returned to staff for correction")} />}
                </>}
        </section>
    );
}

function Supply({kind, busy, submit}: {kind: Kind; busy: boolean; submit: (body: FormData) => void}) {
    const [file, setFile] = useState<File>();
    const [type, setType] = useState("national_id");
    const [expiry, setExpiry] = useState("");
    const [permanent, setPermanent] = useState(false);
    const identity = kind === "identity";
    function send() {
        if (!file) return;
        const body = new FormData();
        body.append("file", file);
        if (identity) {
            body.append("identity_type", type);
            body.append("non_expiring", String(permanent));
            if (!permanent) body.append("expires_on", expiry);
        }
        submit(body);
    }
    return <fieldset disabled={busy} className="min-w-0 space-y-2 text-xs">
        {identity && <>
            <select aria-label="ID type" className="w-full rounded border bg-background p-2" value={type} onChange={(e) => setType(e.target.value)}>
                <option value="national_id">National ID</option><option value="passport">Passport</option>
            </select>
            <label className="block">Expiry date<input type="date" className="w-full rounded border bg-background p-2" disabled={permanent} value={expiry} onChange={(e) => setExpiry(e.target.value)} /></label>
            <label className="flex items-center gap-1"><input type="checkbox" checked={permanent} onChange={(e) => setPermanent(e.target.checked)} />No expiry date</label>
        </>}
        <input type="file" className="block w-full" aria-label={"Supply " + kinds[kind].label} accept=".pdf,.jpg,.jpeg,.png"
            onChange={(e) => setFile(e.target.files?.[0])} />
        <span className="block text-muted-foreground">PDF, JPG or PNG · 25 MB max</span>
        <Button type="button" size="sm" disabled={!file || (identity && !permanent && !expiry)} onClick={send}>Upload for review</Button>
    </fieldset>;
}

function DocumentPreview({file, path, close, canDecide, busy, decide}: {
    file: Attachment; path: string; close: () => void; canDecide: boolean; busy: boolean;
    decide: (decision: "verified" | "rejected", reason: string | null) => void;
}) {
    const [reason, setReason] = useState("");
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
                    <p className="text-xs text-muted-foreground">Attached {new Date(file.attached_at).toLocaleDateString("en-GB")}</p>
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
            {canDecide && (url || failed) && <div className="space-y-3 border-t p-3">
                <label className="block text-sm font-medium">Reason for returning this document
                    <textarea className="mt-1 block w-full rounded-lg border bg-background p-2" maxLength={1000}
                        value={reason} onChange={(event) => setReason(event.target.value)}
                        placeholder="Required for rejection. Explain what staff need to correct." />
                </label>
                <div className="flex flex-wrap gap-2">
                    <Button type="button" disabled={busy || !url || failed || !!reason.trim()} onClick={() => decide("verified", null)}>Verify {title}</Button>
                    <Button type="button" variant="destructive" disabled={busy || reason.trim().length < 3} onClick={() => decide("rejected", reason.trim())}>Reject document</Button>
                </div>
            </div>}
        </div>
    );
}
