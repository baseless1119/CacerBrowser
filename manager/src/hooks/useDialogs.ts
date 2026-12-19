import { useCallback, useRef, useState } from "react";
import { cleanError } from "../constants";
import type { ConfirmOptions, ConfirmResult, DialogTone, MessageOptions, PromptOptions, ToastItem } from "../Dialog";

type DialogEntry = { id: number } & (
  | { kind: "message"; options: MessageOptions; resolve: () => void }
  | { kind: "confirm"; options: ConfirmOptions; resolve: (result: ConfirmResult) => void }
  | { kind: "prompt"; options: PromptOptions; resolve: (values: Record<string, string> | null) => void }
);

export function useDialogs() {
  // A late failure in a background task must never replace an unanswered dialog.
  const [queue, setQueue] = useState<DialogEntry[]>([]);
  const nextId = useRef(0);
  const current = queue[0];
  const messageModal = current?.kind === "message" ? current : null;
  const confirmModal = current?.kind === "confirm" ? current : null;
  const promptModal = current?.kind === "prompt" ? current : null;
  const dismiss = (id: number) => setQueue((old) => old.filter((entry) => entry.id !== id));
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const toastSeq = useRef(0);
  const lastPollError = useRef<{ text: string; at: number }>({ text: "", at: 0 });

  const showToast = useCallback((text: string, tone: DialogTone = "success") => {
    const id = ++toastSeq.current;
    setToasts((prev) => [...prev.slice(-3), { id, tone, text }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((item) => item.id !== id));
    }, 3400);
  }, []);

  /// Deduplicate repeated background polling errors (at most once per 15s for identical text).
  const showThrottledError = useCallback((err: unknown) => {
    const text = cleanError(err);
    const now = Date.now();
    if (lastPollError.current.text === text && now - lastPollError.current.at < 15000) return;
    lastPollError.current = { text, at: now };
    showToast(text, "error");
  }, [showToast]);

  const dismissToast = useCallback((id: number) => {
    setToasts((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const showMessage = useCallback((options: MessageOptions): Promise<void> => {
    const id = ++nextId.current;
    return new Promise((resolve) => setQueue((old) => [...old, { kind: "message", id, options, resolve }]));
  }, []);

  const showError = useCallback((err: unknown, title = "操作失败") => {
    void showMessage({ tone: "error", title, message: cleanError(err) });
  }, [showMessage]);

  const showConfirm = useCallback((options: ConfirmOptions): Promise<ConfirmResult> => {
    const id = ++nextId.current;
    return new Promise((resolve) => setQueue((old) => [...old, { kind: "confirm", id, options, resolve }]));
  }, []);

  const showPrompt = useCallback((options: PromptOptions): Promise<Record<string, string> | null> => {
    const id = ++nextId.current;
    return new Promise((resolve) => setQueue((old) => [...old, { kind: "prompt", id, options, resolve }]));
  }, []);

  return {
    messageModal,
    confirmModal,
    promptModal,
    toasts,
    showToast,
    showThrottledError,
    dismissToast,
    showMessage,
    showError,
    showConfirm,
    showPrompt,
    closeMessage: () => {
      if (!messageModal) return;
      const { resolve } = messageModal;
      dismiss(messageModal.id);
      resolve();
    },
    resolveConfirm: (result: ConfirmResult) => {
      if (!confirmModal) return;
      const { resolve } = confirmModal;
      dismiss(confirmModal.id);
      resolve(result);
    },
    resolvePrompt: (values: Record<string, string> | null) => {
      if (!promptModal) return;
      const { resolve } = promptModal;
      dismiss(promptModal.id);
      resolve(values);
    },
  };
}
