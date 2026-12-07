// Runs the Apps Script (already filled in by reachout.unsubscribe.script_text) against a small fake of Google's services
// (no network). Used by test_unsubscribe_gs.py:
//   node unsub_gs_harness.js <filled script file> <scenario>
// Prints one "ok   name" / "FAIL name" line per check and ALL OK or FAILS n.
const fs = require('fs'), vm = require('vm');
const SRC = process.argv[2], SCENARIO = process.argv[3];

function make(opts) {
  opts = opts || {};
  const src = fs.readFileSync(SRC, 'utf8');
  const tabs = {};
  const state = { inserts: 0, locks: 0, unlocks: 0 };
  const mkSheet = () => ({
    rows: [], fmt: false,
    getLastRow() { return this.rows.length; },
    getRange(a, b, c, d) {
      if (typeof a === 'string') { return { setNumberFormat: () => { this.fmt = true; } }; }
      return {
        getValues: () => this.rows.slice(a - 1, a - 1 + c).map(r => r.slice(b - 1, b - 1 + d)),
        getValue: () => (this.rows[a - 1] || [])[b - 1] === undefined ? '' : this.rows[a - 1][b - 1],
        setValues: (vals) => { vals.forEach((r, i) => { this.rows[a - 1 + i] = this.rows[a - 1 + i] || []; r.forEach((v, j) => { this.rows[a - 1 + i][b - 1 + j] = v; }); }); },
      };
    },
    insertRowBefore(n) { this.rows.splice(n - 1, 0, []); },
    appendRow(r) { this.rows.push(r.slice()); },
  });
  const ss = { getSheetByName: n => tabs[n] || null, insertSheet: n => { state.inserts++; return tabs[n] = mkSheet(); } };
  const ctx = {
    SpreadsheetApp: { getActiveSpreadsheet: () => (opts.noSheet ? null : ss) },
    LockService: { getScriptLock: () => ({ waitLock() { state.locks++; }, releaseLock() { state.unlocks++; } }) },
    ContentService: { MimeType: { JSON: 'JSON' }, createTextOutput: t => ({ t, mime: 'TEXT', setMimeType(m) { this.mime = m; return this; } }) },
    HtmlService: { createHtmlOutput: h => ({ h, meta: {}, setTitle(t) { this.title = t; return this; }, addMetaTag(k, v) { this.meta[k] = v; return this; } }) },
    console,
  };
  vm.createContext(ctx);
  vm.runInContext(src, ctx);
  return { ctx, tabs, state, src };
}

const KEY = process.argv[4];
let fail = 0;
const ok = (c, m) => { console.log((c ? 'ok   ' : 'FAIL ') + m); if (!c) fail++; };

