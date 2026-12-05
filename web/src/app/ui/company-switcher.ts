import { ChangeDetectionStrategy, Component, inject, input, signal } from '@angular/core';
import { Router, RouterLink } from '@angular/router';

import { MeCompany } from '../core/auth';
import { CompanyPath, CompanyState } from '../core/company';
import { I18n, TPipe } from '../core/i18n';
import { Icon } from './icon';

/**
 * The company you are working in, always visible (ADR-0020 §3): sidebar on laptops, top bar on phones.
 * Choosing another company opens the same screen inside it (/c/{slug}); the server checks membership.
 */
@Component({
  selector: 'tt-company-switcher',
  imports: [RouterLink, TPipe, Icon, CompanyPath],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'relative block', '(document:keydown.escape)': 'open.set(false)' },
  template: `
    @if (company.current(); as c) {
      <button
        type="button"
        class="cs-button"
        [class.cs-compact]="compact()"
        [attr.aria-expanded]="open()"
        aria-haspopup="menu"
        [attr.aria-label]="('co.switch' | t) + ': ' + name(c)"
        (click)="open.set(!open())"
      >
        <span class="cs-avatar" aria-hidden="true">{{ initial(c) }}</span>
        <span class="min-w-0 flex-1 text-left" [class.hidden]="compact()" [class.lg:block]="!compact()">
          <span class="block truncate text-[13.5px] font-semibold text-white">{{ name(c) }}</span>
          <span class="block truncate text-[11.5px] text-white/55">{{ badge(c) | t }}</span>
        </span>
        <tt-icon name="selector" [size]="16" class="shrink-0 text-white/50" [class.hidden]="compact()" [class.lg:block]="!compact()" />
      </button>
      @if (open()) {
        <button type="button" class="fixed inset-0 z-40 cursor-default" tabindex="-1" aria-hidden="true" (click)="open.set(false)"></button>
        <div class="cs-menu" [class.cs-menu-right]="compact()" role="menu">
          <p class="px-3 pt-2 pb-1 text-[11.5px] font-semibold tracking-wide text-muted uppercase">{{ 'co.yours' | t }}</p>
          @for (o of company.companies(); track o.slug) {
            <button type="button" role="menuitemradio" class="cs-item" [attr.aria-checked]="o.slug === c.slug" (click)="choose(o)">
              <span class="cs-avatar cs-avatar-light" aria-hidden="true">{{ initial(o) }}</span>
              <span class="min-w-0 flex-1">
                <span class="block truncate text-[14px] font-semibold text-ink">{{ name(o) }}</span>
                <span class="block truncate text-[12px] text-muted">{{ badge(o) | t }}</span>
              </span>
              @if (o.slug === c.slug) { <tt-icon name="check" [size]="16" class="text-gold-dark" /> }
            </button>
          }
          <a role="menuitem" class="cs-item mt-1 border-t border-line pt-3 text-[14px] text-ink" [routerLink]="'/organization' | cpath" (click)="open.set(false)">
            <span class="cs-avatar cs-avatar-light" aria-hidden="true"><tt-icon name="building" [size]="15" /></span>{{ 'co.details' | t }}
          </a>
          @if (!c.is_demo) {
            <a role="menuitem" class="cs-item mt-1 border-t border-line pt-3 text-[14px] font-semibold text-gold-dark" [routerLink]="'/companies/new' | cpath" (click)="open.set(false)">
              <span class="cs-avatar cs-avatar-light" aria-hidden="true">+</span>{{ 'co.add' | t }}
            </a>
          }
        </div>
      }
    }
  `,
})
export class CompanySwitcher {
  protected readonly company = inject(CompanyState);
  private readonly i18n = inject(I18n);
  private readonly router = inject(Router);
  readonly compact = input(false);
  protected readonly open = signal(false);

  protected name(c: MeCompany): string {
    return this.i18n.lang() === 'ka' ? c.name_ka || c.name : c.name;
  }

  protected initial(c: MeCompany): string {
    const letters = this.name(c).replace(/^(შპს|სს|ი\/მ|LLC|JSC)\s+/i, '').replace(/[^\p{L}\p{N}]/gu, '');
    return (letters[0] ?? '•').toUpperCase();
  }

  protected badge(c: MeCompany): string {
    if (c.is_demo) return 'co.badge.demo';
    if (c.kind === 'individual') return 'co.badge.personal';
    return c.verified ? 'co.badge.verified' : 'co.badge.pending';
  }

  /** The same screen in the chosen company: /c/{old}/receipts → /c/{new}/receipts (details go back to the list). */
  protected async choose(c: MeCompany): Promise<void> {
    this.open.set(false);
    if (c.slug === this.company.slug()) return;
    const section = this.router.url.split('?')[0].split('/')[3] ?? '';
    await this.router.navigate(section ? ['/c', c.slug, section] : ['/c', c.slug]);
  }
}
