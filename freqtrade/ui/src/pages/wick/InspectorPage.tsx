import { useState } from 'react';
import { Button, Divider, Drawer, Group, Stack, Switch, Text } from '@mantine/core';
import { useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ApprovalPanel } from '@/components/wick/inspector/ApprovalPanel';
import { AttributionStrip } from '@/components/wick/inspector/AttributionStrip';
import { BudgetBar } from '@/components/wick/inspector/BudgetBar';
import { GateTable } from '@/components/wick/inspector/GateTable';
import { MarketBreadthGrid } from '@/components/wick/inspector/MarketBreadthGrid';
import { PriceChart } from '@/components/wick/inspector/PriceChart';
import { StateHeader } from '@/components/wick/inspector/StateHeader';
import { SymbolRail } from '@/components/wick/inspector/SymbolRail';
import { WickPlainSummary } from '@/components/wick/inspector/WickPlainSummary';
import { WickPriceRuler } from '@/components/wick/inspector/WickPriceRuler';
import { WickRadarStrip } from '@/components/wick/inspector/WickRadarStrip';
import { WickSpikeTape } from '@/components/wick/inspector/WickSpikeTape';
import { useWickApprovals } from '@/components/wick/inspector/useWickApprovals';
import { SnapshotView } from '@/components/wick/records/SnapshotView';
import { useNow } from '@/components/wick/useNow';
import { selectSymbolList } from '@/core/wick/selectors';
import { useBotStore } from '@/store/botStore';
import { useWickStore } from '@/store/wickStore';

const EMPTY_BUDGET = { limit: 0, pending_approval: 0, resting: 0, position: 0 };

export function InspectorPage() {
  const { t } = useTranslation('wick');
  const botId = useBotStore((s) => s.activeBotId);
  const stream = useWickStore((s) => s.stream);
  const [params, setParams] = useSearchParams();
  const [follow, setFollow] = useState(false);
  const [snapshotOpen, setSnapshotOpen] = useState(false);
  const now = useNow(1000);
  const approvals = useWickApprovals(botId);

  const symbols = selectSymbolList(stream);
  const requested = params.get('s');
  const mostActive = symbols.find((s) => s.fsm_state !== 'IDLE')?.symbol ?? null;
  const selected =
    follow && mostActive
      ? mostActive
      : symbols.find((s) => s.symbol === requested)?.symbol ?? symbols[0]?.symbol ?? null;
  const frame = symbols.find((s) => s.symbol === selected) ?? null;
  const budget = stream.hb?.portfolio_budget ?? EMPTY_BUDGET;
  const hasPending = approvals.pending.length > 0;

  if (!frame || !botId) {
    return (
      <Text c="dimmed" data-testid="wick-inspector-empty">
        {t('inspector.empty')}
      </Text>
    );
  }

  const approvalPanel = (
    <ApprovalPanel
      botId={botId}
      pending={approvals.pending}
      recent={approvals.recent}
      refresh={approvals.refresh}
    />
  );

  return (
    <Group align="flex-start" wrap="nowrap" gap="lg" data-testid="wick-inspector">
      <SymbolRail
        symbols={symbols}
        selected={selected}
        budgetLimit={budget.limit}
        onSelect={(symbol) => setParams({ s: symbol }, { replace: true })}
      />
      <Stack gap="md" style={{ flex: 1, minWidth: 0 }}>
        <Group justify="space-between" align="flex-start" wrap="nowrap">
          <StateHeader frame={frame} events={stream.events} nowMs={now} />
          <Group gap="md" wrap="nowrap">
            <Switch
              size="sm"
              label={t('inspector.follow')}
              checked={follow}
              onChange={(e) => setFollow(e.currentTarget.checked)}
            />
            <Button size="xs" variant="default" onClick={() => setSnapshotOpen(true)}>
              {t('inspector.snapshotButton')}
            </Button>
          </Group>
        </Group>
        {hasPending ? approvalPanel : null}
        <WickPlainSummary frame={frame} executionPolicy={stream.executionPolicy} />
        <WickRadarStrip frame={frame} />
        <WickPriceRuler frame={frame} />
        <PriceChart symbol={frame.symbol} fsmState={frame.fsm_state} events={stream.events} />
        <MarketBreadthGrid coins={stream.hb?.basket_coins ?? []} />
        <Divider />
        <WickSpikeTape events={stream.events} />
        <Divider />
        <Group align="flex-start" grow wrap="nowrap" gap="xl">
          <Stack gap="xs">
            <Text size="sm" fw={600}>
              {t('inspector.gate.title')}
            </Text>
            <GateTable frame={frame} />
          </Stack>
          <Stack gap="md">
            <AttributionStrip attribution={frame.attribution} />
            <BudgetBar budget={budget} />
          </Stack>
        </Group>
        {hasPending ? null : (
          <>
            <Divider />
            {approvalPanel}
          </>
        )}
      </Stack>
      <Drawer
        opened={snapshotOpen}
        onClose={() => setSnapshotOpen(false)}
        position="right"
        size="lg"
        title={t('inspector.snapshotTitle', { symbol: frame.symbol })}
      >
        <SnapshotView snapshot={frame as unknown as Record<string, unknown>} />
      </Drawer>
    </Group>
  );
}
