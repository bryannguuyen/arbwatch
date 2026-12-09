'use strict';
const $ = (s, root = document) => root.querySelector(s);
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const usd = v => v == null ? '—' : Number(v).toLocaleString('en-US', {style:'currency',currency:'USD',minimumFractionDigits:2,maximumFractionDigits:2});
const price = v => v == null ? '—' : `${(Number(v)*100).toLocaleString('en-US',{maximumFractionDigits:2})}¢`;
const date = v => v == null ? '—' : new Date(typeof v === 'number' ? v*1000 : v).toLocaleString([], {month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});
const age = v => v == null ? 'unknown' : v < 0 ? 'clock error' : v < 60 ? `${Math.floor(v)}s` : v < 3600 ? `${Math.floor(v/60)}m` : `${Math.floor(v/3600)}h`;
const venue = v => ({kalshi:'Kalshi',polymarket_us:'Polymarket US',novig:'Novig'}[v] || v);
const tag = (label, type='') => `<span class="tag ${esc(type)}">${esc(label)}</span>`;
const reasonNames = {snapshot_time_skew:'Quotes too far apart',polymarket_us_snapshot_stale:'Polymarket quote cached / stale',kalshi_snapshot_stale:'Kalshi quote stale',polymarket_us_cache_age_missing:'Cache age not verified',independent_fair_price_settlement:'Exceptional settlement differs',account_fee_profile_unconfirmed:'Account fee profile unconfirmed',rules_changed_or_unreviewed:'Rules require review',game_start_too_close:'Too close to game start',discovery_unavailable:'Market discovery unavailable',fee_schedule_unknown:'Fee schedule unavailable',catalog_stale:'Market catalog is stale',fee_ceiling_or_price_grid_unverified:'Fees or price grid unverified'};
const human = s => reasonNames[s] || s.replaceAll('_',' ');
const state = {page:'overview',overview:null,reports:null,history:null,journal:[],journalArchived:false,historyMode:'alerts',filter:'conditional',query:'',index:0,days:7,csrf:'',busy:false,request:0};
const pages = {
 overview:['YOUR MARKET PULSE','Market overview','A clear view of your scanner, signals, and results.'],
 opportunities:['WATCHLIST & SIGNALS','Opportunities','Reviewed pairs, conservative costs, and a second price check.'],
 history:['THE FULL PICTURE','History','Revisit recorded opportunities and the scans behind them.'],
 reports:['MEASURE THE EDGE','Performance reports','See what qualifies, what gets rejected, and what survives.'],
 journal:['YOUR EXECUTION RECORD','Trade journal','Track entered fills and results separately from market estimates.'],
 settings:['MONITOR CONFIGURATION','Monitor settings','The operating limits and data policy used by your local tracker.']
};
async function api(path, body) {
 if(body!==undefined){const session=await fetch('/api/session',{cache:'no-store'});if(!session.ok)throw new Error('Unable to connect to local journal');state.csrf=(await session.json()).csrf;}
 const response = await fetch(path, body === undefined ? {cache:'no-store'} : {method:'POST',headers:{'Content-Type':'application/json','X-Arbwatch-CSRF':state.csrf},body:JSON.stringify(body)});
 const value = await response.json();
 if (!response.ok) throw new Error(value.error || 'Unable to load local data');
 return value;
}
function safeURL(value) { try { const u=new URL(value); return u.protocol==='https:' && ['kalshi.com','polymarket.us','novig.com'].includes(u.hostname) && !u.username && !u.password ? esc(u.href) : ''; } catch { return ''; } }
function link(url, label) { const value=safeURL(url); return value ? `<a class="button small" target="_blank" rel="noopener noreferrer" href="${value}">${esc(label)} ↗</a>` : ''; }
function empty(title, message, symbol='◫') { return `<div class="empty"><div class="empty-symbol">${symbol}</div><h3>${esc(title)}</h3><p>${esc(message)}</p></div>`; }
function stat(label,value,note,symbol='',positive=false) { return `<div class="stat"><div class="stat-label">${esc(label)}<span class="stat-symbol">${symbol}</span></div><div class="stat-value">${value}</div><div class="stat-note ${positive?'positive':''}">${esc(note)}</div></div>`; }
function panel(title,subtitle,content,action='') { return `<section class="panel"><div class="panel-head"><div><h3>${esc(title)}</h3>${subtitle?`<p>${esc(subtitle)}</p>`:''}</div>${action}</div>${content}</section>`; }
function chart(rows) {
 if (!rows.length) return empty('Your history starts here','Scan history will build as the background tracker runs. No past performance has been invented.','▥');
 const values=rows.slice(-24), max=Math.max(1,...values.map(r=>Number(r.games))), width=610, height=150, pad=28, step=(width-pad*2)/Math.max(values.length,6), bw=Math.min(21,step*.58);
 let svg=`<svg class="chart" viewBox="0 0 610 180" role="img" aria-label="Average tracked games and qualified pairs per recorded hour">`;
 for(let i=0;i<=3;i++){let y=15+i*45;svg+=`<line x1="28" y1="${y}" x2="598" y2="${y}" stroke="#edf0e9" stroke-dasharray="3 4"/><text x="1" y="${y+3}">${Math.round(max*(3-i)/3)}</text>`;}
 values.forEach((r,i)=>{let x=pad+i*step+step/2, h=Number(r.games)/max*135, f=Number(r.eligible)/max*135;svg+=`<rect x="${x-bw/2}" y="${150-h}" width="${bw}" height="${h}" rx="3" fill="#e5eae1"/><rect x="${x-bw/2}" y="${150-f}" width="${bw}" height="${f}" rx="3" fill="#adcd7a"/>`;if(i===0||i===values.length-1||i%4===0)svg+=`<text text-anchor="middle" x="${x}" y="174">${esc(new Date(r.at*1000).toLocaleTimeString([],{hour:'2-digit',hour12:false}))}:00</text>`;});
 return svg+'</svg>';
}
function marketsTable(games,limit=100) {
 if (!games.length) return empty('No games in the current window','The scanner discovers upcoming NBA, NHL and NFL winner markets automatically. Check feed status if the watchlist remains empty.');
 return `<div class="table-wrap"><table><thead><tr><th>MATCHUP</th><th>YES · KALSHI</th><th>NO · POLYMARKET</th><th>SCAN RESULT</th><th class="right">DETAILS</th></tr></thead><tbody>${games.slice(0,limit).map(g=>{
 const k=g.quotes?.kalshi?.asks?.yes,p=g.quotes?.polymarket_us?.asks?.no;
 const blockers=g.alert_blockers||[], label=state.overview.stale?'Stale snapshot':blockers.length?'Data blocked':g.preliminary_opportunities?'Needs recheck':'No qualifying spread';
 return `<tr><td><span class="game-title">${esc(g.yes_team)} <span class="muted">vs</span> ${esc(g.no_team)}</span><span class="game-sub">${esc(String(g.key||"").split(":")[0].toUpperCase()||"NBA")} · ${date(g.start_at)}</span></td><td class="mono">${price(k?.price)}<span class="game-sub">${k?.quantity?.toLocaleString()??'—'} shown</span></td><td class="mono">${price(p?.price)}<span class="game-sub">${p?.quantity?.toLocaleString()??'—'} shown</span></td><td>${tag(label,blockers.length||state.overview.stale?'amber':g.preliminary_opportunities?'green':'')}<span class="game-sub">${esc(blockers.length?human(blockers[0]):'Passed data checks at scan time')}</span></td><td class="right"><button class="table-action" data-game="${esc(g.key)}" aria-label="View ${esc(g.title)}">↗</button></td></tr>`;
 }).join('')}</tbody></table></div>`;
}
function renderOverview(){
 const o=state.overview,s=o.status,r=o.report,games=r.games||[], online=!o.stale&&['ok','idle','degraded'].includes(s.state), qualifying=s.eligible_games_at_evaluation||0;
 const feedHTML=['kalshi','polymarket_us'].map(v=>{const count=games.filter(g=>g.quotes?.[v]).length;return `<div class="feed"><span class="venue-icon ${v==='polymarket_us'?'poly':''}">${v==='kalshi'?'K':'P'}</span><div class="feed-text"><b>${venue(v)}</b><small>${count} market books received</small></div><span class="feed-status"><span class="status-dot ${online&&count?'good':'bad'}"></span>${online&&count?'Connected':'Unavailable'}</span></div>`;}).join('');
 const blockers=Object.entries(r.alert_blockers||{}).sort((a,b)=>b[1]-a[1]);
 return `<div class="stats">${stat('Games tracked',esc(s.matched_games??0),`${s.markets_received||0} venue books · pregame`,'◫')}${stat('Qualified at scan',`${qualifying} <small>/ ${s.matched_games||0}</small>`,'Passed data checks; profit checked separately','◎')}${stat('Delivered alerts',o.delivered_alerts,'Conditional opportunities · retained history','↗')}${stat('Recorded realized P&L',usd(o.journal.realized_pnl),o.journal.closed_actual?`${o.journal.closed_actual} closed manual entries`:'No closed actual fills recorded','∑',o.journal.realized_pnl!=null&&Number(o.journal.realized_pnl)>=0)}</div>
 <div class="dashboard-grid">${panel('Scan coverage','Recorded hourly averages · last 24 recorded hours',`<div class="panel-body">${chart(state.reports?.trend||[])}<div class="chart-caption"><span>Each bar is an observed hour</span><div class="legend"><span><i></i>Tracked</span><span><i class="fresh"></i>Qualified</span></div></div></div><div class="panel-foot"><span>${o.history_started_at?'History since '+date(o.history_started_at):'Recording begins with the updated scanner'}</span><a href="#reports">View report ↗</a></div>`,tag('RECORDED DATA'))}
 ${panel('Feed health','Current connection and data quality',`<div class="panel-body">${feedHTML}<div class="health-note"><span>ⓘ</span><span>${esc(blockers.length?human(blockers[0][0])+` affects ${blockers[0][1]} pairs in the latest scan.`:'Connected feeds do not guarantee a qualifying opportunity.')} Cached quotes are excluded from alerts.</span></div></div><div class="panel-foot"><span>Cycle ${Number(s.cycle_seconds||0).toFixed(1)}s + ${o.settings.poll_seconds}s pause</span><span>${online?'Scanning':'Check tracker'}</span></div>`)}</div>
 ${panel('Market watchlist','Snapshot prices for one direction · open details for both directions',marketsTable(games,6),`<a class="text-button" href="#opportunities">All ${games.length} games ↗</a>`)}
 <div class="report-note">Conditional opportunities assume both legs fill within limits and the game settles normally. Quote estimates and manual journal results are kept separate.</div>`;
}
function renderOpportunities(){
 const o=state.overview, games=o.report.games||[];
 const opportunities=games.flatMap(g=>g.conditional_opportunities||[]);
 const active=opportunities.filter(p=>p.expires_at>o.now&&!o.stale);
 const recent=o.recent_opportunities||[];
 return `<div class="notice">${active.length?`${active.length} preliminary opportunity at the last scan; notification requires a successful recheck.`:'No currently fresh preliminary opportunities.'} Only confirmed opportunities can trigger ntfy. Prices can change before either leg fills.</div>
 ${active.length?`<div class="cards">${active.map(p=>`<section class="panel opportunity"><div class="opportunity-top">${tag('PRELIMINARY','amber')}<span class="mono">${p.quantity} pairs</span></div><h2>${esc(p.title)}</h2><p>Profit if both legs fill and the game settles normally</p><div class="profit">${usd(p.conditional_profit)}</div><div class="opportunity-bottom"><span class="muted">Max cost ${usd(p.total_cost)}</span><button class="button small" data-payload="${esc(p.settlement_group)}">View pair ↗</button></div></section>`).join('')}</div><br>`:''}
 ${recent.length?`<h3 class="subheading">Recently confirmed</h3><div class="cards">${recent.map(row=>{const p=row.payload,fresh=p.expires_at>o.now&&!o.stale;return `<section class="panel opportunity"><div class="opportunity-top">${tag(fresh?'RECHECKED QUOTE':'EXPIRED QUOTE',fresh?'green':'')}<span class="mono">${p.quantity} pairs</span></div><h2>${esc(p.title)}</h2><p>Conditional profit at ${date(row.at)}</p><div class="profit">${usd(p.conditional_profit)}</div><div class="opportunity-bottom"><span class="muted">Max cost ${usd(p.total_cost)}</span><button class="button small" data-record="${row.id}" data-sample="false">Details & links ↗</button></div></section>`;}).join('')}</div><br>`:''}
 ${panel('Tracked matchups','Quotes below are snapshots, not orders or guaranteed available prices.',marketsTable(games),tag('NBA · PREGAME'))}`;
}
function historyRows(){
 const h=state.history;if(!h)return '<div class="loading">Loading records…</div>';
 const samples=state.historyMode==='scans';
 const rows=h.items.map(row=>{const p=row.payload;const conditional=p.kind==='CONDITIONAL_OPPORTUNITY';const best=samples?[...(p.comparisons||[])].filter(c=>c.estimated_net_if_normal_settlement!=null).sort((a,b)=>Number(b.estimated_net_if_normal_settlement)-Number(a.estimated_net_if_normal_settlement))[0]:null;
 const value=samples?best?.estimated_net_if_normal_settlement:p.conditional_profit;
 return `<tr><td><span class="game-title">${esc(p.title||p.settlement_group)}</span><span class="game-sub">${date(row.at)}</span></td><td>${tag(samples?'SCAN SAMPLE':conditional?'CONDITIONAL':'SIMULATION',samples?'':conditional?'green':'blue')}</td><td class="mono">${samples?(best?.quantity??'—'):p.quantity}</td><td class="mono ${Number(value)>0?'positive':'muted'}">${usd(value)}<span class="game-sub">${samples?'Research estimate':'At recorded time'}</span></td><td>${samples?tag(p.alert_blockers.length?'Data blocked':'Data checks passed',p.alert_blockers.length?'amber':'green'):tag(row.delivery.replaceAll('_',' '),row.delivery==='sent'?'green':'')}<span class="game-sub">${samples?esc(p.alert_blockers[0]?human(p.alert_blockers[0]):'Price threshold checked separately'):'Historical · recheck current market'}</span></td><td class="right"><button class="table-action" data-record="${row.id}" data-sample="${samples}" aria-label="Open record ${row.id}">↗</button></td></tr>`;
 }).join('');
 const table=rows?`<div class="table-wrap"><table><thead><tr><th>GAME / TIME</th><th>TYPE</th><th>PAIRS</th><th>ESTIMATED PROFIT</th><th>RESULT</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`:empty(samples?'Scan history is collecting':'No matching opportunities yet',samples?'A detailed market sample is saved about once a minute while the tracker runs.':'Qualified opportunities will appear here when recorded. Simulation records are available in the type filter.','◷');
 return panel(samples?'Market scan samples':'Recorded opportunities',samples?'Minute samples · up to 7 days / 50,000 rows':'Notifications and recorded candidate events · retained for 30 days',table+`<div class="pagination"><span>${h.total.toLocaleString()} records · page ${h.page+1} of ${h.pages}</span><div class="actions"><button class="button small" data-action="prev" ${h.page===0?'disabled':''}>← Previous</button><button class="button small" data-action="next" ${h.page+1>=h.pages?'disabled':''}>Next →</button></div></div>`);
}
function renderReports(){
 const r=state.reports;if(!r)return '<div class="loading">Loading reports…</div>';
 const total=r.daily.reduce((a,d)=>({scans:a.scans+d.scans,evaluations:a.evaluations+d.evaluations,eligible:a.eligible+d.eligible}),{scans:0,evaluations:0,eligible:0});
 const recorded=r.alerts.reduce((a,d)=>a+d.recorded,0), delivered=r.alerts.reduce((a,d)=>a+d.delivered,0);
 const reasons=Object.entries(r.blockers),max=Math.max(1,...reasons.map(([,n])=>n));
 const breakdown=reasons.length?`<div class="panel-body"><div class="breakdown">${reasons.slice(0,7).map(([key,count])=>`<div class="reason"><span>${esc(human(key))}</span><span class="mono">${count.toLocaleString()}</span><div class="reason-bar"><svg viewBox="0 0 100 5" preserveAspectRatio="none"><rect width="${count/max*100}" height="5" rx="2" fill="#b4c794"/></svg></div></div>`).join('')}</div><p class="report-note">Counts are game evaluations, not unique games. One evaluation can have several blockers.</p></div>`:empty('No rejection history yet','Reasons appear after the scanner records its first cycles.');
 const survival=[5,15,30].map(target=>{const checks=r.followups.filter(f=>f.target_seconds===target), available=checks.find(f=>f.result==='available')?.count||0, faded=checks.find(f=>f.result==='faded')?.count||0, unknown=checks.find(f=>f.result==='unknown')?.count||0, measured=available+faded;return `<tr><td class="mono">After ${target}s</td><td class="mono">${measured?Math.round(available/measured*100)+'%':'—'}</td><td>${available} / ${measured}</td><td class="muted">${unknown}</td></tr>`;}).join('');
 const daily=r.daily.map(d=>{let a=r.alerts.find(a=>a.day===d.day)||{};return `<tr><td class="mono">${esc(d.day)}</td><td>${d.scans.toLocaleString()}</td><td>${d.evaluations.toLocaleString()}</td><td>${d.evaluations?(d.eligible/d.evaluations*100).toFixed(1)+'%':'—'}</td><td>${a.recorded||0}</td><td>${a.delivered||0}</td><td class="mono">${Number(d.duration||0).toFixed(1)}s</td></tr>`;}).join('');
 return `<div class="stats report-stats">${stat('Completed scans',total.scans.toLocaleString(),`Last ${r.days} days · recorded cycles`,'▥')}${stat('Data qualification rate',total.evaluations?(total.eligible/total.evaluations*100).toFixed(1)+'%':'—',`${total.eligible.toLocaleString()} of ${total.evaluations.toLocaleString()} game evaluations`,'◎')}${stat('Recorded opportunities',recorded,`${delivered} notifications accepted by ntfy`,'↗')}</div>
 <div class="dashboard-grid report-grid">${panel('Why comparisons are blocked','Data and rule checks, before profit qualification',breakdown)}${panel('Does the opportunity survive?','Original quantity · sampled prices and conservative fees',`<div class="table-wrap"><table><thead><tr><th>CHECK</th><th>AVAILABLE</th><th>MEASURED</th><th>UNKNOWN</th></tr></thead><tbody>${survival}</tbody></table></div><div class="panel-body"><p class="report-note">${esc(r.sampling_note)} Unknown checks are excluded from percentages. No percentage is shown without measured follow-ups.</p></div>`)}</div>
 ${panel('Daily activity','UTC calendar days · partial days include only recorded scans',daily?`<div class="table-wrap"><table><thead><tr><th>DAY (UTC)</th><th>SCANS</th><th>GAME CHECKS</th><th>QUALIFIED DATA</th><th>OPPORTUNITIES</th><th>DELIVERED</th><th>AVG CYCLE</th></tr></thead><tbody>${daily}</tbody></table></div>`:empty('No daily report yet','Reports will accumulate automatically while the updated tracker runs.'))}`;
}
function renderJournal(){
 const entries=state.journal, summary=state.overview.journal;
 const table=entries.length?`<div class="table-wrap"><table><thead><tr><th>POSITION</th><th>TYPE / STATE</th><th>ENTRY COST</th><th>REALIZED P&L</th><th>UNMATCHED QTY</th><th class="right">ACTIONS</th></tr></thead><tbody>${entries.map(e=>`<tr><td><span class="game-title">${esc(e.payload.title)}</span><span class="game-sub">${date(e.payload.opened_at)}</span></td><td>${tag(e.payload.kind==='actual'?'MANUAL FILLS':'SIMULATION',e.payload.kind==='actual'?'':'blue')} <span class="game-sub">${esc(e.payload.status)}</span></td><td class="mono">${usd(e.entry_cost)}</td><td class="mono ${Number(e.realized_pnl)<0?'negative':'positive'}">${usd(e.realized_pnl)}</td><td class="mono">${esc(e.unmatched_quantity)}</td><td class="right">${state.journalArchived?`<button class="text-button" data-undo="${e.id}">Restore</button>`:`<button class="text-button" data-edit="${e.id}">Edit</button> <button class="text-button" data-archive="${e.id}">Archive</button>`}</td></tr>`).join('')}</tbody></table></div>`:empty(state.journalArchived?'No archived entries':'Start with your first filled position',state.journalArchived?'Archived entries stay on this Mac and can be restored here.':'Add actual fills from your exchange accounts, or a clearly labeled simulation. Nothing is imported or traded automatically.','▤');
 return `<div class="stats report-stats">${stat('Recorded realized P&L',usd(summary.realized_pnl),'Closed actual entries · after entered fees','∑',summary.realized_pnl!=null&&Number(summary.realized_pnl)>=0)}${stat('Open actual positions',summary.open_actual,'Manual entries still open','◫')}${stat('Closed actual positions',summary.closed_actual,'Simulation results excluded','✓')}</div><div class="notice">Journal entries are self-reported and are not reconciled against exchange accounts. Open positions have no realized P&L. Unequal quantities may mean unmatched exposure.</div>${panel(state.journalArchived?'Archived entries':'Your entries','Edits are retained locally. Archived entries can be restored from the Archived tab.',table)}`;
}
function renderSettings(){const s=state.overview.settings,l=s.limits,live=s.live;
 const rows=items=>`<div class="settings-list">${items.map(([a,b])=>`<div class="setting-row"><span>${esc(a)}</span><strong>${esc(b)}</strong></div>`).join('')}</div>`;
 return `<div class="notice">Settings are read-only here. Changes to the runtime configuration take effect after restarting the relevant service.</div><div class="settings-blocks">${panel('Tracking & alerts','Current runtime configuration',rows([['Data source',s.source==='live'?'Public REST polling':s.source],['Role',s.role],['Alert policy',live.alert_policy],['Account fees',live.fee_profile.replaceAll('_',' ')],['Notifications',s.notifications_configured?'Configured':'Not configured'],['Order submission','Not implemented']]))}${panel('Opportunity limits','Per opportunity; no shared bankroll reservation',rows([['Maximum pairs',l.max_contracts],['Maximum all-in cost',usd(l.max_cost)],['Minimum conditional profit',usd(l.min_profit)],['Minimum ROI',Number(l.min_roi)*100+'%'],['Maximum quote age',l.max_age_seconds+' seconds'],['Maximum quote skew',l.max_skew_seconds+' seconds']]))}${panel('Watchlist','NBA pregame full-game winners',rows([['Discovery interval',live.discovery_seconds+' seconds'],['Look-ahead',live.horizon_hours+' hours'],['Maximum games',live.max_games],['Pregame alert cutoff',live.min_seconds_to_start+' seconds'],['Pause after scan',s.poll_seconds+' seconds']]))}${panel('Local data','History starts when the updated scanner records it',rows([['Scan and alert history','30 days'],['Detailed market samples','7 days, capped at 50,000 rows'],['Journal','Retained until archived'],['Dashboard access','This Mac only'],['Version',state.overview.version]]))}</div>`;}
