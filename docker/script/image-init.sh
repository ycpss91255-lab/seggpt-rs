#!/usr/bin/env bash
set -euo pipefail

base_image=${1:?需要基底映像名稱}
base_digest=${2-}
user_name=${3:?需要使用者名稱}
group_name=${4:?需要群組名稱}
user_id=${5:?需要 UID}
group_id=${6:?需要 GID}

if group=$(getent group "$group_id"); then
    [[ ${group%%:*} == "$group_name" ]] || groupmod -n "$group_name" "${group%%:*}"
else
    groupadd -g "$group_id" "$group_name"
fi
if user=$(getent passwd "$user_id"); then
    [[ ${user%%:*} == "$user_name" ]] ||
        usermod -l "$user_name" -d "/home/$user_name" -m "${user%%:*}"
else
    useradd -m -l -s /bin/bash -u "$user_id" -g "$group_id" "$user_name"
fi

mkdir -p /usr/local/share/base "/home/$user_name/work"
chown "$user_id:$group_id" "/home/$user_name/work"
case "$base_image" in
    *@sha256:*) base_pin=digest ;;
    *) base_pin=none ;;
esac
{
    printf 'base_image_ref=%s\nbase_image_pin=%s\nbase_image_digest=%s\n' \
        "$base_image" "$base_pin" "$base_digest"
    sed -n 's/^PRETTY_NAME=/base_os=/p' /etc/os-release
} > /usr/local/share/base/base-image.env
dpkg-query -W > /usr/local/share/base/packages.txt
