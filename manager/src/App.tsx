import { useEffect, useLayoutEffect, useRef, useState, type MouseEvent as ReactMouseEvent, type ReactNode } from "react";
import { ListChecks, Trash2 } from "lucide-react";
import { getVersion } from "@tauri-apps/api/app";
import {
  ClashConfig, CreateRequest, DataOverview, EditRequest, ExtensionItem, ExtensionSearchResult, Identity, ProxySource, type PerformanceMode,
  cancelRuntime, hideToTray, hibernateIdentity, installRuntime, listIdentitiesCached, managerPrefs, openProfileDir, prepareRuntime, runtimePrefs, runtimeStatus, saveManagerPrefs, setupLocalPython, pickPythonPath, pickDialog, revealPath, type RuntimeStatus,
  checkUpdate, downloadUpdate, updateStartup, updateStatus, cancelUpdate, installUpdate, type UpdateInfo, type UpdateStatus,
  saveDownloadSettings, downloadSettings, testDownloadProxy, importRuntimeArchive, openRuntimeDownloadsDir, fontOverview, type FontOverview,
  previewRestore, restoreEntry, type RecoveryEntry, type RestorePlan,
  clashConfigs, cloneIdentity, createIdentity, dataOverview, deleteIdentity, editIdentity, environmentCheck,
  exportAllData, exportCookies, exportPack, extImport, extInstall, extList, extRemove, extSearch, importAllData, importCookies, importPack, previewPack, launchIdentity, listIdentities, openDataDir,
  proxyDelete, proxyImport, proxyRefresh, proxyRename, proxySetCore, rebuildIdentity, reorderIdentities, stopIdentity, systemProxy, type EnvironmentCheck,
} from "./api";
import {
  APP_ICON, COUNTRY_OPTIONS, CREATE_PRESETS, DOWNLOAD_ROUTES_FAILED, EXT_SOURCE_LABEL, OS_LABELS, VIEW_LABEL,
  cleanError, formatSize, formatUsers, loadCreateDefaults, safeFileStem, saveCreateDefaults,
  type SettingsTab, type View,
} from "./constants";
import { ConfirmDialog, MessageDialog, PromptDialog, ToastHost, copyText } from "./Dialog";
import Flag from "./Flag";
import InfoTip from "./InfoTip";
import Modal from "./Modal";
import { IdentityFormFields, type IdentityFormData, type NetChoice } from "./components/IdentityForm";
import {
  ActivityIcon, CheckShieldIcon, ClockIcon, DownloadIcon, FontIcon, HomeIcon,
  LayersIcon, MoonIcon, NetworkIcon, OsIcon, PlusIcon, PuzzleIcon,
  SettingsIcon, SunIcon, UpdateIcon,
} from "./components/Icons";
import { DownloadProgress, EnvChecks, Icon, PendingButton, SectionTitle, type EnvCardAction } from "./components/Ui";
import { useDialogs } from "./hooks/useDialogs";
import { useDownloads } from "./hooks/useDownloads";
import { editSnapshot, useCloseGuard, useWorkspace } from "./hooks/useWorkspace";
import { useSources } from "./hooks/useSources";
import DownloadsView from "./views/DownloadsView";
import HistoryView from "./views/HistoryView";
import EnvironmentsView, { defaultQuery, displayName, isActive, isUnknown, networkLabel, type EnvQuery } from "./views/EnvironmentsView";
import RecoveryView from "./views/RecoveryView";
import SettingsView from "./views/SettingsView";
import TasksView, { useTasks } from "./views/TasksView";

function formDataFromCreate(form: CreateRequest): IdentityFormData {
  return {
    name: form.name,
    note: form.note ?? "",
    os: form.os ?? "",
    country: form.country ?? "",
    ui_locale: form.ui_locale ?? "zh-CN",
    memory_cache: form.memory_cache ?? true,
    proxy_source: form.proxy_source ?? "",
    proxy_node: form.proxy_node ?? "",
    proxy_server: form.proxy_server ?? "",
  };
}

function formDataFromEdit(form: EditRequest): IdentityFormData {
  return {
    name: form.name ?? "",
    note: form.note ?? "",
    os: form.os ?? "",
    country: form.country ?? "",
    ui_locale: form.ui_locale ?? "",
    memory_cache: form.memory_cache ?? true,
    proxy_source: form.proxy_source ?? "",
    proxy_node: form.proxy_node ?? "",
    proxy_server: form.proxy_server ?? "",
  };
}

