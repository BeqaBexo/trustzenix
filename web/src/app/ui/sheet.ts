import { ChangeDetectionStrategy, Component, ElementRef, effect, input, model, viewChild } from '@angular/core';

import { TPipe } from '../core/i18n';
import { Icon } from './icon';

/**
 * A focused task or the details of something, on top of the page instead of on it: a centred card on
 * laptops, a bottom sheet on phones. Native <dialog> (focus trap, Esc, backdrop click closes).
 */
@Component({
  selector: 'tt-sheet',
  imports: [TPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <dialog #dlg class="sheet" [class.sheet-wide]="wide()" [class.sheet-xl]="xl()" [attr.aria-label]="heading()" (cancel)="$event.preventDefault(); open.set(false)" (click)="onBackdrop($event)">
      <div class="sheet-card">
        <header class="sheet-h">
          @if (icon()) { <span class="sheet-ico"><tt-icon [name]="icon()!" [size]="18" /></span> }
          <h2>{{ heading() }}</h2>
          <button type="button" class="sheet-x" [attr.aria-label]="'common.close' | t" (click)="open.set(false)"><tt-icon name="x" [size]="18" /></button>
        </header>
        <div class="sheet-b">
          <ng-content />
        </div>
        <ng-content select="[sheet-actions]" />
      </div>
    </dialog>
  `,
})
export class Sheet {
  readonly open = model(false);
  readonly heading = input.required<string>();
  readonly icon = input<string | null>(null);
  readonly wide = input(false);
  readonly xl = input(false); // documents (a receipt) get the full reading width
  private readonly dlg = viewChild.required<ElementRef<HTMLDialogElement>>('dlg');

  constructor() {
    effect(() => {
      const el = this.dlg().nativeElement;
      if (this.open() && !el.open) el.showModal();
      else if (!this.open() && el.open) el.close();
    });
  }

  protected onBackdrop(e: MouseEvent): void {
    if (e.target === this.dlg().nativeElement) this.open.set(false);
  }
}
