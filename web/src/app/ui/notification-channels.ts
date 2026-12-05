import { ChangeDetectionStrategy, Component, OnInit, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { Confirm } from '../core/confirm';
import { DbTextPipe } from '../core/content';
import { I18n, TPipe } from '../core/i18n';
import { NotificationSettings, Problem } from '../core/models';
import { Session } from '../core/session';
import { Icon } from './icon';

/**
 * Where notices go (spec §13.3): the verified SMS number, Telegram and the quiet hours. Saving sends no event
 * matrix, so the per-event rules stay as the rules screen left them.
 */
@Component({
  selector: 'tt-notification-channels',
  imports: [FormsModule, TPipe, DbTextPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="panel" aria-labelledby="ch-h">
      <div class="panel-h"><h2 id="ch-h"><tt-icon name="phone" [size]="17" />{{ 'st.ch.title' | dt }}</h2></div>
      @if (prefs(); as p) {
        <div class="panel-b">
          <p class="sec-label">{{ 'settings.phone' | t }}</p>
          @if (p.phone) {
            <p class="mb-2 flex items-center gap-2 text-[15px] font-semibold">{{ p.phone }} @if (p.phone_verified) { <span class="badge" data-tone="ok">{{ 'settings.verified' | t }}</span> }</p>
          }
          <div class="flex gap-2">
            <input class="input min-w-0 flex-1" inputmode="tel" placeholder="+9955XXXXXXXX" [attr.aria-label]="'settings.phone' | t" [ngModel]="phone()" (ngModelChange)="phone.set($event)" />
            <button type="button" class="btn-ghost shrink-0" [disabled]="busy() || !phone()" (click)="sendCode()">{{ 'settings.sendCode' | t }}</button>
          </div>
          @if (codeSent()) {
            <div class="mt-2 flex gap-2">
              <input class="input min-w-0 flex-1" inputmode="numeric" maxlength="4" [attr.aria-label]="'settings.code' | t" [placeholder]="'settings.code' | t" [ngModel]="code()" (ngModelChange)="code.set($event)" />
              <button type="button" class="btn-dark shrink-0" [disabled]="busy() || code().length !== 4" (click)="verify()">{{ 'settings.verify' | t }}</button>
            </div>
          }
          @if (!p.sms_enabled) { <p class="mt-2 text-[12.5px] text-muted">{{ 'settings.smsOff' | t }}</p> }

          <p class="sec-label mt-4">Telegram</p>
          <p class="flex items-center gap-2 text-[13.5px]">
            <span class="size-2 shrink-0 rounded-full" [class.bg-ok]="p.telegram.configured" [class.bg-line]="!p.telegram.configured" aria-hidden="true"></span>
            {{ (p.telegram.configured ? 'settings.telegramOn' : 'settings.telegramOff') | t }}
          </p>

          <p class="sec-label mt-4">{{ 'settings.quiet' | t }}</p>
          <div class="flex items-center gap-2">
            <input type="time" class="input min-w-0 flex-1" [attr.aria-label]="'settings.quietFrom' | t" [ngModel]="quietFrom()" (ngModelChange)="quietFrom.set($event)" />
            <span class="text-muted">—</span>
            <input type="time" class="input min-w-0 flex-1" [attr.aria-label]="'settings.quietTo' | t" [ngModel]="quietTo()" (ngModelChange)="quietTo.set($event)" />
            <button type="button" class="btn-dark shrink-0" [disabled]="busy()" (click)="saveQuiet()">{{ 'common.save' | t }}</button>
          </div>
          <p class="mt-1.5 text-[12.5px] text-muted">{{ 'settings.quietHint' | t }}</p>
          @if (error()) { <p class="mt-2 text-[12.5px] text-danger" role="alert">{{ 'st.err.save' | dt }}</p> }
          @if (saved()) { <p class="mt-2 text-[12.5px] text-ok" role="status">{{ 'st.saved' | dt }}</p> }
        </div>
        @if (session.demo()) {
          <div class="panel-f">
            <button type="button" class="font-semibold text-danger underline-offset-4 hover:underline" [disabled]="busy()" (click)="reset()">{{ 'demo.reset' | t }}</button>
          </div>
        }
      } @else if (error()) {
        <p class="panel-b text-[13px] text-danger" role="alert">{{ 'st.err.load' | dt }}</p>
      }
    </section>
  `,
})
export class NotificationChannels implements OnInit {
  private readonly api = inject(Api);
  private readonly i18n = inject(I18n);
  private readonly confirm = inject(Confirm);
  protected readonly session = inject(Session);
  protected readonly prefs = signal<NotificationSettings | null>(null);
  protected readonly phone = signal('');
  protected readonly code = signal('');
  protected readonly codeSent = signal(false);
  protected readonly quietFrom = signal('22:00');
  protected readonly quietTo = signal('08:00');
  protected readonly busy = signal(false);
  protected readonly error = signal<Problem | null>(null);
  protected readonly saved = signal(false);

  async ngOnInit(): Promise<void> {
    await this.act(async () => this.apply(await firstValueFrom(this.api.notifications())));
  }

  async saveQuiet(): Promise<void> {
    const tz = this.prefs()?.quiet_hours.tz ?? 'Asia/Tbilisi';
    await this.act(async () => {
      this.apply(await firstValueFrom(this.api.saveNotifications({}, { from: this.quietFrom(), to: this.quietTo(), tz })));
      this.saved.set(true);
    });
  }

  async sendCode(): Promise<void> {
    await this.act(async () => {
      await firstValueFrom(this.api.sendPhoneCode(this.phone().replace(/\s/g, '')));
      this.codeSent.set(true);
    });
  }

  async verify(): Promise<void> {
    await this.act(async () => {
      await firstValueFrom(this.api.verifyPhone(this.code()));
      this.codeSent.set(false);
      this.apply(await firstValueFrom(this.api.notifications()));
    });
  }

  async reset(): Promise<void> {
    const ok = await this.confirm.ask({
      title: this.i18n.t('demo.resetTitle'),
      body: this.i18n.t('demo.resetConfirm'),
      confirm: this.i18n.t('demo.reset'),
      tone: 'danger',
      icon: 'refresh',
    });
    if (!ok) return;
    await this.act(async () => {
      await firstValueFrom(this.api.resetDemo());
      await this.session.refresh();
    });
  }

  private apply(p: NotificationSettings): void {
    this.prefs.set(p);
    this.quietFrom.set(p.quiet_hours.from ?? '22:00');
    this.quietTo.set(p.quiet_hours.to ?? '08:00');
  }

  private async act(fn: () => Promise<void>): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    this.saved.set(false);
    try {
      await fn();
    } catch (e) {
      this.error.set(e as Problem);
    } finally {
      this.busy.set(false);
    }
  }
}
