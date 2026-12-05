import { ChangeDetectionStrategy, Component, OnInit, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { I18n, TPipe } from '../core/i18n';
import { CompanyForm, OnboardingPath, OnboardingState, Problem } from '../core/models';
import { Session } from '../core/session';
import { CompanyFormFields, EMPTY_COMPANY } from '../ui/company-form';
import { adultBirthDate, gePhone, personName, sixDigits } from '../core/validate';
import { FieldError } from '../ui/field-error';
import { Icon } from '../ui/icon';

/** Screen numbers follow the server's steps (control_plane/identity/domain.py Step). */
const PROFILE = 1;
const TYPE = 2;
const DETAILS = 3;
const PHONE = 4;
const CONSENTS = 5;
const AUTHENTICATOR = 6;
const TEAM = 7;
const DONE = 8;

/**
 * Onboarding (ADR-0021 §5): one question per screen, each answer saved at once, resumed where the person stopped.
 * The server decides which steps are open; this page only shows them.
 */
@Component({
  selector: 'tt-onboarding',
  imports: [FormsModule, TPipe, Icon, CompanyFormFields, FieldError],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <main class="login-single">
      <section class="login-side relative">
        <div class="login-card">
          @if (state(); as st) {
            @if (screen() < DONE) {
              <p class="text-[13px] font-semibold text-muted">{{ 'ob.stepOf' | t: { n: visibleStep(), total: st.total } }}</p>
              <div class="ob-progress" role="progressbar" [attr.aria-valuenow]="visibleStep()" aria-valuemin="1" [attr.aria-valuemax]="st.total">
                <span [style.width.%]="(visibleStep() / st.total) * 100"></span>
              </div>
            }
            <h1 class="mt-6 font-display text-[30px] leading-[1.12] font-semibold tracking-[-0.01em] text-ink sm:text-[36px]">{{ 'ob.t' + screen() | t }}</h1>
            <p class="mt-3 text-[15.5px] leading-relaxed text-muted">{{ 'ob.l' + screen() | t }}</p>

            @switch (screen()) {
              @case (PROFILE) {
                <form class="mt-7" novalidate (ngSubmit)="saveProfile()">
                  <label class="login-label" for="fn">{{ 'ob.firstName' | t }}</label>
                  <input id="fn" class="input login-input" name="fn" autocomplete="given-name" maxlength="80" [(ngModel)]="firstName" [attr.aria-invalid]="!!show('fn')" [attr.aria-describedby]="show('fn') ? 'fn-err' : null" (blur)="touch('fn')" />
                  <tt-field-error for="fn-err" [error]="show('fn')" />
                  <label class="login-label mt-4" for="ln">{{ 'ob.lastName' | t }}</label>
                  <input id="ln" class="input login-input" name="ln" autocomplete="family-name" maxlength="80" [(ngModel)]="lastName" [attr.aria-invalid]="!!show('ln')" [attr.aria-describedby]="show('ln') ? 'ln-err' : null" (blur)="touch('ln')" />
                  <tt-field-error for="ln-err" [error]="show('ln')" />
                  <p class="login-label mt-4">{{ 'ob.lang' | t }}</p>
                  <div class="mt-2 grid grid-cols-2 gap-2">
                    @for (l of langs; track l) {
                      <button type="button" class="ob-choice justify-center" [attr.aria-pressed]="lang() === l" (click)="pickLang(l)">{{ 'ob.lang.' + l | t }}</button>
                    }
                  </div>
                  @if (error(); as e) { <p class="mt-3 text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
                  <button type="submit" class="btn-dark login-btn mt-6 w-full" [disabled]="busy()">{{ 'ob.next' | t }}</button>
                </form>
              }
              @case (TYPE) {
                <div class="mt-7 grid gap-3">
                  @for (k of kinds; track k) {
                    <button type="button" class="ob-choice" [attr.aria-pressed]="st.account_type === k" [disabled]="busy()" (click)="saveType(k)">
                      <tt-icon [name]="k === 'company' ? 'store' : 'user'" [size]="20" />
                      <span><b class="block">{{ 'ob.kind.' + k | t }}</b><span class="text-[13px] text-muted">{{ 'ob.kind.' + k + '.sub' | t }}</span></span>
                    </button>
                  }
                </div>
                @if (error(); as e) { <p class="mt-3 text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
              }
              @case (DETAILS) {
                @if (st.account_type === 'company') {
                  <tt-company-form class="mt-7 block" [initial]="company" [choices]="st.choices" [busy]="busy()" (submitted)="saveCompany($event)">
                    @if (error(); as e) { <p class="mt-3 text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
                  </tt-company-form>
                } @else {
                  <form class="mt-7" novalidate (ngSubmit)="saveIndividual()">
                    <label class="login-label" for="bd">{{ 'ob.birthDate' | t }}</label>
                    <input id="bd" type="date" class="input login-input" name="bd" autocomplete="bday" [(ngModel)]="birthDate" [attr.aria-invalid]="!!show('bd')" [attr.aria-describedby]="show('bd') ? 'bd-err' : null" (blur)="touch('bd')" />
                  <tt-field-error for="bd-err" [error]="show('bd')" />
                    <p class="mt-2 text-[12.5px] text-muted">{{ 'ob.adultNote' | t }}</p>
                    @if (error(); as e) { <p class="mt-3 text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
                    <button type="submit" class="btn-dark login-btn mt-6 w-full" [disabled]="busy()">{{ 'ob.next' | t }}</button>
                  </form>
                }
              }
              @case (PHONE) {
                @if (!phoneSent()) {
                  <form class="mt-7" novalidate (ngSubmit)="sendPhone()">
                    <label class="login-label" for="ph">{{ 'ob.phone' | t }}</label>
                    <div class="mt-1.5 flex gap-2">
                      <span class="input grid h-11 w-20 shrink-0 place-items-center text-[15px] text-muted">+995</span>
                      <input id="ph" type="tel" class="input h-11 text-[15px]" name="ph" inputmode="tel" autocomplete="tel-national" placeholder="5XX XX XX XX" [(ngModel)]="phone" [attr.aria-invalid]="!!show('ph')" [attr.aria-describedby]="show('ph') ? 'ph-err' : null" (blur)="touch('ph')" />
                    </div>
                    <tt-field-error for="ph-err" [error]="show('ph')" />
                    @if (error(); as e) { <p class="mt-3 text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
                    <button type="submit" class="btn-dark login-btn mt-6 w-full" [disabled]="busy()">{{ 'ob.sendCode' | t }}</button>
                  </form>
                } @else {
                  <form class="mt-7" novalidate (ngSubmit)="verifyPhone()">
                    <p class="text-[14px] text-muted">{{ 'ob.codeSentTo' | t }} <b class="mono text-ink">{{ phoneSent() }}</b></p>
                    <input id="pc" class="input mono login-otp mt-4" name="pc" autocomplete="one-time-code" inputmode="numeric" maxlength="6" placeholder="••••••" [attr.aria-label]="'ob.smsCode' | t" [(ngModel)]="phoneCode" [attr.aria-invalid]="!!show('pc')" [attr.aria-describedby]="show('pc') ? 'pc-err' : null" (blur)="touch('pc')" />
                    <tt-field-error for="pc-err" [error]="show('pc')" />
                    @if (error(); as e) { <p class="mt-3 text-center text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
                    <button type="submit" class="btn-gold login-btn mt-6 w-full" [disabled]="busy()">{{ 'login.verify' | t }}</button>
                    <button type="button" class="mt-4 w-full text-center text-[13px] text-muted hover:text-ink" (click)="phoneSent.set(null)">{{ 'ob.changePhone' | t }}</button>
                  </form>
                }
              }
              @case (CONSENTS) {
                <form class="mt-7 grid gap-4" novalidate (ngSubmit)="saveConsents()">
                  @for (k of consentKinds; track k) {
                    <label class="ob-check">
                      <input type="checkbox" class="mt-0.5 size-4 accent-gold" [name]="k" [(ngModel)]="consents[k]" />
                      <span>
                        {{ 'ob.consent.' + k | t }}
                        @if (k !== 'marketing') { <a class="font-semibold text-gold-dark hover:underline" [href]="'/legal/' + k + '-' + i18n.lang() + '.html'" target="_blank" rel="noopener">{{ 'ob.read' | t }}</a> }
                        @else { <span class="text-muted">({{ 'ob.optional' | t }})</span> }
                      </span>
                    </label>
                  }
                  <tt-field-error for="consents-err" [error]="show('consents')" />
                  <p class="text-[12px] text-muted">{{ 'ob.consentVersion' | t: { v: st.consent_version } }}</p>
                  @if (error(); as e) { <p class="text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
                  <button type="submit" class="btn-dark login-btn mt-2 w-full" [disabled]="busy()">{{ 'ob.agree' | t }}</button>
                </form>
              }
              @case (AUTHENTICATOR) {
                @if (codes(); as list) {
                  <p class="mt-6 rounded-2xl bg-warn-soft px-4 py-3 text-[13.5px] text-ink" role="note">{{ 'ob.codesNote' | t }}</p>
                  <ul class="ob-codes mono">
                    @for (c of list; track c) { <li>{{ c }}</li> }
                  </ul>
                  <button type="button" class="btn-ghost login-btn mt-3 w-full" (click)="copyCodes(list)"><tt-icon name="file" [size]="16" />{{ (copied() ? 'ob.copied' : 'ob.copy') | t }}</button>
                  <label class="ob-check mt-5">
                    <input type="checkbox" class="mt-0.5 size-4 accent-gold" name="stored" [(ngModel)]="stored" />
                    <span>{{ 'ob.stored' | t }}</span>
                  </label>
                  <tt-field-error for="stored-err" [error]="show('stored')" />
                  @if (error(); as e) { <p class="mt-3 text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
                  <button type="button" class="btn-dark login-btn mt-6 w-full" [disabled]="busy()" (click)="confirmStored()">{{ 'ob.next' | t }}</button>
                } @else if (st.totp) {
                  <p class="mt-6 rounded-2xl bg-ok-soft px-4 py-3 text-[13.5px] text-ok" role="status">{{ 'ob.totpOn' | t }}</p>
                  <label class="ob-check mt-5">
                    <input type="checkbox" class="mt-0.5 size-4 accent-gold" name="stored2" [(ngModel)]="stored" />
                    <span>{{ 'ob.stored' | t }}</span>
                  </label>
                  <tt-field-error for="stored-err" [error]="show('stored')" />
                  @if (error(); as e) { <p class="mt-3 text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
                  <button type="button" class="btn-dark login-btn mt-6 w-full" [disabled]="busy()" (click)="confirmStored()">{{ 'ob.next' | t }}</button>
                } @else if (qr(); as q) {
                  <ol class="mt-6 grid gap-2 text-[14px] text-ink">
                    <li>1. {{ 'ob.totp1' | t }}</li>
                    <li>2. {{ 'ob.totp2' | t }}</li>
                    <li>3. {{ 'ob.totp3' | t }}</li>
                  </ol>
                  <img class="mx-auto mt-5 size-48 rounded-2xl bg-white p-2 ring-1 ring-line" [src]="q.qr" [alt]="'ob.qrAlt' | t" />
                  <p class="mt-3 text-center text-[12.5px] text-muted">{{ 'ob.manual' | t }} <span class="mono break-all text-ink">{{ q.secret }}</span></p>
                  <form class="mt-5" novalidate (ngSubmit)="confirmTotp()">
                    <input id="tc" class="input mono login-otp" name="tc" autocomplete="one-time-code" inputmode="numeric" maxlength="6" placeholder="••••••" [attr.aria-label]="'login.mfaLabel' | t" [(ngModel)]="totpCode" [attr.aria-invalid]="!!show('tc')" [attr.aria-describedby]="show('tc') ? 'tc-err' : null" (blur)="touch('tc')" />
                    <tt-field-error for="tc-err" [error]="show('tc')" />
                    @if (error(); as e) { <p class="mt-3 text-center text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
                    <button type="submit" class="btn-gold login-btn mt-5 w-full" [disabled]="busy()">{{ 'login.verify' | t }}</button>
                  </form>
                } @else {
                  @if (error(); as e) { <p class="mt-6 text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
                  <button type="button" class="btn-dark login-btn mt-7 w-full" [disabled]="busy()" (click)="beginTotp()">{{ 'ob.showQr' | t }}</button>
                }
              }
              @case (TEAM) {
                <p class="mt-6 rounded-2xl bg-white px-4 py-3 text-[14px] text-muted ring-1 ring-line">{{ 'ob.teamSoon' | t }}</p>
                @if (error(); as e) { <p class="mt-3 text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
                <button type="button" class="btn-dark login-btn mt-6 w-full" [disabled]="busy()" (click)="skipTeam()">{{ 'ob.skip' | t }}</button>
              }
              @default {
                <span class="mt-7 grid size-14 place-items-center rounded-2xl bg-ok-soft text-ok"><tt-icon name="check" [size]="26" /></span>
                @if (st.account_type === 'company') { <p class="mt-4 text-[14px] text-muted">{{ 'ob.basicNote' | t }}</p> }
                @if (error(); as e) { <p class="mt-3 text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
                <button type="button" class="btn-gold login-btn mt-6 w-full" [disabled]="busy()" (click)="finish()">{{ 'ob.start' | t }}</button>
              }
            }
            @if (screen() > PROFILE && screen() < DONE && !codes()) {
              <button type="button" class="mt-4 w-full text-center text-[13px] text-muted hover:text-ink" (click)="back()">{{ 'common.back' | t }}</button>
            }
            <button type="button" class="mt-6 w-full text-center text-[12.5px] text-muted hover:text-ink" (click)="signOut()">{{ 'ob.later' | t }}</button>
          } @else if (error(); as e) {
            <p class="text-[14px] text-danger" role="alert">{{ problem(e) }}</p>
          }
        </div>
      </section>
    </main>
  `,
})
export class OnboardingPage implements OnInit {
  private readonly api = inject(Api);
  private readonly session = inject(Session);
  private readonly router = inject(Router);
  protected readonly i18n = inject(I18n);
  protected readonly PROFILE = PROFILE;
  protected readonly TYPE = TYPE;
  protected readonly DETAILS = DETAILS;
  protected readonly PHONE = PHONE;
  protected readonly CONSENTS = CONSENTS;
  protected readonly AUTHENTICATOR = AUTHENTICATOR;
  protected readonly TEAM = TEAM;
  protected readonly DONE = DONE;
  protected readonly langs = ['ka', 'en'] as const;
  protected readonly kinds = ['company', 'individual'] as const;
  protected readonly consentKinds = ['terms', 'privacy', 'marketing'] as const;

  protected readonly state = signal<OnboardingState | null>(null);
  protected readonly screen = signal(PROFILE);
  protected readonly busy = signal(false);
  protected readonly error = signal<Problem | null>(null);
  protected readonly lang = signal<'ka' | 'en'>('ka');
  protected readonly phoneSent = signal<string | null>(null);
  protected readonly qr = signal<{ qr: string; secret: string } | null>(null);
  protected readonly codes = signal<string[] | null>(null);
  protected readonly copied = signal(false);
  /** Individuals have no team step: their "done" screen is step 7 of 6, shown as the last one. */
  protected readonly visibleStep = computed(() => Math.min(this.screen(), this.state()?.total ?? 7));

  protected firstName = '';
  protected lastName = '';
  protected birthDate = '';
  protected phone = '';
  protected phoneCode = '';
  protected totpCode = '';
  protected stored = false;
  protected consents: Record<'terms' | 'privacy' | 'marketing', boolean> = { terms: false, privacy: false, marketing: false };
  protected company: CompanyForm = { ...EMPTY_COMPANY };

  /** Fields left or submitted: only those show their message (core/validate.ts). */
  private readonly touched = signal<ReadonlySet<string>>(new Set());

  protected show(field: string): string | null {
    return this.touched().has(field) ? this.check(field) : null;
  }

  protected touch(...fields: string[]): void {
    this.touched.set(new Set([...this.touched(), ...fields]));
  }

  private check(field: string): string | null {
    switch (field) {
      case 'fn':
        return personName('val.firstName')(this.firstName);
      case 'ln':
        return personName('val.lastName')(this.lastName);
      case 'bd':
        return adultBirthDate()(this.birthDate);
      case 'ph':
        return gePhone(this.phone);
      case 'pc':
        return sixDigits(this.phoneCode);
      case 'tc':
        return sixDigits(this.totpCode);
      case 'consents':
        return this.consents.terms && this.consents.privacy ? null : 'val.consents';
      case 'stored':
        return this.stored ? null : 'val.stored';
      default:
        return null;
    }
  }

  /** Shows the messages of these fields and focuses the first wrong one; true when all are right. */
  private valid(...fields: string[]): boolean {
    this.touch(...fields);
    const wrong = fields.find((f) => this.check(f) !== null);
    if (wrong) queueMicrotask(() => document.getElementById(wrong)?.focus());
    return !wrong;
  }

  async ngOnInit(): Promise<void> {
    await this.run(async () => {
      await this.load();
      this.screen.set(this.state()?.step ?? PROFILE);
    });
  }

  protected problem(e: Problem): string {
    const key = 'auth.err.' + e.code;
    return this.i18n.has(key) ? this.i18n.t(key) : this.i18n.t('auth.err.generic');
  }

  protected pickLang(l: 'ka' | 'en'): void {
    this.lang.set(l);
    this.i18n.set(l);
  }

  async saveProfile(): Promise<void> {
    if (!this.valid('fn', 'ln')) return;
    return this.save('profile', { first_name: this.firstName.trim(), last_name: this.lastName.trim(), lang: this.lang() });
  }

  saveType(kind: 'company' | 'individual'): Promise<void> {
    return this.save('account-type', { account_type: kind });
  }

  saveCompany(form: CompanyForm): Promise<void> {
    this.company = form;
    return this.save('company', form);
  }

  async saveIndividual(): Promise<void> {
    if (!this.valid('bd')) return;
    return this.save('individual', { birth_date: this.birthDate });
  }

  async sendPhone(): Promise<void> {
    if (!this.valid('ph')) return;
    await this.run(async () => {
      const r = await firstValueFrom(this.api.onboardingSave<{ phone: string }>('phone', { phone: this.phone.trim() }));
      this.phoneSent.set(r.phone);
      this.phoneCode = '';
    });
  }

  async verifyPhone(): Promise<void> {
    if (!this.valid('pc')) return;
    return this.save('phone/verify', { code: this.phoneCode.trim() });
  }

  async saveConsents(): Promise<void> {
    if (!this.valid('consents')) return;
    return this.save('consents', { ...this.consents });
  }

  async beginTotp(): Promise<void> {
    await this.run(async () => {
      const r = await firstValueFrom(this.api.onboardingSave<{ secret: string; qr_data_uri: string }>('authenticator/begin'));
      this.qr.set({ qr: r.qr_data_uri, secret: r.secret });
    });
  }

  async confirmTotp(): Promise<void> {
    if (!this.valid('tc')) return;
    await this.run(async () => {
      const r = await firstValueFrom(this.api.onboardingSave<{ recovery_codes: string[] }>('authenticator/confirm', { code: this.totpCode.trim() }));
      this.codes.set(r.recovery_codes);
      this.qr.set(null);
    });
  }

  async copyCodes(list: string[]): Promise<void> {
    await navigator.clipboard?.writeText(list.join('\n')).catch(() => undefined);
    this.copied.set(true);
  }

  async confirmStored(): Promise<void> {
    if (!this.valid('stored')) return;
    await this.save('authenticator/stored', { stored: true });
    if (!this.error()) this.codes.set(null);
  }

  skipTeam(): Promise<void> {
    return this.save('team/skip');
  }

  async finish(): Promise<void> {
    await this.run(async () => {
      await firstValueFrom(this.api.onboardingSave('finish'));
      await this.session.signedIn();
      await this.router.navigateByUrl('/');
    });
  }

  protected back(): void {
    this.error.set(null);
    let to = this.screen() - 1;
    if (to === TEAM && this.state()?.account_type !== 'company') to = AUTHENTICATOR;
    if (to === AUTHENTICATOR && this.state()?.totp) to = CONSENTS; // the authenticator is set once
    this.touched.set(new Set());
    this.screen.set(Math.max(PROFILE, to));
  }

  async signOut(): Promise<void> {
    await this.session.logout().catch(() => undefined);
    await this.router.navigateByUrl('/login');
  }

  private async load(): Promise<void> {
    const st = await firstValueFrom(this.api.onboarding());
    this.state.set(st);
    this.firstName = st.profile.first_name ?? '';
    this.lastName = st.profile.last_name ?? '';
    this.lang.set(st.profile.lang === 'en' ? 'en' : 'ka');
    this.birthDate = st.birth_date ?? '';
    this.consents = { ...st.consents };
    if (st.company) {
      const c = st.company;
      this.company = {
        ...this.company,
        id_code: c.id_code ?? '',
        name: c.name ?? '',
        legal_form: c.legal_form ?? 'llc',
        legal_address: c.legal_address ?? '',
        industry: c.industry ?? 'horeca',
        size_band: c.size_band ?? '1-10',
      };
    }
  }

  /** Save one screen, then move to the step the server says comes next. */
  private async save(path: OnboardingPath, body: unknown = {}): Promise<void> {
    await this.run(async () => {
      await firstValueFrom(this.api.onboardingSave(path, body));
      await this.load();
      this.phoneSent.set(null);
      const st = this.state();
      let next = this.screen() + 1;
      if (next === AUTHENTICATOR && st?.totp && st.step > AUTHENTICATOR) next = TEAM; // already set up
      if (next === TEAM && st?.account_type !== 'company') next = DONE;
      this.touched.set(new Set());
      this.screen.set(next);
    });
  }

  private async run(fn: () => Promise<void>): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    try {
      await fn();
    } catch (e) {
      const p = e as Problem;
      if (p.status === 401) {
        await this.router.navigateByUrl('/login');
        return;
      }
      this.error.set(p);
    } finally {
      this.busy.set(false);
    }
  }
}
