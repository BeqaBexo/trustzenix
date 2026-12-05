import { Injectable, signal } from '@angular/core';

/**
 * Wallet Standard (github.com/wallet-standard) implemented directly — no SDK, no CDN (ADR-0016 §10).
 * Wallets (Phantom, Solflare, Backpack…) register themselves through two window events; we only use
 * connect, signMessage (ownership proof) and signTransaction (the allowance we built). Keys never leave the wallet.
 */
export interface StdAccount {
  readonly address: string;
  readonly chains: readonly string[];
  readonly features: readonly string[];
}

export interface StdWallet {
  readonly name: string;
  readonly icon: string;
  readonly chains: readonly string[];
  readonly accounts: readonly StdAccount[];
  readonly features: Readonly<Record<string, unknown>>;
}

interface ConnectFeature {
  connect(input?: { silent?: boolean }): Promise<{ accounts: readonly StdAccount[] }>;
}
interface SignMessageFeature {
  signMessage(...inputs: { account: StdAccount; message: Uint8Array }[]): Promise<readonly { signature: Uint8Array }[]>;
}
interface SignTransactionFeature {
  signTransaction(
    ...inputs: { account: StdAccount; transaction: Uint8Array; chain?: string }[]
  ): Promise<readonly { signedTransaction: Uint8Array }[]>;
}

const CHAIN = 'solana:devnet';
const NEEDED = ['standard:connect', 'solana:signMessage', 'solana:signTransaction'];

export class WalletRefused extends Error {}

const toB64 = (bytes: Uint8Array): string => btoa(String.fromCharCode(...bytes));
const fromB64 = (text: string): Uint8Array => Uint8Array.from(atob(text), (c) => c.charCodeAt(0));

@Injectable({ providedIn: 'root' })
export class WalletStandard {
  readonly wallets = signal<StdWallet[]>([]);

  constructor() {
    if (typeof window === 'undefined') return;
    const register = (...found: StdWallet[]): (() => void) => {
      const usable = found.filter((w) => NEEDED.every((f) => f in w.features));
      this.wallets.update((list) => [...list, ...usable.filter((w) => !list.some((x) => x.name === w.name))]);
      return () => this.wallets.update((list) => list.filter((w) => !found.includes(w)));
    };
    window.addEventListener('wallet-standard:register-wallet', (event) => {
      const callback = (event as CustomEvent<(api: { register: typeof register }) => void>).detail;
      if (typeof callback === 'function') callback({ register });
    });
    window.dispatchEvent(new CustomEvent('wallet-standard:app-ready', { detail: { register } }));
  }

  async connect(wallet: StdWallet): Promise<StdAccount> {
    const { accounts } = await (wallet.features['standard:connect'] as ConnectFeature).connect();
    const account = accounts[0];
    if (!account) throw new WalletRefused('no account');
    return account;
  }

  /** Ownership proof: the wallet signs our text; returns the base64 signature. */
  async signMessage(wallet: StdWallet, account: StdAccount, text: string): Promise<string> {
    const [out] = await (wallet.features['solana:signMessage'] as SignMessageFeature).signMessage({
      account,
      message: new TextEncoder().encode(text),
    });
    return toB64(out.signature);
  }

  /** The wallet signs the exact transaction we built (base64 in, base64 out). */
  async signTransaction(wallet: StdWallet, account: StdAccount, transactionB64: string): Promise<string> {
    const [out] = await (wallet.features['solana:signTransaction'] as SignTransactionFeature).signTransaction({
      account,
      transaction: fromB64(transactionB64),
      chain: CHAIN,
    });
    return toB64(out.signedTransaction);
  }
}
