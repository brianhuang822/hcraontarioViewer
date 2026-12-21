/* Ontario Builder Lookup – unofficial viewer for HCRA Ontario Builder Directory data.
   No dependencies. Data: data/index.json (all rows), data/d/NN.json (lazy detail shards),
   data/recent.json (HCRA recent actions feed). */
'use strict';

const SHARDS = 64;
const PAGE = 40;
const OBD = 'https://obd.hcraontario.ca';

const F = { CONVICTED: 1, CHARGED: 2, CONDITIONS: 4, NOP: 8, INSOLVENT: 16, OWES: 32, CONDO: 64, BARRED: 128 };
const FLAG_INFO = [
  [F.NOP, 'HCRA proposal', 'bad', '⚑'],
  [F.INSOLVENT, 'Insolvency', 'bad', '⚑'],
  [F.CONVICTED, 'Convicted', 'bad', '⚑'],
  [F.CHARGED, 'Charged', 'warn', '⚑'],
  [F.CONDITIONS, 'Conditions', 'warn', '⚑'],
  [F.OWES, 'Owes Tarion', 'warn', '⚑'],
  [F.CONDO, 'Cancelled condo', 'warn', '⚑'],
];

const STATUS_TEXT = {
  'Licensed': 'Currently licensed by HCRA to build and/or sell new homes in Ontario.',
  'Licensed with Conditions': 'Licensed, but HCRA has put conditions on the licence. Breaking them can lead to further regulatory action.',
  'Licensed - NOP Under Appeal': 'HCRA has issued a Notice of Proposal against this licence and the builder has appealed to the Licence Appeal Tribunal. The licence stays valid until the appeal is decided.',
  'Licensed - NOP to Refuse a License': 'HCRA has issued a Notice of Proposal to refuse this licence. It is still licensed for now.',
  'Licensed - NOP to Revoke a License': 'HCRA has issued a Notice of Proposal to revoke this licence. It is still licensed for now.',
  'Expired': 'Not licensed: the licence was not renewed. It cannot legally build or sell new homes.',
  'Cancelled': 'Not licensed: the licence was voluntarily surrendered. It cannot legally build or sell new homes.',
  'Resigned': 'Not licensed (resigned).',
  'Revoked': 'Licence revoked by HCRA. Prohibited from building or selling new homes.',
  'Refused': 'HCRA refused its most recent licence application.',
  'Suspended': 'Licence suspended. Prohibited from building or selling new homes.',
  'NULL/UMBRELLA': 'A group of related companies that share at least one officer, director, principal or partner. The group is not a legal entity; each member company holds its own licence.',
  'NULL/TarionConviction': 'Not licensed. Charged and/or convicted under Ontario new-home legislation.',
  'Unlicensed': 'Not currently licensed under the New Home Construction Licensing Act, 2017.',
};

const STATUS_GROUPS = {
  licensed: s => s.startsWith('Licensed'),
  watch: s => s === 'Licensed with Conditions' || s.includes('NOP'),
  all: () => true,
  inactive: s => s === 'Expired' || s === 'Cancelled' || s === 'Resigned',
  barred: s => s === 'Revoked' || s === 'Refused' || s === 'Suspended',
  unlicensed: s => s === 'NULL/TarionConviction' || s === 'Unlicensed',
  groups: s => s === 'NULL/UMBRELLA',
};

const DEFAULTS = { q: '', st: 'licensed', r: '', h: '0', city: '', fl: '', sort: 'rating-desc' };

const state = {
  all: [], byId: new Map(), filtered: [], shown: 0, meta: null,
  f: { ...DEFAULTS }, selected: null, lastFocus: null,
  shards: new Map(), recent: null,
  pins: loadPins(),
};
const MAX_PINS = 4;

function loadPins() {
  try {
    const v = JSON.parse(localStorage.getItem('obl.pins') || '[]');
    return Array.isArray(v) ? v.filter(x => typeof x === 'string').slice(0, 4) : [];
  } catch { return []; }
}
function savePins() {
  try { localStorage.setItem('obl.pins', JSON.stringify(state.pins)); } catch { /* private mode */ }
  renderTray();
}

