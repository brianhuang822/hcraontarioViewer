/* Ontario Builder Lookup – unofficial viewer for HCRA Ontario Builder Directory data.
   No dependencies. Data: data/index.json (meta + licensed builders and groups, loaded first),
   data/index-more.json (every other builder, loaded in the background), data/d/NN.json (lazy detail shards),
   data/p/NN.json (lazy people shards), data/recent.json (HCRA actions + status changes),
   data/projects.json (condo projects), data/insights.json (province-wide figures).
   The deposit rules are in deposit.js, loaded first. */
'use strict';

const SHARDS = 64;
const PAGE = 40;
const OBD = 'https://obd.hcraontario.ca';

const F = { CONVICTED: 1, CHARGED: 2, CONDITIONS: 4, NOP: 8, INSOLVENT: 16, OWES: 32, CONDO: 64, BARRED: 128,
  LINKED: 256, PCONV: 512, PHOENIX: 1024 };
// [bit, chip label, severity, icon, filter key, longer description]
const FLAG_INFO = [
  [F.NOP, 'HCRA proposal', 'bad', '⚑', 'nop', 'HCRA has proposed to refuse, revoke or suspend the licence'],
  [F.INSOLVENT, 'Insolvency', 'bad', '⚑', 'insolvent', 'An insolvency proceeding is ongoing'],
  [F.CONVICTED, 'Convicted', 'warn', '⚑', 'convicted', 'Convicted under Ontario new-home law'],
  [F.PCONV, 'Director/officer convicted', 'warn', '⚑', 'pconv', 'A current principal, director or officer has a personal conviction'],
  [F.CHARGED, 'Charged', 'warn', '⚑', 'charged', 'Charge(s) not yet resolved'],
  [F.CONDITIONS, 'Conditions', 'warn', '⚑', 'conditions', 'Conditions on the licence'],
  [F.OWES, 'Owes Tarion', 'warn', '⚑', 'owes', 'Owes Tarion for warranty claims it paid'],
  [F.CONDO, 'Cancelled condo', 'warn', '⚑', 'condo', 'Cancelled condo project(s)'],
  [F.LINKED, 'Linked to problem builder', 'warn', '⚭', 'linked', 'Shares a principal, director or officer with a builder that was revoked, refused, suspended, convicted or insolvent'],
  [F.PHOENIX, 'Licensed after a linked problem', 'warn', '↺', 'phoenix', 'First licensed after a builder sharing one of its principals, directors or officers was revoked, refused, suspended, convicted or insolvent (a "phoenix" pattern; it can be legitimate)'],
];
// How the date of a linked builder's record was established (see problem_date in process_data.py).
// Status dates are when this site first saw the status in HCRA's list, so the action may be older.
const PROBLEM_KIND = {
  conv: 'conviction dated', ins: 'insolvency dated', nop: 'HCRA proposal dated',
  revoked: "on HCRA's list by", refused: "on HCRA's list by", suspended: "on HCRA's list by",
};
const LINK_REASONS = {
  revoked: 'licence revoked', refused: 'licence refused', suspended: 'licence suspended',
  unlicensed: 'convicted of building without a licence', convicted: 'convicted under new-home law',
  insolvency: 'insolvency proceeding', nop: 'HCRA proposal pending', owes: 'owes Tarion $10k+',
};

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

const DEFAULTS = { q: '', st: 'licensed', r: '', h: '0', t: '', np: '', city: '', fl: '', sort: '' };

const state = {
  all: [], byId: new Map(), filtered: [], shown: 0, meta: null, fuzzy: false,
  f: { ...DEFAULTS }, selected: null, lastFocus: null,
  shards: new Map(), pshards: new Map(), recent: null, projects: null, insights: null,
  moreLoaded: false, moreReady: null, moreError: '', partial: false,
  pins: loadPins(), watch: loadWatch(),
};
const MAX_PINS = 4;
const STALE_DAYS = 14;   // the refresh is weekly; two missed runs is worth a warning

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
// Watchlist: {id: {r, st, f, t}} – a snapshot of what the builder looked like when last seen.
function loadWatch() {
  try {
    const v = JSON.parse(localStorage.getItem('obl.watch') || '{}');
    return v && typeof v === 'object' && !Array.isArray(v) ? v : {};
  } catch { return {}; }
}
function saveWatch() {
  try { localStorage.setItem('obl.watch', JSON.stringify(state.watch)); } catch { /* private mode */ }
  renderWatchBadge();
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
// b.wd: the likely range runs from "worse than most" to "better than most", so the score can't say which it is.
const scoreClass = b => (b.wd ? 's-wide' : ratingClass(b.r));
const scoreLabel = b => (b.few ? 'Too little history to rate' : b.wd ? (b.r < 2 ? 'Leans low, but uncertain' : 'Too uncertain to call') : ratingLabel(b.r));
const scoreText = b => (b.few ? 'Too little history' : b.r == null ? 'Not rated' : b.wd ? `about ${b.r.toFixed(1)}/5, uncertain` : `${b.r.toFixed(1)}/5`);
function ratingLabel(r) {
  if (r == null) return 'Not rated';
  if (r >= 4) return 'Better than most';
  if (r >= 3) return 'Above the middle';
  if (r >= 2) return 'Below the middle';
  return 'Worse than most';
}
// HCRA counts homes delivered in the current calendar year and the 10 before it, as of the day a
// record was fetched. Older copies (s0, or a builder with no homes last fetched in another year) start earlier.
const homesSince = b => (b && (b.s0 || (!b.h && b.fx && Number(b.fx.slice(0, 4)) - 10))) || (state.meta && state.meta.params.homesSince) || '';
const deliveredSince = b => { const y = homesSince(b); return y ? `delivered since ${y}` : 'delivered'; };
const PEER_TYPES = { f: 'mostly freehold', c: 'mostly condo', m: 'mixed freehold and condo' };
const HOME_TYPES = { f: 'Mostly freehold', c: 'Mostly condo', m: 'Freehold and condo' };
// Where the rating sits among similar builders ("similar" = kind, home type and size band).
function peerText(b, sb) {
  const p = sb && sb.peer;
  if (!p) return '';
  const who = b.k === 'u' ? 'related-company groups' : 'licensed builders';
  const size = p.hi ? `${fmtN(p.lo)}–${fmtN(p.hi - 1)} homes` : `${fmtN(p.lo)}+ homes`;
  const kind = [PEER_TYPES[p.t], size].filter(Boolean).join(', ');
  const place = p.p >= 99 ? 'almost all' : p.p <= 1 ? 'almost none' : `${p.p}%`;
  return `Rated higher than ${place} of ${fmtN(p.n)} similar ${who} (${kind}), whose main scores have a median of ${p.med.toFixed(1)}.`;
}
// b.v: the same record scored against similar builders only. 3 is the middle one.
function simScore(b) {
  return b.v == null ? '' : `<span class="sim" title="Score against builders of the same home type and size, where 3 is the middle one"><b class="${ratingClass(b.v)}">${b.v.toFixed(1)}</b> vs similar</span>`;
}
function scoreRing(b, big = false) {
  const ring = (label, inner) => `<span class="score ${scoreClass(b)}${big ? ' big' : ''}" aria-label="${label}">${inner}</span>`;
  if (b.few) return ring('Too little history to rate', `<b>–</b><small>too ${b.few === 2 ? 'new' : `few${big ? ' homes' : ''}`}</small>`);
  if (b.r == null) return ring('Not rated', `<b>NR</b>${big ? '<small>not rated</small>' : ''}`);
  return ring(`Rating ${b.wd ? 'about ' : ''}${b.r} out of 5, ${scoreLabel(b).toLowerCase()}`, `<b>${b.r.toFixed(1)}</b><small>${b.wd ? 'unsure' : big ? 'out of 5' : '/5'}</small>`);
}
function flagChips(f) {
  if (!f) return '';
  return FLAG_INFO.filter(([bit]) => f & bit)
    .map(([, label, sev, icon, , desc]) => `<span class="flag f-${sev}" title="${esc(desc)}"><i aria-hidden="true">${icon}</i>${label}</span>`).join('');
}
// Licence and money warnings: b.w is 1 (some) or 2 (serious). They never change the score.
const WARN_LABEL = ['No warnings', 'Warning', 'Serious warning'];
function warnPill(w) {
  return w ? `<span class="warn-pill w${w}"><i aria-hidden="true">⚠\uFE0E</i>${WARN_LABEL[w]}</span>` : '';
}
// b.aw is [1, last year it won] or [0, last year it was a finalist], then 1 if that was its group.
const awardText = aw => `${aw[2] ? 'Group: ' : ''}Tarion award ${aw[0] ? 'winner' : 'finalist'} ${aw[1]}`;
function awardChip(b) {
  return b.aw ? `<span class="flag f-award" title="Homeowners' Choice Award, from Tarion's survey of new-home owners. Not part of the score."><i aria-hidden="true">★</i>${awardText(b.aw)}</span>` : '';
}
// Searches on review sites. Nothing is fetched or stored here: their terms don't allow copying ratings.
function reviewLinks(b) {
  const numbered = /^\d[\d\s.]*(ontario|canada)\b/i;
  const raw = b.op || ((b.g || numbered.test(b.n)) && b.un) || b.n;
  const name = raw.replace(/\([^)]*\)/g, ' ').replace(/[\s,]+(inc|incorporated|ltd|limited|corp|corporation)\b\.?/gi, ' ').replace(/[\s,]+/g, ' ').trim() || raw;
  const q = encodeURIComponent;
  const hint = /home|build|develop|construct|communit|contract/i.test(name) ? '' : ' home builder';   // "Sunrise" alone finds anything
  const place = [b.c, 'Ontario'].filter(Boolean).join(' ');
  return { name, links: [
    ['Google Maps', `https://www.google.com/maps/search/?api=1&query=${q(`${name}${hint} ${place}`)}`],
    ['HomeStars (Google search)', `https://www.google.com/search?q=${q(`site:homestars.com "${name}"${hint}`)}`],
    ['BBB', `https://www.bbb.org/search?find_country=CAN&find_text=${q(name)}&find_loc=${q(b.c ? `${b.c}, ON` : 'Ontario, CAN')}`],
  ] };
}
function officialUrl(b) {
  const id = encodeURIComponent(b.id);
  if (b.k === 'u') return `${OBD}/umbrella/${id}`;
  if (b.k === 'x') return `${OBD}/unlicensed/${id}`;
  return `${OBD}/profile/${id}`;
}
function homesOf(b) { return Math.max(b.h || 0, b.gh || 0); }

