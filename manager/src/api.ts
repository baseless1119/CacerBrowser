import { invoke } from "@tauri-apps/api/core";

export interface CacheEntry { name: string; size: number | null; path: string }

export function inactiveCaches() {
  return invoke<CacheEntry[]>("inactive_caches");
}

export interface Identity {
  id: string;
  damaged?: boolean;
  name: string;
  note: string;
  os: string;
  country: string;
  locale: string;
  timezone: string;
  languages: string[];
  created_at: string;
  network_mode: string;
  proxy_server: string | null;
  proxy_source: string | null;
  proxy_node: string | null;
  ui_locale: string | null;
  memory_cache: boolean;
  disabled_extensions: string[];
  running: boolean;
  last_failure?: "failed" | "interrupted" | "network_failed" | "extension_failed";
  status?: "stopped" | "starting" | "running" | string;
  pid: number | null;
  hibernated?: boolean;
  hibernated_tabs?: number;
}

export interface CreateRequest {
  name: string;
  note?: string;
  os: string | null;
  country: string | null;
  network: string;
  proxy_server?: string | null;
  proxy_source?: string | null;
  proxy_node?: string | null;
  ui_locale?: string;
  memory_cache?: boolean;
}

export interface ProxySource {
  name: string;
  label: string;
  path: string;
  url?: string;
  updated_at: string;
  nodes: number;
}

export interface ProxyNode {
  name: string;
  type: string;
}

export interface ProxyCore {
  found: boolean;
  path: string | null;
}

export interface ProxyOverview {
  sources: ProxySource[];
  core: ProxyCore;
}

export interface ImportedSubscription {
  name: string;
  label: string;
  path: string;
  url?: string;
  nodes: ProxyNode[];
  count: number;
}

export interface ClashConfig {
  name: string;
  file: string;
  path: string;
  url?: string;
  nodes: number;
  client?: string;
}

export interface SystemProxy {
  enabled: boolean;
  server: string;
}

export interface RuntimeStatus {
  busy: boolean;
  message: string;
  downloaded: number;
  total: number;
}

export async function runtimeStatus(): Promise<RuntimeStatus> {
  return invoke<RuntimeStatus>("runtime_status");
}
export async function installRuntime(kind: "python" | "fonts", proxy: string, fontIds: string[] = []): Promise<{ path: string }> {
  return invoke("install_runtime", { kind, proxy, fontIds });
}
export interface DownloadSettings { proxy: string; mirror: string }
export const downloadSettings = () => invoke<DownloadSettings>("download_settings");
export const saveDownloadSettings = (settings: Pick<DownloadSettings, "proxy">) => invoke<void>("save_download_settings", { settings });
export const testDownloadProxy = (proxy: string) =>
  invoke<{ ok: boolean; status: number; latency_ms: number }>("test_download_proxy", { proxy });
export const importRuntimeArchive = (path: string) =>
  invoke<{ kind: string; id: string; name: string; path: string }>("import_runtime_archive", { path });
export const openRuntimeDownloadsDir = () =>
  invoke<{ dir: string }>("open_runtime_downloads_dir");
export interface FontPack {
  id: string; name: string; count: number; size: number; unpacked_size: number;
  url?: string; file?: string; sha256?: string;
  cached: boolean; required: boolean;
}
export interface FontOverview {
  development: boolean; ready: boolean; packs: FontPack[]; missing_size: number;
  downloads_dir?: string;
}
export const fontOverview = (identityId?: string, country?: string) =>
  invoke<FontOverview>("font_overview", { identityId: identityId || null, country: country || null });
export async function cancelRuntime(): Promise<void> {
  return invoke("cancel_runtime");
}
export async function selectPython(path: string): Promise<EnvironmentCheck> {
  return invoke("select_python", { path });
}
export async function setupLocalPython(path?: string | null, proxy = ""): Promise<{ path: string; environment: EnvironmentCheck }> {
  return invoke("setup_local_python", { path: path?.trim() || null, proxy });
}
export async function prepareRuntime(proxy = ""): Promise<{ environment: EnvironmentCheck }> {
  return invoke("prepare_runtime", { proxy });
}
export async function pickPythonPath(kind: "dir" | "file"): Promise<string | null> {
  return invoke("pick_python_path", { kind });
}
export interface PickDialogOptions {
  kind: "open_file" | "save_file" | "open_dir";
  title?: string;
  filter?: string;
  defaultName?: string;
  defaultDir?: string;
}
export async function pickDialog(options: PickDialogOptions): Promise<string | null> {
  return invoke("pick_dialog", {
    kind: options.kind,
    title: options.title ?? null,
    filter: options.filter ?? null,
    defaultName: options.defaultName ?? null,
    defaultDir: options.defaultDir ?? null,
  });
}
export async function revealPath(path: string): Promise<void> {
  return invoke("reveal_path", { path });
}
export async function openPath(path: string): Promise<void> {
  return invoke("open_path", { path });
}
export async function listIdentitiesCached(): Promise<Identity[]> {
  return invoke<Identity[]>("list_identities_cached");
}
export async function openProfileDir(id: string): Promise<void> {
  return invoke("open_profile_dir", { id });
}

