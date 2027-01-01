"""Pure optimization domain API; importing this package never initializes Odoo."""
from .contracts import (
    DomainError, canonical_hash, validate_garment_usage, validate_garment_report, validate_input, validate_result, validate_internal_image_qc,
    validate_title_candidates, validate_research_candidates, validate_gallery, card_v3_tier_valid,
)
from .title_suggestions import PLURAL_WORDS, validate_candidate
from .facts import product_facts_from_snapshot
from .policies import validate_transition, validate_lease
from .gallery_evidence_v2 import gallery_image_identity, normalize_shein_variant, validate_gallery_evidence
from .size_chart import chart_source_ids, is_size_chart, verify_draft as verify_size_chart_draft

__all__ = ['PLURAL_WORDS', 'validate_candidate',
    'DomainError', 'canonical_hash', 'validate_garment_usage', 'validate_garment_report', 'validate_input', 'validate_result', 'validate_internal_image_qc',
    'validate_title_candidates', 'validate_research_candidates', 'validate_gallery', 'card_v3_tier_valid',
    'validate_transition', 'validate_lease', 'product_facts_from_snapshot', 'validate_gallery_evidence', 'normalize_shein_variant', 'gallery_image_identity',
    'chart_source_ids', 'is_size_chart', 'verify_size_chart_draft',
]

from . import keyword_collection
from .detail_link import SHEIN_HOSTS
__all__.extend(['keyword_collection', 'SHEIN_HOSTS'])

from . import garment_length
__all__.append('garment_length')

from . import visual_ranking
__all__.append('visual_ranking')

from . import homepage_sales, homepage_selection, global_pool, homepage_diagnostics
__all__.append("homepage_diagnostics")
__all__.append("global_pool")
__all__.append("homepage_sales")
__all__.append("homepage_selection")

from . import ranked_history
__all__.append("ranked_history")

from . import contracts
__all__.append("contracts")

from . import replica_styling
__all__.append('replica_styling')
