"use client";

import {useEffect, useState} from "react";
import {api} from "@/lib/api";
import {Button} from "@/components/ui/button";
import {getErrorMessage} from "@/utils/apiError";

type Event = {id: string; actor_user_id: string; created_at: string; evidence: {
  status: string; managed_file_id: string; expires_at: string; reason?: string;
}};
type EvidenceFile = {id: string; name: string};

export function ConsentPanel({draftId, accountId}: {draftId: string; accountId: string}) {
  const path = "/cdas/bulk-affordability/drafts/"+draftId+"/clients/"+accountId+"/consent";
  const [events, setEvents] = useState<Event[]>([]);
  const [files, setFiles] = useState<EvidenceFile[]>([]);
  const [fileId, setFileId] = useState("");
  const [expiry, setExpiry] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [ready, setReady] = useState(false);
  useEffect(() => {
    let active = true;
    Promise.all([api.get<{items: Event[]}>(path), api.get<{items: EvidenceFile[]}>(path+"/files")])
      .then(([history, evidence]) => {if(active){setEvents(history.data.items);setFiles(evidence.data.items);setReady(true);}})
      .catch(e => {if(active)setError(getErrorMessage(e,"Could not load consent evidence."));})
      .finally(() => {if(active)setBusy(false);});
    return () => {active=false;};
  }, [path]);
  async function mutate(review?: "approved"|"rejected") {
    setBusy(true);setError("");
    try {
      const result = review
        ? await api.post<Event>(path+"/review",{submission_id:events[0].id,decision:review,reason:reason.trim()})
        : await api.post<Event>(path,{managed_file_id:fileId,expires_at:new Date(expiry+"T23:59:59+02:00").toISOString(),borrower_authorization_confirmed:confirmed});
      setEvents(prev=>[result.data,...prev]);setConfirmed(false);setReason("");
    } catch(e) {setError(getErrorMessage(e,"Consent action failed."));}
    finally {setBusy(false);}
  }
  async function download(id:string) {
    setBusy(true);setError("");
    try {
      const result=await api.get<Blob>("/files/"+id+"/download",{responseType:"blob"});
      const url=URL.createObjectURL(result.data);
      const link=document.createElement("a");link.href=url;link.download=files.find(f=>f.id===id)?.name || "consent-evidence";link.click();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
    } catch(e){setError(getErrorMessage(e,"Could not download evidence."));}
    finally{setBusy(false);}
  }
  const latest=events[0];
  return <div className="space-y-3 rounded-lg border p-4">
    <h4 className="font-semibold">Consent evidence and review</h4>
    {error && <p role="alert" className="text-destructive">{error}</p>}
    {busy && <p role="status">Working…</p>}
    {ready && <>
      <p className="text-sm">Current status: {latest?.evidence.status || "Not submitted"}. Approval does not start a CDAS request.</p>
      <label className="block text-sm">Existing client evidence
        <select className="block w-full rounded-md border bg-background p-2" value={fileId} onChange={e=>setFileId(e.target.value)} disabled={busy}>
          <option value="">Select a scanned document</option>
          {files.map(f=><option key={f.id} value={f.id}>{f.name}</option>)}
        </select>
      </label>
      {!files.length && <p className="text-sm text-muted-foreground">No clean, borrower-linked evidence available. Add the signed consent document to the client evidence first.</p>}
      <Button variant="outline" disabled={busy||!fileId} onClick={()=>download(fileId)}>Download selected evidence</Button>
      <label className="block text-sm">Consent expiry (Lesotho local date)<input className="block rounded-md border bg-background p-2" type="date" value={expiry} onChange={e=>setExpiry(e.target.value)} /></label>
      <label className="flex gap-2 text-sm"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>I confirm the borrower has authorized this specific CDAS affordability assessment.</label>
      <Button disabled={busy||!fileId||!expiry||!confirmed} onClick={()=>mutate()}>Submit for independent review</Button>
      {latest?.evidence.status==="pending" && <div className="space-y-2 border-t pt-3">
        <Button variant="outline" disabled={busy} onClick={()=>download(latest.evidence.managed_file_id)}>Download submitted evidence</Button>
        <label className="block text-sm">Review reason<textarea className="block w-full rounded-md border bg-background p-2" value={reason} maxLength={500} onChange={e=>setReason(e.target.value)}/></label>
        <div className="flex flex-wrap gap-2"><Button disabled={busy||reason.trim().length<3} onClick={()=>mutate("approved")}>Approve</Button><Button variant="outline" disabled={busy||reason.trim().length<3} onClick={()=>mutate("rejected")}>Reject</Button></div>
        <p className="text-xs text-muted-foreground">The submitting user cannot review their own evidence.</p>
      </div>}
      <h5 className="font-semibold text-sm">Recent history</h5>
      <ul className="space-y-1 text-sm">{events.slice(0,25).map(e=><li key={e.id}>{e.evidence.status} · {new Date(e.created_at).toLocaleString()} · User {e.actor_user_id}{e.evidence.reason && " · "+e.evidence.reason}</li>)}</ul>
    </>}
  </div>;
}
