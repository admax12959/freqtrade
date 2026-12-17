import { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Button,
  Collapse,
  Divider,
  Grid,
  Group,
  Modal,
  NumberInput,
  SegmentedControl,
  Select,
  SimpleGrid,
  Stack,
  Text,
  TextInput,
  UnstyledButton,
} from '@mantine/core';
import { useForm } from '@mantine/form';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconChevronDown,
  IconChevronRight,
  IconPlayerPlay,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { llmApi } from '@/core/api/llmApi';
import type {
  EvalRunOut,
  LLMRole,
  PromptVersionOut,
  ProviderOut,
  SnapshotSource,
} from '@/core/api/types';
import { formatCircuitLabel, isProviderUnhealthy, shortHash } from './formatters';
import { parseLlmStructuredError } from './LlmErrorHelpers';

interface EvalLaunchFormValues {
  name: string;
  quant_strategy: string;
  role: LLMRole;
  timeframe: string;
  snapshot_source: SnapshotSource;
  arm_a_provider_id: string;
  arm_a_prompt_id: string;
  arm_b_provider_id: string;
  arm_b_prompt_id: string;
  pair: string;
  since: string;
  until: string;
  limit: number;
  fee_stress_multiplier: number;
  min_samples: number;
  max_json_error_rate: number;
}

export interface EvalLaunchModalProps {
  opened: boolean;
  onClose: () => void;
  botId: string;
  providers: ProviderOut[];
  prompts: PromptVersionOut[];
  defaultStrategy?: string;
  defaultRole?: LLMRole;
  defaultSnapshotSource?: SnapshotSource;
  onCreated: (run: EvalRunOut) => void;
}

