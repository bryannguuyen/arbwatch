'use strict';
// Arb board: reads /api/odds (the last Odds API scan) and renders it. Read only; places no bets.
const $ = (s, r = document) => r.querySelector(s);
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const VENUES = {
  kalshi: {name: 'Kalshi', short: 'K', cls: 'v-kalshi', domains: ['kalshi.com']},
  polymarket_us: {name: 'Polymarket US', short: 'P', cls: 'v-poly', domains: ['polymarket.us']},
  novig: {name: 'Novig', short: 'N', cls: 'v-novig', domains: ['novig.com', 'novig.us']},
  gemini: {name: 'Gemini', short: 'GM', cls: 'v-gemini', domains: ['gemini.com']},
  prophetx: {name: 'ProphetX', short: 'PX', cls: 'v-px', domains: ['prophetx.co']},
  fanduel: {name: 'FanDuel', short: 'FD', cls: 'v-ref', domains: []},
  draftkings: {name: 'DraftKings', short: 'DK', cls: 'v-ref', domains: []},
  pinnacle: {name: 'Pinnacle', short: 'PIN', cls: 'v-ref', domains: []},
  betmgm: {name: 'BetMGM', short: 'MGM', cls: 'v-ref', domains: []},
  betrivers: {name: 'BetRivers', short: 'BR', cls: 'v-ref', domains: []},
  espnbet: {name: 'theScore Bet', short: 'TS', cls: 'v-ref', domains: []},
  williamhill_us: {name: 'Caesars', short: 'CZR', cls: 'v-ref', domains: []},
  fanatics: {name: 'Fanatics', short: 'FN', cls: 'v-ref', domains: []},
  lowvig: {name: 'LowVig', short: 'LV', cls: 'v-ref', domains: []},
  betonlineag: {name: 'BetOnline', short: 'BOL', cls: 'v-ref', domains: []},
  circasports: {name: 'Circa', short: 'CIR', cls: 'v-ref', domains: []},
  prizepicks: {name: 'PrizePicks', short: 'PP', cls: 'v-dfs', domains: []},
  underdog: {name: 'Underdog', short: 'UD', cls: 'v-dfs', domains: []},
  pick6: {name: 'DK Pick6', short: 'P6', cls: 'v-dfs', domains: []},
  parlayplay: {name: 'ParlayPlay', short: 'PL', cls: 'v-dfs', domains: []},
  dabble_us_dfs: {name: 'Dabble', short: 'DB', cls: 'v-dfs', domains: []},
  betr: {name: 'Betr Picks', short: 'BT', cls: 'v-dfs', domains: []},
};
const SPORTS = {basketball_nba: 'NBA', basketball_ncaab: 'NCAAB', basketball_wnba: 'WNBA', icehockey_nhl: 'NHL',
  americanfootball_nfl: 'NFL', americanfootball_ncaaf: 'NCAAF', baseball_mlb: 'MLB', mma_mixed_martial_arts: 'MMA'};
const sportName = k => SPORTS[k] || (k.startsWith('soccer_') ? 'Soccer' : k.split('_').pop().toUpperCase());
const venue = k => VENUES[k] || {name: k, short: k.slice(0, 2).toUpperCase(), cls: 'v-ref', domains: []};
const state = {data: null, view: 'arbs', when: 'pre', q: '', sel: null, fmt: 'us', stake: null, round: 0, seen: {}, loading: false, error: null, bets: null, prefill: null, pendingLegs: []};

try {
  state.fmt = localStorage.getItem('aw-fmt') || 'us'; state.stake = Number(localStorage.getItem('aw-stake')) || null;
  state.round = Number(localStorage.getItem('aw-round')) || 0; state.seen = JSON.parse(localStorage.getItem('aw-seen') || '{}') || {};
} catch {}

