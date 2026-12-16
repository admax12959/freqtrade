import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Alert,
  Badge,
  Button,
  Card,
  Divider,
  Group,
  NumberInput,
  PasswordInput,
  SegmentedControl,
  SimpleGrid,
  Skeleton,
  Stack,
  Switch,
  Tabs,
  TagsInput,
  Text,
  TextInput,
  Title,
  Tooltip,
} from '@mantine/core';
import { useForm } from '@mantine/form';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconCheck,
  IconInfoCircle,
  IconRefresh,
  IconSend,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { extractApiError, isAbortError } from '@/components/llm/formatters';
import { notificationsApi } from '@/core/api/notificationsApi';
import type {
  DiscordNotificationConfig,
  DiscordNotificationEvents,
  DiscordNotificationMode,
  DiscordNotificationUpdatePayload,
  NotificationChannelName,
  NotificationsConfigResponse,
  NotificationsUpdateResponse,
  NotificationTestTarget,
  TelegramNotificationConfig,
  TelegramNotificationSetting,
  TelegramNotificationSettingKey,
  TelegramNotificationSettings,
  TelegramNotificationUpdatePayload,
  WebhookFormat,
  WebhookNotificationConfig,
  WebhookNotificationEvents,
  WebhookNotificationUpdatePayload,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useBotStore } from '@/store/botStore';

const NOTIF_RESOURCE_KEY = 'ops:notifications';

const DISCORD_EVENT_KEYS: readonly (keyof DiscordNotificationEvents)[] = [
  'entry_fill',
  'exit_fill',
  'protection_trigger',
  'liquidation_warning',
  'warning',
  'exception',
  'startup',
  'strategy_msg',
];

const TELEGRAM_SETTING_KEYS: readonly TelegramNotificationSettingKey[] = [
  'status',
  'warning',
  'startup',
  'entry',
  'entry_fill',
  'entry_cancel',
  'exit',
  'exit_fill',
  'exit_cancel',
  'protection_trigger',
  'protection_trigger_global',
  'liquidation_warning',
];

const WEBHOOK_EVENT_KEYS: readonly (keyof WebhookNotificationEvents)[] = [
  'entry_fill',
  'exit_fill',
  'warning',
  'exception',
  'startup',
];

interface DiscordFormValues {
  enabled: boolean;
  mode: DiscordNotificationMode;
  application_id: string;
  bot_token: string;
  clear_bot_token: boolean;
  guild_id: string;
  channel_id: string;
  alert_channel_id: string;
  owner_id: string;
  webhook_url: string;
  clear_webhook_url: boolean;
  alert_webhook_url: string;
  clear_alert_webhook_url: boolean;
  timeout: number;
  allow_custom_messages: boolean;
  events: DiscordNotificationEvents;
}

interface TelegramFormValues {
  enabled: boolean;
  token: string;
  clear_token: boolean;
  chat_id: string;
  topic_id: string;
  authorized_users: string[];
  allow_custom_messages: boolean;
  balance_dust_level: number;
  reload: boolean;
  notification_settings: TelegramNotificationSettings;
}

interface WebhookFormValues {
  enabled: boolean;
  url: string;
  clear_url: boolean;
  format: WebhookFormat;
  retries: number;
  retry_delay: number;
  timeout: number;
  allow_custom_messages: boolean;
  events: WebhookNotificationEvents;
}

const DEFAULT_DISCORD_FORM: DiscordFormValues = {
  enabled: false,
  mode: 'bot_app',
  application_id: '',
  bot_token: '',
  clear_bot_token: false,
  guild_id: '',
  channel_id: '',
  alert_channel_id: '',
  owner_id: '',
  webhook_url: '',
  clear_webhook_url: false,
  alert_webhook_url: '',
  clear_alert_webhook_url: false,
  timeout: 10,
  allow_custom_messages: true,
  events: {
    entry_fill: true,
    exit_fill: true,
    protection_trigger: true,
    liquidation_warning: true,
    warning: true,
    exception: true,
    startup: true,
    strategy_msg: true,
  },
};

const DEFAULT_TELEGRAM_FORM: TelegramFormValues = {
  enabled: false,
  token: '',
  clear_token: false,
  chat_id: '',
  topic_id: '',
  authorized_users: [],
  allow_custom_messages: true,
  balance_dust_level: 0.0001,
  reload: false,
  notification_settings: {
    status: 'on',
    warning: 'on',
    startup: 'on',
    entry: 'on',
    entry_fill: 'on',
    entry_cancel: 'on',
    exit: 'on',
    exit_fill: 'on',
    exit_cancel: 'on',
    protection_trigger: 'on',
    protection_trigger_global: 'on',
    liquidation_warning: 'on',
  },
};

