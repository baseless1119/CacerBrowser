import { useLayoutEffect, useRef, useState } from "react";
import { proxyNodes, proxySources, type ProxyCore, type ProxyNode, type ProxySource } from "../api";
import type { useDialogs } from "./useDialogs";

/** Create, edit and the expanded list share the same version of a source. */
export function useSources(dialogs: ReturnType<typeof useDialogs>) {
  const [proxySourceList, setProxySourceList] = useState<ProxySource[]>([]);
  const [proxyCore, setProxyCore] = useState<ProxyCore | null>(null);
  const [proxyLoaded, setProxyLoaded] = useState(false);
  const [expandedSub, setExpandedSub] = useState<string | null>(null);
  const [subNodeCache, setSubNodeCache] = useState<Record<string, ProxyNode[]>>({});
  const expandedRef = useRef<string | null>(null);
  const cacheRef = useRef<Record<string, ProxyNode[]>>({});
  const versions = useRef(new Map<string, number>());
  const overview = useRef(0);
  const last = useRef<ProxySource[]>([]);

  useLayoutEffect(() => { expandedRef.current = expandedSub; }, [expandedSub]);
  useLayoutEffect(() => { cacheRef.current = subNodeCache; }, [subNodeCache]);

  function publishNodes(name: string, nodes?: ProxyNode[]) {
    versions.current.set(name, (versions.current.get(name) ?? 0) + 1);
    const nextCache = { ...cacheRef.current };
    if (nodes) nextCache[name] = nodes;
    else delete nextCache[name];
    cacheRef.current = nextCache;
    setSubNodeCache(nextCache);
  }

  function invalidateSources() {
    ++overview.current;
    for (const name of versions.current.keys()) publishNodes(name);
    expandedRef.current = null;
    setExpandedSub(null);
    setProxyLoaded(false);
    last.current = [];
    setProxySourceList([]);
  }

  async function loadNodes(name: string) {
    if (!name) return;
    const version = (versions.current.get(name) ?? 0) + 1;
    versions.current.set(name, version);
    try {
      const result = await proxyNodes(name);
      if (version === versions.current.get(name)) publishNodes(name, result.nodes);
    } catch (e) {
      if (version !== versions.current.get(name)) return;
      publishNodes(name);
      setExpandedSub((open) => open === name ? null : open);
      dialogs.showError(e, "读取节点失败");
    }
  }

  async function loadProxy(changed?: { name: string; nodes: ProxyNode[] }) {
    const request = ++overview.current;
    if (changed) publishNodes(changed.name, changed.nodes);
    try {
      const result = await proxySources();
      if (request !== overview.current) return;
      for (const prev of last.current) {
        const next = result.sources.find((s) => s.name === prev.name);
        if (!next) {
          publishNodes(prev.name);
          setExpandedSub((open) => open === prev.name ? null : open);
        } else if (next.name !== changed?.name && (next.updated_at !== prev.updated_at || next.nodes !== prev.nodes)) {
          const wasExpanded = expandedRef.current === prev.name;
          const wasCached = Boolean(cacheRef.current[prev.name]);
          publishNodes(prev.name);
          if (wasExpanded || wasCached) void loadNodes(prev.name);
        }
      }
      last.current = result.sources;
      setProxySourceList(result.sources);
      setProxyCore(result.core);
      setProxyLoaded(true);
    } catch (e) {
      if (request !== overview.current) return;
      setProxyLoaded(false);
      dialogs.showError(e, "读取代理配置失败");
    }
  }

  function toggleSubNodes(name: string) {
    if (expandedRef.current === name) { setExpandedSub(null); return; }
    setExpandedSub(name);
    if (!cacheRef.current[name]) void loadNodes(name);
  }

  return { proxySourceList, proxyCore, setProxyCore, proxyLoaded, expandedSub, subNodeCache,
    loadProxy, invalidateSources, loadNodes, toggleSubNodes, publishNodes };
}
