# Cacer Browser

基于 Camoufox 的 Windows 浏览器环境管理器，使用 Python 管理独立浏览器配置，使用 Tauri 2、React 和 Vite 提供桌面界面。支持环境管理、直连与代理、扩展管理和数据导入导出。

## 开发运行

需要 Python 3.12+、Node.js、Rust，以及 Tauri Windows 构建工具链（MSVC C++ Build Tools 和 WebView2）。在仓库根目录执行 PowerShell 命令：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-runtime.txt pytest fonttools==4.60.1
.\.venv\Scripts\python.exe -m camoufox fetch
cd manager
npm ci --include=dev
npm run tauri dev
```

浏览器引擎需单独下载。网络不通时可配置自己的代理，或使用 `tools/fetch_engine.py` 提供的镜像下载工具。

## 构建与启动

```powershell
cd manager
npm run tauri build
.\src-tauri\target\release\cacer-manager.exe
```

也可双击编译生成的 `cacer-manager.exe`，或安装 `manager/src-tauri/target/release/bundle/` 内的安装包。项目不依赖 VBS 启动脚本。

构建发布资源时，使用干净的 Python 虚拟环境安装 `requirements-runtime.txt`，再运行 `tools/package_runtime.ps1`。脚本需要 `CAMOUFOX_RUNTIME`、官方嵌入式 Python ZIP 和目标版本的 Release 下载地址；具体参数见脚本注释。它会保留浏览器核心，将字体和 Python 分别打包为 Release 附件。

后端命令行可在仓库根目录运行：

```powershell
.\.venv\Scripts\python.exe -m core.cli --help
```

## GitHub 自动构建与版本发布

仓库的 `.github/workflows/release.yml` 使用 GitHub Actions 构建 Windows x64 安装包。推送 `v主版本.次版本.修订号` 标签时自动创建同名 Release，各版本独立保留；例如 `v0.1.0`、`v0.1.1`、`v0.2.0`。目前只接受正式版本标签。

在仓库根目录发布一个版本：

```powershell
git push origin main
git tag v0.1.0
git push origin v0.1.0
```

标签指向的提交就是发布源码，应在提交完成后再打标签。版本号会在构建环境中同步到 Tauri、npm 和 Cargo 配置，不需要手动修改多个文件。已发布的标签和安装包应保留；修复问题后使用新版本号发布。

打开仓库的 **Actions → Windows Release** 查看进度。流水线按 `runtime-release.txt` 指定的标签取得运行包，核对引擎、字体索引和依赖清单。缺少该标签时由 `runtime.yml` 单独构建。发布前会运行前端交互、后端、Rust 和固定运行包冒烟检查，生成的补丁还要通过模拟回滚和升级检查。

### 应用版本与运行包

- `Cacer_版本_windows_x64-setup.exe` 包含桌面管理器、后端代码和浏览器引擎。目标设备无需安装 Node.js 或 Rust。缺少 WebView2 时安装器会联网安装。安装包目前没有 Windows 代码签名。
- 同一应用版本还会生成 `Cacer_版本_windows_x64-e引擎摘要前12位-patch.zip` 和 `SHA256SUMS.txt`。引擎匹配时可使用增量包。下载完毕后可稍后安装，提交前需确认所有浏览器已退出。增量更新会暂存旧文件并等待新版启动确认。启动失败时尝试回滚，超时且进程仍在时保留旧文件，在下次打开时提示核对。
- 固定运行包提供 `python-runtime.zip`、按组拆分的 `fonts-*.zip`、`font-index.json`、`runtime-manifest.json` 和 `runtime-dependencies.txt`。完整的 `fonts.zip` 仅用于旧清单兼容。离线包需与安装版本的清单匹配。

首次打开可在「设置」选择「一键配置运行环境」，优先使用本机 Python，也能指定目录或 `python.exe`。缺少依赖时可创建独立环境，未检测到 Python 时可下载专用运行包。管理器下载网络与单个浏览器环境的网络设置相互独立。使用订阅时需要可用的本地 mihomo 内核。

「字体库」支持查看已有分组、预下载或导入离线 ZIP。启动时如还缺少配套字体，会列出所需包数和下载量。确认后只补齐缺项。安装版缓存位于 `%LOCALAPPDATA%\Cacer\runtime-cache`，已核验的相同资源可复用。设置中的「查看其他版本的缓存」只做统计。其他版本可能还需要这些目录，应用启动和安装完成后均不主动清理。

### 环境、下载记录与恢复

- 在「浏览器环境」按名称、备注、系统、网络和状态查找环境。缓存内容在本机核对完成前只供查看。新建草稿可在当前会话返回继续，关闭应用后不保留。配置异常时，在「待处理」中点「查看目录」核对原文件。整机导出会提示先修复，已有备份仍可预览并恢复。
- 「下载记录」支持按文件名、路径和来源环境搜索，按完成、文件不在原处或失败筛选。点文件名展开详情，可复制保存位置或移除单条记录。清空会处理确认时列出的全部记录，包括筛选外的记录，保留电脑上的实际文件及确认后新增的记录。
- 移除环境会将配置和浏览资料一起放入「回收站与快照」。可立即点「撤销移除」，也能稍后恢复。同 ID 已存在时可恢复为新环境。重建保留最近 3 份可用的本机快照。旧版已移除且缺少配置的资料可用同 ID 身份包认领。永久清除无法撤销。
- 单环境 `.sfx` 包含配置与浏览资料。整机 `.zip` 另含共享扩展、订阅、设置和启动记录。两种包都跳过回收站、重建快照、旧版未认领资料、缓存、下载记录和磁盘上的下载文件。包内可能有登录状态与订阅信息，请妥善保管。
- 整机导入会先预检文件、冲突及空间，再确认停止环境。同一路径会替换，本机独有文件保留。单环境导入遇到相同 ID 时分配新 ID。请在「设置」界面确认数据目录，并在升级前另留一份独立备份。

只想验证构建时，可在 **Actions → Windows Release → Run workflow** 选择分支手动运行。产物保存在该次运行的 **Artifacts**，保留 14 天；手动运行不会创建 Release。

工作流使用 GitHub 自动提供的 `GITHUB_TOKEN`，无需添加个人令牌。如果组织禁用了 Actions 或禁止工作流写入仓库，需要由仓库管理员开放相应权限。仓库为私有时，Release 下载也需要仓库访问权限；面向所有人下载需要公开仓库。

## 自动化校验脚本

`checks/test-environment.ps1` 为当前 PowerShell 进程创建独立临时目录，隔离运行缓存和下载设置。请在新的测试终端执行下面的命令，完成后关闭该终端。以下命令假设开发依赖已安装，系统有 Edge。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-runtime.txt pytest fonttools==4.60.1
npm --prefix manager ci --include=dev
. ./checks/test-environment.ps1
.\.venv\Scripts\python.exe -B -m pytest checks -q -p no:cacheprovider
npm --prefix manager exec -- tsc --noEmit --project manager/tsconfig.json
npm --prefix manager run build
.\.venv\Scripts\python.exe -B checks/desktop_ui.py manager/dist --out "$testHome/ui"
New-Item -ItemType Directory -Force manager/src-tauri/resources/core, manager/src-tauri/resources/runtime | Out-Null
$manifest = 'manager/src-tauri/Cargo.toml'
cargo check --locked --manifest-path $manifest --bins
cargo clippy --locked --manifest-path $manifest --all-targets -- -D warnings
cargo test --locked --manifest-path $manifest --all-targets -- --test-threads=1
cargo test --locked --manifest-path $manifest --all-targets -- --test-threads=8
$env:CACER_TEST_PYTHON = (Resolve-Path .\.venv\Scripts\python.exe).Path
cargo test --locked --manifest-path $manifest --lib cross_language_locks -- --ignored
```