export default function App() {
  const dialogs = useDialogs();
  const jobs = useTasks();
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [pendingUpdate, setPendingUpdate] = useState<UpdateInfo | null>(null);
  const [updateError, setUpdateError] = useState("");
  const [installing, setInstalling] = useState(false);
  const [failedStops, setFailedStops] = useState<string[]>([]);
  const [stopProgress, setStopProgress] = useState<Set<string>>(new Set());
  const [identities, setIdentities] = useState<Identity[]>([]);
  const [identitiesLoaded, setIdentitiesLoaded] = useState(false);
  const receivedList = useRef(false);
  const [verified, setVerified] = useState(false);
  const [listError, setListError] = useState("");
  const [lastCheck, setLastCheck] = useState("");
  const [query, setQuery] = useState<EnvQuery>(defaultQuery);
  const [recoveryKind, setRecoveryKind] = useState<RecoveryEntry["kind"]>("trash");
  const [recoveryNotice, setRecoveryNotice] = useState<{ kind: RecoveryEntry["kind"]; text: string; key?: string } | null>(null);
  const [environment, setEnvironment] = useState<EnvironmentCheck | null>(null);
  const [busy, setBusy] = useState<Set<string>>(new Set());
  const busyRef = useRef(new Set<string>());
  const refreshRequest = useRef<Promise<void> | null>(null);
  const refreshQueued = useRef(false);
  const { view, setView, resetListScroll } = useWorkspace();
  const [settingsTab, setSettingsTab] = useState<SettingsTab>("data");
  const [theme, setTheme] = useState<"light" | "dark">(() => {
    try { return window.localStorage.getItem("cacer.theme") === "dark" ? "dark" : "light"; }
    catch { return "light"; }
  });

  // Modals & forms
  const [showCreate, setShowCreate] = useState(false);
  const [hasDraft, setHasDraft] = useState(false);
  const typedName = useRef(false);
  const [pausedEdit, setPausedEdit] = useState<Identity | null>(null);
  const [form, setForm] = useState<CreateRequest>(loadCreateDefaults);
  const [netChoice, setNetChoice] = useState<NetChoice>("direct");
  const initialCreate = useRef(form);
  const [editTarget, setEditTarget] = useState<Identity | null>(null);
  const [editForm, setEditForm] = useState<EditRequest>({});
  const [editNetChoice, setEditNetChoice] = useState<NetChoice>("direct");

  // Runtime & update tasks
  const [runtimeBusy, setRuntimeBusy] = useState(false);
  const runtimeBusyRef = useRef(false);
  const [downloadState, setDownloadState] = useState<RuntimeStatus | null>(null);
  const [update, setUpdate] = useState<UpdateInfo | null>(null);
  const [showUpdate, setShowUpdate] = useState(false);
  const [updateState, setUpdateState] = useState<UpdateStatus | null>(null);
  const [checkingUpdate, setCheckingUpdate] = useState(false);
  const updateBusy = useRef(false);
  const [appVersion, setAppVersion] = useState("…");
  const [checkingEnvironment, setCheckingEnvironment] = useState(false);
  const [showProxy, setShowProxy] = useState(false);
  const [proxyStep, setProxyStep] = useState<"ask" | "input">("ask");
  const [proxyValue, setProxyValue] = useState("");
  const [proxyTesting, setProxyTesting] = useState(false);
  const [proxyCheck, setProxyCheck] = useState<{ ok: boolean; text: string } | null>(null);
  const [proxyFallbackKind, setProxyFallbackKind] = useState<"python" | "local-python" | "fonts" | null>(null);
  const [failedTask, setFailedTask] = useState<"python" | "local-python" | "fonts" | null>(null);
  const [failedFontIds, setFailedFontIds] = useState<string[]>([]);
  const [failedFontInfo, setFailedFontInfo] = useState<FontOverview | null>(null);
  const proxyRetry = useRef<((proxy: string) => void) | null>(null);
  const [pythonPath, setPythonPath] = useState("");
  const [manualOpen, setManualOpen] = useState(false);
  const environmentRef = useRef<EnvironmentCheck | null>(null);
  const environmentRequest = useRef(0);
  const [copied, setCopied] = useState(false);

  // Fonts (dedicated view) & download proxy
  const [fontPlan, setFontPlan] = useState<FontOverview | null>(null);
  const [fontCountry, setFontCountry] = useState("");
  const [fontIdentity, setFontIdentity] = useState("__all__");
  const [selectedFonts, setSelectedFonts] = useState<string[]>([]);
  const [fontLoading, setFontLoading] = useState(false);
  const fontRequest = useRef(0);
  const [savedDownloadProxy, setSavedDownloadProxy] = useState("");
  const [performanceMode, setPerformanceMode] = useState<PerformanceMode>("balanced");
  const [closeToTray, setCloseToTray] = useState(false);
  const downloadSettingsVersion = useRef(0);

  // Proxy, Extensions, Data, History
  const { proxySourceList, proxyLoaded, proxyCore, setProxyCore, expandedSub, subNodeCache, loadProxy,
    loadNodes, toggleSubNodes, publishNodes, invalidateSources } = useSources(dialogs);
  const subNodes = subNodeCache[form.proxy_source ?? ""] ?? [];
  const editSubNodes = subNodeCache[editForm.proxy_source ?? ""] ?? [];
  const [clashSelected, setClashSelected] = useState<string[]>([]);
  const [clashFailures, setClashFailures] = useState<Record<string, string>>({});
  const [localClashConfigs, setLocalClashConfigs] = useState<ClashConfig[]>([]);
  const [showClash, setShowClash] = useState(false);
  const [clashLabels, setClashLabels] = useState<Record<string, string>>({});
  const [subBusy, setSubBusy] = useState<string | null>(null);
  const [sysProxyServer, setSysProxyServer] = useState("");
  const [dataInfo, setDataInfo] = useState<DataOverview | null>(null);
  const [noteTip, setNoteTip] = useState<{ x: number; y: number; above: boolean; text: string } | null>(null);
  const [extItems, setExtItems] = useState<ExtensionItem[]>([]);
  const [extLoaded, setExtLoaded] = useState(false);
  const [extResults, setExtResults] = useState<ExtensionSearchResult[]>([]);
  const [extQuery, setExtQuery] = useState("");
  const [extBusy, setExtBusy] = useState<string | null>(null);
  const [extSearched, setExtSearched] = useState(false);

  const hasActive = identities.some(isActive);
  const downloadLog = useDownloads(dialogs, view === "downloads", hasActive && !runtimeBusy);
  const currentDraft = editTarget ?? pausedEdit;
  const editDirty = !!currentDraft && JSON.stringify(editSnapshot(currentDraft)) !== JSON.stringify({ choice: editNetChoice, data: editForm });
  const createDirty = (hasDraft || showCreate) &&
    (netChoice !== "direct" || JSON.stringify(formDataFromCreate(form)) !== JSON.stringify(formDataFromCreate(initialCreate.current)));
  const backgroundWork = !!(extBusy || subBusy || downloadLog.clearing);
  const backgroundRef = useRef(backgroundWork);
  useLayoutEffect(() => { backgroundRef.current = backgroundWork; }, [backgroundWork]);
  const installBlocked = !!(busy.size || runtimeBusy || updateState || backgroundWork);
  const confirmLeave = useCloseGuard(dialogs, createDirty || editDirty, installBlocked || installing);

  function showEnvironments(changes: Partial<EnvQuery> = {}) {
    setQuery({ ...defaultQuery, ...changes });
    setView("environments");
    resetListScroll();
  }

  function showRecovery(kind: RecoveryEntry["kind"]) {
    setRecoveryKind(kind);
    setRecoveryNotice(null);
    setView("recovery");
  }

  const showCreateRef = useRef(showCreate);
  const editTargetRef = useRef(editTarget);
  const formRef = useRef(form);
  const editFormRef = useRef(editForm);
  const subBusyRef = useRef(subBusy);
  const extBusyRef = useRef(extBusy);
  const localClashRef = useRef(localClashConfigs);
  const extRequest = useRef(0);
  useLayoutEffect(() => { showCreateRef.current = showCreate; }, [showCreate]);
  useLayoutEffect(() => { editTargetRef.current = editTarget; }, [editTarget]);
  useLayoutEffect(() => { formRef.current = form; }, [form]);
  useLayoutEffect(() => { editFormRef.current = editForm; }, [editForm]);
  useLayoutEffect(() => { subBusyRef.current = subBusy; }, [subBusy]);
  useLayoutEffect(() => { extBusyRef.current = extBusy; }, [extBusy]);
  useLayoutEffect(() => { localClashRef.current = localClashConfigs; }, [localClashConfigs]);

  function acceptList(list: Identity[]) {
    receivedList.current = true;
    setIdentities(list);
    setIdentitiesLoaded(true);
    setVerified(true);
    setListError("");
    setLastCheck(new Date().toLocaleTimeString());
    const active = new Set(list.filter(isActive).map((it) => it.id));
    setFailedStops((old) => old.filter((id) => active.has(id)));
    setProblems((old) => Object.fromEntries(Object.entries(old).filter(([id, reason]) =>
      list.some((it) => it.id === id) && (reason === "停止失败" ? active.has(id) : !active.has(id))
    )));
    setPausedEdit((old) => (old && list.some((it) => it.id === old.id) ? old : null));
  }

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try { window.localStorage.setItem("cacer.theme", theme); } catch { /* ignore */ }
  }, [theme]);
  const startupSent = useRef(false);
  useEffect(() => {
    if (startupSent.current) return;
    startupSent.current = true;
    void updateStartup().then((notice) => {
      if (notice) void dialogs.showMessage({
        title: "上次更新需要核对", message: cleanError(notice.message), filePath: notice.path, tone: "warning",
      });
    }).catch((e) => dialogs.showError(e, "无法确认更新状态"));
    // Instant (<2ms) native-Rust snapshot so the home screen renders all
    // environments immediately without flashing an empty state while Python boots.
    listIdentitiesCached()
      .then((cached) => {
        if (!receivedList.current && cached.length) {
          setIdentities(cached);
          setIdentitiesLoaded(true);
        }
      })
      .catch(() => {});
    checkEnvironment();
    checkUpdate()
      .then((info) => { setUpdate(info); })
      .catch(() => {});
    getVersion().then(setAppVersion).catch(() => {});
    const settingsVersion = downloadSettingsVersion.current;
    downloadSettings().then((s) => {
      if (settingsVersion === downloadSettingsVersion.current) setSavedDownloadProxy(s.proxy || "");
    }).catch((e) => dialogs.showError(e, "无法读取管理器下载设置"));
    managerPrefs().then((p) => setCloseToTray(Boolean(p.close_to_tray))).catch(() => {});
    runtimePrefs().then((p) => { if (p?.performance_mode) setPerformanceMode(p.performance_mode); }).catch(() => {});
  }, []);
  useEffect(() => {
    if (view === "fonts") loadFontPlan();
  }, [view, fontCountry, fontIdentity]);
  useEffect(() => {
    const timer = setInterval(() => {
      if (!document.hidden && !runtimeBusyRef.current) refresh();
    }, hasActive ? 3000 : 10000);
    const onVisible = () => {
      if (!document.hidden && !runtimeBusyRef.current) refresh();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [hasActive]);
  useEffect(() => {
    if (view === "proxy" && environmentRef.current?.ready) void loadProxy();
    if (view === "extensions") loadExtensions();
    if (view === "overview" || view === "proxy" || view === "settings") loadData();
  }, [view]);
  useEffect(() => {
    const block = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null;
      if (target?.closest("input, textarea, code, pre, [contenteditable='true'], .selectable")) return;
      event.preventDefault();
    };
    document.addEventListener("contextmenu", block);
    return () => document.removeEventListener("contextmenu", block);
  }, []);

  function openSettings(tab: SettingsTab = "data") {
    setSettingsTab(tab);
    setView("settings");
    loadData();
  }

  function refresh(afterMutation = false): Promise<void> {
    if (!environmentRef.current?.ready) return Promise.resolve();
    if (refreshRequest.current) {
      if (afterMutation) refreshQueued.current = true;
      return refreshRequest.current;
    }
    refreshQueued.current = true;
    refreshRequest.current = (async () => {
      while (refreshQueued.current) {
        refreshQueued.current = false;
        try {
          const list = await listIdentities();
          if (environmentRef.current?.ready && !refreshQueued.current) acceptList(list);
        } catch (e) {
          if (environmentRef.current?.ready && !refreshQueued.current) {
            setIdentitiesLoaded(true);
            setVerified(false);
            setListError(cleanError(e));
          }
        }
      }
    })().finally(() => { refreshRequest.current = null; });
    return refreshRequest.current;
  }

  async function checkEnvironment(force = false) {
    const request = ++environmentRequest.current;
    setCheckingEnvironment(true);
    try {
      const result = await environmentCheck(force);
      if (request !== environmentRequest.current) return null;
      environmentRef.current = result;
      setEnvironment(result);
      if (!result.python_detected) setManualOpen(true);
      if (result.ready) {
        await Promise.all([refresh(true), loadExtensions(), loadProxy()]);
      } else {
        setIdentitiesLoaded(true);
        setVerified(false);
        setListError("");
      }
      return result;
    } catch (e) {
      if (request !== environmentRequest.current) return null;
      setEnvironment(null);
      setVerified(false);
      setListError(cleanError(e));
      setIdentitiesLoaded(true);
      environmentRef.current = null;
      dialogs.showError(e, "环境检查失败");
      return null;
    } finally {
      if (request === environmentRequest.current) setCheckingEnvironment(false);
    }
  }

  function offerProxy(retry: (proxy: string) => void, fallbackKind: "python" | "local-python" | "fonts" | null = null) {
    proxyRetry.current = retry;
    setProxyFallbackKind(fallbackKind);
    setProxyCheck(null);
    setProxyStep("ask");
    setShowProxy(true);
    setProxyValue(savedDownloadProxy);
  }
  function openManualGuide(kind: "python" | "local-python" | "fonts") {
    proxyRetry.current = null;
    setShowProxy(false);
    setCopied(false);
    if (kind === "fonts") {
      fontOverview(fontIdentity, fontCountry).then(setFailedFontInfo).catch(() => {});
    }
    setFailedTask(kind);
  }
  async function checkProxyConnectivity(raw?: string): Promise<boolean> {
    const target = (raw ?? proxyValue).trim();
    if (!target) {
      setProxyCheck({ ok: false, text: "请先填写代理地址（例如 http://127.0.0.1:7890）" });
      return false;
    }
    setProxyTesting(true);
    setProxyCheck(null);
    try {
      const res = await testDownloadProxy(target);
      setProxyCheck({ ok: true, text: `访问 GitHub 更新页成功 · ${res.latency_ms} ms · ${new Date().toLocaleTimeString()}` });
      return true;
    } catch (e) {
      setProxyCheck({ ok: false, text: cleanError(e) });
      return false;
    } finally {
      setProxyTesting(false);
    }
  }
  async function applyProxy(clear = false) {
    const proxy = clear ? "" : proxyValue.trim();
    if (!clear) {
      if (!proxy) return;
      const ok = await checkProxyConnectivity(proxy);
      if (!ok) return;
    }
    setProxyTesting(true);
    try {
      if (!await saveDownloadProxySetting(proxy)) return;
      setShowProxy(false);
      setProxyCheck(null);
      const retry = proxyRetry.current;
      proxyRetry.current = null;
      retry?.(proxy);
    } finally { setProxyTesting(false); }
  }
  async function importOfflineFontZip(retryIds?: string[]) {
    let chosen: string | null;
    try {
      chosen = await pickDialog({
        kind: "open_file",
        title: "选择已下载的字体或运行时离线包 (.zip)",
        filter: "离线压缩包 (*.zip)|*.zip",
        defaultDir: "downloads",
      });
    } catch (e) { dialogs.showError(e, "无法打开文件选择窗口"); return; }
    if (!chosen) return;
    try {
      const imported = await importRuntimeArchive(chosen);
      dialogs.showToast(`校验通过：已导入「${imported.name}」`);
      if (imported.kind === "font_pack" || imported.kind === "fonts") {
        const idsToInstall = retryIds?.length
          ? Array.from(new Set([...retryIds, imported.id]))
          : imported.kind === "font_pack" ? [imported.id] : [];
        setFailedTask(null);
        await setupRuntime("fonts", idsToInstall);
      } else if (imported.kind === "python") {
        setFailedTask(null);
        await setupRuntime("python");
      }
    } catch (e) {
      dialogs.showError(e, "导入离线包失败");
    }
  }
  async function testProxyResult(raw: string): Promise<{ ok: boolean; text: string }> {
    const target = raw.trim();
    if (!target) return { ok: false, text: "请先填写代理地址" };
    try {
      const res = await testDownloadProxy(target);
      return { ok: true, text: `访问 GitHub 更新页成功 · ${res.latency_ms} ms · ${new Date().toLocaleTimeString()}` };
    } catch (e) {
      return { ok: false, text: cleanError(e) };
    }
  }
  async function saveDownloadProxySetting(proxy: string) {
    return withBusy("download-preferences", async () => {
      ++downloadSettingsVersion.current;
      await saveDownloadSettings({ proxy });
      setSavedDownloadProxy(proxy);
      dialogs.showToast(proxy ? "已保存下载代理" : "已清除下载代理");
    }, "保存管理器下载设置失败", false);
  }

  /// Shared runner for long-running cancellable runtime/pip/font operations.
  async function runRuntimeTask(
    initialMessage: string,
    work: () => Promise<void>,
    opts: {
      onSuccess?: () => Promise<void> | void;
      errorTitle: string;
      failKind: "python" | "local-python" | "fonts";
      proxyOverride?: string;
      retryWithProxy: (proxy: string) => void;
    },
  ): Promise<boolean> {
    if (runtimeBusyRef.current) {
      dialogs.showToast("当前有运行资源正在准备，请稍候完成后再试", "info");
      return false;
    }
    runtimeBusyRef.current = true;
    setRuntimeBusy(true);
    setDownloadState({ busy: true, message: initialMessage, downloaded: 0, total: 0 });
    const finish = jobs.start(opts.failKind === "fonts" ? "准备字体" : "配置本机运行环境");
    let active = true;
    const timer = window.setInterval(() => runtimeStatus().then((s) => { if (active && s.busy) setDownloadState(s); }).catch(() => {}), 450);
    try {
      await work();
      await opts.onSuccess?.();
      finish("done");
      return true;
    } catch (e) {
      const message = cleanError(e);
      finish(message.includes("已取消") ? "cancelled" : "failed", message);
      if (!message.includes("已取消")) {
        if (!message.includes(DOWNLOAD_ROUTES_FAILED)) {
          dialogs.showError(message, opts.errorTitle);
        } else if (opts.proxyOverride !== undefined) {
          setCopied(false);
          if (opts.failKind === "fonts") {
            fontOverview(fontIdentity, fontCountry).then(setFailedFontInfo).catch(() => {});
          }
          setFailedTask(opts.failKind);
        } else {
          offerProxy(opts.retryWithProxy, opts.failKind);
        }
      }
      return false;
    } finally {
      active = false;
      window.clearInterval(timer);
      runtimeBusyRef.current = false;
      setRuntimeBusy(false);
      setDownloadState(null);
    }
  }

  function setupRuntime(kind: "python" | "fonts", fontIds: string[] = [], proxyOverride?: string, initialMessage?: string) {
    if (kind === "fonts") {
      setFailedFontIds(fontIds);
    }
    return runRuntimeTask(
      initialMessage || "正在准备下载…",
      () => installRuntime(kind, proxyOverride ?? "", fontIds).then(() => {}),
      {
        onSuccess: async () => {
          if (kind === "fonts") await loadFontPlan();
          await checkEnvironment();
          dialogs.showToast(kind === "python" ? "独立运行时已就绪" : "字体已准备完成");
        },
        errorTitle: kind === "python" ? "运行时安装失败" : "字体下载失败",
        failKind: kind,
        proxyOverride,
        retryWithProxy: (retryProxy) => { void setupRuntime(kind, fontIds, retryProxy, initialMessage); },
      },
    );
  }

  function prepareAllRuntime(proxyOverride?: string) {
    return runRuntimeTask(
      "正在一键配置运行环境…",
      () => prepareRuntime(proxyOverride ?? "").then(() => {}),
      {
        onSuccess: async () => {
          await checkEnvironment();
          dialogs.showToast("运行环境已全部就绪，现在可以创建并启动浏览器");
        },
        errorTitle: "运行环境配置失败",
        failKind: environmentRef.current?.python_detected ? "local-python" : "python",
        proxyOverride,
        retryWithProxy: (retryProxy) => { void prepareAllRuntime(retryProxy); },
      },
    );
  }

  function setupLocalRuntime(customPath?: string, proxyOverride?: string) {
    return runRuntimeTask(
      "正在检查本机 Python…",
      () => setupLocalPython(customPath, proxyOverride ?? "").then(() => {}),
      {
        onSuccess: async () => {
          await checkEnvironment();
          dialogs.showToast("已复用本机 Python 完成依赖配置");
        },
        errorTitle: "配置 Python 失败",
        failKind: "local-python",
        proxyOverride,
        retryWithProxy: (retryProxy) => { void setupLocalRuntime(customPath, retryProxy); },
      },
    );
  }

  async function manualCheckUpdate() {
    if (checkingUpdate) return;
    setCheckingUpdate(true);
    try {
      const info = await checkUpdate();
      setUpdate(info);
      if (info.available) {
        setShowUpdate(true);
      } else {
        dialogs.showToast(`当前已是最新版本（v${info.current}）`, "info");
      }
    } catch (e) {
      dialogs.showError(e, "检查更新失败");
    } finally {
      setCheckingUpdate(false);
    }
  }

  async function startUpdate(proxyRetried = false) {
    if (updateBusy.current || !update) return;
    updateBusy.current = true;
    setShowUpdate(false);
    setView("tasks");
    setPendingUpdate(null);
    setUpdateError("");
    const finish = jobs.start(`下载更新 v${update.latest}`);
    setUpdateState({ busy: true, message: "正在准备下载", downloaded: 0, total: update.size });
    let active = true;
    const timer = window.setInterval(() => updateStatus().then((s) => { if (active && s.busy) setUpdateState(s); }).catch(() => {}), 500);
    try {
      await downloadUpdate(update.sha256);
      setPendingUpdate(update);
      finish("done", "已校验更新包，等待确认安装");
      await refresh(true);
    } catch (e) {
      const message = cleanError(e);
      finish(message.includes("已取消") ? "cancelled" : "failed", message);
      if (!message.includes("已取消")) {
        if (message.includes(DOWNLOAD_ROUTES_FAILED) && !proxyRetried) offerProxy(() => { void startUpdate(true); });
        else dialogs.showError(message, "更新下载失败");
      }
    } finally {
      active = false;
      window.clearInterval(timer);
      updateBusy.current = false;
      setUpdateState(null);
    }
  }

  async function confirmInstall() {
    const working = () => busyRef.current.size > 0 || runtimeBusyRef.current || backgroundRef.current;
    if (!pendingUpdate || updateBusy.current || working()) return;
    if (!(await confirmLeave(true)) || updateBusy.current || working()) return;
    updateBusy.current = true;
    setInstalling(true);
    setUpdateError("");
    const finish = jobs.start(`提交安装 v${pendingUpdate.latest}`);
    try {
      const list = await verifiedList();
      if (list.some(isUnknown)) throw new Error("部分环境的运行状态未知，请重新核对。");
      if (list.some(isActive)) throw new Error("又有环境正在启动或运行，请先停止。");
      if (working()) throw new Error("仍有任务正在进行，请稍后重试。");
      await installUpdate(pendingUpdate.sha256);
      finish("done", "已提交安装，等待重启");
    } catch (e) {
      const message = cleanError(e);
      finish("failed", message);
      setUpdateError(message);
      updateBusy.current = false;
      setInstalling(false);
      await refresh(true);
    }
  }

  async function loadFontPlan() {
    if (!environmentRef.current?.ready && fontIdentity === "__all__") {
      setFontLoading(false);
      setFontPlan(null);
      return;
    }
    const request = ++fontRequest.current;
    setFontLoading(true);
    try {
      const plan = await fontOverview(fontIdentity, fontCountry);
      if (request !== fontRequest.current) return;
      setFontPlan(plan);
      setSelectedFonts(plan.packs.filter((pack) => pack.required && !pack.cached).map((pack) => pack.id));
    } catch (e) {
      if (request === fontRequest.current) { setFontPlan(null); dialogs.showError(e, "读取字体索引失败"); }
    } finally {
      if (request === fontRequest.current) setFontLoading(false);
    }
  }

  async function browsePython(kind: "dir" | "file", autoSetup = false) {
    if (runtimeBusyRef.current) return;
    try {
      const chosen = await pickPythonPath(kind);
      if (!chosen) return;
      setPythonPath(chosen);
      if (autoSetup) await setupLocalRuntime(chosen);
    } catch (e) { dialogs.showError(e, "无法打开选择窗口"); }
  }

  async function applyPython() {
    if (!pythonPath.trim()) return;
    await setupLocalRuntime(pythonPath);
  }

  async function launchPrepared(id: string) {
    if (!environmentRef.current?.ready) {
      const ok = await prepareAllRuntime();
      if (!ok || !environmentRef.current?.ready) return false;
    }
    const plan = await fontOverview(id);
    if (!plan.ready) {
      const target = identities.find((it) => it.id === id);
      const label = target ? displayName(target) : id;
      const neededIds = plan.packs.filter((pack) => pack.required && !pack.cached).map((pack) => pack.id);
      if (!neededIds.length) throw new Error("未能确定缺少的字体，请在字体库刷新后重试");
      const answer = await dialogs.showConfirm({
        tone: "info",
        title: "启动前需要补充字体",
        message: `「${label}」还需要 ${neededIds.length} 个字体包，约 ${formatSize(plan.missing_size)}。完成后将自动启动，已安装的字体可供其他环境使用。\n\n也可以稍后在「字体库」导入离线包。`,
        confirmLabel: "下载并启动",
        cancelLabel: "暂不启动",
      });
      if (!answer.confirmed) return false;
      const ok = await setupRuntime(
        "fonts",
        neededIds,
        undefined,
        `正在为「${label}」准备配套字体，完成后自动启动…`,
      );
      if (!ok) return false;
      if (!(await fontOverview(id)).ready) throw new Error("仍有字体未就绪，请在字体库核对后再启动");
    }
    await launchIdentity(id);
    return true;
  }

  const guideText = environment?.manual_commands ?? "正在读取安装命令…";
  function handleEnvAction(action: EnvCardAction) {
    if (action === "engine") {
      void dialogs.showMessage({ tone: "warning", title: "浏览器引擎缺失", message: "浏览器引擎随安装包提供，请重新运行当前版本的安装程序修复。" });
      return;
    }
    if (action === "prepare") { void prepareAllRuntime(); return; }
    if (action === "local-python") { void setupLocalRuntime(); return; }
    if (action === "pick-dir") { void browsePython("dir", true); return; }
    setManualOpen(true);
    openSettings("runtime");
  }

  async function copyGuide() {
    if (!(await copyText(guideText))) return dialogs.showToast("复制失败，请手动复制命令", "warning");
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  }

  async function withBusy<T>(key: string, op: () => Promise<T>, errorTitle = "操作失败", refreshList = true): Promise<boolean> {
    if (busyRef.current.has(key) || installing) return false;
    const match = /^(?:launch|stop|edit|del|export|clone|cookies|cookies-import)-(.+)$/.exec(key);
    const target = match ? identities.find((it) => it.id === match[1]) : undefined;
    const action = key.startsWith("launch-") ? "提交启动请求" : errorTitle.replace(/失败$/, "");
    const finish = jobs.start(target ? `${action} · ${displayName(target)}` : action);
    busyRef.current.add(key);
    setBusy(new Set(busyRef.current));
    try {
      const result = await op();
      if (refreshList) await refresh(true);
      if (result === false) {
        finish("cancelled", "未完成准备，操作已暂停");
        return false;
      }
      if (target && /^(stop|launch)-/.test(key)) {
        setProblems((old) => { const next = { ...old }; delete next[target.id]; return next; });
      }
      finish("done", key.startsWith("launch-") ? "已提交启动请求，窗口就绪情况见启动记录" : "");
      return true;
    } catch (e) {
      finish("failed", cleanError(e));
      if (target && /^(stop|launch)-/.test(key)) {
        setProblems((old) => ({ ...old, [target.id]: errorTitle }));
      }
      dialogs.showError(e, errorTitle);
      if (refreshList) await refresh(true);
      return false;
    } finally {
      busyRef.current.delete(key);
      setBusy(new Set(busyRef.current));
    }
  }

  async function scanClash() {
    if (subBusyRef.current) return;
    subBusyRef.current = "scanning";
    setSubBusy("正在扫描本机代理配置（Clash / v2rayN）…");
    try {
      const configs = (await clashConfigs()).configs;
      setLocalClashConfigs(configs);
      setClashSelected(configs.map((c) => c.path));
      setClashFailures({});
      setClashLabels(Object.fromEntries(configs.map((c) => [c.path, c.name])));
      if (!configs.length) dialogs.showToast("未扫描到本机 Clash / v2rayN 代理配置", "info");
      else setShowClash(true);
    } catch (e) { dialogs.showError(e, "扫描失败"); }
    finally { subBusyRef.current = null; setSubBusy(null); }
  }

  async function loadData() {
    try { setDataInfo(await dataOverview()); }
    catch (e) { dialogs.showError(e, "读取数据目录失败"); }
  }
  async function loadExtensions() {
    if (!environmentRef.current?.ready) return;
    const seq = ++extRequest.current;
    try {
      const res = await extList();
      if (seq !== extRequest.current) return;
      setExtItems(res.extensions);
      setExtLoaded(true);
    } catch (e) {
      if (seq === extRequest.current) dialogs.showError(e, "读取扩展列表失败");
    }
  }

  function searchExtensions() {
    const query = extQuery.trim();
    if (!query || extBusyRef.current) return;
    extBusyRef.current = "search";
    setExtBusy("search");
    extSearch(query, 20)
      .then((data) => { setExtResults(data.results); setExtSearched(true); })
      .catch((e) => dialogs.showError(e, "搜索扩展失败"))
      .finally(() => { extBusyRef.current = null; setExtBusy(null); });
  }
  function installExtension(slug: string) {
    if (extBusyRef.current) return;
    const key = `install-${slug}`;
    extBusyRef.current = key;
    setExtBusy(key);
    extInstall(slug)
      .then(async (item) => {
        await loadExtensions();
        setExtResults((results) => results.map((result) => result.slug === slug ? { ...result, installed: true } : result));
        dialogs.showToast(`已安装「${item.name}」`);
      })
      .catch((e) => dialogs.showError(e, "安装扩展失败"))
      .finally(() => { extBusyRef.current = null; setExtBusy(null); });
  }
  async function importExtension(mode: "file" | "dir") {
    if (extBusyRef.current) return;
    try {
      const chosen = await pickDialog(mode === "file"
        ? { kind: "open_file", title: "选择 Firefox 扩展包", filter: "扩展安装包 (*.xpi;*.zip)|*.xpi;*.zip|所有文件 (*.*)|*.*", defaultDir: "downloads" }
        : { kind: "open_dir", title: "选择已解压的扩展文件夹" });
      if (!chosen || extBusyRef.current || installing) return;
      extBusyRef.current = "import";
      setExtBusy("import");
      const item = await extImport(chosen);
      await loadExtensions();
      dialogs.showToast(`已导入扩展「${item.name}」`);
    } catch (e) {
      dialogs.showError(e, "导入扩展失败");
    } finally {
      extBusyRef.current = null;
      setExtBusy(null);
    }
  }
  async function removeExtension(item: ExtensionItem) {
    if (extBusyRef.current) return;
    const { confirmed } = await dialogs.showConfirm({
      title: "卸载扩展",
      message: `确定卸载「${item.name}」吗？卸载后所有环境都不再加载。`,
      confirmLabel: "卸载",
      danger: true,
    });
    if (!confirmed || extBusyRef.current || installing) return;
    const key = `remove-${item.slug}`;
    extBusyRef.current = key;
    setExtBusy(key);
    extRemove(item.slug)
      .then(async () => {
        await loadExtensions();
        setExtResults((results) => results.map((result) => result.slug === item.slug ? { ...result, installed: false } : result));
      })
      .catch((e) => dialogs.showError(e, "卸载失败"))
      .finally(() => { extBusyRef.current = null; setExtBusy(null); });
  }
  function toggleEditExtension(slug: string, enabled: boolean) {
    setEditForm((prev) => {
      const disabled = prev.disabled_extensions ?? [];
      return {
        ...prev,
        disabled_extensions: enabled
          ? disabled.filter((value) => value !== slug)
          : Array.from(new Set([...disabled, slug])),
      };
    });
  }

  function openDataFolder() { openDataDir().catch((e) => dialogs.showError(e)); }
  function refreshSystemProxy() {
    systemProxy()
      .then((res) => setSysProxyServer(res.enabled && res.server ? res.server : ""))
      .catch(() => setSysProxyServer(""));
  }
  function resetDraft() {
    typedName.current = false;
    setHasDraft(false);
    initialCreate.current = loadCreateDefaults();
    setForm(initialCreate.current);
    setNetChoice("direct");
    setShowCreate(false);
  }

  function keepDraft() {
    if (busyRef.current.has("create")) return;
    setHasDraft(true);
    setShowCreate(false);
  }

  function openCreate() {
    if (busyRef.current.has("create")) return;
    if (form.proxy_source) void loadNodes(form.proxy_source);
    setShowCreate(true);
    refreshSystemProxy();
    if (!proxyLoaded && environmentRef.current?.ready) void loadProxy();
  }
  function chooseSubSource(source: string, forEdit: boolean) {
    if (forEdit) setEditForm((prev) => ({ ...prev, proxy_source: source, proxy_node: "" }));
    else setForm((prev) => ({ ...prev, proxy_source: source || null, proxy_node: null }));
    if (environmentRef.current?.ready) void loadNodes(source);
  }
  function autoSelectImportedSource(sourceName: string, nodesAlreadyPublished = false) {
    if (showCreateRef.current && !formRef.current.proxy_source) {
      setNetChoice("sub");
      setForm((prev) => (prev.proxy_source ? prev : { ...prev, proxy_source: sourceName, proxy_node: null }));
      if (!nodesAlreadyPublished) void loadNodes(sourceName);
    } else if (editTargetRef.current && !isActive(editTargetRef.current) && !editFormRef.current.proxy_source) {
      setEditNetChoice("sub");
      setEditForm((prev) => (prev.proxy_source ? prev : { ...prev, proxy_source: sourceName, proxy_node: "" }));
      if (!nodesAlreadyPublished) void loadNodes(sourceName);
    }
  }
  async function importSource(kind: "file" | "url" | "text", value: string, label: string) {
    let result = await proxyImport(kind, value, "", label);
    if ("conflict" in result) {
      const sourceName = result.name;
      const linked = identities.filter((it) => it.proxy_source === sourceName);
      const { confirmed, checked } = await dialogs.showConfirm({
        title: "发现同名配置",
        message: [
          `已有「${result.label}」（${sourceName}）。默认另存一份，保留原配置。`,
          linked.length ? `仍有关联的环境（${linked.length}）\n${linked.map(displayName).join("、")}` : "",
          result.remote && kind !== "url" ? "替换为本地配置将同时移除原订阅地址。" : "",
        ].filter(Boolean).join("\n\n"),
        checkboxLabel: "替换原配置和备注，影响所有关联环境",
        checkboxDefault: false,
        confirmLabel: "按所选方式保存",
        cancelLabel: "跳过",
        danger: true,
      });
      if (!confirmed) return null;
      result = await proxyImport(kind, value, "", label, checked ? "replace" : "copy", result.revision);
      if ("conflict" in result) throw new Error("配置在确认后已改变，请重试。");
    }
    publishNodes(result.name, result.nodes);
    return result;
  }

  async function doImport(kind: "file" | "url" | "text", value: string, label = "") {
    if (subBusyRef.current) return false;
    subBusyRef.current = "importing";
    setSubBusy("正在导入订阅…");
    const finish = jobs.start("导入订阅");
    try {
      const result = await importSource(kind, value, label);
      if (!result) { finish("cancelled", "已跳过同名配置"); return false; }
      await loadProxy(result);
      autoSelectImportedSource(result.name, true);
      const summary = `已导入「${result.label}」（${result.count} 个节点）`;
      finish("done", summary);
      dialogs.showToast(summary);
      return true;
    } catch (e) {
      finish("failed", cleanError(e));
      dialogs.showError(e, "导入订阅失败");
      return false;
    } finally { subBusyRef.current = null; setSubBusy(null); }
  }
  async function importBy(kind: "file" | "url" | "text") {
    if (kind === "file") {
      try {
        const chosen = await pickDialog({
          kind: "open_file",
          title: "选择代理配置文件（Clash YAML / v2rayN guiNDB.db / 节点文本）",
          filter: "代理配置 (*.yaml;*.yml;*.db;*.txt)|*.yaml;*.yml;*.db;*.txt|所有文件 (*.*)|*.*",
          defaultDir: "downloads",
        });
        if (!chosen) return;
        await doImport("file", chosen, "");
      } catch (e) { dialogs.showError(e, "选择文件失败"); }
      return;
    }
    if (kind === "text") {
      const result = await dialogs.showPrompt({
        title: "粘贴节点链接",
        description: "支持 vmess://、vless://、trojan://、ss://、hy2://（每行一条），或直接粘贴 Base64 / Clash YAML 文本。",
        fields: [
          { key: "text", label: "节点链接或配置内容", placeholder: "vless://...\nvmess://...\ntrojan://...", required: true, multiline: true, rows: 6 },
          { key: "label", label: "备注名（选填）", placeholder: "留空自动命名" },
        ],
        confirmLabel: "导入",
      });
      if (!result?.text) return;
      await doImport("text", result.text, result.label ?? "");
      return;
    }
    const result = await dialogs.showPrompt({
      title: "导入订阅链接",
      fields: [
        { key: "url", label: "订阅链接（支持 Clash YAML 与通用 Base64 订阅）", placeholder: "https://…", required: true },
        { key: "label", label: "备注名（选填）", placeholder: "留空自动命名" },
      ],
      confirmLabel: "导入",
    });
    if (!result?.url) return;
    await doImport("url", result.url, result.label ?? "");
  }
  async function importFromClash(config: ClashConfig) {
    const saved = await doImport("file", config.path, (clashLabels[config.path] ?? config.name).trim());
    if (!saved) return;
    const next = localClashRef.current.filter((item) => item.path !== config.path);
    localClashRef.current = next;
    setLocalClashConfigs(next);
    setClashSelected((old) => old.filter((path) => path !== config.path));
    setClashFailures((old) => { const nextFailures = { ...old }; delete nextFailures[config.path]; return nextFailures; });
    if (showCreateRef.current || editTargetRef.current || next.length === 0) setShowClash(false);
  }
  async function importAllClash() {
    const selected = localClashConfigs.filter((c) => clashSelected.includes(c.path));
    if (subBusyRef.current || !selected.length) return;
    subBusyRef.current = "batch";
    const failures: Record<string, string> = {};
    const done: string[] = [];
    const finish = jobs.start(`批量导入 ${selected.length} 份配置`);
    let skipped = 0;
    let firstImported = "";
    try {
      for (const config of selected) {
        const completed = done.length + Object.keys(failures).length;
        setSubBusy(`正在导入 ${selected.indexOf(config) + 1}/${selected.length} · ${config.name}`);
        finish("working", `已处理 ${completed} 项`);
        try {
          const imported = await importSource("file", config.path, (clashLabels[config.path] ?? config.name).trim());
          if (!imported) { skipped++; continue; }
          done.push(config.path);
          if (!firstImported) firstImported = imported.name;
        } catch (e) {
          failures[config.path] = cleanError(e);
        }
      }
      await loadProxy();
      const doneSet = new Set(done);
      const remaining = localClashConfigs.filter((c) => !doneSet.has(c.path));
      const failedItems = localClashConfigs.filter((c) => failures[c.path]);
      setLocalClashConfigs(remaining);
      setClashSelected(failedItems.map((c) => c.path));
      setClashFailures(failures);
      if (firstImported) autoSelectImportedSource(firstImported, true);
      const summary = `成功 ${done.length} 项，失败 ${failedItems.length} 项，跳过 ${skipped} 项`;
      finish(failedItems.length ? "failed" : "done", [summary, ...failedItems.map((c) => `${c.name} · ${failures[c.path]}`)].join("\n"));
      if (!failedItems.length && !skipped && remaining.length === 0) setShowClash(false);
      dialogs.showToast(summary, failedItems.length ? "warning" : "success");
    } finally { subBusyRef.current = null; setSubBusy(null); }
  }
  async function renameSource(source: ProxySource) {
    if (subBusyRef.current) return;
    const result = await dialogs.showPrompt({
      title: "修改订阅备注",
      fields: [{ key: "label", label: "备注名", defaultValue: source.label, placeholder: "留空恢复默认" }],
      confirmLabel: "保存",
    });
    if (!result || subBusyRef.current) return;
    subBusyRef.current = "rename";
    setSubBusy("正在保存备注名…");
    proxyRename(source.name, result.label ?? "")
      .then(() => loadProxy())
      .catch((e) => dialogs.showError(e, "修改备注失败"))
      .finally(() => { subBusyRef.current = null; setSubBusy(null); });
  }
  async function refreshSource(source: ProxySource) {
    setSubBusy(`正在更新订阅「${source.label}」…`);
    try {
      const result = await proxyRefresh(source.name);
      await loadProxy(result);
      dialogs.showToast(`已更新「${result.label}」（${result.count} 个节点）`);
    } catch (e) {
      dialogs.showError(e, "更新订阅失败");
    } finally {
      setSubBusy(null);
    }
  }
  async function removeSource(source: ProxySource) {
    const linked = identities.filter((it) => it.proxy_source === source.name);
    const { confirmed } = await dialogs.showConfirm({
      title: "删除代理订阅",
      message: `确定删除「${source.label}」吗？` + (linked.length ? `以下环境需要重新选择节点。\n${linked.map(displayName).join("、")}` : ""),
      confirmLabel: "删除",
      danger: true,
    });
    if (!confirmed || subBusyRef.current) return;
    subBusyRef.current = "delete";
    setSubBusy("正在删除…");
    proxyDelete(source.name)
      .then(() => { publishNodes(source.name); return loadProxy(); })
      .catch((e) => dialogs.showError(e, "删除失败"))
      .finally(() => { subBusyRef.current = null; setSubBusy(null); });
  }
  async function pickCore() {
    if (subBusyRef.current) return;
    try {
      const chosen = await pickDialog({
        kind: "open_file",
        title: "选择 mihomo 内核",
        filter: "mihomo 内核 (mihomo.exe)|mihomo.exe|可执行文件 (*.exe)|*.exe",
      });
      if (!chosen || subBusyRef.current) return;
      subBusyRef.current = "core";
      setSubBusy("正在检测内核…");
      const core = await proxySetCore(chosen);
      setProxyCore(core);
    } catch (e) { dialogs.showError(e, "设置内核失败"); }
    finally { subBusyRef.current = null; setSubBusy(null); }
  }

  function showNoteTip(event: ReactMouseEvent<HTMLSpanElement>, note: string) {
    if (!note) return;
    const rect = event.currentTarget.getBoundingClientRect();
    const above = rect.bottom + 150 > window.innerHeight;
    setNoteTip({
      x: Math.max(12, Math.min(rect.left, window.innerWidth - 380)),
      y: above ? rect.top : rect.bottom + 8,
      above,
      text: note,
    });
  }
  function hideNoteTip() { setNoteTip(null); }

  const create = () => withBusy("create", async () => {
    const payload: CreateRequest = {
      ...form,
      network: netChoice === "direct" ? "direct" : "proxy",
      proxy_server: netChoice === "custom" ? form.proxy_server : null,
      proxy_source: netChoice === "sub" ? form.proxy_source : null,
      proxy_node: netChoice === "sub" ? form.proxy_node : null,
    };
    const created = await createIdentity(payload);
    saveCreateDefaults(form);
    resetDraft();
    if (query.search || query.filter !== "all" || query.proxy || identities.length >= 50) showEnvironments({ search: created.id });
    else showEnvironments();
    dialogs.showToast(`已创建「${payload.name.trim()}」`);
  }, "创建环境失败");

  function openEdit(it: Identity) {
    if (pausedEdit) {
      if (pausedEdit.id !== it.id) {
        dialogs.showToast("请先完成或放弃正在编辑的草稿", "warning");
        return;
      }
      setEditTarget(pausedEdit);
      setPausedEdit(null);
      if (editForm.proxy_source) void loadNodes(editForm.proxy_source);
      return;
    }
    const initial = editSnapshot(it);
    setEditTarget(it);
    setEditForm(initial.data);
    setEditNetChoice(initial.choice);
    loadNodes(initial.choice === "sub" ? it.proxy_source ?? "" : "");
    refreshSystemProxy();
    if (!proxyLoaded && environmentRef.current?.ready) void loadProxy();
    if (!extLoaded) void loadExtensions();
  }

  async function cancelEdit() {
    if (editBusy) return;
    if (editDirty && !(await dialogs.showConfirm({
      title: "放弃这次编辑？", message: "修改尚未保存。继续编辑可以保留刚才填写的内容。",
      confirmLabel: "放弃修改", cancelLabel: "继续编辑", danger: true,
    })).confirmed) return;
    setEditTarget(null);
    setEditForm({});
  }

  async function ensureStopped(target: Identity, actionLabel: string): Promise<boolean> {
    if (!verified || target.damaged || isUnknown(target)) {
      dialogs.showToast("尚未核对运行状态，请刷新后重试", "warning");
      return false;
    }
    if (!isActive(target)) return true;
    const { confirmed } = await dialogs.showConfirm({
      title: `「${displayName(target)}」仍在使用中`,
      message: `${actionLabel}前需要先停止该浏览器。是否立即停止并继续？`,
      confirmLabel: "停止并继续",
      danger: true,
    });
    if (!confirmed) return false;
    return withBusy(`stop-${target.id}`, () => stopIdentity(target.id), "停止失败");
  }

  async function exportTarget(target: Identity) {
    let output: string | null;
    try {
      output = await pickDialog({
        kind: "save_file",
        title: "导出身份包",
        filter: "Cacer 身份包 (*.sfx)|*.sfx",
        defaultName: `${safeFileStem(target.name || target.id)}.sfx`,
        defaultDir: "packs",
      });
    } catch (e) { dialogs.showError(e, "无法打开保存窗口"); return; }
    if (!output) return;
    const { confirmed } = await dialogs.showConfirm({
      title: "导出单个环境？",
      message: `「${displayName(target)}」的配置与浏览资料可能包含登录信息。此包不包含共享订阅、扩展库及下载文件，请妥善保管。`,
      confirmLabel: "继续导出",
    });
    if (!confirmed || !(await ensureStopped(target, "导出身份"))) return;
    await withBusy(`export-${target.id}`, async () => {
      const result = await exportPack(target.id, target.name, output);
      await loadData();
      await dialogs.showMessage({
        tone: "success",
        title: "身份导出完成",
        message: `已导出环境「${target.name || target.id}」。`,
        filePath: result.file,
      });
    }, "导出身份失败");
  }

  async function exportCookiesTarget(target: Identity) {
    let output: string | null;
    try {
      output = await pickDialog({
        kind: "save_file",
        title: "导出 Cookie",
        filter: "Cookie JSON (*.json)|*.json",
        defaultName: `${safeFileStem(target.name || target.id)}-cookies.json`,
        defaultDir: "downloads",
      });
    } catch (e) { dialogs.showError(e, "无法打开保存窗口"); return; }
    if (!output) return;
    await withBusy(`cookies-${target.id}`, async () => {
      const result = await exportCookies(target.id, output!);
      await dialogs.showMessage({
        tone: "success",
        title: "Cookie 导出完成",
        message: `已导出 ${result.count} 条 Cookie。文件可能包含网站登录凭据，请妥善保管。`,
        filePath: result.archive,
      });
    }, "导出 Cookie 失败");
  }

  async function importCookiesTarget(target: Identity) {
    let chosen: string | null;
    try {
      chosen = await pickDialog({
        kind: "open_file",
        title: "导入 Cookie",
        filter: "Cookie JSON (*.json)|*.json",
        defaultDir: "downloads",
      });
    } catch (e) { dialogs.showError(e, "无法打开文件选择窗口"); return; }
    if (!chosen || !(await ensureStopped(target, "导入 Cookie"))) return;
    await withBusy(`cookies-import-${target.id}`, async () => {
      const result = await importCookies(target.id, chosen!);
      const extra = result.skipped > 0 ? `（跳过 ${result.skipped} 条无效项）` : "";
      dialogs.showToast(`已导入 ${result.imported} 条 Cookie${extra}`, "success");
    }, "导入 Cookie 失败");
  }

  async function importIdentityFile() {
    if (!environmentRef.current?.ready) {
      dialogs.showToast("请先点击「一键配置运行环境」完成初始化", "warning");
      return;
    }
    let chosen: string | null;
    try {
      chosen = await pickDialog({
        kind: "open_file",
        title: "导入身份包",
        filter: "Cacer 身份包 (*.sfx)|*.sfx|所有文件 (*.*)|*.*",
        defaultDir: "packs",
      });
    } catch (e) { dialogs.showError(e, "无法打开文件选择窗口"); return; }
    if (!chosen) return;
    await importArchive(chosen, "import-file");
  }

  const importArchive = (file: string, key = `import-${file}`) => withBusy(key, async () => {
    const plan = await previewPack(file);
    const answer = await dialogs.showConfirm({
      title: "身份包预览",
      tone: "info",
      message: [
        `「${plan.name || "未命名环境"}」 · ID ${plan.id}\n共 ${plan.files} 个文件，预计占用 ${formatSize(plan.required)}。`,
        plan.conflict ? "本机已有同 ID 的环境或留存资料。将分配新 ID，原资料保持不变。" : "导入后将新增一个独立环境。",
        "身份包可能带有已登录的浏览资料。请确认文件来源可信，导入后再核对共享订阅和扩展。",
      ].join("\n\n"),
      confirmLabel: plan.conflict ? "作为副本导入" : "确认导入",
    });
    if (!answer.confirmed) return false;
    const imported = await importPack(file, plan.token);
    await loadData();
    await dialogs.showMessage({
      tone: "success",
      title: "身份导入完成",
      message: `已导入环境「${displayName(imported)}」。`,
    });
  }, "导入身份失败");

  async function verifiedList() {
    if (!environmentRef.current?.ready) throw new Error("请先检查本机运行环境。");
    if (refreshRequest.current) await refreshRequest.current;
    try {
      const list = await listIdentities();
      acceptList(list);
      return list;
    } catch (e) {
      setVerified(false);
      setListError(cleanError(e));
      throw e;
    }
  }

  async function ensureAllStopped(actionLabel: string, requireReadable = false) {
    try {
      if (busyRef.current.size || runtimeBusyRef.current || backgroundRef.current) {
        throw new Error("仍有任务正在进行。请等任务完成后再继续。");
      }
      const check = async () => {
        const list = await verifiedList();
        if (list.some(isUnknown)) throw new Error("部分环境的运行状态未知，请重新核对。");
        const damaged = list.filter((it) => it.damaged);
        if (requireReadable && damaged.length) {
          throw new Error(`以下环境的配置异常，无法完整导出。请先核对原文件。\n${damaged.map((it) => it.id).join("、")}`);
        }
        return list.filter(isActive);
      };
      const active = await check();
      if (active.length && !(await stopTargets(active, actionLabel))) return false;
      if (active.length && (await check()).length) {
        throw new Error("确认后又有环境启动，本次操作已暂停。请核对后重试。");
      }
      return true;
    } catch (e) {
      dialogs.showError(e, "无法核对运行状态");
      return false;
    }
  }

  async function exportAll() {
    const stamp = new Date().toISOString().slice(0, 10);
    let output: string | null;
    try {
      output = await pickDialog({
        kind: "save_file",
        title: "导出全部数据",
        filter: "Cacer 数据包 (*.zip)|*.zip",
        defaultName: `cacer-data-${stamp}.zip`,
        defaultDir: "downloads",
      });
    } catch (e) { dialogs.showError(e, "无法打开保存窗口"); return; }
    if (!output) return;
    const { confirmed } = await dialogs.showConfirm({
      title: "确认备份范围",
      message: `包含 ${identities.length} 个在用环境的配置和浏览资料、订阅、扩展库、设置及启动记录。包内可能有登录资料和订阅地址，请妥善保管。\n\n不包含回收站、快照、旧版留存、下载记录和下载文件。`,
      confirmLabel: "继续备份",
    });
    if (!confirmed || !(await ensureAllStopped("导出全部数据", true))) return;
    await withBusy("export-all", async () => {
      const result = await exportAllData(output!);
      await loadData();
      await dialogs.showMessage({
        tone: "success",
        title: "全部数据导出完成",
        message: `已备份 ${result.profiles} 个环境，共 ${result.files} 个文件。`,
        filePath: result.archive,
      });
    }, "导出全部数据失败");
  }

  async function importAll() {
    if (busyRef.current.size || installing) return;
    let chosen: string | null;
    try {
      chosen = await pickDialog({
        kind: "open_file",
        title: "导入全部数据",
        filter: "Cacer 数据包 (*.zip)|*.zip|所有文件 (*.*)|*.*",
        defaultDir: "downloads",
      });
    } catch (e) { dialogs.showError(e, "无法打开文件选择窗口"); return; }
    if (!chosen) return;
    let plan!: RestorePlan;
    const verified = await withBusy("preview-restore", async () => {
      plan = await previewRestore(chosen);
    }, "检查备份失败", false);
    if (!verified) return;
    const affected = plan.conflicts.map((id) => {
      const local = identities.find((item) => item.id === id);
      return local ? displayName(local) : id;
    });
    const { confirmed } = await dialogs.showConfirm({
      title: "恢复预览",
      message: [
        `包内有 ${plan.profiles.length} 个环境。按环境 ID 和相对路径合并，同名但 ID 不同的环境会分别保留。`,
        `新增 ${plan.add} 个文件，替换 ${plan.replace} 个，跳过 ${plan.skipped} 个。暂存与回滚预计需要 ${formatSize(plan.required)}。`,
        affected.length ? `受影响的环境（${affected.length}）\n${affected.join("、")}` : "没有需要替换的现有环境。",
        "相同路径的订阅、设置和历史记录也会被替换。仅本机存在的文件会保留。",
      ].join("\n\n"),
      confirmLabel: "继续恢复",
      danger: plan.replace > 0,
    });
    if (!confirmed || !(await ensureAllStopped("恢复数据"))) return;
    await withBusy("import-all", async () => {
      const result = await importAllData(chosen, plan.token);
      invalidateSources();
      await Promise.all([loadData(), loadProxy(), loadExtensions()]);
      await dialogs.showMessage({
        tone: "success",
        title: "数据导入完成",
        message: `已恢复 ${result.files} 个文件到数据目录。`,
        filePath: result.data,
      });
    }, "导入全部数据失败");
  }

  async function cloneTarget(target: Identity) {
    const result = await dialogs.showPrompt({
      title: "复制配置为新环境",
      description: `沿用「${displayName(target)}」的系统、地区、网络和扩展偏好，生成独立环境。浏览资料和登录信息不会复制。`,
      fields: [{ key: "name", label: "新环境名称", defaultValue: `${target.name}-副本`, required: true }],
      confirmLabel: "复制",
    });
    if (!result?.name || !(await ensureStopped(target, "复制环境"))) return;
    await withBusy(`clone-${target.id}`, async () => {
      const created = await cloneIdentity(target.id, result.name);
      showEnvironments({ search: created.id });
      if (editTarget?.id === target.id) setEditTarget(null);
      if (pausedEdit?.id === target.id) setPausedEdit(null);
      dialogs.showToast(`已复制为「${result.name}」`);
    }, "复制环境失败");
  }

  async function saveEdit() {
    if (!editTarget || !editValid) return;
    const target = editTarget;
    const live = editLive;
    const nextOs = editForm.os || target.os;
    const nextCountry = editForm.country || target.country;
    const fingerprintChanged = nextOs !== target.os || nextCountry !== target.country;
    if (!live && fingerprintChanged) {
      const { confirmed } = await dialogs.showConfirm({
        title: "确认重建环境？",
        message: `「${displayName(target)}」将从 ${OS_LABELS[target.os] ?? target.os} · ${target.country} 变为 ${OS_LABELS[nextOs] ?? nextOs} · ${nextCountry}。\n\n重建会启用全新的资料目录。原配置和全部浏览资料（包括登录状态）会移入本机快照，可在「回收站与快照」恢复为新环境。每个环境保留最近 3 份快照。`,
        confirmLabel: "重建并保存",
        danger: true,
      });
      if (!confirmed) return;
    }
    await withBusy(`edit-${target.id}`, async () => {
      const req: EditRequest = live
        ? { name: editForm.name, note: editForm.note, ui_locale: editForm.ui_locale, memory_cache: editForm.memory_cache, disabled_extensions: editForm.disabled_extensions ?? [] }
        : {
          ...editForm,
          os: nextOs,
          country: nextCountry,
          network: editNetChoice === "direct" ? "direct" : "proxy",
          proxy_server: editNetChoice === "custom" ? editForm.proxy_server : "",
          proxy_source: editNetChoice === "sub" ? editForm.proxy_source : "",
          proxy_node: editNetChoice === "sub" ? editForm.proxy_node : "",
          clear_proxy: editNetChoice === "direct",
        };
      if (!live && fingerprintChanged) {
        await rebuildIdentity(target.id, req);
        setRecoveryNotice({ kind: "snapshot", text: `已重建「${editForm.name?.trim() || target.name}」，原资料已保存为快照` });
      } else {
        await editIdentity(target.id, req);
        dialogs.showToast(live ? "已保存，浏览器设置将在下次启动时生效" : "已保存修改");
      }
      setEditTarget(null);
    }, "保存失败");
  }

  async function remove(it: Identity) {
    const { confirmed } = await dialogs.showConfirm({
      title: "移至回收站？",
      message: `将保留「${displayName(it)}」的完整配置和浏览资料。常规备份会跳过它，之后可从回收站恢复。`,
      confirmLabel: "移至回收站",
      danger: true,
    });
    if (!confirmed || !(await ensureStopped(it, "移除环境"))) return;
    const visibleRows = Array.from(document.querySelectorAll<HTMLElement>(".env-table tbody tr"));
    const index = visibleRows.findIndex((row) => row.dataset.identity === it.id);
    const removed = await withBusy(`del-${it.id}`, async () => {
      const result = await deleteIdentity(it.id, false);
      setRecoveryNotice({ kind: "trash", text: `「${displayName(it)}」已移至回收站`, key: result.key });
    }, "移除失败");
    if (removed) requestAnimationFrame(() => {
      const rows = document.querySelectorAll<HTMLButtonElement>(".env-table .profile-name-btn");
      (rows[Math.max(0, Math.min(index, rows.length - 1))] ?? document.querySelector<HTMLButtonElement>(".create-env"))?.focus();
    });
  }

  async function undoRemoval(key: string) {
    await withBusy("recovery", async () => {
      const restored = await restoreEntry({ kind: "trash", key }, false);
      setRecoveryNotice((notice) => notice?.key === key ? null : notice);
      dialogs.showToast(`已恢复「${displayName(restored)}」`);
    }, "撤销移除失败");
  }

  async function handlePerformanceMode(mode: PerformanceMode) {
    try {
      const res = await runtimePrefs(mode);
      setPerformanceMode(res.performance_mode);
      dialogs.showToast(
        mode === "low_memory" ? "已切换为省内存多开模式（下次启动环境生效）"
          : mode === "performance" ? "已切换为高性能模式（下次启动环境生效）"
            : "已切换为均衡模式（下次启动环境生效）",
      );
    } catch (e) { dialogs.showError(e, "切换性能模式失败"); }
  }

  async function handleCloseToTray(enabled: boolean) {
    try {
      const res = await saveManagerPrefs(enabled);
      setCloseToTray(Boolean(res.close_to_tray));
    } catch (e) { dialogs.showError(e, "保存托盘设置失败"); }
  }

  async function hibernateTargets(targets: Identity[]) {
    if (!targets.length) return;
    const { confirmed } = await dialogs.showConfirm({
      title: `休眠 ${targets.length} 个环境？`,
      message: "将保存每个环境当前打开的网页标签并正常关闭浏览器，释放全部运行内存。下次点击「唤醒」自动恢复标签页。",
      confirmLabel: "立即休眠",
    });
    if (!confirmed) return;
    await withBusy("stop-all", async () => {
      let ok = 0;
      const failed: string[] = [];
      for (const it of targets) {
        try {
          await hibernateIdentity(it.id);
          ok++;
        } catch (e) {
          failed.push(`${displayName(it)}（${cleanError(e)}）`);
        }
      }
      if (failed.length) {
        dialogs.showToast(`已休眠 ${ok} 个，失败 ${failed.length} 个`, "warning");
      } else {
        dialogs.showToast(`已休眠 ${ok} 个环境，内存已释放`);
      }
    }, "休眠失败");
  }

  async function staggerLaunchTargets(targets: Identity[]) {
    if (!targets.length) return;
    if (!environmentRef.current?.ready) {
      dialogs.showToast("请先完成运行环境初始化", "warning");
      return;
    }
    const maxBatch = Math.min(targets.length, 20);
    const { confirmed } = await dialogs.showConfirm({
      title: `错峰启动 ${maxBatch} 个环境？`,
      message: "将每隔 600ms 依次启动，共享同一守护协调器与代理内核，避免瞬间 CPU / 磁盘 IO 尖峰。",
      confirmLabel: `开始启动（${maxBatch}）`,
    });
    if (!confirmed) return;
    const finish = jobs.start(`错峰启动 ${maxBatch} 个环境`);
    let started = 0;
    const failed: string[] = [];
    for (let i = 0; i < maxBatch; i++) {
      const it = targets[i];
      finish("working", `正在启动 ${i + 1}/${maxBatch}：${displayName(it)}`);
      try {
        const ok = await launchPrepared(it.id);
        if (ok) started++;
      } catch (e) {
        failed.push(`${displayName(it)}（${cleanError(e)}）`);
      }
      if (i + 1 < maxBatch) {
        await new Promise((resolve) => setTimeout(resolve, 600));
      }
    }
    await refresh(true);
    const summary = `已提交启动 ${started} 个${failed.length ? `，失败 ${failed.length} 个` : ""}`;
    finish(failed.length ? "failed" : "done", [summary, ...failed].join("\n"));
    dialogs.showToast(summary, failed.length ? "warning" : "success");
  }

  async function stopTargets(targets: Identity[], reason = "") {
    const active = targets.filter(isActive);
    if (!active.length || busyRef.current.size || active.some(isUnknown)) return false;
    const { confirmed } = await dialogs.showConfirm({
      title: reason ? `${reason}前需要停止 ${active.length} 个环境` : `停止所选 ${active.length} 个环境？`,
      message: `即将关闭以下窗口，请先保存工作。\n\n${active.map(displayName).join("、")}`,
      confirmLabel: reason ? "停止并继续" : "确认停止",
      danger: true,
    });
    if (!confirmed || busyRef.current.size) return false;
    const failed: string[] = [];
    const ok = await withBusy("stop-all", async () => {
      setStopProgress(new Set(active.map((it) => it.id)));
      try {
        // Work on the confirmed IDs only. A window opened after confirmation must survive.
        for (const row of active) {
          try { await stopIdentity(row.id); }
          catch { failed.push(row.id); }
          setStopProgress((old) => { const rest = new Set(old); rest.delete(row.id); return rest; });
        }
        const remaining = new Set((await verifiedList()).filter((it) => isActive(it) || isUnknown(it)).map((it) => it.id));
        const blocked = active.filter((it) => remaining.has(it.id) || failed.includes(it.id));
        setFailedStops(blocked.map((it) => it.id));
        if (blocked.length) {
          setProblems((old) => ({ ...old, ...Object.fromEntries(blocked.map((it) => [it.id, "停止失败"])) }));
          throw new Error(`已确认停止 ${active.length - blocked.length} 个。未确认退出 ${blocked.length} 个\n${blocked.map(displayName).join("、")}`);
        }
        dialogs.showToast(`已确认停止 ${active.length} 个环境`);
      } finally { setStopProgress(new Set()); }
    }, "批量停止失败");
    if (pendingUpdate) setUpdateError(ok ? "" : "停止未完成，更新已暂停。更新包已保留。");
    return ok;
  }

  function handleReorder(nextIds: string[]) {
    if (busyRef.current.size || installing) return;
    const byId = new Map(identities.map((it) => [it.id, it]));
    setIdentities(nextIds.map((id) => byId.get(id)).filter((it): it is Identity => !!it));
    void withBusy("reorder", () => reorderIdentities(nextIds), "排序保存失败");
  }

  const valid = !!environment?.ready && verified && form.name.trim().length > 0 && (netChoice === "direct" || (netChoice === "sub" ? !!form.proxy_source && proxySourceList.some((s) => s.name === form.proxy_source) && subNodes.some((n) => n.name === form.proxy_node) : !!form.proxy_server?.trim()));
  const editBusy = !!editTarget && ["cookies", "cookies-import", "export", "clone", "edit"].some((action) => busy.has(`${action}-${editTarget.id}`));
  const currentEdit = identities.find((it) => it.id === editTarget?.id);
  const editLive = !!currentEdit && isActive(currentEdit);
  const editValid = verified && !!currentEdit && !currentEdit.damaged && !isUnknown(currentEdit) && (editForm.name ?? "").trim().length > 0 && (editLive || editNetChoice === "direct" || (editNetChoice === "sub" ? !!editForm.proxy_source && proxySourceList.some((s) => s.name === editForm.proxy_source) && editSubNodes.some((n) => n.name === editForm.proxy_node) : !!(editForm.proxy_server ?? "").trim()));

  const runningList = verified ? identities.filter(isActive) : [];
  const confirmedRunning = runningList.filter((it) => it.status !== "starting");
  const unknown = !verified || identities.some(isUnknown);
  const retryStops = runningList.filter((it) => failedStops.includes(it.id));
  const taskCount = jobs.tasks.filter((row) => row.phase === "working").length + (pendingUpdate ? 1 : 0);
  const proxyEnvs = identities.filter((it) => it.network_mode === "proxy");
  function navItem(key: View, icon: ReactNode, count?: number, badge = false) {
    return <button type="button" disabled={installing} aria-current={view === key ? "page" : undefined} aria-label={VIEW_LABEL[key]} title={VIEW_LABEL[key]}
      className={`nav-item ${view === key ? "active" : ""}`}
      onClick={() => {
        if (key === "settings") openSettings(environment && !environment.ready ? "runtime" : "data");
        else if (key === "recovery") showRecovery("trash");
        else setView(key);
      }}>
      <Icon>{icon}</Icon><span>{VIEW_LABEL[key]}</span>
      {!!count && <span className="nav-count">{count}</span>}
      {badge && <i className="nav-badge-dot" />}
    </button>;
  }

  return (
    <main className="app-shell">
      <aside className="sidebar">
        <div className="brand"><img className="brand-mark" src={APP_ICON} alt="" /><div><strong>Cacer</strong><span>隐私浏览工作台</span></div></div>
        <nav className="nav" aria-label="主导航">
          <div className="nav-group-title">工作台</div>
          {navItem("environments", <LayersIcon />, identities.length)}
          {navItem("overview", <HomeIcon />)}
          {navItem("recovery", <Trash2 size={17} />)}
          <div className="nav-group-title second">资源</div>
          {navItem("proxy", <NetworkIcon />)}
          {navItem("extensions", <PuzzleIcon />, extItems.length)}
          {navItem("fonts", <FontIcon />)}
          <div className="nav-group-title second">系统</div>
          {navItem("tasks", <ListChecks size={18} />, taskCount)}
          {navItem("downloads", <DownloadIcon />, downloadLog.items.length)}
          {navItem("history", <ClockIcon />)}
          {navItem("settings", <SettingsIcon />, undefined, !!((environment && !environment.ready) || update?.available))}
        </nav>
        <div className={`sidebar-bottom ${environment && !environment.ready ? "service-warning" : ""}`}>
          <button
            type="button"
            className="sidebar-service-btn"
            disabled={checkingEnvironment || installing}
            onClick={() => environment?.ready ? void checkEnvironment(true) : openSettings("runtime")}
            title={[
              `Cacer v${appVersion}`,
              ...(environment?.checks.map((item) => `${item.label}：${item.ok ? "正常" : "待处理"}`) ?? ["检查本机运行环境"]),
            ].join("\n")}
          >
            <i className="health-dot" />
            <div className="sidebar-service-text">
              <strong aria-live="polite">{checkingEnvironment ? "正在检测…" : environment?.ready ? "本地服务正常" : "需要检查环境"}</strong>
              {!checkingEnvironment && !environment?.ready && <span>点击前往配置</span>}
              {environment?.ready && update?.available && <span className="sidebar-update-hint">新版本 v{update.latest}</span>}
            </div>
          </button>
          {update?.available && (
            <button
              type="button"
              className="icon-button sidebar-update-btn update-button available"
              disabled={installing}
              aria-label={`发现新版本 v${update.latest}，点击更新`}
              title={`发现新版本 v${update.latest}（当前 v${appVersion}），点击更新`}
              onClick={() => pendingUpdate || updateState ? setView("tasks") : setShowUpdate(true)}
            >
              <span className="update-glyph"><UpdateIcon size={16} /></span>
              <i className="update-dot" />
            </button>
          )}
        </div>
      </aside>

      <section className="workspace">
        <header className="topbar">
          <div className="breadcrumb"><span>工作台</span><b>/</b><strong>{VIEW_LABEL[view]}</strong></div>
          <div className="top-actions">
            <button
              type="button"
              className="icon-button"
              aria-label={theme === "dark" ? "切换浅色主题" : "切换深色主题"}
              title={theme === "dark" ? "切换浅色主题" : "切换深色主题"}
              onClick={() => setTheme((prev) => (prev === "dark" ? "light" : "dark"))}
            >
              {theme === "dark" ? <SunIcon size={16} /> : <MoonIcon size={16} />}
            </button>
          </div>
        </header>

        <div className="content">
          {hasDraft && !showCreate && !installing && (
            <div className="work-notice">
              <span>新建草稿 · {form.name.trim() || "未命名"}（仅本次使用保留）</span>
              <button className="secondary" onClick={openCreate}>继续填写</button>
              <button className="secondary" onClick={resetDraft}>放弃</button>
            </div>
          )}
          {pausedEdit && !installing && (
            <div className="work-notice">
              <span>编辑草稿 · {pausedEdit.name}</span>
              <button className="secondary" disabled={!environment?.ready} onClick={() => openEdit(pausedEdit)}>继续编辑</button>
              <button className="secondary" onClick={async () => {
                if (editDirty && !(await dialogs.showConfirm({
                  title: "放弃编辑草稿？", message: "修改尚未保存，确定放弃吗？",
                  confirmLabel: "放弃修改", cancelLabel: "保留", danger: true,
                })).confirmed) return;
                setPausedEdit(null);
                setEditForm({});
              }}>放弃</button>
            </div>
          )}
          {recoveryNotice && view === "environments" && (
            <div className="work-notice success" role="status">
              <span>{recoveryNotice.text}</span>
              {recoveryNotice.kind === "trash" && recoveryNotice.key &&
                <button className="secondary" disabled={!!busy.size || !verified}
                  onClick={() => void undoRemoval(recoveryNotice.key!)}>撤销移除</button>}
              <button className="secondary" onClick={() => showRecovery(recoveryNotice.kind)}>{recoveryNotice.kind === "trash" ? "前往恢复" : "查看快照"}</button>
              <button className="icon-button" aria-label="关闭提示" onClick={() => setRecoveryNotice(null)}>×</button>
            </div>
          )}
          {listError && ["environments", "overview", "tasks"].includes(view) && (
            <div className="work-notice warn" role="alert">
              <span>无法核对运行状态{lastCheck && `，上次核对于 ${lastCheck}`}。{listError}</span>
              <button className="secondary" onClick={() => void checkEnvironment(true)} disabled={checkingEnvironment}>重新读取</button>
            </div>
          )}
          {view !== "tasks" && (retryStops.length > 0 || !!pendingUpdate) && (
            <div className="work-notice">
              <span>{retryStops.length > 0 ? `${retryStops.length} 个环境尚未停止` : `更新包 v${pendingUpdate?.latest} 已就绪，等待确认安装`}</span>
              <button className="secondary" onClick={() => setView("tasks")}>查看任务</button>
            </div>
          )}
          {view === "recovery" && (environment?.ready
            ? <RecoveryView dialogs={dialogs} initialKind={recoveryKind} onView={(id) => showEnvironments({ search: id })}
                pending={busy.has("recovery")} onApply={(op, title) => withBusy("recovery", op, title)} />
            : <p className="work-info">完成本机配置后即可查看回收站与快照。</p>)}
          {view === "tasks" && (
            <TasksView tasks={jobs.tasks} runtime={downloadState} downloading={updateState}
              pending={pendingUpdate} blocking={runningList} verified={!unknown} installing={installing}
              busy={installBlocked}
              error={updateError} onStop={() => void stopTargets(runningList)} onInstall={confirmInstall}
              onCancel={() => cancelUpdate().catch((e) => dialogs.showError(e))}
              onLater={() => setView("environments")} onRefresh={() => void checkEnvironment(true)}
              onRetry={() => void startUpdate()}>
              {!pendingUpdate && retryStops.length > 0 && (
                <div className="work-notice warn">
                  <span>尚未停止 · {retryStops.map(displayName).join("、")}</span>
                  <button className="secondary" disabled={busy.size > 0} onClick={() => stopTargets(retryStops)}>仅重试失败项</button>
                </div>
              )}
              {!!Object.keys(clashFailures).length && (
                <div className="work-notice warn">
                  <span>有 {Object.keys(clashFailures).length} 份配置导入失败</span>
                  <button className="secondary" disabled={!!subBusy} onClick={() => setShowClash(true)}>查看并重试失败项</button>
                </div>
              )}
              {!pendingUpdate && !updateState && update?.available && (
                <div className="work-notice"><span>发现新版本 v{update.latest}</span>
                  <button className="secondary" onClick={() => setShowUpdate(true)}>查看更新</button>
                </div>
              )}
            </TasksView>
          )}
          {environment && !environment.ready && view !== "settings" && (
            <section className="panel panel-pad" style={{ marginBottom: 16 }}>
              <div className="section-title-row block-title-row">
                <h3 className="block-title">首次使用 · 一键配置运行环境</h3>
                <button className="secondary compact-btn" onClick={() => void checkEnvironment(true)} disabled={runtimeBusy || checkingEnvironment}>重新检查</button>
              </div>
              <p className="dialog-text" style={{ margin: "6px 0 14px" }}>
                {environment.python_detected
                  ? "已检测到本机 Python，点击下方按钮即可自动配置独立依赖与基础字体，完成后即可创建并启动浏览器。"
                  : "当前电脑未检测到 Python，点击下方按钮将自动下载独立运行时与基础字体，无需手动安装 Python。"}
              </p>
              <div className="settings-actions" style={{ marginBottom: 14 }}>
                <button className="primary large" disabled={runtimeBusy} onClick={() => void prepareAllRuntime()}>
                  一键配置运行环境
                </button>
                <button className="secondary" disabled={runtimeBusy} onClick={() => openSettings("runtime")}>
                  高级设置 / 选择本地 Python
                </button>
              </div>
              <EnvChecks checks={environment.checks} pythonDetected={environment.python_detected} onAction={handleEnvAction} busy={runtimeBusy} />
            </section>
          )}

          {view === "environments" && (
            <EnvironmentsView
              identities={identities}
              loading={!identitiesLoaded || checkingEnvironment}
              busy={busy}
              onCreate={openCreate}
              onImport={importIdentityFile}
              onLaunch={(id) => withBusy(`launch-${id}`, () => launchPrepared(id), "启动失败")}
              onStop={(id) => withBusy(`stop-${id}`, () => stopIdentity(id), "停止失败")}
              onHibernate={(id) => withBusy(`stop-${id}`, () => hibernateIdentity(id), "休眠失败")}
              onHibernateSelected={hibernateTargets}
              onStaggerLaunch={staggerLaunchTargets}
              query={query}
              onQuery={setQuery}
              verified={verified && !installing}
              failed={!!listError}
              ready={!!environment?.ready}
              problems={problems}
              stopping={stopProgress}
              onStopSelected={stopTargets}
              onEdit={openEdit}
              onClone={cloneTarget}
              onExport={exportTarget}
              onExportCookies={exportCookiesTarget}
              onImportCookies={importCookiesTarget}
              onOpenDir={(it) => openProfileDir(it.id).catch((e) => dialogs.showError(e))}
              onDelete={remove}
              onReorder={handleReorder}
              onShowNoteTip={showNoteTip}
              onHideNoteTip={hideNoteTip}
            />
          )}

          {view === "settings" && (
            <SettingsView
              tab={settingsTab}
              onTab={setSettingsTab}
              appVersion={appVersion}
              update={update}
              checkingUpdate={checkingUpdate}
              onCheckUpdate={manualCheckUpdate}
              onOpenUpdate={() => pendingUpdate || updateState ? setView("tasks") : setShowUpdate(true)}
              dataInfo={dataInfo}
              busy={busy}
              onOpenDataDir={openDataFolder}
              onRefreshData={loadData}
              onExportAll={exportAll}
              onImportAll={importAll}
              onImportIdentityFile={importIdentityFile}
              onImportArchive={importArchive}
              onRevealPack={(p) => revealPath(p).catch((e) => dialogs.showError(e))}
              environment={environment}
              runtimeBusy={runtimeBusy}
              updateBusy={!!updateState?.busy}
              pythonPath={pythonPath}
              onPythonPath={setPythonPath}
              manualOpen={manualOpen}
              onManualOpen={setManualOpen}
              guideText={guideText}
              copied={copied}
              onEnvAction={handleEnvAction}
              onPrepareAll={() => void prepareAllRuntime()}
              onSetupLocal={() => void setupLocalRuntime()}
              onBrowsePython={browsePython}
              onApplyPython={applyPython}
              onOpenFonts={() => setView("fonts")}
              onRecheckEnv={() => void checkEnvironment(true)}
              downloadProxy={savedDownloadProxy}
              onSaveDownloadProxy={saveDownloadProxySetting}
              onTestDownloadProxy={testProxyResult}
              onCopyGuide={copyGuide}
              onDownloadStandalone={() => void setupRuntime("python")}
              performanceMode={performanceMode}
              onPerformanceMode={(mode) => void handlePerformanceMode(mode)}
              closeToTray={closeToTray}
              onCloseToTray={(enabled) => void handleCloseToTray(enabled)}
              onHideToTray={() => void hideToTray().catch((e) => dialogs.showError(e, "收起到托盘失败"))}
              runningCount={runningList.length}
              onHibernateAll={() => void hibernateTargets(runningList)}
            />
          )}

          {view === "overview" && (
            <>
              <div className="page-heading">
                <h1>总览</h1>
                <button className="primary large" onClick={openCreate}><PlusIcon size={15} />新建环境</button>
              </div>
              <section className="stats">
                <button type="button" className="stat-card clickable" onClick={() => showEnvironments()}><span className="stat-icon purple"><LayersIcon size={18} /></span><div><span>全部环境</span><strong>{identities.length}</strong></div></button>
                <button type="button" className="stat-card clickable" onClick={() => showEnvironments({ filter: "running" })}><span className="stat-icon green"><ActivityIcon size={18} /></span><div><span>正在运行</span><strong>{verified ? confirmedRunning.length : "—"}</strong></div></button>
                <button type="button" className="stat-card clickable" onClick={() => showEnvironments({ proxy: true })}><span className="stat-icon blue"><NetworkIcon size={18} /></span><div><span>代理环境</span><strong>{proxyEnvs.length}</strong></div></button>
                <button type="button" className="stat-card clickable" onClick={() => openSettings("runtime")}><span className="stat-icon orange"><CheckShieldIcon size={18} /></span><div><span>运行状态</span><strong className={`status-text ${environment?.ready ? "" : "warn"}`}>{environment?.ready ? "正常" : "待配置"}</strong></div></button>
              </section>
              <section className="panel panel-pad">
                <div className="section-title-row block-title-row">
                  <h3 className="block-title">正在运行与启动中</h3>
                  {runningList.length > 0 && (
                    <div className="row-actions">
                      <PendingButton className="secondary compact-btn" onClick={() => hibernateTargets(runningList)} disabled={busy.size > 0 || unknown} busy={false} idle="全部休眠" pending="休眠中…" />
                      <PendingButton className="secondary danger-text compact-btn" onClick={() => stopTargets(runningList)} disabled={busy.size > 0 || unknown} busy={busy.has("stop-all")} idle="全部停止" pending="停止中…" />
                    </div>
                  )}
                </div>
                {runningList.length === 0
                  ? <div className="empty-mini compact-empty">{verified ? "暂无运行中的浏览器" : "尚未核对运行状态"}</div>
                  : <div className="sub-list">{runningList.map((it) => <div className="sub-row" key={it.id}><div className="sub-info"><strong>{it.name || it.id}</strong><span>{networkLabel(it)}</span></div><span className={`status ${it.status === "starting" ? "starting" : "online"}`}><i />{it.status === "starting" ? "启动中" : "运行中"}</span><button className="secondary" aria-label={`停止 ${displayName(it)}`} disabled={busy.has(`stop-${it.id}`) || busy.has("stop-all")} onClick={() => withBusy(`stop-${it.id}`, () => stopIdentity(it.id), "停止失败")}>停止</button></div>)}</div>}
              </section>
              <section className="panel panel-pad">
                <h3 className="block-title">快捷入口</h3>
                <div className="settings-actions">
                  <button className="secondary" onClick={openCreate}>新建环境</button>
                  <PendingButton className="secondary" onClick={importIdentityFile} disabled={busy.size > 0} busy={busy.has("import-file")} idle="导入身份" pending="导入中…" />
                  <button className="secondary" onClick={() => openSettings("data")}>备份与迁移</button>
                  <button className="secondary" onClick={() => setView("proxy")}>代理订阅</button>
                </div>
              </section>
            </>
          )}

          {view === "fonts" && (
            <>
              <div className="page-heading">
                <div className="heading-with-tip"><h1>字体库</h1><InfoTip text="启动前会列出缺少的字体和下载量，经你确认后下载。已安装字体由各环境共享。" /></div>
                <div className="heading-actions">
                  <button className="secondary" onClick={() => void importOfflineFontZip()} disabled={runtimeBusy}>导入离线包</button>
                  <button className="secondary" onClick={loadFontPlan} disabled={runtimeBusy || fontLoading}>刷新</button>
                </div>
              </div>
              <section className="panel font-panel">
                <div className="grid">
                  <label><span>检查范围</span><select value={fontIdentity} disabled={runtimeBusy} onChange={(e) => { setFontPlan(null); setFontIdentity(e.target.value); setFontCountry(""); }}><option value="__all__">全部环境汇总</option><option value="">仅公共基础字体</option>{identities.map((it) => <option key={it.id} value={it.id}>{it.name || it.id} · {it.country}</option>)}</select></label>
                  <label><span>按地区预下载</span><select value={fontCountry} disabled={runtimeBusy} onChange={(e) => { setFontPlan(null); setFontCountry(e.target.value); setFontIdentity(""); }}>{COUNTRY_OPTIONS.map(([value, label]) => <option key={value} value={value}>{value ? label : "仅公共字体"}</option>)}</select></label>
                </div>
                {fontLoading && <div className="form-progress">正在检查字体状态…</div>}
                {fontPlan?.development && <div className="empty-mini compact-empty">当前开发环境直接使用本地引擎字体。</div>}
                {fontPlan && !fontPlan.development && <>
                  <div className="font-summary"><strong>已安装 {fontPlan.packs.filter((pack) => pack.cached).length} / {fontPlan.packs.length}</strong><span>{fontPlan.ready ? "当前所需字体已全部就绪" : `还需下载 ${formatSize(fontPlan.missing_size)}`}</span></div>
                  <div className="settings-actions">
                    <button className="primary" disabled={runtimeBusy || fontLoading || fontPlan.ready} onClick={() => setupRuntime("fonts", fontPlan.packs.filter((pack) => pack.required).map((pack) => pack.id))}>下载所需字体</button>
                    <button className="secondary" disabled={runtimeBusy || fontLoading || !selectedFonts.length} onClick={() => setupRuntime("fonts", selectedFonts)}>下载勾选项</button>
                    <button className="secondary" disabled={runtimeBusy || fontLoading || fontPlan.packs.every((pack) => pack.cached)} onClick={() => setupRuntime("fonts", fontPlan.packs.map((pack) => pack.id))}>全部下载（{formatSize(fontPlan.packs.filter((pack) => !pack.cached).reduce((sum, pack) => sum + pack.size, 0))}）</button>
                  </div>
                  <div className="sub-list">{fontPlan.packs.map((pack) => <label className="sub-row font-row" key={pack.id}>
                    <input type="checkbox" checked={selectedFonts.includes(pack.id)} disabled={pack.cached || runtimeBusy || fontLoading} onChange={(e) => setSelectedFonts(e.target.checked ? [...selectedFonts, pack.id] : selectedFonts.filter((id) => id !== pack.id))} />
                    <div className="sub-info"><strong>{pack.name}</strong><span>{formatSize(pack.size)}</span></div>
                    <span className={pack.cached ? "font-cached" : "font-missing"}>{pack.cached ? "已安装" : pack.required ? "待下载" : "可选"}</span>
                  </label>)}</div>
                </>}
              </section>
            </>
          )}

          {view === "proxy" && (
            <>
              <div className="page-heading">
                <h1>代理管理</h1>
                <div className="heading-actions">
                  <button className="secondary" onClick={() => importBy("text")} disabled={!!subBusy}>粘贴节点</button>
                  <button className="secondary" onClick={() => importBy("file")} disabled={!!subBusy}>导入文件</button>
                  <button className="secondary" onClick={scanClash} disabled={!!subBusy}>扫描本机代理</button>
                  <button className="primary" onClick={() => importBy("url")} disabled={!!subBusy}>＋ 订阅链接</button>
                </div>
              </div>
              {proxyCore?.found ? (
                <div className="proxy-core-bar" title={proxyCore.path ?? undefined}>
                  <span className="proxy-dot ok" />
                  <span>代理内核（mihomo）已就绪</span>
                  <button className="inline-link-btn" onClick={pickCore} disabled={!!subBusy}>更换内核</button>
                </div>
              ) : (
                <section className="panel panel-pad">
                  <SectionTitle tip="使用订阅节点需要 mihomo 内核。Clash Verge 自带内核会自动识别，也可手动指定 mihomo.exe。">
                    代理内核（mihomo）
                  </SectionTitle>
                  <div className="proxy-core">
                    <span className="proxy-dot warn" />
                    <span>{proxyCore === null ? "正在检测内核…" : "未检测到 mihomo 内核（手动 HTTP/SOCKS 代理不受影响）"}</span>
                  </div>
                  <div className="settings-actions">
                    <button className="secondary" onClick={() => void loadProxy()} disabled={!!subBusy}>重新检测</button>
                    <button className="primary" onClick={pickCore} disabled={!!subBusy}>选择 mihomo.exe</button>
                  </div>
                </section>
              )}
              {subBusy && <div className="form-progress" style={{ marginBottom: 14 }}>{subBusy}</div>}
              <section className="panel panel-pad">
                <h3 className="block-title">代理订阅</h3>
                {proxySourceList.length === 0
                  ? <div className="empty-mini compact-empty">暂无订阅，可点击右上角「扫描本机代理」（支持 Clash / v2rayN）、粘贴节点或导入订阅链接</div>
                  : <div className="sub-list">{proxySourceList.map((s) => {
                    const isOpen = expandedSub === s.name;
                    const cachedNodes = subNodeCache[s.name];
                    return (
                      <div className="sub-item-wrap" key={s.name}>
                        <div className="sub-row">
                          <div className="sub-info"><strong>{s.label}</strong><span>{s.nodes} 个节点 · {s.updated_at}</span></div>
                          <div className="row-actions">
                            <button className="secondary" onClick={() => void toggleSubNodes(s.name)} disabled={!!subBusy}>{isOpen ? "收起" : "查看节点"}</button>
                            {s.url && <button className="secondary" onClick={() => void refreshSource(s)} disabled={!!subBusy}>更新</button>}
                            <button className="secondary" onClick={() => renameSource(s)} disabled={!!subBusy}>备注</button>
                            <button className="more-action danger-text" onClick={() => removeSource(s)} disabled={!!subBusy}>删除</button>
                          </div>
                        </div>
                        {isOpen && (
                          <div className="sub-nodes-preview">
                            {!cachedNodes
                              ? <span className="sub-nodes-loading">正在加载节点…</span>
                              : cachedNodes.length === 0
                                ? <span className="sub-nodes-loading">暂无节点</span>
                                : cachedNodes.map((n) => (
                                  <span className="sub-node-chip" key={n.name} title={`${n.name} (${n.type})`}>
                                    {n.name}{n.type ? <small>{n.type}</small> : null}
                                  </span>
                                ))}
                          </div>
                        )}
                      </div>
                    );
                  })}</div>}
              </section>
              <section className="panel panel-pad">
                <h3 className="block-title">已分配代理的环境</h3>
                {proxyEnvs.length === 0
                  ? <div className="empty-mini compact-empty">暂无使用代理的环境</div>
                  : <div className="sub-list">{proxyEnvs.map((it) => {
                    const unk = !verified || isUnknown(it);
                    const stateClass = unk ? "unknown" : it.status === "starting" ? "starting" : it.running ? "online" : "offline";
                    const stateLabel = unk ? "待核对" : it.status === "starting" ? "启动中" : it.running ? "运行中" : "已停止";
                    return (
                      <div className="sub-row" key={it.id}>
                        <div className="sub-info"><strong>{displayName(it)}</strong><span>{networkLabel(it)}</span></div>
                        <span className={`status ${stateClass}`}><i />{stateLabel}</span>
                      </div>
                    );
                  })}</div>}
              </section>
            </>
          )}

          {view === "extensions" && (
            <>
              <div className="page-heading">
                <div className="heading-with-tip"><h1>扩展中心</h1><InfoTip text="支持 Firefox 官方商店搜索或本地 XPI/ZIP 导入，安装后可在单个环境编辑页按需开关。" /></div>
                <div className="heading-actions">
                  <PendingButton className="secondary" onClick={() => importExtension("file")} disabled={!!extBusy} busy={extBusy === "import"} idle="导入 XPI / ZIP" pending="导入中…" />
                  <button className="secondary" onClick={() => importExtension("dir")} disabled={!!extBusy}>导入目录</button>
                </div>
              </div>
              <section className="panel panel-pad">
                <div className="ext-search">
                  <input value={extQuery} onChange={(e) => setExtQuery(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing) searchExtensions(); }} placeholder="搜索 Firefox 扩展（如 ublock、沉浸式翻译…）" />
                  <PendingButton className="primary" onClick={searchExtensions} disabled={!!extBusy || !extQuery.trim()} busy={extBusy === "search"} idle="搜索" pending="搜索中…" />
                </div>
                {extSearched && (extResults.length === 0
                  ? <div className="empty-mini compact-empty">未找到匹配的扩展</div>
                  : <div className="ext-grid" style={{ marginTop: 12 }}>{extResults.map((item) => <div className="ext-card" key={item.slug}>
                    {item.icon ? <img className="ext-icon" src={item.icon} alt="" /> : <span className="ext-icon ext-fallback">{item.name.slice(0, 1)}</span>}
                    <div className="ext-body">
                      <strong className="ext-name">{item.name}</strong>
                      <span className="ext-summary">{item.summary || "暂无简介"}</span>
                      <span className="ext-meta">v{item.version}{item.rating ? ` · ${item.rating} 分` : ""}{item.users ? ` · ${formatUsers(item.users)}` : ""}</span>
                    </div>
                    <div className="ext-foot">{item.installed ? <span className="ext-badge">已安装</span> : <PendingButton className="primary" disabled={!!extBusy} onClick={() => installExtension(item.slug)} busy={extBusy === `install-${item.slug}`} idle="安装" pending="安装中…" />}</div>
                  </div>)}</div>)}
              </section>
              <section className="panel panel-pad">
                <h3 className="block-title">已安装扩展</h3>
                {extItems.length === 0
                  ? <div className="empty-mini compact-empty">暂无已安装扩展</div>
                  : <div className="ext-grid">{extItems.map((item) => <div className="ext-card" key={item.slug}>
                    {item.icon ? <img className="ext-icon" src={item.icon} alt="" /> : <span className="ext-icon ext-fallback">{item.name.slice(0, 1)}</span>}
                    <div className="ext-body">
                      <strong className="ext-name">{item.name}</strong>
                      <span className="ext-summary">{item.summary || "暂无简介"}</span>
                      <span className="ext-meta">v{item.version} · {EXT_SOURCE_LABEL[item.source] ?? item.source}</span>
                      {item.present === false && <span className="danger-text">文件缺失，请重新安装或在环境中停用</span>}
                    </div>
                    <div className="ext-foot">{item.removable ? <PendingButton className="more-action danger-text" disabled={!!extBusy} onClick={() => removeExtension(item)} busy={extBusy === `remove-${item.slug}`} idle="卸载" pending="卸载中…" /> : <span className="ext-badge">内置</span>}</div>
                  </div>)}</div>}
              </section>
            </>
          )}

          {view === "downloads" && <DownloadsView {...downloadLog} />}

          {view === "history" && <HistoryView ready={!!environment?.ready} identities={identities} />}
        </div>
      </section>

      {runtimeBusy && downloadState && (
        <DownloadProgress state={downloadState} onCancel={() => cancelRuntime().catch((e) => dialogs.showError(e))} />
      )}

      {showCreate && (
        <Modal title="新建浏览器环境" backdropClose={false} closeDisabled={busy.has("create")} onClose={keepDraft}>
          <div className="preset-bar">
            <span className="preset-label">快速预设</span>
            {CREATE_PRESETS.map((preset) => (
              <button
                key={preset.label}
                type="button"
                className={`preset-chip ${form.os === preset.os && form.country === preset.country ? "active" : ""}`}
                onClick={() => setForm((prev) => ({
                  ...prev,
                  os: preset.os,
                  country: preset.country,
                  name: typedName.current ? prev.name : preset.label,
                }))}
              >
                {preset.label}
              </button>
            ))}
          </div>
          <IdentityFormFields
            data={formDataFromCreate(form)}
            netChoice={netChoice}
            sources={proxySourceList}
            nodes={subNodes}
            proxyCoreFound={proxyCore?.found}
            onChange={(patch) => {
              if (patch.name !== undefined) typedName.current = !!patch.name.trim();
              setForm((prev) => ({
              ...prev,
              ...(patch.name !== undefined && { name: patch.name }),
              ...(patch.note !== undefined && { note: patch.note }),
              ...(patch.os !== undefined && { os: patch.os || null }),
              ...(patch.country !== undefined && { country: patch.country || null }),
              ...(patch.ui_locale !== undefined && { ui_locale: patch.ui_locale }),
              ...(patch.memory_cache !== undefined && { memory_cache: patch.memory_cache }),
              ...(patch.proxy_node !== undefined && { proxy_node: patch.proxy_node || null }),
              ...(patch.proxy_server !== undefined && { proxy_server: patch.proxy_server }),
              }));
            }}
            onNetChoice={setNetChoice}
            onSelectSource={(src) => chooseSubSource(src, false)}
            onImportSubscription={() => void importBy("url")}
            onScanLocalProxy={() => void scanClash()}
            onOpenProxySettings={() => { keepDraft(); setView("proxy"); }}
            onTestProxy={testProxyResult}
            systemProxyServer={sysProxyServer}
          />
          <div className="modal-footer">
            <button className="secondary" disabled={busy.has("create")} onClick={resetDraft}>放弃</button>
            <button className="secondary" disabled={busy.has("create")} onClick={keepDraft}>保留草稿</button>
            {!environment?.ready && <button className="secondary" onClick={() => { keepDraft(); openSettings("runtime"); }}>前往配置</button>}
            <PendingButton className="primary" disabled={!valid} busy={busy.has("create")} onClick={create} idle="生成环境" pending="生成中…" />
          </div>
        </Modal>
      )}

      {editTarget && (
        <Modal title="编辑环境" backdropClose={false} closeDisabled={editBusy} onClose={cancelEdit}>
          <section className="edit-section">
            <SectionTitle tip="设备指纹默认保持不变，以维持 Cookie 和登录状态一致性。在浏览器内保存的网站密码也随本环境一并打包，可在地址栏输入 about:logins 管理。">
              身份指纹
            </SectionTitle>
            <div className="fpinfo">
              <span><Flag country={editTarget.country} size={16} /> {editTarget.country || "自动地区"}</span>
              <span><OsIcon os={editTarget.os} size={14} /> {OS_LABELS[editTarget.os] ?? editTarget.os}</span>
              <span><ClockIcon size={13} /> {editTarget.timezone}</span>
              <span><FontIcon size={13} /> {editTarget.languages?.[0] ?? editTarget.locale}</span>
            </div>
          </section>
          <IdentityFormFields
            data={formDataFromEdit(editForm)}
            netChoice={editNetChoice}
            locked={editLive}
            isEdit
            sources={proxySourceList}
            nodes={editSubNodes}
            proxyCoreFound={proxyCore?.found}
            onChange={(patch) => setEditForm((prev) => ({
              ...prev,
              ...(patch.name !== undefined && { name: patch.name }),
              ...(patch.note !== undefined && { note: patch.note }),
              ...(patch.os !== undefined && { os: patch.os || null }),
              ...(patch.country !== undefined && { country: patch.country || null }),
              ...(patch.ui_locale !== undefined && { ui_locale: patch.ui_locale }),
              ...(patch.memory_cache !== undefined && { memory_cache: patch.memory_cache }),
              ...(patch.proxy_node !== undefined && { proxy_node: patch.proxy_node }),
              ...(patch.proxy_server !== undefined && { proxy_server: patch.proxy_server }),
            }))}
            onNetChoice={setEditNetChoice}
            onSelectSource={(src) => chooseSubSource(src, true)}
            onImportSubscription={() => void importBy("url")}
            onScanLocalProxy={() => void scanClash()}
            onOpenProxySettings={() => { setPausedEdit(editTarget); setEditTarget(null); setView("proxy"); }}
            onTestProxy={testProxyResult}
            systemProxyServer={sysProxyServer}
          />
          <section className="edit-section">
            <div className="sub-label-bar">
              <SectionTitle tip="开关仅在下一次启动时决定是否加载该扩展，不重建环境指纹，不影响 Cookie 与登录状态。关闭不常用扩展可为每个环境省约 40–80 MB 内存。">
                浏览器扩展
              </SectionTitle>
              {extItems.length >= 2 && (
                <div className="sub-inline-actions">
                  <button type="button" className="inline-link-btn" onClick={() => setEditForm((prev) => ({ ...prev, disabled_extensions: extItems.map((x) => x.slug) }))}>
                    轻量（全关）
                  </button>
                  <button type="button" className="inline-link-btn" onClick={() => setEditForm((prev) => ({ ...prev, disabled_extensions: [] }))}>
                    全部开启
                  </button>
                </div>
              )}
            </div>
            {extItems.length === 0
              ? <div className="empty-mini compact-empty">暂无已安装扩展（可在左侧「扩展中心」安装）</div>
              : <div className="ext-toggles">{extItems.map((item) => {
                  const on = !(editForm.disabled_extensions ?? []).includes(item.slug);
                  return <label className={`ext-toggle ${on ? "" : "off"}`} key={item.slug}>
                    <input type="checkbox" checked={on} onChange={(e) => toggleEditExtension(item.slug, e.target.checked)} />
                    <span><strong>{item.name}</strong><small>v{item.version}{item.engine ? " · 内置" : ""}{item.present === false ? " · 文件缺失" : ""}</small></span>
                  </label>;
                })}</div>}
          </section>
          <div className="modal-footer">
            {editLive && <span className="result-count">浏览器设置将在下次启动时生效</span>}
            <div className="edit-save-actions">
              <button className="secondary" disabled={editBusy} onClick={cancelEdit}>取消</button>
              <PendingButton className="primary" disabled={editBusy || !editValid} busy={busy.has(`edit-${editTarget.id}`)} onClick={saveEdit} idle="保存修改" pending="保存中…" />
            </div>
          </div>
        </Modal>
      )}

      {showUpdate && update && (
        <Modal title="发现新版本" onClose={() => { if (!updateState?.busy) setShowUpdate(false); }}>
          <section className="edit-section">
            <div className="update-versions"><span>当前版本 <strong>{update.current}</strong></span><span>最新版本 <strong>{update.latest}</strong></span><span>{update.kind === "patch" ? "增量热更新" : "完整安装包"} {formatSize(update.size)}</span></div>
            <p className="dialog-text">下载完成后可在任务中确认安装，当前窗口不会自动关闭。</p>
            {update.notes && <pre className="update-notes">{update.notes}</pre>}
            {updateState && <div className="form-progress" role="status">{updateState.message}{updateState.total > 0 && <> · {formatSize(updateState.downloaded)} / {formatSize(updateState.total)}<progress max={updateState.total} value={updateState.downloaded} /></>}</div>}
          </section>
          <div className="modal-footer">
            {updateState?.busy
              ? <button className="secondary" onClick={() => cancelUpdate().catch((e) => dialogs.showError(e))}>取消下载</button>
              : <><button className="secondary" onClick={() => setShowUpdate(false)}>稍后</button><button className="primary" onClick={() => startUpdate()}>下载更新包</button></>}
          </div>
        </Modal>
      )}

      {showProxy && (
        <Modal title="下载线路不可用" onClose={() => { if (!proxyTesting) setShowProxy(false); }} closeDisabled={proxyTesting}>
          <section className="edit-section">
            {proxyStep === "ask"
              ? <p className="dialog-text">已依次尝试内置镜像和系统代理仍无法连接。是否手动设置代理后重试？</p>
              : <>
                <label className="edit-field">
                  <span>HTTP / SOCKS5 代理地址</span>
                  <div className="path-picker-row">
                    <input
                      autoFocus
                      value={proxyValue}
                      disabled={proxyTesting}
                      onChange={(e) => { setProxyValue(e.target.value); setProxyCheck(null); }}
                      placeholder="http://127.0.0.1:7890 或 socks5://127.0.0.1:1080"
                    />
                    <PendingButton
                      type="button"
                      className="secondary"
                      busy={proxyTesting}
                      disabled={!proxyValue.trim()}
                      onClick={() => void checkProxyConnectivity()}
                      idle="测试代理"
                      pending="检测中…"
                    />
                  </div>
                </label>
                {proxyCheck && (
                  <div className={`proxy-check-result ${proxyCheck.ok ? "ok" : "bad"}`}>
                    <span>{proxyCheck.ok ? "✓" : "!"}</span>
                    <span>{proxyCheck.text}</span>
                  </div>
                )}
              </>}
          </section>
          <div className="modal-footer">
            <button className="secondary" disabled={proxyTesting} onClick={() => { proxyRetry.current = null; setShowProxy(false); }}>取消</button>
            {proxyFallbackKind && (
              <button className="secondary" disabled={proxyTesting} onClick={() => openManualGuide(proxyFallbackKind)}>
                {proxyFallbackKind === "fonts" ? "手动下载 / 导入离线包" : "查看手动安装方式"}
              </button>
            )}
            <button className="secondary" disabled={proxyTesting} onClick={() => void applyProxy(true)}>重置代理重试</button>
            {proxyStep === "ask"
              ? <button className="primary" onClick={() => setProxyStep("input")}>设置代理</button>
              : <PendingButton className="primary" busy={proxyTesting} disabled={!proxyValue.trim()} onClick={() => void applyProxy()} idle="检测并重试" pending="检测中…" />}
          </div>
        </Modal>
      )}

      {showClash && (
        <Modal title={Object.keys(clashFailures).length ? "未完成的配置" : `扫描到的本机代理配置（${localClashConfigs.length}）`} closeDisabled={!!subBusy} onClose={() => { if (!subBusy) setShowClash(false); }}>
          <p className="dialog-text">勾选要导入的文件。同名配置会先询问，已成功的项目不会重复导入。</p>
          <div className="sub-list clash-list">{localClashConfigs.map((c) => <div className="sub-row" key={c.path}>
            <input type="checkbox" className="clash-check" aria-label={`选择 ${c.name}`} checked={clashSelected.includes(c.path)}
              disabled={!!subBusy} onChange={(e) => setClashSelected(e.target.checked ? [...clashSelected, c.path] : clashSelected.filter((p) => p !== c.path))} />
            {c.client && <span className="client-badge">{c.client}</span>}
            <input className="clash-name" value={clashLabels[c.path] ?? ""} placeholder={c.name} onChange={(e) => setClashLabels({ ...clashLabels, [c.path]: e.target.value })} disabled={!!subBusy} />
            <span className="clash-meta" title={c.path}>{c.file} · {c.nodes} 个节点</span>
            {clashFailures[c.path] && <span className="clash-error" role="alert">{clashFailures[c.path]}</span>}
            <button className="secondary" onClick={() => void importFromClash(c)} disabled={!!subBusy}>导入</button>
          </div>)}</div>
          {subBusy && <div className="form-progress">{subBusy}</div>}
          <div className="modal-footer">
            <button className="secondary" onClick={() => setShowClash(false)} disabled={!!subBusy}>关闭</button>
            <button className="primary" onClick={importAllClash} disabled={!!subBusy || !clashSelected.length}>{Object.keys(clashFailures).length ? "重试失败项" : "导入所选"}（{clashSelected.length}）</button>
          </div>
        </Modal>
      )}

      {failedTask && (
        <Modal title="安装失败" onClose={() => setFailedTask(null)}>
          <section className="edit-section">
            {failedTask === "local-python" ? <>
              <p className="dialog-text">无法通过 pip 自动安装依赖。可在 PowerShell 手动执行以下命令，或改用独立运行时。</p>
              <pre className="cmd-block">{guideText}</pre>
            </> : failedTask === "python" ? <>
              <p className="dialog-text">无法下载独立运行时。可在 PowerShell 手动执行以下命令安装，完成后点「重新检查」。</p>
              <pre className="cmd-block">{guideText}</pre>
            </> : (() => {
              const info = failedFontInfo ?? fontPlan;
              const targetIds = new Set(failedFontIds.length ? [...failedFontIds, "base"] : []);
              const missingPacks = (info?.packs ?? []).filter((p) => !p.cached && (targetIds.size === 0 ? p.required : targetIds.has(p.id)));
              const downloadsDir = info?.downloads_dir ?? "";
              return <>
                <p className="dialog-text">
                  字体自动下载失败。可用浏览器或下载工具手动下载下方压缩包，保持原文件名放入缓存目录，或直接点「导入本地 ZIP」自动校验安装：
                </p>
                {missingPacks.length > 0 && (
                  <div className="sub-list">
                    {missingPacks.map((pack) => (
                      <div className="sub-row font-manual-row" key={pack.id}>
                        <div className="sub-info">
                          <strong>{pack.name} · {pack.file ?? `${pack.id}.zip`}（{formatSize(pack.size)}）</strong>
                          {pack.url && <a className="font-url-link" href={pack.url} target="_blank" rel="noreferrer">{pack.url}</a>}
                        </div>
                        {pack.url && (
                          <button
                            type="button"
                            className="secondary"
                            onClick={async () => { if (await copyText(pack.url!)) dialogs.showToast(`已复制 ${pack.file ?? pack.name} 下载链接`); else dialogs.showToast("复制失败，请手动复制链接", "warning"); }}
                          >
                            复制链接
                          </button>
                        )}
                      </div>
                    ))}
                  </div>
                )}
                {downloadsDir && (
                  <div className="dialog-path-box">
                    <span className="manual-dir-label">离线包存放目录（放入后点「重新尝试安装」自动识别）：</span>
                    <code>{downloadsDir}</code>
                    <div className="dialog-path-actions">
                      <button type="button" className="secondary" onClick={() => void openRuntimeDownloadsDir().catch((e) => dialogs.showError(e))}>打开存放目录</button>
                      <button type="button" className="secondary" onClick={async () => { if (await copyText(downloadsDir)) dialogs.showToast("已复制目录路径"); else dialogs.showToast("复制失败，请手动复制目录", "warning"); }}>复制目录</button>
                    </div>
                  </div>
                )}
              </>;
            })()}
          </section>
          <div className="modal-footer">
            {(failedTask === "python" || failedTask === "local-python") && <button className="secondary" onClick={copyGuide}>{copied ? "已复制" : "复制安装命令"}</button>}
            {failedTask === "local-python" && <button className="secondary" onClick={() => { setFailedTask(null); void setupRuntime("python"); }}>改用独立运行时（备用）</button>}
            {failedTask === "fonts" && <>
              <button className="secondary" onClick={() => void importOfflineFontZip(failedFontIds)}>导入本地 ZIP</button>
              <button className="primary" onClick={() => { setFailedTask(null); void setupRuntime("fonts", failedFontIds); }}>重新尝试安装</button>
            </>}
            <button className="secondary" onClick={() => setFailedTask(null)}>关闭</button>
          </div>
        </Modal>
      )}

      {noteTip && <div className="note-tip" role="tooltip" style={{ left: noteTip.x, top: noteTip.y, transform: noteTip.above ? "translateY(calc(-100% - 8px))" : "none" }}>{noteTip.text}</div>}

      {dialogs.promptModal && <PromptDialog key={dialogs.promptModal.id} options={dialogs.promptModal.options} onResult={dialogs.resolvePrompt} />}
      {dialogs.confirmModal && <ConfirmDialog key={dialogs.confirmModal.id} options={dialogs.confirmModal.options} onResult={dialogs.resolveConfirm} />}
      {dialogs.messageModal && <MessageDialog key={dialogs.messageModal.id} options={dialogs.messageModal.options} onClose={dialogs.closeMessage} />}
      <ToastHost items={dialogs.toasts} onDismiss={dialogs.dismissToast} />
    </main>
  );
}
