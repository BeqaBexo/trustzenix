import { HttpClient } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, computed, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { firstValueFrom } from 'rxjs';

import { CompanyState } from '../core/company';
import { I18n, TPipe } from '../core/i18n';
import { Icon } from './icon';
import { Pager, slicePage } from './pager';
import { Sheet } from './sheet';

interface AdminField {
  key: string;
  origin: 'industry' | 'company';
  type: string;
  scope: 'request' | 'line';
  step: number | null;
  required: boolean;
  visible: boolean;
  tri_mode: boolean;
  dictionary: string | null;
  label: Record<string, string>;
}

interface Suggestion {
  key: string;
  label: Record<string, string>;
  type: string;
  score: number;
  already_used: boolean;
  own: boolean;
}

const PAGE = 7;

/**
 * The journal form of this industry, as the company wants it (ADR-0023 item 2): show or hide each field, make it
 * required, add a field — the system first suggests fields that already exist (in this or another industry);
 * only if none fits does the company describe a new one. Changes apply to this company only.
 */
@Component({
  selector: 'tt-industry-fields',
  imports: [FormsModule, TPipe, Icon, Pager, Sheet],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="flex flex-wrap items-center justify-between gap-3">
      <p class="text-[13.5px] text-muted">{{ 'fa.lead' | t }}</p>
      <button type="button" class="btn-dark" (click)="openAdd()"><tt-icon name="send" [size]="14" />{{ 'fa.add' | t }}</button>
    </div>
    <div class="jr-table-wrap mt-3">
      <table class="jr-table jr-table-compact">
        <colgroup><col /><col class="w-44" /><col class="w-40" /><col class="w-28" /><col class="w-28" /><col class="w-16" /></colgroup>
        <thead>
          <tr><th>{{ 'fa.col.field' | t }}</th><th>{{ 'fa.col.where' | t }}</th><th>{{ 'fa.col.type' | t }}</th><th>{{ 'fa.col.required' | t }}</th><th>{{ 'fa.col.visible' | t }}</th><th></th></tr>
        </thead>
        <tbody>
          @for (f of shown(); track f.scope + f.key) {
            <tr [class.opacity-55]="!f.visible">
              <td class="max-w-0">
                <span class="block truncate font-semibold text-ink">{{ f.label[i18n.lang()] }}</span>
                @if (f.origin === 'company') { <span class="fa-own">{{ 'fa.own' | t }}</span> }
              </td>
              <td class="text-[13px] text-muted">{{ (f.scope === 'line' ? 'fa.where.line' : 'fa.where.request') | t }}@if (f.step) { · {{ 'fa.step' | t: { n: f.step } }} }</td>
              <td class="max-w-0 truncate text-[13px]">{{ typeName(f.type) }}@if (f.tri_mode) { <span class="text-muted"> · ✓☆✗</span> }</td>
              <td><label class="switch"><input type="checkbox" [checked]="f.required" [disabled]="f.key === 'title'" (change)="configure(f, { required: !f.required })" [attr.aria-label]="('fa.col.required' | t) + ': ' + f.label[i18n.lang()]" /><i></i></label></td>
              <td><label class="switch"><input type="checkbox" [checked]="f.visible" [disabled]="f.key === 'title'" (change)="configure(f, { visible: !f.visible })" [attr.aria-label]="('fa.col.visible' | t) + ': ' + f.label[i18n.lang()]" /><i></i></label></td>
              <td class="text-right">
                @if (f.origin === 'company') {
                  <button type="button" class="jr-icon-btn" [attr.aria-label]="'fa.remove' | t" (click)="remove(f)"><tt-icon name="x" [size]="14" /></button>
                }
              </td>
            </tr>
          }
        </tbody>
      </table>
    </div>
    <tt-pager [total]="fields().length" [size]="size" [(page)]="page" />
    @if (error(); as e) { <p class="login-alert mt-3" role="alert"><tt-icon name="alert" [size]="16" />{{ e | t }}</p> }

    <tt-sheet [heading]="'fa.add' | t" icon="file" [wide]="true" [(open)]="addOpen">
      @if (!creating()) {
        <label class="jr-label" for="fa-q">{{ 'fa.what' | t }}</label>
        <p class="jr-hint">{{ 'fa.whatHint' | t }}</p>
        <input id="fa-q" class="input mt-1.5" [placeholder]="'fa.whatExample' | t" [ngModel]="query()" (ngModelChange)="search($event)" />
        <ul class="mt-3 grid gap-2">
          @for (s of suggestions(); track s.key) {
            <li class="fa-suggest">
              <span class="min-w-0 flex-1">
                <span class="block truncate font-semibold text-ink">{{ s.label[i18n.lang()] }}</span>
                <span class="text-[12.5px] text-muted">{{ typeName(s.type) }} · {{ (s.already_used ? 'fa.inUse' : s.own ? 'fa.yours' : 'fa.shared') | t }}</span>
              </span>
              @if (!s.already_used) {
                @if (hasLines()) {
                  <select class="input h-9 w-auto py-0 text-[13px]" [(ngModel)]="pickScope" [attr.aria-label]="'fa.col.where' | t">
                    <option value="line">{{ 'fa.where.line' | t }}</option><option value="request">{{ 'fa.where.request' | t }}</option>
                  </select>
                }
                <button type="button" class="btn-dark h-9 px-3" (click)="use(s)">{{ 'fa.use' | t }}</button>
              }
            </li>
          } @empty {
            @if (query().trim().length > 1) { <li class="text-[13.5px] text-muted">{{ 'fa.noSuggestions' | t }}</li> }
          }
        </ul>
        <button type="button" class="ind-link mt-4" (click)="creating.set(true)">{{ 'fa.createNew' | t }}<tt-icon name="arrow" [size]="14" /></button>
      } @else {
        <div class="jr-grid">
          <div class="jr-field"><label class="jr-label" for="fa-ka">{{ 'fa.labelKa' | t }}</label><input id="fa-ka" class="input" maxlength="80" [(ngModel)]="draft.label_ka" /></div>
          <div class="jr-field"><label class="jr-label" for="fa-en">{{ 'fa.labelEn' | t }}</label><input id="fa-en" class="input" maxlength="80" [(ngModel)]="draft.label_en" /></div>
          <div class="jr-field"><label class="jr-label" for="fa-type">{{ 'fa.col.type' | t }}</label>
            <select id="fa-type" class="input" [(ngModel)]="draft.value_type">@for (t of types(); track t) { <option [value]="t">{{ typeName(t) }}</option> }</select>
          </div>
          @if (draft.value_type === 'choice' || draft.value_type === 'multi') {
            <div class="jr-field"><label class="jr-label" for="fa-dict">{{ 'fa.dictionary' | t }}</label>
              <select id="fa-dict" class="input" [(ngModel)]="draft.dictionary_kind">@for (d of dictionaries(); track d) { <option [value]="d">{{ dictName(d) }}</option> }</select>
            </div>
          }
          @if (draft.value_type === 'multi') {
            <label class="ob-check self-end"><input type="checkbox" class="size-4 accent-gold" [(ngModel)]="draft.tri_mode" /><span>{{ 'fa.triMode' | t }}</span></label>
          }
          @if (hasLines()) {
            <div class="jr-field"><label class="jr-label" for="fa-scope">{{ 'fa.col.where' | t }}</label>
              <select id="fa-scope" class="input" [(ngModel)]="pickScope"><option value="line">{{ 'fa.where.line' | t }}</option><option value="request">{{ 'fa.where.request' | t }}</option></select>
            </div>
          }
          <div class="jr-field jr-wide"><label class="jr-label" for="fa-hint">{{ 'fa.hint' | t }}</label><input id="fa-hint" class="input" maxlength="200" [(ngModel)]="draft.hint_ka" /></div>
          <label class="ob-check"><input type="checkbox" class="size-4 accent-gold" [(ngModel)]="draft.required" /><span>{{ 'fa.col.required' | t }}</span></label>
        </div>
        @if (formError(); as e) { <p class="field-error mt-3" role="alert">{{ e | t }}</p> }
      }
      <div sheet-actions class="flex justify-between gap-2 border-t border-line px-5 py-3 sm:px-6">
        @if (creating()) { <button type="button" class="btn-ghost" (click)="creating.set(false)">{{ 'common.back' | t }}</button> } @else { <span></span> }
        @if (creating()) { <button type="button" class="btn-dark" [disabled]="busy()" (click)="create()">{{ 'fa.create' | t }}</button> }
      </div>
    </tt-sheet>
  `,
})
export class IndustryFields {
  private readonly http = inject(HttpClient);
  private readonly company = inject(CompanyState);
  protected readonly i18n = inject(I18n);
  protected readonly size = PAGE;
  protected readonly fields = signal<AdminField[]>([]);
  protected readonly types = signal<string[]>([]);
  protected readonly dictionaries = signal<string[]>([]);
  protected readonly page = signal(1);
  protected readonly error = signal<string | null>(null);
  protected readonly addOpen = signal(false);
  protected readonly creating = signal(false);
  protected readonly query = signal('');
  protected readonly suggestions = signal<Suggestion[]>([]);
  protected readonly busy = signal(false);
  protected readonly formError = signal<string | null>(null);
  protected pickScope: 'line' | 'request' = 'line';
  protected draft = this.blank();
  private timer: ReturnType<typeof setTimeout> | undefined;

  protected readonly shown = computed(() => slicePage(this.fields(), this.page(), PAGE));
  protected readonly hasLines = computed(() => this.fields().some((f) => f.scope === 'line'));

  constructor() {
    effect(() => {
      if (this.company.slug()) void this.load();
    });
  }

  private blank() {
    return { label_ka: '', label_en: '', value_type: 'text', dictionary_kind: '', tri_mode: false, hint_ka: '', required: false };
  }

  private async load(): Promise<void> {
    try {
      const r = await firstValueFrom(this.http.get<{ fields: AdminField[]; types: string[]; dictionaries: string[] }>('/api/journal/fields'));
      this.fields.set(r.fields);
      this.types.set(r.types);
      this.dictionaries.set(r.dictionaries);
      this.error.set(null);
    } catch {
      this.error.set('common.error');
    }
  }

  protected typeName(t: string): string {
    const key = 'fa.type.' + t;
    return this.i18n.has(key) ? this.i18n.t(key) : t;
  }

  protected dictName(d: string): string {
    const key = 'fa.dict.' + d;
    return this.i18n.has(key) ? this.i18n.t(key) : d.replace(/_/g, ' ');
  }

  protected openAdd(): void {
    this.creating.set(false);
    this.query.set('');
    this.suggestions.set([]);
    this.draft = this.blank();
    this.pickScope = this.hasLines() ? 'line' : 'request';
    this.formError.set(null);
    this.addOpen.set(true);
  }

  /** Suggestions as the person types (debounced); the server matches labels, synonyms and keys. */
  protected search(text: string): void {
    this.query.set(text);
    clearTimeout(this.timer);
    if (text.trim().length < 2) {
      this.suggestions.set([]);
      return;
    }
    this.timer = setTimeout(async () => {
      const r = await firstValueFrom(this.http.post<{ items: Suggestion[] }>('/api/journal/fields/suggest', { text }));
      this.suggestions.set(r.items);
      this.draft.label_ka = text;
    }, 250);
  }

  protected async use(s: Suggestion): Promise<void> {
    await this.save({ field_key: s.key, scope: this.pickScope });
  }

  protected async create(): Promise<void> {
    const d = this.draft;
    if (!d.label_ka.trim() || !d.label_en.trim()) {
      this.formError.set('fa.err.label_required');
      return;
    }
    const definition = { ...d, hint_en: d.hint_ka, dictionary_kind: d.dictionary_kind || null };
    await this.save({ definition, scope: this.pickScope, required: d.required });
  }

  private async save(body: Record<string, unknown>): Promise<void> {
    this.busy.set(true);
    this.formError.set(null);
    try {
      await firstValueFrom(this.http.post('/api/journal/fields', body));
      this.addOpen.set(false);
      await this.load();
    } catch (e) {
      const code = (e as { error?: { code?: string } }).error?.code ?? 'generic';
      this.formError.set(this.i18n.has('fa.err.' + code) ? 'fa.err.' + code : 'common.error');
    } finally {
      this.busy.set(false);
    }
  }

  protected async configure(f: AdminField, change: { visible?: boolean; required?: boolean }): Promise<void> {
    try {
      await firstValueFrom(this.http.put(`/api/journal/fields/${f.key}`, change));
      await this.load();
    } catch {
      this.error.set('common.error');
    }
  }

  protected async remove(f: AdminField): Promise<void> {
    try {
      await firstValueFrom(this.http.delete(`/api/journal/fields/${f.key}`));
      await this.load();
    } catch {
      this.error.set('common.error');
    }
  }
}
