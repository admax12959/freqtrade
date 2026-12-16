import { Component, type ErrorInfo, type ReactNode } from 'react';
import { Alert, Button, Group, Stack, Text } from '@mantine/core';
import { IconAlertTriangle, IconInfoCircle, IconRefresh } from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import type { BotRunMode } from '@/core/api/types';

export type RequiredBotCapability = 'trading' | 'webserver' | 'any';

export interface BotCapabilityGuardProps {
  required: RequiredBotCapability;
  runMode: BotRunMode;
  children: ReactNode;
  /** When true, renders children below the warning banner in read-only / degraded mode. */
  allowReadOnlyDegraded?: boolean;
}

export function isCapabilitySatisfied(
  required: RequiredBotCapability,
  runMode: BotRunMode,
): boolean {
  if (required === 'any') {
    return true;
  }
  if (required === 'trading') {
    return runMode === 'live' || runMode === 'dry_run';
  }
  return runMode === 'webserver';
}

/**
 * Principle #6 (Graceful Degradation):
 * Mode-aware capability guard reading `show_config.runmode`.
 * Prevents 404/500 crashes when opening `/backtest` against a live trading bot
 * or `/trade` against a webserver-only instance.
 */
export function BotCapabilityGuard({
  required,
  runMode,
  children,
  allowReadOnlyDegraded = false,
}: BotCapabilityGuardProps) {
  const { t } = useTranslation('common');
  const satisfied = isCapabilitySatisfied(required, runMode);

  if (satisfied || runMode === 'unknown') {
    return <>{children}</>;
  }

  const title =
    required === 'webserver'
      ? t('capability.webserverRequiredTitle', { mode: runMode })
      : t('capability.tradingRequiredTitle', { mode: runMode });
  const message =
    required === 'webserver'
      ? t('capability.webserverRequiredDesc', { mode: runMode })
      : t('capability.tradingRequiredDesc', { mode: runMode });

  return (
    <Stack gap="md">
      <Alert
        color="yellow"
        variant="light"
        title={title}
        icon={<IconInfoCircle size={18} />}
        data-testid="capability-degraded-alert"
      >
        <Text size="sm">{message}</Text>
      </Alert>
      {allowReadOnlyDegraded ? children : null}
    </Stack>
  );
}

interface PageErrorBoundaryProps {
  children: ReactNode;
  fallbackTitle?: string;
}

interface PageErrorBoundaryState {
  hasError: boolean;
  message: string;
}

export class PageErrorBoundary extends Component<PageErrorBoundaryProps, PageErrorBoundaryState> {
  override state: PageErrorBoundaryState = { hasError: false, message: '' };

  static getDerivedStateFromError(error: Error): PageErrorBoundaryState {
    return { hasError: true, message: error.message || 'Unexpected render error' };
  }

  override componentDidCatch(_error: Error, _info: ErrorInfo): void {
    // Contained at page boundary so shell navigation stays responsive
  }

  private handleReset = () => {
    this.setState({ hasError: false, message: '' });
  };

  override render(): ReactNode {
    if (this.state.hasError) {
      return (
        <Alert
          color="red"
          variant="light"
          title={this.props.fallbackTitle ?? 'View encountered an error'}
          icon={<IconAlertTriangle size={18} />}
        >
          <Stack gap="sm">
            <Text size="sm" style={{ overflowWrap: 'anywhere' }}>
              {this.state.message}
            </Text>
            <Group>
              <Button
                size="xs"
                variant="light"
                color="red"
                leftSection={<IconRefresh size={14} />}
                onClick={this.handleReset}
              >
                Retry
              </Button>
            </Group>
          </Stack>
        </Alert>
      );
    }
    return this.props.children;
  }
}
