"""Resolve verified public assets only. Private evidence stays on the normal Odoo path."""
import re

from odoo import http
from odoo.http import request
from odoo.addons.web.controllers.binary import Binary

BUCKET = "yingshi-odoo-1253172695"
BASE = f"https://{BUCKET}.cos.ap-guangzhou.myqcloud.com/"


class CosImages(http.Controller):
    @http.route("/optimization/media/<int:artifact_id>/<string:size>", type="http",
                auth="user", methods=["GET"], readonly=True)
    def media(self, artifact_id, size):
        if size not in ("300", "800", "original"):
            raise request.not_found()
        art = request.env["meli.optimization.artifact"].browse(artifact_id).exists()
        if not art:
            raise request.not_found()
        art.check_access("read")
        if art.company_id not in request.env.companies or not (art.mime_type or "").startswith("image/"):
            raise request.not_found()
        # HTTP image requests carry the web client's active company in cids.
        # It can only narrow the authorized set checked above.
        current = request.cookies.get("cids", str(request.env.company.id)).split("-")[0]
        if current != str(art.company_id.id):
            scope = [("company_id", "=", art.company_id.id)]
            if (request.env["meli.optimization.garment"].sudo().search_count(
                    scope + [("upload_case_id", "=", art.case_id.id)], limit=1)
                    or request.env["meli.optimization.detail.link"].sudo().search_count(
                        scope + [("destination", "=", "garment"), ("case_id", "=", art.case_id.id)], limit=1)):
                raise request.not_found()
        cr = request.env.cr
        cr.execute("SELECT to_regclass('mercado_cos_link')")
        if cr.fetchone()[0]:
            cr.execute("""SELECT obj.variants -> %s::text ->> 'key'
                FROM mercado_cos_link l JOIN mercado_cos_object obj USING(company_id,digest,public)
                WHERE l.artifact_id=%s AND l.company_id=%s AND l.digest=%s AND l.public
                AND obj.bucket=%s""", (size, art.id, art.company_id.id, art.digest, BUCKET))
            row = cr.fetchone()
            if row and re.fullmatch(r"production/companies/1/[a-z0-9/]+/[a-f0-9]{64}[.](?:jpg|png|webp)", row[0] or ""):
                response = request.redirect(BASE + row[0], code=302, local=False)
                response.headers["Cache-Control"] = "private, no-store"
                return response
        return Binary().content_image(model=art._name, id=art.id, field="data")
