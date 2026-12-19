import { useCallback, useEffect, useRef, useState } from "react";
import { launchHistory, type HistoryItem, type Identity } from "../api";
import { cleanError, EVENT_LABEL } from "../constants";
import { ClockIcon } from "../components/Icons";

const hints: Record<string, string> = {
  failed: "检查本地服务和环境配置后重试",
  interrupted: "检查窗口是否仍在运行",
  network_failed: "检查该环境的网络设置",
  extension_failed: "检查扩展中心和文件占用情况",
  timeout: "请先核对窗口状态，避免重复启动",
};

function tone(event: string) {
  if (event === "ready") return "online";
  if (event === "requested" || event === "timeout") return "starting";
  return hints[event] ? "failed" : "offline";
}

export default function HistoryView({ ready, identities }: { ready: boolean; identities: Identity[] }) {
  const [items, setItems] = useState<HistoryItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const sequence = useRef(0);
  const load = useCallback(async () => {
    const request = ++sequence.current;
    setLoading(true);
    try {
      const result = await launchHistory(80);
      if (sequence.current === request) {
        setItems(result.items);
        setError("");
      }
    } catch (e) {
      if (sequence.current === request) setError(cleanError(e));
    } finally {
      if (sequence.current === request) setLoading(false);
    }
  }, []);
  const activity = identities.filter((it) => it.running || it.last_failure)
    .map((it) => [it.id, it.status, it.last_failure].join("/")).join("|");
  useEffect(() => {
    if (ready) void load();
    return () => { sequence.current++; };
  }, [activity, ready, load]);

  return (
    <>
      <div className="page-heading">
        <h1>启动记录</h1>
        <button className="secondary" onClick={load} disabled={loading || !ready}>刷新</button>
      </div>
      <section className="panel history-panel" aria-label="最近的启动与关闭记录">
        {error && <div className="dl-error" role="alert">{error} 请刷新重试。</div>}
        {!ready || !items.length ? (
          <div className="empty">
            <div className="empty-mark"><ClockIcon size={28} /></div>
            <h3>{!ready ? "本地服务尚未就绪" : loading ? "正在读取启动记录…" : error ? "暂时无法读取记录" : "暂无启动记录"}</h3>
            {ready && !loading && !error && <p>提交启动请求、窗口就绪和关闭会分别记录。</p>}
          </div>
        ) : (
          <table className="history-table">
            <thead><tr><th>时间</th><th>环境</th><th>事件</th><th>网络</th></tr></thead>
            <tbody>{items.map((item, index) => (
              <tr key={index}>
                <td>{item.at.split(" ")[0]}<small>{item.at.split(" ")[1]}</small></td>
                <td><strong>{item.name || item.id}</strong><small>{item.id.slice(-6)}</small></td>
                <td>
                  <span className={"status " + tone(item.event)}><i />{EVENT_LABEL[item.event] ?? "其他事件"}</span>
                  {hints[item.event] && <small>{hints[item.event]}</small>}
                </td>
                <td>{item.network && !/[@]|:\/\//.test(item.network) ? item.network : item.network ? "手动代理" : "—"}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </section>
    </>
  );
}
