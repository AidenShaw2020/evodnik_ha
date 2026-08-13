#!/usr/bin/with-contenv bashio
set -e

bashio::log.info "Starting eVodnik Gateway"

# Remove settings used by pre-0.4.1 builds. The API is now internal-only and
# these values must not remain in Supervisor's persisted options.
options="$(bashio::addon.options)"
for old_key in api_token trusted_control_networks; do
    if bashio::jq.exists "${options}" ".${old_key}"; then
        bashio::log.info "Removing obsolete option: ${old_key}"
        bashio::addon.option "${old_key}"
    fi
done

exec python3 -u /app/gateway.py --config /data/options.json --data-dir /config
