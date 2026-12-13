<?php

class miab_mcp extends rcube_plugin
{
    public $task = 'settings';

    private const PAGE = 'plugin.miab-mcp';
    private const SAVE = 'plugin.miab-mcp-save';
    private const CONSENT = 'plugin.miab-mcp-consent';
    private const KEY = '/etc/miab-mcp-roundcube/key';
    private const BRIDGE = 'http://127.0.0.1:18765/_internal/roundcube';
    private const TOOLS = ['list_folders', 'search_messages', 'get_message', 'read_attachment', 'move_message', 'set_read_status', 'create_folder', 'create_draft', 'send_message'];
    private $rc;
    private bool $show_history = false;

    public function init()
    {
        $this->rc = rcmail::get_instance();
        $this->load_labels();
        $this->add_hook('settings_actions', [$this, 'settings_actions']);
        $this->add_hook('preferences_update', [$this, 'preferences_update']);
        $this->register_action(self::PAGE, [$this, 'page']);
        $this->register_action(self::SAVE, [$this, 'save']);
        $this->register_action(self::CONSENT, [$this, 'consent']);
    }

    private function load_labels(): void
    {
        $language = (string) ($_SESSION['language'] ?? 'en_US');
        $directory = __DIR__ . '/localization';
        $parts = explode('_', str_replace('-', '_', $language), 2);
        $base = strtolower($parts[0]);
        $locale = $base . '_' . strtoupper($parts[1] ?? '');
        // Prefer the exact locale, then a supported catalog of the same language.
        if (!preg_match('/^[a-z]{2}_(?:[A-Z]{2}|[0-9]{3})$/D', $locale)
            || !is_readable($directory . '/' . $locale . '.inc')) {
            $locale = [
                'bg' => 'bg_BG', 'cs' => 'cs_CZ', 'da' => 'da_DK', 'de' => 'de_DE',
                'el' => 'el_GR', 'es' => 'es_ES', 'et' => 'et_EE', 'fi' => 'fi_FI',
                'fr' => 'fr_FR', 'hr' => 'hr_HR', 'hu' => 'hu_HU', 'it' => 'it_IT',
                'ka' => 'ka_GE', 'lt' => 'lt_LT', 'lv' => 'lv_LV', 'nb' => 'nb_NO',
                'nl' => 'nl_NL', 'no' => 'nb_NO', 'pl' => 'pl_PL', 'pt' => 'pt_PT',
                'ro' => 'ro_RO', 'ru' => 'ru_RU', 'sk' => 'sk_SK', 'sv' => 'sv_SE',
                'tr' => 'tr_TR',
            ][$base] ?? 'en_US';
        }

        $labels = [];
        foreach ($this->rc->read_localization($directory, $locale) as $key => $value) {
            $labels['miab_mcp.' . $key] = $value;
        }
        $this->rc->load_language(null, [], $labels);
    }

    public function settings_actions($args)
    {
        $args['actions'][] = [
            'action' => self::PAGE,
            'class' => 'server',
            'label' => 'title',
            'domain' => 'miab_mcp',
        ];

        return $args;
    }

    public function preferences_update(array $args): array
    {
        if (array_intersect(['drafts_mbox', 'sent_mbox'], array_keys($args['prefs'] ?? []))) {
            // The hook runs before Roundcube saves preferences. Read the effective setting afterward.
            $this->rc->add_shutdown_function(function () {
                $this->bridge($this->special_folder_preferences('mailbox_sync_special_folders'));
            });
        }
        return $args;
    }

    private function special_folder_preferences(string $action): array
    {
        return [
            'action' => $action,
            'drafts_folder' => rcube_charset::convert((string) $this->rc->config->get('drafts_mbox', ''), 'UTF7-IMAP', 'UTF-8'),
            'sent_folder' => rcube_charset::convert((string) $this->rc->config->get('sent_mbox', ''), 'UTF7-IMAP', 'UTF-8'),
        ];
    }

