"""Actual attempt records, immutable applied views and one comparison per slot."""
import unittest
from html.parser import HTMLParser
import test_image_selections as fixtures
from module_compiler.selection_presentation import selection_view


class Images(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.alts=[]
        self.feed(html)
    def handle_starttag(self, tag, attrs):
        if tag=='img': self.alts.append(dict(attrs).get('alt',''))


class SelectionPresentationTests(unittest.TestCase):
    def setUp(self):
        self.case=fixtures.SelectionTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def test_single_comparison_pending_counts_and_selected_card(self):
        c=self.case;c.build()
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertEqual(Images(html).alts.count('Original Word thumbnail'),1)
        self.assertEqual(sum(a.startswith('Suggested image') for a in Images(html).alts),1)
        self.assertIn('Use this image',html)
        self.assertIn('Compare the images and select the correct asset',html)
        slot,candidate=c.choose();c.post('confirm',slot=slot,candidate=candidate)
        view=selection_view(c.root,lambda identifier:c.f.builds/identifier)
        self.assertEqual((view['count'],view['remaining'],view['other']),(1,0,0))
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertIn('1 image selection confirmed',html)
        self.assertIn('0 remaining image issues',html)
        self.assertIn('Ready to recompile.',html)
        self.assertIn('Selected by you',html)
        self.assertIn('candidate-selected',html)

    def test_success_immutable_after_source_removal(self):
        c=self.case;c.build();slot,candidate=c.choose()
        c.post('confirm',slot=slot,candidate=candidate)
        response=c.post('recompile');target=c.f.builds/response.location.rsplit('/',1)[-1]
        first=selection_view(target,lambda identifier:c.f.builds/identifier)
        c.post('remove',slot=slot)
        self.assertEqual(first,selection_view(target,lambda identifier:c.f.builds/identifier))
        html=c.client.get(response.location).get_data(as_text=True)
        self.assertIn('Image corrections applied.',html)
        self.assertIn('picture.png',html)
        self.assertNotIn('Ready to recompile',html)
        self.assertNotIn('Recompile Module',html)
        self.assertNotIn('Refresh suggestions',html)
        self.assertIn('Download ZIP',html)

    def test_failed_child_and_independent_error(self):
        c=self.case;c.build(independent=True);slot,candidate=c.choose()
        c.post('confirm',slot=slot,candidate=candidate)
        response=c.post('recompile')
        html=c.client.get(response.location).get_data(as_text=True)
        self.assertIn('Confirmations are retained for another attempt',html)
        self.assertIn('1 remaining image issue',html)
        self.assertNotIn('Image corrections applied.',html)
        self.assertIn('Recompile Module',html)

    def test_multiple_locations_get_independent_comparisons(self):
        c=self.case;c.build(duplicate=True)
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertEqual(Images(html).alts.count('Original Word thumbnail'),2)
        for slot in c.state()['offers']:
            self.assertIn('slot-'+slot,html)

    def test_other_blocking_errors_and_action_styles(self):
        c=self.case;c.build();slot,candidate=c.choose()
        c.post('confirm',slot=slot,candidate=candidate)
        from module_compiler.image_selections import read_json,write_json
        report=read_json(c.root,'diagnostics.json')
        report['diagnostics'].append(dict(code='QUIZ_QUESTION_INVALID',severity='error',category='source document',
            explanation='Invalid quiz answer',original=None,provenance={},correction='Correct the quiz.'))
        report['errors']+=1
        write_json(c.root,'diagnostics.json',report)
        view=selection_view(c.root,lambda identifier:c.f.builds/identifier)
        self.assertFalse(view['ready'])
        self.assertEqual(view['other'],1)
        html=c.client.get('/corrections/origin').get_data(as_text=True)
        self.assertIn('1 other blocking error',html)
        self.assertNotIn('Ready to recompile.',html)
        self.assertIn('class="primary-btn">Recompile Module',html)
        self.assertIn('class="secondary-btn">Refresh suggestions',html)
        self.assertIn('secondary-btn removal-btn',html)


if __name__=='__main__': unittest.main()
