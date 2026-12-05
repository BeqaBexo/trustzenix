import { HttpClient, HttpHeaders } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable, catchError, throwError } from 'rxjs';

import { toProblem } from './api';
import type { Bilingual } from './content';

const API = '/api';

/** One form field, described by the database (field_definitions + industry_fields + field_configs). */
export interface JrField {
  key: string;
  type: string;
  scope: 'request' | 'line';
  required: boolean;
  tri_mode: boolean;
  dictionary: string | null;
  step: number | null;
  min: string | null;
  max: string | null;
  max_length: number | null;
  default: unknown;
  label: Record<string, string>;
  hint: Record<string, string>;
  placeholder: Record<string, string>;
}

export interface JrOption {
  code: string;
  label_ka: string;
  label_en: string;
  parent_code: string | null;
}

export interface JrSchema {
  profile_code: string;
  fields: JrField[];
  options: Record<string, JrOption[]>;
}

export type JrValues = Record<string, unknown>;

export interface JrRequest {
  id: number;
  number: string;
  profile_code: string;
  title: string;
  status: string;
  next: string[];
  revision: number;
  purchase_mode: string;
  priority: number;
  need_by: string | null;
  watch_until: string | null;
  budget: string | null;
  currency: string | null;
  fields: JrValues;
  lines: JrValues[];
  line_count: number;
  created_by: string | null;
  created_at: string;
  updated_at: string;
  submitted_at: string | null;
}

export interface JrEvent {
  ts: string;
  actor_type: 'user' | 'agent' | 'system';
  actor_id: string | null;
  type: string;
  data: Record<string, unknown>;
  text_key: string;
}

export interface JrCandidate {
  id: number;
  line_no: number;
  source: string;
  external_ref: string;
  offer: { title: string; price_minor: number; currency: string; attrs: Record<string, unknown> };
  score: number;
  checks: { field: string; mark: string; value: string; expected: string }[];
  status: 'NEW' | 'SELECTED' | 'REJECTED' | 'EXCLUDED';
  reason: string | null;
  found_at: string;
  analysis: JrAnalysis | null;
}

/** A point of the analysis: a rule's code with its values (text in the database) or the model's own words. */
export type JrPoint = { code: string; p: Record<string, string> } | { text: Record<string, string> };

/** The agent's advice on a candidate (ADR-0028 §B): advice only — the rules, the limits and the Guard decide. */
export interface JrAnalysis {
  mode: 'rules' | 'llm';
  model: string | null;
  recommendation: 'BUY' | 'WAIT' | 'SKIP';
  value_score: number;
  confidence: number;
  summary: JrPoint;
  pros: JrPoint[];
  cons: JrPoint[];
  risks: JrPoint[];
  at: string;
}

/** Server refusals: { request: {field: code}, lines: {"1": {field: code}} }. */
export type JrErrors = {
  request?: Record<string, string>;
  lines?: Record<string, Record<string, string> | string>;
};

/** How a request status reads to a person (ADR-0026, table request_status_views). */
export interface JrStatusView {
  code: string;
  tone: 'muted' | 'gold' | 'info' | 'ok' | 'closed';
  live: boolean;
  name: Bilingual;
  hint: Bilingual;
}

/** A filter chip of the list; an empty status list holds every request (table journal_groups). */
export interface JrGroup {
  code: string;
  tone: string | null;
  name: Bilingual;
  statuses: string[];
}

/** The journal list's content and tunables from the database (GET /journal/content), loaded once per visit. */
export interface JournalContent {
  texts: Record<string, Bilingual>;
  statuses: JrStatusView[];
  groups: JrGroup[];
  settings: Record<string, number>;
}

@Injectable({ providedIn: 'root' })
export class JournalApi {
  private readonly http = inject(HttpClient);

  private wrap<T>(o: Observable<T>): Observable<T> {
    return o.pipe(catchError((e) => throwError(() => toProblem(e))));
  }

  schema() {
    return this.wrap(this.http.get<JrSchema>(API + '/journal/schema'));
  }
  content() {
    return this.wrap(this.http.get<JournalContent>(API + '/journal/content'));
  }
  list(q = '') {
    return this.wrap(
      this.http.get<{ items: JrRequest[] }>(API + '/journal', { params: q ? { q } : {} }),
    );
  }
  get(id: number) {
    return this.wrap(this.http.get<JrRequest>(`${API}/requests/${id}`));
  }
  events(id: number) {
    return this.wrap(this.http.get<{ items: JrEvent[] }>(`${API}/requests/${id}/events`));
  }
  create(fields: JrValues, lines: JrValues[]) {
    return this.wrap(this.http.post<JrRequest>(API + '/requests', { fields, lines }));
  }
  update(id: number, fields: JrValues, lines: JrValues[]) {
    return this.wrap(this.http.patch<JrRequest>(`${API}/requests/${id}`, { fields, lines }));
  }
  submit(id: number) {
    const headers = new HttpHeaders({ 'Idempotency-Key': crypto.randomUUID() });
    return this.wrap(this.http.post<JrRequest>(`${API}/requests/${id}/submit`, {}, { headers }));
  }
  candidates(id: number) {
    return this.wrap(this.http.get<{ items: JrCandidate[] }>(`${API}/requests/${id}/candidates`));
  }
  select(candidateId: number) {
    return this.wrap(this.http.post<JrCandidate>(`${API}/candidates/${candidateId}/select`, {}));
  }
  reject(candidateId: number, reason: string) {
    return this.wrap(
      this.http.post<JrCandidate>(`${API}/candidates/${candidateId}/reject`, { reason }),
    );
  }
  cancel(id: number, reason: string) {
    return this.wrap(this.http.post<JrRequest>(`${API}/requests/${id}/cancel`, { reason }));
  }
}

/** The label of a dictionary code in the current language (labels live in the database). */
export function optionLabel(
  schema: JrSchema | null,
  kind: string | null,
  code: string,
  lang: string,
): string {
  const o = schema?.options[kind ?? '']?.find((x) => x.code === code);
  return o ? (lang === 'ka' ? o.label_ka : o.label_en) : code;
}

/** Whether a value counts as filled (for "required" and the summary). */
export function filled(v: unknown): boolean {
  if (v === null || v === undefined || v === '') return false;
  if (Array.isArray(v)) return v.length > 0;
  if (typeof v === 'object')
    return Object.values(v as object).some((x) => x !== null && x !== undefined && x !== '');
  return true;
}