// ---------- number helpers (display only; the scanner does the real math in Decimal) ----------
const money = (v, signed) => {
  if (v == null || !isFinite(v)) return '—';
  const whole = Number.isInteger(Math.round(Math.abs(v) * 100) / 100), d = Math.abs(v) < 100 || !whole ? 2 : 0;
  const s = Math.abs(v).toLocaleString('en-US', {style: 'currency', currency: 'USD', minimumFractionDigits: d, maximumFractionDigits: d});
  return (signed && v > 0 ? '+' : v < 0 ? '−' : '') + s;
};
const pct = (v, signed = true) => v == null || !isFinite(v) ? '—' : (signed && v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v * 100).toFixed(2) + '%';
function odds(d) {
  d = Number(d);
  if (!(d > 1)) return '—';
  if (state.fmt === 'dec') return d.toFixed(2);
  if (state.fmt === 'cents') return Math.round(100 / d) + '¢';
  return d >= 2 ? '+' + Math.round((d - 1) * 100) : '−' + Math.round(100 / (d - 1));
}
const when = t => new Date(t * 1000).toLocaleString([], {weekday: 'short', month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit'});
const ago = s => s == null ? 'unknown' : s < 0 ? 'just now' : s < 90 ? Math.round(s) + 's ago' : s < 5400 ? Math.round(s / 60) + 'm ago' : s < 172800 ? Math.round(s / 3600) + 'h ago' : Math.round(s / 86400) + 'd ago';
const until = s => s <= 60 ? 'any moment' : s < 5400 ? 'in ' + Math.round(s / 60) + 'm' : 'in ' + Math.floor(s / 3600) + 'h ' + Math.round((s % 3600) / 60) + 'm';

function safeURL(url, v) {
  try {
    const u = new URL(url), host = u.hostname.toLowerCase();
    if (u.protocol !== 'https:' || u.username || u.password) return '';
    return venue(v).domains.some(d => host === d || host.endsWith('.' + d)) ? u.href : '';
  } catch { return ''; }
}
const chip = v => `<span class="vchip ${venue(v).cls}" title="${esc(venue(v).name)}">${esc(venue(v).short)}</span>`;

// ---------- model ----------
function stakeTotal() {
  const s = state.data?.settings;
  return state.stake || Number(s?.max_cost) || 100;
}
// Split a total stake so every outcome pays the same, using fee-adjusted odds.
function split(row) {
  const outs = row.outcomes || Object.keys(row.best || {});
  if (!outs.length || outs.some(o => !row.best?.[o])) return null;
  const eff = outs.map(o => Number(row.best[o].after_fees));
  if (eff.some(e => !(e > 1))) return null;
  const implied = eff.reduce((a, e) => a + 1 / e, 0), wanted = stakeTotal();
  const info = outs.map((o, i) => {
    const b = row.best[o], q = (row.quotes || []).find(x => x.venue === b.venue && x.outcome === o);
    return {o, b, e: eff[i], limit: q?.bet_limit != null ? Number(q.bet_limit) : null};
  });
  // A venue's listed bet limit caps the whole split, so every side still pays the same.
  let total = wanted, cappedBy = null;
  for (const x of info) {
    if (x.limit == null) continue;
    const most = x.limit * x.e * implied;
    if (most < total) { total = most; cappedBy = x.b.venue; }
  }
  const legs = info.map(x => ({outcome: x.o, venue: x.b.venue, odds: x.b.odds, e: x.e, stake: total / (x.e * implied), url: x.b.url, limit: x.limit}));
  if (state.round > 0) return roundSplit(legs, state.round, {implied, wanted, cappedBy});
  const payout = total / implied;
  return {implied, roi: 1 / implied - 1, profit: payout - total, payout, total, wanted, cappedBy, legs};
}
// Round every leg to a whole multiple of step (e.g. $5) so bets look normal. Never rounds
// above a venue's limit. Profit becomes the worst case of the now-unequal payouts.
function roundSplit(legs, step, extra) {
  const r = legs.map(l => {
    let st = Math.round(l.stake / step) * step;
    if (l.limit != null && st > l.limit) st = Math.floor(l.limit / step) * step;
    return {...l, stake: st};
  });
  if (r.some(l => !(l.stake > 0))) return {...extra, roi: -1, profit: 0, payout: 0, total: 0, legs: r, rounded: step, tooSmall: true};
  const total = r.reduce((a, l) => a + l.stake, 0), payout = Math.min(...r.map(l => l.stake * l.e));
  return {...extra, roi: payout / total - 1, profit: payout - total, payout, total, legs: r, rounded: step};
}
// When this market first showed an arb on this device (PickTheOdds-style "time found").
const seenKey = g => [g.event_id, g.market, g.line || ''].join('|');
function markSeen(list, now) {
  let changed = false;
  for (const g of list) { const k = seenKey(g); if (!state.seen[k]) { state.seen[k] = now; changed = true; } }
  for (const [k, t] of Object.entries(state.seen)) if (now - t > 2 * 86400) { delete state.seen[k]; changed = true; }
  if (changed) try { localStorage.setItem('aw-seen', JSON.stringify(state.seen)); } catch {}
}
function rows() {
  const r = state.data?.report?.groups || [], now = state.data?.now || Date.now() / 1000, q = state.q.trim().toLowerCase();
  return r.map((g, i) => ({...g, id: g.event_id + '|' + g.market + '|' + i, live: g.commence_at <= now, calc: split(g)}))
    .filter(g => !(window.isHidden && isHidden(g)))
    .filter(g => !q || (g.title + ' ' + sportName(g.sport) + ' ' + g.market).toLowerCase().includes(q));
}
function bucket(all) {
  const timed = all.filter(g => state.when === 'live' ? g.live : !g.live);
  return {
    arbs: timed.filter(g => g.arb).sort((a, b) => (b.calc?.roi ?? 0) - (a.calc?.roi ?? 0)),
    ev: timed.filter(g => g.ev?.length).sort((a, b) => Number(b.ev[0].ev) - Number(a.ev[0].ev)),
    mom: timed.filter(g => g.momentum?.length).sort((a, b) => Number(b.momentum[0].move) - Number(a.momentum[0].move)),
    near: timed.filter(g => !g.arb && g.calc && g.calc.legs.length > 1 && new Set(g.calc.legs.map(l => l.venue)).size > 1).sort((a, b) => b.calc.roi - a.calc.roi),
    all: timed.slice().sort((a, b) => a.commence_at - b.commence_at),
  };
}

// ---------- rendering ----------
function card(g, kind) {
  const c = g.calc, roiCls = !c ? 'muted' : c.roi > 0 ? 'pos' : c.roi > -0.02 ? 'warm' : 'muted';
  const legs = c ? c.legs.map(l => {
    const href = safeURL(l.url, l.venue);
    return `<div class="leg"><span class="out" title="${esc(l.outcome)}">${esc(short(l.outcome))}</span><span class="amt">${money(l.stake)}</span>${chip(l.venue)}<span class="odds">${esc(odds(l.odds))}</span>${href ? `<a class="go" href="${esc(href)}" target="_blank" rel="noopener noreferrer">Open ↗</a>` : '<span class="go off">No link</span>'}</div>`;
  }).join('') : `<div class="leg none">${esc(missing(g))}</div>`;
  return `<article class="card ${state.sel === g.id ? 'sel' : ''} ${kind}" data-id="${esc(g.id)}" tabindex="0" aria-label="${esc(g.title)} ${esc(g.market)}">
   <div class="roi ${roiCls}"><b>${c ? pct(c.roi) : '—'}</b><small>${c ? (c.profit >= 0 ? '~' + money(c.profit) : money(c.profit, true)) : 'no full set'}</small>${kind === 'arb' && state.seen[seenKey(g)] ? `<small class="found" title="First seen as an arb on this device">found ${esc(ago((state.data?.now || Date.now() / 1000) - state.seen[seenKey(g)]))}</small>` : ''}</div>
   <div class="ev"><small>${esc(when(g.commence_at))}${g.live ? ' <i class="live">LIVE</i>' : ''}</small><span>${esc(g.title)}</span><small class="mk">${esc(sportName(g.sport))} · <b>${esc(cap(g.market))}</b></small>${g.blockers?.length && kind !== 'arb' ? `<em>${esc(g.blockers.map(blocker).join(' · '))}</em>` : ''}</div>
   <div class="legs">${legs}${c && kind === 'arb' ? `<button class="log-btn" data-log-arb="${esc(g.id)}">Log these bets</button>` : ''}${c?.rounded ? `<div class="cap-note">${c.tooSmall ? `Stake too small to round to $${c.rounded}` : `Rounded to $${c.rounded} · worst case shown`}</div>` : ''}${c?.cappedBy ? `<div class="cap-note">Capped at ${money(c.total)} total by ${esc(venue(c.cappedBy).name)}'s ${money(c.legs.find(l => l.venue === c.cappedBy)?.limit)} limit</div>` : ''}</div></article>`;
}
// +EV: one bet priced better than the no-vig fair price. Not an arb: it can lose.
// Your stake, capped by the venue's bet limit when there is one.
const refNames = r => (r?.length ? r : ['fanduel', 'draftkings']).map(v => venue(v).name).join('/');
const evStake = b => Math.min(stakeTotal(), b.limit != null ? Number(b.limit) : Infinity);
function momCard(g) {
  const top = g.momentum[0], stake = evStake(top);
  const legs = g.momentum.slice(0, 3).map(m => {
    const href = safeURL(m.url, m.venue);
    return `<div class="leg"><span class="out" title="${esc(m.outcome)}">${esc(short(m.outcome))}</span><span class="amt">${(Number(m.move) * 100).toFixed(1)} pts</span>${chip(m.venue)}<span class="odds">${esc(odds(m.odds))} <small class="muted">fair now ${esc(odds(m.fair_odds))}</small></span>${href ? `<a class="go" href="${esc(href)}" target="_blank" rel="noopener noreferrer">Open ↗</a>` : '<span class="go off">No link</span>'}</div>`;
  }).join('');
  return `<article class="card ${state.sel === g.id ? 'sel' : ''} ev-card" data-id="${esc(g.id)}" tabindex="0" aria-label="${esc(g.title)} ${esc(g.market)}">
   <div class="roi pos"><b>${pct(Number(top.ev))}</b><small>+${(Number(top.move) * 100).toFixed(1)} pt move</small></div>
   <div class="ev"><small>${esc(when(g.commence_at))}${g.live ? ' <i class="live">LIVE</i>' : ''}</small><span>${esc(g.title)}</span><small class="mk">${esc(sportName(g.sport))} · <b>${esc(cap(g.market))}</b> · ${esc(venue(top.venue).name)} hasn’t moved (${esc(top.minutes_since_last_scan)} min)</small></div>
   <div class="legs">${legs}<button class="log-btn" data-log-mom="${esc(g.id)}">Log this bet</button></div></article>`;
}
function evCard(g) {
  const top = g.ev[0], stake = evStake(top);
  const legs = g.ev.slice(0, 3).map(b => {
    const href = safeURL(b.url, b.venue);
    return `<div class="leg"><span class="out" title="${esc(b.outcome)}">${esc(short(b.outcome))}</span><span class="amt">${pct(Number(b.ev))}</span>${chip(b.venue)}<span class="odds">${esc(odds(b.odds))} <small class="muted">fair ${esc(odds(b.fair_odds))}</small></span>${href ? `<a class="go" href="${esc(href)}" target="_blank" rel="noopener noreferrer">Open ↗</a>` : '<span class="go off">No link</span>'}</div>`;
  }).join('');
  return `<article class="card ${state.sel === g.id ? 'sel' : ''} ev-card" data-id="${esc(g.id)}" tabindex="0" aria-label="${esc(g.title)} ${esc(g.market)}">
   <div class="roi pos"><b>${pct(Number(top.ev))}</b><small>~${money(stake * Number(top.ev))} avg on ${money(stake)}</small></div>
   <div class="ev"><small>${esc(when(g.commence_at))}${g.live ? ' <i class="live">LIVE</i>' : ''}</small><span>${esc(g.title)}</span><small class="mk">${esc(sportName(g.sport))} · <b>${esc(cap(g.market))}</b> · fair from ${esc(top.books)} ref book${top.books === 1 ? '' : 's'}</small></div>
   <div class="legs">${legs}<button class="log-btn" data-log-ev="${esc(g.id)}">Log this bet</button></div></article>`;
}
const cap = s => s.charAt(0).toUpperCase() + s.slice(1);
// "Vegas Golden Knights" -> "Golden Knights"; totals, spreads and Draw stay as they are.
const TWO_WORD = ['Golden Knights', 'Maple Leafs', 'Red Wings', 'Blue Jackets', 'Trail Blazers', 'Red Sox', 'White Sox', 'Blue Jays'];
function short(name) {
  if (/^(Over|Under|Draw)\b/.test(name)) return name;
  const spread = name.match(/^(.+) ([+-]?\d+(?:\.\d+)?)$/);
  if (spread) return short(spread[1]) + ' ' + spread[2];
  const two = TWO_WORD.find(t => name.endsWith(' ' + t));
  return two || name.split(' ').pop();
}
const BLOCKERS = {in_play: 'game started', incomplete_outcomes: 'one side missing', three_way_draw_missing: 'draw price missing',
  below_min_profit_or_roi: 'below your min profit', unsupported_market_shape: 'not a complete set of outcomes', integer_line_push_risk: 'whole-number line (push risk)', oddsapi_alerts_disabled: 'alerts off'};
const blocker = b => BLOCKERS[b] || b.replaceAll('_', ' ');
function missing(g) {
  const outs = g.outcomes || [], have = Object.keys(g.best || {});
  const gone = outs.filter(o => !have.includes(o));
  return gone.length ? 'No fresh CA venue price for ' + gone.join(', ') : 'Only one venue priced this market';
}

function renderList() {
  const el = $('#list'), d = state.data;
  if (state.error && !d) { el.innerHTML = empty('Can’t reach arbwatch', state.error); return; }
  if (!d) return;
  const all = rows(), b = bucket(all);
  const list = state.view === 'ev' && window.evFilter ? evFilter(b.ev) : b[state.view] || [];
  const pre = state.view === 'ev' && window.evControls ? evControls(b.ev) : '';
  markSeen(all.filter(g => g.arb), d.now || Date.now() / 1000);
  $('#n-pre').textContent = all.filter(g => !g.live).length; $('#n-live').textContent = all.filter(g => g.live).length;
  $('#n-arbs').textContent = b.arbs.length; $('#n-ev').textContent = b.ev.length; $('#n-mom').textContent = b.mom.length; $('#n-near').textContent = b.near.length; $('#n-all').textContent = b.all.length;
  const tool = window.TOOLS?.[state.view];
  document.body.dataset.view = state.view;
  for (const [k, t] of Object.entries(window.TOOLS || {})) { const n = $('#n-' + k); if (n) n.textContent = t.count(all) ?? ''; }
  $('#title').textContent = tool ? tool.title : {arbs: 'Arbitrage', ev: '+EV bets', mom: 'Steam chaser', near: 'Low hold', all: 'All markets', bets: 'Bets & bankroll', status: 'Credits & scans'}[state.view];
  document.body.classList.toggle('status-view', ['status', 'bets'].includes(state.view) || !!tool?.noTabs);
  if (tool) {
    if (el.dataset.mounted !== state.view) { el.innerHTML = tool.mount(); el.dataset.mounted = state.view; }
    tool.update(el, all, b);
    return;
  }
  el.dataset.mounted = '';
  if (state.view === 'status') { el.innerHTML = statusView(); renderDetail(null); return; }
  if (state.view === 'bets') { el.innerHTML = betsView(); el.querySelectorAll('[data-w]').forEach(i => { i.style.width = i.dataset.w + '%'; }); renderDetail(null); return; }
  if (!d.report?.groups) { el.innerHTML = empty('No scan yet', 'Start arbwatch with “python -m arbwatch run”. The board fills in after the first Odds API scan.'); renderDetail(null); return; }
  if (!list.length) {
    const best = b.near[0];
    el.innerHTML = pre + (state.view === 'arbs'
      ? empty('No arbs in the last scan', (best ? `Closest was ${best.title} (${best.market}) at ${pct(best.calc.roi)}. ` : '') + 'Arbs are rare and short-lived. Low hold shows what came close.', best ? 'near' : null)
      : state.view === 'mom'
      ? empty('No momentum plays yet', d.report?.previous_scan_at ? `Nothing where FanDuel/DraftKings moved ${(Number(d.report?.momentum_min ?? 0.03) * 100).toFixed(0)}+ points since your last scan while one of your apps kept its old price.` : 'Momentum compares two scans. Press Scan now, wait a few minutes, then press it again (within 30 minutes).')
      : state.view === 'ev'
      ? empty('No +EV bets in the last scan', `None of your apps beat the FanDuel/DraftKings fair price by ${pct(Number(d.report?.ev_min ?? 0.02), false)} or more after fees. Markets need a reference price from FanDuel or DraftKings to count.`)
      : empty('Nothing here', state.q ? 'No markets match your search.' : state.when === 'live' ? 'No in-play games in the last scan.' : 'No markets in this list for the last scan.'));
  } else {
    el.innerHTML = pre + list.slice(0, 150).map(g => state.view === 'ev' ? evCard(g) : state.view === 'mom' ? momCard(g) : card(g, g.arb ? 'arb' : 'near')).join('');
  }
  if (!list.some(g => g.id === state.sel)) state.sel = list[0]?.id || null;
  renderDetail(list.find(g => g.id === state.sel) || null);
  el.querySelectorAll('.card').forEach(c => c.classList.toggle('sel', c.dataset.id === state.sel));
}
function empty(title, text, jump) {
  return `<div class="empty"><h2>${esc(title)}</h2><p>${esc(text)}</p>${jump ? `<button class="btn" data-jump="${esc(jump)}">See low hold</button>` : ''}</div>`;
}

// "$0.00 on $0.00" helps nobody: say which app has no size at this price.
function roiNote(c) {
  if (!c) return '';
  if (!(c.total > 0)) return c.cappedBy ? `${venue(c.cappedBy).name} has no size at this price` : 'No size available';
  return (c.profit >= 0 ? '~' + money(c.profit) : money(c.profit, true)) + ' on ' + money(c.total);
}
function renderDetail(g) {
  const el = $('#detail');
  document.body.classList.toggle('has-detail', !!g);
  if (!g) { el.innerHTML = ''; return; }
  const c = g.calc, outs = g.outcomes || Object.keys(g.best || {});
  const venues = [...new Set((g.quotes || []).map(q => q.venue))].sort((a, b) => {
    const ra = (g.quotes.find(q => q.venue === a).role === 'bet') ? 0 : 1, rb = (g.quotes.find(q => q.venue === b).role === 'bet') ? 0 : 1;
    return ra - rb || venue(a).name.localeCompare(venue(b).name);
  });
  const price = (v, o) => (g.quotes || []).find(q => q.venue === v && q.outcome === o);
  const table = `<table class="grid"><thead><tr><th></th>${outs.map(o => `<th>${esc(o)}</th>`).join('')}</tr></thead><tbody>
   <tr class="best"><th>Best (CA)</th>${outs.map(o => `<td>${g.best?.[o] ? esc(odds(g.best[o].odds)) + chip(g.best[o].venue) : '—'}</td>`).join('')}</tr>
   ${g.fair_probability ? `<tr class="fair"><th title="No-vig consensus from reference books">Fair</th>${outs.map(o => `<td>${g.fair_probability[o] ? esc(odds(1 / Number(g.fair_probability[o]))) + `<small>${Math.round(Number(g.fair_probability[o]) * 100)}%</small>` : '—'}</td>`).join('')}</tr>` : ''}
   ${venues.map(v => {
     const role = g.quotes.find(q => q.venue === v).role;
     return `<tr class="${role}"><th>${chip(v)}<span>${esc(venue(v).name)}</span>${role === 'signal' ? '<i class="ref">ref</i>' : ''}</th>${outs.map(o => {
       const q = price(v, o), href = q && safeURL(q.url, v), isBest = g.best?.[o]?.venue === v;
       return `<td class="${isBest ? 'hi' : ''}">${q ? (href ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${esc(odds(q.odds))}</a>` : esc(odds(q.odds))) + `<small>${q.live_at ? 'live ' + esc(ago((state.data?.now || Date.now() / 1000) - q.live_at)) : esc(ago(q.age_seconds))}${q.bet_limit ? ' · lim ' + money(Number(q.bet_limit)) : ''}</small>` : '—'}</td>`;
     }).join('')}</tr>`;
   }).join('')}</tbody></table>`;
  const payouts = c ? `<div class="outs">${c.legs.map(l => {
    const pays = l.stake * Number(g.best[l.outcome].after_fees), net = pays - c.total;
    return `<div class="out-col"><small>If ${esc(l.outcome)} wins</small><b class="${net >= 0 ? 'pos' : 'neg'}">${money(net, true)}</b><span>${esc(venue(l.venue).name)} pays ${money(pays)}</span></div>`;
  }).join('')}</div>` : '<p class="muted">Not every side has a fresh price from a California venue, so there is no stake split.</p>';
  const evView = state.view === 'ev' && g.ev?.length > 0, evHead = evView ? g.ev[0] : null;
  const evSection = g.ev?.length ? `<h3>+EV prices</h3><p class="note">Better than the no-vig fair price from ${esc(refNames(g.ev[0].reference))} (${esc(state.data?.settings?.devig || 'multiplicative')} devig), after fees. Wins money on average; any single bet can lose.</p><div class="legs d">${g.ev.map(b => { const href = safeURL(b.url, b.venue); return `<div class="leg"><span class="out" title="${esc(b.outcome)}">${esc(short(b.outcome))}</span><span class="amt">${pct(Number(b.ev))}</span>${chip(b.venue)}<span class="odds">${esc(odds(b.odds))} <small class="muted">fair ${esc(odds(b.fair_odds))}${b.age_seconds != null ? ' · ' + esc(ago(b.age_seconds).replace(' ago', ' old')) : ''}</small></span>${href ? `<a class="go" href="${esc(href)}" target="_blank" rel="noopener noreferrer">Open ↗</a>` : '<span class="go off">No link</span>'}</div>`; }).join('')}</div>` : '';
  el.innerHTML = `<button class="close" data-close aria-label="Close details">×</button>
   <div class="d-head">${evHead ? `<div class="roi big pos"><b>${pct(Number(evHead.ev))}</b><small>~${money(evStake(evHead) * Number(evHead.ev))} avg on ${money(evStake(evHead))}</small></div>` : `<div class="roi big ${c && c.roi > 0 ? 'pos' : 'warm'}"><b>${c ? pct(c.roi) : '—'}</b><small>${roiNote(c)}</small></div>`}
   <div class="d-ev"><small>${esc(when(g.commence_at))}</small><span>${esc(g.title)}</span><small>${esc(sportName(g.sport))} · ${esc(cap(g.market))}</small></div></div>
   ${evView ? evSection + (c ? '<h3>If you bet both sides</h3>' : '') : ''}
   ${c ? `<div class="legs d">${c.legs.map(l => { const href = safeURL(l.url, l.venue); return `<div class="leg"><span class="out" title="${esc(l.outcome)}">${esc(short(l.outcome))}</span><span class="amt">${money(l.stake)}</span>${chip(l.venue)}<span class="odds">${esc(odds(l.odds))}</span>${href ? `<a class="go" href="${esc(href)}" target="_blank" rel="noopener noreferrer">Open ↗</a>` : '<span class="go off">No link</span>'}</div>`; }).join('')}</div>` : ''}
   ${g.momentum?.length ? `<h3>Momentum</h3><p class="note">FanDuel/DraftKings moved toward this side since your last scan, but these prices stayed the same. Bet before they catch up; any single bet can lose.</p><div class="legs d">${g.momentum.map(m => { const href = safeURL(m.url, m.venue); return `<div class="leg"><span class="out" title="${esc(m.outcome)}">${esc(short(m.outcome))}</span><span class="amt" title="Fair chance: was ${(Number(m.fair_before) * 100).toFixed(1)}%, now ${(Number(m.fair_now) * 100).toFixed(1)}%">+${(Number(m.move) * 100).toFixed(1)} pts</span>${chip(m.venue)}<span class="odds">${esc(odds(m.odds))} · ${pct(Number(m.ev))}</span>${href ? `<a class="go" href="${esc(href)}" target="_blank" rel="noopener noreferrer">Open ↗</a>` : '<span class="go off">No link</span>'}</div>`; }).join('')}</div>` : ''}
   ${evView ? '' : evSection}
   <h3>Outcomes</h3>${payouts}
   <h3>Odds by venue</h3>${table}
   ${window.extraDetail ? extraDetail(g) : ''}
   <p class="note">Profit is after estimated venue fees and assumes both sides fill at these prices. Prices move fast, so check both sites before you bet. FanDuel and DraftKings are reference only (not legal to bet in California).</p>`;
}

function everyText(min) {
  if (min == null) return '— min';
  return min < 1 ? Math.round(min * 60) + ' s' : min + ' min';
}

function statusView() {
  const d = state.data, r = d.report || {}, s = d.settings || {}, b = d.budget || {}, now = d.now;
  const left = b.remaining, dayCap = s.max_credits_per_day, today = b.day === new Date(now * 1000).toISOString().slice(0, 10) ? b.credits_today || 0 : 0;
  const next = r.next_call_at ? r.next_call_at - now : null;
  const errs = Object.entries(r.errors || {}), blocks = Object.entries(r.alert_blockers || {}).sort((a, b) => b[1] - a[1]);
  const tile = (label, value, note) => `<div class="tile"><small>${esc(label)}</small><b>${value}</b><span>${esc(note)}</span></div>`;
  return `<div class="status">
   <div class="tiles">
    ${tile('Credits left', left == null ? '—' : esc(left.toLocaleString()), left == null ? 'Shows after the first scan' : `Stops at ${s.min_credits_left ?? '—'} to keep a reserve`)}
    ${tile('Used today', esc(today) + (dayCap ? ` <small>/ ${esc(Number(dayCap).toLocaleString())}</small>` : ''), `${r.last_scan_credits != null ? 'Last scan used ' + r.last_scan_credits + ' credits' : (s.credits_per_scan ?? '—') + ' credits per scan before props'} (UTC day)`)}
    ${tile('Last scan', r.updated_at ? esc(ago(now - r.updated_at)) : 'never', r.updated_at ? when(r.updated_at) : 'Run arbwatch to start')}
    ${s.auto_scan === false ? tile('Next scan', 'On demand', 'Only when you press Scan now') : tile('Next scan', next == null ? '—' : esc(until(next)), `Every ${everyText(s.minutes_between_scans)} while arbwatch runs`)}
   </div>
   <section class="panel"><h3>Last scan</h3><dl>
    <dt>Tracker</dt><dd>${esc(d.tracker?.state || 'not running')}${d.tracker?.heartbeat_age_seconds != null ? ' · heartbeat ' + esc(ago(d.tracker.heartbeat_age_seconds)) : ''}</dd>
    <dt>Sports</dt><dd>${esc((s.sports || r.sports || []).map(sportName).join(', ') || '—')}${r.sports_without_games?.length ? ` <span class="muted">(no games: ${esc(r.sports_without_games.map(sportName).join(', '))})</span>` : ''}</dd>
    <dt>Games / markets</dt><dd>${esc(r.events ?? 0)} games · ${esc(r.markets_received ?? 0)} markets · ${esc(r.arbs_found ?? 0)} arb${r.arbs_found === 1 ? '' : 's'} · ${esc(r.ev_found ?? 0)} +EV · ${esc(r.momentum_found ?? 0)} momentum</dd>
    <dt>+EV fair price from</dt><dd>${esc(refNames(r.ev_reference))}</dd>
    <dt>Devig method</dt><dd>${esc(s.devig || 'multiplicative')}</dd>
    <dt>Fair-odds weights</dt><dd>${Object.keys(r.fair_weights || {}).length ? Object.entries(r.fair_weights).map(([v, w]) => esc(venue(v).name) + ' ×' + esc(w)).join(', ') + ' (others ×1)' : 'Equal (set [oddsapi.fair_weights] to tilt toward sharper books)'}</dd>
    <dt>Bet venues</dt><dd>${(s.bet_venues || []).map(v => chip(v) + ' ' + esc(venue(v).name)).join(' &nbsp;')}</dd>
    <dt>Reference</dt><dd>${(s.signal_venues || []).map(v => esc(venue(v).name)).join(', ') || 'none'}</dd>
    <dt>Phone alerts</dt><dd>${s.alerts ? 'On' : 'Off (set alerts = true under [oddsapi])'}</dd>
    <dt>API key</dt><dd>${s.key_configured ? 'Set (hidden)' : 'Missing'}</dd>
   </dl></section>
   ${errs.length ? `<section class="panel warn"><h3>Problems in the last scan</h3><ul>${errs.map(([k, v]) => `<li><b>${esc(sportName(k))}</b>: ${esc(v)}</li>`).join('')}</ul></section>` : ''}
   ${blocks.length ? `<section class="panel"><h3>Why markets were skipped</h3><ul>${blocks.map(([k, v]) => `<li>${esc(cap(blocker(k)))} <b>${esc(v)}</b></li>`).join('')}</ul></section>` : ''}
  </div>`;
}

function renderChrome() {
  const d = state.data, bar = $('#scanbar'), side = $('#side-credits');
  if (!d) { bar.textContent = state.error || 'Connecting…'; return; }
  const r = d.report || {}, b = d.budget || {}, now = d.now, age = r.updated_at ? now - r.updated_at : null;
  const next = r.next_call_at ? r.next_call_at - now : null, stale = age != null && age > 6 * 3600;
  const dot = state.error ? 'bad' : r.state === 'ok' ? 'good' : r.state === 'degraded' ? 'warn' : 'idle';
  bar.className = 'scanbar ' + (stale ? 'stale' : '');
  bar.innerHTML = (r.practice ? '<span class="practice">PRACTICE: fake prices, nothing real</span>' : '') + `<span class="dot ${dot}"></span><span>${r.updated_at ? 'Scanned ' + esc(ago(age)) : 'No scan yet'}</span>${next != null ? `<span>Next ${esc(until(next))}</span>` : ''}<span>${esc(r.markets_received ?? 0)} markets</span>${b.remaining != null && !r.practice ? `<span>${esc(b.remaining)} credits left</span>` : ''}${state.error ? `<span class="err">${esc(state.error)}</span>` : ''}${stale ? '<span class="err">Prices are hours old. Arbs shown may be gone.</span>' : ''}`;
  const left = b.remaining, total = left != null && b.used != null ? left + b.used : null, frac = total ? left / total : 0;
  side.innerHTML = r.practice ? "<small>Practice mode</small><b>Unlimited</b><span>No credits used</span>" : left == null ? '' : `<small>Odds API credits</small><b>${esc(left)}</b><svg viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true"><rect width="100" height="6" rx="3" class="track"/><rect width="${Math.round(frac * 100)}" height="6" rx="3" class="fill"/></svg><span>${total ? esc(b.used) + ' used of ' + esc(total) : ''}</span>`;
}

