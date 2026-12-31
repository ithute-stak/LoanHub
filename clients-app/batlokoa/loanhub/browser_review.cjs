/* Disposable compiled Flutter browser smoke. Either the standalone synthetic
 * fixture or the real persistent ASGI review supplies responses on loopback
 * HTTPS, in a no-egress CI namespace. Never part of the packaged gateway. */
'use strict';
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {randomBytes} = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const https = require('node:https');
const {setTimeout: sleep} = require('node:timers/promises');
const lendingFrame = require('./lending_frame_browser.cjs');

const build = path.resolve(process.argv[2]), chromePath = process.argv[3];
const home = process.env.HOME;
assert(process.env.GITHUB_ACTIONS === 'true' && home && fs.existsSync(path.join(home,'tls/server.pem')));
const payroll = process.argv[4] === '--payroll-gateway';
const staff = process.argv[4] === '--staff-gateway';
const staffLending = process.argv[4] === '--staff-lending-gateway';
const oidc = process.argv[4] === '--oidc-gateway';
const fixtureIssuer = 'https://auth.ithute.co.ls';
const stateName = '__Host-batlokoa_login_state';
const sessionName = (payroll || staff || staffLending) ? '__Host-batlokoa_staff_session' : '__Host-batlokoa_session';
const csrfName = (payroll || staff || staffLending) ? '__Host-batlokoa_staff_csrf' : '__Host-batlokoa_csrf';
const persistent = process.argv[4] === '--persistent-gateway' || payroll || staff || staffLending || oidc;
assert(process.argv.length === (persistent ? 5 : 4));
// Only synthetic opaque credentials, passed on stdin rather than the command
// line or disk. The Python test verifies their real database lifecycle.
const supplied = persistent ? JSON.parse(fs.readFileSync(0,'utf8')) : null;
if (oidc) {
  assert(Object.keys(supplied).length===0, 'OIDC browser must begin with no supplied cookies');
} else if (persistent) {
  assert(Object.keys(supplied).sort().join() === 'credential,foreign,foreignProof,proof');
  assert(Object.values(supplied).every(value => typeof value === 'string' && /^[A-Za-z0-9_-]{32,256}$/.test(value)));
  assert(new Set(Object.values(supplied)).size === 4);
}
const proof = persistent && !oidc ? supplied.proof : randomBytes(32).toString('base64url');
const credential = persistent && !oidc ? supplied.credential : randomBytes(48).toString('base64url');
const reference = 'SYNTHETIC-PORTFOLIO-REVIEW';
const apiCalls = [], staticCalls = [], unexpected = [];
let origin, revoked = false, browser, browserSocket, pageSocket;
const chromeErrors=[], pageErrors=[], responseErrors=[];
const lendingFrameFixture = !persistent ? lendingFrame.createFixture(build,json,apiCalls,staticCalls,unexpected) : null;

function json(res, status, body, headers = {}) {
  res.writeHead(status, {'Content-Type':'application/json','Cache-Control':'no-store',...headers});
  res.end(JSON.stringify(body));
}
const mime = {'.html':'text/html; charset=utf-8','.js':'application/javascript',
  '.mjs':'application/javascript','.json':'application/json','.wasm':'application/wasm',
  '.webp':'image/webp','.png':'image/png','.svg':'image/svg+xml','.ico':'image/x-icon',
  '.css':'text/css','.woff2':'font/woff2','.ttf':'font/ttf','.otf':'font/otf'};
