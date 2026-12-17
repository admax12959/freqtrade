import { useEffect, useState } from 'react';
import {
  Button,
  Checkbox,
  Collapse,
  Divider,
  Group,
  Modal,
  MultiSelect,
  NumberInput,
  SegmentedControl,
  SimpleGrid,
  Stack,
  Switch,
  Text,
  Textarea,
  TextInput,
  UnstyledButton,
} from '@mantine/core';
import { useForm } from '@mantine/form';
import { notifications } from '@mantine/notifications';
import { IconChevronDown, IconChevronRight, IconPlus } from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { llmApi } from '@/core/api/llmApi';
import {
  ALLOWED_PROMPT_VARS,
  type LLMRole,
  type PromptVersionOut,
} from '@/core/api/types';
import { parseLlmStructuredError } from './LlmErrorHelpers';

const ROLES: readonly LLMRole[] = ['reviewer', 'critic'];
const ALLOWED_VAR_OPTIONS = ALLOWED_PROMPT_VARS.map((v) => ({ value: v, label: v }));

interface PromptFormValues {
  profile: string;
  role: LLMRole;
  version: string;
  system_template: string;
  user_template: string;
  required_vars: string[];
  temperature: number;
  max_tokens: number;
  allow_thinking: boolean;
}

export interface PromptFormModalProps {
  opened: boolean;
  onClose: () => void;
  botId: string;
  basePrompt?: PromptVersionOut | null;
  onCreated: (created: PromptVersionOut, openDetail: boolean) => void;
}