export interface DownloadRecord {
  id: string;
  filename: string;
  path: string;
  url?: string;
  directory: string;
  size: number | null;
  identity_id: string;
  identity_name: string;
  status: "completed" | "failed" | string;
  at: string;
  exists: boolean;
}

export async function listDownloads(): Promise<DownloadRecord[]> {
  return invoke<DownloadRecord[]>("list_downloads");
}

export async function clearDownloads(ids: string[]): Promise<{ ok: boolean; removed: number }> {
  return invoke<{ ok: boolean; removed: number }>("clear_downloads", { ids });
}

export interface EnvironmentCheck {
  ready: boolean;
  python_detected: boolean;
  python_path: string | null;
  python_version: string | null;
  dependencies_ready: boolean;
  fonts_ready: boolean;
  python_size: number | null;
  fonts_size: number | null;
  manual_commands: string;
  root: string;
  data_root?: string;
  checks: Array<{ key: string; label: string; ok: boolean; detail: string }>;
}

export interface DataPack {
  name: string;
  size: number;
  modified: number;
}

export interface DataOverview {
  dir: string;
  packs_dir: string;
  packs: DataPack[];
}

export interface HistoryItem {
  at: string;
  event: "launch" | "stop" | "closed" | string;
  id: string;
  name: string;
  network?: string;
}

export async function environmentCheck(force = false): Promise<EnvironmentCheck> {
  return await invoke<EnvironmentCheck>("environment_check", { force });
}

export async function listIdentities(): Promise<Identity[]> {
  return await invoke<Identity[]>("list_identities");
}

export async function createIdentity(req: CreateRequest): Promise<Identity> {
  return await invoke<Identity>("create_identity", { req });
}

export interface EditRequest {
  name?: string;
  note?: string;
  network?: string;
  proxy_server?: string;
  proxy_source?: string;
  proxy_node?: string;
  clear_proxy?: boolean;
  ui_locale?: string;
  memory_cache?: boolean;
  disabled_extensions?: string[];
  os?: string | null;
  country?: string | null;
}

export async function editIdentity(id: string, req: EditRequest): Promise<Identity> {
  return await invoke<Identity>("edit_identity", { id, req });
}

export async function reorderIdentities(ids: string[]): Promise<{ order: string[] }> {
  return await invoke<{ order: string[] }>("reorder_identities", { ids });
}

export async function exportPack(id: string, name: string, output?: string | null): Promise<{ archive: string; file: string; id: string }> {
  return await invoke("export_pack", { id, name, output: output ?? null });
}

export function previewPack(file: string) {
  return invoke<{ token: string; id: string; name: string; files: number; required: number; conflict: boolean }>(
    "preview_pack", { file },
  );
}

export function importPack(file: string, token: string) {
  return invoke<Identity>("import_pack", { file, token });
}

export async function exportAllData(archive: string): Promise<{ archive: string; files: number; profiles: number }> {
  return await invoke("export_all_data", { archive });
}

export type RestorePlan = {
  token: string; files: number; replace: number; add: number; skipped: number;
  profiles: string[]; conflicts: string[]; required: number;
};

export function previewRestore(archive: string) {
  return invoke<RestorePlan>("preview_restore", { archive });
}

export async function importAllData(archive: string, token: string): Promise<{ archive: string; files: number; data: string }> {
  return await invoke("import_all_data", { archive, token });
}

export async function dataOverview(): Promise<DataOverview> {
  return await invoke<DataOverview>("data_overview");
}

export async function openDataDir(): Promise<{ dir: string }> {
  return await invoke("open_data_dir");
}

export async function launchHistory(limit = 100): Promise<{ items: HistoryItem[] }> {
  return await invoke("launch_history", { limit });
}

export async function exportCookies(id: string, output: string): Promise<{ archive: string; id: string; count: number }> {
  return await invoke("export_cookies", { id, output });
}

export async function importCookies(id: string, input: string): Promise<{ id: string; imported: number; skipped: number; file: string }> {
  return await invoke("import_cookies", { id, input });
}

export async function rebuildIdentity(id: string, req: EditRequest): Promise<Identity> {
  return await invoke<Identity>("rebuild_identity", { id, os: req.os ?? "", country: req.country ?? "", req });
}

export async function cloneIdentity(id: string, name: string): Promise<Identity> {
  return await invoke<Identity>("clone_identity", { id, name });
}

export async function deleteIdentity(id: string, purge: boolean) {
  return invoke<{ deleted: string; purged: boolean; key?: string }>("delete_identity", { id, purge });
}

export interface RecoveryEntry {
  kind: "trash" | "snapshot" | "legacy";
  key: string;
  id: string;
  name: string;
  path: string;
  stamp: string;
  valid: boolean;
  conflict: boolean;
}
export const recoveryList = () => invoke<RecoveryEntry[]>("recovery_list");
export const restoreEntry = ({ kind, key }: Pick<RecoveryEntry, "kind" | "key">, asCopy: boolean, archive?: string) =>
  invoke<Identity>("recovery_restore", { kind, key, asCopy, archive: archive ?? null });
