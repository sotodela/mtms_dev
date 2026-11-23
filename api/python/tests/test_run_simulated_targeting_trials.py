import builtins
import contextlib
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from convert_targeting_weights import convert_export,ConversionError
from run_simulated_targeting_trials import run_trials,main,field_references,digest


def fixtures():
    root=Path(__file__).resolve().parents[3]
    config=json.loads((root/'conversion_config.json').read_text())
    pose={'position':[0,0,0],'orientation':[0,0,0]}
    export={'schema':'mtms.efield_targeting_results.v1','basis_dIperdt':[1]*5,
        'inputs':{'coil_model_path':'coilset-5-v230908.bin','target_points':[
            {'point_index':42,'position':[1,2,3],'direction':[1,0,0]},
            {'point_index':7,'position':[4,5,6],'direction':[0,1,0]}]},
        'channels':[{'channel_index':i,'weight_index':i,'coil_position':pose} for i in range(5)],
        'results':[{'kind':'target_optimization','target_index':0,'target_point_index':42,
            'label':'First','weights':[1e6,-2e6,0,3e6,-4e6],'achieved_fields':[1,0,0]},
            {'kind':'target_optimization','target_index':1,'target_point_index':7,
            'label':'Second','weights':[2e6,0,1e6,0,0],'achieved_fields':[0,2,0]}]}
    return convert_export(export,config,[2e-5]*5,1),config


