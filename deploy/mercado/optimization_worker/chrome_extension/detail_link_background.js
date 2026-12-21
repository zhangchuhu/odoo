chrome.runtime.onMessage.addListener((msg, sender, respond) => {
    if (!msg?.detailLink || sender.id !== chrome.runtime.id || sender.frameId !== 0 ||
        !sender.tab || !['detail_link_target','detail_link_receipt'].includes(msg.operation)) return;
    chrome.runtime.sendNativeMessage('local.odoo.collector_binding', {
        operation:msg.operation, reader_version:2, attempt:msg.attempt, href:sender.url,
        tab_id:sender.tab.id, window_id:sender.tab.windowId, epoch:msg.epoch, data:msg.data || null
    }).then(respond, () => respond({ok:false}));
    return true;
});
