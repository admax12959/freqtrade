import { MantineProvider } from '@mantine/core';
import { act, cleanup, render, waitFor } from '@testing-library/react';
import type * as echarts from 'echarts';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { EChartBox } from '@/components/charts/EChartBox';
import { PriceChart } from '@/components/wick/inspector/PriceChart';
import { initI18n } from '@/i18n';
import { useWickStore } from '@/store/wickStore';
import { makeSnapshot, makeState } from './fixtures';

/** Minimal ECharts double: records every setOption call per instance. */
const fake = vi.hoisted(() => {
  type Call = [Record<string, unknown>, Record<string, unknown> | undefined];
  interface FakeChart {
    calls: Call[];
    setOption: (opt: Record<string, unknown>, opts?: Record<string, unknown>) => void;
    on: () => void;
    off: () => void;
    resize: () => void;
    dispose: () => void;
    getOption: () => Record<string, unknown>;
  }
  const instances: FakeChart[] = [];
  const init = () => {
    const inst: FakeChart = {
      calls: [],
      setOption(opt, opts) {
        inst.calls.push([opt, opts]);
      },
      on() {},
      off() {},
      resize() {},
      dispose() {},
      getOption: () => ({}),
    };
    instances.push(inst);
    return inst;
  };
  return { instances, init };
});

vi.mock('echarts', () => ({ init: fake.init }));

function wrap(node: React.ReactNode) {
  return <MantineProvider defaultColorScheme="dark">{node}</MantineProvider>;
}

const isFull = (opts: Record<string, unknown> | undefined) => opts?.notMerge === true;

beforeAll(() => {
  initI18n('zh-CN');
});

beforeEach(() => {
  fake.instances.length = 0;
  useWickStore.getState().bind(null);
});

afterEach(() => {
  cleanup();
});

describe('EChartBox stays backward compatible for option-driven callers', () => {
  it('applies a new option in full (notMerge) and skips re-application when the option is unchanged', () => {
    const a: echarts.EChartsOption = { series: [{ type: 'line', data: [1, 2] }] };
    const b: echarts.EChartsOption = { series: [{ type: 'line', data: [3, 4] }] };
    const { rerender } = render(wrap(<EChartBox option={a} />));
    const chart = fake.instances[0];
    expect(chart.calls).toHaveLength(1);
    expect(isFull(chart.calls[0][1])).toBe(true);

    rerender(wrap(<EChartBox option={a} />));
    expect(chart.calls).toHaveLength(1);

    rerender(wrap(<EChartBox option={b} />));
    expect(chart.calls).toHaveLength(2);
    expect(isFull(chart.calls[1][1])).toBe(true);
  });

  it('hands the instance to onReady after the full application, and null on dispose', () => {
    const seen: Array<unknown> = [];
    const option: echarts.EChartsOption = { series: [] };
    const { unmount } = render(
      wrap(
        <EChartBox
          option={option}
          onReady={(c) => {
            seen.push(c ? (c as unknown as { calls: unknown[] }).calls.length : null);
          }}
        />,
      ),
    );
    // The full option was already applied when onReady fired, so a patch pushed there survives.
    expect(seen).toEqual([1]);
    unmount();
    expect(seen).toEqual([1, null]);
  });
});

describe('PriceChart streams ticks as merge patches', () => {
  it('applies its structure once and sends every tick as a merge-mode data patch', async () => {
    const t0 = Date.now();
    const store = useWickStore.getState();
    store.bind('bot-1');
    store.ingest(makeSnapshot(1, { symbols: [makeState('BTC/USDT', { ts_ms: t0, price: 100 })] }), t0);

    render(wrap(<PriceChart symbol="BTC/USDT" fsmState="IDLE" />));
    const chart = fake.instances[0];
    await waitFor(() => expect(chart.calls.length).toBeGreaterThanOrEqual(2));
    const before = chart.calls.length;

    act(() => {
      for (let i = 1; i <= 5; i += 1) {
        useWickStore
          .getState()
          .ingest(makeState('BTC/USDT', { ts_ms: t0 + i * 500, price: 100 + i }), t0 + i * 500);
      }
    });
    await waitFor(() => expect(chart.calls.length).toBeGreaterThan(before));

    const full = chart.calls.filter(([, opts]) => isFull(opts));
    expect(full).toHaveLength(1);

    const patches = chart.calls.filter(([, opts]) => !isFull(opts));
    expect(patches.length).toBeGreaterThan(0);
    for (const [patch] of patches) {
      // Patches never touch legend, tooltip or zoom, so user state on those survives.
      expect(Object.keys(patch).sort()).toEqual(['series', 'xAxis']);
      const ids = (patch.series as Array<{ id: string }>).map((s) => s.id);
      expect(ids).toContain('price');
    }
    const last = patches[patches.length - 1][0].series as Array<{ id: string; data: unknown[] }>;
    expect(last.find((s) => s.id === 'price')?.data).toHaveLength(6);
    // Five ticks inside one throttle window coalesce instead of one push per tick.
    expect(chart.calls.length - before).toBeLessThan(5);
  });
});
