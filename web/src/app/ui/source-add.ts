import { HttpClient } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, effect, inject, model, output, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { I18n, TPipe } from '../core/i18n';
import { Problem } from '../core/models';
import { Source } from './source-connect';
import { Sheet } from './sheet';

/**
 * Add the company's own catalogue (ADR-0028 §A): a source is configuration, not code. The form starts from
 * the industry's own catalogue row (data from the server), the person edits the host, the categories and the
 * field names. The server validates it, refuses private addresses, tries it once, asks for the second factor
 * and writes the audit log. Errors show under the field they belong to.
 */
@Component({
  selector: 'tt-source-add',
  imports: [TPipe, Sheet],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <tt-sheet [heading]="'src.add.title' | t" icon="server" [wide]="true" [(open)]="open">
      <form novalidate autocomplete="off" (submit)="$event.preventDefault(); save()" class="grid gap-4">
        <p class="text-[13px] text-muted">{{ 'src.add.lead' | t }}</p>
        <div class="grid gap-3 sm:grid-cols-2">
          <div class="ed-row">
            <label class="ed-label" for="sa-ka">{{ 'src.add.nameKa' | t }}</label>
            <input id="sa-ka" class="input" maxlength="80" [value]="nameKa()" (input)="nameKa.set($any($event.target).value)" />
            @if (errors()['name_ka']; as e) { <p class="text-[12px] text-danger" role="alert">{{ e | t }}</p> }
          </div>
          <div class="ed-row">
            <label class="ed-label" for="sa-en">{{ 'src.add.nameEn' | t }}</label>
            <input id="sa-en" class="input" maxlength="80" [value]="nameEn()" (input)="nameEn.set($any($event.target).value)" />
            @if (errors()['name_en']; as e) { <p class="text-[12px] text-danger" role="alert">{{ e | t }}</p> }
          </div>
        </div>
        <div class="ed-row">
          <label class="ed-label" for="sa-cfg">{{ 'src.add.config' | t }}</label>
          <textarea id="sa-cfg" class="input min-h-64 font-mono text-[12px] leading-snug" spellcheck="false" [value]="config()" (input)="config.set($any($event.target).value)"></textarea>
          <p class="ed-hint">{{ 'src.add.configHint' | t }}</p>
          @if (errors()['config']; as e) { <p class="text-[12px] text-danger" role="alert">{{ e | t }}</p> }
        </div>
        <p class="text-[12px] text-muted">{{ 'src.secureNote' | t }}</p>
        <div class="flex justify-end gap-2">
          <button type="button" class="btn-ghost" (click)="open.set(false)">{{ 'common.cancel' | t }}</button>
          <button type="submit" class="btn-dark" [disabled]="busy()">{{ (busy() ? 'src.checking' : 'src.add.submit') | t }}</button>
        </div>
      </form>
    </tt-sheet>
  `,
})
export class SourceAdd {
  private readonly http = inject(HttpClient);
  protected readonly i18n = inject(I18n);
  readonly open = model(false);
  readonly added = output<{ adapters: Source[] }>();
  protected readonly nameKa = signal('');
  protected readonly nameEn = signal('');
  protected readonly config = signal('');
  protected readonly errors = signal<Record<string, string>>({});
  protected readonly busy = signal(false);

  constructor() {
    effect(() => {
      if (this.open()) void this.start();
    });
  }

  private async start(): Promise<void> {
    this.errors.set({});
    if (this.config()) return;
    const ex = await firstValueFrom(this.http.get<{ config: unknown }>('/api/agent/adapters/example'));
    this.config.set(ex.config ? JSON.stringify(ex.config, null, 2) : '{\n  "host": ""\n}');
  }

  protected async save(): Promise<void> {
    const errs: Record<string, string> = {};
    if (this.nameKa().trim().length < 2) errs['name_ka'] = 'src.add.err.name';
    if (this.nameEn().trim().length < 2) errs['name_en'] = 'src.add.err.name';
    let config: unknown = null;
    try {
      config = JSON.parse(this.config());
      if (!config || typeof config !== 'object' || Array.isArray(config)) throw new Error('not an object');
    } catch {
      errs['config'] = 'src.add.err.json';
    }
    this.errors.set(errs);
    if (Object.keys(errs).length) return;
    this.busy.set(true);
    try {
      const body = { name_ka: this.nameKa().trim(), name_en: this.nameEn().trim(), config };
      this.added.emit(await firstValueFrom(this.http.post<{ adapters: Source[] }>('/api/agent/adapters', body)));
      this.nameKa.set('');
      this.nameEn.set('');
      this.config.set('');
      this.open.set(false);
    } catch (e) {
      const code = ((e as { error?: Problem }).error ?? (e as Problem)).code ?? '';
      const key = 'src.err.' + code;
      this.errors.set({ config: this.i18n.has(key) ? key : 'common.error' });
    } finally {
      this.busy.set(false);
    }
  }
}
