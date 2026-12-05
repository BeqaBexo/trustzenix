import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, inject, input } from '@angular/core';

import { GelPipe } from '../core/format';
import { I18n, TPipe } from '../core/i18n';
import { ReceiptView } from '../core/models';
import { Icon } from './icon';
import { Wordmark } from './wordmark';

/**
 * A receipt as a document (ADR-0011): who paid whom, for what, how much, when, how it was authorised,
 * the NBG equivalent and the integrity proof. Prints as a clean A4 page.
 */
@Component({
  selector: 'tt-receipt-document',
  imports: [DatePipe, GelPipe, TPipe, Icon, Wordmark],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @let d = view().document;
    @let i = view().integrity;
    <article class="rdoc" [attr.aria-label]="('doc.kind.' + d.kind | t) + ' ' + d.number">
      <header class="rdoc-head">
        <div>
          <tt-wordmark tone="light" class="text-[20px]" />
          <p class="mt-0.5 text-[12px] text-muted">Agent Trust Layer</p>
        </div>
        <div class="text-right">
          <p class="rdoc-kind">{{ 'doc.kind.' + d.kind | t }}</p>
          <p class="mono mt-0.5 text-[15px] font-semibold">№ {{ d.number }}</p>
        </div>
      </header>

      <div class="rdoc-meta">
        <div><span>{{ 'doc.operationAt' | t }}</span><b>{{ d.operation_at | date: 'dd.MM.yyyy · HH:mm' : '+0400' }}</b></div>
        <div><span>{{ 'doc.issuedAt' | t }}</span><b>{{ d.issued_at | date: 'dd.MM.yyyy · HH:mm' : '+0400' }}</b></div>
        <div>
          <span>{{ 'doc.status' | t }}</span>
          <b [class]="i.valid ? 'text-ok' : 'text-danger'">{{ (i.valid ? 'doc.valid' : 'doc.tampered') | t }}</b>
        </div>
      </div>

      <!-- Amount, first: what the reader looks for -->
      <section class="rdoc-amount">
        <p>{{ (d.kind === 'refund' ? 'doc.refunded' : 'doc.charged') | t }}</p>
        <b>{{ mainAmount() | gel }} ₾</b>
        @if (view().equivalents.length) {
          <span class="rdoc-eq">
            @for (e of view().equivalents; track e.code) {
              <span>≈ {{ e.amount }} {{ e.code }}</span>
            }
          </span>
        }
      </section>

      <section class="rdoc-grid">
        <div>
          <h3>{{ 'doc.payer' | t }}</h3>
          <p class="font-semibold">{{ name(d.payer.name_ka, d.payer.name_en) }}</p>
          @if (d.payer.representative) {
            <p class="text-muted">{{ 'doc.representative' | t }}: {{ d.payer.representative }}</p>
          }
        </div>
        <div>
          <h3>{{ (d.kind === 'refund' ? 'doc.refundFrom' : 'doc.seller') | t }}</h3>
          @if (d.seller; as s) {
            <p class="font-semibold">{{ name(s.name_ka, s.name_en) }}</p>
            @if (s.iban) {
              <p class="mono text-muted">IBAN {{ s.iban }}</p>
            }
          } @else {
            <p class="font-semibold">{{ 'doc.bankCheck' | t }}</p>
          }
        </div>
      </section>

      <div class="rdoc-body">
      <div class="min-w-0">
      <section class="rdoc-sec">
        <h3>{{ 'doc.purpose' | t }}</h3>
        <p>{{ purpose() }}</p>
        @if (d.purpose.request) {
          <p class="mt-1 text-[13px] text-muted italic">„{{ d.purpose.request }}“</p>
        }
      </section>

      @if (d.lines.length) {
        <section class="rdoc-sec overflow-x-auto">
          <table class="rdoc-table">
            <thead>
              <tr>
                <th>{{ 'doc.item' | t }}</th>
                <th class="text-right">{{ 'doc.qty' | t }}</th>
                <th class="text-right">{{ 'doc.unit' | t }}</th>
                <th class="text-right">{{ 'doc.sum' | t }}</th>
              </tr>
            </thead>
            <tbody>
              @for (l of d.lines; track l.sku) {
                <tr>
                  <td>
                    <span class="block font-medium">{{ 'cat.' + l.category | t }}</span>
                    <span class="block text-[12px] text-muted">{{ l.title }}</span>
                  </td>
                  <td class="text-right whitespace-nowrap">
                    {{ l.qty }}
                    @if (l.qty !== l.ordered) {
                      <span class="block text-[11.5px] text-warn">{{ 'doc.ofOrdered' | t: { n: l.ordered } }}</span>
                    }
                  </td>
                  <td class="text-right whitespace-nowrap">{{ l.unit_price | gel }}</td>
                  <td class="text-right font-semibold whitespace-nowrap">{{ l.sum | gel }}</td>
                </tr>
              }
            </tbody>
          </table>
        </section>
      }
      </div>

      <section class="rdoc-sec rdoc-side">
        <dl class="rdoc-totals">
          @if (d.amounts.held) {
            <div><dt>{{ 'doc.held' | t }}</dt><dd>{{ d.amounts.held | gel }} ₾</dd></div>
          }
          @if (d.amounts.released && d.amounts.released !== '0.00') {
            <div><dt>{{ 'doc.released' | t }}</dt><dd>{{ d.amounts.released | gel }} ₾</dd></div>
          }
          @if (d.amounts.returned) {
            <div><dt>{{ 'doc.returned' | t }}</dt><dd>{{ d.amounts.returned | gel }} ₾</dd></div>
          }
          <div class="rdoc-total"><dt>{{ (d.kind === 'refund' ? 'doc.refunded' : 'doc.charged') | t }}</dt><dd>{{ mainAmount() | gel }} ₾</dd></div>
          @for (e of view().equivalents; track e.code) {
            <div class="text-muted">
              <dt>{{ 'doc.equivalent' | t: { code: e.code } }}</dt>
              <dd>{{ e.amount }} {{ e.code }}</dd>
            </div>
          }
        </dl>
        @if (view().equivalents.length) {
          <p class="mt-2 text-[12px] text-muted">
            {{ 'doc.fxNote' | t }}
            @for (e of view().equivalents; track e.code) {
              · {{ e.quantity }} {{ e.code }} = {{ e.rate }} ₾ ({{ e.rate_date | date: 'dd.MM.yyyy' }})
            }
          </p>
        }
      </section>
      </div>

      <section class="rdoc-grid">
        <div>
          <h3>{{ 'doc.method' | t }}</h3>
          @if (d.method.card) {
            <p>{{ 'doc.card' | t }} <b>{{ d.method.card }}</b></p>
          }
          <p class="text-muted">{{ 'doc.rail' | t }}: {{ 'doc.rail.' + d.method.rail | t }}</p>
          @if (d.method.bank_ref) {
            <p class="mono text-muted">{{ 'doc.bankRef' | t }} {{ d.method.bank_ref }}</p>
          }
        </div>
        <div>
          <h3>{{ 'doc.authorization' | t }}</h3>
          @if (d.authorization.initiated_by === 'agent') {
            <p>{{ 'doc.byAgent' | t: { mandate: d.authorization.mandate ?? '—' } }}</p>
            @if (d.authorization.approved) {
              <p class="text-muted">
                {{ 'doc.approvedBy' | t: { who: d.payer.representative ?? '—', channel: 'channel.' + (d.authorization.approval_channel ?? 'web') | t } }}
                · {{ d.authorization.approved_at | date: 'dd.MM.yyyy HH:mm' : '+0400' }}
              </p>
            } @else {
              <p class="text-muted">{{ 'doc.autoApproved' | t }}</p>
            }
          } @else {
            <p>{{ 'doc.byOwner' | t: { who: d.payer.representative ?? '—' } }}</p>
          }
          @if (d.delivery; as dl) {
            <p class="text-muted">{{ 'doc.delivery.' + dl.verdict | t }}</p>
          }
        </div>
      </section>

      <footer class="rdoc-foot">
        <p class="flex items-start gap-2">
          <tt-icon [name]="i.valid ? 'check' : 'alert'" [size]="15" [class]="i.valid ? 'mt-0.5 text-ok' : 'mt-0.5 text-danger'" />
          <span>
            {{ 'doc.integrity' | t: { seq: i.audit_seq ?? '—' } }}
            <span class="mono block break-all">{{ i.hash }}</span>
          </span>
        </p>
        <p class="mt-3">{{ 'doc.legal' | t }}</p>
      </footer>
    </article>
  `,
})
export class ReceiptDocument {
  private readonly i18n = inject(I18n);
  readonly view = input.required<ReceiptView>();

  protected readonly mainAmount = computed(() => {
    const a = this.view().document.amounts;
    return a.refunded ?? a.charged ?? '0.00';
  });

  protected readonly purpose = computed(() => {
    const d = this.view().document;
    const t = (k: string, p?: Record<string, string | number>) => this.i18n.t(k, p);
    if (d.kind === 'verification') return t('doc.purpose.verification');
    if (d.kind === 'refund') {
      return t('doc.purpose.refund', { receipt: d.purpose.original_receipt ?? '—', reason: d.purpose.reason ?? '' });
    }
    const cats = (d.purpose.categories ?? []).map((c) => t('cat.' + c)).join(', ');
    const seller = d.seller ? this.name(d.seller.name_ka, d.seller.name_en) : '';
    return t('doc.purpose.payment', { items: cats, seller, order: d.purpose.order_id ?? '—' });
  });

  protected name(ka: string | null, en: string | null): string {
    return (this.i18n.lang() === 'ka' ? ka || en : en || ka) ?? '—';
  }
}
