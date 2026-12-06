## Where things are

- Code and virtualenv: `/var/www/__APP__` (the install dir). nginx does not serve these files.
- Facebook uploads, unzipped work files, and result zips: `__DATA_DIR__` (`/home/yunohost.app/__APP__`). Mode 700, owned by the app user. Not under the web root.
- Service: systemd unit `__APP__`, listening on `127.0.0.1` only. The public URL is the YunoHost permission in front of nginx.
- Log: `/var/log/__APP__/__APP__.log`

`__DATA_DIR__/uploads` is emptied when a conversion finishes. `__DATA_DIR__/jobs` (the result) is removed after `__KEEP_HOURS__` hours, or with the Delete button on the page. `__DATA_DIR__/tmp` is the temp directory for the service.

The page needs about three times the export size free in the data directory (the upload, the unzipped copy, and the result). The unzipped copy is removed at the end of the conversion.

## Who can open the page

The default permission is all YunoHost users, not visitors. To limit it to admins, open the app in the webadmin and change the permission, or:

```bash
yunohost user permission update __APP__.main --remove all_users --add admins
```

There is no second password. The app does not read YunoHost accounts. Do not publish the permission to visitors: the files are private personal data.

The TCP port is not opened in the firewall. Someone with a shell on the server can still reach `127.0.0.1` on that port.

## Install questions you can change later

In the app's config panel:

- Maximum upload size (decimal MB). nginx's `client_max_body_size` uses the same number with an `M` suffix (mebibytes), so nginx is slightly looser and the app's check is the one that answers.
- Hours to keep results.
- Optional default Bonfire URL. It only fills the placeholders on the page.

Saving the panel rewrites nginx and systemd and restarts the service.

## Importing in Bonfire

Bonfire's own import page accepts zips up to 500 MB unless that limit is raised on the Bonfire server. This app does not split archives. If the result is bigger than Bonfire accepts, the page says so.

Sign in to Bonfire as the profile you checked, then Settings > Import > "Archive of another account (ZIP)". Import the trial first, then the full zip. Tick Content.

## Pillow, pillow-heif, ffmpeg

The virtualenv is `__INSTALL_DIR__/venv`. Packages are installed with that pip, never with system pip, and never with `--break-system-packages`. ffmpeg and ffprobe come from the `ffmpeg` apt package. `libheif1` is installed for HEIC; the pillow-heif wheel also bundles its own libheif.

An upgrade deletes and recreates the virtualenv from `requirements.txt`. A restore puts back the virtualenv from the backup.

## Disk and backups

YunoHost backups include the data directory. If a conversion is in progress, or a result has not expired, the backup holds Facebook posts and media. Treat backup archives as private data. After results expire, the data directory is small.

Uninstalling the app deletes the data directory.

## Tests on the server

From the install dir, as the app user:

```bash
cd __INSTALL_DIR__
__INSTALL_DIR__/venv/bin/python3 -m unittest discover -s tests
```

## Architectures

The package is limited to amd64 and arm64, the architectures of the pinned Pillow wheels. i386 and armhf are not packaged.
