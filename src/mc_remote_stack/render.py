"""Render validated deployment state into deterministic runtime files."""

import copy
import gzip
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources.abc import Traversable
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

import yaml

from .operator_inputs import (
    HOMEPAGE_REDIRECT_KEYS,
    HOMEPAGE_REDIRECT_PATH,
    HOMEPAGE_REDIRECT_STATUSES,
    LTS_WEB_KEYS,
    MAX_HOMEPAGE_REDIRECT_PATH_CHARACTERS,
    MAX_HOMEPAGE_REDIRECT_TARGET_CHARACTERS,
    MAX_HOMEPAGE_REDIRECTS,
)
from .preset_registry import semantic_sha256
from .render_modes import render_modes_equal, rendered_file_mode, set_render_modes
from .resolver import inspect_lock, load_lock
from .scratch_contract import (
    ScratchContractError,
    load_runtime_config_schema,
    validate_runtime_config,
)
from .toml_project import load_order

COMPOSE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
OCI_TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")


class RenderError(ValueError):
    """Raised when runtime configuration cannot be rendered safely."""


class RenderContractError(RenderError):
    """Stable, fail-closed diagnostic for the TOML render boundary."""

    def __init__(self, reason: str, path: object, message: str) -> None:
        self.reason = reason
        self.path = str(path)
        super().__init__(f"{reason}: {path}: {message}")


@dataclass(frozen=True)
class TomlRenderResult:
    status: str
    adapter: str
    adapter_revision: str
    lock_identity: str
    output: Path
    paths: tuple[Path, ...]


@dataclass(frozen=True)
class TomlRenderVerification:
    lock: dict[str, Any]
    output: Path
    manifest: dict[str, Any]


def _render_fail(reason: str, path: object, message: str) -> None:
    raise RenderContractError(reason, path, message)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _component_for_role(
    lock: dict[str, Any], role: str, *, bundle: dict[str, Any] | None = None
) -> dict[str, Any]:
    source = lock if bundle is None else bundle
    matches = [component for component in source["components"] if component["role"] == role]
    if len(matches) != 1:
        _render_fail(
            "render_plan_invalid",
            f"components.{role}",
            f"compose@1 requires exactly one {role} component; found {len(matches)}",
        )
    return matches[0]


def _artifact_for_component(
    lock: dict[str, Any], component: dict[str, Any], *, bundle: dict[str, Any] | None = None
) -> dict[str, Any]:
    source = lock if bundle is None else bundle
    matches = [artifact for artifact in source["artifacts"] if artifact["id"] == component["artifact"]]
    if len(matches) != 1:
        _render_fail(
            "render_plan_invalid",
            f"artifacts.{component['artifact']}",
            f"component artifact must resolve exactly once; found {len(matches)}",
        )
    return matches[0]


def _file_artifact_identity(artifact: dict[str, Any]) -> tuple[str, str]:
    if artifact["kind"] == "https-file":
        return artifact["filename"], artifact["sha256"]
    if artifact["kind"] in {"git-build", "recovery-archive-member"}:
        return artifact["output_filename"], artifact["output_sha256"]
    _render_fail(
        "unsupported_artifact_kind",
        f"artifacts.{artifact['id']}",
        f"compose@1 cannot mount {artifact['kind']} as a file",
    )


def _verify_artifact_file(artifact_store: Path, artifact: dict[str, Any]) -> tuple[str, str, Path]:
    filename, expected_sha256 = _file_artifact_identity(artifact)
    path = artifact_store / "sha256" / expected_sha256
    if not path.is_file():
        _render_fail(
            "artifact_missing",
            path,
            f"locked artifact {artifact['id']} is absent from the content-addressed store",
        )
    actual_sha256 = _sha256_file(path)
    if actual_sha256 != expected_sha256:
        _render_fail(
            "artifact_tampered",
            path,
            f"locked artifact {artifact['id']} expected {expected_sha256}, got {actual_sha256}",
        )
    return filename, expected_sha256, path


def _locked_minecraft_motd(
    lock: dict[str, Any],
    *,
    allowed_roles: frozenset[str] = frozenset({"minecraft-motd"}),
) -> str | None:
    operator_inputs = lock["operator_inputs"]
    if operator_inputs != lock["render_plan"]["operator_inputs"]:
        _render_fail(
            "render_plan_invalid",
            "render_plan.operator_inputs",
            "render plan operator inputs must exactly match the lock projection",
        )
    matches = [item for item in operator_inputs if item["role"] == "minecraft-motd"]
    if len(matches) > 1 or any(item["role"] not in allowed_roles for item in operator_inputs):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs",
            "compose@1 supports only one optional minecraft-motd operator input",
        )
    if not matches:
        return None
    operator_input = matches[0]
    if (
        operator_input["adapter"] != "minecraft-motd@1"
        or operator_input["path"] != "operator/minecraft-motd/server.properties"
        or operator_input["semantic_sha256"] != semantic_sha256(operator_input["semantic"])
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.minecraft-motd",
            "locked minecraft-motd adapter identity or semantic digest is invalid",
        )
    motd = operator_input["semantic"]["motd"]
    if (
        not isinstance(motd, str)
        or not motd
        or "\\" in motd
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in motd)
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.minecraft-motd.semantic.motd",
            "locked MOTD is outside the safe properties subset",
        )
    return motd


def _allowed_public_input_roles(lock: dict[str, Any]) -> frozenset[str]:
    roles = PUBLIC_INPUT_ROLES | {"minecraft-motd"}
    revision = lock["render_plan"]["adapter_revision"]
    if revision in UNITY_SANDBOX_REVISIONS:
        roles = roles | {"unity-sandboxes"}
    if revision in DUAL_LINE_REVISIONS:
        roles = roles | {"lts-web"}
    if revision in BEVY_WEB_REVISIONS:
        roles = roles | {"bevy-web"}
    if revision in HOMEPAGE_REDIRECTS_REVISIONS:
        roles = roles | {"homepage-redirects"}
    return roles


def _locked_public_routes(lock: dict[str, Any]) -> dict[str, Any]:
    operator_inputs = lock["operator_inputs"]
    if operator_inputs != lock["render_plan"]["operator_inputs"]:
        _render_fail(
            "render_plan_invalid",
            "render_plan.operator_inputs",
            "render plan operator inputs must exactly match the lock projection",
        )
    matches = [item for item in operator_inputs if item["role"] == "public-routes"]
    allowed_roles = _allowed_public_input_roles(lock)
    if len(matches) != 1 or any(
        item["role"] not in allowed_roles for item in operator_inputs
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs",
            "compose@2 requires exactly one public-routes input and permits one minecraft-motd input",
        )
    operator_input = matches[0]
    semantic = operator_input["semantic"]
    required_keys = {"homepage", "homepage_aliases", "scratch", "bridge", "minecraft", "wirescope"}
    if operator_input["adapter"] == "public-routes@3":
        required_keys.add("web_pairs")
    if (
        operator_input["adapter"] not in {"public-routes@2", "public-routes@3"}
        or operator_input["path"] != "operator/public-routes/routes.toml"
        or operator_input["semantic_sha256"] != semantic_sha256(semantic)
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.public-routes",
            "locked public-routes adapter identity or semantic digest is invalid",
        )
    if set(semantic) != required_keys:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.public-routes.semantic",
            "locked public routes do not contain the exact required keys",
        )
    return semantic


def web_pairs(routes: dict[str, Any]) -> list[dict[str, str]]:
    """Every Scratch/WireScope name pair the set serves, the primary pair first."""

    return [
        {"scratch": routes["scratch"], "wirescope": routes["wirescope"]},
        *routes.get("web_pairs", []),
    ]


def web_pair_runtime_path(pair: dict[str, str]) -> str:
    """Rendered runtime config that Caddy serves for one extra Scratch name."""

    return f"runtime/web-pairs/{pair['scratch']}.json"


def _locked_lan_routes(lock: dict[str, Any]) -> dict[str, Any]:
    operator_inputs = lock["operator_inputs"]
    if operator_inputs != lock["render_plan"]["operator_inputs"]:
        _render_fail(
            "render_plan_invalid",
            "render_plan.operator_inputs",
            "render plan operator inputs must exactly match the lock projection",
        )
    matches = [item for item in operator_inputs if item["role"] == "lan-routes"]
    if len(matches) != 1 or any(
        item["role"] not in {"lan-routes", "minecraft-motd"} for item in operator_inputs
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs",
            "compose@14 requires exactly one lan-routes input and permits one minecraft-motd input",
        )
    operator_input = matches[0]
    semantic = operator_input["semantic"]
    if (
        operator_input["adapter"] != "lan-routes@1"
        or operator_input["path"] != "operator/lan-routes/routes.toml"
        or operator_input["semantic_sha256"] != semantic_sha256(semantic)
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.lan-routes",
            "locked lan-routes adapter identity or semantic digest is invalid",
        )
    expected_keys = {"hostname", "scratch_port", "bridge_port"}
    if set(semantic) != expected_keys:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.lan-routes.semantic",
            "locked lan routes do not contain the exact required keys",
        )
    return semantic


def connection_target_host(target: dict[str, Any]) -> str:
    return target["host"] if "host" in target else target["sandbox"]


def connection_target_port(target: dict[str, Any]) -> int:
    return int(target.get("port", 25575))


def connection_target_external(target: dict[str, Any]) -> bool:
    return bool(target.get("external", False))


def _locked_connection_input(lock: dict[str, Any]) -> dict[str, Any] | None:
    operator_inputs = lock["operator_inputs"]
    if operator_inputs != lock["render_plan"]["operator_inputs"]:
        _render_fail(
            "render_plan_invalid",
            "render_plan.operator_inputs",
            "render plan operator inputs must exactly match the lock projection",
        )
    matches = [item for item in operator_inputs if item["role"] == "connection-targets"]
    if len(matches) > 1:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.connection-targets",
            "only one connection-targets operator input is supported",
        )
    if not matches:
        return None
    operator_input = matches[0]
    semantic = operator_input["semantic"]
    revision = lock["render_plan"]["adapter_revision"]
    dual_line = revision in DUAL_LINE_REVISIONS
    per_origin = revision in PER_ORIGIN_TARGET_REVISIONS
    expected_adapter = (
        "connection-targets@5"
        if dual_line
        else ("connection-targets@4" if per_origin else "connection-targets@3")
    )
    if (
        operator_input["adapter"] != expected_adapter
        or operator_input["path"] != "operator/connection-targets/targets.toml"
        or operator_input["semantic_sha256"] != semantic_sha256(semantic)
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.connection-targets",
            "locked connection-targets adapter identity or semantic digest is invalid",
        )
    expected_keys = {"targets", "notices", "selections"} if per_origin else {"targets", "notices"}
    if set(semantic) != expected_keys:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.connection-targets.semantic",
            "locked connection targets do not contain the exact adapter keys",
        )
    if dual_line:
        for index, target in enumerate(semantic["targets"]):
            if (
                not isinstance(target, dict)
                or set(target) != {"id", "label", "host", "port", "external"}
                or not isinstance(target["id"], str)
                or not isinstance(target["label"], str)
                or not isinstance(target["host"], str)
                or isinstance(target["port"], bool)
                or not isinstance(target["port"], int)
                or not (1 <= target["port"] <= 65535)
                or not isinstance(target["external"], bool)
            ):
                _render_fail(
                    "render_plan_invalid",
                    f"operator_inputs.connection-targets.semantic.targets[{index}]",
                    "locked connection-targets@5 item fields are invalid",
                )
    return semantic


def _locked_connection_targets(lock: dict[str, Any]) -> list[dict[str, Any]] | None:
    value = _locked_connection_input(lock)
    return None if value is None else value["targets"]


def _locked_connection_notices(lock: dict[str, Any]) -> list[dict[str, Any]]:
    if "operator_inputs" not in lock:
        return []
    value = _locked_connection_input(lock)
    return [] if value is None else value.get("notices", [])


def _presentation_release_notice(
    presentation: object, *, path: str
) -> dict[str, Any] | None:
    if presentation is None:
        return None
    if not isinstance(presentation, dict):
        _render_fail(
            "render_plan_invalid",
            path,
            "preset presentation must be a table",
        )
    notice = presentation.get("scratch_release_notice")
    if not isinstance(notice, dict):
        _render_fail(
            "render_plan_invalid",
            f"{path}.scratch_release_notice",
            "a declared preset presentation must include a Scratch release notice",
        )
    return notice


def _locked_scratch_release_notice(lock: dict[str, Any]) -> dict[str, Any] | None:
    presentation = lock.get("presentation")
    render_presentation = lock.get("render_plan", {}).get("presentation")
    if presentation is None and render_presentation is None:
        return None
    if presentation != render_presentation or not isinstance(presentation, dict):
        _render_fail(
            "render_plan_invalid",
            "render_plan.presentation",
            "preset presentation must exactly match the lock projection",
        )
    return _presentation_release_notice(presentation, path="presentation")


def _locked_scratch_runtime_contract(lock: dict[str, Any]) -> dict[str, Any] | None:
    contract = lock.get("scratch_runtime_contract")
    render_contract = lock.get("render_plan", {}).get("scratch_runtime_contract")
    if contract is None and render_contract is None:
        return None
    if contract != render_contract or not isinstance(contract, dict):
        _render_fail(
            "render_plan_invalid",
            "render_plan.scratch_runtime_contract",
            "Scratch runtime contract must exactly match the lock projection",
        )
    return contract


def _locked_minecraft_server(lock: dict[str, Any]) -> dict[str, Any]:
    matches = [
        item for item in lock["operator_inputs"] if item["role"] == "minecraft-server"
    ]
    if len(matches) != 1:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.minecraft-server",
            "compose@4 requires exactly one minecraft-server input",
        )
    operator_input = matches[0]
    semantic = operator_input["semantic"]
    if (
        operator_input["adapter"] != "minecraft-server@1"
        or operator_input["path"] != "operator/minecraft-server/server.toml"
        or operator_input["semantic_sha256"] != semantic_sha256(semantic)
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.minecraft-server",
            "locked minecraft-server adapter identity or semantic digest is invalid",
        )
    return semantic


def _oci_image(
    lock: dict[str, Any], role: str, *, adapter: str, bundle: dict[str, Any] | None = None
) -> tuple[dict[str, Any], str]:
    component = _component_for_role(lock, role, bundle=bundle)
    artifact = _artifact_for_component(lock, component, bundle=bundle)
    if artifact["kind"] != "oci":
        _render_fail(
            "unsupported_artifact_kind",
            f"artifacts.{artifact['id']}",
            f"{adapter} requires an OCI {role} artifact",
        )
    if not OCI_TAG.fullmatch(artifact["version"]):
        _render_fail(
            "render_plan_invalid",
            f"artifacts.{artifact['id']}.version",
            f"{adapter} requires an explicit OCI tag-compatible version",
        )
    return artifact, f"{artifact['locator']}:{artifact['version']}@{artifact['digest']}"


