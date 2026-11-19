// Runs the dashboard's real inline <script> against a small DOM, fetch and WebSocket stub. No npm packages.
// Usage: node dashboard_harness.js spec.json -> one JSON line {errors, result}.
// spec: {scripts: [str], ids: [str], seed: {id: text}, search: str, localStorage: {k: v}, prompts: [str],
//        routes: {url: [status, body]}, marked: path to marked.umd.js or null,
//        scenario: "async JS body; __h is the harness API"}
// Like a browser, getElementById returns null for an id the page doesn't have.
const fs = require('fs');
const vm = require('vm');

const spec = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const escape = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

const clicks = []; const alerts = []; const prompts = (spec.prompts || []).slice();

class El {
  constructor(tag, id) {
    this.tagName = (tag || 'div').toUpperCase(); this.id = id || ''; this.children = []; this.attrs = {};
    this.style = {}; this._html = ''; this.value = ''; this.className = ''; this.disabled = false;
    this.parent = null; this.files = []; this.scrollTop = 0; this.scrollHeight = 0; this.clientWidth = 1600;
    this.dataset = {};
    const cls = new Set();
    this.classList = { add: c => cls.add(c), remove: c => cls.delete(c), contains: c => cls.has(c),
                       toggle: c => (cls.has(c) ? (cls.delete(c), false) : (cls.add(c), true)) };
  }
  get id() { return this._id; }
  set id(v) { this._id = v; if (v) byId[v] = this; }
  set innerHTML(v) { this._html = String(v); this._text = undefined; this.children = []; }
  get innerHTML() { return this._html + this.children.map(c => c.outer()).join(''); }
  outer() { const t = this.tagName.toLowerCase(); return `<${t}${this.id ? ` id="${this.id}"` : ''}>${this.innerHTML}</${t}>`; }
  set textContent(v) { this._html = escape(v); this._text = String(v); this.children = []; }
  get textContent() { return this._text !== undefined ? this._text : this.innerHTML.replace(/<[^>]*>/g, ''); }
  set innerText(v) { this.textContent = v; }
  get innerText() { return this.textContent; }
  get lastChild() { return this.children[this.children.length - 1] || null; }
  get lastElementChild() { return this.lastChild; }
  appendChild(c) { c.parent = this; this.children.push(c); return c; }
  prepend(c) { c.parent = this; this.children.unshift(c); }
  insertBefore(c, ref) { c.parent = this; const i = this.children.indexOf(ref); if (i < 0) this.children.push(c); else this.children.splice(i, 0, c); return c; }
  removeChild(c) { this.children = this.children.filter(x => x !== c); c.parent = null; return c; }
  remove() { if (this.parent) this.parent.removeChild(this); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  addEventListener() {}
  click() { clicks.push(this); if (this.onclick) this.onclick(); }
  focus() {}
  querySelector() { return null; }
  querySelectorAll() { return []; }
}

const byId = {};
(spec.ids || []).forEach(id => { const el = new El('div', id); if (spec.seed && id in spec.seed) el.textContent = spec.seed[id]; });
const getById = id => byId[id] || null;
const body = new El('body');
const document = {
  body, getElementById: getById, createElement: tag => new El(tag),
  querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
};

// Fake timers: nothing fires until a scenario calls __h.advance(ms).
let now = 0; let timerSeq = 0; const timers = new Map();
const setTimeout_ = (fn, ms = 0) => { const id = ++timerSeq; timers.set(id, { fn, at: now + ms }); return id; };
const clearTimer = id => timers.delete(id);
function advance(ms) {
  const end = now + ms;
  for (;;) {
    let next = null;
    for (const [id, t] of timers) if (t.at <= end && (!next || t.at < next[1].at)) next = [id, t];
    if (!next) break;
    const [id, t] = next; now = t.at; timers.delete(id); t.fn();
  }
  now = end;
}

const fetchCalls = []; const sockets = [];
const routes = spec.routes || {};
// Canned routes answer from page load on; any other request stays pending unless a scenario sets a fetch.
let fetchImpl = url => (url in routes ? respond(...routes[url]) : new Promise(() => {}));
const fetch = (url, opts) => { fetchCalls.push({ url, opts: opts || {} }); return fetchImpl(url, opts || {}); };
class WebSocket {
  constructor(url) { this.url = url; this.readyState = 0; this.closed = false; sockets.push(this); }
  send() {}
  close() { this.closed = true; this.readyState = 3; }
}
class XMLHttpRequest { constructor() { throw new Error('page used XHR'); } }
class FormData { constructor() { this.entries = []; } append(k, v) { this.entries.push([k, v]); } }
function respond(status, obj) {
  return Promise.resolve({
    ok: status >= 200 && status < 300, status, statusText: '',
    json: () => (obj === undefined ? Promise.reject(new SyntaxError('Unexpected end of JSON input')) : Promise.resolve(obj)),
  });
}
const store = Object.assign({}, spec.localStorage || {});
const localStorage = {
  getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }, removeItem: k => { delete store[k]; },
};
const windowListeners = {};

