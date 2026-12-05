import { ChangeDetectionStrategy, Component, OnInit, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { I18n, TPipe } from '../core/i18n';
import { ImportPreview, MerchantList, MerchantRow, Problem } from '../core/models';
import { Icon } from '../ui/icon';
import { Pager, slicePage } from '../ui/pager';
import { Sheet } from '../ui/sheet';
import { CompanyPath } from '../core/company';

const MAX_BYTES = 256 * 1024;
const TEMPLATE =
  'sku,title_ka,title_en,category,unit,price_gel,stock,delivery_days,quality,description\n' +
  'CROIS-12,კრუასანი ×12,Croissant x12,pastry,box,24.00,30,1,90,Butter croissant baked daily\n';

/**
 * Merchants · CSV → MCP (US-13, ADR-0013). A price list becomes an agent-ready MCP merchant: checked row by row,
 * scanned by the same firewall detectors, previewed, then hosted. The mandate still decides whether the agent may buy.
 */
@Component({
  selector: 'tt-merchants',
  imports: [CompanyPath, FormsModule, RouterLink, TPipe, Icon, Pager, Sheet],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <header class="ph">
      <div class="ph-text">
        <h1 class="ph-title">{{ 'merchants.title' | t }}</h1>
        <p class="ph-lead">{{ 'merchants.lead' | t }}</p>
      </div>
      <div class="ph-actions">
        <button type="button" class="btn-gold" (click)="adding.set(true)"><span aria-hidden="true">+</span>{{ 'merchants.add' | t }}</button>
      </div>
    </header>

    @if (error(); as e) {
      <div class="callout mb-4" data-tone="danger" role="alert"><tt-icon name="alert" [size]="17" />{{ problemText(e) }}</div>
    }
    @if (done(); as d) {
      <div class="callout mb-4" data-tone="gold" role="status">
        <tt-icon name="check" [size]="17" />
        <span>{{ 'merchants.done' | t }} <a class="font-semibold underline underline-offset-4" [routerLink]="'/mandate' | cpath">{{ 'merchants.toMandate' | t }}</a></span>
      </div>
    }

    <section class="panel" aria-labelledby="mr-h">
      <div class="panel-h">
        <h2 id="mr-h"><tt-icon name="store" [size]="17" />{{ 'merchants.registry' | t }}</h2>
        @if (list(); as l) {
          <span class="panel-meta">{{ 'merchants.planUse' | t: { n: l.entitlement.count, limit: l.entitlement.limit ?? '∞' } }}</span>
        }
      </div>
      <ul>
        @for (m of pageRows(); track m.id) {
          <li class="lrow">
            <span class="lrow-ico"><tt-icon name="store" [size]="18" /></span>
            <div class="min-w-0 flex-1">
              <p class="lrow-title">{{ name(m) }}</p>
              <p class="lrow-sub truncate">
                @if (m.products !== null) { {{ 'merchants.products' | t: { n: m.products } }} · }
                {{ cats(m) }}
              </p>
            </div>
            <div class="flex shrink-0 flex-col items-end gap-1.5 sm:flex-row sm:items-center sm:gap-5">
              <span class="trust max-sm:hidden" [attr.aria-label]="'merchants.trust' | t: { n: m.trust }" [title]="'merchants.trustTip' | t">
                {{ 'merchants.trustShort' | t }}
                <span class="meter" [attr.data-tone]="m.trust >= 80 ? 'ok' : m.trust >= 50 ? 'warn' : 'danger'"><i [style.width.%]="m.trust"></i></span>{{ m.trust }}
              </span>
              <span class="badge" [attr.data-tone]="m.allowed ? 'ok' : null">{{ (m.allowed ? 'merchants.inMandate' : 'merchants.notInMandate') | t }}</span>
            </div>
          </li>
        } @empty {
          <li class="empty"><span class="empty-ico"><tt-icon name="store" [size]="24" /></span><h3>{{ 'merchants.emptyTitle' | t }}</h3><p>{{ 'merchants.emptyText' | t }}</p></li>
        }
      </ul>
      <tt-pager [total]="list()?.merchants?.length ?? 0" [size]="pageSize" [(page)]="page" />
    </section>

    <!-- Adding a shop is its own focused task: file → details → check → publish -->
    <tt-sheet [heading]="'merchants.import' | t" icon="store" [wide]="true" [(open)]="adding">
          @if (list() && !list()!.entitlement.csv_import) {
            <div class="callout" data-tone="warn"><tt-icon name="lock" [size]="17" />{{ 'merchants.planNo' | t }}</div>
          } @else {
            <div class="flex flex-wrap items-center justify-between gap-2">
              <p class="min-w-0 flex-1 text-[13px] leading-relaxed text-muted">{{ 'merchants.importLead' | t }}</p>
              <button type="button" class="seg-btn !min-h-9" (click)="downloadTemplate()"><span class="inline-flex items-center gap-1.5"><tt-icon name="download" [size]="14" />{{ 'merchants.template' | t }}</span></button>
            </div>

            <p class="sec-label mt-4"><span class="text-gold-dark">1</span> · {{ 'merchants.stepFile' | t }}</p>
            <label class="flex cursor-pointer items-center gap-3 rounded-2xl border border-dashed border-gold/50 bg-gold-soft/40 px-4 py-3.5 transition hover:bg-gold-soft">
              <span class="grid size-9 shrink-0 place-items-center rounded-xl bg-white text-gold-dark"><tt-icon name="download" [size]="17" class="rotate-180" /></span>
              <span class="min-w-0 flex-1">
                <span class="block truncate text-[14px] font-semibold">{{ fileName() || ('merchants.chooseFile' | t) }}</span>
                <span class="block text-[12px] text-muted">{{ 'merchants.fileHint' | t }}</span>
              </span>
              <input type="file" accept=".csv,text/csv" class="sr-only" (change)="pick($event)" />
            </label>

            <p class="sec-label mt-4"><span class="text-gold-dark">2</span> · {{ 'merchants.stepDetails' | t }}</p>
            <div class="grid gap-2 sm:grid-cols-2">
              <input class="input" [placeholder]="'merchants.nameKa' | t" [attr.aria-label]="'merchants.nameKa' | t" maxlength="80" [ngModel]="nameKa()" (ngModelChange)="nameKa.set($event); preview.set(null)" />
              <input class="input" [placeholder]="'merchants.nameEn' | t" [attr.aria-label]="'merchants.nameEn' | t" maxlength="80" [ngModel]="nameEn()" (ngModelChange)="nameEn.set($event); preview.set(null)" />
              <input class="input mono sm:col-span-2" placeholder="GE00TB0000000000000000" [attr.aria-label]="'merchants.payee' | t" maxlength="22" [ngModel]="payee()" (ngModelChange)="setPayee($event)" />
            </div>
            <p class="mt-1.5 text-[12px] text-muted">{{ 'merchants.payeeHint' | t }}</p>

            <p class="sec-label mt-4"><span class="text-gold-dark">3</span> · {{ 'merchants.stepCheck' | t }}</p>
            <button type="button" class="btn-dark w-full" [disabled]="busy() || !ready()" (click)="check()">
              <tt-icon name="shield" [size]="17" />{{ 'merchants.check' | t }}
            </button>

            @if (preview(); as p) {
              <div class="mt-4 overflow-hidden rounded-2xl ring-1 ring-line" aria-live="polite">
                <p class="flex items-center gap-2 px-4 py-3 text-[14px] font-semibold" [class]="p.ok ? 'bg-ok-soft text-ok' : 'bg-danger-soft text-danger'">
                  <tt-icon [name]="p.ok ? 'check' : 'alert'" [size]="18" />
                  {{ (p.ok ? 'merchants.okSummary' : 'merchants.badSummary') | t: { n: p.products, e: p.errors.length } }}
                </p>
                <div class="p-4">
                  @if (p.ok && p.currency === 'USD') { <p class="text-[12.5px] text-muted">{{ 'merchants.usdNote' | t }}</p> }
                  @if (p.categories.length) {
                    <p class="mt-2 flex flex-wrap gap-1.5">@for (c of p.categories; track c) { <span class="badge" data-tone="gold" data-plain>{{ 'cat.' + c | t }}</span> }</p>
                  }
                  @if (p.errors.length) {
                    <ul class="max-h-48 space-y-1 overflow-y-auto text-[13px]">
                      @for (e of p.errors; track $index) {
                        <li class="flex gap-2"><span class="mono shrink-0 text-muted">{{ 'merchants.row' | t: { n: e.row } }}</span><span><b>{{ 'imp.field.' + e.field | t }}</b> — {{ 'imp.code.' + e.code | t }}</span></li>
                      }
                    </ul>
                  }
                  @if (p.warnings.length) {
                    <ul class="callout mt-3 flex-col !gap-1 !text-[12.5px]" data-tone="warn">
                      @for (w of p.warnings; track $index) { <li>{{ 'merchants.row' | t: { n: w.row } }} · {{ w.sku }} — {{ flags(w.flags) }}</li> }
                    </ul>
                  }
                  @if (p.ok && p.sample.length) {
                    <div class="-mx-1 mt-3 overflow-x-auto px-1">
                      <table class="w-full text-[13px]">
                        <thead class="text-left text-[11.5px] tracking-wide text-muted uppercase"><tr><th class="py-1.5 font-semibold">{{ 'merchants.code' | t }}</th><th class="py-1.5 font-semibold">{{ 'merchants.item' | t }}</th><th class="py-1.5 text-right font-semibold">{{ p.currency === 'USD' ? '$' : '₾' }}</th><th class="py-1.5 text-right font-semibold">{{ 'merchants.stock' | t }}</th></tr></thead>
                        <tbody>
                          @for (r of p.sample; track r.sku) {
                            <tr class="border-t border-line"><td class="mono py-1.5 pr-2">{{ r.sku }}</td><td class="py-1.5 pr-2">{{ i18n.lang() === 'ka' ? r.title_ka : r.title_en }}</td><td class="py-1.5 text-right tabular-nums">{{ r.price }}</td><td class="py-1.5 text-right tabular-nums">{{ r.stock }}</td></tr>
                          }
                        </tbody>
                      </table>
                    </div>
                    <button type="button" class="btn-gold mt-4 w-full" [disabled]="busy()" (click)="commit()">
                      <tt-icon name="check" [size]="17" />{{ 'merchants.commit' | t }}
                    </button>
                  }
                </div>
              </div>
            }
          }
    </tt-sheet>
  `,
})
export class MerchantsPage implements OnInit {
  private readonly api = inject(Api);
  protected readonly i18n = inject(I18n);
  protected readonly list = signal<MerchantList | null>(null);
  protected readonly csv = signal('');
  protected readonly fileName = signal('');
  protected readonly nameKa = signal('');
  protected readonly nameEn = signal('');
  protected readonly payee = signal('');
  protected readonly preview = signal<ImportPreview | null>(null);
  protected readonly done = signal<ImportPreview | null>(null);
  protected readonly busy = signal(false);
  protected readonly error = signal<Problem | null>(null);
  protected readonly ready = computed(
    () => !!this.csv() && this.nameKa().trim().length >= 2 && this.nameEn().trim().length >= 2 && /^GE\d{2}[A-Z]{2}\d{16}$/.test(this.payee()),
  );

  protected readonly adding = signal(false);
  protected readonly pageSize = 8;
  protected readonly page = signal(1);
  protected readonly pageRows = computed(() => slicePage(this.list()?.merchants ?? [], this.page(), this.pageSize));

  async ngOnInit(): Promise<void> {
    await this.act(async () => this.list.set(await firstValueFrom(this.api.merchants())));
  }

  protected setPayee(value: string): void {
    this.payee.set(value.toUpperCase().replace(/\s/g, ''));
    this.preview.set(null);
  }

  protected cats(m: MerchantRow): string {
    return (m.categories ?? []).map((c) => this.i18n.t('cat.' + c)).join(', ');
  }

  protected name(m: MerchantRow): string {
    return this.i18n.lang() === 'ka' ? m.name_ka : m.name_en;
  }

  protected flags(flags: string[]): string {
    return flags.map((f) => this.i18n.t('imp.flag.' + f)).join(', ');
  }

  protected problemText(e: Problem): string {
    const key = 'imp.problem.' + e.code;
    return this.i18n.has(key) ? this.i18n.t(key) : `${this.i18n.t('common.error')} ${e.code}`;
  }

  async pick(event: Event): Promise<void> {
    const file = (event.target as HTMLInputElement).files?.[0];
    this.preview.set(null);
    this.done.set(null);
    this.error.set(null);
    if (!file) return;
    if (file.size > MAX_BYTES) {
      this.error.set({ status: 413, code: 'too_large', detail: '' });
      return;
    }
    this.fileName.set(file.name);
    this.csv.set(await file.text());
  }

  downloadTemplate(): void {
    const url = URL.createObjectURL(new Blob(['﻿' + TEMPLATE], { type: 'text/csv;charset=utf-8' }));
    const a = Object.assign(document.createElement('a'), { href: url, download: 'trustzenix-price-list.csv' });
    a.click();
    URL.revokeObjectURL(url);
  }

  async check(): Promise<void> {
    await this.send(true);
  }

  async commit(): Promise<void> {
    await this.send(false);
  }

  private async send(dryRun: boolean): Promise<void> {
    await this.act(async () => {
      const body = { csv: this.csv(), name_ka: this.nameKa().trim(), name_en: this.nameEn().trim(), payee: this.payee(), dry_run: dryRun };
      try {
        const result = await firstValueFrom(this.api.importMerchant(body));
        if (dryRun) {
          this.preview.set(result);
          return;
        }
        this.preview.set(null);
        this.done.set(result);
        this.adding.set(false);
        this.list.set(await firstValueFrom(this.api.merchants()));
      } catch (e) {
        if ((e as Problem).code === 'csv_invalid') {
          this.preview.set(e as unknown as ImportPreview); // the problem carries the same row-by-row report
          return;
        }
        throw e;
      }
    });
  }

  private async act(fn: () => Promise<void>): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    try {
      await fn();
    } catch (e) {
      this.error.set(e as Problem);
    } finally {
      this.busy.set(false);
    }
  }
}