def _mcremote_b2_config(*, adapter: str, minecraft_version: str) -> str:
    return f'''# Generated by mcrctl {adapter}. Do not edit.
api_port: 25575
luckperm_permissions:
  online: "mcr.online"
  offline: "mcr.offline"
  build.range: "mcr.build.range"
default_build_range: 1000
supported_mc_versions:
  - "{minecraft_version}"
auth:
  enforcement: true
  pair_code_ttl_seconds: 120
  session_token_ttl_seconds: 7200
  player_token_ttl_seconds: 0
  max_sessions_per_uuid: 16
'''


def _minecraft_port_publications(
    *,
    bind_address: str | None,
    java_port: int,
    mcremote_port: int,
    geyser_port: bool = False,
) -> list[str]:
    prefix = f"{bind_address}:" if bind_address is not None else ""
    if geyser_port:
        bedrock = [
            f"{prefix}{GEYSER_PORT}:{GEYSER_PORT}/tcp",
            f"{prefix}{GEYSER_PORT}:{GEYSER_PORT}/udp",
        ]
    else:
        bedrock = [f"{prefix}{java_port}:25565/udp"]
    return [
        f"{prefix}{java_port}:25565/tcp",
        *bedrock,
        f"{prefix}{mcremote_port}:25575/tcp",
    ]


def _mcremote_session_only_config(*, adapter: str, minecraft_version: str) -> str:
    return f'''# Generated by mcrctl {adapter}. Do not edit.
api_port: 25575
luckperm_permissions:
  online: "mcr.online"
  offline: "mcr.offline"
  build.range: "mcr.build.range"
default_build_range: 1000
supported_mc_versions:
  - "{minecraft_version}"
auth:
  enforcement: true
  pair_code_ttl_seconds: 120
  session_token_ttl_seconds: 7200
  max_sessions_per_uuid: 16
  credential_store_path: "/data/plugins/McRemote/session-only/store/snapshot.json"
  revocation_authority_path: "/data/plugins/McRemote/session-only/authority"
  max_long_lived_credentials_per_uuid: 16
'''


MAX_WIRESCOPE_ARCHIVE_BYTES = 16 * 1024 * 1024
MAX_WIRESCOPE_ASSETS = 512


def _safe_wirescope_asset_path(name: str) -> PurePosixPath:
    return _safe_bundle_asset_path(
        name,
        reason="wirescope_artifact_invalid",
        label="WireScope",
    )


def _verified_wirescope_assets(
    lock: dict[str, Any],
    *,
    bundle: dict[str, Any] | None = None,
) -> tuple[list[tuple[str, bytes]], bytes]:
    archive_component = _component_for_role(lock, "wirescope-app", bundle=bundle)
    manifest_component = _component_for_role(lock, "wirescope-manifest", bundle=bundle)
    archive_artifact = _artifact_for_component(lock, archive_component, bundle=bundle)
    manifest_artifact = _artifact_for_component(lock, manifest_component, bundle=bundle)
    artifact_store = Path(lock["runtime"]["artifact_store"])
    archive_filename, archive_sha256, archive_path = _verify_artifact_file(
        artifact_store, archive_artifact
    )
    manifest_filename, _manifest_sha256, manifest_path = _verify_artifact_file(
        artifact_store, manifest_artifact
    )
    if archive_filename != "wirescope-app.zip" or manifest_filename != (
        "wirescope-app.manifest.json"
    ):
        _render_fail(
            "wirescope_artifact_invalid",
            "artifacts.wirescope",
            "compose@11 requires the canonical WireScope archive and manifest filenames",
        )
    manifest_source = manifest_path.read_bytes()
    try:
        manifest = json.loads(manifest_source)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        _render_fail(
            "wirescope_manifest_invalid",
            manifest_path,
            f"detached manifest is not valid UTF-8 JSON: {exc}",
        )
    archive_record = manifest.get("archive") if isinstance(manifest, dict) else None
    protocols = manifest.get("protocols") if isinstance(manifest, dict) else None
    asset_records = manifest.get("assets") if isinstance(manifest, dict) else None
    if (
        manifest.get("manifest_schema") != "mcremote.wirescope.app-manifest"
        or manifest.get("manifest_version") != 1
        or not isinstance(archive_record, dict)
        or archive_record.get("file") != archive_filename
        or archive_record.get("format") != "zip"
        or archive_record.get("format_version") != 1
        or archive_record.get("sha256") != archive_sha256
        or not isinstance(protocols, dict)
        or protocols.get("observer_schema")
        != {"name": "mcremote.observer", "version": 1}
        or protocols.get("observer_session") != 1
        or protocols.get("scratch_handoff") != 1
        or protocols.get("station_attach") != 1
        or not isinstance(asset_records, list)
        or not asset_records
        or len(asset_records) > MAX_WIRESCOPE_ASSETS
    ):
        _render_fail(
            "wirescope_manifest_invalid",
            manifest_path,
            "detached manifest does not identify the locked b4 schema/session/handoff contract",
        )
    expected_assets: dict[str, tuple[int, str]] = {}
    for index, record in enumerate(asset_records):
        if (
            not isinstance(record, dict)
            or set(record) != {"path", "bytes", "sha256"}
            or not isinstance(record.get("path"), str)
            or not isinstance(record.get("bytes"), int)
            or isinstance(record.get("bytes"), bool)
            or record["bytes"] < 0
            or not isinstance(record.get("sha256"), str)
            or re.fullmatch(r"[0-9a-f]{64}", record["sha256"]) is None
        ):
            _render_fail(
                "wirescope_manifest_invalid",
                f"assets[{index}]",
                "asset inventory entry is invalid",
            )
        asset_name = _safe_wirescope_asset_path(record["path"]).as_posix()
        if asset_name in expected_assets:
            _render_fail(
                "wirescope_manifest_invalid",
                f"assets[{index}]",
                "asset inventory contains a duplicate path",
            )
        expected_assets[asset_name] = (record["bytes"], record["sha256"])
    if "index.html" not in expected_assets:
        _render_fail(
            "wirescope_manifest_invalid",
            "assets",
            "WireScope artifact must contain index.html",
        )

    extracted: list[tuple[str, bytes]] = []
    total_bytes = 0
    try:
        with zipfile.ZipFile(archive_path) as archive:
            infos = archive.infolist()
            if archive.testzip() is not None:
                _render_fail(
                    "wirescope_artifact_invalid",
                    archive_path,
                    "WireScope archive failed CRC verification",
                )
            observed_names: set[str] = set()
            for info in infos:
                name = _safe_wirescope_asset_path(info.filename).as_posix()
                unix_mode = info.external_attr >> 16
                if info.is_dir() or (unix_mode and stat.S_ISLNK(unix_mode)):
                    _render_fail(
                        "wirescope_artifact_invalid",
                        name,
                        "directories and symbolic links are forbidden in the WireScope archive",
                    )
                if name in observed_names:
                    _render_fail(
                        "wirescope_artifact_invalid",
                        name,
                        "WireScope archive contains a duplicate path",
                    )
                observed_names.add(name)
                total_bytes += info.file_size
                if total_bytes > MAX_WIRESCOPE_ARCHIVE_BYTES:
                    _render_fail(
                        "wirescope_artifact_invalid",
                        archive_path,
                        "WireScope archive exceeds the extracted-size limit",
                    )
                content = archive.read(info)
                expected = expected_assets.get(name)
                if expected != (len(content), hashlib.sha256(content).hexdigest()):
                    _render_fail(
                        "wirescope_artifact_invalid",
                        name,
                        "WireScope asset does not match the detached manifest",
                    )
                extracted.append((name, content))
    except zipfile.BadZipFile as exc:
        _render_fail(
            "wirescope_artifact_invalid",
            archive_path,
            f"WireScope archive is not a valid ZIP: {exc}",
        )
    if {name for name, _content in extracted} != set(expected_assets):
        _render_fail(
            "wirescope_artifact_invalid",
            archive_path,
            "WireScope archive inventory does not exactly match the detached manifest",
        )
    return sorted(extracted), manifest_source


def _locked_composition_input(
    lock: dict[str, Any],
    *,
    role: str,
    adapter: str,
    path: str,
) -> dict[str, Any]:
    matches = [item for item in lock["operator_inputs"] if item["role"] == role]
    if len(matches) != 1:
        _render_fail(
            "render_plan_invalid",
            f"operator_inputs.{role}",
            f"the public renderer requires exactly one {role} input",
        )
    item = matches[0]
    if (
        item["adapter"] != adapter
        or item["path"] != path
        or item["semantic_sha256"] != semantic_sha256(item["semantic"])
    ):
        _render_fail(
            "render_plan_invalid",
            f"operator_inputs.{role}",
            f"locked {role} adapter identity or semantic digest is invalid",
        )
    return item


# compose@13 (vps-server@12), compose@15 (vps-server@13), compose@16
# (vps-server@14), compose@17 (vps-server@15), compose@18 (vps-server@16),
# compose@19 (vps-server@17), compose@20 (vps-server@18), compose@21
# (vps-server@19), compose@22 (vps-server@20), compose@23 (vps-server@21),
# compose@24 (vps-server@22), compose@25 (vps-server@23), compose@26
# (vps-server@24), and compose@27 (vps-server@25) render the public VPS;
# compose@14 renders the home set.
PUBLIC_RENDERER_REVISIONS = frozenset(
    {"13", "15", "16", "17", "18", "19", "20", "21", "22", "23", "24", "25", "26", "27"}
)
SUPPORTED_RENDERER_REVISIONS = PUBLIC_RENDERER_REVISIONS | {"14"}
# Revisions that serve the fixed /candidates/ route beside the homepage.
CANDIDATE_ROUTE_REVISIONS = frozenset(
    {"15", "16", "17", "18", "19", "20", "21", "22", "23", "24", "25", "26", "27"}
)
# Revisions that set every container clock; earlier ones stay on UTC.
CONTAINER_TIME_ZONE = {
    "16": "Asia/Tokyo",
    "17": "Asia/Tokyo",
    "18": "Asia/Tokyo",
    "19": "Asia/Tokyo",
    "20": "Asia/Tokyo",
    "21": "Asia/Tokyo",
    "22": "Asia/Tokyo",
    "23": "Asia/Tokyo",
    "24": "Asia/Tokyo",
    "25": "Asia/Tokyo",
    "26": "Asia/Tokyo",
    "27": "Asia/Tokyo",
}
# Revisions that serve extra Scratch/WireScope name pairs from public-routes@3.
WEB_PAIR_REVISIONS = frozenset({"17", "18", "19", "20", "21", "22", "23", "24", "25", "26", "27"})
PER_ORIGIN_TARGET_REVISIONS = frozenset(
    {"19", "20", "21", "22", "23", "24", "25", "26", "27"}
)
HEAP_ENV_REVISIONS = frozenset({"20", "21", "22", "23", "24", "25", "26", "27"})
# Revisions that give Geyser its own port over TCP and UDP. NetherNet signaling
# needs TCP on the Geyser port, which Java already holds on 25565; earlier
# revisions publish Geyser as UDP on the Java port number.
GEYSER_PORT_REVISIONS = frozenset(
    {"18", "19", "20", "21", "22", "23", "24", "25", "26", "27"}
)
UNITY_SANDBOX_REVISIONS = frozenset({"21", "22", "23", "24", "25", "26", "27"})
UNITY_SANDBOX_V2_REVISIONS = frozenset({"22", "23", "24", "25", "26", "27"})
UNITY_SANDBOX_V3_REVISIONS = frozenset({"24", "25", "26", "27"})
DUAL_LINE_REVISIONS = frozenset({"23", "24", "25", "26", "27"})
BEVY_WEB_REVISIONS = frozenset({"25", "26", "27"})
WS_SYNC_ORIGIN_GUARD_REVISIONS = frozenset({"26", "27"})
HOMEPAGE_REDIRECTS_REVISIONS = frozenset({"27"})
MAX_BEVY_MANIFEST_BYTES = 256 * 1024
MAX_BEVY_ASSET_COUNT = 512
MAX_BEVY_TOTAL_BYTES = 128 * 1024 * 1024
BEVY_PRECOMPRESS_SUFFIXES = frozenset({".wasm", ".js"})
GEYSER_PORT = 19132
UNITY_SANDBOX_ISOLATION_LIMITS: dict[str, Any] = {
    "mem_limit": "512m",
    "memswap_limit": "512m",
    "cpus": 0.5,
    "pids_limit": 256,
    "ulimits": {
        "nofile": {"soft": 1024, "hard": 1024},
    },
    "logging": {
        "driver": "json-file",
        "options": {"max-size": "10m", "max-file": "3"},
    },
}


def unity_sandbox_web_hostnames(sandbox: dict[str, Any]) -> list[str]:
    """Return every hostname (primary and aliases) directly served by Caddy reverse_proxy."""

    return [sandbox["hostname"], *sandbox["aliases"]]


def unity_sandbox_redirect_hostnames(sandbox: dict[str, Any]) -> list[str]:
    """Return every hostname redirected via 302 to the sandbox primary hostname."""

    return list(sandbox.get("redirect_aliases", []))


def unity_sandbox_hostnames(sandbox: dict[str, Any]) -> list[str]:
    """Return every hostname (primary, aliases, and redirect_aliases) bound to one container."""

    return [
        sandbox["hostname"],
        *sandbox["aliases"],
        *sandbox.get("redirect_aliases", []),
    ]


# Strict TCP port 1..65535 without {n,m} quantifiers so Caddyfile never
# mistakes braces inside a regex for placeholders.
_WS_LOCAL_PORT_REGEX = (
    r"(6553[0-5]|655[0-2][0-9]|65[0-4][0-9][0-9]|6[0-4][0-9][0-9][0-9]"
    r"|[1-5][0-9][0-9][0-9][0-9]|[1-9][0-9]?[0-9]?[0-9]?)"
)


