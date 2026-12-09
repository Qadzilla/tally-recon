"use client";

import { useEffect, useEffectEvent } from "react";

// Single-key shortcuts. They never fire while you are typing in a field, or when a
// modifier is held (so browser and OS shortcuts keep working).

export function isTyping(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

export function shortcutFor(e: Pick<KeyboardEvent, "key" | "metaKey" | "ctrlKey" | "altKey" | "target">): string | null {
  if (e.metaKey || e.ctrlKey || e.altKey || isTyping(e.target)) return null;
  return e.key;
}

export function useKeys(bindings: Record<string, (e: KeyboardEvent) => void>, enabled = true): void {
  const onKey = useEffectEvent((e: KeyboardEvent) => {
    const key = shortcutFor(e);
    const action = key === null ? undefined : bindings[key];
    if (action) {
      e.preventDefault();
      action(e);
    }
  });
  useEffect(() => {
    if (!enabled) return;
    const listener = (e: KeyboardEvent) => onKey(e);
    window.addEventListener("keydown", listener);
    return () => window.removeEventListener("keydown", listener);
  }, [enabled]);
}
