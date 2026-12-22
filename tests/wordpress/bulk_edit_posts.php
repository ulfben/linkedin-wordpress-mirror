<?php
// Run WordPress's own bulk_edit_posts() as an administrator for the integration tests.
if (!defined('ABSPATH') || empty($args[0])) {
    fwrite(STDERR, "Missing bulk edit request.\n");
    exit(1);
}

require_once ABSPATH . 'wp-admin/includes/post.php';

$request = json_decode(base64_decode($args[0], true), true);
if (!is_array($request) || empty($request['admin']) || !isset($request['data']) || !is_array($request['data'])) {
    fwrite(STDERR, "Invalid bulk edit request.\n");
    exit(1);
}

wp_set_current_user((int) $request['admin']);
if (!current_user_can('edit_posts')) {
    fwrite(STDERR, "The bulk edit user is not allowed to edit posts.\n");
    exit(1);
}

$result = bulk_edit_posts($request['data']);
echo "\n--BULK-EDIT-JSON--\n", wp_json_encode($result, JSON_UNESCAPED_SLASHES), "\n";
