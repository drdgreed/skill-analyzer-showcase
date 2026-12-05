---
name: slide-assembler
description: Builds a client slide deck from the invented Base template and a content outline. Use when asked to assemble or tidy a slide deck from a template.
---
# Slide Assembler

Start from `templates/Base_Template.pptx`. Never edit the template in place; copy it first.

## Steps

1. Unpack the copy, then run `clean.py` from /mnt/skills/public/pptx/scripts/ to remove unused slides.
2. Fill each slide from the outline. Fonts embedded in the package (`ppt/fonts/`) must stay untouched.
3. Render a preview with `thumbnail.py` from /mnt/skills/public/pptx/scripts/ and look at every slide.
4. Compare the deck with the rules in `brand-rules.md` before handing it back.

## Output

One .pptx file and a one-paragraph note on anything that did not fit the template.
