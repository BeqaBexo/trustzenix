import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, input, output, signal } from '@angular/core';

import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { GelPipe } from '../core/format';
import { I18n, TPipe } from '../core/i18n';
import { ApprovalCard, Problem } from '../core/models';
import { Session } from '../core/session';
import { Icon } from './icon';

/** The approval card (spec §13.1): what, why approval, why the agent chose it, budget after, risk, deadline. */
@Component({
  selector: 'tt-approval-card',
  imports: [TPipe, GelPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @let a = card();
    <section class="card relative overflow-hidden p-5 ring-1 ring-gold/25 sm:p-6" aria-live="polite">
      <div class="pointer-events-none absolute -top-24 -right-16 size-56 rounded-full bg-gold/10 blur-3xl"></div>
      <div class="flex items-start justify-between gap-3">
        <p class="text-[14px] text-muted">{{ 'approval.needed' | t }}</p>
        @if (a.status === 'pending') {
          <span class="mono rounded-lg bg-paper px-2 py-1 text-[14px] font-semibold text-gold-dark" role="timer">{{ countdown() }}</span>
        }
      </div>
      <p class="mt-1 font-display text-[40px] leading-none font-extrabold tracking-tight text-gold-dark sm:text-[46px]">
        {{ a.total | gel }} ₾
      </p>
      @if (a.fx; as fx) {
        <p class="mt-1.5 text-[13px] text-muted">{{ 'approval.fx' | t: { orig: fx.total_original, cur: fx.currency, rate: fx.rate, q: fx.quantity, date: fx.rate_date } }}</p>
      }
      @if (a.rail; as r) {
        <p class="mt-3">
          @if (r.kind === 'solana') {
            <span class="rail-chip bg-paper" data-rail="solana"><tt-icon name="coin" [size]="14" />{{ 'rail.solana' | t }} · {{ r.amount }} USDC · {{ 'rail.to' | t }} <span class="mono">{{ r.to }}</span></span>
          } @else {
            <span class="rail-chip bg-paper text-ink/80" data-rail="tbc"><tt-icon name="card" [size]="14" />{{ 'rail.card' | t }} {{ r.card_mask }}</span>
          }
        </p>
      }
      <p class="mt-3 text-[14.5px] text-ink/80">
        {{ merchantName() }} · {{ summary() }} · {{ 'approval.risk' | t: { risk: a.risk_score ?? 0 } }}
      </p>

      @if (a.why_approval.length) {
        <div class="mt-4 rounded-2xl bg-warn-soft px-4 py-3 text-[13.5px] text-ink ring-1 ring-warn/25">
          @for (c of a.why_approval; track c.id) {
            <div>{{ policyText(c.code, c.params, c.detail) }}</div>
          }
        </div>
      }

      <details class="mt-3 text-[13.5px] text-muted">
        <summary class="cursor-pointer select-none text-ink/80">{{ 'approval.why' | t }} · {{ a.agent_score }}/100</summary>
        <p class="mt-2">{{ a.rationale }}</p>
        <p class="mt-2 text-muted">{{ 'budget.after' | t: { after: (a.budget_after | gel), cap: (cap() | gel), left: (left() | gel) } }}</p>
      </details>

      <p class="mt-4 rounded-2xl bg-paper px-4 py-3 text-[13.5px] leading-relaxed text-ink/80 ring-1 ring-line">
        {{ 'approval.note' | t }}
      </p>

      @if (a.status === 'pending' && !expired()) {
        @if (a.otp_required) {
          <label class="mt-5 block text-[13.5px] text-ink/80" for="approval-otp">{{ 'approval.otp' | t }}</label>
          <input
            id="approval-otp"
            class="input mono mt-1 max-w-40 text-center text-[20px] tracking-[0.4em]"
            inputmode="numeric"
            autocomplete="one-time-code"
            maxlength="4"
            [value]="otp()"
            (input)="otp.set(digits($event))"
          />
          <p class="mt-1 text-[12px] text-muted">{{ 'approval.otpHint' | t }}</p>
        }
        <div class="mt-5 grid grid-cols-[1fr_auto] gap-3">
          <button
            type="button"
            class="btn-approve min-h-14 text-[16px]"
            [disabled]="busy() || (a.otp_required && otp().length !== 4)"
            (click)="approve.emit({ id: a.id, otp: a.otp_required ? otp() : null })"
          >
            <tt-icon name="check" [size]="20" [stroke]="2.6" />{{ 'approval.approve' | t }}
          </button>
          <button
            type="button"
            class="btn min-h-14 bg-white px-6 text-ink ring-1 ring-line hover:bg-paper"
            [disabled]="busy()"
            (click)="reject.emit(a.id)"
          >
            {{ 'approval.reject' | t }}
          </button>
        </div>
        @if (a.ciba; as c) {
          <div class="mt-4 rounded-2xl bg-paper p-4 ring-1 ring-line">
            @if (c.sent || bankSent()) {
              <p class="flex items-center gap-2 text-[14px] font-semibold text-ink" role="status">
                <span class="size-2 animate-pulse rounded-full bg-gold-light"></span>{{ 'ciba.waiting' | t }}
              </p>
              <p class="mt-1 text-[12.5px] text-muted">{{ 'ciba.matchCode' | t }} <b class="mono text-gold-dark">{{ c.code }}</b></p>
              @if (c.app_url) {
                <a class="mt-2 inline-flex min-h-11 items-center gap-1.5 text-[13px] text-gold-dark underline underline-offset-4" [href]="c.app_url" target="_blank" rel="noopener">
                  <tt-icon name="arrow" [size]="14" />{{ 'ciba.openApp' | t }}
                </a>
              }
            } @else {
              <button type="button" class="btn min-h-12 w-full bg-white text-ink ring-1 ring-line hover:bg-paper" [disabled]="busy() || bankBusy()" (click)="sendToBank(a.id)">
                <tt-icon name="phone" [size]="16" />{{ 'ciba.send' | t }}
              </button>
              <p class="mt-1.5 text-[12px] text-muted">{{ 'ciba.hint' | t }}</p>
            }
            @if (bankError(); as e) {
              <p class="mt-2 text-[12.5px] text-danger" role="alert">{{ bankErrorText(e) }}</p>
            }
          </div>
        }
        <p class="mt-3 flex items-center gap-2 text-[12px] text-muted"><tt-icon name="chain" [size]="14" />{{ 'approval.signsHash' | t }}</p>
      } @else if (a.status === 'approved') {
        <p class="mt-5 flex items-center gap-2 font-semibold text-ok"><tt-icon name="check" />{{ 'approval.approved' | t }}</p>
      } @else if (a.status === 'rejected') {
        <p class="mt-5 text-[14px] text-muted">{{ 'approval.rejected' | t }}</p>
      } @else if (expired() || a.status === 'expired') {
        <p class="mt-5 text-[14px] text-muted">{{ 'approval.expired' | t }}</p>
      }
    </section>
  `,
})
export class ApprovalCardView {
  private readonly i18n = inject(I18n);
  private readonly session = inject(Session);
  readonly card = input.required<ApprovalCard>();
  readonly busy = input(false);
  readonly approve = output<{ id: string; otp: string | null }>();
  protected readonly otp = signal('');
  readonly reject = output<string>();
  private readonly now = signal(Date.now());
  private readonly api = inject(Api);
  readonly settled = output<void>(); // the bank app decided: the parent reloads
  protected readonly bankSent = signal(false);
  protected readonly bankBusy = signal(false);
  protected readonly bankError = signal<Problem | null>(null);
  private bankPolling = false;

  constructor() {
    const timer = setInterval(() => {
      this.now.set(Date.now());
      void this.pollBank();
    }, 1000);
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
  }

  protected async sendToBank(id: string): Promise<void> {
    this.bankBusy.set(true);
    this.bankError.set(null);
    try {
      await firstValueFrom(this.api.sendToBankApp(id));
      this.bankSent.set(true);
    } catch (e) {
      this.bankError.set(e as Problem);
    } finally {
      this.bankBusy.set(false);
    }
  }

  /** While the request is in the bank app, ask the server (it polls the bank no faster than allowed). */
  private async pollBank(): Promise<void> {
    const c = this.card();
    if (this.bankPolling || c.status !== 'pending' || !(c.ciba?.sent || this.bankSent()) || this.now() % 3000 >= 1000) return;
    this.bankPolling = true;
    try {
      const state = await firstValueFrom(this.api.bankAppStatus(c.id));
      if (state.status !== 'pending') this.settled.emit();
    } catch {
      /* transient: the next tick retries; nothing is decided client-side */
    } finally {
      this.bankPolling = false;
    }
  }

  protected bankErrorText(e: Problem): string {
    const key = 'ciba.err.' + e.code;
    return this.i18n.has(key) ? this.i18n.t(key) : `${this.i18n.t('common.error')} ${e.code}`;
  }

  protected readonly remainingMs = computed(() => new Date(this.card().expires_at).getTime() - this.now());
  protected readonly expired = computed(() => this.remainingMs() <= 0);
  protected readonly countdown = computed(() => {
    const s = Math.max(0, Math.floor(this.remainingMs() / 1000));
    return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
  });
  protected readonly merchantName = computed(() =>
    this.i18n.lang() === 'ka' ? this.card().merchant.name_ka : this.card().merchant.name_en,
  );
  protected readonly summary = computed(() =>
    this.card()
      .lines.map((l) => `${this.i18n.t('cat.' + l.category)} ×${l.qty}`)
      .join(', '),
  );
  protected readonly cap = computed(() => this.session.budget()?.cap ?? '0');
  protected readonly left = computed(() => Math.max(0, Number(this.cap()) - Number(this.card().budget_after)).toFixed(2));

  protected digits(event: Event): string {
    return (event.target as HTMLInputElement).value.replace(/\D/g, '').slice(0, 4);
  }

  protected policyText(code: string, params: Record<string, string | number>, fallback: string): string {
    const key = 'policy.' + code;
    return this.i18n.has(key) ? this.i18n.t(key, params) : fallback;
  }
}
