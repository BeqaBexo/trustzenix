import { ChangeDetectionStrategy, Component } from '@angular/core';

import { NotificationChannels } from '../ui/notification-channels';
import { NotificationRecipients } from '../ui/notification-recipients';

/** Who gets the notices (ADR-0027): the extra recipients per event, and beside them the company's own SMS
 * number, Telegram and quiet hours. */
@Component({
  selector: 'tt-settings-recipients',
  imports: [NotificationRecipients, NotificationChannels],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="grid items-start gap-4 2xl:grid-cols-[minmax(0,1fr)_22rem]">
      <tt-notification-recipients />
      <tt-notification-channels />
    </div>
  `,
})
export class SettingsRecipientsPage {}