const DEFAULT_WEBHOOK_FORM: WebhookFormValues = {
  enabled: false,
  url: '',
  clear_url: false,
  format: 'json',
  retries: 0,
  retry_delay: 0.1,
  timeout: 10,
  allow_custom_messages: true,
  events: {
    entry_fill: true,
    exit_fill: true,
    warning: true,
    exception: true,
    startup: true,
  },
};

function toDiscordFormValues(cfg: DiscordNotificationConfig): DiscordFormValues {
  return {
    enabled: cfg.enabled,
    mode: cfg.mode,
    application_id: cfg.application_id,
    bot_token: '',
    clear_bot_token: false,
    guild_id: cfg.guild_id,
    channel_id: cfg.channel_id,
    alert_channel_id: cfg.alert_channel_id,
    owner_id: cfg.owner_id,
    webhook_url: '',
    clear_webhook_url: false,
    alert_webhook_url: '',
    clear_alert_webhook_url: false,
    timeout: cfg.timeout,
    allow_custom_messages: cfg.allow_custom_messages,
    events: { ...cfg.events },
  };
}

function toTelegramFormValues(cfg: TelegramNotificationConfig): TelegramFormValues {
  return {
    enabled: cfg.enabled,
    token: '',
    clear_token: false,
    chat_id: cfg.chat_id,
    topic_id: cfg.topic_id,
    authorized_users: [...cfg.authorized_users],
    allow_custom_messages: cfg.allow_custom_messages,
    balance_dust_level: cfg.balance_dust_level,
    reload: cfg.reload,
    notification_settings: { ...cfg.notification_settings },
  };
}

function toWebhookFormValues(cfg: WebhookNotificationConfig): WebhookFormValues {
  return {
    enabled: cfg.enabled,
    url: '',
    clear_url: false,
    format: cfg.format,
    retries: cfg.retries,
    retry_delay: cfg.retry_delay,
    timeout: cfg.timeout,
    allow_custom_messages: cfg.allow_custom_messages,
    events: { ...cfg.events },
  };
}

function clampInt(value: unknown, min: number, max: number, fallback: number): number {
  const num = typeof value === 'number' ? value : Number(value);
  if (!Number.isFinite(num) || value === '') {
    return fallback;
  }
  return Math.min(max, Math.max(min, Math.round(num)));
}

function clampFloat(value: unknown, min: number, max: number, fallback: number): number {
  const num = typeof value === 'number' ? value : Number(value);
  if (!Number.isFinite(num) || value === '') {
    return fallback;
  }
  return Math.min(max, Math.max(min, num));
}

function assignSecretField<T extends Record<string, unknown>>(
  payload: T,
  valueKey: keyof T,
  clearKey: keyof T,
  rawValue: string,
  clearFlag: boolean,
): void {
  if (clearFlag) {
    payload[clearKey] = true as T[keyof T];
  } else if (rawValue.trim() !== '') {
    payload[valueKey] = rawValue.trim() as T[keyof T];
  }
}

interface SecretFieldProps {
  label: string;
  hasSecret: boolean;
  maskedSecret: string;
  emptyPlaceholder: string;
  clearedPlaceholder: string;
  clearLabel: string;
  undoLabel: string;
  value: string;
  cleared: boolean;
  onChange: (next: string) => void;
  onToggleClear: (nextCleared: boolean) => void;
  testId?: string;
}

function SecretField({
  label,
  hasSecret,
  maskedSecret,
  emptyPlaceholder,
  clearedPlaceholder,
  clearLabel,
  undoLabel,
  value,
  cleared,
  onChange,
  onToggleClear,
  testId,
}: SecretFieldProps) {
  const placeholder = cleared
    ? clearedPlaceholder
    : hasSecret && maskedSecret
      ? maskedSecret
      : emptyPlaceholder;

  return (
    <Group gap="xs" align="flex-end" wrap="nowrap">
      <PasswordInput
        style={{ flex: 1 }}
        label={label}
        placeholder={placeholder}
        value={cleared ? '' : value}
        disabled={cleared}
        onChange={(e) => onChange(e.currentTarget.value)}
        data-testid={testId}
      />
      {hasSecret ? (
        <Button
          size="xs"
          variant={cleared ? 'light' : 'default'}
          color={cleared ? 'red' : 'gray'}
          onClick={() => onToggleClear(!cleared)}
          data-testid={testId ? `${testId}-clear` : undefined}
        >
          {cleared ? undoLabel : clearLabel}
        </Button>
      ) : null}
    </Group>
  );
}

