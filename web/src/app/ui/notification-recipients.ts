import { HttpClient } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, OnInit, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { firstValueFrom } from 'rxjs';

import { I18n, TPipe } from '../core/i18n';
import { Icon } from './icon';
import { Sheet } from './sheet';

interface EventRow {
  code: string;
  label: Record<string, string>;
}
interface Recipient {
  id: number;
  event: string;
  channel: 'sms' | 'email';
  address: string;
  label: string | null;
}

/**
 * Who is told about what (ADR-0023 item 7): for every event, the phone numbers that get an SMS and the
 * addresses that get an e-mail — purchases, payments, approvals. Events come from the database.
 */
@Component({
  selector: 'tt-notification-recipients',
  imports: [FormsModule, TPipe, Icon, Sheet],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <p class="text-[13.5px] text-muted">{{ 'nr.lead' | t }}</p>
    <div class="jr-table-wrap mt-3">
      <table class="jr-table jr-table-compact">
        <colgroup><col class="w-72" /><col /><col class="w-32" /></colgroup>
        <thead><tr><th>{{ 'nr.col.event' | t }}</th><th>{{ 'nr.col.who' | t }}</th><th></th></tr></thead>
        <tbody>
          @for (e of events(); track e.code) {
            <tr>
              <td class="font-semibold">{{ e.label[i18n.lang()] }}</td>
              <td>
                <div class="flex flex-wrap gap-1.5">
                  @for (r of of(e.code); track r.id) {
                    <span class="rc-chip">
                      <tt-icon [name]="r.channel === 'sms' ? 'phone' : 'send'" [size]="13" />
                      <span class="min-w-0 truncate" [attr.title]="r.channel === 'sms' ? mask(r.address) : r.address">{{ r.label ? r.label + ' · ' : '' }}{{ r.channel === 'sms' ? mask(r.address) : r.address }}</span>
                      <button type="button" class="rc-x shrink-0" [attr.aria-label]="'nr.remove' | t" (click)="remove(r)"><tt-icon name="x" [size]="12" /></button>
                    </span>
                  } @empty {
                    <span class="text-[13px] text-muted">{{ 'nr.nobody' | t }}</span>
                  }
                </div>
              </td>
              <td class="text-right"><button type="button" class="ind-edit !mr-0" (click)="openAdd(e)">{{ 'nr.add' | t }}</button></td>
            </tr>
          }
        </tbody>
      </table>
    </div>
    @if (error(); as e) { <p class="login-alert mt-3" role="alert"><tt-icon name="alert" [size]="16" />{{ e | t }}</p> }

    <tt-sheet [heading]="'nr.addFor' | t: { event: adding()?.label?.[i18n.lang()] ?? '' }" icon="bell" [open]="!!adding()" (openChange)="$event || adding.set(null)">
      <div class="grid gap-4">
        <div class="jr-field">
          <span class="jr-label">{{ 'nr.channel' | t }}</span>
          <div class="jr-chips" role="radiogroup">
            @for (c of ['sms', 'email']; track c) {
              <button type="button" role="radio" class="jr-chip" [attr.data-mode]="channel === c ? 'must' : null" [attr.aria-checked]="channel === c" (click)="channel = $any(c)">{{ ('nr.ch.' + c) | t }}</button>
            }
          </div>
        </div>
        <div class="jr-field">
          <label class="jr-label" for="nr-address">{{ (channel === 'sms' ? 'nr.phone' : 'nr.email') | t }}</label>
          <input id="nr-address" class="input" [attr.inputmode]="channel === 'sms' ? 'tel' : 'email'" [placeholder]="(channel === 'sms' ? 'nr.phoneExample' : 'nr.emailExample') | t" [(ngModel)]="address" />
        </div>
        <div class="jr-field">
          <label class="jr-label" for="nr-label">{{ 'nr.label' | t }}</label>
          <input id="nr-label" class="input" maxlength="60" [placeholder]="'nr.labelExample' | t" [(ngModel)]="label" />
        </div>
        @if (formError(); as e) { <p class="field-error" role="alert">{{ e | t }}</p> }
      </div>
      <div sheet-actions class="flex justify-end gap-2 border-t border-line px-5 py-3 sm:px-6">
        <button type="button" class="btn-dark" [disabled]="busy()" (click)="add()">{{ 'nr.add' | t }}</button>
      </div>
    </tt-sheet>
  `,
})
export class NotificationRecipients implements OnInit {
  private readonly http = inject(HttpClient);
  protected readonly i18n = inject(I18n);
  protected readonly events = signal<EventRow[]>([]);
  protected readonly recipients = signal<Recipient[]>([]);
  protected readonly adding = signal<EventRow | null>(null);
  protected readonly busy = signal(false);
  protected readonly error = signal<string | null>(null);
  protected readonly formError = signal<string | null>(null);
  protected channel: 'sms' | 'email' = 'sms';
  protected address = '';
  protected label = '';

  async ngOnInit(): Promise<void> {
    await this.load();
  }

  private async load(): Promise<void> {
    try {
      const r = await firstValueFrom(this.http.get<{ events: EventRow[]; recipients: Recipient[] }>('/api/notifications/recipients'));
      this.events.set(r.events);
      this.recipients.set(r.recipients);
    } catch {
      this.error.set('common.error');
    }
  }

  protected of(event: string): Recipient[] {
    return this.recipients().filter((r) => r.event === event);
  }

  protected mask(phone: string): string {
    return phone.length > 6 ? `${phone.slice(0, 7)} ••• ${phone.slice(-2)}` : phone;
  }

  protected openAdd(e: EventRow): void {
    this.channel = 'sms';
    this.address = '';
    this.label = '';
    this.formError.set(null);
    this.adding.set(e);
  }

  protected async add(): Promise<void> {
    this.busy.set(true);
    this.formError.set(null);
    try {
      await firstValueFrom(this.http.post('/api/notifications/recipients', { event: this.adding()!.code, channel: this.channel, address: this.address, label: this.label || null }));
      this.adding.set(null);
      await this.load();
    } catch (e) {
      const code = (e as { error?: { code?: string } }).error?.code ?? '';
      this.formError.set(this.i18n.has('nr.err.' + code) ? 'nr.err.' + code : 'nr.err.bad_address');
    } finally {
      this.busy.set(false);
    }
  }

  protected async remove(r: Recipient): Promise<void> {
    await firstValueFrom(this.http.delete(`/api/notifications/recipients/${r.id}`));
    await this.load();
  }
}
