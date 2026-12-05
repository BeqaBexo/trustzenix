import { ChangeDetectionStrategy, Component, ElementRef, effect, inject, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { AuthState } from '../core/auth';
import { TPipe } from '../core/i18n';
import { Icon } from './icon';

/** Step-up (ADR-0015 §6): a fresh TOTP code (or the password without 2FA); the caller's request is then retried. */
@Component({
  selector: 'tt-step-up-dialog',
  imports: [FormsModule, TPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <dialog #dlg class="cdlg" aria-labelledby="su-title" (cancel)="$event.preventDefault(); close(false)">
      @if (auth.stepUp(); as req) {
        <form class="cdlg-card" data-tone="gold" (ngSubmit)="submit(req.method)">
          <span class="cdlg-icon"><tt-icon name="lock" [size]="24" /></span>
          <h2 id="su-title" class="mt-4 font-display text-[19px] font-bold">{{ 'stepup.title' | t }}</h2>
          <p class="mt-2 text-[14px] leading-relaxed text-muted">{{ (req.method === 'totp' ? 'stepup.totp' : 'stepup.password') | t }}</p>
          @if (req.method === 'totp') {
            <input class="input mono mt-4 text-center text-[20px] tracking-[0.3em]" name="code" autocomplete="one-time-code" maxlength="11" [attr.aria-label]="'stepup.code' | t" [ngModel]="value()" (ngModelChange)="value.set($event)" />
          } @else {
            <input class="input mt-4" type="password" name="password" autocomplete="current-password" [attr.aria-label]="'login.password' | t" [ngModel]="value()" (ngModelChange)="value.set($event)" />
          }
          @if (failed()) { <p class="mt-2 text-[13px] text-danger" role="alert">{{ 'auth.err.bad_code' | t }}</p> }
          <div class="mt-6 flex flex-col-reverse gap-2.5 sm:flex-row sm:justify-end">
            <button type="button" class="cdlg-cancel" (click)="close(false)">{{ 'common.cancel' | t }}</button>
            <button type="submit" class="cdlg-ok" [disabled]="busy() || !value()">{{ 'stepup.confirm' | t }}</button>
          </div>
        </form>
      }
    </dialog>
  `,
})
export class StepUpDialog {
  protected readonly auth = inject(AuthState);
  private readonly api = inject(Api);
  private readonly dlg = viewChild.required<ElementRef<HTMLDialogElement>>('dlg');
  protected readonly value = signal('');
  protected readonly busy = signal(false);
  protected readonly failed = signal(false);

  constructor() {
    effect(() => {
      const el = this.dlg().nativeElement;
      if (this.auth.stepUp() && !el.open) el.showModal();
      else if (!this.auth.stepUp() && el.open) el.close();
    });
  }

  protected close(ok: boolean): void {
    this.value.set('');
    this.failed.set(false);
    this.auth.closeStepUp(ok);
  }

  async submit(method: 'totp' | 'password'): Promise<void> {
    this.busy.set(true);
    this.failed.set(false);
    try {
      const v = this.value().trim();
      await firstValueFrom(this.api.stepUp(method === 'totp' ? { code: v } : { password: this.value() }));
      this.close(true);
    } catch {
      this.failed.set(true);
    } finally {
      this.busy.set(false);
    }
  }
}