if (SCENARIO === 'main') {
  const { ctx, tabs, state, src } = make();
  ok(/^\/\*\* @OnlyCurrentDoc \*\//.test(src), 'OnlyCurrentDoc annotation on the first line');
  let r = ctx.doGet({ parameter: { key: KEY } });
  ok(JSON.parse(r.t).ok && r.mime === 'JSON', 'key ok, empty');
  ok(Object.keys(tabs).length === 1 && tabs.Unsubscribes.rows.length === 1, 'tab auto-created with its header by the key read');
  ok(state.locks === state.unlocks && state.locks === 1, 'the key read takes and releases the lock');
  ok(JSON.parse(ctx.doGet({ parameter: { key: 'x' } }).t).error === 'wrong key', 'wrong key');
  ok(JSON.parse(ctx.doGet({ parameter: { key: '' } }).t).error === 'wrong key', 'empty key = wrong key');
  r = ctx.doGet({ parameter: { u: 'ucode12345678' } });
  ok(!r.h.includes('</script><b>') && !r.h.includes('<b>'), 'business escaped (no raw tag)');
  ok(r.h.includes('Acme &lt;/script&gt;&lt;b&gt;&quot;Q&quot; &amp; &#39;x&#39; é'), 'business shown escaped, quotes and unicode kept');
  ok((r.h.match(/<script>/g) || []).length === 1 && (r.h.match(/<\/script>/g) || []).length === 1, 'only our own script tag');
  ok(r.h.includes('record("ucode12345678")'), 'code in js');
  ok(!!r.meta.viewport && /width=device-width/.test(r.meta.viewport) && /name="?viewport|viewport/.test(JSON.stringify(r.meta)), 'viewport meta tag');
  ok(r.h.includes('<meta charset="utf-8">'), 'charset');
  ok(/Unsubscribe me/.test(r.h) && /we will stop emailing you/.test(r.h), 'button and what happens after the click');
  ok(/reply stop/i.test(r.h), 'failure text offers a way out');
  ok(r.h.includes('.record("ucode12345678")') && !/onclick="[^"]*ucode/.test(r.h), 'code goes only through JSON.stringify in script');
  ok(r.h.includes('Stop emails from Acme'), 'heading names the business');
  ok(/it can take up to a day/.test(r.h), 'done text mentions the delay');
  ok(/not valid/.test(ctx.doGet({ parameter: { u: '<img>' } }).h), 'bad code');
  for (const bad of ['"><script>alert(1)</script>', 'ucode123456");alert(1);//', 'short', 'a'.repeat(65), 'ucode 12345678', '../etc/passwd1', 'ucode12345678\n']) {
    const h = ctx.doGet({ parameter: { u: bad } }).h;
    ok(/not valid/.test(h) && !h.includes('alert(1)') && !h.includes('<script>'), 'hostile code refused: ' + JSON.stringify(bad));
  }
  ok(typeof ctx.doGet({ parameter: { u: ['ucode12345678', 'x'] } }).h === 'string', 'odd parameter does not crash');
  ok(/not valid/.test(ctx.doGet({}).h), 'no params');
  ok(/not valid/.test(ctx.doGet(undefined).h), 'undefined e');
  ok(tabs.Unsubscribes.rows.length === 1, 'GET page records nothing');
  ok(state.inserts === 1, 'tab created once');
  ctx.record('ucode12345678'); ctx.record('ucode12345678');
  ok(tabs.Unsubscribes.rows.length === 2, 'double click one row');
  const post = ctx.doPost({ parameter: { u: 'uabcdef12345' } });
  ok(post.t === 'ok', 'post ok');
  ctx.doPost({ parameter: { u: 'uabcdef12345' } });
  ok(tabs.Unsubscribes.rows.length === 3, 'post dup');
  ok(ctx.doPost({ parameter: { u: 'bad' } }).t === 'bad link', 'post bad');
  try { ctx.record('x'); ok(false, 'record bad throws'); } catch (e) { ok(true, 'record bad throws'); }
  try { ctx.record('"><script>x'); ok(false, 'record hostile throws'); } catch (e) { ok(true, 'record hostile throws'); }
  ok(tabs.Unsubscribes.rows.length === 3, 'bad codes stored nothing');
  ok(tabs.Unsubscribes.rows[1][2] === 'button' && tabs.Unsubscribes.rows[2][2] === 'one-click' && tabs.Unsubscribes.fmt, 'how column set, text format');
  r = JSON.parse(ctx.doGet({ parameter: { key: KEY } }).t);
  ok(r.rows.length === 2 && r.rows[0].length === 3, 'rows shape ' + JSON.stringify(r.rows));
  ok(state.locks === state.unlocks, 'every lock is released');
}

if (SCENARIO === 'blank') { // blank business name
  const { ctx } = make();
  const r = ctx.doGet({ parameter: { u: 'ucode12345678' } });
  ok(r.h.includes('Stop emails from us?'), 'blank business: "Stop emails from us?"');
  ok(!r.h.includes('this sender'), 'no "this sender"');
  ok(/we will stop emailing you/.test(r.h), 'blank business: still says what happens');
}

if (SCENARIO === 'nosheet') { // a standalone script (no bound sheet) answers with a JSON error, not a crash
  const { ctx } = make({ noSheet: true });
  const r = ctx.doGet({ parameter: { key: KEY } });
  ok(r.mime === 'JSON' && JSON.parse(r.t).ok === false && JSON.parse(r.t).error === 'no sheet', 'no sheet: ok:false, error "no sheet"');
  let threw = false;
  try { ctx.record('ucode12345678'); } catch (e) { threw = /Open the script from your Sheet/.test(String(e.message)); }
  ok(threw, 'record without a sheet says to open it from the Sheet');
}

if (SCENARIO === 'header') { // a tab that lost its header: the header is put back and the first code is not lost
  const { ctx, tabs } = make();
  ctx.doGet({ parameter: { key: KEY } });
  tabs.Unsubscribes.rows = [['ufirstcode123', 't', 'button']];
  const r = JSON.parse(ctx.doGet({ parameter: { key: KEY } }).t);
  ok(tabs.Unsubscribes.rows[0][0] === 'code' && r.rows.length === 1 && r.rows[0][0] === 'ufirstcode123', 'missing header repaired, first code kept');
  ctx.record('usecondcode12');
  ok(JSON.parse(ctx.doGet({ parameter: { key: KEY } }).t).rows.length === 2, 'second code saved after repair');
}

if (SCENARIO === 'emptytab') { // an empty tab (made but never given a header)
  const { ctx, tabs } = make();
  ctx.doGet({ parameter: { key: KEY } });
  tabs.Unsubscribes.rows = [];
  ctx.record('ucode12345678');
  ok(tabs.Unsubscribes.rows[0][0] === 'code' && tabs.Unsubscribes.rows.length === 2, 'empty tab gets its header before the first code');
}

console.log(fail ? 'FAILS ' + fail : 'ALL OK');
process.exit(fail ? 1 : 0);
