import { ROLES } from './catalog.js';
export const QUEUES = {solo:420,flex:440,clash:700};
export const BLIND_REQUIREMENTS = {games:10,opponents:2,coverage:0.5};
export function rolePickMinimum(total,percent){
 const basisPoints=Math.round(percent*100);
 return Math.max(1,Math.ceil(total*basisPoints/10000));
}
export function patchOf(version) { return String(version).split('.').slice(0,2).join('.'); }
const pct = (w,n) => n ? 100*w/n : 50;
const shrink = (w,n,prior=50,weight=80) => (100*w+prior*weight)/(n+weight);
const pairBaseline = (a,b) => Math.max(20,Math.min(80,a+b-50));
const record = (map,key,win) => {const v=map.get(key)||{games:0,wins:0}; v.games++; v.wins+=Number(win); map.set(key,v);};
export function validateDataset(input) {
 if (!input || input.schemaVersion!==1 || !Array.isArray(input.matches) || !input.matches.length) throw Error('Expected a Draftweaver dataset with schemaVersion: 1 and a nonempty matches array.');
 if (input.matches.length>50000) throw Error('Import at most 50,000 matches per file.');
 if (!input.meta || typeof input.meta.source!=='string' || !['demo','riot'].includes(input.meta.kind)) throw Error('Dataset needs meta.source and meta.kind (demo or riot).');
 const seen = new Set();
 for (const m of input.matches) {
  if(typeof m.id!=='string'||!m.id||seen.has(m.id)) throw Error('Each match needs a unique string ID.');
  seen.add(m.id);
  if(!/^\d+\.\d+$/.test(m.patch)||!Number.isFinite(m.timestamp)||m.timestamp<0||!['solo','flex','clash'].includes(m.queue)||typeof m.region!=='string'||typeof m.cohort!=='string') throw Error('Invalid match patch, timestamp, queue, region, or seed cohort.');
  if(!Array.isArray(m.players)||m.players.length!==10||!Array.isArray(m.bans)||m.bans.length>10||m.bans.some(x=>typeof x!=='string')) throw Error('Every match needs ten players and at most ten champion ban IDs.');
  const champions = new Set();
  for (const team of [100,200]) {
   const ps = m.players.filter(p=>p.team===team);
   if(ps.length!==5||new Set(ps.map(p=>p.role)).size!==5||ps.some(p=>!ROLES.includes(p.role)||typeof p.champion!=='string'||!p.champion||typeof p.win!=='boolean')) throw Error('Each team must have exactly one player per role and a boolean result.');
   if(ps.some(p=>p.win!==ps[0].win)) throw Error('Team results disagree.');
  }
  if(m.players.find(p=>p.team===100).win===m.players.find(p=>p.team===200).win) throw Error('Match must have exactly one winning team.');
  for(const p of m.players) {if(champions.has(p.champion)) throw Error('A champion cannot appear twice in a draft.'); champions.add(p.champion);}
  if(m.bans.some(id=>champions.has(id))) throw Error('A banned champion cannot also be picked.');
 }
 return input;
}
export function aggregate(dataset, filter={}) {
 const matches=dataset.matches.filter(m=>(!filter.patch||m.patch===filter.patch)&&(!filter.region||filter.region==='all'||m.region===filter.region)&&(!filter.cohort||filter.cohort==='all'||m.cohort===filter.cohort)&&(!filter.queue||m.queue===filter.queue));
 const stats=new Map(), allies=new Map(), enemies=new Map(), bans=new Map(), picks=new Map();
 for(const m of matches) {
  for(const id of new Set(m.bans)) bans.set(id,(bans.get(id)||0)+1);
  for(const p of m.players) {
   picks.set(p.champion,(picks.get(p.champion)||0)+1);
   record(stats,`${p.champion}|${p.role}`,p.win);
   for(const q of m.players) {
    if(q.champion===p.champion) continue;
    record(q.team===p.team?allies:enemies,`${p.champion}|${p.role}|${q.champion}|${q.role}`,p.win);
   }
  }
 }
 return {matches,stats,allies,enemies,bans,picks,total:matches.length};
}
export function winInterval(w,n) {
 if(!n) return [0,100];
 const z=1.96,p=w/n,d=1+z*z/n,c=(p+z*z/(2*n))/d,e=z*Math.sqrt(p*(1-p)/n+z*z/(4*n*n))/d;
 return [100*(c-e),100*(c+e)];
}
const smoothed = stat => shrink(stat.wins,stat.games);
const presenceBonus = (pickRate,banRate) => Math.min(0.8,Math.log1p(pickRate+banRate)*0.15);
const draftWeights = {balanced:[0.55,0.4],lane:[0.95,0.2],team:[0.35,0.85]};
const meanEffect = pairs => pairs.length
 ? pairs.reduce((sum,pair)=>sum+pair.delta*pair.weight,0)/pairs.reduce((sum,pair)=>sum+pair.weight,0)
 : 0;

