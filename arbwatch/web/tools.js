'use strict';
// Extra board tools (OddsJam-style): +EV panel, middles, promo converter, calculators.
// Loaded before board.js; uses its helpers at call time. Read only; places no bets.
window.TOOLS = {};
const T = {sport: 'all', side: 'both', longshots: false, player: null, stat: 'all', open: {}, books: null};
try { T.books = JSON.parse(localStorage.getItem('aw-books') || 'null'); } catch {}
const BET = ['kalshi', 'polymarket_us', 'novig', 'prophetx', 'gemini'];
const myBooks = () => new Set(Array.isArray(T.books) && T.books.length ? T.books : BET);
const STATS = {points: 'Points', rebounds: 'Rebounds', assists: 'Assists', threes: 'Threes', blocks: 'Blocks', steals: 'Steals',
  points_rebounds: 'P+R', points_assists: 'P+A', rebounds_assists: 'R+A', points_rebounds_assists: 'PRA', turnovers: 'Turnovers',
  double_double: 'Double-double', triple_double: 'Triple-double', first_basket: 'First basket', blocks_steals: 'Blocks+steals',
  pass_yds: 'Pass yards', pass_tds: 'Pass TDs', rush_yds: 'Rush yards', reception_yds: 'Rec yards', receptions: 'Receptions',
  anytime_td: 'Anytime TD', goals: 'Goals', shots_on_goal: 'Shots on goal', goal_scorer_anytime: 'Anytime goal'};
const isProp = g => /^player_/.test(g.market_key || '');
const statOf = g => (g.market_key || '').replace(/^player_/, '').replace(/_alternate$/, '');
const statName = k => STATS[k] || (k.charAt(0).toUpperCase() + k.slice(1).replace(/_/g, ' '));
const pointOf = g => { const m = /\s(-?\d+(?:\.\d+)?)$/.exec(g.line || ''); return m ? Number(m[1]) : null; };
const playerOf = g => pointOf(g) == null ? (g.line || '') : g.line.replace(/\s-?\d+(?:\.\d+)?$/, '');
function sideOf(outcome) {
  const w = String(outcome).split(' ');
  for (const s of ['Over', 'Under', 'Yes', 'No']) if (w.includes(s)) return s.toLowerCase();
  return '';
}
const eff = q => Number(q.after_fees || q.odds);
const fairOf = (g, o) => { const p = Number(g.fair_probability?.[o]); return p > 0 ? p : null; };
const evOf = (g, q) => { const p = fairOf(g, q.outcome); return p ? p * eff(q) - 1 : null; };
const evCls = v => v == null ? 'muted' : v > 0 ? 'pos' : 'neg';
const pctTxt = v => v == null ? '—' : (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v * 100).toFixed(1) + '%';
const link = (url, v) => { const h = safeURL(url, v); return h ? `<a class="go" href="${esc(h)}" target="_blank" rel="noopener noreferrer">Open ↗</a>` : ''; };
function bestFor(g, outcome, venues) {
  let best = null;
  for (const q of g.quotes || []) {
    if (q.outcome !== outcome || q.role !== 'bet' || !venues.has(q.venue)) continue;
    if (!best || eff(q) > eff(best)) best = q;
  }
  return best;
}

// ---------- +EV panel (player props) ----------
function panelEntries(all) {
  const books = myBooks();
  const out = [];
  for (const g of all) {
    if (!isProp(g) || (T.sport !== 'all' && g.sport !== T.sport)) continue;
    for (const b of g.ev || []) {
      if (!books.has(b.venue)) continue;
      const side = sideOf(b.outcome);
      if (T.side !== 'both' && side !== T.side) continue;
      if (T.longshots && Number(b.odds) < 3) continue;
      const rest = (g.quotes || []).filter(q => q.outcome === b.outcome && q.venue !== b.venue)
        .sort((x, y) => Number(y.odds) - Number(x.odds))[0];
      out.push({g, b, side, rest, player: playerOf(g), stat: statOf(g), point: pointOf(g)});
    }
  }
  return out.sort((x, y) => Number(y.b.ev) - Number(x.b.ev));
}
function chips() {
  const sports = [...new Set(rows().filter(isProp).map(g => g.sport))];
  const c = (k, v, label, on) => `<button class="chip ${on ? 'on' : ''}" data-t="${k}" data-v="${esc(v)}">${esc(label)}</button>`;
  const books = myBooks();
  return `<div class="chips">${c('sport', 'all', 'All', T.sport === 'all')}${sports.map(s => c('sport', s, sportName(s), T.sport === s)).join('')}
   <span class="sep"></span>${c('side', 'both', 'Overs + unders', T.side === 'both')}${c('side', 'over', 'Overs', T.side === 'over')}${c('side', 'under', 'Unders', T.side === 'under')}
   <span class="sep"></span>${c('long', '1', 'Long shots (over +200)', T.longshots)}</div>
   <div class="chips books"><small>MY BOOKS</small>${BET.map(v => `<button class="chip book ${books.has(v) ? 'on' : ''}" data-t="book" data-v="${v}">${chip(v)} ${esc(venue(v).name)}</button>`).join('')}</div>`;
}
TOOLS.panel = {
  title: '+EV panel', noTabs: false,
  count: all => panelEntries(all).length,
  mount: () => '<div class="tool" id="panel"></div>',
  update(el, all) {
    const list = panelEntries(all);
    const props = all.filter(isProp);
    const ref = (state.data?.report?.ev_reference || ['fanduel', 'draftkings']).map(v => venue(v).name).join('/');
    let body;
    if (!props.length) {
      body = empty('No player props in the last scan', 'Set extra_markets = "all" under [oddsapi] in config.toml, then press Scan now. Props come one game at a time (max_events_per_scan).');
    } else if (!list.length) {
      body = empty('No +EV props right now', 'None of your books beats the fair price on a prop in the last scan with these filters. Tap a player below to see every line anyway.')
        + `<div class="players">${[...new Set(props.map(playerOf))].slice(0, 60).map(p => `<button class="chip" data-t="player" data-v="${esc(p)}">${esc(p)}</button>`).join('')}</div>`;
    } else {
      body = `<h2 class="t-h">Best +EV on the board <small>${list.length} +EV price${list.length === 1 ? '' : 's'}</small></h2>` + list.slice(0, 120).map(e => {
        const sel = T.player === e.player ? ' sel' : '';
        return `<article class="pcard${sel}" data-t="player" data-v="${esc(e.player)}" tabindex="0">
          <div><b>${esc(e.player)}</b><span class="side-${e.side}">${esc(e.side ? e.side.charAt(0).toUpperCase() + e.side.slice(1) : '')}${e.point != null ? ' ' + esc(e.point) : ''}</span> ${esc(statName(e.stat))}
          <div class="pline">${chip(e.b.venue)} <b>${esc(odds(e.b.odds))}</b> ${esc(venue(e.b.venue).name)}${e.rest ? ` · the rest ${esc(odds(e.rest.odds))}` : ''}</div>
          <small class="muted">${esc(e.g.title)} · ${esc(when(e.g.commence_at))} · fair ${esc((Number(e.b.fair_probability) * 100).toFixed(1))}%, price needs ${esc((100 / Number(e.b.after_fees)).toFixed(1))}%</small></div>
          <div class="pev"><b class="pos">${pctTxt(Number(e.b.ev))}</b><small>vs fair price</small></div></article>`;
      }).join('');
    }
    el.querySelector('#panel').innerHTML = `<p class="note">+EV means your app pays more than the fair price (${esc(ref)} with their cut taken out), after fees. +3% means a $100 bet is worth $3 more than fair on average. Any single bet can lose.</p>${chips()}${body}`;
    if (!T.player && list.length) T.player = list[0].player;
    renderPlayer(all);
  },
};
function renderPlayer(all) {
  const el = $('#detail');
  const groups = all.filter(g => isProp(g) && playerOf(g) === T.player);
  document.body.classList.toggle('has-detail', !!groups.length);
  if (!groups.length) { el.innerHTML = ''; return; }
  const books = myBooks(), g0 = groups[0];
  const stats = [...new Set(groups.map(statOf))];
  if (T.stat !== 'all' && !stats.includes(T.stat)) T.stat = 'all';
  const best = panelEntries(all).find(e => e.player === T.player);
  const sections = stats.filter(s => T.stat === 'all' || s === T.stat).map(stat => {
    const lines = groups.filter(g => statOf(g) === stat).sort((a, b) => (pointOf(a) ?? 0) - (pointOf(b) ?? 0));
    const main = lines.find(g => !/_alternate$/.test(g.market_key));
    const rowsHtml = lines.map(g => {
      const outs = g.outcomes || [];
      const over = outs.find(o => ['over', 'yes'].includes(sideOf(o))) || outs[0];
      const under = outs.find(o => ['under', 'no'].includes(sideOf(o))) || outs[1];
      const cell = o => {
        const q = o && bestFor(g, o, books);
        if (!q) return '<td class="muted">—</td>';
        const v = evOf(g, q);
        return `<td><b>${esc(odds(q.odds))}</b> ${chip(q.venue)} <small class="${evCls(v)}">${pctTxt(v)}</small> ${link(q.url, q.venue)}</td>`;
      };
      const key = g.market_key + '|' + g.line, open = !!T.open[key];
      const fo = over && fairOf(g, over);
      const bookCards = !open ? '' : `<tr class="books-row"><td colspan="5"><div class="bookgrid">${[...new Set((g.quotes || []).map(q => q.venue))].map(v => {
        const qs = (g.quotes || []).filter(q => q.venue === v);
        const line = o => { const q = qs.find(x => x.outcome === o); if (!q) return ''; const e = evOf(g, q); return `<div><span>${esc(cap(sideOf(o) || o))}</span><b class="${e > 0 ? 'pos' : ''}">${esc(odds(q.odds))}</b></div>`; };
        return `<div class="book">${chip(v)} ${esc(venue(v).name)}${qs[0].role === 'signal' ? ' <i class="ref">ref</i>' : ''}${line(over)}${line(under)}</div>`;
      }).join('')}</div></td></tr>`;
      return `<tr><td><b>${esc(pointOf(g) ?? '')}</b>${g === main ? ' <i class="mainline">MAIN</i>' : ''}</td><td>${fo ? (fo * 100).toFixed(0) + '%' : '—'}</td>${cell(over)}${cell(under)}<td><button class="mini" data-t="open" data-v="${esc(key)}">${open ? 'Hide' : 'Books'}</button></td></tr>${bookCards}`;
    }).join('');
    return `<section class="pstat"><h3>${esc(statName(stat))} <small>${main ? 'main line ' + esc(pointOf(main) ?? '') + ' · ' : ''}${lines.length} line${lines.length === 1 ? '' : 's'}</small></h3>
      <table class="ptable"><thead><tr><th>Line</th><th>Fair over</th><th>Best over</th><th>Best under</th><th></th></tr></thead><tbody>${rowsHtml}</tbody></table></section>`;
  }).join('');
  el.innerHTML = `<div class="d-head"><div><h2 class="pname">${esc(T.player)}</h2><small>${esc(g0.title)} · ${esc(when(g0.commence_at))}</small></div><button class="x" data-close aria-label="Close">×</button></div>
   ${best ? `<div class="bestprice"><small>HIS BEST PRICE</small><p><b class="side-${best.side}">${esc(cap(best.side))} ${esc(best.point ?? '')}</b> ${esc(statName(best.stat))} · ${chip(best.b.venue)} <b>${esc(odds(best.b.odds))}</b> ${esc(venue(best.b.venue).name)}${best.rest ? ', the rest ' + esc(odds(best.rest.odds)) : ''}</p><b class="pos big">${pctTxt(Number(best.b.ev))}</b> ${link(best.b.url, best.b.venue)}</div>` : '<p class="note">No +EV price for him right now.</p>'}
   <div class="chips">${['all', ...stats].map(s => `<button class="chip ${T.stat === s ? 'on' : ''}" data-t="stat" data-v="${esc(s)}">${s === 'all' ? 'Every market' : esc(statName(s))}</button>`).join('')}</div>${sections}`;
}

