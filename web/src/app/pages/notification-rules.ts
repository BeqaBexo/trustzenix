import { ChangeDetectionStrategy, Component, OnInit, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { CompanyPath } from '../core/company';
import { ContentTexts, DbTextPipe } from '../core/content';
import { Problem } from '../core/models';
import { NotifyEvent, NotifyRules, RuleChannel, SettingsApi } from '../core/settings';
import { Icon } from '../ui/icon';

/**
 * Notification rules (ADR-0027): per event — on or off, which channels besides the app, and for money events
 * the smallest amount worth a message. Each change is saved at once; a weaker rule asks for the second factor
 * (the auth interceptor shows the dialog) and the server writes it to the audit log.
 */
@Component({
  selector: 'tt-notification-rules',
  imports: [RouterLink, CompanyPath, DbTextPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="panel" aria-labelledby="nr-h">
      <h2 id="nr-h" class="sr-only">{{ 'st.nr.title' | dt }}</h2>
      <p class="nr-note"><tt-icon name="bell" [size]="14" />{{ 'st.nr.webAlways' | dt }}</p>
      @if (failed()) {
        <p class="panel-b text-[13px] text-danger" role="alert">{{ 'st.err.load' | dt }}</p>
      }
      @if (rules()) {
        <div class="nr-row nr-head" [style.--nr-cols]="cols()" aria-hidden="true">
          <span>{{ 'st.nr.title' | dt }}</span>
          <span></span>
          @for (c of channels(); track c) { <span class="text-center">{{ ('st.ch.' + c) | dt }}</span> }
          <span>{{ 'st.nr.min' | dt }}</span>
        </div>
      }
      @for (g of grouped(); track g.code) {
        <p class="nr-group">{{ text.pick(g.name) }}</p>
        <ul>
          @for (e of g.events; track e.code) {
            <li class="nr-row" [class.nr-off]="!e.rule.enabled" [style.--nr-cols]="cols()">
              <span class="min-w-0">
                <span class="flex min-w-0 items-center gap-2">
                  <span class="truncate font-semibold text-ink" [attr.title]="text.pick(e.desc)">{{ text.pick(e.label) }}</span>
                  @if (e.urgent) {
                    <span class="nr-urgent" [attr.title]="'st.nr.urgentHint' | dt"><tt-icon name="alert" [size]="13" /><span class="max-xl:sr-only">{{ 'st.nr.urgent' | dt }}</span></span>
                  }
                  @if (recipientCount(e); as n) {
                    <a class="nr-link shrink-0" [routerLink]="'/settings/recipients' | cpath">{{ 'st.nr.recipients' | dt: { n } }}</a>
                  }
                </span>
                <span class="block truncate text-[12px] text-muted" [attr.title]="text.pick(e.desc)">{{ text.pick(e.desc) }}</span>
                @if (errors()[e.code]; as err) { <span class="block text-[12px] text-danger" role="alert">{{ err | dt }}</span> }
              </span>
              <label class="switch">
                <input type="checkbox" [checked]="e.rule.enabled" [disabled]="busy() === e.code" (change)="setEnabled(e, !e.rule.enabled)" [attr.aria-label]="text.pick(e.label) + ' · ' + ('st.nr.toggle' | dt)" /><i></i>
              </label>
              @for (c of channels(); track c) {
                <span class="nr-cell">
                  @if (e.channels.includes(c)) {
                    <button type="button" class="nr-chip" [class.nr-chip-on]="e.rule.enabled && e.rule.channels.includes(c)" [attr.aria-pressed]="e.rule.channels.includes(c)" [disabled]="!e.rule.enabled || busy() === e.code" (click)="toggleChannel(e, c)" [attr.aria-label]="text.pick(e.label) + ' · ' + (('st.ch.' + c) | dt)">
                      <span class="md:hidden">{{ ('st.ch.' + c) | dt }}</span><tt-icon name="check" [size]="13" class="max-md:hidden" />
                    </button>
                  } @else {
                    <span class="text-muted max-md:hidden" aria-hidden="true">—</span>
                  }
                </span>
              }
              <span class="nr-cell">
                @if (e.amount_based) {
                  <input class="input nr-min" inputmode="decimal" [value]="e.rule.min_amount ?? ''" [placeholder]="'st.nr.minNone' | dt" [attr.aria-label]="'st.nr.min' | dt" [attr.title]="'st.nr.minHint' | dt" [disabled]="!e.rule.enabled || busy() === e.code" (change)="setMin(e, $any($event.target).value)" />
                }
              </span>
            </li>
          }
        </ul>
      }
      <p class="panel-f text-[12.5px]">{{ 'st.nr.stepUp' | dt }}</p>
    </section>
  `,
})
export class NotificationRulesPage implements OnInit {
  private readonly api = inject(SettingsApi);
  protected readonly text = inject(ContentTexts);
  protected readonly rules = signal<NotifyRules | null>(null);
  protected readonly busy = signal<string | null>(null);
  protected readonly failed = signal(false);
  protected readonly errors = signal<Record<string, string>>({});

  protected readonly grouped = computed(() => {
    const r = this.rules();
    if (!r) return [];
    return r.groups
      .map((g) => ({ ...g, events: r.events.filter((e) => e.group === g.code) }))
      .filter((g) => g.events.length);
  });

  /** The channel columns: every channel some event may use, in the order the events list them. */
  protected readonly channels = computed<RuleChannel[]>(() => [
    ...new Set((this.rules()?.events ?? []).flatMap((e) => e.channels)),
  ]);
  protected readonly cols = computed(() => this.channels().length);

  async ngOnInit(): Promise<void> {
    await this.reload();
  }

  protected recipientCount(e: NotifyEvent): number {
    return e.channels.reduce((n, c) => n + (e.rule.channels.includes(c) ? (e.recipients[c] ?? 0) : 0), 0);
  }

  protected setEnabled(e: NotifyEvent, enabled: boolean): Promise<void> {
    return this.save(e, { enabled });
  }

  protected toggleChannel(e: NotifyEvent, c: RuleChannel): Promise<void> {
    const on = e.rule.channels.includes(c);
    return this.save(e, { channels: on ? e.rule.channels.filter((x) => x !== c) : [...e.rule.channels, c] });
  }

  protected setMin(e: NotifyEvent, raw: string): Promise<void> {
    const value = raw.trim().replace(',', '.');
    if (value && !/^\d{1,9}(\.\d{1,2})?$/.test(value)) {
      this.errors.update((m) => ({ ...m, [e.code]: 'st.err.bad_amount' }));
      return Promise.resolve();
    }
    return this.save(e, { min_amount: value || null });
  }

  private async save(
    e: NotifyEvent,
    change: Partial<{ enabled: boolean; channels: RuleChannel[]; min_amount: string | null }>,
  ): Promise<void> {
    const body = { enabled: e.rule.enabled, channels: e.rule.channels, min_amount: e.rule.min_amount, ...change };
    this.busy.set(e.code);
    this.errors.update(({ [e.code]: _, ...rest }) => rest);
    try {
      this.rules.set(await firstValueFrom(this.api.saveRule(e.code, body)));
    } catch (err) {
      const key = `st.err.${(err as Problem).code}`; // a code with its own text in the database, else the general one
      this.errors.update((m) => ({ ...m, [e.code]: this.text.t(key) ? key : 'st.err.save' }));
      await this.reload(); // show what is really saved, e.g. after a cancelled second factor
    } finally {
      this.busy.set(null);
    }
  }

  private async reload(): Promise<void> {
    try {
      this.rules.set(await firstValueFrom(this.api.rules()));
      this.failed.set(false);
    } catch {
      this.failed.set(true);
    }
  }
}
