<?php

// Pass the original Roundcube 1.6.20 html.php and rcmail_output_html.php.
define('RCUBE_CHARSET', 'UTF-8');
define('RCUBE_INSTALL_PATH', __DIR__);
require $argv[1];

class rcmail_output
{
    protected $app;
    protected $env = [];
    protected $framed = false;
}

require $argv[2];
if (isset($argv[3])) {
    require $argv[3];
    if (!function_exists('slashify')) {
        function slashify($directory) { return rtrim($directory, '/') . '/'; }
    }
}

class StockForms extends rcmail_output_html
{
    public function __construct($app) { $this->app = $app; }
    public function finish($body) { return preg_replace_callback('/<form\s+([^>]+)>/i', [$this, 'alter_form_tag'], $body); }
}

class rcube_utils
{
    const INPUT_POST = 2;
}

class rcube_plugin
{
    protected function add_hook(...$args) {}
    protected function register_action(...$args) {}
    protected function register_handler(...$args) {}
    protected function include_script(...$args) {}
    protected function include_stylesheet(...$args) {}
    protected function gettext($name) { return rcmail::get_instance()->texts['miab_mcp.' . $name]; }
}

class ExampleOutput
{
    public array $messages = [];
    public function set_pagetitle($value) {}
    public function send($template) {}
    public function command($action, $message, $type) { $this->messages[] = [$message, $type]; }
    public function form_tag($attributes, $body) { return (new StockForms(rcmail::get_instance()))->form_tag($attributes, $body); }
}

class rcube_charset
{
    public static function convert(string $value, string $from, string $to): string
    {
        return mb_convert_encoding($value, $to, $from);
    }
}

class ExampleConfig
{
    public string $drafts_folder = 'Entw&APw-rfe';
    public string $sent_folder = 'Gesendet &- Archiv';

    public function get($name, $default)
    {
        return match ($name) {
            'drafts_mbox' => $this->drafts_folder,
            'sent_mbox' => $this->sent_folder,
            default => $default,
        };
    }
}

class rcmail
{
    public array $texts = [];
    public static $instance;
    public object $user;
    public ExampleOutput $output;
    public ExampleConfig $config;
    public array $shutdown = [];
    public string $comm_path = '/mail/';
    public function __construct() {
        $this->user = (object) ['ID' => 17];
        $this->output = new ExampleOutput();
        $this->config = new ExampleConfig();
    }
    public static function get_instance() { return self::$instance ??= new self(); }
    public function read_localization($directory, $language)
    {
        if (class_exists('rcube', false)) {
            $core = new class extends rcube {
                public function __construct() {}
                public function __destruct() {}
            };
            return $core->read_localization($directory, $language);
        }
        $text = [];
        foreach (array_unique(['en_US', $language]) as $locale) {
            $file = $directory . '/' . $locale . '.inc';
            if (is_readable($file)) {
                $labels = [];
                require $file;
                $text = array_replace($text, $labels);
            }
        }
        return $text;
    }

    public function load_language($language, $add, $merge)
    {
        $this->texts = array_replace($this->texts + $add, $merge);
    }

    public function get_user_name() { return 'a@example.test'; }
    public function get_user_password() { return 'synthetic-session-password'; }
    public function get_request_token() { return 'roundcube-csrf-token'; }
    public function get_secure_url_token() { return false; }
    public function check_request($mode) { return ($_POST['_token'] ?? '') === $this->get_request_token(); }
    public function url($args, $absolute, $full, $secure) { return '/mail/?' . http_build_query($args); }
    public function format_date($value) { return gmdate('Y-m-d H:i:s', $value); }
    public function overwrite_action($action) {}
    public function add_shutdown_function($callback) { $this->shutdown[] = $callback; }
}

require __DIR__ . '/../roundcube/miab_mcp/miab_mcp.php';

class PluginFixture extends miab_mcp
{
    public array $exchanges = [];
    public string $mode = 'selected';
    public array $folders = ['INBOX'];
    public bool $oauth_enabled = true;
    public string $status = 'configured';
    public bool $credential_expired = false;
    public array $hidden_connections = [];
    public ?array $connection_folders = ['Archive'];
    public ?string $display_name = null;