function pairResult(pair,baseline) {
 const adjusted=shrink(pair.wins,pair.games,baseline,120);
 return {games:pair.games,wins:pair.wins,winRate:pct(pair.wins,pair.games),
  baseline,adjusted,delta:adjusted-baseline};
}

function draftPair(agg,row,champion,role,ally) {
 const map=ally?agg.allies:agg.enemies;
 const pair=map.get(`${row.champion}|${row.role}|${champion}|${role}`);
 if(!pair)return null;
 const stat=agg.stats.get(`${champion}|${role}`);
 const other=stat?smoothed(stat):50;
 const result=pairResult(pair,pairBaseline(row.base,ally?other:100-other));
 return {champion,role,games:result.games,winRate:result.winRate,delta:result.delta,weight:!ally&&role===row.role?1.5:1};
}

export function metaTier({games,base,rolePickRate,banRate}) {
 if(games<30) return null;
 const score=base+presenceBonus(rolePickRate,banRate);
 const grade=score>=53?'S':score>=51.5?'A':score>=50?'B':score>=48.5?'C':'D';
 return {grade,score};
}

export function matchupStats(agg,champion,role,opponentRole,{minGames=10}={}) {
 const stat=agg.stats.get(champion+'|'+role);
 if(!stat) return [];
 const base=smoothed(stat),rows=[];
 for(const [key,opponentStat] of agg.stats) {
  const [opponent,roleKey]=key.split('|');
  if(roleKey!==opponentRole||opponent===champion) continue;
  const pair=agg.enemies.get(champion+'|'+role+'|'+opponent+'|'+opponentRole);
  if(!pair||pair.games<minGames) continue;
  const baseline=pairBaseline(base,100-smoothed(opponentStat));
  rows.push({opponent,...pairResult(pair,baseline),interval:winInterval(pair.wins,pair.games)});
 }
 return rows;
}
export function duoStats(agg, firstRole, secondRole, {minGames=10, first='', second=''}={}) {
 const rows=[];
 for(const [key,pair] of agg.allies) {
  const [a,roleA,b,roleB]=key.split('|');
  if(roleA!==firstRole||roleB!==secondRole||pair.games<minGames||(first&&a!==first)||(second&&b!==second)) continue;
  const statA=agg.stats.get(`${a}|${roleA}`),statB=agg.stats.get(`${b}|${roleB}`);
  const baseline=pairBaseline(smoothed(statA),smoothed(statB));
  const result=pairResult(pair,baseline);
  rows.push({a,b,...result,aWinRate:pct(statA.wins,statA.games),bWinRate:pct(statB.wins,statB.games),
   synergy:result.delta,pickRate:pct(pair.games,agg.total*2),interval:winInterval(pair.wins,pair.games)});
 }
 return rows;
}
function blindPick(agg, champion, role, base, draftScore, opponents, coverageMinimum) {
 const matchups=[];
 let totalWeight=0, observedWeight=0;
 for(const opponent of opponents) {
  if(opponent.champion===champion) continue;
  totalWeight+=opponent.weight;
  const pair=agg.enemies.get(champion+'|'+role+'|'+opponent.champion+'|'+role);
  if(!pair||pair.games<BLIND_REQUIREMENTS.games) continue;
  observedWeight+=opponent.weight;
  const expected=pairBaseline(base,100-opponent.base);
  const downside=Math.max(0,base-shrink(pair.wins,pair.games,expected,120));
  matchups.push({...opponent,games:pair.games,downside});
 }
 const coverage=totalWeight?observedWeight/totalWeight:0;
 const matchupCount=matchups.length;
 if(coverage<coverageMinimum||matchupCount<BLIND_REQUIREMENTS.opponents) return {status:'sparse',coverage,matchupCount};
 matchups.sort((a,b)=>b.downside-a.downside||b.weight-a.weight);
 // Measure the bad end of the lane distribution while accounting for how
 // often a champion appears in the lane. Isolated tiny samples are excluded.
 const tailWeight=observedWeight/4;
 let remaining=tailWeight, weightedLoss=0;
 for(const matchup of matchups) {
  if(remaining<=0) break;
  const weight=Math.min(matchup.weight,remaining);
  weightedLoss+=weight*matchup.downside;
  remaining-=weight;
 }
 const penalty=weightedLoss/tailWeight;
 return {status:'rated',score:draftScore-penalty,penalty,coverage,matchupCount,
  threats:matchups.filter(matchup=>matchup.downside>0).slice(0,3)};
}

