import { Fragment, useMemo, useRef, useState } from "react";
import { ChevronDown, Copy, File, FileArchive, FileImage, FileSpreadsheet, FileText, FolderOpen, RefreshCw, Trash2 } from "lucide-react";
import type { DownloadRecord } from "../api";
import { formatSize } from "../constants";
import { DownloadIcon, SearchIcon } from "../components/Icons";
import "./DownloadsView.css";

interface DownloadsViewProps {
  items: DownloadRecord[];
  loading: boolean;
  error: string;
  clearing: boolean;
  onRefresh: () => void;
  query: string;
  setQuery: (value: string) => void;
  filter: DownloadFilter;
  setFilter: (value: DownloadFilter) => void;
  onRemove: (record?: DownloadRecord) => Promise<boolean>;
  onCopy: (path: string) => void;
  onOpen: (path: string) => void;
  onReveal: (path: string) => void;
}

const filters = { all: "全部", available: "已完成", missing: "文件不在原处", failed: "下载失败" } as const;
export type DownloadFilter = keyof typeof filters;
const states = { available: "online", missing: "offline", failed: "failed" };

function fileState(item: DownloadRecord) {
  if (item.status === "failed") return "failed";
  return item.exists && item.path ? "available" : "missing";
}

function FileLabel({ name }: { name: string }) {
  const suffix = /\.[a-z\d]{1,10}$/i.exec(name);
  const ext = suffix?.index ? suffix[0] : "";
  const type = ext.slice(1).toLowerCase();
  const [Glyph, color] =
    /^(xlsx?|csv|ods)$/.test(type) ? [FileSpreadsheet, "green"] as const :
    /^(zip|7z|tar|rar|gz)$/.test(type) ? [FileArchive, "orange"] as const :
    /^(png|webp|jpe?g|gif|svg)$/.test(type) ? [FileImage, "purple"] as const :
    /^(pdf|txt|md|docx?)$/.test(type) ? [FileText, "blue"] as const : [File, "plain"] as const;
  return (
    <>
      <span className={`dl-icon ${color}`}><Glyph size={17} aria-hidden /></span>
      <span className="dl-name">
        <span className="dl-ellipsis">{ext ? name.slice(0, -ext.length) : name}</span>
        {ext && <span>{ext}</span>}
      </span>
    </>
  );
}

