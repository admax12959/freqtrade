import type { WickFsmState } from '@/core/api/wickTypes';

/** Semantic only: risk-off red, working blue, holding teal, winding down yellow, idle dim. */
export const FSM_COLOR: Record<WickFsmState, string> = {
  IDLE: 'dimmed',
  QUOTING: 'blue',
  IN_POSITION: 'teal',
  TRAILING: 'teal',
  EXITING: 'yellow',
  COOLDOWN: 'dimmed',
  HALTED: 'red',
};
