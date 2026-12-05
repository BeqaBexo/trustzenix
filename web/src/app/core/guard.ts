import { HttpClient, HttpHeaders } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable, catchError, throwError } from 'rxjs';

import { toProblem } from './api';

const API = '/api';

/** One limit as the Guard checked it (ADR-0024): what was used, this purchase, and the ceiling. */
export interface TxCheck {
  scope: 'GLOBAL' | 'INDUSTRY' | string;
  window: string;
  on_exceed: string;
  used: number;
  amount: number;
  limit: number;
  ok: boolean;
}

export interface TxLog {
  at: string;
  from: number | null;
  to: number;
  event: string;
  actor: string;
}

/** A payment transaction: 0 paid · 110 approval · 120 waiting · 313 cancelled · -1 being paid. */
export interface Tx {
  id: string;
  /** The rail that pays (tbc / mock / flitt / flitt_mock) and the bank's word for the money (held, released…). */
  rail: string;
  bank_status: string | null;
  refundable: boolean;
  request_id: number;
  request_number: string;
  line_no: number;
  candidate_id: number;
  title: string;
  source: string;
  external_ref: string;
  qty: number;
  amount_minor: string;
  currency: string;
  offer_amount_minor: string;
  offer_currency: string;
  status: number;
  reason: string | null;
  expires_at: string | null;
  settled_at: string | null;
  initiated_by: 'user' | 'agent';
  checks: TxCheck[];
  created_at: string;
  log?: TxLog[];
}

export interface TxPage {
  items: Tx[];
  total: number;
  page: number;
  per_page: number;
  counts: Record<string, number>;
}

export interface LimitUse {
  used_minor: string;
  limit_minor: string;
}

export interface Limits {
  currency: string;
  global: LimitUse;
  industries: (LimitUse & { code: string })[];
}

/** Status groups for the filter chips; -1 (being paid) is shown with "in progress". */
export const TX_GROUPS: Record<string, number[]> = {
  all: [],
  paid: [0],
  approval: [110],
  waiting: [120, -1],
  cancelled: [313],
};

/** The journal status colour the transaction status borrows (one palette for both). */
export function txTone(status: number): string {
  return status === 0 ? 'FULFILLED' : status === 313 ? 'CANCELLED' : status === 110 ? 'CANDIDATES_READY' : 'PURCHASING';
}

@Injectable({ providedIn: 'root' })
export class GuardApi {
  private readonly http = inject(HttpClient);

  private wrap<T>(o: Observable<T>): Observable<T> {
    return o.pipe(catchError((e) => throwError(() => toProblem(e))));
  }

  private idem(): { headers: HttpHeaders } {
    return { headers: new HttpHeaders({ 'Idempotency-Key': crypto.randomUUID() }) };
  }

  buy(candidateId: number) {
    return this.wrap(this.http.post<Tx>(API + '/guard/evaluate', { candidate_id: candidateId }, this.idem()));
  }

  list(params: { status?: number[]; request_id?: number; page?: number } = {}) {
    const q: Record<string, string | string[]> = {};
    if (params.status?.length) q['status'] = params.status.map(String);
    if (params.request_id) q['request_id'] = String(params.request_id);
    if (params.page) q['page'] = String(params.page);
    return this.wrap(this.http.get<TxPage>(API + '/guard/transactions', { params: q }));
  }

  get(id: string) {
    return this.wrap(this.http.get<Tx>(`${API}/guard/transactions/${id}`));
  }

  confirm(id: string) {
    return this.wrap(this.http.post<Tx>(`${API}/guard/transactions/${id}/confirm`, {}, this.idem()));
  }

  reject(id: string) {
    return this.wrap(this.http.post<Tx>(`${API}/guard/transactions/${id}/reject`, {}, this.idem()));
  }

  refund(id: string) {
    return this.wrap(this.http.post<Tx>(`${API}/guard/transactions/${id}/refund`, {}, this.idem()));
  }

  limits() {
    return this.wrap(this.http.get<Limits>(API + '/guard/limits'));
  }
}
