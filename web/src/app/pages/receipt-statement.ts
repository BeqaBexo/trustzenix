import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, effect, inject, input, signal, ViewEncapsulation } from '@angular/core';
import { Router, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { GelPipe } from '../core/format';
import { I18n, TPipe } from '../core/i18n';
import { Problem, ReceiptStatement } from '../core/models';
import { filterFrom, printAs, saveFile, signed, statementCsv } from '../core/receipts';
import { Icon } from '../ui/icon';
import { ReceiptDocument } from '../ui/receipt-document';
import { Wordmark } from '../ui/wordmark';
import { CompanyPath } from '../core/company';

/**
 * Receipts statement (ამონაწერი, ADR-0011): the receipts the filters match, with totals — one A4 PDF via the
 * browser, optionally followed by every receipt in full (each on its own page), or a CSV for accounting.
 */
@Component({
  styleUrl: './receipt-statement.css',
  encapsulation: ViewEncapsulation.None, // prefixed classes, shared with child markup
  selector: 'tt-receipt-statement',
  imports: [CompanyPath, DatePipe, RouterLink, TPipe, GelPipe, Icon, ReceiptDocument, Wordmark],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="no-print mb-4 flex flex-wrap items-center gap-2.5">
      <a [routerLink]="'/receipts' | cpath" [queryParams]="filter()" class="grid size-10 shrink-0 place-items-center rounded-full bg-white shadow-[var(--shadow-card)] hover:text-gold-dark" [attr.aria-label]="'receipt.back' | t">
        <tt-icon name="arrow" [size]="18" class="rotate-180" />
      </a>
      <label class="stmt-toggle">
        <input type="checkbox" [checked]="fullOn()" (change)="toggleFull()" />
        <span class="agent-track" aria-hidden="true"><span class="agent-knob"></span></span>
        {{ 'stmt.full' | t }}
      </label>
      <span class="flex-1"></span>
      <button type="button" class="btn-ghost !min-h-10" [disabled]="!st()" (click)="csv()"><tt-icon name="table" [size]="17" />CSV</button>
      <button type="button" class="btn-gold !min-h-10" [disabled]="!st()" (click)="pdf()"><tt-icon name="download" [size]="17" />{{ 'stmt.pdf' | t }}</button>
    </div>

    @if (error(); as e) {
      <p class="card max-w-xl p-5 text-[14px] text-danger" role="alert">{{ (e.code === 'statement_too_large' ? 'stmt.tooLarge' : 'stmt.loadError') | t }}</p>
    } @else if (st(); as s) {
      <article class="rdoc" [attr.aria-label]="'stmt.title' | t">
        <header class="rdoc-head">
          <div>
            <tt-wordmark tone="light" class="text-[20px]" />
            <p class="mt-0.5 text-[12px] text-muted">Agent Trust Layer</p>
          </div>
          <div class="text-right">
            <p class="rdoc-kind">{{ 'stmt.title' | t }}</p>
            <p class="mt-0.5 text-[12.5px] text-muted">{{ 'stmt.generated' | t }} {{ s.generated_at | date: 'dd.MM.yyyy HH:mm' : '+0400' }}</p>
          </div>
        </header>

        <div class="rdoc-meta">
          <div><span>{{ 'doc.payer' | t }}</span><b>{{ name(s.payer.name_ka, s.payer.name_en) }}</b></div>
          <div>
            <span>{{ 'stmt.period' | t }}</span>
            <b>{{ s.period.from ? (s.period.from | date: 'dd.MM.yyyy') : ('stmt.start' | t) }} — {{ s.period.to ? (s.period.to | date: 'dd.MM.yyyy') : ('stmt.today' | t) }}</b>
          </div>
          <div><span>{{ 'stmt.filtersUsed' | t }}</span><b>{{ filterText(s) }}</b></div>
        </div>

        <dl class="stmt-sum">
          <div><dt>{{ 'stmt.count' | t }}</dt><dd>{{ s.totals.count }}</dd></div>
          <div><dt>{{ 'stmt.charged' | t }}</dt><dd>{{ s.totals.charged | gel }} ₾</dd></div>
          <div><dt>{{ 'stmt.refunded' | t }}</dt><dd>{{ s.totals.refunded | gel }} ₾</dd></div>
          <div class="stmt-net"><dt>{{ 'stmt.net' | t }}</dt><dd>{{ s.totals.net | gel }} ₾</dd></div>
        </dl>

        <section class="rdoc-sec overflow-x-auto">
          <table class="rdoc-table stmt-table">
            <thead>
              <tr>
                <th>{{ 'stmt.date' | t }}</th>
                <th class="max-sm:hidden">№</th>
                <th>{{ 'stmt.desc' | t }}</th>
                <th class="max-sm:hidden">{{ 'doc.card' | t }}</th>
                <th class="text-right">{{ 'doc.sum' | t }}</th>
              </tr>
            </thead>
            <tbody>
              @for (i of s.items; track i.number) {
                <tr>
                  <td class="whitespace-nowrap">{{ i.operation_at | date: 'dd.MM.yy' : '+0400' }}<span class="block text-[11.5px] text-muted">{{ i.operation_at | date: 'HH:mm' : '+0400' }}</span></td>
                  <td class="mono whitespace-nowrap max-sm:hidden">{{ i.number }}</td>
                  <td>
                    <span class="block font-medium">{{ 'doc.kind.' + i.kind | t }}</span>
                    <span class="block text-[12px] text-muted">{{ describe(i) }}</span>
                    <span class="mono block text-[11.5px] text-muted sm:hidden">{{ i.number }}</span>
                  </td>
                  <td class="whitespace-nowrap max-sm:hidden">{{ i.card ?? '—' }}</td>
                  <td class="text-right font-semibold whitespace-nowrap" [class.text-ok]="i.sign > 0">{{ i.sign > 0 ? '+' : i.sign < 0 ? '−' : '' }}{{ i.amount | gel }}</td>
                </tr>
              } @empty {
                <tr><td colspan="5" class="text-muted">{{ 'stmt.noMatch' | t }}</td></tr>
              }
            </tbody>
          </table>
        </section>

        <footer class="rdoc-foot">
          <p>{{ 'stmt.integrity' | t }}</p>
          <p class="mt-2">{{ 'doc.legal' | t }}</p>
        </footer>
      </article>

      @for (v of s.documents; track v.document.number) {
        <div class="stmt-page mt-5"><tt-receipt-document [view]="v" /></div>
      }
    } @else {
      <p class="text-[14px] text-muted">{{ 'common.loading' | t }}</p>
    }
  `,
})
export class ReceiptStatementPage {
  private readonly api = inject(Api);
  private readonly i18n = inject(I18n);
  private readonly router = inject(Router);

  readonly kind = input<string>();
  readonly from = input<string>();
  readonly to = input<string>();
  readonly seller = input<string>();
  readonly card = input<string>();
  readonly full = input<string>();

  protected readonly filter = computed(() =>
    filterFrom({ kind: this.kind(), from: this.from(), to: this.to(), seller: this.seller(), card: this.card() }),
  );
  protected readonly fullOn = computed(() => this.full() === '1');
  protected readonly st = signal<ReceiptStatement | null>(null);
  protected readonly error = signal<Problem | null>(null);

  constructor() {
    effect(() => {
      const f = this.filter();
      const full = this.fullOn();
      this.st.set(null);
      this.error.set(null);
      firstValueFrom(this.api.statement(f, full)).then(
        (s) => this.st.set(s),
        (e: unknown) => this.error.set(e as Problem),
      );
    });
  }

  protected toggleFull(): void {
    void this.router.navigate([], { queryParams: { full: this.fullOn() ? null : 1 }, queryParamsHandling: 'merge', replaceUrl: true });
  }

  protected name(ka: string | null, en: string | null): string {
    return (this.i18n.lang() === 'ka' ? ka || en : en || ka) ?? '—';
  }

  protected describe(i: ReceiptStatement['items'][number]): string {
    if (i.kind === 'verification') return this.i18n.t('doc.purpose.verificationShort');
    const seller = i.seller ? this.name(i.seller.ka, i.seller.en) : '';
    const cats = i.categories.map((c) => this.i18n.t('cat.' + c)).join(', ');
    return [seller, cats].filter((x) => x && x !== '—').join(' · ');
  }

  protected filterText(s: ReceiptStatement): string {
    const t = (k: string) => this.i18n.t(k);
    const seller = s.filters.seller ? s.items.find((i) => i.seller?.id === s.filters.seller)?.seller : null;
    const parts = [
      s.filters.kind ? t('doc.filter.' + s.filters.kind) : '',
      s.filters.seller ? (seller ? this.name(seller.ka, seller.en) : s.filters.seller) : '',
      s.filters.card ?? '',
    ].filter(Boolean);
    return parts.length ? parts.join(' · ') : t('stmt.all');
  }

  private fileName(ext: string): string {
    const f = this.filter();
    return `TrustZenix-${this.i18n.t('stmt.file')}${f.from ? '-' + f.from : ''}${f.to ? '_' + f.to : ''}.${ext}`;
  }

  protected pdf(): void {
    printAs(this.fileName('pdf').replace(/\.pdf$/, ''));
  }

  protected csv(): void {
    const s = this.st();
    if (!s) return;
    const t = (k: string) => this.i18n.t(k);
    const head = [t('stmt.date'), '№', t('stmt.type'), t('stmt.desc'), t('doc.card'), `${t('doc.sum')} (GEL)`, 'SHA-256'];
    const text = statementCsv(s, head, (i) => [
      i.operation_at,
      i.number,
      t('doc.kind.' + i.kind),
      this.describe(i),
      i.card ?? '',
      signed(i).replace('−', '-'),
      i.hash,
    ]);
    saveFile(this.fileName('csv'), text);
  }
}
