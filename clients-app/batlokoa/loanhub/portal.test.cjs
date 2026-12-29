// Run the staged staff workspace against a tiny DOM and intercepted requests.
// No browser, remote credentials, customer records or network are used.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const vm = require('node:vm');
const script = new vm.Script(readFileSync(process.argv[2], 'utf8'));
const client = {id: '11111111-1111-4111-8111-111111111111', account_reference: 'DEMO-1',
  full_name: 'Fixture One', status: 'active'};
const review = {status: 'under_review', address_verified: false, identity_verified: true,
  phone_verified: true, revision: 'private-revision', eligible: true};

class Element {
  children = [];
  dataset = {};
  classList = {add() {}, toggle() {}};
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  contains(node) { return this.children.includes(node); }
  addEventListener() {}
  dispatchEvent() {}
  showModal() { this.open = true; }
  close() { this.open = false; this.onclose(); }
  querySelector() { return new Element(); }
  all() { return [this, ...this.children.flatMap(child => child.all())]; }
}

async function workspace(respond, row=client, lender=true) {
  const elements = new Map(), requests = [];
  const get = selector => {
    if (!elements.has(selector)) elements.set(selector, new Element());
    return elements.get(selector);
  };
  const document = {cookie: '__Host-batlokoa_staff_csrf=fixture', body: new Element(),
    querySelector: get, createElement: () => new Element()};
  get('nav .active').dataset.view = 'clients';
  const context = vm.createContext({document, location: {pathname: '/api/v1/staff/lending/workspace.html'},
    window: Object.assign(new Element(), {frameElement: new Element()}),
    AbortSignal, Event, setInterval() {}, async fetch(path, options) {
      // Exercise the normal unavailable dashboard before installing synthetic access.
      if (path === './dashboard-overview') return Response.json({}, {status: 503});
      requests.push({path, options});
      return respond();
    }});
  script.runInContext(context);
  await new Promise(resolve => setImmediate(resolve));
  context.applyAccess({lender, role: 'LOAN_OFFICER', write: false, cash: false, verify_kyc: false});
  await context.openRow(row);
  const nodes = () => get('article').all();
  return {get, document, requests, context, action: () => nodes().find(n => n.textContent === 'KYC status'),
    text: () => nodes().map(n => n.textContent).join(' ')};
}

test('active client status uses the existing scoped read command only', async () => {
  const w = await workspace(() => Response.json(review));
  assert.doesNotMatch(w.text(), /Record verification|Issue activation|Revoke portal|New application|KYC review/);
  await w.action().onclick();
  assert.equal(w.requests.length, 1);
  const {path, options} = w.requests[0];
  assert.equal(path, './kyc');
  assert.deepEqual(JSON.parse(options.body), {target: client.id});
  assert.equal(options.headers['X-CSRF-Token'], 'fixture');
  assert.equal(options.credentials, 'same-origin');
  assert.equal(options.cache, 'no-store');
  assert.equal(options.redirect, 'error');
  assert.match(w.text(), /DEMO-1.*Under review.*Identity verified Yes.*Address verified No.*Phone verified Yes/);
  assert.doesNotMatch(w.text(), /private-revision|Eligible|Record verification|activation/);
});

test('inactive clients and staff without lending access have no lookup', async () => {
  for (const w of [await workspace(null, {...client, status: 'inactive'}), await workspace(null, client, false)]) {
    assert.equal(w.action(), undefined);
    assert.deepEqual(w.requests, []);
  }
});

test('late KYC results are discarded on close, client change or session change', async () => {
  for (const change of ['close', 'switch', 'session']) {
    let finish;
    const w = await workspace(() => new Promise(resolve => {finish = resolve;}));
    const pending = w.action().onclick();
    if (change === 'close') w.get('dialog').close();
    if (change === 'switch') await w.context.openRow({...client, id: '22222222-2222-4222-8222-222222222222',
      account_reference: 'DEMO-2', full_name: 'Fixture Two'});
    if (change === 'session') w.document.cookie = '__Host-batlokoa_staff_csrf=changed';
    finish(Response.json(review));
    await pending;
    assert.doesNotMatch(w.text(), /Under review|Identity verified/);
    if (change === 'switch') assert.match(w.text(), /DEMO-2/);
    if (change === 'close') assert.equal(w.get('dialog').open, false);
  }
});

test('denial and malformed results do not present verification', async () => {
  for (const response of [Response.json(review, {status: 403}),
      Response.json({...review, status: 'verified', phone_verified: 'false'})]) {
    const w = await workspace(() => response);
    await w.action().onclick();
    assert.match(w.get('#alert').textContent, /Access denied|unavailable/);
    assert.doesNotMatch(w.text(), /Identity verified|Under review/);
  }
});

test('incomplete verification is flagged without granting access', async () => {
  const w = await workspace(() => Response.json({...review, status: 'verified'}));
  await w.action().onclick();
  assert.match(w.text(), /incomplete/);
  assert.doesNotMatch(w.text(), /Issue activation code|Record verification/);
});
