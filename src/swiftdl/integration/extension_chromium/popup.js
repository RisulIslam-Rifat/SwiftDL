const toggle = document.getElementById('toggle');
const openBtn = document.getElementById('open');
const status = document.getElementById('status');

chrome.storage.sync.get({ takeOver: true }, (r) => {
  toggle.checked = !!r.takeOver;
});

toggle.addEventListener('change', () => {
  chrome.storage.sync.set({ takeOver: toggle.checked });
  status.textContent = toggle.checked ? 'Grabbing is on' : 'Grabbing is off';
  setTimeout(() => (status.textContent = ''), 1500);
});

openBtn.addEventListener('click', () => {
  status.textContent = 'Opening SwiftDL…';
  chrome.runtime.sendNativeMessage('com.swiftdl.host', { action: 'focus' }, () => {
    if (chrome.runtime.lastError) {
      status.textContent = 'SwiftDL is not installed or browser integration is not set up.';
    } else {
      setTimeout(() => (status.textContent = ''), 1500);
    }
  });
});
