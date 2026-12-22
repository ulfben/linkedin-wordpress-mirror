<?php
// Invoked locally by WP-CLI. It is not a public WordPress plugin or endpoint.
if (!defined('WP_CLI') || !WP_CLI) {
    exit(1);
}

function lm_fail($message) {
    WP_CLI::error($message);
}

function lm_post_urn($urn) {
    if (!is_string($urn) || !preg_match('/^urn:li:(share|ugcPost):[0-9]+$/D', $urn)) {
        lm_fail('Invalid LinkedIn post URN');
    }
    return $urn;
}

function lm_pending_slug($urn) {
    // Reserved placeholder for a draft this importer has started but not finished.
    // It is derived from the URN so an interrupted insert can be recognised later.
    return 'linkedin-mirror-pending-' . substr(hash('sha256', $urn), 0, 20);
}

function lm_find_post($urn, $slug) {
    global $wpdb;
    $urn = lm_post_urn($urn);
    // Source metadata and the deterministic slug identify current imports.
    $candidates = $wpdb->get_col($wpdb->prepare(
        "SELECT DISTINCT p.ID FROM {$wpdb->posts} p
         LEFT JOIN {$wpdb->postmeta} m ON m.post_id=p.ID AND m.meta_key='_linkedin_mirror_source'
         WHERE p.post_type='post' AND p.post_status NOT IN ('trash','auto-draft')
           AND (m.meta_value=%s OR p.post_name=%s)
         ORDER BY p.ID LIMIT 2",
        $urn, $slug
    ));
    if (!$candidates) {
        // Earlier imports may only carry the source link at the end of the text.
        $url = 'https://www.linkedin.com/feed/update/';
        $candidates = $wpdb->get_col($wpdb->prepare(
            "SELECT DISTINCT p.ID FROM {$wpdb->posts} p
             WHERE p.post_type='post' AND p.post_status NOT IN ('trash','auto-draft')
               AND p.post_name<>%s
               AND (p.post_name=%s OR p.post_content LIKE %s OR p.post_content LIKE %s)
             ORDER BY p.ID",
            'test-' . $slug, $slug, '%' . $wpdb->esc_like($url . $urn . '/') . '%',
            '%' . $wpdb->esc_like($url . rawurlencode($urn) . '/') . '%'
        ));
    }
    $ids = [];
    foreach ($candidates as $candidate) {
        $post = get_post((int) $candidate);
        if (!$post) {
            // It was deleted after the query found it.
            continue;
        }
        if ($post->post_name === $slug || get_post_meta($post->ID, '_linkedin_mirror_source', true) === $urn) {
            $ids[] = $post->ID;
            continue;
        }
        // A reference to the source anywhere in another article is not an import marker.
        foreach (array_reverse(parse_blocks($post->post_content)) as $block) {
            if (!$block['blockName'] && !trim($block['innerHTML'])) {
                continue;
            }
            // Older importers placed the attribution immediately before their media.
            if (in_array($block['blockName'], ['core/image', 'core/gallery'], true)) {
                continue;
            }
            if ($block['blockName'] === 'core/paragraph' && trim(wp_strip_all_tags($block['innerHTML'])) === 'Originally posted on LinkedIn'
                && preg_match('/href=["\']([^"\']+)["\']/', $block['innerHTML'], $match)
                && rawurldecode(html_entity_decode($match[1])) === $url . $urn . '/') {
                $ids[] = $post->ID;
            }
            break;
        }
    }
    if (count($ids) > 1) {
        lm_fail('Multiple WordPress posts match this LinkedIn source');
    }
    if (!$ids) {
        return ['id' => null, 'complete' => false];
    }
    $id = (int) $ids[0];
    $complete = true;
    if (get_post_status($id) === 'draft') {
        // Only a draft this importer can prove it started may still be
        // unfinished: one carrying the reserved placeholder slug, or one from
        // an older version carrying the source metadata but no completion
        // marker. A draft found only by its final slug or attribution is a
        // finished legacy import and must not be modified. Any other status,
        // including Pending Review, is finished and is left alone as well.
        $name = get_post_field('post_name', $id);
        $owned = $name === lm_pending_slug($urn)
            || (get_post_meta($id, '_linkedin_mirror_source', true) === $urn
                && get_post_meta($id, '_linkedin_mirror_complete', true) !== '1');
        $complete = !$owned;
    }
    return ['id' => $id, 'complete' => $complete];
}

