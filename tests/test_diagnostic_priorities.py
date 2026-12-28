"""Presentation priorities use verified controls, without altering report evidence."""
from copy import deepcopy
from html.parser import HTMLParser
import unittest

import app
from module_compiler.blocker_navigation import guidance, after_confirmation
from module_compiler.diagnostic_presentation import present_report
from module_compiler.library_settings import LibrarySettings
from module_compiler.selection_presentation import navigation_target


def diagnostic(code, block, category='source document', severity='error'):
    return dict(code=code, severity=severity, category=category,
                explanation='Original evidence', correction='Original correction', original=str(block),
                provenance=dict(header='Header: Repeated', origins=[dict(block=block,
                    field='image', cell_id='cell-' + str(block))]))


def offer(d):
    origin = d['provenance']['origins'][0]
    return dict(cell_id=origin['cell_id'], origin=origin, reference=d['original'],
                diagnostic=d['original'], owner=dict(source_slide_id='slide-' + d['original']),
                candidates={'candidate': {'filename': 'picture.png'}})


def report(diagnostics):
    return dict(diagnostics=diagnostics, errors=sum(d['severity'] == 'error' for d in diagnostics),
                warnings=sum(d['severity'] != 'error' for d in diagnostics))


class Groups(HTMLParser):
    def __init__(self, html):
        super().__init__(); self.groups=[]; self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        if tag == 'details' and attrs.get('class') == 'diagnostic-group':
            self.groups.append(attrs)


class PriorityTests(unittest.TestCase):
    def render(self, data, state=None, enabled=False, error=None):
        with app.app.test_request_context('/'):
            return app.render_template('index.html', diagnostic_report=data, build_id='priority-test',
                library_settings=LibrarySettings(enabled=enabled), library_error=error,
                selection_review=lambda _: state,
                blocker_guidance=lambda _: guidance(data), annotated_available=False)

    def test_capabilities_categories_and_stable_source_order(self):
        images=[diagnostic('ASSET_NOT_FOUND', n, 'asset') for n in (5, 1, 3)]
        state=dict(document_hash='hash', offers={d['original']: offer(d) for d in images}, confirmed={})
        manual=[diagnostic('QUIZ_ANSWER_INVALID', 90), diagnostic('STRUCTURAL_UNRECOGNIZED', 80),
                diagnostic('IMAGE_SLOT_UNSUPPORTED', 70), diagnostic('IMAGE_CELL_COMPETING', 60),
                diagnostic('ASSET_NOT_FOUND', 0, 'asset'), diagnostic('COMPILER_FAILURE', 2, 'file processing'),
                diagnostic('SHARED_SETTINGS_UNREADABLE', 4, 'configuration'),
                diagnostic('ASSET_PROCESSING_FAILED', 6, 'asset'),
                diagnostic('IMAGE_REFERENCE_MISSING', 7),
                diagnostic('TEST_WARNING', -1, severity='warning')]
        data=report(images + manual); before=deepcopy((data,state))
        view=present_report(data, correction_state=state)
        self.assertEqual([g['priority'] for g in view['groups']], [0,1,2,3])
        self.assertEqual([[i['diagnostic']['original'] for i in g['items']] for g in view['groups']],
                         [['60','70','80','90'], ['0','2','4','6','7'], ['1','3','5'], ['-1']])
        self.assertTrue(view['word_first'])
        self.assertEqual((data,state),before)
        # Suggestions alone are not controls; removing an offer changes only presentation.
        state['offers'].pop('3')
        self.assertEqual(next(i['priority'] for i in present_report(data, correction_state=state)['items']
                              if i['diagnostic'] == images[2]), 1)
        # A future verified control can work without current visual suggestions.
        missing=manual[-2];state['offers']['7']=offer(missing)
        self.assertEqual(next(i['priority'] for i in present_report(data, correction_state=state)['items']
                              if i['diagnostic'] == missing), 2)

    def test_guidance_priorities_pending_confirmations_and_wraparound(self):
        images=[diagnostic('ASSET_NOT_FOUND', n, 'asset') for n in (1,2)]
        word=diagnostic('QUIZ_QUESTION_INVALID', 90)
        asset=diagnostic('ASSET_NOT_FOUND', 80, 'asset')
        data=report(images+[asset,word,diagnostic('TEST_WARNING',0,severity='warning')])
        state=dict(document_hash='hash', offers={d['original']: offer(d) for d in images}, confirmed={})
        nav=guidance(data,state)
        self.assertEqual([t['priority'] for t in nav['targets']], [0,1,2,2])
        self.assertFalse(nav['ready'])
        ids=[t['id'] for t in nav['targets']]
        state['confirmed']['1']={'candidate_id':'candidate'}
        self.assertEqual(after_confirmation(data,state,'1'),navigation_target(state,'2'))
        state['confirmed']['2']={'candidate_id':'candidate'}
        self.assertEqual(after_confirmation(data,state,'2'),ids[0])
        self.assertEqual([t['priority'] for t in guidance(data,state)['targets']],[0,1])
        self.assertFalse(guidance(data,state)['ready'])
        self.assertEqual(guidance(report(images),state)['first'],'recompile-module')
        self.assertFalse(guidance(report([]))['ready'])

    def test_asset_workflows_and_word_first_relevance(self):
        d=diagnostic('ASSET_NOT_FOUND',1,'asset');data=report([d])
        for enabled,error in [(False,None),(True,None),(True,'Unavailable')]:
            html=self.render(data, enabled=enabled, error=error)
            self.assertIn('<details class="asset-workflow"><summary>Asset correction help</summary>',html)
            self.assertNotIn('<details class="asset-workflow" open',html)
            self.assertNotIn('The original Word document remains unchanged.',html)
            self.assertNotIn('Refresh suggestions if the available assets have changed.',html)
            self.assertIn('recreate the ZIP and upload it again',html)
            self.assertIn('Ordinary new uploads do not automatically inherit pending confirmations',html)
            self.assertIn('do not establish that the correct asset is absent',html)
            self.assertEqual('asset belongs in the enabled shared library' in html, enabled and not error)
            self.assertEqual('shared library is disabled' in html,not enabled)
            self.assertEqual('shared library is unavailable' in html,bool(error))
            self.assertNotIn('Correct the document errors first.',html)
        self.assertNotIn('Correct the document errors first.',self.render(report([diagnostic('QUIZ_ANSWER_INVALID',2)])))
        self.assertNotIn('asset-workflow',self.render(report([])))

    def test_only_populated_groups_with_blockers_expanded_before_warnings(self):
        data=report([diagnostic('TEST_WARNING',0,severity='warning'),
                     diagnostic('COMPILER_FAILURE',1,'file processing'),
                     diagnostic('QUIZ_ANSWER_INVALID',2)])
        html=self.render(data)
        groups=Groups(html).groups
        self.assertEqual([g['id'] for g in groups],
                         ['diagnostic-group-0','diagnostic-group-1','diagnostic-group-3'])
        self.assertEqual(['open' in g for g in groups],[True,False,False])
        self.assertEqual(html.count('<span>(1)</span>'),3)
        self.assertNotIn('diagnostic-group-2',html)
        self.assertLess(html.index('Correct document errors in Word'),html.index('Resolve asset and processing blockers'))
        self.assertLess(html.index('Resolve asset and processing blockers'),html.index('Review warnings'))


if __name__ == '__main__':
    unittest.main()
