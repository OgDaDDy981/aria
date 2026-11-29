# ARIA Design System Specification (DESIGN.md)

## 1. Visual Identity & Aesthetic Philosophy
ARIA embraces an **Industrial-Luxury Engineering Workbench** aesthetic: composed, tactile matte surfaces anchored in deep obsidian and warm ivory paper, with disciplined champagne gold accents strictly reserved for primary actions, active states, and verification highlights.

- **Anti-Patterns (Forbidden):** Generic SaaS purple/cyan gradients, neon cyberpunk glows, heavy backdrop glassmorphism, animated particle/aurora background loops, redundant decorative status widgets, and external CDN font/icon dependencies.
- **100% Offline Self-Contained Assets:** All typography uses native Windows 11 system UI stacks (`Segoe UI Variable Display`, `Segoe UI`, `Cascadia Code`, `Consolas`). All vector icons are crisp inline SVGs (`stroke-width: 1.75`).

---

## 2. Color Token System (WCAG 2.1 AA Verified)

### Dark Theme: `obsidian` (Default)
| Token | Value | Purpose | Contrast Target |
| :--- | :--- | :--- | :--- |
| `--bg-canvas` | `#141614` | Root window surface | Base |
| `--bg-surface` | `#1A1D1A` | Navigation rail, inspector rail, header | Low elevation |
| `--bg-elevated` | `#202420` | Cards, command bar, modals | Mid elevation |
| `--bg-inset` | `#101210` | Code blocks, logs, input wells | Inset |
| `--border` | `#2F352F` | Crisp 1px structural dividers | Subtle hairlines |
| `--border-strong` | `#434C43` | Focus rings, hover states | Interactive |
| `--text-primary` | `#E9E5DB` | Primary warm ivory copy | `13.5:1` on canvas |
| `--text-secondary` | `#A6ABA2` | Muted labels, timestamps | `5.8:1` on elevated |
| `--accent` | `#C8AA76` | Champagne gold primary CTA & active pills | `8.2:1` vs `#141614` |
| `--accent-ink` | `#141614` | Ink inside solid accent buttons | `8.2:1` |
| `--success` | `#8DA18D` | Muted sage verified badges | `6.1:1` |
| `--warning` | `#D4A359` | Amber profile/caution pills | `7.1:1` |
| `--danger` | `#DF7A7A` | Muted crimson emergency stop & errors | `5.6:1` |

### Light Theme: `ivory`
| Token | Value | Purpose |
| :--- | :--- | :--- |
| `--bg-canvas` | `#F4F1EA` | Warm archival ivory canvas |
| `--bg-surface` | `#EBE7DD` | Secondary side rails & top bar |
| `--bg-elevated` | `#FFFFFF` | High-clarity cards & composer |
| `--bg-inset` | `#F9F7F3` | Input wells & code panels |
| `--border` | `#D6D0C4` | Hairline borders |
| `--text-primary` | `#181A18` | Charcoal ink |
| `--text-secondary` | `#575B54` | Muted olive slate |
| `--accent` | `#8C6D3F` | Deep bronze accent for `>= 4.6:1` contrast with white ink |

---

## 3. Typography Scale
- `--font-sans`: `'Segoe UI Variable Text', 'Segoe UI', system-ui, -apple-system, sans-serif`
- `--font-display`: `'Segoe UI Variable Display', 'Segoe UI', system-ui, sans-serif`
- `--font-mono`: `'Cascadia Code', 'Cascadia Mono', 'Consolas', monospace`
- Base UI size: `13.5px` (`1.5` line height), dense tables/inspector `12px`, panel labels `11px` uppercase tracked `+0.06em`.

---

## 4. Layout & Ergonomics (1920×1080 & 1280×800 Window Geometry)
- **Single-Viewport Lock:** `100vh` flex/grid shell with zero outer document scroll; independent thin scrollbars inside message feed, left rail, and inspector.
- **3-Region Architecture:**
  1. **Top Utility Bar (`48px`)**: Brand, 4 View Tabs (`Command`, `Artifacts`, `Memory`, `Settings`), active Hardware/Model Status Pill, `Ctrl+K` Palette trigger, Theme Toggle, Inspector Toggle.
  2. **Collapsible Left Navigation (`236px`)**: Saved Workflows, Recent Task History, bottom pinned Live Resource Strip. Auto-collapses cleanly on narrow screens (`<= 980px`) with drawer toggle.
  3. **Fluid Workspace + Collapsible Execution Inspector (`316px`)**: Live Plan, Tool Timeline, Verification Report, Pause/Resume/Take-Over/Emergency Stop controls, and HITL Approval Modal.
