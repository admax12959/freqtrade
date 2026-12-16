import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Alert,
  Badge,
  Button,
  Card,
  Group,
  Modal,
  PasswordInput,
  SegmentedControl,
  SimpleGrid,
  Stack,
  Switch,
  Text,
  TextInput,
  Title,
} from '@mantine/core';
import { useForm } from '@mantine/form';
import {
  IconAlertCircle,
  IconCheck,
  IconEdit,
  IconLogout,
  IconPlugConnected,
  IconPlus,
  IconRefresh,
  IconTrash,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { normalizeBaseUrl } from '@/core/api/authCoordinator';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type { BotAuthMode, BotProfile } from '@/core/api/types';
import { formatNullableMs } from '@/core/state/selectors';
import { useHitstop } from '@/core/timing/useHitstop';
import { botWsManager } from '@/core/ws/BotWsManager';
import { isBotAuthenticated, useBotStore } from '@/store/botStore';

interface ProbeSnapshot {
  checking: boolean;
  online: boolean | null;
  latencyMs: number | null;
  uiVersion: string | null;
}

interface BotFormValues {
  name: string;
  baseUrl: string;
  username: string;
  password: string;
  authMode: BotAuthMode;
  wsToken: string;
  autoConnectWs: boolean;
}

interface BotNodeCardProps {
  bot: BotProfile;
  isActive: boolean;
  probe: ProbeSnapshot | undefined;
  runModeLabel: string;
  onSelect: (botId: string) => void;
  onEdit: (bot: BotProfile) => void;
  onLogout: (botId: string) => void;
  onRemove: (botId: string) => void;
  onProbe: (botId: string) => void;
}

function BotNodeCard({
  bot,
  isActive,
  probe,
  runModeLabel,
  onSelect,
  onEdit,
  onLogout,
  onRemove,
  onProbe,
}: BotNodeCardProps) {
  const { t } = useTranslation('ops');
  const removeHitstop = useHitstop();
  const authed = isBotAuthenticated(bot);

  return (
    <Card withBorder radius="md" p="md">
      <Stack gap="sm">
        <Group justify="space-between" align="flex-start" wrap="nowrap">
          <Stack gap={2} miw={0}>
            <Group gap="xs" wrap="wrap">
              <Text fw={600} size="sm" truncate>
                {bot.name}
              </Text>
              {isActive ? (
                <Badge size="xs" color="teal" variant="filled">
                  {t('settings.bots.activeBadge')}
                </Badge>
              ) : null}
              <Badge size="xs" variant="light" color="gray">
                {bot.authMode.toUpperCase()}
              </Badge>
              <Badge size="xs" variant="outline" color="blue">
                {runModeLabel}
              </Badge>
            </Group>
            <Text size="xs" c="dimmed" ff="monospace" truncate>
              {bot.baseUrl || (typeof window !== 'undefined' ? window.location.origin : '/')}
            </Text>
          </Stack>

          <Button
            size="compact-xs"
            variant="subtle"
            loading={probe?.checking}
            leftSection={<IconRefresh size={12} />}
            onClick={() => onProbe(bot.id)}
          >
            {t('settings.bots.probe')}
          </Button>
        </Group>

        <Group gap="xs" wrap="wrap">
          {probe?.checking ? (
            <Badge size="xs" variant="light" color="gray">
              {t('settings.bots.pingChecking')}
            </Badge>
          ) : probe?.online === true ? (
            <Badge size="xs" variant="light" color="green">
              {t('settings.bots.pingOnline', {
                ms: probe.latencyMs !== null ? formatNullableMs(probe.latencyMs).replace(' ms', '') : '—',
              })}
            </Badge>
          ) : probe?.online === false ? (
            <Badge size="xs" variant="light" color="red">
              {t('settings.bots.pingOffline')}
            </Badge>
          ) : null}

          {probe?.uiVersion ? (
            <Badge size="xs" variant="light" color="indigo">
              {t('settings.bots.uiVersionBadge', { version: probe.uiVersion })}
            </Badge>
          ) : null}

          {bot.wsToken ? (
            <Badge size="xs" variant="light" color="cyan">
              {t('settings.bots.wsTokenConfigured')}
            </Badge>
          ) : null}

          <Badge size="xs" variant="dot" color={bot.autoConnectWs ? 'teal' : 'gray'}>
            {bot.autoConnectWs ? t('settings.bots.autoWsEnabled') : t('settings.bots.autoWsDisabled')}
          </Badge>
        </Group>

        <Group justify="flex-end" gap="xs" wrap="wrap" pt="xs">
          {!isActive ? (
            <Button
              size="xs"
              variant="light"
              leftSection={<IconCheck size={14} />}
              onClick={() => onSelect(bot.id)}
            >
              {t('settings.bots.switchTo')}
            </Button>
          ) : null}
          <Button
            size="xs"
            variant="default"
            leftSection={<IconEdit size={14} />}
            onClick={() => onEdit(bot)}
          >
            {t('settings.bots.edit')}
          </Button>
          {authed ? (
            <Button
              size="xs"
              variant="subtle"
              color="orange"
              leftSection={<IconLogout size={14} />}
              onClick={() => onLogout(bot.id)}
            >
              {t('settings.bots.signOut')}
            </Button>
          ) : null}
          <Button
            size="xs"
            variant={removeHitstop.isArmed ? 'filled' : 'subtle'}
            color="red"
            loading={removeHitstop.isExecuting}
            leftSection={<IconTrash size={14} />}
            onClick={() => removeHitstop.trigger(() => onRemove(bot.id))}
          >
            {removeHitstop.isArmed ? t('settings.bots.removeArmed') : t('settings.bots.remove')}
          </Button>
        </Group>
      </Stack>
    </Card>
  );
}

export function BotManagerTab() {
  const { t } = useTranslation('ops');
  const { t: tCommon } = useTranslation('common');

  const bots = useBotStore((s) => s.bots);
  const activeBotId = useBotStore((s) => s.activeBotId);
  const runtimeByBot = useBotStore((s) => s.runtimeByBot);
  const addOrUpdateBot = useBotStore((s) => s.addOrUpdateBot);
  const removeBot = useBotStore((s) => s.removeBot);
  const selectBot = useBotStore((s) => s.selectBot);
  const loginBot = useBotStore((s) => s.loginBot);
  const logoutBot = useBotStore((s) => s.logoutBot);

  const [probes, setProbes] = useState<Record<string, ProbeSnapshot>>({});
  const [modalOpened, setModalOpened] = useState(false);
  const [editingBot, setEditingBot] = useState<BotProfile | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);

  const probeControllersRef = useRef<Record<string, AbortController>>({});
  const mountedRef = useRef(true);

  const form = useForm<BotFormValues>({
    initialValues: {
      name: '',
      baseUrl: '',
      username: 'freqtrader',
      password: '',
      authMode: 'jwt',
      wsToken: '',
      autoConnectWs: true,
    },
    validate: {
      baseUrl: (val) => {
        const trimmed = val.trim();
        if (!trimmed) {
          return null;
        }
        return /^https?:\/\/.+/.test(trimmed) ? null : t('settings.bots.validationBaseUrl');
      },
      username: (val) => (val.trim().length > 0 ? null : t('settings.bots.validationUsername')),
      password: (val, values) => {
        if (!editingBot && val.length === 0) {
          return t('settings.bots.validationPassword');
        }
        if (editingBot && values.authMode !== editingBot.authMode && val.length === 0) {
          return t('settings.bots.validationPasswordAuthSwitch');
        }
        return null;
      },
    },
  });

  const probeBot = useCallback(async (botId: string) => {
    probeControllersRef.current[botId]?.abort();
    const controller = new AbortController();
    probeControllersRef.current[botId] = controller;

    setProbes((prev) => ({
      ...prev,
      [botId]: {
        checking: true,
        online: prev[botId]?.online ?? null,
        latencyMs: prev[botId]?.latencyMs ?? null,
        uiVersion: prev[botId]?.uiVersion ?? null,
      },
    }));

    const startedAt = performance.now();
    const [pingRes, uiVerRes] = await Promise.allSettled([
      freqtradeApi.ping(botId, { signal: controller.signal, timeoutMs: 5_000 }),
      freqtradeApi.uiVersion(botId, { signal: controller.signal, timeoutMs: 5_000 }),
    ]);

    if (!mountedRef.current || controller.signal.aborted) {
      return;
    }

    const latencyMs = Math.round(performance.now() - startedAt);
    const online = pingRes.status === 'fulfilled';
    const uiVersion = uiVerRes.status === 'fulfilled' ? uiVerRes.value.version : null;

    setProbes((prev) => ({
      ...prev,
      [botId]: {
        checking: false,
        online,
        latencyMs: online ? latencyMs : null,
        uiVersion,
      },
    }));
  }, []);

  const probeAll = useCallback(() => {
    for (const bot of useBotStore.getState().bots) {
      void probeBot(bot.id);
    }
  }, [probeBot]);

  useEffect(() => {
    mountedRef.current = true;
    probeAll();
    const controllers = probeControllersRef.current;
    return () => {
      mountedRef.current = false;
      for (const ctrl of Object.values(controllers)) {
        ctrl.abort();
      }
    };
  }, [probeAll]);

  const openAddModal = () => {
    setEditingBot(null);
    setSubmitError(null);
    form.setValues({
      name: '',
      baseUrl: '',
      username: 'freqtrader',
      password: '',
      authMode: 'jwt',
      wsToken: '',
      autoConnectWs: true,
    });
    form.resetDirty();
    setModalOpened(true);
  };

  const openEditModal = (bot: BotProfile) => {
    setEditingBot(bot);
    setSubmitError(null);
    form.setValues({
      name: bot.name,
      baseUrl: bot.baseUrl,
      username: bot.username,
      password: '',
      authMode: bot.authMode,
      wsToken: bot.wsToken ?? '',
      autoConnectWs: bot.autoConnectWs,
    });
    form.resetDirty();
    setModalOpened(true);
  };

  const handleSubmit = form.onSubmit(async (values) => {
    setSubmitting(true);
    setSubmitError(null);
    try {
      if (editingBot && values.password.length === 0) {
        const nextBaseUrl = normalizeBaseUrl(values.baseUrl);
        const nextWsToken = values.wsToken.trim() || undefined;
        const connChanged =
          nextBaseUrl !== editingBot.baseUrl ||
          nextWsToken !== editingBot.wsToken ||
          values.autoConnectWs !== editingBot.autoConnectWs;

        addOrUpdateBot({
          ...editingBot,
          name: values.name.trim() || editingBot.name,
          baseUrl: nextBaseUrl,
          username: values.username.trim(),
          authMode: values.authMode,
          wsToken: nextWsToken,
          autoConnectWs: values.autoConnectWs,
        });
        if (!values.autoConnectWs) {
          botWsManager.disconnect(editingBot.id, 'disabled');
        } else if (connChanged) {
          botWsManager.disconnect(editingBot.id);
          if (editingBot.id === activeBotId) {
            void useBotStore.getState().bootstrapBot(editingBot.id);
          } else {
            botWsManager.connect(editingBot.id);
          }
        }
        void probeBot(editingBot.id);
      } else {
        const saved = await loginBot({
          id: editingBot?.id,
          name: values.name,
          baseUrl: values.baseUrl,
          username: values.username.trim(),
          password: values.password,
          authMode: values.authMode,
          wsToken: values.wsToken,
          autoConnectWs: values.autoConnectWs,
        });
        void probeBot(saved.id);
      }
      setModalOpened(false);
    } catch (err) {
      setSubmitError(err instanceof Error ? err.message : t('settings.bots.saveFailed'));
    } finally {
      setSubmitting(false);
    }
  });

  return (
    <Stack gap="md">
      <Card withBorder radius="md" p="md">
        <Group justify="space-between" align="center" wrap="wrap" gap="sm">
          <Title order={5}>{t('settings.bots.sectionTitle')}</Title>
          <Group gap="xs">
            <Button
              size="xs"
              variant="default"
              disabled={bots.length === 0}
              leftSection={<IconRefresh size={14} />}
              onClick={probeAll}
            >
              {t('settings.bots.probeAll')}
            </Button>
            <Button
              size="xs"
              leftSection={<IconPlus size={14} />}
              onClick={openAddModal}
            >
              {t('settings.bots.addBot')}
            </Button>
          </Group>
        </Group>
      </Card>

      {bots.length === 0 ? (
        <Card withBorder radius="md" p="xl">
          <Text size="sm" c="dimmed" ta="center">
            {t('settings.bots.empty')}
          </Text>
        </Card>
      ) : (
        <SimpleGrid cols={{ base: 1, md: 2 }} spacing="md">
          {bots.map((bot) => {
            const rt = runtimeByBot[bot.id];
            const runMode = rt?.runMode ?? 'unknown';
            return (
              <BotNodeCard
                key={bot.id}
                bot={bot}
                isActive={bot.id === activeBotId}
                probe={probes[bot.id]}
                runModeLabel={tCommon(`runmode.${runMode}`)}
                onSelect={selectBot}
                onEdit={openEditModal}
                onLogout={logoutBot}
                onRemove={removeBot}
                onProbe={(id) => void probeBot(id)}
              />
            );
          })}
        </SimpleGrid>
      )}

      <Modal
        opened={modalOpened}
        onClose={() => setModalOpened(false)}
        title={editingBot ? t('settings.bots.modalEditTitle') : t('settings.bots.modalAddTitle')}
        centered
      >
        <form onSubmit={handleSubmit}>
          <Stack gap="sm">
            {submitError ? (
              <Alert color="red" variant="light" icon={<IconAlertCircle size={16} />}>
                {submitError}
              </Alert>
            ) : null}

            <TextInput
              label={t('settings.bots.fieldName')}
              placeholder={t('settings.bots.fieldNamePlaceholder')}
              {...form.getInputProps('name')}
            />
            <TextInput
              label={t('settings.bots.fieldBaseUrl')}
              placeholder={t('settings.bots.fieldBaseUrlPlaceholder')}
              {...form.getInputProps('baseUrl')}
            />
            <TextInput
              required
              label={t('settings.bots.fieldUsername')}
              autoComplete="username"
              {...form.getInputProps('username')}
            />
            <PasswordInput
              required={!editingBot}
              label={t('settings.bots.fieldPassword')}
              description={editingBot ? t('settings.bots.fieldPasswordEditHint') : undefined}
              autoComplete="current-password"
              {...form.getInputProps('password')}
            />
            <Stack gap={4}>
              <Text size="sm" fw={500}>
                {t('settings.bots.fieldAuthMode')}
              </Text>
              <SegmentedControl
                fullWidth
                value={form.values.authMode}
                onChange={(v) => form.setFieldValue('authMode', v as BotAuthMode)}
                data={[
                  { label: tCommon('auth.authJwt'), value: 'jwt' },
                  { label: tCommon('auth.authBasic'), value: 'basic' },
                ]}
              />
            </Stack>
            <TextInput
              label={t('settings.bots.fieldWsToken')}
              placeholder={t('settings.bots.fieldWsTokenPlaceholder')}
              {...form.getInputProps('wsToken')}
            />
            <Switch
              label={t('settings.bots.fieldAutoConnectWs')}
              checked={form.values.autoConnectWs}
              onChange={(e) => form.setFieldValue('autoConnectWs', e.currentTarget.checked)}
            />

            <Group justify="flex-end" mt="sm">
              <Button variant="default" onClick={() => setModalOpened(false)}>
                {tCommon('app.cancel')}
              </Button>
              <Button
                type="submit"
                loading={submitting}
                leftSection={<IconPlugConnected size={16} />}
              >
                {tCommon('app.save')}
              </Button>
            </Group>
          </Stack>
        </form>
      </Modal>
    </Stack>
  );
}
