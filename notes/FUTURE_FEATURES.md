# Future features

Features to develop later, after bring-up. These are not on the performance-test list (`PERFORMANCE_TESTS.md`), which is for comparing settings with the old system.

> **Status 2026-12-18:** feature 1 mode A (autofocus) and feature 2 (auto stigmator) are implemented in the bridge: page buttons, job steps, MCP tools. They are tested on the simulator only. See `webui/README.md`, "Autofocus and auto-stig". Auto-stig uses the through-focus FFT method, with the 1-D hill-climb below as its fallback. Feature 1 mode B (C1/C2) is still to do; it can call the autofocus engine at each trial point.

## 1. "Optimize resolution" in the web UI (requested 2026-11-15)

Image-based tuning of the column, instead of relying only on the LEO-32 model's calculated lens settings.

**Sharpness measurement.**
- Compute a sharpness score from the live OBI image in the web page, for example:
  - normalised gradient energy;
  - Laplacian variance;
  - high-frequency share of the FFT power spectrum.
- Use a reduced area or a fast low-resolution frame, so each evaluation is quick.
- Make the score robust to brightness and contrast changes, charging and drift. Normalise by the image's mean and variance, average two frames if noisy, and reject frames taken while the beam or lenses are still settling.

**Mode A: autofocus (C3 only).**
- Step the objective (WD) around the current value, then fit a peak to sharpness versus focus (a parabola near the top).
- Do a coarse-to-fine search. Keep the step sizes tied to magnification, as LEO-32's focus steps are (`ELECTRON_OPTICS_MODEL.md` §5.4).

**Mode B: full optimisation (C1, C2, C3) for a given WD and physical aperture.**
- Search the condenser settings for the best image, refocusing C3 at every trial point, because moving the C2 crossover moves the objective's object.
- Parameterise the search as the model does, not with raw coil currents:
  - total demagnification (mostly C1), which sets probe current and source-image size;
  - C2 crossover position relative to the final aperture, which sets the convergence angle.
- Start from the model's Normal-mode solution and search a small neighbourhood. Keep within the lens limits (C1 f ≥ 4.97 mm, C2 f ≥ 3.68 mm, objective k 2.88–10.68).
- The operator picks the physical aperture (30 / 50 / 750 µm strip). The page needs it only as the starting point.
- Report the probe current trade-off: the sharpest setting may come with a lower current, so show the noise cost, or let the user set a minimum current.

**Prerequisites.**
- OBI imaging and the control box working together in the web UI.
- A test specimen with fine detail (gold on carbon, tin balls).
- Astigmatism limits the gain of mode B, so it should use auto stigmation (feature 2) at its best point.

**Related:** the column explorer (`report/column_explorer.html`) shows how C1, C2 and the aperture trade convergence angle against source size. LEO-32's optimiser ignores chromatic aberration, so measured optimisation may help most at low kV.

## 2. Auto stigmator in the web UI (requested 2026-11-15)

Uses the same sharpness measurement as feature 1.

**Sequence.**
1. Run autofocus (feature 1, mode A) to get the best focus with the present stigmator setting.
2. Adjust stig X and stig Y to maximise sharpness, for example:
   - alternating 1-D peak searches (X, then Y, repeated with smaller steps until the gain stops); or
   - a small 2-D pattern search starting at the present values.
3. Refocus (autofocus again), since correcting astigmatism moves the best focus to the circle of least confusion. Repeat steps 2–3 once if the score still improved noticeably.

**Notes.**
- Stay within the stigmator limits LEO-32 stores (`Data.vac` Stig X / Y limits) and step sizes scaled with magnification.
- A directional sharpness measure helps: the ratio of x and y gradient energy (or FFT power along two axes) shows which way the image is smeared. It can pick the sign of the first stig step, which saves searching.
- Do it at a magnification where the astigmatism is visible but the field still has detail (the user picks it, or a default such as 10–20 kx on the test specimen).
- The web UI's XY stigmator pad should show the result, so the user can see where auto stig landed and fine-tune from there.