def _ws_sync_allowed_origin_regex(
    unity_sandboxes: list[dict[str, Any]],
    bevy_web: dict[str, Any] | None,
) -> str:
    """Return a Caddy RE2 regex matching allowed /ws/sync Origin header values."""

    allowed_hosts: set[str] = set()
    for sandbox in unity_sandboxes:
        allowed_hosts.update(unity_sandbox_web_hostnames(sandbox))
    if bevy_web is not None:
        for route in bevy_web["routes"]:
            allowed_hosts.add(route["hostname"])
    local_origin = rf"http://(localhost|127\.0\.0\.1)(:{_WS_LOCAL_PORT_REGEX})?"
    if not allowed_hosts:
        return rf"^{local_origin}$"
    escaped_hosts = "|".join(re.escape(host) for host in sorted(allowed_hosts))
    return rf"^(https://({escaped_hosts})|{local_origin})$"


def _render_ws_sync_origin_guard(sandbox_id: str, origin_regex: str) -> str:
    """Render a Caddy handle block enforcing Origin allowlisting on /ws/sync."""

    return (
        "    @ws_sync path_regexp (?i)^/+ws/+sync(/.*)?$\n"
        "    handle @ws_sync {\n"
        f'        @allowed_ws_origin header_regexp Origin "{origin_regex}"\n'
        "        handle @allowed_ws_origin {\n"
        f"            reverse_proxy unity-sandbox-{sandbox_id}:8080\n"
        "        }\n"
        "        handle {\n"
        '            respond "Forbidden" 403\n'
        "        }\n"
        "    }\n"
    )


def locked_unity_sandboxes(lock: dict[str, Any]) -> list[dict[str, Any]]:
    """Return validated Unity sandbox containers from a vps-server@19+ lock."""

    operator_inputs = lock["operator_inputs"]
    if operator_inputs != lock["render_plan"]["operator_inputs"]:
        _render_fail(
            "render_plan_invalid",
            "render_plan.operator_inputs",
            "render plan operator inputs must exactly match the lock projection",
        )
    matches = [item for item in operator_inputs if item["role"] == "unity-sandboxes"]
    if not matches:
        return []
    revision = lock["render_plan"]["adapter_revision"]
    if len(matches) > 1 or revision not in UNITY_SANDBOX_REVISIONS:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.unity-sandboxes",
            "unity-sandboxes is supported once on compose@21 and later",
        )
    v3 = revision in UNITY_SANDBOX_V3_REVISIONS
    v2 = revision in UNITY_SANDBOX_V2_REVISIONS
    expected_adapter = (
        "unity-sandboxes@3" if v3 else ("unity-sandboxes@2" if v2 else "unity-sandboxes@1")
    )
    item = matches[0]
    semantic = item["semantic"]
    if (
        item["adapter"] != expected_adapter
        or item["path"] != "operator/unity-sandboxes/sandboxes.toml"
        or item["semantic_sha256"] != semantic_sha256(semantic)
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.unity-sandboxes",
            "locked unity-sandboxes adapter identity or semantic digest is invalid",
        )
    if not isinstance(semantic, dict) or set(semantic) != {"sandboxes"}:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.unity-sandboxes.semantic",
            "locked unity-sandboxes must contain only sandboxes",
        )
    sandboxes = semantic["sandboxes"]
    if not isinstance(sandboxes, list):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.unity-sandboxes.semantic.sandboxes",
            "locked sandboxes must be an array",
        )
    required_keys = {"id", "hostname", "aliases", "image"} | (
        {"redirect_aliases"} if v3 else set()
    )
    allowed_keys = required_keys | ({"tcp_port"} if v2 else set())
    minecraft_ports = {lock["network"]["java_port"], lock["network"]["mcremote_port"]}
    reserved_ports = {80, 443, GEYSER_PORT}
    seen_ids: set[str] = set()
    seen_hostnames: set[str] = set()
    seen_tcp_ports: set[int] = set()
    validated: list[dict[str, Any]] = []
    for entry in sandboxes:
        if (
            not isinstance(entry, dict)
            or not (required_keys <= set(entry) <= allowed_keys)
            or not all(isinstance(entry[key], str) and entry[key] for key in ("id", "hostname", "image"))
            or not isinstance(entry["aliases"], list)
            or len(entry["aliases"]) > 8
            or not all(isinstance(alias, str) and alias for alias in entry["aliases"])
            or entry["aliases"] != sorted(entry["aliases"])
            or (
                v3
                and (
                    not isinstance(entry["redirect_aliases"], list)
                    or len(entry["redirect_aliases"]) > 8
                    or not all(
                        isinstance(alias, str) and alias
                        for alias in entry["redirect_aliases"]
                    )
                    or entry["redirect_aliases"] != sorted(entry["redirect_aliases"])
                )
            )
            or entry["id"] in seen_ids
        ):
            _render_fail(
                "render_plan_invalid",
                "operator_inputs.unity-sandboxes.semantic.sandboxes",
                "locked Unity sandbox entry is invalid or duplicated",
            )
        hostnames = unity_sandbox_hostnames(entry)
        if len(set(hostnames)) != len(hostnames) or any(name in seen_hostnames for name in hostnames):
            _render_fail(
                "render_plan_invalid",
                "operator_inputs.unity-sandboxes.semantic.sandboxes",
                "locked Unity sandbox entry is invalid or duplicated",
            )
        record: dict[str, Any] = {
            "id": entry["id"],
            "hostname": entry["hostname"],
            "aliases": list(entry["aliases"]),
            "image": entry["image"],
        }
        if v3:
            record["redirect_aliases"] = list(entry["redirect_aliases"])
        if "tcp_port" in entry:
            tcp_port = entry["tcp_port"]
            if (
                isinstance(tcp_port, bool)
                or not isinstance(tcp_port, int)
                or not (1 <= tcp_port <= 65535)
                or tcp_port in reserved_ports
                or tcp_port in minecraft_ports
                or tcp_port in seen_tcp_ports
            ):
                _render_fail(
                    "render_plan_invalid",
                    "operator_inputs.unity-sandboxes.semantic.sandboxes",
                    "locked Unity sandbox tcp_port is invalid, reserved, or collides with another declared port",
                )
            seen_tcp_ports.add(tcp_port)
            record["tcp_port"] = tcp_port
        seen_ids.add(entry["id"])
        seen_hostnames.update(hostnames)
        validated.append(record)
    return validated


def _unity_sandbox_service(
    sandbox: dict[str, Any],
    *,
    common_labels: dict[str, str],
    include_v2_options: bool,
) -> dict[str, Any]:
    """Build one Compose service entry for a locked Unity sandbox container."""

    networks: dict[str, Any] = {
        "app": {"aliases": unity_sandbox_hostnames(sandbox)},
    }
    labels = {
        **common_labels,
        "io.mc-remote.unity-sandbox-id": sandbox["id"],
        "io.mc-remote.unity-sandbox-hostname": sandbox["hostname"],
    }
    service: dict[str, Any] = {
        "image": sandbox["image"],
        "restart": "unless-stopped",
        "command": ["--tcp-port", "25575"],
    }
    if include_v2_options:
        service.update(copy.deepcopy(UNITY_SANDBOX_ISOLATION_LIMITS))
        if "tcp_port" in sandbox:
            tcp_port = sandbox["tcp_port"]
            service["ports"] = [f"0.0.0.0:{tcp_port}:25575/tcp"]
            networks["edge"] = {}
            labels["io.mc-remote.unity-sandbox-tcp-port"] = str(tcp_port)
    service["networks"] = networks
    service["labels"] = labels
    return service


LTS_WEB_COMPONENT_ROLES = frozenset(
    {
        "scratch-runtime",
        "websocket-bridge",
        "wirescope-app",
        "wirescope-manifest",
    }
)


def locked_lts_web(lock: dict[str, Any]) -> dict[str, Any] | None:
    """Return validated LTS web semantic input and locked artifact bundle, if enabled."""

    operator_inputs = lock["operator_inputs"]
    if operator_inputs != lock["render_plan"]["operator_inputs"]:
        _render_fail(
            "render_plan_invalid",
            "render_plan.operator_inputs",
            "render plan operator inputs must exactly match the lock projection",
        )
    bundle = lock.get("lts_web")
    render_bundle = lock.get("render_plan", {}).get("lts_web")
    if bundle != render_bundle:
        _render_fail(
            "render_plan_invalid",
            "render_plan.lts_web",
            "LTS web bundle must exactly match the lock projection",
        )
    matches = [item for item in operator_inputs if item["role"] == "lts-web"]
    if not matches and bundle is None:
        return None
    if bool(matches) != (bundle is not None):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.lts-web",
            "lts-web operator input and lts_web projection must both be present or absent",
        )
    revision = lock["render_plan"]["adapter_revision"]
    if len(matches) != 1 or revision not in DUAL_LINE_REVISIONS:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.lts-web",
            "lts-web is supported once on compose@23 and later",
        )
    item = matches[0]
    semantic = item["semantic"]
    if (
        item["adapter"] != "lts-web@1"
        or item["path"] != "operator/lts-web/lts.toml"
        or item["semantic_sha256"] != semantic_sha256(semantic)
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.lts-web",
            "locked lts-web adapter identity or semantic digest is invalid",
        )
    if (
        not isinstance(semantic, dict)
        or set(semantic) - {"notices"} != LTS_WEB_KEYS
        or not isinstance(bundle, dict)
        or bundle.get("preset", {}).get("ref") != semantic["preset"]
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.lts-web.semantic",
            "locked lts-web semantic or preset reference is invalid",
        )
    target_ids = semantic["target_ids"]
    if (
        not isinstance(target_ids, list)
        or not target_ids
        or len(target_ids) != len(set(target_ids))
        or semantic["default_target"] not in target_ids
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.lts-web.semantic.target_ids",
            "locked lts-web target selection is invalid",
        )
    component_roles = [component.get("role") for component in bundle.get("components", [])]
    if set(component_roles) != LTS_WEB_COMPONENT_ROLES or len(component_roles) != len(
        LTS_WEB_COMPONENT_ROLES
    ):
        _render_fail(
            "render_plan_invalid",
            "lts_web.components",
            "locked lts_web bundle must contain exact Scratch, Bridge, and WireScope roles",
        )
    return {"semantic": semantic, "bundle": bundle}


def _safe_bundle_asset_path(name: str, *, reason: str, label: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if (
        not name
        or "\\" in name
        or "\x00" in name
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        _render_fail(reason, name, f"{label} asset path is unsafe")
    return path


def locked_homepage_redirects(lock: dict[str, Any]) -> list[dict[str, Any]]:
    """Return validated homepage path redirects from a vps-server@25+ lock, if enabled."""

    operator_inputs = lock["operator_inputs"]
    if operator_inputs != lock["render_plan"]["operator_inputs"]:
        _render_fail(
            "render_plan_invalid",
            "render_plan.operator_inputs",
            "render plan operator inputs must exactly match the lock projection",
        )
    matches = [item for item in operator_inputs if item["role"] == "homepage-redirects"]
    if not matches:
        return []
    revision = lock["render_plan"]["adapter_revision"]
    if len(matches) != 1 or revision not in HOMEPAGE_REDIRECTS_REVISIONS:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.homepage-redirects",
            "homepage-redirects is supported once on compose@27 and later",
        )
    item = matches[0]
    semantic = item["semantic"]
    if (
        item["adapter"] != "homepage-redirects@1"
        or item["path"] != "operator/homepage-redirects/redirects.toml"
        or item["semantic_sha256"] != semantic_sha256(semantic)
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.homepage-redirects",
            "locked homepage-redirects adapter identity or semantic digest is invalid",
        )
    if not isinstance(semantic, dict) or set(semantic) != {"redirects"}:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.homepage-redirects.semantic",
            "locked homepage-redirects does not contain the exact required keys",
        )
    redirects = semantic["redirects"]
    if (
        not isinstance(redirects, list)
        or not redirects
        or len(redirects) > MAX_HOMEPAGE_REDIRECTS
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.homepage-redirects.semantic.redirects",
            "locked homepage-redirects redirects must be a non-empty array",
        )
    seen_paths: set[str] = set()
    validated: list[dict[str, Any]] = []
    for entry in redirects:
        if not isinstance(entry, dict) or set(entry) != HOMEPAGE_REDIRECT_KEYS:
            _render_fail(
                "render_plan_invalid",
                "operator_inputs.homepage-redirects.semantic.redirects",
                "locked homepage-redirects entry does not contain exact keys",
            )
        entry_path = entry["path"]
        target = entry["target"]
        status = entry["status"]
        if (
            not isinstance(entry_path, str)
            or not entry_path
            or len(entry_path) > MAX_HOMEPAGE_REDIRECT_PATH_CHARACTERS
            or HOMEPAGE_REDIRECT_PATH.fullmatch(entry_path) is None
            or any(segment in {".", ".."} for segment in entry_path.split("/")[1:])
        ):
            _render_fail(
                "render_plan_invalid",
                "operator_inputs.homepage-redirects.semantic.redirects",
                "locked homepage-redirects path is invalid",
            )
        folded = entry_path.casefold()
        if folded == "/candidates" or folded.startswith("/candidates/") or folded in seen_paths:
            _render_fail(
                "render_plan_invalid",
                "operator_inputs.homepage-redirects.semantic.redirects",
                "locked homepage-redirects path is duplicated or collides with /candidates",
            )
        seen_paths.add(folded)
        if (
            not isinstance(target, str)
            or not target
            or len(target) > MAX_HOMEPAGE_REDIRECT_TARGET_CHARACTERS
            or "secret://" in target.casefold()
            or "${" in target
            or any(
                char.isspace()
                or ord(char) < 32
                or ord(char) == 127
                or char in {'"', "\\", "{", "}"}
                for char in target
            )
        ):
            _render_fail(
                "render_plan_invalid",
                "operator_inputs.homepage-redirects.semantic.redirects",
                "locked homepage-redirects target URL is invalid",
            )
        parsed = urlsplit(target)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            _render_fail(
                "render_plan_invalid",
                "operator_inputs.homepage-redirects.semantic.redirects",
                "locked homepage-redirects target must be a credential-free HTTPS URL",
            )
        if (
            isinstance(status, bool)
            or not isinstance(status, int)
            or status not in HOMEPAGE_REDIRECT_STATUSES
        ):
            _render_fail(
                "render_plan_invalid",
                "operator_inputs.homepage-redirects.semantic.redirects",
                "locked homepage-redirects status must be one of 301, 302, 307, 308",
            )
        validated.append(entry)
    if [item["path"] for item in validated] != sorted(item["path"] for item in validated):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.homepage-redirects.semantic.redirects",
            "locked homepage-redirects must be sorted canonically by path",
        )
    return validated


def _render_homepage_redirects(redirects: list[dict[str, Any]]) -> str:
    """Render Caddy path-redirect handle blocks inside the homepage site block."""

    blocks = []
    for index, item in enumerate(redirects):
        path = item["path"]
        target = item["target"]
        status = item["status"]
        blocks.append(
            f"    @homepage_redirect_{index} path {path} {path}/\n"
            f"    handle @homepage_redirect_{index} {{\n"
            f'        redir "{target}" {status}\n'
            "    }\n"
        )
    return "".join(blocks)