const errors = [];
const ctx = vm.createContext({
  document, fetch, WebSocket, XMLHttpRequest, FormData, URLSearchParams, JSON, Math, Array, Object, Promise, console,
  setTimeout: setTimeout_, clearTimeout: clearTimer, setInterval: () => 0, clearInterval: () => {},
  parseInt, parseFloat, isNaN, isFinite, String, Number, Set, Map, Error, TypeError, Date, RegExp,
  encodeURI, decodeURI, encodeURIComponent, decodeURIComponent, localStorage,
  alert: m => alerts.push(String(m)), prompt: () => (prompts.length ? prompts.shift() : null),
});
ctx.window = ctx;
ctx.addEventListener = (t, fn) => (windowListeners[t] = windowListeners[t] || []).push(fn);
ctx.location = { search: spec.search || '', host: 'testserver', protocol: 'http:', reload() {} };

if (spec.marked) {
  try { vm.runInContext(fs.readFileSync(spec.marked, 'utf8'), ctx, { filename: 'marked.umd.js' }); }
  catch (e) { errors.push(`marked: ${e.name}: ${e.message}`); }
}
(spec.scripts || []).forEach((src, i) => {
  try { vm.runInContext(src, ctx, { filename: `page-script-${i}.js` }); } catch (e) { errors.push(`script ${i}: ${e.name}: ${e.message}`); }
});
try { (windowListeners.DOMContentLoaded || []).forEach(fn => fn()); } catch (e) { errors.push(`DOMContentLoaded: ${e.name}: ${e.message}`); }

const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r)); };
ctx.__h = {
  byId: getById, fetchCalls, sockets, alerts, clicks, errors, flush, localStorage: store,
  text: id => getById(id).textContent.replace(/\s+/g, ' ').trim(),
  pageText: () => Object.values(byId).map(e => e.textContent).join(' ').replace(/\s+/g, ' '),
  setFetch: impl => { fetchImpl = impl; },
  respond,
  // Drives a socket the page opened: open, deliver a message, or close with a code.
  wsOpen: ws => { ws.readyState = 1; if (ws.onopen) ws.onopen({}); },
  wsSend: (ws, obj) => { if (ws.onmessage) ws.onmessage({ data: JSON.stringify(obj) }); },
  wsClose: (ws, code) => { ws.readyState = 3; if (ws.onclose) ws.onclose({ code, wasClean: code === 1000 }); },
  wsError: ws => { if (ws.onerror) ws.onerror({}); },
  bubbles: () => getById('dynamicChatContainer').children.map(c => c.innerHTML.replace(/\s+/g, ' ').trim()),
  traces: () => getById('traceItems').children.map(c => c.textContent.replace(/\s+/g, ' ').trim()),
  // advance() but report an uncaught timer exception the way a browser console would, instead of aborting.
  tick: ms => { try { advance(ms); return null; } catch (e) { return `${e.name}: ${e.message}`; } },
};

let done = false;
// Node exits once nothing is pending, so a scenario stuck on a fake timer or an unanswered request ends up here.
process.on('beforeExit', () => {
  if (!done) { done = true; process.stdout.write(JSON.stringify({ errors, result: { scenarioError: 'scenario never finished' } })); }
});
(async () => {
  const run = vm.runInContext(`(async () => { ${spec.scenario || 'return null;'} })`, ctx);
  let result;
  try { result = await run(); } catch (e) { result = { scenarioError: `${e.name}: ${e.message}` }; }
  done = true;
  process.stdout.write(JSON.stringify({ errors, result }));
})();
