import { useEffect, useMemo, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from "react";
import type { EnvironmentCheck, ProxyNode, RuntimeStatus } from "../api";
import { formatSize } from "../constants";
import InfoTip from "../InfoTip";

export function Icon({ children }: { children: ReactNode }) {
  return <span className="nav-icon">{children}</span>;
}

export function SectionTitle({ children, tip }: { children: ReactNode; tip?: string }) {
  return (
    <div className="section-title-row">
      <h4>{children}</h4>
      {tip && <InfoTip text={tip} />}
    </div>
  );
}

export function FieldLabel({ children, tip, required }: { children: ReactNode; tip?: string; required?: boolean }) {
  return (
    <span className="field-label-row">
      <span>{children}{required && <em> *</em>}</span>
      {tip && <InfoTip text={tip} />}
    </span>
  );
}

export function ButtonLabel({ busy, idle, pending }: { busy: boolean; idle: string; pending: string }) {
  return (
    <span className="button-label">
      <span className="button-label-size" aria-hidden="true">{idle}</span>
      <span className="button-label-size" aria-hidden="true"><span className="button-spinner" />{pending}</span>
      <span className="button-label-content">
        {busy && <span className="button-spinner" aria-hidden="true" />}
        {busy ? pending : idle}
      </span>
    </span>
  );
}

export function PendingButton({ busy, idle, pending, disabled, ...props }: Omit<ButtonHTMLAttributes<HTMLButtonElement>, "children" | "aria-busy"> & {
  busy: boolean; idle: string; pending: string;
}) {
  return (
    <button {...props} disabled={disabled || busy} aria-busy={busy}>
      <ButtonLabel busy={busy} idle={idle} pending={pending} />
    </button>
  );
}

export type EnvCardAction = "prepare" | "local-python" | "pick-dir" | "manual" | "engine";

export function EnvChecks(props: {
  checks: EnvironmentCheck["checks"];
  pythonDetected?: boolean;
  onAction?: (action: EnvCardAction) => void;
  busy?: boolean;
}) {
  const [showPassed, setShowPassed] = useState(false);
  const failed = props.checks.filter((c) => !c.ok);
  const passed = props.checks.filter((c) => c.ok);
  const visible = failed.length > 0 && !showPassed ? failed : props.checks;

  return (
    <div className="env-checks">
      {visible.map((check) => (
        <div className={`env-card ${check.ok ? "ok" : "bad"}`} key={check.key}>
          <span className="env-mark">{check.ok ? "✓" : "!"}</span>
          <div className="env-copy">
            <strong>{check.label}</strong>
            <p>{check.detail}</p>
          </div>
          {!check.ok && props.onAction && check.key === "dependencies" && props.pythonDetected && (
            <button className="primary env-action env-action-primary" disabled={props.busy} onClick={() => props.onAction?.("prepare")}>
              一键配置运行环境
            </button>
          )}
          {!check.ok && props.onAction && check.key === "python" && (
            <div className="env-actions">
              <button className="primary env-action env-action-primary" disabled={props.busy} onClick={() => props.onAction?.("prepare")}>
                一键安装运行环境
              </button>
              <button className="secondary env-action" disabled={props.busy} onClick={() => props.onAction?.("pick-dir")}>
                选择本地目录
              </button>
            </div>
          )}
          {!check.ok && props.onAction && check.key === "engine" && (
            <button className="secondary env-action" disabled={props.busy} onClick={() => props.onAction?.("engine")}>
              重新安装说明
            </button>
          )}
        </div>
      ))}
      {failed.length > 0 && passed.length > 0 && (
        <button
          type="button"
          className="inline-link-btn"
          onClick={() => setShowPassed((v) => !v)}
          style={{ alignSelf: "flex-start", marginTop: 2 }}
        >
          {showPassed ? "收起正常项" : `查看已通过的 ${passed.length} 项检查`}
        </button>
      )}
    </div>
  );
}

/// Top-layer runtime progress card so progress stays visible above open modals.
export function DownloadProgress({ state, onCancel }: { state: RuntimeStatus; onCancel: () => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const [cancelling, setCancelling] = useState(false);

  useEffect(() => {
    const el = ref.current as (HTMLDivElement & { showPopover?: () => void; hidePopover?: () => void }) | null;
    if (!el) return;
    try { el.showPopover?.(); } catch { /* fallback */ }
    return () => { try { el.hidePopover?.(); } catch { /* ignore */ } };
  }, []);

  const hasBytes = state.total > 0 && state.downloaded > 0;
  const pct = hasBytes ? Math.min(100, Math.round((state.downloaded / state.total) * 100)) : 0;

  return (
    <div
      ref={ref}
      // @ts-expect-error Popover places the progress card in the top layer above modals
      popover="manual"
      className="download-toast"
      role="status"
    >
      <div className="download-toast-head">
        <strong>{cancelling ? "正在取消…" : "正在准备运行资源"}</strong>
        <button
          type="button"
          className="icon-button"
          title="取消任务"
          disabled={cancelling}
          onClick={() => { setCancelling(true); onCancel(); }}
        >
          ×
        </button>
      </div>
      <p>{cancelling ? "正在中止连接并清理临时文件…" : state.message}</p>
      {state.total > 0 ? (
        hasBytes ? (
          <>
            <progress max={state.total} value={state.downloaded} />
            <span>{pct}% · {formatSize(state.downloaded)} / {formatSize(state.total)}</span>
          </>
        ) : (
          <>
            <progress />
            <span>正在连接 · 共 {formatSize(state.total)}</span>
          </>
        )
      ) : (
        <progress />
      )}
    </div>
  );
}

const COUNTRY_NODE_KEYWORDS: Record<string, string[]> = {
  US: ["美国", "洛杉矶", "硅谷", "圣何塞", "纽约", "西雅图", "芝加哥", "达拉斯", "凤凰城", "us", "usa", "america", "united states", "los angeles", "new york", "seattle", "san jose", "🇺🇸"],
  JP: ["日本", "东京", "大阪", "名古屋", "jp", "japan", "tokyo", "osaka", "🇯🇵"],
  SG: ["新加坡", "狮城", "sg", "singapore", "🇸🇬"],
  HK: ["香港", "港", "hk", "hong kong", "hongkong", "🇭🇰"],
  TW: ["台湾", "台北", "新北", "tw", "taiwan", "taipei", "🇹🇼"],
  GB: ["英国", "伦敦", "gb", "uk", "britain", "london", "🇬🇧"],
  DE: ["德国", "法兰克福", "柏林", "de", "germany", "frankfurt", "🇩🇪"],
  FR: ["法国", "巴黎", "fr", "france", "paris", "🇫🇷"],
  KR: ["韩国", "首尔", "春川", "kr", "korea", "seoul", "🇰🇷"],
  CA: ["加拿大", "多伦多", "温哥华", "ca", "canada", "toronto", "vancouver", "🇨🇦"],
  AU: ["澳大利亚", "澳洲", "悉尼", "墨尔本", "au", "australia", "sydney", "🇦🇺"],
  NL: ["荷兰", "阿姆斯特丹", "nl", "netherlands", "amsterdam", "🇳🇱"],
  IN: ["印度", "孟买", "新德里", "in", "india", "mumbai", "🇮🇳"],
  BR: ["巴西", "圣保罗", "br", "brazil", "🇧🇷"],
  MY: ["马来西亚", "马来", "吉隆坡", "my", "malaysia", "🇲🇾"],
  TH: ["泰国", "曼谷", "th", "thailand", "🇹🇭"],
  VN: ["越南", "胡志明", "河内", "vn", "vietnam", "🇻🇳"],
  ID: ["印尼", "印度尼西亚", "雅加达", "id", "indonesia", "🇮🇩"],
  PH: ["菲律宾", "马尼拉", "ph", "philippines", "🇵🇭"],
  RU: ["俄罗斯", "莫斯科", "ru", "russia", "🇷🇺"],
  TR: ["土耳其", "伊斯坦布尔", "tr", "turkey", "🇹🇷"],
  IT: ["意大利", "米兰", "罗马", "it", "italy", "🇮🇹"],
  ES: ["西班牙", "马德里", "es", "spain", "🇪🇸"],
  CH: ["瑞士", "苏黎世", "ch", "switzerland", "🇨🇭"],
  SE: ["瑞典", "斯德哥尔摩", "se", "sweden", "🇸🇪"],
};

function matchesCountryNode(nodeName: string, country?: string): boolean {
  if (!country) return false;
  const keywords = COUNTRY_NODE_KEYWORDS[country.toUpperCase()];
  if (!keywords) return false;
  const lower = nodeName.toLowerCase();
  return keywords.some((kw) => {
    if (/^[a-z]{2,3}$/.test(kw)) {
      return new RegExp(`(^|[^a-z])${kw}([^a-z]|$)`, "i").test(lower);
    }
    return lower.includes(kw);
  });
}

/// Searchable dropdown for subscriptions that carry 50–200+ proxy nodes.
/// Automatically floats nodes matching the selected environment country to the top.
export function NodePicker({
  nodes,
  value,
  country,
  disabled,
  placeholder,
  onChange,
}: {
  nodes: ProxyNode[];
  value: string;
  country?: string;
  disabled?: boolean;
  placeholder: string;
  onChange: (value: string) => void;
}) {
  const [filter, setFilter] = useState("");
  const canFilter = nodes.length > 10 && !disabled;
  const { matched, others } = useMemo(() => {
    const q = canFilter ? filter.trim().toLowerCase() : "";
    const list = q
      ? nodes.filter((n) => `${n.name} ${n.type}`.toLowerCase().includes(q))
      : nodes;
    const hit: ProxyNode[] = [];
    const rest: ProxyNode[] = [];
    for (const n of list) {
      if (matchesCountryNode(n.name, country)) hit.push(n);
      else rest.push(n);
    }
    return { matched: hit, others: rest };
  }, [nodes, filter, country, canFilter]);

  const allFiltered = useMemo(() => [...matched, ...others], [matched, others]);

  return (
    <div className="node-picker">
      {canFilter && (
        <input
          type="text"
          className="node-filter-input"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder={`筛选节点（共 ${nodes.length} 个，如 日本 / HK / IEPL）…`}
        />
      )}
      {!disabled && matched.length > 0 && (!canFilter || !filter.trim()) && (
        <div className="node-recommend-bar">
          <span className="node-recommend-label">匹配当前地区</span>
          {matched.slice(0, 3).map((n) => (
            <button
              key={n.name}
              type="button"
              className={`node-recommend-chip ${value === n.name ? "active" : ""}`}
              onClick={() => onChange(n.name)}
              title={n.name}
            >
              {n.name}
            </button>
          ))}
        </div>
      )}
      <select value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)}>
        <option value="">{placeholder}</option>
        {value && !allFiltered.some((n) => n.name === value) && (
          <option value={value}>{value}</option>
        )}
        {matched.length > 0 ? (
          <>
            <optgroup label={`推荐 · 匹配当前地区（${matched.length}）`}>
              {matched.map((n) => (
                <option key={n.name} value={n.name}>
                  {n.name}{n.type ? ` · ${n.type}` : ""}
                </option>
              ))}
            </optgroup>
            {others.length > 0 && (
              <optgroup label={`其他节点（${others.length}）`}>
                {others.map((n) => (
                  <option key={n.name} value={n.name}>
                    {n.name}{n.type ? ` · ${n.type}` : ""}
                  </option>
                ))}
              </optgroup>
            )}
          </>
        ) : (
          allFiltered.map((n) => (
            <option key={n.name} value={n.name}>
              {n.name}{n.type ? ` · ${n.type}` : ""}
            </option>
          ))
        )}
      </select>
    </div>
  );
}
