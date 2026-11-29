import json
import shutil
from importlib.resources import files
from pathlib import Path

import pytest

from mc_remote_stack.preset_registry import (
    PresetDataError,
    build_preset_catalog,
    component_set_sha256,
    evaluate_lifecycle,
    load_catalog_policy,
    load_preset,
    load_preset_catalog,
    load_profile,
    semantic_sha256,
    verify_append_only,
    verify_preset_catalog,
)

SCHEMA_SOURCE = Path(__file__).parents[1] / "src" / "mc_remote_stack" / "data" / "schemas"
OCI_DIGEST = f"sha256:{11:064x}"


def _data_root(tmp_path: Path, name: str = "data") -> Path:
    root = tmp_path / name
    root.mkdir()
    shutil.copytree(SCHEMA_SOURCE, root / "schemas")
    return root


def _profile_source(*, name: str = "home-server", revision: str = "1") -> str:
    return f"""schema_version = 1

[profile]
name = "{name}"
revision = "{revision}"
description = "Home server topology fixture"

[capabilities]
provided = ["compose", "paper", "persistent-world"]
required_component_roles = ["minecraft", "mcremote-plugin"]

[environment]
allowed_channels = ["beta", "alpha"]
allowed_exposures = ["isolated", "lan-only"]
allowed_purposes = ["integration"]

[policy]
required_security_controls = ["online-mode"]
instance_fields = [
  "runtime.artifact_store",
  "runtime.volumes",
  "world.identity",
  "network.bind_address",
  "agreements.minecraft_eula",
]
override_allowlist = ["capacity.memory"]

[renderer]
name = "compose"
revision = "1"

[[services]]
id = "minecraft"
role = "minecraft"

[[volume_roles]]
id = "minecraft-data"
kind = "world"
"""


def _preset_source(
    *,
    name: str = "classroom-paper",
    revision: str = "3",
    minecraft_artifact: str = "minecraft-image",
) -> str:
    return f"""schema_version = 1

[preset]
name = "{name}"
revision = "{revision}"
description = "Deterministic test fixture"

[requirements]
profile_capabilities = ["compose", "paper", "persistent-world"]
allowed_channels = ["beta"]
required_claims = ["profile-render"]

[[components]]
id = "minecraft-server"
role = "minecraft"
artifact = "{minecraft_artifact}"

[[components]]
id = "mcremote-paper"
role = "mcremote-plugin"
artifact = "mcremote-jar"
protocol = "21.0.0"

[[artifacts]]
id = "minecraft-image"
kind = "oci"
version = "1.21.8"
locator = "registry.example/minecraft"
digest = "{OCI_DIGEST}"

[[artifacts]]
id = "mcremote-jar"
kind = "https-file"
version = "2100.0.0b2"
filename = "mc-remote-example.jar"
sha256 = "{22:064x}"
origin = "https://example.invalid/mc-remote-example.jar"
"""


def _write_profile(
    root: Path,
    *,
    path_name: str = "home-server",
    path_revision: str = "1",
    record_name: str | None = None,
    record_revision: str | None = None,
) -> Path:
    path = root / "profiles" / path_name / path_revision / "profile.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        _profile_source(
            name=record_name or path_name,
            revision=record_revision or path_revision,
        ),
        encoding="utf-8",
    )
    return path


def _write_preset(
    root: Path,
    *,
    path_name: str = "classroom-paper",
    path_revision: str = "3",
    record_name: str | None = None,
    record_revision: str | None = None,
    minecraft_artifact: str = "minecraft-image",
) -> Path:
    path = root / "preset_registry" / path_name / path_revision / "preset.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        _preset_source(
            name=record_name or path_name,
            revision=record_revision or path_revision,
            minecraft_artifact=minecraft_artifact,
        ),
        encoding="utf-8",
    )
    return path


def test_new_preset_does_not_need_retired_compatibility_claims(tmp_path: Path) -> None:
    root = _data_root(tmp_path)
    path = _write_preset(root)
    path.write_text(path.read_text().replace('required_claims = ["profile-render"]\n', ''))

    preset = load_preset("classroom-paper@3", data_root=root)

    assert "required_claims" not in preset.data["requirements"]


