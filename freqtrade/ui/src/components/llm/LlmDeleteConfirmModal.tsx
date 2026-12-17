import type { ReactNode } from 'react';
import { Alert, Button, Group, Modal, Stack, Text } from '@mantine/core';
import { IconAlertTriangle, IconArchive, IconTrash } from '@tabler/icons-react';

export interface LlmDeleteConfirmModalProps {
  opened: boolean;
  onClose: () => void;
  title: string;
  targetName: string;
  description: ReactNode;
  warningText?: ReactNode;
  confirmLabel: string;
  cancelLabel: string;
  confirmColor?: 'red' | 'orange';
  mode?: 'delete' | 'archive' | 'blocked';
  loading?: boolean;
  onConfirm: () => void | Promise<void>;
  testId?: string;
}

export function LlmDeleteConfirmModal({
  opened,
  onClose,
  title,
  targetName,
  description,
  warningText,
  confirmLabel,
  cancelLabel,
  confirmColor = 'red',
  mode = 'delete',
  loading = false,
  onConfirm,
  testId = 'llm-delete-confirm-modal',
}: LlmDeleteConfirmModalProps) {
  const isBlocked = mode === 'blocked';
  const isArchive = mode === 'archive';
  const effectiveColor = isArchive ? 'orange' : confirmColor;

  return (
    <Modal
      opened={opened}
      onClose={loading ? () => {} : onClose}
      centered
      size="md"
      title={
        <Text fw={600} size="md">
          {title}
        </Text>
      }
      data-testid={testId}
    >
      <Stack gap="md">
        <Stack gap={6}>
          <Text size="sm" fw={600} ff="monospace">
            {targetName}
          </Text>
          {typeof description === 'string' ? (
            <Text size="sm" c="dimmed">
              {description}
            </Text>
          ) : (
            description
          )}
        </Stack>

        {warningText ? (
          <Alert
            color={isBlocked ? 'red' : isArchive ? 'orange' : 'yellow'}
            variant="light"
            icon={
              isArchive ? <IconArchive size={16} /> : <IconAlertTriangle size={16} />
            }
          >
            {typeof warningText === 'string' ? (
              <Text size="xs">{warningText}</Text>
            ) : (
              warningText
            )}
          </Alert>
        ) : null}

        <Group justify="flex-end" gap="xs" mt="xs">
          <Button
            variant="default"
            onClick={onClose}
            disabled={loading}
            data-autofocus
            data-testid={`${testId}-cancel`}
          >
            {cancelLabel}
          </Button>
          {!isBlocked ? (
            <Button
              color={effectiveColor}
              leftSection={
                isArchive ? <IconArchive size={14} /> : <IconTrash size={14} />
              }
              loading={loading}
              onClick={() => void onConfirm()}
              data-testid={`${testId}-confirm`}
            >
              {confirmLabel}
            </Button>
          ) : null}
        </Group>
      </Stack>
    </Modal>
  );
}
