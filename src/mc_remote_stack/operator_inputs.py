"""Typed, non-secret operator-owned input adapters."""

from __future__ import annotations

import re
import tomllib
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .preset_registry import EXACT_REF, semantic_sha256
from .toml_project import LoadedOrder

MINECRAFT_MOTD_ADAPTER = "minecraft-motd@1"
MINECRAFT_MOTD_PATH = "operator/minecraft-motd/server.properties"
PUBLIC_ROUTES_V2_ADAPTER = "public-routes@2"
PUBLIC_ROUTES_V3_ADAPTER = "public-routes@3"
PUBLIC_ROUTES_PATH = "operator/public-routes/routes.toml"
MINECRAFT_SERVER_ADAPTER = "minecraft-server@1"
MINECRAFT_SERVER_PATH = "operator/minecraft-server/server.toml"
CONNECTION_TARGETS_V3_ADAPTER = "connection-targets@3"
CONNECTION_TARGETS_V4_ADAPTER = "connection-targets@4"
CONNECTION_TARGETS_V5_ADAPTER = "connection-targets@5"
CONNECTION_TARGETS_PATH = "operator/connection-targets/targets.toml"
MINECRAFT_PLUGINS_ADAPTER = "minecraft-plugins@1"
MINECRAFT_PLUGINS_PATH = "operator/minecraft-plugins/plugins.toml"
HOMEPAGE_STATIC_ADAPTER = "homepage-static@1"
HOMEPAGE_STATIC_PATH = "operator/homepage-static/homepage.toml"
MINECRAFT_BACKUP_ADAPTER = "minecraft-backup@1"
MINECRAFT_BACKUP_PATH = "operator/minecraft-backup/backup.toml"
LAN_ROUTES_ADAPTER = "lan-routes@1"
LAN_ROUTES_PATH = "operator/lan-routes/routes.toml"
UNITY_SANDBOXES_ADAPTER = "unity-sandboxes@1"
UNITY_SANDBOXES_V2_ADAPTER = "unity-sandboxes@2"
UNITY_SANDBOXES_V3_ADAPTER = "unity-sandboxes@3"
UNITY_SANDBOXES_PATH = "operator/unity-sandboxes/sandboxes.toml"
LTS_WEB_ADAPTER = "lts-web@1"
LTS_WEB_PATH = "operator/lts-web/lts.toml"
BEVY_WEB_ADAPTER = "bevy-web@1"
BEVY_WEB_PATH = "operator/bevy-web/bevy.toml"
HOMEPAGE_REDIRECTS_ADAPTER = "homepage-redirects@1"
HOMEPAGE_REDIRECTS_PATH = "operator/homepage-redirects/redirects.toml"
RESERVED_PUBLIC_PORTS = frozenset({80, 443, 19132})
MAX_MOTD_SOURCE_BYTES = 4096
MAX_MOTD_CHARACTERS = 256
MAX_CONNECTION_TARGETS = 32
MAX_SCRATCH_NOTICES = 16
MAX_NOTICE_BODY_CHARACTERS = 512
MAX_NOTICE_HREF_CHARACTERS = 2048
MAX_MINECRAFT_PLUGINS = 64
MAX_UNITY_SANDBOXES = 8
MAX_BEVY_WEB_ROUTES = 8
MAX_HOMEPAGE_REDIRECTS = 32
MAX_HOMEPAGE_REDIRECT_PATH_CHARACTERS = 256
MAX_HOMEPAGE_REDIRECT_TARGET_CHARACTERS = MAX_NOTICE_HREF_CHARACTERS
MAX_LABEL_CHARACTERS = 64
SHA256 = re.compile(r"^[0-9a-f]{64}$")
PLUGIN_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,126}\.jar$")
BEVY_ARCHIVE_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,126}\.zip$")
BEVY_MANIFEST_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,126}\.json$")
HOMEPAGE_REDIRECT_PATH = re.compile(r"^/(?:[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*)$")
SUPPORTED_ADAPTERS = frozenset(
    {
        MINECRAFT_MOTD_ADAPTER,
        MINECRAFT_SERVER_ADAPTER,
        PUBLIC_ROUTES_V2_ADAPTER,
        PUBLIC_ROUTES_V3_ADAPTER,
        CONNECTION_TARGETS_V3_ADAPTER,
        CONNECTION_TARGETS_V4_ADAPTER,
        CONNECTION_TARGETS_V5_ADAPTER,
        MINECRAFT_PLUGINS_ADAPTER,
        HOMEPAGE_STATIC_ADAPTER,
        MINECRAFT_BACKUP_ADAPTER,
        LAN_ROUTES_ADAPTER,
        UNITY_SANDBOXES_ADAPTER,
        UNITY_SANDBOXES_V2_ADAPTER,
        UNITY_SANDBOXES_V3_ADAPTER,
        LTS_WEB_ADAPTER,
        BEVY_WEB_ADAPTER,
        HOMEPAGE_REDIRECTS_ADAPTER,
    }
)
PUBLIC_ROUTE_KEYS = frozenset(
    {"homepage", "homepage_aliases", "scratch", "bridge", "minecraft"}
)
PUBLIC_ROUTE_V2_KEYS = PUBLIC_ROUTE_KEYS | {"wirescope"}
# public-routes@3 adds more Scratch/WireScope name pairs served by the same set.
PUBLIC_ROUTE_V3_KEYS = PUBLIC_ROUTE_V2_KEYS | {"web_pairs"}
WEB_PAIR_KEYS = frozenset({"scratch", "wirescope"})
MAX_WEB_PAIRS = 4
CONNECTION_TARGET_KEYS = frozenset({"id", "label", "sandbox"})
LAN_ROUTES_KEYS = frozenset({"hostname", "scratch_port", "bridge_port"})
UNITY_SANDBOX_REQUIRED_KEYS = frozenset({"id", "hostname", "image"})
UNITY_SANDBOX_OPTIONAL_KEYS = frozenset({"aliases"})
UNITY_SANDBOX_V2_OPTIONAL_KEYS = UNITY_SANDBOX_OPTIONAL_KEYS | {"tcp_port"}
UNITY_SANDBOX_V3_OPTIONAL_KEYS = UNITY_SANDBOX_V2_OPTIONAL_KEYS | {"redirect_aliases"}
UNITY_SANDBOX_KEYS = UNITY_SANDBOX_REQUIRED_KEYS | UNITY_SANDBOX_OPTIONAL_KEYS
UNITY_SANDBOX_V2_KEYS = UNITY_SANDBOX_REQUIRED_KEYS | UNITY_SANDBOX_V2_OPTIONAL_KEYS
UNITY_SANDBOX_V3_KEYS = UNITY_SANDBOX_REQUIRED_KEYS | UNITY_SANDBOX_V3_OPTIONAL_KEYS
MAX_UNITY_SANDBOX_ALIASES = 8
UNITY_SANDBOX_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,46}$")
OCI_PINNED_IMAGE = re.compile(
    r"^[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?@sha256:[0-9a-f]{64}$"
)
CONNECTION_TARGET_V2_KEYS = frozenset(
    {
        "targets",
        "notice_heading",
        "notice_body",
        "notice_href",
        "notice_label",
    }
)
CONNECTION_TARGET_V3_KEYS = frozenset({"targets", "notices"})
CONNECTION_TARGET_V4_KEYS = CONNECTION_TARGET_V3_KEYS | {"selections"}
CONNECTION_TARGET_V5_REQUIRED_KEYS = frozenset({"id", "label"})
CONNECTION_TARGET_V5_ALLOWED_KEYS = CONNECTION_TARGET_V5_REQUIRED_KEYS | {
    "host",
    "sandbox",
    "port",
    "external",
}
CONNECTION_SELECTION_KEYS = frozenset({"scratch", "target_ids", "default_target"})
LTS_WEB_KEYS = frozenset(
    {"preset", "scratch", "bridge", "wirescope", "target_ids", "default_target"}
)
BEVY_WEB_KEYS = frozenset(
    {
        "archive_filename",
        "archive_origin",
        "archive_sha256",
        "manifest_filename",
        "manifest_origin",
        "manifest_sha256",
        "routes",
    }
)
BEVY_WEB_ROUTE_KEYS = frozenset({"hostname", "sandbox_id"})
HOMEPAGE_REDIRECT_KEYS = frozenset({"path", "target", "status"})
HOMEPAGE_REDIRECT_STATUSES = frozenset({301, 302, 307, 308})
CONNECTION_TARGET_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
DNS_NAME = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)
MINECRAFT_SERVER_KEYS = frozenset(
    {
        "allow_flight",
        "difficulty",
        "enable_query",
        "enable_status",
        "force_gamemode",
        "gamemode",
        "hardcore",
        "log_ips",
        "management_server_enabled",
        "max_players",
        "max_tick_time",
        "max_world_size",
        "motd",
        "network_compression_threshold",
        "simulation_distance",
        "spawn_protection",
        "view_distance",
        "white_list",
    }
)


