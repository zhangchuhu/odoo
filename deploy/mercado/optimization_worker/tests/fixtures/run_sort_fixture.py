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
                    page.goto('https://us.shein.com/pdsearch/dress/?mode='+mode)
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
                            type,code,mode:'native-sort-v5',id:'a'.repeat(64),query:'dress',attempt:'fixture',offset:0,document_id:'doc'},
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
                  globalThis.transitions=[];
                  globalThis.attachments=new Set();
                  chrome.runtime.sendNativeMessage=async (name,m)=>{
                    if(m.operation!=='shein_sort_context')return {ok:false};
                    if(m.phase==='discover'){
                      if(m.query!=='dress'||m.term_id||m.fragment||!m.document_id)return {ok:false};
                      return {ok:true,protocol:'native-sort-v5',binding:globalThis.binding};
                    }
                    if(m.phase==='receipt')return {ok:true,protocol:'native-sort-v5',
                      acknowledged:m.term_id===globalThis.confirmedTerm&&m.confirmed===1};
                    if(m.term_id!==globalThis.binding.id||m.query!=='dress'||m.fragment)return {ok:false};
                    if(m.phase==='handoff'){
                      transitions.push(m.state);
                      return {ok:true,protocol:'native-sort-v5',next:m.state};
                    }
                    if(m.phase==='attach'){
                      const next=attachments.has(m.term_id)?'status':'armed';
                      attachments.add(m.term_id);
                      return {ok:true,protocol:'native-sort-v5',next};
                    }
                    if(globalThis.rejectStart&&m.phase==='before_begin')return {ok:false};
                    return {ok:true,protocol:'native-sort-v5',next:{before_begin:'begin',resume:'resume'}[m.phase]};
                  };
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
                # The helper extension document observes Chrome's actual action popup.
                page.goto('https://us.shein.com/pdsearch/dress/?mode=nativeClick')
                popup.goto(popup_url)
                popup.locator('#error').filter(has_text='未能自动绑定').wait_for()

                def close_bound_popup():
                    worker.evaluate('chrome.action.openPopup()')
                    popup.wait_for_function("""()=>chrome.extension.getViews({type:'popup'})
                        .some(w=>w.document.body.innerText.includes('请关闭弹窗等待核验'))""",polling=80)
                    assert worker.evaluate("transitions.at(-1)")=='bound_wait'
                    popup.evaluate("()=>chrome.extension.getViews({type:'popup'})[0].close()")

                def wait_transition(state):
                    for _ in range(65):
                        if worker.evaluate("transitions.at(-1)")==state:
                            return
                        page.wait_for_timeout(100)
                    raise AssertionError((state,worker.evaluate("transitions")))

                for n, code in enumerate(('popular', 'rated')):
                    # Issue the next round on the same live document without navigation.
                    worker.evaluate('b=>{globalThis.binding=b}',dict(id='de'[n]*64,query='dress',offset=0,
                        sort=code,fullPage=True,viewport=None,anchor=[],anchorY=None))
                    page.evaluate('window.scrollTo(0,0)')
                    worker.evaluate('transitions.length=0')
                    close_bound_popup()
                    wait_transition('switch')
                    assert worker.evaluate('transitions')==['bound_wait','waiting_focus','switch']
                    print('real toolbar popup',scale,code,flush=True)
                    popup.goto(popup_url)
                    status=popup.get_by_role('status')
                    status.filter(has_text='请勿重复点击').wait_for()
                    assert popup.locator('#startTerm,#takeOverTerm').count()==0
                    legacy=popup.evaluate('''async () => {
                      const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
                      return chrome.runtime.sendMessage({type:'SHEIN_TERM_ACTION',action:'start',
                        id:'forged',tab:tab.id});
                    }''')
                    assert legacy['error']=='term_binding_mismatch'
                    assert popup.locator('#startNativeTerm,#beginVerifiedTerm,#cancelNativeTerm').count()==0
                    assert page.evaluate('counts')==dict(trigger=n,selected=n)
                    popup.reload()
                    status.filter(has_text='请勿重复点击').wait_for()
                    popup.goto('about:blank')
                    image=base64.b64encode(page.screenshot(type='jpeg')).decode()
                    worker.evaluate("image=>{chrome.tabs.captureVisibleTab=async()=> 'data:image/jpeg;base64,'+image}",image)
                    if scale == 1:
                        # Native control click only focuses the readonly field. Space
                        # expands it, and neither action may start the collector.
                        combo = page.get_by_role('combobox', name='Sort By')
                        combo.locator('input').click()
                        assert combo.get_attribute('aria-expanded')=='false'
                        assert combo.locator('input').evaluate('el=>document.activeElement===el')
                        page.keyboard.press('Space')
                        assert combo.get_attribute('aria-expanded')=='true'
                        assert worker.evaluate('transitions.at(-1)')=='switch'
                        assert len(worker.evaluate('packets'))==n
                    else:
                        page.get_by_role('button',name='Expand').click()
                    page.get_by_role('option',name='Most Popular' if code=='popular' else 'Top Rated').click()
                    page.get_by_text('New dress').wait_for()
                    # The popup is absent until the first export.
                    for _ in range(60):
                        if len(worker.evaluate('packets'))>n:
                            break
                        page.wait_for_timeout(150)
                    assert len(worker.evaluate('packets'))==n+1
                    wait_transition('collecting')
                    assert worker.evaluate('transitions')==['bound_wait','waiting_focus','switch','verifying','collecting']
                    popup.goto(popup_url)
                    status.filter(has_text='已导出').wait_for()
                    assert page.evaluate('counts')==dict(trigger=n+1,selected=n+1)
                    assert not popup.locator('details pre').is_visible()
                    popup.reload()
                    status.filter(has_text='已导出').wait_for()
                    packets=worker.evaluate('packets')
                    assert len(packets)==n+1, len(packets)
                    assert page.url=='https://us.shein.com/pdsearch/dress/?mode=nativeClick'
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
                # Only the second round has an exact receipt. Verify the first stays recoverable.
                worker.evaluate("globalThis.confirmedTerm='e'.repeat(64)")
                for _ in range(40):
                    cached=worker.evaluate("""()=>new Promise(resolve=>{
                      const req=indexedDB.open('shein-search-term-v1');
                      req.onsuccess=()=>{
                        const rows=req.result.transaction('batches').objectStore('batches').getAllKeys();
                        rows.onsuccess=()=>{resolve(rows.result);req.result.close();};
                      };
                    })""")
                    if cached==[['d'*64,0]]:
                        break
                    page.wait_for_timeout(150)
                assert cached==[['d'*64,0]], cached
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
                        worker.evaluate('b=>{globalThis.binding=b}',dict(id=token,query='dress',offset=count,
                            sort='popular',fullPage=True,viewport=800 if count else None,anchor=['123'] if count else [],anchorY=None))
                        page.goto('about:blank')
                        worker.evaluate('globalThis.rejectStart=true')
                        mode='nativeClick' if scenario=='switch' else 'selected'
                        page.goto('https://us.shein.com/pdsearch/dress/?mode='+mode)
                        worker.evaluate('transitions.length=0')
                        if scenario!='zero':
                            close_bound_popup()
                            wait_transition('switch' if scenario=='switch' else 'blocked')
                        # Missing original attempt must block a same-batch resume before handoff.
                        popup.goto(popup_url)
                        assert page.evaluate('counts')==dict(trigger=0,selected=0)
                        if scenario=='switch':
                            status.filter(has_text='请勿重复点击').wait_for()
                            # Headless Chrome can leave both renderers visible.
                            # Switch the actual active tab, then wait for revocation.
                            popup.evaluate('''async token=>{
                              const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
                              const other=await chrome.tabs.getCurrent();
                              const key='sort:v5:'+token+':0:popular';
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
                            status.filter(has_text='已暂停').wait_for()
                        else:
                            status.filter(has_text='已暂停').wait_for()
                        if scenario=='zero':
                            assert worker.evaluate('transitions')==[]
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
