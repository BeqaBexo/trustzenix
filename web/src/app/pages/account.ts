import { HttpClient } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, OnInit, computed, inject, signal, ViewEncapsulation } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api, toProblem } from '../core/api';
import { AuthState } from '../core/auth';
import { CompanyPath, CompanyState } from '../core/company';
import { Bilingual, ContentTexts, DbTextPipe } from '../core/content';
import { I18n, TPipe } from '../core/i18n';
import { Account, DeviceSession, Problem } from '../core/models';
import { Session } from '../core/session';
import { AccountSecurity } from '../ui/account-security';
import { ActivityLog } from '../ui/activity-log';
import { Icon } from '../ui/icon';

interface AccountContent {
  texts: Record<string, Bilingual>;
  settings: { recent_items: number; password_max_age_days: number };
  /** tabs as code:icon, checks as codes — both database lists (account.tabs, account.checks). */
  lists: { tabs?: string[]; checks?: string[] };
  job_titles: string[];
}

type Tab = 'overview' | 'security' | 'activity';

/** One line of the protection check: done or not, its text, and which tab fixes it. */
interface Check {
  key: string;
  ok: boolean;
  params?: Record<string, number>;
}

/**
 * The personal account (ADR-0027 amendment): who you are, how well your sign-in is protected and what you did.
 * Company matters (card, plan, details) live in Settings. Texts and thresholds come from the database
 * (GET /account/content); the person edits only their own name and position, and the change is audited.
 */
