import { HttpClient } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, OnInit, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { CompanyPath } from '../core/company';
import { ContentTexts, DbTextPipe } from '../core/content';
import { I18n } from '../core/i18n';
import { Account, MandateSummary, NotificationSettings, PaymentSettings } from '../core/models';
import { NotifyLog, NotifyRules, SettingsApi, SettingsSection } from '../core/settings';
import { Icon } from '../ui/icon';
import { Source } from '../ui/source-connect';

/** One status line of a card: a database text with its values; `warn` marks something the owner should fix. */
interface Line {
  key: string;
  params?: Record<string, string | number>;
  warn?: boolean;
}

interface Facts {
  account: Account | null;
  mandate: MandateSummary | null | undefined;
  pay: PaymentSettings | null;
  agent: { version: number; adapters: Source[] } | null;
  rules: NotifyRules | null;
  notify: NotificationSettings | null;
  sent: NotifyLog | null;
  failed: NotifyLog | null;
  recipients: { recipients: { address: string }[] } | null;
}

/**
 * The settings overview: one light card per section with its state in a line or two and a link to change it.
 * Every fact comes from the endpoint that owns it; a fact that does not load is left out, never guessed.
 */
@Component({
  selector: 'tt-settings-overview',
  imports: [RouterLink, CompanyPath, DbTextPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <ul class="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      @for (s of cards(); track s.code) {
        <li>
          <a class="st-card" [routerLink]="['/settings', s.path] | cpath">
            <span class="st-card-h">
              <span class="st-card-icon" aria-hidden="true"><tt-icon [name]="s.icon" [size]="17" /></span>
              <span class="min-w-0 flex-1 font-semibold text-ink">{{ text.pick(s.name) }}</span>
              <tt-icon name="arrow" [size]="14" class="text-muted" />
            </span>
            <span class="st-card-lines">
              @for (l of lines()[s.code] ?? []; track l.key) {
                <span class="st-card-line" [class.st-warn]="l.warn">
                  <span class="st-dot" aria-hidden="true"></span>{{ l.key | dt: l.params }}
                </span>
              } @empty {
                <span class="st-card-line text-muted">{{ text.pick(s.desc) }}</span>
              }
            </span>
          </a>
        </li>
      }
    </ul>
  `,
})
export class SettingsOverviewPage implements OnInit {
  private readonly api = inject(Api);
  private readonly http = inject(HttpClient);
  private readonly settings = inject(SettingsApi);
  private readonly i18n = inject(I18n);
  protected readonly text = inject(ContentTexts);
  private readonly facts = signal<Facts | null>(null);

  protected readonly cards = computed<SettingsSection[]>(
    () => this.settings.content()?.sections.filter((s) => s.path) ?? [],
  );

  protected readonly lines = computed((): Record<string, Line[]> => {
    const f = this.facts();
    if (!f) return {};
    return {
      limits: mandateLines(f),
      automation: f.agent ? [{ key: 'st.ov.agent', params: { v: f.agent.version } }] : [],
      sources: sourceLines(f),
      payments: paymentLines(f, (d) => this.date(d)),
      company: companyLines(f, this.i18n.lang()),
      notifications: ruleLines(f),
      recipients: recipientLines(f),
      log: logLines(f),
    };
  });

  async ngOnInit(): Promise<void> {
    const [account, mandate, pay, agent, rules, notify, sent, failed, recipients] = await Promise.all([
      safe(firstValueFrom(this.api.account())),
      safe(firstValueFrom(this.api.activeMandate())),
      safe(firstValueFrom(this.api.paymentSettings())),
      safe(firstValueFrom(this.http.get<{ version: number; adapters: Source[] }>('/api/agent/settings'))),
      safe(firstValueFrom(this.settings.rules())),
      safe(firstValueFrom(this.api.notifications())),
      safe(firstValueFrom(this.settings.log())),
      safe(firstValueFrom(this.settings.log({ status: 'failed' }))),
      safe(firstValueFrom(this.http.get<{ recipients: { address: string }[] }>('/api/notifications/recipients'))),
    ]);
    this.facts.set({
      account,
      mandate: mandate === null ? undefined : mandate.mandate,
      pay,
      agent,
      rules,
      notify,
      sent,
      failed,
      recipients,
    });
  }

  private date(iso: string): string {
    return new Date(iso).toLocaleDateString(this.i18n.lang() === 'ka' ? 'ka-GE' : 'en-GB', {
      month: '2-digit',
      year: '2-digit',
    });
  }
}

async function safe<T>(p: Promise<T>): Promise<T | null> {
  try {
    return await p;
  } catch {
    return null;
  }
}

function mandateLines(f: Facts): Line[] {
  if (f.mandate === undefined) return [];
  return f.mandate
    ? [{ key: 'st.ov.mandate.on', params: { v: f.mandate.version } }]
    : [{ key: 'st.ov.mandate.off', warn: true }];
}

function sourceLines(f: Facts): Line[] {
  if (!f.agent) return [];
  const on = f.agent.adapters.filter((a) => a.enabled).length;
  const live = f.agent.adapters.filter((a) => a.live && a.connection?.status === 'connected').length;
  return [{ key: 'st.ov.sources', params: { on, live } }];
}

function paymentLines(f: Facts, date: (iso: string) => string): Line[] {
  const out: Line[] = [];
  if (f.account) {
    const card = f.account.card;
    out.push(
      card
        ? { key: 'st.ov.card.on', params: { until: date(card.bound_until) } }
        : { key: 'st.ov.card.off', warn: true },
    );
  }
  if (f.pay) {
    const wallet = f.pay.solana?.methods.some((m) => m.status === 'active') ?? false;
    out.push({ key: wallet ? 'st.ov.wallet.on' : 'st.ov.wallet.off' });
  }
  return out;
}

function companyLines(f: Facts, lang: string): Line[] {
  if (!f.account) return [];
  const b = f.account.business;
  const out: Line[] = [{ key: 'st.ov.company', params: { name: lang === 'ka' ? b.name_ka : b.name_en } }];
  if (f.account.plan) out.push({ key: 'st.ov.plan', params: { plan: f.account.plan.name } });
  return out;
}

function ruleLines(f: Facts): Line[] {
  if (!f.rules) return [];
  const on = f.rules.events.filter((e) => e.rule.enabled).length;
  return [{ key: 'st.ov.rules', params: { on, all: f.rules.events.length } }];
}

function recipientLines(f: Facts): Line[] {
  const out: Line[] = [];
  if (f.notify) {
    out.push(
      f.notify.phone && f.notify.phone_verified
        ? { key: 'st.ov.phone.on', params: { phone: f.notify.phone } }
        : { key: 'st.ov.phone.off', warn: true },
    );
  }
  if (f.recipients) {
    const n = new Set(f.recipients.recipients.map((r) => r.address)).size; // a person listed for two events counts once
    out.push({ key: 'st.ov.recipients', params: { n } });
  }
  return out;
}

function logLines(f: Facts): Line[] {
  const out: Line[] = [];
  if (f.sent) out.push({ key: 'st.ov.sent', params: { n: f.sent.total, days: f.sent.days } });
  if (f.failed && f.failed.total > 0) out.push({ key: 'st.ov.failed', params: { n: f.failed.total }, warn: true });
  return out;
}
