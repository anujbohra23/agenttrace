---
id: outage-postmortem-2025
title: Postmortem — Island-wide Blackout of 9 January 2025
doc_type: postmortem
date: 2025-02-20
source: Island Grid Services (IGS) and KIEC joint review
---
## What happened
At 18:42 on 9 January 2025, during storm Ilsa, a fallen tree damaged the 33 kV feeder F2 at Corran Ridge. Protection relays isolated the feeder, and the resulting loss of generation caused under-frequency load shedding to cascade into a complete island blackout. Power was fully restored at 22:02, giving a total duration of 3 hours and 20 minutes.

## Why the battery did not restart the grid
The restoration plan expected the Gullhaven battery to perform a black start in grid-forming mode. The battery could not do so: a firmware update to version 2.3, installed in November 2024, had silently reset the power conversion system to grid-following mode, which cannot energise a dead network. Operators restarted the grid using the Port Ewan diesel units instead, which took considerably longer.

## Contributing factors
The firmware release notes did not mention the configuration change, and KIEC's post-update checklist did not include a grid-forming test. The storm also delayed crews reaching Port Ewan.

## Corrective actions
Firmware version 2.4, which restores grid-forming mode and locks the setting, was installed on 3 February 2025 and a successful black-start test was performed on 11 February 2025. IGS raised the minimum battery state-of-charge reserve from 20 percent to 30 percent during storm warnings. A grid-forming verification step was added to the post-update checklist.
