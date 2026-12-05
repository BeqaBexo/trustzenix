import { ChangeDetectionStrategy, Component, OnInit, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { AuthState } from '../core/auth';
import { I18n, TPipe } from '../core/i18n';
import { Problem } from '../core/models';
import { Session } from '../core/session';
import { email, newPassword, sixDigits } from '../core/validate';
import { FieldError } from '../ui/field-error';
import { Icon } from '../ui/icon';

type Step = 'form' | 'code';

/**
 * Sign-up (ADR-0021 §4): email + password, then the 6-digit code from the email. The answer is the same whether
 * the email is new or taken; the hidden `website` field catches bots. Google sign-up lives on the sign-in page.
 */
@Component({
  selector: 'tt-signup',
  imports: [FormsModule, RouterLink, TPipe, Icon, FieldError],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <main class="login-single">
      <section class="login-side relative">
        <div class="login-card">
          <div class="login-lang" role="group" aria-label="Language">
            @for (l of langs; track l) {
              <button type="button" [class.login-lang-on]="i18n.lang() === l" [attr.aria-pressed]="i18n.lang() === l" (click)="i18n.set(l)">{{ l.toUpperCase() }}</button>
            }
          </div>
          <h1 class="font-display text-[34px] leading-[1.1] font-semibold tracking-[-0.01em] text-ink sm:text-[40px]">
            {{ (step() === 'form' ? 'signup.title' : 'signup.codeTitle') | t }}<span class="text-gold">.</span>
          </h1>
          @if (step() === 'code') {
            <p class="mt-3 text-[15px] leading-relaxed text-muted">{{ 'signup.codeLead' | t }} <b class="text-ink">{{ email() }}</b></p>
          }

          @if (step() === 'form') {
            <form class="mt-7" novalidate (ngSubmit)="register()">
              <label class="login-label" for="email">{{ 'login.email' | t }}</label>
              <input id="email" type="email" autocomplete="email" class="input login-input" name="email" maxlength="254"
                [attr.aria-invalid]="!!show('email')" [attr.aria-describedby]="show('email') ? 'email-err' : null"
                [ngModel]="email()" (ngModelChange)="email.set($event)" (blur)="touch('email')" />
              <tt-field-error for="email-err" [error]="show('email')" />
              <label class="login-label mt-4" for="password">{{ 'login.password' | t }}</label>
              <div class="relative">
                <input id="password" [type]="reveal() ? 'text' : 'password'" autocomplete="new-password" class="input login-input pr-12" name="password" maxlength="129"
                  [attr.aria-invalid]="!!show('password')" [attr.aria-describedby]="show('password') ? 'password-err' : 'password-hint'"
                  [ngModel]="password()" (ngModelChange)="password.set($event)" (blur)="touch('password')" />
                <button type="button" class="login-reveal" [attr.aria-label]="(reveal() ? 'login.hide' : 'login.show') | t" [attr.aria-pressed]="reveal()" (click)="reveal.set(!reveal())">
                  <tt-icon name="eye" [size]="18" />
                </button>
              </div>
              <tt-field-error for="password-err" [error]="show('password')" />
              @if (!show('password')) {
                <p id="password-hint" class="mt-1.5 text-[12.5px] text-muted">{{ 'signup.passwordHint' | t }} <span class="mono">{{ password().length }}/12</span></p>
              }
              <!-- Honeypot: invisible to people, filled in by bots -->
              <div class="sr-only" aria-hidden="true">
                <label for="website">Website</label>
                <input id="website" name="website" tabindex="-1" autocomplete="off" [ngModel]="website()" (ngModelChange)="website.set($event)" />
              </div>
              @if (error(); as e) { <p class="login-alert mt-4" role="alert"><tt-icon name="alert" [size]="16" />{{ problem(e) }}</p> }
              <button type="submit" class="btn-dark login-btn mt-6 w-full" [disabled]="busy()">{{ 'signup.submit' | t }}</button>
            </form>
            <p class="mt-6 text-center text-[14px] text-muted">{{ 'signup.haveAccount' | t }} <a routerLink="/login" class="font-semibold text-gold-dark hover:underline">{{ 'login.submit' | t }}</a></p>
          } @else {
            <form class="mt-7" novalidate (ngSubmit)="verify()">
              <label class="sr-only" for="otp">{{ 'signup.codeLabel' | t }}</label>
              <input id="otp" class="input mono login-otp" name="otp" autocomplete="one-time-code" inputmode="numeric" maxlength="6" autofocus placeholder="••••••"
                [attr.aria-invalid]="!!show('code')" [attr.aria-describedby]="show('code') ? 'otp-err' : null"
                [ngModel]="code()" (ngModelChange)="code.set($event)" (blur)="touch('code')" />
              <tt-field-error for="otp-err" [error]="show('code')" />
              <p class="mt-3 text-center text-[13px] text-muted">{{ 'signup.codeHint' | t }}</p>
              @if (error(); as e) { <p class="login-alert mt-4" role="alert"><tt-icon name="alert" [size]="16" />{{ problem(e) }}</p> }
              @if (resent()) { <p class="mt-3 text-center text-[13px] text-ok" role="status">{{ 'signup.resent' | t }}</p> }
              <button type="submit" class="btn-gold login-btn mt-6 w-full" [disabled]="busy()">{{ 'login.verify' | t }}</button>
              <button type="button" class="mt-4 w-full text-center text-[13px] font-semibold text-gold-dark hover:underline" [disabled]="busy()" (click)="resend()">{{ 'signup.resend' | t }}</button>
              <button type="button" class="mt-2 w-full text-center text-[13px] text-muted hover:text-ink" (click)="step.set('form')">{{ 'common.back' | t }}</button>
            </form>
            <p class="mt-6 text-center text-[13.5px] text-muted">{{ 'signup.codeHaveAccount' | t }} <a routerLink="/login" class="font-semibold text-gold-dark hover:underline">{{ 'login.submit' | t }}</a></p>
          }
        </div>
      </section>
    </main>
  `,
})
export class SignupPage implements OnInit {
  private readonly api = inject(Api);
  private readonly session = inject(Session);
  private readonly router = inject(Router);
  private readonly route = inject(ActivatedRoute);
  protected readonly auth = inject(AuthState);
  protected readonly i18n = inject(I18n);
  protected readonly langs = ['ka', 'en'] as const;
  protected readonly step = signal<Step>('form');
  protected readonly email = signal('');
  protected readonly password = signal('');
  protected readonly website = signal('');
  protected readonly code = signal('');
  protected readonly error = signal<Problem | null>(null);
  protected readonly busy = signal(false);
  protected readonly resent = signal(false);
  protected readonly reveal = signal(false);
  private readonly touched = signal<ReadonlySet<string>>(new Set());
  private readonly checks = computed<Record<string, string | null>>(() => ({
    email: email(this.email()),
    password: newPassword(this.password()),
    code: sixDigits(this.code()),
  }));

  protected show(field: string): string | null {
    return this.touched().has(field) ? this.checks()[field] : null;
  }

  protected touch(...fields: string[]): void {
    this.touched.set(new Set([...this.touched(), ...fields]));
  }

  /** Shows the messages of these fields; true when all are right. */
  private valid(...fields: string[]): boolean {
    this.touch(...fields);
    const wrong = fields.find((f) => this.checks()[f] !== null);
    if (wrong) document.getElementById(wrong === 'code' ? 'otp' : wrong)?.focus();
    return !wrong;
  }

  ngOnInit(): void {
    const email = this.route.snapshot.queryParamMap.get('email');
    if (email) {
      // Signed in with an unconfirmed email: go straight to the code (and send a fresh one).
      this.email.set(email);
      this.step.set('code');
      void this.resend();
    }
  }

  protected problem(e: Problem): string {
    const key = 'auth.err.' + e.code;
    return this.i18n.has(key) ? this.i18n.t(key) : this.i18n.t('auth.err.generic');
  }

  async register(): Promise<void> {
    if (!this.valid('email', 'password')) return;
    await this.run(async () => {
      const body = { email: this.email().trim(), password: this.password(), website: this.website(), lang: this.i18n.lang() };
      await firstValueFrom(this.api.signup(body));
      this.password.set('');
      this.touched.set(new Set());
      this.step.set('code');
    });
  }

  async verify(): Promise<void> {
    if (!this.valid('code')) return;
    await this.run(async () => {
      await firstValueFrom(this.api.signupVerify(this.email().trim(), this.code().replace(/\s/g, '')));
      await this.session.loadMe();
      await this.router.navigateByUrl('/onboarding');
    });
  }

  async resend(): Promise<void> {
    await this.run(async () => {
      await firstValueFrom(this.api.signupResend(this.email().trim()));
      this.resent.set(true);
    });
  }

  private async run(fn: () => Promise<void>): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    this.resent.set(false);
    try {
      await fn();
    } catch (e) {
      this.error.set(e as Problem);
    } finally {
      this.busy.set(false);
    }
  }
}
