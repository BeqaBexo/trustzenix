import { HttpClient } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, computed, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { CompanyPath, CompanyState } from '../core/company';
import { I18n, TPipe } from '../core/i18n';
import { JournalApi, JrField, JrSchema, JrValues } from '../core/journal';
import { Icon } from '../ui/icon';
import { JrFieldView } from '../ui/jr-field';
import { Pager, slicePage } from '../ui/pager';
import { Sheet } from '../ui/sheet';

interface Batch {
  id: number;
  file_name: string;
  status: string;
  headers: string[];
  mapping: Record<string, string | null>;
  rows_total: number;
  rows_valid: number;
  rows_skipped: number;
}
interface Row {
  row_no: number;
  raw: Record<string, unknown>;
  values: JrValues;
  errors: Record<string, string>;
  fixes: Record<string, unknown>;
}

const STEPS = ['upload', 'columns', 'check', 'confirm'] as const;
const PAGE = 7;

/**
 * Excel / CSV import (Journal spec §10): upload → columns (matched by name and synonyms, remembered once
 * confirmed) → check and fix cell by cell, with proposed corrections → confirm. One screen per step.
 */
@Component({
  selector: 'tt-journal-import',
  imports: [FormsModule, RouterLink, TPipe, Icon, JrFieldView, Pager, Sheet, CompanyPath],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'jr-form-page' },
  template: `
    <header class="jr-form-head">
      <a class="jr-back" [routerLink]="'/journal' | cpath" [attr.aria-label]="'common.back' | t"><tt-icon name="arrow" [size]="16" class="rotate-180" /></a>
      <h1 class="jr-form-title">{{ 'im.title' | t }}</h1>
      <ol class="jr-steps">
        @for (st of steps; track st; let i = $index) {
          <li [class.jr-step-on]="i === step()" [class.jr-step-done]="i < step()"><button type="button" [disabled]="i > step() || !batch()" (click)="step.set(i)"><span class="jr-step-n">{{ i + 1 }}</span><span class="hidden lg:inline">{{ ('im.step.' + st) | t }}</span></button></li>
        }
      </ol>
    </header>

    <div class="jr-form-body">
      @switch (steps[step()]) {
        @case ('upload') {
          <label class="im-drop" [class.im-drop-on]="dragging()" (dragover)="$event.preventDefault(); dragging.set(true)" (dragleave)="dragging.set(false)" (drop)="drop($event)">
            <tt-icon name="download" [size]="28" class="rotate-180 text-gold-dark" />
            <span class="font-semibold text-ink">{{ 'im.drop' | t }}</span>
            <span class="text-[13px] text-muted">{{ 'im.limits' | t }}</span>
            <input type="file" class="sr-only" accept=".xlsx,.csv" (change)="pick($event)" />
          </label>
          <div class="mt-4 flex flex-wrap items-center justify-between gap-3">
            <p class="text-[13.5px] text-muted">{{ 'im.templateHint' | t }}</p>
            <button type="button" class="btn-ghost" (click)="downloadTemplate()"><tt-icon name="download" [size]="15" />{{ 'im.template' | t }}</button>
          </div>
          @if (duplicate()) { <p class="login-alert mt-4" role="status"><tt-icon name="alert" [size]="16" />{{ 'im.duplicate' | t }}</p> }
        }
        @case ('columns') {
          <p class="text-[13.5px] text-muted">{{ 'im.columnsHint' | t }}</p>
          <div class="jr-lines-scroll mt-3 max-h-[52vh]">
            <table class="jr-table jr-table-compact">
              <thead><tr><th>{{ 'im.col.file' | t }}</th><th>{{ 'im.col.field' | t }}</th><th>{{ 'im.col.sample' | t }}</th></tr></thead>
              <tbody>
                @for (h of headers(); track h) {
                  <tr>
                    <td class="font-semibold">{{ h }}</td>
                    <td>
                      <select class="input h-9 py-0 text-[13px]" [ngModel]="mapping()[h] ?? ''" (ngModelChange)="setTarget(h, $event)" [attr.aria-label]="h">
                        <option value="">{{ 'im.skipColumn' | t }}</option>
                        @for (t of targets(); track t.value) { <option [value]="t.value">{{ t.label }}</option> }
                      </select>
                    </td>
                    <td class="max-w-0 truncate text-[13px] text-muted">{{ sample(h) }}</td>
                  </tr>
                }
              </tbody>
            </table>
          </div>
        }
        @case ('check') {
          <div class="flex flex-wrap items-center justify-between gap-3">
            <p class="text-[14px]"><b>{{ 'im.valid' | t: { ok: batch()!.rows_valid, total: batch()!.rows_total } }}</b></p>
            <label class="ob-check"><input type="checkbox" class="size-4 accent-gold" [ngModel]="onlyErrors()" (ngModelChange)="onlyErrors.set($event); page.set(1)" /><span>{{ 'im.onlyErrors' | t }}</span></label>
          </div>
          <div class="jr-table-wrap mt-3">
            <table class="jr-table jr-table-compact">
              <thead><tr><th class="w-16">#</th><th>{{ 'im.col.summary' | t }}</th><th>{{ 'im.col.problems' | t }}</th><th class="w-28"></th></tr></thead>
              <tbody>
                @for (r of shownRows(); track r.row_no) {
                  <tr [class.jr-row-bad]="hasErrors(r)">
                    <td class="text-muted tabular-nums">{{ r.row_no }}</td>
                    <td class="max-w-0 truncate font-semibold">{{ summary(r) }}</td>
                    <td class="max-w-0 truncate text-[13px]">
                      @if (hasErrors(r)) { <span class="text-danger">{{ problems(r) }}</span> } @else { <span class="text-ok">✓ {{ 'im.ok' | t }}</span> }
                    </td>
                    <td class="text-right">@if (hasErrors(r)) { <button type="button" class="ind-edit !mr-0" (click)="openRow(r)">{{ 'im.fix' | t }}</button> }</td>
                  </tr>
                }
              </tbody>
            </table>
          </div>
          <tt-pager [total]="filteredRows().length" [size]="size" [(page)]="page" />
        }
        @case ('confirm') {
          <p class="text-[15px]">{{ 'im.confirmLine' | t: { ok: batch()!.rows_valid, bad: batch()!.rows_total - batch()!.rows_valid } }}</p>
          @if (headerFields().length && schema(); as s) {
            <h2 class="ind-h mt-5">{{ 'im.requestHeader' | t }}</h2>
            <div class="jr-grid mt-3">
              @for (f of headerFields(); track f.key) {
                <tt-jr-field [field]="f" [schema]="s" prefix="im" [value]="header()[f.key]" (valueChange)="setHeader(f.key, $event)" [error]="headerErrors()[f.key] ?? null" [class.jr-wide]="f.key === 'title'" />
              }
            </div>
          }
          <label class="ob-check mt-5"><input type="checkbox" class="size-4 accent-gold" [(ngModel)]="submitNow" /><span>{{ 'im.submitNow' | t }}</span></label>
        }
      }
      @if (error(); as e) { <p class="login-alert mt-4" role="alert"><tt-icon name="alert" [size]="16" />{{ e | t }}</p> }
    </div>

    <footer class="jr-actions">
      @if (step() > 0) { <button type="button" class="btn-ghost" (click)="step.set(step() - 1)">{{ 'common.back' | t }}</button> }
      <span class="flex-1"></span>
      @switch (steps[step()]) {
        @case ('columns') { <button type="button" class="btn-dark" [disabled]="busy()" (click)="saveMapping()">{{ 'jr.next' | t }}</button> }
        @case ('check') { <button type="button" class="btn-dark" [disabled]="!batch()?.rows_valid" (click)="step.set(3)">{{ 'jr.next' | t }}</button> }
        @case ('confirm') { <button type="button" class="btn-dark" [disabled]="busy()" (click)="commit()">{{ 'im.commit' | t: { n: batch()?.rows_valid ?? 0 } }}</button> }
      }
    </footer>

    <tt-sheet [heading]="'im.fixRow' | t: { n: editing()?.row_no ?? '' }" icon="edit" [wide]="true" [open]="!!editing()" (openChange)="$event || editing.set(null)">
      @if (editing(); as r) {
        @if (schema(); as s) {
          <div class="jr-grid">
            @for (f of errorFields(r); track f.key) {
              <div class="jr-wide">
                <tt-jr-field [field]="f" [schema]="s" prefix="fx" [value]="edits()[f.key] ?? r.values[f.key]" (valueChange)="setEdit(f.key, $event)" [error]="r.errors[f.key]" />
                @if (r.fixes[f.key] !== undefined) {
                  <button type="button" class="ind-link mt-1.5" (click)="setEdit(f.key, r.fixes[f.key])">{{ 'im.useFix' | t: { v: fixText(r.fixes[f.key]) } }}</button>
                }
              </div>
            }
          </div>
        }
      }
      <div sheet-actions class="flex justify-end gap-2 border-t border-line px-5 py-3 sm:px-6"><button type="button" class="btn-dark" [disabled]="busy()" (click)="saveFix()">{{ 'ind.save' | t }}</button></div>
    </tt-sheet>
  `,
})
export class JournalImportPage {
  private readonly http = inject(HttpClient);
  private readonly api = inject(JournalApi);
  private readonly router = inject(Router);
  private readonly company = inject(CompanyState);
  protected readonly i18n = inject(I18n);
  protected readonly steps = STEPS;
  protected readonly size = PAGE;
  protected readonly step = signal(0);
  protected readonly schema = signal<JrSchema | null>(null);
  protected readonly batch = signal<Batch | null>(null);
  protected readonly preview = signal<Record<string, unknown>[]>([]);
  protected readonly rows = signal<Row[]>([]);
  protected readonly mapping = signal<Record<string, string | null>>({});
  protected readonly onlyErrors = signal(true);
  protected readonly page = signal(1);
  protected readonly duplicate = signal(false);
  protected readonly dragging = signal(false);
  protected readonly busy = signal(false);
  protected readonly error = signal<string | null>(null);
  protected readonly editing = signal<Row | null>(null);
  protected readonly edits = signal<JrValues>({});
  protected readonly header = signal<JrValues>({});
  protected readonly headerErrors = signal<Record<string, string>>({});
  protected submitNow = true;

