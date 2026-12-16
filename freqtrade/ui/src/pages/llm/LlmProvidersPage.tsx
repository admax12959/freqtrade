import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  Group,
  Modal,
  NumberInput,
  PasswordInput,
  Progress,
  Select,
  SimpleGrid,
  Skeleton,
  Stack,
  Switch,
  Table,
  Text,
  TextInput,
  Title,
  Tooltip,
} from '@mantine/core';
import { useForm } from '@mantine/form';
import { modals } from '@mantine/modals';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconBolt,
  IconCheck,
  IconEdit,
  IconPlugConnected,
  IconPlus,
  IconRefresh,
  IconTrash,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { LlmPreflightHeader } from '@/components/llm/LlmPreflightHeader';
import {
  circuitBadgeColor,
  errorBadgeColor,
  extractApiError,
  isAbortError,
  LLM_RESPONSE_FORMATS,
} from '@/components/llm/formatters';
import { ApiError } from '@/core/api/client';
import { llmApi } from '@/core/api/llmApi';
import { useProbeBusy } from '@/core/api/probeGate';
import {
  COLAB_LLAMA_CPP_PRESET,
  type ProviderCreatePayload,
  type ProviderOut,
  type ProviderTestOut,
  type ProviderUpdatePayload,
  type ResponseFormatMode,
  type StructuredApiErrorPayload,
} from '@/core/api/types';
import { formatNullableMs } from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useBotStore } from '@/store/botStore';
import { useLlmStore } from '@/store/llmStore';

interface ProviderFormValues {
  name: string;
  base_url: string;
  model: string;
  api_key: string;
  clear_api_key: boolean;
  response_format_mode: ResponseFormatMode;
  send_chat_template_kwargs: boolean;
  timeout_connect_s: number;
  timeout_read_s: number;
  max_tokens: number;
  rpm_limit: number;
  daily_token_limit: number;
}

const DEFAULT_FORM_VALUES: ProviderFormValues = {
  name: '',
  base_url: 'http://127.0.0.1:8001/v1',
  model: '',
  api_key: '',
  clear_api_key: false,
  response_format_mode: 'json_object',
  send_chat_template_kwargs: false,
  timeout_connect_s: 5,
  timeout_read_s: 45,
  max_tokens: 1024,
  rpm_limit: 60,
  daily_token_limit: 2_000_000,
};

const EMPTY_PROVIDERS: ProviderOut[] = [];

function resolveProviderError(
  err: unknown,
  t: (key: string, opts?: Record<string, unknown>) => string,
): string {
  if (err instanceof ApiError) {
    const payload = err.payload as StructuredApiErrorPayload | undefined;
    if (payload?.code) {
      const translated = t(`errors.${payload.code}`, { defaultValue: '' });
      if (translated) {
        return translated;
      }
    }
  }
  return extractApiError(err, t('common.unknownError'));
}

