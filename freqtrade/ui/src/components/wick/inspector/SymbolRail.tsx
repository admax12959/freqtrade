import { memo, useRef, type KeyboardEvent } from 'react';
import { Box, Button, Group, Progress, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import { BUDGET_WARN_RATIO, budgetRatio } from '@/core/wick/selectors';
import { useWickBudgetLimit, useWickFrame } from '@/store/wickSelectors';
import { NUM } from '../renderHints';
import { fmtPrice } from '../format';
import { FSM_COLOR } from './fsmColor';

export interface SymbolRailProps {
  symbols: string[];
  selected: string | null;
  onSelect: (symbol: string) => void;
}

/**
 * Symbol list. The rail itself renders only when the symbol set or the selection changes;
 * each row subscribes to its own frame, so a tick on one symbol repaints one row.
 * ArrowUp / ArrowDown move selection and focus together while focus is inside the rail.
 */
export function SymbolRail({ symbols, selected, onSelect }: SymbolRailProps) {
  const { t } = useTranslation('wick');
  const listRef = useRef<HTMLDivElement | null>(null);

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    if (symbols.length === 0) return;
    e.preventDefault();
    const idx = selected ? symbols.indexOf(selected) : -1;
    const step = e.key === 'ArrowDown' ? 1 : -1;
    const next = symbols[(idx + step + symbols.length) % symbols.length];
    onSelect(next);
    const rows = listRef.current?.querySelectorAll<HTMLElement>('[data-symbol]') ?? [];
    Array.from(rows)
      .find((el) => el.dataset.symbol === next)
      ?.focus();
  };

  return (
    <Stack
      gap={4}
      w={200}
      style={{ flexShrink: 0, position: 'sticky', top: 'var(--mantine-spacing-md)' }}
    >
      <Stack
        gap={2}
        ref={listRef}
        onKeyDown={onKeyDown}
        role="group"
        aria-label={t('inspector.rail.label')}
        data-testid="wick-rail"
      >
        {symbols.map((s, i) => (
          <SymbolRailItem
            key={s}
            symbol={s}
            index={i}
            selected={selected === s}
            onSelect={onSelect}
          />
        ))}
      </Stack>
      <Text size="xs" c="dimmed" px="xs" mt="xs" lh={1.5}>
        {t('inspector.rail.hint')}
      </Text>
    </Stack>
  );
}

interface SymbolRailItemProps {
  symbol: string;
  index: number;
  selected: boolean;
  onSelect: (symbol: string) => void;
}

const SymbolRailItem = memo(function SymbolRailItem({
  symbol,
  index,
  selected,
  onSelect,
}: SymbolRailItemProps) {
  const { t } = useTranslation('wick');
  const frame = useWickFrame(symbol);
  const budgetLimit = useWickBudgetLimit();
  if (!frame) return null;
  const ratio = budgetRatio(frame.budget_used, budgetLimit);
  const active = frame.fsm_state !== 'IDLE';
  return (
    <Button
      variant={selected ? 'light' : 'subtle'}
      color={selected ? undefined : 'gray'}
      fullWidth
      h="auto"
      px="xs"
      py={6}
      justify="flex-start"
      styles={RAIL_BUTTON_STYLES}
      onClick={() => onSelect(symbol)}
      aria-pressed={selected}
      tabIndex={selected ? 0 : -1}
      data-testid={`wick-rail-${symbol}`}
      data-symbol={symbol}
      data-active={active}
    >
      <Group wrap="nowrap" gap={8} align="flex-start" c="var(--mantine-color-text)">
        <Text component="span" w={10} size="xs" c="dimmed" mt={2} style={NUM} aria-hidden>
          {index < 9 ? index + 1 : ''}
        </Text>
        <Box component="span" style={{ flex: 1, minWidth: 0, display: 'block' }}>
          <Group component="span" justify="space-between" wrap="nowrap" gap="xs">
            <Text component="span" size="sm" fw={600}>
              {symbol}
            </Text>
            <Text component="span" size="sm" fw={400} style={NUM}>
              {fmtPrice(frame.price)}
            </Text>
          </Group>
          <Text component="span" display="block" size="xs" fw={400} c={FSM_COLOR[frame.fsm_state]}>
            {t(`enums.fsm.${frame.fsm_state}`)}
          </Text>
          {frame.budget_used > 0 ? (
            <Progress
              component="span"
              display="block"
              mt={4}
              value={Math.min(100, ratio * 100)}
              size={3}
              color={ratio >= BUDGET_WARN_RATIO ? 'red' : 'gray'}
              aria-label={t('inspector.budget.title')}
            />
          ) : null}
        </Box>
      </Group>
    </Button>
  );
});

/** Let a Mantine Button host a two-line row while keeping its hover, focus and press states. */
const RAIL_BUTTON_STYLES = {
  inner: { display: 'block' },
  label: { display: 'block', whiteSpace: 'normal', height: 'auto', overflow: 'visible', textAlign: 'left' },
} as const;
