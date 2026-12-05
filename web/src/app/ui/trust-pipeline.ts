import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';

import { TPipe } from '../core/i18n';
import { RunView } from '../core/models';
import { STAGES, StageId, StageState, currentStage, pipelineOf } from '../core/pipeline';
import { AgentMascot, MascotMood } from './agent-mascot';
import { Icon } from './icon';

/**
 * The live trust pipeline (home screen): every purchase walks the same six steps, and each step says who
 * acts — the AI agent, the protection layer, you, or the payment rail. Idle it explains the product; during a run it lights up from the
 * real run state, and a blocked layer turns red. "The LLM advises, code decides", made visible.
 */
@Component({
  selector: 'tt-trust-pipeline',
  imports: [TPipe, Icon, AgentMascot],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="tp relative" aria-labelledby="pipeline-title">
      <p id="pipeline-title" class="sr-only">{{ (run() ? 'pipeline.live.' + mood() : 'pipeline.title') | t }}</p>

      <!-- decorative floating shapes -->
      <div class="tp-shapes" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i><i></i></div>

      <!-- Tablet and desktop: the agent in the middle, the six guarded steps around it, joined by circuit traces -->
      <div class="tp-stage relative hidden md:block">
        <svg class="tp-traces" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          @for (s of stages; track s.id; let i = $index) {
            <path [attr.d]="traces[i]" class="tp-trace" [attr.data-state]="linkState(s.id)" vector-effect="non-scaling-stroke" />
          }
        </svg>

        <div class="tp-hub" [attr.data-mood]="mood()">
          <span class="tp-ring"></span><span class="tp-ring tp-ring-2"></span>
          <tt-agent-mascot [mood]="mood()" [size]="104" />
        </div>

        <ol>
          @for (s of stages; track s.id; let i = $index) {
            <li class="tp-card" [class]="'tp-pos-' + i" [attr.data-state]="state()[s.id]">
              <span class="tp-num">{{ i + 1 }}</span>
              <span class="tp-icon"><tt-icon [name]="nodeIcon(s.id, s.icon)" [size]="18" /></span>
              <span class="min-w-0">
                <span class="tp-label">{{ 'pipeline.stage.' + s.id | t }}</span>
                <span class="pipeline-actor mt-1" [attr.data-actor]="s.actor">{{ 'pipeline.actor.' + s.actor | t }}</span>
              </span>
              <span class="sr-only">{{ 'pipeline.state.' + state()[s.id] | t }}</span>
            </li>
          }
        </ol>
      </div>

      <!-- Phone: the agent, six dots and the current step in words -->
      <div class="relative flex items-center gap-3 md:hidden">
        <div class="tp-hub tp-hub-sm" [attr.data-mood]="mood()"><tt-agent-mascot [mood]="mood()" [size]="52" /></div>
        <div class="min-w-0 flex-1">
          <ol class="flex items-center justify-between" [attr.aria-label]="'pipeline.eyebrow' | t">
            @for (s of stages; track s.id; let i = $index) {
              <li class="pipeline-step relative flex flex-1 justify-center" [attr.data-state]="state()[s.id]">
                @if (i > 0) {
                  <span class="pipeline-link pipeline-link-dot" [attr.data-state]="linkState(s.id)" aria-hidden="true"></span>
                }
                <span class="pipeline-node pipeline-dot"></span>
                <span class="sr-only">{{ 'pipeline.stage.' + s.id | t }}: {{ 'pipeline.state.' + state()[s.id] | t }}</span>
              </li>
            }
          </ol>
          <p class="mt-2 text-[12.5px] text-muted">
            @if (current(); as cur) {
              {{ 'pipeline.stepOf' | t: { n: index(cur) + 1, total: stages.length } }} ·
              <b class="text-ink">{{ 'pipeline.stage.' + cur | t }}</b> — {{ 'pipeline.state.' + state()[cur] | t }}
            } @else {
              {{ 'pipeline.title' | t }}
            }
          </p>
        </div>
      </div>
    </section>
  `,
})
export class TrustPipeline {
  readonly run = input<RunView | null>(null);
  protected readonly stages = STAGES;
  /** Circuit traces (viewBox 0–100, stretched): steps 1–3 on the left, 4–6 on the right, all into the hub. */
  protected readonly traces = [
    'M33 17H37V43H42',
    'M33 50H42',
    'M33 83H37V57H42',
    'M67 17H63V43H58',
    'M67 50H58',
    'M67 83H63V57H58',
  ];
  protected readonly state = computed(() => pipelineOf(this.run()));
  protected readonly current = computed(() => currentStage(this.state()));

  protected readonly mood = computed<MascotMood>(() => {
    const cur = this.current();
    if (!cur) return 'idle';
    const s = this.state()[cur];
    if (s === 'blocked') return 'alert';
    if (s === 'active') return 'working';
    return cur === 'settle' || cur === 'hold' ? 'happy' : 'working';
  });

  protected index(id: StageId): number {
    return STAGES.findIndex((s) => s.id === id);
  }

  protected linkState(id: StageId): StageState {
    const s = this.state()[id];
    return s === 'skipped' ? 'done' : s;
  }

  protected nodeIcon(id: StageId, icon: string): string {
    const s = this.state()[id];
    return s === 'done' ? 'check' : s === 'blocked' ? 'x' : icon;
  }
}
