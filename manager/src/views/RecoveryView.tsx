import { useCallback, useEffect, useRef, useState } from "react";
import { ArchiveRestore, FolderOpen, History, RefreshCw, Trash2 } from "lucide-react";
import { pickDialog, purgeEntry, recoveryList, restoreEntry, revealPath, type RecoveryEntry } from "../api";
import { cleanError } from "../constants";
import type { useDialogs } from "../hooks/useDialogs";

const labels = { trash: "已移除", snapshot: "重建快照", legacy: "旧版留存" };
const descriptions = {
  trash: "保留原配置和浏览资料，常规备份会跳过这里的内容。恢复时不会覆盖同 ID 的环境。",
  snapshot: "每个环境保留最近 3 份重建前的快照。恢复会新建一个环境，当前环境保持原样。",
  legacy: "旧版移除环境时留下了浏览资料。选择同 ID 的原身份包可补回配置，包内的浏览资料不会覆盖本地内容。",
};

function stamp(raw: string) {
  return raw ? `${raw.slice(0, 4)}-${raw.slice(4, 6)}-${raw.slice(6, 8)} ${raw.slice(8, 10)}:${raw.slice(10, 12)}:${raw.slice(12)}` : "";
}

export default function RecoveryView({ dialogs, pending, onApply, onView, initialKind }: {
  dialogs: ReturnType<typeof useDialogs>;
  pending: boolean;
  onApply: (operation: () => Promise<void>, errorTitle: string) => Promise<boolean>;
  onView: (id: string) => void;
  initialKind: RecoveryEntry["kind"];
}) {
  const [kind, setKind] = useState(initialKind);
  useEffect(() => { setKind(initialKind); }, [initialKind]);
  const [entries, setEntries] = useState<RecoveryEntry[]>([]);
  const [asking, setAsking] = useState(false);
  const busy = pending || asking;
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [restored, setRestored] = useState<{ id: string; name: string } | null>(null);
  const current = useRef(0);
  const load = useCallback(async () => {
    const request = ++current.current;
    setLoading(true);
    try {
      const rows = await recoveryList();
      if (request !== current.current) return;
      setEntries(rows);
      setError("");
    } catch (e) {
      if (request === current.current) setError(cleanError(e));
    } finally {
      if (request === current.current) setLoading(false);
    }
  }, []);
  useEffect(() => {
    if (!pending) void load();
    return () => { ++current.current; };
  }, [load, pending]);

  async function apply(entry: RecoveryEntry, permanent: boolean) {
    if (busy || loading) return;
    const asCopy = entry.kind === "snapshot" || entry.conflict;
    setAsking(true);
    setRestored(null);
    try {
      if (permanent) {
        const { confirmed } = await dialogs.showConfirm({
          danger: true, title: "永久删除这份资料？",
          message: `将彻底清除「${entry.name}」在 ${stamp(entry.stamp)} 保存的这份配置与浏览资料。其他快照和现有环境不受影响。此操作无法撤销。`,
          confirmLabel: "永久删除",
        });
        if (!confirmed) return;
        const removed = await onApply(async () => { await purgeEntry(entry); }, "永久删除资料失败");
        if (removed) dialogs.showToast("已永久删除所选资料");
      } else {
        let archive: string | undefined;
        if (entry.kind === "legacy") {
          const path = await pickDialog({ kind: "open_file", title: "选择原环境身份包", filter: "身份包 (*.sfx)|*.sfx", defaultDir: "packs" });
          if (!path) return;
          archive = path;
        }
        if (asCopy || archive) {
          const { confirmed } = await dialogs.showConfirm({
            title: archive ? "补回原环境配置？" : "恢复为新环境？",
            message: archive ? `仅从身份包读取 ID 为 ${entry.id} 的配置，保留原目录中的浏览资料。`
              : `将复制「${entry.name}」的配置和浏览资料，使用新的 ID。原资料保留，现有环境不会被替换。`,
            confirmLabel: archive ? "核对并恢复" : "恢复为新环境",
          });
          if (!confirmed) return;
        }
        await onApply(async () => {
          const result = await restoreEntry(entry, asCopy, archive);
          setRestored(result);
        }, "恢复环境失败");
      }
    } catch (e) {
      dialogs.showError(e, permanent ? "删除未完成，请核对保留的资料" : "恢复失败");
      await load();
    } finally {
      setAsking(false);
    }
  }

  const rows = entries.filter((item) => item.kind === kind);
  return (
    <>
      <div className="page-heading">
        <h1>回收站与快照</h1>
        <button className="secondary" disabled={busy || loading} onClick={load}><RefreshCw size={14} />刷新</button>
      </div>
      {restored && <div role="status" className="work-notice success">
        <span>已恢复「{restored.name}」</span><button className="secondary" onClick={() => onView(restored.id)}>查看环境</button>
      </div>}
      <section className="panel">
        <div className="toolbar">
          <div role="group" aria-label="资料类型" className="filter-pills">
            {(Object.keys(labels) as RecoveryEntry["kind"][]).map((tab) =>
              <button key={tab} className={`filter-pill ${tab === kind ? "active" : ""}`} aria-pressed={tab === kind}
                onClick={() => setKind(tab)}>{labels[tab]} <span>{entries.filter((item) => item.kind === tab).length}</span></button>
            )}
          </div>
        </div>
        <p className="work-info">{descriptions[kind]}</p>
        {pending && <p className="work-info" role="status">正在处理资料，任务完成后会自动刷新。</p>}
        {error ? <div className="work-info" role="alert">{error}</div> : rows.length === 0 ? (
          <div className="empty">
            <div className="empty-mark"><History size={25} /></div>
            <h3>{loading ? "正在核对本地资料…" : `没有${labels[kind]}的资料`}</h3>
          </div>
        ) : rows.map((entry) => (
          <div key={entry.key} className="work-line">
            <div className="work-label">
              <strong>{entry.name}</strong>
              <span>{entry.stamp && stamp(entry.stamp) + " · "}{entry.id}
                {entry.conflict && kind === "trash" && " · 原 ID 已被占用"}
                {!entry.valid && " · 请先核对原目录"}
              </span>
            </div>
            <div className="row-actions">
              <button className="icon-button" title="打开所在目录" aria-label={`打开目录 ${entry.name}`}
                onClick={() => revealPath(entry.path).catch((e) => dialogs.showError(e))}><FolderOpen size={16} /></button>
              <button className="secondary" disabled={busy || loading || !entry.valid} onClick={() => apply(entry, false)}>
                <ArchiveRestore size={14} />{kind === "legacy" ? "选择原身份包" : entry.conflict || kind === "snapshot" ? "恢复为新环境" : "恢复"}
              </button>
              {kind !== "legacy" && <button className="icon-button danger-text" title="永久删除这份资料" aria-label={`永久删除 ${entry.name}`}
                disabled={busy || loading || !entry.valid} onClick={() => apply(entry, true)}><Trash2 size={16} /></button>}
            </div>
          </div>
        ))}
      </section>
    </>
  );
}
