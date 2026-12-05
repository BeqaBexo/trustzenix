import { ChangeDetectionStrategy, Component, computed, effect, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { GelPipe, minorToGel } from '../core/format';
import { I18n, TPipe } from '../core/i18n';
import { PaymentView, Problem } from '../core/models';
import { Session } from '../core/session';
import { Icon } from '../ui/icon';
import { Pager, slicePage } from '../ui/pager';
import { CompanyPath, CompanyState } from '../core/company';

type PaymentDetail = PaymentView & { run_id: string; lines: { sku: string; title: string; qty: number; unit_price: string }[] };

/** Screen 5 · Delivery & failures (spec §10.5, §10.6, US-08, US-12). */
@Component({
  selector: 'tt-delivery',
  imports: [CompanyPath, FormsModule, RouterLink, TPipe, GelPipe, Icon, Pager],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <header class="ph">
      <div class="ph-text">
        <h1 class="ph-title">
          {{ 'delivery.title' | t }}
          @if (payment(); as p) {
      <!-- Escrow in three steps: the money is held, you confirm what arrived, only that is charged -->
      <ol class="steps mb-4" [attr.aria-label]="'delivery.how' | t">
        <li class="step" [attr.data-state]="payment() ? 'done' : null"><span class="step-n">1</span><div><b>{{ 'delivery.s1' | t }}</b><span>{{ 'delivery.s1sub' | t }}</span></div></li>
        <li class="step" [attr.data-state]="stage() === 'confirm' ? 'now' : stage() === 'settled' ? 'done' : ''"><span class="step-n">2</span><div><b>{{ 'delivery.s2' | t }}</b><span>{{ 'delivery.s2sub' | t }}</span></div></li>
        <li class="step" [attr.data-state]="stage() === 'settled' ? 'done' : ''"><span class="step-n">3</span><div><b>{{ 'delivery.s3' | t }}</b><span>{{ 'delivery.s3sub' | t }}</span></div></li>
      </ol>

      <dl class="sumbar">
        <div><dt>{{ 'receipt.held' | t }}</dt><dd>{{ p.held | gel }} <small>₾</small></dd></div>
        <div><dt>{{ 'receipt.captured' | t }}</dt><dd class="text-ok">{{ p.captured | gel }} <small>₾</small></dd></div>
        <div><dt>{{ 'receipt.returned' | t }}</dt><dd>{{ p.returned | gel }} <small>₾</small></dd></div>
      </dl>

      <div class="grid gap-5 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
        <section class="panel self-start" aria-labelledby="dl-h">
          <div class="panel-h"><h2 id="dl-h"><tt-icon name="truck" [size]="17" />{{ 'delivery.whatArrived' | t }}</h2></div>
          <div class="th-row"><span class="flex-1">{{ 'merchants.item' | t }}</span><span class="w-20 text-right">{{ 'delivery.expected' | t }}</span><span class="w-24 text-right">{{ 'delivery.received' | t }}</span></div>
          <ul>
            @for (l of p.lines; track l.sku) {
              <li class="lrow !py-2.5">
                <span class="min-w-0 flex-1"><span class="lrow-title !text-[14px]">{{ l.title }}</span><span class="lrow-sub block">{{ l.unit_price }} ₾</span></span>
                <span class="w-20 text-right tabular-nums">{{ l.qty }}</span>
                <span class="w-24 text-right">
                  <input type="number" min="0" [max]="l.qty" class="input !w-20 !rounded-xl !px-2 !py-1.5 text-right tabular-nums" [disabled]="p.status !== 'WaitingConfirm'"
                         [ngModel]="received()[l.sku] ?? l.qty" (ngModelChange)="setQty(l.sku, $event)" [attr.aria-label]="l.sku" />
                </span>
              </li>
            }
          </ul>
          @if (p.status === 'WaitingConfirm') {
            <div class="panel-b border-t border-line">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-[12.5px] font-semibold text-muted">{{ 'delivery.simulate' | t }}</span>
                <div class="seg">
                  @for (mode of modes; track mode) { <button type="button" [disabled]="busy()" (click)="simulate(mode)">{{ 'delivery.' + mode | t }}</button> }
                </div>
              </div>
              <label class="mt-3 block text-[12.5px] text-muted" for="ev">{{ 'delivery.evidence' | t }}</label>
              <input id="ev" class="input mt-1" [ngModel]="evidence()" (ngModelChange)="evidence.set($event)" />
              <div class="mt-4 flex flex-col gap-3 rounded-2xl bg-gold-soft p-3.5 sm:flex-row sm:items-center">
                <span class="flex-1 text-[13px] text-gold-dark">{{ 'receipt.captured' | t }} <b class="ml-1 font-display text-[20px] text-ink tabular-nums">{{ preview() }} ₾</b> <span class="text-muted">/ {{ p.held | gel }} ₾</span></span>
                <button type="button" class="btn-gold" [disabled]="busy()" (click)="confirm()"><tt-icon name="check" [size]="17" />{{ 'delivery.confirm' | t }}</button>
              </div>
            </div>
          }
        </section>

        <div class="flex min-w-0 flex-col gap-5">
          @if (p.status === 'Succeeded' || p.status === 'PartialReturned') {
            <section class="panel" aria-labelledby="rf-h">
              <div class="panel-h"><h2 id="rf-h"><tt-icon name="refresh" [size]="17" />{{ 'refund.title' | t }}</h2></div>
              <div class="panel-b">
                <div class="grid gap-2 sm:grid-cols-[8rem_1fr]">
                  <input class="input" inputmode="decimal" [attr.aria-label]="'refund.amount' | t" [placeholder]="'refund.amount' | t" [ngModel]="refundAmount()" (ngModelChange)="refundAmount.set($event)" />
                  <input class="input" [attr.aria-label]="'refund.reason' | t" [placeholder]="'refund.reason' | t" [ngModel]="refundReason()" (ngModelChange)="refundReason.set($event)" />
                </div>
                <button type="button" class="btn-dark mt-3 w-full" [disabled]="busy() || !refundAmount() || refundReason().length < 2" (click)="refund()">{{ 'refund.submit' | t }}</button>
              </div>
            </section>
          }
          <section class="panel" aria-labelledby="dr-h">
            <div class="panel-h"><h2 id="dr-h"><tt-icon name="receipt" [size]="17" />{{ 'delivery.docs' | t }}</h2></div>
            <div class="panel-b flex flex-col gap-3">
              <p class="text-[13px] leading-relaxed text-muted">{{ 'delivery.why' | t }}</p>
              <a class="btn-ghost" [routerLink]="['/receipts', p.run_id] | cpath"><tt-icon name="receipt" [size]="16" />{{ 'nav.receipt.short' | t }}</a>
              <a class="btn-ghost" [routerLink]="['/purchase', p.run_id] | cpath"><tt-icon name="cart" [size]="16" />{{ 'delivery.openPurchase' | t }}</a>
            </div>
          </section>
        </div>
      </div>
    } @else {
      <dl class="sumbar">
        <div><dt>{{ 'delivery.kpi.held' | t }}</dt><dd>{{ heldTotal() }} <small>₾</small></dd></div>
        <div><dt>{{ 'delivery.kpi.open' | t }}</dt><dd>{{ holds().length }}</dd></div>
        <div><dt>{{ 'delivery.kpi.window' | t }}</dt><dd>≤ {{ 'common.days' | t: { n: maxDays() } }}</dd></div>
      </dl>
      <section class="panel" aria-labelledby="dh-h">
        <div class="panel-h"><h2 id="dh-h"><tt-icon name="truck" [size]="17" />{{ 'delivery.open' | t }}</h2></div>
        <ul>
          @for (h of pageRows(); track h.paymentId) {
            <li>
              <a class="lrow" [routerLink]="['/delivery', h.paymentId] | cpath">
                <span class="lrow-ico"><tt-icon name="truck" [size]="18" /></span>
                <span class="min-w-0 flex-1"><span class="lrow-title"><span class="truncate">{{ h.request }}</span></span><span class="lrow-sub block">{{ 'delivery.waiting' | t }}</span></span>
                <b class="font-display text-[15.5px] tabular-nums">{{ h.held | gel }} ₾</b>
                <tt-icon name="arrow" [size]="16" class="text-muted" />
              </a>
            </li>
          } @empty {
            <li class="empty">
              <span class="empty-ico"><tt-icon name="truck" [size]="24" /></span>
              <h3>{{ 'delivery.noneOpen' | t }}</h3>
              <p>{{ 'delivery.emptyText' | t }}</p>
              <a class="btn-gold mt-1 !min-h-10 !text-[14px]" [routerLink]="'/purchase' | cpath" [queryParams]="{ new: 1 }"><span aria-hidden="true">+</span>{{ 'home.newPurchase' | t }}</a>
            </li>
          }
        </ul>
        <tt-pager [total]="holds().length" [size]="pageSize" [(page)]="page" />
      </section>
    }
  `,
})
export class DeliveryPage {
  private readonly api = inject(Api);
  private readonly i18n = inject(I18n);
  private readonly router = inject(Router);
  private readonly company = inject(CompanyState);
  private readonly session = inject(Session);
  readonly id = input<string | undefined>(undefined);
  protected readonly modes = ['full', 'partial', 'none'] as const;
  protected readonly payment = signal<PaymentDetail | null>(null);
  protected readonly holds = signal<{ paymentId: string; request: string; held: string }[]>([]);
  protected readonly pageSize = 8;
  protected readonly page = signal(1);
  protected readonly pageRows = computed(() => slicePage(this.holds(), this.page(), this.pageSize));
  protected readonly received = signal<Record<string, number>>({});
  protected readonly evidence = signal('');
  protected readonly refundAmount = signal('');
  protected readonly refundReason = signal('');
  protected readonly busy = signal(false);
  protected readonly error = signal<Problem | null>(null);
  protected readonly message = signal<string | null>(null);

  constructor() {
    effect(() => {
      const id = this.id();
      this.payment.set(null);
      this.message.set(null);
      if (id) void this.load(id);
      else void this.loadHolds();
    });
  }

  protected readonly stage = computed(() => {
    const s = this.payment()?.status;
    return !s ? 'none' : s === 'WaitingConfirm' ? 'confirm' : 'settled';
  });
  protected readonly heldTotal = computed(() =>
    minorToGel(this.holds().reduce((n, h) => n + Math.round(Number(h.held) * 100), 0)),
  );

  protected readonly maxDays = computed(() => this.session.mandate()?.terms.constraints.max_delivery_days ?? 0);

  protected units(p: PaymentDetail): number {
    return p.lines.reduce((n, l) => n + l.qty, 0);
  }

  protected statusTone(status: string): string {
    return status === 'WaitingConfirm' ? 'gold' : status === 'Succeeded' || status === 'PartialReturned' ? 'ok' : 'warn';
  }

  protected statusText(status: string): string {
    const key = 'delivery.status.' + status;
    return this.i18n.has(key) ? this.i18n.t(key) : status;
  }

  protected readonly preview = computed(() => {
    const p = this.payment();
    if (!p) return '0.00';
    const minor = p.lines.reduce((sum, l) => {
      const qty = Math.min(Math.max(this.received()[l.sku] ?? l.qty, 0), l.qty);
      return sum + Math.round(Number(l.unit_price) * 100) * qty;
    }, 0);
    return minorToGel(minor);
  });

  protected setQty(sku: string, value: number): void {
    this.received.update((r) => ({ ...r, [sku]: Number(value) || 0 }));
  }

  async simulate(mode: 'full' | 'partial' | 'none'): Promise<void> {
    const p = this.payment();
    if (!p) return;
    await this.act(async () => {
      const res = await firstValueFrom(this.api.simulateDelivery(p.id, mode));
      this.received.set(Object.fromEntries(res.delivered_lines.map((d) => [d.sku, d.qty])));
    });
  }

  async confirm(): Promise<void> {
    const p = this.payment();
    if (!p) return;
    await this.act(async () => {
      const delivered = p.lines.map((l) => ({ sku: l.sku, qty: Math.min(this.received()[l.sku] ?? l.qty, l.qty) }));
      const res = await firstValueFrom(this.api.confirmDelivery(p.id, delivered, this.evidence()));
      this.message.set(
        this.i18n.t('delivery.result', {
          verdict: res.verdict,
          captured: minorToGel(res.captured_minor),
          returned: minorToGel(res.returned_minor),
        }),
      );
      await this.load(p.id);
    });
  }

  async refund(): Promise<void> {
    const p = this.payment();
    if (!p) return;
    const amount = this.refundAmount().replace(',', '.');
    await this.act(async () => {
      await firstValueFrom(this.api.refund(p.id, amount, this.refundReason()));
      this.message.set(this.i18n.t('refund.done', { amount }));
      this.refundAmount.set('');
      await this.load(p.id);
    });
  }

  private async act(fn: () => Promise<void>): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    try {
      await fn();
      void this.session.refresh();
    } catch (e) {
      this.error.set(e as Problem);
    } finally {
      this.busy.set(false);
    }
  }

  private async load(id: string): Promise<void> {
    try {
      this.payment.set(await firstValueFrom(this.api.payment(id)));
    } catch (e) {
      this.error.set(e as Problem);
    }
  }

  private async loadHolds(): Promise<void> {
    const runs = (await firstValueFrom(this.api.runs(30))).runs.filter((r) => r.status === 'paid_hold');
    const views = await Promise.all(runs.map((r) => firstValueFrom(this.api.run(r.run_id))));
    this.holds.set(
      views.filter((v) => v.payment).map((v) => ({ paymentId: v.payment!.id, request: v.request, held: v.payment!.held })),
    );
    if (this.holds().length === 1) await this.router.navigate(this.company.link(['/delivery', this.holds()[0].paymentId]));
  }
}
