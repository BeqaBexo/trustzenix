import { ChangeDetectionStrategy, Component, inject, input, OnInit, signal } from '@angular/core';
import { Router, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { I18n, TPipe } from '../core/i18n';
import { Problem } from '../core/models';
import { Icon } from '../ui/icon';
import { CompanyPath } from '../core/company';

/** /a/:code — the SMS link (spec §13.3). It only opens the approval card; a button press still approves. */
@Component({
  selector: 'tt-approval-link',
  imports: [CompanyPath, RouterLink, TPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <main class="grid min-h-dvh place-items-center bg-graphite px-4">
      <section class="card w-full max-w-sm p-6 text-center">
        <span class="mx-auto grid size-12 place-items-center rounded-2xl bg-gradient-to-b from-gold-light to-gold-dark text-graphite">
          <tt-icon name="shield" [size]="24" [fill]="true" />
        </span>
        @if (error(); as e) {
          <h1 class="mt-4 font-display text-[20px] font-bold">{{ 'link.invalidTitle' | t }}</h1>
          <p class="mt-2 text-[14px] text-muted" role="alert">
            {{ i18n.has('reason.' + e.code) ? ('reason.' + e.code | t) : ('common.error' | t) }}
          </p>
          <a [routerLink]="'/purchase' | cpath" class="btn-gold mt-5 inline-flex w-full justify-center">{{ 'link.toApp' | t }}</a>
        } @else {
          <p class="mt-4 text-[15px] text-muted" role="status">{{ 'link.opening' | t }}</p>
        }
      </section>
    </main>
  `,
})
export class ApprovalLinkPage implements OnInit {
  protected readonly i18n = inject(I18n);
  private readonly api = inject(Api);
  private readonly router = inject(Router);
  readonly code = input.required<string>();
  protected readonly error = signal<Problem | null>(null);

  async ngOnInit(): Promise<void> {
    try {
      const { approval_id } = await firstValueFrom(this.api.openLink(this.code()));
      await this.router.navigate(['/approve', approval_id], { replaceUrl: true });
    } catch (e) {
      this.error.set(e as Problem);
    }
  }
}
