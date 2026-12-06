import { ChangeDetectionStrategy, Component, ElementRef, OnInit, computed, inject, signal, ViewEncapsulation } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { AuthState } from '../core/auth';
import { I18n, TPipe } from '../core/i18n';
import { Problem } from '../core/models';
import { Session, safeNext } from '../core/session';
import { email, passwordEntered, required, secondFactor } from '../core/validate';
import { FieldError } from '../ui/field-error';
import { Icon } from '../ui/icon';
import { Wordmark } from '../ui/wordmark';

type Step = 'password' | 'mfa' | 'forgot' | 'sent';

/**
 * Sign-in (ADR-0015, ADR-0018, ADR-0021): email + password first, then the demo, then Google; the second step
 * takes the authenticator (or a backup code; a demo account only: 999999). Fields explain what is wrong as soon
 * as they are left or submitted. Errors never reveal whether an account exists.
 */
@Component({
  styleUrl: './login.css',
  encapsulation: ViewEncapsulation.None, // prefixed classes, shared with child markup
  selector: 'tt-login',
  imports: [FormsModule, RouterLink, TPipe, Icon, Wordmark, FieldError],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <main class="login">
      <section class="login-brand sidebar">
        <div class="relative flex items-center gap-3">
          <span class="login-mark"><tt-icon name="shield" [size]="22" [fill]="true" /></span>
          <tt-wordmark tone="dark" class="text-[26px]" />
        </div>
        <div class="relative hidden lg:block">
          <h2 class="login-claim">{{ 'login.claim' | t }}</h2>
          <p class="mt-4 max-w-md text-[15px] leading-relaxed text-white/60">{{ 'login.claimSub' | t }}</p>
          <ul class="mt-10 grid gap-4">
            @for (p of points; track p.icon) {
              <li class="flex items-center gap-3.5">
                <span class="login-pt"><tt-icon [name]="p.icon" [size]="18" /></span>
                <span class="text-[14.5px] text-white/80">{{ p.key | t }}</span>
              </li>
            }
          </ul>
        </div>
        <p class="relative hidden text-[12px] text-white/35 lg:block">{{ 'banner.test' | t }}</p>
      </section>

      <section class="login-side relative">
        <div class="login-card">
          <div class="login-lang" role="group" aria-label="Language">
            @for (l of langs; track l) {
              <button type="button" [class.login-lang-on]="i18n.lang() === l" [attr.aria-pressed]="i18n.lang() === l" (click)="i18n.set(l)">{{ l.toUpperCase() }}</button>
            }
          </div>
          <h1 class="font-display text-[32px] leading-[1.1] font-semibold tracking-[-0.01em] text-ink sm:text-[38px]">{{ title() | t }}</h1>
          @if (lead(); as l) { <p class="mt-2 text-[15px] leading-relaxed text-muted">{{ l | t }}</p> }

          @switch (step()) {
            @case ('password') {
              @if (notice(); as n) { <p class="login-alert mt-6" role="alert"><tt-icon name="alert" [size]="16" />{{ n | t }}</p> }
              <form class="mt-7" novalidate (ngSubmit)="signIn()">
                <label class="login-label" for="email">{{ 'login.email' | t }}</label>
                <input id="email" type="email" autocomplete="username" class="input login-input" name="email" maxlength="254"
                  [attr.aria-invalid]="!!show('email')" [attr.aria-describedby]="show('email') ? 'email-err' : null"
                  [ngModel]="email()" (ngModelChange)="email.set($event)" (blur)="touch('email')" />
                <tt-field-error for="email-err" [error]="show('email')" />

                <div class="mt-4 flex items-baseline justify-between">
                  <label class="login-label" for="password">{{ 'login.password' | t }}</label>
                  <button type="button" class="text-[13px] font-semibold text-gold-dark hover:underline" (click)="go('forgot')">{{ 'login.forgot' | t }}</button>
                </div>
                <div class="relative">
                  <input id="password" [type]="reveal() ? 'text' : 'password'" autocomplete="current-password" class="input login-input pr-12" name="password" maxlength="129"
                    [attr.aria-invalid]="!!show('password')" [attr.aria-describedby]="show('password') ? 'password-err' : null"
                    [ngModel]="password()" (ngModelChange)="password.set($event)" (blur)="touch('password')" />
                  <button type="button" class="login-reveal" [attr.aria-label]="(reveal() ? 'login.hide' : 'login.show') | t" [attr.aria-pressed]="reveal()" (click)="reveal.set(!reveal())">
                    <tt-icon name="eye" [size]="18" />
                  </button>
                </div>
                <tt-field-error for="password-err" [error]="show('password')" />

                @if (error(); as e) { <p class="login-alert mt-4" role="alert"><tt-icon name="alert" [size]="16" />{{ problem(e) }}</p> }
                <button type="submit" class="btn-dark login-btn mt-6 w-full" [disabled]="busy()">{{ 'login.submit' | t }}</button>
              </form>

              @if (auth.me()?.demo_mode || auth.me()?.google_login) {
                <div class="login-or"><span>{{ 'login.orShort' | t }}</span></div>
                <div class="grid gap-3">
                  @if (auth.me()?.demo_mode) {
                    @if (auth.me()?.access_code_required) {
                      <label class="sr-only" for="access">{{ 'login.code' | t }}</label>
                      <input id="access" type="password" autocomplete="off" class="input login-input !mt-0" name="access" [placeholder]="'login.code' | t" [ngModel]="accessCode()" (ngModelChange)="accessCode.set($event)" />
                    }
                    <button type="button" class="login-alt login-alt-demo" [disabled]="busy()" (click)="demo()">
                      <span class="login-alt-icon"><tt-icon name="eye" [size]="18" /></span>
                      <span class="min-w-0 flex-1 text-left">
                        <b class="block text-[14.5px] text-ink">{{ 'login.demoTitle' | t }}</b>
                        <span class="block text-[12.5px] font-normal text-muted">{{ 'login.demoSub' | t }}</span>
                      </span>
                      <tt-icon name="arrow" [size]="16" class="text-muted" />
                    </button>
                  }
                  @if (auth.me()?.google_login) {
                    <a class="login-alt" href="/api/auth/google/start" [title]="auth.me()?.google_simulated ? ('login.googleSim' | t) : ''">
                      <svg viewBox="0 0 48 48" width="18" height="18" aria-hidden="true"><path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z"/><path fill="#FF3D00" d="m6.3 14.7 6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"/><path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z"/><path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z"/></svg>
                      <span>{{ 'login.google' | t }}</span>
                    </a>
                  }
                </div>
              }
              <p class="mt-8 text-center text-[14px] text-muted">{{ 'login.noAccount' | t }} <a routerLink="/signup" class="font-semibold text-gold-dark hover:underline">{{ 'login.signUp' | t }}</a></p>
            }
            @case ('mfa') {
              <form class="mt-7" novalidate (ngSubmit)="verify()">
                <label class="sr-only" for="otp">{{ 'login.mfaLabel' | t }}</label>
                <input id="otp" class="input mono login-otp" name="otp" autocomplete="one-time-code" inputmode="numeric" maxlength="11" autofocus placeholder="••••••"
                  [attr.aria-invalid]="!!show('code')" [attr.aria-describedby]="show('code') ? 'otp-err' : 'otp-hint'"
                  [ngModel]="code()" (ngModelChange)="code.set($event)" (blur)="touch('code')" />
                <tt-field-error for="otp-err" [error]="show('code')" />
                <p id="otp-hint" class="mt-3 text-center text-[13px] text-muted">{{ 'login.mfaHint' | t }}</p>
                @if (auth.me()?.demo_account) {
                  <p class="login-test mt-3"><tt-icon name="spark" [size]="14" />{{ 'login.testCode' | t }} <b class="mono">999999</b></p>
                }
                @if (error(); as e) { <p class="login-alert mt-4" role="alert"><tt-icon name="alert" [size]="16" />{{ problem(e) }}</p> }
                <button type="submit" class="btn-gold login-btn mt-6 w-full" [disabled]="busy()">{{ 'login.verify' | t }}</button>
                <button type="button" class="mt-4 w-full text-center text-[13px] text-muted hover:text-ink" (click)="back()">{{ 'common.back' | t }}</button>
              </form>
            }
            @case ('forgot') {
              <form class="mt-7" novalidate (ngSubmit)="forgot()">
                <label class="login-label" for="femail">{{ 'login.email' | t }}</label>
                <input id="femail" type="email" autocomplete="username" class="input login-input" name="femail" maxlength="254"
                  [attr.aria-invalid]="!!show('email')" [attr.aria-describedby]="show('email') ? 'femail-err' : null"
                  [ngModel]="email()" (ngModelChange)="email.set($event)" (blur)="touch('email')" />
                <tt-field-error for="femail-err" [error]="show('email')" />
                @if (error(); as e) { <p class="login-alert mt-4" role="alert"><tt-icon name="alert" [size]="16" />{{ problem(e) }}</p> }
                <button type="submit" class="btn-gold login-btn mt-6 w-full" [disabled]="busy()">{{ 'login.sendLink' | t }}</button>
                <button type="button" class="mt-4 w-full text-center text-[13px] text-muted hover:text-ink" (click)="go('password')">{{ 'common.back' | t }}</button>
              </form>
            }
            @case ('sent') {
              <p class="mt-7 rounded-2xl bg-ok-soft px-4 py-3 text-[14px] text-ok" role="status">{{ 'login.sent' | t }}</p>
              <button type="button" class="btn-ghost login-btn mt-5 w-full" (click)="go('password')">{{ 'login.backToSignIn' | t }}</button>
            }
          }
        </div>
      </section>
    </main>
  `,
})
export class LoginPage implements OnInit {
  private readonly api = inject(Api);
  private readonly session = inject(Session);
  private readonly router = inject(Router);
  private readonly route = inject(ActivatedRoute);
  private readonly host = inject(ElementRef<HTMLElement>);
  protected readonly i18n = inject(I18n);
  protected readonly langs = ['ka', 'en'] as const;
  protected readonly auth = inject(AuthState);
  protected readonly step = signal<Step>('password');
  protected readonly email = signal('');
  protected readonly password = signal('');
  protected readonly code = signal('');
  protected readonly accessCode = signal('');
  protected readonly reveal = signal(false);
  protected readonly error = signal<Problem | null>(null);
  protected readonly busy = signal(false);
  protected readonly notice = signal<string | null>(null);
  protected readonly points = [
    { icon: 'rules', key: 'login.pt.rules' },
    { icon: 'check', key: 'login.pt.approve' },
    { icon: 'receipt', key: 'login.pt.receipts' },
  ];
  /** Fields the person has left (or tried to submit): only those show their message. */
  private readonly touched = signal<ReadonlySet<string>>(new Set());
  private readonly checks = computed<Record<string, string | null>>(() => ({
    email: email(this.email()),
    password: passwordEntered(this.password()),
    code: secondFactor(this.code()),
    access: required('val.accessRequired')(this.accessCode()),
  }));

  async ngOnInit(): Promise<void> {
    try {
      const q = this.route.snapshot.queryParamMap;
      const g = q.get('google');
      if (g && g !== 'ok') this.notice.set('login.google.' + (['not_allowed', 'expired', 'cancelled', 'off', 'link_required'].includes(g) ? g : 'failed'));
      await this.session.loadMe();
      const stage = this.auth.me()?.stage;
      if (stage === 'mfa') this.step.set('mfa'); // also after Google (?next=mfa)
      else if (stage === 'onboarding') await this.router.navigateByUrl('/onboarding');
      else if (this.auth.me()?.authenticated) await this.done();
    } catch {
      /* offline: the form still renders */
    }
  }

  protected title(): string {
    return { password: 'login.title', mfa: 'login.mfaTitle', forgot: 'login.forgotTitle', sent: 'login.forgotTitle' }[this.step()];
  }

  protected lead(): string | null {
    return { password: null, mfa: 'login.mfaLead', forgot: 'login.forgotLead', sent: 'login.sentLead' }[this.step()];
  }

  protected show(field: string): string | null {
    return this.touched().has(field) ? this.checks()[field] : null;
  }

  protected touch(...fields: string[]): void {
    this.touched.set(new Set([...this.touched(), ...fields]));
  }

  protected async back(): Promise<void> {
    await firstValueFrom(this.api.logout()).catch(() => undefined); // drop the half-open session
    this.go('password');
  }

  protected problem(e: Problem): string {
    const key = 'auth.err.' + e.code;
    return this.i18n.has(key) ? this.i18n.t(key) : this.i18n.t('auth.err.generic');
  }

  protected go(step: Step): void {
    this.error.set(null);
    this.notice.set(null);
    this.code.set('');
    this.touched.set(new Set());
    this.step.set(step);
  }

  async signIn(): Promise<void> {
    if (!this.valid('email', 'password')) return;
    await this.run(async () => {
      const r = await firstValueFrom(this.api.login(this.email().trim(), this.password()));
      this.password.set('');
      if (r.next === 'mfa') {
        await this.session.loadMe();
        this.go('mfa');
      } else if (r.next === 'onboarding') await this.router.navigateByUrl('/onboarding');
      else if (r.next === 'verify_email') await this.router.navigate(['/signup'], { queryParams: { email: this.email().trim() } });
    });
  }

  async verify(): Promise<void> {
    if (!this.valid('code')) return;
    await this.run(async () => {
      const r = await firstValueFrom(this.api.loginMfa(this.code().replace(/\s/g, '')));
      if (r.next === 'onboarding') {
        await this.router.navigateByUrl('/onboarding');
        return;
      }
      if (r.recovery_used) {
        await this.session.signedIn();
        await this.router.navigate(['/account'], { queryParams: { recovery: 'used' } }); // set a new authenticator up
        return;
      }
      await this.done();
    });
  }

  async demo(): Promise<void> {
    if (this.auth.me()?.access_code_required && !this.valid('access')) return;
    await this.run(async () => {
      await firstValueFrom(this.api.demoLogin(this.accessCode(), this.i18n.lang()));
      await this.session.loadMe();
      this.go('mfa'); // the demo shows the second step too, with 999999 (ADR-0021 §3)
    });
  }

  async forgot(): Promise<void> {
    if (!this.valid('email')) return;
    await this.run(async () => {
      await firstValueFrom(this.api.forgotPassword(this.email().trim()));
      this.step.set('sent');
    });
  }

  /** Shows every message of these fields; false (and focus on the first wrong one) if any is wrong. */
  private valid(...fields: string[]): boolean {
    this.touch(...fields);
    const wrong = fields.find((f) => this.checks()[f] !== null);
    if (!wrong) return true;
    const id = { email: this.step() === 'forgot' ? 'femail' : 'email', password: 'password', code: 'otp', access: 'access' }[wrong];
    queueMicrotask(() => (this.host.nativeElement as HTMLElement).querySelector<HTMLInputElement>('#' + id)?.focus());
    return false;
  }

  private async done(): Promise<void> {
    await this.session.signedIn();
    await this.router.navigateByUrl(safeNext(this.route.snapshot.queryParamMap.get('next')));
  }

  private async run(fn: () => Promise<void>): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    try {
      await fn();
    } catch (e) {
      this.error.set(e as Problem);
    } finally {
      this.busy.set(false);
    }
  }
}
