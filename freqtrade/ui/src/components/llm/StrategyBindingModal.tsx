import { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Badge,
  Button,
  Divider,
  Group,
  Modal,
  Paper,
  Select,
  SimpleGrid,
  Stack,
  Switch,
  Table,
  Text,
  Textarea,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { IconAlertTriangle, IconExternalLink } from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import type {
  ColdStartStatusOut,
  LLMRole,
  PromptVersionOut,
  ProviderOut,
  StrategyBindingOut,
} from '@/core/api/types';
import { useHitstop } from '@/core/timing/useHitstop';
import { useLlmStore } from '@/store/llmStore';
import { formatCircuitLabel, isProviderUnhealthy, shortHash } from './formatters';
import { parseLlmStructuredError, type ParsedStructuredError } from './LlmErrorHelpers';

export interface StrategyBindingModalProps {
  opened: boolean;
  onClose: () => void;
  botId: string;
  strategy: string | null;
  role: LLMRole;
  prompts: PromptVersionOut[];
  providers: ProviderOut[];
  existingBinding?: StrategyBindingOut | null;
  prefillPrompt?: PromptVersionOut | null;
  coldStartStatus?: ColdStartStatusOut | null;
  onSaved?: () => void;
}

export function StrategyBindingModal({
  opened,
  onClose,
  botId,
  strategy,
  role,
  prompts,
  providers,
  existingBinding = null,
  prefillPrompt = null,
  coldStartStatus = null,
  onSaved,
}: StrategyBindingModalProps) {
  const { t } = useTranslation('llm');
  const navigate = useNavigate();
  const updateBinding = useLlmStore((s) => s.updateBinding);

  const [promptId, setPromptId] = useState<string | null>(null);
  const [providerId, setProviderId] = useState<string | null>(null);
  const [enabled, setEnabled] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<ParsedStructuredError | null>(null);
  const [coldStartReason, setColdStartReason] = useState('');

  const coldStartHitstop = useHitstop({ durationMs: 400 });

  const rolePromptOptions = useMemo(
    () =>
      prompts
        .filter((p) => !p.is_archived && (p.role ?? 'reviewer') === role)
        .map((p) => ({
          value: p.id,
          label: `${p.profile}@${p.version} (${shortHash(p.prompt_hash, 8)})`,
        })),
    [prompts, role],
  );

  const providerOptions = useMemo(
    () =>
      providers.map((p) => {
        const unhealthy = isProviderUnhealthy(p);
        const stateTag = unhealthy ? ` [${formatCircuitLabel(p.circuit_state, t)}]` : '';
        return {
          value: p.id,
          label: `${p.name} (${p.model})${stateTag}`,
        };
      }),
    [providers, t],
  );

  const selectedProvider = useMemo(
    () => providers.find((p) => p.id === providerId) ?? null,
    [providers, providerId],
  );
  const selectedProviderUnhealthy = isProviderUnhealthy(selectedProvider);

  useEffect(() => {
    if (!opened) {
      coldStartHitstop.cancel();
      return;
    }
    const defaultPrompt =
      prefillPrompt?.id ??
      existingBinding?.prompt_version_id ??
      prompts.find((p) => !p.is_archived && (p.role ?? 'reviewer') === role)?.id ??
      null;
    const defaultProvider = existingBinding?.provider_id ?? providers[0]?.id ?? null;

    setPromptId(defaultPrompt);
    setProviderId(defaultProvider);
    setEnabled(existingBinding ? existingBinding.enabled : true);
    setError(null);
    setColdStartReason('');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opened, role, prefillPrompt, existingBinding]);

  const activeColdStart = existingBinding?.cold_start_status ?? coldStartStatus ?? null;

  const submitBinding = async (opts?: {
    coldStartAction?: 'import_dryrun' | 'override';
    auditReason?: string;
  }) => {
    if (!strategy || !promptId || !providerId) {
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await updateBinding(botId, strategy, role, {
        prompt_version_id: promptId,
        provider_id: providerId,
        enabled,
        cold_start_action: opts?.coldStartAction ?? null,
        audit_reason: opts?.auditReason ?? '',
      });
      notifications.show({
        color: 'teal',
        message: t('bindings.bindSuccess', { strategy, role: t(`roles.${role}`) }),
      });
      onClose();
      onSaved?.();
    } catch (err) {
      const parsed = parseLlmStructuredError(err, t);
      setError(parsed);
      notifications.show({
        color: 'red',
        title: t('bindings.bindFailed'),
        message: parsed.message,
      });
    } finally {
      setSaving(false);
    }
  };

  const handleClose = () => {
    coldStartHitstop.cancel();
    onClose();
  };

  return (
    <Modal
      opened={opened}
      onClose={saving ? () => {} : handleClose}
      centered
      size="lg"
      title={
        <Text fw={600} size="md">
          {t('bindings.bindModalTitle', {
            strategy: strategy ?? '',
            role: t(`roles.${role}`),
          })}
        </Text>
      }
      data-testid="binding-modal"
    >
      <Stack gap="md">
        <Select
          label={t('bindings.promptCol')}
          data={rolePromptOptions}
          value={promptId}
          onChange={setPromptId}
          searchable
          required
          data-testid="binding-prompt-select"
        />

        <Select
          label={t('bindings.providerCol')}
          data={providerOptions}
          value={providerId}
          onChange={setProviderId}
          searchable
          required
          data-testid="binding-provider-select"
        />

        {selectedProviderUnhealthy && selectedProvider ? (
          <Alert
            color="orange"
            variant="light"
            icon={<IconAlertTriangle size={16} />}
            title={t('providers.unhealthyWarningTitle', {
              state: formatCircuitLabel(selectedProvider.circuit_state, t),
            })}
            data-testid="binding-provider-unhealthy-alert"
          >
            <Text size="xs">
              {t('providers.unhealthyWarningDesc', {
                name: selectedProvider.name,
                failures: selectedProvider.consecutive_failures ?? 0,
                detail:
                  selectedProvider.last_error_detail ||
                  selectedProvider.last_error_class ||
                  t('providers.unhealthyDefaultReason'),
              })}
            </Text>
          </Alert>
        ) : null}

        <Switch
          label={t('bindings.enabledLabel')}
          checked={enabled}
          onChange={(e) => setEnabled(e.currentTarget.checked)}
          data-testid="binding-enabled-switch"
        />

        {error ? (
          <Alert
            color="red"
            variant="light"
            icon={<IconAlertTriangle size={16} />}
            title={error.code ?? t('bindings.bindFailed')}
            data-testid="binding-error-alert"
          >
            <Stack gap="xs">
              <Text size="xs">{error.message}</Text>
              {error.gates.length > 0 ? (
                <Table verticalSpacing={4}>
                  <Table.Thead>
                    <Table.Tr>
                      <Table.Th>{t('eval.twoLedger.gateColCode')}</Table.Th>
                      <Table.Th>{t('eval.twoLedger.gateColActual')}</Table.Th>
                      <Table.Th>{t('eval.twoLedger.gateColThreshold')}</Table.Th>
                      <Table.Th>{t('eval.twoLedger.gateColVerdict')}</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {error.gates.map((g) => (
                      <Table.Tr key={g.code}>
                        <Table.Td ff="monospace">{g.code}</Table.Td>
                        <Table.Td ff="monospace">{String(g.actual ?? '—')}</Table.Td>
                        <Table.Td ff="monospace">{String(g.threshold ?? '—')}</Table.Td>
                        <Table.Td>
                          <Badge size="xs" color={g.verdict === 'PASS' ? 'green' : 'red'}>
                            {g.verdict}
                          </Badge>
                        </Table.Td>
                      </Table.Tr>
                    ))}
                  </Table.Tbody>
                </Table>
              ) : null}
            </Stack>
          </Alert>
        ) : null}

        {activeColdStart ? (
          <>
            <Divider />
            <Stack gap="xs" data-testid="cold-start-section">
              <Group justify="space-between" wrap="wrap">
                <Text size="sm" fw={600}>
                  {t('bindings.coldStart.title')}
                </Text>
                <Badge size="xs" variant="outline" ff="monospace">
                  {t('bindings.coldStart.liveSamplesCount', {
                    count: activeColdStart.live_scored_samples,
                  })}
                </Badge>
              </Group>

              <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                <Paper withBorder radius="sm" p="sm" data-testid="cold-start-path-a">
                  <Stack gap="xs">
                    <Text size="xs" fw={600}>
                      {t('bindings.coldStart.pathATitle')}
                    </Text>
                    <Text size="xs" c="dimmed">
                      {activeColdStart.path_a_dryrun_available
                        ? t('bindings.coldStart.pathAAvailable', {
                            samples: activeColdStart.path_a_dryrun_samples,
                          })
                        : t('bindings.coldStart.pathAUnavailable')}
                    </Text>
                    {activeColdStart.path_a_dryrun_available ? (
                      <Text
                        size="xs"
                        c={activeColdStart.path_a_has_matching_cert ? 'teal' : 'dimmed'}
                      >
                        {activeColdStart.path_a_has_matching_cert
                          ? t('bindings.coldStart.pathAMatchingCert')
                          : t('bindings.coldStart.pathANoCert')}
                      </Text>
                    ) : null}

                    {activeColdStart.path_a_has_matching_cert ? (
                      <Button
                        type="button"
                        size="xs"
                        variant="light"
                        color="teal"
                        loading={saving}
                        disabled={!promptId || !providerId}
                        onClick={() => void submitBinding({ coldStartAction: 'import_dryrun' })}
                        data-testid="cold-start-import-btn"
                      >
                        {t('bindings.coldStart.pathAAction')}
                      </Button>
                    ) : null}

                    <Button
                      type="button"
                      size="xs"
                      variant="default"
                      rightSection={<IconExternalLink size={12} />}
                      disabled={!activeColdStart.path_a_dryrun_available}
                      onClick={() => {
                        const params = new URLSearchParams({
                          snapshot_source: 'dry_run',
                          role,
                        });
                        if (strategy) {
                          params.set('strategy', strategy);
                        }
                        handleClose();
                        navigate(`/llm/eval?${params.toString()}`);
                      }}
                      data-testid="cold-start-eval-dryrun-link"
                    >
                      {t('bindings.coldStart.runDryRunEval')}
                    </Button>
                  </Stack>
                </Paper>

                <Paper withBorder radius="sm" p="sm" data-testid="cold-start-path-b">
                  <Stack gap="xs">
                    <Text size="xs" fw={600}>
                      {t('bindings.coldStart.pathBTitle')}
                    </Text>
                    <Text size="xs" c="dimmed">
                      {activeColdStart.path_b_eligible
                        ? t('bindings.coldStart.pathBEligible')
                        : t('bindings.coldStart.pathBExhausted')}
                    </Text>
                    {activeColdStart.path_b_eligible ? (
                      <>
                        <Textarea
                          size="xs"
                          minRows={2}
                          required
                          label={t('bindings.coldStart.auditReasonLabel')}
                          placeholder={t('bindings.coldStart.auditReasonPlaceholder')}
                          value={coldStartReason}
                          onChange={(e) => setColdStartReason(e.currentTarget.value)}
                          data-testid="cold-start-audit-reason"
                        />
                        <Button
                          type="button"
                          size="xs"
                          color={coldStartHitstop.isArmed ? 'orange' : 'yellow'}
                          variant={coldStartHitstop.isArmed ? 'filled' : 'light'}
                          loading={saving || coldStartHitstop.isExecuting}
                          disabled={
                            !promptId || !providerId || coldStartReason.trim().length === 0
                          }
                          onClick={() =>
                            coldStartHitstop.trigger(() =>
                              submitBinding({
                                coldStartAction: 'override',
                                auditReason: coldStartReason.trim(),
                              }),
                            )
                          }
                          data-testid="cold-start-override-btn"
                        >
                          {coldStartHitstop.isArmed
                            ? t('bindings.coldStart.pathBArmedAbort')
                            : t('bindings.coldStart.pathBAction')}
                        </Button>
                      </>
                    ) : null}
                  </Stack>
                </Paper>
              </SimpleGrid>
            </Stack>
          </>
        ) : null}

        <Divider />

        <Group justify="flex-end" gap="xs" data-testid="binding-modal-footer">
          <Button type="button" variant="default" size="sm" onClick={handleClose} disabled={saving}>
            {t('common.cancel')}
          </Button>
          <Button
            type="button"
            size="sm"
            loading={saving}
            disabled={!promptId || !providerId || !strategy}
            onClick={() => void submitBinding()}
            data-testid="save-binding-btn"
          >
            {t('bindings.saveBinding')}
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}