export function enemyFlexOptions(agg,champions,assigned={}){
 return champions.map(champion=>{
  const stats=ROLES.map(role=>({role,games:agg.stats.get(`${champion}|${role}`)?.games||0}));
  const total=stats.reduce((sum,row)=>sum+row.games,0);
  const roles=stats.filter(row=>!assigned[row.role]&&row.games>=3&&row.games/total>=.15)
   .map(row=>({...row,share:row.games/total})).sort((a,b)=>b.games-a.games);
  return {champion,roles};
 });
}

export function recommend(agg, {role='MIDDLE',blue={},red={},bans=[],side='blue',minGames=10,weights='balanced',pool=[],extraUnavailable=[],unassignedEnemies=[],includeBlind=true,coverageMinimum=BLIND_REQUIREMENTS.coverage}={}) {
 const own=side==='blue'?blue:red, opp=side==='blue'?red:blue;
 const unavailable=new Set([...Object.values(blue),...Object.values(red),...bans,...extraUnavailable,...unassignedEnemies].filter(Boolean));
 const [counterWeight,synergyWeight]=draftWeights[weights]||draftWeights.balanced;
 const possibleFlex=enemyFlexOptions(agg,unassignedEnemies,opp).filter(row=>row.roles.some(option=>option.role===role));
 const possibleLaneOpponents=[];
 if(includeBlind&&!opp[role]){
  const flex=new Set(unassignedEnemies);
  for(const [key,stat] of agg.stats){
   const [champion,enemyRole]=key.split('|');
   if(enemyRole!==role) continue;
   const roleShare=stat.games/(agg.picks.get(champion)||stat.games);
   const revealed=flex.has(champion)&&roleShare>=0.15;
   if(bans.includes(champion)||(unavailable.has(champion)&&!revealed)) continue;
   const weight=stat.games+(revealed?agg.total*roleShare:0);
   possibleLaneOpponents.push({champion,revealed,weight,base:shrink(stat.wins,stat.games)});
  }
 }
 const out=[];
 for(const [key,s] of agg.stats) {
  const [champion,r]=key.split('|');
  if(r!==role||unavailable.has(champion)||s.games<minGames||(pool.length&&!pool.includes(champion))) continue;
  const base=shrink(s.wins,s.games);
  const pairEffects=(team,ally)=>Object.entries(team).filter(([rr,id])=>id&&(!ally||rr!==role))
   .map(([rr,id])=>draftPair(agg,{champion,role,base},id,rr,ally)).filter(Boolean);
  const counterPairs=pairEffects(opp,false),synergyPairs=pairEffects(own,true);
  const counter=meanEffect(counterPairs),synergy=meanEffect(synergyPairs);
  const flexMatchups=possibleFlex.map(({champion:id})=>draftPair(agg,{champion,role,base},id,role,false))
   .filter(pair=>pair&&pair.games>=BLIND_REQUIREMENTS.games).sort((a,b)=>a.delta-b.delta);
  const flexRisk=Math.max(0,-(flexMatchups[0]?.delta||0))*counterWeight;
  const pickRate=100*(agg.picks.get(champion)||0)/(agg.total||1),banRate=100*(agg.bans.get(champion)||0)/(agg.total||1);
  // Presence is a small, explicit meta tiebreaker; score is not a predicted win probability.
  const presence=presenceBonus(pickRate,banRate);
  const score=base+counterWeight*counter+synergyWeight*synergy+presence-flexRisk;
  const blind=includeBlind
   ? opp[role] ? {status:'revealed',opponent:opp[role]} : blindPick(agg,champion,role,base,base+0.55*counter+0.4*synergy+presence,possibleLaneOpponents,coverageMinimum)
   : null;
  out.push({champion,role,blind,games:s.games,wins:s.wins,winRate:pct(s.wins,s.games),rolePickRate:100*s.games/(agg.total*2||1),pickRate,banRate,base,counter,synergy,presence,score,counterPairs,synergyPairs,flexMatchups,flexRisk,interval:winInterval(s.wins,s.games)});
 }
 const rank=row=>weights==='blind'&&!opp[role]?(row.blind?.score??-Infinity):row.score;
 return out.sort((a,b)=>rank(b)-rank(a)||b.score-a.score||b.games-a.games||a.champion.localeCompare(b.champion));
}

