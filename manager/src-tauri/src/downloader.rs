//! Unified high-speed downloader shared by runtime/font installation and self-updates.
//!
//! Features:
//! - Concurrent route racing (`HEAD` probe across proxies & mirrors, remembers fastest working route)
//! - Multi-threaded HTTP `Range` chunked downloads (4–6 workers, 2 MB chunks) with single-stream fallback
//! - Chunk-level resume across cancellations / transient network drops (`.partial` + `.partial.meta`)
//! - Slow-route circuit breaker (switches route if speed stalls < 30 KB/s for 10s, keeping completed chunks)
//! - Cooperative cancellation that joins all writers before allowing retry
//! - Full-file SHA256 (+ optional `MZ` magic) verification before atomic rename
use crate::task::TaskControl;
use tokio::task::JoinSet;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{
    atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering},
    Arc, Mutex,
};
use std::time::{Duration, Instant};

const MIN_RANGED_SIZE: u64 = 1024 * 1024;
const SMALL_CHUNK_SIZE: u64 = 1024 * 1024;
const LARGE_CHUNK_SIZE: u64 = 2 * 1024 * 1024;
const SLOW_FLOOR_BYTES_PER_SEC: u64 = 30 * 1024;
const SLOW_WARMUP_SECS: u64 = 5;
const SLOW_WINDOW_SECS: u64 = 10;

fn choose_chunk_size(total_size: u64) -> u64 {
    if total_size >= 24 * 1024 * 1024 {
        LARGE_CHUNK_SIZE
    } else {
        SMALL_CHUNK_SIZE
    }
}

static LAST_GOOD_ROUTE: Mutex<Option<String>> = Mutex::new(None);

#[derive(Clone, Debug)]
pub struct Route {
    pub url: String,
    pub proxy: String,
    pub direct: bool,
    pub label: String,
    pub key: String,
    pub is_origin: bool,
    pub explicit_proxy: bool,
}

pub struct FetchSpec<'a> {
    pub target: &'a Path,
    pub expected_size: u64,
    pub expected_sha256: &'a str,
    pub require_mz_magic: bool,
    pub label: &'a str,
    pub user_agent: &'a str,
    pub cancel_msg: &'a str,
    pub origin_url: &'a str,
}

#[derive(Clone, Default, Deserialize, Serialize)]
struct ChunkMeta {
    size: u64,
    sha256: String,
    chunk_size: u64,
    done: Vec<usize>,
}

#[derive(Clone, Debug)]
struct ProbeOutcome {
    index: usize,
    ok: bool,
    not_found: bool,
    supports_range: bool,
    latency_ms: u64,
}

fn meta_path(partial: &Path) -> PathBuf {
    let mut name = partial.as_os_str().to_os_string();
    name.push(".meta");
    PathBuf::from(name)
}

fn format_speed(bytes_per_sec: f64) -> String {
    if bytes_per_sec >= 1024.0 * 1024.0 {
        format!("{:.1} MB/s", bytes_per_sec / 1024.0 / 1024.0)
    } else {
        format!("{:.0} KB/s", bytes_per_sec / 1024.0)
    }
}

fn build_client(proxy: &str, direct: bool, user_agent: &str, connect_secs: u64, read_secs: u64, total_secs: u64) -> Result<reqwest::Client, String> {
    let mut builder = reqwest::Client::builder()
        .connect_timeout(Duration::from_secs(connect_secs))
        .read_timeout(Duration::from_secs(read_secs))
        .timeout(Duration::from_secs(total_secs))
        .tcp_nodelay(true)
        .pool_max_idle_per_host(12)
        .user_agent(user_agent);
    if direct {
        builder = builder.no_proxy();
    }
    if !proxy.trim().is_empty() {
        builder = builder.proxy(reqwest::Proxy::all(proxy.trim()).map_err(|e| e.to_string())?);
    }
    builder.build().map_err(|e| e.to_string())
}

fn plan_chunks(total_size: u64, chunk_size: u64) -> Vec<(usize, u64, u64)> {
    if total_size == 0 || chunk_size == 0 {
        return Vec::new();
    }
    let mut chunks = Vec::new();
    let mut start = 0u64;
    let mut index = 0usize;
    while start < total_size {
        let end = (start + chunk_size - 1).min(total_size - 1);
        chunks.push((index, start, end));
        start = end + 1;
        index += 1;
    }
    chunks
}

fn load_resume_done(partial: &Path, meta: &Path, expected_size: u64, expected_sha: &str, chunk_size: u64, total_chunks: usize) -> BTreeSet<usize> {
    let Ok(md) = fs::metadata(partial) else { return BTreeSet::new(); };
    if !md.is_file() || md.len() != expected_size {
        return BTreeSet::new();
    }
    let Ok(bytes) = fs::read(meta) else { return BTreeSet::new(); };
    let Ok(parsed) = serde_json::from_slice::<ChunkMeta>(&bytes) else { return BTreeSet::new(); };
    if parsed.size != expected_size || parsed.sha256 != expected_sha || parsed.chunk_size != chunk_size {
        return BTreeSet::new();
    }
    parsed.done.into_iter().filter(|&idx| idx < total_chunks).collect()
}

