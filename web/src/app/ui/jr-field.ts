import { ChangeDetectionStrategy, Component, computed, inject, input, model } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { I18n, TPipe } from '../core/i18n';
import { JrField, JrOption, JrSchema } from '../core/journal';
import { Icon } from './icon';

type Mode = 'must' | 'prefer' | 'exclude';
const NEXT: Record<string, Mode | null> = { '': 'must', must: 'prefer', prefer: 'exclude', exclude: null };

/**
 * One journal field, drawn from its database description (Journal spec §5.4): question, hint, example, the
 * input that fits its type, and the error in plain words under it. Three-mode fields cycle a value through
 * required ✓ → preferred ☆ → excluded ✗ → off with one tap (spec §2.1).
 */
@Component({
  selector: 'tt-jr-field',
  imports: [FormsModule, TPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'jr-field' },
  template: `
    @let f = field();
    <div class="jr-label-row">
      <label class="jr-label" [attr.for]="id()">{{ label() }}@if (f.required) { <span class="jr-req" aria-hidden="true">*</span> }</label>
      @if (f.tri_mode) {
        <span class="jr-legend" aria-hidden="true"><i class="tri-must">✓</i><i class="tri-prefer">☆</i><i class="tri-exclude">✗</i></span>
      }
    </div>
    @if (hint()) { <p class="jr-hint" [id]="id() + '-hint'">{{ hint() }}</p> }
    @switch (kind()) {
      @case ('text') {
        <input [id]="id()" class="input" [attr.maxlength]="f.max_length" [placeholder]="placeholder()" [ngModel]="value() ?? ''" (ngModelChange)="value.set($event)" [attr.aria-invalid]="!!error()" [attr.aria-describedby]="describedBy()" />
      }
      @case ('longtext') {
        <textarea [id]="id()" class="input min-h-20 py-2.5" rows="2" [attr.maxlength]="f.max_length" [placeholder]="placeholder()" [ngModel]="value() ?? ''" (ngModelChange)="value.set($event)" [attr.aria-invalid]="!!error()"></textarea>
      }
      @case ('number') {
        <div class="relative">
          <input [id]="id()" class="input pr-10" [attr.inputmode]="f.type === 'int' ? 'numeric' : 'decimal'" [placeholder]="placeholder()" [ngModel]="value() ?? ''" (ngModelChange)="value.set($event)" [attr.aria-invalid]="!!error()" [attr.aria-describedby]="describedBy()" />
          @if (suffix()) { <span class="jr-suffix" aria-hidden="true">{{ suffix() }}</span> }
        </div>
      }
      @case ('range') {
        <div class="grid grid-cols-[1fr_auto_1fr] items-center gap-2">
          <input [id]="id()" class="input" inputmode="decimal" [placeholder]="'jr.from' | t" [ngModel]="range().from ?? ''" (ngModelChange)="setRange('from', $event)" [attr.aria-invalid]="!!error()" />
          <span class="text-muted" aria-hidden="true">–</span>
          <input class="input" inputmode="decimal" [placeholder]="'jr.to' | t" [attr.aria-label]="label() + ' · ' + ('jr.to' | t)" [ngModel]="range().to ?? ''" (ngModelChange)="setRange('to', $event)" [attr.aria-invalid]="!!error()" />
        </div>
      }
      @case ('date') {
        <input [id]="id()" class="input" [type]="f.type === 'datetime' ? 'datetime-local' : 'date'" [ngModel]="value() ?? ''" (ngModelChange)="value.set($event)" [attr.aria-invalid]="!!error()" />
      }
      @case ('bool') {
        <label class="switch"><input [id]="id()" type="checkbox" [ngModel]="!!value()" (ngModelChange)="value.set($event)" /><i></i></label>
      }
      @case ('choice') {
        @if (options().length) {
          <select [id]="id()" class="input" [ngModel]="value() ?? ''" (ngModelChange)="value.set($event || null)" [attr.aria-invalid]="!!error()">
            <option value="">{{ 'jr.choose' | t }}</option>
            @for (o of options(); track o.code) { <option [value]="o.code">{{ text(o) }}</option> }
          </select>
        } @else {
          <input [id]="id()" class="input" [placeholder]="placeholder()" [ngModel]="value() ?? ''" (ngModelChange)="value.set($event)" />
        }
      }
      @case ('chips') {
        @if (field().key === 'models' && !parent()) {
          <p class="text-[13px] text-muted">{{ 'jr.chooseMakeFirst' | t }}</p>
        } @else {
        <div class="jr-chips" role="group" [attr.aria-label]="label()">
          @for (o of options(); track o.code) {
            @if (f.tri_mode) {
              <button type="button" class="jr-chip" [attr.data-mode]="modeOf(o.code)" [attr.aria-pressed]="!!modeOf(o.code)" (click)="cycle(o.code)">
                @switch (modeOf(o.code)) {
                  @case ('must') { <span aria-hidden="true">✓</span> }
                  @case ('prefer') { <span aria-hidden="true">☆</span> }
                  @case ('exclude') { <span aria-hidden="true">✗</span> }
                }
                {{ text(o) }}
                @if (modeOf(o.code)) { <span class="sr-only">· {{ ('jr.mode.' + modeOf(o.code)) | t }}</span> }
              </button>
            } @else {
              <button type="button" class="jr-chip" [attr.data-mode]="picked(o.code) ? 'must' : null" [attr.aria-pressed]="picked(o.code)" (click)="toggle(o.code)">{{ text(o) }}</button>
            }
          } @empty {
            <span class="text-[13px] text-muted">{{ 'jr.noOptions' | t }}</span>
          }
        </div>
        }
      }
    }
    @if (error(); as e) {
      <p class="field-error" [id]="id() + '-err'" role="alert"><tt-icon name="alert" [size]="13" />{{ ('jr.err.' + e) | t }}</p>
    }
  `,
})
export class JrFieldView {
  private readonly i18n = inject(I18n);
  readonly field = input.required<JrField>();
  readonly schema = input.required<JrSchema>();
  readonly value = model<unknown>(null);
  readonly error = input<string | null>(null);
  readonly parent = input<string | null>(null); // e.g. the chosen make filters models
  readonly prefix = input('jr');