def _write_policy(root: Path, entries: list[dict[str, str]]) -> Path:
    lines = ["schema_version = 1", ""]
    for entry in entries:
        lines.append("[[presets]]")
        for key, value in entry.items():
            lines.append(f'{key} = "{value}"')
        lines.append("")
    path = root / "preset_catalog_policy.toml"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _write_compatibility_record(
    root: Path,
    *,
    record_id: str,
    preset_sha256: str,
    profile_sha256: str,
    component_set_digest: str | None = None,
    body_id: str | None = None,
    result: str = "pass",
) -> Path:
    path = root / "compatibility" / "records" / f"{record_id}.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    component_set_value = component_set_digest or f"{33:064x}"
    path.write_text(
        f"""schema_version = 1

[record]
id = "{body_id or record_id}"
test_class = "unit/deterministic"
result = "{result}"
verified_at = "2026-07-23T00:00:00Z"

[subject]
preset_ref = "classroom-paper@3"
preset_sha256 = "{preset_sha256}"
profile_ref = "home-server@1"
profile_sha256 = "{profile_sha256}"
component_set_sha256 = "{component_set_value}"

[[claims]]
id = "profile-render"
constraint = "all"

[[evidence]]
repository = "Naohiro2g/mc-remote-stack"
commit = "{44:040x}"
path = "tests/test_preset_registry.py"
""",
        encoding="utf-8",
    )
    return path


def test_exact_profile_and_preset_refs_load_with_semantic_digest(tmp_path: Path) -> None:
    root = _data_root(tmp_path)
    _write_profile(root)
    _write_preset(root)

    profile = load_profile("home-server@1", data_root=root)
    preset = load_preset("classroom-paper@3", data_root=root)

    assert profile.ref == "home-server@1"
    assert profile.data["profile"]["name"] == "home-server"
    assert len(profile.content_sha256) == 64
    assert preset.ref == "classroom-paper@3"
    assert preset.data["components"][0]["artifact"] == "minecraft-image"
    assert len(preset.content_sha256) == 64


def test_semantic_digest_ignores_toml_key_order_quotes_and_comments() -> None:
    import tomllib

    first = tomllib.loads('schema_version = 1\n[preset]\nname = "fixture"\nrevision = "1"\n')
    second = tomllib.loads("# comment\nschema_version=1\n[preset]\nrevision='1'\nname='fixture'\n")

    assert semantic_sha256(first) == semantic_sha256(second)


@pytest.mark.parametrize(
    "value",
    [
        {"float": 1.5},
        {"large_integer": 2**53},
    ],
)
def test_semantic_digest_rejects_non_interoperable_values(value: object) -> None:
    with pytest.raises(PresetDataError) as exc_info:
        semantic_sha256(value)

    assert exc_info.value.reason == "canonicalization_value_invalid"


@pytest.mark.parametrize(
    "selector",
    [
        "classroom-paper",
        "classroom-paper@latest",
        "classroom-paper@main",
        "classroom-paper@0",
        "classroom-paper@01",
        "classroom-paper@^3",
        "classroom-paper@3..4",
    ],
)
def test_moving_or_noncanonical_preset_selector_is_rejected(tmp_path: Path, selector: str) -> None:
    root = _data_root(tmp_path)

    with pytest.raises(PresetDataError) as exc_info:
        load_preset(selector, data_root=root)

    assert exc_info.value.reason == "mutable_selector"


@pytest.mark.parametrize(
    ("loader", "writer", "ref"),
    [
        (load_profile, _write_profile, "home-server@1"),
        (load_preset, _write_preset, "classroom-paper@3"),
    ],
)
def test_record_identity_must_match_registry_path(
    tmp_path: Path,
    loader,
    writer,
    ref: str,
) -> None:
    root = _data_root(tmp_path)
    writer(root, record_revision="9")

    with pytest.raises(PresetDataError) as exc_info:
        loader(ref, data_root=root)

    assert exc_info.value.reason == "registry_record_tampered"


