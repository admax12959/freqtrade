import { useCallback, useEffect, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  Code,
  Group,
  Modal,
  NumberInput,
  PasswordInput,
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
import { llmApi } from '@/core/api/llmApi';
import { runOptimisticEntityMutation } from '@/core/api/optimistic';
import { useProbeBusy } from '@/core/api/probeGate';
import {
  COLAB_LLAMA_CPP_PRESET,
  type ProviderCreatePayload,
  type ProviderOut,
  type ProviderTestOut,
  type ProviderUpdatePayload,
  type ResponseFormatMode,
  type RoleSlot,
} from '@/core/api/types';
import { formatNullableMs } from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useBotStore } from '@/store/botStore';
import { useLlmStore } from '@/store/llmStore';
import {
  errorBadgeColor,
  extractApiError,
  isAbortError,
  LLM_RESPONSE_FORMATS,
  LLM_ROLE_SLOTS,
} from '@/components/llm/formatters';

interface ProviderFormValues {
  name: string;
  base_url: string;
  model: string;
  api_key: string;
  clear_api_key: boolean;
  role_slot: RoleSlot;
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
  role_slot: 'fast',
  response_format_mode: 'json_object',
  send_chat_template_kwargs: false,
  timeout_connect_s: 5,
  timeout_read_s: 45,
  max_tokens: 1024,
  rpm_limit: 60,
  daily_token_limit: 2_000_000,
};

const EMPTY_PROVIDERS: ProviderOut[] = [];

