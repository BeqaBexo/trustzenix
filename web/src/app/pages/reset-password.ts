import { ChangeDetectionStrategy, Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { I18n, TPipe } from '../core/i18n';
import { Problem } from '../core/models';
import { Icon } from '../ui/icon';
import { Wordmark } from '../ui/wordmark';

/** Password reset from the emailed single-use link (ADR-0015 §8). Every session is signed out afterwards. */
@Component({
  selector: 'tt-reset-password',
  imports: [FormsModule, RouterLink, TPipe, Icon, Wordmark],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <main class="grid min-h-dvh place-items-center bg-graphite px-4 py-8">
      <div class="card w-full max-w-sm p-6">
        <span class="grid size-12 place-items-center rounded-2xl bg-gradient-to-b from-gold-light to-gold-dark text-graphite"><tt-icon name="key" [size]="22" /></span>
        <h1 class="mt-4"><tt-wordmark tone="light" class="text-[28px]" /><span class="mt-2 block font-display text-[17px] font-bold">{{ 'reset.title' | t }}</span></h1>
        @if (done()) {
          <p class="mt-5 rounded-2xl bg-ok-soft px-4 py-3 text-[13.5px] text-ok" role="status">{{ 'reset.done' | t }}</p>
          <a routerLink="/login" class="btn-gold mt-4 w-full justify-center">{{ 'login.backToSignIn' | t }}</a>
        } @else {
          <form class="mt-5" (ngSubmit)="submit()">
            <label class="block text-[13px] text-muted" for="pw">{{ 'sec.newPassword' | t }}</label>
            <input id="pw" type="password" name="pw" autocomplete="new-password" class="input mt-1" required [ngModel]="pw()" (ngModelChange)="pw.set($event)" />
            <p class="mt-1.5 text-[12px] text-muted">{{ 'sec.pwRule' | t }}</p>
            @if (error(); as e) { <p class="mt-2 text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
            <button type="submit" class="btn-gold mt-5 w-full" [disabled]="busy() || pw().length < 12 || !token">{{ 'reset.submit' | t }}</button>
          </form>
        }
      </div>
    </main>
  `,
})
export class ResetPasswordPage {
  private readonly api = inject(Api);
  private readonly i18n = inject(I18n);
  protected readonly token = inject(ActivatedRoute).snapshot.queryParamMap.get('token') ?? '';
  protected readonly pw = signal('');
  protected readonly busy = signal(false);
  protected readonly done = signal(false);
  protected readonly error = signal<Problem | null>(null);

  protected problem(e: Problem): string {
    const key = 'auth.err.' + e.code;
    return this.i18n.has(key) ? this.i18n.t(key) : this.i18n.t('auth.err.generic');
  }

  async submit(): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    try {
      await firstValueFrom(this.api.resetPassword(this.token, this.pw()));
      this.done.set(true);
      history.replaceState(null, '', '/reset-password'); // drop the used token from the address bar
    } catch (e) {
      this.error.set(e as Problem);
    } finally {
      this.busy.set(false);
    }
  }
}
