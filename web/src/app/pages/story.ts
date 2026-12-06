import { HttpClient, HttpHeaders } from '@angular/common/http';
import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, DestroyRef, OnInit, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { CompanyPath } from '../core/company';
import { ContentTexts, DbTextPipe } from '../core/content';
import { gel, minorToGel } from '../core/format';
import { GuardApi, Tx, txTone } from '../core/guard';
import { I18n, TPipe } from '../core/i18n';
import { JournalApi, JrEvent } from '../core/journal';

interface StoryOverview {
  texts: Record<string, Record<string, string>>;
  available: boolean;
  steps: string[];
  requests: number[];
}

/**
 * "The agent at work" (ADR-0028 §E): one button starts the demo story, then the screen follows the real flow
 * live — the journal request's events, each line's payment with its status, and a checklist of the payment
 * paths shown so far (0 / 110 hold / 120 / 313 + release / the waiting one paid / refund). It only reads; every
 * action (approve, reject, refund) is on the transaction's own page, behind the usual checks.
 */
@Component({
  selector: 'tt-story',
  imports: [DatePipe, RouterLink, CompanyPath, DbTextPipe, TPipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <header class="ph">
      <div class="ph-text">
        <h1 class="ph-title">{{ 'story.title' | dt }}</h1>
        <p class="ph-lead">{{ 'story.lead' | dt }}</p>
      </div>
      <div class="ph-actions">
        @if (data()?.available) {
          <button type="button" class="btn-dark" [disabled]="busy()" (click)="start()">
            {{ (busy() ? 'story.starting' : requestId() ? 'story.again' : 'story.start') | dt }}
          </button>
        }
      </div>
    </header>

    @if (failed()) { <div class="callout mb-4" data-tone="danger" role="alert">{{ 'story.err' | dt }}</div> }
    @if (data(); as d) {
      @if (!d.available) {
        <p class="callout mb-4">{{ (d.steps.length ? 'story.notDemo' : 'story.none') | dt }}</p>
      } @else if (!requestId()) {
        <p class="mb-3 text-[12.5px] text-muted">{{ 'story.fresh' | dt }}</p>
      }

      <div class="story-grid">
        <ol class="story-steps" [attr.aria-label]="'story.title' | dt">
          @for (s of d.steps; track s; let i = $index) {
            <li [attr.data-done]="done().has(s)">
              <span class="story-n" aria-hidden="true">{{ done().has(s) ? '✓' : i + 1 }}</span>
              <span>{{ 'story.step.' + s | dt }}</span>
            </li>
          }
        </ol>

        @if (requestId(); as rid) {
          <section class="story-live">
            <div class="flex items-center justify-between gap-2">
              <h2 class="tx-panel-title !mb-0">{{ 'story.lines' | dt }}</h2>
              <a class="nr-link" [routerLink]="('/journal/' + rid) | cpath">{{ 'story.open' | dt }}</a>
            </div>
            <ul class="mt-2 grid gap-2">
              @for (t of txs(); track t.id) {
                <li>
                  <a class="story-tx" [routerLink]="('/transactions/' + t.id) | cpath">
                    <span class="min-w-0 flex-1">
                      <span class="block truncate font-semibold text-ink">{{ 'jr.cand.line' | t: { n: t.line_no } }} · {{ t.title }}</span>
                      <span class="block text-[12px] text-muted">{{ t.qty }} × · {{ ('tx.rail.' + t.rail) | t }}@if (t.bank_status) { · {{ t.bank_status }} }</span>
                    </span>
                    <span class="shrink-0 text-right">
                      <span class="block font-semibold tabular-nums">{{ money(t.amount_minor) }}</span>
                      <span class="jr-status" [attr.data-s]="tone(t.status)">{{ t.status }} · {{ ('tx.st.' + t.status) | t }}</span>
                    </span>
                  </a>
                </li>
              } @empty {
                <li class="text-[13px] text-muted">{{ 'story.waiting' | dt }}</li>
              }
            </ul>
            <h2 class="tx-panel-title mt-4">{{ 'story.timeline' | dt }}</h2>
            <ol class="jr-timeline">
              @for (e of events(); track $index) {
                <li>
                  <span class="jr-tl-dot" [attr.data-actor]="e.actor_type" aria-hidden="true"></span>
                  <div class="min-w-0">
                    <p class="text-[13.5px] text-ink">{{ say(e) }}</p>
                    <p class="text-[12px] text-muted">{{ ('jr.actor.' + e.actor_type) | t }} · {{ e.ts | date: 'HH:mm:ss' }}</p>
                  </div>
                </li>
              }
            </ol>
          </section>
        }
      </div>
    }
  `,
})
export class StoryPage implements OnInit {
  private readonly http = inject(HttpClient);
  private readonly journal = inject(JournalApi);
  private readonly guard = inject(GuardApi);
  private readonly text = inject(ContentTexts);
  private readonly i18n = inject(I18n);
  protected readonly data = signal<StoryOverview | null>(null);
  protected readonly requestId = signal<number | null>(null);
  protected readonly txs = signal<Tx[]>([]);
  protected readonly events = signal<JrEvent[]>([]);
  protected readonly busy = signal(false);
  protected readonly failed = signal(false);

  /** Which steps the real data already shows (never a wish: only what the server reports). */
  protected readonly done = computed(() => {
    const ev = new Set(this.events().map((e) => e.type));
    const txs = this.txs();
    const logs = (t: Tx) => new Set((t.log ?? []).map((l) => l.event));
    const has = (f: (t: Tx) => boolean) => txs.some(f);
    const out = new Set<string>();
    if (this.requestId()) out.add('upload');
    if (ev.has('search_started')) out.add('search');
    if (ev.has('analysis_ready')) out.add('analysis');
    if (has((t) => t.status === 0 && !logs(t).has('waiting_global_limit'))) out.add('paid');
    if (has((t) => logs(t).has('amount_held'))) out.add('hold').add('hold_one');
    if (has((t) => t.status === 0 && logs(t).has('amount_held'))) out.add('approved');
    if (has((t) => logs(t).has('waiting_global_limit'))) out.add('wait');
    if (has((t) => t.status === 313 && t.reason === 'rejected_by_user')) out.add('reject');
    if (has((t) => t.bank_status === 'Released')) out.add('released');
    if (has((t) => t.status === 0 && logs(t).has('waiting_global_limit'))) out.add('waited_paid');
    if (has((t) => t.bank_status === 'Returned')) out.add('refund');
    return out;
  });

  constructor() {
    const timer = setInterval(() => void this.refresh(), 3000); // the workers move the story on by themselves
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
  }

  async ngOnInit(): Promise<void> {
    try {
      const d = await firstValueFrom(this.http.get<StoryOverview>('/api/story'));
      this.text.merge(d.texts);
      this.data.set(d);
      this.requestId.set(d.requests.at(-1) ?? null);
      await this.refresh();
    } catch {
      this.failed.set(true);
    }
  }

  protected async start(): Promise<void> {
    this.busy.set(true);
    this.failed.set(false);
    try {
      const headers = new HttpHeaders({ 'Idempotency-Key': crypto.randomUUID() });
      const r = await firstValueFrom(this.http.post<{ request_id: number }>('/api/story/start', {}, { headers }));
      this.requestId.set(r.request_id);
      this.txs.set([]);
      this.events.set([]);
      await this.refresh();
    } catch {
      this.failed.set(true);
    } finally {
      this.busy.set(false);
    }
  }

  private async refresh(): Promise<void> {
    const id = this.requestId();
    if (!id) return;
    try {
      const [events, list] = await Promise.all([
        firstValueFrom(this.journal.events(id)),
        firstValueFrom(this.guard.list({ request_id: id })),
      ]);
      const full = await Promise.all(list.items.map((t) => firstValueFrom(this.guard.get(t.id))));
      this.events.set(events.items.slice().reverse());
      this.txs.set(full.sort((a, b) => a.line_no - b.line_no));
    } catch {
      /* the next tick tries again; the page keeps what it showed */
    }
  }

  protected say(e: JrEvent): string {
    const params = Object.fromEntries(Object.entries(e.data ?? {}).map(([k, v]) => [k, String(v ?? '')]));
    params['n'] = String(e.data?.['revision'] ?? e.data?.['line'] ?? '');
    return this.i18n.t(e.text_key, params);
  }

  protected tone(status: number): string {
    return txTone(status);
  }

  protected money(minor: string | number): string {
    return `${gel(minorToGel(Number(minor)))} ₾`;
  }
}
