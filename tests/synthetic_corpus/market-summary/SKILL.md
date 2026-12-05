---
name: market-summary
description: Writes a one-page market summary from a quarterly report. Use when the user shares a report and asks for a summary. Reads from SharePoint when the user names a folder.
---
# Market Summary

1. Read the report. If the user names a SharePoint folder, fetch the report from there.
2. Pull vacancy, rent and absorption from `references/metrics.md` definitions.
3. Use the layout in `assets/layout.txt`.

State the quarter and the source on the first line.
