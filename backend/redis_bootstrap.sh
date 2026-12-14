#!/bin/sh
set -eu
umask 077

# This credential is created inside the Compose project and mounted only by
# Redis and the API. The diagnostic container has a different ACL identity.
credential=/run/redis-app/password
if [ ! -s "$credential" ]; then
    od -An -N32 -tx1 /dev/urandom | tr -d ' \n' > "$credential.new"
    test "$(wc -c < "$credential.new")" -eq 64
    mv "$credential.new" "$credential"
fi

digest=$(sha256sum "$credential")
digest=${digest%% *}
{
    # Redis 7.4 replays AOF transactions with the default user's ACL. Keep
    # permission for internal replay while disabling all default-user login.
    printf 'user default resetpass off ~* &* +@all\n'
    printf 'user aegisops on #%s ~* &* +@all\n' "$digest"
    printf 'user diagnostics on nopass -@all +ping +info +client|setinfo\n'
} > /data/aegisops.acl
chown redis:redis /data/aegisops.acl

exec docker-entrypoint.sh redis-server --appendonly yes --aclfile /data/aegisops.acl