class SimulatedTrialTests(unittest.TestCase):
    def test_repetitions_match_each_target_to_its_settings_and_field(self):
        settings,config=fixtures();before=deepcopy(settings)
        report=run_trials(settings,config,repetitions=3,seed=42)
        self.assertEqual(len(report['trials']),6)
        self.assertEqual(len({t['trial_id'] for t in report['trials']}),6)
        self.assertEqual(settings,before)
        lookup={t['target_index']:t for t in report['targets']}
        for trial in report['trials']:
            target=lookup[trial['target_index']]
            self.assertEqual(trial['target_point_index'],target['target_point_index'])
            self.assertEqual(trial['efield_id'],target['efield']['efield_id'])
            self.assertEqual(trial['settings_target_sha256'],digest(target['settings_snapshot']))
            self.assertEqual(target['efield']['full_field_status'],'not_provided')
            self.assertGreaterEqual(trial['mep']['amplitude_mv'],0)
            self.assertTrue(trial['mep']['simulated'])
            self.assertFalse(trial['stimulation_performed'])
            self.assertIsNone(trial['stimulation_timestamp'])
        self.assertEqual(lookup[0]['efield']['saved_target_vector_v_per_m'],[1,0,0])
        self.assertEqual(lookup[1]['efield']['saved_target_amplitude_v_per_m'],2)
        self.assertNotEqual(lookup[0]['efield']['efield_id'],lookup[1]['efield']['efield_id'])
        self.assertFalse(report['device_connected'])
        self.assertFalse(report['simulation']['response_depends_on_efield'])

    def test_reproducible_values_and_order_but_unique_session_and_trial_ids(self):
        s,c=fixtures()
        a=run_trials(s,c,repetitions=4,seed=10,shuffle=True)
        b=run_trials(s,c,repetitions=4,seed=10,shuffle=True)
        self.assertEqual([(t['target_index'],t['mep']) for t in a['trials']],[(t['target_index'],t['mep']) for t in b['trials']])
        self.assertNotEqual(a['session_id'],b['session_id'])
        self.assertFalse({t['trial_id'] for t in a['trials']} & {t['trial_id'] for t in b['trials']})

    def test_supplied_values_follow_target_and_repetition_even_when_shuffled(self):
        s,c=fixtures()
        report=run_trials(s,c,repetitions=3,amplitudes={'0':[.1,.2,.3],'1':[.9]},shuffle=True)
        for trial in report['trials']:
            expected=[.1,.2,.3][trial['repetition_index']] if trial['target_index']==0 else .9
            self.assertEqual(trial['mep']['amplitude_mv'],expected)
        selected=run_trials(s,c,target_indices=[1],amplitudes={'1':[0]})
        self.assertEqual([t['target_point_index'] for t in selected['trials']],[7])

    def test_invalid_input_rejected_before_trial_generation(self):
        s,c=fixtures()
        for kwargs in [{'repetitions':0},{'seed':-1},{'mean_mv':-1},{'sd_mv':float('nan')},
            {'interval_s':0},{'target_indices':[99]},{'amplitudes':{'0':[1]}},
            {'amplitudes':{'0':[1,2],'1':[3]}},{'amplitudes':{'0':[-1],'1':[0]}},
            {'amplitudes':{'0':[True],'1':[0]}}]:
            with self.subTest(kwargs=kwargs),self.assertRaises(ConversionError):run_trials(s,c,**kwargs)
        s['targets'][1]['target_voltages'][0]=2000
        with self.assertRaises(ConversionError):run_trials(s,c)

    def test_zero_sixth_channel_is_accepted_and_nonzero_is_rejected(self):
        s,c=fixtures()
        for target in s['targets']:
            target['channels'].append({'device_channel':5,'target_voltage_v':0,'signed_load_voltage_v':0,'reverse_polarity':False})
            target['target_voltages'].append(0);target['reverse_polarities'].append(False)
        report=run_trials(s,c)
        self.assertEqual(len(report['targets'][0]['efield']['model_didt_a_per_s']),5)
        s['targets'][0]['channels'][-1]['signed_load_voltage_v']=1
        with self.assertRaises(ConversionError):run_trials(s,c)

    def test_scaled_export_prediction_applies_converter_scale_once(self):
        s,c=fixtures()
        s['weight_scale']=2
        for target in s['targets']:
            target['scaled_weights']=[2*v for v in target['original_weights']]
            target['target_voltages']=[2*v for v in target['target_voltages']]
            for row in target['channels']:
                for key in ('model_didt_a_per_s','device_didt_a_per_s','signed_load_voltage_v','target_voltage_v'):
                    row[key]*=2
        report=run_trials(s,c)
        self.assertEqual(report['targets'][0]['efield']['saved_target_amplitude_v_per_m'],2)

    def test_field_id_changes_when_model_settings_or_pose_change(self):
        s,c=fixtures();a=run_trials(s,c)
        s['source_optimization']={'inputs':{'head_model':'another model'}}
        b=run_trials(s,c)
        self.assertNotEqual(a['targets'][0]['efield']['efield_id'],b['targets'][0]['efield']['efield_id'])

    def test_field_manifest_requires_exact_settings_all_targets_and_matching_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);field=root/'field.json';field.write_text('{"vectors":[[1,0,0]]}')
            manifest={'schema':'mtms.trial_efield_manifest.v1','settings_sha256':'settings-hash',
                'fields':[{'target_index':i,'path':'field.json','units':'V/m','coordinate_frame':'model'} for i in (0,1)]}
            path=root/'manifest.json';path.write_text(json.dumps(manifest))
            fields,source=field_references(path,'settings-hash',[0,1])
            self.assertEqual(fields[0]['sha256'],hashlib.sha256(field.read_bytes()).hexdigest())
            self.assertFalse(fields[0]['recalculated_by_runner'])
            with self.assertRaises(ConversionError):field_references(path,'other-hash',[0])
            with self.assertRaises(ConversionError):field_references(path,'settings-hash',[2])
            manifest['fields'][0]['sha256']='wrong';path.write_text(json.dumps(manifest))
            with self.assertRaises(ConversionError):field_references(path,'settings-hash',[0])

    def test_cli_writes_atomic_report_never_overwrites_and_imports_no_device_code(self):
        s,c=fixtures()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);settings=root/'settings.json';config=root/'config.json';output=root/'trials.json'
            settings.write_text(json.dumps(s));config.write_text(json.dumps(c))
            args=[str(settings),'--config',str(config),'--output',str(output),'--repetitions','2']
            original_import=builtins.__import__
            def guard(name,*args,**kwargs):
                if name.startswith(('MTMSApi','rclpy','serial','scipy')):raise AssertionError('Unexpected import '+name)
                return original_import(name,*args,**kwargs)
            with patch('builtins.__import__',guard),patch('socket.socket',side_effect=AssertionError('Network attempt')),patch('subprocess.Popen',side_effect=AssertionError('Process attempt')),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(args),0)
                report=json.loads(output.read_text())
                self.assertEqual(len(report['trials']),4)
                self.assertFalse(report['commands_executed'])
                before=output.read_bytes()
                self.assertEqual(main(args),2)
                self.assertEqual(output.read_bytes(),before)
                self.assertFalse(list(root.glob('*.tmp')))
                bad=root/'invalid.json';args[4]=str(bad)
                s['targets'][1]['target_voltages'][0]=float('inf');settings.write_text(json.dumps(s))
                self.assertEqual(main(args),2)
                self.assertFalse(bad.exists())

    def test_cli_config_provenance_mismatch_fails_without_output(self):
        s,c=fixtures();s['sources']={'conversion_config':{'sha256':'wrong'}}
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'settings.json';config=root/'config.json';output=root/'trials.json'
            source.write_text(json.dumps(s));config.write_text(json.dumps(c))
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main([str(source),'--config',str(config),'--output',str(output)]),2)
            self.assertFalse(output.exists())


    def test_cli_supplied_amplitudes_and_field_artifacts_keep_exact_links(self):
        s,c=fixtures()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'settings.json';config=root/'config.json'
            amplitude_file=root/'amplitudes.json';manifest_file=root/'fields.json';output=root/'session.json'
            source.write_text(json.dumps(s));config.write_text(json.dumps(c))
            amplitude_file.write_text(json.dumps({'0':[.1,.2],'1':[.8,.9]}))
            rows=[]
            for index in (0,1):
                field=root/f'field{index}.json'
                field.write_text(json.dumps({'vectors':[[index+1,0,0]]}))
                rows.append({'target_index':index,'path':field.name,'units':'V/m','coordinate_frame':'model'})
            manifest_file.write_text(json.dumps({'schema':'mtms.trial_efield_manifest.v1',
                'settings_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'fields':rows}))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(source),'--config',str(config),'--output',str(output),
                    '--repetitions','2','--amplitudes',str(amplitude_file),'--field-manifest',str(manifest_file),'--shuffle']),0)
            report=json.loads(output.read_text())
            fields={t['efield']['efield_id']:t for t in report['targets']}
            self.assertEqual(report['config_snapshot'],c)
            for trial in report['trials']:
                target=fields[trial['efield_id']]
                self.assertEqual(trial['session_id'],report['session_id'])
                self.assertEqual(target['target_index'],trial['target_index'])
                artifact=target['efield']['artifact']
                self.assertEqual(artifact['sha256'],hashlib.sha256(Path(artifact['path']).read_bytes()).hexdigest())
                expected=([.1,.2] if trial['target_index']==0 else [.8,.9])[trial['repetition_index']]
                self.assertEqual(trial['mep']['amplitude_mv'],expected)


    def test_target_mesh_identity_cannot_silently_disagree(self):
        s,c=fixtures()
        s['targets'][0]['target_point_index']=999
        with self.assertRaisesRegex(ConversionError,'identity disagrees'):run_trials(s,c)
        s['targets'][0]['target_point_index']=None
        self.assertEqual(run_trials(s,c)['targets'][0]['target_point_index'],42)

    def test_saved_pass_filter_is_explicit_and_never_infers_from_labels(self):
        from run_simulated_targeting_trials import select_targets
        s,c=fixtures()
        s['targets'][0]['source_localization']={'localized':False,'whole_cortex':True}
        s['targets'][1]['source_localization']={'localized':True,'whole_cortex':True}
        self.assertEqual(select_targets(s,c)[0],[0,1])
        self.assertEqual(select_targets(s,c,localization='passed')[0],[1])
        report=run_trials(s,c,repetitions=2,localization='passed')
        self.assertEqual([t['target_index'] for t in report['trials']],[1,1])
        self.assertEqual(report['selection']['excluded_target_indices'],[0])
        s['targets'][1]['source_localization']['whole_cortex']=False
        with self.assertRaisesRegex(ConversionError,'No targets match'):run_trials(s,c,localization='passed')
        self.assertEqual(select_targets(s,c,localization='passed',allow_empty=True)[0],[])

    def test_listing_targets_needs_no_output_and_writes_nothing(self):
        s,c=fixtures()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'settings.json';config=root/'config.json'
            source.write_text(json.dumps(s));config.write_text(json.dumps(c))
            out=io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main([str(source),'--config',str(config),'--list-targets']),0)
            self.assertIn('UNKNOWN',out.getvalue())
            self.assertEqual(len(list(root.iterdir())),2)