export function NotificationsPage() {
  const { t } = useTranslation('ops');
  const { t: tCommon } = useTranslation('common');
  const activeBotId = useBotStore((s) => s.activeBotId);

  const [activeTab, setActiveTab] = useState<NotificationChannelName>('discord');
  const [config, setConfig] = useState<NotificationsConfigResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savingChannel, setSavingChannel] = useState<NotificationChannelName | null>(null);
  const [testingKey, setTestingKey] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const showSkeleton = useDelayedBusy(loading && !config);

  const discordForm = useForm<DiscordFormValues>({ initialValues: DEFAULT_DISCORD_FORM });
  const telegramForm = useForm<TelegramFormValues>({ initialValues: DEFAULT_TELEGRAM_FORM });
  const webhookForm = useForm<WebhookFormValues>({ initialValues: DEFAULT_WEBHOOK_FORM });

  const syncAllForms = useCallback(
    (next: NotificationsConfigResponse) => {
      const discordVals = toDiscordFormValues(next.discord);
      discordForm.setValues(discordVals);
      discordForm.resetDirty(discordVals);

      const telegramVals = toTelegramFormValues(next.telegram);
      telegramForm.setValues(telegramVals);
      telegramForm.resetDirty(telegramVals);

      const webhookVals = toWebhookFormValues(next.webhook);
      webhookForm.setValues(webhookVals);
      webhookForm.resetDirty(webhookVals);
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  const loadConfig = useCallback(async () => {
    if (!activeBotId) {
      return;
    }
    setLoading(true);
    setError(null);
    try {
      await resourceCoordinator.run(
        NOTIF_RESOURCE_KEY,
        activeBotId,
        (signal) => notificationsApi.getConfig(activeBotId, { signal }),
        (res) => {
          if (!mountedRef.current) {
            return;
          }
          setConfig(res);
          syncAllForms(res);
        },
        () => useBotStore.getState().activeBotId,
      );
    } catch (err) {
      if (!isAbortError(err) && mountedRef.current) {
        setError(extractApiError(err, t('notifications.fetchError')));
      }
    } finally {
      if (mountedRef.current) {
        setLoading(false);
      }
    }
  }, [activeBotId, syncAllForms, t]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      resourceCoordinator.abort(NOTIF_RESOURCE_KEY);
    };
  }, []);

  useEffect(() => {
    setConfig(null);
    setError(null);
    void loadConfig();
  }, [loadConfig]);

  const applySaveResponse = (
    channel: NotificationChannelName,
    res: NotificationsUpdateResponse,
  ) => {
    setConfig(res);
    if (channel === 'discord') {
      const vals = toDiscordFormValues(res.discord);
      discordForm.setValues(vals);
      discordForm.resetDirty(vals);
    } else if (channel === 'telegram') {
      const vals = toTelegramFormValues(res.telegram);
      telegramForm.setValues(vals);
      telegramForm.resetDirty(vals);
    } else {
      const vals = toWebhookFormValues(res.webhook);
      webhookForm.setValues(vals);
      webhookForm.resetDirty(vals);
    }
    const channelLabel = t(`notifications.tabs.${channel}`);
    notifications.show({
      color: 'teal',
      title: res.reloaded
        ? t('notifications.saveReloadedTitle')
        : t('notifications.savePersistedTitle'),
      message: res.reloaded
        ? t('notifications.saveReloadedMsg', { channel: channelLabel })
        : t('notifications.savePersistedMsg', { channel: channelLabel }),
    });
  };

  const handleSaveDiscord = discordForm.onSubmit(async (values) => {
    if (!activeBotId) {
      return;
    }
    setSavingChannel('discord');
    try {
      const payload: DiscordNotificationUpdatePayload = {
        enabled: values.enabled,
        mode: values.mode,
        application_id: values.application_id.trim(),
        guild_id: values.guild_id.trim(),
        channel_id: values.channel_id.trim(),
        alert_channel_id: values.alert_channel_id.trim(),
        owner_id: values.owner_id.trim(),
        timeout: clampInt(values.timeout, 1, 60, 10),
        allow_custom_messages: values.allow_custom_messages,
        events: { ...values.events },
      };
      assignSecretField(
        payload as unknown as Record<string, unknown>,
        'bot_token',
        'clear_bot_token',
        values.bot_token,
        values.clear_bot_token,
      );
      assignSecretField(
        payload as unknown as Record<string, unknown>,
        'webhook_url',
        'clear_webhook_url',
        values.webhook_url,
        values.clear_webhook_url,
      );
      assignSecretField(
        payload as unknown as Record<string, unknown>,
        'alert_webhook_url',
        'clear_alert_webhook_url',
        values.alert_webhook_url,
        values.clear_alert_webhook_url,
      );
      const res = await notificationsApi.updateDiscord(activeBotId, payload);
      if (mountedRef.current) {
        applySaveResponse('discord', res);
      }
    } catch (err) {
      if (!isAbortError(err)) {
        notifications.show({
          color: 'red',
          message: extractApiError(err, t('notifications.saveError')),
        });
      }
    } finally {
      if (mountedRef.current) {
        setSavingChannel(null);
      }
    }
  });

  const handleSaveTelegram = telegramForm.onSubmit(async (values) => {
    if (!activeBotId) {
      return;
    }
    setSavingChannel('telegram');
    try {
      const payload: TelegramNotificationUpdatePayload = {
        enabled: values.enabled,
        chat_id: values.chat_id.trim(),
        topic_id: values.topic_id.trim(),
        authorized_users: values.authorized_users.map((u) => u.trim()).filter(Boolean),
        allow_custom_messages: values.allow_custom_messages,
        balance_dust_level: clampFloat(values.balance_dust_level, 0, Number.MAX_SAFE_INTEGER, 0),
        reload: values.reload,
        notification_settings: { ...values.notification_settings },
      };
      assignSecretField(
        payload as unknown as Record<string, unknown>,
        'token',
        'clear_token',
        values.token,
        values.clear_token,
      );
      const res = await notificationsApi.updateTelegram(activeBotId, payload);
      if (mountedRef.current) {
        applySaveResponse('telegram', res);
      }
    } catch (err) {
      if (!isAbortError(err)) {
        notifications.show({
          color: 'red',
          message: extractApiError(err, t('notifications.saveError')),
        });
      }
    } finally {
      if (mountedRef.current) {
        setSavingChannel(null);
      }
    }
  });

  const handleSaveWebhook = webhookForm.onSubmit(async (values) => {
    if (!activeBotId) {
      return;
    }
    setSavingChannel('webhook');
    try {
      const payload: WebhookNotificationUpdatePayload = {
        enabled: values.enabled,
        format: values.format,
        retries: clampInt(values.retries, 0, 10, 0),
        retry_delay: clampFloat(values.retry_delay, 0, 60, 0.1),
        timeout: clampInt(values.timeout, 1, 60, 10),
        allow_custom_messages: values.allow_custom_messages,
        events: { ...values.events },
      };
      assignSecretField(
        payload as unknown as Record<string, unknown>,
        'url',
        'clear_url',
        values.url,
        values.clear_url,
      );
      const res = await notificationsApi.updateWebhook(activeBotId, payload);
      if (mountedRef.current) {
        applySaveResponse('webhook', res);
      }
    } catch (err) {
      if (!isAbortError(err)) {
        notifications.show({
          color: 'red',
          message: extractApiError(err, t('notifications.saveError')),
        });
      }
    } finally {
      if (mountedRef.current) {
        setSavingChannel(null);
      }
    }
  });

  const handleTest = async (
    channel: NotificationChannelName,
    target: NotificationTestTarget = 'primary',
  ) => {
    if (!activeBotId) {
      return;
    }
    const key = `${channel}:${target}`;
    setTestingKey(key);
    try {
      const res = await notificationsApi.testChannel(activeBotId, channel, { target });
      const channelLabel = t(`notifications.tabs.${channel}`);
      const metrics = t('notifications.testResultSummary', {
        status: res.http_status ?? '—',
        ms: Math.round(res.latency_ms),
      });
      notifications.show({
        color: res.ok ? 'teal' : 'red',
        title: res.ok
          ? t('notifications.testOkTitle', { channel: channelLabel })
          : t('notifications.testFailTitle', { channel: channelLabel }),
        message: res.detail ? `${metrics} — ${res.detail}` : metrics,
      });
    } catch (err) {
      if (!isAbortError(err)) {
        notifications.show({
          color: 'red',
          message: extractApiError(err, t('notifications.testError')),
        });
      }
    } finally {
      if (mountedRef.current) {
        setTestingKey(null);
      }
    }
  };

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light">
        <Text size="sm">{t('notifications.noBot')}</Text>
      </Alert>
    );
  }

  const activeCount = config?.active_channels.length ?? 0;
  const saveLabel =
    config && !config.can_hot_reload
      ? t('notifications.saveConfig')
      : t('notifications.saveAndReload');

  const discordDirty = discordForm.isDirty();
  const telegramDirty = telegramForm.isDirty();
  const webhookDirty = webhookForm.isDirty();

  const hasDiscordAlertTarget =
    config?.discord.mode === 'bot_app'
      ? Boolean(config.discord.alert_channel_id.trim())
      : config?.discord.mode === 'webhook'
        ? Boolean(config.discord.has_alert_webhook_url)
        : false;

  const renderTabBadge = (enabled: boolean) => (
    <Badge size="xs" variant={enabled ? 'filled' : 'light'} color={enabled ? 'green' : 'gray'}>
      {enabled ? t('notifications.statusOn') : t('notifications.statusOff')}
    </Badge>
  );

  return (
    <Stack gap="md" miw={0} data-testid="notifications-page">
      <Group justify="space-between" align="center" wrap="wrap" gap="sm">
        <Group gap="sm" align="center">
          <Title order={3}>{t('notifications.title')}</Title>
          {config ? (
            <Badge
              size="sm"
              variant="light"
              color={activeCount > 0 ? 'teal' : 'gray'}
              data-testid="notifications-active-badge"
            >
              {t('notifications.activeBadge', { count: activeCount })}
            </Badge>
          ) : null}
        </Group>

        <Button
          size="xs"
          variant="default"
          leftSection={<IconRefresh size={14} />}
          loading={loading}
          onClick={() => void loadConfig()}
          data-testid="notifications-refresh-btn"
        >
          {tCommon('app.refresh')}
        </Button>
      </Group>

      {error ? (
        <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{error}</Text>
        </Alert>
      ) : null}

      {config && !config.can_hot_reload ? (
        <Alert
          color="blue"
          variant="light"
          icon={<IconInfoCircle size={16} />}
          data-testid="notifications-webserver-alert"
        >
          <Text size="sm">{t('notifications.webserverAlert')}</Text>
        </Alert>
      ) : null}

      {showSkeleton ? (
        <Stack gap="sm">
          <Skeleton height={40} />
          <Skeleton height={280} />
        </Stack>
      ) : (
        <Tabs
          value={activeTab}
          onChange={(val) => setActiveTab((val as NotificationChannelName) || 'discord')}
        >
          <Tabs.List mb="md">
            <Tabs.Tab
              value="discord"
              rightSection={renderTabBadge(Boolean(config?.discord.enabled))}
              data-testid="tab-discord"
            >
              {t('notifications.tabs.discord')}
            </Tabs.Tab>
            <Tabs.Tab
              value="telegram"
              rightSection={renderTabBadge(Boolean(config?.telegram.enabled))}
              data-testid="tab-telegram"
            >
              {t('notifications.tabs.telegram')}
            </Tabs.Tab>
            <Tabs.Tab
              value="webhook"
              rightSection={renderTabBadge(Boolean(config?.webhook.enabled))}
              data-testid="tab-webhook"
            >
              {t('notifications.tabs.webhook')}
            </Tabs.Tab>
          </Tabs.List>

          {/* Discord Tab */}
          <Tabs.Panel value="discord">
            <Card withBorder radius="md" p="md">
              <form onSubmit={handleSaveDiscord}>
                <Stack gap="md">
                  <Group justify="space-between" align="center" wrap="wrap" gap="sm">
                    <Switch
                      label={t('notifications.discord.enabled')}
                      {...discordForm.getInputProps('enabled', { type: 'checkbox' })}
                      data-testid="discord-enabled-switch"
                    />
                    <SegmentedControl
                      size="xs"
                      value={discordForm.values.mode}
                      onChange={(val) =>
                        discordForm.setFieldValue('mode', val as DiscordNotificationMode)
                      }
                      data={[
                        { label: t('notifications.discord.modeBotApp'), value: 'bot_app' },
                        { label: t('notifications.discord.modeWebhook'), value: 'webhook' },
                      ]}
                      data-testid="discord-mode-control"
                    />
                  </Group>

                  {discordForm.values.mode === 'bot_app' ? (
                    <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                      <TextInput
                        label={t('notifications.discord.applicationId')}
                        {...discordForm.getInputProps('application_id')}
                      />
                      <SecretField
                        label={t('notifications.discord.botToken')}
                        hasSecret={Boolean(config?.discord.has_bot_token)}
                        maskedSecret={config?.discord.bot_token_masked ?? ''}
                        emptyPlaceholder={t('notifications.secretEmptyPlaceholder')}
                        clearedPlaceholder={t('notifications.clearedPlaceholder')}
                        clearLabel={t('notifications.clearSecret')}
                        undoLabel={t('notifications.undoClearSecret')}
                        value={discordForm.values.bot_token}
                        cleared={discordForm.values.clear_bot_token}
                        onChange={(v) => discordForm.setFieldValue('bot_token', v)}
                        onToggleClear={(c) => discordForm.setFieldValue('clear_bot_token', c)}
                        testId="discord-bot-token"
                      />
                      <TextInput
                        label={t('notifications.discord.guildId')}
                        {...discordForm.getInputProps('guild_id')}
                      />
                      <TextInput
                        label={t('notifications.discord.channelId')}
                        {...discordForm.getInputProps('channel_id')}
                      />
                      <TextInput
                        label={t('notifications.discord.alertChannelId')}
                        {...discordForm.getInputProps('alert_channel_id')}
                      />
                      <TextInput
                        label={t('notifications.discord.ownerId')}
                        {...discordForm.getInputProps('owner_id')}
                      />
                    </SimpleGrid>
                  ) : (
                    <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                      <SecretField
                        label={t('notifications.discord.webhookUrl')}
                        hasSecret={Boolean(config?.discord.has_webhook_url)}
                        maskedSecret={config?.discord.webhook_url_masked ?? ''}
                        emptyPlaceholder={t('notifications.secretEmptyPlaceholder')}
                        clearedPlaceholder={t('notifications.clearedPlaceholder')}
                        clearLabel={t('notifications.clearSecret')}
                        undoLabel={t('notifications.undoClearSecret')}
                        value={discordForm.values.webhook_url}
                        cleared={discordForm.values.clear_webhook_url}
                        onChange={(v) => discordForm.setFieldValue('webhook_url', v)}
                        onToggleClear={(c) => discordForm.setFieldValue('clear_webhook_url', c)}
                        testId="discord-webhook-url"
                      />
                      <SecretField
                        label={t('notifications.discord.alertWebhookUrl')}
                        hasSecret={Boolean(config?.discord.has_alert_webhook_url)}
                        maskedSecret={config?.discord.alert_webhook_url_masked ?? ''}
                        emptyPlaceholder={t('notifications.secretEmptyPlaceholder')}
                        clearedPlaceholder={t('notifications.clearedPlaceholder')}
                        clearLabel={t('notifications.clearSecret')}
                        undoLabel={t('notifications.undoClearSecret')}
                        value={discordForm.values.alert_webhook_url}
                        cleared={discordForm.values.clear_alert_webhook_url}
                        onChange={(v) => discordForm.setFieldValue('alert_webhook_url', v)}
                        onToggleClear={(c) =>
                          discordForm.setFieldValue('clear_alert_webhook_url', c)
                        }
                        testId="discord-alert-webhook-url"
                      />
                    </SimpleGrid>
                  )}

                  <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                    <NumberInput
                      label={t('notifications.discord.timeout')}
                      min={1}
                      max={60}
                      step={1}
                      allowDecimal={false}
                      {...discordForm.getInputProps('timeout')}
                    />
                    <Stack justify="flex-end" pb={6}>
                      <Switch
                        label={t('notifications.allowCustomMessages')}
                        {...discordForm.getInputProps('allow_custom_messages', {
                          type: 'checkbox',
                        })}
                      />
                    </Stack>
                  </SimpleGrid>

                  <Divider />

                  <Stack gap="xs">
                    <Text size="sm" fw={600}>
                      {t('notifications.eventsTitle')}
                    </Text>
                    <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="xs">
                      {DISCORD_EVENT_KEYS.map((key) => (
                        <Switch
                          key={key}
                          size="sm"
                          label={t(`notifications.eventNames.${key}`)}
                          {...discordForm.getInputProps(`events.${key}`, { type: 'checkbox' })}
                        />
                      ))}
                    </SimpleGrid>
                  </Stack>

                  <Group justify="flex-end" gap="xs" wrap="wrap">
                    <Tooltip label={t('notifications.saveBeforeTest')} disabled={!discordDirty}>
                      <span>
                        <Button
                          size="xs"
                          variant="default"
                          leftSection={<IconSend size={14} />}
                          disabled={discordDirty}
                          loading={testingKey === 'discord:primary'}
                          onClick={() => void handleTest('discord', 'primary')}
                          data-testid="discord-test-primary-btn"
                        >
                          {t('notifications.testPrimary')}
                        </Button>
                      </span>
                    </Tooltip>
                    {hasDiscordAlertTarget ? (
                      <Tooltip label={t('notifications.saveBeforeTest')} disabled={!discordDirty}>
                        <span>
                          <Button
                            size="xs"
                            variant="default"
                            leftSection={<IconSend size={14} />}
                            disabled={discordDirty}
                            loading={testingKey === 'discord:alert'}
                            onClick={() => void handleTest('discord', 'alert')}
                            data-testid="discord-test-alert-btn"
                          >
                            {t('notifications.testAlert')}
                          </Button>
                        </span>
                      </Tooltip>
                    ) : null}
                    <Button
                      size="xs"
                      type="submit"
                      leftSection={<IconCheck size={14} />}
                      loading={savingChannel === 'discord'}
                      data-testid="discord-save-btn"
                    >
                      {saveLabel}
                    </Button>
                  </Group>
                </Stack>
              </form>
            </Card>
          </Tabs.Panel>

          {/* Telegram Tab */}
          <Tabs.Panel value="telegram">
            <Card withBorder radius="md" p="md">
              <form onSubmit={handleSaveTelegram}>
                <Stack gap="md">
                  <Switch
                    label={t('notifications.telegram.enabled')}
                    {...telegramForm.getInputProps('enabled', { type: 'checkbox' })}
                    data-testid="telegram-enabled-switch"
                  />

                  <SecretField
                    label={t('notifications.telegram.botToken')}
                    hasSecret={Boolean(config?.telegram.has_token)}
                    maskedSecret={config?.telegram.token_masked ?? ''}
                    emptyPlaceholder={t('notifications.secretEmptyPlaceholder')}
                    clearedPlaceholder={t('notifications.clearedPlaceholder')}
                    clearLabel={t('notifications.clearSecret')}
                    undoLabel={t('notifications.undoClearSecret')}
                    value={telegramForm.values.token}
                    cleared={telegramForm.values.clear_token}
                    onChange={(v) => telegramForm.setFieldValue('token', v)}
                    onToggleClear={(c) => telegramForm.setFieldValue('clear_token', c)}
                    testId="telegram-bot-token"
                  />

                  <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                    <TextInput
                      label={t('notifications.telegram.chatId')}
                      {...telegramForm.getInputProps('chat_id')}
                    />
                    <TextInput
                      label={t('notifications.telegram.topicId')}
                      {...telegramForm.getInputProps('topic_id')}
                    />
                  </SimpleGrid>

                  <TagsInput
                    label={t('notifications.telegram.authorizedUsers')}
                    placeholder={t('notifications.telegram.authorizedUsersPlaceholder')}
                    {...telegramForm.getInputProps('authorized_users')}
                  />

                  <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm">
                    <NumberInput
                      label={t('notifications.telegram.balanceDustLevel')}
                      min={0}
                      step={0.0001}
                      decimalScale={6}
                      {...telegramForm.getInputProps('balance_dust_level')}
                    />
                    <Stack justify="flex-end" pb={6}>
                      <Switch
                        label={t('notifications.allowCustomMessages')}
                        {...telegramForm.getInputProps('allow_custom_messages', {
                          type: 'checkbox',
                        })}
                      />
                    </Stack>
                    <Stack justify="flex-end" pb={6}>
                      <Switch
                        label={t('notifications.telegram.reload')}
                        {...telegramForm.getInputProps('reload', { type: 'checkbox' })}
                      />
                    </Stack>
                  </SimpleGrid>

                  <Divider />

                  <Stack gap="xs">
                    <Text size="sm" fw={600}>
                      {t('notifications.telegram.settingsTitle')}
                    </Text>
                    <SimpleGrid cols={{ base: 1, sm: 2, md: 3 }} spacing="xs">
                      {TELEGRAM_SETTING_KEYS.map((key) => (
                        <Group key={key} justify="space-between" wrap="nowrap" gap="xs">
                          <Text size="xs" fw={500} truncate>
                            {t(`notifications.telegram.settingKeys.${key}`)}
                          </Text>
                          <SegmentedControl
                            size="xs"
                            value={telegramForm.values.notification_settings[key]}
                            onChange={(val) =>
                              telegramForm.setFieldValue(
                                `notification_settings.${key}`,
                                val as TelegramNotificationSetting,
                              )
                            }
                            data={[
                              { label: t('notifications.telegram.modes.on'), value: 'on' },
                              { label: t('notifications.telegram.modes.silent'), value: 'silent' },
                              { label: t('notifications.telegram.modes.off'), value: 'off' },
                            ]}
                          />
                        </Group>
                      ))}
                    </SimpleGrid>
                  </Stack>

                  <Group justify="flex-end" gap="xs" wrap="wrap">
                    <Tooltip label={t('notifications.saveBeforeTest')} disabled={!telegramDirty}>
                      <span>
                        <Button
                          size="xs"
                          variant="default"
                          leftSection={<IconSend size={14} />}
                          disabled={telegramDirty}
                          loading={testingKey === 'telegram:primary'}
                          onClick={() => void handleTest('telegram', 'primary')}
                          data-testid="telegram-test-btn"
                        >
                          {t('notifications.testSend')}
                        </Button>
                      </span>
                    </Tooltip>
                    <Button
                      size="xs"
                      type="submit"
                      leftSection={<IconCheck size={14} />}
                      loading={savingChannel === 'telegram'}
                      data-testid="telegram-save-btn"
                    >
                      {saveLabel}
                    </Button>
                  </Group>
                </Stack>
              </form>
            </Card>
          </Tabs.Panel>

          {/* Webhook Tab */}
          <Tabs.Panel value="webhook">
            <Card withBorder radius="md" p="md">
              <form onSubmit={handleSaveWebhook}>
                <Stack gap="md">
                  <Group justify="space-between" align="center" wrap="wrap" gap="sm">
                    <Switch
                      label={t('notifications.webhook.enabled')}
                      {...webhookForm.getInputProps('enabled', { type: 'checkbox' })}
                      data-testid="webhook-enabled-switch"
                    />
                    <SegmentedControl
                      size="xs"
                      value={webhookForm.values.format}
                      onChange={(val) =>
                        webhookForm.setFieldValue('format', val as WebhookFormat)
                      }
                      data={[
                        { label: t('notifications.webhook.formatJson'), value: 'json' },
                        { label: t('notifications.webhook.formatForm'), value: 'form' },
                        { label: t('notifications.webhook.formatRaw'), value: 'raw' },
                      ]}
                      data-testid="webhook-format-control"
                    />
                  </Group>

                  <SecretField
                    label={t('notifications.webhook.url')}
                    hasSecret={Boolean(config?.webhook.has_url)}
                    maskedSecret={config?.webhook.url_masked ?? ''}
                    emptyPlaceholder={t('notifications.secretEmptyPlaceholder')}
                    clearedPlaceholder={t('notifications.clearedPlaceholder')}
                    clearLabel={t('notifications.clearSecret')}
                    undoLabel={t('notifications.undoClearSecret')}
                    value={webhookForm.values.url}
                    cleared={webhookForm.values.clear_url}
                    onChange={(v) => webhookForm.setFieldValue('url', v)}
                    onToggleClear={(c) => webhookForm.setFieldValue('clear_url', c)}
                    testId="webhook-url"
                  />

                  <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm">
                    <NumberInput
                      label={t('notifications.webhook.retries')}
                      min={0}
                      max={10}
                      step={1}
                      allowDecimal={false}
                      {...webhookForm.getInputProps('retries')}
                    />
                    <NumberInput
                      label={t('notifications.webhook.retryDelay')}
                      min={0}
                      max={60}
                      step={0.1}
                      decimalScale={2}
                      {...webhookForm.getInputProps('retry_delay')}
                    />
                    <NumberInput
                      label={t('notifications.webhook.timeout')}
                      min={1}
                      max={60}
                      step={1}
                      allowDecimal={false}
                      {...webhookForm.getInputProps('timeout')}
                    />
                  </SimpleGrid>

                  <Switch
                    label={t('notifications.allowCustomMessages')}
                    {...webhookForm.getInputProps('allow_custom_messages', { type: 'checkbox' })}
                  />

                  <Divider />

                  <Stack gap="xs">
                    <Text size="sm" fw={600}>
                      {t('notifications.eventsTitle')}
                    </Text>
                    <SimpleGrid cols={{ base: 2, sm: 5 }} spacing="xs">
                      {WEBHOOK_EVENT_KEYS.map((key) => (
                        <Switch
                          key={key}
                          size="sm"
                          label={t(`notifications.eventNames.${key}`)}
                          {...webhookForm.getInputProps(`events.${key}`, { type: 'checkbox' })}
                        />
                      ))}
                    </SimpleGrid>
                  </Stack>

                  <Group justify="flex-end" gap="xs" wrap="wrap">
                    <Tooltip label={t('notifications.saveBeforeTest')} disabled={!webhookDirty}>
                      <span>
                        <Button
                          size="xs"
                          variant="default"
                          leftSection={<IconSend size={14} />}
                          disabled={webhookDirty}
                          loading={testingKey === 'webhook:primary'}
                          onClick={() => void handleTest('webhook', 'primary')}
                          data-testid="webhook-test-btn"
                        >
                          {t('notifications.testSend')}
                        </Button>
                      </span>
                    </Tooltip>
                    <Button
                      size="xs"
                      type="submit"
                      leftSection={<IconCheck size={14} />}
                      loading={savingChannel === 'webhook'}
                      data-testid="webhook-save-btn"
                    >
                      {saveLabel}
                    </Button>
                  </Group>
                </Stack>
              </form>
            </Card>
          </Tabs.Panel>
        </Tabs>
      )}
    </Stack>
  );
}
