import unittest
from optimization_worker.shein_four_groups import build_groups, observed_texts, seal
from optimization_worker.shein_group_features import normalize_group_features
from test_shein_research_terms import fixture


def groups(code, points, *, audience=None, garment='', suggestions=None, attrs=()):
    f = normalize_group_features(snapshot=dict(search_audience=audience,garment=garment,site_id='MLM'),
        profile=dict(category_code=code,style_codes=['casual'],query_language='es-MX',
                     selling_point_codes=points, construction=attrs),
        facts={'facts':[]},keywords={})
    return build_groups(f, suggestions)


class MercadoGroups(unittest.TestCase):
    def test_dress(self):
        rows = groups('dress',['shirt_collar','short_sleeve','button_front'],
                      garment='女士休闲衬衫裙', suggestions=['vestidos camiseros manga corta botones'])
        self.assertEqual([r['text'] for r in rows], [
            'vestido camisero manga corta botones','vestido camisero botones',
            'vestido mujer casual','vestido mujer'])
        self.assertEqual(rows[0]['candidates'][0]['points']['suggestion'],25)

    def test_set_and_sparse_evidence(self):
        for category,part in [('pants','pantalón'),('shorts','short'),('skirt','falda')]:
            rows = groups('womens_'+category+'_set',[],garment='casual')
            self.assertEqual([r['text'] for r in rows],[None,None,
                f'conjunto {part} mujer casual',f'conjunto {part} mujer'])
            self.assertEqual([r['query_index'] for r in rows],[None,None,0,1])
        rows = groups('dress',[],audience='girls')
        self.assertEqual([r['text'] for r in rows],[None,None,None,'vestido niña'])

    def test_spanish_evidence_and_filtered_suggestions(self):
        rows = groups('dress',[],attrs=['encaje','manga larga','cinturón'])
        self.assertEqual(rows[0]['text'],'vestido encaje manga larga cinturón')
        self.assertEqual(rows[1]['text'],'vestido encaje manga larga')
        profile = dict(query_language='es-MX',category_code='dress',construction=['encaje'],selling_points=[],style=[])
        self.assertEqual(observed_texts(profile,[dict(position=i,text=t) for i,t in enumerate(
            ['vestidos encaje','vestido rojo','dress lace','vestido talla grande'],1)]),['vestidos encaje'])

    def test_wrong_site_or_source_evidence(self):
        record,claim,profile = fixture()
        snap = record['context']['snapshot']['payload']
        snap.update(site_id='MLM',search_group_schema=5)
        snap['collection_config'].update(platform='mercado-libre-mx',strategy='card-home-v4')
        claim['payload']['site_id']=record['payload']['site_id']='MLM'
        with self.assertRaises(ValueError):
            seal(record,claim,profile,None)
        profile['query_language']='es-MX'
        record['context']['artifacts']['1']['digest']='b'*64
        with self.assertRaises(ValueError):
            seal(record,claim,profile,None)

    def test_missing_evidence_never_pads_the_plan(self):
        record,claim,profile=fixture()
        snap=record['context']['snapshot']['payload']
        snap.update(site_id='MLM',search_group_schema=5)
        snap['collection_config'].update(platform='mercado-libre-mx',strategy='card-home-v4')
        claim['payload']['site_id']=record['payload']['site_id']='MLM'
        profile.update(query_language='es-MX',category_code='dress',selling_point_codes=[],
                       construction=[],defining_features=[],subtype='',silhouette='')
        from optimization_worker.domain import canonical_hash
        from optimization_worker.shein_four_groups import MissingSearchEvidence
        facts=record['context']['artifacts']['2']
        facts['payload']['facts']=facts['payload']['facts'][:1]
        facts['digest']=canonical_hash(facts['payload'])
        with self.assertRaises(MissingSearchEvidence):
            seal(record,claim,profile,['vestido camisero flores'])
        snap['search_audience']='women'
        selection=seal(record,claim,profile,None)
        self.assertEqual(selection['queries'],[dict(text='vestido mujer',source='category_anchor')])