export function PromptFormModal({
  opened,
  onClose,
  botId,
  basePrompt = null,
  onCreated,
}: PromptFormModalProps) {
  const { t } = useTranslation('llm');
  const [saving, setSaving] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [varsOpen, setVarsOpen] = useState(false);
  const [openAfterSave, setOpenAfterSave] = useState(true);

  const form = useForm<PromptFormValues>({
    initialValues: {
      profile: '',
      role: 'reviewer',
      version: '',
      system_template: '',
      user_template: '',
      required_vars: ['pair', 'close'],
      temperature: 0,
      max_tokens: 512,
      allow_thinking: false,
    },
    validate: {
      profile: (v) => (v.trim().length === 0 ? t('prompts.form.validationRequired') : null),
      system_template: (v) => (v.trim().length === 0 ? t('prompts.form.validationRequired') : null),
      user_template: (v) => (v.trim().length === 0 ? t('prompts.form.validationRequired') : null),
    },
  });

  useEffect(() => {
    if (!opened) {
      return;
    }
    setAdvancedOpen(false);
    setVarsOpen(false);
    if (basePrompt) {
      form.setValues({
        profile: basePrompt.profile,
        role: basePrompt.role ?? 'reviewer',
        version: '',
        system_template: basePrompt.system_template,
        user_template: basePrompt.user_template,
        required_vars: [...basePrompt.required_vars],
        temperature: basePrompt.temperature,
        max_tokens: basePrompt.max_tokens,
        allow_thinking: basePrompt.allow_thinking,
      });
    } else {
      form.setValues({
        profile: '',
        role: 'reviewer',
        version: '',
        system_template: '',
        user_template: '',
        required_vars: ['pair', 'close'],
        temperature: 0,
        max_tokens: 512,
        allow_thinking: false,
      });
    }
    form.clearErrors();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opened, basePrompt]);

  const handleInsertVar = (varName: string) => {
    const snippet = `{{ ${varName} }}`;
    const current = form.values.user_template;
    const next = current.length === 0 || current.endsWith('\n') ? `${current}${snippet}` : `${current} ${snippet}`;
    form.setFieldValue('user_template', next);
  };

  const handleSubmit = form.onSubmit(async (values) => {
    setSaving(true);
    try {
      const created = await llmApi.createPrompt(botId, {
        profile: values.profile.trim(),
        role: values.role,
        version: values.version.trim() || null,
        system_template: values.system_template,
        user_template: values.user_template,
        required_vars: values.required_vars,
        temperature: Number(values.temperature),
        max_tokens: Number(values.max_tokens),
        allow_thinking: values.allow_thinking,
        output_schema_version: 'v1',
      });
      notifications.show({
        color: 'teal',
        message: t('prompts.createSuccess', {
          profile: created.profile,
          version: created.version,
        }),
      });
      onClose();
      onCreated(created, openAfterSave);
    } catch (err) {
      notifications.show({
        color: 'red',
        message: parseLlmStructuredError(err, t).message,
      });
    } finally {
      setSaving(false);
    }
  });

  const modalTitle = basePrompt
    ? t('prompts.modal.forkTitle', {
        profile: basePrompt.profile,
        version: basePrompt.version,
      })
    : t('prompts.modal.createTitle');

  return (
    <Modal
      opened={opened}
      onClose={saving ? () => {} : onClose}
      centered
      size="xl"
      title={
        <Text fw={600} size="md">
          {modalTitle}
        </Text>
      }
      data-testid="prompt-form-modal"
    >
      <form onSubmit={handleSubmit}>
        <Stack gap="md">
          <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm">
            <TextInput
              label={t('prompts.form.profileLabel')}
              placeholder={t('prompts.form.profilePlaceholder')}
              required
              spellCheck={false}
              autoCapitalize="none"
              data-autofocus
              data-testid="prompt-form-profile"
              {...form.getInputProps('profile')}
            />
            <Stack gap={4}>
              <Text size="sm" fw={500}>
                {t('prompts.form.roleLabel')}
              </Text>
              <SegmentedControl
                fullWidth
                size="sm"
                value={form.values.role}
                onChange={(v) =>
                  form.setFieldValue('role', v === 'critic' ? 'critic' : 'reviewer')
                }
                data={ROLES.map((r) => ({ value: r, label: t(`roles.${r}`) }))}
                data-testid="prompt-role-select"
              />
            </Stack>
            <TextInput
              label={t('prompts.form.versionLabel')}
              placeholder={t('prompts.form.versionPlaceholder')}
              spellCheck={false}
              autoCapitalize="none"
              data-testid="prompt-form-version"
              {...form.getInputProps('version')}
            />
          </SimpleGrid>

          <Textarea
            label={t('prompts.form.systemLabel')}
            placeholder={t('prompts.form.systemPlaceholder')}
            required
            autosize
            minRows={4}
            maxRows={10}
            ff="monospace"
            spellCheck={false}
            data-testid="prompt-form-system"
            {...form.getInputProps('system_template')}
          />

          <Stack gap={6}>
            <Group justify="space-between" align="center">
              <Text size="sm" fw={500}>
                {t('prompts.form.userLabel')} <Text span c="red">*</Text>
              </Text>
              <UnstyledButton
                type="button"
                onClick={() => setVarsOpen((o) => !o)}
                aria-expanded={varsOpen}
              >
                <Group gap={4}>
                  {varsOpen ? <IconChevronDown size={14} /> : <IconChevronRight size={14} />}
                  <Text size="xs" c="dimmed">
                    {t('prompts.form.varsInsertTitle')}
                  </Text>
                </Group>
              </UnstyledButton>
            </Group>

            <Collapse in={varsOpen}>
              <Group gap={4} wrap="wrap" mb={6}>
                {ALLOWED_PROMPT_VARS.map((varName) => (
                  <Button
                    key={varName}
                    type="button"
                    size="compact-xs"
                    variant="default"
                    ff="monospace"
                    onClick={() => handleInsertVar(varName)}
                  >
                    {`{{ ${varName} }}`}
                  </Button>
                ))}
              </Group>
            </Collapse>

            <Textarea
              aria-label={t('prompts.form.userLabel')}
              placeholder={t('prompts.form.userPlaceholder')}
              required
              autosize
              minRows={5}
              maxRows={12}
              ff="monospace"
              spellCheck={false}
              data-testid="prompt-form-user"
              {...form.getInputProps('user_template')}
            />
          </Stack>

          <Divider />

          <Stack gap="xs">
            <UnstyledButton
              type="button"
              onClick={() => setAdvancedOpen((o) => !o)}
              aria-expanded={advancedOpen}
              data-testid="prompt-form-advanced-toggle"
            >
              <Group gap={6}>
                {advancedOpen ? <IconChevronDown size={14} /> : <IconChevronRight size={14} />}
                <Text size="sm" fw={500}>
                  {t('prompts.modal.advancedSection')}
                </Text>
                <Text size="xs" c="dimmed" ff="monospace">
                  T={form.values.temperature} · {form.values.max_tokens} tok
                </Text>
              </Group>
            </UnstyledButton>

            <Collapse in={advancedOpen}>
              <Stack gap="sm" pt="xs">
                <MultiSelect
                  label={t('prompts.form.requiredVarsLabel')}
                  placeholder={t('prompts.form.requiredVarsPlaceholder')}
                  data={ALLOWED_VAR_OPTIONS}
                  searchable
                  clearable
                  {...form.getInputProps('required_vars')}
                />
                <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm">
                  <NumberInput
                    label={t('prompts.form.temperatureLabel')}
                    min={0}
                    max={2}
                    step={0.05}
                    decimalScale={2}
                    {...form.getInputProps('temperature')}
                  />
                  <NumberInput
                    label={t('prompts.form.maxTokensLabel')}
                    min={32}
                    max={8192}
                    step={64}
                    {...form.getInputProps('max_tokens')}
                  />
                  <Stack justify="flex-end" pb={6}>
                    <Switch
                      label={t('prompts.form.allowThinkingLabel')}
                      {...form.getInputProps('allow_thinking', { type: 'checkbox' })}
                    />
                  </Stack>
                </SimpleGrid>
              </Stack>
            </Collapse>
          </Stack>

          <Group justify="space-between" align="center" wrap="wrap" pt="xs">
            <Checkbox
              size="xs"
              label={t('prompts.modal.openDetailAfterSave')}
              checked={openAfterSave}
              onChange={(e) => setOpenAfterSave(e.currentTarget.checked)}
            />
            <Group gap="xs">
              <Button
                type="button"
                variant="default"
                onClick={onClose}
                disabled={saving}
              >
                {t('common.cancel')}
              </Button>
              <Button
                type="submit"
                leftSection={<IconPlus size={14} />}
                loading={saving}
                data-testid="create-prompt-btn"
              >
                {t('prompts.form.submitButton')}
              </Button>
            </Group>
          </Group>
        </Stack>
      </form>
    </Modal>
  );
}