// ---------- search text ----------
// Legal-form words and punctuation don't help find a builder: "Mattamy Homes Ltd." == "mattamy homes".
const STOP = new Set(['inc', 'incorporated', 'ltd', 'limited', 'ltee', 'corp', 'corporation', 'co', 'company', 'llc', 'the', 'and', 'of']);
function normText(s) {
  return String(s || '').normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
    .replace(/&/g, ' and ').replace(/['’`]/g, '').replace(/[^a-z0-9]+/g, ' ').trim();
}
function queryTokens(q) {
  const toks = normText(q).split(' ').filter(Boolean);
  const kept = toks.filter(t => !STOP.has(t));
  return kept.length ? kept : toks;
}
function editDistanceWithin(a, b, max) {
  if (Math.abs(a.length - b.length) > max) return false;
  let prev = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    let rowMin = i;
    for (let j = 1; j <= b.length; j++) {
      cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
      if (cur[j] < rowMin) rowMin = cur[j];
    }
    if (rowMin > max) return false;
    prev = cur;
  }
  return prev[b.length] <= max;
}
function wordsOf(b) {
  if (!b._w) b._w = [...new Set(normText([b.n, b.op, b.aka, b.un].filter(Boolean).join(' ')).split(' ').filter(t => t.length > 2 && !STOP.has(t)))];
  return b._w;
}
// Typo-tolerant match: every query word is within 1 edit (2 for long words) of some name word, or a prefix of one.
function fuzzyMatch(b, tokens) {
  const words = wordsOf(b);
  return tokens.every(t => {
    if (t.length < 4) return words.some(w => w.startsWith(t));
    const max = t.length >= 8 ? 2 : 1;
    return words.some(w => w.startsWith(t) || editDistanceWithin(t, w.slice(0, t.length + max), max));
  });
}

// ---------- data ----------
// Licensed builders and groups come first (small, what most visitors need); every other builder
// follows in the background. Anything that needs a full list waits on state.moreReady.
function ingest(rows) {
  for (const b of rows) {
    if (state.byId.has(b.id)) continue;
    b._s = ' ' + normText([b.n, b.op, b.aka, b.c, b.un, b.id].filter(Boolean).join(' | ')) + ' ';
    b._fc = (b.w || 0) * 100 + popcount(b.f || 0);   // serious warnings first, then how many
    state.byId.set(b.id, b);
    state.all.push(b);
  }
}
async function loadIndex() {
  const resp = await fetch('data/index.json');
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  const data = await resp.json();
  state.meta = data.meta;
  ingest(data.b);
  state.moreLoaded = !data.meta.more;
  state.moreReady = state.moreLoaded ? Promise.resolve() : loadMore();
}
async function loadMore() {
  try {
    const r = await fetch('data/index-more.json');
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    ingest((await r.json()).b);
  } catch (e) {
    state.moreError = e.message || 'network error';
  }
  state.moreLoaded = true;
}
// Would the current filters show builders that haven't loaded yet? A search by name also lists the unlicensed.
const wantsMore = f => !['licensed', 'watch', 'groups'].includes(f.st) || (f.st === DEFAULTS.st && !!f.q.trim());
const needsMore = f => !state.moreLoaded && wantsMore(f);
function loadShard(n) {
  if (!state.shards.has(n)) {
    const p = fetch(`data/d/${String(n).padStart(2, '0')}.json`)
      .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
      .catch(e => { state.shards.delete(n); throw e; });
    state.shards.set(n, p);
  }
  return state.shards.get(n);
}
function loadPeopleShard(n) {
  if (!state.pshards.has(n)) {
    const p = fetch(`data/p/${String(n).padStart(2, '0')}.json`)
      .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
      .catch(e => { state.pshards.delete(n); throw e; });
    state.pshards.set(n, p);
  }
  return state.pshards.get(n);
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
  $('#fType').value = state.f.t;
  $('#fNew').value = state.f.np;
  $('#fCity').value = state.f.city;
  $('#fFlags').value = state.f.fl === '1' ? 'any' : state.f.fl;
  syncSort();
}
// The default order is the closest name when there's a search, and the best score when there isn't.
const SORTS = { 'rating-desc': 'Best rated', 'rating-asc': 'Worst rated', 'similar-desc': 'Best vs similar builders', 'homes-desc': 'Most homes',
  'flags-desc': 'Most warnings', newest: 'Newest licence', name: 'Name A–Z' };
function syncSort() {
  const el = $('#fSort'), searching = !!state.f.q.trim(), order = state.f.sort;
  el.innerHTML = Object.entries(searching ? { '': 'Best match', ...SORTS } : SORTS).map(([k, l]) => `<option value="${k}">${l}</option>`).join('');
  el.value = order || (searching ? '' : 'rating-desc');
}
const FILTERS = ['st', 'r', 'h', 't', 'np', 'city', 'fl'];
function syncFilterCount() {
  const n = FILTERS.filter(k => state.f[k] !== DEFAULTS[k]).length, el = $('#filterCount');
  el.hidden = !n;
  el.textContent = n;
  el.setAttribute('aria-label', `${n} on`);
}

function flagTest(fl) {
  if (!fl) return null;
  if (fl === '1' || fl === 'any') return b => b.w;
  if (fl === 'none') return b => !b.w;
  if (fl === 'serious') return b => b.w === 2;
  if (fl === 'notserious') return b => b.w !== 2;
  const info = FLAG_INFO.find(x => x[4] === fl);
  return info ? b => (b.f || 0) & info[0] : null;
}
function applyFilters() {
  const f = state.f;
  const tokens = queryTokens(f.q);
  const qid = f.q.trim().toUpperCase();
  const stFn = STATUS_GROUPS[f.st] || STATUS_GROUPS.all;
  const city = f.city.trim().toLowerCase();
  const minH = +f.h || 0;
  const flFn = flagTest(f.fl);
  // A licence-number search ignores the status filter so "B12345" always finds the builder.
  const exact = state.byId.get(qid);
  const anyStatus = f.st === DEFAULTS.st && tokens.length && !exact;     // the licensed come first, then the rest
  const passes = b => {
    if (!exact && !anyStatus && !stFn(b.st)) return false;
    if (exact && b !== exact) return false;
    if (city && (b.c || '').toLowerCase() !== city) return false;
    if (minH && homesOf(b) < minH) return false;
    if (f.t && b.t !== f.t) return false;
    if (f.np && !(f.np === 'condo' ? b.ap : f.np === 'page' ? b.pg : b.ap || b.pg)) return false;
    if (flFn && !flFn(b)) return false;
    if (f.r) {
      const r = b.r;
      if (f.r === 'rated' && r == null) return false;
      if (f.r === 'own' && (r == null || b.g)) return false;
      if (f.r === 'few' && !b.few) return false;
      if (f.r === 'unrated' && (r != null || b.few)) return false;
      if (f.r === 'lt3' && !(r != null && r < 3)) return false;
      if ((f.r === '4' || f.r === '3') && !(r != null && r >= +f.r)) return false;
    }
    return true;
  };
  let out = [];
  for (const b of state.all) {
    if (tokens.length && !exact && !tokens.every(t => b._s.includes(' ' + t) || (t.length > 3 && b._s.includes(t)))) continue;
    if (passes(b)) out.push(b);
  }
  // Nothing found: try close spellings before giving up.
  state.fuzzy = false;
  if (!out.length && tokens.length && !exact && tokens.some(t => t.length >= 4)) {
    out = state.all.filter(b => passes(b) && fuzzyMatch(b, tokens));
    state.fuzzy = out.length > 0;
  }
  const current = b => stFn(b.st) || b.k === 'u';
  if (anyStatus) {
    const now = out.filter(current), rest = out.filter(b => !current(b));
    for (const list of [now, rest]) sortList(list, f.sort, tokens);
    out = now.concat(rest);
    state.licensed = now.length;
  } else {
    sortList(out, f.sort, tokens);
    state.licensed = null;
  }
  syncFilterCount();
  state.filtered = out;
  state.shown = 0;
  state.partial = needsMore(f);
  renderList(true);
  projectStrip(f.q);
}
const byName = (a, b) => a.n.localeCompare(b.n, 'en-CA', { sensitivity: 'base' });
// How well a builder's own names answer the search: 0 starts with it, 1 has all of it, 2 matched on city, group or licence number.
function nameMatch(b, tokens) {
  const names = [b.n, b.op, b.aka].filter(Boolean).map(v => ' ' + normText(v));
  if (names.some(n => n.startsWith(' ' + tokens.join(' ')))) return 0;
  return tokens.every(t => names.some(n => n.includes(' ' + t))) ? 1 : 2;
}
function sortList(arr, sort, tokens = []) {
  if (!sort && tokens.length) {
    const rank = new Map(arr.map(b => [b, nameMatch(b, tokens)]));
    return arr.sort((a, b) => rank.get(a) - rank.get(b) || (b.h || 0) - (a.h || 0) || homesOf(b) - homesOf(a) || byName(a, b));
  }
  const similar = (a, b) => (a.v == null) - (b.v == null) || (b.v ?? 0) - (a.v ?? 0) || rated(a, b, -1);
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
    'similar-desc': similar,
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
  let homesTxt = homes ? `${fmtN(homes)} homes${b.g ? ' (group)' : ''}` : 'No homes on record';
  if (b.k === 'u' && b.m) homesTxt += ` · ${fmtN(b.m)} companies`;
  const sub = [b.op, b.aka && `also: ${b.aka}`].filter(Boolean).map(esc).join(' · ');
  return `<button type="button" class="card" data-id="${esc(b.id)}" aria-current="${b.id === state.selected}">
    ${scoreRing(b)}
    <span class="main">
      <span class="name">${esc(b.n)}</span>
      ${sub ? `<span class="op">${sub}</span>` : ''}
      <span class="meta">${badge(b.st)}${b.c ? `<span>${esc(b.c)}</span>` : ''}${b.un ? `<span title="Related-company group">◇ ${esc(b.un)}</span>` : ''}${b.t ? `<span>${HOME_TYPES[b.t]}</span>` : ''}</span>
      ${b.w || b.aw ? `<span class="chips">${warnPill(b.w)}${flagChips(b.f)}${awardChip(b)}</span>` : ''}
    </span>
    <span class="side"><span>${homesTxt}</span>${state.f.sort === 'similar-desc' ? simScore(b) : ''}<span>${esc(b.id)}</span></span>
  </button>`;
}

function renderList(reset) {
  const list = $('#list');
  const total = state.filtered.length;
  if (reset) list.innerHTML = '';
  if (!total) {
    list.innerHTML = state.partial ? '<p class="skeleton">Loading the rest of the builder list…</p>'
      : `<p class="skeleton">No builder matches. Try part of the name or a different spelling${$('#filterCount').hidden ? '' : ', or clear the filters'}.</p>`;
    $('#count').textContent = state.partial ? 'Loading…' : '0 builders';
    $('#more').hidden = true;
    return;
  }
  const slice = state.filtered.slice(state.shown, state.shown + PAGE), at = state.licensed;
  const others = i => (at != null && state.shown + i === at ? `<h3 class="divider">${at ? 'Not licensed now' : 'None with a licence now'} (${fmtN(total - at)})</h3>` : '');
  list.insertAdjacentHTML('beforeend', slice.map((b, i) => others(i) + cardHtml(b)).join(''));
  state.shown += slice.length;
  $('#count').textContent = (state.fuzzy ? 'No exact matches. Close spellings: ' : '') +
    `${fmtN(total)} builder${total === 1 ? '' : 's'}` +
    (state.partial ? ' · loading inactive builders…' : '') +
    (state.moreError && wantsMore(state.f) ? ` · couldn't load inactive builders (${state.moreError})` : '');
  $('#more').hidden = state.shown >= total;
}

// ---------- detail ----------
function openDetail(id, { focus = true } = {}) {
  const b = state.byId.get(id);
  const panel = $('#detail');
  if (!b && !state.moreLoaded) {   // probably an inactive builder that hasn't loaded yet
    state.selected = id;
    panel.hidden = false;
    $('#layout').classList.add('with-detail');
    panel.innerHTML = `<div class="d-head"><h2 id="dTitle" tabindex="-1">Loading…</h2><button class="d-close" type="button" aria-label="Close">✕</button></div>`;
    state.moreReady.then(() => { if (state.selected === id) { state.selected = null; openDetail(id, { focus }); } });
    return;
  }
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
  panel.innerHTML = detailHead(b) + `<div class="d-body" id="dBody">${verdictSection(b, null)}${ratingSection(b, null)}<p class="skeleton">Loading details…</p></div>`;
  panel.scrollTop = 0;
  if (focus) $('#dTitle').focus({ preventScroll: true });
  document.title = `${b.n} – Ontario Builder Lookup (unofficial)`;
  // Linked builders and group members are named from the full list, so wait for it too.
  Promise.all([loadDetail(id), state.moreReady]).then(([d]) => {
    if (state.selected !== id) return;
    $('#dBody').innerHTML = detailBody(b, d);
  }).catch(err => {
    if (state.selected !== id) return;
    $('#dBody').innerHTML = verdictSection(b, null) + ratingSection(b, null) + `<p class="error">Couldn't load details (${esc(err.message)}). <button type="button" class="linkish" data-retry="${esc(id)}">Try again</button></p>`;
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
  return `<div class="d-head"><h2 id="dTitle" tabindex="-1">${esc(b.n)}</h2>
      <button type="button" class="d-close" aria-label="Close details">✕</button></div>
    <div class="d-id">
      ${sub ? `<div class="op">${sub}</div>` : ''}
      <div class="meta">${badge(b.st)}<span>${esc(b.id)}</span>${b.c ? `<span>${esc(b.c)}</span>` : ''}</div>
      ${b.k === 'u' ? `<p class="fetch-note">${STATUS_TEXT[b.st]}</p>` : ''}
      <div class="d-actions">
        <a class="btn primary" href="${officialUrl(b)}" target="_blank" rel="noopener">Official HCRA profile ↗</a>
        ${watchButton(b.id)}
        ${pinButton(b.id)}
        <button type="button" class="btn" data-copy>Copy link</button>
      </div>
    </div>`;
}

function watchButton(id) {
  const on = !!state.watch[id];
  return `<button type="button" class="btn" data-watch="${esc(id)}" aria-pressed="${on}" title="Remember this builder on this device and show what changed next time">${on ? '★ Watching' : '☆ Watch'}</button>`;
}
function pinButton(id) {
  const on = state.pins.includes(id);
  return `<button type="button" class="btn" data-pin="${esc(id)}" aria-pressed="${on}">${on ? '✓ In compare' : '+ Compare'}</button>`;
}

// A section of a profile that stays closed until it's tapped, so the page opens short.
const fold = (title, body, n) => `<details class="d-sec"><summary><h3>${title}${n ? ` <span class="n">${fmtN(n)}</span>` : ''}</h3></summary><div class="d-in">${body}</div></details>`;

// The answer first, in the words the project pages use: [level, headline, sentence].
function verdict(b) {
  const group = b.k === 'u', it = group ? 'this group' : 'this builder';
  if (!group && !b.st.startsWith('Licensed')) return ['bad', 'Not licensed now', STATUS_TEXT[b.st] || 'HCRA lists no current licence.'];
  const status = !group && b.st !== 'Licensed' && STATUS_TEXT[b.st] ? ` ${STATUS_TEXT[b.st]}` : '';      // conditions, or an HCRA proposal
  if (b.w === 2) return ['bad', 'Stop and check first', `At least one serious problem is on record. Don't pay a deposit until a lawyer has looked at it.${status}`];
  if (b.w) return ['warn', 'Check before you pay', `Something on record needs an answer from ${it} or your lawyer.${status}`];
  if (b.r != null && b.r < 2 && !b.wd) return ['warn', 'Check before you pay', `No licence or money warnings, but the warranty record is worse than most. Ask how it handles repairs, and talk to recent buyers.`];
  const record = b.few || b.r == null ? "it hasn't delivered enough homes to judge its warranty record" : b.wd ? (b.r < 2 ? "its warranty record leans worse than most, but there's too little of it to be sure" : 'its warranty record is too uncertain to call')
    : `its warranty record is ${ratingLabel(b.r).toLowerCase()}`;
  return ['ok', 'No warning found', `${group ? 'No' : 'Licensed, with no'} licence or money warnings, and ${record}. That isn't proof of good work, so read reviews and talk to recent buyers.`];
}
// Licence and money problems are part of the verdict, but never of the score.
function verdictSection(b, d) {
  const [level, headline, sentence] = verdict(b);
  // Until the details load, the list's own flags stand in for the full wording.
  const items = d && d.wn ? d.wn : FLAG_INFO.filter(([bit]) => (b.f || 0) & bit).map(([, , , , , desc]) => [0, desc]);
  let extra = '';
  if (d && (b.f || 0) & F.PHOENIX) {
    const hits = (d.lk || []).filter(r => r[6]);
    const first = (d.lic || {}).first;
    const earliest = hits.map(r => r[4]).sort()[0];
    if (first && earliest) extra = `First licensed ${esc(fmtDate(first))}; the ${hits.length === 1 ? '' : 'first '}linked record was on file by ${esc(fmtDate(earliest))}. `;
  }
  const list = items.map(([lv, t]) => `<li${lv === 2 ? ' class="serious"' : ''}>${esc(t)}${lv === 2 && b.w === 2 && items.some(x => x[0] === 1) ? ' <span class="muted">(serious)</span>' : ''}</li>`).join('');
  return `<section class="verdict ${level}" aria-label="In short"><b>${headline}</b><p>${esc(sentence)}</p>
    ${list ? `<ul>${list}</ul><p class="fetch-note">${extra}These don't change the score below. <a href="#/about">What they mean</a></p>` : ''}</section>`;
}
function awardSection(b, d) {
  if (!d || !d.aw || !d.aw.length) return '';
  const src = state.meta.awardSources || {};
  const via = d.aw.find(a => a[4] && a[4] !== b.id);
  const rows = d.aw.map(([y, cat, won, name]) => {
    const url = safeUrl((src[y] || [])[won ? 1 : 0]);
    return `<li><b>${y}</b> ${won ? 'Winner' : 'Finalist'}, ${esc(cat)} <span class="muted">as ${esc(name)}</span>${url ? ` <a href="${esc(url)}" target="_blank" rel="noopener">Source ↗</a>` : ''}</li>`;
  }).join('');
  return fold("Tarion Homeowners' Choice Awards", `<ul class="awards">${rows}</ul>
    <p class="fetch-note">Based on Tarion's survey of people who had just moved into a new home. ${via ? `Given to its related-company group, <button type="button" class="linkish" data-open="${esc(via[4])}">${esc(nameOf(via[4]))}</button>, not to this company alone. ` : ''}Not part of the score. This site has lists for 2016–2020 and 2026 only.</p>`, d.aw.length);
}
// What it's selling or building now. HCRA lists condo projects only: for houses, the builder's own site is the source.
const isActiveCondo = (st, name) => /^(Pending|In Progress)/.test(st || '') && !/^\*?$/.test(name || '');
function projectSearch(name, addr, city, b) {
  const who = b ? reviewLinks(b).name : '';
  return `<a href="https://www.google.com/search?q=${encodeURIComponent([name, addr && addr !== '*' ? addr : '', city, 'condo', who].filter(Boolean).join(' '))}" target="_blank" rel="noopener noreferrer nofollow" aria-label="Search the web for ${esc(name)}">Search ↗</a>`;
}
const siteName = u => u.replace(/^https?:\/\/(www\.)?/i, '').replace(/\/.*$/, '').toLowerCase();
// d.wx: [why, address] of a website HCRA has on file that doesn't work (link_check.py).
const deadWhy = d => (d.wx[0] === 'sold' ? 'no longer leads to this builder' : "didn't open when last checked");
function saleLinks(b, d, cls = 'btn') {
  const web = safeUrl(d.web || d.gw), page = d.pg && safeUrl(d.pg[0]), a = (u, t, c) => `<a class="${c}" href="${esc(u)}" target="_blank" rel="noopener noreferrer nofollow">${t} ↗</a>`;
  return [page && a(page, `“${esc(d.pg[1])}” page`, cls === 'btn' ? 'btn primary' : cls), web && a(web, `${d.web ? '' : "Group's site: "}${esc(siteName(web))}`, cls)].filter(Boolean);
}
function saleSection(b, d) {
  if (b.k !== 'u' && !/^Licensed/.test(b.st)) return '';
  const { name } = reviewLinks(b), links = saleLinks(b, d);
  const list = (d.condos || []).filter(c => isActiveCondo(c.st, c.n)), sites = new Map();
  for (const c of list) {                    // phases and blocks of one project share a name: show them as one
    const key = [c.n.toLowerCase(), c.loc, c.st].join('|'), s = sites.get(key);
    if (!s) sites.set(key, { ...c, k: 1 });
    else { s.k++; s.u = (s.u || 0) + (c.u || 0); if (s.addr !== c.addr) s.addr = ''; if (!c.sn || c.sn > s.sn) s.sn = c.sn; }
  }
  // c.sn is how long the status is known not to have changed: the most recently added first.
  const shown = [...sites.values()].sort((x, y) => (y.sn || '9').localeCompare(x.sn || '9') || x.n.localeCompare(y.n));
  if (!links.length) links.push(`<a class="btn" href="https://www.google.com/search?q=${encodeURIComponent(`"${name}" new homes ${b.c || ''} Ontario`)}" target="_blank" rel="noopener noreferrer nofollow">Search for its new homes ↗</a>`);
  const item = c => `<li>${projectName(c.n, c)} ${projectSearch(c.n, c.addr, c.loc, b)}<div class="muted">${[esc([c.addr, c.loc].filter(x => x && x !== '*').join(', ')), c.k > 1 && `${c.k} entries`, c.u && `${fmtN(c.u)} units`, esc(c.st), c.sn && `unchanged since at least ${esc(fmtDate(c.sn))}`].filter(Boolean).join(' · ')}</div></li>`;
  const first = shown.slice(0, 5), rest = shown.slice(5), group = b.k !== 'u' && b.u ? state.byId.get(b.u) : null;
  return fold('New homes and active projects', `<div class="d-actions" style="margin-top:0">${links.join('')}</div>
    ${d.pl ? `<p class="sale-head"><b>In its site's menu:</b> ${d.pl.filter(([, u]) => safeUrl(u)).map(([n, u]) => `<a href="${esc(safeUrl(u))}" target="_blank" rel="noopener noreferrer nofollow">${esc(n)} ↗</a>`).join(' · ')}</p>` : ''}
    ${list.length ? `<p class="sale-head"><b>${list.length === 1 ? '1 condo project' : `${list.length} condo projects`}</b> HCRA lists as pending or in progress:</p>
      <ul class="sale">${first.map(item).join('')}</ul>${rest.length ? `<details><summary>Show ${rest.length} more</summary><ul class="sale">${rest.map(item).join('')}</ul></details>` : ''}` : ''}
    ${group && (group.ap || 0) > list.length ? `<p class="sale-head">Its group lists ${fmtN(group.ap)}: <button type="button" class="linkish" data-open="${esc(group.id)}">${esc(group.n)}</button></p>` : ''}
    <p class="fetch-note">${d.wx ? `${esc(siteName(d.wx[1]))}, the website HCRA has on file, ${deadWhy(d)}, so it isn't linked. ` : ''}${d.web || d.gw ? `The website ${d.web ? 'is the one HCRA has on file' : "linked is its group's"}. Names and links come from its menu and can include sold-out communities. ` : d.wx ? '' : 'HCRA has no website on file. '}Ontario has no public list of new houses for sale, only condo projects, and HCRA doesn't say if units are still available. Before you pay anything, <a href="#/deposits${b.k === 'u' ? '' : `/${encodeURIComponent(b.id)}`}">check how your deposit is protected</a>.</p>`, list.length + (d.pl || []).length);
}
function reviewSection(b) {
  const { name, links } = reviewLinks(b);
  return fold('Check reviews', `<div class="d-actions" style="margin-top:0">${links.map(([l, u]) => `<a class="btn" href="${esc(u)}" target="_blank" rel="noopener noreferrer nofollow">${l} ↗</a>`).join('')}</div>
    <p class="fetch-note">Searches for “${esc(name)}” on other sites, so check that a result is really this builder. This site doesn't copy, check or score reviews. They can be old, one-sided or fake, so look for the same complaint from many people.</p>`);
}

function ratingSection(b, d) {
  const sb = d && d.sb;
  let basis = '';
  if (b.few) {
    const g = b.u && b.k !== 'u' ? state.byId.get(b.u) : null;
    basis = `${fmtN(b.h)} home${b.h === 1 ? '' : 's'} ${deliveredSince(b)}${g && g.h > b.h ? ` (${fmtN(g.h)} with its related companies)` : ''} and no problems on record. That's a clean start, but under ${state.meta.params.minHistory} homes is too few to score fairly either way.`;
    if (b.few === 2) basis = `${fmtN(b.h)} home${b.h === 1 ? '' : 's'} ${deliveredSince(b)} and no problems on record, but fewer than ${state.meta.params.minHistory} homes${b.u && b.k !== 'u' ? ', counting its related companies,' : ''} were delivered before this year. Problems usually surface a year or two later, so it's too soon to score.`;
  } else if (b.r == null) {
    basis = b.k === 'u'
      ? `No homes ${deliveredSince(b)} across this group, so there is no warranty record to rate.`
      : `No homes ${deliveredSince(b)} for this company or a related group, so there is no warranty record to rate. Check the warnings and licence status instead.`;
  } else if (b.g) {
    basis = `Mostly its related-company group's record: <button type="button" class="linkish" data-open="${esc(b.u)}">${esc(b.un || 'group')}</button>, ${fmtN(b.gh)} homes ${deliveredSince(state.byId.get(b.u))}. This company has ${fmtN(b.h)} of its own.`;
  } else {
    basis = `${fmtN(b.h)} homes ${deliveredSince(b)}.${sb && sb.own != null && sb.own < 90 ? ` About ${sb.own}% of the score comes from its own record and the rest from ${b.u ? 'its related companies and ' : ''}Ontario's average.` : ''}`;
  }
  const rng = sb && sb.rng, [lo, hi] = rng || [];
  let html = `<section class="d-sec first" aria-labelledby="hRating"><h3 id="hRating">Warranty record</h3>
    <div class="rating-row">${scoreRing(b, true)}<div><div class="label">${scoreLabel(b)}</div>
      ${rng ? `<div class="basis">Likely range ${lo === hi ? lo.toFixed(1) : `${lo.toFixed(1)} to ${hi.toFixed(1)}`}${b.wd ? ', so it could be among the worst or the best' : `, ${['low', 'medium', 'high'][b.cf]} confidence`}.</div>` : ''}
      ${sb ? `<div class="clean">${cleanText(b, sb)}</div>` : ''}</div></div><p class="basis">${basis}</p>`;
  if (!sb || !d) return html + `</section>`;
  let why = `<p class="summary">${explain(b, d)}</p>`;
  if (rng) {
    // The scale runs 1 to 5; 3 is the middle established builder.
    const at = v => ((v - 1) / 4 * 100).toFixed(1);
    why += `<div class="peer"><div class="peer-track" aria-hidden="true"><span class="peer-range" style="left:${at(lo)}%;width:${(at(hi) - at(lo)).toFixed(1)}%"></span><span class="peer-dot" style="left:${at(b.r)}%"></span></div>
      <div class="peer-axis" aria-hidden="true"><span>1</span><span class="mid" style="left:${at(3)}%">3 = middle builder</span><span>5</span></div>
      <p>The bar is the likely range. In tests on past years, about 3 in 4 builders stayed inside theirs. This warranty record beats ${sb.p >= 99 ? 'almost all' : sb.p <= 1 ? 'almost none' : `${sb.p}%`} of established licensed builders.</p></div>`;
  }
  if (b.v != null && sb.peer) why += `<div class="sim-row"><span class="score ${b.wd ? 's-wide' : ratingClass(b.v)}" aria-label="${b.v} out of 5 against similar builders"><b>${b.v.toFixed(1)}</b><small>/5</small></span><div><b>Against similar ${b.k === 'u' ? 'groups' : 'builders'}</b><div class="muted">Ranked only among them, so 3 is the middle one. ${esc(peerText(b, sb))}</div></div></div>`;
  if (sb.rec != null) why += `<p class="made-of"><b>What's in the score:</b> warranty record ${sb.rec.toFixed(1)}, years in business ${ageMove(b, sb)}${sb.age ? ` (${yearsText(sb.age)})` : ' (first licence date unknown)'}.${state.meta.params.ageTypical ? ` The typical established builder has ${state.meta.params.ageTypical} years, so newer ones lose a little and older ones gain.` : ''}</p>`;
  why += rrBars(sb) + '<p class="made-of"><a href="#/about">How scores work</a></p>';
  return html + `<details class="why"><summary>Why this score</summary>${why}</details></section>`;
}

// How many homes had nothing go wrong. One home can have several problems, so it's a minimum.
function cleanShare(sb) {
  const n = sb.cc + sb.mi + sb.ma;
  if (!sb.h || n >= sb.h) return null;
  const p = 100 * (1 - n / sb.h);
  return n ? `at least ${p >= 99 ? (Math.floor(p * 10) / 10).toFixed(1) : Math.floor(p)}%` : '100%';
}
function cleanText(b, sb) {
  const whose = sb.basis === 'g' ? "its group's" : 'its', share = cleanShare(sb), pop = state.meta.pop;
  if (!share) return `More problems than homes on record.`;
  const than = sb.peer && sb.peer.ok != null ? `Similar ${b.k === 'u' ? 'groups' : 'builders'} average ${sb.peer.ok.toFixed(1)}%.` : `The Ontario average is ${(100 - pop.cc - pop.mi - pop.ma).toFixed(1)}%.`;
  return share === '100%' ? `<b>None</b> of ${whose} ${fmtN(sb.h)} homes has a problem on record.`
    : `<b>${share[0].toUpperCase() + share.slice(1)}</b> of ${whose} ${fmtN(sb.h)} homes have no problem on record. ${than}`;
}
// What years in business did to the score, from the rounded figures shown so that they add up.
function ageMove(b, sb) {
  const v = Math.round((b.r - sb.rec) * 10) / 10;
  return v > 0 ? `+${v.toFixed(1)}` : v < 0 ? `−${Math.abs(v).toFixed(1)}` : '±0.0';
}
const yearsText = ([d, n, via]) => `${n === 1 ? '1 year' : n < 1 ? 'under a year' : `${n} years`}, ${via ? 'counted from a related company first licensed' : 'first licensed'} ${d < '1977' ? '1976 or earlier' : d.slice(0, 4)}`;
// "about 1 in 66 homes" (or "about 2.6 per home" for the rare builder with more problems than homes).
function oddsText(n, homes) {
  if (!n || !homes) return 'none';
  const k = homes / n;
  return k >= 1.5 ? `about 1 in ${fmtN(Math.round(k))} homes` : `about ${(n / homes).toFixed(1)} per home`;
}
const timesText = x => (x > 50 ? 'over 50×' : x >= 10 ? `about ${Math.round(x)}×` : x >= 0.1 ? `about ${x.toFixed(1)}×` : 'under a tenth of');
// A plain-English reading of the rating.
function explain(b, d) {
  const sb = d.sb || {};
  const parts = [];
  if (b.few) {
    parts.push(`Too little history to rate: ${fmtN(b.h)} home${b.h === 1 ? '' : 's'} ${deliveredSince(b)} and no conciliations or claims.`);
  } else if (b.r == null) {
    parts.push(b.k === 'u' ? `No homes ${deliveredSince(b)} across this group, so there is no warranty record to rate.`
      : `Not rated: no homes ${deliveredSince(b)} for this company or a related group.`);
  } else {
    const who = sb.basis === 'g' ? 'its related group' : b.k === 'u' ? 'this group' : 'this builder';
    const odds = oddsText(sb.cc, sb.h);
    parts.push(b.wd ? `About ${b.r.toFixed(1)} out of 5, but uncertain.` : `${b.r.toFixed(1)} out of 5 (${ratingLabel(b.r).toLowerCase()}).`);
    parts.push(sb.cc ? `Of ${fmtN(sb.h)} homes ${who} delivered, ${fmtN(sb.cc)} led to a chargeable conciliation: ${odds}, against ${oddsText(state.meta.pop.cc, 100)} across Ontario.`
      : `None of the ${fmtN(sb.h)} homes ${who} delivered led to a chargeable conciliation (Ontario average: ${oddsText(state.meta.pop.cc, 100)}).`);
    if (sb.x >= 1.25 || sb.x <= 0.8) parts.push(`Allowing for ${b.k === 'u' ? 'home count and timing' : 'home count, timing and related companies'}, its problem rate is ${timesText(sb.x)} the middle established builder's.`);
    if (b.cf === 0 && !b.wd) parts.push('Low confidence: the likely range is wide, so treat the score as a rough guide.');
  }
  return parts.map(esc).join(' ');
}

// Problems per 100 homes against the Ontario average (raw figures, no adjustments).
function rrBars(sb) {
  const pop = state.meta.pop;
  const rows = [['cc', 'Conciliations'], ['mi', 'Minor claims'], ['ma', 'Major structural']];
  const span = 3; // log2 range shown each side: 1/8x .. 8x
  let html = `<div class="rr" role="list" aria-label="Problems per 100 homes compared with the Ontario average">`;
  for (const [k, label] of rows) {
    const raw = sb.h ? (sb[k] / sb.h) * 100 : 0;
    const rr = raw / pop[k];
    const v = rr > 0 ? Math.max(-span, Math.min(span, Math.log2(rr))) : 0;
    const w = (Math.abs(v) / span) * 50;
    const tip = `${fmtN(sb[k])} in ${fmtN(sb.h)} homes (${raw.toFixed(2)} per 100). Ontario average ${pop[k].toFixed(k === 'ma' ? 3 : 2)} per 100.`;
    html += `<span role="listitem">${label}</span>
      <span class="rr-track" title="${esc(tip)}"><span class="rr-bar ${v < 0 ? 'better' : 'worse'}" style="width:${w.toFixed(1)}%"></span></span>
      <span class="rr-fig" title="${esc(tip)}">${sb[k] ? (rr >= 100 ? '100×+' : `${rr.toFixed(rr >= 10 ? 0 : 1)}×`) : 'none'}</span>`;
  }
  html += `<span class="rr-axis" aria-hidden="true"><span>fewer per home</span><span>Ontario avg</span><span>more per home</span></span></div>`;
  return html;
}

// Homes and problems by calendar year: two charts on the same years, never two scales on one.
const YEAR_SERIES = [['Conciliations', 3, 'y-cc'], ['Minor claims', 4, 'y-mi'], ['Major claims', 5, 'y-ma']];
function yearlySection(b, d) {
  if (!d.yr || !d.yr.length) return '';
  // HCRA shows this year and the 10 before it. Years it has dropped since stay on the chart from this site's copy.
  const now = Number(state.meta.listDate.slice(0, 4)), shown = now - 10, first = Math.min(shown, d.yr[0][0]);
  const by = new Map(d.yr.map(r => [r[0], r]));
  const rows = Array.from({ length: now - first + 1 }, (_, i) => by.get(first + i) || [first + i, 0, 0, 0, 0, 0]);
  const homes = r => r[1] + r[2], probs = r => r[3] + r[4] + r[5];
  const yl = y => (y === now ? `${y} so far` : String(y));
  const maxH = Math.max(1, ...rows.map(homes)), maxP = Math.max(1, ...rows.map(probs));
  const hTip = r => `${yl(r[0])}: ${fmtN(homes(r))} homes delivered${homes(r) ? ` (${fmtN(r[1])} freehold, ${fmtN(r[2])} condo)` : ''}`;
  const pTip = r => `${yl(r[0])}: ${probs(r) ? YEAR_SERIES.filter(([, c]) => r[c]).map(([l, c]) => `${fmtN(r[c])} ${l.toLowerCase()}`).join(', ') : 'no problems'}`;
  const hit = (tip, inner) => `<span class="bar-hit" tabindex="0" role="img" data-tip="${esc(tip)}" aria-label="${esc(tip)}">${inner}</span>`;
  const axis = `<div class="vaxis" aria-hidden="true">${rows.map(r => `<span>’${String(r[0]).slice(2)}</span>`).join('')}</div>`;
  const any = rows.some(probs);
  let html = `<h4>Year by year</h4>
    <figure class="chart yr"><figcaption><b>Homes delivered</b> <span class="muted">most in a year: ${fmtN(maxH)}</span></figcaption>
      <div class="vbars" role="group" aria-label="Homes delivered by year">${rows.map(r => hit(hTip(r), `<span class="vbar" style="--h:${homes(r) ? Math.max(2, homes(r) / maxH * 100).toFixed(1) : 0}%"></span>`)).join('')}</div>${axis}</figure>`;
  if (any) {
    const legend = YEAR_SERIES.filter(([, c]) => rows.some(r => r[c])).map(([l, , cls]) => `<span><i class="${cls}"></i>${l}</span>`).join('');
    html += `<figure class="chart yr"><figcaption><b>Problems, by the year they happened</b> <span class="muted">most in a year: ${fmtN(maxP)}</span></figcaption>
      <div class="legend">${legend}</div>
      <div class="vbars" role="group" aria-label="Conciliations and claims by year">${rows.map(r => hit(pTip(r), `<span class="vstack" style="height:${(probs(r) / maxP * 100).toFixed(1)}%">${YEAR_SERIES.filter(([, c]) => r[c]).reverse().map(([, c, cls]) => `<span class="${cls}" style="flex:${r[c]}"></span>`).join('')}</span>`)).join('')}</div>${axis}</figure>`;
  } else html += '<p class="muted">No conciliations or claims in any of these years.</p>';
  if (d.old) {
    const [h, cc, mi, ma] = d.old;
    const had = [[cc, 'conciliation'], [mi, 'minor claim'], [ma, 'major claim']].filter(([n]) => n).map(([n, l]) => `${fmtN(n)} ${l}${n === 1 ? '' : 's'}`).join(', ');
    html += `<p class="older"><b>Before that:</b> ${fmtN(h)} home${h === 1 ? '' : 's'} and ${had || 'no problems'} in 2014–2015. HCRA no longer shows those years. They come from a copy of its directory saved in January 2024, and the score counts them.</p>`;
  }
  html += `<details class="as-table"><summary>Show as table</summary><div class="table-wrap"><table class="tbl compact"><thead><tr><th scope="col">Year</th><th scope="col" class="num">Homes</th><th scope="col" class="num">Concil.</th><th scope="col" class="num">Minor</th><th scope="col" class="num">Major</th></tr></thead>
    <tbody>${rows.slice().reverse().map(r => `<tr><th scope="row">${yl(r[0])}</th><td class="num">${fmtN(homes(r))}</td><td class="num">${fmtN(r[3])}</td><td class="num">${fmtN(r[4])}</td><td class="num">${fmtN(r[5])}</td></tr>`).join('')}</tbody></table></div></details>
    <p class="fetch-note">Problems usually surface one or two years after a home is delivered, so a year with few homes can still show problems from earlier ones. The score gives recent years more weight.${first < shown ? ` HCRA no longer shows ${first === shown - 1 ? first : `${first}–${shown - 1}`}: those figures are this site's saved copy.` : ''}</p>`;
  return html;
}

function warrantyTable(b, d) {
  const own = d.own;
  const group = b.u && b.k !== 'u' ? state.byId.get(b.u) : null;
  if (!own && !group) return '';
  const cols = [[b.k === 'u' ? 'This group' : 'This company', own]];
  let groupNote = '';
  if (group && group.h) groupNote = `<p class="fetch-note">Group record: ${fmtN(group.h)} homes ${deliveredSince(group)} across <button type="button" class="linkish" data-open="${esc(group.id)}">${esc(group.n)}</button>. Open it for the group's full numbers.</p>`;
  const rows = [
    [`Homes ${deliveredSince(b)}`, o => o ? `${fmtN(o.h)}${o.h ? ` <span class="muted">(${fmtN(o.fh)} freehold, ${fmtN(o.co)} condo)</span>` : ''}` : '–'],
    ['Chargeable conciliations', o => o ? fmtN(o.cc) : '–'],
    ['Minor claims paid', o => o ? `${fmtN(o.mi)}${o.mia ? ` <span class="muted">(${money.format(o.mia)})</span>` : ''}` : '–'],
    ['Major structural claims paid', o => o ? `${fmtN(o.ma)}${o.maa ? ` <span class="muted">(${money.format(o.maa)})</span>` : ''}` : '–'],
    ['Total paid in claims', o => o ? money.format(o.tca || 0) : '–'],
    ['Owed to Tarion (>30 days)', o => o ? (o.owed ? `<b>${money.format(o.owed)}</b>${o.breach || o.tab ? ` <span class="muted">(breach ${money.format(o.breach)}, TAB ${money.format(o.tab)})</span>` : ''}${o.hcra ? ` <span class="muted">Added up from its companies. HCRA's total for the group, ${money.format(o.hcra)}, doesn't fit their records.</span>` : ''}` : money.format(0)) : '–'],
  ];
  let html = `<dl class="kv">`;
  for (const [label, fn] of rows) html += `<dt>${label}</dt><dd>${fn(own)}</dd>`;
  return html + `</dl>${groupNote}`;
}

// Snapshots saved by the weekly refresh whenever the record changed (rating_history.json).
function historySection(b, d) {
  if (!d.rh || d.rh.length < 2) return '';
  const flagNames = f => FLAG_INFO.filter(([bit]) => f & bit).map(([, l]) => l);
  const rows = d.rh.slice().reverse().map(([on, r, h, cc, mi, ma, owed, f], i, arr) => {
    const prev = arr[i + 1];
    const old = on < state.meta.methodSince;      // rated with the method used before then: not comparable
    const delta = prev && !old && prev[0] >= state.meta.methodSince && r != null && prev[1] != null ? r - prev[1] : 0;
    const move = Math.abs(delta) >= 0.05 ? ` <span class="muted">(${delta > 0 ? '+' : '−'}${Math.abs(delta).toFixed(1)})</span>` : '';
    const fl = flagNames(f || 0);
    return `<tr><td>${esc(fmtDate(on))}</td><td class="num">${r == null ? 'NR' : old ? `<span class="muted">${r.toFixed(1)}*</span>` : r.toFixed(1) + move}</td><td class="num">${fmtN(h)}</td>
      <td class="num">${fmtN(cc)}</td><td class="num">${fmtN(mi)}</td><td class="num">${fmtN(ma)}</td><td class="num">${owed ? money.format(owed) : '–'}</td>
      <td>${fl.length ? `<span class="muted">${esc(fl.join(', '))}</span>` : '–'}</td></tr>`;
  }).join('');
  return `<h4>Record over time</h4><div class="table-wrap" tabindex="0" role="region" aria-label="Record over time, table (scrolls sideways)"><table class="tbl compact hist">
    <thead><tr><th scope="col">As of</th><th scope="col" class="num">Rating</th><th scope="col" class="num">Homes</th><th scope="col" class="num">Concil.</th>
      <th scope="col" class="num">Minor</th><th scope="col" class="num">Major</th><th scope="col" class="num">Owed Tarion</th><th scope="col">Warnings</th></tr></thead>
    <tbody>${rows}</tbody></table></div>
    <p class="fetch-note">Copies this site saved when the record changed (company's own figures; the rating may use its group's). ${d.rh[0][0] < state.meta.methodSince ? `* Rated with the method this site used before ${esc(fmtDate(state.meta.methodSince))}, so not comparable with later ratings. ` : ''}HCRA counts homes and claims over the current year and the 10 before it, so the home count drops each January when the oldest year falls out.</p>`;
}

function listSection(title, items, fn, extra = '') {
  if (!items || !items.length) return '';
  return fold(title, extra + items.map(fn).join(''), items.length);
}

function detailBody(b, d) {
  const web = safeUrl(d.web), licensed = b.st.startsWith('Licensed');
  const next = [web && `<a class="btn" href="${esc(web)}" target="_blank" rel="noopener noreferrer nofollow">Builder's website ↗</a>`,
    licensed && `<a class="btn" href="#/deposits/${encodeURIComponent(b.id)}">Is my deposit protected?</a>`].filter(Boolean).join('');
  let html = verdictSection(b, d) + ratingSection(b, d) + (next ? `<div class="d-actions d-next">${next}</div>` : '');

  // The records behind the warnings come first: they matter most to a buyer.
  html += listSection('HCRA Notices of Proposal & orders', d.nops, n => `<div class="item">
      <div class="when">${esc(fmtDate(n.d))}${n.h ? ` · ${esc(n.h)}` : ''}</div>
      <div><b>${esc(n.a || n.doc)}</b>${n.b ? ` <span class="muted">(${esc(n.b)})</span>` : ''}</div>
      ${safeUrl(n.url) ? `<a href="${esc(safeUrl(n.url))}" target="_blank" rel="noopener">${esc(n.doc || 'HCRA document')} ↗</a>` : ''}</div>`);
  html += listSection('Insolvency', d.insolvency, i => `<div class="item">
      <div class="when">${esc(fmtDate(i.d))}${i.end ? ` · ended ${esc(fmtDate(i.end))}` : ' · ongoing'}</div>
      <div><b>${esc(i.type || 'Insolvency proceeding')}</b>${i.firm ? ` · ${esc(i.firm)}` : ''}</div>
      ${i.proj ? `<div class="muted">Projects: ${esc(i.proj)}</div>` : ''}
      ${safeUrl(i.url) ? `<a href="${esc(safeUrl(i.url))}" target="_blank" rel="noopener">HCRA document ↗</a>` : ''}</div>`);
  html += linkedSection(b, d);
  html += listSection('Licence conditions', d.conditions, c => `<div class="item">
      ${c.d ? `<div class="when">Effective ${esc(fmtDate(c.d))}</div>` : ''}<div class="pre">${esc(c.t)}</div></div>`);
  if (d.charges && d.charges.length) {
    html += fold('Charges and convictions', `<div class="table-wrap"><table class="tbl compact">
      <thead><tr><th scope="col">Charged</th><th scope="col">Offence</th><th scope="col">Outcome</th><th scope="col" class="num">Fine</th></tr></thead><tbody>` +
      d.charges.map(c => `<tr${c.s === 'convicted' ? ' class="hl"' : ''}><td>${esc(fmtDate(c.cd))}</td><td>${esc(c.t)}</td>
        <td>${esc(c.dt || (c.s === 'charged' ? 'Not yet resolved' : ''))}${c.dd ? `<div class="muted">${esc(fmtDate(c.dd))}</div>` : ''}</td>
        <td class="num">${c.fine ? money.format(c.fine) : ''}</td></tr>`).join('') + `</tbody></table></div>`, d.charges.length);
  }

  html += saleSection(b, d) + awardSection(b, d) + reviewSection(b);
  const numbers = warrantyTable(b, d) + yearlySection(b, d) + historySection(b, d);
  if (numbers) html += fold(`Warranty numbers${homesSince(b) ? ` since ${homesSince(b)}` : ''}, year by year`, numbers);

  if (d.condos && d.condos.length) {
    html += fold('All condo projects', `<div class="table-wrap"><table class="tbl compact">
      <thead><tr><th scope="col">Project</th><th scope="col">Status</th><th scope="col" class="num">Units</th><th scope="col" class="num">Terminated</th></tr></thead><tbody>` +
      d.condos.map(c => {
        const cancelled = /cancel/i.test(c.st);
        return `<tr${cancelled ? ' class="hl"' : ''}><td>${projectName(c.n, c)}<div class="muted">${esc([c.addr, c.loc].filter(Boolean).join(', '))}</div>
          ${c.why ? `<div class="muted">Reason: ${esc(c.why)}</div>` : ''}${cityOrders(c.to)}</td>
          <td>${esc(c.st || '–')}${c.d ? `<div class="muted">${esc(fmtDate(c.d))}</div>` : c.sn ? `<div class="muted">unchanged since at least ${esc(fmtDate(c.sn))}</div>` : ''}</td>
          <td class="num">${c.u ? fmtN(c.u) : ''}</td><td class="num">${c.term ? fmtN(c.term) : ''}</td></tr>`;
      }).join('') + `</tbody></table></div>${d.condos.some(c => c.to) ? CITY_ORDERS_NOTE : ''}`, d.condos.length);
  }

  if (d.mem && d.mem.length) {
    html += fold('Member companies', `<ul class="members">` +
      d.mem.map(m => {
        const known = state.byId.has(m.id);
        const name = esc(m.n || m.id);
        return `<li>${known ? `<button type="button" class="linkish" data-open="${esc(m.id)}">${name}</button>` : `<span>${name}</span>`}
          ${m.st ? badge(m.st) : ''}</li>`;
      }).join('') + `</ul>`, d.mem.length);
  }

  html += peopleSection(b, d);

  const lic = d.lic || {};
  const kv = [];
  if (lic.first) kv.push(['First licensed', fmtDate(lic.first)]);
  if (lic.exp) kv.push(['Licence expiry', fmtDate(lic.exp) + (lic.renew ? ' · renewal in progress' : '')]);
  if (d.addr) kv.push(['Address', esc(d.addr)]);
  if (d.ph) kv.push(['Phone', `<a href="tel:${esc(d.ph.replace(/[^\d+]/g, ''))}">${esc(d.ph)}</a>`]);
  if (d.em) kv.push(['Email', `<a href="mailto:${esc(d.em)}">${esc(d.em)}</a>`]);
  if (safeUrl(d.web)) kv.push(['Website', `<a href="${esc(safeUrl(d.web))}" target="_blank" rel="noopener nofollow">${esc(d.web.replace(/^https?:\/\//, ''))}</a>`]);
  else if (d.wx) kv.push(['Website', `<span class="muted">${esc(siteName(d.wx[1]))} ${deadWhy(d)}</span>`]);
  if (b.un && b.k !== 'u') kv.push(['Related group', `<button type="button" class="linkish" data-open="${esc(b.u)}">${esc(b.un)}</button>`]);
  if (d.sh && d.sh.length > 1) {
    kv.push(['Status history', d.sh.map(([st, seen], i) => `${badge(st)} <span class="muted">${i ? 'first seen' : 'seen'} ${esc(fmtDate(seen))}</span>`).join('<br>') +
      `<div class="muted">As observed in HCRA's builder list by this site. A change happened some time after the previous date.</div>`]);
  }
  if (kv.length) html += fold('Licence and contact', `<dl class="kv">${kv.map(([k, v]) => `<dt>${k}</dt><dd>${k.startsWith('First') || k.startsWith('Licence') ? esc(v) : v}</dd>`).join('')}</dl>`);

  html += `<p class="d-foot"><button type="button" class="btn small" data-unfold>Open every section</button> <button type="button" class="btn small" data-print>Print</button></p>
    <p class="fetch-note">Details fetched from HCRA on ${esc(fmtDate(d.fx) || 'an unknown date')}. HCRA's official profile is always the authority.</p>`;
  return html;
}

// ---------- people ----------
function nameOf(id) { const o = state.byId.get(id); return o ? o.n : id; }
function builderLink(id) {
  const o = state.byId.get(id);
  return o ? `<button type="button" class="linkish" data-open="${esc(id)}">${esc(o.n)}</button> ${badge(o.st)}` : esc(id);
}
function linkedSection(b, d) {
  if (!d.lk || !d.lk.length) return '';
  const first = (d.lic || {}).first;
  const rows = d.lk.map(([id, codes, via, same, pd, pk, hit]) => `<div class="item">
      <div>${builderLink(id)}${same ? ' <span class="tag-mini" title="Both companies are in the same related-company group">same group</span>' : ''}${hit ? ` <span class="tag-mini warn" title="This record was on file before ${esc(b.n)} was first licensed${first ? ' on ' + esc(fmtDate(first)) : ''}">before this builder was licensed</span>` : ''}</div>
      <div class="muted">${codes.split(',').map(c => esc(LINK_REASONS[c] || c)).join(' · ')}${pd ? ` · ${esc(PROBLEM_KIND[pk] || 'dated')} ${esc(fmtDate(pd))}` : ''}</div>
      <div class="muted">Shared: ${via.map(esc).join(', ')}</div></div>`).join('');
  const more = d.lkn > d.lk.length ? `<p class="fetch-note">Showing the ${d.lk.length} most serious of ${fmtN(d.lkn)}.</p>` : '';
  return fold('People links to builders with a serious record', `<p class="fetch-note" style="margin-top:0">These companies share a principal, director or officer with this builder, matched on HCRA's own person ID. A link isn't wrongdoing, and records like refusals can have many causes. It's a prompt to ask questions. HCRA also weighs officers' and directors' past conduct when it grants a licence.</p>
    ${rows}${more}`, d.lkn);
}
function peopleSection(b, d) {
  if (!d.pp || !d.pp.length) return '';
  const rows = d.pp.map(([pid, name, roles, others, conv, charged]) => {
    const notes = [];
    if (conv) notes.push(`<span class="flag f-bad"><i aria-hidden="true">⚑</i>${conv} personal conviction${conv === 1 ? '' : 's'}</span>`);
    if (charged) notes.push(`<span class="flag f-warn"><i aria-hidden="true">⚑</i>${charged} open charge${charged === 1 ? '' : 's'}</span>`);
    const more = others || conv || charged;
    return `<li><div class="p-row"><span><b>${esc(name)}</b> <span class="muted">${esc(roles)}</span></span>
      <span class="p-side">${notes.join(' ')}${others ? `<span class="muted">${fmtN(others)} other builder${others === 1 ? '' : 's'}</span>` : ''}
      ${more ? `<button type="button" class="btn small" data-person="${esc(pid)}" aria-expanded="false" aria-controls="pp-${esc(pid)}">Show</button>` : ''}</span></div>
      <div class="p-more" id="pp-${esc(pid)}" hidden></div></li>`;
  }).join('');
  return fold('Principals, directors and officers', `<ul class="people">${rows}</ul>
    <p class="fetch-note">Names and roles as published by HCRA${d.pfx ? `, fetched ${esc(fmtDate(d.pfx))}` : ''}. Contact details are left out. "Other builders" counts every company HCRA lists the same person ID under, active or not.</p>`, d.pp.length);
}
async function togglePerson(btn) {
  const pid = btn.dataset.person;
  const box = document.getElementById('pp-' + pid);
  if (!box) return;
  const open = btn.getAttribute('aria-expanded') === 'true';
  btn.setAttribute('aria-expanded', String(!open));
  btn.textContent = open ? 'Show' : 'Hide';
  box.hidden = open;
  if (open || box.dataset.loaded) return;
  box.innerHTML = '<p class="skeleton">Loading…</p>';
  try {
    const shard = await loadPeopleShard(shardOf(pid));
    const p = shard[pid];
    if (!p) { box.innerHTML = '<p class="muted">No other builders or personal record.</p>'; return; }
    const current = state.selected;
    const list = p.b.filter(([id]) => id !== current);
    let html = '';
    if (list.length) {
      html += `<div class="muted">Also listed at${p.bn ? ` (${fmtN(list.length)} of ${fmtN(p.bn - 1)})` : ''}:</div><ul class="members">` +
        list.map(([id, roles]) => `<li><span>${state.byId.has(id) ? `<button type="button" class="linkish" data-open="${esc(id)}">${esc(nameOf(id))}</button>` : esc(id)} <span class="muted">${esc(roles)}</span></span>
          ${state.byId.has(id) ? badge(state.byId.get(id).st) : ''}</li>`).join('') + '</ul>';
    }
    if (p.cv && p.cv.length) {
      html += `<div class="muted" style="margin-top:8px">Personal charges and convictions (HCRA record):</div><div class="table-wrap"><table class="tbl compact">
        <thead><tr><th scope="col">Charged</th><th scope="col">Offence</th><th scope="col">Outcome</th><th scope="col" class="num">Fine</th></tr></thead><tbody>` +
        p.cv.map(c => `<tr${c.s === 'convicted' ? ' class="hl"' : ''}><td>${esc(fmtDate(c.cd))}</td><td>${esc(c.t)}</td>
          <td>${esc(c.dt || (c.s === 'charged' ? 'Not yet resolved' : ''))}${c.dd ? `<div class="muted">${esc(fmtDate(c.dd))}</div>` : ''}</td>
          <td class="num">${c.fine ? money.format(c.fine) : ''}</td></tr>`).join('') + '</tbody></table></div>';
    }
    box.innerHTML = html || '<p class="muted">No other builders or personal record.</p>';
    box.dataset.loaded = '1';
  } catch (e) {
    box.innerHTML = `<p class="error">Couldn't load (${esc(e.message)}).</p>`;
  }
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
  const changes = (state.recent.changes || []).filter(c => !q || `${c.n} ${c.id} ${c.from} ${c.to}`.toLowerCase().includes(q));
  $('#changesTbl tbody').innerHTML = changes.slice(0, 300).map(c => {
    const known = state.byId.get(c.id);
    const who = known ? `<button type="button" class="linkish" data-open="${esc(c.id)}">${esc(c.n)}</button>` : esc(c.n);
    return `<tr><td>${esc(fmtDate(c.since))} – ${esc(fmtDate(c.d))}</td><td>${who}<div class="muted">${esc(c.id)}</div></td>
      <td>${badge(c.from)}</td><td>${badge(c.to)}</td></tr>`;
  }).join('') || '<tr><td colspan="4" class="skeleton">No matching changes.</td></tr>';
  $('#changesNote').textContent = state.recent.changesTotal
    ? `${fmtN(state.recent.changesTotal)} changes involving revocations, refusals, suspensions, HCRA proposals, conditions or cancellations, tracked since ${fmtDate(state.recent.historySince)}.`
    : '';
  const items = state.recent.items.filter(i => !q || `${i.n} ${i.id} ${i.a} ${i.h} ${i.st}`.toLowerCase().includes(q));
  $('#recentTbl tbody').innerHTML = items.map(i => {
    const known = state.byId.get(i.id);
    const who = known ? `<button type="button" class="linkish" data-open="${esc(i.id)}">${esc(i.n || known.n)}</button>` : esc(i.n);
    return `<tr><td>${esc(fmtDate(i.d))}</td><td>${who}<div class="muted">${esc(i.id)}</div></td><td>${esc(i.h)}${i.a && i.a !== i.h ? `<div class="muted">${esc(i.a)}</div>` : ''}</td>
      <td>${i.st ? badge(i.st) : ''}</td><td>${safeUrl(i.url) ? `<a href="${esc(safeUrl(i.url))}" target="_blank" rel="noopener">${esc(i.doc || 'Document')} ↗</a>` : ''}</td></tr>`;
  }).join('') || '<tr><td colspan="5" class="skeleton">No matching actions.</td></tr>';
}

// ---------- watchlist ----------
function snapshot(b) { return { r: b.r ?? null, st: b.st, f: b.f || 0, t: state.meta.listDate, m: state.meta.method }; }
function toggleWatch(id) {
  if (state.watch[id]) delete state.watch[id];
  else {
    const b = state.byId.get(id);
    if (!b) return;
    state.watch[id] = snapshot(b);
  }
  saveWatch();
  for (const btn of $$(`[data-watch="${CSS.escape(id)}"]`)) btn.outerHTML = watchButton(id);
  if (currentView() === 'watch') renderWatch();
}
function watchChanges(id) {
  const w = state.watch[id];
  const b = state.byId.get(id);
  if (!b) return ["No longer in HCRA's builder list"];
  const out = [];
  if (w.st !== b.st) out.push(`Licence status: ${statusLabel(w.st)} → ${statusLabel(b.st)}`);
  const rr = v => (v == null ? 'not rated' : v.toFixed(1));
  if ((w.r ?? null) !== (b.r ?? null)) out.push(`Rating: ${rr(w.r)} → ${rr(b.r)}${w.m !== state.meta.method ? ' (this site changed how it rates builders)' : ''}`);
  const now = b.f || 0, then = w.f || 0;
  for (const [bit, label] of FLAG_INFO) {
    if (now & bit && !(then & bit)) out.push(`New warning: ${label}`);
    if (then & bit && !(now & bit)) out.push(`Warning cleared: ${label}`);
  }
  return out;
}
function changedWatchIds() {
  // Until the full list is in, a watched inactive builder would look "gone".
  return state.meta && state.moreLoaded ? Object.keys(state.watch).filter(id => watchChanges(id).length) : [];
}
function renderWatchBadge() {
  const n = changedWatchIds().length;
  const tab = $('.tabs a[data-view="watch"]');
  tab.innerHTML = 'Watchlist' + (n ? ` <span class="pill" aria-label="${n} changed">${n}</span>` : '');
  const note = $('#watchNotice');
  if (note) {
    note.hidden = !n;
    note.innerHTML = n ? `<b>${n} builder${n === 1 ? '' : 's'} on your watchlist changed</b> since you last looked. <a href="#/watch">See what changed</a>` : '';
  }
}
function renderWatch() {
  const host = $('#watchBody');
  const ids = Object.keys(state.watch);
  if (!ids.length) {
    host.innerHTML = `<p class="muted">You're not watching any builders. Open a builder and choose <b>☆ Watch</b>. Your list stays in this browser only, and nothing is sent anywhere. Next time you visit, you'll see what changed: licence status, rating and warnings.</p>`;
    return;
  }
  const rows = ids.map(id => [id, watchChanges(id)]).sort((a, b) => b[1].length - a[1].length || nameOf(a[0]).localeCompare(nameOf(b[0])));
  host.innerHTML = `<p class="muted">Watching ${fmtN(ids.length)} builder${ids.length === 1 ? '' : 's'} on this device.
      ${rows.some(r => r[1].length) ? '<button type="button" class="btn small" id="seenAll">Mark all as seen</button>' : ''}</p>` +
    rows.map(([id, ch]) => {
      const b = state.byId.get(id);
      const w = state.watch[id];
      return `<div class="watch-item${ch.length ? ' changed' : ''}">
        ${b ? cardHtml(b) : `<p><b>${esc(id)}</b></p>`}
        <div class="watch-note">${ch.length ? `<ul>${ch.map(c => `<li>${esc(c)}</li>`).join('')}</ul>` : `<span class="muted">No change since ${esc(fmtDate(w.t))}.</span>`}
          <span class="watch-actions">${ch.length ? `<button type="button" class="btn small" data-seen="${esc(id)}">Mark as seen</button>` : ''}
          <button type="button" class="btn small" data-watch="${esc(id)}">Stop watching</button></span></div></div>`;
    }).join('');
}
function markSeen(ids) {
  for (const id of ids) { const b = state.byId.get(id); if (b) state.watch[id] = snapshot(b); else delete state.watch[id]; }
  saveWatch();
  renderWatch();
}

// ---------- condo projects ----------
// City of Toronto building orders at a project: [[issued, kind, closed or ""], ...]. undefined = not in the city's data.
function cityOrders(list) {
  if (!list) return '';
  if (!list.length) return '<div class="muted">No Toronto building orders found</div>';
  const open = list.filter(o => !o[2]).length;
  return `<details class="orders"><summary>${list.length} Toronto building order${list.length === 1 ? '' : 's'}${open ? ` (${open === list.length ? '' : `${open} `}still open)` : ''}</summary>
    <ul>${list.map(([on, kind, done]) => `<li>${esc(fmtDate(on))}: ${esc(kind)}${done ? `, closed ${esc(fmtDate(done))}` : ', still open'}</li>`).join('')}</ul></details>`;
}
const CITY_ORDERS_NOTE = `<p class="fetch-note">Toronto building orders are written by city inspectors while a building permit is open. They're matched by street address, and an order doesn't say who was at fault. Not part of the score. <a href="#/about">More about them</a>. Contains information licensed under the <a href="https://open.toronto.ca/open-data-licence/" target="_blank" rel="noopener">Open Government Licence – Toronto</a>.</p>`;
// A project's own page. slug() in project_pages.py must give the same name.
function projectPage(name, x) {
  if (!x || !x.h) return '';
  const s = (name || '').normalize('NFKD').replace(/[^\x00-\x7f]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 50).replace(/^-+|-+$/g, '');
  return `project/${s || 'project'}-${x.h}.html`;
}
const projectName = (name, x) => { const url = projectPage(name, x); return url ? `<a class="proj" href="${esc(url)}">${esc(name)}</a>` : `<b>${esc(name)}</b>`; };
// How trouble is worded here and on the project pages: STATUSES in project_reports.py.
const REPORTED = { cancelled: 'Reported cancelled', converted_to_rental: 'Reported turned into rentals', receivership: 'Reported in receivership', ccaa: 'Reported in court protection (CCAA)', stalled: 'Reported on hold', delayed_occupancy: 'Reported late' };
const STAGE = { planning: 'planning application only', applied: 'building permit applied for', partial: 'partial permit issued', issued: 'building permit issued', closed: 'building permit closed' };
const reportOf = p => (p[9].r || []).find(r => r[3]);
const isGone = p => ['cancelled', 'converted_to_rental'].includes((reportOf(p) || [])[0]);
const ON_SITE = "On a builder's website";
const licensedNow = b => !!b && (b.k === 'u' || /^Licensed/.test(b.st));
const PROJECT_FILTERS = {
  __open: ["Active projects and builders' communities, builder licensed", p => (isActiveCondo(p[1], p[0]) || (!p[1] && !!p[9].u)) && licensedNow(state.byId.get(p[5])) && !isGone(p)],
  __live: ['Pending or in progress, builder licensed', p => isActiveCondo(p[1], p[0]) && licensedNow(state.byId.get(p[5])) && !isGone(p)],
  __clear: ['…and nothing to check first', p => isActiveCondo(p[1], p[0]) && licensedNow(state.byId.get(p[5])) && !p[9].v],
  __site: ["Communities on builders' websites", p => !!p[9].u],
  __permit: ['Active, Toronto building permit issued', p => isActiveCondo(p[1], p[0]) && (p[9].s || [])[0] === 'issued'],
  __trouble: ['Trouble reported in the news or courts', p => !!reportOf(p)],
  __nolicence: ["Pending or in progress, builder not licensed now", p => isActiveCondo(p[1], p[0]) && !licensedNow(state.byId.get(p[5]))],
  __still: ['Pending or in progress, no change in 2+ years', p => condoUnchanged(p)],
  __orders: ['With a Toronto building order', p => hasOrders(p)],
};
// Types of home: project_types.py. x.t is [types, how it's known], "s" meaning only from its size.
const PROJECT_TYPES = { a: 'Condo apartment', t: 'Townhouse', s: 'Semi-detached', h: 'Detached' };
function typeLabel(x) {
  if (!x || !x.t) return '';
  const text = [...x.t[0]].map((k, i) => (i ? PROJECT_TYPES[k].toLowerCase() : PROJECT_TYPES[k])).join(', ');
  return x.t[1] === 's' ? `Probably ${text.toLowerCase()}` : text;
}
const hasType = (p, type) => !type || (type === 'none' ? !p[9].t : !!p[9].t && p[9].t[0].includes(type));
const CONDO_PAGE = 100;
let condoShown = 0, condoRows = [], projectsLoading = null;
// Every project: HCRA's condo list, reported ones it doesn't have, and communities named on builders' websites.
function loadProjects() {
  return projectsLoading ||= Promise.all([fetch('data/projects.json').then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); }), state.moreReady]).then(([rows]) => {
    for (const p of rows) {
      const b = state.byId.get(p[5]);
      p._s = ' ' + normText([p[0], p[2], p[9].in, p[3], p[9].by, b && b.n, b && b.op, b && b.un].filter(Boolean).join(' | ')) + ' ';
      p._n = ' ' + normText(p[0]) + ' ';
    }
    state.projects = rows;
  }).catch(e => { projectsLoading = null; throw e; });
}
const hasWords = (text, toks) => toks.every(t => text.includes(' ' + t) || (t.length > 3 && text.includes(t)));
async function showCondos() {
  if (!state.projects) {
    $('#condoTbl tbody').innerHTML = '<tr><td colspan="4" class="skeleton">Loading projects…</td></tr>';
    try {
      await loadProjects();
    } catch (e) {
      $('#condoTbl tbody').innerHTML = `<tr><td colspan="4" class="error">Couldn't load projects (${esc(e.message)}).</td></tr>`;
      return;
    }
  }
  if (!$('#condoNote').innerHTML) {
    const counts = new Map(), n = f => fmtN(state.projects.filter(f).length);
    for (const p of state.projects) if (p[1]) counts.set(p[1], (counts.get(p[1]) || 0) + 1);
    $('#condoStatus').innerHTML = '<option value="">All projects</option>' +
      `<optgroup label="Looking to buy">${['__open', '__live', '__clear', '__site', '__permit'].map(k => `<option value="${k}">${esc(PROJECT_FILTERS[k][0])} (${n(PROJECT_FILTERS[k][1])})</option>`).join('')}</optgroup>` +
      `<optgroup label="Something to check">${['__trouble', '__nolicence', '__still', '__orders'].map(k => `<option value="${k}">${esc(PROJECT_FILTERS[k][0])} (${n(PROJECT_FILTERS[k][1])})</option>`).join('')}</optgroup>` +
      `<optgroup label="Status">${[...counts].sort((a, b) => b[1] - a[1]).map(([st, k]) => `<option value="${esc(st)}">${esc(st)} (${fmtN(k)})</option>`).join('')}</optgroup>`;
    $('#condoNote').innerHTML = CITY_ORDERS_NOTE + `<p class="fetch-note">Reported trouble comes from <a href="https://gtapreconwatch.ca/" target="_blank" rel="noopener">GTA Pre-Con Watch</a> (<a href="https://creativecommons.org/licenses/by-nc/4.0/" target="_blank" rel="noopener">CC BY-NC 4.0</a>), which covers the Toronto area and links to its sources. Communities come from the menus of builders' own websites and can be sold out. Ontario has no public list of new houses for sale.</p>`;
    $('#condoIntro').textContent = `${fmtN(state.meta.projects)} condo projects from HCRA's list, plus communities on builders' websites. Active ones come first.`;
  }
  const m = location.hash.match(/^#\/condos\/(.+)$/);
  if (m) $('#condoQ').value = decodeURIComponent(m[1]);
  renderCondos(true);
}
// HCRA gives no date for pending / in-progress projects; p[8] is when this site first saw the current status.
const CONDO_STILL_YEARS = 2;
const hasOrders = p => !!(p[9].o && p[9].o.length);
function condoUnchanged(p) {
  if (!p[8] || !/^(Pending|In Progress)/.test(p[1] || '')) return false;
  const [y, m, d] = state.meta.listDate.split('-');
  return p[8] <= `${+y - CONDO_STILL_YEARS}-${m}-${d}`;
}
function projectWarn(p) {
  const v = p[9].v;
  return v ? `<span class="warn-pill w${v}"><i aria-hidden="true">${v === 2 ? '✕' : '!'}</i> ${v === 2 ? 'Stop and check' : 'Check first'}</span>` : '';
}
function projectRow(p) {
  const [name, st, city, addr, units, bid, d, term, since, x] = p;
  const b = state.byId.get(bid), report = reportOf(p), url = safeUrl(x.u);
  const facts = [report && `<a href="${esc(safeUrl(report[2]))}" target="_blank" rel="noopener">${esc(REPORTED[report[0]] || 'Reported')}${report[1] ? `, ${esc(fmtDate(report[1]))}` : ''} ↗</a>`,
    x.s && `Toronto: ${STAGE[x.s[0]]} ${esc(fmtDate(x.s[1]))}`].filter(Boolean);
  const links = [url && `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer nofollow">Builder's page ↗</a>`, isActiveCondo(st, name) && projectSearch(name, addr, city, b)].filter(Boolean);
  return `<tr${/cancel/i.test(st) || isGone(p) ? ' class="hl"' : ''}><td>${projectName(name, x)} ${projectWarn(p)}<div class="muted">${[x.t && `<span class="home-type">${typeLabel(x)}</span>`, esc([addr, city].filter(v => v && v !== '*').join(', ')), ...links].filter(Boolean).join(' · ')}</div>${facts.length ? `<div>${facts.join(' · ')}</div>` : ''}${cityOrders(x.o)}</td>
    <td>${esc(st || (url ? ON_SITE : '–'))}${d ? `<div class="muted">${esc(fmtDate(d))}</div>` : since ? `<div class="muted">unchanged since at least ${esc(fmtDate(since))}</div>` : ''}</td>
    <td class="num">${units ? fmtN(units) : ''}${term ? `<div class="muted">${fmtN(term)} terminated</div>` : ''}</td>
    <td>${b ? `<button type="button" class="linkish" data-open="${esc(bid)}">${esc(b.n)}</button><div class="meta">${badge(b.st)}<span>${scoreText(b)}</span>${warnPill(b.w)}</div>` : x.by ? `<span class="muted">Reported as</span> ${esc(x.by)}` : esc(bid)}</td></tr>`;
}
function renderCondos(reset) {
  if (!state.projects) return;
  if (reset) {
    const toks = queryTokens($('#condoQ').value), st = $('#condoStatus').value, test = PROJECT_FILTERS[st];
    const type = $('#condoType').value, found = state.projects.filter(p => (!st || (test ? test[1](p) : p[1] === st)) && hasWords(p._s, toks));
    const count = k => fmtN(found.filter(p => hasType(p, k)).length), unknown = found.filter(p => !p[9].t).length;
    $('#condoType').innerHTML = `<option value="">Any type</option>${Object.entries(PROJECT_TYPES).map(([k, text]) => `<option value="${k}">${text} (${count(k)})</option>`).join('')}<option value="none">Type not known (${count('none')})</option>`;
    $('#condoType').value = type;
    const old = p => (isActiveCondo(p[1], p[0]) || (!p[1] && p[9].u) || reportOf(p) ? 0 : 1);
    condoRows = found.filter(p => hasType(p, type)).sort((a, b) => old(a) - old(b) || a._n.localeCompare(b._n));
    $('#condoTypeNote').hidden = !type || type === 'none' || !unknown;
    $('#condoTypeNote').innerHTML = `The type isn't known for ${unknown === 1 ? '1 other project' : `${fmtN(unknown)} other projects`} matching your search. <button type="button" class="linkish" data-type="none">Show ${unknown === 1 ? 'it' : 'them'}</button>`;
    condoShown = 0;
    $('#condoTbl tbody').innerHTML = '';
    if (projectView() === 'map') drawMap();
  }
  const slice = condoRows.slice(condoShown, condoShown + CONDO_PAGE);
  $('#condoTbl tbody').insertAdjacentHTML('beforeend', slice.map(projectRow).join(''));
  condoShown += slice.length;
  if (!condoRows.length) $('#condoTbl tbody').innerHTML = '<tr><td colspan="4" class="skeleton">No matching projects. Presale names often differ from the name at HCRA, so try the street or the builder.</td></tr>';
  $('#condoCount').textContent = `${fmtN(condoRows.length)} project${condoRows.length === 1 ? '' : 's'}`;
  $('#condoMore').hidden = condoShown >= condoRows.length;
}

// ---------- project map ----------
// The library and the map pictures load only when the map is opened.
const MAP_TILES = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
const MAP_CREDIT = '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors';
const PIN = [['--series-1', 6, 'No warning found'], ['--warning', 7, 'Check first'], ['--critical', 8, 'Stop and check']];
const projectView = () => (/^#\/map\b/.test(location.hash) ? 'map' : 'list');
let map = null, mapPins = null, mapLoading = null, mapFor = '';
function loadLeaflet() {
  return mapLoading ||= new Promise((done, fail) => {
    document.head.insertAdjacentHTML('beforeend', '<link rel="stylesheet" href="vendor/leaflet.css">');
    const el = document.createElement('script');
    el.src = 'vendor/leaflet.js'; el.onload = done; el.onerror = () => { mapLoading = null; fail(new Error('the map failed to load')); };
    document.head.append(el);
  });
}
function mapPopup(p) {
  const [name, st, city, addr, units, bid, , , , x] = p, b = state.byId.get(bid), report = reportOf(p);
  return `<div class="map-pop">${projectName(name, x)} ${projectWarn(p)}<div>${esc([addr, city].filter(Boolean).join(', '))}${x.at[2] === 'street' ? ' (street only, so the dot is approximate)' : ''}</div>
    <div>${esc([st, units && `${fmtN(units)} units`, typeLabel(x)].filter(Boolean).join(' · '))}</div>${report ? `<div>${esc(REPORTED[report[0]])}</div>` : ''}
    <div>${b ? `By <a href="#/b/${encodeURIComponent(bid)}">${esc(b.op || b.n)}</a>${b.r != null ? `, ${scoreText(b)}` : ''}` : x.by ? `Reported as ${esc(x.by)}` : ''}</div></div>`;
}
async function drawMap() {
  const rows = condoRows.filter(p => p[9].at);
  $('#mapNote').textContent = rows.length ? `${fmtN(rows.length)} of ${fmtN(condoRows.length)} matching projects are on the map: pending, in-progress and reported ones with an address the map service knows, and communities whose page says where they are. The table below has them all.`
    : 'None of the matching projects are on the map. Only pending, in-progress and reported projects and builders\' communities with a known address are.';
  try { await loadLeaflet(); } catch (e) { $('#mapNote').textContent = `Couldn't show the map: ${e.message}. The table below still works.`; return; }
  if (projectView() !== 'map') return;
  if (!map) {
    map = L.map('map', { preferCanvas: true, minZoom: 5, maxBounds: [[40, -97], [58, -72]] });
    L.tileLayer(MAP_TILES, { maxZoom: 19, attribution: MAP_CREDIT }).addTo(map);
    mapPins = L.layerGroup().addTo(map);
    map.setView([43.75, -79.4], 9);
  }
  map.invalidateSize();
  mapPins.clearLayers();
  const css = getComputedStyle(document.documentElement);
  for (const p of [...rows].sort((a, b) => (a[9].v || 0) - (b[9].v || 0))) {
    const [color, radius] = PIN[p[9].v || 0];
    L.circleMarker(p[9].at.slice(0, 2), { radius, color: '#fff', weight: 1.5, fillColor: css.getPropertyValue(color).trim(), fillOpacity: p[9].at[2] === 'street' ? .65 : .95 })
      .bindPopup(() => mapPopup(p), { maxWidth: 280 }).addTo(mapPins);
  }
  const asked = $('#condoQ').value.trim() + $('#condoStatus').value + $('#condoType').value;     // move only when the search changed
  if (rows.length && asked && asked !== mapFor) map.fitBounds(L.latLngBounds(rows.map(p => p[9].at.slice(0, 2))).pad(.15), { maxZoom: 14 });
  mapFor = asked;
}

// Projects whose name or address matches the builder search, shown above its results.
let stripFor = '';
function projectStrip(q) {
  const el = $('#projectStrip'), toks = queryTokens(q), key = toks.join(' ');
  stripFor = key;
  if (key.replace(/ /g, '').length < 3) { el.hidden = true; return; }
  loadProjects().then(() => {
    if (stripFor !== key) return;
    const found = state.projects.filter(p => hasWords(p._s, toks)), rank = p => (hasWords(p._n, toks) ? 0 : 2) + (isActiveCondo(p[1], p[0]) || p[9].u || reportOf(p) ? 0 : 1);
    const named = found.filter(p => rank(p) < 2).sort((a, b) => rank(a) - rank(b)), top = named.slice(0, state.filtered.length && nameMatch(state.filtered[0], toks) === 0 ? 2 : 4);
    el.hidden = !found.length;
    if (!found.length) return;
    const item = p => {
      const b = state.byId.get(p[5]), page = projectPage(p[0], p[9]), url = page || safeUrl(p[9].u), name = esc(p[0]);
      const facts = [p[2], typeLabel(p[9]), p[1] || (p[9].u ? ON_SITE.toLowerCase() : ''), b ? b.op || b.n : p[9].by].filter(Boolean).join(' · ');
      const inner = `<span><b>${name}</b> ${projectWarn(p)}</span><span class="muted">${esc(facts)}</span>`;
      return `<li>${url ? `<a href="${esc(url)}"${page ? '' : ' target="_blank" rel="noopener noreferrer nofollow"'}>${inner}</a>` : `<span class="no-page">${inner}</span>`}</li>`;
    };
    el.innerHTML = `${top.length ? `<h3>Projects</h3><ul>${top.map(item).join('')}</ul>` : ''}<a class="all" href="#/condos/${encodeURIComponent(q.trim())}">${found.length === 1 ? 'See the matching project' : `See all ${fmtN(found.length)} matching projects`} →</a>`;
  }).catch(() => { el.hidden = true; });
}

// ---------- insights ----------
async function showInsights() {
  const host = $('#insightsBody');
  if (!state.insights) {
    host.innerHTML = '<p class="skeleton">Loading…</p>';
    try {
      const r = await fetch('data/insights.json');
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      state.insights = await r.json();
    } catch (e) {
      host.innerHTML = `<p class="error">Couldn't load insights (${esc(e.message)}).</p>`;
      return;
    }
  }
  host.innerHTML = insightsHtml(state.insights);
}
// Single-series bar chart in plain HTML: bars in the accent colour, values in text ink,
// a tooltip on hover/focus, and the same numbers in a table for screen readers and copying.
function barChart({ id, title, rows, fmtLabel = x => x, horizontal = false, note = '', onClick = null }) {
  const max = Math.max(1, ...rows.map(r => r[1]));
  const tableRows = rows.map(([k, v]) => `<tr><th scope="row">${esc(fmtLabel(k))}</th><td class="num">${fmtN(v)}</td></tr>`).join('');
  const bars = rows.map(([k, v]) => {
    const pct = (v / max) * 100;
    const label = `${fmtLabel(k)}: ${fmtN(v)}`;
    const attrs = `class="bar-hit" tabindex="0" data-tip="${esc(label)}" aria-label="${esc(label)}" role="${onClick ? 'button' : 'img'}"${onClick ? ` data-chart-click="${esc(onClick)}" data-key="${esc(k)}"` : ''}`;
    return horizontal
      ? `<div class="hbar-row"><span class="hbar-label">${esc(fmtLabel(k))}</span><span ${attrs}><span class="hbar" style="width:${pct.toFixed(1)}%"></span></span><span class="hbar-val">${fmtN(v)}</span></div>`
      : `<span ${attrs} style="--h:${pct.toFixed(1)}%"><span class="vbar"></span></span>`;
  }).join('');
  const axis = horizontal ? '' : `<div class="vaxis" aria-hidden="true">${rows.map(([k]) => `<span>${esc(fmtLabel(k))}</span>`).join('')}</div>`;
  return `<figure class="chart" id="${id}"><figcaption><b>${esc(title)}</b>${note ? `<span class="muted"> ${note}</span>` : ''}</figcaption>
    <div class="${horizontal ? 'hbars' : 'vbars'}" role="group" aria-label="${esc(title)}">${bars}</div>${axis}
    <details class="as-table"><summary>Show as table</summary><table class="tbl compact"><tbody>${tableRows}</tbody></table></details></figure>`;
}
const FLAG_NAMES = { owes: 'Owes Tarion', conditions: 'Licence conditions', convicted: 'Convicted', insolvent: 'Insolvency',
  condo: 'Cancelled condo', nop: 'HCRA proposal pending', charged: 'Open charges', linked: 'Linked to problem builder', personConvicted: 'Director/officer convicted',
  phoenix: 'Licensed after a linked problem' };
const FLAG_FILTER = { owes: 'owes', conditions: 'conditions', convicted: 'convicted', insolvent: 'insolvent', condo: 'condo', nop: 'nop', charged: 'charged', linked: 'linked', personConvicted: 'pconv', phoenix: 'phoenix' };
function moversHtml(mv) {
  if (!mv || !mv.n) return '';
  const table = (title, rows) => `<figure class="chart"><figcaption><b>${esc(title)}</b></figcaption>
    <div class="table-wrap"><table class="tbl compact"><thead><tr><th scope="col">Builder</th><th scope="col" class="num">${esc(fmtDate(mv.since))}</th><th scope="col" class="num">Now</th><th scope="col" class="num">Homes now</th></tr></thead><tbody>` +
    (rows.map(([id, r0, r1, , h1]) => `<tr><td>${state.byId.has(id) ? `<button type="button" class="linkish" data-open="${esc(id)}">${esc(nameOf(id))}</button>` : esc(id)}</td>
      <td class="num">${r0.toFixed(1)}</td><td class="num"><b>${r1.toFixed(1)}</b></td><td class="num">${fmtN(h1)}</td></tr>`).join('') || '<tr><td colspan="4" class="muted">None</td></tr>') +
    `</tbody></table></div></figure>`;
  return `<h3>Biggest score changes since ${esc(fmtDate(mv.since))}</h3>
    <p class="muted">Of ${fmtN(mv.n)} licensed builders with ${fmtN(mv.minHomes)}+ homes of their own both then and now, <b>${fmtN(mv.up)}</b> rose and <b>${fmtN(mv.down)}</b> fell by ${mv.minDelta.toFixed(1)} points or more.
      Both scores use today's method. Scores rank builders against each other, so one can move because others did.</p>
    <div class="chart-grid">${table('Improved most', mv.topUp)}${table('Worsened most', mv.topDown)}</div>`;
}
function insightsHtml(i) {
  const bins = i.ratingBins.map((n, k) => [`${(1 + k * 0.5).toFixed(1)}${k === 7 ? '–5.0' : '–' + (1.4 + k * 0.5).toFixed(1)}`, n]);
  const years = i.firstLicensed.filter(([y]) => y >= 2000);
  const m = state.meta;
  let html = `<div class="kpis mini">
      <div class="kpi"><span class="kpi-label">Licensed builders</span><span class="kpi-value">${fmtN(m.licensed)}</span></div>
      <div class="kpi"><span class="kpi-label">With a score</span><span class="kpi-value">${fmtN(m.ratedLicensed)} <small class="muted">(${Math.round((m.ratedLicensed / m.licensed) * 100)}%)</small></span></div>
      <div class="kpi"><span class="kpi-label">Too little history for one</span><span class="kpi-value">${fmtN(m.fewLicensed)}</span></div>
      <div class="kpi"><span class="kpi-label">Uncertain score (grey)</span><span class="kpi-value">${fmtN(i.unsure)} <small class="muted">(${Math.round((i.unsure / i.rated) * 100)}% of scores)</small></span></div>
      <div class="kpi"><span class="kpi-label">With any warning</span><span class="kpi-value">${fmtN(i.flagged)} <small class="muted">(${Math.round((i.flagged / (i.rated + i.few + i.unrated)) * 100)}%)</small></span></div>
      <div class="kpi"><span class="kpi-label">With a serious warning</span><span class="kpi-value">${fmtN(i.serious)} <small class="muted">(${Math.round((i.serious / (i.rated + i.few + i.unrated)) * 100)}%)</small></span></div>
      <div class="kpi"><span class="kpi-label">Rated mostly on a group record</span><span class="kpi-value">${fmtN(i.groupBasis)}</span></div>
      <div class="kpi"><span class="kpi-label">High-confidence ratings</span><span class="kpi-value">${fmtN(i.confidence.high)}</span></div>
    </div>`;
  html += `<div class="chart-grid">`;
  html += barChart({ id: 'chRatings', title: 'Ratings of licensed builders', rows: bins, note: `3 is the middle established builder. Another ${fmtN(i.few)} have too little history to rate and ${fmtN(i.unrated)} have no warranty record.` });
  html += barChart({ id: 'chFlags', title: 'Warnings among licensed builders', rows: i.flags.map(([k, v]) => [k, v]), fmtLabel: k => FLAG_NAMES[k] || k, horizontal: true, onClick: 'flag',
    note: 'Select a bar to list those builders.' });
  html += `</div>`;
  html += moversHtml(i.movers);
  html += barChart({ id: 'chYears', title: 'Builders by year first registered or licensed (all statuses)', rows: years, fmtLabel: y => String(y),
    note: 'Includes builders that are no longer licensed.' });
  html += `<h3>Cities with the most licensed builders</h3>
    <div class="table-wrap"><table class="tbl" id="cityTbl"><thead><tr><th scope="col">City (head office)</th><th scope="col" class="num">Licensed</th>
      <th scope="col" class="num">Rated</th><th scope="col" class="num">Median rating</th><th scope="col" class="num">With warnings</th><th scope="col" class="num">Homes ${esc(deliveredSince())}</th></tr></thead><tbody>` +
    i.cities.map(([c, n, rated, med, flagged, homes]) => `<tr><td><a href="?city=${encodeURIComponent(c)}#/" data-city="${esc(c)}">${esc(c)}</a></td><td class="num">${fmtN(n)}</td>
      <td class="num">${fmtN(rated)}</td><td class="num">${med != null ? med.toFixed(1) : '–'}</td>
      <td class="num">${fmtN(flagged)} <span class="muted">(${Math.round((flagged / n) * 100)}%)</span></td><td class="num">${fmtN(homes)}</td></tr>`).join('') +
    `</tbody></table></div><p class="fetch-note">City is the builder's head-office city from HCRA, not where it builds.</p>`;
  return html;
}
function chartTip(e) {
  const tip = $('#tip');
  const t = e.target.closest && e.target.closest('[data-tip]');
  if (!t) { tip.hidden = true; return; }
  tip.textContent = t.dataset.tip;
  tip.hidden = false;
  const r = t.getBoundingClientRect();
  const x = e.clientX ?? (r.left + r.width / 2), y = e.clientY ?? r.top;
  tip.style.left = Math.min(window.innerWidth - tip.offsetWidth - 8, Math.max(8, x + 12)) + 'px';
  tip.style.top = Math.max(8, y - tip.offsetHeight - 10) + 'px';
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
const vsAvg = (sb, k) => (sb && sb.h ? `${per100(sb[k], sb.h)}${sb[k] ? ` <span class="muted">(${(sb[k] / sb.h * 100 / state.meta.pop[k]).toFixed(1)}× avg)</span>` : ''}` : '–');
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
  const defs = [
    ['Licence status', (b) => badge(b.st)],
    ['Rating', (b) => `${scoreRing(b)} <div>${scoreLabel(b)}${b.r != null && !b.wd ? ` · ${['low', 'medium', 'high'][b.cf]} confidence` : ''}</div>`],
    ['Licence and money warnings', (b) => (b.w ? `<span class="chips">${warnPill(b.w)}${flagChips(b.f)}</span>` : 'None')],
    ['Likely range', (b, d) => (d.sb && d.sb.rng ? `${d.sb.rng[0].toFixed(1)}–${d.sb.rng[1].toFixed(1)}` : '–')],
    ['Score vs similar builders', (b, d) => (b.v != null && d.sb && d.sb.peer ? `<b>${b.v.toFixed(1)}</b> · rated higher than ${d.sb.peer.p}% <span class="muted">(median ${d.sb.peer.med.toFixed(1)})</span>` : '–')],
    ['Record used', (b) => (b.r == null ? '–' : b.g ? `Group: ${esc(b.un || '')}` : 'Own')],
    ['Homes with no problem on record', (b, d) => { const s = d.sb && cleanShare(d.sb); return s ? `${s[0].toUpperCase() + s.slice(1)}${d.sb.peer && d.sb.peer.ok != null ? ` <span class="muted">(similar builders ${d.sb.peer.ok.toFixed(1)}%)</span>` : ''}` : '–'; }],
    ['Warranty record alone', (b, d) => (d.sb && d.sb.rec != null ? d.sb.rec.toFixed(1) : '–')],
    ['Years in business', (b, d) => (d.sb && d.sb.rec != null ? `${d.sb.age ? yearsText(d.sb.age) : 'Unknown'} <span class="muted">(${ageMove(b, d.sb)} on the score)</span>` : '–')],
    ['Homes delivered', (b, d) => (d.sb && d.sb.h ? fmtN(d.sb.h) + (d.sb.basis === 'g' ? ' (group)' : '') : fmtN(b.h))],
    ['Home type', (b) => HOME_TYPES[b.t] || '–'],
    ['Conciliations / 100 homes', (b, d) => vsAvg(d.sb, 'cc')],
    ['Minor claims / 100 homes', (b, d) => vsAvg(d.sb, 'mi')],
    ['Major claims / 100 homes', (b, d) => vsAvg(d.sb, 'ma')],
    ['Owed to Tarion', (b, d) => (d.go ? `${money.format(d.go)} <span class="muted">(group)</span>` : money.format((d.own && d.own.owed) || 0))],
    ['HCRA notices', (b, d) => fmtN((d.nops || []).length)],
    ['Charges / convictions', (b, d) => `${fmtN((d.charges || []).filter(c => c.s === 'charged').length)} / ${fmtN((d.charges || []).filter(c => c.s === 'convicted').length)}`],
    ['Cancelled condo projects', (b, d) => fmtN((d.condos || []).filter(c => /cancel/i.test(c.st)).length)],
    ['Linked builders with a serious record', (b, d) => fmtN(d.lkn || 0)],
    ['Licensed after a linked problem', (b) => ((b.f || 0) & F.PHOENIX ? 'Yes' : 'No')],
    ["Tarion Homeowners' Choice Award", (b) => (b.aw ? `${b.aw[0] ? 'Winner' : 'Finalist'} ${b.aw[1]}${b.aw[2] ? ' <span class="muted">(group)</span>' : ''}` : '–')],
    ['People with personal convictions', (b, d) => fmtN((d.pp || []).filter(p => p[4]).length)],
    ['First licensed', (b, d) => esc(fmtDate((d.lic || {}).first) || '–')],
    ['Licence expiry', (b, d) => esc(fmtDate((d.lic || {}).exp) || '–')],
    ['City', (b) => esc(b.c || '–')],
    ['Active condo projects', (b) => (b.ap ? fmtN(b.ap) : '–')],
    ['New homes', (b, d) => saleLinks(b, d, 'linkish').join('<br>') || '–'],
    ['Check reviews', (b) => reviewLinks(b).links.map(([l, u]) => `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer nofollow">${l.replace(' (Google search)', '')} ↗</a>`).join('<br>')],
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
  const head = ['licence_or_id', 'name', 'operating_name', 'status', 'city', 'related_group', 'rating', 'score_vs_similar', 'rating_basis',
    'confidence', 'homes_under_warranty_own', 'homes_under_warranty_basis', 'home_type', 'warning_level', 'warnings', 'tarion_award', 'first_licensed_year', 'hcra_profile'];
  const lines = [head.join(',')];
  for (const b of state.filtered) {
    const flags = FLAG_INFO.filter(([bit]) => (b.f || 0) & bit).map(([, l]) => l).join('; ');
    lines.push([b.id, b.n, b.op || '', statusLabel(b.st), b.c || '', b.un || '', b.r ?? '', b.v ?? '', b.r == null ? '' : b.g ? 'group' : 'own',
      b.few ? 'too little history' : b.r == null ? '' : ['low', 'medium', 'high'][b.cf], b.h || 0, homesOf(b), PEER_TYPES[b.t] || '', ['none', 'warning', 'serious'][b.w || 0], flags,
      b.aw ? `${b.aw[0] ? 'winner' : 'finalist'} ${b.aw[1]}${b.aw[2] ? ' (group)' : ''}` : '', b.y || '', officialUrl(b)].map(csvCell).join(','));
  }
  const blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `ontario-builders-${state.meta.listDate}.csv`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// Jump to the search view with a fresh set of filters (used by Insights links).
function applyPreset(preset) {
  state.f = { ...DEFAULTS, ...preset };
  syncControls();
  writeUrl();
  applyFilters();
  go('#/');
  window.scrollTo(0, 0);
}

// ---------- deposits (the rules are in deposit.js) ----------
const dollars = n => '$' + fmtN(Math.round(n));
const readMoney = el => Number(el.value.replace(/[^\d.]/g, '')) || 0;
function localToday() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
function showDeposits(id) {
  const b = state.byId.get(id);
  if (!$('#depSigned').value) $('#depSigned').value = localToday();
  if (b && state.depositFor !== id) $('#depType').value = b.t === 'c' ? 'c' : 'f';
  state.depositFor = id;
  $('#depBuilder').innerHTML = b ? `<p class="summary"><b>Builder:</b> <button type="button" class="linkish" data-open="${esc(b.id)}">${esc(b.n)}</button> ${badge(b.st)} ${b.w ? warnPill(b.w) : ''}
    ${b.st.startsWith('Licensed') ? (b.w ? '<br>Read its warnings before you pay anything.' : '') : '<br><b>It isn\'t licensed now.</b> Don\'t pay a deposit unless HCRA confirms it can sell you a home.'}</p>` : '';
  $('#depChecked').textContent = fmtDate(DEPOSIT_RULES.checked);
  const sizes = [5, 10, 15, 20];
  $('#depTable').innerHTML = `<thead><tr><th scope="col">Price</th>${sizes.map(p => `<th scope="col" class="num">${p}%<span class="wide"> deposit</span></th>`).join('')}</tr></thead><tbody>` +
    [600000, 800000, 1000000, 1250000, 1500000, 2000000].map(price => `<tr><th scope="row">${dollars(price)}</th>${sizes.map(p => {
      const { gap } = depositCoverage({ type: 'f', price, paid: price * p / 100, signed: '2026-01-01' });
      return `<td class="num${gap ? ' gap' : ''}">${dollars(gap)}</td>`;
    }).join('')}</tr>`).join('') + '</tbody>';
  renderDeposit();
}
function renderDeposit() {
  const type = $('#depType').value;
  const signed = $('#depSigned').value || localToday();
  const price = readMoney($('#depPrice'));
  const paid = readMoney($('#depPaid'));
  const today = localToday();
  const r = depositCoverage({ type, price, paid, signed, registered: $('#depReg').checked, today });
  $('#depPriceWrap').hidden = type !== 'f';
  $('#depRegWrap').hidden = !r.register;
  $('#depPaidLabel').textContent = type === 'l' ? 'Paid beyond the work done so far ($)' : 'Total paid before closing ($)';
  const box = $('#depResult');
  if (!paid || (type === 'f' && !price)) { box.innerHTML = '<p class="summary">Enter the price and what you\'ve paid or will pay.</p>'; return; }

  const share = v => (v / paid * 100).toFixed(1);
  const bar = (a, b, la, lb) => `<div class="dep-bar" role="img" aria-label="${esc(`${la} ${dollars(a)}${b ? `, ${lb} ${dollars(b)}` : ''}`)}">${a ? `<span class="ok" style="width:${share(a)}%"></span>` : ''}${b ? `<span class="no" style="width:${share(b)}%"></span>` : ''}</div>
    <div class="dep-key"><span><i class="ok"></i>${la} <b>${dollars(a)}</b></span>${b ? `<span><i class="no"></i>${lb} <b>${dollars(b)}</b></span>` : ''}</div>`;
  const notes = [];
  let head;
  let chart;
  if (type === 'c') {
    head = `All ${dollars(paid)} must be held in trust or insured`;
    chart = bar(paid, 0, 'Must be in trust or insured', '');
    notes.push(`<b>If the builder broke that rule,</b> Tarion pays up to ${dollars(r.limit)} plus some interest${r.gap ? `, which would leave ${dollars(r.gap)} for you to recover yourself` : ''}. So get written proof of trust after each payment.`);
    notes.push('<b>The builder can spend the money</b> once an insurance policy or Tarion guarantee has replaced it. That\'s legal, and you can ask for a copy of the policy.');
    notes.push('<b>10 days to cancel</b> for any reason, counted from the day you have the signed agreement, the disclosure statement and the condo guide, whichever comes last.');
  } else {
    head = r.gap ? `${dollars(r.gap)} of your ${dollars(paid)} isn't covered` : `All ${dollars(paid)} is within Tarion's limit`;
    chart = bar(r.covered, r.gap, 'Covered by Tarion', 'Not covered');
    if (type === 'f') {
      notes.push(r.gap ? `<b>To be fully covered at this price,</b> keep everything you pay before closing to ${dollars(r.limit)} or less.` : `<b>Tarion's limit at this price is ${dollars(r.limit)}.</b> Upgrades you pay for before closing count toward it.`);
      if (!r.gap && r.limit > paid) notes[0] += ` You have ${dollars(r.limit - paid)} of room left.`;
    } else {
      notes.push(`<b>Tarion's limit is ${dollars(r.limit)}</b> when a builder doesn't finish a home on your own land. It covers what you paid beyond the value of the work and materials supplied, so pay in stages, after the work is done.`);
    }
  }
  if (r.register) {
    const { by, state: st, cutsCoverage } = r.register;
    const day = esc(fmtDate(by));
    if (st === 'done') notes.push(`<b>Signed up on time.</b> You qualify for the full limit.`);
    else if (st === 'open') notes.push(`<b>Sign up with Tarion by ${day}</b> (45 days after signing). ${cutsCoverage ? 'If you miss it, your claim could be paid only in part.' : 'Missing it doesn\'t cut the coverage on an agreement signed before 2027, but the rule still applies.'} <a href="https://www.tarion.com/registermyhome" target="_blank" rel="noopener">Sign up ↗</a>`);
    else notes.push(cutsCoverage
      ? `<b>The sign-up deadline was ${day}.</b> Your claim would come from a $15 million yearly fund, shared with everyone else who missed it. You'd get the full limit in a normal year and less in a bad one.`
      : `<b>The sign-up deadline was ${day}.</b> That doesn't cut the coverage on an agreement signed before 2027. Sign up anyway, so Tarion can check the sale is legal. <a href="https://www.tarion.com/registermyhome" target="_blank" rel="noopener">Sign up ↗</a>`);
  }
  if (type === 'f' && signed >= today && signed < DEPOSIT_RULES.coolingOffFrom) notes.push('<b>No cooling-off period.</b> Have a lawyer read the agreement before you sign, or make it conditional on that.');
  if (r.yearToClaim) notes.push('<b>If the deal falls through, claim within one year.</b> After that Tarion pays nothing.');
  box.innerHTML = `<div class="dep-result"><p class="dep-head${type !== 'c' && r.gap ? ' bad' : ''}">${head}</p>${chart}<ul>${notes.map(n => `<li>${n}</li>`).join('')}</ul></div>`;
}

// ---------- routing ----------
const VIEWS = ['search', 'condos', 'recent', 'watch', 'compare', 'insights', 'deposits', 'about'];
function currentView() {
  const h = location.hash || '#/';
  if (/^#\/map\b/.test(h)) return 'condos';
  const m = h.match(/^#\/(condos|recent|watch|compare|insights|deposits|about)\b/);
  return m ? m[1] : 'search';
}
function route() {
  const h = location.hash || '#/';
  const view = currentView();
  for (const v of VIEWS) $(`#view-${v}`).hidden = v !== view;
  for (const a of $$('.tabs a')) {
    if (a.dataset.view === view) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  }
  $('#moreTabs').classList.toggle('here', !!$('#moreTabs a[aria-current]'));
  if (view === 'condos') {
    const onMap = projectView() === 'map';
    $('#mapBox').hidden = !onMap;
    for (const a of $$('#projectViews a')) a.setAttribute('aria-current', a.dataset.pv === (onMap ? 'map' : 'list'));
  }
  // These views name builders of any status, so they wait for the full list.
  const whenComplete = (placeholder, fn) => {
    if (state.moreLoaded) return fn();
    placeholder();
    state.moreReady.then(() => { if (currentView() === view) fn(); });
  };
  if (view === 'recent') whenComplete(() => { if (!state.recent) $('#recentTbl tbody').innerHTML = '<tr><td colspan="5" class="skeleton">Loading…</td></tr>'; }, showRecent);
  if (view === 'condos') whenComplete(() => { if (!state.projects) $('#condoTbl tbody').innerHTML = '<tr><td colspan="4" class="skeleton">Loading projects…</td></tr>'; }, showCondos);
  if (view === 'watch') whenComplete(() => { $('#watchBody').innerHTML = '<p class="skeleton">Loading…</p>'; }, renderWatch);
  if (view === 'insights') showInsights();
  if (view === 'deposits') {
    const id = decodeURIComponent((h.match(/^#\/deposits\/(.+)$/) || [])[1] || '');
    if (id && !state.byId.has(id)) whenComplete(() => {}, () => showDeposits(id));
    else showDeposits(id);
  }
  if (view === 'compare') {
    whenComplete(() => { $('#compareBody').innerHTML = '<p class="skeleton">Loading…</p>'; }, () => {
      const ids = (h.match(/^#\/compare\/(.+)$/) || [])[1];
      if (ids) {
        state.pins = decodeURIComponent(ids).split(',').filter(id => state.byId.has(id)).slice(0, MAX_PINS);
        savePins();
      }
      renderCompare();
    });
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
  $('#nEst').textContent = fmtN(m.established);
  $('#asOf').textContent = ` as of ${fmtDate(m.listDate)}`;
  if (m.unsure) $('#unsureShare').textContent = `${Math.round(m.unsure / m.ratedLicensed * 100)}%`;
  for (const el of $$('[data-pop]')) {
    const k = el.dataset.pop;
    el.textContent = m.pop[k].toFixed(k === 'ma' ? 3 : 2);
  }
  for (const el of $$('[data-param]')) {
    const v = m.params[el.dataset.param];
    if (v != null) el.textContent = v;
  }
  if (m.oldestFetch) $('#oldestFetch').textContent = `as long ago as ${fmtDate(m.oldestFetch)}`;
  $('#genInfo').textContent = `Site data generated ${fmtDate(m.generated.slice(0, 10))} from ${fmtN(m.total)} HCRA directory entries. Ratings compare builders with ${fmtN(m.established)} established licensed builders; currently licensed builders delivered ${fmtN(m.popHomes)} homes since ${homesSince()}.`;
  $('#footDates').textContent = `Builder list as of ${fmtDate(m.listDate)}.`;
  // The weekly refresh refuses to publish broken data, so a failure shows up as old data: say so.
  const [ly, lm, ld] = m.listDate.split('-').map(Number);
  const age = Math.floor((Date.now() - new Date(ly, lm - 1, ld).getTime()) / 86400000);
  if (age > STALE_DAYS) {
    const note = $('#staleNotice');
    note.innerHTML = `<b>This data is ${fmtN(age)} days old</b> (HCRA's list as of ${esc(fmtDate(m.listDate))}). The weekly refresh may have stopped, so licence statuses here could be out of date. Check the <a href="${OBD}/" target="_blank" rel="noopener">official HCRA directory</a> before relying on them.`;
    note.hidden = false;
  }
  if (m.people) {
    $('#peopleStats').textContent = `HCRA lists ${fmtN(m.people.persons)} principals, directors and officers; ${fmtN(m.people.shared)} of them are listed at two or more builders.`;
  }
  const cities = new Map();
  for (const b of state.all) if (b.c && b.st.startsWith('Licensed')) cities.set(b.c, (cities.get(b.c) || 0) + 1);
  $('#cityList').innerHTML = [...cities.entries()].filter(([, n]) => n >= 2).sort((a, b) => b[1] - a[1]).slice(0, 400)
    .map(([c]) => `<option value="${esc(c)}">`).join('');
}

function bind() {
  let t;
  $('#q').addEventListener('input', e => {
    clearTimeout(t);
    t = setTimeout(() => { state.f.q = e.target.value; writeUrl(); syncSort(); applyFilters(); }, 160);
  });
  const onChange = (sel, key, val = el => el.value) => $(sel).addEventListener('change', e => {
    state.f[key] = val(e.target); writeUrl(); applyFilters();
  });
  onChange('#fStatus', 'st');
  onChange('#fRating', 'r');
  onChange('#fHomes', 'h');
  onChange('#fType', 't');
  onChange('#fNew', 'np');
  onChange('#fFlags', 'fl');
  $('#fCity').addEventListener('change', e => { state.f.city = e.target.value; writeUrl(); applyFilters(); });
  $('#fSort').addEventListener('change', e => { state.f.sort = e.target.value; writeUrl(); applyFilters(); });
  $('#resetBtn').addEventListener('click', () => { state.f = { ...DEFAULTS, q: state.f.q, sort: state.f.sort }; syncControls(); writeUrl(); applyFilters(); });
  $('#controls').addEventListener('submit', () => $('#q').blur());      // on phones, close the keyboard to show the results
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
    const person = e.target.closest('[data-person]');
    if (person) return togglePerson(person);
    const watch = e.target.closest('[data-watch]');
    if (watch) return toggleWatch(watch.dataset.watch);
    const seen = e.target.closest('[data-seen]');
    if (seen) return markSeen([seen.dataset.seen]);
    if (e.target.closest('#seenAll')) return markSeen(Object.keys(state.watch));
    if (e.target.closest('[data-print]')) return window.print();
    const unfold = e.target.closest('[data-unfold]');
    if (unfold) {
      const all = $$('#dBody details'), open = all.some(x => !x.open);
      for (const x of all) x.open = open;
      unfold.textContent = open ? 'Close every section' : 'Open every section';
      return;
    }
    if (e.target.closest('#condoMore')) return renderCondos(false);
    const bar = e.target.closest('[data-chart-click="flag"]');
    if (bar) return applyPreset({ fl: FLAG_FILTER[bar.dataset.key] || 'any' });
    const cityLink = e.target.closest('[data-city]');
    if (cityLink) { e.preventDefault(); return applyPreset({ city: cityLink.dataset.city }); }
    const copy = e.target.closest('[data-copy]');
    if (copy) {
      const url = location.href;
      (navigator.clipboard ? navigator.clipboard.writeText(url) : Promise.reject())
        .then(() => { copy.textContent = 'Link copied'; }, () => { window.prompt('Copy this link:', url); });
    }
  });
  const tabs = $('#moreTabs');           // the More menu closes when something else is tapped, or with Esc
  document.addEventListener('click', e => { if (tabs.open && (!tabs.contains(e.target) || e.target.closest('a'))) tabs.open = false; });
  let shut = [];                          // print a profile with every section open
  window.addEventListener('beforeprint', () => { shut = $$('#dBody details:not([open])'); for (const x of shut) x.open = true; });
  window.addEventListener('afterprint', () => { for (const x of shut) x.open = false; });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && tabs.open) { tabs.open = false; $('summary', tabs).focus(); return; }
    if (e.key === 'Escape' && state.selected) { go('#/'); if (state.lastFocus) state.lastFocus.focus(); }
    if (e.key === '/' && document.activeElement === document.body) { e.preventDefault(); $('#q').focus(); }
  });
  $('#recentQ').addEventListener('input', () => state.recent && renderRecent());
  $('#depForm').addEventListener('input', renderDeposit);
  for (const sel of ['#depPrice', '#depPaid']) $(sel).addEventListener('change', e => { const v = readMoney(e.target); e.target.value = v ? fmtN(Math.round(v)) : ''; });
  let ct;
  $('#condoQ').addEventListener('input', () => { clearTimeout(ct); ct = setTimeout(() => renderCondos(true), 160); });
  for (const id of ['#condoStatus', '#condoType']) $(id).addEventListener('change', () => renderCondos(true));
  $('#condoTypeNote').addEventListener('click', e => {
    if (e.target.closest('[data-type]')) { $('#condoType').value = 'none'; renderCondos(true); $('#condoType').focus(); }
  });
  for (const ev of ['mousemove', 'focusin']) document.addEventListener(ev, e => { if (e.target.closest && e.target.closest('.chart')) chartTip(e); else if (!$('#tip').hidden) $('#tip').hidden = true; });
  document.addEventListener('keydown', e => {
    const bar = e.target.closest && e.target.closest('[data-chart-click]');
    if (bar && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); bar.click(); }
  });
  window.addEventListener('popstate', () => { route(); renderTray(); });
  window.addEventListener('hashchange', () => { route(); renderTray(); });
}

async function init() {
  readUrl();
  syncControls();
  $('#filterBox').open = matchMedia('(min-width: 921px)').matches;       // folded away on phones and tablets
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
  state.moreReady.then(() => {
    if (state.partial || state.moreError) applyFilters();
    renderWatchBadge();
  });
}

init();
