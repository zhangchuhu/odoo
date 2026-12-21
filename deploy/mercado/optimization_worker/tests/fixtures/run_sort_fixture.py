"""Exercise only intercepted, local fixture pages in a fresh Chrome for Testing profile."""
import base64
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parent
ext = root.parents[1] / 'shein_extension'
html = (root / 'shein_sort_controls.html').read_text()
with sync_playwright() as pw:
    for scale in (1, 2):
        with TemporaryDirectory() as profile:
            context = pw.chromium.launch_persistent_context(
                profile, channel='chromium', device_scale_factor=scale, headless=True,
                args=[f'--disable-extensions-except={ext}', f'--load-extension={ext}', '--disable-background-networking'])
            try:
                context.route('https://**/*', lambda r: r.fulfill(content_type='text/html', body=html)
                              if r.request.is_navigation_request() else r.abort())
                if not context.service_workers:
                    context.wait_for_event('serviceworker', timeout=8000)
                page = context.pages[0]
                page.set_default_timeout(4000)
                for mode, code in [('legacy','popular'), ('click','popular'), ('click','rated'),
                                   ('hover','popular'), ('delay','rated'), ('selected','popular'), ('noRefresh','rated')]:
                    page.goto('about:blank')
                    page.mouse.move(1, 1)
                    page.goto('https://us.shein.com/pdsearch/dress/?mode='+mode+
                              '#codex-term='+'a'*64+'~dress~0~homepage~sort='+code)
                    page.evaluate('window.scrollTo(0,200)')
                    combo = page.get_by_role('combobox')
                    if mode == 'legacy':
                        combo.locator('input').click()
                        assert combo.get_attribute('aria-expanded') == 'false'
                        assert page.evaluate('document.activeElement.tagName') == 'INPUT'
                        continue
                    # The page adapter uses the exact production sources, outside the extension's isolated world.
                    for name in ('term_collection', 'sort_guard', 'sort_controls'):
                        page.add_script_tag(path=str(ext / (name+'.js')))
                    def run(kind):
                        return page.evaluate("""([type,code])=>SheinSortControls.run({
                            type,code,mode:'native-sort-v3',id:'a'.repeat(64),query:'dress',attempt:'fixture',offset:0,document_id:'doc'},
                            {documentId:'doc',visibleQuery:()=>'dress',blocked:()=>false,
                             empty:()=>false,notify:()=>{}})""", [kind,code])
                    result = run('SHEIN_SORT_ARM')
                    assert page.evaluate('counts')==dict(trigger=0,selected=0)
                    if mode!='selected':
                        assert result['state']=='armed', result
                        if mode in ('hover','delay'):
                            combo.hover()
                        else:
                            combo.click()
                        page.get_by_role('option',name='Most Popular' if code=='popular' else 'Top Rated').click()
                    else:
                        assert result['state']=='already_selected', result
                    result = run('SHEIN_SORT_CHECK')
                    for _ in range(12):
                        if result['state']!='pending':
                            break
                        page.wait_for_timeout(110)
                        result=run('SHEIN_SORT_CHECK')
                    if mode=='noRefresh':
                        assert result['state']=='pending',result
                        continue
                    assert result['state']=='verified' and result['selected']==code, result
                    counts = page.evaluate('counts')
                    expected = int(mode!='selected')
                    assert counts == dict(trigger=int(mode=='click'),selected=expected), counts
                    assert result['proof']['refresh']==('replaced' if expected else 'initial')
                    print(scale, mode, code, counts, flush=True)
                # Open the production popup document as a background tab. All messages and
                # storage go through the installed extension in this disposable profile.
                worker = context.service_workers[0]
                # Opening an extension document directly does not grant activeTab.
                # Supply a real local screenshot and capture downloads in this profile only.
                worker.evaluate('''() => {
                  globalThis.packets=[];
                  chrome.downloads.download=async ({url})=>{
                    packets.push(JSON.parse(atob(url.split(',')[1])).data);
                    return packets.length;
                  };
                }''')
                popup = context.new_page()
                popup.set_default_timeout(4500)
                popup.on('pageerror',lambda e:print(e,flush=True))
                page.bring_to_front()
                popup_url = worker.url.rsplit('/', 1)[0] + '/popup_entry.html'
                for n, code in enumerate(('popular', 'rated')):
                    page.goto('about:blank')
                    page.goto('https://us.shein.com/pdsearch/dress/?mode=nativeClick#codex-term='+
                              ('de'[n]*64)+'~dress~0~homepage~sort='+code)
                    popup.goto(popup_url)
                    status = popup.get_by_role('status')
                    status.filter(has_text='native-sort-v3').wait_for()
                    assert popup.locator('#startTerm,#takeOverTerm').count()==0
                    legacy=popup.evaluate('''async () => {
                      const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
                      return chrome.runtime.sendMessage({type:'SHEIN_TERM_ACTION',action:'start',
                        id:SheinTerm.binding(tab.url).id,tab:tab.id});
                    }''')
                    assert legacy['error']=='sort_extension_upgrade_required'
                    popup.locator('#startNativeTerm').evaluate('button=>button.click()')
                    status.filter(has_text='本次原生操作已授权').wait_for()
                    popup.wait_for_timeout(1200)
                    assert '本次原生操作已授权' in status.inner_text()
                    assert '"grant":false' not in status.inner_text()
                    assert page.evaluate('counts')==dict(trigger=0,selected=0)
                    popup.reload()
                    status.filter(has_text='仅复核，勿重新点击页面').wait_for()
                    assert '本次原生操作已授权' not in status.inner_text()
                    assert not popup.locator('#startNativeTerm').is_visible()
                    popup.goto('about:blank')
                    image=base64.b64encode(page.screenshot(type='jpeg')).decode()
                    worker.evaluate("image=>{chrome.tabs.captureVisibleTab=async()=> 'data:image/jpeg;base64,'+image}",image)
                    page.get_by_role('button',name='Expand').click()
                    page.get_by_role('option',name='Most Popular' if code=='popular' else 'Top Rated').click()
                    page.get_by_text('New dress').wait_for()
                    popup.goto(popup_url)
                    status.filter(has_text='阶段 verified').wait_for()
                    assert '启动次数 0' in status.inner_text()
                    assert '菜单 已见' in status.inner_text()
                    assert not popup.locator('details pre').is_visible()
                    assert len(worker.evaluate('packets'))==n
                    popup.reload()
                    popup.locator('#beginVerifiedTerm').wait_for(state='visible')
                    popup.locator('#beginVerifiedTerm').evaluate('button=>button.click()')
                    status.filter(has_text='阶段 collecting').wait_for()
                    assert page.evaluate('counts')==dict(trigger=1,selected=1)
                    try:
                        status.filter(has_text='已导出').wait_for(timeout=10000)
                    except Exception:
                        raise AssertionError(status.inner_text())
                    popup.locator('#beginVerifiedTerm').evaluate('button=>button.click()')
                    assert not popup.locator('#beginVerifiedTerm').is_visible()
                    packets=worker.evaluate('packets')
                    assert len(packets)==n+1, len(packets)
                    last=packets[-1]
                    assert last['reason']=='end' and last['final_count']==1, str(last)[:250]
                    assert last['batches'][0]['sort_proof']['sort_code']==code
                    # A recoverable export error must leave the saved batch accessible.
                    popup.evaluate('''() => {
                      const send=chrome.runtime.sendMessage.bind(chrome.runtime);
                      chrome.runtime.sendMessage=async m=>({...await send(m),error:'export_failed'});
                    }''')
                    popup.locator('#statusTerm').evaluate('button=>button.click()')
                    status.filter(has_text='export_failed').wait_for()
                    assert popup.locator('#exportTerm').is_enabled() and popup.locator('#exportTerm').is_visible()
                    print('native popup auto verification',scale,code,flush=True)
                # Exercise invalidation and paused records against the installed
                # extension, entirely inside this disposable profile.
                if scale==2:
                    for scenario, digit in [('cancel','1'), ('switch','2'), ('zero','3'), ('prefix','4')]:
                        token=digit*64
                        count=int(scenario=='prefix')
                        if scenario in ('zero','prefix'):
                            await_seed="""([id,count])=>new Promise((resolve,reject)=>{
                              const request=indexedDB.open('shein-search-term-v1');
                              request.onsuccess=()=>{
                                const db=request.result,tx=db.transaction('terms','readwrite');
                                tx.objectStore('terms').put({id,count,offset:0,query:'dress',sort:'popular',
                                  prefix_exported:count,paused:'window_unavailable'},id);
                                tx.oncomplete=()=>{db.close();resolve();};
                                tx.onabort=()=>reject(tx.error);
                              };
                              request.onerror=()=>reject(request.error);
                            })"""
                            worker.evaluate(await_seed,[token,count])
                        fragment='1~viewport=800~homepage~anchor=123' if count else '0~homepage'
                        page.goto('about:blank')
                        page.goto('https://us.shein.com/pdsearch/dress/?mode=selected#codex-term='+
                                  token+'~dress~'+fragment+'~sort=popular')
                        popup.goto(popup_url)
                        popup.locator('#startNativeTerm').wait_for(state='visible')
                        popup.locator('#startNativeTerm').evaluate('button=>button.click()')
                        status.filter(has_text='阶段 verified').wait_for()
                        assert '刷新 initial' in status.inner_text()
                        assert page.evaluate('counts')==dict(trigger=0,selected=0)
                        if scenario=='switch':
                            # Headless Chrome can leave both renderers visible.
                            # Switch the actual active tab, then wait for revocation.
                            popup.evaluate('''async token=>{
                              const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
                              const other=await chrome.tabs.getCurrent();
                              const key='sort:'+token+':0:popular';
                              const revoked=new Promise(resolve=>{
                                chrome.storage.session.onChanged.addListener(changes=>{
                                  if(changes[key]?.newValue?.state==='unknown')resolve();
                                });
                              });
                              await chrome.tabs.update(other.id,{active:true});
                              await Promise.race([revoked,new Promise((_,reject)=>
                                setTimeout(()=>reject(Error('grant survived tab switch')),3500))]);
                              await chrome.tabs.update(tab.id,{active:true});
                            }''',token)
                            popup.locator('#statusTerm').evaluate('button=>button.click()')
                            status.filter(has_text='阶段 unknown').wait_for()
                        else:
                            popup.locator('#cancelNativeTerm').evaluate('button=>button.click()')
                            status.filter(has_text='sort_cancelled').wait_for()
                        assert not popup.locator('#beginVerifiedTerm').is_visible()
                        assert len(worker.evaluate('packets'))==2
                        if scenario in ('zero','prefix'):
                            assert worker.evaluate("""id=>new Promise(resolve=>{
                              const r=indexedDB.open('shein-search-term-v1');
                              r.onsuccess=()=>{
                                const read=r.result.transaction('terms').objectStore('terms').get(id);
                                read.onsuccess=()=>{resolve([read.result.count,read.result.offset]);r.result.close();};
                              };
                            })""",token)==[count,0]
                        print('isolated recovery',scenario,flush=True)
            finally:
                context.close()
