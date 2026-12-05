import { ChangeDetectionStrategy, Component, computed, effect, inject, signal } from '@angular/core';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { CompanyPath, CompanyState } from '../core/company';
import { I18n, TPipe } from '../core/i18n';
import { JournalApi, JrErrors, JrField, JrSchema, JrValues, filled, optionLabel } from '../core/journal';
import { Problem } from '../core/models';
import { Icon } from '../ui/icon';
import { JrFieldView } from '../ui/jr-field';
import { Sheet } from '../ui/sheet';

/**
 * A new request or a draft (Journal spec §5.3 screen 2, §6–§9). Industries whose fields have steps get a
 * wizard — one topic per screen, then "check your answers"; list industries get the header fields and a
 * line table (a line opens in a side panel). Every field, hint and option comes from the database.
 */
@Component({
  selector: 'tt-journal-form',
  imports: [RouterLink, TPipe, Icon, JrFieldView, Sheet, CompanyPath],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'jr-form-page' },
  template: `
    @if (schema(); as s) {
      <header class="jr-form-head">
        <a class="jr-back" [routerLink]="(id() ? '/journal/' + id() : '/journal') | cpath" [attr.aria-label]="'common.back' | t"><tt-icon name="arrow" [size]="16" class="rotate-180" /></a>
        <h1 class="jr-form-title">{{ (id() ? 'jr.editTitle' : 'jr.newTitle') | t }}</h1>
        @if (steps().length) {
          <ol class="jr-steps" [attr.aria-label]="'jr.progress' | t">
            @for (st of stepList(); track st; let i = $index) {
              <li [class.jr-step-on]="i === stepIndex()" [class.jr-step-done]="i < stepIndex()">
                <button type="button" (click)="goTo(i)" [disabled]="i > stepIndex()">
                  <span class="jr-step-n">{{ i + 1 }}</span><span class="hidden lg:inline">{{ stepLabel(st) | t }}</span>
                </button>
              </li>
            }
          </ol>
        }
      </header>

      <div class="jr-form-body">
        @if (steps().length && onSummary()) {
          <section class="jr-summary" aria-labelledby="jr-sum">
            <h2 id="jr-sum" class="ind-h">{{ 'jr.checkAnswers' | t }}</h2>
            <dl class="jr-criteria mt-3">
              @for (f of requestFields(); track f.key) {
                @if (filledField(f)) {
                  <div><dt>{{ f.label[i18n.lang()] }}</dt><dd class="!font-semibold">{{ shown(f, values()[f.key]) }}</dd></div>
                }
              }
            </dl>
          </section>
        } @else {
          <div class="jr-grid">
            @for (f of visibleRequestFields(); track f.key) {
              <tt-jr-field [field]="f" [schema]="s" [value]="values()[f.key]" (valueChange)="set(f.key, $event)" [error]="errors().request?.[f.key] ?? null" [parent]="parentOf(f)" [class.jr-wide]="wide(f)" />
            }
          </div>
          @if (lineFields().length) {
            <section class="jr-lines" aria-labelledby="jr-lines-h">
              <header class="flex items-center justify-between gap-3">
                <h2 id="jr-lines-h" class="ind-h">{{ 'jr.lines' | t: { n: lines().length } }}</h2>
                <button type="button" class="ind-edit" (click)="addLine()"><tt-icon name="send" [size]="14" />{{ 'jr.addLine' | t }}</button>
              </header>
              @if (lineError('_'); as e) { <p class="field-error mt-2" role="alert">{{ ('jr.err.' + e) | t }}</p> }
              <div class="jr-lines-scroll">
                <table class="jr-table jr-table-compact">
                  <thead><tr><th>#</th><th>{{ 'jr.col.name' | t }}</th><th class="text-right">{{ 'jr.col.qty' | t }}</th><th class="text-right">{{ 'jr.col.maxPrice' | t }}</th><th></th></tr></thead>
                  <tbody>
                    @for (line of lines(); track $index; let i = $index) {
                      <tr [class.jr-row-bad]="lineHasError(i)">
                        <td class="text-muted tabular-nums">{{ i + 1 }}</td>
                        <td class="max-w-0 truncate"><button type="button" class="jr-row-link font-semibold" (click)="openLine(i)">{{ line['name'] || ('jr.unnamed' | t) }}</button></td>
                        <td class="text-right tabular-nums">{{ qtyOf(line) }}</td>
                        <td class="text-right tabular-nums">{{ line['max_unit_price'] || '—' }}</td>
                        <td class="text-right">
                          <button type="button" class="jr-icon-btn" [attr.aria-label]="'jr.removeLine' | t" (click)="removeLine(i)"><tt-icon name="x" [size]="14" /></button>
                        </td>
                      </tr>
                    } @empty {
                      <tr><td colspan="5" class="py-6 text-center text-muted">{{ 'jr.noLines' | t }}</td></tr>
                    }
                  </tbody>
                </table>
              </div>
            </section>
          }
        }
      </div>

      @if (problem()) { <p class="login-alert" role="alert"><tt-icon name="alert" [size]="16" />{{ 'jr.fixErrors' | t }}</p> }
      <footer class="jr-actions">
        @if (steps().length && stepIndex() > 0) {
          <button type="button" class="btn-ghost" (click)="goTo(stepIndex() - 1)">{{ 'common.back' | t }}</button>
        }
        <span class="flex-1"></span>
        <button type="button" class="btn-ghost" [disabled]="busy()" (click)="save(false)">{{ 'jr.saveDraft' | t }}</button>
        @if (steps().length && !onSummary()) {
          <button type="button" class="btn-dark" (click)="next()">{{ 'jr.next' | t }}</button>
        } @else {
          <button type="button" class="btn-dark" [disabled]="busy()" (click)="save(true)">{{ 'jr.submit' | t }}</button>
        }
      </footer>

      <tt-sheet [heading]="'jr.lineTitle' | t: { n: (lineIndex() ?? 0) + 1 }" icon="file" [wide]="true" [open]="lineIndex() !== null" (openChange)="$event || lineIndex.set(null)">
        @if (lineIndex() !== null) {
          <div class="jr-grid">
            @for (f of lineFields(); track f.key) {
              <tt-jr-field [field]="f" [schema]="s" prefix="ln" [value]="lines()[lineIndex()!][f.key]" (valueChange)="setLine(f.key, $event)" [error]="lineErrorOf(lineIndex()!, f.key)" [class.jr-wide]="wide(f)" />
            }
          </div>
        }
        <div sheet-actions class="flex justify-end border-t border-line px-5 py-3 sm:px-6"><button type="button" class="btn-dark" (click)="lineIndex.set(null)">{{ 'jr.done' | t }}</button></div>
      </tt-sheet>
    } @else if (loadError()) {
      <p class="login-alert" role="alert"><tt-icon name="alert" [size]="16" />{{ 'common.error' | t }}</p>
    }
  `,
})
export class JournalFormPage {
  private readonly api = inject(JournalApi);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly company = inject(CompanyState);
  protected readonly i18n = inject(I18n);
  protected readonly schema = signal<JrSchema | null>(null);
  protected readonly id = signal<number | null>(null);
  protected readonly values = signal<JrValues>({});
  protected readonly lines = signal<JrValues[]>([]);
  protected readonly errors = signal<JrErrors>({});
  protected readonly problem = signal(false);
  protected readonly loadError = signal(false);
  protected readonly busy = signal(false);
  protected readonly stepIndex = signal(0);
  protected readonly lineIndex = signal<number | null>(null);

