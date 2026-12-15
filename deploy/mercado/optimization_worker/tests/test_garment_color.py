import json
import unittest
from importlib import import_module

from optimization_worker.detail_link_receipt import parse_detail_link
from optimization_worker.domain import _domain

resolve_color = import_module(_domain.__name__ + '.garment_color').resolve_color

DIRECT = 'https://articulo.mercadolibre.com.mx/MLM-2450456013-vestido'
CATALOG = 'https://www.mercadolibre.com.mx/vestido/up/MLMU998?wid=MLM2450456013'
SHEIN = 'https://us.shein.com/Dress-p-801.html'
TEMU = 'https://www.temu.com/goods.html?goods_id=98'


def sample(url, *, black=False):
    target = parse_detail_link(url)
    platform = target['platform']
    options = [
        dict(id='11', name='Azul', sku_ids=['501', '502'], spec_ids=['11', '111']),
        dict(id='22', name='Negro', sku_ids=['503'], spec_ids=['22', '222']),
    ]
    selected = options[int(black)]
    host = {'mercado-libre-mx': 'http2.mlstatic.com', 'shein-us': 'img.ltwebstatic.com',
            'temu': 'img.kwcdn.com'}[platform]
    images = [f'https://{host}/product/{selected["id"]}/{side}.jpg' for side in ('front', 'back')]
    evidence = dict(item=target['item'], listing=target['listing'], selected_id=selected['id'],
                    selected_name=selected['name'], options=options,
                    matched_selectors=target['selectors'], images=images)
    if platform == 'temu':
        observation = dict(item='98', selectors=target['selectors'], images=images.copy())
    else:
        detail = url.split('?')[0]
        observation = dict(identity=platform + ':' + target['item'], detail_url=detail,
                           variant=json.dumps([detail, target['selectors'], ['Color: ' + selected['name']]]),
                           photos=[dict(order=i, thumbnail=src, source=src) for i, src in enumerate(images)])
    return target, dict(href=url, listing=target['listing'], observation=observation, color_evidence=evidence)


