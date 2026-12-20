import { useEffect, useRef, useState } from "react";
import { inactiveCaches, type CacheEntry, type DataOverview, type EnvironmentCheck, type PerformanceMode, type UpdateInfo } from "../api";
import { cleanError, formatSize, formatStamp, type SettingsTab } from "../constants";
import InfoTip from "../InfoTip";
import { EnvChecks, FieldLabel, PendingButton, SectionTitle, type EnvCardAction } from "../components/Ui";

function CacheSummary({ reveal }: { reveal: (path: string) => void }) {
  const [busy, setBusy] = useState(false);
  const [rows, setRows] = useState<CacheEntry[] | null>(null);
  const [error, setError] = useState("");
  async function inspect() {
    setBusy(true);
    setError("");
    try { setRows(await inactiveCaches()); }
    catch (e) { setRows(null); setError(cleanError(e)); }
    finally { setBusy(false); }
  }
  return (
    <div className="cache-summary">
      <PendingButton className="secondary" idle={rows ? "重新统计缓存" : "查看其他版本的缓存"} pending="正在统计…"
        busy={busy} disabled={busy} onClick={inspect} />
      {error && <p role="alert">{error}</p>}
      {rows && <p>{rows.length ? "仅列出当前版本未选用的缓存。其他版本可能仍在使用，文件大小含共享文件。" : "没有检测到其他版本的完整缓存。"}</p>}
      {rows?.map((entry) => (
        <div key={entry.name} className="sub-row">
          <div className="sub-info"><strong>{entry.name}</strong><span>{entry.size === null ? "大小未知" : formatSize(entry.size)}</span></div>
          <button className="secondary" onClick={() => reveal(entry.path)}>打开目录</button>
        </div>
      ))}
    </div>
  );
}

