import { ChangeDetectionStrategy, Component, OnInit, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { firstValueFrom } from 'rxjs';

import { Confirm } from '../core/confirm';
import { Api } from '../core/api';
import { I18n, TPipe } from '../core/i18n';
import { NotificationSettings, Problem } from '../core/models';
import { Session } from '../core/session';
import { Icon } from '../ui/icon';

const EVENTS = ['approval_needed', 'payment_captured', 'payment_failed', 'attack_blocked', 'delivery_partial', 'budget_80_percent', 'kill_switch'];

/** Screen 6 · Notifications (spec §13.3): what to tell you (switch per channel), where, and quiet hours. In-app is always on. */
@Component({
  selector: 'tt-settings',
  imports: [FormsModule, TPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <header class="ph">
      <div class="ph-text">
        <h1 class="ph-title">{{ 'settings.title' | t }}</h1>
        <p class="ph-lead">{{ 'settings.lead' | t }}</p>
      </div>
    </header>
    @if (error(); as e) {
      <div class="callout mb-4" data-tone="danger" role="alert"><tt-icon name="alert" [size]="17" />{{ 'common.error' | t }}</div>
    }
    @if (saved()) {
      <div class="callout mb-4" data-tone="ok" role="status"><tt-icon name="check" [size]="17" />{{ 'settings.saved' | t }}</div>
    }
    @if (prefs(); as p) {
      <div class="grid gap-5 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        <!-- What to tell you, and where: one row per event, a switch per channel -->
        <section class="panel" aria-labelledby="ev-h">
          <div class="panel-h">
            <h2 id="ev-h"><tt-icon name="bell" [size]="17" />{{ 'settings.events' | t }}</h2>
            <span class="flex gap-4 text-[11.5px] font-bold tracking-wide text-muted uppercase">
              <span class="w-11 text-center">SMS</span>
              @if (p.telegram.configured) { <span class="w-11 text-center">TG</span> }
            </span>
          </div>
          <ul class="panel-b !py-1">
            @for (e of events; track e) {
              <li class="flex items-center gap-4 border-b border-line py-2.5 last:border-0">
                <span class="min-w-0 flex-1 text-[14px]">{{ 'event.' + e | t }}</span>
                <label class="switch w-11 justify-center"><input type="checkbox" [checked]="has(e, 'sms')" [disabled]="!p.sms_enabled" (change)="toggle(e, 'sms')" [attr.aria-label]="('event.' + e | t) + ' · SMS'" /><i></i></label>
                @if (p.telegram.configured) {
                  <label class="switch w-11 justify-center"><input type="checkbox" [checked]="has(e, 'telegram')" (change)="toggle(e, 'telegram')" [attr.aria-label]="('event.' + e | t) + ' · Telegram'" /><i></i></label>
                }
              </li>
            }
          </ul>
          <div class="panel-f flex flex-wrap items-center justify-between gap-3">
            <span>{{ 'settings.webAlways' | t }}</span>
            <button type="button" class="btn-gold !min-h-10" [disabled]="busy()" (click)="save()">{{ 'common.save' | t }}</button>
          </div>
        </section>

        <!-- Where: phone, Telegram, quiet hours -->
        <section class="panel" aria-labelledby="ch-h">
          <div class="panel-h"><h2 id="ch-h"><tt-icon name="phone" [size]="17" />{{ 'settings.channels' | t }}</h2></div>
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

            <p class="sec-label mt-5">Telegram</p>
            <p class="flex items-center gap-2 text-[13.5px]">
              <span class="size-2 shrink-0 rounded-full" [class.bg-ok]="p.telegram.configured" [class.bg-line]="!p.telegram.configured" aria-hidden="true"></span>
              {{ (p.telegram.configured ? 'settings.telegramOn' : 'settings.telegramOff') | t }}
            </p>

            <p class="sec-label mt-5">{{ 'settings.quiet' | t }}</p>
            <div class="flex items-center gap-2">
              <input type="time" class="input min-w-0 flex-1" [attr.aria-label]="'settings.quietFrom' | t" [ngModel]="quietFrom()" (ngModelChange)="quietFrom.set($event)" />
              <span class="text-muted">—</span>
              <input type="time" class="input min-w-0 flex-1" [attr.aria-label]="'settings.quietTo' | t" [ngModel]="quietTo()" (ngModelChange)="quietTo.set($event)" />
            </div>
            <p class="mt-1.5 text-[12.5px] text-muted">{{ 'settings.quietHint' | t }}</p>
          </div>
          @if (session.demo()) {
            <div class="panel-f">
              <button type="button" class="font-semibold text-danger underline-offset-4 hover:underline" [disabled]="busy()" (click)="reset()">{{ 'demo.reset' | t }}</button>
            </div>
          }
        </section>
      </div>
    }
  `,
})
export class SettingsPage implements OnInit {
  private readonly api = inject(Api);
  private readonly i18n = inject(I18n);
  private readonly confirm = inject(Confirm);
  protected readonly session = inject(Session);
  protected readonly events = EVENTS;
  protected readonly prefs = signal<NotificationSettings | null>(null);
  protected readonly matrix = signal<Record<string, string[]>>({});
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

  protected has(event: string, channel: string): boolean {
    return (this.matrix()[event] ?? []).includes(channel);
  }

  protected toggle(event: string, channel: string): void {
    this.matrix.update((m) => {
      const cur = new Set(m[event] ?? ['web']);
      if (cur.has(channel)) cur.delete(channel);
      else cur.add(channel);
      return { ...m, [event]: [...cur] };
    });
  }

  async save(): Promise<void> {
    await this.act(async () => {
      this.apply(await firstValueFrom(this.api.saveNotifications(this.matrix(), { from: this.quietFrom(), to: this.quietTo(), tz: 'Asia/Tbilisi' })));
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
    this.matrix.set(p.events);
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
