import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, effect, inject, signal, ViewEncapsulation } from '@angular/core';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { MeCompany } from '../core/auth';
import { CompanyState } from '../core/company';
import { I18n, TPipe } from '../core/i18n';
import { IndustryField, IndustryView, Problem } from '../core/models';
import { Session } from '../core/session';
import { Icon } from '../ui/icon';
import { IndustryAgent } from '../ui/industry-agent';
import { IndustryEditor } from '../ui/industry-editor';
import { IndustryFields } from '../ui/industry-fields';
import { IndustryOverview } from '../ui/industry-overview';


/**
 * Industry (spec v2.1 §4, §11): one screen, no scrolling on a laptop. One tab per industry company; the budget
 * on the right; the 3–5 settings that matter, all of them in a dialog; the rule sentence behind an info button.
 * Every value is data from the server.
 */
@Component({
  styleUrl: './industry.css',
  encapsulation: ViewEncapsulation.None, // prefixed classes, shared with child markup
  selector: 'tt-industry',
  imports: [DatePipe, RouterLink, TPipe, Icon, IndustryAgent, IndustryEditor, IndustryFields, IndustryOverview],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (tabs().length > 1) {
      <nav class="ind-tabs" [attr.aria-label]="'nav.industry' | t">
        @for (c of tabs(); track c.slug) {
          <a class="ind-tab" [class.ind-tab-on]="c.slug === company.slug()" [routerLink]="['/c', c.slug, 'industry']" [attr.aria-current]="c.slug === company.slug() ? 'page' : null">
            <span class="ind-tab-mark" aria-hidden="true">{{ initial(c) }}</span>
            <span class="truncate">{{ companyName(c) }}</span>
          </a>
        }
      </nav>
    }

    @if (view(); as v) {
      <section class="ind-hero" aria-labelledby="ind-title">
        <div class="min-w-0 flex-1">
          <h1 id="ind-title" class="sr-only">{{ profileName() }}</h1>
          <div class="tabs mb-3 w-fit" role="tablist" [attr.aria-label]="'nav.industry' | t">
            @for (t of subTabs; track t) {
              <button type="button" role="tab" [class.tab-on]="sub() === t" [attr.aria-selected]="sub() === t" (click)="sub.set(t)">{{ ('ind.sub.' + t) | t }}</button>
            }
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <span class="ind-live"><span class="ind-live-dot" aria-hidden="true"></span>{{ (v.active ? 'ind.active' : 'ind.inactive') | t }}</span>
            <!-- The rule in one sentence (spec v2.1 §11.4): on hover, focus or tap -->
            <span class="ind-pop-wrap" (mouseenter)="ruleOpen.set(true)" (mouseleave)="ruleOpen.set(false)">
              <button type="button" class="ind-info" [attr.aria-expanded]="ruleOpen()" aria-controls="ind-rule" (click)="ruleOpen.set(!ruleOpen())" (focus)="ruleOpen.set(true)" (blur)="ruleOpen.set(false)" (keydown.escape)="ruleOpen.set(false)">
                <tt-icon name="info" [size]="15" />{{ 'ind.ruleBtn' | t }}
              </button>
              @if (ruleOpen()) {
                <span id="ind-rule" class="ind-pop" role="tooltip">
                  <b class="mb-1 block text-[12px] font-semibold tracking-[0.06em] text-gold-dark uppercase">{{ 'ind.ruleTitle' | t }}</b>
                  {{ summary() }}
                </span>
              }
            </span>
          </div>
        </div>
        <div class="ind-limit">
          <span class="ind-limit-label">{{ 'ind.limit24' | t }}</span>
          <span class="ind-limit-value">{{ money(v.template.limit_24h_minor, v.base_currency) }}</span>
        </div>
      </section>

      @if (sub() === 'overview') {
        <tt-industry-overview class="mt-4 block" />
      } @else if (sub() === 'agent') {
        <tt-industry-agent class="mt-4 block" />
      } @else if (sub() === 'fields') {
        <tt-industry-fields class="mt-4 block" />
      } @else {
      <section class="mt-6" aria-labelledby="ind-flow">
        <h2 id="ind-flow" class="ind-h">{{ 'ind.howTitle' | t }}</h2>
        <ol class="ind-flow" [style.--steps]="flow().length">
          @for (step of flow(); track step; let i = $index) {
            <li class="ind-step">
              <span class="ind-step-n" aria-hidden="true">{{ i + 1 }}</span>
              <span>{{ step | t }}</span>
            </li>
          }
        </ol>
      </section>

      <!-- Key and more settings side by side, both collapsible (key settings open by default) -->
      <div class="ind-panels">
        @for (panel of panels(); track panel.title) {
          <details class="ind-more" [open]="panel.open">
            <summary>
              <span class="flex-1">{{ panel.title | t: { n: panel.fields.length } }}</span>
              <button type="button" class="ind-edit" (click)="$event.preventDefault(); $event.stopPropagation(); edit(panel.title, panel.fields)">
                <tt-icon name="edit" [size]="14" />{{ 'ind.edit' | t }}
              </button>
              <tt-icon name="chevron" [size]="16" class="ind-more-chevron text-muted" />
            </summary>
            <dl class="kv px-5 pb-3 sm:px-6">
              @for (f of panel.fields; track f.key) {
                <div>
                  <dt>{{ ('ind.f.' + f.key) | t }}</dt>
                  <dd class="inline-flex items-center justify-end gap-1.5">
                    @if (f.locked) { <tt-icon name="lock" [size]="13" class="text-muted" [attr.aria-label]="'ind.locked' | t" /> }
                    {{ isList(f) ? items(f).join(', ') : value(f) }}
                  </dd>
                </div>
              }
            </dl>
          </details>
        }
      </div>


      <tt-industry-editor [title]="editTitle()" [fields]="editFields()" [(open)]="editOpen" (saved)="onSaved($event)" />

      @if (savedVersion(); as ver) {
        <p class="mt-4 inline-flex items-center gap-2 rounded-full bg-ok-soft px-3 py-1.5 text-[13px] font-semibold text-ok" role="status">
          <tt-icon name="check" [size]="14" />{{ 'ind.saved' | t: { v: ver } }}
        </p>
      }

      }

      @if (sub() === 'rules' && demoUntil(); as until) {
        <section class="org-demo mt-8" aria-labelledby="ind-demo">
          <tt-icon name="clock" [size]="18" class="mt-0.5 shrink-0 text-gold-dark" />
          <div class="min-w-0 flex-1">
            <h2 id="ind-demo" class="font-semibold text-ink">{{ 'org.demoTitle' | t }}</h2>
            <p class="mt-0.5 text-[13.5px] text-muted">{{ 'demo.until' | t: { time: (until | date: 'HH:mm') ?? '' } }}</p>
          </div>
          <button type="button" class="btn-dark shrink-0" (click)="leaveDemo()">{{ 'demo.signUp' | t }}</button>
        </section>
      }
    } @else if (error(); as e) {
      <div class="empty mt-6">
        <tt-icon name="building" [size]="28" class="text-muted" />
        <h3>{{ (e.code === 'no_industry' ? 'ind.noneTitle' : 'common.error') | t }}</h3>
        @if (e.code === 'no_industry') { <p>{{ 'ind.noneBody' | t }}</p> }
      </div>
    }
  `,
})
export class IndustryPage {
  protected readonly i18n = inject(I18n);
  protected readonly company = inject(CompanyState);
  private readonly api = inject(Api);
  private readonly session = inject(Session);
  private readonly router = inject(Router);
  protected readonly view = signal<IndustryView | null>(null);
  protected readonly error = signal<Problem | null>(null);
  protected readonly ruleOpen = signal(false);
  protected readonly subTabs = ['overview', 'rules', 'fields', 'agent'] as const;
  /** `?tab=agent` opens a sub-tab directly (links from the home screen). */
  protected readonly sub = signal<(typeof this.subTabs)[number]>(
    this.subTabs.find((s) => s === inject(ActivatedRoute).snapshot.queryParamMap.get('tab')) ?? 'overview',
  );
  protected readonly editOpen = signal(false);
  protected readonly editTitle = signal('ind.mainTitleN');
  protected readonly editFields = signal<IndustryField[]>([]);
  protected readonly savedVersion = signal<number | null>(null);

  /** The companies that run an industry: the tabs (spec v2.1 §4.1, one tab per company). */
  protected readonly tabs = computed(() => this.company.companies().filter((c) => !!c.profile));
  protected readonly primary = computed(() => this.view()?.template.fields.filter((f) => f.primary) ?? []);
  protected readonly more = computed(() => this.view()?.template.fields.filter((f) => !f.primary) ?? []);
  protected readonly panels = computed(() =>
    [
      { title: 'ind.mainTitleN', fields: this.primary(), open: true },
      { title: 'ind.moreTitle', fields: this.more(), open: false },
    ].filter((p) => p.fields.length),
  );

  protected readonly demoUntil = computed(() => {
    const c = this.company.current();
    return c?.is_demo ? c.expires_at : null;
  });
  protected readonly profileName = computed(() => {
    const p = this.view()?.profile;
    return p ? (this.i18n.lang() === 'ka' ? p.name_ka : p.name_en) : '';
  });
  /** The purchase path (user's spec): rules → 24 h limits → pay at once, or 110 / 120 with re-validation. */
  protected readonly flow = computed(() => {
    const v = this.view();
    if (!v) return [];
    const steps = [`ind.flow.source.${v.template.source}`, 'ind.flow.check', 'ind.flow.limits', 'ind.flow.pay', 'ind.flow.over'];
    return v.profile.lifecycle === 'INSTANT_WALLET_TRANSFER' ? [...steps, 'ind.flow.wallet'] : steps;
  });



  /** The rule as one sentence (spec v2.1 §11.4), filled with this company's own numbers. */
  protected readonly summary = computed(() => {
    const v = this.view();
    if (!v) return '';
    const params: Record<string, string> = { limit: this.money(v.template.limit_24h_minor, v.base_currency) };
    for (const f of v.template.fields) params[f.key] = this.isList(f) ? this.items(f).join(', ') : this.value(f);
    return this.i18n.t('ind.sum.' + v.profile.code, params);
  });

  constructor() {
    effect(() => {
      const slug = this.company.slug();
      if (slug) void this.load();
    });
  }

  private async load(): Promise<void> {
    this.error.set(null);
    this.savedVersion.set(null);
    try {
      this.view.set(await firstValueFrom(this.api.industry()));
    } catch (e) {
      this.view.set(null);
      this.error.set(e as Problem);
    }
  }

  protected companyName(c: MeCompany): string {
    const name = this.i18n.lang() === 'ka' ? c.name_ka || c.name : c.name;
    return name.replace(/\s*\((demo|დემო)\)$/i, '');
  }

  protected initial(c: MeCompany): string {
    return (this.companyName(c).replace(/[^\p{L}\p{N}]/gu, '')[0] ?? '•').toUpperCase();
  }

  protected isList(f: IndustryField): boolean {
    return f.type === 'list' || f.type === 'labels';
  }

  protected items(f: IndustryField): string[] {
    const values = Array.isArray(f.value) ? f.value.map(String) : [];
    return f.type === 'labels' ? values.map((v) => this.i18n.t('ind.v.' + v)) : values;
  }

  protected value(f: IndustryField): string {
    const v = f.value;
    switch (f.type) {
      case 'money':
        return this.money(Number(v), f.unit ?? 'GEL');
      case 'percent':
        return `${v}%`;
      case 'bool':
        return this.i18n.t(v ? 'ind.on' : 'ind.off');
      case 'label':
        return this.i18n.t('ind.v.' + String(v));
      case 'int':
        return f.unit === 'min' ? this.i18n.t('ind.minutes', { n: String(v) }) : String(v);
      default:
        return String(v);
    }
  }

  /** Minor units → "1 500 ₾" / "$12 000" (integers only: amounts are never floats). */
  protected money(minor: number, currency: string): string {
    const whole = Math.trunc(minor / 100);
    const cents = Math.abs(minor % 100);
    const digits = whole.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ' ');
    const amount = cents ? `${digits}.${cents.toString().padStart(2, '0')}` : digits;
    return currency === 'USD' ? `$${amount}` : `${amount} ₾`;
  }

  protected edit(title: string, fields: IndustryField[]): void {
    this.editTitle.set(title);
    this.editFields.set(fields);
    this.editOpen.set(true);
  }

  protected onSaved(view: IndustryView): void {
    this.view.set(view);
    this.savedVersion.set(view.profile.version);
  }

  /** "Create a real account" from the demo: leave the demo session first, then open sign-up. */
  protected async leaveDemo(): Promise<void> {
    await this.session.logout().catch(() => undefined);
    await this.router.navigateByUrl('/signup');
  }
}