// ---------- Middles ----------
function middles() {
  const now = state.data?.now || Date.now() / 1000, q = state.q.trim().toLowerCase();
  return (state.data?.report?.middles || []).filter(m => (state.when === 'live') === (m.commence_at <= now))
    .filter(m => !q || (m.title + ' ' + m.label + ' ' + sportName(m.sport)).toLowerCase().includes(q));
}
TOOLS.mid = {
  title: 'Middles',
  count: () => middles().length,
  mount: () => '<div class="tool" id="mid"></div>',
  update(el) {
    const list = middles();
    document.body.classList.remove('has-detail'); $('#detail').innerHTML = '';
    const scale = m => stakeTotal() / Number(m.cost);
    el.querySelector('#mid').innerHTML = `<p class="note">Bet the Over (or the favorite's spread) at the lower line and the Under at the higher line. Usually one bet wins and one loses, so you pay a little (the miss). If the result lands between the lines, <b>both win</b>. Lines up to ${esc(pctTxt(Number(state.data?.report?.middle_max_loss ?? 0.05)).replace('+', ''))} cost on a miss are shown.</p>` + (!list.length
      ? empty('No middles in the last scan', 'Middles need two of your apps on different lines of the same total, spread or player prop. Alternate lines and props (extra_markets = "all") make them much more common.')
      : list.slice(0, 100).map(m => {
        const k = scale(m), hit = Number(m.hit) * k, miss = Number(m.miss) * k;
        return `<article class="card mid-card"><div class="roi pos"><b>${esc(m.gap)} pts</b><small>hit ${money(hit, true)}<br>miss ${money(miss, true)}</small></div>
          <div class="ev"><small>${esc(when(m.commence_at))}</small><span>${esc(m.title)}</span><small class="mk">${esc(sportName(m.sport))} · <b>${esc(cap(m.label))}</b> · both win if ${esc(m.window)}${m.push_possible ? ' (whole number can push)' : ''}${m.guaranteed ? ' · <b class="pos">no-loss</b>' : ''}</small></div>
          <div class="legs">${m.legs.map(l => `<div class="leg"><span class="out" title="${esc(l.outcome)}">${esc(short(l.outcome))}</span><span class="amt">${money(Number(l.stake) * k)}</span>${chip(l.venue)}<span class="odds">${esc(odds(l.odds))}</span>${link(l.url, l.venue) || '<span class="go off">No link</span>'}</div>`).join('')}</div></article>`;
      }).join(''));
  },
};

// ---------- Promo converter ----------
const P = {venue: 'novig', amount: 50};
TOOLS.promo = {
  title: 'Promo converter',
  count: () => null,
  mount: () => `<div class="tool"><p class="note">Turn a bonus bet (stake not returned) into cash: place the bonus bet on a long shot at the app that gave it, and hedge the other side with cash on another app. The % is how much of the bonus you keep either way. Fees are estimated; check both prices before betting.</p>
    <div class="form promo-form"><label>Bonus is on<select id="p-venue">${BET.map(v => `<option value="${v}" ${v === P.venue ? 'selected' : ''}>${esc(venue(v).name)}</option>`).join('')}</select></label>
    <label>Bonus amount $<input id="p-amt" type="number" min="1" step="1" value="${P.amount}"></label></div><div id="promo"></div></div>`,
  update(el, all) {
    const books = myBooks(), F = P.amount, out = [];
    for (const g of all) {
      if ((g.outcomes || []).length !== 2 || (g.blockers || []).some(b => b !== 'in_play' && b !== 'oddsapi_alerts_disabled' && b !== 'below_min_profit_or_roi')) continue;
      for (const [i, o] of g.outcomes.entries()) {
        const a = (g.quotes || []).find(q => q.venue === P.venue && q.outcome === o && q.role === 'bet');
        const h = a && bestFor(g, g.outcomes[1 - i], books);
        if (!a || !h) continue;
        const oa = eff(a), eb = eff(h);
        if (!(oa > 1 && eb > 1)) continue;
        const keep = (oa - 1) * (1 - 1 / eb);
        out.push({g, a, h, keep, hedge: F * (oa - 1) / eb});
      }
    }
    out.sort((x, y) => y.keep - x.keep);
    el.querySelector('#promo').innerHTML = !out.length ? empty('Nothing to convert yet', `No two-sided market in the last scan has a ${venue(P.venue).name} price plus a hedge on your other apps.`)
      : out.slice(0, 40).map(x => `<article class="card"><div class="roi pos"><b>${(x.keep * 100).toFixed(0)}%</b><small>${money(F * x.keep)} kept</small></div>
        <div class="ev"><small>${esc(when(x.g.commence_at))}</small><span>${esc(x.g.title)}</span><small class="mk">${esc(sportName(x.g.sport))} · <b>${esc(cap(x.g.market))}</b></small></div>
        <div class="legs"><div class="leg"><span class="out" title="${esc(x.a.outcome)}">${esc(short(x.a.outcome))}</span><span class="amt">${money(F)} bonus</span>${chip(x.a.venue)}<span class="odds">${esc(odds(x.a.odds))}</span>${link(x.a.url, x.a.venue) || '<span class="go off">No link</span>'}</div>
        <div class="leg"><span class="out" title="${esc(x.h.outcome)}">${esc(short(x.h.outcome))}</span><span class="amt">${money(x.hedge)}</span>${chip(x.h.venue)}<span class="odds">${esc(odds(x.h.odds))}</span>${link(x.h.url, x.h.venue) || '<span class="go off">No link</span>'}</div></div></article>`).join('');
  },
};