function render() { renderChrome(); renderList(); }

async function load() {
  if (state.loading) return;
  state.loading = true; $('#refresh').classList.add('spin');
  try {
    const res = await fetch('/api/odds', {cache: 'no-store'});
    if (!res.ok) throw new Error('Dashboard error ' + res.status);
    state.data = await res.json(); state.error = null;
    if (!state.stake) $('#stake').placeholder = String(Number(state.data.settings?.max_cost) || 100);
  } catch (e) {
    state.error = 'Lost connection to arbwatch. Is the dashboard still running?';
  } finally {
    state.loading = false; $('#refresh').classList.remove('spin'); render();
  }
}

// ---------- Scan now: one live Odds API scan from your Mac (spends credits, alerts your phone, never bets) ----------
function toast(text, kind = '') {
  const t = $('#toast'); t.className = 'toast ' + kind; t.textContent = text;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => t.classList.add('hidden'), 9000);
}
async function scanNow() {
  const s = state.data?.settings || {}, left = state.data?.budget?.remaining;
  if (s.source && !['oddsapi', 'all'].includes(s.source)) return toast('Scan now only works with source = "oddsapi" or "all".', 'warn');
  const cost = s.credits_per_scan ?? 3;
  const last = state.data?.report?.last_scan_credits;
  const props = s.props_on ? `\nPlayer props add about 1 credit per game plus 1 per prop type found, for up to ${s.props_games} game${s.props_games === 1 ? '' : 's'} (often 10 to 30 more).` : '';
  if (!confirm(`Run a live scan now?\n\nGame lines: ${cost} credit${cost === 1 ? '' : 's'}.${props}${last != null ? `\nYour last scan used ${last} credits.` : ''}${left != null ? `\n${left} credits left.` : ''}\nSports with no upcoming games are skipped for free.`)) return;
  const btn = $('#scan'); btn.disabled = true; btn.textContent = 'Scanning…';
  try {
    const session = await fetch('/api/session', {cache: 'no-store'});
    const csrf = (await session.json()).csrf;
    const res = await fetch('/api/scan', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Arbwatch-CSRF': csrf}, body: '{}'});
    const r = await res.json();
    if (!res.ok || !r.ok) toast('Scan skipped: ' + (r.reason || r.error || 'unknown problem'), 'warn');
    else {
      const errs = Object.keys(r.errors || {});
      toast(`Scan done: ${r.arbs_found} arb${r.arbs_found === 1 ? '' : 's'} in ${r.markets} markets` + (r.alerts_sent ? ` · ${r.alerts_sent} sent to your phone` : '') + (r.credits_left != null ? ` · ${r.credits_left} credits left` : '') + (errs.length ? ` · problems with ${errs.map(sportName).join(', ')}` : ''), r.arbs_found ? 'good' : '');
    }
  } catch { toast('Could not reach arbwatch. Is the dashboard still running?', 'warn'); }
  finally { btn.disabled = false; btn.textContent = 'Scan now'; load(); }
}

// ---------- bets & bankroll (self-reported; nothing is sent to any venue) ----------
const BET_VENUES = ['kalshi', 'polymarket_us', 'novig', 'prophetx', 'other'];
const KIND_NAMES = {arb: 'Arb', ev: '+EV', momentum: 'Momentum', other: 'Other'};
const nowLocal = () => { const d = new Date(); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 16); };
const toIso = v => new Date(v).toISOString();
async function post(url, body) {
  const session = await fetch('/api/session', {cache: 'no-store'});
  const csrf = (await session.json()).csrf;
  const res = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Arbwatch-CSRF': csrf}, body: JSON.stringify(body)});
  const r = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(r.error || 'Save failed');
  return r;
}
async function loadBets() {
  try { const res = await fetch('/api/bets', {cache: 'no-store'}); state.bets = await res.json(); }
  catch { state.bets = null; }
  if (state.view === 'bets') renderList();
}
function goal() { try { return Number(localStorage.getItem('aw-goal')) || 5000; } catch { return 5000; } }
function betsView() {
  const b = state.bets, s = b?.summary;
  if (!b) return empty('Loading your bets…', 'Reading the local bet log.');
  const bank = Number(s.bankroll), g = goal(), frac = Math.max(0, Math.min(1, bank / g));
  const tile = (label, value, note, cls = '') => `<div class="tile"><small>${esc(label)}</small><b class="${cls}">${value}</b><span>${esc(note)}</span></div>`;
  const pnl = Number(s.realized_profit);
  const venues = Object.entries(s.venues || {});
  const kinds = Object.entries(s.by_kind || {});
  const pre = state.prefill || {};
  const opts = (list, sel, names = {}) => list.map(v => `<option value="${esc(v)}" ${v === sel ? 'selected' : ''}>${esc(names[v] || venue(v).name || v)}</option>`).join('');
  const betForm = `<form class="form" id="bet-form">
    <label class="wide">Game<input name="event" required maxlength="200" value="${esc(pre.event || '')}"></label>
    <label>Market<input name="market" maxlength="200" value="${esc(pre.market || '')}"></label>
    <label>Pick<input name="pick" required maxlength="200" value="${esc(pre.pick || '')}"></label>
    <label>App<select name="venue">${opts(BET_VENUES, pre.venue || 'kalshi')}</select></label>
    <label>Type<select name="kind">${opts(Object.keys(KIND_NAMES), pre.kind || 'arb', KIND_NAMES)}</select></label>
    <label>Decimal odds<input name="odds" required inputmode="decimal" placeholder="1.91" value="${esc(pre.odds || '')}"></label>
    <label>Stake $<input name="stake" required inputmode="decimal" value="${esc(pre.stake || '')}"></label>
    <label>Fee $<input name="fee" inputmode="decimal" value="0"></label>
    <label>Placed<input name="placed_at" type="datetime-local" value="${nowLocal()}"></label>
    <label class="wide">Group (links the legs of one arb)<input name="group" maxlength="60" value="${esc(pre.group || '')}"></label>
    ${pre.more ? `<p class="note wide">${esc(pre.more)}</p>` : ''}
    <button class="btn" type="submit">Save bet</button></form>`;
  const txForm = `<form class="form" id="tx-form">
    <label>App<select name="venue">${opts(BET_VENUES, 'kalshi')}</select></label>
    <label>Type<select name="kind"><option value="deposit">Deposit</option><option value="withdrawal">Withdrawal</option><option value="adjustment">Adjustment (+/−)</option></select></label>
    <label>Amount $<input name="amount" required inputmode="decimal"></label>
    <label>When<input name="at" type="datetime-local" value="${nowLocal()}"></label>
    <label class="wide">Note<input name="note" maxlength="300"></label>
    <button class="btn" type="submit">Save</button></form>`;
  const rows = b.bets.map(x => { const p = x.payload; return `<tr><td>${esc(new Date(p.placed_at).toLocaleDateString())}</td><td>${esc(p.event)}<br><small class="muted">${esc(p.market)} · ${esc(p.pick)}${p.group ? ' · ' + esc(p.group) : ''}</small></td><td>${chip(p.venue)}</td><td>${esc(KIND_NAMES[p.kind])}</td><td class="num">${esc(odds(p.odds))}</td><td class="num">${money(Number(p.stake))}</td><td>${p.status === 'open' ? ['won', 'lost', 'void'].map(st => `<button class="mini" data-settle="${st}" data-id="${x.id}">${cap(st)}</button>`).join('') : esc(cap(p.status.replace('_', ' ')))}</td><td class="num ${x.clv == null ? 'muted' : Number(x.clv) >= 0 ? 'pos' : 'neg'}" title="${p.close_odds ? 'Closing price ' + esc(odds(p.close_odds)) + (p.close_source === 'fair' ? ' (FanDuel/DraftKings no-vig fair)' : ' (best price)') : 'Log bets from a card to track the closing line'}">${x.clv == null ? '—' : (Number(x.clv) >= 0 ? '+' : '') + (Number(x.clv) * 100).toFixed(1) + '%'}</td><td class="num ${Number(x.profit) >= 0 ? 'pos' : 'neg'}">${x.profit == null ? '—' : money(Number(x.profit), true)}</td></tr>`; }).join('');
  return `<div class="status">
   <div class="tiles">
    ${tile('Bankroll', money(bank), 'Cash in apps + money in open bets')}
    ${tile('Realized profit', money(pnl, true), s.roi == null ? 'No settled bets yet' : `ROI ${pct(Number(s.roi))} on settled bets`, pnl >= 0 ? 'pos' : 'neg')}
    ${tile('In open bets', money(Number(s.open_stake)), 'Not settled yet')}
    ${tile('Closing line value', s.clv?.average == null ? '—' : (Number(s.clv.average) >= 0 ? '+' : '') + (Number(s.clv.average) * 100).toFixed(1) + '%', s.clv?.bets ? `Beat the close on ${s.clv.beat_close} of ${s.clv.bets} bets. Expected ${money(Number(s.clv.expected_profit), true)}, actual ${money(Number(s.clv.actual_profit), true)} (the gap is luck)` : 'Shows once a logged bet sees a scan before its game', Number(s.clv?.average) >= 0 ? 'pos' : 'neg')}
    <div class="tile"><small>Goal</small><b>${Math.round(frac * 100)}%</b><div class="goal"><i data-w="${(frac * 100).toFixed(1)}"></i></div><span>${money(bank)} of <button class="mini" id="set-goal">${money(g)}</button></span></div>
   </div>
   <div class="bets-grid">
    <section class="panel"><h3>Log a bet</h3>${betForm}</section>
    <section class="panel"><h3>Deposits &amp; withdrawals</h3>${txForm}
     ${s.real_cash ? `<p class="muted">Real cash per app (read by <code>keys</code> ${esc(new Date(s.real_cash.checked_at * 1000).toLocaleString())}): ${Object.entries(s.real_cash.cash).map(([v, a]) => `${esc(venue(v).name)} ${money(Number(a))}`).join(', ')}. Move-money tips use these.</p>` : ''}
     ${s.rebalance?.length ? `<p class="note">To even out your apps: ${s.rebalance.map(m => `move ${money(Number(m.amount))} from ${esc(venue(m.from).name)} to ${esc(venue(m.to).name)}`).join('; ')}.</p>` : ''}
     ${venues.length ? `<table class="bets"><thead><tr><th>App</th><th class="num">Deposited</th><th class="num">Balance</th></tr></thead><tbody>${venues.map(([v, x]) => `<tr><td>${chip(v)} ${esc(venue(v).name)}</td><td class="num">${money(Number(x.deposits) - Number(x.withdrawals))}</td><td class="num">${money(Number(x.balance))}</td></tr>`).join('')}</tbody></table>` : '<p class="muted">Add your deposits so balances per app add up.</p>'}
     ${b.transactions.length ? `<details><summary class="muted">History (${b.transactions.length})</summary><table class="bets">${b.transactions.map(t => `<tr><td>${esc(new Date(t.payload.at).toLocaleDateString())}</td><td>${esc(venue(t.payload.venue).name)}</td><td>${esc(t.payload.kind)}</td><td class="num">${money(Number(t.payload.amount))}</td><td><button class="mini" data-rm-tx="${t.id}">Remove</button></td></tr>`).join('')}</table></details>` : ''}
    </section>
   </div>
   ${kinds.length ? `<section class="panel"><h3>Results by type</h3><table class="bets"><thead><tr><th>Type</th><th class="num">Bets</th><th class="num">Settled</th><th class="num">Won</th><th class="num">Profit</th></tr></thead><tbody>${kinds.map(([k, x]) => `<tr><td>${esc(KIND_NAMES[k])}</td><td class="num">${x.bets}</td><td class="num">${x.settled}</td><td class="num">${x.won}</td><td class="num ${Number(x.profit) >= 0 ? 'pos' : 'neg'}">${money(Number(x.profit), true)}</td></tr>`).join('')}</tbody></table></section>` : ''}
   <section class="panel"><h3>Your bets</h3>${rows ? `<table class="bets"><thead><tr><th>Date</th><th>Bet</th><th>App</th><th>Type</th><th class="num">Odds</th><th class="num">Stake</th><th>Result</th><th class="num" title="Closing line value: your odds vs the last price before the game started">CLV</th><th class="num">Profit</th></tr></thead><tbody>${rows}</tbody></table>` : '<p class="muted">No bets yet. Use “Log these bets” on an arb, or the form above.</p>'}</section>
   <p class="note">${esc(s.note)} Stored only on this Mac.</p>
  </div>`;
}
function prefill(id, mode) {
  const g = rows().find(r => r.id === id);
  if (!g) return;
  const group = 'arb-' + Date.now().toString(36);
  const ref = o => ({market_ref: g.event_id + '|' + g.market, outcome: o, commence_at: g.commence_at});  // for closing-line value
  if (mode === 'arb' && g.calc) {
    const [first, ...rest] = g.calc.legs;
    state.prefill = {event: g.title, market: g.market, pick: first.outcome, venue: BET_VENUES.includes(first.venue) ? first.venue : 'other', kind: 'arb', odds: Number(first.odds).toFixed(3), stake: first.stake.toFixed(2), group, ...ref(first.outcome),
      more: 'Other legs: ' + rest.map(l => `${l.outcome} at ${venue(l.venue).name}, odds ${Number(l.odds).toFixed(3)}, stake ${money(l.stake)}`).join('; ') + '. Save this leg, then the form refills with the next one.'};
    state.pendingLegs = rest.map(l => ({event: g.title, market: g.market, pick: l.outcome, venue: BET_VENUES.includes(l.venue) ? l.venue : 'other', kind: 'arb', odds: Number(l.odds).toFixed(3), stake: l.stake.toFixed(2), group, ...ref(l.outcome)}));
  } else if ((mode === 'momentum' ? g.momentum : g.ev)?.length) {
    const b = (mode === 'momentum' ? g.momentum : g.ev)[0];
    state.prefill = {event: g.title, market: g.market, pick: b.outcome, venue: BET_VENUES.includes(b.venue) ? b.venue : 'other', kind: mode, odds: Number(b.odds).toFixed(3), stake: evStake(b).toFixed(2), ...ref(b.outcome)};
    state.pendingLegs = [];
  }
  $('.nav[data-view="bets"]').click();
}
async function settleBet(id, status) {
  const bet = state.bets?.bets.find(b => b.id === id);
  if (!bet) return;
  try { await post(`/api/bets/${id}`, {...bet.payload, status}); toast('Saved', 'good'); }
  catch (e) { toast(e.message, 'warn'); }
  loadBets();
}
document.addEventListener('submit', async e => {
  const f = e.target;
  if (!['bet-form', 'tx-form'].includes(f.id)) return;
  e.preventDefault();
  const data = Object.fromEntries(new FormData(f).entries());
  try {
    if (f.id === 'bet-form') {
      const pre = state.prefill || {}, link = pre.market_ref ? {market_ref: pre.market_ref, outcome: pre.outcome, commence_at: pre.commence_at} : {};
      await post('/api/bets', {...data, ...link, placed_at: toIso(data.placed_at), status: 'open'});
      state.prefill = state.pendingLegs?.length ? {...state.pendingLegs.shift(), more: state.pendingLegs.length ? 'One more leg after this one.' : ''} : null;
    } else {
      await post('/api/bankroll', {...data, at: toIso(data.at)});
    }
    toast('Saved', 'good');
  } catch (err) { toast(err.message, 'warn'); }
  loadBets();
});
document.addEventListener('click', e => {
  if (!e.target.closest('#set-goal')) return;
  const v = Number(prompt('Bankroll goal in dollars', String(goal())));
  if (v > 0) { try { localStorage.setItem('aw-goal', String(v)); } catch {} renderList(); }
});

