import { useEffect, useRef } from 'react';
import { Box, useComputedColorScheme } from '@mantine/core';
import * as echarts from 'echarts';

export interface EChartBoxProps {
  option: echarts.EChartsOption;
  height?: number | string;
  onAxisHoverIndex?: (dataIndex: number | null) => void;
  onMouseLeave?: () => void;
}

/**
 * Apache ECharts v6 Canvas wrapper using Mantine's computed color scheme
 * and ECharts' built-in 'dark' / default theme (zero custom CSS tokens).
 */
export function EChartBox({
  option,
  height = 360,
  onAxisHoverIndex,
  onMouseLeave,
}: EChartBoxProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);
  const colorScheme = useComputedColorScheme('dark', { getInitialValueInEffect: true });
  const hoverCbRef = useRef(onAxisHoverIndex);
  hoverCbRef.current = onAxisHoverIndex;

  useEffect(() => {
    const el = containerRef.current;
    if (!el) {
      return;
    }

    const instance = echarts.init(el, colorScheme === 'dark' ? 'dark' : undefined, {
      renderer: 'canvas',
    });
    chartRef.current = instance;

    const handleAxisPointer = (event: unknown) => {
      const ev = event as { axesInfo?: Array<{ value?: number }> };
      const idx = ev.axesInfo?.[0]?.value;
      if (typeof idx === 'number' && Number.isFinite(idx)) {
        hoverCbRef.current?.(Math.round(idx));
      }
    };

    const handleGlobalOut = () => {
      hoverCbRef.current?.(null);
    };

    instance.on('updateAxisPointer', handleAxisPointer);
    instance.on('globalout', handleGlobalOut);

    const observer =
      typeof ResizeObserver !== 'undefined'
        ? new ResizeObserver(() => {
            instance.resize();
          })
        : null;
    observer?.observe(el);

    return () => {
      observer?.disconnect();
      instance.off('updateAxisPointer', handleAxisPointer);
      instance.off('globalout', handleGlobalOut);
      instance.dispose();
      chartRef.current = null;
    };
  }, [colorScheme]);

  useEffect(() => {
    const instance = chartRef.current;
    if (!instance) {
      return;
    }
    const themedOption: echarts.EChartsOption = {
      backgroundColor: 'transparent',
      ...option,
    };
    instance.setOption(themedOption, { notMerge: true, lazyUpdate: true });
  }, [option, colorScheme]);

  return (
    <Box
      ref={containerRef}
      h={height}
      w="100%"
      miw={0}
      onMouseLeave={onMouseLeave}
    />
  );
}
