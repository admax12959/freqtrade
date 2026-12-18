import { type CSSProperties, type ReactNode, useCallback, useEffect, useRef, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Badge,
  Box,
  Button,
  Card,
  Divider,
  Group,
  NumberInput,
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
  IconEye,
  IconEyeOff,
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
  NotificationBriefStyle,
  NotificationChannelName,
  NotificationsConfigResponse,
  NotificationsGlobalUpdatePayload,
  NotificationsUpdateResponse,
  NotificationTestSampleType,
  NotificationTestTarget,
  TelegramNotificationConfig,
  TelegramNotificationSetting,
  TelegramNotificationSettings,
  TelegramNotificationUpdatePayload,
  UnifiedNotificationEventKey,
  WebhookFormat,
  WebhookNotificationConfig,
  WebhookNotificationEvents,
  WebhookNotificationUpdatePayload,
  WickOpportunityLevel,
  WickOpportunityPolicyConfig,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useBotStore } from '@/store/botStore';

const NOTIF_RESOURCE_KEY = 'ops:notifications';

const UNIFIED_EVENT_GROUPS: readonly {
  groupKey: 'trading' | 'risk' | 'system';
  keys: readonly UnifiedNotificationEventKey[];
}[] = [
  {
    groupKey: 'trading',
    keys: ['entry', 'entry_fill', 'entry_cancel', 'exit', 'exit_fill', 'exit_cancel'],
  },
  {
    groupKey: 'risk',
    keys: [
      'protection_trigger',
      'protection_trigger_global',
      'liquidation_warning',
      'warning',
      'exception',
    ],
  },
  {
    groupKey: 'system',
    keys: ['startup', 'status', 'strategy_msg', 'wick_opportunity'],
  },
];

const WEBHOOK_EVENT_KEYS: readonly (keyof WebhookNotificationEvents)[] = [
  'entry_fill',
  'exit_fill',
  'warning',
  'exception',
  'startup',
  'wick_opportunity',
];

const DEFAULT_WICK_OPP_POLICY: WickOpportunityPolicyConfig = {
  level: 'market_panic_only',
  cooldown_sec: 300,
  notify_in_observe_only: true,
};

const NON_AUTH_INPUT_PROPS = {
  autoComplete: 'off',
  autoCorrect: 'off',
  autoCapitalize: 'none',
  spellCheck: false,
  'data-1p-ignore': 'true',
  'data-lpignore': 'true',
  'data-bwignore': 'true',
} as const;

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
  authorized_user_ids: string[];
  enable_interactions: boolean;
  webhook_url: string;
  clear_webhook_url: boolean;
  alert_webhook_url: string;
  clear_alert_webhook_url: boolean;
  timeout: number;
  events: DiscordNotificationEvents;
}

interface TelegramFormValues {
  enabled: boolean;
  token: string;
  clear_token: boolean;
  chat_id: string;
  topic_id: string;
  authorized_users: string[];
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
  events: WebhookNotificationEvents;
}

const DEFAULT_DISCORD_EVENTS: DiscordNotificationEvents = {
  entry: false,
  entry_fill: true,
  entry_cancel: false,
  exit: false,
  exit_fill: true,
  exit_cancel: false,
  protection_trigger: true,
  protection_trigger_global: true,
  liquidation_warning: true,
  warning: true,
  exception: true,
  startup: true,
  status: false,
  strategy_msg: true,
  wick_opportunity: true,
};

const DEFAULT_TELEGRAM_SETTINGS: TelegramNotificationSettings = {
  entry: 'on',
  entry_fill: 'on',
  entry_cancel: 'on',
  exit: 'on',
  exit_fill: 'on',
  exit_cancel: 'on',
  protection_trigger: 'on',
  protection_trigger_global: 'on',
  liquidation_warning: 'on',
  warning: 'on',
  exception: 'on',
  startup: 'on',
  status: 'on',
  strategy_msg: 'on',
  wick_opportunity: 'on',
};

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
  authorized_user_ids: [],
  enable_interactions: true,
  webhook_url: '',
  clear_webhook_url: false,
  alert_webhook_url: '',
  clear_alert_webhook_url: false,
  timeout: 10,
  events: { ...DEFAULT_DISCORD_EVENTS },
};

const DEFAULT_TELEGRAM_FORM: TelegramFormValues = {
  enabled: false,
  token: '',
  clear_token: false,
  chat_id: '',
  topic_id: '',
  authorized_users: [],
  balance_dust_level: 0.01,
  reload: true,
  notification_settings: { ...DEFAULT_TELEGRAM_SETTINGS },
};

const DEFAULT_WEBHOOK_FORM: WebhookFormValues = {
  enabled: false,
  url: '',
  clear_url: false,
  format: 'json',
  retries: 1,
  retry_delay: 0.1,
  timeout: 10,
  events: {
    entry_fill: true,
    exit_fill: true,
    warning: true,
    exception: true,
    startup: false,
    wick_opportunity: true,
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
    authorized_user_ids: [...(cfg.authorized_user_ids ?? [])],
    enable_interactions: cfg.enable_interactions ?? true,
    webhook_url: '',
    clear_webhook_url: false,
    alert_webhook_url: '',
    clear_alert_webhook_url: false,
    timeout: cfg.timeout,
    events: { ...DEFAULT_DISCORD_EVENTS, ...cfg.events },
  };
}