  protected readonly requestFields = computed(() => this.schema()?.fields.filter((f) => f.scope === 'request') ?? []);
  protected readonly lineFields = computed(() => this.schema()?.fields.filter((f) => f.scope === 'line') ?? []);
  protected readonly steps = computed(() => [...new Set(this.requestFields().map((f) => f.step).filter((s): s is number => s !== null))].sort());
  protected readonly stepList = computed(() => [...this.steps(), 0]); // 0 = check your answers
  protected readonly onSummary = computed(() => this.steps().length > 0 && this.stepIndex() === this.steps().length);
  protected readonly visibleRequestFields = computed(() => {
    const steps = this.steps();
    if (!steps.length) return this.requestFields();
    const step = steps[this.stepIndex()];
    return this.requestFields().filter((f) => f.step === step);
  });

  constructor() {
    effect(() => {
      if (this.company.slug()) void this.load();
    });
  }

  private async load(): Promise<void> {
    try {
      const schema = await firstValueFrom(this.api.schema());
      const id = Number(this.route.snapshot.paramMap.get('id')) || null;
      this.id.set(id);
      if (id) {
        const r = await firstValueFrom(this.api.get(id));
        this.values.set({ ...r.fields });
        this.lines.set(r.lines.map((l) => ({ ...l })));
      } else {
        this.values.set(this.defaults(schema.fields.filter((f) => f.scope === 'request')));
        this.lines.set(schema.fields.some((f) => f.scope === 'line') ? [this.defaults(schema.fields.filter((f) => f.scope === 'line'))] : []);
      }
      this.schema.set(schema);
    } catch {
      this.loadError.set(true);
    }
  }

  private defaults(fields: JrField[]): JrValues {
    return Object.fromEntries(fields.filter((f) => f.default !== null && f.default !== undefined).map((f) => [f.key, structuredClone(f.default)]));
  }