def test_unknown_schema_key_is_rejected(tmp_path: Path) -> None:
    root = _data_root(tmp_path)
    path = _write_preset(root)
    path.write_text(path.read_text(encoding="utf-8") + '\nlatest = "forbidden"\n', encoding="utf-8")

    with pytest.raises(PresetDataError) as exc_info:
        load_preset("classroom-paper@3", data_root=root)

    assert exc_info.value.reason == "registry_schema_invalid"


def test_oci_artifact_requires_manifest_digest(tmp_path: Path) -> None:
    root = _data_root(tmp_path)
    path = _write_preset(root)
    source = path.read_text(encoding="utf-8").replace(f'digest = "{OCI_DIGEST}"\n', "")
    path.write_text(source, encoding="utf-8")

    with pytest.raises(PresetDataError) as exc_info:
        load_preset("classroom-paper@3", data_root=root)

    assert exc_info.value.reason == "registry_schema_invalid"


def test_component_must_reference_a_declared_artifact(tmp_path: Path) -> None:
    root = _data_root(tmp_path)
    _write_preset(root, minecraft_artifact="moving-latest")

    with pytest.raises(PresetDataError) as exc_info:
        load_preset("classroom-paper@3", data_root=root)

    assert exc_info.value.reason == "component_artifact_unknown"


def test_generated_preset_catalog_is_byte_stable_and_qualified(tmp_path: Path) -> None:
    root = _data_root(tmp_path)
    _write_preset(root)
    _write_policy(
        root,
        [{"ref": "classroom-paper@3", "status": "active", "available_since": "2026-07-23"}],
    )

    first = build_preset_catalog(data_root=root)
    second = build_preset_catalog(data_root=root)
    (root / "preset_catalog.toml").write_bytes(first)
    loaded = load_preset_catalog(data_root=root)

    assert first == second
    assert loaded["preset_catalog"]["presets"][0]["ref"] == "classroom-paper@3"
    assert b"[preset_catalog]" in first
    assert b"[[preset_catalog.presets]]" in first
    assert b'preset_registry = ' not in first
    assert b"\n[catalog]" not in first
    assert b"\n[registry]" not in first


def test_generated_preset_catalog_projects_exact_compatibility_coverage(tmp_path: Path) -> None:
    root = _data_root(tmp_path)
    _write_profile(root)
    _write_preset(root)
    _write_policy(
        root,
        [{"ref": "classroom-paper@3", "status": "active", "available_since": "2026-07-23"}],
    )
    profile = load_profile("home-server@1", data_root=root)
    preset = load_preset("classroom-paper@3", data_root=root)
    without_evidence = build_preset_catalog(data_root=root)
    _write_compatibility_record(
        root,
        record_id="home-server-classroom-paper-3",
        preset_sha256=preset.content_sha256,
        profile_sha256=profile.content_sha256,
        component_set_digest=component_set_sha256(preset.data),
    )

    with_evidence = build_preset_catalog(data_root=root)
    (root / "preset_catalog.toml").write_bytes(with_evidence)
    entry = load_preset_catalog(data_root=root)["preset_catalog"]["presets"][0]

    assert with_evidence == without_evidence
    assert "compatibility_status" not in entry
    assert "compatibility_records" not in entry


def test_catalog_policy_rejects_duplicate_ref(tmp_path: Path) -> None:
    root = _data_root(tmp_path)
    entry = {"ref": "fixture@1", "status": "active", "available_since": "2026-07-01"}
    _write_policy(root, [entry, entry])

    with pytest.raises(PresetDataError) as exc_info:
        load_catalog_policy(data_root=root)

    assert exc_info.value.reason == "preset_catalog_policy_invalid"


def test_catalog_generation_rejects_unknown_replacement(tmp_path: Path) -> None:
    root = _data_root(tmp_path)
    _write_preset(root)
    _write_policy(
        root,
        [
            {
                "ref": "classroom-paper@3",
                "status": "deprecated",
                "available_since": "2026-07-01",
                "deprecated_since": "2026-07-23",
                "reason": "superseded",
                "replacement": "classroom-paper@4",
            }
        ],
    )

    with pytest.raises(PresetDataError) as exc_info:
        build_preset_catalog(data_root=root)

    assert exc_info.value.reason == "unknown_preset_revision"


