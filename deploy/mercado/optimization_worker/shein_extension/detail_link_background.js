// Keep progress events ordered without spawning a native host for every thumbnail.
// This channel cannot authorize a tab or submit a gallery.
const reportDetailStep = (() => {
    let port, timer;
    return message => {
        if (!port) {
            const current = chrome.runtime.connectNative('local.odoo.collector_binding');
            current.onDisconnect.addListener(() => {
                void chrome.runtime.lastError;
                if (port === current) port = null;
            });
            port = current;
        }
        clearTimeout(timer);
        timer = setTimeout(() => { port?.disconnect(); port = null; }, 15000);
        port.postMessage(message);
    };
})();

chrome.runtime.onMessage.addListener((msg, sender, respond) => {
    if (!msg?.detailLink || sender.id !== chrome.runtime.id || sender.frameId !== 0 || !sender.tab) return;
    if (msg.operation === 'detail_link_diagnostic') {
        try {
            reportDetailStep({operation:msg.operation, attempt:msg.attempt, epoch:msg.epoch,
                tab_id:sender.tab.id, window_id:sender.tab.windowId, data:msg.data});
        } catch { /* best effort only */ }
        respond({});
        return;
    }
    if (!['detail_link_target','detail_link_receipt'].includes(msg.operation)) return;
    chrome.runtime.sendNativeMessage('local.odoo.collector_binding', {
        operation:msg.operation, reader_version:2, attempt:msg.attempt, href:sender.url,
        tab_id:sender.tab.id, window_id:sender.tab.windowId, epoch:msg.epoch, data:msg.data || null
    }).then(respond, () => respond({ok:false, bridgeError:true}));
    return true;
});
