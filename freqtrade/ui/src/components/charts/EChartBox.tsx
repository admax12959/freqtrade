import { useEffect, useRef } from 'react';
import { Box, useComputedColorScheme } from '@mantine/core';
import * as echarts from 'echarts';

export interface EChartBoxProps {
  option: echarts.EChartsOption;
  height?: number | string;
  resetZoomKey?: string;
  onAxisHoverIndex?: (dataIndex: number | null) => void;
  onPointClick?: (params: unknown) => void;
  onMouseLeave?: () => void;
  /**
   * Incremental-update hook. Called with the live instance after every full `option`
   * application (mount, theme switch, `option` identity change) and with null on dispose.
   * Callers that stream data through `setOption(patch)` in merge mode must re-push their
   * latest patch here, because a full application replaces all series data.
   * Keep `option` referentially stable for such callers so ticks never tear the chart down.
   */
  onReady?: (chart: echarts.ECharts | null) => void;
}

/**
 * Apache ECharts v6 Canvas wrapper using Mantine's computed color scheme
 * and ECharts' built-in 'dark' / default theme (zero custom CSS tokens).
 */
export function EChartBox({
  option,
  height = 360,
  resetZoomKey,
  onAxisHoverIndex,
  onPointClick,
  onMouseLeave,
  onReady,
}: EChartBoxProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);
  const prevZoomKeyRef = useRef<string | undefined>(undefined);
  const hasRenderedRef = useRef(false);
  const colorScheme = useComputedColorScheme('dark', { getInitialValueInEffect: false });
  const hoverCbRef = useRef(onAxisHoverIndex);
  hoverCbRef.current = onAxisHoverIndex;
  const clickCbRef = useRef(onPointClick);
  clickCbRef.current = onPointClick;
  const readyCbRef = useRef(onReady);
  readyCbRef.current = onReady;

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

    const handleClick = (params: unknown) => {
      clickCbRef.current?.(params);
    };

    instance.on('updateAxisPointer', handleAxisPointer);
    instance.on('globalout', handleGlobalOut);
    instance.on('click', handleClick);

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
      instance.off('click', handleClick);
      readyCbRef.current?.(null);
      instance.dispose();
      chartRef.current = null;
    };
  }, [colorScheme]);

  useEffect(() => {
    const instance = chartRef.current;
    if (!instance) {
      return;
    }

    const shouldPreserveZoom =
      hasRenderedRef.current && prevZoomKeyRef.current === resetZoomKey;
    let nextDataZoom = option.dataZoom;
    if (shouldPreserveZoom && Array.isArray(option.dataZoom)) {
      const currentZoom = instance.getOption()?.dataZoom as
        | Array<{ start?: number; end?: number }>
        | undefined;
      const savedStart = currentZoom?.[0]?.start;
      const savedEnd = currentZoom?.[0]?.end;
      if (typeof savedStart === 'number' && typeof savedEnd === 'number') {
        nextDataZoom = option.dataZoom.map((dz) => ({
          ...dz,
          start: savedStart,
          end: savedEnd,
        }));
      }
    }

    prevZoomKeyRef.current = resetZoomKey;
    hasRenderedRef.current = true;

    const themedOption: echarts.EChartsOption = {
      backgroundColor: 'transparent',
      ...option,
      ...(nextDataZoom !== undefined ? { dataZoom: nextDataZoom } : {}),
    };
    instance.setOption(themedOption, { notMerge: true, lazyUpdate: true });
    readyCbRef.current?.(instance);
  }, [option, colorScheme, resetZoomKey]);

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
