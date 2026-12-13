import io
import unittest
from unittest.mock import Mock, patch
from PIL import Image
from qcloud_cos.cos_exception import CosServiceError
import sync


class ReplicaTests(unittest.TestCase):
    def setUp(self):
        b = io.BytesIO()
        Image.new("RGB", (1200, 600), "#458abc").save(b, "JPEG")
        self.data = b.getvalue()
        self.row = sync.Row(123, 1, sync.digest(self.data), "image/jpeg", True)

    def test_dimensions(self):
        resized = dict(sync.variants(self.data, self.row.mime))
        for key in ("300", "800"):
            with Image.open(io.BytesIO(resized[key])) as im:
                self.assertEqual(im.size, (int(key), int(key)//2))
                self.assertEqual(im.format, "WEBP")

    def test_dedupe_and_private_separation(self):
        self.assertEqual(sync.keys(self.row), sync.keys(self.row._replace(id=345)))
        private = sync.keys(self.row._replace(public=False))
        self.assertEqual(list(private), ["original"])
        self.assertIn("/private/", private["original"])
        with self.assertRaises(ValueError):
            sync.keys(self.row._replace(company=2))

    def test_reject_corruption_and_never_overwrite(self):
        cos = Mock()
        cos.get_object.return_value = {"Body": Mock(get_raw_stream=lambda: io.BytesIO(b"bad"))}
        with self.assertRaises(ValueError):
            sync.ensure(cos, "key", self.data, self.row.mime, True)
        cos.put_object.assert_not_called()

    @patch("sync.anonymous")
    def test_private_upload(self, access):
        cos = Mock()
        cos.head_object.side_effect = CosServiceError("HEAD", {}, 404)
        cos.get_object.return_value = {"Body": Mock(get_raw_stream=lambda: io.BytesIO(self.data))}
        sync.ensure(cos, "key", self.data, self.row.mime, False)
        self.assertEqual(cos.put_object.call_args.kwargs["ACL"], "private")
        access.assert_called_once_with("key", self.row.digest, False)

    @patch("sync.requests.get")
    def test_fail_closed(self, get):
        get.return_value.__enter__.return_value.status_code = 200
        with self.assertRaises(PermissionError):
            sync.anonymous("private", "", False)

    def test_bad_local_digest(self):
        cur = Mock()
        cur.fetchone.return_value = (b"YWJj",)
        with self.assertRaises(ValueError):
            sync.original(cur, self.row)


if __name__ == "__main__":
    unittest.main()