const server = https.createServer({
  key: fs.readFileSync(path.join(home,'tls/server.key')),
  cert: fs.readFileSync(path.join(home,'tls/server.pem')),
}, (req,res) => {
  try {
    const url = new URL(req.url, origin);
    if (req.headers.host !== new URL(origin).host || url.origin !== origin) {
      unexpected.push('invalid host');
      return json(res,403,{code:'FORBIDDEN'});
    }
    const route = url.pathname;
    const cookies = Object.fromEntries((req.headers.cookie || '').split(';').filter(Boolean)
      .map(part => part.trim().split('=')));
    if (lendingFrameFixture?.handle(req,res,route,cookies,origin)) return;
    if (route.startsWith('/api/')) {
      apiCalls.push([req.method,route]);
      if (req.method === 'GET' && route === '/api/v1/staff/session') {
        return json(res,401,{code:'SIGN_IN'});
      }
      const authorized = !revoked && cookies[sessionName] === credential;
      if (req.method === 'GET' && route === '/api/v1/me/portal') {
        if (!cookies[sessionName] || revoked) return json(res,401,{code:'SIGN_IN'});
        if (!authorized) return json(res,403,{code:'FORBIDDEN'});
        return json(res,200,{agreements:[],product:null,
          applications:[], loans:[{reference,balance_minor:12001,status:'active',
          schedule:[{number:1,due:'2027-01-23',due_minor:12001,paid_minor:0,status:'pending'}]}],
          agreement_documents_available:false,expires_in:300,csrf:proof});
      }
      if (req.method === 'POST' && route === '/api/v1/auth/logout') {
        if (!authorized || cookies[csrfName] !== proof || req.headers['x-csrf-token'] !== proof ||
            req.headers.origin !== origin || req.headers['sec-fetch-site'] !== 'same-origin') {
          unexpected.push('logout proof rejected');
          return json(res,403,{code:'FORBIDDEN'});
        }
        revoked = true;
        return json(res,200,{logged_out:true},{'Set-Cookie':[
          sessionName+'=; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=0',
          csrfName+'=; Path=/; Secure; SameSite=Strict; Max-Age=0']});
      }
      unexpected.push('Unexpected API: '+req.method+' '+route);
      return json(res,503,{code:'DISABLED'});
    }
    if (req.method !== 'GET' && req.method !== 'HEAD') {
      unexpected.push('Unexpected static method'); return json(res,405,{code:'DENIED'});
    }
    const app = route.startsWith('/__picker_review__/') ? 'picker-review' :
      route.startsWith('/borrower/') ? 'borrower' : 'company';
    const root = path.join(build,app);
    const relative = decodeURIComponent(app === 'picker-review' ? route.slice('/__picker_review__/'.length)
      : app === 'borrower' ? route.slice('/borrower/'.length) : route.slice(1));
    const file = path.resolve(root,relative || 'index.html');
    if (!file.startsWith(root+path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
      res.writeHead(404); return res.end();
    }
    staticCalls.push(route);
    res.writeHead(200,{'Content-Type':mime[path.extname(file)] || 'application/octet-stream',
      'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY',
      'Referrer-Policy':'no-referrer','Permissions-Policy':'camera=(), microphone=(), geolocation=()'});
    if (req.method === 'HEAD') return res.end();
    fs.createReadStream(file).pipe(res);
  } catch (_) { unexpected.push('fixture request rejected'); json(res,400,{code:'DENIED'}); }
});

class CDP {
  constructor(url) {
    this.socket = new WebSocket(url);
    this.sequence = 0; this.pending = new Map(); this.listeners = new Map();
    this.opened = new Promise((resolve,reject) => {
      this.socket.addEventListener('open',resolve,{once:true});
      this.socket.addEventListener('error',() => reject(new Error('Local DevTools connection failed')),{once:true});
    });
    this.socket.addEventListener('message',event => {
      const msg = JSON.parse(event.data);
      if (msg.id) {
        const item = this.pending.get(msg.id);
        if (!item) return;
        clearTimeout(item.timer); this.pending.delete(msg.id);
        if (msg.error) item.reject(new Error('DevTools '+item.method+': '+msg.error.message));
        else item.resolve(msg.result);
      } else if (msg.method) {
        for (const listener of this.listeners.get(msg.method)||[]) listener(msg.params);
      }
    });
  }
  on(method, listener) {
    const list = this.listeners.get(method)||[];
    list.push(listener); this.listeners.set(method,list);
  }
  async send(method,params={}) {
    await this.opened;
    const id=++this.sequence;
    return new Promise((resolve,reject) => {
      const timer=setTimeout(() => { this.pending.delete(id); reject(new Error('DevTools timeout: '+method)); },15000);
      this.pending.set(id,{resolve,reject,timer,method});
      this.socket.send(JSON.stringify({id,method,params}));
    });
  }
  close() { this.socket.close(); }
}
async function until(action, description, seconds=45) {
  const deadline=Date.now()+seconds*1000;
  let last;
  while (Date.now()<deadline) {
    last=await action();
    if (last) return last;
    await sleep(250);
  }
  throw new Error('Timed out waiting for '+description);
}
function evaluate(socket, expression) {
  return socket.send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true}).then(r => {
    assert(!r.exceptionDetails,'Rendered page evaluation failed');
    return r.result.value;
  });
}
async function navigation(socket, route) {
  const full=origin+route;
  const result=await socket.send('Page.navigate',{url:full});
  assert(!result.errorText,'Local TLS navigation failed: '+result.errorText);
  assert(result.loaderId,'Navigation did not create a new document');
  await until(async () => {
    const frame=(await socket.send('Page.getFrameTree')).frameTree.frame;
    return frame.loaderId === result.loaderId && await evaluate(socket,
      'location.href === '+JSON.stringify(full)+' && document.readyState !== "loading" && window.isSecureContext');
  }, 'trusted HTTPS document');
}
// Flutter exposes its accessibility activation placeholder when web semantics
// are not active. Search composed trees rather than relying on canvas pixels.
const findPlaceholder = `(() => {
  const search = root => {
    for (const e of root.querySelectorAll('*')) {
      if (e.localName === 'flt-semantics-placeholder' || e.getAttribute('aria-label') === 'Enable accessibility') {
        const r=e.getBoundingClientRect();
        // Flutter's accessibility activation may be visually hidden. The
        // same semantic button supports keyboard/click activation.
        e.focus(); e.click();
        return {found:true,x:r.left+r.width/2,y:r.top+r.height/2};
      }
      if (e.shadowRoot) { const result=search(e.shadowRoot); if (result) return result; }
    }
    return null;
  };
  return search(document);
})()`;
async function clickPoint(socket, {x,y}) {
  await socket.send('Input.dispatchMouseEvent',{type:'mousePressed',x,y,button:'left',clickCount:1});
  await socket.send('Input.dispatchMouseEvent',{type:'mouseReleased',x,y,button:'left',clickCount:1});
}
async function tree(socket) {
  const result=await socket.send('Accessibility.getFullAXTree');
  return result.nodes.filter(n => !n.ignored);
}
async function waitLabel(socket,label) {
  let lastActivation=0;
  return until(async () => {
    const nodes=await tree(socket);
    const found=nodes.find(n => String(n.name?.value||'').includes(label));
    if (found) return found;
    if (Date.now()-lastActivation>2000) {
      const point=await evaluate(socket,findPlaceholder);
      if (point?.found) {
        lastActivation=Date.now();
        // First give the accessible button's normal click time to activate.
        await sleep(300);
        const after=(await tree(socket)).find(n=>String(n.name?.value||'').includes(label));
        if(after) return after;
        if (point.x>=0 && point.y>=0) await clickPoint(socket,point);
        else {
          await socket.send('Input.dispatchKeyEvent',{type:'keyDown',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
          await socket.send('Input.dispatchKeyEvent',{type:'keyUp',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
        }
      }
    }
    return false;
  },'rendered Flutter label '+label);
}
async function noLabels(socket, labels) {
  const text=(await tree(socket)).map(n => n.name?.value||'').join('\n');
  for (const label of labels) assert(!text.includes(label),'Unexpected visible label: '+label);
}
async function clickLabel(socket,label) {
  const found=await waitLabel(socket,label);
  const candidate=(await tree(socket)).find(n=>n.role?.value==='button' && n.name?.value===label && n.backendDOMNodeId)||found;
  await clickNode(socket,candidate);
}
async function clickNode(socket,candidate) {
  assert(candidate.backendDOMNodeId,'Rendered control lacks DOM node');
  let point;
  try {
    const model=(await socket.send('DOM.getBoxModel',{backendNodeId:candidate.backendDOMNodeId})).model;
    const q=model.border;
    point={x:(q[0]+q[2]+q[4]+q[6])/4,y:(q[1]+q[3]+q[5]+q[7])/4};
  } catch (_) {
    const {object}=await socket.send('DOM.resolveNode',{backendNodeId:candidate.backendDOMNodeId});
    const result=await socket.send('Runtime.callFunctionOn',{
      objectId:object.objectId,returnByValue:true,
      functionDeclaration:'function(){const e=this.nodeType===1?this:this.parentElement; const r=e.getBoundingClientRect(); return {x:r.left+r.width/2,y:r.top+r.height/2};}'});
    point=result.result.value;
  }
  assert(point && Number.isFinite(point.x) && Number.isFinite(point.y),'Invalid rendered button position');
  await clickPoint(socket,point);
}
async function clickButton(socket,label) {
  const candidate=await until(async()=> (await tree(socket)).find(n=>
    n.backendDOMNodeId && n.role?.value==='button' && n.name?.value===label &&
    !(n.properties||[]).some(p=>p.name==='disabled'&&p.value?.value===true)),
    'enabled rendered button '+label,15);
  await clickNode(socket,candidate);
}
const activeEditor = `(() => {
  let node=document.activeElement;
  while(node?.shadowRoot?.activeElement) node=node.shadowRoot.activeElement;
  return node && /^(INPUT|TEXTAREA)$/.test(node.tagName) ? node.value : null;
})()`;

// Enter data using the real rendered Flutter text field and CDP keyboard
// events, never by invoking Dart methods or modifying the request payload.
async function enterField(socket,label,value) {
  const field=()=>tree(socket).then(nodes=>nodes.find(n=>
    n.backendDOMNodeId && ['textbox','spinbutton'].includes(n.role?.value) &&
    [n.name?.value,n.description?.value].some(text=>String(text||'').includes(label))));
  const candidate=await until(field,'editable Flutter field '+label);
  // Flutter swaps native editing elements when focus changes. Wait for
  // the field's semantic value to agree with the new editor, not merely
  // for some previous text editor to remain focused.
  await clickNode(socket,candidate);
  await sleep(250);
  await until(async()=> {
    const current=await field(), editor=await evaluate(socket,activeEditor);
    return editor!==null && editor===String(current?.value?.value??'');
  },'browser editor for '+label,10);
  await socket.send('Input.dispatchKeyEvent',{type:'keyDown',key:'a',code:'KeyA',windowsVirtualKeyCode:65,modifiers:2});
  await socket.send('Input.dispatchKeyEvent',{type:'keyUp',key:'a',code:'KeyA',windowsVirtualKeyCode:65,modifiers:2});
  await socket.send('Input.insertText',{text:value});
  await until(async()=> {
    const current=await field();
    return (await evaluate(socket,activeEditor))===value &&
      String(current?.value?.value??'')===value;
  },'Flutter accepted synthetic value for '+label,10);
  // Let the framework process the edit before moving to the next field.
  await sleep(150);
}
async function cookie(socket,name,value,httpOnly) {
  const result=await socket.send('Network.setCookie',{name,value,url:origin+'/',path:'/',
    secure:true,httpOnly,sameSite:'Strict'});
  assert(result.success,'Could not install synthetic secure cookie');
}

// Real browser file-input and arrayBuffer implementation, on a separate
// test-only page generated offline. Only these generated fixtures may be
// supplied via the DevTools file chooser. No data leaves the local picker.
async function pickerReview(socket) {
  const root=path.join(build,'picker-review');
  assert(fs.existsSync(path.join(root,'index.html')),'Missing test-only picker build');
  const pdf=path.join(home,'synthetic-picker.pdf');
  const invalid=path.join(home,'synthetic-picker-invalid.pdf');
  fs.writeFileSync(pdf,'%PDF-1.4\nSYNTHETIC PICKER ONLY\n%%EOF',{mode:0o600});
  fs.writeFileSync(invalid,'SYNTHETIC NOT A PDF',{mode:0o600});
  const callsBefore=apiCalls.length;
  const events=[];
  socket.on('Page.fileChooserOpened',event=>events.push(event));
  await socket.send('Page.setInterceptFileChooserDialog',{enabled:true});
  try {
    await navigation(socket,'/__picker_review__/');
    const status=()=>evaluate(socket,'document.getElementById("picker-status")?.textContent');
    await until(async()=> (await status())==='ready','real picker test page');
    async function select(file, expected) {
      await clickLabel(socket,'Choose fixture document');
      const opened=await until(()=>events.shift(),'browser file chooser',10);
      assert(opened.backendNodeId,'File chooser input not identified');
      await socket.send('DOM.setFileInputFiles',{files:[file],backendNodeId:opened.backendNodeId});
      await until(async()=> (await status())===expected,'picker '+expected,15);
      assert.equal(await evaluate(socket,'document.querySelectorAll("input[type=file]").length'),0);
    }
    await select(pdf,'selected application/pdf');
    await clickLabel(socket,'Clear fixture document');
    await until(async()=> (await status())==='cleared','cleared owned picker bytes');
    await select(invalid,'rejected');
    assert.equal(apiCalls.length,callsBefore,'Picker review made an API request');
    console.log('Real Chromium file chooser accepted bounded synthetic PDF, cleared its buffer, rejected disguised invalid PDF, and removed both inputs without API requests');
  } finally {
    await socket.send('Page.setInterceptFileChooserDialog',{enabled:false});
    fs.unlinkSync(pdf); fs.unlinkSync(invalid);
  }
}

async function main() {
  if (persistent) {
    // No fixture server or request rewriting: keep the exact configured
    // public origin, mapped to loopback by Chrome inside the namespace.
    origin='https://batlokoa.co.ls';
  } else {
    await new Promise((resolve,reject) => {
      server.once('error',reject); server.listen(0,'127.0.0.1',resolve);
    });
    origin='https://batlokoa.co.ls:'+server.address().port;
  }
  const profile=path.join(home,'chrome-profile');
  browser=spawn(chromePath, ['--headless=new','--no-first-run','--no-default-browser-check',
    '--disable-background-networking','--disable-component-update','--disable-sync',
    '--no-proxy-server','--force-renderer-accessibility','--window-size=1280,1000',
    '--host-resolver-rules=MAP batlokoa.co.ls 127.0.0.1, '+(oidc?'MAP auth.ithute.co.ls 127.0.0.1, ':'')+'MAP * ~NOTFOUND',
    '--remote-debugging-port=0','--user-data-dir='+profile,'about:blank'],
    {stdio:['ignore','ignore','pipe']});
  browser.stderr.on('data',chunk => { chromeErrors.push(chunk.toString()); if(chromeErrors.length>30)chromeErrors.shift(); });
  let browserExit;
  browser.once('exit',code=>{browserExit=code??-1;});
  const portFile=path.join(profile,'DevToolsActivePort');
  await until(() => {
    if (browserExit!==undefined) throw new Error('Chrome exited before DevTools: '+chromeErrors.join('').slice(-1800));
    return fs.existsSync(portFile);
  },'sandboxed Chrome startup',25);
  const [port, socketPath]=fs.readFileSync(portFile,'utf8').trim().split('\n');
  assert(/^\d+$/.test(port) && socketPath.startsWith('/devtools/browser/'));
  browserSocket=new CDP('ws://127.0.0.1:'+port+socketPath);
  const {targetId}=await browserSocket.send('Target.createTarget',{url:'about:blank'});
  pageSocket=new CDP('ws://127.0.0.1:'+port+'/devtools/page/'+targetId);
  for(const domain of ['Page','Network','DOM','Accessibility','Runtime']) await pageSocket.send(domain+'.enable');
  await pageSocket.send('Network.setCacheDisabled',{cacheDisabled:true});
  pageSocket.on('Runtime.exceptionThrown',({exceptionDetails})=>{
    pageErrors.push(String(exceptionDetails.exception?.description||exceptionDetails.text).slice(0,400));
  });
  pageSocket.on('Runtime.consoleAPICalled',({type,args})=>{
    if(type==='error'||type==='warning') pageErrors.push(args.map(a=>String(a.value||a.description||'')).join(' ').slice(0,400));
  });
  pageSocket.on('Network.responseReceived',({response})=>{
    if(response.status>=400) responseErrors.push([new URL(response.url).pathname,response.status]);
    if(persistent && new URL(response.url).origin === origin &&
        new URL(response.url).pathname === '/api/v1/auth/logout' && response.status === 200) revoked=true;
  });
  pageSocket.on('Network.loadingFailed',({errorText,type})=>responseErrors.push([type,errorText]));

  // Every page HTTP(S) request must stay on the portal or, only for the
  // OIDC case, the explicit private review authorization origin. The token
  // exchange is strictly server-side, not a browser request.
  const crossOrigin=[], issuerCalls=[];
  pageSocket.on('Network.requestWillBeSent',({request})=>{
    if (!/^https?:/.test(request.url)) return;
    const url=new URL(request.url);
    if (oidc && url.origin === fixtureIssuer) {
      issuerCalls.push([request.method,url.pathname]);
      if (request.method!=='GET' || !['/authorize','/choose','/favicon.ico'].includes(url.pathname))
        unexpected.push('Unexpected synthetic authorization request');
    } else if (url.origin !== origin) crossOrigin.push(url.origin);
    else if (persistent) {
      if (url.pathname.startsWith('/api/')) {
        const call=[request.method,url.pathname];
        apiCalls.push(call);
        const lendingPrefix='/api/v1/staff/lending/';
        const lendingAssets=['workspace.html','app.css','app.js','portfolio.js','administration.js'];
        if(staffLending&&request.method==='GET'&&lendingAssets.some(asset=>url.pathname===lendingPrefix+asset)){
          staticCalls.push(url.pathname);
        }
        const allowed = staffLending ? ['GET /api/v1/staff/session','POST /api/v1/staff/logout',
          ...lendingAssets.map(asset=>'GET '+lendingPrefix+asset),
          ...['dashboard-overview','clients','kyc','client-loans','documents'].map(op=>'POST '+lendingPrefix+op)]
          : payroll ? ['POST /api/v1/staff/clients/registration-payroll-capability',
          'POST /api/v1/staff/clients/registration-payroll-check','POST /api/v1/staff/clients/registration-budget',
          'POST /api/v1/staff/logout'] : staff ? ['GET /api/v1/staff/session','POST /api/v1/staff/login',
          'GET /api/v1/staff/clients','GET /api/v1/staff/clients/registration-branches',
          'GET /api/v1/staff/clients/registration-employers',
          'POST /api/v1/staff/clients/national-id-check','POST /api/v1/staff/logout'] :
          ['GET /api/v1/staff/session','GET /api/v1/me/portal','POST /api/v1/auth/logout',
          ...(oidc?['GET /api/v1/auth/login','GET /api/v1/auth/callback']:[])];
        if (staff && url.toString().includes('TEST-NID'))
          unexpected.push('Synthetic identity number must not appear in a URL');
        if (!allowed.includes(call.join(' ')))
          unexpected.push('Unexpected API: '+call.join(' '));
      } else staticCalls.push(url.pathname);
    }
  });

  if (oidc) {
    const privateLabels=[reference,'M 120.01 outstanding','Employee workspace','Activate my account'];
    const cookies=async ()=>(await pageSocket.send('Network.getCookies',{urls:[origin+'/']})).cookies;
    const portalCookie=async name=>(await cookies()).find(c=>c.name===name);
    const currentDocument=async (expectedOrigin,expectedPath)=>until(async()=>{
      const frame=(await pageSocket.send('Page.getFrameTree')).frameTree.frame;
      const actual=new URL(frame.url);
      if (actual.origin!==expectedOrigin || actual.pathname!==expectedPath) return false;
      try {
        return await evaluate(pageSocket,'location.origin === '+JSON.stringify(expectedOrigin)+
          ' && location.pathname === '+JSON.stringify(expectedPath)+
          ' && document.readyState !== "loading" && window.isSecureContext');
      } catch(error) {
        if (/context.*destroyed|cannot find context|inspected target navigated/i.test(error.message)) return false;
        throw error;
      }
    }, 'trusted '+expectedPath+' document',20);
    const clickLink=async label=>{
      const link=await until(async()=>(await tree(pageSocket)).find(n=>
        n.backendDOMNodeId && n.role?.value==='link' && n.name?.value===label),
        'rendered link '+label,15);
      await clickNode(pageSocket,link);
    };
    const begin=async()=>{
      await waitLabel(pageSocket,'Sign in to Batlokoa');
      await noLabels(pageSocket,privateLabels);
      assert(!(await portalCookie(sessionName)) && !(await portalCookie(csrfName)),
        'Sign-in must start without a private borrower session');
      await clickLabel(pageSocket,'Sign in to Batlokoa');
      await currentDocument(fixtureIssuer,'/authorize');
      await waitLabel(pageSocket,'Synthetic identity review');
      const state=await portalCookie(stateName);
      assert(state?.secure && state.httpOnly && state.sameSite==='Lax' &&
        state.path==='/' && state.domain==='batlokoa.co.ls',
        'Expected the real secure Lax login-state cookie');
      assert(!(await portalCookie(sessionName)), 'Authorization screen must not have a borrower session');
    };
    await navigation(pageSocket,'/borrower/');
    await begin();
    await clickLink('Use foreign synthetic account');
    await currentDocument(origin,'/api/v1/auth/callback');
    await waitLabel(pageSocket,'We could not verify your account');
    await noLabels(pageSocket,privateLabels);
    assert(!(await portalCookie(stateName)) && !(await portalCookie(sessionName)) &&
      !(await portalCookie(csrfName)), 'Denied callback must clear state and issue no session');
    await clickLink('Return to borrower sign-in');
    await currentDocument(origin,'/borrower/');
    await begin();
    await clickLink('Use linked synthetic account');
    await currentDocument(origin,'/borrower/');
    await waitLabel(pageSocket,reference);
    await waitLabel(pageSocket,'M 120.01 outstanding');
    await noLabels(pageSocket,['Sign in to Batlokoa','Employee workspace','Activate my account']);
    const active=await portalCookie(sessionName), csrf=await portalCookie(csrfName);
    assert(active?.secure && active.httpOnly && active.sameSite==='Strict' &&
      active.path==='/' && active.domain==='batlokoa.co.ls', 'Expected secure HttpOnly session');
    assert(csrf?.secure && !csrf.httpOnly && csrf.sameSite==='Strict' &&
      csrf.path==='/' && csrf.domain==='batlokoa.co.ls', 'Expected bounded same-origin proof');
    assert(!(await portalCookie(stateName)), 'Successful callback must clear one-use state');
    const visible=await evaluate(pageSocket,'document.cookie');
    assert(!visible.includes(sessionName) && !visible.includes(active.value) &&
      visible.includes(csrfName+'='), 'Only the CSRF proof may be script-visible');
    // A new document must recover the private view from the persistent
    // cookie, not from in-memory state left by the login redirect.
    await navigation(pageSocket,'/borrower/');
    await waitLabel(pageSocket,reference);
    await clickLabel(pageSocket,'M 120.01 outstanding');
    await waitLabel(pageSocket,'Scheduled M 120.01');
    await clickLabel(pageSocket,'Sign out');
    await waitLabel(pageSocket,'Sign in to Batlokoa');
    await noLabels(pageSocket,privateLabels);
    assert(revoked && !(await portalCookie(sessionName)) && !(await portalCookie(csrfName)),
      'Logout must clear the private cookie pair');
    await navigation(pageSocket,'/borrower/');
    await waitLabel(pageSocket,'Sign in to Batlokoa');
    await noLabels(pageSocket,privateLabels);
    // No cookie injection in this workflow: prove both browser starts and
    // callbacks occurred through the actual provider choice UI.
    assert(apiCalls.filter(([m,p])=>m==='GET'&&p==='/api/v1/auth/login').length===2);
    assert(apiCalls.filter(([m,p])=>m==='GET'&&p==='/api/v1/auth/callback').length===2);
    assert(apiCalls.filter(([m,p])=>m==='POST'&&p==='/api/v1/auth/logout').length===1);
    assert(issuerCalls.filter(([m,p])=>m==='GET'&&p==='/authorize').length===2);
    assert(issuerCalls.filter(([m,p])=>m==='GET'&&p==='/choose').length===2);
    assert(staticCalls.includes('/borrower/main.dart.js'));
    assert(!staticCalls.includes('/main.dart.js'));
    assert.deepEqual(crossOrigin,[]);
    assert.deepEqual(unexpected,[]);
    console.log('Compiled borrower login: actual button, foreign account denial, linked cross-origin callback, HttpOnly persistent session, schedule and logout passed');
    return;
  }

  if (staffLending) {
    await lendingFrame.reviewPersistentLending({socket:pageSocket,navigation,evaluate,until,cookie,apiCalls,
      staticCalls,unexpected,sleep,clickLabel,waitLabel,noLabels,supplied,credential,proof});
    assert.deepEqual(crossOrigin,[]);
    assert.deepEqual(unexpected,[]);
    return;
  }

  if (staff) {
    // This is the ordinary compiled company application, not the test-only
    // payroll dialog. The synthetic identity service and persistent staff
    // store are provided by the isolated Python fixture.
    const clientRef='SYNTHETIC-STAFF-DIRECTORY';
    const clientName='Synthetic Staff Review Client';
    const foreignName='FOREIGN-SYNTHETIC-DO-NOT-DISPLAY';
    const privateLabels=[clientRef,clientName,foreignName];
    await navigation(pageSocket,'/');
    await waitLabel(pageSocket,'Employee sign in');
    await noLabels(pageSocket,privateLabels);
    await cookie(pageSocket,sessionName,supplied.foreign,true);
    await cookie(pageSocket,csrfName,supplied.foreignProof,false);
    await navigation(pageSocket,'/');
    await waitLabel(pageSocket,'Employee sign in');
    await noLabels(pageSocket,['Employee workspace',...privateLabels]);
    await cookie(pageSocket,sessionName,credential,true);
    await cookie(pageSocket,csrfName,proof,false);
    await navigation(pageSocket,'/');
    await waitLabel(pageSocket,'Employee workspace');
    await noLabels(pageSocket,privateLabels);
    const visible=await evaluate(pageSocket,'document.cookie');
    assert(!visible.includes(sessionName) && !visible.includes(credential) && visible.includes(csrfName+'='));
    await clickButton(pageSocket,'View clients');
    await clickLabel(pageSocket,'Client directory');
    await waitLabel(pageSocket,'Authorized client directory');
    await waitLabel(pageSocket,clientRef);
    await waitLabel(pageSocket,clientName);
    await enterField(pageSocket,'Search clients','fixture-failure');
    await clickButton(pageSocket,'Find clients');
    await waitLabel(pageSocket,'Unable to retrieve authorized clients');
    await noLabels(pageSocket,privateLabels);
    await clickButton(pageSocket,'Retry');
    await waitLabel(pageSocket,clientRef);
    await noLabels(pageSocket,[foreignName]);

    // A full reload restores only the verified staff shell, not the private
    // directory or its prior search; explicitly open a fresh identity review.
    await navigation(pageSocket,'/');
    await waitLabel(pageSocket,'Employee workspace');
    await noLabels(pageSocket,privateLabels);
    await clickButton(pageSocket,'View clients');
    await clickLabel(pageSocket,'New client review');
    await waitLabel(pageSocket,'Start by checking the client National ID');
    await enterField(pageSocket,'National ID','TEST-NID');
    await clickButton(pageSocket,'Check National ID');
    await waitLabel(pageSocket,'A possible existing identity or legacy record needs manual review');
    await waitLabel(pageSocket,'Open existing client directory');
    await clickButton(pageSocket,'Open existing client directory');
    await waitLabel(pageSocket,clientRef);
    await noLabels(pageSocket,[foreignName,'TEST-NID']);

    // Simulate another tab replacing the shared synthetic session pair while
    // the original private directory is idle. The current view must clear
    // without sending a logout or a read on behalf of the replacement account.
    const beforeReplacement=apiCalls.length;
    await cookie(pageSocket,sessionName,supplied.foreign,true);
    await cookie(pageSocket,csrfName,supplied.foreignProof,false);
    await waitLabel(pageSocket,'Employee sign in');
    await waitLabel(pageSocket,'Your staff session changed');
    await noLabels(pageSocket,privateLabels);
    assert.equal(apiCalls.length,beforeReplacement);
    await cookie(pageSocket,sessionName,credential,true);
    await cookie(pageSocket,csrfName,proof,false);
    await navigation(pageSocket,'/');
    await waitLabel(pageSocket,'Employee workspace');
    await clickLabel(pageSocket,'Sign out');
    await waitLabel(pageSocket,'Employee sign in');
    await noLabels(pageSocket,privateLabels);
    await cookie(pageSocket,sessionName,credential,true);
    await cookie(pageSocket,csrfName,proof,false);
    await navigation(pageSocket,'/');
    await waitLabel(pageSocket,'Employee sign in');
    await noLabels(pageSocket,['Employee workspace',...privateLabels]);
    // Also exercise the real rendered sign-in form against a strictly
    // synthetic provider: one rejected code, then one verified login whose
    // session is issued by the actual persistent store. The fixed fixture
    // values are deliberately not operational credentials.
    await enterField(pageSocket,'LoanHub phone number','00000000');
    await clickLabel(pageSocket,'Show password');
    await enterField(pageSocket,'Password','synthetic-review-password');
    await clickLabel(pageSocket,'Hide password');
    await enterField(pageSocket,'Authenticator code','000001');
    await clickButton(pageSocket,'Sign in securely');
    await waitLabel(pageSocket,'Sign-in unavailable or denied');
    await noLabels(pageSocket,['Employee workspace',...privateLabels]);
    await enterField(pageSocket,'Authenticator code','000002');
    await clickButton(pageSocket,'Sign in securely');
    await waitLabel(pageSocket,'Employee workspace');
    const newVisible=await evaluate(pageSocket,'document.cookie');
    assert(!newVisible.includes(sessionName) && newVisible.includes(csrfName+'='));
    await noLabels(pageSocket,privateLabels);
    await clickLabel(pageSocket,'Sign out');
    await waitLabel(pageSocket,'Employee sign in');
    await noLabels(pageSocket,['Employee workspace',...privateLabels]);
    assert.equal(apiCalls.filter(([m,p])=>m==='POST'&&p==='/api/v1/staff/login').length,2);
    assert.equal(apiCalls.filter(([m,p])=>m==='GET'&&p==='/api/v1/staff/clients').length,4);
    assert.equal(apiCalls.filter(([m,p])=>m==='POST'&&p==='/api/v1/staff/clients/national-id-check').length,1);
    assert.equal(apiCalls.filter(([m,p])=>m==='POST'&&p==='/api/v1/staff/logout').length,2);
    assert(staticCalls.includes('/main.dart.js'));
    assert(!staticCalls.includes('/borrower/main.dart.js'));
    assert.deepEqual(crossOrigin,[]);
    assert.deepEqual(unexpected,[]);
    console.log('Compiled company staff workspace: tenant denial, persistent session restore, scoped directory, safe retry, existing identity advisory, fresh navigation, idle session replacement clearing, synthetic MFA rejection/retry and durable logout passed');
    return;
  }

  if (payroll) {
    const route='/__payroll_review__/';
    await navigation(pageSocket,route);
    await waitLabel(pageSocket,'Synthetic payroll review unavailable');
    assert.equal(apiCalls.length,0);
    await cookie(pageSocket,sessionName,supplied.foreign,true);
    await cookie(pageSocket,csrfName,supplied.foreignProof,false);
    await navigation(pageSocket,route);
    await waitLabel(pageSocket,'Synthetic payroll review unavailable');
    assert.equal(apiCalls.length,1);
    await cookie(pageSocket,sessionName,credential,true);
    await cookie(pageSocket,csrfName,proof,false);
    await navigation(pageSocket,route);
    await waitLabel(pageSocket,'Synthetic payroll review ready');
    await clickButton(pageSocket,'Open synthetic government review');
    await waitLabel(pageSocket,'Government payroll verification');
    await enterField(pageSocket,'Employee number','0000422');
    const identityPdf=path.join(home,'synthetic-browser-id.pdf');
    const payslipPdf=path.join(home,'synthetic-browser-pay.pdf');
    fs.writeFileSync(identityPdf,'%PDF-1.4\nSYNTHETIC BROWSER ID\n%%EOF',{mode:0o600});
    fs.writeFileSync(payslipPdf,'%PDF-1.4\nSYNTHETIC BROWSER PAY\n%%EOF',{mode:0o600});
    const events=[];
    pageSocket.on('Page.fileChooserOpened',event=>events.push(event));
    await pageSocket.send('Page.setInterceptFileChooserDialog',{enabled:true});
    try {
      for (const [file,count] of [[identityPdf,1],[payslipPdf,2]]) {
        await clickButton(pageSocket,'Select');
        const opened=await until(()=>events.shift(),'real payroll browser chooser',10);
        assert(opened.backendNodeId,'File chooser input not identified');
        await pageSocket.send('DOM.setFileInputFiles',{files:[file],backendNodeId:opened.backendNodeId});
        await until(async()=> (await tree(pageSocket)).filter(n=>
          n.role?.value==='button' && n.name?.value==='Replace').length===count,
          'selected synthetic payroll documents',15);
        assert.equal(await evaluate(pageSocket,'document.querySelectorAll("input[type=file]").length'),0);
      }
      // Simulate an employee mismatch first. No budget or manual income
      // entry is available; changing only the employee number permits a retry.
      await clickButton(pageSocket,'Verify payroll');
      await waitLabel(pageSocket,'Payslip not verified or totals unavailable');
      await noLabels(pageSocket,['Monthly affordability','Monthly take-home pay (M)','M2999.90','M499.95']);
      await enterField(pageSocket,'Employee number','0000421');
      await clickButton(pageSocket,'Verify payroll');
      await waitLabel(pageSocket,'Verified take-home pay M2999.90');
      await waitLabel(pageSocket,'External instalments of M600.00');
      await noLabels(pageSocket,['Monthly take-home pay (M)','Payslip not verified']);
      for (const [label,value] of [
        ['Monthly living expenses (M)','500.00'],['Number of dependants','2'],
        ['Monthly LoanHub payments (M)','300.00'],['Other payments outside the tracker (M)','100.00'],
        ['Loan payments already taken from pay (M)','400.00'],
      ]) await enterField(pageSocket,label,value);
      await clickButton(pageSocket,'Estimate');
      await waitLabel(pageSocket,'Estimated monthly instalment limit M499.95');
      await clickButton(pageSocket,'Close');
      await waitLabel(pageSocket,'Open synthetic government review');
      await clickButton(pageSocket,'Open synthetic government review');
      await waitLabel(pageSocket,'Government payroll verification');
      await noLabels(pageSocket,['Monthly affordability','M2999.90','M499.95']);
      assert.equal((await tree(pageSocket)).filter(n=>n.role?.value==='button'&&n.name?.value==='Select').length,2,
        'Reopened review must not retain selected documents');
      await clickButton(pageSocket,'Close');
    } finally {
      await pageSocket.send('Page.setInterceptFileChooserDialog',{enabled:false});
      fs.unlinkSync(identityPdf); fs.unlinkSync(payslipPdf);
    }
    const visible=await evaluate(pageSocket,'document.cookie');
    assert(!visible.includes(sessionName) && !visible.includes(credential) && visible.includes(csrfName+'='));
    await clickButton(pageSocket,'Sign out synthetic staff');
    await waitLabel(pageSocket,'Synthetic staff signed out');
    await cookie(pageSocket,sessionName,credential,true);
    await cookie(pageSocket,csrfName,proof,false);
    await navigation(pageSocket,route);
    await waitLabel(pageSocket,'Synthetic payroll review unavailable');
    await noLabels(pageSocket,['M2999.90','M499.95']);
    assert.deepEqual(apiCalls,[
      ['POST','/api/v1/staff/clients/registration-payroll-capability'],
      ['POST','/api/v1/staff/clients/registration-payroll-capability'],
      ['POST','/api/v1/staff/clients/registration-payroll-check'],
      ['POST','/api/v1/staff/clients/registration-payroll-check'],
      ['POST','/api/v1/staff/clients/registration-budget'],
      ['POST','/api/v1/staff/logout'],
      ['POST','/api/v1/staff/clients/registration-payroll-capability'],
    ]);
    assert(staticCalls.includes('/__payroll_review__/main.dart.js'));
    assert.deepEqual(crossOrigin,[]);
    assert.deepEqual(unexpected,[]);
    console.log('Compiled Flutter payroll dialog: native synthetic PDF selection, UTF-8 multipart, mismatch/retry, matched cent-precise budget, close/reset, wrong tenant denial and persistent logout/replay passed');
    return;
  }

  await navigation(pageSocket,'/');
  await waitLabel(pageSocket,'Employee sign in');
  assert(apiCalls.some(([m,p])=>m==='GET'&&p==='/api/v1/staff/session'));
  assert(staticCalls.includes('/main.dart.js'));
  assert(!staticCalls.includes('/borrower/main.dart.js'));

  // Signed out / denied user sees the correct borrower screen, never staff
  // content or the previously unseen synthetic loan.
  await navigation(pageSocket,'/borrower/');
  await waitLabel(pageSocket,'Sign in to Batlokoa');
  await noLabels(pageSocket,['Employee sign in','Activate my account',reference]);
  assert(staticCalls.includes('/borrower/main.dart.js'));
  await cookie(pageSocket,sessionName,persistent ? supplied.foreign : 'unlinked-synthetic-session',true);
  if (persistent) await cookie(pageSocket,csrfName,supplied.foreignProof,false);
  await navigation(pageSocket,'/borrower/');
  await waitLabel(pageSocket,'We could not verify your Batlokoa client account');
  await noLabels(pageSocket,[reference,'M 120.01 outstanding']);

  await cookie(pageSocket,sessionName,credential,true);
  await cookie(pageSocket,csrfName,proof,false);
  await navigation(pageSocket,'/borrower/');
  await waitLabel(pageSocket,reference);
  await waitLabel(pageSocket,'M 120.01 outstanding');
  await noLabels(pageSocket,['Apply for a loan','Sign in to Batlokoa','Employee sign in']);
  const visible=await evaluate(pageSocket,'document.cookie');
  assert(!visible.includes(sessionName) && !visible.includes(credential) && visible.includes(csrfName+'='));
  await clickLabel(pageSocket,'M 120.01 outstanding');
  await waitLabel(pageSocket,'2027-01-23');
  await waitLabel(pageSocket,'Scheduled M 120.01');
  // A different tab can change the cookie pair without reloading this
  // document. Clear the old display; do not silently refresh or sign out
  // the replacement account.
  const beforeBorrowerReplacement=apiCalls.length;
  await cookie(pageSocket,sessionName,persistent ? supplied.foreign : 'unlinked-synthetic-session',true);
  await cookie(pageSocket,csrfName,persistent ? supplied.foreignProof : 'replacement-synthetic-proof',false);
  await waitLabel(pageSocket,'Your borrower session changed. Sign in again.');
  await noLabels(pageSocket,[reference,'M 120.01 outstanding','Scheduled M 120.01']);
  assert.equal(apiCalls.length,beforeBorrowerReplacement);
  await cookie(pageSocket,sessionName,credential,true);
  await cookie(pageSocket,csrfName,proof,false);
  await navigation(pageSocket,'/borrower/');
  await waitLabel(pageSocket,reference);
  // Use the rendered UI for sign out; actual gateway enforces same-origin
  // and CSRF in persistent mode (fixture enforces them in standalone mode).
  await clickLabel(pageSocket,'Sign out');
  await waitLabel(pageSocket,'Sign in to Batlokoa');
  await noLabels(pageSocket,[reference,'M 120.01 outstanding','Activate my account']);
  assert(revoked && apiCalls.filter(([m,p])=>m==='POST'&&p==='/api/v1/auth/logout').length===1);
  await navigation(pageSocket,'/borrower/');
  await waitLabel(pageSocket,'Sign in to Batlokoa');
  await noLabels(pageSocket,[reference]);
  if (persistent) {
    // Replay the actual old cookie pair in the browser after sign-out. A
    // persistent revocation, not just local deletion, must deny private data.
    await cookie(pageSocket,sessionName,credential,true);
    await cookie(pageSocket,csrfName,proof,false);
    await navigation(pageSocket,'/borrower/');
    await waitLabel(pageSocket,'Sign in to Batlokoa');
    await noLabels(pageSocket,[reference,'M 120.01 outstanding']);
  }
  if (!persistent) await pickerReview(pageSocket);
  if (!persistent) await lendingFrame.review(lendingFrameFixture,{socket:pageSocket,navigation,evaluate,until,cookie,apiCalls,staticCalls,unexpected,sleep});
  assert.deepEqual(crossOrigin,[]);
  assert.deepEqual(unexpected,[]);
  console.log('Verified real compiled company and borrower UI over trusted private TLS; synthetic account denial, loan and schedule display, inaccessible session cookie, idle session replacement clearing and sign-out passed'+(persistent?' through persistent ASGI gateway, including revoked-cookie replay':''));
}

function safeDiagnostic(value) {
  let output=JSON.stringify(value);
  for (const secret of persistent ? Object.values(supplied) : [credential,proof]) output=output.replaceAll(secret,'[synthetic credential]');
  if (oidc) output=output.replace(/[A-Za-z0-9_-]{32,}/g,'[synthetic value]');
  return output.slice(0,5000);
}
main().catch(async error=>{
  console.error(safeDiagnostic(error.message));
  console.error('Browser review API and asset request paths:',safeDiagnostic({apiCalls,staticCalls:staticCalls.slice(-30),unexpected,responseErrors}));
  console.error('Browser review renderer errors:',safeDiagnostic(pageErrors.slice(-12)));
  console.error('Browser review Chrome diagnostics:',safeDiagnostic(chromeErrors.join('').slice(-1800)));
  try {
    if(pageSocket) {
      console.error('Browser review accessible nodes:',safeDiagnostic((await tree(pageSocket)).slice(0,90).map(n=>[n.role?.value,n.name?.value,
        ...(payroll && ['textbox','spinbutton'].includes(n.role?.value) ? [n.value?.value] : [])])));
      console.error('Browser review surface:',safeDiagnostic(await evaluate(pageSocket,`(() => {
        const summary={title:document.title,ready:document.readyState,text:document.body?.innerText?.slice(0,400),tags:{}};
        const visit=root=>{for(const e of root.querySelectorAll('*')){if(e.localName.startsWith('flt-')||e.localName==='canvas')summary.tags[e.localName]=(summary.tags[e.localName]||0)+1;if(e.shadowRoot)visit(e.shadowRoot);}};
        visit(document);return summary;
      })()`)));
    }
  } catch(_) {}
  process.exitCode=1;
}).finally(async()=>{
  try { if(pageSocket)pageSocket.close(); if(browserSocket)await browserSocket.send('Browser.close'); }catch(_){}
  try { if(browserSocket)browserSocket.close(); }catch(_){}
  if(browser)browser.kill('SIGTERM');
  if(server.listening) {server.closeAllConnections?.(); server.close();}
});
