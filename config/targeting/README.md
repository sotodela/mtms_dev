# Targeting configuration

This mTMS-owned directory is the source of experiment profiles and reference
calibrations for the InVesalius Efield targeting plugin. The plugin no longer
bundles copies of these settings.

The development Compose neuronavigation service mounts this directory read-only
at `/app/config/targeting` and sets `MTMS_TARGETING_CONFIG_DIR` to that path.
Recreate the service after changing Compose configuration. No image rebuild is
needed just to update these JSON files.

The default remains `calibration/aalto_conversion_config.json`, preserving Aalto
model-dependent polarity corrections and channel mappings. To select a specific
experiment, choose `profiles/experiments/aalto_coilset_5_v230908.json` or
`profiles/experiments/aalto_coilset_5_v251022.json` in the targeting window.
Container file pickers use the `/app/config/targeting/` prefix. Host scripts use
`config/targeting/` relative to the mTMS checkout.

Outside Docker the plugin discovers this folder in an enclosing mTMS checkout.
For other installations, set `MTMS_TARGETING_CONFIG_DIR` to its absolute path.
Keep relative profile/calibration references intact when relocating the folder.
Reference calibration coefficients must be replaced with the calibration for the
actual coil and experiment. Waveform metadata does not program the device.
