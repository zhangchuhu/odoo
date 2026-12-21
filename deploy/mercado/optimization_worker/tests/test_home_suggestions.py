import unittest

from optimization_worker.home_suggestions import rank_suggestions, initial_queries, verify_sealed_queries


class HomeSuggestionTests(unittest.TestCase):
    def test_mercado_skirt_set_keeps_component_and_relaxes_features(self):
        from optimization_worker.home_suggestions import mercado_skirt_queries
        profile = dict(subtype='conjunto de top y falda larga', construction=['calado'],
                       defining_features=[], query_seeds=['conjunto mujer falda'],
                       selling_point_codes=['sleeveless','maxi_length'])
        ranked = rank_suggestions('womens_skirt_set', [
            dict(text='conjunto mujer', position=1), dict(text='conjunto con pantalones', position=2)], [])
        rows = mercado_skirt_queries(ranked, profile, ['conjunto de top corto y falda larga'])
        terms = [row['text'] for row in rows]
        for feature in ('top corto','sin mangas','falda larga calada'):
            self.assertIn(feature, terms[0])
        self.assertEqual(rows[0]['observed_text'], 'conjunto mujer')
        self.assertTrue(all('falda' in term and 'mujer' in term for term in terms))
        self.assertTrue(any('calada' in t and 'larga' not in t for t in terms))
        self.assertTrue(any('larga' in t and 'calada' not in t for t in terms))
        self.assertEqual(terms[-1], 'conjunto con falda para mujer')
        sparse = mercado_skirt_queries([], dict(profile, subtype='', query_seeds=[], construction=[],
                                                 selling_point_codes=[]), [])
        self.assertGreaterEqual(len(set(r['text'] for r in sparse)), 3)
        self.assertFalse(any('calada' in r['text'] for r in sparse))

    def test_progressive_shein_ends_at_category_and_audience(self):
        from optimization_worker.home_suggestions import progressive_shein_queries
        profile = dict(category_code='womens_skirt_set', category='women skirt set',
                       subtype='skirt set', query_seeds=['women skirt set'],
                       style=['romantic', 'elegant'], construction=['floral openwork lace'],
                       defining_features=[], selling_point_codes=['puff_sleeve', 'lace'],
                       selling_points=['puff sleeve', 'lace'])
        observed = dict(text='women skirt set elegant', observed_text='women skirt set elegant',
                        source='platform_suggestion', position=1)
        for evidence in ([], [observed]):
            rows = progressive_shein_queries(evidence, profile)
            terms = [r['text'] for r in rows]
            self.assertIn('floral', terms[0])
            self.assertIn('puff sleeve', terms[0])
            self.assertTrue(all('lace' in t for t in terms[:-1]))
            self.assertEqual(terms[-1], 'skirt set women')
            self.assertEqual(len(terms), len(set(terms)))
            self.assertLessEqual(len(terms[3:]), 6)
            self.assertGreater(len(terms), 4)
            self.assertEqual(any(r.get('observed_text') for r in rows), bool(evidence))

    def test_relevance_dedup_and_observed_order(self):
        observations=[{'text':'Conjunto mujer formal','position':1},
                      {'text':'Conjunto mujer falda blusa','position':2},
                      {'text':'conjunto MUJER falda blusa','position':3},
                      {'text':'conjunto mujer pantalon','position':4}]
        rows=rank_suggestions('womens_skirt_set',observations,[])
        self.assertEqual([r['text'] for r in rows],['Conjunto mujer falda blusa','Conjunto mujer formal'])
        self.assertTrue(all(r['source']=='platform_suggestion' for r in rows))

    def test_titles_match_plural_category_and_reject_conflicting_components(self):
        for category, good, bad in [
                ('dress','Vestidos mujer','Vestidos con pantalones'),
                ('womens_skirt_set','Conjuntos mujer faldas','Conjuntos mujer vestidos'),
                ('blouse','Blusas mujer','Blusas con faldas'),
                ('shoes','Zapato mujer','Zapatos con vestidos')]:
            observed = [dict(text=text,position=n) for n,text in enumerate([bad,good],1)]
            self.assertEqual([r['text'] for r in rank_suggestions(
                category, observed, [], match_spanish_plurals=True)], [good])

    def test_real_mexico_suggestions_reject_english_pants_for_skirt_set(self):
        observations=[{'text':'Conjunto mujer elegante','position':1},{'text':'Conjunto mujer casual','position':2},
                      {'text':'Conjunto mujer pants','position':3},{'text':'Conjunto mujer verano','position':4}]
        rows=rank_suggestions('womens_skirt_set',observations,[])
        self.assertEqual([row['text'] for row in rows],['Conjunto mujer elegante','Conjunto mujer casual','Conjunto mujer verano'])

    def test_fill_from_image_without_claiming_observation(self):
        result=initial_queries('conjunto mujer falda',[],['conjunto mujer falda calado','conjunto mujer falda elegante'])
        self.assertEqual([x['source'] for x in result],['category_anchor','image_fallback','image_fallback'])
        self.assertEqual(result[0]['text'],'conjunto mujer falda')

    def test_platform_source_requires_an_actual_ranked_observation(self):
        with self.assertRaises(ValueError):
            initial_queries('conjunto mujer falda',['conjunto mujer falda blusa'],[])
        with self.assertRaises(ValueError):
            initial_queries('conjunto mujer falda',[{'text':'conjunto mujer falda blusa','source':'image_fallback','position':1}],[])

    def test_insufficient_observed_or_image_terms_does_not_invent_queries(self):
        with self.assertRaises(ValueError):initial_queries('conjunto mujer falda',[],[])

    def test_plan_cannot_claim_unobserved_platform_suggestions(self):
        suggestions=rank_suggestions('womens_skirt_set',[{'text':'conjunto mujer falda blusa','position':2}],[])
        selected=initial_queries('conjunto mujer falda',suggestions,['conjunto mujer falda elegante'])
        self.assertTrue(verify_sealed_queries(selected,suggestions,['conjunto mujer falda elegante']))
        bad=[dict(x) for x in selected];bad[1]['text']='conjunto mujer falda formal'
        self.assertFalse(verify_sealed_queries(bad,suggestions,['conjunto mujer falda elegante']))

    def test_input_validation_and_unknown_category(self):
        with self.assertRaises(ValueError):rank_suggestions('womens_skirt_set',[{'text':'x','position':True}],[])
        self.assertEqual(rank_suggestions('unknown',[{'text':'conjunto mujer formal','position':1}],[]),[])

    def test_platform_suggestions_cover_supported_non_set_categories(self):
        for category,text in [('top','top mujer elegante'),('blouse','blusa mujer formal'),('jumpsuit','mono mujer elegante'),('skirt','falda mujer larga'),('coat','abrigo mujer formal')]:
            with self.subTest(category=category):
                self.assertEqual([row['text'] for row in rank_suggestions(category,[{'text':text,'position':1}],[])],[text])

    def test_dress_suggestions_cannot_mix_skirt_or_pants(self):
        rows=rank_suggestions('dress',[{'text':'vestido mujer largo','position':1},
                                      {'text':'vestido con pantalon','position':2}],[])
        self.assertEqual([x['text'] for x in rows],['vestido mujer largo'])

    def test_no_color_or_size_and_missing_evidence(self):
        items=[{'text':'conjunto mujer falda rosa','position':1},{'text':'conjunto mujer falda talla m','position':2}]
        self.assertEqual(rank_suggestions('womens_skirt_set',items,[]),[])

    def test_url_and_control_characters_are_not_search_terms(self):
        with self.assertRaises(ValueError):
            rank_suggestions('womens_skirt_set',[{'text':'conjunto mujer falda https://example.test','position':1}],[])
        with self.assertRaises(ValueError):
            initial_queries('conjunto mujer falda',[],['conjunto mujer falda\nmalicious'])


