import { Injectable, computed, inject, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { Api } from './api';
import { AuthState } from './auth';
import { Account, Budget, MandateSummary } from './models';

/** App-wide state the shell shows on every screen: mandate, budget, kill switch. */
@Injectable({ providedIn: 'root' })
export class Session {
  private readonly api = inject(Api);
  private readonly auth = inject(AuthState);
  readonly authenticated = signal(false);
  readonly mandate = signal<MandateSummary | null>(null);
  readonly account = signal<Account | null>(null);
  readonly budget = signal<Budget | null>(null);
  readonly killSwitch = signal(false);
  readonly demo = signal(true);
  readonly budgetPct = computed(() => {
    const b = this.budget();
    return b ? Math.min(100, (Number(b.spent) / Math.max(Number(b.cap), 1)) * 100) : 0;
  });

  constructor() {
    this.auth.reload = () => this.loadMe().then(() => undefined);
  }

  /** Reads /auth/me: who is signed in, and the session's CSRF token (ADR-0015). */
  async loadMe(): Promise<boolean> {
    const me = await firstValueFrom(this.api.me());
    this.auth.set(me);
    this.demo.set(me.demo_mode);
    this.authenticated.set(me.authenticated);
    return me.authenticated;
  }

  async ensureLogin(): Promise<boolean> {
    if (this.authenticated()) return true;
    if (await this.loadMe()) await this.refresh();
    return this.authenticated();
  }

  /** After a sign-in step succeeded: load the new session, then the app state. */
  async signedIn(): Promise<void> {
    if (await this.loadMe()) await this.refresh();
  }

  async logout(): Promise<void> {
    await firstValueFrom(this.api.logout());
    this.auth.set({ authenticated: false, stage: null, demo_mode: this.demo(), payment_provider: '' });
    this.authenticated.set(false);
    this.account.set(null);
    this.mandate.set(null);
  }

  async refresh(): Promise<void> {
    const [active, ks, account] = await Promise.all([
      firstValueFrom(this.api.activeMandate()),
      firstValueFrom(this.api.killSwitch()),
      firstValueFrom(this.api.account()),
    ]);
    this.mandate.set(active.mandate);
    this.account.set(account);
    this.budget.set(active.budget);
    this.killSwitch.set(ks.engaged);
  }
}

/** Only same-app paths after login (no open redirect). */
export function safeNext(next: string | null): string {
  return next && next.startsWith('/') && !next.startsWith('//') ? next : '/purchase';
}
