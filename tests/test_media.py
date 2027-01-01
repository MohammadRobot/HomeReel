import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


class MediaChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        script = Path(__file__).resolve().parents[1] / 'scripts/cleanup-imported.py'
        self.cleanup = runpy.run_path(str(script))['imported']
        self.cleanup.__globals__['MEDIA'] = self.root
        self.src = self.root / 'downloads/movie.mkv'
        self.dst = self.root / 'movies/movie.mkv'
        for path in (self.src, self.dst):
            path.parent.mkdir()
        self.src.touch()
        os.link(self.src, self.dst)
        st = self.dst.stat()
        self.library = {(st.st_dev, st.st_ino): self.dst}
        self.job = dict(hash='a'*40, progress=1, amount_left=0, state='queuedUP',
                        category='radarr', save_path='/downloads')
        self.files = [dict(name='movie.mkv', progress=1, size=0)]

    def eligible(self):
        return self.cleanup(lambda _: self.files, self.job, self.library)

    def test_hardlink_only(self):
        self.assertTrue(self.eligible())
        self.src.unlink()
        self.src.touch()
        self.assertFalse(self.eligible())

    def test_unknown_extra(self):
        (self.src.parent / 'sample.zip').touch()
        self.files.append(dict(name='sample.zip', progress=1, size=0))
        self.assertFalse(self.eligible())

    def test_partial(self):
        self.job['progress'] = 0.9
        self.assertFalse(self.eligible())

    def test_symlink(self):
        self.src.unlink()
        self.src.symlink_to(self.dst)
        self.assertFalse(self.eligible())

    def test_missing_piece_map(self):
        worker = self.cleanup.__globals__['worker']
        inspect = worker['inspect']
        h = self.job['hash']
        stage = self.root / 'incomplete/audio-check'
        folder = stage / '1' / h
        folder.mkdir(parents=True)
        (folder / 'movie.mkv').touch()
        self.job.update(tags=worker['TAG'], category='', total_size=2**31,
                        save_path='/incomplete/audio-check/1/'+h)
        self.files[0].update(size=2**31, piece_range=[0, 100])
        responses = iter([[self.job], self.files, [], {'piece_size': 2**20}])
        with patch.dict(inspect.__globals__, STAGE=stage, probe=lambda _: self.fail()):
            self.assertIsNone(inspect(lambda _: next(responses), h, 1))