const comfortBonus=row=>row.preference==='comfort'?1.25:0;

export function recommendTeam(agg,{roster={},preferences={},includeBlind=true,...draft}={}) {
 const side=draft.side||'blue',locked=draft[side]||{};
 const open=ROLES.filter(role=>!locked[role]);
 const candidates=Object.fromEntries(open.map(role=>{
  const level=preferences[role]||{};
  const comfortPool=Object.keys(level).filter(id=>level[id]==='comfort'||level[id]==='playable');
  const pool=comfortPool.length?comfortPool:roster[role]||[];
  const rows=recommend(agg,{...draft,role,pool,includeBlind})
   .filter(row=>level[row.champion]!=='avoid').map(row=>({...row,preference:level[row.champion]}));
  const rank=row=>draft.weights==='blind'&&row.blind?.status==='rated'?
   row.blind.score+comfortBonus(row):row.score+comfortBonus(row);
  rows.sort((a,b)=>{
   const isRated=row=>row.blind?.status==='rated';
   return (draft.weights==='blind'?Number(isRated(b))-Number(isRated(a)):0)||rank(b)-rank(a);
  });
  return [role,rows];
 }));
 const [,synergyWeight]=draftWeights[draft.weights]||draftWeights.balanced;
 const prioritizeBlind=draft.weights==='blind';
 // Keep a bounded search responsive as live picks arrive. Visit restricted roles first.
 const roles=open.slice().sort((a,b)=>candidates[a].length-candidates[b].length);
 const pairCache=new Map();
 function teamPairs(row,lineup) {
  const pairs=[...row.synergyPairs];
  for(const teammate of lineup) {
   if(teammate===row)continue;
   const key=`${row.champion}|${row.role}|${teammate.champion}|${teammate.role}`;
   if(!pairCache.has(key))pairCache.set(key,draftPair(agg,row,teammate.champion,teammate.role,true));
   const pair=pairCache.get(key);
   if(pair)pairs.push(pair);
  }
  return pairs;
 }
 const teamScore=(row,lineup)=>row.score+comfortBonus(row)-(prioritizeBlind?(row.blind?.penalty||0):0)+synergyWeight*(meanEffect(teamPairs(row,lineup))-row.synergy);
 let plans=[{lineup:[],score:0,rated:0}];
 for(const role of roles) {
  const next=[...plans];
  for(const {lineup,rated} of plans) {
   // Take the top eligible picks after checking conflicts with this lineup.
   for(const candidate of candidates[role].filter(row=>!lineup.some(pick=>pick.champion===row.champion)).slice(0,12)) {
    const picks=[...lineup,candidate];
    next.push({lineup:picks,score:picks.reduce((sum,row)=>sum+teamScore(row,picks),0),
     rated:rated+Number(candidate.blind?.status==='rated')});
   }
  }
  plans=next.sort((a,b)=>b.lineup.length-a.lineup.length||(prioritizeBlind?b.rated-a.rated:0)||b.score-a.score).slice(0,32);
 }
 const lineup=plans[0].lineup;
 const planned=Object.fromEntries(lineup.map(row=>{
  const synergyPairs=teamPairs(row,lineup);
  const synergy=meanEffect(synergyPairs);
  const adjustment=synergyWeight*(synergy-row.synergy);
  const blindAdjustment=draftWeights.balanced[1]*(synergy-row.synergy);
  const blind=row.blind?.status==='rated'?{...row.blind,score:row.blind.score+blindAdjustment}:row.blind;
  return [row.role,{...row,synergyPairs,synergy,score:row.score+adjustment,blind}];
 }));
 return {candidates,planned};
}