def locked_bevy_web(lock: dict[str, Any]) -> dict[str, Any] | None:
    """Return validated Bevy web operator input from a vps-server@23+ lock, if enabled."""

    operator_inputs = lock["operator_inputs"]
    if operator_inputs != lock["render_plan"]["operator_inputs"]:
        _render_fail(
            "render_plan_invalid",
            "render_plan.operator_inputs",
            "render plan operator inputs must exactly match the lock projection",
        )
    matches = [item for item in operator_inputs if item["role"] == "bevy-web"]
    if not matches:
        return None
    revision = lock["render_plan"]["adapter_revision"]
    if len(matches) != 1 or revision not in BEVY_WEB_REVISIONS:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.bevy-web",
            "bevy-web is supported once on compose@25 and later",
        )
    item = matches[0]
    semantic = item["semantic"]
    if (
        item["adapter"] != "bevy-web@1"
        or item["path"] != "operator/bevy-web/bevy.toml"
        or item["semantic_sha256"] != semantic_sha256(semantic)
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.bevy-web",
            "locked bevy-web adapter identity or semantic digest is invalid",
        )
    expected_keys = {
        "archive_filename",
        "archive_origin",
        "archive_sha256",
        "manifest_filename",
        "manifest_origin",
        "manifest_sha256",
        "routes",
    }
    if not isinstance(semantic, dict) or set(semantic) != expected_keys:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.bevy-web.semantic",
            "locked bevy-web does not contain the exact required keys",
        )
    routes = semantic["routes"]
    if not isinstance(routes, list) or not routes:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.bevy-web.semantic.routes",
            "locked bevy-web routes must be a non-empty array",
        )
    seen_hostnames: set[str] = set()
    for route in routes:
        if (
            not isinstance(route, dict)
            or set(route) != {"hostname", "sandbox_id"}
            or not isinstance(route["hostname"], str)
            or not route["hostname"]
            or not isinstance(route["sandbox_id"], str)
            or not route["sandbox_id"]
            or route["hostname"] in seen_hostnames
        ):
            _render_fail(
                "render_plan_invalid",
                "operator_inputs.bevy-web.semantic.routes",
                "locked bevy-web route entry is invalid or duplicated",
            )
        seen_hostnames.add(route["hostname"])
    if [route["hostname"] for route in routes] != sorted(seen_hostnames):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.bevy-web.semantic.routes",
            "locked bevy-web routes must be sorted canonically by hostname",
        )
    return semantic


def _verified_bevy_web_assets(
    lock: dict[str, Any],
    bevy_web: dict[str, Any],
) -> tuple[list[tuple[str, bytes]], bytes, str]:
    artifact_store = Path(lock["runtime"]["artifact_store"])
    archive_filename, archive_sha256, archive_path = _verify_artifact_file(
        artifact_store,
        {
            "id": "bevy-web-archive",
            "kind": "https-file",
            "filename": bevy_web["archive_filename"],
            "sha256": bevy_web["archive_sha256"],
        },
    )
    manifest_filename, _manifest_sha256, manifest_path = _verify_artifact_file(
        artifact_store,
        {
            "id": "bevy-web-manifest",
            "kind": "https-file",
            "filename": bevy_web["manifest_filename"],
            "sha256": bevy_web["manifest_sha256"],
        },
    )
    if manifest_path.is_symlink() or archive_path.is_symlink():
        _render_fail(
            "bevy_web_artifact_invalid",
            manifest_path,
            "Bevy artifact entries in the content-addressed store must not be symlinks",
        )
    if manifest_path.stat().st_size > MAX_BEVY_MANIFEST_BYTES:
        _render_fail(
            "bevy_web_artifact_invalid",
            manifest_path,
            f"Bevy manifest exceeds the {MAX_BEVY_MANIFEST_BYTES}-byte limit",
        )
    manifest_source = manifest_path.read_bytes()
    try:
        manifest = json.loads(manifest_source)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        _render_fail(
            "bevy_web_artifact_invalid",
            manifest_path,
            f"Bevy manifest is not valid UTF-8 JSON: {exc}",
        )
    if not isinstance(manifest, dict):
        _render_fail(
            "bevy_web_artifact_invalid",
            manifest_path,
            "Bevy manifest root must be a JSON object",
        )
    archive_record = manifest.get("archive")
    asset_records = manifest.get("assets")
    archive_size = archive_path.stat().st_size
    if (
        not isinstance(archive_record, dict)
        or archive_record.get("file") != archive_filename
        or archive_record.get("format") != "zip"
        or archive_record.get("sha256") != archive_sha256
        or (
            "bytes" in archive_record
            and (
                isinstance(archive_record["bytes"], bool)
                or archive_record["bytes"] != archive_size
            )
        )
        or not isinstance(asset_records, list)
        or not asset_records
        or len(asset_records) > MAX_BEVY_ASSET_COUNT
    ):
        _render_fail(
            "bevy_web_artifact_invalid",
            manifest_path,
            "Bevy manifest does not match the locked archive or asset inventory shape",
        )
    expected_assets: dict[str, tuple[int, str]] = {}
    declared_total_bytes = 0
    for index, record in enumerate(asset_records):
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("path"), str)
            or not isinstance(record.get("bytes"), int)
            or isinstance(record.get("bytes"), bool)
            or record["bytes"] < 0
            or not isinstance(record.get("sha256"), str)
            or re.fullmatch(r"[0-9a-f]{64}", record["sha256"]) is None
        ):
            _render_fail(
                "bevy_web_artifact_invalid",
                f"assets[{index}]",
                "Bevy asset inventory entry is invalid",
            )
        safe_path = _safe_bundle_asset_path(
            record["path"],
            reason="bevy_web_artifact_invalid",
            label="Bevy",
        )
        asset_name = safe_path.as_posix()
        if asset_name != record["path"]:
            _render_fail(
                "bevy_web_artifact_invalid",
                f"assets[{index}]",
                "Bevy asset path must use canonical normalized POSIX form",
            )
        if safe_path.name.casefold() == "app-config.json":
            _render_fail(
                "bevy_web_artifact_invalid",
                asset_name,
                "app-config.json is forbidden in the Bevy Web bundle",
            )
        if safe_path.suffix.casefold() == ".gz":
            _render_fail(
                "bevy_web_artifact_invalid",
                asset_name,
                "pre-compressed .gz files are forbidden inside the Bevy ZIP archive",
            )
        if asset_name == manifest_filename or asset_name in expected_assets:
            _render_fail(
                "bevy_web_artifact_invalid",
                f"assets[{index}]",
                "Bevy asset path is duplicated or collides with the detached manifest",
            )
        declared_total_bytes += record["bytes"]
        if declared_total_bytes > MAX_BEVY_TOTAL_BYTES:
            _render_fail(
                "bevy_web_artifact_invalid",
                manifest_path,
                "Bevy asset inventory exceeds the total extracted-size limit",
            )
        expected_assets[asset_name] = (record["bytes"], record["sha256"])

    wasm_paths = sorted(name for name in expected_assets if name.casefold().endswith(".wasm"))
    if "index.html" not in expected_assets or not wasm_paths:
        _render_fail(
            "bevy_web_artifact_invalid",
            manifest_path,
            "Bevy Web bundle must contain index.html and at least one .wasm asset",
        )

    extracted: list[tuple[str, bytes]] = []
    total_bytes = 0
    try:
        with zipfile.ZipFile(archive_path) as archive:
            infos = archive.infolist()
            if archive.testzip() is not None:
                _render_fail(
                    "bevy_web_artifact_invalid",
                    archive_path,
                    "Bevy archive failed CRC verification",
                )
            observed_names: set[str] = set()
            for info in infos:
                unix_mode = info.external_attr >> 16
                if unix_mode and stat.S_ISLNK(unix_mode):
                    _render_fail(
                        "bevy_web_artifact_invalid",
                        info.filename,
                        "symbolic links are forbidden in the Bevy archive",
                    )
                if info.is_dir():
                    _safe_bundle_asset_path(
                        info.filename.rstrip("/"),
                        reason="bevy_web_artifact_invalid",
                        label="Bevy",
                    )
                    continue
                safe_path = _safe_bundle_asset_path(
                    info.filename,
                    reason="bevy_web_artifact_invalid",
                    label="Bevy",
                )
                name = safe_path.as_posix()
                if safe_path.name.casefold() == "app-config.json":
                    _render_fail(
                        "bevy_web_artifact_invalid",
                        name,
                        "app-config.json is forbidden in the Bevy Web bundle",
                    )
                if safe_path.suffix.casefold() == ".gz":
                    _render_fail(
                        "bevy_web_artifact_invalid",
                        name,
                        "pre-compressed .gz files are forbidden inside the Bevy ZIP archive",
                    )
                if name in observed_names:
                    _render_fail(
                        "bevy_web_artifact_invalid",
                        name,
                        "Bevy archive contains a duplicate path",
                    )
                observed_names.add(name)
                expected = expected_assets.get(name)
                if expected is None:
                    _render_fail(
                        "bevy_web_artifact_invalid",
                        name,
                        "Bevy archive contains an asset missing from the detached manifest",
                    )
                total_bytes += info.file_size
                if total_bytes > MAX_BEVY_TOTAL_BYTES:
                    _render_fail(
                        "bevy_web_artifact_invalid",
                        archive_path,
                        "Bevy archive exceeds the extracted-size limit",
                    )
                content = archive.read(info)
                if expected != (len(content), hashlib.sha256(content).hexdigest()):
                    _render_fail(
                        "bevy_web_artifact_invalid",
                        name,
                        "Bevy asset does not match the detached manifest",
                    )
                extracted.append((name, content))
    except zipfile.BadZipFile as exc:
        _render_fail(
            "bevy_web_artifact_invalid",
            archive_path,
            f"Bevy archive is not a valid ZIP: {exc}",
        )
    if {name for name, _content in extracted} != set(expected_assets):
        _render_fail(
            "bevy_web_artifact_invalid",
            archive_path,
            "Bevy archive inventory does not exactly match the detached manifest",
        )
    return sorted(extracted), manifest_source, wasm_paths[0]


def _write_bevy_web_bundle(
    staging: Path,
    *,
    assets: list[tuple[str, bytes]],
    manifest_filename: str,
    manifest_source: bytes,
) -> list[str]:
    paths: list[str] = []
    for relative, content in assets:
        output_path = f"bevy-app/{relative}"
        _write_synced(staging / PurePosixPath(output_path), content, mode=0o644)
        paths.append(output_path)
        if PurePosixPath(relative).suffix.casefold() in BEVY_PRECOMPRESS_SUFFIXES:
            gz_output_path = f"{output_path}.gz"
            gz_content = gzip.compress(content, compresslevel=9, mtime=0)
            _write_synced(staging / PurePosixPath(gz_output_path), gz_content, mode=0o644)
            paths.append(gz_output_path)
    detached_path = f"bevy-app/{manifest_filename}"
    _write_synced(staging / PurePosixPath(detached_path), manifest_source, mode=0o644)
    paths.append(detached_path)
    return sorted(paths)


PUBLIC_SERVICES = [
    {"id": "caddy", "role": "caddy-edge"},
    {"id": "scratch", "role": "scratch-runtime"},
    {"id": "bridge", "role": "websocket-bridge"},
    {"id": "minecraft", "role": "minecraft"},
]
PUBLIC_VOLUME_ROLES = [
    {"id": "minecraft-data", "kind": "world"},
    {"id": "caddy-data", "kind": "runtime-data"},
    {"id": "caddy-config", "kind": "runtime-data"},
]
PUBLIC_INPUT_ROLES = frozenset(
    {
        "public-routes",
        "minecraft-server",
        "connection-targets",
        "minecraft-plugins",
        "homepage-static",
        "minecraft-backup",
    }
)
WIRESCOPE_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def _public_server_properties(lock: dict[str, Any], *, adapter: str) -> str:
    server = _locked_minecraft_server(lock)
    properties = [
        ("allow-flight", str(server["allow_flight"]).lower()),
        ("difficulty", server["difficulty"]),
        ("enable-query", str(server["enable_query"]).lower()),
        ("enable-rcon", "false"),
        ("enable-status", str(server["enable_status"]).lower()),
        ("enforce-secure-profile", "true"),
        ("force-gamemode", str(server["force_gamemode"]).lower()),
        ("gamemode", server["gamemode"]),
        ("hardcore", str(server["hardcore"]).lower()),
        ("level-name", lock["world"]["identity"]),
        ("log-ips", str(server["log_ips"]).lower()),
        ("management-server-enabled", str(server["management_server_enabled"]).lower()),
        ("max-players", str(server["max_players"])),
        ("max-tick-time", str(server["max_tick_time"])),
        ("max-world-size", str(server["max_world_size"])),
        ("motd", server["motd"]),
        ("network-compression-threshold", str(server["network_compression_threshold"])),
        ("online-mode", "true"),
        ("server-port", "25565"),
        ("simulation-distance", str(server["simulation_distance"])),
        ("spawn-protection", str(server["spawn_protection"])),
        ("view-distance", str(server["view_distance"])),
        ("white-list", str(server["white_list"]).lower()),
    ]
    return f"# Generated by mcrctl {adapter}. Do not edit.\n" + "".join(
        f"{key}={value}\n" for key, value in properties
    )


def _schema_supports_v2(schema: dict[str, Any] | None) -> bool:
    if not isinstance(schema, dict):
        return False
    branches = schema.get("oneOf")
    if not isinstance(branches, list):
        return False
    return any(
        isinstance(branch, dict)
        and isinstance(branch.get("properties"), dict)
        and isinstance(branch["properties"].get("schema_version"), dict)
        and branch["properties"]["schema_version"].get("const") == 2
        for branch in branches
    )


