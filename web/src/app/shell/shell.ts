import { NgTemplateOutlet } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, inject, signal, ViewEncapsulation } from '@angular/core';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { I18n, TPipe } from '../core/i18n';
import { Session } from '../core/session';
import { Icon } from '../ui/icon';
import { Confirm } from '../core/confirm';
import { GelPipe } from '../core/format';
import { ConfirmDialog } from '../ui/confirm-dialog';
import { StepUpDialog } from '../ui/step-up-dialog';
import { Wordmark } from '../ui/wordmark';
import { ZenixBot } from '../ui/zenix-bot';
import { CompanyPath } from '../core/company';

interface NavItem {
  path: string;
  icon: string;
  label: string;
  short: string;
  desktopOnly?: boolean; // phone tabs hold five; Delivery is linked from Home and each held purchase
}

@Component({
  styleUrl: './shell.css',
  encapsulation: ViewEncapsulation.None, // prefixed classes, shared with child markup
  selector: 'tt-shell',
  imports: [CompanyPath, NgTemplateOutlet, RouterOutlet, RouterLink, RouterLinkActive, TPipe, GelPipe, Icon, Wordmark, ZenixBot, ConfirmDialog, StepUpDialog],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './shell.html',
})
export class Shell {
  protected readonly i18n = inject(I18n);
  protected readonly session = inject(Session);
  private readonly api = inject(Api);
  private readonly confirm = inject(Confirm);
  protected readonly notice = signal<string | null>(null);
  protected readonly busy = signal(false);

  /** Journal spec §5.1: one item = one task. Rules live in Industry, delivery in Purchases; merchants, receipts
   *  and payment methods left the menu (their pages stay reachable from where they belong). */
  protected readonly nav: NavItem[] = [
    { path: '/', icon: 'home', label: 'nav.overview', short: 'nav.overview.short' },
    { path: '/journal', icon: 'file', label: 'nav.journal', short: 'nav.journal' },
    { path: '/transactions', icon: 'card', label: 'nav.transactions', short: 'nav.transactions.short' },
    { path: '/industry', icon: 'building', label: 'nav.industry', short: 'nav.industry' },
    { path: '/purchase', icon: 'cart', label: 'nav.purchase', short: 'nav.purchase.short' },
  ];
  protected readonly settingsItem: NavItem = { path: '/settings', icon: 'sliders', label: 'nav.settings', short: 'nav.settings' };
  /** Demo tools, kept apart at the bottom of the sidebar: the demo story (ADR-0028 §E) and the protection
   *  check (ADR-0029, still a phone tab; the story is linked from it on a phone). */
  protected readonly storyItem: NavItem = { path: '/story', icon: 'play', label: 'nav.story', short: 'nav.story' };
  protected readonly demoItem: NavItem = { path: '/security', icon: 'lock', label: 'nav.security', short: 'nav.security.short' };
  protected readonly demoItems: NavItem[] = [this.storyItem, this.demoItem];
  protected readonly tabs = [...this.nav.filter((i) => !i.desktopOnly), this.settingsItem, this.demoItem];
  protected readonly businessName = computed(() => {
    const b = this.session.account()?.business;
    return b ? (this.i18n.lang() === 'ka' ? b.name_ka : b.name_en) : '';
  });

  async toggleKillSwitch(): Promise<void> {
    const engage = !this.session.killSwitch();
    const ok = await this.confirm.ask(
      engage
        ? { title: this.i18n.t('kill.confirmTitle'), body: this.i18n.t('kill.confirm'), confirm: this.i18n.t('kill.stop'), tone: 'danger', icon: 'alert' }
        : { title: this.i18n.t('kill.resumeTitle'), body: this.i18n.t('kill.resumeBody'), confirm: this.i18n.t('kill.resume'), tone: 'ok', icon: 'play' },
    );
    if (!ok) return;
    this.busy.set(true);
    try {
      const r = await firstValueFrom(this.api.setKillSwitch(engage, engage ? 'owner pressed stop' : 'owner resumed'));
      this.session.killSwitch.set(r.engaged);
      if (engage) {
        this.notice.set(
          this.i18n.t('kill.done', {
            stopped: r.effects.agent_purchases_stopped ?? 0,
            holds: r.effects.holds_cancelled ?? 0,
            tokens: r.effects.tokens_revoked ?? 0,
          }),
        );
      }
      await this.session.refresh();
    } finally {
      this.busy.set(false);
    }
  }
}
