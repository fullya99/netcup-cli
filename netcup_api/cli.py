"""`netcup` command-line interface.

Two layers, both backed by the same OpenAPI-driven client:
  * curated, ergonomic commands for daily operations (servers, snapshots, ...);
  * a generic, spec-driven layer (`endpoints`, `call`, `api`) that reaches
    *every* endpoint — including ones netcup adds in future spec releases.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Optional

import typer
from rich.console import Console
from rich.json import JSON
from rich.table import Table

from . import config
from . import spec as spec_mod
from .auth import AuthError, TokenManager
from .client import NetcupAPIError, NetcupClient

console = Console()
err_console = Console(stderr=True)

app = typer.Typer(
    name="netcup",
    help="CLI for the netcup Server Control Panel (SCP) REST API.",
    no_args_is_help=True,
    add_completion=True,
)

# global flags stored on the Typer context
_STATE: dict[str, Any] = {"json": False}


@app.callback()
def _main(
    json_out: bool = typer.Option(
        False, "--json", "-j", help="Always emit raw JSON instead of tables."
    ),
) -> None:
    _STATE["json"] = json_out


# --------------------------------------------------------------------------
# output helpers
# --------------------------------------------------------------------------
def _client() -> NetcupClient:
    return NetcupClient(TokenManager())


def emit(data: Any) -> None:
    if data is None:
        console.print("[dim]ok (no content)[/dim]")
        return
    if isinstance(data, str):
        console.print(data)
        return
    console.print(JSON(json.dumps(data)))


def emit_table(rows: Any, columns: list[str], title: str = "") -> None:
    if _STATE["json"] or not isinstance(rows, list):
        emit(rows)
        return
    table = Table(title=title or None, show_lines=False, expand=False)
    for col in columns:
        table.add_column(col, overflow="fold")
    for row in rows:
        if not isinstance(row, dict):
            table.add_row(str(row))
            continue
        table.add_row(*[_cell(row.get(c)) for c in columns])
    console.print(table)


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return str(v)


def _human_size(n: Any, unit_factor: int = 1) -> str:
    """Render a byte/MiB count as a human-readable size. unit_factor=2**20 for MiB inputs."""
    try:
        size = float(n) * unit_factor
    except (TypeError, ValueError):
        return _cell(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if abs(size) < 1024.0:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} EiB"


def run(fn) -> Any:
    try:
        return fn()
    except (AuthError, NetcupAPIError, ValueError, KeyError, FileNotFoundError) as e:
        err_console.print(f"[red]error:[/red] {e}")
        raise typer.Exit(1)


def _parse_kv(items: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for it in items:
        if "=" not in it:
            raise typer.BadParameter(f"expected key=value, got '{it}'")
        k, v = it.split("=", 1)
        out[k] = v
    return out


def _load_body(data: Optional[str], data_file: Optional[str], data_stdin: bool) -> Any:
    raw: Optional[str] = None
    if data_stdin:
        raw = sys.stdin.read()
    elif data_file:
        raw = open(data_file).read()
    elif data is not None:
        raw = data
    if raw is None:
        return None
    raw = raw.strip()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise typer.BadParameter(f"--data is not valid JSON: {e}")


# ==========================================================================
# auth
# ==========================================================================
auth_app = typer.Typer(help="Authentication (OAuth2 device flow via Keycloak).", no_args_is_help=True)
app.add_typer(auth_app, name="auth")


@auth_app.command("login")
def auth_login(
    no_browser: bool = typer.Option(False, "--no-browser", help="Do not open a browser."),
) -> None:
    """Run the device-code flow and store the offline refresh token (0600)."""
    tm = TokenManager()
    run(lambda: tm.login(open_browser=not no_browser, printer=lambda m: console.print(m)))
    console.print("[green]✓ logged in.[/green] Refresh token stored at "
                  f"[dim]{config.CREDENTIALS_FILE}[/dim]")


@auth_app.command("status")
def auth_status() -> None:
    """Show authentication status."""
    tm = TokenManager()
    if not tm.is_authenticated():
        console.print("[yellow]not logged in[/yellow] — run `netcup auth login`")
        raise typer.Exit(1)
    info = run(tm.userinfo)
    console.print("[green]✓ authenticated[/green]")
    emit(info)


@auth_app.command("refresh")
def auth_refresh() -> None:
    """Force-refresh the access token now."""
    run(lambda: TokenManager().access_token(force_refresh=True))
    console.print("[green]✓ access token refreshed[/green]")


@auth_app.command("logout")
def auth_logout() -> None:
    """Revoke the refresh token and delete local credentials."""
    run(TokenManager().revoke)
    console.print("[green]✓ refresh token revoked and local credentials removed[/green]")


@app.command("whoami")
def whoami() -> None:
    """Print the authenticated user's info (incl. SCP userId)."""
    emit(run(lambda: _client().whoami()))


