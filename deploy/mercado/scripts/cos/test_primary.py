from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import primary

media = primary.media


class PrimaryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(media, 'BASE', Path(tmp.name)))
        self.cur = Mock()
        self.raw = b'png fixture'
        self.digest = primary.sync.digest(self.raw)
        self.row = primary.sync.Row(1, 1, self.digest, 'image/png', False)

    def test_atomic_queue(self):
        media.stage(self.cur,1,1,self.digest,self.raw)
        token, = (media.BASE/'pending').iterdir()
        self.assertFalse(token.stat().st_mode & 0o077)
        self.assertEqual(token.read_bytes(), self.raw)
        self.assertNotIn(self.raw, self.cur.execute.call_args_list[0].args[1])
        self.assertIn('NOTIFY',self.cur.execute.call_args.args[0])
        self.cur.fetchone.side_effect = [(token.name,), None]
        self.assertEqual(media.read(self.cur,1,1,self.digest),self.raw)

    def test_corrupt_cache_cold_read(self):
        media.atomic(media.cache(1,self.digest),b'bad')
        self.cur.fetchone.side_effect = [None,('key',)]
        with patch.object(media.subprocess, 'check_output', return_value=self.raw) as get:
            self.assertEqual(media.read(self.cur,1,1,self.digest), self.raw)
            get.assert_called_once()
        self.assertEqual(media.cache(1,self.digest).read_bytes(),self.raw)

    def test_unlinked_digest_cannot_access_cache(self):
        media.atomic(media.cache(1,self.digest), self.raw)
        self.cur.fetchone.return_value = None
        with self.assertRaises(OSError):
            media.read(self.cur,1,1,self.digest)
        with self.assertRaises(ValueError):
            media.read(self.cur,1,2,self.digest)

    def test_network_failure_keeps_local_copy(self):
        token = 'a'*32
        path = media.BASE/'pending'/token
        media.atomic(path,self.raw)
        self.cur.fetchone.return_value = None
        with patch.object(primary.sync,'replicate',side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                primary.process(self.cur, Mock(), self.row, token)
        self.assertEqual(path.read_bytes(), self.raw)

    def test_checked_legacy(self):
        self.cur.fetchone.return_value = None
        self.assertEqual(media.read(self.cur,1,1,self.digest,lambda:self.raw),self.raw)
        with self.assertRaises(ValueError):
            media.read(self.cur,1,1,self.digest,lambda:b'wrong')

    def test_duplicate_object_no_put(self):
        token = 'b'*32
        path = media.BASE/'pending'/token
        media.atomic(path,self.raw)
        self.cur.fetchone.side_effect = [(primary.sync.keys(self.row)['original'],),(1,1)]
        cos = Mock()
        with patch.object(primary.fetch,'fetch',return_value=self.raw), patch.object(primary.sync,'anonymous'):
            primary.process(self.cur,cos,self.row,token)
        cos.put_object.assert_not_called()
        self.assertFalse(path.exists())
        self.assertEqual((media.BASE/'backup'/self.digest).read_bytes(),self.raw)


if __name__ == '__main__':
    unittest.main()
