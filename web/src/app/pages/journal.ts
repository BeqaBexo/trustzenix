import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  computed,
  effect,
  inject,
  signal,
  ViewEncapsulation,
} from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { firstValueFrom } from 'rxjs';

import { CompanyPath, CompanyState } from '../core/company';
import { ContentTexts, DbTextPipe } from '../core/content';
import { I18n, TPipe } from '../core/i18n';
import { JournalApi, JournalContent, JrGroup, JrRequest, JrStatusView } from '../core/journal';
import { Problem } from '../core/models';
import { Icon } from '../ui/icon';
import { Pager, slicePage } from '../ui/pager';

/**
 * The journal (Journal spec §5.3 screen 1): every request of the company, what state it is in and what happens
 * to it now. Search, status groups with counts, pages instead of scrolling; a row opens its detail; phones get
 * cards. Texts, status views, groups and tunables come from the database (GET /journal/content, ADR-0026);
 * the list refreshes itself while the agent works.
 */
@Component({
  styleUrl: './journal.css',
  encapsulation: ViewEncapsulation.None, // prefixed classes, shared with child markup
  selector: 'tt-journal',
  imports: [FormsModule, RouterLink, TPipe, DbTextPipe, Icon, Pager, CompanyPath],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './journal.html',
})
export class JournalPage {
  private readonly api = inject(JournalApi);
  private readonly company = inject(CompanyState);
  private readonly route = inject(ActivatedRoute);
  protected readonly i18n = inject(I18n);
  protected readonly text = inject(ContentTexts);
  protected readonly content = signal<JournalContent | null>(null);
  protected readonly rows = signal<JrRequest[]>([]);
  protected readonly loaded = signal(false);
  protected readonly error = signal<Problem | null>(null);
  protected readonly q = signal('');
  /** `?group=attention` opens the list on one status group (links from the home screen). */
  protected readonly group = signal(this.route.snapshot.queryParamMap.get('group') ?? 'all');
  protected readonly page = signal(1);
  protected readonly now = signal(Date.now());
  private timer: ReturnType<typeof setTimeout> | undefined;

  protected readonly groups = computed(() => this.content()?.groups ?? []);
  protected readonly size = computed(() => this.content()?.settings['page_size'] ?? 0);
  private readonly views = computed(
    () => new Map((this.content()?.statuses ?? []).map((s) => [s.code, s] as const)),
  );
  /** The chosen group; an unknown one (an old link) falls back to the first group, "all". */
  private readonly current = computed<JrGroup | undefined>(
    () => this.groups().find((g) => g.code === this.group()) ?? this.groups()[0],
  );
  protected readonly live = computed(() => this.rows().some((r) => this.view(r.status)?.live));

  protected readonly filtered = computed(() => {
    const statuses = this.current()?.statuses ?? [];
    const q = this.q().trim().toLowerCase();
    return this.rows().filter(
      (r) =>
        (!statuses.length || statuses.includes(r.status)) &&
        (!q || r.title.toLowerCase().includes(q) || r.number.toLowerCase().includes(q)),
    );
  });
  protected readonly shown = computed(() =>
    slicePage(this.filtered(), this.page(), this.size() || 1),
  );

  constructor() {
    inject(DestroyRef).onDestroy(() => clearTimeout(this.timer));
    effect(() => {
      if (this.company.slug()) void this.load();
    });
  }

  private async load(): Promise<void> {
    clearTimeout(this.timer);
    try {
      if (!this.content()) {
        const content = await firstValueFrom(this.api.content());
        this.text.merge(content.texts);
        this.content.set(content);
      }
      this.rows.set((await firstValueFrom(this.api.list())).items);
      this.now.set(Date.now());
      this.error.set(null);
    } catch (e) {
      this.error.set(e as Problem);
    } finally {
      this.loaded.set(true);
    }
    const seconds = this.content()?.settings['refresh_seconds'] ?? 0;
    if (seconds > 0) this.timer = setTimeout(() => void this.load(), seconds * 1000);
  }

  protected pick(code: string): void {
    this.group.set(code);
    this.page.set(1);
  }

  protected clear(): void {
    this.q.set('');
    this.pick(this.groups()[0]?.code ?? 'all');
  }

  protected isOn(g: JrGroup): boolean {
    return this.current()?.code === g.code;
  }

  protected count(g: JrGroup): number {
    return g.statuses.length
      ? this.rows().filter((r) => g.statuses.includes(r.status)).length
      : this.rows().length;
  }

  protected view(code: string): JrStatusView | undefined {
    return this.views().get(code);
  }

  protected ago(ts: string): string {
    const min = Math.floor((this.now() - Date.parse(ts)) / 60000);
    if (min < 1) return this.text.t('jl.ago.now');
    if (min < 60) return this.text.t('jl.ago.min', { n: min });
    if (min < 1440) return this.text.t('jl.ago.hour', { n: Math.floor(min / 60) });
    return new Date(ts).toLocaleDateString(this.i18n.lang() === 'ka' ? 'ka-GE' : 'en-GB', {
      day: '2-digit',
      month: '2-digit',
    });
  }
}
