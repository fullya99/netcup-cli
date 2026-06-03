# netcup-api · `netcup` CLI

A solid, spec-driven Python client **library** and **command-line interface** for the
[netcup Server Control Panel (SCP) REST API](https://www.netcup.com/en/helpcenter/documentation/server/rest-api).

> The legacy SOAP webservice was shut down on **2026-05-01**. This tool targets the
> modern REST API (`scp-core`, OAuth2 / Keycloak device flow).

## Why this design

Everything is driven by the API's own **OpenAPI specification**, which is bundled and
can be refreshed at any time (`netcup spec update`). This means:

- **All endpoints are covered** — not just the hand-written convenience commands.
  `netcup endpoints` lists them; `netcup call <operationId>` invokes any of them.
- **Future-proof** — when netcup adds or changes endpoints, refresh the spec and the
  new operations are immediately available via `endpoints` / `call`, with no code change.
- **No hard-coded hostnames or guessing** — the auth flow and base URLs are explicit and
  documented in `netcup_api/config.py`.

## Install

```bash
pip install netcup-api          # from PyPI (once published)
# or, from source:
pip install -e .
```

## Authenticate (once)

Authentication uses the OAuth2 **device-code flow** against netcup's Keycloak realm.
Only the long-lived *offline refresh token* is stored (`~/.config/netcup-api/credentials.json`, mode 0600);
the 300-second access token is cached separately and refreshed automatically.

```bash
netcup auth login          # prints a URL + user code, opens your browser
netcup auth status         # show who you are (incl. SCP userId)
netcup auth logout         # revoke the refresh token and wipe local creds
```

> The offline refresh token stays valid **as long as it is used at least once every 30 days**.
> If unused longer, re-run `netcup auth login`.

## Daily-driver commands

```bash
netcup servers list                         # table of your servers
netcup servers get <serverId>
netcup servers start <serverId>             # power ON
netcup servers stop  <serverId>             # power OFF
netcup servers set-hostname <serverId> host.example.com

netcup snapshots list <serverId>
netcup snapshots create <serverId> before-upgrade --online
netcup snapshots revert <serverId> before-upgrade
netcup snapshots delete <serverId> before-upgrade

netcup rdns set 203.0.113.10 host.example.com
netcup rdns set 2a03:... host.example.com --v6

netcup ssh-keys list
netcup ssh-keys add laptop --key-file ~/.ssh/id_ed25519.pub

netcup firewall policies
netcup tasks list
netcup metrics <serverId> cpu
netcup interfaces <serverId>

netcup disks <serverId>                     # disk table (sizes humanized)
netcup images list                          # your uploaded custom images
netcup images flavours <serverId>           # available install flavours
netcup iso list                             # your uploaded ISOs
netcup iso attached <serverId>              # ISO currently attached
netcup iso available <serverId>             # ISO images available to attach
```

Add `--json` / `-j` to any command for raw JSON output (great for scripting with `jq`).

## Reach *any* endpoint (spec-driven)

```bash
netcup endpoints                 # list all endpoints
netcup endpoints snapshot        # filter
netcup endpoints --tag "Server Networking"
netcup describe get-servers-by-serverId      # params + request schema

# Invoke any operation by id; path params via -p, query via -q, body via -d/--data-file/--stdin.
# (userId is auto-filled from your identity.)
netcup call get-servers -q limit=10
netcup call patch-servers-by-serverId -p serverId=12345 -d '{"state":"ON"}'
netcup call post-rdns-ipv4 -d '{"ip":"203.0.113.10","rdns":"host.example.com"}'

# Or the raw escape hatch:
netcup api GET /api/v1/servers -q q=web
netcup api PATCH /api/v1/servers/12345 -d '{"hostname":"web01"}'
```

## Keep the spec current

```bash
netcup spec info       # bundled spec version + endpoint/tag count
netcup spec update     # download the latest spec from the live API
```

## Use as a library

```python
from netcup_api import NetcupClient

c = NetcupClient()                      # uses your stored credentials
servers = c.list_servers(limit=10)
c.set_server_state("12345", "ON")
c.call("post-servers-by-serverId-snapshots",
       path_params={"serverId": "12345"},
       body={"name": "snap1", "onlineSnapshot": True})
```

## Known limits & gotchas (from the API)

| Topic | Detail |
|------|--------|
| Access token | valid **300 s**; auto-refreshed by this client |
| Refresh token | offline; dies after **30 days unused** → re-login |
| `PATCH /servers/{id}` | **one attribute per request** (else HTTP 400); `Content-Type: application/merge-patch+json` (handled automatically) |
| Image/ISO uploads | the API returns presigned S3 URLs; the binary upload itself is a separate `PUT` to that URL (not yet wrapped — use the returned URL directly) |

## Configuration (env vars)

| Var | Default |
|-----|---------|
| `NETCUP_CONFIG_DIR` | `~/.config/netcup-api` |
| `NETCUP_BASE_HOST` | `https://www.servercontrolpanel.de` |
| `NETCUP_OPENAPI` | path to an explicit spec file (overrides bundled/cached) |

## License

MIT