function lm_media_title($post_urn, $image_urn, $position) {
    lm_post_urn($post_urn);
    if (!is_string($image_urn) || !preg_match('/^urn:li:image:[A-Za-z0-9_-]+$/D', $image_urn) || $position < 1) {
        lm_fail('Invalid LinkedIn image identity');
    }
    return 'linkedin-' . str_replace(':', '-', $post_urn) . '-' . $position . '-' . substr(hash('sha256', $image_urn), 0, 12);
}

function lm_find_media($post_urn, $image_urn) {
    global $wpdb;
    lm_post_urn($post_urn);
    if (!is_string($image_urn) || !preg_match('/^urn:li:image:[A-Za-z0-9_-]+$/D', $image_urn)) {
        lm_fail('Invalid LinkedIn image identity');
    }
    $ids = $wpdb->get_col($wpdb->prepare(
        "SELECT p.ID FROM {$wpdb->posts} p
         JOIN {$wpdb->postmeta} m1 ON m1.post_id=p.ID
           AND m1.meta_key='_linkedin_mirror_image_source' AND m1.meta_value=%s
         JOIN {$wpdb->postmeta} m2 ON m2.post_id=p.ID
           AND m2.meta_key='_linkedin_mirror_post_source' AND m2.meta_value=%s
         WHERE p.post_type='attachment' AND p.post_status='inherit'",
        $image_urn, $post_urn
    ));
    if (count($ids) > 1) {
        lm_fail('Multiple WordPress attachments match this LinkedIn image');
    }
    if (!$ids) {
        return ['id' => null];
    }
    $id = (int) $ids[0];
    $file = get_attached_file($id);
    if (!$file || !is_readable($file) || !wp_attachment_is_image($id)) {
        lm_fail('Existing LinkedIn attachment does not have a readable local image');
    }
    return ['id' => $id, 'url' => wp_get_attachment_url($id)];
}

function lm_import_media($input, $title) {
    $existing = lm_find_media($input['post_urn'], $input['image_urn']);
    if ($existing['id']) {
        return $existing;
    }
    require_once ABSPATH . 'wp-admin/includes/file.php';
    require_once ABSPATH . 'wp-admin/includes/media.php';
    require_once ABSPATH . 'wp-admin/includes/image.php';
    $extension = $input['extension'];
    if (!in_array($extension, ['jpg', 'png', 'gif', 'webp', 'avif'], true) || !is_readable($input['file'])) {
        lm_fail('Missing or unsupported downloaded image');
    }
    $file = ['name' => $title . '.' . $extension, 'tmp_name' => $input['file']];
    $id = media_handle_sideload($file, 0, null, [
        'post_title' => $title,
        'meta_input' => [
            '_linkedin_mirror_image_source' => $input['image_urn'],
            '_linkedin_mirror_post_source' => $input['post_urn'],
        ],
    ]);
    if (is_wp_error($id)) {
        lm_fail('WordPress media upload failed: ' . $id->get_error_code());
    }
    update_post_meta($id, '_wp_attachment_image_alt', wp_slash($input['alt']));
    return lm_find_media($input['post_urn'], $input['image_urn']);
}

