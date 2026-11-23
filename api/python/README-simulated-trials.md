# Simulated targeting trials

`run_simulated_targeting_trials.py` reads **converted voltage JSON**, validates
its settings, and writes one self-contained session JSON with synthetic MEP
amplitudes linked to each target and its Efield/settings identity. It runs with
Python's standard library from this MTMS checkout. It imports no mTMS API, ROS,
serial or scientific packages, opens no device connection, and sends no commands.
There is no hardware execution option.

## Run

Export **voltage JSON** from the targeting window first. Use the exact conversion
configuration used to create it. For the window's default bundled configuration,
from the MTMS root:

```bash
python3 api/python/run_simulated_targeting_trials.py voltage_settings.json \
  --config src/neuronavigation/invesalius3/plugins/efield_targeting_area/calibration/aalto_conversion_config.json \
  --repetitions 10 --seed 42 --output simulated_trials.json
```

If the voltage file was created using the root `conversion_config.json`, use
`--config conversion_config.json` instead. An available source-config checksum
must match. The runner does not read calibration `.mat` files: it checks the
converted settings' arithmetic, limits and declared configuration, and records
that physical Efield/calibration correctness has not been verified.

The default generates nonnegative Gaussian **test numbers** with mean 0.5 mV and
standard deviation 0.1 mV. Change these with `--mean-mv` and `--sd-mv`; setting
standard deviation to zero gives a constant value. Negative Gaussian draws are
clipped to zero, so the resulting distribution's mean can differ from the input
mean near zero. These values do not depend on the Efield, predict physiology,
or represent EMG that has actually been acquired.

By default each repetition visits every exported target. `--target-index 0`
selects one **zero-based exported target index**; repeat the option to select
several. `--shuffle` randomizes the complete trial order with the seed.
`--interval-s 2` records logical times 0, 2, 4, ... seconds without sleeping.
UTC timestamps record when simulation records were generated, not stimulus times.
Amplitudes and order are reproducible for the same inputs/seed; UUID trial and
session IDs and generation timestamps intentionally differ between runs.

All selected settings are checked before output is created, including voltage
limits, polarity and current arithmetic, mappings, waveform metadata, and the
unused sixth Aalto channel. Settings that fail localization may still be used to
simulate data; their diagnostic metadata remains in the saved snapshot. The
runner does not interpret that as approval for a real trial.

## Supply your own numbers

Use a JSON object keyed by exported target index. Each value is a list of mV
amplitudes, either one value repeated for all trials or one per repetition:

```json
{"0": [0.2, 0.4, 0.3], "1": [0.8]}
```

```bash
python3 api/python/run_simulated_targeting_trials.py voltage_settings.json \
  --config conversion_config.json --repetitions 3 \
  --amplitudes api/python/examples/simulated_mep_amplitudes.example.json \
  --output simulated_trials_custom.json
```

Adjust the example's keys to exactly match the selected targets. With shuffling,
values remain assigned by target/repetition rather than accidental trial order.
All supplied values are labelled simulated test inputs, even if you copied the
numbers from real data. This runner does not import a measured EMG dataset or
pretend to have measured a peak-to-peak response.

## Saved records and Efield matching

The output records:

- Session/trial UUIDs, target index, mesh point ID, label and repetition.
- Simulated amplitude in mV and its generation method.
- Immutable converted-settings and configuration snapshots and source hashes.
- Each target's pose, voltages, polarities, channel weights and model dI/dt.
- An Efield ID linking every trial to the corresponding target settings.
- Saved target-vector prediction and magnitude, when present in the voltage JSON.
- Optional full Efield file references, with checksums and coordinate-frame labels.

**Converted voltage JSON does not include full cortex Efield arrays.** Without
additional Efield files, `full_field_status` is `not_provided`. The saved target
vector comes from the original optimizer and is scaled by the converter's extra
`weight_scale` once. It is explicitly labelled as an optimizer prediction, not a
new voltage-based Efield recalculation. Missing vectors are recorded as missing.
The script never substitutes dummy cortex arrays or claims to validate the Efield.

If an offline algorithm needs full cortical Efields, save those separately from
the numerical model and provide `--efield-manifest efields.json`. The runner does
not create or recalculate these files. Example manifest:

```json
{
  "schema": "mtms.trial_efield_manifest.v1",
  "settings_sha256": "SHA256_OF_THE_EXACT_VOLTAGE_SETTINGS_FILE",
  "fields": [
    {
      "target_index": 0,
      "path": "Efields/target_0.npz",
      "units": "V/m",
      "coordinate_frame": "efield_model"
    }
  ]
}
```

List every selected target and use the actual Efield producer's coordinate frame.
Use `sha256sum voltage_settings.json` to obtain the settings hash. Field paths
resolve relative to the manifest. An optional `sha256` in a Efield entry is also
checked against the file. Existing JSON, NumPy or other Efield artifacts can be
referenced: the runner hashes their bytes, not their numerical contents.
A matching manifest is a **declared association**, not independent proof that
those Efields were calculated with those settings. Field arrays remain external;
their absolute paths and hashes are saved so later readers can verify identity.