def test_catalog_policy_distinguishes_active_deprecated_and_eol(tmp_path: Path) -> None:
    root = _data_root(tmp_path)
    _write_policy(
        root,
        [
            {"ref": "fixture@1", "status": "active", "available_since": "2026-07-01"},
            {
                "ref": "fixture@2",
                "status": "deprecated",
                "available_since": "2026-07-02",
                "deprecated_since": "2026-07-20",
                "reason": "superseded",
                "replacement": "fixture@3",
            },
            {
                "ref": "fixture@3",
                "status": "eol",
                "available_since": "2026-07-03",
                "deprecated_since": "2026-07-20",
                "eol_since": "2026-07-23",
                "reason": "unsupported",
            },
        ],
    )
    policy = load_catalog_policy(data_root=root)

    active = evaluate_lifecycle(policy, "fixture@1")
    deprecated = evaluate_lifecycle(policy, "fixture@2")
    eol = evaluate_lifecycle(policy, "fixture@3")

    assert (active.status, active.new_resolve_allowed, active.requires_eol_ack) == ("active", True, False)
    assert (deprecated.status, deprecated.new_resolve_allowed, deprecated.warning) == (
        "deprecated",
        True,
        "superseded",
    )
    assert (eol.status, eol.new_resolve_allowed, eol.requires_eol_ack) == ("eol", False, True)


def test_stale_generated_preset_catalog_is_rejected(tmp_path: Path) -> None:
    root = _data_root(tmp_path)
    _write_preset(root)
    _write_policy(
        root,
        [{"ref": "classroom-paper@3", "status": "active", "available_since": "2026-07-23"}],
    )
    (root / "preset_catalog.toml").write_text("schema_version = 1\n", encoding="utf-8")

    with pytest.raises(PresetDataError) as exc_info:
        verify_preset_catalog(data_root=root)

    assert exc_info.value.reason == "stale_preset_catalog"


@pytest.mark.parametrize("mutation", ["edit", "delete"])
def test_published_revision_is_append_only(tmp_path: Path, mutation: str) -> None:
    baseline = _data_root(tmp_path, "baseline")
    current = _data_root(tmp_path, "current")
    _write_profile(baseline)
    _write_preset(baseline)
    _write_profile(current)
    current_preset = _write_preset(current)

    if mutation == "edit":
        current_preset.write_text(
            current_preset.read_text(encoding="utf-8").replace(
                'description = "Deterministic test fixture"',
                'description = "Mutated after publication"',
            ),
            encoding="utf-8",
        )
    else:
        current_preset.unlink()

    with pytest.raises(PresetDataError) as exc_info:
        verify_append_only(current_root=current, baseline_root=baseline)

    expected_reason = {
        "edit": "immutable_revision_edited",
        "delete": "immutable_revision_deleted",
    }
    assert exc_info.value.reason == expected_reason[mutation]


def test_bundled_registry_offers_only_current_profiles_and_presets() -> None:
    catalog = load_preset_catalog()
    public = load_profile("vps-server@12")
    home = load_profile("home-server@6")

    assert sorted(entry["ref"] for entry in catalog["preset_catalog"]["presets"]) == [
        "classroom@1",
        "home-alpha-full@1",
        "home-alpha-full@2",
        "public-web-paper@11",
        "public-web-paper@12",
        "public-web-paper@13",
        "public-web-paper@14",
        "public-web-paper@15",
        "public-web-paper@16",
        "public-web-paper@17",
        "public-web-paper@18",
        "public-web-paper@19",
        "public-web-paper@20",
    ]
    assert public.data["renderer"] == {"name": "compose", "revision": "13"}
    assert load_profile("vps-server@14").data["renderer"] == {"name": "compose", "revision": "16"}
    assert load_profile("vps-server@15").data["renderer"] == {"name": "compose", "revision": "17"}
    assert home.data["renderer"] == {"name": "compose", "revision": "14"}
    assert "canonical-runtime-composition" in public.data["capabilities"]["provided"]
    for profile in (public, home):
        assert "mcremote-auth-enforced" in profile.data["capabilities"]["provided"]
        assert "mcremote-auth-enforced" in profile.data["policy"][
            "required_security_controls"
        ]


