import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, effect, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { CompanyPath, CompanyState } from '../core/company';
import { gel, minorToGel } from '../core/format';
import { GuardApi, LimitUse, Limits, TX_GROUPS, Tx, txTone } from '../core/guard';
import { I18n, TPipe } from '../core/i18n';
import { Icon } from '../ui/icon';
import { Pager } from '../ui/pager';

const PAGE = 8;

/**
 * Payments (ADR-0024): every purchase the Guard handled — paid, waiting for approval (110), waiting for the
 * overall limit (120), cancelled (313) — with today's use of the 24-hour limits on top. Pages, never scrolls.
 */
@Component({
  selector: 'tt-transactions',
  imports: [DatePipe, RouterLink, TPipe, Icon, Pager, CompanyPath],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (limits(); as l) {
      <section class="tx-limits" [attr.aria-label]="'tx.limits' | t">
        <div class="tx-limit">
          <p class="tx-limit-label">{{ 'tx.limit.global' | t }}</p>
          <p class="tx-limit-value">{{ money(l.global.used_minor) }} <span>/ {{ money(l.global.limit_minor) }}</span></p>
          <span class="tx-bar" aria-hidden="true"><span [style.width.%]="share(l.global)"></span></span>
        </div>
        @for (i of l.industries; track i.code) {
          <div class="tx-limit">
            <p class="tx-limit-label">{{ 'tx.limit.industry' | t }}</p>
            <p class="tx-limit-value">{{ money(i.used_minor) }} <span>/ {{ money(i.limit_minor) }}</span></p>
            <span class="tx-bar" aria-hidden="true"><span [style.width.%]="share(i)"></span></span>
          </div>
        }
        <p class="tx-limit-note">{{ 'tx.limit.note' | t }}</p>
      </section>
    }

    <div class="jr-toolbar mt-5">
      <div class="jr-groups" role="tablist" [attr.aria-label]="'tx.status' | t">
        @for (g of groups; track g) {
          <button type="button" role="tab" class="jr-group" [class.jr-group-on]="group() === g" [attr.aria-selected]="group() === g" (click)="pick(g)">
            {{ ('tx.group.' + g) | t }} <span class="jr-count">{{ count(g) }}</span>
          </button>
        }
      </div>
    </div>

    @if (error()) {
      <p class="login-alert mt-4" role="alert"><tt-icon name="alert" [size]="16" />{{ 'common.error' | t }}</p>
    } @else if (loaded() && !rows().length) {
      <div class="empty mt-6">
        <tt-icon name="card" [size]="28" class="text-muted" />
        <h3>{{ 'tx.emptyTitle' | t }}</h3>
        <p>{{ 'tx.emptyBody' | t }}</p>
      </div>
    } @else {
      <div class="jr-table-wrap">
        <table class="jr-table">
          <colgroup><col class="w-28" /><col /><col class="w-24" /><col class="w-36" /><col class="w-44" /><col class="w-32" /></colgroup>
          <thead>
            <tr>
              <th>{{ 'tx.col.request' | t }}</th>
              <th>{{ 'tx.col.item' | t }}</th>
              <th class="text-right">{{ 'jr.col.qty' | t }}</th>
              <th class="text-right">{{ 'tx.col.amount' | t }}</th>
              <th>{{ 'jr.col.status' | t }}</th>
              <th>{{ 'tx.col.when' | t }}</th>
            </tr>
          </thead>
          <tbody>
            @for (t of rows(); track t.id) {
              <tr>
                <td class="mono text-[13px] text-muted"><a class="jr-row-link" [routerLink]="('/transactions/' + t.id) | cpath">{{ t.request_number }}@if (t.line_no) { · {{ t.line_no }} }</a></td>
                <td class="max-w-0 truncate font-semibold text-ink">{{ t.title }} <span class="font-normal text-muted">· {{ t.source }}</span></td>
                <td class="text-right tabular-nums">{{ t.qty }}</td>
                <td class="text-right tabular-nums">{{ money(t.amount_minor) }}</td>
                <td>
                  <span class="jr-status" [attr.data-s]="tone(t.status)">{{ statusText(t) }}</span>
                  @if (t.initiated_by === 'agent') { <tt-icon name="bot" [size]="14" class="ml-1 text-muted" [attr.aria-label]="'tx.byAgent' | t" /> }
                </td>
                <td class="text-[13px] text-muted">{{ t.created_at | date: 'dd.MM HH:mm' }}</td>
              </tr>
            }
          </tbody>
        </table>
        <ul class="jr-cards">
          @for (t of rows(); track t.id) {
            <li>
              <a class="jr-card" [routerLink]="('/transactions/' + t.id) | cpath">
                <span class="flex items-center justify-between gap-2">
                  <span class="mono text-[12.5px] text-muted">{{ t.request_number }}</span>
                  <span class="jr-status" [attr.data-s]="tone(t.status)">{{ statusText(t) }}</span>
                </span>
                <span class="mt-1 block truncate font-semibold text-ink">{{ t.title }}</span>
                <span class="mt-1 flex items-center justify-between gap-2 text-[12.5px] text-muted">
                  <span>{{ t.qty }} × · {{ t.created_at | date: 'dd.MM HH:mm' }}</span>
                  <b class="tabular-nums text-ink">{{ money(t.amount_minor) }}</b>
                </span>
              </a>
            </li>
          }
        </ul>
      </div>
      <tt-pager [total]="total()" [size]="size" [page]="page()" (pageChange)="go($event)" />
    }
  `,
})
export class TransactionsPage {
  private readonly api = inject(GuardApi);
  private readonly company = inject(CompanyState);
  protected readonly i18n = inject(I18n);
  protected readonly groups = Object.keys(TX_GROUPS);
  protected readonly size = PAGE;
  protected readonly rows = signal<Tx[]>([]);
  protected readonly counts = signal<Record<string, number>>({});
  protected readonly limits = signal<Limits | null>(null);
  protected readonly loaded = signal(false);
  protected readonly error = signal(false);
  protected readonly group = signal('all');
  protected readonly page = signal(1);
  protected readonly total = signal(0);

  constructor() {
    effect(() => {
      if (this.company.slug()) void this.load();
    });
  }

  private async load(): Promise<void> {
    try {
      const [page, limits] = await Promise.all([
        firstValueFrom(this.api.list({ status: TX_GROUPS[this.group()], page: this.page() })),
        firstValueFrom(this.api.limits()),
      ]);
      this.rows.set(page.items);
      this.total.set(page.total);
      this.counts.set(page.counts);
      this.limits.set(limits);
      this.error.set(false);
    } catch {
      this.error.set(true);
    } finally {
      this.loaded.set(true);
    }
  }

  protected pick(g: string): void {
    this.group.set(g);
    this.page.set(1);
    void this.load();
  }

  protected go(p: number): void {
    this.page.set(p);
    void this.load();
  }

  protected count(g: string): number {
    const c = this.counts();
    const statuses = TX_GROUPS[g];
    const all = Object.values(c).reduce((a, b) => a + b, 0);
    return statuses.length ? statuses.reduce((a, s) => a + (c[String(s)] ?? 0), 0) : all;
  }

  protected money(minor: string): string {
    return `${gel(minorToGel(Number(minor)))} ₾`;
  }

  protected share(l: LimitUse): number {
    const limit = Number(l.limit_minor);
    return limit > 0 ? Math.min(100, (Number(l.used_minor) / limit) * 100) : 0;
  }

  protected tone(status: number): string {
    return txTone(status);
  }

  protected statusText(t: Tx): string {
    return this.i18n.t('tx.st.' + t.status);
  }
}
