import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { I18n, TPipe } from '../core/i18n';
import { HomeAlert, Overview, PeriodStats, Problem, StatsPeriod } from '../core/models';
import { Session } from '../core/session';
import { SETTLED, statusTone } from '../core/status';
import { Icon } from '../ui/icon';
import { TrustPipeline } from '../ui/trust-pipeline';
import { CompanyPath } from '../core/company';

/** Home (ADR-0010): the overall picture first — latest purchase, new task, what needs you, this month. */
@Component({
  selector: 'tt-home',
  imports: [CompanyPath, DatePipe, RouterLink, TPipe, Icon, TrustPipeline],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './home.html',
})
export class HomePage {
  private readonly api = inject(Api);
  protected readonly i18n = inject(I18n);
  protected readonly session = inject(Session);

  protected readonly data = signal<Overview | null>(null);
  protected readonly error = signal<Problem | null>(null);
  protected readonly tone = statusTone;
  protected readonly alertIcon: Record<HomeAlert['kind'], string> = {
    agent_stopped: 'stop',
    approval: 'user',
    payment_failed: 'card',
    security_block: 'shield',
    delivery: 'truck',
    no_mandate: 'rules',
    mandate_expiring: 'clock',
    budget_low: 'alert',
  };

  // Period for the numbers: this month (from /overview), this year, or a custom date range
  protected readonly periods: StatsPeriod[] = ['month', 'year', 'range'];
  protected readonly period = signal<StatsPeriod>('month');
  protected readonly from = signal(this.isoDay(-30));
  protected readonly to = signal(this.isoDay(0));
  private readonly picked = signal<PeriodStats | null>(null);
  protected readonly numbers = computed(() => (this.period() === 'month' ? this.data()?.month : this.picked()) ?? null);
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor() {
    inject(DestroyRef).onDestroy(() => clearTimeout(this.timer));
    void this.load();
  }

  protected setPeriod(p: StatsPeriod): void {
    this.period.set(p);
    if (p !== 'month') void this.loadStats();
  }

  protected setRange(which: 'from' | 'to', value: string): void {
    (which === 'from' ? this.from : this.to).set(value);
    if (this.from() && this.to() && this.from() <= this.to()) void this.loadStats();
  }

  private async loadStats(): Promise<void> {
    const p = this.period();
    try {
      const s = await firstValueFrom(p === 'range' ? this.api.stats(p, this.from(), this.to()) : this.api.stats(p));
      if (this.period() === p) this.picked.set(s);
    } catch (e) {
      this.error.set(e as Problem);
    }
  }

  private isoDay(offset: number): string {
    const d = new Date();
    d.setDate(d.getDate() + offset);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  }

  private async load(): Promise<void> {
    let live = false;
    try {
      const o = await firstValueFrom(this.api.overview());
      this.data.set(o);
      this.session.budget.set(o.budget);
      live = !!o.latest_run && !SETTLED.has(o.latest_run.status);
    } catch (e) {
      this.error.set(e as Problem);
    }
    this.timer = setTimeout(() => void this.load(), live ? 1500 : 10000);
  }
}
