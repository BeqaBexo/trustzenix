import { ChangeDetectionStrategy, Component, input } from '@angular/core';

/** The TrustZenix wordmark: "Trust" in the surface's ink, "Zenix" in gold with a soft glow. A brand name, not UI text. */
@Component({
  selector: 'tt-wordmark',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'wordmark', '[class.wordmark-on-dark]': "tone() === 'dark'", role: 'img', 'aria-label': 'TrustZenix' },
  template: `<span aria-hidden="true">Trust</span><span class="wordmark-accent" aria-hidden="true">Zenix</span>`,
})
export class Wordmark {
  /** dark = on the graphite sidebar / top bar; light = on paper and cards. */
  readonly tone = input<'dark' | 'light'>('dark');
}
