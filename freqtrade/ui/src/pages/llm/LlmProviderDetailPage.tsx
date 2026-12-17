import { useCallback, useEffect, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Code,
  CopyButton,
  Divider,
  Group,
  Paper,
  Progress,
  SimpleGrid,
  Skeleton,
  Stack,
  Text,
  Tooltip,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconCheck,
  IconCopy,
  IconEdit,
  IconExternalLink,
  IconPlugConnected,
  IconTrash,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useNavigate, useParams } from 'react-router-dom';
import {
  circuitBadgeColor,
  errorBadgeColor,
  formatCircuitLabel,
  formatErrorClassLabel,
  formatUtcTimestamp,
  isAbortError,
  isProviderUnhealthy,
} from '@/components/llm/formatters';
import { LlmDeleteConfirmModal } from '@/components/llm/LlmDeleteConfirmModal';
import { parseLlmStructuredError } from '@/components/llm/LlmErrorHelpers';
import { LlmPageHeader } from '@/components/llm/LlmPageHeader';
import { ProviderFormModal } from '@/components/llm/ProviderFormModal';
import { llmApi } from '@/core/api/llmApi';
import { useProbeBusy } from '@/core/api/probeGate';
import type { ProviderOut, ProviderTestOut } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableMs } from '@/core/state/selectors';
import { useBotStore } from '@/store/botStore';

