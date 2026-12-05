import { ChangeDetectionStrategy, Component, inject, input, OnInit, signal } from '@angular/core';
import { Router, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { I18n, TPipe } from '../core/i18n';
import { ApprovalCard, Problem } from '../core/models';
import { Session } from '../core/session';
import { ApprovalCardView } from '../ui/approval-card';
import { CompanyPath, CompanyState } from '../core/company';

/** /approve/:id — one approval card on its own, where SMS links land (spec §13.1, §13.3). */
@Component({
  selector: 'tt-approve',
  imports: [CompanyPath, RouterLink, TPipe, ApprovalCardView],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <header class="mb-5">
      <p class="eyebrow">{{ 'approve.eyebrow' | t }}</p>
      <h1 class="h1 mt-1">{{ 'approval.needed' | t }}</h1>
    </header>

    @if (error(); as e) {
      <div class="mb-4 max-w-xl rounded-2xl bg-danger-soft px-4 py-3 text-[14px] text-danger" role="alert">
        {{ i18n.has('reason.' + e.code) ? ('reason.' + e.code | t) : ('common.error' | t) }}
        <span class="mono opacity-70"> {{ e.code }}</span>
      </div>
    }

    @if (card(); as c) {
      <div class="max-w-xl">
        <tt-approval-card [card]="c" [busy]="busy()" (approve)="approve($event)" (reject)="reject($event)" (settled)="onBankDecision()" />
        <a class="mt-4 inline-block text-[14px] font-semibold text-gold-dark underline" [routerLink]="['/purchase', c.run_id] | cpath">
          {{ 'approve.toRun' | t }}
        </a>
      </div>
    }
  `,
})
export class ApprovePage implements OnInit {
  protected readonly i18n = inject(I18n);
  private readonly api = inject(Api);
  private readonly router = inject(Router);
  private readonly company = inject(CompanyState);
  private readonly session = inject(Session);
  readonly id = input.required<string>();
  protected readonly card = signal<ApprovalCard | null>(null);
  protected readonly error = signal<Problem | null>(null);
  protected readonly busy = signal(false);

  async ngOnInit(): Promise<void> {
    await this.load();
  }

  async approve(e: { id: string; otp: string | null }): Promise<void> {
    if (await this.act(() => firstValueFrom(this.api.approve(e.id, e.otp)))) {
      await this.session.refresh();
      await this.router.navigate(this.company.link(['/purchase', this.card()?.run_id ?? '']));
    }
  }

  async reject(id: string): Promise<void> {
    await this.act(() => firstValueFrom(this.api.reject(id, 'rejected from the SMS link')));
  }

  /** US-17: the owner decided in the bank app. */
  async onBankDecision(): Promise<void> {
    await this.session.refresh();
    await this.load();
  }

  private async load(): Promise<void> {
    try {
      this.card.set(await firstValueFrom(this.api.approval(this.id())));
    } catch (e) {
      this.error.set(e as Problem);
    }
  }

  private async act(fn: () => Promise<unknown>): Promise<boolean> {
    this.busy.set(true);
    this.error.set(null);
    try {
      await fn();
      return true;
    } catch (e) {
      this.error.set(e as Problem);
      return false;
    } finally {
      this.busy.set(false);
      await this.load();
    }
  }
}
