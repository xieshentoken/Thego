# Spatially Varying Thermal-Conductivity Optimisation Workbench — v0.8.1

## Local access and repeatable runs

The release version is defined in `optimizer.__version__`. The workbench serves the same value in the title bar and OpenAPI. For the tested macOS Python 3.12 environment install `requirements-macos.lock` or `requirements-dev.lock` for tests. The unpinned requirement lists describe compatibility. For Colab CPU use `requirements-colab.lock` with Python 3.13 in an isolated runtime. The worker needs gmsh and system libGLU when it meshes STEP. A CHT worker also needs native OpenFOAM v2512. Thego reports the actual cloud environment and leaves an existing session's packages unchanged.

Open the launcher's loopback URL directly. Host and port must match the listener. Writes need a matching Origin or a same-origin Referer. For a trusted non-browser client without either header, set a random session secret of at least 32 ASCII characters in `THEGO_LOCAL_TOKEN` before launch and provide the same value in `X-Thego-Token`. Keep it out of URLs, files and logs. Storage migration and plugin operations may require additional checks. Body limits including multipart overhead are 65 MiB for STEP, 2 MiB for operating/material uploads, 1026 MiB for a mesh pair, 257 MiB for a Run ZIP, 64 GiB for a project archive and 16 MiB otherwise. Existing per-file checks still apply.

Choose **Runs → More → Provenance** for optimisations and CFD checkpoints. Structural analyses have a direct **Provenance** action. New runs store a submission fingerprint, execution information and selected artifact hashes in `run_manifest.json`. Source hashes describe the inputs and outputs at execution time, before any portability edits to exported JSON. A returned cloud bundle can still have a failed thermal audit. Older results show available records and Unknown for absent information. ZIP import preserves these records without changing the original run. Checksums are for comparison and do not certify the origin of imported archives.

In Mechanics, after changing the stress-free temperature, reload STEP properties. Frozen CTE defaults to a secant rebased at the new reference and evaluated at the saved freeze temperature. Instantaneous curves are integrated over that interval. Select **Keep original value** only for a constant approximation. A changed reference invalidates a previously converted card until reimported. Existing saved calculations remain unchanged.

The coolant adapter still rejects fits exceeding 0.5% sampled relative error. Use a narrower validated range that covers the full operating path or explicitly freeze the property. Do not extrapolate a table.

## Projects and saved results

Choose **New project** beside **Project** in the workbench, enter a folder name, then import a STEP or a result ZIP. The project owns the entire case, including the source geometry, case configuration, study inputs and solver outputs. On disk these are under `projects/<project name>/cases/<case ID>/` in the Thego data directory. The stable `cases/<case ID>/` path also opens the same files. Use **Rename project** in the GUI to update the folder and its references together.

**Runs** opens on the active project. Choose another project or **All projects**, expand the case and study, then choose **Open**, **Open fields** or **Audit**. Standalone results appear under their case. CFD audit acceptance and design constraint status are shown separately. Cases created by older clients without a project can be found under **Unassigned** and moved with **Assign to project**.

### Storage and recovery

Open **Storage** in the top bar to inspect a project independently of the active
case. **History** lists saved thermal sources. Other categories expose original
inputs, frozen configurations, tool receipts, results, audit documents and thermal
transfer manifests. Choose **View** on a small JSON file or download the exact
indexed revision. **Refresh** rebuilds the project index. Sizes count file contents,
including APFS shared blocks. They do not predict the space a deletion would release.

- An active calculation owns its workspace. The default **Reanalysis** policy
  prepares a transfer for an accepted, current baseline or verification with
  matching source inputs. It keeps final fields, continuous designs where present,
  distribution tables, the original grid, C/V fields needed for conductivity writeback,
  frozen walls and visualization. The transfer stores original solid cell temperatures,
  topology, per-region interpolation weights and volumes, the projected Kelvin field,
  material fractions, conductivity and audit hashes. Its manifest supplies references
  to other immutable study inputs. Keep the entire project together.
- **Prepare Reanalysis** checks older runs on demand. After a second read verifies
  the transfer, earlier positive integer iterations, processor directories and
  byte-identical solid topology copies can be retired. This ends restart support for
  that checkpoint. Select **Keep full workspaces** before completion to preserve
  restarts. Pending, unaccepted, reference-only and unsupported attempts stay intact.
  Successful Colab uploads can release validated input chunks after verified return.
  Jobs without a complete set of matching receipts retain their inputs.
- **Archive project** creates a separate SHA-256 checked, deduplicated ZIP and locks
  thermal editing. Keep enough free space for this extra copy. The live project
  remains readable for fields and saved-source CalculiX analyses. Later mechanical
  analyses do not change the snapshot. Download the snapshot before restoring.
  **Restore project** verifies the local snapshot and reopens the live project
  with later analyses intact. Existing snapshots stay under `archive/<project ID>/`.
  **Import archive** accepts a trusted Thego project ZIP on a different volume
  with unused project and case IDs. Never import a project from an untrusted source.
  Archives include project-local inputs and material values. Global libraries and
  private connection settings travel only with a full data-volume copy.
- Legacy records without tool versions show **Unknown**. An old design without a
  saved continuous source cannot be regraded. For a shared-mesh voxel verification
  the transfer checks the saved manufacturing-to-element mapping, thermal replay and
  native conductivity. The legacy path for missing heat-load fingerprints is labeled
  `legacy_voxel_full_field_and_native_writeback`. It checks the full cell temperature
  field within 0.0001 K and the energy balance. A transfer can be valid even when
  the design failed its temperature or volume objective.

Open **Storage → Settings → Data location** in the locally launched workbench.
On macOS, **Choose folder…** selects a trusted parent and appends `Thego Data`.
You can also enter the absolute path of a new directory. Check the final path.
The destination must support symbolic links and have space for the full logical
copy. Folder selection and **Check migration** do not schedule a move.

Save edits and finish all jobs, including CLI runs. Check permissions, capacity,
file counts and job state with **Check migration**. A successful check is valid
for ten minutes. **Restart & migrate…** requires a separate confirmation.
The launcher stops the application, checks the destination again, copies the
managed stores (including workspace and private connection settings), and
compares SHA-256 inventories, links, project membership and run counts.
Preflight reports OpenFOAM processor uniform links whose shared time folder
is missing. Those links are preserved verbatim and checked on both sides.
Other broken or external links block migration.
The project index and transient cache are rebuilt as needed. QA is separate.
Progress includes copying, hashing and verification. Brief reconnects are normal.
Keep both disks attached. Reload the workbench after the startup check.

The original stays in place. A failed copy or startup restores the old selection.
A partial target is retained for inspection. Retry with a new folder. If interrupted,
reopen via `launch.command` to recover the original location, then check Storage
and `.command-state/storage-copy.log`. The older **On next launch** option
schedules an offline copy without the interactive restart monitor.
Spotlight privacy exclusions are managed separately in macOS.
The pin at `.command-state/data-root.json`
must match the new volume's `.thego-data.json`. A missing or changed volume
stops launch. Keep an independent backup of the data and this pin.

For an offline move from the application directory, stop the managed service,
run `.venv/bin/python -m gui.storage_root copy "${THEGO_DEST:?Set THEGO_DEST to a new data directory}"`, then
`.venv/bin/python -m gui.storage_root activate "${THEGO_DEST:?Set THEGO_DEST to a new data directory}"`.
Use `init` instead of `copy` to create an empty volume for an import.
`THEGO_DATA_ROOT` selects an initialized volume for one process. To roll back,
stop the service and activate the previous initialized volume. Reconcile newer
edits before switching. SQLite is a rebuildable index. The project folders and
case references remain authoritative. File sharing uses independent APFS clones
on supported volumes, with original files retained elsewhere.

## What's new (v0.03a, v0.03b, v0.04)

**v0.03a: materials, manufacturing voxels and carry-over fixes**
* **Composite models** (`materials.composite_model`):
  * `hj`: Hasselman–Johnson.
  * `dem`: differential effective medium, solved implicitly with exact derivatives.
  * `sample`: a closed-form fit of `k_d,eff` to one measured composite, using HJ or DEM.
  * `lfa_table`: measured `(v, k)` points through a monotone PCHIP.
  All four work for parametric and STEP cases.
* **Porosity** uses `porosity_max·(v/porosity_reference_fraction)^n` on the composite branch.
  New material settings use an 80 vol% reference. Legacy cases retain their saved loading basis.
* **Thermal and mechanical properties per cell:** ρ, ρc_p (polynomial `c_p(T)` with exact enthalpy) and the Turner CTE. The CSV reports density, specific heat and CTE. The VTK also includes volumetric heat capacity.
* **Design voxels** (`manufacturing.design_voxel_size_mm`):
  * One design variable per manufacturing voxel, independent of the PDE mesh, with a piecewise-constant prolongation.
  * Voxels are split at gaps, so a voxel never spans two fins or two solids.
  * Small voxels are merged into their neighbours.
  * A voxel-lattice Helmholtz filter smooths the design.
  * Gradients are exact through all of this.
  * Works with the FV, CAD and OpenFOAM backends.
* **RVE check:** the design scale must be at least `min_rve_diameter_ratio × d`, using the largest known particle diameter across the design solids. Sample and LFA models without a diameter do not contribute to the particle-size check. `rve_policy` is `warn`, `error` or `off`.
* **D1:** linear steady problems factorise the system once and reuse it for the adjoint.
* **D2:** in Problem 1, Stage 0 raises the KS β until `T_KS − T_max` at the best design is small. Set `optimization.ks_beta_max` to limit tightening. With no explicit cap, steady cases retain their original tightening behavior and transient cases use a cap of at least 50 1/K. The damped shift can take over when a cap limits tightening. Acceptance is always judged on the true `T_max`.
* **D3:** Set `manufacturing.min_mesh_size_mm` to enable local refinement of thin STEP chip and TIM layers. STEP meshing also reports tetrahedron aspect-ratio warnings.
* **D4:** the air-side bulk heating uses the fin-channel height only. A plate without fins gets no bulk heating unless `exterior.duct_height_mm` is set.

**v0.03b: transient analysis**
* **Time stepping:** `analysis.type = "transient"` uses Backward Euler on the enthalpy, so energy is conserved to round-off.
* **Power waveform** (`power.waveform`): `constant`, `pulse`, `periodic_pulse` or `piecewise_linear`. Each step uses the mean power integrated over that step.
* **Start state:** uniform, or the steady state at a baseline power.
* **Objective:** a space-time KS over the chip cells and the time steps, with weights `Δt/τ`. The weighted aggregation converges with time-step refinement. The final feasibility check uses the true peak in the selected window. `ks_window_start` excludes early times.
* **Exact discrete adjoint:** a reverse sweep that includes the heat-capacity sensitivity and the adjoint of the steady start. The LU factorisation is reused for each distinct Δt when the problem is linear.
* **Stage 0:** sweeps uniform designs to find the best bound. Under short pulses diamond's lower ρc_p can make *more* diamond hotter, so the best bound is not always `v_max`. Repairs use signed sensitivities.
* **Outputs:** `transient_trace_<mode>.csv` (t, power, T_max, T_KS per step), an energy balance in the summary, and a trace chart in the GUI.

