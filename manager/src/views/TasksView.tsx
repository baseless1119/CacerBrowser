import { useRef, useState, type ReactNode } from "react";
import { Check, CircleAlert, Clock3, ListChecks } from "lucide-react";
import type { Identity, RuntimeStatus, UpdateInfo, UpdateStatus } from "../api";
import { formatSize } from "../constants";
import { displayName } from "./EnvironmentsView";

type Phase = "working" | "done" | "failed" | "cancelled";
interface Task {
  id: number;
  title: string;
  phase: Phase;
  detail: string;
  time: string;
}

export function useTasks() {
  const [tasks, setTasks] = useState<Task[]>([]);
  const seq = useRef(0);
  function start(title: string) {
    const id = ++seq.current;
    const entry: Task = { id, title, phase: "working", detail: "", time: new Date().toLocaleTimeString() };
    setTasks((old) => [entry, ...old.filter((row, index) => index < 49 || row.phase === "working")]);
    return (phase: Phase, detail = "") => {
      const time = new Date().toLocaleTimeString();
      setTasks((old) => old.map((row) => row.id === id ? { ...row, phase, detail, time } : row));
    };
  }
  return { tasks, start };
}

const status = { working: "进行中", done: "已完成", failed: "未完成", cancelled: "已取消" };

function Progress({ state }: { state: RuntimeStatus | UpdateStatus }) {
  return <div className="work-line">
    <div className="work-label">
      <strong>{state.message}</strong>
      {state.total > 0 && <span>{formatSize(state.downloaded)} / {formatSize(state.total)}</span>}
      <progress max={state.total || 1} value={state.total ? state.downloaded : undefined} />
    </div>
  </div>;
}

export default function TasksView(props: {
  tasks: Task[];
  runtime: RuntimeStatus | null;
  downloading: UpdateStatus | null;
  pending: UpdateInfo | null;
  blocking: Identity[];
  verified: boolean;
  busy: boolean;
  installing: boolean;
  error: string;
  onStop: () => void;
  onInstall: () => void;
  onRetry: () => void;
  onCancel: () => void;
  onRefresh: () => void;
  onLater: () => void;
  children?: ReactNode;
}) {
  const waiting = props.blocking.length > 0;
  return (
    <>
      <div className="page-heading">
        <h1>任务</h1>
        <span className="result-count">保留本次使用的最近 50 条任务</span>
      </div>
      {props.pending && (
        <section className="panel panel-pad task-update">
          <h3 className="block-title">Cacer v{props.pending.latest} · {props.installing ? "正在提交安装" : !props.verified ? "等待核对状态" : waiting ? "等待浏览器退出" : props.busy ? "等待其他任务完成" : "可安装"}</h3>
          <p>已校验{props.pending.kind === "patch" ? "增量更新包" : "完整安装包"}（{formatSize(props.pending.size)}）。安装前会再次检查运行状态。</p>
          {waiting && <p className="task-blockers">仍在使用中（{props.blocking.length}）&nbsp; {props.blocking.map(displayName).join("、")}</p>}
          {props.error && <p role="alert" className="danger-text">{props.error}</p>}
          <div className="settings-actions">
            {!props.verified
              ? <button className="secondary" onClick={props.onRefresh}>重新核对</button>
              : waiting && <button className="secondary" disabled={props.busy} onClick={props.onStop}>{props.error ? "重试停止" : "停止这些环境"}</button>}
            <button className="primary" disabled={!props.verified || waiting || props.busy || props.installing} onClick={props.onInstall}>
              {props.installing ? "正在提交…" : props.pending.kind === "patch" ? "确认安装并重启" : "退出并启动安装程序"}
            </button>
            <button className="secondary" disabled={props.installing} onClick={props.onLater}>稍后安装</button>
            {props.error && <button className="secondary" disabled={props.busy} onClick={props.onRetry}>重新检查更新包</button>}
          </div>
        </section>
      )}
      {props.children}
      <section className="panel">
        {props.runtime && <Progress state={props.runtime} />}
        {props.downloading && <>
          <Progress state={props.downloading} />
          <div className="work-info"><button className="secondary" onClick={props.onCancel}>取消更新下载</button></div>
        </>}
        {props.tasks.length === 0 && !props.pending && !props.runtime && !props.downloading &&
          <div className="empty"><div className="empty-mark"><ListChecks size={26} /></div>
            <h3>暂无任务</h3><p>准备资源、备份、恢复和更新的进度会显示在这里。</p>
          </div>}
        {props.tasks.map((row) => (
          <div className={`work-line task-${row.phase}`} key={row.id}>
            {row.phase === "done" ? <Check size={17} /> : row.phase === "failed" ? <CircleAlert size={17} /> : <Clock3 size={17} />}
            <div className="work-label">
              <strong>{row.title}</strong>
              {row.detail && <span>{row.detail}</span>}
            </div>
            <div className="task-time"><strong>{status[row.phase]}</strong><time>{row.time}</time></div>
          </div>
        ))}
      </section>
    </>
  );
}
