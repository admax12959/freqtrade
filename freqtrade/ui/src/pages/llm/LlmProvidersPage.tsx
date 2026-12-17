import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Anchor,
  Badge,
  Button,
  Group,
  Paper,
  Progress,
  Skeleton,
  Stack,
  Table,
  Text,
  TextInput,
  Tooltip,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconEdit,
  IconEye,
  IconPlugConnected,
  IconPlus,
  IconRefresh,
  IconSearch,
  IconTrash,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import {
  circuitBadgeColor,
  formatCircuitLabel,
  formatErrorClassLabel,
  isAbortError,
} from '@/components/llm/formatters';
import { LlmDeleteConfirmModal } from '@/components/llm/LlmDeleteConfirmModal';
import { parseLlmStructuredError } from '@/components/llm/LlmErrorHelpers';
import { LlmPageHeader } from '@/components/llm/LlmPageHeader';
import { ProviderFormModal } from '@/components/llm/ProviderFormModal';
import { llmApi } from '@/core/api/llmApi';
import { useProbeBusy } from '@/core/api/probeGate';
import type { ProviderOut } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableMs } from '@/core/state/selectors';
import { useCoyoteBoolean } from '@/core/timing/useCoyoteGrace';
import { useBotStore } from '@/store/botStore';
import { useLlmStore } from '@/store/llmStore';

