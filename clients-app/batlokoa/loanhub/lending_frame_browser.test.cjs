'use strict';
// Pure synthetic request/response fixture contract; no sockets or real data.
const assert=require('node:assert/strict');
const {EventEmitter}=require('node:events');
const fs=require('node:fs');
const path=require('node:path');
const {createFixture}=require('./lending_frame_browser.cjs');
const build=process.argv[2],calls=[],assets=[],unexpected=[];
const fixture=createFixture(build,(res,status,body)=>{res.status=status;res.body=body},calls,assets,unexpected);
const origin='https://batlokoa.co.ls:10000',prefix='/api/v1/staff/lending/';
function request(route,method='GET',payload={},authorized=true){
 const req=new EventEmitter();
 req.method=method;req.headers={'x-csrf-token':fixture.proof,origin,'sec-fetch-site':'same-origin'};
 req.setEncoding=()=>{};req.destroy=()=>{throw Error('unexpected oversize')};
 const res={writeHead(status,headers){this.status=status;this.headers=headers},end(body){this.body=body}};
 const cookies={'__Host-batlokoa_staff_session':authorized?fixture.credential:'unlinked-synthetic',
                '__Host-batlokoa_staff_csrf':fixture.proof};
 assert(fixture.handle(req,res,route,cookies,origin));
 if(method==='POST'){req.emit('data',JSON.stringify(payload));req.emit('end')}
 return res;
}
const host=request('/__lending_frame_review__/');
assert.equal(host.status,200);
assert(host.body.includes('<iframe'));
for(const name of ['workspace.html','app.js','portfolio.js','administration.js','app.css']){
 const response=request(prefix+name);assert.equal(response.status,200);
 const file=path.resolve(build,'../gateway/backend/app/lending_ui',name==='workspace.html'?'index.html':name);
 assert(Buffer.isBuffer(response.body)&&response.body.equals(fs.readFileSync(file)));
 assert(response.headers['Content-Security-Policy'].includes("frame-ancestors 'self'"));
}
assert.equal(request(prefix+'dashboard-overview','POST',{}).body.access.write,false);
const clients=request(prefix+'clients','POST',{page:0,search:''}).body.rows;
assert.equal(clients.length,2);
assert.deepEqual(request(prefix+'client-loans','POST',{target:clients[0].id}).body.rows,[]);
assert.deepEqual(request(prefix+'documents','POST',{target:clients[0].id}).body.rows,[]);
const pending=request(prefix+'documents','POST',{target:clients[0].id});assert(fixture.hasPending());assert.equal(pending.status,undefined);
fixture.finish();assert.equal(pending.status,200);assert(!fixture.hasPending());
assert.equal(calls.length,5);assert.equal(assets.length,6);assert.deepEqual(unexpected,[]);
assert.equal(request(prefix+'clients','POST',{page:0,search:''},false).status,403);
assert.equal(unexpected.length,1);
console.log('Synthetic lending frame fixture: actual stage assets, read-only allowlist, independent synthetic cookie scope, delayed response, denial passed');
