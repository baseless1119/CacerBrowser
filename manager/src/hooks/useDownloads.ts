import { useCallback, useEffect, useRef, useState } from "react";
import { clearDownloads, listDownloads, openPath, revealPath, type DownloadRecord } from "../api";
import { cleanError } from "../constants";
import { copyText } from "../Dialog";
import type { useDialogs } from "./useDialogs";
import type { DownloadFilter } from "../views/DownloadsView";

export function useDownloads(dialogs: ReturnType<typeof useDialogs>, visible: boolean, poll: boolean) {
  const [items, setItems] = useState<DownloadRecord[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [clearing, setClearing] = useState(false);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<DownloadFilter>("all");
  const reading = useRef<Promise<void> | null>(null);
  const writing = useRef(false);
  const asking = useRef(false);

  const load = useCallback(() => {
    if (writing.current) return Promise.resolve();
    if (reading.current) return reading.current;
    setLoading(true);
    const request = listDownloads().then((rows) => {
      if (reading.current !== request) return;
      setItems(rows);
      setError("");
    }).catch((e) => {
      if (reading.current === request) setError(cleanError(e));
    }).finally(() => {
      if (reading.current === request) {
        reading.current = null;
        setLoading(false);
      }
    });
    reading.current = request;
    return request;
  }, []);

  // Load once for the sidebar badge, then on entry and when the app is visible.
  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    if (!visible) return;
    void load();
    const refresh = () => { if (!document.hidden) void load(); };
    const timer = poll ? window.setInterval(refresh, 3000) : undefined;
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [visible, poll, load]);

  async function remove(record?: DownloadRecord) {
    if (asking.current || writing.current || !items.length || error) return false;
    // Capture exactly what was on screen before showing a modal. Polling can
    // continue while the user reads it and other windows can finish downloads.
    const ids = new Set(record ? [record.id] : items.map((item) => item.id));
    asking.current = true;
    try {
      const answer = await dialogs.showConfirm({
        title: record ? "移除这条下载记录？" : "清空全部下载记录？",
        message: record
          ? `仅移除「${record.filename || "未命名文件"}」的这条记录。电脑上的文件会保留。`
          : `将清空所有环境的下载记录（当前共 ${ids.size} 条），包括筛选以外的记录。电脑上的文件会保留。`,
        confirmLabel: record ? "移除记录" : "清空全部记录",
        danger: true,
      });
      if (!answer.confirmed) return false;
      reading.current = null;
      writing.current = true;
      setClearing(true);
      try {
        const { removed } = await clearDownloads([...ids]);
        setItems((old) => old.filter((row) => !ids.has(row.id)));
        dialogs.showToast(removed ? `已移除 ${removed} 条下载记录` : "记录已在其他窗口移除");
        return true;
      } finally {
        writing.current = false;
        setClearing(false);
        await load();
      }
    } catch (e) {
      dialogs.showError(e, "移除下载记录失败");
      return false;
    } finally {
      asking.current = false;
    }
  }

  async function locate(path: string, reveal: boolean) {
    try {
      await (reveal ? revealPath(path) : openPath(path));
    } catch (e) {
      dialogs.showError(e, reveal ? "无法定位文件" : "无法打开文件");
      void load();
    }
  }

  return {
    items, loading, error, clearing, query, setQuery, filter, setFilter,
    onRefresh: load, onRemove: remove,
    onOpen: (path: string) => locate(path, false),
    onReveal: (path: string) => locate(path, true),
    onCopy: async (path: string) => {
      if (await copyText(path)) dialogs.showToast("已复制保存位置");
      else dialogs.showToast("复制失败，请选中保存位置手动复制", "warning");
    },
  };
}