fn save_resume_done(meta: &Path, expected_size: u64, expected_sha: &str, chunk_size: u64, done: &BTreeSet<usize>) {
    let payload = ChunkMeta {
        size: expected_size,
        sha256: expected_sha.to_string(),
        chunk_size,
        done: done.iter().copied().collect(),
    };
    if let Ok(bytes) = serde_json::to_vec(&payload) {
        let tmp = meta.with_extension(format!("tmp.{}", std::process::id()));
        if fs::write(&tmp, bytes).is_ok() && fs::rename(&tmp, meta).is_err() {
            let _ = fs::remove_file(&tmp);
        }
    }
}

#[cfg(windows)]
fn write_at_offset(file: &File, offset: u64, mut data: &[u8]) -> std::io::Result<()> {
    use std::os::windows::fs::FileExt;
    let mut pos = offset;
    while !data.is_empty() {
        let written = file.seek_write(data, pos)?;
        if written == 0 {
            return Err(std::io::Error::new(std::io::ErrorKind::WriteZero, "write_at_offset returned 0"));
        }
        pos += written as u64;
        data = &data[written..];
    }
    Ok(())
}

#[cfg(not(windows))]
fn write_at_offset(file: &File, offset: u64, mut data: &[u8]) -> std::io::Result<()> {
    use std::os::unix::fs::FileExt;
    let mut pos = offset;
    while !data.is_empty() {
        let written = file.write_at(data, pos)?;
        if written == 0 {
            return Err(std::io::Error::new(std::io::ErrorKind::WriteZero, "write_at_offset returned 0"));
        }
        pos += written as u64;
        data = &data[written..];
    }
    Ok(())
}

fn verify_file(path: &Path, expected_size: u64, expected_sha: &str, require_mz: bool, task: &TaskControl, cancel_msg: &str) -> Result<(), String> {
    let md = fs::metadata(path).map_err(|e| e.to_string())?;
    if expected_size > 0 && md.len() != expected_size {
        return Err("下载文件大小不完整，请重试".into());
    }
    let mut file = File::open(path).map_err(|e| e.to_string())?;
    let mut digest = Sha256::new();
    let mut buf = [0u8; 128 * 1024];
    let mut checked_magic = !require_mz;
    loop {
        task.cancelled(cancel_msg)?;
        let n = file.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 { break; }
        if !checked_magic {
            if n < 2 || &buf[..2] != b"MZ" {
                return Err("下载内容不是有效的安装程序".into());
            }
            checked_magic = true;
        }
        digest.update(&buf[..n]);
    }
    if !expected_sha.is_empty() && format!("{:x}", digest.finalize()) != expected_sha {
        return Err("SHA256 校验失败，请重试".into());
    }
    Ok(())
}

fn rank_probed_routes(routes: &[Route], outcomes: &[ProbeOutcome], last_good: Option<&str>) -> Vec<(usize, bool)> {
    let mut ranked: Vec<(u8, u8, u64, usize, bool)> = Vec::new();
    for o in outcomes {
        if !o.ok { continue; }
        let r = &routes[o.index];
        // Priority tier: 0 = explicit user proxy, 1 = remembered fastest route, 2 = others
        let tier = if r.explicit_proxy {
            0
        } else if last_good == Some(r.key.as_str()) && o.supports_range {
            1
        } else {
            2
        };
        let range_rank = if o.supports_range { 0 } else { 1 };
        ranked.push((tier, range_rank, o.latency_ms, o.index, o.supports_range));
    }
    ranked.sort_by_key(|item| (item.0, item.1, item.2));
    let mut ordered: Vec<(usize, bool)> = ranked.into_iter().map(|item| (item.3, item.4)).collect();
    // Append any routes whose HEAD probe failed as fallback single-stream attempts
    // (some mirrors reject HEAD but allow GET).
    for (idx, _) in routes.iter().enumerate() {
        if !ordered.iter().any(|(i, _)| *i == idx) {
            ordered.push((idx, false));
        }
    }
    ordered
}

// HEAD has an empty response body, so its body size hint can be zero even
// when the actual resource size is advertised in Content-Length.
fn head_length(response: &reqwest::Response) -> Option<u64> {
    response.headers().get(reqwest::header::CONTENT_LENGTH)?.to_str().ok()?.parse().ok()
}

const POLL: Duration = Duration::from_millis(40);

async fn until_cancelled<T>(
    task: &TaskControl,
    cancel_msg: &str,
    future: impl std::future::Future<Output = T>,
) -> Result<T, String> {
    let mut future = std::pin::pin!(future);
    loop {
        task.cancelled(cancel_msg)?;
        if let Ok(value) = tokio::time::timeout(POLL, future.as_mut()).await {
            return Ok(value);
        }
    }
}

