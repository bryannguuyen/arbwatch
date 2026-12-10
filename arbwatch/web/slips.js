'use strict';
// DGFantasy-style pick'em tools: Slip generator (like its "AI Slip Generator", with a
// performance tracker) and Fantasy scores (sportsbook-implied fantasy score vs the app's line).
// Loaded after tools.js and replica.js; uses their helpers at call time. Read only; places no bets.
// The math below is checked by tests/js/slips_test.js.

// ---------- slip math ----------
// Same-game pairs in a slip. Same side (over+over) tends to move together, opposite sides
// (over+under) tend to pull apart. No player-to-team data, so this is a rough flag, not a model.
function slipCorr(legs) {
  let same = 0, opposite = 0;
  for (let i = 0; i < legs.length; i++) for (let j = i + 1; j < legs.length; j++) {
    if ((legs[i].g?.event_id ?? '') !== (legs[j].g?.event_id ?? '')) continue;
    if (legs[i].side === legs[j].side) same++; else opposite++;
  }
  const label = !same && !opposite ? 'Independent' : !opposite ? 'Stacked' : !same ? 'Hedged' : 'Mixed';
  return {same, opposite, score: same - opposite, label};
}

// Best slips of n picks from legs (sorted by hit chance, highest first). Beam search over
// combinations: one pick per player, at most perGame picks from one game, and each pick in at
// most perPick of the returned slips so the list isn't the same five picks reshuffled.
function genSlips(legs, n, mult, {count = 10, perGame = 1, perPick = 2, beam = 80, pool = 40} = {}) {
  const cand = legs.slice(0, pool);
  if (n < 1 || n > cand.length) return [];
  let partial = [{idx: [], players: new Set(), games: {}, prod: 1}];
  for (let d = 0; d < n; d++) {
    const next = [];
    for (const s of partial) {
      for (let i = s.idx.length ? s.idx[s.idx.length - 1] + 1 : 0; i < cand.length; i++) {
        const l = cand[i], ev = l.g?.event_id ?? '';
        if (s.players.has(l.player) || (s.games[ev] || 0) >= perGame) continue;
        next.push({idx: [...s.idx, i], players: new Set(s.players).add(l.player),
          games: {...s.games, [ev]: (s.games[ev] || 0) + 1}, prod: s.prod * l.p});
      }
    }
    partial = next.sort((a, b) => b.prod - a.prod).slice(0, beam);
  }
  const full = partial.map(s => { const ls = s.idx.map(i => cand[i]); return {idx: s.idx, legs: ls, ev: slipEV(ls.map(l => l.p), mult)}; })
    .sort((a, b) => b.ev - a.ev);
  const used = {}, out = [];
  for (const s of full) {
    if (s.idx.some(i => (used[i] || 0) >= perPick)) continue;
    s.idx.forEach(i => { used[i] = (used[i] || 0) + 1; });
    out.push({legs: s.legs, ev: s.ev, corr: slipCorr(s.legs), dist: hitDist(s.legs.map(l => l.p))});
    if (out.length >= count) break;
  }
  return out;
}

// Saved slip results: '' pending, '0' all hit, '1' one miss, '2' two misses, 'lost'.
function slipPaid(s) {
  if (!s.result) return null;
  if (s.result === 'lost') return 0;
  return s.entry * (s.mult[Number(s.result)] || 0);
}
function trackerSummary(saved) {
  const t = {graded: 0, pending: 0, staked: 0, returned: 0, profit: 0, units: 0, expected: 0, roi: null};
  for (const s of saved) {
    const paid = slipPaid(s);
    if (paid == null) { t.pending++; continue; }
    t.graded++; t.staked += s.entry; t.returned += paid;
    t.units += (paid - s.entry) / s.entry; t.expected += s.entry * s.ev;
  }
  t.profit = t.returned - t.staked;
  t.roi = t.staked ? t.profit / t.staked : null;
  return t;
}

