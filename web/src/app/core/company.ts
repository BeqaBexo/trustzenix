import { HttpInterceptorFn } from '@angular/common/http';
import { Injectable, Pipe, PipeTransform, computed, inject, signal } from '@angular/core';
import { CanActivateFn, Router, UrlTree } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { Api } from './api';
import { AuthState, MeCompany } from './auth';
import { Session } from './session';

/**
 * The company the screen works in (ADR-0020 §3): it is part of the URL (/c/{slug}/...), so a link or a second tab
 * never acts for a different company by accident. Every API call carries it as `X-Tenant`; the server checks
 * that the person is a member of it.
 */
@Injectable({ providedIn: 'root' })
export class CompanyState {
  private readonly auth = inject(AuthState);
  readonly slug = signal<string | null>(null);
  readonly companies = computed<MeCompany[]>(() => this.auth.me()?.user?.companies ?? []);
  readonly current = computed(() => this.companies().find((c) => c.slug === this.slug()) ?? null);

  /** An app path inside the current company: '/purchase' → '/c/{slug}/purchase'. */
  link(path: string | readonly (string | number)[]): (string | number)[] {
    const parts = typeof path === 'string' ? [path] : [...path];
    const first = String(parts[0] ?? '/').replace(/^\/+/, '');
    const base = ['/c', this.slug() ?? this.auth.me()?.user?.company?.slug ?? ''];
    return first ? [...base, ...first.split('/'), ...parts.slice(1)] : [...base, ...parts.slice(1)];
  }
}

/** `[routerLink]="'/purchase' | cpath"` or `[routerLink]="['/purchase', id] | cpath"`. */
@Pipe({ name: 'cpath', pure: false })
export class CompanyPath implements PipeTransform {
  private readonly company = inject(CompanyState);

  transform(path: string | readonly (string | number)[]): (string | number)[] {
    return this.company.link(path);
  }
}

/** Every API call names the company of the URL; without one the server uses the person's last company. */
export const tenantInterceptor: HttpInterceptorFn = (req, next) => {
  const slug = inject(CompanyState).slug();
  if (!slug || !req.url.startsWith('/api') || req.url.startsWith('/api/auth/') || req.url.startsWith('/api/companies')) {
    return next(req);
  }
  return next(req.clone({ setHeaders: { 'X-Tenant': slug } }));
};

/** /c/:slug — only a company the person belongs to; remembers it as the last one used. */
export const companyGuard: CanActivateFn = async (route, state) => {
  const session = inject(Session);
  const auth = inject(AuthState);
  const company = inject(CompanyState);
  const api = inject(Api);
  const router = inject(Router);
  try {
    if (!(await session.ensureLogin())) return toEntry(router, auth, state.url);
  } catch {
    return toEntry(router, auth, state.url);
  }
  const slug = route.paramMap.get('slug') ?? '';
  const mine = auth.me()?.user?.companies ?? [];
  if (!mine.some((c) => c.slug === slug)) {
    const current = auth.me()?.user?.company?.slug ?? mine[0]?.slug;
    return current ? router.createUrlTree(['/c', current]) : router.createUrlTree(['/login']);
  }
  if (company.slug() !== slug) {
    company.slug.set(slug);
    if (auth.me()?.user?.company?.slug !== slug) {
      await firstValueFrom(api.switchCompany(slug)).catch(() => undefined);
      await session.loadMe();
    }
    await session.refresh().catch(() => undefined);
  }
  return true;
};

/** Old and short links (/purchase, /approve/…, /) open inside the person's current company. */
export const toCurrentCompany: CanActivateFn = async (_route, state) => {
  const session = inject(Session);
  const auth = inject(AuthState);
  const router = inject(Router);
  try {
    if (!(await session.ensureLogin())) return toEntry(router, auth, state.url);
  } catch {
    return toEntry(router, auth, state.url);
  }
  const slug = auth.me()?.user?.company?.slug ?? auth.me()?.user?.companies?.[0]?.slug;
  if (!slug) return router.createUrlTree(['/login']);
  return router.parseUrl(`/c/${slug}${state.url === '/' ? '' : state.url}`);
};

function toEntry(router: Router, auth: AuthState, url: string): UrlTree {
  if (auth.me()?.stage === 'onboarding') return router.createUrlTree(['/onboarding']);
  return router.createUrlTree(['/login'], { queryParams: { next: url } });
}