**v0.04: temperature-dependent properties and OpenFOAM transient**
* **Temperature dependence:** `k_d,eff(T) ∝ (T_ref/T)^n` and `k_Cu(T)` linear, plus `c_p(T)`. These are solved with Newton (the Jacobian is nonsymmetric), with an exact adjoint for both steady and transient runs (Python FV and CAD backends).
* **`gradThermalOptFoam`:**
  * Reads κ(v) and ρc_p(v) as C¹ cubic-Hermite tables generated from any composite model.
  * Runs the transient Backward-Euler loop, the space-time KS and the reverse adjoint sweep.
  * Writes `transientTrace.dat` and `T_end`.
  * Uses GAMG for the thin TIM layers.
  * Temperature-dependent properties still need the Python backend; the OpenFOAM backend refuses them with a clear error.



Optimises the internal 3D distribution of diamond powder, given as a local volume fraction
`v_d(x)`, in a fixed-geometry Cu heat sink. The heat path is chip → TIM1 → heat sink, with
forced-air convection and radiation outside.

The implementation follows `docs/spatially-varying-thermal-conductivity-optimization-workbench.md`:

* **Material model:** Hasselman–Johnson composite conductivity with the Diamond/Cu interfacial
  resistance, its analytical derivative, and a mandatory critical-diameter pre-check.
* **Objective:** a smooth peak junction temperature (KS aggregation over the chip).
* **Problem 1:** minimise the diamond volume while meeting the peak temperature limit `T_max ≤ K_j`. The design is continuous.
* **Problem 2:** minimise `T_KS` subject to `V_dia ≤ V_budget`, with discrete levels reached by
  multi-level Heaviside projection and β-continuation 2 → 4 → 8 → 16.
* **Optimiser:** Helmholtz PDE filter, exact discrete adjoint, standalone MMA.
* **Solvers:** a custom OpenFOAM solver `gradThermalOptFoam`, plus a numpy/scipy reference solver
  that discretises the identical problem.

```
optimizer/                    Python package
  materials.py                HJ / DEM / sample fit / LFA table, porosity, rho, c_p(T), CTE, kappa(T); exact derivatives
  config.py                   JSON config (geometry in mm, rest SI), defaults, validation
  geometry.py                 parametric chip/TIM1/finned sink -> block lattice + cellZones, power map
  exterior.py                 Stage 0 frozen exterior h(x), T_ref(x), emissivity (correlation | uniform | csv)
  projection.py               multi-level smoothed Heaviside projection, snapping, grayness
  ks.py                       KS aggregation (+ space-time KS for transients) and gradients
  voxel_map.py                manufacturing design voxels wrapping any backend; RVE diagnostics
  cad_fem.py                  STEP/tetra P1 FEM backend (steady + transient, kappa(T))
  backend.py                  backend interface (evaluate x -> T_KS, V_dia and exact gradients)
  fv_backend.py               Python reference FV solver: Newton primal, adjoint, Helmholtz filter
  openfoam_backend.py         drives gradThermalOptFoam; writes blockMeshDict / dicts / 0 fields
  openfoam_io.py              read/write OpenFOAM ASCII fields and dictionaries
  mma.py                      standalone MMA (Svanberg), one constraint, dual by bisection
  mma_driver.py               Stage 0 pre-checks, Problem 1 / 2 loops, Stage 2 quantise + verify + BOM
  vtk_export.py               legacy VTK writer (ParaView), no VTK dependency
  run.py                      CLI
solver/gradThermalOptFoam/    OpenFOAM C++ solver (Make/files, Make/options, *.C, *.H)
cases/demo_heatsink_3d/       config.json + generated system/ dictionaries + Allrun scripts
cases/demo_pulsed_3d/         transient pulsed-load demo on 2 mm design voxels
gui/                          web GUI: FastAPI server (server.py) + static single-page app
tests/                        pytest suite
```

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.lock

# Python reference backend (no OpenFOAM needed)
.venv/bin/python -m optimizer.run --config cases/demo_heatsink_3d/config.json --mode problem1
.venv/bin/python -m optimizer.run --config cases/demo_heatsink_3d/config.json --mode problem2

# OpenFOAM backend (source OpenFOAM first)
(cd solver/gradThermalOptFoam && wmake)
.venv/bin/python -m optimizer.run --config cases/demo_heatsink_3d/config.json --mode problem2 --backend openfoam

# tests
.venv/bin/python -m pytest tests
```

Each run writes these files to `cases/demo_heatsink_3d/results/<mode>/`:

| file | content |
|---|---|
| `run_<mode>.log` | full log: Stage 0 bounds, one line per iteration |
| `history_<mode>.csv` | convergence history: `T_max`, `T_KS`, `V_dia`, objective, constraint, change, grayness, β |
| `result_<mode>.vtk` | final verified design for ParaView: `vd_phys`, `vd_optimised`, `T`, `lambda`, `kappa`, `dTKS_dvd`, `zone`, `q` (OpenFOAM backend: the `foamToVTK` tree) |
| `vd_final_<mode>.csv` | per-cell `x, y, z, V, vd, T, kappa` (hand-off to CalculiX / CHT, see spec §4) |
| `summary_<mode>.json` | Stage 0 bounds, optimised and verified results, constraint status, BOM (diamond/Cu volume and mass, composite volume per level) |

Other CLI options: `--backend python|openfoam`, `--max-iter N`, `--out DIR`, `-v`, and
`--write-openfoam-case DIR`. The last one only writes `blockMeshDict` and the other dictionaries.

## GUI

On macOS, use the `.command` files in the parent folder after completing the Python environment
setup above. Double-click `launch.command` to start the workbench and open `http://127.0.0.1:8766/`.
Use `abort.command` to stop the server or `restart.command` to start it again. Either command
interrupts an active calculation. Use **Stop** in the workbench to stop after the current iteration.
From a terminal, `THEGO_PORT=8767 ./launch.command` selects a different port and
`THEGO_NO_BROWSER=1 ./launch.command` starts without opening a browser.
Server output goes to `local_enhance/.command-state/server.log`.

You can also run the original entry point from `local_enhance/`.

```bash
.venv/bin/pip install -r requirements-macos.lock
.venv/bin/python -m gui                       # opens http://127.0.0.1:8765
```

The GUI is a local single-page app: FastAPI on the back end and plain HTML/CSS/JS on the front
end, with no build step and no CDN. It works offline.


* **Sidebar:** brand, case, question and numbered parameter sections, with the single primary
  action, *Run*, at the bottom. Pick a case, switch between Problem 1 and Problem 2, and edit
  everything in `config.json` in grouped sections. A live material check shows `k_d_eff`, `d_crit`,
  `κ(v_max)`, the ratio `k~`, and the Hasselman–Johnson curve. Mesh size and die heat flux update
  as you type, and invalid input is flagged before you run.
* **KPI tiles:** junction temperature placed on the pure-Cu → full-`v_max` range (with the `K_j`
  tick), diamond volume and mass against the budget, constraint margin, and progress through the
  β-continuation.
* **Uniform vs optimised layouts** in **Overview** plots the peak chip temperature in °C against
  the diamond volume percentage of the eligible design region. Open a finished Problem from **Runs**.
  The curve joins solved uniform material fractions. A marker shows the verified layout at its actual
  diamond volume after any quantisation or repair. Each dashed gap is labelled with the uniform peak
  minus the optimised peak in kelvins. The equations below the plot show both temperatures at the
  same diamond fraction. Positive values mean the optimised layout is cooler.
  Compatible runs can show both Problem markers. Use the arrow keys on the plot or open **View data**
  for the individual readings. Frozen-wall results use the recorded solid solve and wall conditions.
  Open the separate OpenFOAM checkpoint in **Runs** for its coupled CFD result.
* **Problem 2 budget:** enter a volume percentage of the selected Design parts. The workbench shows
  the equivalent mm³ and the full-loading capacity for the eligible mesh region. For STEP, the
  reference is the sum of the selected net solid volumes. A Z limit reduces the eligible region
  and its capacity. Saved results show the diamond volume and its share of the Design parts.
* **Convergence charts:** `T_KS`/`T_max` and diamond volume per iteration. They show the
  continuation stages as bands and the bounds, `K_j` and budget as reference lines. The crosshair
  is synced between the two charts, with a tooltip.
* **3D view:** the diamond distribution as voxels with `v_d` ≥ threshold, colour-coded, inside a
  crease-edge outline of the Cu heat sink. Drag to orbit, scroll to zoom. It updates live during a
  run.
* **Field slice:** top, front or side sections of `v_d`, `T` or `κ`, using true cell dimensions.
  Hover a cell for its values. The airflow direction and chip footprint are marked.
* **Record:** live log, a table view of all iterations (with a sticky first column), and summary + BOM.
* **Live-run bar:** while a job runs, a floating pill at the bottom shows a progress ring,
  iteration, `T_KS` and diamond share, plus *Log* and *Stop*. After the run it briefly shows the
  verified result.
* **Expand:** every chart and viewer can be expanded to fill the window. Press `Esc` or click
  outside to shrink it back.
* **Runs:** reopen any previous run from disk, whether it came from the GUI or the CLI.
* **Help for newcomers:** see *Learning the tool* below.
* **Themes:** light and dark are designed separately rather than auto-inverted. Each field uses a
  single-hue sequential ramp (blue for diamond, copper for temperature, green for κ).

### Design system

The UI follows the "Swiss Editorial" spec in `docs/ui-ux-design-standards-and-design-vocabulary.html`.
The spec's numbering is referenced in comments throughout `gui/static/app.css` and `app.js`.

* **Tokens (Part C)** use the spec's paper and ink neutrals, spacing, radii, elevation, z-layers
  and easing. The workbench uses a navy accent in light mode and a lighter blue in dark mode.
* **Foundations (A1–A4):**
  * Type: Newsreader/Georgia serif for headings; Inter/system sans for UI text; mono for
    overlines, metrics, units and logs. The scale runs from 44 down to 11 px.
  * Text: 65ch reading measure, `text-wrap: balance` on headings, and tabular numerals for every
    live value.
  * Desktop headings use weight 600. Subscripts and superscripts use the 11 px micro size.
  * Spacing and sizing: a 4/8 px rhythm. Standard desktop buttons, inputs, and selects are 40 px.
    Compact controls in groups and inline row actions use 32 px.
  * UI numerals use tabular spacing, including in elements styled with the CSS font shorthand.
  * Concentric radii, for example the mode card is 14 = 10 + 4 and panels are 20 = 12 + 8.
  * One primary action per view, and `:focus-visible` rings.
* **Patterns used:**
  * 01 sticky header: flat at 64 px, frosted at 48 px after 12 px of scroll
  * 02 floating live-run bar
  * 05 sticky column in the iterations table
  * 06 viewport flip for tooltips and the runs menu
  * 07 easing tokens
  * 08 directional motion for tabs, lessons and tour steps
  * 09 snappy spring for the 3D view reset
  * 10 staggered lists
  * 11 press state on all buttons
  * 12 shared-element expand of panels
  * 13 origin-aware popovers
  * 14 hover-revealed row actions, with keyboard and touch fallbacks
  * 15 loading *Run* button: idle → loading → started/failed → stop
  * `prefers-reduced-motion` is honoured everywhere.
* **Patterns not used:** 03 card stack and 04 drag lift. Nothing in the app stacks or is dragged
  as an object.
* **Style checks:** `tests/test_ui_spec.py` checks selected stylesheet declarations for design
  tokens, control sizing, tabular numerals, and reduced motion.
* **Fonts:** no fonts are downloaded. Install Newsreader, Inter and JetBrains Mono locally for the
  exact look; otherwise the stack falls back to system fonts.


### Learning the tool (for new users)

* **Learn** at the top right opens two English tracks. Press `?` to toggle the guide and `Esc` to close it.
  Progress stays in this browser. Existing lesson completions carry over. Use the chapter selector
  on narrow screens.
