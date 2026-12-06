import { ChangeDetectionStrategy, Component, ElementRef, inject, signal, viewChild, ViewEncapsulation } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';

import { Api, toProblem } from '../core/api';
import { I18n, TPipe } from '../core/i18n';
import { AssistantSource } from '../core/models';
import { Icon } from './icon';
import { Wordmark } from './wordmark';
import { CompanyPath } from '../core/company';

interface Msg {
  from: 'me' | 'bot';
  text: string;
  sources?: AssistantSource[];
  error?: boolean;
}

/**
 * ZenixBot (ADR-0009): the read-only assistant, bottom-right on every screen. It explains the product and
 * reports live facts with sources; it has no way to pay, approve or change anything.
 */
@Component({
  styleUrl: './zenix-bot.css',
  encapsulation: ViewEncapsulation.None, // prefixed classes, shared with child markup
  selector: 'tt-zenix-bot',
  imports: [CompanyPath, FormsModule, RouterLink, TPipe, Icon, Wordmark],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    class: 'no-print',
    '(document:pointerdown)': 'closeOnOutside($event)',
    '(document:keydown.escape)': 'open.set(false)',
  },
  template: `
    @if (open()) {
      <section
        class="zbot-panel fixed inset-x-2 bottom-[4.75rem] z-40 flex max-h-[min(620px,calc(100dvh-7rem))] flex-col overflow-hidden rounded-[26px] sm:inset-x-auto sm:right-6 sm:bottom-24 sm:w-[390px]"
        role="dialog"
        aria-labelledby="zbot-title"
      >
        <header class="zbot-head relative flex items-center gap-3 overflow-hidden px-4 py-3.5 text-white">
          <span class="zbot-mark size-11" [class.zbot-mark-busy]="busy()"><tt-icon name="shield" [size]="20" [fill]="true" /><i class="zbot-spark"><tt-icon name="spark" [size]="11" [fill]="true" /></i></span>
          <div class="relative min-w-0 flex-1">
            <h2 id="zbot-title" class="flex items-baseline gap-2"><tt-wordmark class="text-[17px]" /><span class="zbot-tag">AI</span></h2>
            <p class="flex items-center gap-1.5 truncate text-[12px] text-white/65"><span class="zbot-online"></span>{{ busy() ? ('bot.thinking' | t) : ('bot.subtitle' | t) }}</p>
          </div>
          <button type="button" class="grid size-9 place-items-center rounded-full text-white/70 hover:bg-white/10 hover:text-white" (click)="open.set(false)" [attr.aria-label]="'bot.close' | t">
            <tt-icon name="x" [size]="18" />
          </button>
        </header>

        <div #scroller class="flex-1 space-y-3 overflow-y-auto bg-paper/60 px-4 py-4" aria-live="polite">
          <div class="zbot-row"><span class="zbot-mark size-7"><tt-icon name="shield" [size]="13" [fill]="true" /></span><div class="zbot-msg zbot-bot">{{ 'bot.hello' | t }}</div></div>
          @for (m of messages(); track $index) {
            <div class="zbot-row" [class.zbot-row-me]="m.from === 'me'">
            @if (m.from === 'bot') { <span class="zbot-mark size-7"><tt-icon name="shield" [size]="13" [fill]="true" /></span> }
            <div class="zbot-msg" [class.zbot-me]="m.from === 'me'" [class.zbot-bot]="m.from === 'bot'" [class.zbot-err]="m.error">
              {{ m.text }}
              @if (m.sources?.length) {
                <div class="mt-2 flex flex-wrap gap-1.5">
                  @for (s of m.sources; track s.id) {
                    <a class="zbot-src" [routerLink]="s.route | cpath" (click)="open.set(false)">{{ s.id === 'live' ? ('bot.live' | t) : s.source }}</a>
                  }
                </div>
              }
            </div>
            </div>
          }
          @if (busy()) {
            <div class="zbot-row"><span class="zbot-mark size-7"><tt-icon name="shield" [size]="13" [fill]="true" /></span><div class="zbot-msg zbot-bot"><span class="zbot-typing"><i></i><i></i><i></i></span></div></div>
          }
        </div>

        @if (!messages().length) {
          <div class="flex flex-wrap gap-1.5 border-t border-line bg-white px-4 pt-3">
            @for (q of suggestions; track q) {
              <button type="button" class="zbot-chip" (click)="ask(q)">{{ q | t }}</button>
            }
          </div>
        }
        <form class="flex items-center gap-2 bg-white p-3" (ngSubmit)="send(draft())">
          <input
            class="input !min-h-11 flex-1"
            name="q"
            maxlength="500"
            autocomplete="off"
            [ngModel]="draft()"
            (ngModelChange)="draft.set($event)"
            [placeholder]="'bot.placeholder' | t"
            [attr.aria-label]="'bot.placeholder' | t"
          />
          <button type="submit" class="btn-gold !min-h-11 !px-3.5" [disabled]="busy() || !draft().trim()" [attr.aria-label]="'bot.send' | t">
            <tt-icon name="send" [size]="18" />
          </button>
        </form>
        <p class="bg-white px-4 pb-3 text-[11px] text-muted">{{ 'bot.disclaimer' | t }}</p>
      </section>
    }

    <button
      type="button"
      class="zbot-fab fixed right-4 bottom-[5.25rem] z-40 grid size-14 place-items-center rounded-full sm:right-6 sm:bottom-6 sm:size-16"
      [class.max-sm:hidden]="open()"
      [attr.aria-expanded]="open()"
      [attr.aria-label]="'bot.open' | t"
      (click)="open.set(!open())"
    >
      @if (open()) {
        <tt-icon name="x" [size]="22" />
      } @else {
        <span class="zbot-mark size-11 sm:size-12"><tt-icon name="shield" [size]="22" [fill]="true" /><i class="zbot-spark"><tt-icon name="spark" [size]="12" [fill]="true" /></i></span>
      }
    </button>
  `,
})
export class ZenixBot {
  private readonly api = inject(Api);
  private readonly i18n = inject(I18n);
  private readonly host = inject(ElementRef<HTMLElement>);
  private readonly scroller = viewChild<ElementRef<HTMLElement>>('scroller');

