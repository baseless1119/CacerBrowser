import { useEffect, useLayoutEffect, useMemo, useRef, useState, type DragEvent, type MouseEvent as ReactMouseEvent } from "react";
import { ChevronLeft, ChevronRight, FileWarning, Network } from "lucide-react";
import type { Identity } from "../api";
import { APP_ICON, EVENT_LABEL, OS_LABELS, inlineNote } from "../constants";
import Flag from "../Flag";
import InfoTip from "../InfoTip";
import { MoreIcon, OsIcon, PlusIcon, SearchIcon } from "../components/Icons";
import { PendingButton } from "../components/Ui";

const pageSize = 50;
const filters = { all: "全部", running: "运行中", starting: "启动中", stopped: "已停止", issue: "待处理" };
export interface EnvQuery {
  search: string;
  filter: keyof typeof filters;
  proxy: boolean;
  page: number;
}
export const defaultQuery: EnvQuery = { search: "", filter: "all", proxy: false, page: 0 };

export function isUnknown(it: Identity) {
  return !["running", "starting", "stopped"].includes(it.status ?? "") ||
    (it.status === "stopped" && it.running) || (it.status === "running" && !it.running);
}
export function isActive(it: Identity) {
  return !isUnknown(it) && (it.status === "starting" || it.running);
}

export function displayName(it: Identity) {
  return it.name ? `${it.name} · ${it.id.slice(-6)}` : it.id;
}
export function networkLabel(it: Identity) {
  if (it.damaged) return "—";
  return it.network_mode === "direct" ? "直连" : it.proxy_node || "手动代理";
}