export function LlmProvidersPage() {
  const { t } = useTranslation('llm');
  const activeBotId = useBotStore((s) => s.activeBotId);
  const providers = useLlmStore(
    (s) => (activeBotId ? s.byBot[activeBotId]?.providers : undefined) ?? EMPTY_PROVIDERS,
  );
  const fetchProviders = useLlmStore((s) => s.fetchProviders);
  const fetchStatus = useLlmStore((s) => s.fetchStatus);
  const setProviderActiveLocal = useLlmStore((s) => s.setProviderActiveLocal);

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

  const loadProviders = useCallback(async () => {
    if (!activeBotId) {
      return;
    }
    setLoading(true);
    setError(null);
    try {
      await fetchProviders(activeBotId);
    } catch (err) {
      if (!isAbortError(err)) {
        setError(extractApiError(err, t('common.unknownError')));
      }
    } finally {
      setLoading(false);
    }
  }, [activeBotId, fetchProviders, t]);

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
      role_slot: COLAB_LLAMA_CPP_PRESET.role_slot ?? 'fast',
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
        role_slot: COLAB_LLAMA_CPP_PRESET.role_slot ?? 'fast',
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
      role_slot: provider.role_slot,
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
          role_slot: values.role_slot,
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
          role_slot: values.role_slot,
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
        message: extractApiError(err, t('common.unknownError')),
      });
    } finally {
      setSaving(false);
    }
  });

  const handleActivate = async (provider: ProviderOut) => {
    if (!activeBotId || provider.is_active) {
      return;
    }
    const prevActiveId = providers.find((p) => p.is_active)?.id ?? null;

    await runOptimisticEntityMutation({
      entityKey: `llm-provider-activate:${activeBotId}`,
      applyOptimistic: () => {
        setProviderActiveLocal(activeBotId, provider.id, true);
      },
      rollbackEntity: () => {
        if (prevActiveId) {
          setProviderActiveLocal(activeBotId, prevActiveId, true);
        } else {
          setProviderActiveLocal(activeBotId, provider.id, false);
        }
      },
      execute: () => llmApi.activateProvider(activeBotId, provider.id),
      onSuccess: () => {
        notifications.show({
          color: 'teal',
          title: t('providers.activateSuccessTitle'),
          message: t('providers.activateSuccessMsg', { name: provider.name }),
        });
        void fetchProviders(activeBotId);
        void fetchStatus(activeBotId);
      },
      errorTitle: t('providers.activateRollbackTitle'),
    });
  };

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
          message: extractApiError(err, t('common.unknownError')),
        });
      }
    } finally {
      setTestingProviderId(null);
    }
  };

  const handleDelete = (provider: ProviderOut) => {
    if (!activeBotId) {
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
            message: extractApiError(err, t('common.unknownError')),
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
      <Group justify="space-between" align="flex-start" wrap="wrap" gap="sm">
        <Stack gap={2} miw={0}>
          <Title order={3}>{t('providers.title')}</Title>
          <Text size="sm" c="dimmed">
            {t('providers.subtitle')}
          </Text>
        </Stack>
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
              <Badge variant="outline" size="sm" color={testResult.result.ok ? 'teal' : 'red'}>
                {t('providers.testHttpStatus')}: {testResult.result.http_status ?? '—'}
              </Badge>
              <Badge variant="light" size="sm" color="blue">
                {t('providers.testLatency')}: {formatNullableMs(testResult.result.latency_ms)}
              </Badge>
              <Badge
                variant="light"
                size="sm"
                color={testResult.result.json_supported ? 'teal' : 'orange'}
              >
                {t('providers.testJsonSupported')}:{' '}
                {testResult.result.json_supported ? t('common.yes') : t('common.no')}
              </Badge>
              <Badge
                variant="light"
                size="sm"
                color={errorBadgeColor(testResult.result.error_class)}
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
          <Table.ScrollContainer minWidth={880}>
            <Table striped highlightOnHover verticalSpacing="xs">
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>{t('providers.columns.name')}</Table.Th>
                  <Table.Th>{t('providers.columns.roleSlot')}</Table.Th>
                  <Table.Th>{t('providers.columns.model')}</Table.Th>
                  <Table.Th>{t('providers.columns.baseUrl')}</Table.Th>
                  <Table.Th>{t('providers.columns.apiKey')}</Table.Th>
                  <Table.Th>{t('providers.columns.protocol')}</Table.Th>
                  <Table.Th>{t('providers.columns.limits')}</Table.Th>
                  <Table.Th>{t('providers.columns.actions')}</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {providers.map((prov) => (
                  <Table.Tr key={prov.id} data-testid={`provider-row-${prov.id}`}>
                    <Table.Td>
                      <Group gap="xs" wrap="nowrap">
                        <Text size="sm" fw={600} truncate="end" maw={180}>
                          {prov.name}
                        </Text>
                        {prov.is_active ? (
                          <Badge size="xs" color="teal" variant="filled">
                            {t('common.active')}
                          </Badge>
                        ) : null}
                      </Group>
                    </Table.Td>
                    <Table.Td>
                      <Badge size="xs" variant="light" color="blue">
                        {prov.role_slot}
                      </Badge>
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
                      <Group gap={6} wrap="nowrap">
                        <Badge
                          size="xs"
                          variant="light"
                          color={prov.has_api_key ? 'teal' : 'gray'}
                        >
                          {prov.has_api_key
                            ? t('providers.apiKeySet')
                            : t('providers.apiKeyEmpty')}
                        </Badge>
                        {prov.api_key_masked ? <Code>{prov.api_key_masked}</Code> : null}
                      </Group>
                    </Table.Td>
                    <Table.Td>
                      <Stack gap={2}>
                        <Badge size="xs" variant="outline" w="fit-content">
                          {prov.response_format_mode}
                        </Badge>
                        <Text size="xs" c="dimmed">
                          {prov.send_chat_template_kwargs
                            ? t('providers.chatTemplateKwargsOn')
                            : t('providers.chatTemplateKwargsOff')}
                        </Text>
                      </Stack>
                    </Table.Td>
                    <Table.Td>
                      <Stack gap={2}>
                        <Text size="xs" ff="monospace">
                          {t('providers.limitsSummary', {
                            connect: prov.timeout_connect_s,
                            read: prov.timeout_read_s,
                            maxTokens: prov.max_tokens,
                            rpm: prov.rpm_limit,
                          })}
                        </Text>
                        <Text size="xs" c="dimmed" ff="monospace">
                          {t('providers.dailyLimit', {
                            limit: prov.daily_token_limit.toLocaleString(),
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
                        <Button
                          size="compact-xs"
                          variant={prov.is_active ? 'subtle' : 'light'}
                          color="teal"
                          disabled={prov.is_active}
                          onClick={() => void handleActivate(prov)}
                          data-testid={`activate-provider-${prov.id}`}
                        >
                          {prov.is_active ? t('common.active') : t('common.activate')}
                        </Button>
                        <Tooltip label={t('common.edit')}>
                          <ActionIcon
                            size="sm"
                            variant="default"
                            aria-label={t('common.edit')}
                            onClick={() => openEditModal(prov)}
                          >
                            <IconEdit size={14} />
                          </ActionIcon>
                        </Tooltip>
                        <Tooltip
                          label={
                            prov.is_active
                              ? t('providers.deleteActiveTooltip')
                              : t('common.delete')
                          }
                        >
                          <ActionIcon
                            size="sm"
                            variant="subtle"
                            color="red"
                            aria-label={t('common.delete')}
                            disabled={prov.is_active}
                            onClick={() => handleDelete(prov)}
                          >
                            <IconTrash size={14} />
                          </ActionIcon>
                        </Tooltip>
                      </Group>
                    </Table.Td>
                  </Table.Tr>
                ))}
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
      >
        <form onSubmit={handleSubmit}>
          <Stack gap="sm">
            <Card withBorder radius="sm" p="xs">
              <Group justify="space-between" align="center" wrap="wrap" gap="xs">
                <Stack gap={2} miw={0}>
                  <Text size="xs" fw={600}>
                    {t('providers.modal.presetButton')}
                  </Text>
                  <Text size="xs" c="dimmed" ff="monospace">
                    {t('providers.modal.presetHint')}
                  </Text>
                </Stack>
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
            </Card>

            <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
              <TextInput
                label={t('providers.modal.nameLabel')}
                placeholder={t('providers.modal.namePlaceholder')}
                required
                {...form.getInputProps('name')}
              />
              <Select
                label={t('providers.modal.roleSlotLabel')}
                data={LLM_ROLE_SLOTS.map((slot) => ({
                  value: slot,
                  label: t(`roleSlots.${slot}`),
                }))}
                allowDeselect={false}
                {...form.getInputProps('role_slot')}
              />
            </SimpleGrid>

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
              <Alert color="blue" variant="light" p="xs">
                <Stack gap="xs">
                  <Text size="xs">{t('providers.modal.apiKeyEditNote')}</Text>
                  <Checkbox
                    size="xs"
                    label={t('providers.modal.clearApiKeyLabel')}
                    {...form.getInputProps('clear_api_key', { type: 'checkbox' })}
                  />
                </Stack>
              </Alert>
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
                min={1}
                max={60}
                {...form.getInputProps('timeout_connect_s')}
              />
              <NumberInput
                label={t('providers.modal.timeoutReadLabel')}
                min={5}
                max={300}
                {...form.getInputProps('timeout_read_s')}
              />
              <NumberInput
                label={t('providers.modal.maxTokensLabel')}
                min={64}
                max={32768}
                step={128}
                {...form.getInputProps('max_tokens')}
              />
              <NumberInput
                label={t('providers.modal.rpmLimitLabel')}
                min={1}
                max={10000}
                {...form.getInputProps('rpm_limit')}
              />
              <NumberInput
                label={t('providers.modal.dailyTokenLimitLabel')}
                min={1000}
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
