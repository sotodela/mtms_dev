from copy import deepcopy
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from convert_targeting_weights import load_configuration,load_calibration,convert_export,ConversionError
from dry_run_targeting_trial import preview_settings
from run_simulated_targeting_trials import run_trials,main as simulate

ROOT=Path(__file__).resolve().parents[3]
PROFILES=ROOT/'src/neuronavigation/invesalius3/plugins/efield_targeting_area/profiles'


def make_profiles(root):
    def save(name,value):(root/name).write_text(json.dumps(value))
    experiment={'schema':'mtms.targeting_experiment.v1','id':'test_experiment',
        **{role+'_profile':role+'.json' for role in ('site','device','coil','calibration','waveform')}}
    save('experiment.json',experiment)
    save('site.json',{'schema':'mtms.site_profile.v1','id':'test_site','supported_device_ids':['test_device'],
        'channel_maps':{'test_coil':[{'basis_channel_index':0,'device_channel':2,'calibration_coil_number':1},
            {'basis_channel_index':1,'device_channel':0,'calibration_coil_number':2}]}})
    save('device.json',{'schema':'mtms.device_profile.v1','id':'test_device','channel_count':4,
        'max_voltage_v_by_channel':[2000,1500,1700,1500],'unused_channel_policy':'zero',
        'waveform_tick_duration_s':1e-6,'waveform_max_ticks':1000})
    save('coil.json',{'schema':'mtms.coil_profile.v1','id':'test_coil','model_identifier':'test_two_coil',
        'channel_count':2,'polarity_corrections':[1,-1]})
    save('calibration.json',{'schema':'mtms.calibration_profile.v1','id':'test_calibration',
        'device_id':'test_device','coil_id':'test_coil','waveform_id':'test_pulse','didt_unit':'A/s','file':'coefficients.json'})
    save('coefficients.json',{'didt_unit':'A/s','volts_per_didt':[2e-5,2e-5]})
    save('waveform.json',{'schema':'mtms.waveform_profile.v1','id':'test_pulse',
        'reference':{'tick_duration_s':1e-6,'phases':['up','down'],
            'durations_ticks_by_device_channel':{'0':[10,15],'2':[12,16]}}})
    return root/'experiment.json'


def optimization(count=2,model='test_two_coil.bin'):
    pose={'position':[0,0,0],'orientation':[0,0,0],'coordinate_frame':'invesalius',
        'world_coordinate_status':'ok','world_coordinate_frame':'invesalius_world',
        'world_position_units':'mm','world_position':[0,0,0],'world_orientation':[0,0,0],
        'world_orientation_units':'degrees','world_orientation_axes':'sxyz'}
    target=dict(pose,point_index=0,direction=[1,0,0])
    return {'schema':'mtms.efield_targeting_results.v1','basis_dIperdt':[1]*count,
        'inputs':{'coil_model_path':model,'target_points':[target]},
        'channels':[{'channel_index':i,'weight_index':i,'coil_position':pose} for i in range(count)],
        'results':[{'kind':'target_optimization','target_index':0,'target_point_index':0,
            'weights':([80e6,50e6] if count==2 else [1e6,-2e6,0,3e6,-4e6]),'achieved_fields':[1,0,0]}]}


