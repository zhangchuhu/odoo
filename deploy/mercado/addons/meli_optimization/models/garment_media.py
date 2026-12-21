"""Stage an untouched original and a separate, orientation-corrected preview."""
import base64
import hashlib
from io import BytesIO

from PIL import Image, ImageOps
from odoo.exceptions import ValidationError

from . import optimization


def stage_pair(case, raw: bytes, mime: str) -> dict:
    case.ensure_one()
    if (case.company_id.id != 1 or case.company_id != case.env.company or not case.collection
            or not case.collection_list_hidden or optimization._image_mode(case.env.cr) != 'cos_direct'):
        raise ValidationError('公司图库暂存环境或图片归属无效')

    def upload(data, media_type):
        return case.workbench_upload_garment(case.id, base64.b64encode(data).decode(), media_type)

    # The existing uploader validates format, size, dimensions and decoding before staging.
    artifact = upload(raw, mime)
    with Image.open(BytesIO(raw)) as image:
        preview = ImageOps.exif_transpose(image)
        preview.thumbnail((300, 300), Image.Resampling.LANCZOS)
        output = BytesIO()
        preview.save(output, 'WEBP')
    thumb = output.getvalue()
    return dict(artifact_id=artifact, digest=hashlib.sha256(raw).hexdigest(),
                thumb_id=upload(thumb, 'image/webp'), thumb_digest=hashlib.sha256(thumb).hexdigest())
