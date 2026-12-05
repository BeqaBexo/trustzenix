import { ChangeDetectionStrategy, Component, input } from '@angular/core';

let instances = 0;

export type MascotMood = 'idle' | 'working' | 'happy' | 'alert';

/**
 * "Zeni", the TrustZenix agent: an original mark built from the brand shield (head), a gold visor (eyes) and a
 * trust-trail node on the antenna. Pure SVG + CSS (no images, no external assets); motion respects
 * prefers-reduced-motion. Decorative: the state is always also written in text next to it.
 */
@Component({
  selector: 'tt-agent-mascot',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'mascot', '[attr.data-mood]': 'mood()', 'aria-hidden': 'true' },
  template: `
    <svg viewBox="0 0 120 120" [attr.width]="size()" [attr.height]="size()">
      <defs>
        <linearGradient [attr.id]="uid + '-head'" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stop-color="#34333a" />
          <stop offset="1" stop-color="#151517" />
        </linearGradient>
        <linearGradient [attr.id]="uid + '-gold'" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stop-color="#f3dc9c" />
          <stop offset=".55" stop-color="#d9b66b" />
          <stop offset="1" stop-color="#a57f38" />
        </linearGradient>
        <radialGradient [attr.id]="uid + '-glow'" cx=".5" cy=".5" r=".5">
          <stop offset="0" stop-color="#d9b66b" stop-opacity=".55" />
          <stop offset="1" stop-color="#d9b66b" stop-opacity="0" />
        </radialGradient>
      </defs>

      <ellipse class="mascot-shadow" cx="60" cy="112" rx="26" ry="4" fill="#161618" opacity=".18" />
      <g class="mascot-body">
        <!-- antenna with a trust-trail node -->
        <path d="M60 30V15" [attr.stroke]="'url(#' + uid + '-gold)'" stroke-width="2.5" stroke-linecap="round" />
        <circle class="mascot-node-glow" cx="60" cy="11" r="9" [attr.fill]="'url(#' + uid + '-glow)'" />
        <circle cx="60" cy="11" r="4.2" [attr.fill]="'url(#' + uid + '-gold)'" />
        <!-- ears -->
        <rect x="17" y="50" width="9" height="18" rx="4.5" [attr.fill]="'url(#' + uid + '-gold)'" />
        <rect x="94" y="50" width="9" height="18" rx="4.5" [attr.fill]="'url(#' + uid + '-gold)'" />
        <!-- shield head -->
        <path
          d="M34 30h52a10 10 0 0 1 10 10v20c0 20-16 34-36 42-20-8-36-22-36-42V40a10 10 0 0 1 10-10z"
          [attr.fill]="'url(#' + uid + '-head)'"
          [attr.stroke]="'url(#' + uid + '-gold)'"
          stroke-width="2"
        />
        <path d="M38 35h44" stroke="#fff" stroke-opacity=".12" stroke-width="3" stroke-linecap="round" />
        <!-- visor -->
        <rect x="34" y="44" width="52" height="24" rx="12" fill="#0c0c0e" stroke="#d9b66b" stroke-opacity=".35" />
        <g class="mascot-eyes">
          <rect class="eye" x="45" y="51" width="9" height="10" rx="4.5" />
          <rect class="eye" x="66" y="51" width="9" height="10" rx="4.5" />
          <path class="eye-happy" d="M45 58q4.5-6 9 0M66 58q4.5-6 9 0" fill="none" stroke-width="3" stroke-linecap="round" />
          <path class="eye-alert" d="M46 52l7 8M53 52l-7 8M67 52l7 8M74 52l-7 8" fill="none" stroke-width="2.6" stroke-linecap="round" />
        </g>
        <!-- chain-link emblem: the audit hash chain -->
        <g fill="none" [attr.stroke]="'url(#' + uid + '-gold)'" stroke-width="2.2" opacity=".9">
          <rect x="48" y="76" width="14" height="8" rx="4" />
          <rect x="58" y="76" width="14" height="8" rx="4" />
        </g>
      </g>
    </svg>
  `,
})
export class AgentMascot {
  /** Unique gradient ids: with two mascots on a page, a hidden one must not own the shared defs. */
  protected readonly uid = `zeni-${++instances}`;
  readonly mood = input<MascotMood>('idle');
  readonly size = input(72);
}