function lm_create_draft($input) {
    $urn = lm_post_urn($input['urn']);
    $existing = lm_find_post($urn, $input['slug']);
    if ($existing['complete']) {
        return ['id' => $existing['id']];
    }
    $author = (int) $input['author'];
    $category = (int) $input['category'];
    $tag = (int) $input['tag'];
    $featured = (int) ($input['featured_id'] ?? 0);
    if (!$author || !get_userdata($author) || ($category && !term_exists($category, 'category')) || ($tag && !term_exists($tag, 'post_tag'))) {
        lm_fail('Invalid WordPress author, category or tag configuration');
    }
    if ($featured && !wp_attachment_is_image($featured)) {
        lm_fail('Invalid featured media ID');
    }
    $data = [
        'post_type' => 'post', 'post_status' => 'draft', 'post_author' => $author,
        'post_title' => $input['title'], 'post_content' => $input['content'],
        'post_date_gmt' => $input['date_gmt'], 'post_date' => get_date_from_gmt($input['date_gmt']),
        'post_name' => lm_pending_slug($urn),
        'meta_input' => ['_linkedin_mirror_source' => $urn],
    ];
    if ($existing['id']) {
        // Keep the existing row; its placeholder (or, from an older version,
        // its final slug) is cleared when the draft is marked complete.
        $data['ID'] = $existing['id'];
        unset($data['post_name']);
    }
    // The block editor treats identical publication and modification dates as
    // an unset ("Immediately") publication date for a draft.
    $stamp_modified = static function ($post_data, $postarr) use ($urn) {
        if ($post_data['post_type'] === 'post' && $post_data['post_status'] === 'draft'
            && ($postarr['meta_input']['_linkedin_mirror_source'] ?? null) === $urn) {
            $post_data['post_modified_gmt'] = current_time('mysql', true);
            $post_data['post_modified'] = get_date_from_gmt($post_data['post_modified_gmt']);
        }
        return $post_data;
    };
    add_filter('wp_insert_post_data', $stamp_modified, 10, 2);
    try {
        $id = wp_insert_post(wp_slash($data), true);
    } finally {
        remove_filter('wp_insert_post_data', $stamp_modified);
    }
    if (is_wp_error($id) || !$id) {
        lm_fail('WordPress draft creation failed');
    }
    if ($category && is_wp_error(wp_set_post_terms($id, [$category], 'category'))) {
        lm_fail('Could not assign WordPress category');
    }
    if ($tag && is_wp_error(wp_set_post_terms($id, [$tag], 'post_tag'))) {
        lm_fail('Could not assign WordPress tag');
    }
    if ($featured) {
        set_post_thumbnail($id, $featured);
    } else {
        delete_post_thumbnail($id);
    }
    if ((int) get_post_thumbnail_id($id) !== $featured) {
        lm_fail('Could not set WordPress featured image');
    }
    // Clear the placeholder, mark the import finished and move it to Pending
    // Review in the same update. An empty slug lets WordPress generate the
    // permalink from the final title when the post is published.
    $done = wp_update_post(wp_slash([
        'ID' => (int) $id,
        'post_status' => 'pending',
        'post_name' => '',
        'meta_input' => ['_linkedin_mirror_complete' => '1'],
    ]), true);
    if (is_wp_error($done) || !$done || get_post_meta($id, '_linkedin_mirror_complete', true) !== '1') {
        lm_fail('Could not mark LinkedIn draft complete');
    }
    return ['id' => (int) $id];
}

function lm_doctor($input) {
    $author = (int) ($input['author'] ?? 0);
    $category = (int) ($input['category'] ?? 0);
    $tag = (int) ($input['tag'] ?? 0);
    $uploads = wp_get_upload_dir();
    return [
        'author' => $author && get_userdata($author) ? $author : 0,
        'category' => $category && term_exists($category, 'category') ? $category : 0,
        'tag' => $tag && term_exists($tag, 'post_tag') ? $tag : 0,
        'uploads' => empty($uploads['error']) && !empty($uploads['basedir']) && is_writable($uploads['basedir']),
    ];
}