  protected readonly open = signal(false);
  protected readonly busy = signal(false);
  protected readonly draft = signal('');
  protected readonly messages = signal<Msg[]>([]);
  protected readonly suggestions = ['bot.q.how', 'bot.q.budget', 'bot.q.last', 'bot.q.safe'];

  /** Click or tap anywhere outside the panel (and its button) closes it; Esc does too. */
  protected closeOnOutside(e: PointerEvent): void {
    if (this.open() && !this.host.nativeElement.contains(e.target as Node)) this.open.set(false);
  }

  protected ask(key: string): void {
    this.send(this.i18n.t(key));
  }

  protected send(text: string): void {
    const question = text.trim().slice(0, 500);
    if (!question || this.busy()) return;
    this.messages.update((m) => [...m, { from: 'me', text: question }]);
    this.draft.set('');
    this.busy.set(true);
    this.scrollDown();
    this.api.ask(question, this.i18n.lang()).subscribe({
      next: (a) => this.reply({ from: 'bot', text: a.answer, sources: a.sources }),
      error: (e: unknown) => {
        const p = toProblem(e);
        const key = p.status === 429 ? 'bot.rateLimited' : 'bot.error';
        this.reply({ from: 'bot', text: this.i18n.t(key), error: true });
      },
    });
  }

  private reply(m: Msg): void {
    this.messages.update((all) => [...all, m]);
    this.busy.set(false);
    this.scrollDown();
  }

  private scrollDown(): void {
    queueMicrotask(() => {
      const el = this.scroller()?.nativeElement;
      if (el) el.scrollTop = el.scrollHeight;
    });
  }
}
