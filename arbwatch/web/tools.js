'use strict';
// Extra board tools (OddsJam-style): +EV panel, middles, promo converter, calculators.
// Loaded before board.js; uses its helpers at call time. Read only; places no bets.
window.TOOLS = {};
const T = {sport: 'all', side: 'both', longshots: false, player: null, stat: 'all', open: {}, books: null};
try { T.books = JSON.parse(localStorage.getItem('aw-books') || 'null'); } catch {}
const BET = ['kalshi', 'polymarket_us', 'novig', 'prophetx'];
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
   <section class="panel"><h3>Arb / hedge (2 sides)</h3><div class="form">${field('c-x', 'Side A odds', '+105')}${field('c-y', 'Side B odds', '+102')}${field('c-t', 'Total stake $', '100')}</div><div class="out" id="o-arb"></div></section>
   <section class="panel"><h3>Odds converter</h3><div class="form">${field('c-conv', 'Odds (+150, -120, 2.5)', '+150')}</div><div class="out" id="o-conv"></div></section>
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
    const x = parseOdds(v('c-x')), y = parseOdds(v('c-y')), tot = num('c-t');
    if (x && y && tot > 0) {
      const imp = 1 / x + 1 / y, sx = tot / (x * imp), sy = tot / (y * imp), ret = tot / imp;
      put('o-arb', `Stake A <b>${money(sx)}</b> · B <b>${money(sy)}</b> · either way returns ${money(ret)} (<b class="${ret > tot ? 'pos' : 'neg'}">${money(ret - tot, true)}</b>, ${pctTxt(1 / imp - 1)})${ret > tot ? ' · arb!' : ''}`);
    } else put('o-arb', 'Enter both prices and a stake.');
    const c = parseOdds(v('c-conv'));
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
  if (e.target.closest?.('.calcs')) TOOLS.calc.update();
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