  protected readonly headers = computed(() => (this.batch()?.headers ?? []).filter(Boolean));
  protected readonly scope = computed(() => (this.schema()?.fields.some((f) => f.scope === 'line') ? 'line' : 'request'));
  protected readonly headerFields = computed(() => (this.scope() === 'line' ? (this.schema()?.fields.filter((f) => f.scope === 'request') ?? []) : []));
  protected readonly targets = computed(() => {
    const lang = this.i18n.lang();
    const out: { value: string; label: string }[] = [];
    for (const f of this.schema()?.fields.filter((x) => x.scope === this.scope()) ?? []) {
      if (f.tri_mode) for (const m of ['must', 'prefer', 'exclude']) out.push({ value: `${f.key}:${m}`, label: `${f.label[lang]} — ${this.i18n.t('jr.mode.' + m)}` });
      else out.push({ value: f.key, label: f.label[lang] });
    }
    return out;
  });
  protected readonly filteredRows = computed(() => (this.onlyErrors() ? this.rows().filter((r) => this.hasErrors(r)) : this.rows()));
  protected readonly shownRows = computed(() => slicePage(this.filteredRows(), this.page(), PAGE));

  constructor() {
    effect(() => {
      if (this.company.slug()) void firstValueFrom(this.api.schema()).then((s) => {
        this.schema.set(s);
        this.header.set(Object.fromEntries(s.fields.filter((f) => f.scope === 'request' && f.default !== null).map((f) => [f.key, f.default])));
      });
    });
  }

