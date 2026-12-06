import { DatePipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, OnInit, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { I18n, TPipe } from '../core/i18n';
import { PaymentSettings, Problem, SolanaHealth, SolanaMethod } from '../core/models';
import { StdWallet, WalletStandard } from '../core/wallet-standard';
import { Icon } from '../ui/icon';
import { Sheet } from '../ui/sheet';
import { CompanyPath } from '../core/company';

/**
 * Payment methods (spec-solana §2, §3.4, §5.4; ADR-0016): the TBC card and the Solana Devnet · USDC rail.
 * Code chooses the rail per order; the owner only sets a preference. Wallet keys never leave the wallet.
 */
@Component({
  selector: 'tt-payments',
  imports: [CompanyPath, DatePipe, RouterLink, TPipe, Icon, Sheet],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <header class="ph">
      <div class="ph-text">
        <h1 class="ph-title">
          {{ 'pay.title' | t }}
          <button type="button" class="help-btn" [attr.aria-label]="'pay.how' | t" [title]="'pay.how' | t" (click)="helpOpen.set(true)">?</button>
        </h1>
        <p class="ph-lead">{{ 'pay.lead' | t }}</p>
      </div>
    </header>

    @if (error(); as e) {
      <div class="callout mb-4" data-tone="danger" role="alert"><tt-icon name="alert" [size]="17" />{{ problemText(e) }}</div>
    }
    @if (notice(); as n) {
      <div class="callout mb-4" data-tone="ok" role="status"><tt-icon name="check" [size]="17" />{{ n }}</div>
    }

    @if (s(); as st) {
      <div class="grid gap-5 lg:grid-cols-2 xl:grid-cols-3">
        <!-- Bank card -->
        <section class="panel flex flex-col" aria-labelledby="card-h">
          <div class="panel-h">
            <h2 id="card-h"><tt-icon name="card" [size]="17" />{{ 'pay.rail.tbc' | t }}</h2>
            @if (st.preferred_rail === 'tbc') { <span class="badge" data-tone="gold">{{ 'pay.preferred' | t }}</span> }
          </div>
          <div class="panel-b flex flex-1 flex-col gap-4">
            <div class="charcoal-panel rounded-[20px] px-5 py-4 text-white shadow-[var(--shadow-lift)]">
              <p class="text-[12px] text-white/60">TBC</p>
              <p class="mt-3 font-mono text-[22px] tracking-[0.18em] text-gold-light">{{ st.card?.mask ?? '•••• ····' }}</p>
              <p class="mt-2 flex items-center gap-1.5 text-[12.5px]" [class]="st.card?.bound ? 'text-[#8fd6ad]' : 'text-white/60'">
                <tt-icon [name]="st.card?.bound ? 'check' : 'alert'" [size]="14" />{{ (st.card?.bound ? 'pay.bound' : 'pay.notBound') | t }}
              </p>
            </div>
            <p class="text-[13.5px] leading-relaxed text-muted">{{ 'pay.tbcSub' | t }}</p>
            <div class="mt-auto flex flex-wrap gap-2">
              @if (st.card?.bound) {
                <button type="button" class="btn-ghost" [disabled]="busy()" (click)="changeCard()"><tt-icon name="refresh" [size]="16" />{{ 'pay.changeCard' | t }}</button>
              } @else {
                <a class="btn-ghost" [routerLink]="'/settings/limits' | cpath">{{ 'pay.bindCard' | t }}</a>
              }
              @if (st.preferred_rail !== 'tbc') {
                <button type="button" class="btn-ghost" [disabled]="busy()" (click)="prefer('tbc')">{{ 'pay.makePreferred' | t }}</button>
              }
            </div>
          </div>
        </section>

        @if (st.flitt; as fl) {
          <!-- Flitt card (ADR-0031) -->
          <section class="panel flex flex-col" aria-labelledby="flitt-h">
            <div class="panel-h">
              <h2 id="flitt-h"><tt-icon name="card" [size]="17" />{{ 'pay.rail.flitt' | t }}</h2>
              @if (fl.simulated) { <span class="badge">{{ 'pay.flittTest' | t }}</span> }
            </div>
            <div class="panel-b flex flex-1 flex-col gap-4">
              <div class="rounded-[20px] bg-paper px-5 py-4 ring-1 ring-line">
                <p class="text-[12px] text-muted">Flitt</p>
                <p class="mt-3 font-mono text-[22px] tracking-[0.18em]">{{ fl.mask ?? '•••• ····' }}</p>
                <p class="mt-2 flex items-center gap-1.5 text-[12.5px]" [class]="fl.bound ? 'text-ok' : 'text-muted'">
                  <tt-icon [name]="fl.bound ? 'check' : 'alert'" [size]="14" />{{ (fl.bound ? 'pay.bound' : 'pay.notBound') | t }}
                </p>
              </div>
              <p class="text-[13.5px] leading-relaxed text-muted">{{ 'pay.flittSub' | t }}</p>
              <div class="mt-auto flex flex-wrap gap-2">
                @if (fl.can_bind) {
                  <button type="button" class="btn-ghost" [disabled]="busy()" (click)="bindFlitt()">
                    <tt-icon [name]="fl.bound ? 'refresh' : 'card'" [size]="16" />{{ (fl.bound ? 'pay.changeCard' : 'pay.bindCard') | t }}
                  </button>
                } @else {
                  <p class="text-[12.5px] text-muted">{{ 'pay.flittNeedsRules' | t }}</p>
                }
              </div>
            </div>
          </section>
        }

        <!-- Crypto wallet -->
        <section class="panel flex flex-col" aria-labelledby="wal-h">
          <div class="panel-h">
            <h2 id="wal-h"><tt-icon name="coin" [size]="17" />{{ 'pay.rail.solana' | t }}</h2>
            @if (st.preferred_rail === 'solana') { <span class="badge" data-tone="gold">{{ 'pay.preferred' | t }}</span> }
            @if (st.solana?.halted) { <span class="badge" data-tone="danger">{{ 'pay.railOff' | t }}</span> }
          </div>
          @if (!st.mandate_rails.includes('solana')) {
            <div class="empty flex-1 justify-center">
              <span class="empty-ico"><tt-icon name="coin" [size]="24" /></span>
              <h3>{{ 'pay.offTitle' | t }}</h3>
              <p>{{ 'pay.mandateNoSolana' | t }}</p>
              <a class="btn-ghost mt-1" [routerLink]="'/mandate' | cpath">{{ 'pay.toMandate' | t }}</a>
            </div>
          } @else if (st.solana; as sol) {
            @if (active(); as m) {
              <div class="panel-b flex flex-1 flex-col gap-4">
                <div class="grid grid-cols-2 gap-3">
                  <div class="rounded-[18px] bg-paper px-4 py-3">
                    <p class="text-[12px] text-muted">{{ 'pay.balance' | t }}</p>
                    <p class="font-display text-[22px] font-bold tabular-nums">{{ sol.balance_usdc ?? '—' }} <small class="text-[12.5px] font-medium text-muted">USDC</small></p>
                  </div>
                  <div class="rounded-[18px] bg-paper px-4 py-3">
                    <p class="text-[12px] text-muted">{{ 'pay.kpi.budget' | t }}</p>
                    <p class="font-display text-[22px] font-bold tabular-nums">{{ st.spent_usdc }} <small class="text-[12.5px] font-medium text-muted">/ {{ st.budget_usdc ?? '—' }}</small></p>
                    <div class="meter !mt-1.5" [attr.data-tone]="budgetPct() > 90 ? 'danger' : budgetPct() > 70 ? 'warn' : 'ok'"><i [style.width.%]="budgetPct()"></i></div>
                  </div>
                </div>
                <p class="text-[13.5px] leading-relaxed text-muted">
                  {{ (m.mode === 'managed' ? 'pay.mode.managedText' : 'pay.mode.delegateText') | t }}
                  <span class="mono text-ink" [title]="m.address">{{ short(m.address) }}</span>
                </p>
                <div class="mt-auto flex flex-wrap gap-2">
                  @if (st.preferred_rail !== 'solana') {
                    <button type="button" class="btn-ghost" [disabled]="busy()" (click)="prefer('solana')">{{ 'pay.makePreferred' | t }}</button>
                  }
                  @if (sol.simulated && m.mode === 'managed') {
                    <button type="button" class="btn-ghost" [disabled]="busy()" (click)="faucet()"><tt-icon name="download" [size]="16" />{{ 'pay.faucet' | t }}</button>
                  } @else if (!sol.simulated) {
                    <a class="btn-ghost" href="https://faucet.circle.com" target="_blank" rel="noopener noreferrer"><tt-icon name="download" [size]="16" />{{ 'pay.circleFaucet' | t }}</a>
                  }
                  @if (m.mode === 'managed') {
                    <button type="button" class="btn-ghost !text-danger" [disabled]="busy()" (click)="removeManaged(m)">{{ 'pay.remove' | t }}</button>
                  } @else {
                    <button type="button" class="btn-ghost !text-danger" [disabled]="busy() || !walletFor(m)" (click)="revokeDelegate(m)">{{ 'pay.revoke' | t }}</button>
                  }
                </div>
              </div>
            } @else {
              <div class="panel-b flex flex-1 flex-col gap-3">
                <p class="text-[13.5px] leading-relaxed text-muted">{{ 'pay.solanaSub' | t }}</p>
                <button type="button" class="attn flex items-center gap-3 rounded-2xl px-4 py-3 text-left" [disabled]="busy()" (click)="createManaged()">
                  <span class="sheet-ico !bg-white"><tt-icon name="key" [size]="17" /></span>
                  <span class="min-w-0 flex-1"><b class="block text-[14px]">{{ 'pay.managedTitle' | t }}</b><span class="block text-[12.5px] text-muted">{{ (sol.simulated ? 'pay.managedLeadLocal' : 'pay.managedLead') | t }}</span></span>
                  <tt-icon name="arrow" [size]="15" class="text-gold-dark" />
                </button>
                @for (w of wallets.wallets(); track w.name) {
                  <button type="button" class="flex items-center gap-3 rounded-2xl px-4 py-3 text-left ring-1 ring-line hover:bg-paper" [disabled]="busy() || sol.simulated" (click)="connect(w)">
                    <img [src]="w.icon" alt="" class="size-9 rounded-xl" />
                    <span class="min-w-0 flex-1"><b class="block text-[14px]">{{ 'pay.connectWith' | t: { name: w.name } }}</b><span class="block text-[12.5px] text-muted">{{ (sol.simulated ? 'pay.ownDevnetOnly' : 'pay.ownLead') | t }}</span></span>
                  </button>
                } @empty {
                  <p class="px-1 text-[12.5px] text-muted">{{ 'pay.noWalletExt' | t }}</p>
                }
                @if (step(); as stp) {
                  <ol class="steps" style="--steps: 4" aria-live="polite">
                    @for (k of linkSteps; track k; let i = $index) {
                      <li class="step" [attr.data-state]="i < stp ? 'done' : i === stp ? 'now' : null"><span class="step-n">{{ i + 1 }}</span><div><span>{{ 'pay.link.' + k | t }}</span></div></li>
                    }
                  </ol>
                }
              </div>
            }
            <div class="panel-f flex items-center justify-between gap-3">
              <span>{{ (sol.simulated ? 'pay.localnet' : 'pay.devnet') | t }}</span>
              @if (health()) {
                <button type="button" class="font-semibold text-gold-dark underline-offset-4 hover:underline" (click)="statusOpen.set(true)">{{ 'pay.health' | t }}</button>
              }
            </div>
          }
        </section>
      </div>
    } @else if (!error()) {
      <div class="panel"><div class="panel-b text-muted">{{ 'common.loading' | t }}</div></div>
    }

    <!-- How it works: one click away, not on the page -->
    <tt-sheet [heading]="'pay.how' | t" icon="chain" [(open)]="helpOpen">
      <ol class="steps steps-v">
        @for (k of howSteps; track k; let i = $index) {
          <li class="step"><span class="step-n">{{ i + 1 }}</span><div><b>{{ 'pay.how.' + k | t }}</b><span>{{ 'pay.how.' + k + 'Sub' | t }}</span></div></li>
        }
      </ol>
      <p class="mt-4 text-[12.5px] leading-relaxed text-muted">{{ 'pay.routerNote' | t }}</p>
    </tt-sheet>

    <!-- Crypto rail status and the emergency stop (operator detail) -->
    <tt-sheet [heading]="'pay.health' | t" icon="server" [(open)]="statusOpen">
      @if (health(); as h) {
        <span class="badge" [attr.data-tone]="h.ok && !h.halted ? 'ok' : 'danger'">{{ (h.ok && !h.halted ? 'pay.healthOk' : 'pay.healthBad') | t }}</span>
        <dl class="kv mt-3">
          <div><dt>{{ 'pay.escrow' | t }}</dt><dd>{{ usdc(h.escrow_base) }} USDC</dd></div>
          <div><dt>{{ 'pay.openHolds' | t }}</dt><dd>{{ usdc(h.open_holds_base) }} USDC</dd></div>
          <div><dt>{{ 'pay.feePayer' | t }}</dt><dd [class.text-danger]="h.fee_payer_low">{{ h.fee_payer_sol }} SOL</dd></div>
          <div><dt>{{ 'pay.checked' | t }}</dt><dd>{{ h.checked_at | date: 'HH:mm:ss' }}</dd></div>
        </dl>
        <p class="mt-3 text-[12.5px] leading-relaxed text-muted">{{ 'pay.invariant' | t }}</p>
        <button type="button" class="btn-ghost mt-4 w-full" [class.!text-danger]="!h.halted" [disabled]="busy()" (click)="toggleHalt(!h.halted)">
          <tt-icon [name]="h.halted ? 'play' : 'stop'" [size]="15" />{{ (h.halted ? 'pay.resume' : 'pay.halt') | t }}
        </button>
      }
    </tt-sheet>
  `,
})
export class PaymentsPage implements OnInit {
  private readonly api = inject(Api);
  private readonly i18n = inject(I18n);
  protected readonly wallets = inject(WalletStandard);
  protected readonly s = signal<PaymentSettings | null>(null);
  protected readonly health = signal<SolanaHealth | null>(null);
  protected readonly busy = signal(false);
  protected readonly error = signal<Problem | null>(null);
  protected readonly notice = signal<string | null>(null);
  protected readonly step = signal<number | null>(null);
  protected readonly helpOpen = signal(false);
  protected readonly statusOpen = signal(false);
  protected readonly linkSteps = ['connect', 'prove', 'approve', 'confirm'];
  protected readonly howSteps = ['route', 'hold', 'verify', 'settle'];

  protected readonly active = computed(() => this.s()?.solana?.methods.find((m) => m.status === 'active') ?? null);
  protected readonly railOk = computed(() => !!this.s()?.solana && !this.s()!.solana!.halted);
  protected readonly budgetPct = computed(() => {
    const st = this.s();
    const budget = Number(st?.budget_usdc ?? 0);
    return budget > 0 ? Math.min(100, (Number(st!.spent_usdc) / budget) * 100) : 0;
  });

  async ngOnInit(): Promise<void> {
    await this.reload();
    if (new URLSearchParams(window.location.search).get('flitt') === 'back') await this.flittReturned();
  }

  /** Another TBC card: the same rules are signed again and the bank's page opens for the new card. */
  protected async changeCard(): Promise<void> {
    await this.act(async () => {
      const r = await firstValueFrom(this.api.changeCard());
      window.location.assign(r.approval_url);
    });
  }

  protected async bindFlitt(): Promise<void> {
    await this.act(async () => {
      const r = await firstValueFrom(this.api.bindFlittCard());
      window.location.assign(r.approval_url);
    });
  }

  /** Back from Flitt's page: the server asks Flitt itself; the redirect alone proves nothing. */
  private async flittReturned(): Promise<void> {
    let state = '';
    await this.act(async () => {
      state = (await firstValueFrom(this.api.refreshFlittCard())).state;
    });
    history.replaceState(null, '', window.location.pathname);
    await this.refreshKeepNotice();
    if (state === 'bound') this.notice.set(this.i18n.t('pay.done.flitt'));
    else if (state === 'failed') this.error.set({ status: 409, code: 'flitt_binding_failed', detail: '' });
    else if (state === 'pending') this.notice.set(this.i18n.t('pay.flittPending'));
  }

  protected short(address: string): string {
    return `${address.slice(0, 4)}…${address.slice(-4)}`;
  }

  protected usdc(base: number): string {
    return (base / 1_000_000).toFixed(2);
  }

  protected walletFor(m: SolanaMethod): StdWallet | null {
    return this.wallets.wallets().find((w) => w.accounts.some((a) => a.address === m.address)) ?? this.wallets.wallets()[0] ?? null;
  }

  protected problemText(e: Problem): string {
    const key = 'pay.err.' + e.code;
    return this.i18n.has(key) ? this.i18n.t(key) : `${this.i18n.t('common.error')} ${e.code}`;
  }

  private async reload(): Promise<void> {
    await this.act(async () => {
      const st = await firstValueFrom(this.api.paymentSettings());
      this.s.set(st);
      this.health.set(st.solana ? await firstValueFrom(this.api.solanaHealth()) : null);
    });
  }

  private async act(fn: () => Promise<void>, done?: string): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    this.notice.set(null);
    try {
      await fn();
      if (done) this.notice.set(this.i18n.t(done));
    } catch (e) {
      this.error.set(isProblem(e) ? e : { status: 0, code: 'wallet_refused', detail: String(e) });
    } finally {
      this.busy.set(false);
      this.step.set(null);
    }
  }

  protected prefer(rail: 'tbc' | 'solana'): Promise<void> {
    return this.act(async () => {
      await firstValueFrom(this.api.setPreferredRail(rail));
      this.s.update((st) => (st ? { ...st, preferred_rail: rail } : st));
    });
  }

  protected async createManaged(): Promise<void> {
    await this.act(async () => void (await firstValueFrom(this.api.linkManagedWallet())), 'pay.done.managed');
    await this.refreshKeepNotice();
  }

  protected async faucet(): Promise<void> {
    await this.act(async () => void (await firstValueFrom(this.api.walletFaucet())), 'pay.done.faucet');
    await this.refreshKeepNotice();
  }

  protected async removeManaged(m: SolanaMethod): Promise<void> {
    await this.act(async () => void (await firstValueFrom(this.api.removeMethod(m.id))), 'pay.done.removed');
    await this.refreshKeepNotice();
  }

  /** Own wallet: connect → sign the ownership text → sign the allowance we built → we co-sign and send. */
  protected async connect(w: StdWallet): Promise<void> {
    await this.act(async () => {
      this.step.set(0);
      const account = await this.wallets.connect(w);
      this.step.set(1);
      const ch = await firstValueFrom(this.api.walletChallenge(account.address));
      const signature = await this.wallets.signMessage(w, account, ch.message);
      const method = await firstValueFrom(this.api.walletVerify(ch.challenge_id, signature));
      this.step.set(2);
      const built = await firstValueFrom(this.api.buildDelegateTx('approve', method.id));
      const signed = await this.wallets.signTransaction(w, account, built.transaction);
      this.step.set(3);
      await firstValueFrom(this.api.submitDelegateTx('approve', method.id, built.challenge_id, signed));
    }, 'pay.done.delegate');
    await this.refreshKeepNotice();
  }

  protected async revokeDelegate(m: SolanaMethod): Promise<void> {
    const w = this.walletFor(m);
    if (!w) return;
    await this.act(async () => {
      const account = await this.wallets.connect(w);
      const built = await firstValueFrom(this.api.buildDelegateTx('revoke', m.id));
      const signed = await this.wallets.signTransaction(w, account, built.transaction);
      await firstValueFrom(this.api.submitDelegateTx('revoke', m.id, built.challenge_id, signed));
    }, 'pay.done.revoked');
    await this.refreshKeepNotice();
  }

  protected async toggleHalt(halted: boolean): Promise<void> {
    await this.act(async () => void (await firstValueFrom(this.api.setSolanaHalt(halted))));
    await this.refreshKeepNotice();
  }

  private async refreshKeepNotice(): Promise<void> {
    const notice = this.notice();
    const error = this.error();
    await this.reload();
    if (notice) this.notice.set(notice);
    if (error) this.error.set(error);
  }
}

function isProblem(e: unknown): e is Problem {
  return !!e && typeof e === 'object' && 'code' in e && 'status' in e;
}
