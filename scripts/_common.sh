#!/bin/bash

# Shared by install, upgrade, restore and config.
# Helpers set nounset. Do not add set -eu here.

validate_settings() {
    max_upload_mb="${max_upload_mb:-10000}"
    keep_hours="${keep_hours:-24}"
    default_bonfire_url="${default_bonfire_url:-}"

    # A number widget may store "10000.0".
    max_upload_mb="${max_upload_mb%.0}"
    keep_hours="${keep_hours%.0}"

    if ! [[ "$max_upload_mb" =~ ^[1-9][0-9]*$ ]]; then
        ynh_die "Maximum upload size must be a whole number of megabytes (got '${max_upload_mb}')."
    fi
    if [ "$max_upload_mb" -gt 100000 ]; then
        ynh_die "Maximum upload size is too large (${max_upload_mb} MB). Use at most 100000."
    fi
    if ! [[ "$keep_hours" =~ ^[1-9][0-9]*$ ]]; then
        ynh_die "Retention must be a whole number of hours (got '${keep_hours}')."
    fi
    if [ "$keep_hours" -gt 8760 ]; then
        ynh_die "Retention is too long (${keep_hours} hours). Use at most 8760."
    fi

    default_bonfire_url="${default_bonfire_url%/}"
    if [ -n "$default_bonfire_url" ]; then
        case "$default_bonfire_url" in
            http://*) default_bonfire_url="https://${default_bonfire_url#http://}" ;;
            https://*) ;;
            *) default_bonfire_url="https://${default_bonfire_url}" ;;
        esac
        if ! [[ "$default_bonfire_url" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._~/-]*)?$ ]]; then
            ynh_die "Default Bonfire URL must be empty or an https address like https://bonfire.example.org."
        fi
    fi

    ynh_app_setting_set --key=max_upload_mb --value="$max_upload_mb"
    ynh_app_setting_set --key=keep_hours --value="$keep_hours"
    ynh_app_setting_set --key=default_bonfire_url --value="$default_bonfire_url"
}

# The converter ships in this package. There is no separate upstream tarball.
install_sources() {
    mkdir -p "$install_dir"
    ynh_safe_rm "$install_dir/web"
    ynh_safe_rm "$install_dir/tests"
    ynh_safe_rm "$install_dir/fb_to_bonfire.py"
    ynh_safe_rm "$install_dir/README.md"
    ynh_safe_rm "$install_dir/requirements.txt"
    cp -a "$YNH_APP_BASEDIR/fb2bonfire/fb_to_bonfire.py" "$install_dir/fb_to_bonfire.py"
    cp -a "$YNH_APP_BASEDIR/fb2bonfire/README.md" "$install_dir/README.md"
    cp -a "$YNH_APP_BASEDIR/fb2bonfire/requirements.txt" "$install_dir/requirements.txt"
    cp -a "$YNH_APP_BASEDIR/fb2bonfire/web" "$install_dir/web"
    cp -a "$YNH_APP_BASEDIR/fb2bonfire/tests" "$install_dir/tests"
}

# Pillow and pillow-heif go in a virtualenv. System pip is blocked by PEP 668.
# Never pass --break-system-packages.
setup_venv() {
    ynh_safe_rm "$install_dir/venv"
    chown "$app:$app" "$install_dir"
    ynh_exec_as_app python3 -m venv "$install_dir/venv"
    ynh_exec_as_app "$install_dir/venv/bin/pip" install --no-cache-dir --upgrade pip
    ynh_exec_as_app "$install_dir/venv/bin/pip" install --no-cache-dir --requirement "$install_dir/requirements.txt"
}

lock_code_dir() {
    chown -R "$app:$app" "$install_dir"
    # The service user can read and execute. Nobody else can.
    chmod -R u+rwX,go-rwx "$install_dir"
}

# Private personal data. Outside the web root (/var/www). Mode 700: only the
# app user can traverse it. Uploaded archives are deleted when a conversion
# finishes; results are deleted by the app after keep_hours.
prepare_data_dir() {
    mkdir -p "$data_dir/uploads" "$data_dir/jobs" "$data_dir/tmp"
    chown -R "$app:$app" "$data_dir"
    chmod 700 "$data_dir" "$data_dir/uploads" "$data_dir/jobs" "$data_dir/tmp"
}

apply_service_config() {
    ynh_config_add_nginx
    ynh_config_add_systemd
    mkdir -p "/var/log/$app"
    touch "/var/log/$app/$app.log"
    chown -R "$app:$app" "/var/log/$app"
    chmod 750 "/var/log/$app"
    chmod 640 "/var/log/$app/$app.log"
    ynh_config_add_logrotate
}
