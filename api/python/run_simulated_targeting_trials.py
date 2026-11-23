#!/usr/bin/env python3
"""Record simulated targeting trials. No device/API/ROS imports or hardware mode."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import random
import sys
import tempfile
import uuid

from convert_targeting_weights import ConversionError, integer, load_json, number, load_configuration
from dry_run_targeting_trial import preview_settings


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def reference(path):
    path = Path(path).resolve()
    return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


class SimulatedBackend:
    """Numeric test values; no physiological model and no device connection."""
    def __init__(self, seed=0, mean_mv=.5, sd_mv=.1, amplitudes=None):
        self.random = random.Random(seed)
        self.mean = number(mean_mv, 'mean amplitude')
        self.sd = number(sd_mv, 'amplitude standard deviation')
        if self.mean < 0 or self.sd < 0:
            raise ConversionError('Simulated mean and standard deviation must be nonnegative')
        self.amplitudes = amplitudes

    def acquire(self, target_index, repetition):
        if self.amplitudes is None:
            amplitude = max(0., self.random.gauss(self.mean, self.sd))
            source = 'nonnegative_gaussian_test_numbers'
        else:
            values = self.amplitudes[str(target_index)]
            amplitude = values[0] if len(values) == 1 else values[repetition]
            source = 'user_supplied_test_numbers'
        return {'amplitude_mv': amplitude, 'source': source, 'simulated': True,
                'amplitude_kind': 'synthetic_scalar_not_measured_peak_to_peak',
                'raw_emg_included': False, 'physiological_prediction': False}


def efield_references(manifest_path, settings_sha256, target_indices, settings=None):
    """Bind caller-supplied Efield files to this exact converted-settings file.

    Hashes prove file identity and declared association, not physical correctness
    or that the arrays were calculated with the stated settings.
    """
    if manifest_path is None:
        return {}, None
    manifest_path = Path(manifest_path).resolve()
    manifest = load_json(manifest_path)
    if manifest.get('schema') != 'mtms.trial_efield_manifest.v1' or manifest.get('settings_sha256') != settings_sha256:
        raise ConversionError('Field manifest must reference the SHA-256 of this exact settings JSON')
    rows = manifest.get('fields')
    if not isinstance(rows, list):
        raise ConversionError('Field manifest needs a Efields list')
    efields = {}
    for row in rows:
        index = integer(row.get('target_index'), 'Efield target_index')
        if index in efields:
            raise ConversionError('Duplicate target in Efield manifest')
        filename = row.get('path')
        frame = row.get('coordinate_frame')
        if not isinstance(filename, str) or not filename or row.get('units') != 'V/m' or not isinstance(frame, str) or not frame:
            raise ConversionError('Field entries need a path, units=V/m and a coordinate_frame')
        path = Path(filename).expanduser()
        if not path.is_absolute():
            path = manifest_path.parent / path
        item = reference(path)
        if row.get('sha256') is not None and row['sha256'] != item['sha256']:
            raise ConversionError('Field file checksum does not match manifest')
        if settings is not None and row.get('settings_target_sha256') is not None:
            original=next((t for t in settings['targets'] if t['target_index']==index),None)
            if original is None or digest(original)!=row['settings_target_sha256']:
                raise ConversionError('Field target settings checksum disagrees with voltage settings')
            if row.get('model_didt_a_per_s') is not None:
                currents=[r['model_didt_a_per_s'] for r in sorted((r for r in original['channels'] if 'basis_channel_index' in r),key=lambda r:r['basis_channel_index'])]
                actual=row['model_didt_a_per_s']
                if not isinstance(actual,list) or len(actual)!=len(currents) or any(not math.isclose(number(a,'Efield current'),b,rel_tol=1e-9,abs_tol=1e-12) for a,b in zip(actual,currents)):
                    raise ConversionError('Field currents disagree with voltage-derived settings')
        target_vector=row.get('target_vector_v_per_m')
        if target_vector is not None:
            if not isinstance(target_vector,list) or len(target_vector)!=3:
                raise ConversionError('Manifest target Efield vector needs three components')
            target_vector=[number(v,'manifest target vector') for v in target_vector]
        efields[index] = dict(item, model=deepcopy(row.get('model',manifest.get('model'))),
            target_vector_v_per_m=target_vector, source=row.get('source','external_field_file'),
            units='V/m', coordinate_frame=frame,
            association='declared_by_manifest_for_exact_settings_and_target', recalculated_by_runner=False)
    if set(target_indices) - efields.keys():
        raise ConversionError('Field manifest is missing one or more selected targets')
    return efields, reference(manifest_path)


# Compatibility for existing callers; new code uses efield_references.
field_references = efield_references

def localization_status(target):
    """Saved localization diagnostics only; not a new Efield/hardware check."""
    metrics=target.get('source_localization')
    if not isinstance(metrics,dict) or metrics.get('whole_cortex') is not True:
        return 'UNKNOWN'
    constraint=target.get('source_localization_constraint') or {}
    if constraint.get('returned_solution_satisfies_constraint') is False:
        return 'FAIL'
    if metrics.get('localized') is True:return 'PASS'
    if metrics.get('localized') is False:return 'FAIL'
    return 'UNKNOWN'


def select_targets(settings,config,target_indices=None,localization='all',allow_empty=False):
    if localization not in ('all','passed'):
        raise ConversionError('Localization selection must be all or passed')
    plan=preview_settings(settings,config,target_indices)
    requested=[t['target_index'] for t in plan['targets']]
    targets={t['target_index']:t for t in settings['targets']}
    selected=[i for i in requested if localization=='all' or localization_status(targets[i])=='PASS']
    if not selected and not allow_empty:
        raise ConversionError('No targets match the selection; PASS-only requires explicit whole-cortex saved localization PASS')
    return selected,{'localization_filter':localization,'pass_source':'saved_optimization_diagnostics_not_new_validation',
        'requested_target_indices':requested,'selected_target_indices':selected,
        'excluded_target_indices':[i for i in requested if i not in selected],
        'saved_localization_status':{str(i):localization_status(targets[i]) for i in requested}}


def run_trials(settings, config, *, repetitions=1, seed=0, mean_mv=.5, sd_mv=.1,
               target_indices=None, amplitudes=None, efields=None, interval_s=1., shuffle=False, localization='all', fields=None):
    """Validate every selected target before producing any trial records."""
    repetitions = integer(repetitions, 'repetitions', minimum=1)
    seed = integer(seed, 'seed')
    interval_s = number(interval_s, 'simulated interval', positive=True)
    selected,selection = select_targets(settings,config,target_indices,localization)
    if amplitudes is not None:
        if not isinstance(amplitudes, dict) or set(amplitudes) != {str(i) for i in selected}:
            raise ConversionError('Amplitude JSON keys must exactly match selected zero-based target indices')
        amplitudes = deepcopy(amplitudes)
        for values in amplitudes.values():
            if not isinstance(values, list) or len(values) not in (1, repetitions):
                raise ConversionError('Each amplitude list needs one value or one value per repetition')
            for value in values:
                if number(value, 'simulated MEP amplitude') < 0:
                    raise ConversionError('Simulated MEP amplitudes must be nonnegative')
    backend = SimulatedBackend(seed, mean_mv, sd_mv, amplitudes)
    if fields is not None:
        if efields is not None:
            raise ConversionError('Pass efields only; do not combine it with the legacy fields argument')
        efields=fields
    efields = efields or {}
    settings_id = digest(settings)
    by_target = {t['target_index']:t for t in settings['targets']}
    records, targets = [], []
    session_id = str(uuid.uuid4())
    for index in selected:
        target = deepcopy(by_target[index])
        metadata = target.get('target') or {}
        if not isinstance(metadata,dict):
            raise ConversionError('Target metadata must be an object when present')
        point_id = target.get('target_point_index',metadata.get('point_index'))
        if point_id is None:
            point_id = metadata.get('point_index')
        if point_id is not None:
            point_id = integer(point_id,'target mesh point')
        if metadata.get('point_index') is not None and point_id != integer(metadata['point_index'],'target metadata mesh point'):
            raise ConversionError('Target mesh-point identity disagrees with its metadata')
        settings_target_id = digest(target)
        # Include model/conversion provenance in the ID: equal currents in
        # different head models must not silently share an Efield identity.
        efield_id = 'efield-' + digest({'settings_id':settings_id,'target_index':index,
                                     'settings_target_sha256':settings_target_id})
        predicted = target.get('source_achieved_fields')
        if predicted is not None:
            predicted = [number(v,'saved target vector') * settings['weight_scale'] for v in predicted]
        targets.append({'target_index':index, 'target_point_index':point_id,
            'label':target.get('label'), 'settings_target_sha256':settings_target_id,
            'settings_snapshot':target, 'efield':{
                'efield_id':efield_id, 'full_field_status':'referenced_file' if index in efields else 'not_provided',
                'artifact':deepcopy(efields.get(index)), 'field_units':'V/m',
                'head_model':deepcopy(efields.get(index,{}).get('model')),
                'recalculated_target_vector_v_per_m':deepcopy(efields.get(index,{}).get('target_vector_v_per_m')),
                'recalculated_vector_provenance':'field_manifest_not_independently_recalculated' if efields.get(index,{}).get('target_vector_v_per_m') is not None else 'not_provided',
                'model_didt_a_per_s':[row['model_didt_a_per_s'] for row in sorted((r for r in target['channels'] if 'basis_channel_index' in r), key=lambda r:r['basis_channel_index'])],
                'coil_position':deepcopy(target.get('coil_position')),
                'saved_target_vector_v_per_m':predicted,
                'saved_target_amplitude_v_per_m':math.sqrt(sum(v*v for v in predicted)) if predicted is not None else None,
                'target_vector_source':'optimizer_prediction_not_voltage_recalculation' if predicted is not None else 'not_provided',
                'physical_field_validated':False}})
    lookup = {t['target_index']:t for t in targets}
    # A repetition visits every selected target; shuffle is deterministic and
    # uses a separate generator so it does not consume the amplitude RNG.
    schedule = [(index, repetition) for repetition in range(repetitions) for index in selected]
    if shuffle:
        random.Random(seed).shuffle(schedule)
    for sequence, (index, repetition) in enumerate(schedule):
        target = lookup[index]
        records.append({'trial_id':str(uuid.uuid4()), 'session_id':session_id, 'sequence_index':sequence,
            'target_index':index, 'target_point_index':target['target_point_index'],
            'target_label':target['label'], 'repetition_index':repetition,
            'settings_target_sha256':target['settings_target_sha256'],
            'efield_id':target['efield']['efield_id'],
            'simulated_time_s':sequence*interval_s,
            'generated_at_utc':datetime.now(timezone.utc).isoformat(),
            'measured_coil_pose':None, 'stimulation_timestamp':None,
            'stimulation_performed':False, 'mep':backend.acquire(index,repetition)})
    return {'schema':'mtms.simulated_targeting_trials.v1', 'session_id':session_id,
        'created_at_utc':datetime.now(timezone.utc).isoformat(),
        'backend':'simulated','simulation_only':True, 'device_connected':False,
        'commands_executed':False,'stimulation_performed':False,'hardware_ready':False,
        'settings_checks':'passed', 'selection':selection, 'settings_snapshot_sha256':settings_id,
        'settings_snapshot':deepcopy(settings), 'config_snapshot':deepcopy(config), 'targets':targets, 'trials':records,
        'simulation':{'seed':seed,'repetitions_per_target':repetitions,
            'mean_mv':backend.mean,'sd_mv':backend.sd,'amplitudes':deepcopy(amplitudes),
            'shuffle':bool(shuffle),'interval_s':interval_s,'real_time_waits':False,
            'response_depends_on_efield':False,'physiological_prediction':False}}


def save_report(report, output):
    """Publish a complete JSON atomically; never replace an existing path."""
    output = Path(output).absolute()
    serialized = json.dumps(report,indent=2,allow_nan=False)+'\n'
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=output.parent,
                prefix='.'+output.name+'.',suffix='.tmp',delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(serialized)
        os.link(temporary,output)  # exclusive creation, including dangling symlinks
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('settings',type=Path,help='Converted voltage JSON')
    parser.add_argument('--config',type=Path,required=True,help='Same conversion configuration used for export')
    parser.add_argument('--output',type=Path,help='New session JSON; required unless listing targets')
    parser.add_argument('--target-index',type=int,action='append',help='Zero-based index; repeat to select targets')
    parser.add_argument('--list-targets',action='store_true',help='Show target indices, saved localization status and selection; write nothing')
    parser.add_argument('--localization',choices=('all','passed'),default='all',help='All exported targets or only saved whole-cortex localization PASS')
    parser.add_argument('--repetitions',type=int,default=1)
    parser.add_argument('--seed',type=int,default=0)
    parser.add_argument('--mean-mv',type=float,default=.5)
    parser.add_argument('--sd-mv',type=float,default=.1)
    parser.add_argument('--amplitudes',type=Path,help='JSON object mapping target indices to amplitude lists in mV')
    parser.add_argument('--efield-manifest','--field-manifest',dest='efield_manifest',type=Path,help='Optional exact-settings references to saved cortex Efield files')
    parser.add_argument('--interval-s',type=float,default=1.,help='Logical interval only; the runner never sleeps')
    parser.add_argument('--shuffle',action='store_true')
    args = parser.parse_args(argv)
    if args.output is None and not args.list_targets:
        parser.error('--output is required unless --list-targets is used')
    try:
        settings=load_json(args.settings)
        config,_,_=load_configuration(args.config)
        settings_ref,config_ref = reference(args.settings),reference(args.config)
        original_hash = settings.get('sources',{}).get('conversion_config',{}).get('sha256')
        if original_hash is not None and original_hash != config_ref['sha256']:
            raise ConversionError('Configuration changed since conversion; use the exact export configuration')
        # Validate selection before using it to bind optional full Efield files.
        indices,selection=select_targets(settings,config,args.target_index,args.localization,args.list_targets)
        if args.list_targets:
            print('Zero-based target index | mesh point | saved localization | selected | label')
            for target in settings['targets']:
                i=target['target_index']
                print(f"{i} | {target.get('target_point_index')} | {localization_status(target)} | {'yes' if i in indices else 'no'} | {target.get('label')}")
            print('PASS means saved optimization localization only; no new physical validation.')
            return 0
        efields,manifest_ref = efield_references(args.efield_manifest,settings_ref['sha256'],indices,settings)
        amplitudes = load_json(args.amplitudes) if args.amplitudes else None
        report = run_trials(settings,config,repetitions=args.repetitions,seed=args.seed,
            mean_mv=args.mean_mv,sd_mv=args.sd_mv,target_indices=args.target_index,
            amplitudes=amplitudes,efields=efields,interval_s=args.interval_s,shuffle=args.shuffle,localization=args.localization)
        report['sources'] = {'settings':settings_ref,'config':config_ref,
            'amplitudes':reference(args.amplitudes) if args.amplitudes else None,
            'field_manifest':manifest_ref}
        save_report(report,args.output)
        print(f"SIMULATION ONLY: saved {len(report['trials'])} trials for {len(report['targets'])} targets to {args.output}")
        print('No device connection, commands or stimulation. MEPs are synthetic test values.')
        if not efields:
            print('Full cortex Efields were not supplied; records contain settings-linked Efield descriptors and saved target predictions only.')
        return 0
    except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError) as exc:
        print(f'Simulated trial failed: {exc}',file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
