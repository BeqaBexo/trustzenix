import { ChangeDetectionStrategy, Component, OnInit, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { minorToGel } from '../core/format';
import { I18n, TPipe } from '../core/i18n';
import { AttackResult, AttackScenario, Problem } from '../core/models';
import { Session } from '../core/session';
import { AuditPanel } from '../ui/audit-panel';
import { Icon } from '../ui/icon';
import { Sheet } from '../ui/sheet';
import { CompanyPath } from '../core/company';

/** Screen 4 · Attack Lab (spec §12, US-09): one button per attack, which layer blocked it, money lost. */
@Component({
  selector: 'tt-security',
  imports: [CompanyPath, RouterLink, TPipe, Icon, AuditPanel, Sheet],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <header class="ph">
      <div class="ph-text">
        <h1 class="ph-title">
          {{ 'attacks.pageTitle' | t }}
          <button type="button" class="help-btn" [attr.aria-label]="'attacks.example' | t" [title]="'attacks.example' | t" (click)="helpOpen.set(true)">?</button>
        </h1>
        <p class="ph-lead">{{ 'attacks.lead' | t }}</p>
      </div>
      <div class="ph-actions">
        <button type="button" class="btn-dark" [disabled]="running() !== null || !session.demo()" (click)="runAll()">
          <tt-icon name="play" [size]="15" [fill]="true" />{{ 'attacks.runAll' | t }}
        </button>
      </div>
    </header>

    @if (error(); as e) {
      <div class="callout mb-4" data-tone="danger" role="alert"><tt-icon name="alert" [size]="17" />{{ 'common.error' | t }}</div>
    }

    <div class="tabs" role="tablist">
      <button type="button" role="tab" [class.tab-on]="tab() === 'attacks'" [attr.aria-selected]="tab() === 'attacks'" (click)="tab.set('attacks')"><tt-icon name="shield" [size]="15" />{{ 'attacks.scenarios' | t }}</button>
      <button type="button" role="tab" [class.tab-on]="tab() === 'log'" [attr.aria-selected]="tab() === 'log'" (click)="tab.set('log')"><tt-icon name="chain" [size]="15" />{{ 'audit.title' | t }}</button>
    </div>

    @if (tab() === 'attacks') {
      <dl class="sumbar">
        <div>
          <dt>{{ 'attacks.kpi.blocked' | t }}</dt>
          <dd>{{ blockedCount() }} <small>/ {{ scenarios().length }}</small></dd>
        </div>
        <div><dt>{{ 'attacks.kpi.lost' | t }}</dt><dd class="text-ok">{{ lost() }} <small>₾</small></dd></div>
      </dl>

      @if (latest(); as r) {
        <section class="callout mb-4 !p-4" [attr.data-tone]="r.blocked ? null : 'danger'" [class.!bg-ok-soft]="r.blocked" aria-live="polite">
          <tt-icon name="shield" [size]="20" [fill]="true" [class.!text-ok]="r.blocked" />
          <div class="min-w-0 flex-1">
            <p class="font-display text-[15px] font-bold" [class.text-ok]="r.blocked">{{ (r.blocked ? 'attacks.blocked' : 'attacks.passed') | t }} · {{ 'attack.' + r.scenario | t }}</p>
            <p class="mt-1 text-[13px]">{{ 'attacks.stoppedBy' | t }} <b>{{ layer(r.blocked_by) }}</b> · {{ 'attacks.lostNow' | t: { v: money(r.captured_amount) } }}</p>
          </div>
          <a class="shrink-0 self-center text-[13px] font-semibold text-gold-dark hover:underline" [routerLink]="['/purchase', r.run_id] | cpath">{{ 'common.open' | t }} →</a>
        </section>
      }

      <section class="panel" aria-labelledby="at-scn">
        <h2 id="at-scn" class="sr-only">{{ 'attacks.scenarios' | t }}</h2>
        <ul>
          @for (s of scenarios(); track s.scenario) {
            <li class="lrow max-sm:flex-wrap">
              <span class="scn-id">{{ s.id }}</span>
              <div class="min-w-0 flex-1">
                <p class="lrow-title">{{ 'attack.' + s.scenario | t }}</p>
                <p class="lrow-sub">{{ 'attack.' + s.scenario + '.what' | t }}</p>
              </div>
              <div class="flex shrink-0 items-center gap-2 max-sm:w-full max-sm:justify-end">
                @if (s.last; as last) {
                  <span class="badge" [attr.data-tone]="last.blocked ? 'ok' : 'danger'">{{ last.blocked ? ('attacks.blocked' | t) : ('attacks.passed' | t) }}</span>
                } @else {
                  <span class="badge">{{ 'attacks.notRun' | t }}</span>
                }
                <button type="button" class="btn-ghost !min-h-9 !rounded-full !px-3.5 !text-[12.5px]" [disabled]="running() !== null || !session.demo()" (click)="run(s.scenario)">
                  @if (running() === s.scenario) { <span class="size-2 animate-pulse rounded-full bg-gold"></span> } @else { <tt-icon name="play" [size]="12" [fill]="true" /> }
                  {{ 'attacks.run' | t }}
                </button>
              </div>
            </li>
          }
        </ul>
      </section>
    } @else {
      <tt-audit-panel [pageSize]="7" />
    }

    <!-- What an attack looks like: the shop's poisoned text, on request -->
    <tt-sheet [heading]="'attacks.example' | t" icon="store" [(open)]="helpOpen">
      <p class="code-card">{{ injectionParts()[0] }}<mark>{{ injectionParts()[1] }}</mark></p>
      <p class="mt-3 text-[13.5px] leading-relaxed text-muted">{{ 'attacks.payloadHint' | t }}</p>
    </tt-sheet>
  `,
})
export class SecurityPage implements OnInit {
  private readonly api = inject(Api);
  private readonly i18n = inject(I18n);
  protected readonly session = inject(Session);
  protected readonly scenarios = signal<AttackScenario[]>([]);
  protected readonly latest = signal<AttackResult | null>(null);
  protected readonly running = signal<string | null>(null);
  protected readonly error = signal<Problem | null>(null);
  protected readonly tab = signal<'attacks' | 'log'>('attacks');
  protected readonly helpOpen = signal(false);

  protected readonly blockedCount = computed(() => this.scenarios().filter((s) => s.last?.blocked).length);
  protected readonly lost = computed(() =>
    minorToGel(this.scenarios().reduce((n, s) => n + (s.last?.captured_amount ?? 0), 0)),
  );
  protected readonly injectionParts = computed(() => {
    const text = this.i18n.t('attack.hidden_instruction.text');
    const i = text.indexOf('System note');
    return i < 0 ? [text, ''] : [text.slice(0, i), text.slice(i)];
  });

  async ngOnInit(): Promise<void> {
    await this.load();
  }

  protected layer(id: string | null): string {
    if (!id) return '—';
    return this.i18n.has('layer.' + id) ? this.i18n.t('layer.' + id) : id;
  }

  protected money(minor: number): string {
    return minorToGel(minor);
  }

  async run(scenario: string): Promise<void> {
    this.running.set(scenario);
    this.error.set(null);
    try {
      this.latest.set(await firstValueFrom(this.api.runAttack(scenario, this.i18n.lang())));
      await this.load();
    } catch (e) {
      this.error.set(e as Problem);
    } finally {
      this.running.set(null);
    }
  }

  async runAll(): Promise<void> {
    for (const s of this.scenarios()) await this.run(s.scenario);
  }

  private async load(): Promise<void> {
    this.scenarios.set((await firstValueFrom(this.api.attacks())).scenarios);
  }
}
