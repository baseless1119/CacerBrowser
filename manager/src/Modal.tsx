import { useEffect, useRef, type ReactNode } from "react";

export default function Modal(props: {
  title: string;
  onClose: () => void;
  closeDisabled?: boolean;
  backdropClose?: boolean;
  children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const pointerDownOnBackdrop = useRef(false);
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);

  return (
    <dialog
      ref={dialog}
      className="overlay"
      aria-label={props.title}
      style={{ border: 0, margin: 0, width: "100%", height: "100%", maxWidth: "none", maxHeight: "none", boxSizing: "border-box", color: "inherit" }}
      onCancel={(event) => { event.preventDefault(); if (!props.closeDisabled) props.onClose(); }}
      onPointerDown={(event) => { pointerDownOnBackdrop.current = event.target === event.currentTarget; }}
      onClick={(event) => {
        if (pointerDownOnBackdrop.current && event.target === event.currentTarget && props.backdropClose !== false && !props.closeDisabled) {
          props.onClose();
        }
        pointerDownOnBackdrop.current = false;
      }}
    >
      <div className="modal">
        <div className="modal-head">
          <h2>{props.title}</h2>
          <button type="button" className="icon-button" disabled={props.closeDisabled} onClick={props.onClose} aria-label="关闭">×</button>
        </div>
        <div className="modal-scroll">
          {props.children}
        </div>
      </div>
    </dialog>
  );
}
