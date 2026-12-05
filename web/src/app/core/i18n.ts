import { DOCUMENT } from '@angular/common';
import { Injectable, Pipe, PipeTransform, effect, inject, signal } from '@angular/core';

export type Lang = 'ka' | 'en';
type Dict = Record<string, string>;
const STORAGE_KEY = 'trustzenix.lang';
/** Each language is its own lazy chunk: only the active one is fetched (keeps the initial bundle small). */
const LOADERS: Record<Lang, () => Promise<Dict>> = {
  ka: () => import('../../locales/ka.json').then((m) => m.default),
  en: () => import('../../locales/en.json').then((m) => m.default),
};

/** All UI text comes from locales/*.json (spec §13). Missing keys show the key itself, never blank. */
@Injectable({ providedIn: 'root' })
export class I18n {
  private readonly document = inject(DOCUMENT);
  readonly lang = signal<Lang>(this.initial());
  private readonly dicts = signal<Partial<Record<Lang, Dict>>>({});

  constructor() {
    effect(() => {
      const lang = this.lang();
      this.document.documentElement.lang = lang;
      try {
        localStorage.setItem(STORAGE_KEY, lang);
      } catch {
        /* storage may be blocked; the switch still works for this session */
      }
    });
  }

  /** Loads the starting language; the app waits for it before the first render (provideAppInitializer). */
  ready(): Promise<void> {
    return this.load(this.lang());
  }

  /** Switches once the dictionary is loaded, so the screen never flashes raw keys. */
  async set(lang: Lang): Promise<void> {
    await this.load(lang);
    this.lang.set(lang);
  }

  private async load(lang: Lang): Promise<void> {
    if (this.dicts()[lang]) return;
    const dict = await LOADERS[lang]();
    this.dicts.update((d) => ({ ...d, [lang]: dict }));
  }

  t(key: string, params?: Record<string, string | number | null | undefined>): string {
    const text = this.dicts()[this.lang()]?.[key] ?? fallback(key);
    if (!params) return text;
    return text.replace(/\{(\w+)\}/g, (_, name: string) => String(params[name] ?? ''));
  }

  has(key: string): boolean {
    return key in (this.dicts()[this.lang()] ?? {});
  }

  private initial(): Lang {
    const fromUrl = new URLSearchParams(this.document.location?.search ?? '').get('lang');
    if (fromUrl === 'ka' || fromUrl === 'en') return fromUrl;
    try {
      const stored = localStorage.getItem(STORAGE_KEY);
      if (stored === 'ka' || stored === 'en') return stored;
    } catch {
      /* ignore */
    }
    return 'ka';
  }
}

/** `{{ 'key' | t }}` or `{{ 'key' | t: { n: 3 } }}` — re-evaluates when the language signal changes. */
@Pipe({ name: 't', pure: false })
export class TPipe implements PipeTransform {
  private readonly i18n = inject(I18n);

  transform(key: string, params?: Record<string, string | number | null | undefined>): string {
    return this.i18n.t(key, params);
  }
}

/** Categories are free tags from merchant CSVs (spec §9): an untranslated tag reads as itself, not as a key. */
function fallback(key: string): string {
  return key.startsWith('cat.') ? key.slice(4).replace(/_/g, ' ') : key;
}
