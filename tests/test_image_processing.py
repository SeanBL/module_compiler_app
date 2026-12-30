"""Image regressions through real owned compilation and ZIP publication."""
import io
import json
import unittest
import zipfile
from unittest.mock import patch

from PIL import Image, ImageChops, ImageOps, ImageStat, ImageDraw
import test_build_isolation as isolation


class ImagePublicationTests(unittest.TestCase):
    def setUp(self):
        self.f = isolation.BuildIsolationTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def build(self, name='image'):
        return self.f.run_build(name)

    def report(self, name='image'):
        return json.loads((self.f.builds/name/'diagnostics.json').read_text(encoding='utf-8'))

    def test_all_exif_orientations_in_published_assets_preserve_sources(self):
        image = Image.new('RGB', (80, 48), 'red')
        image.paste('blue', (0, 0, 40, 24)); image.paste('green', (40, 24, 80, 48))
        source = self.f.assets/'oriented.jpg'
        self.f.document(image='oriented.jpg')
        for orientation in range(1, 9):
            with self.subTest(orientation=orientation):
                exif = Image.Exif(); exif[274] = orientation
                image.save(source, quality=95, exif=exif)
                original = source.read_bytes()
                result = self.build('orientation-'+str(orientation))
                with Image.open(source) as src, Image.open(result['output_dir']/'assets/oriented.webp') as actual:
                    with ImageOps.exif_transpose(src) as expected:
                        self.assertEqual(actual.size, expected.size)
                        diff = ImageChops.difference(actual.convert('RGB'), expected.convert('RGB'))
                        self.assertLess(max(ImageStat.Stat(diff).mean), 12)
                    self.assertNotIn(274, actual.getexif())
                self.assertEqual(source.read_bytes(), original)
        image.close()

    def test_unoriented_static_settings_dimensions_and_white_alpha_unchanged(self):
        for mode, color in [('RGB', 'blue'), ('RGBA', (255, 0, 0, 90))]:
            with self.subTest(mode=mode):
                src = self.f.assets/'static.png'; image = Image.new(mode, (53, 29), color)
                image.save(src); original = src.read_bytes(); self.f.document(image='static.png')
                result = self.build(mode)
                if mode == 'RGBA':
                    white = Image.new('RGBA', image.size, 'white')
                    expected = Image.alpha_composite(white, image).convert('RGB'); white.close()
                else: expected = image.convert('RGB')
                buffer = io.BytesIO(); expected.save(buffer, 'WEBP', quality=80, method=6)
                output = result['output_dir']/'assets/static.webp'
                self.assertEqual(output.read_bytes(), buffer.getvalue())
                with Image.open(output) as actual: self.assertEqual(actual.size, (53, 29))
                self.assertEqual(src.read_bytes(), original)
                expected.close(); image.close()

    def test_valid_webp_copied_without_reencoding_including_alpha(self):
        src = self.f.assets/'original.webp'
        Image.new('RGBA', (31, 57), (60, 30, 220, 95)).save(src, 'WEBP', lossless=True)
        original = src.read_bytes(); self.f.document(image=src.name)
        for name in ['first', 'repeat']:
            result = self.build(name)
            self.assertEqual((result['output_dir']/'assets/original.webp').read_bytes(), original)
        self.assertEqual(src.read_bytes(), original)

    def test_invalid_truncated_and_mislabeled_webp_blocks_with_source_diagnostics(self):
        valid = io.BytesIO(); Image.new('RGB', (40, 30), 'green').save(valid, 'WEBP')
        png = io.BytesIO(); Image.new('RGB', (40, 30)).save(png, 'PNG')
        for number, payload in enumerate([b'not an image', valid.getvalue()[:-12], png.getvalue()]):
            src = self.f.assets/'broken.webp'; src.write_bytes(payload); self.f.document(image=src.name)
            name = 'broken-'+str(number)
            with self.assertRaises(Exception): self.build(name)
            diagnostic = next(d for d in self.report(name)['diagnostics'] if d['code']=='ASSET_PROCESSING_FAILED')
            self.assertEqual(diagnostic['original'], 'broken.webp')
            self.assertTrue(diagnostic['provenance']['origins'])
            self.assertFalse((self.f.builds/name/'module_output.zip').exists())
            self.assertEqual(src.read_bytes(), payload)

    def test_safe_svg_features_preserved_byte_for_byte(self):
        payload = b'''<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 200 200">
        <style>.line { fill: url(#gradient); stroke: rgb(20,30,40); }</style>
        <defs><linearGradient id="gradient"><stop offset="0" stop-color="red"/><stop offset="1" stop-color="blue"/></linearGradient>
        <path id="shape" d="M0 0 L100 100"/></defs><use xlink:href="#shape" class="line"/>
        <text x="5" y="30">Educational label</text></svg>'''
        src = self.f.assets/'safe.svg'; src.write_bytes(payload); self.f.document(image=src.name)
        result = self.build()
        self.assertEqual((result['output_dir']/'assets/safe.svg').read_bytes(), payload)
        self.assertEqual(src.read_bytes(), payload)

    def test_malformed_active_external_and_unsupported_svg_block(self):
        samples = [b'<svg', b'<html/>', b'<svg/>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><use href="https://example.invalid/x.svg#id"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><path fill="url(https://example.invalid/x)"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><style>@import "https://example.invalid/x";</style></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject/></svg>',
            b'<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///not-readable">]><svg xmlns="http://www.w3.org/2000/svg">&x;</svg>',
            b'<?xml-stylesheet href="https://example.invalid/x"?><svg xmlns="http://www.w3.org/2000/svg"/>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><g id="a"><use href="#a"/></g></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><path style="fill: u\\72l(https://example.invalid/x)"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg" xml:base="https://example.invalid/"><use href="#a"/><path id="a"/></svg>']
        for index, payload in enumerate(samples):
            with self.subTest(index=index):
                src = self.f.assets/'unsafe.svg'; src.write_bytes(payload); self.f.document(image=src.name)
                name = 'svg-'+str(index)
                with self.assertRaises(Exception): self.build(name)
                diagnostic = next(d for d in self.report(name)['diagnostics'] if d['code']=='SVG_UNSAFE')
                self.assertEqual(diagnostic['original'], src.name)
                self.assertTrue(diagnostic['provenance']['origins'])
                self.assertFalse((self.f.builds/name/'module_output.zip').exists())
                self.assertEqual(src.read_bytes(), payload)

    def animation(self, suffix, loop=0, duration=None, poster=False, gif_disposal=2):
        frames = []
        for index, color in enumerate(['red', 'green', 'blue']):
            frame = Image.new('RGBA', (48, 32), (0, 0, 0, 0))
            ImageDraw.Draw(frame).rectangle((index*12, 5, index*12+10, 25), fill=color)
            frames.append(frame)
        src = self.f.assets/('movie'+suffix)
        options = dict(save_all=True, append_images=frames[1:], duration=duration or [40, 80, 120])
        if loop is not None: options['loop'] = loop
        if suffix == '.gif': options.update(disposal=gif_disposal, optimize=False)
        if suffix == '.png': options.update(disposal=[0, 1, 2], blend=[0, 1, 1], default_image=poster)
        frames[0].save(src, **options)
        for frame in frames: frame.close()
        self.f.document(image=src.name)
        return src

    def compare_animation(self, source, output, loop):
        with Image.open(source) as expected, Image.open(output) as actual:
            self.assertEqual(actual.n_frames, expected.n_frames)
            self.assertEqual(actual.info.get('loop'), loop)
            for index in range(expected.n_frames):
                expected.seek(index); expected.load(); actual.seek(index); actual.load()
                self.assertEqual(actual.info['duration'], expected.info['duration'])
                self.assertEqual(actual.size, expected.size)
                a = actual.convert('RGBA'); e = expected.convert('RGBA')
                self.assertEqual(a.getchannel('A').tobytes(), e.getchannel('A').tobytes())
                white = Image.new('RGBA', a.size, 'white')
                a_rgb = Image.alpha_composite(white, a).convert('RGB')
                e_rgb = Image.alpha_composite(white, e).convert('RGB')
                self.assertLess(max(ImageStat.Stat(ImageChops.difference(a_rgb, e_rgb)).mean), 8)
                a.close(); e.close(); white.close(); a_rgb.close(); e_rgb.close()

    def test_gif_frames_order_transparency_timing_and_loop_semantics(self):
        for loop, cycles in [(None, 1), (0, 0), (2, 3)]:
            with self.subTest(loop=loop):
                src = self.animation('.gif', loop=loop); original = src.read_bytes()
                result = self.build('gif-'+str(loop))
                self.compare_animation(src, result['output_dir']/'assets/movie.webp', cycles)
                self.assertEqual(src.read_bytes(), original)

    def test_apng_disposal_blend_frames_and_loop_preserved(self):
        src = self.animation('.png', loop=2); original = src.read_bytes()
        result = self.build()
        self.compare_animation(src, result['output_dir']/'assets/movie.webp', 2)
        self.assertEqual(src.read_bytes(), original)

    def test_gif_keep_and_restore_previous_disposal(self):
        for disposal in [1, 3]:
            with self.subTest(disposal=disposal):
                src = self.animation('.gif', gif_disposal=disposal)
                result = self.build('disposal-'+str(disposal))
                self.compare_animation(src, result['output_dir']/'assets/movie.webp', 0)

    def test_apng_semitransparent_overlapping_frame_composition(self):
        frames = []
        for index, color in enumerate([(255,0,0,130),(0,255,0,90),(0,0,255,180)]):
            frame = Image.new('RGBA', (40,32), (0,0,0,0))
            ImageDraw.Draw(frame).rectangle((index*5, 2, index*5+20, 25), fill=color)
            frames.append(frame)
        src = self.f.assets/'blend.png'
        frames[0].save(src, 'PNG', save_all=True, append_images=frames[1:], duration=[40,60,80],
                       loop=1, disposal=[0,0,2], blend=[0,1,1])
        for frame in frames: frame.close()
        self.f.document(image=src.name); result = self.build()
        self.compare_animation(src, result['output_dir']/'assets/blend.webp', 1)

    def test_existing_animated_webp_copied_exactly(self):
        src = self.animation('.webp', loop=3); original = src.read_bytes()
        result = self.build()
        output = result['output_dir']/'assets/movie.webp'
        self.assertEqual(output.read_bytes(), original)
        self.compare_animation(src, output, 3)

    def test_unsupported_animation_timing_poster_and_budgets_block(self):
        from module_compiler import image_policy as policy
        samples = [('fast', '.gif', [10, 80, 120], False, None, None, 'IMAGE_ANIMATION_UNSUPPORTED'),
                   ('fraction', '.png', [33.5, 80, 120], False, None, None, 'IMAGE_ANIMATION_UNSUPPORTED'),
                   ('poster', '.png', [40, 80, 120], True, None, None, 'IMAGE_ANIMATION_UNSUPPORTED'),
                   ('frames', '.gif', None, False, 'MAX_ANIMATION_FRAMES', 2, 'IMAGE_ANIMATION_LIMIT'),
                   ('pixels', '.png', None, False, 'MAX_ANIMATION_PIXELS', 48*32*2, 'IMAGE_ANIMATION_LIMIT'),
                   ('duration', '.webp', None, False, 'MAX_ANIMATION_DURATION_MS', 200, 'IMAGE_ANIMATION_LIMIT')]
        for name, suffix, duration, poster, setting, value, code in samples:
            with self.subTest(name=name):
                src = self.animation(suffix, duration=duration, poster=poster)
                original = src.read_bytes()
                with patch.object(policy, setting or 'MAX_ANIMATION_FRAMES', value if setting else policy.MAX_ANIMATION_FRAMES):
                    with self.assertRaises(Exception): self.build(name)
                diagnostic = next(d for d in self.report(name)['diagnostics'] if d['code']==code)
                self.assertEqual(diagnostic['original'], src.name)
                self.assertFalse((self.f.builds/name/'module_output.zip').exists())
                self.assertEqual(src.read_bytes(), original)

    def test_encoded_animation_metadata_is_verified_before_publication(self):
        src = self.animation('.gif'); original_save = Image.Image.save
        def changed_duration(image, fp, format=None, **params):
            if format == 'WEBP' and params.get('save_all'):
                params['duration'] = [v+10 for v in params['duration']]
            return original_save(image, fp, format, **params)
        with patch.object(Image.Image, 'save', changed_duration):
            with self.assertRaises(Exception): self.build()
        self.assertIn('IMAGE_ANIMATION_UNSUPPORTED', [d['code'] for d in self.report()['diagnostics']])
        self.assertFalse((self.f.builds/'image/module_output.zip').exists())

    def test_source_byte_pixel_edge_and_decoder_limits_block_before_publication(self):
        from module_compiler import image_policy as policy
        src = self.f.assets/'bounded.png'
        Image.new('RGB', (41, 23), 'blue').save(src); original = src.read_bytes()
        self.f.document(image=src.name)
        for setting, limit in [('MAX_SOURCE_BYTES', len(original)-1),
                               ('MAX_SOURCE_PIXELS', 41*23-1), ('MAX_SOURCE_EDGE', 40)]:
            with self.subTest(setting=setting), patch.object(policy, setting, limit):
                with self.assertRaises(Exception): self.build(setting)
                self.assertIn('IMAGE_INPUT_LIMIT', [d['code'] for d in self.report(setting)['diagnostics']])
                self.assertFalse((self.f.builds/setting/'module_output.zip').exists())
        for kind in [Image.DecompressionBombWarning, Image.DecompressionBombError]:
            with patch('module_compiler.image_validation.Image.open', side_effect=kind('private decoder details')):
                with self.assertRaises(Exception): self.build(kind.__name__)
            report = self.report(kind.__name__)
            self.assertIn('IMAGE_INPUT_LIMIT', [d['code'] for d in report['diagnostics']])
            self.assertNotIn('private decoder details', json.dumps(report))
        self.assertEqual(src.read_bytes(), original)
        with patch.object(policy, 'MAX_SOURCE_BYTES', len(original)), \
                patch.object(policy, 'MAX_SOURCE_PIXELS', 41*23), patch.object(policy, 'MAX_SOURCE_EDGE', 41):
            result = self.build('at-boundary')
            with Image.open(result['output_dir']/'assets/bounded.webp') as image:
                self.assertEqual(image.size, (41, 23))

    def test_file_size_is_checked_before_image_open_and_pixel_limit_before_load(self):
        from module_compiler import image_policy as policy
        from module_compiler.image_validation import validate_raster
        src = self.f.assets/'picture.png'
        with patch.object(policy, 'MAX_SOURCE_BYTES', 1), \
                patch('module_compiler.image_validation.Image.open', side_effect=AssertionError('must not open')):
            with self.assertRaises(policy.ImageProcessingError) as caught: validate_raster(src)
            self.assertEqual(caught.exception.code, 'IMAGE_INPUT_LIMIT')
        with patch.object(policy, 'MAX_SOURCE_PIXELS', 1), \
                patch('PIL.ImageFile.ImageFile.load', side_effect=AssertionError('must not decode')):
            with self.assertRaises(policy.ImageProcessingError) as caught: validate_raster(src)
            self.assertEqual(caught.exception.code, 'IMAGE_INPUT_LIMIT')

    def test_resource_images_cannot_bypass_validation_and_valid_bytes_stay_original(self):
        src = self.f.resources/'resource.webp'
        Image.new('RGBA', (31, 19), (10, 30, 50, 80)).save(src, 'WEBP', lossless=True)
        original = src.read_bytes(); result = self.build('resource-good')
        self.assertEqual((result['output_dir']/'assets/resources/resource.webp').read_bytes(), original)
        for number, (name, payload, code) in enumerate([
                ('resource.webp', b'broken', 'ASSET_PROCESSING_FAILED'),
                ('unsafe.svg', b'<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>', 'SVG_UNSAFE')]):
            src.unlink(missing_ok=True); src = self.f.resources/name; src.write_bytes(payload)
            build = 'resource-bad-'+str(number)
            with self.assertRaises(Exception): self.build(build)
            diagnostic = next(d for d in self.report(build)['diagnostics'] if d['code']==code)
            self.assertEqual(diagnostic['original'], name)
            self.assertFalse((self.f.builds/build/'module_output.zip').exists())
            self.assertEqual(src.read_bytes(), payload)

    def test_full_decode_detects_corruption_beyond_valid_headers(self):
        for suffix in ['.png', '.jpg', '.webp', '.gif']:
            src = self.f.assets/('truncated'+suffix)
            Image.new('RGB', (80, 60), 'red').save(src)
            payload = src.read_bytes()[:-8]
            if suffix == '.webp':
                # Keep a plausible RIFF size: pixel/container decoding must fail.
                payload = payload[:4] + (len(payload)-8).to_bytes(4, 'little') + payload[8:]
            src.write_bytes(payload); self.f.document(image=src.name)
            name = 'truncated-'+suffix[1:]
            with self.assertRaises(Exception): self.build(name)
            self.assertIn('ASSET_PROCESSING_FAILED', [d['code'] for d in self.report(name)['diagnostics']])
            self.assertFalse((self.f.builds/name/'module_output.zip').exists())

    def test_svg_reference_depth_limit_including_already_visited_targets(self):
        from module_compiler.svg_validation import validate_svg
        from module_compiler.image_policy import ImageProcessingError
        src = self.f.assets/'chain.svg'
        # Reverse document order exercises cached graph depths as well as cycles.
        defs = ''.join(f'<g id="i{i}"><use href="#i{i-1}"/></g>' for i in range(1, 35))
        src.write_text('<svg xmlns="http://www.w3.org/2000/svg"><defs><path id="i0" d="M0 0"/>'+defs+'</defs></svg>')
        with self.assertRaises(ImageProcessingError): validate_svg(src)

    def test_svg_acyclic_reference_fanout_is_bounded(self):
        from module_compiler.svg_validation import validate_svg
        from module_compiler.image_policy import ImageProcessingError
        src = self.f.assets/'fanout.svg'
        defs = ''.join(f'<g id="i{i}"><use href="#i{i-1}"/><use href="#i{i-1}"/></g>' for i in range(1, 23))
        src.write_text('<svg xmlns="http://www.w3.org/2000/svg"><defs><path id="i0" d="M0 0"/>'+defs+'</defs><use href="#i22"/></svg>')
        with self.assertRaises(ImageProcessingError) as caught: validate_svg(src)
        self.assertEqual(caught.exception.code, 'SVG_UNSAFE')

    def test_svg_parse_budget_and_encoded_declarations_and_long_invalid_css(self):
        from module_compiler import image_policy as policy
        from module_compiler.svg_validation import validate_svg
        src = self.f.assets/'bounded.svg'
        src.write_text('<svg xmlns="http://www.w3.org/2000/svg">'+'<g/>'*10+'</svg>')
        with patch.object(policy, 'MAX_SVG_NODES', 5):
            with self.assertRaises(policy.ImageProcessingError): validate_svg(src)
        src.write_bytes(('<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///not-readable">]>'
                         '<svg xmlns="http://www.w3.org/2000/svg">&x;</svg>').encode('utf-16'))
        with self.assertRaises(policy.ImageProcessingError): validate_svg(src)
        src.write_text('<svg xmlns="http://www.w3.org/2000/svg"><style>'+'a'*100_000+'</style></svg>')
        with self.assertRaises(policy.ImageProcessingError): validate_svg(src)

    def test_default_animation_frame_budget_blocks_101_frames(self):
        src = self.f.assets/'many.gif'
        frames = [Image.new('RGB', (8,8), (i,255-i,100)) for i in range(101)]
        frames[0].save(src, 'GIF', save_all=True, append_images=frames[1:], duration=40, loop=0, optimize=False)
        for frame in frames: frame.close()
        self.f.document(image=src.name)
        with self.assertRaises(Exception): self.build()
        self.assertIn('IMAGE_ANIMATION_LIMIT', [d['code'] for d in self.report()['diagnostics']])
        self.assertFalse((self.f.builds/'image/module_output.zip').exists())


