import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';
import dayjs from 'dayjs';
import 'dayjs/locale/zh-cn';
import 'dayjs/locale/en';
import { commonZhCN } from './locales/zh-CN/common';
import { tradingZhCN } from './locales/zh-CN/trading';
import { backtestZhCN } from './locales/zh-CN/backtest';
import { llmZhCN } from './locales/zh-CN/llm';
import { opsZhCN } from './locales/zh-CN/ops';
import { wickZhCN } from './locales/zh-CN/wick';
import { commonEn } from './locales/en/common';
import { tradingEn } from './locales/en/trading';
import { backtestEn } from './locales/en/backtest';
import { llmEn } from './locales/en/llm';
import { opsEn } from './locales/en/ops';
import { wickEn } from './locales/en/wick';
import type { AppLocale } from '@/store/uiStore';

export const resources = {
  'zh-CN': {
    common: commonZhCN,
    trading: tradingZhCN,
    backtest: backtestZhCN,
    llm: llmZhCN,
    ops: opsZhCN,
    wick: wickZhCN,
  },
  en: {
    common: commonEn,
    trading: tradingEn,
    backtest: backtestEn,
    llm: llmEn,
    ops: opsEn,
    wick: wickEn,
  },
} as const;

export function syncDayjsLocale(locale: AppLocale): void {
  dayjs.locale(locale === 'zh-CN' ? 'zh-cn' : 'en');
}

export function initI18n(initialLocale: AppLocale = 'zh-CN'): typeof i18n {
  if (!i18n.isInitialized) {
    void i18n.use(initReactI18next).init({
      resources,
      lng: initialLocale,
      fallbackLng: 'en',
      defaultNS: 'common',
      ns: ['common', 'trading', 'backtest', 'llm', 'ops', 'wick'],
      interpolation: {
        escapeValue: false,
      },
    });
  }
  syncDayjsLocale(initialLocale);
  return i18n;
}

export function changeAppLocale(locale: AppLocale): void {
  syncDayjsLocale(locale);
  void i18n.changeLanguage(locale);
}

export default i18n;
