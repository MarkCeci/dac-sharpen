import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'export_assets.py'

class ExportAssetsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src = self.root / 'input'
        self.src.mkdir()
        self.dest = self.root / 'output'

    def tearDown(self):
        self.tmp.cleanup()

    def invoke(self, *extra, source=None, out=None):
        return subprocess.run([sys.executable, str(SCRIPT), '--input', str(source or self.src),
                               '--output-dir', str(out or self.dest), *extra],
                              text=True, capture_output=True)

    def read_report(self):
        return json.loads((self.dest / 'export-report.json').read_text())

    def test_physical_target_fit_alpha_and_report(self):
        path = self.src / 'mark.png'
        Image.new('RGBA', (100, 50), (200, 50, 40, 100)).save(path)
        original = path.read_bytes()
        result = self.invoke('--physical-mm', '25.4x25.4', '--dpi', '100')
        self.assertEqual(result.returncode, 0, result.stderr)
        report = self.read_report()
        self.assertEqual(report['target_box_px'], [100, 100])
        self.assertEqual(report['records'][0]['output_size_px'], [100, 50])
        self.assertTrue(report['records'][0]['input_has_transparency'])
        self.assertTrue(report['records'][0]['output_has_transparency'])
        self.assertTrue(any('does not fill' in x for x in report['records'][0]['warnings']))
        with Image.open(self.dest / 'mark-export.png') as im:
            self.assertEqual(im.size, (100, 50))
            self.assertEqual(im.getpixel((0, 0))[3], 100)
        self.assertEqual(path.read_bytes(), original)

    def test_jpeg_alpha_requires_explicit_background(self):
        Image.new('RGBA', (12, 8), (255, 0, 0, 0)).save(self.src / 'alpha.png')
        result = self.invoke('--format', 'jpg')
        self.assertEqual(result.returncode, 1)
        self.assertIn('explicit --background', self.read_report()['records'][0]['error'])
        self.assertFalse((self.dest / 'alpha-export.jpg').exists())
        result = self.invoke('--format', 'jpg', '--background', '#123456', out=self.root / 'output2')
        self.assertEqual(result.returncode, 0, result.stderr)
        record = json.loads((self.root / 'output2' / 'export-report.json').read_text())['records'][0]
        self.assertTrue(record['input_has_transparency'])
        self.assertFalse(record['output_has_transparency'])
        self.assertTrue(record['jpeg_flattened'])
        with Image.open(self.root / 'output2' / 'alpha-export.jpg') as im:
            rgb = im.convert('RGB').getpixel((0, 0))
            self.assertTrue(all(abs(a-b) <= 3 for a,b in zip(rgb, (18, 52, 86))))

    def test_batch_reports_failure_and_prevents_collisions(self):
        Image.new('RGB', (8, 4), (200, 10, 20)).save(self.src / 'ok.png')
        (self.src / 'bad.png').write_bytes(b'not an image')
        self.dest.mkdir()
        occupied = self.dest / 'ok-export.png'
        occupied.write_bytes(b'preexisting')
        result = self.invoke('--pixels', '40x40')
        self.assertEqual(result.returncode, 1)
        report = self.read_report()
        self.assertEqual(report['failure_count'], 2)
        self.assertEqual(occupied.read_bytes(), b'preexisting')
        self.assertTrue(any('already exists' in x['error'] for x in report['records']))
        result = self.invoke('--pixels', '40x40')
        self.assertEqual(result.returncode, 2)
        self.assertIn('export-report.json already exists', result.stderr)

    def test_nested_output_and_missing_dpi_rejected(self):
        Image.new('RGB', (4, 4)).save(self.src / 'item.png')
        nested = self.src / 'nested'
        result = self.invoke('--pixels', '10x10', out=nested)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(nested.exists())
        result = self.invoke('--physical-mm', '10x10')
        self.assertEqual(result.returncode, 2)
        self.assertFalse(self.dest.exists())

    def test_exif_rotation_and_interpolation_disclosure(self):
        image = Image.new('RGB', (40, 20), (4, 20, 30))
        exif = Image.Exif()
        exif[274] = 6
        image.save(self.src / 'rotated.jpg', exif=exif)
        result = self.invoke('--pixels', '40x80')
        self.assertEqual(result.returncode, 0, result.stderr)
        record = self.read_report()['records'][0]
        self.assertEqual(record['oriented_size'], [20, 40])
        self.assertEqual(record['output_size_px'], [40, 80])
        self.assertTrue(any('no new real detail' in x for x in record['warnings']))
        with Image.open(self.dest / 'rotated-export.png') as im:
            self.assertEqual(im.size, (40, 80))
            self.assertNotEqual(im.getexif().get(274), 6)

if __name__ == '__main__':
    unittest.main()