def test_public_web_paper_15_pins_the_published_rc1_set_on_paper_1_21_11() -> None:
    preset = load_preset("public-web-paper@15")

    artifacts = {item["id"]: item for item in preset.data["artifacts"]}
    assert {
        artifact_id: artifacts[artifact_id].get("digest") or artifacts[artifact_id]["sha256"]
        for artifact_id in ("scratch-image", "bridge-image", "mcremote-jar", "paper-jar")
    } == {
        "scratch-image": (
            "sha256:75e76edb6b8a1de4fb896184b5c26bed7cb1791296f82903e6b1ec4a1a5ab840"
        ),
        "bridge-image": (
            "sha256:305d6e38b36e195a0e158522f32f3a8c45d39da2aeec7b7e46f785c920406acf"
        ),
        "mcremote-jar": "917c358c201aa219277b96a447fb85116e8bdb0260870a4d76a8c51219d31c37",
        "paper-jar": "5ffef465eeeb5f2a3c23a24419d97c51afd7dbb4923ff42df9a3f58bba1ccfba",
    }
    components = {item["id"]: item for item in preset.data["components"]}
    assert components["paper-server"]["minecraft_version"] == "1.21.11"
    assert components["mcremote-paper"]["protocol"] == "23.2.1"
    assert preset.data["scratch_runtime_contract"]["source_commit"] == (
        "ec79b3b0e364e722d6926a0932eb4bf088ddd3a1"
    )


def test_public_web_paper_18_uses_official_release_and_preserves_foundation() -> None:
    from mc_remote_stack.scratch_contract import load_runtime_config_schema

    preset = load_preset("public-web-paper@18")
    previous = load_preset("public-web-paper@17")
    artifacts = {item["id"]: item for item in preset.data["artifacts"]}
    old_artifacts = {item["id"]: item for item in previous.data["artifacts"]}

    assert artifacts["mcremote-jar"]["origin"] == (
        "https://github.com/Naohiro2g/McRemote/releases/download/"
        "v2321.1.0/mc-remote-2321.1.0.jar"
    )
    assert artifacts["mcremote-jar"]["sha256"] == (
        "cd1fff723b2b8349f45184b940cd5da1ca3cdcacc9bad988fa71cd00ea960112"
    )
    assert artifacts["paper-jar"]["version"] == "26.3-244"
    assert artifacts["scratch-image"]["digest"] == (
        "sha256:f3bcf6a6e9ae939e8a8781628ad1e9b40507286da34224f91dfba711a4920c67"
    )
    for role in ("bridge-image", "wirescope-zip", "wirescope-manifest", "minecraft-image", "caddy-image"):
        assert artifacts[role] == old_artifacts[role]
    contract = preset.data["scratch_runtime_contract"]
    assert contract["source_commit"] == "57fb7691bb5d9a5895785b200ae78734240ebfa6"
    assert contract["image_digest"] == artifacts["scratch-image"]["digest"]
    assert load_runtime_config_schema(contract)["type"] == "object"


