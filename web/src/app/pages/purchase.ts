import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, DestroyRef, ElementRef, computed, effect, inject, input, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { GelPipe } from '../core/format';
import { I18n, TPipe } from '../core/i18n';
import { CheckResult, ComparisonRow, Problem, RunListItem, RunView } from '../core/models';
import { Session } from '../core/session';
import { SETTLED, statusTone } from '../core/status';
import { ApprovalCardView } from '../ui/approval-card';
import { Icon } from '../ui/icon';
import { Pager, slicePage } from '../ui/pager';
import { Sheet } from '../ui/sheet';
import { CompanyPath, CompanyState } from '../core/company';


@Component({
  selector: 'tt-purchase',
  imports: [CompanyPath, DatePipe, FormsModule, RouterLink, TPipe, GelPipe, Icon, ApprovalCardView, Pager, Sheet],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './purchase.html',
})
export class PurchasePage {
  private readonly api = inject(Api);
  private readonly router = inject(Router);
  private readonly company = inject(CompanyState);
  protected readonly i18n = inject(I18n);
  protected readonly session = inject(Session);

  readonly id = input<string | undefined>(undefined); // route param /purchase/:id
  readonly filterParam = input<string | undefined>(undefined, { alias: 'filter' }); // ?filter=blocked (from Home tiles)
  readonly newParam = input<string | undefined>(undefined, { alias: 'new' }); // ?new=1 focuses the composer
  private readonly newReq = viewChild<ElementRef<HTMLInputElement>>('newReq');
  protected readonly run = signal<RunView | null>(null);
  protected readonly recent = signal<RunListItem[]>([]);
  protected readonly request = signal('');
  protected readonly busy = signal(false);
  protected readonly error = signal<Problem | null>(null);
  private pollTimer: ReturnType<typeof setTimeout> | undefined;

  constructor() {
    inject(DestroyRef).onDestroy(() => clearTimeout(this.pollTimer));
    effect(() => {
      const id = this.id();
      clearTimeout(this.pollTimer);
      this.run.set(null);
      this.tab.set('compare');
      this.comparePageNo.set(1);
      if (id) void this.poll(id);
      else void this.loadRecent();
    });
    effect(() => {
      const f = this.filterParam();
      this.filter.set(this.filters.find((x) => x === f) ?? 'all');
    });
    effect(() => {
      if (this.newParam() && !this.id()) this.newReq()?.nativeElement.focus();
    });
  }

  protected readonly phases = computed(() => {
    const r = this.run();
    if (!r) return null;
    const searches = r.steps.filter((s) => s.kind === 'tool' && s.name === 'search_products');
    const offers = searches.reduce((n, s) => n + (parseInt(s.result, 10) || 0), 0);
    const flags = r.steps.filter((s) => s.kind === 'firewall').reduce((n, s) => n + (parseInt(s.result, 10) || 0), 0);
    return {
      search: { done: searches.length > 0, merchants: new Set(searches.map((s) => s.merchant)).size, offers },
      quarantine: { done: r.steps.some((s) => s.kind === 'firewall'), flags },
      compare: { done: r.comparison.length > 0, n: r.comparison.filter((c) => c.eligible).length },
    };
  });

  protected readonly bindingText = computed(() => {
    const b = this.run()?.cart?.binding;
    if (!b) return null;
    if (b.status === 'bound') return this.i18n.t('binding.bound', { rank: b.rank, gap: b.gap });
    if (b.status === 'drift') return this.i18n.t('binding.drift', { best: (b.best_index ?? 0) + 1, gap: b.gap });
    return this.i18n.t('binding.violated', { reasons: b.reasons.join('; ') });
  });

  protected readonly tabs = ['compare', 'checks', 'how'] as const;
  protected readonly tab = signal<(typeof this.tabs)[number]>('compare');
  protected readonly comparePageNo = signal(1);
  protected readonly approvalOpen = signal(false);
  protected readonly comparePage = computed(() => slicePage(this.run()?.comparison ?? [], this.comparePageNo(), 4));
  protected readonly checksPassed = computed(() => (this.run()?.policy?.checks ?? []).filter((c) => c.status === 'pass').length);
  protected readonly checksFailed = computed(() => (this.run()?.policy?.checks ?? []).filter((c) => c.status === 'fail').length);