// ---------- Calculators ----------
// Arb calculator with any number of sides and optional rounding (like PickTheOdds').
const CA = {odds: ['+105', '+102']};
const arbLegFields = () => CA.odds.map((o, i) => field('c-leg' + i, `Side ${String.fromCharCode(65 + i)} odds`, o)).join('');
function arbCalc(decs, total, step) {
  if (decs.length < 2 || decs.some(d => !(d > 1)) || !(total > 0)) return null;
  const imp = decs.reduce((a, d) => a + 1 / d, 0);
  let legs = decs.map(d => ({d, stake: total / (d * imp)}));
  if (step > 0) legs = legs.map(l => ({...l, stake: Math.max(step, Math.round(l.stake / step) * step)}));
  legs = legs.map(l => ({...l, pays: l.stake * l.d}));
  const sum = legs.reduce((a, l) => a + l.stake, 0), worst = Math.min(...legs.map(l => l.pays));
  return {legs, total: sum, profit: worst - sum, roi: worst / sum - 1, hold: imp - 1, rounded: step > 0};
}
function parseOdds(s) {
  s = String(s || '').trim().replace('−', '-');
  if (!s) return null;
  const x = Number(s.replace('+', ''));
  if (!isFinite(x)) return null;
  if (/^[+-]/.test(s) || Math.abs(x) >= 100) return x >= 100 ? 1 + x / 100 : x <= -100 ? 1 + 100 / -x : null;
  return x > 1 ? x : null;
}
const am = d => d >= 2 ? '+' + Math.round((d - 1) * 100) : '−' + Math.round(100 / (d - 1));
const field = (id, label, value) => `<label>${label}<input id="${id}" value="${esc(value)}" inputmode="decimal"></label>`;
TOOLS.calc = {
  title: 'Calculators', noTabs: true,
  count: () => null,
  mount: () => `<div class="tool calcs">
   <section class="panel"><h3>No-vig fair odds</h3><div class="form">${field('c-a', 'Side A odds', '-110')}${field('c-b', 'Side B odds', '-110')}</div><div class="out" id="o-novig"></div></section>
   <section class="panel"><h3>EV + Kelly stake</h3><div class="form">${field('c-odds', 'Your odds', '+124')}${field('c-fair', 'Fair win %', '46')}${field('c-bank', 'Bankroll $', '5000')}${field('c-kf', 'Kelly fraction', '0.25')}</div><div class="out" id="o-ev"></div></section>
   <section class="panel"><h3>Arb / hedge (2+ sides)</h3><div class="form" id="c-legs">${arbLegFields()}</div>
    <div class="form">${field('c-t', 'Total stake $', '100')}${field('c-r', 'Round each bet to $ (optional)', '')}</div>
    <p><button class="mini" data-arbleg="add">Add a side</button> <button class="mini" data-arbleg="remove">Remove a side</button></p><div class="out" id="o-arb"></div></section>
   <section class="panel"><h3>Odds converter</h3><div class="form">${field('c-conv', 'Odds (+150, -120, 2.5)', '+150')}</div><div class="out" id="o-conv"></div></section>
   ${window.EXTRA_CALCS ? EXTRA_CALCS() : ''}
   <p class="note">Enter American (+150, -110) or decimal (2.50) odds. Math only; nothing is sent anywhere.</p></div>`,
  update() {
    const v = id => $('#' + id)?.value, num = id => Number(v(id));
    const put = (id, html) => { const n = $('#' + id); if (n) n.innerHTML = html; };
    const a = parseOdds(v('c-a')), b = parseOdds(v('c-b'));
    if (a && b) {
      const pa = 1 / a, pb = 1 / b, t = pa + pb;
      put('o-novig', `Fair: A <b>${(pa / t * 100).toFixed(1)}%</b> (${am(t / pa)}) · B <b>${(pb / t * 100).toFixed(1)}%</b> (${am(t / pb)}) · Hold ${((t - 1) * 100).toFixed(2)}%`);
    } else put('o-novig', 'Enter both prices.');
    const o = parseOdds(v('c-odds')), p = num('c-fair') / 100;
    if (o && p > 0 && p < 1) {
      const ev = p * o - 1, k = Math.max(0, (p * o - 1) / (o - 1)), stake = k * (num('c-kf') || 0.25) * (num('c-bank') || 0);
      put('o-ev', `EV <b class="${ev > 0 ? 'pos' : 'neg'}">${pctTxt(ev)}</b> · break-even ${(100 / o).toFixed(1)}% · full Kelly ${(k * 100).toFixed(2)}% · suggested stake <b>${money(stake)}</b>`);
    } else put('o-ev', 'Enter your odds and a fair win % between 0 and 100.');
    const res = arbCalc(CA.odds.map(parseOdds), num('c-t'), num('c-r'));
    put('o-arb', !res ? 'Enter every price and a stake.' : `${res.legs.map((l, i) => `${String.fromCharCode(65 + i)} <b>${money(l.stake)}</b> pays ${money(l.pays)}`).join(' · ')}<br>
      Total ${money(res.total)} · ${res.rounded ? 'worst case' : 'every side'} <b class="${res.profit >= 0 ? 'pos' : 'neg'}">${money(res.profit, true)}</b> (${pctTxt(res.roi)})${res.profit > 0 ? ' · arb!' : ''} · hold ${(res.hold * 100).toFixed(2)}%`);
    const c = parseOdds(v('c-conv'));
    if (window.updateExtraCalcs) updateExtraCalcs(v, put);
    put('o-conv', c ? `American <b>${am(c)}</b> · decimal <b>${c.toFixed(3)}</b> · implied <b>${(100 / c).toFixed(1)}%</b> · Kalshi/Poly price <b>${Math.round(100 / c)}¢</b>` : 'Enter odds.');
  },
};

// ---------- events ----------
document.addEventListener('click', e => {
  const t = e.target.closest('[data-t]');
  if (!t) return;
  const k = t.dataset.t, v = t.dataset.v;
  if (k === 'sport') T.sport = v;
  else if (k === 'side') T.side = v;
  else if (k === 'long') T.longshots = !T.longshots;
  else if (k === 'book') {
    const s = myBooks(); s.has(v) ? s.delete(v) : s.add(v);
    T.books = [...s];
    try { localStorage.setItem('aw-books', JSON.stringify(T.books)); } catch {}
  } else if (k === 'player') { T.player = v; T.stat = 'all'; }
  else if (k === 'stat') T.stat = v;
  else if (k === 'open') T.open[v] = !T.open[v];
  else return;
  e.stopPropagation();
  renderList();
}, true);
document.addEventListener('input', e => {
  if (e.target.id === 'p-amt') { P.amount = Math.max(1, Number(e.target.value) || 0); return renderList(); }
  const leg = /^c-leg(\d+)$/.exec(e.target.id || '');
  if (leg) CA.odds[Number(leg[1])] = e.target.value;
  if (e.target.closest?.('.calcs')) TOOLS.calc.update();
});
document.addEventListener('click', e => {
  const b = e.target.closest?.('[data-arbleg]');
  if (!b) return;
  if (b.dataset.arbleg === 'add' && CA.odds.length < 8) CA.odds.push('');
  if (b.dataset.arbleg === 'remove' && CA.odds.length > 2) CA.odds.pop();
  const box = document.getElementById('c-legs');
  if (box) box.innerHTML = arbLegFields();
  TOOLS.calc.update();
});
document.addEventListener('change', e => { if (e.target.id === 'p-venue') { P.venue = e.target.value; renderList(); } });

// ---------- Odds screen ----------
const S = {props: false, sport: 'all'};
TOOLS.screen = {
  title: 'Odds screen',
  count: () => null,
  mount: () => '<div class="tool" id="screen"></div>',
  update(el, all) {
    document.body.classList.remove('has-detail'); $('#detail').innerHTML = '';
    const books = myBooks();
    const groups = all.filter(g => (S.props || !isProp(g)) && (S.sport === 'all' || g.sport === S.sport) && !(g.live ^ (state.when === 'live')));
    const venues = [...new Set(all.flatMap(g => (g.quotes || []).map(q => q.venue)))]
      .sort((a, b) => (BET.includes(a) ? 0 : 1) - (BET.includes(b) ? 0 : 1) || venue(a).name.localeCompare(venue(b).name));
    const sports = [...new Set(all.map(g => g.sport))];
    const c = (k, v, label, on) => `<button class="chip ${on ? 'on' : ''}" data-t="${k}" data-v="${esc(v)}">${esc(label)}</button>`;
    const head = `<tr><th>Game / market</th><th>Pick</th><th>Fair</th>${venues.map(v => `<th>${chip(v)}</th>`).join('')}</tr>`;
    const body = groups.slice(0, 150).map(g => (g.outcomes || []).map((o, i) => {
      const qs = (g.quotes || []).filter(q => q.outcome === o);
      const best = bestFor(g, o, books);
      const fp = fairOf(g, o);
      return `<tr class="${i === 0 ? 'first' : ''}">${i === 0 ? `<td rowspan="${g.outcomes.length}"><b>${esc(g.title)}</b><br><small class="muted">${esc(sportName(g.sport))} · ${esc(cap(g.market))} · ${esc(when(g.commence_at))}</small></td>` : ''}
        <td>${esc(short(o))}</td><td class="muted">${fp ? odds(1 / fp) : '—'}</td>${venues.map(v => {
          const q = qs.find(x => x.venue === v);
          if (!q) return '<td class="muted">·</td>';
          const ev = evOf(g, q), top = best && best.venue === v;
          return `<td class="${top ? 'best' : ''}${ev > 0 && q.role === 'bet' ? ' plus' : ''}" title="${q.role === 'bet' && ev != null ? 'EV ' + pctTxt(ev) : ''}">${esc(odds(q.odds))}</td>`;
        }).join('')}</tr>`;
    }).join('')).join('');
    el.querySelector('#screen').innerHTML = `<p class="note">Every price from the last scan, side by side. Green box = best price on your apps. Green text = beats the fair price after fees. FanDuel/DraftKings are reference only.</p>
      <div class="chips">${c('ssport', 'all', 'All', S.sport === 'all')}${sports.map(s => c('ssport', s, sportName(s), S.sport === s)).join('')}<span class="sep"></span>${c('sprops', '1', 'Include props', S.props)}</div>
      ${groups.length ? `<div class="screen-wrap"><table class="screen">${head}${body}</table></div>${groups.length > 150 ? '<p class="note">Showing the first 150 markets. Use search or a sport filter.</p>' : ''}` : empty('No markets', 'Nothing in the last scan matches.')}`;
  },
};

