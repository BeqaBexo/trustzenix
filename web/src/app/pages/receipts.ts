import { ChangeDetectionStrategy, Component, Injector, afterNextRender, computed, effect, inject, input, signal, untracked } from '@angular/core';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { API, Api } from '../core/api';
import { GelPipe } from '../core/format';
import { I18n, TPipe } from '../core/i18n';
import { Problem, Receipt, ReceiptView } from '../core/models';
import { printAs } from '../core/receipts';
import { Icon } from '../ui/icon';
import { ReceiptDocument } from '../ui/receipt-document';
import { Sheet } from '../ui/sheet';
import { CompanyPath } from '../core/company';

const DOC_NUMBER = /^[A-Z]{2,5}-\d{4}-\d{6}$/;

/**
 * One receipt (ADR-0011) as a printable form, by number; `/receipts/run_…` keeps the "why this order"
 * explanation (spec §13, US-10). The list and the statement are separate pages.
 */
@Component({
  selector: 'tt-receipts',
  imports: [CompanyPath, RouterLink, TPipe, GelPipe, Icon, ReceiptDocument, Sheet],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (doc(); as v) {
      <div class="no-print mx-auto mb-4 flex max-w-[64rem] flex-wrap items-center gap-2.5">
        <a [routerLink]="'/receipts' | cpath" class="grid size-10 place-items-center rounded-full bg-white shadow-[var(--shadow-card)] hover:text-gold-dark" [attr.aria-label]="'receipt.back' | t">
          <tt-icon name="arrow" [size]="18" class="rotate-180" />
        </a>
        <span class="flex-1"></span>
        @if (v.document.kind !== 'verification' && runOf(v); as runId) {
          <a class="btn-ghost !min-h-10" [routerLink]="['/receipts', runId] | cpath">{{ 'receipt.why' | t }}</a>
          <a class="btn-ghost !min-h-10" [href]="pdfUrl(runId)" download><tt-icon name="download" [size]="17" />{{ 'receipt.pdf' | t }}</a>
        }
        <button type="button" class="btn-gold !min-h-10" (click)="printDoc()"><tt-icon name="print" [size]="17" />{{ 'receipt.print' | t }}</button>
      </div>
      <tt-receipt-document [view]="v" />
    } @else if (receipt(); as r) {
      <!-- "Why this order" (calm): what was bought and why, where the money went; proofs in a sheet -->
      <header class="mb-4 flex items-start gap-3">
        <a [routerLink]="['/purchase', r.run_id] | cpath" class="grid size-10 shrink-0 place-items-center rounded-full bg-white shadow-[var(--shadow-card)] hover:text-gold-dark" [attr.aria-label]="'history.back' | t">
          <tt-icon name="arrow" [size]="18" class="rotate-180" />
        </a>
        <div class="min-w-0 flex-1">
          <h1 class="h1">{{ 'receipt.why' | t }}</h1>
          <p class="mt-1 truncate text-[14px] text-muted">„{{ r.request }}“</p>
        </div>
        <div class="no-print flex shrink-0 gap-2">
          <a class="btn-ghost !min-h-10 max-sm:!px-3" [href]="pdfUrl(r.run_id)" download [attr.aria-label]="'receipt.pdfShort' | t"><tt-icon name="download" [size]="17" /><span class="max-sm:hidden">{{ 'receipt.pdfShort' | t }}</span></a>
          <button type="button" class="btn-ghost !min-h-10 max-sm:!px-3" (click)="printDoc()" [attr.aria-label]="'receipt.printShort' | t"><tt-icon name="print" [size]="17" /><span class="max-sm:hidden">{{ 'receipt.printShort' | t }}</span></button>
        </div>
      </header>

      @if (r.payment; as p) {
        <div class="sumbar mb-4">
          <div><span>{{ 'receipt.held' | t }}</span><b>{{ p.held | gel }} ₾</b></div>
          <div><span>{{ 'receipt.captured' | t }}</span><b class="text-ok">{{ p.captured | gel }} ₾</b></div>
          <div><span>{{ 'receipt.returned' | t }}</span><b>{{ p.returned | gel }} ₾</b></div>
          <div><span>{{ 'receipt.records' | t }}</span><b [class]="r.audit.chain.valid ? 'text-ok' : 'text-danger'">{{ r.audit.chain.valid ? ('receipt.intact' | t) : ('receipt.broken' | t) }}</b></div>
        </div>
      }

      <div class="grid gap-4 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        @if (r.cart; as c) {
          <section class="card p-5 sm:p-6">
            <p class="eyebrow">{{ 'receipt.whyShort' | t }}</p>
            <p class="mt-2 text-[16px] leading-relaxed">{{ c.rationale }}</p>
            <p class="mt-3 flex items-center gap-2 rounded-2xl bg-ok-soft px-3.5 py-2.5 text-[13.5px] text-ok">
              <tt-icon name="check" [size]="16" [stroke]="2.4" />{{ 'receipt.verified' | t: { score: c.binding.recomputed_score } }}
            </p>
            <ul class="mt-4 divide-y divide-line text-[14.5px]">
              @for (l of c.lines; track l.sku) {
                <li class="flex justify-between gap-3 py-2.5"><span class="min-w-0 truncate">{{ l.title }} <span class="text-muted">×{{ l.qty }}</span></span><span class="shrink-0 font-semibold">{{ l.unit_price | gel }} ₾</span></li>
              }
              <li class="flex justify-between gap-3 pt-3 font-bold"><span>{{ 'run.sum.total' | t }}</span><span>{{ c.total | gel }} ₾</span></li>
            </ul>
          </section>
        }

        <section class="card p-5 sm:p-6">
          <p class="eyebrow">{{ 'receipt.path' | t }}</p>
          <ol class="mt-4 space-y-4">
            @for (s of timeline(); track s.title) {
              <li class="flex gap-3">
                <span class="mt-0.5 grid size-7 shrink-0 place-items-center rounded-full" [class]="s.warn ? 'bg-warn-soft text-warn' : 'bg-ok text-white'">
                  <tt-icon [name]="s.warn ? 'alert' : 'check'" [size]="15" [stroke]="2.4" />
                </span>
                <span><b class="block text-[15px]">{{ s.title }}</b><span class="block text-[13px] text-muted">{{ s.detail }}</span></span>
              </li>
            } @empty {
              <li class="text-[14px] text-muted">{{ 'run.noMoney' | t }}</li>
            }
          </ol>
          <button type="button" class="btn-ghost no-print mt-5 w-full" (click)="proofOpen.set(true)"><tt-icon name="shield" [size]="16" />{{ 'receipt.proof' | t }}</button>
        </section>
      </div>

      <tt-sheet [heading]="'receipt.proof' | t" icon="shield" [wide]="true" [(open)]="proofOpen">
        <p class="text-[14px] text-muted">{{ 'receipt.proofLead' | t }}</p>
        @if (r.mandate; as m) { <p class="mt-3 rounded-2xl bg-paper px-4 py-3 text-[14px] italic">„{{ m.source_text }}“</p> }
        <dl class="mono mt-3 space-y-1.5 text-[12.5px] break-all text-muted">
          @if (r.mandate; as m) { <div><dt class="inline text-ink">{{ 'receipt.p.rules' | t }}</dt> {{ m.id }} v{{ m.version }} · {{ m.body_hash.slice(0, 22) }}…</div> }
          @if (r.intent; as i) { <div><dt class="inline text-ink">{{ 'receipt.p.request' | t }}</dt> {{ i.id }} · {{ i.parent_hash.slice(0, 18) }}…</div> }
          @if (r.cart; as c) {
            <div><dt class="inline text-ink">{{ 'receipt.p.cart' | t }}</dt> {{ c.id }} · {{ c.cart_hash.slice(0, 22) }}…</div>
            <div><dt class="inline text-ink">{{ 'receipt.p.score' | t }}</dt> {{ c.binding.recomputed_score }} / {{ c.agent_score }}@if (c.weights; as w) { · {{ w.price }}/{{ w.delivery }}/{{ w.quality }}/{{ w.trust }} }</div>
          }
          @if (r.payment; as p) {
            <div><dt class="inline text-ink">{{ 'receipt.p.payment' | t }}</dt> {{ p.id }} · {{ p.status }}</div>
            <div>{{ 'receipt.statement' | t: { extra: p.statement_extra ?? '—' } }}</div>
          }
        </dl>
        @if (r.payment?.solana; as sol) {
          <ul class="mt-4 divide-y divide-line">
            @for (tx of sol.transactions; track tx.signature) {
              <li class="flex items-start gap-3 py-2.5 text-[13px]">
                <tt-icon [name]="tx.kind === 'hold' ? 'lock' : 'check'" [size]="16" class="mt-0.5 text-gold-dark" />
                <span class="min-w-0 flex-1"><b class="block">{{ 'chain.' + tx.kind | t }} · {{ tx.amount_usdc }} USDC</b><span class="mono block break-all text-muted">{{ tx.signature.slice(0, 20) }}…</span></span>
                @if (tx.explorer) { <a class="shrink-0 text-gold-dark underline underline-offset-4" [href]="tx.explorer" target="_blank" rel="noopener noreferrer">{{ 'chain.explorer' | t }}</a> }
              </li>
            }
          </ul>
        }
        <p class="mt-4 text-[13px] font-medium" [class]="r.audit.chain.valid ? 'text-ok' : 'text-danger'">
          ✓ {{ 'receipt.p.records' | t: { n: r.audit.chain.length } }} · {{ r.audit.chain.valid ? ('audit.valid' | t) : ('audit.broken' | t: { seq: r.audit.chain.broken_at }) }}
        </p>
      </tt-sheet>
    } @else if (error()) {
      <p class="card max-w-xl p-5 text-[14px] text-danger" role="alert">{{ 'receipt.notFound' | t }}</p>
    }
  `,
})
export class ReceiptPage {
  private readonly api = inject(Api);
  private readonly i18n = inject(I18n);
  private readonly injector = inject(Injector);
  readonly id = input<string | undefined>(undefined); // receipt number (TZ-2026-000001) or run id (explanation)
  protected readonly receipt = signal<Receipt | null>(null);
  protected readonly doc = signal<ReceiptView | null>(null);
  protected readonly error = signal<Problem | null>(null);
  protected readonly proofOpen = signal(false);
  readonly print = input<string>(); // ?print=1 / ?pdf=1 from the receipts list
  readonly pdf = input<string>();

  constructor() {
    effect(() => {
      const id = this.id();
      this.receipt.set(null);
      this.doc.set(null);
      this.error.set(null);
      const fail = (e: unknown) => this.error.set(e as Problem);
      if (id && DOC_NUMBER.test(id)) {
        void firstValueFrom(this.api.document(id)).then((v) => {
          this.doc.set(v);
          if (untracked(this.print) || untracked(this.pdf)) afterNextRender(() => this.printDoc(), { injector: this.injector });
        }, fail);
      } else if (id) void firstValueFrom(this.api.receipt(id)).then((r) => this.receipt.set(r), fail);
    });
  }

  protected runOf(v: ReceiptView): string | null {
    return v.run_id;
  }

  protected readonly timeline = computed(() => {
    const r = this.receipt();
    if (!r) return [];
    const t = (k: string, p?: Record<string, string | number>) => this.i18n.t(k, p);
    const steps: { title: string; detail: string; warn?: boolean }[] = [];
    if (r.approval?.status === 'approved') {
      steps.push({ title: t('receipt.approvedBy'), detail: t('receipt.signedPlain') });
    }
    const sol = r.payment?.solana;
    if (r.payment && sol) {
      steps.push({ title: t('receipt.solHeld', { usdc: sol.held_usdc }), detail: `${t('rail.solana')} · ${r.payment.held} ₾` });
    } else if (r.payment) {
      steps.push({ title: t('receipt.bankHeld'), detail: t('receipt.heldPlain', { amount: r.payment.held }) });
    }
    if (r.delivery) {
      const got = r.delivery.delivered.map((d) => `${d.sku} ${d.qty}`).join(', ');
      steps.push({ title: t('receipt.delivered') + ': ' + t('receipt.verdict.' + r.delivery.verdict), detail: got, warn: r.delivery.verdict !== 'full' });
    }
    if (r.payment && Number(r.payment.captured) > 0) {
      const settle = sol?.transactions.find((x) => x.kind === 'settle');
      steps.push(
        settle
          ? { title: t('receipt.solSettled', { usdc: settle.amount_usdc }), detail: t('receipt.solReturned', { usdc: settle.refund_usdc }) }
          : { title: t('receipt.bankCaptured', { amount: r.payment.captured }), detail: t('receipt.autoReturn') },
      );
    }
    if (r.payment && Number(r.payment.captured) === 0 && Number(r.payment.returned) > 0) {
      steps.push({ title: t('receipt.allReturned', { amount: r.payment.returned }), detail: t('receipt.allReturnedSub') });
    }
    return steps;
  });

  /** Server-rendered PDF (spec §8 `?format=pdf`); the session cookie authorises the GET. */
  protected pdfUrl(runId: string): string {
    return `${API}/receipts/${encodeURIComponent(runId)}?format=pdf&lang=${this.i18n.lang()}`;
  }

  protected printDoc(): void {
    const v = this.doc();
    if (v) printAs(`TrustZenix-${v.document.number}`);
    else window.print();
  }
}
