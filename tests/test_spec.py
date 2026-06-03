"""Offline tests for the OpenAPI-driven registry (no network, no auth)."""

from netcup_api.auth import _absolutize
from netcup_api.spec import _make_operation_id, load


def test_absolutize_verification_uri():
    base = "https://www.servercontrolpanel.de"
    assert _absolutize("/realms/scp/device", "fb") == f"{base}/realms/scp/device"
    assert _absolutize("https://h/p", "fb") == "https://h/p"
    assert _absolutize("", "fallback") == "fallback"
    assert _absolutize(None, "fallback") == "fallback"


def test_operation_id_generation():
    assert _make_operation_id("get", "/api/v1/servers") == "get-servers"
    assert _make_operation_id("get", "/api/v1/servers/{serverId}") == "get-servers-by-serverId"
    assert (
        _make_operation_id("post", "/api/v1/servers/{serverId}/snapshots:dryrun")
        == "post-servers-by-serverId-snapshots-dryrun"
    )
    assert _make_operation_id("put", "/api/v1/tasks/{uuid}:cancel") == "put-tasks-by-uuid-cancel"


def test_bundled_spec_loads():
    sp = load()
    assert sp.version
    assert len(sp.endpoints) > 50
    # operation ids are unique
    assert len(sp.by_id) == len(sp.endpoints)


def test_known_endpoints_present():
    sp = load()
    for op in ("get-servers", "patch-servers-by-serverId", "post-rdns-ipv4"):
        assert op in sp.by_id, op


def test_fill_path_and_missing():
    sp = load()
    ep = sp.get("get-servers-by-serverId")
    assert ep.fill_path({"serverId": 123}) == "/api/v1/servers/123"
    try:
        ep.fill_path({})
    except ValueError as e:
        assert "serverId" in str(e)
    else:
        raise AssertionError("expected ValueError for missing path param")


def test_patch_server_is_merge_patch():
    sp = load()
    ep = sp.get("patch-servers-by-serverId")
    assert ep.request_content_type == "application/merge-patch+json"


def test_find_filters_by_tag():
    sp = load()
    tasks = sp.find("", tag="Tasks")
    assert tasks and all(e.tag == "Tasks" for e in tasks)
