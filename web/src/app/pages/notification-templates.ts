import { ChangeDetectionStrategy, Component, OnInit, computed, inject, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { ContentTexts, DbTextPipe } from '../core/content';
import { Problem } from '../core/models';
import { NotifyTemplate, NotifyTemplates, SettingsApi } from '../core/settings';
import { Icon } from '../ui/icon';

type Lang = 'ka' | 'en';

/**
 * Message templates (ADR-0028 amendment): every notification event has its own SMS / e-mail text in the
 * database. A company may reword it (ka + en). The server checks the text — only the default's fields,
 * `{link}` kept, no typed links, a length cap — asks for the second factor and writes the audit log.
 * Errors come back as codes with their own database texts and are shown under the field.
 */
@Component({
  selector: 'tt-notification-templates',
  imports: [DbTextPipe, Icon],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="panel" aria-labelledby="tp-h">
      <h2 id="tp-h" class="sr-only">{{ 'st.tpl.title' | dt }}</h2>
      <p class="nr-note"><tt-icon name="info" [size]="14" />{{ 'st.tpl.lead' | dt }}</p>
      @if (failed()) {
        <p class="panel-b text-[13px] text-danger" role="alert">{{ 'st.err.load' | dt }}</p>
      }
      <ul>
        @for (t of items(); track t.code) {
          <li class="tp-row">
            <div class="flex min-w-0 items-center gap-2">
              <span class="truncate font-semibold text-ink">{{ text.pick(t.label) }}</span>
              <span class="tp-badge" [class.tp-badge-on]="t.custom">{{ (t.custom ? 'st.tpl.custom' : 'st.tpl.default') | dt }}</span>
              @if (open() !== t.code) {
                <button type="button" class="btn-ghost ml-auto shrink-0" (click)="edit(t)">
                  <tt-icon name="edit" [size]="14" />{{ 'st.tpl.edit' | dt }}
                </button>
              }
            </div>
            @if (open() === t.code) {
              <div class="tp-editor">
                @for (lang of langs; track lang) {
                  <label class="tp-field">
                    <span class="flex items-center justify-between text-[12px] font-semibold text-muted">
                      {{ ('st.tpl.' + lang) | dt }}
                      <span [class.text-danger]="draft()[lang].length > max()">{{ 'st.tpl.count' | dt: { n: draft()[lang].length, max: max() } }}</span>
                    </span>
                    <textarea
                      class="input tp-text"
                      rows="3"
                      [id]="'tp-' + t.code + '-' + lang"
                      [value]="draft()[lang]"
                      [attr.aria-invalid]="!!errors()[lang]"
                      (input)="type(lang, $any($event.target).value)"
                      (focus)="focus.set(lang)"
                    ></textarea>
                    @if (errors()[lang]; as err) {
                      <span class="text-[12px] text-danger" role="alert">{{ err | dt }}</span>
                    }
                  </label>
                }
                <div class="flex flex-wrap items-center gap-1.5 text-[12px] text-muted">
                  <span>{{ 'st.tpl.fields' | dt }}</span>
                  @for (f of t.placeholders; track f) {
                    <button type="button" class="tp-field-chip" [class.tp-field-req]="t.required.includes(f)" (click)="insert(t, f)" [attr.title]="t.required.includes(f) ? ('st.tpl.required' | dt) : null">
                      {{ '{' + f + '}' }}
                    </button>
                  }
                </div>
                <p class="flex items-start gap-1.5 text-[12px] text-muted"><tt-icon name="shield" [size]="13" class="mt-0.5 shrink-0" />{{ 'st.tpl.rules' | dt }}</p>
                @if (general(); as g) { <p class="text-[12px] text-danger" role="alert">{{ g | dt }}</p> }
                <div class="flex flex-wrap items-center gap-2">
                  <button type="button" class="btn-dark" [disabled]="busy()" (click)="save(t)">{{ 'st.tpl.save' | dt }}</button>
                  <button type="button" class="btn-ghost" [disabled]="busy()" (click)="close()">{{ 'st.tpl.cancel' | dt }}</button>
                  @if (t.custom) {
                    <button type="button" class="btn-ghost text-danger sm:ml-auto" [disabled]="busy()" (click)="reset(t)">
                      <tt-icon name="refresh" [size]="14" />{{ 'st.tpl.reset' | dt }}
                    </button>
                  }
                </div>
              </div>
            } @else {
              <p class="tp-preview">{{ text.pick(t.text) }}</p>
            }
          </li>
        }
      </ul>
      @if (saved()) { <p class="panel-f text-[12.5px] text-ok" role="status">{{ 'st.tpl.saved' | dt }}</p> }
    </section>
  `,
})
export class NotificationTemplatesPage implements OnInit {
  private readonly api = inject(SettingsApi);
  protected readonly text = inject(ContentTexts);
  protected readonly langs: Lang[] = ['ka', 'en'];
  protected readonly data = signal<NotifyTemplates | null>(null);
  protected readonly items = computed(() => this.data()?.items ?? []);
  protected readonly max = computed(() => this.data()?.max_len ?? 480);
  protected readonly open = signal<string | null>(null);
  protected readonly draft = signal<Record<Lang, string>>({ ka: '', en: '' });
  protected readonly focus = signal<Lang>('ka');
  protected readonly errors = signal<Partial<Record<Lang, string>>>({});
  protected readonly general = signal<string | null>(null);
  protected readonly busy = signal(false);
  protected readonly failed = signal(false);
  protected readonly saved = signal(false);

  async ngOnInit(): Promise<void> {
    try {
      this.data.set(await firstValueFrom(this.api.templates()));
    } catch {
      this.failed.set(true);
    }
  }

  protected edit(t: NotifyTemplate): void {
    this.open.set(t.code);
    this.draft.set({ ka: t.text['ka'] ?? '', en: t.text['en'] ?? '' });
    this.errors.set({});
    this.general.set(null);
    this.saved.set(false);
  }

  protected close(): void {
    this.open.set(null);
  }

  protected type(lang: Lang, value: string): void {
    this.draft.update((d) => ({ ...d, [lang]: value }));
    this.errors.update(({ [lang]: _, ...rest }) => rest);
  }

  /** Puts `{field}` at the cursor of the text box last focused. */
  protected insert(t: NotifyTemplate, field: string): void {
    const lang = this.focus();
    const box = document.getElementById(`tp-${t.code}-${lang}`) as HTMLTextAreaElement | null;
    const value = this.draft()[lang];
    const at = box?.selectionStart ?? value.length;
    const token = `{${field}}`;
    this.type(lang, value.slice(0, at) + token + value.slice(box?.selectionEnd ?? at));
    queueMicrotask(() => box?.focus());
  }

  protected async save(t: NotifyTemplate): Promise<void> {
    await this.run(() => this.api.saveTemplate(t.code, this.draft()));
  }

  protected async reset(t: NotifyTemplate): Promise<void> {
    await this.run(() => this.api.resetTemplate(t.code));
  }

  private async run(call: () => ReturnType<SettingsApi['templates']>): Promise<void> {
    this.busy.set(true);
    this.errors.set({});
    this.general.set(null);
    try {
      this.data.set(await firstValueFrom(call()));
      this.open.set(null);
      this.saved.set(true);
    } catch (err) {
      const p = err as Problem & { field?: Lang };
      const key = `st.err.${p.code}`;
      const shown = this.text.t(key) ? key : 'st.err.save';
      if (p.field === 'ka' || p.field === 'en') this.errors.set({ [p.field]: shown });
      else this.general.set(shown);
    } finally {
      this.busy.set(false);
    }
  }
}