async fn race_routes(task: &TaskControl, cancel_msg: &str, routes: &[Route], expected_size: u64, user_agent: &str) -> Result<Vec<(usize, bool)>, String> {
    if routes.len() <= 1 {
        if routes.is_empty() { return Ok(Vec::new()); }
        if expected_size < MIN_RANGED_SIZE {
            return Ok(vec![(0, false)]);
        }
        let r = &routes[0];
        let supports_range = match build_client(&r.proxy, r.direct, user_agent, 5, 5, 8) {
            Ok(client) => match until_cancelled(task, cancel_msg, client.head(&r.url).send()).await? {
                Ok(resp) if resp.status() == reqwest::StatusCode::NOT_FOUND && r.is_origin => {
                    return Err("HTTP 404 Not Found".into());
                }
                Ok(resp) if resp.status().is_success() => {
                    let accept = resp.headers().get(reqwest::header::ACCEPT_RANGES)
                        .and_then(|v| v.to_str().ok())
                        .map(|s| s.to_ascii_lowercase().contains("bytes"))
                        .unwrap_or(false);
                    let len_ok = expected_size == 0 || head_length(&resp).is_none_or(|l| l == expected_size);
                    accept && len_ok
                }
                _ => false,
            },
            Err(_) => false,
        };
        return Ok(vec![(0, supports_range)]);
    }

    let mut handles = JoinSet::new();
    for (index, route) in routes.iter().enumerate() {
        let route = route.clone();
        let ua = user_agent.to_string();
        handles.spawn(async move {
            let started = Instant::now();
            let outcome = match build_client(&route.proxy, route.direct, &ua, 4, 4, 5) {
                Ok(client) => match client.head(&route.url).send().await {
                    Ok(resp) => {
                        let status = resp.status();
                        if status == reqwest::StatusCode::NOT_FOUND {
                            ProbeOutcome { index, ok: false, not_found: true, supports_range: false, latency_ms: started.elapsed().as_millis() as u64 }
                        } else if !status.is_success()
                            || (expected_size > 0 && head_length(&resp).is_some_and(|l| l != expected_size)) {
                            ProbeOutcome { index, ok: false, not_found: false, supports_range: false, latency_ms: started.elapsed().as_millis() as u64 }
                        } else {
                            let supports_range = resp.headers().get(reqwest::header::ACCEPT_RANGES)
                                .and_then(|v| v.to_str().ok())
                                .map(|s| s.to_ascii_lowercase().contains("bytes"))
                                .unwrap_or(false);
                            ProbeOutcome { index, ok: true, not_found: false, supports_range, latency_ms: started.elapsed().as_millis() as u64 }
                        }
                    }
                    Err(_) => ProbeOutcome { index, ok: false, not_found: false, supports_range: false, latency_ms: 99999 },
                },
                Err(_) => ProbeOutcome { index, ok: false, not_found: false, supports_range: false, latency_ms: 99999 },
            };
            outcome
        });
    }

    // Early-return race: never stall 5–7s waiting for dead mirrors once fast
    // Range-capable route(s) have already answered.
    let last_good = LAST_GOOD_ROUTE.lock().unwrap().clone();
    let total_probes = handles.len();
    let mut outcomes = Vec::with_capacity(total_probes);
    let mut first_ok_at: Option<Instant> = None;
    let race_started = Instant::now();
    loop {
        if outcomes.len() >= total_probes || race_started.elapsed() >= Duration::from_secs(6) {
            break;
        }
        let wait = if let Some(t) = first_ok_at {
            let grace = Duration::from_millis(450);
            if t.elapsed() >= grace { break; }
            grace.saturating_sub(t.elapsed())
        } else {
            Duration::from_millis(80)
        };
        if task.is_cancelled() || handles.is_empty() { break; }
        match tokio::time::timeout(wait.min(POLL), handles.join_next()).await {
            Ok(Some(Ok(o))) => {
                let is_priority_winner = o.ok
                    && (routes[o.index].explicit_proxy
                        || (last_good.as_deref() == Some(routes[o.index].key.as_str())
                            && (o.supports_range || expected_size < MIN_RANGED_SIZE)));
                if o.ok && first_ok_at.is_none() {
                    first_ok_at = Some(Instant::now());
                }
                outcomes.push(o);
                let fast_ranged = outcomes.iter().filter(|x| x.ok && x.supports_range).count();
                if is_priority_winner || fast_ranged >= 3 {
                    break;
                }
            }
            Ok(None) => break,
            _ => continue,
        }
    }
    handles.shutdown().await;
    task.cancelled(cancel_msg)?;

    let origin_404 = outcomes.iter().any(|o| o.not_found && routes[o.index].is_origin);
    let any_ok = outcomes.iter().any(|o| o.ok);
    if !any_ok && origin_404 {
        return Err("HTTP 404 Not Found".into());
    }

    Ok(rank_probed_routes(routes, &outcomes, last_good.as_deref()))
}

