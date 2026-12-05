import { HttpClient } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, computed, effect, inject, input, model, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Observable, firstValueFrom } from 'rxjs';

import { I18n, TPipe } from '../core/i18n';
import { Problem } from '../core/models';
import { Icon } from './icon';
import { Sheet } from './sheet';

export interface SourceField {
  key: string;
  type: 'text' | 'secret' | 'choice';
  required: boolean;
  environments: string[];
  options: string[];
  value: string | null;
  last4: string | null;
}
export interface SourceConnection {
  environment: string;
  environments: string[];
  test_environments: string[];
  status: 'connected' | 'error' | null;
  last_ok_at: string | null;
  last_error: string | null;
  docs_url: string;
  fields: SourceField[];
}
export interface Source {
  code: string;
  name: Record<string, string>;
  kind: string;
  base_url: string | null;
  auth: string;
  live: boolean;
  enabled: boolean;
  /** The company added it itself (configuration, ADR-0028 §A) and may remove it. */
  own?: boolean;
  /** A keyless catalogue that works without a connect step. */
  auto?: boolean;
  connection?: SourceConnection;
}

/**
 * Connect a live source (ADR-0025): pick the environment (test first), fill its settings and keys. Keys are
 * write-only: an empty key field keeps the saved one, the screen only ever shows its last 4 characters. The
 * server checks the connection before it saves anything; saving asks for the second factor.
 */
@Component({
  selector: 'tt-source-connect',
  imports: [FormsModule, TPipe, Icon, Sheet],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (source(); as src) {
      @if (src.connection; as conn) {
        <tt-sheet [heading]="src.name[i18n.lang()]" icon="server" [(open)]="open">
          <form novalidate autocomplete="off" (ngSubmit)="save()" class="grid gap-4">
            <div class="ed-row">
              <span class="ed-label">{{ 'src.environment' | t }}</span>
              <div class="jr-groups" role="radiogroup" [attr.aria-label]="'src.environment' | t">
                @for (e of conn.environments; track e) {
                  <button type="button" role="radio" class="jr-group" [class.jr-group-on]="env() === e" [attr.aria-checked]="env() === e" (click)="env.set(e)">
                    {{ ('src.env.' + e) | t }}
                    @if (conn.test_environments.includes(e)) { <span class="src-test">{{ 'src.testTag' | t }}</span> }
                  </button>
                }
              </div>
              <p class="ed-hint">{{ (conn.test_environments.includes(env()) ? 'src.envTestHint' : 'src.envLiveHint') | t }}</p>
            </div>

            @for (f of shownFields(); track f.key) {
              <div class="ed-row">
                <label class="ed-label" [attr.for]="'src-' + f.key">{{ ('src.f.' + f.key) | t }}@if (!f.required) { <span class="text-muted"> · {{ 'src.optional' | t }}</span> }</label>
                @switch (f.type) {
                  @case ('choice') {
                    <select [id]="'src-' + f.key" class="input" [name]="f.key" [(ngModel)]="draft[f.key]">
                      @for (o of f.options; track o) { <option [value]="o">{{ o }}</option> }
                    </select>
                  }
                  @case ('secret') {
                    <input
                      [id]="'src-' + f.key"
                      class="input font-mono"
                      type="password"
                      autocomplete="new-password"
                      spellcheck="false"
                      [name]="f.key"
                      [placeholder]="f.last4 ? ('src.keptKey' | t: { last4: f.last4 }) : ''"
                      [(ngModel)]="draft[f.key]"
                    />
                    @if (f.last4) { <p class="ed-hint">{{ 'src.keepHint' | t }}</p> }
                  }
                  @default {
                    <input [id]="'src-' + f.key" class="input" spellcheck="false" [name]="f.key" [placeholder]="('src.ph.' + f.key) | t" [(ngModel)]="draft[f.key]" />
                  }
                }
              </div>
            } @empty {
              <p class="src-note"><tt-icon name="check" [size]="15" />{{ 'src.noKeys' | t }}</p>
            }

            <p class="src-note"><tt-icon name="lock" [size]="15" />{{ 'src.secureNote' | t }}</p>
            @if (conn.docs_url) {
              <a class="text-[13px] font-semibold text-gold-dark underline-offset-2 hover:underline" [href]="conn.docs_url" target="_blank" rel="noopener noreferrer">{{ 'src.docs' | t }} ↗</a>
            }
            @if (error(); as e) {
              <div class="login-alert" role="alert"><tt-icon name="alert" [size]="16" /><span>{{ e | t }}</span></div>
            }
            <div class="flex flex-col-reverse gap-2 border-t border-line pt-4 sm:flex-row sm:items-center">
              @if (conn.status) {
                <button type="button" class="btn-ghost text-danger sm:mr-auto" [disabled]="busy()" (click)="disconnect()">{{ 'src.disconnect' | t }}</button>
              }
              <button type="button" class="btn-ghost sm:ml-auto" (click)="open.set(false)">{{ 'common.cancel' | t }}</button>
              <button type="submit" class="btn-dark" [disabled]="busy()">{{ (busy() ? 'src.checking' : 'src.saveCheck') | t }}</button>
            </div>
          </form>
        </tt-sheet>
      }
    }
  `,
})
export class SourceConnect {
  protected readonly i18n = inject(I18n);
  private readonly http = inject(HttpClient);
  readonly open = model(false);
  readonly source = input<Source | null>(null);
  readonly changed = output<{ adapters: Source[] }>();
  protected readonly env = signal('');
  protected readonly busy = signal(false);
  protected readonly error = signal<string | null>(null);
  protected draft: Record<string, string> = {};
  protected readonly shownFields = computed(() =>
    (this.source()?.connection?.fields ?? []).filter((f) => !f.environments.length || f.environments.includes(this.env())),
  );

  constructor() {
    effect(() => {
      if (this.open()) this.reset();
    });
  }

  private reset(): void {
    const conn = this.source()?.connection;
    this.env.set(conn?.environment ?? '');
    this.draft = Object.fromEntries((conn?.fields ?? []).map((f) => [f.key, f.type === 'secret' ? '' : (f.value ?? (f.options[0] ?? ''))]));
    this.error.set(null);
  }

  async save(): Promise<void> {
    const keys = new Set(this.shownFields().map((f) => f.key));
    const values = Object.fromEntries(Object.entries(this.draft).filter(([k, v]) => keys.has(k) && v.trim()));
    const code = this.source()?.code;
    if (!code) return;
    await this.call(this.http.put<{ adapters: Source[] }>(`/api/agent/adapters/${code}/connection`, { environment: this.env(), values }));
  }

  async disconnect(): Promise<void> {
    const code = this.source()?.code;
    if (code) await this.call(this.http.delete<{ adapters: Source[] }>(`/api/agent/adapters/${code}/connection`));
  }

  private async call(request: Observable<{ adapters: Source[] }>): Promise<void> {
    this.busy.set(true);
    this.error.set(null);
    try {
      this.changed.emit(await firstValueFrom(request));
      this.open.set(false);
    } catch (e) {
      const code = (e as Problem).code ?? '';
      this.error.set(this.i18n.has('src.err.' + code) ? 'src.err.' + code : 'common.error');
    } finally {
      this.busy.set(false);
    }
  }
}
