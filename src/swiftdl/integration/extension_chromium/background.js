// SwiftDL browser integration - shared by Chromium and Firefox builds.
// Takes over downloads started in the browser and hands them to the
// SwiftDL desktop app through its native messaging host.

const HOST = 'com.swiftdl.host';
const MENU_ID = 'swiftdl-grab-link';

let takeOver = true;
let hostAlive = null; // cached probe of the native host

// -- settings ---------------------------------------------------------------

chrome.runtime.onInstalled.addListener(() => {
  try {
    chrome.contextMenus.create({
      id: MENU_ID,
      title: 'Download with SwiftDL',
      contexts: ['link'],
    });
  } catch (e) {
    // menu may already exist (reinstall)
  }
  chrome.storage.sync.get({ takeOver: true }, (r) => {
    takeOver = !!r.takeOver;
  });
});

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'sync' && changes.takeOver) {
    takeOver = !!changes.takeOver.newValue;
  }
});

// -- native messaging helpers ----------------------------------------------

function nativeSend(msg) {
  return new Promise((resolve, reject) => {
    try {
      chrome.runtime.sendNativeMessage(HOST, msg, (resp) => {
        if (chrome.runtime.lastError) {
          reject(new Error(chrome.runtime.lastError.message));
        } else {
          resolve(resp);
        }
      });
    } catch (e) {
      reject(e);
    }
  });
}

async function probeHost() {
  if (hostAlive !== null) return hostAlive;
  try {
    const r = await nativeSend({ action: 'ping' });
    hostAlive = !!(r && r.ok);
  } catch (e) {
    hostAlive = false;
  }
  return hostAlive;
}

function cookiesFor(url) {
  return new Promise((resolve) => {
    try {
      chrome.cookies.getAll({ url }, (list) => {
        if (chrome.runtime.lastError || !list) return resolve('');
        resolve(list.map((c) => `${c.name}=${c.value}`).join('; '));
      });
    } catch (e) {
      resolve('');
    }
  });
}

// -- download takeover ------------------------------------------------------

function downloadAction(id, action) {
  return new Promise((resolve) => {
    try {
      chrome.downloads[action]({ id }, () => resolve());
    } catch (e) {
      resolve();
    }
  });
}

async function handleDownload(d) {
  if (!takeOver) return;
  if (!d || !d.url || d.state !== 'in_progress') return;
  if (/^(blob:|data:|chrome-extension:|about:|file:|javascript:)/i.test(d.url)) return;
  if (d.byExtensionId === chrome.runtime.id) return; // caused by this extension

  // Only take over once we know SwiftDL can receive it: cancelling first and
  // failing to hand the URL over would lose the user's download.
  const alive = await probeHost();
  if (!alive) return;

  await downloadAction(d.id, 'cancel');

  const cookies = await cookiesFor(d.url);
  let resp = null;
  try {
    resp = await nativeSend({
      action: 'download',
      url: d.url,
      referrer: d.referrer || '',
      cookies: cookies || '',
      filename: d.filename ? d.filename.split(/[\\/]/).pop() : '',
    });
  } catch (e) {
    resp = null;
  }

  if (resp && resp.ok) {
    await downloadAction(d.id, 'erase'); // clean history: SwiftDL owns it now
  } else {
    hostAlive = false; // host went away: stop taking over until next probe
    await downloadAction(d.id, 'resume'); // give it back to the browser
  }
}

chrome.downloads.onCreated.addListener((item) => {
  handleDownload(item).catch(() => {});
});

// -- context menu -----------------------------------------------------------

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId !== MENU_ID || !info.linkUrl) return;
  nativeSend({
    action: 'download',
    url: info.linkUrl,
    referrer: info.pageUrl || (tab && tab.url) || '',
  }).catch(() => {});
});
