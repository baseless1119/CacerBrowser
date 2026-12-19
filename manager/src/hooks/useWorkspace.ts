import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { isTauri } from "@tauri-apps/api/core";
import type { Identity, EditRequest } from "../api";
import type { NetChoice } from "../components/IdentityForm";
import type { View } from "../constants";
import type { useDialogs } from "./useDialogs";

export function editSnapshot(it: Identity): { data: EditRequest; choice: NetChoice } {
  return {
    choice: it.network_mode === "direct" ? "direct" : it.proxy_source && it.proxy_node ? "sub" : "custom",
    data: {
      name: it.name, note: it.note, os: it.os, country: it.country,
      network: it.network_mode === "direct" ? "direct" : "proxy",
      proxy_server: it.proxy_server ?? "",
      proxy_source: it.proxy_source ?? "",
      proxy_node: it.proxy_node ?? "",
      ui_locale: it.ui_locale ?? "",
      memory_cache: it.memory_cache ?? true,
      disabled_extensions: it.disabled_extensions ?? [],
    },
  };
}

export function useWorkspace() {
  const [view, changeView] = useState<View>("environments");
  const listScroll = useRef(0);
  const setView = (next: View) => {
    if (view === next) return;
    if (view === "environments") listScroll.current = window.scrollY;
    changeView(next);
  };
  useLayoutEffect(() => {
    window.scrollTo(0, view === "environments" ? listScroll.current : 0);
  }, [view]);
  const resetListScroll = () => {
    listScroll.current = 0;
    window.scrollTo(0, 0);
  };
  return { view, setView, resetListScroll };
}

export function useCloseGuard(dialogs: ReturnType<typeof useDialogs>, dirty: boolean, busy: boolean) {
  const state = useRef({ dirty, busy });
  const asking = useRef(false);
  const { showConfirm, showThrottledError } = dialogs;
  useLayoutEffect(() => { state.current = { dirty, busy }; }, [dirty, busy]);

  const confirmLeave = useCallback(async (install = false) => {
    if (asking.current) return false;
    const current = state.current;
    if (!current.dirty && !current.busy) return true;
    asking.current = true;
    try {
      const lines = [];
      if (current.dirty) lines.push("新建或编辑的环境仍有未保存内容，关闭管理器后无法找回。");
      if (current.busy) lines.push("还有任务进行中。关闭后可能中断任务或无法显示执行结果。");
      const result = await showConfirm({
        title: install ? "放弃未保存内容并安装更新？" : "确定关闭管理器？",
        message: lines.join("\n"),
        confirmLabel: install ? "放弃并安装" : "仍然关闭",
        cancelLabel: "返回工作台",
        danger: true,
      });
      return result.confirmed;
    } finally {
      asking.current = false;
    }
  }, [showConfirm]);

  useEffect(() => {
    if (!isTauri()) return;
    let disposed = false;
    const subscription = getCurrentWindow().onCloseRequested(async (event) => {
      if (disposed || !await confirmLeave()) event.preventDefault();
    });
    void subscription.catch(showThrottledError);
    return () => {
      disposed = true;
      void subscription.then((unsubscribe) => unsubscribe()).catch(showThrottledError);
    };
  }, [confirmLeave, showThrottledError]);
  return confirmLeave;
}
