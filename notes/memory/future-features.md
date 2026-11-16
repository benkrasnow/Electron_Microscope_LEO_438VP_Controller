---
name: future-features
description: "Features to build after bring-up, in notes/FUTURE_FEATURES.md; item 1 = web UI \"optimize resolution\" (image sharpness → autofocus C3, or tune C1/C2/C3)"
metadata:
  node_type: memory
  type: project
  originSessionId: 71aedc35-0b75-4cc5-9e18-af273a365c71
  modified: 2026-11-16T06:15:46.905Z
---

On 2026-11-15 the user asked for a note to later develop an "optimize resolution" feature in the web UI. It measures sharpness in the live OBI image, then adjusts:
- C3 only, for autofocus; or
- C1, C2 and C3 together, for the best resolution at a given WD and physical aperture.

Item 2 (added the same day): an auto stigmator. It runs autofocus first, then adjusts stig X and stig Y for the highest sharpness. The details are in `notes/FUTURE_FEATURES.md` (Complete_438VP_control).

The user declined adding "chromatic-aware angle choice in the firmware model" to the performance-test list. Image-based optimisation is the route they want instead.

**Why:** measured sharpness can beat LEO-32's model, which ignores chromatic aberration and uses guessed gun data.

**How to apply:** after bring-up, raise it with [[performance-tests-after-bringup]]. Add new feature ideas to FUTURE_FEATURES.md, not to the performance-test list.
