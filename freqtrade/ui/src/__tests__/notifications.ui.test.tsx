import type { ReactNode } from 'react';
import { MantineProvider } from '@mantine/core';
import { Notifications } from '@mantine/notifications';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { notificationsApi } from '@/core/api/notificationsApi';
import type { NotificationsConfigResponse } from '@/core/api/types';
import { BotCapabilityGuard } from '@/core/capability/BotCapabilityGuard';
import { initI18n } from '@/i18n';
import { NotificationsPage } from '@/pages/notifications';
import { useBotStore } from '@/store/botStore';

function TestWrapper({ children }: { children: ReactNode }) {
  return (
    <MantineProvider defaultColorScheme="dark">
      <Notifications position="top-right" />
      <MemoryRouter>{children}</MemoryRouter>
    </MantineProvider>
  );
}

function makeConfig(overrides: Partial<NotificationsConfigResponse> = {}): NotificationsConfigResponse {
  return {
    can_hot_reload: true,
    active_channels: ['discord'],
    disable_emoji: true,
    brief_style: 'decision',
    wick_opportunity: {
      level: 'market_panic_only',
      cooldown_sec: 300,
      notify_in_observe_only: true,
    },
    discord: {
      enabled: true,
      mode: 'bot_app',
      application_id: '111222333444555666',
      has_bot_token: true,
      bot_token_masked: '****abcd',
      guild_id: '222333444555666777',
      channel_id: '333444555666777888',
      alert_channel_id: '444555666777888999',
      owner_id: '555666777888999000',
      authorized_user_ids: ['666777888999000111'],
      enable_interactions: true,
      has_webhook_url: false,
      webhook_url_masked: '',
      has_alert_webhook_url: false,
      alert_webhook_url_masked: '',
      timeout: 10,
      events: {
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
      },
    },
    telegram: {
      enabled: false,
      has_token: true,
      token_masked: '****tg99',
      chat_id: '12345',
      topic_id: '',
      authorized_users: ['111'],
      balance_dust_level: 0.01,
      reload: true,
      notification_settings: {
        entry: 'on',
        entry_fill: 'on',
        entry_cancel: 'off',
        exit: 'on',
        exit_fill: 'on',
        exit_cancel: 'off',
        protection_trigger: 'silent',
        protection_trigger_global: 'on',
        liquidation_warning: 'on',
        warning: 'on',
        exception: 'on',
        startup: 'on',
        status: 'on',
        strategy_msg: 'on',
        wick_opportunity: 'on',
      },
    },
    webhook: {
      enabled: false,
      has_url: false,
      url_masked: '',
      format: 'json',
      retries: 1,
      retry_delay: 0.5,
      timeout: 10,
      events: {
        entry_fill: true,
        exit_fill: true,
        warning: true,
        exception: true,
        startup: true,
        wick_opportunity: true,
      },
    },
    ...overrides,
  };
}

