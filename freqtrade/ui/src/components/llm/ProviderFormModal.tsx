import { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Button,
  Checkbox,
  Collapse,
  Divider,
  Group,
  Modal,
  NumberInput,
  PasswordInput,
  Select,
  SimpleGrid,
  Stack,
  Switch,
  Text,
  TextInput,
  UnstyledButton,
} from '@mantine/core';
import { useForm } from '@mantine/form';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconBolt,
  IconChevronDown,
  IconChevronRight,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { llmApi } from '@/core/api/llmApi';
import {
  COLAB_LLAMA_CPP_PRESET,
  type ProviderOut,
  type ProviderUpdatePayload,
  type ResponseFormatMode,
} from '@/core/api/types';
import { parseLlmStructuredError } from './LlmErrorHelpers';

const LLM_RESPONSE_FORMATS: readonly ResponseFormatMode[] = [
  'json_schema',
  'json_object',
  'none',
];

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

const DEFAULT_VALUES: ProviderFormValues = {
  name: '',
  base_url: '',
  model: '',
  api_key: '',
  clear_api_key: false,
  response_format_mode: 'json_schema',
  send_chat_template_kwargs: true,
  timeout_connect_s: 3.0,
  timeout_read_s: 15.0,
  max_tokens: 512,
  rpm_limit: 60,
  daily_token_limit: 2_000_000,
};

export interface ProviderFormModalProps {
  opened: boolean;
  onClose: () => void;
  botId: string;
  editingProvider?: ProviderOut | null;
  withColabPreset?: boolean;
  onSaved: (provider: ProviderOut) => void;
}