def _selected_pair_targets(
    lock: dict[str, Any], routes: dict[str, Any], scratch: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    targets = _locked_connection_targets(lock)
    if not targets:
        _render_fail(
            "scratch_runtime_config_invalid",
            "runtime/scratch.json.connection_targets",
            "the public renderer requires a non-empty connection_targets array",
        )
    default_sandbox = routes["minecraft"]
    if lock["render_plan"]["adapter_revision"] in PER_ORIGIN_TARGET_REVISIONS:
        selections = _locked_connection_input(lock)["selections"]
        selection_path = "operator_inputs.connection-targets.semantic.selections"
        if not isinstance(selections, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("scratch"), str)
            for item in selections
        ):
            _render_fail("scratch_runtime_config_invalid", selection_path, "invalid Scratch selections")
        names = [item["scratch"] for item in selections]
        if len(names) != len(set(names)) or set(names) != {pair["scratch"] for pair in web_pairs(routes)}:
            _render_fail(
                "scratch_runtime_config_invalid",
                selection_path,
                "selections must cover every served Scratch origin exactly once",
            )
        selection = next(item for item in selections if item["scratch"] == scratch)
        by_id = {target["id"]: target for target in targets}
        ids = selection.get("target_ids")
        if (
            not isinstance(ids, list)
            or not ids
            or any(not isinstance(item, str) or item not in by_id for item in ids)
            or len(ids) != len(set(ids))
            or selection.get("default_target") not in ids
        ):
            _render_fail(
                "scratch_runtime_config_invalid",
                selection_path,
                f"{scratch} must select catalog ids and a default from its own list",
            )
        return [by_id[item] for item in ids], by_id[selection["default_target"]]
    matching_default = [
        target for target in targets if connection_target_host(target) == default_sandbox
    ]
    if not matching_default:
        _render_fail(
            "scratch_runtime_config_invalid",
            "runtime/scratch.json.default_sandbox",
            "default_sandbox must be listed in connection_targets",
        )
    return targets, matching_default[0]


def _build_scratch_and_bridge_line(
    *,
    bridge_hostname: str,
    scratch_artifact: dict[str, Any],
    contract: dict[str, Any] | None,
    release_notice: dict[str, Any] | None,
    notices: list[dict[str, Any]],
    pair_specs: list[tuple[str, str, list[dict[str, Any]], dict[str, Any]]],
    all_catalog_targets: list[dict[str, Any]],
    scratch_image: str,
    bridge_image: str,
    common_labels: dict[str, str],
    scratch_runtime_path: str,
    bridge_targets_path: str,
    extra_pair_path_fn: Callable[[str], str] | None = None,
    dual_line: bool,
    data_root: Traversable | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str], list[dict[str, Any]]]:
    if not notices:
        _render_fail(
            "scratch_runtime_config_invalid",
            f"{scratch_runtime_path}.notices",
            "the public renderer requires a non-empty operator notice feed",
        )
    schema: dict[str, Any] | None = None
    if contract is not None:
        if scratch_artifact.get("digest") != contract.get("image_digest"):
            _render_fail(
                "scratch_contract_image_mismatch",
                "scratch_runtime_contract.image_digest",
                "locked Scratch image differs from its runtime contract handoff",
            )
        if contract["container_mount_path"] != SCRATCH_RUNTIME_MOUNT:
            _render_fail(
                "scratch_contract_mount_mismatch",
                "services.scratch.volumes",
                "runtime config is not mounted at the locked Scratch contract path",
            )
        try:
            schema = load_runtime_config_schema(contract, data_root=data_root)
        except ScratchContractError as exc:
            _render_fail(exc.reason, exc.path, exc.detail)

    use_v2 = dual_line and _schema_supports_v2(schema)
    served_ids = {target["id"] for _, _, selected, _ in pair_specs for target in selected}
    line_targets = [target for target in all_catalog_targets if target["id"] in served_ids]
    if dual_line and any(
        not connection_target_external(target) and connection_target_port(target) != 25575
        for target in line_targets
    ):
        _render_fail(
            "scratch_runtime_config_invalid",
            "operator_inputs.connection-targets.semantic.targets",
            "local container targets must use internal port 25575",
        )
    if not use_v2:
        if any(connection_target_port(target) != 25575 for target in line_targets):
            _render_fail(
                "scratch_runtime_config_invalid",
                "operator_inputs.connection-targets.semantic.targets",
                "v1 Scratch/Bridge runtime requires port 25575 for every target on this Web line",
            )
        hosts = [connection_target_host(target) for target in line_targets]
        if len(set(hosts)) != len(hosts):
            _render_fail(
                "scratch_runtime_config_invalid",
                "operator_inputs.connection-targets.semantic.targets",
                "v1 Scratch/Bridge runtime requires unique hostnames on the same Web line",
            )

    rendered: dict[str, str] = {}
    for index, (scratch_host, wirescope_host, selected_targets, default_target) in enumerate(pair_specs):
        full_notices = [*notices, release_notice] if release_notice is not None else notices
        if use_v2:
            runtime: dict[str, Any] = {
                "schema_version": 2,
                "connection_enabled": True,
                "bridge_url": f"wss://{bridge_hostname}",
                "default_target_id": default_target["id"],
                "connection_targets": [
                    {
                        "id": target["id"],
                        "label": target["label"],
                        "host": connection_target_host(target),
                        "port": connection_target_port(target),
                    }
                    for target in selected_targets
                ],
                "wirescope_url": f"https://{wirescope_host}/",
                "notices": full_notices,
            }
        else:
            runtime = {
                "bridge_url": f"wss://{bridge_hostname}",
                "default_sandbox": connection_target_host(default_target),
                "connection_targets": [
                    {
                        "id": target["id"],
                        "label": target["label"],
                        "sandbox": connection_target_host(target),
                    }
                    for target in selected_targets
                ],
                "connection_enabled": True,
                "release_identity": scratch_artifact["version"],
                "notices": full_notices,
                "wirescope_url": f"https://{wirescope_host}/",
            }
            if contract is not None:
                runtime["schema_version"] = 1
                runtime.pop("release_identity")
        if schema is not None:
            try:
                validate_runtime_config(runtime, schema)
            except ScratchContractError as exc:
                _render_fail(exc.reason, exc.path, exc.detail)
        relative = scratch_runtime_path if index == 0 else extra_pair_path_fn(scratch_host)  # type: ignore[misc]
        rendered[relative] = json.dumps(runtime, ensure_ascii=False, indent=2) + "\n"

    scratch_service = {
        "image": scratch_image,
        "restart": "unless-stopped",
        "volumes": [
            {
                "type": "bind",
                "source": f"./{scratch_runtime_path}",
                "target": SCRATCH_RUNTIME_MOUNT,
                "read_only": True,
            }
        ],
        "networks": ["app"],
        "labels": common_labels,
    }

    bridge_has_external = dual_line and any(
        connection_target_external(target) for target in line_targets
    )
    bridge_networks: Any = (
        {"app": {}, "egress": {"gw_priority": 1}} if bridge_has_external else ["app"]
    )
    primary_default = pair_specs[0][3]
    origin_allowlist = ",".join(
        f"https://{scratch_host}" for scratch_host, _, _, _ in pair_specs
    )
    if use_v2:
        container_targets_file = f"/etc/mc-remote/{PurePosixPath(bridge_targets_path).name}"
        bridge_targets_doc = {
            "schema_version": 1,
            "default_target_id": primary_default["id"],
            "targets": [
                {
                    "id": target["id"],
                    "label": target["label"],
                    "host": connection_target_host(target),
                    "port": connection_target_port(target),
                }
                for target in line_targets
            ],
        }
        rendered[bridge_targets_path] = (
            json.dumps(bridge_targets_doc, ensure_ascii=False, indent=2) + "\n"
        )
        bridge_service: dict[str, Any] = {
            "image": bridge_image,
            "restart": "unless-stopped",
            "environment": {
                "BRIDGE_WS_HOST": "0.0.0.0",
                "BRIDGE_WS_PORT": "8080",
                "BRIDGE_ORIGIN_ALLOWLIST": origin_allowlist,
                "BRIDGE_TARGETS_FILE": container_targets_file,
            },
            "volumes": [
                {
                    "type": "bind",
                    "source": f"./{bridge_targets_path}",
                    "target": container_targets_file,
                    "read_only": True,
                }
            ],
            "networks": bridge_networks,
            "labels": common_labels,
        }
    else:
        sandbox_allowlist = sorted({connection_target_host(target) for target in line_targets})
        bridge_service = {
            "image": bridge_image,
            "restart": "unless-stopped",
            "environment": {
                "BRIDGE_WS_HOST": "0.0.0.0",
                "BRIDGE_WS_PORT": "8080",
                "BRIDGE_ORIGIN_ALLOWLIST": origin_allowlist,
                "BRIDGE_SANDBOX_ALLOWLIST": ",".join(sandbox_allowlist),
                "BRIDGE_DEFAULT_SANDBOX": connection_target_host(primary_default),
                "BRIDGE_SANDBOX_PORT": "25575",
            },
            "networks": bridge_networks,
            "labels": common_labels,
        }
    return scratch_service, bridge_service, rendered, line_targets


SCRATCH_RUNTIME_MOUNT = "/usr/share/nginx/html/mc-remote-runtime-config.json"