export function EvalLaunchModal({
  opened,
  onClose,
  botId,
  providers,
  prompts,
  defaultStrategy = '',
  defaultRole = 'reviewer',
  defaultSnapshotSource = 'live',
  onCreated,
}: EvalLaunchModalProps) {
  const { t } = useTranslation('llm');
  const [submitting, setSubmitting] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);

  const form = useForm<EvalLaunchFormValues>({
    initialValues: {
      name: '',
      quant_strategy: '',
      role: 'reviewer',
      timeframe: '5m',
      snapshot_source: 'live',
      arm_a_provider_id: '',
      arm_a_prompt_id: '',
      arm_b_provider_id: '',
      arm_b_prompt_id: '',
      pair: '',
      since: '',
      until: '',
      limit: 50,
      fee_stress_multiplier: 1.5,
      min_samples: 20,
      max_json_error_rate: 0.05,
    },
    validate: {
      name: (v) => (v.trim() ? null : t('eval.replaySection.launchModal.validationRequired')),
      arm_a_provider_id: (v) =>
        v ? null : t('eval.replaySection.launchModal.validationRequired'),
      arm_a_prompt_id: (v) =>
        v ? null : t('eval.replaySection.launchModal.validationRequired'),
    },
  });

  useEffect(() => {
    if (!opened) {
      return;
    }
    setAdvancedOpen(false);
    const activeProv = providers.find((p) => p.is_active) ?? providers[0];
    const boundRolePrompt = prompts.find(
      (p) =>
        !p.is_archived &&
        (p.role ?? 'reviewer') === defaultRole &&
        (p.bound_roles?.length ?? 0) > 0,
    );
    const rolePrompt =
      boundRolePrompt ??
      prompts.find((p) => !p.is_archived && (p.role ?? 'reviewer') === defaultRole) ??
      prompts.find((p) => !p.is_archived) ??
      prompts[0];

    form.setValues({
      name: '',
      quant_strategy: defaultStrategy,
      role: defaultRole,
      timeframe: '5m',
      snapshot_source: defaultSnapshotSource,
      arm_a_provider_id: activeProv?.id ?? '',
      arm_a_prompt_id: rolePrompt?.id ?? '',
      arm_b_provider_id: '',
      arm_b_prompt_id: '',
      pair: '',
      since: '',
      until: '',
      limit: 50,
      fee_stress_multiplier: 1.5,
      min_samples: 20,
      max_json_error_rate: 0.05,
    });
    form.clearErrors();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opened, defaultStrategy, defaultRole, defaultSnapshotSource]);

  const providerOptions = useMemo(
    () =>
      providers.map((p) => {
        const unhealthy = isProviderUnhealthy(p);
        const stateTag = unhealthy ? ` [${formatCircuitLabel(p.circuit_state, t)}]` : '';
        return { value: p.id, label: `${p.name} (${p.model})${stateTag}` };
      }),
    [providers, t],
  );

  const unhealthySelectedProviders = useMemo(() => {
    const ids = new Set([form.values.arm_a_provider_id, form.values.arm_b_provider_id].filter(Boolean));
    return providers.filter((p) => ids.has(p.id) && isProviderUnhealthy(p));
  }, [providers, form.values.arm_a_provider_id, form.values.arm_b_provider_id]);

  const promptOptions = useMemo(
    () =>
      prompts
        .filter((p) => !p.is_archived)
        .map((p) => ({
          value: p.id,
          label: `${p.profile}@${p.version} [${t(`roles.${p.role ?? 'reviewer'}`)}] (${shortHash(p.prompt_hash, 8)})`,
        })),
    [prompts, t],
  );

  const handleSubmit = form.onSubmit(async (values) => {
    setSubmitting(true);
    try {
      const created = await llmApi.createEvalRun(botId, {
        name: values.name.trim(),
        quant_strategy: values.quant_strategy.trim() || null,
        role: values.role,
        timeframe: values.timeframe.trim() || null,
        snapshot_source: values.snapshot_source,
        arm_a_provider_id: values.arm_a_provider_id,
        arm_a_prompt_id: values.arm_a_prompt_id,
        arm_b_provider_id: values.arm_b_provider_id || null,
        arm_b_prompt_id: values.arm_b_prompt_id || null,
        pair: values.pair.trim() || null,
        since: values.since.trim() || null,
        until: values.until.trim() || null,
        limit: Number(values.limit),
        fee_stress_multiplier: Number(values.fee_stress_multiplier),
        min_samples: Number(values.min_samples),
        max_json_error_rate: Number(values.max_json_error_rate),
      });
      notifications.show({
        color: 'teal',
        message: t('eval.replaySection.launchModal.launchSuccess', { name: created.name }),
      });
      onClose();
      onCreated(created);
    } catch (err) {
      notifications.show({
        color: 'red',
        message: parseLlmStructuredError(err, t).message,
      });
    } finally {
      setSubmitting(false);
    }
  });

  return (
    <Modal
      opened={opened}
      onClose={submitting ? () => {} : onClose}
      centered
      size="lg"
      title={
        <Text fw={600} size="md">
          {t('eval.replaySection.launchModal.title')}
        </Text>
      }
      data-testid="eval-launch-modal"
    >
      <form onSubmit={handleSubmit}>
        <Stack gap="sm">
          <TextInput
            label={t('eval.replaySection.launchModal.nameLabel')}
            placeholder={t('eval.replaySection.launchModal.namePlaceholder')}
            required
            data-autofocus
            {...form.getInputProps('name')}
          />

          <Grid gutter="sm" align="end">
            <Grid.Col span={{ base: 12, sm: 5 }}>
              <TextInput
                label={t('eval.twoLedger.strategyLabel')}
                placeholder="QwenBinancePerpsStrategy"
                spellCheck={false}
                {...form.getInputProps('quant_strategy')}
              />
            </Grid.Col>
            <Grid.Col span={{ base: 12, sm: 4 }}>
              <Stack gap={4}>
                <Text size="sm" fw={500}>
                  {t('eval.twoLedger.roleLabel')}
                </Text>
                <SegmentedControl
                  fullWidth
                  size="sm"
                  value={form.values.role}
                  onChange={(v) =>
                    form.setFieldValue('role', v === 'critic' ? 'critic' : 'reviewer')
                  }
                  data={[
                    { value: 'reviewer', label: t('roles.reviewer') },
                    { value: 'critic', label: t('roles.critic') },
                  ]}
                />
              </Stack>
            </Grid.Col>
            <Grid.Col span={{ base: 12, sm: 3 }}>
              <Select
                label={t('eval.twoLedger.snapshotSourceLabel')}
                allowDeselect={false}
                data={[
                  { value: 'live', label: t('eval.twoLedger.snapshotLive') },
                  { value: 'dry_run', label: t('eval.twoLedger.snapshotDryRun') },
                ]}
                {...form.getInputProps('snapshot_source')}
              />
            </Grid.Col>
          </Grid>

          {unhealthySelectedProviders.length > 0 ? (
            <Alert
              color="orange"
              variant="light"
              icon={<IconAlertTriangle size={16} />}
              title={t('providers.unhealthyWarningTitle', {
                state: formatCircuitLabel(unhealthySelectedProviders[0].circuit_state, t),
              })}
              data-testid="eval-launch-provider-unhealthy-alert"
            >
              <Text size="xs">
                {t('eval.replaySection.launchModal.unhealthyProviderWarning', {
                  names: unhealthySelectedProviders.map((p) => p.name).join(', '),
                })}
              </Text>
            </Alert>
          ) : null}

          <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
            <Select
              label={t('eval.replaySection.launchModal.armAProvider')}
              data={providerOptions}
              searchable
              required
              {...form.getInputProps('arm_a_provider_id')}
            />
            <Select
              label={t('eval.replaySection.launchModal.armAPrompt')}
              data={promptOptions}
              searchable
              required
              {...form.getInputProps('arm_a_prompt_id')}
            />
          </SimpleGrid>

          <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
            <Select
              label={t('eval.replaySection.launchModal.armBProvider')}
              data={providerOptions}
              searchable
              clearable
              {...form.getInputProps('arm_b_provider_id')}
            />
            <Select
              label={t('eval.replaySection.launchModal.armBPrompt')}
              data={promptOptions}
              searchable
              clearable
              {...form.getInputProps('arm_b_prompt_id')}
            />
          </SimpleGrid>

          <Divider my={4} />

          <Stack gap="xs">
            <UnstyledButton
              type="button"
              onClick={() => setAdvancedOpen((o) => !o)}
              aria-expanded={advancedOpen}
            >
              <Group gap={6}>
                {advancedOpen ? <IconChevronDown size={14} /> : <IconChevronRight size={14} />}
                <Text size="sm" fw={500}>
                  {t('eval.replaySection.launchModal.advancedSection')}
                </Text>
                <Text size="xs" c="dimmed" ff="monospace">
                  N={form.values.limit} · {form.values.fee_stress_multiplier}x fee
                </Text>
              </Group>
            </UnstyledButton>

            <Collapse in={advancedOpen}>
              <Stack gap="sm" pt="xs">
                <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                  <TextInput
                    label={t('eval.twoLedger.timeframeLabel')}
                    placeholder="5m"
                    spellCheck={false}
                    {...form.getInputProps('timeframe')}
                  />
                  <TextInput
                    label={t('eval.replaySection.launchModal.pairLabel')}
                    placeholder={t('eval.replaySection.launchModal.pairPlaceholder')}
                    spellCheck={false}
                    {...form.getInputProps('pair')}
                  />
                </SimpleGrid>
                <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                  <TextInput
                    label={t('eval.replaySection.launchModal.sinceLabel')}
                    placeholder="2026-12-01T00:00:00Z"
                    spellCheck={false}
                    {...form.getInputProps('since')}
                  />
                  <TextInput
                    label={t('eval.replaySection.launchModal.untilLabel')}
                    placeholder="2026-12-31T23:59:59Z"
                    spellCheck={false}
                    {...form.getInputProps('until')}
                  />
                </SimpleGrid>
                <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="sm" style={{ alignItems: 'end' }}>
                  <NumberInput
                    label={t('eval.replaySection.launchModal.limitLabel')}
                    min={1}
                    max={500}
                    {...form.getInputProps('limit')}
                  />
                  <NumberInput
                    label={t('eval.replaySection.launchModal.feeStressLabel')}
                    min={1}
                    max={5}
                    step={0.1}
                    decimalScale={1}
                    {...form.getInputProps('fee_stress_multiplier')}
                  />
                  <NumberInput
                    label={t('eval.replaySection.launchModal.minSamplesLabel')}
                    min={1}
                    max={500}
                    {...form.getInputProps('min_samples')}
                  />
                  <NumberInput
                    label={t('eval.replaySection.launchModal.maxJsonErrorLabel')}
                    min={0}
                    max={1}
                    step={0.01}
                    decimalScale={2}
                    {...form.getInputProps('max_json_error_rate')}
                  />
                </SimpleGrid>
              </Stack>
            </Collapse>
          </Stack>

          <Group justify="flex-end" mt="sm" gap="xs">
            <Button type="button" variant="default" onClick={onClose} disabled={submitting}>
              {t('common.cancel')}
            </Button>
            <Button
              type="submit"
              leftSection={<IconPlayerPlay size={14} />}
              loading={submitting}
              data-testid="eval-launch-submit"
            >
              {t('eval.replaySection.launchModal.submitButton')}
            </Button>
          </Group>
        </Stack>
      </form>
    </Modal>
  );
}
