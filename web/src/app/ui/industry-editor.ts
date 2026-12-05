import { HttpClient } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, effect, inject, input, model, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { firstValueFrom } from 'rxjs';

import { I18n, TPipe } from '../core/i18n';
import { IndustryField, IndustryView, Problem } from '../core/models';
import { FieldError } from './field-error';
import { Icon } from './icon';
import { Sheet } from './sheet';

type Draft = Record<string, string | boolean | string[]>;

const MONEY = /^\d{1,12}([.,]\d{1,2})?$/;
const DECIMAL = /^\d{1,6}([.,]\d{1,4})?$/;
const INT = /^\d{1,9}$/;

/**
 * Edit one group of industry settings in a dialog. The form follows each field's type; the server validates the
 * result with the industry's own rules and saves a new version (a sensitive change: it may ask for the code).
 */
@Component({
  selector: 'tt-industry-editor',
  imports: [FormsModule, TPipe, Icon, Sheet, FieldError],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <tt-sheet [heading]="title() | t: { n: fields().length }" icon="rules" [wide]="true" [(open)]="open">
      <form novalidate (ngSubmit)="save()" class="grid gap-4">
        @for (f of fields(); track f.key) {
          <div class="ed-row">
            <label class="ed-label" [attr.for]="'ed-' + f.key">{{ name(f) }}</label>
            @if (f.hint?.[i18n.lang()]; as h) { <p class="ed-hint">{{ h }}</p> }
            @if (!f.editable) {
              <p class="ed-static"><tt-icon name="lock" [size]="13" />{{ shown(f) }}<span class="text-muted">· {{ (f.locked ? 'ind.locked' : 'ind.managedElsewhere') | t }}</span></p>
            } @else {
              @switch (f.type) {
                @case ('bool') {
                  <label class="switch"><input [id]="'ed-' + f.key" type="checkbox" [name]="f.key" [(ngModel)]="draft[f.key]" /><i></i></label>
                }
                @case ('labels') {
                  <div class="flex flex-wrap gap-2" role="group" [attr.aria-label]="name(f)">
                    @for (o of f.options ?? []; track o) {
                      <label class="ed-option" [class.ed-option-on]="picked(f.key, o)">
                        <input type="checkbox" class="sr-only" [checked]="picked(f.key, o)" (change)="toggle(f.key, o)" />
                        {{ ('ind.v.' + o) | t }}
                      </label>
                    }
                  </div>
                }
                @case ('label') {
                  <select [id]="'ed-' + f.key" class="input" [name]="f.key" [(ngModel)]="draft[f.key]">
                    @for (o of f.options ?? []; track o) { <option [value]="o">{{ ('ind.v.' + o) | t }}</option> }
                  </select>
                }
                @default {
                  <div class="ed-input">
                    <input
                      [id]="'ed-' + f.key"
                      class="input"
                      [name]="f.key"
                      [attr.inputmode]="f.type === 'list' ? 'text' : f.type === 'int' ? 'numeric' : 'decimal'"
                      [(ngModel)]="draft[f.key]"
                      [attr.aria-invalid]="!!error(f.key)"
                      [attr.aria-describedby]="error(f.key) ? 'ed-' + f.key + '-err' : null"
                    />
                    @if (suffix(f); as sfx) { <span class="ed-suffix" aria-hidden="true">{{ sfx }}</span> }
                  </div>
                  @if (f.type === 'list') { <p class="ed-hint">{{ 'ind.listHint' | t }}</p> }
                }
              }
              <tt-field-error [for]="'ed-' + f.key + '-err'" [error]="error(f.key)" />
            }
          </div>
        }
        @if (formErrors().length) {
          <div class="login-alert" role="alert">
            <tt-icon name="alert" [size]="16" />
            <span>@for (e of formErrors(); track e) { <span class="block">{{ e | t }}</span> }</span>
          </div>
        }
        <div class="flex flex-col-reverse gap-2 border-t border-line pt-4 sm:flex-row sm:justify-end">
          <button type="button" class="btn-ghost" (click)="open.set(false)">{{ 'common.cancel' | t }}</button>
          <button type="submit" class="btn-dark" [disabled]="busy()">{{ (busy() ? 'ind.saving' : 'ind.save') | t }}</button>
        </div>
      </form>
    </tt-sheet>
  `,
})
export class IndustryEditor {
  protected readonly i18n = inject(I18n);
  private readonly http = inject(HttpClient);
  readonly open = model(false);
  readonly title = input.required<string>();
  readonly fields = input.required<IndustryField[]>();
  readonly saved = output<IndustryView>();
  readonly endpoint = input('/api/industry/settings'); // the agent settings reuse this editor
  protected draft: Draft = {};
  protected readonly busy = signal(false);
  private readonly errors = signal<Record<string, string>>({});
  protected readonly formErrors = signal<string[]>([]);

  constructor() {
    effect(() => {
      if (this.open()) this.reset();
    });
  }

  private reset(): void {
    this.draft = Object.fromEntries(this.fields().map((f) => [f.key, this.toDraft(f)]));
    this.errors.set({});
    this.formErrors.set([]);
  }

  private toDraft(f: IndustryField): string | boolean | string[] {
    const v = f.value;
    if (f.type === 'bool') return !!v;
    if (f.type === 'labels') return Array.isArray(v) ? v.map(String) : [];
    if (f.type === 'list') return Array.isArray(v) ? v.join(', ') : '';
    if (f.type === 'money') return v === null || v === undefined ? '' : minorToText(Number(v));
    return v === null || v === undefined ? '' : String(v);
  }

  protected name(f: IndustryField): string {
    return f.label?.[this.i18n.lang()] ?? this.i18n.t('ind.f.' + f.key);
  }

  protected error(key: string): string | null {
    return this.errors()[key] ?? null;
  }

  protected picked(key: string, option: string): boolean {
    return (this.draft[key] as string[]).includes(option);
  }

  protected toggle(key: string, option: string): void {
    const now = this.draft[key] as string[];
    this.draft[key] = now.includes(option) ? now.filter((o) => o !== option) : [...now, option];
  }

  protected suffix(f: IndustryField): string | null {
    if (f.type === 'money') return f.unit === 'USD' ? '$' : '₾';
    if (f.type === 'percent') return '%';
    if (f.unit === 'min') return this.i18n.t('ind.min');
    return null;
  }

  protected shown(f: IndustryField): string {
    const v = f.value;
    return Array.isArray(v) ? v.join(', ') : typeof v === 'boolean' ? this.i18n.t(v ? 'ind.on' : 'ind.off') : String(v ?? '—');
  }

  /** The changed fields in the server's units (money in minor units, decimals as strings), or the format errors. */
  private changes(): { changes: Record<string, unknown>; errors: Record<string, string> } {
    const changes: Record<string, unknown> = {};
    const errors: Record<string, string> = {};
    for (const f of this.fields().filter((x) => x.editable)) {
      const raw = this.draft[f.key];
      if (JSON.stringify(raw) === JSON.stringify(this.toDraft(f))) continue;
      const text = typeof raw === 'string' ? raw.trim() : '';
      switch (f.type) {
        case 'money':
          if (!MONEY.test(text)) errors[f.key] = 'ind.err.money';
          else changes[f.key] = textToMinor(text);
          break;
        case 'percent':
        case 'number':
          if (!DECIMAL.test(text)) errors[f.key] = 'ind.err.number';
          else changes[f.key] = text.replace(',', '.');
          break;
        case 'int':
          if (!INT.test(text)) errors[f.key] = 'ind.err.int';
          else changes[f.key] = Number(text);
          break;
        case 'list':
          changes[f.key] = text.split(',').map((x) => x.trim()).filter(Boolean);
          break;
        default:
          changes[f.key] = raw;
      }
    }
    return { changes, errors };
  }

  async save(): Promise<void> {
    const { changes, errors } = this.changes();
    this.errors.set(errors);
    this.formErrors.set([]);
    if (Object.keys(errors).length) return;
    if (!Object.keys(changes).length) {
      this.open.set(false);
      return;
    }
    this.busy.set(true);
    try {
      const view = await firstValueFrom(this.http.put<IndustryView>(this.endpoint(), { changes }));
      this.saved.emit(view);
      this.open.set(false);
    } catch (e) {
      this.showProblem(e as Problem);
    } finally {
      this.busy.set(false);
    }
  }

  /** Server refusals: under the field they belong to, or at the bottom when they concern several fields. */
  private showProblem(p: Problem): void {
    const list = (p as Problem & { errors?: { field: string | null; code: string }[] }).errors;
    if (!list?.length) {
      this.formErrors.set(['common.error']);
      return;
    }
    const keys = new Set(this.fields().map((f) => f.key));
    const byField: Record<string, string> = {};
    const general: string[] = [];
    for (const e of list) {
      const text = this.i18n.has('ind.err.' + e.code) ? 'ind.err.' + e.code : 'ind.err.invalid';
      if (e.field && keys.has(e.field)) byField[e.field] = text;
      else general.push(text);
    }
    this.errors.set(byField);
    this.formErrors.set([...new Set(general)]);
  }
}

function minorToText(minor: number): string {
  const whole = Math.trunc(minor / 100);
  const cents = Math.abs(minor % 100);
  return cents ? `${whole}.${cents.toString().padStart(2, '0')}` : `${whole}`;
}

/** "1500.5" → 150050, with string arithmetic only (amounts are never floats). */
function textToMinor(text: string): number {
  const [whole, frac = ''] = text.replace(',', '.').split('.');
  return Number(whole) * 100 + Number((frac + '00').slice(0, 2));
}
