# Shuffle

Shuffle is a Python-based framework for generating **synthetic temporal hospital contact networks** by applying interpretable, rule-based permutations to patient arrival times and replaying observed room-transfer trajectories.

Shuffle is intended for epidemiology and healthcare network research. It generates alternative contact networks from empirical movement records so that the effects of different shuffling constraints can be compared over time.

## Background

Hospital-acquired infection risk depends heavily on **who shares space with whom, and when**. Temporal contact networks are a natural way to represent this, but high-quality hospital contact data is difficult to collect and often not broadly generalizable across institutions.

Traditional network generation approaches can be difficult to interpret, computationally expensive, or poorly suited to preserving realistic temporal and operational constraints in hospital settings.

Shuffle instead permutes patient arrival times within rule-defined pools and shifts the observed care trajectories to their reassigned start times.

## What Shuffle Does

Shuffle generates synthetic temporal contact networks by:

- Grouping patient trajectories into rule-defined shuffle pools (e.g., same year, month, weekday, time of day, or a user-supplied category)
- Permuting eligible arrival times **within** those pools
- Replaying each patient’s original room-transfer sequence at the new start time
- Recomputing patient co-location contacts and downstream network statistics over time windows

Each trajectory retains its sequence of locations and the time between movements, while its arrival time and potential contacts can change. Repeated admissions can remain part of the same patient trajectory. Rules are modular and can be combined to progressively preserve more temporal structure.

## Available Shuffle Rules

Shuffle includes built-in temporal rule types for constraining permutations, including:

- **Unconstrained Shuffle** (no temporal pooling restriction)
- **Same Year**
- **Month**
- **Weekday**
- **Time of Day**

Additional rule categories can be registered through plugins, including a **DRG-based rule** for datasets with the necessary clinical metadata. Rules can be combined (for example, Year + Month + Weekday + Time of Day), and the GUI lists rules available in the current installation dynamically. More restrictive combinations leave fewer eligible arrival-time permutations.

The publication analyses use ten specified rule configurations, rather than every combination available in the GUI. A DRG-based configuration requires the corresponding metadata and plugin implementation.

## Mixing Capacity and Permutation Capacity

Shuffle includes two measures of temporal mixing. They are defined differently:

- **GUI mixing index:** the shuffling workflow can optionally compute a windowed mixing-index series and aggregate summary for selected rules. These are recorded alongside the generation manifest where enabled.
- **Publication permutation-space capacity:** `calculate_shuffle_permutation_capacity.py` computes a time-dependent, normalized measure of the number of admissible permutations under each rule set relative to unconstrained shuffling. The publication analysis uses this separate capacity calculator and its full-history outputs.

The publication capacity calculator reads the **original JSONL trajectories**, including their rule metadata; it does not require synthetic graphs or epidemic simulation outputs. Its donor-pool definitions are based on the full input dataset, even when a narrower reporting interval is selected. Use the calculator's `--mode publication` for the fixed publication rule set or `--mode selected` when analyzing explicitly selected rules. See `--help` for the required paths and additional options.

## Network Statistics and Evaluation

Shuffle is designed to work with a companion analysis workflow that computes time-windowed graph statistics such as:

- Degree (mean / max)
- Strength (mean / max / min)
- Connected components
- Largest component size
- Weighted / unweighted density
- Eigenvector centrality (mean / max)

These metrics can be compared between the empirical baseline and generated synthetic networks to assess how rule choices affect global and patient-level contact structure. A calendar-month statistic is computed from contacts **during the month**, not from a single instantaneous snapshot.

## Use Cases

- Hospital-acquired infection research
- Temporal contact network analysis
- Sensitivity analysis for epidemic simulations
- Generating interpretable synthetic baselines under operational constraints
- Studying how seasonality, weekday effects, and time-of-day patterns shape contact structure

---

## Usage

### Setup Instructions

Install the Python dependencies listed in `requirements.txt` in a suitable Python environment. Shuffle includes Gooey-based GUI tools for generation and statistics workflows, and native C components for contact conversion and temporal graph queries (see the build instructions below).

- `shuffle_gui.py`: generate synthetic shuffled **JSONL patient sequences** and optionally calculate a GUI mixing index
- `stats_gui.py`: compare a baseline against generated sequences using temporal-contact conversion and a statistics/dashboard workflow

For command-line options of an individual script, use `py <script>.py --help` where supported.

### Basic Workflow