// ---------- Prop discrepancies ----------
function discrepancies(all) {
  const by = {};
  for (const g of all) {
    if (!isProp(g) || /_alternate$/.test(g.market_key) || pointOf(g) == null) continue;
    if (state.when === 'live' ? !g.live : g.live) continue;
    const k = g.event_id + '|' + statOf(g) + '|' + playerOf(g);
    const d = by[k] || (by[k] = {g, player: playerOf(g), stat: statOf(g), lines: {}});
    for (const q of g.quotes || []) (d.lines[q.venue] ||= {point: pointOf(g), g})
  }
  const out = [];
  for (const d of Object.values(by)) {
    const entries = Object.entries(d.lines);
    const bets = entries.filter(([v]) => BET.includes(v) && myBooks().has(v));
    if (!bets.length) continue;
    const pts = entries.map(([, x]) => x.point);
    const gap = Math.max(...pts) - Math.min(...pts);
    if (gap <= 0) continue;
    const low = bets.reduce((a, b) => b[1].point < a[1].point ? b : a), high = bets.reduce((a, b) => b[1].point > a[1].point ? b : a);
    out.push({...d, entries, gap, low, high});
  }
  return out.sort((a, b) => b.gap - a.gap);
}
TOOLS.disc = {
  title: 'Prop discrepancies',
  count: all => discrepancies(all).length,
  mount: () => '<div class="tool" id="disc"></div>',
  update(el, all) {
    document.body.classList.remove('has-detail'); $('#detail').innerHTML = '';
    const list = discrepancies(all);
    const priceAt = (x, v, side) => { const q = (x.g.quotes || []).find(q => q.venue === v && sideOf(q.outcome) === side); return q ? odds(q.odds) : '—'; };
    el.querySelector('#disc').innerHTML = `<p class="note">Player props where apps post <b>different main lines</b>. The lowest line is the easiest Over, the highest is the easiest Under. A big gap between two of your apps can be a middle (see Middles for the math).</p>` + (!list.length
      ? empty('No line differences', 'Every app posted the same main line for each prop in the last scan, or there are no props (set extra_markets = "all").')
      : list.slice(0, 120).map(d => `<article class="card"><div class="roi pos"><b>${esc(d.gap)} pts</b><small>line gap</small></div>
        <div class="ev"><small>${esc(when(d.g.commence_at))}</small><span>${esc(d.player)} · ${esc(statName(d.stat))}</span><small class="mk">${esc(d.g.title)} · Over ${esc(d.low[1].point)} on ${esc(venue(d.low[0]).name)} (${priceAt(d.low[1], d.low[0], 'over')}), Under ${esc(d.high[1].point)} on ${esc(venue(d.high[0]).name)} (${priceAt(d.high[1], d.high[0], 'under')})</small></div>
        <div class="legs"><table class="ptable"><thead><tr><th>App</th><th>Line</th><th>Over</th><th>Under</th></tr></thead><tbody>${d.entries.sort((a, b) => a[1].point - b[1].point).map(([v, x]) => `<tr><td>${chip(v)} ${esc(venue(v).name)}</td><td><b>${esc(x.point)}</b></td><td>${priceAt(x, v, 'over')}</td><td>${priceAt(x, v, 'under')}</td></tr>`).join('')}</tbody></table></div></article>`).join(''));
  },
};

// ---------- FanDuel / DraftKings Predicts price check ----------
const PC = {q: '', id: null, prices: {}, shown: ''};
// Fee per $1 contract at price p (dollars), from each app's published schedule (Dec 2026).
const PREDICTS = {
  fd: {name: 'FanDuel Predicts', fee: p => 0.02},  // 2% of the $1 payout.
  dk: {name: 'DraftKings Predictions', fee: p => (p < 0.20 || p >= 0.97 ? 0.01 : 0.02)},
};
const predictsOdds = (app, cents) => { const p = cents / 100; return p > 0 && p < 1 ? 1 / (p + PREDICTS[app].fee(p)) : null; };
TOOLS.predicts = {
  title: 'FD/DK Predicts check', noTabs: true,
  count: () => null,
  mount: () => `<div class="tool"><p class="note">FanDuel Predicts and DraftKings Predictions have no public price feed, so arbwatch can't scan them. Look up the same market here, type the price you see in their app (in cents), and this shows the price after their fee, the edge vs the fair price, and whether it makes an arb with your other apps. Fees: FanDuel 2¢ per contract; DraftKings 1–2¢ per contract.</p>
    <label class="search wide"><span aria-hidden="true">⌕</span><input id="pc-q" type="search" placeholder="Find the market: team, player or prop" autocomplete="off" value="${esc(PC.q)}"></label>
    <div id="pc-list"></div><div id="pc-sel"></div></div>`,
  update(el, all) {
    document.body.classList.remove('has-detail'); $('#detail').innerHTML = '';
    const q = PC.q.trim().toLowerCase();
    const matches = q.length < 2 ? [] : all.filter(g => (g.outcomes || []).length === 2 && (g.title + ' ' + g.market + ' ' + (g.outcomes || []).join(' ')).toLowerCase().includes(q)).slice(0, 12);
    $('#pc-list').innerHTML = matches.map(g => `<button class="chip ${PC.id === g.id ? 'on' : ''}" data-t="pcpick" data-v="${esc(g.id)}">${esc(g.title)} · ${esc(cap(g.market))}</button>`).join(' ') || (q.length >= 2 ? '<p class="note">No two-sided market matches in the last scan.</p>' : '');
    const g = all.find(r => r.id === PC.id);
    if (!g) { $('#pc-sel').innerHTML = ''; PC.shown = ''; return; }
    if (PC.shown !== g.id) {
      PC.shown = g.id;
      $('#pc-sel').innerHTML = `<section class="panel"><h3>${esc(g.title)} · ${esc(cap(g.market))}</h3><table class="ptable"><thead><tr><th>Side</th><th>Fair</th><th>Best on your apps</th><th>FanDuel Predicts ¢</th><th>DraftKings Predictions ¢</th></tr></thead><tbody>
        ${g.outcomes.map((o, i) => { const b = bestFor(g, o, myBooks()); const fp = fairOf(g, o); return `<tr><td>${esc(short(o))}</td><td>${fp ? (fp * 100).toFixed(1) + '%' : '—'}</td><td>${b ? esc(odds(b.odds)) + ' ' + chip(b.venue) : '—'}</td>
          <td><input class="cents" data-pc="fd|${i}" inputmode="numeric" placeholder="e.g. 48" value="${esc(PC.prices[g.id + '|fd|' + i] ?? '')}"></td><td><input class="cents" data-pc="dk|${i}" inputmode="numeric" placeholder="e.g. 48" value="${esc(PC.prices[g.id + '|dk|' + i] ?? '')}"></td></tr>`; }).join('')}
        </tbody></table><div id="pc-out" class="out"></div></section>`;
    }
    const lines = [];
    for (const app of ['fd', 'dk']) for (const i of [0, 1]) {
      const cents = Number(PC.prices[g.id + '|' + app + '|' + i]);
      const e = predictsOdds(app, cents);
      if (!e) continue;
      const o = g.outcomes[i], other = bestFor(g, g.outcomes[1 - i], myBooks()), fp = fairOf(g, o);
      let txt = `<b>${esc(PREDICTS[app].name)} ${esc(short(o))} at ${cents}¢</b> = ${esc(odds(e))} after fee`;
      if (fp) txt += ` · edge vs fair <b class="${fp * e - 1 > 0 ? 'pos' : 'neg'}">${pctTxt(fp * e - 1)}</b>`;
      if (other) {
        const eo = eff(other), imp = 1 / e + 1 / eo, tot = stakeTotal(), ret = tot / imp;
        txt += ret > tot
          ? ` · <b class="pos">ARB ${pctTxt(1 / imp - 1)}</b>: ${money(tot / (e * imp))} on ${esc(PREDICTS[app].name)} + ${money(tot / (eo * imp))} on ${esc(short(other.outcome))} at ${esc(venue(other.venue).name)} ${esc(odds(other.odds))} returns ${money(ret)} either way`
          : ` · no arb with ${esc(venue(other.venue).name)} ${esc(odds(other.odds))} (${pctTxt(1 / imp - 1)})`;
      }
      lines.push(`<p>${txt}</p>`);
    }
    const out = $('#pc-out');
    if (out) out.innerHTML = lines.join('') || '<p class="note">Type a price in cents to check it.</p>';
  },
};