async fn download_ranged(
    task: &'static TaskControl,
    partial: PathBuf,
    meta: PathBuf,
    route_pool: Vec<Route>,
    spec: &FetchSpec<'_>,
    label: String,
) -> Result<(), String> {
    let expected_size = spec.expected_size;
    let expected_sha = spec.expected_sha256.to_owned();
    let cancel_msg = spec.cancel_msg.to_owned();
    let mut clients = Vec::with_capacity(route_pool.len());
    for r in &route_pool {
        if let Ok(c) = build_client(&r.proxy, r.direct, spec.user_agent, 8, 20, 7200) {
            clients.push((c, r.url.clone(), r.key.clone()));
        }
    }
    if clients.is_empty() {
        return Err("无法初始化下载客户端".into());
    }
    let route_hits = Arc::new(Mutex::new(std::collections::HashMap::<String, usize>::new()));
    let clients = Arc::new(clients);
    let chunk_size = choose_chunk_size(expected_size);
    let chunks = plan_chunks(expected_size, chunk_size);
    let total_chunks = chunks.len();
    let done_set = load_resume_done(&partial, &meta, expected_size, &expected_sha, chunk_size, total_chunks);

    let file = if !done_set.is_empty() {
        OpenOptions::new().read(true).write(true).open(&partial).map_err(|e| e.to_string())?
    } else {
        let f = OpenOptions::new().create(true).truncate(true).read(true).write(true).open(&partial).map_err(|e| e.to_string())?;
        f.set_len(expected_size).map_err(|e| e.to_string())?;
        f
    };
    let file = Arc::new(file);

    let mut resumed_bytes = 0u64;
    let mut pending = Vec::new();
    for &(idx, start, end) in &chunks {
        if done_set.contains(&idx) {
            resumed_bytes += end - start + 1;
        } else {
            pending.push((idx, start, end));
        }
    }
    if pending.is_empty() {
        return Ok(());
    }

    let target_workers = if expected_size >= 10 * 1024 * 1024 {
        8
    } else if expected_size >= 4 * 1024 * 1024 {
        6
    } else {
        4
    };
    let worker_count = target_workers.min(pending.len()).max(1);
    let queue = Arc::new(pending);
    let next_idx = Arc::new(AtomicUsize::new(0));
    let downloaded = Arc::new(AtomicU64::new(resumed_bytes));
    let session_bytes = Arc::new(AtomicU64::new(0));
    let done_guard = Arc::new(Mutex::new(done_set));
    let abort_flag = Arc::new(AtomicBool::new(false));
    let first_error: Arc<Mutex<Option<String>>> = Arc::new(Mutex::new(None));
    let started = Instant::now();

    task.progress(&format!("{label} · {worker_count} 线程连接中…"), resumed_bytes, expected_size);

    let mut workers = JoinSet::new();
    for worker_id in 0..worker_count {
        let clients = clients.clone();
        let queue = queue.clone();
        let next_idx = next_idx.clone();
        let file = file.clone();
        let downloaded = downloaded.clone();
        let session_bytes = session_bytes.clone();
        let done_guard = done_guard.clone();
        let abort_flag = abort_flag.clone();
        let first_error = first_error.clone();
        let meta = meta.clone();
        let expected_sha = expected_sha.clone();
        let cancel_msg = cancel_msg.clone();
        let route_hits = route_hits.clone();

        workers.spawn(async move {
            loop {
                if abort_flag.load(Ordering::Relaxed) || task.is_cancelled() {
                    break;
                }
                let q_pos = next_idx.fetch_add(1, Ordering::Relaxed);
                if q_pos >= queue.len() {
                    break;
                }
                let (chunk_idx, start, end) = queue[q_pos];
                let expected_len = (end - start + 1) as usize;
                let range_header = format!("bytes={start}-{end}");

                let mut attempt_ok = false;
                let mut last_err = String::new();
                let max_retries = (clients.len() + 1).min(3);
                for retry in 0..max_retries {
                    if abort_flag.load(Ordering::Relaxed) || task.is_cancelled() {
                        return;
                    }
                    let (client, url, route_key) = &clients[(worker_id + retry) % clients.len()];
                    let mut chunk_added = 0u64;
                    let res = async {
                        let resp = client.get(url).header(reqwest::header::RANGE, &range_header).send().await
                            .map_err(|e| format!("分片请求失败：{e}"))?;
                        if resp.status() == reqwest::StatusCode::NOT_FOUND {
                            return Err("HTTP 404 Not Found（资源不存在）".into());
                        }
                        if resp.status() != reqwest::StatusCode::PARTIAL_CONTENT {
                            return Err(format!("服务器不支持分片响应（HTTP {}）", resp.status().as_u16()));
                        }
                        if let Some(cr) = resp.headers().get(reqwest::header::CONTENT_RANGE).and_then(|v| v.to_str().ok()) {
                            let expected_cr = format!("bytes {start}-{end}/{expected_size}");
                            if cr.trim() != expected_cr {
                                return Err(format!("分片范围不匹配（{cr}）"));
                            }
                        }
                        let mut resp = resp;
                        let mut buf = Vec::with_capacity(expected_len);
                        while let Some(part) = resp.chunk().await.map_err(|e| format!("分片读取中断：{e}"))? {
                            if abort_flag.load(Ordering::Relaxed) || task.is_cancelled() {
                                return Err(cancel_msg.clone());
                            }
                            if buf.len() + part.len() > expected_len {
                                return Err("分片数据超出预期长度".into());
                            }
                            buf.extend_from_slice(&part);
                            let len = part.len() as u64;
                            chunk_added += len;
                            downloaded.fetch_add(len, Ordering::Relaxed);
                            session_bytes.fetch_add(len, Ordering::Relaxed);
                        }
                        if buf.len() != expected_len {
                            return Err(format!("分片长度不完整（{}/{expected_len}）", buf.len()));
                        }
                        task.cancelled(&cancel_msg)?;
                        write_at_offset(&file, start, &buf).map_err(|e| format!("写入分片失败：{e}"))?;
                        Ok(())
                    }.await;

                    match res {
                        Ok(()) => {
                            let snapshot = {
                                let mut guard = done_guard.lock().unwrap();
                                guard.insert(chunk_idx);
                                guard.clone()
                            };
                            save_resume_done(&meta, expected_size, &expected_sha, chunk_size, &snapshot);
                            *route_hits.lock().unwrap().entry(route_key.clone()).or_insert(0) += 1;
                            attempt_ok = true;
                            break;
                        }
                        Err(err) => {
                            downloaded.fetch_sub(chunk_added, Ordering::Relaxed);
                            session_bytes.fetch_sub(chunk_added, Ordering::Relaxed);
                            last_err = err;
                            if (clients.len() == 1 && (last_err.starts_with("HTTP 404") || last_err.contains("不支持分片"))) || retry + 1 >= max_retries {
                                break;
                            }
                        }
                    }
                }
                if !attempt_ok {
                    let mut guard = first_error.lock().unwrap();
                    if guard.is_none() {
                        *guard = Some(last_err);
                    }
                    abort_flag.store(true, Ordering::Relaxed);
                    break;
                }
            }
        });
    }

    // The owner is also the progress ticker. On cancellation, drain every
    // worker before returning control to TaskControl and allowing a retry.
    let mut last_window_bytes = 0u64;
    let mut last_window_at = Instant::now();
    let mut last_progress = Instant::now();
    while !workers.is_empty() {
        if task.is_cancelled() || abort_flag.load(Ordering::Relaxed) { break; }
        if let Ok(Some(Err(err))) = tokio::time::timeout(POLL, workers.join_next()).await {
            first_error.lock().unwrap().get_or_insert_with(|| format!("分片任务已中断：{err}"));
            break;
        }
        let cur_session = session_bytes.load(Ordering::Relaxed);
        if last_progress.elapsed() >= Duration::from_millis(250) && cur_session > 0 {
            let speed = format_speed(cur_session as f64 / started.elapsed().as_secs_f64());
            task.progress(&format!("{label} · {worker_count} 线程 · {speed}"),
                          downloaded.load(Ordering::Relaxed), expected_size);
            last_progress = Instant::now();
        }
        if started.elapsed() >= Duration::from_secs(SLOW_WARMUP_SECS)
            && last_window_at.elapsed() >= Duration::from_secs(SLOW_WINDOW_SECS)
        {
            let elapsed_secs = last_window_at.elapsed().as_secs_f64().max(1.0);
            let delta = cur_session.saturating_sub(last_window_bytes);
            let rate = (delta as f64 / elapsed_secs) as u64;
            if rate < SLOW_FLOOR_BYTES_PER_SEC {
                first_error.lock().unwrap().get_or_insert_with(||
                    format!("线路速度过慢（{}），切换下一条线路", format_speed(rate as f64)));
                break;
            }
            last_window_bytes = cur_session;
            last_window_at = Instant::now();
        }
    }
    abort_flag.store(true, Ordering::Relaxed);
    workers.shutdown().await;

    task.cancelled(&cancel_msg)?;
    if let Some(err) = first_error.lock().unwrap().take() {
        return Err(err);
    }
    if let Some((best_key, _)) = route_hits.lock().unwrap().iter().max_by_key(|(_, &c)| c) {
        *LAST_GOOD_ROUTE.lock().unwrap() = Some(best_key.clone());
    }
    Ok(())
}

