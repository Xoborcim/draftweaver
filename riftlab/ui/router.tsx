import React, { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

/* Hash router with in-app history, per-entry scroll restoration and Electron-safe in-page navigation. */

export type Location = { path: string; params: URLSearchParams; href: string; key: string };
type Router = {
  location: Location; go(to: string, options?: { replace?: boolean }): void; back(): void; forward(): void;
  canBack: boolean; canForward: boolean; setParams(update: Record<string, string | number | null | undefined | boolean>, replace?: boolean): void;
  crumbs: Crumb[]; setCrumbs(crumbs: Crumb[]): void;
};
export type Crumb = { label: React.ReactNode; to?: string };

const RouterContext = createContext<Router>(null as any);
export const useRouter = () => useContext(RouterContext);
const scrolls = new Map<string, number>();
let counter = 0;
const newKey = () => Date.now().toString(36) + (counter++).toString(36);

function parse(hash: string, key: string): Location {
  const raw = hash.replace(/^#/, "") || "/overview";
  const [path, search = ""] = raw.split("?");
  return { path: path || "/overview", params: new URLSearchParams(search), href: raw, key };
}

export function RouterProvider({ children, scroller }: { children: React.ReactNode; scroller: React.RefObject<HTMLElement | null> }) {
  const [location, setLocation] = useState(() => {
    const key = (history.state && history.state.key) || newKey();
    if (!history.state?.key) history.replaceState({ key, index: 0 }, "", location_hash());
    return parse(window.location.hash, key);
  });
  const [stack, setStack] = useState({ index: history.state?.index ?? 0, max: history.state?.index ?? 0 });
  const [crumbs, setCrumbs] = useState<Crumb[]>([]);
  const pendingRestore = useRef<string | null>(null);
  const current = useRef(location);
  current.current = location;

  const saveScroll = () => { if (scroller.current) scrolls.set(current.current.key, scroller.current.scrollTop); };

  useEffect(() => {
    const pop = (event: PopStateEvent) => {
      saveScroll();
      const key = event.state?.key || newKey();
      const index = event.state?.index ?? 0;
      setStack(s => ({ index, max: Math.max(s.max, index) }));
      pendingRestore.current = key;
      setLocation(parse(window.location.hash, key));
    };
    window.addEventListener("popstate", pop);
    return () => window.removeEventListener("popstate", pop);
  }, []);

  useLayoutEffect(() => {
    const element = scroller.current;
    if (!element) return;
    if (pendingRestore.current === location.key) {
      const target = scrolls.get(location.key) ?? 0;
      let attempts = 0;
      const restore = () => {
        element.scrollTop = target;
        if (Math.abs(element.scrollTop - target) > 2 && attempts++ < 30) requestAnimationFrame(restore);
      };
      restore();
      pendingRestore.current = null;
    }
  }, [location]);

  const go = useCallback((to: string, options: { replace?: boolean } = {}) => {
    const target = to.startsWith("#") ? to.slice(1) : to;
    if (target === current.current.href && !options.replace) return;
    saveScroll();
    const key = options.replace ? current.current.key : newKey();
    if (options.replace) {
      history.replaceState({ key, index: history.state?.index ?? 0 }, "", "#" + target);
    } else {
      const index = (history.state?.index ?? 0) + 1;
      history.pushState({ key, index }, "", "#" + target);
      setStack({ index, max: index });
      if (scroller.current) scroller.current.scrollTop = 0;
    }
    setLocation(parse("#" + target, key));
  }, []);

  const setParams = useCallback((update: Record<string, any>, replace = true) => {
    const params = new URLSearchParams(current.current.params);
    for (const [name, value] of Object.entries(update)) {
      if (value === null || value === undefined || value === "" || value === false) params.delete(name);
      else params.set(name, String(value));
    }
    const text = params.toString();
    go(current.current.path + (text ? "?" + text : ""), { replace });
  }, [go]);

  const value = useMemo<Router>(() => ({
    location, go, setParams, back: () => history.back(), forward: () => history.forward(),
    canBack: stack.index > 0, canForward: stack.index < stack.max, crumbs, setCrumbs,
  }), [location, go, setParams, stack, crumbs]);
  return <RouterContext.Provider value={value}>{children}</RouterContext.Provider>;
}

function location_hash() { return window.location.hash || "#/overview"; }

export function Link({ to, children, className, title, onClick, ...data }: { to: string; children: React.ReactNode; className?: string; title?: string; onClick?(event: React.MouseEvent): void; [data: `data-${string}`]: string | undefined }) {
  const { go } = useRouter();
  return <a href={"#" + to} className={className} title={title} {...data} onClick={event => {
    event.stopPropagation();
    onClick?.(event);
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey) return;
    event.preventDefault();
    go(to);
  }}>{children}</a>;
}

export function useCrumbs(crumbs: Crumb[], deps: unknown[]) {
  const { setCrumbs } = useRouter();
  useEffect(() => { setCrumbs(crumbs); return () => setCrumbs([]); }, deps);
}

export const routes = {
  match: (id: string, tab?: string, t?: number) => "/match/" + encodeURIComponent(id) + (tab || t != null ? "?" + new URLSearchParams({ ...(tab ? { tab } : {}), ...(t != null ? { t: String(t) } : {}) }) : ""),
  champion: (name: string, extra = "") => "/champion/" + encodeURIComponent(name) + extra,
  player: (key: string) => "/player/" + encodeURIComponent(key),
  matches: (params: Record<string, any> = {}) => {
    const search = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) if (v != null && v !== "") search.set(k, String(v));
    const text = search.toString();
    return "/matches" + (text ? "?" + text : "");
  },
};
