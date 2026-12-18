import { memo } from 'react';
import { Group, Progress, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickPortfolioBudget } from '@/core/api/wickTypes';
import { BUDGET_WARN_RATIO, budgetRatio } from '@/core/wick/selectors';
import { fmtPrice } from '../format';

export const BudgetBar = memo(function BudgetBar({ budget }: { budget: WickPortfolioBudget }) {
  const { t } = useTranslation('wick');
  const used = budget.position + budget.resting + budget.pending_approval;
  const warn = budgetRatio(used, budget.limit) >= BUDGET_WARN_RATIO;
  const pct = (v: number) => (budget.limit > 0 ? Math.min(100, (v / budget.limit) * 100) : 0);
  return (
    <Stack gap={4} data-testid="wick-budget" data-warn={warn}>
      <Group justify="space-between">
        <Text size="sm" fw={600}>
          {t('inspector.budget.title')}
        </Text>
        <Text size="sm" c={warn ? 'red' : 'dimmed'}>
          {t('inspector.budget.value', { used: fmtPrice(used), limit: fmtPrice(budget.limit) })}
        </Text>
      </Group>
      <Progress.Root size="md">
        <Progress.Section value={pct(budget.position)} color={warn ? 'red.7' : 'teal.7'} />
        <Progress.Section value={pct(budget.resting)} color={warn ? 'red.5' : 'blue.6'} />
        <Progress.Section value={pct(budget.pending_approval)} color={warn ? 'red.3' : 'yellow.6'} />
      </Progress.Root>
      <Group gap="md">
        <Text size="xs" c="dimmed">
          {t('inspector.budget.position')} {fmtPrice(budget.position)}
        </Text>
        <Text size="xs" c="dimmed">
          {t('inspector.budget.resting')} {fmtPrice(budget.resting)}
        </Text>
        <Text size="xs" c="dimmed">
          {t('inspector.budget.pending')} {fmtPrice(budget.pending_approval)}
        </Text>
      </Group>
    </Stack>
  );
});
