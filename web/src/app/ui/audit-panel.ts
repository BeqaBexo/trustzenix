import { ChangeDetectionStrategy, Component, DestroyRef, OnInit, computed, inject, input, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { I18n, TPipe } from '../core/i18n';
import { AuditItem, AuditVerify } from '../core/models';
import { Icon } from './icon';
import { Pager, slicePage } from './pager';

const ACTOR_ICON: Record<string, string> = {
  human: 'user',
  agent: 'bot',
  bank: 'card',
  merchant: 'store',
  policy: 'rules',
  firewall: 'shield',
  system: 'server',
};

/**
 * The hash-chained Audit Log (spec §7, US-10) in plain words: who did what, when — ten per page — and a
 * button that re-checks the whole chain. Event codes are translated (ev.*); unknown ones fall back to their area.
 */
@Component({
  selector: 'tt-audit-panel',
  imports: [TPipe, Icon, Pager],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="panel" aria-labelledby="audit-h">
      <div class="panel-h">
        <h2 id="audit-h"><tt-icon name="chain" [size]="17" />{{ 'audit.title' | t }}</h2>
        @if (verify(); as v) {
          <span class="badge" [attr.data-tone]="v.valid ? 'ok' : 'danger'">
            {{ v.valid ? ('audit.valid' | t) : ('audit.broken' | t: { seq: v.broken_at }) }} · {{ 'audit.records' | t: { n: v.length } }}
          </span>
        }
        <button type="button" class="seg-btn" (click)="check()">{{ 'audit.verify' | t }}</button>
      </div>
      <ol>
        @for (e of pageRows(); track e.seq) {
          <li class="lrow !py-2.5">
            <span class="lrow-ico !size-9 !rounded-xl" [class]="tone(e.actor)"><tt-icon [name]="icon(e.actor)" [size]="16" /></span>
            <span class="min-w-0 flex-1">
              <span class="block truncate text-[14px] font-medium">{{ text(e) }}</span>
              <span class="lrow-sub block">{{ 'actor.' + e.actor | t }}</span>
            </span>
            <time class="shrink-0 text-[12.5px] text-muted tabular-nums">{{ e.t.slice(0, 5) }}</time>
          </li>
        } @empty {
          <li class="empty"><span class="empty-ico"><tt-icon name="chain" [size]="24" /></span><p>{{ 'audit.empty' | t }}</p></li>
        }
      </ol>
      <tt-pager [total]="items().length" [size]="pageSize()" [(page)]="page" />
    </section>
  `,
})
export class AuditPanel implements OnInit {
  private readonly api = inject(Api);
  private readonly i18n = inject(I18n);
  readonly runId = input<string | null>(null);
  readonly limit = input(100);
  readonly pageSize = input(10);
  protected readonly items = signal<AuditItem[]>([]);
  protected readonly verify = signal<AuditVerify | null>(null);
  protected readonly page = signal(1);
  protected readonly pageRows = computed(() => slicePage(this.items(), this.page(), this.pageSize()));

  constructor() {
    const timer = setInterval(() => void this.load(), 5000);
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
  }

  ngOnInit(): void {
    void this.load();
    void this.check();
  }

  async load(): Promise<void> {
    const res = await firstValueFrom(this.api.audit(this.limit(), this.runId() ?? undefined));
    this.items.set(res.items); // newest first
  }

  async check(): Promise<void> {
    this.verify.set(await firstValueFrom(this.api.verifyAudit()));
  }

  protected icon(actor: string): string {
    return ACTOR_ICON[actor] ?? 'server';
  }

  protected tone(actor: string): string {
    return actor === 'firewall' || actor === 'policy' ? '' : actor === 'human' ? '!bg-graphite !text-gold-light' : '!bg-paper !text-ink';
  }

  /** "auth.signed_in" → "You signed in"; an unknown code reads as its area ("Sign-in and account"). */
  protected text(e: AuditItem): string {
    const key = 'ev.' + e.event;
    if (this.i18n.has(key)) return this.i18n.t(key);
    const area = 'evg.' + e.event.split('.')[0];
    return this.i18n.has(area) ? this.i18n.t(area) : this.i18n.t('evg.other');
  }
}