class OperatorInputError(ValueError):
    """Stable, fail-closed diagnostic for typed operator-owned inputs."""

    def __init__(self, reason: str, path: Path | str, message: str) -> None:
        self.reason = reason
        self.path = path
        super().__init__(f"{reason}: {path}: {message}")


def _fail(reason: str, path: Path | str, message: str) -> None:
    raise OperatorInputError(reason, path, message)


def _read_source(path: Path) -> bytes:
    try:
        source = path.read_bytes()
    except OSError as exc:
        _fail("operator_input_read_failed", path, str(exc))
    if len(source) > MAX_MOTD_SOURCE_BYTES:
        _fail(
            "operator_input_too_large",
            path,
            f"operator input exceeds the {MAX_MOTD_SOURCE_BYTES}-byte adapter limit",
        )
    return source


def _parse_minecraft_motd(path: Path, source: bytes) -> dict[str, str]:
    if source.startswith(b"\xef\xbb\xbf"):
        _fail("operator_input_encoding_invalid", path, "UTF-8 BOM is forbidden")
    try:
        text = source.decode("utf-8")
    except UnicodeDecodeError as exc:
        _fail("operator_input_encoding_invalid", path, str(exc))

    motd: str | None = None
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith(("#", "!")):
            continue
        if "\\" in line:
            _fail(
                "operator_input_parse_failed",
                path,
                f"line {line_number}: escapes and continuations are outside minecraft-motd@1",
            )
        if "=" not in line:
            _fail(
                "operator_input_parse_failed",
                path,
                f"line {line_number}: expected exact motd=<public-text> syntax",
            )
        key, value = (part.strip() for part in line.split("=", 1))
        if key != "motd":
            _fail(
                "operator_input_parse_failed",
                path,
                f"line {line_number}: minecraft-motd@1 accepts only the motd key",
            )
        if motd is not None:
            _fail("operator_input_parse_failed", path, "motd must be assigned exactly once")
        if not value or len(value) > MAX_MOTD_CHARACTERS:
            _fail(
                "operator_input_parse_failed",
                path,
                f"motd must contain 1 through {MAX_MOTD_CHARACTERS} characters",
            )
        if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
            _fail("operator_input_parse_failed", path, "motd must not contain control characters")
        lowered = value.casefold()
        if "secret://" in lowered or "${" in value:
            _fail(
                "operator_input_secret_forbidden",
                path,
                "minecraft-motd@1 is a public display field and has no secret injection point",
            )
        motd = value
    if motd is None:
        _fail("operator_input_parse_failed", path, "motd must be assigned exactly once")
    return {"motd": motd}


def _public_dns_name(path: Path, key: str, value: object) -> str:
    if not isinstance(value, str):
        _fail("operator_input_parse_failed", path, f"{key} must be one DNS hostname")
    if "secret://" in value.casefold() or "${" in value:
        _fail(
            "operator_input_secret_forbidden",
            path,
            f"{key} is a public route and has no secret injection point",
        )
    try:
        ip_address(value)
    except ValueError:
        pass
    else:
        _fail("operator_input_parse_failed", path, f"{key} must not be an IP literal")
    if value != value.casefold() or not DNS_NAME.fullmatch(value):
        _fail(
            "operator_input_parse_failed",
            path,
            f"{key} must be a lowercase absolute DNS hostname without a trailing dot",
        )
    return value


def _parse_public_routes_for_keys(
    path: Path,
    source: bytes,
    *,
    adapter: str,
    required_keys: frozenset[str],
) -> dict[str, Any]:
    if source.startswith(b"\xef\xbb\xbf"):
        _fail("operator_input_encoding_invalid", path, "UTF-8 BOM is forbidden")
    try:
        value = tomllib.loads(source.decode("utf-8"))
    except UnicodeDecodeError as exc:
        _fail("operator_input_encoding_invalid", path, str(exc))
    except tomllib.TOMLDecodeError as exc:
        _fail("operator_input_parse_failed", path, str(exc))
    if set(value) != required_keys:
        missing = sorted(required_keys - set(value))
        extra = sorted(set(value) - required_keys)
        details = []
        if missing:
            details.append(f"missing: {', '.join(missing)}")
        if extra:
            details.append(f"unknown: {', '.join(extra)}")
        _fail(
            "operator_input_parse_failed",
            path,
            f"{adapter} requires the exact public route keys ({'; '.join(details)})",
        )

    aliases = value["homepage_aliases"]
    if not isinstance(aliases, list) or len(aliases) > 8:
        _fail(
            "operator_input_parse_failed",
            path,
            "homepage_aliases must be an array containing at most 8 DNS hostnames",
        )
    semantic: dict[str, Any] = {
        key: _public_dns_name(path, key, value[key])
        for key in sorted(required_keys - {"homepage_aliases", "web_pairs"})
    }
    semantic["homepage_aliases"] = sorted(
        _public_dns_name(path, f"homepage_aliases[{index}]", alias)
        for index, alias in enumerate(aliases)
    )
    all_names = [
        semantic["homepage"],
        *semantic["homepage_aliases"],
        *(
            semantic[key]
            for key in sorted(required_keys - {"homepage", "homepage_aliases", "web_pairs"})
        ),
    ]
    if "web_pairs" in required_keys:
        semantic["web_pairs"] = _web_pairs(path, value["web_pairs"])
        all_names.extend(
            name for pair in semantic["web_pairs"] for name in (pair["scratch"], pair["wirescope"])
        )
    if len(set(all_names)) != len(all_names):
        _fail(
            "operator_input_parse_failed",
            path,
            "public route hostnames must be unique across all roles",
        )
    return semantic


