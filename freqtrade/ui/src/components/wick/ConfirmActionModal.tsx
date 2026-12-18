import { useEffect, useState, type ReactNode } from 'react';
import { Alert, Button, Group, Modal, Stack, Text, TextInput } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import { extractApiError } from '@/components/llm/formatters';
import { ModeBadge } from './ModeBadge';

export interface ConfirmActionModalProps {
  opened: boolean;
  title: string;
  /** Concrete consequence of the action: what changes, what stays, which orders. */
  body: ReactNode;
  confirmLabel: string;
  /** When set, the confirm button stays disabled until this exact text is typed. */
  typedText?: string;
  danger?: boolean;
  onConfirm: () => Promise<void>;
  onClose: () => void;
}

/**
 * One confirmation surface for every capital-affecting action.
 * Pending state is explicit; failures stay inside the modal and never close it.
 */
export function ConfirmActionModal({
  opened,
  title,
  body,
  confirmLabel,
  typedText,
  danger = false,
  onConfirm,
  onClose,
}: ConfirmActionModalProps) {
  const { t } = useTranslation('wick');
  const [typed, setTyped] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (opened) {
      setTyped('');
      setError(null);
      setPending(false);
    }
  }, [opened]);

  const typedOk = typedText === undefined || typed === typedText;

  const submit = async () => {
    if (!typedOk || pending) {
      return;
    }
    setPending(true);
    setError(null);
    try {
      await onConfirm();
      onClose();
    } catch (err) {
      setError(extractApiError(err, t('shell.confirm.failed')));
    } finally {
      setPending(false);
    }
  };

  return (
    <Modal opened={opened} onClose={pending ? () => undefined : onClose} title={title} centered>
      <Stack gap="sm">
        <Group gap="xs">
          <ModeBadge />
        </Group>
        <Stack gap={4}>{body}</Stack>
        {typedText !== undefined ? (
          <TextInput
            label={t('shell.confirm.typeToConfirm', { text: typedText })}
            value={typed}
            onChange={(e) => setTyped(e.currentTarget.value)}
            data-autofocus
            error={typed.length > 0 && !typedOk ? t('shell.confirm.typedMismatch', { text: typedText }) : undefined}
            autoComplete="off"
          />
        ) : null}
        {error ? (
          <Alert color="red" variant="light">
            <Text size="sm">{error}</Text>
          </Alert>
        ) : null}
        <Group justify="flex-end" gap="xs">
          <Button variant="default" onClick={onClose} disabled={pending}>
            {t('shell.confirm.cancel')}
          </Button>
          <Button
            color={danger ? 'red' : undefined}
            onClick={() => void submit()}
            loading={pending}
            disabled={!typedOk}
            data-testid="wick-confirm-submit"
          >
            {confirmLabel}
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}
