"use client";
import {useEffect, useRef, useState} from "react";
import {api} from "@/lib/api";
import {Button} from "@/components/ui/button";
import {getErrorMessage} from "@/utils/apiError";

type Result = {account_id:string; account_reference:string; employee_number:string; status:string; affordability?:string; reference?:string};
type Snapshot = {items:Result[]; completed:number; environment:string; execution_enabled:boolean};

export function ResultsPanel({draftId, environment}: {draftId:string;environment:string}) {
  const path="/cdas/bulk-affordability/drafts/"+draftId;
  const [data,setData]=useState<Snapshot|null>(null);
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  const [selection,setSelection]=useState<string[]>([]);
  const [confirmed,setConfirmed]=useState(false);
  const [progress,setProgress]=useState("");
  const stop=useRef(false);
  useEffect(()=>{
    let active=true;
    api.get<Snapshot>(path+"/results").then(r=>{if(active)setData(r.data);})
      .catch(e=>{if(active)setError(getErrorMessage(e,"Failed to load results."));});
    return ()=>{active=false;stop.current=true;};
  },[path]);
  async function refresh(){
    const r=await api.get<Snapshot>(path+"/results");setData(r.data);return r.data;
  }
  async function run(){
    if(!confirmed||!data?.execution_enabled||busy)return;
    setBusy(true);setError("");stop.current=false;
    const ids=[...selection];
    try{
      for(let i=0;i<ids.length&&!stop.current;i++){
        setProgress("Processing "+(i+1)+" of "+ids.length);
        const r=await api.post<{status:string}>(path+"/clients/"+ids[i]+"/execute",{confirmed:true,environment});
        await refresh();
        if(r.data.status!=="completed"){setError("Batch paused: "+r.data.status+". Review the outcome before continuing.");break;}
        setSelection(prev=>prev.filter(id=>id!==ids[i]));
      }
    }catch(e){setError(getErrorMessage(e,"Batch paused. Refresh results before continuing."));}
    finally{setBusy(false);setConfirmed(false);setProgress("");}
  }
  async function download(){
    try{
      const r=await api.get<Blob>(path+"/summary.pdf",{responseType:"blob"});
      const url=URL.createObjectURL(r.data);
      const a=document.createElement("a");a.href=url;a.download="CDAS-bulk-"+draftId+".pdf";a.click();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
    }catch(e){setError(getErrorMessage(e,"PDF download failed."));}
  }
  return <section className="space-y-3 rounded-lg border p-4">
    <h4 className="font-semibold">Assessment results</h4>
    {error&&<p role="alert" className="text-destructive">{error}</p>}
    {data&&!data.execution_enabled&&<p className="text-sm text-muted-foreground">Live bulk execution is not enabled for this company.</p>}
    <div className="flex flex-wrap gap-2">
      <Button variant="outline" disabled={busy} onClick={()=>refresh().catch(e=>setError(getErrorMessage(e,"Refresh failed.")))}>Refresh results</Button>
      <Button variant="outline" disabled={!data||busy} onClick={download}>Download consolidated PDF</Button>
    </div>
    {data&&<>
      <p className="text-sm">{data.completed} of {data.items.length} completed. Pending or uncertain results are not zero affordability.</p>
      <div className="max-h-80 overflow-auto"><table className="w-full text-left text-sm"><thead><tr><th>Select</th><th>Client</th><th>Employee</th><th>Status</th><th>Affordability</th></tr></thead>
      <tbody>{data.items.map(r=><tr className="border-b" key={r.account_id}><td><input type="checkbox" aria-label={"Select "+r.account_reference} disabled={busy||!data.execution_enabled||r.status!=="pending"} checked={selection.includes(r.account_id)&&r.status==="pending"} onChange={e=>setSelection(prev=>e.target.checked?[...prev,r.account_id]:prev.filter(id=>id!==r.account_id))}/></td><td className="p-2">{r.account_reference}</td><td>{r.employee_number}</td><td>{r.status}</td><td>{r.status==="completed"?"M "+r.affordability:"—"}</td></tr>)}</tbody></table></div>
      {data.execution_enabled&&<><div className="flex flex-wrap gap-2"><Button variant="outline" disabled={busy} onClick={()=>setSelection(data.items.filter(r=>r.status==="pending").map(r=>r.account_id))}>Select pending</Button><Button variant="outline" disabled={busy} onClick={()=>setSelection([])}>Clear</Button></div>
      <label className="flex gap-2 text-sm"><input type="checkbox" checked={confirmed} disabled={busy} onChange={e=>setConfirmed(e.target.checked)}/>I confirm these {environment} assessments are authorized and consent has been reviewed.</label>
      <Button disabled={busy||!confirmed||!selection.length} onClick={run}>Run selected {environment} assessments ({selection.length})</Button>
      {busy&&<Button variant="outline" onClick={()=>{stop.current=true;setProgress("Stopping after current client…");}}>Pause after current client</Button>}
      <p role="status" className="text-sm">{progress}</p></>}
    </>}
  </section>;
}
