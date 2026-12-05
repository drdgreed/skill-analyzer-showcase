---
name: Acme Brand Kit
description: Governs how Claude applies the fictional Acme brand to documents, slides and web pages - colors, type and logos. Use when generating, restyling or checking Acme-branded material.
version: "2024"
owner: design-ops
---
# Acme Brand Kit

Always load `palette.json` and `typography.json` before producing any branded output.

## Assets

| Asset | Use |
|---|---|
| `acme-theme.thmx` | Office theme with the Acme colors and fonts |
| `acme-colors.idml` | Print swatches for layout software |

Install the desktop fonts from `fonts/desktop/` and the web fonts from `fonts/web/`.
The display face ships as `Display-Bold.otf`.

## Logos

Pick the logo from `logos/acme-main/`, `logos/acme-dark/` for dark backgrounds, `logos/acme-tagline/` when
a tagline is needed, and `logos/acme-apac/` for the Asia-Pacific offices. The encoded logo data lives in
`logos.json`; the clear-space and minimum-size rules are in `logo-rules.md`.

## Typography

Headlines use Acme Display. Acme Serif has been replaced by Acme Text and must not be used in new work.
Body copy: Acme Serif Regular (print) / Arial Regular (digital).

## Colors

Use the exact hex values in `palette.json`. Never approximate a brand color by eye.

## Checking content

List each brand violation with a severity (high, medium, low) and the corrected value.
