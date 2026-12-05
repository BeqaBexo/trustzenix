import { DatePipe } from '@angular/common';
import { HttpClient } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, computed, effect, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { CompanyPath, CompanyState } from '../core/company';
import { I18n, TPipe } from '../core/i18n';
import { JrRequest } from '../core/journal';
import { Icon } from './icon';

interface Overview {
  requests: Record<string, number>;
  candidates: Record<string, number>;
  open_budgets: { currency: string; amount: string }[];
  active: JrRequest[];
  recent: { ts: string; actor_type: string; type: string; data: Record<string, unknown>; text_key: string; number: string; request_id: number }[];
  last_agent_activity: string | null;
}

/**
 * What the agent is doing in this industry right now (ADR-0023 item 5): how many requests it searches, watches
 * or has answers for, what it found, the budgets still open, the most urgent work and the latest events.
 */
@Component({
  selector: 'tt-industry-overview',
  imports: [DatePipe, RouterLink, TPipe, Icon, CompanyPath],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (data(); as o) {
      <dl class="ov-kpis">
        @for (k of kpis(); track k.key) {
          <div class="ov-kpi" [attr.data-tone]="k.tone">
            <dt>{{ ('ov.kpi.' + k.key) | t }}</dt>
            <dd>{{ k.value }}</dd>
          </div>
        }
      </dl>
      <div class="mt-4 grid gap-4 lg:grid-cols-2">
        <section class="ind-card" aria-labelledby="ov-active">
          <header class="ind-card-h"><h2 id="ov-active" class="ind-h">{{ 'ov.active' | t }}</h2><a class="ind-link" [routerLink]="'/journal' | cpath">{{ 'ov.toJournal' | t }}<tt-icon name="arrow" [size]="14" /></a></header>
          <ul class="grid gap-1.5">
            @for (r of o.active; track r.id) {
              <li>
                <a class="ov-row" [routerLink]="('/journal/' + r.id) | cpath">
                  <span class="jr-prio" [attr.data-p]="r.priority"></span>
                  <span class="mono shrink-0 text-[12.5px] text-muted">{{ r.number }}</span>
                  <span class="min-w-0 flex-1 truncate font-semibold">{{ r.title }}</span>
                  <span class="jr-status" [attr.data-s]="r.status">{{ ('jr.st.' + r.status) | t }}</span>
                </a>
              </li>
            } @empty {
              <li class="py-4 text-[13.5px] text-muted">{{ 'ov.nothingActive' | t }}</li>
            }
          </ul>
        </section>
        <section class="ind-card" aria-labelledby="ov-recent">
          <header class="ind-card-h">
            <h2 id="ov-recent" class="ind-h">{{ 'ov.recent' | t }}</h2>
            @if (o.last_agent_activity) { <span class="text-[12px] text-muted">{{ 'ov.agentLast' | t: { t: (o.last_agent_activity | date: 'dd.MM HH:mm') ?? '' } }}</span> }
          </header>
          <ol class="jr-timeline !gap-2.5">
            @for (e of o.recent; track $index) {
              <li>
                <span class="jr-tl-dot" [attr.data-actor]="e.actor_type" aria-hidden="true"></span>
                <a class="min-w-0 hover:underline" [routerLink]="('/journal/' + e.request_id) | cpath">
                  <p class="truncate text-[13.5px] text-ink"><span class="mono text-muted">{{ e.number }}</span> · {{ text(e) }}</p>
                  <p class="text-[12px] text-muted">{{ e.ts | date: 'dd.MM HH:mm' }}</p>
                </a>
              </li>
            } @empty {
              <li class="text-[13.5px] text-muted">{{ 'ov.noEvents' | t }}</li>
            }
          </ol>
        </section>
      </div>
    }
  `,
})
export class IndustryOverview {
  private readonly http = inject(HttpClient);
  private readonly company = inject(CompanyState);
  private readonly i18n = inject(I18n);
  protected readonly data = signal<Overview | null>(null);

  protected readonly kpis = computed(() => {
    const o = this.data();
    if (!o) return [];
    const r = (...st: string[]) => st.reduce((n, s) => n + (o.requests[s] ?? 0), 0);
    const c = (...st: string[]) => st.reduce((n, s) => n + (o.candidates[s] ?? 0), 0);
    const budget = o.open_budgets.map((b) => `${b.amount.replace(/\.00$/, '')} ${b.currency}`).join(' · ') || '—';
    return [
      { key: 'searching', value: r('SUBMITTED', 'SEARCHING'), tone: 'gold' },
      { key: 'watching', value: r('WATCHING'), tone: 'gold' },
      { key: 'ready', value: r('CANDIDATES_READY', 'PARTIALLY_FULFILLED'), tone: 'blue' },
      { key: 'fulfilled', value: r('FULFILLED'), tone: 'ok' },
      { key: 'found', value: c('NEW', 'SELECTED', 'REJECTED'), tone: null },
      { key: 'chosen', value: `${c('SELECTED')} / ${c('REJECTED')}`, tone: null },
      { key: 'budget', value: budget, tone: null },
    ];
  });

  constructor() {
    effect(() => {
      if (this.company.slug()) void this.load();
    });
  }

  private async load(): Promise<void> {
    this.data.set(await firstValueFrom(this.http.get<Overview>('/api/journal/overview')));
  }

  protected text(e: Overview['recent'][number]): string {
    const params = Object.fromEntries(Object.entries(e.data ?? {}).map(([k, v]) => [k, String(v ?? '')]));
    params['n'] = String(e.data?.['revision'] ?? e.data?.['line'] ?? '');
    return this.i18n.t(e.text_key, params);
  }
}
