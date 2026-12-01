# Experiment profiles (offline settings)

The **E-field Targeting Area plugin window** is the InVesalius window with
Prepare targeting request, Export voltage JSON, Validate voltage settings and
Export full E-fields. Its **Experiment profile** file picker accepts the new
experiment JSON described here or the original `calibration/aalto_conversion_config.json`.
The original Aalto configuration remains the default for compatibility with
existing exports and automatic selection between the two known coil models.

Each new experiment file selects five independent profile files:

| Selection | Contents |
|---|---|
| Site | Supported devices and wiring maps for each coil profile |
| Device | Physical channel count, per-channel voltage ceilings, timing tick and duration limits, unused-channel policy |
| Coil model | Geometry/model basename, number of model channels, model-to-device polarity corrections |
| Calibration | Experiment-specific coefficient-data path, with declared device/coil/waveform compatibility and A/s units |
| Waveform | Reference phase names and per-active-channel durations; not an executable waveform |

## Aalto presets

- `experiments/aalto_coilset_5_v230908.json`
- `experiments/aalto_coilset_5_v251022.json`

Both preserve the existing Aalto mapping, voltage ceilings, waveform timing and
reference voltage-per-dI/dt coefficients. The polarity corrections differ as in
the repository's coil specification CSV. These bundled coefficients are reference
values; select the actual calibration for each experiment.

Example experiment:

```json
{
  "schema": "mtms.targeting_experiment.v1",
  "id": "my_experiment",
  "site_profile": "../sites/aalto.json",
  "device_profile": "../devices/aalto_mk3.json",
  "coil_profile": "../coils/coilset_5_v230908.json",
  "calibration_profile": "../calibrations/aalto_reference_coilset_5_v230908.json",
  "waveform_profile": "../waveforms/aalto_default.json",
  "basis_didt_unit": "A/s"
}
```

Copy an experiment and edit those references for your experiment. Each path is
resolved relative to the JSON that references it. A calibration profile's `file`
therefore resolves relative to that calibration profile, not the experiment or
working directory. The coefficient file can be JSON with `didt_unit: "A/s"` and
`volts_per_didt`, or the supported MATLAB `calibration_data.volts_per_didt` file.
MATLAB files require SciPy; JSON and profile resolution use standard Python.

A calibration profile declares `device_id`, `coil_id` and `waveform_id`. All must
match the selected profiles. Changing a waveform reference while keeping an
incompatible calibration selection is rejected. These are declared compatibility
checks; software cannot establish which physical coil was calibrated or verify
wiring from a JSON identifier.

The selected InVesalius coil-model basename must also match the selected coil
profile. Hyphens/underscores are normalized. **Selecting a profile does not load
another coil geometry into InVesalius.** Load the correct model and prepare new
basis fields before converting solutions for that model. Profiles do not change
the head model, solve the optimization or rescale intensity.

## What the waveform profile means

For example, Aalto's reference contains 25 ns ticks and rising/hold/falling phase
durations such as `[2400, 1200, 1560]` for channel 0. These describe the intended
reference pulse that the selected calibration belongs to. The software checks
that the timings fit the selected device's declared tick/duration limits.

**It does not generate PWM switching commands, upload a waveform, charge a
capacitor, or trigger a pulse.** Changing the waveform ID alone never makes the
device produce a different pulse. Voltage JSON records `waveform_generated=false`
and `waveform_programmed=false`. A future hardware runner would need to construct
or approximate and program the actual waveform using an independently validated
device backend. The current runner produces simulated MEP numbers only.

## Provenance and other sites/devices

The resolved export snapshots the experiment and all five profiles, their file
hashes, the coefficient-data hash and the actual calibration coefficients used.
Simulation and previews compare profile contents/hashes, ignoring host/container
path-prefix differences. They do not reinterpret an old voltage file using new
coefficients. Continue using an old export's original legacy configuration; a
new experiment profile is a different configuration even if its numbers match.

Another site can supply its own site/device/coil/calibration/waveform files.
Offline conversion, previews, simulation and field-file matching support other
channel counts and noncontiguous device-channel maps. Inactive physical channels
are explicitly zero, with no pulse preview. Voltage limits come from the selected
device and any stricter site limit; the Aalto defaults are not silently applied
to profiled devices. Waveform references may have other phase counts and ticks.

**Current numerical GUI limitation:** InVesalius's voltage-derived field
validation/export path still requires a loaded five-coil model. Other channel
counts are rejected there with an explicit message, even though offline settings
and simulation support them. A profile does not add numerical or hardware support
for a new transducer. Other sites with supported five-coil numerical models can
use their own mappings/calibrations through these profiles.

Exports protect selected profile/calibration files against accidental overwrite.
No hardware execution path is added by this profile system.
