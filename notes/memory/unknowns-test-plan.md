---
name: unknowns-test-plan
description: Ranked list of unknown link messages and grouped tests A–E in notes/UNKNOWNS_TEST_PLAN.md (EHT faults/readback first)
metadata:
  node_type: memory
  type: project
  originSessionId: 71aedc35-0b75-4cc5-9e18-af273a365c71
  modified: 2026-11-16T07:12:48.501Z
---

On 2026-11-15 the user asked for every unknown message in `report/interface_commands.html` to be ranked by importance, with test plans for the top five, grouped so that one acquisition settles high- and low-priority items together. The plan is `notes/UNKNOWNS_TEST_PLAN.md` (Complete_438VP_control):
- A: EHT replies, faults, read-back, `.O` bits, PM scale.
- B: EO gates, pairs A/B, chip 4, spare outputs.
- C: stage events, touch alarm, speed units.
- D: VP faults, `HP a,b` band.
- E: vacuum relay names, self-checks.

Order: E and the passive parts of A/C now; A active as soon as the control box drives the EHT link.

**Why:** the replacement has to handle faults (EHT trip, touch alarm, VP errors) it has never seen on the wire.

**How to apply:** when the control box can drive a link, or the user asks what to test next, start from this plan. After a test, update the specs and the command reference, and prune the list. Related: [[old-system-tests]], [[future-features]].
