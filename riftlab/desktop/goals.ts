/** Local training goals, evaluated on this PC for one match (port of riftlab.profiles.evaluate_goals).
 *
 * Training goals are private desktop data: they live in the local training database, are read through the local
 * backend's /training endpoint and are never sent to the server. In connected mode the server's match view carries the
 * per-match summary (no goals), and this function evaluates the user's local goals against it. A goal whose input is
 * unavailable (for example CS at 10:00 without a timeline) is "not measurable" (passed = null), never a guess. */

export type Goal = { goal: string; label: string; target: number; observed: number | null; passed: boolean | null };
type Row = Record<string, any>;

export const GOAL_LABELS: Record<string, string> = {
  cs_5: "CS at 5:00", cs_10: "CS at 10:00", cs_15: "CS at 15:00", cs_20: "CS at 20:00", cs_25: "CS at 25:00",
  cs_30: "CS at 30:00", cs_per_minute: "CS per minute", deaths_per_game: "Deaths",
  deathless_before_10_rate: "No deaths before 10:00", mid_deaths_per_10: "Mid-game deaths per 10 minutes",
};

const known = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);

export function evaluateGoals(summary: Row | null | undefined, goals: Record<string, number> | null | undefined): Goal[] {
  if (!summary || !goals || summary.eligible === false) return [];
  const facts: Row = summary.facts ?? {};
  return Object.entries(goals).map(([goal, target]) => {
    let observed: number | null = null, passed: boolean | null = null;
    if (/^cs_\d+$/.test(goal)) {
      const value = facts.cs_at?.[goal.slice(3)];
      if (known(value)) { observed = value; passed = value >= target; }
    } else if (goal === "cs_per_minute") {
      if (known(summary.cs_min)) { observed = summary.cs_min; passed = summary.cs_min >= target; }
    } else if (goal === "deaths_per_game") {
      if (known(summary.deaths)) { observed = summary.deaths; passed = summary.deaths <= target; }
    } else if (goal === "deathless_before_10_rate") {
      if (known(facts.early_deaths)) { observed = facts.early_deaths === 0 ? 1 : 0; passed = facts.early_deaths === 0; }
    } else if (goal === "mid_deaths_per_10") {
      if (known(facts.mid_minutes) && facts.mid_minutes > 0 && known(facts.mid_deaths)) {
        observed = facts.mid_deaths * 10 / facts.mid_minutes; passed = observed < target;
      }
    }
    return { goal, label: GOAL_LABELS[goal] ?? goal, target, observed, passed };
  });
}

/** The goals that apply to a match: the current local goal version for the match's role. */
export function goalsFor(training: Row | null | undefined, role: string | null | undefined): Record<string, number> | null {
  if (!training || !role) return null;
  const versions: Row[] = training.versions ?? training.goal_versions ?? [];
  const current = versions.filter(v => v.role === role).sort((a, b) => (b.created_ms ?? b.id ?? 0) - (a.created_ms ?? a.id ?? 0))[0];
  const goals = current?.goals;
  return goals && Object.keys(goals).length ? goals : null;
}