export function teamPickPriority({candidates,planned},turn=null) {
 const blindOptions=[],revealed=[],unrated=[];
 const flexExposure=[];
 for(const role of ROLES) {
  const reserved=new Set(Object.entries(planned).filter(([lane])=>lane!==role).map(([,row])=>row.champion));
  const options=(candidates[role]||[]).filter(row=>!reserved.has(row.champion));
  if(!options.length)continue;
  const unavoidableRisk=Math.min(...options.slice(0,3).map(row=>row.flexRisk||0));
  if(unavoidableRisk>=.5)flexExposure.push({role,risk:unavoidableRisk});
  const rated=options.filter(row=>row.blind?.status==='rated')
   .sort((a,b)=>b.blind.score+comfortBonus(b)-a.blind.score-comfortBonus(a)||b.blind.coverage-a.blind.coverage);
  if(rated.length)blindOptions.push(rated[0]);
  else if(options[0].blind?.status==='revealed')revealed.push(options[0]);
  else unrated.push(options[0]);
 }
 blindOptions.sort((a,b)=>b.blind.score+comfortBonus(b)-a.blind.score-comfortBonus(a)||b.blind.coverage-a.blind.coverage);
 revealed.sort((a,b)=>b.counter-a.counter||b.score+comfortBonus(b)-a.score-comfortBonus(a));
 unrated.sort((a,b)=>(b.blind?.coverage||0)-(a.blind?.coverage||0)||b.score+comfortBonus(b)-a.score-comfortBonus(a));
 const sparse=unrated.map(row=>row.role);
 const finalTurn=turn&&turn.later===0;
 const supported=finalTurn?[...revealed,...blindOptions]:[...blindOptions,...revealed];
 const early=supported[0]||null;
 flexExposure.sort((a,b)=>b.risk-a.risk);
 const flexReserve=flexExposure[0]?.role;
 const reserve=finalTurn?null:flexReserve||sparse.at(-1)||(blindOptions.length>1?blindOptions.at(-1).role:null);
 const slotCount=turn?.slots??1;
 const schedule=[...supported,...unrated];
 const ordered=[...schedule.filter(row=>row.role!==reserve),...schedule.filter(row=>row.role===reserve)];
 const next=[],used=new Set();
 for(const row of ordered){
  if(next.length>=slotCount)break;
  const pick=used.has(row.champion)?planned[row.role]:row;
  if(pick&&!used.has(pick.champion)){next.push(pick);used.add(pick.champion);}
 }
 return {early,reserve:next.some(row=>row.role===reserve)?null:reserve,flexReserve,sparse,next,hasOptions:ordered.length>0};
}

export function recommendTurnPair(agg,plan,turn,{blue={},red={},side='blue',reserve=null}={}){
 if(turn?.slots!==2)return null;
 const opponent=side==='blue'?red:blue;
 const open=ROLES.filter(role=>(plan.candidates[role]||[]).length);
 const owned=new Map(Object.entries(plan.planned).map(([role,row])=>[row.champion,role]));
 const pickValue=row=>{
  if(row.blind?.status==='rated')return row.blind.score+comfortBonus(row)-(row.flexRisk||0);
  const unrated=turn.later>0&&row.blind?.status==='sparse'?1.25:0;
  return row.score+comfortBonus(row)-unrated;
 };
 const denial=row=>{
  const games=Math.max(0,...ROLES.filter(role=>!opponent[role]).map(role=>agg.stats.get(`${row.champion}|${role}`)?.games||0));
  return Math.min(0.8,50*games/(agg.total||1));
 };
 let best=null;
 for(const [i,firstRole] of open.entries())for(const secondRole of open.slice(i+1)){
  const allowed=row=>!owned.has(row.champion)||[firstRole,secondRole].includes(owned.get(row.champion));
  for(const first of plan.candidates[firstRole].filter(allowed).slice(0,7)){
   for(const second of plan.candidates[secondRole].filter(allowed).slice(0,7)){
    if(first.champion===second.champion)continue;
    const synergy=draftPair(agg,first,second.champion,second.role,true);
    const contested=denial(first)+denial(second);
    const holdCost=turn.later>0&&[firstRole,secondRole].includes(reserve)?2:0;
    const score=pickValue(first)+pickValue(second)+0.85*(synergy?.delta||0)+contested-holdCost;
    if(!best||score>best.score)best={picks:[first,second].sort((a,b)=>pickValue(b)-pickValue(a)),synergy,contested,score};
   }
  }
 }
 return best;
}

