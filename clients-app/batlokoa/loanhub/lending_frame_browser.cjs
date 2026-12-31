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
  await button('Documents');
  await until(()=>fixture.hasPending(),'delayed synthetic document metadata');
  await click('#close');
  await click('#records tbody tr:nth-child(2) button');
  await waitText(client2.full_name);
  // Wait for the actual delayed browser response, rather than just checking
  // the DOM before its network result arrived.
  let responseId,done=false;
  socket.on('Network.responseReceived',event=>{
    if(event.response.url.endsWith(prefix+'documents'))responseId=event.requestId;
  });
  socket.on('Network.loadingFinished',event=>{
    if(responseId&&event.requestId===responseId)done=true;
  });
  fixture.finish();
  await until(()=>done,'delayed frame response delivered to browser');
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
module.exports={createFixture,review};
