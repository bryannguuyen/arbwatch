'use strict';
// Runs tools.js + slips.js in a bare context (no browser) and checks the pick'em math.
// Started by tests/test_slips_js.py; plain node, no packages.
const fs = require('fs'), path = require('path'), vm = require('vm'), assert = require('assert');
const web = path.join(__dirname, '..', '..', 'arbwatch', 'web');
const store = {};
const ctx = {
  console, Math, JSON, Number, String, Array, Object, Set, Map, Date, isFinite, Infinity,
  localStorage: {getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); }},
  document: {addEventListener() {}, body: {classList: {add() {}, remove() {}}}},
};
ctx.window = ctx;
vm.createContext(ctx);
for (const f of ['tools.js', 'slips.js']) vm.runInContext(fs.readFileSync(path.join(web, f), 'utf8'), ctx, {filename: f});
const run = src => vm.runInContext(src, ctx);
const close = (a, b, tol, msg) => assert.ok(Math.abs(a - b) <= tol, `${msg}: ${a} vs ${b}`);
const same = (a, b, msg) => assert.deepStrictEqual(JSON.parse(JSON.stringify(a)), b, msg);  // Arrays from the vm context.
const tests = [];
const test = (name, fn) => tests.push([name, fn]);

ctx.LEGS = [
  {p: 0.60, player: 'A', side: 'over', stat: 'points', g: {event_id: 'g1'}},
  {p: 0.59, player: 'A', side: 'under', stat: 'rebounds', g: {event_id: 'g1'}},
  {p: 0.58, player: 'B', side: 'over', stat: 'points', g: {event_id: 'g1'}},
  {p: 0.57, player: 'C', side: 'over', stat: 'points', g: {event_id: 'g2'}},
  {p: 0.56, player: 'D', side: 'under', stat: 'points', g: {event_id: 'g3'}},
  {p: 0.55, player: 'E', side: 'over', stat: 'points', g: {event_id: 'g4'}},
];

test('one pick per player, best slip first', () => {
  const out = run('genSlips(LEGS, 2, [3], {count: 5, perGame: 9, perPick: 9})');
  assert.ok(out.length > 0);
  for (const s of out) assert.strictEqual(new Set(s.legs.map(l => l.player)).size, s.legs.length);
  same(out[0].legs.map(l => l.player), ['A', 'B']);
  close(out[0].ev, 0.60 * 0.58 * 3 - 1, 1e-9, 'power EV');
  for (let i = 1; i < out.length; i++) assert.ok(out[i - 1].ev >= out[i].ev, 'sorted by EV');
});

test('max picks per game', () => {
  const out = run('genSlips(LEGS, 3, [6], {count: 10, perGame: 1, perPick: 9})');
  for (const s of out) assert.strictEqual(new Set(s.legs.map(l => l.g.event_id)).size, s.legs.length);
  same(out[0].legs.map(l => l.player), ['A', 'C', 'D']);
});

test('each pick used in at most perPick slips', () => {
  const out = run('genSlips(LEGS, 2, [3], {count: 10, perGame: 9, perPick: 1})');
  const used = {};
  for (const s of out) for (const l of s.legs) used[l.player + l.stat] = (used[l.player + l.stat] || 0) + 1;
  assert.ok(Object.values(used).every(n => n <= 1), JSON.stringify(used));
  assert.strictEqual(out.length, 3);
});

test('not enough picks gives no slips', () => {
  assert.strictEqual(run('genSlips(LEGS.slice(0, 2), 3, [6], {count: 5, perGame: 9, perPick: 9})').length, 0);
});