// ---------- Whale watch ----------
const W = {min: 1000, data: null, loading: false, error: null};
async function loadWhales() {
  W.loading = true; renderList();
  try {
    const r = await post('/api/whales', {min_dollars: String(W.min)});
    if (r.ok === false) throw new Error(r.reason || 'Unavailable');
    W.data = r; W.error = null;
  } catch (e) { W.error = e.message; }
  W.loading = false; renderList();
}
TOOLS.whale = {
  title: 'Whale watch', noTabs: true,
  count: () => W.data ? W.data.whales.length : null,
  mount: () => {
    if (!W.data && !W.loading) setTimeout(loadWhales, 0);
    return `<div class="tool"><p class="note">Big recent trades on Kalshi sports markets, from Kalshi's public trade tape (free, no credits). A large buy can mean sharp money; check whether your other apps still show the old price. Not every big trade is smart.</p>
    <div class="form promo-form"><label>Show trades of at least $<input id="w-min" type="number" min="50" step="50" value="${W.min}"></label><button class="btn" data-t="wrefresh" data-v="1">Refresh</button></div><div id="whales"></div></div>`;
  },
  update() {
    document.body.classList.remove('has-detail'); $('#detail').innerHTML = '';
    const el = $('#whales');
    if (!el) return;
    if (W.loading && !W.data) { el.innerHTML = '<p class="note">Loading Kalshi trades…</p>'; return; }
    if (W.error) { el.innerHTML = empty('Kalshi trades unavailable', W.error + '. This needs your Mac to reach Kalshi; try Refresh.'); return; }
    const d = W.data;
    if (!d) return;
    const span = d.oldest_at ? Math.max(1, Math.round((d.fetched_at - d.oldest_at) / 60)) : null;
    const flows = d.markets.slice(0, 12).map(f => `<tr><td>${esc(f.title || f.ticker)}</td><td class="pos">${money(Number(f.yes))}</td><td class="neg">${money(Number(f.no))}</td><td>${esc(f.trades)}</td><td class="muted">${esc(ago(d.fetched_at - f.last_at))}</td></tr>`).join('');
    const rows = d.whales.slice(0, 100).map(w => `<tr><td class="muted">${esc(ago(d.fetched_at - w.at))}</td><td>${esc(w.title || w.ticker)}</td><td class="${w.side === 'yes' ? 'pos' : 'neg'}">${esc(w.side.toUpperCase())} @ ${Math.round(Number(w.price) * 100)}¢</td><td><b>${money(Number(w.dollars))}</b></td><td class="muted">to win ${money(Number(w.to_win))}</td></tr>`).join('');
    el.innerHTML = `<p class="note">${esc(d.sports_trades)} sports trades in the last ${span ?? '?'} min of Kalshi's tape · ${esc(d.whales.length)} at ${money(Number(d.min_dollars))}+${W.loading ? ' · refreshing…' : ''}</p>` + (!d.whales.length ? empty('No whales right now', 'No sports trade that big in Kalshi\'s latest 1,000 trades. Lower the amount or refresh during big games.')
      : `<section class="panel"><h3>Where the big money went</h3><table class="ptable"><thead><tr><th>Market</th><th>Yes $</th><th>No $</th><th>Trades</th><th>Last</th></tr></thead><tbody>${flows}</tbody></table></section>
         <section class="panel"><h3>Big trades</h3><table class="ptable"><thead><tr><th>When</th><th>Market</th><th>Side</th><th>Size</th><th></th></tr></thead><tbody>${rows}</tbody></table></section>`);
  },
};

document.addEventListener('click', e => {
  const t = e.target.closest('[data-t]');
  if (!t) return;
  const k = t.dataset.t, v = t.dataset.v;
  if (k === 'ssport') S.sport = v;
  else if (k === 'sprops') S.props = !S.props;
  else if (k === 'pcpick') { PC.id = v; PC.shown = ''; }
  else if (k === 'wrefresh') { e.stopPropagation(); return loadWhales(); }
  else return;
  e.stopPropagation();
  renderList();
}, true);
document.addEventListener('input', e => {
  const t = e.target;
  if (t.id === 'pc-q') { PC.q = t.value; return renderList(); }
  if (t.dataset?.pc) { PC.prices[PC.id + '|' + t.dataset.pc] = t.value; return renderList(); }
  if (t.id === 'w-min') { W.min = Math.max(50, Number(t.value) || 1000); }
});

// ---------- Fantasy props (pick'em) + Optimizer ----------
// Gross payout multipliers: [all correct, one miss, two misses]. PrizePicks' standard rates
// (help center, Dec 2026). Other apps start from the same table: check your app and edit.
const PP = {
  'Power 2': [3], 'Power 3': [6], 'Power 4': [10], 'Power 5': [20], 'Power 6': [37.5],
  'Flex 3': [3, 1], 'Flex 4': [6, 1.5], 'Flex 5': [10, 2, 0.4], 'Flex 6': [25, 2, 0.4],
};
const DFS = [
  {key: 'prizepicks', name: 'PrizePicks', feed: true}, {key: 'underdog', name: 'Underdog', feed: true},
  {key: 'pick6', name: 'DK Pick6', feed: true}, {key: 'dabble_us_dfs', name: 'Dabble', feed: true},
  {key: 'betr', name: 'Betr Picks', feed: false}, {key: 'parlayplay', name: 'ParlayPlay', feed: true},
];
const F = {app: 'prizepicks', slip: 'Flex 5', entry: 10, pay: {}, boost: 0};
try { Object.assign(F, JSON.parse(localStorage.getItem('aw-fantasy') || '{}')); } catch {}
const saveF = () => { try { localStorage.setItem('aw-fantasy', JSON.stringify(F)); } catch {} };
const basePay = (app, slip) => F.pay[app + '|' + slip] || PP[slip];
// A payout boost (e.g. Pick6's 30% NHL boost: 6x becomes 7.8x) raises the all-correct payout.
const payouts = (app, slip) => { const b = 1 + (Number(F.boost) || 0) / 100; return basePay(app, slip).map((m, i) => i ? m : Math.round(m * b * 100) / 100); };
const slipSize = slip => Number(slip.split(' ')[1]);
function choose(n, k) { let r = 1; for (let i = 1; i <= k; i++) r = r * (n - k + i) / i; return r; }
// Chance distribution of how many legs hit, legs independent.
function hitDist(ps) {
  let d = [1];
  for (const p of ps) { const n = new Array(d.length + 1).fill(0); d.forEach((v, k) => { n[k] += v * (1 - p); n[k + 1] += v * p; }); d = n; }
  return d;
}
function slipEV(ps, mult) {
  const d = hitDist(ps), n = ps.length;
  return mult.reduce((s, m, miss) => s + (d[n - miss] || 0) * m, 0) - 1;
}
function breakEven(n, mult) {
  let lo = 0.2, hi = 0.99;
  for (let i = 0; i < 60; i++) { const mid = (lo + hi) / 2; slipEV(new Array(n).fill(mid), mult) > 0 ? hi = mid : lo = mid; }
  return hi;
}
function fantasyLegs(all) {
  const app = DFS.find(a => a.key === F.app) || DFS[0];
  const out = [];
  for (const g of all) {
    if (!isProp(g) || /_alternate$/.test(g.market_key)) continue;
    if (state.when === 'live' ? !g.live : g.live) continue;
    for (const o of g.outcomes || []) {
      const fp = fairOf(g, o), side = sideOf(o);
      if (!fp || !['over', 'under'].includes(side)) continue;
      const offered = (g.quotes || []).some(q => q.venue === app.key && q.outcome === o);
      if (app.feed && !offered) continue;
      const books = (g.quotes || []).filter(q => q.role === 'signal').map(q => q.venue);
      out.push({g, o, p: fp, side, player: playerOf(g), stat: statOf(g), point: pointOf(g), books: [...new Set(books)], check: !app.feed});
    }
  }
  return out.sort((a, b) => b.p - a.p);
}
function bestSlip(legs, n) {
  const pick = [], seen = new Set();
  for (const l of legs) { if (seen.has(l.player)) continue; seen.add(l.player); pick.push(l); if (pick.length === n) break; }
  return pick.length === n ? pick : null;
}
function appChips() {
  return `<div class="chips">${DFS.map(a => `<button class="chip ${F.app === a.key ? 'on' : ''}" data-t="fapp" data-v="${a.key}">${chip(a.key)} ${esc(a.name)}</button>`).join('')}</div>
   <div class="chips"><small>SLIP</small>${Object.keys(PP).map(k => `<button class="chip ${F.slip === k ? 'on' : ''}" data-t="fslip" data-v="${k}">${k}-pick</button>`).join('')}
   <label class="boost">Payout boost %<input id="f-boost" type="number" min="0" max="200" step="5" value="${esc(F.boost || 0)}" title="e.g. 30 for a 30% boost on the full-hit payout"></label></div>`;
}
const legRow = (l, need) => `<tr><td><b>${esc(l.player)}</b><br><small class="muted">${esc(l.g.title)}</small></td><td class="side-${l.side}">${esc(cap(l.side))} ${esc(l.point ?? '')} ${esc(statName(l.stat))}</td>
  <td><b>${(l.p * 100).toFixed(1)}%</b></td><td>${(need * 100).toFixed(1)}%</td><td class="${l.p > need ? 'pos' : 'muted'}">${l.p > need ? '+EV' : 'Skip'}</td>
  <td class="muted">${esc(l.books.map(v => venue(v).short).join(', '))}${l.check ? ' · check line in app' : ''}</td></tr>`;
