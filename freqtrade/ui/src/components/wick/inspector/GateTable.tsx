import { memo } from 'react';
import { Stack, Table, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickStateFrame } from '@/core/api/wickTypes';
import { fmtNumber } from '../format';

export const GateTable = memo(function GateTable({ frame }: { frame: WickStateFrame }) {
  const { t } = useTranslation('wick');
  if (frame.gate_checks.length === 0) {
    return (
      <Text size="sm" c="dimmed">
        {t('inspector.gate.empty')}
      </Text>
    );
  }
  const passed = frame.gate_reason === 'ELIGIBLE';
  const warmup = frame.wick_radar?.warmup ?? null;
  return (
    <Table withRowBorders={false} verticalSpacing={4} data-testid="wick-gate-table">
      <Table.Thead>
        <Table.Tr>
          <Table.Th scope="col">{t('inspector.gate.columns.check')}</Table.Th>
          <Table.Th scope="col" ta="right">
            {t('inspector.gate.columns.value')}
          </Table.Th>
          <Table.Th scope="col" ta="right">
            {t('inspector.gate.columns.threshold')}
          </Table.Th>
          <Table.Th scope="col" style={{ whiteSpace: 'nowrap' }}>
            {t('inspector.gate.columns.result')}
          </Table.Th>
        </Table.Tr>
      </Table.Thead>
      <Table.Tbody>
        {frame.gate_checks.map((c) => {
          const hint = t(`enums.gateCheckHint.${c.code}`, { defaultValue: '' });
          return (
            <Table.Tr key={c.code} data-testid={`wick-gate-${c.code}`} data-pass={c.pass}>
              <Table.Td>
                <Stack gap={0}>
                  <Text size="sm">{t(`enums.gateCheck.${c.code}`, { defaultValue: c.code })}</Text>
                  {hint ? (
                    <Text size="xs" c="dimmed">
                      {hint}
                    </Text>
                  ) : null}
                </Stack>
              </Table.Td>
              <Table.Td ta="right" style={{ fontVariantNumeric: 'tabular-nums' }}>
                {fmtNumber(c.value)}
              </Table.Td>
              <Table.Td ta="right" style={{ fontVariantNumeric: 'tabular-nums' }}>
                {fmtNumber(c.threshold)}
              </Table.Td>
              <Table.Td style={{ whiteSpace: 'nowrap' }}>
                <Text size="sm" c={c.pass ? undefined : 'red'} style={{ whiteSpace: 'nowrap' }}>
                  {c.pass ? t('inspector.gate.pass') : t('inspector.gate.fail')}
                </Text>
              </Table.Td>
            </Table.Tr>
          );
        })}
        <Table.Tr data-testid="wick-gate-result" data-pass={passed}>
          <Table.Td fw={600}>{t('inspector.gate.result')}</Table.Td>
          <Table.Td colSpan={3}>
            <Stack gap={2}>
              <Text size="sm" fw={600} c={passed ? undefined : 'red'}>
                {t(`enums.gate.${frame.gate_reason}`)}
              </Text>
              {warmup ? (
                <Text size="xs" c="dimmed">
                  {t('inspector.gate.warmupTag', {
                    zCount: warmup.z_count,
                    zReq: warmup.z_required,
                    obs: warmup.posterior_obs,
                  })}
                </Text>
              ) : null}
            </Stack>
          </Table.Td>
        </Table.Tr>
      </Table.Tbody>
    </Table>
  );
});