def test_public_web_paper_19_pins_2400_rc1_on_paper_26_3() -> None:
    from mc_remote_stack.scratch_contract import load_runtime_config_schema

    preset = load_preset("public-web-paper@19")
    previous = load_preset("public-web-paper@18")
    artifacts = {item["id"]: item for item in preset.data["artifacts"]}
    old_artifacts = {item["id"]: item for item in previous.data["artifacts"]}
    components = {item["id"]: item for item in preset.data["components"]}

    assert preset.data["requirements"]["allowed_channels"] == ["beta"]
    assert components["bridge"]["protocol"] == "24.0.0"
    assert components["mcremote-paper"]["protocol"] == "24.0.0"
    assert components["paper-server"]["minecraft_version"] == "26.3"

    assert artifacts["mcremote-jar"]["origin"] == (
        "https://github.com/Naohiro2g/McRemote/releases/download/"
        "v2400.0.0rc1/mc-remote-2400.0.0rc1.jar"
    )
    assert artifacts["mcremote-jar"]["sha256"] == (
        "9583b7e9db16e3062cfb8ea5be1c7b5330e1df92eaeea1dd7b2fdb77a75d457a"
    )
    assert artifacts["scratch-image"]["digest"] == (
        "sha256:a24be219c79d8fa5273bc0a82df0ec94fcc3da3a2114e5577cde5a3f5d7780a9"
    )
    assert artifacts["bridge-image"]["digest"] == (
        "sha256:d8b7024475c5d1f6a855e1d8be84c2fec7136d6e992cb8464091ebc63a548aa9"
    )
    assert artifacts["wirescope-zip"]["origin"] == (
        "https://github.com/Naohiro2g/minecraft-remote-tooling/releases/download/"
        "v2400.0.0rc1/wirescope-app.zip"
    )
    assert artifacts["wirescope-zip"]["sha256"] == (
        "09a62fc044ccd933614dc6a2cdf5c53b368202d450abd3d66680468b06268a1c"
    )
    assert artifacts["wirescope-manifest"]["origin"] == (
        "https://github.com/Naohiro2g/minecraft-remote-tooling/releases/download/"
        "v2400.0.0rc1/wirescope-app.manifest.json"
    )
    assert artifacts["wirescope-manifest"]["sha256"] == (
        "6a2de3d3f4cf9024ffd6d1316347c07a2471eef822262da931ae2314b8709603"
    )
    assert artifacts["paper-jar"]["version"] == "26.3-262"
    assert artifacts["paper-jar"]["sha256"] == (
        "b2d24a0abe99f481b35504b119e35ac721013f59d9c670aa9a4d05814a81617b"
    )
    for role in ("minecraft-image", "caddy-image"):
        assert artifacts[role] == old_artifacts[role]

    contract = preset.data["scratch_runtime_contract"]
    assert contract["source_commit"] == "0ae8af418d095bac734f37bfca35804810ec1cae"
    assert contract["image_digest"] == artifacts["scratch-image"]["digest"]
    schema = load_runtime_config_schema(contract)
    assert [variant["properties"]["schema_version"]["const"] for variant in schema["oneOf"]] == [
        1,
        2,
    ]


def test_public_web_paper_20_pins_2400_0_0_final_set_2_on_paper_26_3() -> None:
    from mc_remote_stack.scratch_contract import load_runtime_config_schema

    preset = load_preset("public-web-paper@20")
    previous = load_preset("public-web-paper@19")
    artifacts = {item["id"]: item for item in preset.data["artifacts"]}
    old_artifacts = {item["id"]: item for item in previous.data["artifacts"]}
    components = {item["id"]: item for item in preset.data["components"]}

    assert preset.data["requirements"]["allowed_channels"] == ["stable", "beta"]
    assert components["bridge"]["protocol"] == "24.0.0"
    assert components["mcremote-paper"]["protocol"] == "24.0.0"
    assert components["paper-server"]["minecraft_version"] == "26.3"

    assert artifacts["mcremote-jar"]["origin"] == (
        "https://github.com/Naohiro2g/McRemote/releases/download/"
        "v2400.0.0/mc-remote-2400.0.0.jar"
    )
    assert artifacts["mcremote-jar"]["sha256"] == (
        "edd4ea797660af21873e89bc6d69a2281f839c5796c837d1eb01b3111e52b9fc"
    )
    assert artifacts["scratch-image"]["digest"] == (
        "sha256:6efa2f782cd6e074aaad78890fc0a4d5a8cf6c8d844d04169749e2c39d17ab39"
    )
    assert artifacts["bridge-image"]["digest"] == (
        "sha256:b3aa637036fdb7b95a313d653b77fddd32248e17a5422bc9dba316c8fccdb9c0"
    )
    assert artifacts["wirescope-zip"]["origin"] == (
        "https://github.com/Naohiro2g/minecraft-remote-tooling/releases/download/"
        "v2400.0.0/wirescope-app.zip"
    )
    assert artifacts["wirescope-zip"]["sha256"] == (
        "09a62fc044ccd933614dc6a2cdf5c53b368202d450abd3d66680468b06268a1c"
    )
    assert artifacts["wirescope-manifest"]["origin"] == (
        "https://github.com/Naohiro2g/minecraft-remote-tooling/releases/download/"
        "v2400.0.0/wirescope-app.manifest.json"
    )
    assert artifacts["wirescope-manifest"]["sha256"] == (
        "105f61b4d2c8bcac382228541c7067bcd901969574e133212ad65cd4ef537091"
    )
    for role in ("paper-jar", "minecraft-image", "caddy-image"):
        assert artifacts[role] == old_artifacts[role]

    contract = preset.data["scratch_runtime_contract"]
    assert contract["source_commit"] == "0ae8af418d095bac734f37bfca35804810ec1cae"
    assert contract["image_digest"] == artifacts["scratch-image"]["digest"]
    schema = load_runtime_config_schema(contract)
    assert [variant["properties"]["schema_version"]["const"] for variant in schema["oneOf"]] == [
        1,
        2,
    ]


