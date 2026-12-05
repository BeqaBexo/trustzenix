import { ChangeDetectionStrategy, Component, ElementRef, effect, inject, viewChild } from '@angular/core';

import { Confirm } from '../core/confirm';
import { TPipe } from '../core/i18n';
import { Icon } from './icon';

/** Renders Confirm requests in a native <dialog> (focus trap, Esc, backdrop click = cancel). */
@Component({
  selector: 'tt-confirm-dialog',
  imports: [TPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <dialog #dlg class="cdlg" aria-labelledby="cdlg-title" aria-describedby="cdlg-body" (cancel)="$event.preventDefault(); confirm.close(false)" (click)="onBackdrop($event)">
      @if (confirm.current(); as c) {
        <div class="cdlg-card" [attr.data-tone]="c.tone ?? 'gold'">
          <span class="cdlg-icon"><tt-icon [name]="c.icon ?? 'alert'" [size]="24" /></span>
          <h2 id="cdlg-title" class="mt-4 font-display text-[19px] font-bold">{{ c.title }}</h2>
          <p id="cdlg-body" class="mt-2 text-[14.5px] leading-relaxed text-muted">{{ c.body }}</p>
          <div class="mt-6 flex flex-col-reverse gap-2.5 sm:flex-row sm:justify-end">
            <button type="button" class="cdlg-cancel" (click)="confirm.close(false)">{{ c.cancel ?? ('common.cancel' | t) }}</button>
            <button type="button" class="cdlg-ok" (click)="confirm.close(true)">{{ c.confirm }}</button>
          </div>
        </div>
      }
    </dialog>
  `,
})
export class ConfirmDialog {
  protected readonly confirm = inject(Confirm);
  private readonly dlg = viewChild.required<ElementRef<HTMLDialogElement>>('dlg');

  constructor() {
    effect(() => {
      const el = this.dlg().nativeElement;
      if (this.confirm.current() && !el.open) el.showModal();
      else if (!this.confirm.current() && el.open) el.close();
    });
  }

  protected onBackdrop(e: MouseEvent): void {
    if (e.target === this.dlg().nativeElement) this.confirm.close(false);
  }
}
