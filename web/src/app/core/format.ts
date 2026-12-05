import { Pipe, PipeTransform } from '@angular/core';

/** '340' | '340.5' → '340.00' — display only; amounts stay decimal strings end to end. */
export function gel(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—';
  const [int, frac = ''] = String(value).split('.');
  const grouped = int.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  return `${grouped}.${(frac + '00').slice(0, 2)}`;
}

export function minorToGel(minor: number): string {
  const sign = minor < 0 ? '-' : '';
  const abs = Math.abs(Math.trunc(minor));
  return `${sign}${Math.floor(abs / 100)}.${String(abs % 100).padStart(2, '0')}`;
}

@Pipe({ name: 'gel' })
export class GelPipe implements PipeTransform {
  transform(value: string | number | null | undefined): string {
    return gel(value);
  }
}