class ImageSelectionPolicyTests(unittest.TestCase):
    def test_large_oriented_selection_and_source_export_use_source_not_matching_limits(self):
        import test_asset_browser as browser
        from docx import Document
        from urllib.parse import urlsplit
        from module_compiler.diagnostics import CompilationBlocked
        from module_compiler.source_export import export
        from module_compiler.visual_matching import _decode as matching_decode
        fixture = browser.BrowserTests(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        c = fixture.c; c.fixture.source()
        doc = Document(c.f.docx); doc.tables[0].cell(2,1).text = 'typo.png'; doc.save(c.f.docx)
        source = c.f.assets/'large.png'
        image = Image.new('RGB', (3000, 2700), 'blue'); exif = Image.Exif(); exif[274] = 6
        image.save(source, exif=exif); image.close(); original = source.read_bytes()
        with self.assertRaisesRegex(ValueError, '8 million'): matching_decode(original)
        with self.assertRaises(CompilationBlocked): c.f.run_build('origin')
        c.root = c.f.builds/'origin'; slot = next(iter(c.state()['offers']))
        entry = next(e for e in fixture.entries(slot) if e['filename']=='large.png')
        response = fixture.inspect(slot, entry['id']); self.assertEqual(response.status_code, 200)
        preview = response.get_json()
        self.assertEqual(c.post('confirm',slot=slot,candidate=preview['candidate']).status_code,302)
        identity = export(c.root, lambda name:c.f.builds/name)
        with zipfile.ZipFile(c.root/'source_exports'/identity/'revised_source.zip') as archive:
            self.assertEqual(archive.read('assets/large.png'), original)
        response = c.post('recompile'); child = c.f.builds/urlsplit(response.location).path.rsplit('/',1)[-1]
        with Image.open(child/'module_output/assets/large.webp') as output:
            self.assertEqual(output.size, (2700, 3000))
        self.assertTrue((child/'module_output.zip').exists())
        self.assertEqual(source.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
