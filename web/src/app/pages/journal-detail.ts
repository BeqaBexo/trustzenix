import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { CompanyPath, CompanyState } from '../core/company';
import { ContentTexts } from '../core/content';
import { gel, minorToGel } from '../core/format';
import { GuardApi, Tx, txTone } from '../core/guard';
import { I18n, TPipe } from '../core/i18n';
import { JournalApi, JrCandidate, JrEvent, JrField, JrRequest, JrSchema, filled, optionLabel } from '../core/journal';
import { Problem } from '../core/models';
import { AnalysisCard } from '../ui/analysis-card';
import { Icon } from '../ui/icon';
import { Sheet } from '../ui/sheet';

type Tab = 'candidates' | 'payments' | 'criteria' | 'lines' | 'timeline';

/**
 * One request (Journal spec §5.3 screen 3): status and actions on top; criteria with their ✓ ☆ ✗ marks, the
 * lines, and the timeline of journal events in tabs — so the page never scrolls. Candidates arrive in J4.
 */
@Component({
  selector: 'tt-journal-detail',
  imports: [DatePipe, FormsModule, RouterLink, TPipe, Icon, Sheet, CompanyPath, AnalysisCard],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (req(); as r) {
      <header class="jr-detail-head">
        <a class="jr-back" [routerLink]="'/journal' | cpath" [attr.aria-label]="'common.back' | t"><tt-icon name="arrow" [size]="16" class="rotate-180" /></a>
        <div class="min-w-0 flex-1">
          <p class="mono text-[12.5px] text-muted">{{ r.number }} · {{ 'jr.revision' | t: { n: r.revision } }}</p>
          <h1 class="jr-form-title truncate">{{ r.title }}</h1>
          <div class="mt-2 flex flex-wrap items-center gap-2">
            <span class="jr-status" [attr.data-s]="r.status">{{ ('jr.st.' + r.status) | t }}</span>
            <span class="jr-prio" [attr.data-p]="r.priority">{{ ('jr.prio.' + r.priority) | t }}</span>
            @if (r.budget) { <span class="ind-meta">{{ 'jr.budgetUpTo' | t: { v: r.budget + ' ' + (r.currency ?? '') } }}</span> }
            @if (r.watch_until) { <span class="ind-meta">{{ 'jr.searchUntil' | t: { d: (r.watch_until | date: 'dd.MM.yyyy') ?? '' } }}</span> }
            @if (r.need_by) { <span class="ind-meta">{{ 'jr.neededBy' | t: { d: (r.need_by | date: 'dd.MM.yyyy') ?? '' } }}</span> }
          </div>
        </div>
        <div class="flex shrink-0 flex-wrap gap-2">
          @if (r.status === 'DRAFT') {
            <a class="btn-ghost" [routerLink]="('/journal/' + r.id + '/edit') | cpath"><tt-icon name="edit" [size]="14" />{{ 'ind.edit' | t }}</a>
            <button type="button" class="btn-dark" [disabled]="busy()" (click)="submit()">{{ 'jr.submit' | t }}</button>
          }
          @if (r.next.includes('cancel')) {
            <button type="button" class="btn-ghost text-danger" (click)="cancelOpen.set(true)">{{ 'jr.cancel' | t }}</button>
          }
        </div>
      </header>
      @if (actionError(); as e) { <p class="login-alert mt-3" role="alert"><tt-icon name="alert" [size]="16" />{{ e | t }}</p> }
      @if (bought(); as b) {
        <p class="tx-result mt-3" role="status" [attr.data-s]="tone(b.status)">
          <tt-icon [name]="b.status === 0 ? 'check' : b.status === 313 ? 'alert' : 'clock'" [size]="16" />
          <span class="min-w-0 flex-1">{{ ('tx.result.' + b.status) | t: { amount: money(b.amount_minor), reason: b.reason ? (('tx.reason.' + b.reason) | t) : '' } }}</span>
          <a class="shrink-0 font-semibold underline" [routerLink]="('/transactions/' + b.id) | cpath">{{ 'tx.open' | t }}</a>
        </p>
      }

      <div class="tabs mt-5" role="tablist">
        @for (t of tabs(); track t) {
          <button type="button" role="tab" [class.tab-on]="tab() === t" [attr.aria-selected]="tab() === t" (click)="tab.set(t)">{{ ('jr.tab.' + t) | t }}</button>
        }
      </div>

      <section class="jr-tab-body">
        @switch (tab()) {
          @case ('candidates') {
            @if (!offered().length && !excluded().length) {
              <p class="text-[14px] text-muted">{{ (req()!.status === 'WATCHING' ? 'jr.cand.watching' : 'jr.cand.none') | t }}</p>
            }
            <ul class="jr-cands">
              @for (c of offered(); track c.id) {
                <li class="jr-cand" [attr.data-status]="c.status">
                  <div class="flex items-start justify-between gap-3">
                    <div class="min-w-0">
                      <p class="truncate font-semibold text-ink">{{ c.offer.title }}</p>
                      <p class="text-[12.5px] text-muted">{{ c.source }} · {{ c.external_ref }}@if (c.line_no) { · {{ 'jr.cand.line' | t: { n: c.line_no } }} }</p>
                    </div>
                    <div class="shrink-0 text-right">
                      <p class="font-display text-[18px] font-semibold tabular-nums">{{ price(c) }}</p>
                      <p class="jr-score"><span [style.width.%]="c.score"></span><b>{{ c.score }}</b></p>
                    </div>
                  </div>
                  <div class="mt-2 flex flex-wrap gap-1">
                    @if (okChecks(c).length) {
                      <span class="jr-chip jr-chip-static" data-mode="must" [title]="okTitle(c)">✓ {{ 'jr.cand.allOk' | t: { n: okChecks(c).length } }}</span>
                    }
                    @for (k of notableChecks(c); track k.field) {
                      <span class="jr-chip jr-chip-static" [attr.data-mode]="markMode(k.mark)" [title]="k.expected">{{ k.mark }} {{ fieldName(k.field) }}: {{ valueText(k.field, k.value) }}</span>
                    }
                  </div>
                  @if (c.analysis; as a) { <tt-analysis-card class="mt-2 block" [analysis]="a" /> }
                  <div class="mt-2.5 flex justify-end gap-2">
                    @if (c.status === 'NEW' || c.status === 'SELECTED') {
                      <button type="button" class="btn-ghost h-9 px-3" (click)="reject(c)">{{ 'jr.cand.reject' | t }}</button>
                      <button type="button" class="btn-dark h-9 px-3" (click)="buying.set(c)"><tt-icon name="cart" [size]="14" />{{ 'jr.cand.buy' | t }}</button>
                    } @else {
                      <span class="jr-status" [attr.data-s]="candTone(c.status)">{{ ('jr.cand.st.' + c.status) | t }}</span>
                    }
                  </div>
                </li>
              }
            </ul>
            @if (excluded().length) {
              <details class="ind-more mt-4">
                <summary><span>{{ 'jr.cand.excluded' | t: { n: excluded().length } }}</span><tt-icon name="chevron" [size]="16" class="ind-more-chevron text-muted" /></summary>
                <ul class="grid gap-1 px-5 pb-4 sm:px-6">
                  @for (c of excluded(); track c.id) {
                    <li class="flex items-center justify-between gap-3 border-b border-line/70 py-2 text-[13.5px] last:border-0">
                      <span class="min-w-0 truncate">{{ c.offer.title }} <span class="text-muted">· {{ c.external_ref }}</span></span>
                      <span class="shrink-0 text-danger">✗ {{ fieldName(c.reason ?? '') }}</span>
                    </li>
                  }
                </ul>
              </details>
            }
          }
          @case ('payments') {
            <ul class="grid gap-2">
              @for (x of txs(); track x.id) {
                <li>
                  <a class="tx-row" [routerLink]="('/transactions/' + x.id) | cpath">
                    <span class="min-w-0 flex-1 truncate font-semibold text-ink">{{ x.title }}@if (x.line_no) { <span class="font-normal text-muted"> · {{ 'jr.cand.line' | t: { n: x.line_no } }}</span> }</span>
                    <span class="tabular-nums">{{ money(x.amount_minor) }}</span>
                    <span class="jr-status" [attr.data-s]="tone(x.status)">{{ ('tx.st.' + x.status) | t }}</span>
                  </a>
                </li>
              }
            </ul>
          }
          @case ('criteria') {
            <dl class="jr-criteria">
              @for (f of requestFields(); track f.key) {
                @if (has(r.fields[f.key])) {
                  <div><dt>{{ f.label[i18n.lang()] }}</dt><dd>
                    @if (f.tri_mode) {
                      @for (pair of modes(r.fields[f.key]); track pair[0]) { <span class="jr-chip jr-chip-static" [attr.data-mode]="pair[1]">{{ mark(pair[1]) }} {{ label(f, pair[0]) }}</span> }
                    } @else { {{ shown(f, r.fields[f.key]) }} }
                  </dd></div>
                }
              }
            </dl>
          }
          @case ('lines') {
            <table class="jr-table jr-table-compact">
              <thead><tr><th>#</th><th>{{ 'jr.col.name' | t }}</th><th class="text-right">{{ 'jr.col.qty' | t }}</th><th class="text-right">{{ 'jr.col.maxPrice' | t }}</th></tr></thead>
              <tbody>
                @for (l of r.lines; track $index; let i = $index) {
                  <tr><td class="text-muted">{{ i + 1 }}</td><td class="font-semibold">{{ l['name'] }}</td><td class="text-right tabular-nums">{{ l['size_run'] || l['quantity'] || '—' }}</td><td class="text-right tabular-nums">{{ l['max_unit_price'] || '—' }}</td></tr>
                }
              </tbody>
            </table>
          }
          @case ('timeline') {
            <ol class="jr-timeline">
              @for (e of events(); track $index) {
                <li>
                  <span class="jr-tl-dot" [attr.data-actor]="e.actor_type" aria-hidden="true"></span>
                  <div class="min-w-0">
                    <p class="text-[14px] text-ink">{{ eventText(e) }}</p>
                    <p class="text-[12.5px] text-muted">{{ ('jr.actor.' + e.actor_type) | t }} · {{ e.ts | date: 'dd.MM.yyyy HH:mm' }}</p>
                  </div>
                </li>
              }
            </ol>
          }
        }
      </section>

      <tt-sheet [heading]="'jr.buy.title' | t" icon="cart" [open]="buying() !== null" (openChange)="$event || buying.set(null)">
        @if (buying(); as c) {
          <p class="font-semibold text-ink">{{ c.offer.title }}</p>
          <p class="text-[13px] text-muted">{{ c.source }} · {{ c.external_ref }}@if (c.line_no) { · {{ 'jr.cand.line' | t: { n: c.line_no } }} }</p>
          <p class="mt-3 font-display text-[22px] font-semibold tabular-nums">{{ price(c) }} <span class="text-[13px] font-normal text-muted">{{ 'jr.buy.perUnit' | t }}</span></p>
          <p class="mt-3 text-[13.5px] text-muted">{{ 'jr.buy.how' | t }}</p>
        }
        <div sheet-actions class="flex justify-end gap-2 border-t border-line px-5 py-3 sm:px-6">
          <button type="button" class="btn-ghost" (click)="buying.set(null)">{{ 'common.back' | t }}</button>
          <button type="button" class="btn-dark" [disabled]="busy()" (click)="buy()">{{ 'jr.buy.go' | t }}</button>
        </div>
      </tt-sheet>

      <tt-sheet [heading]="'jr.cancelTitle' | t" icon="alert" [(open)]="cancelOpen">
        <label class="jr-label" for="jr-reason">{{ 'jr.cancelReason' | t }}</label>
        <textarea id="jr-reason" class="input mt-1.5 min-h-20 py-2.5" maxlength="300" [(ngModel)]="reason"></textarea>
        <div sheet-actions class="flex justify-end gap-2 border-t border-line px-5 py-3 sm:px-6">
          <button type="button" class="btn-ghost" (click)="cancelOpen.set(false)">{{ 'common.back' | t }}</button>
          <button type="button" class="btn-dark" [disabled]="busy()" (click)="cancel()">{{ 'jr.cancel' | t }}</button>
        </div>
      </tt-sheet>
    } @else if (loadError()) {
      <p class="login-alert" role="alert"><tt-icon name="alert" [size]="16" />{{ 'common.error' | t }}</p>
    }
  `,
})
export class JournalDetailPage {
  private readonly api = inject(JournalApi);
  private readonly guard = inject(GuardApi);
  private readonly route = inject(ActivatedRoute);
  private readonly company = inject(CompanyState);
  protected readonly i18n = inject(I18n);
  private readonly content = inject(ContentTexts);
  protected readonly req = signal<JrRequest | null>(null);
  protected readonly schema = signal<JrSchema | null>(null);
  protected readonly events = signal<JrEvent[]>([]);
  protected readonly tab = signal<Tab>('criteria');
  protected readonly candidates = signal<JrCandidate[]>([]);
  protected readonly offered = computed(() => this.candidates().filter((c) => c.status !== 'EXCLUDED'));
  protected readonly excluded = computed(() => this.candidates().filter((c) => c.status === 'EXCLUDED'));
  protected readonly busy = signal(false);
  protected readonly loadError = signal(false);
  protected readonly actionError = signal<string | null>(null);
  protected readonly cancelOpen = signal(false);
  protected readonly buying = signal<JrCandidate | null>(null);
  protected readonly bought = signal<Tx | null>(null);
  protected readonly txs = signal<Tx[]>([]);
  protected reason = '';

  protected readonly requestFields = computed(() => this.schema()?.fields.filter((f) => f.scope === 'request') ?? []);
  protected readonly tabs = computed<Tab[]>(() => {
    const base: Tab[] = this.req()?.lines.length ? ['criteria', 'lines', 'timeline'] : ['criteria', 'timeline'];
    if (this.req()?.status === 'DRAFT') return base;
    return this.txs().length ? ['candidates', 'payments', ...base] : ['candidates', ...base];
  });

  constructor() {
    effect(() => {
      if (this.company.slug()) void this.load();
    });
  }

  private async load(): Promise<void> {
    try {
      const id = Number(this.route.snapshot.paramMap.get('id'));
      const [req, schema, events] = await Promise.all([
        firstValueFrom(this.api.get(id)),
        firstValueFrom(this.api.schema()),
        firstValueFrom(this.api.events(id)),
      ]);
      this.req.set(req);
      this.schema.set(schema);
      this.events.set(events.items.slice().reverse());
      if (req.status !== 'DRAFT') {
        if (!this.content.t('an.title')) this.content.merge((await firstValueFrom(this.api.content())).texts);
        this.candidates.set((await firstValueFrom(this.api.candidates(id))).items);
        this.txs.set((await firstValueFrom(this.guard.list({ request_id: id }))).items);
        this.tab.set('candidates');
      }
    } catch {
      this.loadError.set(true);
    }
  }

  protected has(v: unknown): boolean {
    return filled(v);
  }

  protected modes(v: unknown): [string, string][] {
    return Object.entries((v as Record<string, string>) ?? {});
  }

  protected mark(mode: string): string {
    return ({ must: '✓', prefer: '☆', exclude: '✗' } as Record<string, string>)[mode] ?? '';
  }

  protected label(f: JrField, code: string): string {
    return optionLabel(this.schema(), f.dictionary, code, this.i18n.lang());
  }

  protected shown(f: JrField, v: unknown): string {
    if (Array.isArray(v)) return v.map((c) => this.label(f, String(c))).join(', ');
    if (v && typeof v === 'object') {
      const r = v as { from?: unknown; to?: unknown };
      return `${r.from ?? '…'} – ${r.to ?? '…'}`;
    }
    if (typeof v === 'boolean') return this.i18n.t(v ? 'ind.on' : 'ind.off');
    return f.dictionary ? this.label(f, String(v)) : String(v);
  }

  protected eventText(e: JrEvent): string {
    const d = e.data ?? {};
    const params: Record<string, string> = Object.fromEntries(Object.entries(d).map(([k, v]) => [k, String(v ?? '')]));
    params['n'] = String(d['revision'] ?? d['line'] ?? '');
    params['fields'] = Array.isArray(d['fields']) ? (d['fields'] as string[]).map((k) => this.fieldName(k)).join(', ') : '';
    return this.i18n.t(e.text_key, params);
  }

  protected price(c: JrCandidate): string {
    const v = (c.offer.price_minor / 100).toLocaleString('en-US', { maximumFractionDigits: 2 }).replace(/,/g, '\u202f');
    return c.offer.currency === 'USD' ? `$${v}` : `${v} ${c.offer.currency === 'GEL' ? '₾' : c.offer.currency}`;
  }

  protected okChecks(c: JrCandidate) {
    return c.checks.filter((k) => k.mark === '✓');
  }

  protected notableChecks(c: JrCandidate) {
    return c.checks.filter((k) => k.mark !== '✓');
  }

  protected okTitle(c: JrCandidate): string {
    return this.okChecks(c).map((k) => `${this.fieldName(k.field)}: ${this.valueText(k.field, k.value)}`).join(' · ');
  }

  /** Offer values are dictionary codes: show their names in the current language. */
  protected valueText(field: string, value: string): string {
    const f = this.schema()?.fields.find((x) => x.key === field);
    if (!f?.dictionary) return value;
    return value.split(', ').map((code) => optionLabel(this.schema(), f.dictionary, code, this.i18n.lang())).join(', ');
  }

  protected markMode(mark: string): string | null {
    return ({ '✓': 'must', '☆': 'prefer', '✗': 'exclude' } as Record<string, string>)[mark] ?? null;
  }

  /** The person asks; the Guard decides (ADR-0024): paid, waiting for approval or the limit, or cancelled. */
  protected async buy(): Promise<void> {
    const c = this.buying();
    if (!c) return;
    this.busy.set(true);
    this.actionError.set(null);
    try {
      this.bought.set(await firstValueFrom(this.guard.buy(c.id)));
      this.buying.set(null);
      this.req.set(await firstValueFrom(this.api.get(this.req()!.id)));
      await this.reloadCandidates();
    } catch (e) {
      const code = (e as Problem).code;
      const known = ['no_payment_card', 'not_buyable', 'already_bought', 'fx_unavailable'];
      this.actionError.set(known.includes(code) ? 'tx.err.' + code : 'common.error');
      this.buying.set(null);
    } finally {
      this.busy.set(false);
    }
  }

  protected money(minor: string): string {
    return `${gel(minorToGel(Number(minor)))} ₾`;
  }

  protected tone(status: number): string {
    return txTone(status);
  }

  protected candTone(status: string): string {
    return ({ BOUGHT: 'FULFILLED', BUYING: 'PURCHASING', SELECTED: 'CANDIDATES_READY' } as Record<string, string>)[status] ?? 'CANCELLED';
  }

  protected async reject(c: JrCandidate): Promise<void> {
    await firstValueFrom(this.api.reject(c.id, ''));
    await this.reloadCandidates();
  }

  private async reloadCandidates(): Promise<void> {
    const id = this.req()!.id;
    this.candidates.set((await firstValueFrom(this.api.candidates(id))).items);
    this.txs.set((await firstValueFrom(this.guard.list({ request_id: id }))).items);
    this.events.set((await firstValueFrom(this.api.events(id))).items.slice().reverse());
  }

  protected fieldName(key: string): string {
    return this.schema()?.fields.find((f) => f.key === key)?.label[this.i18n.lang()] ?? key;
  }

  async submit(): Promise<void> {
    await this.act(() => firstValueFrom(this.api.submit(this.req()!.id)));
  }

  async cancel(): Promise<void> {
    await this.act(() => firstValueFrom(this.api.cancel(this.req()!.id, this.reason)));
    this.cancelOpen.set(false);
  }

  private async act(call: () => Promise<JrRequest>): Promise<void> {
    this.busy.set(true);
    this.actionError.set(null);
    try {
      this.req.set(await call());
      this.events.set((await firstValueFrom(this.api.events(this.req()!.id))).items.slice().reverse());
    } catch (e) {
      this.actionError.set((e as Problem).code === 'invalid' ? 'jr.fixErrors' : 'common.error');
    } finally {
      this.busy.set(false);
    }
  }
}