@Component({
  styleUrl: './account.css',
  encapsulation: ViewEncapsulation.None, // prefixed classes, shared with child markup
  selector: 'tt-account',
  imports: [FormsModule, RouterLink, CompanyPath, TPipe, DbTextPipe, Icon, AccountSecurity, ActivityLog],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (loadError()) {
      <div class="callout" data-tone="danger" role="alert"><tt-icon name="alert" [size]="17" />{{ 'ac.err.load' | dt }}</div>
    } @else if (content()) {
      <header class="ac-hero">
        <span class="ac-avatar" aria-hidden="true">{{ initials() }}</span>
        <div class="min-w-0 flex-1">
          <h1 class="ac-name">
            <span class="truncate">{{ displayName() }}</span>
            @if (user()?.demo) { <span class="badge shrink-0" data-tone="gold">{{ 'ac.demo' | dt }}</span> }
          </h1>
          <p class="ac-sub">
            @if (user()?.email; as email) { <span class="truncate">{{ email }}</span> }
            @if (user()?.job_title; as job) { <span class="ac-sep" aria-hidden="true"></span><span>{{ 'ob.job.' + job | t }}</span> }
            @if (user()?.since; as since) { <span class="ac-sep max-sm:hidden" aria-hidden="true"></span><span class="max-sm:hidden">{{ 'ac.since' | dt: { date: date(since) } }}</span> }
          </p>
        </div>
      </header>

      <div class="tabs ac-tabs mb-4" role="tablist" [style.--n]="tabs().length">
        @for (t of tabs(); track t.code) {
          <button type="button" role="tab" [class.tab-on]="tab() === t.code" [attr.aria-selected]="tab() === t.code" (click)="tab.set(t.code)"><tt-icon [name]="t.icon" [size]="15" />{{ ('ac.tab.' + t.code) | dt }}</button>
        }
      </div>

      @if (tab() === 'security') {
        <tt-account-security class="block max-w-4xl" />
      } @else if (tab() === 'activity') {
        <tt-activity-log class="block" [mineLabel]="text.t('ac.act.mine')" />
      } @else {
        <div class="ac-grid">
          <!-- Profile -->
          <section class="panel ac-profile" aria-labelledby="ac-p">
            <div class="panel-h">
              <h2 id="ac-p"><tt-icon name="user" [size]="17" />{{ 'ac.profile.title' | dt }}</h2>
              @if (!editing() && user()) {
                <button type="button" class="btn-ghost !min-h-9 !text-[13px]" (click)="startEdit()"><tt-icon name="edit" [size]="14" />{{ 'ac.profile.edit' | dt }}</button>
              }
            </div>
            @if (editing()) {
              <form class="panel-b grid gap-3 sm:grid-cols-2" (ngSubmit)="save()" novalidate>
                <label class="ac-field">
                  <span>{{ 'ac.profile.first' | dt }}</span>
                  <input class="input" name="first" autocomplete="given-name" maxlength="80" [ngModel]="first()" (ngModelChange)="first.set($event)" [attr.aria-invalid]="fieldError() === 'first_name_invalid'" />
                  @if (fieldError() === 'first_name_invalid') { <small class="field-error" role="alert">{{ 'ac.err.first_name_invalid' | dt }}</small> }
                </label>
                <label class="ac-field">
                  <span>{{ 'ac.profile.last' | dt }}</span>
                  <input class="input" name="last" autocomplete="family-name" maxlength="80" [ngModel]="last()" (ngModelChange)="last.set($event)" [attr.aria-invalid]="fieldError() === 'last_name_invalid'" />
                  @if (fieldError() === 'last_name_invalid') { <small class="field-error" role="alert">{{ 'ac.err.last_name_invalid' | dt }}</small> }
                </label>
                <label class="ac-field sm:col-span-2">
                  <span>{{ 'ac.profile.job' | dt }}</span>
                  <select class="input" name="job" [ngModel]="job()" (ngModelChange)="job.set($event)">
                    <option value="">{{ 'ac.profile.none' | dt }}</option>
                    @for (j of content()!.job_titles; track j) { <option [value]="j">{{ 'ob.job.' + j | t }}</option> }
                  </select>
                  @if (fieldError() === 'job_title_invalid') { <small class="field-error" role="alert">{{ 'ac.err.job_title_invalid' | dt }}</small> }
                </label>
                @if (saveError()) { <p class="text-[13px] text-danger sm:col-span-2" role="alert">{{ 'ac.err.save' | dt }}</p> }
                <div class="flex gap-2 sm:col-span-2">
                  <button type="submit" class="btn-gold" [disabled]="busy()">{{ 'ac.profile.save' | dt }}</button>
                  <button type="button" class="btn-ghost" (click)="editing.set(false)">{{ 'ac.profile.cancel' | dt }}</button>
                </div>
              </form>
            } @else if (user(); as u) {
              <dl class="kv panel-b !py-1">
                <div><dt>{{ 'ac.profile.first' | dt }}</dt><dd>{{ u.first_name || ('ac.profile.none' | dt) }}</dd></div>
                <div><dt>{{ 'ac.profile.last' | dt }}</dt><dd>{{ u.last_name || ('ac.profile.none' | dt) }}</dd></div>
                <div><dt>{{ 'ac.profile.job' | dt }}</dt><dd>{{ u.job_title ? ('ob.job.' + u.job_title | t) : ('ac.profile.none' | dt) }}</dd></div>
                <div>
                  <dt>{{ 'ac.profile.email' | dt }}</dt>
                  <dd class="min-w-0"><span class="block truncate">{{ u.email || ('ac.profile.none' | dt) }}</span><span class="block text-[12px] text-muted">{{ 'ac.profile.emailHint' | dt }}</span></dd>
                </div>
              </dl>
              @if (saved()) { <p class="panel-f text-ok" role="status">{{ 'ac.profile.saved' | dt }}</p> }
            }
          </section>

          <!-- Protection -->
          <section class="panel ac-health" aria-labelledby="ac-h">
            <div class="panel-h"><h2 id="ac-h"><tt-icon name="shield" [size]="17" />{{ 'ac.health.title' | dt }}</h2></div>
            <div class="panel-b">
              <div class="flex items-center gap-4">
                <span class="ac-ring" [style.--p]="score()" [attr.data-full]="okCount() === checks().length" aria-hidden="true">
                  <span>{{ okCount() }}/{{ checks().length }}</span>
                </span>
                <p class="text-[14px] font-semibold">
                  {{ okCount() === checks().length ? ('ac.health.all' | dt) : ('ac.health.score' | dt: { ok: okCount(), all: checks().length }) }}
                </p>
              </div>
              <ul class="mt-3 flex flex-col">
                @for (c of checks(); track c.key) {
                  <li class="ac-check" [class.ac-check-ok]="c.ok">
                    <span class="ac-check-ico" aria-hidden="true"><tt-icon [name]="c.ok ? 'check' : 'alert'" [size]="13" /></span>
                    <span class="min-w-0 flex-1">{{ c.key | dt: c.params }}</span>
                    @if (!c.ok) { <button type="button" class="nr-link" (click)="tab.set('security')">{{ 'ac.health.fix' | dt }}</button> }
                  </li>
                }
              </ul>
            </div>
          </section>

          <!-- Companies -->
          <section class="panel ac-companies" aria-labelledby="ac-c">
            <div class="panel-h"><h2 id="ac-c"><tt-icon name="building" [size]="17" />{{ 'ac.co.title' | dt }}</h2></div>
            <ul class="panel-b !py-1.5">
              @for (co of companies(); track co.slug) {
                <li>
                  <a class="ac-co" [routerLink]="['/c', co.slug]">
                    <span class="ac-co-mark" aria-hidden="true">{{ (lang() === 'ka' ? co.name_ka : co.name).slice(0, 1) }}</span>
                    <span class="min-w-0 flex-1 truncate font-semibold">{{ lang() === 'ka' ? co.name_ka : co.name }}</span>
                    @if (co.slug === companySlug()) { <span class="badge shrink-0" data-tone="ok">{{ 'ac.co.current' | dt }}</span> }
                  </a>
                </li>
              }
            </ul>
            <div class="panel-f flex flex-wrap gap-x-4 gap-y-1">
              <a class="nr-link !text-[13px]" [routerLink]="'/settings/company' | cpath">{{ 'ac.co.settings' | dt }}</a>
              @if (!user()?.demo) { <a class="nr-link !text-[13px]" [routerLink]="'/companies/new' | cpath">{{ 'ac.co.add' | dt }}</a> }
            </div>
          </section>

          <!-- What I did lately -->
          <section class="panel ac-recent" aria-labelledby="ac-r">
            <div class="panel-h">
              <h2 id="ac-r"><tt-icon name="clock" [size]="17" />{{ 'ac.recent.title' | dt }}</h2>
              <button type="button" class="nr-link !text-[13px]" (click)="tab.set('activity')">{{ 'ac.recent.all' | dt }}</button>
            </div>
            <tt-activity-log class="panel-b block !py-1" [compact]="content()!.settings.recent_items" />
          </section>
        </div>
      }
    }
  `,
})
export class AccountPage implements OnInit {
  private readonly http = inject(HttpClient);
  private readonly api = inject(Api);
  private readonly i18n = inject(I18n);
  private readonly auth = inject(AuthState);
  private readonly session = inject(Session);
  private readonly company = inject(CompanyState);
  protected readonly text = inject(ContentTexts);

  protected readonly tabs = computed(() =>
    (this.content()?.lists.tabs ?? []).map((t) => {
      const [code, icon] = t.split(':');
      return { code: code as Tab, icon: icon || 'user' };
    }),
  );
  protected readonly tab = signal<Tab>('overview');
  protected readonly content = signal<AccountContent | null>(null);
  protected readonly loadError = signal(false);
  protected readonly devices = signal<DeviceSession[] | null>(null);

  protected readonly editing = signal(false);
  protected readonly first = signal('');
  protected readonly last = signal('');
  protected readonly job = signal('');
  protected readonly busy = signal(false);
  protected readonly fieldError = signal<string | null>(null);
  protected readonly saveError = signal(false);
  protected readonly saved = signal(false);

  protected readonly lang = this.i18n.lang;
  protected readonly companySlug = this.company.slug;
  protected readonly user = computed(() => this.session.account()?.user ?? null);
  private readonly me = computed(() => this.auth.me()?.user ?? null);
  protected readonly companies = computed(() => this.me()?.companies ?? []);

  protected readonly displayName = computed(() => this.user()?.name || this.text.t('ac.demo'));
  protected readonly initials = computed(() => {
    const u = this.user();
    const letters = [u?.first_name, u?.last_name].map((p) => p?.trim()[0] ?? '').join('');
    return (letters || this.displayName().slice(0, 1)).toUpperCase();
  });

  /**
   * The protection checks the database lists (account.checks), in its order. A check that cannot be judged
   * (no password to age, no device list for a token caller) is left out rather than guessed.
   */
  protected readonly checks = computed<Check[]>(() => {
    const me = this.me();
    const maxAge = this.content()?.settings.password_max_age_days ?? 0;
    const changed = me?.password_changed_at ? Date.parse(me.password_changed_at) : NaN;
    const devices = this.devices();
    const judge: Record<string, () => Check | null> = {
      totp: () => ({ key: 'ac.health.totp', ok: !!me?.totp }),
      password: () => ({ key: 'ac.health.password', ok: !!me?.has_password }),
      fresh: () =>
        me?.has_password
          ? { key: 'ac.health.fresh', ok: !Number.isNaN(changed) && Date.now() - changed <= maxAge * 86_400_000, params: { days: maxAge } }
          : null,
      devices: () => (devices ? { key: 'ac.health.devices', ok: devices.every((d) => d.current) } : null),
    };
    return (this.content()?.lists.checks ?? []).map((c) => judge[c]?.() ?? null).filter((c): c is Check => c !== null);
  });
  protected readonly okCount = computed(() => this.checks().filter((c) => c.ok).length);
  protected readonly score = computed(() => Math.round((this.okCount() / Math.max(1, this.checks().length)) * 100));

  async ngOnInit(): Promise<void> {
    try {
      const c = await firstValueFrom(this.http.get<AccountContent>('/api/account/content'));
      this.text.merge(c.texts);
      this.content.set(c);
    } catch {
      this.loadError.set(true); // fail closed: no texts or thresholds from the database, no guessed screen
      return;
    }
    void this.session.refresh().catch(() => this.loadError.set(true));
    try {
      this.devices.set((await firstValueFrom(this.api.sessions())).sessions);
    } catch {
      this.devices.set(null); // a token caller has no device list; the check is left out, not guessed
    }
  }

  protected date(iso: string): string {
    const d = new Date(iso); // dd.MM.yyyy in both languages: browsers lack a Georgian month-name locale
    return [d.getDate(), d.getMonth() + 1].map((n) => String(n).padStart(2, '0')).join('.') + '.' + d.getFullYear();
  }

  protected startEdit(): void {
    const u = this.user();
    this.first.set(u?.first_name ?? '');
    this.last.set(u?.last_name ?? '');
    this.job.set(u?.job_title ?? '');
    this.fieldError.set(null);
    this.saveError.set(false);
    this.saved.set(false);
    this.editing.set(true);
  }

  async save(): Promise<void> {
    const local = this.check();
    this.fieldError.set(local);
    this.saveError.set(false);
    if (local) return;
    this.busy.set(true);
    try {
      const body = { first_name: this.first().trim(), last_name: this.last().trim(), job_title: this.job() || null };
      await firstValueFrom(this.http.put<{ user: Account['user'] }>('/api/account/profile', body));
      await this.auth.reload();
      await this.session.refresh();
      this.editing.set(false);
      this.saved.set(true);
    } catch (e) {
      const code = (toProblem(e) as Problem).code;
      if (this.text.t('ac.err.' + code)) this.fieldError.set(code);
      else this.saveError.set(true);
    } finally {
      this.busy.set(false);
    }
  }

  /** The same rule as the server, checked first so the message appears under the field at once. */
  private check(): string | null {
    const ok = (v: string) => v.trim().length >= 1 && v.trim().length <= 80;
    if (!ok(this.first())) return 'first_name_invalid';
    if (!ok(this.last())) return 'last_name_invalid';
    return null;
  }
}
