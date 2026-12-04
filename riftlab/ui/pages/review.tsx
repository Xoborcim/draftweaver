import React from "react";
import { Row, useData } from "../core";
import { useRouter } from "../router";
import { MatchPage } from "./match";

/** Post-game review: the Match Explorer for a game that just finished, opened from the desktop notification (or the
 *  Data Sync page). It adds only a short header; every figure below comes from the stored match and its timeline.
 *  Without a timeline, timeline-based sections say so instead of drawing conclusions. */
export function ReviewPage({ id }: { id: string }) {
  const { go } = useRouter();
  const data = useData<Row>("/matches/" + encodeURIComponent(id));
  const view = data.data;
  const timeline = view?.timeline?.available;
  return <div className="review-page" data-testid="review-page" data-timeline={view ? String(!!timeline) : "loading"}>
    <div className="review-banner" role="note">
      <strong>Post-game review</strong>
      {view && !timeline && <span data-testid="review-no-timeline">Riot has not published this match's timeline yet. Laning, deaths and economy over time
        are not shown until it arrives; the next refresh fetches it automatically.</span>}
      {view && timeline && <span>Scoreboard, laning, deaths, economy and coaching for the game you just played, compared with your history.</span>}
      <button className="ghost small" onClick={() => go("/sync")}>Data sync</button>
    </div>
    <MatchPage id={id} />
  </div>;
}