def _web_pairs(path: Path, value: object) -> list[dict[str, str]]:
    if not isinstance(value, list) or len(value) > MAX_WEB_PAIRS:
        _fail(
            "operator_input_parse_failed",
            path,
            f"web_pairs must be an array containing at most {MAX_WEB_PAIRS} tables",
        )
    pairs = []
    for index, pair in enumerate(value):
        if not isinstance(pair, dict) or set(pair) != WEB_PAIR_KEYS:
            _fail(
                "operator_input_parse_failed",
                path,
                f"web_pairs[{index}] requires exactly the scratch and wirescope keys",
            )
        pairs.append(
            {
                key: _public_dns_name(path, f"web_pairs[{index}].{key}", pair[key])
                for key in sorted(WEB_PAIR_KEYS)
            }
        )
    return sorted(pairs, key=lambda pair: pair["scratch"])


def _parse_public_routes_v2(path: Path, source: bytes) -> dict[str, Any]:
    return _parse_public_routes_for_keys(
        path,
        source,
        adapter=PUBLIC_ROUTES_V2_ADAPTER,
        required_keys=PUBLIC_ROUTE_V2_KEYS,
    )


def _parse_public_routes_v3(path: Path, source: bytes) -> dict[str, Any]:
    return _parse_public_routes_for_keys(
        path,
        source,
        adapter=PUBLIC_ROUTES_V3_ADAPTER,
        required_keys=PUBLIC_ROUTE_V3_KEYS,
    )


def _parse_minecraft_server(path: Path, source: bytes) -> dict[str, Any]:
    if source.startswith(b"\xef\xbb\xbf"):
        _fail("operator_input_encoding_invalid", path, "UTF-8 BOM is forbidden")
    try:
        value = tomllib.loads(source.decode("utf-8"))
    except UnicodeDecodeError as exc:
        _fail("operator_input_encoding_invalid", path, str(exc))
    except tomllib.TOMLDecodeError as exc:
        _fail("operator_input_parse_failed", path, str(exc))
    if set(value) != MINECRAFT_SERVER_KEYS:
        missing = sorted(MINECRAFT_SERVER_KEYS - set(value))
        extra = sorted(set(value) - MINECRAFT_SERVER_KEYS)
        details = []
        if missing:
            details.append(f"missing: {', '.join(missing)}")
        if extra:
            details.append(f"unknown: {', '.join(extra)}")
        _fail(
            "operator_input_parse_failed",
            path,
            f"minecraft-server@1 requires the exact keys ({'; '.join(details)})",
        )

    boolean_keys = {
        "allow_flight",
        "enable_query",
        "enable_status",
        "force_gamemode",
        "hardcore",
        "log_ips",
        "management_server_enabled",
        "white_list",
    }
    if any(not isinstance(value[key], bool) for key in boolean_keys):
        _fail(
            "operator_input_parse_failed",
            path,
            "Minecraft boolean fields must use TOML true or false",
        )
    if value["enable_query"] or value["management_server_enabled"]:
        _fail(
            "operator_input_parse_failed",
            path,
            "query and management server must remain disabled in minecraft-server@1",
        )
    if value["difficulty"] not in {"peaceful", "easy", "normal", "hard"}:
        _fail("operator_input_parse_failed", path, "difficulty is invalid")
    if value["gamemode"] not in {"survival", "creative", "adventure", "spectator"}:
        _fail("operator_input_parse_failed", path, "gamemode is invalid")

    integer_ranges = {
        "max_players": (1, 1000),
        "max_world_size": (1, 29_999_984),
        "network_compression_threshold": (-1, 1024),
        "simulation_distance": (3, 32),
        "spawn_protection": (0, 4096),
        "view_distance": (3, 32),
    }
    for key, (minimum, maximum) in integer_ranges.items():
        number = value[key]
        if isinstance(number, bool) or not isinstance(number, int):
            _fail("operator_input_parse_failed", path, f"{key} must be an integer")
        if number < minimum or number > maximum:
            _fail(
                "operator_input_parse_failed",
                path,
                f"{key} must be between {minimum} and {maximum}",
            )
    max_tick_time = value["max_tick_time"]
    if (
        isinstance(max_tick_time, bool)
        or not isinstance(max_tick_time, int)
        or (max_tick_time != -1 and max_tick_time < 1)
    ):
        _fail(
            "operator_input_parse_failed",
            path,
            "max_tick_time must be -1 or a positive integer",
        )
    motd = value["motd"]
    if (
        not isinstance(motd, str)
        or not motd
        or len(motd) > MAX_MOTD_CHARACTERS
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in motd)
    ):
        _fail(
            "operator_input_parse_failed",
            path,
            f"motd must contain 1 through {MAX_MOTD_CHARACTERS} safe characters",
        )
    if "secret://" in motd.casefold() or "${" in motd:
        _fail(
            "operator_input_secret_forbidden",
            path,
            "minecraft-server@1 contains only public non-secret settings",
        )
    return {key: value[key] for key in sorted(MINECRAFT_SERVER_KEYS)}


def _connection_target_id(path: Path, index: int, value: object) -> str:
    if not isinstance(value, str) or not CONNECTION_TARGET_ID.fullmatch(value):
        _fail(
            "operator_input_parse_failed",
            path,
            f"targets[{index}].id must be a lowercase token",
        )
    return value


def _connection_target_label(path: Path, index: int, value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_LABEL_CHARACTERS:
        _fail(
            "operator_input_parse_failed",
            path,
            f"targets[{index}].label must contain 1 through {MAX_LABEL_CHARACTERS} characters",
        )
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        _fail(
            "operator_input_parse_failed",
            path,
            f"targets[{index}].label must not contain control characters",
        )
    if "secret://" in value.casefold() or "${" in value:
        _fail(
            "operator_input_secret_forbidden",
            path,
            "connection-targets is a public display field and has no secret injection point",
        )
    return value


def _connection_targets_document(path: Path, source: bytes) -> dict[str, Any]:
    if source.startswith(b"\xef\xbb\xbf"):
        _fail("operator_input_encoding_invalid", path, "UTF-8 BOM is forbidden")
    try:
        value = tomllib.loads(source.decode("utf-8"))
    except UnicodeDecodeError as exc:
        _fail("operator_input_encoding_invalid", path, str(exc))
    except tomllib.TOMLDecodeError as exc:
        _fail("operator_input_parse_failed", path, str(exc))
    return value


def _connection_targets_semantic(path: Path, targets: object) -> list[dict[str, str]]:
    if not isinstance(targets, list) or not targets or len(targets) > MAX_CONNECTION_TARGETS:
        _fail(
            "operator_input_parse_failed",
            path,
            f"targets must be an array containing 1 through {MAX_CONNECTION_TARGETS} entries",
        )

    semantic_targets: list[dict[str, str]] = []
    for index, entry in enumerate(targets):
        if not isinstance(entry, dict) or set(entry) != CONNECTION_TARGET_KEYS:
            _fail(
                "operator_input_parse_failed",
                path,
                f"targets[{index}] must contain exactly id, label, and sandbox",
            )
        semantic_targets.append(
            {
                "id": _connection_target_id(path, index, entry["id"]),
                "label": _connection_target_label(path, index, entry["label"]),
                "sandbox": _public_dns_name(path, f"targets[{index}].sandbox", entry["sandbox"]),
            }
        )

    ids = [target["id"] for target in semantic_targets]
    if len(set(ids)) != len(ids):
        _fail("operator_input_parse_failed", path, "connection target id values must be unique")
    sandboxes = [target["sandbox"] for target in semantic_targets]
    if len(set(sandboxes)) != len(sandboxes):
        _fail(
            "operator_input_parse_failed",
            path,
            "connection target sandbox hostnames must be unique",
        )
    return semantic_targets


def _notice_text(
    path: Path,
    key: str,
    value: object,
    *,
    maximum: int,
) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or value != value.strip()
        or len(value) > maximum
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
    ):
        _fail(
            "operator_input_parse_failed",
            path,
            f"{key} must contain 1 through {maximum} safe characters without outer whitespace",
        )
    if "secret://" in value.casefold() or "${" in value:
        _fail(
            "operator_input_secret_forbidden",
            path,
            "Scratch notice fields are public and have no secret injection point",
        )
    return value