* **Quick Start** covers the workbench, a guided demo, troubleshooting and a searchable glossary.
  **Replay tour** starts the 14-step tour. Use the arrow keys to move between controls.
  Under **Your first run**, **Load guided demo** switches to `demo_heatsink_3d` in a project that
  contains it, selects a coarse 2 mm mesh and waits for **Run**. The results tour then covers the
  indicators, convergence, layout, slice and verified summary. **Reload current case** restores
  the saved settings.
* **Detailed Guide** contains 15 illustrated chapters on the models and equations, followed by
  **an illustrative case study**. Follow the STEP setup, compare fields and try the
  temperature precheck. The guide uses illustrative values and runs entirely offline.
  It makes no changes to your projects and submits no jobs.
* **ⓘ help:** next to every parameter, results tile and panel. Each explains in plain language
  what the item is, its typical values, and what changing it does. A test checks that every field
  has help text.

Runs started from the GUI are written to `cases/<case>/results/gui/<timestamp>_<mode>/`, together
with a `config.json` snapshot. Only one run executes at a time; *Stop* takes effect after the
current iteration.

### Manage saved results

Open **Runs** in the top bar. **Rename** changes the run's display name. Its path and the case
name stay the same. **Delete** previews the saved result files and moves them to macOS Trash.
In shared result folders the other mode and shared inputs stay available.

Choose **Export ZIP** beside a run to download its configuration, fields, convergence history and
available VTK, log and transient files. STEP archives include the original STEP, its preview data,
and the saved tetrahedral mesh. The ZIP can be opened directly with **Runs → Import results**.
Case-local CSVs referenced by a cooling configuration are included when available.

For runs with a **Design voxel size** configured before solving, choose **Download manufacturing
CSV** in **Summary**. Each row identifies one final design voxel and its volume-weighted centre in
millimetres in the model coordinate system (the original STEP axes and origin for CAD runs).
The CSV gives the occupied mesh volume and solid material volume in mm³, the diamond volume
fraction in the solid material, and the porosity-adjusted diamond mass in grams. Voxel IDs match
the per-cell field and VTK export. **Export ZIP** also includes the manufacturing CSV when present.

To assemble a ZIP manually, put the results for one case in each ZIP. For a parametric result,
zip the result folder with `config.json`,
`summary_problem*.json`, `history_problem*.csv`, and `vd_final_problem*.csv`. If `config.json` is
only in the case folder, zip that folder with its `results/` tree. For a STEP case, also include
`source.step`, `step.json`, `step_surface.npz` and each run's `cad_mesh.npz`. The workbench saves
a separate case copy and lists its results under **Runs** immediately. Imported results open
from the saved fields without a new solve. The upload limit is 256 MiB per ZIP.

### Manage cases

Use **Rename case** beside the case selector to change the display name. The case ID and the paths
to its source files and saved runs stay the same. **Delete case** previews the case folder, local STEP, results,
CHT files and associated completed local Colab jobs. Connection settings stay in place.
To remove an entire project including its local snapshots, open **Storage → Projects → ••• →
Delete project**. Restore an archived project before editing it. Active or unresolved jobs
block removal. **Storage → Unused files** lists old internal trash and orphaned terminal
Colab caches for individual review.

**Move to Trash** sends a single named folder to the macOS system Trash.
If macOS refuses the operation the workbench rolls back. No permanent deletion is attempted.
To recover a folder, use **Put Back** in Finder, then **Storage → Unused files → Refresh →
Restore**. Keep the folder and Restore.json intact. Restore a parent project or case first.
Recovered legacy files go into a visible Recovered folder in Thego Data.
Conflicting files are never overwritten. Disk space remains occupied until you empty Trash.

### STEP cases

Choose **Import STEP** next to the case selector. The workbench stores the original file and its
SHA-256. **Configure STEP** becomes available when an imported case is selected and opens its own
workspace in the results pane. **Download STEP** returns the original bytes. The Python backend
meshes the CAD volumes with Gmsh and solves steady
conduction using linear tetrahedra. Touching volumes share a conforming mesh. Overlapping volumes
and assemblies without a face-connected heat path are reported during meshing.

New cases start at **0–80 vol%** composite loading. Problem 2 starts with **0%, 40% and 80%**.
In **Optimiser**, choose the composite minimum and maximum in vol% and independently select
**Allow 100% pure diamond inserts** when the part can accept a dense diamond insert.
With a 20–65% composite range and inserts enabled, **filled** permits copper, 20–65%
composite or an exact 100% insert. **All** permits 20–65% composite or a 100% insert.
Use a 0% composite maximum and enable inserts for a copper-or-diamond layout.
In Problem 1 the final recipe list is optional. In Problem 2 specify discrete recipes.
For example, enter 0%, 30%, 65% and 100% to offer three base/composite grades and one insert.
Selecting 100% alone requires enough diamond to fill the entire eligible volume.

An insert uses the part's intrinsic diamond conductivity, density, heat capacity and expansion.
It occupies the full eligible voxel volume and contributes zero copper mass. The LFA table
only needs to cover the composite range; the insert uses its own properties.
The limits apply to manufacturing voxels when
a voxel pitch is set, and to eligible mesh cells otherwise. Fixed parts and cells above
the design Z limit are outside the design domain.

Problem 1 verifies the peak temperature of the final manufacturable distribution.
Problem 2 verifies its discrete recipes and total diamond budget. With **all** selected,
the minimum diamond volume is the lower limit times the eligible solid volume.
The result records the allowed range, the actual local range and the volume-weighted
mean. The 3D threshold controls visibility. Opening an older run uses its saved inputs.

Assign **Chip**, **TIM1**, **Design heatsink**, **Fixed solid**, or **Coolant volume** in the part
table. For a design heatsink, optionally enter a **Design Z limit** in the original STEP coordinates
(`cad.parts.<id>.design_z_max_mm`). Both optimisation modes restrict filler to tetrahedra with all
four vertices at or below that plane. The remaining cells retain their zero-filler matrix properties
and participate in heat transfer. Leave the field blank to optimise the whole part.
The role and composite model determine which parameters are editable. Selecting a part or
focusing one of its fields highlights it in the preview. Use **Scroll columns** below the table
to reach parameters on the right while keeping the part names in view. The preview toolbar controls
pan, rotation, zoom, opacity, reset, view presets and role visibility. The projection buttons switch
between orthographic and perspective at the current camera position. **Results** returns to the
optimisation view.

The STEP setup page puts the preview beside the independently scrollable material settings
on wide screens. The STEP parts table spans the page below them. **Find a part** filters by
part name, role, or selected card. Enter material values directly, use **Use defaults**, or pick a local
card in the **Material card** column after **Role**. The menu shows each card's name and short
description. For a design heatsink, choose Matrix, Filler or Effective in the review. The header's **Save setup**
shows whether the case has unsaved changes. Use it to
persist the chosen card ID and the values used by the case. Saved cases can run offline.
TIM contact resistance uses the modelled thickness in the table. Review the card's measurement
conditions and confirm the selected properties with **Review assignment**.

### Material library

**Material library** beside Project opens the shared library even without an active case.
Choose **New material**, enter the name, evidence and thermal properties, then save.
The three main properties accept constants, temperature/value tables and polynomials in
`T − T_ref` (K, SI). **Additional properties** holds directional conductivity, emissivity,
TIM resistance and thickness, composite inputs or liquid viscosity. Use a matching role
and composite model. **Edit as new version** creates a new card. Duplicate starts a separate
lineage. Archive hides a version from new selections. Restore it from the Archived filter.
The Recent filter lists the ten most recently created cards. **Export JSON** includes curves
and source metadata. Library files live in `plugin/data/thermal_registry/profiles/`, separate
from projects. Existing cards are read in place. Older thermal records retain schema 2.
New functions and mechanical properties use schema 3. Keep the originals if rolling back.

**Property editor** adds fluid, solid, composite and mechanical properties independently.
Enter the units shown in the selector. Choose **Add / update property** before moving to the
next property. Inspect the graph and read the value at a temperature in K. The editor supports
tables, cubic or lower polynomials, power laws, exponential correlations, grids, and restricted
expressions of T and Tref. **Fit table** retains the original measurements. **Derive μ** uses
ρ and kinematic viscosity (nu_kin) on their common temperature interval at one concentration.
Recalculate after changing either input. The sampled error limit for fitting and conversion is 0.5%.

**Import CSV** accepts UTF-8 files up to 1 MiB and 1,000 rows. Download the template,
map the columns and explicitly review the converted values. Each row needs a unique name
and at least one property. Optional fields include category, kind (solid or fluid), description
and source. Use the unit in the mapping selector. Density in g/cm³ and Cp in kJ/kgK are
converted to SI. Blank source defaults to CSV. A sample header is
`name,category,kind,k_W_mK,rho_kg_m3,cp_J_kgK,source,viscosity_Pa_s`.
Skip existing names by default or select new versions before preview. Fix invalid rows
before confirming. A change to the matching library versions requires a fresh preview.
This template imports constant materials globally. The separate **Import material CSV** command
in STEP parts fills the bound CFD regions of one setup.

