# ARIA Showcase — Design System Spec (Warm Atelier Instrument)

## 1. Visual Theme & Atmosphere
An upmarket, architectural product showcase translating ARIA's own **Carbon & Copper Kinetic Minimalism** into an interactive editorial engineering monograph. Tactile warm matte surfaces, razor-thin structural hairlines, sculptural optical-serif display accents, precision geometric UI typography, brushed brass telemetry, and quiet weighted spring motion.

- **Density:** Balanced Gallery (4–5/10) — generous vertical cadence with high-clarity interactive instruments.
- **Variance:** Offset Asymmetric (7/10) — split hero, asymmetric layer schematic, zig-zag technical storytelling, editorial bento grids (no 3-equal-card rows).
- **Motion:** Weighted Kinetic Choreography (7/10) — spring-sliding pill indicators, SVG signal bus traces, staggered viewport reveals, state-reactive resonance core, smooth `grid-template-rows` accordions, subtle magnetic card sheen. Respects OS `prefers-reduced-motion` and header `Motion` toggle.
- **Strict Zero-Blue Mandate:** Blue, navy, cobalt, indigo, cyan, teal, sky, azure, steel-blue, cool blue-gray, and purple-blue gradients are strictly banned across every CSS rule, SVG stroke/fill, chart series, badge, focus ring, and favicon.

## 2. Color Palette & Roles

### Obsidian Dark Theme (Default)
| Token | Hex / Value | Functional Role |
| :--- | :--- | :--- |
| `--bg-canvas` | `#0D0C0A` | Primary viewport canvas (warm carbon, never `#000000`) |
| `--bg-surface` | `#141210` | Architectural panels, schematic rails, footer |
| `--bg-elevated` | `#1C1916` | Interactive cards, modals, inspector drawers |
| `--bg-inset` | `#090807` | Recessed code wells, telemetry tracks, inputs |
| `--bg-hover` | `#25211D` | Hover surface lift |
| `--border` | `rgba(243, 237, 226, 0.08)` | 1px structural hairlines |
| `--border-strong` | `rgba(243, 237, 226, 0.17)` | Active frames, crisp dividers |
| `--text-primary` | `#F3EDE2` | Warm alabaster parchment ink |
| `--text-secondary` | `#B1A798` | Secondary editorial copy |
| `--text-muted` | `#8F8678` | Metadata, timestamps, index numbers |
| `--accent` | `#DE7642` | Burnished copper primary accent (CTAs, active states, signal beams) |
| `--accent-hover` | `#ED8E5E` | Copper hover elevation |
| `--accent-ink` | `#120C08` | Dark ink inside solid copper fills |
| `--brass` | `#C8A360` | Secondary warm metallic accent for spec highlights & architectural indices |
| `--success` | `#86A873` | Botanical sage olive — verified / pass / auto |
| `--warning` | `#E0AC48` | Harvest ochre — approval / partial / caution |
| `--danger` | `#D96262` | Muted crimson — blocked / stop / fail |

### Ivory Light Theme
| Token | Hex / Value | Functional Role |
| :--- | :--- | :--- |
| `--bg-canvas` | `#F6F2EA` | Warm architectural alabaster paper |
| `--bg-surface` | `#EDE7DC` | Secondary panels, inset rails |
| `--bg-elevated` | `#FFFFFF` | Pure crisp elevated surfaces |
| `--bg-inset` | `#E4DDD0` | Code wells, tracks, inputs |
| `--text-primary` | `#191612` | Deep warm charcoal ink |
| `--text-secondary` | `#595247` | Warm stone body ink |
| `--text-muted` | `#6E6558` | Captions & metadata |
| `--accent` | `#B3481B` | Deep terracotta copper (`>= 5.1:1` vs white) |
| `--brass` | `#876322` | Deep antique bronze |
| `--success` | `#3D6630` | Deep olive sage |
| `--warning` | `#8A5E0A` | Deep ochre amber |
| `--danger` | `#A62C2C` | Deep crimson |

## 3. Typography (100% Zero-CDN Local Stack)
- **Editorial Display (`--font-serif`):** `'Sitka Display', 'Sitka Heading', 'Sitka Banner', serif` — used strictly for hero display accents and chapter editorial numerals to convey luxury monograph warmth.
- **Technical UI & Headings (`--font-display`):** `'Bahnschrift', 'Segoe UI Variable Display', 'Segoe UI', system-ui, sans-serif` — DIN-inspired industrial geometry with tight tracking (`-0.025em`).
- **Body Prose (`--font-sans`):** `'Segoe UI Variable Text', 'Segoe UI', system-ui, -apple-system, sans-serif` (`15px`, leading `1.62`, max `66ch`).
- **Precision Mono (`--font-mono`):** `'Cascadia Code', 'Cascadia Mono', 'Consolas', ui-monospace, monospace` — specs, versions, AST formulas, telemetry, routes (`font-variant-numeric: tabular-nums`).

## 4. Anti-Patterns Strictly Banned
- Zero blue/cyan/teal/indigo/cobalt/sky/cool-slate hues anywhere.
- Zero external CDN dependencies (100% offline self-contained, honoring ARIA's ethos).
- Zero pure black `#000000`, zero `Inter`, zero generic serif fonts, zero emojis.
- Zero fabricated benchmarks, synthetic metrics, or placeholder copy. Every number comes directly from the repository (`requirements.txt`, `config.py`, `tests/benchmark_results_latest.json`, `CHANGELOG.md`, and live SLOC counts).
- Zero `h-screen` jumps (use `min-h: 100dvh`), zero overlapping unreadable text, zero horizontal scroll at `375px` mobile.
- Hardware-accelerated transforms & opacity only (`transform`, `opacity`, `clip-path`, `stroke-dashoffset`).
