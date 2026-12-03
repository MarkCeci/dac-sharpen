import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'batch_superres.py'

FAKE_BACKEND = '''#!/usr/bin/env python3
import argparse, time, sys
from pathlib import Path
from PIL import Image
p = argparse.ArgumentParser()
for x in ['i','o','m','n','s','t']:
    p.add_argument('-' + x)
a = p.parse_args()
name = Path(a.i).name
if name == 'fail.png':
    print('synthetic backend failure', file=sys.stderr)
    sys.exit(5)
if name == 'timeout.png':
    time.sleep(8)
im = Image.open(a.i)
im.load()
if name == 'dropalpha.png':
    im = im.convert('RGB')
w, h = im.size
scale = int(a.s)
if name == 'wrong.png':
    w -= 1
im.resize((w*scale,h*scale), Image.Resampling.NEAREST).save(a.o, format='PNG')
'''

class BatchSuperresTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.inputs = self.root / 'inputs'
        self.inputs.mkdir()
        self.out = self.root / 'outputs'
        self.models = self.root / 'models'
        self.models.mkdir()
        for ext in ('.bin', '.param'):
            (self.models / ('realesrgan-x4plus' + ext)).write_bytes(b'test')
        self.backend = self.root / 'fake-backend'
        self.backend.write_text(FAKE_BACKEND)
        self.backend.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def invoke(self, extra=(), out=None, model='realesrgan-x4plus', scale='4', reviewed=True):
        cmd = [sys.executable, str(SCRIPT), '--input-dir', str(self.inputs), '--output-dir',
               str(out or self.out), '--model', model, '--scale', scale,
               '--exe', str(self.backend), '--models', str(self.models)]
        if reviewed:
            cmd.append('--sample-reviewed')
        return subprocess.run(cmd + list(extra), text=True, capture_output=True)

    def image(self, name, alpha=False):
        value = (100, 120, 50, 30) if alpha else (100, 120, 50)
        Image.new('RGBA' if alpha else 'RGB', (24, 16), value).save(self.inputs / name)

    def report(self):
        return json.loads((self.out / 'batch-superres-report.json').read_text())

    def test_success_transparent_batch_and_source_unchanged(self):
        self.image('sample.png', True)
        source = self.inputs / 'sample.png'
        before = source.read_bytes()
        p = self.invoke()
        self.assertEqual(p.returncode, 0, p.stderr)
        report = self.report()
        self.assertEqual(report['status'], 'complete')
        record = report['records'][0]
        self.assertEqual(record['status'], 'processed_needs_visual_review')
        self.assertEqual(record['result']['size'], [96, 64])
        self.assertTrue(record['result']['has_alpha_channel'])
        self.assertEqual(source.read_bytes(), before)
        with Image.open(record['output']) as im:
            self.assertEqual(im.size, (96, 64))
            self.assertEqual(im.getchannel('A').getextrema(), (30, 30))

    def test_per_file_failures_do_not_silently_succeed(self):
        for name in ('ok.png', 'fail.png', 'wrong.png', 'dropalpha.png'):
            self.image(name, name == 'dropalpha.png')
        p = self.invoke()
        self.assertEqual(p.returncode, 1, p.stderr)
        report = self.report()
        results = {Path(x['input']).name: x for x in report['records']}
        self.assertEqual(report['success_count'], 1)
        self.assertEqual(report['failure_count'], 3)
        self.assertIn('backend exit', results['fail.png']['error'])
        self.assertIn('dimensions', results['wrong.png']['error'])
        self.assertIn('alpha', results['dropalpha.png']['error'])
        for name in ('fail', 'wrong', 'dropalpha'):
            self.assertFalse((self.out / f'{name}-superres-realesrgan-x4plus-4x.png').exists())
        self.assertFalse(any(x.name.startswith('.dac-superres-') for x in self.out.iterdir()))

    def test_rejects_existing_output_and_report_without_overwrite(self):
        self.image('ok.png')
        self.out.mkdir()
        target = self.out / 'ok-superres-realesrgan-x4plus-4x.png'
        target.write_bytes(b'preexisting')
        p = self.invoke()
        self.assertEqual(p.returncode, 1)
        self.assertEqual(target.read_bytes(), b'preexisting')
        self.assertIn('refusing overwrite', self.report()['records'][0]['error'])
        before = (self.out / 'batch-superres-report.json').read_bytes()
        p = self.invoke()
        self.assertEqual(p.returncode, 2)
        self.assertEqual((self.out / 'batch-superres-report.json').read_bytes(), before)

    def test_smoke_failure_reports_and_does_not_process(self):
        self.image('ok.png')
        (self.models / 'realesrgan-x4plus.bin').unlink()
        p = self.invoke()
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.report()['status'], 'backend_failed')
        self.assertIn('weights', self.report()['error'])
        self.assertEqual(self.report()['failure_count'], 1)
        self.assertEqual(self.report()['records'][0]['status'], 'not_processed')
        self.assertFalse(any(p.name.endswith('4x.png') for p in self.out.iterdir()))

    def test_checks_sample_scale_and_nested_output_before_work(self):
        self.image('ok.png')
        p = self.invoke(reviewed=False)
        self.assertEqual(p.returncode, 2)
        self.assertFalse(self.out.exists())
        p = self.invoke(scale='2')
        self.assertEqual(p.returncode, 2)
        self.assertIn('native scale', p.stderr)
        nested = self.inputs / 'nested'
        p = self.invoke(out=nested)
        self.assertEqual(p.returncode, 2)
        self.assertFalse(nested.exists())

    def test_per_image_timeout_and_ignore_symlinks(self):
        self.image('timeout.png')
        self.image('ok.png')
        (self.inputs / 'alias.png').symlink_to(self.inputs / 'ok.png')
        p = self.invoke(extra=['--timeout', '3'])
        self.assertEqual(p.returncode, 1)
        report = self.report()
        self.assertIn('alias.png', report['ignored_entries'])
        self.assertEqual(len(report['records']), 2)
        record = next(x for x in report['records'] if Path(x['input']).name == 'timeout.png')
        self.assertIn('timed out', record['error'])
        self.assertFalse(any(x.name.startswith('.dac-superres-') for x in self.out.iterdir()))

if __name__ == '__main__':
    unittest.main()
