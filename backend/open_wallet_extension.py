"""Scripts included in the existing user's helper ZIP. Secrets never enter the app bridge."""
BRIDGE = r"""
window.addEventListener('message', async (event) => {
  const m = event.data;
  if (event.source !== window || event.origin !== location.origin || !m || m.source !== 'signal-hub-app' ||
      !['wallet-list', 'wallet-capture'].includes(m.action) || typeof m.nonce !== 'string') return;
  try {
    const result = await chrome.runtime.sendMessage({ action: m.action, nonce: m.nonce, request_id: m.request_id, tab_id: m.tab_id });
    window.postMessage({ source: 'signal-hub-helper', nonce: m.nonce, result }, location.origin);
  } catch (_) { window.postMessage({ source: 'signal-hub-helper', nonce: m.nonce, result: { error: 'Помощник недоступен. Обновите расширение.' } }, location.origin); }
});
"""

WORKER = r"""
function isPocketUrl(raw) {
  try { const u = new URL(raw); return u.protocol === 'https:' && ['pocketoption.com','po.trade','pocket-option.com'].some(h => u.hostname === h || u.hostname.endsWith('.' + h)); } catch (_) { return false; }
}
async function cacheOpenWallet(sender, ssid) {
  if (!sender.tab?.id || !isPocketUrl(sender.url)) return;
  try {
    const a = JSON.parse(ssid.slice(2))[1];
    if (!a.session || !a.uid || ![0,1].includes(Number(a.isDemo))) return;
    await chrome.storage.session.set({ ['wallet:' + sender.tab.id]: { ssid, at: Date.now(), account: Number(a.isDemo) === 1 ? 'demo' : 'real', broker_uid: String(a.uid) } });
  } catch (_) {}
}
chrome.tabs.onRemoved.addListener(id => chrome.storage.session.remove('wallet:' + id));
chrome.tabs.onUpdated.addListener((id, change) => { if (change.url && !isPocketUrl(change.url)) chrome.storage.session.remove('wallet:' + id); });
chrome.runtime.onMessage.addListener((m, sender, reply) => {
  if (!m || !['wallet-list','wallet-capture'].includes(m.action)) return;
  try { if (sender.id !== chrome.runtime.id || new URL(sender.url).origin !== new URL(APP).origin || sender.frameId !== 0) return; } catch (_) { return; }
  (async () => {
    const tabs = (await chrome.tabs.query({})).filter(t => isPocketUrl(t.url) && !bgTabs[t.id]);
    if (m.action === 'wallet-list') {
      const wallets = [];
      for (const t of tabs) {
        const c = (await chrome.storage.session.get('wallet:' + t.id))['wallet:' + t.id];
        const fresh = c && Date.now() - c.at < 2 * 3600000;
        wallets.push({ tab_id: t.id, title: t.title || 'Pocket Option', ready: !!fresh, account: fresh ? c.account : null, broker_uid: fresh ? c.broker_uid : null });
      }
      return { wallets };
    }
    const tab = tabs.find(t => t.id === m.tab_id);
    if (!tab) return { error: 'Выбранная вкладка Pocket Option закрыта или сменила адрес' };
    const c = (await chrome.storage.session.get('wallet:' + tab.id))['wallet:' + tab.id];
    if (!c || Date.now() - c.at > 2 * 3600000) return { error: 'SSID этой вкладки ещё не получен. Обновите вкладку Pocket Option после установки помощника.' };
    if (typeof m.request_id !== 'string' || m.request_id.length < 20) return { error: 'Запрос подключения недействителен' };
    const response = await fetch((typeof API === 'string' ? API : APP) + '/api/pocket/open-wallet/capture', { method: 'POST', headers: H(), body: JSON.stringify({ request_id: m.request_id, ssid: c.ssid }) });
    if (!response.ok) return { error: 'Не удалось передать SSID. Проверьте привязку помощника к этому профилю.' };
    await chrome.storage.session.remove('wallet:' + tab.id);
    const data = await response.json();
    return { captured: true, state: data.state, account: data.account, broker_uid: data.broker_uid };
  })().then(reply).catch(() => reply({ error: 'Помощник не смог прочитать открытые вкладки' }));
  return true;
});
"""