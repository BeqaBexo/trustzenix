import { ChangeDetectionStrategy, Component, computed, input, model } from '@angular/core';

import { TPipe } from '../core/i18n';
import { Icon } from './icon';

/** The rows of one page: `slicePage(rows, page, size)`; page is 1-based and clamped. */
export function slicePage<T>(rows: readonly T[], page: number, size: number): T[] {
  const last = Math.max(1, Math.ceil(rows.length / size));
  const p = Math.min(Math.max(1, page), last);
  return rows.slice((p - 1) * size, p * size);
}

/** List pagination: "1–10 of 23" and ‹ 1 2 3 ›. Hidden when everything fits on one page. */
@Component({
  selector: 'tt-pager',
  imports: [TPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (pages() > 1) {
      <nav class="pager" [attr.aria-label]="'pager.label' | t">
        <span class="pager-info">{{ 'pager.range' | t: { from: from(), to: to(), total: total() } }}</span>
        <div class="pager-btns">
          <button type="button" class="pager-btn" [disabled]="current() === 1" [attr.aria-label]="'pager.prev' | t" (click)="go(current() - 1)">
            <tt-icon name="arrow" [size]="15" class="rotate-180" />
          </button>
          @for (p of shown(); track $index) {
            @if (p === 0) {
              <span class="pager-gap" aria-hidden="true">…</span>
            } @else {
              <button type="button" class="pager-btn" [class.pager-on]="p === current()" [attr.aria-current]="p === current() ? 'page' : null" (click)="go(p)">{{ p }}</button>
            }
          }
          <button type="button" class="pager-btn" [disabled]="current() === pages()" [attr.aria-label]="'pager.next' | t" (click)="go(current() + 1)">
            <tt-icon name="arrow" [size]="15" />
          </button>
        </div>
      </nav>
    }
  `,
})
export class Pager {
  readonly total = input.required<number>();
  readonly size = input(10);
  readonly page = model(1);

  protected readonly pages = computed(() => Math.max(1, Math.ceil(this.total() / this.size())));
  protected readonly current = computed(() => Math.min(Math.max(1, this.page()), this.pages()));
  protected readonly from = computed(() => (this.current() - 1) * this.size() + 1);
  protected readonly to = computed(() => Math.min(this.total(), this.current() * this.size()));
  /** At most seven buttons: first, last, the current one and its neighbours; 0 marks a gap. */
  protected readonly shown = computed(() => {
    const n = this.pages();
    const c = this.current();
    if (n <= 7) return Array.from({ length: n }, (_, i) => i + 1);
    const mid = [c - 1, c, c + 1].filter((p) => p > 1 && p < n);
    const out = [1, ...(mid[0] > 2 ? [0] : []), ...mid, ...(mid[mid.length - 1] < n - 1 ? [0] : []), n];
    return out;
  });

  protected go(p: number): void {
    this.page.set(Math.min(Math.max(1, p), this.pages()));
  }
}