# ==========================================================================
# misc / health
# ==========================================================================
@app.command("ping")
def ping() -> None:
    """Check the API is reachable (unauthenticated)."""
    console.print(run(lambda: _client().ping()))


@app.command("maintenance")
def maintenance() -> None:
    """Show maintenance information."""
    emit(run(lambda: _client().maintenance()))


@app.command("version")
def version() -> None:
    """Show CLI and bundled spec versions."""
    from . import __version__
    sp = run(spec_mod.load)
    console.print(f"netcup-cli {__version__}")
    console.print(f"OpenAPI spec {sp.version} ({len(sp.endpoints)} endpoints)")


# ==========================================================================
# servers
# ==========================================================================
servers_app = typer.Typer(help="Manage servers.", no_args_is_help=True)
app.add_typer(servers_app, name="servers")

_SERVER_COLS = ["serverId", "name", "nickname", "state", "ipv4Addresses"]


@servers_app.command("list")
def servers_list(
    q: Optional[str] = typer.Option(None, help="Search name/nickname/ipv4."),
    name: Optional[str] = typer.Option(None, help="Filter by server name."),
    ip: Optional[str] = typer.Option(None, help="Filter by IP."),
    limit: Optional[int] = typer.Option(None),
    offset: Optional[int] = typer.Option(None),
) -> None:
    data = run(lambda: _client().list_servers(q=q, name=name, ip=ip, limit=limit, offset=offset))
    rows = data.get("servers", data) if isinstance(data, dict) else data
    emit_table(rows, _SERVER_COLS, "Servers")


@servers_app.command("get")
def servers_get(server_id: str) -> None:
    emit(run(lambda: _client().get_server(server_id)))


@servers_app.command("start")
def servers_start(server_id: str) -> None:
    """Power ON a server."""
    emit(run(lambda: _client().set_server_state(server_id, "ON")))


@servers_app.command("stop")
def servers_stop(server_id: str) -> None:
    """Power OFF a server."""
    emit(run(lambda: _client().set_server_state(server_id, "OFF")))


@servers_app.command("state")
def servers_state(server_id: str, state: str = typer.Argument(..., help="ON | OFF | SUSPENDED")) -> None:
    emit(run(lambda: _client().set_server_state(server_id, state.upper())))


@servers_app.command("set-hostname")
def servers_set_hostname(server_id: str, hostname: str) -> None:
    emit(run(lambda: _client().patch_server(server_id, {"hostname": hostname})))


@servers_app.command("set-nickname")
def servers_set_nickname(server_id: str, nickname: str) -> None:
    emit(run(lambda: _client().patch_server(server_id, {"nickname": nickname})))


@servers_app.command("logs")
def servers_logs(server_id: str) -> None:
    emit(run(lambda: _client().server_logs(server_id)))


# ==========================================================================
# snapshots
# ==========================================================================
snap_app = typer.Typer(help="Manage server snapshots.", no_args_is_help=True)
app.add_typer(snap_app, name="snapshots")


@snap_app.command("list")
def snap_list(server_id: str) -> None:
    data = run(lambda: _client().list_snapshots(server_id))
    rows = data.get("snapshots", data) if isinstance(data, dict) else data
    emit_table(rows, ["name", "description", "createdAt", "size"], "Snapshots")


