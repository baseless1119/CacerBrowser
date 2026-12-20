import { useEffect, useRef, useState } from "react";
import type { ProxyNode, ProxySource } from "../api";
import { COUNTRY_OPTIONS, OS_OPTIONS } from "../constants";
import { FieldLabel, NodePicker, PendingButton, SectionTitle } from "./Ui";

export type NetChoice = "direct" | "sub" | "custom";

export interface IdentityFormData {
  name: string;
  note: string;
  os: string;
  country: string;
  ui_locale: string;
  memory_cache: boolean;
  proxy_source: string;
  proxy_node: string;
  proxy_server: string;
}

/// Shared form fields for both Create and Edit identity modals so OS, country,
/// language, memory cache, and proxy routing stay consistent in one place.
export function IdentityFormFields({
  data,
  netChoice,
  locked = false,
  isEdit = false,
  sources,
  nodes,
  proxyCoreFound,
  onChange,
  onNetChoice,
  onSelectSource,
  onImportSubscription,
  onScanLocalProxy,
  onOpenProxySettings,
  onTestProxy,
  systemProxyServer,
}: {
  data: IdentityFormData;
  netChoice: NetChoice;
  locked?: boolean;
  isEdit?: boolean;
  sources: ProxySource[];
  nodes: ProxyNode[];
  proxyCoreFound?: boolean;
  onChange: (patch: Partial<IdentityFormData>) => void;
  onNetChoice: (choice: NetChoice) => void;
  onSelectSource: (source: string) => void;
  onImportSubscription?: () => void;
  onScanLocalProxy?: () => void;
  onOpenProxySettings?: () => void;
  onTestProxy?: (proxy: string) => Promise<{ ok: boolean; text: string }>;
  systemProxyServer?: string;
}) {
  const [testingProxy, setTestingProxy] = useState(false);
  const [proxyResult, setProxyResult] = useState<{ ok: boolean; text: string } | null>(null);
  const request = useRef(0);
  useEffect(() => {
    request.current++;
    setTestingProxy(false);
    setProxyResult(null);
    return () => { request.current++; };
  }, [data.proxy_server, netChoice, locked]);

  async function runProxyTest() {
    if (!onTestProxy || !data.proxy_server.trim() || testingProxy) return;
    const seq = ++request.current;
    setTestingProxy(true);
    setProxyResult(null);
    try {
      const normalized = data.proxy_server.includes("://")
        ? data.proxy_server.trim()
        : `http://${data.proxy_server.trim()}`;
      const result = await onTestProxy(normalized);
      if (seq === request.current) setProxyResult(result);
    } finally {
      if (seq === request.current) setTestingProxy(false);
    }
  }
  return (
    <>
      <div className="grid">
        <label>
          <FieldLabel required>环境名称</FieldLabel>
          <input
            value={data.name}
            placeholder="例如：法国小店-A"
            onChange={(e) => onChange({ name: e.target.value })}
          />
        </label>
        <label>
          <span>备注</span>
          <textarea
            rows={2}
            value={data.note}
            placeholder="选填，支持换行"
            onChange={(e) => onChange({ note: e.target.value })}
          />
        </label>
        <label>
          <FieldLabel tip={locked ? "运行中不可修改设备系统，请先停止浏览器。" : "决定浏览器模拟的操作系统指纹。"}>
            设备系统
          </FieldLabel>
          <select value={data.os} disabled={locked} onChange={(e) => onChange({ os: e.target.value })}>
            {OS_OPTIONS.filter((o) => !isEdit || o.value !== "").map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
          </select>
        </label>
        <label>
          <FieldLabel tip={locked ? "运行中不可修改国家，请先停止浏览器。" : "语言、时区与指纹将自动匹配所选国家。"}>
            国家 / 地区
          </FieldLabel>
          <select value={data.country} disabled={locked} onChange={(e) => onChange({ country: e.target.value })}>
            {COUNTRY_OPTIONS.filter(([value]) => !isEdit || value !== "").map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
      </div>

      <section className="edit-section form-net-section">
        <SectionTitle tip={locked ? "运行中不可修改网络方式，请先停止浏览器。" : "未写协议时默认按 HTTP 处理，支持 socks5://。"}>
          此环境的网络
        </SectionTitle>
        <div className="seg">
          {([["direct", "直连"], ["sub", "订阅节点"], ["custom", "手动代理"]] as const).map(([value, label]) => (
            <button
              type="button"
              disabled={locked}
              key={value}
              className={netChoice === value ? "seg-on" : "seg-off"}
              onClick={() => onNetChoice(value)}
            >
              {label}
            </button>
          ))}
        </div>
        {netChoice === "sub" && (
          <div className="grid">
            {!locked && data.proxy_source && !sources.some((s) => s.name === data.proxy_source) && (
              <div className="wide proxy-check-result bad">尚未找到原订阅，请检查来源或重新选择。</div>
            )}
            {!locked && data.proxy_node && nodes.length > 0 && !nodes.some((n) => n.name === data.proxy_node) && (
              <div className="wide proxy-check-result bad">原节点已失效，请重新选择后保存。</div>
            )}
            {proxyCoreFound === false && (
              <div className="wide proxy-check-result bad" style={{ justifyContent: "space-between" }}>
                <span>! 未检测到 mihomo 内核，使用订阅节点启动前需先配置内核。</span>
                {onOpenProxySettings && (
                  <button type="button" className="inline-link-btn" onClick={onOpenProxySettings}>
                    前往配置内核
                  </button>
                )}
              </div>
            )}
            {sources.length === 0 && !locked && (onScanLocalProxy || onImportSubscription) ? (
              <div className="wide proxy-empty-guide">
                <span>还没有导入代理订阅？可直接扫描本机已安装的 Clash / v2rayN 配置，或粘贴订阅链接。</span>
                <div className="proxy-empty-actions">
                  {onScanLocalProxy && (
                    <button type="button" className="primary compact-btn" onClick={onScanLocalProxy}>
                      一键扫描本机代理
                    </button>
                  )}
                  {onImportSubscription && (
                    <button type="button" className="secondary compact-btn" onClick={onImportSubscription}>
                      导入订阅链接
                    </button>
                  )}
                </div>
              </div>
            ) : (
              <>
                <label className="wide">
                  <div className="sub-label-bar">
                    <FieldLabel tip="支持 Clash / v2rayN / 节点链接导入的订阅。">代理订阅</FieldLabel>
                    {!locked && (
                      <div className="sub-inline-actions">
                        {onScanLocalProxy && (
                          <button type="button" className="inline-link-btn" onClick={onScanLocalProxy}>
                            扫描本机代理
                          </button>
                        )}
                        {onImportSubscription && (
                          <button type="button" className="inline-link-btn" onClick={onImportSubscription}>
                            ＋ 导入链接
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                  <select
                    value={data.proxy_source}
                    disabled={locked}
                    onChange={(e) => onSelectSource(e.target.value)}
                  >
                    <option value="">{sources.length ? "选择订阅…" : "暂无订阅"}</option>
                    {sources.map((s) => (
                      <option key={s.name} value={s.name}>{s.label}（{s.nodes} 个节点）</option>
                    ))}
                  </select>
                </label>
                <label className="wide">
                  <span>节点</span>
                  <NodePicker
                    key={data.proxy_source}
                    nodes={nodes}
                    value={data.proxy_node}
                    country={data.country}
                    disabled={locked || !data.proxy_source}
                    placeholder={data.proxy_source ? "选择节点…" : "请先选择订阅"}
                    onChange={(node) => onChange({ proxy_node: node })}
                  />
                </label>
              </>
            )}
          </div>
        )}
        {netChoice === "custom" && (
          <label className="edit-field">
            <FieldLabel tip="未写协议时默认按 HTTP 处理，也支持 socks5:// 等协议前缀。">代理服务器</FieldLabel>
            <div className="path-picker-row">
              <input
                value={data.proxy_server}
                disabled={locked}
                placeholder="127.0.0.1:8080 或 socks5://127.0.0.1:1080"
                onChange={(e) => { setProxyResult(null); onChange({ proxy_server: e.target.value }); }}
              />
              {onTestProxy && !locked && (
                <PendingButton
                  type="button"
                  className="secondary"
                  busy={testingProxy}
                  disabled={!data.proxy_server.trim()}
                  onClick={() => void runProxyTest()}
                  idle="测试代理"
                  pending="检测中…"
                />
              )}
            </div>
            {!locked && systemProxyServer && data.proxy_server.trim() !== systemProxyServer && (
              <div className="sys-proxy-bar">
                <button
                  type="button"
                  className="node-recommend-chip"
                  onClick={() => { setProxyResult(null); onChange({ proxy_server: systemProxyServer }); }}
                >
                  使用当前系统代理：{systemProxyServer}
                </button>
              </div>
            )}
            {proxyResult && (
              <div className={`proxy-check-result ${proxyResult.ok ? "ok" : "bad"}`}>
                <span>{proxyResult.ok ? "✓" : "!"}</span>
                <span>{proxyResult.text}</span>
              </div>
            )}
          </label>
        )}
      </section>

      <details className="compact-details">
        <summary>高级选项（界面语言与缓存）</summary>
        <div className="grid">
          <label className="wide">
            <FieldLabel tip="仅影响浏览器菜单显示，不改变网站识别到的语言与地区。">
              浏览器界面语言
            </FieldLabel>
            <select value={data.ui_locale} onChange={(e) => onChange({ ui_locale: e.target.value })}>
              <option value="zh-CN">中文（菜单显示中文）</option>
              <option value="">跟随环境语言</option>
              {data.ui_locale && data.ui_locale !== "zh-CN" && (
                <option value={data.ui_locale}>当前：{data.ui_locale}</option>
              )}
            </select>
          </label>
          <label className="wide">
            <FieldLabel tip="开启后可在内存中复用资源，减少重复流量，下次启动生效。">
              内存缓存
            </FieldLabel>
            <div className="seg">
              {([["on", "开启（推荐）"], ["off", "关闭"]] as const).map(([value, label]) => (
                <button
                  type="button"
                  key={value}
                  className={(!data.memory_cache) === (value === "off") ? "seg-on" : "seg-off"}
                  onClick={() => onChange({ memory_cache: value === "on" })}
                >
                  {label}
                </button>
              ))}
            </div>
          </label>
        </div>
      </details>
    </>
  );
}
