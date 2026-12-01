"""Tests for vps-server@23 / compose@25 / bevy-web@1 (Bevy Web app static delivery)."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import stat
import zipfile
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest
import yaml

from mc_remote_stack.artifacts import ArtifactFetchError, fetch_locked_artifacts
from mc_remote_stack.deployment_update import (
    DeploymentUpdateContractError,
    _validate_required_effective_mounts,
    apply_deployment_update,
    plan_deployment_update,
)
from mc_remote_stack.doctor import (
    DoctorContractError,
    ProtocolHelloResult,
    doctor_toml_project,
    probe_bevy_web_wasm,
)
from mc_remote_stack.operator_inputs import (
    BEVY_WEB_ADAPTER,
    BEVY_WEB_PATH,
    OperatorInputError,
    _parse_adapter,
)
from mc_remote_stack.preset_registry import load_preset, load_profile
from mc_remote_stack.render import RenderContractError, render_toml_project
from mc_remote_stack.resolver import ResolutionError, load_lock, resolve_project

from .test_doctor import _vps_doctor_responses
from .test_toml_apply import FakeDocker
from .test_vps_dotnet_sandbox_naming import (
    DEC1_PRODUCTION_LTS_WEB,
    DEC1_PRODUCTION_TARGETS,
    SANDBOXES_V3_SOURCE,
    _build_vps22_fixture,
    _dynamic_v22_runner,
    _patch_v22_doctor_probes,
    _vps_doctor_probes,
    _write_file,
)
from .test_vps_dual_line_and_external_targets import FIRST_RESOLVED_AT, _copy_bundled_profile
from .vps_fixture import rendered_containers


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_zip_and_manifest(
    files: list[tuple[str, bytes]],
    *,
    archive_filename: str = "bevy-app-web.zip",
    directories: tuple[str, ...] = (),
    symlinks: tuple[str, ...] = (),
    manifest_overrides: dict[str, object] | None = None,
) -> tuple[bytes, bytes]:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for directory in directories:
            info = zipfile.ZipInfo(directory, date_time=(2026, 12, 1, 0, 0, 0))
            info.external_attr = (stat.S_IFDIR | 0o755) << 16
            zf.writestr(info, b"")
        for rel, content in files:
            info = zipfile.ZipInfo(rel, date_time=(2026, 12, 1, 0, 0, 0))
            info.external_attr = (0o644 & 0xFFFF) << 16
            zf.writestr(info, content)
        for link_path in symlinks:
            info = zipfile.ZipInfo(link_path, date_time=(2026, 12, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "target")
    archive_bytes = buf.getvalue()
    manifest: dict[str, object] = {
        "manifest_schema": "mcremote.bevy.app-manifest",
        "manifest_version": 1,
        "archive": {
            "file": archive_filename,
            "format": "zip",
            "bytes": len(archive_bytes),
            "sha256": _sha256_bytes(archive_bytes),
        },
        "assets": [
            {
                "path": rel,
                "bytes": len(content),
                "sha256": _sha256_bytes(content),
            }
            for rel, content in files
        ],
    }
    if manifest_overrides:
        manifest.update(manifest_overrides)
    manifest_bytes = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    return archive_bytes, manifest_bytes


DEFAULT_BEVY_FILES: list[tuple[str, bytes]] = [
    ("index.html", b"<!doctype html><html><body>Bevy Web</body></html>\n"),
    ("style.css", b"body { margin: 0; }\n"),
    ("dist/bevy-app.js", b"console.log('bevy-app');\n" * 40),
    ("dist/bevy-app_bg.wasm", b"\x00asm\x01\x00\x00\x00" + (b"\x01\x02\x03\x04" * 200)),
]


def _default_bevy_toml(
    archive_bytes: bytes,
    manifest_bytes: bytes,
    *,
    archive_filename: str = "bevy-app-web.zip",
    manifest_filename: str = "bevy-app-web.manifest.json",
    routes: list[tuple[str, str]] | None = None,
) -> str:
    route_items = routes or [
        ("bevy-app.mc-remote.example", "latest"),
        ("bevy-app-lts.mc-remote.example", "lts"),
    ]
    blocks = "".join(
        f'\n[[routes]]\nhostname = "{host}"\nsandbox_id = "{sid}"\n'
        for host, sid in route_items
    )
    return (
        f'archive_filename = "{archive_filename}"\n'
        f'archive_origin = "https://github.com/Naohiro2g/mc-remote-bevy-app/releases/download/v0.1.0-pre/{archive_filename}"\n'
        f'archive_sha256 = "{_sha256_bytes(archive_bytes)}"\n'
        f'manifest_filename = "{manifest_filename}"\n'
        f'manifest_origin = "https://github.com/Naohiro2g/mc-remote-bevy-app/releases/download/v0.1.0-pre/{manifest_filename}"\n'
        f'manifest_sha256 = "{_sha256_bytes(manifest_bytes)}"\n'
        f"{blocks}"
    )


def _seed_store(store: Path, content: bytes) -> Path:
    digest = _sha256_bytes(content)
    dest = store / "sha256" / digest
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(content)
    return dest


def _build_vps23_fixture(
    tmp_path: Path,
    *,
    profile: str = "vps-server@23",
    include_bevy: bool = True,
    bevy_files: list[tuple[str, bytes]] | None = None,
    directories: tuple[str, ...] = (),
    symlinks: tuple[str, ...] = (),
    seed_bevy_store: bool = True,
    bevy_routes: list[tuple[str, str]] | None = None,
    manifest_overrides: dict[str, object] | None = None,
) -> tuple[SimpleNamespace, bytes, bytes]:
    fixture = _build_vps22_fixture(
        tmp_path,
        profile=profile,
        sandboxes_adapter="unity-sandboxes@3",
        sandboxes_source=SANDBOXES_V3_SOURCE,
        targets_source=DEC1_PRODUCTION_TARGETS,
        lts_web_source=DEC1_PRODUCTION_LTS_WEB,
        resolve_now=False,
    )
    _copy_bundled_profile(fixture.data_root, "23")

    archive_bytes, manifest_bytes = _build_zip_and_manifest(
        DEFAULT_BEVY_FILES if bevy_files is None else bevy_files,
        directories=directories,
        symlinks=symlinks,
        manifest_overrides=manifest_overrides,
    )
    if include_bevy:
        if seed_bevy_store:
            _seed_store(fixture.store, archive_bytes)
            _seed_store(fixture.store, manifest_bytes)
        bevy_toml = _default_bevy_toml(
            archive_bytes,
            manifest_bytes,
            routes=bevy_routes,
        )
        _write_file(fixture.project / BEVY_WEB_PATH, bevy_toml)
        order_path = fixture.project / "mc-remote.toml"
        order_path.write_text(
            order_path.read_text(encoding="utf-8")
            + f'\n[[operator_inputs]]\nrole = "bevy-web"\nadapter = "{BEVY_WEB_ADAPTER}"\npath = "{BEVY_WEB_PATH}"\n',
            encoding="utf-8",
        )
    resolve_project(
        fixture.project,
        data_root=fixture.data_root,
        allow_unverified=True,
        resolved_at=FIRST_RESOLVED_AT,
    )
    return fixture, archive_bytes, manifest_bytes


def test_bundled_vps23_and_unchanged_public_web_paper_20() -> None:
    profile_23 = load_profile("vps-server@23")
    profile_22 = load_profile("vps-server@22")

    assert profile_23.data["renderer"] == {"name": "compose", "revision": "25"}
    assert profile_23.data["capabilities"] == profile_22.data["capabilities"]
    assert profile_23.data["policy"] == profile_22.data["policy"]
    assert {
        item["id"]: (item["adapter"], item["required"])
        for item in profile_23.data["operator_input_roles"]
    }["bevy-web"] == ("bevy-web@1", False)

    preset_20 = load_preset("public-web-paper@20")
    assert preset_20.data["requirements"]["allowed_channels"] == ["stable", "beta"]


def test_bevy_web_v1_parser_normalization_and_validation(tmp_path: Path) -> None:
    archive_bytes, manifest_bytes = _build_zip_and_manifest(DEFAULT_BEVY_FILES)
    bevy_path = tmp_path / BEVY_WEB_PATH
    # Reverse order in input should be canonically sorted by hostname.
    source = _default_bevy_toml(
        archive_bytes,
        manifest_bytes,
        routes=[
            ("bevy-app.mc-remote.example", "latest"),
            ("bevy-app-lts.mc-remote.example", "lts"),
        ],
    )
    _write_file(bevy_path, source)
    semantic = _parse_adapter(BEVY_WEB_ADAPTER, bevy_path, BEVY_WEB_PATH)
    assert [r["hostname"] for r in semantic["routes"]] == [
        "bevy-app-lts.mc-remote.example",
        "bevy-app.mc-remote.example",
    ]

    invalid_cases = [
        source.replace("https://", "http://", 1),
        source.replace("https://", "https://user:pass@", 1),
        source.replace(_sha256_bytes(archive_bytes), "not-a-sha256"),
        source.replace("bevy-app-web.zip", "bevy-app-web.tar.gz", 1),
        source.replace("bevy-app-web.manifest.json", "bevy-app-web.txt", 1),
        source.replace("bevy-app-lts.mc-remote.example", "bevy-app.mc-remote.example"),
        source.replace('sandbox_id = "lts"', 'sandbox_id = "LTS_BAD"'),
        source + 'extra_field = "nope"\n',
    ]
    for bad in invalid_cases:
        bevy_path.write_text(bad, encoding="utf-8")
        with pytest.raises(OperatorInputError):
            _parse_adapter(BEVY_WEB_ADAPTER, bevy_path, BEVY_WEB_PATH)

    # Wrong file path rejects.
    with pytest.raises(OperatorInputError) as path_exc:
        _parse_adapter(BEVY_WEB_ADAPTER, bevy_path, "operator/bevy-web/wrong.toml")
    assert path_exc.value.reason == "operator_input_path_invalid"


def test_resolver_validates_bevy_sandbox_refs_and_hostname_collisions(tmp_path: Path) -> None:
    # Works without bevy-web on vps-server@23.
    fix_no_bevy, _, _ = _build_vps23_fixture(tmp_path / "no-bevy", include_bevy=False)
    assert [
        item for item in load_lock(fix_no_bevy.project, data_root=fix_no_bevy.data_root)["operator_inputs"]
        if item["role"] == "bevy-web"
    ] == []

    # Unknown sandbox_id rejected.
    with pytest.raises(ResolutionError) as exc:
        _build_vps23_fixture(
            tmp_path / "bad-sandbox",
            bevy_routes=[("bevy-app.mc-remote.example", "missing-id")],
        )
    assert "unknown unity sandbox id" in str(exc.value)

    # Collisions with public-routes, unity-sandboxes, redirect_aliases, lts-web, and external target.
    for colliding_host in (
        "scratch.mc-remote.example",
        "unity-app.mc-remote.example",
        "unity-sb.mc-remote.example",
        "dotnet-sb.mc-remote.example",
        "scratch-lts.mc-remote.example",
        "sb-lts.mc-remote.example",
    ):
        with pytest.raises(ResolutionError):
            _build_vps23_fixture(
                tmp_path / f"collide-{colliding_host}",
                bevy_routes=[(colliding_host, "latest")],
            )


def test_fetch_locked_artifacts_includes_bevy_archive_and_manifest(tmp_path: Path) -> None:
    fixture, archive_bytes, manifest_bytes = _build_vps23_fixture(
        tmp_path / "fetch",
        seed_bevy_store=False,
    )
    archive_url = (
        "https://github.com/Naohiro2g/mc-remote-bevy-app/releases/download/"
        "v0.1.0-pre/bevy-app-web.zip"
    )
    manifest_url = (
        "https://github.com/Naohiro2g/mc-remote-bevy-app/releases/download/"
        "v0.1.0-pre/bevy-app-web.manifest.json"
    )

    class _FakeStream(io.BytesIO):
        def __init__(self, data: bytes, final_url: str) -> None:
            super().__init__(data)
            self._url = final_url
            self.headers = {"Content-Length": str(len(data))}

        def geturl(self) -> str:
            return self._url

    payloads = {archive_url: archive_bytes, manifest_url: manifest_bytes}

    def fake_open(req, *, timeout: int):
        del timeout
        return _FakeStream(payloads[req.full_url], req.full_url)

    fetched = fetch_locked_artifacts(
        fixture.project,
        data_root=fixture.data_root,
        open_url=fake_open,
    )
    by_id = {item.id: item for item in fetched}
    assert by_id["bevy-web-archive"].status == "fetched"
    assert by_id["bevy-web-archive"].path.read_bytes() == archive_bytes
    assert by_id["bevy-web-manifest"].status == "fetched"
    assert by_id["bevy-web-manifest"].path.read_bytes() == manifest_bytes

    # Digest mismatch fails closed.
    bad_payloads = {archive_url: b"corrupt", manifest_url: manifest_bytes}
    (fixture.store / "sha256" / _sha256_bytes(archive_bytes)).unlink()
    with pytest.raises(ArtifactFetchError) as exc_info:
        fetch_locked_artifacts(
            fixture.project,
            data_root=fixture.data_root,
            open_url=lambda req, *, timeout: _FakeStream(bad_payloads[req.full_url], req.full_url),
        )
    assert exc_info.value.reason == "artifact_digest_mismatch"


def test_render_vps23_stages_bevy_app_precompressed_and_caddy_routes(tmp_path: Path) -> None:
    fixture, archive_bytes, manifest_bytes = _build_vps23_fixture(tmp_path / "render")
    del archive_bytes
    result = render_toml_project(fixture.project, fixture.output, data_root=fixture.data_root)
    assert result.status == "created"
    assert result.adapter_revision == "25"

    bevy_dir = fixture.output / "bevy-app"
    assert (bevy_dir / "index.html").is_file()
    assert (bevy_dir / "style.css").is_file()
    assert (bevy_dir / "dist" / "bevy-app.js").is_file()
    assert (bevy_dir / "dist" / "bevy-app.js.gz").is_file()
    assert (bevy_dir / "dist" / "bevy-app_bg.wasm").is_file()
    assert (bevy_dir / "dist" / "bevy-app_bg.wasm.gz").is_file()
    assert (bevy_dir / "bevy-app-web.manifest.json").read_bytes() == manifest_bytes
    assert not (bevy_dir / "index.html.gz").exists()
    assert not (bevy_dir / "style.css.gz").exists()

    raw_wasm = dict(DEFAULT_BEVY_FILES)["dist/bevy-app_bg.wasm"]
    raw_js = dict(DEFAULT_BEVY_FILES)["dist/bevy-app.js"]
    wasm_gz = (bevy_dir / "dist" / "bevy-app_bg.wasm.gz").read_bytes()
    js_gz = (bevy_dir / "dist" / "bevy-app.js.gz").read_bytes()
    assert wasm_gz == gzip.compress(raw_wasm, compresslevel=9, mtime=0)
    assert js_gz == gzip.compress(raw_js, compresslevel=9, mtime=0)
    assert gzip.decompress(wasm_gz) == raw_wasm

    # Verify permissions (0o755 dirs, 0o644 public bundle files).
    assert stat.S_IMODE(bevy_dir.stat().st_mode) == 0o755
    assert stat.S_IMODE((bevy_dir / "dist").stat().st_mode) == 0o755
    assert stat.S_IMODE((bevy_dir / "dist" / "bevy-app_bg.wasm.gz").stat().st_mode) == 0o644

    # Re-render must be deterministic & byte-identical.
    second = render_toml_project(fixture.project, fixture.output, data_root=fixture.data_root)
    assert second.status == "unchanged"

    # Compose mounts /srv/bevy-app read-only on caddy, with no new service/container.
    compose = yaml.safe_load((fixture.output / "compose.yaml").read_text(encoding="utf-8"))
    caddy_mounts = {m["target"]: m for m in compose["services"]["caddy"]["volumes"]}
    assert caddy_mounts["/srv/bevy-app"] == {
        "type": "bind",
        "source": "./bevy-app",
        "target": "/srv/bevy-app",
        "read_only": True,
    }
    assert set(compose["services"]) == {
        "caddy",
        "scratch",
        "bridge",
        "scratch-lts",
        "bridge-lts",
        "minecraft",
        "unity-sandbox-lts",
        "unity-sandbox-latest",
    }

    caddyfile = (fixture.output / "Caddyfile").read_text(encoding="utf-8")
    for host, sid in (
        ("bevy-app-lts.mc-remote.example", "lts"),
        ("bevy-app.mc-remote.example", "latest"),
    ):
        expected_block = f"""{host} {{
    handle /ws/sync {{
        reverse_proxy unity-sandbox-{sid}:8080
    }}
    handle /healthz {{
        reverse_proxy unity-sandbox-{sid}:8080
    }}
    handle {{
        root * /srv/bevy-app
        @wasm path *.wasm
        header @wasm Content-Type "application/wasm"
        header Cache-Control "no-cache"
        encode zstd gzip
        file_server {{
            precompressed gzip
        }}
    }}
}}"""
        assert expected_block in caddyfile


def test_render_vps23_rejects_app_config_symlinks_gz_and_corrupt_bundle(tmp_path: Path) -> None:
    # 1. app-config.json at root or subdirectory must fail closed.
    for cfg_path in ("app-config.json", "nested/app-config.json"):
        fix, _, _ = _build_vps23_fixture(
            tmp_path / f"cfg-{cfg_path.replace('/', '_')}",
            bevy_files=[*DEFAULT_BEVY_FILES, (cfg_path, b'{"defaultWsUrl":"wss://bad"}\n')],
        )
        with pytest.raises(RenderContractError) as exc:
            render_toml_project(fix.project, fix.output, data_root=fix.data_root)
        assert exc.value.reason == "bevy_web_artifact_invalid"

    # 2. Pre-compressed .gz inside ZIP must fail closed.
    fix_gz, _, _ = _build_vps23_fixture(
        tmp_path / "zip-has-gz",
        bevy_files=[*DEFAULT_BEVY_FILES, ("dist/bevy-app_bg.wasm.gz", b"gz")],
    )
    with pytest.raises(RenderContractError) as gz_exc:
        render_toml_project(fix_gz.project, fix_gz.output, data_root=fix_gz.data_root)
    assert gz_exc.value.reason == "bevy_web_artifact_invalid"

    # 3. Symlink in ZIP must fail closed.
    fix_sym, _, _ = _build_vps23_fixture(
        tmp_path / "zip-symlink",
        symlinks=("dist/link.js",),
    )
    with pytest.raises(RenderContractError) as sym_exc:
        render_toml_project(fix_sym.project, fix_sym.output, data_root=fix_sym.data_root)
    assert sym_exc.value.reason == "bevy_web_artifact_invalid"

    # 4. Missing .wasm must fail closed.
    fix_nowasm, _, _ = _build_vps23_fixture(
        tmp_path / "no-wasm",
        bevy_files=[f for f in DEFAULT_BEVY_FILES if not f[0].endswith(".wasm")],
    )
    with pytest.raises(RenderContractError) as wasm_exc:
        render_toml_project(fix_nowasm.project, fix_nowasm.output, data_root=fix_nowasm.data_root)
    assert wasm_exc.value.reason == "bevy_web_artifact_invalid"

    # 5. Missing index.html must fail closed.
    fix_nohtml, _, _ = _build_vps23_fixture(
        tmp_path / "no-html",
        bevy_files=[f for f in DEFAULT_BEVY_FILES if f[0] != "index.html"],
    )
    with pytest.raises(RenderContractError) as html_exc:
        render_toml_project(fix_nohtml.project, fix_nohtml.output, data_root=fix_nohtml.data_root)
    assert html_exc.value.reason == "bevy_web_artifact_invalid"


def test_probe_bevy_web_wasm_and_doctor_vps23(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    class _FakeResponse:
        def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
            self.status = status
            self.headers = headers
            self._body = body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _n: int = -1) -> bytes:
            return self._body

    seen_headers: list[dict[str, str]] = []

    def ok_open(req, *, timeout: int):
        del timeout
        seen_headers.append(dict(req.header_items()))
        return _FakeResponse(
            200,
            {"Content-Type": "application/wasm", "Content-Encoding": "gzip"},
            b"\x1f\x8b\x08\x00...",
        )

    probe_bevy_web_wasm(
        "https://bevy-app.mc-remote.example/dist/bevy-app_bg.wasm",
        timeout=5,
        opener=ok_open,
    )
    assert {k.casefold(): v for k, v in seen_headers[0].items()}["accept-encoding"] == "gzip"

    # Wrong Content-Type, missing Content-Encoding: gzip, empty body, or redirect fail closed.
    bad_responses = [
        _FakeResponse(200, {"Content-Type": "application/octet-stream", "Content-Encoding": "gzip"}, b"x"),
        _FakeResponse(200, {"Content-Type": "application/wasm"}, b"x"),
        _FakeResponse(200, {"Content-Type": "application/wasm", "Content-Encoding": "gzip"}, b""),
    ]
    for resp in bad_responses:
        with pytest.raises(DoctorContractError) as exc:
            probe_bevy_web_wasm(
                "https://bevy-app.mc-remote.example/dist/bevy-app_bg.wasm",
                timeout=5,
                opener=lambda *_a, _r=resp, **_k: _r,
            )
        assert exc.value.reason == "doctor_bevy_web_unhealthy"

    with pytest.raises(DoctorContractError) as redir_exc:
        def redir_open(req, *, timeout: int):
            del timeout
            raise HTTPError(req.full_url, 302, "Found", {"Location": "https://other.example/"}, None)

        probe_bevy_web_wasm("https://bevy-app.mc-remote.example/dist/bevy-app_bg.wasm", timeout=5, opener=redir_open)
    assert redir_exc.value.reason == "doctor_bevy_web_unhealthy"

    with pytest.raises(DoctorContractError) as url_exc:
        probe_bevy_web_wasm(
            "https://bevy-app.mc-remote.example/dist/bevy-app_bg.wasm",
            timeout=5,
            opener=lambda *_a, **_k: (_ for _ in ()).throw(URLError("dns fail")),
        )
    assert url_exc.value.reason == "doctor_bevy_web_unavailable"

    # Full doctor run on rendered vps-server@23 verifies all 4 probes per Bevy route.
    fixture, _, _ = _build_vps23_fixture(tmp_path / "doctor")
    render_toml_project(fixture.project, fixture.output, data_root=fixture.data_root)
    lock = load_lock(fixture.project, data_root=fixture.data_root)
    containers = rendered_containers(fixture.output)
    assert any(
        m.get("Destination") == "/srv/bevy-app"
        for c in containers
        if c["Config"]["Labels"]["com.docker.compose.service"] == "caddy"
        for m in c["Mounts"]
    )

    health_calls: list[str] = []
    web_calls: list[str] = []
    ws_calls: list[str] = []
    wasm_calls: list[str] = []
    runner = FakeDocker(_vps_doctor_responses(fixture.output, lock, containers=containers))

    result = doctor_toml_project(
        fixture.project,
        fixture.output,
        docker_context="default",
        data_root=fixture.data_root,
        runner=runner,
        hello_probe=lambda *_a, **_k: ProtocolHelloResult("auth-required", None, None),
        unity_health_probe=lambda url, timeout: health_calls.append(url),
        unity_web_probe=lambda url, timeout: web_calls.append(url),
        unity_ws_probe=lambda host, timeout: ws_calls.append(host),
        unity_redirect_probe=lambda *_a, **_k: None,
        unity_tcp_probe=lambda *_a, **_k: None,
        bevy_wasm_probe=lambda url, timeout: wasm_calls.append(url),
        external_target_probe=lambda *_a, **_k: None,
        **_vps_doctor_probes(fixture.output),
    )
    assert result.bevy_web_status == "healthy"
    assert result.bevy_web_count == 2
    assert wasm_calls == [
        "https://bevy-app-lts.mc-remote.example/dist/bevy-app_bg.wasm",
        "https://bevy-app.mc-remote.example/dist/bevy-app_bg.wasm",
    ]
    assert "https://bevy-app-lts.mc-remote.example/healthz" in health_calls
    assert "https://bevy-app.mc-remote.example/healthz" in health_calls
    assert "https://bevy-app-lts.mc-remote.example/" in web_calls
    assert "https://bevy-app.mc-remote.example/" in web_calls
    assert "bevy-app-lts.mc-remote.example" in ws_calls
    assert "bevy-app.mc-remote.example" in ws_calls

    # Missing /srv/bevy-app mount on Caddy fails closed.
    bad_containers = json.loads(json.dumps(containers))
    for c in bad_containers:
        if c["Config"]["Labels"]["com.docker.compose.service"] == "caddy":
            c["Mounts"] = [m for m in c["Mounts"] if m.get("Destination") != "/srv/bevy-app"]
    with pytest.raises(DoctorContractError) as mount_exc:
        doctor_toml_project(
            fixture.project,
            fixture.output,
            docker_context="default",
            data_root=fixture.data_root,
            runner=FakeDocker(_vps_doctor_responses(fixture.output, lock, containers=bad_containers)),
            hello_probe=lambda *_a, **_k: ProtocolHelloResult("auth-required", None, None),
            unity_health_probe=lambda *_a, **_k: None,
            unity_web_probe=lambda *_a, **_k: None,
            unity_ws_probe=lambda *_a, **_k: None,
            unity_redirect_probe=lambda *_a, **_k: None,
            unity_tcp_probe=lambda *_a, **_k: None,
            bevy_wasm_probe=lambda *_a, **_k: None,
            external_target_probe=lambda *_a, **_k: None,
            **_vps_doctor_probes(fixture.output),
        )
    assert mount_exc.value.reason == "doctor_composition_mount_mismatch"
    assert mount_exc.value.path == "/srv/bevy-app"
    capsys.readouterr()


def test_deployment_update_vps22_to_vps23_adds_and_updates_bevy_web(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fix = _build_vps22_fixture(
        tmp_path / "upgrade",
        profile="vps-server@22",
        sandboxes_adapter="unity-sandboxes@3",
        sandboxes_source=SANDBOXES_V3_SOURCE,
        targets_source=DEC1_PRODUCTION_TARGETS,
        lts_web_source=DEC1_PRODUCTION_LTS_WEB,
    )
    _copy_bundled_profile(fix.data_root, "23")
    render_toml_project(fix.project, fix.output, data_root=fix.data_root)
    src_lock = load_lock(fix.project, data_root=fix.data_root)
    src_containers = rendered_containers(fix.output)
    _patch_v22_doctor_probes(monkeypatch, fix.output)
    monkeypatch.setattr("mc_remote_stack.doctor.probe_bevy_web_wasm", lambda *_a, **_k: None)
    runner = _dynamic_v22_runner(fix.output, src_lock, src_containers)

    archive_bytes, manifest_bytes = _build_zip_and_manifest(DEFAULT_BEVY_FILES)
    _seed_store(fix.store, archive_bytes)
    _seed_store(fix.store, manifest_bytes)
    bevy_input_file = tmp_path / "bevy-input.toml"
    bevy_input_file.write_text(_default_bevy_toml(archive_bytes, manifest_bytes), encoding="utf-8")

    plan = plan_deployment_update(
        fix.project,
        fix.output,
        target_profile="vps-server@23",
        target_preset="fixture-web-paper@2",
        input_overrides={},
        input_files={"bevy-web": bevy_input_file},
        docker_context="default",
        data_root=fix.data_root,
        allow_unverified=True,
        runner=runner,
        hello_probe=lambda *_a, **_k: ProtocolHelloResult("auth-required", None, None),
    )
    res = apply_deployment_update(
        fix.project,
        plan_id=plan.plan_id,
        confirmed=True,
        data_root=fix.data_root,
        runner=runner,
        hello_probe=lambda *_a, **_k: ProtocolHelloResult("auth-required", None, None),
    )
    assert res.phase == "complete"
    new_lock = load_lock(fix.project, data_root=fix.data_root)
    assert new_lock["render_plan"]["adapter_revision"] == "25"
    assert (fix.output / "bevy-app" / "dist" / "bevy-app_bg.wasm.gz").is_file()

    # Compose override masking /srv/bevy-app is rejected.
    effective = yaml.safe_load((fix.output / "compose.yaml").read_text(encoding="utf-8"))
    for service in effective["services"].values():
        for vol in service.get("volumes", []):
            if vol.get("type") == "bind" and not Path(vol["source"]).is_absolute():
                vol["source"] = str((fix.output / vol["source"]).resolve())
    effective["services"]["caddy"]["volumes"] = [
        v for v in effective["services"]["caddy"]["volumes"] if v.get("target") != "/srv/bevy-app"
    ]
    with pytest.raises(DeploymentUpdateContractError) as mask_exc:
        _validate_required_effective_mounts(effective["services"], new_lock, fix.output)
    assert mask_exc.value.reason == "update_target_control_masked"


def test_zip_dir_entries_vps22_unchanged_and_cli_doctor_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from mc_remote_stack import cli
    from mc_remote_stack.doctor import TomlDoctorResult

    # Explicit directory entries like `dist/` produced by `zip -r` succeed.
    fix_dir, _, _ = _build_vps23_fixture(tmp_path / "with-dir", directories=("dist/",))
    dir_render = render_toml_project(fix_dir.project, fix_dir.output, data_root=fix_dir.data_root)
    assert dir_render.status == "created"
    assert (fix_dir.output / "bevy-app" / "dist" / "bevy-app_bg.wasm.gz").is_file()

    # vps-server@22 (compose@24) renders cleanly without bevy-app output or mount.
    fix_22 = _build_vps22_fixture(tmp_path / "vps22")
    r22 = render_toml_project(fix_22.project, fix_22.output, data_root=fix_22.data_root)
    assert r22.adapter_revision == "24"
    assert not (fix_22.output / "bevy-app").exists()
    assert "/srv/bevy-app" not in (fix_22.output / "compose.yaml").read_text(encoding="utf-8")

    # CLI doctor reports Bevy web summary line cleanly.
    fake_result = TomlDoctorResult(
        deployment="public-vps",
        environment="public-main",
        lock_identity="sha256:" + "0" * 64,
        docker_context="default",
        runtime_status="healthy",
        render_status="current",
        network_scope="public",
        bind_address="0.0.0.0",
        java_port=25565,
        mcremote_port=25575,
        protocol_status="auth-required",
        protocol=None,
        minecraft_version=None,
        homepage_status="current",
        scratch_runtime_status="current",
        wirescope_status="current",
        web_pair_count=2,
        unity_sandbox_status="healthy",
        unity_sandbox_count=2,
        bevy_web_status="healthy",
        bevy_web_count=2,
        lts_web_status="current",
        external_target_status="healthy",
        external_target_count=1,
    )
    monkeypatch.setattr(cli, "doctor_toml_project", lambda *_a, **_k: fake_result)
    rc = cli._cmd_doctor(
        SimpleNamespace(
            deployment=None,
            project=str(fix_dir.project),
            output=str(fix_dir.output),
            docker_context="default",
            timeout=5,
        )
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "OK doctor bevy-web=healthy count=2" in out