// ---------- fantasy score math ----------
// Inverse standard normal (Acklam's approximation, ~1e-9 relative error).
function normInv(p) {
  const a = [-39.6968302866538, 220.946098424521, -275.928510446969, 138.357751867269, -30.6647980661472, 2.50662827745924];
  const b = [-54.4760987982241, 161.585836858041, -155.698979859887, 66.8013118877197, -13.2806815528857];
  const c = [-0.00778489400243029, -0.322396458041136, -2.40075827716184, -2.54973253934373, 4.37466414146497, 2.93816398269878];
  const d = [0.00778469570904146, 0.32246712907004, 2.445134137143, 3.75440866190742];
  const lo = 0.02425;
  if (p < lo) { const q = Math.sqrt(-2 * Math.log(p)); return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1); }
  if (p > 1 - lo) { const q = Math.sqrt(-2 * Math.log(1 - p)); return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1); }
  const q = p - 0.5, r = q * q;
  return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1);
}
function poissonAtLeast(k, lam) { let term = Math.exp(-lam), below = 0; for (let i = 0; i < k; i++) { below += term; term *= lam / (i + 1); } return 1 - below; }
// Expected stat from a line and the fair chance of the Over. Small counts (line under 3:
// blocks, steals, TDs) use Poisson; the rest use a normal curve with a rough spread.
function impliedMean(stat, line, pOver) {
  const p = Math.min(0.995, Math.max(0.005, pOver));
  if (line < 3) {
    const k = Math.floor(line) + 1;
    let lo = 1e-6, hi = 60;
    for (let i = 0; i < 80; i++) { const mid = (lo + hi) / 2; poissonAtLeast(k, mid) < p ? lo = mid : hi = mid; }
    return (lo + hi) / 2;
  }
  const sd = /yds/.test(stat) ? Math.max(8, 0.4 * line) : Math.max(Math.sqrt(line), 0.25 * line);
  return line + normInv(p) * sd;
}
// PrizePicks fantasy scoring (its NBA and NFL scoring pages, Dec 2026). Combo props are
// skipped so nothing counts twice. core = stats the estimate needs before it means much.
const FSCORING = {
  basketball: {name: 'NBA', anchor: ['points'], core: ['points', 'rebounds', 'assists'],
    w: {points: 1, rebounds: 1.2, assists: 1.5, blocks: 3, steals: 3, turnovers: -1}},
  americanfootball: {name: 'NFL', anchor: ['pass_yds', 'rush_yds', 'reception_yds'], core: [],
    w: {pass_yds: 0.04, pass_tds: 4, pass_interceptions: -1, rush_yds: 0.1, rush_tds: 6, receptions: 1, reception_yds: 0.1, reception_tds: 6}},
};
const scoringFor = sport => FSCORING[String(sport || '').split('_')[0]] || null;
function fantasyScores(all) {
  const by = new Map(), key = g => g.event_id + '|' + playerOf(g);
  const slot = g => { const k = key(g); if (!by.has(k)) by.set(k, {g, player: playerOf(g), sport: g.sport, parts: {}, lines: {}}); return by.get(k); };
  for (const g of all) {
    const sc = scoringFor(g.sport);
    if (!sc || !isProp(g) || /_alternate$/.test(g.market_key)) continue;
    const stat = statOf(g), line = pointOf(g);
    if (line == null) continue;
    if (stat === 'fantasy_points') {
      const r = slot(g);
      for (const q of g.quotes || []) if (['over', 'under'].includes(sideOf(q.outcome))) r.lines[q.venue] = line;
      continue;
    }
    if (!(stat in sc.w)) continue;
    const over = Object.keys(g.fair_probability || {}).find(o => sideOf(o) === 'over');
    const p = over && fairOf(g, over);
    if (!p) continue;
    const r = slot(g);
    if (!r.parts[stat]) { const mean = impliedMean(stat, line, p); r.parts[stat] = {stat, line, p, mean, pts: mean * sc.w[stat]}; }
  }
  const out = [];
  for (const r of by.values()) {
    const sc = scoringFor(r.sport), used = Object.keys(r.parts);
    if (!sc.anchor.some(s => r.parts[s])) continue;
    out.push({...r, est: used.reduce((s, k) => s + r.parts[k].pts, 0), used, missing: sc.core.filter(s => !r.parts[s]), scoring: sc.name});
  }
  return out;
}

