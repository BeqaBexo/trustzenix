import { ChangeDetectionStrategy, Component, input } from '@angular/core';

import { TPipe } from '../core/i18n';

/** The message under a field, read out by screen readers (link it with aria-describedby="{id}"). */
@Component({
  selector: 'tt-field-error',
  imports: [TPipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (error(); as e) {
      <p class="field-error" [id]="for()" role="alert">{{ e | t }}</p>
    }
  `,
})
export class FieldError {
  readonly error = input<string | null>(null);
  readonly for = input.required<string>();
}