async fn download_stream(
    task: &'static TaskControl,
    partial: PathBuf,
    route: Route,
    expected_size: u64,
    label: String,
    user_agent: String,
    cancel_msg: String,
) -> Result<(), String> {
    let client = build_client(&route.proxy, route.direct, &user_agent, 8, 20, 7200)?;
    let response = until_cancelled(task, &cancel_msg, client.get(&route.url).send()).await?.map_err(|e| format!("下载失败：{e}"))?;
    if response.status() == reqwest::StatusCode::NOT_FOUND {
        return Err("HTTP 404 Not Found（资源不存在）".into());
    }
    let mut response = response.error_for_status().map_err(|e| format!("下载失败：{e}"))?;
    if expected_size > 0 {
        if let Some(length) = response.content_length() {
            if length != expected_size {
                return Err(format!("下载大小与清单不一致（{length} / {expected_size}）"));
            }
        }
    }
    let mut output = File::create(&partial).map_err(|e| e.to_string())?;
    let mut downloaded = 0u64;
    let started = Instant::now();
    let mut window_bytes = 0u64;
    let mut window_at = Instant::now();
    task.progress(&label, 0, expected_size);
    loop {
        task.cancelled(&cancel_msg)?;
        let Some(chunk) = until_cancelled(task, &cancel_msg, response.chunk()).await?.map_err(|e| format!("下载中断：{e}"))? else { break; };
        downloaded += chunk.len() as u64;
        if expected_size > 0 && downloaded > expected_size {
            return Err("下载内容超出预期大小".into());
        }
        output.write_all(&chunk).map_err(|e| e.to_string())?;
        let elapsed = started.elapsed().as_secs_f64();
        let status_label = if elapsed >= 0.4 {
            format!("{label} · {}", format_speed(downloaded as f64 / elapsed))
        } else {
            label.clone()
        };
        task.progress(&status_label, downloaded, expected_size);

        if started.elapsed() >= Duration::from_secs(SLOW_WARMUP_SECS)
            && window_at.elapsed() >= Duration::from_secs(SLOW_WINDOW_SECS)
        {
            let delta = downloaded.saturating_sub(window_bytes);
            let rate = delta / SLOW_WINDOW_SECS.max(1);
            if rate < SLOW_FLOOR_BYTES_PER_SEC {
                return Err(format!("线路速度过慢（{}），切换下一条线路", format_speed(rate as f64)));
            }
            window_bytes = downloaded;
            window_at = Instant::now();
        }
    }
    if expected_size > 0 && downloaded != expected_size {
        return Err("下载不完整".into());
    }
    Ok(())
}