export default function DownloadsView({
  items, loading, error, clearing, query, setQuery, filter, setFilter,
  onRefresh, onRemove, onOpen, onReveal, onCopy,
}: DownloadsViewProps) {
  const heading = useRef<HTMLHeadingElement>(null);
  const panel = useRef<HTMLElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const [expanded, setExpanded] = useState<string | null>(null);
  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    return items.filter((item) => (filter === "all" || fileState(item) === filter) &&
      (!q || [item.filename, item.path, item.directory, item.identity_name, item.identity_id]
        .some((s) => s?.toLowerCase().includes(q))));
  }, [items, query, filter]);

  function changeFilter(next: DownloadFilter, text: string) {
    setFilter(next);
    setQuery(text);
    setExpanded(null);
    window.scrollTo(0, 0);
  }

  async function remove(item?: DownloadRecord) {
    const index = item ? visible.indexOf(item) : -1;
    if (!(await onRemove(item))) return;
    setExpanded(null);
    if (!item) { setQuery(""); setFilter("all"); }
    requestAnimationFrame(() => {
      const buttons = panel.current?.querySelectorAll<HTMLButtonElement>(".dl-file");
      const next = buttons?.[index] || buttons?.[index - 1];
      (next ?? heading.current)?.focus();
    });
  }

  return (
    <>
      <div className="page-heading">
        <h1 ref={heading} tabIndex={-1}>下载记录</h1>
        <div className="row-actions">
          <button className="secondary" onClick={onRefresh} disabled={loading || clearing}>
            <RefreshCw size={14} aria-hidden />刷新
          </button>
          {items.length > 0 && (
            <button className="secondary danger-text" onClick={() => remove()} disabled={clearing || !!error}>
              <Trash2 size={14} aria-hidden />清空全部记录
            </button>
          )}
        </div>
      </div>
      <section ref={panel} className="panel downloads-panel" aria-label="下载记录列表">
        {error && <div role="alert" className="dl-error">{error} 请刷新重试。</div>}
        {items.length === 0 ? (
          <div className="empty">
            <div className="empty-mark"><DownloadIcon size={28} /></div>
            <h3>{error ? "无法读取下载记录" : loading ? "正在读取下载记录…" : "暂无下载记录"}</h3>
            {!error && !loading && <p>浏览器中下载的文件会显示在这里，可直接打开文件或定位到文件夹。</p>}
          </div>
        ) : (
          <>
            <div className="toolbar">
              <div className="search-box">
                <SearchIcon size={15} />
                <input ref={search} aria-label="搜索下载记录" placeholder="搜索文件名、路径或来源环境" value={query}
                  onChange={(e) => changeFilter(filter, e.target.value)} />
                {query && <button className="search-clear" onClick={() => { changeFilter(filter, ""); search.current?.focus(); }} aria-label="清空搜索">×</button>}
              </div>
              <div className="toolbar-right">
                <span className="result-count" aria-live="polite">{visible.length === items.length ? `共 ${items.length} 条` : `${visible.length} / ${items.length} 条`}</span>
                <select aria-label="按下载状态筛选" value={filter} onChange={(e) => changeFilter(e.target.value as DownloadFilter, query)}>
                  {Object.entries(filters).map(([key, label]) => <option key={key} value={key}>{key === "all" ? "全部状态" : label}</option>)}
                </select>
              </div>
            </div>
            {visible.length === 0 ? (
              <div className="empty">
                <h3>没有匹配的记录</h3>
                <button className="secondary" onClick={() => { changeFilter("all", ""); search.current?.focus(); }}>重置筛选</button>
              </div>
            ) : (
              <table className="dl-table" aria-label="下载文件">
                <thead>
                  <tr>
                    <th scope="col">文件</th>
                    <th scope="col" className="dl-size">大小</th>
                    <th scope="col" className="dl-source">来源环境</th>
                    <th scope="col" className="dl-status">状态</th>
                    <th scope="col" className="dl-time">下载时间</th>
                    <th scope="col" className="dl-actions">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {visible.map((item) => {
                    const state = fileState(item);
                    const name = item.filename || "未命名文件";
                    const source = item.identity_name || item.identity_id || "—";
                    const size = item.size != null && (item.size > 0 || (item.size === 0 && state === "available")) ? formatSize(item.size) : "—";
                    const [date, time] = (item.at || "—").split(/[T ]/);
                    const open = item.id === expanded;
                    const available = state === "available";
                    const reveal = available ? item.path : item.directory || item.path;
                    const label = available ? "定位文件" : "打开所在目录";
                    return (
                      <Fragment key={item.id}>
                        <tr className={open ? "dl-expanded" : ""}>
                          <td>
                            <button className="dl-file" title={item.path || name} aria-expanded={open}
                              aria-label={`${open ? "收起" : "查看"}文件详情 ${name}`}
                              onClick={() => setExpanded(open ? null : item.id)}>
                              <FileLabel name={name} />
                              <span className="dl-meta">
                                <span className="dl-inline-size">{size}</span>
                                <span className="dl-ellipsis dl-directory">{item.directory || "—"}</span>
                                <span className="dl-ellipsis dl-inline-source">{source}</span>
                              </span>
                              <ChevronDown className="dl-toggle" size={13} aria-hidden />
                            </button>
                          </td>
                          <td className="dl-size">{size}</td>
                          <td className="dl-source"><span className="dl-ellipsis" title={source}>{source}</span></td>
                          <td className="dl-status"><span className={`status ${states[state]}`}><i />{filters[state]}</span></td>
                          <td className="dl-time" title={item.at}>
                            <span className="dl-ellipsis">{date}</span>
                            <small>{time?.slice(0, 8)}</small>
                          </td>
                          <td className="dl-actions">
                            <div className="row-actions">
                              {available && <button className="secondary" aria-label={`打开文件 ${name}`} onClick={() => onOpen(item.path)}>打开</button>}
                              <button className="icon-button" disabled={!reveal} title={label}
                                aria-label={`${label} ${name}`} onClick={() => onReveal(reveal)}>
                                <FolderOpen size={17} aria-hidden />
                              </button>
                            </div>
                          </td>
                        </tr>
                        {open && (
                          <tr className="dl-detail">
                            <td colSpan={6}>
                              <dl>
                                <dt>文件名</dt><dd>{name}</dd>
                                <dt>保存位置</dt><dd>{item.path || item.directory || "—"}</dd>
                                <dt>来源环境</dt><dd>{source}</dd>
                                <dt>下载时间</dt><dd>{item.at || "—"} · {size}</dd>
                              </dl>
                              <div className="dl-detail-actions">
                                {reveal && <button className="secondary" onClick={() => onCopy(item.path || item.directory)}>
                                  <Copy size={13} aria-hidden />复制保存位置
                                </button>}
                                <button className="secondary danger-text" disabled={clearing || !!error} onClick={() => remove(item)}>
                                  <Trash2 size={13} aria-hidden />移除此条记录
                                </button>
                              </div>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            )}
          </>
        )}
      </section>
    </>
  );
}