// ---------- shared UI state ----------
if (typeof document !== 'undefined' && document.querySelector) {
  const SG = {mode: 'type', count: 10, perGame: 1, perPick: 2, last: []};
  try { Object.assign(SG, JSON.parse(localStorage.getItem('aw-sg') || '{}'), {last: []}); } catch {}
  const saveSG = () => { try { const {last, ...keep} = SG; localStorage.setItem('aw-sg', JSON.stringify(keep)); } catch {} };
  let SAVED = [];
  try { SAVED = JSON.parse(localStorage.getItem('aw-slips') || '[]'); if (!Array.isArray(SAVED)) SAVED = []; } catch {}
  const saveSaved = () => { try { localStorage.setItem('aw-slips', JSON.stringify(SAVED.slice(-500))); } catch {} };
  const FS = {app: 'prizepicks', sport: 'all'};

  const pct = v => (v * 100).toFixed(1) + '%';
  const opt = (k, v, label, on) => `<button class="chip ${on ? 'on' : ''}" data-sg="${k}" data-v="${esc(v)}">${esc(label)}</button>`;
  const corrNote = c => c.label === 'Independent' ? 'No two picks from the same game.'
    : `${c.same} same-game pair${c.same === 1 ? '' : 's'} on the same side, ${c.opposite} on opposite sides. Same side can move together, opposite sides can cancel out.`;
  const slipLeg = l => `<tr><td><b>${esc(l.player)}</b><br><small class="muted">${esc(l.g.title)}</small></td><td class="side-${l.side}">${esc(cap(l.side))} ${esc(l.point ?? '')} ${esc(statName(l.stat))}</td><td><b>${pct(l.p)}</b></td><td class="muted">${esc(l.books.map(v => venue(v).short).join(', '))}${l.check ? ' · check line in app' : ''}</td></tr>`;

  function slipCard(s, i, app, type, mult) {
    const n = s.legs.length;
    return `<article class="card sgen"><div class="roi ${s.ev > 0 ? 'pos' : 'neg'}"><b>${pctTxt(s.ev)}</b><small>profit margin</small></div>
      <div class="ev"><small>${esc(app.name)} · ${esc(type)}-pick · pays ${esc(mult.map(m => m + 'x').join(' / '))}</small>
        <span>${esc(s.corr.label)} <small class="muted">correlation ${s.corr.score > 0 ? '+' : ''}${s.corr.score}</small></span>
        <small class="mk">All ${n} hit ${pct(s.dist[n])}${mult.length > 1 ? ` · one miss ${pct(s.dist[n - 1])}` : ''} · expected profit ${money(F.entry * s.ev, true)} on ${money(F.entry)}. ${esc(corrNote(s.corr))}</small></div>
      <div class="legs"><table class="ptable"><thead><tr><th>Player</th><th>Pick</th><th>Hits</th><th>Fair from</th></tr></thead><tbody>${s.legs.map(slipLeg).join('')}</tbody></table>
      <p><button class="mini" data-sg-save="${i}">Save to tracker</button></p></div></article>`;
  }

  function trackerHTML() {
    if (!SAVED.length) return `<section class="panel"><h3>Tracker</h3><p class="muted">Save a slip after you play it. Mark it once the games end and the tracker adds up units, ROI and how you did against the expected profit.</p></section>`;
    const t = trackerSummary(SAVED);
    const resOpts = s => [['', 'Pending'], ['0', 'All hit'], ...(s.mult.length > 1 ? [['1', '1 miss']] : []), ...(s.mult.length > 2 ? [['2', '2 misses']] : []), ['lost', 'Lost']]
      .map(([v, l]) => `<option value="${v}" ${s.result === v ? 'selected' : ''}>${l}</option>`).join('');
    return `<section class="panel"><h3>Tracker · ${t.graded} graded, ${t.pending} pending</h3>
      <p class="note">Units <b class="${t.units >= 0 ? 'pos' : 'neg'}">${t.units >= 0 ? '+' : ''}${t.units.toFixed(2)}u</b> (1u = that slip's entry) · Profit <b class="${t.profit >= 0 ? 'pos' : 'neg'}">${money(t.profit, true)}</b> on ${money(t.staked)} · ROI <b>${t.roi == null ? '—' : pctTxt(t.roi)}</b> · Expected ${money(t.expected, true)}. A few dozen slips is still mostly luck.</p>
      <table class="ptable"><thead><tr><th>Saved</th><th>Slip</th><th>Picks</th><th>Entry</th><th>Expected</th><th>Result</th><th></th></tr></thead><tbody>
      ${SAVED.slice().reverse().map(s => `<tr><td class="muted">${esc(new Date(s.at).toLocaleDateString())}</td><td>${esc(s.appName)} ${esc(s.type)}-pick</td>
        <td>${s.legs.map(l => `${esc(l.player)} ${esc(cap(l.side))} ${esc(l.point ?? '')} ${esc(statName(l.stat))}`).join('<br>')}</td>
        <td>${money(s.entry)}</td><td>${pctTxt(s.ev)}</td><td><select data-sg-res="${esc(s.id)}" aria-label="Result">${resOpts(s)}</select>${slipPaid(s) == null ? '' : `<br><small class="muted">paid ${money(slipPaid(s))}</small>`}</td>
        <td><button class="mini ghost" data-sg-del="${esc(s.id)}" aria-label="Remove slip">✕</button></td></tr>`).join('')}</tbody></table></section>`;
  }

  TOOLS.slips = {
    title: 'Slip generator', noTabs: false,
    count: all => { const legs = fantasyLegs(all), mult = payouts(F.app, F.slip); return genSlips(legs, slipSize(F.slip), mult, {count: 50, perGame: SG.perGame, perPick: SG.perPick}).filter(s => s.ev > 0).length; },
    mount: () => '<div class="tool" id="slips"></div>',
    update(el, all) {
      document.body.classList.remove('has-detail'); $('#detail').innerHTML = '';
      const app = DFS.find(a => a.key === F.app) || DFS[0], legs = fantasyLegs(all);
      const types = SG.mode === 'all' ? Object.keys(PP) : [F.slip];
      SG.last = types.flatMap(k => genSlips(legs, slipSize(k), payouts(F.app, k), {count: SG.count, perGame: SG.perGame, perPick: SG.perPick})
        .map(s => ({...s, type: k, mult: payouts(F.app, k)}))).sort((a, b) => b.ev - a.ev).slice(0, SG.count);
      const plus = SG.last.filter(s => s.ev > 0).length;
      el.querySelector('#slips').innerHTML = `<p class="note">Builds the best ${esc(app.name)} slips from picks whose fair hit chance (sharp books, cut removed, same line) is highest, then ranks them by profit margin: the average return per $1 entry. One pick per player. Picks are treated as independent; the correlation flag shows same-game pairs that can move together.</p>
        ${appChips()}
        <div class="chips"><small>SHOW</small>${opt('mode', 'type', 'This slip type', SG.mode === 'type')}${opt('mode', 'all', 'Best of every type', SG.mode === 'all')}
          <span class="sep"></span><small>PICKS PER GAME</small>${[1, 2, 9].map(n => opt('perGame', n, n === 9 ? 'Any' : String(n), SG.perGame === n)).join('')}
          <span class="sep"></span><small>SLIPS PER PICK</small>${[1, 2, 3, 99].map(n => opt('perPick', n, n === 99 ? 'Any' : String(n), SG.perPick === n)).join('')}
          <span class="sep"></span><small>HOW MANY</small>${[5, 10, 20].map(n => opt('count', n, String(n), SG.count === n)).join('')}</div>
        <label class="form promo-form"><span>Entry $</span><input id="f-entry" type="number" min="1" step="1" value="${esc(F.entry)}"></label>
        ${!legs.length ? empty('No picks to build from', 'Pick\'em lines come with player props: set extra_markets = "all" under [oddsapi], then Scan now.')
          : !SG.last.length ? empty('Not enough picks', 'Allow more picks per game or slips per pick, or pick a smaller slip.')
          : `<h2 class="t-h">${plus} +EV slip${plus === 1 ? '' : 's'} <small>of ${SG.last.length} built from ${legs.length} picks</small></h2>${SG.last.map((s, i) => slipCard(s, i, app, s.type, s.mult)).join('')}`}
        ${trackerHTML()}`;
    },
  };

  TOOLS.fscores = {
    title: 'Fantasy scores', noTabs: false,
    count: all => fantasyScores(all.filter(g => state.when === 'live' ? g.live : !g.live)).filter(r => r.lines[FS.app] != null).length || null,
    mount: () => '<div class="tool" id="fscores"></div>',
    update(el, all) {
      document.body.classList.remove('has-detail'); $('#detail').innerHTML = '';
      const rows = fantasyScores(all.filter(g => state.when === 'live' ? g.live : !g.live))
        .filter(r => FS.sport === 'all' || r.scoring === FS.sport);
      const app = DFS.find(a => a.key === FS.app) || DFS[0];
      const apps = DFS.filter(a => rows.some(r => r.lines[a.key] != null));
      const edge = r => r.lines[FS.app] == null ? null : r.est - r.lines[FS.app];
      rows.sort((a, b) => (edge(b) == null ? -1 : Math.abs(edge(b))) - (edge(a) == null ? -1 : Math.abs(edge(a))) || b.est - a.est);
      const sports = [...new Set(fantasyScores(all).map(r => r.scoring))];
      const c = (k, v, label, on) => `<button class="chip ${on ? 'on' : ''}" data-fs="${k}" data-v="${esc(v)}">${label}</button>`;
      el.querySelector('#fscores').innerHTML = `<p class="note">Turns each player's sportsbook prop lines into an expected fantasy score with PrizePicks scoring (NBA: points 1, rebounds 1.2, assists 1.5, blocks and steals 3, turnovers −1; NFL: 0.04 per pass yard, 4 per pass TD, 6 per rush or catch TD, 0.1 per rush or catch yard, 1 per catch, −1 per INT), then compares it with the app's Fantasy Score line. It's an estimate: missing props pull it down, and the spread of each stat is a rough guess.</p>
        <div class="chips">${c('sport', 'all', 'All', FS.sport === 'all')}${sports.map(s => c('sport', s, esc(s), FS.sport === s)).join('')}
          <span class="sep"></span><small>COMPARE WITH</small>${DFS.map(a => c('app', a.key, `${chip(a.key)} ${esc(a.name)}`, FS.app === a.key)).join('')}</div>
        ${!rows.length ? empty('No fantasy estimates yet', 'This needs player props from sharp books (points, rebounds, assists, or yards): set extra_markets = "all" under [oddsapi], then Scan now.')
          : `${apps.some(a => a.key === FS.app) ? '' : `<p class="note warn">No ${esc(app.name)} Fantasy Score lines in the last scan, so there's nothing to compare yet. The estimates still show.</p>`}
          <table class="ptable"><thead><tr><th>Player</th><th>Books say</th>${apps.map(a => `<th>${esc(a.name)}</th>`).join('')}<th>Edge vs ${esc(app.name)}</th><th>Built from</th></tr></thead><tbody>
          ${rows.slice(0, 150).map(r => { const e = edge(r); return `<tr><td><b>${esc(r.player)}</b><br><small class="muted">${esc(r.g.title)} · ${esc(when(r.g.commence_at))}</small></td>
            <td><b>${r.est.toFixed(1)}</b></td>${apps.map(a => `<td>${r.lines[a.key] ?? '—'}</td>`).join('')}
            <td class="${e == null ? 'muted' : e > 0 ? 'pos' : 'neg'}">${e == null ? '—' : `${e > 0 ? 'Over' : 'Under'} by ${Math.abs(e).toFixed(1)}`}</td>
            <td class="muted">${r.used.map(s => `${esc(statName(s))} ${esc(r.parts[s].line)}`).join(', ')}${r.missing.length ? `<br><span class="warn">no ${esc(r.missing.map(statName).join(', '))} line, estimate runs low</span>` : ''}</td></tr>`; }).join('')}</tbody></table>`}`;
    },
  };

  document.addEventListener('click', e => {
    const t = e.target.closest?.('[data-sg],[data-sg-save],[data-sg-del],[data-fs]');
    if (!t) return;
    e.stopPropagation();
    if (t.dataset.sg) { SG[t.dataset.sg] = t.dataset.sg === 'mode' ? t.dataset.v : Number(t.dataset.v); saveSG(); }
    else if (t.dataset.sgSave != null) {
      const s = SG.last[Number(t.dataset.sgSave)], app = DFS.find(a => a.key === F.app) || DFS[0];
      if (!s) return;
      SAVED.push({id: Date.now().toString(36) + Math.random().toString(36).slice(2, 6), at: Date.now(), app: app.key, appName: app.name, type: s.type,
        entry: Number(F.entry) || 10, mult: s.mult, ev: s.ev, result: '',
        legs: s.legs.map(l => ({player: l.player, stat: l.stat, side: l.side, point: l.point, p: l.p, title: l.g.title, start: l.g.commence_at}))});
      saveSaved(); toast('Saved to the tracker');
    } else if (t.dataset.sgDel) { SAVED = SAVED.filter(s => s.id !== t.dataset.sgDel); saveSaved(); }
    else if (t.dataset.fs) { FS[t.dataset.fs] = t.dataset.v; }
    renderList();
  }, true);
  document.addEventListener('change', e => {
    const id = e.target.dataset?.sgRes;
    if (id == null) return;
    const s = SAVED.find(x => x.id === id);
    if (s) { s.result = e.target.value; saveSaved(); renderList(); }
  });
}
