/* global jQuery */
jQuery(function ($) {
    const copy = document.getElementById('miab-mcp-copy');
    if (copy) {
        const endpoint = document.getElementById('miab-mcp-endpoint');
        const status = document.getElementById('miab-mcp-copy-status');
        copy.hidden = false;
        copy.addEventListener('click', async function () {
            try {
                await navigator.clipboard.writeText(endpoint.value);
                status.textContent = copy.dataset.copied;
            } catch {
                endpoint.focus();
                endpoint.select();
                status.textContent = copy.dataset.copyFallback;
            }
        });
    }

    document.querySelectorAll('.miab-mcp-edit-name').forEach(button => {
        const editor = document.getElementById(button.getAttribute('aria-controls'));
        const input = editor.querySelector('input[name="_miab_display_name"]');
        button.hidden = false;
        button.addEventListener('click', () => {
            editor.hidden = !editor.hidden;
            button.setAttribute('aria-expanded', String(!editor.hidden));
            if (!editor.hidden) {
                input.focus();
            }
        });
    });

    document.querySelectorAll('.miab-mcp-settings select[name="_miab_mode"]').forEach(mode => {
        const folders = Array.from(mode.form.querySelectorAll('input[name="_miab_folders[]"]'));
        let all = mode.value === 'all';
        let selected = folders.map(folder => !all && folder.checked);

        function showMode() {
            folders.forEach((folder, index) => {
                folder.checked = all || selected[index];
                folder.disabled = all;
            });
        }

        $(mode).on('change', function () {
            if (!all) {
                selected = folders.map(folder => folder.checked);
            }
            all = mode.value === 'all';
            showMode();
        });
        showMode();
    });
});
