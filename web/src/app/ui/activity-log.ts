import { DatePipe } from '@angular/common';
import { HttpClient } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, OnInit, inject, input, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { I18n, TPipe } from '../core/i18n';
import { Icon } from './icon';
import { Pager } from './pager';

interface Item {
  seq: number;
  ts: string;
  actor: string;
  event: string;
  who: string | null;
  data: Record<string, unknown>;
  changed: string[];
}

/**
 * Everything that happened in the company, in plain words (ADR-0023 item 8): who did it, when, what, and the
 * resulting state — read from the tamper-evident audit chain. Filter chips and pages instead of scrolling.
 */
@Component({
  selector: 'tt-activity-log',
  imports: [DatePipe, TPipe, Icon, Pager],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (!compact()) {
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="jr-groups w-fit max-w-full overflow-x-auto" role="tablist" [attr.aria-label]="'act.filter' | t">
          @for (g of groups(); track g) {
            <button type="button" role="tab" class="jr-group" [class.jr-group-on]="group() === g" [attr.aria-selected]="group() === g" (click)="pick(g)">{{ ('act.group.' + g) | t }}</button>
          }
        </div>
        @if (mineLabel(); as label) {
          <label class="flex items-center gap-2 text-[13px] font-semibold text-muted">
            <span class="switch"><input type="checkbox" [checked]="mine()" (change)="toggleMine()" /><i></i></span>{{ label }}
          </label>
        }
      </div>
    }
    <ol class="act-list" [class.mt-3]="!compact()">
      @for (i of items(); track i.seq) {
        <li class="act-row">
          <span class="act-ico" [attr.data-actor]="i.actor" aria-hidden="true"><tt-icon [name]="icon(i)" [size]="15" /></span>
          <div class="min-w-0 flex-1">
            <p class="truncate text-[14px] text-ink">{{ text(i) }}</p>
            <p class="text-[12.5px] text-muted">
              {{ i.who ?? (('act.actor.' + i.actor) | t) }} · {{ i.ts | date: 'dd.MM.yyyy HH:mm' }}
              @if (i.changed.length) { · {{ 'act.changed' | t: { fields: i.changed.join(', ') } }} }
            </p>
          </div>
        </li>
      } @empty {
        <li class="py-6 text-center text-[13.5px] text-muted">{{ 'act.empty' | t }}</li>
      }
    </ol>
    @if (!compact()) {
      <tt-pager [total]="total()" [size]="size()" [page]="page()" (pageChange)="go($event)" />
    }
  `,
})
export class ActivityLog implements OnInit {
  private readonly http = inject(HttpClient);
  private readonly i18n = inject(I18n);
  protected readonly items = signal<Item[]>([]);
  protected readonly total = signal(0);
  protected readonly size = signal(12);
  protected readonly page = signal(1);
  /** A short list of the person's own latest actions (the account overview): no filters, no pages. */
  readonly compact = input<number | null>(null);
  /** When set, a switch with this label narrows the list to what the signed-in person did. */
  readonly mineLabel = input<string | null>(null);
  protected readonly mine = signal(false);
  protected readonly group = signal('all');
  protected readonly groups = signal<string[]>(['all']);

  async ngOnInit(): Promise<void> {
    await this.load();
  }

  private async load(): Promise<void> {
    const params: Record<string, string> = { page: String(this.page()) };
    if (this.group() !== 'all') params['group'] = this.group();
    const compact = this.compact();
    if (compact) params['size'] = String(compact);
    if (compact || this.mine()) params['mine'] = 'true';
    const r = await firstValueFrom(this.http.get<{ items: Item[]; total: number; size: number; groups: string[] }>('/api/activity', { params }));
    this.items.set(r.items);
    this.total.set(r.total);
    this.size.set(r.size);
    this.groups.set(['all', ...r.groups]);
  }

  protected async pick(g: string): Promise<void> {
    this.group.set(g);
    this.page.set(1);
    await this.load();
  }

  protected async toggleMine(): Promise<void> {
    this.mine.update((m) => !m);
    this.page.set(1);
    await this.load();
  }

  protected async go(p: number): Promise<void> {
    this.page.set(p);
    await this.load();
  }

  protected icon(i: Item): string {
    if (i.event.startsWith('journal.')) return 'file';
    if (i.event.startsWith('agent.') || i.actor === 'agent') return 'spark';
    if (i.event.startsWith('auth.')) return 'lock';
    if (i.event.startsWith('account.')) return 'user';
    if (i.event.startsWith('notify.')) return 'bell';
    return i.actor === 'human' ? 'user' : 'server';
  }

  /** The sentence for an event: its own text from the locale files, or a neutral one with the event's name. */
  protected text(i: Item): string {
    const key = 'act.ev.' + i.event;
    const params = Object.fromEntries(Object.entries(i.data).map(([k, v]) => [k, typeof v === 'object' ? JSON.stringify(v) : String(v ?? '')]));
    return this.i18n.has(key) ? this.i18n.t(key, params) : this.i18n.t('act.ev.other', { event: i.event.replace(/[._]/g, ' ') });
  }
}