def _compose_public(
    lock: dict[str, Any], *, data_root: Traversable | None = None
) -> tuple[dict[str, Any], dict[str, str]]:
    """vps-server@12 to @16: public Caddy edge, Scratch, Bridge, and Minecraft on one host.

    compose@15 (vps-server@13) adds the fixed ``/candidates/`` route. It serves the
    directory beside the artifact store that the operator fills with release
    candidates, separate from the homepage directory that ``homepage sync`` replaces.
    compose@16 (vps-server@14) also sets ``TZ`` in every container, so server logs,
    Discord relays, and ServerBackup schedules read local time instead of UTC.
    compose@17 (vps-server@15) serves the extra Scratch/WireScope name pairs of
    public-routes@3. Caddy answers each extra Scratch name's runtime config with
    that pair's WireScope URL, so one name never hands off to another pair's
    WireScope. Bridge accepts every Scratch origin, and the Minecraft service
    answers every allowed sandbox name inside the app network.
    compose@18 (vps-server@16) publishes Geyser on its own port 19132 over TCP
    and UDP, for NetherNet, instead of UDP on the Java port number.

    compose@19 (vps-server@17) selects targets and a default for each Scratch
    origin, using the common connection-targets@4 catalog. compose@20
    (vps-server@18) adds a required, locked Minecraft heap setting. compose@21
    (vps-server@19) adds internal Unity sandbox containers via unity-sandboxes@1.
    compose@22 (vps-server@20) adds unity-sandboxes@2 optional external tcp_port
    publication and container resource isolation limits for Unity sandboxes.
    """

    revision = lock["render_plan"]["adapter_revision"]
    dual_line = revision in DUAL_LINE_REVISIONS
    lts_web = locked_lts_web(lock) if dual_line else None
    bevy_web = locked_bevy_web(lock) if revision in BEVY_WEB_REVISIONS else None
    homepage_redirects = (
        locked_homepage_redirects(lock) if revision in HOMEPAGE_REDIRECTS_REVISIONS else []
    )
    unity_sandboxes = (
        locked_unity_sandboxes(lock) if revision in UNITY_SANDBOX_REVISIONS else []
    )
    expected_services = [
        *PUBLIC_SERVICES,
        *(
            [
                {"id": "scratch-lts", "role": "scratch-runtime"},
                {"id": "bridge-lts", "role": "websocket-bridge"},
            ]
            if lts_web is not None
            else []
        ),
        *(
            {"id": f"unity-sandbox-{sandbox['id']}", "role": "unity-sandbox"}
            for sandbox in unity_sandboxes
        ),
    ]
    if lock["render_plan"]["services"] != expected_services:
        _render_fail(
            "render_plan_invalid",
            "render_plan.services",
            "the public renderer requires the canonical caddy, scratch, bridge, "
            "minecraft, and declared Unity sandbox services",
        )
    if lock["render_plan"]["volume_roles"] != PUBLIC_VOLUME_ROLES:
        _render_fail(
            "render_plan_invalid",
            "render_plan.volume_roles",
            "the public renderer requires the canonical Minecraft and Caddy volume roles",
        )
    volume_assignments = {
        assignment["role"]: assignment["identity"] for assignment in lock["runtime"]["volumes"]
    }
    if set(volume_assignments) != {role["id"] for role in PUBLIC_VOLUME_ROLES}:
        _render_fail(
            "render_plan_invalid",
            "runtime.volumes",
            "the public renderer requires exactly one assignment for every declared volume role",
        )
    deployment_name = lock["deployment"]["name"]
    if not COMPOSE_NAME.fullmatch(deployment_name):
        _render_fail(
            "render_plan_invalid",
            "deployment.name",
            "the public renderer requires a Compose-compatible deployment name",
        )
    network = lock["network"]
    if network["bind_address"] != "0.0.0.0":
        _render_fail(
            "render_plan_invalid",
            "network.bind_address",
            "public publication requires the explicit IPv4 wildcard address",
        )
    # Validates that the locked inputs are exactly the render plan's public roles.
    _locked_minecraft_motd(lock, allowed_roles=_allowed_public_input_roles(lock))

    adapter = f"compose@{revision}"
    _, caddy_image = _oci_image(lock, "caddy-edge", adapter=adapter)
    scratch_artifact, scratch_image = _oci_image(lock, "scratch-runtime", adapter=adapter)
    _, bridge_image = _oci_image(lock, "websocket-bridge", adapter=adapter)
    _, minecraft_image = _oci_image(lock, "minecraft-runtime", adapter=adapter)
    paper_component = _component_for_role(lock, "paper-server")
    artifact_store = Path(lock["runtime"]["artifact_store"])
    paper_filename, paper_sha256, paper_path = _verify_artifact_file(
        artifact_store, _artifact_for_component(lock, paper_component)
    )
    plugin_filename, plugin_sha256, plugin_path = _verify_artifact_file(
        artifact_store,
        _artifact_for_component(lock, _component_for_role(lock, "mcremote-plugin")),
    )
    minecraft_version = paper_component.get("minecraft_version")
    if not isinstance(minecraft_version, str) or not minecraft_version:
        _render_fail(
            "render_plan_invalid",
            "components.paper-server.minecraft_version",
            "the public renderer requires an explicit Minecraft target version",
        )
    heap = lock.get("minecraft", {}).get("heap")
    if revision in HEAP_ENV_REVISIONS and heap is None:
        _render_fail(
            "render_plan_invalid",
            "minecraft.heap",
            f"compose@{revision} requires a locked Minecraft heap",
        )

    routes = _locked_public_routes(lock)
    _verified_wirescope_assets(lock)
    pairs = web_pairs(routes)
    route_hostnames = {
        routes["homepage"],
        *routes["homepage_aliases"],
        routes["bridge"],
        routes["minecraft"],
        *(name for pair in pairs for name in (pair["scratch"], pair["wirescope"])),
    }
    unity_hostnames = {
        name for sandbox in unity_sandboxes for name in unity_sandbox_hostnames(sandbox)
    }
    if route_hostnames & unity_hostnames:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.unity-sandboxes.semantic.sandboxes",
            "Unity sandbox hostnames must not collide with public-routes hostnames",
        )
    common_labels = {
        "io.mc-remote.deployment": deployment_name,
        "io.mc-remote.environment": lock["environment"]["identity"],
        "io.mc-remote.world": lock["world"]["identity"],
        "io.mc-remote.lock": lock["lock_identity"],
    }
    lts_hostnames: set[str] = set()
    if lts_web is not None:
        lts_semantic = lts_web["semantic"]
        lts_hostnames = {
            lts_semantic["scratch"],
            lts_semantic["bridge"],
            lts_semantic["wirescope"],
        }
        if lts_hostnames & (route_hostnames | unity_hostnames):
            _render_fail(
                "render_plan_invalid",
                "operator_inputs.lts-web.semantic",
                "LTS web hostnames must not collide with public-routes or unity-sandboxes hostnames",
            )
    extra_pairs = pairs[1:]
    if extra_pairs and revision not in WEB_PAIR_REVISIONS:
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.public-routes.semantic.web_pairs",
            f"compose@{revision} cannot serve extra Scratch/WireScope name pairs",
        )
    all_catalog_targets = _locked_connection_targets(lock) or []
    bevy_hostnames: set[str] = set()
    if bevy_web is not None:
        _verified_bevy_web_assets(lock, bevy_web)
        sandbox_ids = {sandbox["id"] for sandbox in unity_sandboxes}
        for route in bevy_web["routes"]:
            if route["sandbox_id"] not in sandbox_ids:
                _render_fail(
                    "render_plan_invalid",
                    "operator_inputs.bevy-web.semantic.routes",
                    f"bevy-web references unknown unity sandbox id {route['sandbox_id']}",
                )
        bevy_hostnames = {route["hostname"] for route in bevy_web["routes"]}
        if bevy_hostnames & (route_hostnames | unity_hostnames | lts_hostnames):
            _render_fail(
                "render_plan_invalid",
                "operator_inputs.bevy-web.semantic.routes",
                "bevy-web hostnames must not collide with public-routes, unity-sandboxes, or lts-web hostnames",
            )
    local_hostnames = route_hostnames | unity_hostnames | lts_hostnames | bevy_hostnames
    if dual_line and any(
        connection_target_external(target) and connection_target_host(target) in local_hostnames
        for target in all_catalog_targets
    ):
        _render_fail(
            "render_plan_invalid",
            "operator_inputs.connection-targets.semantic.targets",
            "external connection target host must not collide with local route hostnames",
        )
    primary_pair_specs = [
        (pair["scratch"], pair["wirescope"], *_selected_pair_targets(lock, routes, pair["scratch"]))
        for pair in pairs
    ]
    notices = _locked_connection_notices(lock)
    primary_scratch_service, primary_bridge_service, line_rendered_files, primary_line_targets = (
        _build_scratch_and_bridge_line(
            bridge_hostname=routes["bridge"],
            scratch_artifact=scratch_artifact,
            contract=_locked_scratch_runtime_contract(lock),
            release_notice=_locked_scratch_release_notice(lock),
            notices=notices,
            pair_specs=primary_pair_specs,
            all_catalog_targets=all_catalog_targets,
            scratch_image=scratch_image,
            bridge_image=bridge_image,
            common_labels=common_labels,
            scratch_runtime_path="runtime/scratch.json",
            bridge_targets_path="runtime/bridge-targets.json",
            extra_pair_path_fn=lambda scratch_host: web_pair_runtime_path({"scratch": scratch_host}),
            dual_line=dual_line,
            data_root=data_root,
        )
    )
    all_served_targets = list(primary_line_targets)
    lts_services: dict[str, Any] = {}
    lts_caddy_sites = ""
    if lts_web is not None:
        lts_semantic = lts_web["semantic"]
        lts_bundle = lts_web["bundle"]
        _verified_wirescope_assets(lock, bundle=lts_bundle)
        lts_scratch_artifact, lts_scratch_image = _oci_image(
            lock, "scratch-runtime", adapter=adapter, bundle=lts_bundle
        )
        _, lts_bridge_image = _oci_image(
            lock, "websocket-bridge", adapter=adapter, bundle=lts_bundle
        )
        catalog_by_id = {target["id"]: target for target in all_catalog_targets}
        if any(tid not in catalog_by_id for tid in lts_semantic["target_ids"]):
            _render_fail(
                "render_plan_invalid",
                "operator_inputs.lts-web.semantic.target_ids",
                "lts-web references an unknown connection target id",
            )
        lts_selected = [catalog_by_id[tid] for tid in lts_semantic["target_ids"]]
        lts_default = catalog_by_id[lts_semantic["default_target"]]
        lts_pair_specs = [
            (lts_semantic["scratch"], lts_semantic["wirescope"], lts_selected, lts_default)
        ]
        lts_release_notice = _presentation_release_notice(
            lts_bundle.get("presentation"), path="lts_web.presentation"
        )
        lts_scratch_svc, lts_bridge_svc, lts_rendered_files, lts_line_targets = (
            _build_scratch_and_bridge_line(
                bridge_hostname=lts_semantic["bridge"],
                scratch_artifact=lts_scratch_artifact,
                contract=lts_bundle.get("scratch_runtime_contract"),
                release_notice=lts_release_notice,
                notices=lts_semantic.get("notices", notices),
                pair_specs=lts_pair_specs,
                all_catalog_targets=all_catalog_targets,
                scratch_image=lts_scratch_image,
                bridge_image=lts_bridge_image,
                common_labels=common_labels,
                scratch_runtime_path="runtime/scratch-lts.json",
                bridge_targets_path="runtime/bridge-lts-targets.json",
                dual_line=dual_line,
                data_root=data_root,
            )
        )
        line_rendered_files.update(lts_rendered_files)
        all_served_targets.extend(lts_line_targets)
        lts_services = {
            "scratch-lts": lts_scratch_svc,
            "bridge-lts": lts_bridge_svc,
        }
        lts_caddy_sites = f"""
{lts_semantic["scratch"]} {{
    header Referrer-Policy "strict-origin-when-cross-origin"
    reverse_proxy scratch-lts:8080
}}

{lts_semantic["bridge"]} {{
    reverse_proxy bridge-lts:8080
}}

{lts_semantic["wirescope"]} {{
    root * /srv/wirescope-lts
    header {{
        Cross-Origin-Opener-Policy "unsafe-none"
        Referrer-Policy "no-referrer"
        X-Content-Type-Options "nosniff"
        Cache-Control "no-store"
        Content-Security-Policy "{WIRESCOPE_CSP}"
    }}
    file_server
}}
"""
    local_served_hosts = {
        connection_target_host(target)
        for target in all_served_targets
        if not connection_target_external(target)
    }
    if revision in WEB_PAIR_REVISIONS:
        minecraft_aliases = sorted(local_served_hosts - unity_hostnames) or [routes["minecraft"]]
    else:
        minecraft_aliases = [routes["minecraft"]]

    plugin_input = _locked_composition_input(
        lock,
        role="minecraft-plugins",
        adapter="minecraft-plugins@1",
        path="operator/minecraft-plugins/plugins.toml",
    )
    _locked_composition_input(
        lock,
        role="homepage-static",
        adapter="homepage-static@1",
        path="operator/homepage-static/homepage.toml",
    )
    backup_input = _locked_composition_input(
        lock,
        role="minecraft-backup",
        adapter="minecraft-backup@1",
        path="operator/minecraft-backup/backup.toml",
    )
    store = artifact_store.resolve()
    minecraft_volumes: list[dict[str, Any]] = [
        {"type": "volume", "source": "minecraft-data", "target": "/data"},
        {"type": "bind", "source": "./minecraft", "target": "/config", "read_only": True},
        {
            "type": "bind",
            "source": str(paper_path),
            "target": f"/artifacts/{paper_filename}",
            "read_only": True,
        },
        {
            "type": "bind",
            "source": str(plugin_path),
            "target": f"/plugins/{plugin_filename}",
            "read_only": True,
        },
    ]
    targets = {volume["target"] for volume in minecraft_volumes}
    for plugin in plugin_input["semantic"]["plugins"]:
        source = store / "sha256" / plugin["sha256"]
        if not source.is_file() or source.is_symlink() or _sha256_file(source) != plugin["sha256"]:
            _render_fail(
                "runtime_content_missing",
                source,
                f"exact peripheral plugin {plugin['filename']} is absent or invalid",
            )
        target = f"/plugins/{plugin['filename']}"
        if target in targets:
            _render_fail(
                "render_plan_invalid",
                target,
                "peripheral plugin target collides with a preset-owned artifact",
            )
        targets.add(target)
        minecraft_volumes.append(
            {"type": "bind", "source": str(source), "target": target, "read_only": True}
        )
    backup_path = Path(backup_input["semantic"]["host_path"])
    if backup_path.is_symlink() or not backup_path.is_dir():
        _render_fail(
            "runtime_content_missing",
            backup_path,
            "configured Minecraft backup path must be one existing real directory",
        )
    if "/backup" in targets:
        _render_fail(
            "render_plan_invalid",
            "/backup",
            "backup target collides with another canonical mount",
        )
    minecraft_volumes.append({"type": "bind", "source": str(backup_path), "target": "/backup"})

    homepage_domains = ", ".join([routes["homepage"], *routes["homepage_aliases"]])
    caddy_site_mounts: list[dict[str, Any]] = [
        {
            "type": "bind",
            "source": str(store.parent / "homepage"),
            "target": "/srv/homepage",
            "read_only": True,
        }
    ]
    if revision in CANDIDATE_ROUTE_REVISIONS:
        candidates = store.parent / "candidates"
        if candidates.is_symlink() or not candidates.is_dir():
            _render_fail(
                "runtime_content_missing",
                candidates,
                "the release-candidate directory must be one existing real directory "
                "beside the artifact store",
            )
        caddy_site_mounts.append(
            {
                "type": "bind",
                "source": str(candidates),
                "target": "/srv/candidates",
                "read_only": True,
            }
        )
        homepage_redirect_blocks = _render_homepage_redirects(homepage_redirects)
        homepage_site = f"""    handle_path /candidates/* {{
        root * /srv/candidates
        header X-Robots-Tag "noindex, nofollow"
        @zip path *.zip
        header @zip Content-Type "application/zip"
        @jar path *.jar
        header @jar Content-Type "application/java-archive"
        @whl path *.whl
        header @whl Content-Type "application/zip"
        file_server
    }}
{homepage_redirect_blocks}    handle {{
        root * /srv/homepage
        encode zstd gzip
        file_server
    }}"""
    else:
        homepage_site = """    root * /srv/homepage
    encode zstd gzip
    file_server"""
    if extra_pairs:
        caddy_site_mounts.append(
            {
                "type": "bind",
                "source": "./runtime/web-pairs",
                "target": "/srv/web-pairs",
                "read_only": True,
            }
        )
    if lts_web is not None:
        caddy_site_mounts.append(
            {
                "type": "bind",
                "source": "./wirescope-lts",
                "target": "/srv/wirescope-lts",
                "read_only": True,
            }
        )
    if bevy_web is not None:
        caddy_site_mounts.append(
            {
                "type": "bind",
                "source": "./bevy-app",
                "target": "/srv/bevy-app",
                "read_only": True,
            }
        )
    extra_scratch_sites = "".join(
        f"""
{pair["scratch"]} {{
    header Referrer-Policy "strict-origin-when-cross-origin"
    handle /mc-remote-runtime-config.json {{
        root * /srv/web-pairs
        rewrite * /{pair["scratch"]}.json
        file_server
    }}
    handle {{
        reverse_proxy scratch:8080
    }}
}}
"""
        for pair in extra_pairs
    )
    wirescope_domains = ", ".join(pair["wirescope"] for pair in pairs)
    guard_ws_origin = revision in WS_SYNC_ORIGIN_GUARD_REVISIONS
    ws_origin_regex = (
        _ws_sync_allowed_origin_regex(unity_sandboxes, bevy_web) if guard_ws_origin else ""
    )
    unity_sandbox_sites_parts: list[str] = []
    for sandbox in unity_sandboxes:
        web_hosts = ", ".join(unity_sandbox_web_hostnames(sandbox))
        if guard_ws_origin:
            guarded_ws = _render_ws_sync_origin_guard(sandbox["id"], ws_origin_regex)
            unity_sandbox_sites_parts.append(
                f"\n{web_hosts} {{\n{guarded_ws}    handle {{\n"
                f"        reverse_proxy unity-sandbox-{sandbox['id']}:8080\n    }}\n}}\n"
            )
        else:
            unity_sandbox_sites_parts.append(
                f"\n{web_hosts} {{\n    reverse_proxy unity-sandbox-{sandbox['id']}:8080\n}}\n"
            )
        redirect_hosts = unity_sandbox_redirect_hostnames(sandbox)
        if redirect_hosts:
            redirect_names = ", ".join(redirect_hosts)
            unity_sandbox_sites_parts.append(
                f"\n{redirect_names} {{\n    redir https://{sandbox['hostname']}{{uri}} 302\n}}\n"
            )
    unity_sandbox_sites = "".join(unity_sandbox_sites_parts)
    bevy_web_sites = ""
    if bevy_web is not None:
        bevy_web_sites = "".join(
            f"""
{route["hostname"]} {{
{_render_ws_sync_origin_guard(route["sandbox_id"], ws_origin_regex) if guard_ws_origin else f'''    handle /ws/sync {{
        reverse_proxy unity-sandbox-{route["sandbox_id"]}:8080
    }}
'''}    handle /healthz {{
        reverse_proxy unity-sandbox-{route["sandbox_id"]}:8080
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
}}
"""
            for route in bevy_web["routes"]
        )
    caddyfile = f"""# Generated by mcrctl {adapter}. Do not edit.
{homepage_domains} {{
{homepage_site}
}}

{routes["scratch"]} {{
    header Referrer-Policy "strict-origin-when-cross-origin"
    reverse_proxy scratch:8080
}}
{extra_scratch_sites}
{routes["bridge"]} {{
    reverse_proxy bridge:8080
}}

{wirescope_domains} {{
    root * /srv/wirescope
    header {{
        Cross-Origin-Opener-Policy "unsafe-none"
        Referrer-Policy "no-referrer"
        X-Content-Type-Options "nosniff"
        Cache-Control "no-store"
        Content-Security-Policy "{WIRESCOPE_CSP}"
    }}
    file_server
}}
{lts_caddy_sites}{unity_sandbox_sites}{bevy_web_sites}"""
    include_unity_v2_options = revision in UNITY_SANDBOX_V2_REVISIONS
    unity_services = {
        f"unity-sandbox-{sandbox['id']}": _unity_sandbox_service(
            sandbox,
            common_labels=common_labels,
            include_v2_options=include_unity_v2_options,
        )
        for sandbox in unity_sandboxes
    }
    compose = {
        "name": deployment_name,
        "services": {
            "caddy": {
                "image": caddy_image,
                "restart": "unless-stopped",
                "cap_drop": ["ALL"],
                "cap_add": ["NET_BIND_SERVICE"],
                "ports": ["0.0.0.0:80:80/tcp", "0.0.0.0:443:443/tcp"],
                "volumes": [
                    {"type": "bind", "source": "./Caddyfile", "target": "/etc/caddy/Caddyfile", "read_only": True},
                    {"type": "volume", "source": "caddy-data", "target": "/data"},
                    {"type": "volume", "source": "caddy-config", "target": "/config"},
                    {"type": "bind", "source": "./wirescope", "target": "/srv/wirescope", "read_only": True},
                    *caddy_site_mounts,
                ],
                "networks": ["edge", "app"],
                "labels": common_labels,
            },
            "scratch": primary_scratch_service,
            "bridge": primary_bridge_service,
            "minecraft": {
                "image": minecraft_image,
                "restart": "unless-stopped",
                "environment": {
                    "EULA": "TRUE",
                    "TYPE": "PAPER",
                    "VERSION": minecraft_version,
                    "PAPER_CUSTOM_JAR": f"/artifacts/{paper_filename}",
                    "ONLINE_MODE": "true",
                    "ENABLE_RCON": "false",
                    "CREATE_CONSOLE_IN_PIPE": "true",
                    "REMOVE_OLD_MODS": "true",
                    "REMOVE_OLD_MODS_DEPTH": "1",
                    "SKIP_DOWNLOAD_DEFAULTS": "true",
                    "COPY_CONFIG_DEST": "/data",
                    # Seed-once, not force-enforced: see
                    # docs/operator-editable-runtime-config-design_ja.md.
                    "SYNC_SKIP_NEWER_IN_DESTINATION": "true",
                    "REPLACE_ENV_DURING_SYNC": "false",
                    "LEVEL": lock["world"]["identity"],
                    **(
                        {"INIT_MEMORY": heap, "MEMORY": heap}
                        if revision in HEAP_ENV_REVISIONS and heap is not None
                        else {}
                    ),
                },
                "ports": _minecraft_port_publications(
                    bind_address="0.0.0.0",
                    java_port=network["java_port"],
                    mcremote_port=network["mcremote_port"],
                    geyser_port=revision in GEYSER_PORT_REVISIONS,
                ),
                "volumes": minecraft_volumes,
                "networks": {
                    "app": {"aliases": minecraft_aliases},
                    "egress": {"gw_priority": 1},
                },
                "labels": {
                    **common_labels,
                    "io.mc-remote.paper-sha256": paper_sha256,
                    "io.mc-remote.plugin-sha256": plugin_sha256,
                    "io.mc-remote.peripheral-plugins": plugin_input["semantic_sha256"],
                },
            },
            **lts_services,
            **unity_services,
        },
        "networks": {
            "edge": {"internal": False, "enable_ipv6": False},
            "app": {"internal": True, "enable_ipv6": False},
            "egress": {"internal": False, "enable_ipv6": False},
        },
        "volumes": {
            role: {"name": identity, "external": True}
            for role, identity in volume_assignments.items()
        },
    }
    time_zone = CONTAINER_TIME_ZONE.get(revision)
    if time_zone is not None:
        for service in compose["services"].values():
            service.setdefault("environment", {})["TZ"] = time_zone
    rendered_files = {
        "Caddyfile": caddyfile,
        "runtime/scratch.json": line_rendered_files["runtime/scratch.json"],
        "minecraft/server.properties": _public_server_properties(lock, adapter=adapter),
        "minecraft/plugins/McRemote/config.yml": _mcremote_session_only_config(
            adapter=adapter, minecraft_version=minecraft_version
        ),
        **{
            path: content
            for path, content in line_rendered_files.items()
            if path != "runtime/scratch.json"
        },
    }
    return compose, rendered_files