def test_public_web_paper_16_pins_rc2_on_paper_26_3_and_java_25() -> None:
    preset = load_preset("public-web-paper@16")
    rc1 = load_preset("public-web-paper@15")

    artifacts = {item["id"]: item for item in preset.data["artifacts"]}
    assert {
        artifact_id: artifacts[artifact_id].get("digest") or artifacts[artifact_id]["sha256"]
        for artifact_id in ("mcremote-jar", "paper-jar", "minecraft-image")
    } == {
        "mcremote-jar": "ce66abaf41a94800217a11161145b9f868333b7bfa605fd1f77b888878620e50",
        "paper-jar": "0fcb63f341abe5d8370d354bb2e39d47c917d8010c817f4567f89e97b5c3ecf9",
        "minecraft-image": (
            "sha256:6ec1110e4d9236d00ae9436a3e4a5929583e5b19cc94b756a7c603f7cf647a77"
        ),
    }
    assert artifacts["minecraft-image"]["version"] == "2026.7.2-java25"
    components = {item["id"]: item for item in preset.data["components"]}
    assert components["paper-server"]["minecraft_version"] == "26.3"
    assert components["mcremote-paper"]["protocol"] == "23.2.1"
    # Scratch, Bridge, WireScope, and Caddy stay on the rc1 set.
    rc1_artifacts = {item["id"]: item for item in rc1.data["artifacts"]}
    for artifact_id in (
        "caddy-image", "scratch-image", "bridge-image", "wirescope-zip", "wirescope-manifest",
    ):
        assert artifacts[artifact_id] == rc1_artifacts[artifact_id]
    assert preset.data["scratch_runtime_contract"] == rc1.data["scratch_runtime_contract"]

def test_public_web_paper_11_pins_manifest_published_post2_artifacts() -> None:
    preset = load_preset("public-web-paper@11")

    assert "presentation" not in preset.data
    artifacts = {item["id"]: item for item in preset.data["artifacts"]}
    assert artifacts["scratch-image"]["digest"] == (
        "sha256:738dae72706df0e6d781c7413a50054586ec824db0a7c73b938c47d990d2fc56"
    )
    assert artifacts["bridge-image"]["digest"] == (
        "sha256:099d24d5887d92729eec4e47e2dd971100ff5a7769d776fb0914b2a365dfc88e"
    )
    assert artifacts["wirescope-zip"] == {
        "id": "wirescope-zip",
        "kind": "https-file",
        "version": "2301.0.0b7.post2",
        "filename": "wirescope-app.zip",
        "sha256": "98d684dc15f369f6568d249357d8fd3af11893859d3c07c2554295df19a263b8",
        "origin": (
            "https://github.com/Naohiro2g/scratch-editor/releases/download/"
            "v2301.0.0b7.post2/wirescope-app.zip"
        ),
    }
    assert artifacts["wirescope-manifest"]["sha256"] == (
        "8aec62fe73bceaa01ff097567a3b308012b3df2ef31d010478d4862fd34d7198"
    )
    assert artifacts["mcremote-jar"]["sha256"] == (
        "e3c20fad663cd8854e9e89dfccd4b4b80937f7120d7260f686e1902dc6d990b9"
    )

    contract = preset.data["scratch_runtime_contract"]
    assert contract["source_commit"] == "f133fc95ed7b23109cc1908dc4f0dae066510258"
    assert contract["directory_tree_sha"] == (
        "ecb669a02ac6c8e502b44850e6dd28260c5adad4"
    )
    assert contract["image_digest"] == artifacts["scratch-image"]["digest"]

    policy = load_catalog_policy()
    policy_entry = next(
        item for item in policy["presets"] if item["ref"] == "public-web-paper@11"
    )
    assert policy_entry == {
        "ref": "public-web-paper@11",
        "status": "active",
        "available_since": "2026-09-07",
    }

    verify_preset_catalog()


