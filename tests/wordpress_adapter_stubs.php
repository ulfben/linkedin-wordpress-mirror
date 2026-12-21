<?php
// Minimal WordPress doubles for exercising the real WP-CLI adapter entry point.
define('WP_CLI', true);
const TEST_SOURCE = 'urn:li:share:1000000000000000000';
const TEST_LEGACY_SLUG = 'linkedin-share-1000000000000000000';

class WP_CLI {
    public static function error($message) { throw new RuntimeException($message); }
    public static function line($message) { echo $message, PHP_EOL; }
}

class TestWpdb {
    public $posts = 'wp_posts';
    public $postmeta = 'wp_postmeta';
    public function esc_like($value) { return $value; }
    public function prepare($query, ...$args) { return $query; }
    public function get_col($query) {
        $case = getenv('LM_TEST_CASE');
        if (strpos($query, "post_type='attachment'") !== false) {
            return in_array($case, ['find_image', 'import_reuse'], true) ? [77] : [];
        }
        if ($case === 'new') { return []; }
        if ($case === 'duplicate') { return [42, 43]; }
        if ($case === 'deleted') { return [43, 42]; }
        return [42];
    }
}

$wpdb = new TestWpdb();
$test_filter = null;
$test_complete = getenv('LM_TEST_CASE') === 'existing' ? '1' : '';

function get_post($id) {
    if (getenv('LM_TEST_CASE') === 'deleted' && $id === 43) {
        return null;
    }
    return (object) [
        'ID' => $id,
        'post_name' => getenv('LM_TEST_CASE') === 'legacy' ? TEST_LEGACY_SLUG : 'test-a-readable-title',
    ];
}
function get_post_field($field, $id) { return get_post($id)->$field; }
function get_post_status($id) { return 'draft'; }
function get_post_meta($id, $key, $single) {
    global $test_complete;
    return $key === '_linkedin_mirror_source' ? TEST_SOURCE : $test_complete;
}
function update_post_meta($id, $key, $value) {
    global $test_complete;
    $test_complete = $value;
}
function get_userdata($id) { return (object) ['ID' => $id]; }
function get_attached_file($id) { return __FILE__; }
function wp_attachment_is_image($id) { return true; }
function wp_get_attachment_url($id) { return 'https://example.test/image.jpg'; }
function wp_slash($value) { return $value; }
function is_wp_error($value) { return false; }
function delete_post_thumbnail($id) {}
function get_post_thumbnail_id($id) { return 0; }
function wp_json_encode($value, $flags) { return json_encode($value, $flags); }
function current_time($format, $gmt) { return '2026-01-15 12:00:00'; }
function get_date_from_gmt($value) {
    return (new DateTimeImmutable($value, new DateTimeZone('UTC')))
        ->setTimezone(new DateTimeZone('Europe/Stockholm'))->format('Y-m-d H:i:s');
}
function add_filter($hook, $callback, $priority, $accepted_args) {
    global $test_filter;
    $test_filter = $callback;
    if ($accepted_args !== 2) { throw new RuntimeException('Date filter must receive the original post arguments.'); }
}
function remove_filter($hook, $callback) {}

function wp_insert_post($postarr, $error) {
    global $test_filter;
    if (!empty($postarr['post_name']) || $postarr['post_title'] !== 'A readable title') {
        throw new RuntimeException('Draft must leave the slug empty and preserve its title.');
    }
    if (($postarr['meta_input']['_linkedin_mirror_source'] ?? null) !== TEST_SOURCE) {
        throw new RuntimeException('Missing source metadata for duplicate prevention.');
    }
    $data = $postarr;
    $data['post_name'] = '';
    $data = $test_filter($data, $postarr);
    if ($data['post_date_gmt'] !== '2023-08-03 12:30:00' || $data['post_modified_gmt'] !== '2026-01-15 12:00:00') {
        throw new RuntimeException('Publication date must remain historical and modification date must be current.');
    }
    return 42;
}
