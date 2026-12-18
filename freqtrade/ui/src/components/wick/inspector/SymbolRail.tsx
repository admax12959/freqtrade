import { Box, Progress, Stack, Text, UnstyledButton, Group } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickStateFrame } from '@/core/api/wickTypes';
import { BUDGET_WARN_RATIO, budgetRatio } from '@/core/wick/selectors';
import { fmtPrice } from '../format';
import { FSM_COLOR } from './fsmColor';

export interface SymbolRailProps {
  symbols: WickStateFrame[];
  selected: string | null;
  budgetLimit: number;
  onSelect: (symbol: string) => void;
}

export function SymbolRail({ symbols, selected, budgetLimit, onSelect }: SymbolRailProps) {
  const { t } = useTranslation('wick');
  return (
    <Stack gap={2} w={190} style={{ flexShrink: 0 }} data-testid="wick-rail">
      {symbols.map((s) => {
        const ratio = budgetRatio(s.budget_used, budgetLimit);
        const active = s.fsm_state !== 'IDLE';
        return (
          <UnstyledButton
            key={s.symbol}
            onClick={() => onSelect(s.symbol)}
            aria-pressed={selected === s.symbol}
            data-testid={`wick-rail-${s.symbol}`}
            data-active={active}
            px="xs"
            py={6}
            style={{
              borderLeft: `3px solid ${active ? 'var(--mantine-color-blue-6)' : 'transparent'}`,
              background: selected === s.symbol ? 'var(--mantine-color-default-hover)' : undefined,
              borderRadius: 4,
            }}
          >
            <Group justify="space-between" wrap="nowrap" gap="xs">
              <Text size="sm" fw={600}>
                {s.symbol}
              </Text>
              <Text size="sm">{fmtPrice(s.price)}</Text>
            </Group>
            <Text size="xs" c={FSM_COLOR[s.fsm_state]}>
              {t(`enums.fsm.${s.fsm_state}`)}
            </Text>
            <Box mt={4}>
              <Progress
                value={Math.min(100, ratio * 100)}
                size={3}
                color={ratio >= BUDGET_WARN_RATIO ? 'red' : 'gray'}
                aria-label={t('inspector.budget.title')}
              />
            </Box>
          </UnstyledButton>
        );
      })}
    </Stack>
  );
}