export default function EnvironmentsView(props: {
  identities: Identity[];
  loading?: boolean;
  busy: Set<string>;
  onCreate: () => void;
  onImport: () => void;
  onLaunch: (id: string) => void;
  onStop: (id: string) => void;
  onHibernate?: (id: string) => void;
  onHibernateSelected?: (items: Identity[]) => void;
  onStaggerLaunch?: (items: Identity[]) => void;
  query: EnvQuery;
  onQuery: (next: EnvQuery) => void;
  verified: boolean;
  ready: boolean;
  failed: boolean;
  problems: Record<string, string>;
  stopping: Set<string>;
  onStopSelected: (items: Identity[]) => void;
  onEdit: (it: Identity) => void;
  onClone: (it: Identity) => void;
  onExport: (it: Identity) => void;
  onExportCookies: (it: Identity) => void;
  onImportCookies: (it: Identity) => void;
  onOpenDir: (it: Identity) => void;
  onDelete: (it: Identity) => void;
  onReorder: (ids: string[]) => void;
  onShowNoteTip: (event: ReactMouseEvent<HTMLSpanElement>, note: string) => void;
  onHideNoteTip: () => void;
}) {
  const { search, filter, proxy } = props.query;
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [dragId, setDragId] = useState<string | null>(null);
  const [dragOverId, setDragOverId] = useState<string | null>(null);
  const [menuOpen, setMenuOpen] = useState<{ id: string; anchor: HTMLButtonElement } | null>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const selectAll = useRef<HTMLInputElement>(null);
  const known = (it: Identity) => props.verified && !isUnknown(it);
  const canChange = props.ready && props.verified && !props.busy.has("stop-all");
  const hasProblem = (it: Identity) => !!props.problems[it.id] || (props.verified && (it.damaged || isUnknown(it) || !!it.last_failure));

  function setQuery(next: Partial<EnvQuery>) {
    setSelected(new Set());
    props.onQuery({ ...props.query, page: 0, ...next });
  }
  const { visible, counts, duplicates } = useMemo(() => {
    const q = search.trim().toLowerCase();
    const counts = { all: 0, running: 0, starting: 0, stopped: 0, issue: 0 };
    const names = new Set<string>();
    const duplicates = new Set<string>();
    const visible = props.identities.filter((it) => {
      if (names.has(it.name)) duplicates.add(it.name);
      names.add(it.name);
      if (proxy && it.network_mode !== "proxy") return false;
      if (q && ![it.id, it.name, it.note, it.country, it.os, OS_LABELS[it.os], it.locale, it.proxy_source, networkLabel(it)]
        .join(" ").toLowerCase().includes(q)) return false;
      counts.all++;
      if (known(it)) counts[it.status as "running" | "starting" | "stopped"]++;
      if (hasProblem(it)) counts.issue++;
      return filter === "all" || (filter === "issue" ? hasProblem(it) : known(it) && it.status === filter);
    });
    return { visible, counts, duplicates };
  }, [props.identities, props.verified, props.problems, search, filter, proxy]);

  const pages = Math.ceil(visible.length / pageSize);
  const page = Math.max(0, Math.min(pages - 1, props.query.page));
  const rows = visible.slice(page * pageSize, (page + 1) * pageSize);
  const active = rows.filter((it) => known(it) && isActive(it));
  const stoppedRows = visible.filter((it) => known(it) && !isActive(it) && !it.damaged);
  const checked = active.filter((it) => selected.has(it.id));
  const menuTarget = rows.find((it) => it.id === menuOpen?.id && !it.damaged);
  const canDrag = canChange && !props.busy.size && !search.trim() && filter === "all" && !proxy &&
    props.identities.length > 1 && !props.identities.some((it) => it.damaged);
  useLayoutEffect(() => {
    if (selectAll.current) selectAll.current.indeterminate = checked.length > 0 && checked.length < active.length;
  }, [checked.length, active.length]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.isComposing || document.querySelector("dialog[open]")) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setMenuOpen(null);
        searchRef.current?.select();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  function closeMenu() {
    menuOpen?.anchor.focus({ preventScroll: true });
    setMenuOpen(null);
  }

  useLayoutEffect(() => {
    if (!menuOpen) return;
    const menu = menuRef.current;
    if (!menu || !menuOpen.anchor.isConnected || !canChange || !menuTarget || !known(menuTarget)) {
      setMenuOpen(null);
      return;
    }
    const place = () => {
      const rect = menuOpen.anchor.getBoundingClientRect();
      if (!menuOpen.anchor.isConnected || rect.bottom < 0 || rect.top > window.innerHeight) {
        setMenuOpen(null);
        return;
      }
      const { width, height } = menu.getBoundingClientRect();
      const top = rect.bottom + 6 + height <= window.innerHeight - 8 ? rect.bottom + 6 : rect.top - height - 6;
      menu.style.left = Math.max(8, Math.min(window.innerWidth - width - 8, rect.right - width)) + "px";
      menu.style.top = Math.max(8, Math.min(window.innerHeight - height - 8, top)) + "px";
    };
    place();
    menu.querySelector<HTMLButtonElement>("button")?.focus({ preventScroll: true });
    const onOutside = (event: Event) => {
      const node = event.target;
      if (node instanceof Node && (menu.contains(node) || menuOpen.anchor.contains(node))) return;
      setMenuOpen(null);
    };
    window.addEventListener("pointerdown", onOutside);
    window.addEventListener("focusin", onOutside);
    window.addEventListener("scroll", place, true);
    window.addEventListener("resize", place);
    return () => {
      window.removeEventListener("pointerdown", onOutside);
      window.removeEventListener("focusin", onOutside);
      window.removeEventListener("scroll", place, true);
      window.removeEventListener("resize", place);
    };
  }, [menuOpen, menuTarget?.id, menuTarget?.status, canChange]);

  function menuKeys(e: React.KeyboardEvent<HTMLDivElement>) {
    if (e.nativeEvent.isComposing) return;
    const buttons = Array.from(e.currentTarget.querySelectorAll("button"));
    const index = buttons.findIndex((b) => b === document.activeElement);
    if (e.key === "Tab") { closeMenu(); return; }
    if (e.key === "Escape") { e.preventDefault(); closeMenu(); return; }
    const destinations: Record<string, number> = {
      ArrowDown: (index + 1) % buttons.length, ArrowUp: (index + buttons.length - 1) % buttons.length,
      Home: 0, End: buttons.length - 1,
    };
    if (Object.hasOwnProperty.call(destinations, e.key)) {
      e.preventDefault();
      buttons[destinations[e.key]]?.focus();
    }
  }

  function startDrag(event: DragEvent<HTMLTableRowElement>, id: string) {
    if (!canDrag) return;
    props.onHideNoteTip();
    setMenuOpen(null);
    setDragId(id);
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", id);
  }
  function overRow(event: DragEvent<HTMLTableRowElement>, id: string) {
    if (!dragId || !canDrag) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    if (dragOverId !== id) setDragOverId(id);
  }
  function dropRow(event: DragEvent<HTMLTableRowElement>, targetId: string) {
    event.preventDefault();
    const sourceId = canDrag ? dragId : null;
    setDragId(null);
    setDragOverId(null);
    if (!sourceId || sourceId === targetId) return;
    const ids = props.identities.map((it) => it.id);
    const from = ids.indexOf(sourceId);
    const to = ids.indexOf(targetId);
    if (from < 0 || to < 0) return;
    const next = [...ids];
    next.splice(from, 1);
    next.splice(to, 0, sourceId);
    props.onReorder(next);
  }

  function renderMenuItem(label: string, callback: (item: Identity) => void, danger = false) {
    return <button type="button" role="menuitem" className={danger ? "danger" : undefined}
      onClick={() => { closeMenu(); if (menuTarget && canChange && known(menuTarget)) callback(menuTarget); }}>
      {label}
    </button>;
  }

  return (
    <>
      <div className="page-heading">
        <div className="heading-with-tip">
          <h1>浏览器环境</h1>
          <InfoTip text="点击名称可编辑。未筛选时可拖动行排序。Ctrl+K 搜索，勾选本页中正在使用的环境可批量停止。" />
        </div>
        <div className="heading-actions">
          {checked.length > 0 && (
            <>
              {props.onHibernateSelected && (
                <button className="secondary" disabled={!canChange || props.busy.size > 0}
                  onClick={() => props.onHibernateSelected!(checked)}>休眠所选 {checked.length} 个</button>
              )}
              <button className="secondary" disabled={!canChange || props.busy.size > 0}
                onClick={() => props.onStopSelected(checked)}>停止所选 {checked.length} 个</button>
            </>
          )}
          {checked.length === 0 && stoppedRows.length >= 2 && props.onStaggerLaunch && (
            <button className="secondary" disabled={!canChange || props.busy.size > 0}
              onClick={() => props.onStaggerLaunch!(stoppedRows)}>错峰启动</button>
          )}
          <PendingButton className="secondary" onClick={props.onImport} disabled={!canChange || props.busy.size > 0}
            busy={props.busy.has("import-file")} idle="导入身份" pending="导入中…" />
          <button className="primary large create-env" onClick={props.onCreate}><PlusIcon size={15} />新建环境</button>
        </div>
      </div>
      <section className="panel env-panel">
        <div className="toolbar">
          <div className="search-box">
            <SearchIcon size={15} />
            <input ref={searchRef} value={search} onChange={(e) => setQuery({ search: e.target.value })}
              aria-label="搜索环境" placeholder="搜索环境、备注、地区 (Ctrl+K)" />
            {search && <button className="search-clear" onClick={() => { setQuery({ search: "" }); searchRef.current?.focus(); }} aria-label="清空搜索">×</button>}
          </div>
          <div className="filter-pills" role="group" aria-label="按状态筛选">
            {(Object.keys(filters) as EnvQuery["filter"][]).map((mode) => (
              (mode !== "issue" || counts.issue || filter === mode) ?
                <button key={mode} aria-pressed={filter === mode} className={`filter-pill ${filter === mode ? "active" : ""}`}
                  disabled={mode !== "all" && !props.verified} onClick={() => setQuery({ filter: mode })}>
                  {filters[mode]} <span>{props.verified || mode === "all" ? counts[mode] : "—"}</span>
                </button> : null
            ))}
          </div>
          <button type="button" aria-pressed={proxy} className={`secondary env-proxy ${proxy ? "chosen" : ""}`} onClick={() => setQuery({ proxy: !proxy })}>
            <Network size={14} />仅代理
          </button>
        </div>
        {props.loading && props.identities.length === 0 ? (
          <div className="skeleton-wrap" aria-busy="true" aria-label="正在加载环境列表">
            {[0, 1, 2].map((idx) => (
              <div className="skeleton-row" key={idx}>
                <span className="skeleton-avatar" />
                <div className="skeleton-lines">
                  <span className="skeleton-bar w-40" />
                  <span className="skeleton-bar w-24" />
                </div>
                <span className="skeleton-bar w-16" />
                <span className="skeleton-bar w-20" />
              </div>
            ))}
          </div>
        ) : props.failed && !props.identities.length ? (
          <div className="empty"><h3>暂时无法读取环境</h3><p>请检查本机配置并重新读取。</p></div>
        ) : visible.length === 0 ? (
          <div className="empty">
            <img className="empty-mark" src={APP_ICON} alt="" />
            <h3>{props.identities.length ? "没有匹配的环境" : "开始创建第一个环境"}</h3>
            <p>{props.identities.length ? "尝试切换筛选条件或清空搜索关键词。" : "创建独立浏览器身份，或直接导入已有 .sfx 身份包。"}</p>
            {props.identities.length ? (
              <div className="empty-actions">
                <button className="secondary" onClick={() => { setQuery(defaultQuery); }}>重置筛选</button>
              </div>
            ) : (
              <div className="empty-actions">
                <button className="primary" onClick={props.onCreate}><PlusIcon size={14} />新建环境</button>
                <PendingButton className="secondary" onClick={props.onImport} disabled={!canChange || props.busy.size > 0} busy={props.busy.has("import-file")} idle="导入身份包" pending="导入中…" />
              </div>
            )}
          </div>
        ) : (
          <table className="env-table" aria-label="浏览器环境">
            <colgroup><col className="env-select-col" /><col /><col className="env-device-col" /><col className="env-net-col" />
              <col className="env-state-col" /><col className="env-action-col" /></colgroup>
            <thead><tr>
              <th className="env-check">
                <input ref={selectAll} type="checkbox" disabled={!canChange || !active.length}
                  aria-label="选择本页运行中和启动中的环境" title="仅选择本页运行中和启动中的环境"
                  checked={!!active.length && checked.length === active.length}
                  onChange={(e) => setSelected(new Set(e.target.checked ? active.map((it) => it.id) : []))} />
              </th>
              <th>环境</th><th>设备 / 地区</th><th className="env-net-cell">网络</th><th>状态</th><th className="actions-head">操作</th>
            </tr></thead>
            <tbody>
              {rows.map((it) => {
                const live = isActive(it);
                const enabled = known(it) && canChange;
                const stopping = props.busy.has(`stop-${it.id}`) || props.stopping.has(it.id);
                const preparing = props.busy.has(`launch-${it.id}`);
                const busy = stopping || preparing;
                const title = displayName(it);
                const issue = props.problems[it.id] || (props.verified && it.last_failure && EVENT_LABEL[it.last_failure]);
                const name = it.damaged ? `配置异常 · ${it.id}` : duplicates.has(it.name) ? title : it.name || it.id;
                const action = !known(it) ? "待核对" : stopping ? "停止中" : preparing ? "准备中" :
                  live ? (it.status === "starting" ? "取消" : issue ? "重试停止" : "停止") : issue ? "重试启动" : it.hibernated ? "唤醒" : "启动";
                const state = !props.ready && !props.loading && !props.failed ? "待配置" : !known(it) ?
                  (props.verified || props.failed ? "状态未知" : "正在核对") : stopping ? "停止中" : preparing ? "准备中" :
                  it.status === "starting" ? "启动中" : live ? "运行中" : it.hibernated ? "已休眠" : "已停止";
                const device = OS_LABELS[it.os] || it.os;
                const note = inlineNote(it.note) || `创建于 ${it.created_at?.slice(0, 10) ?? "—"}`;
                const network = networkLabel(it);
                const changed = props.busy.has(`edit-${it.id}`) || props.busy.has(`del-${it.id}`)
                  || props.busy.has(`export-${it.id}`) || props.busy.has(`clone-${it.id}`) || props.busy.has(`cookies-import-${it.id}`);
                return (
                  <tr key={it.id} data-identity={it.id} draggable={canDrag}
                    className={dragId === it.id ? "row-dragging" : dragOverId === it.id && dragId !== it.id ? "row-drop-target" : undefined}
                    onDragStart={(e) => startDrag(e, it.id)} onDragOver={(e) => overRow(e, it.id)} onDrop={(e) => dropRow(e, it.id)}
                    onDragEnd={() => { setDragId(null); setDragOverId(null); }}>
                    <td className="env-check">
                      <input type="checkbox" aria-label={`选择 ${title}`} disabled={!enabled || !live || busy} checked={live && known(it) && selected.has(it.id)}
                        onChange={(e) => {
                          const next = new Set(selected);
                          if (e.target.checked) next.add(it.id); else next.delete(it.id);
                          setSelected(next);
                        }} />
                    </td>
                    <td>
                      <div className="profile-cell">
                        <div className="country-avatar">{it.damaged ? <FileWarning size={17} color="var(--orange-text)" /> : <Flag country={it.country} size={24} />}</div>
                        <div className="profile-meta">
                          <button type="button" className="profile-name-btn" title={title + "\n" + note}
                            aria-label={it.damaged ? `${name}，${note}` : `编辑 ${title}，${note}`} disabled={it.damaged || !enabled || busy || changed} onClick={() => props.onEdit(it)}>
                            {name}
                          </button>
                          <span onMouseEnter={(e) => props.onShowNoteTip(e, it.note)} onMouseLeave={props.onHideNoteTip}>{note}</span>
                        </div>
                      </div>
                    </td>
                    <td>
                      {it.damaged ? "—" : <>
                        <div className="device" title={device}><OsIcon os={it.os} size={14} /><span>{device}</span></div>
                        <small className="env-locale">{it.country || "自动"} · {it.languages?.[0] ?? it.locale}</small>
                        <small className="env-narrow-net" title={network}>{network}</small>
                      </>}
                    </td>
                    <td className="env-net-cell"><span className="env-network" title={network}>{network}</span></td>
                    <td>
                      <span className={`env-state ${state === "运行中" ? "online" : state === "已休眠" ? "hibernated" : state === "已停止" ? "idle" : "pending"}`}
                        title={it.hibernated && it.hibernated_tabs ? `已保存 ${it.hibernated_tabs} 个标签页，点击唤醒恢复` : undefined}>
                        <i />{state}{it.hibernated && !live && it.hibernated_tabs ? ` (${it.hibernated_tabs})` : ""}
                      </span>
                      {issue && <small className="env-issue">{issue}</small>}
                    </td>
                    <td>
                      <div className="table-actions">
                        {it.damaged ? (
                          <button type="button" className="secondary env-row-action" aria-label={`查看目录 ${it.id}`}
                            onClick={() => props.onOpenDir(it)}>查看目录</button>
                        ) : <>
                        <button type="button" className="secondary env-row-action" disabled={!enabled || busy || changed}
                          aria-busy={busy} aria-label={`${action} ${title}`} onClick={() => (live ? props.onStop : props.onLaunch)(it.id)}>{action}</button>
                        <button type="button" className={`more-action row-menu-btn ${menuOpen?.id === it.id ? "open" : ""}`}
                          aria-label={`更多操作 ${title}`} title="更多操作" aria-haspopup="menu" aria-expanded={menuOpen?.id === it.id}
                          disabled={!enabled || busy || changed}
                          onClick={(e) => setMenuOpen(menuOpen?.id === it.id ? null : { id: it.id, anchor: e.currentTarget })}>
                          <MoreIcon size={16} />
                        </button>
                        </>}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
        {!!visible.length && <div className="env-pages">
          <span className="result-count">当前 {visible.length} / 全部 {props.identities.length}</span>
          {pages > 1 && <div className="row-actions">
            <button className="icon-button" aria-label="上一页" disabled={!page} onClick={() => { setQuery({ page: page - 1 }); window.scrollTo(0, 0); }}><ChevronLeft size={16} /></button>
            <span>{page + 1} / {pages}</span>
            <button className="icon-button" aria-label="下一页" disabled={page + 1 === pages} onClick={() => { setQuery({ page: page + 1 }); window.scrollTo(0, 0); }}><ChevronRight size={16} /></button>
          </div>}
        </div>}
      </section>
      {menuOpen && menuTarget && (
        <div ref={menuRef} className="row-menu" role="menu" aria-label={displayName(menuTarget)} onKeyDown={menuKeys}>
          {renderMenuItem("编辑配置", props.onEdit)}
          {isActive(menuTarget) && props.onHibernate && renderMenuItem("休眠（保留标签页）", (item) => props.onHibernate!(item.id))}
          {renderMenuItem("复制为新环境", props.onClone)}
          {renderMenuItem("导出身份 (.sfx)", props.onExport)}
          {renderMenuItem("导出 Cookie (.json)", props.onExportCookies)}
          {renderMenuItem("导入 Cookie (.json)", props.onImportCookies)}
          {renderMenuItem("打开环境目录", props.onOpenDir)}
          <div className="row-menu-sep" />
          {renderMenuItem("移至回收站", props.onDelete, true)}
        </div>
      )}
    </>
  );
}