def _compose_v14(lock: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """home-server@6: Caddy/Scratch/Bridge fronted by a tailnet hostname, no public bind."""

    expected_services = [
        {"id": "caddy", "role": "caddy-edge"},
        {"id": "scratch", "role": "scratch-runtime"},
        {"id": "bridge", "role": "websocket-bridge"},
        {"id": "minecraft", "role": "minecraft"},
    ]
    if lock["render_plan"]["services"] != expected_services:
        _render_fail(
            "render_plan_invalid",
            "render_plan.services",
            "compose@14 requires exactly the caddy/scratch/bridge/minecraft services",
        )
    expected_volume_roles = [
        {"id": "minecraft-data", "kind": "world"},
        {"id": "caddy-data", "kind": "runtime-data"},
        {"id": "caddy-config", "kind": "runtime-data"},
    ]
    if lock["render_plan"]["volume_roles"] != expected_volume_roles:
        _render_fail(
            "render_plan_invalid",
            "render_plan.volume_roles",
            "compose@14 requires its exact declared volume roles",
        )
    volume_assignments = {
        assignment["role"]: assignment["identity"] for assignment in lock["runtime"]["volumes"]
    }
    if set(volume_assignments) != {role["id"] for role in expected_volume_roles}:
        _render_fail(
            "render_plan_invalid",
            "runtime.volumes",
            "compose@14 requires exactly one assignment for every declared volume role",
        )

    deployment_name = lock["deployment"]["name"]
    if not COMPOSE_NAME.fullmatch(deployment_name):
        _render_fail(
            "render_plan_invalid",
            "deployment.name",
            "compose@14 deployment name must be a Compose-compatible token",
        )
    network = lock["network"]

    caddy_artifact, caddy_image = _oci_image(lock, "caddy-edge", adapter="compose@14")
    scratch_artifact, scratch_image = _oci_image(lock, "scratch-runtime", adapter="compose@14")
    _, bridge_image = _oci_image(lock, "websocket-bridge", adapter="compose@14")
    _, minecraft_image = _oci_image(lock, "minecraft-runtime", adapter="compose@14")
    paper_component = _component_for_role(lock, "paper-server")
    plugin_component = _component_for_role(lock, "mcremote-plugin")
    paper_artifact = _artifact_for_component(lock, paper_component)
    plugin_artifact = _artifact_for_component(lock, plugin_component)
    artifact_store = Path(lock["runtime"]["artifact_store"])
    paper_filename, paper_sha256, paper_path = _verify_artifact_file(artifact_store, paper_artifact)
    plugin_filename, plugin_sha256, plugin_path = _verify_artifact_file(
        artifact_store, plugin_artifact
    )
    minecraft_version = paper_component.get("minecraft_version")
    if not isinstance(minecraft_version, str) or not minecraft_version:
        _render_fail(
            "render_plan_invalid",
            "components.paper-server.minecraft_version",
            "compose@14 requires an explicit Minecraft target version",
        )

    routes = _locked_lan_routes(lock)
    hostname = routes["hostname"]
    scratch_port = routes["scratch_port"]
    bridge_port = routes["bridge_port"]
    motd = _locked_minecraft_motd(lock, allowed_roles=frozenset({"lan-routes", "minecraft-motd"}))
    world_identity = lock["world"]["identity"]
    common_labels = {
        "io.mc-remote.deployment": deployment_name,
        "io.mc-remote.environment": lock["environment"]["identity"],
        "io.mc-remote.world": world_identity,
        "io.mc-remote.lock": lock["lock_identity"],
    }

    # Bare `:port` addresses avoid Caddy's automatic-HTTPS/ACME path, which would
    # otherwise try (and fail) to reach a public CA from this loopback-only edge.
    # A host-level `tailscale serve` is expected to terminate tailnet TLS and
    # forward to these loopback ports; Stack does not manage Tailscale (out of
    # its execution boundary).
    caddyfile = f"""# Generated by mcrctl compose@14. Do not edit.
:{scratch_port} {{
    reverse_proxy scratch:8080
}}

:{bridge_port} {{
    reverse_proxy bridge:8080
}}
"""
    runtime_config: dict[str, Any] = {
        "bridge_url": f"wss://{hostname}:{bridge_port}",
        "default_sandbox": hostname,
        # scratch-editor's client-side loader (mcremote-runtime-config.js)
        # requires connection_targets as a non-empty array whose sandbox
        # values include default_sandbox, or it throws and silently falls
        # back to the embedded sb.mc-remote.com default. compose@14 has no
        # connection-targets operator input (unlike the vps-server family),
        # so always emit the alpha's own hostname as the sole target.
        "connection_targets": [
            {"id": "alpha", "label": "Alpha", "sandbox": hostname},
        ],
        "connection_enabled": True,
        "release_identity": scratch_artifact["version"],
        "notices": [
            {
                "heading": "McRemote home private alpha",
                "body": (
                    "ここはtag前の最新source commitを追跡する未検証のalpha環境です。"
                    "内容は予告なく変わります。"
                ),
                "link": {
                    "href": "https://github.com/Naohiro2g/mc-remote-stack",
                    "label": "mc-remote-stackを見る",
                },
            },
        ],
    }

    property_values = [
        ("enable-rcon", "false"),
        ("enforce-secure-profile", "true"),
        ("level-name", world_identity),
    ]
    if motd is not None:
        property_values.append(("motd", motd))
    property_values.extend([("online-mode", "true"), ("server-port", "25565")])
    properties = "# Generated by mcrctl compose@14. Do not edit.\n" + "".join(
        f"{key}={value}\n" for key, value in property_values
    )

    compose = {
        "name": deployment_name,
        "services": {
            "caddy": {
                "image": caddy_image,
                "restart": "unless-stopped",
                "cap_drop": ["ALL"],
                "cap_add": ["NET_BIND_SERVICE"],
                "ports": [
                    f"{network['bind_address']}:{scratch_port}:{scratch_port}/tcp",
                    f"{network['bind_address']}:{bridge_port}:{bridge_port}/tcp",
                ],
                "volumes": [
                    {"type": "bind", "source": "./Caddyfile", "target": "/etc/caddy/Caddyfile", "read_only": True},
                    {"type": "volume", "source": "caddy-data", "target": "/data"},
                    {"type": "volume", "source": "caddy-config", "target": "/config"},
                ],
                "networks": ["edge", "app"],
                "labels": common_labels,
            },
            "scratch": {
                "image": scratch_image,
                "restart": "unless-stopped",
                "volumes": [
                    {
                        "type": "bind",
                        "source": "./runtime/scratch.json",
                        "target": "/usr/share/nginx/html/mc-remote-runtime-config.json",
                        "read_only": True,
                    }
                ],
                "networks": ["app"],
                "labels": common_labels,
            },
            "bridge": {
                "image": bridge_image,
                "restart": "unless-stopped",
                "environment": {
                    "BRIDGE_WS_HOST": "0.0.0.0",
                    "BRIDGE_WS_PORT": "8080",
                    "BRIDGE_ORIGIN_ALLOWLIST": f"https://{hostname}:{scratch_port}",
                    "BRIDGE_SANDBOX_ALLOWLIST": hostname,
                    "BRIDGE_DEFAULT_SANDBOX": hostname,
                    "BRIDGE_SANDBOX_PORT": "25575",
                },
                "networks": ["app"],
                "labels": common_labels,
            },
            "minecraft": {
                "image": minecraft_image,
                "restart": "unless-stopped",
                "environment": {
                    "EULA": "TRUE",
                    "TYPE": "PAPER",
                    "VERSION": minecraft_version,
                    "PAPER_CUSTOM_JAR": f"/artifacts/{paper_filename}",
                    "ONLINE_MODE": "true",
                    "ENABLE_RCON": "false",
                    "CREATE_CONSOLE_IN_PIPE": "true",
                    "REMOVE_OLD_MODS": "true",
                    "REMOVE_OLD_MODS_DEPTH": "1",
                    "SKIP_DOWNLOAD_DEFAULTS": "true",
                    "COPY_CONFIG_DEST": "/data",
                    # Seed-once, not force-enforced: an operator's live edit to
                    # server.properties or plugins/McRemote/config.yml (newer
                    # mtime than the rendered template) survives ordinary restarts.
                    # Only an explicit `mcrctl render` + reapply pushes fresh
                    # defaults, and only where they are actually newer. Live
                    # deployed behavior — not this file — is what doctor verifies
                    # (protocol.hello auth-required probe, doctor.py).
                    "SYNC_SKIP_NEWER_IN_DESTINATION": "true",
                    "REPLACE_ENV_DURING_SYNC": "false",
                    "LEVEL": world_identity,
                },
                "ports": _minecraft_port_publications(
                    bind_address=network["bind_address"],
                    java_port=network["java_port"],
                    mcremote_port=network["mcremote_port"],
                ),
                "volumes": [
                    {"type": "volume", "source": "minecraft-data", "target": "/data"},
                    {"type": "bind", "source": "./minecraft", "target": "/config", "read_only": True},
                    {
                        "type": "bind",
                        "source": str(paper_path),
                        "target": f"/artifacts/{paper_filename}",
                        "read_only": True,
                    },
                    {
                        "type": "bind",
                        "source": str(plugin_path),
                        "target": f"/plugins/{plugin_filename}",
                        "read_only": True,
                    },
                ],
                "networks": {
                    "app": {"aliases": [hostname]},
                    "egress": {"gw_priority": 1},
                },
                "labels": {
                    **common_labels,
                    "io.mc-remote.paper-sha256": paper_sha256,
                    "io.mc-remote.plugin-sha256": plugin_sha256,
                },
            },
        },
        "networks": {
            "edge": {"internal": False, "enable_ipv6": False},
            "app": {"internal": True, "enable_ipv6": False},
            # Minecraft still needs internet egress (paperclip downloads the
            # vanilla jar from Mojang at first boot) even though "app" is
            # internal-only; matches _compose_v3's fix for the same gap.
            "egress": {"internal": False, "enable_ipv6": False},
        },
        "volumes": {
            role: {"name": identity, "external": True}
            for role, identity in volume_assignments.items()
        },
    }
    files_to_render = {
        "Caddyfile": caddyfile,
        "runtime/scratch.json": json.dumps(runtime_config, ensure_ascii=False, indent=2)
        + "\n",
        "minecraft/server.properties": properties,
        "minecraft/plugins/McRemote/config.yml": _mcremote_b2_config(
            adapter="compose@14",
            minecraft_version=minecraft_version,
        ),
    }
    return compose, files_to_render


def _write_synced(path: Path, content: bytes, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as stream:
        os.fchmod(stream.fileno(), mode)
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _stage_auth_enforced_compose(
    lock: dict[str, Any],
    staging: Path,
    *,
    revision: str,
    renderer: Callable[[dict[str, Any]], tuple[dict[str, Any], dict[str, str]]],
) -> tuple[str, ...]:
    compose, rendered_files = renderer(lock)
    _write_synced(
        staging / "compose.yaml",
        yaml.safe_dump(compose, sort_keys=False, allow_unicode=True).encode("utf-8"),
    )
    for relative, content in rendered_files.items():
        _write_synced(staging / PurePosixPath(relative), content.encode("utf-8"), mode=rendered_file_mode(relative))
    rendered_paths = ("compose.yaml", *rendered_files)
    manifest = {
        "schema_version": 1,
        "adapter": "compose",
        "adapter_revision": revision,
        "lock_identity": lock["lock_identity"],
        "render_plan_sha256": lock["render_plan"]["semantic_sha256"],
        "files": [
            {
                "path": relative,
                "sha256": _sha256_file(staging / PurePosixPath(relative)),
            }
            for relative in rendered_paths
        ],
    }
    _write_synced(
        staging / "render-manifest.json",
        (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )
    directories = {
        staging,
        staging / "minecraft",
        staging / "minecraft" / "plugins",
        staging / "minecraft" / "plugins" / "McRemote",
    }
    if "runtime/scratch.json" in rendered_files:
        directories.add(staging / "runtime")
    for directory in sorted(directories, key=lambda path: len(path.parts), reverse=True):
        _fsync_directory(directory)
    return rendered_paths


def _write_wirescope_bundle(
    staging: Path,
    *,
    prefix: str,
    assets: list[tuple[str, bytes]],
    manifest_source: bytes,
) -> list[str]:
    paths: list[str] = []
    for relative, content in assets:
        output_path = f"{prefix}/{relative}"
        _write_synced(staging / PurePosixPath(output_path), content, mode=0o644)
        paths.append(output_path)
    detached_path = f"{prefix}/wirescope-app.manifest.json"
    _write_synced(staging / detached_path, manifest_source, mode=0o644)
    paths.append(detached_path)
    return paths


def _stage_compose_public(
    lock: dict[str, Any], staging: Path, *, data_root: Traversable | None = None
) -> tuple[str, ...]:
    compose, rendered_files = _compose_public(lock, data_root=data_root)
    assets, manifest_source = _verified_wirescope_assets(lock)
    _write_synced(
        staging / "compose.yaml",
        yaml.safe_dump(compose, sort_keys=False, allow_unicode=True).encode("utf-8"),
    )
    for relative, content in rendered_files.items():
        _write_synced(staging / PurePosixPath(relative), content.encode("utf-8"), mode=rendered_file_mode(relative))
    wirescope_paths = _write_wirescope_bundle(
        staging, prefix="wirescope", assets=assets, manifest_source=manifest_source
    )
    lts_web = locked_lts_web(lock) if lock["render_plan"]["adapter_revision"] in DUAL_LINE_REVISIONS else None
    if lts_web is not None:
        lts_assets, lts_manifest_source = _verified_wirescope_assets(lock, bundle=lts_web["bundle"])
        wirescope_paths.extend(
            _write_wirescope_bundle(
                staging, prefix="wirescope-lts", assets=lts_assets, manifest_source=lts_manifest_source
            )
        )
    bevy_paths: list[str] = []
    if lock["render_plan"]["adapter_revision"] in BEVY_WEB_REVISIONS:
        bevy_web = locked_bevy_web(lock)
        if bevy_web is not None:
            bevy_assets, bevy_manifest_source, _ = _verified_bevy_web_assets(lock, bevy_web)
            bevy_paths = _write_bevy_web_bundle(
                staging,
                assets=bevy_assets,
                manifest_filename=bevy_web["manifest_filename"],
                manifest_source=bevy_manifest_source,
            )
    rendered_paths = ("compose.yaml", *rendered_files, *wirescope_paths, *bevy_paths)
    manifest = {
        "schema_version": 1,
        "adapter": "compose",
        "adapter_revision": lock["render_plan"]["adapter_revision"],
        "lock_identity": lock["lock_identity"],
        "render_plan_sha256": lock["render_plan"]["semantic_sha256"],
        "files": [
            {
                "path": relative,
                "sha256": _sha256_file(staging / PurePosixPath(relative)),
            }
            for relative in rendered_paths
        ],
    }
    _write_synced(
        staging / "render-manifest.json",
        (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
    )
    directories = {staging}
    directories.update(path.parent for path in staging.rglob("*") if path.is_file())
    for directory in sorted(directories, key=lambda path: len(path.parts), reverse=True):
        _fsync_directory(directory)
    return rendered_paths


def _stage_compose_v14(lock: dict[str, Any], staging: Path) -> tuple[str, ...]:
    return _stage_auth_enforced_compose(
        lock,
        staging,
        revision="14",
        renderer=_compose_v14,
    )


def _stage_current(
    lock: dict[str, Any], staging: Path, *, data_root: Traversable | None = None
) -> tuple[str, ...]:
    revision = lock["render_plan"]["adapter_revision"]
    if revision in PUBLIC_RENDERER_REVISIONS:
        rendered_paths = _stage_compose_public(lock, staging, data_root=data_root)
    elif revision == "14":
        rendered_paths = _stage_compose_v14(lock, staging)
    else:
        _render_fail(
            "unsupported_adapter",
            "render_plan.adapter_revision",
            f"compose@{revision} is not a supported renderer revision",
        )
    set_render_modes(staging)
    return rendered_paths


def _output_files(root: Path) -> set[str]:
    paths: set[str] = set()
    for path in root.rglob("*"):
        if path.is_symlink():
            _render_fail("render_output_unmanaged", path, "symlinks are forbidden in managed render output")
        if path.is_file():
            paths.add(path.relative_to(root).as_posix())
    return paths


def _load_managed_manifest(output: Path) -> dict[str, Any] | None:
    if not output.exists():
        return None
    if output.is_symlink() or not output.is_dir():
        _render_fail("render_output_unmanaged", output, "render output must be a real directory")
    actual_files = _output_files(output)
    if not actual_files:
        return None
    manifest_path = output / "render-manifest.json"
    if "render-manifest.json" not in actual_files:
        _render_fail(
            "render_output_unmanaged",
            output,
            "non-empty render output lacks render-manifest.json",
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        _render_fail("render_output_tampered", manifest_path, str(exc))
    if (
        not isinstance(manifest, dict)
        or set(manifest)
        != {
            "schema_version",
            "adapter",
            "adapter_revision",
            "lock_identity",
            "render_plan_sha256",
            "files",
        }
        or manifest.get("schema_version") != 1
        or manifest.get("adapter") != "compose"
        or manifest.get("adapter_revision")
        not in SUPPORTED_RENDERER_REVISIONS
        or not isinstance(manifest.get("files"), list)
    ):
        _render_fail("render_output_tampered", manifest_path, "managed render manifest shape is invalid")

    expected_files = {"render-manifest.json"}
    for index, entry in enumerate(manifest["files"]):
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
            _render_fail(
                "render_output_tampered",
                manifest_path,
                f"files[{index}] must contain only path and sha256",
            )
        relative = entry["path"]
        expected_sha256 = entry["sha256"]
        if not isinstance(relative, str) or not isinstance(expected_sha256, str):
            _render_fail("render_output_tampered", manifest_path, f"files[{index}] types are invalid")
        relative_path = PurePosixPath(relative)
        if relative_path.is_absolute() or ".." in relative_path.parts or relative in expected_files:
            _render_fail("render_output_tampered", manifest_path, f"files[{index}] path is invalid")
        path = output / relative_path
        if not path.is_file() or _sha256_file(path) != expected_sha256:
            _render_fail("render_output_tampered", path, "managed file does not match its manifest digest")
        expected_files.add(relative)
    if actual_files != expected_files:
        _render_fail(
            "render_output_unmanaged",
            output,
            "render output contains files not owned by its manifest",
        )
    return manifest


def _trees_equal(left: Path, right: Path) -> bool:
    left_files = _output_files(left)
    right_files = _output_files(right)
    return left_files == right_files and all(
        (left / PurePosixPath(relative)).read_bytes()
        == (right / PurePosixPath(relative)).read_bytes()
        for relative in left_files
    )


def _validate_output_boundary(project_root: Path, output: Path, artifact_store: Path) -> None:
    if output == project_root or project_root.is_relative_to(output):
        _render_fail(
            "render_output_unsafe",
            output,
            "render output must not be the project root or one of its ancestors",
        )
    if output == artifact_store or output.is_relative_to(artifact_store) or artifact_store.is_relative_to(output):
        _render_fail(
            "render_output_unsafe",
            output,
            "render output and artifact store must not overlap",
        )


def _publish_staging(staging: Path, output: Path, *, managed: bool) -> str:
    if managed and _trees_equal(staging, output):
        if render_modes_equal(staging, output):
            return "unchanged"
        # A permission-only repair must not turn an unchanged seed into a
        # newer input for Minecraft's SYNC_SKIP_NEWER_IN_DESTINATION sync.
        for relative in _output_files(staging):
            previous_stat = (output / relative).stat()
            target = staging / relative
            os.utime(target, ns=(previous_stat.st_atime_ns, previous_stat.st_mtime_ns))
            descriptor = os.open(target, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    output.parent.mkdir(parents=True, exist_ok=True)
    if not managed:
        os.replace(staging, output)
        _fsync_directory(output.parent)
        return "created"

    backup_root = Path(
        tempfile.mkdtemp(
            prefix=f".{output.name}.",
            suffix=".backup",
            dir=output.parent,
        )
    )
    backup = backup_root / "previous"
    os.replace(output, backup)
    try:
        os.replace(staging, output)
    except OSError as publish_error:
        try:
            os.replace(backup, output)
        except OSError as rollback_error:
            _render_fail(
                "render_rollback_failed",
                output,
                f"publish failed ({publish_error}); rollback also failed ({rollback_error})",
            )
        shutil.rmtree(backup_root)
        raise
    _fsync_directory(output.parent)
    shutil.rmtree(backup_root)
    return "replaced"


def _load_current_toml_render_lock(
    project_root: Path,
    *,
    data_root: Traversable,
    allow_historical_lock: bool = False,
) -> dict[str, Any]:
    project_root = project_root.resolve()
    loaded_order = load_order(project_root)
    if allow_historical_lock:
        lock = load_lock(project_root, data_root=data_root)
        if lock["input"]["order"]["semantic_sha256"] != semantic_sha256(
            loaded_order.order
        ):
            _render_fail(
                "stale_lock",
                loaded_order.paths.lock,
                "historical migration source order changed after its lock was resolved",
            )
    else:
        inspection = inspect_lock(project_root, data_root=data_root)
        if inspection.status == "missing":
            _render_fail(
                "lock_missing",
                loaded_order.paths.lock,
                "resolve the project before render",
            )
        if inspection.status == "stale":
            _render_fail(
                "stale_lock",
                loaded_order.paths.lock,
                "order or exact bundled input changed; run mcrctl resolve explicitly",
            )
        lock = load_lock(project_root, data_root=data_root)
    adapter = lock["render_plan"]["adapter"]
    adapter_revision = lock["render_plan"]["adapter_revision"]
    if adapter != "compose" or adapter_revision not in SUPPORTED_RENDERER_REVISIONS:
        _render_fail(
            "unsupported_renderer",
            "render_plan",
            f"unsupported renderer: {adapter}@{adapter_revision}",
        )
    return lock


def verify_toml_render_output(
    project_root: Path,
    output: Path,
    *,
    data_root: Traversable,
    allow_historical_lock: bool = False,
) -> TomlRenderVerification:
    """Verify exact managed output, optionally from an unchanged historical order."""

    project_root = project_root.resolve()
    lock = _load_current_toml_render_lock(
        project_root,
        data_root=data_root,
        allow_historical_lock=allow_historical_lock,
    )
    output = output.absolute()
    if output.is_symlink():
        _render_fail("render_output_unmanaged", output, "render output must not be a symlink")
    artifact_store = Path(lock["runtime"]["artifact_store"]).resolve()
    _validate_output_boundary(project_root, output.resolve(strict=False), artifact_store)
    manifest = _load_managed_manifest(output)
    if manifest is None:
        _render_fail(
            "render_output_missing",
            output,
            "apply requires an existing managed render; run mcrctl render explicitly",
        )
    if (
        manifest["adapter"] != lock["render_plan"]["adapter"]
        or manifest["adapter_revision"] != lock["render_plan"]["adapter_revision"]
        or
        manifest["lock_identity"] != lock["lock_identity"]
        or manifest["render_plan_sha256"] != lock["render_plan"]["semantic_sha256"]
    ):
        _render_fail(
            "render_output_not_current",
            output / "render-manifest.json",
            "managed render does not identify the current lock and render plan",
        )

    with tempfile.TemporaryDirectory(prefix="mc-remote-render-verify.") as temporary:
        expected = Path(temporary)
        _stage_current(lock, expected, data_root=data_root)
        if not _trees_equal(expected, output):
            _render_fail(
                "render_output_not_current",
                output,
                "managed files are self-consistent but not the canonical current render",
            )
    return TomlRenderVerification(lock=lock, output=output, manifest=manifest)


def render_toml_project(
    project_root: Path,
    output: Path,
    *,
    data_root: Traversable,
) -> TomlRenderResult:
    """Render a current TOML lock through Compose without touching a live runtime."""

    project_root = project_root.resolve()
    lock = _load_current_toml_render_lock(project_root, data_root=data_root)
    adapter = lock["render_plan"]["adapter"]
    adapter_revision = lock["render_plan"]["adapter_revision"]
    output = output.absolute()
    if output.is_symlink():
        _render_fail("render_output_unmanaged", output, "render output must not be a symlink")
    artifact_store = Path(lock["runtime"]["artifact_store"]).resolve()
    _validate_output_boundary(project_root, output.resolve(strict=False), artifact_store)
    managed = _load_managed_manifest(output) is not None
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(
            prefix=f".{output.name}.",
            suffix=".render",
            dir=output.parent,
        )
    )
    try:
        rendered_paths = _stage_current(lock, staging, data_root=data_root)
        status = _publish_staging(staging, output, managed=managed)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return TomlRenderResult(
        status=status,
        adapter=adapter,
        adapter_revision=adapter_revision,
        lock_identity=lock["lock_identity"],
        output=output,
        paths=tuple(output / PurePosixPath(relative) for relative in rendered_paths)
        + (output / "render-manifest.json",),
    )