    protected function exchange(string $account, ?array $payload): array
    {
        $this->exchanges[] = [$account, $payload];
        if (($payload['action'] ?? '') === 'oauth_preview') {
            return ['consent' => 'synthetic-consent', 'client_name' => 'Grok <test>', 'callback_host' => 'grok.example.test',
                'folders' => ['Archive'], 'mode' => 'selected',
                'replacements' => [['id' => 'active-grant', 'last_used' => 2, 'client_created' => 1]], 'tools' => [
                    'list_folders' => true, 'search_messages' => true, 'get_message' => true,
                    'read_attachment' => true, 'move_message' => false, 'set_read_status' => false, 'create_folder' => false,
                    'create_draft' => false, 'send_message' => false,
                ]];
        }
        if (($payload['action'] ?? '') === 'oauth_approve') {
            return ['error' => 'oauth_expired'];
        }
        if (($payload['action'] ?? '') === 'oauth_set_defaults') {
            $this->mode = $payload['mode'];
            $this->folders = $payload['folders'];
        }
        if (($payload['action'] ?? '') === 'oauth_set_folders') {
            $this->connection_folders = $payload['mode'] === 'all' ? null : $payload['folders'];
        }
        if (($payload['action'] ?? '') === 'oauth_hide') {
            $this->hidden_connections[] = $payload['id'];
            return ['status' => 'hidden'];
        }
        if (($payload['action'] ?? '') === 'oauth_set_display_name') {
            $this->display_name = $payload['display_name'] === '' ? null : $payload['display_name'];
            return ['status' => 'saved'];
        }
        $available = ['INBOX', 'Archive', 'Test < & "'];
        $state = [
            'status' => $this->status, 'defaults_enabled' => true, 'credential_expired' => $this->credential_expired,
            'folders' => $this->mode === 'all' ? null : $this->folders, 'available_folders' => $available,
        ];
        if ($this->oauth_enabled) {
            $state['oauth_endpoint'] = 'https://mail.example.test/miab-mcp/mcp';
            $state['connections'] = $this->status === 'not_configured' ? [] : [
                ['name' => 'Grok <test>', 'display_name' => $this->display_name,
                    'id' => 'active-grant', 'folders' => $this->connection_folders, 'status' => 'active',
                    'last_used' => 2, 'managed_tools' => true, 'tools' => ['get_message', 'move_message']],
                ['name' => 'Old Grok', 'id' => 'old-grant', 'folders' => null, 'status' => 'revoked', 'last_used' => null],
                ['name' => 'Expired client', 'id' => 'expired-grant', 'folders' => ['INBOX'], 'status' => 'expired', 'last_used' => null],
            ];
            $state['connections'] = array_values(array_filter($state['connections'],
                fn ($item) => !in_array($item['id'], $this->hidden_connections, true)));
        }
        return $state;
    }
}

function verify(bool $condition, string $message): void
{
    if (!$condition) {
        throw new RuntimeException($message);
    }
}

function settings_xpath(string $page): DOMXPath
{
    $document = new DOMDocument();
    $document->loadHTML('<!doctype html><meta charset="UTF-8">' . $page, LIBXML_NOERROR | LIBXML_NOWARNING);
    return new DOMXPath($document);
}

function post_folder_form(DOMXPath $page, string $mode, array $folders): void
{
    $form = $page->query('//form[.//input[@name="_miab_action"][@value="oauth_set_defaults"]]')->item(0);
    verify($form !== null, 'Expected folder form exists');
    verify($page->query('.//option[@value="' . $mode . '"]', $form)->length === 1, 'Expected mode exists');
    $_POST = ['_miab_mode' => $mode];
    foreach ($page->query('.//input', $form) as $input) {
        $name = $input->getAttribute('name');
        $value = $input->getAttribute('value');
        if ($name === '_miab_folders[]') {
            if (in_array($value, $folders, true)) {
                $_POST['_miab_folders'][] = $value;
            }
        } else {
            $_POST[$name] = $value;
        }
    }
    $_SERVER['REQUEST_METHOD'] = 'POST';
}