function toTelegramFormValues(cfg: TelegramNotificationConfig): TelegramFormValues {
  return {
    enabled: cfg.enabled,
    token: '',
    clear_token: false,
    chat_id: cfg.chat_id,
    topic_id: cfg.topic_id,
    authorized_users: [...(cfg.authorized_users ?? [])],
    balance_dust_level: cfg.balance_dust_level,
    reload: cfg.reload,
    notification_settings: { ...DEFAULT_TELEGRAM_SETTINGS, ...cfg.notification_settings },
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
    events: { ...DEFAULT_WEBHOOK_FORM.events, ...cfg.events },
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

function mergePendingTags(current: string[], draft: string): string[] {
  const pending = draft
    .split(/[\s,;]+/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (pending.length === 0) {
    return Array.from(new Set(current.map((s) => s.trim()).filter(Boolean)));
  }
  return Array.from(new Set([...current.map((s) => s.trim()).filter(Boolean), ...pending]));
}

interface SecretFieldProps {
  name: string;
  label: string;
  hasSecret: boolean;
  maskedSecret: string;
  emptyPlaceholder: string;
  savedPlaceholder: string;
  clearedPlaceholder: string;
  savedBadgeText: string;
  modifiedBadgeText: string;
  clearedBadgeText: string;
  notSetBadgeText: string;
  clearLabel: string;
  undoLabel: string;
  showInputLabel: string;
  hideInputLabel: string;
  value: string;
  cleared: boolean;
  onChange: (next: string) => void;
  onToggleClear: (nextCleared: boolean) => void;
  testId?: string;
}

/**
 * Autofill-resistant secret input:
 * - Permanently renders `type="text"` with `autoComplete="off"` (never `type="password"` or
 *   `autocomplete="new-password"`) so Chrome/Safari password managers never inject saved login
 *   credentials (`admin` / password), never offer Strong Password generation, and never prompt
 *   to overwrite the site login password on Save.
 * - Visually masks typed input with CSS `-webkit-text-security: disc` (toggleable via eye button).
 * - Displays an explicit status badge (`已配置 · MTU••••qYK0`) so saved secrets always echo back.
 */
function SecretField({
  name,
  label,
  hasSecret,
  maskedSecret,
  emptyPlaceholder,
  savedPlaceholder,
  clearedPlaceholder,
  savedBadgeText,
  modifiedBadgeText,
  clearedBadgeText,
  notSetBadgeText,
  clearLabel,
  undoLabel,
  showInputLabel,
  hideInputLabel,
  value,
  cleared,
  onChange,
  onToggleClear,
  testId,
}: SecretFieldProps) {
  const [revealed, setRevealed] = useState(false);

  useEffect(() => {
    if (!value) {
      setRevealed(false);
    }
  }, [value]);

  const hasTypedValue = !cleared && value.length > 0;
  const isMasked = hasTypedValue && !revealed;
  const placeholder = cleared
    ? clearedPlaceholder
    : hasSecret && maskedSecret
      ? savedPlaceholder
      : emptyPlaceholder;

  const badge = cleared ? (
    <Badge size="xs" variant="light" color="red" data-testid={testId ? `${testId}-status` : undefined}>
      {clearedBadgeText}
    </Badge>
  ) : hasTypedValue ? (
    <Badge size="xs" variant="light" color="blue" data-testid={testId ? `${testId}-status` : undefined}>
      {modifiedBadgeText}
    </Badge>
  ) : hasSecret ? (
    <Badge size="xs" variant="light" color="teal" data-testid={testId ? `${testId}-status` : undefined}>
      {savedBadgeText}
    </Badge>
  ) : (
    <Badge size="xs" variant="light" color="gray" data-testid={testId ? `${testId}-status` : undefined}>
      {notSetBadgeText}
    </Badge>
  );

  return (
    <Stack gap={4}>
      <Group justify="space-between" align="center" gap="xs" wrap="nowrap">
        <Text component="label" htmlFor={name} size="sm" fw={500}>
          {label}
        </Text>
        {badge}
      </Group>
      <Group gap="xs" align="center" wrap="nowrap">
        <TextInput
          id={name}
          name={name}
          style={{ flex: 1 }}
          type="text"
          placeholder={placeholder}
          value={cleared ? '' : value}
          disabled={cleared}
          styles={
            isMasked
              ? { input: { WebkitTextSecurity: 'disc' } as CSSProperties }
              : undefined
          }
          data-masked={isMasked ? 'true' : 'false'}
          onChange={(e) => onChange(e.currentTarget.value)}
          data-testid={testId}
          rightSection={
            hasTypedValue ? (
              <ActionIcon
                type="button"
                variant="subtle"
                color="gray"
                size="sm"
                aria-label={revealed ? hideInputLabel : showInputLabel}
                aria-pressed={revealed}
                onClick={() => setRevealed((prev) => !prev)}
              >
                {revealed ? <IconEyeOff size={15} /> : <IconEye size={15} />}
              </ActionIcon>
            ) : null
          }
          {...NON_AUTH_INPUT_PROPS}
        />
        {hasSecret ? (
          <Button
            type="button"
            size="sm"
            variant={cleared ? 'light' : 'default'}
            color={cleared ? 'red' : 'gray'}
            onClick={() => {
              setRevealed(false);
              onToggleClear(!cleared);
            }}
            data-testid={testId ? `${testId}-clear` : undefined}
          >
            {cleared ? undoLabel : clearLabel}
          </Button>
        ) : null}
      </Group>
    </Stack>
  );
}

interface AuthorizedUsersInputProps {
  name: string;
  label: string;
  placeholder: string;
  description: string;
  value: string[];
  draft: string;
  onChange: (next: string[]) => void;
  onDraftChange: (nextDraft: string) => void;
  testId?: string;
}

function AuthorizedUsersInput({
  name,
  label,
  placeholder,
  description,
  value,
  draft,
  onChange,
  onDraftChange,
  testId,
}: AuthorizedUsersInputProps) {
  return (
    <TagsInput
      id={name}
      name={name}
      label={label}
      placeholder={placeholder}
      description={description}
      value={value}
      searchValue={draft}
      onSearchChange={onDraftChange}
      onChange={onChange}
      splitChars={[',', ' ', ';']}
      onBlur={() => {
        if (draft.trim()) {
          onChange(mergePendingTags(value, draft));
          onDraftChange('');
        }
      }}
      data-testid={testId}
      {...NON_AUTH_INPUT_PROPS}
    />
  );
}

interface SectionBlockProps {
  title: string;
  hint?: string;
  children: ReactNode;
}

function SectionBlock({ title, hint, children }: SectionBlockProps) {
  return (
    <Stack gap="sm">
      <Group justify="space-between" align="baseline" wrap="wrap" gap="xs">
        <Text size="xs" fw={700} tt="uppercase" c="dimmed" lts={0.5}>
          {title}
        </Text>
        {hint ? (
          <Text size="xs" c="dimmed">
            {hint}
          </Text>
        ) : null}
      </Group>
      {children}
    </Stack>
  );
}

interface ChannelHeaderProps {
  switchNode: ReactNode;
  dirty: boolean;
  dirtyLabel: string;
  rightControl: ReactNode;
}

function ChannelHeader({ switchNode, dirty, dirtyLabel, rightControl }: ChannelHeaderProps) {
  return (
    <Group justify="space-between" align="center" wrap="wrap" gap="sm">
      <Group gap="sm" align="center">
        {switchNode}
        {dirty ? (
          <Badge size="xs" variant="light" color="yellow">
            {dirtyLabel}
          </Badge>
        ) : null}
      </Group>
      {rightControl}
    </Group>
  );
}

interface EventRuleRowProps {
  label: string;
  value: string;
  options: { label: string; value: string }[];
  onChange: (next: string) => void;
  testId?: string;
}

function EventRuleRow({ label, value, options, onChange, testId }: EventRuleRowProps) {
  return (
    <Box
      px="sm"
      py={6}
      style={{
        border: '1px solid var(--mantine-color-default-border)',
        borderRadius: 'var(--mantine-radius-sm)',
      }}
    >
      <Group justify="space-between" align="center" wrap="nowrap" gap="sm">
        <Text size="xs" fw={500} truncate miw={0}>
          {label}
        </Text>
        <SegmentedControl
          size="xs"
          value={value}
          onChange={onChange}
          data={options}
          data-testid={testId}
          style={{ flexShrink: 0 }}
        />
      </Group>
    </Box>
  );
}

interface ChannelFooterProps {
  dirty: boolean;
  dirtyHint: string;
  syncedHint: string;
  actions: ReactNode;
}

function ChannelFooter({ dirty, dirtyHint, syncedHint, actions }: ChannelFooterProps) {
  return (
    <>
      <Divider />
      <Group justify="space-between" align="center" wrap="wrap" gap="sm">
        <Text size="xs" c={dirty ? 'yellow' : 'dimmed'}>
          {dirty ? dirtyHint : syncedHint}
        </Text>
        <Group justify="flex-end" gap="xs" wrap="wrap">
          {actions}
        </Group>
      </Group>
    </>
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
  const [savingGlobal, setSavingGlobal] = useState(false);
  const [cooldownDraft, setCooldownDraft] = useState<number>(DEFAULT_WICK_OPP_POLICY.cooldown_sec);
  const [testingKey, setTestingKey] = useState<string | null>(null);
  const [discordAuthDraft, setDiscordAuthDraft] = useState('');
  const [telegramAuthDraft, setTelegramAuthDraft] = useState('');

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
      setDiscordAuthDraft('');

      const telegramVals = toTelegramFormValues(next.telegram);
      telegramForm.setValues(telegramVals);
      telegramForm.resetDirty(telegramVals);
      setTelegramAuthDraft('');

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
      setDiscordAuthDraft('');
    } else if (channel === 'telegram') {
      const vals = toTelegramFormValues(res.telegram);
      telegramForm.setValues(vals);
      telegramForm.resetDirty(vals);
      setTelegramAuthDraft('');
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

  const handleUpdateGlobal = async (patch: NotificationsGlobalUpdatePayload) => {
    if (!activeBotId) {
      return;
    }
    setSavingGlobal(true);
    try {
      const res = await notificationsApi.updateGlobal(activeBotId, patch);
      if (mountedRef.current) {
        setConfig(res);
        setCooldownDraft(res.wick_opportunity?.cooldown_sec ?? DEFAULT_WICK_OPP_POLICY.cooldown_sec);
        const label = t('notifications.globalChannelLabel');
        notifications.show({
          color: 'teal',
          title: res.reloaded
            ? t('notifications.saveReloadedTitle')
            : t('notifications.savePersistedTitle'),
          message: res.reloaded
            ? t('notifications.saveReloadedMsg', { channel: label })
            : t('notifications.savePersistedMsg', { channel: label }),
        });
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
        setSavingGlobal(false);
      }
    }
  };

  const handleSaveDiscord = discordForm.onSubmit(async (values) => {
    if (!activeBotId) {
      return;
    }
    setSavingChannel('discord');
    try {
      const mergedAuthorizedUsers = mergePendingTags(values.authorized_user_ids, discordAuthDraft);
      const payload: DiscordNotificationUpdatePayload = {
        enabled: values.enabled,
        mode: values.mode,
        application_id: values.application_id.trim(),
        guild_id: values.guild_id.trim(),
        channel_id: values.channel_id.trim(),
        alert_channel_id: values.alert_channel_id.trim(),
        owner_id: values.owner_id.trim(),
        authorized_user_ids: mergedAuthorizedUsers,
        enable_interactions: values.enable_interactions,
        timeout: clampInt(values.timeout, 1, 60, 10),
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
      const mergedAuthorizedUsers = mergePendingTags(values.authorized_users, telegramAuthDraft);
      const payload: TelegramNotificationUpdatePayload = {
        enabled: values.enabled,
        chat_id: values.chat_id.trim(),
        topic_id: values.topic_id.trim(),
        authorized_users: mergedAuthorizedUsers,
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
    sampleType: NotificationTestSampleType = 'connectivity',
  ) => {
    if (!activeBotId) {
      return;
    }
    const key = `${channel}:${target}:${sampleType}`;
    setTestingKey(key);
    try {
      const res = await notificationsApi.testChannel(activeBotId, channel, {
        target,
        ...(sampleType !== 'connectivity' ? { sample_type: sampleType } : {}),
      });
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

  const discordDirty = discordForm.isDirty() || discordAuthDraft.trim().length > 0;
  const telegramDirty = telegramForm.isDirty() || telegramAuthDraft.trim().length > 0;
  const webhookDirty = webhookForm.isDirty();

  const hasDiscordAlertTarget =
    config?.discord.mode === 'bot_app'
      ? Boolean((config.discord.alert_channel_id ?? '').trim())
      : config?.discord.mode === 'webhook'
        ? Boolean(config.discord.has_alert_webhook_url)
        : false;

  const wickOppPolicy: WickOpportunityPolicyConfig =
    config?.wick_opportunity ?? DEFAULT_WICK_OPP_POLICY;

  useEffect(() => {
    setCooldownDraft(wickOppPolicy.cooldown_sec);
  }, [wickOppPolicy.cooldown_sec]);

  const wickOppLevelOptions = [
    { label: t('notifications.wickOpportunity.levelPanic'), value: 'market_panic_only' },
    { label: t('notifications.wickOpportunity.levelAll'), value: 'all_spikes' },
    { label: t('notifications.wickOpportunity.levelEligible'), value: 'eligible_only' },
  ];

  const commitCooldownDraft = () => {
    const nextVal = clampInt(cooldownDraft, 30, 3600, wickOppPolicy.cooldown_sec);
    setCooldownDraft(nextVal);
    if (nextVal !== wickOppPolicy.cooldown_sec) {
      void handleUpdateGlobal({ wick_opportunity: { cooldown_sec: nextVal } });
    }
  };

  const briefStyleOptions = [
    { label: t('notifications.briefStyles.default'), value: 'default' },
    { label: t('notifications.briefStyles.decision'), value: 'decision' },
  ];

  const binaryEventOptions = [
    { label: t('notifications.modes.on'), value: 'on' },
    { label: t('notifications.modes.off'), value: 'off' },
  ];

  const triStateEventOptions = [
    { label: t('notifications.modes.on'), value: 'on' },
    { label: t('notifications.modes.silent'), value: 'silent' },
    { label: t('notifications.modes.off'), value: 'off' },
  ];

  const secretSharedCopy = {
    emptyPlaceholder: t('notifications.secretEmptyPlaceholder'),
    clearedPlaceholder: t('notifications.clearedPlaceholder'),
    modifiedBadgeText: t('notifications.secretModifiedBadge'),
    clearedBadgeText: t('notifications.secretClearedBadge'),
    notSetBadgeText: t('notifications.secretNotSetBadge'),
    clearLabel: t('notifications.clearSecret'),
    undoLabel: t('notifications.undoClearSecret'),
    showInputLabel: t('notifications.secretShowInput'),
    hideInputLabel: t('notifications.secretHideInput'),
  };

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

        <Group gap="sm" align="center" wrap="wrap">
          {config ? (
            <>
              <Tooltip label={t('notifications.briefStyleHint')} multiline maw={320}>
                <Group gap={6} align="center">
                  <Text size="xs" c="dimmed" fw={500}>
                    {t('notifications.briefStyleLabel')}
                  </Text>
                  <SegmentedControl
                    size="xs"
                    value={config.brief_style ?? 'default'}
                    disabled={savingGlobal}
                    onChange={(val) =>
                      void handleUpdateGlobal({ brief_style: val as NotificationBriefStyle })
                    }
                    data={briefStyleOptions}
                    data-testid="notifications-brief-style"
                  />
                </Group>
              </Tooltip>
              <Switch
                size="sm"
                label={t('notifications.disableEmoji')}
                checked={config.disable_emoji ?? true}
                disabled={savingGlobal}
                onChange={(e) =>
                  void handleUpdateGlobal({ disable_emoji: e.currentTarget.checked })
                }
                data-testid="notifications-disable-emoji-switch"
              />
            </>
          ) : null}
          <Button
            type="button"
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

      {config ? (
        <Card
          withBorder
          radius="md"
          p="sm"
          data-testid="notifications-wick-opportunity-card"
        >
          <Group justify="space-between" align="center" wrap="wrap" gap="sm">
            <Stack gap={2}>
              <Text size="sm" fw={600}>
                {t('notifications.wickOpportunity.title')}
              </Text>
              <Text size="xs" c="dimmed">
                {t('notifications.wickOpportunity.hint')}
              </Text>
            </Stack>
            <Group gap="md" align="center" wrap="wrap">
              <Group gap={6} align="center">
                <Text size="xs" c="dimmed" fw={500}>
                  {t('notifications.wickOpportunity.levelLabel')}
                </Text>
                <SegmentedControl
                  size="xs"
                  value={wickOppPolicy.level}
                  disabled={savingGlobal}
                  onChange={(val) =>
                    void handleUpdateGlobal({
                      wick_opportunity: { level: val as WickOpportunityLevel },
                    })
                  }
                  data={wickOppLevelOptions}
                  data-testid="wick-opp-level-control"
                />
              </Group>
              <Group gap={6} align="center">
                <Text size="xs" c="dimmed" fw={500}>
                  {t('notifications.wickOpportunity.cooldownLabel')}
                </Text>
                <NumberInput
                  size="xs"
                  w={88}
                  min={30}
                  max={3600}
                  step={30}
                  allowDecimal={false}
                  disabled={savingGlobal}
                  value={cooldownDraft}
                  onChange={(val) => {
                    if (typeof val === 'number' && Number.isFinite(val)) {
                      setCooldownDraft(val);
                    }
                  }}
                  onBlur={commitCooldownDraft}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      commitCooldownDraft();
                    }
                  }}
                  aria-label={t('notifications.wickOpportunity.cooldownLabel')}
                  data-testid="wick-opp-cooldown-input"
                />
              </Group>
              <Switch
                size="sm"
                label={t('notifications.wickOpportunity.observeLabel')}
                checked={wickOppPolicy.notify_in_observe_only}
                disabled={savingGlobal}
                onChange={(e) =>
                  void handleUpdateGlobal({
                    wick_opportunity: { notify_in_observe_only: e.currentTarget.checked },
                  })
                }
                data-testid="wick-opp-observe-switch"
              />
            </Group>
          </Group>
        </Card>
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
              <form
                onSubmit={handleSaveDiscord}
                autoComplete="off"
                aria-label={t('notifications.tabs.discord')}
                data-testid="discord-config-form"
              >
                <Stack gap="md">
                  <ChannelHeader
                    switchNode={
                      <Switch
                        label={t('notifications.discord.enabled')}
                        {...discordForm.getInputProps('enabled', { type: 'checkbox' })}
                        data-testid="discord-enabled-switch"
                      />
                    }
                    dirty={discordDirty}
                    dirtyLabel={t('notifications.dirtyBadge')}
                    rightControl={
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
                    }
                  />

                  <Divider />

                  <SectionBlock title={t('notifications.sections.connection')}>
                    {discordForm.values.mode === 'bot_app' ? (
                      <Stack gap="sm">
                        <SecretField
                          name="discord_bot_token"
                          label={t('notifications.discord.botToken')}
                          hasSecret={Boolean(config?.discord.has_bot_token)}
                          maskedSecret={config?.discord.bot_token_masked ?? ''}
                          savedPlaceholder={t('notifications.secretSavedPlaceholder', {
                            masked: config?.discord.bot_token_masked ?? '',
                          })}
                          savedBadgeText={t('notifications.secretSavedBadge', {
                            masked: config?.discord.bot_token_masked ?? '',
                          })}
                          value={discordForm.values.bot_token}
                          cleared={discordForm.values.clear_bot_token}
                          onChange={(v) => discordForm.setFieldValue('bot_token', v)}
                          onToggleClear={(c) => discordForm.setFieldValue('clear_bot_token', c)}
                          testId="discord-bot-token"
                          {...secretSharedCopy}
                        />
                        <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                          <TextInput
                            id="discord_channel_id"
                            name="discord_channel_id"
                            label={t('notifications.discord.channelId')}
                            {...discordForm.getInputProps('channel_id')}
                            {...NON_AUTH_INPUT_PROPS}
                          />
                          <TextInput
                            id="discord_alert_channel_id"
                            name="discord_alert_channel_id"
                            label={t('notifications.discord.alertChannelId')}
                            {...discordForm.getInputProps('alert_channel_id')}
                            {...NON_AUTH_INPUT_PROPS}
                          />
                          <TextInput
                            id="discord_guild_id"
                            name="discord_guild_id"
                            label={t('notifications.discord.guildId')}
                            {...discordForm.getInputProps('guild_id')}
                            {...NON_AUTH_INPUT_PROPS}
                          />
                          <TextInput
                            id="discord_owner_id"
                            name="discord_owner_id"
                            label={t('notifications.discord.ownerId')}
                            {...discordForm.getInputProps('owner_id')}
                            {...NON_AUTH_INPUT_PROPS}
                          />
                          <TextInput
                            id="discord_application_id"
                            name="discord_application_id"
                            label={t('notifications.discord.applicationId')}
                            {...discordForm.getInputProps('application_id')}
                            {...NON_AUTH_INPUT_PROPS}
                          />
                        </SimpleGrid>

                        <AuthorizedUsersInput
                          name="discord_authorized_user_ids"
                          label={t('notifications.discord.authorizedUsers')}
                          placeholder={t('notifications.discord.authorizedUsersPlaceholder')}
                          description={t('notifications.discord.authorizedUsersHint')}
                          value={discordForm.values.authorized_user_ids}
                          draft={discordAuthDraft}
                          onChange={(next) => discordForm.setFieldValue('authorized_user_ids', next)}
                          onDraftChange={setDiscordAuthDraft}
                          testId="discord-authorized-users"
                        />
                      </Stack>
                    ) : (
                      <Stack gap="sm">
                        <SecretField
                          name="discord_webhook_url"
                          label={t('notifications.discord.webhookUrl')}
                          hasSecret={Boolean(config?.discord.has_webhook_url)}
                          maskedSecret={config?.discord.webhook_url_masked ?? ''}
                          savedPlaceholder={t('notifications.secretSavedPlaceholder', {
                            masked: config?.discord.webhook_url_masked ?? '',
                          })}
                          savedBadgeText={t('notifications.secretSavedBadge', {
                            masked: config?.discord.webhook_url_masked ?? '',
                          })}
                          value={discordForm.values.webhook_url}
                          cleared={discordForm.values.clear_webhook_url}
                          onChange={(v) => discordForm.setFieldValue('webhook_url', v)}
                          onToggleClear={(c) => discordForm.setFieldValue('clear_webhook_url', c)}
                          testId="discord-webhook-url"
                          {...secretSharedCopy}
                        />
                        <SecretField
                          name="discord_alert_webhook_url"
                          label={t('notifications.discord.alertWebhookUrl')}
                          hasSecret={Boolean(config?.discord.has_alert_webhook_url)}
                          maskedSecret={config?.discord.alert_webhook_url_masked ?? ''}
                          savedPlaceholder={t('notifications.secretSavedPlaceholder', {
                            masked: config?.discord.alert_webhook_url_masked ?? '',
                          })}
                          savedBadgeText={t('notifications.secretSavedBadge', {
                            masked: config?.discord.alert_webhook_url_masked ?? '',
                          })}
                          value={discordForm.values.alert_webhook_url}
                          cleared={discordForm.values.clear_alert_webhook_url}
                          onChange={(v) => discordForm.setFieldValue('alert_webhook_url', v)}
                          onToggleClear={(c) =>
                            discordForm.setFieldValue('clear_alert_webhook_url', c)
                          }
                          testId="discord-alert-webhook-url"
                          {...secretSharedCopy}
                        />
                      </Stack>
                    )}
                  </SectionBlock>

                  <Divider />

                  <SectionBlock title={t('notifications.sections.delivery')}>
                    <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm" style={{ alignItems: 'end' }}>
                      <NumberInput
                        id="discord_timeout"
                        name="discord_timeout"
                        label={t('notifications.discord.timeout')}
                        min={1}
                        max={60}
                        step={1}
                        allowDecimal={false}
                        {...discordForm.getInputProps('timeout')}
                      />
                      {discordForm.values.mode === 'bot_app' ? (
                        <Switch
                          mb={6}
                          label={t('notifications.discord.enableInteractions')}
                          {...discordForm.getInputProps('enable_interactions', {
                            type: 'checkbox',
                          })}
                          data-testid="discord-enable-interactions-switch"
                        />
                      ) : null}
                    </SimpleGrid>
                  </SectionBlock>

                  <Divider />

                  <SectionBlock
                    title={t('notifications.sections.events')}
                    hint={t('notifications.eventsHintBinary')}
                  >
                    <Stack gap="sm">
                      {UNIFIED_EVENT_GROUPS.map((group) => (
                        <Stack key={group.groupKey} gap={6}>
                          <Text size="xs" fw={600} c="dimmed">
                            {t(`notifications.eventGroups.${group.groupKey}`)}
                          </Text>
                          <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="xs">
                            {group.keys.map((key) => (
                              <EventRuleRow
                                key={key}
                                label={t(`notifications.eventNames.${key}`)}
                                value={discordForm.values.events[key] ? 'on' : 'off'}
                                options={binaryEventOptions}
                                onChange={(val) =>
                                  discordForm.setFieldValue(`events.${key}`, val === 'on')
                                }
                                testId={`discord-event-${key}`}
                              />
                            ))}
                          </SimpleGrid>
                        </Stack>
                      ))}
                    </Stack>
                  </SectionBlock>

                  <ChannelFooter
                    dirty={discordDirty}
                    dirtyHint={t('notifications.saveBeforeTest')}
                    syncedHint={t('notifications.syncedHint')}
                    actions={
                      <>
                        <Tooltip label={t('notifications.saveBeforeTest')} disabled={!discordDirty}>
                          <span>
                            <Button
                              type="button"
                              size="xs"
                              variant="default"
                              leftSection={<IconSend size={14} />}
                              disabled={discordDirty}
                              loading={testingKey === 'discord:primary:connectivity'}
                              onClick={() => void handleTest('discord', 'primary')}
                              data-testid="discord-test-primary-btn"
                            >
                              {t('notifications.testPrimary')}
                            </Button>
                          </span>
                        </Tooltip>
                        {hasDiscordAlertTarget ? (
                          <Tooltip
                            label={t('notifications.saveBeforeTest')}
                            disabled={!discordDirty}
                          >
                            <span>
                              <Button
                                type="button"
                                size="xs"
                                variant="default"
                                leftSection={<IconSend size={14} />}
                                disabled={discordDirty}
                                loading={testingKey === 'discord:alert:connectivity'}
                                onClick={() => void handleTest('discord', 'alert')}
                                data-testid="discord-test-alert-btn"
                              >
                                {t('notifications.testAlert')}
                              </Button>
                            </span>
                          </Tooltip>
                        ) : null}
                        <Tooltip label={t('notifications.saveBeforeTest')} disabled={!discordDirty}>
                          <span>
                            <Button
                              type="button"
                              size="xs"
                              variant="light"
                              leftSection={<IconSend size={14} />}
                              disabled={discordDirty}
                              loading={
                                testingKey ===
                                `discord:${hasDiscordAlertTarget ? 'alert' : 'primary'}:wick_opportunity`
                              }
                              onClick={() =>
                                void handleTest(
                                  'discord',
                                  hasDiscordAlertTarget ? 'alert' : 'primary',
                                  'wick_opportunity',
                                )
                              }
                              data-testid="discord-test-wick-btn"
                            >
                              {t('notifications.testWickSample')}
                            </Button>
                          </span>
                        </Tooltip>
                        <Button
                          size="xs"
                          type="submit"
                          leftSection={<IconCheck size={14} />}
                          loading={savingChannel === 'discord'}
                          data-testid="discord-save-btn"
                        >
                          {saveLabel}
                        </Button>
                      </>
                    }
                  />
                </Stack>
              </form>
            </Card>
          </Tabs.Panel>

          {/* Telegram Tab */}
          <Tabs.Panel value="telegram">
            <Card withBorder radius="md" p="md">
              <form
                onSubmit={handleSaveTelegram}
                autoComplete="off"
                aria-label={t('notifications.tabs.telegram')}
                data-testid="telegram-config-form"
              >
                <Stack gap="md">
                  <ChannelHeader
                    switchNode={
                      <Switch
                        label={t('notifications.telegram.enabled')}
                        {...telegramForm.getInputProps('enabled', { type: 'checkbox' })}
                        data-testid="telegram-enabled-switch"
                      />
                    }
                    dirty={telegramDirty}
                    dirtyLabel={t('notifications.dirtyBadge')}
                    rightControl={
                      <Badge size="sm" variant="default">
                        {t('notifications.telegram.modeBadge')}
                      </Badge>
                    }
                  />

                  <Divider />

                  <SectionBlock title={t('notifications.sections.connection')}>
                    <Stack gap="sm">
                      <SecretField
                        name="telegram_bot_token"
                        label={t('notifications.telegram.botToken')}
                        hasSecret={Boolean(config?.telegram.has_token)}
                        maskedSecret={config?.telegram.token_masked ?? ''}
                        savedPlaceholder={t('notifications.secretSavedPlaceholder', {
                          masked: config?.telegram.token_masked ?? '',
                        })}
                        savedBadgeText={t('notifications.secretSavedBadge', {
                          masked: config?.telegram.token_masked ?? '',
                        })}
                        value={telegramForm.values.token}
                        cleared={telegramForm.values.clear_token}
                        onChange={(v) => telegramForm.setFieldValue('token', v)}
                        onToggleClear={(c) => telegramForm.setFieldValue('clear_token', c)}
                        testId="telegram-bot-token"
                        {...secretSharedCopy}
                      />
                      <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                        <TextInput
                          id="telegram_chat_id"
                          name="telegram_chat_id"
                          label={t('notifications.telegram.chatId')}
                          {...telegramForm.getInputProps('chat_id')}
                          {...NON_AUTH_INPUT_PROPS}
                        />
                        <TextInput
                          id="telegram_topic_id"
                          name="telegram_topic_id"
                          label={t('notifications.telegram.topicId')}
                          {...telegramForm.getInputProps('topic_id')}
                          {...NON_AUTH_INPUT_PROPS}
                        />
                      </SimpleGrid>

                      <AuthorizedUsersInput
                        name="telegram_authorized_users"
                        label={t('notifications.telegram.authorizedUsers')}
                        placeholder={t('notifications.telegram.authorizedUsersPlaceholder')}
                        description={t('notifications.telegram.authorizedUsersHint')}
                        value={telegramForm.values.authorized_users}
                        draft={telegramAuthDraft}
                        onChange={(next) => telegramForm.setFieldValue('authorized_users', next)}
                        onDraftChange={setTelegramAuthDraft}
                        testId="telegram-authorized-users"
                      />
                    </Stack>
                  </SectionBlock>

                  <Divider />

                  <SectionBlock title={t('notifications.sections.delivery')}>
                    <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm" style={{ alignItems: 'end' }}>
                      <NumberInput
                        id="telegram_balance_dust_level"
                        name="telegram_balance_dust_level"
                        label={t('notifications.telegram.balanceDustLevel')}
                        min={0}
                        step={0.0001}
                        decimalScale={6}
                        {...telegramForm.getInputProps('balance_dust_level')}
                      />
                      <Switch
                        mb={6}
                        label={t('notifications.telegram.reload')}
                        {...telegramForm.getInputProps('reload', { type: 'checkbox' })}
                      />
                    </SimpleGrid>
                  </SectionBlock>

                  <Divider />

                  <SectionBlock
                    title={t('notifications.sections.events')}
                    hint={t('notifications.eventsHintTriState')}
                  >
                    <Stack gap="sm">
                      {UNIFIED_EVENT_GROUPS.map((group) => (
                        <Stack key={group.groupKey} gap={6}>
                          <Text size="xs" fw={600} c="dimmed">
                            {t(`notifications.eventGroups.${group.groupKey}`)}
                          </Text>
                          <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="xs">
                            {group.keys.map((key) => (
                              <EventRuleRow
                                key={key}
                                label={t(`notifications.eventNames.${key}`)}
                                value={telegramForm.values.notification_settings[key]}
                                options={triStateEventOptions}
                                onChange={(val) =>
                                  telegramForm.setFieldValue(
                                    `notification_settings.${key}`,
                                    val as TelegramNotificationSetting,
                                  )
                                }
                                testId={`telegram-event-${key}`}
                              />
                            ))}
                          </SimpleGrid>
                        </Stack>
                      ))}
                    </Stack>
                  </SectionBlock>

                  <ChannelFooter
                    dirty={telegramDirty}
                    dirtyHint={t('notifications.saveBeforeTest')}
                    syncedHint={t('notifications.syncedHint')}
                    actions={
                      <>
                        <Tooltip
                          label={t('notifications.saveBeforeTest')}
                          disabled={!telegramDirty}
                        >
                          <span>
                            <Button
                              type="button"
                              size="xs"
                              variant="default"
                              leftSection={<IconSend size={14} />}
                              disabled={telegramDirty}
                              loading={testingKey === 'telegram:primary:connectivity'}
                              onClick={() => void handleTest('telegram', 'primary')}
                              data-testid="telegram-test-btn"
                            >
                              {t('notifications.testSend')}
                            </Button>
                          </span>
                        </Tooltip>
                        <Tooltip
                          label={t('notifications.saveBeforeTest')}
                          disabled={!telegramDirty}
                        >
                          <span>
                            <Button
                              type="button"
                              size="xs"
                              variant="light"
                              leftSection={<IconSend size={14} />}
                              disabled={telegramDirty}
                              loading={testingKey === 'telegram:primary:wick_opportunity'}
                              onClick={() =>
                                void handleTest('telegram', 'primary', 'wick_opportunity')
                              }
                              data-testid="telegram-test-wick-btn"
                            >
                              {t('notifications.testWickSample')}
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
                      </>
                    }
                  />
                </Stack>
              </form>
            </Card>
          </Tabs.Panel>

          {/* Webhook Tab */}
          <Tabs.Panel value="webhook">
            <Card withBorder radius="md" p="md">
              <form
                onSubmit={handleSaveWebhook}
                autoComplete="off"
                aria-label={t('notifications.tabs.webhook')}
                data-testid="webhook-config-form"
              >
                <Stack gap="md">
                  <ChannelHeader
                    switchNode={
                      <Switch
                        label={t('notifications.webhook.enabled')}
                        {...webhookForm.getInputProps('enabled', { type: 'checkbox' })}
                        data-testid="webhook-enabled-switch"
                      />
                    }
                    dirty={webhookDirty}
                    dirtyLabel={t('notifications.dirtyBadge')}
                    rightControl={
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
                    }
                  />

                  <Divider />

                  <SectionBlock title={t('notifications.sections.connection')}>
                    <SecretField
                      name="webhook_url"
                      label={t('notifications.webhook.url')}
                      hasSecret={Boolean(config?.webhook.has_url)}
                      maskedSecret={config?.webhook.url_masked ?? ''}
                      savedPlaceholder={t('notifications.secretSavedPlaceholder', {
                        masked: config?.webhook.url_masked ?? '',
                      })}
                      savedBadgeText={t('notifications.secretSavedBadge', {
                        masked: config?.webhook.url_masked ?? '',
                      })}
                      value={webhookForm.values.url}
                      cleared={webhookForm.values.clear_url}
                      onChange={(v) => webhookForm.setFieldValue('url', v)}
                      onToggleClear={(c) => webhookForm.setFieldValue('clear_url', c)}
                      testId="webhook-url"
                      {...secretSharedCopy}
                    />
                  </SectionBlock>

                  <Divider />

                  <SectionBlock title={t('notifications.sections.delivery')}>
                    <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm">
                      <NumberInput
                        id="webhook_retries"
                        name="webhook_retries"
                        label={t('notifications.webhook.retries')}
                        min={0}
                        max={10}
                        step={1}
                        allowDecimal={false}
                        {...webhookForm.getInputProps('retries')}
                      />
                      <NumberInput
                        id="webhook_retry_delay"
                        name="webhook_retry_delay"
                        label={t('notifications.webhook.retryDelay')}
                        min={0}
                        max={60}
                        step={0.1}
                        decimalScale={2}
                        {...webhookForm.getInputProps('retry_delay')}
                      />
                      <NumberInput
                        id="webhook_timeout"
                        name="webhook_timeout"
                        label={t('notifications.webhook.timeout')}
                        min={1}
                        max={60}
                        step={1}
                        allowDecimal={false}
                        {...webhookForm.getInputProps('timeout')}
                      />
                    </SimpleGrid>
                  </SectionBlock>

                  <Divider />

                  <SectionBlock
                    title={t('notifications.sections.events')}
                    hint={t('notifications.eventsHintBinary')}
                  >
                    <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="xs">
                      {WEBHOOK_EVENT_KEYS.map((key) => (
                        <EventRuleRow
                          key={key}
                          label={t(`notifications.eventNames.${key}`)}
                          value={webhookForm.values.events[key] ? 'on' : 'off'}
                          options={binaryEventOptions}
                          onChange={(val) =>
                            webhookForm.setFieldValue(`events.${key}`, val === 'on')
                          }
                          testId={`webhook-event-${key}`}
                        />
                      ))}
                    </SimpleGrid>
                  </SectionBlock>

                  <ChannelFooter
                    dirty={webhookDirty}
                    dirtyHint={t('notifications.saveBeforeTest')}
                    syncedHint={t('notifications.syncedHint')}
                    actions={
                      <>
                        <Tooltip label={t('notifications.saveBeforeTest')} disabled={!webhookDirty}>
                          <span>
                            <Button
                              type="button"
                              size="xs"
                              variant="default"
                              leftSection={<IconSend size={14} />}
                              disabled={webhookDirty}
                              loading={testingKey === 'webhook:primary:connectivity'}
                              onClick={() => void handleTest('webhook', 'primary')}
                              data-testid="webhook-test-btn"
                            >
                              {t('notifications.testSend')}
                            </Button>
                          </span>
                        </Tooltip>
                        <Tooltip label={t('notifications.saveBeforeTest')} disabled={!webhookDirty}>
                          <span>
                            <Button
                              type="button"
                              size="xs"
                              variant="light"
                              leftSection={<IconSend size={14} />}
                              disabled={webhookDirty}
                              loading={testingKey === 'webhook:primary:wick_opportunity'}
                              onClick={() =>
                                void handleTest('webhook', 'primary', 'wick_opportunity')
                              }
                              data-testid="webhook-test-wick-btn"
                            >
                              {t('notifications.testWickSample')}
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
                      </>
                    }
                  />
                </Stack>
              </form>
            </Card>
          </Tabs.Panel>
        </Tabs>
      )}
    </Stack>
  );
}