export function ProviderFormModal({
  opened,
  onClose,
  botId,
  editingProvider = null,
  withColabPreset = false,
  onSaved,
}: ProviderFormModalProps) {
  const { t } = useTranslation('llm');
  const [saving, setSaving] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);

  const form = useForm<ProviderFormValues>({
    initialValues: DEFAULT_VALUES,
    validate: {
      name: (v) => (v.trim().length === 0 ? t('providers.modal.validationRequired') : null),
      base_url: (v) => {
        const trimmed = v.trim();
        if (!trimmed) {
          return t('providers.modal.validationRequired');
        }
        if (!/^https?:\/\/.+/i.test(trimmed)) {
          return t('providers.modal.validationUrl');
        }
        return null;
      },
      model: (v) => (v.trim().length === 0 ? t('providers.modal.validationRequired') : null),
    },
  });

  useEffect(() => {
    if (!opened) {
      return;
    }
    setAdvancedOpen(false);
    if (editingProvider) {
      form.setValues({
        name: editingProvider.name,
        base_url: editingProvider.base_url,
        model: editingProvider.model,
        api_key: '',
        clear_api_key: false,
        response_format_mode: editingProvider.response_format_mode,
        send_chat_template_kwargs: editingProvider.send_chat_template_kwargs,
        timeout_connect_s: editingProvider.timeout_connect_s,
        timeout_read_s: editingProvider.timeout_read_s,
        max_tokens: editingProvider.max_tokens,
        rpm_limit: editingProvider.rpm_limit,
        daily_token_limit: editingProvider.daily_token_limit,
      });
    } else if (withColabPreset) {
      form.setValues({
        ...DEFAULT_VALUES,
        name: COLAB_LLAMA_CPP_PRESET.name,
        base_url: COLAB_LLAMA_CPP_PRESET.base_url,
        model: COLAB_LLAMA_CPP_PRESET.model,
        response_format_mode: COLAB_LLAMA_CPP_PRESET.response_format_mode ?? 'json_object',
        send_chat_template_kwargs: COLAB_LLAMA_CPP_PRESET.send_chat_template_kwargs ?? false,
        timeout_connect_s: COLAB_LLAMA_CPP_PRESET.timeout_connect_s ?? 5,
        timeout_read_s: COLAB_LLAMA_CPP_PRESET.timeout_read_s ?? 45,
        max_tokens: COLAB_LLAMA_CPP_PRESET.max_tokens ?? 1024,
        rpm_limit: COLAB_LLAMA_CPP_PRESET.rpm_limit ?? 60,
        daily_token_limit: COLAB_LLAMA_CPP_PRESET.daily_token_limit ?? 2_000_000,
      });
    } else {
      form.setValues(DEFAULT_VALUES);
    }
    form.clearErrors();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opened, editingProvider, withColabPreset]);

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
  }, [editingProvider, form.values]);

  const applyColabPreset = () => {
    form.setValues({
      ...form.values,
      name: COLAB_LLAMA_CPP_PRESET.name,
      base_url: COLAB_LLAMA_CPP_PRESET.base_url,
      model: COLAB_LLAMA_CPP_PRESET.model,
      response_format_mode: COLAB_LLAMA_CPP_PRESET.response_format_mode ?? 'json_object',
      send_chat_template_kwargs: COLAB_LLAMA_CPP_PRESET.send_chat_template_kwargs ?? false,
      timeout_connect_s: COLAB_LLAMA_CPP_PRESET.timeout_connect_s ?? 5,
      timeout_read_s: COLAB_LLAMA_CPP_PRESET.timeout_read_s ?? 45,
      max_tokens: COLAB_LLAMA_CPP_PRESET.max_tokens ?? 1024,
      rpm_limit: COLAB_LLAMA_CPP_PRESET.rpm_limit ?? 60,
      daily_token_limit: COLAB_LLAMA_CPP_PRESET.daily_token_limit ?? 2_000_000,
    });
  };

  const handleSubmit = form.onSubmit(async (values) => {
    setSaving(true);
    try {
      let saved: ProviderOut;
      if (editingProvider) {
        const payload: ProviderUpdatePayload = {
          name: values.name.trim(),
          base_url: values.base_url.trim(),
          model: values.model.trim(),
          response_format_mode: values.response_format_mode,
          send_chat_template_kwargs: values.send_chat_template_kwargs,
          timeout_connect_s: Number(values.timeout_connect_s),
          timeout_read_s: Number(values.timeout_read_s),
          max_tokens: Number(values.max_tokens),
          rpm_limit: Number(values.rpm_limit),
          daily_token_limit: Number(values.daily_token_limit),
        };
        if (values.clear_api_key) {
          payload.api_key = '';
        } else if (values.api_key.trim().length > 0) {
          payload.api_key = values.api_key.trim();
        }
        saved = await llmApi.updateProvider(botId, editingProvider.id, payload);
        notifications.show({
          color: 'teal',
          message: t('providers.updateSuccess', { name: saved.name }),
        });
      } else {
        saved = await llmApi.createProvider(botId, {
          name: values.name.trim(),
          base_url: values.base_url.trim(),
          model: values.model.trim(),
          api_key: values.api_key.trim() || null,
          response_format_mode: values.response_format_mode,
          send_chat_template_kwargs: values.send_chat_template_kwargs,
          timeout_connect_s: Number(values.timeout_connect_s),
          timeout_read_s: Number(values.timeout_read_s),
          max_tokens: Number(values.max_tokens),
          rpm_limit: Number(values.rpm_limit),
          daily_token_limit: Number(values.daily_token_limit),
        });
        notifications.show({
          color: 'teal',
          message: t('providers.createSuccess', { name: saved.name }),
        });
      }
      onClose();
      onSaved(saved);
    } catch (err) {
      notifications.show({
        color: 'red',
        message: parseLlmStructuredError(err, t).message,
      });
    } finally {
      setSaving(false);
    }
  });

  return (
    <Modal
      opened={opened}
      onClose={saving ? () => {} : onClose}
      centered
      size="lg"
      title={
        <Text fw={600} size="md">
          {editingProvider
            ? t('providers.modal.editTitle', { name: editingProvider.name })
            : t('providers.modal.createTitle')}
        </Text>
      }
      data-testid="provider-form-modal"
    >
      <form onSubmit={handleSubmit} autoComplete="off">
        <Stack gap="sm">
          {!editingProvider ? (
            <Group justify="flex-end">
              <Button
                type="button"
                size="xs"
                variant="subtle"
                color="teal"
                leftSection={<IconBolt size={14} />}
                onClick={applyColabPreset}
                data-testid="modal-colab-preset-btn"
              >
                {t('providers.modal.presetButton')}
              </Button>
            </Group>
          ) : null}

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
            name="llm_provider_name"
            label={t('providers.modal.nameLabel')}
            placeholder={t('providers.modal.namePlaceholder')}
            required
            autoComplete="off"
            data-autofocus
            {...form.getInputProps('name')}
          />

          <TextInput
            name="llm_provider_base_url"
            label={t('providers.modal.baseUrlLabel')}
            placeholder={t('providers.modal.baseUrlPlaceholder')}
            required
            spellCheck={false}
            autoCapitalize="none"
            autoComplete="off"
            {...form.getInputProps('base_url')}
          />

          <TextInput
            name="llm_provider_model"
            label={t('providers.modal.modelLabel')}
            placeholder={t('providers.modal.modelPlaceholder')}
            required
            spellCheck={false}
            autoCapitalize="none"
            autoComplete="off"
            data-testid="provider-form-model-input"
            {...form.getInputProps('model')}
          />

          <PasswordInput
            name="llm_provider_api_key"
            label={t('providers.modal.apiKeyLabel')}
            placeholder={
              editingProvider
                ? t('providers.modal.apiKeyEditPlaceholder')
                : t('providers.modal.apiKeyCreatePlaceholder')
            }
            disabled={editingProvider !== null && form.values.clear_api_key}
            autoComplete="new-password"
            data-testid="provider-form-apikey-input"
            {...form.getInputProps('api_key')}
          />

          {editingProvider ? (
            <Checkbox
              size="xs"
              label={t('providers.modal.clearApiKeyLabel')}
              {...form.getInputProps('clear_api_key', { type: 'checkbox' })}
            />
          ) : null}

          <Divider my={4} />

          <Stack gap="xs">
            <UnstyledButton
              type="button"
              onClick={() => setAdvancedOpen((o) => !o)}
              aria-expanded={advancedOpen}
              data-testid="provider-form-advanced-toggle"
            >
              <Group gap={6}>
                {advancedOpen ? <IconChevronDown size={14} /> : <IconChevronRight size={14} />}
                <Text size="sm" fw={500}>
                  {t('providers.modal.advancedSection')}
                </Text>
                <Text size="xs" c="dimmed" ff="monospace">
                  {form.values.response_format_mode} · {form.values.max_tokens} tok · {form.values.rpm_limit} rpm
                </Text>
              </Group>
            </UnstyledButton>

            <Collapse in={advancedOpen}>
              <Stack gap="sm" pt="xs">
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
                  <Stack justify="flex-end" pb={6}>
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
              </Stack>
            </Collapse>
          </Stack>

          <Group justify="flex-end" mt="sm" gap="xs">
            <Button type="button" variant="default" onClick={onClose} disabled={saving}>
              {t('common.cancel')}
            </Button>
            <Button type="submit" loading={saving} data-testid="provider-form-submit">
              {t('common.save')}
            </Button>
          </Group>
        </Stack>
      </form>
    </Modal>
  );
}