function lm_reconcile($input) {
    global $wpdb;
    $result = ['posts' => [], 'sources' => [], 'imports' => [], 'next_id' => null];
    if (isset($input['ids'])) {
        if (!is_array($input['ids']) || count($input['ids']) > 100) {
            lm_fail('Invalid WordPress post ID batch');
        }
        foreach ($input['ids'] as $id) {
            if (!is_int($id) || $id < 1) {
                lm_fail('Invalid WordPress post ID');
            }
            $post = get_post($id);
            if (!$post) {
                continue;
            }
            $result['posts'][] = [
                'id' => (int) $post->ID,
                'status' => $post->post_status,
                'source' => (string) get_post_meta($post->ID, '_linkedin_mirror_source', true),
            ];
        }
    }
    if (isset($input['urns'])) {
        if (!is_array($input['urns']) || count($input['urns']) > 100) {
            lm_fail('Invalid LinkedIn source batch');
        }
        foreach ($input['urns'] as $urn) {
            $urn = lm_post_urn($urn);
            $rows = $wpdb->get_results($wpdb->prepare(
                "SELECT p.ID, p.post_status FROM {$wpdb->posts} p
                 JOIN {$wpdb->postmeta} m ON m.post_id=p.ID
                   AND m.meta_key='_linkedin_mirror_source' AND m.meta_value=%s
                 WHERE p.post_type='post' AND p.post_status<>'auto-draft'
                 ORDER BY p.ID",
                $urn
            ));
            foreach ($rows as $row) {
                $result['sources'][] = ['urn' => $urn, 'id' => (int) $row->ID, 'status' => $row->post_status];
            }
        }
    }
    if (isset($input['after_id'])) {
        $after = (int) $input['after_id'];
        $limit = isset($input['limit']) ? (int) $input['limit'] : 100;
        if ($after < 0 || $limit < 1 || $limit > 100) {
            lm_fail('Invalid WordPress import batch');
        }
        $rows = $wpdb->get_results($wpdb->prepare(
            "SELECT p.ID, m.meta_value AS urn
             FROM {$wpdb->posts} p
             JOIN {$wpdb->postmeta} m ON m.post_id=p.ID
               AND m.meta_key='_linkedin_mirror_source'
             JOIN {$wpdb->postmeta} c ON c.post_id=p.ID
               AND c.meta_key='_linkedin_mirror_complete' AND c.meta_value='1'
             WHERE p.post_type='post' AND p.post_status NOT IN ('trash','auto-draft')
               AND p.ID > %d
             ORDER BY p.ID
             LIMIT %d",
            $after, $limit
        ));
        foreach ($rows as $row) {
            $result['imports'][] = ['id' => (int) $row->ID, 'urn' => (string) $row->urn];
        }
        if (count($rows) === $limit) {
            $result['next_id'] = (int) $rows[count($rows) - 1]->ID;
        }
    }
    return $result;
}

$input = json_decode(stream_get_contents(STDIN), true);
if (!is_array($input)) {
    lm_fail('Invalid importer request');
}
switch ($input['action'] ?? '') {
    case 'find_post':
        $result = lm_find_post($input['urn'], $input['slug']);
        break;
    case 'find_image':
        $result = lm_find_media($input['post_urn'], $input['image_urn']);
        break;
    case 'import_image':
        $title = lm_media_title($input['post_urn'], $input['image_urn'], (int) $input['position']);
        $result = lm_import_media($input, $title);
        break;
    case 'create_draft':
        $result = lm_create_draft($input);
        break;
    case 'doctor':
        $result = lm_doctor($input);
        break;
    case 'reconcile':
        $result = lm_reconcile($input);
        break;
    default:
        lm_fail('Unknown importer action');
}
WP_CLI::line('--LINKEDIN-MIRROR-JSON--');
WP_CLI::line(wp_json_encode($result, JSON_UNESCAPED_SLASHES));