export function LlmProvidersPage() {
  const { t } = useTranslation('llm');
  const activeBotId = useBotStore((s) => s.activeBotId);
  const providers = useLlmStore(
    (s) => (activeBotId ? s.byBot[activeBotId]?.providers : undefined) ?? EMPTY_PROVIDERS,
  );
  const fetchProviders = useLlmStore((s) => s.fetchProviders);
  const fetchStatus = useLlmStore((s) => s.fetchStatus);

  const probeBusy = useProbeBusy(activeBotId);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [modalOpened, setModalOpened] = useState(false);
  const [editingProvider, setEditingProvider] = useState<ProviderOut | null>(null);
  const [saving, setSaving] = useState(false);
  const [testingProviderId, setTestingProviderId] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<{
    providerName: string;
    result: ProviderTestOut;
  } | null>(null);

  const showSkeleton = useDelayedBusy(loading && providers.length === 0);

  const form = useForm<ProviderFormValues>({
    initialValues: DEFAULT_FORM_VALUES,
    validate: {
      name: (v) => (v.trim() ? null : t('providers.modal.validationRequired')),
      base_url: (v) =>
        /^https?:\/\/.+/.test(v.trim()) ? null : t('providers.modal.validationUrl'),
      model: (v) => (v.trim() ? null : t('providers.modal.validationRequired')),
    },
  });

  const isActivationKeyDirty = useMemo(() => {
    if (!editingProvider) {
      return false;
    }
    return (
      form.values.model.trim() !== editingProvider.model ||
      form.values.base_url.trim() !== editingProvider.base_url ||
      form.values.response_format_mode !== editingProvider.response_format_mode ||
      form.values.send_chat_template_kwargs !== editingProvider.send_chat_template_kwargs ||
      Number(form.values.max_tokens) !== editingProvider.max_tokens
    );
  }, [
    editingProvider,
    form.values.base_url,
    form.values.max_tokens,
    form.values.model,
    form.values.response_format_mode,
    form.values.send_chat_template_kwargs,
  ]);

  const loadProviders = useCallback(async () => {
    if (!activeBotId) {
      return;
    }
    setLoading(true);
    setError(null);
    try {
      await Promise.all([fetchProviders(activeBotId), fetchStatus(activeBotId)]);
    } catch (err) {
      if (!isAbortError(err)) {
        setError(resolveProviderError(err, t));
      }
    } finally {
      setLoading(false);
    }
  }, [activeBotId, fetchProviders, fetchStatus, t]);

  useEffect(() => {
    setTestResult(null);
    void loadProviders();
  }, [loadProviders]);

  const applyColabPreset = () => {
    form.setValues({
      ...DEFAULT_FORM_VALUES,
      name: COLAB_LLAMA_CPP_PRESET.name,
      base_url: COLAB_LLAMA_CPP_PRESET.base_url,
      model: COLAB_LLAMA_CPP_PRESET.model,
      api_key: '',
      clear_api_key: editingProvider !== null,
      response_format_mode: COLAB_LLAMA_CPP_PRESET.response_format_mode ?? 'json_object',
      send_chat_template_kwargs: COLAB_LLAMA_CPP_PRESET.send_chat_template_kwargs ?? false,
      timeout_connect_s: COLAB_LLAMA_CPP_PRESET.timeout_connect_s ?? 5,
      timeout_read_s: COLAB_LLAMA_CPP_PRESET.timeout_read_s ?? 45,
      max_tokens: COLAB_LLAMA_CPP_PRESET.max_tokens ?? 1024,
      rpm_limit: COLAB_LLAMA_CPP_PRESET.rpm_limit ?? 60,
      daily_token_limit: COLAB_LLAMA_CPP_PRESET.daily_token_limit ?? 2_000_000,
    });
  };

  const openCreateModal = (withColabPreset = false) => {
    setEditingProvider(null);
    form.reset();
    if (withColabPreset) {
      form.setValues({
        ...DEFAULT_FORM_VALUES,
        name: COLAB_LLAMA_CPP_PRESET.name,
        base_url: COLAB_LLAMA_CPP_PRESET.base_url,
        model: COLAB_LLAMA_CPP_PRESET.model,
        api_key: '',
        clear_api_key: false,
        response_format_mode: COLAB_LLAMA_CPP_PRESET.response_format_mode ?? 'json_object',
        send_chat_template_kwargs: COLAB_LLAMA_CPP_PRESET.send_chat_template_kwargs ?? false,
        timeout_connect_s: COLAB_LLAMA_CPP_PRESET.timeout_connect_s ?? 5,
        timeout_read_s: COLAB_LLAMA_CPP_PRESET.timeout_read_s ?? 45,
        max_tokens: COLAB_LLAMA_CPP_PRESET.max_tokens ?? 1024,
        rpm_limit: COLAB_LLAMA_CPP_PRESET.rpm_limit ?? 60,
        daily_token_limit: COLAB_LLAMA_CPP_PRESET.daily_token_limit ?? 2_000_000,
      });
    }
    setModalOpened(true);
  };

  const openEditModal = (provider: ProviderOut) => {
    setEditingProvider(provider);
    form.setValues({
      name: provider.name,
      base_url: provider.base_url,
      model: provider.model,
      api_key: '',
      clear_api_key: false,
      response_format_mode: provider.response_format_mode,
      send_chat_template_kwargs: provider.send_chat_template_kwargs,
      timeout_connect_s: provider.timeout_connect_s,
      timeout_read_s: provider.timeout_read_s,
      max_tokens: provider.max_tokens,
      rpm_limit: provider.rpm_limit,
      daily_token_limit: provider.daily_token_limit,
    });
    setModalOpened(true);
  };

  const handleSubmit = form.onSubmit(async (values) => {
    if (!activeBotId) {
      return;
    }
    setSaving(true);
    try {
      if (editingProvider) {
        const payload: ProviderUpdatePayload = {
          name: values.name.trim(),
          base_url: values.base_url.trim(),
          model: values.model.trim(),
          response_format_mode: values.response_format_mode,
          send_chat_template_kwargs: values.send_chat_template_kwargs,
          timeout_connect_s: values.timeout_connect_s,
          timeout_read_s: values.timeout_read_s,
          max_tokens: values.max_tokens,
          rpm_limit: values.rpm_limit,
          daily_token_limit: values.daily_token_limit,
        };
        if (values.clear_api_key) {
          payload.api_key = '';
        } else if (values.api_key.trim() !== '') {
          payload.api_key = values.api_key.trim();
        }
        await llmApi.updateProvider(activeBotId, editingProvider.id, payload);
        notifications.show({
          color: 'teal',
          message: t('providers.updateSuccess', { name: values.name.trim() }),
        });
      } else {
        const payload: ProviderCreatePayload = {
          name: values.name.trim(),
          base_url: values.base_url.trim(),
          model: values.model.trim(),
          api_key: values.api_key.trim() || '',
          response_format_mode: values.response_format_mode,
          send_chat_template_kwargs: values.send_chat_template_kwargs,
          timeout_connect_s: values.timeout_connect_s,
          timeout_read_s: values.timeout_read_s,
          max_tokens: values.max_tokens,
          rpm_limit: values.rpm_limit,
          daily_token_limit: values.daily_token_limit,
        };
        await llmApi.createProvider(activeBotId, payload);
        notifications.show({
          color: 'teal',
          message: t('providers.createSuccess', { name: values.name.trim() }),
        });
      }
      setModalOpened(false);
      await fetchProviders(activeBotId);
      void fetchStatus(activeBotId);
    } catch (err) {
      notifications.show({
        color: 'red',
        message: resolveProviderError(err, t),
      });
    } finally {
      setSaving(false);
    }
  });

  const handleTest = async (provider: ProviderOut) => {
    if (!activeBotId || probeBusy) {
      return;
    }
    setTestingProviderId(provider.id);
    setTestResult(null);
    try {
      const result = await llmApi.testProvider(activeBotId, provider.id);
      setTestResult({ providerName: provider.name, result });
    } catch (err) {
      if (!isAbortError(err)) {
        notifications.show({
          color: 'red',
          message: resolveProviderError(err, t),
        });
      }
    } finally {
      setTestingProviderId(null);
    }
  };

  const handleDelete = (provider: ProviderOut) => {
    if (!activeBotId || (provider.bound_roles?.length ?? 0) > 0) {
      return;
    }
    modals.openConfirmModal({
      title: t('providers.deleteConfirmTitle'),
      children: (
        <Text size="sm">{t('providers.deleteConfirmMsg', { name: provider.name })}</Text>
      ),
      labels: { confirm: t('common.delete'), cancel: t('common.cancel') },
      confirmProps: { color: 'red' },
      onConfirm: async () => {
        try {
          await llmApi.deleteProvider(activeBotId, provider.id);
          notifications.show({
            color: 'teal',
            message: t('providers.deleteSuccess', { name: provider.name }),
          });
          await fetchProviders(activeBotId);
          void fetchStatus(activeBotId);
        } catch (err) {
          notifications.show({
            color: 'red',
            message: resolveProviderError(err, t),
          });
        }
      },
    });
  };

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light">
        <Text size="sm">{t('common.noBot')}</Text>
      </Alert>
    );
  }

  return (
    <Stack gap="md" miw={0} data-testid="llm-providers-page">
      <LlmPreflightHeader />

      <Group justify="space-between" align="center" wrap="wrap" gap="sm">
        <Title order={3}>{t('providers.title')}</Title>
        <Group gap="xs" wrap="wrap">
          <Button
            size="xs"
            variant="default"
            leftSection={<IconRefresh size={14} />}
            loading={loading}
            onClick={() => void loadProviders()}
          >
            {t('common.refresh')}
          </Button>
          <Button
            size="xs"
            variant="light"
            color="teal"
            leftSection={<IconBolt size={14} />}
            onClick={() => openCreateModal(true)}
            data-testid="quick-colab-preset-btn"
          >
            {t('providers.quickColabButton')}
          </Button>
          <Button
            size="xs"
            leftSection={<IconPlus size={14} />}
            onClick={() => openCreateModal(false)}
            data-testid="add-provider-btn"
          >
            {t('providers.addButton')}
          </Button>
        </Group>
      </Group>

      {error ? (
        <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{error}</Text>
        </Alert>
      ) : null}

      {probeBusy ? (
        <Alert color="blue" variant="light" icon={<IconPlugConnected size={16} />}>
          <Text size="sm">{t('common.probeBusyHint')}</Text>
        </Alert>
      ) : null}

      {testResult ? (
        <Alert
          color={testResult.result.ok ? 'teal' : 'red'}
          variant="light"
          withCloseButton
          onClose={() => setTestResult(null)}
          icon={testResult.result.ok ? <IconCheck size={16} /> : <IconAlertTriangle size={16} />}
          title={
            testResult.result.ok
              ? t('providers.testResultTitleOk', { name: testResult.providerName })
              : t('providers.testResultTitleFail', { name: testResult.providerName })
          }
          data-testid="provider-test-result-alert"
        >
          <Stack gap="xs">
            <Group gap="xs" wrap="wrap">
              <Badge
                variant="outline"
                size="sm"
                color={testResult.result.ok ? 'teal' : 'red'}
                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
              >
                {t('providers.testHttpStatus')}: {testResult.result.http_status ?? '—'}
              </Badge>
              <Badge
                variant="light"
                size="sm"
                color="blue"
                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
              >
                {t('providers.testLatency')}: {formatNullableMs(testResult.result.latency_ms)}
              </Badge>
              <Badge
                variant="light"
                size="sm"
                color={testResult.result.json_supported ? 'teal' : 'orange'}
                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
              >
                {t('providers.testJsonSupported')}:{' '}
                {testResult.result.json_supported ? t('common.yes') : t('common.no')}
              </Badge>
              <Badge
                variant="light"
                size="sm"
                color={errorBadgeColor(testResult.result.error_class)}
                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
              >
                {t('providers.testErrorClass')}: {testResult.result.error_class}
              </Badge>
            </Group>
            <Text size="sm">{testResult.result.message}</Text>
          </Stack>
        </Alert>
      ) : null}

      <Card withBorder radius="md" p="sm">
        {showSkeleton ? (
          <Stack gap="xs" p="xs">
            <Skeleton height={36} />
            <Skeleton height={36} />
            <Skeleton height={36} />
          </Stack>
        ) : providers.length === 0 ? (
          <Text size="sm" c="dimmed" ta="center" py="lg">
            {t('providers.empty')}
          </Text>
        ) : (
          <Table.ScrollContainer minWidth={820}>
            <Table striped highlightOnHover verticalSpacing="xs">
              <Table.Thead>
                <Table.Tr>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('providers.columns.name')}</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('providers.columns.model')}</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('providers.columns.baseUrl')}</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('providers.boundRolesCol')}</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('providers.circuitCol')}</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('providers.quotaCol')}</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('providers.columns.actions')}</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {providers.map((prov) => {
                  const boundRoles = prov.bound_roles ?? [];
                  const isInUse = boundRoles.length > 0;
                  const circuitState = prov.circuit_state || 'CLOSED';
                  const ratio = Number.isFinite(prov.daily_token_ratio)
                    ? prov.daily_token_ratio
                    : 0;
                  const quotaPct = Math.round(ratio * 100);
                  const quotaColor = quotaPct >= 100 ? 'red' : quotaPct >= 85 ? 'yellow' : 'blue';

                  return (
                    <Table.Tr key={prov.id} data-testid={`provider-row-${prov.id}`}>
                      <Table.Td>
                        <Tooltip label={prov.name}>
                          <Text size="sm" fw={600} truncate="end" maw={180}>
                            {prov.name}
                          </Text>
                        </Tooltip>
                      </Table.Td>
                      <Table.Td>
                        <Tooltip label={prov.model}>
                          <Text size="xs" ff="monospace" truncate="end" maw={200}>
                            {prov.model}
                          </Text>
                        </Tooltip>
                      </Table.Td>
                      <Table.Td>
                        <Tooltip label={prov.base_url}>
                          <Text size="xs" ff="monospace" truncate="end" maw={200}>
                            {prov.base_url}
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
                                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                                data-testid={`provider-bound-role-${prov.id}`}
                              >
                                {roleLabel}
                              </Badge>
                            ))
                          ) : (
                            <Badge
                              size="xs"
                              variant="outline"
                              color="gray"
                              style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                            >
                              {t('providers.unbound')}
                            </Badge>
                          )}
                        </Group>
                      </Table.Td>
                      <Table.Td>
                        <Badge
                          size="xs"
                          variant={circuitState === 'CLOSED' ? 'light' : 'filled'}
                          color={circuitBadgeColor(circuitState)}
                          style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                          data-testid={`provider-circuit-${prov.id}`}
                        >
                          {circuitState}
                        </Badge>
                      </Table.Td>
                      <Table.Td>
                        <Stack gap={2} w={140} data-testid={`provider-quota-${prov.id}`}>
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
                      <Table.Td>
                        <Group gap={4} wrap="nowrap">
                          <Button
                            size="compact-xs"
                            variant="light"
                            color="blue"
                            leftSection={<IconPlugConnected size={12} />}
                            disabled={probeBusy}
                            loading={testingProviderId === prov.id}
                            onClick={() => void handleTest(prov)}
                            data-testid={`test-provider-${prov.id}`}
                          >
                            {testingProviderId === prov.id
                              ? t('providers.testing')
                              : t('providers.testButton')}
                          </Button>
                          <Tooltip label={t('common.edit')}>
                            <ActionIcon
                              size="sm"
                              variant="default"
                              aria-label={t('common.edit')}
                              onClick={() => openEditModal(prov)}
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
                              onClick={() => handleDelete(prov)}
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
      </Card>

      <Modal
        opened={modalOpened}
        onClose={() => setModalOpened(false)}
        size="lg"
        title={
          editingProvider
            ? t('providers.modal.editTitle', { name: editingProvider.name })
            : t('providers.modal.createTitle')
        }
        data-testid="provider-form-modal"
      >
        <form onSubmit={handleSubmit}>
          <Stack gap="sm">
            <Group justify="flex-end">
              <Button
                size="xs"
                variant="light"
                color="teal"
                leftSection={<IconBolt size={14} />}
                onClick={applyColabPreset}
                data-testid="modal-colab-preset-btn"
              >
                {t('providers.modal.presetButton')}
              </Button>
            </Group>

            {isActivationKeyDirty ? (
              <Alert
                color="yellow"
                variant="light"
                icon={<IconAlertTriangle size={16} />}
                data-testid="activation-key-warning"
              >
                <Text size="xs">{t('providers.activationKeyInvalidationWarn')}</Text>
              </Alert>
            ) : null}

            <TextInput
              label={t('providers.modal.nameLabel')}
              placeholder={t('providers.modal.namePlaceholder')}
              required
              {...form.getInputProps('name')}
            />

            <TextInput
              label={t('providers.modal.baseUrlLabel')}
              placeholder={t('providers.modal.baseUrlPlaceholder')}
              required
              {...form.getInputProps('base_url')}
            />

            <TextInput
              label={t('providers.modal.modelLabel')}
              placeholder={t('providers.modal.modelPlaceholder')}
              required
              {...form.getInputProps('model')}
            />

            <PasswordInput
              label={t('providers.modal.apiKeyLabel')}
              placeholder={
                editingProvider
                  ? t('providers.modal.apiKeyEditPlaceholder')
                  : t('providers.modal.apiKeyCreatePlaceholder')
              }
              disabled={editingProvider !== null && form.values.clear_api_key}
              {...form.getInputProps('api_key')}
            />

            {editingProvider ? (
              <Checkbox
                size="xs"
                label={t('providers.modal.clearApiKeyLabel')}
                {...form.getInputProps('clear_api_key', { type: 'checkbox' })}
              />
            ) : null}

            <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
              <Select
                label={t('providers.modal.responseFormatLabel')}
                data={LLM_RESPONSE_FORMATS.map((mode) => ({
                  value: mode,
                  label: t(`responseFormats.${mode}`),
                }))}
                allowDeselect={false}
                {...form.getInputProps('response_format_mode')}
              />
              <Stack justify="flex-end" pb={4}>
                <Switch
                  label={t('providers.modal.sendChatTemplateLabel')}
                  {...form.getInputProps('send_chat_template_kwargs', { type: 'checkbox' })}
                />
              </Stack>
            </SimpleGrid>

            <SimpleGrid cols={{ base: 2, sm: 3 }} spacing="sm">
              <NumberInput
                label={t('providers.modal.timeoutConnectLabel')}
                min={0.2}
                max={30}
                step={0.5}
                decimalScale={1}
                {...form.getInputProps('timeout_connect_s')}
              />
              <NumberInput
                label={t('providers.modal.timeoutReadLabel')}
                min={1}
                max={120}
                step={1}
                {...form.getInputProps('timeout_read_s')}
              />
              <NumberInput
                label={t('providers.modal.maxTokensLabel')}
                min={32}
                max={8192}
                step={128}
                {...form.getInputProps('max_tokens')}
              />
              <NumberInput
                label={t('providers.modal.rpmLimitLabel')}
                min={1}
                max={6000}
                {...form.getInputProps('rpm_limit')}
              />
              <NumberInput
                label={t('providers.modal.dailyTokenLimitLabel')}
                min={1000}
                max={1_000_000_000}
                step={100000}
                {...form.getInputProps('daily_token_limit')}
              />
            </SimpleGrid>

            <Group justify="flex-end" mt="xs">
              <Button variant="default" onClick={() => setModalOpened(false)}>
                {t('common.cancel')}
              </Button>
              <Button type="submit" loading={saving}>
                {t('common.save')}
              </Button>
            </Group>
          </Stack>
        </form>
      </Modal>
    </Stack>
  );
}