def _notice_href(path: Path, value: object, *, key: str = "notice_href") -> str:
    href = _notice_text(
        path,
        key,
        value,
        maximum=MAX_NOTICE_HREF_CHARACTERS,
    )
    parsed = urlsplit(href)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        _fail(
            "operator_input_parse_failed",
            path,
            f"{key} must be one absolute HTTPS URL without credentials",
        )
    return href


def _parse_connection_targets_v3(path: Path, source: bytes) -> dict[str, Any]:
    value = _connection_targets_document(path, source)
    return _connection_targets_v3_semantic(path, value)


def _connection_notices_semantic(path: Path, notices: object) -> list[dict[str, Any]]:
    if (
        not isinstance(notices, list)
        or not notices
        or len(notices) > MAX_SCRATCH_NOTICES
    ):
        _fail(
            "operator_input_parse_failed",
            path,
            f"notices must contain 1 through {MAX_SCRATCH_NOTICES} entries",
        )
    semantic_notices: list[dict[str, Any]] = []
    for index, notice in enumerate(notices):
        notice_keys = set(notice) if isinstance(notice, dict) else set()
        has_link = notice_keys == {"heading", "body", "href", "label"}
        has_no_link = notice_keys == {"heading", "body"}
        if not isinstance(notice, dict) or not (has_link or has_no_link):
            _fail(
                "operator_input_parse_failed",
                path,
                f"notices[{index}] must contain heading and body, plus either "
                "both href and label or neither",
            )
        semantic_notice: dict[str, Any] = {
            "heading": _notice_text(
                path,
                f"notices[{index}].heading",
                notice["heading"],
                maximum=MAX_LABEL_CHARACTERS,
            ),
            "body": _notice_text(
                path,
                f"notices[{index}].body",
                notice["body"],
                maximum=MAX_NOTICE_BODY_CHARACTERS,
            ),
        }
        if has_link:
            semantic_notice["link"] = {
                "href": _notice_href(
                    path,
                    notice["href"],
                    key=f"notices[{index}].href",
                ),
                "label": _notice_text(
                    path,
                    f"notices[{index}].label",
                    notice["label"],
                    maximum=MAX_LABEL_CHARACTERS,
                ),
            }
        semantic_notices.append(semantic_notice)
    return semantic_notices


def _connection_targets_v3_semantic(path: Path, value: dict[str, Any]) -> dict[str, Any]:
    if set(value) != CONNECTION_TARGET_V3_KEYS:
        _fail(
            "operator_input_parse_failed",
            path,
            "connection-targets@3 requires exactly targets and notices",
        )
    return {
        "targets": _connection_targets_semantic(path, value["targets"]),
        "notices": _connection_notices_semantic(path, value["notices"]),
    }


def _connection_selections_semantic(
    path: Path, selections: object, known_ids: set[str]
) -> list[dict[str, Any]]:
    if not isinstance(selections, list) or not selections or len(selections) > MAX_WEB_PAIRS + 1:
        _fail(
            "operator_input_parse_failed",
            path,
            f"selections must contain 1 through {MAX_WEB_PAIRS + 1} Scratch origins",
        )
    normalized = []
    for index, selection in enumerate(selections):
        if not isinstance(selection, dict) or set(selection) != CONNECTION_SELECTION_KEYS:
            _fail(
                "operator_input_parse_failed",
                path,
                f"selections[{index}] requires exactly scratch, target_ids, and default_target",
            )
        ids = selection["target_ids"]
        if (
            not isinstance(ids, list)
            or not ids
            or any(not isinstance(item, str) or item not in known_ids for item in ids)
            or len(ids) != len(set(ids))
        ):
            _fail(
                "operator_input_parse_failed",
                path,
                f"selections[{index}].target_ids must be a non-empty list of unique catalog ids",
            )
        if selection["default_target"] not in ids:
            _fail(
                "operator_input_parse_failed",
                path,
                f"selections[{index}].default_target must occur in its own target_ids",
            )
        normalized.append(
            {
                "scratch": _public_dns_name(path, f"selections[{index}].scratch", selection["scratch"]),
                "target_ids": list(ids),
                "default_target": selection["default_target"],
            }
        )
    names = [selection["scratch"] for selection in normalized]
    if len(set(names)) != len(names):
        _fail("operator_input_parse_failed", path, "selection Scratch origins must be unique")
    return sorted(normalized, key=lambda item: item["scratch"])


def _connection_targets_v5_items_semantic(path: Path, targets: object) -> list[dict[str, Any]]:
    if not isinstance(targets, list) or not targets or len(targets) > MAX_CONNECTION_TARGETS:
        _fail(
            "operator_input_parse_failed",
            path,
            f"targets must be an array containing 1 through {MAX_CONNECTION_TARGETS} entries",
        )
    semantic_targets: list[dict[str, Any]] = []
    for index, entry in enumerate(targets):
        if not isinstance(entry, dict):
            _fail(
                "operator_input_parse_failed",
                path,
                f"targets[{index}] must be a table",
            )
        keys = set(entry)
        if (
            not CONNECTION_TARGET_V5_REQUIRED_KEYS.issubset(keys)
            or not keys.issubset(CONNECTION_TARGET_V5_ALLOWED_KEYS)
            or (("host" in entry) == ("sandbox" in entry))
        ):
            _fail(
                "operator_input_parse_failed",
                path,
                f"targets[{index}] must specify id, label, and exactly one of host or sandbox "
                "(plus optional port and external)",
            )
        host_key = "host" if "host" in entry else "sandbox"
        host = _public_dns_name(path, f"targets[{index}].{host_key}", entry[host_key])
        raw_port = entry.get("port", 25575)
        if isinstance(raw_port, bool) or not isinstance(raw_port, int) or not (1 <= raw_port <= 65535):
            _fail(
                "operator_input_parse_failed",
                path,
                f"targets[{index}].port must be an integer between 1 and 65535",
            )
        external = entry.get("external", False)
        if not isinstance(external, bool):
            _fail(
                "operator_input_parse_failed",
                path,
                f"targets[{index}].external must be a boolean",
            )
        semantic_targets.append(
            {
                "id": _connection_target_id(path, index, entry["id"]),
                "label": _connection_target_label(path, index, entry["label"]),
                "host": host,
                "port": raw_port,
                "external": external,
            }
        )
    ids = [target["id"] for target in semantic_targets]
    if len(set(ids)) != len(ids):
        _fail("operator_input_parse_failed", path, "connection target id values must be unique")
    endpoints = [(target["host"], target["port"]) for target in semantic_targets]
    if len(set(endpoints)) != len(endpoints):
        _fail(
            "operator_input_parse_failed",
            path,
            "connection target (host, port) endpoints must be unique",
        )
    return semantic_targets


def _parse_connection_targets_v4(path: Path, source: bytes) -> dict[str, Any]:
    value = _connection_targets_document(path, source)
    if set(value) != CONNECTION_TARGET_V4_KEYS:
        _fail(
            "operator_input_parse_failed",
            path,
            "connection-targets@4 requires exactly targets, notices, and selections",
        )
    semantic = _connection_targets_v3_semantic(path, {key: value[key] for key in CONNECTION_TARGET_V3_KEYS})
    known_ids = {target["id"] for target in semantic["targets"]}
    return {
        **semantic,
        "selections": _connection_selections_semantic(path, value["selections"], known_ids),
    }


