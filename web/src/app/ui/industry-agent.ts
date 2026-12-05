import { HttpClient } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, computed, effect, inject, input, linkedSignal, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { CompanyState } from '../core/company';
import { I18n, TPipe } from '../core/i18n';
import { IndustryField } from '../core/models';
import { Icon } from './icon';
import { IndustryEditor } from './industry-editor';
import { SourceAdd } from './source-add';
import { Source, SourceConnect } from './source-connect';

interface AgentConf {
  version: number;
  fields: IndustryField[];
  adapters: Source[];
}

const SECTIONS = ['sources', 'intensity', 'ranking', 'behaviour', 'approval'] as const;
export type AgentSection = (typeof SECTIONS)[number];
type Section = AgentSection;

/**
 * How the AI agent works for this company (ADR-0023 item 6): where it searches (sources it may use), how often
 * and how much, how it ranks, how it behaves and when it may buy on its own. Live APIs are connected here with
 * write-only keys (ADR-0025). Every setting is a database row;
 * the agent reads them on each run. Saving a change asks for the second factor.
 */
@Component({
  selector: 'tt-industry-agent',
  imports: [TPipe, Icon, IndustryEditor, SourceConnect, SourceAdd],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="jr-groups" role="tablist" [class.hidden]="sections().length < 2">
        @for (s of sections(); track s) {
          <button type="button" role="tab" class="jr-group" [class.jr-group-on]="section() === s" [attr.aria-selected]="section() === s" (click)="section.set(s)">{{ ('ag.sec.' + s) | t }}</button>
        }
      </div>
      @if (conf(); as c) { <span class="ind-meta">{{ 'ag.version' | t: { v: c.version } }}</span> }
    </div>
    <p class="mt-3 text-[13.5px] text-muted">{{ ('ag.lead.' + section()) | t }}</p>

    @if (conf(); as c) {
      @if (section() === 'sources') {
        <div class="mt-4 flex items-center justify-between gap-3">
          <h2 class="src-h">{{ 'src.liveTitle' | t }}</h2>
          <button type="button" class="src-btn" (click)="addOpen.set(true)"><tt-icon name="server" [size]="13" />{{ 'src.add.open' | t }}</button>
        </div>
        <ul class="mt-2 grid gap-2.5 md:grid-cols-2">
          @for (a of live(); track a.code) {
            <li class="ag-source items-start" [class.src-off]="!a.enabled">
              <span class="ag-kind" aria-hidden="true"><tt-icon name="server" [size]="16" /></span>
              <span class="min-w-0 flex-1">
                <span class="flex flex-wrap items-center gap-x-2 gap-y-1">
                  <span class="truncate font-semibold text-ink">{{ a.name[i18n.lang()] }}</span>
                  <span class="badge" [attr.data-tone]="tone(a)">{{ statusKey(a) | t }}</span>
                  @if (a.own) { <span class="badge">{{ 'src.own' | t }}</span> }
                </span>
                <span class="block truncate text-[12.5px] text-muted">
                  @if (a.connection?.status) { {{ ('src.env.' + a.connection?.environment) | t }} · }{{ a.base_url }}
                </span>
                @if (a.connection?.last_error; as err) {
                  <span class="mt-1 block text-[12.5px] text-danger">{{ errKey(err) | t }}</span>
                } @else if (a.connection?.last_ok_at; as ok) {
                  <span class="mt-1 block text-[12.5px] text-muted">{{ 'src.lastOk' | t: { at: when(ok) } }}</span>
                }
                <span class="mt-2 flex flex-wrap gap-2">
                  @if (a.own) {
                    <button type="button" class="src-btn text-danger" [disabled]="testing() === a.code" (click)="remove(a)"><tt-icon name="x" [size]="13" />{{ 'src.add.remove' | t }}</button>
                  }
                  @if (!a.auto) {
                  <button type="button" class="src-btn" (click)="connect(a)"><tt-icon [name]="a.connection?.status ? 'edit' : 'key'" [size]="13" />{{ (a.connection?.status ? 'src.settings' : 'src.connect') | t }}</button>
                  }
                  @if (a.connection?.status) {
                    <button type="button" class="src-btn" [disabled]="testing() === a.code" (click)="test(a)"><tt-icon name="refresh" [size]="13" />{{ (testing() === a.code ? 'src.checking' : 'src.test') | t }}</button>
                  }
                </span>
              </span>
              @if (a.auto || a.connection?.status === 'connected') {
                <label class="switch mt-1"><input type="checkbox" [checked]="a.enabled" (change)="toggle(a)" [attr.aria-label]="a.name[i18n.lang()]" /><i></i></label>
              }
            </li>
          }
        </ul>
        <h2 class="src-h mt-5">{{ 'src.demoTitle' | t }}</h2>
        <ul class="mt-2 grid gap-2.5 md:grid-cols-2">
          @for (a of demo(); track a.code) {
            <li class="ag-source" [class.src-off]="!a.enabled">
              <span class="ag-kind" aria-hidden="true"><tt-icon [name]="a.kind === 'api' ? 'server' : a.kind === 'feed' ? 'table' : 'globe'" [size]="16" /></span>
              <span class="min-w-0 flex-1">
                <span class="block truncate font-semibold text-ink">{{ a.name[i18n.lang()] }}</span>
                <span class="block truncate text-[12.5px] text-muted">{{ ('ag.kind.' + a.kind) | t }} · {{ 'src.demoData' | t }}</span>
              </span>
              <label class="switch"><input type="checkbox" [checked]="a.enabled" (change)="toggle(a)" [attr.aria-label]="a.name[i18n.lang()]" /><i></i></label>
            </li>
          }
        </ul>
        @if (notice(); as n) { <p class="mt-3 text-[13px] text-danger" role="alert">{{ n | t }}</p> }
        <tt-source-connect [source]="picked()" [(open)]="connectOpen" (changed)="applied($event)" />
        <tt-source-add [(open)]="addOpen" (added)="applied($event)" />
      } @else {
        <section class="ind-card mt-3">
          <header class="ind-card-h">
            <h2 class="ind-h">{{ ('ag.sec.' + section()) | t }}</h2>
            <button type="button" class="ind-edit !mr-0" (click)="editOpen.set(true)"><tt-icon name="edit" [size]="14" />{{ 'ind.edit' | t }}</button>
          </header>
          <dl class="kv">
            @for (f of sectionFields(); track f.key) {
              <div>
                <dt>{{ f.label?.[i18n.lang()] }}<span class="block text-[12px] text-muted/80">{{ f.hint?.[i18n.lang()] }}</span></dt>
                <dd class="inline-flex items-center justify-end gap-1.5">
                  @if (f.locked) { <tt-icon name="lock" [size]="13" class="text-muted" [attr.aria-label]="'ind.locked' | t" /> }
                  {{ shown(f) }}
                </dd>
              </div>
            }
          </dl>
        </section>
        <tt-industry-editor [title]="'ag.sec.' + section()" [fields]="sectionFields()" endpoint="/api/agent/settings" [(open)]="editOpen" (saved)="reload()" />
      }
    }
  `,
})
export class IndustryAgent {
  private readonly http = inject(HttpClient);
  private readonly company = inject(CompanyState);
  protected readonly i18n = inject(I18n);
  /** Which parts to show: all on the Industry page; the settings hub splits sources from the agent's behaviour. */
  readonly sections = input<readonly Section[]>(SECTIONS);
  protected readonly section = linkedSignal<Section>(() => this.sections()[0] ?? 'sources');
  protected readonly conf = signal<AgentConf | null>(null);
  protected readonly editOpen = signal(false);
  protected readonly sectionFields = computed(() => this.conf()?.fields.filter((f) => f.section === this.section()) ?? []);
  protected readonly live = computed(() => this.conf()?.adapters.filter((a) => a.live) ?? []);
  protected readonly demo = computed(() => this.conf()?.adapters.filter((a) => !a.live) ?? []);
  protected readonly picked = signal<Source | null>(null);
  protected readonly connectOpen = signal(false);
  protected readonly addOpen = signal(false);
  protected readonly testing = signal<string | null>(null);
  protected readonly notice = signal<string | null>(null);

  constructor() {
    effect(() => {
      if (this.company.slug()) void this.reload();
    });
  }

  async reload(): Promise<void> {
    this.conf.set(await firstValueFrom(this.http.get<AgentConf>('/api/agent/settings')));
  }

  protected async toggle(a: Source): Promise<void> {
    this.notice.set(null);
    try {
      this.conf.set(await firstValueFrom(this.http.put<AgentConf>(`/api/agent/adapters/${a.code}`, { enabled: !a.enabled })));
    } catch {
      this.notice.set('common.error');
      await this.reload(); // the switch shows what is saved, never a wish
    }
  }

  protected connect(a: Source): void {
    this.picked.set(a);
    this.connectOpen.set(true);
  }

  protected applied(view: { adapters: Source[] }): void {
    const now = this.conf();
    if (now) this.conf.set({ ...now, adapters: view.adapters });
  }

  /** Removes a source the company added itself; its offers close (the server checks it is the company's). */
  protected async remove(a: Source): Promise<void> {
    if (!confirm(this.i18n.t('src.add.removeConfirm', { name: a.name[this.i18n.lang()] ?? a.code }))) return;
    this.testing.set(a.code);
    this.notice.set(null);
    try {
      this.applied(await firstValueFrom(this.http.delete<{ adapters: Source[] }>(`/api/agent/adapters/${a.code}`)));
    } catch {
      this.notice.set('common.error');
    } finally {
      this.testing.set(null);
    }
  }

  /** "Test connection": the server asks the source with the saved keys; the card shows the outcome. */
  protected async test(a: Source): Promise<void> {
    this.testing.set(a.code);
    this.notice.set(null);
    try {
      this.conf.set(await firstValueFrom(this.http.post<AgentConf>(`/api/agent/adapters/${a.code}/test`, {})));
    } catch {
      this.notice.set('common.error');
    } finally {
      this.testing.set(null);
    }
  }

  protected statusKey(a: Source): string {
    if (a.auto) return a.enabled ? 'src.st.on' : 'src.st.paused';
    const status = a.connection?.status;
    if (status === 'connected') return a.enabled ? 'src.st.on' : 'src.st.paused';
    return status === 'error' ? 'src.st.error' : 'src.st.none';
  }

  protected tone(a: Source): string | null {
    if (a.auto) return a.enabled ? 'ok' : 'warn';
    const status = a.connection?.status;
    if (status === 'error') return 'danger';
    if (status === 'connected') return a.enabled ? 'ok' : 'warn';
    return null;
  }

  protected errKey(code: string): string {
    return this.i18n.has('src.err.source_' + code) ? 'src.err.source_' + code : 'common.error';
  }

  protected when(iso: string): string {
    return new Date(iso).toLocaleString(this.i18n.lang() === 'ka' ? 'ka-GE' : 'en-GB', { dateStyle: 'short', timeStyle: 'short' });
  }

  protected shown(f: IndustryField): string {
    const v = f.value;
    if (typeof v === 'boolean') return this.i18n.t(v ? 'ind.on' : 'ind.off');
    if (f.type === 'label') return this.i18n.t('ag.opt.' + String(v));
    if (f.type === 'money') return `${(Number(v) / 100).toLocaleString('en-US').replace(/,/g, ' ')} ₾`;
    if (f.unit === '%') return `${v}%`;
    if (f.unit === 'min') return this.i18n.t('ind.minutes', { n: String(v) });
    return String(v);
  }
}