$translations = [
    'en_US' => ['MCP access', 'Move messages', 'Inactive connections (2)', 'Change display name',
        'Connect MCP client', 'Approve selected tools', 'Revoke connection'],
    'de_DE' => ['MCP-Zugriff', 'Nachrichten verschieben', 'Inaktive Verbindungen (2)', 'Anzeigename ändern',
        'MCP-Client verbinden', 'Ausgewählte Tools freigeben', 'Verbindung widerrufen'],
    'fr_FR' => ['Accès MCP', 'Déplacer des messages', 'Connexions inactives (2)', 'Modifier le nom affiché',
        'Connecter un client MCP', 'Autoriser les outils sélectionnés', 'Révoquer la connexion'],
    'es_ES' => ['Acceso MCP', 'Mover mensajes', 'Conexiones inactivas (2)', 'Cambiar el nombre visible',
        'Conectar un cliente MCP', 'Autorizar las herramientas seleccionadas', 'Revocar conexión'],
    'it_IT' => ['Accesso MCP', 'Sposta messaggi', 'Connessioni inattive (2)', 'Modifica il nome visualizzato',
        'Collega un client MCP', 'Autorizza gli strumenti selezionati', 'Revoca la connessione'],
    'ru_RU' => ['Доступ MCP', 'Перемещать письма', 'Неактивные подключения (2)', 'Изменить отображаемое имя',
        'Подключение клиента MCP', 'Разрешить выбранные инструменты', 'Отозвать подключение'],
    'ka_GE' => ['MCP წვდომა', 'წერილების გადატანა', 'არააქტიური კავშირები (2)', 'საჩვენებელი სახელის შეცვლა',
        'MCP კლიენტის დაკავშირება', 'შერჩეული ხელსაწყოების დაშვება', 'კავშირის გაუქმება'],
    'bg_BG' => ['MCP достъп', 'Преместване на съобщения', 'Неактивни връзки (2)', 'Промяна на показваното име',
        'Свържете MCP клиент', 'Одобрете избраните инструменти', 'Прекратете връзката'],
    'cs_CZ' => ['Přístup k MCP', 'Přesunout zprávy', 'Neaktivní připojení (2)', 'Změnit zobrazovaný název',
        'Připojte klienta MCP', 'Schválit vybrané nástroje', 'Zrušit připojení'],
    'da_DK' => ['MCP-adgang', 'Flyt beskeder', 'Inaktive forbindelser (2)', 'Skift visningsnavn',
        'Tilslut MCP-klient', 'Godkend udvalgte værktøjer', 'Tilbagekald forbindelsen'],
    'el_GR' => ['Πρόσβαση MCP', 'Μετακίνηση μηνυμάτων', 'Ανενεργές συνδέσεις (2)', 'Αλλαγή εμφανιζόμενου ονόματος',
        'Σύνδεση πελάτη MCP', 'Έγκριση επιλεγμένων εργαλείων', 'Ανάκληση σύνδεσης'],
    'et_EE' => ['MCP-juurdepääs', 'Teisalda sõnumeid', 'Mitteaktiivsed ühendused (2)', 'Muutke kuvatavat nime',
        'Ühendage MCP klient', 'Kinnitage valitud tööriistad', 'Ühenduse tühistamine'],
    'fi_FI' => ['MCP-käyttö', 'Siirrä viestejä', 'Ei-aktiiviset yhteydet (2)', 'Vaihda näyttönimi',
        'Yhdistä MCP-asiakas', 'Hyväksy valitut työkalut', 'Peruuta yhteys'],
    'hr_HR' => ['MCP pristup', 'Premjesti poruke', 'Neaktivne veze (2)', 'Promjena imena za prikaz',
        'Spojite MCP klijent', 'Odobrite odabrane alate', 'Opozovi vezu'],
    'hu_HU' => ['MCP hozzáférés', 'Üzenetek áthelyezése', 'Inaktív kapcsolatok (2)', 'Megjelenítési név módosítása',
        'Csatlakoztassa az MCP klienst', 'A kiválasztott eszközök jóváhagyása', 'Kapcsolat visszavonása'],
    'lt_LT' => ['MCP prieiga', 'Perkelti pranešimus', 'Neaktyvūs ryšiai (2)', 'Keisti rodomą pavadinimą',
        'Prijunkite MCP klientą', 'Patvirtinti pasirinktus įrankius', 'Atšaukti ryšį'],
    'lv_LV' => ['MCP piekļuve', 'Pārvietot ziņas', 'Neaktīvi savienojumi (2)', 'Mainīt parādāmo nosaukumu',
        'Pievienojiet MCP klientu', 'Apstipriniet atlasītos rīkus', 'Atsaukt savienojumu'],
    'nb_NO' => ['MCP-tilgang', 'Flytt meldinger', 'Inaktive tilkoblinger (2)', 'Endre visningsnavn',
        'Koble til MCP-klient', 'Godkjenn utvalgte verktøy', 'Opphev tilkoblingen'],
    'nl_NL' => ['MCP-toegang', 'Berichten verplaatsen', 'Inactieve verbindingen (2)', 'Weergavenaam wijzigen',
        'Sluit MCP-client aan', 'Geselecteerde tools goedkeuren', 'Verbinding intrekken'],
    'pl_PL' => ['Dostęp do MCP', 'Przenieś wiadomości', 'Nieaktywne połączenia (2)', 'Zmień nazwę wyświetlaną',
        'Podłącz klienta MCP', 'Zatwierdź wybrane narzędzia', 'Odwołaj połączenie'],
    'pt_BR' => ['Acesso MCP', 'Mover mensagens', 'Conexões inativas (2)', 'Alterar nome de exibição',
        'Conectar cliente MCP', 'Aprovar ferramentas selecionadas', 'Revogar conexão'],
    'pt_PT' => ['Acesso MCP', 'Mover mensagens', 'Ligações inativas (2)', 'Alterar nome a apresentar',
        'Ligar cliente MCP', 'Aprovar ferramentas selecionadas', 'Revogar ligação'],
    'ro_RO' => ['Acces MCP', 'Mutați mesajele', 'Conexiuni inactive (2)', 'Schimbați numele afișat',
        'Conectați clientul MCP', 'Aprobați instrumentele selectate', 'Revocați conexiunea'],
    'sk_SK' => ['Prístup k MCP', 'Presunúť správy', 'Neaktívne pripojenia (2)', 'Zmeňte zobrazovaný názov',
        'Pripojte klienta MCP', 'Schváľte vybrané nástroje', 'Zrušiť pripojenie'],
    'sv_SE' => ['MCP-åtkomst', 'Flytta meddelanden', 'Inaktiva anslutningar (2)', 'Ändra visningsnamn',
        'Anslut MCP-klient', 'Godkänn valda verktyg', 'Återkalla anslutningen'],
    'tr_TR' => ['MCP erişimi', 'Mesajları taşı', 'Etkin olmayan bağlantılar (2)', 'Görünen adı değiştir',
        'MCP istemcisini bağlayın', 'Seçilen araçları onayla', 'Bağlantıyı iptal et'],
];
$english_labels = null;
$catalog_files = glob(__DIR__ . '/../roundcube/miab_mcp/localization/*.inc');
$catalog_locales = array_map(fn($file) => basename($file, '.inc'), $catalog_files);
sort($catalog_locales);
$tested_locales = array_keys($translations);
sort($tested_locales);
verify($catalog_locales === $tested_locales, 'Every installed catalog has UI and consent coverage');
foreach ($translations as $locale => [$title, $move_label, $history_label, $rename_label, $consent_title, $approve, $revoke]) {
    require __DIR__ . '/../roundcube/miab_mcp/localization/' . $locale . '.inc';
    $english_labels ??= $labels;
    verify(array_keys($labels) === array_keys($english_labels), 'Locale defines all English labels');
    foreach ($labels as $key => $label) {
        preg_match_all('/%(?:[0-9]+\$)?[ds]/', $label, $placeholders);
        preg_match_all('/%(?:[0-9]+\$)?[ds]/', $english_labels[$key], $english_placeholders);
        sort($placeholders[0]);
        sort($english_placeholders[0]);
        verify(trim($label) !== '' && $placeholders[0] === $english_placeholders[0], 'Valid localized label ' . $key);
    }
    $_SESSION['language'] = $locale;
    $_SERVER['HTTP_ACCEPT_LANGUAGE'] = $locale === 'fr_FR' ? 'de-DE' : 'fr-CA';
    $plugin = new PluginFixture();
    $plugin->init();
    $rc = rcmail::get_instance();
    $rc->config->drafts_folder = 'Entw&APw-rfe';
    $rc->config->sent_folder = 'Gesendet &- Archiv';
    $renderer = new StockForms($rc);
    $_GET = ['drafts_folder' => 'Drafts'];
    $page = $renderer->finish($plugin->body());
    verify(end($plugin->exchanges) === ['a@example.test', ['action' => 'mailbox_state', 'drafts_folder' => 'Entwürfe', 'sent_folder' => 'Gesendet & Archiv']],
        'The bridge receives the decoded Roundcube folder and ignores browser values');
    $prefs = ['prefs' => ['sent_mbox' => 'Gesendet &- Archiv']];
    verify($plugin->preferences_update($prefs) === $prefs && count($rc->shutdown) === 1,
        'Special-folder changes queue synchronization and leave the native save alone');
    $rc->config->drafts_folder = 'Entw&APw-rfe &- Archiv';
    $callback = array_pop($rc->shutdown);
    $callback();
    verify(end($plugin->exchanges) === ['a@example.test', [
        'action' => 'mailbox_sync_special_folders', 'drafts_folder' => 'Entwürfe & Archiv', 'sent_folder' => 'Gesendet & Archiv',
    ]],
        'Synchronization uses effective preferences after the native save');
    $version = trim(file_get_contents(__DIR__ . '/../roundcube/miab_mcp/VERSION'));
    $header = settings_xpath($page)->query('//h2[@class="boxtitle"]')->item(0);
    verify($header && $header->textContent === $title, 'The settings heading is localized');
    $header->parentNode->removeChild($header);
    $connections_header = (new DOMXPath($header->ownerDocument))
        ->query('//section[@aria-labelledby="miab-mcp-connections"]/div[@class="miab-mcp-connections-header"]')->item(0);
    verify($connections_header && $connections_header->firstElementChild->getAttribute('id') === 'miab-mcp-connections',
        'The OAuth heading starts the shared header after Elastic detaches the box title');
    $version_label = $connections_header->firstElementChild->nextElementSibling;
    verify($version_label && $version_label->textContent === 'MIAB-MCP v' . $version,
        'The version shares the header with the OAuth heading');
    verify(str_contains($page, '1970-01-01 00:00:02'), 'OAuth last use is rendered');
    verify(str_contains($page, 'Test &lt; &amp; &quot;'), 'Folder names are escaped');
    verify(str_contains($page, 'roundcube-csrf-token'), 'CSRF token is present');
    verify(!str_contains($page, 'a@example.test'), 'No identity is sent as a form field');
    $view = settings_xpath($page);
    verify(str_contains($page, $revoke), 'Revocation action localizes');
    verify(!str_contains($page, '127.0.0.1:18765'), 'The management listener URL is hidden');
    verify($view->query('//form[.//input[@value="oauth_set_folders"]]//select[@id="miab-mcp-mode-active-grant"]')->length === 1,
        'Each active connection has its own folder editor');
    verify(str_contains($page, $move_label), 'The connection displays the localized move permission');
    verify($view->query('(//section)[1][@aria-labelledby="miab-mcp-connections"]')->length === 1, 'OAuth connections are the first settings section');
    verify($view->query('//input[@id="miab-mcp-endpoint"][@value="https://mail.example.test/miab-mcp/mcp"][@readonly]')->length === 1,
        'The public URL comes from the authenticated bridge');
    verify($view->query('//article[not(ancestor::details)]//form[.//input[@value="active-grant"]]//input[@value="oauth_revoke"]')->length === 1,
        'The active grant stays visible with its revoke action');
    $history = $view->query('//details[@class="miab-mcp-history"][not(@open)]')->item(0);
    verify($history && $view->query('./summary', $history)->item(0)->textContent === $history_label,
        'The localized inactive history is collapsed by default');
    verify($view->query('.//form[.//input[@value="old-grant" or @value="expired-grant"]]//input[@value="oauth_hide"]', $history)->length === 2
        && $view->query('.//input[@value="oauth_revoke"]', $history)->length === 0,
        'Both inactive statuses offer removal from history');
    $tool_form = '//form[.//input[@value="oauth_set_tools"]]';
    verify($view->query($tool_form . '//input[@value="move_message"][@checked]')->length === 1
        && $view->query($tool_form . '//input[@value="create_folder"][not(@checked)]')->length === 1
        && $view->query($tool_form . '//input[@value="create_draft"][not(@checked)]')->length === 1
        && $view->query($tool_form . '//input[@value="send_message"][not(@checked)]')->length === 1,
        'Editable tool switches reflect the current grants');
    verify($view->query('//form')->length === 9 && $view->query('//form[count(.//input[@name="_token"]) != 1]')->length === 0,
        'Roundcube inserts exactly one CSRF token per settings form');
    $rename_button = $view->query('//h4/following-sibling::button[@aria-controls="miab-mcp-display-name-active-grant-editor"]');
    verify($rename_button->length === 1 && $rename_button->item(0)->textContent === $rename_label,
        'The localized rename button sits next to the active connection name');
    $_POST = ['_miab_action' => 'oauth_set_display_name', '_miab_oauth' => 'active-grant',
        '_miab_display_name' => 'Grok <privat> & "'];
    $_SERVER['REQUEST_METHOD'] = 'POST';
    $before = count($plugin->exchanges);
    $plugin->save();
    verify(count($plugin->exchanges) === $before, 'Renaming still requires the Roundcube CSRF token');
    $_POST['_token'] = 'roundcube-csrf-token';
    $plugin->save();
    verify(end($plugin->exchanges) === ['a@example.test', ['action' => 'oauth_set_display_name',
        'id' => 'active-grant', 'display_name' => $_POST['_miab_display_name']]],
        'Only the selected alias and grant are sent with the signed-in identity');
    $renamed = $renderer->finish($plugin->body());
    verify(str_contains($renamed, '<h4>Grok &lt;privat&gt; &amp; &quot;</h4>')
        && str_contains($renamed, 'Grok &lt;test&gt;</p>'),
        'The escaped alias and registered name appear together');
    $renamed_view = settings_xpath($renamed);
    verify($renamed_view->query('//div[label/input[@value="send_message"]]/p[contains(@class,"miab-mcp-send-warning")]')->length > 0,
        'The send permission has its security warning beside the checkbox');
    verify($renamed_view->query('//input[@id="miab-mcp-display-name-active-grant"]')->item(0)->getAttribute('value')
        === $_POST['_miab_display_name'], 'The input safely contains the current alias');
    $_POST['_miab_display_name'] = '';
    $plugin->save();
    verify(str_contains($plugin->body(), '<h4>Grok &lt;test&gt;</h4>'), 'Saving an empty alias restores the registered name');
    $plugin->status = 'not_configured';
    $missing = settings_xpath($renderer->finish($plugin->body()));
    verify($missing->query('//input[@id="miab-mcp-endpoint"]')->length === 0
        && $missing->query('//form[.//input[@value="mailbox_enable"]]')->length === 1,
        'An unconfigured account sees only the enrollment form');
    verify($missing->query('//input[@name="password"]')->length === 0, 'No password field is rendered in the browser');
    verify($missing->query('//p/strong[contains(., "MIAB")]')->length === 1,
        'The enrollment page prominently warns about administrator credentials');
    verify($missing->query('//form[.//input[@value="mailbox_enable"]]//label[contains(., "MIAB")]')->length === 1,
        'The enrollment checkbox includes the administrator password disclosure');
    $plugin->credential_expired = true;
    $expired_view = settings_xpath($renderer->finish($plugin->body()));
    $hints = array_map(fn ($node) => $node->textContent, iterator_to_array($expired_view->query('//p[@class="hint"]')));
    verify(in_array(rcmail::get_instance()->texts['miab_mcp.mailbox_access_expired'], $hints, true)
        && $expired_view->query('//form[.//input[@value="mailbox_enable"]]')->length === 1,
        'An expired credential displays the localized notice and offers setup again');
    $plugin->credential_expired = false;
    $plugin->status = 'configured';
    $plugin->oauth_enabled = false;
    verify(!str_contains($plugin->body(), 'id="miab-mcp-endpoint"'), 'OAuth disabled hides the public URL');
    $plugin->oauth_enabled = true;

    $_POST = ['_token' => 'roundcube-csrf-token', '_miab_confirm' => '1', '_miab_action' => 'mailbox_enable',
        'account' => 'b@example.test', 'password' => 'forged'];
    $_SERVER['REQUEST_METHOD'] = 'POST';
    $prior_post = $_POST;
    unset($_POST['_miab_confirm']);
    $prior_exchanges = count($plugin->exchanges);
    $plugin->save();
    verify(count($plugin->exchanges) === $prior_exchanges, 'Enrollment requires confirmation of password storage');
    $_POST = $prior_post;
    $plugin->save();
    verify(end($plugin->exchanges) === ['a@example.test', ['action' => 'mailbox_enable', 'password' => 'synthetic-session-password']],
        'Only the credential from the signed-in Roundcube session is forwarded to the local bridge');

    $plugin->exchanges = [];
    $_GET = ['account' => 'b@example.test'];
    $_POST = [
        '_miab_confirm' => '1', '_miab_action' => 'oauth_set_defaults',
        '_miab_mode' => 'selected', '_miab_folders' => ['INBOX', 'Test < & "'], 'account' => 'b@example.test',
    ];
    $_SERVER['HTTP_X_MIAB_MCP_ACCOUNT'] = 'b@example.test';
    $_SERVER['REQUEST_METHOD'] = 'POST';
    $plugin->save();
    verify(!$plugin->exchanges, 'Mutation requires Roundcube CSRF');

    $_POST['_token'] = 'roundcube-csrf-token';
    $_SERVER['REQUEST_METHOD'] = 'GET';
    $plugin->save();
    verify(!$plugin->exchanges, 'GET cannot mutate grants');

    $_SERVER['REQUEST_METHOD'] = 'POST';
    $_POST['_miab_confirm'] = '0';
    $plugin->save();
    verify(!$plugin->exchanges, 'Mutation requires confirmation');

    $_POST['_miab_confirm'] = '1';
    $plugin->save();
    verify($plugin->exchanges === [['a@example.test', [
        'action' => 'oauth_set_defaults', 'mode' => 'selected', 'folders' => ['INBOX', 'Test < & "'],
    ]]], 'Only the authenticated account reaches the bridge');

    $plugin->mode = 'all';
    $initial = settings_xpath($renderer->finish($plugin->body()));
    verify($initial->query('//input[@name="_miab_folders[]"][@checked][@disabled]')->length === 3,
        'All personal folders render checked and locked in all-folders mode');
    post_folder_form($initial, 'selected', ['Archive']);
    $plugin->save();
    verify(end($plugin->exchanges) === ['a@example.test', [
        'action' => 'oauth_set_defaults', 'mode' => 'selected', 'folders' => ['Archive'],
    ]], 'Switching to selected folders and checking Archive saves a limited grant');
    $saved = settings_xpath($renderer->finish($plugin->body()));
    verify($saved->query('//form[.//input[@value="oauth_set_defaults"]]//input[@name="_miab_folders[]"][@value="Archive"][@checked]')->length === 1,
        'Archive remains checked after rendering the saved grant');
    verify($saved->query('//input[@name="_miab_confirm"][@checked]')->length === 0,
        'Confirmation resets after saving');

    post_folder_form($saved, 'all', []);
    $_POST['_miab_folders'] = ['Archive'];
    $before = count($plugin->exchanges);
    $plugin->save();
    verify(count($plugin->exchanges) === $before, 'Ambiguous all-folders requests do not change the grant');

    post_folder_form($saved, 'all', []);
    $plugin->save();
    verify(end($plugin->exchanges) === ['a@example.test', [
        'action' => 'oauth_set_defaults', 'mode' => 'all', 'folders' => [],
    ]], 'Selecting all folders restores the all-folders grant');

    $_POST['_miab_action'] = 'oauth_set_folders';
    $_POST['_miab_oauth'] = 'active-grant';
    $_POST['_miab_mode'] = 'selected';
    $_POST['_miab_folders'] = ['INBOX'];
    $plugin->save();
    verify(end($plugin->exchanges) === ['a@example.test', [
        'action' => 'oauth_set_folders', 'mode' => 'selected', 'folders' => ['INBOX'], 'id' => 'active-grant',
    ]], 'The connection folder editor sends only the selected grant and signed-in owner');
    $_POST['_miab_action'] = 'oauth_revoke';
    $_POST['_miab_oauth'] = 'active-grant';
    $plugin->save();
    verify(end($plugin->exchanges) === ['a@example.test', ['action' => 'oauth_revoke', 'id' => 'active-grant']],
        'OAuth revocation targets the connection within the authenticated account');
    $_POST['_miab_action'] = 'oauth_hide';
    $_POST['_miab_oauth'] = 'old-grant';
    unset($_POST['_token']);
    $before = count($plugin->exchanges);
    $plugin->save();
    verify(count($plugin->exchanges) === $before, 'History removal also requires CSRF');
    $_POST['_token'] = 'roundcube-csrf-token';
    $plugin->save();
    verify(end($plugin->exchanges) === ['a@example.test', ['action' => 'oauth_hide', 'id' => 'old-grant']],
        'Only the selected history entry is sent with the authenticated identity');
    $after_hide = settings_xpath($renderer->finish($plugin->body()));
    verify($after_hide->query('//input[@value="old-grant"]')->length === 0
        && $after_hide->query('//details[@open]//input[@value="expired-grant"]')->length === 1
        && $after_hide->query('//article[not(ancestor::details)]//form[.//input[@value="oauth_revoke"]]//input[@value="active-grant"]')->length === 1,
        'Removing one item leaves the other history entry open and the active grant visible');
    $_POST['_miab_oauth'] = 'expired-grant';
    $plugin->save();
    verify(settings_xpath($plugin->body())->query('//details[@class="miab-mcp-history"]')->length === 0,
        'The history section disappears when empty');
    rcmail::get_instance()->user->ID = 0;
    $plugin->exchanges = [];
    $plugin->save();
    verify(!$plugin->exchanges, 'No bridge access without an authenticated session');
    rcmail::get_instance()->user->ID = 17;
    $plugin->exchanges = [];
    $_GET['_miab_oauth'] = 'synthetic-request';
    $page = $renderer->finish($plugin->consent_body());
    verify(str_contains($page, 'Grok &lt;test&gt;') && str_contains($page, 'Archive'),
        'OAuth consent shows the escaped client and actual folders');
    verify($plugin->exchanges === [['a@example.test', ['action' => 'oauth_preview', 'id' => 'synthetic-request']]],
        'OAuth consent preview receives only the signed-in identity');
    verify(str_contains($page, 'synthetic-consent') && str_contains($page, 'roundcube-csrf-token'),
        'OAuth form binds the pending request and includes CSRF');
    verify(settings_xpath($page)->query('//form//input[@name="_token"]')->length === 1,
        'Roundcube inserts exactly one CSRF token in the consent form');
    $consent = settings_xpath($page);
    verify(str_contains($page, $consent_title) && str_contains($page, $approve),
        'OAuth consent and approval action localize');
    verify($consent->query('//select[@name="_miab_replace"]/option[1][@value=""]')->length === 1
        && $consent->query('//select[@name="_miab_replace"]/option[@value="active-grant"]')->length === 1,
        'Consent offers new and explicit replacement choices');
    verify($consent->query('//input[@name="_miab_tools[]"][@checked]')->length === 4
        && $consent->query('//input[@name="_miab_tools[]"][@value="move_message"][not(@checked)]')->length === 1
        && $consent->query('//input[@name="_miab_tools[]"][@value="set_read_status"][not(@checked)]')->length === 1
        && $consent->query('//input[@name="_miab_tools[]"][@value="create_folder"][not(@checked)]')->length === 1
        && $consent->query('//input[@name="_miab_tools[]"][@value="create_draft"][not(@checked)]')->length === 1
        && $consent->query('//input[@name="_miab_tools[]"][@value="send_message"][not(@checked)]')->length === 1,
        'OAuth presents four enabled reading controls and separate unchecked write controls');
    $_POST = ['_token' => 'roundcube-csrf-token', '_miab_confirm' => '1', '_miab_oauth' => 'synthetic-consent',
        '_miab_action' => 'oauth_decide', '_miab_decision' => 'approve', '_miab_tools' => ['get_message', 'move_message']];
    $plugin->save();
    verify(end($plugin->exchanges) === ['a@example.test', [
        'action' => 'oauth_approve', 'id' => 'synthetic-consent', 'tools' => ['get_message', 'move_message'],
    ]], 'OAuth approval submits exactly the selected tools under the existing CSRF protection');
    $_POST['_miab_replace'] = 'active-grant';
    $plugin->save();
    verify(end($plugin->exchanges) === ['a@example.test', [
        'action' => 'oauth_approve', 'id' => 'synthetic-consent', 'tools' => ['get_message', 'move_message'],
        'replacement' => 'active-grant',
    ]], 'OAuth approval sends only the expressly selected replacement');
}