class GarmentColorTests(unittest.TestCase):
    def test_listing_alias_size_and_color(self):
        direct = resolve_color(*sample(DIRECT + '?color=Azul&size=M'))
        catalog = resolve_color(*sample(CATALOG + '&color_id=11'))
        larger = resolve_color(*sample(DIRECT + '?size=L&sku=502'))
        black = resolve_color(*sample(DIRECT + '?searchVariation=503', black=True))
        self.assertEqual(direct['item_key'], 'MLM2450456013')
        self.assertEqual(direct['item_key'], catalog['item_key'])
        self.assertEqual(direct['color_key'], catalog['color_key'])
        self.assertEqual(direct['color_key'], larger['color_key'])
        self.assertEqual(larger['sku'], '502')
        self.assertEqual(direct['color_key'], 'id:11')
        self.assertEqual(black['color_key'], 'id:22')
        self.assertNotEqual(direct['images'], black['images'])

    def test_ambiguous_selection(self):
        for query in ('', '?size=M', '?color=Negro', '?color=Azul&sku=503', '?sku=501&sku=502',
                      '?color_id=11&color_id=22', '?searchVariation=999'):
            with self.subTest(query=query), self.assertRaises(ValueError):
                resolve_color(*sample(DIRECT + query))

        for fault in ('redirect', 'images', 'order', 'names', 'id', 'selector', 'listing', 'item',
                      'variant', 'missing', 'invalid'):
            target, receipt = sample(CATALOG + '&color=Azul')
            evidence = receipt['color_evidence']
            if fault == 'redirect':
                receipt['href'] = CATALOG
            elif fault == 'images':
                evidence['images'][1] = 'https://http2.mlstatic.com/product/22/back.jpg'
            elif fault == 'order':
                evidence['images'].reverse()
            elif fault == 'names':
                evidence['options'][1]['name'] = ' Azul '
            elif fault == 'id':
                evidence['selected_id'] = '22'
            elif fault == 'selector':
                evidence['matched_selectors'] = []
            elif fault == 'listing':
                evidence['listing'] = receipt['listing'] = 'MLM1'
            elif fault == 'item':
                evidence['item'] = 'MLMU1'
            elif fault == 'variant':
                receipt['observation']['variant'] = receipt['observation']['variant'].replace('Color: Azul', 'Color: Negro')
            elif fault == 'missing':
                del receipt['color_evidence']
            elif fault == 'invalid':
                evidence['options'][0]['sku_ids'] = [True]
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                resolve_color(target, receipt)

    def test_single_color_without_id_preserves_original_name(self):
        target, receipt = sample(SHEIN)
        evidence = receipt['color_evidence']
        evidence['options'] = [evidence['options'][0]]
        evidence['selected_id'] = evidence['options'][0]['id'] = ''
        evidence['selected_name'] = evidence['options'][0]['name'] = ' Cafe\u0301 '
        receipt['observation']['variant'] = json.dumps([SHEIN, [], ['Color: Café']])
        color = resolve_color(target, receipt)
        self.assertEqual(color['color_name'], ' Cafe\u0301 ')
        self.assertEqual(color['color_key'], 'value:Café')
        self.assertEqual(color['item_key'], '801')
        self.assertEqual(color['platform'], 'shein-us')
        self.assertEqual(color['sku'], '')
        self.assertEqual(color['evidence'], evidence)
        evidence['options'].append(dict(id='', name='Café', sku_ids=[], spec_ids=[]))
        with self.assertRaises(ValueError):
            resolve_color(target, receipt)

    def test_temu_color_specs_and_sku_must_agree(self):
        cover = 'https://img.kwcdn.com/product/11/front.jpg'
        target, receipt = sample(TEMU + '&spec_ids=11,90&spec_gallery_id=111&sku_id=501&top_gallery_url=' + cover)
        color = resolve_color(target, receipt)
        self.assertEqual(color['item_key'], '98')
        self.assertEqual(color['sku'], '501')
        self.assertEqual(color['images'][0], cover)
        for query in ('spec_id=90', 'top_gallery_url=' + cover, 'spec_ids=11,22',
                      'spec_id=11&spec_gallery_id=222', 'spec_id=11&sku_id=503',
                      'spec_id=11&top_gallery_url=' + cover.replace('11', '22')):
            with self.subTest(query=query), self.assertRaises(ValueError):
                resolve_color(*sample(TEMU + '&' + query))

    def test_sku_must_map_uniquely(self):
        target, receipt = sample(SHEIN + '?sku_code=501')
        self.assertEqual(resolve_color(target, receipt)['color_key'], 'id:11')
        receipt['color_evidence']['options'][1]['sku_ids'].append('501')
        with self.assertRaises(ValueError):
            resolve_color(target, receipt)

    def test_gallery_must_belong_to_same_platform(self):
        target, receipt = sample(SHEIN + '?color=Azul')
        observed = receipt['observation']
        imposter = 'https://www.temu.com/dress-g-801.html'
        observed['detail_url'] = imposter
        observed['variant'] = observed['variant'].replace(SHEIN, imposter)
        with self.assertRaises(ValueError):
            resolve_color(target, receipt)

    def test_mercado_swatch_label_not_size(self):
        target, receipt = sample(DIRECT + '?searchVariation=501')
        observed = receipt['observation']
        observed['variant'] = observed['variant'].replace('Color: Azul', 'Botón 1 de 2, Seleccionado, Azul')
        self.assertEqual(resolve_color(target, receipt)['color_key'], 'id:11')
        observed['variant'] = observed['variant'].replace('Botón 1 de 2', 'Talla')
        with self.assertRaises(ValueError):
            resolve_color(target, receipt)

    def test_mercado_single_color_requires_complete_swatch_list(self):
        target, receipt = sample(DIRECT)
        receipt['color_evidence']['options'].pop()
        observed = receipt['observation']
        observed['variant'] = observed['variant'].replace('Color: Azul', 'Botón 1 de 2, Seleccionado, Azul')
        with self.assertRaises(ValueError):
            resolve_color(target, receipt)
        observed['variant'] = observed['variant'].replace('Botón 1 de 2', 'Botón 1 de 1')
        self.assertEqual(resolve_color(target, receipt)['color_key'], 'id:11')