  protected readonly id = computed(() => `${this.prefix()}-${this.field().key}`);
  protected readonly lang = computed(() => this.i18n.lang());
  protected readonly label = computed(() => this.field().label[this.lang()] ?? this.field().key);
  protected readonly hint = computed(() => this.field().hint[this.lang()] ?? '');
  protected readonly placeholder = computed(() => this.field().placeholder[this.lang()] ?? '');
  protected readonly describedBy = computed(() =>
    [this.hint() ? this.id() + '-hint' : '', this.error() ? this.id() + '-err' : ''].filter(Boolean).join(' ') || null,
  );
  protected readonly kind = computed(() => {
    const t = this.field().type;
    if (t === 'text' || t === 'barcode' || t === 'size_run') return 'text';
    if (t === 'longtext') return 'longtext';
    if (['int', 'decimal', 'percent', 'money'].includes(t)) return 'number';
    if (t.startsWith('range')) return 'range';
    if (t === 'date' || t === 'datetime') return 'date';
    if (t === 'bool') return 'bool';
    if (t === 'choice') return 'choice';
    return 'chips';
  });
  protected readonly options = computed<JrOption[]>(() => {
    const all = this.schema().options[this.field().dictionary ?? ''] ?? [];
    const parent = this.parent();
    return this.field().key === 'models' && parent ? all.filter((o) => o.parent_code === parent) : all;
  });
  protected readonly suffix = computed(() => {
    const t = this.field().type;
    return t === 'percent' ? '%' : t === 'money' ? '₾' : null;
  });
  protected readonly range = computed(() => (this.value() as { from?: unknown; to?: unknown } | null) ?? {});

  protected text(o: JrOption): string {
    return this.lang() === 'ka' ? o.label_ka : o.label_en;
  }

  protected setRange(side: 'from' | 'to', v: string): void {
    this.value.set({ ...this.range(), [side]: v === '' ? null : v });
  }

  protected modeOf(code: string): Mode | null {
    const v = this.value() as Record<string, Mode> | null;
    return v?.[code] ?? null;
  }

  protected cycle(code: string): void {
    const now = { ...((this.value() as Record<string, Mode> | null) ?? {}) };
    const next = NEXT[now[code] ?? ''];
    if (next) now[code] = next;
    else delete now[code];
    this.value.set(now);
  }

  protected picked(code: string): boolean {
    const v = this.value();
    return Array.isArray(v) && v.includes(code);
  }

  protected toggle(code: string): void {
    const v = Array.isArray(this.value()) ? (this.value() as string[]) : [];
    this.value.set(v.includes(code) ? v.filter((x) => x !== code) : [...v, code]);
  }
}
