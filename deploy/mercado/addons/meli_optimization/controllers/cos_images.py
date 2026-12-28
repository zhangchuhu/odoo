"""Resolve verified public assets only. Private evidence stays on the normal Odoo path."""

from odoo import http
from odoo.http import request
from odoo.addons.web.controllers.binary import Binary

from ..domain.media_store import public_urls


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
        if not art._media_company_allowed() or not (art.mime_type or "").startswith("image/"):
            raise request.not_found()
        url = public_urls(request.env.cr, art.company_id.id, [art.id], (size,)).get(art.id, {}).get(size)
        if url:
            response = request.redirect(url, code=302, local=False)
            response.headers["Cache-Control"] = "private, no-store"
            return response
        return Binary().content_image(model=art._name, id=art.id, field="data")