/// Download a verified file across multiple candidate routes with concurrent racing,
/// multi-threaded `Range` chunking, chunk-level resume, and cancellation.
pub fn fetch(task: &'static TaskControl, spec: &FetchSpec<'_>, routes: Vec<Route>) -> Result<PathBuf, String> {
    if let Some(parent) = spec.target.parent() {
        fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    let partial = spec.target.with_extension("partial");
    let meta = meta_path(&partial);
    let lock = OpenOptions::new().create(true).truncate(false).read(true).write(true)
        .open(partial.with_extension("partial.lock")).map_err(|e| format!("无法打开下载锁：{e}"))?;
    lock.try_lock().map_err(|_| "该文件正在另一个窗口中下载，请稍后重试")?;

    let target_owned = spec.target.to_path_buf();
    let partial_owned = partial.clone();
    let meta_owned = meta.clone();
    let expected_size = spec.expected_size;
    let expected_sha = spec.expected_sha256.to_string();
    let require_mz = spec.require_mz_magic;
    let label = spec.label.to_string();
    let user_agent = spec.user_agent.to_string();
    let cancel_msg = spec.cancel_msg.to_string();
    let origin_url = spec.origin_url.to_string();

    tauri::async_runtime::block_on(async move {
        task.progress(&format!("{label} · 正在测速选择最快线路…"), 0, expected_size);
        let ordered = match race_routes(task, &cancel_msg, &routes, expected_size, &user_agent).await {
            Ok(list) => list,
            Err(err) if err.starts_with("HTTP 404") => {
                return Err(format!(
                    "远程资源不存在（HTTP 404）：{origin_url}。该版本的资源链接可能已失效，请升级到最新版本，或手动导入对应的离线压缩包。"
                ));
            }
            Err(err) => return Err(err),
        };

        let total_routes = ordered.len();
        let mut last_error = String::new();
        let mut not_found_count = 0usize;

        // Collect top fast Range-capable mirrors for multi-mirror chunk striping
        // (when not pinned to a single explicit user proxy).
        let ranged_mirrors: Vec<Route> = ordered
            .iter()
            .filter(|&&(idx, sr)| sr && !routes[idx].explicit_proxy)
            .take(3)
            .map(|&(idx, _)| routes[idx].clone())
            .collect();

        for (pos, (route_idx, supports_range)) in ordered.into_iter().enumerate() {
            task.cancelled(&cancel_msg)?;
            let route = routes[route_idx].clone();
            let use_ranged = supports_range && expected_size >= MIN_RANGED_SIZE;
            let use_multi_mirror = pos == 0 && use_ranged && !route.explicit_proxy && ranged_mirrors.len() >= 2;
            let route_pool = if use_multi_mirror { ranged_mirrors.clone() } else { vec![route.clone()] };
            let route_label = if use_multi_mirror {
                format!("{label} · {} 镜像联合加速", route_pool.len())
            } else {
                format!("{label} · 线路 {}/{total_routes}（{}）", pos + 1, route.label)
            };

            let step_result = if use_ranged {
                match download_ranged(
                    task,
                    partial_owned.clone(),
                    meta_owned.clone(),
                    route_pool,
                    spec,
                    route_label.clone(),
                ).await {
                    Ok(()) => Ok(()),
                    Err(err) if err.contains("不支持分片") => {
                        let _ = fs::remove_file(&meta_owned);
                        download_stream(
                            task,
                            partial_owned.clone(),
                            route.clone(),
                            expected_size,
                            route_label.clone(),
                            user_agent.clone(),
                            cancel_msg.clone(),
                        ).await
                    }
                    Err(err) => Err(err),
                }
            } else {
                let _ = fs::remove_file(&meta_owned);
                download_stream(
                    task,
                    partial_owned.clone(),
                    route.clone(),
                    expected_size,
                    route_label.clone(),
                    user_agent.clone(),
                    cancel_msg.clone(),
                ).await
            };

            match step_result {
                Ok(()) => {
                    task.progress(&format!("{label} · 正在校验完整性…"), expected_size, expected_size);
                    match verify_file(&partial_owned, expected_size, &expected_sha, require_mz, task, &cancel_msg) {
                        Ok(()) => {
                            task.cancelled(&cancel_msg)?;
                            fs::rename(&partial_owned, &target_owned).map_err(|e| e.to_string())?;
                            let _ = fs::remove_file(&meta_owned);
                            if !use_multi_mirror {
                                *LAST_GOOD_ROUTE.lock().unwrap() = Some(route.key);
                            }
                            return Ok(target_owned);
                        }
                        Err(err) => {
                            task.cancelled(&cancel_msg)?;
                            // Corrupted partial: wipe so next route starts clean.
                            let _ = fs::remove_file(&partial_owned);
                            let _ = fs::remove_file(&meta_owned);
                            last_error = format!("{}：{err}", route.label);
                        }
                    }
                }
                Err(err) => {
                    task.cancelled(&cancel_msg)?;
                    if err.starts_with("HTTP 404") {
                        not_found_count += 1;
                        if (!use_multi_mirror && route.is_origin) || not_found_count >= total_routes {
                            return Err(format!(
                                "远程资源不存在（HTTP 404）：{origin_url}。该版本的资源链接可能已失效，请升级到最新版本，或手动导入对应的离线压缩包。"
                            ));
                        }
                    }
                    last_error = format!("{}：{err}", route.label);
                }
            }
        }
        Err(format!("所有下载线路均失败，请检查代理或镜像。{last_error}"))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn local_range_server(
        fill: u8,
        stall: Option<(std::sync::mpsc::Sender<()>, std::sync::mpsc::Receiver<()>)>,
    ) -> (String, std::thread::JoinHandle<()>) {
        use std::io::{BufRead, BufReader};
        use std::net::TcpListener;
        let socket = TcpListener::bind("127.0.0.1:0").unwrap();
        socket.set_nonblocking(true).unwrap();
        let url = format!("http://{}/synthetic.zip", socket.local_addr().unwrap());
        let thread = std::thread::spawn(move || {
            let mut clients = vec![];
            let start = Instant::now();
            while clients.len() < 2 {
                assert!(start.elapsed() < Duration::from_secs(8), "no range requests");
                let Ok((mut conn, _)) = socket.accept() else {
                    std::thread::sleep(Duration::from_millis(5));
                    continue;
                };
                conn.set_nonblocking(false).unwrap();
                conn.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
                let req: Vec<_> = BufReader::new(&conn).lines().map_while(Result::ok)
                    .take_while(|s| !s.is_empty()).map(|s| s.to_ascii_lowercase()).collect();
                if req[0].starts_with("head") {
                    conn.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 2097152\r\nAccept-Ranges: bytes\r\nConnection: close\r\n\r\n").unwrap();
                } else {
                    let range = req.iter().find_map(|line| line.strip_prefix("range: bytes=")).unwrap();
                    write!(conn, "HTTP/1.1 206 Partial Content\r\nContent-Length: 1048576\r\nContent-Range: bytes {range}/2097152\r\nConnection: close\r\n\r\n").unwrap();
                    conn.write_all(&[fill; 256]).unwrap();
                    clients.push(conn);
                }
            }
            if let Some((ready, release)) = stall {
                ready.send(()).unwrap();
                release.recv_timeout(Duration::from_secs(8)).unwrap();
            }
            for mut conn in clients {
                let _ = conn.write_all(&vec![fill; 1048576 - 256]);
            }
        });
        (url, thread)
    }

    static LOCAL_DOWNLOAD: TaskControl = TaskControl::new();

    fn run_fixture(target: &Path, url: &str, fill: u8) -> Result<PathBuf, String> {
        let expected = format!("{:x}", Sha256::digest(vec![fill; 2097152]));
        let route = Route { url: url.into(), proxy: "".into(), direct: true, label: "test".into(),
                            key: "loopback".into(), is_origin: true, explicit_proxy: false };
        let spec = FetchSpec {
            target, expected_size: 2097152, expected_sha256: &expected,
            require_mz_magic: false, label: "test", user_agent: "local", cancel_msg: "cancelled", origin_url: url,
        };
        LOCAL_DOWNLOAD.run("busy", "started", 0, "done", || fetch(&LOCAL_DOWNLOAD, &spec, vec![route]))
    }

    #[test]
    fn cancellation_drains_slow_writers_before_same_target_retry() {
        let dir = std::env::temp_dir().join(format!("cacer-range-{}-{}", std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        fs::create_dir(&dir).unwrap();
        let target = dir.join("file.zip");
        fs::write(&target, "original").unwrap();
        let (ready, waiting) = std::sync::mpsc::channel();
        let (release, stalled) = std::sync::mpsc::channel();
        let (url, old_server) = local_range_server(b'A', Some((ready, stalled)));
        let old_path = target.clone();
        let old = std::thread::spawn(move || run_fixture(&old_path, &url, b'A'));
        waiting.recv_timeout(Duration::from_secs(8)).unwrap();
        let second = OpenOptions::new().read(true).write(true).open(dir.join("file.partial.lock")).unwrap();
        assert!(second.try_lock().is_err());
        LOCAL_DOWNLOAD.cancel();
        assert_eq!(old.join().unwrap().unwrap_err(), "cancelled");
        assert_eq!(fs::read(&target).unwrap(), b"original");
        assert!(second.try_lock().is_ok());
        drop(second);
        let (url, server) = local_range_server(b'B', None);
        assert_eq!(run_fixture(&target, &url, b'B').unwrap(), target);
        server.join().unwrap();
        release.send(()).unwrap();
        old_server.join().unwrap();
        assert_eq!(fs::read(&target).unwrap(), vec![b'B'; 2097152]);
        assert_eq!(LOCAL_DOWNLOAD.status().message, "done");
        assert!(!dir.join("file.partial.meta").exists());
        assert!(!dir.join("file.partial").exists());
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn chunk_plan_covers_exact_file_size() {
        let chunks = plan_chunks(5 * 1024 * 1024 + 123, 2 * 1024 * 1024);
        assert_eq!(chunks.len(), 3);
        assert_eq!(chunks[0], (0, 0, 2 * 1024 * 1024 - 1));
        assert_eq!(chunks[1], (1, 2 * 1024 * 1024, 4 * 1024 * 1024 - 1));
        assert_eq!(chunks[2], (2, 4 * 1024 * 1024, 5 * 1024 * 1024 + 122));
    }

    #[test]
    fn chunk_resume_state_validates_size_and_sha256() {
        let base = std::env::temp_dir().join(format!("cacer-dl-resume-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        fs::create_dir_all(&base).unwrap();
        let partial = base.join("pack.partial");
        let meta = meta_path(&partial);
        fs::write(&partial, vec![0u8; 4096]).unwrap();

        let done = BTreeSet::from([0usize, 2usize]);
        save_resume_done(&meta, 4096, "abc123", 1024, &done);

        assert_eq!(load_resume_done(&partial, &meta, 4096, "abc123", 1024, 4), done);
        assert!(load_resume_done(&partial, &meta, 4096, "different", 1024, 4).is_empty());
        assert!(load_resume_done(&partial, &meta, 8192, "abc123", 1024, 8).is_empty());
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn route_ranking_prefers_explicit_proxy_then_last_good_then_range_and_latency() {
        let mk = |key: &str, explicit: bool| Route {
            url: format!("https://{key}/file.zip"),
            proxy: String::new(),
            direct: true,
            label: key.into(),
            key: key.into(),
            is_origin: false,
            explicit_proxy: explicit,
        };
        let routes = vec![
            mk("slow-mirror", false),
            mk("fast-no-range", false),
            mk("fast-range", false),
            mk("last-good", false),
            mk("user-proxy", true),
        ];
        let outcomes = vec![
            ProbeOutcome { index: 0, ok: true, not_found: false, supports_range: true, latency_ms: 400 },
            ProbeOutcome { index: 1, ok: true, not_found: false, supports_range: false, latency_ms: 50 },
            ProbeOutcome { index: 2, ok: true, not_found: false, supports_range: true, latency_ms: 120 },
            ProbeOutcome { index: 3, ok: true, not_found: false, supports_range: true, latency_ms: 200 },
            ProbeOutcome { index: 4, ok: true, not_found: false, supports_range: true, latency_ms: 300 },
        ];
        let ranked = rank_probed_routes(&routes, &outcomes, Some("last-good"));
        let order: Vec<usize> = ranked.into_iter().map(|(i, _)| i).collect();
        assert_eq!(order, vec![4, 3, 2, 0, 1]);
    }
}
