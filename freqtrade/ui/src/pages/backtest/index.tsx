import { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  Badge,
  Button,
  Group,
  Paper,
  Stack,
  Tabs,
  Text,
  Title,
} from '@mantine/core';
import {
  IconAlertCircle,
  IconChartCandle,
  IconDownload,
  IconFilter,
  IconFlask,
  IconHistory,
  IconRefresh,
  IconShieldCheck,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type { ExchangeInfo } from '@/core/api/types';
import {
  BotCapabilityGuard,
  PageErrorBoundary,
} from '@/core/capability/BotCapabilityGuard';
import { resourceCoordinator } from '@/core/state/epochResource';
import { useBotStore } from '@/store/botStore';
import { BacktestHistoryTab } from './BacktestHistoryTab';
import { BacktestRunnerTab } from './BacktestRunnerTab';
import { BiasAnalysisTab } from './BiasAnalysisTab';
import { DownloadJobsTab } from './DownloadJobsTab';
import { PairlistEvalTab } from './PairlistEvalTab';

export function BacktestPage() {
  const { t } = useTranslation('backtest');
  const { t: tc } = useTranslation('common');

  const activeBotId = useBotStore((s) => s.activeBotId);
  const runtime = useBotStore((s) => (activeBotId ? s.runtimeByBot[activeBotId] : undefined));

  const runMode = runtime?.runMode ?? 'unknown';
  const showConfig = runtime?.showConfig ?? null;
  const canRunWebserver = Boolean(activeBotId && runMode === 'webserver');

  const [activeTab, setActiveTab] = useState<string | null>('runner');
  const [strategies, setStrategies] = useState<string[]>([]);
  const [freqaiModels, setFreqaiModels] = useState<string[]>([]);
  const [availablePairs, setAvailablePairs] = useState<string[]>([]);
  const [exchanges, setExchanges] = useState<ExchangeInfo[]>([]);
  const [loadingDiscovery, setLoadingDiscovery] = useState(false);
  const [historyRefreshSeq, setHistoryRefreshSeq] = useState(0);

  const loadDiscovery = useCallback(async () => {
    if (!activeBotId || !canRunWebserver) {
      setStrategies([]);
      setFreqaiModels([]);
      setAvailablePairs([]);
      setExchanges([]);
      return;
    }

    setLoadingDiscovery(true);
    const token = resourceCoordinator.begin(`bt:discovery:${activeBotId}`, activeBotId);
    try {
      const [stratRes, freqaiRes, pairsRes, exchRes] = await Promise.allSettled([
        freqtradeApi.strategies(activeBotId, { signal: token.signal }),
        freqtradeApi.freqaiModels(activeBotId, { signal: token.signal }),
        freqtradeApi.availablePairs(activeBotId, undefined, { signal: token.signal }),
        freqtradeApi.exchanges(activeBotId, { signal: token.signal }),
      ]);
      if (!resourceCoordinator.isCurrent(token)) {
        return;
      }
      setStrategies(stratRes.status === 'fulfilled' ? stratRes.value.strategies : []);
      setFreqaiModels(freqaiRes.status === 'fulfilled' ? freqaiRes.value.freqaimodels : []);
      setAvailablePairs(pairsRes.status === 'fulfilled' ? pairsRes.value.pairs : []);
      setExchanges(exchRes.status === 'fulfilled' ? exchRes.value.exchanges : []);
    } finally {
      if (resourceCoordinator.isCurrent(token)) {
        setLoadingDiscovery(false);
      }
    }
  }, [activeBotId, canRunWebserver]);

  useEffect(() => {
    void loadDiscovery();
    return () => {
      if (activeBotId) {
        resourceCoordinator.abort(`bt:discovery:${activeBotId}`);
      }
    };
  }, [activeBotId, loadDiscovery]);

  if (!activeBotId) {
    return (
      <PageErrorBoundary fallbackTitle={t('page.title')}>
        <Alert
          color="blue"
          variant="light"
          title={t('page.noBotTitle')}
          icon={<IconAlertCircle size={18} />}
        >
          <Text size="sm">{t('page.noBotDesc')}</Text>
        </Alert>
      </PageErrorBoundary>
    );
  }

  return (
    <PageErrorBoundary fallbackTitle={t('page.title')}>
      <Stack gap="md">
        {/* Page Header */}
        <Paper withBorder p="md" radius="md">
          <Group justify="space-between" wrap="wrap" gap="sm">
            <Stack gap={2}>
              <Group gap="xs">
                <IconFlask size={20} />
                <Title order={4}>{t('page.title')}</Title>
                <Badge
                  size="sm"
                  variant="light"
                  color={runMode === 'webserver' ? 'teal' : 'yellow'}
                  style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                >
                  {tc(`runmode.${runMode}`)}
                </Badge>
                {canRunWebserver ? (
                  <Badge
                    size="sm"
                    variant="outline"
                    color="gray"
                    style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                  >
                    {t('page.availablePairsBadge', { count: availablePairs.length })}
                  </Badge>
                ) : null}
              </Group>
            </Stack>

            <Button
              size="xs"
              variant="default"
              leftSection={<IconRefresh size={14} />}
              onClick={() => void loadDiscovery()}
              loading={loadingDiscovery}
              disabled={!canRunWebserver}
            >
              {t('page.refreshDiscovery')}
            </Button>
          </Group>
        </Paper>

        {/* Capability Guard (Graceful Degradation in dry_run / live mode) */}
        <BotCapabilityGuard
          required="webserver"
          runMode={runMode}
          allowReadOnlyDegraded
        >
          <Tabs
            key={activeBotId}
            value={activeTab}
            onChange={setActiveTab}
            variant="outline"
            radius="md"
          >
            <Tabs.List mb="md">
              <Tabs.Tab value="runner" leftSection={<IconChartCandle size={15} />}>
                {t('tabs.runner')}
              </Tabs.Tab>
              <Tabs.Tab value="history" leftSection={<IconHistory size={15} />}>
                {t('tabs.history')}
              </Tabs.Tab>
              <Tabs.Tab value="bias" leftSection={<IconShieldCheck size={15} />}>
                {t('tabs.bias')}
              </Tabs.Tab>
              <Tabs.Tab value="pairlist" leftSection={<IconFilter size={15} />}>
                {t('tabs.pairlist')}
              </Tabs.Tab>
              <Tabs.Tab value="download" leftSection={<IconDownload size={15} />}>
                {t('tabs.download')}
              </Tabs.Tab>
            </Tabs.List>

            <Tabs.Panel value="runner">
              <BacktestRunnerTab
                botId={activeBotId}
                canRunWebserver={canRunWebserver}
                strategies={strategies}
                freqaiModels={freqaiModels}
                availablePairs={availablePairs}
                defaultTimeframe={showConfig?.timeframe}
                defaultStakeAmount={showConfig?.stake_amount}
                defaultMaxOpenTrades={showConfig?.max_open_trades}
                onBacktestCompleted={() => setHistoryRefreshSeq((n) => n + 1)}
              />
            </Tabs.Panel>

            <Tabs.Panel value="history">
              <BacktestHistoryTab
                botId={activeBotId}
                canRunWebserver={canRunWebserver}
                refreshSignal={historyRefreshSeq}
              />
            </Tabs.Panel>

            <Tabs.Panel value="bias">
              <BiasAnalysisTab
                botId={activeBotId}
                canRunWebserver={canRunWebserver}
                strategies={strategies}
                defaultTimeframe={showConfig?.timeframe}
              />
            </Tabs.Panel>

            <Tabs.Panel value="pairlist">
              <PairlistEvalTab
                botId={activeBotId}
                canRunWebserver={canRunWebserver}
                exchanges={exchanges}
                defaultExchange={showConfig?.exchange}
                defaultStakeCurrency={showConfig?.stake_currency}
                defaultTradingMode={showConfig?.trading_mode}
                defaultMarginMode={showConfig?.margin_mode}
              />
            </Tabs.Panel>

            <Tabs.Panel value="download">
              <DownloadJobsTab
                botId={activeBotId}
                canRunWebserver={canRunWebserver}
                exchanges={exchanges}
                availablePairs={availablePairs}
                defaultExchange={showConfig?.exchange}
                defaultTradingMode={showConfig?.trading_mode}
                defaultMarginMode={showConfig?.margin_mode}
                onDataDownloaded={() => void loadDiscovery()}
              />
            </Tabs.Panel>
          </Tabs>
        </BotCapabilityGuard>
      </Stack>
    </PageErrorBoundary>
  );
}
