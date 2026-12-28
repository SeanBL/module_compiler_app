from copy import deepcopy
import unittest
import test_image_selections as fixtures
from module_compiler.blocker_navigation import guidance, after_confirmation
from module_compiler.diagnostic_presentation import present_report
from module_compiler.image_selections import read_json,write_json
from urllib.parse import urlsplit


class GuidedTests(unittest.TestCase):
    def setUp(self):
        self.c=fixtures.SelectionTests();self.c.setUp();self.addCleanup(self.c.doCleanups)

    def test_manual_quiz_structural_and_unsupported_blockers_skip_no_errors(self):
        c=self.c;c.build();slot,candidate=c.choose()
        data=read_json(c.root,'diagnostics.json');source=deepcopy(data['diagnostics'][0])
        for index,code in enumerate(['QUIZ_QUESTION_INVALID','STRUCTURAL_UNRECOGNIZED','IMAGE_SLOT_UNSUPPORTED']):
            d=deepcopy(source);d['code']=code;d['original']='manual-'+str(index)
            for o in d['provenance']['origins']:o['block']=10+index
            data['diagnostics'].append(d)
        warning=deepcopy(source);warning['severity']='warning';warning['code']='TEST_WARNING'
        data['diagnostics'].append(warning);data['errors']=4;data['warnings']=1
        write_json(c.root,'diagnostics.json',data)
        response=c.post('confirm',slot=slot,candidate=candidate)
        nav=guidance(data,c.state())
        self.assertEqual(len(nav['targets']),3)
        self.assertTrue(all(t['manual'] for t in nav['targets']))
        self.assertFalse(nav['ready'])
        self.assertEqual(urlsplit(response.location).fragment,nav['targets'][0]['id'])
        html=c.client.get(response.location).get_data(as_text=True)
        self.assertIn('Next unresolved issue',html)
        self.assertNotIn('Ready to recompile.',html)

    def test_wrap_around_earlier_manual_blocker(self):
        c=self.c;c.build();slot,candidate=c.choose()
        data=read_json(c.root,'diagnostics.json');d=deepcopy(data['diagnostics'][0])
        d['code']='QUIZ_QUESTION_INVALID'
        for o in d['provenance']['origins']:o['block']=0
        data['diagnostics'].append(d)
        state=c.state();state['confirmed'][slot]={'candidate_id':candidate}
        nav=guidance(data,state)
        self.assertEqual(after_confirmation(data,state,slot),nav['targets'][0]['id'])

    def test_rejected_action_renders_context_without_confirmation(self):
        c=self.c;c.build();slot,candidate=c.choose();before=c.state()
        response=c.post('confirm',slot=slot,candidate='untrusted')
        self.assertEqual(response.status_code,409)
        self.assertEqual(c.state(),before)
        html=response.get_data(as_text=True)
        self.assertIn('role="alert"',html)
        self.assertIn('data-error-target="image-',html)
        self.assertNotIn('Selected by you',html)

    def test_ineligible_image_origin_cannot_be_skipped_by_another_confirmation(self):
        c=self.c;c.build();slot,candidate=c.choose()
        data=read_json(c.root,'diagnostics.json')
        origin=deepcopy(next(o for o in data['diagnostics'][0]['provenance']['origins'] if o['field']=='image'))
        origin.update(cell_id='another-unselectable-cell',block=99)
        data['diagnostics'][0]['provenance']['origins'].append(origin)
        state=c.state();state['confirmed'][slot]={'candidate_id':candidate}
        nav=guidance(data,state)
        self.assertEqual(len(nav['targets']),1)
        self.assertTrue(nav['targets'][0]['manual'])
        self.assertFalse(nav['ready'])

    def test_ready_layout_keeps_single_primary_recompile_and_collapsed_report(self):
        c=self.c;c.build();slot,candidate=c.choose();c.post('confirm',slot=slot,candidate=candidate)
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertEqual(html.count('>Recompile Module</button>'),1)
        self.assertIn('id="recompile-module" type="submit" class="primary-btn"',html)
        self.assertEqual(html.count('>Download Annotated Word Document</a>'),1)
        self.assertNotIn('Preview Diagnostic Copy',html)
        self.assertIn('<details class="technical-report"><summary>Technical report</summary>',html)
        self.assertNotIn('data-next-unresolved',html)

    def test_configuration_blocker_does_not_claim_word_or_recompile_readiness(self):
        c=self.c;c.build();slot,candidate=c.choose()
        c.post('confirm',slot=slot,candidate=candidate)
        data=read_json(c.root,'diagnostics.json')
        data['diagnostics'].append(dict(code='SHARED_SETTINGS_UNREADABLE',severity='error',
            category='configuration',explanation='Invalid configuration',provenance={}))
        data['errors']+=1
        write_json(c.root,'diagnostics.json',data)
        before=c.state()
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertIn('Resolve the remaining blockers',html)
        self.assertNotIn('Correct the remaining document',html)
        self.assertNotIn('Correct the document errors first.',html)
        self.assertNotIn('Ready to recompile.',html)
        self.assertEqual(c.state(),before)
        self.assertFalse(guidance(data,before)['ready'])

    def test_shared_addition_refresh_preserves_unchanged_and_rejects_changed_confirmation(self):
        from PIL import Image
        from compiler_bridge import run_compiler_pipeline
        from module_compiler.diagnostics import CompilationBlocked
        c=self.c;c.fixture.source()
        shared=c.f.root/'shared';shared.mkdir()
        Image.new('RGB',(4,4),(235,0,0)).save(shared/'available.png')
        (c.f.assets/'picture.png').unlink()
        with self.assertRaises(CompilationBlocked):
            run_compiler_pipeline(c.f.docx,c.f.builds,build_id='origin',assets_dir=c.f.assets,
                                  resources_dir=c.f.resources,shared_assets_dir=shared)
        c.root=c.f.builds/'origin'
        slot,candidate=c.choose();c.post('confirm',slot=slot,candidate=candidate)
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertIn('add it there and use Refresh suggestions without another module upload',html)
        Image.new('RGB',(4,4),'blue').save(shared/'added.png')
        response=c.post('refresh')
        child=c.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        state=read_json(child,'image_selections.json')
        self.assertEqual(len(state['confirmed']),1)
        self.assertIn('Selected by you',c.client.get(response.location).get_data(as_text=True))
        Image.new('RGB',(4,4),(230,0,0)).save(shared/'available.png')
        response=c.client.post('/corrections/'+child.name+'/refresh',
            data=dict(csrf=state['csrf'],revision=state['revision']))
        changed=c.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        self.assertFalse(read_json(changed,'image_selections.json')['confirmed'])
        self.assertFalse(guidance(read_json(changed,'diagnostics.json'),
                                  read_json(changed,'image_selections.json'))['ready'])


if __name__=='__main__':unittest.main()
