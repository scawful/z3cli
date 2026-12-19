from core.config import load_registry
from app.runtime import resolve_model_name, resolve_targets_with_reason


def test_oracle_mythic_targets_somaria_27b_and_resolves_alias() -> None:
    models, _routers = load_registry()

    assert models["hylia"].model_id == "somaria-27b-v2p7"
    assert models["hylia"].provider == "llamacpp"
    assert models["hylia"].visibility == "primary"
    assert not models["hylia"].hide_if_unavailable
    for alias in ("somaria-27b", "somaria-27b-v2p7", "oracle-mythic"):
        resolved, alias_hit = resolve_model_name(alias, models)
        assert resolved == "hylia"
        assert alias_hit == alias
    assert models["hylia-legacy-v2p3"].model_id == "gguf/zelda/somaria-27b-v2p3-sft-q6k.gguf"
    assert models["hylia-legacy-v2p3"].visibility == "hidden"
    assert models["hylia-legacy-v2p3"].hide_if_unavailable


def test_oracle_orchestrator_and_vision_lanes_configured_and_gated() -> None:
    models, _routers = load_registry()

    orch = models["oracle-orchestrator"]
    assert orch.visibility == "advanced"
    assert orch.hide_if_unavailable
    assert "orchestrator" in orch.tags

    vis = models["oracle-vision"]
    assert "vision" in vis.capabilities
    assert vis.visibility == "advanced"
    assert vis.hide_if_unavailable


def test_legacy_silos_are_hidden_while_remaining_resumable() -> None:
    models, _routers = load_registry()

    for name in (
        "din",
        "nayru-legacy",
        "navi",
        "oracle-legacy-14b",
        "hylia-legacy-v2p3",
        "oracle-9b-router",
        "qwen3-oracle-8b",
    ):
        assert models[name].visibility == "hidden"
        assert models[name].hide_if_unavailable


def test_default_registry_uses_installed_oracle_v8_for_canonical_oracle() -> None:
    models, _routers = load_registry()

    expected = "gguf/zelda/qwen3-oracle-14b-v8-q4km.gguf"
    assert models["zelda"].model_id == expected
    assert models["zelda"].visibility == "primary"
    resolved, alias_hit = resolve_model_name("oracle-pro", models)
    assert resolved == "zelda"
    assert alias_hit == "oracle-pro"


def test_uninstalled_oracle_9b_stays_advanced_until_artifact_exists() -> None:
    models, _routers = load_registry()

    assert models["nayru"].model_id == "gguf/zelda/oracle-qwen35-9b-v1-q4km.gguf"
    assert models["nayru"].visibility == "primary"
    assert models["nayru"].hide_if_unavailable
    for alias in ("oracle-9b", "oracle-qwen35-9b", "oracle"):
        resolved, alias_hit = resolve_model_name(alias, models)
        assert resolved == "nayru"
        assert alias_hit == alias


def test_oracle_routing_ignores_advanced_lanes_by_default() -> None:
    models, routers = load_registry()

    fast_targets, _decisions = resolve_targets_with_reason(
        models=models,
        routers=routers,
        active_model="nayru",
        mode="oracle",
        prompt="answer fast",
        broadcast_models=[],
        backend_name="studio",
        llamacpp_model="farore",
        temperature=0.2,
        max_tokens=256,
    )
    assert [target.name for target in fast_targets] == ["farore"]
    assert models["farore"].visibility == "primary"

    default_targets, _decisions = resolve_targets_with_reason(
        models=models,
        routers=routers,
        active_model="nayru",
        mode="oracle",
        prompt="check the hook state",
        broadcast_models=[],
        backend_name="studio",
        llamacpp_model="farore",
        temperature=0.2,
        max_tokens=256,
    )
    assert [target.name for target in default_targets] == ["nayru"]
    assert models["nayru"].visibility == "primary"
