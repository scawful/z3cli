from core.config import load_registry
from app.runtime import resolve_model_name, resolve_targets_with_reason


def test_oracle_mythic_targets_somaria_27b_and_resolves_alias() -> None:
    models, _routers = load_registry()

    assert models["oracle-mythic"].model_id == "gguf/zelda/somaria-27b-v2p3-sft-q6k.gguf"
    assert models["oracle-mythic"].visibility == "advanced"
    assert models["oracle-mythic"].hide_if_unavailable
    resolved, alias_hit = resolve_model_name("somaria-27b", models)
    assert resolved == "oracle-mythic"
    assert alias_hit == "somaria-27b"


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

    for name in ("din", "nayru", "navi", "oracle-9b-router", "oracle-fast", "qwen3-oracle-8b"):
        assert models[name].visibility == "hidden"
        assert models[name].hide_if_unavailable


def test_default_registry_uses_installed_oracle_v8_for_canonical_oracle() -> None:
    models, _routers = load_registry()

    expected = "gguf/zelda/qwen3-oracle-14b-v8-q4km.gguf"
    assert models["oracle"].model_id == expected
    assert models["oracle-pro"].model_id == expected
    assert models["oracle-pro"].visibility == "advanced"


def test_uninstalled_oracle_9b_stays_advanced_until_artifact_exists() -> None:
    models, _routers = load_registry()

    assert models["oracle-qwen35-9b"].visibility == "advanced"
    assert models["oracle-qwen35-9b"].hide_if_unavailable
    resolved, alias_hit = resolve_model_name("oracle-9b", models)
    assert resolved == "oracle-qwen35-9b"
    assert alias_hit == "oracle-9b"


def test_oracle_routing_ignores_advanced_lanes_by_default() -> None:
    models, routers = load_registry()

    targets, _decisions = resolve_targets_with_reason(
        models=models,
        routers=routers,
        active_model="oracle",
        mode="oracle",
        prompt="answer fast",
        broadcast_models=[],
        backend_name="studio",
        llamacpp_model="oracle-fast",
        temperature=0.2,
        max_tokens=256,
    )

    assert [target.name for target in targets] == ["oracle"]