@snap_app.command("create")
def snap_create(
    server_id: str,
    name: str,
    description: Optional[str] = typer.Option(None),
    disk_name: Optional[str] = typer.Option(None, "--disk"),
    online: Optional[bool] = typer.Option(None, "--online/--offline"),
) -> None:
    emit(run(lambda: _client().create_snapshot(
        server_id, name, description=description, diskName=disk_name, onlineSnapshot=online)))


@snap_app.command("delete")
def snap_delete(server_id: str, name: str) -> None:
    emit(run(lambda: _client().delete_snapshot(server_id, name)))


@snap_app.command("revert")
def snap_revert(server_id: str, name: str) -> None:
    emit(run(lambda: _client().revert_snapshot(server_id, name)))


# ==========================================================================
# rdns
# ==========================================================================
rdns_app = typer.Typer(help="Manage reverse DNS (PTR) entries.", no_args_is_help=True)
app.add_typer(rdns_app, name="rdns")


@rdns_app.command("get")
def rdns_get(ip: str, v6: bool = typer.Option(False, "--v6")) -> None:
    emit(run(lambda: _client().get_rdns(ip, v6=v6)))


@rdns_app.command("set")
def rdns_set(ip: str, rdns: str, v6: bool = typer.Option(False, "--v6")) -> None:
    emit(run(lambda: _client().set_rdns(ip, rdns, v6=v6)))


@rdns_app.command("delete")
def rdns_delete(ip: str, v6: bool = typer.Option(False, "--v6")) -> None:
    emit(run(lambda: _client().delete_rdns(ip, v6=v6)))


# ==========================================================================
# ssh-keys
# ==========================================================================
ssh_app = typer.Typer(help="Manage SSH keys.", no_args_is_help=True)
app.add_typer(ssh_app, name="ssh-keys")


@ssh_app.command("list")
def ssh_list() -> None:
    data = run(lambda: _client().list_ssh_keys())
    rows = data.get("sshKeys", data) if isinstance(data, dict) else data
    emit_table(rows, ["id", "name", "createdAt"], "SSH keys")


@ssh_app.command("add")
def ssh_add(
    name: str,
    key: Optional[str] = typer.Option(None, help="Public key string."),
    key_file: Optional[str] = typer.Option(None, "--key-file", help="Path to a .pub file."),
) -> None:
    if key_file:
        key = open(key_file).read().strip()
    if not key:
        raise typer.BadParameter("provide --key or --key-file")
    emit(run(lambda: _client().add_ssh_key(name, key)))


@ssh_app.command("delete")
def ssh_delete(key_id: int) -> None:
    emit(run(lambda: _client().delete_ssh_key(key_id)))


# ==========================================================================
# firewall
# ==========================================================================
fw_app = typer.Typer(help="Manage firewall policies.", no_args_is_help=True)
app.add_typer(fw_app, name="firewall")


@fw_app.command("policies")
def fw_policies() -> None:
    data = run(lambda: _client().list_firewall_policies())
    rows = data.get("firewallPolicies", data) if isinstance(data, dict) else data
    emit_table(rows, ["id", "name", "description"], "Firewall policies")


# ==========================================================================
# tasks
# ==========================================================================
tasks_app = typer.Typer(help="Inspect and cancel async tasks.", no_args_is_help=True)
app.add_typer(tasks_app, name="tasks")


@tasks_app.command("list")
def tasks_list() -> None:
    data = run(lambda: _client().list_tasks())
    rows = data.get("tasks", data) if isinstance(data, dict) else data
    emit_table(rows, ["uuid", "type", "state", "progress", "createdAt"], "Tasks")


@tasks_app.command("get")
def tasks_get(uuid: str) -> None:
    emit(run(lambda: _client().get_task(uuid)))


@tasks_app.command("cancel")
def tasks_cancel(uuid: str) -> None:
    emit(run(lambda: _client().cancel_task(uuid)))


# ==========================================================================
# metrics
# ==========================================================================
@app.command("metrics")
def metrics(
    server_id: str,
    kind: str = typer.Argument("cpu", help="cpu | disk | network | network/packet"),
) -> None:
    emit(run(lambda: _client().metrics(server_id, kind)))