export function LlmProvidersPage() {
  const { t } = useTranslation('llm');
  const navigate = useNavigate();

  const activeBotId = useBotStore((s) => s.activeBotId);
  const botLlm = useLlmStore((s) => (activeBotId ? s.byBot[activeBotId] : undefined));
  const fetchProvidersStore = useLlmStore((s) => s.fetchProviders);
  const fetchStatusStore = useLlmStore((s) => s.fetchStatus);
  const providers = useMemo(() => botLlm?.providers ?? [], [botLlm?.providers]);

  const probeBusy = useProbeBusy(activeBotId);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState('');
  const [testingProviderId, setTestingProviderId] = useState<string | null>(null);

  const [formModalOpen, setFormModalOpen] = useState(false);
  const [editingProvider, setEditingProvider] = useState<ProviderOut | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ProviderOut | null>(null);
  const [deleting, setDeleting] = useState(false);

  const showSkeleton = useCoyoteBoolean(loading && providers.length === 0, 200);

  const loadProviders = useCallback(async () => {
    if (!activeBotId) {
      return;
    }
    setLoading(true);
    setError(null);
    try {
      await Promise.all([fetchProvidersStore(activeBotId), fetchStatusStore(activeBotId)]);
    } catch (err) {
      if (!isAbortError(err)) {
        setError(parseLlmStructuredError(err, t).message);
      }
    } finally {
      setLoading(false);
    }
  }, [activeBotId, fetchProvidersStore, fetchStatusStore, t]);

  useEffect(() => {
    void loadProviders();
    return () => {
      if (activeBotId) {
        resourceCoordinator.abort(`llm-providers:${activeBotId}`);
      }
    };
  }, [activeBotId, loadProviders]);

  const filteredProviders = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) {
      return providers;
    }
    return providers.filter(
      (p) =>
        p.name.toLowerCase().includes(q) ||
        p.model.toLowerCase().includes(q) ||
        p.base_url.toLowerCase().includes(q),
    );
  }, [providers, searchQuery]);

  const handleTest = async (prov: ProviderOut) => {
    if (!activeBotId || probeBusy) {
      return;
    }
    setTestingProviderId(prov.id);
    try {
      const res = await llmApi.testProvider(activeBotId, prov.id);
      notifications.show({
        color: res.ok ? 'teal' : 'red',
        title: res.ok
          ? t('providers.testResultTitleOk', { name: prov.name })
          : t('providers.testResultTitleFail', { name: prov.name }),
        message: res.ok
          ? `${formatNullableMs(res.latency_ms)} · HTTP ${res.http_status ?? '—'} · JSON ${res.json_supported ? t('common.yes') : t('common.no')}`
          : `${res.error_class}: ${res.message}`,
      });
    } catch (err) {
      if (!isAbortError(err)) {
        notifications.show({
          color: 'red',
          message: parseLlmStructuredError(err, t).message,
        });
      }
    } finally {
      setTestingProviderId(null);
    }
  };

  const handleConfirmDelete = async () => {
    if (!activeBotId || !deleteTarget) {
      return;
    }
    setDeleting(true);
    try {
      await llmApi.deleteProvider(activeBotId, deleteTarget.id);
      notifications.show({
        color: 'teal',
        message: t('providers.deleteSuccess', { name: deleteTarget.name }),
      });
      setDeleteTarget(null);
      await loadProviders();
    } catch (err) {
      notifications.show({
        color: 'red',
        message: parseLlmStructuredError(err, t).message,
      });
    } finally {
      setDeleting(false);
    }
  };

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light">
        <Text size="sm">{t('common.noBot')}</Text>
      </Alert>
    );
  }

  return (
    <Stack gap="lg" miw={0} data-testid="llm-providers-page">
      <LlmPageHeader
        title={t('providers.title')}
        actions={
          <>
            <Button
              type="button"
              size="xs"
              variant="default"
              leftSection={<IconRefresh size={14} />}
              loading={loading}
              onClick={() => void loadProviders()}
            >
              {t('common.refresh')}
            </Button>
            <Button
              type="button"
              size="xs"
              leftSection={<IconPlus size={14} />}
              onClick={() => {
                setEditingProvider(null);
                setFormModalOpen(true);
              }}
              data-testid="add-provider-btn"
            >
              {t('providers.addButton')}
            </Button>
          </>
        }
      />

      {error ? (
        <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{error}</Text>
        </Alert>
      ) : null}

      <Group justify="space-between" align="center" wrap="wrap" gap="sm">
        <TextInput
          size="xs"
          placeholder={t('providers.searchPlaceholder')}
          leftSection={<IconSearch size={14} />}
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.currentTarget.value)}
          style={{ flex: 1, minWidth: 220, maxWidth: 340 }}
          data-testid="provider-search-input"
        />
        {probeBusy ? (
          <Text size="xs" c="blue">
            {t('common.probeBusyHint')}
          </Text>
        ) : null}
      </Group>

      <Paper withBorder radius="md">
        {showSkeleton ? (
          <Stack gap="xs" p="md">
            <Skeleton height={38} />
            <Skeleton height={38} />
            <Skeleton height={38} />
          </Stack>
        ) : filteredProviders.length === 0 ? (
          <Stack align="center" gap="sm" py="xl" px="md">
            <Text size="sm" c="dimmed">
              {t('providers.empty')}
            </Text>
            <Button
              type="button"
              size="xs"
              variant="light"
              leftSection={<IconPlus size={14} />}
              onClick={() => {
                setEditingProvider(null);
                setFormModalOpen(true);
              }}
            >
              {t('providers.addButton')}
            </Button>
          </Stack>
        ) : (
          <Table.ScrollContainer minWidth={820}>
            <Table highlightOnHover verticalSpacing="sm" horizontalSpacing="md">
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>{t('providers.columns.name')}</Table.Th>
                  <Table.Th>{t('providers.columns.model')}</Table.Th>
                  <Table.Th>{t('providers.boundRolesCol')}</Table.Th>
                  <Table.Th>{t('providers.circuitCol')}</Table.Th>
                  <Table.Th>{t('providers.quotaCol')}</Table.Th>
                  <Table.Th ta="right">{t('providers.columns.actions')}</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {filteredProviders.map((prov) => {
                  const boundRoles = prov.bound_roles ?? [];
                  const isInUse = boundRoles.length > 0;
                  const circuitState = prov.circuit_state || 'CLOSED';
                  const ratio = Number.isFinite(prov.daily_token_ratio)
                    ? prov.daily_token_ratio
                    : 0;
                  const quotaPct = Math.round(ratio * 100);
                  const quotaColor = quotaPct >= 100 ? 'red' : quotaPct >= 85 ? 'yellow' : 'blue';
                  const detailPath = `/llm/providers/${encodeURIComponent(prov.id)}`;

                  return (
                    <Table.Tr
                      key={prov.id}
                      data-testid={`provider-row-${prov.id}`}
                      style={{ cursor: 'pointer' }}
                      onClick={() => navigate(detailPath)}
                    >
                      <Table.Td>
                        <Stack gap={2} miw={0}>
                          <Anchor
                            size="sm"
                            fw={600}
                            href={detailPath}
                            onClick={(e) => {
                              e.preventDefault();
                              e.stopPropagation();
                              navigate(detailPath);
                            }}
                          >
                            {prov.name}
                          </Anchor>
                          <Tooltip label={prov.base_url}>
                            <Text size="xs" c="dimmed" ff="monospace" truncate="end" maw={240}>
                              {prov.base_url}
                            </Text>
                          </Tooltip>
                        </Stack>
                      </Table.Td>
                      <Table.Td>
                        <Tooltip label={prov.model}>
                          <Text size="xs" ff="monospace" truncate="end" maw={260}>
                            {prov.model}
                          </Text>
                        </Tooltip>
                      </Table.Td>
                      <Table.Td>
                        <Group gap={4} wrap="wrap">
                          {isInUse ? (
                            boundRoles.map((roleLabel) => (
                              <Badge
                                key={roleLabel}
                                size="xs"
                                variant="light"
                                color="teal"
                                data-testid={`provider-bound-role-${prov.id}`}
                              >
                                {roleLabel}
                              </Badge>
                            ))
                          ) : (
                            <Text size="xs" c="dimmed">
                              {t('providers.unbound')}
                            </Text>
                          )}
                        </Group>
                      </Table.Td>
                      <Table.Td>
                        <Stack gap={2} miw={110}>
                          <Badge
                            size="xs"
                            variant={circuitState === 'CLOSED' ? 'light' : 'filled'}
                            color={circuitBadgeColor(circuitState)}
                            data-testid={`provider-circuit-${prov.id}`}
                          >
                            {formatCircuitLabel(circuitState, t)}
                          </Badge>
                          {(prov.consecutive_failures ?? 0) > 0 || prov.last_error_class ? (
                            <Tooltip
                              label={
                                prov.last_error_detail ||
                                prov.last_error_class ||
                                t('providers.unhealthyDefaultReason')
                              }
                            >
                              <Text
                                size="xs"
                                c="red"
                                ff="monospace"
                                truncate="end"
                                maw={180}
                                data-testid={`provider-error-summary-${prov.id}`}
                              >
                                {(prov.consecutive_failures ?? 0) > 0
                                  ? t('providers.failuresShort', {
                                      count: prov.consecutive_failures,
                                    })
                                  : ''}
                                {(prov.consecutive_failures ?? 0) > 0 && prov.last_error_class
                                  ? ' · '
                                  : ''}
                                {prov.last_error_class
                                  ? formatErrorClassLabel(prov.last_error_class, t)
                                  : ''}
                              </Text>
                            </Tooltip>
                          ) : null}
                        </Stack>
                      </Table.Td>
                      <Table.Td>
                        <Stack gap={2} miw={168} data-testid={`provider-quota-${prov.id}`}>
                          <Progress
                            value={Math.max(0, Math.min(100, quotaPct))}
                            size="xs"
                            color={quotaColor}
                          />
                          <Text size="xs" c="dimmed" ff="monospace" style={{ whiteSpace: 'nowrap' }}>
                            {t('providers.quotaDetail', {
                              requests: prov.today_requests ?? 0,
                              tokens: prov.today_tokens ?? 0,
                              pct: quotaPct,
                            })}
                          </Text>
                        </Stack>
                      </Table.Td>
                      <Table.Td onClick={(e) => e.stopPropagation()}>
                        <Group gap={4} justify="flex-end" wrap="nowrap">
                          <Tooltip label={t('common.viewDetail')}>
                            <ActionIcon
                              size="sm"
                              variant="subtle"
                              aria-label={t('common.viewDetail')}
                              onClick={() => navigate(detailPath)}
                              data-testid={`view-provider-${prov.id}`}
                            >
                              <IconEye size={14} />
                            </ActionIcon>
                          </Tooltip>
                          <Tooltip label={t('providers.testButton')}>
                            <ActionIcon
                              size="sm"
                              variant="subtle"
                              color="blue"
                              aria-label={t('providers.testButton')}
                              disabled={probeBusy}
                              loading={testingProviderId === prov.id}
                              onClick={() => void handleTest(prov)}
                              data-testid={`test-provider-${prov.id}`}
                            >
                              <IconPlugConnected size={14} />
                            </ActionIcon>
                          </Tooltip>
                          <Tooltip label={t('common.edit')}>
                            <ActionIcon
                              size="sm"
                              variant="subtle"
                              color="gray"
                              aria-label={t('common.edit')}
                              onClick={() => {
                                setEditingProvider(prov);
                                setFormModalOpen(true);
                              }}
                              data-testid={`edit-provider-${prov.id}`}
                            >
                              <IconEdit size={14} />
                            </ActionIcon>
                          </Tooltip>
                          <Tooltip
                            label={
                              isInUse ? t('providers.deleteInUseTooltip') : t('common.delete')
                            }
                          >
                            <ActionIcon
                              size="sm"
                              variant="subtle"
                              color="red"
                              aria-label={t('common.delete')}
                              disabled={isInUse}
                              onClick={() => setDeleteTarget(prov)}
                              data-testid={`delete-provider-${prov.id}`}
                            >
                              <IconTrash size={14} />
                            </ActionIcon>
                          </Tooltip>
                        </Group>
                      </Table.Td>
                    </Table.Tr>
                  );
                })}
              </Table.Tbody>
            </Table>
          </Table.ScrollContainer>
        )}
      </Paper>

      <ProviderFormModal
        opened={formModalOpen}
        onClose={() => setFormModalOpen(false)}
        botId={activeBotId}
        editingProvider={editingProvider}
        onSaved={() => void loadProviders()}
      />

      {deleteTarget ? (
        <LlmDeleteConfirmModal
          opened={deleteTarget !== null}
          onClose={() => setDeleteTarget(null)}
          title={t('providers.deleteConfirmTitle')}
          targetName={`${deleteTarget.name} (${deleteTarget.model})`}
          description={t('providers.deleteConfirmMsg', { name: deleteTarget.name })}
          confirmLabel={t('common.delete')}
          cancelLabel={t('common.cancel')}
          mode={(deleteTarget.bound_roles ?? []).length > 0 ? 'blocked' : 'delete'}
          warningText={
            (deleteTarget.bound_roles ?? []).length > 0
              ? t('providers.deleteInUseTooltip')
              : undefined
          }
          loading={deleting}
          onConfirm={handleConfirmDelete}
          testId="provider-delete-modal"
        />
      ) : null}
    </Stack>
  );
}