    public function page()
    {
        $this->include_script('miab_mcp.js');
        $this->include_stylesheet('miab_mcp.css');
        $this->register_handler('plugin.body', [$this, 'body']);
        $this->rc->output->set_pagetitle($this->gettext('title'));
        $this->rc->output->send('plugin');
    }

    public function save()
    {
        $action = $_POST['_miab_action'] ?? null;
        if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST'
            || ($action !== 'oauth_set_display_name' && ($_POST['_miab_confirm'] ?? null) !== '1')
            || !$this->rc->check_request(rcube_utils::INPUT_POST)) {
            $this->show_message('confirm_required', 'error');
        } elseif ($action === 'oauth_decide') {
            $this->save_consent();
        } else {
            $this->save_selection();
        }

        $this->rc->overwrite_action(self::PAGE);
        $this->page();
    }

    private function save_selection(): void
    {
        $action = $_POST['_miab_action'] ?? null;
        if (in_array($action, ['mailbox_enable', 'mailbox_refresh', 'mailbox_disable'], true)) {
            $payload = ['action' => $action];
            if ($action !== 'mailbox_disable') {
                $password = $this->rc->get_user_password();
                if (!is_string($password) || $password === '') {
                    $this->show_message('imap_credentials_unavailable', 'error');
                    return;
                }
                $payload['password'] = $password;
            }
            $result = $this->bridge($payload);
            $success = $action . '_success';
        } elseif (in_array($action, ['oauth_revoke', 'oauth_hide'], true) && is_string($_POST['_miab_oauth'] ?? null)) {
            $result = $this->bridge(['action' => $action, 'id' => $_POST['_miab_oauth']]);
            $success = $action === 'oauth_revoke' ? 'oauth_revoked' : 'oauth_hidden';
            $this->show_history = $action === 'oauth_hide';
        } elseif ($action === 'oauth_set_display_name' && is_string($_POST['_miab_oauth'] ?? null)) {
            $name = $_POST['_miab_display_name'] ?? null;
            if (!is_string($name)) {
                $this->show_message('oauth_invalid_display_name', 'error');
                return;
            }
            $result = $this->bridge(['action' => $action, 'id' => $_POST['_miab_oauth'], 'display_name' => $name]);
            $success = 'oauth_display_name_saved';
        } elseif ($action === 'oauth_set_tools' && is_string($_POST['_miab_oauth'] ?? null)) {
            $tools = $_POST['_miab_tools'] ?? [];
            if (!is_array($tools) || array_filter($tools, static fn ($value) => !in_array($value, self::TOOLS, true))) {
                $this->show_message('oauth_invalid_tools', 'error');
                return;
            }
            $result = $this->bridge(['action' => $action, 'id' => $_POST['_miab_oauth'], 'tools' => array_values($tools)]);
            $success = 'oauth_tools_saved';
        } elseif (in_array($action, ['oauth_set_defaults', 'oauth_set_folders'], true)) {
            $mode = $_POST['_miab_mode'] ?? null;
            $folders = $_POST['_miab_folders'] ?? [];
            if (!in_array($mode, ['all', 'selected'], true) || !is_array($folders)
                || ($mode === 'all' && $folders) || ($mode === 'selected' && !$folders)
                || array_filter($folders, static fn ($value) => !is_string($value))) {
                $this->show_message('invalid_selection', 'error');
                return;
            }

            $payload = [
                'action' => $action,
                'mode' => $mode,
                'folders' => array_values($folders),
            ];
            if ($action === 'oauth_set_folders') {
                if (!is_string($_POST['_miab_oauth'] ?? null)) {
                    $this->show_message('invalid_selection', 'error');
                    return;
                }
                $payload['id'] = $_POST['_miab_oauth'];
            }
            $result = $this->bridge($payload);
            $success = $action === 'oauth_set_defaults' ? 'oauth_defaults_saved' : 'oauth_folders_saved';
        } else {
            $this->show_message('invalid_selection', 'error');
            return;
        }

        $error = $result['error'] ?? null;
        $recognized = ['invalid_selection', 'not_configured', 'imap_unavailable', 'oauth_history_unavailable', 'oauth_connection_unavailable',
            'imap_credentials_unavailable', 'mailbox_settings_changed', 'oauth_invalid_tools', 'oauth_reconnect_required',
            'oauth_invalid_display_name'];
        $this->show_message(
            $error === null ? $success : (in_array($error, $recognized, true) ? $error : 'unavailable'),
            $error === null ? 'confirmation' : 'error'
        );
    }

    private function show_message(string $name, string $type): void
    {
        $this->rc->output->command('display_message', $this->gettext($name), $type);
    }

    public function body(): string
    {
        $state = $this->bridge($this->special_folder_preferences('mailbox_state'));
        $version = trim((string) file_get_contents(__DIR__ . '/VERSION'));
        $content = html::tag('h2', ['class' => 'boxtitle'], $this->label('title'));
        $version_label = html::p('miab-mcp-version', 'MIAB-MCP v' . $this->escape($version));
        if (isset($state['error'])) {
            return html::div('formcontent', $content . $version_label . html::p('hint', $this->label('unavailable')));
        }
        if ($state['status'] === 'not_configured') {
            $content .= $version_label . html::p('hint', $this->label(
                !empty($state['credential_expired']) ? 'mailbox_access_expired' : 'not_configured'
            ));
            $content .= html::p('hint', html::tag('strong', [], $this->label('mailbox_admin_warning')));
            $content .= $this->form('mailbox_enable', 'mailbox_enable', 'mailbox_enable_confirm', '');
            return html::div('formcontent miab-mcp-settings', $content);
        }
        $content .= html::tag('section', ['class' => 'miab-mcp-section', 'aria-labelledby' => 'miab-mcp-connections'],
            html::div('miab-mcp-connections-header',
                html::tag('h3', ['id' => 'miab-mcp-connections'], $this->label('oauth_connections')) . $version_label
            )
            . $this->connections($state['oauth_endpoint'] ?? null, $state['connections'] ?? [], $state['available_folders'] ?? null)
        );
        if ($state['status'] === 'configured') {
            $content .= html::tag('section', ['class' => 'miab-mcp-section', 'aria-labelledby' => 'miab-mcp-defaults'],
                $this->defaults($state)
            );
            $content .= html::tag('section', ['class' => 'miab-mcp-section', 'aria-labelledby' => 'miab-mcp-mailbox'],
                html::tag('h3', ['id' => 'miab-mcp-mailbox'], $this->label('mailbox_settings'))
                . html::p('hint', $this->label('mailbox_refresh_hint'))
                . $this->form('mailbox_refresh', 'mailbox_refresh', 'mailbox_refresh_confirm', '')
                . $this->form('mailbox_disable', 'mailbox_disable', 'mailbox_disable_confirm', '')
            );
        }

        return html::div('formcontent miab-mcp-settings', $content);
    }

    private function defaults(array $state): string
    {
        $content = html::tag('h3', ['id' => 'miab-mcp-defaults'], $this->label('oauth_defaults'));
        $content .= html::p('hint', $this->label($state['defaults_enabled'] ? 'oauth_defaults_hint' : 'oauth_defaults_disabled'));
        if (!is_array($state['available_folders'])) {
            return $content . $this->details(['approved_folders' => $this->folder_summary($state['folders'])])
                . html::p('hint', $this->label('imap_unavailable'));
        }
        return $content . $this->folder_form($state['folders'], $state['available_folders']);
    }

    public function consent(): void
    {
        $this->register_handler('plugin.body', [$this, 'consent_body']);
        $this->rc->output->set_pagetitle($this->gettext('oauth_title'));
        $this->rc->output->send('plugin');
    }

    public function consent_body(): string
    {
        $handle = $_GET['_miab_oauth'] ?? null;
        $data = is_string($handle) ? $this->bridge(['action' => 'oauth_preview', 'id' => $handle]) : [];
        $heading = html::tag('h2', ['class' => 'boxtitle'], $this->label('oauth_title'));
        if (!isset($data['consent'], $data['client_name'], $data['callback_host'], $data['folders'], $data['tools'])) {
            return $heading . html::p('hint', $this->label($this->oauth_error($data['error'] ?? null)));
        }
        $items = array_map(fn ($folder) => html::tag('li', [], $this->escape($folder)), $data['folders']);
        $details = html::tag('dl', ['class' => 'propform'],
            html::tag('dt', [], $this->label('oauth_client'))
            . html::tag('dd', [], $this->escape($data['client_name']))
            . html::tag('dt', [], $this->label('oauth_callback'))
            . html::tag('dd', [], $this->escape($data['callback_host']))
            . html::tag('dt', [], $this->label('approved_folders'))
            . html::tag('dd', [], ($data['mode'] === 'all' ? $this->label('all_folders') : '') . html::tag('ul', [], implode('', $items)))
        );
        $fields = $this->hidden('_miab_action', 'oauth_decide')
            . $this->hidden('_miab_oauth', $data['consent'])
            . $details
            . $this->tool_choices($data['tools'], 'oauth_managed_tools_hint')
            . $this->replacement_choice($data['replacements'] ?? [])
            . $this->confirmation('oauth_confirm')
            . html::tag('button', ['type' => 'submit', 'name' => '_miab_decision', 'value' => 'approve', 'class' => 'btn btn-primary'],
                $this->label('oauth_approve'))
            . ' ' . html::tag('button', ['type' => 'submit', 'name' => '_miab_decision', 'value' => 'deny', 'class' => 'btn btn-secondary'],
                $this->label('oauth_deny'));
        return html::div('formcontent', $heading . $this->post_form($fields));
    }

    private function tool_choices(array $tools, string $hint): string
    {
        $switches = '';
        foreach (self::TOOLS as $tool) {
            if (!array_key_exists($tool, $tools)) {
                continue;
            }
            $switch = html::tag('label', [],
                html::tag('input', ['type' => 'checkbox', 'name' => '_miab_tools[]', 'value' => $tool,
                    'autocomplete' => 'off', 'checked' => $tools[$tool] ? 'checked' : null]) . ' ' . $this->label('oauth_tool_' . $tool)
            );
            if ($tool === 'send_message') {
                $switch .= html::p('hint miab-mcp-send-warning', $this->label('oauth_send_warning'));
            }
            $switches .= html::div('form-check', $switch);
        }
        return html::tag('fieldset', [], html::tag('legend', [], $this->label('oauth_permissions'))
            . html::p('hint', $this->label($hint)) . html::div('miab-mcp-folders', $switches));
    }

    private function replacement_choice(array $candidates): string
    {
        if (!$candidates) {
            return '';
        }
        $options = html::tag('option', ['value' => ''], $this->label('oauth_new_connection'));
        foreach ($candidates as $candidate) {
            $label = sprintf($this->label('oauth_replacement_option'),
                $this->escape($this->rc->format_date((int) $candidate['client_created'])),
                $this->last_used($candidate),
                $this->escape(substr($candidate['id'], 0, 10))
            );
            if (isset($candidate['display_name'])) {
                $label = $this->escape($candidate['display_name']) . ' — ' . $label;
            }
            $options .= html::tag('option', ['value' => $candidate['id']], $label);
        }
        $id = 'miab-mcp-replacement';
        return html::tag('label', ['for' => $id], $this->label('oauth_replace_connection'))
            . html::tag('select', ['name' => '_miab_replace', 'id' => $id, 'class' => 'form-control'], $options)
            . html::p('hint', $this->label('oauth_replace_hint'));
    }

    private function save_consent(): void
    {
        $id = $_POST['_miab_oauth'] ?? null;
        $decision = $_POST['_miab_decision'] ?? null;
        if (!is_string($id) || !in_array($decision, ['approve', 'deny'], true)) {
            $this->show_message('oauth_expired', 'error');
            return;
        }
        $payload = ['action' => 'oauth_' . $decision, 'id' => $id];
        if ($decision === 'approve') {
            $tools = $_POST['_miab_tools'] ?? [];
            if (!is_array($tools) || !$tools || array_filter($tools, static fn ($value) => !in_array($value, self::TOOLS, true))) {
                $this->show_message('oauth_invalid_tools', 'error');
                return;
            }
            $payload['tools'] = array_values($tools);
            $replacement = $_POST['_miab_replace'] ?? '';
            if (!is_string($replacement)) {
                $this->show_message('oauth_replacement_unavailable', 'error');
                return;
            }
            if ($replacement !== '') {
                $payload['replacement'] = $replacement;
            }
        }
        $result = $this->bridge($payload);
        $redirect = $result['redirect'] ?? '';
        $url = is_string($redirect) ? parse_url($redirect) : false;
        if (!empty($url['host']) && !isset($url['user']) && !isset($url['pass'])
            && !preg_match('/[\x00-\x20\x7f]/', $redirect)
            && ($url['scheme'] === 'https' || ($url['scheme'] === 'http'
                && in_array($url['host'], ['127.0.0.1', 'localhost', '[::1]'], true)))) {
            header('Referrer-Policy: no-referrer');
            header('Location: ' . $redirect, true, 303);
            exit;
        }
        $this->show_message($this->oauth_error($result['error'] ?? null), 'error');
    }

    private function oauth_error($code): string
    {
        $errors = ['oauth_expired', 'oauth_changed', 'oauth_limit', 'oauth_unavailable', 'not_configured',
            'imap_unavailable', 'invalid_selection', 'oauth_invalid_tools', 'oauth_replacement_unavailable'];
        return in_array($code, $errors, true) ? $code : 'oauth_unavailable';
    }

    private function connections(?string $endpoint, array $connections, ?array $choices): string
    {
        if ($endpoint === null) {
            return html::p('hint', $this->label('oauth_disabled'));
        }
        $content = html::tag('label', ['for' => 'miab-mcp-endpoint'], $this->label('public_endpoint'))
            . html::div('miab-mcp-copy',
                html::tag('input', ['type' => 'text', 'class' => 'form-control', 'id' => 'miab-mcp-endpoint',
                    'value' => $endpoint, 'readonly' => 'readonly'])
                . html::tag('button', ['type' => 'button', 'class' => 'btn btn-secondary', 'id' => 'miab-mcp-copy',
                    'hidden' => 'hidden', 'data-copied' => $this->gettext('copied'),
                    'data-copy-fallback' => $this->gettext('copy_fallback')], $this->label('copy_endpoint'))
            )
            . html::tag('div', ['role' => 'status', 'id' => 'miab-mcp-copy-status', 'class' => 'hint'], '');
        $active = '';
        $history = [];
        foreach ($connections as $item) {
            $status = in_array($item['status'], ['active', 'revoked', 'expired'], true) ? $item['status'] : 'expired';
            $action = $status === 'active' ? 'oauth_revoke' : 'oauth_hide';
            $alias = $item['display_name'] ?? null;
            $heading = html::tag('h4', [], $this->escape($alias ?? $item['name']));
            $entry = $status === 'active' ? $this->display_name_editor($item, $heading) : $heading;
            if ($alias !== null) {
                $entry .= html::p('hint', sprintf($this->label('oauth_registered_client'), $this->escape($item['name'])));
            }
            $entry .= $this->details([
                    'status' => $this->label($status),
                    'oauth_permissions' => implode(', ', array_map(
                        fn ($tool) => $this->label('oauth_tool_' . $tool), array_intersect(self::TOOLS, $item['tools'] ?? [])
                    )),
                    'approved_folders' => $this->folder_summary($item['folders']),
                    'last_used' => $this->last_used($item),
                ])
                . $this->form($action, $action . '_button', $action . '_confirm', $this->hidden('_miab_oauth', $item['id']));
            if ($status === 'active') {
                $tools = array_fill_keys($item['tools'] ?? [], true);
                if (!empty($item['managed_tools'])) {
                    $tools += array_fill_keys(self::TOOLS, false);
                }
                $hint = empty($item['managed_tools']) ? 'oauth_reconnect_required' : 'oauth_edit_tools_hint';
                $entry .= html::tag('details', ['class' => 'miab-mcp-folder-editor'],
                    html::tag('summary', [], $this->label('oauth_edit_tools'))
                    . $this->form('oauth_set_tools', 'oauth_save_tools', 'oauth_confirm_tools',
                        $this->hidden('_miab_oauth', $item['id']) . $this->tool_choices($tools, $hint))
                );
                if ($choices !== null) {
                    $entry .= html::tag('details', ['class' => 'miab-mcp-folder-editor'],
                        html::tag('summary', [], $this->label('oauth_edit_folders'))
                        . html::p('hint', $this->label('oauth_edit_hint'))
                        . $this->folder_form($item['folders'], $choices, $item['id'])
                    );
                }
                $active .= html::tag('article', ['class' => 'miab-mcp-connection'], $entry);
            } else {
                $history[] = html::tag('article', ['class' => 'miab-mcp-connection'], $entry);
            }
        }
        $content .= $active ?: html::p('hint', $this->label('oauth_none'));
        if ($history) {
            $content .= html::tag('details', ['class' => 'miab-mcp-history', 'open' => $this->show_history ? 'open' : null],
                html::tag('summary', [], sprintf($this->label('oauth_history'), count($history))) . implode('', $history)
            );
        }
        return $content;
    }

    private function display_name_editor(array $item, string $heading): string
    {
        $id = 'miab-mcp-display-name-' . $item['id'];
        $button = html::tag('button', ['type' => 'button', 'class' => 'btn btn-secondary btn-sm miab-mcp-edit-name',
            'aria-controls' => $id . '-editor', 'aria-expanded' => 'false', 'hidden' => 'hidden'],
            $this->label('oauth_edit_display_name'));
        $fields = $this->hidden('_miab_action', 'oauth_set_display_name') . $this->hidden('_miab_oauth', $item['id'])
            . html::tag('label', ['for' => $id], $this->label('oauth_display_name'))
            . html::tag('input', ['type' => 'text', 'class' => 'form-control', 'id' => $id, 'name' => '_miab_display_name',
                'value' => $item['display_name'] ?? '', 'placeholder' => $item['name'], 'aria-describedby' => $id . '-hint'])
            . html::tag('p', ['id' => $id . '-hint', 'class' => 'hint'], $this->label('oauth_display_name_hint'))
            . html::tag('button', ['type' => 'submit', 'class' => 'btn btn-primary btn-sm'], $this->label('save_button'));
        return html::div('miab-mcp-connection-heading', $heading . $button)
            . html::tag('div', ['id' => $id . '-editor', 'class' => 'miab-mcp-name-editor', 'hidden' => 'hidden'],
                $this->post_form($fields));
    }

    private function details(array $details): string
    {
        $pairs = '';
        foreach ($details as $label => $value) {
            $pairs .= html::div('', html::tag('dt', [], $this->label($label)) . html::tag('dd', [], $value));
        }
        return html::tag('dl', ['class' => 'miab-mcp-details'], $pairs);
    }

    private function last_used(array $item): string
    {
        return isset($item['last_used'])
            ? $this->escape($this->rc->format_date((int) $item['last_used'])) : $this->label('never');
    }

    private function folder_summary(?array $folders): string
    {
        return $folders === null ? $this->label('all_folders')
            : ($folders ? $this->escape(implode(', ', $folders)) : $this->label('no_folders'));
    }

    private function folder_form(?array $selected, array $available, ?string $connection = null): string
    {
        $all = $selected === null;
        $id = 'miab-mcp-mode' . ($connection === null ? '' : '-' . $connection);
        $mode = html::tag('select', ['name' => '_miab_mode', 'id' => $id, 'class' => 'form-control'],
            html::tag('option', ['value' => 'all', 'selected' => $all ? 'selected' : null], $this->label('all_folders'))
            . html::tag('option', ['value' => 'selected', 'selected' => $all ? null : 'selected'], $this->label('selected_folders'))
        );
        $choices = html::tag('label', ['for' => $id], $this->label('scope')) . $mode;
        $choices .= html::p('hint', $this->label('selection_hint'));
        $switches = '';
        foreach ($available as $folder) {
            $checked = $all || in_array($folder, $selected, true);
            $switches .= html::div('form-check', html::tag('label', [],
                html::tag('input', [
                    'type' => 'checkbox', 'name' => '_miab_folders[]', 'value' => $folder,
                    'checked' => $checked ? 'checked' : null,
                    'disabled' => $all ? 'disabled' : null,
                ]) . ' ' . $this->escape($folder)
            ));
        }

        $action = $connection === null ? 'oauth_set_defaults' : 'oauth_set_folders';
        $target = $connection === null ? '' : $this->hidden('_miab_oauth', $connection);
        return $this->form($action, 'save_button', 'confirm_save', $target . $choices . html::div('miab-mcp-folders', $switches));
    }

    private function form(string $action, string $button, string $confirmation, string $content): string
    {
        $style = in_array($action, ['oauth_set_defaults', 'oauth_set_folders', 'oauth_set_tools'], true) ? 'btn-primary' : 'btn-secondary';
        $form = $this->hidden('_miab_action', $action) . $content . $this->confirmation($confirmation)
            . html::tag('button', ['type' => 'submit', 'class' => 'btn ' . $style], $this->label($button));
        return $this->post_form($form);
    }

    private function hidden(string $name, string $value): string
    {
        return html::tag('input', ['type' => 'hidden', 'name' => $name, 'value' => $value]);
    }

    private function confirmation(string $name): string
    {
        return html::div('form-check miab-mcp-confirm', html::tag('label', [],
            html::tag('input', ['type' => 'checkbox', 'name' => '_miab_confirm', 'value' => '1', 'required' => 'required'])
            . ' ' . $this->label($name)
        ));
    }

    private function post_form(string $form): string
    {
        $secure_path = (bool) $this->rc->get_secure_url_token();

        return $this->rc->output->form_tag([
            'method' => 'post',
            'action' => $this->rc->url(['_task' => 'settings', '_action' => self::SAVE], false, false, $secure_path),
        ], $form);
    }

    private function label(string $name): string
    {
        return $this->escape($this->gettext($name));
    }

    private function escape(string $value): string
    {
        return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
    }

    private function bridge(?array $payload): array
    {
        $user = $this->rc->user;
        $account = $user && $user->ID ? $this->rc->get_user_name() : null;
        if (!is_string($account) || $account === '') {
            return ['error' => 'unavailable'];
        }

        return $this->exchange($account, $payload);
    }

    protected function exchange(string $account, ?array $payload): array
    {
        $key = trim((string) @file_get_contents(self::KEY));
        if (!preg_match('/\A[0-9a-f]{64}\z/D', $key) || !function_exists('curl_init')) {
            return ['error' => 'unavailable'];
        }

        $wire = '';
        $request = curl_init(self::BRIDGE);
        $options = [
            CURLOPT_HTTPHEADER => [
                'Accept: application/json',
                'Content-Type: application/json',
                'Authorization: Bearer ' . $key,
                'X-Miab-Mcp-Account: ' . base64_encode($account),
            ],
            CURLOPT_PROXY => '',
            CURLOPT_FOLLOWLOCATION => false,
            CURLOPT_PROTOCOLS => CURLPROTO_HTTP,
            CURLOPT_CONNECTTIMEOUT => 2,
            CURLOPT_TIMEOUT => 25,
            CURLOPT_WRITEFUNCTION => static function ($handle, $chunk) use (&$wire) {
                if (strlen($wire) + strlen($chunk) > 1024 * 1024) {
                    return 0;
                }
                $wire .= $chunk;
                return strlen($chunk);
            },
        ];
        if ($payload !== null) {
            $options[CURLOPT_POST] = true;
            $options[CURLOPT_POSTFIELDS] = json_encode($payload, JSON_THROW_ON_ERROR | JSON_INVALID_UTF8_SUBSTITUTE);
        }
        curl_setopt_array($request, $options);
        $success = curl_exec($request);
        $code = curl_getinfo($request, CURLINFO_RESPONSE_CODE);
        curl_close($request);

        $data = $success ? json_decode($wire, true) : null;
        if (!is_array($data) || ($code !== 200 && !isset($data['error']))) {
            return ['error' => 'unavailable'];
        }

        return $data;
    }
}
