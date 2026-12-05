import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, OnInit, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { AuthState } from '../core/auth';
import { I18n, TPipe } from '../core/i18n';
import { DeviceSession, Problem, TotpSetup } from '../core/models';
import { Session } from '../core/session';
import { Icon } from './icon';

/** Sign-in & security (ADR-0015): password, authenticator app + recovery codes, signed-in devices. */
@Component({
  selector: 'tt-account-security',
  imports: [FormsModule, DatePipe, TPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="card p-5 sm:p-6" aria-labelledby="sec-h">
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 id="sec-h" class="flex items-center gap-2 font-display text-[16px] font-bold"><tt-icon name="lock" [size]="18" />{{ 'sec.title' | t }}</h2>
          <p class="mt-1 text-[13px] text-muted">{{ user()?.email }}</p>
        </div>
        <button type="button" class="btn-ghost !min-h-9 !text-[13px]" [disabled]="busy()" (click)="logout()"><tt-icon name="logout" [size]="15" />{{ 'account.logout' | t }}</button>
      </div>

      @if (error(); as e) {
        <p class="mt-3 rounded-xl bg-danger-soft px-3 py-2 text-[13px] text-danger" role="alert">{{ problem(e) }}</p>
      }
      @if (notice(); as n) {
        <p class="mt-3 rounded-xl bg-ok-soft px-3 py-2 text-[13px] text-ok" role="status">{{ n | t }}</p>
      }

      <ul class="mt-4 divide-y divide-line">
        <!-- 2FA -->
        <li class="py-3.5">
          <div class="flex flex-wrap items-center gap-3">
            <span class="sec-ico" [class.sec-ok]="user()?.totp"><tt-icon name="shield" [size]="16" /></span>
            <div class="min-w-0 flex-1">
              <p class="text-[14.5px] font-semibold">{{ 'sec.totp' | t }}</p>
              <p class="text-[12.5px] text-muted">{{ (user()?.totp ? 'sec.totpOn' : 'sec.totpOff') | t }}</p>
            </div>
            @if (user()?.totp) {
              <button type="button" class="btn-ghost !min-h-9 !text-[13px]" [disabled]="busy()" (click)="renewCodes()">{{ 'sec.newCodes' | t }}</button>
              @if (auth.me()?.demo_mode) {
                <button type="button" class="btn-ghost !min-h-9 !text-[13px]" [disabled]="busy()" (click)="disableTotp()">{{ 'sec.turnOff' | t }}</button>
              }
            } @else if (!setup()) {
              <button type="button" class="btn-gold !min-h-9 !text-[13px]" [disabled]="busy()" (click)="beginTotp()">{{ 'sec.turnOn' | t }}</button>
            }
          </div>
          @if (setup(); as s) {
            <div class="mt-4 grid gap-4 rounded-2xl bg-paper p-4 sm:grid-cols-[auto_1fr]">
              <img [src]="s.qr_data_uri" width="168" height="168" class="mx-auto rounded-xl bg-white" [alt]="'sec.qrAlt' | t" />
              <form class="min-w-0" (ngSubmit)="confirmTotp()">
                <p class="text-[13.5px] leading-relaxed">{{ 'sec.scan' | t }}</p>
                <p class="mt-2 text-[12px] text-muted">{{ 'sec.manual' | t }}</p>
                <code class="mono mt-1 block break-all rounded-lg bg-white px-2 py-1.5 text-[12.5px]">{{ s.secret }}</code>
                <label class="mt-3 block text-[13px] text-muted" for="totp-code">{{ 'sec.enterCode' | t }}</label>
                <div class="mt-1 flex gap-2">
                  <input id="totp-code" name="code" class="input mono flex-1 text-center tracking-[0.25em]" inputmode="numeric" autocomplete="one-time-code" maxlength="6" [ngModel]="code()" (ngModelChange)="code.set($event)" />
                  <button type="submit" class="btn-gold" [disabled]="busy() || code().length !== 6">{{ 'sec.confirm' | t }}</button>
                </div>
              </form>
            </div>
          }
          @if (codes(); as list) {
            <div class="mt-4 rounded-2xl bg-gold-soft p-4">
              <p class="text-[13.5px] font-semibold">{{ 'sec.codesTitle' | t }}</p>
              <p class="mt-1 text-[12.5px] text-muted">{{ 'sec.codesHint' | t }}</p>
              <ol class="mono mt-3 grid grid-cols-2 gap-x-4 gap-y-1 text-[13.5px]">
                @for (c of list; track c) { <li>{{ c }}</li> }
              </ol>
              <div class="mt-3 flex gap-2">
                <button type="button" class="btn-ghost !min-h-9 !text-[13px]" (click)="copyCodes(list)">{{ 'sec.copy' | t }}</button>
                <button type="button" class="btn-dark !min-h-9 !text-[13px]" (click)="codes.set(null)">{{ 'sec.saved' | t }}</button>
              </div>
            </div>
          }
        </li>

        <!-- Password -->
        <li class="py-3.5">
          <div class="flex flex-wrap items-center gap-3">
            <span class="sec-ico" [class.sec-ok]="user()?.has_password"><tt-icon name="key" [size]="16" /></span>
            <div class="min-w-0 flex-1">
              <p class="text-[14.5px] font-semibold">{{ 'sec.password' | t }}</p>
              <p class="text-[12.5px] text-muted">
                @if (user()?.password_changed_at; as at) { {{ 'sec.changedAt' | t: { date: (at | date: 'dd.MM.yyyy') ?? '' } }} } @else { {{ 'sec.noPassword' | t }} }
              </p>
            </div>
            @if (!pwOpen()) {
              <button type="button" class="btn-ghost !min-h-9 !text-[13px]" (click)="pwOpen.set(true)">{{ (user()?.has_password ? 'sec.change' : 'sec.set') | t }}</button>
            }
          </div>
          @if (pwOpen()) {
            <form class="mt-3 flex flex-col gap-2 sm:flex-row" (ngSubmit)="changePassword()">
              <label class="sr-only" for="new-pw">{{ 'sec.newPassword' | t }}</label>
              <input id="new-pw" type="password" name="pw" autocomplete="new-password" class="input flex-1" [placeholder]="'sec.pwRule' | t" [ngModel]="pw()" (ngModelChange)="pw.set($event)" />
              <button type="submit" class="btn-gold" [disabled]="busy() || pw().length < 12">{{ 'sec.save' | t }}</button>
              <button type="button" class="btn-ghost" (click)="pwOpen.set(false); pw.set('')">{{ 'common.cancel' | t }}</button>
            </form>
          }
        </li>

        <!-- Devices -->
        <li class="py-3.5">
          <div class="flex flex-wrap items-center gap-3">
            <span class="sec-ico"><tt-icon name="user" [size]="16" /></span>
            <div class="min-w-0 flex-1">
              <p class="text-[14.5px] font-semibold">{{ 'sec.devices' | t }}</p>
              <p class="text-[12.5px] text-muted">{{ 'sec.devicesHint' | t: { n: devices().length } }}</p>
            </div>
            @if (others() > 0) {
              <button type="button" class="btn-ghost !min-h-9 !text-[13px]" [disabled]="busy()" (click)="revokeOthers()">{{ 'sec.signOutOthers' | t }}</button>
            }
          </div>
          <ul class="mt-2 flex flex-col gap-1.5">
            @for (d of devices(); track d.id) {
              <li class="flex items-center gap-3 rounded-xl bg-paper px-3 py-2 text-[13px]">
                <span class="min-w-0 flex-1">
                  <span class="block truncate font-semibold">{{ browser(d.user_agent) }} @if (d.current) { <span class="chip ml-1 bg-ok-soft !text-[11px] text-ok">{{ 'sec.thisDevice' | t }}</span> }</span>
                  <span class="block text-[11.5px] text-muted">{{ d.ip ?? '—' }} · {{ d.last_seen_at | date: 'dd.MM · HH:mm' }}</span>
                </span>
                @if (!d.current) {
                  <button type="button" class="text-[12.5px] font-semibold text-danger hover:underline" [disabled]="busy()" (click)="revoke(d.id)">{{ 'sec.signOut' | t }}</button>
                }
              </li>
            }
          </ul>
        </li>
      </ul>
    </section>
  `,
})
export class AccountSecurity implements OnInit {
  private readonly api = inject(Api);
  private readonly session = inject(Session);
  private readonly router = inject(Router);
  private readonly i18n = inject(I18n);
  protected readonly auth = inject(AuthState);
  protected readonly user = computed(() => this.auth.me()?.user ?? null);
  protected readonly devices = signal<DeviceSession[]>([]);
  protected readonly others = computed(() => this.devices().filter((d) => !d.current).length);
  protected readonly setup = signal<TotpSetup | null>(null);
  protected readonly codes = signal<string[] | null>(null);
  protected readonly code = signal('');
  protected readonly pw = signal('');
  protected readonly pwOpen = signal(false);
  protected readonly busy = signal(false);
  protected readonly error = signal<Problem | null>(null);
  protected readonly notice = signal<string | null>(null);

  ngOnInit(): void {
    void this.loadDevices();
  }

  protected problem(e: Problem): string {
    const key = 'auth.err.' + e.code;
    return this.i18n.has(key) ? this.i18n.t(key) : this.i18n.t('auth.err.generic');
  }

  protected browser(ua: string | null): string {
    if (!ua) return this.i18n.t('sec.unknownDevice');
    const name = /Edg\//.test(ua) ? 'Edge' : /Chrome\//.test(ua) ? 'Chrome' : /Firefox\//.test(ua) ? 'Firefox' : /Safari\//.test(ua) ? 'Safari' : 'Browser';
    const os = /Windows/.test(ua) ? 'Windows' : /Android/.test(ua) ? 'Android' : /iPhone|iPad/.test(ua) ? 'iOS' : /Mac OS/.test(ua) ? 'macOS' : /Linux/.test(ua) ? 'Linux' : '';
    return os ? `${name} · ${os}` : name;
  }

  private async loadDevices(): Promise<void> {
    try {
      this.devices.set((await firstValueFrom(this.api.sessions())).sessions);
    } catch {
      this.devices.set([]); // bearer-token callers have no device list
    }
  }

  private async run(fn: () => Promise<void>): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    this.notice.set(null);
    try {
      await fn();
    } catch (e) {
      this.error.set(e as Problem);
    } finally {
      this.busy.set(false);
    }
  }

  beginTotp(): Promise<void> {
    return this.run(async () => this.setup.set(await firstValueFrom(this.api.totpBegin())));
  }

  confirmTotp(): Promise<void> {
    return this.run(async () => {
      const r = await firstValueFrom(this.api.totpConfirm(this.code().trim()));
      this.setup.set(null);
      this.code.set('');
      this.codes.set(r.recovery_codes);
      await this.session.loadMe();
    });
  }

  renewCodes(): Promise<void> {
    return this.run(async () => this.codes.set((await firstValueFrom(this.api.newRecoveryCodes())).recovery_codes));
  }

  disableTotp(): Promise<void> {
    return this.run(async () => {
      await firstValueFrom(this.api.totpDisable());
      this.codes.set(null);
      await this.session.loadMe();
    });
  }

  changePassword(): Promise<void> {
    return this.run(async () => {
      await firstValueFrom(this.api.changePassword(this.pw()));
      this.pw.set('');
      this.pwOpen.set(false);
      this.notice.set('sec.passwordSaved');
      await this.session.loadMe();
      await this.loadDevices();
    });
  }

  revoke(id: string): Promise<void> {
    return this.run(async () => {
      await firstValueFrom(this.api.revokeSession(id));
      await this.loadDevices();
    });
  }

  revokeOthers(): Promise<void> {
    return this.run(async () => {
      await firstValueFrom(this.api.revokeOtherSessions());
      await this.loadDevices();
    });
  }

  copyCodes(list: string[]): void {
    void navigator.clipboard?.writeText(list.join('\n'));
    this.notice.set('sec.copied');
  }

  logout(): Promise<void> {
    return this.run(async () => {
      await this.session.logout();
      await this.router.navigateByUrl('/login');
    });
  }
}
