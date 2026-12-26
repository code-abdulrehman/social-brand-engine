const DEFAULT_URL = 'http://localhost:8000';

function normalizeBase(value) {
    const trimmed = (value || '').trim().replace(/\/+$/, '');
    if (!trimmed) return DEFAULT_URL;
    return /^https?:\/\//i.test(trimmed) ? trimmed : `https://${trimmed}`;
}

async function getBase() {
    const stored = await chrome.storage.sync.get({ appUrl: DEFAULT_URL });
    return normalizeBase(stored.appUrl);
}

async function openPath(path) {
    const base = await getBase();
    await chrome.tabs.create({ url: `${base}${path}` });
    window.close();
}

document.addEventListener('DOMContentLoaded', async () => {
    const input = document.getElementById('app-url');
    input.value = await getBase();

    document.getElementById('save').addEventListener('click', async () => {
        const appUrl = normalizeBase(input.value);
        input.value = appUrl;
        await chrome.storage.sync.set({ appUrl });
    });

    // One-click multi-account: the app runs OAuth for each pending account in sequence.
    document.getElementById('bulk').addEventListener('click', () => openPath('/accounts?bulk=connect'));
    document.getElementById('queue').addEventListener('click', () => openPath('/queue'));
    document.getElementById('planner').addEventListener('click', () => openPath('/planner'));
    document.getElementById('dashboard').addEventListener('click', () => openPath('/'));
});