export default function SettingsView(props: {
  tab: SettingsTab;
  onTab: (tab: SettingsTab) => void;
  appVersion: string;
  update: UpdateInfo | null;
  checkingUpdate: boolean;
  onCheckUpdate: () => void;
  onOpenUpdate: () => void;
  dataInfo: DataOverview | null;
  busy: Set<string>;
  onOpenDataDir: () => void;
  onRefreshData: () => void;
  onExportAll: () => void;
  onImportAll: () => void;
  onImportIdentityFile: () => void;
  onImportArchive: (name: string) => void;
  onRevealPack: (path: string) => void;
  environment: EnvironmentCheck | null;
  runtimeBusy: boolean;
  updateBusy: boolean;
  pythonPath: string;
  onPythonPath: (value: string) => void;
  manualOpen: boolean;
  onManualOpen: (open: boolean) => void;
  guideText: string;
  copied: boolean;
  onEnvAction: (action: EnvCardAction) => void;
  onPrepareAll: () => void;
  onSetupLocal: () => void;
  onBrowsePython: (kind: "dir" | "file", autoSetup: boolean) => void;
  onApplyPython: () => void;
  onOpenFonts: () => void;
  onRecheckEnv: () => void;
  downloadProxy: string;
  onSaveDownloadProxy: (proxy: string) => Promise<boolean>;
  onTestDownloadProxy: (proxy: string) => Promise<{ ok: boolean; text: string }>;
  onCopyGuide: () => void;
  onDownloadStandalone: () => void;
  performanceMode?: PerformanceMode;
  onPerformanceMode?: (mode: PerformanceMode) => void;
  closeToTray?: boolean;
  onCloseToTray?: (enabled: boolean) => void;
  onHideToTray?: () => void;
  runningCount?: number;
  onHibernateAll?: () => void;
}) {
  const [proxyDraft, setProxyDraft] = useState(props.downloadProxy);
  const [proxyTesting, setProxyTesting] = useState(false);
  const proxySaving = props.busy.has("download-preferences");
  const changed = useRef(false);
  const request = useRef(0);
  const [proxyHint, setProxyHint] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    if (!changed.current) setProxyDraft(props.downloadProxy);
  }, [props.downloadProxy]);
  useEffect(() => {
    ++request.current;
    setProxyTesting(false);
    setProxyHint(null);
  }, [props.tab]);

  async function testDraftProxy() {
    if (!proxyDraft.trim() || proxyTesting) return;
    const seq = ++request.current;
    setProxyTesting(true);
    setProxyHint(null);
    try {
      const hint = await props.onTestDownloadProxy(proxyDraft.trim());
      if (seq === request.current) setProxyHint(hint);
    } finally {
      if (seq === request.current) setProxyTesting(false);
    }
  }

  async function saveDraftProxy(value = proxyDraft.trim()) {
    if (proxySaving || proxyTesting) return;
    const saved = await props.onSaveDownloadProxy(value);
    if (saved) {
      changed.current = false;
      setProxyDraft(value);
    }
    setProxyHint(saved ? { ok: true, text: value ? "已保存管理器下载网络" : "已清除下载代理" } : { ok: false, text: "未保存，请核对配置" });
  }
  return (
    <>
      <div className="page-heading">
        <h1>设置</h1>
        <div className="settings-tabs" role="tablist">
          {([
            ["data", "数据与迁移"],
            ["runtime", "运行环境"],
            ["about", "更新与关于"],
          ] as const).map(([key, label]) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={props.tab === key}
              className={`settings-tab ${props.tab === key ? "active" : ""}`}
              onClick={() => props.onTab(key)}
            >
              {label}
              {key === "runtime" && props.environment && !props.environment.ready && <i className="tab-dot warn" />}
              {key === "about" && props.update?.available && <i className="tab-dot info" />}
            </button>
          ))}
        </div>
      </div>

      {props.tab === "data" && (
        <>
          <section className="panel panel-pad">
            <SectionTitle tip="此目录保存环境、订阅、设置、回收站和快照。手动复制前请先关闭浏览器。">
              数据目录
            </SectionTitle>
            <div className="path-picker-row">
              <div className="data-line" style={{ flex: 1, minWidth: 0 }}><code>{props.dataInfo?.dir ?? "正在读取…"}</code></div>
              <button className="secondary" onClick={props.onOpenDataDir}>打开目录</button>
            </div>
          </section>

          <section className="panel panel-pad">
            <SectionTitle tip={"全量备份包含在用环境、订阅、扩展、设置及启动记录，跳过回收站、快照和旧版留存资料。\n身份包只包含单个环境，导入时不会覆盖已有环境。"}>
              备份与迁移
            </SectionTitle>
            <div className="settings-actions">
              <PendingButton className="primary" onClick={props.onExportAll} disabled={props.busy.size > 0} busy={props.busy.has("export-all")} idle="导出全部数据 (.zip)" pending="导出中…" />
              <PendingButton className="secondary" onClick={props.onImportAll} disabled={props.busy.size > 0}
                busy={props.busy.has("import-all") || props.busy.has("preview-restore")} idle="导入全部数据 (.zip)"
                pending={props.busy.has("preview-restore") ? "正在检查备份…" : "导入中…"} />
              <PendingButton className="secondary" onClick={props.onImportIdentityFile} disabled={props.busy.size > 0} busy={props.busy.has("import-file")} idle="导入身份包 (.sfx)" pending="导入中…" />
            </div>
            {props.dataInfo && props.dataInfo.packs.length > 0 && (
              <>
                <div className="section-spacer" />
                <SectionTitle tip="保存在数据目录 packs 文件夹下的历史身份包，可快速导入或定位文件。">
                  已保存的身份包
                </SectionTitle>
                <div className="sub-list">
                  {props.dataInfo.packs.map((p) => (
                    <div className="sub-row" key={p.name}>
                      <div className="sub-info">
                        <strong>{p.name}</strong>
                        <span>{formatSize(p.size)} · {formatStamp(p.modified)}</span>
                      </div>
                      <div className="row-actions">
                        <button className="secondary" onClick={() => {
                          const sep = props.dataInfo!.packs_dir.endsWith("\\") ? "" : "\\";
                          props.onRevealPack(`${props.dataInfo!.packs_dir}${sep}${p.name}`);
                        }}>定位</button>
                        <PendingButton className="secondary" onClick={() => props.onImportArchive(p.name)} disabled={props.busy.size > 0} busy={props.busy.has(`import-${p.name}`)} idle="导入" pending="导入中…" />
                      </div>
                    </div>
                  ))}
                </div>
              </>
            )}
          </section>
        </>
      )}

      {props.tab === "runtime" && (
        <section className="panel panel-pad">
          <SectionTitle tip="优先复用本机 Python，未安装时自动下载独立运行时。">
            运行环境
          </SectionTitle>
          {props.environment && (
            <EnvChecks
              checks={props.environment.checks}
              pythonDetected={props.environment.python_detected}
              onAction={props.onEnvAction}
              busy={props.runtimeBusy}
            />
          )}
          <div className="settings-actions">
            {!props.environment?.ready && (
              <button className="primary" disabled={props.runtimeBusy} onClick={props.onPrepareAll}>
                一键配置运行环境
              </button>
            )}
            <button className="secondary" disabled={props.runtimeBusy} onClick={() => props.onBrowsePython("dir", true)}>
              {props.environment?.python_detected ? "选择其他 Python 目录" : "选择本地 Python 目录"}
            </button>
            <button className="secondary" onClick={props.onOpenFonts}>管理字体库</button>
            <button className="secondary" disabled={props.runtimeBusy} onClick={props.onRecheckEnv}>重新检查</button>
          </div>
          <CacheSummary reveal={props.onRevealPack} />

          <div className="section-spacer" />
          <SectionTitle tip="用于下载独立运行时、配套字体与软件更新。留空时自动尝试内置镜像和 Windows 系统代理。">
            管理器下载网络
          </SectionTitle>
          <div className="path-picker-row">
            <input
              value={proxyDraft}
              onChange={(e) => { changed.current = true; setProxyDraft(e.target.value); setProxyHint(null); }}
              placeholder="留空则自动使用内置镜像 / 系统代理（例如 http://127.0.0.1:7890）"
              disabled={props.runtimeBusy || props.updateBusy || proxySaving}
            />
            <PendingButton
              type="button"
              className="secondary"
              busy={proxyTesting}
              disabled={!proxyDraft.trim() || props.runtimeBusy || props.updateBusy || proxySaving}
              onClick={() => void testDraftProxy()}
              idle="测试代理"
              pending="检测中…"
            />
            <PendingButton
              type="button"
              className="primary"
              busy={proxySaving}
              disabled={props.runtimeBusy || props.updateBusy || proxyTesting || proxyDraft.trim() === props.downloadProxy}
              onClick={() => void saveDraftProxy()}
              idle="保存"
              pending="保存中…"
            />
            {props.downloadProxy && (
              <button
                type="button"
                className="secondary"
                disabled={props.runtimeBusy || props.updateBusy || proxyTesting || proxySaving}
                onClick={() => void saveDraftProxy("")}
              >
                清除
              </button>
            )}
          </div>
          {proxyHint && (
            <div className={`proxy-check-result ${proxyHint.ok ? "ok" : "bad"}`} style={{ marginTop: 8 }}>
              <span>{proxyHint.ok ? "✓" : "!"}</span>
              <span>{proxyHint.text}</span>
            </div>
          )}

          {props.onPerformanceMode && (
            <>
              <div className="section-spacer" />
              <SectionTitle tip="多开浏览器时共享单个守护协调器与全局单个 mihomo 内核。这些参数仅调整 Firefox 内部进程与内存缓存上限，不影响任何指纹属性。">
                多开与内存优化
              </SectionTitle>
              <div className="seg" style={{ marginBottom: 8 }}>
                {([
                  ["balanced", "均衡（推荐）"],
                  ["low_memory", "省内存多开"],
                  ["performance", "高性能"],
                ] as const).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    className={(props.performanceMode ?? "balanced") === value ? "seg-on" : "seg-off"}
                    disabled={props.runtimeBusy}
                    onClick={() => props.onPerformanceMode!(value)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <p className="dialog-text" style={{ fontSize: 12, marginBottom: 12 }}>
                {(props.performanceMode ?? "balanced") === "low_memory"
                  ? "省内存多开：单环境限制 2 个内容进程、32 MB 内存缓存并禁用页面回退缓存（bfcache），适合同时开 6–20 个环境。"
                  : props.performanceMode === "performance"
                    ? "高性能：保留浏览器默认进程数与无上限内存缓存，适合少量环境高流畅度使用。"
                    : "均衡：单环境限制 4 个内容进程、64 MB 内存缓存并开启低内存标签页自动卸载，下次启动生效。"}
              </p>
              <div className="settings-actions">
                {props.onCloseToTray && (
                  <label className="inline-toggle-label">
                    <input
                      type="checkbox"
                      checked={Boolean(props.closeToTray)}
                      onChange={(e) => props.onCloseToTray!(e.target.checked)}
                    />
                    <span>关闭主窗口时最小化到系统托盘（隐藏后台降低管理端内存）</span>
                  </label>
                )}
                {props.onHideToTray && (
                  <button type="button" className="secondary" onClick={props.onHideToTray}>立即收起到托盘</button>
                )}
                {props.onHibernateAll && (props.runningCount ?? 0) > 0 && (
                  <button type="button" className="secondary" onClick={props.onHibernateAll}>
                    休眠全部运行中环境（{props.runningCount}）
                  </button>
                )}
              </div>
            </>
          )}

          <details className="compact-details" open={props.manualOpen} onToggle={(e) => props.onManualOpen(e.currentTarget.open)}>
            <summary>手动安装 Python / 指定本地目录</summary>
            <label className="edit-field">
              <FieldLabel tip="可选择或粘贴本机 Python 安装目录（或 python.exe 路径）。已有依赖将直接启用；缺依赖时自动基于该 Python 创建独立环境并安装。">
                Python 目录或 python.exe 路径
              </FieldLabel>
              <div className="path-picker-row">
                <input
                  value={props.pythonPath}
                  onChange={(e) => props.onPythonPath(e.target.value)}
                  placeholder="例如：C:\Python312 或 C:\…\python.exe"
                  disabled={props.runtimeBusy}
                />
                <button type="button" className="secondary" disabled={props.runtimeBusy} onClick={() => props.onBrowsePython("dir", false)}>选择目录</button>
                <button type="button" className="secondary" disabled={props.runtimeBusy} onClick={() => props.onBrowsePython("file", false)}>选择文件</button>
              </div>
            </label>
            <div className="settings-actions">
              <button className="primary" onClick={props.onApplyPython} disabled={props.runtimeBusy || !props.pythonPath.trim()}>
                使用此 Python（缺依赖时自动安装）
              </button>
            </div>
            <div className="manual-cmd-wrap">
              <div className="manual-cmd-head">
                <span>PowerShell 安装命令</span>
                <InfoTip text="如果本机尚未安装 Python，可将以下命令复制到 PowerShell 执行安装。" />
              </div>
              <pre className="cmd-block">{props.guideText}</pre>
            </div>
            <div className="settings-actions">
              <button className="secondary" onClick={props.onCopyGuide}>{props.copied ? "已复制" : "复制安装命令"}</button>
              <button className="secondary" disabled={props.runtimeBusy} onClick={props.onDownloadStandalone}>
                备用：下载独立运行时{props.environment?.python_size ? `（${formatSize(props.environment.python_size)}）` : ""}
              </button>
            </div>
          </details>
        </section>
      )}

      {props.tab === "about" && (
        <section className="panel panel-pad">
          <SectionTitle tip="启动时会自动静默检查 GitHub 最新版本；下载更新包时自动尝试内置镜像与系统代理，并校验 SHA256 摘要。">
            软件更新
          </SectionTitle>
          <div className="version-row">
            <span>
              当前版本 <strong>v{props.appVersion}</strong>
              {props.update?.available && <em className="version-new"> · 新版本 v{props.update.latest} 可用</em>}
            </span>
            <div className="row-actions">
              {props.update?.available && (
                <button className="primary" onClick={props.onOpenUpdate}>立即更新</button>
              )}
              <PendingButton className="secondary" onClick={props.onCheckUpdate} busy={props.checkingUpdate} idle="检查更新" pending="检查中…" />
            </div>
          </div>
          <div className="section-spacer" />
          <SectionTitle>关于与许可</SectionTitle>
          <p className="about-line">项目仓库：<a href="https://github.com/baseless1119/CacerBrowser" target="_blank" rel="noreferrer">github.com/baseless1119/CacerBrowser</a></p>
          <p className="about-line">Cacer 自定义软件许可 · 原创部分由著作权人保留全部权利。未经书面许可，禁止以商业目的重新打包或分发。第三方组件适用各自许可。</p>
        </section>
      )}
    </>
  );
}
