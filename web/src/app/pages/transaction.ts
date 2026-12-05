import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, DestroyRef, computed, effect, inject, signal } from '@angular/core';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { CompanyPath, CompanyState } from '../core/company';
import { Confirm } from '../core/confirm';
import { gel, minorToGel } from '../core/format';
import { GuardApi, Tx, TxCheck, txTone } from '../core/guard';
import { I18n, TPipe } from '../core/i18n';
import { Problem } from '../core/models';
import { Icon } from '../ui/icon';

/**
 * One payment (ADR-0024): what is bought and for how much, every limit the Guard checked with its numbers,
 * the status log, and — for a 110 — approve / reject before the window closes. The e-mail link opens here.
 */
@Component({
  selector: 'tt-transaction',
  imports: [DatePipe, RouterLink, TPipe, Icon, CompanyPath],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (tx(); as t) {
      <header class="jr-detail-head">
        <a class="jr-back" [routerLink]="'/transactions' | cpath" [attr.aria-label]="'common.back' | t"><tt-icon name="arrow" [size]="16" class="rotate-180" /></a>
        <div class="min-w-0 flex-1">
          <p class="mono text-[12.5px] text-muted">
            <a class="hover:text-ink" [routerLink]="('/journal/' + t.request_id) | cpath">{{ t.request_number }}</a>@if (t.line_no) { · {{ 'jr.cand.line' | t: { n: t.line_no } }} } · {{ t.source }} · {{ t.external_ref }}
          </p>
          <h1 class="jr-form-title truncate">{{ t.title }}</h1>
          <div class="mt-2 flex flex-wrap items-center gap-2">
            <span class="jr-status" [attr.data-s]="tone(t.status)">{{ ('tx.st.' + t.status) | t }}</span>
            @if (t.reason) { <span class="ind-meta">{{ ('tx.reason.' + t.reason) | t }}</span> }
            <span class="ind-meta">{{ (t.initiated_by === 'agent' ? 'tx.byAgent' : 'tx.byPerson') | t }}</span>
            <span class="ind-meta">{{ ('tx.rail.' + t.rail) | t }}</span>
            @if (moneyState(t); as m) { <span class="jr-status" [attr.data-s]="m.tone">{{ m.key | t }}</span> }
          </div>
        </div>
        <div class="shrink-0 text-right">
          <p class="font-display text-[26px] leading-none font-semibold tabular-nums">{{ money(t.amount_minor) }}</p>
          <p class="mt-1 text-[12.5px] text-muted">{{ t.qty }} × @if (t.offer_currency !== t.currency) { · {{ offer(t) }} }</p>
        </div>
      </header>

      @if (t.status === 110) {
        <section class="tx-ask mt-5" role="region" [attr.aria-label]="'tx.ask.title' | t">
          <tt-icon name="clock" [size]="20" class="shrink-0 text-gold-dark" />
          <div class="min-w-0 flex-1">
            <p class="font-semibold text-ink">{{ 'tx.ask.title' | t }}</p>
            <p class="text-[13.5px] text-muted">{{ (left() > 0 ? 'tx.ask.left' : 'tx.ask.over') | t: { m: mm(), s: ss() } }}</p>
          </div>
          <div class="flex w-full gap-2 sm:w-auto sm:shrink-0">
            <button type="button" class="btn-ghost flex-1 text-danger sm:flex-none" [disabled]="busy()" (click)="answer(false)">{{ 'tx.ask.reject' | t }}</button>
            <button type="button" class="btn-dark flex-[2] sm:flex-none" [disabled]="busy() || left() <= 0" (click)="answer(true)">{{ 'tx.ask.confirm' | t }}</button>
          </div>
        </section>
      }
      @if (t.refundable) {
        <section class="tx-ask mt-5" role="region" [attr.aria-label]="'tx.refund.title' | t">
          <tt-icon name="refresh" [size]="20" class="shrink-0 text-muted" />
          <div class="min-w-0 flex-1">
            <p class="font-semibold text-ink">{{ 'tx.refund.title' | t }}</p>
            <p class="text-[13.5px] text-muted">{{ 'tx.refund.hint' | t }}</p>
          </div>
          <button type="button" class="btn-ghost text-danger w-full sm:w-auto" [disabled]="busy()" (click)="refund()">{{ 'tx.refund.do' | t }}</button>
        </section>
      }
      @if (actionError(); as e) { <p class="login-alert mt-3" role="alert"><tt-icon name="alert" [size]="16" />{{ e | t }}</p> }

      <div class="tx-grid mt-5">
        <section class="tx-panel">
          <h2 class="tx-panel-title">{{ 'tx.checks' | t }}</h2>
          @if (!t.checks.length) { <p class="text-[13.5px] text-muted">{{ 'tx.noChecks' | t }}</p> }
          <ul class="grid gap-3">
            @for (c of t.checks; track $index) {
              <li>
                <p class="flex items-center justify-between gap-2 text-[13.5px]">
                  <span class="font-semibold text-ink">{{ checkName(c) }}</span>
                  <span class="shrink-0" [class.text-ok]="c.ok" [class.text-danger]="!c.ok">{{ c.ok ? ('✓ ' + ('tx.within' | t)) : ('✗ ' + (('tx.onExceed.' + c.on_exceed) | t)) }}</span>
                </p>
                <p class="text-[12.5px] text-muted tabular-nums">{{ 'tx.checkLine' | t: { used: money(c.used), amount: money(c.amount), limit: money(c.limit) } }}</p>
                <span class="tx-bar mt-1" aria-hidden="true"><span [class.tx-bar-over]="!c.ok" [style.width.%]="share(c)"></span></span>
              </li>
            }
          </ul>
        </section>
        <section class="tx-panel">
          <h2 class="tx-panel-title">{{ 'tx.log' | t }}</h2>
          <ol class="jr-timeline">
            @for (e of (t.log ?? []).slice().reverse(); track $index) {
              <li>
                <span class="jr-tl-dot" [attr.data-actor]="e.actor === 'bank' ? 'system' : e.actor" aria-hidden="true"></span>
                <div class="min-w-0">
                  <p class="text-[14px] text-ink">{{ ('tx.ev.' + e.event) | t }}</p>
                  <p class="text-[12.5px] text-muted">{{ ('tx.actor.' + e.actor) | t }} · {{ e.at | date: 'dd.MM.yyyy HH:mm:ss' }}</p>
                </div>
              </li>
            }
          </ol>
        </section>
      </div>
    } @else if (loadError()) {
      <p class="login-alert" role="alert"><tt-icon name="alert" [size]="16" />{{ 'common.error' | t }}</p>
    }
  `,
})
export class TransactionPage {
  private readonly api = inject(GuardApi);
  private readonly route = inject(ActivatedRoute);
  private readonly company = inject(CompanyState);
  protected readonly i18n = inject(I18n);
  private readonly confirmDialog = inject(Confirm);
  protected readonly tx = signal<Tx | null>(null);
  protected readonly loadError = signal(false);
  protected readonly busy = signal(false);
  protected readonly actionError = signal<string | null>(null);
  private readonly now = signal(Date.now());
  protected readonly left = computed(() => {
    const until = this.tx()?.expires_at;
    return until ? Math.max(0, Math.floor((Date.parse(until) - this.now()) / 1000)) : 0;
  });
  protected readonly mm = computed(() => String(Math.floor(this.left() / 60)));
  protected readonly ss = computed(() => String(this.left() % 60).padStart(2, '0'));

  constructor() {
    const timer = setInterval(() => this.now.set(Date.now()), 1000);
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
    effect(() => {
      if (this.company.slug()) void this.load();
    });
  }

  private async load(): Promise<void> {
    try {
      this.tx.set(await firstValueFrom(this.api.get(this.route.snapshot.paramMap.get('id') ?? '')));
    } catch {
      this.loadError.set(true);
    }
  }

  protected async answer(yes: boolean): Promise<void> {
    const id = this.tx()!.id;
    this.busy.set(true);
    this.actionError.set(null);
    try {
      this.tx.set(await firstValueFrom(yes ? this.api.confirm(id) : this.api.reject(id)));
    } catch (e) {
      const code = (e as Problem).code;
      this.actionError.set(code === 'not_waiting_for_approval' ? 'tx.err.notWaiting' : 'common.error');
      await this.load();
    } finally {
      this.busy.set(false);
    }
  }

  /** Gives a paid purchase back to the card, after a confirmation (the server asks for the second factor). */
  protected async refund(): Promise<void> {
    const t = this.tx()!;
    const ok = await this.confirmDialog.ask({
      title: this.i18n.t('tx.refund.confirmTitle'),
      body: this.i18n.t('tx.refund.confirm', { amount: this.money(t.amount_minor) }),
      confirm: this.i18n.t('tx.refund.do'),
      tone: 'danger',
      icon: 'refresh',
    });
    if (!ok) return;
    this.busy.set(true);
    this.actionError.set(null);
    try {
      this.tx.set(await firstValueFrom(this.api.refund(t.id)));
    } catch (e) {
      const code = (e as Problem).code;
      this.actionError.set(this.i18n.has('tx.err.' + code) ? 'tx.err.' + code : 'common.error');
      await this.load();
    } finally {
      this.busy.set(false);
    }
  }

  /** What happened to the money at the bank, when it is worth saying: held, released, returned. */
  protected moneyState(t: Tx): { key: string; tone: string } | null {
    const map: Record<string, string> = { WaitingConfirm: 'gold', Released: 'muted', Returned: 'info' };
    const s = t.bank_status ?? '';
    return map[s] ? { key: 'tx.bank.' + s, tone: map[s] } : null;
  }

  protected money(minor: string | number): string {
    return `${gel(minorToGel(Number(minor)))} ₾`;
  }

  protected offer(t: Tx): string {
    return `${gel(minorToGel(Number(t.offer_amount_minor)))} ${t.offer_currency}`;
  }

  protected tone(status: number): string {
    return txTone(status);
  }

  protected checkName(c: TxCheck): string {
    if (c.window === 'PER_TRANSACTION') return this.i18n.t('tx.check.budget');
    return this.i18n.t(c.scope === 'GLOBAL' ? 'tx.check.global' : 'tx.check.industry');
  }

  protected share(c: TxCheck): number {
    return c.limit > 0 ? Math.min(100, ((c.used + c.amount) / c.limit) * 100) : 100;
  }
}
