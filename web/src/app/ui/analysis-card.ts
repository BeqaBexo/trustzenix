import { ChangeDetectionStrategy, Component, computed, inject, input } from '@angular/core';

import { ContentTexts, DbTextPipe } from '../core/content';
import { JrAnalysis, JrPoint } from '../core/journal';

/**
 * The agent's advice on one candidate (ADR-0028 §B): recommendation, value score, why, and its pros, cons and
 * risks. Rule points are codes with values whose words live in the database; the model's points are its own
 * bilingual words, shown as plain text (never HTML). It says plainly that it is advice, and which mode made it.
 */
@Component({
  selector: 'tt-analysis-card',
  imports: [DbTextPipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @let a = analysis();
    <div class="an-card" [attr.data-rec]="a.recommendation">
      <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span class="an-rec">{{ ('an.rec.' + a.recommendation) | dt }}</span>
        <span class="text-[12px] text-muted">{{ 'an.score' | dt }} <b class="tabular-nums text-ink">{{ a.value_score }}</b>/100</span>
        <span class="text-[12px] text-muted">· {{ 'an.confidence' | dt }} <b class="tabular-nums text-ink">{{ a.confidence }}</b>%</span>
        <span class="an-mode ml-auto">{{ (a.mode === 'llm' ? 'an.mode.llm' : 'an.mode.rules') | dt: { model: a.model ?? '' } }}</span>
      </div>
      <p class="mt-1 text-[13px] text-ink">{{ say(a.summary) }}</p>
      @if (lines().length) {
        <ul class="mt-1 grid gap-0.5 text-[12.5px]">
          @for (l of lines(); track $index) {
            <li class="an-pt" [attr.data-kind]="l.kind"><span aria-hidden="true">{{ l.mark }}</span><span class="sr-only">{{ ('an.' + l.kind) | dt }}:</span> {{ l.text }}</li>
          }
        </ul>
      }
      <p class="mt-1 text-[11.5px] text-muted">{{ 'an.note' | dt }}</p>
    </div>
  `,
})
export class AnalysisCard {
  private readonly text = inject(ContentTexts);
  readonly analysis = input.required<JrAnalysis>();

  /** Pros, cons and risks as one short list, at most three of each. */
  protected readonly lines = computed(() => {
    const a = this.analysis();
    const kinds = [
      ['pros', '✓', a.pros],
      ['cons', '–', a.cons],
      ['risks', '!', a.risks],
    ] as const;
    return kinds.flatMap(([kind, mark, pts]) => pts.slice(0, 3).map((p) => ({ kind, mark, text: this.say(p) })));
  });

  protected say(p: JrPoint): string {
    return 'code' in p ? this.text.t('an.' + p.code, p.p) : this.text.pick(p.text);
  }
}
