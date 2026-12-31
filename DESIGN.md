# ARIA Design System Specification — Carbon & Copper Kinetic Minimalism

## 1. Visual Identity & Atmosphere
ARIA adopts a **Kinetic Minimalist Instrument** aesthetic inspired by architectural stationery, precision audio hardware, and editorial publishing: calm, uncluttered matte surfaces with generous breathing room, razor-thin hairlines, crisp geometric typography, and purposeful, hardware-accelerated motion that communicates live engine state without visual noise.

- **Zero-Blue Mandate:** Blue, cyan, teal, indigo, cobalt, sky, and cool blue-slate tones are strictly forbidden across all surfaces, accents, chart series, diagrams, syntax tokens, icons, favicons, and browser chrome.
- **Motion Intensity:** Expressive yet quiet (`Full` / `Subtle` / `Reduced` user setting + OS `prefers-reduced-motion`). Animate exclusively `transform` and `opacity` with custom ease curves (`cubic-bezier(0.22, 1, 0.36, 1)`) and crisp spring feedback (`cubic-bezier(0.34, 1.56, 0.64, 1)`).
- **100% Offline Self-Contained Assets:** Zero external CDNs. Native Windows 11 variable font stack (`Segoe UI Variable Display`, `Segoe UI Variable Text`, `Cascadia Code`) + crisp inline SVGs (`stroke-width: 1.65`) + vendored KaTeX, Marked, and Prism.

---

## 2. Color Token System (Zero-Blue, WCAG 2.1 AA Verified)

### Dark Theme: `obsidian` — Carbon Matte (Default)
| Token | Value | Functional Role |
| :--- | :--- | :--- |
| `--bg-canvas` | `#0E0D0C` | Primary viewport canvas (warm carbon, zero blue cast) |
| `--bg-surface` | `#151412` | Side rails, header chrome, studio shell |
| `--bg-elevated` | `#1D1B18` | Popovers, modals, composer bar, active cards |
| `--bg-inset` | `#0A0908` | Code wells, log terminal, inputs, tracks |
| `--bg-hover` | `#24211D` | Subtle interactive surface lift |
| `--border` | `rgba(240, 234, 224, 0.08)` | Hairline structural dividers |
| `--border-strong` | `rgba(240, 234, 224, 0.16)` | Interactive borders, focus framing |
| `--text-primary` | `#F0EAE0` | Primary warm alabaster ink |
| `--text-secondary` | `#A7A095` | Secondary copy, labels, metadata |
| `--text-muted` | `#8F887D` | Tertiary hints, timestamps |
| `--accent` | `#E07A47` | Burnished copper primary CTA, active indicators, resonance core |
| `--accent-hover` | `#EB9060` | Copper hover elevation |
| `--accent-ink` | `#120C08` | Ink on solid copper fills (`7.2:1` contrast) |
| `--accent-soft` | `rgba(224, 122, 71, 0.14)` | Soft copper tint for active pills & callouts |
| `--success` | `#86A873` | Botanical sage olive — verified & online |
| `--warning` | `#E2B04A` | Harvest ochre — caution, partial, approval |
| `--danger` | `#E26363` | Muted crimson — emergency stop & errors |
| `--series-1..5` | `#E07A47`, `#86A873`, `#D4A94A`, `#C46E85`, `#B39C82` | Zero-blue chart/diagram palette |

### Light Theme: `ivory` — Warm Alabaster Paper
| Token | Value | Functional Role |
| :--- | :--- | :--- |
| `--bg-canvas` | `#F7F5F0` | Warm architectural alabaster canvas |
| `--bg-surface` | `#EFECE5` | Navigation rails, top utility bar |
| `--bg-elevated` | `#FFFFFF` | Pure crisp cards, composer, modals |
| `--bg-inset` | `#EBE7DE` | Code wells, input recesses, tracks |
| `--bg-hover` | `#E4DFD4` | Hover tint |
| `--border` | `rgba(26, 23, 19, 0.09)` | Hairline borders |
| `--border-strong` | `rgba(26, 23, 19, 0.19)` | Focus/active borders |
| `--text-primary` | `#1A1713` | Deep warm charcoal ink |
| `--text-secondary` | `#5B554C` | Muted stone slate |
| `--text-muted` | `#6E675C` | Hints & metadata |
| `--accent` | `#B84D1E` | Deep terracotta copper (`>= 5.0:1` with white ink) |
| `--accent-hover` | `#9E3E14` | Pressed/hover terracotta |
| `--accent-ink` | `#FFFFFF` | High-contrast white ink inside accent fills |
| `--accent-soft` | `rgba(184, 77, 30, 0.10)` | Soft terracotta pill highlight |
| `--success` | `#3D6630` | Deep olive sage |
| `--warning` | `#8A5E0A` | Deep ochre amber |
| `--danger` | `#AD2E2E` | Deep crimson |
| `--series-1..5` | `#B84D1E`, `#3D6630`, `#8E6514`, `#9A3D58`, `#6E5840` | Zero-blue chart/diagram palette |

