const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const script = fs.readFileSync(path.join(__dirname, '../../static/tvw-member-import.js'), 'utf8');

function setup({ size, status, fragment = false }) {
    let submit;
    let requests = 0;
    const preview = { textContent: '', innerHTML: '', replaceChildren() {} };
    const file = { files: [{ size }], dataset: { maxBytes: String(32 * 1024 * 1024) }, addEventListener() {} };
    const form = { getAttribute: () => '/imports', addEventListener: (_, cb) => submit = cb };
    const button = { value: 'preview', disabled: false };
    const nodes = { 'member-import-form': form, 'member-import-file': file, 'member-import-preview': preview };
    vm.runInNewContext(script, {
        document: { getElementById: id => nodes[id] },
        FormData: class { set() {} },
        fetch: async () => {
            requests++;
            return { status, ok: status === 200, headers: { get: () => fragment ? '1' : null }, text: async () => '<p>Application import response</p>' };
        },
    });
    return { preview, button, requests: () => requests, run: () => submit({ submitter: button, preventDefault() {} }) };
}

test('large CSV within the advertised limit proceeds to preview', async () => {
    const x = setup({ size: 5 * 1024 * 1024, status: 200 });
    await x.run();
    assert.equal(x.requests(), 1);
    assert.match(x.preview.innerHTML, /Application import response/);
    assert.equal(x.button.disabled, false);
});

test('client rejects a file exceeding the advertised limit before uploading', async () => {
    const x = setup({ size: 33 * 1024 * 1024, status: 200 });
    await x.run();
    assert.equal(x.requests(), 0);
    assert.match(x.preview.textContent, /Maximum file size: 32 MiB/);
});

test('proxy 413 shows the upload size error instead of a generic preview failure', async () => {
    const x = setup({ size: 5 * 1024 * 1024, status: 413 });
    await x.run();
    assert.match(x.preview.textContent, /too large \(HTTP 413\)/);
    assert.equal(x.preview.innerHTML, '');
    assert.equal(x.button.disabled, false);
});

test('application 413 displays its own specific preview error', async () => {
    const x = setup({ size: 5 * 1024 * 1024, status: 413, fragment: true });
    await x.run();
    assert.match(x.preview.innerHTML, /Application import response/);
    assert.equal(x.button.disabled, false);
});