  protected async downloadTemplate(): Promise<void> {
    const blob = await firstValueFrom(this.http.get('/api/imports/template', { params: { lang: this.i18n.lang() }, responseType: 'blob' }));
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `TrustZenix-${this.schema()?.profile_code ?? 'journal'}-template.xlsx`;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  protected drop(e: DragEvent): void {
    e.preventDefault();
    this.dragging.set(false);
    const file = e.dataTransfer?.files?.[0];
    if (file) void this.upload(file);
  }

  protected pick(e: Event): void {
    const file = (e.target as HTMLInputElement).files?.[0];
    if (file) void this.upload(file);
  }

  private async upload(file: File): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    try {
      const form = new FormData();
      form.append('file', file);
      const r = await firstValueFrom(this.http.post<{ batch: Batch; duplicate_of: number | null; preview: Record<string, unknown>[] }>('/api/imports', form));
      this.batch.set(r.batch);
      this.mapping.set({ ...r.batch.mapping });
      this.preview.set(r.preview);
      this.duplicate.set(!!r.duplicate_of);
      this.step.set(1);
    } catch (e) {
      this.error.set(this.problem(e));
    } finally {
      this.busy.set(false);
    }
  }

  private problem(e: unknown): string {
    const code = (e as { error?: { code?: string } }).error?.code ?? 'generic';
    return this.i18n.has('im.err.' + code) ? 'im.err.' + code : 'common.error';
  }

