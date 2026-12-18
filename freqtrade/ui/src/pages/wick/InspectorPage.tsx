import { useCallback, useState } from 'react';
import { Button, Drawer, Group, SimpleGrid, Stack, Switch, Tabs, Text } from '@mantine/core';
import { useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ApprovalPanel } from '@/components/wick/inspector/ApprovalPanel';
import { AttributionStrip } from '@/components/wick/inspector/AttributionStrip';
import { BudgetBar } from '@/components/wick/inspector/BudgetBar';
import { GateTable } from '@/components/wick/inspector/GateTable';
import { MarketBreadthGrid } from '@/components/wick/inspector/MarketBreadthGrid';
import { PriceChart } from '@/components/wick/inspector/PriceChart';
import { StateHeader, StateTimeline } from '@/components/wick/inspector/StateHeader';
import { SymbolRail } from '@/components/wick/inspector/SymbolRail';
import { WickPlainSummary } from '@/components/wick/inspector/WickPlainSummary';
import { WickPriceRuler } from '@/components/wick/inspector/WickPriceRuler';
import { WickRadarStrip } from '@/components/wick/inspector/WickRadarStrip';
import { WickSpikeTape } from '@/components/wick/inspector/WickSpikeTape';
import { useWickApprovals } from '@/components/wick/inspector/useWickApprovals';
import { SnapshotView } from '@/components/wick/records/SnapshotView';
import { DEFERRED, NUM } from '@/components/wick/renderHints';
import type { WickExecutionPolicy } from '@/core/api/wickTypes';
import { useBotStore } from '@/store/botStore';
import {
  useFirstActiveSymbol,
  useWickBasket,
  useWickBudget,
  useWickExecutionPolicy,
  useWickFrame,
  useWickSymbolKeys,
} from '@/store/wickSelectors';
import { useWickStore } from '@/store/wickStore';
import { useWickHotkeys } from './useWickHotkeys';

const PANELS = ['spikes', 'market', 'details', 'approvals'] as const;
type PanelKey = (typeof PANELS)[number];

function isPanel(v: string | null): v is PanelKey {
  return v !== null && (PANELS as readonly string[]).includes(v);
}

/*
 * Render topology. The page renders only when the symbol set, the selection, the
 * selected symbol's state, follow mode or approvals change. Each live block below
 * subscribes to exactly the slice it shows, so a tick repaints those blocks alone and
 * the chart receives data without any React render at all.
 */

function LiveSummary({ symbol, policy }: { symbol: string; policy: WickExecutionPolicy | null }) {
  const frame = useWickFrame(symbol);
  return frame ? <WickPlainSummary frame={frame} executionPolicy={policy} /> : null;
}

function LiveRuler({ symbol }: { symbol: string }) {
  const frame = useWickFrame(symbol);
  return frame ? <WickPriceRuler frame={frame} /> : null;
}

function LiveRadar({ symbol }: { symbol: string }) {
  const frame = useWickFrame(symbol);
  return frame ? <WickRadarStrip frame={frame} /> : null;
}

function LiveBasket() {
  return <MarketBreadthGrid coins={useWickBasket()} />;
}

function LiveDetails({ symbol }: { symbol: string }) {
  const { t } = useTranslation('wick');
  const frame = useWickFrame(symbol);
  const budget = useWickBudget();
  if (!frame) return null;
  return (
    <Stack gap="xl">
      <StateTimeline symbol={symbol} />
      <SimpleGrid cols={{ base: 1, md: 2 }} spacing="xl">
        <Stack gap="xs">
          <Text size="sm" fw={600}>
            {t('inspector.gate.title')}
          </Text>
          <GateTable frame={frame} />
        </Stack>
        <Stack gap="xl">
          <AttributionStrip attribution={frame.attribution} />
          <BudgetBar budget={budget} />
        </Stack>
      </SimpleGrid>
    </Stack>
  );
}

function LiveSnapshot({ symbol }: { symbol: string }) {
  const frame = useWickFrame(symbol);
  return frame ? <SnapshotView snapshot={frame as unknown as Record<string, unknown>} /> : null;
}

function SpikeCount() {
  const n = useWickStore((s) => s.stream.spikes.length);
  return n > 0 ? (
    <Text span size="xs" c="dimmed" ml={6} style={NUM}>
      {n}
    </Text>
  ) : null;
}