// ---------- events ----------
function setView(v) {
  if (!['arbs', 'ev', 'mom', 'near', 'all', 'bets', 'status', ...Object.keys(window.TOOLS || {})].includes(v)) v = 'arbs';
  state.view = v;
  if (v === 'bets') loadBets();
  document.querySelectorAll('.nav').forEach(n => n.classList.toggle('on', n.dataset.view === v));
  document.body.classList.remove('menu-open');
}
setView(location.hash.slice(1));
document.addEventListener('click', e => {
  const t = e.target;
  if (t.closest('a')) return;
  const nav = t.closest('.nav');
  if (nav) { setView(nav.dataset.view); history.replaceState(null, '', '#' + nav.dataset.view); return renderList(); }
  const tab = t.closest('.tab');
  if (tab) { state.when = tab.dataset.when; document.querySelectorAll('.tab').forEach(n => { n.classList.toggle('on', n === tab); n.setAttribute('aria-selected', n === tab); }); return renderList(); }
  const jump = t.closest('[data-jump]');
  if (jump) return $(`.nav[data-view="${jump.dataset.jump}"]`).click();
  if (t.closest('[data-close]')) { state.sel = null; document.body.classList.remove('has-detail'); $('#detail').innerHTML = ''; document.querySelectorAll('.card.sel').forEach(c => c.classList.remove('sel')); return; }
  if (t.closest('#menu')) return document.body.classList.toggle('menu-open');
  if (t.closest('#refresh')) return load();
  if (t.closest('#scan')) return scanNow();
  const logArb = t.closest('[data-log-arb]'), logEv = t.closest('[data-log-ev]'), logMom = t.closest('[data-log-mom]');
  if (logArb) return prefill(logArb.dataset.logArb, 'arb');
  if (logEv) return prefill(logEv.dataset.logEv, 'ev');
  if (logMom) return prefill(logMom.dataset.logMom, 'momentum');
  const settle = t.closest('[data-settle]');
  if (settle) return settleBet(Number(settle.dataset.id), settle.dataset.settle);
  const rm = t.closest('[data-rm-tx]');
  if (rm) return post(`/api/bankroll/${rm.dataset.rmTx}/remove`, {}).then(loadBets);
  const c = t.closest('.card');
  if (c) { state.sel = c.dataset.id; renderList(); if (matchMedia('(max-width: 1100px)').matches) $('#detail').scrollIntoView({behavior: 'smooth'}); }
});
document.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.classList?.contains('card')) e.target.click(); });
$('#q').addEventListener('input', e => { state.q = e.target.value; renderList(); });
$('#stake').addEventListener('input', e => {
  const v = Number(e.target.value); state.stake = v >= 1 && v <= 100000 ? v : null;
  try { state.stake ? localStorage.setItem('aw-stake', state.stake) : localStorage.removeItem('aw-stake'); } catch {}
  renderList();
});
$('#fmt').addEventListener('change', e => { state.fmt = e.target.value; try { localStorage.setItem('aw-fmt', state.fmt); } catch {} renderList(); });
$('#fmt').value = state.fmt;
if (state.stake) $('#stake').value = state.stake;
$('#round').value = String(state.round);
$('#round').addEventListener('change', e => {
  state.round = Number(e.target.value) || 0;
  try { localStorage.setItem('aw-round', state.round); } catch {}
  renderList();
});
load();
setInterval(load, 20000);
