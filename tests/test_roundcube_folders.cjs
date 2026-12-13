'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../roundcube/miab_mcp/miab_mcp.js'), 'utf8');

function initialise(initialMode, checked) {
    const inputs = checked.map(value => ({checked: value, disabled: initialMode === 'all'}));
    const mode = {
        value: initialMode,
        form: {
            querySelectorAll(selector) {
                assert.equal(selector, 'input[name="_miab_folders[]"]');
                return inputs;
            },
        },
    };
    let handler;
    function jquery(argument) {
        if (typeof argument === 'function') {
            argument(jquery);
        } else {
            assert.equal(argument, mode);
            return {
                on(event, callback) {
                    assert.equal(event, 'change');
                    handler = callback;
                },
            };
        }
    }
    vm.runInNewContext(source, {
        document: {
            getElementById(id) {
                assert.equal(id, 'miab-mcp-copy');
                return null;
            },
            querySelectorAll(selector) {
                if (selector === '.miab-mcp-edit-name') {
                    return [];
                }
                assert.equal(selector, '.miab-mcp-settings select[name="_miab_mode"]');
                return [mode];
            },
        },
        jQuery: jquery,
    });
    return {
        inputs,
        setMode(value) {
            mode.value = value;
            handler();
        },
    };
}

const all = initialise('all', [true, true, true]);
assert(all.inputs.every(input => input.checked && input.disabled));
all.setMode('selected');
assert(all.inputs.every(input => !input.checked && !input.disabled));
all.inputs[1].checked = true;
all.setMode('all');
assert(all.inputs.every(input => input.checked && input.disabled));
all.setMode('selected');
assert.deepEqual(all.inputs.map(input => input.checked), [false, true, false]);
assert(all.inputs.every(input => !input.disabled));

const selected = initialise('selected', [true, false, false]);
selected.setMode('all');
selected.setMode('selected');
assert.deepEqual(selected.inputs.map(input => input.checked), [true, false, false]);
console.log('PASS: all folders are checked and locked, and explicit choices survive mode changes.');

{
    const input = {focus() { this.focused = true; }};
    const editor = {hidden: true, querySelector: () => input};
    let click;
    const button = {
        hidden: true,
        getAttribute: () => 'name-editor',
        setAttribute(name, value) { this[name] = value; },
        addEventListener(event, callback) { assert.equal(event, 'click'); click = callback; },
    };
    vm.runInNewContext(source, {
        jQuery: callback => callback(),
        document: {
            getElementById: id => id === 'name-editor' ? editor : null,
            querySelectorAll: selector => selector === '.miab-mcp-edit-name' ? [button] : [],
        },
    });
    assert.equal(button.hidden, false);
    click();
    assert.equal(editor.hidden, false);
    assert.equal(button['aria-expanded'], 'true');
    assert.equal(input.focused, true);
    click();
    assert.equal(editor.hidden, true);
    assert.equal(button['aria-expanded'], 'false');
    console.log('PASS: editing a connection name opens and focuses the form.');
}

async function checkCopy() {
    let clipboard = '';
    let focused = false;
    let selected = false;
    let click;
    const endpoint = {value: 'https://mail.example.test/miab-mcp/mcp',
        focus() { focused = true; }, select() { selected = true; }};
    const status = {textContent: ''};
    const button = {hidden: true, dataset: {copied: 'Copied', copyFallback: 'Copy manually'},
        addEventListener(event, callback) { assert.equal(event, 'click'); click = callback; }};
    const elements = {'miab-mcp-copy': button, 'miab-mcp-endpoint': endpoint, 'miab-mcp-copy-status': status};
    const browser = {clipboard: {async writeText(value) { clipboard = value; }}};
    vm.runInNewContext(source, {
        jQuery: callback => callback(),
        document: {getElementById: id => elements[id], querySelectorAll: () => []},
        navigator: browser,
    });
    assert.equal(button.hidden, false);
    await click();
    assert.equal(clipboard, endpoint.value);
    assert.equal(status.textContent, 'Copied');
    browser.clipboard = undefined;
    await click();
    assert(focused && selected);
    assert.equal(status.textContent, 'Copy manually');
}

checkCopy().then(() => console.log('PASS: copy button and manual-copy fallback.')).catch(error => {
    console.error(error);
    process.exitCode = 1;
});
