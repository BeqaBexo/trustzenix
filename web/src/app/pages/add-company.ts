import { ChangeDetectionStrategy, Component, OnInit, inject, signal } from '@angular/core';
import { Router } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from '../core/api';
import { I18n, TPipe } from '../core/i18n';
import { CompanyChoices, CompanyForm, Problem } from '../core/models';
import { Session } from '../core/session';
import { CompanyFormFields } from '../ui/company-form';

/** One more company for the same person (ADR-0020 §3): the KYB questions, then the app opens inside it. */
@Component({
  selector: 'tt-add-company',
  imports: [TPipe, CompanyFormFields],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="mx-auto w-full max-w-xl">
      <h1 class="font-display text-[28px] leading-tight font-semibold tracking-[-0.01em] text-ink sm:text-[34px]">{{ 'co.addTitle' | t }}</h1>
      <p class="mt-2 text-[15px] text-muted">{{ 'co.addLead' | t }}</p>
      <div class="card mt-6 p-5 sm:p-7">
        @if (choices(); as ch) {
          <tt-company-form [choices]="ch" [busy]="busy()" submitLabel="co.create" (submitted)="create($event)">
            @if (error(); as e) { <p class="mt-3 text-[13px] text-danger" role="alert">{{ problem(e) }}</p> }
          </tt-company-form>
        } @else if (error(); as e) {
          <p class="text-[13px] text-danger" role="alert">{{ problem(e) }}</p>
        }
      </div>
    </section>
  `,
})
export class AddCompanyPage implements OnInit {
  private readonly api = inject(Api);
  private readonly session = inject(Session);
  private readonly router = inject(Router);
  private readonly i18n = inject(I18n);
  protected readonly choices = signal<CompanyChoices | null>(null);
  protected readonly busy = signal(false);
  protected readonly error = signal<Problem | null>(null);

  async ngOnInit(): Promise<void> {
    try {
      this.choices.set((await firstValueFrom(this.api.companies())).choices);
    } catch (e) {
      this.error.set(e as Problem);
    }
  }

  protected problem(e: Problem): string {
    const key = 'auth.err.' + e.code;
    return this.i18n.has(key) ? this.i18n.t(key) : this.i18n.t('auth.err.generic');
  }

  async create(form: CompanyForm): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    try {
      const r = await firstValueFrom(this.api.addCompany(form));
      await this.session.loadMe();
      await this.router.navigate(['/c', r.company.slug]);
    } catch (e) {
      this.error.set(e as Problem);
    } finally {
      this.busy.set(false);
    }
  }
}
