import { ChangeDetectionStrategy, Component, computed, inject, input, ViewEncapsulation } from '@angular/core';

import { ContentTexts, DbTextPipe } from '../core/content';
import { PipelineTx, StageDef, StageState, currentStage, pipelineOf } from '../core/pipeline';
import { AgentMascot, MascotMood } from './agent-mascot';
import { Icon } from './icon';

/**
 * The trust pipeline (home screen): every purchase walks the same steps (from the database, ADR-0026), each says
 * who acts and what it guarantees. Idle it explains the product; with a purchase it lights up from the latest Guard transaction, and
 * the step that stopped it turns red. "The AI proposes, code decides", made visible.
 */
@Component({
  styleUrl: './trust-pipeline.css',
  encapsulation: ViewEncapsulation.None, // prefixed classes, shared with child markup
  selector: 'tt-trust-pipeline',
  imports: [DbTextPipe, Icon, AgentMascot],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="tp relative" aria-labelledby="pipeline-title">
      <p id="pipeline-title" class="sr-only">
        {{ (tx() ? 'pipeline.live.' + mood() : 'pipeline.title') | dt }}
      </p>
      <div class="tp-shapes" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i><i></i></div>

      <!-- Tablet and desktop: the agent in the middle, the six guarded steps around it, joined by circuit traces -->
      <div class="tp-stage relative hidden md:block">
        <svg class="tp-traces" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          @for (s of stages(); track s.code; let i = $index) {
            <path
              [attr.d]="traces[i]"
              class="tp-trace"
              [attr.data-state]="linkState(s.code)"
              vector-effect="non-scaling-stroke"
            />
          }
        </svg>

        <div class="tp-hub" [attr.data-mood]="mood()">
          <span class="tp-ring"></span><span class="tp-ring tp-ring-2"></span>
          <tt-agent-mascot [mood]="mood()" [size]="78" />
        </div>
        <p class="tp-caption" aria-hidden="true">
          {{ (tx() ? 'pipeline.live.' + mood() : 'pipeline.motto') | dt }}
        </p>

        <ol>
          @for (s of stages(); track s.code; let i = $index) {
            <li class="tp-card" [class]="'tp-pos-' + i" [attr.data-state]="state()[s.code]">
              <span class="tp-num">{{ i + 1 }}</span>
              <span class="tp-icon"><tt-icon [name]="nodeIcon(s)" [size]="16" /></span>
              <span class="min-w-0 flex-1">
                <span class="flex items-center gap-1.5">
                  <span class="tp-label">{{ text.pick(s.name) }}</span>
                  <span class="pipeline-actor" [attr.data-actor]="s.actor">{{
                    'pipeline.actor.' + s.actor | dt
                  }}</span>
                </span>
                <span class="tp-desc">{{ text.pick(s.desc) }}</span>
              </span>
              <span class="sr-only">{{ 'pipeline.state.' + state()[s.code] | dt }}</span>
            </li>
          }
        </ol>
      </div>

      <!-- Phone: the agent, six dots and the current step in words -->
      <div class="relative flex items-center gap-3 md:hidden">
        <div class="tp-hub tp-hub-sm" [attr.data-mood]="mood()">
          <tt-agent-mascot [mood]="mood()" [size]="48" />
        </div>
        <div class="min-w-0 flex-1">
          <ol class="flex items-center justify-between" [attr.aria-label]="'pipeline.eyebrow' | dt">
            @for (s of stages(); track s.code; let i = $index) {
              <li
                class="pipeline-step relative flex flex-1 justify-center"
                [attr.data-state]="state()[s.code]"
              >
                @if (i > 0) {
                  <span
                    class="pipeline-link pipeline-link-dot"
                    [attr.data-state]="linkState(s.code)"
                    aria-hidden="true"
                  ></span>
                }
                <span class="pipeline-node pipeline-dot"></span>
                <span class="sr-only"
                  >{{ text.pick(s.name) }}: {{ 'pipeline.state.' + state()[s.code] | dt }}</span
                >
              </li>
            }
          </ol>
          <p class="mt-2 text-[12.5px] leading-snug text-muted">
            @if (current(); as cur) {
              {{ 'pipeline.stepOf' | dt: { n: cur.index + 1, total: stages().length } }} ·
              <b class="text-ink">{{ text.pick(cur.stage.name) }}</b> —
              {{ 'pipeline.state.' + state()[cur.stage.code] | dt }}
            } @else {
              {{ 'pipeline.motto' | dt }}
            }
          </p>
        </div>
      </div>
    </section>
  `,
})
export class TrustPipeline {
  readonly tx = input<PipelineTx | null>(null);
  readonly stages = input.required<StageDef[]>();
  protected readonly text = inject(ContentTexts);
  /** Circuit traces (viewBox 0–100, stretched) for the six card slots: 1–3 left, 4–6 right, all into the hub. */
  protected readonly traces = [
    'M38.5 17H41V44H44',
    'M38.5 50H44',
    'M38.5 83H41V56H44',
    'M61.5 17H59V44H56',
    'M61.5 50H56',
    'M61.5 83H59V56H56',
  ];
  protected readonly state = computed(() => pipelineOf(this.tx(), this.stages()));
  protected readonly current = computed(() => {
    const code = currentStage(this.state(), this.stages());
    const index = this.stages().findIndex((s) => s.code === code);
    return index < 0 ? null : { index, stage: this.stages()[index] };
  });

  protected readonly mood = computed<MascotMood>(() => {
    const cur = this.current();
    if (!cur) return 'idle';
    const s = this.state()[cur.stage.code];
    if (s === 'blocked') return 'alert';
    if (s === 'active') return 'working';
    return cur.index === this.stages().length - 1 ? 'happy' : 'working';
  });

  protected linkState(code: string): StageState {
    const s = this.state()[code];
    return s === 'skipped' ? 'done' : s;
  }

  protected nodeIcon(stage: StageDef): string {
    const s = this.state()[stage.code];
    return s === 'done' ? 'check' : s === 'blocked' ? 'x' : stage.icon;
  }
}
