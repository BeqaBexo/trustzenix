import { Injectable, Pipe, PipeTransform, inject, signal } from '@angular/core';

import { I18n } from './i18n';

/** A text from the database in both languages (ADR-0026). */
export type Bilingual = Record<string, string>;
type Params = Record<string, string | number | null | undefined>;

/** A screen's texts served from the database (ADR-0026); the language follows the app's language. */
@Injectable({ providedIn: 'root' })
export class ContentTexts {
  private readonly i18n = inject(I18n);
  private readonly texts = signal<Record<string, Bilingual>>({});

  merge(texts: Record<string, Bilingual>): void {
    this.texts.update((t) => ({ ...t, ...texts }));
  }

  /** The text in the current language; an unknown key shows nothing rather than a code. */
  t(key: string, params?: Params): string {
    return fill(this.texts()[key]?.[this.i18n.lang()] ?? '', params);
  }

  /** Any bilingual value (e.g. a pipeline step's name) in the current language. */
  pick(value: Bilingual | null | undefined, params?: Params): string {
    return fill(value?.[this.i18n.lang()] ?? '', params);
  }
}

function fill(text: string, params?: Params): string {
  return params
    ? text.replace(/\{(\w+)\}/g, (_, name: string) => String(params[name] ?? ''))
    : text;
}

/** `{{ 'hm.inbox' | dt }}` — a database text; re-evaluates when the language or the texts change. */
@Pipe({ name: 'dt', pure: false })
export class DbTextPipe implements PipeTransform {
  private readonly content = inject(ContentTexts);

  transform(key: string, params?: Params): string {
    return this.content.t(key, params);
  }
}
