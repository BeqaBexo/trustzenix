import { Injectable, signal } from '@angular/core';

export interface ConfirmOptions {
  title: string;
  body: string;
  confirm: string;
  cancel?: string;
  tone?: 'danger' | 'gold' | 'ok';
  icon?: string;
}

interface Pending extends ConfirmOptions {
  resolve: (ok: boolean) => void;
}

/** App-wide confirmation dialog (replaces window.confirm): one at a time, resolves true/false. */
@Injectable({ providedIn: 'root' })
export class Confirm {
  readonly current = signal<Pending | null>(null);

  ask(options: ConfirmOptions): Promise<boolean> {
    this.current()?.resolve(false);
    return new Promise((resolve) => this.current.set({ ...options, resolve }));
  }

  close(ok: boolean): void {
    const p = this.current();
    this.current.set(null);
    p?.resolve(ok);
  }
}
