export type MapBounds = readonly [west: number, south: number, east: number, north: number];

// World extent authored for the base Map11 minimap. The analytics plot retains its wider bounds.
export const MINIMAP_BOUNDS: MapBounds = [0, 0, 14850, 14850];

// Rounded world X/Z positions from the Map11 placeables measured in LeagueToolkit issue #638.
export const MAP_ANCHORS = [
  { label: "Blue Nexus turret", x: 1551, y: 1659 },
  { label: "Red Nexus turret", x: 13243, y: 13235 },
];

/*
 * Map image assets and the world rectangle each image spans. See docs/phase2_5.md ("Map coordinate transform").
 * - Bundled Map11 base texture: authored extent (0,0)…(14850,14850).
 * - Data Dragon map11.png: Riot's documented Summoner's Rift bounds (-120,-120)…(14870,14980).
 * - Data Dragon map12.png: Riot's documented Howling Abyss bounds (-28,-19)…(12849,12858).
 * Every bound set was checked against recorded fountain spawns and lane traces from the archive.
 */
export type MapAsset = { id: string; mapId: number; label: string; bounds: MapBounds; source: "bundled" | "ddragon" };
export const MAP_ASSETS: Record<string, MapAsset> = {
  "rift-base": { id: "rift-base", mapId: 11, label: "Base texture (bundled)", bounds: MINIMAP_BOUNDS, source: "bundled" },
  "rift-ddragon": { id: "rift-ddragon", mapId: 11, label: "Data Dragon minimap (match patch)", bounds: [-120, -120, 14870, 14980], source: "ddragon" },
  "abyss-ddragon": { id: "abyss-ddragon", mapId: 12, label: "Data Dragon minimap (match patch)", bounds: [-28, -19, 12849, 12858], source: "ddragon" },
};
export const SUPPORTED_MAPS = new Set([11, 12]);

// Validation anchors observed in the archive: mean frame-0 (fountain spawn) positions per team.
export const SPAWN_ANCHORS: Record<number, { label: string; x: number; y: number }[]> = {
  11: [{ label: "Blue fountain spawn", x: 464, y: 400 }, { label: "Red fountain spawn", x: 14386, y: 14349 }],
  12: [{ label: "Blue spawn", x: 1048, y: 984 }, { label: "Red spawn", x: 11970, y: 11505 }],
};

export function projectRiotPoint(x: number, y: number, bounds: MapBounds, width: number, height: number) {
  const [west, south, east, north] = bounds;
  // Match-V5 names the horizontal world Z coordinate y. Screen rows increase southward.
  return {
    x: (x - west) / (east - west) * width,
    y: (north - y) / (north - south) * height,
  };
}

/** Inverse of projectRiotPoint, used for hit-testing and tooltips. */
export function unprojectPoint(px: number, py: number, bounds: MapBounds, width: number, height: number) {
  const [west, south, east, north] = bounds;
  return { x: west + px / width * (east - west), y: north - py / height * (north - south) };
}

/** Rotate a world point 180° about the map centre so the red base appears bottom-left (red-side perspective). */
export function flipPoint(x: number, y: number, bounds: MapBounds) {
  const [west, south, east, north] = bounds;
  return { x: west + east - x, y: south + north - y };
}

export function projectMapImage(plotBounds: MapBounds, imageBounds: MapBounds = MINIMAP_BOUNDS) {
  const [west, south, east, north] = imageBounds;
  const topLeft = projectRiotPoint(west, north, plotBounds, 100, 100);
  const bottomRight = projectRiotPoint(east, south, plotBounds, 100, 100);
  return {
    left: topLeft.x, top: topLeft.y, width: bottomRight.x - topLeft.x, height: bottomRight.y - topLeft.y,
  };
}
