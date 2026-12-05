import { HttpErrorResponse, HttpInterceptorFn, HttpRequest } from '@angular/common/http';
import { Injectable, inject, signal } from '@angular/core';
import { catchError, from, switchMap, throwError } from 'rxjs';

/** What GET /auth/me says (ADR-0015). The CSRF token lives only in memory, never in storage. */
export interface Me {
  authenticated: boolean;
  /** mfa (only the second step) | onboarding (only onboarding) | full — ADR-0021 §2 */
  stage: 'mfa' | 'onboarding' | 'full' | null;
  mfa_pending?: boolean;
  demo_mode: boolean;
  demo_account?: boolean;
  access_code_required?: boolean;
  payment_provider: string;
  google_login?: boolean;
  google_simulated?: boolean;
  csrf_token?: string | null;
  step_up_fresh?: boolean;
  user?: MeUser | null;
}

export interface MeCompany {
  slug: string;
  name: string;
  name_ka: string;
  kind: 'company' | 'individual';
  verified: boolean;
  is_demo: boolean;
  expires_at: string | null;
  current: boolean;
  profile?: string | null;
  website?: string | null;
}

/** GET /companies/{slug}: the organization page (members only). */
export interface Organization extends Omit<MeCompany, 'profile'> {
  profile: IndustryProfileView | null;
  legal_form: string | null;
  id_code: string | null;
  legal_address: string | null;
  industry: string | null;
  size_band: string | null;
  base_currency: string;
  timezone: string;
  plan: string;
  status: string;
  created_at: string;
  members: number;
}

export interface IndustryProfileView {
  code: string;
  name_ka: string;
  name_en: string;
  lifecycle: string;
}

export interface MeUser {
  email: string;
  first_name: string | null;
  last_name: string | null;
  lang: string;
  is_demo: boolean;
  has_password: boolean;
  totp: boolean;
  password_changed_at: string | null;
  company: MeCompany | null;
  companies: MeCompany[];
}

export type StepUpMethod = 'totp' | 'password';

interface PendingStepUp {
  method: StepUpMethod;
  resolve: (ok: boolean) => void;
}

@Injectable({ providedIn: 'root' })
export class AuthState {
  readonly me = signal<Me | null>(null);
  readonly csrf = signal<string | null>(null);
  /** An open step-up request; the dialog in the shell renders it. */
  readonly stepUp = signal<PendingStepUp | null>(null);
  /** Set by the app (Api.me) so the interceptor can refresh the CSRF token after a rotation. */
  reload: () => Promise<void> = async () => undefined;

  set(me: Me): void {
    this.me.set(me);
    this.csrf.set(me.csrf_token ?? null);
  }

  askStepUp(method: StepUpMethod): Promise<boolean> {
    this.stepUp()?.resolve(false);
    return new Promise((resolve) => this.stepUp.set({ method, resolve }));
  }

  closeStepUp(ok: boolean): void {
    const p = this.stepUp();
    this.stepUp.set(null);
    p?.resolve(ok);
  }
}

const UNSAFE = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

function withCsrf(req: HttpRequest<unknown>, token: string | null): HttpRequest<unknown> {
  const headers: Record<string, string> = { 'X-Requested-With': 'trustzenix' };
  if (token && UNSAFE.has(req.method)) headers['X-CSRF-Token'] = token;
  return req.clone({ withCredentials: true, setHeaders: headers });
}

/** Same-origin session cookie + the session's synchronizer token on every unsafe call. */
export const csrfInterceptor: HttpInterceptorFn = (req, next) => {
  if (!req.url.startsWith('/api')) return next(req);
  return next(withCsrf(req, inject(AuthState).csrf()));
};

/** 403 step_up_required → ask for the code, then retry the request once with the rotated CSRF token. */
export const stepUpInterceptor: HttpInterceptorFn = (req, next) => {
  const auth = inject(AuthState);
  if (!req.url.startsWith('/api') || req.url.endsWith('/auth/step-up')) return next(req);
  return next(req).pipe(
    catchError((err: unknown) => {
      const body = err instanceof HttpErrorResponse ? (err.error as { code?: string; method?: StepUpMethod } | null) : null;
      if (!(err instanceof HttpErrorResponse) || err.status !== 403 || body?.code !== 'step_up_required') return throwError(() => err);
      return from(auth.askStepUp(body.method ?? 'password')).pipe(
        switchMap((ok) => (ok ? from(auth.reload()) : throwError(() => err))),
        switchMap(() => next(withCsrf(req, auth.csrf()))),
      );
    }),
  );
};