Join records for algorithm development by `efield_id`:

```python
import json
with open("simulated_trials.json") as stream:
    session = json.load(stream)
efields = {target["efield"]["efield_id"]: target for target in session["targets"]}
for trial in session["trials"]:
    matched = efields[trial["efield_id"]]
    mep_mv = trial["mep"]["amplitude_mv"]
    settings = matched["settings_snapshot"]
    efield_file = matched["efield"]["artifact"]  # None if not supplied
```

Each output path must be new and its parent directory must exist. A complete
report is published atomically and existing files are never overwritten.

## Tests

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s api/python/tests -v
```

The simulation-specific tests need only standard Python. The separate MATLAB
calibration converter test additionally uses SciPy when available.

## Export Efields directly from InVesalius

The targeting window's **Export full Efields** button generates the manifest
and Efield files automatically. Select your converted voltage JSON and a parent
folder. It recalculates every target from the final voltage-derived currents and
saves a new bundle with `voltage_settings.json`, `manifest.json`, and compressed
`target_XXXXXX.npz` files. Use that exact settings copy with the manifest:

```bash
python3 api/python/run_simulated_targeting_trials.py my_bundle/voltage_settings.json \
  --config src/neuronavigation/invesalius3/plugins/efield_targeting_area/calibration/aalto_conversion_config.json \
  --efield-manifest my_bundle/manifest.json \
  --repetitions 10 --seed 42 --output simulated_trials.json
```

Use your actual export configuration if it differs from the window default.
The runner also checks per-target settings checksums and voltage-derived currents
when present in the generated manifest. Simulated records retain model paths,
file hashes and the manifest's recalculated target vector, separately from the
original optimizer-predicted vector. Field arrays remain in the NPZ files:

```python
import json
import numpy as np
with open("simulated_trials.json") as stream:
    session = json.load(stream)
by_efield = {target["efield"]["efield_id"]: target for target in session["targets"]}
for trial in session["trials"]:
    target = by_efield[trial["efield_id"]]
    artifact = target["efield"]["artifact"]
    with np.load(artifact["path"], allow_pickle=False) as efield:
        vectors = efield["vectors_v_per_m"]
        coordinates = efield["points_mm"]
        metadata = json.loads(str(efield["metadata_json"]))
        mep_mv = trial["mep"]["amplitude_mv"]
        # Your algorithm can now use this MEP and its matched Efield arrays.
```

Points use the loaded cortex's `efield_mesh` frame in mm; vectors retain the
numerical backend's components in V/m. Those frames are explicitly distinguished
in NPZ metadata. Model JSON, cortex/boundary meshes, coil-model paths, available
hashes and conductivities are included. Missing/unreadable source files are
marked, not inferred. The runner still performs no Efield recomputation or
physical validation, and simulated amplitudes remain synthetic test numbers.

## Which solutions are used?

The targeting-window export contains **one selected variant per target**, not
all baseline/refinement variants. The currently displayed variant wins for its
target; other targets use their first variant (the chosen optimizer). Single
channel references are not converted. Neither voltage export nor full Efield
export automatically discards localization failures. The full Efield export
processes every target present in its voltage JSON.

Simulation defaults to all exported targets, including localization FAIL or
UNKNOWN, and records the selection policy. You can now inspect/select explicitly:

```bash
# List zero-based indices, mesh IDs, saved localization status and labels.
python3 api/python/run_simulated_targeting_trials.py my_bundle/voltage_settings.json \
  --config src/neuronavigation/invesalius3/plugins/efield_targeting_area/calibration/aalto_conversion_config.json \
  --list-targets

# Add --localization passed to your normal simulation command to keep only PASS.
# Add --target-index 1 --target-index 2 to choose particular target indices.
```

`--localization passed` requires an explicit whole-cortex saved localization
PASS. FAIL, missing diagnostics and incomplete-ROI diagnostics are excluded.
The option can be combined with manual target selection (their intersection).
This filters **saved optimizer diagnostics**, not a new numerical/physical check
or proof of stimulation suitability. If none qualify, simulation fails without
creating output. Use `--localization all` (default) to develop algorithms on
failed and successful solutions together. `selection` in the session JSON stores
requested, selected and excluded target indices and their saved statuses.
For custom amplitude JSON, its keys must match the targets left after filtering.
`--list-targets` writes no output and does not require an output path.

## Experiment profiles

`--config` can select a modular experiment JSON with independent site, device,
coil, calibration and waveform selections. See the
[profile guide](../../src/neuronavigation/invesalius3/plugins/efield_targeting_area/profiles/README.md).
Simulation resolves it and verifies that its profiles match those saved during
voltage conversion. Old voltage files retain their original legacy configuration.
For profiled devices, active/unused channels, voltage limits, timing ticks and
phase durations are read from profiles; legacy Aalto behavior stays unchanged.
The session stores the resolved configuration and source profiles. No waveform
is generated/programmed, and simulated amplitudes remain test numbers.
