import os
import unittest

from core.config import ModelConfig
from core.task_router import (
    TASK_ASM,
    TASK_DOMAIN,
    TASK_GENERAL,
    TASK_PLANNING,
    classify_task,
    local_specialists,
    route_task,
)
from app.runtime import HYBRID_MODE, VALID_MODES, VISIBLE_MODES, resolve_targets_with_reason


def local(name: str, *tags: str, spawn_only: bool = False) -> ModelConfig:
    return ModelConfig(name=name, model_id=name, provider="studio", tags=list(tags), spawn_only=spawn_only)


def cloud(name: str, api_key_env: str) -> ModelConfig:
    return ModelConfig(
        name=name, model_id=name, provider="anthropic", tags=["cloud"], api_key_env=api_key_env,
    )


class ClassifyTests(unittest.TestCase):
    def test_planning_wins_over_domain_words(self) -> None:
        self.assertEqual(classify_task("Plan the sanctuary room redesign"), TASK_PLANNING)
        self.assertEqual(classify_task("review this design for the ASM hook"), TASK_PLANNING)

    def test_asm_and_domain_work(self) -> None:
        self.assertEqual(classify_task("patch the hook at $02:8000 with a JSL"), TASK_ASM)
        self.assertEqual(classify_task("move the chest in dungeon 3 room 12"), TASK_DOMAIN)

    def test_substrings_inside_other_words_do_not_route(self) -> None:
        # "rts" sits inside "parts", "starts", and "reports".
        self.assertEqual(classify_task("list the parts we have"), TASK_GENERAL)
        self.assertEqual(classify_task("when does the game starts"), TASK_GENERAL)
        self.assertEqual(classify_task("summarize the reports"), TASK_PLANNING)

    def test_plural_and_prefix_forms_still_route(self) -> None:
        self.assertEqual(classify_task("move the items in room 4"), TASK_DOMAIN)
        self.assertEqual(classify_task("fix the messages in dialogue"), TASK_DOMAIN)
        self.assertEqual(classify_task("patch the NMI hooks"), TASK_ASM)

    def test_everything_else_is_general(self) -> None:
        self.assertEqual(classify_task("what time is it"), TASK_GENERAL)


class RouteTests(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = "test-key"
        self.addCleanup(os.environ.pop, "ANTHROPIC_API_KEY", None)
        self.models = {
            "claude-sonnet": cloud("claude-sonnet", "ANTHROPIC_API_KEY"),
            "hylia": local("hylia", "oracle", "asm", "local"),
            "oracle-mythic": local("oracle-mythic", "oracle", "asm", "local"),
            "oracle": local("oracle", "oracle", "local"),
            "oracle-orchestrator": local("oracle-orchestrator", "oracle", "orchestrator"),
            "oracle-spawn": local("oracle-spawn", "oracle", spawn_only=True),
            "scratch": local("scratch"),
        }

    def test_planning_goes_to_frontier(self) -> None:
        decision = route_task("plan the next dungeon", models=self.models, planner="claude-sonnet")
        self.assertEqual(decision.target, "claude-sonnet")
        self.assertTrue(decision.used_frontier)

    def test_asm_goes_to_preferred_local_specialist(self) -> None:
        decision = route_task("patch the NMI hook", models=self.models, planner="claude-sonnet")
        self.assertEqual(decision.target, "hylia")
        self.assertFalse(decision.used_frontier)
        self.assertIn("local specialist", decision.reason)

    def test_domain_prefers_oracle_lane_order(self) -> None:
        decision = route_task("change the palette of the sanctuary", models=self.models, planner="claude-sonnet")
        # Fixture has hylia before legacy oracle in the domain preference list.
        self.assertEqual(decision.target, "hylia")


    def test_orchestrators_and_spawn_only_lanes_are_not_specialists(self) -> None:
        names = {model.name for model in local_specialists(self.models)}
        self.assertNotIn("oracle-orchestrator", names)
        self.assertNotIn("oracle-spawn", names)
        self.assertNotIn("claude-sonnet", names)

    def test_no_specialist_falls_back_to_frontier(self) -> None:
        models = {"claude-sonnet": self.models["claude-sonnet"], "scratch": self.models["scratch"]}
        decision = route_task("patch the hook", models=models, planner="claude-sonnet")
        self.assertEqual(decision.target, "claude-sonnet")
        self.assertIn("no local specialist", decision.reason)

    def test_missing_key_means_no_frontier(self) -> None:
        os.environ.pop("ANTHROPIC_API_KEY", None)
        models = {"claude-sonnet": self.models["claude-sonnet"], "oracle": self.models["oracle"]}
        decision = route_task("plan the release", models=models, planner="claude-sonnet")
        self.assertEqual(decision.target, "oracle")
        self.assertFalse(decision.used_frontier)

    def test_nothing_available_returns_empty_target(self) -> None:
        decision = route_task("plan it", models={"scratch": self.models["scratch"]}, planner="")
        self.assertFalse(decision.ok)


class HybridModeTests(unittest.TestCase):
    def test_hybrid_mode_is_registered(self) -> None:
        self.assertIn(HYBRID_MODE, VISIBLE_MODES)
        self.assertIn(HYBRID_MODE, VALID_MODES)

    def test_resolve_targets_routes_by_task_type(self) -> None:
        os.environ["ANTHROPIC_API_KEY"] = "test-key"
        self.addCleanup(os.environ.pop, "ANTHROPIC_API_KEY", None)
        models = {
            "claude-sonnet": cloud("claude-sonnet", "ANTHROPIC_API_KEY"),
            "hylia": local("hylia", "oracle", "asm", "local"),
            "oracle-mythic": local("oracle-mythic", "oracle", "asm", "local"),
            "nayru": local("nayru", "oracle"),
        }

        def route(prompt: str) -> tuple[str, str]:
            targets, decisions = resolve_targets_with_reason(
                models=models, routers={}, active_model="nayru", mode=HYBRID_MODE, prompt=prompt,
                broadcast_models=[], backend_name="studio", llamacpp_model="",
                temperature=0.3, max_tokens=1024, orchestrator_model="",
            )
            return targets[0].name, decisions[0].reason

        self.assertEqual(route("plan the boss fight")[0], "claude-sonnet")
        target, reason = route("patch the hook")
        self.assertEqual(target, "hylia")
        self.assertIn("hybrid-asm", reason)

    def test_resolve_targets_keeps_active_model_when_nothing_routes(self) -> None:
        os.environ.pop("ANTHROPIC_API_KEY", None)
        models = {"nayru": local("nayru")}
        targets, decisions = resolve_targets_with_reason(
            models=models, routers={}, active_model="nayru", mode=HYBRID_MODE, prompt="plan it",
            broadcast_models=[], backend_name="studio", llamacpp_model="",
            temperature=0.3, max_tokens=1024, orchestrator_model="",
        )
        self.assertEqual(targets[0].name, "nayru")
        self.assertIn("active-model", decisions[0].reason)


if __name__ == "__main__":
    unittest.main()
