import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';

import { I18n, TPipe } from '../core/i18n';
import { Account, Problem } from '../core/models';
import { Session } from '../core/session';
import { AccountSecurity } from '../ui/account-security';
import { Icon } from '../ui/icon';
import { CompanyPath } from '../core/company';

type Limit = NonNullable<Account['plan']>['limits'][string];

/** Account (ADR-0007): business, bound card and plan on one tab; sign-in & security on the other. Data from /account. */
@Component({
  selector: 'tt-account',
  imports: [CompanyPath, RouterLink, TPipe, Icon, DatePipe, AccountSecurity],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <header class="ph">
      <div class="ph-text">
        <h1 class="ph-title">{{ businessName() }} @if (account()?.plan; as p) { <span class="badge" data-tone="gold">{{ p.name }}</span> }</h1>
        <p class="ph-lead">{{ 'account.accessInfo' | t }}</p>
      </div>
      <div class="ph-actions">
        <a class="btn-ghost" [routerLink]="'/payments' | cpath"><tt-icon name="wallet" [size]="16" />{{ 'nav.payments' | t }}</a>
      </div>
    </header>

    @if (error(); as e) {
      <div class="mb-4 max-w-5xl rounded-2xl bg-danger-soft px-4 py-3 text-[14px] text-danger" role="alert">
        {{ 'common.error' | t }}
      </div>
    }

    <div class="tabs" role="tablist">
      <button type="button" role="tab" [class.tab-on]="tab() === 'business'" [attr.aria-selected]="tab() === 'business'" (click)="tab.set('business')"><tt-icon name="user" [size]="15" />{{ 'account.business' | t }}</button>
      <button type="button" role="tab" [class.tab-on]="tab() === 'security'" [attr.aria-selected]="tab() === 'security'" (click)="tab.set('security')"><tt-icon name="lock" [size]="15" />{{ 'sec.title' | t }}</button>
    </div>

    @if (tab() === 'security') {
      <tt-account-security class="block max-w-4xl" />
    } @else if (account(); as a) {
      <div class="grid gap-5 lg:grid-cols-2">
        <section class="card p-5 sm:p-6" aria-labelledby="acc-card">
          <h2 id="acc-card" class="flex items-center gap-2 font-display text-[16px] font-bold"><tt-icon name="card" [size]="18" />{{ 'account.card' | t }}</h2>
          @if (a.card; as c) {
            <div class="charcoal-panel mt-4 rounded-2xl p-5 text-white shadow-[var(--shadow-lift)]">
              <p class="text-[12.5px] text-white/70">{{ (c.provider === 'tbc' ? 'account.provider.tbc' : 'account.provider.mock') | t }}</p>
              <p class="mono mt-3 text-[22px] tracking-widest text-gold-light">{{ c.mask }}</p>
              <p class="mt-3 text-[12.5px] text-white/75">
                {{ 'account.boundUntil' | t: { date: (c.bound_until | date: 'dd.MM.yyyy') ?? '' } }} · {{ 'account.mandateVersion' | t: { v: c.mandate_version } }}
              </p>
            </div>
          } @else {
            <p class="mt-3 text-[14.5px] text-muted">{{ 'account.noCard' | t }}</p>
          }
          <p class="mt-4 text-[13.5px] leading-relaxed text-muted">{{ 'account.cardHint' | t }}</p>
          <a [routerLink]="'/mandate' | cpath" class="btn-gold mt-4 inline-flex h-auto w-full justify-center py-3 text-center leading-snug text-balance sm:w-auto">{{ 'account.changeCard' | t }}</a>
        </section>

        <section class="card p-5 sm:p-6" aria-labelledby="acc-business">
          <h2 id="acc-business" class="flex items-center gap-2 font-display text-[16px] font-bold"><tt-icon name="user" [size]="18" />{{ 'account.business' | t }}</h2>
          <dl class="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-[14.5px]">
            <dt class="text-muted">{{ 'account.owner' | t }}</dt><dd>{{ a.business.person }}</dd>
            <dt class="text-muted">{{ 'account.role' | t }}</dt><dd>{{ 'role.' + a.business.role | t }}</dd>
          </dl>

          @if (a.plan; as p) {
            <h3 class="mt-6 flex items-baseline justify-between font-display text-[15px] font-bold">
              {{ 'account.plan' | t }} <span class="chip bg-gold-soft text-gold-dark">{{ p.name }}</span>
            </h3>
            <ul class="mt-2 divide-y divide-line text-[14px]">
              @for (k of limitKeys; track k) {
                <li class="flex items-center justify-between gap-3 py-2">
                  <span class="text-muted">{{ 'plan.' + k | t }}</span>
                  <span class="text-right font-semibold">{{ limitText(p.limits[k]) }}</span>
                </li>
              }
            </ul>
          }
        </section>

      </div>
    }
  `,
})
export class AccountPage {
  private readonly i18n = inject(I18n);
  private readonly session = inject(Session);
  protected readonly account = this.session.account;
  protected readonly error = signal<Problem | null>(null);
  protected readonly tab = signal<'business' | 'security'>('business');
  protected readonly limitKeys = ['active_mandates', 'approval_channels', 'sms_per_month', 'merchants', 'human_not_present', 'dispute_pack'];
  protected readonly businessName = computed(() => {
    const b = this.account()?.business;
    return b ? (this.i18n.lang() === 'ka' ? b.name_ka : b.name_en) : '';
  });

  constructor() {
    void this.session.refresh().catch((e: unknown) => this.error.set(e as Problem));
  }

  protected limitText(value: Limit | undefined): string {
    if (value === null || value === undefined) return this.i18n.t('plan.unlimited');
    if (typeof value === 'boolean') return this.i18n.t(value ? 'plan.yes' : 'plan.no');
    if (Array.isArray(value)) return value.map((c) => this.i18n.t('channel.' + c)).join(' · ');
    return String(value);
  }
}
