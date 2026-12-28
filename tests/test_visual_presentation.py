"""View wording changes must not mutate recovery evidence or compiler policy."""
from copy import deepcopy
import json
import unittest
import test_build_isolation
from module_compiler.diagnostic_presentation import present_report, comment_text


class VisualPresentationTests(unittest.TestCase):
    def data(self, code='ASSET_NOT_FOUND', retrieved=False):
        return dict(diagnostics=[dict(code=code, severity='warning' if code == 'IMAGE_EXACT_RECOVERED' else 'error',
                    category='asset', explanation='Original technical explanation', original='typo.png',
                    correction='Replace the original Word image reference with picture.png and rebuild.', provenance={})],
                    visual_evidence={'typo.png': dict(retrieved=retrieved, thumbnail='a'*64,
                        classification='Exact image match — manual correction required',
                        candidates=[dict(filename='picture.png', source='uploaded', relative_path='picture.png',
                                         label='Exact image match — manual correction required', preview='b'*64)],
                        additional=0, limitations=['A single verified source association and runtime image target is not established.'])})

    def test_recovered_and_unrecovered_wording_and_evidence_preservation(self):
        for code, retrieved, recovered in [('IMAGE_EXACT_RECOVERED', True, True),
                                            ('IMAGE_EXACT_RECOVERED', False, False), ('ASSET_NOT_FOUND', True, False)]:
            data = self.data(code, retrieved)
            original = deepcopy(data)
            item = present_report(data)['items'][0]
            self.assertEqual(item['visual']['recovered'], recovered)
            self.assertEqual('manual correction required' in item['visual']['candidates'][0]['label'], not recovered)
            self.assertEqual(data, original)
            self.assertIn('runtime image target', item['technical'])
            self.assertIsNone(item['excerpt'])

    def test_missing_plain_language_and_visible_limitations(self):
        item = present_report(self.data('IMAGE_REFERENCE_MISSING'))['items'][0]
        self.assertEqual(item['problem'], 'This image has a thumbnail but no filename.')
        self.assertIn('original Word image cell', item['correction'])
        self.assertIn('needs clarification', ' '.join(item['visual']['notices']))

    def test_rendered_fallback_enabled_disabled_escaping_and_success(self):
        import app
        from module_compiler.library_settings import LibrarySettings
        for enabled in (False, True):
            for recovered in (False, True):
                data = self.data('IMAGE_EXACT_RECOVERED' if recovered else 'ASSET_NOT_FOUND', recovered)
                data['visual_evidence']['typo.png']['candidates'][0]['filename'] = '<script>bad</script>.png'
                with app.app.test_request_context():
                    html = app.render_template('index.html', diagnostic_report=data, build_id='test',
                        library_settings=LibrarySettings(enabled=enabled), build_failed=not recovered, build_success=recovered)
                self.assertNotIn('<script>bad</script>', html)
                self.assertIn('&lt;script&gt;', html)
                self.assertEqual('asset belongs in the enabled shared library' in html, enabled and not recovered)
                self.assertEqual('do not establish that the correct asset is absent' in html, not recovered)
                self.assertEqual('Image recovered successfully.' in html, recovered)
                self.assertIn('/visual-preview/test/', html)
                from test_diagnostic_presentation import Page
                visible = ' '.join(Page(html).default_text)
                self.assertEqual('manual correction required' in visible, not recovered)
                self.assertEqual(visible.count('How to fix:'), 0 if recovered else 1)

    def test_success_word_comment_recommends_future_correction(self):
        text = comment_text(self.data('IMAGE_EXACT_RECOVERED', True)['diagnostics'][0])
        self.assertIn('future compilations', text)
        self.assertNotIn('manual correction required', text)


if __name__ == '__main__':
    unittest.main()