---

## 3. Typography & Numeric Precision
- `--font-display`: `'Segoe UI Variable Display', 'Segoe UI', system-ui, sans-serif` (tracked `-0.03em` on hero/headings)
- `--font-sans`: `'Segoe UI Variable Text', 'Segoe UI', system-ui, -apple-system, sans-serif` (`13.5px` base, `1.58` prose leading, `max-width: 72ch`)
- `--font-mono`: `'Cascadia Code', 'Cascadia Mono', 'Consolas', ui-monospace, monospace` (code, badges, paths, keyboard hints)
- Tabular figures (`font-variant-numeric: tabular-nums`) on all timers, counts, RAM/VRAM/CPU meters, file sizes, and metrics.

---

## 4. Signature Kinetic Choreography
1. **ARIA Resonance Core:** A minimal concentric geometric SVG orb (Welcome hero, header status beacon, active streaming turn) whose ring rotation, breath scale, and pulse rhythm respond to actual engine state (`idle`, `online`, `running`, `listening`, `offline`, `approval`).
2. **Sliding Pill Trackers:** Spring-interpolated highlight indicator (`transform: translateX()`) smoothly gliding behind active items in the Primary Navigation, Library sub-tabs, Composer Response Modes, and Performance Profile switcher.
3. **Staggered View & Card Reveals:** Views cross-fade with slight vertical settle (`8px -> 0`); Artifact cards, Diagnostics gauges, Library items, and Settings rows cascade smoothly on mount with capped stagger delays.
4. **Custom Animated Toggle Switches:** Every boolean setting renders as a crisp pill track with a spring-sliding thumb and copper active fill (no raw OS checkboxes).
5. **Tactile Micro-Interactions:** Subtle press detent (`scale(0.975)`), smooth collapsible rail/inspector/studio transitions, GPU-composited skeleton shimmer loaders, animated SVG linear/radial health meters, and spring-entered modals, popovers, command palette, and toasts.

---

## 5. Layout Architecture & Information Hierarchy
- **Adaptive Context Shell (`100dvh` lock, zero outer overflow):**
  - **Minimal Topbar (`50px`):** Left brand mark + sliding segmented navigation (`Command`, `Artifacts`, `Library`, `Settings`). Right compact status pill + `Studio`, `Palette (Ctrl K)`, `Theme`, `Inspector` (context-aware: `Inspector` and `Undo` show cleanly without crowding).
  - **Context-Aware Conversations Rail (`252px`):** Open inside `Command`, automatically collapsed on desktop in `Artifacts`, `Library`, and `Settings` so every secondary view enjoys generous gallery width (still toggleable anytime and accessible via mobile drawer).
  - **Floating Command Composer:** Soft elevated capsule above the chat feed with crisp mode switcher, minimal context pills (`Web`, `Vault`, `Dry-Run`), voice/attach/camera icons, auto-growing textarea, and living Send/Stop morph.
  - **Zero-Clutter Cards & Progressive Disclosure:** Artifacts cards strictly truncate filenames (`min-width: 0; ellipsis`) with 1 primary action + `⋯` overflow menu and compact grouping for missing entries. Chat messages float cleanly without heavy box-walls, using one unified collapsible execution trace and subtle hover-revealed action bar.
  - **Diagnostics Humanization:** Raw JSON engine payloads are formatted into structured key/value badges; `Copy Install` stays strictly anchored inside flex rows; live metrics display animated fill meters.
  - **Mobile First (`<= 768px`):** Clean single-row header, slide-out drawers with soft scrim, `>= 44px` tap targets, unclipped welcome layout, safe-area inset handling, and sticky emergency stop when executing.

---

## 6. Anti-Patterns (Banned)
- Zero blue, cyan, teal, indigo, cobalt, or cool blue-gray anywhere.
- Zero external CDN dependencies (fonts, scripts, icons).
- Zero raw OS checkboxes or unformatted JSON dumps in visible UI.
- Zero overflowing badges, buttons, or filenames past card boundaries.
- Zero `h-screen` jumps (use `100dvh`), zero heavy `backdrop-filter` blur across large scroll layers that hurt RTX battery/Eco mode, zero fake metrics.
