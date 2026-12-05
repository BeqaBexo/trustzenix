import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, OnInit, computed, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { I18n, TPipe } from '../core/i18n';
import { Problem, RepeatOrder } from '../core/models';
import { Icon } from './icon';
import { Pager, slicePage } from './pager';
import { Sheet } from './sheet';

const DAYS = [0, 1, 2, 3, 4, 5, 6];

/**
 * US-16 · Human-Not-Present repeat orders (AP2 v0.2). The agent repeats a task on a schedule with the bound card;
 * it pays alone only up to the order's cap (≤ the approval threshold) — above it, the owner is asked as usual.
 * The list shows five at a time; a new order is composed in a sheet, not on the page.
 */
@Component({
  selector: 'tt-repeat-orders',
  imports: [DatePipe, FormsModule, TPipe, Icon, Pager, Sheet],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="panel" aria-labelledby="rep-h">
      <div class="panel-h">
        <h2 id="rep-h"><tt-icon name="refresh" [size]="17" />{{ 'rep.title' | t }}</h2>
        <button type="button" class="btn-gold !min-h-9 !px-3.5 !text-[13px]" (click)="composing.set(true)"><span aria-hidden="true">+</span>{{ 'rep.add' | t }}</button>
      </div>
      @if (error(); as e) {
        <div class="callout mx-4 mt-3" data-tone="danger" role="alert"><tt-icon name="alert" [size]="16" />{{ problemText(e) }}</div>
      }
      <ul>
        @for (o of pageRows(); track o.id) {
          <li class="lrow !items-start max-sm:flex-wrap">
            <span class="lrow-ico" [class.!bg-paper]="!o.active"><tt-icon name="clock" [size]="17" /></span>
            <div class="min-w-0 flex-1">
              <p class="lrow-title">{{ o.request }}</p>
              <p class="lrow-sub">{{ daysText(o.weekdays) }} · {{ o.at_time }} · {{ 'rep.upTo' | t: { v: o.max_total } }}</p>
              <p class="lrow-sub">
                @if (o.active && o.next_run_at) { {{ 'rep.next' | t }} {{ o.next_run_at | date: 'dd.MM HH:mm' }} } @else { {{ 'rep.paused' | t }} }
                @if (o.last_run_id) { · <a class="underline underline-offset-4" (click)="open(o.last_run_id)" href="javascript:void(0)">{{ 'rep.last' | t }}: {{ statusText(o.last_status) }}</a> }
              </p>
            </div>
            <div class="flex shrink-0 gap-1.5 max-sm:w-full max-sm:justify-end">
              <button type="button" class="seg-btn" [disabled]="busy() || !o.active" (click)="runNow(o)" [attr.aria-label]="'rep.runNow' | t" [title]="'rep.runNow' | t"><tt-icon name="play" [size]="13" /></button>
              <button type="button" class="seg-btn" [disabled]="busy()" (click)="toggle(o)">{{ (o.active ? 'rep.pause' : 'rep.resume') | t }}</button>
              <button type="button" class="seg-btn !text-danger" [disabled]="busy()" (click)="remove(o)" [attr.aria-label]="'rep.delete' | t" [title]="'rep.delete' | t"><tt-icon name="x" [size]="13" /></button>
            </div>
          </li>
        } @empty {
          <li class="empty">
            <span class="empty-ico"><tt-icon name="refresh" [size]="24" /></span>
            <h3>{{ 'rep.emptyTitle' | t }}</h3>
            <p>{{ 'rep.empty' | t }}</p>
          </li>
        }
      </ul>
      <tt-pager [total]="orders().length" [size]="pageSize" [(page)]="page" />
    </section>

    <tt-sheet [heading]="'rep.new' | t" icon="refresh" [(open)]="composing">
      <label class="sec-label block" for="rep-task">{{ 'rep.task' | t }}</label>
      <input id="rep-task" class="input w-full" maxlength="300" [placeholder]="'rep.placeholder' | t" [ngModel]="text()" (ngModelChange)="text.set($event)" />
      <p class="sec-label mt-4">{{ 'rep.days' | t }}</p>
      <div class="flex flex-wrap gap-1.5" role="group" [attr.aria-label]="'rep.days' | t">
        @for (d of days; track d) {
          <button type="button" class="seg-btn !min-h-9 !px-3.5 !text-[13px]" [class.seg-on]="picked().includes(d)" [attr.aria-pressed]="picked().includes(d)" (click)="toggleDay(d)">{{ 'rep.day.' + d | t }}</button>
        }
      </div>
      <div class="mt-4 grid grid-cols-2 gap-3">
        <label class="block">
          <span class="sec-label block">{{ 'rep.time' | t }}</span>
          <input type="time" class="input" [ngModel]="time()" (ngModelChange)="time.set($event)" />
        </label>
        <label class="block">
          <span class="sec-label block">{{ 'rep.cap' | t }}</span>
          <span class="relative block">
            <input class="input pr-9" inputmode="decimal" [ngModel]="cap()" (ngModelChange)="cap.set($event)" />
            <span class="absolute top-1/2 right-4 -translate-y-1/2 text-muted">₾</span>
          </span>
        </label>
      </div>
      <p class="mt-2 text-[12.5px] leading-relaxed text-muted">{{ 'rep.capHint' | t: { v: threshold() } }}</p>
      <button type="button" class="btn-gold mt-5 w-full" [disabled]="busy() || !valid()" (click)="create()">
        <tt-icon name="check" [size]="16" />{{ 'rep.create' | t }}
      </button>
    </tt-sheet>
  `,
})
export class RepeatOrders implements OnInit {
  private readonly api = inject(Api);
  private readonly i18n = inject(I18n);
  private readonly router = inject(Router);
  readonly threshold = input.required<string>();

  protected readonly days = DAYS;
  protected readonly orders = signal<RepeatOrder[]>([]);
  protected readonly pageSize = 5;
  protected readonly page = signal(1);
  protected readonly pageRows = computed(() => slicePage(this.orders(), this.page(), this.pageSize));
  protected readonly composing = signal(false);
  protected readonly text = signal('');
  protected readonly picked = signal<number[]>([0]);
  protected readonly time = signal('09:00');
  protected readonly cap = signal('');
  protected readonly busy = signal(false);
  protected readonly error = signal<Problem | null>(null);
  protected readonly valid = computed(() => {
    const cap = Number(this.cap().replace(',', '.'));
    return this.text().trim().length >= 2 && this.picked().length > 0 && /^\d{2}:\d{2}$/.test(this.time()) && cap > 0 && cap <= Number(this.threshold());
  });

  async ngOnInit(): Promise<void> {
    await this.act(async () => this.reload());
  }

  private async reload(): Promise<void> {
    this.orders.set((await firstValueFrom(this.api.repeatOrders())).orders);
  }

  private async act(fn: () => Promise<void>): Promise<void> {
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

  protected daysText(days: number[]): string {
    return days.length === 7 ? this.i18n.t('rep.everyDay') : days.map((d) => this.i18n.t('rep.day.' + d)).join(', ');
  }

  protected statusText(status: string | null): string {
    const key = 'status.' + status;
    return status && this.i18n.has(key) ? this.i18n.t(key) : (status ?? '—');
  }

  protected problemText(e: Problem): string {
    const key = 'rep.err.' + e.code;
    return this.i18n.has(key) ? this.i18n.t(key) : `${this.i18n.t('common.error')} ${e.code}`;
  }

  protected toggleDay(d: number): void {
    this.picked.update((list) => (list.includes(d) ? list.filter((x) => x !== d) : [...list, d].sort()));
  }

  protected create(): Promise<void> {
    return this.act(async () => {
      await firstValueFrom(
        this.api.createRepeatOrder({
          request: this.text().trim(),
          lang: this.i18n.lang(),
          weekdays: this.picked(),
          at_time: this.time(),
          max_total: Number(this.cap().replace(',', '.')).toFixed(2),
        }),
      );
      this.text.set('');
      this.cap.set('');
      this.composing.set(false);
      await this.reload();
    });
  }

  protected toggle(o: RepeatOrder): Promise<void> {
    return this.act(async () => {
      await firstValueFrom(this.api.setRepeatActive(o.id, !o.active));
      await this.reload();
    });
  }

  protected remove(o: RepeatOrder): Promise<void> {
    return this.act(async () => {
      await firstValueFrom(this.api.deleteRepeatOrder(o.id));
      await this.reload();
    });
  }

  protected runNow(o: RepeatOrder): Promise<void> {
    return this.act(async () => {
      const { run_id } = await firstValueFrom(this.api.runRepeatNow(o.id));
      await this.router.navigate(['/purchase', run_id]);
    });
  }

  protected open(runId: string): void {
    void this.router.navigate(['/purchase', runId]);
  }
}
