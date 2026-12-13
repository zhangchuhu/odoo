"""Offline Chrome gallery integration: real DOM, synthetic listings, no marketplace requests."""
import io
import json
from pathlib import Path
import unittest
from PIL import Image
from playwright.sync_api import sync_playwright, Error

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

    def read(self, platform, url, item, body, listing='', selectors=None):
        folder = WORKER/('shein_extension' if platform=='shein-us' else 'chrome_extension')
        script='\n'.join(p.read_text() for p in (folder/'gallery_visible.js',folder/'direct_gallery.js',folder/'detail_link_read.js'))
        if platform == 'shein-us':
            script = (folder/'home_sales.js').read_text()+'\n'+script
        if platform == 'temu':
            script = (folder/'temu_detail.js').read_text()
        page=self.browser.new_page()
        try:
            def route(r):
                if r.request.resource_type=='document':
                    r.fulfill(body='<h1>Test item</h1>'+body,content_type='text/html')
                else:
                    r.fulfill(body=self.photo,content_type='image/png')
            page.route('**/*',route)
            page.goto(url)
            return page.evaluate('async t=>{'+script+'\nreturn readDetailLink(t)}',
                                 dict(platform=platform,item=item,listing=listing,selectors=selectors or []))
        finally:
            page.close()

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
          <div class="product-intro__gallery"><img src="{one}"><img src="{two}">
          <ul class="one-picture__thumbs"><li><img width="40" src="{one}"></li>
          <li><img width="40" src="{two}"></li></ul></div>"""
        body += '<div id="productMainPriceId">$12.99</div><div class="product-intro__head-reviews-text">(100+ Reviews)</div><button class="product-intro__head-reviews-btn" aria-label="Average Rating 4.9">4.9</button>'
        data=self.read('shein-us','https://us.shein.com/Test-p-419690883.html','419690883',body)
        self.assertEqual(data['metadata']['rating_display'],'4.9')
        self.assertEqual(data['metadata']['reviews_display'],'100+')
        self.assertEqual(data['metadata']['price_display'],'USD 12.99')
        self.assertEqual([p['source'] for p in data['observation']['photos']],[one,two])
        self.assertEqual(json.loads(data['observation']['variant'])[2],['Color: Brown'])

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
