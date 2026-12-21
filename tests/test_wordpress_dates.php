<?php
// Exercise the plugin callback without loading a WordPress installation.
define('ABSPATH', __DIR__);

$test_post = null;
$test_meta = [];
$registered_filter = null;

function add_filter($hook, $callback, $priority, $accepted_args) {
    global $registered_filter;
    $registered_filter = [$hook, $callback, $accepted_args];
}

function get_post($id) {
    global $test_post;
    return $test_post && $test_post->ID === $id ? $test_post : null;
}

function get_post_meta($id, $key, $single) {
    global $test_meta;
    return $test_meta[$key] ?? '';
}

function current_time($format, $gmt) {
    return '2026-01-15 12:00:00';
}

function expect_same($expected, $actual, $message) {
    if ($expected !== $actual) {
        throw new RuntimeException($message);
    }
}

require __DIR__ . '/../wordpress-plugin/linkedin-mirror-dates.php';
expect_same(['wp_insert_post_data', 'linkedin_mirror_preserve_draft_date', 2], $registered_filter, 'The date filter must be registered.');

$test_post = (object) [
    'ID' => 42, 'post_type' => 'post', 'post_status' => 'draft',
    'post_date' => '2023-08-03 14:30:00', 'post_date_gmt' => '2023-08-03 12:30:00',
];
$test_meta = [
    '_linkedin_mirror_source' => 'urn:li:share:1000000000000000000',
    '_linkedin_mirror_complete' => '1',
];
$published = [
    'post_type' => 'post', 'post_status' => 'publish',
    'post_date' => '2026-01-15 13:00:00', 'post_date_gmt' => '2026-01-15 12:00:00',
    'post_title' => 'Example post', 'post_modified' => '2026-01-15 13:00:00',
];
$restored = array_replace($published, [
    'post_date' => $test_post->post_date, 'post_date_gmt' => $test_post->post_date_gmt,
]);
$postarr = ['ID' => 42];
expect_same($restored, linkedin_mirror_preserve_draft_date($published, $postarr), 'Publishing a complete imported draft must preserve its date.');
$test_post->post_status = 'pending';
expect_same($restored, linkedin_mirror_preserve_draft_date($published, $postarr), 'Imported posts pending review must also preserve the date.');
$test_post->post_status = 'draft';
foreach (['draft', 'future', 'private', 'trash'] as $status) {
    $data = array_replace($published, ['post_status' => $status]);
    expect_same($data, linkedin_mirror_preserve_draft_date($data, $postarr), 'Other status changes must be unaffected.');
}
expect_same($published, linkedin_mirror_preserve_draft_date($published, []), 'New posts must be unaffected.');
$test_post->post_status = 'publish';
expect_same($published, linkedin_mirror_preserve_draft_date($published, $postarr), 'An already published post can be edited normally.');
$test_post->post_status = 'draft';
$test_meta['_linkedin_mirror_complete'] = '';
expect_same($published, linkedin_mirror_preserve_draft_date($published, $postarr), 'An incomplete import must be unaffected.');
$test_meta['_linkedin_mirror_complete'] = '1';
$test_meta['_linkedin_mirror_source'] = '';
expect_same($published, linkedin_mirror_preserve_draft_date($published, $postarr), 'An unrelated draft must be unaffected.');
$test_meta['_linkedin_mirror_source'] = 'urn:li:ugcPost:1000000000000000000';
$test_post->post_date_gmt = '0000-00-00 00:00:00';
expect_same($published, linkedin_mirror_preserve_draft_date($published, $postarr), 'An unset date must be unaffected.');
$test_post->post_date_gmt = '2026-02-01 12:30:00';
expect_same($published, linkedin_mirror_preserve_draft_date($published, $postarr), 'A future date must be unaffected.');

echo "WordPress publication date tests passed.\n";
