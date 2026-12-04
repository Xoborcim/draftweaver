import {ROLES,ROLE_NAMES} from './catalog.js';
import {recommend} from './engine.js';

const turns=[['blue',1],['red',2],['blue',2],['red',2],['blue',2],['red',1]];
export const PREFERENCES={comfort:'Comfort',playable:'Playable',avoid:'Avoid'};
export const REHEARSALS={
 flex:{label:'Flex opening',picks:[['JUNGLE','Gragas'],['MIDDLE','Ahri'],['BOTTOM','Jinx'],['TOP','Gnar'],['UTILITY','Rakan']],hideFirst:true},
 engage:{label:'Frontline and engage',picks:[['TOP','Ornn'],['JUNGLE','JarvanIV'],['UTILITY','Nautilus'],['MIDDLE','Orianna'],['BOTTOM','Xayah']]},
 bot:{label:'Early bot duo',picks:[['BOTTOM','Lucian'],['UTILITY','Nami'],['JUNGLE','Vi'],['TOP','Renekton'],['MIDDLE','Taliyah']]}
};

export function draftTurn(picked,side) {
 const count={blue:0,red:0};
 for(const [index,[turnSide,size]] of turns.entries()){
  const other=turnSide==='blue'?'red':'blue';
  const used=picked[turnSide]-count[turnSide];
  if(picked[other]===count[other]&&used>=0&&used<size){
   const ownTurn=turns.findIndex(([team],i)=>i>=index&&team===side);
   const slots=ownTurn<0?0:turns[ownTurn][1]-(ownTurn===index?used:0);
   return {side:turnSide,remaining:size-used,slots,later:5-picked[side]-slots,index};
  }
  count[turnSide]+=size;
 }
 if(picked.blue===5&&picked.red===5)return {complete:true,slots:0,later:0};
 return null;
}

export function rehearsalEnemyPick(agg,scenario,options,hidden={}) {
 const side=options.side==='blue'?'red':'blue';
 const enemy={...hidden,...options[side]};
 const draft={...options,[side]:enemy,side,unassignedEnemies:[],pool:[],includeBlind:false};
 const used=new Set([...Object.values(draft.blue),...Object.values(draft.red),...draft.bans,...(draft.extraUnavailable||[])]);
 const script=REHEARSALS[scenario];
 const scripted=script.picks.find(([role,champion])=>!enemy[role]&&!used.has(champion));
 if(scripted){
  const [role,champion]=scripted;
  return {role,champion,hidden:script.hideFirst===true&&Object.keys(enemy).length===0&&role==='JUNGLE'};
 }
 const alternatives=ROLES.filter(role=>!enemy[role]).map(role=>recommend(agg,{...draft,role,minGames:1})[0]).filter(Boolean);
 return alternatives.sort((a,b)=>b.score-a.score)[0]||null;
}

export function backupOptions({planned,candidates}) {
 const lineup=new Set(Object.values(planned).map(row=>row.champion));
 return ROLES.filter(role=>planned[role]).map(role=>{
  const primary=planned[role];
  const options=(candidates[role]||[]).filter(row=>!lineup.has(row.champion));
  const backup=options[0]||null;
  const depth=primary.preference==='comfort'?options.filter(row=>row.preference==='comfort').length:options.length;
  return {role,primary,backup,depth,total:options.length};
 }).sort((a,b)=>Number(!b.backup)-Number(!a.backup)||a.depth-b.depth||a.total-b.total);
}

export function teamBanShortlist(bans,limit){
 const shortlist=bans.slice(0,limit);
 if(limit<2||shortlist.some(row=>row.protects.length))return shortlist;
 const protection=bans.find(row=>row.protects.length);
 if(protection)shortlist[shortlist.length-1]=protection;
 return shortlist;
}

export function formatDraftPlan({side,locked,plan,priority,backups,bans,roster,name}) {
 const fallback=new Map(backups.map(row=>[row.role,row.backup]));
 const roles=ROLES.map(role=>{
  const picked=locked[role],champion=picked||plan.planned[role]?.champion;
  const backup=fallback.get(role);
  const member=roster[role]?.name?.trim().replace(/[\r\n]+/g,' ');
  return `- ${ROLE_NAMES[role]}${member?` (${member})`:''} — ${champion?name(champion):'Open'}${picked?' (locked)':backup?` / backup ${name(backup.champion)}`:''}`;
 });
 const next=priority.next.map(row=>`${ROLE_NAMES[row.role]} ${name(row.champion)}`);
 const title=`Draftweaver · ${side==='blue'?'Blue':'Red'} side`;
 return [title,...roles,next.length?`Next picks — ${next.join(', ')}`:'',
  priority.reserve?`Save for later — ${ROLE_NAMES[priority.reserve]}`:'',
  bans.length?`Priority bans — ${bans.map(row=>name(row.champion)).join(', ')}`:''].filter(Boolean).join('\n');
}