test('correlation labels', () => {
  const c = legs => run(`slipCorr(${JSON.stringify(legs)})`);
  const L = (player, side, ev) => ({player, side, g: {event_id: ev}});
  assert.strictEqual(c([L('A', 'over', 'g1'), L('B', 'over', 'g2')]).label, 'Independent');
  assert.strictEqual(c([L('A', 'over', 'g1'), L('B', 'over', 'g1')]).label, 'Stacked');
  assert.strictEqual(c([L('A', 'over', 'g1'), L('B', 'under', 'g1')]).label, 'Hedged');
  const mixed = c([L('A', 'over', 'g1'), L('B', 'over', 'g1'), L('C', 'under', 'g1')]);
  assert.strictEqual(mixed.label, 'Mixed');
  assert.strictEqual(mixed.same, 1); assert.strictEqual(mixed.opposite, 2); assert.strictEqual(mixed.score, -1);
});

test('tracker grades slips and adds up units and ROI', () => {
  const t = run(`trackerSummary([
    {entry: 10, mult: [10, 2, 0.4], ev: 0.1, result: '0'},
    {entry: 10, mult: [10, 2, 0.4], ev: 0.1, result: '1'},
    {entry: 20, mult: [3], ev: 0.05, result: 'lost'},
    {entry: 5, mult: [3], ev: 0.2, result: ''},
  ])`);
  assert.strictEqual(t.graded, 3); assert.strictEqual(t.pending, 1);
  close(t.staked, 40, 1e-9, 'staked'); close(t.returned, 120, 1e-9, 'returned');
  close(t.profit, 80, 1e-9, 'profit'); close(t.roi, 2, 1e-9, 'roi');
  close(t.units, 9 + 1 - 1, 1e-9, 'units (profit per entry)');
  close(t.expected, 10 * 0.1 + 10 * 0.1 + 20 * 0.05, 1e-9, 'expected');
  assert.strictEqual(run(`slipPaid({entry: 10, mult: [6, 1.5], result: '2'})`), 0, 'no payout tier for two misses');
});

test('implied stat mean from a line and over chance', () => {
  close(run('impliedMean("points", 25.5, 0.5)'), 25.5, 1e-6, 'coin flip = line');
  assert.ok(run('impliedMean("points", 25.5, 0.6)') > 25.5);
  assert.ok(run('impliedMean("points", 25.5, 0.4)') < 25.5);
  // Small counts use Poisson: P(X >= 1) = 1 - e^-lambda.
  close(run('impliedMean("blocks", 0.5, 0.6)'), -Math.log(0.4), 1e-4, 'poisson');
  close(run('normInv(0.975)'), 1.959964, 1e-5, 'normInv');
});

test('sportsbook fantasy score vs pick\'em line', () => {
  const row = (stat, line, pOver, quotes = []) => ({
    event_id: 'g1', sport: 'basketball_nba', title: 'X @ Y', market_key: 'player_' + stat, line: `Jo ${line}`,
    fair_probability: pOver == null ? {} : {[`Jo Over ${line}`]: pOver, [`Jo Under ${line}`]: 1 - pOver},
    quotes});
  ctx.ROWS = [row('points', 25.5, 0.5), row('rebounds', 7.5, 0.5), row('assists', 6.5, 0.5), row('points_rebounds', 33.5, 0.5),
    row('fantasy_points', 40.5, null, [{venue: 'prizepicks', outcome: 'Jo Over 40.5', odds: '1.8', role: 'dfs'}])];
  const out = run('fantasyScores(ROWS)');
  assert.strictEqual(out.length, 1);
  const r = out[0];
  close(r.est, 25.5 + 1.2 * 7.5 + 1.5 * 6.5, 1e-6, 'PrizePicks NBA scoring, combos skipped');
  same(r.missing, []);
  assert.strictEqual(r.lines.prizepicks, 40.5);
  same(r.used.sort(), ['assists', 'points', 'rebounds']);
  ctx.ROWS2 = ctx.ROWS.filter(g => g.market_key !== 'player_assists');
  same(run('fantasyScores(ROWS2)')[0].missing, ['assists']);
});

let fail = 0;
for (const [name, fn] of tests) {
  try { fn(); console.log('ok  ', name); } catch (e) { fail++; console.log('FAIL', name, '\n    ', e.message); }
}
console.log(`${tests.length - fail}/${tests.length} passed`);
process.exit(fail ? 1 : 0);