def test_public_web_paper_13_pins_exact_b9_release_artifacts() -> None:
    preset = load_preset("public-web-paper@13")
    artifacts = {item["id"]: item for item in preset.data["artifacts"]}

    assert preset.data["preset"]["revision"] == "13"
    assert preset.data["components"][-1]["protocol"] == "23.2.0"
    assert artifacts["scratch-image"] == {
        "id": "scratch-image",
        "kind": "oci",
        "version": "sha-7fbbf034488760d8fc7e034bf23f3e08e6e1807d",
        "locator": "ghcr.io/naohiro2g/mc-remote-scratch",
        "digest": "sha256:f44e7a6c1a3b041aba787eba5e052a3ae78ce4ce733732bc7213207a3b17f607",
    }
    assert artifacts["bridge-image"] == {
        "id": "bridge-image",
        "kind": "oci",
        "version": "sha-dc1ab834183e29f2eb03059b07e99d2b463776ee",
        "locator": "ghcr.io/naohiro2g/mc-remote-bridge",
        "digest": "sha256:5828304c9bb1d60df8672f9189f503790050e09358bd375f39e4d59d190eb84f",
    }
    assert artifacts["wirescope-zip"]["sha256"] == (
        "da3da0b6cf4d05265bc0c11abaa4913208c7cfc3600b0c3e78c93a356fc431ad"
    )
    assert artifacts["wirescope-manifest"]["sha256"] == (
        "c654f7d1f0be2773d6737e889279b2587317088717f162b082c82be9cff910d7"
    )
    assert artifacts["mcremote-jar"]["sha256"] == (
        "4feb90dbdba8550cd16800cc3d384e42fed16a5c5e20faa489a0381ad2cda58e"
    )
    assert artifacts["paper-jar"] == load_preset("public-web-paper@12").data[
        "artifacts"
    ][-2]

    contract = preset.data["scratch_runtime_contract"]
    assert contract["source_commit"] == "691576f60b7f0824e1753bd6823901d01fbe2422"
    assert contract["directory_tree_sha"] == (
        "ecb669a02ac6c8e502b44850e6dd28260c5adad4"
    )
    assert contract["image_digest"] == artifacts["scratch-image"]["digest"]

    policy_entry = next(
        item
        for item in load_catalog_policy()["presets"]
        if item["ref"] == "public-web-paper@13"
    )
    assert policy_entry == {
        "ref": "public-web-paper@13",
        "status": "active",
        "available_since": "2026-10-06",
    }


def test_lock_schema_internal_references_are_defined() -> None:
    schema = json.loads(
        files("mc_remote_stack")
        .joinpath("data", "schemas", "lock.schema.json")
        .read_text(encoding="utf-8")
    )
    references: list[str] = []

    def collect(value: object) -> None:
        if isinstance(value, dict):
            reference = value.get("$ref")
            if isinstance(reference, str) and reference.startswith("#/$defs/"):
                references.append(reference.removeprefix("#/$defs/"))
            for child in value.values():
                collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(schema)

    assert set(references) <= set(schema["$defs"])
