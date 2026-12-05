import { ChangeDetectionStrategy, Component, effect, input, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';

import { TPipe } from '../core/i18n';
import { CompanyChoices, CompanyForm } from '../core/models';
import { idCode, required } from '../core/validate';
import { FieldError } from './field-error';

export const EMPTY_COMPANY: CompanyForm = {
  id_code: '',
  name: '',
  legal_form: 'llc',
  legal_address: '',
  job_title: 'director',
  industry: 'horeca',
  size_band: '1-10',
  representative: false,
};

/**
 * The company questions (KYB, ADR-0021 §5), used by onboarding and by "add a company". The choices come from the
 * server; the server checks every answer again.
 */
@Component({
  selector: 'tt-company-form',
  imports: [FormsModule, TPipe, FieldError],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <form novalidate (ngSubmit)="submit()">
      <label class="login-label" for="lf">{{ 'ob.legalForm' | t }}</label>
      <select id="lf" class="input login-input" name="lf" required [(ngModel)]="form.legal_form">
        @for (f of choices().legal_forms; track f) { <option [value]="f">{{ 'ob.lf.' + f | t }}</option> }
      </select>
      <label class="login-label mt-4" for="idc">{{ (form.legal_form === 'ie' ? 'ob.personalNo' : 'ob.idCode') | t }}</label>
      <input id="idc" class="input login-input mono" name="idc" inputmode="numeric" [maxlength]="form.legal_form === 'ie' ? 11 : 9" [(ngModel)]="form.id_code" [attr.aria-invalid]="!!show('idc')" [attr.aria-describedby]="show('idc') ? 'idc-err' : null" (blur)="touch('idc')" />
      <tt-field-error for="idc-err" [error]="show('idc')" />
      <label class="login-label mt-4" for="cn">{{ 'ob.companyName' | t }}</label>
      <input id="cn" class="input login-input" name="cn" maxlength="120" autocomplete="organization" [(ngModel)]="form.name" [attr.aria-invalid]="!!show('cn')" [attr.aria-describedby]="show('cn') ? 'cn-err' : null" (blur)="touch('cn')" />
      <tt-field-error for="cn-err" [error]="show('cn')" />
      <label class="login-label mt-4" for="addr">{{ 'ob.address' | t }}</label>
      <input id="addr" class="input login-input" name="addr" maxlength="200" [(ngModel)]="form.legal_address" [attr.aria-invalid]="!!show('addr')" [attr.aria-describedby]="show('addr') ? 'addr-err' : null" (blur)="touch('addr')" />
      <tt-field-error for="addr-err" [error]="show('addr')" />
      <div class="mt-4 grid gap-4 sm:grid-cols-2">
        <div>
          <label class="login-label" for="jt">{{ 'ob.jobTitle' | t }}</label>
          <select id="jt" class="input login-input" name="jt" required [(ngModel)]="form.job_title">
            @for (j of choices().job_titles; track j) { <option [value]="j">{{ 'ob.job.' + j | t }}</option> }
          </select>
        </div>
        <div>
          <label class="login-label" for="sz">{{ 'ob.size' | t }}</label>
          <select id="sz" class="input login-input" name="sz" required [(ngModel)]="form.size_band">
            @for (z of choices().size_bands; track z) { <option [value]="z">{{ z }}</option> }
          </select>
        </div>
      </div>
      <label class="login-label mt-4" for="ind">{{ 'ob.industry' | t }}</label>
      <select id="ind" class="input login-input" name="ind" required [(ngModel)]="form.industry">
        @for (i of choices().industries; track i) { <option [value]="i">{{ 'ob.ind.' + i | t }}</option> }
      </select>
      <label class="ob-check mt-5">
        <input id="rep" type="checkbox" class="mt-0.5 size-4 accent-gold" name="rep" [(ngModel)]="form.representative" />
        <span>{{ 'ob.representative' | t }}</span>
      </label>
      <tt-field-error for="rep-err" [error]="show('rep')" />
      <p class="mt-3 text-[12.5px] text-muted">{{ 'ob.verifyNote' | t }}</p>
      <ng-content />
      <button type="submit" class="btn-dark login-btn mt-6 w-full" [disabled]="busy()">{{ submitLabel() | t }}</button>
    </form>
  `,
})
export class CompanyFormFields {
  readonly initial = input<CompanyForm>(EMPTY_COMPANY);
  readonly choices = input.required<CompanyChoices>();
  readonly busy = input(false);
  readonly submitLabel = input('ob.next');
  readonly submitted = output<CompanyForm>();
  protected form: CompanyForm = { ...EMPTY_COMPANY };

  constructor() {
    effect(() => {
      this.form = { ...this.initial() };
    });
  }

  private readonly touched = signal<ReadonlySet<string>>(new Set());

  protected show(field: string): string | null {
    return this.touched().has(field) ? this.check(field) : null;
  }

  protected touch(...fields: string[]): void {
    this.touched.set(new Set([...this.touched(), ...fields]));
  }

  private check(field: string): string | null {
    const f = this.form;
    switch (field) {
      case 'idc':
        return idCode(f.legal_form)(f.id_code);
      case 'cn':
        return required('val.companyName')(f.name);
      case 'addr':
        return required('val.address')(f.legal_address);
      case 'rep':
        return f.representative ? null : 'val.representative';
      default:
        return null;
    }
  }

  /** Every message shows on submit; the first wrong field gets focus; nothing is sent until all are right. */
  protected submit(): void {
    const fields = ['idc', 'cn', 'addr', 'rep'];
    this.touch(...fields);
    const wrong = fields.find((x) => this.check(x) !== null);
    if (wrong) {
      document.getElementById(wrong)?.focus();
      return;
    }
    this.submitted.emit(this.normalised());
  }

  protected normalised(): CompanyForm {
    return { ...this.form, id_code: this.form.id_code.trim(), name: this.form.name.trim(), legal_address: this.form.legal_address.trim() };
  }
}