  protected stepLabel(step: number): string {
    return step === 0 ? 'jr.checkAnswers' : `jr.step.${this.schema()?.profile_code}.${step}`;
  }

  protected wide(f: JrField): boolean {
    return f.tri_mode || ['longtext', 'multi'].includes(f.type) || f.key === 'title' || f.key === 'name';
  }

  protected parentOf(f: JrField): string | null {
    return f.key === 'models' ? ((this.values()['make'] as string) ?? null) : null;
  }

  protected set(key: string, v: unknown): void {
    this.values.update((x) => ({ ...x, [key]: v }));
    if (this.errors().request?.[key]) this.errors.update((e) => ({ ...e, request: { ...e.request, [key]: '' } }));
  }

  protected setLine(key: string, v: unknown): void {
    const i = this.lineIndex();
    if (i === null) return;
    this.lines.update((ls) => ls.map((l, n) => (n === i ? { ...l, [key]: v } : l)));
  }

  protected addLine(): void {
    this.lines.update((ls) => [...ls, this.defaults(this.lineFields())]);
    this.lineIndex.set(this.lines().length - 1);
  }

  protected removeLine(i: number): void {
    this.lines.update((ls) => ls.filter((_, n) => n !== i));
  }

  protected openLine(i: number): void {
    this.lineIndex.set(i);
  }

  protected qtyOf(line: JrValues): string {
    const run = line['size_run'];
    if (typeof run === 'string' && run.includes(':')) {
      return String(run.split(',').reduce((sum, part) => sum + (Number(part.split(':')[1]) || 0), 0));
    }
    const qty = Number(line['quantity'] ?? 0);
    const pack = Number(line['pack_size'] ?? 0);
    return pack && line['unit'] === 'BOX' ? `${qty} × ${pack} = ${qty * pack}` : String(line['quantity'] ?? '—');
  }

  protected lineError(key: string): string | null {
    const l = this.errors().lines;
    const v = l?.[key];
    return typeof v === 'string' ? v : null;
  }

  protected lineHasError(i: number): boolean {
    const v = this.errors().lines?.[String(i + 1)];
    return !!v && typeof v === 'object';
  }

  protected lineErrorOf(i: number, key: string): string | null {
    const v = this.errors().lines?.[String(i + 1)];
    return v && typeof v === 'object' ? (v[key] ?? null) : null;
  }

  protected filledField(f: JrField): boolean {
    return filled(this.values()[f.key]);
  }

  /** A value in plain words for "check your answers". */
  protected shown(f: JrField, v: unknown): string {
    const lang = this.i18n.lang();
    const label = (code: string) => optionLabel(this.schema(), f.dictionary, code, lang);
    if (f.tri_mode && v && typeof v === 'object') {
      const marks: Record<string, string> = { must: '✓', prefer: '☆', exclude: '✗' };
      return Object.entries(v as Record<string, string>).map(([c, m]) => `${marks[m] ?? ''} ${label(c)}`).join(' · ');
    }
    if (Array.isArray(v)) return v.map((c) => label(String(c))).join(', ');
    if (v && typeof v === 'object') {
      const r = v as { from?: unknown; to?: unknown };
      return `${r.from ?? '…'} – ${r.to ?? '…'}`;
    }
    if (typeof v === 'boolean') return this.i18n.t(v ? 'ind.on' : 'ind.off');
    return f.dictionary ? label(String(v)) : String(v);
  }

  /** The screen's required fields must be filled before the next step (the server checks everything again). */
  protected next(): void {
    const missing = this.visibleRequestFields().filter((f) => f.required && !filled(this.values()[f.key]));
    if (missing.length) {
      this.errors.set({ request: Object.fromEntries(missing.map((f) => [f.key, 'required'])) });
      return;
    }
    this.errors.set({});
    this.stepIndex.update((i) => i + 1);
  }

  protected goTo(i: number): void {
    if (i <= this.stepIndex()) this.stepIndex.set(i);
  }

  async save(submit: boolean): Promise<void> {
    this.busy.set(true);
    this.problem.set(false);
    try {
      const lines = this.lines();
      const saved = this.id()
        ? await firstValueFrom(this.api.update(this.id()!, this.values(), lines))
        : await firstValueFrom(this.api.create(this.values(), lines));
      this.id.set(saved.id);
      if (submit) await firstValueFrom(this.api.submit(saved.id));
      await this.router.navigate(['/c', this.company.slug(), 'journal', saved.id]);
    } catch (e) {
      const p = e as Problem & { errors?: JrErrors };
      this.errors.set(p.errors ?? {});
      this.problem.set(true);
      const first = this.steps().findIndex((st) => this.requestFields().some((f) => f.step === st && p.errors?.request?.[f.key]));
      if (first >= 0) this.stepIndex.set(first);
    } finally {
      this.busy.set(false);
    }
  }
}
