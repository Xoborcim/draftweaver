import React, { useContext, useEffect, useState } from "react";
import { DataVersion, Row, cls, fetchCached } from "./core";
import { Link, routes } from "./router";

/*
 * Official Data Dragon assets via the `rlasset:` protocol. Electron's main process forwards each request to the
 * local backend, which resolves the historical patch, downloads once with bounded concurrency and caches on disk.
 * Images are lazy-loaded and fall back to a neutral tile when an asset is missing or the machine is offline.
 */

const version = (gameVersion?: string | null) => encodeURIComponent(gameVersion || "latest");
export const assetUrl = (kind: string, gameVersion: string | null | undefined, key: string | number) =>
  `rlasset://img/${kind}/${version(gameVersion)}/${encodeURIComponent(String(key))}`;

const metaPromises = new Map<string, Promise<Row>>();
export function loadMeta(gameVersion?: string | null) {
  const key = gameVersion || "latest";
  if (!metaPromises.has(key)) {
    const promise = fetchCached("/assets/meta" + (gameVersion ? "?version=" + encodeURIComponent(gameVersion) : ""), -1)
      .catch(error => { metaPromises.delete(key); throw error; });
    metaPromises.set(key, promise);
  }
  return metaPromises.get(key)!;
}

/** Patch-specific Data Dragon names and descriptions. Shared across components and cached per version. */
export function useMeta(gameVersion?: string | null) {
  const [meta, setMeta] = useState<Row | undefined>();
  useContext(DataVersion);
  useEffect(() => {
    let live = true;
    loadMeta(gameVersion).then(data => { if (live) setMeta(data); }).catch(() => { if (live) setMeta({ available: false }); });
    return () => { live = false; };
  }, [gameVersion]);
  return meta;
}

function Img({ src, alt, size, className, fallback, title, round }: { src: string; alt: string; size: number; className?: string; fallback: React.ReactNode; title?: string; round?: boolean }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [src]);
  const style = { width: size, height: size };
  if (failed) return <span className={cls("asset fallback", round && "round", className)} style={style} title={title ?? alt} role="img" aria-label={alt}>{fallback}</span>;
  return <img className={cls("asset", round && "round", className)} src={src} alt={alt} title={title ?? alt} width={size} height={size}
    loading="lazy" decoding="async" draggable={false} onError={() => setFailed(true)} style={style} />;
}

const initials = (name?: string | null) => (name || "?").replace(/[^A-Za-z]/g, "").slice(0, 2) || "?";
export const champLabel = (name?: string | null) => name ? name.replace(/([a-z])([A-Z])/g, "$1 $2").replace("Monkey King", "Wukong") : "Unknown";

export function ChampIcon({ id, name, version: gameVersion, size = 32, link = true, className, round }: {
  id?: number | null; name?: string | null; version?: string | null; size?: number; link?: boolean; className?: string; round?: boolean;
}) {
  const key = id ?? name;
  const image = key == null ? <span className="asset fallback" style={{ width: size, height: size }}>?</span>
    : <Img src={assetUrl("champion", gameVersion, key)} alt={champLabel(name)} size={size} className={cls("champ", className)} fallback={initials(name)} round={round} />;
  if (!link || !name) return image;
  return <Link to={routes.champion(name)} className="asset-link" title={champLabel(name) + " · open champion profile"}>{image}</Link>;
}

export function ChampName({ name, className }: { name?: string | null; className?: string }) {
  if (!name) return <span className="missing">Unknown</span>;
  return <Link to={routes.champion(name)} className={cls("name-link", className)}>{champLabel(name)}</Link>;
}

export function Splash({ id, name, version: gameVersion, className }: { id?: number | null; name?: string | null; version?: string | null; className?: string }) {
  const [failed, setFailed] = useState(false);
  const key = id ?? name;
  if (key == null || failed) return <div className={cls("splash fallback", className)} />;
  return <div className={cls("splash", className)}><img src={assetUrl("splash", gameVersion, key)} alt="" loading="lazy" decoding="async"
    onError={() => setFailed(true)} draggable={false} /></div>;
}

export function ItemIcon({ id, version: gameVersion, size = 26, meta, time }: { id?: number | null; version?: string | null; size?: number; meta?: Row; time?: string }) {
  if (!id) return <span className="item-slot blank" style={{ width: size, height: size }} aria-label="Empty item slot" />;
  const item = meta?.items?.[String(id)];
  const title = item ? item.name + (item.gold ? ` · ${item.gold}g` : "") + (item.plaintext ? "\n" + item.plaintext : "") : "Item " + id;
  return <span className="item-wrap tipped" tabIndex={0}>
    <Img src={assetUrl("item", gameVersion, id)} alt={item?.name ?? "Item " + id} size={size} className="item" fallback={<small>{id}</small>} title="" />
    <span className="tip item-tip" role="tooltip"><b>{item?.name ?? "Item " + id}</b>{item?.gold ? <em>{item.gold} gold</em> : null}
      {time && <em>{time}</em>}{item?.description ? <span>{item.description.slice(0, 420)}</span> : !item && <span>Name unavailable for this patch.</span>}</span></span>;
}

