# ARIA Showcase v3 — Design System Spec (Catchy Editorial Instrument)

## 1. Visual Theme & Zero-Blue Mandate
Warm, bold, high-contrast **Carbon, Brushed Brass & Burnished Copper** dark canvas with a crisp **Alabaster Ivory** light theme toggle.
- **Strict Zero-Blue Mandate:** Zero blue, navy, cobalt, indigo, cyan, teal, sky, azure, steel-blue, or cool blue-slate hues anywhere in CSS, SVG, canvas, favicons, or highlights.

## 2. Catchy Typography & Readability Floor
- **Display & UI Headings:** `Sora` (fallback `'Segoe UI Variable Display', 'Segoe UI', system-ui, sans-serif`) — bold, wide, geometric, modern personality (replaces narrow `Bahnschrift`).
- **Editorial Italic Accents:** `Fraunces` (fallback `'Sitka Display', serif`) — warm optical serif italics for signature contrast words.
- **Body Prose:** `Plus Jakarta Sans` (fallback `'Segoe UI Variable Text', 'Segoe UI', system-ui, sans-serif`) — crisp, open `16px` base size with `1.65` leading.
- **Mono & Specs:** `JetBrains Mono` (fallback `'Cascadia Code', 'Consolas', monospace`) — `12.5px` minimum floor (no tiny `9.5px–11px` labels!).

## 3. Strategic Font Highlight Palette (Warm, Accessible, Zero Blue)
- **Copper (`--accent`):** `#F08248` (dark) / `#B84514` (light) — headline breakthroughs, core innovations, primary metrics.
- **Champagne Brass (`--brass`):** `#E2BA68` (dark) / `#876015` (light) — stack technologies, contracts, module labels.
- **Botanical Sage (`--success`):** `#91BD78` (dark) / `#346227` (light) — verified proofs, savings, offline privacy guarantees.
- **Harvest Ochre (`--warning`):** `#EDB84D` (dark) / `#8A5B06` (light) — hardware boundaries, HITL approval, trade-offs.
- **Rose Crimson (`--danger`):** `#E47171` (dark) / `#A82828` (light) — cloud pitfalls, rejected bloat, blocked threats.

## 4. Zero-Overlap Layout Contract
- Zero `position: fixed` floating bottom bars covering text — navigation dock lives in clean normal document flow at the bottom of the canvas.
- Strict `min-width: 0` on all grid/flex children, `overflow-wrap: anywhere` on paths/commands, generous SVG viewBox node boxes verified via Playwright `getBBox()` and DOM overlap detection.