class ExperimentProfileTests(unittest.TestCase):
    def test_both_aalto_model_presets_preserve_existing_calibrated_settings(self):
        legacy=ROOT/'src/neuronavigation/invesalius3/plugins/efield_targeting_area/calibration/aalto_conversion_config.json'
        old,cal,_=load_configuration(legacy)
        for model in ('coilset_5_v230908','coilset_5_v251022'):
            profile=PROFILES/'experiments'/('aalto_'+model+'.json')
            config,calibration,sources=load_configuration(profile)
            export=optimization(5,model.replace('_','-')+'.bin')
            # Model spelling deliberately uses conventional coilset-5-v... form.
            export['inputs']['coil_model_path']=model.replace('coilset_5_','coilset-5-')+'.bin'
            a=convert_export(export,old,load_calibration(cal),1)
            b=convert_export(export,config,load_calibration(calibration),1)
            for first,second in zip(a['targets'][0]['channels'],b['targets'][0]['channels']):
                for key in ('signed_load_voltage_v','reverse_polarity','model_didt_a_per_s'):
                    self.assertEqual(first[key],second[key])
            self.assertEqual(len(b['targets'][0]['channels']),6)
            self.assertEqual(b['targets'][0]['channels'][5]['target_voltage_v'],0)
            self.assertEqual(len(sources),6)
            self.assertFalse(b['waveform_generated']);self.assertFalse(b['waveform_programmed'])
            self.assertEqual(preview_settings(b,config)['targets'][0]['sixth_channel']['pulse_scheduled'],False)

    def test_custom_site_device_coil_calibration_waveform_and_noncontiguous_wiring(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);path=make_profiles(root)
            config,cal,_=load_configuration(path)
            settings=convert_export(optimization(),config,load_calibration(cal),1)
            target=settings['targets'][0]
            self.assertAlmostEqual(target['target_voltages'][2],1600) # valid here; no hidden 1490 V Aalto cap
            self.assertEqual([row['device_channel'] for row in target['channels']],[0,1,2,3])
            report=preview_settings(settings,config)
            self.assertEqual(report['device_id'],'test_device')
            self.assertEqual([p['channel'] for p in report['targets'][0]['pulse_previews']],[0,2])
            self.assertEqual(report['targets'][0]['pulse_previews'][1]['waveform_reference']['durations_in_ticks'],[12,16])
            trial=run_trials(settings,config)['targets'][0]
            self.assertEqual(trial['efield']['model_didt_a_per_s'],[80e6,50e6])
            source=root/'settings.json';source.write_text(json.dumps(settings));output=root/'trials.json'
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(simulate([str(source),'--config',str(path),'--output',str(output)]),0)
            self.assertEqual(json.loads(output.read_text())['config_snapshot']['experiment_profile']['id'],'test_experiment')

    def test_incompatible_selections_fail_before_conversion(self):
        for role,key,value in [('calibration','waveform_id','other'),('calibration','coil_id','other'),
            ('calibration','device_id','other'),('calibration','didt_unit','A/us'),
            ('device','channel_count',0),('device','max_voltage_v_by_channel',[100]),
            ('coil','polarity_corrections',[1,0]),('waveform','reference',{'tick_duration_s':2e-6,'phases':['x']})]:
            with self.subTest(role=role,key=key),tempfile.TemporaryDirectory() as directory:
                root=Path(directory);path=make_profiles(root)
                file=root/(role+'.json');data=json.loads(file.read_text());data[key]=value;file.write_text(json.dumps(data))
                with self.assertRaises(ValueError):load_configuration(path)

    def test_wrong_model_or_changed_profile_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);path=make_profiles(root);config,cal,_=load_configuration(path)
            with self.assertRaises(ConversionError):convert_export(optimization(model='other.bin'),config,load_calibration(cal),1)
            settings=convert_export(optimization(),config,load_calibration(cal),1)
            file=root/'device.json';device=json.loads(file.read_text());device['max_voltage_v_by_channel'][2]=1650
            file.write_text(json.dumps(device));changed,_,_=load_configuration(path)
            with self.assertRaises(ConversionError):preview_settings(settings,changed)
            relocated=deepcopy(config)
            for source in relocated['experiment_profile']['sources']:source['path']='/different/container/'+Path(source['path']).name
            self.assertEqual(preview_settings(settings,relocated)['settings_checks'],'passed')

    def test_unused_channels_and_profile_limits_are_enforced(self):
        with tempfile.TemporaryDirectory() as directory:
            path=make_profiles(Path(directory));config,cal,_=load_configuration(path)
            settings=convert_export(optimization(),config,load_calibration(cal),1)
            row=settings['targets'][0]['channels'][1];row['target_voltage_v']=1
            settings['targets'][0]['target_voltages'][1]=1
            with self.assertRaisesRegex(ConversionError,'Unused'):preview_settings(settings,config)
            bad=optimization();bad['results'][0]['weights'][0]=100e6
            with self.assertRaisesRegex(ConversionError,'exceeds'):convert_export(bad,config,load_calibration(cal),1)

    def test_window_validator_recovers_generic_profile_currents_and_mapping(self):
        import sys
        sys.path.insert(0,str(ROOT/'src/neuronavigation/invesalius3/plugins'))
        from efield_targeting_area.voltage_validation import load_voltage_targets
        from efield_targeting_area.voltage_export import prepare_voltage_export
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);path=make_profiles(root)
            settings,protected=prepare_voltage_export(optimization(),path)
            recovered=load_voltage_targets(settings)[0]
            self.assertEqual(recovered['currents_a_per_s'],[80e6,50e6])
            self.assertEqual(recovered['polarity_profile'],'test_two_coil')
            self.assertEqual(len(protected),8)
            bad=deepcopy(settings);bad['targets'][0]['channels'][1]['signed_load_voltage_v']=1
            with self.assertRaises(ValueError):load_voltage_targets(bad)
            bad=deepcopy(settings);bad['waveform_id']='wrong'
            with self.assertRaises(ValueError):load_voltage_targets(bad)

    def test_coil_model_hyphens_are_normalized_consistently(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);path=make_profiles(root)
            coil=root/'coil.json';data=json.loads(coil.read_text());data['model_identifier']='test-two-coil';coil.write_text(json.dumps(data))
            config,cal,_=load_configuration(path)
            settings=convert_export(optimization(model='test-two-coil.bin'),config,load_calibration(cal),1)
            self.assertEqual(settings['polarity_profile'],'test_two_coil')
            self.assertEqual(preview_settings(settings,config)['settings_checks'],'passed')

    def test_cli_never_overwrites_any_selected_profile(self):
        from convert_targeting_weights import main as convert
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);path=make_profiles(root)
            export=root/'targeting.json';export.write_text(json.dumps(optimization()))
            device=root/'device.json';before=device.read_bytes()
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(convert([str(export),'--config',str(path),'--scale','1',
                    '--output',str(device),'--overwrite']),2)
            self.assertEqual(device.read_bytes(),before)