  protected checkText(c: CheckResult): string {
    const key = 'policy.' + c.code;
    return this.i18n.has(key) ? this.i18n.t(key, c.params) : this.i18n.t('run.checkFailed');
  }

  /** Bank status in plain words; unknown statuses never show raw codes. */
  protected payText(status: string): string {
    const key = 'paystat.' + status;
    return this.i18n.has(key) ? this.i18n.t(key) : this.i18n.t('paystat.other');
  }

  protected problemText(e: Problem): string {
    return this.i18n.has('reason.' + e.code) ? this.i18n.t('reason.' + e.code) : this.i18n.t('common.error');
  }

  protected readonly statusTone = computed(() => statusTone(this.run()?.status));
  protected readonly tone = statusTone;
  protected readonly filters = ['all', 'completed', 'blocked', 'attacks'] as const;
  protected readonly filter = signal<(typeof this.filters)[number]>('all');
  protected readonly shown = computed(() => {
    const f = this.filter();
    return this.recent().filter((r) =>
      f === 'all' ? true : f === 'attacks' ? !!r.attack : !r.attack && r.status === f,
    );
  });

  protected readonly reasonText = computed(() => {
    const reason = this.run()?.blocked_reason;
    if (!reason) return null;
    if (reason.startsWith('policy:')) {
      const layer = reason.slice(7);
      const label = this.i18n.has('layer.' + layer) ? this.i18n.t('layer.' + layer) : this.i18n.t('check.' + layer);
      return this.i18n.t('reason.policy', { layer: label });
    }
    if (this.i18n.has('reason.' + reason)) return this.i18n.t('reason.' + reason);
    const prefix = reason.split(':')[0]; // e.g. bank_rejected:InvalidRecId → the plain bank_rejected text
    return this.i18n.has('reason.' + prefix) ? this.i18n.t('reason.' + prefix) : this.i18n.t('reason.other');
  });

  protected merchantLabel(row: ComparisonRow): string {
    const lang = this.i18n.lang();
    return row.merchants.map((m) => (lang === 'ka' ? m.ka : m.en)).join(' + ');
  }

  protected basketLabel(row: ComparisonRow): string {
    const cart = this.run()?.cart;
    if (row.chosen && cart) return cart.lines.map((l) => `${this.i18n.t('cat.' + l.category)} ×${l.qty}`).join(', ');
    return this.i18n.t(row.merchants.length > 1 ? 'basket.split' : 'basket.full');
  }

  protected useExample(): void {
    this.request.set(this.i18n.t('purchase.example'));
  }

  async submit(): Promise<void> {
    const text = this.request().trim();
    if (!text || this.busy()) return;
    this.busy.set(true);
    this.error.set(null);
    try {
      const { run_id } = await firstValueFrom(this.api.startRun(text, this.i18n.lang()));
      this.request.set('');
      await this.router.navigate(this.company.link(['/purchase', run_id]));
    } catch (e) {
      this.error.set(e as Problem);
    } finally {
      this.busy.set(false);
    }
  }

  async approve(e: { id: string; otp: string | null }): Promise<void> {
    await this.act(() => firstValueFrom(this.api.approve(e.id, e.otp)));
  }

  async reject(id: string): Promise<void> {
    await this.act(() => firstValueFrom(this.api.reject(id, 'rejected in the app')));
  }

  /** US-17: the owner decided in the bank app. */
  async onBankDecision(): Promise<void> {
    await this.act(async () => undefined);
  }

  private async act(fn: () => Promise<unknown>): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    try {
      await fn();
    } catch (e) {
      this.error.set(e as Problem);
    } finally {
      this.busy.set(false);
      const id = this.id();
      if (id) {
        clearTimeout(this.pollTimer);
        await this.poll(id);
      }
      void this.session.refresh();
    }
  }

  private async poll(id: string): Promise<void> {
    try {
      const view = await firstValueFrom(this.api.run(id));
      if (this.id() !== id) return;
      this.run.set(view);
      this.session.budget.set(view.budget);
      this.pollTimer = setTimeout(() => void this.poll(id), SETTLED.has(view.status) ? 5000 : 1000);
    } catch (e) {
      this.error.set(e as Problem);
      this.pollTimer = setTimeout(() => void this.poll(id), 3000);
    }
  }

  private async loadRecent(): Promise<void> {
    try {
      const res = await firstValueFrom(this.api.runs(50));
      this.recent.set(res.runs);
    } catch {
      this.recent.set([]);
    }
  }
}
