import { HttpClient } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';

import type { Bilingual } from './content';
import type { StageDef } from './pipeline';

/** The home screen's read model (GET /home): one call, no business logic on the client. */
export interface HomeTx {
  id: string;
  request_id: number;
  title: string;
  status: number;
  reason: string | null;
  amount_minor: string;
  currency: string;
  expires_at: string | null;
  initiated_by: string;
  updated_at: string;
}

export interface HomeLimit {
  used_minor: string;
  limit_minor: string;
}

export interface HomeEvent {
  ts: string;
  actor: 'user' | 'agent' | 'system';
  type: string;
  text_key: string;
  data: Record<string, unknown>;
  request: { id: number; number: string; title: string };
}

export interface HomeView {
  company: {
    name: Record<string, string>;
    industry: Record<string, string> | null;
    currency: string;
  };
  agent: {
    stopped: boolean;
    auto_buy: boolean;
    sources_on: number;
    live_connected: number;
    live_total: number;
    source_errors: Record<string, string>[];
  };
  limits: { currency: string; global: HomeLimit; industries: (HomeLimit & { code: string })[] };
  requests: {
    open: number;
    candidates_ready: number;
    watching: number;
    searching: number;
    fulfilled: number;
  };
  payments: {
    approvals: HomeTx[];
    approvals_total: number;
    waiting_limit: number;
    paid_24h: number;
    paid_24h_minor: string;
    stopped_24h: number;
    latest: HomeTx | null;
  };
  recent: HomeEvent[];
}

/** The screen's content and tunables from the database (GET /home/content, ADR-0026); loaded once per visit. */
export interface HomeContent {
  texts: Record<string, Bilingual>;
  pipeline: StageDef[];
  settings: Record<string, number>;
}

@Injectable({ providedIn: 'root' })
export class HomeApi {
  private readonly http = inject(HttpClient);

  load(): Observable<HomeView> {
    return this.http.get<HomeView>('/api/home');
  }

  content(): Observable<HomeContent> {
    return this.http.get<HomeContent>('/api/home/content');
  }
}

/** Share of a limit used, 0–100 (string money, integer arithmetic only; a missing limit counts as 0 %). */
export function usedPct(l: HomeLimit): number {
  const limit = BigInt(l.limit_minor || '0');
  if (limit <= 0n) return 0;
  const pct = (BigInt(l.used_minor || '0') * 100n) / limit;
  return Number(pct > 100n ? 100n : pct);
}

/** "137400" → "1 374 ₾" (whole units when there are no cents). Display only. */
export function money(minor: string, currency: string): string {
  const value = BigInt(minor || '0');
  const whole = (value / 100n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ' ');
  const cents = value % 100n;
  const text = cents ? `${whole}.${cents.toString().padStart(2, '0')}` : whole;
  return currency === 'GEL' ? `${text} ₾` : currency === 'USD' ? `$${text}` : `${text} ${currency}`;
}
