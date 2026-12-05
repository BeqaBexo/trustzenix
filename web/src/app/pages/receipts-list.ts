import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, effect, inject, input, signal } from '@angular/core';
import { Router, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { GelPipe } from '../core/format';
import { I18n, TPipe } from '../core/i18n';
import { Problem, ReceiptFilter, ReceiptKind, ReceiptList, ReceiptSummary, ReceiptView } from '../core/models';
import { RECEIPT_KINDS, filterFrom } from '../core/receipts';
import { Icon } from '../ui/icon';
import { ReceiptDocument } from '../ui/receipt-document';
import { Pager, slicePage } from '../ui/pager';
import { Sheet } from '../ui/sheet';
import { CompanyPath } from '../core/company';

/**
 * Screen 3 · Receipts (ADR-0011): every receipt, filtered by type, period, seller and card. The filters live in
 * the URL, so a filtered view can be bookmarked and the statement (ამონაწერი) prints exactly what is shown.
 */
@Component({
  selector: 'tt-receipts-list',
  imports: [CompanyPath, DatePipe, RouterLink, TPipe, GelPipe, Icon, Pager, Sheet, ReceiptDocument],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <header class="ph">
      <div class="ph-text">
        <h1 class="ph-title">{{ 'receipt.list' | t }}</h1>
        <p class="ph-lead">{{ 'receipt.listLead' | t }}</p>
      </div>
      <div class="ph-actions">
        <a class="btn-ghost" [routerLink]="'/receipts/statement' | cpath" [queryParams]="filter()"><tt-icon name="statement" [size]="17" />{{ 'stmt.open' | t }}</a>
      </div>
    </header>

    <!-- Totals for the filtered set: three numbers, one quiet band -->
    @if (data()?.totals; as tot) {
      <dl class="sumbar" aria-live="polite">
        <div><dt>{{ (active() ? 'receipt.kpi.filtered' : 'stmt.net') | t }}</dt><dd>{{ tot.net | gel }} <small>₾</small></dd></div>
        <div><dt>{{ 'stmt.refunded' | t }}</dt><dd class="text-ok">{{ tot.refunded | gel }} <small>₾</small></dd></div>
        <div><dt>{{ 'stmt.count' | t }}</dt><dd>{{ tot.count }}</dd></div>
      </dl>
    }

    <!-- Type as tabs; period, seller and card behind one "Filter" button -->
    <div class="mb-4 flex flex-wrap items-center gap-2.5">
      <div class="tabs !mb-0" role="group" [attr.aria-label]="'stmt.type' | t">
        <button type="button" [class.tab-on]="!filter().kind" [attr.aria-pressed]="!filter().kind" (click)="set({ kind: undefined })">{{ 'doc.filter.all' | t }}</button>
        @for (k of kinds; track k) {
          <button type="button" [class.tab-on]="filter().kind === k" [attr.aria-pressed]="filter().kind === k" (click)="set({ kind: k })">{{ 'doc.filter.' + k | t }}</button>
        }
      </div>
      <button type="button" class="filter-chip inline-flex items-center gap-2" [class.filter-on]="extra() > 0" (click)="filtersOpen.set(true)">
        <tt-icon name="table" [size]="15" />{{ 'stmt.filters' | t }}@if (extra() > 0) { <span>· {{ extra() }}</span> }
      </button>
      @if (active()) {
        <button type="button" class="inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-[13px] font-semibold text-gold-dark hover:bg-gold-soft" (click)="reset()">
          <tt-icon name="x" [size]="14" />{{ 'stmt.reset' | t }}
        </button>
      }
    </div>

    <tt-sheet [heading]="'stmt.filters' | t" icon="table" [(open)]="filtersOpen">
      <div class="grid gap-3 sm:grid-cols-2">
        <label class="rf-field"><span>{{ 'stmt.from' | t }}</span><input type="date" [value]="filter().from ?? ''" [max]="filter().to ?? ''" (change)="set({ from: val($event) })" /></label>
        <label class="rf-field"><span>{{ 'stmt.to' | t }}</span><input type="date" [value]="filter().to ?? ''" [min]="filter().from ?? ''" (change)="set({ to: val($event) })" /></label>
        <label class="rf-field">
          <span>{{ 'stmt.seller' | t }}</span>
          <select (change)="set({ seller: val($event) })">
            <option value="" [selected]="!filter().seller">{{ 'stmt.any' | t }}</option>
            @for (s of data()?.facets?.sellers ?? []; track s.id) { <option [value]="s.id" [selected]="filter().seller === s.id">{{ name(s.ka, s.en) }}</option> }
          </select>
        </label>
        <label class="rf-field">
          <span>{{ 'stmt.card' | t }}</span>
          <select (change)="set({ card: val($event) })">
            <option value="" [selected]="!filter().card">{{ 'stmt.any' | t }}</option>
            @for (c of data()?.facets?.cards ?? []; track c) { <option [value]="c" [selected]="filter().card === c">{{ c }}</option> }
          </select>
        </label>
      </div>
      <button type="button" class="btn-gold mt-5 w-full" (click)="filtersOpen.set(false)">{{ 'stmt.show' | t: { n: data()?.totals?.count ?? 0 } }}</button>
    </tt-sheet>

    <!-- One receipt, on top of the list: click outside or Esc to return to the same place -->
    <tt-sheet [heading]="opened() ? ('doc.kind.' + opened()!.document.kind | t) + ' № ' + opened()!.document.number : ('common.loading' | t)" icon="receipt" [xl]="true" [open]="viewing() !== null" (openChange)="$event || close()">
      @if (opened(); as v) {
        <tt-receipt-document [view]="v" />
      } @else if (viewError()) {
        <p class="callout" data-tone="danger" role="alert"><tt-icon name="alert" [size]="17" />{{ 'receipt.notFound' | t }}</p>
      } @else {
        <p class="py-10 text-center text-[14px] text-muted">{{ 'common.loading' | t }}</p>
      }
      @if (viewing(); as n) {
        <div sheet-actions class="sheet-actions">
          <a class="btn-ghost" [routerLink]="['/receipts', n] | cpath" [queryParams]="{ pdf: 1 }"><tt-icon name="download" [size]="16" />{{ 'doc.pdf' | t }}</a>
          <a class="btn-gold" [routerLink]="['/receipts', n] | cpath" [queryParams]="{ print: 1 }"><tt-icon name="print" [size]="16" />{{ 'doc.printOne' | t }}</a>
        </div>
      }
    </tt-sheet>

    <section class="panel overflow-hidden">
      <div class="th-row max-sm:hidden">
        <span class="w-10"></span><span class="flex-1">{{ 'receipt.col.doc' | t }}</span><span class="w-36 text-right">{{ 'receipt.col.amount' | t }}</span><span class="w-[7.25rem] text-right">{{ 'receipt.col.actions' | t }}</span>
      </div>
      @if (error()) {
        <div class="empty"><span class="empty-ico !bg-danger-soft !text-danger"><tt-icon name="alert" [size]="24" /></span><p>{{ 'stmt.loadError' | t }}</p></div>
      } @else if (data(); as d) {
        <ul>
          @for (item of pageRows(); track item.number) {
            <li class="lrow lrow-hover !py-0 !pr-3">
              <button type="button" class="flex min-h-[4.25rem] min-w-0 flex-1 items-center gap-3.5 text-left" (click)="view(item.number)" [attr.aria-label]="('doc.view' | t) + ' ' + item.number">
                <span class="lrow-ico max-[359px]:hidden" [class]="kindTone[item.kind]"><tt-icon [name]="kindIcon[item.kind]" [size]="17" /></span>
                <span class="min-w-0 flex-1">
                  <span class="lrow-title"><span class="truncate">{{ title(item) }}</span></span>
                  <span class="lrow-sub block truncate"><span class="mono">{{ item.number }}</span> · {{ item.operation_at | date: 'dd.MM.yyyy HH:mm' : '+0400' }}<span class="max-md:hidden"> · {{ 'doc.kind.' + item.kind | t }}</span></span>
                </span>
                <span class="shrink-0 text-right sm:w-36">
                  <b class="block font-display text-[15.5px] whitespace-nowrap tabular-nums" [class.text-ok]="item.sign > 0">{{ item.sign > 0 ? '+' : item.sign < 0 ? '−' : '' }}{{ item.amount | gel }} ₾</b>
                </span>
              </button>
              <span class="rrow-actions sm:w-[7.25rem] sm:justify-end">
                <button type="button" class="ricon max-sm:!hidden" (click)="view(item.number)" [attr.aria-label]="('doc.view' | t) + ' ' + item.number" [title]="'doc.view' | t"><tt-icon name="eye" [size]="17" /></button>
                <a class="ricon max-sm:!hidden" [routerLink]="['/receipts', item.number] | cpath" [queryParams]="{ print: 1 }" [attr.aria-label]="('doc.printOne' | t) + ' ' + item.number" [title]="'doc.printOne' | t"><tt-icon name="print" [size]="17" /></a>
                <a class="ricon" [routerLink]="['/receipts', item.number] | cpath" [queryParams]="{ pdf: 1 }" [attr.aria-label]="('doc.pdf' | t) + ' ' + item.number" [title]="'doc.pdf' | t"><tt-icon name="download" [size]="17" /></a>
              </span>
            </li>
          } @empty {
            <li class="empty"><span class="empty-ico"><tt-icon name="receipt" [size]="24" /></span><h3>{{ (active() ? 'stmt.noMatch' : 'receipt.none') | t }}</h3></li>
          }
        </ul>
        <tt-pager [total]="d.items.length" [size]="pageSize" [(page)]="page" />
      } @else {
        <p class="p-5 text-[14px] text-muted">{{ 'common.loading' | t }}</p>
      }
    </section>
  `,
})
export class ReceiptsListPage {
  private readonly api = inject(Api);
  private readonly i18n = inject(I18n);
  private readonly router = inject(Router);

  // query params (withComponentInputBinding)
  readonly kind = input<string>();
  readonly from = input<string>();
  readonly to = input<string>();
  readonly seller = input<string>();
  readonly card = input<string>();

  protected readonly kinds = RECEIPT_KINDS;
  protected readonly filter = computed<ReceiptFilter>(() =>
    filterFrom({ kind: this.kind(), from: this.from(), to: this.to(), seller: this.seller(), card: this.card() }),
  );
  protected readonly active = computed(() => Object.keys(this.filter()).length > 0);
  protected readonly data = signal<ReceiptList | null>(null);
  protected readonly filtersOpen = signal(false);
  /** The receipt shown in the sheet (by number), its document once loaded, or the load error. */
  protected readonly viewing = signal<string | null>(null);
  protected readonly opened = signal<ReceiptView | null>(null);
  protected readonly viewError = signal(false);
  protected readonly pageSize = 10;
  protected readonly page = signal(1);
  protected readonly pageRows = computed(() => slicePage(this.data()?.items ?? [], this.page(), this.pageSize));
  /** Filters set beyond the type tabs (shown as a count on the Filter button). */
  protected readonly extra = computed(() => ['from', 'to', 'seller', 'card'].filter((k) => !!this.filter()[k as keyof ReceiptFilter]).length);
  protected readonly error = signal<Problem | null>(null);
  protected readonly kindIcon: Record<ReceiptKind, string> = { payment: 'receipt', refund: 'refresh', verification: 'card' };
  protected readonly kindTone: Record<ReceiptKind, string> = {
    payment: 'bg-gold-soft text-gold-dark',
    refund: 'bg-ok-soft text-ok',
    verification: 'bg-paper text-muted',
  };

  constructor() {
    effect(() => {
      const f = this.filter();
      this.error.set(null);
      this.page.set(1);
      firstValueFrom(this.api.documents(f)).then(
        (d) => this.data.set(d),
        (e: unknown) => this.error.set(e as Problem),
      );
    });
  }

  protected set(change: Partial<Record<keyof ReceiptFilter, string | undefined>>): void {
    const next = { ...this.filter(), ...change };
    const clean = Object.fromEntries(Object.entries(next).filter(([, v]) => !!v));
    void this.router.navigate([], { queryParams: { kind: null, from: null, to: null, seller: null, card: null, ...clean }, replaceUrl: true });
  }

  protected view(number: string): void {
    this.viewing.set(number);
    this.opened.set(null);
    this.viewError.set(false);
    firstValueFrom(this.api.document(number)).then(
      (v) => this.viewing() === number && this.opened.set(v),
      () => this.viewing() === number && this.viewError.set(true),
    );
  }

  protected close(): void {
    this.viewing.set(null);
    this.opened.set(null);
  }

  protected reset(): void {
    void this.router.navigate([], { queryParams: {}, replaceUrl: true });
  }

  protected val(e: Event): string | undefined {
    return (e.target as HTMLInputElement | HTMLSelectElement).value || undefined;
  }

  protected name(ka: string | null, en: string | null): string {
    return (this.i18n.lang() === 'ka' ? ka || en : en || ka) ?? '—';
  }

  protected title(item: ReceiptSummary): string {
    if (item.kind === 'verification') return this.i18n.t('doc.purpose.verificationShort');
    const seller = item.seller ? this.name(item.seller.ka, item.seller.en) : '';
    const cats = item.categories.map((c) => this.i18n.t('cat.' + c)).join(', ');
    return [seller, cats].filter((x) => x && x !== '—').join(' · ');
  }
}
