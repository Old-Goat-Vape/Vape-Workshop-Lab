const importForm = document.getElementById('member-import-form');
const importFile = document.getElementById('member-import-file');
const importPreview = document.getElementById('member-import-preview');

importFile.addEventListener('change', () => importPreview.replaceChildren());

importForm.addEventListener('submit', async (event) => {
    if (event.submitter?.value !== 'preview') return;

    event.preventDefault();
    const file = importFile.files[0];
    const maxBytes = Number(importFile.dataset.maxBytes);
    if (file && maxBytes > 0 && file.size > maxBytes) {
        importPreview.textContent = `CSV upload too large. Maximum file size: ${maxBytes / (1024 * 1024)} MiB. Split recipe exports only at complete recipe boundaries.`;
        return;
    }
    const fields = new FormData(importForm);
    fields.set('action', 'preview');
    event.submitter.disabled = true;
    importPreview.textContent = 'Checking CSV…';

    try {
        const response = await fetch(importForm.getAttribute('action'), {
            method: 'POST',
            body: fields,
            headers: {'X-TVW-Import-Preview': '1'},
            redirect: 'error',
        });
        if (response.status === 413 && response.headers.get('X-TVW-Import-Preview') !== '1') {
            if (importFile.files[0] === file) {
                importPreview.textContent = 'The server rejected this upload because it is too large (HTTP 413). If the file is within the displayed CSV limit, contact an administrator to check the web-server upload limit.';
            }
            return;
        }
        if (!response.ok && ![400, 413].includes(response.status)) throw new Error();
        const html = await response.text();
        if (importFile.files[0] === file) importPreview.innerHTML = html;
    } catch {
        if (importFile.files[0] === file) {
            importPreview.textContent = 'The preview could not load. Try again or sign in again if your session expired.';
        }
    } finally {
        event.submitter.disabled = false;
    }
});
