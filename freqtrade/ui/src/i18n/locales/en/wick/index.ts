import { wickEnumsEn } from './enums';
import { wickShellEn } from './shell';
import { wickInspectorEn } from './inspector';
import { wickSymbolsEn } from './symbols';
import { wickRecordsEn } from './records';

export const wickEn = {
  enums: wickEnumsEn,
  shell: wickShellEn,
  inspector: wickInspectorEn,
  symbols: wickSymbolsEn,
  records: wickRecordsEn,
} as const;
