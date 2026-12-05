import { ChangeDetectionStrategy, Component, effect, inject, signal, untracked } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { firstValueFrom } from 'rxjs';

import { ContentTexts, DbTextPipe } from '../core/content';
import { I18n } from '../core/i18n';
import { NotifyLog, NotifyLogItem, SettingsApi } from '../core/settings';
import { Icon } from '../ui/icon';
import { Pager } from '../ui/pager';

/**
 * The delivery log (ADR-0027): what was sent, about which event, by which channel, to whom (partly hidden), when
 * and with which result. The server pages it and keeps only the days the database allows; links never show.
 */
@Component({
  selector: 'tt-notification-log',
  imports: [FormsModule, DbTextPipe, Icon, Pager],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="panel">
      <div class="panel-h">
        <h2><tt-icon name="clock" [size]="17" />{{ 'st.log.title' | dt }}</h2>
        <select class="input nl-filter" [attr.aria-label]="'st.log.channel' | dt" [ngModel]="channel()" (ngModelChange)="filter(channel, $event)">
          <option value="">{{ 'st.log.allChannels' | dt }}</option>
          @for (c of log()?.filters?.channels ?? []; track c) { <option [value]="c">{{ ('st.ch.' + c) | dt }}</option> }
        </select>
        <select class="input nl-filter" [attr.aria-label]="'st.log.status' | dt" [ngModel]="status()" (ngModelChange)="filter(status, $event)">
          <option value="">{{ 'st.log.allStatuses' | dt }}</option>
          @for (s of log()?.filters?.statuses ?? []; track s) { <option [value]="s">{{ ('st.log.st.' + s) | dt }}</option> }
        </select>
      </div>
      @if (log(); as l) {
        <p class="px-5 pt-3 text-[12.5px] text-muted">{{ 'st.log.lead' | dt: { days: l.days } }}</p>
        @if (l.items.length) {
          <table class="nl-table">
            <thead>
              <tr>
                <th scope="col">{{ 'st.log.at' | dt }}</th>
                <th scope="col">{{ 'st.log.event' | dt }}</th>
                <th scope="col">{{ 'st.log.channel' | dt }}</th>
                <th scope="col">{{ 'st.log.to' | dt }}</th>
                <th scope="col">{{ 'st.log.text' | dt }}</th>
                <th scope="col">{{ 'st.log.status' | dt }}</th>
              </tr>
            </thead>
            <tbody>
              @for (n of l.items; track n.id) {
                <tr>
                  <td class="whitespace-nowrap tabular-nums" [attr.data-label]="'st.log.at' | dt">{{ when(n.at) }}</td>
                  <td [attr.data-label]="'st.log.event' | dt">{{ n.event_label ? text.pick(n.event_label) : n.event }}</td>
                  <td [attr.data-label]="'st.log.channel' | dt">{{ ('st.ch.' + n.channel) | dt }}</td>
                  <td class="tabular-nums" [attr.data-label]="'st.log.to' | dt">{{ n.to ?? ('st.log.self' | dt) }}</td>
                  <td class="nl-text" [attr.data-label]="'st.log.text' | dt" [attr.title]="n.preview">{{ n.preview }}</td>
                  <td [attr.data-label]="'st.log.status' | dt">
                    <span class="badge" [attr.data-tone]="tone(n)" [attr.title]="n.error">{{ ('st.log.st.' + n.status) | dt }}</span>
                    @if (n.attempts > 1) { <span class="block text-[11.5px] text-muted">{{ 'st.log.attempts' | dt: { n: n.attempts } }}</span> }
                  </td>
                </tr>
              }
            </tbody>
          </table>
          <div class="px-5 pb-3"><tt-pager [total]="l.total" [size]="l.size" [(page)]="page" /></div>
        } @else {
          <p class="panel-b text-[13.5px] text-muted">{{ 'st.log.empty' | dt }}</p>
        }
      } @else if (failed()) {
        <p class="panel-b text-[13px] text-danger" role="alert">{{ 'st.err.load' | dt }}</p>
      }
    </section>
  `,
})
export class NotificationLogPage {
  protected readonly api = inject(SettingsApi);
  private readonly i18n = inject(I18n);
  protected readonly text = inject(ContentTexts);
  protected readonly channel = signal('');
  protected readonly status = signal('');
  protected readonly page = signal(1);
  protected readonly log = signal<NotifyLog | null>(null);
  protected readonly failed = signal(false);

  constructor() {
    effect(() => {
      const f = { channel: this.channel(), status: this.status(), page: this.page() };
      untracked(() => void this.load(f));
    });
  }

  protected filter(which: typeof this.channel, value: string): void {
    which.set(value);
    this.page.set(1);
  }

  /** Green, red or pending: which statuses are which is a database list (settings.log_ok/bad_statuses). */
  protected tone(n: NotifyLogItem): string {
    const lists = this.api.content()?.lists ?? {};
    if (lists['log_ok_statuses']?.includes(n.status)) return 'ok';
    if (lists['log_bad_statuses']?.includes(n.status)) return 'danger';
    return 'gold';
  }

  protected when(iso: string): string {
    return new Date(iso).toLocaleString(this.i18n.lang() === 'ka' ? 'ka-GE' : 'en-GB', {
      day: '2-digit',
      month: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
  }

  private async load(f: { channel: string; status: string; page: number }): Promise<void> {
    try {
      this.log.set(await firstValueFrom(this.api.log(f)));
      this.failed.set(false);
    } catch {
      this.log.set(null);
      this.failed.set(true);
    }
  }
}