// ---------- utils ----------
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ESC[c]);
const nf = new Intl.NumberFormat('en-CA');
const money = new Intl.NumberFormat('en-CA', { style: 'currency', currency: 'CAD', maximumFractionDigits: 0 });
const fmtN = n => nf.format(n || 0);
const fmtDate = iso => {
  if (!iso) return '';
  const [y, m, d] = iso.split('-').map(Number);
  if (!d) return new Date(y, (m || 1) - 1, 1).toLocaleDateString('en-CA', { year: 'numeric', month: 'short' });
  return new Date(y, m - 1, d).toLocaleDateString('en-CA', { year: 'numeric', month: 'short', day: 'numeric' });
};
const safeUrl = u => (typeof u === 'string' && /^https:\/\/[^\s<>"']+$/i.test(u) ? u : (typeof u === 'string' && /^http:\/\/[^\s<>"']+$/i.test(u) ? u : ''));
const popcount = n => { let c = 0; while (n) { c += n & 1; n >>>= 1; } return c; };

function shardOf(id) { // must match shard_of() in process_data.py
  let h = 0;
  for (const ch of id) h = (Math.imul(h, 31) + ch.codePointAt(0)) >>> 0;
  return h % SHARDS;
}

function statusLabel(st) {
  if (st === 'NULL/UMBRELLA') return 'Related-company group';
  if (st === 'NULL/TarionConviction') return 'Charged/convicted (unlicensed)';
  return st.replace(/\bLicense\b/, 'Licence');
}
function statusClass(st) {
  if (st === 'Licensed') return ['b-good', '✓'];
  if (st.startsWith('Licensed')) return ['b-warn', '!'];
  if (st === 'NULL/UMBRELLA') return ['b-group', '◇'];
  if (st === 'Revoked' || st === 'Refused' || st === 'Suspended' || st === 'NULL/TarionConviction' || st === 'Unlicensed') return ['b-bad', '✕'];
  return ['b-off', '○'];
}
function badge(st) {
  const [cls, icon] = statusClass(st);
  return `<span class="badge ${cls}"><i aria-hidden="true">${icon}</i>${esc(statusLabel(st))}</span>`;
}
function ratingClass(r) {
  if (r == null) return 's-none';
  if (r >= 4) return 's-good';
  if (r >= 3) return 's-avg';
  if (r >= 2) return 's-warn';
  return 's-bad';
}
function ratingLabel(r) {
  if (r == null) return 'Not rated';
  if (r >= 4.5) return 'Excellent';
  if (r >= 4) return 'Above average';
  if (r >= 3) return 'Average';
  if (r >= 2) return 'Below average';
  return 'Poor';
}
function scoreRing(b, big = false) {
  const cls = ratingClass(b.r);
  if (b.r == null) return `<span class="score ${cls}${big ? ' big' : ''}" aria-label="Not rated"><b>NR</b>${big ? '<small>not rated</small>' : ''}</span>`;
  return `<span class="score ${cls}${big ? ' big' : ''}" aria-label="Rating ${b.r} out of 5, ${ratingLabel(b.r)}"><b>${b.r.toFixed(1)}</b><small>${big ? 'out of 5' : '/5'}</small></span>`;
}
function confDots(cf) {
  const label = ['Low', 'Medium', 'High'][cf] || '';
  let dots = '';
  for (let i = 0; i < 3; i++) dots += `<span class="${i <= cf ? 'on' : 'off'}">●</span>`;
  return `<span class="conf" title="${label} confidence">${dots}<span class="sr-only">${label} confidence</span></span>`;
}
function flagChips(f) {
  if (!f) return '';
  return FLAG_INFO.filter(([bit]) => f & bit)
    .map(([, label, sev, icon]) => `<span class="flag f-${sev}"><i aria-hidden="true">${icon}</i>${label}</span>`).join('');
}
function officialUrl(b) {
  const id = encodeURIComponent(b.id);
  if (b.k === 'u') return `${OBD}/umbrella/${id}`;
  if (b.k === 'x') return `${OBD}/unlicensed/${id}`;
  return `${OBD}/profile/${id}`;
}
function homesOf(b) { return Math.max(b.h || 0, b.gh || 0); }

// ---------- data ----------
async function loadIndex() {
  const resp = await fetch('data/index.json');
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  const data = await resp.json();
  state.meta = data.meta;
  state.all = data.b;
  for (const b of state.all) {
    b._s = [b.n, b.op, b.aka, b.c, b.un, b.id].filter(Boolean).join(' \u0001 ').toLowerCase();
    b._fc = popcount((b.f || 0) & ~F.BARRED);
    state.byId.set(b.id, b);
  }
}
function loadShard(n) {
  if (!state.shards.has(n)) {
    const p = fetch(`data/d/${String(n).padStart(2, '0')}.json`)
      .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
      .catch(e => { state.shards.delete(n); throw e; });
    state.shards.set(n, p);
  }
  return state.shards.get(n);
}
async function loadDetail(id) {
  const shard = await loadShard(shardOf(id));
  return shard[id] || {};
}

// ---------- filters / URL state ----------
function readUrl() {
  const p = new URLSearchParams(location.search);
  for (const k of Object.keys(DEFAULTS)) state.f[k] = p.has(k) ? p.get(k) : DEFAULTS[k];
  if (!(state.f.st in STATUS_GROUPS)) state.f.st = DEFAULTS.st;
}
function writeUrl() {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(state.f)) if (v !== DEFAULTS[k]) p.set(k, v);
  const qs = p.toString();
  history.replaceState(history.state, '', location.pathname + (qs ? '?' + qs : '') + location.hash);
}
function syncControls() {
  $('#q').value = state.f.q;
  $('#fStatus').value = state.f.st;
  $('#fRating').value = state.f.r;
  $('#fHomes').value = state.f.h;
  $('#fCity').value = state.f.city;
  $('#fFlags').checked = state.f.fl === '1';
  for (const c of $$('.chip[data-sort]')) c.setAttribute('aria-pressed', String(c.dataset.sort === state.f.sort));
}

function applyFilters() {
  const f = state.f;
  const tokens = f.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const qid = f.q.trim().toUpperCase();
  const stFn = STATUS_GROUPS[f.st] || STATUS_GROUPS.all;
  const city = f.city.trim().toLowerCase();
  const minH = +f.h || 0;
  // A licence-number search ignores the status filter so "B12345" always finds the builder.
  const exact = state.byId.get(qid);
  const out = [];
  for (const b of state.all) {
    if (!exact && !stFn(b.st)) continue;
    if (exact && b !== exact) continue;
    if (tokens.length && !tokens.every(t => b._s.includes(t))) continue;
    if (city && (b.c || '').toLowerCase() !== city) continue;
    if (minH && homesOf(b) < minH) continue;
    if (f.fl === '1' && !b.f) continue;
    if (f.r) {
      const r = b.r;
      if (f.r === 'rated' && r == null) continue;
      if (f.r === 'own' && (r == null || b.g)) continue;
      if (f.r === 'unrated' && r != null) continue;
      if (f.r === 'lt3' && !(r != null && r < 3)) continue;
      if ((f.r === '4' || f.r === '3') && !(r != null && r >= +f.r)) continue;
    }
    out.push(b);
  }
  sortList(out, f.sort);
  state.filtered = out;
  state.shown = 0;
  renderList(true);
}

const byName = (a, b) => a.n.localeCompare(b.n, 'en-CA', { sensitivity: 'base' });
function sortList(arr, sort) {
  const rated = (a, b, dir) => {
    const ra = a.r ?? null, rb = b.r ?? null;
    if (ra == null && rb == null) return homesOf(b) - homesOf(a) || byName(a, b);
    if (ra == null) return 1;
    if (rb == null) return -1;
    // Same rating: a company's own record beats a borrowed group record, then more evidence first.
    return dir * (ra - rb) || (a.g ? 1 : 0) - (b.g ? 1 : 0) || (b.cf ?? -1) - (a.cf ?? -1) || homesOf(b) - homesOf(a) || byName(a, b);
  };
  const cmp = {
    'rating-desc': (a, b) => rated(a, b, -1),
    'rating-asc': (a, b) => rated(a, b, 1),
    'homes-desc': (a, b) => homesOf(b) - homesOf(a) || byName(a, b),
    'flags-desc': (a, b) => b._fc - a._fc || (a.r ?? 9) - (b.r ?? 9) || byName(a, b),
    'newest': (a, b) => (b.y || 0) - (a.y || 0) || byName(a, b),
    'name': byName,
  }[sort] || ((a, b) => rated(a, b, -1));
  arr.sort(cmp);
}

// ---------- list rendering ----------
function cardHtml(b) {
  const homes = homesOf(b);
  let homesTxt = homes ? `${fmtN(homes)} homes${b.g ? ' (group)' : ''}` : 'No homes under warranty';
  if (b.k === 'u' && b.m) homesTxt += ` · ${fmtN(b.m)} companies`;
  const sub = [b.op, b.aka && `also: ${b.aka}`].filter(Boolean).map(esc).join(' · ');
  return `<button type="button" class="card" data-id="${esc(b.id)}" aria-current="${b.id === state.selected}">
    ${scoreRing(b)}
    <span class="main">
      <span class="name">${esc(b.n)}</span>
      ${sub ? `<span class="op">${sub}</span>` : ''}
      <span class="meta">${badge(b.st)}${b.c ? `<span>${esc(b.c)}</span>` : ''}${b.un ? `<span title="Related-company group">◇ ${esc(b.un)}</span>` : ''}</span>
      ${b.f & ~F.BARRED ? `<span class="chips">${flagChips(b.f)}</span>` : ''}
    </span>
    <span class="side"><span>${homesTxt}</span>${b.r != null ? `<span>${b.g ? 'group record · ' : ''}${confDots(b.cf)}</span>` : ''}<span>${esc(b.id)}</span></span>
  </button>`;
}

function renderList(reset) {
  const list = $('#list');
  const total = state.filtered.length;
  if (reset) list.innerHTML = '';
  if (!total) {
    list.innerHTML = `<p class="skeleton">No builders match. Try a different spelling, set Status to "All", or clear the filters.</p>`;
    $('#count').textContent = '0 builders';
    $('#more').hidden = true;
    return;
  }
  const slice = state.filtered.slice(state.shown, state.shown + PAGE);
  list.insertAdjacentHTML('beforeend', slice.map(cardHtml).join(''));
  state.shown += slice.length;
  $('#count').textContent = `${fmtN(total)} builder${total === 1 ? '' : 's'}` + (state.shown < total ? ` · showing ${fmtN(state.shown)}` : '');
  $('#more').hidden = state.shown >= total;
}

// ---------- detail ----------
function openDetail(id, { focus = true } = {}) {
  const b = state.byId.get(id);
  const panel = $('#detail');
  if (!b) {
    state.selected = id; // so closing / navigating away clears the "not found" panel
    panel.hidden = false;
    $('#layout').classList.add('with-detail');
    panel.innerHTML = `<div class="d-head"><h2 id="dTitle" tabindex="-1">Not found</h2><button class="d-close" type="button" aria-label="Close">✕</button></div>
      <div class="d-body"><p>No builder with ID <b>${esc(id)}</b> is in this dataset. Try the <a href="${OBD}/" target="_blank" rel="noopener">official HCRA directory</a>.</p></div>`;
    return;
  }
  state.selected = id;
  for (const c of $$('.card')) c.setAttribute('aria-current', String(c.dataset.id === id));
  panel.hidden = false;
  $('#layout').classList.add('with-detail');
  if (matchMedia('(max-width: 920px)').matches) {
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-modal', 'true');
    document.body.classList.add('sheet-open');
  } else {
    panel.removeAttribute('role');
    panel.removeAttribute('aria-modal');
  }
  panel.innerHTML = detailHead(b) + `<div class="d-body" id="dBody">${ratingSection(b, null)}<p class="skeleton">Loading details…</p></div>`;
  panel.scrollTop = 0;
  if (focus) $('#dTitle').focus({ preventScroll: true });
  document.title = `${b.n} – Ontario Builder Lookup (unofficial)`;
  loadDetail(id).then(d => {
    if (state.selected !== id) return;
    $('#dBody').innerHTML = detailBody(b, d);
  }).catch(err => {
    if (state.selected !== id) return;
    $('#dBody').innerHTML = ratingSection(b, null) + `<p class="error">Couldn't load details (${esc(err.message)}). <button type="button" class="linkish" data-retry="${esc(id)}">Try again</button></p>`;
  });
}

function closeDetail() {
  state.selected = null;
  const panel = $('#detail');
  panel.hidden = true;
  panel.innerHTML = '';
  $('#layout').classList.remove('with-detail');
  document.body.classList.remove('sheet-open');
  for (const c of $$('.card[aria-current="true"]')) c.setAttribute('aria-current', 'false');
  document.title = 'Ontario Builder Lookup (unofficial) – warranty & regulatory records';
}

function detailHead(b) {
  const sub = [b.op && `Operating as ${b.op}`, b.aka && `Also listed as ${b.aka}`].filter(Boolean).map(esc).join('<br>');
  return `<div class="d-head">
    <h2 id="dTitle" tabindex="-1">${esc(b.n)}</h2>
    ${sub ? `<div class="op">${sub}</div>` : ''}
    <div class="meta" style="margin-top:6px">${badge(b.st)}<span>${esc(b.id)}</span>${b.c ? `<span>${esc(b.c)}</span>` : ''}</div>
    <p class="status-note">${esc(STATUS_TEXT[b.st] || '')}</p>
    <div class="d-actions">
      <a class="btn primary" href="${officialUrl(b)}" target="_blank" rel="noopener">Official HCRA profile ↗</a>
      <button type="button" class="btn" data-copy>Copy link</button>
      ${pinButton(b.id)}
    </div>
    <button type="button" class="d-close" aria-label="Close details">✕</button>
  </div>`;
}

function pinButton(id) {
  const on = state.pins.includes(id);
  return `<button type="button" class="btn" data-pin="${esc(id)}" aria-pressed="${on}">${on ? '✓ In compare' : '+ Compare'}</button>`;
}

function ratingSection(b, d) {
  const sb = d && d.sb;
  let basis = '';
  if (b.r == null) {
    basis = b.k === 'u'
      ? 'No homes under warranty across this group, so there is no warranty record to rate.'
      : 'No homes under Tarion warranty for this company or a related group, so there is no warranty record to rate. Check the red flags and licence status instead.';
  } else if (b.g) {
    basis = `Based on the related-company group record: <button type="button" class="linkish" data-open="${esc(b.u)}">${esc(b.un || 'group')}</button>, ${fmtN(b.gh)} homes under warranty. This company has ${fmtN(b.h)} of its own.`;
  } else {
    basis = `Based on this ${b.k === 'u' ? 'group' : 'company'}'s own record: ${fmtN(b.h)} homes under warranty.`;
  }
  const conf = b.r != null ? ` · ${['Low', 'Medium', 'High'][b.cf]} confidence` : '';
  let html = `<section class="d-sec" aria-labelledby="hRating"><h3 id="hRating">Rating (this site's calculation)</h3>
    <div class="rating-row">${scoreRing(b, true)}<div><div class="label">${ratingLabel(b.r)}${conf}</div><div class="basis">${basis}</div></div></div>`;
  if (sb && sb.ws != null) {
    const rows = [[`Warranty record vs Ontario average${sb.basis === 'g' ? ' (group)' : ''}`, sb.ws]];
    for (const [label, delta] of sb.adj || []) rows.push([label, delta]);
    html += `<div class="breakdown">` + rows.map(([l, v], i) =>
      `<span>${esc(l)}</span><span class="v${v < 0 ? ' neg' : ''}">${i === 0 ? v.toFixed(2) : (v > 0 ? '+' : '−') + Math.abs(v).toFixed(2)}</span>`).join('');
    if (sb.cap) html += `<span>Capped: ${esc(sb.cap[0])}</span><span class="v neg">max ${sb.cap[1].toFixed(1)}</span>`;
    html += `<span class="tot"><b>Rating</b> (clamped 0.5–5)</span><span class="v tot">${sb.final.toFixed(1)}</span></div>`;
    html += rrBars(sb);
  } else if (sb && sb.adj && sb.adj.length) {
    html += `<p class="fetch-note">Red flags that would count against a rating:</p><div class="breakdown" style="margin-top:4px">` +
      sb.adj.map(([l, v]) => `<span>${esc(l)}</span><span class="v neg">${v ? '−' + Math.abs(v).toFixed(2) : ''}</span>`).join('') + `</div>`;
  }
  return html + `</section>`;
}

function rrBars(sb) {
  const pop = state.meta.pop;
  const rows = [['cc', 'Conciliations'], ['mi', 'Minor claims'], ['ma', 'Major structural']];
  const span = 3; // log2 range shown each side: 1/8x .. 8x
  let html = `<div class="rr" role="list" aria-label="Issue rates compared with Ontario average">`;
  for (const [k, label] of rows) {
    const rr = sb.rr[k];
    const v = Math.max(-span, Math.min(span, Math.log2(rr)));
    const w = (Math.abs(v) / span) * 50;
    const raw = sb.h ? (sb[k] / sb.h) * 100 : 0;
    const tip = `${fmtN(sb[k])} in ${fmtN(sb.h)} homes (${raw.toFixed(2)} per 100). Ontario average ${pop[k].toFixed(k === 'ma' ? 4 : 2)} per 100. Adjusted for sample size: ${rr.toFixed(2)}× the average.`;
    html += `<span role="listitem">${label}</span>
      <span class="rr-track" title="${esc(tip)}"><span class="rr-bar ${v < 0 ? 'better' : 'worse'}" style="width:${w.toFixed(1)}%"></span></span>
      <span class="rr-fig" title="${esc(tip)}">${rr.toFixed(2)}×</span>`;
  }
  html += `<span class="rr-axis" aria-hidden="true"><span>fewer issues</span><span>Ontario avg</span><span>more issues</span></span></div>`;
  return html;
}

function warrantyTable(b, d) {
  const own = d.own;
  const group = b.u && b.k !== 'u' ? state.byId.get(b.u) : null;
  if (!own && !group) return '';
  const cols = [[b.k === 'u' ? 'This group' : 'This company', own]];
  let groupNote = '';
  if (group && group.h) groupNote = `<p class="fetch-note">Group record: ${fmtN(group.h)} homes under warranty across <button type="button" class="linkish" data-open="${esc(group.id)}">${esc(group.n)}</button>. Open it for the group's full numbers.</p>`;
  const rows = [
    ['Homes under warranty', o => o ? `${fmtN(o.h)}${o.h ? ` <span class="muted">(${fmtN(o.fh)} freehold, ${fmtN(o.co)} condo)</span>` : ''}` : '–'],
    ['Chargeable conciliations', o => o ? fmtN(o.cc) : '–'],
    ['Minor claims paid', o => o ? `${fmtN(o.mi)}${o.mia ? ` <span class="muted">(${money.format(o.mia)})</span>` : ''}` : '–'],
    ['Major structural claims paid', o => o ? `${fmtN(o.ma)}${o.maa ? ` <span class="muted">(${money.format(o.maa)})</span>` : ''}` : '–'],
    ['Total paid in claims', o => o ? money.format(o.tca || 0) : '–'],
    ['Owed to Tarion (>30 days)', o => o ? (o.owed ? `<b>${money.format(o.owed)}</b>${o.breach || o.tab ? ` <span class="muted">(breach ${money.format(o.breach)}, TAB ${money.format(o.tab)})</span>` : ''}` : money.format(0)) : '–'],
  ];
  let html = `<section class="d-sec"><h3>Warranty record (Tarion, homes under warranty)</h3><dl class="kv">`;
  for (const [label, fn] of rows) html += `<dt>${label}</dt><dd>${fn(own)}</dd>`;
  return html + `</dl>${groupNote}</section>`;
}

function listSection(title, items, fn, extra = '') {
  if (!items || !items.length) return '';
  return `<section class="d-sec"><h3>${title} (${items.length})</h3>${extra}${items.map(fn).join('')}</section>`;
}

function detailBody(b, d) {
  let html = ratingSection(b, d);

  // Red flags first – they matter most to a buyer.
  html += listSection('HCRA Notices of Proposal & orders', d.nops, n => `<div class="item">
      <div class="when">${esc(fmtDate(n.d))}${n.h ? ` · ${esc(n.h)}` : ''}</div>
      <div><b>${esc(n.a || n.doc)}</b>${n.b ? ` <span class="muted">(${esc(n.b)})</span>` : ''}</div>
      ${safeUrl(n.url) ? `<a href="${esc(safeUrl(n.url))}" target="_blank" rel="noopener">${esc(n.doc || 'HCRA document')} ↗</a>` : ''}</div>`);
  html += listSection('Insolvency', d.insolvency, i => `<div class="item">
      <div class="when">${esc(fmtDate(i.d))}${i.end ? ` · ended ${esc(fmtDate(i.end))}` : ' · ongoing'}</div>
      <div><b>${esc(i.type || 'Insolvency proceeding')}</b>${i.firm ? ` · ${esc(i.firm)}` : ''}</div>
      ${i.proj ? `<div class="muted">Projects: ${esc(i.proj)}</div>` : ''}
      ${safeUrl(i.url) ? `<a href="${esc(safeUrl(i.url))}" target="_blank" rel="noopener">HCRA document ↗</a>` : ''}</div>`);
  html += listSection('Licence conditions', d.conditions, c => `<div class="item">
      ${c.d ? `<div class="when">Effective ${esc(fmtDate(c.d))}</div>` : ''}<div class="pre">${esc(c.t)}</div></div>`);
  if (d.charges && d.charges.length) {
    html += `<section class="d-sec"><h3>Charges & convictions (${d.charges.length})</h3><div class="table-wrap"><table class="tbl compact">
      <thead><tr><th scope="col">Charged</th><th scope="col">Offence</th><th scope="col">Outcome</th><th scope="col" class="num">Fine</th></tr></thead><tbody>` +
      d.charges.map(c => `<tr${c.s === 'convicted' ? ' class="hl"' : ''}><td>${esc(fmtDate(c.cd))}</td><td>${esc(c.t)}</td>
        <td>${esc(c.dt || (c.s === 'charged' ? 'Not yet resolved' : ''))}${c.dd ? `<div class="muted">${esc(fmtDate(c.dd))}</div>` : ''}</td>
        <td class="num">${c.fine ? money.format(c.fine) : ''}</td></tr>`).join('') + `</tbody></table></div></section>`;
  }

  html += warrantyTable(b, d);

  if (d.condos && d.condos.length) {
    html += `<section class="d-sec"><h3>Condo projects (${d.condos.length})</h3><div class="table-wrap"><table class="tbl compact">
      <thead><tr><th scope="col">Project</th><th scope="col">Status</th><th scope="col" class="num">Units</th><th scope="col" class="num">Terminated</th></tr></thead><tbody>` +
      d.condos.map(c => {
        const cancelled = /cancel/i.test(c.st);
        return `<tr${cancelled ? ' class="hl"' : ''}><td><b>${esc(c.n)}</b><div class="muted">${esc([c.addr, c.loc].filter(Boolean).join(', '))}</div>
          ${c.why ? `<div class="muted">Reason: ${esc(c.why)}</div>` : ''}</td>
          <td>${esc(c.st || '–')}${c.d ? `<div class="muted">${esc(fmtDate(c.d))}</div>` : ''}</td>
          <td class="num">${c.u ? fmtN(c.u) : ''}</td><td class="num">${c.term ? fmtN(c.term) : ''}</td></tr>`;
      }).join('') + `</tbody></table></div></section>`;
  }

  if (d.mem && d.mem.length) {
    html += `<section class="d-sec"><h3>Member companies (${d.mem.length})</h3><ul class="members">` +
      d.mem.map(m => {
        const known = state.byId.has(m.id);
        const name = esc(m.n || m.id);
        return `<li>${known ? `<button type="button" class="linkish" data-open="${esc(m.id)}">${name}</button>` : `<span>${name}</span>`}
          ${m.st ? badge(m.st) : ''}</li>`;
      }).join('') + `</ul></section>`;
  }

  const lic = d.lic || {};
  const kv = [];
  if (lic.first) kv.push(['First licensed', fmtDate(lic.first)]);
  if (lic.exp) kv.push(['Licence expiry', fmtDate(lic.exp) + (lic.renew ? ' · renewal in progress' : '')]);
  if (d.addr) kv.push(['Address', esc(d.addr)]);
  if (d.ph) kv.push(['Phone', `<a href="tel:${esc(d.ph.replace(/[^\d+]/g, ''))}">${esc(d.ph)}</a>`]);
  if (d.em) kv.push(['Email', `<a href="mailto:${esc(d.em)}">${esc(d.em)}</a>`]);
  if (safeUrl(d.web)) kv.push(['Website', `<a href="${esc(safeUrl(d.web))}" target="_blank" rel="noopener nofollow">${esc(d.web.replace(/^https?:\/\//, ''))}</a>`]);
  if (b.un && b.k !== 'u') kv.push(['Related group', `<button type="button" class="linkish" data-open="${esc(b.u)}">${esc(b.un)}</button>`]);
  if (kv.length) html += `<section class="d-sec"><h3>Licence & contact</h3><dl class="kv">${kv.map(([k, v]) => `<dt>${k}</dt><dd>${k.startsWith('First') || k.startsWith('Licence') ? esc(v) : v}</dd>`).join('')}</dl></section>`;

  html += `<p class="fetch-note">Details fetched from HCRA on ${esc(fmtDate(d.fx) || 'an unknown date')}. HCRA's official profile is always the authority.</p>`;
  return html;
}

// ---------- recent actions ----------
let recentLoading = null;
async function showRecent() {
  if (recentLoading) return recentLoading;
  recentLoading = loadRecent().finally(() => { recentLoading = null; });
  return recentLoading;
}
async function loadRecent() {
  const tbody = $('#recentTbl tbody');
  if (!state.recent) {
    tbody.innerHTML = '<tr><td colspan="5" class="skeleton">Loading…</td></tr>';
    try {
      const r = await fetch('data/recent.json');
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      state.recent = await r.json();
    } catch (e) {
      tbody.innerHTML = `<tr><td colspan="5" class="error">Couldn't load recent actions (${esc(e.message)}).</td></tr>`;
      return;
    }
    if (state.recent.date) $('#recentIntro').insertAdjacentHTML('beforeend', ` Fetched ${esc(fmtDate(state.recent.date))}.`);
  }
  renderRecent();
}
function renderRecent() {
  const q = $('#recentQ').value.trim().toLowerCase();
  const items = state.recent.items.filter(i => !q || `${i.n} ${i.id} ${i.a} ${i.h} ${i.st}`.toLowerCase().includes(q));
  $('#recentTbl tbody').innerHTML = items.map(i => {
    const known = state.byId.get(i.id);
    const who = known ? `<button type="button" class="linkish" data-open="${esc(i.id)}">${esc(i.n || known.n)}</button>` : esc(i.n);
    return `<tr><td>${esc(fmtDate(i.d))}</td><td>${who}<div class="muted">${esc(i.id)}</div></td><td>${esc(i.h)}${i.a && i.a !== i.h ? `<div class="muted">${esc(i.a)}</div>` : ''}</td>
      <td>${i.st ? badge(i.st) : ''}</td><td>${safeUrl(i.url) ? `<a href="${esc(safeUrl(i.url))}" target="_blank" rel="noopener">${esc(i.doc || 'Document')} ↗</a>` : ''}</td></tr>`;
  }).join('') || '<tr><td colspan="5" class="skeleton">No matching actions.</td></tr>';
}

// ---------- compare ----------
function renderTray() {
  const tray = $('#tray');
  const n = state.pins.length;
  tray.hidden = n === 0 || (location.hash || '').startsWith('#/compare');
  $('#trayCount').textContent = `${n} builder${n === 1 ? '' : 's'} selected`;
}
function togglePin(id) {
  const i = state.pins.indexOf(id);
  if (i >= 0) state.pins.splice(i, 1);
  else if (state.pins.length >= MAX_PINS) { alert(`You can compare up to ${MAX_PINS} builders. Remove one first.`); return; }
  else state.pins.push(id);
  savePins();
  for (const btn of $$(`[data-pin="${CSS.escape(id)}"]`)) btn.outerHTML = pinButton(id);
  if ((location.hash || '').startsWith('#/compare')) renderCompare();
}
const per100 = (n, h) => (h ? ((n / h) * 100).toFixed(2) : '–');
async function renderCompare() {
  const host = $('#compareBody');
  const pins = state.pins.filter(id => state.byId.has(id));
  if (!pins.length) {
    host.innerHTML = `<p class="muted">Nothing to compare yet. Open a builder and choose <b>+ Compare</b> (up to ${MAX_PINS}).</p>`;
    return;
  }
  host.innerHTML = '<p class="skeleton">Loading…</p>';
  try {
    host.innerHTML = await compareTable(pins);
  } catch (e) {
    host.innerHTML = `<p class="error">Couldn't build the comparison (${esc(e.message)}).</p>`;
  }
  $('#compareShare').dataset.url = location.origin + location.pathname + '#/compare/' + encodeURIComponent(pins.join(','));
}
async function compareTable(pins) {
  const rows = await Promise.all(pins.map(async id => [state.byId.get(id), await loadDetail(id).catch(() => ({}))]));
  const flagsText = f => FLAG_INFO.filter(([bit]) => f & bit).map(([, l]) => l);
  const defs = [
    ['Licence status', (b) => badge(b.st)],
    ['Rating', (b) => `${scoreRing(b)} <div>${ratingLabel(b.r)}${b.r != null ? ` · ${['low', 'medium', 'high'][b.cf]} confidence` : ''}</div>`],
    ['Record used', (b) => (b.r == null ? '–' : b.g ? `Group: ${esc(b.un || '')}` : 'Own')],
    ['Homes under warranty', (b, d) => (d.sb && d.sb.rr ? fmtN(d.sb.h) + (d.sb.basis === 'g' ? ' (group)' : '') : fmtN(b.h))],
    ['Conciliations / 100 homes', (b, d) => (d.sb && d.sb.rr ? `${per100(d.sb.cc, d.sb.h)} <span class="muted">(${d.sb.rr.cc.toFixed(2)}× avg)</span>` : '–')],
    ['Minor claims / 100 homes', (b, d) => (d.sb && d.sb.rr ? `${per100(d.sb.mi, d.sb.h)} <span class="muted">(${d.sb.rr.mi.toFixed(2)}× avg)</span>` : '–')],
    ['Major claims / 100 homes', (b, d) => (d.sb && d.sb.rr ? `${per100(d.sb.ma, d.sb.h)} <span class="muted">(${d.sb.rr.ma.toFixed(2)}× avg)</span>` : '–')],
    ['Owed to Tarion', (b, d) => {
      if (d.sb && d.sb.owed) return money.format(d.sb.owed) + (d.sb.owedBy === 'g' ? ' <span class="muted">(group)</span>' : '');
      return money.format((d.own && d.own.owed) || 0);
    }],
    ['Red flags', (b) => (flagsText(b.f || 0).length ? flagChips(b.f) : 'None')],
    ['HCRA notices', (b, d) => fmtN((d.nops || []).length)],
    ['Charges / convictions', (b, d) => `${fmtN((d.charges || []).filter(c => c.s === 'charged').length)} / ${fmtN((d.charges || []).filter(c => c.s === 'convicted').length)}`],
    ['Cancelled condo projects', (b, d) => fmtN((d.condos || []).filter(c => /cancel/i.test(c.st)).length)],
    ['First licensed', (b, d) => esc(fmtDate((d.lic || {}).first) || '–')],
    ['Licence expiry', (b, d) => esc(fmtDate((d.lic || {}).exp) || '–')],
    ['City', (b) => esc(b.c || '–')],
    ['Official profile', (b) => `<a href="${officialUrl(b)}" target="_blank" rel="noopener">HCRA ↗</a>`],
  ];
  let html = `<div class="table-wrap"><table class="tbl compare"><thead><tr><th scope="col"><span class="sr-only">Measure</span></th>` +
    rows.map(([b]) => `<th scope="col"><button type="button" class="linkish" data-open="${esc(b.id)}">${esc(b.n)}</button>
      <div class="muted">${esc(b.id)}</div><button type="button" class="chip" data-pin="${esc(b.id)}">Remove</button></th>`).join('') +
    `</tr></thead><tbody>`;
  for (const [label, fn] of defs) html += `<tr><th scope="row">${label}</th>${rows.map(([b, d]) => `<td>${fn(b, d)}</td>`).join('')}</tr>`;
  return html + `</tbody></table></div>`;
}

// ---------- CSV export ----------
function csvCell(v) {
  let s = String(v ?? '');
  if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;           // spreadsheet formula injection guard
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}
function downloadCsv() {
  const head = ['licence_or_id', 'name', 'operating_name', 'status', 'city', 'related_group', 'rating', 'rating_basis',
    'confidence', 'homes_under_warranty_own', 'homes_under_warranty_basis', 'red_flags', 'first_licensed_year', 'hcra_profile'];
  const lines = [head.join(',')];
  for (const b of state.filtered) {
    const flags = FLAG_INFO.filter(([bit]) => (b.f || 0) & bit).map(([, l]) => l).join('; ');
    lines.push([b.id, b.n, b.op || '', statusLabel(b.st), b.c || '', b.un || '', b.r ?? '', b.r == null ? '' : b.g ? 'group' : 'own',
      b.r == null ? '' : ['low', 'medium', 'high'][b.cf], b.h || 0, homesOf(b), flags, b.y || '', officialUrl(b)].map(csvCell).join(','));
  }
  const blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `ontario-builders-${state.meta.listDate}.csv`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// ---------- routing ----------
function route() {
  const h = location.hash || '#/';
  let view = 'search';
  if (h.startsWith('#/recent')) view = 'recent';
  else if (h.startsWith('#/about')) view = 'about';
  else if (h.startsWith('#/compare')) view = 'compare';
  for (const v of ['search', 'recent', 'about', 'compare']) $(`#view-${v}`).hidden = v !== view;
  for (const a of $$('.tabs a')) {
    if (a.dataset.view === view) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  }
  if (view === 'recent') showRecent();
  if (view === 'compare') {
    const ids = (h.match(/^#\/compare\/(.+)$/) || [])[1];
    if (ids) {
      state.pins = decodeURIComponent(ids).split(',').filter(id => state.byId.has(id)).slice(0, MAX_PINS);
      savePins();
    }
    renderCompare();
  }
  const m = h.match(/^#\/b\/(.+)$/);
  if (m) {
    const id = decodeURIComponent(m[1]);
    if (state.selected !== id) openDetail(id);
  } else if (state.selected) {
    closeDetail();
  }
}
function go(hash) {
  if (location.hash !== hash) history.pushState(null, '', location.pathname + location.search + hash);
  route();
  renderTray();
}

// ---------- init ----------
function fillMeta() {
  const m = state.meta;
  $('#kLicensed').textContent = fmtN(m.licensed);
  $('#kRated').textContent = `${fmtN(m.ratedLicensed)} (${Math.round((m.ratedLicensed / m.licensed) * 100)}%)`;
  $('#kMedian').textContent = m.medianLicensed != null ? m.medianLicensed.toFixed(1) + ' / 5' : '–';
  $('#kDate').textContent = fmtDate(m.listDate);
  for (const el of $$('[data-pop]')) {
    const k = el.dataset.pop;
    el.textContent = m.pop[k].toFixed(k === 'ma' ? 4 : 2);
  }
  for (const el of $$('[data-param]')) {
    const v = m.params[el.dataset.param];
    if (v != null) el.textContent = v;
  }
  if (m.oldestFetch) $('#oldestFetch').textContent = `as long ago as ${fmtDate(m.oldestFetch)}`;
  $('#genInfo').textContent = `Site data generated ${fmtDate(m.generated.slice(0, 10))} from ${fmtN(m.total)} HCRA directory entries. Ontario averages are from ${fmtN(m.popHomes)} homes under warranty with currently licensed builders.`;
  $('#footDates').textContent = `Builder list as of ${fmtDate(m.listDate)}.`;
  const cities = new Map();
  for (const b of state.all) if (b.c && b.st.startsWith('Licensed')) cities.set(b.c, (cities.get(b.c) || 0) + 1);
  $('#cityList').innerHTML = [...cities.entries()].filter(([, n]) => n >= 2).sort((a, b) => b[1] - a[1]).slice(0, 400)
    .map(([c]) => `<option value="${esc(c)}">`).join('');
}

function bind() {
  let t;
  $('#q').addEventListener('input', e => {
    clearTimeout(t);
    t = setTimeout(() => { state.f.q = e.target.value; writeUrl(); applyFilters(); }, 160);
  });
  const onChange = (sel, key, val = el => el.value) => $(sel).addEventListener('change', e => {
    state.f[key] = val(e.target); writeUrl(); applyFilters();
  });
  onChange('#fStatus', 'st');
  onChange('#fRating', 'r');
  onChange('#fHomes', 'h');
  onChange('#fFlags', 'fl', el => (el.checked ? '1' : ''));
  $('#fCity').addEventListener('change', e => { state.f.city = e.target.value; writeUrl(); applyFilters(); });
  $('.sortbar').addEventListener('click', e => {
    const c = e.target.closest('.chip[data-sort]');
    if (!c) return;
    state.f.sort = c.dataset.sort; syncControls(); writeUrl(); applyFilters();
  });
  $('#resetBtn').addEventListener('click', () => { state.f = { ...DEFAULTS }; syncControls(); writeUrl(); applyFilters(); $('#q').focus(); });
  $('#more').addEventListener('click', () => renderList(false));
  if ('IntersectionObserver' in window) {
    new IntersectionObserver(es => {
      if (es.some(e => e.isIntersecting) && state.shown < state.filtered.length && !$('#view-search').hidden) renderList(false);
    }, { rootMargin: '600px' }).observe($('#sentinel'));
  }
  document.addEventListener('click', e => {
    const card = e.target.closest('.card');
    if (card) {
      state.lastFocus = card;
      const id = card.dataset.id;
      return go(state.selected === id ? '#/' : `#/b/${encodeURIComponent(id)}`);
    }
    const open = e.target.closest('[data-open]');
    if (open) { e.preventDefault(); return go(`#/b/${encodeURIComponent(open.dataset.open)}`); }
    if (e.target.closest('.d-close')) {
      go('#/');
      if (state.lastFocus && document.contains(state.lastFocus)) state.lastFocus.focus();
      return;
    }
    const retry = e.target.closest('[data-retry]');
    if (retry) { const id = retry.dataset.retry; state.selected = null; return openDetail(id); }
    const pin = e.target.closest('[data-pin]');
    if (pin) return togglePin(pin.dataset.pin);
    if (e.target.closest('#trayClear')) { state.pins = []; savePins(); for (const b of $$('[data-pin]')) b.outerHTML = pinButton(b.dataset.pin); return; }
    if (e.target.closest('#csvBtn')) return downloadCsv();
    const share = e.target.closest('#compareShare');
    if (share) {
      const url = share.dataset.url || location.href;
      (navigator.clipboard ? navigator.clipboard.writeText(url) : Promise.reject())
        .then(() => { share.textContent = 'Link copied'; }, () => { window.prompt('Copy this link:', url); });
      return;
    }
    const copy = e.target.closest('[data-copy]');
    if (copy) {
      const url = location.href;
      (navigator.clipboard ? navigator.clipboard.writeText(url) : Promise.reject())
        .then(() => { copy.textContent = 'Link copied'; }, () => { window.prompt('Copy this link:', url); });
    }
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && state.selected) { go('#/'); if (state.lastFocus) state.lastFocus.focus(); }
    if (e.key === '/' && document.activeElement === document.body) { e.preventDefault(); $('#q').focus(); }
  });
  $('#recentQ').addEventListener('input', () => state.recent && renderRecent());
  window.addEventListener('popstate', () => { route(); renderTray(); });
  window.addEventListener('hashchange', () => { route(); renderTray(); });
}

async function init() {
  readUrl();
  syncControls();
  bind();
  try {
    await loadIndex();
  } catch (e) {
    $('#count').innerHTML = `<span class="error">Couldn't load builder data (${esc(e.message)}). <a href="">Reload</a></span>`;
    return;
  }
  fillMeta();
  applyFilters();
  route();
  renderTray();
}

init();
