import { HttpClient, HttpParams } from '@angular/common/http';
import { Injectable, inject, signal } from '@angular/core';
import { Observable, catchError, firstValueFrom, throwError } from 'rxjs';

import { API, toProblem } from './api';
import { Bilingual, ContentTexts } from './content';

/** One entry of the settings hub's side menu (ADR-0027), from the database. */
export interface SettingsSection {
  code: string;
  part: 'company' | 'notify';
  icon: string;
  path: string;
  name: Bilingual;
  desc: Bilingual;
}

export interface SettingsContent {
  texts: Record<string, Bilingual>;
  sections: SettingsSection[];
  /** Comma lists from the database: plan_limits, log_channels, log_statuses, log_ok_statuses, log_bad_statuses. */
  lists: Record<string, string[]>;
}

export type RuleChannel = 'sms' | 'email' | 'telegram';

export interface NotifyRule {
  enabled: boolean;
  channels: RuleChannel[];
  min_amount_minor: number | null;
  min_amount: string | null;
  custom: boolean;
}

/** One event on the rules screen: when it is sent, by which channels it may go, the rule now in force. */
export interface NotifyEvent {
  code: string;
  group: string;
  label: Bilingual;
  desc: Bilingual;
  channels: RuleChannel[];
  urgent: boolean;
  amount_based: boolean;
  rule: NotifyRule;
  recipients: Record<string, number>;
}

export interface NotifyRules {
  groups: { code: string; name: Bilingual }[];
  events: NotifyEvent[];
}

export interface NotifyLogItem {
  id: number;
  at: string;
  event: string;
  event_label: Bilingual | null;
  channel: string;
  to: string | null;
  status: 'sent' | 'queued' | 'failed' | 'delivered';
  preview: string | null;
  error: string | null;
  attempts: number;
  sent_at: string | null;
}

export interface NotifyLog {
  page: number;
  size: number;
  total: number;
  days: number;
  filters: { channels: string[]; statuses: string[] };
  items: NotifyLogItem[];
}

/** One message's text (ADR-0028 amendment): the platform default and the company's own wording, ka + en. */
export interface NotifyTemplate {
  code: string;
  group: string | null;
  label: Bilingual;
  default: Bilingual;
  text: Bilingual;
  custom: boolean;
  placeholders: string[];
  required: string[];
  updated_at: string | null;
}

export interface NotifyTemplates {
  items: NotifyTemplate[];
  max_len: number;
}

export interface LogFilter {
  channel?: string;
  status?: string;
  event?: string;
  page?: number;
}

/** The settings hub's data: its menu and texts (loaded once per visit), notification rules and the log. */
@Injectable({ providedIn: 'root' })
export class SettingsApi {
  private readonly http = inject(HttpClient);
  private readonly texts = inject(ContentTexts);
  /** The hub's menu; null until loaded, so screens can wait for it. */
  readonly content = signal<SettingsContent | null>(null);

  private wrap<T>(o: Observable<T>): Observable<T> {
    return o.pipe(catchError((e) => throwError(() => toProblem(e))));
  }

  /** Loads the menu and texts once; later calls reuse them. */
  async load(): Promise<SettingsContent> {
    const have = this.content();
    if (have) return have;
    const c = await firstValueFrom(this.wrap(this.http.get<SettingsContent>(API + '/settings/content')));
    this.texts.merge(c.texts);
    this.content.set(c);
    return c;
  }

  rules() {
    return this.wrap(this.http.get<NotifyRules>(API + '/settings/notifications/rules'));
  }
  saveRule(event: string, rule: { enabled: boolean; channels: RuleChannel[]; min_amount: string | null }) {
    return this.wrap(
      this.http.put<NotifyRules>(`${API}/settings/notifications/rules/${encodeURIComponent(event)}`, rule),
    );
  }
  templates() {
    return this.wrap(this.http.get<NotifyTemplates>(API + '/settings/notifications/templates'));
  }
  saveTemplate(code: string, text: Bilingual) {
    return this.wrap(
      this.http.put<NotifyTemplates>(`${API}/settings/notifications/templates/${encodeURIComponent(code)}`, text),
    );
  }
  resetTemplate(code: string) {
    return this.wrap(
      this.http.delete<NotifyTemplates>(`${API}/settings/notifications/templates/${encodeURIComponent(code)}`),
    );
  }
  log(f: LogFilter = {}) {
    let params = new HttpParams();
    for (const [k, v] of Object.entries(f)) if (v !== undefined && v !== '') params = params.set(k, String(v));
    return this.wrap(this.http.get<NotifyLog>(API + '/notifications/log', { params }));
  }
}
