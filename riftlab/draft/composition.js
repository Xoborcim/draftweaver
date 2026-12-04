import {ROLES} from './catalog.js';

// Typical builds and teamfight jobs. Utility picks don't count as a primary
// damage source. Dual-build and mixed-damage carries count toward both types.
const damageGroups = {
 physical: 'Aatrox Akshan Ambessa Aphelios Ashe Belveth Briar Caitlyn Camille Corki Darius Draven Fiora Gangplank Garen Graves Hecarim Illaoi Jayce Jhin Jinx Kalista Kayn Khazix Kindred Kled LeeSin Lucian MasterYi MissFortune MonkeyKing Naafiri Nasus Nilah Nocturne Olaf Pantheon Qiyana Quinn RekSai Renekton Rengar Riven Samira Senna Sett Sivir Smolder Talon Tristana Trundle Tryndamere Twitch Urgot Vayne Vi Viego Warwick Xayah XinZhao Yasuo Yone Yorick Yunara Zaahen Zed',
 magic: 'Ahri Akali Anivia Annie AurelionSol Aurora Azir Brand Cassiopeia Diana Ekko Elise Evelynn Fiddlesticks Fizz Gwen Heimerdinger Hwei Karthus Kassadin Katarina Kennen Leblanc Lillia Lissandra Lux Malzahar Mel Mordekaiser Morgana Neeko Nidalee Orianna Rumble Ryze Seraphine Singed Swain Sylas Syndra Taliyah Teemo TwistedFate Veigar Velkoz Vex Viktor Vladimir Xerath Ziggs Zoe Zyra',
 mixed: 'Ezreal Gnar Irelia Jax Kaisa Kayle KogMaw Shaco Shyvana Udyr Varus Volibear Zeri',
 utility: 'Alistar Amumu Bard Blitzcrank Braum Chogath DrMundo Galio Gragas Ivern Janna JarvanIV Karma KSante Leona Lulu Malphite Maokai Milio Nami Nautilus Nunu Ornn Poppy Pyke Rakan Rammus Rell Renata Sejuani Shen Sion Skarner Sona Soraka TahmKench Taric Thresh Zac Zilean Yuumi'
};
const damage = new Map(Object.entries(damageGroups).flatMap(([type, ids])=>ids.split(' ').map(id=>[id,type])));
export const knownChampions=[...damage.keys()];
const frontline = new Set('Aatrox Alistar Amumu Belveth Briar Chogath Darius DrMundo Galio Garen Gnar Gragas Hecarim Illaoi JarvanIV KSante Kled Leona Malphite Maokai Mordekaiser Nasus Nautilus Nunu Olaf Ornn Poppy Rammus RekSai Rell Renekton Sejuani Sett Shen Singed Sion Skarner Swain TahmKench Taric Trundle Udyr Urgot Volibear Warwick Zac Zaahen'.split(' '));
const engage = new Set('Alistar Amumu Annie Ashe Bard Blitzcrank Camille Galio Gnar Gragas Hecarim JarvanIV Kennen Kled Leona Lissandra Malphite Maokai MonkeyKing Nautilus Neeko Nocturne Nunu Ornn Pantheon Pyke Rakan Rammus Rell Sejuani Seraphine Sion Skarner Thresh Vi Warwick Zac'.split(' '));

function profile(champion,role){
 let type=damage.get(champion);
 if(role==='UTILITY'&&['Ashe','Karma','Morgana','Seraphine'].includes(champion))type='utility';
 if(role==='MIDDLE'&&['Galio','Gragas','Karma'].includes(champion))type='magic';
 if(role==='TOP'&&['Chogath','Gragas','Malphite'].includes(champion))type='mixed';
 return {type,frontline:frontline.has(champion),engage:engage.has(champion)};
}

function measure(lineup){
 const result={frontline:0,engage:0,physical:0,magic:0,unknown:0};
 for(const [role,champion] of Object.entries(lineup)){
  const traits=profile(champion,role);
  result.frontline+=Number(traits.frontline);
  result.engage+=Number(traits.engage);
  if(traits.type==='physical')result.physical++;
  else if(traits.type==='magic')result.magic++;
  else if(traits.type==='mixed'){result.physical+=0.5;result.magic+=0.5;}
  else if(!traits.type)result.unknown++;
 }
 const gaps=[];
 if(!result.frontline)gaps.push('frontline');
 if(!result.engage)gaps.push('engage');
 if(result.physical+result.magic>=3&&result.physical>=4*result.magic)gaps.push('magic');
 if(result.physical+result.magic>=3&&result.magic>=4*result.physical)gaps.push('physical');
 return {...result,gaps};
}

export function assessLineup(locked,{planned,candidates}){
 const lineup=Object.fromEntries(ROLES.map(role=>[role,locked[role]||planned[role]?.champion]).filter(([,id])=>id));
 const filled=Object.keys(lineup).length;
 if(!filled)return null;
 const coverage=measure(lineup);
 if(filled<ROLES.length||!coverage.gaps.length)return {filled,coverage,warnings:[]};
 const present=new Set(Object.values(lineup));
 const swaps=new Map();
 for(const role of ROLES){
  if(locked[role])continue;
  for(const row of candidates[role]||[]){
   if(present.has(row.champion))continue;
   const revised=measure({...lineup,[role]:row.champion});
   if(revised.gaps.some(gap=>!coverage.gaps.includes(gap)))continue;
   const closes=coverage.gaps.filter(gap=>!revised.gaps.includes(gap));
   for(const gap of closes){
    const prior=swaps.get(gap);
    if(!prior||closes.length>prior.closes.length||(closes.length===prior.closes.length&&row.score>prior.row.score)){
     swaps.set(gap,{row,closes,replaces:lineup[role]});
    }
   }
  }
 }
 return {filled,coverage,warnings:coverage.gaps.map(gap=>({gap,swap:swaps.get(gap)}))};
}
