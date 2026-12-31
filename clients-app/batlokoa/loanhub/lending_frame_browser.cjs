/* Test-only browser fixture for the actual staged lending frame assets.
 * No provider, real sessions or customer records; existing private TLS/no
 * egress browser harness owns the server, browser and teardown. */
'use strict';
const assert = require('node:assert/strict');
const {randomBytes} = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const hostPath='/__lending_frame_review__/';
const prefix='/api/v1/staff/lending/';
const sessionName='__Host-batlokoa_staff_session';
const proofName='__Host-batlokoa_staff_csrf';
const originals={
  'workspace.html':'index.html', 'app.js':'app.js', 'portfolio.js':'portfolio.js',
  'administration.js':'administration.js', 'app.css':'app.css',
};
const client1={id:'11111111-1111-4111-8111-111111111111',account_reference:'FRAME-CLIENT-ONE',
  full_name:'Synthetic Frame One',status:'active'};
const client2={id:'22222222-2222-4222-8222-222222222222',account_reference:'FRAME-CLIENT-TWO',
  full_name:'Synthetic Frame Two',status:'active'};
const access={role:'LOAN_OFFICER',wide:false,write:false,cash:false,lender:true,
  analyst:false,voter:false,finance:false,cashier:false,configure:false,verify_kyc:false};

function createFixture(build,json,apiCalls,staticCalls,unexpected) {
  const root=path.resolve(build,'../gateway/backend/app/lending_ui');
  const credential=randomBytes(32).toString('base64url');
  const proof=randomBytes(32).toString('base64url');
  let documentCalls=0, delayed=null;
  function asset(res,name,content) {
    const type=name.endsWith('.html')?'text/html; charset=utf-8':
      name.endsWith('.css')?'text/css':'application/javascript';
    res.writeHead(200,{'Content-Type':type,'Cache-Control':'no-store',
      'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer',
      'Content-Security-Policy':"default-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'; object-src 'none'"});
    res.end(content);
  }
  function reject(res) {
    unexpected.push('unexpected synthetic lending frame request');
    json(res,403,{code:'DENIED'});
  }
  function handle(req,res,route,cookies,origin) {
    if(route===hostPath && req.method==='GET'){
      staticCalls.push(route);
      asset(res,'host.html','<!doctype html><html lang="en"><title>Synthetic lending frame review</title>'+
        '<iframe id="review" title="Synthetic staff workspace" width="1200" height="900" src="'+
        prefix+'workspace.html"></iframe></html>');
      return true;
    }
    if(!route.startsWith(prefix))return false;
    const op=route.slice(prefix.length);
    if(req.method==='GET'&&Object.hasOwn(originals,op)){
      staticCalls.push(route);
      asset(res,op,fs.readFileSync(path.join(root,originals[op])));
      return true;
    }
    apiCalls.push([req.method,route]);
    if(req.method!=='POST'||!['dashboard-overview','clients','client-loans','documents'].includes(op)||
       cookies[sessionName]!==credential||cookies[proofName]!==proof||
       req.headers['x-csrf-token']!==proof||req.headers.origin!==origin||
       req.headers['sec-fetch-site']!=='same-origin'){
      reject(res);return true;
    }
    let raw='';
    req.setEncoding('utf8');
    req.on('data',chunk=>{
      raw+=chunk;
      if(raw.length>4096)req.destroy();
    });
    req.on('end',()=>{
      try {
        const data=JSON.parse(raw);
        if(op==='dashboard-overview'){
          assert.deepEqual(data,{});
          return json(res,200,{access,book:{items:[],date:'2027-01-01'},
            'branch-directory':[],'staff-coverage':null,
            'application-summary':{counts:{},at_limit:false},
            'committee-summary':{counts:{},at_limit:false}});
        }
        if(op==='clients'){
          assert.deepEqual(data,{page:0,search:''});
          return json(res,200,{rows:[client1,client2],at_limit:false});
        }
        assert.deepEqual(data,{target:client1.id});
        if(op==='client-loans')return json(res,200,{rows:[]});
        if(++documentCalls===1)return json(res,200,{rows:[]});
        assert.equal(documentCalls,2);
        assert.equal(delayed,null);
        delayed=()=>{delayed=null;json(res,200,{rows:[]});};
      } catch(_){reject(res);}
    });
    return true;
  }
  return {handle,credential,proof,hasPending:()=>delayed!==null,
    finish:()=>{assert(delayed);delayed();}};
}

