import { ChangeDetectionStrategy, Component, OnInit, computed, inject, signal, ViewEncapsulation } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { NavigationEnd, Router, RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { filter, map } from 'rxjs';

import { CompanyPath } from '../core/company';
import { ContentTexts, DbTextPipe } from '../core/content';
import { SettingsApi, SettingsSection } from '../core/settings';
import { Icon } from '../ui/icon';

/**
 * The settings hub (ADR-0027): one place for limits, the agent, sources, payment methods, the company and every
 * notification setting. The side menu comes from the database; each section is its own child route and reuses
 * the screen that already does that job. A section without its own page header gets one from the menu row.
 */
@Component({
  styleUrl: './settings-hub.css',
  encapsulation: ViewEncapsulation.None, // prefixed classes, shared with child markup
  selector: 'tt-settings-hub',
  imports: [RouterOutlet, RouterLink, RouterLinkActive, CompanyPath, DbTextPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (failed()) {
      <div class="callout" data-tone="danger" role="alert"><tt-icon name="alert" [size]="17" />{{ 'st.err.load' | dt }}</div>
    } @else if (api.content(); as c) {
      <div class="st-hub">
        <!-- Phone and tablet: one switcher showing where you are; the full list opens below it. -->
        <div class="st-switch lg:hidden" (keydown.escape)="menuOpen.set(false)">
          <button type="button" class="st-switch-btn" [attr.aria-expanded]="menuOpen()" aria-controls="st-menu" (click)="menuOpen.set(!menuOpen())">
            <span class="st-card-icon" aria-hidden="true"><tt-icon [name]="current()?.icon ?? 'sliders'" [size]="17" /></span>
            <span class="min-w-0 flex-1 text-left">
              <span class="block text-[11px] font-bold tracking-wide text-muted uppercase">{{ 'st.title' | dt }}</span>
              <span class="block truncate text-[15px] font-semibold text-ink">{{ current() ? text.pick(current()!.name) : '' }}</span>
            </span>
            <tt-icon name="chevron" [size]="16" class="st-switch-chev" [class.st-switch-open]="menuOpen()" />
          </button>
          @if (menuOpen()) {
            <button type="button" class="st-scrim" tabindex="-1" aria-hidden="true" (click)="menuOpen.set(false)"></button>
            <nav id="st-menu" class="st-menu" [attr.aria-label]="'st.menu.label' | dt">
              @for (part of parts(); track part.code) {
                <p class="st-nav-part !block">{{ ('st.menu.' + part.code) | dt }}</p>
                <ul>
                  @for (s of part.items; track s.code) {
                    <li>
                      <a class="st-menu-item" [routerLink]="link(s) | cpath" routerLinkActive="st-menu-on" [routerLinkActiveOptions]="{ exact: !s.path }" (click)="menuOpen.set(false)">
                        <span class="st-card-icon" aria-hidden="true"><tt-icon [name]="s.icon" [size]="16" /></span>
                        <span class="min-w-0 flex-1">
                          <span class="block font-semibold text-ink">{{ text.pick(s.name) }}</span>
                          <span class="block truncate text-[12.5px] text-muted">{{ text.pick(s.desc) }}</span>
                        </span>
                        <tt-icon name="check" [size]="16" class="st-menu-check" />
                      </a>
                    </li>
                  }
                </ul>
              }
            </nav>
          }
        </div>

        <nav class="st-nav max-lg:hidden" [attr.aria-label]="'st.menu.label' | dt">
          <p class="st-nav-title">{{ 'st.title' | dt }}</p>
          @for (part of parts(); track part.code) {
            <p class="st-nav-part">{{ ('st.menu.' + part.code) | dt }}</p>
            <ul class="st-nav-list">
              @for (s of part.items; track s.code) {
                <li>
                  <a class="st-nav-item" [routerLink]="link(s) | cpath" routerLinkActive="st-nav-on" [routerLinkActiveOptions]="{ exact: !s.path }" [attr.title]="text.pick(s.desc)">
                    <tt-icon [name]="s.icon" [size]="16" />
                    <span class="truncate">{{ text.pick(s.name) }}</span>
                  </a>
                </li>
              }
            </ul>
          }
        </nav>
        <div class="st-main">
          @if (current(); as s) {
            <header class="st-head">
              <h1 class="ph-title">{{ text.pick(s.name) }}</h1>
              <p class="ph-lead">{{ text.pick(s.desc) }}</p>
            </header>
          }
          <router-outlet />
        </div>
      </div>
    }
  `,
})
export class SettingsHubPage implements OnInit {
  protected readonly api = inject(SettingsApi);
  protected readonly text = inject(ContentTexts);
  private readonly router = inject(Router);
  protected readonly failed = signal(false);
  protected readonly menuOpen = signal(false);

  private readonly url = toSignal(
    this.router.events.pipe(
      filter((e): e is NavigationEnd => e instanceof NavigationEnd),
      map((e) => e.urlAfterRedirects),
    ),
    { initialValue: this.router.url },
  );

  /** The menu in its two parts, in the database's order. */
  protected readonly parts = computed(() => {
    const all = this.api.content()?.sections ?? [];
    const codes = [...new Set(all.map((s) => s.part))];
    return codes.map((code) => ({ code, items: all.filter((s) => s.part === code) }));
  });

  /** The open section: the last path segment after /settings ('' = overview). */
  protected readonly current = computed<SettingsSection | null>(() => {
    const path = this.url().split(/[?#]/)[0];
    const after = path.split('/settings')[1] ?? '';
    const seg = after.replace(/^\//, '').split('/')[0];
    return this.api.content()?.sections.find((s) => s.path === seg) ?? null;
  });

  async ngOnInit(): Promise<void> {
    try {
      await this.api.load();
    } catch {
      this.failed.set(true); // fail closed: no menu from the database, no guessed one
    }
  }

  protected link(s: SettingsSection): string[] {
    return s.path ? ['/settings', s.path] : ['/settings'];
  }
}
