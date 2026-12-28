from urllib.parse import urlsplit
from copy import deepcopy
from html.parser import HTMLParser
import unittest
from docx import Document
import test_image_selections as fixtures
from module_compiler.selection_presentation import navigation_target
from module_compiler.image_selections import read_json, write_json
from module_compiler.diagnostic_presentation import present_report
from module_compiler.blocker_navigation import guidance


class IDs(HTMLParser):
    def __init__(self, html):
        super().__init__();self.ids=[];self.feed(html)
    def handle_starttag(self,tag,attrs):
        value=dict(attrs).get('id')
        if value:self.ids.append(value)


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.c=fixtures.SelectionTests();self.c.setUp()
        self.addCleanup(self.c.doCleanups)

    def test_confirm_remove_change_and_recompile_targets(self):
        c=self.c;c.build();slot,candidate=c.choose()
        target=navigation_target(c.state(),slot)
        response=c.post('confirm',slot=slot,candidate=candidate)
        self.assertEqual(urlsplit(response.location).fragment,'recompile-module')
        html=c.client.get(response.location).get_data(as_text=True)
        self.assertIn('id="'+target+'"',html)
        self.assertIn('/corrections/origin#'+target,html)
        self.assertIn('data-build-id="origin"',html)
        self.assertIn('diagnostic_navigation.js',html)
        response=c.post('remove',slot=slot)
        self.assertEqual(urlsplit(response.location).fragment,target)
        before=c.state()
        self.assertEqual(c.post('confirm',slot=slot,candidate='bad').status_code,409)
        self.assertEqual(before,c.state())
        c.post('confirm',slot=slot,candidate=candidate)
        self.assertFalse(urlsplit(c.post('recompile').location).fragment)

    def test_refresh_maps_source_identity_not_random_offer_id(self):
        c=self.c;c.build();slot,_=c.choose()
        target=navigation_target(c.state(),slot)
        response=c.post('refresh',navigation=target)
        self.assertEqual(urlsplit(response.location).fragment,target)
        child=c.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        state=read_json(child,'image_selections.json')
        self.assertNotIn(slot,state['offers'])
        self.assertIn(target,[navigation_target(state,s) for s in state['offers']])

    def test_fifty_repeated_headers_and_sequential_corrections(self):
        c=self.c
        # 50 tiny source tables share one media blob; no large binary fixtures.
        c.fixture.source()
        doc=Document(c.f.docx)
        table=deepcopy(doc.tables[0]._tbl)
        for n in range(49):doc._element.body.insert(1,deepcopy(table))
        from docx.oxml.ns import qn
        for n, table in enumerate(doc.tables):
            for node in table.cell(2,1)._tc.iter(qn('w:t')):
                if node.text=='typo.png':node.text='typo-'+str(n)+'.png'
        doc.save(c.f.docx)
        from PIL import Image
        from module_compiler.diagnostics import CompilationBlocked
        Image.new('RGB',(4,4),(235,0,0)).save(c.f.assets/'picture.png')
        with self.assertRaises(CompilationBlocked):c.f.run_build('origin')
        c.root=c.f.builds/'origin'
        state=c.state();self.assertEqual(len(state['offers']),50)
        self.assertEqual(read_json(c.root,'diagnostics.json')['errors'],50)
        data=read_json(c.root,'diagnostics.json')
        blocker=deepcopy(data['diagnostics'][0])
        blocker.update(code='STRUCTURAL_UNRECOGNIZED', category='source document', original='invalid header')
        for origin in blocker['provenance']['origins']:origin['block']=999
        data['diagnostics'].append(blocker);data['errors']+=1
        write_json(c.root,'diagnostics.json',data)
        before=deepcopy(data)
        view=present_report(data,correction_state=state)
        self.assertEqual([len(g['items']) for g in view['groups']],[1,50])
        self.assertTrue(view['word_first'])
        self.assertEqual(guidance(data,state)['first'],view['items'][0]['navigation_id'])
        targets={s:navigation_target(state,s) for s in state['offers']}
        self.assertEqual(len(set(targets.values())),50)
        ordered=sorted(state['offers'],key=lambda s:state['offers'][s]['origin']['block'])
        for index,slot in enumerate(ordered[:5]):
            candidate=next(iter(state['offers'][slot]['candidates']))
            response=c.post('confirm',slot=slot,candidate=candidate)
            self.assertEqual(urlsplit(response.location).fragment,targets[ordered[index+1]])
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertIn('Correct the document errors first.',html)
        self.assertLess(html.index('Unrecognized structural label'),html.index('Use this image'))
        self.assertIn('id="diagnostic-group-0" class="diagnostic-group" open',html)
        self.assertIn('id="diagnostic-group-2" class="diagnostic-group" >',html)
        self.assertIn('Review image corrections</strong> <span>(50)</span>',html)
        import json,re
        serialized=json.loads(re.search(r'id="blocker-navigation">(.*?)</script>',html).group(1))
        expected=[target['id'] for target in guidance(data,c.state())['targets']]
        self.assertEqual(serialized,expected)
        self.assertEqual(len(serialized),46)  # One manual + 45 images, including closed cards.
        self.assertFalse(set(targets[s] for s in ordered[:5]) & set(serialized))
        self.assertEqual(len(c.state()['confirmed']),5)
        self.assertEqual(read_json(c.root,'diagnostics.json'),before)
        self.assertNotIn('Ready to recompile.',html)
        ids=IDs(html).ids
        self.assertEqual(len(ids),len(set(ids)))
        self.assertTrue(set(targets.values()).issubset(ids))


if __name__=='__main__':unittest.main()
