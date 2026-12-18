import type { CSSProperties } from 'react';

/**
 * Shared inline render hints for the wick pages. The UI ships zero CSS files, so these
 * stand in for utility classes; interaction states come from Mantine components and its
 * global `mantine-focus-auto` / `mantine-active` classes.
 */

/** Fixed-width digits so live numbers never jitter their column. */
export const NUM: CSSProperties = { fontVariantNumeric: 'tabular-nums' };

function supportsContentVisibility(): boolean {
  return typeof CSS !== 'undefined' && typeof CSS.supports === 'function'
    ? CSS.supports('content-visibility', 'auto')
    : false;
}

/**
 * Below-the-fold region: skip layout and paint while offscreen, or at least isolate it
 * where content-visibility is unsupported. Never apply to an element that contains an
 * ECharts canvas; offscreen skipping can report a zero size to its ResizeObserver.
 */
export const DEFERRED: CSSProperties = supportsContentVisibility()
  ? { contentVisibility: 'auto', containIntrinsicSize: 'auto 480px' }
  : { contain: 'layout style paint' };
