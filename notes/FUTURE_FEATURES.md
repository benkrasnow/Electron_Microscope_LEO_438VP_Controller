# Future features

Features to develop later, after bring-up. These are not on the performance-test list (`PERFORMANCE_TESTS.md`), which is for comparing settings with the old system.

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
- Possibly a stigmator step as well: astigmatism limits the gain, so autostigmation is a natural third mode.

**Related:** the column explorer (`report/column_explorer.html`) shows how C1, C2 and the aperture trade convergence angle against source size. LEO-32's optimiser ignores chromatic aberration, so measured optimisation may help most at low kV.
