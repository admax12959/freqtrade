import { useEffect, useRef } from 'react';

export interface WickHotkeyHandlers {
  next: () => void;
  prev: () => void;
  /** Zero-based symbol index. */
  jump: (index: number) => void;
  toggleFollow: () => void;
  openSnapshot: () => void;
}

/** True when a key press belongs to a text field or an editable region, never to the page. */
export function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
}

function modalOpen(): boolean {
  return document.querySelector('[role="dialog"][aria-modal="true"]') !== null;
}

/**
 * Page-level single-key shortcuts for the live monitor:
 * j / k next or previous symbol, 1-9 jump, f toggle follow, s open the snapshot.
 * Arrow keys are deliberately not bound here so they keep scrolling the page; the
 * symbol rail handles ArrowUp / ArrowDown itself while it has focus.
 * Ignored while typing, while a dialog is open, or with any modifier held.
 */
export function useWickHotkeys(handlers: WickHotkeyHandlers): void {
  const ref = useRef(handlers);
  ref.current = handlers;

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return;
      if (isTypingTarget(e.target) || modalOpen()) return;
      const h = ref.current;
      const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
      if (key === 'j') h.next();
      else if (key === 'k') h.prev();
      else if (key === 'f') h.toggleFollow();
      else if (key === 's') h.openSnapshot();
      else if (key >= '1' && key <= '9' && key.length === 1) h.jump(Number(key) - 1);
      else return;
      e.preventDefault();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);
}
