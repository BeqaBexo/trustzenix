import { ChangeDetectionStrategy, Component, computed, inject } from '@angular/core';

import { I18n, TPipe } from '../core/i18n';
import { Account } from '../core/models';
import { Session } from '../core/session';
import { SettingsApi } from '../core/settings';
import { Icon } from '../ui/icon';
import { OrganizationPage } from './organization';

type Limit = NonNullable<Account['plan']>['limits'][string];

/** Company & plan (ADR-0027): the company's details, and beside them what its plan allows (moved here from the
 * personal account, which is about the person only). */
@Component({
  selector: 'tt-settings-company',
  imports: [OrganizationPage, TPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <tt-organization />
    @if (session.account()?.plan; as p) {
      <section class="panel mt-4 max-w-3xl" aria-labelledby="plan-h">
        <div class="panel-h">
          <h2 id="plan-h"><tt-icon name="spark" [size]="17" />{{ 'account.plan' | t }}</h2>
          <span class="badge" data-tone="gold">{{ p.name }}</span>
        </div>
        <ul class="panel-b grid gap-x-6 !py-1 text-[14px] sm:grid-cols-2">
          @for (k of limitKeys(); track k) {
            <li class="flex items-center justify-between gap-3 border-b border-line py-2">
              <span class="text-muted">{{ 'plan.' + k | t }}</span>
              <span class="text-right font-semibold">{{ limitText(p.limits[k]) }}</span>
            </li>
          }
        </ul>
      </section>
    }
  `,
})
export class SettingsCompanyPage {
  private readonly i18n = inject(I18n);
  protected readonly session = inject(Session);
  private readonly settings = inject(SettingsApi);
  /** Which plan rows to show, in order: a database list (settings.plan_limits). */
  protected readonly limitKeys = computed(() => this.settings.content()?.lists['plan_limits'] ?? []);

  constructor() {
    if (!this.session.account()) void this.session.refresh().catch(() => undefined);
    void this.settings.load().catch(() => undefined); // the hub shows the error when its content is missing
  }

  protected limitText(value: Limit | undefined): string {
    if (value === null || value === undefined) return this.i18n.t('plan.unlimited');
    if (typeof value === 'boolean') return this.i18n.t(value ? 'plan.yes' : 'plan.no');
    if (Array.isArray(value)) return value.map((c) => this.i18n.t('channel.' + c)).join(' · ');
    return String(value);
  }
}
