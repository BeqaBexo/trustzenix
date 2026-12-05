import { TestBed } from '@angular/core/testing';
import { describe, expect, it } from 'vitest';

import en from '../../locales/en.json';
import ka from '../../locales/ka.json';
import { I18n } from './i18n';

describe('I18n', () => {
  it('has the same keys in both languages', () => {
    expect(Object.keys(en).sort()).toEqual(Object.keys(ka).sort());
  });
  it('switches language and fills placeholders', async () => {
    const i18n = TestBed.inject(I18n);
    await i18n.set('en');
    expect(i18n.t('attacks.title', { n: 5 })).toBe('5 / 5 attacks blocked');
    await i18n.set('ka');
    expect(i18n.t('attacks.title', { n: 5 })).toContain('5 / 5');
  });
  it('falls back to the key, never to blank', () => {
    expect(TestBed.inject(I18n).t('no.such.key')).toBe('no.such.key');
  });
  it('shows an untranslated CSV category tag as plain words', async () => {
    const i18n = TestBed.inject(I18n);
    await i18n.set('en');
    expect(i18n.t('cat.cups')).toBe('Cups');
    expect(i18n.t('cat.olive_oil')).toBe('olive oil');
  });
});
