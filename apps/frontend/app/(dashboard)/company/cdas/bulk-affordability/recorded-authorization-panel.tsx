"use client";
import {useState} from "react";
import {api} from "@/lib/api";
import {Button} from "@/components/ui/button";
import {getErrorMessage} from "@/utils/apiError";

export function RecordedAuthorizationPanel({draftId,items}:{draftId:string;items:{account_id:string;account_reference:string}[]}) {
  const [selected,setSelected]=useState<string[]>([]);
  const [method,setMethod]=useState("verbal");
  const [expiry,setExpiry]=useState("");
  const [confirmed,setConfirmed]=useState(false);
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState("");
  async function save(){
    setBusy(true);setMessage("");
    try {
      const r=await api.post<{recorded:number}>("/cdas/bulk-affordability/drafts/"+draftId+"/recorded-authorization",{
        account_ids:selected,method,expires_at:new Date(expiry+"T23:59:59+02:00").toISOString(),borrower_authorization_confirmed:confirmed
      });
      setMessage("Recorded authorization for "+r.data.recorded+" clients. Live execution remains subject to approved evidence policy.");
      setSelected([]);setConfirmed(false);
    } catch(e){setMessage(getErrorMessage(e,"Could not record authorization."));}
    finally{setBusy(false);}
  }
  return <section className="space-y-3 rounded-xl border bg-card p-4">
    <h3 className="font-semibold">Record batch authorization</h3>
    <p className="text-sm text-muted-foreground">Record actual verbal or written permission without uploading a document. This records authorization only; it does not unlock CDAS execution.</p>
    <div className="max-h-48 overflow-y-auto space-y-1">{items.map(i=><label key={i.account_id} className="flex gap-2 text-sm"><input type="checkbox" disabled={busy} checked={selected.includes(i.account_id)} onChange={e=>{setConfirmed(false);setSelected(prev=>e.target.checked?[...prev,i.account_id]:prev.filter(id=>id!==i.account_id));}}/>{i.account_reference}</label>)}</div>
    <label className="block text-sm">Authorization method<select className="block rounded-md border bg-background p-2" disabled={busy} value={method} onChange={e=>{setMethod(e.target.value);setConfirmed(false);}}><option value="verbal">Verbal</option><option value="written">Written</option></select></label>
    <label className="block text-sm">Expiry (Lesotho local date)<input type="date" className="block rounded-md border bg-background p-2" disabled={busy} value={expiry} onChange={e=>{setExpiry(e.target.value);setConfirmed(false);}}/></label>
    <label className="flex gap-2 text-sm"><input type="checkbox" disabled={busy||!selected.length} checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>I confirm each selected client expressly authorized this specific CDAS affordability check.</label>
    <Button disabled={busy||!selected.length||!expiry||!confirmed} onClick={save}>Record authorization ({selected.length})</Button>
    {message && <p role="status" className="text-sm">{message}</p>}
  </section>;
}