function render(){
 if(!state.overview)return;
 const renderers={overview:renderOverview,opportunities:renderOpportunities,history:historyRows,reports:renderReports,journal:renderJournal,settings:renderSettings};
 $('#content').innerHTML=renderers[state.page]();
 const o=state.overview, s=o.status, good=!o.stale&&['ok','idle'].includes(s.state);
 $('#side-status').textContent=o.stale?(s.state==='stopped'?'Tracker stopped':'Heartbeat stale'):s.state==='ok'?'Tracker online':s.state==='idle'?'Waiting for games':'Feed degraded';
 $('#side-dot').className='status-dot '+(good?'good':'bad');$('#nav-count').textContent=s.confirmed_opportunities||0;
 $('#top-time').textContent=new Date().toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'});
 $('.transport').textContent=o.settings.source==='live'?'PUBLIC POLLING':o.settings.source==='demo'?'SIMULATION':'SUPPLIED SNAPSHOTS';
 $('#footer-update').textContent=`Tracker update ${age(o.heartbeat_age_seconds)} ago · refreshed ${new Date().toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',second:'2-digit'})}`;
 $('#connection-banner').classList.toggle('hidden',!o.stale&&s.history_recording!==false);
 $('#connection-banner').textContent=o.stale?'The tracker heartbeat is missing or stale. Displayed prices are historical; the dashboard can stay open while the tracker is stopped.':s.history_recording===false?'History recording is unavailable. Scanning may continue, but the stored reports can have gaps.':'';
}
function setupActions(){
 let html='';
 if(state.page==='overview')html='<a class="button" href="#reports">▥ View reports</a>';
 if(state.page==='opportunities')html='<a class="button" href="#history">◷ Opportunity history</a>';
 if(state.page==='history')html=`<div class="page-controls"><div class="tabs"><button data-mode="alerts" class="${state.historyMode==='alerts'?'selected':''}">Opportunities</button><button data-mode="scans" class="${state.historyMode==='scans'?'selected':''}">Scans</button></div><input id="history-search" aria-label="Search history" placeholder="Search a matchup…" value="${esc(state.query)}">${state.historyMode==='alerts'?`<select id="history-filter" aria-label="Record type"><option value="conditional" ${state.filter==='conditional'?'selected':''}>Conditional only</option><option value="simulation" ${state.filter==='simulation'?'selected':''}>Simulation only</option><option value="all" ${state.filter==='all'?'selected':''}>All types</option></select>`:''}</div>`;
 if(state.page==='reports')html=`<div class="actions"><select id="report-days" aria-label="Report period" class="button">${[1,7,30].map(n=>`<option value="${n}" ${state.days===n?'selected':''}>Last ${n} ${n===1?'day':'days'}</option>`).join('')}</select><a class="button" id="export-link" href="/api/export?days=${state.days}" download>↓ Export CSV</a></div>`;
 if(state.page==='journal')html=`<div class="actions"><div class="tabs"><button data-journal-view="active" class="${!state.journalArchived?'selected':''}">Active</button><button data-journal-view="archived" class="${state.journalArchived?'selected':''}">Archived</button></div><button class="button primary" data-action="add-journal">+ Record fills</button></div>`;
 $('#page-actions').innerHTML=html;
}
async function loadPage(){
 const request=++state.request, page=state.page;
 try {
  const promises=[api('/api/overview')];
  if(['overview','reports'].includes(page))promises.push(api('/api/reports?days='+(page==='overview'?1:state.days)));
  if(page==='history')promises.push(api(`/api/${state.historyMode==='scans'?'samples':'history'}?page=${state.index}&kind=${state.filter}&q=${encodeURIComponent(state.query)}`));
  if(page==='journal')promises.push(api('/api/journal?archived='+(state.journalArchived?1:0)));
  const data=await Promise.all(promises);if(request!==state.request)return;
  state.overview=data[0];if(['overview','reports'].includes(page))state.reports=data[1];
  if(page==='history')state.history=data[1];if(page==='journal')state.journal=data[1].items;
  render();
 }catch(error){if(request!==state.request)return;$('#connection-banner').classList.remove('hidden');$('#connection-banner').textContent='Dashboard connection unavailable. '+error.message;$('#side-status').textContent='Disconnected';$('#side-dot').className='status-dot bad';if(!state.overview)$('#content').innerHTML=empty('Cannot reach the local dashboard','The dashboard service may be restarting. This page will retry automatically.');}
}
function navigate(){
 const requested=location.hash.slice(1)||'overview';state.page=pages[requested]?requested:'overview';
 const [eyebrow,title,description]=pages[state.page];$('#eyebrow').textContent=eyebrow;$('#page-title').textContent=title;$('#page-description').textContent=description;
 $('#breadcrumb').textContent=state.page==='journal'?'Trade journal':state.page[0].toUpperCase()+state.page.slice(1);
 document.querySelectorAll('[data-page]').forEach(a=>{const active=a.dataset.page===state.page;a.classList.toggle('active',active);if(active)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');});
 setupActions();$('#content').innerHTML='<div class="loading">Loading your workspace…</div>';loadPage();
}
function showDetail(html){$('#detail-content').innerHTML=html;if(!$('#detail-dialog').open)$('#detail-dialog').showModal();}
function showGame(g,recordedAt){
 const now=state.overview.now;
 const legs=['kalshi','polymarket_us'].map(v=>{const q=g.quotes?.[v], asks=q?.asks||{};return `<div class="detail-leg"><div><h3>${venue(v)}</h3><p>YES ${esc(g.yes_team)} ${price(asks.yes?.price)} · NO ${esc(g.yes_team)} ${price(asks.no?.price)}</p><p>Snapshot age now: ${age(q?.freshness?.snapshot_at==null?null:now-q.freshness.snapshot_at)} · source ${esc(q?.timestamp_basis||'unavailable')}</p></div><div class="actions">${link(asks.yes?.url,'YES market')}${link(asks.no?.url,'NO market')}</div></div>`;}).join('');
 const nv=g.novig,novigLeg=nv?.matched?`<div class="detail-leg"><div><h3>Novig ${nv.alert_eligible?tag('ALERTS ON','green'):tag('NO ALERTS','amber')}</h3><p>YES ${esc(g.yes_team)} ${price(nv.asks?.yes?.price)} · NO ${esc(g.yes_team)} ${price(nv.asks?.no?.price)}</p><p>Voids at ${esc(nv.voids||'unknown')} (fair value, not a refund).${(nv.alert_blockers||[]).length?' Blocked: '+nv.alert_blockers.slice(0,3).map(b=>esc(human(b))).join(', '):''}</p></div><div class="actions">${link(nv.asks?.yes?.url,'YES market')}${link(nv.asks?.no?.url,'NO market')}</div></div>`:(nv?`<p class="muted">Novig: ${esc(nv.error?human(nv.error):'no matching game')}</p>`:'');
 const comparisons=[...(g.comparisons||[]),...(nv?.comparisons||[])].map(c=>`<tr><td>${venue(c.yes_venue)} YES<br>${venue(c.no_venue)} NO</td><td>${c.quantity}</td><td class="mono">${usd(c.estimated_net_if_normal_settlement)}</td></tr>`).join('');
 showDetail(`<h2>${esc(g.title)}</h2><p class="muted">${recordedAt?'Saved sample':'Latest scan'} · ${date(recordedAt||g.evaluated_at)}</p>${tag('RESEARCH SNAPSHOT','amber')}${legs}${novigLeg}<h3 class="subheading">Both comparison directions</h3><div class="table-wrap"><table><thead><tr><th>DIRECTION</th><th>PAIRS</th><th>ESTIMATED NET</th></tr></thead><tbody>${comparisons||'<tr><td colspan="3">No comparison available</td></tr>'}</tbody></table></div><p class="detail-risk">These are public-fee research estimates, not qualified pick profits. Prices may be stale. Conditional alerts require conservative fee ceilings and a successful second check.</p><h3 class="subheading">Qualification checks</h3>${g.alert_blockers.length?g.alert_blockers.map(b=>`<p class="muted">• ${esc(human(b))}</p>`).join(''):'<p class="muted">Data checks passed at evaluation time. Profit thresholds are checked separately.</p>'}`);
}
function showOpportunity(row){
 const p=row.payload,conditional=p.kind==='CONDITIONAL_OPPORTUNITY', expired=p.expires_at==null||p.expires_at<=Date.now()/1000;
 showDetail(`<h2>${esc(p.title||p.settlement_group)}</h2><p class="muted">Recorded ${date(row.at)} · ${esc(row.delivery||'preliminary')}</p>${tag(conditional?'CONDITIONAL':'SIMULATION',conditional?'amber':'blue')} ${tag(expired?'HISTORICAL / EXPIRED':'RECENT QUOTE')}
 <div class="detail-summary"><div><small>Pairs</small><b>${esc(p.quantity)}</b></div><div><small>Maximum / modeled cost</small><b>${usd(p.total_cost)}</b></div><div><small>Conditional profit</small><b>${usd(p.conditional_profit)}</b></div></div>
 ${['yes','no'].map(side=>`<div class="detail-leg"><div><h3>${side.toUpperCase()} ${esc(p.yes_team||'')} · ${venue(p[side+'_venue'])}</h3><p>${p[side+'_limit_price']!=null?'Price cap '+price(p[side+'_limit_price']):'Simulation price'} · ${p.quantity} contracts</p><p>Fee allowance ${usd(p[side+'_fee_ceiling'])}</p></div>${link(p[side+'_market_url'],'Open '+side.toUpperCase()+' market')}</div>`).join('')}
 <p class="detail-risk">${conditional?'One order per leg; both must fully fill within limits. Standard direct fees and normal settlement assumed. Cancellation or postponement may settle differently.':'This record uses simulated prices and is not a real pick.'} No orders were submitted by Arbwatch.</p>
 <p class="muted">Rechecked: ${date(p.rechecked_at)} · Quote expiry: ${date(p.expires_at)}</p><h3 class="subheading">Follow-up checks</h3><div class="followup-list">${row.followups?.length?row.followups.map(c=>`<div class="followup-item"><span>Target +${c.target_seconds}s <span class="muted">· sampled +${Number(c.actual_delay_seconds).toFixed(1)}s</span><br><span class="muted">${esc(c.reason)}</span></span><span>${tag(c.result,c.result==='available'?'green':c.result==='faded'?'amber':'')}${c.conditional_profit!=null?`<br>${usd(c.conditional_profit)}`:''}</span></div>`).join(''):'<p class="muted">No follow-ups recorded. New conditional alerts are checked on later scans.</p>'}</div><p class="report-note">Follow-ups measure quoted availability at the original quantity. They do not prove either order would have filled.</p>`);
}
const localInput = value => {const d=value?new Date(value):new Date();return new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16);};
function journalForm(entry){
 const form=$('#journal-form');form.reset();form.elements.id.value=entry?.id||'';
 $('#journal-title').textContent=entry?'Edit recorded fills':'Record fills';$('#form-error').textContent='';
 if(entry){for(const [key,value] of Object.entries(entry.payload)){if(form.elements[key])form.elements[key].value=key.endsWith('_at')?(value?localInput(value):''):value;}}
 if(!entry){form.elements.opened_at.value=localInput();form.elements.closed_at.value=localInput();}
 toggleClosing();$('#journal-dialog').showModal();
}
function toggleClosing(){const closed=$('#journal-form').elements.status.value==='closed';document.querySelectorAll('.closing-field').forEach(e=>e.classList.toggle('hidden',!closed));$('#journal-form').elements.closed_at.required=closed;}
let toastTimer;
function toast(message,undo){clearTimeout(toastTimer);$('#toast').innerHTML=esc(message)+(undo?`<button data-undo="${undo}">Undo</button>`:'');$('#toast').classList.remove('hidden');toastTimer=setTimeout(()=>$('#toast').classList.add('hidden'),9000);}
document.addEventListener('click',async event=>{
 const el=event.target.closest('button');if(!el)return;
 try {
  if(el.dataset.game){const g=state.overview.report.games.find(g=>g.key===el.dataset.game);if(g)showGame(g);}
  if(el.dataset.payload){const g=state.overview.report.games.find(g=>g.key===el.dataset.payload);if(g)showOpportunity({payload:g.conditional_opportunities[0],at:g.evaluated_at});}
  if(el.dataset.record){const sample=el.dataset.sample==='true';const r=await api(`/api/${sample?'samples':'opportunities'}/${el.dataset.record}`);sample?showGame(r.payload,r.at):showOpportunity(r);}
  if(el.dataset.journalView){state.journalArchived=el.dataset.journalView==='archived';setupActions();loadPage();}
  if(el.dataset.mode){state.historyMode=el.dataset.mode;state.index=0;setupActions();loadPage();}
  if(el.dataset.edit)journalForm(state.journal.find(e=>e.id===Number(el.dataset.edit)));
  if(el.dataset.archive){await api(`/api/journal/${el.dataset.archive}/archive`,{archived:true});toast('Entry archived.',el.dataset.archive);loadPage();}
  if(el.dataset.undo){await api(`/api/journal/${el.dataset.undo}/archive`,{archived:false});toast('Entry restored.');loadPage();}
  switch(el.dataset.action){case'prev':state.index--;loadPage();break;case'next':state.index++;loadPage();break;case'close-detail':$('#detail-dialog').close();break;case'close-journal':$('#journal-dialog').close();break;case'add-journal':journalForm();break;}
 }catch(error){toast(error.message);}
});
let searchTimer;
document.addEventListener('input',event=>{if(event.target.id==='history-search'){state.query=event.target.value;state.index=0;clearTimeout(searchTimer);searchTimer=setTimeout(loadPage,300);}});
document.addEventListener('change',event=>{if(event.target.id==='history-filter'){state.filter=event.target.value;state.index=0;loadPage();}if(event.target.id==='report-days'){state.days=Number(event.target.value);$('#export-link').href='/api/export?days='+state.days;loadPage();}if(event.target.name==='status')toggleClosing();});
$('#journal-form').addEventListener('submit',async event=>{event.preventDefault();const form=event.target,button=$('button[type=submit]',form);button.disabled=true;$('#form-error').textContent='';try{const raw=Object.fromEntries(new FormData(form)),id=raw.id;delete raw.id;raw.opened_at=new Date(raw.opened_at).toISOString();if(raw.status==='closed')raw.closed_at=new Date(raw.closed_at).toISOString();else{raw.closed_at=null;raw.proceeds='0';raw.exit_fees='0';}await api('/api/journal'+(id?'/'+id:''),raw);$('#journal-dialog').close();toast('Journal entry saved. No orders placed.');loadPage();}catch(error){$('#form-error').textContent=error.message;}finally{button.disabled=false;}});
window.addEventListener('hashchange',navigate);
(async()=>{try{state.csrf=(await api('/api/session')).csrf;}catch{}navigate();})();
setInterval(()=>{if(!document.hidden&&!$('#journal-dialog').open)loadPage();},5000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)loadPage();});