pytest 使用临时模拟引擎和独立资料。除身份、品牌与文件操作外，还覆盖 `test_release.py` 的发布资源校验、`test_font_catalog.py` 的字体分组、`test_proxy_formats.py` 的配置兼容，以及恢复、订阅冲突、扩展同步、进程与下载记录的并发故障。首次使用可能需要下载模型。可将 `checks` 换成一个 `test_*.py` 路径。

`desktop_ui.py` 在无头 Edge 中加载实际构建产物，拦截桌面调用和网络请求，使用合成数据。追加 `--only downloads download_files full_download_log scaled_downloads` 可单独验收下载页，覆盖两次离线同名下载、200 条记录、长路径和缩放布局。

已安装 WebView2 的 Windows 机器可在同一隔离终端继续运行原生联调。此命令在临时目录编译测试副本，先故意让更新后的管理器启动失败并核对回滚，再执行成功更新。隐藏窗口通过实际 Tauri 接口调用本地 Python，校验记录移除、编辑、回收、备份恢复、未保存草稿和启动确认。引擎与应用资料均为测试样本。脚本不会启动个人环境或安装 NSIS 包。Rust 依赖已缓存时可以加 `--offline`。

```powershell
.\.venv\Scripts\python.exe -B checks/desktop_native.py manager/dist --with-updater --target-dir "$testHome/native-target"
```

生成增量包后，在同一测试终端将 `$env:CACER_TEST_PATCH` 设为该版本 ZIP 的绝对路径，再执行 `cargo test --locked --manifest-path $manifest --bin cacer-updater packaged_patch -- --ignored`。测试在临时目录比对源码、模拟重启失败并回滚，然后模拟成功升级，不会运行包内程序。

## 本地数据与仓库边界

- `core/`：Python 后端及品牌资源。
- `manager/`：桌面管理器源代码、图标与依赖锁文件。
- `checks/` 存放 pytest、桌面交互检查及隔离环境脚本。
- `tools/`：通用引擎下载、指纹验证与打包工具。

开发版在仓库下使用 `data/`，安装版通常使用 `%LOCALAPPDATA%\Cacer\data`。旧版 `profiles/` 也属于私人数据。这些目录、数据导出包、密钥、本机开发报告、会话记录、下载的运行时和构建缓存均由 `.gitignore` 排除。导出的浏览器数据可能含有完整登录状态，应自行妥善保管。

新仓库以清理后的源码快照作为独立初始提交。旧仓库历史保留在本地备份分支，不随新仓库上传。