TOOLS.fantasy = {
  title: 'Fantasy props', noTabs: false,
  count: all => { const legs = fantasyLegs(all), need = breakEven(slipSize(F.slip), payouts(F.app, F.slip)); return legs.filter(l => l.p > need).length; },
  mount: () => '<div class="tool" id="fantasy"></div>',
  update(el, all) {
    document.body.classList.remove('has-detail'); $('#detail').innerHTML = '';
    const app = DFS.find(a => a.key === F.app), n = slipSize(F.slip), mult = payouts(F.app, F.slip), need = breakEven(n, mult);
    const legs = fantasyLegs(all), plus = legs.filter(l => l.p > need);
    const missing = app.feed && !(state.data?.report?.dfs_venues || []).includes(app.key);
    el.querySelector('#fantasy').innerHTML = `<p class="note">Each pick's hit chance is the fair price from FanDuel/DraftKings with their cut removed, on the <b>same line</b>. A pick is +EV when its hit chance beats what the slip needs to break even. ${app.feed ? '' : `${esc(app.name)} has no price feed, so these are the reference books' lines: check ${esc(app.name)} posts the same line before you add a pick.`}</p>
      ${appChips()}
      <p class="note">${esc(app.name)} ${esc(F.slip)}-pick pays <b>${esc(mult.map(m => m + 'x').join(' / '))}</b> (all correct / one miss / two misses) → each pick needs <b>${(need * 100).toFixed(1)}%</b>. <label>Edit payouts <input class="payout" data-t2="fpay" value="${esc(basePay(F.app, F.slip).join(', '))}"></label></p>
      ${missing ? `<p class="note warn">${esc(app.name)} isn't in your scan. Add it to dfs_venues under [oddsapi] in config.toml${app.key === 'dabble_us_dfs' ? ' (Dabble needs a paid Odds API plan and pushes you past 10 books, so every odds call costs double)' : ''}.</p>` : ''}
      ${!legs.length ? empty('No picks yet', 'Pick\'em lines come with player props: set extra_markets = "all" under [oddsapi], then Scan now.')
        : `<h2 class="t-h">${plus.length} +EV pick${plus.length === 1 ? '' : 's'} <small>of ${legs.length} with a fair price</small></h2><table class="ptable"><thead><tr><th>Player</th><th>Pick</th><th>Hits</th><th>Needs</th><th></th><th>Fair from</th></tr></thead><tbody>${legs.slice(0, 150).map(l => legRow(l, need)).join('')}</tbody></table>`}`;
  },
};
TOOLS.optimizer = {
  title: 'Optimizer', noTabs: false,
  count: () => null,
  mount: () => '<div class="tool" id="optimizer"></div>',
  update(el, all) {
    document.body.classList.remove('has-detail'); $('#detail').innerHTML = '';
    const app = DFS.find(a => a.key === F.app), legs = fantasyLegs(all);
    const formats = Object.keys(PP).map(k => {
      const n = slipSize(k), slip = bestSlip(legs, n), mult = payouts(F.app, k);
      return {k, n, slip, mult, need: breakEven(n, mult), ev: slip ? slipEV(slip.map(l => l.p), mult) : null};
    });
    const best = formats.filter(f => f.ev != null).sort((a, b) => b.ev - a.ev)[0];
    const sel = formats.find(f => f.k === F.slip);
    const show = sel?.slip ? sel : best;
    const dist = show?.slip ? hitDist(show.slip.map(l => l.p)) : null;
    el.querySelector('#optimizer').innerHTML = `<p class="note">Builds the slip from the highest hit-chance picks on ${esc(app.name)} (one pick per player) and works out its expected return for every slip type. Picks are treated as independent; two picks from the same game can move together.</p>
      ${appChips()}
      <label class="form promo-form"><span>Entry $</span><input id="f-entry" type="number" min="1" step="1" value="${esc(F.entry)}"></label>
      ${!legs.length ? empty('No picks to build from', 'Set extra_markets = "all" under [oddsapi], then Scan now.') : `
      <section class="panel"><h3>Every slip type with your best picks</h3><table class="ptable"><thead><tr><th>Slip</th><th>Pays</th><th>Needs / pick</th><th>Expected return</th><th>Avg profit on ${money(F.entry)}</th></tr></thead><tbody>
      ${formats.map(f => `<tr class="fmt-row ${f === show ? 'on' : ''}" data-t="fslip" data-v="${f.k}"><td>${esc(f.k)}-pick${f === best && f.ev > 0 ? ' <b class="pos">best</b>' : ''}</td><td>${esc(f.mult.map(m => m + 'x').join(' / '))}</td><td>${(f.need * 100).toFixed(1)}%</td>
        <td class="${f.ev > 0 ? 'pos' : 'neg'}">${f.ev == null ? 'not enough picks' : pctTxt(f.ev)}</td><td>${f.ev == null ? '—' : money(F.entry * f.ev, true)}</td></tr>`).join('')}</tbody></table></section>
      ${show?.slip ? `<section class="panel"><h3>${esc(app.name)} ${esc(show.k)}-pick slip · ${pctTxt(show.ev)} expected</h3><table class="ptable"><thead><tr><th>Player</th><th>Pick</th><th>Hits</th><th>Needs</th><th></th><th>Fair from</th></tr></thead><tbody>${show.slip.map(l => legRow(l, show.need)).join('')}</tbody></table>
        <p class="note">Chance all ${show.n} hit: <b>${(dist[show.n] * 100).toFixed(1)}%</b>${show.mult.length > 1 ? ` · exactly one miss: <b>${(dist[show.n - 1] * 100).toFixed(1)}%</b>` : ''}${show.mult.length > 2 ? ` · two misses: <b>${(dist[show.n - 2] * 100).toFixed(1)}%</b>` : ''}. Expected profit ${money(F.entry * show.ev, true)} on ${money(F.entry)}. Not a guarantee.</p></section>` : ''}`}`;
  },
};
document.addEventListener('click', e => {
  const t = e.target.closest('[data-t]');
  if (!t) return;
  if (t.dataset.t === 'fapp') F.app = t.dataset.v;
  else if (t.dataset.t === 'fslip') F.slip = t.dataset.v;
  else return;
  saveF(); e.stopPropagation(); renderList();
}, true);
document.addEventListener('change', e => {
  const t = e.target;
  if (t.dataset?.t2 === 'fpay') {
    const nums = t.value.split(/[,\s/]+/).map(Number).filter(x => isFinite(x) && x >= 0);
    if (nums.length && nums[0] > 1 && nums.length <= 3) F.pay[F.app + '|' + F.slip] = nums; else delete F.pay[F.app + '|' + F.slip];
    saveF(); renderList();
  }
  if (t.id === 'f-boost') { F.boost = Math.max(0, Math.min(200, Number(t.value) || 0)); saveF(); renderList(); }
  if (t.id === 'f-entry') { F.entry = Math.max(1, Number(t.value) || 10); saveF(); renderList(); }
});

// ---------- Paper trading: fake $ bankroll that takes every arb arbwatch finds ----------
const PT = {data: null, loading: false, error: null, bank: 4000};
async function loadPaper() {
  PT.loading = true; renderList();
  try {
    const res = await fetch('/api/paper', {cache: 'no-store'});
    const r = await res.json();
    if (r.ok === false) throw new Error(r.reason || 'Unavailable');
    PT.data = r; PT.error = null; PT.bank = Number(r.start_bankroll) || PT.bank;
  } catch (e) { PT.error = e.message; }
  PT.loading = false; renderList();
}
function paperChart(d) {
  const pts = [{day: 'start', bankroll: d.start_bankroll}, ...d.series];
  if (pts.length < 2) return '<p class="muted">The chart starts after the first paper arb settles.</p>';
  const W = 640, H = 180, ys = pts.map(p => Number(p.bankroll)), lo = Math.min(...ys), hi = Math.max(...ys), span = (hi - lo) || 1;
  const xy = pts.map((p, i) => [Math.round(i * W / (pts.length - 1)), Math.round(H - 12 - (Number(p.bankroll) - lo) / span * (H - 24))]);
  const line = xy.map(([x, y]) => `${x},${y}`).join(' ');
  return `<svg class="pchart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Paper bankroll over time">
    <polyline points="0,${H} ${line} ${W},${H}" fill="currentColor" fill-opacity="0.12" stroke="none"></polyline>
    <polyline points="${line}" fill="none" stroke="currentColor" stroke-width="2" vector-effect="non-scaling-stroke"></polyline></svg>
    <div class="pchart-axis"><span>${esc(pts[1].day)}</span><span>${money(lo)} to ${money(hi)}</span><span>${esc(pts[pts.length - 1].day)}</span></div>`;
}
const PT_STATUS = {open: 'Waiting on game', settled: 'Settled', missed: 'Missed (price moved)', skipped: 'Skipped'};
const plainPct = v => (Number(v) * 100).toFixed(1).replace(/\.0$/, '') + '%';
TOOLS.paper = {
  title: 'Paper trading', noTabs: true,
  count: () => PT.data ? PT.data.counts.placed : null,
  mount: () => {
    if (!PT.data && !PT.loading) setTimeout(loadPaper, 0);
    return `<div class="tool"><p class="note">Fake money only. While <code>run</code> is going (and on every Scan now), arbwatch “takes” each arb it finds with this bankroll the way you would: money split across your apps, a capped stake per arb, each app's bet limit and cash respected, some arbs missed because the price moved, and a little lost to worse fills. Nothing is sent to any app.</p>
      <div class="pt-form"><a class="btn" href="/api/paper.csv" download>Download spreadsheet (CSV)</a><button class="btn" data-t="prefresh" data-v="1">Refresh</button>
      <label>Start over with $<input id="pt-bank" type="number" min="100" step="100" value="${PT.bank}"></label><button class="btn ghost" data-t="preset" data-v="1">Reset paper bankroll</button><button class="btn ghost" data-t="preal" data-v="1" title="Uses the cash per app that the keys command last read">Start from my real balances</button></div><div id="paper"></div></div>`;
  },
  update() {
    document.body.classList.remove('has-detail'); $('#detail').innerHTML = '';
    const el = $('#paper');
    if (!el) return;
    if (PT.loading && !PT.data) { el.innerHTML = '<p class="note">Loading paper trades…</p>'; return; }
    if (PT.error) { el.innerHTML = empty('Paper ledger unavailable', PT.error); return; }
    const d = PT.data;
    if (!d) return;
    const n = Number, c = d.counts, s = d.settings;
    const tile = (label, value, note, cls = '') => `<div class="tile"><small>${esc(label)}</small><b class="${cls}">${value}</b><span>${esc(note)}</span></div>`;
    const sign = v => n(v) >= 0 ? 'pos' : 'neg';
    const venues = Object.entries(d.venues).map(([v, x]) => `<tr><td>${chip(v)} ${esc(venue(v).name)}</td><td class="num">${money(n(x.cash))}</td><td class="num">${money(n(x.locked))}</td><td class="num">${money(n(x.cash) + n(x.locked))}</td></tr>`).join('');
    const rows = d.trades.slice(0, 150).map(t => `<tr><td class="muted">${esc(new Date(t.created_at * 1000).toLocaleString([], {month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit'}))}</td>
      <td>${esc(t.title)}<br><small class="muted">${esc(t.market)}${t.reason ? ' · ' + esc(t.reason) : ''}</small></td>
      <td>${t.legs.filter(l => n(l.stake) > 0).map(l => `<div class="${t.legs[t.winner] === l ? 'pos' : ''}">${chip(l.venue)} ${money(n(l.stake))} ${esc(l.outcome)}</div>`).join('') || '<span class="muted">none</span>'}</td>
      <td>${esc(PT_STATUS[t.status] || t.status)}</td><td class="num">${n(t.cost) ? money(n(t.cost)) : '—'}</td>
      <td class="num ${sign(t.profit)}">${n(t.cost) ? money(n(t.profit), true) : '—'}</td></tr>`).join('');
    el.innerHTML = `<div class="tiles">
        ${tile('Paper bankroll', money(n(d.bankroll)), `Started at ${money(n(d.start_bankroll))}, ${ago(Date.now() / 1000 - d.started_at)}`)}
        ${tile('Profit (settled)', money(n(d.realized_profit), true), `${plainPct(d.roi_on_bankroll)} of the bankroll`, sign(d.realized_profit))}
        ${tile('Waiting to settle', money(n(d.pending_profit), true), `${c.open} arb${c.open === 1 ? '' : 's'} in games not over yet`)}
        ${tile('Per day', money(n(d.per_day), true), `About ${money(n(d.projected_30_days), true)} per 30 days at this pace`, sign(d.per_day))}
        ${tile('Arbs taken', esc(c.placed), `${c.missed} missed, ${c.skipped} skipped${d.avg_profit_per_arb ? ', avg ' + money(n(d.avg_profit_per_arb), true) : ''}`)}
      </div>
      <section class="panel"><h3>Bankroll over time</h3>${paperChart(d)}</section>
      <div class="bets-grid">
        <section class="panel"><h3>Money in each app</h3><table class="bets"><thead><tr><th>App</th><th class="num">Free cash</th><th class="num">In bets</th><th class="num">Total</th></tr></thead><tbody>${venues}</tbody></table>
          ${d.rebalance?.length ? `<p class="note">Suggested: ${d.rebalance.map(m => `move ${money(Number(m.amount))} from ${esc(venue(m.from).name)} to ${esc(venue(m.to).name)}`).join('; ')}. <button class="btn ghost" data-t="prebal" data-v="1">Do it (paper)</button></p>` : ''}
          <p class="muted">Same as real life: an arb only fits if both apps have the cash. Paper cash is evened out automatically every ${esc(s.rebalance_days)} days${d.transfers?.length ? ` (last: ${esc(new Date(d.transfers[0].at * 1000).toLocaleDateString())})` : ''}.</p></section>
        <section class="panel"><h3>Rules it follows</h3><ul class="muted rules">
          <li>Takes each arb at its full size, never past an app's bet limit or the cash in that app</li>
          ${s.max_stake_pct ? `<li>Up to ${plainPct(s.max_stake_pct)} of the bankroll per arb</li>` : ''}
          ${n(s.min_stake) > 0 ? `<li>Skips arbs under ${money(n(s.min_stake))} total</li>` : ''}
          <li>${plainPct(s.miss_rate)} of pregame arbs and ${plainPct(s.live_miss_rate)} of live arbs are “missed” (price moved before both bets went in)</li>
          <li>${plainPct(s.slippage)} of the stake lost to worse fills pregame, ${plainPct(s.live_slippage)} live</li>
          <li>Arbs returning over ${plainPct(s.max_roi)} are skipped as stale prices</li>
          <li>One position per market; settles ${esc(s.settle_hours)}h after start (or when a Kalshi/Poly market closes)</li>
          <li>Cash evened out across apps every ${esc(s.rebalance_days)} days</li>
          <li>Change these under <code>[paper]</code> in config.toml</li></ul></section>
      </div>
      <section class="panel"><h3>Paper trades</h3>${rows ? `<table class="bets"><thead><tr><th>When</th><th>Game</th><th>Bets (winner in green)</th><th>Status</th><th class="num">Staked</th><th class="num">Profit</th></tr></thead><tbody>${rows}</tbody></table>`
        : '<p class="muted">No paper arbs yet. Leave <code>run</code> going (or press Scan now) and every arb it finds lands here.</p>'}</section>`;
  },
};
document.addEventListener('click', async e => {
  const t = e.target.closest('[data-t="prefresh"],[data-t="preset"],[data-t="prebal"],[data-t="preal"]');
  if (!t) return;
  e.stopPropagation();
  if (t.dataset.t === 'prefresh') return loadPaper();
  if (t.dataset.t === 'prebal') {
    try { const r = await post('/api/paper/rebalance', {}); if (r.ok === false) throw new Error(r.reason); PT.data = r; toast('Paper cash evened out', 'good'); }
    catch (err) { toast(err.message, 'bad'); }
    return renderList();
  }
  if (t.dataset.t === 'preal') {
    if (!confirm('Erase all paper trades and start over with the cash you really have in each app?')) return;
    try { const r = await post('/api/paper/reset', {use_real: true}); if (r.ok === false) throw new Error(r.reason); PT.data = r; PT.bank = Number(r.start_bankroll); toast('Paper now starts from your real balances', 'good'); }
    catch (err) { toast(err.message, 'bad'); }
    return renderList();
  }
  const bank = Number($('#pt-bank')?.value) || 4000;
  if (!confirm(`Erase all paper trades and start over with $${bank.toLocaleString()}?`)) return;
  try { const r = await post('/api/paper/reset', {bankroll: String(bank)}); if (r.ok === false) throw new Error(r.reason); PT.data = r; PT.bank = bank; toast('Paper bankroll reset', 'good'); }
  catch (err) { toast(err.message, 'bad'); }
  renderList();
}, true);

// ---------- Kalshi maker arbs: arbs that only work with a resting (maker) order on Kalshi ----------
// Kalshi charges takers 0.07 x P x (1-P) per contract and makers 0.0175 x P x (1-P) (often 0 on
// series without a maker multiplier). Posting a bid 1c under the ask is cheaper twice over.
const MK = {improve: 1, fee: 0.0175};
const makerOdds = (odds, improveCents) => {
  const p = 1 / odds - improveCents / 100;
  return p > 0.01 && p < 0.99 ? {p, odds: 1 / (p + MK.fee * p * (1 - p))} : null;
};
function makerArbs(all) {
  const books = myBooks(), out = [];
  for (const g of all) {
    const outs = g.outcomes || [...new Set((g.quotes || []).map(q => q.outcome))];
    if (outs.length < 2 || outs.length > 3) continue;
    const best = o => {
      const qs = (g.quotes || []).filter(q => q.outcome === o && q.role === 'bet' && books.has(q.venue) && q.venue !== 'kalshi' && q.after_fees);
      return qs.sort((a, b) => eff(b) - eff(a))[0] || null;
    };
    const taker = outs.map(best);
    for (const [i, o] of outs.entries()) {
      const k = (g.quotes || []).find(q => q.venue === 'kalshi' && q.outcome === o && Number(q.odds) > 1);
      if (!k || !books.has('kalshi')) continue;
      const m = makerOdds(Number(k.odds), MK.improve);
      if (!m) continue;
      const others = outs.map((x, j) => j === i ? null : taker[j]);
      if (others.some((q, j) => j !== i && !q)) continue;
      const inv = 1 / m.odds + others.reduce((s, q) => s + (q ? 1 / eff(q) : 0), 0);
      const takerInv = 1 / Math.max(Number(k.after_fees || 0), 1.0001) + others.reduce((s, q) => s + (q ? 1 / eff(q) : 0), 0);
      if (inv >= 1 || takerInv < 1) continue;  // Only arbs that need the maker order.
      out.push({g, outcome: o, k, m, others: others.map((q, j) => q && {q, outcome: outs[j]}).filter(Boolean), roi: 1 / inv - 1, takerRoi: 1 / takerInv - 1});
    }
  }
  return out.sort((a, b) => b.roi - a.roi);
}
TOOLS.maker = {
  title: 'Kalshi maker arbs',
  count: all => makerArbs(all).length,
  mount: () => `<div class="tool"><p class="note">Arbs that only work if you <b>post a limit order on Kalshi</b> instead of taking the ask. Makers pay about a quarter of the taker fee (0.0175 vs 0.07 × P × (1−P); some series charge makers nothing), and bidding a little under the ask gets a better price. The catch: it fills only if someone sells to you. Post the Kalshi bid first, and bet the other side only after it fills.</p>
    <div class="pt-form"><label>Bid this many cents under the ask<input id="mk-imp" type="number" min="0" max="5" step="1" value="${MK.improve}"></label>
    <label>Kalshi maker fee rate<input id="mk-fee" type="number" min="0" max="0.07" step="0.0025" value="${MK.fee}"></label></div><div id="maker"></div></div>`,
  update(el, all) {
    document.body.classList.remove('has-detail'); $('#detail').innerHTML = '';
    const box = el.querySelector('#maker');
    if (!box) return;
    const list = makerArbs(all), total = stakeTotal();
    box.innerHTML = !list.length ? empty('No maker-only arbs in the last scan', 'These show up when Kalshi is close to an arb against your other apps. Try 2c under the ask, or check again on a busy game night.')
      : list.slice(0, 80).map(a => {
        const inv = [1 / a.m.odds, ...a.others.map(x => 1 / eff(x.q))], sum = inv.reduce((s, v) => s + v, 0);
        const legs = [{venue: 'kalshi', outcome: a.outcome, stake: total * inv[0] / sum, odds: a.m.odds, label: `Bid ${Math.round(a.m.p * 100)}¢`, url: a.k.url},
          ...a.others.map((x, j) => ({venue: x.q.venue, outcome: x.outcome, stake: total * inv[j + 1] / sum, odds: eff(x.q), label: odds(x.q.odds), url: x.q.url}))];
        return `<article class="card"><div class="roi pos"><b>${(a.roi * 100).toFixed(2)}%</b><small>taker ${(a.takerRoi * 100).toFixed(1)}%</small></div>
          <div class="ev"><small>${esc(when(a.g.commence_at))}</small><span>${esc(a.g.title)}</span><small class="mk">${esc(sportName(a.g.sport))} · <b>${esc(a.g.market)}</b> · Kalshi ask ${Math.round(100 / Number(a.k.odds))}¢ · profit ${money(total * (1 / sum - 1), true)} on ${money(total)} if the bid fills</small></div>
          <div class="legs">${legs.map(l => `<div class="leg"><span class="out" title="${esc(l.outcome)}">${esc(short(l.outcome))}</span><span class="amt">${money(l.stake)}</span>${chip(l.venue)}<span class="odds">${esc(l.label)}</span>${link(l.url, l.venue) || '<span class="go off">No link</span>'}</div>`).join('')}</div></article>`;
      }).join('');
  },
};
document.addEventListener('input', e => {
  if (e.target.id === 'mk-imp') { MK.improve = Math.max(0, Math.min(5, Math.round(Number(e.target.value) || 0))); renderList(); }
  if (e.target.id === 'mk-fee') { const v = Number(e.target.value); MK.fee = isFinite(v) ? Math.max(0, Math.min(0.07, v)) : 0.0175; renderList(); }
});

// ---------- Results (paper ledger broken down) ----------
const RS = {data: null, loading: false, error: null};
async function loadResults() {
  RS.loading = true;
  try {
    const r = await (await fetch('/api/report', {cache: 'no-store'})).json();
    if (r.ok === false) throw new Error(r.reason || 'Unavailable');
    RS.data = r; RS.error = null;
  } catch (e) { RS.error = e.message; }
  RS.loading = false; renderList();
}
function resultsTable(title, rows) {
  const body = rows.map(r => `<tr><td>${esc(r.name)}</td><td>${esc(r.arbs)}</td><td>${money(Number(r.stake))}</td><td class="${Number(r.profit) >= 0 ? 'pos' : 'neg'}">${money(Number(r.profit), true)}</td><td>${r.roi == null ? '—' : pctTxt(Number(r.roi))}</td></tr>`).join('');
  return `<section class="panel"><h3>${esc(title)}</h3>${rows.length ? `<table class="ptable rtable"><thead><tr><th></th><th>Arbs</th><th>Staked</th><th>Profit</th><th>Return</th></tr></thead><tbody>${body}</tbody></table>` : '<p class="note">None yet.</p>'}</section>`;
}
TOOLS.results = {
  title: 'Results', noTabs: true,
  count: () => RS.data ? RS.data.totals.placed || '' : '',
  mount: () => {
    if (!RS.loading) setTimeout(loadResults, 0);
    return `<div class="tool"><p class="note">Your paper trades (fake money) broken down so you can see which apps, pairs, leagues and times actually make money. Arbs returning over 8% are counted apart as suspect: that's almost always a stale price, not a real edge.</p><p><button class="btn ghost" data-t="rrefresh" data-v="1">Refresh</button></p><div id="results"></div></div>`;
  },
  update() {
    document.body.classList.remove('has-detail'); $('#detail').innerHTML = '';
    const el = $('#results');
    if (!el) return;
    if (RS.error) { el.innerHTML = empty('Results unavailable', RS.error); return; }
    const d = RS.data;
    if (!d) { el.innerHTML = '<p class="note">Loading…</p>'; return; }
    if (!d.totals.placed) { el.innerHTML = empty('No paper trades yet', 'Leave run going during games. Every arb it finds is paper-traded and shows up here.'); return; }
    const t = d.totals, c = d.clean, s = d.suspect;
    const tile = (label, value, note, cls = '') => `<div class="tile"><small>${esc(label)}</small><b class="${cls}">${value}</b><span>${esc(note)}</span></div>`;
    el.innerHTML = `<div class="tiles">
      ${tile('Clean profit', money(Number(c.profit), true), `${c.arbs} arbs · ${c.roi == null ? '—' : pctTxt(Number(c.roi))} of ${money(Number(c.staked))} staked`, Number(c.profit) >= 0 ? 'pos' : 'neg')}
      ${tile('Placed', esc(t.placed), `${t.settled} settled · ${t.open} open`)}
      ${tile('Missed', esc(t.missed), 'Price moved before both bets (simulated)')}
      ${tile('Suspect', esc(s.arbs), s.arbs ? `${money(Number(s.profit))} not counted` : 'None: good')}
    </div>
    ${resultsTable('By app (legs)', d.by_app)}${resultsTable('By pair', d.by_pair)}
    ${resultsTable('Pre-game vs in-play', d.by_timing)}${resultsTable('By league', d.by_league)}
    ${resultsTable('By market', d.by_market)}${resultsTable('By hour placed', d.by_hour)}${resultsTable('By day', d.by_day)}`;
  },
};
document.addEventListener('click', e => {
  const t = e.target.closest('[data-t="rrefresh"]');
  if (t) { e.stopPropagation(); loadResults(); }
});