export function evaluateBlindScores(training,holdout,{minGames=10,coverageMinimum=BLIND_REQUIREMENTS.coverage}={}){
 const top={games:0,wins:0},bottom={games:0,wins:0};
 let rated=0,eligible=0,comparedRoles=0;
 for(const role of ROLES){
  const candidates=recommend(training,{role,weights:'blind',minGames,coverageMinimum})
   .map(row=>[row,holdout.stats.get(`${row.champion}|${role}`)])
   .filter(([,stats])=>stats?.games>=minGames);
  const ratedRows=candidates.filter(([row])=>row.blind.status==='rated');
  rated+=ratedRows.length;
  eligible+=candidates.length;
  if(ratedRows.length<3)continue;
  comparedRoles++;
  const size=Math.floor(ratedRows.length/3);
  for(const [tally,players] of [[top,ratedRows.slice(0,size)],[bottom,ratedRows.slice(-size)]]){
   for(const [,stats] of players){tally.games+=stats.games;tally.wins+=stats.wins;}
  }
 }
 return {rated,eligible,comparedRoles,top,bottom};
}

export function recommendBans(agg,{blue={},red={},bans=[],side='blue',minGames=10,extraUnavailable=[]}={}) {
 const own=side==='blue'?blue:red,opponentSide=side==='blue'?'red':'blue';
 const best=new Map();
 for(const role of ROLES) {
  // An already filled enemy role cannot take another pick, although unfilled roles can flex.
  if((side==='blue'?red:blue)[role]) continue;
  for(const row of recommend(agg,{role,blue,red,bans,side:opponentSide,minGames,extraUnavailable,includeBlind:false})) {
   const pressure=Math.min(2,(row.pickRate+row.banRate)/30);
   const candidate={...row,score:row.base+row.counter*0.65+pressure,threatPairs:row.counterPairs,against:Object.values(own).filter(Boolean)};
   if(!best.has(row.champion)||best.get(row.champion).score<candidate.score) best.set(row.champion,candidate);
  }
 }
 return [...best.values()].sort((a,b)=>b.score-a.score||b.games-a.games);
}

export function recommendTeamBans(agg,plan,{blue={},red={},bans=[],side='blue',minGames=10,extraUnavailable=[]}={}){
 const own=side==='blue'?blue:red,enemy=side==='blue'?red:blue,opponentSide=side==='blue'?'red':'blue';
 const projected={...Object.fromEntries(Object.entries(plan.planned).map(([role,row])=>[role,row.champion])),...own};
 const targets=ROLES.flatMap(role=>{
  const champion=projected[role];
  const comfort=own[role]?[]:(plan.candidates[role]||[]).filter(row=>row.preference==='comfort'&&row.champion!==champion).slice(0,2);
  return [...(champion?[{champion,role,weight:1}]:[]),...comfort.map(row=>({champion:row.champion,role,weight:.6}))];
 });
 const views={blue,red,[side]:projected};
 const protectedPicks=ROLES.flatMap(role=>own[role]?[]:(plan.candidates[role]||[])
  .filter(row=>row.preference==='comfort').map(row=>row.champion));
 const grouped=new Map();
 for(const role of ROLES.filter(role=>!enemy[role])){
  for(const row of recommend(agg,{...views,role,side:opponentSide,bans,minGames,
   extraUnavailable:[...extraUnavailable,...protectedPicks],includeBlind:false})){
   const threats=targets.filter(target=>target.champion!==row.champion)
    .map(target=>({pair:draftPair(agg,row,target.champion,target.role,false),weight:target.weight}))
    .filter(({pair})=>pair&&pair.games>=10&&pair.delta>=.5)
    .sort((a,b)=>b.pair.delta*b.weight-a.pair.delta*a.weight);
   const protection=Math.min(6,threats.slice(0,3).reduce((sum,item)=>sum+item.pair.delta*item.weight*.65,0));
   const meta=row.base+Math.min(2,(row.pickRate+row.banRate)/30);
   const candidate={...row,meta,protection,protects:threats.slice(0,3).map(item=>item.pair),score:meta+protection};
   const others=grouped.get(row.champion)||[];
   others.push(candidate);grouped.set(row.champion,others);
  }
 }
 return [...grouped.values()].map(positions=>{
  positions.sort((a,b)=>b.score-a.score);
  const best=positions[0];
  const credible=positions.filter(row=>row.role===best.role||row.rolePickRate>=1||row.games/(agg.picks.get(row.champion)||row.games)>=.15);
  const roles=credible.map(row=>row.role);
  const threat=credible.reduce((strongest,row)=>row.protection>strongest.protection?row:strongest,best);
  const flexBonus=Math.min(1.5,.6*(roles.length-1));
  return {...best,roles,protection:threat.protection,protects:threat.protects,threatRole:threat.role,flexBonus,
   score:best.meta+threat.protection+flexBonus};
 }).sort((a,b)=>b.score-a.score||b.games-a.games);
}
