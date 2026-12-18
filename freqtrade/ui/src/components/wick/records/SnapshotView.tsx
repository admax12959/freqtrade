import { CodeHighlight } from '@mantine/code-highlight';
import { Stack, Table, Tabs, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import { DASH, formatSnapshotNumber, groupSnapshot } from './recordsFormat';

export interface SnapshotViewProps {
  snapshot: Record<string, unknown>;
}

function ValueText({ value }: { value: unknown }) {
  const { t } = useTranslation('wick');
  if (value === null || value === undefined) return <>{DASH}</>;
  if (typeof value === 'number') return <>{formatSnapshotNumber(value)}</>;
  if (typeof value === 'boolean') return <>{value ? t('records.snapshot.yes') : t('records.snapshot.no')}</>;
  if (Array.isArray(value)) {
    return (
      <>
        {value
          .map((v) =>
            v === null ? DASH : typeof v === 'number' ? formatSnapshotNumber(v) : String(v),
          )
          .join(', ')}
      </>
    );
  }
  return <>{String(value)}</>;
}

export function SnapshotView({ snapshot }: SnapshotViewProps) {
  const { t } = useTranslation('wick');
  const groups = groupSnapshot(snapshot);

  return (
    <Tabs defaultValue="grouped" keepMounted={false}>
      <Tabs.List>
        <Tabs.Tab value="grouped">{t('records.snapshot.tabGrouped')}</Tabs.Tab>
        <Tabs.Tab value="raw">{t('records.snapshot.tabRaw')}</Tabs.Tab>
      </Tabs.List>

      <Tabs.Panel value="grouped" pt="sm">
        {groups.length === 0 ? (
          <Text size="sm" c="dimmed">
            {t('records.snapshot.empty')}
          </Text>
        ) : (
          <Stack gap="md">
            {groups.map((group) => (
              <div key={group.key ?? '__general'} data-testid="snapshot-group">
                <Text size="sm" fw={600} mb={4}>
                  {group.key ?? t('records.snapshot.general')}
                </Text>
                <Table withRowBorders verticalSpacing={4} fz="xs">
                  <Table.Tbody>
                    {group.rows.map((row) => (
                      <Table.Tr key={row.path}>
                        <Table.Td c="dimmed" style={{ wordBreak: 'break-all', width: '45%' }}>
                          {row.path}
                        </Table.Td>
                        <Table.Td ff="monospace" style={{ wordBreak: 'break-all' }}>
                          <ValueText value={row.value} />
                        </Table.Td>
                      </Table.Tr>
                    ))}
                  </Table.Tbody>
                </Table>
              </div>
            ))}
          </Stack>
        )}
      </Tabs.Panel>

      <Tabs.Panel value="raw" pt="sm">
        <CodeHighlight
          code={JSON.stringify(snapshot, null, 2)}
          language="json"
          withBorder
          radius="md"
          copyLabel={t('records.snapshot.copy')}
          copiedLabel={t('records.snapshot.copied')}
        />
      </Tabs.Panel>
    </Tabs>
  );
}
