#!/usr/bin/env python3
"""Validate and preview Aalto settings locally. No API imports or execution mode."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

from convert_targeting_weights import ConversionError, integer, load_json, number, load_configuration, device_runtime, waveform_durations, profile_signature


def close(actual, expected, label):
    actual = number(actual, label)
    if not math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-12):
        raise ConversionError(f"{label} is inconsistent: {actual:g} versus {expected:g}")


def boolean(value, label):
    if not isinstance(value, bool):
        raise ConversionError(f"{label} must be a JSON boolean")
    return value


def preview_settings(settings, config, target_indices=None):
    """Check selected device/coil profiles and build an inert per-channel plan."""
    if settings.get('schema')!='mtms.targeting_device_settings.v1' or config.get('schema')!='mtms.weight_conversion_config.v1':
        raise ConversionError('Expected converted settings and a resolved conversion configuration')
    if settings.get('conversion_only') is not True or settings.get('stimulation_performed') is not False:
        raise ConversionError('Input must be conversion_only=true and stimulation_performed=false')
    unit=settings.get('basis_didt_unit')
    if unit not in ('A/s','A/us') or unit!=config.get('basis_didt_unit') or settings.get('calibration_didt_unit')!='A/s':
        raise ConversionError('Settings and configuration must agree on dI/dt units')
    scale=number(settings.get('weight_scale'),'weight_scale',positive=True)
    waveform=settings.get('waveform_id')
    if not isinstance(waveform,str) or not waveform or waveform.startswith('REPLACE') or waveform!=config.get('waveform_id'):
        raise ConversionError('A matching non-placeholder waveform_id is required')
    for key in ('device_profile','coil_profile'):
        if settings.get(key)!=config.get(key):
            raise ConversionError('Settings '+key+' differs from selected experiment configuration')
    if profile_signature(settings.get('experiment_profile'))!=profile_signature(config.get('experiment_profile')):
        raise ConversionError('Experiment profiles changed since conversion')
    device=device_runtime(config);physical_count=device['channel_count']
    mapping=config.get('channels')
    if not isinstance(mapping,list) or not mapping:raise ConversionError('Channel mapping is required')
    n=len(mapping)
    if config.get('device_profile') is None and n!=5:
        raise ConversionError('Legacy Aalto configuration requires five channels; select device profiles for another setup')
    by_device={};basis_seen=set();coils_seen=set()
    for item in mapping:
        channel=integer(item.get('device_channel'),'configured device_channel')
        basis=integer(item.get('basis_channel_index'),'configured basis_channel_index')
        coil=integer(item.get('calibration_coil_number'),'configured calibration coil',minimum=1)
        if channel>=physical_count or channel in by_device or basis>=n or basis in basis_seen or coil in coils_seen:
            raise ConversionError('Invalid or duplicate configured channel mapping')
        number(item.get('max_voltage_v'),'configured max_voltage_v',positive=True)
        by_device[channel]=item;basis_seen.add(basis);coils_seen.add(coil)
    active=set(by_device);unused=set(range(physical_count))-active
    try:durations=waveform_durations(config,sorted(active))
    except ValueError as exc:raise ConversionError(str(exc)) from exc
    reference=config['waveform_reference']
    if settings.get('waveform_reference') is not None and settings['waveform_reference']!=reference:
        raise ConversionError('Settings waveform reference differs from configuration')
    profiles=config.get('polarity_by_coil_model');profile=settings.get('polarity_profile')
    if profiles is not None and profile not in profiles:
        raise ConversionError('Settings polarity profile is not defined in configuration')
    selected=None if target_indices is None else {integer(v,'selected target_index') for v in target_indices}
    targets=settings.get('targets')
    if not isinstance(targets,list) or not targets:raise ConversionError('Settings have no targets')
    plans=[];seen=set()
    for target in targets:
        index=integer(target.get('target_index'),'target_index')
        if index in seen:raise ConversionError('Duplicate target_index')
        seen.add(index)
        if selected is not None and index not in selected:continue
        rows=target.get('channels');volts=target.get('target_voltages');flags=target.get('reverse_polarities')
        original=target.get('original_weights');scaled=target.get('scaled_weights')
        allowed_counts={physical_count} if config.get('device_profile') is not None else {n,physical_count}
        if (not isinstance(rows,list) or len(rows) not in allowed_counts or not isinstance(volts,list) or not isinstance(flags,list)
                or len(rows)!=len(volts) or len(rows)!=len(flags) or not isinstance(original,list)
                or not isinstance(scaled,list) or len(original)!=n or len(scaled)!=n):
            raise ConversionError('Channel rows, voltages, polarities and weights must match selected device/coil counts')
        charge=[0.]*physical_count;pulses=[];ids=set();basis_ids=set();weight_ids=set();calibration_ids=set()
        for row in rows:
            channel=integer(row.get('device_channel'),'device_channel')
            if channel>=len(rows) or channel in ids:raise ConversionError('Duplicate or out-of-range device channel')
            ids.add(channel)
            voltage=number(row.get('target_voltage_v'),'target_voltage_v');reverse=boolean(row.get('reverse_polarity'),'reverse_polarity')
            close(volts[channel],voltage,'voltage list')
            if boolean(flags[channel],'polarity list')!=reverse:raise ConversionError('Polarity list disagrees with row')
            signed=number(row.get('signed_load_voltage_v'),'signed voltage')
            if channel in unused:
                if voltage!=0 or reverse or signed!=0 or any(number(row[k],k)!=0 for k in ('weight','model_didt_a_per_s','device_didt_a_per_s') if k in row):
                    label='sixth' if channel==5 and physical_count==6 else str(channel)
                    raise ConversionError('Unused '+label+' device channel must be zero with false polarity')
                if 'basis_channel_index' in row:raise ConversionError('Unused channel must not map a coil basis')
                continue
            close(voltage,abs(signed),'absolute voltage')
            if reverse!=(signed<0):raise ConversionError('Reverse polarity disagrees with signed voltage')
            entry=by_device[channel]
            limit=min(device['max_voltage_v_by_channel'][channel],number(entry['max_voltage_v'],'configured voltage limit',positive=True),
                number(row.get('max_voltage_v'),'settings voltage limit',positive=True))
            if not 0<=voltage<=limit:raise ConversionError(f'Target {index}, channel {channel}: voltage exceeds {limit:g} V')
            wi=integer(row.get('weight_index'),'weight_index');basis=integer(row.get('basis_channel_index'),'basis_channel_index')
            coil=integer(row.get('calibration_coil_number'),'calibration_coil_number',minimum=1)
            if wi>=n or wi in weight_ids or basis>=n or basis in basis_ids or coil in calibration_ids:
                raise ConversionError('Invalid or duplicate weight/basis/calibration mapping')
            weight_ids.add(wi);basis_ids.add(basis);calibration_ids.add(coil)
            if basis!=entry['basis_channel_index'] or coil!=entry['calibration_coil_number']:
                raise ConversionError('Channel mapping disagrees with configuration')
            correction=number(row.get('polarity_correction'),'polarity correction')
            expected=profiles[profile][basis] if profiles is not None else entry.get('polarity')
            if correction not in (-1,1) or correction!=expected:raise ConversionError('Polarity correction disagrees with configuration')
            weight=number(row.get('weight'),'weight');close(original[wi],weight,'original weight');close(scaled[wi],weight*scale,'scaled weight')
            basis_current=number(row.get('basis_didt'),'basis dI/dt')
            if basis_current==0:raise ConversionError('Basis dI/dt must be nonzero')
            model=weight*basis_current*scale*(1 if unit=='A/s' else 1e6)
            close(row.get('model_didt_a_per_s'),model,'model dI/dt');close(row.get('device_didt_a_per_s'),model*correction,'device dI/dt')
            coefficient=number(row.get('volts_per_didt'),'coefficient',positive=True)
            close(signed,model*correction*coefficient,'calibrated voltage arithmetic')
            charge[channel]=voltage
            pulses.append({'method':'send_pulse','channel':channel,'execution_condition':'WAIT_FOR_TRIGGER',
                'reverse_polarity':reverse,'waveform_reference':{'phases':reference['phases'],'durations_in_ticks':durations[channel]}})
        if ids!=set(range(len(rows))) or basis_ids!=set(range(n)) or weight_ids!=set(range(n)):
            raise ConversionError('Channel IDs or basis weights are incomplete')
        score=target.get('source_score')
        if score is not None and number(score,'source score')<0:raise ConversionError('source_score must be nonnegative')
        achieved=target.get('source_achieved_fields')
        if achieved is not None:
            if not isinstance(achieved,list) or len(achieved)!=3:raise ConversionError('Expected a three-component target field')
            for value in achieved:number(value,'source_achieved_fields')
        plan={'target_index':index,'label':target.get('label'),'source_score':score,'source_achieved_fields':achieved,
            'charge_preview':{'method':'send_immediate_charge_or_discharge_to_all_channels','target_voltages':charge},
            'pulse_previews':sorted(pulses,key=lambda c:c['channel']),
            'unused_channels':[{'device_channel':c,'target_voltage_v':0.,'pulse_scheduled':False} for c in sorted(unused)]}
        if 5 in unused and physical_count==6:plan['sixth_channel']={'device_channel':5,'target_voltage_v':0.,'pulse_scheduled':False}
        plans.append(plan)
    if selected is not None and selected-seen:raise ConversionError('Missing selected targets')
    if not plans:raise ConversionError('No selected targets')
    return {'schema':'mtms.targeting_trial_preview.v1','dry_run_only':True,'device_connected':False,
        'commands_executed':False,'stimulation_performed':False,'settings_checks':'passed',
        'physical_field_validation':'not performed','calibration_measurement_validation':'not performed',
        'hardware_ready':False,'waveform_id':waveform,'waveform_generated':False,'waveform_programmed':False,
        'device_id':device['id'],'targets':plans}


def render(report):
    lines = ['DRY RUN ONLY — settings checks passed; physical E-field NOT validated.',
             'No API imported, no connection, no commands executed. Each target is an independent trial preview.',
             'Channel numbers below are zero-based. Unused channels stay at 0 V with no pulse scheduled.']
    for target in report['targets']:
        lines += ['', f"Target {target['target_index'] + 1} (index {target['target_index']}): {target['label']}",
                  f"Source relative error: {target['source_score']}; achieved vector: {target['source_achieved_fields']}",
                  '# Proposed charge/discharge request; not executed:',
                  'api.send_immediate_charge_or_discharge_to_all_channels(target_voltages=' + repr(target['charge_preview']['target_voltages']) + ')']
        for command in target['pulse_previews']:
            channel = command['channel']
            lines += [f"# Channel {channel}: reference phase durations {command['waveform_reference']['durations_in_ticks']} ticks",
                      f"api.send_pulse(channel={channel}, waveform=<verified reference waveform>, execution_condition=ExecutionCondition.WAIT_FOR_TRIGGER, reverse_polarity={command['reverse_polarity']})"]
    lines += ['', 'Preview omits session setup, charge completion checks, triggers, and acquisition; it is not an executable stimulation protocol.']
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('settings', type=Path)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--target-index', type=int, action='append')
    parser.add_argument('--output', type=Path, help='Optional inert JSON preview (must not exist)')
    args = parser.parse_args(argv)
    try:
        settings = load_json(args.settings)
        config, _, _ = load_configuration(args.config)
        original_config_hash = settings.get('sources', {}).get('conversion_config', {}).get('sha256')
        if original_config_hash is not None and original_config_hash != hashlib.sha256(args.config.read_bytes()).hexdigest():
            raise ConversionError('Configuration has changed since conversion; regenerate settings with this config')
        report = preview_settings(settings, config, args.target_index)
        report['sources'] = {name: {'path': str(path.resolve()), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
                             for name, path in [('settings', args.settings), ('config', args.config)]}
        if args.output:
            if args.output.resolve() in (args.settings.resolve(), args.config.resolve()):
                raise ConversionError('Output must not overwrite input files')
            with args.output.open('x', encoding='utf-8') as stream:
                json.dump(report, stream, indent=2, allow_nan=False)
                stream.write('\n')
        print(render(report))
        return 0
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        print(f'Dry-run validation failed: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
