/* Objectives in one match (v1.0 C): epic monsters and structures in order, who took them and who was involved.
   Pure functions over the match view's timeline events, so they are testable without React. Timeline data only:
   a match without a timeline yields no story (the Teams panel still shows the totals from the match detail). */

export type Row = Record<string, any>;

const MONSTERS: Record<string, string> = {
  BARON_NASHOR: "Baron", RIFTHERALD: "Rift Herald", HORDE: "Void Grubs", ATAKHAN: "Atakhan", ELDER_DRAGON: "Elder Dragon",
  AIR_DRAGON: "Cloud Drake", FIRE_DRAGON: "Infernal Drake", EARTH_DRAGON: "Mountain Drake", WATER_DRAGON: "Ocean Drake",
  HEXTECH_DRAGON: "Hextech Drake", CHEMTECH_DRAGON: "Chemtech Drake",
};
const STRUCTURES: Record<string, string> = { TOWER_BUILDING: "Tower", INHIBITOR_BUILDING: "Inhibitor" };
const LANES: Record<string, string> = { TOP_LANE: "top", MID_LANE: "mid", BOT_LANE: "bottom" };
const TOWERS: Record<string, string> = { OUTER_TURRET: "outer", INNER_TURRET: "inner", BASE_TURRET: "base", NEXUS_TURRET: "nexus" };

export function monsterName(event: Row): string {
  const sub = event.monster_sub_type, type = event.monster_type;
  return MONSTERS[sub] ?? MONSTERS[type] ?? (type === "DRAGON" ? "Drake" : String(type ?? "Objective").toLowerCase().replaceAll("_", " "));
}

function structureName(event: Row): string {
  const base = STRUCTURES[event.building_type] ?? "Structure";
  const lane = LANES[event.lane_type];
  const tier = event.building_type === "TOWER_BUILDING" ? TOWERS[event.tower_type] : undefined;
  return [lane, tier, base.toLowerCase()].filter(Boolean).join(" ").replace(/^./, c => c.toUpperCase());
}

/** The team credited with an event. Monsters name the taking team; a building names the team that LOST it. */
function takerOf(event: Row, teamOf: Map<number, number>): number | null {
  if (event.type === "ELITE_MONSTER_KILL") return event.killer_team_id ?? teamOf.get(event.killer_id) ?? null;
  if (event.type === "BUILDING_KILL") return event.team_id === 100 ? 200 : event.team_id === 200 ? 100 : (teamOf.get(event.killer_id) ?? null);
  return null;
}

/** Void Grubs spawn as a camp of three, each its own event: one camp taken by one team within 90 s is one row
    ("Void Grubs ×3"), so a camp does not count as three monsters. */
function groupGrubs(rows: Row[], row: Row): Row[] {
  const last = rows[rows.length - 1];
  if (row.name === "Void Grubs" && last?.name === "Void Grubs" && last.team === row.team && (row.t ?? 0) - (last.t ?? 0) <= 90_000) {
    rows[rows.length - 1] = { ...last, t: row.t, count: (last.count ?? 1) + 1, involved: [...new Set([...last.involved, ...row.involved])],
                              self_involved: last.self_involved || row.self_involved };
  } else rows.push(row);
  return rows;
}

export function objectiveStory(view: Row) {
  const participants: Row[] = view?.participants ?? [];
  const self = participants.find(p => p.is_self);
  const teamOf = new Map<number, number>(participants.map(p => [p.participant_id, p.team_id]));
  const events: Row[] = view?.timeline?.available ? view.timeline.events ?? [] : [];
  const rows = events.filter(e => e.type === "ELITE_MONSTER_KILL" || e.type === "BUILDING_KILL")
    .map(e => {
      const team = takerOf(e, teamOf);
      const involved = [e.killer_id, ...(e.assists ?? [])].filter((id: number) => teamOf.get(id) === team);
      return {
        t: e.t, kind: e.type === "ELITE_MONSTER_KILL" ? "monster" : "structure",
        name: e.type === "ELITE_MONSTER_KILL" ? monsterName(e) : structureName(e),
        team, own: self ? team === self.team_id : null,
        involved, self_involved: self ? involved.includes(self.participant_id) : false,
      };
    })
    .filter(r => r.team === 100 || r.team === 200)
    .sort((a, b) => (a.t ?? 0) - (b.t ?? 0))
    .reduce(groupGrubs, [] as Row[]);
  const ownMonsters = rows.filter(r => r.kind === "monster" && r.own);
  const first = (kind: string, test: (r: Row) => boolean = () => true) => rows.find(r => r.kind === kind && test(r))?.own ?? null;
  return {
    available: Boolean(view?.timeline?.available),
    rows,
    counts: {
      own: { monsters: ownMonsters.length, structures: rows.filter(r => r.kind === "structure" && r.own).length },
      enemy: { monsters: rows.filter(r => r.kind === "monster" && r.own === false).length,
               structures: rows.filter(r => r.kind === "structure" && r.own === false).length },
    },
    firsts: { drake: first("monster", r => /Drake|Dragon/.test(r.name)), tower: first("structure", r => /tower/i.test(r.name)) },
    participation: self ? { present: ownMonsters.filter(r => r.self_involved).length, of: ownMonsters.length } : null,
  };
}
