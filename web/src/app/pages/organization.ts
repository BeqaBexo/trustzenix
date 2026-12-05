import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, effect, inject, signal } from '@angular/core';
import { Router } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { Organization } from '../core/auth';
import { CompanyState } from '../core/company';
import { I18n, TPipe } from '../core/i18n';
import { Problem } from '../core/models';
import { Session } from '../core/session';
import { Icon } from '../ui/icon';

/**
 * The organization you work in (ADR-0022): who it is, its industry profile and its basic settings, the way
 * workspace pages look on well-made SaaS products. Read-only for now; members only (the server checks).
 */
@Component({
  selector: 'tt-organization',
  imports: [DatePipe, TPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (org(); as o) {
      <header class="org-head">
        <span class="org-avatar" aria-hidden="true">{{ initial() }}</span>
        <div class="min-w-0 flex-1">
          <h1 class="ph-title">
            {{ name() }}
            @if (o.is_demo) {
              <span class="badge" data-tone="gold">{{ 'co.badge.demo' | t }}</span>
            } @else {
              <span class="badge" [attr.data-tone]="o.verified ? 'ok' : null">{{ (o.verified ? 'co.badge.verified' : 'co.badge.pending') | t }}</span>
            }
          </h1>
          <p class="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-[14px] text-muted">
            @if (o.profile; as p) {
              <span class="inline-flex items-center gap-1.5"><tt-icon name="building" [size]="15" />{{ i18n.lang() === 'ka' ? p.name_ka : p.name_en }}</span>
            }
            @if (o.website; as w) {
              <a class="inline-flex items-center gap-1.5 font-semibold text-gold-dark hover:underline" [href]="w" target="_blank" rel="noopener noreferrer">
                <tt-icon name="globe" [size]="15" />{{ host(w) }}
              </a>
            }
          </p>
        </div>
      </header>

      @if (o.is_demo) {
        <section class="org-demo" aria-labelledby="org-demo-h">
          <tt-icon name="clock" [size]="18" class="mt-0.5 shrink-0 text-gold-dark" />
          <div class="min-w-0 flex-1">
            <h2 id="org-demo-h" class="font-semibold text-ink">{{ 'org.demoTitle' | t }}</h2>
            <p class="mt-0.5 text-[13.5px] text-muted">{{ 'demo.until' | t: { time: (o.expires_at | date: 'HH:mm') ?? '' } }}</p>
          </div>
          <button type="button" class="btn-dark shrink-0" (click)="leaveDemo()">{{ 'demo.signUp' | t }}</button>
        </section>
      }

      <div class="grid max-w-5xl gap-5 lg:grid-cols-2">
        <section class="card p-5 sm:p-6" aria-labelledby="org-details">
          <h2 id="org-details" class="home-h">{{ 'org.details' | t }}</h2>
          <dl class="kv mt-3">
            <div><dt>{{ 'ob.legalForm' | t }}</dt><dd>{{ o.legal_form ? ('ob.lf.' + o.legal_form | t) : '—' }}</dd></div>
            <div><dt>{{ 'ob.idCode' | t }}</dt><dd class="mono">{{ o.id_code || '—' }}</dd></div>
            <div><dt>{{ 'ob.address' | t }}</dt><dd>{{ o.legal_address || '—' }}</dd></div>
            <div><dt>{{ 'org.since' | t }}</dt><dd>{{ o.created_at | date: 'dd.MM.yyyy' }}</dd></div>
          </dl>
        </section>
        <section class="card p-5 sm:p-6" aria-labelledby="org-settings">
          <h2 id="org-settings" class="home-h">{{ 'org.settings' | t }}</h2>
          <dl class="kv mt-3">
            <div><dt>{{ 'org.currency' | t }}</dt><dd>{{ o.base_currency }}</dd></div>
            <div><dt>{{ 'org.timezone' | t }}</dt><dd>{{ o.timezone }}</dd></div>
            <div><dt>{{ 'business.plan' | t }}</dt><dd class="capitalize">{{ o.plan }}</dd></div>
            <div><dt>{{ 'org.members' | t }}</dt><dd>{{ o.members }}</dd></div>
          </dl>
        </section>
      </div>
    } @else if (error()) {
      <p class="rounded-2xl bg-danger-soft px-4 py-3 text-[14px] text-danger" role="alert">{{ 'common.error' | t }}</p>
    }
  `,
})
export class OrganizationPage {
  protected readonly i18n = inject(I18n);
  private readonly api = inject(Api);
  private readonly company = inject(CompanyState);
  private readonly session = inject(Session);
  private readonly router = inject(Router);
  protected readonly org = signal<Organization | null>(null);
  protected readonly error = signal<Problem | null>(null);
  protected readonly name = computed(() => {
    const o = this.org();
    return o ? (this.i18n.lang() === 'ka' ? o.name_ka || o.name : o.name) : '';
  });
  protected readonly initial = computed(() => (this.name().replace(/[^\p{L}\p{N}]/gu, '')[0] ?? '•').toUpperCase());

  constructor() {
    effect(() => {
      const slug = this.company.slug();
      if (slug) void this.load(slug);
    });
  }

  private async load(slug: string): Promise<void> {
    this.error.set(null);
    try {
      this.org.set((await firstValueFrom(this.api.organization(slug))).company);
    } catch (e) {
      this.org.set(null);
      this.error.set(e as Problem);
    }
  }

  protected host(url: string): string {
    try {
      return new URL(url).host.replace(/^www\./, '');
    } catch {
      return url;
    }
  }

  /** "Create a real account" from the demo: leave the demo session first, then open sign-up. */
  protected async leaveDemo(): Promise<void> {
    await this.session.logout().catch(() => undefined);
    await this.router.navigateByUrl('/signup');
  }
}