describe('NotificationsPage & BotCapabilityGuard Polish', () => {
  const initialBotState = useBotStore.getState();

  beforeAll(() => {
    initI18n('en');
  });

  beforeEach(() => {
    useBotStore.setState({
      ...initialBotState,
      bots: [
        {
          id: 'bot-1',
          name: 'DryBot',
          baseUrl: 'http://127.0.0.1:8080',
          authMode: 'jwt',
          username: 'freqtrader',
          accessToken: 'tok',
          autoConnectWs: false,
        },
      ],
      activeBotId: 'bot-1',
    });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    useBotStore.setState(initialBotState, true);
  });

  it('loads notification config, preserves secret when blank, clears when requested, and runs channel test', async () => {
    const cfg = makeConfig({ can_hot_reload: false });
    const getSpy = vi.spyOn(notificationsApi, 'getConfig').mockResolvedValue(cfg);
    const putDiscordSpy = vi.spyOn(notificationsApi, 'updateDiscord').mockResolvedValue({
      ...cfg,
      reloaded: false,
    });
    const testSpy = vi.spyOn(notificationsApi, 'testChannel').mockResolvedValue({
      ok: true,
      channel: 'discord',
      mode: 'bot_app',
      target: 'alert',
      http_status: 200,
      latency_ms: 42,
      detail: 'Sent',
    });

    render(
      <TestWrapper>
        <NotificationsPage />
      </TestWrapper>,
    );

    await waitFor(() => {
      expect(getSpy).toHaveBeenCalledWith('bot-1', expect.objectContaining({ signal: expect.any(AbortSignal) }));
    });

    expect(screen.getByTestId('notifications-webserver-alert')).toBeInTheDocument();
    expect(screen.getByTestId('notifications-active-badge')).toHaveTextContent('1 Active');
    expect(screen.getByTestId('tab-discord')).toHaveTextContent('Enabled');
    expect(screen.getByTestId('discord-test-primary-btn')).toBeEnabled();
    expect(screen.getByTestId('discord-test-alert-btn')).toBeEnabled();

    // Toggling enabled switch unsaved does not drift tab badge and disables test buttons while dirty
    fireEvent.click(screen.getByTestId('discord-enabled-switch'));
    expect(screen.getByTestId('tab-discord')).toHaveTextContent('Enabled');
    expect(screen.getByTestId('discord-test-primary-btn')).toBeDisabled();
    expect(screen.getByTestId('discord-test-alert-btn')).toBeDisabled();

    // Toggle back -> clean again, test buttons re-enabled
    fireEvent.click(screen.getByTestId('discord-enabled-switch'));
    expect(screen.getByTestId('discord-test-primary-btn')).toBeEnabled();
    expect(screen.getByTestId('discord-test-alert-btn')).toBeEnabled();

    // Save without touching secret preserves existing secret (neither bot_token nor clear_bot_token sent)
    fireEvent.click(screen.getByTestId('discord-save-btn'));
    await waitFor(() => {
      expect(putDiscordSpy).toHaveBeenCalledTimes(1);
    });
    const firstPayload = putDiscordSpy.mock.calls[0][1];
    expect(firstPayload.bot_token).toBeUndefined();
    expect(firstPayload.clear_bot_token).toBeUndefined();
    expect(firstPayload.timeout).toBe(10);

    // Toggle clear button -> form becomes dirty (test buttons disabled), save -> clear_bot_token: true & clean again
    fireEvent.click(screen.getByTestId('discord-bot-token-clear'));
    expect(screen.getByTestId('discord-test-primary-btn')).toBeDisabled();
    expect(screen.getByTestId('discord-test-alert-btn')).toBeDisabled();

    fireEvent.click(screen.getByTestId('discord-save-btn'));
    await waitFor(() => {
      expect(putDiscordSpy).toHaveBeenCalledTimes(2);
    });
    expect(putDiscordSpy.mock.calls[1][1].clear_bot_token).toBe(true);
    expect(putDiscordSpy.mock.calls[1][1].bot_token).toBeUndefined();
    await waitFor(() => {
      expect(screen.getByTestId('discord-test-alert-btn')).toBeEnabled();
    });

    // Test alert channel
    fireEvent.click(screen.getByTestId('discord-test-alert-btn'));
    await waitFor(() => {
      expect(testSpy).toHaveBeenCalledWith('bot-1', 'discord', { target: 'alert' });
    });
  });

  it('clamps out-of-range numeric inputs to backend Pydantic bounds on save', async () => {
    const cfg = makeConfig();
    vi.spyOn(notificationsApi, 'getConfig').mockResolvedValue(cfg);
    const putWebhookSpy = vi.spyOn(notificationsApi, 'updateWebhook').mockResolvedValue({
      ...cfg,
      reloaded: true,
    });

    render(
      <TestWrapper>
        <NotificationsPage />
      </TestWrapper>,
    );

    await waitFor(() => {
      expect(screen.getByTestId('tab-webhook')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('tab-webhook'));
    const retriesInput = await screen.findByLabelText('Retries');
    const retryDelayInput = screen.getByLabelText('Retry Delay (s)');
    const timeoutInputs = screen.getAllByLabelText('Timeout (s)');
    const webhookTimeoutInput = timeoutInputs[timeoutInputs.length - 1];

    fireEvent.change(retriesInput, { target: { value: '99' } });
    fireEvent.change(retryDelayInput, { target: { value: '120' } });
    fireEvent.change(webhookTimeoutInput, { target: { value: '0' } });

    fireEvent.click(screen.getByTestId('webhook-save-btn'));
    await waitFor(() => {
      expect(putWebhookSpy).toHaveBeenCalledTimes(1);
    });
    expect(putWebhookSpy.mock.calls[0][1]).toMatchObject({
      retries: 10,
      retry_delay: 60,
      timeout: 1,
    });
  });

  it('renders interpolated runMode in BotCapabilityGuard title instead of literal {{mode}}', () => {
    render(
      <TestWrapper>
        <BotCapabilityGuard required="webserver" runMode="dry_run">
          <div>Hidden</div>
        </BotCapabilityGuard>
      </TestWrapper>,
    );

    const alert = screen.getByTestId('capability-degraded-alert');
    expect(alert.textContent).not.toContain('{{mode}}');
    expect(alert.textContent).toContain('(dry_run)');
  });

  it('prevents browser password autofill on load, echoes masked secrets, and commits pending authorized users on save', async () => {
    const cfg = makeConfig();
    vi.spyOn(notificationsApi, 'getConfig').mockResolvedValue(cfg);
    const putGlobalSpy = vi
      .spyOn(notificationsApi, 'updateGlobal')
      .mockImplementation(async (_botId, patch) => ({
        ...cfg,
        disable_emoji: patch.disable_emoji ?? cfg.disable_emoji,
        brief_style: patch.brief_style ?? cfg.brief_style,
        wick_opportunity: {
          ...(cfg.wick_opportunity ?? {
            level: 'market_panic_only',
            cooldown_sec: 300,
            notify_in_observe_only: true,
          }),
          ...(patch.wick_opportunity ?? {}),
        },
        reloaded: true,
      }));
    const putTelegramSpy = vi.spyOn(notificationsApi, 'updateTelegram').mockResolvedValue({
      ...cfg,
      reloaded: true,
    });

    const { container } = render(
      <TestWrapper>
        <NotificationsPage />
      </TestWrapper>,
    );

    await waitFor(() => {
      expect(screen.getByTestId('discord-bot-token-status')).toHaveTextContent('Configured · ****abcd');
    });

    // Zero type="password" and zero autocomplete="new-password" exist (prevents Chrome/Safari autofill & save-password prompts)
    expect(container.querySelectorAll('input[type="password"]').length).toBe(0);
    expect(container.querySelectorAll('input[autocomplete="new-password"]').length).toBe(0);
    expect(screen.getByTestId('discord-config-form')).toHaveAttribute('autocomplete', 'off');
    expect(screen.getByTestId('telegram-config-form')).toHaveAttribute('autocomplete', 'off');

    // Typing a new token stays type="text" with autocomplete="off" and masks via CSS until toggled
    const discordTokenInput = screen.getByTestId('discord-bot-token') as HTMLInputElement;
    expect(discordTokenInput.type).toBe('text');
    expect(discordTokenInput.autocomplete).toBe('off');
    expect(discordTokenInput).toHaveAttribute('data-masked', 'false');
    fireEvent.change(discordTokenInput, { target: { value: 'NEW_SECRET_TOKEN' } });
    expect(discordTokenInput.type).toBe('text');
    expect(container.querySelectorAll('input[type="password"]').length).toBe(0);
    expect(discordTokenInput).toHaveAttribute('data-masked', 'true');
    expect(screen.getByTestId('discord-bot-token-status')).toHaveTextContent('New value pending');

    const revealBtn = screen.getByRole('button', { name: 'Show entered secret' });
    expect(revealBtn).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(revealBtn);
    expect(discordTokenInput).toHaveAttribute('data-masked', 'false');
    expect(screen.getByRole('button', { name: 'Hide entered secret' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );

    // Unified 15 events (including wick_opportunity) present on Discord
    expect(screen.getByTestId('discord-event-entry')).toBeInTheDocument();
    expect(screen.getByTestId('discord-event-strategy_msg')).toBeInTheDocument();
    expect(screen.getByTestId('discord-event-wick_opportunity')).toBeInTheDocument();

    // Single global wick_opportunity bypass control card exists once at page level
    expect(screen.getByTestId('notifications-wick-opportunity-card')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('All Spikes'));
    await waitFor(() => {
      expect(putGlobalSpy).toHaveBeenCalledWith('bot-1', {
        wick_opportunity: { level: 'all_spikes' },
      });
    });
    const observeSwitch = screen.getByTestId('wick-opp-observe-switch');
    expect(observeSwitch).toBeChecked();
    fireEvent.click(observeSwitch);
    await waitFor(() => {
      expect(putGlobalSpy).toHaveBeenCalledWith('bot-1', {
        wick_opportunity: { notify_in_observe_only: false },
      });
    });

    // Single global brief_style (2-state) & disable_emoji controls exist in page header (zero per-channel duplicates)
    const globalBriefStyle = screen.getByTestId('notifications-brief-style');
    expect(globalBriefStyle).toBeInTheDocument();
    expect(screen.queryByTestId('discord-brief-style')).not.toBeInTheDocument();
    expect(screen.queryByTestId('telegram-brief-style')).not.toBeInTheDocument();
    expect(screen.queryByText('Pentagon Brief')).not.toBeInTheDocument();
    expect(screen.queryByText('Allow custom strategy messages')).not.toBeInTheDocument();

    fireEvent.click(screen.getByLabelText('Default'));
    await waitFor(() => {
      expect(putGlobalSpy).toHaveBeenCalledWith('bot-1', { brief_style: 'default' });
    });

    const globalEmojiSwitch = screen.getByTestId('notifications-disable-emoji-switch');
    expect(globalEmojiSwitch).toBeChecked();
    expect(screen.queryByTestId('discord-disable-emoji-switch')).not.toBeInTheDocument();
    expect(screen.queryByTestId('telegram-disable-emoji-switch')).not.toBeInTheDocument();
    fireEvent.click(globalEmojiSwitch);
    await waitFor(() => {
      expect(putGlobalSpy).toHaveBeenCalledWith('bot-1', { disable_emoji: false });
    });

    // Switch to Telegram tab -> verify masked badge and pending tag commit on save
    fireEvent.click(screen.getByTestId('tab-telegram'));
    expect(screen.getByTestId('telegram-bot-token-status')).toHaveTextContent('Configured · ****tg99');
    expect(screen.getByTestId('telegram-event-strategy_msg')).toBeInTheDocument();
    expect(screen.getByTestId('telegram-event-wick_opportunity')).toBeInTheDocument();
    expect(screen.getByTestId('telegram-event-exception')).toBeInTheDocument();

    const tgAuthInput = screen.getByTestId('telegram-authorized-users') as HTMLInputElement;
    fireEvent.change(tgAuthInput, { target: { value: '222333' } });

    // Clicking Save directly without pressing Enter still submits the typed user ID
    fireEvent.click(screen.getByTestId('telegram-save-btn'));
    await waitFor(() => {
      expect(putTelegramSpy).toHaveBeenCalledTimes(1);
    });
    expect(putTelegramSpy.mock.calls[0][1].authorized_users).toEqual(['111', '222333']);
    expect(putTelegramSpy.mock.calls[0][1].notification_settings.strategy_msg).toBe('on');
  });
});
