import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'color_edge.py'


class ColorEdgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.p = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str,args)],
                              capture_output=True, text=True)

    def test_local_color_matching_preserves_alpha_and_outside(self):
        source = Image.new('RGBA', (8, 8), (210, 0, 0, 255))
        source.putpixel((2,2), (210, 0, 0, 127))
        source.putpixel((3,3), (20, 20, 20, 255))
        reference = Image.new('RGBA', (8,8), (232, 32, 40, 255))
        ip, rp = self.p/'input.png', self.p/'reference.png'
        source.save(ip); reference.save(rp)
        original_bytes = ip.read_bytes()
        out, report = self.p/'out.png', self.p/'report.json'
        proc = self.run_cli('match-color', '--input', ip, '--reference', rp,
                            '--source-roi', '0,0,2,2', '--reference-roi', '0,0,2,2',
                            '--edit-roi', '1,1,4,4', '--output', out, '--report', report)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = Image.open(out).convert('RGBA')
        self.assertEqual(result.getpixel((1,1)), (232,32,40,255))
        self.assertEqual(result.getpixel((2,2)), (232,32,40,127))
        self.assertEqual(result.getpixel((3,3)), (20,20,20,255))
        self.assertEqual(result.getpixel((0,0)), (210,0,0,255))
        self.assertEqual(ip.read_bytes(), original_bytes)
        data = json.loads(report.read_text())
        self.assertEqual(data['details']['source_median_rgb'], [210,0,0])
        self.assertEqual(data['details']['reference_median_rgb'], [232,32,40])
        again = self.run_cli('match-color', '--input', ip, '--reference', rp,
                             '--source-roi', '0,0,2,2', '--reference-roi', '0,0,2,2',
                             '--edit-roi', '1,1,4,4', '--output', out, '--report', report)
        self.assertNotEqual(again.returncode, 0)
        self.assertEqual(Image.open(out).getpixel((1,1)), (232,32,40,255))

    def test_cleanup_isolated_low_alpha_and_protects_fine_stroke(self):
        image = Image.new('RGBA', (12,12), (0,0,0,0))
        # An opaque fine stroke, a faint pixel adjacent to it, a small detached speck,
        # and a larger faint component all have different intended outcomes.
        image.putpixel((5,5),(220,20,30,255))
        image.putpixel((5,6),(220,20,30,12))
        image.putpixel((2,2),(220,20,30,8))
        image.putpixel((8,8),(220,20,30,8))
        image.putpixel((8,9),(220,20,30,8))
        ip = self.p/'input.png'; image.save(ip)
        out, report = self.p/'preview.png', self.p/'report.json'
        proc = self.run_cli('clean-edge', '--input', ip, '--edit-roi', '0,0,12,12',
                            '--output', out, '--report', report)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = Image.open(out)
        self.assertEqual(result.getpixel((2,2))[3], 0)
        self.assertEqual(result.getpixel((5,5))[3], 255)
        self.assertEqual(result.getpixel((5,6))[3], 12)
        self.assertEqual(result.getpixel((8,8))[3], 8)
        self.assertEqual(result.getpixel((8,9))[3], 8)
        self.assertEqual(Image.open(ip).getpixel((2,2))[3], 8)
        self.assertEqual(json.loads(report.read_text())['details']['changed_pixels'],1)

    def test_rejects_overwriting_source_and_invalid_roi(self):
        image = Image.new('RGBA', (4,4), (12,34,56,128))
        ip = self.p/'input.png'; image.save(ip)
        before=ip.read_bytes()
        proc=self.run_cli('clean-edge','--input',ip,'--edit-roi','0,0,4,4',
                          '--output',ip,'--report',self.p/'report.json')
        self.assertNotEqual(proc.returncode,0)
        self.assertEqual(ip.read_bytes(),before)
        proc=self.run_cli('clean-edge','--input',ip,'--edit-roi','0,0,5,4',
                          '--output',self.p/'out.png','--report',self.p/'report.json')
        self.assertNotEqual(proc.returncode,0)
        self.assertFalse((self.p/'out.png').exists())

    def test_color_match_rejects_mismatched_color_profiles(self):
        source = Image.new('RGBA', (4,4), (200,20,20,255))
        reference = Image.new('RGBA', (4,4), (230,40,40,255))
        ip, rp = self.p/'profiled.png', self.p/'untagged.png'
        source.save(ip, icc_profile=b'\0' * 16 + b'RGB ' + b'\0' * 108)
        reference.save(rp)
        proc = self.run_cli('match-color', '--input', ip, '--reference', rp,
                            '--source-roi', '0,0,1,1', '--reference-roi', '0,0,1,1',
                            '--edit-roi', '0,0,4,4', '--output', self.p/'out.png',
                            '--report', self.p/'out.json')
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('ICC profiles differ', proc.stderr)
        self.assertFalse((self.p/'out.png').exists())

    def test_rejects_high_bit_depth_without_destroying_data(self):
        ip = self.p/'16bit.png'
        image = Image.new('I;16', (2, 2))
        image.putdata([1000, 2000, 3000, 4000])
        image.save(ip)
        original = ip.read_bytes()
        proc = self.run_cli('clean-edge', '--input', ip, '--edit-roi', '0,0,2,2',
                            '--output', self.p/'out.png', '--report', self.p/'out.json')
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('16-bit PNG', proc.stderr)
        self.assertEqual(ip.read_bytes(), original)
        self.assertFalse((self.p/'out.png').exists())

if __name__ == '__main__':
    unittest.main()