def _parse_connection_targets_v5(path: Path, source: bytes) -> dict[str, Any]:
    value = _connection_targets_document(path, source)
    if set(value) != CONNECTION_TARGET_V4_KEYS:
        _fail(
            "operator_input_parse_failed",
            path,
            "connection-targets@5 requires exactly targets, notices, and selections",
        )
    targets = _connection_targets_v5_items_semantic(path, value["targets"])
    notices = _connection_notices_semantic(path, value["notices"])
    known_ids = {target["id"] for target in targets}
    return {
        "targets": targets,
        "notices": notices,
        "selections": _connection_selections_semantic(path, value["selections"], known_ids),
    }


def _parse_lts_web(path: Path, source: bytes) -> dict[str, Any]:
    value = _parse_toml_document(path, source)
    if set(value) - {"notices"} != LTS_WEB_KEYS:
        _fail(
            "operator_input_parse_failed",
            path,
            "lts-web@1 requires preset, scratch, bridge, wirescope, target_ids, and default_target, "
            "with optional notices",
        )
    preset = value["preset"]
    if not isinstance(preset, str):
        _fail("operator_input_parse_failed", path, "preset must be an exact name@revision selector")
    if "secret://" in preset.casefold() or "${" in preset:
        _fail(
            "operator_input_secret_forbidden",
            path,
            "preset selector is a public catalog reference and has no secret injection point",
        )
    if EXACT_REF.fullmatch(preset) is None:
        _fail(
            "operator_input_parse_failed",
            path,
            "preset must use exact name@positive-revision form",
        )
    scratch = _public_dns_name(path, "scratch", value["scratch"])
    bridge = _public_dns_name(path, "bridge", value["bridge"])
    wirescope = _public_dns_name(path, "wirescope", value["wirescope"])
    if len({scratch, bridge, wirescope}) != 3:
        _fail(
            "operator_input_parse_failed",
            path,
            "lts-web@1 scratch, bridge, and wirescope hostnames must be distinct",
        )
    ids = value["target_ids"]
    if (
        not isinstance(ids, list)
        or not ids
        or len(ids) > MAX_CONNECTION_TARGETS
        or any(not isinstance(item, str) or CONNECTION_TARGET_ID.fullmatch(item) is None for item in ids)
        or len(ids) != len(set(ids))
    ):
        _fail(
            "operator_input_parse_failed",
            path,
            "target_ids must be a non-empty list of unique lowercase target ids",
        )
    default_target = value["default_target"]
    if not isinstance(default_target, str) or default_target not in ids:
        _fail(
            "operator_input_parse_failed",
            path,
            "default_target must occur in target_ids",
        )
    semantic = {
        "preset": preset,
        "scratch": scratch,
        "bridge": bridge,
        "wirescope": wirescope,
        "target_ids": list(ids),
        "default_target": default_target,
    }
    if "notices" in value:
        semantic["notices"] = _connection_notices_semantic(path, value["notices"])
    return semantic


