import { HttpClient } from '@angular/common/http';
import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, OnInit, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { CompanyPath } from '../core/company';
import { ContentTexts, DbTextPipe } from '../core/content';
import { TPipe } from '../core/i18n';
import { AuditPanel } from '../ui/audit-panel';
import { Icon } from '../ui/icon';

interface CheckResult {
  code: string;
  stopped: boolean;
  layer: string;
}

interface Overview {
  texts: Record<string, Record<string, string>>;
  checks: string[];
  last: { at: string; stopped: number; total: number; failed: string[] } | null;
}

/**
 * Protection check (ADR-0029): attacks on today's flow (journal → agent → analysis → Guard → payment), each
 * sent at the exact layer that must stop it, with the layer that did. Safe anywhere: nothing is bought, the
 * run is audited. Which checks run and every word on the screen come from the database.
 */
@Component({
  selector: 'tt-security',
  imports: [DatePipe, RouterLink, CompanyPath, DbTextPipe, TPipe, Icon, AuditPanel],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <header class="ph">
      <div class="ph-text">
        <h1 class="ph-title">{{ 'sc.title' | dt }}</h1>
        <p class="ph-lead">{{ 'sc.lead' | dt }}</p>
      </div>
      <div class="ph-actions">
        <a class="btn-ghost lg:hidden" [routerLink]="'/story' | cpath"><tt-icon name="play" [size]="14" />{{ 'nav.story' | t }}</a>
        <button type="button" class="btn-dark" [disabled]="running() || !checks().length" (click)="run()">
          <tt-icon name="play" [size]="15" [fill]="true" />{{ (running() ? 'sc.running' : 'sc.run') | dt }}
        </button>
      </div>
    </header>

    @if (failed()) {
      <div class="callout mb-4" data-tone="danger" role="alert"><tt-icon name="alert" [size]="17" />{{ 'sc.err' | dt }}</div>
    }

    <div class="tabs" role="tablist">
      <button type="button" role="tab" [class.tab-on]="tab() === 'checks'" [attr.aria-selected]="tab() === 'checks'" (click)="tab.set('checks')"><tt-icon name="shield" [size]="15" />{{ 'sc.title' | dt }}</button>
      <button type="button" role="tab" [class.tab-on]="tab() === 'log'" [attr.aria-selected]="tab() === 'log'" (click)="tab.set('log')"><tt-icon name="chain" [size]="15" />{{ 'audit.title' | t }}</button>
    </div>

    @if (tab() === 'checks') {
      <p class="sc-summary" [attr.data-ok]="summary()?.ok" aria-live="polite">
        <tt-icon name="shield" [size]="18" [fill]="true" />
        @if (summary(); as sm) {
          <span>{{ 'sc.summary' | dt: { n: sm.n, total: sm.total } }}</span>
          @if (sm.at) { <span class="ml-auto text-[12px] font-normal text-muted">{{ sm.at | date: 'dd.MM.yyyy HH:mm' }}</span> }
        } @else {
          <span>{{ 'sc.never' | dt }}</span>
        }
      </p>
      <ul class="sc-grid">
        @for (code of checks(); track code) {
          @let r = results()[code];
          <li class="sc-card" [attr.data-state]="r ? (r.stopped ? 'ok' : 'bad') : null">
            <div class="flex items-start gap-2.5">
              <span class="sc-dot" aria-hidden="true"><tt-icon [name]="r ? (r.stopped ? 'check' : 'alert') : 'shield'" [size]="14" /></span>
              <div class="min-w-0 flex-1">
                <p class="font-semibold text-ink">{{ 'sc.c.' + code | dt }}</p>
                <p class="mt-0.5 text-[12.5px] leading-snug text-muted">{{ 'sc.d.' + code | dt }}</p>
                @if (r) {
                  <p class="mt-1.5 text-[12px] font-semibold" [class.text-ok]="r.stopped" [class.text-danger]="!r.stopped">
                    {{ (r.stopped ? 'sc.stopped' : 'sc.passed') | dt }} · {{ 'sc.layer' | dt: { layer: text.t('sc.l.' + r.layer) } }}
                  </p>
                }
              </div>
            </div>
          </li>
        }
      </ul>
      <p class="mt-3 text-[12px] text-muted">{{ 'sc.note' | dt }}</p>
    } @else {
      <tt-audit-panel />
    }
  `,
})
export class SecurityPage implements OnInit {
  private readonly http = inject(HttpClient);
  protected readonly text = inject(ContentTexts);
  protected readonly tab = signal<'checks' | 'log'>('checks');
  protected readonly checks = signal<string[]>([]);
  protected readonly last = signal<Overview['last']>(null);
  protected readonly results = signal<Record<string, CheckResult>>({});
  protected readonly running = signal(false);
  protected readonly failed = signal(false);

  /** This run's numbers, or the last audited run's when the page opens. */
  protected readonly summary = computed(() => {
    const now = Object.values(this.results());
    if (now.length) {
      const n = now.filter((r) => r.stopped).length;
      return { n, total: now.length, ok: n === now.length, at: null as string | null };
    }
    const l = this.last();
    return l ? { n: l.stopped, total: l.total, ok: l.stopped === l.total, at: l.at } : null;
  });

  async ngOnInit(): Promise<void> {
    try {
      const o = await firstValueFrom(this.http.get<Overview>('/api/security/checks'));
      this.text.merge(o.texts);
      this.checks.set(o.checks);
      this.last.set(o.last);
    } catch {
      this.failed.set(true);
    }
  }

  protected async run(): Promise<void> {
    this.running.set(true);
    this.failed.set(false);
    try {
      const r = await firstValueFrom(this.http.post<{ results: CheckResult[] }>('/api/security/checks/run', {}));
      this.results.set(Object.fromEntries(r.results.map((x) => [x.code, x])));
    } catch {
      this.failed.set(true);
    } finally {
      this.running.set(false);
    }
  }
}
