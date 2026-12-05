import { ChangeDetectionStrategy, Component, OnInit, computed, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Confirm } from '../core/confirm';
import { Api } from '../core/api';
import { GelPipe } from '../core/format';
import { I18n, TPipe } from '../core/i18n';
import { DiffNote, MandateTerms, Problem } from '../core/models';
import { Session } from '../core/session';
import { Icon } from '../ui/icon';
import { RepeatOrders } from '../ui/repeat-orders';
import { CompanyPath } from '../core/company';

@Component({
  selector: 'tt-mandate',
  imports: [CompanyPath, FormsModule, RouterLink, TPipe, GelPipe, Icon, RepeatOrders],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './mandate.html',
})
export class MandatePage implements OnInit {
  private readonly api = inject(Api);
  private readonly router = inject(Router);
  protected readonly i18n = inject(I18n);
  private readonly confirm = inject(Confirm);
  protected readonly session = inject(Session);

  readonly binding = input<string | undefined>(undefined); // ?binding=<pk> on return from the bank page
  protected readonly text = signal('');
  protected readonly draft = signal<MandateTerms | null>(null);
  protected readonly diff = signal<DiffNote[]>([]);
  protected readonly busy = signal(false);
  protected readonly editing = signal(false);
  protected readonly tab = signal<'rules' | 'repeat'>('rules');
  protected readonly error = signal<Problem | null>(null);
  protected readonly chips = ['mandate.chip.delivery', 'mandate.chip.night', 'mandate.chip.lids'];

  protected readonly shown = computed(() => this.draft() ?? (this.editing() ? null : this.session.mandate()?.terms ?? null));
  protected readonly isActive = computed(() => !this.draft() && !this.editing() && !!this.session.mandate());

  async ngOnInit(): Promise<void> {
    const pk = Number(this.binding());
    if (pk) {
      this.busy.set(true);
      try {
        await firstValueFrom(this.api.refreshBinding(pk));
        await this.session.refresh();
        await this.router.navigate([], { queryParams: {} });
      } catch (e) {
        this.error.set(e as Problem);
      } finally {
        this.busy.set(false);
      }
    }
    if (!this.session.mandate()) this.editing.set(true);
  }

  protected addChip(key: string): void {
    const add = this.i18n.t(key).replace(/^\+\s*/, '');
    this.text.update((t) => (t.trim() ? `${t.trim().replace(/[.。]$/, '')}, ${add}.` : add));
  }

  protected startNew(): void {
    this.editing.set(true);
    this.text.set(this.session.mandate()?.terms.source_text ?? '');
  }

  protected useExample(): void {
    this.text.set(this.i18n.t('mandate.placeholder'));
  }

  async understand(): Promise<void> {
    await this.run(async () => {
      const res = await firstValueFrom(this.api.parseMandate(this.text().trim(), this.i18n.lang()));
      const current = this.session.mandate()?.terms.rails;
      this.draft.set(res.terms.rails || !current ? res.terms : { ...res.terms, rails: current }); // keep the rails
      this.diff.set(res.diff.filter((d) => d.code !== 'bank_limit_from_code'));
    });
  }

  async sign(): Promise<void> {
    const terms = this.draft();
    if (!terms) return;
    await this.run(async () => {
      const res = await firstValueFrom(this.api.createMandate(terms));
      if (res.approval_url) {
        window.location.assign(res.approval_url); // owner enters the card once on the bank's page
        return;
      }
      this.draft.set(null);
      this.editing.set(false);
      await this.session.refresh();
    });
  }

  async revoke(): Promise<void> {
    const m = this.session.mandate();
    if (!m) return;
    const ok = await this.confirm.ask({
      title: this.i18n.t('mandate.revokeTitle'),
      body: this.i18n.t('mandate.revokeConfirm'),
      confirm: this.i18n.t('mandate.revoke'),
      tone: 'danger',
      icon: 'rules',
    });
    if (!ok) return;
    await this.run(async () => {
      await firstValueFrom(this.api.revokeMandate(m.pk, 'revoked by owner'));
      await this.session.refresh();
      this.editing.set(true);
    });
  }

  protected toggleSolana(on: boolean): void {
    this.draft.update((t) => (t ? { ...t, rails: on ? { allowed: ['tbc', 'solana'], budget_usdc: t.rails?.budget_usdc ?? '50' } : null } : t));
  }

  protected setBudgetUsdc(value: string): void {
    const v = String(value).replace(',', '.').trim();
    if (!/^\d{1,6}(\.\d{1,6})?$/.test(v)) return;
    this.draft.update((t) => (t?.rails ? { ...t, rails: { ...t.rails, budget_usdc: v } } : t));
  }

  protected categories(terms: MandateTerms): string {
    return terms.allowed_categories.map((c) => this.i18n.t('cat.' + c)).join(' · ') || this.i18n.t('common.none');
  }

  protected diffText(d: DiffNote): string {
    return this.i18n.t('diff.' + d.code, { values: (d.values ?? []).join(', ') });
  }

  protected daysLeft(iso: string): number {
    return Math.max(0, Math.ceil((new Date(iso).getTime() - Date.now()) / 86_400_000));
  }

  protected date(iso: string): string {
    const d = new Date(iso);
    return `${String(d.getDate()).padStart(2, '0')}.${String(d.getMonth() + 1).padStart(2, '0')}.${d.getFullYear()}`;
  }

  private async run(fn: () => Promise<void>): Promise<void> {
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
}