class ConstraintTests(unittest.TestCase):
    def test_shein_adds_only_missing_profile_terms(self):
        from optimization_worker.home_suggestions import constrained_suggestions
        profile = dict(query_language='en-US', category_code='womens_skirt_set', category='skirt set',
                       subtype='matching set', query_seeds=['skirt set'], style=['romantic', 'elegant'])
        raw = ["skirt set vacation", "women's skirt set elegant", "girls skirt set"]
        ranked = [dict(text=text, position=i, source='platform_suggestion') for i, text in enumerate(raw, 1)]
        actual = constrained_suggestions(ranked, profile)
        self.assertEqual([r['text'] for r in actual], ['skirt set vacation women romantic', raw[1]])
        self.assertEqual([(r['observed_text'], r['position']) for r in actual], [(raw[0], 1), (raw[1], 2)])

    def test_spanish_inflection_and_unknown_audience(self):
        from optimization_worker.home_suggestions import constrained_suggestions
        profile = dict(query_language='es-MX', category_code='blouse', category='blusa',
                       subtype='blusa', query_seeds=['blusa'], style=['romántico'])
        rows = [dict(text='blusas románticas'), dict(text='blusa de encaje')]
        self.assertEqual([r['text'] for r in constrained_suggestions(rows, profile)],
                         ['blusas románticas', 'blusa de encaje romántico'])

class TieredQueries(unittest.TestCase):
    def test_strict_to_broad_preserves_observed_phrase(self):
        from optimization_worker.home_suggestions import tiered_shein_queries
        profile=dict(selling_point_codes=['long_sleeve','midi_length'],query_seeds=['skirt set','two piece skirt set','skirt suit'])
        rows=tiered_shein_queries([dict(text='skirt set women elegant',observed_text='skirt set',position=1,source='platform_suggestion')],profile)
        self.assertEqual([r['added_attributes'] for r in rows],[['long sleeve','midi'],['long sleeve'],['midi'],[]])
        self.assertTrue(all(r['observed_text']=='skirt set' for r in rows))

    def test_mercado_uses_confirmed_spanish_sleeve_term(self):
        from optimization_worker.home_suggestions import tiered_shein_queries
        profile=dict(query_language='es-MX',category_code='womens_dress',category='vestido',subtype='vestido',
                     style=['elegante'],selling_point_codes=['long_sleeve','midi_length'],query_seeds=['vestido'])
        rows=tiered_shein_queries([dict(text='vestido mujer elegante',observed_text='vestido')],profile)
        self.assertEqual([row['added_attributes'] for row in rows],
                         [['manga larga','midi'],['manga larga'],['midi'],[]])