def _validate_https_origin(value: Any, *, path: Path, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_NOTICE_HREF_CHARACTERS:
        _fail("operator_input_parse_failed", path, f"{field} must be a non-empty HTTPS URL")
    if "secret://" in value.casefold() or "${" in value:
        _fail(
            "operator_input_secret_forbidden",
            path,
            f"{field} is a public artifact URL and must not contain secret references",
        )
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
        _fail(
            "operator_input_parse_failed",
            path,
            f"{field} must not contain whitespace or control characters",
        )
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        _fail(
            "operator_input_parse_failed",
            path,
            f"{field} must be a credential-free HTTPS URL",
        )
    return value


def _parse_bevy_web(path: Path, source: bytes) -> dict[str, Any]:
    value = _parse_toml_document(path, source)
    if set(value) != BEVY_WEB_KEYS:
        _fail(
            "operator_input_parse_failed",
            path,
            "bevy-web@1 requires exactly archive_filename, archive_origin, archive_sha256, "
            "manifest_filename, manifest_origin, manifest_sha256, and routes",
        )
    archive_filename = value["archive_filename"]
    if (
        not isinstance(archive_filename, str)
        or BEVY_ARCHIVE_FILENAME.fullmatch(archive_filename) is None
    ):
        _fail(
            "operator_input_parse_failed",
            path,
            "archive_filename must be a safe .zip filename",
        )
    manifest_filename = value["manifest_filename"]
    if (
        not isinstance(manifest_filename, str)
        or BEVY_MANIFEST_FILENAME.fullmatch(manifest_filename) is None
    ):
        _fail(
            "operator_input_parse_failed",
            path,
            "manifest_filename must be a safe .json filename",
        )
    archive_origin = _validate_https_origin(
        value["archive_origin"], path=path, field="archive_origin"
    )
    manifest_origin = _validate_https_origin(
        value["manifest_origin"], path=path, field="manifest_origin"
    )
    archive_sha256 = value["archive_sha256"]
    if not isinstance(archive_sha256, str) or SHA256.fullmatch(archive_sha256) is None:
        _fail(
            "operator_input_parse_failed",
            path,
            "archive_sha256 must be a 64-character lowercase SHA-256 hex digest",
        )
    manifest_sha256 = value["manifest_sha256"]
    if not isinstance(manifest_sha256, str) or SHA256.fullmatch(manifest_sha256) is None:
        _fail(
            "operator_input_parse_failed",
            path,
            "manifest_sha256 must be a 64-character lowercase SHA-256 hex digest",
        )
    routes = value["routes"]
    if not isinstance(routes, list) or not routes or len(routes) > MAX_BEVY_WEB_ROUTES:
        _fail(
            "operator_input_parse_failed",
            path,
            f"routes must contain 1 through {MAX_BEVY_WEB_ROUTES} entries",
        )
    normalized_routes: list[dict[str, str]] = []
    seen_hostnames: set[str] = set()
    for index, entry in enumerate(routes):
        if not isinstance(entry, dict) or set(entry) != BEVY_WEB_ROUTE_KEYS:
            _fail(
                "operator_input_parse_failed",
                path,
                f"routes[{index}] must contain exactly hostname and sandbox_id",
            )
        hostname = _public_dns_name(path, f"routes[{index}].hostname", entry["hostname"])
        if hostname in seen_hostnames:
            _fail(
                "operator_input_parse_failed",
                path,
                f"duplicate Bevy web hostname: {hostname}",
            )
        seen_hostnames.add(hostname)
        sandbox_id = entry["sandbox_id"]
        if not isinstance(sandbox_id, str) or UNITY_SANDBOX_ID.fullmatch(sandbox_id) is None:
            _fail(
                "operator_input_parse_failed",
                path,
                f"routes[{index}].sandbox_id must match {UNITY_SANDBOX_ID.pattern}",
            )
        normalized_routes.append({"hostname": hostname, "sandbox_id": sandbox_id})
    return {
        "archive_filename": archive_filename,
        "archive_origin": archive_origin,
        "archive_sha256": archive_sha256,
        "manifest_filename": manifest_filename,
        "manifest_origin": manifest_origin,
        "manifest_sha256": manifest_sha256,
        "routes": sorted(normalized_routes, key=lambda item: item["hostname"]),
    }


def _parse_homepage_redirects(path: Path, source: bytes) -> dict[str, Any]:
    """Validate declarative homepage path redirect entries."""

    value = _parse_toml_document(path, source)
    if set(value) != {"redirects"}:
        _fail(
            "operator_input_parse_failed",
            path,
            "homepage-redirects@1 requires exactly the redirects array",
        )
    redirects = value["redirects"]
    if not isinstance(redirects, list) or not redirects or len(redirects) > MAX_HOMEPAGE_REDIRECTS:
        _fail(
            "operator_input_parse_failed",
            path,
            f"redirects must contain 1 through {MAX_HOMEPAGE_REDIRECTS} entries",
        )
    normalized: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for index, entry in enumerate(redirects):
        if not isinstance(entry, dict) or set(entry) != HOMEPAGE_REDIRECT_KEYS:
            _fail(
                "operator_input_parse_failed",
                path,
                f"redirects[{index}] must contain exactly path, target, and status",
            )
        entry_path = entry["path"]
        if not isinstance(entry_path, str):
            _fail(
                "operator_input_parse_failed",
                path,
                f"redirects[{index}].path must be a relative homepage URL path",
            )
        if "secret://" in entry_path.casefold() or "${" in entry_path:
            _fail(
                "operator_input_secret_forbidden",
                path,
                f"redirects[{index}].path is a public route path and must not contain secret references",
            )
        if (
            not entry_path
            or len(entry_path) > MAX_HOMEPAGE_REDIRECT_PATH_CHARACTERS
            or HOMEPAGE_REDIRECT_PATH.fullmatch(entry_path) is None
            or any(segment in {".", ".."} for segment in entry_path.split("/")[1:])
        ):
            _fail(
                "operator_input_parse_failed",
                path,
                f"redirects[{index}].path must match /segment[/segment...] without dot segments",
            )
        folded = entry_path.casefold()
        if folded == "/candidates" or folded.startswith("/candidates/"):
            _fail(
                "operator_input_parse_failed",
                path,
                f"redirects[{index}].path collides with reserved /candidates route",
            )
        if folded in seen_paths:
            _fail(
                "operator_input_parse_failed",
                path,
                f"duplicate homepage redirect path: {entry_path}",
            )
        seen_paths.add(folded)

        target = _validate_https_origin(
            entry["target"],
            path=path,
            field=f"redirects[{index}].target",
        )
        if any(char in target for char in ('"', "\\", "{", "}")):
            _fail(
                "operator_input_parse_failed",
                path,
                f"redirects[{index}].target contains unsupported Caddyfile syntax characters",
            )
        status = entry["status"]
        if (
            isinstance(status, bool)
            or not isinstance(status, int)
            or status not in HOMEPAGE_REDIRECT_STATUSES
        ):
            _fail(
                "operator_input_parse_failed",
                path,
                f"redirects[{index}].status must be one of 301, 302, 307, 308",
            )
        normalized.append({"path": entry_path, "target": target, "status": status})
    return {"redirects": sorted(normalized, key=lambda item: item["path"])}


def _parse_toml_document(path: Path, source: bytes) -> dict[str, Any]:
    if source.startswith(b"\xef\xbb\xbf"):
        _fail("operator_input_encoding_invalid", path, "UTF-8 BOM is forbidden")
    try:
        value = tomllib.loads(source.decode("utf-8"))
    except UnicodeDecodeError as exc:
        _fail("operator_input_encoding_invalid", path, str(exc))
    except tomllib.TOMLDecodeError as exc:
        _fail("operator_input_parse_failed", path, str(exc))
    return value


def _parse_minecraft_plugins(path: Path, source: bytes) -> dict[str, Any]:
    value = _parse_toml_document(path, source)
    if set(value) != {"plugins"}:
        _fail(
            "operator_input_parse_failed",
            path,
            "minecraft-plugins@1 requires exactly the plugins array",
        )
    plugins = value["plugins"]
    if not isinstance(plugins, list) or not plugins or len(plugins) > MAX_MINECRAFT_PLUGINS:
        _fail(
            "operator_input_parse_failed",
            path,
            f"plugins must contain 1 through {MAX_MINECRAFT_PLUGINS} entries",
        )

    normalized: list[dict[str, str]] = []
    filenames: set[str] = set()
    digests: set[str] = set()
    for index, plugin in enumerate(plugins):
        if not isinstance(plugin, dict) or set(plugin) != {"filename", "sha256"}:
            _fail(
                "operator_input_parse_failed",
                path,
                f"plugins[{index}] must contain exactly filename and sha256",
            )
        filename = plugin["filename"]
        sha256 = plugin["sha256"]
        folded = filename.casefold() if isinstance(filename, str) else ""
        if (
            not isinstance(filename, str)
            or PLUGIN_FILENAME.fullmatch(filename) is None
            or "mcremote" in folded
            or "mc-remote" in folded
        ):
            _fail(
                "operator_input_parse_failed",
                path,
                f"plugins[{index}].filename must be a safe non-McRemote JAR filename",
            )
        if not isinstance(sha256, str) or SHA256.fullmatch(sha256) is None:
            _fail(
                "operator_input_parse_failed",
                path,
                f"plugins[{index}].sha256 must be 64 lowercase hexadecimal characters",
            )
        if folded in filenames or sha256 in digests:
            _fail(
                "operator_input_parse_failed",
                path,
                "plugin filenames and SHA-256 identities must each be unique",
            )
        filenames.add(folded)
        digests.add(sha256)
        normalized.append({"filename": filename, "sha256": sha256})
    return {"plugins": sorted(normalized, key=lambda item: item["filename"].casefold())}


def _parse_homepage_static(path: Path, source: bytes) -> dict[str, Any]:
    value = _parse_toml_document(path, source)
    expected = {"tree_sha256", "file_count", "total_bytes"}
    if set(value) != expected:
        _fail(
            "operator_input_parse_failed",
            path,
            "homepage-static@1 requires exactly tree_sha256, file_count, and total_bytes",
        )
    tree_sha256 = value["tree_sha256"]
    file_count = value["file_count"]
    total_bytes = value["total_bytes"]
    if not isinstance(tree_sha256, str) or SHA256.fullmatch(tree_sha256) is None:
        _fail(
            "operator_input_parse_failed",
            path,
            "tree_sha256 must be 64 lowercase hexadecimal characters",
        )
    if isinstance(file_count, bool) or not isinstance(file_count, int) or not 1 <= file_count <= 4096:
        _fail(
            "operator_input_parse_failed",
            path,
            "file_count must be an integer between 1 and 4096",
        )
    if (
        isinstance(total_bytes, bool)
        or not isinstance(total_bytes, int)
        or not 1 <= total_bytes <= 128 * 1024 * 1024
    ):
        _fail(
            "operator_input_parse_failed",
            path,
            "total_bytes must be an integer between 1 and 134217728",
        )
    return {
        "tree_sha256": tree_sha256,
        "file_count": file_count,
        "total_bytes": total_bytes,
    }


def _absolute_host_path(path: Path, key: str, value: object) -> str:
    if not isinstance(value, str):
        _fail("operator_input_parse_failed", path, f"{key} must be a string")
    parsed = Path(value)
    if (
        not parsed.is_absolute()
        or parsed == Path("/")
        or "\\" in value
        or ".." in parsed.parts
        or "secret://" in value.casefold()
        or "${" in value
    ):
        _fail(
            "operator_input_parse_failed",
            path,
            f"{key} must be a non-root absolute POSIX path without interpolation",
        )
    return value


def _parse_minecraft_backup(path: Path, source: bytes) -> dict[str, str]:
    value = _parse_toml_document(path, source)
    if set(value) != {"host_path"}:
        _fail(
            "operator_input_parse_failed",
            path,
            "minecraft-backup@1 requires exactly host_path",
        )
    return {"host_path": _absolute_host_path(path, "host_path", value["host_path"])}


def _lan_port(path: Path, key: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        _fail("operator_input_parse_failed", path, f"{key} must be an integer port number")
    if not 1 <= value <= 65535:
        _fail("operator_input_parse_failed", path, f"{key} must be between 1 and 65535")
    return value


def _parse_lan_routes(path: Path, source: bytes) -> dict[str, Any]:
    value = _parse_toml_document(path, source)
    if set(value) != LAN_ROUTES_KEYS:
        missing = sorted(LAN_ROUTES_KEYS - set(value))
        extra = sorted(set(value) - LAN_ROUTES_KEYS)
        details = []
        if missing:
            details.append(f"missing: {', '.join(missing)}")
        if extra:
            details.append(f"unknown: {', '.join(extra)}")
        _fail(
            "operator_input_parse_failed",
            path,
            f"lan-routes@1 requires the exact keys ({'; '.join(details)})",
        )
    hostname = _public_dns_name(path, "hostname", value["hostname"])
    scratch_port = _lan_port(path, "scratch_port", value["scratch_port"])
    bridge_port = _lan_port(path, "bridge_port", value["bridge_port"])
    if scratch_port == bridge_port:
        _fail(
            "operator_input_parse_failed",
            path,
            "scratch_port and bridge_port must be distinct loopback ports",
        )
    return {
        "hostname": hostname,
        "scratch_port": scratch_port,
        "bridge_port": bridge_port,
    }


def _parse_unity_sandboxes(
    path: Path,
    source: bytes,
    *,
    allow_tcp_port: bool = False,
    allow_redirect_aliases: bool = False,
) -> dict[str, Any]:
    value = _parse_toml_document(path, source)
    if allow_redirect_aliases:
        adapter_label = UNITY_SANDBOXES_V3_ADAPTER
        allowed_keys = UNITY_SANDBOX_V3_KEYS
        extra_help = "aliases, redirect_aliases, and tcp_port"
    elif allow_tcp_port:
        adapter_label = UNITY_SANDBOXES_V2_ADAPTER
        allowed_keys = UNITY_SANDBOX_V2_KEYS
        extra_help = "aliases, and tcp_port"
    else:
        adapter_label = UNITY_SANDBOXES_ADAPTER
        allowed_keys = UNITY_SANDBOX_KEYS
        extra_help = "aliases"
    if set(value) != {"sandboxes"}:
        _fail(
            "operator_input_parse_failed",
            path,
            f"{adapter_label} requires exactly the sandboxes array",
        )
    sandboxes = value["sandboxes"]
    if not isinstance(sandboxes, list) or len(sandboxes) > MAX_UNITY_SANDBOXES:
        _fail(
            "operator_input_parse_failed",
            path,
            f"sandboxes must contain 0 through {MAX_UNITY_SANDBOXES} entries",
        )
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_hostnames: set[str] = set()
    seen_tcp_ports: set[int] = set()
    for index, entry in enumerate(sandboxes):
        if (
            not isinstance(entry, dict)
            or not (UNITY_SANDBOX_REQUIRED_KEYS <= set(entry) <= allowed_keys)
        ):
            _fail(
                "operator_input_parse_failed",
                path,
                f"sandboxes[{index}] must contain id, hostname, image, and optional {extra_help}",
            )
        sandbox_id = entry["id"]
        if not isinstance(sandbox_id, str) or UNITY_SANDBOX_ID.fullmatch(sandbox_id) is None:
            _fail(
                "operator_input_parse_failed",
                path,
                f"sandboxes[{index}].id must match {UNITY_SANDBOX_ID.pattern}",
            )
        if sandbox_id in seen_ids:
            _fail(
                "operator_input_parse_failed",
                path,
                f"duplicate Unity sandbox id: {sandbox_id}",
            )
        hostname = _public_dns_name(path, f"sandboxes[{index}].hostname", entry["hostname"])
        if hostname in seen_hostnames:
            _fail(
                "operator_input_parse_failed",
                path,
                f"duplicate Unity sandbox hostname: {hostname}",
            )
        seen_hostnames.add(hostname)
        raw_aliases = entry.get("aliases", [])
        if not isinstance(raw_aliases, list) or len(raw_aliases) > MAX_UNITY_SANDBOX_ALIASES:
            _fail(
                "operator_input_parse_failed",
                path,
                f"sandboxes[{index}].aliases must contain at most {MAX_UNITY_SANDBOX_ALIASES} hostnames",
            )
        aliases: list[str] = []
        for alias_index, raw_alias in enumerate(raw_aliases):
            alias = _public_dns_name(path, f"sandboxes[{index}].aliases[{alias_index}]", raw_alias)
            if alias in seen_hostnames:
                _fail(
                    "operator_input_parse_failed",
                    path,
                    f"duplicate Unity sandbox hostname: {alias}",
                )
            seen_hostnames.add(alias)
            aliases.append(alias)
        redirect_aliases: list[str] = []
        if allow_redirect_aliases:
            raw_redirect_aliases = entry.get("redirect_aliases", [])
            if (
                not isinstance(raw_redirect_aliases, list)
                or len(raw_redirect_aliases) > MAX_UNITY_SANDBOX_ALIASES
            ):
                _fail(
                    "operator_input_parse_failed",
                    path,
                    f"sandboxes[{index}].redirect_aliases must contain at most {MAX_UNITY_SANDBOX_ALIASES} hostnames",
                )
            for redirect_index, raw_redirect in enumerate(raw_redirect_aliases):
                redirect_alias = _public_dns_name(
                    path,
                    f"sandboxes[{index}].redirect_aliases[{redirect_index}]",
                    raw_redirect,
                )
                if redirect_alias in seen_hostnames:
                    _fail(
                        "operator_input_parse_failed",
                        path,
                        f"duplicate Unity sandbox hostname: {redirect_alias}",
                    )
                seen_hostnames.add(redirect_alias)
                redirect_aliases.append(redirect_alias)
        image = entry["image"]
        if not isinstance(image, str):
            _fail(
                "operator_input_parse_failed",
                path,
                f"sandboxes[{index}].image must be a string",
            )
        if "secret://" in image.casefold() or "${" in image:
            _fail(
                "operator_input_secret_forbidden",
                path,
                f"sandboxes[{index}].image must not contain secret references or interpolation",
            )
        if OCI_PINNED_IMAGE.fullmatch(image) is None:
            _fail(
                "operator_input_parse_failed",
                path,
                f"sandboxes[{index}].image must be a lowercase OCI reference pinned by @sha256 digest",
            )
        item: dict[str, Any] = {
            "id": sandbox_id,
            "hostname": hostname,
            "aliases": sorted(aliases),
            "image": image,
        }
        if allow_redirect_aliases:
            item["redirect_aliases"] = sorted(redirect_aliases)
        if "tcp_port" in entry:
            raw_port = entry["tcp_port"]
            if (
                isinstance(raw_port, bool)
                or not isinstance(raw_port, int)
                or not (1 <= raw_port <= 65535)
            ):
                _fail(
                    "operator_input_parse_failed",
                    path,
                    f"sandboxes[{index}].tcp_port must be an integer between 1 and 65535",
                )
            if raw_port in RESERVED_PUBLIC_PORTS:
                _fail(
                    "operator_input_parse_failed",
                    path,
                    f"sandboxes[{index}].tcp_port must not use reserved port {raw_port}",
                )
            if raw_port in seen_tcp_ports:
                _fail(
                    "operator_input_parse_failed",
                    path,
                    f"duplicate Unity sandbox tcp_port: {raw_port}",
                )
            seen_tcp_ports.add(raw_port)
            item["tcp_port"] = raw_port
        seen_ids.add(sandbox_id)
        normalized.append(item)
    return {"sandboxes": sorted(normalized, key=lambda entry_item: entry_item["id"])}


def _parse_adapter(adapter: str, path: Path, relative_path: str) -> dict[str, Any]:
    if adapter == MINECRAFT_MOTD_ADAPTER:
        if relative_path != MINECRAFT_MOTD_PATH:
            _fail(
                "operator_input_path_invalid",
                path,
                f"{adapter} requires exact path {MINECRAFT_MOTD_PATH}",
            )
        return _parse_minecraft_motd(path, _read_source(path))
    if adapter in {PUBLIC_ROUTES_V2_ADAPTER, PUBLIC_ROUTES_V3_ADAPTER}:
        if relative_path != PUBLIC_ROUTES_PATH:
            _fail(
                "operator_input_path_invalid",
                path,
                f"{adapter} requires exact path {PUBLIC_ROUTES_PATH}",
            )
        if adapter == PUBLIC_ROUTES_V3_ADAPTER:
            return _parse_public_routes_v3(path, _read_source(path))
        return _parse_public_routes_v2(path, _read_source(path))
    if adapter == MINECRAFT_SERVER_ADAPTER:
        if relative_path != MINECRAFT_SERVER_PATH:
            _fail(
                "operator_input_path_invalid",
                path,
                f"{adapter} requires exact path {MINECRAFT_SERVER_PATH}",
            )
        return _parse_minecraft_server(path, _read_source(path))
    if adapter in {
        CONNECTION_TARGETS_V3_ADAPTER,
        CONNECTION_TARGETS_V4_ADAPTER,
        CONNECTION_TARGETS_V5_ADAPTER,
    }:
        if relative_path != CONNECTION_TARGETS_PATH:
            _fail(
                "operator_input_path_invalid",
                path,
                f"{adapter} requires exact path {CONNECTION_TARGETS_PATH}",
            )
        if adapter == CONNECTION_TARGETS_V5_ADAPTER:
            return _parse_connection_targets_v5(path, _read_source(path))
        if adapter == CONNECTION_TARGETS_V4_ADAPTER:
            return _parse_connection_targets_v4(path, _read_source(path))
        return _parse_connection_targets_v3(path, _read_source(path))
    if adapter == LTS_WEB_ADAPTER:
        if relative_path != LTS_WEB_PATH:
            _fail(
                "operator_input_path_invalid",
                path,
                f"{adapter} requires exact path {LTS_WEB_PATH}",
            )
        return _parse_lts_web(path, _read_source(path))
    if adapter == BEVY_WEB_ADAPTER:
        if relative_path != BEVY_WEB_PATH:
            _fail(
                "operator_input_path_invalid",
                path,
                f"{adapter} requires exact path {BEVY_WEB_PATH}",
            )
        return _parse_bevy_web(path, _read_source(path))
    if adapter == HOMEPAGE_REDIRECTS_ADAPTER:
        if relative_path != HOMEPAGE_REDIRECTS_PATH:
            _fail(
                "operator_input_path_invalid",
                path,
                f"{adapter} requires exact path {HOMEPAGE_REDIRECTS_PATH}",
            )
        return _parse_homepage_redirects(path, _read_source(path))
    if adapter == MINECRAFT_PLUGINS_ADAPTER:
        if relative_path != MINECRAFT_PLUGINS_PATH:
            _fail(
                "operator_input_path_invalid",
                path,
                f"{adapter} requires exact path {MINECRAFT_PLUGINS_PATH}",
            )
        return _parse_minecraft_plugins(path, _read_source(path))
    if adapter == HOMEPAGE_STATIC_ADAPTER:
        if relative_path != HOMEPAGE_STATIC_PATH:
            _fail(
                "operator_input_path_invalid",
                path,
                f"{adapter} requires exact path {HOMEPAGE_STATIC_PATH}",
            )
        return _parse_homepage_static(path, _read_source(path))
    if adapter == MINECRAFT_BACKUP_ADAPTER:
        if relative_path != MINECRAFT_BACKUP_PATH:
            _fail(
                "operator_input_path_invalid",
                path,
                f"{adapter} requires exact path {MINECRAFT_BACKUP_PATH}",
            )
        return _parse_minecraft_backup(path, _read_source(path))
    if adapter == LAN_ROUTES_ADAPTER:
        if relative_path != LAN_ROUTES_PATH:
            _fail(
                "operator_input_path_invalid",
                path,
                f"{adapter} requires exact path {LAN_ROUTES_PATH}",
            )
        return _parse_lan_routes(path, _read_source(path))
    if adapter in {
        UNITY_SANDBOXES_ADAPTER,
        UNITY_SANDBOXES_V2_ADAPTER,
        UNITY_SANDBOXES_V3_ADAPTER,
    }:
        if relative_path != UNITY_SANDBOXES_PATH:
            _fail(
                "operator_input_path_invalid",
                path,
                f"{adapter} requires exact path {UNITY_SANDBOXES_PATH}",
            )
        return _parse_unity_sandboxes(
            path,
            _read_source(path),
            allow_tcp_port=(
                adapter in {UNITY_SANDBOXES_V2_ADAPTER, UNITY_SANDBOXES_V3_ADAPTER}
            ),
            allow_redirect_aliases=(adapter == UNITY_SANDBOXES_V3_ADAPTER),
        )
    _fail(
        "unsupported_operator_input_adapter",
        adapter,
        "selected profile references an adapter that this mcrctl version does not implement",
    )


def resolve_operator_inputs(
    loaded_order: LoadedOrder,
    profile: dict[str, Any],
) -> list[dict[str, Any]]:
    """Validate profile ownership and return stable semantic projections for the lock."""

    role_records = profile.get("operator_input_roles", [])
    declared_roles = {record["id"]: record for record in role_records}
    for record in role_records:
        if record["adapter"] not in SUPPORTED_ADAPTERS:
            _fail(
                "unsupported_operator_input_adapter",
                record["adapter"],
                f"profile operator input role {record['id']} uses an unsupported adapter",
            )

    selected = {record["role"]: record for record in loaded_order.order.get("operator_inputs", [])}
    missing = sorted(
        record["id"]
        for record in role_records
        if record["required"] and record["id"] not in selected
    )
    if missing:
        _fail(
            "operator_input_required",
            loaded_order.paths.order,
            f"selected profile requires operator input roles: {', '.join(missing)}",
        )

    resolved: list[dict[str, Any]] = []
    for role in sorted(selected):
        selection = selected[role]
        declaration = declared_roles.get(role)
        if declaration is None or declaration["adapter"] != selection["adapter"]:
            _fail(
                "operator_input_profile_mismatch",
                f"operator_inputs.{role}",
                "operator input role and adapter must be declared by the selected profile",
            )
        relative_path = selection["path"]
        source_path = loaded_order.paths.root / relative_path
        semantic = _parse_adapter(selection["adapter"], source_path, relative_path)
        resolved.append(
            {
                "role": role,
                "adapter": selection["adapter"],
                "path": relative_path,
                "semantic_sha256": semantic_sha256(semantic),
                "semantic": semantic,
            }
        )
    return resolved