export function InspectorPage() {
  const { t } = useTranslation('wick');
  const botId = useBotStore((s) => s.activeBotId);
  const policy = useWickExecutionPolicy();
  const symbols = useWickSymbolKeys();
  const firstActive = useFirstActiveSymbol();
  const [params, setParams] = useSearchParams();
  const [follow, setFollow] = useState(false);
  const [snapshotOpen, setSnapshotOpen] = useState(false);
  const approvals = useWickApprovals(botId);

  const requested = params.get('s');
  const selected =
    follow && firstActive
      ? firstActive
      : requested && symbols.includes(requested)
        ? requested
        : (symbols[0] ?? null);
  const fsmState = useWickStore((s) =>
    selected ? (s.stream.symbols[selected]?.fsm_state ?? null) : null,
  );
  const hasPending = approvals.pending.length > 0;
  const requestedPanel = params.get('panel');
  const panel: PanelKey =
    isPanel(requestedPanel) && !(requestedPanel === 'approvals' && hasPending)
      ? requestedPanel
      : 'spikes';

  const setParam = useCallback(
    (key: string, value: string) =>
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          next.set(key, value);
          return next;
        },
        { replace: true },
      ),
    [setParams],
  );

  /** A manual pick always wins over follow mode. */
  const select = useCallback(
    (symbol: string) => {
      setFollow(false);
      setParam('s', symbol);
    },
    [setParam],
  );

  const step = (delta: number) => {
    if (symbols.length === 0) return;
    const idx = selected ? symbols.indexOf(selected) : -1;
    select(symbols[(idx + delta + symbols.length) % symbols.length]);
  };

  useWickHotkeys({
    next: () => step(1),
    prev: () => step(-1),
    jump: (i) => {
      if (i < symbols.length) select(symbols[i]);
    },
    toggleFollow: () => setFollow((f) => !f),
    openSnapshot: () => setSnapshotOpen(true),
  });

  if (!selected || !botId || fsmState === null) {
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
    <Group align="flex-start" wrap="nowrap" gap="xl" data-testid="wick-inspector">
      <SymbolRail symbols={symbols} selected={selected} onSelect={select} />
      <Stack gap="xl" style={{ flex: 1, minWidth: 0 }}>
        {hasPending ? approvalPanel : null}

        <Group justify="space-between" align="flex-start" wrap="nowrap">
          <StateHeader symbol={selected} />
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

        <LiveSummary symbol={selected} policy={policy} />

        <Stack gap="sm">
          <PriceChart symbol={selected} fsmState={fsmState} />
          <LiveRuler symbol={selected} />
        </Stack>

        <LiveRadar symbol={selected} />

        <Tabs
          value={panel}
          onChange={(v) => {
            if (isPanel(v)) setParam('panel', v);
          }}
          keepMounted
          style={DEFERRED}
        >
          <Tabs.List>
            <Tabs.Tab value="spikes">
              {t('inspector.tabs.spikes')}
              <SpikeCount />
            </Tabs.Tab>
            <Tabs.Tab value="market">{t('inspector.tabs.market')}</Tabs.Tab>
            <Tabs.Tab value="details">{t('inspector.tabs.details')}</Tabs.Tab>
            {hasPending ? null : (
              <Tabs.Tab value="approvals">{t('inspector.tabs.approvals')}</Tabs.Tab>
            )}
          </Tabs.List>
          <Tabs.Panel value="spikes" pt="md">
            <WickSpikeTape />
          </Tabs.Panel>
          <Tabs.Panel value="market" pt="md">
            <LiveBasket />
          </Tabs.Panel>
          <Tabs.Panel value="details" pt="md">
            <LiveDetails symbol={selected} />
          </Tabs.Panel>
          {hasPending ? null : (
            <Tabs.Panel value="approvals" pt="md">
              {approvalPanel}
            </Tabs.Panel>
          )}
        </Tabs>
      </Stack>
      <Drawer
        opened={snapshotOpen}
        onClose={() => setSnapshotOpen(false)}
        position="right"
        size="lg"
        title={t('inspector.snapshotTitle', { symbol: selected })}
      >
        <LiveSnapshot symbol={selected} />
      </Drawer>
    </Group>
  );
}
