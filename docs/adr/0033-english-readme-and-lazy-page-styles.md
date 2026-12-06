# ADR-0033 · One English README; page styles load with their page

**Status:** accepted (2026-12-06)

## 1. README
The spec (§ repository layout) asks for a Georgian `README.md` and an English `README.en.md`. The owner asked for
a single, short README in English. That is also the convention on GitHub, and the readers are a jury and
developers.

**Decision.**
- `README.md` is English and short: what it does, how it works, quick start, demo, commands, real/mock, security
  and failures, scaling.
- `README.en.md` is removed. The Georgian description stays in the spec (`docs/spec.md`).
- No screenshots in the README.

## 2. Initial bundle budget
The first page downloaded 543 kB raw (budget 500 kB). The JavaScript was almost all Angular itself; the extra
came from one global stylesheet that held every page's styles.

**Decision.**
- Remove unused global rules: 29 classes no template references.
- Move rules used by exactly one component into that component's stylesheet. Each of these ten components gets
  `ViewEncapsulation.None`, because the class names are prefixed. The ten components: home, journal, account,
  industry, settings hub, login, receipt statement, shell, trust pipeline and Zenix bot.
- Moved rules stay in `@layer components`. Cascade order with Tailwind utilities is therefore unchanged.
- `@reference` keeps `@apply` and theme tokens working.
- Budgets:
  - initial: 500 kB warning (unchanged), 600 kB error (was 1 MB);
  - any component style: 16 kB warning, 24 kB error. `@apply` expands, and these are whole-page stylesheets.

**Result.** The initial bundle is 479 kB raw (104 kB transferred). Every page was checked at 390, 1280 and
1440 px: no horizontal overflow and no visual change.
