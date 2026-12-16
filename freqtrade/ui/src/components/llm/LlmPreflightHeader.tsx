import { useEffect, useMemo, useState } from 'react';
import { Badge, Button, Group, Paper, Select, Text, Tooltip } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type {
  LLMStatusOut,
  PreflightInvariantKey,
  PreflightInvariantOut,
  PreflightInvariantStatus,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { useBotStore } from '@/store/botStore';
import { hasCouncilCapability, useLlmStore } from '@/store/llmStore';

const INVARIANT_ORDER: readonly PreflightInvariantKey[] = [
  'reviewer',
  'critic',
  'distinct',
  'risk',
];

const DEFAULT_INVARIANT_LINKS: Record<PreflightInvariantKey, string> = {
  reviewer: '/llm/prompts',
  critic: '/llm/prompts',
  distinct: '/llm/providers',
  risk: '/llm/providers',
};

export function invariantBadgeColor(status: PreflightInvariantStatus): string {
  switch (status) {
    case 'ok':
      return 'green';
    case 'warn':
      return 'yellow';
    case 'error':
      return 'red';
    case 'na':
    default:
      return 'gray';
  }
}

export function resolvePreflightInvariants(status: LLMStatusOut): PreflightInvariantOut[] {
  const byKey = new Map<PreflightInvariantKey, PreflightInvariantOut>();
  if (Array.isArray(status.preflight_invariants)) {
    for (const item of status.preflight_invariants) {
      if (item && INVARIANT_ORDER.includes(item.key)) {
        byKey.set(item.key, {
          ...item,
          link_path: item.link_path || DEFAULT_INVARIANT_LINKS[item.key],
        });
      }
    }
  }

  return INVARIANT_ORDER.map((key) => {
    const existing = byKey.get(key);
    if (existing) {
      return existing;
    }
    const isSingle = status.agent_mode === 'single';
    if (key === 'reviewer') {
      const ok = Boolean(status.active_prompt && status.active_provider);
      return {
        key,
        status: ok ? 'ok' : 'error',
        code: ok ? 'OK' : 'UNBOUND',
        detail: '',
        link_path: DEFAULT_INVARIANT_LINKS.reviewer,
      };
    }
    if (key === 'critic') {
      return {
        key,
        status: isSingle ? 'na' : 'error',
        code: isSingle ? 'NA' : 'UNBOUND',
        detail: '',
        link_path: DEFAULT_INVARIANT_LINKS.critic,
      };
    }
    if (key === 'distinct') {
      const het = status.heterogeneity_status;
      const derived: PreflightInvariantStatus = isSingle
        ? 'na'
        : het === 'heterogeneous'
          ? 'ok'
          : het === 'same_model_diff_prompt'
            ? 'warn'
            : 'error';
      return {
        key,
        status: derived,
        code: het ?? 'unknown',
        detail: '',
        link_path: DEFAULT_INVARIANT_LINKS.distinct,
      };
    }
    const isHalted = Boolean(status.halt_state?.is_halted);
    const circuitWarn = status.circuit_state === 'OPEN' || status.circuit_state === 'HALF_OPEN';
    return {
      key: 'risk',
      status: isHalted ? 'error' : circuitWarn ? 'warn' : 'ok',
      code: isHalted ? status.halt_state.halt_code || 'HALTED' : status.circuit_state || 'OK',
      detail: '',
      link_path: DEFAULT_INVARIANT_LINKS.risk,
    };
  });
}

export interface LlmPreflightHeaderProps {
  botId?: string | null;
  onOpenHaltResume?: () => void;
}

export function LlmPreflightHeader({ botId, onOpenHaltResume }: LlmPreflightHeaderProps) {
  const { t } = useTranslation('llm');
  const navigate = useNavigate();

  const activeBotId = useBotStore((s) => s.activeBotId);
  const resolvedBotId = botId ?? activeBotId;
  const runtime = useBotStore((s) => (resolvedBotId ? s.runtimeByBot[resolvedBotId] : undefined));

  const botLlm = useLlmStore((s) => (resolvedBotId ? s.byBot[resolvedBotId] : undefined));
  const setSelectedStrategy = useLlmStore((s) => s.setSelectedStrategy);
  const fetchStatus = useLlmStore((s) => s.fetchStatus);
  const fetchBindings = useLlmStore((s) => s.fetchBindings);
  const setHaltResumeModalOpen = useLlmStore((s) => s.setHaltResumeModalOpen);

  const llmStatus = botLlm?.status ?? null;
  const councilSupported = Boolean(
    resolvedBotId && hasCouncilCapability(llmStatus) && !botLlm?.councilUnsupported,
  );
  const needsStrategySelector = Boolean(
    councilSupported &&
      llmStatus &&
      llmStatus.runtime_attached === false &&
      (!llmStatus.active_strategy || Boolean(botLlm?.selectedStrategy)),
  );

  const [availableStrategies, setAvailableStrategies] = useState<string[]>([]);

  useEffect(() => {
    setAvailableStrategies([]);
    if (!resolvedBotId || !needsStrategySelector) {
      return;
    }
    const token = resourceCoordinator.begin(`llm-strategies:${resolvedBotId}`, resolvedBotId);
    freqtradeApi
      .strategies(resolvedBotId, { signal: token.signal })
      .then((resp) => {
        if (resourceCoordinator.isCurrent(token)) {
          setAvailableStrategies(Array.isArray(resp.strategies) ? resp.strategies : []);
        }
      })
      .catch(() => {
        // Non-fatal fallback: strategy options can still come from store bindings/config
      });
  }, [resolvedBotId, needsStrategySelector]);

  const strategyOptions = useMemo(() => {
    const set = new Set<string>();
    for (const s of availableStrategies) {
      if (s) set.add(s);
    }
    for (const b of botLlm?.bindings ?? []) {
      if (b.quant_strategy) set.add(b.quant_strategy);
    }
    if (runtime?.showConfig?.strategy) {
      set.add(runtime.showConfig.strategy);
    }
    if (botLlm?.selectedStrategy) {
      set.add(botLlm.selectedStrategy);
    }
    return Array.from(set).sort();
  }, [availableStrategies, botLlm?.bindings, botLlm?.selectedStrategy, runtime?.showConfig?.strategy]);

  if (!councilSupported || !llmStatus || !resolvedBotId) {
    return null;
  }

  const invariants = resolvePreflightInvariants(llmStatus);
  const isHalted = Boolean(llmStatus.halt_state?.is_halted);

  const handleStrategyChange = (value: string | null) => {
    setSelectedStrategy(resolvedBotId, value);
    void fetchStatus(resolvedBotId, value);
    void fetchBindings(resolvedBotId, value);
  };

  const handleChipClick = (inv: PreflightInvariantOut) => {
    if (inv.key === 'risk' && isHalted) {
      if (onOpenHaltResume) {
        onOpenHaltResume();
      } else {
        setHaltResumeModalOpen(true);
      }
      return;
    }
    navigate(inv.link_path || DEFAULT_INVARIANT_LINKS[inv.key]);
  };

  return (
    <Paper withBorder p="xs" radius="sm" data-testid="llm-preflight-header">
      <Group justify="space-between" gap="xs" wrap="wrap">
        <Group gap="xs" wrap="wrap">
          {needsStrategySelector ? (
            <Select
              size="xs"
              w={220}
              searchable
              aria-label={t('preflight.strategyLabel')}
              placeholder={t('preflight.strategyPlaceholder')}
              data={strategyOptions}
              value={botLlm?.selectedStrategy ?? null}
              onChange={handleStrategyChange}
              data-testid="llm-strategy-selector"
            />
          ) : (
            <Badge
              size="sm"
              variant="outline"
              color="blue"
              ff="monospace"
              data-testid="llm-active-strategy-badge"
            >
              {llmStatus.active_strategy ?? t('preflight.noStrategyBound')}
            </Badge>
          )}

          <Badge
            size="sm"
            variant="light"
            color={llmStatus.agent_mode === 'multi' ? 'teal' : 'gray'}
            data-testid="llm-preflight-mode-badge"
          >
            {llmStatus.agent_mode === 'multi' ? t('shell.modeMulti') : t('shell.modeSingle')}
          </Badge>

          {!llmStatus.epoch_initialized ? (
            <Badge size="xs" variant="outline" color="gray" data-testid="llm-epoch-pending-badge">
              {t('preflight.epochUninitialized')}
            </Badge>
          ) : null}
        </Group>

        <Group gap={6} wrap="wrap">
          {invariants.map((inv) => {
            const label = t(`preflight.${inv.key}`);
            const statusText = t(`preflight.status.${inv.status}`);
            const tooltipText = inv.detail || inv.code;
            const chip = (
              <Button
                key={inv.key}
                size="compact-xs"
                radius="xl"
                variant={inv.status === 'error' ? 'filled' : 'light'}
                color={invariantBadgeColor(inv.status)}
                onClick={() => handleChipClick(inv)}
                data-testid={`preflight-chip-${inv.key}`}
                data-status={inv.status}
              >
                <Group gap={4} wrap="nowrap">
                  <Text span size="xs" fw={600}>
                    {label}
                  </Text>
                  <Text span size="xs" ff="monospace">
                    {statusText}
                  </Text>
                </Group>
              </Button>
            );

            return tooltipText ? (
              <Tooltip key={inv.key} label={tooltipText} withArrow>
                {chip}
              </Tooltip>
            ) : (
              chip
            );
          })}
        </Group>
      </Group>
    </Paper>
  );
}