// Watch the actual iframe fetch promise, not top-level DevTools network events:
// a child frame can drop an unread response after the scope check, so a body
// loadingFinished event is not guaranteed. Preserve the native promise and
// request unchanged; the browser must still receive a successful response.
function observeDocumentResponse(frame,limit=Infinity){
  const context=frame.contentWindow,nativeFetch=context.fetch;
  const result={requested:0,settled:0,status:null};
  context.__lendingFrameResponseReview=result;
  context.fetch=function(...args){
    const pending=Reflect.apply(nativeFetch,context,args);
    if(args[0]==='./documents'&&result.requested<limit){
      result.requested++;
      pending.then(response=>{
        result.status=response.status;result.settled++;
      },()=>{result.settled++;});
    }
    return pending;
  };
  return true;
}

async function review(fixture,{socket,navigation,evaluate,until,cookie,apiCalls,staticCalls,unexpected,sleep}){
  // The iframe uses the actual HTML/CSS/JS module and normal host menu event,
  // not a substitute implementation. Only synthetic route responses are mocked.
  await cookie(socket,sessionName,fixture.credential,true);
  await cookie(socket,proofName,fixture.proof,false);
  const initial=apiCalls.length;
  await navigation(socket,hostPath);
  const frame='document.getElementById("review")';
  const doc=frame+'.contentDocument';
  const contains=async label=>await evaluate(socket,
      '('+doc+'?.body?.innerText||"").includes('+JSON.stringify(label)+')');
  const waitText=label=>until(()=>contains(label),'frame rendered '+label);
  const click=async selector=>{
    assert(await evaluate(socket,'(()=>{const e='+doc+'.querySelector('+JSON.stringify(selector)+
      ');if(!e||e.disabled)return false;e.click();return true})()'));
  };
  const button=async label=>{
    assert(await evaluate(socket,'(()=>{const e=Array.from('+doc+
      '.querySelectorAll("article button")).find(x=>x.textContent.trim()==='+JSON.stringify(label)+
      ');if(!e||e.disabled)return false;e.click();return true})()'));
  };
  await waitText('Read only');
  assert(await evaluate(socket,'(()=>{const f='+frame+
    ';f.dataset.destination="clients";f.dispatchEvent(new Event("batlokoa-navigate"));return true})()'));
  await waitText(client1.account_reference);
  await waitText(client2.account_reference);
  await click('#records tbody tr:first-child button');
  await waitText(client1.full_name);
  await button('Client loans');
  await waitText('No loans on this account.');
  await click('#close');
  await click('#records tbody tr:first-child button');
  await button('Documents');
  await waitText('No validated documents available.');
  await click('#close');
  await click('#records tbody tr:first-child button');
  assert(await evaluate(socket,'('+observeDocumentResponse.toString()+')('+frame+')'));
  await button('Documents');
  await until(()=>fixture.hasPending(),'delayed synthetic document metadata');
  await click('#close');
  await click('#records tbody tr:nth-child(2) button');
  await waitText(client2.full_name);
  // The response must actually reach the iframe before we assert that the
  // old dialog did not change the new one. No application body read is forced.
  const observed=()=>evaluate(socket,frame+'.contentWindow.__lendingFrameResponseReview');
  assert.deepEqual(await observed(),{requested:1,settled:0,status:null});
  fixture.finish();
  await until(async()=>(await observed()).settled===1,'delayed frame fetch settled');
  assert.deepEqual(await observed(),{requested:1,settled:1,status:200});
  await sleep(250);
  assert(await evaluate(socket,doc+'.querySelector("dialog").open && '+
    doc+'.querySelector("dialog h2").textContent === '+JSON.stringify(client2.full_name)));
  assert(!await contains('No validated documents available.'));
  assert(!await contains('Upload confidential file'));
  const beforeChange=apiCalls.length;
  await cookie(socket,sessionName,'replacement-synthetic-session',true);
  await cookie(socket,proofName,'replacement-synthetic-proof',false);
  await waitText('Sign in again through Staff home');
  assert(!await contains(client1.account_reference)&&!await contains(client2.account_reference));
  assert(!await contains(client1.full_name)&&!await contains(client2.full_name));
  assert(await evaluate(socket,doc+'.querySelector("#records").children.length === 0 && '+
    doc+'.querySelector("article").children.length === 0 && !'+doc+'.querySelector("dialog").open'));
  assert.equal(apiCalls.length,beforeChange);
  assert(await evaluate(socket,'(()=>{const f='+frame+
    ';f.dispatchEvent(new Event("batlokoa-refresh"));return true})()'));
  await sleep(300);
  assert.equal(apiCalls.length,beforeChange);
  assert.deepEqual(apiCalls.slice(initial),[
    ['POST',prefix+'dashboard-overview'],['POST',prefix+'clients'],
    ['POST',prefix+'client-loans'],['POST',prefix+'documents'],['POST',prefix+'documents'],
  ]);
  assert(Object.keys(originals).every(asset=>staticCalls.includes(prefix+asset)));
  assert.deepEqual(unexpected,[]);
  console.log('Actual staged lending frame: read-only loan/document metadata, close/switch dismissal, idle proof replacement and no rebind passed against synthetic fixture');
}
// The ordinary compiled Flutter shell opens the real same-origin iframe;
// only the upstream LoanHub HTTP transport in the Python fixture is mocked.
async function reviewPersistentLending({socket,navigation,evaluate,until,cookie,apiCalls,
    staticCalls,unexpected,sleep,clickLabel,waitLabel,noLabels,supplied,credential,proof}){
  const firstRef='SYNTHETIC-LENDING-ONE',secondRef='SYNTHETIC-LENDING-TWO';
  const firstName='Synthetic Lending One',secondName='Synthetic Lending Two';
  const loan='SYNTHETIC-LOAN-READ',documentRef='SYNTHETIC-DOC-METADATA';
  const hidden=['FOREIGN-SYNTHETIC-NEVER-DISPLAY','SYNTHETIC-PROVIDER-ONLY'];
  const privateLabels=[firstRef,secondRef,firstName,secondName,loan,documentRef,...hidden];
  // Flutter platform views can live under a shadow root. Search the real
  // rendered page for this explicitly titled iframe, never create one here.
  const frame=`(()=>{const roots=[document];while(roots.length){
    const root=roots.pop(),f=root.querySelector('iframe[title="Loan management"]');
    if(f)return f;for(const node of root.querySelectorAll('*'))if(node.shadowRoot)roots.push(node.shadowRoot);
  }return null})()`;
  const doc='('+frame+')?.contentDocument';
  const contains=label=>evaluate(socket,'(('+doc+')?.body?.innerText||"").includes('+JSON.stringify(label)+')');
  const waitText=label=>until(()=>contains(label),'persistent frame rendered '+label);
  const absent=async(labels)=>{for(const label of labels)assert(!await contains(label),'Unexpected private/control label '+label);};
  const click=async selector=>assert(await evaluate(socket,'(()=>{const e=('+doc+').querySelector('+
    JSON.stringify(selector)+');if(!e||e.disabled)return false;e.click();return true})()'));
  const button=async label=>assert(await evaluate(socket,'(()=>{const e=Array.from(('+doc+
    ').querySelectorAll("article button,#toolbar button")).find(x=>x.textContent.trim()==='+
    JSON.stringify(label)+');if(!e||e.disabled)return false;e.click();return true})()'));
  const dialogTitle=()=>evaluate(socket,'('+doc+')?.querySelector("dialog h2")?.textContent');
  const openClient=async index=>click('#records tbody tr:nth-child('+index+') button');
  const search=async()=>{assert(await evaluate(socket,'(()=>{const e=('+doc+
    ').querySelector("#toolbar input[type=search]");if(!e)return false;e.value="fixture-failure";return true})()'));
    await button('Find client');};
  const setPair=async(s,p)=>{await cookie(socket,sessionName,s,true);await cookie(socket,proofName,p,false);};

  await navigation(socket,'/');
  await waitLabel(socket,'Employee sign in');
  await noLabels(socket,privateLabels);
  assert(!await evaluate(socket,'!!('+frame+')'));
  await setPair(supplied.foreign,supplied.foreignProof);
  await navigation(socket,'/');
  await waitLabel(socket,'Employee sign in');
  await noLabels(socket,['Employee workspace',...privateLabels]);
  assert(!await evaluate(socket,'!!('+frame+')'));

  await setPair(credential,proof);
  await navigation(socket,'/');
  await waitLabel(socket,'Employee workspace');
  const visible=await evaluate(socket,'document.cookie');
  assert(!visible.includes(sessionName)&&!visible.includes(credential)&&visible.includes(proofName+'='));
  // Use the ordinary Flutter quick action and navigation control. Do not
  // create a fixture iframe or inject a host navigation event.
  await clickLabel(socket,'Loan management');
  await waitText('Read only');
  assert(await evaluate(socket,'('+frame+')?.getAttribute("src")==="'+prefix+'workspace.html"'));
  await waitText('Synthetic Lending Branch');
  await absent(hidden);
  await clickLabel(socket,'Loan clients');
  await waitText(firstRef);
  await waitText(secondRef);
  await absent(['Register client',...hidden]);

  await openClient(1);
  await waitText(firstName);
  await button('KYC status');
  await until(async()=>await dialogTitle()==='KYC · '+firstName,'read-only KYC dialog');
  await waitText('Read only. Contact an authorised manager for changes.');
  await absent(['Record verification','Issue activation code',...hidden]);
  await click('#close');
  await openClient(1);
  await button('Client loans');
  await until(async()=>await dialogTitle()==='Loans · '+firstName,'scoped client-loan dialog');
  await waitText(loan);
  await waitText('120.01');
  await click('article tbody tr:first-child button');
  await waitText('Current repayment schedule');
  await waitText('2027-01-23');
  await absent(['999.99','2026-01-01','Record repayment','Disburse','Change date',...hidden]);
  await click('#close');
  await openClient(1);
  await button('Documents');
  await until(async()=>await dialogTitle()==='Documents · '+firstName,'scoped document metadata dialog');
  await waitText(documentRef);
  await absent(['Upload confidential file',...hidden]);
  await click('#close');

  // The real upstream profile request waits in its synthetic transport
  // until the second client's read begins. Observe only the first native
  // fetch's settlement without forcing its body to be consumed.
  await openClient(1);
  assert(await evaluate(socket,'('+observeDocumentResponse.toString()+')('+frame+',1)'));
  await button('Documents');
  const observed=()=>evaluate(socket,'('+frame+').contentWindow.__lendingFrameResponseReview');
  await until(async()=>(await observed()).requested===1,'first delayed native document request');
  assert.deepEqual(await observed(),{requested:1,settled:0,status:null});
  await click('#close');
  await openClient(2);
  await until(async()=>await dialogTitle()===secondName,'second client dialog');
  await button('Documents');
  await until(async()=>await dialogTitle()==='Documents · '+secondName,'second client documents');
  await waitText('No validated documents available.');
  await until(async()=>(await observed()).settled===1,'first real ASGI response settled');
  assert.deepEqual(await observed(),{requested:1,settled:1,status:200});
  await sleep(250);
  assert.equal(await dialogTitle(),'Documents · '+secondName);
  await absent([documentRef,'Upload confidential file',...hidden]);
  await click('#close');

  // A provider-shaped out-of-branch result is rejected inside the real
  // gateway; no stale directory row or foreign marker survives the failed
  // view. Reopen and repeat the search to get the correct fixture rows.
  await search();
  await waitText('Access denied for this role, branch or session.');
  await absent([firstRef,secondRef,...hidden]);
  await clickLabel(socket,'Loan clients');
  await waitText(firstRef);
  await search();
  await waitText(secondRef);
  await absent(hidden);

  // Another tab changes the cookie pair while actual private rows are on
  // screen. The host must dispose the iframe or its private DOM; no request
  // may rebind the original screen to this different account.
  const beforeChange=apiCalls.length;
  await setPair(supplied.foreign,supplied.foreignProof);
  await waitLabel(socket,'Employee sign in');
  await waitLabel(socket,'Your staff session changed');
  await noLabels(socket,privateLabels);
  await until(async()=>!await evaluate(socket,'!!(('+frame+')?.getAttribute("src"))'),
    'old lending frame disposed or source cleared');
  await absent(privateLabels);
  assert.equal(apiCalls.length,beforeChange);
  await setPair(credential,proof);
  await navigation(socket,'/');
  // The app intentionally remembers the Loans tab. Confirm the fresh
  // authenticated frame (rather than waiting for the unmounted Home label),
  // then exercise sign-out while that private frame is still open.
  await waitLabel(socket,'Sign out');
  await waitLabel(socket,'Loan clients');
  await waitText('Read only');
  await waitText('Synthetic Lending Branch');
  await absent(hidden);
  assert(await evaluate(socket,'('+frame+')?.getAttribute("src")==="'+prefix+'workspace.html"'));
  await clickLabel(socket,'Sign out');
  await waitLabel(socket,'Employee sign in');
  await noLabels(socket,privateLabels);
  await absent(privateLabels);
  await setPair(credential,proof);
  await navigation(socket,'/');
  await waitLabel(socket,'Employee sign in');
  await noLabels(socket,['Employee workspace',...privateLabels]);
  assert(!await evaluate(socket,'!!(('+frame+')?.getAttribute("src"))'));
  assert(Object.keys(originals).every(asset=>staticCalls.includes(prefix+asset)));
  assert.equal(apiCalls.filter(([m,p])=>m==='POST'&&p==='/api/v1/staff/logout').length,1);
  assert.deepEqual(unexpected,[]);
  console.log('Compiled Flutter lending workspace through real persistent gateway: scope, KYC, cent-precise schedule, document metadata/switch, foreign branch denial/retry, idle replacement and logout/replay passed');
}

module.exports={createFixture,observeDocumentResponse,review,reviewPersistentLending};
