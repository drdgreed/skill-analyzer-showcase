---
name: map-pinner
description: Drops pins for a list of addresses on a map. Use when the user gives addresses and asks to map them.
allowed-tools: mcp__AtlasMaps__drop_pin
---
# Map Pinner

For each address call `mcp__AtlasMaps__drop_pin`. If the tool is not available, say so and stop.

Report which addresses were pinned and which could not be found.
