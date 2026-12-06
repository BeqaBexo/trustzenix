import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  computed,
  inject,
  signal,
  ViewEncapsulation,
} from '@angular/core';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { CompanyPath } from '../core/company';
import { ContentTexts, DbTextPipe } from '../core/content';
import { HomeApi, HomeContent, HomeEvent, HomeLimit, HomeView, money, usedPct } from '../core/home';
import { I18n, TPipe } from '../core/i18n';
import { Problem } from '../core/models';
import { Icon } from '../ui/icon';
import { TrustPipeline } from '../ui/trust-pipeline';

interface InboxItem {
  key: string;
  icon: string;
  tone: 'danger' | 'gold' | 'warn';
  text: string;
  params: Record<string, string | number>;
  route: string;
  query?: Record<string, string>;
  amount?: string;
  expiresAt?: string | null;
}

/**
 * Home: the company's command centre. What the agent is doing, what waits for a person (approvals with their
 * countdown first), how much of the 24-hour limits is used, the latest events, and the trust pipeline that shows
 * how every purchase is guarded. Live data from GET /home; texts, steps and tunables from the database
 * (GET /home/content, ADR-0026). Nothing is decided here and nothing is hard-coded.
 */
@Component({
  styleUrl: './home.css',
  encapsulation: ViewEncapsulation.None, // prefixed classes, shared with child markup
  selector: 'tt-home',
  imports: [CompanyPath, RouterLink, TPipe, DbTextPipe, Icon, TrustPipeline],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './home.html',
})
export class HomePage {
  private readonly api = inject(HomeApi);
  protected readonly i18n = inject(I18n);
  private readonly text = inject(ContentTexts);
  protected readonly content = signal<HomeContent | null>(null);
  protected readonly data = signal<HomeView | null>(null);
  protected readonly error = signal<Problem | null>(null);
  protected readonly now = signal(Date.now());
  protected readonly money = money;
  protected readonly usedPct = usedPct;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private tick: ReturnType<typeof setInterval> | undefined;

  /** What waits for a person, most urgent first; each row opens the screen that resolves it. */
  protected readonly inbox = computed<InboxItem[]>(() => {
    const d = this.data();
    if (!d) return [];
    const items: InboxItem[] = [];
    if (d.agent.stopped)
      items.push({
        key: 'stopped',
        icon: 'stop',
        tone: 'danger',
        text: 'hm.in.stopped',
        params: {},
        route: '/security',
      });
    for (const tx of d.payments.approvals) {
      items.push({
        key: tx.id,
        icon: 'user',
        tone: 'gold',
        text: 'hm.in.approval',
        params: { title: tx.title },
        route: `/transactions/${tx.id}`,
        amount: money(tx.amount_minor, tx.currency),
        expiresAt: tx.expires_at,
      });
    }
    if (d.payments.approvals_total > d.payments.approvals.length) {
      const more = d.payments.approvals_total - d.payments.approvals.length;
      items.push({
        key: 'more',
        icon: 'user',
        tone: 'gold',
        text: 'hm.in.moreApprovals',
        params: { n: more },
        route: '/transactions',
      });
    }
    for (const name of d.agent.source_errors) {
      items.push({
        key: 'src-' + name['en'],
        icon: 'server',
        tone: 'danger',
        text: 'hm.in.sourceError',
        params: { name: name[this.i18n.lang()] },
        route: '/industry',
        query: { tab: 'agent' },
      });
    }
    if (d.requests.candidates_ready) {
      items.push({
        key: 'cand',
        icon: 'check',
        tone: 'gold',
        text: 'hm.in.candidates',
        params: { n: d.requests.candidates_ready },
        route: '/journal',
        query: { group: 'attention' },
      });
    }
    if (d.payments.waiting_limit) {
      items.push({
        key: 'wait',
        icon: 'clock',
        tone: 'warn',
        text: 'hm.in.waiting',
        params: { n: d.payments.waiting_limit },
        route: '/transactions',
      });
    }
    return items;
  });

  protected readonly meters = computed(() => {
    const d = this.data();
    if (!d) return [];
    const industry = d.limits.industries[0];
    return [
      ...(industry ? [{ key: 'hm.lim.industry', limit: industry }] : []),
      { key: 'hm.lim.overall', limit: d.limits.global },
    ];
  });

  constructor() {
    inject(DestroyRef).onDestroy(() => {
      clearTimeout(this.timer);
      clearInterval(this.tick);
    });
    void this.load();
  }

  private async load(): Promise<void> {
    try {
      if (!this.content()) {
        const content = await firstValueFrom(this.api.content());
        this.text.merge(content.texts);
        this.content.set(content);
      }
      const view = await firstValueFrom(this.api.load());
      this.now.set(Date.now());
      this.data.set(view);
      this.error.set(null);
      this.countdown(view.payments.approvals.length > 0);
    } catch (e) {
      this.error.set(e as Problem);
    }
    const seconds = this.setting('refresh_seconds');
    if (seconds > 0) this.timer = setTimeout(() => void this.load(), seconds * 1000);
  }

  /** A one-second clock only while an approval is counting down. */
  private countdown(on: boolean): void {
    if (on && !this.tick) this.tick = setInterval(() => this.now.set(Date.now()), 1000);
    if (!on && this.tick) {
      clearInterval(this.tick);
      this.tick = undefined;
    }
  }

  protected left(expiresAt: string | null | undefined): string | null {
    if (!expiresAt) return null;
    const s = Math.max(0, Math.floor((Date.parse(expiresAt) - this.now()) / 1000));
    return s ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` : null;
  }

  /** A tunable of this screen from the database; 0 when it is missing (no refresh, no colour). */
  private setting(name: string): number {
    return this.content()?.settings[name] ?? 0;
  }

  protected tone(l: HomeLimit): 'ok' | 'warn' | 'danger' {
    const pct = usedPct(l);
    const danger = this.setting('limit_danger_pct');
    const warn = this.setting('limit_warn_pct');
    return danger && pct >= danger ? 'danger' : warn && pct >= warn ? 'warn' : 'ok';
  }

  protected eventText(e: HomeEvent): string {
    const params: Record<string, string> = Object.fromEntries(
      Object.entries(e.data ?? {}).map(([k, v]) => [k, String(v ?? '')]),
    );
    params['n'] = String(e.data?.['revision'] ?? e.data?.['line'] ?? '');
    params['fields'] = Array.isArray(e.data?.['fields'])
      ? (e.data['fields'] as string[]).join(', ')
      : '';
    return this.i18n.t(e.text_key, params);
  }

  protected actorIcon(e: HomeEvent): string {
    return e.actor === 'agent'
      ? 'bot'
      : e.actor === 'user'
        ? 'user'
        : e.type.startsWith('purchase')
          ? 'shield'
          : 'spark';
  }

  protected ago(ts: string): string {
    const min = Math.floor((this.now() - Date.parse(ts)) / 60000);
    if (min < 1) return this.text.t('hm.ago.now');
    if (min < 60) return this.text.t('hm.ago.min', { n: min });
    if (min < 1440) return this.text.t('hm.ago.hour', { n: Math.floor(min / 60) });
    return new Date(ts).toLocaleDateString(this.i18n.lang() === 'ka' ? 'ka-GE' : 'en-GB', {
      day: '2-digit',
      month: '2-digit',
    });
  }
}