  protected sample(h: string): string {
    return this.preview().map((r) => String(r[h] ?? '')).filter(Boolean).slice(0, 3).join(' · ');
  }

  protected setTarget(h: string, v: string): void {
    this.mapping.update((m) => ({ ...m, [h]: v || null }));
  }

  protected async saveMapping(): Promise<void> {
    await this.call(async () => {
      const r = await firstValueFrom(this.http.put<{ batch: Batch }>(`/api/imports/${this.batch()!.id}/mapping`, { mapping: this.mapping() }));
      this.batch.set(r.batch);
      await this.loadRows();
      this.step.set(2);
    });
  }

  private async loadRows(): Promise<void> {
    const r = await firstValueFrom(this.http.get<{ batch: Batch; rows: Row[] }>(`/api/imports/${this.batch()!.id}`));
    this.batch.set(r.batch);
    this.rows.set(r.rows);
  }

  protected hasErrors(r: Row): boolean {
    return Object.keys(r.errors).length > 0;
  }

  protected summary(r: Row): string {
    const v = r.values;
    return String(v['name'] ?? v['title'] ?? Object.values(r.raw).find(Boolean) ?? '—');
  }

  protected problems(r: Row): string {
    const lang = this.i18n.lang();
    return Object.entries(r.errors)
      .map(([k, code]) => `${this.schema()?.fields.find((f) => f.key === k)?.label[lang] ?? k}: ${this.i18n.t('jr.err.' + code)}`)
      .join(' · ');
  }

  protected errorFields(r: Row): JrField[] {
    return this.schema()?.fields.filter((f) => f.scope === this.scope() && r.errors[f.key]) ?? [];
  }

  protected openRow(r: Row): void {
    this.edits.set({});
    this.editing.set(r);
  }

  protected setEdit(key: string, v: unknown): void {
    this.edits.update((e) => ({ ...e, [key]: v }));
  }

  protected fixText(v: unknown): string {
    return typeof v === 'object' && v ? Object.keys(v as object).join(', ') : String(v);
  }

  protected async saveFix(): Promise<void> {
    await this.call(async () => {
      await firstValueFrom(this.http.patch(`/api/imports/${this.batch()!.id}/rows/${this.editing()!.row_no}`, { edits: this.edits() }));
      this.editing.set(null);
      await this.loadRows();
    });
  }

  protected setHeader(key: string, v: unknown): void {
    this.header.update((h) => ({ ...h, [key]: v }));
  }

  protected async commit(): Promise<void> {
    await this.call(async () => {
      const r = await firstValueFrom(this.http.post<{ request_ids: number[] }>(`/api/imports/${this.batch()!.id}/commit`, { fields: this.header(), submit: this.submitNow }));
      const ids = r.request_ids;
      await this.router.navigate(ids.length === 1 ? ['/c', this.company.slug(), 'journal', ids[0]] : ['/c', this.company.slug(), 'journal']);
    });
  }

  private async call(fn: () => Promise<void>): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    try {
      await fn();
    } catch (e) {
      const p = e as { error?: { errors?: { request?: Record<string, string> } } };
      this.headerErrors.set(p.error?.errors?.request ?? {});
      this.error.set(this.problem(e));
    } finally {
      this.busy.set(false);
    }
  }
}