export function LlmProviderDetailPage() {
  const { t } = useTranslation('llm');
  const navigate = useNavigate();
  const { providerId } = useParams<{ providerId: string }>();

  const activeBotId = useBotStore((s) => s.activeBotId);
  const probeBusy = useProbeBusy(activeBotId);

  const [provider, setProvider] = useState<ProviderOut | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<ProviderTestOut | null>(null);

  const [editOpen, setEditOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const loadDetail = useCallback(async () => {
    if (!activeBotId || !providerId) {
      return;
    }
    setLoading(true);
    setError(null);
    const token = resourceCoordinator.begin(`llm-provider-detail:${activeBotId}`, activeBotId);
    try {
      const detail = await llmApi.getProvider(activeBotId, providerId, { signal: token.signal });
      if (resourceCoordinator.isCurrent(token)) {
        setProvider(detail);
      }
    } catch (err) {
      if (!isAbortError(err) && resourceCoordinator.isCurrent(token)) {
        setError(parseLlmStructuredError(err, t).message);
      }
    } finally {
      if (resourceCoordinator.isCurrent(token)) {
        setLoading(false);
      }
    }
  }, [activeBotId, providerId, t]);

  useEffect(() => {
    void loadDetail();
    return () => {
      if (activeBotId) {
        resourceCoordinator.abort(`llm-provider-detail:${activeBotId}`);
      }
    };
  }, [activeBotId, loadDetail]);

  const handleTest = async () => {
    if (!activeBotId || !provider || probeBusy) {
      return;
    }
    setTesting(true);
    setTestResult(null);
    try {
      const res = await llmApi.testProvider(activeBotId, provider.id);
      setTestResult(res);
    } catch (err) {
      if (!isAbortError(err)) {
        notifications.show({
          color: 'red',
          message: parseLlmStructuredError(err, t).message,
        });
      }
    } finally {
      setTesting(false);
    }
  };

  const handleConfirmDelete = async () => {
    if (!activeBotId || !provider) {
      return;
    }
    setDeleting(true);
    try {
      await llmApi.deleteProvider(activeBotId, provider.id);
      notifications.show({
        color: 'teal',
        message: t('providers.deleteSuccess', { name: provider.name }),
      });
      setDeleteOpen(false);
      navigate('/llm/providers');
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

  if (loading && !provider) {
    return (
      <Stack gap="md" data-testid="llm-provider-detail-page">
        <Skeleton height={44} />
        <Skeleton height={160} />
        <Skeleton height={160} />
      </Stack>
    );
  }

  if (error || !provider) {
    return (
      <Stack gap="md" data-testid="llm-provider-detail-page">
        <LlmPageHeader
          title={t('providers.detail.notFound')}
          breadcrumbs={[
            { label: t('providers.title'), to: '/llm/providers' },
            { label: providerId ?? '' },
          ]}
        />
        <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{error ?? t('providers.detail.notFound')}</Text>
        </Alert>
      </Stack>
    );
  }

  const boundRoles = provider.bound_roles ?? [];
  const isInUse = boundRoles.length > 0;
  const circuitState = provider.circuit_state || 'CLOSED';
  const ratio = Number.isFinite(provider.daily_token_ratio) ? provider.daily_token_ratio : 0;
  const quotaPct = Math.round(ratio * 100);
  const quotaColor = quotaPct >= 100 ? 'red' : quotaPct >= 85 ? 'yellow' : 'blue';

  return (
    <Stack gap="lg" miw={0} data-testid="llm-provider-detail-page">
      <LlmPageHeader
        title={provider.name}
        breadcrumbs={[
          { label: t('providers.title'), to: '/llm/providers' },
          { label: provider.name },
        ]}
        badges={
          <Badge
            size="sm"
            variant={circuitState === 'CLOSED' ? 'light' : 'filled'}
            color={circuitBadgeColor(circuitState)}
          >
            {formatCircuitLabel(circuitState, t)}
          </Badge>
        }
        actions={
          <>
            <Button
              type="button"
              size="xs"
              variant="light"
              color="blue"
              leftSection={<IconPlugConnected size={14} />}
              disabled={probeBusy}
              loading={testing}
              onClick={() => void handleTest()}
              data-testid="detail-test-provider-btn"
            >
              {testing ? t('providers.testing') : t('providers.testButton')}
            </Button>
            <Button
              type="button"
              size="xs"
              variant="default"
              leftSection={<IconEdit size={14} />}
              onClick={() => setEditOpen(true)}
              data-testid="detail-edit-provider-btn"
            >
              {t('common.edit')}
            </Button>
            <Tooltip label={isInUse ? t('providers.deleteInUseTooltip') : t('common.delete')}>
              <Button
                type="button"
                size="xs"
                variant="subtle"
                color="red"
                leftSection={<IconTrash size={14} />}
                disabled={isInUse}
                onClick={() => setDeleteOpen(true)}
                data-testid="detail-delete-provider-btn"
              >
                {t('common.delete')}
              </Button>
            </Tooltip>
          </>
        }
      />

      {isProviderUnhealthy(provider) ||
      (provider.consecutive_failures ?? 0) > 0 ||
      provider.last_error_class ? (
        <Alert
          color={circuitState === 'OPEN' ? 'red' : 'orange'}
          variant="light"
          icon={<IconAlertTriangle size={16} />}
          title={t('providers.unhealthyWarningTitle', {
            state: formatCircuitLabel(circuitState, t),
          })}
          data-testid="provider-detail-unhealthy-alert"
        >
          <Text size="sm">
            {t('providers.unhealthyWarningDesc', {
              name: provider.name,
              failures: provider.consecutive_failures ?? 0,
              detail:
                provider.last_error_detail ||
                (provider.last_error_class
                  ? formatErrorClassLabel(provider.last_error_class, t)
                  : t('providers.unhealthyDefaultReason')),
            })}
          </Text>
        </Alert>
      ) : null}

      {testResult ? (
        <Alert
          color={testResult.ok ? 'teal' : 'red'}
          variant="light"
          withCloseButton
          onClose={() => setTestResult(null)}
          icon={testResult.ok ? <IconCheck size={16} /> : <IconAlertTriangle size={16} />}
          title={
            testResult.ok
              ? t('providers.testResultTitleOk', { name: provider.name })
              : t('providers.testResultTitleFail', { name: provider.name })
          }
          data-testid="provider-test-result-alert"
        >
          <Stack gap="xs">
            <Group gap="xs" wrap="wrap">
              <Badge variant="outline" size="sm" color={testResult.ok ? 'teal' : 'red'}>
                {t('providers.testHttpStatus')}: {testResult.http_status ?? '—'}
              </Badge>
              <Badge variant="light" size="sm" color="blue">
                {t('providers.testLatency')}: {formatNullableMs(testResult.latency_ms)}
              </Badge>
              <Badge variant="light" size="sm" color={testResult.json_supported ? 'teal' : 'orange'}>
                {t('providers.testJsonSupported')}:{' '}
                {testResult.json_supported ? t('common.yes') : t('common.no')}
              </Badge>
              <Badge variant="light" size="sm" color={errorBadgeColor(testResult.error_class)}>
                {t('providers.testErrorClass')}: {testResult.error_class}
              </Badge>
            </Group>
            <Text size="sm">{testResult.message}</Text>
          </Stack>
        </Alert>
      ) : null}

      {/* Section 1: Endpoint & Protocol */}
      <Paper withBorder radius="md" p="md">
        <Stack gap="md">
          <Text size="sm" fw={600}>
            {t('providers.detail.connectionTitle')}
          </Text>
          <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="md">
            <Stack gap={2} miw={0}>
              <Text size="xs" c="dimmed">
                {t('providers.modal.baseUrlLabel')}
              </Text>
              <Group gap={4} wrap="nowrap">
                <Code style={{ wordBreak: 'break-all' }}>{provider.base_url}</Code>
                <CopyButton value={provider.base_url} timeout={1500}>
                  {({ copied, copy }) => (
                    <Tooltip label={copied ? t('common.copied') : t('common.copy')}>
                      <ActionIcon size="xs" variant="subtle" color="gray" onClick={copy}>
                        {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
                      </ActionIcon>
                    </Tooltip>
                  )}
                </CopyButton>
              </Group>
            </Stack>

            <Stack gap={2} miw={0}>
              <Text size="xs" c="dimmed">
                {t('providers.modal.modelLabel')}
              </Text>
              <Text size="sm" fw={600} ff="monospace">
                {provider.model}
              </Text>
            </Stack>

            <Stack gap={2} miw={0}>
              <Text size="xs" c="dimmed">
                {t('providers.modal.apiKeyLabel')}
              </Text>
              <Text size="sm" ff="monospace">
                {provider.has_api_key ? provider.api_key_masked || '********' : t('common.none')}
              </Text>
            </Stack>

            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('providers.modal.responseFormatLabel')}
              </Text>
              <Text size="sm">{t(`responseFormats.${provider.response_format_mode}`)}</Text>
            </Stack>

            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('providers.modal.sendChatTemplateLabel')}
              </Text>
              <Text size="sm">
                {provider.send_chat_template_kwargs ? t('common.yes') : t('common.no')}
              </Text>
            </Stack>

            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('providers.detail.updatedAt')}
              </Text>
              <Text size="xs" ff="monospace">
                {formatUtcTimestamp(provider.updated_at)}
              </Text>
            </Stack>
          </SimpleGrid>
        </Stack>
      </Paper>

      {/* Section 2: Limits & Quota */}
      <Paper withBorder radius="md" p="md">
        <Stack gap="md">
          <Text size="sm" fw={600}>
            {t('providers.detail.limitsTitle')}
          </Text>
          <SimpleGrid cols={{ base: 2, sm: 3, lg: 5 }} spacing="md">
            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('providers.modal.timeoutConnectLabel')}
              </Text>
              <Text size="sm" fw={600} ff="monospace">
                {provider.timeout_connect_s}s
              </Text>
            </Stack>
            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('providers.modal.timeoutReadLabel')}
              </Text>
              <Text size="sm" fw={600} ff="monospace">
                {provider.timeout_read_s}s
              </Text>
            </Stack>
            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('providers.modal.maxTokensLabel')}
              </Text>
              <Text size="sm" fw={600} ff="monospace">
                {provider.max_tokens}
              </Text>
            </Stack>
            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('providers.modal.rpmLimitLabel')}
              </Text>
              <Text size="sm" fw={600} ff="monospace">
                {provider.rpm_limit}
              </Text>
            </Stack>
            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('providers.modal.dailyTokenLimitLabel')}
              </Text>
              <Text size="sm" fw={600} ff="monospace">
                {provider.daily_token_limit.toLocaleString()}
              </Text>
            </Stack>
          </SimpleGrid>

          <Divider />

          <Stack gap={6}>
            <Group justify="space-between">
              <Text size="xs" c="dimmed">
                {t('providers.quotaCol')}
              </Text>
              <Text size="xs" ff="monospace">
                {t('providers.quotaDetail', {
                  requests: provider.today_requests ?? 0,
                  tokens: provider.today_tokens ?? 0,
                  pct: quotaPct,
                })}
              </Text>
            </Group>
            <Progress value={Math.max(0, Math.min(100, quotaPct))} size="sm" color={quotaColor} />
          </Stack>
        </Stack>
      </Paper>

      {/* Section 3: Bound Strategy Roles */}
      <Paper withBorder radius="md" p="md">
        <Group justify="space-between" align="center" mb="sm">
          <Text size="sm" fw={600}>
            {t('providers.boundRolesCol')}
          </Text>
          <Button
            type="button"
            size="compact-xs"
            variant="subtle"
            rightSection={<IconExternalLink size={12} />}
            onClick={() => navigate('/llm/prompts?tab=bindings')}
          >
            {t('providers.detail.manageBindings')}
          </Button>
        </Group>
        {boundRoles.length === 0 ? (
          <Text size="sm" c="dimmed">
            {t('providers.unbound')}
          </Text>
        ) : (
          <Group gap="xs" wrap="wrap">
            {boundRoles.map((roleLabel) => (
              <Badge key={roleLabel} size="sm" variant="light" color="teal">
                {roleLabel}
              </Badge>
            ))}
          </Group>
        )}
      </Paper>

      <ProviderFormModal
        opened={editOpen}
        onClose={() => setEditOpen(false)}
        botId={activeBotId}
        editingProvider={provider}
        onSaved={(updated) => setProvider(updated)}
      />

      <LlmDeleteConfirmModal
        opened={deleteOpen}
        onClose={() => setDeleteOpen(false)}
        title={t('providers.deleteConfirmTitle')}
        targetName={`${provider.name} (${provider.model})`}
        description={t('providers.deleteConfirmMsg', { name: provider.name })}
        confirmLabel={t('common.delete')}
        cancelLabel={t('common.cancel')}
        mode={isInUse ? 'blocked' : 'delete'}
        warningText={isInUse ? t('providers.deleteInUseTooltip') : undefined}
        loading={deleting}
        onConfirm={handleConfirmDelete}
        testId="provider-delete-modal"
      />
    </Stack>
  );
}
