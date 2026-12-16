import { botFetch } from './client';
import type { RequestOpts } from './freqtradeApi';
import type {
  DiscordNotificationUpdatePayload,
  NotificationChannelName,
  NotificationsConfigResponse,
  NotificationsGlobalUpdatePayload,
  NotificationsUpdateResponse,
  NotificationTestPayload,
  NotificationTestResponse,
  TelegramNotificationUpdatePayload,
  WebhookNotificationUpdatePayload,
} from './types';

export const notificationsApi = {
  getConfig: (botId: string, opts?: RequestOpts) =>
    botFetch<NotificationsConfigResponse>(botId, '/notifications', opts),

  updateGlobal: (
    botId: string,
    payload: NotificationsGlobalUpdatePayload,
    opts?: RequestOpts,
  ) =>
    botFetch<NotificationsUpdateResponse>(botId, '/notifications', {
      method: 'PUT',
      body: payload,
      ...opts,
    }),

  updateDiscord: (
    botId: string,
    payload: DiscordNotificationUpdatePayload,
    opts?: RequestOpts,
  ) =>
    botFetch<NotificationsUpdateResponse>(botId, '/notifications/discord', {
      method: 'PUT',
      body: payload,
      ...opts,
    }),

  updateTelegram: (
    botId: string,
    payload: TelegramNotificationUpdatePayload,
    opts?: RequestOpts,
  ) =>
    botFetch<NotificationsUpdateResponse>(botId, '/notifications/telegram', {
      method: 'PUT',
      body: payload,
      ...opts,
    }),

  updateWebhook: (
    botId: string,
    payload: WebhookNotificationUpdatePayload,
    opts?: RequestOpts,
  ) =>
    botFetch<NotificationsUpdateResponse>(botId, '/notifications/webhook', {
      method: 'PUT',
      body: payload,
      ...opts,
    }),

  testChannel: (
    botId: string,
    channel: NotificationChannelName,
    payload: NotificationTestPayload = {},
    opts?: RequestOpts,
  ) =>
    botFetch<NotificationTestResponse>(
      botId,
      `/notifications/${encodeURIComponent(channel)}/test`,
      {
        method: 'POST',
        body: payload,
        timeoutMs: opts?.timeoutMs ?? 20_000,
        signal: opts?.signal,
      },
    ),
};