# ==========================================================================
# interfaces / user
# ==========================================================================
@app.command("interfaces")
def interfaces(server_id: str) -> None:
    emit(run(lambda: _client().list_interfaces(server_id)))


@app.command("user")
def user() -> None:
    """Show the current SCP user record."""
    c = _client()
    emit(run(lambda: c.request("GET", f"/api/v1/users/{c.user_id()}")))


# ==========================================================================
# disks
# ==========================================================================
@app.command("disks")
def disks(server_id: str) -> None:
    """List a server's disks."""
    data = run(lambda: _client().list_disks(server_id))
    rows = data if isinstance(data, list) else data.get("disks", data)
    if _STATE["json"] or not isinstance(rows, list):
        emit(rows)
        return
    table = Table(title="Disks")
    for col in ("name", "allocation", "capacity", "storageDriver"):
        table.add_column(col, overflow="fold")
    for d in rows:
        table.add_row(
            _cell(d.get("name")),
            _human_size(d.get("allocationInMiB"), 2 ** 20),
            _human_size(d.get("capacityInMiB"), 2 ** 20),
            _cell(d.get("storageDriver")),
        )
    console.print(table)


# ==========================================================================
# images
# ==========================================================================
images_app = typer.Typer(help="Custom images (uploads) and install flavours.", no_args_is_help=True)
app.add_typer(images_app, name="images")


@images_app.command("list")
def images_list() -> None:
    """List your uploaded custom images."""
    data = run(lambda: _client().list_user_images())
    _emit_s3(data, "Custom images")


@images_app.command("flavours")
def images_flavours(server_id: str) -> None:
    """List install image flavours available for a server."""
    data = run(lambda: _client().list_image_flavours(server_id))
    rows = data if isinstance(data, list) else data
    emit_table(rows, ["id", "name", "alias", "text"], "Image flavours")


# ==========================================================================
# iso
# ==========================================================================
iso_app = typer.Typer(help="ISO images: uploaded ISOs, attached ISO, available images.",
                      no_args_is_help=True)
app.add_typer(iso_app, name="iso")


@iso_app.command("list")
def iso_list() -> None:
    """List your uploaded ISOs."""
    data = run(lambda: _client().list_isos())
    _emit_s3(data, "Uploaded ISOs")


@iso_app.command("attached")
def iso_attached(server_id: str) -> None:
    """Show the ISO currently attached to a server."""
    emit(run(lambda: _client().get_attached_iso(server_id)))


@iso_app.command("available")
def iso_available(server_id: str) -> None:
    """List ISO images available to attach to a server."""
    data = run(lambda: _client().list_server_isoimages(server_id))
    rows = data if isinstance(data, list) else data
    emit_table(rows, ["id", "name", "description", "architecture"], "Available ISO images")


def _emit_s3(data: Any, title: str) -> None:
    """Render an array of S3Object {key, sizeInB, lastModified} as a size table."""
    rows = data if isinstance(data, list) else data.get("objects", data)
    if _STATE["json"] or not isinstance(rows, list):
        emit(rows)
        return
    table = Table(title=title)
    for col in ("key", "size", "lastModified"):
        table.add_column(col, overflow="fold")
    for o in rows:
        table.add_row(_cell(o.get("key")), _human_size(o.get("sizeInB")), _cell(o.get("lastModified")))
    console.print(table)


# ==========================================================================
# spec-driven generic layer (covers ALL endpoints)
# ==========================================================================
@app.command("endpoints")
def endpoints(
    query: str = typer.Argument("", help="Filter text (matches id/path/summary)."),
    tag: Optional[str] = typer.Option(None, "--tag", "-t", help="Filter by tag."),
) -> None:
    """List every available API endpoint (from the OpenAPI spec)."""
    sp = run(spec_mod.load)
    matches = sp.find(query, tag=tag)
    if _STATE["json"]:
        emit([
            {"operationId": e.operation_id, "method": e.method, "path": e.path,
             "tag": e.tag, "summary": e.summary}
            for e in matches
        ])
        return
    table = Table(title=f"{len(matches)} endpoints (spec {sp.version})", expand=True)
    table.add_column("operationId", style="cyan", overflow="fold")
    table.add_column("method", style="magenta")
    table.add_column("path", overflow="fold")
    table.add_column("summary", overflow="fold")
    for e in sorted(matches, key=lambda x: (x.tag, x.path, x.method)):
        table.add_row(e.operation_id, e.method, e.path, e.summary)
    console.print(table)