export function Items({ items, trinket, version: gameVersion, size = 24, meta }: { items?: number[]; trinket?: number; version?: string | null; size?: number; meta?: Row }) {
  return <span className="items">{(items ?? [0, 0, 0, 0, 0, 0]).map((id, index) => <ItemIcon key={index} id={id} version={gameVersion} size={size} meta={meta} />)}
    {trinket !== undefined && <span className="trinket"><ItemIcon id={trinket} version={gameVersion} size={size} meta={meta} /></span>}</span>;
}

export function SpellIcon({ id, version: gameVersion, size = 18, meta }: { id?: number | null; version?: string | null; size?: number; meta?: Row }) {
  if (!id) return <span className="item-slot blank" style={{ width: size, height: size }} />;
  const spell = meta?.summoners?.[String(id)];
  return <Img src={assetUrl("summoner", gameVersion, id)} alt={spell?.name ?? "Summoner spell " + id} size={size} className="spell"
    fallback={<small>{spell?.name?.[0] ?? "?"}</small>} title={spell ? spell.name + (spell.description ? "\n" + spell.description : "") : undefined} />;
}

export function RuneIcon({ id, version: gameVersion, size = 18, meta, className }: { id?: number | null; version?: string | null; size?: number; meta?: Row; className?: string }) {
  if (!id) return <span className="item-slot blank" style={{ width: size, height: size }} />;
  const rune = meta?.runes?.[String(id)];
  const shard = meta?.shards?.[String(id)];
  if (shard && !rune) return <span className="shard" title={shard}>{shard}</span>;
  return <Img src={assetUrl("rune", gameVersion, id)} alt={rune?.name ?? "Rune " + id} size={size} className={cls("rune", className)} round
    fallback={<small>R</small>} title={rune ? rune.name + (rune.description ? "\n" + rune.description : "") : undefined} />;
}

export function AbilityIcon({ champion, slot, version: gameVersion, size = 22, title }: { champion?: string | number | null; slot: string; version?: string | null; size?: number; title?: string }) {
  if (champion == null) return <span className="ability-key">{slot}</span>;
  return <span className="ability"><Img src={assetUrl("ability", gameVersion, champion + "-" + slot)} alt={slot} size={size} fallback={<b>{slot}</b>} title={title ?? slot} />
    <em>{slot}</em></span>;
}

export function ProfileIcon({ id, version: gameVersion, size = 40 }: { id?: number | null; version?: string | null; size?: number }) {
  if (id == null) return <span className="asset fallback" style={{ width: size, height: size }}>RL</span>;
  return <Img src={assetUrl("profileicon", gameVersion, id)} alt="Profile icon" size={size} className="profile" fallback="RL" />;
}

const ROLE_PATHS: Row = {
  TOP: "M3 3h11l-3 3H6v5l-3 3z M8 8h5v5H8z M21 21H10l3-3h5v-5l3-3z",
  JUNGLE: "M12 2c-1 4-4 6-4 10 0 2 1 4 2 5l-3 5c3-2 4-4 5-6 1 2 2 4 5 6l-3-5c1-1 2-3 2-5 0-4-3-6-4-10z",
  MIDDLE: "M3 21l3-3V6l-3 3z M21 3l-3 3v12l3-3z M6 21L21 6V3h-1L3 20v1z",
  BOTTOM: "M21 21V10l-3 3v5h-5l-3 3z M11 11h5v5h-5z M3 3h11l-3 3H6v5l-3 3z",
  UTILITY: "M8 4h8l-1 3h-6z M12 8l3 3-3 9-3-9z M3 9h5l2 2-4 2zM21 9h-5l-2 2 4 2z",
};
export function RoleIcon({ role, size = 16, label = true }: { role?: string | null; size?: number; label?: boolean }) {
  const path = role ? ROLE_PATHS[role] : null;
  const names: Row = { TOP: "Top", JUNGLE: "Jungle", MIDDLE: "Mid", BOTTOM: "Bot", UTILITY: "Support", UNKNOWN: "No role" };
  return <span className="role-icon" title={role ? names[role] ?? role : "Role unavailable"}>
    <svg viewBox="0 0 24 24" width={size} height={size} aria-hidden="true">{path ? <path d={path} fill="currentColor" fillRule="evenodd" opacity=".9" />
      : <circle cx="12" cy="12" r="5" fill="none" stroke="currentColor" />}</svg>{label && <span>{role ? names[role] ?? role : "—"}</span>}</span>;
}
