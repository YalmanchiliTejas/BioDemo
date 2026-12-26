# Engineering equation catalog

The [registry](../equation_library.py) exposes 16 general engineering equations across the eight requested families. Each entry carries the input names, units, output unit, domain constraints, expression, assumptions and source. These are individual calculations. The catalog does not infer dimensions, operating ranges, machine settings, dynamic connections or boundary conditions.

| Family key | Executable components | Reference scope and limits |
|---|---|---|
| `vessel` | Heat current through a conductance and lumped thermal storage | [Bioreactor terminology](https://goldbook.iupac.org/terms/view/B00662). Monod growth and oxygen transfer are index entries only. |
| `column` | [Passive 1-D advection and dispersion](https://courses.ems.psu.edu/ce574/book/export/html/783) and [ideal gas Langmuir coverage](https://pages.jh.edu/chem/fairbr/teach/BET/lang.html) | The dispersion input consists of spatial derivatives. No column PDE solver, liquid binding model or SMA implementation. |
| `membrane` | [Darcy flow](https://www.ldeo.columbia.edu/~martins/hydro/darcy.html) in a uniform porous solid | [Ultrafiltration terminology](https://goldbook.iupac.org/terms/view/U06548). Membrane fouling resistance and gel polarization are index entries only. |
| `freeze_dryer` | Generic conductance, [radiative exchange](https://openstax.org/books/university-physics-volume-2/pages/1-6-mechanisms-of-heat-transfer), and lumped thermal storage | [Sublimation terminology](https://goldbook.iupac.org/terms/view/S06069). No freezing, primary or secondary drying process solver or product-specific Rp or Kv. |
| `chemical` | [First-order Arrhenius rate](https://goldbook.iupac.org/terms/view/A00446), thermal storage and a [population balance](https://www.mdpi.com/2073-4352/14/3/234) over a size bin | Use the same face flux for adjacent bins. The incoming and outgoing fluxes cancel in the integrated inventory. Material-specific growth, nucleation and aggregation require separate evidence. |
| `dryer` | [Lewis and Page moisture ratios](https://www.mdpi.com/2227-9717/10/1/118), air–solid sensible exchange and [lumped thermal storage](https://www.cee.msstate.edu/wp-content/uploads/NCEES-FE-REference-Handbook-9-5.pdf#page=129) | The Page coefficient has units of seconds raised to −n. The air and solid receive opposite heat currents. Moisture ratios alone do not account for latent heat or bed hydrodynamics. |
| `compaction` | [Heckel density](https://pmc.ncbi.nlm.nih.gov/articles/PMC5551887/) and [Kawakita volume reduction](https://www.mdpi.com/2227-9717/1/2/67) | The outputs describe different physical quantities. Local pressure in Pa must come from independent machine data. The functions do not convert a roller force into a pressure distribution. |
| `heat` | [Log mean temperature difference and exchanger duty](https://web.mit.edu/16.unified/www/FALL/thermodynamics/notes/node131.html), thermal storage and [equivalent time for one isothermal interval](https://www.mdpi.com/2227-9717/14/1/155) | LMTD handles equal positive differences and rejects a temperature crossing. Equivalent time requires an explicit reference convention. [EMA defines F₀ for saturated steam](https://www.ema.europa.eu/system/files/documents/scientific-guideline/sterilisation_guideline_adopted_en.pdf#page=21). The catalog makes no cycle qualification or sterility decision. |

The biological growth, purification and preservation topics are indexed for scope tracking. The runnable calculations stay separate from those workflows. Equipment family references describe the terminology. The source attached to each executable entry covers the physical or empirical relationship. No individual source establishes its suitability for specific equipment.

## Inspect and calculate

```sh
python -m backend.Research.rl_environment.discovery catalog
python -m backend.Research.rl_environment.discovery catalog --family heat
```

The following JSON actions inspect one family and calculate exchanger heat duty from explicitly dimensioned inputs.

```json
{"tool":"catalog","family":"heat"}
{"tool":"calculate","equation":"exchanger","values":{"UA":3,"delta_lm":2},"units":{"UA":"W/K","delta_lm":"K"}}
```

The result is 6 W. The calculator rejects mismatched unit strings and missing quantities. The lower-level Python `evaluate` method assumes the declared units. Prefer `measured(values, units)` for external inputs.

## Adding machines later

Preserve the source document ID, revision, page and diagram references. Record sensor units, sampling cadence, missing values and timestamps. Distinguish commanded inputs, measured disturbances, fixed ratings, internal states and measured outputs. Document which equation assumptions are supported, which quantities have bounds, what is conserved, which observations are independent, and what remains unknown. Split whole equipment configurations and batches before fitting. Keep an unsupported connection unresolved until its specifications and evidence are available.
