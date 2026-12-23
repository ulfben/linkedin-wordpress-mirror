# Troubleshooting

Start here:

```sh
sudo linkedin-wordpress-mirror doctor
sudo linkedin-wordpress-mirror status
sudo journalctl -u linkedin-mirror-receiver.service -u linkedin-mirror-worker.service --since today
```

`doctor` checks the setup and says what to fix. `status` gives the reason for
every post that is waiting, failed or blocked. The log has the details.

## A module in Make fails

| Answer | Meaning | What to do |
|---|---|---|
| `401` | The token is wrong or missing | Check that the connection's API key is `Bearer`, a space and the value of `MIRROR_TOKEN`, sent as `Authorization`. Check that your web server forwards that header |
| `400` | The request can't be read | Compare the scenario with the blueprint. The error text names what is missing |
| `413` | The request is larger than 4 MB | Lower **Limit** in the acquisition scenario |
| `502` | The receiver isn't running | Read its log. A missing or invalid setting stops it at the start |
| `503` | The queue is busy | Run it again. If it keeps happening, check that the disk isn't full |
| `500` | Something else went wrong | Read the receiver's log |

## Make worked, but no post appears

Look at the output of **Queue posts and find missing images**:

- **`skipped`:** the post is a short [reshare](usage.md#reshares), isn't public,
  or belongs to another author.
- **`duplicates`:** the importer has seen it before. If you deleted the post in
  WordPress and want it back, use [`fetch`](usage.md#get-one-post-again).
- **`rejected`:** LinkedIn couldn't return the post, or it couldn't be read. The
  reason is beside it.
- **`accepted`:** it is in the queue. See below.

## A post stays in the queue

Find it in `status`:

- **`pending` with `waiting_images`:** an image address is missing or has
  expired. Run the recovery scenario.
- **`ready`:** the worker should take it within a minute, or at `retry_at` after
  a failed attempt. If it doesn't, check
  `systemctl status linkedin-mirror-worker.timer`.
- **`failed`:** five attempts failed. Fix the cause shown under `error`, then run
  `retry`.
- **`blocked`:** LinkedIn keeps saying that an image is unavailable. Run `retry`
  if the image works on LinkedIn again.

## Permission problems

**`Permission denied` on `wp-config.php`.** The importer isn't in the right
group. `MIRROR_GROUPS` in the settings and `SupplementaryGroups` in the worker's
service file must both name the group that can read the file. Don't open the file
to everyone instead. If the group is right, a folder above may be closed:

```sh
namei -l /var/www/example/public_html/wp-config.php
```

**`unable to open database file`.** The service user can't write to its own
folder. This usually happens after something was run as root:

```sh
sudo chown -R linkedin-mirror:linkedin-mirror /var/lib/linkedin-mirror
```

**Images can't be saved.** The uploads folder must be writable for the group, and
listed in `ReadWritePaths` in the worker's service file.

## Links are still shortened

A link gets 5 seconds to answer, and all links in a post share 30 seconds. After
that the post is imported with the short `lnkd.in` link. It still works; replace
it by hand if you like.

## `Multiple WordPress posts match this LinkedIn source`

WordPress has several copies of the post, so the importer doesn't know which one
to use. Move all but one to the trash, and run `retry`.
