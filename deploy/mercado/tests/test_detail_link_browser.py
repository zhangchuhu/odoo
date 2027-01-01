"""Offline Chrome gallery integration: real DOM, synthetic listings, no marketplace requests."""
from importlib import import_module
import io
import json
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from optimization_worker import detail_link_worker as worker
from PIL import Image
from playwright.sync_api import sync_playwright, Error

from optimization_worker.detail_link_receipt import parse_detail_link
from optimization_worker.direct_gallery import gallery_event
from optimization_worker.domain import _domain

resolve_color = import_module(_domain.__name__ + '.garment_color').resolve_color
WORKER = Path(__file__).resolve().parents[1]/'optimization_worker'


class LinkBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = sync_playwright().start()
        cls.browser = cls.api.chromium.launch(channel='chrome')
        output = io.BytesIO()
        Image.new('RGB',(540,540)).save(output,'PNG')
        cls.photo = output.getvalue()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.api.stop()

    def read(self, platform, url, item, body, listing='', selectors=None, relay=False, garment=False, capture_mode=None):
        folder = WORKER/('shein_extension' if platform in ('shein-us', 'shein-mx') else 'chrome_extension')
        script='\n'.join(p.read_text() for p in (folder/'gallery_visible.js',folder/'direct_gallery.js',folder/'detail_link_read.js'))
        if platform in ('shein-us', 'shein-mx'):
            script = (folder/'home_sales.js').read_text()+'\n'+script
        if platform == 'temu':
            script = (folder/'temu_detail.js').read_text()
        page=self.browser.new_page()
        try:
            def route(r):
                if r.request.resource_type=='document':
                    r.fulfill(body='<h1>Test item</h1>'+body,content_type='text/html; charset=utf-8')
                else:
                    r.fulfill(body=self.photo,content_type='image/png')
            page.route('**/*',route)
            page.goto(url)
            if relay:
                return self.relay(page,folder,script,dict(platform=platform,item=item,listing=listing,selectors=selectors,garment=garment,capture_mode=capture_mode))
            return page.evaluate('async t=>{'+script+'\nreturn readDetailLink(t)}',
                                 dict(platform=platform,item=item,listing=listing,selectors=selectors or [],garment=garment,capture_mode=capture_mode))
        finally:
            page.close()

    def relay(self, page, folder, script, target):
        # Exercise the trusted panel click and the real background relay. Only
        # Chrome's extension transport and native host are replaced.
        page.evaluate("""target => {
            let listener;
            chrome.runtime = {
                id:'collector', onMessage:{addListener:fn => listener=fn},
                sendMessage:msg => new Promise(resolve => listener(msg, {
                    id:'collector', frameId:0, tab:{id:4,windowId:2}, url:location.href
                },resolve)),
                sendNativeMessage: async (_,msg) => {
                    if (msg.operation==='detail_link_target') return {ok:true,target,epoch:'abc'};
                    window.receipt=msg;
                    return {ok:true};
                }
            };
        }""", target)
        page.add_script_tag(content=script+'\n'+(folder/'detail_link_background.js').read_text()
                            +'\n'+(folder/'detail_link_panel.js').read_text())
        page.locator('aside').click(position={'x':10, 'y':10})
        page.wait_for_function('window.receipt',timeout=4000)
        receipt = page.evaluate('window.receipt')
        self.assertEqual((receipt['epoch'],receipt['tab_id'],receipt['window_id']),('abc',4,2))
        self.assertEqual(receipt['attempt'],'f'*32)
        return receipt['data']

    @staticmethod
    def shein_gallery(front, back):
        # The reader clicks each thumbnail and expects one active slide.
        return f"""<div class="product-intro__gallery"><img id="slide" src="{front}">
          <ul class="one-picture__thumbs" onclick="document.querySelector('#slide').src=event.target.closest('li').querySelector('img').src">
          <li><img width="40" src="{front}"></li>
          <li><img width="40" src="{back}"></li></ul></div>"""

    def color_page(self, platform, color='Azul', size='M', query=None, fault=None):
        code = '11' if color == 'Azul' else '22'
        other = '22' if code == '11' else '11'
        size_id = '90' if size == 'M' else '91'
        sku = code + size_id
        host = {'temu':'img.kwcdn.com','shein-us':'img.sheincdn.com',
                'mercado-libre-mx':'http2.mlstatic.com'}[platform]
        def image(key, side='front'):
            return f'https://{host}/product/{key}/{side}.jpg'
        front,back = image(code),image(code,'back')
        colors = [('11','Azul'),('22','Negro')]
        if fault == 'single':
            colors = colors[:1]
        def checked(key):
            return 'true' if key == code and fault != 'lost' else 'false'
        if platform == 'temu':
            url = 'https://www.temu.com/test-g-98.html'
            default = f'spec_ids={code},{size_id}&spec_gallery_id=1{code}&sku_id={sku}&top_gallery_url={front}'
            body = ''.join(f'<div role="radio" aria-label="Product image {i} of 2"><img src="{src}"></div>'
                           for i,src in enumerate([front,back],1))
            body += '<div role="radiogroup" aria-label="Color">'+''.join(
                f'<div role="radio" aria-label="{name}" aria-checked="{checked(key)}" '
                f'aria-setsize="{len(colors)}" data-spec-id="{key}" data-spec-gallery-id="1{key}" '
                f'data-sku-id="{key}{size_id}"><img src="{image(key)}"></div>' for key,name in colors)+'</div>'
            body += f'''<div role="radiogroup" aria-label="Size"><button role="radio"
                aria-checked="true" data-spec-id="{size_id}">{size}</button></div>'''
        elif platform == 'shein-us':
            url = 'https://us.shein.com/Test-p-801.html'
            default = f'color_id={code}&sku_code={sku}&size={size}'
            group = {'@type':'ProductGroup','url':url,'color':color,'image':[front,back],
                     'variesBy':['https://schema.org/size'],
                     'hasVariant':[{'@type':'Product','size':size,'sku':sku}]}
            body = f'''<script type="application/ld+json">{json.dumps(group)}</script>
                <div class="product-intro__color-title">Color: {color}</div>
                {self.shein_gallery(front, back)}
                <div class="product-intro__size"><button role="radio" aria-checked="true">{size}</button></div>'''
            body += '<div class="product-intro__color">'+''.join(
                f'<button role="radio" aria-label="{name}" aria-checked="{checked(key)}" '
                f'aria-setsize="{len(colors)}" data-color-id="{key}"><img src="{image(key)}"></button>' for key,name in colors)+'</div>'
        else:
            url = 'https://www.mercadolibre.com.mx/test/up/MLMU998'
            default = f'wid=MLM2450456013&searchVariation={sku}&size={size}'
            body = f'''<meta itemprop="sku" content="MLM2450456013">
                <div class="ui-pdp-variations"><button aria-checked="true" aria-label="Talla: {size}"></button></div>
                <div class="ui-pdp-gallery"><button aria-label="Imagen 1 de 2"><img src="{front}"></button>
                <button aria-label="Imagen 2 de 2"><img src="{back}"></button>
                <div class="ui-pdp-gallery__figure"><img class="ui-pdp-gallery__figure__image" src="{front}"
                onclick="document.querySelector('.pswp').style.display='block'"></div></div>
                <div class="pswp pswp--open" style="display:none;position:fixed;inset:0;background:white">
                <div class="pswp__item" style="position:absolute;inset:0"><img class="pswp__img" src="{front}"></div>
                <span class="pswp__counter">1 / 2</span>
                <button class="pswp__button--arrow--next" onclick="document.querySelector('.pswp__counter').textContent='2 / 2';
                    document.querySelector('.pswp__img').src='{back}'">Next</button></div>'''
            body += '<div class="ui-pdp-outside_variations" aria-label="Color">'
            for i,(key,name) in enumerate(colors,1):
                selected = checked(key)=='true'
                body += f'''<a class="ui-pdp-outside_variations__thumbnails__item{'--SELECTED' if selected else ''}"
                    aria-label="Botón {i} de {len(colors)}, {'Seleccionado, ' if selected else ''}{name}"
                    data-variation-id="{key}{size_id}" data-color-id="{key}"><img src="{image(key)}"></a>'''
            body += '</div>'
        if fault == 'mixed':
            body = body.replace(back,image(other))
        url += '?' + (default if query is None else query) + '#odoo-detail-link='+'f'*32
        return url,body,[front,back],image(other)

    def test_selected_color_receipts(self):
        for platform in ('temu','shein-us','mercado-libre-mx'):
            for color,size,key in [('Azul','M','11'),('Azul','L','11'),('Negro','M','22')]:
                with self.subTest(platform=platform,color=color,size=size):
                    url,body,images,other = self.color_page(platform,color,size)
                    target = parse_detail_link(url)
                    receipt = self.read(**target,url=url,body=body,relay=True)
                    self.assertIn('color_evidence',receipt)
                    evidence = receipt['color_evidence']
                    self.assertEqual(evidence['images'],images)
                    self.assertNotIn(other,evidence['images'])
                    self.assertEqual([o['name'] for o in evidence['options']],['Azul','Negro'])
                    resolved = resolve_color(target,receipt)
                    self.assertEqual(resolved['color_key'],'id:'+key)
                    self.assertEqual(resolved['color_name'],color)
                    if platform!='temu':
                        event = gallery_event(platform+':'+target['item'],receipt['observation'])
                        self.assertEqual(event['manifest']['images'],images)
            with self.subTest(platform=platform,only_color=True):
                url,body,images,_ = self.color_page(platform,query='',fault='single')
                target = parse_detail_link(url)
                receipt = self.read(**target,url=url,body=body)
                self.assertIn('color_evidence',receipt)
                self.assertEqual(resolve_color(target,receipt)['images'],images)

    def test_shein_waits_for_color_controls(self):
        url,body,_,_ = self.color_page('shein-us',query='')
        before,swatches = body.split('<div class="product-intro__color">')
        alternate = before.replace('<div class="product-intro__color-title">Color: Azul</div>',
            '<div class="main-sales-attr__header"><h2 class="color-block">'
            '<span class="title">Color:</span><span class="sub-title">Azul</span></h2></div>')
        layout = alternate.replace('</h2></div>', '</h2>' + swatches)
        for phase,html in [('delayed',before), ('heading',alternate), ('multiple',layout)]:
            with self.subTest(phase=phase):
                receipt = self.read(**parse_detail_link(url),url=url,body=html)
                self.assertNotIn('color_evidence',receipt)
        selected = url.replace('?#','?color_id=11#')
        target = parse_detail_link(selected)
        receipt = self.read(**target,url=selected,body=layout)
        self.assertEqual(resolve_color(target,receipt)['color_key'],'id:11')
        self.assertEqual(len(receipt['color_evidence']['options']),2)

    def test_unverified_axis_or_count(self):
        url,body,_,_ = self.color_page('mercado-libre-mx')
        sizes = body.replace('aria-label="Color"', 'aria-label="Talla"').replace('Azul','M').replace('Negro','L')
        sizes = sizes.replace('data-color-id','data-size-id')
        with self.subTest(platform='mercado-libre-mx'):
            self.assertNotIn('color_evidence',self.read(**parse_detail_link(url),url=url,body=sizes))

        url,body,_,_ = self.color_page('shein-us',query='',fault='single')
        for count in ('', 'aria-setsize="2"'):
            with self.subTest(platform='shein-us',count=count):
                truncated = body.replace('aria-setsize="1"',count)
                self.assertNotIn('color_evidence',self.read(**parse_detail_link(url),url=url,body=truncated))

    def test_conflicting_dom_and_navigation(self):
        url,body,images,other = self.color_page('shein-us',query='color=Azul')
        body = body.replace(f'data-color-id="11"><img src="{images[0]}"', f'data-color-id="11"><img src="{other}"')
        with self.subTest(platform='shein-us'):
            self.assertNotIn('color_evidence',self.read(**parse_detail_link(url),url=url,body=body))

        url,body,_,_ = self.color_page('mercado-libre-mx')
        with self.assertRaisesRegex(Error,'无法从页面核对'):
            self.read(**parse_detail_link(url),url=url.replace('searchVariation=1190','searchVariation=2290'),body=body)

    def test_unverified_colors(self):
        for platform,conflict,size_only in (
            ('temu','spec_id=11&sku_id=2290','spec_ids=90'),
            ('shein-us','color=Azul&sku_code=2290','size=M'),
            ('mercado-libre-mx','searchVariation=2290','size=M'),
        ):
            for query,fault in [('',None),(size_only,None),(None,'lost'),(conflict,None),(None,'mixed')]:
                with self.subTest(platform=platform,query=query,fault=fault):
                    url,body,_,_ = self.color_page(platform,query=query,fault=fault)
                    target = parse_detail_link(url)
                    try:
                        receipt = self.read(**target,url=url,body=body)
                    except Error as exc:
                        self.assertRegex(str(exc),'无法从页面核对|当前选中规格无法核对')
                    else:
                        self.assertNotIn('color_evidence',receipt)
                        with self.assertRaises(ValueError):
                            resolve_color(target,receipt)

    def test_temu_visible_swatch_without_spec_attributes(self):
        # The storefront can render a separate colour caption and plain
        # radio siblings, without a radiogroup or per-option platform IDs.
        front = 'https://img.kwcdn.com/product/fancy/front.jpg'
        other = 'https://img.kwcdn.com/product/fancy/other.jpg'
        back = 'https://img.kwcdn.com/product/fancy/back.jpg'
        query = f'spec_gallery_id=311&spec_id=11&spec_ids=11%2C90&top_gallery_url={front}'
        body = f"""<div role="radio" aria-label="Product image 1 of 2" aria-checked="true"><img src="{front}"></div>
            <div role="radio" aria-label="Product image 2 of 2"><img src="{back}"></div>
            <div><div><div><span>Color<!-- -->: <em>Apricot</em></span></div></div>
            <div><div role="radio" aria-label="White" aria-checked="false"><img alt="White" src="{other}"></div>
            <div role="radio" aria-label="Apricot" aria-checked="true">
            <img alt="Apricot" src="{front}?imageMogr2/thumbnail/180"></div></div></div>
            <div>Size: Asian One-size</div>"""

        def read(html, params, relay=False):
            url = 'https://www.temu.com/mx-en/test-g-98.html?' + params + '#odoo-detail-link=' + 'f'*32
            target = parse_detail_link(url)
            return target, self.read(**target, url=url, body=html, relay=relay)

        result = resolve_color(*read(body, query, relay=True))
        self.assertEqual(result['color_key'], 'value:Apricot')
        self.assertEqual(result['images'], [front, back])
        self.assertEqual(resolve_color(*read(body, query.replace('C90', 'C91')))['color_key'], 'value:Apricot')
        for fault, html, params in (
            ('size', body.replace('Color', 'Size'), query),
            ('caption', body.replace('<em>Apricot', '<em>White'), query),
            ('multiple', body.replace('aria-checked="false"', 'aria-checked="true"'), query),
            ('mixed', body.replace(back, other), query),
            ('cover', body.replace(front+'?', other+'?'), query),
            ('ambiguous', body.replace('White', 'Apricot'), query),
            ('mismatched ID', body.replace('aria-label="Apricot"', 'aria-label="Apricot" data-spec-id="22"'), query),
            ('no anchor', body, query.split('&top_gallery_url')[0]),
            ('size only', body, 'spec_ids=90&top_gallery_url='+front),
            ('unverified sku', body, query+'&sku_id=999'),
        ):
            with self.subTest(fault=fault):
                target, receipt = read(html, params)
                self.assertNotIn('color_evidence', receipt)
                with self.assertRaises(ValueError):
                    resolve_color(target, receipt)

    def test_temu_numbered_gallery_only(self):
        url = 'https://www.temu.com/mx-en/test-g-601099848512931.html'
        photos = ['https://img.kwcdn.com/product/fancy/'+str(i)+'.jpg' for i in (1,2)]
        body = ''.join(f'<div role="radio" aria-label="Product image {i} of 2"><img src="{src}?resize=100"></div>'
                       for i,src in enumerate(photos,1)) + '<img src="https://img.kwcdn.com/product/ad.jpg">'
        body += '<div>4.5K+ sold</div><button aria-label="4.8 out of five stars">4.8</button><div>MX$298.37</div><div>MX$722.00</div><div>Color: White</div><div>439 reviews</div>'
        result = self.read('temu',url,'601099848512931',body)
        self.assertEqual(result['observation']['images'],photos)
        self.assertEqual(result['metadata'],dict(title='Test item',price_display='MX$298.37',sold_display='4.5K+ sold',rating_display='4.8',reviews_display='439'))
        for invalid in (body.replace('2 of 2','3 of 3'), body.replace('img.kwcdn.com','bad.test'), body.replace(photos[1],photos[0])):
            with self.assertRaises(Error):
                self.read('temu',url,'601099848512931',invalid)

    def test_temu_video_cover_requires_selected_variant(self):
        cover = 'https://img.kwcdn.com/product/fancy/cover.jpg'
        photo = 'https://img.kwcdn.com/product/fancy/photo.jpg'
        url = 'https://www.temu.com/mx-en/test-g-601101750141879.html?top_gallery_url='+cover
        video = f'<div role="radio" aria-label="Product video 1 of 1" aria-checked="true"><img src="{cover}?resize=80"></div>'
        variant = f'<div role="radio" aria-label="Black+Multicolor" aria-checked="true"><img src="{cover}"></div>'
        gallery = f'<div role="radio" aria-label="Product image 1 of 1"><img src="{photo}"></div>'
        def read(body):
            return self.read('temu',url,'601101750141879',body+gallery)['observation']['images']
        self.assertEqual(read(video+variant), [cover,photo])
        for invalid in (video, variant, video+variant.replace('true','false'), video.replace(cover,photo)+variant):
            with self.assertRaisesRegex(Error, '规格首图'):
                read(invalid)

    def test_shein_bound_photos(self):
        one,two=('https://img.sheincdn.com/'+s+'.png' for s in ('one','two'))
        body=f"""<div class="product-intro__color-title">Color: Brown</div>
          {self.shein_gallery(one, two)}"""
        body += '<div id="productMainPriceId">$12.99</div><div class="product-intro__head-reviews-text">(100+ Reviews)</div><button class="product-intro__head-reviews-btn" aria-label="Average Rating 4.9">4.9</button>'
        data=self.read('shein-us','https://us.shein.com/Test-p-419690883.html','419690883',body)
        self.assertEqual(data['metadata']['rating_display'],'4.9')
        self.assertEqual(data['metadata']['reviews_display'],'100+')
        self.assertEqual(data['metadata']['price_display'],'USD 12.99')
        self.assertEqual([p['source'] for p in data['observation']['photos']],[one,two])
        self.assertEqual(json.loads(data['observation']['variant'])[2],['Color: Brown'])
        url = 'https://www.shein.com.mx/Vestido-p-419690883.html#odoo-detail-link='+'f'*32
        data = self.read('shein-mx', url, '419690883', body.replace('$12.99','MX$199.00')
                         .replace('Reviews', 'Reseñas').replace('Average Rating', 'Valoración media'),
                         relay=True, capture_mode='current_gallery')
        self.assertEqual(data['metadata']['price_display'], 'MXN 199.00')
        self.assertEqual(data['metadata']['rating_display'], '4.9')
        self.assertEqual(data['metadata']['reviews_display'], '100+')
        observation = data['observation']
        event = gallery_event('shein-mx:419690883', observation)
        self.assertEqual(event['manifest']['images'], [one,two])
        for key in ('detail_url','variant'):
            with self.assertRaises(ValueError):
                gallery_event('shein-mx:419690883', dict(observation, **{
                    key: observation[key].replace('www.shein.com.mx','us.shein.com')}))

    def test_mercado_fixed_color(self):
        _, body, images, _ = self.color_page('mercado-libre-mx')
        body = body.split('<div class="ui-pdp-outside_variations"')[0]
        body = body.replace('<div class="ui-pdp-variations"><button aria-checked="true" aria-label="Talla: M"></button></div>', '')
        color = """<div class="ui-pdp-outside_variations__picker">
            <p class="ui-pdp-outside_variations__title"><span class="ui-pdp-outside_variations__title__label">Color:</span><span class="ui-pdp-outside_variations__title__value">Azul</span></p></div>"""
        size = """<div class="ui-pdp-outside_variations__picker">
            <p class="ui-pdp-outside_variations__title"><span class="ui-pdp-outside_variations__title__label">Talla:</span><span class="ui-pdp-outside_variations__title__value">Elige</span></p>
            <button aria-label="Botón 1 de 4, M">M</button></div>"""
        body += '<div class="ui-pdp-outside_variations">' + color + size + '</div>'
        url = ('https://articulo.mercadolibre.com.mx/MLM-2450456013-test-_JM?searchVariation=1234'
               '&gallery_type=grid#polycard_client%3Drecommendations&odoo-detail-link=' + 'f'*32)
        target = parse_detail_link(url)
        with self.assertRaisesRegex(Error, '当前选中规格无法核对'):
            self.read(**target, url=url, body=body)
        for html, name in [(body, 'Azul'), (body.replace(color, ''), None)]:
            receipt = self.read(**target, url=url, body=html, garment=True, relay=True)
            self.assertNotIn('color_evidence',receipt)
            self.assertEqual(receipt['metadata'].get('color_name'), name)
            self.assertEqual(gallery_event('mercado-libre-mx:' + target['item'], receipt['observation'])['manifest']['images'], images)

        # #29: direct listing, no URL selectors, a fixed colour and unselected sizes.
        direct = 'https://articulo.mercadolibre.com.mx/MLM-4545624318-test-_JM'
        html = body.replace('2450456013','4545624318').replace('Azul','Rosa')
        marker = '#odoo-detail-link=' + 'f'*32
        self.check_current_gallery(direct+marker, html, images, 'observed', 'Rosa')
        self.check_current_gallery(url, body, images, 'observed', 'Azul')
        fixed = url.replace('searchVariation=1234', 'attributes=COLOR_SECONDARY_COLOR%3AQXp1bA%3D%3D')
        self.check_current_gallery(fixed, body, images, 'observed', 'Azul')
        self.check_current_gallery(fixed, body.replace('Azul', 'Rojo'), images, 'mismatch', 'Rojo')
        self.check_current_gallery(fixed, body.replace(color, ''), images, 'unknown', None)

    def check_current_gallery(self, url, body, images, status=None, color=None):
        target = parse_detail_link(url)
        job = SimpleNamespace(destination='bestseller', target=target)
        receipt = self.read(**target, capture_mode='current_gallery', url=url, body=body, relay=True)
        self.assertNotIn('color_evidence', receipt)
        with patch.object(worker, 'capture', return_value=receipt):
            sources, variant, meta = worker.observe(job, None)
        self.assertEqual(sources, images)
        self.assertEqual(variant, dict(scope='product', options=[], listing=target['listing']))
        if status:
            self.assertEqual(meta['color_status'], status)
            self.assertEqual(meta.get('color_name'), color)
        with patch.object(worker,'capture',return_value=dict(receipt,listing='MLM12345')):
            with self.assertRaises(ValueError):
                worker.observe(job, None)

    def test_current_gallery_ignores_color_anchors(self):
        for platform in ('temu','shein-us','mercado-libre-mx'):
            url, body, images, other = self.color_page(platform)
            with self.subTest(platform=platform):
                url = url.replace('top_gallery_url='+images[0], 'top_gallery_url='+other)
                url = url.replace('color_id=11','color=Negro').replace('searchVariation=1190','searchVariation=2290')
                self.check_current_gallery(url, body, images)

    def test_current_gallery_without_color_or_size(self):
        for platform, boundary in [('temu','<div role="radiogroup"'),('shein-us','<div class="product-intro__size">')]:
            url, body, images, _ = self.color_page(platform, query='')
            body = body.split(boundary)[0]
            if platform == 'shein-us':
                body = '<div class="product-intro__gallery">' + body.split('<div class="product-intro__gallery">')[1]
            with self.subTest(platform=platform):
                self.check_current_gallery(url, body, images, 'unknown', None)
        url, body, images, _ = self.color_page('temu')
        for broken in (body.replace('2 of 2','3 of 3'),body.replace(images[1],images[0])):
            with self.assertRaises(Error):
                self.read(**parse_detail_link(url), capture_mode='current_gallery', url=url, body=broken)

    def test_company_gallery_does_not_require_color_mapping_or_swatch_match(self):
        for platform in ('mercado-libre-mx','temu','shein-us'):
            url,body,images,other = self.color_page(platform)
            if platform == 'mercado-libre-mx':
                url = url.replace('searchVariation=1190','searchVariation=2290')
                pos = body.index('data-variation-id=')
                body = body[:pos]+body[pos:].replace(images[0],other,1)
            elif platform == 'temu':
                url = url.replace('top_gallery_url='+images[0], 'top_gallery_url='+other)
            else:
                url = url.replace('color_id=11','color_id=22')
            with self.subTest(platform=platform):
                receipt = self.read(**parse_detail_link(url), url=url, body=body, garment=True)
                self.assertNotIn('color_evidence',receipt)
                obs = receipt['observation']
                self.assertEqual(obs.get('images') or [p['source'] for p in obs['photos']],images)

    def test_mercado_rendered_listing_and_viewer(self):
        photo='https://http2.mlstatic.com/one.png'
        listing='MLM3892034031'
        body=f"""<meta itemprop="sku" content="{listing}"><div class="ui-pdp-gallery">
            <button aria-label="Imagen 1 de 1">1</button><div class="ui-pdp-gallery__figure">
            <img class="ui-pdp-gallery__figure__image" src="{photo}" onclick="document.querySelector('.pswp').style.display='block';location.hash='gid=1&amp;pid=1'"></div></div>
            <div class="pswp pswp--open" style="display:none;position:fixed;inset:0;background:white">
            <div class="pswp__item" style="position:absolute;inset:0"><img class="pswp__img" src="{photo}"></div>
            <span class="pswp__counter">1 / 1</span></div>"""
        args=('mercado-libre-mx','https://www.mercadolibre.com.mx/test/up/MLMU6100402959','MLMU6100402959',body)
        self.assertEqual(self.read(*args,listing)['observation']['photos'][0]['source'],photo)
        swatch = '<a class="ui-pdp-outside_variations__thumbnails__item--SELECTED" aria-label="Botón 3 de 10, Seleccionado, morado"><img src="'+photo+'"></a>'
        def collect(url, color):
            return self.read(args[0],args[1]+url,args[2],body+color,listing,[['searchVariation','123']])
        collect('?searchVariation=123',swatch)
        for url,color in [('?searchVariation=123',swatch.replace('one.png','two.png')),
                          ('?searchVariation=124',swatch), ('?searchVariation=123','')]:
            with self.assertRaisesRegex(Error,'无法从页面核对'):
                collect(url,color)
        with self.assertRaisesRegex(Error,'指定刊登未匹配'):
            self.read(*args,'MLM9')


if __name__=='__main__':
    unittest.main()
