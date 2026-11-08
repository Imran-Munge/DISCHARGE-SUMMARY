"use client";

import React, { useCallback, useEffect, useState, type ReactNode } from "react";
import { Icon } from "./Icon";

type ToastKind = "success" | "error" | "info";

interface Toast {
  id: string;
  message: string;
  kind: ToastKind;
  timestamp: number;
}

interface ToastContextValue {
  toasts: Toast[];
  addToast: (message: string, kind?: ToastKind) => void;
  removeToast: (id: string) => void;
}

const ToastContext = React.createContext<ToastContextValue | null>(null);

export function useToast() {
  const context = React.useContext(ToastContext);
  if (!context) {
    throw new Error("useToast must be used within a ToastProvider");
  }
  return context;
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);

  const addToast = useCallback((message: string, kind: ToastKind = "success") => {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;
    setToasts((current) => [...current, { id, message, kind, timestamp: Date.now() }]);
  }, []);

  const removeToast = useCallback((id: string) => {
    setToasts((current) => current.filter((toast) => toast.id !== id));
  }, []);

  return (
    <ToastContext.Provider value={{ toasts, addToast, removeToast }}>
      {children}
      <ToastContainer toasts={toasts} onRemove={removeToast} />
    </ToastContext.Provider>
  );
}

function ToastContainer({ toasts, onRemove }: { toasts: Toast[]; onRemove: (id: string) => void }) {
  if (toasts.length === 0) return null;

  return (
    <div className="toast-container" role="region" aria-label="Notifications" aria-live="polite">
      {toasts.map((toast) => (
        <ToastItem key={toast.id} toast={toast} onRemove={onRemove} />
      ))}
    </div>
  );
}

function ToastItem({ toast, onRemove }: { toast: Toast; onRemove: (id: string) => void }) {
  const [visible, setVisible] = useState(true);
  const [exiting, setExiting] = useState(false);

  useEffect(() => {
    const timer = setTimeout(() => {
      setExiting(true);
      setTimeout(() => {
        setVisible(false);
        onRemove(toast.id);
      }, 200);
    }, 3000);

    return () => clearTimeout(timer);
  }, [toast.id, onRemove]);

  if (!visible) return null;

  const iconName = toast.kind === "success" ? "check" : toast.kind === "error" ? "shield-alert" : "info";

  return (
    <div
      className={`toast toast-${toast.kind} ${exiting ? "toast-exiting" : ""}`}
      role="status"
      aria-live="polite"
    >
      <Icon name={iconName} size={18} className="toast-icon" />
      <span className="toast-message">{toast.message}</span>
      <button
        className="toast-dismiss"
        type="button"
        aria-label="Dismiss"
        onClick={() => {
          setExiting(true);
          setTimeout(() => {
            setVisible(false);
            onRemove(toast.id);
          }, 200);
        }}
      >
        <Icon name="x" size={14} />
      </button>
    </div>
  );
}