export const purgeEntry = ({ kind, key }: RecoveryEntry) => invoke("recovery_purge", { kind, key });

export async function launchIdentity(id: string): Promise<void> {
  await invoke("launch_identity", { id });
}

export async function stopIdentity(id: string): Promise<void> {
  await invoke("stop_identity", { id });
}

export async function stopAllIdentities(): Promise<{ count: number }> {
  return await invoke<{ count: number }>("stop_all_identities");
}

export async function hibernateIdentity(id: string): Promise<{ stopped: string; hibernated: boolean }> {
  return await invoke("hibernate_identity", { id });
}

export async function hibernateAllIdentities(): Promise<{ count: number }> {
  return await invoke<{ count: number }>("hibernate_all_identities");
}

export type PerformanceMode = "balanced" | "low_memory" | "performance";

export async function runtimePrefs(performanceMode?: PerformanceMode): Promise<{ performance_mode: PerformanceMode }> {
  return await invoke("runtime_prefs", { performanceMode: performanceMode ?? null });
}

export interface ManagerPrefs {
  close_to_tray: boolean;
}

export const managerPrefs = () => invoke<ManagerPrefs>("manager_prefs");
export const saveManagerPrefs = (closeToTray: boolean) => invoke<ManagerPrefs>("save_manager_prefs", { closeToTray });
export const hideToTray = () => invoke<void>("hide_to_tray");

export async function systemProxy(): Promise<SystemProxy> {
  return await invoke<SystemProxy>("system_proxy");
}

export async function proxySources(): Promise<ProxyOverview> {
  return await invoke<ProxyOverview>("proxy_sources");
}

export async function proxyNodes(source: string): Promise<{ source: string; nodes: ProxyNode[] }> {
  return await invoke("proxy_nodes", { source });
}

export interface SourceConflict {
  conflict: true;
  name: string;
  label: string;
  remote: boolean;
  revision: string;
  count: number;
}

export async function proxyImport(kind: "file" | "url" | "text", value: string, name = "", label = "",
  conflict: "ask" | "copy" | "replace" = "ask", expected = ""): Promise<ImportedSubscription | SourceConflict> {
  return await invoke("proxy_import", { kind, value, name, label, conflict, expected });
}

export async function proxyRename(source: string, label: string): Promise<{ name: string; label: string }> {
  return await invoke("proxy_rename", { source, label });
}

export async function proxyDelete(source: string): Promise<void> {
  await invoke("proxy_delete", { source });
}

export async function proxyRefresh(source: string): Promise<ImportedSubscription> {
  return await invoke<ImportedSubscription>("proxy_refresh", { source });
}

export async function proxySetCore(path: string): Promise<ProxyCore> {
  return await invoke<ProxyCore>("proxy_set_core", { path });
}

export async function clashConfigs(): Promise<{ configs: ClashConfig[] }> {
  return await invoke("clash_configs");
}

// ---------------------------------------------------------- extension center

export interface ExtensionItem {
  slug: string;
  addon_id: string;
  name: string;
  summary: string;
  version: string;
  source: "engine" | "amo" | "local" | string;
  installed_at: string;
  icon: string;
  engine: boolean;
  removable: boolean;
  present: boolean;
}

export interface ExtensionSearchResult {
  slug: string;
  name: string;
  summary: string;
  version: string;
  icon: string;
  users: number;
  rating: number;
  author: string;
  homepage: string;
  installed: boolean;
}

export async function extList(): Promise<{ extensions: ExtensionItem[] }> {
  return await invoke("ext_list");
}

export async function extSearch(query: string, limit = 20): Promise<{ query: string; results: ExtensionSearchResult[] }> {
  return await invoke("ext_search", { query, limit });
}

export async function extInstall(slug: string): Promise<ExtensionItem> {
  return await invoke("ext_install", { slug });
}

export async function extImport(path: string): Promise<ExtensionItem> {
  return await invoke("ext_import", { path });
}

export async function extRemove(slug: string): Promise<{ slug: string; removed: boolean }> {
  return await invoke("ext_remove", { slug });
}

// ------------------------------------------------------------ self update

export interface UpdateInfo {
  current: string;
  latest: string;
  notes: string;
  name: string;
  url: string;
  size: number;
  sha256: string;
  available: boolean;
  kind?: "patch" | "installer" | string;
}

export interface UpdateStatus {
  busy: boolean;
  message: string;
  downloaded: number;
  total: number;
}

export const checkUpdate = () => invoke<UpdateInfo>("check_update");
export const updateStartup = () => invoke<{ message: string; path?: string } | null>("update_startup");
export const downloadUpdate = (expected: string) => invoke<string>("download_update", { expected });
export const updateStatus = () => invoke<UpdateStatus>("update_status");
export const cancelUpdate = () => invoke<void>("cancel_update");
export const installUpdate = (expected: string) => invoke<void>("install_update", { expected });