@app.command("describe")
def describe(operation_id: str) -> None:
    """Show full details (params, body schema) for one endpoint."""
    sp = run(spec_mod.load)
    ep = run(lambda: sp.get(operation_id))
    out = {
        "operationId": ep.operation_id,
        "method": ep.method,
        "path": ep.path,
        "tag": ep.tag,
        "summary": ep.summary,
        "description": ep.description,
        "pathParams": [{"name": p.name, "required": p.required, "type": p.type,
                        "description": p.description} for p in ep.path_params],
        "queryParams": [{"name": p.name, "required": p.required, "type": p.type,
                         "enum": list(p.enum) if p.enum else None,
                         "description": p.description} for p in ep.query_params],
        "requestContentType": ep.request_content_type,
        "requestSchema": sp.schema_for(ep.request_schema) if ep.request_schema else None,
    }
    emit(out)


@app.command("call")
def call(
    operation_id: str = typer.Argument(..., help="From `netcup endpoints` (e.g. get-servers)."),
    path: list[str] = typer.Option([], "--path", "-p", help="Path param key=value (repeatable)."),
    query: list[str] = typer.Option([], "--query", "-q", help="Query param key=value (repeatable)."),
    data: Optional[str] = typer.Option(None, "--data", "-d", help="JSON request body."),
    data_file: Optional[str] = typer.Option(None, "--data-file", help="Read JSON body from file."),
    data_stdin: bool = typer.Option(False, "--stdin", help="Read JSON body from stdin."),
) -> None:
    """Invoke ANY endpoint by its operationId (userId is auto-filled)."""
    body = _load_body(data, data_file, data_stdin)
    c = _client()
    emit(run(lambda: c.call(
        operation_id,
        path_params=_parse_kv(path),
        query=_parse_kv(query),
        body=body,
    )))


@app.command("api")
def api(
    method: str = typer.Argument(..., help="HTTP method."),
    path: str = typer.Argument(..., help="Path, e.g. /api/v1/servers (or full /scp-core/...)."),
    query: list[str] = typer.Option([], "--query", "-q", help="Query param key=value (repeatable)."),
    data: Optional[str] = typer.Option(None, "--data", "-d", help="JSON request body."),
    data_file: Optional[str] = typer.Option(None, "--data-file"),
    data_stdin: bool = typer.Option(False, "--stdin"),
    content_type: Optional[str] = typer.Option(None, "--content-type"),
) -> None:
    """Low-level raw request escape hatch (full control over method + path)."""
    p = path
    if p.startswith("/scp-core"):
        p = p[len("/scp-core"):]
    body = _load_body(data, data_file, data_stdin)
    c = _client()
    emit(run(lambda: c.request(
        method, p, query=_parse_kv(query), body=body, content_type=content_type)))


# ==========================================================================
# spec management
# ==========================================================================
spec_app = typer.Typer(help="Inspect / update the OpenAPI spec.", no_args_is_help=True)
app.add_typer(spec_app, name="spec")


@spec_app.command("info")
def spec_info() -> None:
    sp = run(spec_mod.load)
    emit({"version": sp.version, "endpoints": len(sp.endpoints), "tags": sp.tags()})


@spec_app.command("update")
def spec_update() -> None:
    """Download the latest OpenAPI spec from the live API."""
    sp = run(lambda: spec_mod.update())
    console.print(f"[green]✓ spec updated[/green] to {sp.version} "
                  f"({len(sp.endpoints)} endpoints) at [dim]{config.CACHED_SPEC}[/dim]")


def main() -> None:  # console-script entry point
    app()


if __name__ == "__main__":
    main()
