<?php
/**
 * Plugin Name: LinkedIn Mirror Dates
 * Description: Preserve the historical date when publishing a LinkedIn WordPress Mirror draft.
 * Version: 0.1.0
 * License: MIT
 */

if (!defined('ABSPATH')) {
    exit;
}

function linkedin_mirror_preserve_draft_date($data, $postarr) {
    if ($data['post_type'] !== 'post' || $data['post_status'] !== 'publish' || empty($postarr['ID'])) {
        return $data;
    }

    $post = get_post((int) $postarr['ID']);
    if (!$post || $post->post_type !== 'post' || !in_array($post->post_status, ['draft', 'pending'], true)) {
        return $data;
    }

    $source = get_post_meta($post->ID, '_linkedin_mirror_source', true);
    if (!is_string($source) || !preg_match('/^urn:li:(share|ugcPost):[0-9]+$/D', $source)
        || get_post_meta($post->ID, '_linkedin_mirror_complete', true) !== '1') {
        return $data;
    }

    // WordPress bulk publication replaces the date of a draft with the current
    // time. Keep the date already stored on a completed, backdated import.
    if (!$post->post_date || $post->post_date === '0000-00-00 00:00:00'
        || !$post->post_date_gmt || $post->post_date_gmt === '0000-00-00 00:00:00'
        || $post->post_date_gmt >= current_time('mysql', true)) {
        return $data;
    }

    $data['post_date'] = $post->post_date;
    $data['post_date_gmt'] = $post->post_date_gmt;
    return $data;
}

add_filter('wp_insert_post_data', 'linkedin_mirror_preserve_draft_date', 20, 2);