$switches = [
    'ka_GE' => 'MCP წვდომა', 'fr_FR' => 'Accès MCP', 'de_DE' => 'MCP-Zugriff',
    'fr_CA' => 'Accès MCP', 'fr' => 'Accès MCP', 'de-CH' => 'MCP-Zugriff',
    'es_419' => 'Acceso MCP', 'es_AR' => 'Acceso MCP', 'ja_JP' => 'MCP access',
    'nl_BE' => 'MCP-toegang', 'no' => 'MCP-tilgang',
];
foreach ($switches as $locale => $title) {
    $_SESSION['language'] = $locale;
    $plugin = new PluginFixture();
    $plugin->init();
    $heading = settings_xpath($plugin->body())->query('//h2[@class="boxtitle"]')->item(0);
    verify($heading && $heading->textContent === $title, 'The plugin follows the session locale and falls back by language');
    verify($_SESSION['language'] === $locale, 'The plugin does not change the Roundcube session language');
}

foreach ([
    'pt-br' => 'Alterar nome de exibição',
    'pt_PT' => 'Alterar nome a apresentar',
    'pt' => 'Alterar nome a apresentar',
    'pt_AO' => 'Alterar nome a apresentar',
] as $locale => $rename_label) {
    $_SESSION['language'] = $locale;
    $plugin = new PluginFixture();
    $plugin->init();
    verify(rcmail::get_instance()->texts['miab_mcp.oauth_edit_display_name'] === $rename_label,
        'Portuguese catalogs use the selected regional variant or the European Portuguese fallback');
}

printf("PASS: %d Roundcube locales, locale switching, version, history, folder modes, CSRF and session-bound identity.\n",
    count($translations));
