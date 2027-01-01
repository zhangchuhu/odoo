const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const basePermissions = ['activeTab', 'downloads', 'nativeMessaging', 'storage'];
for (const [directory, expectedHosts] of Object.entries({
  chrome_extension: ['https://www.mercadolibre.com.mx/*', 'https://listado.mercadolibre.com.mx/*', 'https://articulo.mercadolibre.com.mx/*'],
  shein_extension: ['https://us.shein.com/*', 'https://www.shein.com.mx/*'],
})) {
  test(`${directory} only declares its authorized browser and platform permissions`, () => {
    const file = path.join(__dirname, '..', directory, 'manifest.json');
    const manifest = JSON.parse(fs.readFileSync(file, 'utf8'));
    // Both collectors use tab identity and alarms for verified-page recovery.
    const expected = [...basePermissions, 'tabs', 'alarms'];
    assert.deepEqual([...manifest.permissions].sort(), [...expected].sort());
    assert.deepEqual([...manifest.host_permissions].sort(), [...expectedHosts].sort());
    const temu = manifest.content_scripts.filter(script => script.matches.includes('https://www.temu.com/*'));
    assert.deepEqual(temu, directory === 'chrome_extension' ? [{
      matches: ['https://www.temu.com/*'],
      js: ['temu_detail.js', 'detail_link_panel.js'],
      run_at: 'document_idle',
    }] : []);
    const otherHosts = manifest.content_scripts.filter(script => !temu.includes(script)).flatMap(script => script.matches);
    assert.deepEqual(otherHosts.sort(), [...expectedHosts].sort());
  });
}
