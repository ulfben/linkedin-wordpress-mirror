<?php
// Minimal WordPress doubles for exercising the real WP-CLI adapter entry point.
define('WP_CLI', true);
const TEST_SOURCE = 'urn:li:share:1000000000000000000';
const TEST_LEGACY_SLUG = 'linkedin-share-1000000000000000000';
const TEST_PENDING_SLUG = 'linkedin-mirror-pending-befa69de5cc92c7b60b1';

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
            if (strpos($query, '_linkedin_mirror_image_source') === false
                || strpos($query, '_linkedin_mirror_post_source') === false) {
                throw new RuntimeException('Attachment lookup must join both LinkedIn identity keys.');
            }
            return in_array($case, ['find_image', 'import_reuse'], true) ? [77] : [];
        }
        if (strpos($query, 'post_content LIKE') !== false) {
            if ($case === 'content') { return [42]; }
            if ($case === 'content_duplicate') { return [42, 43]; }
            if ($case === 'new') { return []; }
            throw new RuntimeException('Content lookup ran after a source or slug match.');
        }
        if (strpos($query, 'LIMIT 2') === false || strpos($query, 'm.meta_value=%s') === false) {
            throw new RuntimeException('Post lookup must query source metadata with a limit.');
        }
        if ($case === 'new') { return []; }
        if ($case === 'content' || $case === 'content_duplicate') { return []; }
        if ($case === 'duplicate') { return [42, 43]; }
        if ($case === 'deleted') { return [43, 42]; }
        return [42];
    }
    public function get_results($query) {
        $case = getenv('LM_TEST_CASE');
        if (strpos($query, "c.meta_key='_linkedin_mirror_complete'") !== false) {
            if ($case === 'reconcile_imports') {
                return [
                    (object) ['ID' => 42, 'urn' => TEST_SOURCE],
                    (object) ['ID' => 43, 'urn' => 'urn:li:share:1000000000000000003'],
                ];
            }
            return [];
        }
        if (strpos($query, '_linkedin_mirror_source') !== false) {
            if ($case === 'reconcile_sources') {
                return [(object) ['ID' => 42, 'post_status' => 'pending']];
            }
            return [];
        }
        throw new RuntimeException('Unexpected query in the reconcile stub.');
    }
}

$wpdb = new TestWpdb();
$test_filter = null;
$case = getenv('LM_TEST_CASE');
$test_complete = $case === 'existing' ? '1' : '';
$test_post_status = in_array($case, ['published_legacy', 'pending'], true) ? ($case === 'pending' ? 'pending' : 'publish') : 'draft';
$test_source = in_array($case, ['slug', 'content', 'content_duplicate', 'published_legacy'], true) ? '' : TEST_SOURCE;
$test_post_name = 'test-a-readable-title';
if (in_array($case, ['legacy', 'slug', 'published_legacy'], true)) {
    $test_post_name = TEST_LEGACY_SLUG;
} elseif ($case === 'interrupted') {
    $test_post_name = TEST_PENDING_SLUG;
}

function get_post($id) {
    global $test_post_name, $test_post_status;
    if (getenv('LM_TEST_CASE') === 'deleted' && $id === 43) {
        return null;
    }
    return (object) [
        'ID' => $id,
        'post_status' => $test_post_status,
        'post_name' => $id === 42 ? $test_post_name : 'some-other-post',
        'post_content' => '',
    ];
}
function get_post_field($field, $id) { return get_post($id)->$field; }
function get_post_status($id) { global $test_post_status; return $test_post_status; }
function get_post_meta($id, $key, $single) {
    global $test_complete, $test_source;
    if ($key === '_linkedin_mirror_source') {
        return $id === 42 ? $test_source : TEST_SOURCE;
    }
    return $test_complete;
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
function term_exists($id, $taxonomy) {
    return getenv('LM_TEST_CASE') === 'missing_term' ? null : $id;
}
function wp_get_upload_dir() {
    return [
        'basedir' => getenv('LM_TEST_CASE') === 'unwritable_uploads' ? '/nonexistent/linkedin-mirror-uploads' : sys_get_temp_dir(),
        'error' => getenv('LM_TEST_CASE') === 'no_uploads' ? 'Upload directory is not writable' : false,
    ];
}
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

function parse_blocks($content) {
    return [
        ['blockName' => null, 'innerHTML' => ''],
        ['blockName' => 'core/paragraph', 'innerHTML' => '<p>Post text</p>'],
        ['blockName' => 'core/paragraph', 'innerHTML' => '<p><em><a href="https://www.linkedin.com/feed/update/'
            . TEST_SOURCE . '/">Originally posted on LinkedIn</a></em></p>'],
    ];
}
function wp_strip_all_tags($html) { return strip_tags($html); }

function wp_insert_post($postarr, $error) {
    global $test_filter, $test_post_name;
    $case = getenv('LM_TEST_CASE');
    if ($postarr['post_title'] !== 'A readable title' || $postarr['post_status'] !== 'draft') {
        throw new RuntimeException('Draft must preserve its title and stay a draft.');
    }
    if (($postarr['meta_input']['_linkedin_mirror_source'] ?? null) !== TEST_SOURCE) {
        throw new RuntimeException('Missing source metadata for duplicate prevention.');
    }
    if ($case === 'new') {
        if (($postarr['post_name'] ?? null) !== TEST_PENDING_SLUG) {
            throw new RuntimeException('A new draft must be inserted with the reserved placeholder slug.');
        }
        $test_post_name = TEST_PENDING_SLUG;
    } else {
        if (($postarr['ID'] ?? null) !== 42 || array_key_exists('post_name', $postarr)) {
            throw new RuntimeException('An unfinished draft must be updated in place without changing its slug yet.');
        }
    }
    $data = $postarr;
    $data['post_name'] = $test_post_name;
    $data = $test_filter($data, $postarr);
    if ($data['post_date_gmt'] !== '2023-08-03 12:30:00' || $data['post_modified_gmt'] !== '2026-01-15 12:00:00') {
        throw new RuntimeException('Publication date must remain historical and modification date must be current.');
    }
    return 42;
}

function wp_update_post($postarr, $wp_error) {
    global $test_complete, $test_post_name;
    if (($postarr['post_status'] ?? null) !== 'pending') {
        throw new RuntimeException('Completing a draft must move it to Pending Review in the same update.');
    }
    if (($postarr['ID'] ?? null) !== 42 || ($postarr['post_name'] ?? null) !== '') {
        throw new RuntimeException('Completing a draft must leave the slug empty for WordPress to generate.');
    }
    if (($postarr['meta_input']['_linkedin_mirror_complete'] ?? null) !== '1') {
        throw new RuntimeException('Completing a draft must write the completion marker.');
    }
    $test_post_name = '';
    $test_complete = '1';
    return 42;
}