**Table templates** provides six CSV headers. Select several files together or a flat ZIP
with the exact filenames. See the [worked examples](../SPEC.md#csv-examples) to prepare your own CSV tables. Use `materials.csv` for
identity and constants, `properties.csv` for measured points and `correlations.csv` for
formulas. Optional files cover plasticity, composite references and sources. Temperatures
use `T_K` or `T_C`. For a coolant concentration grid use `mass_fraction` or `volume_fraction`
in place of `fraction`. For a supplementary file alone, preview once, select the source
revision for each material ID and preview again. Only supplied properties change in the
new revision. Check source rows and curves before confirming. The old revision stays usable.
When opened from STEP, leave **Review for selected parts after import** checked to proceed
directly to part selection. Cancelling assignment leaves the imported cards in the library.

Connect using **Connection settings** and a Viewer API token from Thereg's
**Accounts and tokens**. Use HTTPS outside loopback. The optional managed settings
`THEGO_REGISTRY_URL` and `THEGO_REGISTRY_TOKEN` take precedence over the locally saved
connection in `.plugin-state/`. Choose a Thereg entry, inspect an active approved revision,
then import it. Thego checks the registry URL, ref and hash again when saving, converts
temperature axes from Celsius to kelvin, and maps in-plane k to X/Y and through-plane k
to Z. Check orientation before applying. Unsupported fits need a local card. The STEP
**Material database → Thereg references** panel remains available for manual supplements.
**Check Thereg updates** lets you inspect other approved revisions without updating cases.

In **Configure STEP**, click a visible model face or choose **Browse library…** in a row.
For multiple parts, check rows or filter by role/name and use **Select visible** and
**Choose material**. In **Review assignment**, each part and property starts at **Keep**.
Select **Constant** for a supplied scalar, **Freeze at K** to sample once, or **Vary with T**
to follow local temperature. Use a row or the visible-row buttons for bulk changes.
The preview also includes changes on hidden rows. Check the previous value, source,
temperature, solver stage and any dependent fields before **Apply material**. Removing
directional overrides or replacing an effective grid requires an explicit choice.
Use **Undo assignment** to revert the last unmodified draft change. **Copy material**
replaces the complete material on matching roles and models after confirmation.
**Check materials** locates missing inputs. **Save setup** pins the values, individual
`cad.parts.<id>.bindings` and any STEP thermal curves. Reopen without the library or Thereg.
An import, a new revision or an archive action never updates existing cases or runs.

Isotropic fixed solids, chips and TIMs support k(T) and integrated transient ρ(T) Cp(T).
A frozen value retains its sampling temperature. If you change the case reference temperature,
review active curves again to refresh their reference scalars. Strict steady CFD requires
fixed thermal properties. Directional conductivity uses fixed axes. Use HJ or DEM for
temperature-dependent design constituents, or supply an effective T × filler fraction grid.
A frozen grid retains its fraction dependence. Pure filler is a separate endpoint.

For shared liquid cooling, assign k, ρ, Cp and μ to the matching liquid body. Save and
preview the operating file again after changing the coolant. Check the inlet values and
the sampled errors of any polynomial conversion before preparing the mesh. The operating
file controls flow, solids and boundaries. Air rejects liquid cards. A prescribed wet-wall
run uses its archived boundary. Existing studies retain their original inputs.

For structural analysis, **Link mechanical card** on a saved solid imports a verified
mechanical revision into a new draft. Confirm the secant CTE reference. You can also
supply E, ν, CTE and hardening data directly. In Thermal stress → Materials, choose
**Use saved STEP properties** per solid, review the stress-free temperature, constraint
and material tables, then solve. A changed reference requires a fresh conversion.
Download the analysis-specific `solve.inp` with its results. The standalone engineering
export retains its demonstration template. Fraction-dependent plasticity is blocked.
Use the mechanical editor directly for advanced cards. Global-axis orthotropic elasticity
uses isotropic thermal expansion. Norton relaxation is limited to the local single-step
1 s hold with no contact or plasticity.

A design heatsink uses the matrix and filler
properties or a measured composite conductivity at a known filler volume fraction. The latter
fits an equivalent filler conductivity in the Hasselman–Johnson model. Only design heatsinks
participate in the optimisation. A TIM can include an additional contact resistance using its
physical thickness. Enter powers for all chips individually or set shared total chip power in
**Heat load**. **Save setup** makes the settings available after reload and through the existing
`python -m optimizer.run --config cases/<case>/config.json --mode problem1|problem2` entry point.

For dry cases, exposed heatsink surfaces use the frozen uniform coefficient or a face-data CSV.
If the model contains coolant, use **Cooling boundary → csv** with the `x,y,z,h,Tref` data from a
separate baseline CHT calculation. Coordinates are in metres in the STEP coordinate system,
`h` in W/(m²·K) and `Tref` in K. The conduction solve applies this boundary to shared coolant
walls, including wetted fixed solids. Flow, pressure drop and coolant temperatures are computed
by the baseline solver. Check the mesh and thermal inputs before using predicted temperatures.
CAD runs retain their tetrahedral mesh alongside the results and export cell fields to CSV and VTK.
Selecting a STEP case restores its latest saved result while keeping the case setup editable.
The workbench remembers the selected case when you reload the page. Open an older result from **Runs**.
The 3D view shows tetrahedra at or above the fraction threshold, with the copper boundary as an
outline. A named fixed cover can be hidden, translucent or solid. Drag in any direction to rotate
the perspective view, Shift-drag to roll, and double-click to reset. The first top section is placed
inside the design heatsink where the saved distribution is strongest.

#### Compare isolated diamond regions

Open a finished steady Python STEP optimisation and choose **Design → Island impact**.
The workbench restores the saved voxel grid, material configuration and thermal boundary,
then reproduces the original peak junction temperature, KS temperature, diamond volume and mass.
New STEP results also retain a fingerprint of the thermal loads applied to the mesh.
Reopening an older result requires its original run configuration, mesh, manufacturing CSV and boundary.

The threshold groups manufacturing voxels that share actual tetrahedral faces. The largest
connected volume is labelled **Main region**. Pick another region from the list or click its
projected voxel centres. Set the fraction, remove the region, grow one face-adjacent layer,
or trim an end along a STEP axis. An axis trim takes centres within half the nominal pitch
of the extreme centre. **All exposed edges** removes region voxels that touch a design voxel
below threshold. Each preview starts from the saved distribution and respects its design domain.

**Keep total diamond mass** balances a removal or fraction edit against the adjacent outer layer,
growth against the original region, and trimming against the retained region. Discrete results
use only the saved levels. The preview reports insufficient capacity or an unavailable discrete
match. Accepted mass error is at most the larger of 1 ng and one hundred-millionth of the original mass.

**Evaluate peak temperature** solves solid conduction with the saved wet-wall conditions.
Compare peak change in mK, diamond mass in g and the remaining Problem 1 temperature margin
or Problem 2 volume budget. Positive temperature changes indicate a hotter peak. Results are
compared with the original design independently. Repeated evaluations reuse the current mesh
and recently calculated layouts in memory. The comparison table stays available in the same browser tab when switching runs or reloading the page. A change to the run inputs starts a new table.

#### Export an engineering package

Open a finished steady Python STEP run with manufacturing voxels. Choose **Design → Export
original design**, or open **Island impact**, select **Remove island**, and choose **Evaluate
peak temperature → Export evaluated change**. Select one or more formats and download the ZIP.
The package records the replayed temperature and material totals, changed voxels, and file hashes
in `manifest.json`. It also contains the selected distribution in `manufacturing.csv` and
the imported geometry in `reference/source.step`.

- **STEP material regions** provides `step/material_regions.step` and region tables.
  Design-region boundaries follow the tetrahedral mesh, including faceted surfaces along
  curves. Fixed geometry and heatsink geometry above a design Z plane retain their CAD surfaces.
- **OpenCFD v2512 · solid conduction** runs with `./Allrun` from the extracted `openfoam` directory
  after activating OpenCFD OpenFOAM v2512. It solves steady solid conduction with the saved,
  prescribed `h` and `Tref` on the cooling boundary. This export supports isotropic,
  temperature-independent conductivity and requires radiation to be disabled.
- **CalculiX thermal stress** runs with `ccx -i thermal_stress` from the extracted `calculix`
  directory. The deck transfers nodal temperatures into a linear elastic, perfectly bonded
  solid assembly. Supply Young’s modulus, Poisson ratio, thermal expansion, stress-free
  temperature and STEP-coordinate restraints. The demonstration values and automatic 3-2-1
  point restraints illustrate the workflow. Engineering assessment requires properties and
  restraints for the actual assembly.

#### Thermal stress from solid temperatures

Open a saved steady Python STEP design without manufacturing voxels. Choose
**Design → Thermal stress** and select the final design, its saved continuous
design when present, the linked accepted copper baseline, or a verification
belonging to that exact recipe. You can also use **Runs → Open fields → Thermal
stress** on an accepted current OpenFOAM baseline or verification. A baseline
uses zero diamond and needs no prior optimisation. Archived attempts, test-only
checkpoints, unsupported meshes and missing source data cannot supply loads.

For the standalone export, use **Export deck**, choose mechanical properties
and supports, then **Download ZIP**. The ZIP
includes the STEP, element fractions in `material.csv`, nodal Kelvin values in
`temperature.csv`, `calculix/thermal_stress.inp` and a schema 2 manifest. The
existing voxel package retains schema 1. The export does not run CalculiX.

Thego design temperatures come from steady FEM replay. Legacy Colab nodal
load hashes can differ locally. This path requires a matching archived stage,
materials and wall inputs, plus replay of all saved cell temperatures within
0.0001 K and checks on conductivity, fractions and energy. Both hashes and the
check method appear in the manifest. Without this evidence the export stops.

OpenFOAM sources use solid internal fields only. Shared tetrahedra use verified
native cell IDs. Strict four-child meshes use unique subdivision identities with
reference centroids and actual volume weights. The mass-lumped projection joins
coincident mesh nodes under a perfect-bond assumption. The manifest reports
coverage, peak values, pre-join interface spread and errors after interpolating
back to the source cells. These diagnostics do not certify mechanical accuracy.
Use real assembly properties and restraints for engineering work.

#### Structural analyses and design studies

**Thermal stress → Study** creates an independent analysis in the same project.
Install CalculiX on PATH or set `THEGO_CCX` to an absolute executable. For
a saved design, **Colab CPU** accepts a named signed-in Colab CLI session
with `ccx` installed. It uploads the generated deck including coordinates,
materials, loads and temperatures. The original STEP stays local. Reopen
the analysis from the same case and choose **Reconnect** after a disconnect.
Recovery requires the same VM, request, deck and parent. New searches and
independent verification run locally. The latter needs the existing strict
CHT workflow and OpenFOAM runtime.

- **Material library → Mechanical cards** stores local, content-addressed
  revisions. Assign them per solid in **Materials**. Fill a complete table of
  diamond fractions (0–1) and absolute temperatures (K). E is in GPa, Poisson's
  ratio is dimensionless and secant CTE is in ppm/K. A single temperature row
  is constant. Additional rows bound the full temperature range, including the
  stress-free reference. A single fraction covers only that fraction. Plastic
  hardening points are yield stress (MPa) and accumulated plastic strain,
  starting at zero strain. Strength ratios are diagnostic. The deck supports
  up to 1,000 distinct material grades per solid.
- **Supports** selects planar groups of coplanar mesh facets on each solid
  or individual sloped triangles. Filter the part to expose hidden faces.
  Normal and symmetry constraints require axis-aligned planes. Displacement
  uses mm. Pressure (MPa) is positive inward. Bearing preload (N) applies
  balanced forces between two faces. This approximates clamping without a bolt
  model. Bonding is the default. One conforming interface can be released for
  sliding or friction without changing thermal connectivity. Avoid triple
  junctions. Load steps ramp all loads and temperatures from their references.
  **Save setup** replaces this case's mechanical preset. Archived inputs are
  immutable. A changed mesh invalidates the face selection. Engineering runs
  require explicit material sources and mounting. Demo properties and 3-2-1
  supports serve only to exercise the workflow.
- From a saved final design, compare copper and uniform controls or start
  a separate local search. X and Y reflect about design bounds. Custom planes
  satisfy `nx*x + ny*y + nz*z = offset` with coordinates in mm. Reflected
  design centroids must lie inside the same solid. Nonmatching elements share
  folded grid variables. The reported residual measures equality within these
  groups. It does not imply a perfectly mirrored mesh or thermal field.
  The full model supplies KS thermal gradients. Projection uses actual
  tetrahedral volumes. The budget denominator is the selected STEP part volume.
  Solid diamond inserts are outside this discrete search.
- Problem 1 reduces diamond along a ranked feasible recipe under a temperature
  cap. Problem 2 targets minimum temperature under a budget. Problem 3 tests
  discrete thermal candidates and redistributes material in both directions
  using measured stress. It ranks feasible designs by peak chip temperature.
  A local search cannot guarantee a global optimum. Constraints use raw chip
  principal stress, lid von Mises stress and detrended peak-to-valley warpage.
  Only the diagnostic P99 excludes elements incident on supports. Check
  singularities and mesh sensitivity before interpreting stresses.
- **Runs → Thermal stress** opens the result, its parent, input deck and
  matched comparisons. Fields show surface averages. Raw extrema can lie
  inside the part. Warpage uses a least-squares plane on the chosen face.
  Independent recheck runs a separate OpenFOAM case, transfers its solid
  temperatures and repeats CalculiX. A failed thermal audit prevents a verified
  verdict even when remapped mechanical limits pass. Numerical checks do not
  qualify demonstration materials or fixtures for engineering use.

The new `/api/mechanics` endpoints keep job requests, verified file hashes,
solver outputs and spatial recipes under `<case>/mechanics/<id>/`. The case
preset is `mechanics/library.json`. Global mechanical revisions live under
`plugin/data/mechanics/`. No migration of existing thermal cards, STEP inputs
or previous runs is required.

#### OpenFOAM verification with a shared STEP mesh

Import the assembly with **Import STEP**. In **Configure STEP → OpenFOAM verification
workflow**, select **Review operating file**, check the preview, and select **Generate
shared mesh**. Thego keeps the imported STEP setup and saves the operating file, mesh and
results with the study. Existing strict-grid studies and saved results remain accessible.

Use a JSON operating file with `mode` set to `liquid`, `forced-air`, `natural-convection`,
or `radiation`. Name each solid by its exact STEP body name and provide its `role`, `k`,
`rho`, and `cp` in SI units. Supply `power_W` for heated bodies and `emissivity` for every
solid in radiation mode. All coordinates and mesh sizes use millimetres. The existing SiC
Markdown template is also supported.

- `liquid` uses a STEP coolant body, inlet and outlet face centres, fluid properties,
  inlet temperature in kelvin, and flow in litres per minute.
- `forced-air` uses a STEP air body or an air enclosure, inlet and outlet face centres,
  ambient temperature in kelvin, and inlet velocity in metres per second.
- `natural-convection` and `radiation` use a STEP air body or an air enclosure, ambient
  temperature in kelvin, and a gravity vector. The exterior walls hold the ambient
  temperature. `radiation` adds fvDOM to natural convection.

Run **OpenFOAM baseline**, both Thego optimisation problems, and both OpenFOAM verifications.
Check the **Constraint** column for the independent CFD temperature or diamond-budget verdict.
An accepted CFD checkpoint can show a constraint violation. When available, the viewer opens
the saved temperature, velocity and flow lines for that checkpoint. The liquid and forced-air
views also display the inlet and outlet positions. Shared-mesh verification uses Docker with
the pinned OpenFOAM v2512 image and ParaView's `pvpython` for the result fields.

#### Strict-grid OpenFOAM verification

In **Configure STEP → OpenFOAM verification workflow**, bind the matching OpenFOAM v2512 mesh
archive and Gmsh 2.2 mother `.msh.gz`. The strict-grid archive has the region layout
`case/constant/<region>/polyMesh/` with one fluid region. The mother mesh supplies the solid
tetrahedra for Thego. Both meshes must identify the STEP regions by name. The binding report
records the input checksums and mesh sizes.

Assign the fluid, solid roles and materials in **STEP parts** and select **Save setup**. For
an existing binding, **Load bound materials** brings an older material table into the same
editor. **Import material CSV** fills the editor from a table covering all bound regions.
Review the imported values before saving. Enter explicit chip power and, when radiation is
enabled, each solid’s emissivity. Fixed solids can also carry power. Directional conductivity
overrides the scalar conductivity on the specified axes. The steady CFD workflow snapshots
the saved part values. Subsequent steps use that snapshot, including after STEP parts are edited.

Enter the ambient temperature, gravity, temperature limit, diamond budget as a percentage of the
chosen Design parts, and junction monitors. The baseline snapshots the entered percentage,
reference volume, and mm³ for use by the optimiser and OpenFOAM verification.
For **Problem 1 target**, select an absolute junction temperature or a percentage reduction
of the pure-copper temperature rise above ambient. A 5% reduction at 25 °C ambient with
a 65 °C accepted copper peak gives a 63 °C limit for the optimiser and CFD verification.
For a closed fluid region, the exterior wall is isothermal and no-slip. For forced
airflow, bind a strict mesh with separate `inlet` and `outlet` patches plus the exterior
wall, then enter the mean inlet speed in m/s. The solver converts speed to volume flow
using the bound inlet area, imposes the ambient inlet temperature, and sets the outlet
pressure. The remaining exterior wall is isothermal and no-slip. Both configurations
support fvDOM radiation. With radiation enabled, the duct openings exchange radiation
with black surroundings at the specified ambient temperature.
The auxiliary heat source contributes to heat balance even when it is outside the junction
monitor list. Composite settings come from the saved STEP case.

The toolbar shows the active stage and the latest OpenFOAM iteration reported in the solver
log. Select that status to open the running study. In **Advanced solver settings**, enter the
maximum OpenFOAM iterations. Every five iterations, the workbench checks the last 100 iterations
for junction-temperature drift and OpenFOAM residuals, and checks heat balance at five-iteration
samples. In duct studies the exterior balance includes wall heat, sensible enthalpy
carried through the ports, inlet diffusion and net radiation through both openings.
The duct audit also checks the flow direction, mass balance and achieved mean inlet
speed against the specified value (0.5% tolerance). The default residual threshold is 0.003 for the initial and final energy residual and
the final pressure and velocity residuals. The peak drift and heat-balance defaults are 0.5 K and
2.5%. When all checks pass, OpenFOAM writes a final checkpoint and stops. The workbench audits
that checkpoint, records the actual iteration, and marks results that fail the checks as
**Unverified**, including runs that reach the limit. The baseline transfer and strict-grid
verification use the actual baseline checkpoint.

After **Run OpenFOAM baseline** passes the steady-temperature and heat-balance tolerances, use
**Optimise Problem 1** and **Optimise Problem 2** in the workflow. Either can run first. The
optimiser checks pure-copper replay and its adjoint. Use **Verify Problem 1** or **Verify Problem 2**
after the corresponding design completes to check it on the bound hex mesh.

If Problem 1 stops at precheck or its final design exceeds the junction target, open
**View diagnosis** in **OpenFOAM study** or **Problem 1 · Diagnosis** in **Runs**.
The diagnosis records the saved temperature limit, peak, amount above the limit and stop
reason. The copper and best uniform fields come from the study's frozen-wall FEM.
For a missed final target, the diagnosis also shows the closest eligible iteration and
links to the saved final design. Legacy records identify the historical FEM precheck
peak and link separately to the archived OpenFOAM copper and maximum-loading test fields.

The **OpenFOAM study** section on the results page shows both solvers' stage statuses and the
strict-mesh peak temperature, hotspot, heat balance, diamond volume and constraint checks.
Select a Thego stage there or in **Runs** to open its 3D design, slices and convergence. **Runs**
also lists saved OpenFOAM baselines and verification checkpoints. **Open** displays the fields
when an export is available. Use **T**, **p** or **|U|** to view temperature, static air pressure
in Pa or air speed, and **Air streamlines** to show the saved velocity field's streamlines.
The same field selector applies to the 3D surfaces and the adjustable slice. Use **Audit** to
read the acceptance checks, heat balance and residuals. For a checkpoint without exported
fields, **Open** goes directly to the audit. An **Accepted for test** checkpoint records a test
acceptance. Checkpoints remain available after binding a new study. The opened Thego result
includes its baseline and replay figures in **Record → Summary & BOM**.

To export an audited natural-convection checkpoint for Runs, run the following command with
ParaView's `pvpython`. It reads the reconstructed iteration recorded in the audit and saves
the viewer files beside it. It does not start a CFD solve.

```sh
pvpython --no-mpi --disable-registry postprocess/cht_vtk.py checkpoint \
  cases/<case>/cht-workflow/<study>/<stage>/audit.json
```

The solver job uses the pinned local OpenFOAM v2512 Docker image with networking disabled. The
current runner is serial. Large cases need local disk space for the input copies and CFD fields.

#### Result domains and CHT snapshots

In **Design**, use **Result source** to select an optimisation run or a prepared baseline CHT
snapshot. Toggle the solid parts, cold plate and fluid separately. **Solid visibility** controls
each solid individually, including the aluminium cover. The **Temperature**, **Flow speed** and
diamond-fraction fields use their own legends. A temperature view of a case with baseline port
data marks the inlet and outlet using the CFD patch locations and mean flow directions.

**Baseline streamlines** can be overlaid on an optimisation result. The field and streamline
source labels distinguish the optimisation's solid fields from the CHT flow. A wet-wall CSV
supplies boundary conditions and does not contain the volume velocity needed for streamlines.

The Coldplate fine snapshot at step 166 is archived under `cht/visualization-v1/` with per-region
VTU volumes, display surfaces and inlet-seeded streamlines. The local offline archive tool is
`postprocess/cht_vtk.py`. It runs with ParaView's `pvpython` and reads a saved OpenFOAM case
without running the solver. It preserves cell data in the VTU files and uses compact display
surfaces for the 3D preview. Sections are cut on demand from the archived volumes. Thego finds
`pvpython` on PATH or in the macOS ParaView app, and accepts an executable path in
`THEGO_PVPYTHON` when using another installation.

### Results Analyzer gallery

Open **From project** for A or B. Choose a project at the bottom, or **All** to
search across projects. **Grid** groups records by case and study. **Gallery**
supports horizontal scrolling, arrow keys and previous/next controls. Hover
over a STEP preview for a short rotation when reduced motion is off.

Select a value under **Base**, **P1** or **P2** to open that exact saved result.
The solver heading identifies the metric. Expand the arrow for provenance and
aliases, or **more records** for other attempts. When selecting B, **Suggested**
identifies candidates from A's study and solver. Use **Check match** for the
actual field and selected geometry before subtracting.

The **•••** menu on a local OpenFOAM study opens **Convergence diagnostics**,
**Hide study** or **Delete study…**. **Accepted only** filters individual results
using their own review status. Choose **Hidden studies → ••• → Show study** to
reverse a hide. Visibility is stored under workspace/analyzer-studies. Changed
results become visible again. Hiding never alters a field, link or saved audit.

Deletion applies to the entire study, including stages outside the current filter.
Only explicitly unverified studies without protected dependencies are eligible.
The size preview lists any current binding and preparation records that will move
with the study. Confirmation expires in five minutes. **Move to Trash** uses macOS
Trash. To restore, use Finder **Put Back**, then **Storage → Unused files → Restore**.
A newer binding or occupied path will block restoration to avoid overwriting work.

The optional `preview` digest in `GET /api/analyzer/sources` links to
`GET /api/analyzer/source/{id}/surface/{digest}`. The display packet starts
with little-endian uint32 vertex and face counts, followed by normalized
float32 XYZ triples and uint32 triangle indices. Preview data stays in memory.
Imports and cases without a matching STEP binding remain selectable without
a thumbnail. Saved study, export and field formats are unchanged.

### Analyzer navigation and field help

Hover over a Field or Display control, focus it with the keyboard, or tap
its **ⓘ** button for help. Escape dismisses the explanation. In Scope,
Quantity, Overlay and Observation side, preview the highlighted option
in the menu footer before applying it. Previewing keeps the current plot.
The colour map and overlay describe separate quantities. Principal axes
are unsigned lines. Their colours show sign and their lengths scale with
absolute principal values. Non-unique axes are suppressed. In Difference
mode the axes come from the tensor difference σB − σA. For vector
magnitudes the colour shows ‖vB‖ − ‖vA‖, while arrows show vB − vA.

The amber **!** beside opacity
opens result notices. Escape or a click outside closes them. Load errors
remain visible. Exported reports retain the notices.

**Display → 3D navigation** defaults to **Auto**. WebGL 2 draws opaque
triangle surfaces during orbit, pan and wheel zoom. The status beside the
selector shows the navigation backend. Hover over CPU for the fallback
reason. Select **CPU only** to disable acceleration. Slices, transparency,
mesh edges, point clouds and surfaces over the 128 MiB upload budget use
the CPU, as do browsers without a working WebGL 2 context.

**Display → Show arrows** controls vector overlays. For temperature, first
enable **Field → Heat flux arrows** to load the vectors when available.
The two controls and the slice switch stay in sync. **Keep while moving**
uses CPU visibility checks during navigation and can reduce frame rate.

By default arrows and probe annotations return when navigation stops.
GPU previews can differ at triangle edges. Final images, probe selection
and exports use the existing full-resolution CPU rendering. View links
retain CPU-only mode and the moving-arrow preference.

### Analyzer colour scales

Click the colour bar under a plot to preview a palette or change the limits.
**Apply** saves the change in the current view link. **Cancel** or Escape
discards the preview. The default **Auto** range follows **Display → Range**
(Global or Visible). A constant field uses a single colour.

- **Link A and B** shares palette and bounds when units match. Turn it off
  to edit either scale independently. A dashed outline marks separate scales.
  Linking again copies the edited side to the other side.
- **Manual** uses the displayed field unit. Values beyond the limits use end
  colours, marked ≤ or ≥. Probe values and statistics remain unchanged.
- **Lock range** keeps limits across result, part and slice changes for the
  same quantity and unit. Temperature and temperature with flux arrows share
  a scale. A result change or clicking Global or Visible restores automatic
  bounds on unlocked scales. Unlock and choose Auto to resume automatic limits.
- **B − A** always uses a separate diverging scale centred on zero. Enter
  a positive magnitude for manual symmetric limits. A value of 0.5 gives
  −0.5 through +0.5 in the displayed unit.

SVG, PNG and the view manifest use the displayed colour settings. The optional
URL parameter `colour` stores the current quantity's preferences. Existing
view links, solver data and exported numerical field values remain valid.

### Run on Colab

Install the official [Google Colab CLI](https://github.com/googlecolab/google-colab-cli) and sign in on the
machine that runs Thego. Start a named Linux CPU runtime in the CLI and verify its name in
`colab sessions`. Prepare a Python environment with NumPy, SciPy, and Gmsh (including its system
libraries). For a full CHT study, install native OpenFOAM v2512 in the same runtime.

1. Open **Settings** in the workbench and enter the runtime name. Leave Python blank to use
   the notebook's Python, or enter an absolute Linux path to a prepared interpreter. Check
   the OpenFOAM bashrc path and the time limit, then select **Test connection** and **Save settings**.
2. Choose **Current Problem** to submit the selected Problem with its current parameters.
   An ordinary STEP case uses the Gmsh tetrahedral mesh and the Python optimizer. For **Full
   OpenFOAM study**, bind the strict and mother grids in **Configure STEP**, save the STEP parts,
   and fill in the study conditions. The job starts with the OpenFOAM baseline and continues
   through both optimizations and their OpenFOAM verification stages. Accepted stages of the
   same study can be reused.
   For an original shared STEP study with one liquid circuit, choose **OpenFOAM baseline only**
   after binding the mesh. Confirm the monitored solids, runtime and iteration limit in Configure STEP.
   Each region must pass checkMesh. Thego sends the bound mesh, operating data and material
   snapshots, runs only the baseline on native v2512 and checks the returned mesh, monitored
   peak and heat balance. The original STEP stays on this machine. Use a fresh study if a baseline
   already exists. A returned checkpoint that fails convergence remains unverified.
3. Click **Run on Colab** to submit. The sidebar tracks uploads, iterations and result downloads.
   **Cancel job** requests a stop at the next supported boundary. If the connection drops, use
   **Reconnect** to continue following the same job. Keep the named runtime alive until its results
   have returned.
4. Open the returned entries from **Runs**. CFD entries show their study, checkpoint and OpenFOAM
   audit, and open the 3D view once ParaView has indexed their fields. Design entries show Thego's
   optimization results. The existing **Run** button starts local runs.

#### Shared liquid solver settings and verification

For shared liquid studies, **Advanced solver settings → Heat-source relaxation (h)** sets the
enthalpy equation relaxation for heat-generating solids only. The default of 1 preserves
existing dictionaries. A smaller positive factor can damp oscillations. Verification copies
the baseline dictionaries. **Relaxation regions** can restrict damping to selected heat
sources independently of the temperature monitors. Changing the factor requires a new study. Convergence criteria
and the power, conductivity and flow rate stay unchanged.

After the shared baseline passes, run both Thego optimizations from the study. Under **Cloud
task**, select **OpenFOAM · Verify Problem 1** or **OpenFOAM · Verify Problem 2** and choose
**Run on Colab** for each design separately. Verification sends the saved baseline fields,
mesh, material and operating data, and the selected distribution to the named runtime.
It requires OpenCFD v2512 with matching development and source packages and a C++ build
toolchain. Each returned result is checked against the original mesh, distribution, reported
temperature and solver history. Check the design constraint separately from convergence.

Shared v2512 monitor writes follow absolute iteration numbers. For example, after a
restart at 222, the first five samples are 230 through 270. The residual check still
requires 50 completed new iterations. The pressure check requires a second stable window.

For an isolated shared liquid verification started with the older, offset sampling
logic, keep its runtime connected. Start the local companion with
`python -m gui.verification_recovery "<isolated data root>" <job-id>` and open
`http://127.0.0.1:18768/`. **Save checkpoint and stop** checks the current monitors,
original inputs and runtime before requesting a write. Wait for reconstruction. If
the old worker reports the missing terminal window, **Re-audit and return** checks
the saved solution in the same Colab session, downloads verified chunks and indexes
the fields. The original job record is retained in `before-reaudit.json`. A paused
transfer can resume from the same page. Keep the workbench and runtime connected
until the returned result is visible. This procedure requires the original accepted
copper baseline and an intact verification directory on Colab.

**Accept peak drift for optimisation** applies only when peak drift is the sole failed
check at the iteration limit. It records the decision and input hashes separately. The CFD
audit stays unverified. Both optimizations retain the original replay, energy and sensitivity
checks. A shared liquid particle material inherits missing conductivity, diameter and
interface resistance from the frozen material configuration, preserving part overrides.

On macOS, the optional Accelerate sparse Cholesky solver applies to linear, steady FEM
replay and optimisation with a bound material recipe. From this directory, build it with
`clang -O3 -Wall -Wextra -Werror -dynamiclib -framework Accelerate optimizer/apple_cholesky.c -o optimizer/apple_cholesky.dylib`.
The workbench selects Accelerate automatically for these systems on macOS when the
library is installed. A missing library falls back to SuperLU. Set
`THEGO_STEADY_CHOLESKY=0` to use SuperLU or `1` to require the library on macOS.
Restart after changing this setting. Symmetry and residual checks remain mandatory
for Accelerate forward and adjoint solves. The Colab OpenFOAM solver is unchanged.

#### Accelerated Linux CPU jobs

In a dedicated Ubuntu 24.04 x86-64 High-RAM Colab runtime, prepare the usual Thego
Python dependencies and run `bash prepare_colab_cpu.sh --openfoam` with the script
from `solver/`. Omit the flag if the OpenCFD v2512 runtime and development files are
already installed. The script installs native packages, builds a separate CalculiX 2.21
binary from hash-checked source and tests a loaded tetrahedron before enabling the
binary. It keeps the distribution's `ccx` and reuses a checked build in the same VM.
No packages are installed automatically when a case is submitted.

The existing **Run on Colab** path records effective CPU and memory limits, elapsed
and CPU seconds, and separate high-water RSS readings for the worker and completed
children. Child RSS measures the largest individual process. Cloud jobs expose
these records in `performance`. The returned CalculiX receipt includes the selected
solver and binary hash. Old receipts still open. No project conversion is required.

- For steady linear STEP FEM with a frozen wall, the worker prefers the measured
  oneMKL PARDISO combination on Linux x86-64 with at least eight available CPUs
  and 8 GiB free. CHOLMOD is the next candidate, with SuperLU for compatibility.
  Both primal and transpose solves use the original matrix to check residuals.
  Nonlinear, transient and macOS calculations retain their previous paths.
  Set `THEGO_LINUX_FEM=superlu` in the runtime to reproduce the old path.
- For a shared liquid verification the worker keeps the baseline partition.
  The 6- and 8-rank splits exceeded the 0.01 K per-source comparison limit at
  iteration 230 on the full-size test model, so neither split can be enabled for cloud jobs.
  It retains the bound baseline and original checkpoint. Identical triangular
  interfaces with zero offset can exchange values by vertex identity when all
  MPI ranks agree. The optimization is scoped to the job's solver executable and
  a checked OpenCFD v2512 source revision. Other mappings use OpenFOAM's normal
  face search. Set `THEGO_VERIFY_RANKS=original` and `THEGO_EXACT_MAP=0`
  before submission to reproduce the previous build and partition.
- For a single linear static step, the cloud worker checks the optional
  `ccx-pardiso` executable and its hash. Other load histories and unsupported
  solvers keep the original `ccx`. Set `THEGO_CCX_ENGINE=default` for the
  original solver. A failed running solve is reported without automatically
  launching a second job. The worker transfers the deck and results in
  8 MiB chunks, verifies checksums and enforces a 4 GiB expanded result limit.

#### Resume a shared liquid baseline on Colab

For **OpenFOAM baseline only**, Thego reserves part of the smaller of the solver limit
and remaining job time to write the fields, reconstruct the global mesh solution and
package the restart. If a slow iteration overruns the solver limit, it tries the last
complete periodic write common to all ranks. Keep the Colab session connected until
**Checkpoint saved** appears. An expired VM, cancellation, or failure before any usable
write can leave no restart. A progress counter alone cannot recover a previous job.

Select the same case and study. Under **Checkpoint saved**, set **Hours** for the
next segment and click **Resume from N**. The new Colab job uses the saved fields
and original numerical inputs, with the original iteration allowance per segment.
It can run on a newly configured v2512 session. Thego checks the STEP, mesh files,
partition, materials, operating data, field headers and checksums. Changes to those
inputs require a fresh baseline. Each segment collects a fresh convergence window.
Only the final audited checkpoint enters **Runs**. The saved restart remains under
`.colab-state/<job>/restart.zip`. **Reconnect** follows the same interrupted transfer.
**Run on Colab** starts over if you confirm the fresh run.

The local job records and connection settings live in `.colab-state/`. Authentication stays in
the Colab CLI. Workbench inputs are uploaded to the named runtime for execution, where they use the
runtime's temporary storage. A runtime reset can remove results that have yet to return. Thego
imports checksummed snapshots into the original case and study, and keeps completed local results
available in Runs.

## Pipeline

**Stage 0: pre-checks and frozen exterior** (`mma_driver.prechecks`, `exterior.py`)
1. Critical diameter: `k_d_eff = k_d/(1+2 k_d R_dc/d)` must exceed `k_Cu`. If it doesn't, the run
   aborts and the diagnostic gives `d_crit = 2 k_d k_Cu R_dc/(k_d − k_Cu)`.
2. Bounds include pure Cu for comparison and the eligible uniform endpoint recipes.
   * `K_j` limits the **true peak** junction temperature `T_max`.
   * A steady Problem 1 is **infeasible** if even the maximum eligible recipe exceeds `K_j`. The error message splits the temperature
     budget into the air side (convection) and TIM1 + spreading.
   * Problem 1 is **trivial** if its lowest eligible recipe already meets `K_j`.
   * If the sum-form KS exceeds `K_j` at `v_max` and `T_max(v_max) < K_j`, the STEP solver
     raises `ks_beta` for the run so the KS smoothing error is at most half the available
     temperature margin. The run log and `stage0.ks_beta_effective` record the value used.
     The finite-volume and OpenFOAM solvers ask for a larger `ks_beta` in this situation.
   * Problem 2 checks the cost of the lowest discrete recipe before evaluating temperatures.
     If the budget covers only that recipe, the layout is fixed. In steady runs with
     `V_budget ≥ v_max·V_hs`, every eligible design unit can use the highest recipe.
3. The ratio `k~ = kappa(v_max)/k_Cu` is logged. For Diamond/Cu it is about 2, which is the
   low-ratio regime of Zhang & Liu (2008), so expect a compact core above the hotspot rather than
   dendrites.
4. Exterior `h(x)`, `T_ref(x)` and emissivity are computed once (frozen), using one of these models:
   * `correlation` (default): local laminar/turbulent flat-plate Nusselt correlation along the flow
     axis, with a bulk air-temperature rise from an energy balance over the **open** channel area
     `(W − n_fins·t_fin)·H`. Underside faces get `h_bottom`; the chip bottom gets `h_chip_bottom`
     (0 = adiabatic) and no radiation. `exterior.velocity_basis` sets the meaning of `U_air`:
     `"channel"` (default) is the speed inside the channels. `"approach"` is the free-stream speed;
     the in-channel speed `U·W/(W − n·t)` then drives `h`, and the mass flow is `ρ·U·W·H`. The
     flat-plate form is valid while the fin boundary layers don't merge (`δ ≈ 5L/√Re_L` below half
     the fin gap, true for the demo). Dense fin arrays need a channel correlation.
   * `csv`: map `x,y,z,h,Tref` (SI) from **your own baseline CFD** (e.g. `chtMultiRegionSimpleFoam`)
     by nearest face centre.
   * `uniform`.

   **Radiation** (`exterior.radiation_view_factor`, all three models) uses an effective emissivity
   `ε·F`, where `F` is the view factor to the surroundings. With `"channel"` (default), faces inside
   a fin channel (gap `s`, fin height `H`) use the 2D crossed-string values:
   * fin wall: `F_w = (H + s − √(H² + s²))/(2H)`
   * channel floor: `F_b = √(1 + (H/s)²) − H/s`

   Exposed faces (fin tips, outer sides, ends, underside) keep `F = 1`. The demo gets
   `F_w = 0.166` and `F_b = 0.199`. Treating the channels as fully exposed (`"one"`, the legacy
   behaviour) adds about 7.5 W/m²K. That is 8–24 % of the convective `h` on the fins, almost all of
   it fictitious.

**Stage 1: optimisation loop.** Each iteration is one backend evaluation:
* **A:** Helmholtz filter `−r²∇²ṽ + ṽ = v` on the heat-sink cells, with zero flux at the
  heat-sink boundary; then projection; then `kappa_HJ`.
* **B:** primal `−∇·(κ∇T) = q'''` with the nonlinear exterior Robin condition
  `−κ ∂T/∂n = h(T−T_ref) + εσ(T⁴−T_amb⁴)`.
* **C:** adjoint `−∇·(κ∇λ) = ∂T_KS/∂T` with `−κ ∂λ/∂n = (h+4εσT³)λ`, followed by exact discrete
  sensitivities chained back through the projection and the self-adjoint filter.
* **D:** MMA update.

Problem 1 starts at `v_max` (feasible). Problem 2 starts uniform, exactly on budget; it runs a
continuous phase first, then the projection stages, resetting the MMA asymptotes at each β.

**Stopping rule** (`optimization.mma`): a stage stops when three conditions all hold for
`stable_iters` consecutive iterations (default 2):
* the **physical** design (filtered and projected) changes by less than `tol_change` (max-norm, as a
  share of `v_max`, default 0.01);
* the objective changes by less than `tol_obj`;
* the constraint is feasible.

Every stage also runs at least `min_stage_iter` iterations (default 3). The raw MMA variables are
not used, because they drift freely where the projection is flat. Earlier versions stopped on
*either* test, which ended the demo's Problem 1 while the design was still moving by 7 % per step
(final volume within 0.2 %).

**Stage 2: post-processing**
1. Problem 2 snaps to its discrete levels. Continuous Problem 1 maps values in the
   filled-only gap to zero or the minimum allowed fraction. When `output.quantize_levels`
   contains recipes, Problem 1 snaps to those levels.
2. **Constraint-aware repair.** Nearest-level snapping knows nothing about the constraint, so:
   * If a snapped Problem 2 design is over budget, cells step down one level, cheapest first. The
     cost is the predicted temperature rise per saved volume, `|∂T_KS/∂v_i|/V_i`, taken from the
     exact sensitivity at the snapped design. This repeats until `V_dia ≤ V_budget`.
   * If a snapped Problem 1 design is too hot, cells step up one level, best cooling per added
     volume first, until `T_max ≤ K_j`.

   The summary records discrete repair steps under `verified_final.quantization_repair`.
   `verified_final.local_fraction` contains the local limits and actual eligible-unit statistics.
3. The final design is re-solved: filter off, full nonlinear radiation.
4. Constraint status is reported:
   * Problem 1 checks the **true peak**, `T_max ≤ K_j` (0.01 K tolerance). The summary lists both
     `T_max_margin_K` and `T_KS_margin_K`.
   * Problem 2 checks `V_dia ≤ V_budget`.

   The BOM, VTK and CSV files are written.

### Comparing manufacturing recipes in the workbench

Before starting either problem, adjust **Default recipe levels (%)** in the optimiser.
For a case with an accepted strict OpenFOAM copper baseline, select **Both problems · reuse copper baseline**
in the Colab task menu to run fresh optimisations on its frozen wall. The run uses the original temperature
limit and budget and saves its designs separately. With explicit composite limits, the highest manufacturing
grade may be below the continuous maximum.
With the standard 0–80% composite range, the default is **0, 40, 80**. A 100% entry
requires the pure-diamond insert option. Each design voxel receives one allowed grade.

When the run produces a continuous design, Thego saves the field before manufacturing
projection. In **Results → Material recipe comparison**, enter another set of percentages,
choose the compute location and select **Analyse recipe set**. For example, compare
0/40/80 with 0/20/40/60/80. Each alternative starts from the same saved field. Problem 1
snaps and checks the temperature limit. Problem 2 refines the new grades and checks
the original diamond budget. Each layout gets its own thermal solve and saved result.
The comparison shows peak temperature, diamond volume and constraint status. For CHT
studies, these are FEM results using the original frozen OpenFOAM wall. Previously saved
runs without a continuous field require a new optimisation to use this comparison.

## Discretisation and gradients

Both backends use the same cell-centred finite-volume discretisation on the block-structured hex
mesh that `geometry.py` generates. The same layout produces the Python grid and the
`blockMeshDict` (one hex block per non-empty lattice box, with the cellZone as the block zone).
Details:

* **Face conductivity:** series resistance between cell centres,
  `κ_f = 1/((1−w)/κ_P + w/κ_N)`. This is exact for layered materials and handles the
  chip/TIM1/Cu jumps.
* **Exterior faces:** the face temperature solves the nonlinear balance exactly. The Python
  backend uses Newton; OpenFOAM uses Picard on `mixed` patches with
  `valueFraction = H/(H+κδ)`, `H = h+4εσT_f³`. Both converge to the same discrete solution.
* **Exact discrete adjoint:** the converged Jacobian is symmetric, and the sensitivities are the
  exact derivatives of the discrete residual, including the boundary-face term. The spec's
  continuous expression `−V_i dκ/dv ∇λ·∇T` is the continuum limit of this face sum. The exact
  form is used so that the finite-difference checks are tight.

  In `tests/test_adjoint_fd.py` the directional-derivative error falls as O(ε²) to about 1e-5,
  then plateaus at about 4e-6 because of solver round-off.
* **Filter chain rule:** `dJ/dv = V ⊙ A⁻¹ dJ/dṽ`, where `A = diag(V) + r²L`. This is the same
  Helmholtz solve applied to the sensitivity density, as described in spec §3.2.
* **Filter radius:** `filter_radius` is `r` in `−r²∇²`, used directly as in the spec. If you think
  in terms of a convolution radius `R`, use `r ≈ R/(2√3)`.
* **KS form** (`optimization.ks_form`): the default `"sum"` is the classic KS,
  `T_KS = T_ref + ln Σ exp(β(T_j − T_ref))/β`. It is an **upper** bound:
  `T_max ≤ T_KS ≤ T_max + ln(N)/β`. So `T_KS ≤ K_j` guarantees the real chip temperature, and when
  one cell dominates the overshoot is tiny (0.002 K on the demo).

  The spec's volume-averaged form (`"mean"`) is a **lower** bound, with
  `T_max − T_KS ≤ ln(N_chip)/β`. That gap grows with mesh refinement: it was 0.78 K on the demo,
  which is exactly ln(50)/5. With the mean form an active constraint lets `T_max` overshoot `K_j`;
  the Stage 2 check on `T_max` then reports that honestly.
* **TIM1:** a fixed-conductivity cellZone with `k_eq = t/(t/k_TIM + R_contact)`, so the contact
  resistance is included.

## OpenFOAM solver `gradThermalOptFoam`

One call performs one function-and-gradient evaluation (Steps A–C). The file contract (generated
and parsed by `openfoam_backend.py`) is:

| direction | files |
|---|---|
| input, time `0/` | `vd` (raw design), `qVol`, `hExt`/`TrefExt`/`epsExt` (patch values), `T`, `lambda` (`mixed` patches) |
| input, `system/` | `optimizationDict`: `kappaTable` / `capacityTable` (Hermite tables `v`, `f`, `df` over [0, v_max]), filter radius and on/off, projection (active, β, η, levels), `ksBeta`, `ksForm` (`sum`/`mean`), `TAmb`, `computeAdjoint`, nonlinear tolerance; transient: `times`, `powerScale` (mean per step), `steadyStart`, `TInit`, `baselineScale`, `ksTimeScale`, `ksWindowStart`, `rhoCpChip`, `rhoCpTim` |
| output, time `1/` | `T` (transient: at the peak step), `T_end` (transient), `lambda`, `kappa`, `vdFilt`, `vdPhys`, `dTKSdvd`, `dVdvd` |
| output, case dir | `optResults.dat` (`T_KS`, `T_max`, `V_dia`, `t_peak`, `energy_stored`); transient: `transientTrace.dat` (t, power scale, T_max, T_KS, Q_out per step) |
| `-writeMeshInfo` | `meshInfo/cells.dat` (centres, volumes, zone ids) and `meshInfo/patch_<name>.dat` (face centres, normals, areas) |

Required cellZones are `chip`, `tim1` and `heatsink`; required patches are `exterior` and
`chipBottom`. The code uses an API subset common to OpenFOAM.com (v2006+) and OpenFOAM.org (v9+):
`args.found` and `optionFound` are switched on the `OPENFOAM` macro, and dictionaries are read with
`readScalar(dict.lookup(..))`.

The v0.04 solver compiles in OpenCFD OpenFOAM v2512 on Linux ARM64. The real-solver tests
cover steady and pulsed finite-difference adjoints, Python parity and the per-step temperature
and heat-loss traces. The Python protocol tests also exercise case generation and result parsing
with stand-in executables.

Start GUI or CLI OpenFOAM runs from a sourced OpenFOAM environment with `gradThermalOptFoam`
and `blockMesh` on PATH. On the local macOS Python installation, use the Python backend or run
the OpenFOAM workflow inside a Linux container. The case writer generates the v0.04 Hermite
tables. Regenerate earlier OpenFOAM cases through the case writer before running them with
the v0.04 binary. For a case with a 100 vol% upper limit, rebuild
`gradThermalOptFoam` from the current source. The case writer supplies the dense
diamond conductivity and heat capacity separately from the composite tables.

### OpenFOAM validation

```bash
source <your OpenFOAM>/etc/bashrc        # OpenFOAM.com v2006+ or OpenFOAM.org v9+
solver/validate_openfoam.sh              # wmake + the OpenFOAM tests
```

The script compiles `gradThermalOptFoam` (log in `solver/wmake.log`) and runs these tests:
* `test_openfoam_adjoint_fd`: a finite-difference check of the C++ adjoint gradient.
* `test_openfoam_matches_python_backend`: on the same mesh, `T_KS`/`T_max` must agree with the
  Python solver to 1e-6 K and the gradients to 1e-5.
* `test_openfoam_transient_adjoint_fd` and `test_openfoam_transient_matches_python_backend` (v0.04):
  the same checks for a pulsed transient. The transient runs use a DEM composite with porosity and a
  steady start, and they also compare the per-step `T_max` and `Q_out` traces.

On macOS, run it inside an OpenFOAM development container with this folder mounted. The Python
requirements must be installed inside the container.

## Configuration (`cases/demo_heatsink_3d/config.json`)

| key | meaning |
|---|---|
| `geometry` | Units: `length_unit` (mm). Parts: `base.size/thickness`, `fins.count/thickness/height` (fins run along y, are evenly spaced, and the outer fins are flush with the edges), `chip.size/thickness/offset`, `tim1.thickness` (TIM footprint = chip footprint). |
| `mesh` | `cell_size` sets the lateral cell size; `cells_z.{chip,tim1,base,fins}` set the cells per layer. |
| `power` | `Q_chip` [W]; `hotspots`: `[{center, size, fraction}]` (mm). The remainder of the power is uniform over the chip. |
| `materials` | `k_Cu`, `k_d`, `d_um`, `R_dc` [m²K/W], `k_chip`, `tim1.{k,R_contact,rho,cp,cte_ppm}`, `rho_Cu`, `rho_d`, `rho_chip`, `cp_chip`. |
| `materials` (v0.03+) | `composite_model` (`hj`/`dem`/`sample`/`lfa_table`), `sample_model`, `k_sample`, `v_sample`, `lfa_table` (`[[v, k], …]`), `porosity_max`, `porosity_exponent`, `cp_Cu`/`cp_d` (number or `[a, b, c]` for `a + b·(T−T_ref) + c·(T−T_ref)²`), `cte_Cu_ppm`, `cte_d_ppm`, `K_Cu_GPa`, `K_d_GPa`, `T_ref`, `kd_T_exponent`, `kCu_T_coeff`. |
| `analysis` | `type` (`steady`/`transient`), `t_end`, `dt` or `time_steps` (explicit step end times), `initial_condition` (`uniform`/`steady`), `T_init`, `baseline_power_scale`, `ks_time_scale` (τ, default `t_end/100`), `ks_window_start`, `bound_samples` (Stage 0 uniform sweep). |
| `power.waveform` | `type` (`constant`/`pulse`/`periodic_pulse`/`piecewise_linear`), `t_on`, `t_off`, `period`, `peak_scale`, `base_scale`, `points`. |
| `manufacturing` | `design_voxel_size_mm` (number or `[dx, dy, dz]`; `null` = one variable per cell), `voxel_origin_mm`, `voxel_filter` (`voxel`/`none`), `min_voxel_fill`, `min_rve_diameter_ratio`, `rve_policy`, `min_mesh_size_mm` (STEP). |
| `exterior` | `model` (`correlation`/`uniform`/`csv`), `U_air`, `velocity_basis` (`channel`/`approach`), `T_in`, `flow_axis`, `h_bottom`, `h_chip_bottom`, `h_min`, `emissivity`, `radiation`, `radiation_view_factor` (`channel`/`one`), `T_amb`, `csv`. |
| `optimization` | Set `composite_v_max` and `allow_pure_diamond` together. Fractions satisfy `0 ≤ v_min ≤ composite_v_max < 1`. Enabling inserts adds exactly 1. The derived `v_max` is the largest available recipe. `v_min_mode` is `filled` (also allows copper) or `all`. Older files with only `v_max` retain their original meaning. Other fields include `filter_radius` (mm), `ks_beta` [1/K], `ks_beta_max`, `ks_form`, MMA settings and the Problem 1 KS shift. |
| `optimization.problem1` | `K_j` limits the true peak `T_max`. Give a value in K, or `{"between_bounds": r}`. The relative limit interpolates from the peak of the best eligible uniform recipe at `r = 0` to the peak at the lowest eligible recipe at `r = 1`. In a steady run with pure copper allowed, these are normally full loading and pure copper. Also `max_iter`. |
| `solver.python_cell_warning` | The Python backend warns in the CLI log and the GUI above this many unknowns (default 40,000). Its direct solver's fill-in grows as about N^1.55 and its time as about N^2.2: roughly 3 min per factorisation at 100k cells, with several factorisations per iteration. |
| `optimization.problem2` | `V_budget` accepts `{"design_percent": 10}` for 10% of the Design parts' total solid volume. The legacy formats are a number in `geometry.length_unit³` or `{"fraction_of_max": f}` for `f·v_max·V_hs`. Also `levels` (allowed discrete recipes), `continuous_iter`, `beta_schedule`, `iter_per_beta`. |
| `output.quantize_levels` | Optional manufacturing levels for snapping the Problem 1 result. Use `[]` or `null` to keep the result continuous. |

## Demo case and results (Python backend)

The demo is a 5×5×0.5 mm Si chip dissipating 30 W (120 W/cm²), with 30 % of the power in a
2×2 mm hotspot. Below it are a 50 µm TIM1, then a 40×40×3 mm Cu base with six 1.5×15 mm fins, in
10 m/s air with radiation (ε = 0.8). The mesh has 15,573 cells, of which 15,498 are design cells.
Diamond: `k_d = 1800`, `d = 100 µm`, `R_dc = 1e-8`. This gives `k_d_eff = 1324 W/mK` and
`κ(0.6) = 824 W/mK`, so `k~ = 2.06`.

Stage 0 bounds (true peak): pure Cu gives `T_max = 377.99 K`, and `v_max` everywhere gives
`T_max = 372.35 K`. The span is therefore 5.6 K, out of about 80 K of total temperature rise above
ambient. The run uses sum-form KS (β = 5), fin-channel radiation view factors and blockage-consistent
air heating.

| | Problem 1 (`K_j` = mid-bound = 375.17 K on `T_max`) | Problem 2 (`V_budget` = 25 % of max, levels {0, 0.3, 0.6}) |
|---|---|---|
| iterations / wall time | 24 (converged on the physical design) / 43 s | 87 (continuous 31, then β 2/4/8/16: 8/16/16/16) / 136 s |
| verified `T_max` / `T_KS` | 375.167 K / 375.169 K. **`T_max ≤ K_j`** (margin +0.002 K) | 372.959 K / 372.961 K |
| diamond | 118 mm³ = **1.9 %** of the full-`v_max` amount, 0.41 g | 1524 mm³ (budget 1530; snapping stayed within budget, so no repair was needed), 5.35 g |
| result | half of the achievable gain for 1.9 % of the diamond | **89 %** of the achievable gain; 3.15 K cooler than the same diamond spread uniformly (376.11 K) |
| morphology | compact core above the chip, through the full base thickness | 0.6 core inside a 0.3 shell. 71 % of the diamond is in the base and 29 % in the fin roots, shifted upstream where `h` is highest |

Compared with v0.01, which used mean-form KS, the old stopping rule, view factor 1 and no
blockage:
* Problem 1 no longer reports success while `T_max` is 0.78 K over `K_j`.
* Every projection stage now gets enough iterations; the β = 8 stage previously stopped after 3.
* The absolute temperatures are about 3 K higher, because the air side is no longer optimistic.

Both results match the low-`k~` prediction in spec §1.2: a compact spreading core directly above
the hotspot, with no dendritic branches.

### Pulsed-load demo (`cases/demo_pulsed_3d`, transient, v0.03b)

The setup:
* The same heat sink, with a 2 mm mesh (3,051 cells) and 1,242 design voxels of 2 mm.
* The chip starts in the steady state at 0.3× power. Then 100 ms pulses at 3× power (90 W) repeat every 250 ms, with 0.3× between pulses.
* t_end = 0.5 s, Δt = 10 ms (50 steps), no radiation.

Problem 2 with 25 % of the full diamond loading, levels {0, 0.3, 0.6}:

| | T_max (peak over chip and time) |
|---|---|
| pure Cu | 435.96 K |
| uniform 0.15 / 0.30 / 0.45 | 432.75 / 430.06 / 427.76 K |
| `v_max` everywhere (best uniform bound) | 425.76 K |
| **optimised, 25 % of the diamond** | **426.01 K** (peak at t = 350 ms), 97.6 % of the achievable gain |

The supplied reference run took 46 iterations and 18 s. The energy balance closes to 4e-14 J. Compare the steady
demo: 25 % of the diamond reached 89 % of the gain there.

In the GUI, select `demo_pulsed_3d` and use **Analysis** to edit the time grid, start state,
power waveform and peak window. **Manufacturing** controls voxel size and the RVE check.
On STEP cases the preview checks the configured pitch and filter length and shows the time-step count.
The result footer shows the exact voxel count for the displayed run once its mesh and Stage 0 data are available.
**Record → Summary & BOM** shows the verified temperature and step-mean power trace.
The spatial temperature field is shown at the verified peak step, and the VTK includes
`T_end` for the final step.

## Known limitations and next steps

* **Transient air side.** The frozen exterior `T_ref(x)` includes the steady bulk-air rise computed
  from the nominal `Q_chip`. This rise applies from t = 0, so early on the warm air heats a cold
  sink. The energy balance stays exact within the model, but early-time temperatures are slightly
  pessimistic. For the pulsed example at 30% uniform diamond the peak was 430.060 K with
  the nominal rise and 428.238 K without it. This 1.822 K sensitivity applies to that example
  only. A time-dependent `T_ref(t)` is not implemented.
* **Transient memory.** The adjoint stores every time level: (steps + 1) × cells doubles. A warning
  is logged above about 400 MB. Checkpointing is not implemented.
* **OpenFOAM + κ(T)/c_p(T)** is rejected. Use the Python backend for temperature-dependent properties.

* **Stage 0 CFD:** the `chtMultiRegionSimpleFoam` baseline is **not** generated automatically. The
  exterior comes from a correlation, or is imported via `exterior.model = "csv"` from your own CFD
  run. Radiation uses 2D fin-channel view factors to the ambient: there is no surface-to-surface
  exchange, and the channel ends are ignored (slightly conservative). STEP/CAD cases have no fin
  layout, so they keep `F = 1`.
* **Stage 2 "unfrozen" verification** reuses the frozen `h(x)`. A full air-side CFD verification
  of the exported `vd`/`kappa` field still has to be run externally.
* **Serial only.** The C++ reductions are parallel-safe, but `-writeMeshInfo` and the Python I/O
  assume a non-decomposed case.
* **MMA has exactly one constraint**, which is all both problems need. `nlopt` is not used.
* **TIM1** is a fixed-conductivity cellZone. The baffle variant (`thicknessLayers`/`kappaLayers`)
  is not implemented.
* **External solver hand-off.** The engineering package provides an OpenFOAM solid conduction
  case and a CalculiX deck with one-way temperature transfer. Fluid flow and fully coupled
  thermo-mechanics require separate analyses.