1. **Prepare a baseline patient movement dataset**, in JSON Lines (`.jsonl`) format, with one complete trajectory per patient.
2. **Generate synthetic shuffled trajectories** using `shuffle_gui.py` or a supported batch-generation script.
3. *(Optional)* **Compute the GUI mixing index** during generation, or run the standalone **permutation-space capacity** calculator for the publication definition.
4. **Convert trajectories to temporal contacts** using the supported scripts in `build_contact_graph/` and `build_contact_graph.exe` as needed. The conversion utilities support the legacy raw-sequence intermediary used by the native contact builder.
5. **Compute and compare network statistics** using `stats_gui.py` or the publication batch-statistics workflow.
6. *(Optional)* **Run epidemic simulations** with the separate [Replay](https://github.com/HarrisonGreenlee/Replay) project, then analyze the results with the scripts in `publication_analysis/`.

### Data Format

**Current input: JSON Lines (`.jsonl`).** Each line represents one patient trajectory, with metadata and an ordered event sequence. This format supports rule-based pooling that depends on patient metadata (for example, DRG) and keeps repeated admissions together when represented as one trajectory. Refer to the provided demo data and JSONL conversion utilities for the exact schema accepted by your version of Shuffle.

**Legacy raw sequence format (`.txt`).** The native contact builder and some older tools use a simple text representation. Each line corresponds to an individual's mobility record, and each `ROOM_ID, DATETIME` pair describes a location transition:

```text
ROOM_ID, DATETIME, ROOM_ID, DATETIME, ROOM_ID, DATETIME, ...
ROOM_ID, DATETIME, ROOM_ID, DATETIME, ...
...
```

Datetimes in this raw representation should be provided in `%Y-%m-%d %H:%M:%S` format. The following fictional records illustrate the representation:

```text
ENT-LOBBY, 2026-02-20 10:14:05, OR-PREOP-04, 2026-02-20 10:39:20, OR-02, 2026-02-20 11:05:00, PACU-03, 2026-02-20 13:11:25, EXIT, 2026-02-20 15:02:10
WARD-1C-22, 2026-02-20 06:45:00, PT-GYM-01, 2026-02-20 07:30:00, EXIT, 2026-02-20 08:25:30
ER-03, 2026-02-21 00:12:40, CT-01, 2026-02-21 00:41:05, EXIT, 2026-02-21 01:18:50
ENT-LOBBY, 2026-02-21 13:05:12, CLINIC-B-07, 2026-02-21 13:22:40, EXIT, 2026-02-21 13:48:05, CLINIC-B-07, 2026-02-21 14:16:30, EXIT, 2026-02-21 15:02:55
WARD-4D-11, 2026-02-21 08:00:00, XRAY-02, 2026-02-21 08:27:35, WARD-4D-11, 2026-02-21 09:10:20, CAF-01, 2026-02-21 12:03:00, EXIT, 2026-02-21 12:44:10
```

The special `EXIT` token indicates time outside the hospital and must not be interpreted as a physical shared room. Configure the exit-location token consistently when constructing contacts and computing statistics. Patient trajectories can contain multiple admissions; Shuffle also supports optional EXIT-gap-based splitting when that behavior is explicitly requested.

**Contacts are derived from overlapping occupancy intervals**, not from assuming that successive movement events themselves are contacts. At large scale, the derived temporal graph may contain many nodes and contact intervals. Performance depends on the size and concurrency of overlapping patient stays as well as the chosen time resolution.

### Running the Shuffle GUI

```bat
py shuffle_gui.py
```

The GUI supports:

- Selecting a baseline input dataset
- Selecting an output directory
- Choosing how many synthetic files to generate
- Selecting shuffle constraints (dynamic checkboxes loaded from `shuffle.py` and registered plugins)
- Optional GUI mixing-index calculation using selected constraints
- Writing a generation manifest (`shuffle_manifest.json`) in the output folder

The root-level `calculate_shuffle_permutation_capacity.py` is retained because GUI-related workflows may invoke it by its established location; do not relocate it without updating those references.

### Running the Stats GUI

```bat
py stats_gui.py
```

The stats GUI supports:

- Selecting a baseline patient file
- Selecting generated files or folders for comparison
- Selecting an output folder
- Configuring UTC sweep windowing (start/end, size, stride)
- Generating CSV network statistics and dashboard outputs

The current workflow may convert metadata-aware JSONL records into legacy raw sequences before invoking the native graph converter. Ensure that the converter executable and native temporal-contact DLL are available at the paths expected by the tools.

## Extending Shuffle with Custom Rules

Shuffle supports user-defined rules through a plugin mechanism. A rule is a Python function that maps a `datetime` to a categorical key used for pooling arrivals before permutation.

The included `user_plugins.py` provides an example of rule registration. For example, a rule limiting swaps to the same hour of day could be defined as:

```python
from rules_registry import register_rule

def same_hour(dt):
    return dt.hour

register_rule(
    "Shuffle by Hour",
    same_hour,
    "Only shuffle among arrivals that occurred in the same hour-of-day (0..23)."
)
```

The GUI loads registered rules and exposes them as checkboxes. Restart the GUI after editing `user_plugins.py` so that newly registered rules are loaded. Some project-specific rules may also use patient metadata; such rules must be implemented and configured consistently with the dataset being shuffled.

---

## Project Components (High-Level)

- **`shuffle_gui.py`**: GUI for synthetic trajectory generation and optional mixing-index outputs/manifest.
- **`stats_gui.py`**: GUI for conversion, network statistics, and dashboard workflows.
- **`shuffle.py`**: Core shuffling logic, rule validation, plugin integration, and multiprocessing generation.
- **`rules_registry.py`, `plugin_loader.py`, `user_plugins.py`**: Rule registration and extension mechanisms.
- **`calculate_shuffle_permutation_capacity.py`**: Standalone normalized permutation-space capacity calculation, including the fixed publication mode.
- **`network_stats.py`**: Time-window graph metrics using the native temporal-contact backend.
- **`build_contact_graph/jsonl_to_raw_sequences.py`**: Convert metadata-aware JSONL to the raw patient-sequence representation used by the native contact builder.
- **`build_contact_graph/batch_contact_graphs.py`**: Batch-convert generated trajectories to temporal contact graphs.
- **`build_contact_graph/build_contact_graph.c`**: Native C source for `build_contact_graph.exe`; derives temporal contacts from overlapping occupancy intervals.
- **`temporal_contact_matrix/temporal_contact_matrix.c`**: Native C source for `temporal_contact_matrix.dll`; supports fast time-window contact/adjacency queries.
- **`slice_temporal.py`**: Utilities for slicing temporal contact data into time windows.
- **`publication_analysis/`**: Canonical scripts for the manuscript's network statistics, permutation-capacity analysis, epidemic summaries, sensitivity analyses, tables, and figures.
- **`external_lib/ncls/`**: The repository's tracked copy of the NCLS dependency used by the native C components. Use this copy for native builds.

### Publication analysis and reproducibility

The publication workflow generates ten rule configurations (50 synthetic networks per configuration) and compares them with one empirical baseline network. Structural statistics are collected in monthly windows; the epidemic experiments use the separate **Replay** simulation engine. The publication scripts are separate from the GUI workflow.

Key entry points include:

| Output or stage | Script |
|---|---|
| Generate networks | `publication_analysis/batch_generate_shuffle.py` |
| Collect network statistics | `publication_analysis/batch_collect_network_stats_full_and_epi.py` |
| Summarize epidemic runs | `publication_analysis/analyze_shuffle_epidemics_marapr_v2.py` |
| Capacity/outcome comparison | `publication_analysis/build_capacity_outcome_table_v7.py` |
| Structural figures (Figures 2–3) | `publication_analysis/plot_network_stats_for_paper_v4.py` |
| Epidemic figures (Figures 4 and 8) | `publication_analysis/Replay/plot_epidemic_for_paper_v16_labels.py` |
| Capacity figure (Figure 5) | `publication_analysis/plot_shuffle_capacity_ieee_full_history_v4.py` |
| Follow-up figures (Figure 6) | `publication_analysis/make_shuffle_tnse_final_figures_v5_raw.py` |
| Initial contact snapshot (Figure 7) | `publication_analysis/plot_replay_initial_snapshot_ieee_v3.py` |
| REPLAY batch runner | `publication_analysis/Replay/run_replays_staged_monitor_v2.py` |
| Sensitivity / follow-up analyses | `publication_analysis/shuffle_epidemic_inclusion_sensitivity_v2.py`, `publication_analysis/shuffle_correlation_marapr_eda_v2.py`, `publication_analysis/shuffle_followup_eda_v2.py`, `publication_analysis/shuffle_temporal_sensitivity_final_v2.py` |
| Within-/between-rule variability | `publication_analysis/shuffle_within_between_variability_table.py` |

The figure scripts consume outputs generated by earlier stages. The REPLAY runner is an orchestration utility for the experiments, not the Replay executable. Confirm its ten-rule configuration and input paths before using it. Run publication modules from the repository root (for example, `py -m publication_analysis.plot_network_stats_for_paper_v4 --help`), and supply explicit data paths as required by each script. Some scripts use paths relative to `__file__` or project-specific defaults; check these when running from `publication_analysis/`.

**Data availability:** The analysis scripts do not include the restricted hospital movement records, patient-level contact graphs, or raw simulation outputs used in the paper. The demo dataset can be used to try the software. Do not commit restricted data or large generated outputs to this repository.

---

# Build Walkthrough

The two native Shuffle components can be built on Windows with Visual Studio 2022, CMake, and Ninja. They do not depend on Replay's CUDA build.

### Prerequisites

Make sure the following are installed and available in your system `PATH`:

- **Visual Studio 2022** with C/C++ build tools and Windows SDK
- **CMake** (3.18+ recommended)
- **Ninja**
- **Python 3.x** for the Python tools and wrappers

Use the **x64 Native Tools Command Prompt for VS 2022** so `cl.exe` and the MSVC toolchain are available.

The C sources depend on headers and native interval-tree code from NCLS and on `uthash`. NCLS source is tracked under `external_lib/ncls/`. Configure the native builds to use this copy. Inspect the component's `CMakeLists.txt` and confirm its include paths before building.

## build_contact_graph

This C component constructs temporal contact edges from interval overlaps.

### Build steps (CMake + Ninja + MSVC)

1. Open the x64 Native Tools Command Prompt for VS 2022.
2. From the Shuffle repository root, create a build directory and configure:

```bat
cmake -S build_contact_graph -B build_contact_graph\build -G Ninja -DCMAKE_BUILD_TYPE=Release
```

3. Build the executable:

```bat
cmake --build build_contact_graph\build
```

4. If the executable is produced in `build_contact_graph\build`, copy it to the location expected by your scripts:

```bat
copy /Y build_contact_graph\build\build_contact_graph.exe build_contact_graph\build_contact_graph.exe
copy /Y build_contact_graph\build\build_contact_graph.exe build_contact_graph.exe
```

If your CMake configuration emits the executable elsewhere, use its actual build output path instead. The two copy destinations are included because older workflows use the component-local executable and others use the repository-root executable.

## temporal_contact_matrix

This C component supplies efficient time-window contact queries to the Python graph-statistics workflow.

### Build steps (CMake + Ninja + MSVC)

1. Open the x64 Native Tools Command Prompt for VS 2022.
2. From the Shuffle repository root, configure:

```bat
cmake -S temporal_contact_matrix -B temporal_contact_matrix\build -G Ninja -DCMAKE_BUILD_TYPE=Release
```

3. Build the DLL:

```bat
cmake --build temporal_contact_matrix\build
```

4. If built in the default output directory, copy the DLL beside `network_stats.py`:

```bat
copy /Y temporal_contact_matrix\build\temporal_contact_matrix.dll temporal_contact_matrix\temporal_contact_matrix.dll
```

This placement matches the native-library path used by the Python wrapper. Copy the import library (`.lib`) as well only if needed for further native development.

### Debug build (optional)

For debugging, configure a **separate** directory instead of overwriting the Release build:

```bat
cmake -S temporal_contact_matrix -B temporal_contact_matrix\build-debug -G Ninja -DCMAKE_BUILD_TYPE=Debug
cmake --build temporal_contact_matrix\build-debug
```

With the single-configuration Ninja generator, `CMAKE_BUILD_TYPE` selects the configuration. Sanitizer options, if available, depend on the local toolchain and CMake configuration; do not assume `ENABLE_ASAN` exists without checking.

## For Maintainers

### Force a Clean Rebuild

From the repository root, delete only the selected component's build output directory and configure again:

```bat
rmdir /s /q build_contact_graph\build
cmake -S build_contact_graph -B build_contact_graph\build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build_contact_graph\build
```

For the temporal-contact DLL, substitute `temporal_contact_matrix` for `build_contact_graph` in the corresponding commands. Do not remove the vendored dependency sources or the project's generated datasets while cleaning build artifacts.

---

# Acknowledgements

Shuffle uses the following open-source projects:

- **ncls**: https://github.com/pyranges/ncls  
  This project includes code derived from `ncls`, tracked under `external_lib/ncls/`. The original authors did the foundational work; any bugs or issues introduced by local modifications are my responsibility. The upstream license is preserved with the vendored source.
- **uthash**: https://troydhanson.github.io/uthash/  
  Used for efficient hash table utilities in the C components.
- **Eigen**: https://libeigen.gitlab.io/  
  Used for linear algebra operations where applicable.
- **Replay**: https://github.com/HarrisonGreenlee/Replay  
  A separate, standalone GPU-accelerated epidemic simulation engine used by the publication's downstream experiments; it is not required for Shuffle's basic network generation.

Credit for the upstream code belongs to its respective authors and maintainers.
