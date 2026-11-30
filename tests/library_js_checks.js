// Execute the generated library script with a small DOM and clipboard mock. No browser, network, or GUI.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync(process.argv[2], 'utf8');
const events = {}, timers = [], blocks = new Map();
let selected = null, clipboardText = '', execResult = true, execCalls = 0;
class Element {
  constructor(tag) { this.tagName = tag.toUpperCase(); this.children = []; this.className = ''; this.style = {}; this.value = ''; }
  set textContent(t) { this.children = [String(t)]; }
  get textContent() { return this.children.map(c => typeof c === 'string' ? c : c.textContent).join(''); }
  append(...xs) { for (const x of xs) { if (x.tagName === 'FRAGMENT') this.append(...x.children); else {
    this.children.push(x); if (typeof x !== 'string') x.parent = this;
  } } }
  get classList() { const e = this; return {
    contains: x => e.className.split(' ').includes(x),
    add: x => { if (!e.classList.contains(x)) e.className = (e.className + ' ' + x).trim(); },
    remove: x => { e.className = e.className.split(' ').filter(c => c !== x).join(' '); },
    toggle: (x, on) => { on = on === undefined ? !e.classList.contains(x) : on; e.classList[on ? 'add' : 'remove'](x); }
  }; }
  all() { return this.children.filter(c => typeof c !== 'string').flatMap(c => [c, ...c.all()]); }
  querySelectorAll(s) { return this.all().filter(c => s[0] === '#' ? c.id === s.slice(1) : c.tagName === s.toUpperCase()); }
  get options() { return this.querySelectorAll('option'); }
  addEventListener(name, fn) { this['on' + name] = fn; }
  scrollIntoView() { this.scrolled = true; }
  focus() { document.activeElement = this; }
  blur() { document.activeElement = document.body; }
  select() { selected = this; this.focus(); }
  remove() { this.parent.children = this.parent.children.filter(c => c !== this); }
}
const document = {
  body: new Element('body'), readyState: 'complete', activeElement: null,
  createElement: t => new Element(t), createDocumentFragment: () => new Element('fragment'),
  getElementById: id => blocks.get(id) || document.body.all().find(c => c.id === id),
  querySelector: s => document.getElementById(s.slice(1)),
  addEventListener: (name, fn) => { events[name] = fn; },
  execCommand: cmd => { assert.equal(cmd, 'copy'); execCalls++; clipboardText = selected.value;
    if (execResult instanceof Error) throw execResult; return execResult; }
};
document.activeElement = document.body;
for (const id of ['side', 'q', 'fil', 'list', 'main', 'view', 'tog', 'exp', 'bcalls', 'bprep']) {
  const e = new Element(id === 'q' ? 'input' : id === 'fil' ? 'select' : 'div');
  e.id = id; document.body.append(e);
}
for (const match of html.matchAll(/<script type="application\/json" id="([^"]+)">([\s\S]*?)<\/script>/g)) {
  const e = new Element('script'); e.textContent = match[2]; blocks.set(match[1], e);
}
let hash = '';
const location = { protocol: 'file:' };
Object.defineProperty(location, 'hash', { get: () => hash, set: v => { hash = v && v !== '#' ? '#' + v.replace(/^#/, '') : ''; } });
const storage = new Map();
const context = vm.createContext({ document, location, navigator: {}, innerWidth: 1200,
  history: { replaceState: (_, __, url) => { location.hash = url; } },
  localStorage: { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v) },
  addEventListener: (name, fn) => { events[name] = fn; },
  setTimeout: fn => { timers.push(fn); return timers.length; }, clearTimeout: () => {} });
const script = html.match(/<script>\s*([\s\S]*?)<\/script>/)[1];
vm.runInContext(script, context);
const run = s => vm.runInContext(s, context);
const node = id => document.getElementById(id);
function key(key, extra = {}) {
  const before = hash;
  events.keydown({ key, target: document.activeElement, preventDefault() {}, ...extra });
  if (hash !== before) events.hashchange();
}
function filter(value) { node('fil').value = value; node('fil').onchange(); }
async function main() {
  assert.equal(run('cur'), 'c2');
  key('j'); assert.equal(run('cur'), 'c1');
  key('j'); key('j'); assert.equal(run('cur'), 'c0');
  key('k'); assert.equal(run('cur'), 'c1');
  key('j', { metaKey: true }); assert.equal(run('cur'), 'c1');
  node('fil').focus(); key('j'); assert.equal(run('cur'), 'c1'); document.body.focus();

  // Regex punctuation and HTML-like strings are literal text and create only text/mark nodes.
  node('q').value = 'RENT.* [30] <tag>'; run('onQ()');
  assert.equal(run('VIS.length'), 1); assert.equal(run('cur'), 'c1');
  const marks = node('view').querySelectorAll('mark');
  assert(marks.some(m => m.textContent === 'rent.*'));
  assert(marks.some(m => m.textContent === '[30]'));
  assert(marks.some(m => m.textContent === '<tag>'));
  assert.equal(node('view').querySelectorAll('tag').length, 0);
  node('q').focus(); key('Enter');
  assert.equal(node('view').querySelectorAll('mark').filter(m => m.classList.contains('cur')).length, 1);
  key('Escape'); assert.equal(run('VIS.length'), 3); assert.equal(node('view').querySelectorAll('mark').length, 0);

  // Changing only the filter replaces a now-hidden selection; no matches clears the old transcript.
  filter('p:storage'); assert.equal(run('VIS.length'), 2); assert.equal(run('cur'), 'c2');
  key('j'); assert.equal(run('cur'), 'c0'); key('k'); assert.equal(run('cur'), 'c2');
  filter('c:Beta'); assert.equal(run('cur'), 'c1'); assert.equal(storage.get('callrec.filter'), 'c:Beta');
  node('q').value = 'absent'; run('onQ()'); assert.equal(run('VIS.length'), 0); assert.equal(run('cur'), '');
  assert.equal(node('view').querySelectorAll('h2').length, 0);
  node('q').value = ''; run('onQ()'); assert.equal(run('cur'), 'c1');
  location.hash = '#prep'; events.hashchange();
  key('j'); assert.equal(hash, '#prep');
  node('bcalls').onclick(); events.hashchange(); assert.equal(run('cur'), 'c1');

  // WKWebView may have no Clipboard API or reject it: fallback must preserve text, cleanup and report failure.
  const expected = run('summaryText(CALLS[IDX.get(cur)])');
  assert(expected.includes('- Who: Dana Ruiz')); assert(!expected.includes('**'));
  const button = node('copysum'); button.focus();
  await button.onclick(); assert.equal(clipboardText, expected); assert.equal(button.textContent, 'Copied');
  assert.equal(document.activeElement, button); assert.equal(document.body.querySelectorAll('textarea').length, 0);
  context.navigator.clipboard = { writeText: async () => { throw new Error('denied'); } };
  await button.onclick(); assert.equal(clipboardText, expected); assert.equal(button.textContent, 'Copied');
  execResult = false; await button.onclick(); assert.equal(button.textContent, 'Copy failed');
  execResult = new Error('unavailable'); await button.onclick(); assert.equal(button.textContent, 'Copy failed');
  assert.equal(document.body.querySelectorAll('textarea').length, 0);
  const calls = execCalls;
  context.navigator.clipboard = { writeText: async t => { clipboardText = t; } };
  await button.onclick(); assert.equal(execCalls, calls); assert.equal(button.textContent, 'Copied');
  assert.equal(clipboardText, expected);
  timers.forEach(fn => fn()); assert.equal(button.textContent, 'Copy summary');
  console.log('PASS library JavaScript: literal highlighting, filters, navigation, copy success and failure');
}
main().catch(e => { console.error(e); process.exitCode = 1; });
