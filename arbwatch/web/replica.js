'use strict';
// Upside / OddsJam / PickTheOdds tools arbwatch was missing: book optimizer, parlay
// builder, line alerts, price history chart, hide games, more calculators.
// Loaded after tools.js and before board.js; uses their helpers at call time. Read only.

// ---------- hidden games (PickTheOdds "hide/block an event") ----------
const HIDE = {ids: new Set()};
try { HIDE.ids = new Set(JSON.parse(localStorage.getItem('aw-hidden') || '[]')); } catch {}
const saveHidden = () => { try { localStorage.setItem('aw-hidden', JSON.stringify([...HIDE.ids].slice(-500))); } catch {} };
window.isHidden = g => HIDE.ids.has(g.event_id);

// ---------- shared math (display only) ----------
const fairP = (g, o) => { const p = Number(g.fair_probability?.[o]); return p > 0 && p < 1 ? p : null; };
const quoteEV = (g, q) => { const p = fairP(g, q.outcome); return p ? p * Number(q.after_fees || q.odds) - 1 : null; };

// ---------- Book optimizer (Upside "Sports Betting Optimizer") ----------
// Pick the app you bet at; every price it has (game lines + props) is ranked by EV
// against the fair price, with the same bet at your other apps beside it.
const BO = {venue: 'kalshi', plusOnly: true};
try { Object.assign(BO, JSON.parse(localStorage.getItem('aw-bookopt') || '{}')); } catch {}
const saveBO = () => { try { localStorage.setItem('aw-bookopt', JSON.stringify(BO)); } catch {} };
function bookRows(all) {
  const out = [];
  for (const g of all) {
    for (const q of g.quotes || []) {
      if (q.venue !== BO.venue || q.role !== 'bet') continue;
      const ev = quoteEV(g, q);
      if (ev == null || (BO.plusOnly && ev <= 0)) continue;
      const others = (g.quotes || []).filter(x => x.outcome === q.outcome && x.venue !== q.venue)
        .sort((a, b) => Number(b.odds) - Number(a.odds)).slice(0, 4);
      out.push({g, q, ev, p: fairP(g, q.outcome), others});
    }
  }
  return out.sort((a, b) => b.ev - a.ev);
}
TOOLS.bookopt = {
  title: 'Book optimizer', noTabs: false,
  count: all => bookRows(all).length,
  mount: () => '<div class="tool" id="bookopt"></div>',
  update(el, all) {
    const list = bookRows(all);
    const pick = BET.map(v => `<button class="chip book ${BO.venue === v ? 'on' : ''}" data-bo="${v}">${chip(v)} ${esc(venue(v).name)}</button>`).join('');
    const head = `<p class="note">Pick the app you bet at. Every price it has, game lines and props, ranked by EV against the no-vig fair price (after fees), with the same bet at your other apps. Any single bet can lose.</p>
      <div class="chips books"><small>MY BOOK</small>${pick}<span class="sep"></span><button class="chip ${BO.plusOnly ? 'on' : ''}" data-bo-plus>+EV only</button></div>`;
    const cols = [...new Set(list.flatMap(r => r.others.map(o => o.venue)))]
      .sort((a, b) => (BET.includes(a) ? 0 : 1) - (BET.includes(b) ? 0 : 1) || venue(a).name.localeCompare(venue(b).name));
    const initials = r => { const w = String(r.q.outcome).replace(/\b(Over|Under|Yes|No)\b.*$/, '').trim().split(/\s+/); return (w.length > 1 ? w[0][0] + w[w.length - 1][0] : w[0].slice(0, 3)).toUpperCase(); };
    const priceAt = (r, v) => { const o = (r.g.quotes || []).find(x => x.venue === v && x.outcome === r.q.outcome); return o ? `<b class="${Number(o.odds) > Number(r.q.odds) ? 'better' : ''}">${esc(odds(o.odds))}</b>` : '<span class="dash"></span>'; };
    const body = !list.length
      ? empty(`Nothing at ${venue(BO.venue).name} right now`, BO.plusOnly ? 'No price there beats the fair price in the last scan. Turn off "+EV only" to see every line ranked.' : 'No priced markets with a fair price at this app in the last scan.')
      : `<div class="otable-wrap"><table class="otable opt"><thead><tr><th>Play</th><th class="c">${chip(BO.venue)}</th><th class="c">EV ▾</th><th>To hit</th>${cols.map(v => `<th class="c" title="${esc(venue(v).name)}">${chip(v)}</th>`).join('')}</tr></thead><tbody>${list.slice(0, 200).map(r => `
        <tr><td class="play"><span class="av">${esc(initials(r))}</span><div><small><i class="lg">${esc(sportName(r.g.sport))}</i> ${esc(r.g.title)} · ${esc(when(r.g.commence_at))}</small><b>${esc(r.q.outcome)}</b><span class="mkt">${esc(cap(r.g.market))}</span></div></td>
        <td class="c price">${r.q.url && safeURL(r.q.url, r.q.venue) ? `<a href="${esc(safeURL(r.q.url, r.q.venue))}" target="_blank" rel="noopener noreferrer">${esc(odds(r.q.odds))} ↗</a>` : esc(odds(r.q.odds))}</td>
        <td class="c"><span class="evpill ${r.ev > 0 ? 'pos' : 'neg'}">${pctTxt(r.ev)}</span></td>
        <td>${(r.p * 100).toFixed(1)}%<small class="muted fair">fair ${esc(odds(1 / r.p))}</small></td>
        ${cols.map(v => `<td class="c">${priceAt(r, v)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
    el.querySelector('#bookopt').innerHTML = head + body;
  },
};

// ---------- Parlay builder (OddsJam) ----------
// Legs from different games at one app, each better than fair. Parlay EV assumes the
// app pays the product of the single-leg odds (check: Kalshi combos are priced separately).
const PB = {venue: 'novig', legs: 3, maxOdds: 2000};
try { Object.assign(PB, JSON.parse(localStorage.getItem('aw-parlay') || '{}')); } catch {}
const savePB = () => { try { localStorage.setItem('aw-parlay', JSON.stringify(PB)); } catch {} };
function parlayLegs(all) {
  const best = new Map();  // one leg per game: the highest-EV price
  for (const g of all) {
    if (g.live) continue;
    for (const q of g.quotes || []) {
      if (q.venue !== PB.venue || q.role !== 'bet') continue;
      const ev = quoteEV(g, q);
      if (ev == null || ev <= 0) continue;
      const cur = best.get(g.event_id);
      if (!cur || ev > cur.ev) best.set(g.event_id, {g, q, ev, p: fairP(g, q.outcome), d: Number(q.odds)});
    }
  }
  return [...best.values()].sort((a, b) => b.ev - a.ev);
}
function buildParlays(legs, n, maxDec, keep = 5) {
  // Small beam search: grow parlays leg by leg, keep the best few by EV under the odds cap.
  let beams = [{legs: [], p: 1, d: 1}];
  for (let k = 0; k < n; k++) {
    const next = [];
    for (const b of beams) for (const l of legs) {
      if (b.legs.includes(l) || (b.legs.length && legs.indexOf(l) < legs.indexOf(b.legs[b.legs.length - 1]))) continue;
      const d = b.d * l.d;
      if (d > maxDec) continue;
      next.push({legs: [...b.legs, l], p: b.p * l.p, d});
    }
    beams = next.sort((a, b) => b.p * b.d - a.p * a.d).slice(0, 40);
  }
  return beams.filter(b => b.legs.length === n).slice(0, keep).map(b => ({...b, ev: b.p * b.d - 1}));
}
TOOLS.parlay = {
  title: 'Parlay builder', noTabs: true,
  count: () => null,
  mount: () => '<div class="tool" id="parlay"></div>',
  update(el, all) {
    const legs = parlayLegs(all), maxDec = 1 + PB.maxOdds / 100;
    const parlays = buildParlays(legs, PB.legs, maxDec);
    const stake = stakeTotal();
    const pick = BET.map(v => `<button class="chip book ${PB.venue === v ? 'on' : ''}" data-pb="${v}">${chip(v)} ${esc(venue(v).name)}</button>`).join('');
    const form = `<p class="note">Builds parlays from +EV legs at one app, one leg per game so legs don't move together. Parlay EV assumes the app pays every leg's odds multiplied together; Kalshi combos and some exchanges price parlays differently, so check the payout in the app. A parlay loses if any leg loses.</p>
      <div class="chips books"><small>APP</small>${pick}</div>
      <div class="form inline"><label>Legs<select id="pb-legs">${[2, 3, 4, 5, 6].map(n => `<option ${n === PB.legs ? 'selected' : ''}>${n}</option>`).join('')}</select></label>
      <label>Max odds +<input id="pb-max" type="number" min="100" max="100000" step="100" value="${esc(PB.maxOdds)}"></label></div>`;
    const body = !parlays.length
      ? empty('No +EV parlay right now', legs.length < PB.legs ? `${venue(PB.venue).name} has ${legs.length} +EV leg${legs.length === 1 ? '' : 's'} in pre-game markets; a ${PB.legs}-leg parlay needs ${PB.legs} from different games.` : 'Every combo goes over your max odds. Raise the cap or use fewer legs.')
      : parlays.map((b, i) => `<article class="parlay"><div class="roi pos"><b>${pctTxt(b.ev)}</b><small>${esc(odds(b.d))}</small></div>
        <div class="pl-legs">${b.legs.map(l => `<div><b>${esc(l.q.outcome)}</b> <span class="muted">${esc(cap(l.g.market))} · ${esc(l.g.title)}</span> <b>${esc(odds(l.q.odds))}</b> <small class="pos">${pctTxt(l.ev)}</small> ${link(l.q.url, l.q.venue)}</div>`).join('')}</div>
        <div class="pl-sum"><small>${i === 0 ? 'BEST' : '#' + (i + 1)}</small><span>Hits ${(b.p * 100).toFixed(1)}% of the time</span><span>${money(stake)} pays ${money(stake * b.d)}</span><span>Worth about ${money(stake * b.ev)} on average</span></div></article>`).join('');
    el.querySelector('#parlay').innerHTML = form + body;
  },
};

// ---------- Line alerts (PickTheOdds) ----------
const LW = {list: null, quiet: ''};
async function loadWatches() {
  try { const r = await (await fetch('/api/watches', {cache: 'no-store'})).json(); LW.list = r.watches || []; LW.quiet = r.quiet_hours || ''; }
  catch { LW.list = []; }
  if (state.view === 'watch') renderList();
}
TOOLS.watch = {
  title: 'Line alerts', noTabs: true,
  count: () => LW.list ? LW.list.filter(w => !w.done).length || '' : '',
  mount: () => { loadWatches(); return '<div class="tool" id="watch"></div>'; },
  update(el) {
    const list = LW.list;
    const rowsHtml = !list ? '<p class="muted">Loading…</p>' : !list.length
      ? empty('No line alerts yet', 'Open any market, then use "Ping me at" under Price history to get a phone alert when a side reaches your price.')
      : `<table class="otable"><thead><tr><th>Market</th><th>Side</th><th>Ping at</th><th>App</th><th>Status</th><th></th></tr></thead><tbody>${list.slice().reverse().map(w => `
        <tr><td>${esc(w.title)}<br><small class="muted">${esc(w.market)}</small></td><td><b>${esc(w.outcome)}</b></td><td>${esc(odds(w.target))} or better</td>
        <td>${w.venue ? chip(w.venue) + ' ' + esc(venue(w.venue).name) : 'Any of my apps'}</td>
        <td>${w.done ? `<span class="pos">Pinged ${esc(ago(Date.now() / 1000 - (w.hit_at || 0)))}</span>` : 'Waiting'}</td>
        <td><button class="mini" data-rm-watch="${esc(w.id)}">Remove</button></td></tr>`).join('')}</tbody></table>`;
    el.querySelector('#watch').innerHTML = `<p class="note">Each alert pings your phone once, the first scan a side pays your price or better at a bet app (never FanDuel/DraftKings, which are reference only). Checked after every scan; no extra credits.
      ${LW.quiet ? `Quiet hours ${esc(LW.quiet)}: alerts wait until they end.` : 'Set quiet_hours = "23:00-08:00" under [notifications] to hold alerts overnight.'}</p>${rowsHtml}
      ${HIDE.ids.size ? `<h3 class="t-h">Hidden games <small>${HIDE.ids.size}</small></h3><p><button class="mini" data-unhide-all>Show every hidden game again</button></p>` : ''}`;
  },
};

// ---------- Price history chart + alert form, added to every market's detail panel ----------
const HIST = {};  // gid -> {at: report time, sides}
const COLORS = {kalshi: '#3ddc97', polymarket_us: '#5aa9ff', novig: '#c58cff', prophetx: '#f08a3c', fanduel: '#7fd6d6', draftkings: '#f2b84b', pinnacle: '#ff7a7a', fair: '#ffffff'};
const SPARE = ['#e0a3ff', '#9be15d', '#ffd36e', '#6ec6ff'];
function fetchHistory(gid) {
  const stamp = state.data?.report?.updated_at;
  if (!gid || HIST[gid]?.at === stamp || HIST[gid]?.loading) return;
  HIST[gid] = {...HIST[gid], loading: true};
  fetch('/api/lines?gid=' + encodeURIComponent(gid), {cache: 'no-store'}).then(r => r.json())
    .then(r => { HIST[gid] = {at: stamp, sides: r.sides || {}}; const box = document.getElementById('hist-' + gid); if (box) box.innerHTML = chartSVG(HIST[gid].sides, box.dataset.outcome); })
    .catch(() => { HIST[gid] = {at: stamp, sides: {}}; });
}
function chartSVG(sides, outcome) {
  const series = Object.entries(sides || {}).filter(([k, pts]) => k.endsWith('|' + outcome) && pts.length);
  if (!series.length || !series.some(([, p]) => p.length > 1)) return '<p class="muted small">No price moves recorded yet. Each scan adds a point (kept 7 days).</p>';
  const pts = series.flatMap(([, p]) => p), t0 = Math.min(...pts.map(p => p.at)), t1 = Math.max(...pts.map(p => p.at), t0 + 1);
  const imp = p => 100 / Number(p.odds), lo = Math.min(...pts.map(imp)) - 1, hi = Math.max(...pts.map(imp)) + 1;
  const W = 320, H = 120, x = t => 4 + (t - t0) / (t1 - t0) * (W - 8), y = v => 4 + (hi - v) / (hi - lo) * (H - 8);
  const lines = series.map(([k, p], i) => {
    const v = k.split('|')[0], col = COLORS[v] || SPARE[i % SPARE.length];
    const d = p.map((pt, j) => (j ? 'L' : 'M') + x(pt.at).toFixed(1) + ' ' + y(imp(pt)).toFixed(1)).join(' ') + ' H' + x(t1).toFixed(1);
    return {v, col, d, last: p[p.length - 1]};
  });
  return `<svg class="hchart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Price history for ${esc(outcome)}">${lines.map(l => `<path d="${l.d}" fill="none" stroke="${l.col}" stroke-width="${l.v === 'fair' ? 1.5 : 2}"${l.v === 'fair' ? ' stroke-dasharray="4 3"' : ''}/>`).join('')}</svg>
    <div class="hlegend">${lines.map(l => `<span><svg class="sw" viewBox="0 0 10 10" aria-hidden="true"><rect width="10" height="10" rx="2" fill="${l.col}"/></svg>${l.v === 'fair' ? 'Fair' : esc(venue(l.v).name)} ${esc(odds(l.last.odds))}</span>`).join('')}<span class="muted">higher line = more likely; ${esc(ago(Date.now() / 1000 - t0))} to now</span></div>`;
}
window.extraDetail = g => {
  if (!g?.gid) return '';
  const outs = g.outcomes || [];
  const o = HIST.pick?.gid === g.gid && outs.includes(HIST.pick.o) ? HIST.pick.o : outs[0];
  fetchHistory(g.gid);
  const bet = [...new Set((g.quotes || []).filter(q => q.role === 'bet').map(q => q.venue))];
  return `<h3>Price history</h3>
    <div class="chips">${outs.map(x => `<button class="chip ${x === o ? 'on' : ''}" data-hist="${esc(g.gid)}" data-o="${esc(x)}">${esc(short(x))}</button>`).join('')}</div>
    <div class="hist" id="hist-${esc(g.gid)}" data-outcome="${esc(o)}">${HIST[g.gid]?.sides ? chartSVG(HIST[g.gid].sides, o) : '<p class="muted small">Loading…</p>'}</div>
    <form class="watch-form" data-gid="${esc(g.gid)}" data-title="${esc(g.title)}" data-market="${esc(cap(g.market))}">
      <label>Ping me when<select name="outcome">${outs.map(x => `<option ${x === o ? 'selected' : ''}>${esc(x)}</option>`).join('')}</select></label>
      <label>hits<input name="target" placeholder="+120" required inputmode="decimal"></label>
      <label>at<select name="venue"><option value="">any of my apps</option>${bet.map(v => `<option value="${v}">${esc(venue(v).name)}</option>`).join('')}</select></label>
      <button class="mini" type="submit">Set alert</button></form>
    <p><button class="mini ghost" data-hide-game="${esc(g.event_id)}">Hide this game</button></p>`;
};

// ---------- more calculators (OddsJam / Upside free calculators) ----------
const fact = n => { let r = 1; for (let i = 2; i <= n; i++) r *= i; return r; };
const poisson = (lam, k) => Math.exp(-lam) * Math.pow(lam, k) / fact(k);
function combos(arr, k, start = 0, cur = [], out = []) {
  if (cur.length === k) { out.push(cur.slice()); return out; }
  for (let i = start; i < arr.length; i++) { cur.push(arr[i]); combos(arr, k, i + 1, cur, out); cur.pop(); }
  return out;
}
window.EXTRA_CALCS = () => `
  <section class="panel"><h3>Parlay</h3><div class="form">${field('x-par', 'Leg odds, comma separated', '+150, -110, +120')}${field('x-par-s', 'Stake $', '10')}${field('x-par-p', 'Fair win % per leg (optional)', '')}</div><div class="out" id="o-par"></div></section>
  <section class="panel"><h3>Hedge an open bet</h3><div class="form">${field('x-h-o', 'Your bet odds', '+250')}${field('x-h-s', 'Your stake $', '100')}${field('x-h-n', 'Hedge odds now', '-150')}</div><div class="out" id="o-hedge"></div></section>
  <section class="panel"><h3>Round robin</h3><div class="form">${field('x-rr', 'Leg odds, comma separated', '+120, +110, -105, +140')}${field('x-rr-k', 'Legs per parlay', '2')}${field('x-rr-s', 'Stake per parlay $', '10')}</div><div class="out" id="o-rr"></div></section>
  <section class="panel"><h3>Poisson (goals, shots, runs)</h3><div class="form">${field('x-po-l', 'Average per game', '2.7')}${field('x-po-n', 'Line (over/under)', '2.5')}</div><div class="out" id="o-po"></div></section>`;
window.updateExtraCalcs = (v, put) => {
  const list = id => String(v(id) || '').split(',').map(parseOdds);
  const legs = list('x-par'), s = Number(v('x-par-s')), fp = Number(v('x-par-p')) / 100;
  if (legs.length > 1 && legs.every(d => d) && s > 0) {
    const d = legs.reduce((a, x) => a * x, 1);
    const ev = fp > 0 && fp < 1 ? Math.pow(fp, legs.length) * d - 1 : null;
    put('o-par', `Parlay odds <b>${am(d)}</b> (${d.toFixed(2)}) · ${money(s)} pays <b>${money(s * d)}</b> · needs every leg · break-even ${(100 / d).toFixed(2)}%${ev != null ? ` · EV <b class="${ev > 0 ? 'pos' : 'neg'}">${pctTxt(ev)}</b>` : ''}`);
  } else put('o-par', 'Enter two or more leg prices and a stake.');
  const o = parseOdds(v('x-h-o')), hs = Number(v('x-h-s')), h = parseOdds(v('x-h-n'));
  if (o && h && hs > 0) {
    const eq = hs * o / h, lock = hs * o - hs - eq;  // equal result either way
    const free = hs / (h - 1);  // break even if your bet loses
    put('o-hedge', `Lock it in: hedge <b>${money(eq)}</b> → <b class="${lock >= 0 ? 'pos' : 'neg'}">${money(lock, true)}</b> whoever wins.<br>Just cover your stake: hedge <b>${money(free)}</b> → ${money(hs * o - hs - free, true)} if your bet wins, $0 if it loses.`);
  } else put('o-hedge', 'Enter your bet odds, stake and the hedge price.');
  const rr = list('x-rr'), k = Number(v('x-rr-k')), rs = Number(v('x-rr-s'));
  if (rr.length >= 2 && rr.every(d => d) && k >= 2 && k <= rr.length && rs > 0 && rr.length <= 10) {
    const cs = combos(rr, k), pays = cs.map(c => c.reduce((a, x) => a * x, 1) * rs);
    put('o-rr', `${cs.length} parlays of ${k} · total stake <b>${money(cs.length * rs)}</b> · all win pays <b>${money(pays.reduce((a, x) => a + x, 0))}</b> · smallest single parlay pays ${money(Math.min(...pays))}`);
  } else put('o-rr', 'Enter 2 to 10 leg prices and legs per parlay (2 up to the number of legs).');
  const lam = Number(v('x-po-l')), line = Number(v('x-po-n'));
  if (lam > 0 && lam < 50 && line >= 0 && line < 60) {
    let under = 0; for (let i = 0; i <= Math.floor(line); i++) under += poisson(lam, i);
    const exact = Number.isInteger(line) ? poisson(lam, line) : 0, over = 1 - under;
    const uNoPush = Number.isInteger(line) ? under - exact : under;
    put('o-po', `Over ${line} <b>${(over * 100).toFixed(1)}%</b> (fair ${am(1 / over)}) · Under <b>${(uNoPush * 100).toFixed(1)}%</b> (fair ${am(1 / uNoPush)})${exact ? ` · push ${(exact * 100).toFixed(1)}%` : ''}`);
  } else put('o-po', 'Enter an average above 0 and a line.');
};

// ---------- events ----------
document.addEventListener('click', e => {
  const t = e.target;
  const bo = t.closest('[data-bo]');
  if (bo) { BO.venue = bo.dataset.bo; saveBO(); return renderList(); }
  if (t.closest('[data-bo-plus]')) { BO.plusOnly = !BO.plusOnly; saveBO(); return renderList(); }
  const pb = t.closest('[data-pb]');
  if (pb) { PB.venue = pb.dataset.pb; savePB(); return renderList(); }
  const hb = t.closest('[data-hist]');
  if (hb) { e.stopPropagation(); HIST.pick = {gid: hb.dataset.hist, o: hb.dataset.o}; return renderList(); }
  const hide = t.closest('[data-hide-game]');
  if (hide) { e.stopPropagation(); HIDE.ids.add(hide.dataset.hideGame); saveHidden(); state.sel = null; toast('Hidden. Unhide it under Line alerts.', 'good'); return renderList(); }
  if (t.closest('[data-unhide-all]')) { HIDE.ids.clear(); saveHidden(); return renderList(); }
  const rm = t.closest('[data-rm-watch]');
  if (rm) post(`/api/watches/${rm.dataset.rmWatch}/remove`, {}).then(loadWatches).catch(err => toast(err.message, 'warn'));
}, true);
document.addEventListener('change', e => {
  if (e.target.id === 'pb-legs') { PB.legs = Number(e.target.value); savePB(); renderList(); }
  if (e.target.id === 'pb-max') { PB.maxOdds = Math.max(100, Number(e.target.value) || 2000); savePB(); renderList(); }
});
document.addEventListener('submit', async e => {
  const f = e.target.closest?.('.watch-form');
  if (!f) return;
  e.preventDefault();
  const data = Object.fromEntries(new FormData(f).entries());
  try {
    await post('/api/watches', {...data, venue: data.venue || null, gid: f.dataset.gid, title: f.dataset.title, market: f.dataset.market});
    toast('Alert set. You get one ping when it hits.', 'good');
    f.reset(); loadWatches();
  } catch (err) { toast(err.message, 'warn'); }
});
// After board.js has run (it defines `state`); a fast reply could beat it otherwise.
document.addEventListener('DOMContentLoaded', loadWatches);

// ---------- +EV sort and filters (Upside +EV Sniper) ----------
const EVF = {sort: 'ev', sport: 'all', kind: 'all', minBooks: 1};
try { Object.assign(EVF, JSON.parse(localStorage.getItem('aw-evf') || '{}')); } catch {}
const saveEVF = () => { try { localStorage.setItem('aw-evf', JSON.stringify(EVF)); } catch {} };
const isPropRow = g => /^player_/.test(g.market_key || '');
window.evFilter = list => {
  const out = list.filter(g => (EVF.sport === 'all' || g.sport === EVF.sport)
    && (EVF.kind === 'all' || (EVF.kind === 'props') === isPropRow(g))
    && Number(g.ev[0].books) >= EVF.minBooks);
  const key = {ev: g => -Number(g.ev[0].ev), start: g => g.commence_at, books: g => -Number(g.ev[0].books) * 10 - Number(g.ev[0].ev)}[EVF.sort] || (g => -Number(g.ev[0].ev));
  return out.sort((a, b) => key(a) - key(b));
};
window.evControls = list => {
  if (!list.length) return '';
  const c = (k, v, label) => `<button class="chip ${String(EVF[k]) === String(v) ? 'on' : ''}" data-evf="${k}" data-v="${esc(v)}">${esc(label)}</button>`;
  const sports = [...new Set(list.map(g => g.sport))];
  const maxBooks = Math.max(1, ...list.map(g => Number(g.ev[0].books) || 1));
  return `<div class="chips evbar"><small>SORT</small>${c('sort', 'ev', 'Biggest EV')}${c('sort', 'start', 'Starting soonest')}${c('sort', 'books', 'Most ref books')}
    <span class="sep"></span>${c('sport', 'all', 'All sports')}${sports.map(s => c('sport', s, sportName(s))).join('')}
    <span class="sep"></span>${c('kind', 'all', 'Everything')}${c('kind', 'lines', 'Game lines')}${c('kind', 'props', 'Props')}
    ${maxBooks > 1 ? `<span class="sep"></span><small>MIN REF BOOKS</small>${[1, 2, 3].filter(n => n <= maxBooks).map(n => c('minBooks', n, n + '+')).join('')}` : ''}</div>`;
};
document.addEventListener('click', e => {
  const f = e.target.closest?.('[data-evf]');
  if (!f) return;
  e.stopPropagation();
  const k = f.dataset.evf;
  EVF[k] = k === 'minBooks' ? Number(f.dataset.v) : f.dataset.v;
  saveEVF(); renderList();
}, true);
